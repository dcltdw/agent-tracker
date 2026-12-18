# 06. Model features: briefing, standup recap, "Not yet in prod"

<!-- Specifies the three features that call outside tools to summarise the user's work: the morning "Pick up here" briefing
and the "Since last standup" recap (both written by a tool-less `claude` call, the recap with Jira epic lookups through `acli`),
and the "Not yet in prod" release cards (`gh` and `acli`); the two preview commands `bin/briefing` and `bin/standup`.
Tests: conformance/test_06_model_features.py. The config keys of these features are listed in 01-storage.md (R-STO-51 to
R-STO-58, R-STO-67, R-STO-68, R-STO-70, R-STO-71); the work-log block the briefing leaves is R-LOG-22 to R-LOG-26 in
04-worklog.md; notifications are R-ENG-57; business time and the working calendar are R-ENG-81, R-ENG-82 and R-STO-45 to
R-STO-48; the Host, Origin and body checks of a POST are R-STO-91 and R-ENG-61, R-ENG-62; the note an agent writes for a
ticket is R-SES-40 to R-SES-42 in 02-session-inputs.md. How the dashboard draws the three sections and the card, and its
Refresh, Copy and prod-ref controls, is the dashboard stage; this stage specifies the data it is given. -->

## Purpose

Three summaries are made for the user from what the tracker already knows. The morning briefing turns the work log, the
published session records, the open sessions and a few state files the user names into a short "where do I pick up"
list, once on each working day. The standup recap turns the work-log lines and records since the last team standup into a
few plain-words bullets, grouped by the Jira epic of each ticket. The "Not yet in prod" card lists, for a repository the
user names, what has merged to its default branch since the ref production runs. The first two are written by a
`claude` call that has no tools and writes nothing; the tracker checks its output and writes the result.

## Interfaces

### Outside tools

**`claude`** is run for the briefing and for the recap, as the one command of R-MOD-01, with the model input on standard
input and the answer read from standard output (R-MOD-02 to R-MOD-09).

**`acli`** is run as `acli jira workitem view <KEY> --fields summary,parent,issuetype --json`, one ticket per call (R-MOD-33
to R-MOD-35), for the recap's epic lookups and for the card's ticket titles (R-MOD-76). Exit status 0 with one JSON object on
standard output is an answer. Fields read from it: `key`, `fields.summary`, `fields.issuetype.hierarchyLevel`,
`fields.parent.key`, `fields.parent.fields.summary` and `fields.parent.fields.issuetype.hierarchyLevel`; nothing else.

**`gh`** is run for the card as `gh --hostname <gh_host> api <path>` with `<path>` `repos/<owner>/<name>` or
`repos/<owner>/<name>/compare/<ref>...<branch>` (R-MOD-72). It answers with one JSON object on standard output.
The fields read: `default_branch`; `total_commits` and `commits[].commit.message`.

### Files

| Path | Writer | Contract |
|---|---|---|
| `<state dir>/briefing.json` | the tracker | The briefing's state (R-MOD-20 to R-MOD-30; sample in 01-storage.md Formats) |
| `<state dir>/standup.json` | the tracker | The recap's state (R-MOD-51 to R-MOD-60) |
| `<state dir>/epics.json` | the tracker only | The ticket-to-epic cache (R-MOD-36 to R-MOD-42) |
| `<state dir>/release-notes.json` | the tracker only | Merged agent notes, the prod refs, the Jira title cache (R-MOD-70, R-MOD-77, R-MOD-83) |
| `<state dir>/<key>/release-notes.json` | `bin/agent-state release-note` | Read here, never written (R-MOD-77) |
| `<work log dir>/<YYYY-MM>.md`, `<work log dir>/records/<YYYY-MM>/*.md` | the tracker | Read for the model's input (R-MOD-14, R-MOD-15, R-MOD-45); the briefing adds its block to the month file (R-MOD-20) |
| the files named in `briefing_initiatives` | the user | Read for the briefing (R-MOD-16) |
| `<state dir>/tracker.log` | the tracker | The lines quoted in the rules |

### HTTP

- `GET /api/state` members `briefing` (R-MOD-29), `standup` (R-MOD-57) and `release_notes` (R-MOD-78). The rest of the snapshot is
  other stages'.
- `POST /api/briefing/refresh` and `POST /api/standup/refresh` re-run a summary (R-MOD-24 to R-MOD-28, R-MOD-54 to R-MOD-56).
  The body is not read.
- `POST /api/release-notes/prod` with `{"repo": "<owner>/<name>", "ref": "<tag or commit>"}` records the ref production runs
  (R-MOD-70, R-MOD-71).
- The Host, `X-Agent-Tracker` and Origin checks of R-STO-91 apply to all three, in that order and before anything else.

### Commands

- `bin/briefing --show-input | --dry-run` and `bin/standup --show-input | --dry-run` (R-MOD-61 to R-MOD-68).

### Configuration

| Key | Effect here |
|---|---|
| `briefing`, `briefing_time` | R-MOD-19, R-MOD-29 |
| `briefing_model` | The model name passed to `claude` (R-MOD-01) |
| `briefing_timeout_seconds` | R-MOD-06 |
| `briefing_initiatives` | R-MOD-16 |
| `claude_path`, `acli_path` | R-MOD-04, R-MOD-05, R-MOD-41 |
| `prompt_rules` | R-MOD-10 |
| `standup_recap`, `standup_recap_time` | R-MOD-44, R-MOD-57 |
| `standup_days`, `standup_time` | R-MOD-43 |
| `standup_jira_projects` | Which ticket keys are looked up (R-MOD-33, R-MOD-59) and which commit keys make a card line (R-MOD-74) |
| `epic_cache_days` | R-MOD-36, R-MOD-37 |
| `release_notes`, `gh_host`, `gh_poll_seconds` | R-MOD-69, R-MOD-72, R-MOD-73 |
| `workdays`, `federal_holidays`, `holidays.txt` | Which days are working days (R-ENG-82) |

Every key is read again at each tracker poll, and by the two commands when they start.

## Rules

A **tracker poll** is one cycle of the tracker's main loop (R-STO-44). The **clock** is the tracker's clock (R-STO-71); a day
or a time of day is local time (R-STO-83). A **working day** is a day that is a working day under R-ENG-82. A **run** is
one start of the briefing or of the recap by the tracker, the **morning run** being the scheduled briefing and the
**scheduled run** the scheduled recap. A run happens on a worker thread: the polls go on while it is out, and the dashboard
is told it is `running`. The release-note comparison is the exception: it runs inside the poll that makes it (R-MOD-82).

### Calling the model

