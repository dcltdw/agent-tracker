# 04. The work log, published records and the monthly digest

<!-- Specifies the monthly work-log files (`YYYY-MM.md`), what the tracker writes into them and where, the "Pick up here"
block, the review records the tracker publishes under `records/`, the monthly-digest reminder (banner, notification and
`digest.json`), the `bin/worklog-digest` command and the text of the `worklog-digest` skill template. Tests:
conformance/test_04_worklog.py. When entries are written (final entry, log lines, records) is in 03-engine.md
(R-ENG-42 to R-ENG-45, R-ENG-90, R-ENG-91); the `log.jsonl` format is R-STO-22 and R-STO-23 and the digest reminder's
notification text is R-STO-60; what an agent writes with `agent-state` is in 02-session-inputs.md. This stage adds what
the files look like, where each entry goes, and what is new about records and the digest. When the morning briefing runs
and what it asks of the model are a later stage; this stage specifies only the block it leaves in the work log. -->

## Purpose

The tracker keeps a plain-text diary of what got done, one Markdown file per month, and a folder of the review
records its sessions wrote. Both are written only by the tracker; people may edit the month files by hand and the tracker
keeps those edits. At the start of each month the tracker reminds the user, on the dashboard and in a notification, that
the previous month has a log but no digest, and names the command that starts a Claude Code session which writes the
digest from the log and the records. This stage specifies the files, the reminder, the command and the skill that
session loads.

## Interfaces

### Files

| Path | Writer | Contract |
|---|---|---|
| `<work log dir>/YYYY-MM.md` | the tracker only | One file per local month: a title line, a section per day, entries (R-LOG-01 to R-LOG-16, R-LOG-57 to R-LOG-62, R-LOG-64, Formats) |
| `<work log dir>/records/YYYY-MM/<date>-<slug>-<id>.md` | the tracker only | A session's review record as published (R-LOG-27 to R-LOG-36, R-LOG-56) |
| `<work log dir>/digests/YYYY-MM.md`, `digests/YYYY-annual.md` | the digest session only | The monthly digest and the annual summary. The tracker never writes or creates `digests/` (R-LOG-47); the digest file's existence ends the reminder (R-LOG-41) |
| `<state dir>/digest.json` | the tracker | The day of the last digest notification (R-LOG-43) |
| `<app root>/bin/worklog-digest` | the user runs it | R-LOG-48 to R-LOG-52, R-LOG-63 |
| `<app root>/skill/worklog-digest/SKILL.md.in` | the release | The skill template (R-LOG-53, R-LOG-54); the installer renders it into `~/.claude/skills/worklog-digest/SKILL.md` |

The installer renders the template into `~/.claude/skills/worklog-digest/SKILL.md` when `digest_reminder` is on: it replaces each `@NAME@` with its value (`DIGEST_BIN`: `<app root>/bin/worklog-digest`; `WORKLOG`: the work-log directory; `GH_HOST`: the `gh_host` setting) and refuses to write a file in which an `@NAME@` is left over. The installer stage specifies and tests that rendering.

The work-log directory is found as R-STO-02 says (`AGENT_TRACKER_WORKLOG_DIR`, `local.json`, `~/.agent-tracker/worklog`). Every
file the tracker writes here is written whole by replacement with permission bits `0600` (R-STO-30, R-STO-84). Other stages
read the month files: a day section and a timed entry are as R-LOG-04 and R-LOG-10 define them.

### HTTP

- `GET /api/state` member `digest`: a list with one object per pending month, `{"month", "label", "command"}` (R-LOG-38).
  The whole snapshot is specified by the dashboard stage.
- `GET /` serves the dashboard page, which shows a banner per entry of `digest` (R-LOG-40).

### The command

`bin/worklog-digest [YYYY-MM | year YYYY]`, a bash script. Arguments, prompts, refusals and what it starts: R-LOG-48 to R-LOG-52 and R-LOG-63.
The one outside tool is `claude`, found through `PATH`.

### Configuration and environment

| Name | Where | Effect here |
|---|---|---|
| `digest_reminder` | `config.json` | `false` empties `digest` and sends no reminder (R-STO-60); it is re-read at every poll |
| `workday`, `workdays`, `federal_holidays`, `holidays.txt` | `config.json`, state dir | The working window and working days of the reminder (R-STO-45 to R-STO-48, R-LOG-42) |
| `TZ` | environment | Every date and time in this stage is in the machine's local time zone (R-LOG-15) |
| `HOME` | environment | Where `bin/worklog-digest` starts the session and what `~` stands for in the command shown (R-LOG-39, R-LOG-49, R-LOG-63) |

### The clock

The clock of every rule here is the tracker's clock (the real time, or in test mode the fake clock, R-STO-71), except in
`bin/worklog-digest`, whose default month comes from the machine's real date: test mode does not reach a shell script (R-LOG-51).

## Rules

### The month file

