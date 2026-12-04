#!/usr/bin/env python3
"""Talk to a u-blox GPS receiver on a serial port.

Reads the position, time and satellites the receiver reports, shows what it
is and how it is set up, and changes the few settings worth changing.

    python ublox_gps.py watch
    python ublox_gps.py info
    python ublox_gps.py rate 5

A u-blox receiver speaks two protocols on the same port at once, and this
uses each for what it is good at:

- NMEA, lines of text such as ``$GPGGA,...*48``, which the receiver sends
  unasked once a second. ``watch``, ``fix``, ``raw`` and ``sky`` only listen
  to these, and send nothing.
- UBX, binary frames: two sync bytes, a class and an id, a length, a payload
  and a two byte checksum. A frame with an empty payload asks for the current
  value of a setting, and one with a payload sets it. A setting is answered
  with ACK-ACK or ACK-NAK. ``info``, ``sats`` and the bare forms of ``rate``,
  ``model`` and ``nmea`` only ask. ``rate``, ``model`` and ``nmea`` with a
  value, and ``save``, ``defaults`` and ``reset``, change the receiver.

The message layouts are those of the u-blox 6 and u-blox 7 protocol
specifications, which agree on all of them but two that came with the 7:
NAV-PVT, the whole fix in one message, and CFG-GNSS, the satellite systems in
use. The frames that ask, and the ones that set the rate, the model and the
sentences, were checked against a u-blox 7 on its own USB port. The ones
behind ``save``, ``defaults`` and ``reset`` have been sent only to the
stand-in in the tests. A receiver that does not know a message leaves it
unanswered or refuses it, which an older one does with those two and a newer
one may with others.

pyserial opens the port and is the only thing here that is not standard
library. It is imported if present, so everything but opening a real port,
the tests included, works without it.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import signal
import struct
import sys
import time
from collections import deque
from dataclasses import asdict, dataclass, replace

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None

# What reads a key the moment it is pressed: msvcrt on Windows, termios
# everywhere else. Each platform has only one of them.
try:
    import msvcrt
except ImportError:
    msvcrt = None
try:
    import select
    import termios
    import tty
except ImportError:
    termios = None

# The USB vendor id of u-blox, which is how a receiver on its own USB port is
# told from every other serial port. One behind a USB to UART adapter carries
# the adapter's id instead and has to be named with --port.
UBLOX_VID = 0x1546

# What a u-blox UART talks at until told otherwise. A receiver on its own USB
# port ignores the baud rate altogether.
DEFAULT_BAUD = 9600

# How long one read of the port waits for a byte. Short, so Ctrl+C and the
# deadlines below are noticed promptly.
READ_TIMEOUT = 0.1
# How long to wait for the answer to a UBX frame. The receiver answers in a
# few milliseconds; this allows for a port that is slow to hand them over.
REPLY_TIMEOUT = 1.5
# A request for a setting is answered with the setting and then an ACK-ACK.
# The ACK is waited for this long after the setting, so that it is not still
# on its way when the next frame is sent and mistaken for that one's answer.
ACK_GRACE = 0.25

SYNC = b"\xb5\x62"
# Longer than any frame used here. A length above it means the sync bytes
# were noise.
MAX_UBX_PAYLOAD = 2048
# NMEA allows 82 characters a sentence. Some receivers run over, so this is
# only where a "$" with no line end after it is given up on.
MAX_NMEA = 256

CFG_CLASS = 0x06
ACK_ACK = (0x05, 0x01)
ACK_NAK = (0x05, 0x00)
CFG_PRT = (0x06, 0x00)
CFG_MSG = (0x06, 0x01)
CFG_RST = (0x06, 0x04)
CFG_RATE = (0x06, 0x08)
CFG_CFG = (0x06, 0x09)
CFG_NAV5 = (0x06, 0x24)
CFG_GNSS = (0x06, 0x3E)
MON_VER = (0x0A, 0x04)
MON_HW = (0x0A, 0x09)
NAV_PVT = (0x01, 0x07)
NAV_SVINFO = (0x01, 0x30)

# The class every standard NMEA sentence has in CFG-MSG, and the id of each.
NMEA_CLASS = 0xF0
SENTENCES = {
    "GGA": 0x00,
    "GLL": 0x01,
    "GSA": 0x02,
    "GSV": 0x03,
    "RMC": 0x04,
    "VTG": 0x05,
    "GRS": 0x06,
    "GST": 0x07,
    "ZDA": 0x08,
    "GBS": 0x09,
    "DTM": 0x0A,
    "GNS": 0x0D,
}

PORT_NAMES = {0: "I2C", 1: "UART1", 2: "UART2", 3: "USB", 4: "SPI"}
PROTOCOLS = ((0x01, "UBX"), (0x02, "NMEA"), (0x04, "RTCM"))

# CFG-NAV5's dynamic platform models: what the receiver assumes about how the
# antenna moves, which decides how hard it smooths. There is no model 1.
MODELS = {
    "portable": 0,
    "stationary": 2,
    "pedestrian": 3,
    "automotive": 4,
    "sea": 5,
    "airborne1g": 6,
    "airborne2g": 7,
    "airborne4g": 8,
}
FIX_MODES = {1: "2D only", 2: "3D only", 3: "2D or 3D"}
SYSTEMS = {
    0: "GPS",
    1: "SBAS",
    2: "Galileo",
    3: "BeiDou",
    4: "IMES",
    5: "QZSS",
    6: "GLONASS",
}
# The start of MON-VER's hardware version, which is the only place the
# receiver says which generation of chip it is.
GENERATIONS = {"0004": "u-blox 6", "0007": "u-blox 7", "0008": "u-blox 8"}
ANTENNA_STATUS = {0: "starting", 1: "unknown", 2: "OK", 3: "short", 4: "open"}
ANTENNA_POWER = {0: "off", 1: "on", 2: "unknown"}
PVT_FIX = {
    0: "no fix",
    1: "dead reckoning",
    2: "2D fix",
    3: "3D fix",
    4: "fix with dead reckoning",
    5: "time only",
}
CHANNEL_STATE = {
    0: "idle",
    1: "searching",
    2: "acquired",
    3: "unusable",
    4: "code locked",
    5: "locked",
    6: "locked",
    7: "locked",
}

# CFG-CFG's three masks select sections of the configuration. This is every
# section, as u-center sends it.
ALL_SECTIONS = 0x0000FFFF
# CFG-CFG's optional last byte names the stores to act on: battery backed
# memory, flash, an EEPROM beside the module, and SPI flash. A board has some
# of these and seldom all, and u-center names all four the same way.
EVERY_STORE = 0x17
# CFG-RST: what the receiver is made to forget, and how it restarts. The mode
# restarts the positioning part only, so a receiver on its own USB port stays
# on the bus and the port stays open.
RESTARTS = {"hot": 0x0000, "warm": 0x0001, "cold": 0xFFFF}
RESTART_GNSS_ONLY = 0x02

NOT_KEPT = "This lasts until the receiver loses power. Run save to keep it."


class Failure(Exception):
    """Something to tell the user and exit 1 over."""


class NoReply(Exception):
    """The receiver did not answer a UBX frame in time."""


class Refused(Exception):
    """The receiver answered a UBX frame with ACK-NAK."""


class Malformed(Exception):
    """A UBX payload is shorter than its message is specified to be."""


# Framing


def ubx_checksum(body: bytes) -> bytes:
    """The two checksum bytes for a frame's class, id, length and payload."""
    a = b = 0
    for byte in body:
        a = (a + byte) & 0xFF
        b = (b + a) & 0xFF
    return bytes((a, b))


def ubx_frame(cls: int, msg_id: int, payload: bytes = b"") -> bytes:
    body = struct.pack("<BBH", cls, msg_id, len(payload)) + payload
    return SYNC + body + ubx_checksum(body)


def nmea_checksum(body: str) -> str:
    """The checksum of what lies between a sentence's "$" and its "*"."""
    value = 0
    for char in body:
        value ^= ord(char)
    return f"{value:02X}"


