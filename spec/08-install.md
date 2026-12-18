# 08. Installing, upgrading, uninstalling and building a release

<!-- Specifies `install.sh` (its options, questions, self-test and everything it writes: the app copy, `config.json`, Claude Code
`settings.json` hooks, the two skills, the OpenCode plugin link, the sound, the launchd agent), `uninstall.sh`, `make-dist.sh`
and `bin/pr-reminder-test`. Tests: conformance/test_08_install.py. The files the installer fills in are specified elsewhere:
the skill templates in 02-session-inputs.md (R-SES-125) and 04-worklog.md (R-LOG-53, R-LOG-54); the config keys in 01-storage.md
(R-STO-37 to R-STO-70). This stage is coarse by design: it covers what each script writes and where, the wiring, the refusals and
the texts a rebuild would plausibly reproduce, and states the rest by description. -->

## Purpose

A user unpacks the release archive, runs `install.sh`, answers a few questions, and the tracker is running: the app is copied
under `~/.agent-tracker`, the app is tested against throwaway directories, `config.json` holds the answers, Claude Code's
`settings.json` calls the tracker's hook on seven events, two skills and an OpenCode plugin link are in place, and a launchd agent
keeps the tracker alive. `uninstall.sh` takes exactly the tracker's own entries out again. `make-dist.sh` builds the archive from
the committed state. Nothing here may touch anything outside `HOME` except launchd, which is reached through `launchctl`.

## Interfaces

### Commands

| Command | Arguments | Exit status |
|---|---|---|
| `install.sh` | `--yes` (every question takes its default, nothing waits), `--no-launchd` (no launchd agent, no dashboard check), `--in-place` (the folder holding `install.sh` is the app: no copy), `--self-test` (run the self-test and exit), `--port N` (the dashboard port to store; any integer is accepted, R-INS-99) | 0 on success, 1 on a failed self-test or a failed `--self-test`, 2 on unusable arguments, 130 when cancelled |
| `uninstall.sh` | `--no-launchd` (leave launchd and the plist alone) | 0, or 2 on unusable arguments |
| `make-dist.sh` | none | 0, or 1 when tracked files have uncommitted changes |
| `bin/pr-reminder-test` | `on` or `off` | always 0 |
| `python3 -m agent_tracker.install_config` (run in the app folder) | `add` or `remove`, the `settings.json` path, the cc-hook path, the interpreter path, and for `add` optionally `--no-env` (R-INS-98) | 0, 1 when the file cannot be used, 2 on usage errors |

Both shell scripts are bash. They choose the Python that runs the real program: the first of `$AGENT_TRACKER_PYTHON`,
`/opt/homebrew/bin/python3`, `/usr/local/bin/python3`, `/usr/bin/python3` that is executable and reports a version of at least 3.9.
What the hooks and the launchd agent are told to run is the absolute path that interpreter reports for itself (Python's own
`sys.executable`), which can differ from the candidate it was found as: on a Mac, `/usr/bin/python3` reports a path under
`/Library/Developer/CommandLineTools`, and a wrapper script that starts another interpreter reports that one. Every other
argument goes to the program unchanged; `-h` and `--help` print the argument help and exit 0, and `uninstall.sh` exits 2 with a
`usage:` line on an unknown option. `install.sh --yes --self-test` just runs the self-test.

### Environment

| Name | Effect |
|---|---|
| `HOME` | Where `~` is: `~/.claude`, `~/.config/opencode`, `~/Library/Sounds`, `~/Library/LaunchAgents` and the default tracker home |
| `AGENT_TRACKER_HOME` | Moves the tracker home (default `~/.agent-tracker`); read by the installer and uninstaller only (R-INS-16) |
| `AGENT_TRACKER_STATE_DIR`, `AGENT_TRACKER_WORKLOG_DIR` | Ignored by the installer and uninstaller: they place the data directories as R-INS-13 says (the tracker itself obeys them, R-STO-01) |
| `AGENT_TRACKER_PYTHON` | The preferred interpreter (above) |
| `AGENT_TRACKER_TEST_DIR` | Test mode (R-STO-71 to R-STO-80): the test notification goes to `<dir>/bin/osascript` |
| `STATE_DIR`, `HOURS` | Read by `bin/pr-reminder-test` only (R-INS-93) |

### Files

| Path | Written by | Contents |
|---|---|---|
| `<tracker home>/app/` | install | The program files (R-INS-13) |
| `<tracker home>/app.new/`, `app.prev/` | install | Short-lived: the new copy before it is renamed into place; the previous install until the run ends (R-INS-18) |
| `<tracker home>/states/`, `worklog/` | install | The state and work-log directories (R-INS-13). `states/config.json` is the settings file (R-INS-34) |
| `<state dir>/config.json.bak-<YYYYMMDD-HHMMSS>` | install | The previous `config.json`, kept once per run when it changes (R-INS-36) |
| `~/.claude/settings.json` | install, uninstall | Claude Code's settings; the tracker's hooks and one env entry are added and removed (R-INS-39 to R-INS-49, R-INS-83) |
| `~/.claude/settings.json.bak-agent-tracker-<YYYYMMDD-HHMMSS>` | install, uninstall | The settings as they were before the edit |
| `~/.claude/skills/agent-state/`, `worklog-digest/` | install | `SKILL.md` rendered from the template, and an empty marker file `.installed-by-agent-tracker` (R-INS-50 to R-INS-55) |
| `~/.config/opencode/plugins/agent-tracker` | install | A symbolic link to `<app>/opencode-plugin` (R-INS-56 to R-INS-59) |
| `~/Library/Sounds/agent-tracker-notification.<ext>` | install | A copy of `<app folder>/notification.<ext>` (R-INS-38) |
| `~/Library/LaunchAgents/local.agent-tracker.plist` | install | The launchd agent (R-INS-61); written with mode 0600 (R-INS-101) |
| `<app>/local.json` | install | Only when the tracker home is moved (R-INS-16) |
| `<app folder>/background.<ext>` | the user, install | Carried over on upgrade (R-INS-21 to R-INS-23); the installer copies, keeps or removes it as asked (R-INS-107 to R-INS-110) |

### Outside tools

All except `osascript` are looked up on `PATH` by bare name (a rebuild must do the same, so that a stand-in earlier on `PATH` is the one that runs); none is ever given input. `osascript` is `/usr/bin/osascript`, or `<AGENT_TRACKER_TEST_DIR>/bin/osascript` in test mode.

| Tool | Argv | Used for |
|---|---|---|
| `launchctl` | `bootout gui/<uid>/local.agent-tracker`; `print gui/<uid>/local.agent-tracker`; `bootstrap gui/<uid> <plist>` | R-INS-64 to R-INS-66, R-INS-83 |
| `plutil` | `-lint <plist>.new` | R-INS-63 |
| `gh` | `auth status --hostname <gh_host>` | R-INS-71 |
| `acli` | `jira auth status` | R-INS-72 |
| `osascript` | the test notification, exactly as R-INS-75 gives | R-INS-75 |
| `open` | `x-apple.systempreferences:com.apple.Notifications-Settings.extension`, or `http://127.0.0.1:<port>/` | R-INS-76, R-INS-77 |
| `claude`, `opencode` | never run; only looked for | R-INS-24, R-INS-59, R-INS-73, R-INS-74 |