- **R-LOG-01** Every entry goes into `<work log dir>/<YYYY-MM>.md`, where `YYYY-MM` is the local year and month of the entry's own time (R-LOG-15), not of the clock: a log line stamped in April goes to the April file even when it is read in March. The directory is created, with its parents, when it is missing, and each month has its own file.
- **R-LOG-02** A month file the tracker creates, or finds with no content at all (0 bytes), starts with the line `# Work log: <Month YYYY>` (the full English month name, as `# Work log: March 2026`), a blank line, then the first day section. A file that exists with other text keeps that text, and the new day section follows it after a blank line; a file of only newlines or only spaces counts as text, so `\n` becomes `\n\n## ...` (two empty lines first) and `   ` becomes `   \n\n## ...`. Every file the tracker writes ends with exactly one newline.
- **R-LOG-03** A day section starts with the heading `## YYYY-MM-DD (<Day>)`, `<Day>` being the English three-letter weekday `Mon`, `Tue`, `Wed`, `Thu`, `Fri`, `Sat` or `Sun` whatever the locale. When the file has no heading for the date, the section is put straight before the first heading in the file whose date is later (dates compare as text) and followed by a blank line, wherever that heading is, even when earlier headings are out of order; when no heading is later, it goes at the end of the file after a blank line.
- **R-LOG-04** A day heading is a line that begins `## `, then a date `YYYY-MM-DD`, then anything that does not start with a letter, digit or underscore (so `## 2026-03-05 (Thu)` and `## 2026-03-05 notes` are day headings and `## 2026-03-05x` is not). Letters and digits are Unicode ones, here and in the date: `## ٢٠٢٦-٠٣-٠٣` (Arabic-Indic digits) is a day heading, and as dates compare as text it counts as later than every ASCII date. Quirk. A day's section runs from its heading to the next day heading, or the end of the file: other headings, such as `## Notes`, do not end it. An entry for a date that has several headings goes into the first.
- **R-LOG-05** An entry is the line `- HH:MM · <body>`: a hyphen, a space, the local time of day as 24-hour `HH:MM` with zero padding, a space, U+00B7 (`·`), a space, and the body.
- **R-LOG-06** The body is `<label>: <text>` when label and text are both non-empty after tidying (R-LOG-07), the label alone when the text is empty (the text of a log line that is only whitespace), and the text alone when the label is empty (the final entry `Finished: <title>`, R-LOG-19). When both are empty the body is empty and the line is `- HH:MM · ` with a trailing space (a session whose OpenCode title is only spaces and a log line that is only whitespace). Quirk.
- **R-LOG-07** In the label and in the text, every run of whitespace becomes one space and the edges are trimmed. Whitespace is what Python's `str.split()` calls whitespace: spaces, tabs, newlines, a non-breaking space, U+3000, and also U+001C to U+001F, U+0085 and U+2028; the zero-width space U+200B and U+FEFF are not whitespace and stay.
- **R-LOG-08** A body longer than 400 characters (the label, `: ` and the text together, counted in characters, that is Unicode code points, not bytes or visible glyphs: a letter with a combining mark is two) is replaced by its first 399 characters with trailing whitespace removed and then `…` (U+2026); a body of exactly 400 is kept whole.
- **R-LOG-09** A new entry is put straight before the first timed bullet (R-LOG-10) in its day's section whose time is later than its own, times compared as `HH:MM` text; when none is later it goes straight after the last timed bullet of the section; a section with no timed bullet gets it straight under the heading, below a "Pick up here" block when there is one (R-LOG-26). An entry whose time equals earlier ones therefore follows them, in the order the tracker added them.
- **R-LOG-10** A timed bullet is a line that begins `- `, then two digits, `:`, two digits, and then anything that does not start with a letter, digit or underscore (Unicode digits and letters again: `- ٠٩:٣٠ ...` is a timed bullet that compares later than every ASCII time). Other lines (notes, bullets such as `- 9:05 ...` with a one-digit hour, blank lines, bullets without a time) are ignored when the position of a new entry is found; they stay where they are. A timed bullet under a different `##` heading still belongs to the day section above it (R-LOG-04), so an entry can land under that heading.
- **R-LOG-11** When a new entry ends up straight above a day heading, a blank line is put between the entry and that heading.
- **R-LOG-12** Every line of the file other than the ones the tracker adds is kept as it was, in its place, so hand edits survive. The file is read with CR LF and a lone CR as line ends and written back with LF only, and empty lines at the end of the file are dropped (a last line of only spaces is not empty and stays, with new entries placed before it); the file ends with one newline (R-LOG-02).
- **R-LOG-13** The month file is written whole by replacement, so a reader never sees a half-written file, with permission bits `0600`, and no temporary file stays in the work-log directory (R-STO-24, R-STO-30, R-STO-84). A month file that is a symbolic link is therefore replaced by a regular file (R-LOG-60).
- **R-LOG-14** A month file that is not valid UTF-8 stops the poll at the moment the tracker needs to read it to add an entry: the poll fails (`poll failed: UnicodeDecodeError(...)` in `tracker.log`, R-STO-49), the session whose entry was being added is not saved or shown, and the same happens at every poll until the file is valid again; a log line is then added, since it was not counted as consumed (a final entry is not, R-LOG-62, and lines before the failing one are added again at every poll, R-LOG-61). Which other sessions are handled in a failed poll depends on the order of the sessions, which is unspecified. Quirk.
- **R-LOG-57** A log time with an offset that has no local time between the years 1 and 9999 (`0001-01-01T00:00:00+00:00` on a machine behind UTC, `9999-12-31T23:59:59+00:00` on one ahead of it) fails the poll with `poll failed: OverflowError(...)` at every poll, like R-LOG-14, because the line is never counted as consumed; the session is not saved or shown, and the tracker carries on once the line is replaced. Lines before it are added again at every poll (R-LOG-61). Quirk.
- **R-LOG-58** A log time without an offset on the first day of year 1 (`0001-01-01T00:00:00`) cannot be placed: the line is consumed (R-STO-23) with no entry and the poll does not fail, whatever the zone. Naive times close to the end of year 9999 are accepted, dropped, or fail the poll like R-LOG-57, depending on the Python version and the time zone: unspecified. Quirk.
- **R-LOG-59** A month file the tracker cannot read (no read permission) is treated as new: its content is not kept, and a fresh file holding only the new entry replaces it, with the title of R-LOG-02 and permission bits `0600`; nothing is logged. A month file that is a folder fails the poll with `poll failed: IsADirectoryError(...)` at every poll, like R-LOG-14, until it is removed. Quirk.
- **R-LOG-60** A month file that is a symbolic link is read through the link and replaced by a regular file holding the old content and the new entry; the link's target is left as it was. Quirk.
- **R-LOG-61** A poll that fails while adding a session's log lines (R-LOG-14, R-LOG-57, R-LOG-59) has already added the lines before the failing one, and as none of that session's lines counts as consumed they are added again at every later poll until the failing line is replaced or its cause is gone: the file collects a copy of them per failed poll. Quirk.
- **R-LOG-62** A final entry (R-LOG-19) whose write fails (R-LOG-14) is not retried: the session is saved as done at the next successful poll, the entry is never added, also not after a restart. Quirk.
- **R-LOG-15** Every time in this stage is local time (R-STO-83): the entry time, the day and month an entry belongs to, the weekday in the heading, the published date and `updated`. A log-line time without an offset is taken as local time as it stands, except that a time that does not exist in the zone (inside the hour skipped when the clocks go forward) is moved to a time that does, which one depending on the Python version, so it is unspecified; one with an offset is converted to local time first, with the offset in force on that date (so `2026-03-03T10:00:00+05:30` is 23:30 on 2 March in `America/New_York`), which can move an entry to another day or month.
- **R-LOG-16** Nothing is dropped as a repeat: two log lines with the same time and text give two entries, and entries with equal times keep the order in which the tracker added them (R-LOG-09): within one session, at one poll, its log lines come first and its final entry after them; between sessions the order is unspecified. A line is turned into an entry once only (R-ENG-43), so a restart adds nothing again; a session that becomes done a second time (R-ENG-40) gets a second final entry.

