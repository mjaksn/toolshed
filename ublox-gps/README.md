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
2026-12-02 12:35:19 UTC  3D fix  48.117300, 11.516667  545.4 m  0.5 km/h  4 satellites used, 11 in view  HDOP 0.9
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
- `sky` listens for `--minutes N`, or until Ctrl+C, and then shows how well
  satellites were heard from each part of the sky: see below. `--silent`
  keeps it quiet until then, and pressing `p` shows the same so far without
  stopping it.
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

## Which way the sky is open

A receiver knows where each satellite ought to be, and says how strongly it
hears each one, so what it cannot hear outlines what is in the way. `sky`
gathers that up. Each time the receiver reports, every satellite it lists is
one look at the piece of sky that satellite was in, and the sky is cut into
eight directions by three bands of height above the horizon. A satellite listed
once for each of two signals, as newer receivers do, is still one look, and
heard if either signal was. A list that arrives with a sentence missing is
left out rather than taken for a whole one.

While it listens it prints a line for each report that brought a whole
list of satellites, which a u-blox receiver sends once a second unless it
has been told otherwise, so there is something to watch. The line comes as
the next report begins, once that one is known to be complete. It gives the
time, the fix, where that puts the receiver, its height and speed, its
heading when it is moving, how many satellites the fix used, and then, over
every satellite system the receiver lists, how many satellites it placed in
the sky, how many of those it heard, and the strongest signal.

```
12:35:19 UTC  3D fix  48.117300, 11.516667  545.4 m  0.5 km/h  heading 84  HDOP 0.9  4 used, 4 of 11 heard, strongest 43 dBHz
12:35:20 UTC  3D fix  48.117300, 11.516667  545.4 m  0.5 km/h  heading 84  HDOP 0.9  4 used, 4 of 11 heard, strongest 43 dBHz
```

Those two lines are made from the sentences the tests use, which keeps a
real position out of this file. A receiver with no fix yet prints
`no time yet  no fix  0 of 5 heard` and the like.

`--silent` leaves those lines out, which suits a run of hours. When it
stops, it says how long it listened and how many looks it took, and shows
two tables of the whole sky. These, like the lines above, are what it makes
of the made-up satellites in the tests, eleven of them, sent twice:

```
Signal when heard, in dBHz, by direction and elevation in degrees
              N   NE    E   SE    S   SW    W   NW
60 to 90      .    .    .    .    .    .    .   40
30 to 60      .   42    .    .    .   39    .    .
 0 to 30      -    .    -    .    -    -    -   43

Share of looks heard, in percent
              N   NE    E   SE    S   SW    W   NW
60 to 90      .    .    .    .    .    .    .  100
30 to 60      .  100    .    .    .   50    .    .
 0 to 30      -    .    -    .    -    -    -  100
```

After them the same looks are drawn again as four pictures, each measure
once for the northern half of the sky and once for the southern:

```
The same looks drawn flat, as the sky seen facing north and facing south,
once for each measure and cut finer: 15 degrees of direction by 18 of
elevation. The horizon runs along the bottom and straight up is the top
row. The top is stretched: the sky overhead is one small patch, drawn
here as wide as the horizon, so one satellite passing overhead can mark
several columns.

Northern sky, signal when heard, in dBHz
72 to 90     .   .   .   .   .   .   .   .   .   .   .   .
54 to 72     .  40   .   .   .   .   .   .   .   .   .   .
36 to 54     .   .   .   .   .   .   .   .   .   .  42   .
18 to 36     .   .   .   .   .   .   .   .   .   .   .   .
 0 to 18     -   -  43   .   .   .   -   .   .   .   .   .
          W          NW           N          NE           E

Southern sky, signal when heard, in dBHz
72 to 90     .   .   .   .   .   .   .   .   .   .   .   .
54 to 72     .   .   .   .   .   .   .  39   .   .   .   .
36 to 54     .   .   .   .   .   .   .   .   .   .   -   .
18 to 36     .   .   .   .   .   -   .   .   .   .   .   .
 0 to 18     .   -   .   .   .   .   .   .   .   .   -   .
          E          SE           S          SW           W

Northern sky, share of looks heard, in percent
72 to 90     .   .   .   .   .   .   .   .   .   .   .   .
54 to 72     . 100   .   .   .   .   .   .   .   .   .   .
36 to 54     .   .   .   .   .   .   .   .   .   . 100   .
18 to 36     .   .   .   .   .   .   .   .   .   .   .   .
 0 to 18     -   - 100   .   .   .   -   .   .   .   .   .
          W          NW           N          NE           E

Southern sky, share of looks heard, in percent
72 to 90     .   .   .   .   .   .   .   .   .   .   .   .
54 to 72     .   .   .   .   .   .   . 100   .   .   .   .
36 to 54     .   .   .   .   .   .   .   .   .   .   -   .
18 to 36     .   .   .   .   .   -   .   .   .   .   .   .
 0 to 18     .   -   .   .   .   .   .   .   .   .   -   .
          E          SE           S          SW           W

A dot is sky no satellite was listed in.
A dash is sky where one was listed and never heard.
```

