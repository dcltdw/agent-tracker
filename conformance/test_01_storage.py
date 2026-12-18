"""Stage 1 conformance: where data lives, config.json, the state-dir layout, keys, atomic writes, test mode.

Drives only entry points (bin/*, tracker.py) and HTTP, and reads the files they leave behind. Rules are
in spec/01-storage.md; each test names the rules it checks on a `Rules:` line.
"""
import calendar
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from harness import DEFAULT_NOW, IMPL, TrackerCase
from harness.sandbox import free_port, read_json, write_atomic

SID = "0b9c1f3e-1111-2222-3333-444455556666"
KEY = "cc-" + SID
DEFAULT_STANDUP = "Nothing logged since Mon 2026-03-02 11:00.\n"
APP_IGNORE = shutil.ignore_patterns(".git", ".superpowers", "__pycache__", "tests", "conformance", "spec", "dist",
                                    "local.json", "local-banned.txt", "PLAN*.md", "PUBLISHING-PERSONAL.md")
RECORD = """---
weight: normal
outcome: shipped
tickets: [ECHO-123]
repos: [testorg/widgets]
prs: []
---
Fixed the widget loader so it retries once.
"""
USAGE = ('usage: agent-state title <key> "<text>" | summary <key> "<text>" | log <key> "<text>" | done <key>\n'
         '       | record <key> "<text>"|-   ("-" reads the record from stdin)\n'
         '       | release-note <key> <TICKET> "<one sentence>"\n'
         'key looks like cc-<session id>; Claude Code shows it in the SessionStart context.\n')
TRACKER_KEYS = {"first_seen", "priority", "lifecycle", "parked", "last_state", "waiting_since", "alerted_at",
                "reminders_sent", "orphan_restart_at", "orphan_reason", "log_offset", "done_at", "done_seen_ts",
                "record_mtime", "record_path", "tab_no"}


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def utc(y, m, d, hh, mm):
    return float(calendar.timegm((y, m, d, hh, mm, 0)))


def ev(name, **kw):
    event = {"session_id": SID, "hook_event_name": name}
    event.update(kw)
    return event


