<!-- 09. Architecture and decisions: how the pieces fit together and why the non-obvious rules are the way they are. It adds no rules of its own and has no tests; each entry points at the rules that hold the behaviour. -->

# 09. Architecture and decisions

Read this after the stages, or before them for the shape of the whole. The rules in `01` to `08` are the contract; this file says why the surprising ones exist, so a rebuild keeps their intent where a rule leaves room.

## Architecture

**Processes.** One long-lived process does the thinking: `tracker.py`, started by a launchd agent (`RunAtLoad`, kept alive, `<tracker home>/app/tracker.py`; R-INS-61). It runs a small HTTP server on `127.0.0.1:<port>` in a thread and, in the main thread, a poll loop. Everything else is a short-lived writer that never talks to the tracker: `bin/cc-hook` (run by Claude Code on seven events), `bin/agent-state` and the OpenCode plugin (run by agents), and the installer. Three more commands read: `bin/briefing` and `bin/standup` (previews), `bin/worklog-digest` (starts a `claude` session).

**The poll loop.** Every `poll_seconds` (default 5; R-STO-43, R-STO-44) one poll does: collect, step, act, persist.

- *Collect*: read each session's `facts.json` (Claude Code, written by the hook), ask OpenCode for its sessions (R-SES-64 to R-SES-66), run `ps` for tab terminals, and, every `gh_poll_seconds`, ask `gh` for the user's open PRs.
- *Step*: for every session, work out its state against the one it had last poll: waiting since, reminders due, orphan, done (R-ENG-14 to R-ENG-43), and the same for each PR record (R-PRW-46).
- *Act*: send notifications, write terminal tab titles, fold new `log.jsonl` lines into the work log, publish records, start a briefing or recap when due.
- *Persist*: write `tracker.json` per session and the shared files, then publish the snapshot the HTTP thread serves under a lock.

A poll that raises is logged and does not stop the loop (R-STO-49). Model calls (briefing, recap) run in a background thread so a slow `claude` never holds up polling (R-MOD-19).

**File-based hand-off.** All state is plain files in the state directory (R-STO-01). Each file has one writer: the hook owns `facts.json` and `.procs`; agents own `title.txt`, `summary.txt`, `log.jsonl`, `record.md`, `done.json`; the tracker owns `tracker.json`, the work log, `briefing.json`, `standup.json`, `epics.json` and the PR folders. A tool that wants something done (Done, Park, a priority) calls the tracker's HTTP API or writes a request file the tracker reads at its next poll (R-STO-15 to R-STO-17). Files are written whole by replacement so a reader never sees half of one (R-STO-18).

**Locking.** The hook has real concurrency: Claude Code runs its hooks asynchronously, so two events of one session can be in flight together. It takes an exclusive lock on `cc-<id>/.lock` and orders events by `seq_ns` (below). Inside the tracker there are two threads, the poll loop and the HTTP server, and one engine lock. The poll does its slow outside work (`gh`, `ps`, OpenCode, title lookups) without the lock, so HTTP requests are answered while it waits (R-MOD-82); it takes the lock for the step-and-apply phase that updates the in-memory state, and every button handler (R-ENG-46) takes it for the whole command and writes `tracker.json` before answering. So a command never sees a half-applied poll, a dismissal made during a `gh` call is kept when that poll's answer is applied (R-PRW-65), and the snapshot is taken under the same lock. A rebuild that locks the whole poll breaks R-MOD-82; one that locks nothing loses dismissals. The tracker takes no lock on month files or session folders: it is the sole writer of what it owns.

```
 Claude Code --hook event--> bin/cc-hook --> cc-<id>/facts.json ----+
 agents ---> bin/agent-state / plugin --> title, summary, log.jsonl,  |
                                           record.md, done.json -----+--> tracker.py poll loop
 OpenCode <--HTTP-- tracker (sessions, permissions, forms)  ---------+     collect -> step -> act -> persist
 gh (PRs, compare)  <------------ tracker ------------------------------+        |        |         |
 claude -p (briefing, recap, no tools) <---- tracker                            v        v         v
                                                               notifications  tab titles  work log, records,
                                                               (osascript)    (tty)       briefing.json ...
 browser --GET /api/state, POST --> HTTP thread --snapshot--> dashboard.html
```

