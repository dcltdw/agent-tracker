"""Stage 8 conformance: installing, upgrading, uninstalling and building a release.

Every test runs install.sh, uninstall.sh, make-dist.sh or bin/pr-reminder-test the way a user would, with the sandbox's
temporary HOME (the installer finds ~/.claude, ~/.config, ~/Library and ~/.agent-tracker there) and the recording fakes
for launchctl, plutil, open, osascript, gh and acli first on PATH, so no real launchd, notification or login is touched.
The app is installed from a copy of the implementation, never from the implementation itself. Launchd tests start a tiny
stand-in dashboard that answers /api/health on the port they hand the installer (never the default port). make-dist tests
run in a throw-away `git clone` of the implementation and are skipped when it is not a clean git checkout. Rules are in
spec/08-install.md; each test names the rules it checks on a `Rules:` line.
"""
import glob
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from harness import IMPL, Sandbox, TrackerCase
from harness.sandbox import FAKE, read_json



def src_ignore(dirpath, names):
    """What a copy to install from leaves out: dev folders anywhere, and the root's private or per-machine files."""
    out = {n for n in names if n in (".git", ".superpowers", "__pycache__", "tests", "dist", ".DS_Store")}
    if os.path.abspath(dirpath) == os.path.abspath(IMPL):
        out |= {n for n in names if n in ("conformance", "spec", "local.json", "local-banned.txt", "PUBLISHING-PERSONAL.md")
                or n.startswith(("PLAN", "background.", "notification."))}
    return out


PY = subprocess.check_output([sys.executable, "-c", "import sys; print(sys.executable)"], text=True).strip()
STAMP = r"\d{8}-\d{6}"
GLASS = os.path.exists("/System/Library/Sounds/Glass.aiff")
DEFAULT_SOUND = "Glass" if GLASS else ""      # what --yes stores when nothing else is configured
DEFAULT_SOUND_ANSWER = "Glass" if GLASS else "none"
AFPLAY = {"type": "command", "command": "afplay x"}
SEED = {"hooks": {"Stop": [{"hooks": [AFPLAY]}]}, "model": "opus"}
EVENTS = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "SessionEnd"]
NOTE_TOOLS = ("gh", "acli", "claude", "opencode", "osascript", "launchctl", "plutil", "open")
QUIET_OSA = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e",
             "end run", "--", "Agent tracker", "Notifications are working."]
SOUND_OSA = ["-e", "on run argv", "-e",
             "display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)", "-e",
             "end run", "--", "Agent tracker", "Notifications are working."]
RESTART = "Restart any open Claude Code sessions so they pick up the hooks. OpenCode picks up the plugin on its own."
GH_HOST_LINE = "Changing gh_host later needs a re-run of the installer, because the digest skill has it filled in."
SETTINGS_URL = "x-apple.systempreferences:com.apple.Notifications-Settings.extension"


def real_has(name):
    """True when the real machine has `name` where the installer would find it, whatever the sandbox does."""
    return any(os.path.isfile(os.path.join(d, name)) and os.access(os.path.join(d, name), os.X_OK)
               for d in ("/opt/homebrew/bin", "/usr/local/bin"))


def jtext(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def snapshot(root):
    """Every file under root (relative path -> bytes, or the link target for a link), to compare before and after."""
    out = {}
    for dirpath, dirs, files in os.walk(root):
        for name in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            p = os.path.join(dirpath, name)
            out[os.path.relpath(p, root)] = os.readlink(p) if os.path.islink(p) else read_bytes(p)
    return out


def make_src(sb, name="src", edits=None):
    """A copy of the implementation to install from, with `edits` {relative path: text} written into it."""
    dest = os.path.join(sb.root, name)
    shutil.copytree(IMPL, dest, symlinks=True, ignore=src_ignore)
    for rel, text in (edits or {}).items():
        write(os.path.join(dest, rel), text)
    return dest


class Where:
    """The paths an install under one sandbox's HOME touches."""

    def __init__(self, sb, tracker_home=None):
        self.sb = sb
        self.home = sb.home
        self.th = tracker_home or os.path.join(sb.home, ".agent-tracker")
        self.app = os.path.join(self.th, "app")
        self.states = os.path.join(self.th, "states")
        self.worklog = os.path.join(self.th, "worklog")
        self.config = os.path.join(self.states, "config.json")
        self.claude = os.path.join(sb.home, ".claude")
        self.settings = os.path.join(self.claude, "settings.json")
        self.skills = os.path.join(self.claude, "skills")
        self.link = os.path.join(sb.home, ".config", "opencode", "plugins", "agent-tracker")
        self.agents = os.path.join(sb.home, "Library", "LaunchAgents")
        self.plist = os.path.join(self.agents, "local.agent-tracker.plist")
        self.sounds = os.path.join(sb.home, "Library", "Sounds")

    def settings_json(self):
        return read_json(self.settings, None)

    def config_json(self):
        return read_json(self.config, None)

    def settings_backups(self):
        return sorted(glob.glob(self.settings + ".bak-agent-tracker-*"))

    def config_backups(self):
        return sorted(glob.glob(self.config + ".bak-*"))


def prep_home(sb, settings=None, claude=True, tools=True, gh=True):
    """A HOME with Claude Code started once, `claude` and `acli` where the tracker searches, and `gh` logged in."""
    if claude:
        os.makedirs(os.path.join(sb.home, ".claude"), exist_ok=True)
    if settings is not None:
        write(os.path.join(sb.home, ".claude", "settings.json"), settings if isinstance(settings, str) else jtext(settings))
    if tools:
        d = os.path.join(sb.home, ".local", "bin")
        os.makedirs(d, exist_ok=True)
        for name in ("claude", "acli"):
            os.symlink(FAKE, os.path.join(d, name))
    if gh:
        sb.answer("gh", ["auth", "status"])


def teach_launchd(sb, lint=0):
    sb.answer("launchctl", ["bootout"])
    sb.answer("launchctl", ["bootstrap"])
    sb.answer("plutil", ["-lint"], code=lint)


def run_install(sb, src, *args, stdin="", env=None, timeout=180):
    e = {"AGENT_TRACKER_PYTHON": sys.executable}
    e.update(env or {})
    return sb.run_sh(os.path.join(src, "install.sh"), *args, stdin=stdin, env=e, timeout=timeout)


def run_uninstall(sb, script, *args, env=None):
    e = {"AGENT_TRACKER_PYTHON": sys.executable}
    e.update(env or {})
    return sb.run_sh(script, *args, env=e)


def in_order(test, text, items):
    pos = 0
    for item in items:
        i = text.find(item, pos)
        test.assertGreaterEqual(i, 0, "%r missing, or out of order, in:\n%s" % (item, text))
        pos = i + len(item)


def stamp_free(text):
    return re.sub(r"\.bak-agent-tracker-" + STAMP, ".bak-agent-tracker-STAMP", re.sub(r"\.bak-" + STAMP, ".bak-STAMP", text))


class HealthStub:
    """A stand-in dashboard: answers GET /api/health with {"state_dir": <state_dir>} on 127.0.0.1:<port>."""

    def __init__(self, port, state_dir):
        body = json.dumps({"state_dir": state_dir}).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class InstallCase(TrackerCase):
    """A sandbox with a started-once Claude Code and a copy of the app to install from."""

    def setUp(self):
        super().setUp()
        self.w = Where(self.sb)

    def home(self, **kw):
        prep_home(self.sb, **kw)

    def src(self, name="src", edits=None):
        """The copy to install from; the same plain copy again when asked for the same name twice."""
        dest = os.path.join(self.sb.root, name)
        if edits is None and os.path.isdir(dest):
            return dest
        return make_src(self.sb, name, edits)

    def install(self, *args, src=None, stdin="", env=None):
        return run_install(self.sb, src or self.src(), *args, stdin=stdin, env=env)

    def yes(self, *args, src=None, env=None):
        p = self.install("--yes", "--no-launchd", *args, src=src, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def stub(self, state_dir=None):
        stub = HealthStub(self.sb.port, state_dir or self.w.states)
        self.addCleanup(stub.close)
        return stub

    def calls_argv(self, tool):
        return [c["argv"] for c in self.sb.calls(tool)]


# --------------------------------------------------------------------------------------------- command line

class CommandLine(InstallCase):
    def wrapper(self, name, version_ok):
        """A stand-in interpreter: answers the version check as asked, records the arguments of any other call and
        then runs the real interpreter."""
        path = os.path.join(self.sb.root, name)
        rec = path + ".rec"
        check = "exec %s \"$@\"" % sys.executable if version_ok else "exit 1"
        write(path, "#!/bin/bash\nif [ \"$1\" = \"-c\" ]; then %s; fi\nprintf '%%s\\n' \"$@\" > %s\nexec %s \"$@\"\n"
              % (check, rec, sys.executable))
        os.chmod(path, 0o755)
        return path, rec

    def test_install_sh_picks_the_interpreter_and_passes_arguments(self):
        """Rules: R-INS-01"""
        self.home()
        path, rec = self.wrapper("py-ok.sh", True)
        p = self.sb.run_sh(os.path.join(self.src(), "install.sh"), "--self-test", env={"AGENT_TRACKER_PYTHON": path})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        args = read(rec).splitlines()
        self.assertEqual(args[-1], "--self-test")
        self.assertIn("Self-test: passed", p.stdout)
        # a candidate that fails the version check is skipped for the next one
        bad, bad_rec = self.wrapper("py-old.sh", False)
        p = self.sb.run_sh(os.path.join(self.src(), "install.sh"), "--self-test", env={"AGENT_TRACKER_PYTHON": bad})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(bad_rec))
        self.assertIn("Self-test: passed", p.stdout)

    def test_install_sh_passes_the_installers_exit_status_on(self):
        """Rules: R-INS-01"""
        src = self.src(edits={"tracker.py": "import sys\nsys.exit(3)\n"})
        p = self.sb.run_sh(os.path.join(src, "install.sh"), "--self-test", env={"AGENT_TRACKER_PYTHON": sys.executable})
        self.assertEqual(p.returncode, 1)
        self.assertTrue(p.stdout.startswith("Self-test failed:\n"), p.stdout)

    def test_uninstall_sh_picks_the_interpreter_and_passes_arguments(self):
        """Rules: R-INS-02"""
        self.home()
        path, rec = self.wrapper("py-ok.sh", True)
        script = os.path.join(self.src(), "uninstall.sh")
        p = self.sb.run_sh(script, "--no-launchd", env={"AGENT_TRACKER_PYTHON": path})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(read(rec).splitlines()[-1], "--no-launchd")
        self.assertIn("Uninstalled.", p.stdout)
        bad, bad_rec = self.wrapper("py-old.sh", False)
        p = self.sb.run_sh(script, "--no-launchd", env={"AGENT_TRACKER_PYTHON": bad})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(bad_rec))
        self.assertIn("Uninstalled.", p.stdout)

    def test_unusable_arguments_exit_2_and_change_nothing(self):
        """Rules: R-INS-04"""
        self.home()
        src = self.src()
        for args in (["--bogus"], ["--port", "abc"], ["--port"]):
            p = self.install(*args, src=src)
            self.assertEqual(p.returncode, 2, (args, p.stdout, p.stderr))
            self.assertIn("usage:", p.stderr)
        self.assertFalse(os.path.exists(self.w.th))
        self.assertEqual(os.listdir(self.w.claude), [])
        u = run_uninstall(self.sb, os.path.join(src, "uninstall.sh"), "--bogus")
        self.assertEqual(u.returncode, 2, u.stdout + u.stderr)
        self.assertIn("usage:", u.stderr)
        for name in ("install.sh", "uninstall.sh"):
            h = run_uninstall(self.sb, os.path.join(src, name), "--help")
            self.assertEqual(h.returncode, 0, h.stderr)
            self.assertIn("usage:", h.stdout)
        self.assertFalse(os.path.exists(self.w.th))

    def test_a_system_that_is_not_macos_is_refused_before_anything_is_created(self):
        """Rules: R-INS-05"""
        self.home()
        site = os.path.join(self.sb.root, "site")
        write(os.path.join(site, "sitecustomize.py"), "import sys\nsys.platform = 'linux'\n")
        for args in (["--yes", "--no-launchd"], ["--self-test"]):
            p = self.install(*args, env={"PYTHONPATH": site})
            self.assertEqual(p.returncode, 1, (args, p.stdout, p.stderr))
            self.assertEqual(p.stderr, "The agent tracker installer supports macOS only.\n")
            self.assertEqual(p.stdout, "")
        self.assertFalse(os.path.exists(self.w.th))
        self.assertEqual(os.listdir(self.w.claude), [])
        self.assertFalse(os.path.exists(self.w.agents))

    def test_hooks_and_plist_name_the_interpreter_by_the_path_it_reports_for_itself(self):
        """Rules: R-INS-42, R-INS-61"""
        self.home()
        teach_launchd(self.sb)
        self.stub()
        path, rec = self.wrapper("py-wrapper.sh", True)
        self.assertNotEqual(path, PY)
        p = self.install("--yes", "--port", str(self.sb.port), env={"AGENT_TRACKER_PYTHON": path})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for ev in EVENTS:
            self.assertEqual(self.w.settings_json()["hooks"][ev][-1]["hooks"][0]["command"], PY, ev)
        with open(self.w.plist, "rb") as f:
            self.assertEqual(plistlib.load(f)["ProgramArguments"][0], PY)
        self.assertNotIn(path, read(self.w.settings) + read(self.w.plist))

    def test_end_of_input_cancels_with_130(self):
        """Rules: R-INS-06"""
        self.home()
        p = self.install("--no-launchd", stdin="")
        self.assertEqual(p.returncode, 130, p.stdout + p.stderr)
        self.assertTrue(p.stdout.endswith("Working hours [09:00-17:00] \n"
                                          "Cancelled. Nothing is half-written; run the installer again to continue.\n"),
                        p.stdout)
        self.assertFalse(os.path.exists(self.w.config))