class StoreCase(TrackerCase):
    """Helpers shared by the stage's tests."""

    def snapshot(self):
        return self.sb.get_json("/api/state")

    def row(self, key=KEY):
        for r in self.snapshot()["sessions"]:
            if r["key"] == key:
                return r
        return None

    def keys(self):
        return [r["key"] for r in self.snapshot()["sessions"]]

    def eventually(self, fn, timeout=15.0):
        """Poll fn() until it returns something truthy (and return it): the quick way to wait for a positive result."""
        return self.sb.wait_until(fn, "condition", timeout)

    def drop_keys(self, *names):
        """Remove keys from the config.json the sandbox wrote, so a default is exercised by a truly missing key."""
        path = os.path.join(self.sb.state, "config.json")
        cfg = read_json(path, {})
        for name in names:
            cfg.pop(name, None)
        write_atomic(path, json.dumps(cfg))

    def raw_post(self, path, headers=None):
        """POST {} with exactly these headers (no defaults); returns (status, parsed JSON body)."""
        req = Request("http://127.0.0.1:%d%s" % (self.sb.port, path), data=b"{}", headers=headers or {}, method="POST")
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def gh_answer(self, *prs):
        """Teach the gh fake one complete GraphQL answer (replacing the last); each pr is (repo, number, decision)."""
        nodes = [{"repository": {"nameWithOwner": repo}, "number": n, "title": "Fix %d" % n,
                  "url": "https://example.test/pr/%d" % n, "isDraft": False, "updatedAt": "2026-03-03T09:00:00Z",
                  "reviewDecision": decision, "commits": {"nodes": []}, "reviews": {"nodes": []},
                  "comments": {"nodes": [], "totalCount": 0}} for repo, n, decision in prs]
        search = {"issueCount": len(nodes), "nodes": nodes, "pageInfo": {"hasNextPage": False}}
        reply = json.dumps({"data": {"viewer": {"login": "octocat"}, "search": search}})
        write_atomic(os.path.join(self.sb.test, "fakes", "gh.json"),  # replaces any earlier answer
                     json.dumps([{"contains": ["graphql"], "stdout": reply, "stderr": "", "code": 0}]))

    def tracker_json(self, key=KEY):
        return read_json(os.path.join(self.session_dir(key), "tracker.json"), {})

    def run_tracker_to_exit(self, cfg, log_name="exit.log", env=None):
        """Start tracker.py with this config and wait for it to exit; returns (exit status, its output)."""
        self.sb.write_config(cfg)
        path = os.path.join(self.sb.root, log_name)
        with open(path, "w") as log:
            p = subprocess.Popen([sys.executable, os.path.join(IMPL, "tracker.py")], env=self.env(env), cwd=self.sb.root,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        self.sb.procs.append(p)
        code = p.wait(20)
        return code, read_text(path)

    def session_dir(self, key=KEY):
        return os.path.join(self.sb.state, key)

    def start_session(self, cfg=None, now=None, prompt=None):
        """A live stand-in session that has fired SessionStart (and a prompt, if given); tracker not started."""
        if now is not None:
            self.sb.set_now(now)
        self.sb.write_config(cfg or {})
        s = self.sb.session_proc()
        s.hook(ev("SessionStart", source="startup", cwd=self.sb.root))
        if prompt:
            s.hook(ev("UserPromptSubmit", prompt=prompt))
        return s

    def alerting_session(self, cfg=None):
        """Tracker running, then the session stops: one 'waiting' alert at the fake clock (Tue 10:00)."""
        s = self.start_session(cfg, prompt="Fix the widget")
        self.sb.start_tracker()
        s.hook(ev("Stop", last_assistant_message="All done"))
        self.eventually(self.alerts)
        return s

    def alerts(self):
        return [c["argv"] for c in self.sb.calls("osascript")]

    def hand_session(self, name, facts=None, tracker=None, raw_facts=None):
        d = os.path.join(self.sb.state, name)
        os.makedirs(d)
        if raw_facts is not None:
            write_atomic(os.path.join(d, "facts.json"), raw_facts)
        elif facts is not None:
            write_atomic(os.path.join(d, "facts.json"), json.dumps(facts))
        if tracker is not None:
            write_atomic(os.path.join(d, "tracker.json"), json.dumps(tracker))

    def hand_pr(self, key, repo, number, **obs):
        d = os.path.join(self.sb.state, key)
        os.makedirs(d)
        o = {"repo": repo, "number": number, "title": "T", "url": "https://example.test/pr"}
        o.update(obs)
        write_atomic(os.path.join(d, "tracker.json"), json.dumps({"first_seen": 1.0, "last": o}))

    def agent_state(self, *args, **kw):
        return self.sb.run("bin/agent-state", *args, **kw)

    def standup_input(self, config_text=None):
        """`bin/standup --show-input` stdout, with config.json set to the raw text (None deletes the file)."""
        path = os.path.join(self.sb.state, "config.json")
        if config_text is None:
            if os.path.exists(path):
                os.unlink(path)
        else:
            write_atomic(path, config_text)
        r = self.sb.run("bin/standup", "--show-input")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def standup_with(self, **cfg):
        self.sb.write_config(cfg)
        r = self.sb.run("bin/standup", "--show-input")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def app_copy(self, name="app", local=None, version=None):
        """A copy of the implementation with an optional local.json and VERSION (None = leave the copy's own)."""
        dest = os.path.join(self.sb.root, name)
        shutil.copytree(IMPL, dest, symlinks=True, ignore=APP_IGNORE)
        if local is not None:
            write_atomic(os.path.join(dest, "local.json"), local if isinstance(local, str) else json.dumps(local))
        if version is not None:
            vpath = os.path.join(dest, "VERSION")
            if version is False:
                if os.path.exists(vpath):
                    os.unlink(vpath)
            else:
                write_atomic(vpath, version)
        return dest

    def env(self, env=None, unset=()):
        e = dict(self.sb.env, **(env or {}))
        for k in unset:
            e.pop(k, None)
        return e

    def run_in(self, app, rel, *args, env=None, unset=(), stdin=""):
        return subprocess.run([sys.executable, os.path.join(app, rel)] + list(args), input=stdin, capture_output=True,
                              text=True, env=self.env(env, unset), cwd=self.sb.root, timeout=30)

    def start_tracker_from(self, app, env=None, unset=()):
        """Start tracker.py from another app directory with the sandbox's environment; wait for /api/health."""
        log = open(os.path.join(self.sb.root, "tracker-copy.log"), "w")
        self.addCleanup(log.close)
        p = subprocess.Popen([sys.executable, os.path.join(app, "tracker.py")], env=self.env(env, unset),
                             cwd=self.sb.root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        self.sb.procs.append(p)
        self.eventually(lambda: p.poll() is not None or self.health_ok())
        self.assertIsNone(p.poll(), "tracker exited early")
        return p

    def health_ok(self):
        try:
            return self.sb.get("/api/health")[0] == 200
        except OSError:
            return False

    def title_written_in(self, state_dir):
        return os.path.exists(os.path.join(state_dir, KEY, "title.txt"))

    def write_log_entry(self, directory, text):
        """One bullet in the work log's March 2026 file, on Monday 2026-03-02 at 15:00."""
        os.makedirs(directory, exist_ok=True)
        write_atomic(os.path.join(directory, "2026-03.md"),
                     "# Work log: March 2026\n\n## 2026-03-02 (Mon)\n- 15:00 \u00b7 Widgets: %s\n" % text)


# ---------------------------------------------------------------------------------------------------------------------
class Paths(StoreCase):
    def setUp(self):
        super().setUp()
        self.home_states = os.path.join(self.sb.home, ".agent-tracker", "states")
        self.home_worklog = os.path.join(self.sb.home, ".agent-tracker", "worklog")

    def title_in_dirs(self, dirs, app=None, env=None, unset=()):
        """Create the session dir in every given state dir, run `agent-state title`, return those that got a title."""
        for d in dirs:
            os.makedirs(os.path.join(d, KEY), exist_ok=True)
        if app is None:
            r = self.agent_state("title", KEY, "A task", env=env, unset=unset)
        else:
            r = self.run_in(app, "bin/agent-state", "title", KEY, "A task", env=env, unset=unset)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [d for d in dirs if self.title_written_in(d)]

    def test_state_dir_env_var_wins_over_local_json(self):
        """Rules: R-STO-01"""
        other = os.path.join(self.sb.root, "from-local")
        app = self.app_copy(local={"state_dir": other})
        got = self.title_in_dirs([self.sb.state, other, self.home_states], app=app)
        self.assertEqual(got, [self.sb.state])

    def test_state_dir_local_json_wins_over_the_default(self):
        """Rules: R-STO-01"""
        other = os.path.join(self.sb.root, "from-local")
        app = self.app_copy(local={"state_dir": other})
        got = self.title_in_dirs([other, self.home_states], app=app, unset=("AGENT_TRACKER_STATE_DIR",))
        self.assertEqual(got, [other])

    def test_state_dir_falls_back_to_the_home_tree(self):
        """Rules: R-STO-01"""
        got = self.title_in_dirs([self.home_states, self.sb.state], unset=("AGENT_TRACKER_STATE_DIR",))
        self.assertEqual(got, [self.home_states])

    def test_an_empty_state_dir_variable_counts_as_unset(self):
        """Rules: R-STO-01"""
        other = os.path.join(self.sb.root, "from-local")
        app = self.app_copy(local={"state_dir": other})
        got = self.title_in_dirs([other, self.home_states], app=app, env={"AGENT_TRACKER_STATE_DIR": ""})
        self.assertEqual(got, [other])

    def test_a_relative_path_stays_relative_to_the_working_directory(self):
        """Rules: R-STO-03"""
        rel = os.path.join(self.sb.root, "rel-states")  # tools run with the sandbox root as working directory
        got = self.title_in_dirs([rel], env={"AGENT_TRACKER_STATE_DIR": "rel-states"})
        self.assertEqual(got, [rel])

    def worklog_input(self, app=None, env=None, unset=()):
        if app is None:
            r = self.sb.run("bin/standup", "--show-input", env=env, unset=unset)
        else:
            r = self.run_in(app, "bin/standup", "--show-input", env=env, unset=unset)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_worklog_dir_env_var_wins_over_local_json(self):
        """Rules: R-STO-02"""
        other = os.path.join(self.sb.root, "wl-local")
        self.write_log_entry(self.sb.worklog, "from the env dir")
        self.write_log_entry(other, "from the local.json dir")
        self.write_log_entry(self.home_worklog, "from the home dir")
        out = self.worklog_input(app=self.app_copy(local={"worklog_dir": other}))
        self.assertIn("from the env dir", out)
        self.assertNotIn("local.json dir", out)
        self.assertNotIn("home dir", out)

    def test_worklog_dir_local_json_wins_over_the_default(self):
        """Rules: R-STO-02"""
        other = os.path.join(self.sb.root, "wl-local")
        self.write_log_entry(other, "from the local.json dir")
        self.write_log_entry(self.home_worklog, "from the home dir")
        out = self.worklog_input(app=self.app_copy(local={"worklog_dir": other}),
                                 unset=("AGENT_TRACKER_WORKLOG_DIR",))
        self.assertIn("from the local.json dir", out)
        self.assertNotIn("home dir", out)

    def test_worklog_dir_falls_back_to_the_home_tree(self):
        """Rules: R-STO-02"""
        self.write_log_entry(self.sb.worklog, "from the env dir")
        self.write_log_entry(self.home_worklog, "from the home dir")
        out = self.worklog_input(unset=("AGENT_TRACKER_WORKLOG_DIR",))
        self.assertIn("from the home dir", out)
        self.assertNotIn("env dir", out)

    def test_values_are_trimmed_and_a_leading_tilde_expands_to_home(self):
        """Rules: R-STO-03"""
        trimmed = os.path.join(self.sb.home, "trim", "states")
        got = self.title_in_dirs([trimmed], env={"AGENT_TRACKER_STATE_DIR": "  ~/trim/states \n"})
        self.assertEqual(got, [trimmed])
        wl = os.path.join(self.sb.home, "wl")
        self.write_log_entry(wl, "tilde worklog")
        app = self.app_copy(local={"worklog_dir": " ~/wl "})
        self.assertIn("tilde worklog", self.worklog_input(app=app, unset=("AGENT_TRACKER_WORKLOG_DIR",)))

    def test_a_bad_local_json_is_ignored(self):
        """Rules: R-STO-04"""
        bad = ["{nope", "", "[]", '"text"', "null", '{"state_dir": 5}', '{"state_dir": ["x"]}', '{"state_dir": null}',
               '{"state_dir": "   "}', '{"state_dir": ""}']
        app = self.app_copy()
        for text in bad:
            with self.subTest(local_json=text):
                shutil.rmtree(self.home_states, ignore_errors=True)
                write_atomic(os.path.join(app, "local.json"), text)
                got = self.title_in_dirs([self.home_states], app=app, unset=("AGENT_TRACKER_STATE_DIR",))
                self.assertEqual(got, [self.home_states])

    def test_local_json_is_read_from_the_app_root_only_and_through_symlinks(self):
        """Rules: R-STO-05"""
        other = os.path.join(self.sb.root, "from-local")
        misplaced = os.path.join(self.sb.root, "misplaced")
        app = self.app_copy()
        for where in (self.sb.root, os.path.join(app, "bin"), self.sb.home, self.sb.state):  # cwd, bin/, HOME, data dir
            write_atomic(os.path.join(where, "local.json"), json.dumps({"state_dir": misplaced}))
        got = self.title_in_dirs([misplaced, self.home_states], app=app, unset=("AGENT_TRACKER_STATE_DIR",))
        self.assertEqual(got, [self.home_states])
        shutil.rmtree(self.home_states)
        write_atomic(os.path.join(app, "local.json"), json.dumps({"state_dir": other}))
        link = os.path.join(self.sb.root, "app-link")
        os.symlink(app, link)
        got = self.title_in_dirs([other, self.home_states], app=link, unset=("AGENT_TRACKER_STATE_DIR",))
        self.assertEqual(got, [other])

    def test_agent_tracker_home_is_not_read_by_the_tracker_tools(self):
        """Rules: R-STO-06"""
        moved = os.path.join(self.sb.root, "moved-home")
        got = self.title_in_dirs([os.path.join(moved, "states"), self.home_states],
                                 env={"AGENT_TRACKER_HOME": moved}, unset=("AGENT_TRACKER_STATE_DIR",))
        self.assertEqual(got, [self.home_states])
        self.write_log_entry(os.path.join(moved, "worklog"), "from the moved tree")
        self.write_log_entry(self.home_worklog, "from the home tree")
        r = self.sb.run("bin/standup", "--show-input", env={"AGENT_TRACKER_HOME": moved},
                        unset=("AGENT_TRACKER_WORKLOG_DIR",))
        self.assertIn("from the home tree", r.stdout)
        self.assertNotIn("moved tree", r.stdout)


# ---------------------------------------------------------------------------------------------------------------------
class Health(StoreCase):
    def test_health_returns_exactly_ok_version_app_root_and_state_dir(self):
        """Rules: R-STO-07"""
        self.sb.start_tracker()
        status, raw = self.sb.get("/api/health")
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertEqual(sorted(body), ["app_root", "ok", "state_dir", "version"])
        self.assertIs(body["ok"], True)

    def test_version_is_the_trimmed_version_file_or_dev(self):
        """Rules: R-STO-08"""
        with open(os.path.join(IMPL, "VERSION"), encoding="utf-8") as f:
            self.sb.start_tracker()
            self.assertEqual(self.sb.get_json("/api/health")["version"], f.read().strip())
        self.sb.stop_tracker()
        cases = (("v1", " 9.8.7 \n", "9.8.7"), ("v2", False, "dev"), ("v3", "  \n", "dev"))
        for name, text, expected in cases:
            with self.subTest(version=text):
                app = self.app_copy(name=name, version=text)
                p = self.start_tracker_from(app)
                self.assertEqual(self.sb.get_json("/api/health")["version"], expected)
                p.terminate()
                p.wait(10)

    def test_app_root_is_the_real_path_of_the_app_and_state_dir_is_the_resolved_dir(self):
        """Rules: R-STO-09"""
        self.sb.start_tracker()
        health = self.sb.get_json("/api/health")
        self.assertEqual(health["app_root"], os.path.realpath(IMPL))
        self.assertEqual(health["state_dir"], self.sb.state)
        self.sb.stop_tracker()
        app = self.app_copy()
        link = os.path.join(self.sb.root, "via-link")
        os.symlink(app, link)
        states = os.path.join(self.sb.home, "tilde-states")
        os.makedirs(states)
        write_atomic(os.path.join(states, "config.json"), read_text(os.path.join(self.sb.state, "config.json")))
        p = self.start_tracker_from(link, env={"AGENT_TRACKER_STATE_DIR": "~/tilde-states"})
        health = self.sb.get_json("/api/health")
        self.assertEqual(health["app_root"], os.path.realpath(app))
        self.assertEqual(health["state_dir"], states)
        p.terminate()
        p.wait(10)


# ---------------------------------------------------------------------------------------------------------------------
class SessionDirs(StoreCase):
    def test_only_directories_named_like_session_keys_are_sessions(self):
        """Rules: R-STO-10"""
        self.sb.write_config({})
        live = {"state": "running"}
        self.hand_session("cc-listed", live)
        for name in ("xx-1", "cc-a b", "cc-a.b", "cc-", "random", "CC-upper", "pr-notasession"):
            self.hand_session(name, live)
        self.hand_session(os.path.join(".archive", "cc-archived"), live)
        write_atomic(os.path.join(self.sb.state, "cc-a-file"), "x")
        self.sb.start_tracker()
        self.assertEqual(self.keys(), ["cc-listed"])

    def test_hook_creates_facts_and_an_empty_private_lock_file(self):
        """Rules: R-STO-11"""
        self.start_session()
        names = sorted(os.listdir(self.session_dir()))
        self.assertEqual(names, [".lock", "facts.json"])
        lock = os.path.join(self.session_dir(), ".lock")
        self.assertEqual(os.path.getsize(lock), 0)
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)

    def test_hook_records_the_session_process_in_procs(self):
        """Rules: R-STO-12"""
        s = self.start_session()
        procs = os.path.join(self.sb.state, ".procs")
        self.assertEqual(os.listdir(procs), ["%d.json" % s.pid])
        self.assertEqual(read_json(os.path.join(procs, "%d.json" % s.pid), None),
                         {"pid_start": "Tue Mar  3 09:59:00 2026", "title_off": False})

    def test_tracker_json_holds_exactly_the_sixteen_model_keys(self):
        """Rules: R-STO-13"""
        self.start_session()
        self.sb.start_tracker()
        t = read_json(os.path.join(self.session_dir(), "tracker.json"), None)
        self.assertEqual(set(t), TRACKER_KEYS)
        self.assertEqual((t["priority"], t["lifecycle"], t["parked"], t["last_state"], t["reminders_sent"]),
                         ("medium", "active", False, "waiting", 0))
        self.assertEqual((t["first_seen"], t["waiting_since"], t["log_offset"]), (self.sb.now, self.sb.now, 0))

    def test_tracker_json_is_rewritten_only_when_its_content_changes(self):
        """Rules: R-STO-14"""
        self.start_session()
        self.sb.start_tracker()
        path = os.path.join(self.session_dir(), "tracker.json")
        before = os.stat(path)
        self.sb.wait_polls(3)
        after = os.stat(path)
        self.assertEqual((before.st_mtime_ns, before.st_ino), (after.st_mtime_ns, after.st_ino))
        compact = json.dumps(read_json(path, {}), separators=(",", ":"))  # same content, another layout
        write_atomic(path, compact)
        self.sb.wait_polls(3)
        self.assertEqual(read_text(path), compact)
        self.assertEqual(self.sb.post("/api/session/%s/priority" % KEY, {"priority": "low"}), (200, {"ok": True}))
        self.assertEqual(read_json(path, {})["priority"], "low")
        self.assertNotEqual(read_text(path), compact)

    def test_tracker_json_is_read_at_startup_only(self):
        """Rules: R-STO-81"""
        self.hand_session("cc-early", {"state": "waiting"}, {"priority": "high"})
        self.sb.start_tracker()
        self.assertEqual(self.row("cc-early")["priority"], "high")
        path = os.path.join(self.session_dir("cc-early"), "tracker.json")
        edited = read_json(path, {})
        edited["priority"] = "low"
        write_atomic(path, json.dumps(edited))  # an edit while the tracker runs
        self.eventually(lambda: self.tracker_json("cc-early").get("priority") == "high")  # put back
        self.assertEqual(self.row("cc-early")["priority"], "high")
        self.hand_session("cc-late", {"state": "waiting"}, {"priority": "high", "parked": True, "first_seen": 5.0})
        late = self.eventually(lambda: self.row("cc-late"))
        self.assertEqual((late["priority"], late["parked"]), ("medium", False))
        self.eventually(lambda: self.tracker_json("cc-late").get("priority") == "medium")
        saved = self.tracker_json("cc-late")
        self.assertEqual((saved["parked"], saved["first_seen"]), (False, self.sb.now))

    def test_a_pr_folder_first_seen_after_startup_starts_from_the_defaults(self):
        """Rules: R-STO-81"""
        self.sb.write_config({"pr_watch": True, "gh_poll_seconds": 30})
        self.gh_answer()  # gh answers, with no PRs
        self.sb.start_tracker()
        self.hand_pr("pr-testorg-widgets-12", "testorg/widgets", 12, review="approved")
        self.gh_answer(("testorg/widgets", 12, "CHANGES_REQUESTED"))
        self.sb.advance(31)
        row = self.eventually(lambda: next(iter(self.snapshot()["prs"]), None))
        self.assertEqual((row["number"], row["review"]), (12, "changes"))
        path = os.path.join(self.sb.state, "pr-testorg-widgets-12", "tracker.json")
        self.eventually(lambda: read_json(path, {}).get("first_seen") == self.sb.now)  # not the file's 1.0
        self.assertEqual(read_json(path, {})["last"]["review"], "changes")

    def test_each_agent_state_command_writes_its_named_file_in_the_session_dir(self):
        """Rules: R-STO-15"""
        self.start_session()
        runs = [("title", ["A task"], "title.txt"), ("summary", ["Short summary."], "summary.txt"),
                ("log", ["Did a thing."], "log.jsonl"), ("done", [], "done.json"),
                ("release-note", ["ECHO-123", "Widgets now retry."], "release-notes.json")]
        for cmd, extra, name in runs:
            r = self.agent_state(cmd, KEY, *extra)
            self.assertEqual((r.returncode, r.stderr), (0, ""), cmd)
            self.assertTrue(os.path.isfile(os.path.join(self.session_dir(), name)), name)
        r = self.agent_state("record", KEY, "-", stdin=RECORD)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        d = self.session_dir()
        self.assertEqual(read_text(os.path.join(d, "title.txt")), "A task\n")
        self.assertEqual(read_text(os.path.join(d, "summary.txt")), "Short summary.\n")
        self.assertEqual(read_text(os.path.join(d, "record.md")), RECORD)
        notes = read_json(os.path.join(d, "release-notes.json"), None)
        self.assertEqual(list(notes), ["ECHO-123"])
        self.assertEqual(sorted(notes["ECHO-123"]), ["epoch", "text", "written_at"])
        self.assertEqual((notes["ECHO-123"]["text"], notes["ECHO-123"]["epoch"], notes["ECHO-123"]["written_at"]),
                         ("Widgets now retry.", self.sb.now, "2026-03-03T10:00:00+00:00"))

    def test_a_title_is_stripped_collapsed_and_cut_to_eighty_characters(self):
        """Rules: R-STO-15"""
        self.start_session()
        cases = [("  A   spaced\n\t title  ", "A spaced title"), ("ab " * 50, "ab " * 26 + "ab"),
                 ("a" * 79 + " bcd", "a" * 79), ("x" * 600, "x" * 80)]
        for text, expected in cases:
            with self.subTest(title=text[:20]):
                self.assertEqual(self.agent_state("title", KEY, text).returncode, 0)
                self.assertEqual(read_text(os.path.join(self.session_dir(), "title.txt")), expected + "\n")

    def test_summary_and_log_text_are_stripped_then_cut_to_500_characters_keeping_inner_spaces(self):
        """Rules: R-STO-15, R-STO-17"""
        self.start_session()
        d = self.session_dir()
        self.assertEqual(self.agent_state("summary", KEY, "  a  b\n c  ").returncode, 0)
        self.assertEqual(read_text(os.path.join(d, "summary.txt")), "a  b\n c\n")
        long_text = "  " + "q" * 499 + " tail"  # stripped first, then cut: the cut keeps a trailing space
        self.assertEqual(self.agent_state("summary", KEY, long_text).returncode, 0)
        self.assertEqual(read_text(os.path.join(d, "summary.txt")), "q" * 499 + " \n")
        self.assertEqual(self.agent_state("log", KEY, long_text).returncode, 0)
        self.assertEqual(self.agent_state("log", KEY, "z" * 600).returncode, 0)
        lines = [json.loads(l) for l in read_text(os.path.join(d, "log.jsonl")).splitlines()]
        self.assertEqual([l["text"] for l in lines], ["q" * 499 + " ", "z" * 500])

    def test_a_record_with_crlf_line_ends_is_saved_with_lf_only(self):
        """Rules: R-STO-15"""
        self.start_session()
        r = self.agent_state("record", KEY, "\n  " + RECORD.replace("\n", "\r\n") + "\n\n")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(read_text(os.path.join(self.session_dir(), "record.md")), RECORD)

    def test_done_json_has_ts_epoch_and_by(self):
        """Rules: R-STO-16"""
        self.start_session()
        self.assertEqual(self.agent_state("done", KEY).returncode, 0)
        with open(os.path.join(self.session_dir(), "done.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), '{\n  "by": "agent",\n  "epoch": 1772532000.0,\n  "ts": "2026-03-03T10:00:00+00:00"\n}\n')

    def test_log_jsonl_gets_one_json_line_per_call_appended_in_place(self):
        """Rules: R-STO-17"""
        self.start_session()
        path = os.path.join(self.session_dir(), "log.jsonl")
        self.assertEqual(self.agent_state("log", KEY, "Fixed the caf\u00e9 menu.").returncode, 0)
        with open(path, "rb") as held:
            first = held.read()
            self.sb.advance(60)
            self.assertEqual(self.agent_state("log", KEY, "  Second line.  ").returncode, 0)
            self.assertEqual(held.read().decode("utf-8"),
                             '{"ts": "2026-03-03T10:01:00+00:00", "text": "Second line."}\n')
        self.assertEqual(first.decode("utf-8"),
                         '{"ts": "2026-03-03T10:00:00+00:00", "text": "Fixed the caf\u00e9 menu."}\n')

    def test_json_files_are_two_space_indented_with_sorted_keys_and_a_trailing_newline(self):
        """Rules: R-STO-18"""
        self.start_session(prompt="Fix the widget")
        self.agent_state("done", KEY)
        self.sb.start_tracker()
        for name in ("facts.json", "tracker.json", "done.json"):
            with open(os.path.join(self.session_dir(), name), encoding="utf-8") as f:
                text = f.read()
            self.assertEqual(text, json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n", name)

    def test_json_files_escape_non_ascii_characters(self):
        """Rules: R-STO-19"""
        self.start_session(prompt="Fix the caf\u00e9 menu")
        with open(os.path.join(self.session_dir(), "facts.json"), "rb") as f:
            raw = f.read()
        self.assertIn(b'"prompt": "Fix the caf\\u00e9 menu"', raw)
        self.assertNotIn("\u00e9".encode("utf-8"), raw)

    def finished_session(self, cfg=None):
        s = self.start_session(cfg, prompt="Fix the widget")
        self.sb.start_tracker()
        self.assertEqual(self.sb.post("/api/session/%s/done" % KEY), (200, {"ok": True}))
        return s

    def test_an_expired_done_session_moves_to_archive_under_its_key(self):
        """Rules: R-STO-20"""
        self.finished_session()
        self.assertEqual(self.row()["section"], "done")
        self.sb.advance(25 * 3600)
        self.eventually(lambda: self.row() is None)
        self.assertEqual(sorted(os.listdir(self.sb.state)), [".archive", ".procs", "config.json"])
        archived = os.path.join(self.sb.state, ".archive", KEY)
        self.assertEqual(sorted(os.listdir(archived)), [".lock", "facts.json", "tracker.json"])
        self.assertEqual(self.sb.post("/api/session/%s/park" % KEY), (404, {"error": "no such session"}))  # R-STO-26

    def test_archiving_a_key_that_is_already_archived_adds_a_millisecond_suffix(self):
        """Rules: R-STO-20, R-STO-21"""
        s = self.finished_session()
        self.sb.advance(25 * 3600)
        self.eventually(lambda: self.row() is None)
        s.hook(ev("SessionStart", source="startup", cwd=self.sb.root))
        s.hook(ev("UserPromptSubmit", prompt="Second run"))
        self.eventually(lambda: (self.row() or {}).get("title") == "Second run")
        self.assertEqual(self.sb.post("/api/session/%s/done" % KEY), (200, {"ok": True}))
        self.sb.advance(25 * 3600)
        self.eventually(lambda: self.row() is None)
        archive = sorted(os.listdir(os.path.join(self.sb.state, ".archive")))
        self.assertEqual(len(archive), 2, archive)
        self.assertEqual(archive[0], KEY)
        match = re.fullmatch(re.escape(KEY) + r"\.(\d+)", archive[1])
        self.assertIsNotNone(match, archive)
        self.assertLess(abs(int(match.group(1)) - time.time() * 1000), 120000)  # real clock, not the fake one
        with open(os.path.join(self.sb.state, ".archive", archive[1], "facts.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["prompt"], "Second run")

    def worklog_text(self):
        try:
            with open(os.path.join(self.sb.worklog, "2026-03.md"), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def test_a_trailing_partial_log_line_waits_for_its_newline_and_the_offset_tracks_consumed_bytes(self):
        """Rules: R-STO-22"""
        self.start_session()
        self.agent_state("title", KEY, "A task")
        self.sb.start_tracker()
        path = os.path.join(self.session_dir(), "log.jsonl")
        head = '{"ts": "2026-03-03T10:00:00+00:00", "text": "par'
        with open(path, "w", encoding="utf-8") as f:
            f.write(head)
        self.sb.wait_polls(2)
        self.assertEqual(self.worklog_text(), "")
        self.assertEqual(self.tracker_json()["log_offset"], 0)
        with open(path, "a", encoding="utf-8") as f:
            f.write('tial"}\n')
        self.eventually(lambda: "- 10:00 \u00b7 A task: partial" in self.worklog_text())
        size = os.path.getsize(path)
        self.eventually(lambda: read_json(os.path.join(self.session_dir(), "tracker.json"), {}).get("log_offset") == size)

    def test_log_lines_that_are_not_usable_entries_are_skipped_but_consumed(self):
        """Rules: R-STO-23"""
        self.start_session()
        self.agent_state("title", KEY, "A task")
        self.sb.start_tracker()
        path = os.path.join(self.session_dir(), "log.jsonl")
        lines = ["this is not json", '{"ts": "2026-03-03T10:00:00+00:00"}', '{"text": "no stamp"}',
                 '{"ts": "yesterday", "text": "bad stamp"}', "", "[1, 2]", '"just a string"', "5", "null",
                 '{"ts": 5, "text": "number stamp"}', '{"ts": null, "text": "null stamp"}',
                 '{"ts": "2026-03-03T10:00:00+00:00", "text": null}',
                 '{"ts": "2026-03-03T10:00:00+00:00", "text": 5}',
                 '{"ts": "2026-03-03T10:00:00+00:00", "text": "Good line"}']
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self.eventually(lambda: "Good line" in self.worklog_text())
        body = self.worklog_text()
        for skipped in ("not json", "no stamp", "bad stamp", "number stamp", "null stamp"):
            self.assertNotIn(skipped, body)
        self.assertEqual(body.count("A task:"), 3)  # the null text is written as None and 5 as 5
        self.assertIn("A task: None", body)
        self.assertIn("A task: 5\n", body)
        size = os.path.getsize(path)
        self.eventually(lambda: read_json(os.path.join(self.session_dir(), "tracker.json"), {}).get("log_offset") == size)

    def test_a_log_file_replaced_by_a_shorter_one_is_not_read_until_it_outgrows_the_offset(self):
        """Rules: R-STO-93
        Quirk: R-STO-93"""
        self.start_session()
        self.agent_state("title", KEY, "A task")
        self.sb.start_tracker()
        path = os.path.join(self.session_dir(), "log.jsonl")
        first = '{"ts": "2026-03-03T10:00:00+00:00", "text": "First entry %s"}\n' % ("x" * 100)
        write_atomic(path, first)
        offset = len(first.encode("utf-8"))
        self.eventually(lambda: self.tracker_json().get("log_offset") == offset)
        short = '{"ts": "2026-03-03T10:00:00+00:00", "text": "Short entry"}\n'
        self.assertLess(len(short), offset)
        write_atomic(path, short)
        self.sb.wait_polls(2)
        self.assertNotIn("Short entry", self.worklog_text())
        self.assertEqual(self.tracker_json()["log_offset"], offset)
        padding = "p" * offset + "\n"  # the offset now falls inside this line
        late = '{"ts": "2026-03-03T10:00:00+00:00", "text": "Late entry"}\n'
        write_atomic(path, short + padding + late)
        self.eventually(lambda: "Late entry" in self.worklog_text())
        self.assertNotIn("Short entry", self.worklog_text())

    def test_log_bytes_that_are_not_utf8_are_read_as_replacement_characters(self):
        """Rules: R-STO-93"""
        self.start_session()
        self.agent_state("title", KEY, "A task")
        self.sb.start_tracker()
        with open(os.path.join(self.session_dir(), "log.jsonl"), "wb") as f:
            f.write(b'{"ts": "2026-03-03T10:00:00+00:00", "text": "caf\xe9 menu"}\n')
        self.eventually(lambda: "A task: caf\ufffd menu" in self.worklog_text())

    def test_a_session_dir_holds_only_the_named_files(self):
        """Rules: R-STO-24"""
        self.start_session(prompt="Fix the widget")
        for cmd, extra in (("title", ["A task"]), ("summary", ["Short summary."]), ("log", ["Did a thing."]),
                           ("release-note", ["ECHO-123", "Widgets now retry."]), ("done", [])):
            self.assertEqual(self.agent_state(cmd, KEY, *extra).returncode, 0)
        self.assertEqual(self.agent_state("record", KEY, "-", stdin=RECORD).returncode, 0)
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(sorted(os.listdir(self.session_dir())),
                         [".lock", "done.json", "facts.json", "log.jsonl", "record.md", "release-notes.json",
                          "summary.txt", "title.txt", "tracker.json"])
        self.assertEqual(sorted(os.listdir(self.sb.state)), [".procs", KEY, "config.json", "release-notes.json"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.sb.state, ".procs"))), [str(self.sb.procs[0].pid) + ".json"])
        leftovers = [n for _, _, names in os.walk(self.sb.worklog) for n in names if n.startswith(".")]
        self.assertEqual(leftovers, [])


# ---------------------------------------------------------------------------------------------------------------------
class AgentStateOutput(StoreCase):
    def test_each_command_prints_one_result_line_and_a_bad_call_prints_the_usage(self):
        """Rules: R-STO-82"""
        self.start_session()
        ok = [(("title", KEY, "A task"), "title saved"), (("summary", KEY, "Short."), "summary saved"),
              (("log", KEY, "Did a thing."), "logged"), (("done", KEY), "marked %s done" % KEY),
              (("release-note", KEY, "ECHO-123", "Widgets now retry."), "release note saved for ECHO-123"),
              (("record", KEY, RECORD), "record saved")]
        for args, line in ok:
            with self.subTest(args=args[0]):
                r = self.agent_state(*args)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, line + "\n", ""))
        r = self.agent_state("record", KEY, "-", stdin=RECORD)
        self.assertEqual((r.returncode, r.stdout), (0, "record saved\n"))
        usage = [(), ("frobnicate", KEY), ("title",), ("title", KEY), ("title", KEY, "   "), ("summary", KEY, ""),
                 ("log", KEY), ("record", KEY), ("release-note", KEY, "ECHO-123"),
                 ("release-note", KEY, "ECHO-123", "one", "two"), ("frobnicate", "not a key")]
        for args in usage:
            with self.subTest(usage=args):
                r = self.agent_state(*args)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", USAGE))
        r = self.agent_state("title", "not a key")  # the key checks come before the text checks
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertTrue(r.stderr.startswith("bad key "), r.stderr)


class TimeZone(StoreCase):
    def setUp(self):
        super().setUp()
        self.sb.tz = "America/New_York"

    def test_agent_state_stamps_are_local_times_with_the_zone_offset(self):
        """Rules: R-STO-83"""
        self.start_session()
        self.assertEqual(self.agent_state("log", KEY, "Did a thing.").returncode, 0)
        self.assertEqual(self.agent_state("done", KEY).returncode, 0)
        self.assertEqual(self.agent_state("release-note", KEY, "ECHO-123", "Widgets now retry.").returncode, 0)
        d = self.session_dir()
        self.assertEqual(json.loads(read_text(os.path.join(d, "log.jsonl")))["ts"], "2026-03-03T05:00:00-05:00")
        done = read_json(os.path.join(d, "done.json"), {})
        self.assertEqual((done["ts"], done["epoch"]), ("2026-03-03T05:00:00-05:00", DEFAULT_NOW))
        notes = read_json(os.path.join(d, "release-notes.json"), {})
        self.assertEqual(notes["ECHO-123"]["written_at"], "2026-03-03T05:00:00-05:00")
        self.sb.set_now(utc(2026, 7, 1, 12, 0))  # daylight saving time
        self.assertEqual(self.agent_state("log", KEY, "Later.").returncode, 0)
        self.assertEqual(json.loads(read_text(os.path.join(d, "log.jsonl")).splitlines()[-1])["ts"],
                         "2026-07-01T08:00:00-04:00")

    def test_the_tracker_reads_an_offsetless_stamp_as_local_time_and_logs_work_in_local_time(self):
        """Rules: R-STO-83, R-STO-23"""
        self.start_session()
        self.agent_state("title", KEY, "A task")
        self.sb.start_tracker()
        stamps = [("2026-03-03T10:00:00", "Naive stamp"), ("2026-03-03T15:30:00+00:00", "Utc stamp"),
                  ("2026-03-04T00:15:00+09:00", "Tokyo stamp"), ("2026-03-04T02:30:00+00:00", "Evening stamp"),
                  ("2026-03-03", "Date only")]
        with open(os.path.join(self.session_dir(), "log.jsonl"), "w", encoding="utf-8") as f:
            for ts, text in stamps:
                f.write(json.dumps({"ts": ts, "text": text}) + "\n")
        self.eventually(lambda: "Date only" in self.worklog_text())
        body = self.worklog_text()
        for clock, text in (("10:00", "Naive stamp"), ("10:30", "Utc stamp"), ("10:15", "Tokyo stamp"),
                            ("21:30", "Evening stamp"), ("00:00", "Date only")):
            self.assertIn("- %s \u00b7 A task: %s\n" % (clock, text), body)
        self.assertEqual(body.count("## 2026-03-03 (Tue)"), 1)
        self.assertNotIn("## 2026-03-04", body)

    def worklog_text(self):
        try:
            return read_text(os.path.join(self.sb.worklog, "2026-03.md"))
        except OSError:
            return ""

    def test_tracker_log_lines_start_with_the_local_time(self):
        """Rules: R-STO-83"""
        try:
            from zoneinfo import ZoneInfo
            local = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        except Exception as e:  # no time zone database on this machine
            self.skipTest("no zoneinfo: %s" % e)
        self.sb.start_tracker()
        stamp = self.sb.tracker_log().splitlines()[0].split(" ", 1)[0]
        self.assertLess(abs((datetime.fromisoformat(stamp) - local).total_seconds()), 60)
        self.assertNotRegex(stamp, r"[+-]\d\d:\d\d$|Z$")


class Permissions(StoreCase):
    def mode(self, *parts):
        return stat.S_IMODE(os.stat(os.path.join(self.sb.state, *parts)).st_mode)

    def test_replaced_files_are_private_and_log_jsonl_follows_the_umask(self):
        """Rules: R-STO-84"""
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        s = self.start_session(prompt="Fix the widget")
        for cmd, extra in (("title", ["A task"]), ("summary", ["Short."]), ("log", ["Did a thing."]), ("done", []),
                           ("release-note", ["ECHO-123", "Widgets now retry."])):
            self.assertEqual(self.agent_state(cmd, KEY, *extra).returncode, 0)
        self.assertEqual(self.agent_state("record", KEY, RECORD).returncode, 0)
        self.sb.start_tracker()
        for name in ("title.txt", "summary.txt", "done.json", "record.md", "release-notes.json", "facts.json",
                     "tracker.json"):
            self.assertEqual(self.mode(KEY, name), 0o600, name)
        self.assertEqual(self.mode(".procs", "%d.json" % s.pid), 0o600)
        self.assertEqual(self.mode(KEY, "log.jsonl"), 0o644)
        self.agent_state("log", KEY, "Again.")
        self.assertEqual(self.mode(KEY, "log.jsonl"), 0o644)  # appending keeps the mode
        os.umask(0o077)
        os.makedirs(os.path.join(self.sb.state, "cc-second"))
        self.assertEqual(self.agent_state("log", "cc-second", "Did a thing.").returncode, 0)
        self.assertEqual(self.mode("cc-second", "log.jsonl"), 0o600)


class HookRecords(StoreCase):
    SID2 = "1c0d2f4e-1111-2222-3333-444455556666"

    def procs(self):
        d = os.path.join(self.sb.state, ".procs")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def start_event(self, sid=SID, **kw):
        return {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup", "cwd": self.sb.root, **kw}

    def test_a_procs_record_needs_a_start_time_and_an_event_other_than_session_end(self):
        """Rules: R-STO-85"""
        s = self.sb.session_proc()
        s.hook(ev("SessionEnd"))
        self.assertEqual(self.procs(), [])
        blind = self.sb.session_proc()
        table = read_json(os.path.join(self.sb.test, "fakes", "ps.json"), {})
        del table[str(blind.pid)]  # ps no longer knows this process: it prints nothing
        write_atomic(os.path.join(self.sb.test, "fakes", "ps.json"), json.dumps(table))
        blind.hook(self.start_event(self.SID2))
        self.assertEqual(self.procs(), [])
        facts = read_json(os.path.join(self.sb.state, "cc-" + self.SID2, "facts.json"), {})
        self.assertEqual((facts["pid"], facts["pid_start"], facts["title_off"]), (blind.pid, "", False))
        s.hook(self.start_event())
        self.assertEqual(self.procs(), ["%d.json" % s.pid])

    def test_a_record_with_the_same_start_time_is_kept_as_is_and_another_is_replaced(self):
        """Rules: R-STO-85"""
        s = self.sb.session_proc()
        procs = os.path.join(self.sb.state, ".procs")
        record = os.path.join(procs, "%d.json" % s.pid)
        os.makedirs(procs)
        write_atomic(record, json.dumps({"pid_start": "Tue Mar  3 09:59:00 2026", "title_off": True}))
        before = os.stat(record)
        s.hook(self.start_event())
        self.assertEqual(read_json(os.path.join(self.session_dir(), "facts.json"), {})["title_off"], True)
        after = os.stat(record)
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        write_atomic(record, json.dumps({"pid_start": "Mon Mar  2 08:00:00 2026", "title_off": True}))  # pid reused
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        self.assertEqual(read_json(record, {}), {"pid_start": "Tue Mar  3 09:59:00 2026", "title_off": False})
        self.assertEqual(read_json(os.path.join(self.session_dir(), "facts.json"), {})["title_off"], False)

    def test_title_off_needs_the_variable_and_a_young_process(self):
        """Rules: R-STO-85"""
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        cases = [("young, variable set", "00:10", env, True), ("old, variable set", "10:00", env, False),
                 ("young, variable not 1", "00:10", {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "yes"}, False),
                 ("young, no variable", "00:10", None, False)]
        for i, (label, etime, hook_env, expected) in enumerate(cases):
            with self.subTest(label):
                s = self.sb.session_proc()
                self.sb.ps(s.pid, etime=etime)
                sid = "5a5a5a5a-0000-0000-0000-00000000000%d" % i
                s.hook(self.start_event(sid), env=hook_env)
                record = read_json(os.path.join(self.sb.state, ".procs", "%d.json" % s.pid), {})
                self.assertEqual(record["title_off"], expected)
                self.assertEqual(read_json(os.path.join(self.sb.state, "cc-" + sid, "facts.json"), {})["title_off"],
                                 expected)

    def test_session_start_deletes_records_of_dead_processes_and_nothing_else(self):
        """Rules: R-STO-86"""
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        procs = os.path.join(self.sb.state, ".procs")
        os.makedirs(procs)
        for name in ("%d.json" % gone.pid, "%d.json" % os.getpid(), "notes.txt", "abc.json", "%d.txt" % gone.pid):
            write_atomic(os.path.join(procs, name), "{}")
        s = self.sb.session_proc()
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        self.assertEqual(len(self.procs()), 6, self.procs())  # only SessionStart prunes
        s.hook(self.start_event())
        self.assertEqual(self.procs(), sorted(["%d.json" % os.getpid(), "notes.txt", "abc.json",
                                               "%d.txt" % gone.pid, "%d.json" % s.pid]))

    def test_agent_tracker_ignore_makes_the_hook_ignore_every_event(self):
        """Rules: R-STO-87"""
        s = self.sb.session_proc()
        for value in ("1",):
            self.assertEqual(s.hook(self.start_event(), env={"AGENT_TRACKER_IGNORE": value}), "")
            s.hook(ev("UserPromptSubmit", prompt="Hi"), env={"AGENT_TRACKER_IGNORE": value})
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])
        for value in ("0", "true", ""):  # only exactly 1 counts
            with self.subTest(value=value):
                out = s.hook(self.start_event(), env={"AGENT_TRACKER_IGNORE": value})
                self.assertIn(KEY, out)
                shutil.rmtree(self.session_dir())

    def test_the_hook_caps_prompt_and_needs_and_always_exits_zero_without_output(self):
        """Rules: R-STO-88"""
        s = self.sb.session_proc()
        s.hook(self.start_event())
        s.hook(ev("UserPromptSubmit", prompt="p" * 5000))
        s.hook(ev("Stop", last_assistant_message="n" * 700))
        facts = read_json(os.path.join(self.session_dir(), "facts.json"), {})
        self.assertEqual((len(facts["prompt"]), len(facts["needs"])), (4096, 600))
        not_a_file = os.path.join(self.sb.root, "plain-file")
        write_atomic(not_a_file, "x")
        for stdin, env in (("{nope", None), ("", None), ("[]", None), ("null", None),
                           (json.dumps(ev("NoSuchEvent")), None), (json.dumps(self.start_event()),
                                                                   {"AGENT_TRACKER_STATE_DIR": not_a_file})):
            with self.subTest(stdin=stdin[:20], env=env):
                r = self.sb.run("bin/cc-hook", stdin=stdin, env=env)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


# ---------------------------------------------------------------------------------------------------------------------
class Keys(StoreCase):
    def test_session_key_syntax_decides_between_bad_key_and_no_such_session(self):
        """Rules: R-STO-26
        Quirk: R-STO-26"""
        self.sb.start_tracker()
        for key in ("cc-abc123", "oc-ses_e338247f6ffeYsdNx45MZ8JEc7", "cc-a-b_c", "cc-0", "cc-abc%0A"):
            with self.subTest(valid=key):
                self.assertEqual(self.sb.post("/api/session/%s/park" % key), (404, {"error": "no such session"}))
        for key in ("xx-1", "cc-", "oc-", "cc-a.b", "cc-a%20b", "pr-x", "CC-abc", "cc", "cc-%C3%A9"):
            with self.subTest(invalid=key):
                self.assertEqual(self.sb.post("/api/session/%s/park" % key), (400, {"error": "bad session key"}))

    def test_pr_key_syntax_decides_between_bad_pr_key_and_no_such_pr(self):
        """Rules: R-STO-27
        Quirk: R-STO-27"""
        self.sb.start_tracker()
        for key in ("pr-testorg-widgets-12", "pr-a.b_c-1", "pr-1", "pr-a.b", "pr-a%0A"):
            with self.subTest(valid=key):
                self.assertEqual(self.sb.post("/api/pr/%s/dismiss" % key, {"dimension": "ci"}),
                                 (404, {"error": "no such PR"}))
        for key in ("pr-", "pr-a..b", "pr-a%20b", "cc-1", "xx", "PR-1", "pr-a%2Fb"):
            with self.subTest(invalid=key):
                self.assertEqual(self.sb.post("/api/pr/%s/dismiss" % key, {"dimension": "ci"}),
                                 (400, {"error": "bad PR key"}))

    def test_agent_state_refuses_bad_and_unknown_keys_without_creating_anything(self):
        """Rules: R-STO-28"""
        for key in ("xx-1", "cc-", "pr-testorg-widgets-1", "cc-a b", "cc-a.b"):
            with self.subTest(key=key):
                r = self.agent_state("log", key, "Did a thing.")
                self.assertEqual((r.returncode, r.stdout), (2, ""))
                self.assertEqual(r.stderr, "bad key '%s': expected cc-<id> or oc-<id>\n" % key)
        r = self.agent_state("log", "cc-it's", "Did a thing.")  # a key with a single quote is shown in double quotes
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertEqual(r.stderr, 'bad key "cc-it\'s": expected cc-<id> or oc-<id>\n')
        for key in ("cc-missing", "cc-missing\n"):  # a trailing newline is still a well-formed key
            r = self.agent_state("log", key, "Did a thing.")
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertEqual(r.stderr, "unknown session key %s (no tracker state yet)\n" % key)
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])

    def test_a_folder_created_after_the_last_poll_still_answers_no_such_session_or_pr(self):
        """Rules: R-STO-26, R-STO-27"""
        self.sb.write_config({"poll_seconds": 60})
        self.sb.start_tracker()
        self.hand_session("cc-late", {"state": "waiting"})
        self.hand_session("pr-testorg-widgets-9")
        self.assertEqual(self.sb.post("/api/session/cc-late/park"), (404, {"error": "no such session"}))
        self.assertEqual(self.sb.post("/api/pr/pr-testorg-widgets-9/dismiss", {"dimension": "ci"}),
                         (404, {"error": "no such PR"}))

    def test_host_header_and_origin_checks_come_before_the_key_check(self):
        """Rules: R-STO-91"""
        self.sb.start_tracker()
        port = self.sb.port
        ok = {"X-Agent-Tracker": "1"}
        for path in ("/api/session/xx-1/park", "/api/pr/xx-1/dismiss"):
            bad_key = (400, {"error": "bad session key" if "session" in path else "bad PR key"})
            with self.subTest(path=path):
                self.assertEqual(self.raw_post(path, {}), (403, {"error": "missing X-Agent-Tracker header"}))
                self.assertEqual(self.raw_post(path, {"X-Agent-Tracker": "0"}),
                                 (403, {"error": "missing X-Agent-Tracker header"}))
                self.assertEqual(self.raw_post(path, dict(ok, Host="evil.test")), (403, {"error": "bad host"}))
                self.assertEqual(self.raw_post(path, {"Host": "evil.test"}), (403, {"error": "bad host"}))
                self.assertEqual(self.raw_post(path, dict(ok, Origin="http://evil.test")),
                                 (403, {"error": "foreign origin"}))
                self.assertEqual(self.raw_post(path, dict(ok, Origin="http://127.0.0.1:%d" % port)), bad_key)
                self.assertEqual(self.raw_post(path, dict(ok, Host="localhost:%d" % port)), bad_key)
                self.assertEqual(self.raw_post(path, ok), bad_key)

    def test_a_pr_folder_is_named_from_the_repository_and_number_with_unsafe_characters_replaced(self):
        """Rules: R-STO-92"""
        self.gh_answer(("testorg/widgets", 12, None), ("testorg/wid..gets", 5, None), ("test org/we ird", 7, None),
                       ("a/b...c", 8, None))
        self.sb.write_config({"pr_watch": True})
        self.sb.start_tracker()
        expected = ["pr-a-b.c-8", "pr-test_org-we_ird-7", "pr-testorg-wid.gets-5", "pr-testorg-widgets-12"]
        self.assertEqual(sorted(r["key"] for r in self.snapshot()["prs"]), expected)
        self.eventually(lambda: sorted(n for n in os.listdir(self.sb.state) if n.startswith("pr-")) == expected)

    def test_hook_ignores_a_session_id_that_would_make_an_invalid_key(self):
        """Rules: R-STO-29"""
        s = self.sb.session_proc()
        for sid in ("bad id", "../evil", "a.b", ""):
            with self.subTest(session_id=sid):
                out = s.hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup",
                              "cwd": self.sb.root})
                self.assertEqual(out, "")
        self.assertEqual(sorted(os.listdir(self.sb.state)), ["config.json"])
        out = s.hook(ev("SessionStart", source="startup", cwd=self.sb.root))
        self.assertIn(KEY, out)


