"""Tests for ublox_gps.py. Standard library only, so nothing to install.

    python -m unittest

No serial port is opened and pyserial is not needed. The commands run against
a stand-in port that answers UBX frames with the payloads a real u-blox 7
gave when this was written, copied here byte for byte, so the tests say what
the tool makes of a receiver's answers and what it sends to change a setting.
The sentences without a fix are that receiver's too, taken indoors. The ones
with a fix are made up: it had none to give then, and a real position has no
place in a repository.
"""

from __future__ import annotations

import contextlib
import io
import json
import struct
import unittest
from types import SimpleNamespace
from unittest import mock

import ublox_gps
from ublox_gps import (
    CFG_CFG,
    CFG_GNSS,
    CFG_MSG,
    CFG_NAV5,
    CFG_PRT,
    CFG_RATE,
    CFG_RST,
    MON_HW,
    MON_VER,
    NAV_PVT,
    NAV_SVINFO,
    SENTENCES,
    Epochs,
    Nmea,
    Receiver,
    Splitter,
    Ubx,
    ubx_frame,
)

# What the receiver sent in three seconds from being plugged in, indoors: its
# start-up text, then the same five sentences each second, none with a fix.
STARTUP = (
    b"$GPTXT,01,01,02,u-blox ag - www.u-blox.com*50\r\n"
    b"$GPTXT,01,01,02,HW  UBX-G70xx   00070000 FF7FFFFFo*69\r\n"
    b"$GPTXT,01,01,02,ROM CORE 1.00 (59842) Jun 27 2012 17:43:52*59\r\n"
    b"$GPTXT,01,01,02,PROTVER 14.00*1E\r\n"
    b"$GPTXT,01,01,02,ANTSUPERV=AC SD PDoS SR*20\r\n"
    b"$GPTXT,01,01,02,ANTSTATUS=OK*3B\r\n"
)
NO_FIX = (
    b"$GPRMC,,V,,,,,,,,,,N*53\r\n"
    b"$GPVTG,,,,,,,,,N*30\r\n"
    b"$GPGGA,,,,,,0,00,99.99,,,,,,*48\r\n"
    b"$GPGSA,A,1,,,,,,,,,,,,,99.99,99.99,99.99*30\r\n"
    b"$GPGLL,,,,,,V,N*64\r\n"
)
CAPTURE = STARTUP + NO_FIX * 3

# The same receiver's answers to being asked for each setting.
VERSION = (
    b"1.00 (59842)".ljust(30, b"\0")
    + b"00070000".ljust(10, b"\0")
    + b"PROTVER 14.00".ljust(30, b"\0")
    + b"GPS;SBAS;GLO;QZSS".ljust(30, b"\0")
)
ANSWERS = {
    MON_VER: VERSION,
    CFG_PRT: bytes.fromhex("03 00 00 00 00 00 00 00 00 00 00 00 07 00 03 00 00 00 00 00"),
    CFG_RATE: bytes.fromhex("E8 03 01 00 01 00"),
    CFG_NAV5: bytes.fromhex(
        "FF FF 00 03 00 00 00 00 10 27 00 00 05 00 FA 00 FA 00 64 00"
        "2C 01 00 3C 00 00 00 00 00 00 00 00 00 00 00 00"
    ),
    CFG_GNSS: bytes.fromhex(
        "00 16 16 04 00 04 FF 00 01 00 00 00 01 01 03 00 01 00 00 00"
        "05 00 03 00 01 00 00 00 06 08 FF 00 00 00 00 00"
    ),
    MON_HW: bytes.fromhex(
        "00 F4 01 00 00 00 00 00 00 00 01 00 EF F7 00 00 68 00 AD 13"
        "02 01 00 83 FF 8B 01 00 0A 0B 0C 0D 0E 0F 01 00 02 03 FF 10"
        "FF FF FF 36 35 02 10 4D 00 00 00 00 80 F7 00 00 00 00 00 00"
    ),
    NAV_PVT: bytes.fromhex(
        "48 53 05 00 BC 07 01 06 00 05 21 00 FF FF FF FF 00 00 00 00"
        "00 00 04 00 00 00 00 00 00 00 00 00 00 00 00 00 98 BD FF FF"
        "FF FF FF FF 00 8F 84 DF 00 00 00 00 00 00 00 00 00 00 00 00"
        "00 00 00 00 00 00 00 00 20 4E 00 00 80 A8 12 01 0F 27 00 00"
        "84 D3 11 00"
    ),
    NAV_SVINFO: bytes.fromhex(
        "18 5B 05 00 02 03 00 00 00 1F 10 01 00 A5 00 00 00 00 00 00"
        "01 20 10 01 00 A5 00 00 00 00 00 00"
    ),
}
# The same receiver's port settings for its UART, which it also answered with.
UART = bytes.fromhex("01 00 00 00 C0 08 00 00 80 25 00 00 07 00 03 00 00 00 00 00")
# The sentences it had switched on, on every port.
ON = ("GGA", "GLL", "GSA", "GSV", "RMC", "VTG")