- **R-MOD-01** Each model call is the single command `<claude> -p --model <briefing_model> --tools "" --strict-mcp-config --no-session-persistence`, that is these arguments after the program: `-p`, `--model`, the value of `briefing_model` (default `claude-opus-5-5`), `--tools`, an empty argument, `--strict-mcp-config`, `--no-session-persistence`; the briefing and the recap use the same command, and no other argument is ever added (in particular not `--bare`).
- **R-MOD-02** The model's input (R-MOD-12, R-MOD-48) is the whole of the call's standard input, UTF-8, and the call's answer is what it writes to standard output. A call that exits 0 is a success whatever it writes to standard error; a call that exits with another status is a failure whatever it wrote to standard output (R-MOD-07).
- **R-MOD-03** The call's environment is the tracker's own plus `AGENT_TRACKER_IGNORE=1` and with the directory of the `claude` program put in front of `PATH` (`<directory>:<the old PATH>`; an unset or empty `PATH` counts as `/usr/bin:/bin`); its working directory is the user's home folder (`$HOME`).
- **R-MOD-04** With `claude_path` empty the program is the first executable regular file named `claude` in `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin`, in that order (`~` is `$HOME`); `PATH` is not searched. With `claude_path` set it is that file only (a leading `~` is `$HOME`), whatever the other places hold (R-STO-52).
- **R-MOD-05** When no usable `claude` program is found (R-MOD-04), no process is started and the call fails with the error `claude not found (set claude_path in config.json)`.
- **R-MOD-06** A call that has not finished after `briefing_timeout_seconds` seconds (default 300; real time, not the test clock) is stopped and fails with the error `timed out after <n>s`, `<n>` being that number with any fraction cut off (`2.9` gives `2s`); a timeout of 0 or less is not specified. The call is not run again within the same attempt (R-MOD-09).
- **R-MOD-07** A call that exits with status `<n>` other than 0 fails with the error `claude exited <n>`; when its standard error holds text, `tracker.log` gets a line `briefing: claude exited <n>: <text>` (`standup briefing: ...` for the recap), the text being the standard error with surrounding whitespace removed and cut to its first 300 characters. The failed call is not run again within the same attempt.
- **R-MOD-08** A call that fails in any way other than a timeout or an exit status fails with the error `could not run claude`: the program cannot be started (the file is executable but is not a program the system can run), or it writes output that is not valid UTF-8. `tracker.log` gets a line starting `briefing: could not run claude: ` (`standup briefing: ...` for the recap) followed by a description of the failure, cut to 300 characters; its wording is not specified.
- **R-MOD-09** When a call succeeds but its output fails the checks of R-MOD-18 (briefing) or R-MOD-49 (recap), the same input is sent once more; each rejection adds a line `briefing output rejected (try <n>): <errors>` to `tracker.log` (`standup briefing output rejected ...` for the recap), `<n>` being 1 or 2 and `<errors>` the errors of the check joined by `; `. When the second output is also rejected the attempt fails with the error `output failed validation twice: <first error of the second output>`. A call that fails (R-MOD-05 to R-MOD-08) is never repeated within its attempt.
- **R-MOD-10** Each entry of `prompt_rules` (R-STO-56), in order, is added as a line `- <rule>` and a newline directly after the prompt's last line, with no blank line between, in the briefing's and the recap's input alike; with no rules nothing is added.

### The briefing's input

