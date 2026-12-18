# Agent tracker: re-implementation spec

This directory, with `conformance/`, is everything needed to rebuild the agent tracker: a local
background process that tracks Claude Code and OpenCode sessions, alerts the user when one needs
input, serves a dashboard, watches their pull requests and keeps a monthly work log.

A rebuild that passes the suite should match the original in roughly 90 to 98 percent of its
behaviour and look and feel. The rules are the contract; the reference pictures and the prose
around them settle what a test cannot.

## How to use it

Build in the order below and run `python3 conformance/run.py -p 'test_0[0-N]_*.py'` (`N` = the stage
number just finished) followed by `python3 conformance/check_traceability.py`. Set
`AGENT_TRACKER_IMPL=/path/to/app` to test an app outside this repo. Read `09-decisions.md` for the
shape of the whole and the reasons behind the surprising rules.

The stages are not independent, so stages 1 and 2 are not fully green on their own. Their tests
start the tracker and read what it makes of the files, notifications and work log, so some of them
need a later stage's behaviour. Treat stages 1 to 6 as one build: expect the tests below to stay red
until the stage named, and expect all of stages 1 to 6 green once stage 6 is in.

Suggested order:

1. Stages 1 and 2 together: storage and config loading, `bin/cc-hook`, `bin/agent-state`, `/api/health`,
   test mode (several stage 1 tests drive the hook and `agent-state`), then the OpenCode plugin.
2. Stage 3, the engine: the poll loop, rows, alerts, `GET /api/state`. The OpenCode and Claude Code
   collectors of stage 2 are checked through its snapshot.
3. Stages 4, 5, 6 (work log, PR watcher, model features), in any order.
4. Stage 7, the dashboard, then stage 8, the installer.

Tests that need a later stage (the stage of the tests; the stage to have built; the rules, as the
number after `R-STO-`, `R-SES-`, `R-ENG-` or `R-LOG-`). The list was derived from the calls each test makes, so a
rule with a test of its own stage plus a test that needs more is listed once, under the later stage;
treat it as a guide, not a proof:

| Tests of | Need stage | Rules |
|---|---|---|
| 1 | 3 (engine) | STO 10, 14, 20, 21, 26, 30, 32, 34, 35, 40, 43, 45, 48, 49, 64, 65, 66, 69, 73, 74, 77, 84 |
| 1 | 4 (work log) | STO 22, 23, 60, 83, 93 |
| 1 | 5 (PR watcher) | STO 27, 36, 50, 59, 62, 67, 68, 81, 92 |
| 1 | 6 (model features) | STO 02, 03, 06, 24, 37, 38, 39 (the briefing and recap members of the snapshot), 47 (its federal-holiday tests read `bin/standup`), 51 to 58, 71 |
| 2 | 3 (engine) | SES 43, 44, 45, 61 to 103 (the Claude Code and OpenCode collectors are read through `GET /api/state`) |
| 3 | 4 (work log) | ENG 37, 42 to 45, 84, 90 to 92, 102 (they read the month work-log file the work-log stage writes) |
| 3 | 5 (PR watcher) | ENG 58 (a batch that includes PR alerts) |
| 4 | 6 (model features) | LOG 22 to 26 (the "Pick up here" block is written by a briefing run) |

Stage 1 and 2 tests not listed (the hook, `bin/agent-state`, key and file formats, config loading seen
through `/api/health`, such as STO 15, 28, 82 and SES 24, 40 to 42) need only stages 1 and 2. The plugin
tests (`SES 104` to `SES 125`) need Node and the stage 2 files only. Apart from the rows above, stages 4 to 8 need
only their own stage and earlier ones.

## Constraints

- Python 3.9 standard library only. Runs on macOS under `/usr/bin/python3` and Homebrew's `python3`.
- Rules are numbered `R-<AREA>-NN`. A rule marked `(untestable: …)` carries a manual check.

## Stages

| File | Covers | Tests |
|---|---|---|
| `01-storage.md` | State directories and file formats, `config.json`, keys, atomic writes, `/api/health`, test mode | `test_01_storage.py` |
| `02-session-inputs.md` | The Claude Code hook, `bin/agent-state`, background-work detection, the OpenCode collector and plugin | `test_02_session_inputs.py` |
| `03-engine.md` | The poll loop: rows, alerts, reminders, orphans, done, tab labels, `GET /api/state` | `test_03_engine.py` |
| `04-worklog.md` | The monthly work log, records, the morning block, digests, `bin/worklog-digest` | `test_04_worklog.py` |
| `05-pr-watcher.md` | Open PRs from `gh`, PR alerts, reminders, banner, dismissal | `test_05_pr_watcher.py` |
| `06-model-features.md` | Morning briefing, standup recap, epics, release-notes cards, `bin/briefing`, `bin/standup` | `test_06_model_features.py` |
| `07-dashboard.md` | `dashboard.html`, the HTTP routes, visual design, reference screenshots | `test_07_dashboard.py` |
| `08-install.md` | `install.sh`, `uninstall.sh`, hooks, skills, plugin link, launchd, `make-dist.sh` | `test_08_install.py` |
| `09-decisions.md` | Architecture and the reasons for the non-obvious rules | none (it has no rules) |

`conformance/test_00_harness.py` proves the test harness itself against the implementation; run it
first when something looks wrong with the suite rather than the app.

## Entry points

The suite never imports the implementation. It reaches it only through these, relative to
`AGENT_TRACKER_IMPL` (default: the repository root holding `conformance/`):

`tracker.py`, `bin/cc-hook`, `bin/agent-state`, `bin/briefing`, `bin/standup`, `bin/worklog-digest`,
`bin/pr-reminder-test`, `install.sh`, `uninstall.sh`, `make-dist.sh`, `opencode-plugin/index.js`,
`skill/*/SKILL.md.in`, `VERSION`, and HTTP on `127.0.0.1:<port>`.