def pvt_with_fix() -> bytes:
    """A NAV-PVT payload for a 3D fix, laid out as the specification has it."""
    return struct.pack(
        "<IHBBBBBBIiBBBBiiiiIIiiiiiIIHHI",
        0,  # time of week
        2026,
        12,
        2,
        12,
        35,
        19,
        0x07,  # date and time both valid
        30,
        0,
        3,  # 3D fix
        0x01,  # and usable
        0,
        8,  # satellites
        115166667,  # longitude, in units of 1e-7 degrees
        481173000,
        592300,
        545400,  # height above sea level, mm
        2500,
        3900,
        0,
        0,
        0,
        139,  # ground speed, mm/s
        0,
        0,
        0,
        180,
        0,
        0,
    )


def sentence(body: str) -> bytes:
    """A sentence around a body, with the checksum worked out."""
    return f"${body}*{ublox_gps.nmea_checksum(body)}\r\n".encode("ascii")


def burst(clock: str = "123519.00") -> list[bytes]:
    """The sentences of one second with a 3D fix, in the order u-blox sends."""
    place = "4807.03800,N,01131.00000,E"
    return [
        sentence(f"GPRMC,{clock},A,{place},0.270,84.4,021226,,,A"),
        sentence("GPVTG,84.4,T,,M,0.270,N,0.500,K,A"),
        sentence(f"GPGGA,{clock},{place},1,08,0.90,545.4,M,46.9,M,,"),
        sentence("GPGSA,A,3,04,05,09,12,24,25,29,31,,,,,1.80,0.90,1.50"),
        sentence("GPGSV,3,1,11,03,03,111,00,04,15,270,00,06,01,010,00,13,06,292,00"),
        sentence("GPGSV,3,2,11,14,25,170,00,16,57,208,39,18,67,296,40,19,40,246,00"),
        sentence("GPGSV,3,3,11,22,42,067,42,24,14,311,43,27,05,244,00"),
        sentence(f"GPGLL,{place},{clock},A,A"),
    ]


def fixes_from(data: bytes) -> list[ublox_gps.Fix]:
    epochs = Epochs()
    found = []
    for item in Splitter().feed(data):
        fix = epochs.feed(item.text)
        if fix is not None:
            found.append(fix)
    return found


class FakeReceiver:
    """A port with a receiver on it that answers as the real one did.

    ``stream`` is what it has already sent when the test begins. With
    ``hang_up`` it raises, as an unplugged port does, once that has all been
    read, which is what ends a test of a command that would otherwise listen
    for ever. With ``silent`` it takes frames and answers none.
    """

    def __init__(self, stream: bytes = b"", hang_up: bool = False, silent: bool = False):
        self.settings = dict(ANSWERS)
        self.rates = {
            number: [1 if name in ON else 0] * 6 for name, number in SENTENCES.items()
        }
        self.refuses: set[tuple[int, int]] = set()
        # Set, it refuses a CFG-CFG that names the stores to act on.
        self.names_no_stores = False
        self.hang_up = hang_up
        self.silent = silent
        self.sent: list[bytes] = []
        self.closed = False
        self._incoming = bytearray(stream)

    @property
    def in_waiting(self) -> int:
        return len(self._incoming)

    def read(self, size: int = 1) -> bytes:
        if not self._incoming and self.hang_up:
            raise OSError("the device is gone")
        data = bytes(self._incoming[:size])
        del self._incoming[:size]
        return data

    def reset_input_buffer(self) -> None:
        self._incoming.clear()

    def close(self) -> None:
        self.closed = True

    def write(self, data: bytes) -> int:
        self.sent.append(bytes(data))
        if not self.silent:
            # A real receiver goes on sending sentences between its answers.
            self._incoming += NO_FIX[:25]
            self._incoming += self._answer((data[2], data[3]), bytes(data[6:-2]))
        return len(data)

    def _answer(self, message: tuple[int, int], payload: bytes) -> bytes:
        ack = ubx_frame(0x05, 0x01, bytes(message))
        refused = message in self.refuses
        if message == CFG_CFG and len(payload) == 13 and self.names_no_stores:
            refused = True
        if refused:
            return ubx_frame(0x05, 0x00, bytes(message))
        if message == CFG_RST:
            return b""
        if message == CFG_MSG and len(payload) == 2:
            return ubx_frame(*message, payload + bytes(self.rates[payload[1]])) + ack
        if message == CFG_MSG:
            self.rates[payload[1]][3] = payload[2]
            return ack
        if not payload:
            if message not in self.settings:
                return b""
            reply = ubx_frame(*message, self.settings[message])
            return reply + ack if message[0] == 0x06 else reply
        if message == CFG_RATE:
            self.settings[message] = payload
        if message == CFG_NAV5 and payload[0] & 1:
            kept = self.settings[message]
            self.settings[message] = kept[:2] + payload[2:3] + kept[3:]
        return ack

    def payloads(self, message: tuple[int, int]) -> list[bytes]:
        """The payloads of the frames sent with this class and id."""
        return [bytes(frame[6:-2]) for frame in self.sent if (frame[2], frame[3]) == message]


USB = SimpleNamespace(
    device="COM12", description="USB Serial Device (COM12)", vid=0x1546, pid=0x01A7
)
ADAPTER = SimpleNamespace(
    device="COM6", description="CP210x USB to UART Bridge (COM6)", vid=0x10C4, pid=0xEA60
)
BUILT_IN = SimpleNamespace(device="COM1", description="Communications Port", vid=None, pid=None)