### What reaches the log

- **R-LOG-17** The label of an entry is the session's title at the poll that adds it: the title the agent set with `agent-state title` (whitespace collapsed, at most 80 characters, R-SES-43, R-ENG-50) when there is one, otherwise the title the dashboard shows for the session: the first 60 characters of its prompt, or `Claude Code session in <last part of the directory>` (`... in ?` with none) when it has no prompt (R-SES-43), or for an OpenCode session OpenCode's own title in full, or `(untitled session)` when it has none (R-SES-98). It labels log-line entries and the final entry alike. An entry already written keeps the label it had; a title set later labels later entries (and a line not yet read).
- **R-LOG-18** Each `log.jsonl` line the tracker reads (R-STO-22, R-STO-23, R-ENG-43) becomes one entry at the line's own time (R-LOG-15), with the body of R-LOG-06 to R-LOG-08 made from the session's label and the line's `text`; it is added within one poll of being written, and the lines of one poll are added in file order. A line whose text is only whitespace gives an entry with the label alone.
- **R-LOG-19** The final entry of a session that becomes done (R-ENG-42) is added at the clock's local date and time, with the label and text of the shapes in 03-engine.md (`Finished: <title>`, `<label>: Finished.`, `<label>: Finished. <summary>`, `<label>: Finished. <lead> (record: <path>)`), by the rules R-LOG-01 to R-LOG-12, so it lands among the day's entries by time and in the clock's month file. The summary in the third shape has its whitespace runs collapsed to single spaces (R-LOG-07).
- **R-LOG-20** The lead of the final entry's record shape is the first sentence of the record's body: the body with whitespace runs collapsed to single spaces, up to the first whitespace character that directly follows a `.`, `!` or `?` (a `.` inside a word such as `v1.2` ends nothing, and neither does one followed by a closing quote or bracket: `He said "stop." Then go` and `see A.) B` are not cut there), or all of it when there is none. A lead longer than 160 characters is replaced by its first 159 characters with trailing whitespace removed and then `…`; one of exactly 160 is kept. The path after `(record: ` is the published path (R-LOG-27) relative to the work-log directory, followed by `)`.
- **R-LOG-21** The lead is read from the published copy (R-LOG-27) as it is when the final entry is written, not from the agent's `record.md`: a hand edit of the copy changes it. A copy whose body is empty, or that is gone or unreadable (R-ENG-91), gives the shape the entry would have had without a record, with no `(record: ...)` pointer.

### The "Pick up here" block

