# 03. The engine: session lifecycle, alerts, sections and tab labels

<!-- Specifies what the tracker does with the facts of each session at every poll: when it alerts, reminds and flags a
session for cleanup, how the dashboard rows and sections are made, what the session buttons do, what is handed to the
work log, how notifications are worded and sent, how the session buttons' POST requests are checked, the business
calendar, and the Terminal tab labels. Tests: conformance/test_03_engine.py. Where files live, key syntax, the config.json
keys and the model files are in 01-storage.md; how the facts reach the tracker is in 02-session-inputs.md; this stage refers
to their rules by ID. The work-log file formats, pull-request alerts, the dashboard page and the briefings are later stages. -->

## Purpose

At every poll the tracker reads the facts of each session (what the session is doing now) and compares them with its own
memory of the session (`tracker.json`). From the difference it decides whether to alert the user, remind them, flag the
session as possibly abandoned, mark it done or archive it, saves its memory, and shows the result as one row per session in
`GET /api/state`. This stage specifies those decisions, the buttons a user can press on a row, the text and delivery of the
notifications, the business-hours calendar that all waiting is measured in, and the numbered coloured labels the tracker
writes into Terminal tabs.

## Interfaces

### Clock

"The clock" in every rule is the tracker's clock: the real time, or in test mode the fake clock read from `<dir>/now`
(R-STO-71). Rules that need the real time say so. All calendar arithmetic uses the machine's local time zone (`TZ` when set,
R-STO-83).

### HTTP

- `GET /api/state`: the snapshot. This stage specifies `now`, `waiting_count`, `sessions[]` and `health.last_poll`,
  `health.oc_reachable` (R-ENG-01, R-ENG-07, R-ENG-64); `health.oc_error` and `health.poll_seconds` are R-SES-81 to R-SES-84
  and R-STO-43; the other members belong to later stages.
- `POST /api/session/<key>/<action>` with action one of `park`, `unpark`, `priority`, `done`, `tab`, `keep`, `delete`. The
  Host, `X-Agent-Tracker` and Origin checks and the key check come first (R-STO-26, R-STO-91); then R-ENG-60 to R-ENG-63. A
  success answers 200 `{"ok": true}`; a refusal answers `{"error": "<text>"}` with the status the rules give.
- `POST /api/tabs/compact`: renumbers the tabs (R-ENG-80). Its request checks are steps 1 to 4 of the POST request pipeline below.

### Commands and files

| What | Contract |
|---|---|
| `osascript` | One notification per run, `/usr/bin/osascript` (test mode `<dir>/bin/osascript`, R-STO-73); argv in Formats (R-ENG-57) |
| `ps -o tty= -p <pid>` | Asked of `ps` (found through `PATH`), at most 2 seconds allowed, to find a session's terminal (R-ENG-67, R-ENG-74); exit status 0 or 1 is an answer |
| `/dev/ttysNNN` | Receives tab labels (R-ENG-68, R-ENG-71); test mode appends to `<dir>/dev/ttysNNN` (R-STO-74) |
| `<state dir>/<key>/tracker.json` | The tracker's memory of a session (R-STO-13; meanings in R-ENG-85) |
| `<state dir>/<key>/{facts.json, title.txt, summary.txt, log.jsonl, record.md, done.json}` | Read at every poll |
| `<state dir>/.archive/<key>`, `<state dir>/archived.json` | Archived sessions (R-STO-20, R-STO-21, R-ENG-66) |
| `<work log dir>/YYYY-MM.md`, `records/YYYY-MM/` | Receive work-log entries and published records (R-ENG-42 to R-ENG-45) |
| `<state dir>/tracker.log` | Receives `cc collector failed: <repr>` (R-ENG-86) and `tab title write to <tty> failed: <error>` (R-ENG-75) |

### Vocabulary

A session is in one `state` (R-SES-05 to R-SES-13, R-SES-62, R-SES-92 to R-SES-95): `running`, `waiting`, `ended` (it
finished its own process) or `gone` (its process vanished). A waiting session has a `kind`; a running one may have `kind`
`background` (it stopped with background work out). Its `lifecycle` is `active`, `orphan` (flagged for cleanup), `done` or
`archived`. Its `section` on the dashboard is one of `high`, `medium`, `low`, `cleanup`, `parked`, `done`. "The wait" is the
period since `waiting_since`, the time the session began waiting. "Business time" is working time (R-ENG-81). A poll is one
collection of all facts followed by one pass over all sessions; the passes below describe a single session. On the
dashboard the sections are headed High, Medium, Low, Needs cleanup approval (`cleanup`), Parked and Done (the page is a later
stage). The tracker reads every `tracker.json` once, when it starts; after that its own memory is the truth and it only writes the files.

## Rules

### Snapshot and rows

