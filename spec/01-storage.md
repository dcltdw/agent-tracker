# 01. Storage, config and test mode

<!-- Specifies where the tracker keeps its data, the state-directory layout and file formats, session keys,
atomic writes, the config.json keys, the data-model files, /api/health, and test mode. Tests: conformance/test_01_storage.py.
This file adds one section to the usual list: `## Test mode`, after `## Rules`. -->

## Purpose

The tracker keeps everything in plain files: one folder per session under a state directory, a few shared files
beside them, and a monthly work log in a second directory. This stage specifies where those directories are found,
what is in them, how files are written so readers never see half a file, how `config.json` is read, how session
and pull-request keys are validated, and the test mode that lets a black-box suite drive the real processes with a
fake clock. Later stages specify what each file means to the feature that owns it.

## Interfaces

### Environment

| Variable | Read by | Meaning |
|---|---|---|
| `AGENT_TRACKER_STATE_DIR` | `tracker.py`, `bin/*` | State directory (R-STO-01) |
| `AGENT_TRACKER_WORKLOG_DIR` | `tracker.py`, `bin/*` | Work-log directory (R-STO-02) |
| `AGENT_TRACKER_HOME` | the installer only | Moves `~/.agent-tracker` for the installer; the tracker and its tools never read it (R-STO-06) |
| `AGENT_TRACKER_TEST_DIR` | every entry point | Test mode (see Test mode) |
| `AGENT_TRACKER_IGNORE` | `bin/cc-hook` | `1` makes the hook ignore every event (R-STO-87); the tracker sets it to `1` for its own `claude` calls |
| `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` | `bin/cc-hook` | `1` is the hook's evidence that Claude Code writes no tab title of its own (`title_off`, R-STO-85) |
| `TZ` | everything | The time zone all stamps use when set; otherwise the system's (R-STO-83) |
| `HOME` | everything | `~` in every path expands to it |

### Files and directories

| Path | Written by | Contents |
|---|---|---|
| `<app root>/local.json` | the user (never shipped) | Optional `{"state_dir": ..., "worklog_dir": ...}` (R-STO-01, R-STO-02) |
| `<app root>/VERSION` | the release | One line, the version |
| `<state dir>/config.json` | the user or installer | Settings, read every poll (R-STO-37 to R-STO-70) |
| `<state dir>/holidays.txt` | the user | Extra days off (R-STO-48) |
| `<state dir>/<key>/` | see below | One folder per session or pull request (R-STO-10) |
| `<state dir>/<key>/facts.json` | `bin/cc-hook` (Claude Code), the tracker (OpenCode) | Observed facts (R-STO-11, R-STO-32) |
| `<state dir>/<key>/.lock` | `bin/cc-hook` | Empty lock file, mode 0600 (R-STO-11) |
| `<state dir>/<key>/tracker.json` | the tracker, only | The tracker's own memory of the session or PR (R-STO-13) |
| `<state dir>/<key>/title.txt`, `summary.txt`, `log.jsonl`, `record.md`, `done.json`, `release-notes.json` | `bin/agent-state` | Agent-written files (R-STO-15 to R-STO-17) |
| `<state dir>/.procs/<pid>.json` | `bin/cc-hook` | Per-process record (R-STO-12, R-STO-85, R-STO-86) |
| `<state dir>/.archive/<key>` | the tracker | Archived session folders (R-STO-20, R-STO-21) |
| `<state dir>/archived.json` | the tracker | OpenCode sessions archived, with the time they were last updated |
| `<state dir>/briefing.json`, `standup.json`, `epics.json`, `release-notes.json`, `digest.json` | the tracker | Feature state, formats under Formats; behaviour is specified by the stage that owns each feature |
| `<state dir>/tracker.log` | launchd, from the tracker's standard output | The tracker's messages, one per line unless noted (Process) |
| `<work log dir>/YYYY-MM.md`, `records/` | the tracker | Work log and published records (R-LOG-01 to R-LOG-36, R-LOG-56 to R-LOG-62) |
| `<work log dir>/digests/` | the digest session (`bin/worklog-digest`), never the tracker | Monthly digests and the annual summary (R-LOG-47) |

### HTTP

`GET /api/health` on `127.0.0.1:<port>`: 200, JSON object (R-STO-07 to R-STO-09). `POST /api/session/<key>/<action>` and
`POST /api/pr/<key>/dismiss` check the request's Host, `X-Agent-Tracker` and Origin, then the key (R-STO-26, R-STO-27,
R-STO-91). Every other route, the other checks and `GET /background` belong to the dashboard stage.

### Commands

`bin/agent-state <cmd> <key> ...` prints its result on stdout (exit 0) or its refusal on stderr (exit 2, or 1 for an unknown
session). R-STO-15 to R-STO-17 pin the files it writes, R-STO-28 the key checks and R-STO-82 its result lines and usage text;
what an agent should say with each command belongs to the session-inputs stage. `bin/standup` and `bin/briefing`
(`--show-input`) read the same directories and `config.json`; `bin/agent-state` and `bin/cc-hook` never read `config.json`.

### Process

`tracker.py` reads `config.json` from the state directory at startup, binds `127.0.0.1:<port>`, then polls forever, every
`poll_seconds`: collect, update state, act, write files. It prints each message on standard output as
`<local time as YYYY-MM-DDTHH:MM:SS> <message>` (R-STO-83); a message is one line, except `poll failed: <error>`, which is
followed by the error's multi-line traceback (R-STO-49). SIGTERM or SIGINT stops it (R-STO-79).

Startup order, as the original does it: (1) create the state directory when missing (R-STO-25); (2) read `config.json`; (3) load
the shared state files and every session's and PR's `tracker.json` once (R-STO-81, R-MOD-28, R-MOD-56, R-MOD-83): a briefing
or recap whose state says it was running is failed there and then with "the tracker restarted during a run", its state file is
saved and its `failed` notification (when its attempts are used up) is sent, all before the port is bound; (4) bind the port,
and on failure print `cannot bind ...` and exit 1 (R-STO-42), so the recovery of step 3 has already happened; (5) print
`agent tracker started: ...`; (6) the first poll runs at once after that line (R-STO-44). Each writer creates the directory it writes
into (the hook `.procs/`, the tracker `.archive/` and `records/<month>/`).

## Rules

### Where data lives

