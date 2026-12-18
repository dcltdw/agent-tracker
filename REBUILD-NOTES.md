# Rebuild notes

## Progress

- Stages done: none yet.
- Current stage: 1+2 (storage, session inputs).
- Current failing tests: everything (no implementation yet).
- Next task: Task 1 (foundation: config, state dir, atomic writes, test mode, `/api/health`).
- SDD ledger (git-ignored): `.superpowers/sdd/README/progress.md`.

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