Each picture is half of the sky laid flat, as it looks facing that way: in
the northern one west is at the left and east at the right, and in the
southern one east is at the left. Direction runs across in columns of 15
degrees and elevation up in rows of 18, so a satellite low in the south east
is at the bottom left of the southern picture. The real sky narrows to a
point overhead and a flat picture does not, so the top row is the stretched
one: its twelve columns are all one small patch of sky.

Pressing `p` while it listens shows all of this as far as it has got, under
a first line that says `so far`, and then it carries on listening. It
counts the second still arriving once that second ends, so a `p` pressed
part way through one leaves it out. It works with `--silent` too, which
makes it the way to look in on a long run without ending it. The key is
looked for as each sentence arrives, so a receiver that has stopped
sending leaves it waiting until the next one does. It is read as it is
pressed, without Enter, and only a lower case `p` counts. Every other key
it reads is thrown away unseen; one typed after it last looked, as when
the receiver has gone quiet or the run is ending, is left for the shell.

It reads the keyboard only when both its input and its output are the
terminal. With the output going to a pager, as with `| less`, the keys are
the pager's, and with it going to a file or through `tee` there is nobody
watching it, so in each of those, and with the input redirected, `p` does
nothing. On Linux and macOS a run in the background, whether started with
`&` or moved there with Ctrl+Z and `bg`, leaves the keyboard alone, and
takes it again when brought back with `fg`. Windows gives no way to tell
such a run apart, so one started with `start /b` takes keys typed in the
console it shares, and so does one with its input redirected from `NUL`.

Read as a real view, those would say the sky is open high in the north west
and at middle height to the north east, and closed low down nearly all the
way round: of seven satellites listed low, only one, in the north west, was
heard. The pictures say more than the tables about the south west: of the
two satellites there at middle height, the higher one was heard and the one
lower down toward the west was not. Under an open sky signals of 40 to 50
are typical, a figure from general experience of these receivers and not
measured here, and they are lower near the horizon than overhead. So a
strong signal low down means more than one high up, and a weak one high up
means more than one low down.

How much to make of it:

- **Minutes give a sketch, a day gives a map.** In two minutes each satellite
  has hardly moved, so each number is one or two satellites in one place. The
  satellites cross the sky in a few hours and repeat their tracks daily, so
  half a day or more fills the pieces in. `p` at any point shows what has
  been gathered so far and carries on; Ctrl+C shows it and stops, and so does
  losing the port.
- **The lowest band is the least telling.** It holds a satellite 3 degrees
  up along with one at 25, and few places hear anything on the horizon
  itself. A dash there may be no more than that.
- **A tilted antenna looks like a wall.** These antennas hear best straight
  out from their flat face. One lying on its side hears well that way and
  badly overhead with nothing in the way at all.
- **Some sky is always empty.** From the middle latitudes no GPS satellite
  ever passes low through the sky toward the nearer pole, north in the
  northern hemisphere. Dots there are the orbits, not an obstruction.
- **A reflection counts as heard.** A signal that bounces in off a building
  opposite arrives from a satellite that is in fact hidden, usually weakened.

It reads the GSV sentences, which a u-blox receiver sends by default, and
says so if none arrive. The receiver can list a satellite it hears before
it knows where that satellite is, and leaves its place empty; `sky` counts
only the ones it places. It works out where they are from the satellites it
hears, so one started from cold places few at first and more over its first
quarter of an hour.

## Which receiver it really is

`info` asks the chip, and its first line is worth reading once. Boards sold as
NEO-6M do not always carry a u-blox 6: the receiver this was written against
was taken for one and says it is a u-blox 7. It is a Goouuu Tech GT-U7, a
module sold as compatible with the NEO-6M, whose USB port is wired to the
chip's own USB, so it appears as u-blox's USB device with no serial adapter
in between.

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

`sky` was run against it for a couple of minutes at a time, and never for
the hours it is meant for; the tables and pictures above are made-up
satellites, not that run, which keeps the view from a real place out of
this file. Those runs came before it counted the way it does now, one look
for each satellite each time the receiver reports, from whole lists only,
and before its line carried the fix: then it counted every list as it came
and printed a line for each with the satellite counts alone. The present
counting and line, stopping it with Ctrl+C, and losing the port part way
were all tried only against the stand-in in the tests. So was `p`, with the
keys handed in by the tests. Reading the key itself has been tried on a
Linux terminal the tests make for it, but not by pressing it on a real
one. On Windows only what it makes of the characters a console gives has
been tried, against a stand-in console, and never a real one.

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

119 tests, standard library only, in about a second. They open no port and do
not need pyserial: each runs the command line against a stand-in port that
answers UBX frames with the payloads the real receiver gave, copied in byte
for byte. `check.sh` runs exactly that and is what CI runs, on
`ubuntu-latest`, per `ci.json`.