def run(arguments: list[str], port: FakeReceiver | None = None, ports=(USB,)):
    """Run the command line against a stand-in. Returns exit code, stdout, stderr."""
    port = FakeReceiver() if port is None else port
    opened = []

    def opener(name: str, baud: int):
        opened.append((name, baud))
        return port

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = ublox_gps.main(arguments, opener=opener, lister=lambda: list(ports), out=out)
    port.opened = opened
    return code, out.getvalue(), err.getvalue()


class FramingTests(unittest.TestCase):
    def test_ubx_frames_match_the_ones_u_center_sends(self):
        self.assertEqual(ubx_frame(0x0A, 0x04), bytes.fromhex("B5 62 0A 04 00 00 0E 34"))
        self.assertEqual(
            ubx_frame(0x06, 0x08, bytes.fromhex("C8 00 01 00 01 00")),
            bytes.fromhex("B5 62 06 08 06 00 C8 00 01 00 01 00 DE 6A"),
        )

    def test_nmea_checksum_matches_the_receivers_own(self):
        self.assertEqual(ublox_gps.nmea_checksum("GPRMC,,V,,,,,,,,,,N"), "53")
        self.assertEqual(ublox_gps.nmea_checksum("GPGGA,,,,,,0,00,99.99,,,,,,"), "48")

    def test_a_sentence_is_valid_only_with_its_checksum(self):
        self.assertTrue(ublox_gps.nmea_valid("$GPGLL,,,,,,V,N*64"))
        self.assertFalse(ublox_gps.nmea_valid("$GPGLL,,,,,,A,N*64"))
        self.assertFalse(ublox_gps.nmea_valid("$GPGLL,,,,,,V,N"))
        self.assertFalse(ublox_gps.nmea_valid("$*"))


class SplitterTests(unittest.TestCase):
    def test_the_capture_is_twenty_one_valid_sentences(self):
        items = Splitter().feed(CAPTURE)
        self.assertEqual(len(items), 21)
        self.assertTrue(all(isinstance(item, Nmea) and item.valid for item in items))
        self.assertEqual(items[3].text, "$GPTXT,01,01,02,PROTVER 14.00*1E")
        self.assertEqual(items[-1].text, "$GPGLL,,,,,,V,N*64")

    def test_bytes_arriving_one_at_a_time_give_the_same_items(self):
        data = NO_FIX + ubx_frame(*CFG_RATE, ANSWERS[CFG_RATE]) + NO_FIX
        splitter = Splitter()
        items = []
        for index in range(len(data)):
            items += splitter.feed(data[index : index + 1])
        self.assertEqual(items, Splitter().feed(data))
        self.assertEqual(len(items), 11)

    def test_a_frame_between_sentences_is_found(self):
        items = Splitter().feed(NO_FIX + ubx_frame(*MON_VER, VERSION) + NO_FIX)
        self.assertEqual(items[5], Ubx(0x0A, 0x04, VERSION))
        self.assertEqual(len(items), 11)

    def test_a_dollar_inside_a_frame_is_not_a_sentence(self):
        payload = b"$GPGGA,\n$"
        items = Splitter().feed(ubx_frame(0x02, 0x10, payload) + NO_FIX)
        self.assertEqual(items[0], Ubx(0x02, 0x10, payload))
        self.assertEqual(len(items), 6)

    def test_noise_and_a_damaged_frame_are_skipped(self):
        damaged = bytearray(ubx_frame(*CFG_RATE, ANSWERS[CFG_RATE]))
        damaged[8] ^= 0xFF
        data = b"\x00\xff\xb5junk" + bytes(damaged) + NO_FIX + b"\xb5"
        items = Splitter().feed(data)
        self.assertEqual([item.text for item in items], NO_FIX.decode().split())

    def test_a_sentence_with_a_wrong_checksum_is_kept_and_marked(self):
        items = Splitter().feed(b"$GPGLL,,,,,,V,N*00\r\n")
        self.assertEqual(items, [Nmea("$GPGLL,,,,,,V,N*00", False)])

    def test_a_dollar_with_no_line_end_is_given_up_on(self):
        splitter = Splitter()
        self.assertEqual(splitter.feed(b"$" + b"x" * 300), [])
        self.assertEqual(len(splitter.feed(NO_FIX)), 5)