def nmea_valid(text: str) -> bool:
    if len(text) < 4 or text[0] != "$" or text[-3] != "*":
        return False
    return text[-2:].upper() == nmea_checksum(text[1:-3])


def nmea_fields(text: str) -> list[str]:
    """The comma separated fields of a valid sentence, its name first."""
    return text[1:-3].split(",")


@dataclass(frozen=True)
class Nmea:
    text: str
    valid: bool


@dataclass(frozen=True)
class Ubx:
    cls: int
    id: int
    payload: bytes


def _printable(data: bytes) -> bool:
    return all(0x20 <= byte <= 0x7E for byte in data)


class Splitter:
    """Cuts the bytes a receiver sends into NMEA sentences and UBX frames.

    Both arrive mixed on the one port, sometimes with noise between them, and
    a read can end anywhere, so bytes are kept until what they begin is whole.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Nmea | Ubx]:
        self._buffer += data
        items = []
        while True:
            item = self._next()
            if item is None:
                return items
            items.append(item)

    def _next(self) -> Nmea | Ubx | None:
        buffer = self._buffer
        while True:
            dollar = buffer.find(b"$")
            sync = buffer.find(SYNC)
            if dollar < 0 and sync < 0:
                # Nothing begins here. A last 0xB5 may be half of a sync.
                keep = 1 if buffer.endswith(SYNC[:1]) else 0
                del buffer[: len(buffer) - keep]
                return None
            if sync < 0 or 0 <= dollar < sync:
                del buffer[:dollar]
                end = buffer.find(b"\n")
                body = buffer[1:end] if end >= 0 else buffer[1:]
                # The line ends "\r\n", and a read can end between the two.
                if body.endswith(b"\r"):
                    body = body[:-1]
                if not _printable(body) or len(body) > MAX_NMEA:
                    # Not a sentence: this "$" was noise, or a byte of a
                    # damaged frame. Look again from the byte after it.
                    del buffer[:1]
                    continue
                if end < 0:
                    return None
                del buffer[: end + 1]
                text = "$" + body.decode("ascii")
                return Nmea(text, nmea_valid(text))
            del buffer[:sync]
            if len(buffer) < 6:
                return None
            length = buffer[4] | buffer[5] << 8
            if length > MAX_UBX_PAYLOAD:
                del buffer[:2]
                continue
            total = length + 8
            if len(buffer) < total:
                return None
            frame = bytes(buffer[:total])
            if ubx_checksum(frame[2:-2]) != frame[-2:]:
                del buffer[:2]
                continue
            del buffer[:total]
            return Ubx(frame[2], frame[3], frame[6:-2])


# NMEA: from sentences to a fix


@dataclass
class Fix:
    """What one second's worth of sentences said."""

    date: str | None = None
    time: str | None = None
    fix: str = "none"
    lat: float | None = None
    lon: float | None = None
    alt_m: float | None = None
    speed_kmh: float | None = None
    course: float | None = None
    sats_used: int | None = None
    sats_in_view: int | None = None
    hdop: float | None = None
    pdop: float | None = None
    vdop: float | None = None

    @property
    def utc(self) -> str | None:
        """The time as ISO 8601, with the date when the receiver knows it."""
        if self.time is None:
            return None
        if self.date is None:
            return f"{self.time}Z"
        return f"{self.date}T{self.time}Z"

    def as_dict(self) -> dict:
        values = asdict(self)
        del values["date"]
        values["time"] = self.utc
        return values


def _number(text: str, kind=float):
    try:
        return kind(text)
    except ValueError:
        return None


def _dop(text: str) -> float | None:
    """A dilution of precision. u-blox sends 99.99 for one it cannot work out."""
    value = _number(text)
    return None if value is None or value >= 99 else value


def _degrees(value: str, hemisphere: str) -> float | None:
    """NMEA's ddmm.mmmm and a hemisphere letter, as signed decimal degrees."""
    if hemisphere not in ("N", "S", "E", "W"):
        return None
    dot = value.find(".")
    if dot < 0:
        dot = len(value)
    if dot < 3:
        return None
    try:
        degrees = int(value[: dot - 2]) + float(value[dot - 2 :]) / 60
    except ValueError:
        return None
    return round(-degrees if hemisphere in "SW" else degrees, 7)


def _clock(text: str) -> str | None:
    """NMEA's hhmmss.ss as hh:mm:ss, keeping a fraction that is not zero."""
    if len(text) < 6 or not text[:6].isdigit():
        return None
    clock = f"{text[:2]}:{text[2:4]}:{text[4:6]}"
    fraction = text[6:].rstrip("0")
    return clock + fraction if len(fraction) > 1 else clock


def _date(text: str) -> str | None:
    """NMEA's ddmmyy as yyyy-mm-dd. GPS began in 1980, so 80 to 99 are 19xx."""
    if len(text) != 6 or not text.isdigit():
        return None
    century = "19" if text[4:] >= "80" else "20"
    return f"{century}{text[4:]}-{text[2:4]}-{text[:2]}"


# Sentences that can come more than once in a second, so that seeing one
# again does not mean a new second has begun.
REPEATING = {"GSA", "GSV", "TXT"}


class Epochs:
    """Gathers sentences into one Fix for each second the receiver reports.

    A receiver sends its sentences in a burst for each fix. A burst has ended
    when a sentence carries a different time from the last, or, before the
    receiver knows the time, when a kind of sentence comes round again.
    """

    def __init__(self) -> None:
        self._begin()

    def _begin(self) -> None:
        self._fix = Fix()
        self._valid = False
        self._dimensions = 0
        self._seen: set[str] = set()
        self._stamp: str | None = None
        self._in_view: dict[str, int] = {}

    def feed(self, text: str) -> Fix | None:
        """Take one valid sentence. Returns the fix it shows to be complete."""
        fields = nmea_fields(text)
        name = fields[0]
        if len(name) != 5:
            return None
        talker, kind = name[:2], name[2:]
        handler = {
            "GGA": self._gga,
            "RMC": self._rmc,
            "GLL": self._gll,
            "GSA": self._gsa,
            "GSV": self._gsv,
            "VTG": self._vtg,
            "ZDA": self._zda,
        }.get(kind)
        if handler is None:
            return None
        stamp = self._stamp_of(kind, fields)
        moved_on = stamp and self._stamp and stamp != self._stamp
        came_round = kind in self._seen and kind not in REPEATING
        done = self._end() if moved_on or came_round else None
        self._seen.add(kind)
        if stamp:
            self._stamp = stamp
        handler(fields, talker)
        return done

    def _end(self) -> Fix:
        fix = self._settled(self._fix)
        self._begin()
        return fix

    def _settled(self, fix: Fix) -> Fix:
        """Fill in what only the sentences taken together can say."""
        if self._valid:
            fix.fix = {2: "2d", 3: "3d"}.get(self._dimensions, "yes")
        if self._in_view:
            fix.sats_in_view = sum(self._in_view.values())
        return fix

    def so_far(self) -> Fix:
        """What the second now arriving adds up to, before it has ended."""
        return self._settled(replace(self._fix))

    @staticmethod
    def _stamp_of(kind: str, fields: list[str]) -> str | None:
        index = {"GGA": 1, "RMC": 1, "ZDA": 1, "GNS": 1, "GLL": 5}.get(kind)
        if index is None or len(fields) <= index:
            return None
        return fields[index] or None

    def _position(self, fields: list[str]) -> None:
        lat = _degrees(fields[0], fields[1])
        lon = _degrees(fields[2], fields[3])
        if lat is not None and lon is not None:
            self._fix.lat, self._fix.lon = lat, lon

    def _gga(self, fields: list[str], _talker: str) -> None:
        if len(fields) < 10:
            return
        fix = self._fix
        fix.time = fix.time or _clock(fields[1])
        if _number(fields[6], int):
            self._valid = True
            self._position(fields[2:6])
        fix.sats_used = _number(fields[7], int)
        fix.hdop = _dop(fields[8])
        fix.alt_m = _number(fields[9])

    def _rmc(self, fields: list[str], _talker: str) -> None:
        if len(fields) < 10:
            return
        fix = self._fix
        fix.time = fix.time or _clock(fields[1])
        fix.date = _date(fields[9])
        if fields[2] == "A":
            self._valid = True
            self._position(fields[3:7])
        knots = _number(fields[7])
        if knots is not None:
            fix.speed_kmh = round(knots * 1.852, 2)
        fix.course = _number(fields[8])

    def _gll(self, fields: list[str], _talker: str) -> None:
        if len(fields) < 7:
            return
        self._fix.time = self._fix.time or _clock(fields[5])
        if fields[6] == "A":
            self._valid = True
            self._position(fields[1:5])

    def _gsa(self, fields: list[str], _talker: str) -> None:
        if len(fields) < 18:
            return
        self._dimensions = max(self._dimensions, _number(fields[2], int) or 0)
        self._fix.pdop = _dop(fields[15])
        self._fix.hdop = self._fix.hdop or _dop(fields[16])
        self._fix.vdop = _dop(fields[17])

    def _gsv(self, fields: list[str], talker: str) -> None:
        # Each system's satellites come as a numbered run of sentences, every
        # one repeating the count for that system, so the first is enough.
        if len(fields) >= 4 and fields[2] == "1":
            count = _number(fields[3], int)
            if count is not None:
                self._in_view[talker] = count

    def _vtg(self, fields: list[str], _talker: str) -> None:
        if len(fields) >= 8 and self._fix.speed_kmh is None:
            self._fix.speed_kmh = _number(fields[7])

    def _zda(self, fields: list[str], _talker: str) -> None:
        if len(fields) < 5:
            return
        self._fix.time = self._fix.time or _clock(fields[1])
        if all(field.isdigit() for field in fields[2:5]):
            day, month, year = (int(field) for field in fields[2:5])
            self._fix.date = f"{year:04d}-{month:02d}-{day:02d}"