# ---------------------------------------------------------------------------------------------------------------------
class AtomicWrites(StoreCase):
    def test_a_rewritten_file_is_replaced_whole_so_an_open_reader_keeps_the_old_content(self):
        """Rules: R-STO-30"""
        s = self.start_session()
        d = self.session_dir()
        self.assertEqual(self.agent_state("summary", KEY, "first summary").returncode, 0)
        self.assertEqual(self.agent_state("done", KEY).returncode, 0)
        self.sb.start_tracker()
        held = {}
        for name in ("summary.txt", "done.json", "tracker.json", "facts.json"):
            held[name] = open(os.path.join(d, name), "rb")
            self.addCleanup(held[name].close)
        before = {n: os.stat(os.path.join(d, n)).st_ino for n in held}
        self.sb.advance(60)
        self.assertEqual(self.agent_state("summary", KEY, "second summary " + "x" * 400).returncode, 0)
        self.assertEqual(self.agent_state("done", KEY).returncode, 0)
        self.assertEqual(self.sb.post("/api/session/%s/priority" % KEY, {"priority": "high"}), (200, {"ok": True}))
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        self.assertEqual(held["summary.txt"].read(), b"first summary\n")
        self.assertIn(b'"epoch": 1772532000.0', held["done.json"].read())
        self.assertIn(b'"priority": "medium"', held["tracker.json"].read())
        self.assertIn(b'"state": "waiting"', held["facts.json"].read())
        for name in held:
            self.assertNotEqual(os.stat(os.path.join(d, name)).st_ino, before[name], name)
        with open(os.path.join(d, "summary.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "second summary " + "x" * 400 + "\n")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores directory permissions")
    def test_a_write_that_fails_leaves_the_old_content_and_no_temporary_file(self):
        """Rules: R-STO-31"""
        self.start_session()
        d = self.session_dir()
        self.assertEqual(self.agent_state("title", KEY, "Old title").returncode, 0)
        listing = sorted(os.listdir(d))
        os.chmod(d, 0o555)
        self.addCleanup(os.chmod, d, 0o755)
        r = self.agent_state("title", KEY, "New title")
        self.assertNotEqual(r.returncode, 0)
        os.chmod(d, 0o755)
        with open(os.path.join(d, "title.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "Old title\n")
        self.assertEqual(sorted(os.listdir(d)), listing)


# ---------------------------------------------------------------------------------------------------------------------
class Model(StoreCase):
    def test_a_facts_file_with_missing_keys_takes_defaults_and_unknown_keys_are_ignored(self):
        """Rules: R-STO-32"""
        self.sb.write_config({})
        self.hand_session("cc-minimal", {})
        self.hand_session("cc-extra", {"state": "running", "bogus": 1, "dir": "/work/widgets"})
        self.sb.start_tracker()
        minimal, extra = self.row("cc-minimal"), self.row("cc-extra")
        self.assertEqual((minimal["state"], minimal["kind"], minimal["harness"], minimal["prompt"], minimal["needs"],
                          minimal["dir"]), ("waiting", "turn-ended", "", "", "", ""))
        self.assertEqual(minimal["title"], "Claude Code session in ?")
        self.assertEqual((extra["state"], extra["dir"], extra["title"]), ("running", "/work/widgets",
                                                                          "Claude Code session in widgets"))

    def test_a_facts_file_that_is_not_a_json_object_is_skipped(self):
        """Rules: R-STO-33"""
        self.sb.write_config({})
        self.hand_session("cc-ok", {"state": "running"})
        for name, raw in (("cc-bad-json", "{bad"), ("cc-list", "[]"), ("cc-string", '"x"'), ("cc-empty", ""),
                          ("cc-null", "null")):
            self.hand_session(name, raw_facts=raw)
        os.makedirs(os.path.join(self.sb.state, "cc-no-facts"))
        self.sb.start_tracker()
        self.assertEqual(self.keys(), ["cc-ok"])

    def test_a_waiting_session_without_since_waits_from_the_poll_clock_and_with_since_from_it(self):
        """Rules: R-STO-34"""
        self.sb.write_config({})
        self.hand_session("cc-nosince", {"state": "waiting"})
        self.hand_session("cc-since", {"state": "waiting", "since": DEFAULT_NOW - 1800})
        self.sb.start_tracker()
        self.assertEqual(self.row("cc-nosince")["waiting_since"], DEFAULT_NOW)
        self.assertEqual(self.row("cc-since")["waiting_since"], DEFAULT_NOW - 1800)

    def test_a_tracker_file_with_bad_enum_values_falls_back_and_unknown_keys_are_dropped(self):
        """Rules: R-STO-35"""
        self.sb.write_config({})
        self.hand_session("cc-bad", {"state": "waiting"}, {"priority": "urgent", "lifecycle": "weird", "future": 1})
        self.hand_session("cc-good", {"state": "waiting"}, {"priority": "high", "parked": True})
        self.sb.start_tracker()
        bad, good = self.row("cc-bad"), self.row("cc-good")
        self.assertEqual((bad["priority"], bad["lifecycle"], bad["section"]), ("medium", "active", "medium"))
        self.assertEqual((good["priority"], good["parked"], good["section"]), ("high", True, "parked"))
        self.eventually(lambda: set(self.tracker_json("cc-bad")) == TRACKER_KEYS)
        saved = self.tracker_json("cc-bad")
        self.assertEqual((saved["priority"], saved["lifecycle"]), ("medium", "active"))

    def test_a_pr_tracker_file_loads_and_unknown_review_and_ci_values_fall_back(self):
        """Rules: R-STO-36"""
        self.sb.write_config({"pr_watch": True})
        self.hand_pr("pr-testorg-widgets-1", "testorg/widgets", 1, review="weird", ci="odd")
        self.hand_pr("pr-testorg-widgets-2", "testorg/widgets", 2, review="approved", ci="passed", draft=True)
        self.sb.start_tracker()
        rows = {r["number"]: r for r in self.snapshot()["prs"]}
        self.assertEqual((rows[1]["review"], rows[1]["ci"], rows[1]["key"]), ("pending", "none", "pr-testorg-widgets-1"))
        self.assertEqual((rows[2]["review"], rows[2]["ci"], rows[2]["draft"]), ("approved", "passed", True))


# ---------------------------------------------------------------------------------------------------------------------
class ConfigLoading(StoreCase):
    def test_a_missing_empty_corrupt_or_non_object_config_means_all_defaults(self):
        """Rules: R-STO-37"""
        self.assertEqual(self.standup_input('{"standup_days": [1]}'),
                         "Nothing logged since Tue 2026-02-24 11:00.\n")  # the file is read
        for text in (None, "", "{not json", "[]", "null", '"text"', "5", "true", '{"standup_days": [1],'):
            with self.subTest(config=text):
                self.assertEqual(self.standup_input(text), DEFAULT_STANDUP)

    def test_unknown_keys_are_ignored(self):
        """Rules: R-STO-38"""
        out = self.standup_input(json.dumps({"no_such_key": 1, "workday_start": [1, 2], "workday_end": "x",
                                             "standup_days": [1]}))
        self.assertEqual(out, "Nothing logged since Tue 2026-02-24 11:00.\n")

    def test_a_value_of_the_wrong_type_is_ignored_and_the_key_keeps_its_default(self):
        """Rules: R-STO-39"""
        self.sb.write_config({"poll_seconds": "7", "pr_watch": 0, "briefing": "yes", "standup_recap": 1,
                              "standup_recap_time": 905, "digest_reminder": None})
        self.sb.start_tracker()
        snap = self.snapshot()
        self.assertEqual(snap["health"]["poll_seconds"], 5)
        self.assertIs(snap["pr_health"]["enabled"], True)
        self.assertIs(snap["briefing"]["enabled"], True)
        self.assertIs(snap["standup"]["enabled"], True)
        self.assertEqual(snap["standup"]["recap_time"], "10:45")
        self.sb.stop_tracker()
        self.sb.write_config({"poll_seconds": True, "pr_watch": False})
        self.sb.start_tracker()
        snap = self.snapshot()
        self.assertEqual(snap["health"]["poll_seconds"], 5)  # a boolean is not a number
        self.assertIs(snap["pr_health"]["enabled"], False)

    def test_a_number_key_accepts_integers_and_floats(self):
        """Rules: R-STO-39"""
        self.sb.write_config({"poll_seconds": 2})
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["health"]["poll_seconds"], 2)
        self.sb.stop_tracker()
        self.sb.write_config({"poll_seconds": 2.5})
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["health"]["poll_seconds"], 2.5)

    def test_the_file_is_reread_every_poll(self):
        """Rules: R-STO-40"""
        self.start_session(now=utc(2026, 3, 3, 8, 0))
        self.sb.set_now(utc(2026, 3, 3, 10, 0))
        self.sb.start_tracker()
        self.assertEqual(self.row()["business_wait_seconds"], 3600)
        self.sb.write_config({"poll_seconds": 0.7, "workday": "08:30-16:00"})
        self.eventually(lambda: self.row()["business_wait_seconds"] == 5400)
        self.assertEqual(self.snapshot()["health"]["poll_seconds"], 0.7)
        write_atomic(os.path.join(self.sb.state, "config.json"), "{not json")  # now every key is back to its default
        self.eventually(lambda: self.row()["business_wait_seconds"] == 3600)
        self.assertEqual(self.snapshot()["health"]["poll_seconds"], 5)

    def test_the_port_is_read_once_at_startup(self):
        """Rules: R-STO-41"""
        self.sb.start_tracker()
        other = free_port()
        self.sb.write_config({"port": other})
        self.sb.wait_polls(3)
        self.assertEqual(self.sb.get("/api/health")[0], 200)
        with self.assertRaises(URLError):
            urlopen("http://127.0.0.1:%d/api/health" % other, timeout=2)

    def test_a_port_that_is_taken_stops_the_tracker_with_status_1_and_a_message(self):
        """Rules: R-STO-42"""
        taken = socket.socket()
        self.addCleanup(taken.close)
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        code, text = self.run_tracker_to_exit({"port": port}, "bind.log")
        self.assertEqual(code, 1)
        self.assertRegex(text, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d cannot bind 127\.0\.0\.1:%d: .+\n$" % port)

    def test_a_port_that_is_not_an_integer_from_1_to_65535_stops_the_tracker_before_it_binds(self):
        """Rules: R-STO-90
        Quirk: R-STO-90"""
        for port in (1.5, 70000, -5):
            with self.subTest(port=port):
                code, text = self.run_tracker_to_exit({"port": port})
                self.assertEqual(code, 1)
                self.assertIn("Traceback (most recent call last):", text)
                self.assertNotIn("cannot bind", text)
                self.assertNotIn("agent tracker started", text)

    def test_port_zero_binds_a_free_port_that_the_startup_line_names(self):
        """Rules: R-STO-90"""
        self.sb.write_config({"port": 0})
        log = os.path.join(self.sb.root, "zero.log")
        with open(log, "w") as f:
            p = subprocess.Popen([sys.executable, os.path.join(IMPL, "tracker.py")], env=self.sb.env, cwd=self.sb.root,
                                 stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)
        self.sb.procs.append(p)
        match = self.eventually(lambda: re.search(r"started: http://127\.0\.0\.1:(\d+)/", read_text(log)))
        port = int(match.group(1))
        self.assertGreater(port, 0)
        with urlopen("http://127.0.0.1:%d/api/health" % port, timeout=5) as r:
            self.assertEqual(r.status, 200)
        p.terminate()
        p.wait(10)


class PollingConfig(StoreCase):
    def test_poll_seconds_defaults_to_five(self):
        """Rules: R-STO-43"""
        self.drop_keys("poll_seconds")
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["health"]["poll_seconds"], 5)

    def test_poll_seconds_takes_a_valid_value(self):
        """Rules: R-STO-43"""
        self.sb.write_config({"poll_seconds": 3})
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["health"]["poll_seconds"], 3)

    def test_polls_never_start_closer_together_than_half_a_second(self):
        """Rules: R-STO-44"""
        self.sb.write_config({"poll_seconds": 0.01})
        self.sb.start_tracker()
        started = time.monotonic()
        self.sb.wait_polls(4)
        self.assertGreaterEqual(time.monotonic() - started, 1.4)

    def test_the_first_poll_runs_at_once_and_later_polls_start_poll_seconds_apart(self):
        """Rules: R-STO-44"""
        self.sb.write_config({"poll_seconds": 1.2})
        self.sb.start_tracker()  # returns once the first poll is done, long before 1.2 s of waiting could end
        stamps, last = [], self.sb.polls()
        deadline = time.monotonic() + 15
        while len(stamps) < 4 and time.monotonic() < deadline:
            if self.sb.polls() != last:
                last = self.sb.polls()
                stamps.append(time.monotonic())
            time.sleep(0.02)
        self.assertEqual(len(stamps), 4)
        # Three intervals in all: a loaded machine can make this process see one poll late and the next on time, so
        # single gaps are not judged, only their sum (3 x 1.2 s, give or take what the two ends can lose).
        span = stamps[-1] - stamps[0]
        self.assertGreater(span, 2.4)
        self.assertLess(span, 7.2)  # not the default 5 s, and not poll_seconds on top of the poll's own time