class EpochTests(unittest.TestCase):
    def test_the_capture_has_no_fix_and_no_time(self):
        fixes = fixes_from(CAPTURE)
        # The third second is still open: nothing after it says it has ended.
        self.assertEqual(len(fixes), 2)
        for fix in fixes:
            self.assertEqual(fix.fix, "none")
            self.assertIsNone(fix.utc)
            self.assertIsNone(fix.lat)
            self.assertEqual(fix.sats_used, 0)
            self.assertIsNone(fix.sats_in_view)
            self.assertIsNone(fix.hdop)
            self.assertEqual(ublox_gps.describe(fix), "no time yet  no fix")

    def test_a_second_with_a_fix(self):
        (fix,) = fixes_from(b"".join(burst("123519.00") + burst("123520.00")))
        self.assertEqual(fix.fix, "3d")
        self.assertEqual(fix.utc, "2026-12-02T12:35:19Z")
        self.assertAlmostEqual(fix.lat, 48.1173)
        self.assertAlmostEqual(fix.lon, 11.5166667)
        self.assertEqual(fix.alt_m, 545.4)
        self.assertEqual(fix.speed_kmh, 0.5)
        self.assertEqual(fix.course, 84.4)
        self.assertEqual((fix.sats_used, fix.sats_in_view), (8, 11))
        self.assertEqual((fix.hdop, fix.pdop, fix.vdop), (0.9, 1.8, 1.5))
        self.assertEqual(
            ublox_gps.describe(fix),
            "2026-12-02 12:35:19 UTC  3D fix  48.117300, 11.516667  545.4 m  "
            "0.5 km/h  8 satellites used, 11 in view  HDOP 0.9",
        )

    def test_south_and_west_are_negative(self):
        data = sentence("GPGGA,010203.00,3351.00000,S,07040.00000,W,1,05,1.20,20.0,M,,M,,")
        (fix,) = fixes_from(data * 2)
        self.assertAlmostEqual(fix.lat, -33.85)
        self.assertAlmostEqual(fix.lon, -70.6666667)

    def test_joining_part_way_through_a_second_lines_up_at_the_next(self):
        data = burst("123519.00")[2:] + burst("123520.00") + burst("123521.00")
        first, second = fixes_from(b"".join(data))
        self.assertEqual(first.utc, "12:35:19Z")
        self.assertEqual(second.utc, "2026-12-02T12:35:20Z")
        self.assertEqual(second.sats_in_view, 11)

    def test_a_fraction_of_a_second_is_kept(self):
        (fix,) = fixes_from(b"".join(burst("123519.20") + burst("123519.40")))
        self.assertEqual(fix.utc, "2026-12-02T12:35:19.2Z")

    def test_satellites_in_view_are_added_across_systems(self):
        data = (
            sentence("GNRMC,,V,,,,,,,,,,N")
            + sentence("GPGSV,1,1,03,01,,,20,02,,,21,03,,,22")
            + sentence("GLGSV,1,1,02,65,,,20,66,,,21")
        )
        (fix,) = fixes_from(data * 2)
        self.assertEqual(fix.sats_in_view, 5)
        self.assertEqual(ublox_gps.describe(fix), "no time yet  no fix  5 satellites in view")

    def test_other_sentences_are_ignored(self):
        epochs = Epochs()
        for body in ("PUBX,00,,,", "GPEND,1", "GPTXT,01,01,02,ANTSTATUS=OK", "GPGGA,1"):
            self.assertIsNone(epochs.feed(sentence(body).decode().strip()))


class DecodeTests(unittest.TestCase):
    def test_version(self):
        version = ublox_gps.decode_mon_ver(VERSION)
        self.assertEqual(version["software"], "1.00 (59842)")
        self.assertEqual(version["hardware"], "00070000")
        self.assertEqual(version["generation"], "u-blox 7")
        self.assertEqual(version["extensions"], ["PROTVER 14.00", "GPS;SBAS;GLO;QZSS"])

    def test_an_older_chip_is_named_too(self):
        payload = b"7.03 (45969)".ljust(30, b"\0") + b"00040007".ljust(10, b"\0")
        version = ublox_gps.decode_mon_ver(payload)
        self.assertEqual(version["generation"], "u-blox 6")
        self.assertEqual(version["extensions"], [])

    def test_ports(self):
        usb = ublox_gps.decode_cfg_prt(ANSWERS[CFG_PRT])
        self.assertEqual((usb["name"], usb["baud"]), ("USB", None))
        self.assertEqual(usb["in"], ["UBX", "NMEA", "RTCM"])
        self.assertEqual(usb["out"], ["UBX", "NMEA"])
        uart = ublox_gps.decode_cfg_prt(UART)
        self.assertEqual((uart["name"], uart["baud"]), ("UART1", 9600))

    def test_rate_and_navigation(self):
        self.assertEqual(
            ublox_gps.decode_cfg_rate(ANSWERS[CFG_RATE]),
            {"measure_ms": 1000, "cycles": 1, "time_ref": 1},
        )
        self.assertEqual(
            ublox_gps.decode_cfg_nav5(ANSWERS[CFG_NAV5]),
            {"model": "portable", "fix_mode": "2D or 3D", "min_elevation": 5},
        )

    def test_systems(self):
        systems = ublox_gps.decode_cfg_gnss(ANSWERS[CFG_GNSS])
        self.assertEqual(
            [(system["name"], system["enabled"]) for system in systems],
            [("GPS", True), ("SBAS", True), ("QZSS", True), ("GLONASS", False)],
        )

    def test_antenna(self):
        hardware = ublox_gps.decode_mon_hw(ANSWERS[MON_HW])
        self.assertEqual((hardware["status"], hardware["power"]), ("OK", "on"))
        self.assertEqual((hardware["noise"], hardware["gain_percent"]), (104, 61))

    def test_position_before_and_after_a_fix(self):
        before = ublox_gps.decode_nav_pvt(ANSWERS[NAV_PVT])
        self.assertIsNone(before["time"])
        self.assertFalse(before["ok"])
        self.assertEqual((before["fix"], before["sats"]), ("no fix", 0))
        after = ublox_gps.decode_nav_pvt(pvt_with_fix())
        self.assertEqual(after["time"], "2026-12-02 12:35:19")
        self.assertTrue(after["ok"])
        self.assertEqual((after["fix"], after["sats"]), ("3D fix", 8))
        self.assertAlmostEqual(after["lat"], 48.1173)
        self.assertAlmostEqual(after["lon"], 11.5166667)
        self.assertAlmostEqual(after["alt_m"], 545.4)
        self.assertAlmostEqual(after["speed_kmh"], 0.5004)

    def test_satellites(self):
        first, second = ublox_gps.decode_nav_svinfo(ANSWERS[NAV_SVINFO])
        self.assertEqual((first["name"], second["name"]), ("GPS 31", "GPS 32"))
        self.assertEqual((first["state"], first["used"]), ("searching", False))
        self.assertIsNone(first["elevation"])

    def test_satellite_names(self):
        names = [ublox_gps.satellite_name(svid) for svid in (1, 66, 123, 193, 250)]
        self.assertEqual(names, ["GPS 1", "GLONASS 2", "SBAS 123", "QZSS 1", "SV 250"])

    def test_a_short_payload_is_malformed(self):
        for decode in (
            ublox_gps.decode_mon_ver,
            ublox_gps.decode_cfg_prt,
            ublox_gps.decode_cfg_rate,
            ublox_gps.decode_cfg_nav5,
            ublox_gps.decode_cfg_gnss,
            ublox_gps.decode_mon_hw,
            ublox_gps.decode_nav_pvt,
            ublox_gps.decode_nav_svinfo,
        ):
            with self.subTest(decode.__name__), self.assertRaises(ublox_gps.Malformed):
                decode(b"\x01\x02")
        with self.assertRaises(ublox_gps.Malformed):
            ublox_gps.decode_cfg_gnss(ANSWERS[CFG_GNSS][:-1])


