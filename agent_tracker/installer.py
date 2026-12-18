"""install.sh's program (spec/08-install.md): preflight, app copy, self-test, questions, hooks, skills, plugin, launchd,
the steps only the user can do, and the summary."""
import argparse
import os
import re
import sys

from . import install_files as files
from . import install_questions as questions
from .fsutil import write_atomic
from .install_background import ask_background
from .install_ctx import Context, read_config_object
from .install_launchd import config_port, install_agent
from .install_selftest import run_self_test
from .install_steps import manual_steps, hooks_step, plugin_step, skills_step
from .install_ui import Cancelled, ask_yes_no, manual_step, say, say_err

RESTART = "Restart any open Claude Code sessions so they pick up the hooks. OpenCode picks up the plugin on its own."
NO_RESTART = "OpenCode picks up the plugin on its own."
GH_HOST_LINE = "Changing gh_host later needs a re-run of the installer, because the digest skill has it filled in."
USAGE = "usage: install.sh [--yes] [--no-launchd] [--in-place] [--self-test] [--port N] [-h]"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write(self.format_usage())
        sys.stderr.write("install.sh: error: %s\n" % message)
        sys.exit(2)


def _port(text):
    if not re.fullmatch(r"[+-]?[0-9]+", text):
        raise argparse.ArgumentTypeError("invalid integer value: %r" % text)
    return int(text)


def parse_args(argv):
    p = _Parser(prog="install.sh", usage=USAGE.replace("usage: ", ""), allow_abbrev=False,
                description="Install the agent tracker under ~/.agent-tracker.")
    p.add_argument("--yes", action="store_true", help="answer every question with its default; nothing waits")
    p.add_argument("--no-launchd", action="store_true", help="no launchd agent and no dashboard check")
    p.add_argument("--in-place", action="store_true", help="use the folder holding install.sh as the app (no copy)")
    p.add_argument("--self-test", action="store_true", help="run the self-test and exit")
    p.add_argument("--port", type=_port, default=None, metavar="N", help="the dashboard port to store")
    return p.parse_args(argv)


def tracker_home():
    default = os.path.join(os.path.expanduser("~"), ".agent-tracker")
    value = os.environ.get("AGENT_TRACKER_HOME")
    if not value or not value.strip():
        return default, False
    chosen = os.path.expanduser(value.strip())
    return chosen, os.path.normpath(chosen) != os.path.normpath(default)


def self_test_command(source):
    failures = run_self_test(source)
    if not failures:
        say("Self-test: passed")
        return 0
    say("Self-test failed:")
    for f in failures:
        say("  - " + f)
    return 1


def check_claude_code(ctx):
    """R-INS-24/25."""
    def found():
        return os.path.isdir(os.path.join(os.path.expanduser("~"), ".claude")) or files.find_tool("claude") is not None
    if found():
        say("Claude Code: found")
        return
    if ctx.yes:
        say("Claude Code: not found; hooks and skills will be skipped")
    else:
        if manual_step("Claude Code", ["Install Claude Code (https://claude.com/claude-code) and start it once, then come back."],
                       found, True):
            say("Claude Code: found")
            return
        say("Claude Code: not found; hooks and skills will be skipped")
    ctx.note("Claude Code was not found, so its hooks and skills were not installed; re-run the installer after installing it")