- **R-STO-01** The state directory is the value of `AGENT_TRACKER_STATE_DIR` when that variable is set and not empty; otherwise the `state_dir` string of `<app root>/local.json`; otherwise `~/.agent-tracker/states`.
- **R-STO-02** The work-log directory is the value of `AGENT_TRACKER_WORKLOG_DIR` when that variable is set and not empty; otherwise the `worklog_dir` string of `<app root>/local.json`; otherwise `~/.agent-tracker/worklog`.
- **R-STO-03** Whichever source supplies a directory, surrounding whitespace is trimmed and a leading `~` is expanded to `$HOME`, in that order. A relative path stays relative, to the working directory of the process that reads it.
- **R-STO-04** A `local.json` that cannot be read, is not JSON, is not a JSON object, or has a value for the key that is not a string containing a non-blank character, is ignored for that key (the default applies).
- **R-STO-05** `<app root>` is the real path (symlinks resolved) of the directory that holds `tracker.py`; a `local.json` anywhere else (the current directory, `bin/`, `$HOME`, the state directory) is not read.
- **R-STO-06** `AGENT_TRACKER_HOME` has no effect on the tracker, `bin/cc-hook`, `bin/agent-state`, `bin/briefing` or `bin/standup`: with no other override the default directories are under `$HOME/.agent-tracker`.

### Health

- **R-STO-07** `GET /api/health` answers 200 with a JSON object whose keys are exactly `ok` (the boolean `true`), `version`, `app_root` and `state_dir`.
- **R-STO-08** `version` is the content of `<app root>/VERSION` with surrounding whitespace removed; when the file is missing or blank it is `dev`.
- **R-STO-09** `app_root` is the real path of the directory holding `tracker.py` and `state_dir` is the state directory exactly as resolved by R-STO-01 and R-STO-03 (no further normalising).

### State-directory layout

