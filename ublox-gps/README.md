# ublox-gps

A command line for a u-blox GPS receiver on a serial port: the modules sold on
small boards as NEO-6M, NEO-7M and the like, and the USB "GPS mouse" dongles
built around the same chips. It shows the position, time and satellites the
receiver reports, says what the receiver is and how it is set up, and changes
the few settings worth changing.

```
python ublox_gps.py watch
python ublox_gps.py info
python ublox_gps.py rate 5
```

`watch` prints a line each time the receiver reports, once a second unless it
has been told otherwise:

```
no time yet  no fix
2026-12-02 12:35:18 UTC  no fix  4 satellites in view
2026-12-02 12:35:19 UTC  3D fix  48.117300, 11.516667  545.4 m  0.5 km/h  8 satellites used, 11 in view  HDOP 0.9
```

The position is latitude and longitude in decimal degrees, south and west
negative, then the height above sea level and the speed over the ground. With
only three satellites the receiver gives a 2D fix, and the height beside one
is its guess, not a measurement. A receiver indoors usually stays on the
first line: it needs a view of the sky, and from cold it takes about half a
minute under an open one to work out where it is, longer by a window.

## What it needs

Python 3.10 or later, and pyserial to open the port:

```
pip install --require-hashes --requirement requirements.txt
```

It was written and run on Windows 11 with Python 3.12, against a receiver on
its own USB port. Nothing in it is particular to Windows, and pyserial opens
ports on Linux and macOS the same way, but it has not been run there. On Linux
a receiver on USB is usually `/dev/ttyACM0`, and reading it usually takes
membership of the `dialout` group.

## Finding the port

Left to itself it looks for the one serial port whose USB vendor is u-blox and
uses that, which covers a receiver plugged in by its own USB socket. `ports`
lists what there is to choose from:

```
COM6  Silicon Labs CP210x USB to UART Bridge (COM6)  [10C4:EA60]
COM12  USB Serial Device (COM12)  [1546:01A7]  u-blox
```

A receiver wired to a USB to UART adapter shows up under the adapter's name
and has to be pointed at, with `--port COM6` or `--port /dev/ttyUSB0`, before
or after the command. Its UART talks at 9600 baud unless it has been set to
something else, in which case `--baud` says what. A receiver on its own USB
port ignores the baud rate.

On Windows only one program can have a serial port open. If u-center or a
serial monitor has it, this cannot open it, and exits with the reason.

## Commands

The first group only listen. The receiver sends its position unasked, as lines
of text called NMEA sentences, and these read them:

- `watch` prints the fix as above until Ctrl+C. `--seconds N` or `--count N`
  stops it sooner, and `--json` prints each line as a JSON object instead,
  with `null` for whatever the receiver did not say.
- `fix` waits for a position, prints it once and exits 0, for use in a script.
  It gives up and exits 1 after `--timeout` seconds, 300 unless given, and
  takes `--json` too.
- `raw` prints every sentence as it arrives, exactly as sent, with a note
  beside any whose checksum is wrong. It takes `--seconds` and `--count`.
- `ports` lists the serial ports and opens none of them.

The second group ask the receiver a question in UBX, u-blox's binary protocol,
and change nothing:

- `info` shows the chip generation, firmware, which port this is, the fix
  rate, the movement it expects, the satellite systems it uses, the state of
  the antenna, and the fix if there is one.
- `sats` lists the satellites it is tracking or searching for, strongest
  first, with signal strength, elevation, azimuth and whether each is used.
- `rate`, `model` and `nmea` with nothing after them show the current value.
- `ubx CLASS ID` sends a UBX frame with an empty payload, which is how every
  setting is asked for, and prints the answer in hex. `ubx 0a 04` asks for the
  version. The class and id are in hex.

The third group change the receiver:

- `rate HZ` sets how many fixes it works out a second.
- `model NAME` sets the movement it expects: `portable`, `stationary`,
  `pedestrian`, `automotive`, `sea`, `airborne1g`, `airborne2g` or
  `airborne4g`.
- `nmea SENTENCE on`, `off` or a number N turns one kind of sentence on or
  off, or sends it only every N fixes. This applies to the port the command
  arrives by and no other, so trimming what USB carries leaves the UART as
  it was.
- `save` stores the current settings so that they survive a power cycle, on
  a board with somewhere to keep them: see below.
- `defaults` puts every setting back to its factory value and clears whatever
  `save` stored.
- `reset hot`, `warm` or `cold` restarts the search for satellites. `hot`
  keeps everything the receiver knows, `warm` makes it fetch the satellites'
  precise orbits again, and `cold` makes it forget everything, which is the
  way to time a start from nothing. Only the positioning part restarts, so a
  receiver on USB stays connected.
- `ubx CLASS ID PAYLOAD` sends a frame with a payload, in hex, for anything
  the commands above do not cover.