## Decisions

Each entry: the rule, the decision, why.

**The hook always exits 0 and prints nothing but the start-up context (R-STO-88, R-SES-17).** A hook that fails loudly interrupts the user's Claude Code session or blocks a tool call, and the tracker is a convenience: losing one event is cheaper than disturbing the session. So unreadable input, a locked or full disk, a missing key, all give silence and no change; the next event repairs the state.

**Events carry `seq_ns`, and the hook takes a per-session lock (R-SES-18, R-SES-19).** The hooks run asynchronously, so `PostToolUse` and `Stop` of one session can finish in the opposite order from the one they started in, and an old `running` would overwrite a newer `waiting` and hide a session that needs the user. The hook stamps each event with the real clock at process start and drops an event older than the one recorded; the lock makes read-decide-write atomic. If the lock cannot be had within a second the hook goes on without it rather than hang Claude Code (R-SES-19).

**Title-off is decided once per process, and only a young process can prove it (R-SES-21, R-SES-22).** Tab numbers only work if Claude Code does not rewrite the tab title every second. The tracker cannot read another process's environment, so the hook, which runs as that process's child, records whether `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` was set. But the variable it sees may have been set after the process started, so the verdict counts only when the process is at most 300 seconds old at its first event (`ps -o etime=`); an older process may have been started with the old setting. The verdict is kept per process in `.procs/<pid>.json` so `/clear` and `/resume` (new session ids, same process) keep it and no later `ps` call is needed.

**Background Bash and Monitor do not count as outstanding work (R-SES-56, R-SES-58).** A `Stop` while a background agent or workflow is still out is not "waiting for the user": the session will be woken when the work reports. Only these have a launch and a report the transcript shows reliably. A background shell command or a Monitor never reports completion the same way, so counting them would leave a session stuck in `running · background` forever and never alert. Notifications are matched in the raw text, so a quoted one can only resolve work early (an extra alert), never hold an alert back (R-SES-46, R-SES-52). `background_wait_minutes` is the backstop for work that never reports (R-ENG-31 to R-ENG-35).

**An approval waits for CI; comments never do (R-PRW-49, R-PRW-50, R-PRW-25).** An approved PR whose checks are still running is not yet something to act on, and an alert at approval followed by one at CI failure or success is noise: the approval is held (badge "Waiting on CI") and released when CI passes, or after `approval_ci_wait_minutes` (default 90) so a check that never finishes cannot hide an approval for ever. A CI that has failed holds it without a time limit: the failing-CI alert is already on screen, and an approval is released the moment CI turns green or the run ends (R-PRW-49). A comment is a request for the author to read it now, whatever CI says, and a draft or failing PR can still be commented on: comments are collected and alerted for every group.

**Reminders count business time, not wall time (R-ENG-19, R-ENG-22, R-STO-45, R-STO-47).** A session that stops at 17:00 on Friday has not been "waiting 62 hours" on Monday morning: the reminders (hourly by default), the orphan flag and the PR reminders all measure time inside the working window of working days, so the weekend adds nothing and the first reminder does not arrive at 03:00. The same calendar decides when a briefing or recap is due and when a digest reminder is sent (R-MOD-19, R-LOG-42). At first sight of a wait the reminders already due are not sent for the past hours (R-ENG-11), so a restart does not flood.

**The tracker is the only writer of the work log (R-LOG-13, R-LOG-14, R-STO-23).** Several agents work at once and an agent can be killed half way: if each appended to the month file directly, entries would interleave or be lost, and every agent would need to know the file's layout. Agents only append one line to their own `log.jsonl` (or write `record.md`); the tracker alone turns the lines into bullets in time order under the right day, keeps hand edits as found, and writes the file whole by replacement. It consumes each line once, skipping a bad one, so one bad line cannot block the others. The tracker takes no lock: people may edit the month file, and an edit saved between its read and write is lost (R-LOG-64).

