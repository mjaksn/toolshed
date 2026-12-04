# AGENTS.md

Instructions for AI coding agents working in this repository. Every agent that
reads an `AGENTS.md` gets these, which is why they live here and not in a
vendor-specific file. `CLAUDE.md` is a one line pointer to this file and holds
nothing of its own.

## What this project is

A collection of small scripts and helper apps that belong to no particular
project. It is not a project itself and should not be made into one: there is
no package here, no shared library, no root build, and nothing to install.

The test of whether something belongs is in the README, and it is worth reading
before adding anything, because the interesting half of it is what to keep out.

## Data sensitivity: Level 3

This project holds credentials for other systems, or creates data that is
private in itself. Assume any real configuration, state or output file from
a running copy contains secrets.

- Never write a real credential, token, key or private record into the
  repository, a commit message, an issue, a pull request, a log line or a
  test fixture. Examples use values that are obviously fake.
- Do not print, log or quote a secret. When a file that may hold one has to
  be read, report its key names and structure and leave the values out.
- Call out, for the author to review, any change to how a secret is stored,
  transmitted, logged or displayed.
- If a real secret is found in the tree or in the history, stop and tell the
  author. It has to be rotated, not only removed.
- Screenshots, sample output, logs, captures and fixtures taken from the
  author's own running of the software are personal data. Scrutinise every
  one before it is published anywhere, and prefer synthetic data.
- Real data is shared only after a case by case check of exactly what will
  be shared, or through an established anonymisation process for that data
  source. Do not decide this alone: ask the author.
- Before adding code, assets or data that somebody else wrote, check that its
  licence allows the use and is compatible with this project's own licence.
  Keep the notices the licence requires, record the source and version, and
  add nothing whose licence or origin is unknown.

## Layout

One directory per tool at the top level, named after the tool, each one
self-contained: its own README, its own dependencies if it has any, its own
tests if it has any, and its own `ci.json` if it wants CI to check it. Nothing
imports across tool directories.

That rule is the whole architecture, and it is easy to erode with a helper that
two tools want. Copy it into both rather than creating a root package. When
copying genuinely stops being tolerable, the answer is a real package published
properly, not a shared directory here.

## Environment

- Languages: mixed on purpose. PowerShell, Python and shell are all expected.
- Platform: written on Windows 11 with PowerShell 7. Python tools should stay
  cross-platform unless the tool is inherently about Windows, in which case say
  so in its README.
- Package manager: whatever the individual tool declares. There is none at the
  root.

There is no repository-wide setup command. A checkout is ready to read, and a
tool is set up by following its own README.

## Commands

| Task | Command |
| --- | --- |
| Install | none at the root; per tool, see its README |
| Test | none at the root; per tool, see its README |
| Lint | `ruff check .` |
| Check one tool | `cd <tool>`, then the `check` command from its `ci.json` |
| Type check | none configured |
| Format | none configured |
| Run | per tool, see its README |

`ruff check .` was run in this checkout and passes. It covers nine places
now: `apitrace/apitrace.py`, which carries its own `apitrace/ruff.toml`
switching off three stylistic rules for that one file with a reason beside
each; the two files in `WinEvents`, which carry a `WinEvents/ruff.toml` of the
same kind; the two files in `smtp-sink`, which carry a `smtp-sink/ruff.toml`
turning off `BLE001` and `S110` for the handlers that keep one bad client or
one failed forward from taking the server down, again with a reason beside
each; the two files in `lock-hashes`, the six in `ha-rest-yaml`, the two
in `ReceiveFile`, the two in `cube-lite-ddp` and the two in `ublox-gps`,
which pass on the defaults and carry no `ruff.toml`; and
`.github/changed_tools.py`, the CI plumbing. It
runs repository-wide and unconditionally, so any Python that lands is linted
on arrival whatever else a change touched. CI installs ruff from
`.github/requirements-lint.txt`, pinned by version and hash, so the same
version can be had locally with
`pip install --require-hashes --requirement .github/requirements-lint.txt`.

