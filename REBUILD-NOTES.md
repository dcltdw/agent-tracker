# Rebuild notes

## Progress

- **Build complete.** All stages 1–8 are done: 22 planned tasks, each implemented by a Sonnet subagent
  and reviewed by an Opus subagent (with fix rounds). After them came a final whole-branch review
  (Opus), one fix wave, and a scoped re-review of that wave.
- **Conformance suite:** 1060 tests, 0 skipped. `check_traceability.py` passes (740 rules, 10
  untestable, 1036 tests; 58 of 60 quirk-tagged rules pinned by a test). Full runs from clean clones:
  - `9931ab2` (before the final fix wave): **all 1060 passed**, exit 0.
  - `fe77706` (final): the fix-wave implementer's run **passed all 1060**. Two later controller runs
    (8 workers, then `-j 4`) each failed **one** test, `test_06_model_features.EpicLookup.
    test_a_lookup_makes_at_most_80_calls`, on the harness's 30-second limit for one `bin/standup`
    call.
  - **That test is timing-bound on this machine, not a regression.** Its `bin/standup --show-input`
    makes 80 fake `acli` calls and takes about 27 s alone at `fe77706` (about 29 s at `9931ab2`). It
    passes alone and times out under parallel load. Measured: about 0.16 s per fake-tool start and
    about 0.02 s of our process-launch overhead per call. The rest of the time was not traced (see
    "Known minor issues").
- **Dashboard:** screenshots were regenerated with `conformance/make_screenshots.py` and compared with
  `spec/screenshots/` side by side. The owner approved the look (see "Untestable rules").
- **Next:** a comparison against the original, in a separate session.
- The detailed task-by-task record (rulings, review findings, deferred minors) is in the git-ignored
  SDD ledger `.superpowers/sdd/README/progress.md`. The commit history carries the rest.

## Deviations from the spec

- **Minimum Python is 3.15, not 3.9** (owner decision). Product code uses 3.15 features. This deviates
  from R-INS-01, R-INS-03 and the README's constraints ("Python 3.9 standard library only", "Run under
  both `/usr/bin/python3` and Homebrew's `python3`"). The suite is run under Homebrew's 3.15 only.
  - `pick-python.sh` (R-INS-01, R-INS-03): the version check accepts 3.15 or newer. The "no Python"
    text now says "Python 3.15 or newer is needed. The Xcode Command Line Tools do not include one."
    and points to Homebrew (`brew install python@3.15`) or python.org. The spec's `xcode-select
    --install` offer and its "dialog should have opened" line are dropped, because the Command Line
    Tools only provide 3.9 and the loop could never end. The "Press Enter when done" look-again loop is
    kept. `/opt/homebrew/bin/python3.15` and `/usr/local/bin/python3.15` are added as candidates
    after the spec's list. `AGENT_TRACKER_PYTHON` is documented in README.md.
  - `bin/briefing` and `bin/standup` start with a version guard. It prints "agent-tracker needs
    Python 3.15 or newer …" and exits 1 instead of crashing under an older interpreter.
  - **Exception:** `bin/agent-state` has no guard and must stay runnable under Python 3.9. The test
    `FreshYes.test_what_claude_code_would_run_for_the_hook_and_the_skill_works_as_written` runs it
    through its `#!/usr/bin/env python3` shebang with the sandbox `PATH`, which resolves to macOS's
    `/usr/bin/python3` (3.9.6). The installed skill runs it the same way. Keep its import path free of
    3.10+ syntax. (`bin/cc-hook` is run by the install-time interpreter, so 3.15 is fine there.)
- **Python 3.15 vs R-LOG-57:** 3.15 raises `ValueError`, not `OverflowError`, for times outside years
  1..9999. `monthfile.local_parts` re-raises it as `OverflowError`, so the spec's
  `poll failed: OverflowError(` text holds. Also on 3.15, `0001-01-01T00:00:00+00:00` fails in UTC as
  well; R-LOG-57 only claims "behind UTC". This is unspecified.
- **Settings backups (R-INS):** a second backup made in the same second gets a `-2` suffix rather than
  the stated name format. Without it, an "already installed" run could overwrite and then delete the
  backup that holds the true original.
- **Tracker poll order (09-decisions "The poll loop"):** the order is collect (unlocked), then one
  continuous lock hold for step → work-log delivery → persist (`tracker.json` and shared files) →
  publish, then the unlocked act phase (notifications, tab labels, digest, model runs). 09 lists
  collect/step/act/persist but "adds no rules". The suite reads `tracker.json` straight after a
  notification appears in several places, and delivering the work log after an unlocked notification
  step let a Done button duplicate log lines (R-ENG-43). Trade-off: a crash between persist and
  notify loses that poll's notifications instead of re-sending them.

## Repairs to the conformance suite

- `conformance/fakes/fake.py` was missing. Its content sat at `conformance/fake` (no extension, not
  executable), and `conformance/fakes/` was empty, while `harness/sandbox.py` symlinks every fake tool
  to `conformance/fakes/fake.py`. With the owner's approval it was moved there and made executable. No
  test content changed.

## Untestable rules checked by hand