`<uid>` is the numeric user id of the running user. A tool counts as succeeding when it exits 0. A tool is found when it is
on `PATH`, or is an executable file in `~/.local/bin`, `~/.opencode/bin`, `/opt/homebrew/bin` or `/usr/local/bin`.

### How questions look

On a terminal or a pipe alike, a yes/no question is the text, a space, `[Y/n]` (default yes) or `[y/N]` (default no), and a
space, with no newline after it; a free-text question is the text, a space, `[<default>]` and a space. The answer is read from
the next line of standard input. The answer is not echoed, so a transcript of piped input runs the prompts together on one
line until the installer prints a line of its own. A pause is the prompt `Press Enter when done. ` (or the text, a space and that).

## Rules

### Command line and wrappers

- **R-INS-01** `install.sh` runs the installer with the interpreter chosen as Interfaces says, passes all its arguments on unchanged, and exits with the installer's status. An interpreter that fails the version check is skipped for the next candidate.
- **R-INS-02** `uninstall.sh` chooses the interpreter the same way, passes its arguments (`--no-launchd`) on, and exits with the uninstaller's status.
- **R-INS-03** (untestable: needs a machine with no Python 3.9 or newer and a terminal) When no candidate interpreter works, both scripts print `Python 3.9 or newer is needed. macOS includes one with the Xcode Command Line Tools.`, start `xcode-select --install` and print `A dialog should have opened: click Install and wait for it to finish.` when the tools are missing (otherwise print `Install Python 3.9+ (for example: brew install python).`), then ask `Press Enter when done (Ctrl-C to quit) ` (read from the terminal, not from standard input) and look again. Manual check: on a Mac whose only Python is older than 3.9, run `./install.sh --self-test` with the other candidates absent and follow the prompts.
- **R-INS-04** An unknown option, or a `--port` value that is not an integer, prints a `usage:` line and an error to standard error, exits 2, and changes nothing; `uninstall.sh` does the same for an unknown option. `-h` or `--help` prints the `usage:` text to standard output and exits 0.
- **R-INS-99** Quirk. `--port` accepts any integer (`0`, a negative number, `70000`) and stores it in `config.json` without a range check, exiting 0; a tracker started on such a port fails (R-STO-70).
- **R-INS-05** On a system that is not macOS (the interpreter's `sys.platform` is not `darwin`) the installer prints `The agent tracker installer supports macOS only.` to standard error, exits 1 and creates nothing under `HOME`. The check comes before every other step, `--self-test` included.
- **R-INS-06** When the input ends while the installer waits for an answer, or the user presses Ctrl-C, it prints an empty line and `Cancelled. Nothing is half-written; run the installer again to continue.` and exits 130. Anything already done stays done; `config.json` is written only after the questions.

### The self-test

- **R-INS-07** `install.sh --self-test` runs the self-test on the app in the folder holding the script, prints `Self-test: passed` and exits 0, and installs nothing: no tracker home, no change under `~/.claude`, no call to any outside tool.
- **R-INS-08** When any self-test check fails, `--self-test` prints `Self-test failed:` and then one line `  - <message>` (two spaces, a dash, a space) per failure, in the order hook, cli, tracker, and exits 1. Every check runs even after an earlier one failed.
- **R-INS-09** The hook check runs `bin/cc-hook` with the interpreter, a temporary state directory and a `SessionStart` event (`hook_event_name`, `source` `startup`, a fresh `session_id`, `cwd`, `transcript_path`) on standard input. It passes only when standard output contains ``Agent-tracker key: `cc-<session id>` ``. Otherwise the failure is `hook: SessionStart printed no session key (stdout <repr of the first 120 characters>, stderr <repr of the first 120 characters>)`; a hook that cannot be started gives `hook: could not run bin/cc-hook: <error>`.
- **R-INS-10** The cli check runs `bin/agent-state title cc-<session id> self-test` against the same temporary state directory. It passes when the command exits 0 and `<state dir>/cc-<session id>/title.txt` reads `self-test` (surrounding whitespace ignored). Otherwise the failure is `cli: agent-state title exited <code>: <the first 120 characters of its standard error, or standard output when that is empty, stripped>` or `cli: title.txt reads <repr>, expected 'self-test'` (`None` when the file is missing).
- **R-INS-11** The tracker check starts `tracker.py` with a temporary state directory holding a `config.json` of `{"port": <a free port>, "pr_watch": false, "briefing": false, "standup_recap": false, "tab_titles": false, "digest_reminder": false}`, and waits up to 10 seconds for `/api/health` to answer with a `state_dir` that is that directory. It then sends SIGTERM and expects the process to be gone within 5 seconds. Failures: `tracker: no /api/health answer within 10 s (exit <code or None>)` (the wait ends at once if the process exits), `tracker: /api/health reports state_dir <repr>, expected <repr>`, `tracker: still running 5 s after SIGTERM`, `tracker: exited on its own with code <code>` (it answered, then died before SIGTERM). The process is always killed before the check returns.
- **R-INS-12** The self-test touches nothing real: its state, work-log and scratch directories are fresh temporary directories removed afterwards (on success and on failure); the tracker child runs with a temporary `HOME` and `PATH=/usr/bin:/bin`, so it calls none of the outside tools; no file under the real `HOME` or the real state directory is written.

### The app copy

The steps of a full install, in this order (each is specified below):
1. Look for Claude Code (R-INS-25); when it is missing the hooks and skills are skipped and the install goes on.
2. Copy the app: the new copy is made as `app.new`, the old `app` (when there is one) is renamed `app.prev`, `app.new` is renamed `app`, and `states/` and `worklog/` are made, so from here the live path already holds the new app (R-INS-13, R-INS-18).
3. Self-test the app at that live path against throwaway directories; this starts a tracker of its own on a free port and a hook run (R-INS-08 to R-INS-12). On failure `app` is removed and `app.prev` put back (R-INS-19) and nothing below runs.
4. Install the bundled sound, ask the questions, then the background image question, and write `config.json` (R-INS-27 to R-INS-38, R-INS-107 to R-INS-110); when the config is kept the background question comes after the `Settings:` line.
5. Hooks in `settings.json`, then the skills, the OpenCode plugin link, launchd (the sections below, in that order).
6. Delete `app.prev` (keeping a background image it held, R-INS-21), print the steps only the user can do and the summary.
- **R-INS-13** A fresh install copies the folder holding `install.sh` to `<tracker home>/app` (`~/.agent-tracker/app`), creates `<tracker home>/states` and `<tracker home>/worklog`, and prints `App: <app path>`. The copy is made as `app.new` and renamed into place; no `app.new` or `app.prev` is left afterwards. Unless the tracker home was moved (R-INS-16) the data directories are `~/.agent-tracker/states` and `~/.agent-tracker/worklog`, wherever the source folder is and whatever `AGENT_TRACKER_STATE_DIR` or `AGENT_TRACKER_WORKLOG_DIR` say; a `local.json` is never carried into the copy, so one is honoured only with `--in-place` or when the script runs from the installed app (R-STO-01).
- **R-INS-14** The copy leaves out every entry named `__pycache__`, `.git`, `.superpowers`, `dist`, `tests` or `local.json` (at any depth); everything else in the folder is copied, file contents and permission bits unchanged (the scripts under `bin/`, `install.sh` and `uninstall.sh` stay executable: the installed skill and the summary tell the user to run them directly), a symbolic link copied as the file or folder it points to (the copy holds no links).
- **R-INS-15** With `--yes` and `--no-launchd` on a fresh machine whose `~/.claude` exists, the lines the installer prints, in this order, are: `Claude Code: found`, `App: <app>`, `Self-test: running the app against throwaway directories...`, `Self-test: passed`, `Notification sound: copied <file> to <destination>` (only when the app folder holds a bundled sound, R-INS-38), `Settings: wrote <config path>`, `Hooks: installed in a new <settings path>` (or `Hooks: installed; backup at <backup path>` when `settings.json` existed), `Skill agent-state: installed`, `Skill worklog-digest: installed`, `OpenCode plugin: linked <link path>` (when OpenCode is found), `launchd: skipped (--no-launchd)`, `GitHub CLI: logged in to <host>` (when `gh` is logged in), `Claude CLI: found`, and then the summary (R-INS-79). Without `--no-launchd` the `launchd:` line is `launchd: started local.agent-tracker`.
- **R-INS-16** When `AGENT_TRACKER_HOME` names a folder other than `~/.agent-tracker`, that folder is the tracker home: the app is `<it>/app`, the directories are `<it>/states` and `<it>/worklog`, and the new app gets a `local.json` that is `{"state_dir": "<it>/states", "worklog_dir": "<it>/worklog"}` written with two-space indentation and a final newline. The hooks, the plist and the skills use those paths.
- **R-INS-17** `--in-place` makes the folder holding the script the app: nothing is copied, `App: <folder> (in place)` is printed, and the hooks, skills, plugin link and plist point into that folder, written as its real path (symbolic links resolved: `/private/var/...` for a folder reached as `/var/...`). A `local.json` in that folder is honoured (R-STO-01). (When the script already runs from `<tracker home>/app` the copy is skipped the same way, without the suffix.)
- **R-INS-18** Installing again replaces `<tracker home>/app` by the new copy (files the user added to the old app folder are gone) and leaves `states/` and `worklog/` alone. Leftover `app.new` and `app.prev` folders of an interrupted run are deleted first. The previous app is kept as `app.prev` until the end of the launchd step and then deleted.
- **R-INS-19** When the self-test of the copy fails, the installer restores the previous app exactly as it was (or deletes the new copy when there was none), prints `Self-test failed; nothing else was changed.`, one `  - <message>` line per failure (R-INS-08), and `Your previous install was put back.` when there was a previous one, and exits 1. `config.json`, `settings.json`, skills, the plugin link and launchd are not touched.
- **R-INS-20** Quirk. After a failed self-test on a fresh machine the empty `<tracker home>/states` and `worklog` directories remain, although the message says nothing else was changed.
- **R-INS-21** A background image in the previous app folder (`background.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`; the first that is a file, in that order; a link to a file counts, a folder or a dangling link does not, R-INS-107) is copied to the same file name in the new app folder when the new app has none, and then `app.prev` is deleted. Nothing else from the old folder is carried over.
- **R-INS-22** A background image that is a symbolic link is copied as a regular file holding the image's bytes, so it survives deleting `app.prev`.
- **R-INS-23** When the new app folder already has a background image of any of those formats (a file, by the same test), the previous one is not carried over.
- **R-INS-24** The installer reports `Claude Code: found` when `~/.claude` is a directory or `claude` is found (Interfaces).
- **R-INS-25** When neither exists, with `--yes` it prints `Claude Code: not found; hooks and skills will be skipped` after one check; otherwise it prints an empty line, `Claude Code`, `Install Claude Code (https://claude.com/claude-code) and start it once, then come back.` and waits for Enter, re-checking after each, up to three times, before printing that line. It adds the note `Claude Code was not found, so its hooks and skills were not installed; re-run the installer after installing it` to the summary (R-INS-81) and goes on. The check can run only on a machine with no `claude` in `/opt/homebrew/bin` or `/usr/local/bin` (the product looks there whatever `PATH` says), so the suite skips its test elsewhere and says why.

### Questions and `config.json`

- **R-INS-26** When `config.json` already holds a non-empty JSON object the first question is `Keep your current settings and skip the questions? [Y/n] `. Yes ends the questions: the config is the existing one (R-INS-36), `Settings: kept <config path>` is printed, and a `--port N` is stored in it as `port` (R-INS-100 gives the lines printed then). With `--yes` this question is answered yes. Without `--yes`, a yes skips the settings questions only: the background image question (R-INS-107) is still asked, because the picture is a file and not a setting.
- **R-INS-100** Quirk. With `--port N` and a kept config the installer prints `Settings: kept <path>` and then `Settings: wrote <path>`, because adding the port changes the file; one backup of the old file is made (R-INS-36).
- **R-INS-27** With `--yes` no question is asked (the background image question of R-INS-107 included) and nothing is read from the keyboard. With no existing config the answers are all defaults (R-INS-34); the notification sound is the default of R-INS-37; the Jira projects are empty; no `gh_host` is stored.
- **R-INS-28** Without `--yes`, and with no kept config, the questions are asked in this order (a step in brackets is asked only when its condition holds): `Working hours [09:00-17:00] `; `GitHub host [github.com] `; then the line `The PR watcher watches your open pull requests on <host> and alerts you when they need attention.`; `Turn on the PR watcher? [Y/n] `; `Let the tracker set your terminal tab titles from each session's title? [Y/n] `; `Track OpenCode sessions? [Y/n] ` when `opencode` is found and `Track OpenCode sessions? [y/N] ` when it is not (asked in both cases; the bracket shows the default, R-INS-29); the line `The morning briefing makes one Opus call each business day at 04:00 on your Claude account.`; `Turn on the morning briefing? [Y/n] `; `Turn on the standup recap? [Y/n] `; [recap on] `Standup days [Mon,Tue,Thu] `, `Standup time [11:00] `, `Jira projects to group by epic, comma-separated, blank for none [] `; `Remind you each month to write the work-log digest? [Y/n] `; the sound listing and `Notification sound [<default>] ` (R-INS-37).
- **R-INS-29** A yes/no answer is read after trimming and ignoring case: an empty answer is the default, `y` or `yes` is yes, `n` or `no` is no; anything else prints `Please answer y or n.` and asks again.
- **R-INS-30** A free-text answer that is empty takes the default. An answer the question cannot accept prints `That doesn't look right (<reason>). Try again.` and asks the same question again, until it is accepted.
- **R-INS-31** Working hours are `HH:MM-HH:MM`, each time 00:00 to 23:59 (one or two hour digits), the start strictly before the end; they are stored zero-padded (`9:30-17:00` is stored `09:30-17:00`). The reasons are `expected a range like 09:00-17:00, got '<text>'`, `expected a time like 09:30, got '<text>'` and `the workday must start before it ends`.
- **R-INS-32** The GitHub host question's default is the existing config's `gh_host` when it is a string, otherwise `github.com`; the answer is stored as `gh_host` (any text is accepted, an empty answer means the default).
- **R-INS-33** Standup days are a comma-separated list of `Mon`, `Tue`, `Wed`, `Thu`, `Fri`, `Sat`, `Sun` (ignoring case and spaces), stored as numbers with Monday 0 (`Mon,Wed` is `[0, 2]`); a name outside the list gives `unknown day '<text>' (use Mon,Tue,...)`. The standup time is `HH:MM` as above (reason `expected a time like 09:30, got '<text>'`). Jira projects are comma-separated keys, each a letter followed by at least one letter or digit, stored upper-cased (`echo, abc1` is `["ECHO", "ABC1"]`), empty parts dropped; a bad key gives `'<text>' is not a Jira project key`.
- **R-INS-34** The installer builds the new config from the existing `config.json` (an empty object when it is missing or not a JSON object), then sets: `gh_host` (only when asked), `workday`, `pr_watch`, `tab_titles`, `opencode`, `briefing`, `standup_recap`, `digest_reminder`, `standup_jira_projects` (a list); when the standup recap is on also `standup_days`, `standup_time` and `standup_recap_time` (the standup time minus 15 minutes, wrapping past midnight: `10:30` gives `10:15`, `00:10` gives `23:55`); `notification_sound` (always set when the questions are asked or `--yes` is given with no kept config); and `port` when `--port` was given. Defaults: workday `09:00-17:00`, the on/off questions on (`opencode` is on only when `opencode` is found, R-INS-106), standup days `[0, 1, 3]`, time `11:00` (recap time `10:45`), digest reminder on. When the standup recap is off the three standup keys keep whatever the existing config had (and are absent if it had none). Every other key of the existing config is kept as it was.
- **R-INS-35** `config.json` is written whole by replacement as JSON with two-space indentation, `ensure_ascii` off and a final newline, existing keys first in their existing order and new keys after them in the order of R-INS-34, and `Settings: wrote <path>` is printed. Its mode is 0600 (R-INS-101).
- **R-INS-36** When the new config equals the existing file's content as JSON, the file is not rewritten, no backup is made and nothing is printed. When it differs from an existing file, that file is first copied (permissions kept) to `config.json.bak-<YYYYMMDD-HHMMSS>` in the state directory, once per run. Later changes in the same run (R-INS-71 to R-INS-74) are written the same way, silently.
- **R-INS-101** Quirk. Files the installer writes by replacement (`config.json`, the plist, a `settings.json` it creates) have mode 0600; a `config.json` that is replaced loses its old mode (the backup keeps it). An existing `settings.json` keeps its mode (R-INS-43).
- **R-INS-37** The sound question is preceded by `Notification sounds: <names>, or none for silent.` (printed only when questions are asked), where the names are the sound files (`.aiff`, `.aif`, `.wav`, `.caf`) of `~/Library/Sounds` and then of `/System/Library/Sounds`, sorted by file name within each folder, without extensions and without repeats. The default offered is the config's `notification_sound` when it is still in the list; else `agent-tracker-notification` when that is in the list; else `Glass` when it is; else `none`; a configured empty string offers `none`. An answer is matched to the list ignoring case and surrounding spaces; `none` is stored as the empty string; anything else gives `no sound called '<text>'`.
- **R-INS-105** How the sound list of R-INS-37 is made from one folder: the file names are sorted as plain byte strings including their extension (so `Ping.aiff` comes before `chirp.wav` and `a-b.wav` before `a.wav`); a file counts when its extension is one of the four ignoring case (`chirp.AIFF` is listed as `chirp`); the name is the file name without its extension; and a name is dropped as a repeat only when it is exactly equal, case included (`chirp.AIFF` and `chirp.wav` add one name; `Chirp.wav` and `chirp.wav` would be two names, which only a case-sensitive disk can hold side by side). The user's folder is read first, then `/System/Library/Sounds`, and a name already listed is not listed again.
- **R-INS-38** Before the questions, a file `notification.aiff`, `.aif`, `.wav` or `.caf` (the first that exists, in that order) in the app folder is copied to `~/Library/Sounds/agent-tracker-notification.<ext>` (the folder is created), replacing a copy of any other extension, and `Notification sound: copied <file name> to <destination>` is printed. It happens also when the questions are skipped, and the copy is then in the list of R-INS-37.
- **R-INS-107** Without `--yes` the installer asks one more question, the last of step 4 (when the questions are asked it comes right after the notification sound question, before `Settings: wrote`; when the config is kept, R-INS-26, it comes after the `Settings:` line). It is about the *installed picture*: the first of `background.png`, `.jpg`, `.jpeg`, `.webp`, `.gif` (the order of R-INS-21) that is a file in the live app folder (it came from the source folder, R-INS-23, or from `--in-place`), else the first that is a file in `app.prev`, the one R-INS-21 would carry over. A name counts only when it is a file (a link to a file counts; a folder or a dangling link does not), and R-INS-21 and R-INS-23 use the same test. With no installed picture the question is `Background image for the dashboard (a PNG, JPEG, WebP or GIF file; blank for none) [] `. With one the installer first prints `Background image: <name> is installed.` (`<name>` such as `background.png`) and then asks `Background image (a path to change it, none to remove it, blank to keep it) [keep] `. The answer is trimmed. Nothing is stored in `config.json` for it, and there is no command-line option for it.
- **R-INS-108** A blank answer to the background image question changes nothing: with no installed picture there is still none, with one it is kept and carried over as R-INS-21 says. The answer `none` (ignoring case) with an installed picture removes every `background.<ext>` of the five names from the live app folder, prints `Background image: removed`, and the one in `app.prev` is not carried over (it is deleted with `app.prev`); with no installed picture `none` is the same as a blank answer.
- **R-INS-109** Any other answer is a path: `~` is expanded, a relative path is taken from the installer's current directory, and links are followed. It is accepted when it is a readable regular file whose first bytes are an image signature, whatever its own extension: PNG (`\x89PNG\r\n\x1a\n`) gives `.png`, JPEG (`\xff\xd8\xff`) gives `.jpg`, GIF (`GIF87a` or `GIF89a`) gives `.gif`, WebP (`RIFF`, four bytes, `WEBP`) gives `.webp`; nothing is decoded. Otherwise R-INS-30 applies and the question is asked again, with the reason `no file at '<answer>'` (missing, or not a regular file, a folder included), `cannot read '<answer>'` or `'<answer>' is not a PNG, JPEG, WebP or GIF image`, checked in that order; `<answer>` is the trimmed text as typed.
- **R-INS-110** Applying an accepted path: every `background.<ext>` of the five names is removed from the live app folder, the file's bytes are written to `<app>/background<ext>` as a regular file (never a link), and `Background image: copied <file name> to <destination path>` is printed (`<file name>` is the last part of the answer as typed, the shape of R-INS-38's line). The one in `app.prev` is then not carried over, because R-INS-23 applies. A copy or removal that fails with an OS error does not stop the install: the installer prints `Background image: could not <copy|remove> <path>: <error>` and adds the summary note `The dashboard background image was not changed as asked: could not <copy|remove> <path>` (one per failed path, in the order of the steps, so before the hooks, R-INS-81). After a failed removal for `none`, `Background image: removed` is not printed.