def prepare_app(ctx, args, source):
    """Steps 2 and 3 of the install. Returns the previous app folder (or None); exits 1 on a failed self-test."""
    th, moved = tracker_home()
    app_in_tracker = os.path.join(th, "app")
    in_place = args.in_place
    from_installed = os.path.realpath(source) == os.path.realpath(app_in_tracker)
    previous = None
    if in_place or from_installed:
        ctx.app = os.path.realpath(source) if in_place else app_in_tracker
        say("App: %s%s" % (ctx.app, " (in place)" if in_place else ""))
        state, worklog = files.local_json_dirs(ctx.app)
    else:
        ctx.app, previous = files.copy_app(source, th, moved)
        say("App: " + ctx.app)
        state = worklog = None
    ctx.set_config_path(state or os.path.join(th, "states"))
    ctx.worklog_dir = worklog or os.path.join(th, "worklog")
    os.makedirs(ctx.state_dir, exist_ok=True)
    os.makedirs(ctx.worklog_dir, exist_ok=True)
    say("Self-test: running the app against throwaway directories...")
    undo = not (in_place or from_installed)
    try:
        failures = run_self_test(ctx.app)
    except BaseException:
        if undo:
            files.restore_app(ctx.app, previous)
        raise
    if failures:
        if undo:
            files.restore_app(ctx.app, previous)
        say("Self-test failed; nothing else was changed.")
        for f in failures:
            say("  - " + f)
        if previous:
            say("Your previous install was put back.")
        sys.exit(1)
    say("Self-test: passed")
    return previous


def settings_step(ctx, previous=None):
    """Questions and `config.json` (R-INS-26 to R-INS-38)."""
    existing = read_config_object(ctx.config_path)
    ctx.saved = existing
    existing_obj = existing or {}
    keep = bool(existing_obj) and (ctx.yes or ask_yes_no("Keep your current settings and skip the questions?"))
    plugin = True
    if keep:
        plugin = existing_obj.get("opencode") is not False         # R-INS-106
        ctx.cfg = dict(existing_obj)
        say("Settings: kept " + ctx.config_path)
        if ctx.port is not None:
            ctx.cfg["port"] = ctx.port
        ctx.save_config(announce=True)
        ask_background(ctx, previous)          # R-INS-108: a file, not a setting, so asked after a kept config too
        return plugin
    if ctx.yes:
        opencode_found = files.find_tool("opencode") is not None
        answers, asked = questions.default_config_values(existing_obj, opencode_found), False
    else:
        answers, plugin = questions.ask_all(existing_obj, files.find_tool("opencode") is not None)
        asked = True
        ask_background(ctx, previous)
    answers.setdefault("standup_jira_projects", [])
    ctx.cfg = questions.build_config(existing_obj, answers, asked, ctx.port)
    ctx.save_config(announce=True)
    return plugin


def write_private(path, text):
    write_atomic(path, text, 0o600)


def summary(ctx):
    port = config_port(ctx.cfg)
    say()
    say("Installed.")
    say("  Dashboard:  http://127.0.0.1:%d/" % port)
    say("  Config:     " + ctx.config_path)
    say("  Uninstall:  " + os.path.join(ctx.app, "uninstall.sh"))
    if ctx.notes:
        say()
        say("Skipped or unconfirmed:")
        for n in ctx.notes:
            say("  - " + n)
    say()
    say(RESTART if ctx.hooks_installed else NO_RESTART)
    say(GH_HOST_LINE)


def install(args, source):
    ctx = Context(args.yes, args.no_launchd, args.port)
    ctx.python = sys.executable
    check_claude_code(ctx)
    previous = prepare_app(ctx, args, source)
    line = files.install_sound(ctx.app)
    if line:
        say(line)
    plugin = settings_step(ctx, previous)
    hooks_step(ctx)
    skills_step(ctx)
    plugin_step(ctx, plugin)
    if ctx.no_launchd:
        say("launchd: skipped (--no-launchd)")
    else:
        line, note = install_agent(ctx.python, ctx.app, ctx.state_dir, write_private)
        say(line)
        ctx.note(note)
    if previous:
        files.carry_background(ctx.app, previous, not ctx.drop_previous_background)
    manual_steps(ctx)
    summary(ctx)
    return 0


def main(argv=None, source=None):
    if sys.platform != "darwin":
        say_err("The agent tracker installer supports macOS only.")
        return 1
    args = parse_args(sys.argv[1:] if argv is None else argv)
    source = os.path.dirname(os.path.dirname(os.path.realpath(__file__))) if source is None else source
    try:
        if args.self_test:
            return self_test_command(source)
        return install(args, source)
    except (Cancelled, KeyboardInterrupt):
        say()
        say("Cancelled. Nothing is half-written; run the installer again to continue.")
        return 130
