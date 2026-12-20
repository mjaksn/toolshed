# toolshed

[![CI](https://github.com/mjaksn/toolshed/actions/workflows/ci.yml/badge.svg)](https://github.com/mjaksn/toolshed/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/mjaksn/toolshed/blob/main/LICENSE)

Small scripts and helper apps that belong to no particular project. Anything
useful enough to keep and too small, too general, or too unrelated to live in
a repository of its own goes in here.

## What is in here

- [AudioViz](AudioViz/), a music visualizer in one HTML file, in the style
  of the old feedback visualizers: it listens to a microphone, another browser
  tab such as the Spotify web player, or an audio file, and draws with WebGL 2,
  with eight presets, per-preset colour palettes and adjustable onset
  detection. No dependencies.
- [BasicUpsAdapter](BasicUpsAdapter/), an HTTP adapter for a CyberPower UPS on
  Linux: it reports what `pwrstat` knows and can shut the machine down, both
  behind a static key. Node, no dependencies.
- [apitrace](apitrace/), a Win32 API call tracer, the Windows analogue of strace:
  it launches a program as a debuggee and logs the calls it makes into the DLLs
  you select. In C and in Python, the same program twice.
- [borg-docker](borg-docker/), a pair of bash scripts for nightly, encrypted,
  append-only Borg backups of Docker hosts: one sets a host up to stop its
  containers, back up their projects and volumes to a Borg server over SSH and
  start them again, and the other prunes every client's repository on the
  server, the one place deletion is possible.
- [claude-sessions](claude-sessions/), PowerShell scripts that record which Claude
  Code sessions are open in a console window and reopen them after a reboot.
- [cube-lite-ddp](cube-lite-ddp/), a Python script that shows LedFx on a
  Yeelight Cube Lite: it takes DDP frames and passes them to the lamp's 20 by 5
  pixel matrix over the lamp's undocumented UDP session, up to 30 a second.
  Standard library only.
- [dispatch-desk](dispatch-desk/), a PowerShell module that creates Windows
  desktop shortcuts, each one dispatching a GitHub Actions workflow and then
  watching the run through to its conclusion.
- [easy-systemd](easy-systemd/), a pair of bash scripts: one installs any
  command line as a systemd service that starts at boot and is restarted when
  it stops, and the other removes the services the first created and nothing
  else.
- [EdfiScripts](EdfiScripts/), simple batch scripts providing basic automation of
  common tasks when doing local Ed-Fi ODS platform development, and very possibly
  outdated now.
- [ha-rest-yaml](ha-rest-yaml/), a Python script that asks a few numbered
  questions about an OpenAPI 3 document and writes the Home Assistant YAML for
  a RESTful sensor, binary sensor or command on one of its endpoints, with a
  script beside a command that offers each parameter as a field. Standard
  library only.
- [install-modules](install-modules/), a PowerShell script that links every
  module in the shed into PowerShell's module path, for PowerShell 7 or
  Windows PowerShell 5.1 or both, so they autoload by name in any session.
- [lid-ignore](lid-ignore/), a bash script that makes a laptop running Linux
  ignore its lid, so it can run closed as a server: it sets the login manager,
  UPower, acpid and whichever desktop environments it finds, reports each
  change, and is safe to run again.
- [lock-hashes](lock-hashes/), a Python script that rewrites a pip requirements
  file so every pin carries the hashes `pip install --require-hashes` checks
  against, with a check mode for CI. Standard library only.
- [python-release](python-release/), a PowerShell script that releases a Python
  project in two steps: it bumps the version everywhere it is recorded, writes
  the changelog entry and opens the pull request, then after the merge tags
  `main` and pushes the tag that triggers the release workflow.
- [ReceiveFile](ReceiveFile/), a Python script that serves a page for uploading
  one file from a browser, saves the first file sent under the name given, and
  exits. Standard library only.
- [RemoveNewline](RemoveNewline/), a PowerShell module whose one command strips
  every line break from a text file, in every form a line break takes, and
  keeps the encoding and byte order mark it found.
- [smtp-sink](smtp-sink/), a Python script that runs an SMTP server on a LAN
  which accepts mail and never delivers it, appending each message to a log
  file and optionally forwarding a summary to syslog and the whole message, as
  JSON, to a webhook, for the devices that can only report by sending mail.
  Standard library only.
- [ublox-gps](ublox-gps/), a Python command line for a u-blox GPS receiver on
  a serial port, the kind sold on small boards as NEO-6M: it shows the fix,
  the time and the satellites, says which chip the board really carries and
  how it is set up, maps which way its view of the sky is open, and sets the
  fix rate, the movement model and the sentences sent. Needs pyserial.
- [WinEvents](WinEvents/), a small Tk viewer for the classic Windows event logs,
  written while learning how Windows stores them: the log list comes out of the
  registry and the message text is assembled from the source's message DLL.

## What belongs here

A thing belongs in the shed when all three are true:

- It is useful more than once. A command run and forgotten does not need a home.
- It is not anchored to another project. Something only nettail or readerboard
  would ever run belongs in nettail or readerboard, where it stays next to the
  code it knows about.
- It is too small to carry a repository of its own. When one of these grows a
  release, a package on an index, an issue tracker, or users other than me, that
  is the signal to lift it out into its own repository rather than let the shed
  become the place a real project hides.

Languages mix here on purpose. PowerShell, Python and shell all end up in the
same shed because the sorting that matters is by task, not by runtime.

## Layout

One directory per tool at the top level, named after the tool, and each one
self-contained: its own README saying what the tool does and how to run it, its
own dependencies if it has any, its own tests if it has any, and its own
`ci.json` if it wants CI to check it.

Self-contained is the rule that keeps this repository from turning into a
project. Nothing imports across tool directories, and there is no shared
library at the root. Two tools that need the same helper each keep a copy, and
if that ever becomes genuinely painful the answer is a package, published
properly, rather than a root directory everything reaches into.

## Running one

Each tool's README is the instruction. There is no repository-wide install step
and nothing to build at the root, because there is no repository-wide anything:
a tool is fetched, read, and run on its own terms.

## Checks

CI checks a tool only when a change touches it, and runs that tool's own check
rather than something generic imposed from the root.

A tool opts in with a `ci.json` in its directory:

```json
{
  "runner": "windows-latest",
  "check": "pwsh -File ./check.ps1"
}
```

`runner` is the GitHub hosted runner it needs, which matters here because the
shed mixes PowerShell on Windows with things that want Linux. `check` runs from
the tool's own directory, under bash on every runner, and fails the build by
exiting non-zero. A tool wanting another interpreter names it in the command,
as this one does. Running the check by hand is the same command from the same
place, so a check that passes locally is the check CI runs.

A tool with no `ci.json` is not checked, and most will not have one. There is
no penalty for that, and nothing at the root has to be edited either way: the
workflow finds the tools by looking, never from a list.

Fifteen tools have a check now. `dispatch-desk` runs PSScriptAnalyzer, fetched
from the gallery and verified against a recorded hash rather than installed, so
what the check ran against is the same module every time. That is the same
arrangement the tool already uses for powershell-yaml at run time, and for the
same reason, and it then runs its own tests. `claude-sessions` runs a copy of
that analyzer script pointed at its own directory, with its own settings file.
`RemoveNewline`, `install-modules` and `python-release` fetch the analyzer the
same way and then run their own tests, written in plain PowerShell.
`BasicUpsAdapter` runs its own test suite under `node --test`, with nothing to
install first. `WinEvents` installs its test dependencies, pinned by version and
hash, and runs `pytest`. `lock-hashes`, `ha-rest-yaml`, `smtp-sink`,
`ReceiveFile`, `cube-lite-ddp` and `ublox-gps` run their own tests under
`unittest`, with nothing to install; `smtp-sink` and `ReceiveFile` start their
real servers on the loopback address and talk to them in SMTP and HTTP, and
`cube-lite-ddp` runs its bridge there against a stand-in lamp, so none of the
three needs a network or privileges, and `ublox-gps` runs its commands
against a stand-in serial port that answers as a real receiver did, so it
needs neither a receiver nor pyserial. `easy-systemd`
and `lid-ignore` are the exceptions to that: the first installs, restarts and
removes real services on the runner's own systemd and checks what each one
ends up running, and the second writes the logind drop-in, restarts logind and
configures a throwaway user, then puts everything back as it was; both need
root, which they take with `sudo`. Those last ten each keep the command in a
`check.sh` beside its `ci.json`, so the check CI runs is one a person can run
too.

## Licence

MIT. See [LICENSE](LICENSE).