| Rule | Result |
|---|---|
| R-DSH-132 (dashboard looks like the reference pictures) | **Checked.** Renders from `make_screenshots.py` were compared side by side with `spec/screenshots/` by a subagent (pixel and by-eye), by a reviewer (ImageMagick: identical sizes, 0.1–0.2 % differing pixels, 0.86 % for `narrow-700`), and by the owner, who **approved**. The remaining differences are native Chrome rendering: the priority `select` draws 4 px narrower here (Chrome 159; the reference's Chrome version is unknown). That shifts row contents 4 px left, and in `narrow-700` "Run the nightly import"'s state no longer wraps to a second line. The "not yet in prod" card is 1 px taller. |
| R-STO-25 (a missing state dir is created; default port) | **Checked** on 2026-12-18 with port 47823 free: `tracker.py` without test mode, a throwaway `HOME`, `AGENT_TRACKER_STATE_DIR` pointing at a missing nested path and no `config.json`. The directory was created and `/api/health` answered on 47823. |
| R-STO-70 (defaults: port 47823, briefing timeout 300 s) | **Port half checked** the same way: with no `config.json` and with an empty `config.json`, the dashboard answered on 47823. The 300-second timeout half was **not** checked: it needs a 5-minute hanging model call, and its failure would show a real macOS notification. |
| R-LOG-64 (a hand edit can race the tracker's month-file write) | No practical check exists (the spec says so). |
| R-STO-80, R-INS-03, R-INS-69, R-INS-78, R-INS-82, R-LOG-55 | **Not done.** Each needs the real machine: real notifications and Terminal tabs, a Mac with no Python, the real launchd after a real install, notification permission, a live Claude Code session, or a real `claude` model run. Running them would change the owner's machine. They are left for the owner (manual steps are printed beside each rule in the spec). |

## Rules that seem wrong, ambiguous or untestable

Readings chosen where the spec left room (none is pinned by a test):

- **R-SES-121:** the plugin's release-note URL word boundary uses JS `\b`, which counts `_` as a word
  character. "ASCII letters and digits only" was read as a contrast with Unicode letters, so that the
  only plugin/agent-state divergence stays the one the spec names.
- **R-SES-33, R-DSH-49:** record/note lengths and the `needs` cut count Unicode code points, not
  UTF-16 units.
- **R-SES-71:** the directories asked for forms and permissions come only from sessions the collector
  picks up. Listed rows skipped as old, archived or inside the R-ENG-66 window are not counted.
- **R-ENG-75:** "once per distinct failure" is read literally. A tab-write failure message already
  logged is not logged again in that run, even after a success in between.
- **R-PRW-57:** when a PR's step raises, first alerts already queued for earlier PRs are not sent,
  although their records say they alerted. This follows "nothing else of the poll is applied" and
  R-ENG-97.
- **R-MOD-35:** a subtask's parent looked up without following is not cached, so cached answers can't
  depend on lookup order. The cache format can't record a ticket's level, so a subtask of a subtask
  stays a spec gap.
- **R-LOG-46/48:** a month file named `0000-MM.md` makes the digest label raise, so the snapshot
  answers 500 and logs "digest reminder check failed". The spec assumes `datetime` limits.
- **Unspecified error texts** (release-notes cards): a commit message that is not text gives
  `unexpected gh result: commit message is <repr>`. A failed `release-notes.json` write on set-ref
  answers 500 `command failed: …`, following the R-ENG-99 convention, and changes nothing.
- **R-SES-81:** the spec makes the tracker log `OpenCode service unreachable: …` at every poll. For a
  user without OpenCode (README: optional), that is one line every 5 s (about 17k a day) in a
  `tracker.log` that launchd never rotates. It is implemented as written; the owner may want to change
  the spec.
- **R-INS-42 hook entry shape** (`{"command": <python>, "args": [hook]}`) is defined by the spec. The
  suite cannot check that real Claude Code honours `args`; it is worth one manual check.

## Known minor issues left in the code

These were found in review and deliberately left (each with a ruling in the SDD ledger):

- **Epic lookup speed.** 80 lookups take about 27 s in `bin/standup --show-input` on this Intel Mac,
  so the R-MOD-40 test (30-second limit per call) is flaky under parallel load. Not traced: where the
  ~0.15 s per call beyond the fake's own start-up goes inside the sandbox.

- Archive-failure logging (`engine.py` age-out, `prs.py` persist) dedupes by `str(OSError)`. When
  `.archive/<key>` already exists, the timestamped destination makes each message distinct, so a
  persistent rename failure logs every poll and the error set grows. Polling continues.
- The version guard in `bin/briefing` and `bin/standup` always suggests `python3.15` rather than the
  configured interpreter.
- README's settings note names `port` as the only startup-only key; `backfill_days` is startup-only
  too (R-STO-41).
- Small helpers are duplicated: "number but not bool" about 8 times, whitespace collapse about 6
  times, three `ps -o … -p` runners. Some modules call `datetime.fromtimestamp` directly instead of
  `clock.local_datetime`. These are maintainability-only.
- About 40 more deferred minors (cosmetic, rare edge cases, spec-sanctioned) are listed and triaged in
  the ledger.

## Could not do

- The six untestable rules that need the real machine (see the table above).
- The 300-second half of R-STO-70.
- Creating the public GitHub repo. Per the rebuild instructions, that waits for the owner.