class CalendarConfig(StoreCase):
    """business_wait_seconds of a session that has waited since 08:00 and is read at 10:00 shows the calendar."""
    last = None

    def waiting_since_eight(self, day=(2026, 3, 3), cfg=None):
        self.start_session(cfg=cfg, now=utc(*day, 8, 0))
        self.sb.set_now(utc(*day, 10, 0))
        self.sb.start_tracker()
        self.last = self.row()["business_wait_seconds"]

    def settle(self, expected, **cfg):
        """Write this config and wait for the session's business wait to read `expected`."""
        self.sb.write_config(cfg)
        if self.last == expected:
            self.sb.wait_polls(2)  # nothing to see change: give two polls the chance to (wrongly) move it
        seen = []
        try:
            self.eventually(lambda: seen.append(self.row()["business_wait_seconds"]) or seen[-1] == expected, timeout=8)
        except AssertionError:
            self.fail("business_wait_seconds is %r, expected %r, for %r" % (seen[-1:], expected, cfg))
        self.last = expected
        return expected

    def test_workday_sets_the_start_and_end_of_the_working_window(self):
        """Rules: R-STO-45"""
        self.waiting_since_eight()
        self.settle(3600)  # 09:00-17:00
        steps = [(5400, " 08:30 - 16:00 "), (3600, "8-16"), (5400, "8:30\u2013 16:00"), (3600, "08:30-16"),
                 (1800, "\u0669:\u0663\u0660-16:00"), (3600, 900), (0, "17:00-09:00"), (3600, "9:00")]
        for expected, text in steps:
            with self.subTest(workday=text):
                self.settle(expected, workday=text)

    def test_a_workday_with_an_hour_out_of_range_makes_every_poll_that_counts_business_time_fail(self):
        """Rules: R-STO-45, R-STO-49
        Quirk: R-STO-45"""
        self.start_session(cfg={"workday": "25:99-00:00"}, now=utc(2026, 3, 3, 8, 0))
        self.sb.set_now(utc(2026, 3, 3, 10, 0))  # two hours of waiting to count
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertIn(" poll failed: ", self.sb.tracker_log())
        self.assertEqual(self.sb.get("/api/health")[0], 200)
        self.sb.write_config({})

        def reads_again():
            try:
                return self.row() is not None
            except AssertionError:  # the snapshot fails while the window is bad
                return False

        self.eventually(reads_again)  # the next poll with a sane window works again

    def test_workdays_lists_the_working_weekdays_monday_zero(self):
        """Rules: R-STO-46"""
        self.waiting_since_eight()  # a Tuesday
        steps = [(3600, [6, 1]), (0, [0]), (3600, []), (0, [0]), (3600, [7]), (0, [0]), (3600, [1, "x"])]
        for expected, days in steps:
            with self.subTest(workdays=days):
                self.settle(expected, workdays=days)

    def test_workdays_counts_booleans_as_integers_but_not_floats(self):
        """Rules: R-STO-46
        Quirk: R-STO-46"""
        self.waiting_since_eight()  # a Tuesday
        for expected, days in ((3600, [True]), (0, [False]), (3600, [0.0]), (0, [0]), (3600, [1.0, 1])):
            with self.subTest(workdays=days):
                self.settle(expected, workdays=days)

    def test_us_federal_holidays_are_not_working_days_unless_turned_off(self):
        """Rules: R-STO-47"""
        self.waiting_since_eight(day=(2026, 7, 3), cfg={})  # Friday, the observed Independence Day
        self.assertEqual(self.last, 0)
        for expected, value in ((3600, False), (0, "no"), (3600, False), (0, 0)):
            with self.subTest(federal_holidays=value):
                self.settle(expected, federal_holidays=value)

    def test_a_sunday_federal_holiday_is_observed_on_the_monday_after(self):
        """Rules: R-STO-47"""
        self.waiting_since_eight(day=(2027, 7, 5), cfg={})  # 4 July 2027 is a Sunday
        self.assertEqual(self.last, 0)
        self.settle(3600, federal_holidays=False)

    def holidays_file(self, text, expected):
        path = os.path.join(self.sb.state, "holidays.txt")
        if text is None:
            os.unlink(path)
        else:
            write_atomic(path, text)
        if self.last == expected:
            self.sb.wait_polls(2)
        self.eventually(lambda: self.row()["business_wait_seconds"] == expected)
        self.last = expected

    def test_holidays_txt_lists_extra_days_off_and_is_reread_every_poll(self):
        """Rules: R-STO-48"""
        self.waiting_since_eight()
        self.holidays_file("# comment\n\n2026-03-04\nnot a date\n2026-13-45\n", 3600)  # no line names today
        self.holidays_file("# comment\n\n  2026-03-03  # today\nnot a date\n", 0)
        self.holidays_file(None, 3600)  # a missing file means no extra days
        self.holidays_file("2026-3-3\n", 0)  # strptime reads a one-digit month and day

    def test_a_poll_that_raises_is_logged_once_with_its_traceback_and_polling_goes_on(self):
        """Rules: R-STO-49"""
        os.makedirs(os.path.join(self.sb.state, "holidays.txt"))  # a directory cannot be read as a file
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.sb.get("/api/health")[0], 200)
        log = self.sb.tracker_log()
        self.assertEqual(log.count(" poll failed: "), 1)  # three polls failed, one distinct error
        self.assertRegex(log, r"poll failed: IsADirectoryError\(.*\)\nTraceback \(most recent call last\):\n")