- **R-LOG-22** The morning briefing (a later stage) leaves one block in the work log, straight under the heading of the day it ran: the line `### Pick up here (HH:MM)` followed by the briefing's lines, each a `- ` bullet that is not a timed bullet. For placing entries the block is that heading and the unbroken run of `- ` lines that are not timed bullets straight after it: the first line that is not such a bullet (a blank line, a note, a timed bullet) ends it. The block is followed by a blank line unless the line after the heading was already blank or the file ends there. Timed entries of the day, if any, come after the block.
- **R-LOG-23** `HH:MM` in the heading is the local time at which the briefing run started, and each briefing line has its whitespace runs collapsed to single spaces (R-LOG-07).
- **R-LOG-24** When the day has no heading, the block creates it as R-LOG-03 says (before the first later-dated heading, with a blank line after the block, or at the end of the file after a blank line); a block for the first day of a month starts that month's file as R-LOG-02 says.
- **R-LOG-25** A day gets one block: when the day's heading is already followed by a block, a later briefing run changes nothing in the file (the run still finishes and saves its own state). The heading is followed by a block when the very next line begins `### Pick up here` (a time is not needed and any text may follow: `### Pick up hereafter` counts); with a blank line or anything else in between, the existing block is not seen and a second one is added straight under the day heading. Quirk.
- **R-LOG-26** Entries added to a day that has a block go below it (below the last bullet of the run in R-LOG-22, so a hand-written plain `- ` bullet straight after the block's bullets is part of it), in time order among the day's timed bullets (R-LOG-09), the first of them after a blank line; an entry stamped earlier than the block's time still goes below the block.

### Published records

- **R-LOG-27** The tracker publishes a session's `record.md` (R-ENG-45) as `<work log dir>/records/<YYYY-MM>/<YYYY-MM-DD>-<slug>-<id>.md`, where the month and date are the clock's local date at the first publication, `<slug>` is R-LOG-28 of the session's title at that time (the agent's title when it set one) and `<id>` is R-LOG-29. The path relative to the work-log directory is saved as `record_path` in `tracker.json`.
- **R-LOG-28** The slug is the title lower-cased first (so the Kelvin sign U+212A becomes `k`, and `İ` becomes `i` and a combining mark, which is hyphenated), with every run of characters other than `a` to `z` and `0` to `9` (all other letters, accented ones included) then replaced by one hyphen, hyphens at the edges removed, cut to 50 characters, trailing hyphens removed again; `session` when nothing is left.
- **R-LOG-29** `<id>` is made from the session key without its `cc-` or `oc-` prefix: a leading `ses_` is removed, every character that is not a letter or digit is removed, and the first 8 characters are taken for a Claude Code key but the last 8 for an OpenCode key (OpenCode ids begin alike, their tail differs); fewer than 8 are used whole and none at all gives `session`.
- **R-LOG-30** The path is fixed at the first publication: a changed `record.md` (R-ENG-90) is written to the same file, even in a later month or after the title changed, so there is one file per session. The file's contents are those of R-LOG-32 at that moment: the title is the current one and `updated` the clock's time, while `started` stays the day the session was first seen.
- **R-LOG-31** A `record_path` already saved in `tracker.json` is used as it is when it is relative and, with `.` and `..` resolved, names a place inside the work-log directory below it; one that is absolute, empty or leaves the directory (or is the directory itself) is ignored and the path is derived afresh (R-LOG-27). A path such as `records/../inside.md` stays inside and is used, so the copy is written to `<work log dir>/inside.md`, the `records/` folder is made on the way and left empty when it did not exist, and the final entry's pointer (R-LOG-20) repeats the stored text as it is, `(record: records/../inside.md)`. Quirk.
- **R-LOG-32** The published file is the lines `---`, `title: <title>` (the session's current title, whitespace collapsed), `session: <key>`, `started: YYYY-MM-DD` (the day the tracker first saw the session), `updated: YYYY-MM-DD HH:MM` (the clock when this version was written), then `weight: <value>` and `outcome: <value>` when the record has each as text (even empty text, which gives `outcome: ` with a trailing space), then `tickets: [<a>, <b>]`, `repos: [...]` and `prs: [...]` for each of those the record has as a list (items joined by a comma and a space, `[]` for an empty list), in that order, then `---`, a blank line, the body trimmed of surrounding whitespace, and a newline. Other frontmatter keys are left out.
- **R-LOG-33** The record text is read as R-SES-30 and R-SES-32 say, after CR LF becomes LF and the whole text is trimmed of whitespace at both ends: frontmatter is a first line exactly `---`, at least one line and a line beginning `---` (so leading blank lines before the opener are fine, `--- ` is not an opener, `---` directly followed by `---` is not frontmatter and the whole text is the body, and a closing line `---bar` ends the block and starts the body with `bar`); a line without a `:` is ignored; the key and value are split at the first `:` and trimmed; a value in `[...]` is a list of its comma-separated items, each trimmed of spaces, then of single and double quotes, items that are blank before the quotes are removed being dropped (`['', a, "", b]` gives four items, two of them empty, and is published `[, a, , b]`; `[' x ']` keeps its inner spaces and is published `[ x ]`); any other value is text with leading and trailing single and double quotes removed; a repeated key keeps its last value. In the published copy every line end is LF, a lone CR in the record included (R-LOG-32).
- **R-LOG-34** A `record.md` written by hand is not validated (R-ENG-45): `weight` or `outcome` that is a list (an empty `outcome:` stays, R-LOG-32), or `tickets`, `repos` or `prs` that is plain text, is left out of the published file; a text with no frontmatter at all is published whole as the body, with only `title`, `session`, `started` and `updated` above it.
- **R-LOG-35** The published file has permission bits `0600`, its folders are created when missing, and no temporary file stays in them (R-STO-84).
- **R-LOG-36** A publication that cannot be written (a file stands where `records/` should be, for instance) is logged as `record sync failed for <key>: <repr of the error>`, saves no `record_path` and is tried again at every poll until it succeeds.
- **R-LOG-56** Two sessions whose publication date, slug and short id are all equal (two Claude Code sessions whose ids start with the same 8 characters and that carry the same title, say) are published to the same file: each publication overwrites the other's, so the file holds whichever was written last, and a final entry that quotes the lead (R-LOG-21) quotes that file. Quirk.

### The monthly digest reminder

- **R-LOG-37** A month is pending when the work-log directory has an entry named exactly `YYYY-MM.md` (four digits, hyphen, two digits, `.md`; a folder of that name counts as well, and a name whose year is written in non-ASCII digits is never pending because it compares later than every ASCII month; a name with an ASCII year and non-ASCII month digits, such as `2025-١٢.md`, is pending and breaks the snapshot like R-LOG-46) for a month before the clock's current local month and `digests/YYYY-MM.md` does not exist (any file, even empty). Names that merely look similar (`2026-2.md`, `2026-02.md.bak`, `2025-annual.md`), the current month and later months are not pending; a missing work-log directory means none are. The list is made again at every poll and is in month order, oldest first.
- **R-LOG-38** With `digest_reminder` on, `digest` in `GET /api/state` has one object per pending month: `{"month": "2026-02", "label": "February 2026", "command": "<command>"}`, `label` being the full English month name and the year, and `command` as R-LOG-39 says; it is `[]` when nothing is pending.
- **R-LOG-39** `<command>` is the path of `bin/worklog-digest` in the folder the running tracker's code is in, as the tracker was started (symbolic links in the path are not resolved), a space and the month (`<app root>/bin/worklog-digest 2026-02`), with the part of the path that is the user's home folder (`$HOME`, followed by a path separator; one trailing `/` on `$HOME` makes no difference) written as `~`; the path is not quoted or escaped, so one with a space in it is not a command that can be pasted; a path that merely starts with the same text as `$HOME` (`/home/ada-app` for home `/home/ada`) is shown in full. The notification's `Run: ` text (R-STO-60) uses the same command.
- **R-LOG-40** The dashboard page shows one banner per entry of `digest`, reading `Monthly digest due for <label>. Run: <command>`.
- **R-LOG-41** A pending month stops being pending at the first poll after its digest file exists and is pending again if that file goes; a month whose log file goes stops being pending. Nothing else clears the reminder.
- **R-LOG-42** The notification (text in R-STO-60) is sent at the first poll on each working day at which the local time is at or after the start of the working window and before its end, while any month is pending, and not at all on other days: so not at weekends, on federal holidays (unless `federal_holidays` is false), on days in `holidays.txt`, or outside the `workday` window and `workdays` configured (R-STO-45 to R-STO-48). A month that became pending at the start of a month shows as a banner at once, even on a day off, and is announced on the first working day.
- **R-LOG-43** After a notification the tracker writes `<state dir>/digest.json` as `{"last_reminded_day": "YYYY-MM-DD"}` (two-space indent, newline at the end, permission bits `0600`) with the local date, and sends no second one that day, also after a restart. It also remembers the day in memory, so deleting `digest.json` while it runs does not bring the reminder back that day, but a new process finds the file gone and sends again.
- **R-LOG-44** A `digest.json` that is not readable JSON, is not an object, has no `last_reminded_day`, or has a value other than today's date (an earlier date, a future date, a number) counts as no reminder sent today, and is replaced when one is sent. When it cannot be written (a folder stands in its place) the notification is still sent, `digest reminder state write failed: <repr of the error>` is logged and the in-memory day (R-LOG-43) stops a repeat that day.
- **R-LOG-45** The current month, the day and the working window are judged in local time (R-LOG-15): at 03:00 UTC on 1 March the month is still February for a machine in `America/New_York`, so February's log is not pending there until local midnight, and the window opens at 09:00 local time.
- **R-LOG-46** A work-log file named for a month that does not exist and is in the past (`2025-13.md`, `2025-00.md`) is still pending, and its label cannot be made: `GET /api/state` answers 500 `{"error": "snapshot failed: <message>"}` for as long as it is pending, and when it is the only pending month the poll logs `digest reminder check failed: <repr of the error>` (only at polls inside the working window of a working day, R-LOG-42: not at 08:00, after the window or on a day off) and sends no reminder (with several pending months the title is only their count, `🗓 <n> monthly digests due`, and is sent). Removing the file ends it. Quirk.
- **R-LOG-47** The tracker never writes `digests/` or any file in it and never starts a `claude` session itself: with months pending it only shows the banner and sends the notification.

### The digest command

- **R-LOG-48** `bin/worklog-digest` takes `YYYY-MM` (month `01` to `12`; year `0000` to `9999`), or `year YYYY`, or nothing (R-LOG-51), and runs `claude` with the prompt `Use the worklog-digest skill to write the monthly digest for <YYYY-MM>.` or, for `year`, `Use the worklog-digest skill to write the annual summary for <YYYY>.`. Arguments after the ones it uses are ignored.
- **R-LOG-49** It starts exactly one process, `claude --model claude-opus-5-5 "<prompt>"` (the model is fixed, not read from `config.json`), after changing to `$HOME`; the process replaces the script, so it inherits standard input, output and error and the environment, unchanged except for what bash itself sets (`PWD`, `OLDPWD`, `SHLVL` and `_`), and the script's exit status is its status. When `HOME` is not usable, R-LOG-63.
- **R-LOG-50** A first argument other than `year` that is not a month of the form `YYYY-MM` with the month from 01 to 12 (`2026-13`, `2026-1`, `nov`, `-h`, `Year`, a value with a space or newline) is refused with exit status 2, nothing on standard output and the line `usage: worklog-digest [YYYY-MM | year YYYY]` on standard error. `year` with a missing, empty or not four-digit year is refused the same way with `usage: worklog-digest year YYYY`. `claude` is not started.
- **R-LOG-51** With no argument, or an empty first argument, the month is the one before the month of the machine's current date (the real date, from BSD `date -v1d -v-1m +%Y-%m`; it needs macOS's `date`), in the local time zone. Quirk: on a system without BSD `date -v` the script fails with no argument.
- **R-LOG-52** `claude` is looked up on `PATH`, not through `claude_path`; when `PATH` has none, the shell reports it on standard error and the exit status is 127, with nothing on standard output.
- **R-LOG-63** `HOME` unset stops the command with exit status 1 and `HOME: unbound variable` on standard error, and `HOME` naming a folder that does not exist stops it with exit status 1 and the shell's `No such file or directory`; `claude` is not started in either case. `HOME` empty is not an error: the session starts in the folder the command was run from. Quirk.
- **R-LOG-64** (untestable: it is a race between two writers) The tracker takes no lock on a month file: it reads the file, then writes the whole of it by replacement, so a hand edit saved between the two steps is lost. Manual check: none practical; keep edits out of the minutes in which an agent is logging.

