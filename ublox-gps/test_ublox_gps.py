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
import os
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
        sentence(f"GPGGA,{clock},{place},1,04,0.90,545.4,M,46.9,M,,"),
        sentence("GPGSA,A,3,16,18,22,24,,,,,,,,,1.80,0.90,1.50"),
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


@contextlib.contextmanager
def no_keys():
    """A keyboard nobody types on, so that no test takes the real terminal."""
    yield lambda: ""


def run(arguments: list[str], port: FakeReceiver | None = None, ports=(USB,), keys=no_keys):
    """Run the command line against a stand-in. Returns exit code, stdout, stderr."""
    port = FakeReceiver() if port is None else port
    opened = []

    def opener(name: str, baud: int):
        opened.append((name, baud))
        return port

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = ublox_gps.main(
            arguments, opener=opener, lister=lambda: list(ports), out=out, keys=keys
        )
    port.opened = opened
    return code, out.getvalue(), err.getvalue()


# The line `sky` prints for the burst: the fix it carries, then what its
# listing held.
SKY_LINE_OF_THE_BURST = (
    "12:35:19 UTC  3D fix  48.117300, 11.516667  545.4 m  0.5 km/h  heading 84  "
    "HDOP 0.9  4 used, 4 of 11 heard, strongest 43 dBHz"
)


def sky_of_the_burst() -> list[str]:
    """What `sky` prints for the eleven satellites the burst lists.

    Four are heard: one high in the north west, one each at middle height in
    the north east and south west, and one low in the north west. A second in
    the south west at middle height is not, and neither are six low ones.
    """

    def row(label: str, *cells) -> str:
        return f"{label:<10}" + "".join(f"{cell:>5}" for cell in cells)

    names = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    return [
        "Signal when heard, in dBHz, by direction and elevation in degrees",
        row("", *names),
        row("60 to 90", ".", ".", ".", ".", ".", ".", ".", 40),
        row("30 to 60", ".", 42, ".", ".", ".", 39, ".", "."),
        row(" 0 to 30", "-", ".", "-", ".", "-", "-", "-", 43),
        "",
        "Share of looks heard, in percent",
        row("", *names),
        row("60 to 90", ".", ".", ".", ".", ".", ".", ".", 100),
        row("30 to 60", ".", 100, ".", ".", ".", 50, ".", "."),
        row(" 0 to 30", "-", ".", "-", ".", "-", "-", "-", 100),
        "",
        *ublox_gps.PICTURE_NOTE,
        "",
        *picture("Northern sky, signal when heard, in dBHz", NORTH_AXIS, NORTH_OF_THE_BURST),
        "",
        *picture("Southern sky, signal when heard, in dBHz", SOUTH_AXIS, SOUTH_OF_THE_BURST),
        "",
        *picture(
            "Northern sky, share of looks heard, in percent",
            NORTH_AXIS,
            {place: mark if mark == "-" else 100 for place, mark in NORTH_OF_THE_BURST.items()},
        ),
        "",
        *picture(
            "Southern sky, share of looks heard, in percent",
            SOUTH_AXIS,
            {place: mark if mark == "-" else 100 for place, mark in SOUTH_OF_THE_BURST.items()},
        ),
        "",
        "A dot is sky no satellite was listed in.",
        "A dash is sky where one was listed and never heard.",
    ]


# The line under each picture: a compass point under the left edge of every
# third column, ten characters in to clear the row labels, written out here
# so that the test holds the layout and does not just repeat the arithmetic.
NORTH_AXIS = " " * 10 + "W" + " " * 10 + "NW" + " " * 11 + "N" + " " * 10 + "NE" + " " * 11 + "E"
SOUTH_AXIS = " " * 10 + "E" + " " * 10 + "SE" + " " * 11 + "S" + " " * 10 + "SW" + " " * 11 + "W"

# Where the burst's satellites fall in the pictures, as the bottom of the row
# in degrees and the column counted from the left, and what shows there: the
# signal of one heard, or a dash for one not. The columns are 15 degrees, so
# in the northern picture column 0 begins at west, 270, and column 6 at north,
# and in the southern one column 0 begins at east, 90, and column 6 at south.
NORTH_OF_THE_BURST = {
    (54, 1): 40,  # 67 up at 296
    (36, 10): 42,  # 42 up at 67
    (0, 0): "-",  # 15 up at 270
    (0, 1): "-",  # 6 up at 292
    (0, 2): 43,  # 14 up at 311
    (0, 6): "-",  # 1 up at 10
}
SOUTH_OF_THE_BURST = {
    (54, 7): 39,  # 57 up at 208
    (36, 10): "-",  # 40 up at 246
    (18, 5): "-",  # 25 up at 170
    (0, 1): "-",  # 3 up at 111
    (0, 10): "-",  # 5 up at 244
}