class FederalHolidays(StoreCase):
    """`bin/standup --show-input` names the last standup, which falls on the latest working day; with every weekday
    a standup day and working day, only a holiday can make that day an earlier one."""

    def setUp(self):
        super().setUp()
        self.sb.write_config({"standup_days": list(range(7)), "standup_time": "04:00", "workdays": list(range(7))})

    def last_standup_day(self, y, m, d):
        self.sb.set_now(utc(y, m, d, 12, 0))
        r = self.sb.run("bin/standup", "--show-input")
        self.assertEqual(r.returncode, 0, r.stderr)
        match = re.match(r"Nothing logged since \w{3} (\d{4}-\d\d-\d\d) 04:00\.\n$", r.stdout)
        self.assertIsNotNone(match, r.stdout)
        return match.group(1)

    def assertHoliday(self, y, m, d):
        day = "%04d-%02d-%02d" % (y, m, d)
        self.assertNotEqual(self.last_standup_day(y, m, d), day, day + " should be a day off")

    def assertWorking(self, y, m, d):
        day = "%04d-%02d-%02d" % (y, m, d)
        self.assertEqual(self.last_standup_day(y, m, d), day, day + " should be a working day")

    def test_the_eleven_federal_holidays_of_a_year_are_days_off(self):
        """Rules: R-STO-47"""
        days_off = [(1, 1), (1, 19), (2, 16), (5, 25), (6, 19), (7, 3), (9, 7), (10, 12), (11, 11), (11, 26), (12, 25)]
        for month, day in days_off:  # 2026: 4 July is a Saturday, so its day off is Friday 3 July
            with self.subTest(day=(2026, month, day)):
                self.assertHoliday(2026, month, day)
        near_misses = [(1, 2), (1, 12), (1, 20), (2, 9), (2, 17), (5, 18), (5, 26), (6, 18), (7, 4), (7, 6), (9, 8),
                       (9, 14), (10, 5), (10, 13), (11, 10), (11, 19), (11, 27), (12, 24), (12, 26)]
        for month, day in near_misses:  # the day before or after, the wrong Monday or Thursday, 4 July itself
            with self.subTest(working=(2026, month, day)):
                self.assertWorking(2026, month, day)

    def test_a_fixed_date_holiday_on_a_weekend_is_observed_on_the_friday_before_or_the_monday_after(self):
        """Rules: R-STO-47"""
        for date in ((2027, 6, 18), (2027, 12, 24), (2027, 12, 31), (2028, 11, 10), (2023, 1, 2), (2027, 7, 5)):
            with self.subTest(observed=date):
                self.assertHoliday(*date)
        for date in ((2027, 6, 19), (2027, 12, 25), (2028, 1, 1), (2028, 11, 11), (2023, 1, 1), (2027, 7, 4)):
            with self.subTest(weekend_day_itself=date):
                self.assertWorking(*date)

    def test_the_floating_holidays_follow_the_calendar_in_other_years(self):
        """Rules: R-STO-47"""
        for date in ((2027, 1, 18), (2027, 2, 15), (2027, 5, 31), (2027, 9, 6), (2027, 10, 11), (2027, 11, 25)):
            with self.subTest(holiday=date):
                self.assertHoliday(*date)
        for date in ((2027, 1, 25), (2027, 5, 24), (2027, 11, 26), (2037, 1, 20)):  # no Inauguration Day
            with self.subTest(working=date):
                self.assertWorking(*date)

    def test_turning_federal_holidays_off_makes_them_working_days(self):
        """Rules: R-STO-47"""
        self.sb.write_config({"standup_days": list(range(7)), "standup_time": "04:00", "workdays": list(range(7)),
                              "federal_holidays": False})
        for date in ((2026, 1, 1), (2026, 7, 3), (2026, 11, 26), (2026, 12, 25)):
            with self.subTest(day=date):
                self.assertWorking(*date)