Fifteen tools have a check. `cd dispatch-desk && ./check.ps1` runs
PSScriptAnalyzer over that directory and then `test.ps1`, and takes about a
minute the first time, because it fetches the analyzer and the YAML parser,
and seconds afterwards from the cache. It passes with nothing reported and 88
cases passing. The tests drive the module with canned answers instead of
talking to GitHub, so they need no token, but they do let it fetch
powershell-yaml, which means a machine with no route to the PowerShell Gallery
cannot run them. `cd claude-sessions && ./check.ps1` is a copy of that script
pointed at its own directory, with its own settings file, and passes the same
way; the copies are deliberate and may drift. `cd RemoveNewline &&
./check.ps1` fetches the analyzer the same way, from the same cache, and then
runs the module's tests, `cd install-modules && ./check.ps1` does the same
for that tool's 46 cases, and `cd python-release && ./check.ps1` does it for
that script's 102, which need git and nothing else, because each builds a
throwaway project with a bare repository standing in for origin and fakes gh
and the prompts. `cd BasicUpsAdapter && bash ./check.sh` runs the
Node test suite with nothing to install, and `cd WinEvents && bash ./check.sh`
installs the pinned test dependencies and runs pytest; the second is Windows
only, because pywin32 is. `cd lock-hashes && bash ./check.sh` runs its
unittest suite with nothing to install, `cd ha-rest-yaml && bash
./check.sh` does the same for that tool's 7 tests, and `cd smtp-sink && bash
./check.sh` does it for that tool's 166, which need no network: the server
tests bind the loopback address on a port the operating system picks, the
syslog tests replace the logger or the connect with a mock, or open their own
loopback listener, and the webhook tests run a small HTTP server of their own
on the loopback address. They take about four seconds, or about ten on
Windows, where each of the two refused loopback connections in the syslog
tests costs two seconds. `cd easy-systemd && bash ./check.sh` installs,
reinstalls, restarts and removes real services named `es-check-*` and checks
what each one runs. It needs Linux booted with systemd, and root, which it
takes with sudo when started without it, and it removes everything it
created on the way out, pass or fail. It takes about six seconds; it cannot
run on Windows itself, and was run under WSL. `cd lid-ignore && bash
./check.sh` tries that script's file helpers on files of their own and then
runs it for real: it writes the logind drop-in, restarts logind and
configures a throwaway user named `lid-check` whose desktop tools are
stand-ins, and it puts every file in `/etc` back and removes the user on the
way out, pass or fail. It has the same needs as the easy-systemd check,
takes about three seconds, and was also run under WSL. `cd ReceiveFile &&
bash ./check.sh` runs that tool's 25 unittest tests with nothing to install;
they start the real server on the loopback address, on a port the operating
system picks, saving into a temporary directory, and take about two seconds.
`cd cube-lite-ddp && bash ./check.sh` runs that tool's 37 unittest tests with
nothing to install; they run the bridge against a stand-in lamp on the
loopback address, on ports the operating system picks, and take about sixteen
seconds, or about twenty on Windows. `cd ublox-gps && bash ./check.sh` runs
that tool's 111 unittest tests with nothing to install, pyserial included,
which the tool needs only to open a real port; they run its commands against
a stand-in serial port that answers as a real receiver did, and take about a
second. Every one of these was run in this checkout and passes.

Every command in this table has been run in this repo and its output verified.
If one is added without running it, mark it `UNVERIFIED` rather than implying
otherwise.

## Conventions

Dependencies are pinned by version and by hash, in whatever file the tool's
ecosystem uses, and no third-party release is used within seven days of being
published. A tool with dependencies pins them in its own directory.

A new tool arrives with a README that says what it does, what it needs, and how
to run it. That README is the only documentation a reader of that tool is
promised, so it carries the whole story rather than deferring to the root.

Prose here, including code comments and anything the tools print, avoids em
dashes and double hyphens used as punctuation. A long command line option keeps
its two leading hyphens, and hyphenated words are ordinary spelling.

## How CI decides what to run

CI runs one workflow, `.github/workflows/ci.yml`, and it has four jobs.

`changes` works out which tools a change touched. It runs
`.github/changed_tools.py`, which walks the top level for directories holding a
`ci.json`, intersects them with the directories the diff touched, and prints
the survivors as a JSON array of matrix entries. Each entry carries the tool's
name, the runner it wants and the command to run there.

`lint` runs `ruff check .` over everything, unconditionally. Some of what it
covers is the CI plumbing, which every tool depends on, so it has to be checked
whatever a change touched; the rest is whatever Python the tools have brought
with them, each linted on its own terms, through a `ruff.toml` in its
directory where it needs one.

`tools` takes that array as its matrix, so it runs once per changed tool, on
that tool's own runner, from that tool's own directory. It does not run at all
when the array is empty.

`gate` is the single check for branch protection to require.

### Giving a tool a check

Put a `ci.json` in the tool's directory with two keys:

```json
{
  "runner": "windows-latest",
  "check": "pwsh -File ./check.ps1"
}
```

`runner` is a GitHub hosted runner label. `check` runs from the tool's own
directory, under bash on every runner, and must exit non-zero on failure. A
tool wanting another interpreter names it in the command, as the example does,
because the shell cannot be chosen per tool: see the gotcha below.

A tool with no `ci.json` is never checked, which is the ordinary state for a
script with nothing to run against it and not a thing to apologise for.

Nothing in the workflow knows the name of any tool, and adding one must not
require editing it. If a change to CI would need a tool named in the root, that
is the signal it is being done the wrong way.

The command in `check` is run as written, so a `ci.json` deserves the same
reading in review as the script beside it.

### Why it is shaped this way

The obvious arrangement is a workflow per tool with a `paths:` filter, and it
is a trap. A workflow skipped by a path filter reports nothing at all, so a
required check on one sits in Pending forever and the pull request can never
merge. GitHub's own advice is to avoid requiring a workflow that can be
skipped. Hence one workflow, an unconditional `gate`, and the conditionality
pushed down into a job inside it.

## Testing

There is no repository-wide suite. A tool with tests keeps them inside its own
directory and its README says how to run them. Adding tests to a tool that has
none is welcome; adding a root-level harness that reaches into every tool is
the shared-library mistake wearing different clothes.

## Gotchas

- **Line endings are set per language, not per repository.** `.gitattributes`
  gives PowerShell and batch files CRLF, holds the LF-native languages at LF,
  currently shell, Python, C, JavaScript, JSON and Markdown, along with the
  `.env.example` settings templates that bash sources, and leaves everything
  else to `text=auto`, which stores LF and checks out whatever the platform
  uses, so those files are CRLF in a Windows working copy and git says so on
  the first `git add`. That list is a summary and the file is the
  authority: a language added there without this line being updated makes this
  sentence wrong. PowerShell on Windows is the common case for the tools here,
  and some hosts are fussy about the shebang line in a shell script that arrived
  with CRLF. Do not normalise a file against that.
- **CI's `gate` job is the only check worth requiring.** A job added above it
  but left out of its `needs` and its final step runs and is then ignored,
  which is worse than not running at all.
- **`gate` treats a skipped job differently depending on which job it is.** A
  skipped job reports `skipped` rather than `success`, so a gate that accepts
  only `success` fails the moment anything conditional is skipped. `tools` is
  conditional and skipped is its ordinary resting state, so `gate` accepts it.
  `changes` and `lint` run on every trigger, so for them anything but `success`
  is a failure, and that includes `skipped`: a `changes` job that did not run
  means `tools` was skipped for want of a matrix rather than for want of work.
  A new job needs deciding into one of those two camps rather than copied into
  whichever line is nearest.
- **`ruff check .` is not the same check on Windows as it is in CI.** Some
  rules are about the filesystem rather than the source, and simply do not fire
  where the concept does not exist. `EXE001`, a shebang on a file without the
  executable bit, is the one that has already cost a CI run: it passes locally
  on Windows and fails on the linux runner. A new script with a shebang wants
  `git update-index --chmod=+x` on it, and a green local lint is not proof.
- **`shell` refuses an expression, and refuses it loudly.** `runs-on` and
  `working-directory` both take a `matrix` value, so `shell` looks like it
  should too. It does not, and the result is not a job that fails: the workflow
  does not start at all, and the run says only that there is a file issue, with
  no annotation naming the line. That is why the per tool declaration carries a
  runner but not a shell. See actions/runner#444.

## Out of bounds

- Do not push, open or edit pull requests or issues, or take any other action
  that leaves this machine, without explicit permission.
- Do not add a root `pyproject.toml`, a root package directory, or anything
  else that turns the collection into a single project.
