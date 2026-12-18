"""The installer's steps after the config: Claude Code hooks, skills, the OpenCode plugin and the steps only the user can
do (R-INS-39 to R-INS-59, R-INS-70 to R-INS-77)."""
import copy
import os

from . import install_config as ic
from .install_files import (SKILLS, backup_copy, find_tool, install_skill, is_executable_file, link_plugin,
                            remove_path, skill_is_ours, tool_dirs)
from .install_launchd import config_port, dashboard_ok, run_tool
from .install_ui import ask_yes_no, manual_step, pause, say

SETTINGS_URL = "x-apple.systempreferences:com.apple.Notifications-Settings.extension"
NO_CLAUDE_DIR = "no ~/.claude"


def claude_dir():
    return os.path.join(os.path.expanduser("~"), ".claude")


def on(cfg, key):
    """A feature switch as the tracker reads it: a boolean, on when absent or not a boolean (R-STO-37)."""
    value = cfg.get(key)
    return value if isinstance(value, bool) else True


# --- hooks

def hooks_step(ctx):
    cdir = claude_dir()
    if not os.path.isdir(cdir):
        say("Hooks: skipped (%s)" % NO_CLAUDE_DIR)
        ctx.note("Claude Code hooks were not installed because %s does not exist; start Claude Code once, then "
                 "re-run the installer" % cdir)
        return
    settings = os.path.join(cdir, "settings.json")
    hook = os.path.join(ctx.app, "bin", "cc-hook")
    with_env = on(ctx.cfg, "tab_titles")
    if not os.path.lexists(settings):
        data = {}
        ic.add_all(data, hook, ctx.python, with_env)
        ic.save_settings(settings, data, 0o600)
        say("Hooks: installed in a new " + settings)
        ctx.hooks_installed = True
        return
    try:
        data = ic.load_settings(settings)
    except ic.SettingsError as exc:
        return _hooks_skipped(ctx, str(exc))
    original = copy.deepcopy(data)
    backup = backup_copy(settings, "bak-agent-tracker")
    try:
        ic.remove_older_hooks(data, hook)
        if data != original:                  # R-INS-102: written before a refusal
            ic.save_settings(settings, data)
        if with_env:
            ic.check_env(data)
        ic.add_hooks(data, hook, ctx.python)
        if with_env:
            ic.add_title_env(data)
        else:
            ic.remove_title_env(data)
    except ic.SettingsError as exc:
        os.unlink(backup)
        return _hooks_skipped(ctx, str(exc))
    if data == original:
        os.unlink(backup)
        say("Hooks: already installed")
    else:
        ic.save_settings(settings, data)
        say("Hooks: installed; backup at " + backup)
    ctx.hooks_installed = True


def _hooks_skipped(ctx, reason):
    say("Hooks: skipped (%s)" % reason)
    ctx.note("Claude Code hooks were not installed: %s" % reason)


# --- skills

def skills_step(ctx):
    cdir = claude_dir()
    if not os.path.isdir(cdir):
        say("Skills: skipped (%s)" % NO_CLAUDE_DIR)
        ctx.note("Claude Code skills were not installed because %s does not exist; start Claude Code once, then "
                 "re-run the installer" % cdir)
        return
    skills_dir = os.path.join(cdir, "skills")
    host = ctx.cfg.get("gh_host")
    values = {"AGENT_STATE": os.path.join(ctx.app, "bin", "agent-state"),
              "DIGEST_BIN": os.path.join(ctx.app, "bin", "worklog-digest"), "WORKLOG": ctx.worklog_dir,
              "GH_HOST": host if isinstance(host, str) and host else "github.com"}
    for name in SKILLS:
        if name == "worklog-digest" and not on(ctx.cfg, "digest_reminder"):
            path = os.path.join(skills_dir, name)
            if os.path.lexists(path) and skill_is_ours(path, ctx.app):
                remove_path(path)
                say("Skill worklog-digest: removed (digest reminder is off)")
            continue
        line, note = install_skill(name, ctx.app, values, skills_dir)
        say(line)
        ctx.note(note)


def plugin_step(ctx, wanted):
    if find_tool("opencode") is None or not wanted:
        return
    line, note = link_plugin(ctx.app)
    say(line)
    ctx.note(note)


# --- the steps only the user can do

def _pin_tool(ctx, name, found):
    """R-INS-74: write the full path of a tool the tracker could not find on its own."""
    key = name + "_path"
    if key in ctx.cfg:
        value = ctx.cfg[key]
        if isinstance(value, str) and is_executable_file(os.path.expanduser(value)):
            return
    elif any(is_executable_file(os.path.join(d, name)) for d in tool_dirs()[:1] + tool_dirs()[2:]):
        return
    ctx.cfg[key] = found
    ctx.save_config()
    say("%s: the tracker cannot find it on its own, so %s is set to %s" % (name, key, found))
    ctx.note("%s is not in a place the tracker searches, so %s in %s points at %s" % (name, key, ctx.config_path, found))