### The skill

- **R-LOG-53** `skill/worklog-digest/SKILL.md.in` is the text of Formats: it starts with the front matter `name: worklog-digest` and a `description` that names `@DIGEST_BIN@` and `@WORKLOG@/digests/`, and uses exactly three placeholders, `@DIGEST_BIN@`, `@WORKLOG@` and `@GH_HOST@` (the last once, in the `gh search prs` command).
- **R-LOG-54** The text of `skill/worklog-digest/SKILL.md.in` is word for word the block under "The digest skill template" in Formats, with the final newline.
- **R-LOG-55** (untestable: it needs a real Claude Code session and a model, which no test may start) A session started by `bin/worklog-digest 2026-11` that loads the skill reads `records/2026-11/*.md`, `2026-11.md`, the month's merged pull requests and finished tickets, asks before overwriting an existing digest, writes only `digests/2026-11.md` in the shape of the template (at most about 900 words, no person's name but the user's, a closing `Unverified:` line when needed), never edits the month logs or `records/`, and logs one `agent-state` line; the annual form writes only `digests/2026-annual.md`. Manual check: install the skill with `AGENT_TRACKER_WORKLOG_DIR` set to a throwaway work-log directory holding `2026-11.md` and one record (the rendered skill's `@WORKLOG@` comes from the install), start the tracker with the same variable, and run `bin/worklog-digest 2026-11` with the real `claude`; confirm the session writes only `digests/2026-11.md`, that the tracker's banner for November then clears, and that `2026-11.md` and `records/` are unchanged byte for byte.