def _place(fix: Fix) -> list[str]:
    """The kind of fix, then where it is, how high and how fast."""
    parts = [{"2d": "2D fix", "3d": "3D fix"}.get(fix.fix, "fix")]
    if fix.lat is not None and fix.lon is not None:
        parts.append(f"{fix.lat:.6f}, {fix.lon:.6f}")
    if fix.alt_m is not None:
        parts.append(f"{fix.alt_m:.1f} m")
    if fix.speed_kmh is not None:
        parts.append(f"{fix.speed_kmh:.1f} km/h")
    return parts


def describe(fix: Fix) -> str:
    """One line for a person: the time, then the fix or the lack of one."""
    if fix.time is None:
        parts = ["no time yet"]
    elif fix.date is None:
        parts = [f"{fix.time} UTC"]
    else:
        parts = [f"{fix.date} {fix.time} UTC"]
    if fix.fix == "none":
        parts.append("no fix")
        if fix.sats_in_view is not None:
            parts.append(f"{fix.sats_in_view} satellites in view")
        return "  ".join(parts)
    parts += _place(fix)
    if fix.sats_used is not None:
        used = f"{fix.sats_used} satellites used"
        if fix.sats_in_view is not None:
            used += f", {fix.sats_in_view} in view"
        parts.append(used)
    if fix.hdop is not None:
        parts.append(f"HDOP {fix.hdop:.1f}")
    return "  ".join(parts)


# UBX: from payloads to values


def _unpack(layout: str, payload: bytes, offset: int = 0) -> tuple:
    if len(payload) < offset + struct.calcsize(layout):
        raise Malformed
    return struct.unpack_from(layout, payload, offset)


def _text(data: bytes) -> str:
    return data.split(b"\0", 1)[0].decode("ascii", "replace").strip()


def decode_mon_ver(payload: bytes) -> dict:
    if len(payload) < 40:
        raise Malformed
    extensions = [
        _text(payload[start : start + 30]) for start in range(40, len(payload), 30)
    ]
    hardware = _text(payload[30:40])
    return {
        "software": _text(payload[:30]),
        "hardware": hardware,
        "generation": GENERATIONS.get(hardware[:4]),
        "extensions": [extension for extension in extensions if extension],
    }


def decode_cfg_prt(payload: bytes) -> dict:
    port, _, _, _, baud, in_mask, out_mask = _unpack("<BBHIIHH", payload)
    return {
        "id": port,
        "name": PORT_NAMES.get(port, f"port {port}"),
        # Only a UART has a baud rate. For the others the field is reserved.
        "baud": baud if port in (1, 2) else None,
        "in": [name for bit, name in PROTOCOLS if in_mask & bit],
        "out": [name for bit, name in PROTOCOLS if out_mask & bit],
    }


def decode_cfg_rate(payload: bytes) -> dict:
    measure_ms, cycles, time_ref = _unpack("<HHH", payload)
    return {"measure_ms": measure_ms, "cycles": cycles, "time_ref": time_ref}


def decode_cfg_nav5(payload: bytes) -> dict:
    _, model, fix_mode = _unpack("<HBB", payload)
    (min_elevation,) = _unpack("<b", payload, 12)
    names = {number: name for name, number in MODELS.items()}
    return {
        "model": names.get(model, f"model {model}"),
        "fix_mode": FIX_MODES.get(fix_mode, f"mode {fix_mode}"),
        "min_elevation": min_elevation,
    }


def decode_cfg_gnss(payload: bytes) -> list[dict]:
    _, _, _, blocks = _unpack("<BBBB", payload)
    systems = []
    for block in range(blocks):
        system, _, _, _, flags = _unpack("<BBBBI", payload, 4 + 8 * block)
        name = SYSTEMS.get(system, f"system {system}")
        systems.append({"name": name, "enabled": bool(flags & 1)})
    return systems


def decode_mon_hw(payload: bytes) -> dict:
    noise, agc, status, power, flags = _unpack("<HHBBB", payload, 16)
    return {
        "noise": noise,
        # The gain the receiver has settled on, out of the most it can apply.
        "gain_percent": round(agc * 100 / 8191),
        "status": ANTENNA_STATUS.get(status, f"status {status}"),
        "power": ANTENNA_POWER.get(power, f"power {power}"),
        "rtc_calibrated": bool(flags & 1),
    }


def decode_nav_pvt(payload: bytes) -> dict:
    year, month, day, hour, minute, second, valid = _unpack("<HBBBBBB", payload, 4)
    fix_type, flags, _, sats = _unpack("<BBBB", payload, 20)
    lon, lat, _, height_msl, h_acc, v_acc = _unpack("<iiiiII", payload, 24)
    (speed,) = _unpack("<i", payload, 60)
    when = None
    if valid & 0x03 == 0x03:
        when = f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}"
    return {
        "time": when,
        "fix": PVT_FIX.get(fix_type, f"fix type {fix_type}"),
        "ok": bool(flags & 1),
        "sats": sats,
        "lat": lat / 1e7,
        "lon": lon / 1e7,
        "alt_m": height_msl / 1000,
        "h_acc_m": h_acc / 1000,
        "v_acc_m": v_acc / 1000,
        "speed_kmh": speed * 3.6 / 1000,
    }


def satellite_name(svid: int) -> str:
    """A satellite as people number it, from the one number UBX gives it."""
    if 1 <= svid <= 32:
        return f"GPS {svid}"
    if 65 <= svid <= 96:
        return f"GLONASS {svid - 64}"
    if 120 <= svid <= 158:
        return f"SBAS {svid}"
    if 193 <= svid <= 197:
        return f"QZSS {svid - 192}"
    return f"SV {svid}"


def decode_nav_svinfo(payload: bytes) -> list[dict]:
    _, channels = _unpack("<IB", payload)
    satellites = []
    for channel in range(channels):
        _, svid, flags, quality, signal, elevation, azimuth = _unpack(
            "<BBBBBbh", payload, 8 + 12 * channel
        )
        known = -90 <= elevation <= 90
        satellites.append(
            {
                "name": satellite_name(svid),
                "signal": signal,
                "elevation": elevation if known else None,
                "azimuth": azimuth if known else None,
                "state": CHANNEL_STATE.get(quality & 0x0F, "unknown"),
                "used": bool(flags & 1),
            }
        )
    return satellites