# --------------------------------------------------------------------------------------------- the self-test

class SelfTest(InstallCase):
    def scratch(self):
        tmp = os.path.join(self.sb.root, "tmp")
        os.makedirs(tmp)
        return tmp

    def test_self_test_passes_and_installs_nothing(self):
        """Rules: R-INS-07, R-INS-12"""
        tmp = self.scratch()
        before = sorted(os.listdir(self.sb.state))
        p = self.sb.run_sh("install.sh", "--self-test", env={"TMPDIR": tmp, "AGENT_TRACKER_PYTHON": sys.executable})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, "Self-test: passed\n")
        self.assertEqual(os.listdir(self.sb.home), [])
        self.assertEqual(sorted(os.listdir(self.sb.state)), before)
        self.assertEqual(os.listdir(tmp), [])
        for tool in NOTE_TOOLS:
            self.assertEqual(self.sb.calls(tool), [], tool)

    def test_every_failing_check_is_reported_in_order(self):
        """Rules: R-INS-08, R-INS-09, R-INS-10, R-INS-11, R-INS-12"""
        tmp = self.scratch()
        src = self.src(edits={
            "bin/cc-hook": "#!/usr/bin/env python3\n",
            "bin/agent-state": "import sys\nsys.stderr.write('boom\\n')\nsys.exit(1)\n",
            "tracker.py": "import sys\nsys.exit(3)\n"})
        p = self.sb.run_sh(os.path.join(src, "install.sh"), "--self-test",
                           env={"AGENT_TRACKER_PYTHON": sys.executable, "TMPDIR": tmp})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(p.stdout, "Self-test failed:\n"
                                   "  - hook: SessionStart printed no session key (stdout '', stderr '')\n"
                                   "  - cli: agent-state title exited 1: boom\n"
                                   "  - tracker: no /api/health answer within 10 s (exit 3)\n")
        self.assertEqual(os.listdir(tmp), [])

    def test_a_cli_that_writes_no_title_is_the_only_failure(self):
        """Rules: R-INS-08, R-INS-10"""
        src = self.src(edits={"bin/agent-state": "import sys\nsys.exit(0)\n"})
        p = self.sb.run_sh(os.path.join(src, "install.sh"), "--self-test", env={"AGENT_TRACKER_PYTHON": sys.executable})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(p.stdout, "Self-test failed:\n  - cli: title.txt reads None, expected 'self-test'\n")


# --------------------------------------------------------------------------------------------- a default install