### Claude Code hooks

- **R-INS-39** When `~/.claude` is not a directory the installer creates nothing there, prints `Hooks: skipped (no ~/.claude)` and `Skills: skipped (no ~/.claude)`, and adds the summary notes `Claude Code hooks were not installed because <~/.claude path> does not exist; start Claude Code once, then re-run the installer` and `Claude Code skills were not installed because <~/.claude path> does not exist; start Claude Code once, then re-run the installer`. The rest of the install goes on.
- **R-INS-40** When `~/.claude/settings.json` does not exist it is created as an empty object first (mode 0600), no backup is made, and `Hooks: installed in a new <settings path>` is printed.
- **R-INS-41** When it exists, it is copied (bytes and permissions) to `settings.json.bak-agent-tracker-<YYYYMMDD-HHMMSS>` before any edit, and `Hooks: installed; backup at <backup path>` is printed when the edit changed the file.
- **R-INS-42** The tracker registers its hook for the seven events `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Stop` and `SessionEnd`: under `hooks.<event>` a new group `{"hooks": [{"type": "command", "command": "<interpreter>", "args": ["<app>/bin/cc-hook"]}]}` is appended, with `"async": true` added to the handler for every event except `SessionStart`. The command is the interpreter's own path (Interfaces: the path it reports for itself) with the hook's path as an argument (exec form, no shell string); run as written it is the hook.
- **R-INS-43** Everything else in `settings.json` is kept as it was: other keys, other events, existing groups and handlers in their existing order (the tracker's group comes last in each event's list), and the file's permission bits. The file is rewritten as JSON with two-space indentation, non-ASCII characters unescaped and a final newline.
- **R-INS-44** A handler already registered with this hook path (anywhere in `args`) is not added again: running the installer a second time prints `Hooks: already installed`, leaves `settings.json` byte for byte unchanged and leaves no new backup file.
- **R-INS-45** When `tab_titles` in the final config is not false (the default), the entry `"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"` is added under `env` (the object is created when absent) unless the key already has a value, which is never changed. A kept config or `--yes` with `tab_titles` false adds no entry. When the existing `env` is not an object the hooks are skipped as R-INS-47 says.
- **R-INS-46** When tab titles are off, no env entry is added, and an entry `CLAUDE_CODE_DISABLE_TERMINAL_TITLE` whose value is still `"1"` is removed (and `env` itself when that leaves it empty); any other value is left alone. The hooks are installed either way.
- **R-INS-47** When `settings.json` is not valid JSON, or not a JSON object, or (with `tab_titles` on) has an `env` that is not an object, the installer adds no hook and no env entry, leaves no backup, prints `Hooks: skipped (<reason>)` (the reason is `<settings path> is not a JSON object` for the first two, `settings.json "env" is not an object` for the third) and adds the note `Claude Code hooks were not installed: <reason>`. The install goes on and exits 0. With `tab_titles` off an `env` that is not an object does not stop the hooks: they are installed and `env` is left as it is.
- **R-INS-102** Quirk. When the third case (a non-object `env` with `tab_titles` on) meets an older tracker hook (R-INS-48), the older handler is removed and written before the refusal, so `settings.json` is changed (and has no backup) although the install says `Hooks: skipped`.
- **R-INS-48** Before adding its hooks, the installer removes the tracker's hook entries that point at another path: a handler whose first `args` entry ends in `/bin/cc-hook` and contains `agent-tracker` and is not this app's hook path (an older install or a checkout). Handlers of other programs, and `cc-hook` paths without `agent-tracker`, stay.
- **R-INS-98** `python3 -m agent_tracker.install_config add|remove <settings.json> <cc-hook path> <python path> [--no-env]`, run in the app folder, applies the hook and env edits of R-INS-42 to R-INS-46 and R-INS-84 to one file: `add` registers the hook with `<python path>` as the command and, unless `--no-env` is given, adds the env entry; `remove` takes out the handlers that name `<cc-hook path>` and the env entry when it is still `"1"` (the python path is ignored, and `--no-env` is accepted and has no effect). It prints `changed` or `unchanged` and exits 0; for a file that is missing, not valid JSON or not a JSON object, or an `env` that is not an object (only `add` with the env entry), it prints `error: <message>` to standard error and exits 1 and leaves the file alone; any other argument list prints `usage: install_config.py add|remove <settings.json> <cc-hook path> <python path> [--no-env]` to standard error and exits 2. The installer's own edits are exactly these. The module path is part of the contract: the suite runs this command.