def github_step(ctx):
    if not on(ctx.cfg, "pr_watch"):
        return
    host = ctx.cfg.get("gh_host")
    host = host if isinstance(host, str) and host else "github.com"
    if manual_step("GitHub CLI", ["In another terminal run:  gh auth login --hostname " + host,
                                  "(Install gh first if needed: brew install gh)"],
                   lambda: run_tool("gh", "auth", "status", "--hostname", host), ctx.interactive):
        say("GitHub CLI: logged in to " + host)
        return
    if ctx.interactive and ask_yes_no("Turn the PR watcher off for now?"):
        ctx.cfg["pr_watch"] = False
        ctx.save_config()
        ctx.note("PR watcher turned off (gh is not logged in to %s); log in and set pr_watch to true in %s"
                 % (host, ctx.config_path))
    else:
        ctx.note("PR watcher is on but gh is not logged in to %s; run: gh auth login --hostname %s" % (host, host))


def jira_step(ctx):
    projects = ctx.cfg.get("standup_jira_projects")
    if not on(ctx.cfg, "standup_recap") or not isinstance(projects, list) or not projects:
        return
    if manual_step("Jira CLI (acli)", ["In another terminal run:  acli jira auth login --web",
                                       "(Install acli first if needed: brew tap atlassian/homebrew-acli && brew install acli)"],
                   lambda: run_tool("acli", "jira", "auth", "status"), ctx.interactive):
        say("Jira CLI: logged in")
        found = find_tool("acli")
        if found:
            _pin_tool(ctx, "acli", found)
        return
    if ctx.interactive and ask_yes_no("Clear the Jira projects for now?"):
        ctx.cfg["standup_jira_projects"] = []
        ctx.save_config()
        ctx.note("Jira projects cleared (acli is not logged in); log in and add them to standup_jira_projects in %s"
                 % ctx.config_path)
    else:
        ctx.note("Standup recap has Jira projects but acli is not logged in; run: acli jira auth login --web")


def claude_step(ctx):
    if not on(ctx.cfg, "briefing") and not on(ctx.cfg, "standup_recap"):
        return
    if manual_step("Claude CLI", ["Install Claude Code's CLI so `claude` is on your PATH."],
                   lambda: find_tool("claude") is not None, ctx.interactive):
        say("Claude CLI: found")
        _pin_tool(ctx, "claude", find_tool("claude"))
        return
    if ctx.interactive and ask_yes_no("Turn the morning briefing and standup recap both off for now?"):
        ctx.cfg["briefing"] = False
        ctx.cfg["standup_recap"] = False
        ctx.save_config()
        ctx.note("Briefing and standup recap turned off (claude is not on your PATH); install it and turn them on in %s"
                 % ctx.config_path)
    else:
        ctx.note("Briefing or standup recap is on but `claude` is not on your PATH")


def _osascript():
    d = os.environ.get("AGENT_TRACKER_TEST_DIR")
    return os.path.join(d, "bin", "osascript") if d else "/usr/bin/osascript"


def _notify(ctx):
    sound = ctx.cfg.get("notification_sound")
    sound = sound if isinstance(sound, str) else "Glass"
    script = ["-e", "on run argv", "-e",
              "display notification (item 2 of argv) with title (item 1 of argv)" + (" sound name (item 3 of argv)" if sound else ""),
              "-e", "end run", "--", "Agent tracker", "Notifications are working."]
    if sound:
        script.append(sound)
    run_tool(_osascript(), *script)


def notification_step(ctx):
    """R-INS-75/76: interactive only; up to three rounds."""
    if ctx.yes:
        return
    for _ in range(3):
        _notify(ctx)
        if ask_yes_no("Did you see a notification from the agent tracker?", default=False):
            say("Notifications: working")
            return
        say("System Settings → Notifications → Script Editor: turn on Allow Notifications and set the style to "
            "Persistent. (Script Editor appears in that list only after its first notification, which was just sent.)")
        run_tool("open", SETTINGS_URL)
        pause()
    ctx.note("Notifications were not confirmed; see the Notifications settings for Script Editor")


def dashboard_step(ctx):
    if ctx.no_launchd:
        return
    port = config_port(ctx.cfg)
    ok = manual_step("Dashboard", ["If another tracker holds port %d, set a different `port` in %s and re-run the installer; "
                                   "otherwise see %s." % (port, ctx.config_path, os.path.join(ctx.state_dir, "tracker.log"))],
                     lambda: dashboard_ok(port, ctx.state_dir), ctx.interactive)
    if not ok:
        ctx.note("The dashboard did not answer at http://127.0.0.1:%d/" % port)
    elif ctx.interactive and ask_yes_no("Open the dashboard now?"):
        run_tool("open", "http://127.0.0.1:%d/" % port)


def manual_steps(ctx):
    for step in (github_step, jira_step, claude_step, notification_step, dashboard_step):
        step(ctx)
