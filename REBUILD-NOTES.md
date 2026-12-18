# Rebuild notes

## Progress

- Stages done: 1, 2, 3 (Tasks 1–9: foundation, hook, agent-state + skill, OpenCode plugin, engine,
  alerts/notifications, parking/done/POST, OpenCode collector, tab labels).
- Current stage: 4 (work log). Next task: 10 (month file, entries, records).
- Checkpoint after stage 3 (test_00–03, 470 tests): remaining failures need the work log (stage 4),
  the PR watcher (stage 5) or `bin/standup`/`bin/briefing` (stage 6).
- SDD ledger (git-ignored, the detailed record): `.superpowers/sdd/README/progress.md`.

## Deviations from the spec

- **Minimum Python is 3.15, not 3.9** (owner decision). Product code may use 3.15 features; the installer
  accepts 3.15 or newer and its R-INS-03 message says 3.15. Deviates from R-INS-01, R-INS-03 and the
  README's constraints ("Python 3.9 standard library only", "Run under both `/usr/bin/python3` and
  Homebrew's `python3`"). The suite is run under Homebrew's 3.15 only.

## Repairs to the conformance suite

- `conformance/fakes/fake.py` was missing; its content sat at `conformance/fake` (no extension, not
  executable) and `conformance/fakes/` was empty, while `harness/sandbox.py` symlinks every fake tool to
  `conformance/fakes/fake.py`. Moved it there and made it executable, with the owner's approval. No test
  content changed.

## Untestable rules checked by hand

(none yet)

## Rules that seem wrong or untestable

(none yet)

## Could not do

(none yet)