## Formats

### A month file

A month file after a few days, with a "Pick up here" block above the day's entries (the 4 March block was added at 10:00 and its day already had an entry; hand-written notes and a heading of the user's own would be kept as they are):

```markdown
# Work log: March 2026

## 2026-03-02 (Mon)
- 16:40 · Fix the widget: Reviewed the schema change

## 2026-03-03 (Tue)
- 08:30 · Fix the widget: Started the fix
- 09:05 · Fix the widget: Opened PR 12
- 09:05 · Fix the widget: Merged PR 12

## 2026-03-04 (Wed)
### Pick up here (10:00)
- **Mailer:** Merge #113.
- **Waiting on others:** Nothing.

- 08:00 · Fix the widget: Early note
- 09:00 · Fix the widget: Wrote the docs
- 10:30 · Fix the widget: Later note

## 2026-03-05 (Thu)
- 11:00 · Fix the widget: Released 1.2.3
```
A line the tracker adds is always `- HH:MM · ` and the body; the blank line before each day heading and the final newline are part of the format.

### `log.jsonl`

One JSON object per line (R-STO-22, R-STO-23), as `agent-state log` writes it:

```
{"ts": "2026-03-03T09:05:00+00:00", "text": "Opened PR 12"}
```

### A published record

`records/2026-03/2026-03-03-fix-the-widget-0b9c1f3e.md` for the session `cc-0b9c1f3e-1111-2222-3333-444455556666` titled `Fix the widget`, published at 10:00 on 3 March from this `record.md`:

```
---
weight: normal
outcome: shipped
tickets: [ECHO-123]
repos: [testorg/widgets]
prs: [12]
extra: dropped from the published copy
---
Shipped the fix. Then more.
```

```
---
title: Fix the widget
session: cc-0b9c1f3e-1111-2222-3333-444455556666
started: 2026-03-03
updated: 2026-03-03 10:00
weight: normal
outcome: shipped
tickets: [ECHO-123]
repos: [testorg/widgets]
prs: [12]
---

Shipped the fix. Then more.
```

The session's final entry then reads `- 10:00 · Fix the widget: Finished. Shipped the fix. (record: records/2026-03/2026-03-03-fix-the-widget-0b9c1f3e.md)`.

### The digest state and rows

`<state dir>/digest.json`:

```
{
  "last_reminded_day": "2026-03-03"
}
```

`digest` in `GET /api/state` with `2026-02.md` pending (the app being in `~/.agent-tracker/app`):

```
[{"month": "2026-02", "label": "February 2026", "command": "~/.agent-tracker/app/bin/worklog-digest 2026-02"}]
```