**Model calls have no tools and carry `AGENT_TRACKER_IGNORE=1` (R-MOD-01, R-MOD-03, R-STO-87).** The briefing and the recap are summaries, not actions: the model is given the text as input and its answer is checked and then written by the tracker, so a model run with `--tools ""` and no MCP servers cannot touch files, run commands or reach a ticket system (the recap's epic lookups are done by the tracker, not the model; R-MOD-33 to R-MOD-35). The call also sets `AGENT_TRACKER_IGNORE=1`, so the hook of that `claude` process ignores every event and the tracker does not list its own helper as a session needing attention.

**The recap validator bans ticket keys, `#numbers` and links (R-MOD-49).** The recap is read at a standup by people who do not work on these tickets, so keys, PR numbers and links mean nothing to them and it must speak in plain words, grouped under epic names. The prompt says so, but a prompt is a request, not a guarantee, so the tracker checks the output, rejects it with the errors, sends the same input once more, and fails the attempt if the second answer is also rejected (R-MOD-09). The tracker, not the model, puts the epic number in front of an epic line (R-MOD-50). The briefing check (R-MOD-18) bans timed entries for the same reason: the block is a pick-up note, not a second log.

**The installer restores the old app when the self-test of the new one fails (R-INS-19).** The new app is put in place with the old one kept beside it as `app.prev`, and the self-test (a tracker and a hook run against throwaway directories) runs before anything else real changes. A broken release must not leave hooks or launchd pointing at it, so on failure the old app is put back exactly as it was and nothing else (hooks, skills, plist, config) has been touched. The same care shows in the order: backups of `settings.json` and `config.json` before any change, and a background image carried over from the old app (R-INS-21).

**Tool paths are pinned in `config.json` (R-INS-74, R-INS-61).** launchd starts the tracker with a minimal `PATH` (`/usr/bin:/bin` and the like), so `claude` and `acli` installed in a user's shell directory are not found where the shell finds them. The installer finds them with the user's `PATH` and writes the full path as `claude_path` and `acli_path` (the plist's own `PATH` lists the usual directories for `gh`, R-INS-61); the tracker puts the directory of the `claude` it runs first in that call's `PATH` (R-MOD-03) and searches the usual install directories before giving up (R-STO-52). The interpreter is likewise written as the path that `python3` resolved to at install time (R-INS-42, R-INS-61), because the hook and the plist must not depend on a `PATH`.

**The first PR poll is silent (R-PRW-28).** After a restart every open PR would look new, so the first complete poll records what exists without alerting; only changes after it alert.

**Comments use a read mark (R-PRW-66).** A comment alert says how many comments are newer than the mark, and Dismiss moves the mark, so "new" means "since I last looked", not "since the tracker started".

**POSTs check `Host`, `X-Agent-Tracker` and `Origin` (R-STO-91, R-DSH-08).** The server listens on localhost only, but any web page the user opens could post to it (or reach it through a rebinding hostname). A browser cannot add a custom header across origins without permission and sends its own `Origin`, so those checks keep the buttons for the dashboard page alone; the page also never writes text into the document as HTML (R-DSH-103).

**Only `claude` and `acli` have a path key in `config.json` (R-INS-74).** `gh` has no path key: it is found through the `PATH` the launchd plist sets (R-INS-61), and the installer only checks that it is logged in.

**Test mode exists in the product (R-STO-71 to R-STO-80).** The suite drives the real processes as black boxes, so time and the outside world must be fakeable without changing what the code does: `AGENT_TRACKER_TEST_DIR` gives a clock file, a fake `osascript`, plain-file ttys and a poll counter. Unset, nothing changes. Every rebuild supports it, because the conformance suite cannot test business-hour or reminder behaviour in real time.

**The `opencode` setting stops the collector entirely (R-STO-94, R-SES-127, R-SES-81).** Most users of a machine without OpenCode, or with it closed, got an `OpenCode service unreachable` line every 5 seconds; the failure is now logged once per reason (with a recovery line), and the setting (asked at install) switches the collector off so no `opencode` process is started and nothing is logged or shown.
