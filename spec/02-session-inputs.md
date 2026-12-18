# 02. Session inputs

<!-- Specifies how the tracker learns about sessions: the Claude Code hook (bin/cc-hook), the agent-state command,
background work read from a transcript, the Claude Code and OpenCode collectors, and the OpenCode plugin.
Tests: conformance/test_02_session_inputs.py. Where a session's files live, key syntax, atomic writes, the facts
model and the shared limits are in 01-storage.md; this stage refers to its rules by ID instead of repeating them. -->

## Purpose

A session reaches the tracker three ways. A Claude Code session reports what it is doing through hook events that
`bin/cc-hook` turns into `facts.json`. An agent in either harness describes its work through `bin/agent-state` (Claude
Code) or the plugin's tools (OpenCode), which write the agent-written files. And the tracker itself asks OpenCode for the
state of its sessions with `opencode api get`. This stage specifies each of those inputs, how the hook decides from a
transcript that background work is still out, how the tracker decides a Claude Code process is gone, and how OpenCode
sessions become facts. What the tracker then does with the facts (alerts, reminders, cleanup, the work log) belongs to
later stages; so does every use of an agent-written title or summary other than on the dashboard row (notifications
and the work log show a title too, and are specified with the stages that build them).

## Interfaces

### Environment

| Variable | Read by | Meaning |
|---|---|---|
| `AGENT_TRACKER_STATE_DIR` | `bin/cc-hook`, `bin/agent-state`, `tracker.py`, the plugin | State directory (R-STO-01). The plugin uses a non-empty value exactly as written (R-SES-108) |
| `AGENT_TRACKER_IGNORE` | `bin/cc-hook` | `1` makes the hook ignore every event (R-STO-87) |
| `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` | `bin/cc-hook` | `1` is the hook's evidence that Claude Code writes no tab title of its own (R-STO-85, R-SES-21) |
| `AGENT_TRACKER_TEST_DIR` | `bin/cc-hook`, `bin/agent-state`, `tracker.py` | Test mode (R-STO-71); the plugin does not read it (R-SES-119) |
| `PATH` | `bin/cc-hook`, `tracker.py` | `ps` (hook and collector) and `opencode` (collector) are found through it |
| `HOME` | everything | `~` expands to it; the plugin's default state directory is under it |

### Files

| Path | Written by | Read by | Contents |
|---|---|---|---|
| `<state dir>/cc-<id>/facts.json` | `bin/cc-hook` | the Claude Code collector | Facts of a Claude Code session (Formats; model in 01-storage.md) |
| `<state dir>/cc-<id>/.lock` | `bin/cc-hook` | `bin/cc-hook` | Lock held while an event is applied (R-SES-19) |
| `<state dir>/.procs/<pid>.json` | `bin/cc-hook` | `bin/cc-hook` | R-STO-12, R-STO-85, R-STO-86, R-SES-21, R-SES-22, R-SES-23 |
| the event's `transcript_path` | Claude Code | `bin/cc-hook` | JSONL conversation transcript, read at a `Stop` (Background work) |
| `<state dir>/<key>/{title.txt, summary.txt, log.jsonl, record.md, done.json, release-notes.json}` | `bin/agent-state`, the plugin | the tracker | R-STO-15 to R-STO-17 and this stage |
| `<state dir>/oc-<id>/facts.json` | the tracker | the tracker | Facts of an OpenCode session (R-SES-99) |
| `<app root>/skill/agent-state/SKILL.md.in` | the release | the installer | The skill that tells agents when and how to report (R-SES-125) |
| `<app root>/opencode-plugin/index.js`, `package.json` | the release | OpenCode | The plugin |

### Commands

- `bin/cc-hook`: one hook event as a JSON object on standard input. It prints nothing but the `SessionStart` answer
  (R-SES-20, R-SES-17) and always exits 0 (R-STO-88). Claude Code runs it directly, so the hook's
  parent process is Claude Code itself; the hook runs `ps -o lstart= -p <parent pid>` and, at most once per process,
  `ps -o etime= -p <parent pid>`, each given 2 seconds to answer.
  The event fields it reads are `session_id`, `hook_event_name`, `agent_id`, `cwd`, `source`, `prompt`, `tool_name`,
  `last_assistant_message` and `transcript_path`.
- `bin/agent-state <cmd> <key> ...`: prints its result line on stdout and exits 0, or prints its refusal on stderr and
  exits 2 (1 for an unknown session, R-STO-28; any other failure exits non-zero, R-SES-27). Result lines and
  usage text are in R-STO-82 and 01-storage.md Formats.
- `opencode api get <path>`: run by the tracker, found through `PATH`, once for every request the OpenCode collector
  makes (R-SES-64). Its standard output is read as JSON.

### Fields read from `GET /api/state`

`sessions[]`: `key`, `harness`, `title`, `state`, `kind`, `needs`, `prompt`, `dir`, `summary`, `lifecycle`, `section`,
`waiting_since`. `health`: `oc_reachable`, `oc_error`. The rest of the snapshot belongs to the dashboard stage.

## Rules

### Claude Code hook: which events count