One more entry is a Python module, not a file: `python3 -m agent_tracker.install_config`, run in the
app folder (R-INS-98). It needs `agent_tracker/__init__.py` and `agent_tracker/install_config.py` at
those paths, and it is the only module path the suite uses; `tracker.py` and the installer may import
whatever else they like.

## Repository layout

A rebuild ships the files and the module above at those paths, plus `dashboard.html` next to
`tracker.py` (the page it serves; background pictures are looked up beside it),
`opencode-plugin/package.json` and a non-empty `README.md` (its content is not tested). No sound file
is required. Everything else (other modules, the installer's own files, class structure) is free as
long as the scripts behave as `08-install.md` says; in particular the unpacked release archive must
install and pass its self-test (R-INS-97), whatever it contains.

A repository of a rebuild that is built with `make-dist.sh` must mark everything the archive must
leave out (tests, specs, notes, `make-dist.sh` itself) `export-ignore` in a `.gitattributes`: the
archive test fails on any tracked file that is neither in the archive nor export-ignored (R-INS-95).
`spec/` and `conformance/` are among them.

## Names and fixtures

Fixtures are generic on purpose: `testorg/widgets`, `ECHO-123`, `octocat`, `Ada`. Nothing in `spec/`
or `conformance/` may name a real work system, project or person.
`tests/test_no_work_strings.py` enforces it from a git-ignored `local-banned.txt` in the checkout
root (one case-insensitive regular expression per line, `#` starts a comment); without that file
the test skips. Copy the file into any worktree or clone where the test should run.

## Running the suite

- `python3 conformance/run.py [-j N] [-p PATTERN]` runs the suite across worker processes (about
  five minutes in all on a recent Mac; one stage takes under a minute). `-p` selects files, for
  example `-p 'test_0[0-3]_*.py'`. Exit status 0 only when every discovered test ran and passed.
- `python3 -m unittest discover -s conformance` runs the same tests serially (slow, but it must
  pass too). `-p 'test_03_*.py'` limits it to one stage.
- Run under both `/usr/bin/python3` and Homebrew's `python3`.
- Node is needed for the OpenCode plugin tests; without it they skip.
- The suite refuses to run against a checkout that has a `local.json` (it points a dev checkout at
  real data). Test a clean clone or worktree.
- No test touches the real `HOME`, port 47823 or any real outside tool: every test builds a
  sandbox with a temporary `HOME`, a free port and fake `gh`, `claude`, `acli`, `ps`, `osascript`
  and friends on its `PATH`.
- Tests assume nothing about the order they run in and may run eight at a time.

## Rules, traceability and quirks

A rule is one line, `- **R-<AREA>-NN** <one testable statement>`, with `AREA` one of `STO SES ENG
LOG PRW MOD DSH INS`. A rule no black-box test can check is
`- **R-<AREA>-NN** (untestable: <reason>) <statement> Manual check: <steps>.` Every test's docstring
has a `Rules:` line naming each rule it checks.

`python3 conformance/check_traceability.py` fails when a testable rule has no test, a test names a
rule that does not exist, or a test class defines a name that `unittest.TestCase` already has.
`--matrix` prints every rule with the tests that check it.

A rule tagged `Quirk` describes odd or buggy behaviour of the original that the spec pins as it is.
A test that pins one has a `Quirk: R-<AREA>-NN` docstring line, and the checker lists them. A
rebuild that fixes a quirk may fail its pinned test: that is a decision for its owner, not a defect
of the rebuild. Behaviour the spec calls unspecified is not tested.

## Browser tests and screenshots

The dashboard tests drive headless Chrome over the DevTools protocol. Chrome is found at its usual
macOS location or at `AGENT_TRACKER_CHROME`. Without Chrome those tests fail, so that a missing
browser is never a silent pass; `AGENT_TRACKER_SKIP_BROWSER=1` skips them instead.

Every Chrome launch must carry `--use-mock-keychain --password-store=basic` and a throwaway
`--user-data-dir`; without the first two a fresh profile makes macOS show "A keychain cannot be
found to store Chrome" prompts. `conformance/harness/browser.py` does this; copy its flags into any
other launcher.

`spec/screenshots/*.png` are reference pictures of the dashboard in generated states.
`python3 conformance/make_screenshots.py [output dir]` rebuilds them from the fixtures against
`AGENT_TRACKER_IMPL`; compare the new pictures with the reference ones by eye. They are a guide to
look and feel, not a pixel-exact target (fonts and anti-aliasing differ between machines).

## Skips

Some tests skip on a machine that cannot run them: Node missing, a real `claude` or `opencode` in
`/opt/homebrew/bin` or `/usr/local/bin` (a test must not find the real one before its fake), no BSD
`date`, a superuser account, no `zoneinfo`, and the browser tests under
`AGENT_TRACKER_SKIP_BROWSER=1`. `run.py` prints the number skipped and each skip reason with its
count, so a skip is never silent.

## Keeping the spec current

A change in behaviour updates `spec/` and `conformance/` in the same commit, and
`check_traceability.py` must still pass. Existing rule numbers stay as they are; a new rule takes
the next number at the end of its file's rules.

## Test mode

Setting `AGENT_TRACKER_TEST_DIR` to a directory fakes the clock (from `<dir>/now`), runs `<dir>/bin/osascript`, writes tab titles to `<dir>/dev/ttysNNN` and counts polls in `<dir>/poll-count`; unset, nothing changes.
Every rebuild must support it, and the conformance suite depends on it: see the `## Test mode` section of `01-storage.md` (R-STO-71 to R-STO-80 and R-STO-89).