class FeatureSwitches(StoreCase):
    def test_pr_watch_defaults_on_and_only_a_boolean_false_turns_it_off(self):
        """Rules: R-STO-50"""
        self.sb.write_config({"pr_watch": True})
        self.sb.start_tracker()
        health = self.snapshot()["pr_health"]
        self.assertIs(health["enabled"], True)
        self.assertGreaterEqual(len(self.sb.calls("gh")), 1)
        self.sb.write_config({"pr_watch": False})
        self.eventually(lambda: self.snapshot()["pr_health"]["enabled"] is False)
        self.assertEqual(self.snapshot()["prs"], [])
        self.sb.wait_polls(1)
        calls = len(self.sb.calls("gh"))
        self.sb.advance(600)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), calls)

    def test_pr_watch_missing_from_the_file_means_on(self):
        """Rules: R-STO-50"""
        self.drop_keys("pr_watch")
        self.assertNotIn("pr_watch", read_json(os.path.join(self.sb.state, "config.json"), {}))
        self.sb.start_tracker()
        self.assertIs(self.snapshot()["pr_health"]["enabled"], True)
        self.assertGreaterEqual(len(self.sb.calls("gh")), 1)

    def briefing_status_at(self, now, **cfg):
        self.sb.set_now(now)
        self.sb.write_config(cfg)
        self.sb.start_tracker()
        return self.snapshot()["briefing"]["status"]

    def test_briefing_defaults_on_and_runs_from_04_00(self):
        """Rules: R-STO-51"""
        self.sb.set_now(utc(2026, 3, 3, 3, 59))
        self.sb.write_config({})
        self.drop_keys("briefing")
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["briefing"]["enabled"], True)
        self.assertEqual(self.snapshot()["briefing"]["status"], "")
        self.sb.set_now(utc(2026, 3, 3, 4, 0))
        self.eventually(lambda: self.snapshot()["briefing"]["status"] == "skipped")  # nothing logged: skipped

    def test_briefing_time_moves_the_run_time(self):
        """Rules: R-STO-51"""
        self.assertEqual(self.briefing_status_at(utc(2026, 3, 3, 10, 59), briefing=True, briefing_time="11:00"), "")
        self.sb.advance(60)
        self.eventually(lambda: self.snapshot()["briefing"]["status"] == "skipped")

    def test_an_unparseable_briefing_time_means_04_00(self):
        """Rules: R-STO-51"""
        self.assertEqual(self.briefing_status_at(utc(2026, 3, 3, 3, 59), briefing=True, briefing_time="4am"), "")
        self.sb.set_now(utc(2026, 3, 3, 4, 0))
        self.eventually(lambda: self.snapshot()["briefing"]["status"] == "skipped")

    def test_briefing_false_turns_the_briefing_off_and_never_calls_claude(self):
        """Rules: R-STO-51"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")  # something for a briefing to say
        self.sb.write_config({"briefing": False})
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["briefing"]["enabled"], False)
        self.sb.wait_polls(2)
        self.assertEqual(self.snapshot()["briefing"]["status"], "")
        self.assertEqual(self.sb.calls("claude"), [])

    def test_briefing_model_and_claude_path_decide_how_the_model_is_called(self):
        """Rules: R-STO-52"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")
        alt = os.path.join(self.sb.root, "alt-bin")
        os.makedirs(alt)
        os.symlink(os.path.join(self.sb.bin, "claude"), os.path.join(alt, "claude"))
        self.sb.write_config({"briefing": True, "claude_path": os.path.join(alt, "claude"),
                              "briefing_model": "claude-test-model"})
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.calls("claude"))
        call = self.sb.calls("claude")[0]
        self.assertEqual(call["argv"], ["-p", "--model", "claude-test-model", "--tools", "", "--strict-mcp-config",
                                        "--no-session-persistence"])
        self.assertTrue(call["env"]["PATH"].startswith(alt + os.pathsep), call["env"]["PATH"])
        self.assertEqual(call["env"]["AGENT_TRACKER_IGNORE"], "1")

    def test_briefing_model_defaults_to_claude_opus_5_5(self):
        """Rules: R-STO-52"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")
        self.sb.write_config({"briefing": True})
        self.drop_keys("briefing_model")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.calls("claude"))
        self.assertEqual(self.sb.calls("claude")[0]["argv"][:3], ["-p", "--model", "claude-opus-5-5"])

    def link_tool(self, where, tool="claude"):
        """A copy of the fake under `where` (a directory in the sandbox) named like the tool; returns its path."""
        os.makedirs(where, exist_ok=True)
        path = os.path.join(where, tool)
        os.symlink(os.path.join(self.sb.bin, tool), path)
        return path

    def test_a_claude_path_with_a_tilde_is_expanded_to_home(self):
        """Rules: R-STO-52"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")
        tools = os.path.join(self.sb.home, "tools")
        self.link_tool(tools)
        self.sb.write_config({"briefing": True, "claude_path": "~/tools/claude"})
        self.sb.start_tracker()
        call = self.eventually(lambda: self.sb.calls("claude") and self.sb.calls("claude")[0])
        self.assertTrue(call["env"]["PATH"].startswith(tools + os.pathsep), call["env"]["PATH"])

    def test_an_empty_claude_path_searches_the_local_bin_of_home(self):
        """Rules: R-STO-52"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")
        local_bin = os.path.join(self.sb.home, ".local", "bin")
        self.link_tool(local_bin)
        self.sb.write_config({"briefing": True, "claude_path": ""})
        self.sb.start_tracker()
        call = self.eventually(lambda: self.sb.calls("claude") and self.sb.calls("claude")[0])
        self.assertTrue(call["env"]["PATH"].startswith(local_bin + os.pathsep), call["env"]["PATH"])

    def test_a_claude_path_that_is_not_an_executable_file_is_not_replaced_by_the_search_path(self):
        """Rules: R-STO-52"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")
        self.link_tool(os.path.join(self.sb.home, ".local", "bin"))  # the search path would find this one
        plain = os.path.join(self.sb.home, "plain-claude")
        write_atomic(plain, "#!/bin/sh\n")
        os.chmod(plain, 0o644)
        self.sb.write_config({"briefing": True, "claude_path": plain})
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.sb.calls("claude"), [])

    def test_acli_path_is_expanded_and_a_bad_one_is_not_replaced_by_the_search_path(self):
        """Rules: R-STO-52"""
        self.write_log_entry(self.sb.worklog, "Fixed ECHO-123")
        self.link_tool(os.path.join(self.sb.home, "tools"), "acli")
        self.link_tool(os.path.join(self.sb.home, ".local", "bin"), "acli")  # the search path would find this one
        self.standup_with(standup_jira_projects=["ECHO"], acli_path="~/tools/acli")
        self.assertEqual([c["argv"][3] for c in self.sb.calls("acli")], ["ECHO-123"])
        os.unlink(os.path.join(self.sb.test, "calls", "acli.jsonl"))
        write_atomic(os.path.join(self.sb.home, "plain-acli"), "#!/bin/sh\n")
        self.standup_with(standup_jira_projects=["ECHO"], acli_path=os.path.join(self.sb.home, "plain-acli"))
        self.assertEqual(self.sb.calls("acli"), [])

    def standup_view(self, **cfg):
        self.sb.write_config(cfg)
        if self.sb.tracker is None:
            self.sb.start_tracker()
        else:
            self.sb.wait_polls(2)
        return self.snapshot()["standup"]

    def test_standup_recap_defaults_on_and_recap_time_defaults_to_10_45(self):
        """Rules: R-STO-53"""
        self.sb.write_config({})
        self.drop_keys("standup_recap", "standup_recap_time")
        self.sb.start_tracker()
        view = self.snapshot()["standup"]
        self.assertEqual((view["enabled"], view["recap_time"]), (True, "10:45"))

    def test_a_non_boolean_standup_recap_keeps_the_recap_on(self):
        """Rules: R-STO-53"""
        view = self.standup_view(standup_recap="no")
        self.assertEqual((view["enabled"], view["recap_time"]), (True, "10:45"))

    def test_standup_recap_false_turns_it_off(self):
        """Rules: R-STO-53"""
        self.assertEqual(self.standup_view(standup_recap=False)["enabled"], False)

    def test_recap_time_is_zero_padded_and_an_unparseable_one_means_04_00(self):
        """Rules: R-STO-53"""
        view = self.standup_view(standup_recap=True, standup_recap_time=" 9:05 ")
        self.assertEqual(view["recap_time"], "09:05")
        for text in ("09:5", "25:00", "09:05:00"):
            with self.subTest(recap_time=text):
                self.assertEqual(self.standup_view(standup_recap_time=text)["recap_time"], "04:00")

    def test_a_standup_is_not_started_before_the_recap_time(self):
        """Rules: R-STO-53"""
        self.sb.set_now(utc(2026, 3, 3, 10, 44))
        self.assertEqual(self.standup_view(standup_recap=True)["status"], "")
        self.sb.advance(60)
        self.eventually(lambda: self.snapshot()["standup"]["status"] == "skipped")

    def digest_months(self, *months):
        for month in months:
            write_atomic(os.path.join(self.sb.worklog, "%s.md" % month), "# Work log\n")

    def test_digest_reminder_false_hides_pending_months_and_sends_nothing(self):
        """Rules: R-STO-60"""
        self.digest_months("2026-02")
        self.sb.write_config({"digest_reminder": False})
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(self.snapshot()["digest"], [])
        self.assertEqual(self.alerts(), [])

    def test_digest_reminder_defaults_on_and_a_pending_month_sends_one_notification(self):
        """Rules: R-STO-60"""
        self.digest_months("2026-02")
        self.sb.write_config({})
        self.drop_keys("digest_reminder")
        self.sb.start_tracker()
        self.assertEqual([d["month"] for d in self.snapshot()["digest"]], ["2026-02"])
        self.eventually(self.alerts)
        alert = self.alerts()[0]
        self.assertEqual(alert[-3], "\U0001F5D3 Monthly digest due · February 2026")
        self.assertRegex(alert[-2], r"^Run: .*worklog-digest 2026-02$")
        self.sb.advance(1800)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)  # once per working day

    def test_a_non_boolean_digest_reminder_keeps_it_on(self):
        """Rules: R-STO-60"""
        self.digest_months("2026-02")
        self.sb.write_config({"digest_reminder": 1})
        self.sb.start_tracker()
        self.assertEqual([d["month"] for d in self.snapshot()["digest"]], ["2026-02"])

    def test_several_pending_months_share_one_notification_listing_every_command(self):
        """Rules: R-STO-60"""
        self.digest_months("2026-01", "2026-02")
        self.sb.write_config({"digest_reminder": True})
        self.sb.start_tracker()
        self.eventually(self.alerts)
        alert = self.alerts()[0]
        self.assertEqual(alert[-3], "\U0001F5D3 2 monthly digests due")
        self.assertRegex(alert[-2], r"^Run: .*worklog-digest 2026-01; .*worklog-digest 2026-02$")
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)

    def test_the_digest_reminder_waits_for_working_hours_on_a_working_day(self):
        """Rules: R-STO-60"""
        self.digest_months("2026-02")
        self.sb.set_now(utc(2026, 3, 3, 8, 59))  # a Tuesday, before the working window
        self.sb.write_config({"digest_reminder": True})
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(self.alerts(), [])
        for when in (utc(2026, 3, 3, 17, 0), utc(2026, 3, 7, 12, 0)):  # the end of the window; a Saturday
            self.sb.set_now(when)
            self.sb.wait_polls(2)
            self.assertEqual(self.alerts(), [], when)
        self.sb.set_now(utc(2026, 3, 3, 9, 0))  # the start of the window counts
        self.eventually(self.alerts)
        self.sb.set_now(utc(2026, 3, 3, 16, 59))
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)