### Skills

- **R-INS-49** The installer renders each skill's template `skill/<name>/SKILL.md.in` into `~/.claude/skills/<name>/SKILL.md` by replacing every `@NAME@` (`NAME` of capitals and underscores) with its value, leaving all other text byte for byte as it is (a lowercase `@me` stays), creates the folder and the empty marker file `.installed-by-agent-tracker` beside it, and prints `Skill <name>: installed`, or `Skill <name>: updated` when the folder already existed.
- **R-INS-50** `agent-state` is always installed (when `~/.claude` exists); its one placeholder `@AGENT_STATE@` becomes `<app>/bin/agent-state`.
- **R-INS-51** `worklog-digest` is installed only when the config's `digest_reminder` is on (the default); its placeholders become: `@DIGEST_BIN@` the path `<app>/bin/worklog-digest`, `@WORKLOG@` the work-log directory, `@GH_HOST@` the config's `gh_host` when it is a non-empty string, otherwise `github.com`. These are fixed at install time, so a later change of `gh_host`, the work-log directory or the app's place needs a re-run; the closing line of the install (R-INS-79) names only `gh_host`.
- **R-INS-52** When `digest_reminder` is off and `~/.claude/skills/worklog-digest` is the installer's own, it is deleted and `Skill worklog-digest: removed (digest reminder is off)` is printed; when it is not ours, or absent, nothing happens.
- **R-INS-53** A skill folder is the installer's own when it holds the marker file, or is a symbolic link that points into this app or into any `agent-tracker/skill/` folder. A path that exists and is not ours is left untouched, `Skill <name>: skipped: <path> exists and is not ours` is printed, and the same text becomes a summary note `Skill <name>: skipped: <path> exists and is not ours`.
- **R-INS-54** An old symbolic link of ours is replaced by a real folder (the link's target is not touched).
- **R-INS-55** Quirk. A template that still has an `@NAME@` after substitution makes the installer stop with a traceback (`unfilled placeholders: <NAMES>` on standard error) and a non-zero exit; nothing is written for that skill. By then the new app is already in place (a copy install leaves `app.prev` behind until the next run deletes it, R-INS-18), `config.json` and the hooks are written, and the plugin link, the launchd step and the manual steps do not run.

### The OpenCode plugin

- **R-INS-56** When `opencode` is found, the installer creates the symbolic link `~/.config/opencode/plugins/agent-tracker` to `<app>/opencode-plugin` (making the folders) and prints `OpenCode plugin: linked <link path>`. It does so also when the questions are skipped.
- **R-INS-57** A link that already points at `<app>/opencode-plugin` prints `OpenCode plugin: already linked`; a link that points at another agent tracker's `opencode-plugin` folder (a path containing `agent-tracker`) is replaced.
- **R-INS-58** Anything else at that path is left alone: `OpenCode plugin: <link path> exists and is not ours; left alone` is printed and the note `OpenCode plugin was not linked: <link path> already exists` is added.
- **R-INS-59** When `opencode` is not found, or the answer to `Track OpenCode sessions?` is no (also when `opencode` is found), no link is made and nothing about the plugin is printed (the restart line of R-INS-80 aside).
- **R-INS-106** The `opencode` key of `config.json` (R-STO-94) is set by the installer: the answer to `Track OpenCode sessions?` when the questions are asked (yes is `true`, no is `false`, and a yes links the plugin only when `opencode` is found); with `--yes` and no kept config, `true` when `opencode` is found and `false` when it is not. A kept config (R-INS-28) is not asked again and its `opencode` key is kept as it is (a missing key means on): on such a run the plugin is linked when `opencode` is found and the kept config's `opencode` is not `false`.

### launchd

- **R-INS-60** With `--no-launchd` the installer prints `launchd: skipped (--no-launchd)`, writes no plist, runs neither `launchctl` nor `plutil`, and makes no dashboard check or `open` call for the dashboard.
- **R-INS-61** Otherwise it writes `~/Library/LaunchAgents/local.agent-tracker.plist` (making the folder; mode 0600): the XML property list in Formats, in which the interpreter (the path it reports for itself), `<app>/tracker.py`, the app folder, `<state dir>/tracker.log` and the home directory are filled in. The `ProgramArguments` are the interpreter and `tracker.py`; the launchd `PATH` is `<home>/.local/bin:<home>/.opencode/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`; standard output and error go to `<state dir>/tracker.log`. A comment at the top of the file is free text and not part of the contract.
- **R-INS-62** The values are XML-escaped (`&`, `<`, `>`), so a path containing them yields a plist that parses back to the same path.
- **R-INS-63** The plist is first written whole to `<plist>.new` and checked with `plutil -lint <plist>.new`. When the check fails the `.new` file is deleted, the existing plist is left as it was, `launchctl` is not called, and the installer prints `launchd: the rendered plist did not pass plutil -lint; kept the existing one and did not start` and adds the note `The launchd agent was not (re)started: the rendered plist failed plutil -lint, so <plist path> is unchanged`. When it passes, `.new` replaces the plist.
- **R-INS-64** After the plist is in place the calls are, in this order: `launchctl bootout gui/<uid>/local.agent-tracker`, then `launchctl print gui/<uid>/local.agent-tracker` repeatedly (R-INS-65), then `launchctl bootstrap gui/<uid> <plist path>`.
- **R-INS-65** After `bootout` the installer waits for launchd to finish tearing the old agent down: it runs `print` again every 0.25 seconds for as long as `print` exits 0, and gives up waiting after 10 seconds (and then bootstraps anyway; the whole wait is over well inside 30 seconds). A `print` that exits non-zero at once means no wait.
- **R-INS-66** A `bootstrap` that exits non-zero is tried once more after 1 second. When the second try fails the installer prints `launchd: launchctl bootstrap failed` and adds the note `The launchd agent did not start; try: launchctl bootstrap gui/<uid> <plist path>`; when either try succeeds it prints `launchd: started local.agent-tracker`.
- **R-INS-67** The dashboard check follows the other manual steps (R-INS-77): it asks `http://127.0.0.1:<port>/api/health` (never through a proxy, each try with a 2-second timeout) every 0.5 seconds for up to 15 seconds until any answer arrives. An answer that is not a JSON object counts as no answer. The check passes when the answer is a JSON object whose `state_dir` is the same directory as the installer's state directory (after resolving links); any other JSON object fails at once, and no answer fails after the 15 seconds. The port is the config's `port` (an integer other than a boolean), else 47823.
- **R-INS-68** When the dashboard check fails the step is titled `Dashboard` and its instructions are `If another tracker holds port <port>, set a different `port` in <config path> and re-run the installer; otherwise see <state dir>/tracker.log.`, shown as R-INS-70 says, and the note `The dashboard did not answer at http://127.0.0.1:<port>/` is added. Without `--yes` the check is repeated after each pause, up to three times.
- **R-INS-69** (untestable: needs the real launchd and a login session) Once bootstrapped, launchd starts the tracker at once and at every login, and starts it again after it dies. Manual check: after `./install.sh`, run `launchctl print gui/$(id -u)/local.agent-tracker`, open the dashboard URL, `kill` the tracker process, and confirm the dashboard returns within about twenty seconds.
- **R-INS-104** The plist asks for that behaviour with `RunAtLoad` true, `KeepAlive` true and `ThrottleInterval` 10 (launchd waits at least ten seconds between starts).

### The steps only the user can do

- **R-INS-70** When a manual check fails and the run is interactive, the installer prints an empty line, the step's title and its instructions (each on its own line; the instructions may have several) and shows the prompt `Press Enter when done. `; then it checks again, up to three rounds, and the step fails after the third. With `--yes` there is one check and no waiting; a failure is only a note.
- **R-INS-71** The GitHub step runs only when the config's `pr_watch` is on (the default). It checks `gh auth status --hostname <gh_host>` (host `github.com` when none is set). On success it prints `GitHub CLI: logged in to <host>`. On failure the title is `GitHub CLI` and the instructions are `In another terminal run:  gh auth login --hostname <host>` and `(Install gh first if needed: brew install gh)`. After a failed interactive step it asks `Turn the PR watcher off for now? [Y/n] `: yes sets `pr_watch` to false in `config.json` and adds the note `PR watcher turned off (gh is not logged in to <host>); log in and set pr_watch to true in <config path>`; no, and any failure with `--yes`, add the note `PR watcher is on but gh is not logged in to <host>; run: gh auth login --hostname <host>`.
- **R-INS-72** The Jira step runs only when `standup_recap` is on and `standup_jira_projects` is not empty. It checks `acli jira auth status`; on success it prints `Jira CLI: logged in` and pins `acli` (R-INS-74). On failure the title is `Jira CLI (acli)` and the instructions are `In another terminal run:  acli jira auth login --web` and `(Install acli first if needed: brew tap atlassian/homebrew-acli && brew install acli)`. After a failed interactive step it asks `Clear the Jira projects for now? [Y/n] `: yes sets `standup_jira_projects` to `[]` and adds the note `Jira projects cleared (acli is not logged in); log in and add them to standup_jira_projects in <config path>`; no, and `--yes`, add the note `Standup recap has Jira projects but acli is not logged in; run: acli jira auth login --web`.
- **R-INS-73** The Claude CLI step runs only when `briefing` or `standup_recap` is on. When `claude` is found it prints `Claude CLI: found` and pins it (R-INS-74). Otherwise the title is `Claude CLI` and the instruction `Install Claude Code's CLI so `claude` is on your PATH.`; after a failed interactive step it asks `Turn the morning briefing and standup recap both off for now? [Y/n] `: yes sets `briefing` and `standup_recap` to false and adds the note `Briefing and standup recap turned off (claude is not on your PATH); install it and turn them on in <config path>`; no, and `--yes`, add the note ``Briefing or standup recap is on but `claude` is not on your PATH``. The failing branch can run only on a machine with no `claude` in `/opt/homebrew/bin` or `/usr/local/bin` (the product looks there whatever `PATH` says); the suite skips its test elsewhere and says why.
- **R-INS-74** The tracker runs under launchd with a short `PATH`, so a tool found only through the user's `PATH` is written to `config.json` as `claude_path` or `acli_path` (its full path). This happens when the tool is found, and the config's path key (when it has one) does not name an executable file, or (when it has none) the tool is in none of `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin` (the no-key case can run only on a machine with no such tool in the two system folders; the suite skips that test elsewhere and says why). It prints `<tool>: the tracker cannot find it on its own, so <key> is set to <path>` and adds the note `<tool> is not in a place the tracker searches, so <key> in <config path> points at <path>`. A valid configured path, or a tool the tracker can already find, is left alone. For `acli` this happens only after a successful login check.
- **R-INS-75** Without `--yes` the installer sends a test notification and asks `Did you see a notification from the agent tracker? [y/N] `. The notification is the `osascript` call `-e 'on run argv' -e 'display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)' -e 'end run' -- 'Agent tracker' 'Notifications are working.' '<sound>'`, where `<sound>` is the config's `notification_sound` (`Glass` when it is not a string); when that sound is the empty string the `sound name (item 3 of argv)` clause and the third argument are left out. Yes prints `Notifications: working`. With `--yes` no notification is sent.
- **R-INS-76** After a no, the installer prints `System Settings → Notifications → Script Editor: turn on Allow Notifications and set the style to Persistent. (Script Editor appears in that list only after its first notification, which was just sent.)`, runs `open x-apple.systempreferences:com.apple.Notifications-Settings.extension`, waits for Enter, and sends the notification again, up to three rounds in all. After the third no it still prints the help, runs `open` and waits for Enter, and then adds the note `Notifications were not confirmed; see the Notifications settings for Script Editor`.
- **R-INS-77** The order of the manual steps is: GitHub, Jira, Claude CLI, notification, dashboard. The dashboard step (R-INS-67, R-INS-68) is skipped with `--no-launchd`. When it passes and the run is interactive the installer asks `Open the dashboard now? [Y/n] `, and on yes runs `open http://127.0.0.1:<port>/`.
- **R-INS-78** (untestable: needs real macOS notification permission) The test notification appears as a banner from Script Editor, with the chosen sound, once notifications are allowed for Script Editor. Manual check: run `./install.sh` interactively, confirm the banner and sound appear, answer `n` once and confirm System Settings opens at Notifications.

### The summary

- **R-INS-79** The run ends with these lines (`<port>` as in R-INS-67): an empty line; `Installed.`; `  Dashboard:  http://127.0.0.1:<port>/`; `  Config:     <config path>`; `  Uninstall:  <app>/uninstall.sh`; then, when there are notes, an empty line, `Skipped or unconfirmed:` and one line `  - <note>` per note in the order they were added; an empty line; the restart line (R-INS-80); and `Changing gh_host later needs a re-run of the installer, because the digest skill has it filled in.` Exit status 0.
- **R-INS-80** Quirk. The restart line is `Restart any open Claude Code sessions so they pick up the hooks. OpenCode picks up the plugin on its own.` whenever the tracker's hooks are in `settings.json` after the run, including a re-run that found them already installed; it is `OpenCode picks up the plugin on its own.` when the hooks were skipped for any reason.
- **R-INS-81** Notes are the failures and gaps the earlier rules name; each is listed once, in the order the steps ran (preflight, the background image question, hooks, skills, plugin, launchd, manual steps).
- **R-INS-82** (untestable: needs a real Claude Code session) Claude Code reads its hooks at start, so a session that was open during the install does not report until it is restarted, and a session started after the install registers with the tracker on its first event. Manual check: keep a session open, run the installer, confirm the session is absent from the dashboard until restarted.
- **R-INS-103** What Claude Code would run for the `SessionStart` hook, the `command` and `args` read from `settings.json` after the install, works as it stands: given a `SessionStart` event on standard input it prints ``Agent-tracker key: `cc-<session id>` ``; and the `agent-state` path the rendered skill names runs as a program (`<path> title <key> <text>` sets the title of a known session).

### Uninstalling

- **R-INS-83** `uninstall.sh` (run from `<tracker home>/app/uninstall.sh`) stops the launchd agent with `launchctl bootout gui/<uid>/local.agent-tracker` followed by the wait of R-INS-65, and deletes `~/Library/LaunchAgents/local.agent-tracker.plist` when it exists, printing `launchd: removed <plist path>`. With `--no-launchd` neither the calls nor the deletion happen.
- **R-INS-84** It removes the tracker's hooks from `~/.claude/settings.json`: every handler whose `args` contain this app's `bin/cc-hook` or any other agent-tracker `cc-hook` path (R-INS-48's test), a group left with no handler, an event left with no group (for the seven events), and the `hooks` object when it ends empty; and it removes `env.CLAUDE_CODE_DISABLE_TERMINAL_TITLE` when its value is `"1"` (and `env` when that empties it). All other content, including the user's own hooks in the same events and groups, stays; the file keeps its permission bits and is rewritten with two-space indentation. A backup `settings.json.bak-agent-tracker-<YYYYMMDD-HHMMSS>` is made first, and `Hooks: removed; backup at <backup path>` is printed.
- **R-INS-85** When nothing was removed the backup is deleted again and `Hooks: none found` is printed; a missing `settings.json` prints nothing; a `settings.json` that is not a JSON object prints `Hooks: <settings path> is not a JSON object; left alone`.
- **R-INS-86** It deletes `~/.claude/skills/agent-state` and `worklog-digest` when they are the installer's own (R-INS-53) and prints `Skill <name>: removed` for each; one that is not ours stays, silently.
- **R-INS-87** It deletes the OpenCode plugin link when it is ours (R-INS-57) and prints `OpenCode plugin: removed`; any other file there stays and `OpenCode plugin: <link path> is not ours; left alone` is printed.
- **R-INS-88** It deletes every `~/Library/Sounds/agent-tracker-notification.<ext>` and prints `Notification sound: removed <path>` for each; other sounds stay.
- **R-INS-89** It finishes with an empty line, `Uninstalled. Your data is in <tracker home> (delete it yourself if you want it gone).` and, when `<tracker home>/app` exists, `To remove the program files too, run:  rm -rf <app path>`. The app, `states/` and `worklog/` are not deleted. Exit status 0.

### `bin/pr-reminder-test`

- **R-INS-90** `bin/pr-reminder-test on` finds the state directory (`STATE_DIR`, else the tracker's own resolution, R-STO-01), copies `config.json` (permissions kept) to `config.json.pr-reminder-test.bak` there (`{}` when there is no config), sets `reminder_business_hours` in `config.json` to `$HOURS` (default `0.05`), keeps every other key, writes the file with sorted keys, two-space indentation and a final newline, and prints `reminder_business_hours = <hours>. Config now:`, the file, and `Run '<script path as invoked> off' when you're done.`
- **R-INS-91** When the backup already exists, `on` prints `Already on (backup exists at <backup path>). Run 'off' first.` and changes nothing.
- **R-INS-92** `off` copies the backup over `config.json`, deletes the backup and prints `Restored. Config now:` and the file; with no backup it prints `Nothing to restore (no backup at <backup path>).` and changes nothing. Any other argument (or none) prints `usage: <script path as invoked> on|off   (HOURS=0.05 and STATE_DIR=... are overridable)`. Every case exits 0.
- **R-INS-93** `STATE_DIR` takes precedence over `AGENT_TRACKER_STATE_DIR`; with neither, the state directory is the one the tracker would use (`~/.agent-tracker/states` by default).

### Building a release

- **R-INS-94** `make-dist.sh` (it works from any current directory, in the folder holding it) writes `dist/agent-tracker-<VERSION>.tgz` there, where `<VERSION>` is the trimmed content of `VERSION`, creating `dist/`, prints that relative path on standard output and exits 0. The file is a gzip-compressed tar whose every member is under the folder `agent-tracker-<VERSION>/`.
- **R-INS-95** The archive holds the committed `HEAD` exactly: each tracked file with its committed content, nothing untracked or ignored, and no path marked `export-ignore` in `.gitattributes` (at least `tests/`, `spec/`, `conformance/`, `DEVELOPING.md`, `make-dist.sh`, `bin/pr-reminder-test`, `.gitignore` and `.gitattributes`). Uncommitted edits to tracked files never appear in it; untracked files do not block a build.
- **R-INS-96** When any tracked file has uncommitted changes (staged or not), `make-dist.sh` prints `commit your changes first` to standard error, exits 1 and writes no archive (it does not even create `dist/`).
- **R-INS-97** The archive installs: unpacked into an empty folder, its `install.sh --yes --no-launchd` succeeds and the installed app passes `install.sh --self-test`.

## Formats

### `config.json` after `install.sh --yes --port <port>` on a fresh machine

```json
{
  "workday": "09:00-17:00",
  "pr_watch": true,
  "tab_titles": true,
  "opencode": true,
  "briefing": true,
  "standup_recap": true,
  "digest_reminder": true,
  "standup_jira_projects": [],
  "standup_days": [
    0,
    1,
    3
  ],
  "standup_time": "11:00",
  "standup_recap_time": "10:45",
  "notification_sound": "Glass",
  "port": 47900
}
```

With `--yes` and no `--port` the last key is absent. `opencode` is `true` when `opencode` is found on the machine and `false` otherwise (R-INS-106). The sound is `Glass` when `/System/Library/Sounds/Glass.aiff` exists.

### `~/Library/LaunchAgents/local.agent-tracker.plist` (home `/Users/ada`, an interpreter that reports its own path as `/usr/bin/python3`; on a Mac the system Python reports a path under `/Library/Developer/CommandLineTools` instead)

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Rendered by the installer: /usr/bin/python3, /Users/ada/.agent-tracker/app/tracker.py, /Users/ada/.agent-tracker/app, /Users/ada/.agent-tracker/states/tracker.log, /Users/ada are filled in. -->
<plist version="1.0">
<dict>
  <key>Label</key><string>local.agent-tracker</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>/Users/ada/.agent-tracker/app/tracker.py</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/ada/.agent-tracker/app</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/Users/ada/.local/bin:/Users/ada/.opencode/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>StandardOutPath</key><string>/Users/ada/.agent-tracker/states/tracker.log</string>
  <key>StandardErrorPath</key><string>/Users/ada/.agent-tracker/states/tracker.log</string>
</dict>
</plist>
```

### `~/.claude/settings.json` after the install (interpreter as in the plist heading), from a file that held one Stop hook (`afplay`) and a `model` key

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "afplay /System/Library/Sounds/Glass.aiff"
          }
        ]
      },
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ],
            "async": true
          }
        ]
      }
    ],
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ]
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ],
            "async": true
          }
        ]
      }
    ],
    "PreToolUse": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ],
            "async": true
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ],
            "async": true
          }
        ]
      }
    ],
    "PermissionRequest": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ],
            "async": true
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "/Users/ada/.agent-tracker/app/bin/cc-hook"
            ],
            "async": true
          }
        ]
      }
    ]
  },
  "model": "opus",
  "env": {
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"
  }
}
```

### The output of `install.sh --yes --port <port>` (home `/Users/ada`, a `settings.json` already there, `gh` logged in, `claude` and `opencode` found, dashboard answering)

```
Claude Code: found
App: /Users/ada/.agent-tracker/app
Self-test: running the app against throwaway directories...
Self-test: passed
Settings: wrote /Users/ada/.agent-tracker/states/config.json
Hooks: installed; backup at /Users/ada/.claude/settings.json.bak-agent-tracker-20261217-214252
Skill agent-state: installed
Skill worklog-digest: installed
OpenCode plugin: linked /Users/ada/.config/opencode/plugins/agent-tracker
launchd: started local.agent-tracker
GitHub CLI: logged in to github.com
Claude CLI: found