# The port


class Receiver:
    """A u-blox receiver on an open port.

    The port is anything with pyserial's ``read``, ``write``, ``in_waiting``
    and ``reset_input_buffer``, and a read timeout already set, so that a
    read returns empty handed instead of waiting for ever.
    """

    def __init__(self, port, reply_timeout: float | None = None) -> None:
        self.port = port
        self.reply_timeout = REPLY_TIMEOUT if reply_timeout is None else reply_timeout
        self._splitter = Splitter()
        # Items read but not yet handed out. One read can bring several, and
        # whoever is reading may stop at the first, so the rest wait here.
        self._pending: deque[Nmea | Ubx] = deque()

    def items(self, seconds: float | None = None):
        """Yield sentences and frames as they arrive, for so long or for ever."""
        deadline = None if seconds is None else time.monotonic() + seconds
        while True:
            while self._pending:
                yield self._pending.popleft()
            if deadline is not None and time.monotonic() >= deadline:
                return
            data = self.port.read(max(1, self.port.in_waiting))
            self._pending.extend(self._splitter.feed(data))

    def send(self, cls: int, msg_id: int, payload: bytes = b"") -> None:
        # Whatever is waiting was sent before this frame, so none of it can
        # be the answer, and an ACK among it could pass for one.
        self.port.reset_input_buffer()
        self._splitter = Splitter()
        self._pending.clear()
        self.port.write(ubx_frame(cls, msg_id, payload))

    def answers(self, cls: int, msg_id: int, seconds: float):
        """Yield what answers a frame: "ack", or the payload of its reply."""
        named = bytes((cls, msg_id))
        for item in self.items(seconds):
            if not isinstance(item, Ubx):
                continue
            kind = (item.cls, item.id)
            if kind == ACK_NAK and item.payload[:2] == named:
                raise Refused
            if kind == ACK_ACK and item.payload[:2] == named:
                yield "ack"
            elif kind == (cls, msg_id):
                yield item.payload

    def poll(self, message: tuple[int, int], payload: bytes = b"") -> bytes:
        """Ask for a message and return its payload."""
        self.send(*message, payload)
        for answer in self.answers(*message, self.reply_timeout):
            if answer == "ack":
                continue
            if message[0] == CFG_CLASS:
                for later in self.answers(*message, ACK_GRACE):
                    if later == "ack":
                        break
            return answer
        raise NoReply

    def command(self, message: tuple[int, int], payload: bytes) -> None:
        """Send a setting and wait for the receiver to accept it."""
        self.send(*message, payload)
        for answer in self.answers(*message, self.reply_timeout):
            if answer == "ack":
                return
        raise NoReply


def open_port(name: str, baud: int):
    if serial is None:
        raise Failure(
            "pyserial is not installed. From this directory:\n"
            "  pip install --require-hashes --requirement requirements.txt"
        )
    try:
        return serial.Serial(name, baud, timeout=READ_TIMEOUT, write_timeout=2)
    except (OSError, ValueError) as error:
        raise Failure(f"cannot open {name}: {error}") from error


def serial_ports() -> list:
    if list_ports is None:
        raise Failure(
            "pyserial is not installed. From this directory:\n"
            "  pip install --require-hashes --requirement requirements.txt"
        )
    return sorted(list_ports.comports(), key=lambda port: _natural(port.device))


def _natural(name: str) -> list:
    """A sort key that puts COM6 before COM12."""
    parts = re.split(r"(\d+)", name)
    return [int(part) if part.isdigit() else part for part in parts]


def choose_port(ports: list) -> str:
    """The one port with a u-blox receiver on it, when there is exactly one."""
    found = [port.device for port in ports if port.vid == UBLOX_VID]
    if len(found) == 1:
        return found[0]
    if found:
        raise Failure(
            "more than one u-blox receiver is connected: "
            + ", ".join(found)
            + ". Name one with --port."
        )
    raise Failure(
        "no u-blox receiver found on USB. One behind a USB to UART adapter "
        "has to be named with --port; run ports to see what there is."
    )


# Commands


def cmd_ports(args, out) -> int:
    ports = args.lister()
    if not ports:
        print("No serial ports.", file=out)
    for port in ports:
        usb = f"  [{port.vid:04X}:{port.pid:04X}]" if port.vid is not None else ""
        mark = "  u-blox" if port.vid == UBLOX_VID else ""
        print(f"{port.device}  {port.description}{usb}{mark}", file=out)
    return 0


def cmd_raw(receiver: Receiver, args, out) -> int:
    for count, item in enumerate(receiver.items(args.seconds), start=1):
        if isinstance(item, Ubx):
            line = f"UBX {item.cls:02X} {item.id:02X}  {item.payload.hex(' ')}".rstrip()
        elif item.valid:
            line = item.text
        else:
            line = f"{item.text}  (bad checksum)"
        print(line, file=out, flush=True)
        if count == args.count:
            break
    return 0


def _fixes(receiver: Receiver, seconds: float | None):
    epochs = Epochs()
    for item in receiver.items(seconds):
        if isinstance(item, Nmea) and item.valid:
            fix = epochs.feed(item.text)
            if fix is not None:
                yield fix


def _show_fix(fix: Fix, args, out) -> None:
    line = json.dumps(fix.as_dict()) if args.json else describe(fix)
    print(line, file=out, flush=True)


def cmd_watch(receiver: Receiver, args, out) -> int:
    for count, fix in enumerate(_fixes(receiver, args.seconds), start=1):
        _show_fix(fix, args, out)
        if count == args.count:
            break
    return 0


def cmd_fix(receiver: Receiver, args, out) -> int:
    for fix in _fixes(receiver, args.timeout):
        if fix.fix != "none" and fix.lat is not None:
            _show_fix(fix, args, out)
            return 0
    raise Failure(f"no fix within {args.timeout:g} seconds")


# The sky as `sky` divides it: eight directions, each 45 degrees wide and
# centred on its compass point, by three bands of elevation above the horizon.
DIRECTIONS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
BANDS = ((60, 90), (30, 60), (0, 30))
# The finer division its pictures use: 15 degrees of direction, which is 24
# columns right round, by 18 of elevation, which is five rows.
COLUMN_DEGREES = 15
ROW_DEGREES = 18
ROWS_UP = 90 // ROW_DEGREES
# The two pictures, each half of the way round: the direction its left edge
# is at, and the compass points along it, left to right, a quarter of the
# picture apart. Facing north, west is on the left. Facing south, east is.
HALVES = (
    ("Northern", 270, ("W", "NW", "N", "NE", "E")),
    ("Southern", 90, ("E", "SE", "S", "SW", "W")),
)
COLUMNS_ACROSS = 180 // COLUMN_DEGREES
# Characters a piece of sky takes in a picture, and before the first piece,
# the row's label.
PICTURE_CELL = 4
LABEL_WIDTH = 10
PICTURE_NOTE = (
    "The same looks drawn flat, as the sky seen facing north and facing south,",
    "once for each measure and cut finer: 15 degrees of direction by 18 of",
    "elevation. The horizon runs along the bottom and straight up is the top",
    "row. The top is stretched: the sky overhead is one small patch, drawn",
    "here as wide as the horizon, so one satellite passing overhead can mark",
    "several columns.",
)