class StandupConfig(StoreCase):
    def test_standup_days_and_standup_time_choose_the_last_standup(self):
        """Rules: R-STO-54"""
        cases = [({}, "Mon 2026-03-02 11:00"), ({"standup_days": [1]}, "Tue 2026-02-24 11:00"),
                 ({"standup_days": [1], "standup_time": "09:30"}, "Tue 2026-03-03 09:30"),
                 ({"standup_days": [1, 4], "standup_time": " 9:30 "}, "Tue 2026-03-03 09:30"),
                 ({"standup_days": [0, 2]}, "Mon 2026-03-02 11:00"), ({"standup_days": [2]}, "Wed 2026-02-25 11:00")]
        for cfg, since in cases:
            with self.subTest(cfg=cfg):
                self.assertEqual(self.standup_with(**cfg), "Nothing logged since %s.\n" % since)

    def test_bad_standup_days_keep_the_default_and_an_unparseable_standup_time_means_04_00(self):
        """Rules: R-STO-54"""
        for bad in ([], [7], [-1], ["Mon"], "0,1", [True], [1, 7], [1.0], None, 1):
            with self.subTest(standup_days=bad):
                self.assertEqual(self.standup_with(standup_days=bad), DEFAULT_STANDUP)
        for bad in ("nonsense", "11", "25:00", "11:5", ""):
            with self.subTest(standup_time=bad):
                self.assertEqual(self.standup_with(standup_time=bad), "Nothing logged since Tue 2026-03-03 04:00.\n")
        for wrong_type in (1100, None, ["11:00"]):
            with self.subTest(standup_time=wrong_type):
                self.assertEqual(self.standup_with(standup_time=wrong_type), DEFAULT_STANDUP)

    def lookups_with(self, projects):
        self.write_log_entry(self.sb.worklog, "Fixed ECHO-123 and ZED-9 and CFE-5")
        call_log = os.path.join(self.sb.test, "calls", "acli.jsonl")
        if os.path.exists(call_log):
            os.unlink(call_log)
        self.standup_with(standup_jira_projects=projects)
        return [c["argv"][3] for c in self.sb.calls("acli")]

    def test_standup_jira_projects_are_trimmed_uppercased_and_checked_and_only_they_are_looked_up(self):
        """Rules: R-STO-55"""
        self.assertEqual(self.lookups_with([" echo ", "zed", "x y", "", 3, "9a"]), ["ECHO-123", "ZED-9"])
        self.assertEqual(self.lookups_with(["CFE"]), ["CFE-5"])
        self.assertEqual(self.lookups_with(["echo", "ECHO", " Echo "]), ["ECHO-123"])  # repeats change nothing

    def test_no_projects_or_a_non_list_means_no_jira_lookups(self):
        """Rules: R-STO-55"""
        for projects in ([], "ECHO", 5, None, {"ECHO": 1}, ["a b"]):
            with self.subTest(projects=projects):
                self.assertEqual(self.lookups_with(projects), [])
        self.assertEqual(self.lookups_with(["ECHO"]), ["ECHO-123"])

    def test_prompt_rules_are_appended_as_bullets_to_both_prompts_skipping_blank_and_non_strings(self):
        """Rules: R-STO-56"""
        self.write_log_entry(self.sb.worklog, "Fixed a thing")
        self.sb.write_config({"prompt_rules": ["  Rule A ", " ", 3, "Rule B", ""]})
        for tool, marker in (("bin/standup", "\nLAST STANDUP:"), ("bin/briefing", "\nWINDOW:")):
            r = self.sb.run(tool, "--show-input")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("\n- Rule A\n- Rule B\n" + marker, r.stdout, tool)
        self.sb.write_config({"prompt_rules": "Rule A"})
        r = self.sb.run("bin/briefing", "--show-input")
        self.assertNotIn("Rule A", r.stdout)
        self.sb.write_config({"prompt_rules": ["Same", "Other", "Same"]})
        r = self.sb.run("bin/briefing", "--show-input")
        self.assertIn("\n- Same\n- Other\n- Same\n\nWINDOW:", r.stdout)  # repeats are kept

    def test_briefing_initiatives_keep_order_expand_tilde_and_drop_bad_entries(self):
        """Rules: R-STO-57"""
        self.sb.write_config({"briefing_initiatives": [
            {"name": " Mailer ", "file": "~/a.txt"}, {"name": "", "file": "x"}, {"file": "y"}, "junk", 5,
            {"name": "Cart", "file": "/abs/b.txt", "extra": 1}, {"name": "Blank", "file": "  "}]})
        r = self.sb.run("bin/briefing", "--show-input")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("INITIATIVES (priority order):\n1. Mailer: state file %s is missing\n"
                      "2. Cart: state file /abs/b.txt is missing\n\nOPEN SESSIONS:" % os.path.join(self.sb.home, "a.txt"),
                      r.stdout)

    def test_briefing_initiatives_that_are_not_a_list_are_ignored(self):
        """Rules: R-STO-57"""
        for bad in ({"name": "a", "file": "b"}, "a", 3, None):
            with self.subTest(value=bad):
                self.sb.write_config({"briefing_initiatives": bad})
                r = self.sb.run("bin/briefing", "--show-input")
                self.assertIn("INITIATIVES (priority order):\n(none listed)\n", r.stdout)


class CardConfig(StoreCase):
    def cards(self, value):
        self.sb.write_config({"release_notes": value})
        self.sb.wait_polls(2)
        return [c["repo"] for c in self.snapshot()["release_notes"]]

    def test_release_notes_takes_repo_objects_in_order_without_duplicates_and_drops_bad_ones(self):
        """Rules: R-STO-58"""
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["release_notes"], [])
        self.assertEqual(self.cards([{"repo": "testorg/widgets"}, {"repo": " testorg/gears "},
                                     {"repo": "testorg/widgets"}]), ["testorg/widgets", "testorg/gears"])
        self.assertEqual(self.cards(["testorg/widgets", {"repo": "no-slash"}, {"repo": "a/b/c"}, {"repo": 5}, {},
                                     {"repo": "testorg/ok.repo_1-x"}, {"repo": "te st/x"}]), ["testorg/ok.repo_1-x"])
        for bad in ({"repo": "testorg/widgets"}, "testorg/widgets"):
            with self.subTest(value=bad):
                self.assertEqual(self.cards(bad), [])

    def test_pr_repos_last_sorts_listed_repos_after_the_others_and_ignores_a_list_with_non_strings(self):
        """Rules: R-STO-59"""
        self.sb.write_config({"pr_watch": True, "pr_repos_last": ["testorg/aaa"]})
        self.hand_pr("pr-testorg-aaa-1", "testorg/aaa", 1)
        self.hand_pr("pr-testorg-bbb-3", "testorg/bbb", 3)
        self.hand_pr("pr-testorg-aaa-2", "testorg/aaa", 2)
        self.sb.start_tracker()

        def order():
            return [r["key"] for r in self.snapshot()["prs"]]

        alphabetical = ["pr-testorg-aaa-1", "pr-testorg-aaa-2", "pr-testorg-bbb-3"]
        self.assertEqual(order(), ["pr-testorg-bbb-3", "pr-testorg-aaa-1", "pr-testorg-aaa-2"])
        self.sb.write_config({"pr_watch": True, "pr_repos_last": ["testorg/aaa", "testorg/aaa"]})  # repeats harmless
        self.sb.wait_polls(2)
        self.assertEqual(order(), ["pr-testorg-bbb-3", "pr-testorg-aaa-1", "pr-testorg-aaa-2"])
        self.sb.write_config({"pr_watch": True, "pr_repos_last": ["TestOrg/AAA"]})  # case is ignored
        self.sb.wait_polls(2)
        self.assertEqual(order(), ["pr-testorg-bbb-3", "pr-testorg-aaa-1", "pr-testorg-aaa-2"])
        for bad in (["testorg/aaa", 3], "testorg/aaa", [" testorg/aaa"], []):  # the last is valid; the one before
            self.sb.write_config({"pr_watch": True, "pr_repos_last": bad})  # is compared untrimmed, so matches no repo
            self.sb.wait_polls(2)
            self.assertEqual(order(), alphabetical, bad)


class AlertConfig(StoreCase):
    def test_notification_sound_defaults_to_glass_and_a_custom_or_wrong_type_value_applies_to_the_next_alert(self):
        """Rules: R-STO-61"""
        self.alerting_session()
        first = self.alerts()[0]
        self.assertEqual(first[-1], "Glass")
        self.assertIn("sound name (item 3 of argv)", first[3])
        for n, (sound, expected) in enumerate([("Ping", "Ping"), (5, "Glass")], start=2):  # one reminder per hour
            with self.subTest(notification_sound=sound):
                self.sb.write_config({"notification_sound": sound})
                self.sb.advance(3660)
                self.eventually(lambda: len(self.alerts()) == n)
                self.assertEqual(self.alerts()[-1][-1], expected)

    def test_an_empty_notification_sound_runs_the_script_without_a_sound(self):
        """Rules: R-STO-61"""
        self.alerting_session({"notification_sound": ""})
        argv = self.alerts()[0]
        self.assertNotIn("sound name", " ".join(argv))
        self.assertEqual(argv[argv.index("--") + 1:], ["⏳ Fix the widget", "Fix the widget · Needs: All done"])

    def test_a_waiting_session_gets_an_hourly_reminder_by_default(self):
        """Rules: R-STO-62"""
        self.alerting_session()
        self.assertEqual(len(self.alerts()), 1)
        self.sb.advance(3600 - 60)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)
        self.sb.advance(120)
        self.eventually(lambda: len(self.alerts()) == 2)
        self.assertEqual(self.alerts()[1][-3], "⏰ Fix the widget · waiting 1h")

    def test_hourly_reminders_false_sends_only_the_first_alert_and_turning_it_on_replays_nothing(self):
        """Rules: R-STO-62"""
        self.alerting_session({"hourly_reminders": False})
        self.sb.advance(3 * 3600)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)
        self.sb.write_config({})  # reminders on again: the three that fell due meanwhile are not sent late
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)
        self.sb.advance(3600)
        self.eventually(lambda: len(self.alerts()) == 2)
        self.assertEqual(self.alerts()[1][-3], "⏰ Fix the widget · waiting 4h")

    def test_a_non_boolean_hourly_reminders_value_keeps_reminders_on(self):
        """Rules: R-STO-62"""
        self.alerting_session({"hourly_reminders": 0})
        self.sb.advance(3600 + 60)
        self.eventually(lambda: len(self.alerts()) == 2)

    def test_hourly_reminders_false_also_silences_pr_reminders(self):
        """Rules: R-STO-62"""
        self.gh_answer(("testorg/widgets", 12, "CHANGES_REQUESTED"))
        self.sb.write_config({"pr_watch": True, "hourly_reminders": False})
        self.sb.start_tracker()
        self.assertEqual([r["number"] for r in self.snapshot()["prs"]], [12])
        polled = len(self.sb.calls("gh"))
        self.sb.advance(3660)  # a reminder falls due and gh is polled again
        self.eventually(lambda: len(self.sb.calls("gh")) > polled)
        self.sb.wait_polls(2)
        self.assertEqual(self.alerts(), [])
        self.sb.write_config({"pr_watch": True})
        self.sb.advance(3600)
        self.eventually(self.alerts)

    def test_reminder_business_hours_sets_the_reminder_interval(self):
        """Rules: R-STO-63"""
        self.alerting_session({"reminder_business_hours": 0.5})
        self.sb.advance(1740)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.alerts()), 1)
        self.sb.advance(120)
        self.eventually(lambda: len(self.alerts()) == 2)
        self.assertEqual(self.alerts()[1][-3], "⏰ Fix the widget · waiting 0.5h")

    def test_a_session_waiting_eight_business_hours_is_flagged_for_cleanup(self):
        """Rules: R-STO-64"""
        self.alerting_session()  # waiting since Tue 10:00; 7 business hours that day
        self.sb.set_now(utc(2026, 3, 4, 9, 59))
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["lifecycle"], "active")
        self.sb.set_now(utc(2026, 3, 4, 10, 1))
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        row = self.row()
        self.assertEqual((row["section"], row["orphan_reason"]), ("cleanup", "no reply after 8 business hours"))

    def test_orphan_business_hours_sets_the_wait_before_cleanup(self):
        """Rules: R-STO-64"""
        self.alerting_session({"orphan_business_hours": 1})
        self.sb.advance(3540)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["lifecycle"], "active")
        self.sb.advance(120)
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        self.assertEqual(self.row()["orphan_reason"], "no reply after 1 business hours")

    def test_done_sessions_are_archived_after_24_hours_by_default(self):
        """Rules: R-STO-65"""
        self.start_session(prompt="Fix the widget")
        self.sb.start_tracker()
        self.assertEqual(self.sb.post("/api/session/%s/done" % KEY), (200, {"ok": True}))
        self.sb.advance(23 * 3600)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["section"], "done")
        self.sb.advance(2 * 3600)
        self.eventually(lambda: self.row() is None)

    def test_done_retention_hours_sets_how_long_a_done_session_stays(self):
        """Rules: R-STO-65"""
        self.start_session({"done_retention_hours": 2}, prompt="Fix the widget")
        self.sb.start_tracker()
        self.assertEqual(self.sb.post("/api/session/%s/done" % KEY), (200, {"ok": True}))
        self.sb.advance(7000)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["section"], "done")
        self.sb.advance(300)
        self.eventually(lambda: self.row() is None)
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, ".archive", KEY)))

    def test_done_retention_counts_wall_clock_hours_over_a_weekend(self):
        """Rules: R-STO-65"""
        self.start_session(now=utc(2026, 3, 6, 16, 0), prompt="Fix the widget")  # a Friday afternoon
        self.sb.start_tracker()
        self.assertEqual(self.sb.post("/api/session/%s/done" % KEY), (200, {"ok": True}))
        self.sb.set_now(utc(2026, 3, 7, 15, 0))  # 23 hours later, but a Saturday: one business hour
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["section"], "done")
        self.sb.set_now(utc(2026, 3, 7, 17, 0))  # 25 hours
        self.eventually(lambda: self.row() is None)

    def background_session(self, cfg):
        s = self.start_session(cfg)
        path = os.path.join(self.session_dir(), "facts.json")
        facts = read_json(path, {})
        facts.update(state="running", kind="background", since=self.sb.now)
        write_atomic(path, json.dumps(facts))
        self.sb.start_tracker()
        self.assertEqual((self.row()["state"], self.row()["kind"]), ("running", "background"))
        return s

    def test_background_work_alerts_after_30_minutes_by_default(self):
        """Rules: R-STO-66"""
        self.background_session({})
        self.sb.advance(29 * 60)
        self.sb.wait_polls(2)
        self.assertEqual(self.alerts(), [])
        self.sb.advance(2 * 60)
        self.eventually(lambda: len(self.alerts()) == 1)

    def test_background_wait_minutes_sets_the_wait(self):
        """Rules: R-STO-66"""
        self.background_session({"background_wait_minutes": 5})
        self.sb.advance(4 * 60)
        self.sb.wait_polls(2)
        self.assertEqual(self.alerts(), [])
        self.sb.advance(2 * 60)
        self.eventually(lambda: len(self.alerts()) == 1)

    def test_background_wait_minutes_zero_alerts_at_once_when_a_stop_leaves_background_work_out(self):
        """Rules: R-STO-66
        Quirk: R-STO-66"""
        self.start_session({"background_wait_minutes": 0}, prompt="Fix the widget")  # running
        self.sb.start_tracker()
        self.assertEqual(self.alerts(), [])
        path = os.path.join(self.session_dir(), "facts.json")
        facts = read_json(path, {})
        facts.update(kind="background", since=self.sb.now)  # what a Stop with background work still out records
        write_atomic(path, json.dumps(facts))
        self.eventually(lambda: len(self.alerts()) == 1)