The dashboard banner for it: `Monthly digest due for February 2026. Run: ~/.agent-tracker/app/bin/worklog-digest 2026-02`.

### The command

```
$ bin/worklog-digest 2026-11        runs: claude --model claude-opus-5-5 "Use the worklog-digest skill to write the monthly digest for 2026-11."
$ bin/worklog-digest year 2026      runs: claude --model claude-opus-5-5 "Use the worklog-digest skill to write the annual summary for 2026."
$ bin/worklog-digest                the month before this one, as the first form
$ bin/worklog-digest 2026-13        prints on stderr, exit 2: usage: worklog-digest [YYYY-MM | year YYYY]
$ bin/worklog-digest year 26        prints on stderr, exit 2: usage: worklog-digest year YYYY
```

### The digest skill template

`skill/worklog-digest/SKILL.md.in`, word for word (the fence below has four backticks because the template holds fenced blocks):

````markdown
---
name: worklog-digest
description: >-
  Use when asked to write the monthly work-log digest (e.g. by @DIGEST_BIN@ or the agent tracker's "Monthly digest due" banner) or the annual summary for the user's annual review: reads the published session records and work log, checks them against merged PRs and closed tickets, and writes @WORKLOG@/digests/.
---

# Work-log digest

Turns the user's raw work log into review material, in two layers:

| Mode | Reads | Writes |
|---|---|---|
| Monthly (`… monthly digest for YYYY-MM`) | `@WORKLOG@/records/YYYY-MM/*.md`, `@WORKLOG@/YYYY-MM.md`, merged PRs, finished tickets | `@WORKLOG@/digests/YYYY-MM.md` |
| Annual (`… annual summary for YYYY`) | `@WORKLOG@/digests/YYYY-MM.md` for that year | `@WORKLOG@/digests/YYYY-annual.md` |

**Read-only on everything except your one output file.** The tracker is the only writer of the
monthly logs and `records/`. Never edit them, even to fix a typo.

## Rules for both modes

- **No person's name except the user's,** even though records may name colleagues. Point at the ticket
  or team instead. These outputs feed a review document that others read.
- **Impact over activity.** Lead with what changed for users, the team or the system. "Opened PR"
  and "updated status page" aren't accomplishments; what the PR delivered is.
- **Credit the user's judgment explicitly:** decisions they made, directions they set, problems they caught.
  Agents did much of the typing, so this is the evidence that matters.
- **Facts come from sources.** Every number and claim traces to a record, a log line, a PR or a
  ticket. Don't estimate impact. If something material can't be verified, put it in a closing
  "Unverified" line.
- No secrets or tokens.

## Monthly procedure

1. If `digests/YYYY-MM.md` already exists, ask the user whether to overwrite it. Stop until they answer.
2. Read every file in `records/YYYY-MM/` and the whole `YYYY-MM.md`. Skip `### Pick up here` blocks
   in the monthly log: they're morning plans, not accomplishments. Then gather ground truth:
   - Merged PRs:
     `GH_HOST=@GH_HOST@ gh search prs --author=@me --merged-at=YYYY-MM-01..YYYY-MM-<last day> --json repository,number,title,url,closedAt --limit 200`
   - Tickets finished that month: use your Jira tooling with JQL
     `assignee = currentUser() AND resolved >= "YYYY-MM-01" AND resolved < "<next month>-01"`.
     If finished work waits in a status before it's resolved (e.g. `QA`, until a pre-release check),
     those tickets have no resolution yet, so also run
     `assignee = currentUser() AND status CHANGED TO "QA" DURING ("YYYY-MM-01", "<next month>-01")`
     with that status's name, and count each ticket once.
3. Group the work into **themes**: an epic, a project, or a ticket family. Records and log titles
   that share a ticket key belong together, even across many sessions. Use a ticket's parent epic
   when a record's tickets don't make the theme obvious.
4. Write `digests/YYYY-MM.md`, at most ~900 words:

   ```markdown
   # Work digest: <Month YYYY>

   **In one line:** <the month's main outcome>

   ## Themes
   ### <Theme name> (<EPIC or ticket keys>)
   <≤ 120 words: problem and why it mattered; what the user decided or steered; outcome with evidence
   (PR numbers, ticket keys); impact with numbers where the sources give them.>

   ## Smaller items
   - <one line each: normal-weight records and findings that fit no theme>

   ## Numbers
   - PRs merged: N (repos: …) · Tickets finished: N

   ## Gaps
   - <merged PRs or finished tickets with no record or log line: key/number and title, one line each>

   Unverified: <only if something material is>.
   ```

5. Log it with the `agent-state` skill:
   `Wrote the <Month YYYY> work-log digest (@WORKLOG@/digests/YYYY-MM.md).` The tracker's
   banner clears on its next poll.

## Annual procedure

1. List `digests/YYYY-*.md`. If any month from January to the current month (or December, for a
   past year) has a monthly log (`@WORKLOG@/YYYY-MM.md`) but no digest, tell the user which
   ones. Ask whether to run those digests first or go ahead without them. Stop until they answer.
2. Read the monthly digests. Use the session records only to check or sharpen a claim.
3. Write `digests/YYYY-annual.md`. **This is the terse layer:**

   ```markdown
   # Year in review: YYYY

   <2–3 paragraphs, ≤ 300 words in total: the biggest outcomes and their impact, the judgment and
   leadership the user showed, and how their way of working changed (e.g. building the agent tooling).>

   ## Highlights
   - <≤ 8 bullets: outcome, impact, evidence (PR/ticket), month>

   ## By month
   - <Month>: <one line>
   ```

4. Log it with the `agent-state` skill.
````

## Edge cases

- Given a log line stamped `2026-04-01T10:00:00` read in March, when the tracker adds it, then it goes to `2026-04.md`, headed `# Work log: April 2026` (R-LOG-01, R-LOG-02).
- Given a month file with day headings out of order, when an entry for a missing date arrives, then its heading goes before the first heading with a later date, wherever that is (R-LOG-03).
- Given `## 2026-03-04x not a day heading` inside the section of 1 March, when an entry for 1 March arrives, then it lands inside that section, after the last timed bullet (R-LOG-04, R-LOG-09).
- Given a `## Parked ideas` heading after a day's bullets and a timed bullet under it, when an earlier entry for that day arrives, then it can land under that heading, before that bullet (R-LOG-10).
- Given an empty day section directly above the next day's heading, when an entry for it arrives, then it goes under its heading with a blank line before the next heading (R-LOG-11).
- Given a month file with CR LF line endings and blank lines at its end, when an entry is added, then the file is rewritten with LF and a single final newline (R-LOG-12).
- Given a log line whose text is only whitespace, when it is read, then the entry holds the label alone (R-LOG-06, R-LOG-18).
- Given a body of 401 characters, when it is written, then it is its first 399 characters (trailing spaces removed) and `…`; a body of 400 is kept (R-LOG-08).
- Given a time zone behind UTC and a log line `2026-04-01T02:00:00+00:00`, when it is read, then it is an entry at 22:00 on 31 March in the March file (R-LOG-15).
- Given a log time of year 1 with an offset of 0 on a machine behind UTC, or of the end of year 9999 on one ahead of it, when it is read, then every poll fails with an `OverflowError` until the line is replaced (R-LOG-57).
- Given a first log line that is valid and a second that fails the poll, when polls go on, then the first line is added again at every poll (R-LOG-61).
- Given a log time `0001-01-01T00:00:00` with no offset, when it is read, then it is dropped with no entry and no failed poll (R-LOG-58).
- Given a month file the tracker cannot read, when an entry for its month arrives, then a new file holding only that entry replaces it; given a folder of that name, then every poll fails until it is removed; given a symbolic link, then it is replaced by a regular file and the target is left alone (R-LOG-59, R-LOG-60).
- Given a file of only newlines, or of only spaces, when an entry is added, then the text is kept and the day section follows after a blank line (R-LOG-02).
- Given a session that ends while the month file is not valid UTF-8, when the file is fixed, then no final entry ever appears (R-LOG-62).
- Given a session whose title is only spaces and a log line that is only whitespace, when it is read, then the line is `- HH:MM · ` with a trailing space (R-LOG-06).
- Given a day whose heading is followed by a blank line and then a block, when the briefing runs, then a second block is added under the heading (R-LOG-25).
- Given a `HOME` that is unset or names a missing folder, when `bin/worklog-digest` runs, then it exits 1 and `claude` is not started (R-LOG-63).
- Given a month file that is not UTF-8, when a log line for that month is read, then every poll fails until the file is valid, and then the entry appears (R-LOG-14).
- Given a title set after an entry was written, when later lines are read, then they carry the new title and the old entry is unchanged (R-LOG-17).
- Given a record body `Bumped v1.2 to v1.3 today`, when the session finishes, then the lead is the whole text (R-LOG-20).
- Given a published copy whose body was edited by hand, when the session finishes, then the final entry quotes the edited text; given a copy with no body left, then the entry has no `(record: ...)` (R-LOG-21).
- Given a day that already has a block, when the briefing runs again that day, then the file is unchanged (R-LOG-25).
- Given a day whose heading is the last line of the file, when the briefing runs, then the block follows it with no blank line after, and the first entry after it comes after a blank line (R-LOG-22, R-LOG-26).
- Given a session whose title changed and a month that changed, when its record is rewritten, then the same file is overwritten with the new title and `updated` (R-LOG-30).
- Given `record_path` `../escape.md` in `tracker.json`, when the record changes, then the path is derived afresh and nothing is written outside the work-log directory; given `records/../inside.md`, then `inside.md` is written (R-LOG-31).
- Given two sessions with the same title, the same day and ids that start alike, when both publish a record, then there is one file, holding the later one (R-LOG-56).
- Given a record with `weight: [major]` written by hand, when it is published, then no `weight` line appears (R-LOG-34).
- Given a file where `records/` should be, when a record is published, then each poll logs `record sync failed for <key>: ...` until the file is removed (R-LOG-36).
- Given `2026-03.md` and `2026-04.md` and a clock in March, when the tracker polls, then neither is pending (R-LOG-37).
- Given the first of a month that falls on a Sunday, when the tracker polls, then the banner shows at once and the notification comes at 09:00 on Monday (R-LOG-42).
- Given a `digest.json` dated tomorrow, when a month is pending, then the notification is sent and the file rewritten with today (R-LOG-44).
- Given `digest.json` is a folder, when the notification is sent, then the failure is logged and no second notification follows that day (R-LOG-44).
- Given `2025-13.md`, when the snapshot is requested, then the answer is 500 (R-LOG-46).
- Given `worklog-digest year`, then it prints `usage: worklog-digest year YYYY` and exits 2 (R-LOG-50).