class ReceiverTests(unittest.TestCase):
    def test_poll_returns_the_payload_past_the_sentences_around_it(self):
        port = FakeReceiver(stream=NO_FIX)
        self.assertEqual(Receiver(port).poll(MON_VER), VERSION)
        self.assertEqual(port.sent, [bytes.fromhex("B5 62 0A 04 00 00 0E 34")])

    def test_poll_of_a_setting_takes_its_acknowledgement_with_it(self):
        port = FakeReceiver()
        receiver = Receiver(port)
        self.assertEqual(receiver.poll(CFG_RATE), ANSWERS[CFG_RATE])
        self.assertEqual(list(receiver.items(0)), [])

    def test_no_answer(self):
        receiver = Receiver(FakeReceiver(silent=True), reply_timeout=0.05)
        with self.assertRaises(ublox_gps.NoReply):
            receiver.poll(MON_VER)
        with self.assertRaises(ublox_gps.NoReply):
            receiver.command(CFG_RATE, ANSWERS[CFG_RATE])

    def test_refusal(self):
        port = FakeReceiver()
        port.refuses.add(CFG_RATE)
        with self.assertRaises(ublox_gps.Refused):
            Receiver(port).poll(CFG_RATE)
        with self.assertRaises(ublox_gps.Refused):
            Receiver(port).command(CFG_RATE, ANSWERS[CFG_RATE])

    def test_an_acknowledgement_from_before_the_frame_does_not_count(self):
        stale = ubx_frame(0x05, 0x01, bytes(CFG_RATE))
        receiver = Receiver(FakeReceiver(stream=stale, silent=True), reply_timeout=0.05)
        with self.assertRaises(ublox_gps.NoReply):
            receiver.command(CFG_RATE, ANSWERS[CFG_RATE])

    def test_an_acknowledgement_of_another_message_does_not_count(self):
        port = FakeReceiver(silent=True)
        receiver = Receiver(port, reply_timeout=0.05)
        port.write = lambda data: port._incoming.extend(ubx_frame(0x05, 0x01, bytes(CFG_NAV5)))
        with self.assertRaises(ublox_gps.NoReply):
            receiver.command(CFG_RATE, ANSWERS[CFG_RATE])


class PortTests(unittest.TestCase):
    def test_the_one_receiver_on_usb_is_chosen(self):
        self.assertEqual(ublox_gps.choose_port([BUILT_IN, ADAPTER, USB]), "COM12")

    def test_none_and_several_are_both_refused(self):
        with self.assertRaisesRegex(ublox_gps.Failure, "no u-blox receiver found"):
            ublox_gps.choose_port([BUILT_IN, ADAPTER])
        other = SimpleNamespace(device="COM13", description="", vid=0x1546, pid=0x01A8)
        with self.assertRaisesRegex(ublox_gps.Failure, "COM12, COM13"):
            ublox_gps.choose_port([USB, other])

    def test_ports_sort_by_number(self):
        names = ["COM12", "COM6", "/dev/ttyACM10", "COM1", "/dev/ttyACM9"]
        self.assertEqual(
            sorted(names, key=ublox_gps._natural),
            ["/dev/ttyACM9", "/dev/ttyACM10", "COM1", "COM6", "COM12"],
        )

    def test_without_pyserial_it_says_how_to_get_it(self):
        with (
            mock.patch.object(ublox_gps, "serial", None),
            self.assertRaisesRegex(ublox_gps.Failure, "--require-hashes"),
        ):
            ublox_gps.open_port("COM12", 9600)
        with (
            mock.patch.object(ublox_gps, "list_ports", None),
            self.assertRaisesRegex(ublox_gps.Failure, "pyserial is not installed"),
        ):
            ublox_gps.serial_ports()