class GhConfig(StoreCase):
    def gh_calls(self):
        return self.sb.calls("gh")

    def test_gh_host_defaults_to_github_com_and_names_the_host_gh_talks_to(self):
        """Rules: R-STO-67"""
        self.sb.write_config({"pr_watch": True})
        self.drop_keys("gh_host")
        self.sb.start_tracker()
        self.assertEqual(self.gh_calls()[0]["argv"][:4], ["--hostname", "github.com", "api", "graphql"])

    def test_a_configured_gh_host_is_used(self):
        """Rules: R-STO-67"""
        self.sb.write_config({"pr_watch": True, "gh_host": "ghe.example.test"})
        self.sb.start_tracker()
        self.assertEqual(self.gh_calls()[0]["argv"][:2], ["--hostname", "ghe.example.test"])

    def test_gh_is_polled_every_120_seconds_by_default(self):
        """Rules: R-STO-68"""
        self.sb.write_config({"pr_watch": True})
        self.sb.start_tracker()
        self.assertEqual(len(self.gh_calls()), 1)
        self.sb.advance(119)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.gh_calls()), 1)
        self.sb.advance(2)
        self.eventually(lambda: len(self.gh_calls()) == 2)

    def test_gh_poll_seconds_sets_the_interval(self):
        """Rules: R-STO-68"""
        self.sb.write_config({"pr_watch": True, "gh_poll_seconds": 30})
        self.sb.start_tracker()
        self.sb.advance(29)
        self.sb.wait_polls(2)
        self.assertEqual(len(self.gh_calls()), 1)
        self.sb.advance(2)
        self.eventually(lambda: len(self.gh_calls()) == 2)

    def test_gh_polling_backs_off_to_600_seconds_after_three_failures_in_a_row(self):
        """Rules: R-STO-68"""
        self.sb.write_config({"pr_watch": True})  # gh has no canned answer, so every call fails
        self.sb.start_tracker()
        self.assertEqual(len(self.gh_calls()), 1)
        for calls in (2, 3):  # the second and third failures come one interval apart
            self.sb.advance(121)
            self.eventually(lambda: len(self.gh_calls()) == calls)
        for step in (121, 300):  # 121 and 421 seconds after the third failure: still waiting
            self.sb.advance(step)
            self.sb.wait_polls(2)
            self.assertEqual(len(self.gh_calls()), 3)
        self.sb.advance(180)  # 601 seconds
        self.eventually(lambda: len(self.gh_calls()) == 4)


class OpenCodeSetting(StoreCase):
    def health(self, cfg, drop=()):
        self.sb.write_config(cfg)
        self.drop_keys(*drop)
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        return self.snapshot()["health"]

    def test_opencode_defaults_to_on(self):
        """Rules: R-STO-94"""
        self.assertIsNotNone(self.health({}, drop=("opencode",))["oc_reachable"])

    def test_a_non_boolean_opencode_keeps_the_collector_on(self):
        """Rules: R-STO-94, R-STO-39"""
        self.assertIsNotNone(self.health({"opencode": 0})["oc_reachable"])

    def test_opencode_false_turns_the_collector_off_and_a_change_is_read_at_the_next_poll(self):
        """Rules: R-STO-94, R-STO-40"""
        h = self.health({"opencode": False})
        self.assertEqual((h["oc_reachable"], h["oc_error"]), (None, ""))
        self.sb.write_config({"opencode": True})
        self.sb.wait_polls(2)
        self.assertIsNotNone(self.snapshot()["health"]["oc_reachable"])


class TabTitleConfig(StoreCase):
    def tab_session(self, cfg, tty="ttys003", drop=()):
        self.sb.write_config(cfg)
        self.drop_keys(*drop)
        s = self.sb.session_proc()
        self.sb.ps(s.pid, tty=tty)
        s.hook(ev("SessionStart", source="startup", cwd=self.sb.root), env={"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"})
        self.sb.start_tracker()
        return s

    def test_tab_titles_default_on(self):
        """Rules: R-STO-69"""
        self.tab_session({}, drop=("tab_titles",))
        self.eventually(lambda: self.sb.tty("ttys003"))
        self.assertEqual(self.sb.tty("ttys003"), b"\x1b]0;\xf0\x9f\x9f\xa1 1\x1b\\")
        self.assertEqual(self.row()["tab_no"], 1)

    def test_a_non_boolean_tab_titles_keeps_labels_on(self):
        """Rules: R-STO-69"""
        self.tab_session({"tab_titles": 1})
        self.eventually(lambda: self.sb.tty("ttys003"))
        self.assertEqual(self.row()["tab_no"], 1)

    def test_tab_titles_false_writes_nothing_and_gives_no_tab_number(self):
        """Rules: R-STO-69"""
        self.tab_session({"tab_titles": False})
        self.sb.wait_polls(2)
        self.assertEqual(self.sb.tty("ttys003"), b"")
        self.assertFalse(os.path.exists(os.path.join(self.sb.test, "dev")))
        self.assertIsNone(self.row()["tab_no"])


# ---------------------------------------------------------------------------------------------------------------------
class TestMode(StoreCase):
    def logged_stamp(self, **kw):
        """Run `agent-state log` and return the `ts` it wrote."""
        self.assertEqual(self.agent_state("log", KEY, "Did a thing.", **kw).returncode, 0)
        return json.loads(read_text(os.path.join(self.session_dir(), "log.jsonl")).splitlines()[-1])["ts"]

    def test_the_clock_comes_from_the_now_file_in_every_entry_point(self):
        """Rules: R-STO-71"""
        self.start_session()
        self.sb.set_now(1772532000.5)
        self.assertEqual(self.logged_stamp(), "2026-03-03T10:00:00+00:00")
        with open(os.path.join(self.session_dir(), "facts.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["updated"], DEFAULT_NOW)
        write_atomic(os.path.join(self.sb.test, "now"), "  1772535600.0\n")
        self.sb.start_tracker()
        self.assertEqual(self.snapshot()["now"], 1772535600.0)
        self.assertEqual(self.standup_input("{}"), "Nothing logged since Tue 2026-03-03 11:00.\n")
        briefing = self.sb.run("bin/briefing", "--show-input")
        self.assertEqual(briefing.returncode, 0, briefing.stderr)
        self.assertIn(" to 2026-03-03 11:00\n", briefing.stdout)

    def test_an_absent_or_unreadable_now_file_means_the_real_clock(self):
        """Rules: R-STO-72"""
        self.start_session()
        now_file = os.path.join(self.sb.test, "now")
        for content in (None, "soon", "", "1e400x", "DIR"):
            with self.subTest(now=content):
                if os.path.isdir(now_file):
                    os.rmdir(now_file)
                elif os.path.exists(now_file):
                    os.unlink(now_file)
                if content == "DIR":
                    os.mkdir(now_file)  # cannot be read as a file
                elif content is not None:
                    write_atomic(now_file, content)
                before = datetime.now(timezone.utc)
                stamp = datetime.fromisoformat(self.logged_stamp())
                self.assertLess(abs((stamp - before).total_seconds()), 60)

    def test_the_now_text_goes_through_a_float_parser(self):
        """Rules: R-STO-72"""
        self.start_session()
        for content, stamp in (("1e9", "2001-09-09T01:46:40+00:00"), ("+1772532000", "2026-03-03T10:00:00+00:00"),
                               (" 1772532000.75 \n", "2026-03-03T10:00:00+00:00")):
            with self.subTest(now=content):
                write_atomic(os.path.join(self.sb.test, "now"), content)
                self.assertEqual(self.logged_stamp(), stamp)

    def test_notifications_run_the_osascript_in_the_test_dir(self):
        """Rules: R-STO-73"""
        self.alerting_session()
        calls = self.sb.calls("osascript")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"][:6], ["-e", "on run argv", "-e",
                                                "display notification (item 2 of argv) with title (item 1 of argv)"
                                                " sound name (item 3 of argv)", "-e", "end run"])

    def test_tab_titles_are_appended_to_plain_files_standing_in_for_the_ttys(self):
        """Rules: R-STO-74"""
        s = self.sb.session_proc()
        self.sb.write_config({"tab_titles": True})
        self.sb.ps(s.pid, tty="ttys003")
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        s.hook(ev("SessionStart", source="startup", cwd=self.sb.root), env=env)
        self.sb.start_tracker()
        waiting = b"\x1b]0;\xf0\x9f\x9f\xa1 1\x1b\\"
        self.eventually(lambda: self.sb.tty("ttys003") == waiting)
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"), env=env)
        self.eventually(lambda: self.sb.tty("ttys003") == waiting + b"\x1b]0;\xf0\x9f\x94\xb5 1\x1b\\")
        self.assertEqual(os.listdir(os.path.join(self.sb.test, "dev")), ["ttys003"])

    def test_only_a_terminal_named_ttys_and_three_digits_gets_a_label(self):
        """Rules: R-STO-74"""
        self.sb.write_config({"tab_titles": True})
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        short, long_ = self.sb.session_proc(), self.sb.session_proc()
        self.sb.ps(short.pid, tty="ttys3")
        self.sb.ps(long_.pid, tty="ttys0042")  # three or more digits
        short.hook(ev("SessionStart", source="startup", cwd=self.sb.root), env=env)
        long_.hook({"session_id": "2d2d2d2d-0000-0000-0000-000000000001", "hook_event_name": "SessionStart",
                    "source": "startup", "cwd": self.sb.root}, env=env)
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys0042"))
        self.sb.wait_polls(2)
        self.assertEqual(os.listdir(os.path.join(self.sb.test, "dev")), ["ttys0042"])
        self.assertIsNone(self.row()["tab_no"])

    def test_poll_count_is_a_bare_integer_that_grows_by_one_per_poll(self):
        """Rules: R-STO-75"""
        self.sb.start_tracker()
        path = os.path.join(self.sb.test, "poll-count")
        seen = []
        deadline = time.monotonic() + 10
        while len(seen) < 4 and time.monotonic() < deadline:
            text = read_text(path)
            self.assertRegex(text, r"^\d+$")
            if not seen or int(text) != seen[-1]:
                seen.append(int(text))
            time.sleep(0.05)
        self.assertEqual(seen, list(range(seen[0], seen[0] + len(seen))))
        self.assertGreaterEqual(len(seen), 4)

    def test_poll_count_treats_a_file_that_is_not_an_integer_as_zero_and_leaves_no_temporary_file(self):
        """Rules: R-STO-75"""
        self.sb.start_tracker()
        path = os.path.join(self.sb.test, "poll-count")

        def poke(text, expected):
            for _ in range(3):  # a poll that was already under way may overwrite the file once
                write_atomic(path, text)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if read_text(path) == expected:
                        return
                    time.sleep(0.02)
            self.fail("poll-count never became %r after %r: %r" % (expected, text, read_text(path)))

        poke("abc", "1")
        poke("  41 \n", "42")
        poke("", "1")
        self.sb.stop_tracker()
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_a_poll_that_fails_is_counted_too(self):
        """Rules: R-STO-76"""
        os.makedirs(os.path.join(self.sb.state, "holidays.txt"))  # makes every poll raise
        self.sb.start_tracker()
        before = self.sb.polls()
        self.sb.wait_polls(3)
        self.assertGreaterEqual(self.sb.polls(), before + 3)
        self.assertIn(" poll failed: ", self.sb.tracker_log())

    def test_with_the_variable_unset_or_empty_the_real_clock_runs_and_no_poll_count_is_written(self):
        """Rules: R-STO-77"""
        self.start_session()
        self.sb.set_now(1000.0)
        for kw in ({"unset": ("AGENT_TRACKER_TEST_DIR",)}, {"env": {"AGENT_TRACKER_TEST_DIR": ""}}):
            with self.subTest(kw=kw):
                before = datetime.now(timezone.utc)
                self.assertLess(abs((datetime.fromisoformat(self.logged_stamp(**kw)) - before).total_seconds()), 60)
        shutil.rmtree(self.session_dir())  # no session may be left for a real notification to be about
        shutil.rmtree(os.path.join(self.sb.state, ".procs"))
        p = self.start_tracker_from(IMPL, unset=("AGENT_TRACKER_TEST_DIR",))
        snap = self.eventually(lambda: self.snapshot() if self.snapshot()["health"]["last_poll"] else None)
        self.assertLess(abs(snap["now"] - time.time()), 60)
        time.sleep(1.5)
        self.assertFalse(os.path.exists(os.path.join(self.sb.test, "poll-count")))
        p.terminate()
        p.wait(10)

    def test_log_stamps_and_event_stamps_stay_on_the_real_clock(self):
        """Rules: R-STO-78"""
        self.start_session()
        self.sb.start_tracker()
        with open(os.path.join(self.session_dir(), "facts.json"), encoding="utf-8") as f:
            facts = json.load(f)
        self.assertEqual(facts["updated"], DEFAULT_NOW)
        self.assertLess(abs(facts["seq_ns"] / 1e9 - time.time()), 60)
        first = self.sb.tracker_log().splitlines()[0]
        stamp, message = first.split(" ", 1)
        utcnow = datetime.now(timezone.utc).replace(tzinfo=None)
        self.assertLess(abs((datetime.fromisoformat(stamp) - utcnow).total_seconds()), 60)
        self.assertEqual(message, "agent tracker started: http://127.0.0.1:%d/ (state %s)" % (self.sb.port, self.sb.state))

    def test_sigterm_logs_stopping_and_exits_zero(self):
        """Rules: R-STO-79"""
        self.sb.start_tracker()
        self.assertEqual(self.sb.stop_tracker(), 0)
        last = self.sb.tracker_log().splitlines()[-1]
        self.assertRegex(last, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d stopping$")

    def test_a_test_directory_that_does_not_exist_is_not_checked_and_the_tracker_stops_after_one_poll(self):
        """Rules: R-STO-89
        Quirk: R-STO-89"""
        code, text = self.run_tracker_to_exit({}, env={"AGENT_TRACKER_TEST_DIR": os.path.join(self.sb.root, "missing")})
        self.assertEqual(code, 1)
        self.assertIn("agent tracker started", text)
        self.assertIn("Traceback (most recent call last):", text)
        self.assertIn("FileNotFoundError", text)


if __name__ == "__main__":
    unittest.main()