class FreshYes(TrackerCase):
    """One `--yes --no-launchd` install on a fresh machine whose settings.json holds one hook; the tests only read, except that the one that runs the installed hook gives it
    a state directory of its own."""

    def setUp(self):
        pass   # the class-level sandbox is the world; no per-test one

    @classmethod
    def setUpClass(cls):
        cls.box = Sandbox()
        cls.addClassCleanup(cls.box.close)
        cls.w = Where(cls.box)
        prep_home(cls.box)
        write(cls.w.settings, jtext(SEED))
        os.chmod(cls.w.settings, 0o640)
        cls.before = read_bytes(cls.w.settings)
        edits = {"tests/test_junk.py": "x\n", "dist/old.tgz": "x\n", ".git/HEAD": "ref: refs/heads/x\n",
                 ".superpowers/notes.md": "x\n", "local.json": '{"state_dir": "/nonexistent/states"}',
                 "agent_tracker/__pycache__/x.pyc": "x", "extra.txt": "kept\n"}
        cls.src = make_src(cls.box, "src", edits)
        os.symlink("README.md", os.path.join(cls.src, "readme-link"))
        os.chmod(os.path.join(cls.src, "extra.txt"), 0o640)
        cls.p = run_install(cls.box, cls.src, "--yes", "--no-launchd", "--port", str(cls.box.port))

    def test_exit_status_and_output(self):
        """Rules: R-INS-15, R-INS-24, R-INS-60, R-INS-79"""
        w = self.w
        self.assertEqual(self.p.returncode, 0, self.p.stdout + self.p.stderr)
        backup = re.search(r"Hooks: installed; backup at (\S+)", self.p.stdout).group(1)
        self.assertRegex(backup, re.escape(w.settings) + r"\.bak-agent-tracker-" + STAMP + "$")
        expected = "\n".join([
            "Claude Code: found", "App: " + w.app, "Self-test: running the app against throwaway directories...",
            "Self-test: passed", "Settings: wrote " + w.config, "Hooks: installed; backup at " + backup,
            "Skill agent-state: installed", "Skill worklog-digest: installed", "OpenCode plugin: linked " + w.link,
            "launchd: skipped (--no-launchd)", "GitHub CLI: logged in to github.com", "Claude CLI: found", "",
            "Installed.", "  Dashboard:  http://127.0.0.1:%d/" % self.box.port, "  Config:     " + w.config,
            "  Uninstall:  " + os.path.join(w.app, "uninstall.sh"), "", RESTART, GH_HOST_LINE, ""])
        self.assertEqual(self.p.stdout, expected)
        for tool in ("launchctl", "plutil", "open", "osascript", "opencode", "claude"):
            self.assertEqual(self.box.calls(tool), [], tool)
        self.assertFalse(os.path.exists(w.plist))
        self.assertFalse(os.path.exists(w.agents))

    def test_layout_and_what_is_copied(self):
        """Rules: R-INS-13, R-INS-14"""
        w = self.w
        for rel in ("install.sh", "uninstall.sh", "tracker.py", "bin/cc-hook", "VERSION", "extra.txt",
                    "skill/agent-state/SKILL.md.in"):
            self.assertTrue(os.path.isfile(os.path.join(w.app, rel)), rel)
        self.assertEqual(read(os.path.join(w.app, "extra.txt")), "kept\n")
        self.assertEqual(read(os.path.join(w.app, "VERSION")), read(os.path.join(IMPL, "VERSION")))
        self.assertTrue(os.path.isdir(w.states))
        self.assertTrue(os.path.isdir(w.worklog))
        self.assertFalse(os.path.islink(os.path.join(w.app, "readme-link")))
        self.assertEqual(read(os.path.join(w.app, "readme-link")), read(os.path.join(w.app, "README.md")))
        for dirpath, dirs, files in os.walk(w.app):
            for name in dirs + files:
                self.assertNotIn(name, ("__pycache__", ".git", ".superpowers", "dist", "tests", "local.json"),
                                 os.path.join(dirpath, name))
        self.assertFalse(os.path.exists(w.app + ".new"))
        self.assertFalse(os.path.exists(w.app + ".prev"))
        self.assertEqual(sorted(os.listdir(w.th)), ["app", "states", "worklog"])
        # permission bits come along: the scripts stay runnable, other files keep their own mode
        for rel in ("install.sh", "uninstall.sh", "bin/agent-state", "bin/cc-hook"):
            self.assertTrue(os.access(os.path.join(w.app, rel), os.X_OK), rel)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(w.app, "extra.txt")).st_mode), 0o640)
        # the installer's data directories are the tracker home's, not the ones the environment names
        self.assertNotEqual(w.states, self.box.state)
        self.assertEqual(os.listdir(self.box.state), ["config.json"])

    def test_default_config(self):
        """Rules: R-INS-27, R-INS-34, R-INS-35"""
        expected = [("workday", "09:00-17:00"), ("pr_watch", True), ("tab_titles", True), ("opencode", True),
                    ("briefing", True), ("standup_recap", True), ("digest_reminder", True), ("standup_jira_projects", []),
                    ("standup_days", [0, 1, 3]), ("standup_time", "11:00"), ("standup_recap_time", "10:45"),
                    ("notification_sound", DEFAULT_SOUND), ("port", self.box.port)]
        raw = read(self.w.config)
        self.assertEqual(raw, jtext(dict(expected)))
        self.assertEqual(list(json.loads(raw)), [k for k, _ in expected])

    def test_hooks_are_registered_next_to_the_users_own(self):
        """Rules: R-INS-41, R-INS-42, R-INS-43, R-INS-45, R-INS-01"""
        w = self.w
        data = w.settings_json()
        hook = os.path.join(w.app, "bin", "cc-hook")
        self.assertEqual(list(data), ["hooks", "model", "env"])
        self.assertEqual(data["model"], "opus")
        self.assertEqual(data["env"], {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"})
        self.assertEqual(sorted(data["hooks"]), sorted(EVENTS))
        for ev in EVENTS:
            handler = {"type": "command", "command": PY, "args": [hook]}
            if ev != "SessionStart":
                handler["async"] = True
            groups = data["hooks"][ev]
            self.assertEqual(groups[-1], {"hooks": [handler]}, ev)
            self.assertEqual(len(groups), 2 if ev == "Stop" else 1, ev)
        self.assertEqual(data["hooks"]["Stop"][0], {"hooks": [AFPLAY]})
        self.assertEqual(read(w.settings), jtext(data))
        self.assertEqual(stat.S_IMODE(os.stat(w.settings).st_mode), 0o640)
        backups = w.settings_backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(read_bytes(backups[0]), self.before)

    def test_what_claude_code_would_run_for_the_hook_and_the_skill_works_as_written(self):
        """Rules: R-INS-103"""
        w = self.w
        handler = w.settings_json()["hooks"]["SessionStart"][-1]["hooks"][0]
        event = {"hook_event_name": "SessionStart", "session_id": "abc123", "cwd": self.box.root, "source": "startup"}
        env = dict(self.box.env, AGENT_TRACKER_STATE_DIR=os.path.join(self.box.root, "hook-states"))
        p = subprocess.run([handler["command"]] + handler["args"], input=json.dumps(event), capture_output=True,
                           text=True, env=env, cwd=self.box.root, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Agent-tracker key: `cc-abc123`", p.stdout)
        agent_state = os.path.join(w.app, "bin", "agent-state")
        self.assertIn(agent_state, read(os.path.join(w.skills, "agent-state", "SKILL.md")))
        p = subprocess.run([agent_state, "title", "cc-abc123", "Hello there"], capture_output=True, text=True,
                           env=env, cwd=self.box.root, timeout=30)
        self.assertEqual((p.returncode, p.stdout), (0, "title saved\n"), p.stderr)

    def test_agent_state_skill_is_the_template_with_the_command_path_filled_in(self):
        """Rules: R-INS-49, R-INS-50"""
        w = self.w
        template = read(os.path.join(IMPL, "skill", "agent-state", "SKILL.md.in"))
        self.assertEqual(read(os.path.join(w.skills, "agent-state", "SKILL.md")),
                         template.replace("@AGENT_STATE@", os.path.join(w.app, "bin", "agent-state")))
        marker = os.path.join(w.skills, "agent-state", ".installed-by-agent-tracker")
        self.assertTrue(os.path.isfile(marker))
        self.assertEqual(os.path.getsize(marker), 0)

    def test_digest_skill_is_the_template_with_three_values_filled_in(self):
        """Rules: R-INS-49, R-INS-51"""
        w = self.w
        template = read(os.path.join(IMPL, "skill", "worklog-digest", "SKILL.md.in"))
        want = (template.replace("@DIGEST_BIN@", os.path.join(w.app, "bin", "worklog-digest"))
                .replace("@WORKLOG@", w.worklog).replace("@GH_HOST@", "github.com"))
        self.assertNotRegex(want, r"@[A-Z_]+@")
        self.assertIn("--author=@me", want)
        self.assertEqual(read(os.path.join(w.skills, "worklog-digest", "SKILL.md")), want)
        self.assertTrue(os.path.isfile(os.path.join(w.skills, "worklog-digest", ".installed-by-agent-tracker")))

    def test_plugin_link(self):
        """Rules: R-INS-56"""
        self.assertTrue(os.path.islink(self.w.link))
        self.assertEqual(os.readlink(self.w.link), os.path.join(self.w.app, "opencode-plugin"))


class DefaultsWithoutPort(InstallCase):
    def test_yes_on_a_fresh_machine_writes_the_defaults_and_a_new_settings_file(self):
        """Rules: R-INS-27, R-INS-34, R-INS-40, R-INS-79"""
        self.home()
        p = self.yes()
        w = self.w
        self.assertEqual(w.config_json(), {
            "workday": "09:00-17:00", "pr_watch": True, "tab_titles": True, "opencode": True, "briefing": True,
            "standup_recap": True, "digest_reminder": True, "standup_jira_projects": [], "standup_days": [0, 1, 3], "standup_time": "11:00",
            "standup_recap_time": "10:45", "notification_sound": DEFAULT_SOUND})
        self.assertIn("Hooks: installed in a new " + w.settings + "\n", p.stdout)
        self.assertEqual(w.settings_backups(), [])
        self.assertEqual(sorted(w.settings_json()["hooks"]), sorted(EVENTS))
        self.assertIn("  Dashboard:  http://127.0.0.1:47823/\n", p.stdout)


# --------------------------------------------------------------------------------------------- the app copy

class AppCopy(InstallCase):
    def test_a_moved_tracker_home_holds_everything_and_the_app_knows_it(self):
        """Rules: R-INS-16"""
        self.home()
        th = os.path.join(self.sb.root, "elsewhere")
        w = Where(self.sb, th)
        p = self.yes(env={"AGENT_TRACKER_HOME": th})
        self.assertIn("App: " + w.app + "\n", p.stdout)
        self.assertEqual(read(os.path.join(w.app, "local.json")),
                         json.dumps({"state_dir": w.states, "worklog_dir": w.worklog}, indent=2) + "\n")
        self.assertTrue(os.path.isfile(w.config))
        self.assertTrue(os.path.isdir(w.worklog))
        self.assertFalse(os.path.exists(os.path.join(self.sb.home, ".agent-tracker")))
        self.assertIn(os.path.join(w.app, "bin", "cc-hook"), read(w.settings))
        self.assertIn(w.worklog + "/digests/", read(os.path.join(w.skills, "worklog-digest", "SKILL.md")))

    def test_in_place_uses_the_folder_as_the_app(self):
        """Rules: R-INS-17"""
        self.home()
        src = os.path.realpath(self.src())
        p = self.yes("--in-place", src=src)
        self.assertIn("App: %s (in place)\n" % src, p.stdout)
        self.assertFalse(os.path.exists(self.w.app))
        self.assertIn(os.path.join(src, "bin", "cc-hook"), read(self.w.settings))
        self.assertEqual(os.readlink(self.w.link), os.path.join(src, "opencode-plugin"))
        self.assertTrue(os.path.isdir(self.w.states))

    def test_in_place_honours_a_local_json_in_the_folder(self):
        """Rules: R-INS-17, R-INS-13"""
        self.home()
        states, worklog = os.path.join(self.sb.root, "ls"), os.path.join(self.sb.root, "lw")
        src = os.path.realpath(self.src(edits={"local.json": json.dumps({"state_dir": states, "worklog_dir": worklog})}))
        self.yes("--in-place", src=src)
        self.assertTrue(os.path.isfile(os.path.join(states, "config.json")))
        self.assertTrue(os.path.isdir(worklog))
        self.assertFalse(os.path.exists(self.w.config))
        # a copy install leaves the same file out of the app, so the data stays in the tracker home
        self.yes(src=self.src("copy", {"local.json": json.dumps({"state_dir": states, "worklog_dir": worklog})}))
        self.assertFalse(os.path.exists(os.path.join(self.w.app, "local.json")))
        self.assertTrue(os.path.isfile(self.w.config))

    def test_installing_again_replaces_the_app_and_changes_nothing_else(self):
        """Rules: R-INS-18, R-INS-26, R-INS-44, R-INS-57, R-INS-80
        Quirk: R-INS-80"""
        self.home(settings=SEED)
        w = self.w
        self.yes(src=self.src("src1"))
        write(os.path.join(w.app, "stray.txt"), "mine\n")
        os.makedirs(w.app + ".new")
        os.makedirs(w.app + ".prev")
        write(os.path.join(w.app + ".prev", "old.txt"), "x\n")
        config, settings = read_bytes(w.config), read_bytes(w.settings)
        backups = w.settings_backups()
        p = self.yes(src=self.src("src2", {"added-in-v2.txt": "new\n"}))
        self.assertFalse(os.path.exists(os.path.join(w.app, "stray.txt")))
        self.assertTrue(os.path.isfile(os.path.join(w.app, "added-in-v2.txt")))
        self.assertFalse(os.path.exists(w.app + ".new"))
        self.assertFalse(os.path.exists(w.app + ".prev"))
        self.assertEqual(read_bytes(w.config), config)
        self.assertEqual(w.config_backups(), [])
        self.assertEqual(read_bytes(w.settings), settings)
        self.assertEqual(w.settings_backups(), backups)
        in_order(self, p.stdout, ["Settings: kept " + w.config, "Hooks: already installed",
                                  "Skill agent-state: updated", "Skill worklog-digest: updated",
                                  "OpenCode plugin: already linked", RESTART])

    def test_failed_self_test_puts_the_previous_install_back(self):
        """Rules: R-INS-19"""
        self.home(settings=SEED)
        w = self.w
        self.yes(src=self.src("good"))
        write(os.path.join(w.app, "stray.txt"), "mine\n")
        keep = (snapshot(w.th), snapshot(w.claude), os.readlink(w.link))
        bad = self.src("bad", {"bin/cc-hook": "#!/usr/bin/env python3\n"})
        p = self.install("--yes", "--no-launchd", src=bad)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        in_order(self, p.stdout, ["Self-test: running the app against throwaway directories...\n",
                                  "Self-test failed; nothing else was changed.\n",
                                  "  - hook: SessionStart printed no session key (stdout '', stderr '')\n",
                                  "  - cli: agent-state title exited 1: "])
        self.assertTrue(p.stdout.endswith("\nYour previous install was put back.\n"), p.stdout)
        self.assertEqual((snapshot(w.th), snapshot(w.claude), os.readlink(w.link)), keep)
        self.assertFalse(os.path.exists(w.app + ".new"))
        self.assertFalse(os.path.exists(w.app + ".prev"))

    def test_failed_self_test_on_a_fresh_machine_leaves_only_the_empty_data_directories(self):
        """Rules: R-INS-19, R-INS-20
        Quirk: R-INS-20"""
        self.home()
        w = self.w
        bad = self.src("bad", {"bin/cc-hook": "#!/usr/bin/env python3\n"})
        p = self.install("--yes", "--no-launchd", src=bad)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        in_order(self, p.stdout, ["Self-test failed; nothing else was changed.\n",
                                  "  - hook: SessionStart printed no session key (stdout '', stderr '')\n"])
        self.assertNotIn("Your previous install", p.stdout)
        self.assertFalse(os.path.exists(w.app))
        self.assertEqual(sorted(os.listdir(w.th)), ["states", "worklog"])
        self.assertEqual(os.listdir(w.states), [])
        self.assertEqual(os.listdir(w.worklog), [])
        self.assertEqual(os.listdir(w.claude), [])
        self.assertFalse(os.path.exists(w.link))


class Background(InstallCase):
    def upgrade(self, before, src_edits=None, **home):
        """Install, add files to the installed app, install again from a new copy; returns the new app folder."""
        self.home(**home)
        self.yes(src=self.src("src1"))
        before(self.w.app)
        self.yes(src=self.src("src2", src_edits))
        return self.w.app

    def test_a_background_image_is_carried_over_in_the_first_format_that_exists(self):
        """Rules: R-INS-21"""
        def before(app):
            write(os.path.join(app, "junk.txt"), "x\n")
            for ext in ("jpg", "gif"):
                with open(os.path.join(app, "background." + ext), "wb") as f:
                    f.write(b"image-" + ext.encode())
        app = self.upgrade(before)
        self.assertEqual(read_bytes(os.path.join(app, "background.jpg")), b"image-jpg")
        self.assertFalse(os.path.exists(os.path.join(app, "background.gif")))
        self.assertFalse(os.path.exists(os.path.join(app, "junk.txt")))
        self.assertFalse(os.path.exists(app + ".prev"))

    def test_a_symlinked_background_is_copied_as_a_file(self):
        """Rules: R-INS-22"""
        outside = os.path.join(self.sb.root, "elsewhere.png")
        with open(outside, "wb") as f:
            f.write(b"png-bytes")

        def before(app):
            os.symlink(outside, os.path.join(app, "background.png"))
        app = self.upgrade(before)
        carried = os.path.join(app, "background.png")
        self.assertFalse(os.path.islink(carried))
        self.assertEqual(read_bytes(carried), b"png-bytes")

    def test_a_background_in_the_new_copy_wins(self):
        """Rules: R-INS-23"""
        def before(app):
            with open(os.path.join(app, "background.png"), "wb") as f:
                f.write(b"old")
        self.home()
        self.yes(src=self.src("src1"))
        before(self.w.app)
        new = self.src("src2")
        with open(os.path.join(new, "background.webp"), "wb") as f:
            f.write(b"new")
        self.yes(src=new)
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.webp")), b"new")
        self.assertFalse(os.path.exists(os.path.join(self.w.app, "background.png")))


PNG = b"\x89PNG\r\n\x1a\n" + b"png-body"
JPG = b"\xff\xd8\xff\xe0" + b"jpeg-body"
GIF = b"GIF89a" + b"gif-body"
WEBP = b"RIFF\x04\x00\x00\x00WEBPVP8 "
BG_PROMPT = "Background image for the dashboard (a PNG, JPEG, WebP or GIF file; blank for none) [] "
BG_KEEP_PROMPT = "Background image (a path to change it, none to remove it, blank to keep it) [keep] "
# every answer up to and including the sound one, the recap and so the standup follow-ups being off
BG_FRONT = ["", "", "", "", "", "", "n", "", ""]


class BackgroundQuestion(InstallCase):
    def picture(self, name, data):
        path = os.path.join(self.sb.root, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def ensure_home(self):
        if not getattr(self, "homed", False):
            self.homed = True
            self.home()

    def fresh(self, *bg, **kw):
        """A first install answering the questions with defaults and then the given background answers."""
        self.ensure_home()
        p = self.install("--no-launchd", stdin="\n".join(BG_FRONT + list(bg) + ["y"]) + "\n", **kw)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def backgrounds(self):
        return sorted(n for n in os.listdir(self.w.app) if n.startswith("background."))

    def upgrade(self, before, *bg):
        """Install with --yes from src1, run `before(app)`, then install from src2 answering keep, then `bg`."""
        self.ensure_home()
        self.yes(src=self.src("src1"))
        before(self.w.app)
        answers = [""] + list(bg) + [""] * 10
        p = self.install("--no-launchd", src=self.src("src2"), stdin="\n".join(answers) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def old_picture(self, name="background.jpg", data=b"old-jpg"):
        def before(app):
            with open(os.path.join(app, name), "wb") as f:
                f.write(data)
        return before

    def test_it_is_asked_last_with_the_no_picture_wording_and_a_blank_answer_adds_none(self):
        """Rules: R-INS-107, R-INS-108"""
        p = self.fresh("")
        in_order(self, p.stdout, ["Notification sound [", BG_PROMPT, "Settings: wrote "])
        self.assertNotIn("is installed.", p.stdout)
        self.assertEqual(self.backgrounds(), [])
        self.assertNotIn("Background image:", p.stdout)
        self.assertNotIn("background", json.dumps(self.w.config_json()))

    def test_none_with_no_picture_is_the_same_as_blank(self):
        """Rules: R-INS-108"""
        p = self.fresh("NONE")
        self.assertEqual(self.backgrounds(), [])
        self.assertNotIn("Background image:", p.stdout)

    def test_a_png_path_is_copied_as_a_regular_file(self):
        """Rules: R-INS-109, R-INS-110"""
        src = self.picture("pic.png", PNG)
        p = self.fresh(src)
        dest = os.path.join(self.w.app, "background.png")
        self.assertIn("Background image: copied pic.png to %s\n" % dest, p.stdout)
        self.assertEqual(self.backgrounds(), ["background.png"])
        self.assertFalse(os.path.islink(dest))
        self.assertEqual(read_bytes(dest), PNG)

    def test_the_format_comes_from_the_first_bytes_not_the_file_name(self):
        """Rules: R-INS-109, R-INS-110"""
        cases = [("x.png", JPG, "background.jpg"), ("y.txt", GIF, "background.gif"), ("z.jpg", WEBP, "background.webp"),
                 ("w.gif", b"GIF87a!", "background.gif")]
        for name, data, expected in cases:
            with self.subTest(expected=expected, name=name):
                if os.path.isdir(self.w.th):
                    shutil.rmtree(self.w.th)
                self.fresh(self.picture(name, data))
                self.assertEqual(self.backgrounds(), [expected])
                self.assertEqual(read_bytes(os.path.join(self.w.app, expected)), data)

    def test_a_tilde_and_a_relative_path_are_resolved(self):
        """Rules: R-INS-109"""
        in_home = os.path.join(self.sb.home, "mine.png")
        with open(in_home, "wb") as f:
            f.write(PNG)
        p = self.fresh("~/mine.png")
        self.assertIn("Background image: copied mine.png to ", p.stdout)
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.png")), PNG)
        shutil.rmtree(self.w.th)
        self.picture("rel.gif", GIF)             # the installer runs with the sandbox root as its current directory
        p = self.fresh("rel.gif")
        self.assertIn("Background image: copied rel.gif to ", p.stdout)
        self.assertEqual(self.backgrounds(), ["background.gif"])

    def test_answers_that_are_not_usable_pictures_are_refused_and_asked_again(self):
        """Rules: R-INS-109, R-INS-30"""
        missing = os.path.join(self.sb.root, "nowhere.png")
        folder = os.path.join(self.sb.root, "afolder")
        os.makedirs(folder)
        text = self.picture("notes.png", b"just text\n")
        locked = self.picture("locked.png", PNG)
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o600)
        good = self.picture("good.png", PNG)
        as_root = os.geteuid() == 0                      # root reads `locked` fine, so it is left out of the answers
        p = self.fresh(missing, folder, text, *([] if as_root else [locked]), good)
        reasons = ["no file at '%s'" % missing, "no file at '%s'" % folder,
                   "'%s' is not a PNG, JPEG, WebP or GIF image" % text]
        if not as_root:
            reasons.append("cannot read '%s'" % locked)
        in_order(self, p.stdout, ["That doesn't look right (%s). Try again.\n" % r for r in reasons])
        self.assertEqual(p.stdout.count(BG_PROMPT), len(reasons) + 1)
        self.assertEqual(self.backgrounds(), ["background.png"])
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.png")), PNG)

    def test_a_link_answer_is_followed_and_the_copy_is_a_regular_file(self):
        """Rules: R-INS-109, R-INS-110"""
        real = self.picture("real.jpg", JPG)
        link = os.path.join(self.sb.root, "link.png")
        os.symlink(real, link)
        p = self.fresh(link)
        dest = os.path.join(self.w.app, "background.jpg")
        self.assertIn("Background image: copied link.png to %s\n" % dest, p.stdout)
        self.assertFalse(os.path.islink(dest))
        self.assertEqual(read_bytes(dest), JPG)

    def test_an_installed_picture_is_named_and_a_blank_answer_keeps_it(self):
        """Rules: R-INS-107, R-INS-108, R-INS-21"""
        p = self.upgrade(self.old_picture(), "")
        in_order(self, p.stdout, ["Background image: background.jpg is installed.\n", BG_KEEP_PROMPT])
        self.assertNotIn(BG_PROMPT, p.stdout)
        self.assertEqual(self.backgrounds(), ["background.jpg"])
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.jpg")), b"old-jpg")
        self.assertFalse(os.path.exists(self.w.app + ".prev"))

    def test_a_folder_named_like_a_picture_in_the_old_app_is_not_carried_over_but_a_file_is(self):
        """Rules: R-INS-21, R-INS-107"""
        def before(app):
            os.makedirs(os.path.join(app, "background.png"))
            with open(os.path.join(app, "background.jpg"), "wb") as f:
                f.write(b"old-jpg")
        p = self.upgrade(before, "")
        in_order(self, p.stdout, ["Background image: background.jpg is installed.\n", BG_KEEP_PROMPT])
        self.assertEqual(self.backgrounds(), ["background.jpg"])
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.jpg")), b"old-jpg")

    def test_the_picture_of_the_source_folder_counts_as_installed(self):
        """Rules: R-INS-107, R-INS-23"""
        self.ensure_home()
        src = self.src("srcbg")
        with open(os.path.join(src, "background.webp"), "wb") as f:
            f.write(WEBP)
        p = self.install("--no-launchd", src=src, stdin="\n".join(BG_FRONT + ["", "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        in_order(self, p.stdout, ["Background image: background.webp is installed.\n", BG_KEEP_PROMPT])
        self.assertEqual(self.backgrounds(), ["background.webp"])

    def test_none_removes_every_picture_and_the_old_one_is_not_carried_over(self):
        """Rules: R-INS-108"""
        p = self.upgrade(self.old_picture(), "None")
        self.assertIn("Background image: removed\n", p.stdout)
        self.assertEqual(self.backgrounds(), [])
        self.assertFalse(os.path.exists(self.w.app + ".prev"))

    def test_none_removes_a_picture_that_came_with_the_new_copy_too(self):
        """Rules: R-INS-108"""
        self.ensure_home()
        src = self.src("srcbg")
        for ext in ("png", "gif"):
            with open(os.path.join(src, "background." + ext), "wb") as f:
                f.write(PNG)
        p = self.install("--no-launchd", src=src, stdin="\n".join(BG_FRONT + ["none", "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Background image: removed\n", p.stdout)
        self.assertEqual(self.backgrounds(), [])

    def test_a_new_path_replaces_the_installed_picture_whatever_its_format(self):
        """Rules: R-INS-110, R-INS-23"""
        new = self.picture("new.png", PNG)
        p = self.upgrade(self.old_picture(), new)
        self.assertIn("Background image: copied new.png to %s\n" % os.path.join(self.w.app, "background.png"), p.stdout)
        self.assertEqual(self.backgrounds(), ["background.png"])
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.png")), PNG)

    def test_the_installed_picture_itself_can_be_named_as_the_answer(self):
        """Rules: R-INS-110"""
        self.ensure_home()
        src = self.src("srcbg")
        with open(os.path.join(src, "background.png"), "wb") as f:
            f.write(PNG)
        mine = os.path.join(self.w.app, "background.png")     # the live app's own picture, once installed
        p = self.install("--no-launchd", src=src, stdin="\n".join(BG_FRONT + [mine, "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("doesn't look right", p.stdout)
        self.assertIn("Background image: copied background.png to %s\n" % mine, p.stdout)
        self.assertEqual(self.backgrounds(), ["background.png"])
        self.assertEqual(read_bytes(mine), PNG)

    def test_a_new_path_removes_a_live_picture_of_another_format(self):
        """Rules: R-INS-110"""
        self.ensure_home()
        src = self.src("srcbg")
        with open(os.path.join(src, "background.jpg"), "wb") as f:
            f.write(JPG)
        p = self.install("--no-launchd", src=src, stdin="\n".join(BG_FRONT + [self.picture("n.png", PNG), "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.backgrounds(), ["background.png"])

    def test_a_failed_removal_or_copy_is_reported_noted_and_the_install_goes_on(self):
        """Rules: R-INS-110, R-INS-81"""
        self.ensure_home()
        src = self.src("srcdirs")
        os.makedirs(os.path.join(src, "background.png"))       # a folder where a picture would be: it cannot be removed
        os.makedirs(os.path.join(src, "background.gif"))       # and one where the copy would go
        pic = self.picture("pic.gif", GIF)
        p = self.install("--no-launchd", src=src, stdin="\n".join(BG_FRONT + [pic, "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        app = self.w.app
        self.assertRegex(p.stdout, r"Background image: could not remove %s: .+\n" % re.escape(os.path.join(app, "background.png")))
        self.assertRegex(p.stdout, r"Background image: could not copy %s: .+\n" % re.escape(os.path.join(app, "background.gif")))
        self.assertNotIn("Background image: copied", p.stdout)
        in_order(self, p.stdout, ["Settings: wrote ", "Hooks: ", "Skipped or unconfirmed:\n"])
        notes = p.stdout.split("Skipped or unconfirmed:\n")[1]
        in_order(self, notes, ["  - The dashboard background image was not changed as asked: could not remove %s\n"
                               % os.path.join(app, "background.png"),
                               "  - The dashboard background image was not changed as asked: could not copy %s\n"
                               % os.path.join(app, "background.gif")])

    def test_the_question_is_asked_after_a_kept_config(self):
        """Rules: R-INS-26, R-INS-107"""
        p = self.upgrade(self.old_picture(), "")
        in_order(self, p.stdout, ["Keep your current settings and skip the questions? [Y/n] ", "Settings: kept ",
                                  "Background image: background.jpg is installed.\n", BG_KEEP_PROMPT])
        self.assertNotIn("Working hours", p.stdout)

    def test_with_yes_nothing_is_asked_and_an_old_picture_is_carried_over(self):
        """Rules: R-INS-27, R-INS-107, R-INS-21"""
        self.home()
        self.yes(src=self.src("src1"))
        self.old_picture()(self.w.app)
        p = self.yes(src=self.src("src2"))
        self.assertNotIn("Background image", p.stdout)
        self.assertEqual(read_bytes(os.path.join(self.w.app, "background.jpg")), b"old-jpg")


class ClaudeCodeMissing(InstallCase):
    def only_tools(self, *names):
        """A PATH folder holding only the named fakes, so `claude` and `opencode` are really absent."""
        d = os.path.join(self.sb.root, "altbin")
        os.makedirs(d)
        for name in names:
            os.symlink(FAKE, os.path.join(d, name))
        return {"PATH": d + os.pathsep + "/usr/bin:/bin"}

    def test_claude_code_is_found_through_the_command_alone(self):
        """Rules: R-INS-24, R-INS-39, R-INS-58, R-INS-80, R-INS-81, R-INS-71"""
        self.home(claude=False, gh=False)
        w = self.w
        os.makedirs(os.path.dirname(w.link))
        os.makedirs(w.link)   # something that is not ours
        p = self.yes("--port", str(self.sb.port))
        self.assertIn("Claude Code: found\n", p.stdout)
        self.assertFalse(os.path.exists(w.claude))
        in_order(self, p.stdout, [
            "Settings: wrote " + w.config, "Hooks: skipped (no ~/.claude)\n", "Skills: skipped (no ~/.claude)\n",
            "OpenCode plugin: %s exists and is not ours; left alone\n" % w.link,
            "launchd: skipped (--no-launchd)\n"])
        note_hooks = ("Claude Code hooks were not installed because %s does not exist; start Claude Code once, then "
                      "re-run the installer" % w.claude)
        note_skills = ("Claude Code skills were not installed because %s does not exist; start Claude Code once, then "
                       "re-run the installer" % w.claude)
        notes = ["Skipped or unconfirmed:", "  - " + note_hooks, "  - " + note_skills,
                 "  - OpenCode plugin was not linked: %s already exists" % w.link,
                 "  - PR watcher is on but gh is not logged in to github.com; run: gh auth login --hostname github.com"]
        in_order(self, p.stdout, notes)
        self.assertTrue(p.stdout.endswith("\nOpenCode picks up the plugin on its own.\n" + GH_HOST_LINE + "\n"), p.stdout)
        self.assertNotIn("Restart any open", p.stdout)

    @unittest.skipIf(real_has("claude"), "this machine has a real claude in /opt/homebrew/bin or /usr/local/bin")
    def test_without_claude_code_the_installer_says_so(self):
        """Rules: R-INS-25"""
        self.home(claude=False, tools=False)
        env = self.only_tools("gh", "acli", "osascript", "open")
        p = self.install("--yes", "--no-launchd", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Claude Code: not found; hooks and skills will be skipped\n", p.stdout)
        self.assertNotIn("Press Enter", p.stdout)
        self.assertIn("  - Claude Code was not found, so its hooks and skills were not installed; re-run the installer "
                      "after installing it\n", p.stdout)
        p = self.install("--no-launchd", stdin="\n\n\n", env=env)
        self.assertEqual(p.returncode, 130, p.stdout + p.stderr)
        text = ("\nClaude Code\nInstall Claude Code (https://claude.com/claude-code) and start it once, then come "
                "back.\nPress Enter when done. ")
        self.assertEqual(p.stdout.count(text), 3, p.stdout)
        self.assertIn("Claude Code: not found; hooks and skills will be skipped\n", p.stdout)

    @unittest.skipIf(real_has("opencode"), "this machine has a real opencode in /opt/homebrew/bin or /usr/local/bin")
    def test_without_opencode_no_plugin_is_linked(self):
        """Rules: R-INS-59, R-INS-106"""
        self.home()
        env = self.only_tools("gh", "acli", "claude", "osascript", "open")
        p = self.yes(env=env)
        self.assertNotIn("OpenCode plugin:", p.stdout)
        self.assertFalse(os.path.lexists(self.w.link))
        self.assertIs(self.w.config_json()["opencode"], False)  # --yes, not found: off


# --------------------------------------------------------------------------------------------- questions and config

ALL_ANSWERS = ["9:30-17:00", "git.example.com", "", "n", "n", "", "", "Mon, wed", "10:30", "echo, abc1", "n", "none", "", "y"]
PROMPTS = ["Working hours [09:00-17:00] ", "GitHub host [github.com] ",
           "The PR watcher watches your open pull requests on git.example.com and alerts you when they need attention.\n",
           "Turn on the PR watcher? [Y/n] ",
           "Let the tracker set your terminal tab titles from each session's title? [Y/n] ",
           "Track OpenCode sessions? [Y/n] ",
           "The morning briefing makes one Opus call each business day at 04:00 on your Claude account.\n",
           "Turn on the morning briefing? [Y/n] ", "Turn on the standup recap? [Y/n] ", "Standup days [Mon,Tue,Thu] ",
           "Standup time [11:00] ", "Jira projects to group by epic, comma-separated, blank for none [] ",
           "Remind you each month to write the work-log digest? [Y/n] ", "Notification sounds: ",
           "Notification sound [%s] " % DEFAULT_SOUND_ANSWER]


class Questions(InstallCase):
    def test_every_question_is_asked_in_order_and_the_answers_land_in_config_json(self):
        """Rules: R-INS-28, R-INS-31, R-INS-32, R-INS-33, R-INS-34, R-INS-35, R-INS-37, R-INS-46, R-INS-59, R-INS-72,
        R-INS-75"""
        self.home()
        self.sb.answer("acli", ["auth", "status"])
        w = self.w
        p = self.install("--no-launchd", stdin="\n".join(ALL_ANSWERS) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        in_order(self, p.stdout, PROMPTS)
        self.assertNotIn("Keep your current settings", p.stdout)
        expected = [("gh_host", "git.example.com"), ("workday", "09:30-17:00"), ("pr_watch", True),
                    ("tab_titles", False), ("opencode", False), ("briefing", True), ("standup_recap", True),
                    ("digest_reminder", False),
                    ("standup_jira_projects", ["ECHO", "ABC1"]), ("standup_days", [0, 2]), ("standup_time", "10:30"),
                    ("standup_recap_time", "10:15"), ("notification_sound", "")]
        self.assertEqual(read(w.config), jtext(dict(expected)))
        self.assertEqual(list(w.config_json()), [k for k, _ in expected])
        self.assertNotIn("env", w.settings_json())
        self.assertTrue(os.path.isdir(os.path.join(w.skills, "agent-state")))
        self.assertFalse(os.path.exists(os.path.join(w.skills, "worklog-digest")))
        self.assertFalse(os.path.lexists(w.link))
        self.assertNotIn("OpenCode plugin:", p.stdout)
        self.assertEqual(self.calls_argv("gh"), [["auth", "status", "--hostname", "git.example.com"]])
        self.assertEqual(self.calls_argv("acli"), [["jira", "auth", "status"]])
        self.assertEqual(self.calls_argv("osascript"), [QUIET_OSA])
        self.assertIn("Jira CLI: logged in\n", p.stdout)
        self.assertIn("Notifications: working\n", p.stdout)

    def answer_opencode(self, reply, env=None):
        """Run the questions with every answer the default except the OpenCode one (recap off, to keep the list short)."""
        answers = ["", "", "", "", reply, "", "n", "", "", "", "y"]
        p = self.install("--no-launchd", stdin="\n".join(answers) + "\n", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def test_the_opencode_question_defaults_to_yes_and_links_the_plugin_when_opencode_is_found(self):
        """Rules: R-INS-28, R-INS-29, R-INS-106, R-INS-56"""
        self.home()
        p = self.answer_opencode("")
        self.assertIn("Track OpenCode sessions? [Y/n] ", p.stdout)
        self.assertNotIn("Install the OpenCode plugin?", p.stdout)
        self.assertIs(self.w.config_json()["opencode"], True)
        self.assertIn("OpenCode plugin: linked " + self.w.link + "\n", p.stdout)
        self.assertTrue(os.path.islink(self.w.link))

    @unittest.skipIf(real_has("opencode"), "this machine has a real opencode in /opt/homebrew/bin or /usr/local/bin")
    def test_the_opencode_question_is_asked_with_a_no_default_when_opencode_is_not_found(self):
        """Rules: R-INS-28, R-INS-29, R-INS-59, R-INS-106"""
        self.home()
        d = os.path.join(self.sb.root, "altbin")
        os.makedirs(d)
        for name in ("gh", "acli", "claude", "osascript", "open"):
            os.symlink(FAKE, os.path.join(d, name))
        env = {"PATH": d + os.pathsep + "/usr/bin:/bin"}
        p = self.answer_opencode("", env=env)  # the default
        self.assertIn("Track OpenCode sessions? [y/N] ", p.stdout)
        self.assertIs(self.w.config_json()["opencode"], False)
        self.assertNotIn("OpenCode plugin:", p.stdout)
        self.assertFalse(os.path.lexists(self.w.link))
        os.unlink(self.w.config)
        p = self.answer_opencode("y", env=env)  # tracked, but there is no plugin to link
        self.assertIs(self.w.config_json()["opencode"], True)
        self.assertNotIn("OpenCode plugin:", p.stdout)
        self.assertFalse(os.path.lexists(self.w.link))

    def test_answers_that_do_not_fit_are_refused_and_asked_again(self):
        """Rules: R-INS-29, R-INS-30, R-INS-31, R-INS-33, R-INS-37"""
        self.home()
        self.sb.answer("acli", ["auth", "status"])
        answers = ["0900", "17:00-09:00", "08:00-16:00", "", "maybe", "", "", "", "", "", "Mon,Funday", "Mon,Fri",
                   "25:00", "09:05", "1ab", "ab1", "", "bogus", "none", "", "y"]
        p = self.install("--no-launchd", stdin="\n".join(answers) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        in_order(self, p.stdout, [
            "That doesn't look right (expected a range like 09:00-17:00, got '0900'). Try again.\n",
            "That doesn't look right (the workday must start before it ends). Try again.\n",
            "Please answer y or n.\n",
            "That doesn't look right (unknown day 'Funday' (use Mon,Tue,...)). Try again.\n",
            "That doesn't look right (expected a time like 09:30, got '25:00'). Try again.\n",
            "That doesn't look right ('1ab' is not a Jira project key). Try again.\n",
            "That doesn't look right (no sound called 'bogus'). Try again.\n"])
        cfg = self.w.config_json()
        self.assertEqual((cfg["workday"], cfg["gh_host"], cfg["standup_days"], cfg["standup_time"],
                          cfg["standup_recap_time"], cfg["standup_jira_projects"], cfg["notification_sound"]),
                         ("08:00-16:00", "github.com", [0, 4], "09:05", "08:50", ["AB1"], ""))
        self.assertTrue(cfg["pr_watch"])
        self.assertTrue(os.path.islink(self.w.link))

    def test_declining_the_standup_recap_leaves_its_three_keys_as_they_were(self):
        """Rules: R-INS-34"""
        self.home()
        write(self.w.config, jtext({"standup_days": [4], "standup_time": "08:00", "standup_recap_time": "07:40",
                                    "custom": 7}))
        answers = ["n"] + [""] * 6 + ["n", "", "", "", "y"]
        p = self.install("--no-launchd", stdin="\n".join(answers) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cfg = self.w.config_json()
        self.assertEqual((cfg["standup_days"], cfg["standup_time"], cfg["standup_recap_time"], cfg["custom"]),
                         ([4], "08:00", "07:40", 7))
        self.assertFalse(cfg["standup_recap"])
        self.assertEqual(list(cfg)[:4], ["standup_days", "standup_time", "standup_recap_time", "custom"])
        self.assertNotIn("Standup days", p.stdout)

    def test_keeping_the_current_settings_skips_the_questions(self):
        """Rules: R-INS-26, R-INS-72, R-INS-36, R-INS-70"""
        self.home()
        w = self.w
        old = jtext({"workday": "08:00-16:00", "standup_recap": True, "standup_jira_projects": ["ECHO"],
                     "gh_host": "github.com", "custom": [1]})
        write(w.config, old)
        p = self.install("--no-launchd", stdin="\n\n\n\n\n\ny\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(p.stdout.count("Keep your current settings and skip the questions? [Y/n] ") == 1)
        self.assertNotIn("Working hours", p.stdout)
        self.assertIn("Settings: kept " + w.config + "\n", p.stdout)
        instructions = ("\nJira CLI (acli)\nIn another terminal run:  acli jira auth login --web\n(Install acli first if "
                        "needed: brew tap atlassian/homebrew-acli && brew install acli)\nPress Enter when done. ")
        self.assertEqual(p.stdout.count(instructions), 3, p.stdout)
        self.assertEqual(len(self.calls_argv("acli")), 4)
        self.assertIn("Clear the Jira projects for now? [Y/n] ", p.stdout)
        cfg = w.config_json()
        self.assertEqual((cfg["standup_jira_projects"], cfg["workday"], cfg["custom"]), ([], "08:00-16:00", [1]))
        backups = w.config_backups()
        self.assertEqual([read(b) for b in backups], [old])
        self.assertIn("  - Jira projects cleared (acli is not logged in); log in and add them to standup_jira_projects "
                      "in %s\n" % w.config, p.stdout)

    def test_declining_to_keep_asks_the_questions_with_the_configured_host_as_default(self):
        """Rules: R-INS-26, R-INS-32, R-INS-06"""
        self.home()
        old = jtext({"gh_host": "git.example.com", "custom": 7})
        write(self.w.config, old)
        p = self.install("--no-launchd", stdin="n\n\n\n")
        self.assertEqual(p.returncode, 130, p.stdout + p.stderr)
        in_order(self, p.stdout, ["Keep your current settings and skip the questions? [Y/n] ",
                                  "Working hours [09:00-17:00] ", "GitHub host [git.example.com] "])
        self.assertEqual(read(self.w.config), old)

    def test_yes_keeps_an_existing_config_and_only_a_port_changes_it(self):
        """Rules: R-INS-26, R-INS-27, R-INS-36, R-INS-51, R-INS-100
        Quirk: R-INS-100"""
        self.home()
        w = self.w
        old = json.dumps({"workday": "08:00-16:00", "gh_host": "git.example.com", "custom": ["a"],
                          "digest_reminder": True}, indent=4)
        write(w.config, old)
        p = self.yes()
        self.assertIn("Settings: kept " + w.config + "\n", p.stdout)
        self.assertNotIn("Settings: wrote", p.stdout)
        self.assertEqual(read(w.config), old)
        self.assertEqual(w.config_backups(), [])
        self.assertIn("GitHub CLI: logged in to git.example.com\n", p.stdout)
        self.assertIn("GH_HOST=git.example.com gh search prs", read(os.path.join(w.skills, "worklog-digest", "SKILL.md")))
        p = self.yes("--port", str(self.sb.port))
        in_order(self, p.stdout, ["Settings: kept " + w.config, "Settings: wrote " + w.config])
        self.assertEqual(w.config_json(), dict(json.loads(old), port=self.sb.port))
        self.assertEqual([read(b) for b in w.config_backups()], [old])


    def test_port_is_not_range_checked(self):
        """Rules: R-INS-99
        Quirk: R-INS-99"""
        self.home()
        for value in ("0", "70000", "-5"):
            p = self.yes("--port", value)
            self.assertEqual(self.w.config_json()["port"], int(value), value)
            self.assertIn("http://127.0.0.1:%s/" % value, p.stdout)

    def test_files_written_by_replacement_are_private_and_a_replaced_config_loses_its_mode(self):
        """Rules: R-INS-101
        Quirk: R-INS-101"""
        self.home()
        w = self.w
        self.yes()
        self.assertEqual(stat.S_IMODE(os.stat(w.config).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(w.settings).st_mode), 0o600)
        os.chmod(w.config, 0o644)
        self.yes("--port", str(self.sb.port))
        self.assertEqual(stat.S_IMODE(os.stat(w.config).st_mode), 0o600)
        self.assertEqual([stat.S_IMODE(os.stat(b).st_mode) for b in w.config_backups()], [0o644])
        os.chmod(w.settings, 0o644)
        data = w.settings_json()
        data["model"] = "x"
        write(w.settings, jtext(data))
        os.chmod(w.settings, 0o644)
        self.yes()
        self.assertEqual(stat.S_IMODE(os.stat(w.settings).st_mode), 0o644)


class Sounds(InstallCase):
    def test_the_bundled_sound_is_copied_and_becomes_the_default(self):
        """Rules: R-INS-38, R-INS-37, R-INS-27"""
        self.home()
        w = self.w
        os.makedirs(w.sounds)
        write(os.path.join(w.sounds, "agent-tracker-notification.caf"), "older\n")
        write(os.path.join(w.sounds, "Mine.aiff"), "mine\n")
        src = self.src(edits={"notification.wav": "wav\n", "notification.aiff": "aiff\n"})
        p = self.yes(src=src)
        dest = os.path.join(w.sounds, "agent-tracker-notification.aiff")
        self.assertIn("Notification sound: copied notification.aiff to %s\n" % dest, p.stdout)
        self.assertEqual(sorted(os.listdir(w.sounds)), ["Mine.aiff", "agent-tracker-notification.aiff"])
        self.assertEqual(read(dest), "aiff\n")
        self.assertEqual(w.config_json()["notification_sound"], "agent-tracker-notification")

    def test_the_sound_is_copied_even_when_the_settings_are_kept(self):
        """Rules: R-INS-38"""
        self.home()
        w = self.w
        old = jtext({"notification_sound": "Mine"})
        write(w.config, old)
        p = self.yes(src=self.src(edits={"notification.caf": "caf\n"}))
        self.assertIn("Notification sound: copied notification.caf to ", p.stdout)
        self.assertEqual(read(os.path.join(w.sounds, "agent-tracker-notification.caf")), "caf\n")
        self.assertEqual(read(w.config), old)

    def test_the_sound_question_lists_the_users_sounds_first_and_matches_ignoring_case(self):
        """Rules: R-INS-37"""
        self.home()
        w = self.w
        os.makedirs(w.sounds)
        for name in ("Zed.wav", "Alpha.aiff", "notes.txt"):
            write(os.path.join(w.sounds, name), "x\n")
        p = self.install("--no-launchd", stdin="\n".join([""] * 11 + ["ALPHA", "", "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        line = re.search(r"Notification sounds: (.*), or none for silent\.\n", p.stdout).group(1)
        names = line.split(", ")
        self.assertEqual(names[:2], ["Alpha", "Zed"])
        self.assertNotIn("notes", names)
        self.assertEqual(len(names), len(set(names)))
        if GLASS:
            self.assertIn("Glass", names[2:])
        self.assertIn("Notification sound [%s] " % DEFAULT_SOUND_ANSWER, p.stdout)
        self.assertEqual(self.w.config_json()["notification_sound"], "Alpha")
        self.assertEqual(self.calls_argv("osascript"), [SOUND_OSA + ["Alpha"]])

    def test_the_sound_list_sorts_by_file_name_matches_extensions_ignoring_case_and_drops_exact_repeats(self):
        """Rules: R-INS-105"""
        self.home()
        w = self.w
        os.makedirs(w.sounds)
        for name in ("chirp.wav", "Ping.aiff", "chirp.AIFF", "a.wav", "a-b.wav", "x.WAV.txt"):
            write(os.path.join(w.sounds, name), "x\n")
        p = self.install("--no-launchd", stdin="\n".join([""] * 11 + ["Ping", "", "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        line = re.search(r"Notification sounds: (.*), or none for silent\.\n", p.stdout).group(1)
        # file names in byte order: Ping.aiff a-b.wav a.wav chirp.AIFF chirp.wav (the last adds nothing); the system's sounds follow
        self.assertEqual(line.split(", ")[:4], ["Ping", "a-b", "a", "chirp"])
        self.assertNotIn("x", line.split(", "))
        self.assertEqual(line.split(", ").count("chirp"), 1)
        self.assertEqual(self.w.config_json()["notification_sound"], "Ping")


# --------------------------------------------------------------------------------------------- hooks

class Hooks(InstallCase):
    def test_a_value_the_user_set_for_the_title_variable_is_never_changed(self):
        """Rules: R-INS-45"""
        self.home(settings={"env": {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "0", "OTHER": "1"}})
        self.yes()
        self.assertEqual(self.w.settings_json()["env"], {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "0", "OTHER": "1"})
        self.assertEqual(sorted(self.w.settings_json()["hooks"]), sorted(EVENTS))

    def test_turning_tab_titles_off_takes_back_the_entry_it_added_only(self):
        """Rules: R-INS-46"""
        self.home(settings={"env": {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1", "KEEP": "x"}})
        w = self.w
        write(w.config, jtext({"tab_titles": False}))
        self.yes()
        self.assertEqual(w.settings_json()["env"], {"KEEP": "x"})
        self.assertEqual(sorted(w.settings_json()["hooks"]), sorted(EVENTS))
        data = w.settings_json()
        data["env"] = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "2"}
        write(w.settings, jtext(data))
        self.yes()
        self.assertEqual(w.settings_json()["env"], {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "2"})
        data["env"] = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        write(w.settings, jtext(data))
        self.yes()
        self.assertNotIn("env", w.settings_json())

    def test_settings_that_are_not_an_object_are_left_alone(self):
        """Rules: R-INS-47"""
        self.home()
        w = self.w
        cases = [("[]", "%s is not a JSON object" % w.settings), ("{not json", "%s is not a JSON object" % w.settings),
                 ('{"env": "x"}', 'settings.json "env" is not an object')]
        for text, reason in cases:
            write(w.settings, text)
            p = self.yes()
            self.assertEqual(read(w.settings), text)
            self.assertEqual(w.settings_backups(), [])
            self.assertIn("Hooks: skipped (%s)\n" % reason, p.stdout)
            self.assertIn("  - Claude Code hooks were not installed: %s\n" % reason, p.stdout)
            self.assertIn("Skill agent-state: ", p.stdout)
            self.assertNotIn("Restart any open", p.stdout)

    def test_with_tab_titles_off_an_env_that_is_not_an_object_does_not_stop_the_hooks(self):
        """Rules: R-INS-47"""
        self.home(settings={"env": "x"})
        write(self.w.config, jtext({"tab_titles": False}))
        p = self.yes()
        data = self.w.settings_json()
        self.assertEqual(data["env"], "x")
        self.assertEqual(sorted(data["hooks"]), sorted(EVENTS))
        self.assertIn("Hooks: installed", p.stdout)
        self.assertNotIn("Hooks: skipped", p.stdout)

    def test_an_older_hook_is_removed_even_when_a_bad_env_then_stops_the_new_ones(self):
        """Rules: R-INS-47, R-INS-48, R-INS-102
        Quirk: R-INS-102"""
        old = {"type": "command", "command": "python3", "args": ["/old/agent-tracker/bin/cc-hook"]}
        self.home(settings={"env": "x", "hooks": {"Stop": [{"hooks": [old]}]}})
        p = self.yes()
        self.assertIn('Hooks: skipped (settings.json "env" is not an object)\n', p.stdout)
        self.assertEqual(self.w.settings_json()["env"], "x")
        self.assertNotIn("agent-tracker", read(self.w.settings))
        self.assertEqual(self.w.settings_backups(), [])

    def test_the_settings_editor_command_line(self):
        """Rules: R-INS-98"""
        tmp = os.path.join(self.sb.root, "ic")
        os.makedirs(tmp)
        f = os.path.join(tmp, "settings.json")
        hook = "/x/agent-tracker/bin/cc-hook"

        def run(*args):
            return subprocess.run([sys.executable, "-m", "agent_tracker.install_config"] + list(args), cwd=IMPL,
                                  capture_output=True, text=True, env=self.sb.env, timeout=30)
        write(f, "{}\n")
        p = run("add", f, hook, "/usr/bin/py")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "changed"), p.stderr)
        data = read_json(f, None)
        self.assertEqual(data["hooks"]["Stop"][-1]["hooks"][0], {"type": "command", "command": "/usr/bin/py",
                                                                  "args": [hook], "async": True})
        self.assertEqual(data["env"], {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"})
        p = run("add", f, hook, "/usr/bin/py")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "unchanged"), p.stderr)
        p = run("remove", f, hook, "ignored", "--no-env")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "changed"), p.stderr)
        self.assertEqual(read_json(f, None), {})     # `--no-env` has no effect on remove: the env entry went too
        p = run("remove", f, hook, "x")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "unchanged"), p.stderr)
        p = run("add", f, hook, "/usr/bin/py", "--no-env")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("env", read_json(f, None))
        for text in ("[]", "{not json"):
            write(f, text)
            p = run("add", f, hook, "/usr/bin/py")
            self.assertEqual(p.returncode, 1)
            self.assertTrue(p.stderr.startswith("error: "), p.stderr)
            self.assertEqual(read(f), text)
        p = run("add", os.path.join(tmp, "missing.json"), hook, "/usr/bin/py")
        self.assertEqual(p.returncode, 1)
        self.assertTrue(p.stderr.startswith("error: "), p.stderr)
        for args in ([], ["add"], ["add", f, hook], ["bogus", f, hook, "py"], ["add", f, hook, "py", "--x"]):
            p = run(*args)
            self.assertEqual(p.returncode, 2, args)
            self.assertEqual(p.stderr.strip(), "usage: install_config.py add|remove <settings.json> <cc-hook path> "
                                               "<python path> [--no-env]")

    def test_hooks_of_an_older_install_are_replaced_and_other_programs_kept(self):
        """Rules: R-INS-48"""
        old = {"type": "command", "command": "python3", "args": ["/old/agent-tracker/bin/cc-hook"], "async": True}
        other = {"type": "command", "command": "x", "args": ["/other/bin/cc-hook"]}
        self.home(settings={"hooks": {"Stop": [{"hooks": [old]}], "PostToolUse": [{"hooks": [other, old]}]}})
        self.yes()
        text = read(self.w.settings)
        self.assertNotIn("/old/agent-tracker/bin/cc-hook", text)
        data = self.w.settings_json()
        self.assertEqual(data["hooks"]["PostToolUse"][0], {"hooks": [other]})
        self.assertEqual(len(data["hooks"]["PostToolUse"]), 2)
        self.assertEqual(len(data["hooks"]["Stop"]), 1)
        self.assertIn(os.path.join(self.w.app, "bin", "cc-hook"), text)


# --------------------------------------------------------------------------------------------- skills and plugin

class SkillsAndPlugin(InstallCase):
    def test_a_skill_that_is_not_ours_is_skipped_and_an_old_link_of_ours_is_replaced(self):
        """Rules: R-INS-53, R-INS-54"""
        self.home()
        w = self.w
        foreign = os.path.join(w.skills, "agent-state")
        write(os.path.join(foreign, "SKILL.md"), "mine\n")
        p = self.yes()
        self.assertEqual(read(os.path.join(foreign, "SKILL.md")), "mine\n")
        self.assertFalse(os.path.exists(os.path.join(foreign, ".installed-by-agent-tracker")))
        line = "Skill agent-state: skipped: %s exists and is not ours" % foreign
        self.assertIn(line + "\n", p.stdout)
        self.assertIn("  - " + line + "\n", p.stdout)
        self.assertIn("Skill worklog-digest: installed\n", p.stdout)
        shutil.rmtree(foreign)
        os.symlink(os.path.join(w.app, "skill", "agent-state"), foreign)
        p = self.yes()
        self.assertFalse(os.path.islink(foreign))
        self.assertIn("Skill agent-state: updated\n", p.stdout)
        self.assertTrue(os.path.isfile(os.path.join(foreign, "SKILL.md")))
        self.assertTrue(os.path.isfile(os.path.join(w.app, "skill", "agent-state", "SKILL.md.in")))

    def test_the_digest_skill_goes_away_with_the_reminder_unless_it_is_not_ours(self):
        """Rules: R-INS-52"""
        self.home()
        w = self.w
        self.yes()
        digest = os.path.join(w.skills, "worklog-digest")
        self.assertTrue(os.path.isdir(digest))
        write(w.config, jtext(dict(w.config_json(), digest_reminder=False)))
        p = self.yes()
        self.assertIn("Skill worklog-digest: removed (digest reminder is off)\n", p.stdout)
        self.assertFalse(os.path.exists(digest))
        self.assertTrue(os.path.isdir(os.path.join(w.skills, "agent-state")))
        write(os.path.join(digest, "SKILL.md"), "mine\n")
        p = self.yes()
        self.assertNotIn("worklog-digest", p.stdout)
        self.assertEqual(read(os.path.join(digest, "SKILL.md")), "mine\n")

    def test_a_template_with_an_unfilled_placeholder_stops_the_install(self):
        """Rules: R-INS-55
        Quirk: R-INS-55"""
        self.home()
        text = read(os.path.join(IMPL, "skill", "agent-state", "SKILL.md.in")) + "\n@UNKNOWN_VALUE@\n"
        p = self.install("--yes", "--no-launchd", src=self.src(edits={"skill/agent-state/SKILL.md.in": text}))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("UNKNOWN_VALUE", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.w.skills, "agent-state", "SKILL.md")))
        # the earlier steps stand, the later ones never run
        self.assertTrue(os.path.isfile(os.path.join(self.w.app, "tracker.py")))
        self.assertTrue(os.path.isfile(self.w.config))
        self.assertIn(os.path.join(self.w.app, "bin", "cc-hook"), read(self.w.settings))
        self.assertFalse(os.path.lexists(self.w.link))
        # over an existing install the previous app is left behind, the new one is live
        self.yes(src=self.src("good"))
        again = self.install("--yes", "--no-launchd", src=self.src("bad", {"skill/agent-state/SKILL.md.in": text, "marker.txt": "n\n"}))
        self.assertNotEqual(again.returncode, 0)
        self.assertTrue(os.path.isfile(os.path.join(self.w.app, "marker.txt")))
        self.assertTrue(os.path.isdir(self.w.app + ".prev"))

    def test_plugin_links_of_other_agent_tracker_folders_are_replaced(self):
        """Rules: R-INS-57"""
        self.home()
        w = self.w
        other = os.path.join(self.sb.root, "agent-tracker", "opencode-plugin")
        os.makedirs(other)
        os.makedirs(os.path.dirname(w.link))
        os.symlink(other, w.link)
        p = self.yes()
        self.assertEqual(os.readlink(w.link), os.path.join(w.app, "opencode-plugin"))
        self.assertIn("OpenCode plugin: linked " + w.link + "\n", p.stdout)
        self.assertTrue(os.path.isdir(other))

    def test_a_kept_config_with_opencode_false_links_no_plugin_and_keeps_the_key(self):
        """Rules: R-INS-106, R-INS-28, R-INS-59"""
        self.home()
        w = self.w
        old = jtext({"opencode": False, "custom": 1})
        write(w.config, old)
        p = self.yes()
        self.assertNotIn("OpenCode plugin:", p.stdout)
        self.assertFalse(os.path.lexists(w.link))
        self.assertEqual(w.config_json(), {"opencode": False, "custom": 1})

    def test_a_kept_config_without_the_opencode_key_links_the_plugin_and_does_not_add_the_key(self):
        """Rules: R-INS-106, R-INS-28, R-INS-56"""
        self.home()
        w = self.w
        write(w.config, jtext({"custom": 1}))
        p = self.yes()
        self.assertIn("OpenCode plugin: linked " + w.link + "\n", p.stdout)
        self.assertEqual(w.config_json(), {"custom": 1})


# --------------------------------------------------------------------------------------------- launchd

def expected_plist(w, py):
    log = os.path.join(w.states, "tracker.log")
    path = ":".join([os.path.join(w.home, ".local", "bin"), os.path.join(w.home, ".opencode", "bin"),
                     "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    return {"Label": "local.agent-tracker", "ProgramArguments": [py, os.path.join(w.app, "tracker.py")],
            "WorkingDirectory": w.app, "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
            "EnvironmentVariables": {"PATH": path}, "StandardOutPath": log, "StandardErrorPath": log}


class Launchd(InstallCase):
    def start(self, *args, stdin="", env=None, src=None):
        return self.install("--port", str(self.sb.port), *args, src=src, stdin=stdin, env=env)

    def test_the_plist_is_linted_then_the_agent_is_restarted_in_order(self):
        """Rules: R-INS-61, R-INS-63, R-INS-64, R-INS-66, R-INS-67, R-INS-70, R-INS-104"""
        self.home()
        teach_launchd(self.sb)
        self.stub()
        w = self.w
        p = self.start("--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        uid = os.getuid()
        self.assertEqual(self.calls_argv("plutil"), [["-lint", w.plist + ".new"]])
        self.assertEqual(self.calls_argv("launchctl"), [
            ["bootout", "gui/%d/local.agent-tracker" % uid], ["print", "gui/%d/local.agent-tracker" % uid],
            ["bootstrap", "gui/%d" % uid, w.plist]])
        with open(w.plist, "rb") as f:
            self.assertEqual(plistlib.load(f), expected_plist(w, PY))
        self.assertEqual(os.listdir(w.agents), ["local.agent-tracker.plist"])
        self.assertIn("launchd: started local.agent-tracker\n", p.stdout)
        self.assertNotIn("Skipped or unconfirmed", p.stdout)
        self.assertEqual(self.calls_argv("open"), [])

    def test_values_are_xml_escaped_in_the_plist(self):
        """Rules: R-INS-62"""
        home = os.path.join(self.sb.root, "r&d <x>")
        os.makedirs(os.path.join(home, ".claude"))
        self.sb.answer("gh", ["auth", "status"])
        teach_launchd(self.sb)
        w = Where(self.sb, os.path.join(home, ".agent-tracker"))
        w.home = home
        w.agents = os.path.join(home, "Library", "LaunchAgents")
        w.plist = os.path.join(w.agents, "local.agent-tracker.plist")
        stub = HealthStub(self.sb.port, w.states)
        self.addCleanup(stub.close)
        p = self.install("--yes", "--port", str(self.sb.port),
                         env={"HOME": home, "AGENT_TRACKER_HOME": os.path.join(home, ".agent-tracker")})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        raw = read(w.plist)
        self.assertIn("r&amp;d &lt;x&gt;", raw)
        with open(w.plist, "rb") as f:
            self.assertEqual(plistlib.load(f)["WorkingDirectory"], w.app)

    def test_a_plist_that_fails_the_lint_changes_nothing(self):
        """Rules: R-INS-63"""
        self.home()
        teach_launchd(self.sb, lint=1)
        self.stub()
        w = self.w
        write(w.plist, "OLD\n")
        p = self.start("--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(read(w.plist), "OLD\n")
        self.assertEqual(os.listdir(w.agents), ["local.agent-tracker.plist"])
        self.assertEqual(self.calls_argv("launchctl"), [])
        self.assertIn("launchd: the rendered plist did not pass plutil -lint; kept the existing one and did not "
                      "start\n", p.stdout)
        self.assertIn("  - The launchd agent was not (re)started: the rendered plist failed plutil -lint, so %s is "
                      "unchanged\n" % w.plist, p.stdout)

    def test_the_installer_waits_while_launchd_still_knows_the_old_agent(self):
        """Rules: R-INS-64, R-INS-65"""
        self.home()
        teach_launchd(self.sb)
        self.sb.answer("launchctl", ["print"], times=3)
        self.stub()
        p = self.start("--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        verbs = [a[0] for a in self.calls_argv("launchctl")]
        self.assertEqual(verbs, ["bootout"] + ["print"] * 4 + ["bootstrap"])

    def test_a_bootstrap_that_fails_once_is_tried_again(self):
        """Rules: R-INS-66"""
        self.home()
        self.sb.answer("launchctl", ["bootstrap"], code=5, times=1)
        teach_launchd(self.sb)
        self.stub()
        p = self.start("--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([a[0] for a in self.calls_argv("launchctl")], ["bootout", "print", "bootstrap", "bootstrap"])
        self.assertIn("launchd: started local.agent-tracker\n", p.stdout)
        self.assertNotIn("bootstrap failed", p.stdout)

    def test_a_dashboard_that_answers_from_another_state_directory_is_not_ours(self):
        """Rules: R-INS-67, R-INS-68"""
        self.home()
        teach_launchd(self.sb)
        self.stub(os.path.join(self.sb.root, "elsewhere"))
        p = self.start("--yes")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("  - The dashboard did not answer at http://127.0.0.1:%d/\n" % self.sb.port, p.stdout)

    def test_interactive_run_asks_before_opening_the_dashboard(self):
        """Rules: R-INS-77, R-INS-75, R-INS-67"""
        self.home()
        teach_launchd(self.sb)
        self.stub()
        p = self.start(stdin="\n".join([""] * 13 + ["y", ""]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        in_order(self, p.stdout, ["launchd: started local.agent-tracker", "GitHub CLI: logged in to github.com",
                                  "Claude CLI: found", "Did you see a notification from the agent tracker? [y/N] ",
                                  "Notifications: working", "Open the dashboard now? [Y/n] ", "Installed."])
        self.assertEqual(self.calls_argv("open"), [["http://127.0.0.1:%d/" % self.sb.port]])
        self.assertEqual(self.calls_argv("osascript"), [SOUND_OSA + ["Glass"] if GLASS else QUIET_OSA])

    def test_declining_the_open_question_opens_nothing(self):
        """Rules: R-INS-77"""
        self.home()
        teach_launchd(self.sb)
        self.stub()
        p = self.start(stdin="\n".join([""] * 13 + ["y", "n"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Open the dashboard now? [Y/n] ", p.stdout)
        self.assertEqual(self.calls_argv("open"), [])


class LaunchdWaits(InstallCase):
    """Tests that wait out a real timeout."""
    waits_real_time = True

    def test_the_wait_for_teardown_ends_after_ten_seconds(self):
        """Rules: R-INS-65"""
        self.home()
        teach_launchd(self.sb)
        self.sb.answer("launchctl", ["print"])
        stub = HealthStub(self.sb.port, self.w.states)
        self.addCleanup(stub.close)
        started = time.monotonic()
        p = self.install("--yes", "--port", str(self.sb.port))
        elapsed = time.monotonic() - started
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        verbs = [a[0] for a in [c["argv"] for c in self.sb.calls("launchctl")]]
        self.assertEqual(verbs[0], "bootout")
        self.assertEqual(verbs[-1], "bootstrap")
        self.assertGreaterEqual(verbs.count("print"), 5)
        self.assertGreaterEqual(elapsed, 10)
        self.assertLess(elapsed, 30)

    def test_two_failed_bootstraps_and_a_silent_dashboard_are_notes(self):
        """Rules: R-INS-66, R-INS-67, R-INS-68"""
        self.home()
        self.sb.answer("launchctl", ["bootstrap"], code=5)
        teach_launchd(self.sb)
        started = time.monotonic()
        p = self.install("--yes", "--port", str(self.sb.port))
        elapsed = time.monotonic() - started
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c["argv"][0] for c in self.sb.calls("launchctl")], ["bootout", "print", "bootstrap", "bootstrap"])
        self.assertIn("launchd: launchctl bootstrap failed\n", p.stdout)
        plist = self.w.plist
        self.assertIn("  - The launchd agent did not start; try: launchctl bootstrap gui/%d %s\n" % (os.getuid(), plist),
                      p.stdout)
        self.assertIn("  - The dashboard did not answer at http://127.0.0.1:%d/\n" % self.sb.port, p.stdout)
        self.assertGreaterEqual(elapsed, 16)


# --------------------------------------------------------------------------------------------- manual steps

class ManualSteps(InstallCase):
    def test_gh_not_logged_in_is_only_a_note_with_yes(self):
        """Rules: R-INS-71, R-INS-70"""
        self.home(gh=False)
        p = self.yes()
        self.assertEqual(self.calls_argv("gh"), [["auth", "status", "--hostname", "github.com"]])
        self.assertIn("  - PR watcher is on but gh is not logged in to github.com; run: gh auth login --hostname "
                      "github.com\n", p.stdout)
        self.assertNotIn("In another terminal", p.stdout)
        self.assertTrue(self.w.config_json()["pr_watch"])

    def test_the_github_step_is_skipped_with_the_pr_watcher_off(self):
        """Rules: R-INS-71"""
        self.home(gh=False)
        write(self.w.config, jtext({"pr_watch": False}))
        p = self.yes()
        self.assertEqual(self.sb.calls("gh"), [])
        self.assertNotIn("GitHub CLI", p.stdout)

    def test_gh_not_logged_in_interactively_offers_to_turn_the_watcher_off(self):
        """Rules: R-INS-70, R-INS-71"""
        self.home(gh=False)
        p = self.install("--no-launchd", stdin="\n".join([""] * 13 + ["", "", "", "", "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        text = ("\nGitHub CLI\nIn another terminal run:  gh auth login --hostname github.com\n(Install gh first if "
                "needed: brew install gh)\nPress Enter when done. ")
        self.assertEqual(p.stdout.count(text), 3, p.stdout)
        self.assertEqual(len(self.calls_argv("gh")), 4)
        self.assertIn("Turn the PR watcher off for now? [Y/n] ", p.stdout)
        self.assertFalse(self.w.config_json()["pr_watch"])
        self.assertIn("  - PR watcher turned off (gh is not logged in to github.com); log in and set pr_watch to true "
                      "in %s\n" % self.w.config, p.stdout)

    def test_jira_step_only_runs_with_projects_and_a_failed_login_is_a_note_with_yes(self):
        """Rules: R-INS-72, R-INS-74"""
        self.home()
        w = self.w
        write(w.config, jtext({"standup_recap": True, "standup_jira_projects": ["ECHO"],
                               "acli_path": os.path.join(self.sb.root, "nope", "acli")}))
        p = self.yes()
        self.assertEqual(self.calls_argv("acli"), [["jira", "auth", "status"]])
        self.assertIn("  - Standup recap has Jira projects but acli is not logged in; run: acli jira auth login --web\n",
                      p.stdout)
        self.assertEqual(w.config_json()["acli_path"], os.path.join(self.sb.root, "nope", "acli"))  # not pinned
        self.assertEqual(w.config_json()["standup_jira_projects"], ["ECHO"])
        self.sb.answer("acli", ["auth", "status"])
        p = self.yes()
        self.assertIn("Jira CLI: logged in\n", p.stdout)
        self.assertEqual(w.config_json()["acli_path"], os.path.join(self.sb.bin, "acli"))
        self.assertIn("acli: the tracker cannot find it on its own, so acli_path is set to %s\n"
                      % os.path.join(self.sb.bin, "acli"), p.stdout)

    def test_no_jira_step_without_projects_or_with_the_recap_off(self):
        """Rules: R-INS-72"""
        self.home()
        write(self.w.config, jtext({"standup_recap": False, "standup_jira_projects": ["ECHO"]}))
        self.yes()
        write(self.w.config, jtext({"standup_recap": True, "standup_jira_projects": []}))
        self.yes()
        self.assertEqual(self.sb.calls("acli"), [])

    def test_a_stale_tool_path_is_replaced_and_a_valid_one_left_alone(self):
        """Rules: R-INS-74"""
        self.home()
        w = self.w
        stale = os.path.join(self.sb.root, "nope", "claude")
        write(w.config, jtext({"claude_path": stale}))
        p = self.yes()
        found = os.path.join(self.sb.bin, "claude")
        self.assertIn("claude: the tracker cannot find it on its own, so claude_path is set to %s\n" % found, p.stdout)
        self.assertIn("  - claude is not in a place the tracker searches, so claude_path in %s points at %s\n"
                      % (w.config, found), p.stdout)
        self.assertEqual(w.config_json()["claude_path"], found)
        self.assertEqual(len(w.config_backups()), 1)
        before = read_bytes(w.config)
        p = self.yes()
        self.assertNotIn("the tracker cannot find it", p.stdout)
        self.assertEqual(read_bytes(w.config), before)

    @unittest.skipIf(real_has("claude"), "this machine has a real claude in /opt/homebrew/bin or /usr/local/bin")
    def test_a_tool_outside_the_trackers_search_folders_is_pinned(self):
        """Rules: R-INS-74"""
        self.home(tools=False)
        p = self.yes()
        found = os.path.join(self.sb.bin, "claude")
        self.assertEqual(self.w.config_json()["claude_path"], found)
        self.assertIn("claude: the tracker cannot find it on its own, so claude_path is set to %s\n" % found, p.stdout)

    @unittest.skipIf(real_has("claude"), "this machine has a real claude in /opt/homebrew/bin or /usr/local/bin")
    def test_missing_claude_cli_is_a_note_with_yes_and_offers_to_turn_features_off_otherwise(self):
        """Rules: R-INS-73"""
        self.home(tools=False)
        d = os.path.join(self.sb.root, "altbin")
        os.makedirs(d)
        for name in ("gh", "acli", "osascript", "open"):
            os.symlink(FAKE, os.path.join(d, name))
        env = {"PATH": d + os.pathsep + "/usr/bin:/bin"}
        p = self.install("--yes", "--no-launchd", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("  - Briefing or standup recap is on but `claude` is not on your PATH\n", p.stdout)
        self.assertTrue(self.w.config_json()["briefing"])
        os.remove(self.w.config)
        p = self.install("--no-launchd", env=env, stdin="\n".join([""] * 13 + ["", "", "", "", "y"]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("\nClaude CLI\nInstall Claude Code's CLI so `claude` is on your PATH.\nPress Enter when done. ",
                      p.stdout)
        self.assertIn("Turn the morning briefing and standup recap both off for now? [Y/n] ", p.stdout)
        cfg = self.w.config_json()
        self.assertEqual((cfg["briefing"], cfg["standup_recap"]), (False, False))

    def test_notification_not_seen_opens_the_settings_and_asks_again_up_to_three_times(self):
        """Rules: R-INS-75, R-INS-76"""
        self.home()
        p = self.install("--no-launchd", stdin="\n".join([""] * 13 + ["n", "", "n", "", "n", ""]) + "\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.calls_argv("osascript")), 3)
        self.assertEqual(self.calls_argv("open"), [[SETTINGS_URL]] * 3)
        help_text = ("System Settings → Notifications → Script Editor: turn on Allow Notifications and set the style to "
                     "Persistent. (Script Editor appears in that list only after its first notification, which was "
                     "just sent.)\n")
        self.assertEqual(p.stdout.count(help_text), 3)
        self.assertNotIn("Notifications: working", p.stdout)
        self.assertIn("  - Notifications were not confirmed; see the Notifications settings for Script Editor\n", p.stdout)

    def test_the_test_notification_plays_the_configured_sound(self):
        """Rules: R-INS-75"""
        self.home()
        write(self.w.config, jtext({"notification_sound": "Basso"}))
        p = self.install("--no-launchd", stdin="y\n\ny\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls_argv("osascript"), [SOUND_OSA + ["Basso"]])


# --------------------------------------------------------------------------------------------- uninstall

class Uninstall(InstallCase):
    def test_uninstall_takes_out_only_the_trackers_own_entries(self):
        """Rules: R-INS-83, R-INS-84, R-INS-86, R-INS-87, R-INS-88, R-INS-89, R-INS-83"""
        self.home(settings=SEED)
        w = self.w
        self.stub()
        teach_launchd(self.sb)
        src = self.src(edits={"notification.wav": "wav\n"})
        p = self.install("--yes", "--port", str(self.sb.port), src=src)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        write(os.path.join(w.sounds, "Mine.aiff"), "mine\n")
        # mix the user's handlers into the tracker's groups, and keep unrelated events
        hook = os.path.join(w.app, "bin", "cc-hook")
        ours = {"type": "command", "command": PY, "args": [hook], "async": True}
        user2 = {"type": "command", "command": "say hi"}
        data = w.settings_json()
        data["hooks"]["Stop"] = [{"hooks": [AFPLAY, ours]}]
        data["hooks"]["PostToolUse"] = [{"hooks": [user2]}] + data["hooks"]["PostToolUse"]
        data["hooks"]["Notification"] = [{"hooks": [user2]}]
        data["env"] = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1", "KEEP": "x"}
        write(w.settings, jtext(data))
        os.chmod(w.settings, 0o640)
        for backup in w.settings_backups():
            os.remove(backup)
        self.sb.reset_calls("launchctl")
        u = run_uninstall(self.sb, os.path.join(w.app, "uninstall.sh"))
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        backups = w.settings_backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(read_json(backups[0], None), data)
        sound = os.path.join(w.sounds, "agent-tracker-notification.wav")
        self.assertEqual(stamp_free(u.stdout), "\n".join([
            "launchd: removed " + w.plist, "Hooks: removed; backup at %s.bak-agent-tracker-STAMP" % w.settings,
            "Skill agent-state: removed", "Skill worklog-digest: removed", "OpenCode plugin: removed",
            "Notification sound: removed " + sound, "",
            "Uninstalled. Your data is in %s (delete it yourself if you want it gone)." % w.th,
            "To remove the program files too, run:  rm -rf " + w.app, ""]))
        expected = {"hooks": {"Stop": [{"hooks": [AFPLAY]}], "PostToolUse": [{"hooks": [user2]}],
                              "Notification": [{"hooks": [user2]}]}, "model": "opus", "env": {"KEEP": "x"}}
        self.assertEqual(read(w.settings), jtext(expected))
        self.assertEqual(stat.S_IMODE(os.stat(w.settings).st_mode), 0o640)
        uid = os.getuid()
        self.assertEqual(self.calls_argv("launchctl"), [["bootout", "gui/%d/local.agent-tracker" % uid],
                                                        ["print", "gui/%d/local.agent-tracker" % uid]])
        self.assertFalse(os.path.exists(w.plist))
        self.assertEqual(os.listdir(w.skills), [])
        self.assertFalse(os.path.lexists(w.link))
        self.assertEqual(os.listdir(w.sounds), ["Mine.aiff"])
        for kept in (w.app, w.states, w.worklog):
            self.assertTrue(os.path.isdir(kept), kept)

    def test_no_launchd_leaves_launchd_and_the_plist_alone(self):
        """Rules: R-INS-83"""
        self.home()
        write(self.w.plist, "PLIST\n")
        p = run_uninstall(self.sb, os.path.join(IMPL, "uninstall.sh"), "--no-launchd")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.sb.calls("launchctl"), [])
        self.assertEqual(read(self.w.plist), "PLIST\n")
        self.assertNotIn("launchd:", p.stdout)

    def test_settings_without_trackers_hooks_or_not_an_object(self):
        """Rules: R-INS-85, R-INS-89"""
        self.home()
        w = self.w
        script = os.path.join(IMPL, "uninstall.sh")
        p = run_uninstall(self.sb, script, "--no-launchd")
        self.assertNotIn("Hooks:", p.stdout)
        self.assertTrue(p.stdout.startswith("\nUninstalled. Your data is in %s (delete it yourself if you want it gone).\n"
                                            % w.th), p.stdout)
        self.assertNotIn("rm -rf", p.stdout)
        write(w.settings, jtext({"model": "x"}))
        p = run_uninstall(self.sb, script, "--no-launchd")
        self.assertIn("Hooks: none found\n", p.stdout)
        self.assertEqual(w.settings_backups(), [])
        self.assertEqual(read(w.settings), jtext({"model": "x"}))
        write(w.settings, "[]")
        p = run_uninstall(self.sb, script, "--no-launchd")
        self.assertIn("Hooks: %s is not a JSON object; left alone\n" % w.settings, p.stdout)
        self.assertEqual(read(w.settings), "[]")

    def test_skills_plugin_and_sounds_that_are_not_ours_stay(self):
        """Rules: R-INS-86, R-INS-87, R-INS-88"""
        self.home()
        w = self.w
        write(os.path.join(w.skills, "agent-state", "SKILL.md"), "mine\n")
        write(os.path.join(w.skills, "worklog-digest", "SKILL.md"), "ours\n")
        write(os.path.join(w.skills, "worklog-digest", ".installed-by-agent-tracker"), "")
        os.makedirs(w.link)
        for name in ("Other.aiff", "agent-tracker-notification.aiff", "agent-tracker-notification.wav"):
            write(os.path.join(w.sounds, name), "x\n")
        p = run_uninstall(self.sb, os.path.join(IMPL, "uninstall.sh"), "--no-launchd")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(read(os.path.join(w.skills, "agent-state", "SKILL.md")), "mine\n")
        self.assertFalse(os.path.exists(os.path.join(w.skills, "worklog-digest")))
        self.assertNotIn("Skill agent-state", p.stdout)
        self.assertIn("Skill worklog-digest: removed\n", p.stdout)
        self.assertTrue(os.path.isdir(w.link))
        self.assertIn("OpenCode plugin: %s is not ours; left alone\n" % w.link, p.stdout)
        self.assertEqual(os.listdir(w.sounds), ["Other.aiff"])
        for ext in ("aiff", "wav"):
            self.assertIn("Notification sound: removed %s\n" % os.path.join(w.sounds, "agent-tracker-notification." + ext),
                          p.stdout)


# --------------------------------------------------------------------------------------------- bin/pr-reminder-test

class PrReminderTest(InstallCase):
    def run_script(self, *args, env=None):
        script = os.path.join(IMPL, "bin", "pr-reminder-test")
        p = subprocess.run(["/bin/bash", script] + list(args), capture_output=True, text=True,
                           env=dict(self.sb.env, **(env or {})), cwd=self.sb.root, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout, script

    def test_on_backs_up_the_config_and_sets_the_reminder_and_off_restores_it(self):
        """Rules: R-INS-90, R-INS-92"""
        cfg = os.path.join(self.sb.state, "config.json")
        original = read_bytes(cfg)
        bak = cfg + ".pr-reminder-test.bak"
        out, script = self.run_script("on")
        data = json.loads(original)
        data["reminder_business_hours"] = 0.05
        new = json.dumps(data, indent=2, sort_keys=True) + "\n"
        self.assertEqual(read(cfg), new)
        self.assertEqual(read_bytes(bak), original)
        self.assertEqual(out, "reminder_business_hours = 0.05. Config now:\n%sRun '%s off' when you're done.\n"
                         % (new, script))
        out, _ = self.run_script("off")
        self.assertEqual(read_bytes(cfg), original)
        self.assertFalse(os.path.exists(bak))
        self.assertEqual(out, "Restored. Config now:\n" + original.decode("utf-8"))
        out, _ = self.run_script("off")
        self.assertEqual(out, "Nothing to restore (no backup at %s).\n" % bak)
        self.assertEqual(read_bytes(cfg), original)

    def test_on_twice_changes_nothing_and_other_arguments_print_the_usage(self):
        """Rules: R-INS-91, R-INS-92, R-INS-90"""
        cfg = os.path.join(self.sb.state, "config.json")
        self.run_script("on", env={"HOURS": "0.25"})
        self.assertEqual(read_json(cfg, {})["reminder_business_hours"], 0.25)
        after = read_bytes(cfg)
        out, _ = self.run_script("on")
        self.assertEqual(out, "Already on (backup exists at %s.pr-reminder-test.bak). Run 'off' first.\n" % cfg)
        self.assertEqual(read_bytes(cfg), after)
        out, script = self.run_script("sideways")
        self.assertEqual(out, "usage: %s on|off   (HOURS=0.05 and STATE_DIR=... are overridable)\n" % script)
        out, script = self.run_script()
        self.assertTrue(out.startswith("usage: "))

    def test_state_dir_beats_the_tracker_state_dir_and_a_missing_config_is_backed_up_as_empty(self):
        """Rules: R-INS-93, R-INS-90"""
        other = os.path.join(self.sb.root, "other-state")
        os.makedirs(other)
        before = read_bytes(os.path.join(self.sb.state, "config.json"))
        self.run_script("on", env={"STATE_DIR": other})
        self.assertEqual(read_bytes(os.path.join(self.sb.state, "config.json")), before)
        self.assertEqual(read_json(os.path.join(other, "config.json"), None), {"reminder_business_hours": 0.05})
        self.assertEqual(read(os.path.join(other, "config.json.pr-reminder-test.bak")), "{}\n")
        self.run_script("off", env={"STATE_DIR": other})
        self.assertEqual(read(os.path.join(other, "config.json")), "{}\n")


# --------------------------------------------------------------------------------------------- make-dist.sh

def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=tester@example.com"] + list(args),
                          cwd=cwd, capture_output=True, text=True, timeout=120)


def impl_skip_reason():
    probe = _git(IMPL, "rev-parse", "--is-inside-work-tree")
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return "the implementation is not a git checkout, so make-dist.sh cannot be tried"
    if _git(IMPL, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        return "the implementation has uncommitted changes; make-dist.sh builds from the committed state"
    return ""


class MakeDist(InstallCase):
    def setUp(self):
        super().setUp()
        reason = impl_skip_reason()
        if reason:
            self.skipTest(reason)
        self.clone = os.path.join(self.sb.root, "clone")
        done = _git(self.sb.root, "clone", "-q", IMPL, self.clone)
        self.assertEqual(done.returncode, 0, done.stderr)

    def build(self):
        return subprocess.run(["/bin/bash", os.path.join(self.clone, "make-dist.sh")], capture_output=True, text=True,
                              cwd=self.sb.root, timeout=120)

    def version(self):
        return read(os.path.join(self.clone, "VERSION")).strip()

    def members(self, tgz):
        with tarfile.open(tgz) as t:
            return {m.name: m for m in t.getmembers()}

    def test_the_archive_holds_the_committed_files_minus_the_export_ignored_ones(self):
        """Rules: R-INS-94, R-INS-95"""
        v = self.version()
        write(os.path.join(self.clone, "untracked-note.txt"), "x\n")
        p = self.build()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout, "dist/agent-tracker-%s.tgz\n" % v)
        tgz = os.path.join(self.clone, "dist", "agent-tracker-%s.tgz" % v)
        members = self.members(tgz)
        prefix = "agent-tracker-%s" % v
        for name in members:
            self.assertTrue(name == prefix or name.startswith(prefix + "/"), name)
        files = {n[len(prefix) + 1:] for n, m in members.items() if m.isfile()}
        tracked = set(_git(self.clone, "ls-files").stdout.split("\n")) - {""}
        self.assertTrue(files <= tracked, sorted(files - tracked))
        self.assertNotIn("untracked-note.txt", files)
        for needed in ("install.sh", "uninstall.sh", "VERSION", "README.md", "tracker.py",
                       "skill/agent-state/SKILL.md.in", "skill/worklog-digest/SKILL.md.in"):
            self.assertIn(needed, files)
        for dropped in ("DEVELOPING.md", "make-dist.sh", "bin/pr-reminder-test", ".gitignore", ".gitattributes"):
            self.assertNotIn(dropped, files)
        self.assertFalse([f for f in files if f.startswith(("tests/", "spec/", "conformance/"))])
        attributes = os.path.join(self.clone, ".gitattributes")
        ignored = [line.split()[0] for line in (read(attributes).splitlines() if os.path.exists(attributes) else [])
                   if line.strip().endswith("export-ignore")]
        for missing in sorted(tracked - files):
            self.assertTrue(any(missing == pat or missing.startswith(pat.rstrip("/") + "/") for pat in ignored),
                            "%s is tracked, not exported and not export-ignored" % missing)
        with tarfile.open(tgz) as t:
            self.assertEqual(t.extractfile(members[prefix + "/install.sh"]).read(),
                             _git(self.clone, "show", "HEAD:install.sh").stdout.encode("utf-8"))

    def test_the_archive_follows_the_committed_version_file(self):
        """Rules: R-INS-94, R-INS-95"""
        write(os.path.join(self.clone, "VERSION"), "9.8.7\n")
        _git(self.clone, "commit", "-q", "-am", "version")
        p = subprocess.run(["/bin/bash", "make-dist.sh"], cwd=self.clone, capture_output=True, text=True, timeout=120)
        self.assertEqual((p.returncode, p.stdout), (0, "dist/agent-tracker-9.8.7.tgz\n"), p.stderr)
        self.assertIn("agent-tracker-9.8.7/VERSION", self.members(os.path.join(self.clone, "dist", "agent-tracker-9.8.7.tgz")))

    def test_uncommitted_changes_to_tracked_files_refuse_the_build(self):
        """Rules: R-INS-96"""
        readme = os.path.join(self.clone, "README.md")
        write(readme, read(readme) + "\nedited\n")
        p = self.build()
        self.assertEqual((p.returncode, p.stdout, p.stderr), (1, "", "commit your changes first\n"))
        self.assertFalse(os.path.exists(os.path.join(self.clone, "dist")))
        _git(self.clone, "checkout", "-q", "README.md")
        write(os.path.join(self.clone, "install.sh"), read(os.path.join(self.clone, "install.sh")) + "\n# edit\n")
        _git(self.clone, "add", "install.sh")
        p = self.build()
        self.assertEqual((p.returncode, p.stdout, p.stderr), (1, "", "commit your changes first\n"))
        self.assertFalse(os.path.exists(os.path.join(self.clone, "dist")))

    def test_the_archive_installs_and_the_installed_app_passes_its_self_test(self):
        """Rules: R-INS-97"""
        self.home()
        p = self.build()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = os.path.join(self.sb.root, "unpacked")
        os.makedirs(out)
        with tarfile.open(os.path.join(self.clone, p.stdout.strip())) as t:
            t.extractall(out)
        folder = os.path.join(out, "agent-tracker-%s" % self.version())
        i = self.yes(src=folder)
        self.assertIn("Self-test: passed\n", i.stdout)
        t = self.sb.run_sh(os.path.join(self.w.app, "install.sh"), "--self-test",
                           env={"AGENT_TRACKER_PYTHON": sys.executable})
        self.assertEqual((t.returncode, t.stdout), (0, "Self-test: passed\n"), t.stderr)


if __name__ == "__main__":
    unittest.main()