def picture(title: str, axis: str, marks: dict) -> list[str]:
    """One half of the sky as `sky` draws it, all dots but for the marks."""
    lines = [title]
    for low in (72, 54, 36, 18, 0):
        cells = "".join(f"{marks.get((low, column), '.'):>4}" for column in range(12))
        lines.append(f"{low:>2} to {low + 18}  {cells}")
    return [*lines, axis]


class SkyTests(unittest.TestCase):
    @staticmethod
    def feed(sky: ublox_gps.Sky, lines) -> list:
        """Feed each sentence, given as a body or as a whole one in bytes."""
        told = []
        for line in lines:
            whole = line if isinstance(line, bytes) else sentence(line)
            told.append(sky.feed(whole.decode().strip()))
        return told

    def sky(self, *bodies: str) -> ublox_gps.Sky:
        """A sky fed these listings, with the second they end in ended."""
        sky = ublox_gps.Sky()
        self.feed(sky, bodies)
        sky.end_second()
        return sky

    def test_the_burst(self):
        sky = ublox_gps.Sky()
        self.feed(sky, burst())
        self.assertEqual(sky.end_second(), (11, 4, 43))
        self.assertEqual((sky.sentences, sky.looks, len(sky.satellites)), (3, 11, 11))
        # Middle height in the south west: two looks, one heard, at 39.
        self.assertEqual(sky.cells[(1, 5)], [2, 1, 39])
        self.assertEqual(sky.report(), sky_of_the_burst())

    def test_looks_are_counted_when_the_second_ends(self):
        sky = ublox_gps.Sky()
        self.assertEqual(self.feed(sky, burst()), [None] * 8)
        self.assertEqual(sky.looks, 0)
        sky.end_second()
        self.assertEqual(sky.looks, 11)
        # A second with no listing in it holds nothing to say.
        self.assertIsNone(sky.end_second())

    def test_a_listing_that_comes_round_again_ends_the_second(self):
        # With nothing that carries the time, as when only GSV is sent.
        sky = ublox_gps.Sky()
        told = self.feed(sky, burst()[4:7] * 2)
        self.assertEqual(told, [None, None, None, (11, 4, 43), None, None])
        self.assertEqual(sky.end_second(), (11, 4, 43))
        self.assertEqual(sky.looks, 22)

    def test_a_listing_joined_part_way_through_is_left_out(self):
        sky = ublox_gps.Sky()
        self.feed(sky, burst()[5:7])
        self.assertIsNone(sky.end_second())
        self.feed(sky, burst())
        self.assertEqual(sky.end_second(), (11, 4, 43))
        self.assertEqual(sky.looks, 11)

    def test_a_listing_missing_a_sentence_is_left_out(self):
        listing = burst()[4:7]
        sky = ublox_gps.Sky()
        self.feed(sky, [listing[0], listing[2]])
        self.assertIsNone(sky.end_second())
        # Nor is one whose sentences change system part way.
        self.feed(sky, [listing[0], sentence("GLGSV,2,2,05,70,30,090,35")])
        self.assertIsNone(sky.end_second())
        # Nor one whose count of sentences changes.
        self.feed(sky, [listing[0], sentence("GPGSV,2,2,05,70,30,090,35")])
        self.assertIsNone(sky.end_second())
        self.assertEqual((sky.sentences, sky.looks), (6, 0))

    def test_a_listing_with_nothing_heard_or_nothing_placed(self):
        sky = ublox_gps.Sky()
        self.feed(sky, ["GPGSV,1,1,02,05,10,090,,07,20,180,"])
        self.assertEqual(sky.end_second(), (2, 0, 0))
        self.feed(sky, ["GPGSV,1,1,01,04,,,28"])
        self.assertEqual(sky.end_second(), (0, 0, 0))

    def test_every_system_in_a_second_is_one_line(self):
        sky = ublox_gps.Sky()
        self.feed(sky, [*burst()[4:7], "GLGSV,1,1,02,70,30,090,35,71,10,200,"])
        self.assertEqual(sky.end_second(), (13, 5, 43))

    def test_the_line_for_a_listing_says_what_came_with_it(self):
        line = ublox_gps._listing
        nothing = ublox_gps.Fix()
        self.assertEqual(line(nothing, 2, 0, 0), "no time yet  no fix  0 of 2 heard")
        self.assertEqual(
            line(nothing, 0, 0, 0), "no time yet  no fix  no satellite placed in the sky yet"
        )
        timed = ublox_gps.Fix(time="12:35:19", sats_used=0)
        self.assertEqual(
            line(timed, 5, 2, 21), "12:35:19 UTC  no fix  2 of 5 heard, strongest 21 dBHz"
        )
        # Standing still: no heading, and here no height either.
        still = ublox_gps.Fix(
            time="12:35:19", fix="2d", lat=-33.85, lon=151.2, speed_kmh=0.0, sats_used=3, hdop=5.5
        )
        self.assertEqual(
            line(still, 6, 5, 30),
            "12:35:19 UTC  2D fix  -33.850000, 151.200000  0.0 km/h  HDOP 5.5  "
            "3 used, 5 of 6 heard, strongest 30 dBHz",
        )

    def test_looks_add_up_over_time(self):
        sky = self.sky(
            "GPGSV,1,1,01,16,45,090,30",
            "GPGSV,1,1,01,16,45,091,20",
            "GPGSV,1,1,01,16,46,091,",
            "GPGSV,1,1,01,16,46,092,25",
        )
        self.assertEqual((sky.looks, len(sky.satellites)), (4, 1))
        self.assertEqual(sky.cells, {(1, 2): [4, 3, 75]})
        report = sky.report()
        self.assertEqual(report[2].split(), ["60", "to", "90", *"." * 8])
        self.assertEqual(report[3].split(), ["30", "to", "60", ".", ".", "25", *"." * 5])
        self.assertEqual(report[9].split(), ["30", "to", "60", ".", ".", "75", *"." * 5])

    def test_where_the_directions_and_the_bands_meet(self):
        for azimuth, direction in ((0, 0), (22, 0), (23, 1), (337, 7), (338, 0), (360, 0)):
            sky = self.sky(f"GPGSV,1,1,01,01,10,{azimuth:03d},30")
            self.assertEqual(list(sky.cells), [(2, direction)], azimuth)
        for elevation, band in ((0, 2), (29, 2), (30, 1), (59, 1), (60, 0), (90, 0)):
            sky = self.sky(f"GPGSV,1,1,01,01,{elevation:02d},180,30")
            self.assertEqual(list(sky.cells), [(band, 4)], elevation)

    def test_where_the_pictures_rows_and_halves_meet(self):
        # Rows are 18 degrees and straight up belongs to the top one.
        for elevation, row in ((0, 0), (17, 0), (18, 1), (71, 3), (72, 4), (90, 4)):
            sky = self.sky(f"GPGSV,1,1,01,01,{elevation:02d},000,30")
            self.assertEqual(list(sky.fine), [(row, 0)], elevation)
        # Due west and due east each begin a picture: west the northern one,
        # east the southern, so the degree before each ends the other.
        for azimuth, name, across in (
            (270, "Northern", 0),
            (359, "Northern", 5),
            (0, "Northern", 6),
            (89, "Northern", 11),
            (90, "Southern", 0),
            (180, "Southern", 6),
            (269, "Southern", 11),
        ):
            report = self.sky(f"GPGSV,1,1,01,01,10,{azimuth:03d},30").report()
            title = f"{name} sky, signal when heard, in dBHz"
            bottom = report[report.index(title) + 5]
            marks = bottom.split()[3:]
            self.assertEqual(marks, ["."] * across + ["30"] + ["."] * (11 - across), azimuth)
            # And it is in that picture only.
            other = "Southern" if name == "Northern" else "Northern"
            elsewhere = report[report.index(f"{other} sky, signal when heard, in dBHz") + 5]
            self.assertEqual(elsewhere.split()[3:], ["."] * 12, azimuth)

    def test_a_satellite_overhead_marks_one_column_of_the_top_row(self):
        sky = self.sky("GPGSV,1,1,01,01,88,100,30", "GPGSV,1,1,01,01,89,250,")
        report = sky.report()
        top = report[report.index("Southern sky, share of looks heard, in percent") + 1]
        self.assertEqual(top.split()[3:], ["100", *"." * 9, "-", "."])

    def test_a_satellite_with_no_place_is_not_a_look(self):
        sky = self.sky("GPGSV,1,1,03,05,,,20,07,91,010,30,09,45,,30")
        self.assertEqual((sky.sentences, sky.looks, sky.cells), (1, 0, {}))

    def test_the_extra_field_of_newer_receivers_and_other_systems(self):
        sky = self.sky("GPGSV,1,1,01,02,45,090,33,1", "GAGSV,1,1,01,02,45,090,,7")
        self.assertEqual((sky.looks, len(sky.satellites)), (2, 2))
        self.assertEqual(sky.cells, {(1, 2): [2, 1, 33]})

    def test_a_satellite_listed_for_two_signals_is_one_look(self):
        # Heard on L1 and not on L2, it was heard: the sky that way is open.
        sky = ublox_gps.Sky()
        self.feed(sky, ["GPGSV,1,1,01,02,45,090,33,1", "GPGSV,1,1,01,02,45,090,,6"])
        self.assertEqual(sky.end_second(), (1, 1, 33))
        self.assertEqual(sky.cells, {(1, 2): [1, 1, 33]})
        # And the stronger of two heard signals is the one that counts.
        self.feed(sky, ["GPGSV,1,1,01,02,45,090,28,1", "GPGSV,1,1,01,02,45,090,36,6"])
        self.assertEqual(sky.end_second(), (1, 1, 36))
        self.assertEqual(sky.cells, {(1, 2): [2, 2, 69]})

    def test_other_sentences_are_not_listings(self):
        sky = ublox_gps.Sky()
        for line in NO_FIX.decode().split():
            sky.feed(line)
        sky.feed(sentence("PUBX,00").decode().strip())
        sky.end_second()
        self.assertEqual((sky.sentences, sky.looks), (0, 0))

    def test_durations_read_as_a_person_would_say_them(self):
        spoken = [ublox_gps._duration(seconds) for seconds in (90, 600, 5400, 43200)]
        self.assertEqual(spoken, ["90 seconds", "10 minutes", "90 minutes", "12.0 hours"])

    def test_durations_are_rounded_before_the_unit_is_chosen(self):
        edges = (0, 0.06, 9.94, 9.96, 119.4, 119.6, 7169, 7199)
        spoken = [ublox_gps._duration(seconds) for seconds in edges]
        self.assertEqual(
            spoken,
            [
                "0.0 seconds",
                "0.1 seconds",
                "9.9 seconds",
                "10 seconds",
                "119 seconds",
                "2 minutes",
                "119 minutes",
                "2.0 hours",
            ],
        )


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
        self.assertEqual((fix.sats_used, fix.sats_in_view), (4, 11))
        self.assertEqual((fix.hdop, fix.pdop, fix.vdop), (0.9, 1.8, 1.5))
        self.assertEqual(
            ublox_gps.describe(fix),
            "2026-12-02 12:35:19 UTC  3D fix  48.117300, 11.516667  545.4 m  "
            "0.5 km/h  4 satellites used, 11 in view  HDOP 0.9",
        )

    def test_the_second_arriving_can_be_read_before_it_ends(self):
        epochs = Epochs()
        for line in burst()[:7]:
            epochs.feed(line.decode().strip())
        early = epochs.so_far()
        self.assertEqual((early.fix, early.time, early.sats_used), ("3d", "12:35:19", 4))
        self.assertEqual(early.sats_in_view, 11)
        # Reading it disturbs nothing: the second still ends as it would have.
        early.lat = 0.0
        for line in burst()[7:] + burst("123520.00"):
            done = epochs.feed(line.decode().strip())
            if done is not None:
                self.assertAlmostEqual(done.lat, 48.1173)
                self.assertEqual(done.utc, "2026-12-02T12:35:19Z")
                break
        else:
            self.fail("the second never ended")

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
                "sats_used": 4,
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

    def test_sky_listens_for_a_while_and_shows_the_tables(self):
        stream = b"".join(burst()) * 2
        code, out, _ = run(["sky", "--minutes", "0.001"], FakeReceiver(stream=stream))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(
            lines[0], "Listening for 0.1 seconds, or until Ctrl+C, then showing the sky."
        )
        # A line for each second, then the tables.
        self.assertEqual(lines[1:3], [SKY_LINE_OF_THE_BURST] * 2)
        self.assertRegex(lines[3], r"^Listened for \d+\.\d seconds: 22 looks at 11 satellites\.$")
        self.assertEqual(lines[4], "")
        self.assertEqual(lines[5:], sky_of_the_burst())

    def test_sky_lines_follow_the_fix_from_second_to_second(self):
        stream = NO_FIX + b"".join(burst("123519.00") + burst("123520.00"))
        port = FakeReceiver(stream=stream, hang_up=True)
        lines = run(["sky"], port)[1].splitlines()
        self.assertEqual(lines[1], SKY_LINE_OF_THE_BURST)
        self.assertEqual(lines[2], SKY_LINE_OF_THE_BURST.replace("12:35:19", "12:35:20"))

    def test_sky_prints_one_line_a_second_for_every_system(self):
        glonass = sentence("GLGSV,1,1,02,70,30,090,35,71,10,200,")
        seconds = [burst(clock) for clock in ("123519.00", "123520.00")]
        stream = b"".join(b"".join(second[:7] + [glonass] + second[7:]) for second in seconds)
        lines = run(["sky"], FakeReceiver(stream=stream, hang_up=True))[1].splitlines()
        both = SKY_LINE_OF_THE_BURST.replace("4 of 11 heard", "5 of 13 heard")
        self.assertEqual(lines[1:3], [both, both.replace("12:35:19", "12:35:20")])
        self.assertIn("26 looks at 13 satellites", lines[3])

    def test_sky_lines_need_only_the_listing(self):
        only = sentence("GPGSV,1,1,02,05,10,090,31,07,20,180,")
        lines = run(["sky"], FakeReceiver(stream=only * 2, hang_up=True))[1].splitlines()
        self.assertEqual(lines[1:3], ["no time yet  no fix  1 of 2 heard, strongest 31 dBHz"] * 2)

    def test_sky_silent_prints_only_the_first_line_and_the_tables(self):
        stream = b"".join(burst()) * 2
        arguments = ["sky", "--silent", "--minutes", "0.001"]
        code, out, _ = run(arguments, FakeReceiver(stream=stream))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("Listening for 0.1 seconds"))
        self.assertIn("22 looks at 11 satellites", lines[1])
        self.assertEqual(lines[2], "")
        self.assertEqual(lines[3:], sky_of_the_burst())

    def test_sky_shows_what_it_has_on_ctrl_c(self):
        port = FakeReceiver()
        port.read = mock.Mock(side_effect=[b"".join(burst()), KeyboardInterrupt])
        code, out, err = run(["sky"], port)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0], "Listening until Ctrl+C, then showing the sky.")
        self.assertEqual(lines[1], SKY_LINE_OF_THE_BURST)
        self.assertIn("11 looks at 11 satellites", lines[2])
        self.assertEqual(lines[4:], sky_of_the_burst())

    def test_sky_stopped_before_any_listing_is_not_a_failure(self):
        # But it still says why there is nothing to show.
        port = FakeReceiver()
        port.read = mock.Mock(side_effect=[NO_FIX, KeyboardInterrupt])
        code, out, err = run(["sky"], port)
        self.assertEqual((code, out), (0, "Listening until Ctrl+C, then showing the sky.\n"))
        self.assertEqual(
            err,
            "ublox_gps: nothing to show, as no GSV sentences arrived, which is where "
            "the satellites' places come from. nmea GSV on turns them on.\n",
        )
        port = FakeReceiver()
        unplaced = sentence("GPGSV,1,1,01,04,,,28")
        port.read = mock.Mock(side_effect=[unplaced, KeyboardInterrupt])
        code, out, err = run(["sky", "--silent"], port)
        self.assertEqual(code, 0)
        self.assertIn("nothing to show, as the receiver placed no satellite", err)

    def test_sky_shows_what_it_has_so_far_on_p_and_carries_on(self):
        stream = b"".join(burst("123519.00") + burst("123520.00"))
        out = io.StringIO()
        pressed = []

        @contextlib.contextmanager
        def keys():
            def typed() -> str:
                # Other keys first, then p, once the first second's line is out.
                if SKY_LINE_OF_THE_BURST in out.getvalue() and not pressed:
                    pressed.append(True)
                    return "xPp"
                return ""

            yield typed

        port = FakeReceiver(stream=stream)
        with contextlib.redirect_stderr(io.StringIO()):
            code = ublox_gps.main(
                ["sky", "--minutes", "0.001"],
                opener=lambda name, baud: port,
                lister=lambda: [USB],
                out=out,
                keys=keys,
            )
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        report = sky_of_the_burst()
        self.assertEqual(lines[1], SKY_LINE_OF_THE_BURST)
        # Only the second that has ended: the next one is still arriving.
        self.assertRegex(
            lines[2], r"^Listened for \d+\.\d seconds so far: 11 looks at 11 satellites\.$"
        )
        at = 4 + len(report)
        self.assertEqual(lines[3:at], ["", *report])
        self.assertEqual(lines[at], "")
        # Then it goes on listening, and ends as it would have anyway.
        self.assertEqual(lines[at + 1], SKY_LINE_OF_THE_BURST.replace("12:35:19", "12:35:20"))
        self.assertRegex(lines[at + 2], r"^Listened for \d+\.\d seconds: 22 looks at 11 satellites\.$")
        self.assertEqual(lines[at + 3 :], ["", *report])

    def test_sky_p_before_any_look_says_so(self):
        port = FakeReceiver(stream=NO_FIX + b"".join(burst()), hang_up=True)
        typed = iter(["p"])

        @contextlib.contextmanager
        def keys():
            yield lambda: next(typed, "")

        lines = run(["sky"], port, keys=keys)[1].splitlines()
        self.assertRegex(lines[1], r"^Listened for \d+\.\d seconds so far: 0 looks at 0 satellites\.$")
        self.assertEqual(lines[2:4], ["", SKY_LINE_OF_THE_BURST])

    def test_sky_help_says_what_p_does(self):
        help_text = io.StringIO()
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(help_text):
            ublox_gps.build_parser().parse_args(["sky", "--help"])
        said = " ".join(help_text.getvalue().split())
        self.assertIn("press p to show what it has gathered so far", said)
        # And --silent does not claim to print nothing, now that p does.
        self.assertIn("only the tables, at the end or on p", said)

    def test_sky_shows_the_tables_on_a_second_ctrl_c(self):
        # One landing as the terminal is put back, after the first stopped it.
        @contextlib.contextmanager
        def keys():
            yield lambda: ""
            raise KeyboardInterrupt

        stream = b"".join(burst()) * 2
        code, out, err = run(["sky", "--minutes", "0.001"], FakeReceiver(stream=stream), keys=keys)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines()[5:], sky_of_the_burst())

    def test_keyboard_reads_nothing_unless_stdin_and_stdout_are_terminals(self):
        terminal = SimpleNamespace(isatty=lambda: True)
        # Not a terminal at all, none, and output going to a pager or a file,
        # where the keys are for the pager.
        for stdin, stdout in (
            (io.StringIO("p"), terminal),
            (None, terminal),
            (terminal, io.StringIO()),
            (terminal, None),
        ):
            with (
                mock.patch.object(ublox_gps.sys, "stdin", stdin),
                mock.patch.object(ublox_gps.sys, "stdout", stdout),
                ublox_gps.keyboard() as typed,
            ):
                self.assertEqual(typed(), "")

    def console(self, *pressed: str):
        """A Windows console with these characters waiting, as msvcrt gives
        them: an arrow key, for one, as two."""
        waiting = list(pressed)
        console = SimpleNamespace(
            kbhit=lambda: bool(waiting),
            getwch=lambda: waiting.pop(0) if waiting else self.fail("getwch would wait"),
        )
        patch = mock.patch.object(ublox_gps, "msvcrt", console)
        patch.start()
        self.addCleanup(patch.stop)
        return waiting

    def test_console_keys_drop_arrow_and_function_keys(self):
        # Down arrow is "\xe0P", Ctrl+Left "\xe0s", F12 "\xe0\x86" and F1 "\x00;".
        self.console("x", "\xe0", "P", "\xe0", "s", "\xe0", "\x86", "\x00", ";", "p")
        self.assertEqual(ublox_gps._console_keys(), "xp")

    def test_console_keys_take_a_grave_a_alone_without_waiting(self):
        # The unshifted 0 key on a French keyboard, which getwch gives as
        # "\xe0" with nothing after it.
        waiting = self.console("\xe0")
        self.assertEqual(ublox_gps._console_keys(), "\xe0")
        self.assertEqual(waiting, [])

    def test_console_keys_keep_a_key_typed_just_after_a_grave_a(self):
        self.console("\xe0", "p")
        self.assertEqual(ublox_gps._console_keys(), "\xe0p")
        # Even when that key is an arrow or function key, which is dropped
        # whole: here a grave a, Alt+F9, another, Down arrow and two more.
        self.console("\xe0", "\x00", "p", "\xe0", "\xe0", "P", "\xe0", "\xe0")
        self.assertEqual(ublox_gps._console_keys(), "\xe0\xe0\xe0\xe0")
        self.console("\xe0", "\x03")
        with self.assertRaises(KeyboardInterrupt):
            ublox_gps._console_keys()

    def test_keyboard_drops_what_a_console_had_before_the_run(self):
        terminal = SimpleNamespace(isatty=lambda: True)
        waiting = self.console("p")
        with (
            mock.patch.object(ublox_gps.sys, "stdin", terminal),
            mock.patch.object(ublox_gps.sys, "stdout", terminal),
            ublox_gps.keyboard() as typed,
        ):
            self.assertEqual(typed(), "")
            waiting.append("p")
            self.assertEqual(typed(), "p")

    def test_escapes_hide_keys_that_are_not_characters(self):
        # Alt+p, keypad 0 in application mode, Up arrow, F5 and Escape alone.
        typed = "\x1bp\x1bOp\x1b[A\x1b[15~x\x1b"
        self.assertEqual(ublox_gps.ESCAPES.sub("", typed), "x")

    def test_console_keys_stop_on_ctrl_c(self):
        self.console("\x03")
        with self.assertRaises(KeyboardInterrupt):
            ublox_gps._console_keys()

    def terminal(self, foreground: bool = True):
        """A new terminal standing in for stdin and stdout, with this
        process in the foreground of it or not. Returns the end a person
        types into, the terminal's settings as they were, and the stand-in
        for tcgetpgrp, whose answer moves the process."""
        import termios

        main, other = os.openpty()
        terminal = os.fdopen(other, "r")
        self.addCleanup(terminal.close)
        self.addCleanup(os.close, main)
        group = mock.Mock(return_value=os.getpgrp() + (0 if foreground else 1))
        for patch in (
            mock.patch.object(ublox_gps.sys, "stdin", terminal),
            mock.patch.object(ublox_gps.sys, "stdout", terminal),
            mock.patch.object(ublox_gps.os, "tcgetpgrp", group),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        return main, termios.tcgetattr(other), group

    @staticmethod
    def type_into(main: int, fd: int, keys: bytes) -> None:
        """Type at the terminal, and wait for it to arrive, which Linux
        hands on from one end to the other a moment later."""
        import select

        os.write(main, keys)
        select.select([fd], [], [], 5)

    @staticmethod
    def cbreak(fd: int) -> bool:
        import termios

        return not termios.tcgetattr(fd)[3] & (termios.ICANON | termios.ECHO)

    @unittest.skipUnless(ublox_gps.termios is not None and hasattr(os, "openpty"), "needs a terminal")
    def test_keyboard_reads_keys_at_a_terminal_and_puts_it_back(self):
        import termios

        main, before, _ = self.terminal()
        fd = ublox_gps.sys.stdin.fileno()
        with ublox_gps.keyboard() as typed:
            self.assertEqual(typed(), "")
            # Taken as pressed, without waiting for Enter.
            self.type_into(main, fd, b"p")
            self.assertEqual(typed(), "p")
            self.assertEqual(typed(), "")
            self.assertTrue(self.cbreak(fd))
        self.assertEqual(termios.tcgetattr(fd), before)

    @unittest.skipUnless(ublox_gps.termios is not None and hasattr(os, "openpty"), "needs a terminal")
    def test_keyboard_started_in_the_background_takes_the_terminal_on_fg(self):
        # As with & and then fg.
        import termios

        main, before, group = self.terminal(foreground=False)
        fd = ublox_gps.sys.stdin.fileno()
        with ublox_gps.keyboard() as typed:
            # Not waited for: a line at a time, as the terminal still is, it
            # cannot be read until Enter.
            os.write(main, b"x")
            self.assertEqual(typed(), "")
            self.assertEqual(termios.tcgetattr(fd), before)
            group.return_value = os.getpgrp()
            typed()
            self.assertTrue(self.cbreak(fd))
            self.type_into(main, fd, b"p")
            self.assertEqual(typed(), "p")
        self.assertEqual(termios.tcgetattr(fd), before)

    @unittest.skipUnless(ublox_gps.termios is not None and hasattr(os, "openpty"), "needs a terminal")
    def test_keyboard_takes_the_terminal_again_after_a_stop(self):
        # A shell puts its own settings back when a job is stopped with
        # Ctrl+Z, and leaves them when the job is brought back with fg.
        import termios

        main, before, _ = self.terminal()
        fd = ublox_gps.sys.stdin.fileno()
        with ublox_gps.keyboard() as typed:
            termios.tcsetattr(fd, termios.TCSANOW, before)
            typed()
            self.assertTrue(self.cbreak(fd))
            self.type_into(main, fd, b"p")
            self.assertEqual(typed(), "p")
        self.assertEqual(termios.tcgetattr(fd), before)

    @unittest.skipUnless(ublox_gps.termios is not None and hasattr(os, "openpty"), "needs a terminal")
    def test_keyboard_stops_touching_a_terminal_once_moved_to_the_background(self):
        # As with Ctrl+Z and then bg part way through a run. Reading the
        # terminal or changing its settings would stop the process from
        # there, and as the job stops the shell puts its own settings back,
        # which this must not take for a terminal to take over.
        import termios

        main, before, group = self.terminal()
        fd = ublox_gps.sys.stdin.fileno()
        set_terminal = termios.tcsetattr
        with (
            mock.patch.object(ublox_gps.termios, "tcsetattr", wraps=set_terminal) as tcsetattr,
            mock.patch.object(ublox_gps.tty, "setcbreak", wraps=ublox_gps.tty.setcbreak) as setcbreak,
            ublox_gps.keyboard() as typed,
        ):
            setcbreak.reset_mock()
            group.return_value = os.getpgrp() + 1
            set_terminal(fd, termios.TCSANOW, before)
            self.assertEqual(typed(), "")
            setcbreak.assert_not_called()
            # Back in the foreground, it takes the terminal again.
            group.return_value = os.getpgrp()
            typed()
            setcbreak.assert_called_once()
            self.type_into(main, fd, b"p")
            self.assertEqual(typed(), "p")
            group.return_value = os.getpgrp() + 1
        tcsetattr.assert_not_called()
        # The shell would put its own settings back. Here, nobody has.
        set_terminal(fd, termios.TCSADRAIN, before)

    @unittest.skipUnless(ublox_gps.termios is not None and hasattr(os, "openpty"), "needs a terminal")
    def test_keyboard_lets_a_background_job_stop_on_setting_the_terminal(self):
        # Holding back the signal that would stop it would let a job moved to
        # the background at the last moment put its settings over the shell's.
        import signal

        self.terminal()
        held = []
        real = signal.pthread_sigmask

        def watch(how, signals):
            if how == signal.SIG_BLOCK:
                held.extend(signals)
            return real(how, signals)

        watched = mock.patch.object(ublox_gps.signal, "pthread_sigmask", watch)
        with watched, ublox_gps.keyboard() as typed:
            typed()
        self.assertIn(signal.SIGTTIN, held)
        self.assertNotIn(signal.SIGTTOU, held)

    @unittest.skipUnless(ublox_gps.termios is not None and hasattr(os, "openpty"), "needs a terminal")
    def test_keyboard_gives_up_on_a_broken_terminal_without_failing(self):
        import termios

        main, before, _ = self.terminal()
        fd = ublox_gps.sys.stdin.fileno()
        broken = OSError(5, "Input/output error")
        with ublox_gps.keyboard() as typed:
            self.type_into(main, fd, b"p")
            with mock.patch.object(ublox_gps.os, "read", side_effect=broken) as read:
                self.assertEqual(typed(), "")
                self.assertEqual(typed(), "")
            # Once is enough to stop trying.
            self.assertEqual(read.call_count, 1)
        self.assertEqual(termios.tcgetattr(fd), before)
        # Nor does setting it back fail the run when that goes wrong.
        failing = mock.patch.object(ublox_gps.termios, "tcsetattr", side_effect=termios.error(5, "gone"))
        with failing, ublox_gps.keyboard():
            pass

    def test_sky_minutes_must_be_a_real_length_of_time(self):
        for minutes in ("nan", "inf", "0", "-1"):
            with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
                run(["sky", "--minutes", minutes])
            self.assertEqual(raised.exception.code, 2, minutes)

    def test_output_that_stops_being_read_is_not_a_lost_port(self):
        class Closed(io.StringIO):
            def write(self, text: str) -> int:
                if "heard" in text:
                    raise BrokenPipeError(32, "Broken pipe")
                return super().write(text)

        port = FakeReceiver(stream=b"".join(burst()) * 3)
        closed, err = Closed(), io.StringIO()
        with contextlib.redirect_stderr(err):
            code = ublox_gps.main(
                ["sky"], opener=lambda name, baud: port, lister=lambda: [USB], out=closed, keys=no_keys
            )
        self.assertEqual((code, err.getvalue()), (1, ""))
        self.assertTrue(port.closed)
        self.assertEqual(closed.getvalue(), "Listening until Ctrl+C, then showing the sky.\n")

    def test_sky_shows_what_it_has_when_the_port_is_lost(self):
        port = FakeReceiver(stream=b"".join(burst()), hang_up=True)
        code, out, err = run(["sky"], port)
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines()[4:], sky_of_the_burst())
        self.assertIn("lost the port", err)

    def test_sky_needs_the_sentences_that_list_satellites(self):
        code, out, err = run(["sky", "--minutes", "0.001"], FakeReceiver(stream=NO_FIX * 2))
        self.assertEqual(code, 1)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("no GSV sentences arrived", err)

    def test_sky_needs_satellites_with_a_place(self):
        stream = sentence("GPGSV,1,1,01,04,,,28")
        code, out, err = run(["sky", "--minutes", "0.001"], FakeReceiver(stream=stream))
        self.assertEqual(code, 1)
        self.assertEqual(
            out.splitlines()[1:], ["no time yet  no fix  no satellite placed in the sky yet"]
        )
        self.assertIn("the receiver placed no satellite in the sky", err)

    def test_a_command_is_required(self):
        with self.assertRaises(SystemExit) as raised:
            run([])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