- **R-MOD-11** The briefing's input begins with the prompt of "The briefing prompt" in Formats, word for word.
- **R-MOD-12** After the prompt (and its rules), a blank line, and the sections of "The briefing's input layout" in Formats, in this order and with exactly these headings: `WINDOW: <start> to <end>` (R-MOD-13); a blank line; `INITIATIVES (priority order):` (R-MOD-16); a blank line; `OPEN SESSIONS:` (R-MOD-17); a blank line; `WORK-LOG ENTRIES IN THE WINDOW:` (R-MOD-14), then `(none)` when there are none; a blank line; `SESSION RECORDS UPDATED IN THE WINDOW:` (R-MOD-15), then `(none)` when there are none; and then, for every initiative whose file exists, a blank line, `===== STATE FILE: <name> (<path>) =====` and the file's text (R-MOD-16). The input ends with a newline. A time in the input is written `YYYY-MM-DD HH:MM`.
- **R-MOD-13** The window ends at the clock when the run starts. It starts at `started_at` of `briefing.json` (the start of the last successful morning run) when that is set; otherwise at the midnight that starts the latest working day before today, which for the first run on a Tuesday is the Monday's midnight and on a Monday the Friday's; when none of the 30 days before today is a working day it is the midnight 31 days before today.
- **R-MOD-14** The work-log lines in the window are the timed bullets (R-LOG-10) under day headings (R-LOG-04) of the month files `<YYYY-MM>.md` for each month from the window's start to its end, whose time on that heading's date is after the window's start and not after its end; each is written as its date, a space and the bullet's text exactly as it stands in the file after the leading `- `, trailing whitespace included (a hand-written bullet `- 09:21 note` with no ` · ` becomes `2026-03-02 09:21 note`; the bullets this tracker writes read `<date> <HH:MM> · <body>`), in the order they are in the files, month by month. A bullet before any day heading, and a bullet whose time is not a real time (`25:00`), is left out. A month with no file adds nothing.
- **R-MOD-15** The records in the window are the files ending `.md` in `<work log dir>/records/<YYYY-MM>/` for each month from 31 days before the window's start to its end, in month order and file-name order, that begin with a line `---` and have a closing line `---` and in that front matter a line `updated: YYYY-MM-DD HH:MM` whose time is after the window's start and not after its end (the month, day, hour and minute may each be written with one digit, `2026-3-2 8:0`, and one or more spaces may separate the date from the time; seconds, words and other forms are not a time; the text is shown as it is written; a time exactly at the window's end is in the window, one exactly at its start is not). Each is written `### <title> (<outcome>, updated <updated>)`, a line break and the text after the closing line with surrounding whitespace removed; `<title>` is the front matter's `title` and the file name when there is none, and `<outcome>` is its `outcome` and `?` when there is none. A file that has no such front matter, or whose `updated` is missing or not of that form, is left out. A front-matter line without a `:` is ignored; the key and value are split at the first `:` and trimmed.
- **R-MOD-16** `INITIATIVES (priority order):` lists the entries of `briefing_initiatives` (R-STO-57) in their order, one line each: `<n>. <name> (state file <path>, last changed <time>)` with the file's modification time, followed by ` [truncated]` when its text is longer than 60000 characters; `<n>. <name>: state file <path> is missing` when the file cannot be found; and the one line `(none listed)` when there are no entries. The text under `===== STATE FILE ... =====` is the file's text as it is read, cut to its first 60000 characters, not trimmed. A path that is a folder counts as a file with no text.
- **R-MOD-17** `OPEN SESSIONS:` lists, when the tracker runs the briefing, each session the tracker holds whose lifecycle is not `done` (flagged sessions included; a session that has no observed facts yet and an archived one are not listed) as `- [<priority>] <title>: <summary>`, `[<priority>, parked]` for a parked one, and `(no summary)` when the summary is empty; titles are those of R-ENG-50 and summaries those of R-ENG-89. They are ordered with unparked before parked, then high, medium, low, then by title (code point order). With none the section holds the line `(none)`. (`bin/briefing` builds this section differently: R-MOD-64.)
- **R-MOD-18** The briefing's output is checked as follows. Its text is stripped at both ends and split into lines; lines that are empty after stripping are dropped, the others have trailing whitespace removed. The errors are, in this order, those that apply: `empty output` (no line left); for each line, `line does not start with '- ': '<the first 60 characters>'` when it does not begin with `- `, else `line looks like a timed work-log entry: '<the first 60 characters>'` when it is a timed bullet (R-LOG-10); `<n> lines (max 10)` when there are more than 10 lines; `<n> characters (max 1500)` when the lines joined by single newlines are longer than 1500 characters. (Quoted text is wrapped in single quotes, or in double quotes when the text holds a single quote and no double quote; how backslashes and unprintable characters inside it are shown is unspecified.) With any error the output is rejected; otherwise the lines are the briefing.

### The morning run

- **R-MOD-19** With `briefing` true, a morning run starts at the first tracker poll at which the clock's day is a working day, its local time is at or after `briefing_time` (R-STO-51), and the day has not had its morning run yet: so once a day, at any later poll of the day when the tracker was not running at that time, and never on a weekend, a holiday or on a day off. At most one briefing run is out at a time. With `briefing` false no run starts and nothing is read for it.
- **R-MOD-20** A morning run that succeeds sets `briefing.json` to `status` `ok`, `error` empty, `lines` the briefing, `day` today, `started_at` the clock at the start of the run, `covers_from` the window's start, `written_at` the clock when the run finished and `next_attempt_at` null; and puts a block at the top of the day's work-log section as R-LOG-22 to R-LOG-26 say, with the heading time the local time of the run's start. The same snapshot members show it (R-MOD-29).
- **R-MOD-21** A morning run whose window holds no work-log line and no initiative file changed in it (a file whose modification time is after the window's start and not after its end) makes no call: it sets `status` `skipped` and `error` empty, keeps the last `lines`, `started_at`, `covers_from` and `written_at`, writes nothing to the work log, and counts as the day's run. Records alone do not make a window busy. The next window therefore still starts at the last successful run.
- **R-MOD-22** A morning run that fails (R-MOD-05 to R-MOD-09, R-MOD-31) counts as an attempt (`attempts` is raised at its start). When it is the day's first or second attempt the state becomes `retry` with `error` the failure and `next_attempt_at` the clock when the run finished plus 1800 seconds, and a new run starts at the first tracker poll at which the clock has reached that time. When it is the third the state becomes `failed`, no more runs start that day, and one notification is sent with the title `⚠️ Briefing failed`, the failure as its body and no sound (R-ENG-57). Failed attempts change neither `lines` nor `started_at`. A failed briefing writes no `tracker.log` line other than those of R-MOD-07 to R-MOD-09.
- **R-MOD-23** The first morning run of a working day sets `attempts` to 0 and clears `error` before it counts, so a day that ended `failed` does not hold the next day back; `day` becomes that day.
- **R-MOD-24** `POST /api/briefing/refresh` answers 202 `{"ok": true}` and starts a run that is not counted as an attempt. While the briefing is switched off (`briefing` false) it answers 404 `{"error": "the briefing is turned off"}`, and while a run is out 409 `{"error": "a briefing is already being written"}`; neither changes anything.
- **R-MOD-25** A Refresh on a day whose briefing is already written (`written_at` is on the clock's day) re-runs the call with the window from `covers_from` to now and, when it succeeds, replaces `lines` and sets `refreshed_at` to the clock when it finished and `status` `ok`, `error` empty; it does not touch the work log, `started_at`, `covers_from` or `written_at`, makes the call even when the window holds nothing new, and does not change `attempts` or `day`. When it fails, `lines` stay, `error` is the failure and `status` is what it was before; no notification is sent and no retry follows.
- **R-MOD-26** A Refresh on a day on which no briefing has been written yet is the day's morning run, not counted as an attempt, even before `briefing_time`: when `day` is not yet today it sets it to today and resets `attempts` and `error` (as R-MOD-23 says), it makes the call whatever the window holds (R-MOD-21 does not apply), and on success writes the work-log block (heading time the local time of the click), `started_at`, `covers_from` and `written_at`; the day's scheduled morning run then does not run again.
- **R-MOD-27** A Refresh that is that morning run and fails sets `error` to the failure and `status` to `retry`, or `failed` when `attempts` has reached 3, with `next_attempt_at` the clock; it sends no notification and does not use up an attempt. Before `briefing_time` the scheduled morning run still starts at that time and counts its own attempt. After `briefing_time` the retry is due at the next tracker poll, but starts only on a working day as every morning run does (R-MOD-19), and is a counted attempt (R-MOD-22), so a failed Refresh also reopens a day whose morning run was `skipped` (R-MOD-21), and a run that fails again can bring the day to `failed`.
- **R-MOD-28** A `briefing.json` whose `status` is `running` when the tracker starts (the tracker stopped during a run) is treated as one failed attempt of that run: `error` is `the tracker restarted during a run`, `status` is `retry` with `next_attempt_at` the clock plus 1800 seconds, or `failed` with one notification as R-MOD-22 says when `attempts` is already 3 or more.
- **R-MOD-29** `briefing` in `GET /api/state` is an object with exactly these members: `enabled` (`briefing` is true), `day`, `lines`, `status` (`""`, `ok`, `running`, `retry`, `failed` or `skipped`), `error`, `written_at`, `refreshed_at` (epoch seconds or null) and `running` (a run is out). While a run is out `status` is `running` in the snapshot and in `briefing.json`.
- **R-MOD-30** `briefing.json` is read at start-up leniently: a file that is not a JSON object is as no file, unknown members are ignored, a `status` that is not one of the six values becomes `""`, `lines` that is not a list of texts becomes empty, and `attempts` that is not a whole number (a boolean is not) becomes 0; the other members are not checked.
- **R-MOD-31** A run whose gathering of input fails (a work-log month file, a record or an initiative file that is not valid UTF-8, R-LOG-14) fails the attempt with the error `briefing failed: ` followed by a description of the error that starts with the error's class name (`UnicodeDecodeError` for invalid UTF-8); the model is not called. `bin/briefing` and `bin/standup` do not catch it: they stop with exit status 1 and an error trace on standard error, printing nothing on standard output. Quirk.

### Requests

- **R-MOD-32** `POST /api/briefing/refresh`, `POST /api/standup/refresh` and `POST /api/release-notes/prod` check the `Host`, `X-Agent-Tracker` and `Origin` headers as R-STO-91 says, before anything else: a bad one answers 403 and changes nothing, whatever the state of the feature (a refresh of a switched-off briefing with a bad header is 403, not 404).

### Ticket-to-epic lookup

- **R-MOD-33** The ticket keys of a text are the words of the form `<PROJECT>-<number>` (a capital letter, one or more capitals or digits, a hyphen, digits, with no letter, digit or `_` of any alphabet directly before or after: the word boundaries of a regular expression over Unicode text), whose project is in `standup_jira_projects`, each once, in the order first seen; `ECHO-207/209` holds one key and `SHA-256` none unless `SHA` is configured.
- **R-MOD-34** Each key is looked up with the `acli` command of Interfaces, run with `acli`'s own directory put first on `PATH` (`<directory>:<the old PATH>`, an unset or empty `PATH` counting as `/usr/bin:/bin`), in the user's home folder, and stopped after 20 seconds (a failure, R-MOD-39).
- **R-MOD-35** The answer is read as follows. When the issue's `hierarchyLevel` is 1 it is an epic: the key is its own epic, named by its `summary` (the key when the summary is empty). Else when its `parent` is an issue of level 1 the parent is the epic, named by the parent's `summary` (its key when empty). The epic's key is the `key` of the answer that holds it, not the key asked for. Else when its level is -1 (a subtask) and it has a parent, the answer for the parent is used, looked up (and cached) as a ticket of its own but, if the parent is itself a subtask, giving no epic. Anything else is "no epic". An answer that is not one JSON object is a failure (R-MOD-39).
- **R-MOD-36** Answers are kept in `<state dir>/epics.json` (Formats), written by the tracker only, as `{"<KEY>": {"at": <clock>, "epic": "<epic key>", "name": "<name>"}}` with empty `epic` and `name` for "no epic". An answer with an epic is used again for `epic_cache_days` days (86400 seconds each; a negative number counts as 0, which asks again every time for an answer with an epic, while an answer without an epic is still kept one day) after its `at`, and one without an epic for one day, measured on the clock (R-STO-71): at exactly that age it is asked again. A cache entry of another shape is ignored; an entry with an epic and no name gives the epic's key as the name.
- **R-MOD-37** `epic_cache_days` defaults to 7.
- **R-MOD-38** An `acli` answer that exits non-zero and whose standard error followed by a space and its standard output, with every whitespace run made one space and cut to its first 200 characters, says `Issue does not exist`, `Issue not found` or `workitem not found` (any capitals, one optional space or none in `work item`) is "no epic" for that key, kept in the cache, and does not count as a failure.
- **R-MOD-39** Any other `acli` problem (a non-zero exit, output that is not JSON or not an object, a timeout, a program that cannot run) is a failure for that key: the key gets no epic, nothing is kept for it, the lookup's error becomes `Jira lookup failed for <KEY>: <reason>` (the last one, when several; reasons are `acli exit <n>: <the output with whitespace runs made single spaces, cut to 200 characters>`, `acli output was not JSON`, `acli output was not an object`, `acli failed to run: <description>`) and `tracker.log` gets `epic lookup: <that error>` for each failed key (the errors `acli not found ...` and `stopped after 80 Jira lookups` write no line). After three failures in a row no more calls are made in that lookup (keys not yet answered get no epic); a success or a not-found resets the count.
- **R-MOD-40** A lookup makes at most 80 `acli` calls; the keys not answered by then get no epic and the error is `stopped after 80 Jira lookups` unless a failure already set one.
- **R-MOD-41** When no `acli` is found (`acli_path` empty and none in `~/.local/bin`, `/opt/homebrew/bin` or `/usr/local/bin`, in that order; or `acli_path` set to a file that is missing or not executable) no call is made, every key not answered from the cache gets no epic, and the error is `acli not found (set acli_path in config.json)`.
- **R-MOD-42** The tracker's lookups write `epics.json` when an answer was added; `bin/standup` reads the file and never writes it.

### The standup recap's input

- **R-MOD-43** The last standup before a moment is the latest time not after it of the form `<standup_time>` on a day whose weekday is in `standup_days` (0 Monday to 6 Sunday, default `[0, 1, 3]`) and that is a working day, so a standup on a holiday is skipped; looking at the day itself and the 59 days before it, and when there is none the time `standup_time` seven days before that moment's day. `standup_time` is read as R-STO-54 says. The recap covers from the last standup before the run's start to the run's start; the standup's own time counts as having started (at 11:00 sharp the last standup is today's).
- **R-MOD-44** With `standup_recap` true, the scheduled run starts at the first tracker poll at which the clock's day is a working day, its time is at or after `standup_recap_time` (default `10:45`) and the day has not had its scheduled run yet (R-MOD-19 says the same for the briefing). At most one run is out at a time. The recap is not written to the work log.
- **R-MOD-45** The recap's items are, in this order, the work-log lines in the window as R-MOD-14 reads them, then the records in the window as R-MOD-15 reads them. A line whose text after its first ` · ` ends with `: Finished.` or begins with `Finished: ` is left out (this is checked before anything is cut, so `Tracker: Finished. (record: x)` is kept); in the others everything from the first `(record: ` (and the whitespace before it) to the end of the line is cut. A record is written `[record: <title>, <outcome>, updated <updated>]`, a line break and its text, cut after 1500 characters with trailing whitespace removed and ` [truncated]` added when longer (`<outcome>` is `?` when there is none). The ticket keys of a line are those of its text (R-MOD-33); those of a record are those of its front matter's `tickets` value, then its title.
- **R-MOD-46** An item belongs to the epic of the first of its keys that has one; the items of an epic keep their order and the epics are ordered by key, project first and the number as a number (`ECHO-1000` after `ECHO-999`); items are grouped by the epic's key (one key with two different names is not specified). Items with no key, or none with an epic, go under "no epic".
- **R-MOD-47** The recap's input begins with the prompt of "The standup prompt" in Formats, word for word.
- **R-MOD-48** After the prompt (and its rules), a blank line, then the lines `LAST STANDUP: <weekday abbreviation> <YYYY-MM-DD> <HH:MM>` and `WINDOW: <start> to <end>`; a blank line; `EPICS (in this order):` and one line `<n>. <epic name>` for each epic, or `(none)`; when the epic lookup was incomplete (R-MOD-58), a blank line and `NOTE: the epic lookup was incomplete (<error>), so some epic work may sit under NO EPIC.`; then, for each epic in that order, a blank line, `===== EPIC: <epic name> =====` and its items, one after another; and finally a blank line, `===== NO EPIC =====` and the other items, or `(none)`. The input ends with a newline. Epic keys are not shown.
- **R-MOD-49** The recap's output is checked as follows (lines, and quoted text, as in R-MOD-18). The errors, in this order, are: `empty output`; then, line by line in order and for each line in this order, `line looks like a timed work-log entry: '<the first 60 characters>'` when it is a timed bullet (R-LOG-10), else `line is not '- **Name:** text': '<the first 60 characters>'` when it does not match `- **<name without *>:** <a character that is not whitespace>`; then `line has a ticket key: '<...>'` when it holds a word made of a capital letter, one or more capitals or digits, a hyphen and digits (a key of any project, listed or not, with the word boundaries of R-MOD-33), `line has a #number: '<...>'` when it holds a `#number`, and `line has a link: '<...>'` when it holds `http://` or `https://`; after the last line, `<n> lines (max 12)` and `<n> characters (max 2000)`. A `#number` is a `#` and digits that are not directly after a letter, a digit, `_` or `&` and not directly followed by a letter, a digit or `_`. With any error the output is rejected.
- **R-MOD-50** After the check, the line of each epic whose name is written exactly as the epic's name (`- **<epic name>:** ...`) begins `- **<number>: <epic name>:** ...`, `<number>` being the epic key's digits after its last hyphen; a line that names a theme, or an epic with different words, is left as it is (two epics with the same name are not specified). The numbered lines are what is stored and shown. Quirk: an epic whose summary is empty is named by its key, and a line that names it fails the ticket-key check of R-MOD-49, so such an epic can never be written about in an accepted recap.

### The scheduled recap

- **R-MOD-51** A scheduled run that succeeds sets `standup.json` to `status` `ok`, `lines` the numbered recap (R-MOD-50), `error` empty, `error_at` null, `jira_error` the lookup's error (R-MOD-58), `covers_from` the last standup's time, `ok_at` the clock when the run finished, `refreshed` false, `day` today and `next_attempt_at` null; the work log is not changed.
- **R-MOD-52** A run whose window holds no item (R-MOD-45) makes no call and no lookup: it sets `status` `skipped`, `lines` empty, `error` empty, `jira_error` empty, `covers_from` and `ok_at` as a success does, and counts as the day's scheduled run. A Refresh with no item sets the same members and `refreshed` true but does not count as the day's run: it changes neither `day` nor `attempts`, so the scheduled run still starts later that day.
- **R-MOD-53** A scheduled run that fails (R-MOD-05 to R-MOD-09) counts as an attempt (`attempts` is raised at its start; a new day sets it to 0 first). Before the second attempt of the day the state is `retry` with `error` the failure, `error_at` the clock and `next_attempt_at` that clock plus 300 seconds, and a new run starts at the first tracker poll at which the clock has reached it; after the second it is `failed`, no more runs start that day and one notification is sent with the title `⚠️ Standup recap failed`, the failure as its body and no sound. `tracker.log` gets a line `standup: <failure>` (also for a failed Refresh). A run whose gathering of input fails (an invalid UTF-8 file, as R-MOD-31) fails with the error `standup recap failed: ` followed by a description of the error that starts with its name. The previous `lines` are kept by a failed attempt.
- **R-MOD-54** `POST /api/standup/refresh` answers 202 `{"ok": true}` and starts a run that is not counted as an attempt. While `standup_recap` is false it answers 404 `{"error": "the standup recap is turned off"}`, and while a run is out 409 `{"error": "a standup recap is already being written"}`.
- **R-MOD-55** A Refresh covers from the last standup before the click, so one after that day's standup time covers from that standup. When it succeeds it replaces `lines` as a scheduled run does, with `refreshed` true, and does not change `day`, `attempts` or `next_attempt_at`. When it fails, `lines` and `status` stay, `error` is the failure and `error_at` the clock, and no notification or retry follows. A successful Refresh sets `status` `ok` (`skipped` when the window holds no item), so a pending retry of that day (R-MOD-53) ends with it and a `failed` day becomes `ok`; `next_attempt_at` is left as it was. A Refresh before `standup_recap_time` leaves the scheduled run still due.
- **R-MOD-56** A `standup.json` whose `status` is `running` when the tracker starts is treated as one failed attempt, as R-MOD-28 says, with the error `the tracker restarted during a run`, a retry 300 seconds later or, when `attempts` is already 2 or more, `failed` with the notification of R-MOD-53.
- **R-MOD-57** `standup` in `GET /api/state` is an object with exactly these members: `enabled` (`standup_recap` is true), `lines`, `status` (as R-MOD-29), `error` (`standup.json`'s `error` when its `error_at` is on the clock's day, else `""`), `jira_error`, `covers_from`, `ok_at`, `refreshed`, `running`, `fresh` (`ok_at` is on the clock's day), `business_day` (the clock's day is a working day) and `recap_time` (`standup_recap_time` as `HH:MM`, R-STO-53).
- **R-MOD-58** The epic lookup of a run is made for all keys of the items at once (R-MOD-33, R-MOD-34), in the order the keys are first seen over the items in the order of R-MOD-45 (which decides which keys the 80-call limit and the stop after three failures leave unanswered), and its error text, `""` when every key was answered, is kept as `jira_error` and shown in the `NOTE` line of R-MOD-48. The recap is made even when the lookup is incomplete: the keys with no answer sit under "no epic".
- **R-MOD-59** With no ticket key among the items (including when `standup_jira_projects` is empty) no lookup is made, `acli` is not looked for and `jira_error` is empty.
- **R-MOD-60** `standup.json` is read at start-up as R-MOD-30 says for `briefing.json`, and a `refreshed` that is not a boolean becomes false.

### The two preview commands

- **R-MOD-61** `bin/briefing` and `bin/standup` take exactly one argument, `--show-input` or `--dry-run`. Anything else (none, another word, two arguments) prints `usage: briefing --show-input | --dry-run` or `usage: standup --show-input | --dry-run` on standard error, nothing on standard output, and exits 2, before anything is read.
- **R-MOD-62** `bin/briefing --show-input` prints the input a morning run would send now (R-MOD-11 to R-MOD-16, R-MOD-10) with the window ending at the clock and starting as R-MOD-13 says (from the `started_at` in `briefing.json` when it has one), exits 0, makes no model call and writes nothing (no `briefing.json`, no work-log change). It does not need the briefing to be switched on.
- **R-MOD-63** `bin/briefing --dry-run` sends that input in one attempt (R-MOD-09) and prints the briefing, its lines each followed by a newline, exiting 0, still writing nothing. When the attempt fails it prints `briefing failed: <error>` on standard error, and nothing on standard output, and exits 1; each log line `tracker.log` would get (R-MOD-07 to R-MOD-09, without the `standup ` prefix) is printed on standard error, whether or not the attempt fails (a rejected first try shows even when the second succeeds).
- **R-MOD-64** The `OPEN SESSIONS:` section of `bin/briefing` comes from `GET /api/state` of the tracker on `127.0.0.1:<port>` (`port` of `config.json`, R-STO-90), asked with a timeout of 2 seconds: every session whose `section` is not `done`, in the order the snapshot lists them (R-ENG-02), as R-MOD-17 writes them with `parked` the row's `parked`; and `(none)` when the connection fails, times out or the body is not JSON. Quirk: a body that is JSON but not an object (`[]`, `5`, `"x"`, `null`) makes the command stop with exit status 1 and an error trace; an object with no `sessions` member (`{}`) gives `(none)`.
- **R-MOD-65** `bin/standup --show-input` finds the window as R-MOD-43 and R-MOD-45 say for now, makes the epic lookups (with the cache as it is: R-MOD-42), prints the input of R-MOD-48 and exits 0, making no model call; for each key whose lookup failed (R-MOD-39) one line `epic lookup: <error>` is printed on standard error (the other two errors of R-MOD-40 and R-MOD-41 appear only in the `NOTE` line). It does not need `standup_recap` to be on.
- **R-MOD-66** `bin/standup --dry-run` does the same, sends the input in one attempt checked as R-MOD-49 and prints the numbered recap (R-MOD-50), lines each followed by a newline, and exits 0. When the attempt fails it prints `standup recap failed: <error>` on standard error, nothing on standard output, and exits 1; the rejection and `claude` log lines are printed on standard error as `briefing: ...` and `briefing output rejected ...` (R-MOD-07, R-MOD-09).
- **R-MOD-67** When the window holds no item, both modes of `bin/standup` print `Nothing logged since <weekday abbreviation> <YYYY-MM-DD> <HH:MM>.` (the time of the last standup) on standard output and exit 0, without any lookup or model call.
- **R-MOD-68** Neither command creates or changes any file in the state directory or the work-log directory (`epics.json`, `standup.json`, `briefing.json` and the month files stay as they were). Both find the state and work-log directories as the tracker does (R-STO-01 to R-STO-03), and use the clock of R-STO-71 and `holidays.txt`.

### "Not yet in prod"

- **R-MOD-69** `release_notes` (R-STO-58) lists the repositories that get a card; `release_notes` in `GET /api/state` has one card per entry, in order, and is `[]` when none are listed, in which case `gh` is never asked. A repository that has no prod ref set (R-MOD-70) has a card with no data and causes no `gh` call.
- **R-MOD-70** `POST /api/release-notes/prod` with `{"repo": "<owner>/<name>", "ref": "<ref>"}` for a listed repository answers 200 `{"ok": true}`, stores the ref with whitespace removed at both ends and `set_at` the clock in `<state dir>/release-notes.json` under `prod`, forgets what was known about that repository (its card shows `loaded` false, `error` empty and `checked_at` null until the new comparison is made; posting the ref it already has does the same) and makes the next tracker poll compare it at once. The ref survives a restart.
- **R-MOD-71** The request answers 400 `{"error": "repo and ref must be strings"}` when either is not text; 404 `{"error": "<repo> is not in release_notes"}` for a repository that is not listed; and, for a ref that after trimming is empty, longer than 100 characters, holds any character other than letters, digits and `. _ / -`, holds `..` or `//`, begins with `/` or `-` or ends with `/`, 400 with the error `the ref is empty`, `the ref is longer than 100 characters` or `the ref may hold only letters, digits and . _ / -`. The body checks of R-ENG-61 and R-ENG-62 apply first; the Host, header and Origin checks come before them (R-STO-91).
- **R-MOD-72** For each listed repository that has a ref, the tracker runs `gh --hostname <gh_host> api repos/<owner>/<name>` once (the default branch is then remembered until the tracker restarts) and `gh --hostname <gh_host> api repos/<owner>/<name>/compare/<ref>...<branch>` at each comparison, `<ref>` and `<branch>` written with every character other than letters, digits, `.`, `_`, `-` and `~` as `%XX` (`/` as `%2F`). `gh` is run by that name, found on the tracker's own `PATH` (no directory is put in front of it); there is no setting for its path. The default branch is kept per repository, whatever `gh_host` is.
- **R-MOD-73** The comparison is made at the first tracker poll after the ref is set, and then at each tracker poll at which `gh_poll_seconds` (default 120) have passed on the clock since the last one was due, for every repository with a ref together. Failures do not delay the next comparison.
- **R-MOD-74** Of the compare answer's commits (oldest first), the tickets are read from the first line of each message: the first key (R-MOD-33, `standup_jira_projects`) in it makes the commit part of that ticket's line, and a commit with no key is counted as a maintenance update. The ticket lines are listed newest first, by each ticket's newest commit; a ticket's `subject` is that commit's first line with a trailing `(#<number>)` (and the whitespace around it) removed and then one leading `[KEY]`, `[KEY]:` or `KEY:` (any key of the form of R-MOD-33, listed or not, with optional whitespace around the colon and after the prefix) removed; when nothing is left it is the whole first line. So `ECHO-3 Add cache` (no colon) stays as it is, `[ECHO-3][ECHO-4] x` becomes `[ECHO-4] x` and `OTHER-1: ECHO-13 thing` becomes `ECHO-13 thing`. A ticket is `reverted` when any of its commits begins `Revert "`. `truncated` is true when `total_commits` is a JSON integer (a number written with a fraction, such as `4.0`, is not) larger than the number of commits listed. A `commits` that is missing or not a list is an empty list; a commit entry that is not an object, or whose message is missing, null or empty, counts as one maintenance update; a message that is neither text nor null (a number, say) is not handled and makes the comparison fail.
- **R-MOD-75** A ticket's title on the card is its Jira title (R-MOD-76) when known and not empty, else its `subject`.
- **R-MOD-76** The titles of the tickets that have none fresh are looked up with the `acli` command of Interfaces, the newest tickets first, at most 10 a poll and while less than 5 seconds of the clock have gone since the first; a title found is kept in `release-notes.json` under `titles` with `at` the clock and is not asked for again while the clock is less than 86400 seconds after its `at` (at exactly 86400 it is asked again). A ticket whose lookup fails, or whose summary is empty, is stamped the same way with the title it had (or none), so it is asked again only after 86400 seconds, and a failed lookup adds `release notes: no Jira title for <KEY>: <reason>` to `tracker.log`; the tickets not reached are asked for at the next comparison. With no `acli` found (R-MOD-41) no lookup is made.
- **R-MOD-77** The tracker merges the notes agents wrote (`<state dir>/<key>/release-notes.json` of every session, R-SES-42), at every poll, into `release-notes.json` under `notes`: for each ticket the note with the larger `epoch` wins (the stored one on a tie), stored as `{"text": <trimmed>, "written_at": <text, empty when missing>, "epoch": <the number with a fraction part, `5` stored as `5.0`>, "session": "<key>"}`; a stored note whose `epoch` is not a finite number is replaced by any valid note. A note that R-SES-40 would refuse, one whose `epoch` is not a finite number (a boolean is not), and one that is not an object with a text `text`, is skipped and the others are still merged. Notes stay after their session's folder is archived. A session's file is read again when its modification time has changed.
- **R-MOD-78** A card is an object with exactly these members: `repo`; `name` (the part after the last `/`); `ref` (`""` before one is set); `set_at`; `checked_at` (the clock when the last successful comparison was applied, null before); `error` (`""` or the last failure); `branch` (the default branch, `""` before the first success); `loaded` (a comparison has succeeded for this ref); `tickets`, a list of `{"key", "title", "note", "reverted"}` in the order of R-MOD-74 (`note` the text of that ticket's merged note, `""` when none); `maintenance` (a count); `truncated`; and `copy` (R-MOD-79; `""` while not loaded).
- **R-MOD-79** `copy` is plain text: when there are no tickets and no maintenance updates, `<name>: prod (<ref>) is up to date with <branch>`; otherwise the first line `<name>: not yet in prod (prod at <ref>)`, then for each ticket a line `<key>  <title>` (two spaces) with `: <note>` added when it has a note, then `+ <n> maintenance updates` (`update` for 1) when the count is above 0, then `(older commits not listed)` when `truncated`; the lines are joined by newlines with none at the end.
- **R-MOD-80** A comparison that fails keeps the last good result of that ref on the card and sets `error`; the next success clears it. A call fails as not found only when its exit status is not 0 and the text `HTTP 404` is within the first 200 characters of its standard error followed by a space and its standard output (whitespace runs made one space). The errors are `repo <owner>/<name> not found` (HTTP 404 on the repository), `ref <ref> not found in <owner>/<name>` (HTTP 404 on the comparison), `GitHub gave no default branch for <owner>/<name>`, `gh api: exit <n>: <that same text>` for another failure, `gh api: output was not JSON`, `gh api: output was not an object`, and `gh failed to run: <description>` when `gh` cannot run (R-MOD-82). The default branch is asked for again at the next comparison after a failure to learn it.
- **R-MOD-81** An answer that arrives after the ref of its repository was changed is dropped and the card stays unloaded until the next comparison.
- **R-MOD-82** A `gh` call that has not finished after 30 seconds (real time) is stopped and counts as `gh failed to run`; HTTP requests are answered in the meantime, but the poll that made the call does not finish until its `gh` calls (and the title lookups of R-MOD-76) end, so the rest of that poll's work waits (up to 30 seconds for each call).
- **R-MOD-83** `release-notes.json` is `{"notes": {...}, "prod": {...}, "titles": {...}}` (sample in 01-storage.md Formats), is written by the tracker when notes, a ref or titles change, and is read at start-up (a file that is not an object, or members of another type, count as empty).

### Faults

- **R-MOD-84** Quirk. When the work-log block cannot be written after a good briefing (for example the work-log folder is not writable), the run ends in the dashboard as `ok` with the new `lines`, but `briefing.json` keeps `status` `running` (the state is not saved), `tracker.log` gets a line starting `briefing commit failed: ` and no retry follows; when the tracker is started again R-MOD-28 treats the file as a run cut short. A failure of the tracker's other checks and writes for these features is logged as a line `<step> failed: <description>` (for example `epic cache write failed: ...`) and the poll goes on; those lines are not otherwise specified.

## Formats

### The briefing prompt

```
You write the user's morning "Pick up here" briefing for their agent sessions. It answers "what needs
doing today, and where do I pick up", not "what did we do yesterday".

Write only these bullets, with nothing before or after them:
- One bullet per initiative listed under INITIATIVES, in the order given (it is the user's priority order):
  "- **<initiative name>:** <the next action, and who holds it: the user, or an open session named by its title>".
  Mention past work only where it changes that next action.
- Then one bullet: "- **Waiting on others:** <who or what, briefly>", or "- **Waiting on others:** Nothing."
- If no initiatives are listed, write one bullet per open session instead, highest priority first.

Rules:
- About 150 words in total. Plain text. Ticket keys and PR numbers are fine; no links, no headings.
- Use only facts in the text below. If an initiative's next step isn't clear from it, say so in a few words.
- Never include secrets, tokens or credentials.
- Never start a line with a time such as "09:21", or with "#".
```

### The briefing's input layout

A run at 10:00 on Tuesday 3 March 2026, with `prompt_rules` `["Name no customers."]`, two initiatives (one file missing), no open
session, three work-log lines and one record (the work-log lines and the first sentence of the record stand for what the
files hold); the text before `WINDOW:` is the prompt, then the rule:

```
- Never start a line with a time such as "09:21", or with "#".
- Name no customers.

WINDOW: 2026-03-02 00:00 to 2026-03-03 10:00

INITIATIVES (priority order):
1. Widgets (state file /home/ada/widgets-state.md, last changed 2026-03-03 01:06)
2. Gadgets: state file /home/ada/gadgets-state.md is missing

OPEN SESSIONS:
(none)

WORK-LOG ENTRIES IN THE WINDOW:
2026-03-02 14:00 · Widget loader (ECHO-123): Wrote the retry.
2026-03-02 16:30 · Widget loader (ECHO-123): Finished. The widget loader now retries once. (record: records/2026-03/2026-03-02-widget-loader-0b9c1f3e.md)
2026-03-02 17:00 · Tracker: Added a recap.

SESSION RECORDS UPDATED IN THE WINDOW:
### Widget loader (shipped, updated 2026-03-02 16:30)
The widget loader now retries once.

===== STATE FILE: Widgets (/home/ada/widgets-state.md) =====
Next: merge the loader PR.

```

An open session line reads `- [high] Widget loader: Retry shipped, waiting for review.` or `- [low, parked] Old idea: (no summary)`.
After the last state file's text there is the newline that ends the input (so a file that ends in a newline is followed by one
blank line, as above).

### The standup prompt

```
You write the user's standup recap for a project manager: what got done since the last team
standup. Nobody else on the team works on these tickets, so ticket keys, PR numbers and links mean
nothing to the reader. Use plain words.

Write only these bullets, with nothing before or after them:
- One bullet per epic listed under EPICS, in the order given, using the epic's name exactly as given:
  "- **<epic name>:** <one or two sentences on what was accomplished>".
- Then, for the entries under NO EPIC, one bullet per theme you choose, named in a few words
  (for example "Agent tracker" or "AI tooling"): "- **<theme>:** <one or two sentences>".
- Leave out an epic or theme whose entries are only housekeeping (branch or worktree cleanup, status
  page updates, rebases) or progress chatter.

Rules:
- About 200 words in total. Plain text. No ticket keys (like ABC-123), no PR or issue numbers (like
  #123), no links, no headings.
- Say what changed for the business or the team (shipped, decided, found, unblocked), not how it was
  done. Work still in progress may be mentioned as in progress.
- Use only facts in the text below. Don't invent outcomes.
- Never include secrets, tokens or credentials.
- Never start a line with a time such as "09:21", or with "#".
```

### The recap's input

A run at 10:50 on Tuesday 3 March 2026 (the last standup was Monday 2 March at 11:00), `ECHO-123` in the epic `Widgets platform`,
with the same `prompt_rules`:

```
- Never start a line with a time such as "09:21", or with "#".
- Name no customers.

LAST STANDUP: Mon 2026-03-02 11:00
WINDOW: 2026-03-02 11:00 to 2026-03-03 10:50

EPICS (in this order):
1. Widgets platform

===== EPIC: Widgets platform =====
2026-03-02 14:00 · Widget loader (ECHO-123): Wrote the retry.
2026-03-02 16:30 · Widget loader (ECHO-123): Finished. The widget loader now retries once.
[record: Widget loader, shipped, updated 2026-03-02 16:30]
The widget loader now retries once.

===== NO EPIC =====
2026-03-02 17:00 · Tracker: Added a recap.
```

With an incomplete lookup the line `NOTE: the epic lookup was incomplete (Jira lookup failed for ECHO-123: acli exit 1: boom), so some epic work may sit under NO EPIC.` follows the epic list after a blank line.

### An accepted briefing and recap

The model writes (briefing, left; recap, right):

```
- **Widgets:** Merge the loader PR (you).          - **Widgets platform:** Widget loading now retries once.
- **Waiting on others:** Nothing.                  - **Agent tracker:** Added a recap to the dashboard.
```

and the recap is stored as `- **895: Widgets platform:** Widget loading now retries once.` and `- **Agent tracker:** Added a recap to the dashboard.` (the epic is `ECHO-895`).

### The `acli` answer

```json
{"key": "ECHO-123", "fields": {"summary": "Load widgets", "issuetype": {"hierarchyLevel": 0},
 "parent": {"key": "ECHO-895", "fields": {"summary": "Widgets platform", "issuetype": {"hierarchyLevel": 1}}}}}
```

### `epics.json`

```json
{
  "ECHO-123": {
    "at": 1772532000.0,
    "epic": "ECHO-895",
    "name": "Widgets platform"
  }
}
```

### `briefing` and `standup` of `GET /api/state`

```json
{
  "briefing": {"enabled": true, "day": "2026-03-03", "lines": ["- **Widgets:** Merge the loader PR (you)."],
               "status": "ok", "error": "", "written_at": 1772532000.0, "refreshed_at": null, "running": false},
  "standup": {"enabled": true, "lines": ["- **895: Widgets platform:** Widget loading now retries once."], "status": "ok",
              "error": "", "jira_error": "", "covers_from": 1772449200.0, "ok_at": 1772535000.0, "refreshed": false,
              "running": false, "fresh": true, "business_day": true, "recap_time": "10:45"}
}
```

### The compare answer and a card

`gh api repos/testorg/widgets/compare/v1.2.3...main` answers (only these members are read):

```json
{"total_commits": 3, "commits": [
  {"commit": {"message": "ECHO-123: Load widgets (#4)\n\nlonger text"}},
  {"commit": {"message": "chore: bump the toolchain (#5)"}},
  {"commit": {"message": "[ECHO-123] Load widgets again (#6)"}}]}
```

The card in `release_notes` (title from Jira, one agent note):

```json
{"repo": "testorg/widgets", "name": "widgets", "ref": "v1.2.3", "set_at": 1772532000.0, "checked_at": 1772532000.0,
 "error": "", "branch": "main", "loaded": true,
 "tickets": [{"key": "ECHO-123", "title": "Widget loader", "note": "Widgets now load faster.", "reverted": false}],
 "maintenance": 1, "truncated": false,
 "copy": "widgets: not yet in prod (prod at v1.2.3)\nECHO-123  Widget loader: Widgets now load faster.\n+ 1 maintenance update"}
```

The ticket's `subject` (used when Jira has no title) is `Load widgets again`, from the newest commit.

### `tracker.log` lines

```
2026-03-03T10:00:03 briefing: claude exited 1: not logged in
2026-03-03T10:00:04 briefing output rejected (try 1): line does not start with '- ': 'Here you go:'
2026-03-03T10:50:03 standup: claude exited 1
2026-03-03T10:50:03 epic lookup: Jira lookup failed for ECHO-123: acli exit 1: boom
2026-03-03T10:50:04 release notes: no Jira title for ECHO-123: acli exit 1: boom
```

## Edge cases

- Given a work log with timed bullets only before the window, no initiative file changed in it and records only, when a morning run is due, then it is `skipped`, no call is made and the previous lines stay (R-MOD-21).
- Given a briefing whose `status` is `failed` on a day that has passed, when the next working day's time comes, then `attempts` starts again at 0 and the error is cleared before the run counts (R-MOD-23).
- Given a first Refresh on a day whose morning run was `skipped`, made after `briefing_time` and failing, when the next poll runs, then a counted run starts at once (R-MOD-27).
- Given a first Refresh on a day with no briefing yet, made before `briefing_time`, when it succeeds, then it is the day's morning run and the scheduled run does not start later that day (R-MOD-26).
- Given a Refresh on the day's briefing that fails, when the next polls run, then the lines and `status` stay, `error` is set, no retry runs and no notification is sent (R-MOD-25, R-MOD-27).
- Given a tracker stopped during a briefing run and started again, when it starts, then the run counts as one failed attempt with the error `the tracker restarted during a run`, and a retry follows half an hour later unless three attempts are used (R-MOD-28).
- Given a `claude` that exits 0 with an answer starting `Here you go:`, when a run is made, then the same input is sent once more, one attempt is counted, and the failure names the first error of the second answer (R-MOD-09, R-MOD-18).
- Given `claude_path` set to a file that is missing, when a call is made, then no `claude` is searched for in the usual folders and the error is `claude not found (set claude_path in config.json)` (R-MOD-04, R-MOD-05).
- Given a model that hangs past `briefing_timeout_seconds` 2.9, when the call is made, then it fails with `timed out after 2s` and is not run again within the attempt (R-MOD-06).
- Given a work-log month file that is not UTF-8, when a run starts, then the attempt fails with `briefing failed: UnicodeDecodeError...` and `claude` is not run; `bin/briefing` and `bin/standup` stop with an error trace (R-MOD-31).
- Given a `claude` that writes bytes that are not UTF-8, when a call is made, then the error is `could not run claude` (R-MOD-08).
- Given a work-log folder that cannot be written, when a good briefing is made, then the dashboard shows it `ok` but `briefing.json` says `running` and the log says `briefing commit failed` (R-MOD-84).
- Given a bullet `- 09:21 note` with no middle dot in the window, when the input is built, then it reads `2026-03-02 09:21 note` (R-MOD-14).
- Given a state file ending in a newline as the last initiative, when the input is built, then it ends with that text, its newline and one more newline (R-MOD-12).
- Given a record whose `updated` is `2026-3-2 8:0`, when the window holds it, then it is listed with `updated 2026-3-2 8:0`; given `2026-03-02 08:00:30` or `soon`, it is left out; given a time exactly at the window's end, it is listed (R-MOD-15).
- Given a window that starts on 3 March, when records are read, then those filed under `2026-01` are read and, for a window that starts on 4 March, they are not (R-MOD-15).
- Given an open session that is parked and one that is high, when the tracker runs the briefing, then the high one is listed first; given `bin/briefing` and the same sessions, then they come in the order of the snapshot (R-MOD-17, R-MOD-64).
- Given a tracker that does not answer on its port, when `bin/briefing --show-input` runs, then `OPEN SESSIONS:` holds `(none)`; given a port that answers `[]`, then the command stops with exit status 1 (R-MOD-64).
- Given a request with a bad `Host` header to any of the three POST routes, when it arrives, then it is answered 403 before anything else is checked (R-MOD-32).
- Given the text `ECHO-207/209`, `SHA-256` and `_ECHO-7` with `standup_jira_projects` `["ECHO"]`, when the keys are read, then the only key is `ECHO-207` (R-MOD-33).
- Given a subtask whose parent is a task in an epic, when the lookup is made, then two calls are made and the epic of the parent is used; given a subtask of a subtask, then there is no epic (R-MOD-35).
- Given a cached answer with an epic aged 7 days less a second, when a lookup is made, then no call is made; at exactly 7 days one is; for "no epic" the age is one day (R-MOD-36, R-MOD-37).
- Given `epic_cache_days` of -5, when a lookup is made, then every key with an epic is asked again and a key with no epic is not until a day has passed (R-MOD-36).
- Given `acli` saying `Issue does not exist` for one key and failing for the next three, when a lookup is made, then the first is cached as no epic, the failures stop the lookup after the third, and the error names the third key (R-MOD-38, R-MOD-39).
- Given 85 keys and an empty cache, when a lookup is made, then 80 calls are made and the error is `stopped after 80 Jira lookups`; given 90 keys of which 10 are cached, then 80 calls answer the other 80 and there is no error (R-MOD-40).
- Given `acli_path` set to a missing file, when a lookup is made, then no call is made, cached keys are still answered and the error is `acli not found (set acli_path in config.json)`, shown in the `NOTE` line and not on standard error (R-MOD-41, R-MOD-65).
- Given `bin/standup --show-input` with answers to be cached, when it ends, then `epics.json` is as it was (R-MOD-42).
- Given a Tuesday at 10:59:59 and a Tuesday at 11:00:00, when the last standup is asked, then it is Monday 11:00 and Tuesday 11:00 (R-MOD-43).
- Given no standup day in 60 days, when the last standup is asked, then it is seven days earlier at `standup_time` (R-MOD-43).
- Given `Tracker: Finished. Shipped the recap. (record: records/2026-03/x.md)`, when it is an item, then it reads `Tracker: Finished. Shipped the recap.`; given `Widget loader (ECHO-123): Finished.`, then it is no item (R-MOD-45).
- Given a record body of 1600 characters, when it is an item, then its text is cut at 1500 and ends ` [truncated]` (R-MOD-45).
- Given `ECHO-1000` and `ECHO-999` as epics, when the input is built, then `ECHO-999` comes first (R-MOD-46).
- Given a lookup that failed for the only key, when the input is built, then `EPICS (in this order):` holds `(none)`, the `NOTE:` line follows, and the item sits under `NO EPIC` (R-MOD-48, R-MOD-58).
- Given an output with a timed bullet, a line with `ECHO-1`, `#2` and a link, when it is checked, then the errors are the timed-entry one, or the other three for that line, in that order (R-MOD-49).
- Given a line `- **Widgets platform:** ...` for the epic `ECHO-895` named `Widgets platform` and `- **Widgets Platform:** ...`, when numbered, then only the first becomes `- **895: Widgets platform:** ...` (R-MOD-50).
- Given a window with no item, when the scheduled run is due, then the state is `skipped` with no lines, no call and no lookup, and the run counts for the day (R-MOD-52).
- Given two failures of the scheduled recap, when the second ends, then the state is `failed`, one silent notification `⚠️ Standup recap failed` is sent and no run follows that day (R-MOD-53).
- Given a recap Refresh with an empty window made at 09:00, when 10:45 comes, then the scheduled run still starts and counts the day's first attempt (R-MOD-52).
- Given a failed first attempt and a Refresh that succeeds, when the retry time passes, then no run starts (R-MOD-55).
- Given a Refresh at 13:12 after the day's standup, when it succeeds, then the window starts at that standup and `day`, `attempts` and `next_attempt_at` are as they were (R-MOD-55).
- Given a Refresh before `standup_recap_time`, when 10:45 comes, then the scheduled run still starts (R-MOD-55).
- Given a failed Refresh, when the next day comes, then the snapshot's `error` is empty though `standup.json` still holds it (R-MOD-55, R-MOD-57).
- Given a `standup.json` that holds `status` `running` and `attempts` 2, when the tracker starts, then it is `failed` with one notification (R-MOD-56).
- Given `standup_recap` false, when the page asks for `/api/state`, then `standup.enabled` is false, nothing runs and a Refresh is answered 404 (R-MOD-54, R-MOD-57).
- Given any other argument, none, or two, when `bin/briefing` or `bin/standup` runs, then it prints the usage line, exits 2 and calls nothing (R-MOD-61).
- Given a window with nothing in it, when `bin/standup --dry-run` runs, then it prints `Nothing logged since Mon 2026-03-02 11:00.` and makes no call (R-MOD-67).
- Given any preview, when it ends, then no file of the state or work-log directories has changed (R-MOD-68).
- Given no repository in `release_notes`, when the tracker polls, then `release_notes` is `[]` and `gh` is never run (R-MOD-69).
- Given a ref `a..b`, `-a`, `a/` or `a//b`, when it is posted, then it is answered 400 and the card is as it was; given `release/2026-03-03`, then it is stored and written `release%2F2026-03-03` in the compare path (R-MOD-70, R-MOD-71, R-MOD-72).
- Given a repository that is not listed and an empty ref, when it is posted, then the answer is 404 (R-MOD-71).
- Given `gh_poll_seconds` 120 and a clock that jumps 1000 seconds, when the tracker polls, then one comparison is made and the next is 120 seconds after it (R-MOD-73).
- Given `ECHO-4  : leading spaces`, `[ECHO-3] Add cache`, `ECHO-6: (#8)`, `[ECHO-7]`, `[ECHO-14][ECHO-15] x` and `OTHER-1: ECHO-13 thing` as first lines, when the card is built, then their titles are `leading spaces`, `Add cache`, `ECHO-6: (#8)`, `[ECHO-7]`, `[ECHO-15] x` and `ECHO-13 thing` (R-MOD-74).
- Given `Revert "ECHO-4: Gone"` and `ECHO-4: Gone`, when the card is built, then `ECHO-4` is `reverted`; given `ECHO-3: Revert "x"`, then it is not (R-MOD-74).
- Given a `total_commits` of 4.0 and three commits listed, when the card is built, then `truncated` is false; given 4, true (R-MOD-74).
- Given twelve new tickets and a Jira that answers, when the first comparison is made, then ten titles are asked, newest first, and the other two at the next comparison (R-MOD-76).
- Given a lookup that takes six seconds of the clock, when the comparison runs, then no more lookups are made in it and the unstamped tickets are asked at the next one (R-MOD-76).
- Given a failed lookup and an older stored title, when the comparison is applied, then the older title stays and is stamped with the clock (R-MOD-76).
- Given two sessions' notes for one ticket with the same `epoch`, when they are merged, then the stored one stays (R-MOD-77).
- Given a note whose `epoch` is `true`, `"5"` or `NaN`, when it is merged, then it is skipped and the other notes of the file are merged (R-MOD-77).
- Given a note and the folder of its session removed, when the card is built, then the note still shows (R-MOD-77).
- Given zero tickets and zero maintenance updates, when the card is built, then `copy` is `widgets: prod (v9) is up to date with main` (R-MOD-79).
- Given a good result and then a failed comparison, when the card is built, then it keeps the result and shows the error; after the next success the error is gone (R-MOD-80).
- Given a ref changed while its comparison is on its way, when the answer comes, then it is dropped and the card shows only what the new ref's comparison gives (R-MOD-81).
- Given a `gh` that hangs, when 30 seconds have passed, then the call is stopped, the card shows `gh failed to run: ...` and `/api/state` was answered meanwhile (R-MOD-82).
- Given `gh` text with `HTTP 404` beyond its 200th character, when the compare fails, then the error is `gh api: exit 1: ...`, not `not found` (R-MOD-80).
- Given a note `epoch` of 5 and no `written_at`, when it is merged, then it is stored with `5.0` and an empty `written_at` (R-MOD-77).
- Given a `release-notes.json` that is a list, when the tracker starts, then it is as if there were no file (R-MOD-83).