- **R-ENG-01** `GET /api/state` answers 200 with a JSON object whose `now` is the clock at the moment of the request (not at the last poll), whose `waiting_count` is R-ENG-07, whose `health.last_poll` is the clock at the start of the last completed poll, and whose `sessions` is a list of rows, each with exactly these keys: `key`, `harness`, `title`, `state`, `kind`, `lifecycle`, `priority`, `tab_no`, `parked`, `section`, `waiting_since`, `business_wait_seconds`, `wall_wait_seconds`, `summary`, `needs`, `prompt`, `dir`, `resume`, `orphan_reason`, `done_at`, `updated`.
- **R-ENG-02** A row's `section` is `done` when its `lifecycle` is `done`; otherwise `cleanup` when the `lifecycle` is `orphan`; otherwise `parked` when `parked` is true; otherwise its `priority` (`high`, `medium` or `low`). Rows are listed section by section in the order `high`, `medium`, `low`, `cleanup`, `parked`, `done`.
- **R-ENG-03** A session's `priority` is `medium` until set by R-ENG-48. Priority, `parked`, `lifecycle` and `done_at` are kept in `tracker.json` and are the same after the tracker restarts.
- **R-ENG-04** Within `high`, `medium` and `low`, the sessions that are waiting (state `waiting` with a known wait) come first, longest business wait first; the others follow, most recently `updated` first. Each of the three sections is ordered on its own.
- **R-ENG-05** Within `cleanup` and `parked`, rows are ordered by the `waiting_since` the tracker has recorded for the session (oldest first), or by `updated` ascending when it has recorded none. A session whose process is gone keeps the wait it recorded although its row shows `waiting_since` null, so it is ordered by that. Rows that compare equal (in this rule and in R-ENG-04, where waits wholly outside working hours are all 0 seconds) are in no specified order.
- **R-ENG-06** Within `done`, the session marked done last comes first.
- **R-ENG-07** `waiting_count` is the number of rows whose `state` is `waiting` and whose `section` is `high`, `medium` or `low`. Parked, flagged and done sessions are not counted.
- **R-ENG-08** A row whose `state` is `waiting` and whose wait is known has `waiting_since` (epoch seconds), `wall_wait_seconds` (the clock at the request minus `waiting_since`, so negative for a wait that begins in the future) and `business_wait_seconds` (business time between `waiting_since` and the clock at the request, R-ENG-81; 0 for a wait in the future). Any other row has all three `null`. They follow the clock of each request, not the last poll.
- **R-ENG-09** A Claude Code row's `resume` is `cd <dir> && claude --resume <session id>` and an OpenCode row's is `opencode --session <session id>`; `<dir>` is the session's `dir` quoted as Python's `shlex.quote` does (unquoted when it holds only ASCII letters, digits and `@%+=:,./-_`, else in single quotes with each inner `'` written `'"'"'`) and `'~'` (quoted) when `dir` is empty.
- **R-ENG-88** A session has a row when the tracker holds both a `tracker.json` and readable facts for it: the sessions it loaded when it started (already before its first poll ends, with `health.last_poll` null), and those a later poll has made from readable facts. A folder whose `facts.json` is missing, not JSON or not a JSON object has no row until it becomes readable, and the tracker makes no `tracker.json` for it (one it already had from an earlier run is loaded at start but gives no row without readable facts); a session whose `lifecycle` is `archived` has none.
- **R-ENG-89** In a row, `harness`, `state`, `kind`, `needs`, `prompt`, `dir` and `updated` are the session's facts as they are now (R-STO-18); `title` is R-ENG-50; `summary` is the text of `summary.txt` with surrounding whitespace removed (`""` when missing); `lifecycle`, `priority`, `tab_no`, `parked`, `orphan_reason` and `done_at` are the values in `tracker.json`.
- **R-ENG-103** A session that has a row and whose `facts.json` later goes missing or unreadable keeps its row with the last facts it had and is no longer stepped: no alert, reminder or flag follows (only a done session still ages out, R-ENG-41). Quirk.

### First sight

A session is met for the first time at the poll that finds a session folder the running tracker holds nothing for: every folder it holds no memory of, whether it is at tracker start, created while the tracker runs, or reappears after its session was archived. A `tracker.json` that is met in such a folder after the tracker started is not read (the session starts with defaults and the file is replaced).

- **R-ENG-10** A session at its first sight gets no alert, whatever its state. The tracker makes its `tracker.json` with `first_seen` the clock and, for a waiting session, `waiting_since` the facts' `since` (the clock when `since` is unknown). It alerts for the next wait it is seen to begin (R-ENG-14).
- **R-ENG-11** At first sight a waiting session is not reminded for the hours it has already waited: the reminders already due (R-ENG-19) are counted as sent without a notification, and the next reminder comes when the next whole interval of business time has been waited.
- **R-ENG-12** At first sight, without any alert, a session that has already waited `orphan_business_hours` of business time is flagged for cleanup with the reason of R-ENG-22, and a session whose state is `gone` is flagged for cleanup with the reason `process exited without SessionEnd`.
- **R-ENG-13** At first sight a session whose state is `ended` is done at once (`done_at` the clock) without an alert.

### Alerts

