# Agent tracker

A small background process for macOS that keeps an eye on your Claude Code and OpenCode
sessions. It tells you when a session needs your input, serves a local dashboard, watches your
open pull requests and keeps a monthly work log you can turn into digests.

[![The dashboard with its parts labelled: PR news in the banner, every agent session in your priority order, forgotten sessions, your open pull requests and release cards](docs/dashboard.png)](docs/dashboard-full.png)

*Click the picture for the full dashboard, with its details explained. All names and data in it are invented.*

The dashboard listens on `127.0.0.1` only (port 47823 unless you chose another) and all data lives
under `~/.agent-tracker`. Some features send text to outside tools, each of which you can switch off in
`config.json` (see Settings below):

- The morning briefing and the standup recap (both on by default) send work-log text, session titles and
  summaries to `claude -p`. Turn them off with `"briefing": false` and `"standup_recap": false`.
- The standup recap also looks up ticket epics in Jira through `acli`; it stops when you turn the recap
  off. The "Not yet in prod" release cards use `gh` and `acli` too; they exist only for the repos listed
  in `"release_notes"`, and an empty list (the default) turns them off.
- The pull request watcher queries GitHub through `gh`. Turn it off with `"pr_watch": false`.

## What it does

- Tracks every Claude Code and OpenCode session and shows its state (working, waiting for you, done).
- Sends a notification when a session needs input, and reminders while it keeps waiting
  (counted in business hours).
- Serves a dashboard with the sessions, your open pull requests (through `gh`), a morning briefing
  and a standup recap.
- Writes a work log per month, and ships two Claude Code skills: `agent-state` (lets a session
  report its own state) and `worklog-digest` (writes monthly and annual summaries).

## Requirements

- macOS.
- Python 3.15 or newer, from Homebrew or python.org (the macOS Command Line Tools Python is too old).
  The installer picks the first of `$AGENT_TRACKER_PYTHON`, `/opt/homebrew/bin/python3`,
  `/usr/local/bin/python3`, `/usr/bin/python3`, `/opt/homebrew/bin/python3.15` and
  `/usr/local/bin/python3.15` that reports 3.15 or newer. Set `AGENT_TRACKER_PYTHON` to the path of
  another interpreter to make it the first choice. The Python helper commands below
  (`agent-state`, `briefing`, `standup`) start under any Python 3 and re-run themselves with the same
  candidate list; if none is 3.15 or newer they print one line saying so and exit 1.
- Claude Code, started at least once. Optional: OpenCode, `gh` (logged in) for pull requests,
  `acli` for ticket details.

## Install

Unpack the release archive, then from the unpacked folder:

    ./install.sh

It asks a few questions (each has a default). Options:

- `--yes` take every default and ask nothing
- `--no-launchd` do not set up the launchd agent that keeps the tracker running
- `--in-place` use the unpacked folder as the app instead of copying it (nothing is copied, so there is
  no previous app to put back if the self-test fails)
- `--port N` the dashboard port to store
- `--self-test` run the self-test and exit

The installer copies the app to `~/.agent-tracker/app`, writes your settings to
`~/.agent-tracker/states/config.json`, adds the tracker's hooks to `~/.claude/settings.json`
(a backup is made first), installs the two skills, links the OpenCode plugin (when you track OpenCode sessions and `opencode` is found) and, unless told
not to, starts a launchd agent. It also copies the notification sound (when the app folder holds
one) to `~/Library/Sounds`.

Right after the app is copied, the installer runs a self-test against throwaway directories. If it
fails, the previous app is put back and nothing else changes.

## Settings

Settings live in `~/.agent-tracker/states/config.json` and are re-read at the start of every poll, so
an edit takes effect within a poll interval. The exception is `port`, which needs a restart of the
tracker. Every setting, its default and its meaning is in the settings table of `spec/01-storage.md`.

To stop the tracker looking for OpenCode sessions (for example when OpenCode is not installed), set
`"opencode": false`; the installer asks `Track OpenCode sessions?`. With it off, no `opencode` process
is started, nothing about OpenCode is logged or shown, and OpenCode sessions already listed stay as they were.

## Use

Open the dashboard in a browser at `http://127.0.0.1:<port>/` (the port you chose at install).
Sessions appear as soon as Claude Code or OpenCode starts one.

The installer asks for an optional background picture and copies it into the app folder. To change it,
re-run the installer or replace `background.<ext>` in `~/.agent-tracker/app` (it shows at the next page load).

Helper commands live in `~/.agent-tracker/app/bin`:

- `briefing` and `standup` preview the morning briefing and the standup recap
  (`--show-input`, `--dry-run`)
- `worklog-digest [YYYY-MM | year YYYY]` starts a session that writes a monthly digest or an
  annual summary
- `agent-state` is what the `agent-state` skill calls to report a session's state

## Uninstall

    ~/.agent-tracker/app/uninstall.sh

removes the tracker's own entries (hooks, skills, plugin link, notification sound, launchd agent)
and leaves your data and everything else in your settings alone. The program files in
`~/.agent-tracker/app` stay in place. Add `--no-launchd` to leave launchd untouched.

## Building a release (from a git clone)

`make-dist.sh` is not part of the release archive; it is for people working from a git clone.
`./make-dist.sh` writes `dist/agent-tracker-<VERSION>.tgz` from the committed state of the
repository (it refuses to run while tracked files have uncommitted changes). Files marked
`export-ignore` in `.gitattributes` are left out of the archive.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).