class CommandTests(unittest.TestCase):
    def test_ports(self):
        code, out, _ = run(["ports"], ports=(BUILT_IN, ADAPTER, USB))
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [
                "COM1  Communications Port",
                "COM6  CP210x USB to UART Bridge (COM6)  [10C4:EA60]",
                "COM12  USB Serial Device (COM12)  [1546:01A7]  u-blox",
            ],
        )
        self.assertEqual(run(["ports"], ports=())[1], "No serial ports.\n")

    def test_the_port_is_found_named_and_closed(self):
        port = FakeReceiver()
        self.assertEqual(run(["rate"], port)[0], 0)
        self.assertEqual(port.opened, [("COM12", 9600)])
        self.assertTrue(port.closed)
        # Named, the port is not looked for, and the options go either side
        # of the command.
        for arguments, opened in (
            (["--port", "COM3", "--baud", "38400", "rate"], ("COM3", 38400)),
            (["rate", "-p", "COM3", "--baud", "4800"], ("COM3", 4800)),
            (["rate", "--port", "/dev/ttyUSB0"], ("/dev/ttyUSB0", 9600)),
        ):
            port = FakeReceiver()
            self.assertEqual(run(arguments, port, ports=())[0], 0)
            self.assertEqual(port.opened, [opened])

    def test_no_receiver_to_find(self):
        code, out, err = run(["rate"], ports=(ADAPTER,))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("ublox_gps: no u-blox receiver found on USB", err)

    def test_info(self):
        code, out, _ = run(["info"])
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [
                "Receiver on COM12",
                "  generation  u-blox 7",
                "  hardware    00070000",
                "  software    1.00 (59842)",
                "              PROTVER 14.00",
                "              GPS;SBAS;GLO;QZSS",
                "  port        USB",
                "  accepts     UBX NMEA RTCM",
                "  sends       UBX NMEA",
                "  rate        1 Hz, a fix every 1000 ms",
                "  model       portable",
                "  fix mode    2D or 3D",
                "  horizon     satellites below 5 degrees ignored",
                "  using       GPS SBAS QZSS",
                "  not using   GLONASS",
                "  antenna     OK, power on, gain 61%, noise 104",
                "  time        not known yet",
                "  now         no fix, 0 satellites used",
            ],
        )

    def test_info_with_a_fix_on_a_uart(self):
        port = FakeReceiver()
        port.settings[NAV_PVT] = pvt_with_fix()
        port.settings[CFG_PRT] = UART
        out = run(["info"], port)[1]
        self.assertIn("  port        UART1, 9600 baud\n", out)
        self.assertIn("  time        2026-12-02 12:35:19 UTC\n", out)
        self.assertIn("  now         3D fix, 8 satellites\n", out)
        self.assertIn("  position    48.117300, 11.516667\n", out)
        self.assertIn("  altitude    545.4 m above sea level\n", out)
        self.assertIn("  accuracy    2.5 m across, 3.9 m up and down\n", out)
        self.assertIn("  speed       0.5 km/h\n", out)

    def test_info_leaves_out_what_the_receiver_will_not_say(self):
        port = FakeReceiver()
        del port.settings[NAV_PVT]
        port.refuses.add(CFG_GNSS)
        with mock.patch.object(ublox_gps, "REPLY_TIMEOUT", 0.05):
            code, out, _ = run(["info"], port)
        self.assertEqual(code, 0)
        self.assertNotIn("using", out)
        self.assertIn("  now         not reported in one message by this receiver", out)

    def test_info_from_something_that_is_not_a_receiver(self):
        with mock.patch.object(ublox_gps, "REPLY_TIMEOUT", 0.05):
            code, out, err = run(["info"], FakeReceiver(silent=True))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("nothing on COM12 answered", err)

    def test_sats(self):
        code, out, _ = run(["sats"])
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), ["satellite", "signal", "elevation", "azimuth", "state"])
        self.assertEqual(lines[1].split(), ["GPS", "31", "0", "dBHz", "searching"])
        self.assertEqual(lines[3], "2 tracked or searched for, 0 used in the fix.")

    def test_sats_with_one_in_use_and_with_none(self):
        port = FakeReceiver()
        header = struct.pack("<IBBH", 0, 1, 3, 0)
        port.settings[NAV_SVINFO] = header + struct.pack("<BBBBBbhi", 0, 66, 0x0D, 7, 41, 57, 208, 0)
        lines = run(["sats"], port)[1].splitlines()
        self.assertEqual(lines[1].split(), ["GLONASS", "2", "41", "dBHz", "57", "208", "locked,", "used"])
        port.settings[NAV_SVINFO] = struct.pack("<IBBH", 0, 0, 3, 0)
        self.assertEqual(run(["sats"], port)[1], "The receiver is not looking at any satellite.\n")

    def test_rate_is_shown(self):
        port = FakeReceiver()
        self.assertEqual(run(["rate"], port)[1], "1 Hz, a fix every 1000 ms\n")
        self.assertEqual(port.payloads(CFG_RATE), [b""])

    def test_rate_is_set_with_the_frame_u_center_sends(self):
        port = FakeReceiver()
        code, out, _ = run(["rate", "5"], port)
        self.assertEqual(code, 0)
        self.assertEqual(out, f"5 Hz, a fix every 200 ms\n{ublox_gps.NOT_KEPT}\n")
        self.assertEqual(port.sent[1], bytes.fromhex("B5 62 06 08 06 00 C8 00 01 00 01 00 DE 6A"))
        self.assertEqual(port.payloads(CFG_RATE), [b"", bytes.fromhex("C8 00 01 00 01 00"), b""])

    def test_a_slow_rate(self):
        port = FakeReceiver()
        self.assertEqual(run(["rate", "0.5"], port)[1].splitlines()[0], "0.5 Hz, a fix every 2000 ms")

    def test_a_rate_the_receiver_refuses(self):
        port = FakeReceiver()
        port.refuses.add(CFG_RATE)
        code, out, err = run(["rate", "5"], port)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused", err)

    def test_a_rate_out_of_range_is_a_usage_error(self):
        for value in ("0", "50", "fast"):
            with self.subTest(value), self.assertRaises(SystemExit) as raised:
                run(["rate", value])
            self.assertEqual(raised.exception.code, 2)

    def test_model_is_shown_and_set(self):
        port = FakeReceiver()
        self.assertEqual(run(["model"], port)[1], "portable\n")
        code, out, _ = run(["model", "automotive"], port)
        self.assertEqual((code, out), (0, f"automotive\n{ublox_gps.NOT_KEPT}\n"))
        # Only the model's bit is set in the mask, so nothing else is touched.
        self.assertEqual(port.payloads(CFG_NAV5)[1], b"\x01\x00\x04" + bytes(33))
        self.assertEqual(run(["model"], port)[1], "automotive\n")

    def test_nmea_lists_what_this_port_sends(self):
        port = FakeReceiver()
        port.rates[SENTENCES["GSV"]][3] = 5
        code, out, _ = run(["nmea"], port)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "Sentences sent on this port, USB:")
        self.assertIn("  GGA  on", lines)
        self.assertIn("  GSV  every 5 fixes", lines)
        self.assertIn("  ZDA  off", lines)
        self.assertEqual(len(lines), 1 + len(SENTENCES))

    def test_nmea_turns_a_sentence_on_for_this_port_only(self):
        port = FakeReceiver()
        code, out, _ = run(["nmea", "zda", "on"], port)
        self.assertEqual(code, 0)
        self.assertEqual(out, f"On this port, ZDA is now on.\n{ublox_gps.NOT_KEPT}\n")
        self.assertEqual(port.payloads(CFG_MSG), [b"\xf0\x08\x01"])
        self.assertEqual(port.rates[SENTENCES["ZDA"]], [0, 0, 0, 1, 0, 0])
        self.assertIn("  ZDA  on", run(["nmea"], port)[1].splitlines())

    def test_nmea_off_and_every_so_many(self):
        port = FakeReceiver()
        self.assertEqual(run(["nmea", "GLL", "off"], port)[1].splitlines()[0], "On this port, GLL is now off.")
        self.assertEqual(
            run(["nmea", "GSV", "5"], port)[1].splitlines()[0],
            "On this port, GSV is now sent every 5 fixes.",
        )
        self.assertEqual(port.payloads(CFG_MSG), [b"\xf0\x01\x00", b"\xf0\x03\x05"])

    def test_nmea_wants_a_setting_it_understands(self):
        for arguments in (["nmea", "GSV"], ["nmea", "GSV", "sometimes"], ["nmea", "GSV", "256"]):
            port = FakeReceiver()
            code, out, err = run(arguments, port)
            self.assertEqual((code, out), (1, ""))
            self.assertTrue(err.startswith("ublox_gps: "))
            self.assertEqual(port.sent, [])

    def test_save(self):
        port = FakeReceiver()
        code, out, _ = run(["save"], port)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("Saved, "))
        # The frame u-center sends to save to every store.
        self.assertEqual(
            port.sent,
            [bytes.fromhex("B5 62 06 09 0D 00 00 00 00 00 FF FF 00 00 00 00 00 00 17 31 BF")],
        )

    def test_defaults(self):
        port = FakeReceiver()
        self.assertEqual(run(["defaults"], port)[0], 0)
        # And the one it sends to go back to the defaults.
        self.assertEqual(
            port.sent,
            [bytes.fromhex("B5 62 06 09 0D 00 FF FF 00 00 00 00 00 00 FF FF 00 00 17 2F AE")],
        )

    def test_save_falls_back_when_naming_the_stores_is_refused(self):
        port = FakeReceiver()
        port.names_no_stores = True
        code, out, _ = run(["save"], port)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("Saved, "))
        masks = bytes.fromhex("00000000 FFFF0000 00000000")
        self.assertEqual(port.payloads(CFG_CFG), [masks + b"\x17", masks])

    def test_a_save_refused_both_ways_fails(self):
        port = FakeReceiver()
        port.refuses.add(CFG_CFG)
        code, out, err = run(["save"], port)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused", err)
        self.assertEqual(len(port.sent), 2)

    def test_a_save_that_is_not_acknowledged_fails(self):
        with mock.patch.object(ublox_gps, "REPLY_TIMEOUT", 0.05):
            code, out, err = run(["save"], FakeReceiver(silent=True))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("did not acknowledge", err)

    def test_reset_sends_the_frame_u_center_sends_and_waits_for_nothing(self):
        port = FakeReceiver()
        code, out, _ = run(["reset", "cold"], port)
        self.assertEqual(code, 0)
        self.assertIn("cold start", out)
        self.assertEqual(port.sent, [bytes.fromhex("B5 62 06 04 04 00 FF FF 02 00 0E 61")])
        for kind, mask in (("hot", b"\x00\x00"), ("warm", b"\x01\x00")):
            port = FakeReceiver()
            run(["reset", kind], port)
            self.assertEqual(port.payloads(CFG_RST), [mask + b"\x02\x00"])

    def test_ubx_asks_and_prints_the_answer(self):
        code, out, _ = run(["ubx", "0a", "04"])
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "100 bytes")
        self.assertEqual(lines[1], "  31 2e 30 30 20 28 35 39 38 34 32 29 00 00 00 00")
        self.assertEqual(len(lines), 8)

    def test_ubx_on_a_setting(self):
        port = FakeReceiver()
        self.assertEqual(
            run(["ubx", "06", "08"], port)[1], "6 bytes\n  e8 03 01 00 01 00\nacknowledged\n"
        )
        self.assertEqual(run(["ubx", "0x06", "8", "c800", "0100", "0100"], port)[1], "acknowledged\n")
        self.assertEqual(port.payloads(CFG_RATE)[1], bytes.fromhex("C8 00 01 00 01 00"))

    def test_ubx_failures(self):
        code, _, err = run(["ubx", "0a", "zz"])
        self.assertEqual(code, 1)
        self.assertIn("in hex", err)
        code, _, err = run(["ubx", "100", "04"])
        self.assertIn("one byte each", err)
        code, _, err = run(["ubx", "01", "99", "--timeout", "0.05"])
        self.assertEqual(code, 1)
        self.assertIn("no answer within 0.05 seconds", err)
        port = FakeReceiver()
        port.refuses.add(CFG_RATE)
        self.assertIn("refused", run(["ubx", "06", "08"], port)[2])

    def test_raw_prints_what_arrives(self):
        frame = ubx_frame(*CFG_RATE, ANSWERS[CFG_RATE])
        port = FakeReceiver(stream=NO_FIX[:25] + b"$GPGLL,,,,,,V,N*00\r\n" + frame, hang_up=True)
        code, out, err = run(["raw"], port)
        self.assertEqual(
            out.splitlines(),
            [
                "$GPRMC,,V,,,,,,,,,,N*53",
                "$GPGLL,,,,,,V,N*00  (bad checksum)",
                "UBX 06 08  e8 03 01 00 01 00",
            ],
        )
        # Then the stand-in hangs up, which is what unplugging looks like.
        self.assertEqual(code, 1)
        self.assertIn("lost the port: the device is gone", err)
        self.assertTrue(port.closed)

    def test_raw_stops_at_a_count_or_a_time(self):
        code, out, _ = run(["raw", "--count", "3"], FakeReceiver(stream=CAPTURE))
        self.assertEqual((code, len(out.splitlines())), (0, 3))
        code, out, _ = run(["raw", "--seconds", "0.05"], FakeReceiver(stream=NO_FIX))
        self.assertEqual((code, len(out.splitlines())), (0, 5))
        self.assertEqual(run(["raw", "--seconds", "0.05"], FakeReceiver())[1], "")

    def test_watch(self):
        stream = b"".join(burst("123519.00") + burst("123520.00") + burst("123521.00"))
        code, out, _ = run(["watch", "--count", "2"], FakeReceiver(stream=stream))
        self.assertEqual(code, 0)
        first, second = out.splitlines()
        self.assertTrue(first.startswith("2026-12-02 12:35:19 UTC  3D fix  48.117300, 11.516667"))
        self.assertTrue(second.startswith("2026-12-02 12:35:20 UTC  3D fix"))

    def test_watch_without_a_fix(self):
        out = run(["watch", "--count", "2"], FakeReceiver(stream=CAPTURE))[1]
        self.assertEqual(out, "no time yet  no fix\n" * 2)

    def test_watch_as_json(self):
        stream = b"".join(burst("123519.00") + burst("123520.00"))
        out = run(["watch", "--json", "--count", "1"], FakeReceiver(stream=stream))[1]
        self.assertEqual(
            json.loads(out),
            {
                "time": "2026-12-02T12:35:19Z",
                "fix": "3d",
                "lat": 48.1173,
                "lon": 11.5166667,
                "alt_m": 545.4,
                "speed_kmh": 0.5,
                "course": 84.4,
                "sats_used": 8,
                "sats_in_view": 11,
                "hdop": 0.9,
                "pdop": 1.8,
                "vdop": 1.5,
            },
        )

    def test_fix_waits_past_the_seconds_without_one(self):
        stream = NO_FIX * 2 + b"".join(burst("123519.00") + burst("123520.00"))
        code, out, _ = run(["fix"], FakeReceiver(stream=stream))
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("2026-12-02 12:35:19 UTC  3D fix  48.117300, 11.516667"))
        self.assertEqual(len(out.splitlines()), 1)

    def test_fix_gives_up(self):
        code, out, err = run(["fix", "--timeout", "0.05"], FakeReceiver(stream=CAPTURE))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no fix within 0.05 seconds", err)

    def test_ctrl_c_is_a_quiet_way_to_stop(self):
        port = FakeReceiver()
        port.read = mock.Mock(side_effect=KeyboardInterrupt)
        code, out, err = run(["watch"], port)
        self.assertEqual((code, out, err), (0, "", ""))
        self.assertTrue(port.closed)

    def test_a_command_is_required(self):
        with self.assertRaises(SystemExit) as raised:
            run([])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