- **R-ENG-14** At a poll where a session's `state` is `waiting` and its state at the previous poll was not, the tracker records `waiting_since` (the facts' `since` when known, else the clock) and, unless the session is parked or flagged or done (R-ENG-28, R-ENG-39) or R-ENG-18 applies, sends one first alert (R-ENG-52); the same poll may also send an orphan alert (R-ENG-95). The reminders due for a wait that began earlier than this poll (the `since` of a background wait, say) are counted as sent by that alert.
- **R-ENG-15** A session sends no second first alert for the same wait: not at later polls, not when its `kind` changes inside the wait (`question`, `permission`, `turn-ended`), not after the tracker restarts.
- **R-ENG-16** At a poll where a session's `state` is `running` and its state at the previous poll was not, the wait ends: `waiting_since` and `alerted_at` become null and `reminders_sent` 0. A later wait alerts again.
- **R-ENG-17** A session that is still `waiting` with a `since` more than 0.001 s later than the `waiting_since` recorded, whose previous state was `waiting`, is treated as having run between two polls (a turn shorter than a poll): it is made active again (`parked` false, `orphan_reason` empty, a `done` session's `done_at` null, its priority kept) and alerts as for a new wait with `waiting_since` the new `since`. A `since` that is equal, no more than 0.001 s later, or unknown (null) is not evidence of that.
- **R-ENG-18** A wait that an OpenCode session began at or before the time the user last viewed it (`viewed` at least the wait's start) sends no first alert; the wait is timed from its start (R-ENG-96 says what happens to reminders).
- **R-ENG-96** A wait whose first alert is suppressed by R-ENG-18 does not count the reminders already due as sent: at the poll that first sees the wait, a reminder for the hours it has already lasted is sent when one is due (an OpenCode session idle for 3 business hours and already viewed sends `waiting 3h`). Quirk.
- **R-ENG-95** A wait that is already as long as `orphan_business_hours` when it begins (a limit of 0, or a tracker that was down) sends, at one poll, the first alert and then the orphan alert.
- **R-ENG-26** A session whose state becomes `gone` (its process vanished, R-SES-62), and that is `active` and not parked, becomes `orphan` with `orphan_reason` `process exited without SessionEnd` and sends one orphan alert (R-ENG-52); a parked session is not flagged until unparked, and a session that ends its process with `SessionEnd` has state `ended` and is done instead (R-ENG-36).
- **R-ENG-27** Quirk: Keep (R-ENG-25) does not hold a session whose process is gone: at the next poll it is flagged again with the same reason and one more orphan alert is sent, every time.
- **R-ENG-30** A session whose `state` is none of `running`, `waiting`, `gone` or `ended` (a value this stage does not know) is shown as it is and its state is remembered, but it causes no alert, reminder, flag or change of the wait; when it later becomes `waiting` that is a new wait (R-ENG-14).

### Reminders and cleanup flags

- **R-ENG-19** After the first alert of a wait, an active, unparked, waiting session is sent a reminder when business time since `waiting_since` reaches the next whole multiple of `reminder_business_hours` (the number of reminders due is the floor of waited hours over the interval): title `⏰ <title> · waiting <h>h` with `<h>` the interval times the number due, written without a decimal point when whole and else with one decimal place as `%.1f` writes it (an interval of 0.25 reads `0.2h`, `0.5h`, `0.8h`, `1h`). Reminders count from the start of each wait. `hourly_reminders` and the interval are R-STO-62 and R-STO-63.
- **R-ENG-20** At most one reminder is sent per poll for a session: when several are due together (a long poll gap, a tracker that was down) one is sent, naming the interval times the number due, and all of them count as sent.
- **R-ENG-21** Waiting is measured in business time (clock source: the clock, R-ENG-81), so no reminder or flag falls due overnight, at a weekend or on a holiday.
- **R-ENG-22** An active, unparked, waiting session whose business time since the later of `waiting_since` and `orphan_restart_at` reaches `orphan_business_hours` becomes `orphan` with `orphan_reason` `no reply after <n> business hours` (`<n>` the configured number without a decimal point when whole, else as Python writes it, such as `0.5`).
- **R-ENG-23** That poll sends one orphan alert (R-ENG-52) and no reminder (the first alert may precede it, R-ENG-95); a flagged session sends no more alerts or reminders (but see R-ENG-27).
- **R-ENG-24** A flagged session that is seen running (state change to `running`, R-ENG-16) is `active` again with `orphan_reason` empty and `orphan_restart_at` null.
- **R-ENG-25** The Keep button (`keep`) on a flagged session makes it `active` with `orphan_reason` empty and `orphan_restart_at` the clock (the orphan clock restarts), and counts the reminders already due as sent (none are replayed). On a session that is not flagged it changes nothing.

### Parking

- **R-ENG-28** Park (`park`) sets `parked` on an `active` session and on nothing else (a flagged or done session is left as it is); the answer is 200 either way. A parked session sends no alert, reminder or orphan flag, yet its wait is still timed and its business wait still shown. A parked session seen running is unparked (R-ENG-16).
- **R-ENG-29** Unpark (`unpark`) on a parked session clears `parked`, sets `orphan_restart_at` to the clock and, when its last state was `waiting`, counts the reminders already due as sent; it does not send them. On a session that is not parked it changes nothing.

### Background work

A running session with `kind` `background` and a known `since` (the Stop, R-SES-58) is treated as waiting once `background_wait_minutes` (R-STO-66) have passed since `since` on the clock.

- **R-ENG-31** Before that time such a session sends nothing and its wait has not begun (`waiting_since` null, `last_state` `running`); a session with `kind` `background` and `since` null never counts as waiting.
- **R-ENG-32** At that time it sends the first alert with `waiting_since` the Stop's `since`, and its body's needs part is `Background work not back after <N>+ min: <needs>` (R-ENG-54); `<N>` is `background_wait_minutes` written without a decimal point when whole, else as `%g` writes it (`0.5`).
- **R-ENG-33** The alert's own row keeps showing `state` `running`, `kind` `background` and `waiting_since` null, and the session stays in its priority section.
- **R-ENG-34** The reminders of such a session run from the Stop: the alert counts the reminders already due at that moment as sent, and the next one comes when the next whole interval from the Stop has passed.
- **R-ENG-35** A later real Stop (state `waiting`) alerts again like any new wait; the session seen running after the background alert ends the wait (R-ENG-16).

### Done

- **R-ENG-36** A session whose state is `ended` (R-SES-13, R-ENG-65) becomes `done` with `done_at` the clock, without an alert; `done_at` is set once and is not set again by later polls.
- **R-ENG-37** A `done.json` (R-SES-45) newer than the last one the tracker handled (`done_seen_ts` in `tracker.json`) makes the session done once with `done_at` the clock, including one that was already there at first sight; an older request does not finish a session again when it later runs again, a newer one does. This holds for OpenCode sessions too (R-SES-45).
- **R-ENG-92** A `done.json` that is written while the session is already done is not handled then (`done_seen_ts` stays); when the session is seen running again and is active, the next poll finishes it again at once (`done_at` the clock of that poll, a second final entry). Quirk.
- **R-ENG-38** The Done button (`done`) makes an `active` or flagged session done with `done_at` the clock; on a session that is already done it changes nothing (`done_at` stays the first time).
- **R-ENG-98** Done on a parked session leaves `parked` true, so its row reads `section` `done` and `parked` true; Unpark on it clears the flag and sets `orphan_restart_at`. Quirk.
- **R-ENG-39** A done session sends no alert, reminder or flag; its row's other columns go on following its facts (`state` moves to `ended`, for instance), and its `section` stays `done`.
- **R-ENG-40** A done session that is seen `running` after a poll that saw it in another state, or that is `waiting` with a newer wait start (R-ENG-17), is `active` again: `done_at` null, `parked` false, its wait cleared, its priority kept. A session marked done while it was running stays done until it has been seen waiting and then running again.
- **R-ENG-41** A done session leaves the dashboard and its folder is archived (R-STO-20) when `done_retention_hours` of wall-clock time have passed since its `done_at` on the clock (R-STO-65), including a session whose facts can no longer be read. Later requests for it answer 404 (R-ENG-47).

### What is handed to the work log

The files themselves (`YYYY-MM.md`, entries, published records) are specified by the work-log stage; this stage specifies when each is written.

- **R-ENG-42** When a session becomes done (R-ENG-13, R-ENG-36 to R-ENG-38, R-ENG-65) one final entry is added to the work log for the clock's date and local time, unless the tracker has never seen the session show anything (no prompt, no `summary.txt` text, no line in `log.jsonl` including lines that could not be read and were skipped (R-STO-23), no published record), in which case none is written. Its shapes are in Formats. Within one poll the order for one session is: its new log lines are folded into entries (R-ENG-43), its changed `record.md` is published (R-ENG-45), then the final entry is written, so a session that wrote a record and `done.json` between two polls gets the record pointer (the fifth shape) and its log lines come first (R-LOG-16).
- **R-ENG-43** Every complete line of the session's `log.jsonl` (R-STO-22, R-STO-23) becomes one work-log entry at the line's own `ts` (local time), labelled with the session's title at the time, and never again, also not after a restart; a done session's new lines are still taken.
- **R-ENG-44** Deleting a flagged session (R-ENG-49) writes no final entry and does not read its `log.jsonl` first: lines written since the last poll are never turned into entries. Quirk.
- **R-ENG-45** When a session's `record.md` has changed since the tracker last looked and has a body (R-SES-39), it is published at the next poll under the work-log directory at `records/YYYY-MM/<name>` (the month of the clock) and `record_path` in `tracker.json` holds that relative path; a record with no body is not published. The Done button and Delete first publish a record written since the last poll.

- **R-ENG-90** A published record is written again to the same path when `record.md` changes (its modification time differs from the one the tracker recorded in `record_mtime`) and is not rewritten while it is unchanged, so a hand edit of the published copy stays; a `record.md` that cannot be read as UTF-8 text is not published, does not stop the poll or any other session, is logged as `record sync failed for <key>: <repr of the error>` and is not read again until it changes.
- **R-ENG-91** A final entry (R-ENG-42) for a session whose published record has gone or cannot be read has the form it would have had without a record (R-ENG-42 shapes), with no `(record: ...)` pointer.

### Buttons

- **R-ENG-46** Every command answers 200 `{"ok": true}` when it is carried out or has nothing to do, and its effect is in `tracker.json` before the answer.
- **R-ENG-47** A valid key of a session the tracker does not hold (never seen, archived or deleted) answers 404 `{"error": "no such session"}` to every action.
- **R-ENG-48** `priority` with a body `{"priority": "high"}`, `"medium"` or `"low"` sets the priority of any session whatever its lifecycle; any other body or value (another word, another case, a list, null, a number, no `priority`) answers 400 `{"error": "priority must be one of high, medium, low"}` and changes nothing. It shows when a done session comes back.
- **R-ENG-49** `delete` on a flagged session archives it (R-STO-20) and answers 200; on any other session it answers 409 `{"error": "only sessions flagged for cleanup can be deleted"}`. A folder that appears again under the key of an archived session is a new session (R-ENG-10) with default priority and no memory.

### Titles in rows, notifications and the log

- **R-ENG-50** A session's `title.txt` (R-SES-43) is read afresh at every poll and replaces its title in the row, in notifications and in work-log labels; the title is cut to 80 characters after whitespace runs are collapsed, and the cut is not trimmed again (a 79-letter title, a space and more is shown with its trailing space). A blank file changes nothing. The same holds for an OpenCode session.
- **R-ENG-51** Notifications and work-log labels (R-ENG-43) use the title as it is at the poll.

### Notifications

- **R-ENG-52** A first alert's title is `⏳ <title>`, a reminder's is `⏰ <title> · waiting <h>h` (R-ENG-19) and a flag's is `🧹 <title> · possibly orphaned`; the title has whitespace runs collapsed to one space and its edges removed, so a title of only whitespace gives an alert titled just `⏳` (there is no fallback name; the whole title is tidied again, so the trailing space goes too).
- **R-ENG-53** The body is the session's `summary` with whitespace runs collapsed (or the title when it has none); an orphan alert adds ` · <orphan_reason>`; when the session has `needs`, ` · Needs: <needs>` follows (R-ENG-54, R-ENG-55).
- **R-ENG-54** The needs text has whitespace runs collapsed to one space and edges removed and is prefixed `Permission: ` for `kind` `permission`, `Question: ` for `question`, `Background work not back after <N>+ min: ` for `background` (R-ENG-32) and nothing otherwise. The prefix is added after R-ENG-55 cuts, so it is not counted in the 140 characters.
- **R-ENG-55** The needs text is cut to 140 characters when longer: its first 139 characters with trailing whitespace removed, then `…` (U+2026); a text of 140 characters or fewer is not cut. Characters, not bytes, are counted.
- **R-ENG-56** After assembling, a title is cut to 100 characters and a body to 250 in the same way (collapse whitespace, first 99 or 249 characters with trailing whitespace removed, `…`).
- **R-ENG-57** A notification is one run of `osascript` with the arguments of Formats: three `-e` script lines, `--`, then the title, the body and, when `notification_sound` is not empty (R-STO-61), the sound name as separate arguments; with an empty sound the script has no `sound name` clause and there is no third argument. Text is never written into the script.
- **R-ENG-58** A poll that has up to three alerts sends each as its own notification, session alerts before pull-request alerts. A poll with more than three sends only one: title `<n> agents need you` (`<n> alerts need you` when one of the alerts is a pull-request alert) with `<n>` the number of alerts, body the titles of the first three alerts joined by `; ` and followed by `; and <n-3> more`. The order of the session alerts within a poll (so which three a batch names) follows the order sessions are collected in, which is not specified.
- **R-ENG-59** A notification command that fails (non-zero status) is not retried and does not stop the next one. One still running after 10 seconds of real time is stopped and treated as failed; polling resumes then.
- **R-ENG-84** A digest reminder (R-STO-60) is sent as its own notification after the alerts of that poll, never as part of a batch, even when the poll also sent a batch of more than three.

### The POST request pipeline

Every `POST` goes through these steps in this order; the first step that fails answers and nothing later runs. This is the one
place that gives the order; the rules named in each step give the exact answers. (Checked against the real responses.)

1. `Host`: 403 `bad host` (R-STO-91).
2. `X-Agent-Tracker` exactly `1`: 403 `missing X-Agent-Tracker header` (R-STO-91).
3. `Origin`, when one is sent: 403 `foreign origin` (R-STO-91).
4. The three fixed routes `POST /api/briefing/refresh`, `POST /api/standup/refresh` and `POST /api/tabs/compact` are handled
   here, without reading any body (R-DSH-08, R-MOD-32, R-ENG-80); an unknown path, including a trailing slash on one of them,
   falls through to step 5.
5. Path shape: `/api/session/<one segment>/<one segment>`, `/api/pr/<one segment>/<one segment>` or `/api/release-notes/prod` (which has no key or action: steps 6 and 7 do not apply to it);
   anything else answers 404 `not found`. An empty key or no action is a path-shape 404 (R-ENG-60): it never reaches step 6.
6. Key syntax (session or PR key, URL-decoded): 400 `bad session key` or `bad PR key` (R-STO-26, R-STO-27).
7. Action: not one of the seven session actions, or not `dismiss` on a PR path: 400 `bad action` (R-ENG-60, R-PRW-61).
8. `Content-Length`: 400 `bad Content-Length`, or 413 `body too large` before the body is read (R-ENG-61).
9. Body: 400 `body is not JSON` or `body must be a JSON object` (R-ENG-62).
10. The action itself: existence of the session or PR (404 `no such session`, `no such PR`; R-ENG-63), then the action's own checks
    (a `priority` or `tab_no` value, a `dimension`; `delete` on a session that is not flagged for cleanup answers 409, R-ENG-49), then the effect; success is 200 (R-ENG-46, R-PRW-61).

### Session-command requests

- **R-ENG-60** Step 5 of the pipeline: a path that is not `/api/session/<one segment>/<one segment>` (an extra segment, a trailing slash, an empty key or no action, another prefix) answers 404 `{"error": "not found"}`; a query string is ignored. After the key check (step 6) an action that is not one of the seven answers 400 `{"error": "bad action"}`, before the body is looked at.
- **R-ENG-61** A `Content-Length` is read as Python's `int()` reads text (a sign, leading zeros and `_` between digits are allowed: `+2`, `02` and `1_0` mean 2, 2 and 10); text it does not accept (`abc`, `1.5`, `0x10`, `1 9`, `2_`) answers 400 `{"error": "bad Content-Length"}`; a value above 4096 answers 413 `{"error": "body too large"}` without the body being read; a body of up to 4096 bytes is read. What a negative value does is not specified.
- **R-ENG-62** A request with no `Content-Length` or a length of 0 has the body `{}` (a body sent without a `Content-Length` is not read). The body is read as Python's `json` module reads it (a repeated key takes its last value, and `NaN` and `Infinity` are numbers): text that is not valid JSON answers 400 `{"error": "body is not JSON"}`, and valid JSON that is not an object answers 400 `{"error": "body must be a JSON object"}`. How a body nested more than a few hundred levels deep is answered depends on the interpreter and is not specified.
- **R-ENG-63** The body is checked before the session is looked up (invalid body before 404), and keys of the body that the action does not use are ignored.

### OpenCode sessions

- **R-ENG-64** While the OpenCode collector reports the service unreachable (R-SES-81), or is off (R-SES-127, where `health.oc_reachable` is `null`), `health.oc_reachable` is `false` (or `null` when off), OpenCode sessions already tracked keep their last facts and are not stepped (no alert, reminder or flag, no new `waiting_since`), a done one still ages out (R-ENG-41), and Claude Code sessions go on as usual. The first poll after it is reachable measures their waits from the original `waiting_since`.
- **R-ENG-102** While OpenCode cannot be reached, a tracked OpenCode session is still read at every poll for its `title.txt` and `summary.txt`, has the new lines of its `log.jsonl` taken, and answers the buttons; only its facts stay as they were.
- **R-ENG-65** A tracked OpenCode session that is no longer listed has state `ended` (R-SES-91) and so is done (R-ENG-36) without an alert; a session the tracker never tracked has no row.
- **R-ENG-66** When an OpenCode session is archived (done aging out, R-ENG-41, or deleted, R-ENG-49) its id and last `updated` time (the clock when it has none, R-SES-90) are written to `archived.json` as `{"oc-<id>": <updated>}`; while the collector still lists it with an `updated` of no more than 1 s later than that it is not tracked again; once its `updated` is more than 1 s later it is, as a new session (R-ENG-10), and removed from the file. The file survives a restart.

### Terminal tab labels

A tab label is a coloured dot and a number written into the Terminal tab a Claude Code session lives in.

- **R-ENG-67** A session gets a number and a label only when `tab_titles` is true (R-STO-69), its facts have `state` `running` or `waiting`, a `pid` and `title_off` true (R-SES-21), and `ps -o tty= -p <pid>` prints a terminal name that is `ttys` followed by three or more digits. A session that fails any test has no number (`tab_no` null) and nothing is written for it; `ps` is not asked for a session whose `title_off` is false.
- **R-ENG-68** The label is `<dot> <n>`: 🔵 (U+1F535) when the session is running, 🟡 (U+1F7E1) when waiting, ⚪ (U+26AA) when it is parked, flagged or done; it is written as the bytes `ESC ] 0 ; <label in UTF-8> ESC \` (OSC 0 ended by ST, not by BEL).
- **R-ENG-69** A number stored in `tracker.json` (`tab_no`) stays with its session across polls and restarts as long as the session keeps being live (R-ENG-67) at every poll, the number is valid (a whole number of 1 or more) and no earlier live session has it (R-ENG-101).
- **R-ENG-70** A session with no stored number gets the lowest positive number that no live session holds at that poll; sessions needing one at the same poll are served in order of `first_seen`, then by key. A number freed by a session that is gone or finished is given out again.
- **R-ENG-71** Since the tracker started, a label is written only when it changes; an unchanged label is not written again at later polls.
- **R-ENG-72** When a session stops being eligible (its `state` becomes `ended` or `gone`, R-SES-62) its `tab_no` becomes null and the empty title (`ESC ] 0 ; ESC \`) is written to the tab it had.
- **R-ENG-73** When two live sessions share one terminal the newer one (later `first_seen`, then key) is the tab's session and gets a number and the labels; the older one has no number. A tab that another session now owns is not cleared; no empty title is written to it between the two.
- **R-ENG-74** The terminal of a process is asked of `ps` once and the answer kept while the process (its `pid` and `pid_start`) is live, even when the answer is a name that does not qualify (`??`); when `ps` prints nothing (no such process) the answer is not kept and `ps` is asked again at every poll until it answers.
- **R-ENG-75** A tab write that fails is tried again at every poll, the session keeping its number; it is logged once per distinct failure as `tab title write to <tty> failed: <ErrorClass>: <strerror>` (for example `IsADirectoryError: Is a directory`).
- **R-ENG-76** With `tab_titles` false at a poll every tab the tracker wrote is cleared (R-ENG-72), every number is freed, none is given, and `ps` is not asked for any terminal; turning it on again numbers the live sessions again.
- **R-ENG-77** The `tab` action with a body `{"tab_no": N}` (N a whole number of 1 or more) on a session that has a number sets its number to N at once (the row shows it) and the tab is rewritten at the next poll; when another session already holds N, that session takes the number the first one leaves (a swap). The numbers of other sessions are not touched.
- **R-ENG-78** Setting the number a session already has changes nothing.
- **R-ENG-79** A `tab_no` that is not a whole number of 1 or more (0, a negative, a fraction, `2.0`, a string, a boolean, null, a list, an object, or missing) answers 400 `{"error": "tab_no must be a whole number of 1 or more"}`; for a session with no number the answer is 409 `{"error": "this session has no tab number"}`; the 400 is checked first.
- **R-ENG-80** `POST /api/tabs/compact` answers 200 `{"ok": true}` whatever its body or `Content-Length` (neither is read; the Host, `X-Agent-Tracker` and Origin checks of R-STO-91 do apply) and renumbers every numbered session 1, 2, 3, ... keeping their order by current number, rewriting the labels that change at the next poll; with nothing numbered or already compact nothing changes.
- **R-ENG-93** A poll in which a session is not among the live ones takes away its number and clears its tab: this happens to every session in a poll whose Claude Code collection fails (R-ENG-86), and to a session whose facts file is gone (its row stays, R-ENG-103). A `ps` failure does the same only when it is the first probe of a process (after a restart, say): the session is then not among the live ones at that poll, so its stored number is cleared and its tab emptied, and it is numbered again once `ps` answers; a process already probed keeps its answer through a `ps` failure (R-ENG-74), except that a failing Claude Code collection empties the kept answers, so `ps` is asked again at the next poll. The numbers are not kept through it: when the sessions are live again they are numbered afresh in the order of R-ENG-70, so a number set by hand is lost. Quirk.
- **R-ENG-94** The tracker remembers what it has written to the tabs only while it runs: after a restart every label is written once more even if unchanged, and the tab of a session that ended while the tracker was down is not cleared. Quirk.
- **R-ENG-100** A session whose process changes (resumed from another terminal) keeps its number; its new tab gets the label and its old tab is cleared unless another session owns that tab (R-ENG-73). A clear that fails is logged as R-ENG-75 says but is never tried again, so that tab keeps its old label. Quirk.
- **R-ENG-101** When two live sessions store the same number in `tracker.json` (edited by hand before the tracker starts) the one that comes first in the order of R-ENG-70 keeps it and the other gets the lowest free number.

### Business time

- **R-ENG-81** (clock: the clock) Business time between two instants is the time that falls inside the working window (R-STO-45) of days that are working days (R-STO-46), by local clock time; a wait that begins after the clock has none. `wall_wait_seconds` is the plain difference.
- **R-ENG-82** A day is not a working day when it is a federal holiday as R-STO-47 observes it (a holiday on a Saturday is observed on the Friday, one on a Sunday on the Monday, so the weekend day itself is an ordinary day when `workdays` includes it) or is listed in `holidays.txt` (R-STO-48).
- **R-ENG-83** The window is the local time of day in the machine's time zone, so across a daylight-saving change the same local hours are counted.

### Persistence and failures

- **R-ENG-85** `tracker.json` (R-STO-13) holds the tracker's memory: `first_seen` the clock at first sight, `last_state` the state seen at the last poll that stepped the session (a done session does not take `ended`, and polls with OpenCode unreachable change nothing), `waiting_since` the start of the current wait and `alerted_at` the clock of its first alert (equal to `waiting_since` only when the alert is sent at the poll the wait began; reminders do not move it), `reminders_sent` the number counted, `orphan_restart_at` the clock of the last Keep or unpark, `orphan_reason`, `done_at`, `done_seen_ts` the newest finish request handled, and `tab_no`.
- **R-ENG-86** Claude Code facts that cannot be turned into sessions (a `dir` that is not text when the prompt is empty, for example) make the whole Claude Code collection fail at every poll: nothing for any Claude Code session is read that poll (so every tab is cleared, R-ENG-93), each failure is logged as `cc collector failed: <repr of the error>`, and done sessions still age out (R-ENG-41). Quirk: it lasts until the facts file is removed or fixed.
- **R-ENG-87** A session whose `tracker.json` says `lifecycle` `archived` is not shown, answers 404 to every action and its `tracker.json` is not rewritten.
- **R-ENG-97** A poll that raises (R-STO-49, for example on a facts file whose `since` is not a number) sends no notification at all, for any session, and does so at every poll while the cause remains; alerts for sessions that the poll had already stepped are lost, and which those are depends on the order sessions are collected in, which is not specified. Quirk.
- **R-ENG-99** Settings the rules do not guard: a `reminder_business_hours` of 0 makes a poll fail (R-STO-49) when it steps a waiting session that is new to the tracker, or one that is active, not parked and not flagged at that poll (parked, flagged and done waiting sessions do not divide); every later poll fails again while such a session waits. A session loaded at start keeps its row through the failing polls; one that is new gets none. Unpark or Keep of a waiting session then answers 500 `{"error": "command failed: <message>"}`; a negative `reminder_business_hours` sends no reminder; a negative `orphan_business_hours` flags a session as soon as it waits, with the reason `no reply after -1 business hours` for -1. Quirk.

## Formats

### A row of `GET /api/state`

Times are epoch seconds; the sample's 1772532000.0 is 10:00 on Tuesday 3 March 2026 UTC (the clock the tests use).

```json
{
  "key": "cc-0b9c1f3e-1111-2222-3333-444455556666",
  "harness": "cc",
  "title": "Fix the widget loader",
  "state": "waiting",
  "kind": "turn-ended",
  "lifecycle": "active",
  "priority": "medium",
  "tab_no": 1,
  "parked": false,
  "section": "medium",
  "waiting_since": 1772532000.0,
  "business_wait_seconds": 1800.0,
  "wall_wait_seconds": 1800.0,
  "summary": "",
  "needs": "Shall I open the PR?",
  "prompt": "Fix the widget loader",
  "dir": "/work/widgets",
  "resume": "cd /work/widgets && claude --resume 0b9c1f3e-1111-2222-3333-444455556666",
  "orphan_reason": "",
  "done_at": null,
  "updated": 1772532000.0
}
```

### Notification texts

| Event | Title | Body |
|---|---|---|
| First alert, no summary | `⏳ Fix the widget` | `Fix the widget · Needs: Shall I open the PR?` |
| First alert, summary, nothing needed | `⏳ Task c` | `Fixing the flaky test in payments` |
| Reminder after 2 business hours | `⏰ Fix the widget · waiting 2h` | `Fix the widget · Needs: All done` |
| Flagged after 8 hours | `🧹 Fix the widget · possibly orphaned` | `Fix the widget · no reply after 8 business hours · Needs: Shall I continue? Yes or no` |
| Process gone | `🧹 Fix the widget · possibly orphaned` | `Fix the widget · process exited without SessionEnd` |
| Permission wanted | `⏳ Task a` | `Task a · Needs: Permission: edit /a/b` |
| Background work out for 30 minutes | `⏳ Task a` | `Task a · Needs: Background work not back after 30+ min: Waiting on reviewers.` |
| More than three alerts in one poll | `4 agents need you` | `⏰ Task a · waiting 1h; ⏰ Task b · waiting 1h; ⏰ Task c · waiting 1h; and 1 more` |

### `osascript` arguments

With a sound (the default `Glass`), one argument per line:

```
-e
on run argv
-e
display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)
-e
end run
--
⏳ Fix the widget
Fix the widget · Needs: Shall I open the PR?
Glass
```

With `notification_sound` empty the second script line is `display notification (item 2 of argv) with title (item 1 of argv)` and the arguments end with the body.

### Tab label bytes

`🔵 1` is written as `1b 5d 30 3b f0 9f 94 b5 20 31 1b 5c`: `ESC ] 0 ;`, the UTF-8 of the dot, a space, the number, `ESC \`. The empty title is `1b 5d 30 3b 1b 5c`.

### Work-log lines the engine causes

These are the lines (`- <HH:MM> · <label>: <text>` or `- <HH:MM> · Finished: <title>`) as they appear in `YYYY-MM.md` for the clock's local time 10:00:

```
- 10:00 · Fix the widget: Opened PR 12
- 10:00 · Finished: Fix the widget
- 10:00 · Write the docs: Finished. Docs written.
- 10:00 · Tidy the logs: Finished.
- 10:00 · Fix the widget: Finished. Shipped the fix. (record: records/2026-03/<name>.md)
```

The final entry (R-ENG-42) takes the first of these that applies: a published record (`Finished. ` and the first sentence of its body, cut to 160 characters (R-LOG-20), then the relative path in `(record: ...)`; the fifth line); logged lines (`<title>: Finished.`; the fourth line); a `summary.txt` (`<title>: Finished. <summary>`; the third line); otherwise `Finished: <title>` (the second line).

### `tracker.json` after a first alert

The keys and defaults are in 01-storage.md. For a session that began waiting at 10:00 and was alerted at once: `last_state` `waiting`, `waiting_since` and `alerted_at` both 1772532000.0, `reminders_sent` 0, `lifecycle` `active`, `parked` false, `orphan_reason` `""`.

## Edge cases

- Given a session first seen while `waiting` (a folder created while the tracker runs), when its next poll comes, then no alert is sent (R-ENG-10).
- Given a first-seen waiting session that began 2.5 business hours ago, when the tracker starts, then no reminder is sent and 2 are counted; the next, titled `waiting 3h`, comes at 3 hours (R-ENG-11).
- Given a session waiting past `orphan_business_hours` when the tracker first sees it, when it starts, then the session is in `cleanup` with reason `no reply after 8 business hours` and no alert is sent (R-ENG-12).
- Given a waiting session and a poll gap of five business hours, when the next poll comes, then one reminder `waiting 5h` is sent and the next comes at 6 hours (R-ENG-20).
- Given a session that stopped at 16:30 on a Tuesday, when it is 09:29 on Wednesday, then no reminder has been sent; at 09:30 one `waiting 1h` is (R-ENG-21).
- Given a poll at which the 8th business hour is reached, when the session is waiting, then the poll sends the orphan alert and no reminder (R-ENG-23).
- Given a flagged session whose process is still gone, when Keep is pressed, then it is flagged again at the next poll and a second orphan alert is sent: a quirk of the current behaviour (R-ENG-27).
- Given a session stopped with background work out, when 29 minutes 59 seconds have passed, then nothing has been sent; at 30 minutes one alert with `Background work not back after 30+ min:` is (R-ENG-31, R-ENG-32).
- Given a done session marked done while running, when it waits and then runs again, then it is active again; before that it stays done (R-ENG-40).
- Given an OpenCode session dropped after it was done, when OpenCode still lists it with the same `updated`, then it stays dropped; once `updated` is more than a second newer it comes back as a new session (R-ENG-66).
- Given a request with `Content-Length: 4097`, when it reaches the session route, then the answer is 413 `body too large` without the body being read (R-ENG-61).
- Given `priority` with the body `{bad`, for a key the tracker does not hold, then the answer is 400 `body is not JSON`, not 404 (R-ENG-63).
- Given two sessions in one terminal tab, when the newer one starts, then the tab shows the newer one's label and is not cleared in between (R-ENG-73).
- Given `tab_no` 2.0, when the `tab` action is sent, then the answer is 400 (R-ENG-79).
- Given a Claude Code facts file with a numeric `dir` and no prompt, when the tracker polls, then no Claude Code session is updated, every tab is cleared and `cc collector failed:` is logged at each poll: a quirk of the current behaviour (R-ENG-86, R-ENG-93).
- Given a wait that begins an hour after the clock, when a row is made, then `business_wait_seconds` is 0 and `wall_wait_seconds` is -3600 (R-ENG-08, R-ENG-81).
- Given `orphan_business_hours` 0 and a session that has just stopped, when the tracker polls, then `⏳ <title>` and then `🧹 <title> · possibly orphaned` are sent (R-ENG-95).
- Given an OpenCode session idle for 3 business hours that the user has already viewed, when the tracker first sees it waiting, then no first alert is sent but `⏰ <title> · waiting 3h` is (R-ENG-96).
- Given a session that was done by the button and then writes `done.json`, when it runs again, then it is done again at the next poll (R-ENG-92, a quirk).
- Given a session that was parked and then done, when its row is read, then `section` is `done` and `parked` is true (R-ENG-98, a quirk).
- Given a facts file whose `since` is `"soon"`, when the tracker polls, then the poll fails and no notification is sent for any session (R-ENG-97).
- Given two sessions in tabs 1 and 2 and a facts file that breaks the Claude Code collection, when it is removed again, then the sessions are numbered anew (R-ENG-93).
- Given a tracker that restarts, when it polls, then every tab label is written again (R-ENG-94).
- Given `Content-Length: +2` with a body of two bytes, when the request is made, then the body is read (R-ENG-61).
