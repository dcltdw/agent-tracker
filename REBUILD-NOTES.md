# Rebuild notes

## Progress

- **Build complete.** All stages 1–8 are done: 22 planned tasks, each implemented by a Sonnet subagent
  and reviewed by an Opus subagent (with fix rounds). After them came a final whole-branch review
  (Opus), one fix wave, and a scoped re-review of that wave.
- **Conformance suite:** 1071 tests, 0 skipped. `check_traceability.py` passes (745 rules, 10
  untestable, 1047 tests; 58 of 60 quirk-tagged rules pinned by a test). Full runs from clean clones:
  - At the end of the original build, before the final fix wave: **all 1060 passed**, exit 0.
  - After the fix wave, the EpicLookup 80-call test timed out under parallel load (see "Owner-approved
    changes to the spec and suite": it now has a longer limit).
  - After the post-build changes below: **all 1071 passed, 0 skipped**, exit 0
    (`OK: 1071 of 1071 tests ran in 205 batches on 8 workers in 391.9s; 0 batches failed`). The 23
    OpenCode plugin tests need `node`; they ran (node 26.15.1 from nodejs.org).
- **Post-build changes (owner decisions):**
  - Python 3.9 compatibility dropped: a re-exec launcher (see Deviations).
  - OpenCode logging once per reason and an `opencode` on/off setting, with spec and suite changes (see
    "Owner-approved changes to the spec and suite").
  - A GPL-3.0 `LICENSE`.
  - `REBUILD-PROMPT.md` removed from every commit of the history (it is git-ignored and kept locally).
  - After publishing: the installer asks for an optional dashboard background image and copies it into
    the app folder (R-INS-107 to R-INS-110; issue #1). The suite is then 1089 tests (749 rules, 1065
    tests in the traceability count).
  - Each change was implemented by a Sonnet subagent and reviewed by an Opus subagent, with fix rounds and
    re-reviews.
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
  - **Re-exec launcher.** `bin/agent-state`, `bin/briefing` and `bin/standup` can be started by an
    older `python3`. The installed skill runs `agent-state` through its `#!/usr/bin/env python3` shebang,
    which is macOS's `/usr/bin/python3` (3.9.6) on this machine, and so does the R-INS-103 test. Each of
    these scripts first calls `agent_tracker.launch.ensure_python()`. Under Python older than 3.15, that
    looks for 3.15 or newer: `$AGENT_TRACKER_PYTHON` first, then the same candidates as `pick-python.sh`.
    It checks each candidate's version, skipping bad ones, and `os.execv`s the script under the first that
    passes. If none is found it prints `agent-tracker needs Python 3.15 or newer (found <x.y>); install
    one (brew install python@3.15) or set AGENT_TRACKER_PYTHON` and exits 1.
  - `agent_tracker/launch.py` and `agent_tracker/__init__.py` are the only code that must still parse
    under any Python 3. Both are marked so. `bin/cc-hook` has no launcher, because it is always run by the
    install-time interpreter and must exit 0 silently (R-STO-88).
  - The candidate list exists in `launch.py` and `pick-python.sh`, each pointing at the other, and is
    shown a third time in README.md (documentation only).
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

## Owner-approved changes to the spec and suite

Made after the build, at the owner's request, with `spec/`, `conformance/` and the code changed together
(the spec README's own rule):

- **OpenCode logging (R-SES-81, new R-SES-126).** The old R-SES-81 logged `OpenCode service
  unreachable: <reason>` at every poll. For a user without OpenCode, or with it closed, that was one
  line every 5 s in a `tracker.log` that launchd never rotates. Now:
  - The line is written once for each distinct reason in a row.
  - The next reachable poll after a logged failure writes `OpenCode service reachable again`. That line
    is written only after the poll's build step succeeds.
- **The `opencode` setting (new R-STO-94, R-SES-127, R-DSH-133, R-INS-106).** It is a new boolean
  `config.json` key; missing or not a boolean means `true`.
  - When it is `false`:
    - no `opencode` process is started and nothing is logged;
    - `health.oc_reachable` is `null` and `oc_error` is `""`;
    - tracked OpenCode sessions stay frozen as during an unreachable poll;
    - the dashboard shows no notice (`dashboard.html` tests `oc_reachable === false`).
  - Switching it off does not end a run of failures. After off and on again, the same reason logs no
    new line, and reachable logs the recovery line.
- **Installer.** One question, `Track OpenCode sessions?`, replaces `Install the OpenCode plugin?`.
  - Its default is `[Y/n]` when `opencode` is found and `[y/N]` when it is not. The answer is stored
    as `opencode`, and the plugin is linked only for yes with `opencode` found.
  - `--yes` stores whether `opencode` was found.
  - A kept config is not asked again. On such a re-run the plugin is linked when `opencode` is found and
    the kept value is not `false`.
  - `spec/09-decisions.md` records why.
- **The installer's closing line.** The Quirk-tagged R-INS-80 restart line still says `OpenCode picks up
  the plugin on its own.` even when OpenCode is not tracked. Per "match every Quirk" it was kept, and
  R-INS-59 now says so.
- **EpicLookup 80-call test (#5A).** `test_06_model_features.EpicLookup.test_a_lookup_makes_at_most_80_calls`
  gives its `bin/standup` calls a 90-second limit instead of the harness's 30 s.
  - Profiled: about 27.4 s of its ~28 s is waiting on the 80 fake `acli` processes; our code takes under
    1 s.
  - Under parallel load on this Intel Mac it timed out. No other test changed.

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
- **R-INS-42 hook entry shape** (`{"command": <python>, "args": [hook]}`) is defined by the spec. The
  suite cannot check that real Claude Code honours `args`; it is worth one manual check.

## Known minor issues left in the code

These were found in review and deliberately left (each with a ruling in the SDD ledger):

- **Epic lookup speed.** 80 lookups take about 27 s in `bin/standup --show-input` on this Intel Mac,
  almost all of it the fake `acli`'s start-up. Its test now allows 90 s (see above).
- No test pins that a poll abandoned in its build step (R-SES-80) after an unreachable one writes no
  `reachable again` line. The code does that by inspection.
- Archive-failure logging (`engine.py` age-out, `prs.py` persist) dedupes by `str(OSError)`. When
  `.archive/<key>` already exists, the timestamped destination makes each message distinct, so a
  persistent rename failure logs every poll and the error set grows. Polling continues.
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