It exits 0 when the command worked, 1 when it did not, with a line on stderr
saying why, and 2 when the command line was wrong.

## What is worth changing

Nothing has to be. A u-blox receiver starts sending positions as soon as it
has power, and `watch` works on one that has never been configured. These are
the settings that sometimes earn a change:

- **The rate.** One fix a second is the default. A u-blox 6 goes to 5 a
  second and a u-blox 7 to 10, which matters for something moving quickly and
  not otherwise. Asking for more is not refused: the u-blox 7 this was tried
  on took 20, read it back as 20, and went on sending about 9 fixes a second,
  the same as it did when asked for 10. So the rate `rate` prints is the one
  the receiver has stored, and `raw` is how to see what it delivers.
- **The model.** `portable` is the default and a fair compromise. `stationary`
  steadies a receiver that never moves, such as one kept for the time,
  `pedestrian` and `automotive` suit what they say, and the airborne models
  are the ones that go on working at altitude: each of the others stops
  giving fixes above a ceiling of its own, 12 km at the highest.
- **The sentences.** By default it sends six kinds every second, and several
  repeat each other. `nmea GLL off` and `nmea VTG off` lose nothing that RMC
  does not also say. `nmea ZDA on` adds the one sentence that carries the full
  date and time and nothing else.
- **Saving.** A changed setting lasts until the receiver loses power. `save`
  writes it to battery backed memory and to whatever lasting store the board
  has, which is flash inside some modules and a small EEPROM beside others.
  Many boards have neither, and then a saved setting lasts only as long as
  the backup battery or capacitor holds, which can be hours. `ROM CORE` in the
  text a receiver sends as it starts, which `raw` shows, means the module has
  no flash of its own.

On a UART there is one more thing to mind, which USB does not have. At 9600
baud the port carries 960 characters a second, and the default six sentences
come to about 500 with a full sky, so they stop fitting at two fixes a
second. Sentences have to be turned off first, or the baud rate raised. This
has no command for the baud rate; it is the CFG-PRT message, and `ubx` will
send it.

## Which receiver it really is

`info` asks the chip, and its first line is worth reading once. Boards sold as
NEO-6M do not always carry a u-blox 6: the receiver this was written against
was taken for one and says it is a u-blox 7.

```
Receiver on COM12
  generation  u-blox 7
  hardware    00070000
  software    1.00 (59842)
              PROTVER 14.00
              GPS;SBAS;GLO;QZSS
  port        USB
  accepts     UBX NMEA RTCM
  sends       UBX NMEA
  rate        1 Hz, a fix every 1000 ms
  model       portable
  fix mode    2D or 3D
  horizon     satellites below 5 degrees ignored
  using       GPS SBAS QZSS
  not using   GLONASS
  antenna     OK, power on, gain 61%, noise 104
  time        not known yet
  now         no fix, 0 satellites used
```

The generation is named for u-blox 6, 7 and 8, from the hardware number. The
messages this uses are taken from the u-blox 6 and u-blox 7 protocol
specifications, which share all but two: the systems in use and the fix in
one message both came with the 7, so on a u-blox 6 `info` leaves the first
out and says to run `watch` for the second. Later generations have been
retiring the older messages, and a receiver that no longer knows one is
treated the same way: its line is left out of `info`, and a command that
depends on it says the receiver did not answer.

## What has and has not been tried

Every command that listens or asks was run against a real receiver, a u-blox
7 with ROM firmware 1.00 on its own USB port: first indoors, where it had no
fix, then with some view of the sky, where it came and went between no fix, a
2D fix from three satellites and a 3D fix from four. What `watch` made of
each of those seconds was compared with the position, time, speed and
satellite counts worked out separately from the same second's sentences, and
agreed. `info` gave the same position from the receiver's own binary message,
and `sats` marked as used the satellites the sentences named.

The `info` shown above is what it printed indoors. The `watch` lines with a
fix are made from sentences written for the purpose, which keeps a real
position out of this file.

Of the commands that change the receiver, `rate`, `model` and `nmea` were run
against it too. Each change was read back and seen in what the receiver then
sent, 5 and 10 fixes a second, a sentence switched on, one switched off and
one thinned to every fifth fix, and afterwards its settings were put back and
compared, byte for byte, with a copy taken beforehand.

`save`, `defaults` and `reset` have been run only against the stand-in in the
tests, which checks the bytes they send against the frames u-center sends for
the same thing. They have not been sent to a real receiver, and nothing here
has been tried on a u-blox 6, on a UART, or on Linux or macOS.

## Tests

```
python3 -m unittest
```

74 tests, standard library only, in under a second. They open no port and do
not need pyserial: each runs the command line against a stand-in port that
answers UBX frames with the payloads the real receiver gave, copied in byte
for byte. `check.sh` runs exactly that and is what CI runs, on
`ubuntu-latest`, per `ci.json`.