class Sky:
    """How well satellites were heard, by where in the sky they were.

    Built from GSV sentences, in which the receiver lists each satellite it
    expects to be up, where it is, and how strong its signal is, leaving the
    strength empty for one it cannot hear. Each satellite listed in one of
    the receiver's reports, which this calls a second as `Epochs` does, is
    one look at the piece of sky it was in, however many of its signals the
    receiver lists it for. A satellite the receiver expects but cannot
    hear is the evidence that something is in the way.
    """

    def __init__(self) -> None:
        self.sentences = 0
        self.looks = 0
        self.satellites: set[tuple[str, str]] = set()
        # For each piece of sky: looks, looks heard, and the signals added up.
        self.cells: dict[tuple[int, int], list[int]] = {}
        # The same for the finer pieces the pictures are drawn from, by row
        # up from the horizon and column round from north.
        self.fine: dict[tuple[int, int], list[int]] = {}
        # The listing now arriving, which comes as a numbered run of
        # sentences: which listing it is, how many sentences it has, the one
        # expected next, and its satellites so far. None between listings
        # and once a sentence has gone missing, so that only whole listings
        # count.
        self._run: dict | None = None
        # This second's satellites, from its whole listings, by system and
        # number: elevation, azimuth and the strongest of its signals.
        self._second: dict[tuple[str, str], list[int]] = {}
        # This second's whole listings, each named by its system and signal.
        self._listed: set[tuple[str, str]] = set()

    def feed(self, text: str) -> tuple[int, int, int] | None:
        """Take one valid sentence, of any kind.

        The second is ended by `end_second`, called when the sentences that
        carry the time show one has passed. Where none of those come, a
        listing that comes round again shows it instead, and then this ends
        the second and returns what `end_second` would.
        """
        fields = nmea_fields(text)
        if len(fields[0]) != 5 or fields[0][2:] != "GSV" or len(fields) < 4:
            return None
        self.sentences += 1
        system = fields[0][:2]
        # Four fields a satellite follow the first four. NMEA 4.10 adds one
        # more after the last satellite, naming the signal the listing is of,
        # and lists a satellite heard on two signals in two listings.
        signal = fields[-1] if (len(fields) - 4) % 4 == 1 else ""
        name = (system, signal)
        total = _number(fields[1], int)
        number = _number(fields[2], int)
        ended = None
        if number == 1:
            if name in self._listed:
                ended = self.end_second()
            self._run = {"name": name, "total": total, "next": 1, "satellites": []}
        run = self._run
        if run is None or (run["name"], run["total"], run["next"]) != (name, total, number):
            self._run = None
            return ended
        run["next"] += 1
        for start in range(4, len(fields) - 3, 4):
            satellite, elevation, azimuth, strength = fields[start : start + 4]
            elevation = _number(elevation, int)
            azimuth = _number(azimuth, int)
            if elevation is None or azimuth is None or not 0 <= elevation <= 90:
                continue
            run["satellites"].append((satellite, elevation, azimuth, _number(strength, int) or 0))
        if number == total:
            self._run = None
            self._listed.add(name)
            for satellite, elevation, azimuth, strength in run["satellites"]:
                place = self._second.setdefault((system, satellite), [elevation, azimuth, 0])
                place[2] = max(place[2], strength)
        return ended

    def end_second(self) -> tuple[int, int, int] | None:
        """Count the second's satellites as looks.

        Returns what its listings held: how many satellites they placed in
        the sky, how many of those were heard, and the strongest signal. None
        when no whole listing came in the second.
        """
        if not self._listed:
            return None
        placed = list(self._second.items())
        for (system, satellite), (elevation, azimuth, strength) in placed:
            band = 0 if elevation >= 60 else 1 if elevation >= 30 else 2
            direction = int((azimuth % 360 + 22.5) // 45) % 8
            row = min(elevation // ROW_DEGREES, ROWS_UP - 1)
            column = azimuth % 360 // COLUMN_DEGREES
            for cell in (
                self.cells.setdefault((band, direction), [0, 0, 0]),
                self.fine.setdefault((row, column), [0, 0, 0]),
            ):
                cell[0] += 1
                cell[1] += 1 if strength else 0
                cell[2] += strength
            self.looks += 1
            self.satellites.add((system, satellite))
        self._second, self._listed = {}, set()
        strengths = [strength for _, (_, _, strength) in placed]
        return len(strengths), sum(1 for strength in strengths if strength), max(strengths, default=0)

    @staticmethod
    def _mark(cell: list[int] | None, value, width: int) -> str:
        """What one piece of sky shows: a dot, a dash or its number."""
        if cell is None:
            return f"{'.':>{width}}"
        if cell[1] == 0:
            return f"{'-':>{width}}"
        return f"{value(cell):>{width}}"

    def _grid(self, title: str, value) -> list[str]:
        lines = [title, " " * 10 + "".join(f"{name:>5}" for name in DIRECTIONS)]
        for band, (low, high) in enumerate(BANDS):
            row = f"{low:>2} to {high}  "
            for direction in range(len(DIRECTIONS)):
                row += self._mark(self.cells.get((band, direction)), value, 5)
            lines.append(row)
        return lines

    def _picture(self, half: tuple, title: str, value) -> list[str]:
        """One half of the sky, flat: direction across, elevation up."""
        name, left, points = half
        lines = [f"{name} sky, {title}"]
        first = left // COLUMN_DEGREES
        for row in reversed(range(ROWS_UP)):
            line = f"{row * ROW_DEGREES:>2} to {(row + 1) * ROW_DEGREES}".ljust(LABEL_WIDTH)
            for across in range(COLUMNS_ACROSS):
                column = (first + across) % (360 // COLUMN_DEGREES)
                line += self._mark(self.fine.get((row, column)), value, PICTURE_CELL)
            lines.append(line)
        # The compass points, evenly spread from one edge to the other, each
        # centred on the edge between two pieces of sky.
        across = PICTURE_CELL * COLUMNS_ACROSS
        axis = [" "] * (LABEL_WIDTH + across + 1)
        for index, point in enumerate(points):
            at = LABEL_WIDTH + index * across // (len(points) - 1) - len(point) // 2
            axis[at : at + len(point)] = point
        lines.append("".join(axis).rstrip())
        return lines

    def report(self) -> list[str]:
        """How strong the signal was and how often there was one, each as a
        table of the whole sky and as a finer picture of each half of it."""
        measures = (
            ("signal when heard, in dBHz", lambda cell: round(cell[2] / cell[1])),
            ("share of looks heard, in percent", lambda cell: round(100 * cell[1] / cell[0])),
        )
        lines = self._grid(
            "Signal when heard, in dBHz, by direction and elevation in degrees",
            measures[0][1],
        )
        lines += ["", *self._grid("Share of looks heard, in percent", measures[1][1])]
        lines += ["", *PICTURE_NOTE]
        for title, value in measures:
            for half in HALVES:
                lines += ["", *self._picture(half, title, value)]
        lines += [
            "",
            "A dot is sky no satellite was listed in.",
            "A dash is sky where one was listed and never heard.",
        ]
        return lines


def _duration(seconds: float) -> str:
    """A length of time as a person would say it, rounded before the unit
    is chosen so that 119.6 seconds is 2 minutes and not 120 seconds."""
    if round(seconds, 1) < 10:
        return f"{seconds:.1f} seconds"
    if round(seconds) < 120:
        return f"{round(seconds)} seconds"
    if round(seconds / 60) < 120:
        return f"{round(seconds / 60)} minutes"
    return f"{seconds / 3600:.1f} hours"


def _listing(fix: Fix, placed: int, heard: int, strongest: int) -> str:
    """The line `sky` prints each time the receiver reports.

    The time and the fix, for something to watch while the looks add up,
    then what the second's listings held, over every system they covered.
    """
    parts = ["no time yet" if fix.time is None else f"{fix.time} UTC"]
    if fix.fix == "none":
        parts.append("no fix")
    else:
        parts += _place(fix)
        # A receiver leaves the heading out when it is hardly moving.
        if fix.course is not None:
            parts.append(f"heading {fix.course:.0f}")
        if fix.hdop is not None:
            parts.append(f"HDOP {fix.hdop:.1f}")
    if not placed:
        parts.append("no satellite placed in the sky yet")
        return "  ".join(parts)
    sky = f"{heard} of {placed} heard"
    if fix.fix != "none" and fix.sats_used is not None:
        sky = f"{fix.sats_used} used, {sky}"
    if heard:
        sky += f", strongest {strongest} dBHz"
    return "  ".join([*parts, sky])


def _gathered(sky: Sky, seconds: float, so_far: bool = False) -> list[str]:
    """What `sky` shows of what it has gathered: how long it listened and how
    many looks that brought, then the tables if there were any."""
    when = " so far" if so_far else ""
    looks = f"{sky.looks} looks at {len(sky.satellites)} satellites."
    lines = [f"Listened for {_duration(seconds)}{when}: {looks}"]
    if sky.looks:
        lines += ["", *sky.report()]
    return lines


def _nothing_typed() -> str:
    return ""


# The second of the two characters a Windows console gives for an arrow or
# function key that comes after "\xe0": the arrows and the keys around them,
# and F11 and F12, alone and with Shift, Ctrl or Alt. "\xe0" followed by
# anything else is a real character, an a with a grave accent, which a French
# keyboard has a key for, and then a key of its own.
EXTENDED_KEYS = frozenset(
    "HPKMGOIQRS"
    "\x85\x86\x87\x88\x89\x8a\x8b\x8c"
    "stuvw\x84\x8d\x91\x92\x93"
    "\x97\x98\x99\x9b\x9d\x9f\xa0\xa1\xa2\xa3"
)


def _console_keys() -> str:
    """The keys pressed at a Windows console since this was last called."""
    typed = []
    # A character read to see whether it finished a key, and found to be the
    # start of the next one instead.
    pending = None
    while pending is not None or msvcrt.kbhit():
        key = msvcrt.getwch() if pending is None else pending
        pending = None
        if key == "\x00":
            # A function key, which comes as two characters, both waiting at
            # once. The second is an ordinary character, so it is dropped.
            if msvcrt.kbhit():
                msvcrt.getwch()
            continue
        if key == "\xe0" and msvcrt.kbhit():
            after = msvcrt.getwch()
            if after in EXTENDED_KEYS:
                continue
            # A real a with a grave accent, and then a key of its own, which
            # may itself be the first half of an arrow or function key.
            typed.append(key)
            pending = after
            continue
        if key == "\x03":
            raise KeyboardInterrupt
        typed.append(key)
    return "".join(typed)


# What a terminal sends for a key that is not a character: Alt and a key
# comes as escape and that key, an arrow or a keypad key as escape and a
# short sequence. Any of them can hold a p that nobody typed as one.
ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|O.|.)?", re.DOTALL)


@contextlib.contextmanager
def _reads_fail_in_background():
    """Hold back the signal that stops a background job reading its
    terminal, so that if this is one, the read fails instead.

    Only reads: with the signal for writing held back, changing the
    terminal's settings from the background would succeed, over the
    shell's own.
    """
    held = {signal.SIGTTIN}
    signal.pthread_sigmask(signal.SIG_BLOCK, held)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, held)


class _Terminal:
    """A terminal, read for keys as they are pressed while this has it.

    A run may start in the background, with &, or be moved there part way
    through, with Ctrl+Z and then bg, and reading the terminal or changing
    its settings from there would stop the whole process until it was
    brought back. So it is left alone whenever this is not in the
    foreground, and taken over each time this finds itself there: the first
    time, and again after a stop, because a shell puts back its own settings
    when a job stops and does not put the job's back when it resumes.
    """

    def __init__(self, fd: int) -> None:
        self.fd = fd
        # The settings as they were before this first took the terminal.
        self.saved: list | None = None
        self.broken = False

    def foreground(self) -> bool:
        try:
            return os.tcgetpgrp(self.fd) == os.getpgrp()
        except OSError:
            return False

    def keys(self) -> str:
        """What has been typed since this was last called."""
        if self.broken or not self.foreground():
            return ""
        typed = b""
        try:
            now = termios.tcgetattr(self.fd)
            if self.saved is None:
                self.saved = now
            if now[3] & (termios.ICANON | termios.ECHO):
                tty.setcbreak(self.fd, termios.TCSANOW)
            with _reads_fail_in_background():
                while select.select([self.fd], [], [], 0)[0]:
                    chunk = os.read(self.fd, 64)
                    if not chunk:
                        break
                    typed += chunk
        except (OSError, termios.error):
            # A terminal gone wrong costs the keys and nothing else: what
            # has been gathered from the port is still worth showing. Moved
            # to the background in the moment since the check is no fault.
            self.broken = self.foreground()
            return ""
        return ESCAPES.sub("", typed.decode(errors="replace"))

    def put_back(self) -> None:
        if self.saved is None or not self.foreground():
            return
        try:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        except (OSError, termios.error):
            pass


@contextlib.contextmanager
def keyboard():
    """Read keys as they are pressed, without waiting for Enter.

    Yields a function that returns whatever has been typed since it was last
    called, and never waits. Nothing is ever typed unless stdin and stdout
    are both a terminal: with the output going to a pager, the keys are the
    pager's. A terminal is put back as it was on the way out.
    """
    stdin, stdout = sys.stdin, sys.stdout
    if stdin is None or stdout is None or not (stdin.isatty() and stdout.isatty()):
        yield _nothing_typed
        return
    if msvcrt is not None:
        # Anything typed before the run began was not meant for it.
        _console_keys()
        yield _console_keys
        return
    if termios is None:
        yield _nothing_typed
        return
    terminal = _Terminal(stdin.fileno())
    try:
        # Takes the terminal now, if this is in the foreground, and drops
        # anything typed before the run began, which was not meant for it.
        terminal.keys()
        yield terminal.keys
    finally:
        terminal.put_back()


def cmd_sky(receiver: Receiver, args, out) -> int:
    sky = Sky()
    limit = None if args.minutes is None else args.minutes * 60
    span = "until Ctrl+C" if limit is None else f"for {_duration(limit)}, or until Ctrl+C"
    print(f"Listening {span}, then showing the sky.", file=out, flush=True)
    started = time.monotonic()
    lost = None
    stopped = False
    # The fix is followed to say when a second has ended, and to have
    # something to say on each line.
    epochs = Epochs()
    last = Fix()

    def show(fix: Fix, held: tuple[int, int, int] | None) -> None:
        if held is not None and not args.silent:
            print(_listing(fix, *held), file=out, flush=True)

    def current() -> Fix:
        now = epochs.so_far()
        return last if now.time is None and now.fix == "none" else now

    items = iter(receiver.items(limit))
    try:
        # Inside the try, so that a second Ctrl+C, landing as the terminal
        # is put back, still leaves the tables to be shown.
        with args.keys() as typed:
            while True:
                try:
                    item = next(items, None)
                except OSError as error:
                    # The port went away. What was gathered before it did
                    # is still worth showing, and after hours of listening
                    # is most of the point.
                    lost = error
                    break
                if item is None:
                    break
                # Keys are looked for as each sentence arrives, which with a
                # receiver sending is many times a second. The second still
                # arriving is not in what this shows: it counts once it ends.
                if "p" in typed():
                    for line in _gathered(sky, time.monotonic() - started, so_far=True):
                        print(line, file=out)
                    print(file=out, flush=True)
                if not isinstance(item, Nmea) or not item.valid:
                    continue
                ended = epochs.feed(item.text)
                if ended is not None:
                    # A u-blox receiver sends the listings after the
                    # sentences that carry the time, so a second that has
                    # ended has had all of its listings.
                    last = ended
                    show(ended, sky.end_second())
                show(current(), sky.feed(item.text))
    except KeyboardInterrupt:
        stopped = True
    show(current(), sky.end_second())
    if sky.looks:
        for line in _gathered(sky, time.monotonic() - started):
            print(line, file=out)
    if lost is not None:
        raise lost
    if sky.sentences == 0:
        problem = (
            "no GSV sentences arrived, which is where the satellites' places "
            "come from. nmea GSV on turns them on."
        )
    elif sky.looks == 0:
        problem = (
            "the receiver placed no satellite in the sky. It learns where "
            "they are from the first ones it hears."
        )
    else:
        return 0
    if not stopped:
        raise Failure(problem)
    # Stopped by hand, which is no failure, but the reason there is nothing
    # to show is still worth knowing.
    print(f"ublox_gps: nothing to show, as {problem}", file=sys.stderr)
    return 0


def _ask(receiver: Receiver, message: tuple[int, int], decode, payload: bytes = b""):
    """A decoded setting, or None when the receiver will not give it."""
    try:
        return decode(receiver.poll(message, payload))
    except (NoReply, Refused, Malformed):
        return None


def _rate_text(rate: dict) -> str:
    fix_ms = rate["measure_ms"] * rate["cycles"]
    return f"{1000 / fix_ms:g} Hz, a fix every {fix_ms} ms"


def cmd_info(receiver: Receiver, args, out) -> int:
    version = _ask(receiver, MON_VER, decode_mon_ver)
    if version is None:
        raise Failure(
            f"nothing on {args.port} answered. Is it a u-blox receiver, and on "
            "a UART adapter, is --baud right?"
        )

    def row(label: str, value: str) -> None:
        print(f"  {label:<12}{value}", file=out)

    print(f"Receiver on {args.port}", file=out)
    if version["generation"]:
        row("generation", version["generation"])
    row("hardware", version["hardware"])
    row("software", version["software"])
    for extension in version["extensions"]:
        row("", extension)

    port = _ask(receiver, CFG_PRT, decode_cfg_prt)
    if port is not None:
        baud = f", {port['baud']} baud" if port["baud"] else ""
        row("port", f"{port['name']}{baud}")
        row("accepts", " ".join(port["in"]) or "nothing")
        row("sends", " ".join(port["out"]) or "nothing")

    rate = _ask(receiver, CFG_RATE, decode_cfg_rate)
    if rate is not None:
        row("rate", _rate_text(rate))
    nav = _ask(receiver, CFG_NAV5, decode_cfg_nav5)
    if nav is not None:
        row("model", nav["model"])
        row("fix mode", nav["fix_mode"])
        row("horizon", f"satellites below {nav['min_elevation']} degrees ignored")
    systems = _ask(receiver, CFG_GNSS, decode_cfg_gnss)
    if systems:
        using = [system["name"] for system in systems if system["enabled"]]
        unused = [system["name"] for system in systems if not system["enabled"]]
        row("using", " ".join(using) or "nothing")
        if unused:
            row("not using", " ".join(unused))
    hardware = _ask(receiver, MON_HW, decode_mon_hw)
    if hardware is not None:
        row(
            "antenna",
            f"{hardware['status']}, power {hardware['power']}, "
            f"gain {hardware['gain_percent']}%, noise {hardware['noise']}",
        )
    pvt = _ask(receiver, NAV_PVT, decode_nav_pvt)
    if pvt is None:
        row("now", "not reported in one message by this receiver; run watch")
    else:
        row("time", f"{pvt['time']} UTC" if pvt["time"] else "not known yet")
        if pvt["ok"]:
            row("now", f"{pvt['fix']}, {pvt['sats']} satellites")
            row("position", f"{pvt['lat']:.6f}, {pvt['lon']:.6f}")
            row("altitude", f"{pvt['alt_m']:.1f} m above sea level")
            row(
                "accuracy",
                f"{pvt['h_acc_m']:.1f} m across, {pvt['v_acc_m']:.1f} m up and down",
            )
            row("speed", f"{pvt['speed_kmh']:.1f} km/h")
        else:
            row("now", f"no fix, {pvt['sats']} satellites used")
    return 0


def cmd_sats(receiver: Receiver, args, out) -> int:
    satellites = _require(receiver, NAV_SVINFO, decode_nav_svinfo)
    if not satellites:
        print("The receiver is not looking at any satellite.", file=out)
        return 0
    satellites.sort(key=lambda satellite: (-satellite["signal"], satellite["name"]))
    print(f"{'satellite':<12}{'signal':>8}{'elevation':>11}{'azimuth':>9}  state", file=out)
    for satellite in satellites:
        elevation = satellite["elevation"]
        azimuth = satellite["azimuth"]
        state = satellite["state"] + (", used" if satellite["used"] else "")
        print(
            f"{satellite['name']:<12}"
            f"{str(satellite['signal']) + ' dBHz':>8}"
            f"{'' if elevation is None else elevation:>11}"
            f"{'' if azimuth is None else azimuth:>9}"
            f"  {state}",
            file=out,
        )
    used = sum(1 for satellite in satellites if satellite["used"])
    print(f"{len(satellites)} tracked or searched for, {used} used in the fix.", file=out)
    return 0


def _require(receiver: Receiver, message: tuple[int, int], decode, payload: bytes = b""):
    """A decoded setting, or a Failure saying why there is none."""
    name = f"{message[0]:02X} {message[1]:02X}"
    try:
        return decode(receiver.poll(message, payload))
    except NoReply:
        raise Failure(f"the receiver did not answer (UBX {name})") from None
    except Refused:
        raise Failure(f"the receiver refused the request (UBX {name})") from None
    except Malformed:
        raise Failure(f"the receiver's answer was too short (UBX {name})") from None


def _command(receiver: Receiver, message: tuple[int, int], payload: bytes) -> None:
    name = f"{message[0]:02X} {message[1]:02X}"
    try:
        receiver.command(message, payload)
    except NoReply:
        raise Failure(f"the receiver did not acknowledge (UBX {name})") from None
    except Refused:
        raise Failure(
            f"the receiver refused (UBX {name}): it does not support that value"
        ) from None


def cmd_rate(receiver: Receiver, args, out) -> int:
    rate = _require(receiver, CFG_RATE, decode_cfg_rate)
    if args.hz is None:
        print(_rate_text(rate), file=out)
        return 0
    measure_ms = round(1000 / args.hz)
    _command(receiver, CFG_RATE, struct.pack("<HHH", measure_ms, 1, rate["time_ref"]))
    print(_rate_text(_require(receiver, CFG_RATE, decode_cfg_rate)), file=out)
    print(NOT_KEPT, file=out)
    return 0


def cmd_model(receiver: Receiver, args, out) -> int:
    if args.name is None:
        print(_require(receiver, CFG_NAV5, decode_cfg_nav5)["model"], file=out)
        return 0
    # The mask's lowest bit says that of all the message's fields only the
    # model is to be applied. The rest are sent as zeros and ignored.
    payload = struct.pack("<HB", 0x0001, MODELS[args.name]) + bytes(33)
    _command(receiver, CFG_NAV5, payload)
    print(_require(receiver, CFG_NAV5, decode_cfg_nav5)["model"], file=out)
    print(NOT_KEPT, file=out)
    return 0


def _decode_cfg_msg(payload: bytes) -> list[int]:
    return list(_unpack("<6B", payload, 2))


def _every(rate: int) -> str:
    if rate == 0:
        return "off"
    return "on" if rate == 1 else f"every {rate} fixes"


def cmd_nmea(receiver: Receiver, args, out) -> int:
    if args.sentence is None:
        port = _require(receiver, CFG_PRT, decode_cfg_prt)
        if port["id"] > 5:
            raise Failure(f"the receiver named a port this does not know: {port['id']}")
        print(f"Sentences sent on this port, {port['name']}:", file=out)
        for name, number in SENTENCES.items():
            rates = _ask(receiver, CFG_MSG, _decode_cfg_msg, bytes((NMEA_CLASS, number)))
            state = "not known to this receiver" if rates is None else _every(rates[port["id"]])
            print(f"  {name}  {state}", file=out)
        return 0
    if args.setting is None:
        raise Failure("say what to set it to: on, off, or a number of fixes")
    rate = {"on": 1, "off": 0}.get(args.setting)
    if rate is None:
        rate = _number(args.setting, int)
    if rate is None or not 0 <= rate <= 255:
        raise Failure(f"not on, off or a number from 0 to 255: {args.setting}")
    # Three bytes set the rate on the port the frame arrives by, and no other.
    _command(receiver, CFG_MSG, bytes((NMEA_CLASS, SENTENCES[args.sentence], rate)))
    state = _every(rate)
    if rate > 1:
        state = f"sent {state}"
    print(f"On this port, {args.sentence} is now {state}.", file=out)
    print(NOT_KEPT, file=out)
    return 0


def _stores(receiver: Receiver, clear: int, save: int, load: int) -> None:
    """Send CFG-CFG to every store the board has."""
    masks = struct.pack("<III", clear, save, load)
    try:
        receiver.command(CFG_CFG, masks + bytes((EVERY_STORE,)))
    except Refused:
        # Refused with the stores named, so leave them out. The receiver then
        # uses its battery backed memory, and flash where it has any.
        _command(receiver, CFG_CFG, masks)
    except NoReply:
        raise Failure("the receiver did not acknowledge (UBX 06 09)") from None


def cmd_save(receiver: Receiver, args, out) -> int:
    _stores(receiver, 0, ALL_SECTIONS, 0)
    print(
        "Saved, to battery backed memory and to whatever lasting store the "
        "board has. On a board with neither flash nor an EEPROM the settings "
        "last only as long as its backup battery or capacitor does.",
        file=out,
    )
    return 0


def cmd_defaults(receiver: Receiver, args, out) -> int:
    _stores(receiver, ALL_SECTIONS, 0, ALL_SECTIONS)
    print(
        "Every setting is back to its default, and the saved copy is cleared.",
        file=out,
    )
    return 0


def cmd_reset(receiver: Receiver, args, out) -> int:
    # CFG-RST is not acknowledged, so there is nothing to wait for.
    payload = struct.pack("<HBB", RESTARTS[args.kind], RESTART_GNSS_ONLY, 0)
    receiver.send(*CFG_RST, payload)
    print(f"Sent a {args.kind} start. Run watch to see it find its fix again.", file=out)
    return 0


def cmd_ubx(receiver: Receiver, args, out) -> int:
    try:
        cls, msg_id = int(args.cls, 16), int(args.id, 16)
        payload = bytes.fromhex("".join(args.payload))
    except ValueError:
        raise Failure("the class, the id and the payload are all given in hex") from None
    if not (0 <= cls <= 255 and 0 <= msg_id <= 255):
        raise Failure("the class and the id are one byte each")
    receiver.send(cls, msg_id, payload)
    answered = False
    try:
        for answer in receiver.answers(cls, msg_id, args.timeout):
            answered = True
            if answer == "ack":
                print("acknowledged", file=out)
            else:
                print(f"{len(answer)} bytes", file=out)
                for start in range(0, len(answer), 16):
                    print(f"  {answer[start : start + 16].hex(' ')}", file=out)
            # A setting, asked for or set, ends with its acknowledgement.
            # Anything else is answered once.
            if answer == "ack" or cls != CFG_CLASS:
                break
    except Refused:
        raise Failure("the receiver refused it") from None
    if not answered:
        raise Failure(f"no answer within {args.timeout:g} seconds")
    return 0


def _positive(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a number more than zero")
    return value


def _hertz(text: str) -> float:
    value = float(text)
    # The measurement period is sent in milliseconds, in two bytes, so the
    # slowest it can say is a little over a minute.
    if not 0.02 <= value <= 20:
        raise argparse.ArgumentTypeError("must be between 0.02 and 20")
    return value


def build_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "-p",
        "--port",
        default=argparse.SUPPRESS,
        help="the serial port, such as COM12 or /dev/ttyACM0. Left out, the "
        "one u-blox receiver found on USB is used.",
    )
    shared.add_argument(
        "--baud",
        type=int,
        default=argparse.SUPPRESS,
        help=f"the baud rate of a receiver on a UART, {DEFAULT_BAUD} unless "
        "given. A receiver on its own USB port ignores it.",
    )
    parser = argparse.ArgumentParser(
        description="Talk to a u-blox GPS receiver on a serial port.",
        parents=[shared],
    )
    commands = parser.add_subparsers(dest="command", metavar="command", required=True)

    def add(name: str, function, text: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, parents=[shared], help=text, description=text)
        command.set_defaults(function=function)
        return command

    def add_limits(command: argparse.ArgumentParser, what: str) -> None:
        command.add_argument(
            "--seconds", type=_positive, help="stop after this long. Left out, Ctrl+C stops it."
        )
        command.add_argument("--count", type=int, help=f"stop after this many {what}")

    add("ports", cmd_ports, "List the serial ports, marking any u-blox receiver.")

    watch = add("watch", cmd_watch, "Show the fix, one line each time the receiver reports.")
    add_limits(watch, "lines")
    watch.add_argument("--json", action="store_true", help="print each as a JSON object")

    fix = add("fix", cmd_fix, "Wait for a position, print it and exit.")
    fix.add_argument(
        "--timeout",
        type=_positive,
        default=300.0,
        help="give up, and exit 1, after this many seconds (default: 300)",
    )
    fix.add_argument("--json", action="store_true", help="print it as a JSON object")

    raw = add("raw", cmd_raw, "Print everything the receiver sends, as it sends it.")
    add_limits(raw, "sentences")

    sky = add("sky", cmd_sky, "Show which way the receiver's view of the sky is open.")
    sky.add_argument(
        "--minutes",
        type=_positive,
        help="listen this long. Left out, it listens until Ctrl+C. Either "
        "way it then shows what it gathered.",
    )
    sky.add_argument(
        "--silent",
        action="store_true",
        help="print no line for each second while listening, only the tables, "
        "at the end or on p",
    )
    sky.epilog = (
        "While it listens, press p to show what it has gathered so far, as it "
        "would at the end. It then carries on listening."
    )

    add("info", cmd_info, "Show what the receiver is and how it is set up.")
    add("sats", cmd_sats, "List the satellites the receiver is tracking.")

    rate = add("rate", cmd_rate, "Show how often the receiver fixes, or set it.")
    rate.add_argument("hz", nargs="?", type=_hertz, help="fixes a second, such as 1, 5 or 0.5")

    model = add("model", cmd_model, "Show how the receiver expects to move, or set it.")
    model.add_argument("name", nargs="?", choices=sorted(MODELS), help="what it is fitted to")

    nmea = add("nmea", cmd_nmea, "List the sentences sent on this port, or turn one on or off.")
    nmea.add_argument("sentence", nargs="?", type=str.upper, choices=sorted(SENTENCES))
    nmea.add_argument(
        "setting", nargs="?", help="on, off, or a number N to send it every N fixes"
    )

    add("save", cmd_save, "Keep the current settings across a power cycle.")
    add("defaults", cmd_defaults, "Put every setting back to its default, saved ones too.")

    reset = add("reset", cmd_reset, "Restart the search for satellites.")
    reset.add_argument(
        "kind",
        choices=sorted(RESTARTS),
        help="hot keeps everything the receiver knows, warm forgets the "
        "satellites' precise orbits, cold forgets everything",
    )

    ubx = add("ubx", cmd_ubx, "Send one UBX frame and print what answers it.")
    ubx.add_argument("cls", metavar="class", help="the message class, in hex")
    ubx.add_argument("id", help="the message id, in hex")
    ubx.add_argument("payload", nargs="*", help="the payload, in hex. Left out, the frame asks.")
    ubx.add_argument(
        "--timeout", type=_positive, default=REPLY_TIMEOUT, help="seconds to wait for an answer"
    )
    return parser


def main(argv=None, opener=open_port, lister=serial_ports, out=None, keys=keyboard) -> int:
    out = sys.stdout if out is None else out
    args = build_parser().parse_args(argv)
    args.lister = lister
    args.keys = keys
    port = None
    try:
        if args.function is cmd_ports:
            return cmd_ports(args, out)
        if not hasattr(args, "port"):
            args.port = choose_port(lister())
        port = opener(args.port, getattr(args, "baud", DEFAULT_BAUD))
        return args.function(Receiver(port), args, out)
    except Failure as failure:
        print(f"ublox_gps: {failure}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        # Whatever was reading the output has stopped, as head does once it
        # has its lines. Nothing more can be said there, and Python would
        # complain on the way out when it tried to flush what is left.
        if out is sys.stdout:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except OSError as error:
        # What pyserial raises when the port goes away, as when it is unplugged.
        print(f"ublox_gps: lost the port: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if port is not None:
            port.close()


if __name__ == "__main__":
    sys.exit(main())