- **R-STO-10** Only directories directly under the state directory whose names are valid session keys (R-STO-26) or valid PR keys (R-STO-27) are sessions or PRs; plain files, `.archive`, `.procs` and directories with any other name are ignored.
- **R-STO-11** `bin/cc-hook` keeps `<state dir>/cc-<session id>/facts.json` and an empty `<state dir>/cc-<session id>/.lock` whose permission bits are `0600`; a session folder that has seen only a `SessionStart` event holds exactly those two files.
- **R-STO-12** `bin/cc-hook` writes `<state dir>/.procs/<pid>.json` for the Claude Code process it runs under (its parent), with the keys `pid_start` (the process start time as `ps -o lstart=` prints it) and `title_off` (a boolean); R-STO-85 says when.
- **R-STO-13** Once the tracker has polled a session, `<key>/tracker.json` holds exactly the sixteen keys of Formats: first_seen, priority, lifecycle, parked, last_state, waiting_since, alerted_at, reminders_sent, orphan_restart_at, orphan_reason, log_offset, done_at, done_seen_ts, record_mtime, record_path, tab_no.
- **R-STO-14** The tracker rewrites a `tracker.json` only when what the file parses to differs from what the tracker holds for the session; a poll that changes nothing leaves the file (its inode and modification time) untouched, and a file that holds the same content but is laid out differently (compact, other key order) is not rewritten.
- **R-STO-81** The tracker reads the `tracker.json` of each session and PR folder once, at startup. A folder that first appears at a later poll starts from the defaults of Formats (`first_seen` is that poll's clock time) whatever its `tracker.json` holds; and an edit made to a `tracker.json` while the tracker runs is ignored: a session's file that no longer matches what the tracker holds is rewritten at the next poll.
- **R-STO-15** `agent-state title` writes `title.txt`, `summary` writes `summary.txt`, `log` appends to `log.jsonl`, `record` writes `record.md`, `done` writes `done.json` and `release-note` writes `release-notes.json`, each in the session's folder. The text of `title`, `summary` and `log` is first stripped of surrounding whitespace and cut to its first 500 characters (the cut is not stripped again); `title` then also has every run of whitespace replaced by one space, is cut to its first 80 characters and stripped again, while `summary` and `log` keep inner whitespace as given. `title.txt` and `summary.txt` hold the result followed by one newline; `record.md` holds the record with every CRLF replaced by LF, surrounding whitespace removed and one trailing newline; `release-notes.json` is an object keyed by ticket whose values have `text`, `written_at` and `epoch`.
- **R-STO-16** `done.json` is `{"by": "agent", "epoch": <now as a float>, "ts": <now as local ISO 8601 with offset, to the second>}`, formatted per R-STO-18 and stamped per R-STO-83.
- **R-STO-17** Each `agent-state log` call appends one line to `log.jsonl` in place (the file is not replaced): `{"ts": "<local ISO 8601 with offset, to the second>", "text": "<the text as R-STO-15 leaves it>"}` followed by a newline, serialised with one space after each `:` and `,` and with non-ASCII characters written as themselves (UTF-8).
- **R-STO-18** Every JSON file the tracker, hook and agent-state write (facts, tracker, done, state files) is UTF-8 JSON with 2-space indentation, object keys sorted, and exactly one trailing newline.
- **R-STO-19** In those JSON files non-ASCII characters are escaped as `\uXXXX` (a prompt containing `é` is stored with the six characters `\u00e9`).
- **R-STO-83** Every wall-clock stamp is in the machine's local time zone (the `TZ` variable when set): the `ts` of `done.json` and `log.jsonl` and the `written_at` of `release-notes.json` are ISO 8601 local times to the second with the zone's offset written `+HH:MM` or `-HH:MM` (`2026-03-03T05:00:00-05:00` for 10:00 UTC in New York); the tracker shows work-log times and chooses the work-log day and month in local time, reading an offset-less `log.jsonl` `ts` as local time (R-STO-23); the `<local time>` that starts each `tracker.log` line has no offset. Epoch numbers (`epoch`, `since`, `updated`, `first_seen`) have no zone.
- **R-STO-20** When the tracker archives a session (for example a done session older than `done_retention_hours`), the whole session folder moves to `<state dir>/.archive/<key>` and the session leaves the dashboard.
- **R-STO-21** If `<state dir>/.archive/<key>` already exists, the folder moves to `<state dir>/.archive/<key>.<milliseconds since the Unix epoch>` instead, the number read from the real clock (never the test-mode clock), as a decimal integer.
- **R-STO-22** The tracker turns only newline-terminated lines of `log.jsonl` into work-log entries; a trailing line without its newline waits until it is completed, and `log_offset` in `tracker.json` is the byte offset consumed so far.
- **R-STO-23** A `log.jsonl` line that is blank, is not JSON, is not a JSON object, lacks `text` or `ts`, or has a `ts` that is not a string `datetime.fromisoformat` accepts is skipped and counted as consumed, and later lines are still processed. Any present `text` is used as `str()` of it (`null` logs `None`, `5` logs `5`). A `ts` is read as an instant when it has an offset (`2026-03-03T15:00:00+00:00`) and as local time when it has none (`2026-03-03T10:00:00`, `2026-03-03`); whether a trailing `Z` is accepted depends on the interpreter (it is rejected before Python 3.11) and is unspecified. The OpenCode plugin ends every `ts` it writes in `Z` (stage 2), so before 3.11 its lines produce no work-log entry.
- **R-STO-93** The tracker reads `log.jsonl` from the byte offset `log_offset` on. A file that is now shorter than `log_offset` (replaced rather than appended to) yields nothing and leaves `log_offset` unchanged until it grows past that offset, and reading then resumes at that byte. Bytes that are not valid UTF-8 are read as U+FFFD replacement characters. Quirk.
- **R-STO-24** A session folder holds only the files named in this stage (`.lock`, `facts.json`, `tracker.json`, `title.txt`, `summary.txt`, `log.jsonl`, `record.md`, `done.json`, `release-notes.json`); the state directory itself holds only `config.json`, `holidays.txt`, the shared state files, `.procs`, `.archive`, `tracker.log` and session or PR folders, plus the backups the installer and `bin/pr-reminder-test` make beside `config.json` (`config.json.bak-<stamp>`, `config.json.pr-reminder-test.bak`). No temporary or partial file is left behind by any write.
- **R-STO-25** (untestable: seeing it needs a start with no config.json, which binds the default port 47823 that a live tracker holds) At startup the tracker creates the state directory, with its parents, when it is missing. Manual check: run `tracker.py` with `AGENT_TRACKER_STATE_DIR` pointing at a missing path on a machine with no tracker running, then confirm the directory exists, and stop it.

### Keys

- **R-STO-26** A session key is `cc-` or `oc-` followed by one or more characters from `A-Z a-z 0-9 _ -`; one newline after the last character is also accepted (`cc-abc\n` is a valid key). In `POST /api/session/<key>/<action>` (the key is URL-decoded) an invalid key answers 400 `{"error": "bad session key"}` and a valid key that is not in the tracker's current set of sessions answers 404 `{"error": "no such session"}`, for a valid action. The set is what the tracker loaded at startup or has seen in a poll, minus archived sessions: a folder created since the last poll still answers 404. Quirk.
- **R-STO-27** A PR key is `pr-` followed by one or more characters from `A-Z a-z 0-9 _ . -`, and may not contain `..`; one trailing newline is accepted as for session keys. In `POST /api/pr/<key>/dismiss` (URL-decoded) an invalid key answers 400 `{"error": "bad PR key"}` and a valid key that is not in the tracker's current set of PRs answers 404 `{"error": "no such PR"}`. Quirk.
- **R-STO-28** `bin/agent-state <cmd> <key> ...` with a key that is not a session key (PR keys included) exits 2, prints nothing on stdout and `bad key <repr of the key>: expected cc-<id> or oc-<id>` plus a newline on stderr, where the key is written as Python's `repr` writes a string (single quotes, or double quotes when the key contains a single quote and no double quote); with a valid key whose folder does not exist it exits 1 and prints `unknown session key <key> (no tracker state yet)` plus a newline on stderr. Neither creates a folder.
- **R-STO-29** `bin/cc-hook` ignores an event whose session id would make `cc-<id>` an invalid key (it prints nothing, exits 0, and creates no folder, lock or `.procs` record).
- **R-STO-91** `POST /api/session/<key>/<action>` and `POST /api/pr/<key>/dismiss` check, in this order and before looking at the path or the key (the whole order of checks is the POST request pipeline in `03-engine.md`): the `Host` header (403 `{"error": "bad host"}` unless it is `127.0.0.1:<port>` or `localhost:<port>`), the `X-Agent-Tracker: 1` header (403 `{"error": "missing X-Agent-Tracker header"}`), and an `Origin` header when one is sent (403 `{"error": "foreign origin"}` unless it is `http://127.0.0.1:<port>`). A bad key with a bad header answers 403, not 400.
- **R-STO-92** A PR's folder is named `pr-<owner>-<name>-<number>` for the repository `<owner>/<name>`: the `/` becomes `-`, every character of the result outside `A-Z a-z 0-9 _ . -` becomes `_`, and each `..` is collapsed to `.` until none is left (`testorg/wid..gets` number 5 is `pr-testorg-wid.gets-5`). A Claude Code session's key is `cc-` plus the `session_id` of its hook events; an OpenCode session's is `oc-` plus its OpenCode session id.

### Tools beside the tracker

- **R-STO-82** On success `bin/agent-state` prints one line on stdout and exits 0: `marked <key> done`, `record saved`, `title saved`, `summary saved`, `logged`, or `release note saved for <TICKET>`. A missing or unknown command, or no key, prints the usage text of Formats on stderr, nothing on stdout, and exits 2, before any key check (R-STO-28). Once the key and its folder are accepted, a missing or blank text for `title`, `summary` or `log`, a `record` without its second argument, and a `release-note` without exactly two arguments after the key print the usage text and exit 2 the same way.
- **R-STO-85** `bin/cc-hook` writes `.procs/<pid>.json` only for an event other than `SessionEnd`, when `ps -o lstart=` for its parent printed non-blank text and the session's recorded `pid` is that parent. A record already there with the same `pid_start` is used as it stands (`title_off` is not decided again and the file is not rewritten); one with another `pid_start` (the pid was reused) is replaced. A new record's `title_off` is true only when `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` is `1` in the hook's environment and `ps -o etime=` shows the process at most 300 seconds old; the value is copied to `title_off` in `facts.json`.
- **R-STO-86** Every `SessionStart` event that is applied (one dropped as stale, being older than the event last recorded for its session, is not) makes `bin/cc-hook` delete the `.procs/<n>.json` records (the name is digits then `.json`) whose process no longer exists. Other files in `.procs`, records of live processes and other events leave `.procs` alone.
- **R-STO-87** With `AGENT_TRACKER_IGNORE` exactly `1` in its environment `bin/cc-hook` ignores every event: it prints nothing, exits 0 and creates no folder, lock, facts or `.procs` record.
- **R-STO-88** `bin/cc-hook` keeps at most the first 4096 characters of a session's first prompt (`prompt`) and the first 600 of the last assistant message of a `Stop` event (`needs`). It always exits 0 and prints only the `SessionStart` context JSON: unreadable input, an unknown event name or any internal error produces no output and no failure.

### Atomic writes

- **R-STO-30** Every file written by replacement (facts, tracker, done, title, summary, record, state files) is built whole and swapped in, so a reader that already has the old file open still reads the complete old content, and a reader opening it sees either the old or the new content, never a mix or an empty file. `log.jsonl` is the exception: it is appended in place. (The reference writes a temporary `.tmp-<random>` file in the same directory, flushes it to disk, then renames it over the target; none of that is observable except the result.)
- **R-STO-31** A write that fails (for example the folder is not writable) leaves the previous file content untouched and leaves no temporary file; `agent-state` then exits non-zero.
- **R-STO-84** A file written by replacement has permission bits `0600` (only its owner can read or write it), whatever the umask. `log.jsonl` is created by the first `agent-state log` with `0644` filtered by the umask, and keeps its mode when appended to.

### Data model files

- **R-STO-32** `facts.json` is read tolerantly: unknown keys are ignored, and a missing key takes its default (Formats), so that `{}` is a waiting session (`state` `waiting`, `kind` `turn-ended`) with empty `harness`, `prompt`, `needs` and `dir` and the dashboard title `Claude Code session in ?` (`Claude Code session in <last path part of dir>` when `dir` is set).
- **R-STO-33** A `facts.json` that is missing, unreadable, not JSON or not a JSON object makes the Claude Code session invisible: it does not appear on the dashboard.
- **R-STO-34** A waiting session whose `facts.json` has no `since` waits from the poll's clock time; with `since` it waits from that epoch second.
- **R-STO-35** `tracker.json` is read tolerantly (at startup, R-STO-81): unknown keys are ignored, missing keys take their defaults, a `priority` other than `high`, `medium`, `low` becomes `medium`, a `lifecycle` other than `active`, `orphan`, `done`, `archived` becomes `active`, and the file is then rewritten with exactly the sixteen keys.
- **R-STO-36** A PR folder's `tracker.json` is loaded at startup as a PR tracker (Formats, R-STO-81); in its `last` observation a `review` other than `approved`, `changes`, `pending` becomes `pending`, and a `ci` other than `failed`, `pending`, `passed`, `none` becomes `none`.

### config.json

The keys, defaults and accepted values are the table in Formats.

- **R-STO-37** Settings come from `<state dir>/config.json`. When the file is missing, empty, unreadable, not JSON, or not a JSON object, every key has its default; a bad edit never stops the tracker or a tool from starting, except a `port` that is not a valid port number (R-STO-90) or cannot be bound (R-STO-42).
- **R-STO-38** Keys that are not in the table are ignored.
- **R-STO-39** A key whose value has the wrong type is ignored and the key keeps its default (not its previous value). Boolean keys accept only JSON `true`/`false` (`0`, `1`, `"yes"` are wrong); number keys accept JSON integers and floats but not booleans; string keys accept only strings; list keys follow the rules of their row. Python's JSON reader also accepts the bare words `NaN`, `Infinity` and `-Infinity`, which then count as numbers; what a number key does with them is unspecified.
- **R-STO-40** `tracker.py` re-reads `config.json` at the start of every poll, and `bin/briefing` and `bin/standup` read it when they start, so every key except `port` and `backfill_days` takes effect within one poll; deleting or corrupting the file mid-run returns every such key to its default.
- **R-STO-41** `port` and `backfill_days` are read once, at startup (the tracker keeps its first reading); changing `port` later does not move or add a listener. This stage can check only `port`: what `backfill_days` changes belongs to OpenCode collection.
- **R-STO-42** If `127.0.0.1:<port>` cannot be bound the tracker prints `cannot bind 127.0.0.1:<port>: <system error text>` (with the usual timestamp prefix) and exits with status 1.
- **R-STO-43** `poll_seconds` defaults to 5; the engine's current value is reported as `health.poll_seconds` in `GET /api/state`.
- **R-STO-44** The first poll runs right after the `agent tracker started` line. After a poll the tracker waits the longer of 0.5 seconds and `poll_seconds` minus the time that poll took (so the next poll starts `poll_seconds` after the last one started), however small `poll_seconds` is.
- **R-STO-90** `port` must be a JSON integer from 1 to 65535; `0` binds a free port chosen by the operating system, and the startup line names it. Any other number (`1.5`, `70000`, `-5`) passes the loader (R-STO-39) but stops the tracker before it binds anything, with a Python traceback on standard error, exit status 1, and no `cannot bind` line. Quirk.
- **R-STO-45** `workday` (`"<start>-<end>"`) sets the working window when it matches `H:MM-H:MM` or `HH:MM-HH:MM` (digits are any Unicode decimal digits) with a hyphen or an en dash (U+2013) and optional spaces around the whole value and around the dash; any other value is ignored. Default window 09:00 to 17:00. A matching value is taken as written, with no range or order check: an end at or before the start leaves no working time, and an hour or minute out of range (`25:99-00:00`) is accepted by the loader but makes every poll that has to count business time (one with a waiting session) fail as in R-STO-49. Quirk.
- **R-STO-46** `workdays` is a non-empty list of integers 0 to 6 (Monday 0); JSON booleans count as the integers 0 and 1 (`[true]` is Tuesday) but floats do not; anything else is ignored. Default Monday to Friday. (`standup_days` is stricter: it rejects booleans, R-STO-54.) Quirk.
- **R-STO-47** With `federal_holidays` true (default) these US federal holidays are not working days; `false` makes them working days. Each year: 1 January, the third Monday of January, the third Monday of February, the last Monday of May, 19 June, 4 July, the first Monday of September, the second Monday of October, 11 November, the fourth Thursday of November and 25 December. The five fixed dates are observed on the Friday before when they fall on a Saturday and on the Monday after when they fall on a Sunday, and the day they fall on itself then counts as an ordinary day (1 January 2028, a Saturday, is observed on Friday 31 December 2027); the six Monday and Thursday holidays never move. There is no Inauguration Day.
- **R-STO-48** `<state dir>/holidays.txt` lists extra days off, one date per line; everything after `#` on a line is a comment, surrounding whitespace is removed, blank lines and lines that are not a date are skipped, and the file is re-read every poll (a missing file means no extra days). A date is `YYYY-MM-DD` as Python's `strptime("%Y-%m-%d")` reads it, so `2026-3-3` is 3 March 2026 too.
- **R-STO-49** A poll that raises (for example because `holidays.txt` exists but cannot be read as a file, being a directory) is logged as `poll failed: <repr of the error>` followed by a newline and the multi-line traceback; an error equal to the one the previous poll failed with is not logged again, and a poll that succeeds forgets it, so the same error that returns after a good poll is logged again; the poll still counts (R-STO-76), the next poll is tried after the usual wait, and the tracker keeps serving HTTP.
- **R-STO-50** `pr_watch` defaults to `true`; `false` turns the PR watcher off (no `gh` calls, empty PR list, `pr_health.enabled` false in `GET /api/state`).
- **R-STO-51** `briefing` defaults to `true` (`briefing.enabled` in `GET /api/state`); `briefing_time` (default `"04:00"`) is `H:MM` or `HH:MM` with optional surrounding spaces, hour below 24 and minute below 60, and an unparseable string means `04:00`. On a working day the morning briefing starts at the first poll at or after that time.
- **R-STO-52** `briefing_model` (default `claude-opus-5-5`) is the model passed to `claude`, and `claude_path`, when set, is the `claude` executable used (a leading `~` expands to `$HOME`) and its directory is put first on that call's `PATH`; when that file is missing or not executable `claude` is not run at all, with no fallback to the search path. When `claude_path` is empty the first executable `claude` in `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin` is used. `acli_path` works the same way for `acli`. The tracker sets `AGENT_TRACKER_IGNORE=1` in the environment of its `claude` calls.
- **R-STO-53** `standup_recap` defaults to `true` (`standup.enabled`); `standup_recap_time` (default `"10:45"`, same grammar and fallback as `briefing_time`) is reported zero-padded as `standup.recap_time` and is the time the scheduled recap starts on a working day.
- **R-STO-54** `standup_days` is a non-empty list of integers 0 to 6 (booleans not allowed; default `[0, 1, 3]`) and `standup_time` (default `"11:00"`, same grammar and fallback as `briefing_time`) is the standup time; the last standup is the latest working day in `standup_days` whose standup time is not after now.
- **R-STO-55** `standup_jira_projects` is a list; each string entry is trimmed and upper-cased and kept only when it matches `^[A-Z][A-Z0-9]+$`; a ticket key is looked up in Jira only when its project is in the list. Default and non-list value: empty, no lookups. Repeated entries are kept and change nothing.
- **R-STO-56** `prompt_rules` is a list; each non-blank string, trimmed, becomes a line `- <rule>` appended after the rules of both the briefing and standup prompts, in order and without removing repeats; other entries are skipped; a non-list value is ignored.
- **R-STO-57** `briefing_initiatives` is a list of objects with a non-blank string `name` and a non-blank string `file`; each is kept in order with `name` and `file` trimmed and `~` in `file` expanded; other entries are dropped and a non-list value is ignored.
- **R-STO-58** `release_notes` is a list; each object whose `repo` string, trimmed, matches `^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$` adds that repo once, in order; other entries are dropped and a non-list value is ignored. Default empty (no cards).
- **R-STO-59** `pr_repos_last` is a list of strings (every element must be a string, else the whole value is ignored; `[]` is valid); entries are compared with a PR's repository without regard to case but otherwise exactly as written (no trimming, repeats harmless), and PRs of the listed repos sort after all others within a dashboard group.
- **R-STO-60** `digest_reminder` defaults to `true`; `false` empties `digest` in `GET /api/state` and sends no digest notification. When on, pending months (past months that have a work-log file but no digest) send one notification per working day: on a working day, at a poll whose local time is at or after the start of the working window and before its end, and not already sent that day. With one pending month the title is `🗓 Monthly digest due · <Month YYYY>` and the body `Run: <command>` (the command text of R-LOG-39); with several it is `🗓 <n> monthly digests due` and the body `Run: ` followed by each month's command in month order, joined by `; `.
- **R-STO-61** `notification_sound` defaults to `"Glass"` and is the sound name passed to the notification; `""` runs the notification script that has no sound.
- **R-STO-62** `hourly_reminders` defaults to `true`; `false` sends only the first alert of a session and of a pull-request banner entry: no reminders for either (reminders that fall due while it is off are counted as sent, so turning it on later does not replay them).
- **R-STO-63** `reminder_business_hours` (default 1) is the business time between a session's reminders.
- **R-STO-64** `orphan_business_hours` (default 8) is the business time a session may wait before it is flagged for cleanup, with the reason `no reply after <n> business hours` (`<n>` without a decimal point when whole).
- **R-STO-65** `done_retention_hours` (default 24) is how long a done session stays before it is archived, counted in wall-clock hours from the time it was marked done (weekends and nights count).
- **R-STO-66** `background_wait_minutes` (default 30) is how long a session that stopped with background work still out may stay `running` before it is treated as waiting and alerts; `0` alerts at every such Stop at once. Quirk.
- **R-STO-67** `gh_host` (default `"github.com"`) is the host passed to `gh` as `--hostname`.
- **R-STO-68** `gh_poll_seconds` (default 120) is the time between `gh` polls, on the tracker's clock; after 3 failed polls in a row the interval becomes 600 seconds until a poll succeeds.
- **R-STO-69** `tab_titles` defaults to `true`; `false` writes no tab labels and gives no session a tab number (`tab_no` null in `GET /api/state`).
- **R-STO-94** `opencode` defaults to `true`; a value that is not a boolean is ignored like any other boolean key (R-STO-39). `false` turns the OpenCode collector off (R-SES-127). The key is read at every poll (R-STO-40), so a change takes effect at the next poll without a restart.
- **R-STO-70** (untestable: the default port is the real 47823 that a live tracker holds, and a default briefing timeout needs a model call that runs for five minutes) `port` defaults to 47823 and `briefing_timeout_seconds` to 300. Manual check: run the tracker against an empty `config.json` on a machine with no tracker running and open `http://127.0.0.1:47823/`; make the model call hang and see the briefing fail after 300 seconds.

## Test mode

Test mode is on when `AGENT_TRACKER_TEST_DIR` is set to any non-empty value (an empty value counts as unset); call that value `<dir>`. The directory is expected to exist and is not checked (R-STO-89). A rebuild must support test mode exactly.

- **R-STO-71** Every behaviour clock read comes from `<dir>/now`, the text of a decimal number of epoch seconds (surrounding whitespace allowed): the tracker's clock (`now` in `GET /api/state`, every timestamp it writes), `bin/cc-hook` (`updated`, `since`), `bin/agent-state`, `bin/briefing`, `bin/standup`, the epic cache clock and the release-notes title-cache clock.
- **R-STO-72** When `<dir>/now` is missing, unreadable or its text is not a number, those reads use the real clock. The text goes through a float parser, so `1e9` and `+1772532000` are numbers (`nan` and `inf` parse too; what they do is unspecified).
- **R-STO-73** Notifications run `<dir>/bin/osascript` instead of `/usr/bin/osascript`, with the same arguments.
- **R-STO-74** A tab-title write to `/dev/ttysNNN` is instead appended (created if needed, with `<dir>/dev/` created) to the plain file `<dir>/dev/ttysNNN`. Only a terminal named `ttys` followed by three or more digits is ever written: a session on `ttys3` gets no label and no tab number.
- **R-STO-75** After every completed poll the tracker adds 1 to the integer in `<dir>/poll-count` (text only, no newline; absent, unreadable or not an integer counts as 0; surrounding whitespace is allowed when reading), replacing the file whole through a transient `<dir>/poll-count.tmp`.
- **R-STO-76** The counter also goes up after a poll that failed.
- **R-STO-77** With the variable unset or empty, clocks are real and no `poll-count` file is written.
- **R-STO-78** Three kinds of clock read stay real in test mode: the tracker's log-line timestamps, the hook's event-ordering stamp `seq_ns` (nanoseconds, from the real clock), and the `.archive` collision suffix (R-STO-21). Wait-loop deadlines and the poll pacing (R-STO-44) use the real monotonic clock too. At startup the tracker prints `agent tracker started: http://127.0.0.1:<port>/ (state <state dir>)`.
- **R-STO-79** On SIGTERM or SIGINT the tracker prints `stopping`, stops the HTTP server and exits with status 0.
- **R-STO-80** (untestable: the real osascript would show a notification and the real tty needs a Terminal tab) With the variable unset or empty, notifications run `/usr/bin/osascript` and tab titles are written to the real `/dev/ttysNNN`. Manual check: run the tracker without the variable, let a session alert, and watch a macOS notification appear; with `title_off` sessions in Terminal, watch the tab label change.

- **R-STO-89** When `<dir>` does not exist the clocks are real (R-STO-72) and the tracker polls once, then stops with exit status 1 and a Python traceback on standard error because it cannot write `poll-count`. Quirk.

## Formats

### `config.json`

```json
{
  "port": 47823,
  "poll_seconds": 5,
  "workday": "09:00-17:00",
  "workdays": [0, 1, 2, 3, 4],
  "standup_jira_projects": ["ECHO"],
  "briefing_initiatives": [{"name": "Widgets", "file": "~/widgets-state.md"}],
  "release_notes": [{"repo": "testorg/widgets"}]
}
```

Every key, its default, what it accepts (anything else is ignored, R-STO-39) and what it means:

| Key | Default | Accepts | Meaning |
|---|---|---|---|
| `port` | 47823 | integer, R-STO-90; read once at startup | TCP port of the dashboard and API on `127.0.0.1` |
| `poll_seconds` | 5 | number | Seconds between the start of one poll and the next (at least 0.5) |
| `workday` | `"09:00-17:00"` | string, R-STO-45 (no `workday_start`/`workday_end` keys exist; those names are ignored) | The daily working window; only time inside it counts as business time |
| `workdays` | `[0,1,2,3,4]` | list, R-STO-46 | The weekdays that are working days, Monday 0 |
| `federal_holidays` | `true` | boolean | Whether US federal holidays are days off (R-STO-47) |
| `reminder_business_hours` | 1 | number | Business hours between a waiting session's alert and each reminder (PR reminders use it too) |
| `hourly_reminders` | `true` | boolean | Whether reminders follow the first alert, for sessions and PRs (R-STO-62) |
| `orphan_business_hours` | 8 | number | Business hours a session may wait with no reply before it is flagged for cleanup |
| `done_retention_hours` | 24 | number | Wall-clock hours a done session stays on the dashboard before it is archived |
| `backfill_days` | 7 | number; read once at startup | How many days back an OpenCode session may have last been updated and still be picked up by the tracker |
| `notification_sound` | `"Glass"` | string | Name of the macOS sound played with a notification; `""` is silent |
| `background_wait_minutes` | 30 | number | Minutes a session stopped with background work still out may count as running before it alerts as waiting; 0 alerts at once |
| `approval_ci_wait_minutes` | 90 | number | Wall-clock minutes an approved PR's alert waits for pending CI before it is sent anyway |
| `gh_poll_seconds` | 120 | number | Seconds between GitHub polls (600 after 3 failures in a row) |
| `gh_host` | `"github.com"` | string | GitHub host name given to `gh --hostname` |
| `pr_watch` | `true` | boolean | Whether the tracker watches the user's open PRs |
| `pr_repos_last` | `[]` | list of strings, R-STO-59 | Repos whose PRs sort after all others in a dashboard group |
| `digest_reminder` | `true` | boolean | Whether a banner and a notification ask for the monthly digest of a past month (R-STO-60) |
| `tab_titles` | `true` | boolean | Whether Terminal tab labels and numbers are written (R-STO-69) |
| `opencode` | `true` | boolean | Whether the tracker asks OpenCode for sessions at all (R-STO-94) |
| `briefing` | `true` | boolean | Whether the morning "pick up here" briefing runs |
| `briefing_time` | `"04:00"` | string, R-STO-51 | Local time of day from which the briefing may start on a working day |
| `briefing_model` | `"claude-opus-5-5"` | string | Model name passed to `claude` for the briefing and the standup recap |
| `briefing_initiatives` | `[]` | list, R-STO-57 | Named state files the briefing reads, most important first |
| `briefing_timeout_seconds` | 300 | number | Seconds a `claude` call for the briefing or recap may run before it is stopped and counted as failed |
| `claude_path` | `""` | string; empty means search | Path of the `claude` executable (R-STO-52) |
| `standup_recap` | `true` | boolean | Whether the "since last standup" recap runs |
| `standup_days` | `[0,1,3]` | list, R-STO-54 | The weekdays that have a standup (Monday, Tuesday, Thursday) |
| `standup_time` | `"11:00"` | string, R-STO-54 | Local time of the standup |
| `standup_recap_time` | `"10:45"` | string, R-STO-53 | Local time from which the recap may start on a working day |
| `standup_jira_projects` | `[]` | list, R-STO-55 | Jira project keys whose tickets the recap looks up; none means no lookups |
| `acli_path` | `""` | string; empty means search | Path of the `acli` executable (R-STO-52) |
| `epic_cache_days` | 7 | number | Days a ticket-to-epic answer from Jira is reused before Jira is asked again |
| `prompt_rules` | `[]` | list, R-STO-56 | Extra rules appended to the briefing and recap prompts |
| `release_notes` | `[]` | list, R-STO-58 | Repos that get a "Not yet in prod" card; none means no cards |

### `local.json` (app root, never shipped)

```json
{"state_dir": "/path/to/states", "worklog_dir": "~/path/to/worklog"}
```

### `facts.json` (Claude Code, as `bin/cc-hook` writes it)

```json
{
  "dir": "/work/widgets",
  "harness": "cc",
  "kind": null,
  "needs": "",
  "pid": 41234,
  "pid_start": "Tue Mar  3 09:59:00 2026",
  "prompt": "Fix the widget",
  "seq_ns": 1797438295888414000,
  "session_id": "0b9c1f3e-1111-2222-3333-444455556666",
  "since": 1772532000.0,
  "state": "running",
  "title_off": false,
  "updated": 1772532000.0
}
```

Keys the reader knows and their defaults when missing: `harness` `""`, `session_id` `""`, `state` `"waiting"` (`running`, `waiting`, `ended` or `gone`), `kind` `"turn-ended"` (`question`, `permission`, `turn-ended` for waiting; `background` for running; may be null), `since` null (epoch seconds the state began; null means the poll's clock), `title` `""`, `prompt` `""`, `dir` `""`, `needs` `""`, `viewed` null, `pid` null, `pid_start` `""`, `done_ts` null, `updated` null, `seq_ns` 0, `title_off` `false` (only a JSON `true` counts). OpenCode sessions have the same file, written by the tracker without `done_ts`.

### `tracker.json` (session)

```json
{
  "alerted_at": null,
  "done_at": null,
  "done_seen_ts": 0.0,
  "first_seen": 1772532000.0,
  "last_state": "waiting",
  "lifecycle": "active",
  "log_offset": 60,
  "orphan_reason": "",
  "orphan_restart_at": null,
  "parked": false,
  "priority": "medium",
  "record_mtime": 0.0,
  "record_path": "",
  "reminders_sent": 0,
  "tab_no": null,
  "waiting_since": 1772532000.0
}
```

Defaults when missing: `first_seen` 0.0, `priority` `"medium"`, `lifecycle` `"active"`, `parked` false, `last_state` `""`, `waiting_since`/`alerted_at`/`orphan_restart_at`/`done_at` null, `reminders_sent` 0, `orphan_reason` `""`, `log_offset` 0, `done_seen_ts` 0.0, `record_mtime` 0.0, `record_path` `""`, `tab_no` null (a `tab_no` that is not an integer of at least 1 reads as null).

### `tracker.json` (pull request, in `pr-<owner>-<repo>-<number>/`)

```json
{
  "ci": {"dismissed": false, "held": false, "kind": "failed", "reminders_sent": 0, "since": 1772532000.0},
  "comments": {"dismissed": false, "held": false, "kind": "comments", "reminders_sent": 1, "since": 1772528400.0},
  "comments_mark": 1772520000.0,
  "first_seen": 1772520000.0,
  "last": {
    "ci": "failed",
    "comment_floor": 0.0,
    "comment_times": [],
    "draft": false,
    "head_oid": "",
    "number": 12,
    "repo": "testorg/widgets",
    "review": "approved",
    "title": "Fix the widget",
    "updated": 1772531000.0,
    "url": "https://example.test/testorg/widgets/pull/12"
  },
  "review": {"dismissed": false, "held": true, "kind": "approved", "reminders_sent": 0, "since": 1772531000.0}
}
```

The three records (`review`, `ci`, `comments`) are each an object with `kind`, `since` (epoch seconds the alert state began), `reminders_sent` (a count), `dismissed` and `held` (booleans), or null when that dimension has nothing to report. A `kind` that is empty makes the record null. In the sample an approval is `held` because CI is failing. `comments_mark` is the epoch time of the newest acknowledged comment, or null.

### `done.json`, `log.jsonl`, `title.txt`, `summary.txt`, `release-notes.json`

```json
{
  "by": "agent",
  "epoch": 1772532000.0,
  "ts": "2026-03-03T10:00:00+00:00"
}
```

```
{"ts": "2026-03-03T10:00:00+00:00", "text": "Fixed the widget loader."}
```

`title.txt` is `Fix the widget loader` and a newline; `summary.txt` is `One or two sentences.` and a newline.

```json
{
  "ECHO-123": {
    "epoch": 1772532000.0,
    "text": "Widgets now retry once.",
    "written_at": "2026-03-03T10:00:00+00:00"
  }
}
```

`record.md` (the text of `agent-state record`, which must begin with a frontmatter block):

```
---
weight: normal
outcome: shipped
tickets: [ECHO-123]
repos: [testorg/widgets]
prs: []
---
Fixed the widget loader so it retries once.
```

`bin/agent-state` writes this usage text, line for line, on stderr (R-STO-82); the last line has no indentation:

```
usage: agent-state title <key> "<text>" | summary <key> "<text>" | log <key> "<text>" | done <key>
       | record <key> "<text>"|-   ("-" reads the record from stdin)
       | release-note <key> <TICKET> "<one sentence>"
key looks like cc-<session id>; Claude Code shows it in the SessionStart context.
```

### `tracker.log`

```
2026-03-03T10:00:00 agent tracker started: http://127.0.0.1:47823/ (state /Users/ada/.agent-tracker/states)
2026-03-03T10:00:07 poll failed: IsADirectoryError(21, 'Is a directory')
Traceback (most recent call last):
  ...
2026-03-03T10:30:00 stopping
```

Each line starts with the local time without an offset and a space.

### `.procs/<pid>.json`

```json
{
  "pid_start": "Tue Mar  3 09:59:00 2026",
  "title_off": false
}
```

### Shared state files (written by the tracker; behaviour in later stages)

`archived.json`: `{"oc-ses_abc123": 1772532000.0}` (OpenCode session key to the time it was last updated, seconds).

`digest.json`: `{"last_reminded_day": "2026-03-03"}` (written with a two-space indent and a final newline, R-LOG-43).

`epics.json`: `{"ECHO-123": {"at": 1772532000.0, "epic": "ECHO-1", "name": "Widgets"}}` (`epic` and `name` empty when the ticket has no epic).

`release-notes.json` (state dir): `{"notes": {"ECHO-123": {"epoch": 1772532000.0, "session": "cc-0b9c...", "text": "...", "written_at": "..."}}, "prod": {"testorg/widgets": {"ref": "v1.2.3", "set_at": 1772532000.0}}, "titles": {"ECHO-123": {"at": 1772532000.0, "title": "Widget loader"}}}`.

`briefing.json`: `{"attempts": 0, "covers_from": null, "day": "2026-03-03", "error": "", "lines": [], "next_attempt_at": null, "refreshed_at": null, "started_at": null, "status": "skipped", "written_at": null}`.

`standup.json`: `{"attempts": 0, "covers_from": null, "day": "2026-03-03", "error": "", "error_at": null, "jira_error": "", "lines": [], "next_attempt_at": null, "ok_at": null, "refreshed": false, "status": "skipped"}`.

### `holidays.txt`

```
# days the office is closed
2026-12-24
2026-12-31  # year end
```

### `GET /api/health`

```json
{"ok": true, "version": "1.3.0", "app_root": "/Users/ada/.agent-tracker/app", "state_dir": "/Users/ada/.agent-tracker/states"}
```

### `<dir>/now`, `<dir>/poll-count`

`now` holds `1772532000.0` (any number the language reads as a float); `poll-count` holds `17`.

## Edge cases

- Given `AGENT_TRACKER_STATE_DIR=""` and a `local.json` naming a state dir, when a tool runs, then the `local.json` directory is used (R-STO-01).
- Given a `local.json` whose `state_dir` is `"   "`, when a tool runs, then the default directory is used (R-STO-04).
- Given `AGENT_TRACKER_STATE_DIR="   "` (only whitespace), the variable counts as set and resolves to the empty path; what the tracker and tools do then is unspecified. A `~user` prefix (another account's home) is expanded by the operating system's rules and is unspecified.
- Given `config.json` is `{"standup_days": [1],` (truncated), when `bin/standup` runs, then every key has its default (R-STO-37).
- Given `{"poll_seconds": "7"}`, when the tracker starts, then `health.poll_seconds` is 5 (R-STO-39).
- Given `{"pr_watch": 0}`, when the tracker polls, then the PR watcher is on (R-STO-39).
- Given `{"workday": "8-16"}`, when business time is counted, then 09:00 to 17:00 applies (R-STO-45).
- Given `{"workday": "25:99-00:00"}` and a waiting session, then every poll fails and logs `poll failed`, and `/api/health` still answers (R-STO-45, R-STO-49).
- Given `{"port": 1.5}`, `{"port": 70000}` or `{"port": -5}`, then the tracker stops at startup with a traceback and exit status 1 and prints no `cannot bind` line (R-STO-90).
- Given `"workdays": [1, "x"]`, `[]` or `[7]`, then Monday to Friday applies (R-STO-46).
- Given `holidays.txt` contains `not a date` and `2026-13-45`, when polled, then both lines are skipped and the rest still apply (R-STO-48).
- Given the tracker is running and `config.json` is overwritten with `{not json`, when the next poll runs, then every key returns to its default except `port` (R-STO-40, R-STO-41).
- Given `log.jsonl` ends with `{"ts": "...", "text": "par` and no newline, when polled, then nothing is logged until the newline arrives, and `log_offset` stays where it was (R-STO-22).
- Given a `log.jsonl` line `this is not json` followed by a good line, then the good line is logged and `log_offset` ends at the file size (R-STO-23).
- Given a `log.jsonl` line `{"ts": "2026-03-03T10:00:00+00:00", "text": null}`, then the entry's text is `None` (R-STO-23).
- Given `log.jsonl` is replaced by a file shorter than `log_offset`, then nothing is logged until it grows past the offset (R-STO-93).
- Given a done session archived once and a new session with the same key archived later, then the second folder is `<key>.<ms>` (R-STO-21).
- Given a `facts.json` of `[]`, `"x"`, `null` or `{bad`, then the session is not listed (R-STO-33).
- Given `tracker.json` with `"priority": "urgent"` and `"lifecycle": "weird"`, then the dashboard shows `medium` and `active` and the file is rewritten with sixteen keys (R-STO-35).
- Given a PR `last.review` of `weird`, then `pending` (R-STO-36).
- Given `agent-state log cc-missing ...` where no folder exists, then exit 1 and no folder is created (R-STO-28).
- Given the session folder is read-only, when `agent-state title` runs, then it exits non-zero and `title.txt` keeps its old text (R-STO-31).
- Given `AGENT_TRACKER_TEST_DIR/now` holds `soon`, when `agent-state log` runs, then the line is stamped with the real time (R-STO-72).
- Given `AGENT_TRACKER_TEST_DIR/poll-count` holds `abc`, then the next completed poll writes `1` (R-STO-75).
- Given a `POST` with a bad key and no `X-Agent-Tracker` header, then 403, not 400 (R-STO-91).
- Given a poll that raises, then `poll-count` still goes up by one (R-STO-76).
- Given the port is already bound by another program, then the tracker prints `cannot bind` and exits 1 (R-STO-42).