Installed.
  Dashboard:  http://127.0.0.1:47900/
  Config:     /Users/ada/.agent-tracker/states/config.json
  Uninstall:  /Users/ada/.agent-tracker/app/uninstall.sh

Restart any open Claude Code sessions so they pick up the hooks. OpenCode picks up the plugin on its own.
Changing gh_host later needs a re-run of the installer, because the digest skill has it filled in.
```

### The output of `uninstall.sh` after that install

```
launchd: removed /Users/ada/Library/LaunchAgents/local.agent-tracker.plist
Hooks: removed; backup at /Users/ada/.claude/settings.json.bak-agent-tracker-20261217-214254
Skill agent-state: removed
Skill worklog-digest: removed
OpenCode plugin: removed

Uninstalled. Your data is in /Users/ada/.agent-tracker (delete it yourself if you want it gone).
To remove the program files too, run:  rm -rf /Users/ada/.agent-tracker/app
```

## Edge cases

- Given `--port 0`, `--port -5` or `--port 70000`, when `install.sh --yes --no-launchd` runs, then it exits 0 and stores the number (R-INS-99).
- Given a `settings.json` of `{"env": [], "model": "x"}` and `tab_titles` false, when `install.sh --yes` runs, then the hooks are installed and `env` stays `[]` (R-INS-47).
- Given a `settings.json` with an older tracker handler under `Stop` and `"env": "x"`, when `install.sh --yes` runs, then it says `Hooks: skipped (...)`, the older handler is gone from the file and no backup is left (R-INS-102).
- Given a `config.json` of mode 0644 and `--yes --port N`, when the installer runs, then the new file has mode 0600 and the backup 0644 (R-INS-101).
- Given a template with an unfilled placeholder on a second install, when it runs, then it exits non-zero with `app.prev` still on disk and the new app live (R-INS-55).
- Given a previous install and a copy whose `bin/cc-hook` prints nothing, when `install.sh` runs, then it prints the failure lines, `Your previous install was put back.`, exits 1, and the old app (with any file the user added) is back (R-INS-19).
- Given a fresh machine and the same broken copy, when it runs, then `<tracker home>/app` does not exist, `states` and `worklog` do, and exit status is 1 (R-INS-19, R-INS-20).
- Given a `settings.json` holding `[]`, when `install.sh` runs, then the file is unchanged, no backup remains, the hooks line says why, and the other steps still run (R-INS-47).
- Given an existing `~/.claude/skills/agent-state` folder with no marker, when `install.sh` runs, then the folder is untouched and the summary has a note (R-INS-53).
- Given `--yes` on a machine with an existing `config.json`, when `install.sh` runs, then the file is kept as it is unless `--port` or a pinned tool path changes it, in which case one backup of the old file exists (R-INS-26, R-INS-36).
- Given `launchctl print` that keeps succeeding, when `install.sh` runs, then `bootstrap` is called after about 10 seconds anyway (R-INS-65).
- Given a `bootstrap` that fails once and then succeeds, when `install.sh` runs, then the second try is made after about a second and the agent counts as started (R-INS-66).
- Given a plist that fails the lint, when `install.sh` runs, then the existing plist keeps its content and no `launchctl` call is made (R-INS-63).
- Given `--in-place` run from the folder that is also `<tracker home>/app`, when `install.sh` runs, then nothing is copied (R-INS-17).
