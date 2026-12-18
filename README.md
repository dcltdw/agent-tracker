# Agent tracker

A small background process for macOS that keeps an eye on your Claude Code and OpenCode
sessions. It tells you when a session needs your input, serves a local dashboard, watches your
open pull requests and keeps a monthly work log you can turn into digests.

Everything stays on your machine: the dashboard listens on `127.0.0.1` only, and all data lives
under `~/.agent-tracker`.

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
- Python 3.15 or newer (the installer looks for one and tells you what to do if it finds none).
- Claude Code, started at least once. Optional: OpenCode, `gh` (logged in) for pull requests,
  `acli` for ticket details.

## Install

Unpack the release archive, then from the unpacked folder:

    ./install.sh

It asks a few questions (each has a default). Options:

- `--yes` take every default and ask nothing
- `--no-launchd` do not set up the launchd agent that keeps the tracker running
- `--in-place` use the unpacked folder as the app instead of copying it
- `--port N` the dashboard port to store
- `--self-test` run the self-test and exit

The installer copies the app to `~/.agent-tracker/app`, writes your settings to
`~/.agent-tracker/states/config.json`, adds the tracker's hooks to `~/.claude/settings.json`
(a backup is made first), installs the two skills, links the OpenCode plugin and, unless told
not to, starts a launchd agent. It also copies the notification sound (when the app folder holds
one) to `~/Library/Sounds`.

Right after the app is copied, the installer runs a self-test against throwaway directories. If it
fails, the previous app is put back and nothing else changes.

## Use

Open the dashboard in a browser at `http://127.0.0.1:<port>/` (the port you chose at install).
Sessions appear as soon as Claude Code or OpenCode starts one.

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
