# Rebuild notes

## Progress

- Tasks done: 1 foundation, 2 bin/cc-hook, 3 bin/agent-state + skill, 4 OpenCode plugin, 5 engine core A.
- Current stage: 3 (engine). Next task: 6 (alerts, notifications, reminders, orphans, titles).
- Stage 1–3 tests needing Tasks 6–9 and stages 4–6 still fail, as expected.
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