- **R-SES-01** `bin/cc-hook` reads all of standard input as one JSON object, the hook event. Input that is empty, is not JSON, or is JSON of another type than an object has no effect: no output, exit 0, no file touched.
- **R-SES-02** An event has an effect only when it has a string `session_id` for which `cc-<session_id>` is a valid session key (R-STO-26, R-STO-29), a string `hook_event_name` that is exactly one of `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Stop`, `SessionEnd`, no truthy `agent_id`, and `AGENT_TRACKER_IGNORE` other than `1` (R-STO-87). Any other event (another or non-string name, a lowercase `stop`, a session id of the wrong type, a subagent's event) prints nothing and creates no folder, lock, facts or `.procs` record; a subagent's `SessionStart` prints no context.
- **R-SES-03** A falsy `agent_id` (`""`, `null`, `0`, `false`, `[]`) does not make an event a subagent's: the event is applied.

### Claude Code hook: what each event records

Every applied event reads the session's `facts.json` (R-SES-16), changes the facts as below and writes the file.

- **R-SES-04** `SessionStart` sets `state` `waiting` and `kind` `turn-ended`, unless its `source` is exactly `compact`, which leaves `state` and `kind` as they were. For that, a recorded `state` that is missing or `null` counts as `waiting` and a missing `kind` as `turn-ended` (a recorded `kind` of `null` stays `null`): a first event with source `compact` leaves the defaults of a new session, `waiting` and `turn-ended`, and facts of a running session that lack `kind` come out `running` with `turn-ended`. A missing or other `source` (`startup`, `resume`, `clear`) resets them, so a resumed session that was running is waiting again.
- **R-SES-05** `SessionStart` records the hook's parent process: `pid` is its process id and `pid_start` is what `ps -o lstart= -p <pid>` printed, surrounding whitespace removed (`""` when `ps` fails, takes more than 2 seconds or prints nothing). A `SessionStart` replaces both, so a session resumed from a new process follows the new process.
- **R-SES-06** Any other event than `SessionStart` and `SessionEnd` records `pid` and `pid_start` the same way only when the facts have no `pid` (missing, `null` or `0`); once a `pid` is recorded those events leave both unchanged. `SessionEnd` never records them.
- **R-SES-07** `UserPromptSubmit` sets `state` `running` and `kind` `null`.
- **R-SES-08** `UserPromptSubmit` stores the event's `prompt` as `prompt` (cut as R-STO-88 says) only when the facts have no truthy `prompt`: the first non-empty prompt of the session is kept and no later one replaces it, not even after a `SessionStart`. A falsy `prompt` (missing, `null`, `false`, `0`, `[]`, `{}` or `""`) stores `""`, so a later prompt can still fill it. Any other value that is not a string is stored as the text Python's `str()` gives it (`5` is `"5"`, `true` is `"True"`).
- **R-SES-09** `PreToolUse` for a `tool_name` of exactly `AskUserQuestion` sets `waiting` with `kind` `question`; for any other tool, or none, it sets `running` and `null`.
- **R-SES-10** `PostToolUse` sets `running` and `null`, so a tool finishing after a question or a permission request returns the session to running.
- **R-SES-11** `PermissionRequest` sets `waiting` with `kind` `question` when `tool_name` is exactly `AskUserQuestion` and `permission` for any other tool, or none.
- **R-SES-12** `Stop` sets `waiting` and `turn-ended` (unless background work is out, R-SES-58) and sets `needs` to the event's `last_assistant_message`, cut as R-STO-88 says, replacing the old value: a falsy message (missing, `null`, `false`, `0`, `[]`, `{}` or `""`) leaves `needs` `""`, and any other message that is not a string is stored as `str()` of it.
- **R-SES-13** `SessionEnd` sets `state` `ended` and `kind` `null`. Apart from what every event does (R-SES-15 and R-SES-14) it leaves every fact as it was: `prompt`, `needs`, `pid`, `pid_start` and `title_off` included. A `SessionEnd` that is the first event of a session creates facts with exactly the keys `dir`, `harness`, `kind` (`null`), `needs`, `prompt`, `seq_ns`, `session_id`, `since`, `state` (`ended`) and `updated`, and no `pid`, `pid_start` or `title_off`.
- **R-SES-14** `since` is set to the event's clock time (R-STO-71) when the new `state` differs from the recorded one, or when `since` is missing or `null`; otherwise it is left unchanged: a change of `kind` alone (`waiting`/`question` to `waiting`/`permission`) and a repeated state keep it.
- **R-SES-15** Every applied event also writes `harness` `cc`, `session_id` (the event's), `updated` (the event's clock time), `seq_ns` (R-SES-18) and `dir`: the event's `cwd` when it is truthy (stored as given, whatever its type, so `5` stays `5`), else the `dir` already recorded (a recorded `null` stays `null`), else `""`; a `SessionEnd` does this too. `prompt` and `needs` exist as `""` when never set. Every other key already in the facts (a `title`, a `viewed`, anything) is kept as it was: the hook changes only the keys named in this stage. The folder, with its `.lock` (R-STO-11), is created by the first applied event, and an event writes no other file in it.
- **R-SES-16** A `facts.json` that cannot be read, is not JSON or is not a JSON object is treated as empty: the event is applied to empty facts and the file is replaced.
- **R-SES-17** When anything goes wrong while an event is being applied, the hook prints nothing (a `SessionStart` too: no context), exits 0 and changes nothing. That happens when the state directory cannot be used (it is a regular file, or it cannot be written, so the session folder or lock cannot be created) and when the `seq_ns` stored in `facts.json` is not a number (`null`, a string, a list or an object); a JSON number, fractional or not, and `true` work. Because the file is not replaced, every later event of that session fails the same way until `facts.json` is replaced or removed. Quirk.

### Claude Code hook: ordering and locking

- **R-SES-18** `seq_ns` is the real clock, in nanoseconds since the Unix epoch, read when the hook process starts (R-STO-78). An event whose `seq_ns` is smaller than the one in `facts.json` is stale: nothing is written (no state, `updated`, `pid` or `.procs` change, and no pruning of `.procs` records, R-STO-86), though a stale `SessionStart` still prints its context (R-SES-20). An equal or larger one is applied, and a missing `seq_ns` counts as 0.
- **R-SES-19** The hook holds an exclusive lock on `<state dir>/cc-<id>/.lock` while it reads, decides and writes. It waits up to 1 second for another holder; after that it goes ahead without the lock, still applies the event, prints and exits 0, rather than hang a Claude Code session.

### Claude Code hook: the SessionStart answer

- **R-SES-20** Every `SessionStart` event that passes R-SES-02 and does not fail (R-SES-17), stale ones included, prints on standard output exactly the text of `SessionStart answer` in Formats, with `<key>` replaced by `cc-<session_id>` and no trailing newline: one line of JSON written the way Python's `json.dumps` writes it with its defaults (a space after each `:` and `,`). No other event prints anything. The text tells the agent its key, that it is a top-level tracked session, to follow the `agent-state` skill, and that subagents do nothing.

### Claude Code hook: the tab-title decision

R-STO-85 says when `.procs/<pid>.json` is written and that a record with the same `pid_start` is used as it stands; these rules add the age test and what the verdict covers.

- **R-SES-21** A new `.procs` record is `title_off` true only when `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` is exactly `1` and `ps -o etime= -p <pid>` shows the process at most 300 seconds old: 5 minutes 0 seconds counts as young, 5 minutes 1 second does not. `etime` text is `[[dd-]hh:]mm:ss` (`07:16`, `01:32:25`, `2-03:04:05`), surrounding whitespace allowed; a days prefix is accepted with either one or two groups after it (`0-00:05` is 5 seconds, so young); text that is not made of those groups of digits (a single number, more than three groups, letters), an empty answer, a failed `ps` and a `ps` that takes more than 2 seconds count as old. Other spellings of a number (a sign, underscores, non-ASCII digits) are unspecified. `ps -o etime=` is run only when the variable is `1` and a new record is being made.
- **R-SES-22** The verdict belongs to the process: while the `.procs` record's `pid_start` still matches, every later event, and every other session of that process (a `/clear` or `/resume` starts a new session id in the same Claude Code process), takes `title_off` from the record, true or false, without a new `etime` check, whatever the variable or the process's age is by then. `title_off` in `facts.json` is a copy of the record's value. An event other than `SessionStart` that comes from a different process than the one recorded in the session's facts (its `pid` is not the hook's parent) looks nothing up and writes no record, and leaves `title_off` in the facts as it was.
- **R-SES-23** A `.procs/<pid>.json` that cannot be read, is not JSON or is not a JSON object counts as absent: the verdict is decided anew (R-SES-21) and the file replaced. In a record that is used, only a `title_off` of JSON `true` gives true; any other value (`"yes"`, `1`, `null`, missing) gives false, and the record is left as it is.

### agent-state: arguments

- **R-SES-24** `bin/agent-state` takes `<cmd> <key>` first. Arguments beyond the ones a command uses are ignored for `title`, `summary`, `log`, `done` and `record` (only the first text argument counts); `release-note` takes exactly a ticket and a sentence after the key, and any more or fewer is the usage text (R-STO-82), with nothing written.
- **R-SES-25** The checks run in this order, the first that fails ending the command: command known and key present (usage, exit 2); key syntax (R-STO-28, exit 2); the session's folder exists (exit 1); the command's own arguments (usage, exit 2). A blank text for `title`, `summary` or `log`, and a `record` without its text, are therefore refused only for a session that exists.
- **R-SES-26** `done` writes `done.json` and no other file; a second `done` replaces it with the new time (R-STO-16).
- **R-SES-27** A failure that `bin/agent-state` does not check for ends the command with an exit status other than 0 and 2, nothing on stdout and nothing saved (the reference prints a Python traceback on stderr and exits 1): a session folder that cannot be written. How standard input that is not valid UTF-8 is read for `record -` depends on the interpreter's locale settings and is unspecified.

### agent-state: records

- **R-SES-28** `record <key> <text>` takes the record from its argument; `record <key> -` takes it from standard input, read to its end. After that both are the same: an empty input is refused as a record without frontmatter (R-SES-30).
- **R-SES-29** A record is normalised before it is checked and saved: each CRLF becomes LF and surrounding whitespace is removed (R-STO-15). Leading blank lines before the opening `---` are therefore allowed, the length limit counts the normalised text, and the saved file ends with exactly one newline.
- **R-SES-30** A record without frontmatter is refused with the single reason `missing frontmatter: start with a '---' line, end it with another`. Frontmatter is a first line `---`, then at least one line (it may be empty), then a line beginning `---`: the opening marker's own newline cannot also be the one before the closing marker, so `---` directly followed by `---` is not frontmatter. The closing marker may be followed by a newline or by more text on its own line; that text, after the optional newline, starts the body. An opening marker with anything else on its line (`--- `) is not one.
- **R-SES-31** A refused record exits 2, prints nothing on stdout and prints on stderr `record not saved:` and then every reason found, each on its own line starting `- `, in the order of the rules below, ending with a newline. An existing `record.md` is left as it was (even its modification time) and nothing else is written.
- **R-SES-32** Frontmatter lines are `key: value`; a line without a colon is ignored; the line is split at its first colon and key and value are trimmed. A value that begins `[` and ends `]` is a list: its inside is split at commas, each item is trimmed and has quote characters (`'` and `"`) removed from both ends, and items that are blank before the quotes are removed are dropped (a quoted empty item `''` stays, as an empty string). Any other value has quote characters removed from both ends. A key that appears twice keeps its last value, and keys other than `weight`, `outcome`, `tickets`, `repos` and `prs` are allowed and not checked.
- **R-SES-33** When the normalised record is longer than 6000 characters (code points, not bytes) the reason is `record is <n> characters; the limit is 6000`, `<n>` being its length after normalising. Exactly 6000 is allowed.
- **R-SES-34** `weight` must be `major` or `normal`. The value `housekeeping` gives the reason `housekeeping sessions don't write a record; log lines are enough`; any other value, a missing one or a list gives `weight must be major or normal`.
- **R-SES-35** `outcome` must be one of `shipped`, `partial`, `abandoned`, `finding`, `in-progress`; otherwise the reason is `outcome must be one of shipped, partial, abandoned, finding, in-progress`.
- **R-SES-36** `tickets`, `repos` and `prs` are optional; when present each must be a list (`[a, b]` or `[]`), else the reason is `<name> must be a list, e.g. <name>: [PROJ-123]` (one reason per field, in the order `tickets`, `repos`, `prs`, the field's own name in both places). The items of `repos` and `prs` are not checked.
- **R-SES-37** Each item of a `tickets` list must look like `PROJ-123` (a capital letter, then one or more capitals or digits, a hyphen, digits); one reason lists the ones that do not, in order: `not ticket keys: ` followed by them joined by `, ` (an empty item is listed as nothing, so a lone one gives `not ticket keys: `). A `tickets` value that is not a list gets only the reason of R-SES-36.
- **R-SES-38** The text after the frontmatter, trimmed, is the body. An empty body gives the reason `the record has no body`; otherwise, when `weight` is `normal` or `major` and the body has more words than the limit (words are runs of non-whitespace; `normal` 120, `major` 450), the reason is `<weight> records are at most <limit> words; this one has <n>`. Exactly the limit is allowed, and a wrong `weight` skips the word check.
- **R-SES-39** A record with no reason is saved as `record.md` (R-STO-15) and the command prints `record saved`. Nothing but `record.md` is written; publishing it to the work log belongs to a later stage.

### agent-state: release notes

- **R-SES-40** `release-note <key> <TICKET> "<sentence>"` trims both the ticket and the sentence and checks them in this order, every failing check giving its reason: the ticket must look like `PROJ-123` (as for record tickets; reason `ticket must look like PROJ-123`); the sentence must not be empty (`the note is empty`) and otherwise must not contain a line break, `\n` or `\r` (`the note must be one line`); it must be at most 300 characters (`the note is <n> characters; the limit is 300`, `<n>` counting characters after trimming); it must not contain a URL, that is `http://`, `https://` or `www.` starting at a word boundary, in any letter case (`the note must not contain a URL`).
- **R-SES-41** A refused note exits 2, prints nothing on stdout and prints `release note not saved:` and then the reasons, one `- ` line each, on stderr, ending with a newline; nothing is written and an existing `release-notes.json` is left as it was.
- **R-SES-42** An accepted note is stored in `<key>/release-notes.json` as an object keyed by the trimmed ticket, each value `{"text": ..., "written_at": ..., "epoch": ...}` (R-STO-15, R-STO-18, R-STO-83): a note for a ticket replaces that ticket's earlier one and keeps the others. A file that is missing, is not JSON or is not a JSON object is replaced by a new object holding just this note. The command prints `release note saved for <TICKET>`.

### What the tracker shows of what agents write

- **R-SES-43** A Claude Code session's dashboard `title` is its `title.txt` when that has non-blank text (whitespace runs collapsed to single spaces, cut to 80 characters); otherwise the first 60 characters of its recorded `prompt` with whitespace runs collapsed to single spaces and surrounding whitespace removed; otherwise `Claude Code session in <last part of dir>` or `Claude Code session in ?` (R-STO-32). The file is read afresh at every poll. An OpenCode session's `title.txt` wins over OpenCode's own title the same way (R-SES-98).
- **R-SES-44** The dashboard `summary` of a session is its `summary.txt` with surrounding whitespace removed, `""` when the file is missing, read afresh at every poll.
- **R-SES-45** A `done.json` makes the session done at the next poll (its `lifecycle` and `section` read `done`; the rest of done handling belongs to the engine stage). For Claude Code the request is dated by its `epoch` when that is a JSON number, else by its `ts` read as an ISO 8601 time (an offset-less one as local time); a `done.json` with neither a numeric `epoch` nor a readable `ts` is ignored. For OpenCode only a numeric `epoch` counts.

### Background work in the transcript

A transcript is a JSONL file: one JSON object per line, in the order things happened. At every `Stop` the hook reads the file named by the event's `transcript_path` and counts the background agents and workflows launched and not yet reported back. Samples are in Formats.

- **R-SES-46** Every line is looked at as raw text, in order, read as UTF-8 with undecodable bytes replaced; a line ends at a line feed, a carriage return followed by a line feed, or a bare carriage return. A report (R-SES-52) or a stop (R-SES-54) is found in the raw text of any line, JSON or not. A launch needs a line that is a JSON object of the shape the launch rules below describe; a line that is not JSON, is not an object or lacks that shape is no launch and is otherwise skipped. A `transcript_path` that is missing, empty, not a string, unreadable or a directory counts as no background work.
- **R-SES-47** A relative `transcript_path` is read relative to the hook's working directory, and a leading `~` is not expanded (`~/t.jsonl` names a file in a folder called `~`).
- **R-SES-48** An agent launched in the background is a `tool_result` content block (an element of `message.content` with a string `tool_use_id`) on a line whose own `toolUseResult` object has `status` `async_launched`, whatever the block's `is_error` says and whatever call it answers. The launch's ids are the block's `tool_use_id` and the `toolUseResult`'s `agentId` and `taskId` when they are strings, and no others (a `runId` or a `wf_` token in it is not an id).
- **R-SES-49** A `SendMessage` that resumed a finished agent launches it again: a `tool_result` block on a line whose `toolUseResult` object has a string `resumedAgentId` and does not have status `async_launched`; its ids are the block's `tool_use_id` and that agent id. A message queued to a running agent (a result with neither `resumedAgentId` nor `async_launched`) launches nothing.
- **R-SES-50** A `Workflow` call is a `tool_use` block named `Workflow` with a string `id`. A `tool_result` block that answers such a call, appearing later in the file, and is not an error (`is_error` missing or any falsy value; any truthy value, such as `true`, `1` or `"x"`, makes it an error) is a launch whatever its `toolUseResult` holds, unless the line is an agent launch or a resume under the two rules above (those win, and give their own ids). Its ids are the block's `tool_use_id`; when `toolUseResult` is an object, every string value whose key is `task`, `run` or `workflow` followed by `id` or `_id` in any letter case; and every token `wf_` followed by letters, digits and hyphens (so `wf_a_b` gives `wf_a`) that starts at a word boundary (`_wf_x` has none) found in the result when it is a string or, when it is an object, anywhere in its JSON text. A result of another type has only the block's id. A `Workflow` call with no result yet, or with an error result, is not a launch.
- **R-SES-51** A line gives at most one launch, from the first of its `tool_result` blocks that qualifies; the ids of the others are not launch ids. A line's own `<task-notification>` text resolves only launches from earlier lines, so a line that both launches work and quotes a report for it leaves the work out.
- **R-SES-52** A report is a `<task-notification>...</task-notification>` block found in the raw text of a line, whether or not the line is JSON (the text can sit anywhere in the JSON, written with the plain `<` and `>` characters; a literal backslash followed by `n` counts as a line break; a block must open and close on one physical line). A block counts when it contains a `<status>` element whose text, whitespace around it ignored, is made only of letters and underscores in any case (`completed`, `Failed`, `timed_out`). Every launch from an earlier line that has the block's `<task-id>` or its `<tool-use-id>` among its ids is resolved; naming a launch by either element alone is enough. An id is the text of its element with the whitespace around it ignored, and has no whitespace or `<` inside; a block may carry several of each, and a line several blocks, and all their ids count. Quirk.
- **R-SES-53** A block that does not count reports nothing, even when it names a launch: one without a `<status>` element (the event-only lines background monitors send), and one whose status is empty or has anything but letters and underscores in it (`123`, `in-progress`, `done2`).
- **R-SES-54** A stopped task reports too: a line that contains the text `Successfully stopped task` and is a JSON object whose `toolUseResult` object has a string `task_id` and a `message` starting `Successfully stopped task` resolves every earlier launch that has that id among its ids. A stop whose message does not start so (`No task found with ID: ...`), for another id, or on a line that is not JSON, resolves nothing, and the task stays pending.
- **R-SES-55** A report earlier in the file than the launch it names does not resolve that launch. Each launch counts separately: an agent launched, reported and launched again counts once more until a report after its second launch. The number of unresolved launches is what counts.
- **R-SES-56** Not counted as background work: a background `Bash` command, a `Monitor` (their results carry no `async_launched` status), an agent run in the foreground (a result with status `completed`), a line that merely mentions `async_launched` or `resumedAgentId` in plain text, and a launch quoted inside a command's output text. Launches come only from the structured `toolUseResult` of tool results.
- **R-SES-57** A `<task-notification>` block with a status that is only quoted (in a command's output, say) still counts as a report, because the check is on the raw line; a quotation can resolve work early but never adds any.
- **R-SES-58** A `Stop` whose transcript has at least one unresolved launch records `state` `running`, `kind` `background` and `since` the event's clock time, whatever the earlier state; `needs` is still set from the message (R-SES-12). Every such `Stop` sets `since` again, so the wait for background work is timed from the latest `Stop`.
- **R-SES-59** A `Stop` with no unresolved launch, a missing transcript or an unreadable one records `waiting` and `turn-ended`; `since` follows R-SES-14, so the first `Stop` after the work reported sets it.
- **R-SES-60** Only `Stop` reads the transcript: a `PermissionRequest`, `PreToolUse` or other event whose `transcript_path` names unresolved launches records its usual state.
- **R-SES-61** The dashboard shows a session whose last `Stop` left work out as `running` with `kind` `background`, and as `waiting` with `kind` `turn-ended` once a later `Stop` finds nothing out; `background_wait_minutes` (R-STO-66) bounds how long it may stay running.

### Claude Code collector

- **R-SES-62** A session's process is gone when its `state` is not `ended`, its `pid` is a non-zero number, and either no process with that id exists (a signal-0 probe: a process the tracker is not allowed to signal still exists, which is why another user's process counts as alive, R-SES-63) or its `pid_start` is non-empty and `ps -o lstart= -p <pid>` prints non-blank text that differs from it (the id was reused). The session's `state` then reads `gone` and its `kind` `null` on the dashboard, at every poll; the facts file is not changed.
- **R-SES-63** A process that exists but belongs to another user counts as alive, so does one whose `ps` answer is blank, fails or takes more than 2 seconds, one with an empty `pid_start`, and a session with no `pid` or a `pid` of 0, which is never gone. A session whose `state` is `ended` keeps it whatever its process.

### OpenCode collector: requests

Every request is `opencode api get <path>`, run through `PATH`, once per request, its output read as JSON. A poll makes its requests in this order: the session list, tracked sessions that were not listed, the active sessions, forms and permission requests, then message lookups.

- **R-SES-64** The argv of each request is `opencode`, `api`, `get` and the path, nothing else. The tracker never talks to the OpenCode service itself.
- **R-SES-65** Each poll starts with `GET /api/session?parentID=null&limit=100`.
- **R-SES-66** While an answer has a non-empty `cursor.next`, the next page is requested as `/api/session?cursor=<next>&limit=100`, `<next>` percent-encoded with no safe characters (a space is `%20`, a slash `%2F`). The sessions of all pages are used; an id that appears on several pages is kept once, in the place of its first appearance, with the data of its last.
- **R-SES-67** Paging stops, whatever `cursor.next` says, at a page with no rows and at a page whose rows were all last updated before the cutoff (R-SES-86); a page with at least one recent row goes on. Every row of the page counts for this, a subagent's too, and a row with no `time.updated` counts as updated at time 0.
- **R-SES-68** At most 20 pages are requested per poll.
- **R-SES-69** For every tracked session (one that has a `tracker.json` and is not archived, whether from startup or from an earlier poll) whose id was not in the listing, `GET /api/session/<id>` is requested next, `<id>` percent-encoded with no safe characters, one tracked session after the other in no specified order; the `data` it returns is used as a listed session would be, whatever its age or archived time, and such sessions come after all the listed ones.
- **R-SES-70** `GET /api/session/active` follows; the keys of its `data` object are the running sessions. A missing or `null` `data` means none.
- **R-SES-71** For every distinct `location.directory` of the listed sessions that are active, in sorted order, two requests follow: `GET /api/form?location%5Bdirectory%5D=<directory>` and `GET /api/permission/request?location%5Bdirectory%5D=<directory>`, the directory percent-encoded with `/` kept (a space is `%20`, `&` is `%26`). A directory with no active session is not asked about. The `data` of each answer is a list of items with a `sessionID`; the first item for a session wins.
- **R-SES-72** The requests of one poll come in the order above: list pages, tracked fetches, active, then the form and permission requests directory by directory.
- **R-SES-73** The message lookups (R-SES-100, R-SES-101) are the last requests of a poll, after everything else.

### OpenCode collector: failures

- **R-SES-74** If `opencode` cannot be run (not found on `PATH`), the call has failed with the reason `opencode api get failed: <the system's error text>`.
- **R-SES-75** An exit status other than 0 fails the call with `opencode api get <path>: exit <status>: <output>`, `<output>` being standard output and standard error joined with nothing between them, trimmed of surrounding whitespace and then cut to its first 200 characters.
- **R-SES-76** When a call that exited with a status other than 0 has `404` anywhere in its whole output (standard output and standard error, not just the 200 characters shown), it fails as a not-found answer instead, whose reason is just `<path>`. A `404` in the text of an answer that exited 0 means nothing.
- **R-SES-77** Output that is not JSON fails the call with `opencode api get <path>: not JSON`.
- **R-SES-78** A JSON object with a `_tag` key fails the call with `<_tag>: <message>`, each part written as Python's `str()` writes it (`None` for `null`, so `{"_tag": null}` gives `None: ` and `"message": null` gives `<_tag>: None`) and an absent `message` giving nothing; it is a not-found answer when the tag's text contains `NotFound`.
- **R-SES-79** An answer of the wrong shape (a session without an `id`, or without `location.directory` when active, or a `data` of the wrong type) fails the poll with `unexpected OpenCode response: <the Python error's repr>`, for instance `unexpected OpenCode response: KeyError('id')`.
- **R-SES-80** A wrong shape that is only met once the answers are being turned into sessions is not caught as the failure above, for example a `time.viewed` or `time.idle` that is not a number, a permission request whose `resources` is `true`, a number or a list holding something that is not text (a `resources` that is a text or an object does not abort), a form whose `title` is a number, `true` or an object (a text, `null` or a list does not abort), a message lookup whose `data` is not a list of objects (`[5]`, `["x"]`, `{"a": 1}`) or whose first row has a `content` that is not a list of objects (`"abc"`, `[5]`). The whole poll is abandoned: `tracker.log` gets `poll failed: <the error>` (logged as R-STO-49 says, not at every poll), `health` does not change, and no session of any harness, Claude Code ones included, is updated by that poll (after a first poll the dashboard stays empty). The next poll tries again and fails again while the answer stays wrong. Quirk.
- **R-SES-81** A failed call anywhere in the requests of R-SES-65 to R-SES-71 makes the poll unreachable, except a not-found answer to a tracked session's fetch by id (R-SES-91). An unreachable poll logs `OpenCode service unreachable: <reason>` to `tracker.log` once for each distinct reason in a row (another unreachable poll with the same reason adds no line; a different reason adds one; the same wording style as R-PRW-31), reports `health.oc_reachable` `false` and `health.oc_error` as the reason in `GET /api/state`, and changes no OpenCode session: the known ones stay listed with their last state, kind, needs and title, and their facts files are not written.
- **R-SES-82** The next poll that succeeds sets `health.oc_reachable` `true` and `health.oc_error` `""`.
- **R-SES-83** A failed message lookup (R-SES-100, R-SES-101) is not a failure of the poll: that text is `""` and the poll stays reachable.
- **R-SES-84** A request that has not finished after 15 seconds is stopped and counts as failed: the poll is unreachable, with a `health.oc_error` that starts `opencode api get failed: ` and whose system text says it `timed out after 15` seconds.
- **R-SES-126** The next reachable poll after an unreachable poll that logged `OpenCode service unreachable: <reason>` writes the line `OpenCode service reachable again` to `tracker.log` (like R-PRW-32's `gh PR poll recovered`); a reachable poll when no failure was logged writes nothing. A failure logged again with the same reason after a recovery is logged again, because the recovery ended the run.
- **R-SES-127** While `opencode` is `false` in `config.json` (R-STO-94) the OpenCode collector makes no request (no `opencode` process is started) and logs nothing, `health.oc_reachable` is `null` and `health.oc_error` is `""` in `GET /api/state`, and the OpenCode sessions already tracked are treated as during an unreachable poll (R-SES-81, R-ENG-64, R-ENG-102): they keep their last state, kind, needs and title, their facts files are not written, their agent-written files are still read and their buttons still answer, but with no log line and no dashboard notice (R-DSH-133). Switching it back to `true` behaves like a recovery: the next poll asks OpenCode as usual. Switching it off does not end a run of failures (R-SES-81, R-SES-126): after a logged failure, off and on again with the same reason adds no line, and with the service reachable again writes `OpenCode service reachable again`.

### OpenCode collector: which sessions

- **R-SES-85** A listed session is identified by its `id` and its key is `oc-` plus that id (R-STO-92). A session with a truthy `parentID` (a subagent's) is ignored everywhere, in the listing and when fetched by id.
- **R-SES-86** `backfill_days` defaults to 7. The cutoff is the tracker's clock minus that many days of 86400 seconds; a listed session whose `time.updated` (milliseconds since the epoch) is before the cutoff is not picked up unless the tracker already tracks it. A session updated exactly at the cutoff is picked up (at a whole-second tracker clock; with a fractional clock the comparison is floating-point arithmetic and the boundary is unspecified).
- **R-SES-87** `backfill_days` is any JSON number, fractions included (`0.5` is 12 hours). `0` picks up only sessions updated at or after the tracker's clock, and a negative number none that is not already tracked.
- **R-SES-88** `backfill_days` is read once, at startup (R-STO-41): a change made to `config.json` while the tracker runs has no effect.
- **R-SES-89** A listed session whose `time.archived` is truthy is not picked up unless the tracker already tracks it; a tracked session is kept whatever its age or archived time.
- **R-SES-90** A session with no `time.updated` counts as updated at time 0: it is older than any cutoff, so it is picked up only when tracked, and then its `updated` fact is `0.0` and, when waiting with no `time.idle`, its `since` is `0.0`.
- **R-SES-91** A tracked session that is not listed and is not found by id (the fetch answers a not-found answer of R-SES-76 or R-SES-78, or returns a `data` that is `null` or empty, or a session with a `parentID`) is treated as ended by the tracker: its facts are the last ones the tracker knew with `state` `ended` and `kind` `null`.

### OpenCode collector: facts

- **R-SES-92** A session in the `data` of `GET /api/session/active` is `running` with `kind` `null` and `since` `null`, unless a form or a permission request names it.
- **R-SES-93** A form item whose `sessionID` is the session gives `waiting` with `kind` `question` and `since` `null`.
- **R-SES-94** A permission request item whose `sessionID` is the session gives `waiting` with `kind` `permission` and `since` `null`; it wins over a form, and both win over the session being active. An item belongs to the session it names whether or not that session is itself active, but only the directories of R-SES-71 are asked.
- **R-SES-95** A session that is not active and has no pending item is `waiting` with `kind` `turn-ended`; its `since` is `time.idle` divided by 1000 (seconds) when `idle` is present, else `time.updated` divided by 1000. A `since` of `null` makes the tracker wait from the poll's clock time.
- **R-SES-96** For a question `needs` is the form's `title` cut to 600 characters (`""` when it has none).
- **R-SES-97** For a permission request `needs` is `<action> <resources joined by ", ">` trimmed, `permission` standing in for a missing `action`, followed, when the request has a `message`, by ` — ` (a space, an em dash U+2014, a space) and the message; the whole is cut to 600 characters.
- **R-SES-98** The other facts of a session: `harness` `oc`, `session_id` the id, `title` the session's `title`, or `(untitled session)` when it is empty or missing, `dir` its `location.directory` (`""` when missing), `updated` its `time.updated` divided by 1000, `viewed` its `time.viewed` divided by 1000 or `null`, `pid` `null`, `pid_start` `""`, `seq_ns` `0`, `title_off` `false`. The dashboard title is the session's `title.txt` when it has one (R-SES-43), else this `title`.
- **R-SES-99** The tracker writes each OpenCode session's facts to `<state dir>/oc-<id>/facts.json` (Formats), in the format of R-STO-18, without `done_ts`; the file is created by the tracker, with its folder. `title` there is OpenCode's own title.
- **R-SES-100** A session's `prompt` is `""` until fetched and is kept once it has one, also across a restart (the tracker starts from the facts files). The request `GET /api/session/<id>/message?limit=1&order=asc&type=user` is made when the session has no prompt and either it has never been seen by the tracker or its `time.updated` differs from the one seen at the last poll. Only the first row of `data` is looked at, whatever its own `type`: the prompt is its `text` as `str()` writes it, cut to 4096 characters (`""` for no rows or a falsy `text`). A session with no prompt is not asked again until its `time.updated` changes.
- **R-SES-101** The `needs` of a `waiting` `turn-ended` session is looked up with `GET /api/session/<id>/message?limit=1&order=desc&type=assistant` when the tracker holds no `needs` for it and either it was not `waiting` and `turn-ended` at the last poll, or it has never been seen, or its `time.updated` changed. A session that was `waiting` and `turn-ended` at the last poll carries its `needs` over, so one that has text is not asked again until it has run in between. A running or question or permission session has the `needs` of R-SES-96 or R-SES-97, or `""` when running.
- **R-SES-102** Only the first row of `data` is looked at, whatever its own `type`. The text of the reply is the `text` of the last part of that row's `content` whose `type` is `text` and whose `text` is not empty, as `str()` writes it, cut to 600 characters; `""` when there is none.
- **R-SES-103** At most 10 sessions per poll are given message lookups (a session needing the prompt, the reply or both counts once, in listing order). The others get theirs only when their `time.updated` next changes: a session that missed its lookup in its first poll shows `prompt` and `needs` `""` until then.

### OpenCode plugin

The plugin is `opencode-plugin/index.js`, an ECMAScript module whose default export is `{id: "agent-tracker", setup(ctx)}`, in a folder whose `package.json` declares a module (Formats). OpenCode runs `setup` once per project location. Nothing here talks to the tracker: the tracker reads the files.

- **R-SES-104** `opencode-plugin/package.json` has `name` `agent-tracker-opencode`, `private` true and `type` `module`.
- **R-SES-105** The module's default export is an object whose `id` is `agent-tracker` and whose `setup` is an asynchronous function taking the plugin context.
- **R-SES-106** `setup(ctx)` registers six tools by calling `ctx.tool.transform` with a callback that receives an editor whose `add` takes `{name, description, input, execute}`, and one command by calling `ctx.command.transform` the same way. The tool names, descriptions and input schemas are exactly those of `Registered tools` in Formats, in that order; the command is named `done` with the description `Tell the agent tracker this session is finished`. Setting up writes nothing.
- **R-SES-107** A tool's `execute(input, context)` acts on `context.sessionID` and answers an object whose only key is `content`, holding the message of the rules below. The command's `execute({sessionID})` does what `agent_state_done` does and answers nothing.
- **R-SES-108** The state directory is, in this order: the value of `AGENT_TRACKER_STATE_DIR` when it is not empty, used exactly as written (no trimming, no `~` expansion; a relative one is relative to the working directory); else the `state_dir` of `<app root>/local.json` when it is a string with a non-blank character, trimmed, with a leading `~` (alone, or followed by `/`) replaced by the home directory (`~other` is left as written); else `<home>/.agent-tracker/states`. `<app root>` is the real path of the directory above the plugin's folder, and `<home>` is the `HOME` of the process.
- **R-SES-109** A session id whose text is not made only of `A-Z a-z 0-9 _ -` (a path, an empty id, one with a trailing newline, a dot, a non-ASCII letter) is answered `ignored: bad session id` by every tool, and nothing is created.
- **R-SES-110** The lookup of R-SES-112 is made before the id is checked, with the id as given, bad ones included: a bad id whose lookup answers a `parentID` is answered `ignored: subagent sessions are not tracked`, and only a bad id whose lookup does not is answered `ignored: bad session id`.
- **R-SES-111** A call whose `sessionID` is missing, `null` or not a string is not refused: the id is its JavaScript text, so the folder is `oc-undefined`, `oc-null` or `oc-5` (and the `done` command given an empty argument object writes `oc-undefined/done.json`). Several unrelated sessions can therefore end up sharing a folder. Quirk.
- **R-SES-112** Before writing, the plugin asks `ctx.session.get({sessionID})` (it returns the session object itself, not `{data: ...}`) once per session id (the answer is remembered for the life of that `setup`); when the answer has a truthy `parentID`, every tool and the command write nothing, not even the folder, and the tools answer `ignored: subagent sessions are not tracked`. When the lookup throws, the session counts as top-level.
- **R-SES-113** Files are written in `<state dir>/oc-<session id>/`, a folder the plugin creates, with its parents, when missing, even though the tracker has not seen the session yet (`bin/agent-state` refuses such a session, R-STO-28). The folder is made before the text or record is checked, for every tool but `agent_state_release_note` (which checks first): a refused record and an `ignored: empty text` leave an empty `oc-<id>` folder behind, a refused release note makes none, and neither does a bad id or a subagent. Quirk.
- **R-SES-114** When a write fails (the state directory cannot be created, say), the tool answers `could not write tracker state: <the error's message>` instead of throwing.
- **R-SES-115** For `agent_state_title`, `agent_state_summary` and `agent_state_log` the `text` input (a missing or `null` one counts as empty, and one that is not a string is turned into JavaScript's text for it, so `5` is `5`) is trimmed and cut to its first 500 UTF-16 code units, JavaScript's `slice`; empty after that, the answer is `ignored: empty text` and no file is written. Unlike `bin/agent-state`, which counts code points and trims Python's whitespace, a character outside the Basic Multilingual Plane counts as two and can be split by the cut (it then leaves a lone surrogate; written to `log.jsonl` as `\ud83d` and to a text file as U+FFFD), and trimming and splitting use JavaScript's whitespace (U+FEFF counts; U+001C to U+001F and U+0085 do not). The answers are `title saved`, `summary saved` and `logged`.
- **R-SES-116** `agent_state_title` writes `title.txt` with the text split on whitespace and rejoined with single spaces, cut to 80 UTF-16 code units and trimmed again, plus a newline; it replaces the last title. Quirk.
- **R-SES-117** `agent_state_summary` writes `summary.txt` with the trimmed, cut text, inner whitespace kept, plus a newline; it replaces the last summary.
- **R-SES-118** `agent_state_log` appends to `log.jsonl` one line `{"ts":"<time>","text":"<text>"}` plus a newline, written compactly (no space after `:` or `,`, non-ASCII characters as themselves, quotes escaped), where `<time>` is the current time in UTC with milliseconds and a trailing `Z` (`2026-03-03T10:00:00.123Z`). The tracker's work-log reader rejects a timestamp with a trailing `Z` before Python 3.11 (R-STO-23), so on such an interpreter the lines the plugin appends are consumed without producing a work-log entry; from 3.11 on they do.
- **R-SES-119** The plugin reads the real clock, not the test-mode clock (R-STO-71): its stamps are the machine's current time whatever `AGENT_TRACKER_TEST_DIR` holds.
- **R-SES-120** `agent_state_record` checks its `text` with the same rules, reasons and order as `bin/agent-state record` (R-SES-29 to R-SES-38; the plugin's word count splits on JavaScript's whitespace, which treats a few unusual space characters differently from the command) and answers `record not saved:` followed, for each reason, by a newline and `- <reason>` (no trailing newline); with no reason it writes `record.md` as `bin/agent-state record` does (CRLF to LF, trimmed, one newline) and answers `record saved`. A missing `text` counts as empty.
- **R-SES-121** `agent_state_release_note` takes `ticket` and `text`, trims both and checks them with the reasons of R-SES-40 (the plugin's check for a URL in the text puts its word boundary in front of `http://`, `https://` or `www.` using ASCII letters and digits only, so `éwww.x.test` is refused by the plugin and accepted by `bin/agent-state`); it answers `release note not saved:` followed by a newline and `- <reason>` for each (no trailing newline), or writes `release-notes.json` and answers `release note saved for <TICKET>`. The file is an object keyed by ticket whose values hold `text`, `written_at` (the time as in R-SES-118) and `epoch` (Unix time in seconds, with milliseconds), in that order, written with 2-space indentation and a trailing newline; a ticket's note replaces its earlier one and keeps the others, and a file that is not a JSON object is replaced.
- **R-SES-122** `agent_state_done` and the `done` command write `done.json` as one line `{"ts":"<time>","epoch":<seconds>,"by":"agent"}` plus a newline (the time as in R-SES-118); the tool answers `marked done`. Neither looks at any input, and both work for a session whose folder does not exist yet.
- **R-SES-123** Each file other than `log.jsonl` is replaced whole, so a reader sees the old or the new content (the reference writes `<name>.tmp-<pid>-<milliseconds>` in the same folder and renames it over the target); no temporary file is left behind. `log.jsonl` is appended in place.
- **R-SES-124** The plugin's files are created with mode `0644`, and `log.jsonl` with `0666`, each filtered by the process's umask (with umask 022 all are `0644`; with 077 all are `0600`). The folders it creates are `0777` filtered the same way (`0755` at umask 022, `0700` at 077).

### The skill

- **R-SES-125** `skill/agent-state/SKILL.md.in` begins with the front matter of Formats, and uses `@AGENT_STATE@` wherever the command's path is meant (the installer fills it in). It names the six OpenCode tools and the `/done` command, and carries the four rows of `The skill's how-to-report table` in Formats word for word (they hold the Claude Code command for `title`, `summary`, `log` and `done`, the record command with its quoted heredoc, the release-note command, and the instruction to skip reporting when the key line is not visible). It also states the limits an agent must respect: a title of at most 80 characters, a log line of at most 40 words, a record of at most 450 words (`major`) or 120 (`normal`), a release note under about 25 words. The text must contain these exact strings (the tests look for them): `Top-level sessions only` (the opening statement that a subagent does nothing), `Agent-tracker key` (where the key comes from), `At most 80 characters` (title), `≤ 40 words` (log line), `≤ 450 words` and `≤ 120 words` (record, `major` and `normal`) and `under about 25 words` (release note). Around them the body has a `## What to report` list with one entry each for title (set once the task is understood, again only if the task changes), summary (once, then at milestones; it overwrites; describes the real task rather than the prompt's wording), log (one past-tense line per accomplishment, never progress chatter, housekeeping or secrets), record (frontmatter keys and the shape of R-SES-29 to R-SES-36; the first sentence is the headline; updated before done; skipped for housekeeping-only sessions; the example record), release note (one plain sentence per merged ticket, no PR numbers or links; a refused note is fixed and resent) and done (only when the user confirms or says `/done`, after the record is current), then a `## Never` list (park, prioritise or delete, touch another session's files, block on a failed call; a refused record is fixed and resent). That structure is what decides whether agents report, so a rebuild keeps it; the wording around the required strings is free.

## Formats

Fixtures are generic.

### SessionStart answer

One line, no trailing newline (shown wrapped here; `<key>` is `cc-<session_id>`):

```
{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "Agent-tracker key: `<key>`. This is a top-level session tracked by the agent tracker. Follow the `agent-state` skill (title and summary at the start, summary again at milestones, one work-log line per accomplishment, done when the user confirms the task is finished). Subagents: do nothing."}}
```

### `facts.json` after a `Stop` (Claude Code, as the hook writes it)

```json
{
  "dir": "/work/widgets",
  "harness": "cc",
  "kind": "turn-ended",
  "needs": "Should I also update the docs?",
  "pid": 41234,
  "pid_start": "Tue Mar  3 09:59:00 2026",
  "prompt": "Fix the widget",
  "seq_ns": 1797438295888414000,
  "session_id": "0b9c1f3e-1111-2222-3333-444455556666",
  "since": 1772532000.0,
  "state": "waiting",
  "title_off": false,
  "updated": 1772532000.0
}
```

### Transcript lines

Each sample is one line of the file (long ones wrapped here). An agent run in the background is launched (a `tool_use`, then its result) and reports back as a notification, in either of two shapes. Ids are made up.

```
{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_01", "name": "Agent", "input": {"description": "Check the widget tests", "prompt": "Run the widget tests"}}]}}
{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01", "is_error": false, "content": "Async agent launched"}]}, "toolUseResult": {"isAsync": true, "status": "async_launched", "agentId": "agent-a1", "description": "Check the widget tests", "prompt": "Run the widget tests"}}
{"type": "attachment", "attachment": {"type": "queued_command", "prompt": "<task-notification>\n<task-id>agent-a1</task-id>\n<tool-use-id>toolu_01</tool-use-id>\n<output-file>/tmp/agent-a1.output</output-file>\n<status>completed</status>\n<summary>Widget tests pass</summary>\n</task-notification>"}}
{"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>\n<task-id>agent-a1</task-id>\n<output-file>/tmp/agent-a1.output</output-file>\n<status>completed</status>\n<summary>Widget tests pass</summary>\n</task-notification>"}
```

A resumed agent, a workflow launch and a stopped task:

```
{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_02", "is_error": false, "content": "Resuming agent"}]}, "toolUseResult": {"success": true, "message": "Resuming agent agent-a1", "resumedAgentId": "agent-a1"}}
{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_03", "name": "Workflow", "input": {"description": "Check the widget tests", "prompt": "Run the widget tests"}}]}}
{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_03", "is_error": false, "content": "done"}]}, "toolUseResult": {"taskId": "wf_check-1", "status": "running"}}
{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_04", "is_error": false, "content": "stopped"}]}, "toolUseResult": {"message": "Successfully stopped task: task-9 (check widgets)", "task_id": "task-9"}}
```

A background command's result (not counted), and a notification without a status (reports nothing):

```
{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_05", "is_error": false, "content": "started"}]}, "toolUseResult": {"stdout": "", "stderr": "", "interrupted": false, "backgroundTaskId": "bash-1"}}
{"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>\n<task-id>mon-1</task-id>\n<event>widgets built</event>\n</task-notification>"}
```

### Record: accepted and refused

Accepted (`agent-state record cc-... -` with this on standard input); saved as `record.md`, answer `record saved`:

```
---
weight: normal
outcome: shipped
tickets: [ECHO-123]
repos: [testorg/widgets]
prs: [testorg/widgets#12]
---
Fixed the widget loader so it retries once.
```

A record with `weight: housekeeping`, `outcome: done`, `tickets: [echo-1]` and nothing after the frontmatter prints on stderr and exits 2:

```
record not saved:
- housekeeping sessions don't write a record; log lines are enough
- outcome must be one of shipped, partial, abandoned, finding, in-progress
- not ticket keys: echo-1
- the record has no body
```

### Release note: refused and accepted

`agent-state release-note cc-... proj-1 "see https://example.test"` prints on stderr and exits 2:

```
release note not saved:
- ticket must look like PROJ-123
- the note must not contain a URL
```

After `release-note cc-... ECHO-123 "Widgets now retry once."` the session's `release-notes.json` is:

```json
{
  "ECHO-123": {
    "epoch": 1772532000.0,
    "text": "Widgets now retry once.",
    "written_at": "2026-03-03T10:00:00+00:00"
  }
}
```

### OpenCode answers the collector reads

A session list page (`GET /api/session?parentID=null&limit=100`); `cursor.next` is `null` on the last page:

```json
{"data": [{"id": "ses_abc123", "title": "Fix the widget", "time": {"created": 1772531500000, "updated": 1772531900000, "idle": 1772531940000, "viewed": 1772531970000}, "location": {"directory": "/work/widgets"}}], "cursor": {"next": null}}
```

Active sessions (`GET /api/session/active`): `{"data": {"ses_abc123": {"type": "running"}}}`. A session by id (`GET /api/session/ses_abc123`): `{"data": {<one session as above>}}`.

Forms and permission requests (`GET /api/form?location%5Bdirectory%5D=/work/widgets`, `GET /api/permission/request?location%5Bdirectory%5D=/work/widgets`):

```json
{"location": {}, "data": [{"id": "f1", "sessionID": "ses_abc123", "title": "Which environment?", "fields": []}]}
{"location": {}, "data": [{"id": "r1", "sessionID": "ses_abc123", "action": "edit", "resources": ["/work/widgets/loader.py"], "message": "Allow the edit?"}]}
```

Messages (`GET /api/session/ses_abc123/message?limit=1&order=asc&type=user`, then `...&order=desc&type=assistant`):

```json
{"data": [{"type": "user", "text": "Fix the widget loader"}]}
{"data": [{"type": "assistant", "content": [{"type": "reasoning", "text": "hmm"}, {"type": "text", "text": "Shall I also update the docs?"}]}]}
```

A not-found answer is exit status 1 with `404` in its output, or a JSON object such as `{"_tag": "NotFound", "message": "session not found"}`.

### `facts.json` of an OpenCode session (written by the tracker)

```json
{
  "dir": "/work/widgets",
  "harness": "oc",
  "kind": "turn-ended",
  "needs": "Shall I also update the docs?",
  "pid": null,
  "pid_start": "",
  "prompt": "Fix the widget loader",
  "seq_ns": 0,
  "session_id": "ses_abc123",
  "since": 1772531940.0,
  "state": "waiting",
  "title": "Fix the widget",
  "title_off": false,
  "updated": 1772531900.0,
  "viewed": 1772531970.0
}
```

### Plugin files

`oc-<id>/done.json` is one compact line: `{"ts":"2026-03-03T10:00:00.123Z","epoch":1772532000.123,"by":"agent"}`.
`oc-<id>/log.jsonl` has lines like `{"ts":"2026-03-03T10:00:00.123Z","text":"Fixed the widget loader."}`.
`oc-<id>/release-notes.json`:

```json
{
  "ECHO-123": {
    "text": "Widgets now retry once.",
    "written_at": "2026-03-03T10:00:00.123Z",
    "epoch": 1772532000.123
  }
}
```

`opencode-plugin/package.json`:

```json
{
  "name": "agent-tracker-opencode",
  "version": "1.3.0",
  "private": true,
  "type": "module",
  "description": "OpenCode server plugin for the agent tracker: agent_state_* tools and a /done command."
}
```

### Registered tools

The `description` and `input` schema of each tool, in registration order:

```json
[
  {
    "name": "agent_state_title",
    "description": "Agent tracker: set this session's title, a short name for the real task (at most 80 characters, e.g. 'Checkout rate-limit question (PROJ-123)'). Shown on the dashboard and in the work log in place of the prompt-derived title. Set it once the task is understood. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "Plain text, at most 500 characters."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_summary",
    "description": "Agent tracker: record a 1-2 sentence present-tense summary of what this session is doing and for which ticket or repo. Overwrites the previous summary. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "Plain text, at most 500 characters."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_log",
    "description": "Agent tracker: add one work-log line for something just accomplished (past tense, one or two sentences, at most 40 words; say why it mattered when that isn't obvious). Not progress chatter or housekeeping (status page updated, branch deleted, rebased). Never secrets or tokens. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "Plain text, at most 500 characters."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_record",
    "description": "Agent tracker: save this session's review record (overwrites the last one). Markdown, at most 6000 characters: a frontmatter block (weight: major|normal, outcome: shipped|partial|abandoned|finding|in-progress, optional tickets/repos/prs as [a, b] lists), then paragraphs whose first sentence is the headline. Write it at milestones and before done; housekeeping-only sessions write none. See the agent-state skill. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "The whole record, frontmatter included."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_release_note",
    "description": "Agent tracker: when a PR you worked on merges, save one plain-words sentence on what its ticket's merged work changes, for a manager (under about 25 words; no PR numbers, links or jargon). It shows on the dashboard's 'not yet in prod' card. The latest note for a ticket wins, so cover everything merged on it so far. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "ticket": {
          "type": "string",
          "description": "The Jira key, e.g. PROJ-123."
        },
        "text": {
          "type": "string",
          "description": "One sentence, at most 300 characters, no links."
        }
      },
      "required": [
        "ticket",
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_done",
    "description": "Agent tracker: mark this session finished. Call it only when the user confirms the task is finished, or says /done. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {},
      "additionalProperties": false
    }
  }
]
```

### The skill's front matter

```
---
name: agent-state
description: "Use in every top-level Claude Code or OpenCode session (never a subagent) to report to the agent tracker: a short title and summary once the task is understood, the summary again at milestones, one work-log line per accomplishment, a release-note sentence when a PR merges, and done when the user confirms the task is finished or says /done."
---
```

### The skill's how-to-report table

The `## How to report` table of the skill, which the skill must contain word for word:

```
| Harness | How |
|---|---|
| OpenCode | Call the tools `agent_state_title`, `agent_state_summary`, `agent_state_log`, `agent_state_record`, `agent_state_done` (and `agent_state_release_note`, see the Release note row). No key needed. `/done` does the same as `agent_state_done`. |
| Claude Code | Run `@AGENT_STATE@ <title\|summary\|log\|done> <key> "<text>"` via Bash. The key (`cc-<session id>`) is in the `SessionStart` context line "Agent-tracker key: …". If you can't see that line, skip reporting rather than guess a key. |
| Record (Claude Code) | Run `@AGENT_STATE@ record <key> - <<'EOF' … EOF` via Bash, with the record between the heredoc lines. The heredoc must be quoted (`'EOF'`) so `$` and backticks survive. The `-` means "read the text from stdin". In OpenCode, call `agent_state_record`. |
| Release note | Run `@AGENT_STATE@ release-note <key> <TICKET> "<sentence>"` via Bash. In OpenCode, call `agent_state_release_note`. |
```

## Edge cases

- Given a hook event with `agent_id` `"sub-1"`, when it is a `SessionStart`, then nothing is written and nothing printed; given `agent_id` `""`, it is applied (R-SES-02, R-SES-03).
- Given a running session, when a `SessionStart` with `source` `compact` arrives, then it stays running; with `resume` it becomes waiting again (R-SES-04).
- Given a first prompt of `""`, when a second prompt arrives, then the second is stored; given a stored prompt, no later prompt replaces it (R-SES-08).
- Given a `PreToolUse` for `AskUserQuestion` and then a `PostToolUse`, then the session is waiting with `question` and then running with `null` (R-SES-09, R-SES-10).
- Given a `Stop` with no `last_assistant_message`, then `needs` is `""` (R-SES-12).
- Given a `facts.json` whose `seq_ns` is larger than the event's, when a `Stop` arrives, then the file is left alone; for a `SessionStart` the context is still printed (R-SES-18).
- Given another process holding the session's lock for longer than a second, when an event arrives, then it waits about a second, then applies the event (R-SES-19).
- Given a process 301 seconds old and the variable set to `1`, when its first event arrives, then `title_off` is false and stays false for the process's later sessions (R-SES-21, R-SES-22).
- Given `agent-state title cc-missing "  "`, then exit 1 (unknown session), not usage; given `agent-state title KEY "  "` for an existing session, then usage and exit 2 (R-SES-25).
- Given a record that is only `---` on two lines with nothing between, then it is refused as having no frontmatter (R-SES-30).
- Given a record whose closing marker is followed by text on its own line, then that text is the start of the body (R-SES-30).
- Given a record of exactly 6000 characters after trimming, then it is saved; 6001 is refused with `record is 6001 characters; the limit is 6000` (R-SES-33).
- Given a record with `weight: huge` and 500 words, then the only reason is the weight (R-SES-38).
- Given a note of `www.example.test`, then it is refused as containing a URL; `awww.example` is not (R-SES-40).
- Given a transcript with a launched agent and its notification before the launch line, then the agent is still out (R-SES-55).
- Given a launch and a later line quoting its `<task-notification>` with a status, then the work counts as reported (R-SES-57).
- Given a transcript with a corrupt line between two good ones, then the good lines still count (R-SES-46).
- Given a `Stop` with a transcript path that is a directory, then the session waits for the user (R-SES-46).
- Given a session whose recorded process exists but whose start time differs, when polled, then it reads `gone` (R-SES-62).
- Given a session with no `pid`, then it is never gone (R-SES-63).
- Given a second page whose sessions are all older than the cutoff, then no third page is requested (R-SES-67).
- Given a tracked session that the service answers `404` for, then its row reads `ended` and the poll stays reachable (R-SES-91, R-SES-81).
- Given `opencode` exits 3 printing `boom` on stdout and ` bad` on stderr, then `health.oc_error` is `opencode api get /api/session?parentID=null&limit=100: exit 3: boom bad` (R-SES-75).
- Given 12 sessions needing lookups in one poll, then 10 get them and the other 2 show empty text until they change (R-SES-103).
- Given a session listed with `parentID`, then no row, no folder and no lookups for it (R-SES-85).
- Given a session updated exactly 7 days ago, then it is picked up; 8 days ago it is not (R-SES-86).
- Given `config.json` edited to `backfill_days` 30 while running, then nothing changes until a restart (R-SES-88).
- Given a permission request with no `action`, no resources and no message, then `needs` is `permission` (R-SES-97).
- Given a plugin call for session `../evil`, then `ignored: bad session id` and nothing is created (R-SES-109).
- Given a subagent session, when a plugin tool runs, then `ignored: subagent sessions are not tracked` and no folder appears (R-SES-112).
- Given `AGENT_TRACKER_STATE_DIR` of `~/states`, then the plugin writes to a folder literally named `~` in its working directory (R-SES-108).
- Given a state directory that is a regular file, then every tool answers `could not write tracker state: ...` (R-SES-114).
- Given a state directory that is a regular file, when a `SessionStart` arrives, then nothing is printed, the exit status is 0 and nothing is created (R-SES-17).
- Given a `facts.json` whose `seq_ns` is `null`, then every later event, a `SessionStart` too, prints nothing and records nothing (R-SES-17).
- Given a first event that is a `SessionEnd` with no `cwd`, then the facts hold exactly the ten keys of R-SES-13 and `dir` is `""`; given a later `SessionEnd` with a new `cwd`, then `dir` follows it (R-SES-13, R-SES-15).
- Given facts that also hold a `title` and a `viewed`, when a `Stop` arrives, then both are kept (R-SES-15).
- Given facts of a running session with no `kind`, when a `SessionStart` with source `compact` arrives, then the session is `running` with `turn-ended` (R-SES-04).
- Given a session started under one process, when another process sends an event that is not a `SessionStart`, then `title_off` stays as recorded and no `.procs` record is written for the sender (R-SES-22).
- Given a corrupt `.procs/<pid>.json`, then the verdict is decided again and the file replaced (R-SES-23).
- Given a notification block with a status on a line that is not JSON, then it still resolves an earlier launch; given a block whose opening and closing tags are on different physical lines, then it resolves nothing (R-SES-46, R-SES-52).
- Given a status of `in-progress` or `done2`, then the launch stays pending; given `Completed`, then it is resolved (R-SES-52, R-SES-53).
- Given a `Workflow` result with status `async_launched`, a `taskId` of `task9` and a `runId` of `wf_abc`, then a report naming `wf_abc` leaves it pending and one naming `task9` resolves it (R-SES-50).
- Given a `Workflow` call that has no result yet, or only an error result, then there is no launch; given a failed `TaskStop` (`No task found with ID: ...`), then the task stays pending (R-SES-50, R-SES-54).
- Given a launch whose own line quotes its report, then it stays pending (R-SES-51).
- Given a transcript path `~/t.jsonl`, then the file is looked for in a folder called `~` under the hook's working directory (R-SES-47).
- Given a page that repeats an id from an earlier page, then the session is listed once, with the later data (R-SES-66).
- Given a first page of an old top-level row and a recent subagent row, then the next page is requested; given a first page of only old rows, then it is not (R-SES-67).
- Given a listed session with no `time.updated`, then it is skipped unless tracked, and a tracked one has `updated` `0.0` (R-SES-90).
- Given `backfill_days` of `0`, then a session updated a second ago is not picked up (R-SES-87).
- Given a fetch by id that answers `{"data": null}`, then the tracked session is `ended` (R-SES-91).
- Given an exit status 2 with the output padded by 250 spaces then `boom`, then `health.oc_error` ends `exit 2: boom` (R-SES-75).
- Given `404` far beyond the 200 shown characters of a failing answer, then it is still a not-found answer; given `404` inside an answer that exited 0, then it is not (R-SES-76).
- Given `opencode` hangs for longer than 15 seconds, then the poll is unreachable with `timed out after 15` in `health.oc_error` (R-SES-84).
- Given a message lookup whose `data` is `[5]`, then the poll is abandoned and `tracker.log` has one `poll failed:` line (R-SES-80).
- Given a session with `title` missing, then its title is `(untitled session)` (R-SES-98).
- Given a plugin call whose subagent lookup answers a `parentID` for the id `../x`, then the answer is `ignored: subagent sessions are not tracked` (R-SES-110).
- Given a plugin call with no `sessionID`, then it writes into `oc-undefined` (R-SES-111).
- Given a refused record or an empty title text, then an empty `oc-<id>` folder remains; given a refused release note, then none (R-SES-113).
- Given a title of 300 emoji, then `title.txt` holds 40 of them; given a title of `a` and 60 emoji, then it ends with U+FFFD (R-SES-115, R-SES-116).
- Given a plugin log line under a Python before 3.11, then the tracker consumes it and writes no work-log entry (R-SES-118).
