"""Stage 3 conformance: the engine's session lifecycle, sections, alerts, business calendar and Terminal tab labels.

Drives only entry points (tracker.py, bin/cc-hook, bin/agent-state) and HTTP, moves the fake clock, and reads what
comes out: the dashboard snapshot, the `osascript` calls, the tty stand-in files and the files the tracker writes.
Rules are in spec/03-engine.md; each test names the rules it checks on a `Rules:` line.
"""
import calendar
import http.client
import json
import os
import re
import time
import unittest
from datetime import datetime

from harness import DEFAULT_NOW, TrackerCase
from harness.sandbox import read_json, write_atomic

SID = "0b9c1f3e-1111-2222-3333-444455556666"
KEY = "cc-" + SID
NULL = object()  # "write a JSON null" for put()
OSA_SOUND = ["-e", "on run argv", "-e",
             "display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)",
             "-e", "end run", "--"]
OSA_QUIET = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
             "-e", "end run", "--"]
TITLE_OFF = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
BLUE, YELLOW, WHITE = "\U0001F535", "\U0001F7E1", "⚪"


def utc(y, m, d, hh=0, mm=0):
    return float(calendar.timegm((y, m, d, hh, mm, 0)))


def osc(text):
    """The bytes the tracker writes to a tab: OSC 0, the text, then ST (ESC backslash)."""
    return b"\x1b]0;" + text.encode("utf-8") + b"\x1b\\"


def ev(name, sid=SID, **kw):
    event = {"session_id": sid, "hook_event_name": name}
    event.update(kw)
    return event


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class EngineCase(TrackerCase):
    """Helpers shared by the stage's tests. Sessions are mostly hand-written facts.json files (a documented input):
    they give exact control of `since` and `updated`; hook-driven tests use the stand-in session process."""

    def setUp(self):
        super().setUp()
        self.sb.answer("osascript", [], stdout="")  # notifications succeed unless a test says otherwise

    def move(self, t):
        """Set the fake clock and wait for a poll at it, so what is written next is read with the new clock."""
        self.sb.set_now(t)
        self.sb.settle()

    def tick(self, seconds):
        self.move(self.sb.now + seconds)

    def eventually(self, fn, timeout=30.0):
        return self.sb.wait_until(fn, "condition", timeout)

    def key(self, sid):
        return "cc-" + sid

    def sdir(self, key):
        return os.path.join(self.sb.state, key)

    def put(self, sid, state="waiting", kind="turn-ended", since=None, **kw):
        """Write (replace) the facts.json of Claude Code session `sid`; `since` defaults to the fake clock."""
        key = self.key(sid)
        os.makedirs(self.sdir(key), exist_ok=True)
        facts = {"harness": "cc", "session_id": sid, "state": state, "kind": kind if state == "waiting" else kind,
                 "since": self.sb.now if since is None else since, "dir": "/work/widgets", "prompt": "Task " + sid,
                 "needs": "", "updated": self.sb.now, "seq_ns": 1, "pid": None, "pid_start": "", "title_off": False}
        facts.update(kw)
        for name, value in list(facts.items()):
            if value is NULL:
                facts[name] = None
        write_atomic(os.path.join(self.sdir(key), "facts.json"), json.dumps(facts))
        return key

    def edit(self, key, **kw):
        path = os.path.join(self.sdir(key), "facts.json")
        facts = read_json(path, {})
        facts.update(kw)
        for name, value in list(facts.items()):
            if value is NULL:
                facts[name] = None
        write_atomic(path, json.dumps(facts))

    def write(self, key, name, text):
        os.makedirs(self.sdir(key), exist_ok=True)
        write_atomic(os.path.join(self.sdir(key), name), text)

    def tracker_json(self, key):
        return read_json(os.path.join(self.sdir(key), "tracker.json"), {})

    def row(self, key=KEY):
        return self.sb.session(key)

    def rows(self):
        return self.sb.api_state()["sessions"]

    def order(self):
        return [r["key"] for r in self.rows()]

    def sections(self):
        return [(r["key"], r["section"]) for r in self.rows()]

    def notices(self):
        """Every notification sent so far as (title, body, sound); sound is None for the silent script."""
        out = []
        for c in self.sb.calls("osascript"):
            rest = c["argv"][c["argv"].index("--") + 1:]
            out.append((rest[0], rest[1], rest[2] if len(rest) > 2 else None))
        return out

    def titles(self):
        return [t[0] for t in self.notices()]

    def count_after(self):
        """Wait two polls, then return how many notifications there are (for 'nothing more was sent' checks)."""
        self.sb.wait_polls(2)
        return len(self.notices())

    def post(self, key, action, body=None):
        return self.sb.post("/api/session/%s/%s" % (key, action), body)

    def hooked(self, cfg=None, now=None, prompt="Fix the widget", env=None, sid=SID):
        """A live stand-in session that has fired SessionStart and a prompt (so it is running); tracker not started."""
        if now is not None:
            self.sb.set_now(now)
        self.sb.write_config(cfg or {})
        s = self.sb.session_proc()
        s.hook(ev("SessionStart", sid, source="startup", cwd=self.sb.root), env=env)
        if prompt:
            s.hook(ev("UserPromptSubmit", sid, prompt=prompt), env=env)
        return s

    def alerting(self, cfg=None, message="All done", now=None):
        """Tracker running; the session stops at the fake clock: exactly one 'waiting' alert is out."""
        s = self.hooked(cfg, now=now)
        self.sb.start_tracker()
        s.hook(ev("Stop", last_assistant_message=message))
        self.eventually(self.notices)
        return s

    # -- OpenCode fixtures (the collector's requests are stage 2's business; here only what the engine does with them)
    def oc_session(self, sid, updated=100, idle=None, viewed=None, title="OC task", directory="/work/oc"):
        now = self.sb.now
        t = {"created": int((now - updated - 50) * 1000), "updated": int((now - updated) * 1000)}
        for name, ago in (("idle", idle), ("viewed", viewed)):
            if ago is not None:
                t[name] = int((now - ago) * 1000)
        return {"id": sid, "title": title, "time": t, "location": {"directory": directory}}

    def oc_world(self, sessions, active=()):
        """Teach the fake `opencode` the whole service: this listing, these sessions running, nothing pending."""
        def rule(contains, payload=None, code=0, stderr=""):
            return {"contains": contains, "stdout": json.dumps(payload) if payload is not None else "",
                    "stderr": stderr, "code": code}
        rules = [rule(["/api/session/active"], {"data": {s: {"type": "running"} for s in active}}),
                 rule(["/api/form"], {"data": []}), rule(["/api/permission/request"], {"data": []}),
                 rule(["&type=user"], {"data": []}), rule(["&type=assistant"], {"data": []}),
                 rule(["/api/session?parentID=null"], {"data": sessions, "cursor": {"next": None}}),
                 rule(["/api/session/"], None, 1, "404 not found")]
        write_atomic(os.path.join(self.sb.test, "fakes", "opencode.json"), json.dumps(rules))

    def oc_down(self):
        path = os.path.join(self.sb.test, "fakes", "opencode.json")
        if os.path.exists(path):
            os.unlink(path)  # the fake then answers every request with an error

    def worklog_text(self):
        parts = []
        if os.path.isdir(self.sb.worklog):
            for name in sorted(os.listdir(self.sb.worklog)):
                path = os.path.join(self.sb.worklog, name)
                if os.path.isfile(path):
                    parts.append(read_text(path))
        return "".join(parts)


# ---------------------------------------------------------------------------------------------------------------------


class Snapshot(EngineCase):
    def test_the_snapshot_reports_the_clock_the_waiting_count_and_session_rows_with_exactly_these_keys(self):
        """Rules: R-ENG-01"""
        self.put("a", since=self.sb.now - 600)
        self.sb.start_tracker()
        snap = self.sb.api_state()
        self.assertEqual(snap["now"], self.sb.now)
        self.assertEqual(snap["waiting_count"], 1)
        self.assertEqual(snap["health"]["last_poll"], self.sb.now)
        self.assertEqual(set(snap["sessions"][0]), {
            "key", "harness", "title", "state", "kind", "lifecycle", "priority", "tab_no", "parked", "section",
            "waiting_since", "business_wait_seconds", "wall_wait_seconds", "summary", "needs", "prompt", "dir",
            "resume", "orphan_reason", "done_at", "updated"})
        self.sb.advance(90)  # `now` is read when the snapshot is made; `last_poll` is the clock of the last poll
        self.eventually(lambda: self.sb.api_state()["health"]["last_poll"] == self.sb.now)
        self.assertEqual(self.sb.api_state()["now"], self.sb.now)
        self.sb.advance(30)  # no poll has seen this clock yet when the next request is made, but `now` follows it
        self.assertEqual(self.sb.api_state()["now"], self.sb.now)

    def test_a_row_carries_the_facts_and_the_trackers_own_state(self):
        """Rules: R-ENG-01, R-ENG-89"""
        self.put("a", since=self.sb.now - 600, needs="Which one?", prompt="Fix  the\nwidget", dir="/work/widgets",
                 updated=self.sb.now - 590)
        self.write(self.key("a"), "summary.txt", "  Working on it.  \n")
        self.sb.start_tracker()
        r = self.row(self.key("a"))
        self.assertEqual({k: r[k] for k in ("harness", "title", "state", "kind", "lifecycle", "priority", "tab_no",
                                            "parked", "section", "summary", "needs", "prompt", "dir", "orphan_reason",
                                            "done_at", "updated")},
                         {"harness": "cc", "title": "Fix the widget", "state": "waiting", "kind": "turn-ended",
                          "lifecycle": "active", "priority": "medium", "tab_no": None, "parked": False,
                          "section": "medium", "summary": "Working on it.", "needs": "Which one?",
                          "prompt": "Fix  the\nwidget", "dir": "/work/widgets", "orphan_reason": "", "done_at": None,
                          "updated": self.sb.now - 590})

    def test_a_waiting_row_reports_when_it_began_and_how_long_in_business_and_wall_seconds(self):
        """Rules: R-ENG-08"""
        self.put("a", since=utc(2026, 3, 2, 16, 0))  # Monday 16:00; now is Tuesday 10:00
        self.put("run", state="running", kind=NULL)
        self.sb.start_tracker()
        r = self.row(self.key("a"))
        self.assertEqual((r["waiting_since"], r["wall_wait_seconds"], r["business_wait_seconds"]),
                         (utc(2026, 3, 2, 16, 0), 18 * 3600, 2 * 3600))
        run = self.row(self.key("run"))  # not waiting: nothing to measure
        self.assertEqual((run["state"], run["waiting_since"], run["wall_wait_seconds"], run["business_wait_seconds"]),
                         ("running", None, None, None))
        self.sb.advance(1800)  # the figures follow the clock at the moment of the request, not the last poll
        r = self.row(self.key("a"))
        self.assertEqual((r["wall_wait_seconds"], r["business_wait_seconds"]), (18 * 3600 + 1800, 2 * 3600 + 1800))

    def test_waiting_count_counts_waiting_sessions_in_the_priority_sections_only(self):
        """Rules: R-ENG-07"""
        for sid in ("a", "b", "c", "d", "e"):
            self.put(sid)
        self.put("run", state="running", kind=NULL)
        self.sb.start_tracker()
        self.assertEqual(self.sb.api_state()["waiting_count"], 5)
        self.post(self.key("a"), "priority", {"priority": "high"})
        self.post(self.key("b"), "priority", {"priority": "low"})
        self.post(self.key("c"), "park")
        self.post(self.key("d"), "done")
        self.assertEqual(self.sb.api_state()["waiting_count"], 3)  # a, b and e; the parked and done ones are left out
        self.assertEqual(self.row(self.key("e"))["section"], "medium")
        self.assertEqual(self.row(self.key("run"))["section"], "medium")  # a running one is in a section, uncounted

    def test_a_folder_whose_facts_cannot_be_read_gets_no_row_until_they_can(self):
        """Rules: R-ENG-88"""
        self.put("a")
        for name, text in (("bad1", "not json {"), ("bad2", "[1, 2]")):
            self.write("cc-" + name, "facts.json", text)
        os.makedirs(self.sdir("cc-bad3"))  # a folder with no facts at all
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(self.order(), [self.key("a")])
        self.assertEqual(self.post("cc-bad1", "park"), (404, {"error": "no such session"}))
        self.put("bad1")  # a readable file makes the row at the next poll
        self.eventually(lambda: self.row(self.key("bad1")))

    def test_a_session_the_tracker_knew_before_it_started_has_a_row_before_its_first_poll_ends(self):
        """Rules: R-ENG-88"""
        s = self.hooked()
        self.sb.start_tracker()
        self.sb.stop_tracker()
        self.sb.ps(s.pid, delay={"lstart": 4})  # the process check of the first poll now takes a while
        before = self.sb.polls()
        self.sb.start_tracker(wait_poll=False)
        snap = self.sb.api_state()
        self.assertEqual((self.sb.polls(), snap["health"]["last_poll"]), (before, None))
        self.assertEqual([r["key"] for r in snap["sessions"]], [KEY])
        self.sb.wait_first_poll(before)

    def test_a_session_whose_facts_file_vanishes_keeps_its_row_and_is_no_longer_looked_at(self):
        """Rules: R-ENG-103
        Quirk: R-ENG-103"""
        self.put("a")
        self.sb.start_tracker()
        os.unlink(os.path.join(self.sdir(self.key("a")), "facts.json"))
        self.sb.advance(5 * 3600)
        self.assertEqual(self.count_after(), 0)  # no reminder: it is not stepped
        r = self.row(self.key("a"))
        self.assertEqual((r["state"], r["lifecycle"], r["title"]), ("waiting", "active", "Task a"))

    def test_the_resume_command_names_the_folder_and_the_session_id_quoted_for_a_shell(self):
        """Rules: R-ENG-09"""
        self.put("plain", dir="/work/widgets")
        self.put("spaced", dir="/work/my widgets")
        self.put("quote", dir="/work/it's")
        self.put("dollar", dir="/work/$x `y`")
        self.put("empty", dir="")
        self.put("accent", dir="/work/café")
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("plain"))["resume"], "cd /work/widgets && claude --resume plain")
        self.assertEqual(self.row(self.key("spaced"))["resume"], "cd '/work/my widgets' && claude --resume spaced")
        self.assertEqual(self.row(self.key("quote"))["resume"], "cd '/work/it'\"'\"'s' && claude --resume quote")
        self.assertEqual(self.row(self.key("dollar"))["resume"], "cd '/work/$x `y`' && claude --resume dollar")
        self.assertEqual(self.row(self.key("empty"))["resume"], "cd '~' && claude --resume empty")
        self.assertEqual(self.row(self.key("accent"))["resume"], "cd '/work/café' && claude --resume accent")

    def test_the_resume_command_of_an_opencode_session_is_opencode_with_its_session_id(self):
        """Rules: R-ENG-09"""
        self.oc_world([self.oc_session("ses_x", updated=60, idle=60)])
        self.sb.start_tracker()
        self.assertEqual(self.row("oc-ses_x")["resume"], "opencode --session ses_x")


class Sections(EngineCase):
    def test_a_session_is_in_done_cleanup_parked_or_its_priority_section_in_that_order_of_precedence(self):
        """Rules: R-ENG-02, R-ENG-03"""
        for sid in ("med", "hi", "lo", "park", "fin", "pfin"):
            self.put(sid)
        self.put("orph", since=self.sb.now - 3 * 86400)  # Saturday 10:00: 9 business hours by Tuesday 10:00
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("orph"))["section"], "cleanup")
        self.assertEqual(self.row(self.key("med"))["priority"], "medium")
        self.post(self.key("hi"), "priority", {"priority": "high"})
        self.post(self.key("lo"), "priority", {"priority": "low"})
        self.post(self.key("park"), "park")
        self.post(self.key("fin"), "done")
        self.post(self.key("pfin"), "park")
        self.post(self.key("pfin"), "done")  # parked, then done: done wins
        self.post(self.key("pfin"), "priority", {"priority": "high"})  # even a high priority one
        want = [("hi", "high"), ("med", "medium"), ("lo", "low"), ("orph", "cleanup"), ("park", "parked"),
                ("fin", "done"), ("pfin", "done")]
        got = dict(self.sections())
        for sid, section in want:
            self.assertEqual(got[self.key(sid)], section, sid)
        order = [got[k] for k in self.order()]
        self.assertEqual(order, sorted(order, key=["high", "medium", "low", "cleanup", "parked", "done"].index))

    def test_priority_parked_and_done_survive_a_restart(self):
        """Rules: R-ENG-03"""
        for sid in ("hi", "park", "fin", "plain"):
            self.put(sid)
        self.sb.start_tracker()
        self.post(self.key("hi"), "priority", {"priority": "high"})
        self.post(self.key("park"), "park")
        self.post(self.key("fin"), "done")
        before = self.sections()
        done_at = self.row(self.key("fin"))["done_at"]
        self.assertEqual(done_at, self.sb.now)
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.assertEqual(sorted(self.sections()), sorted(before))
        self.assertEqual(self.row(self.key("fin"))["done_at"], done_at)
        t = self.tracker_json(self.key("hi"))
        self.assertEqual((t["priority"], t["parked"], t["lifecycle"]), ("high", False, "active"))
        t = self.tracker_json(self.key("fin"))
        self.assertEqual((t["lifecycle"], t["done_at"]), ("done", done_at))

    def test_waiting_sessions_come_first_longest_business_wait_first_then_the_others_most_recently_updated_first(self):
        """Rules: R-ENG-04"""
        self.sb.write_config({"orphan_business_hours": 100})
        self.put("w1", since=utc(2026, 3, 3, 8, 0))   # 1h of business time by Tuesday 10:00
        self.put("w2", since=utc(2026, 3, 3, 9, 30))  # 30 min
        self.put("w3", since=utc(2026, 3, 2, 16, 0))  # 2h (1h Monday, 1h Tuesday)
        self.put("r1", state="running", kind=NULL, updated=utc(2026, 3, 3, 9, 50))
        self.put("r2", state="running", kind=NULL, updated=utc(2026, 3, 3, 9, 55))
        self.put("r3", state="running", kind=NULL, updated=utc(2026, 3, 3, 9, 0))
        self.sb.start_tracker()
        self.assertEqual(self.order(), [self.key(s) for s in ("w3", "w1", "w2", "r2", "r1", "r3")])
        self.post(self.key("r3"), "priority", {"priority": "high"})  # each priority section is ordered on its own
        self.assertEqual(self.order()[0], self.key("r3"))

    def test_cleanup_and_parked_sessions_are_ordered_oldest_wait_or_update_first(self):
        """Rules: R-ENG-05"""
        self.sb.write_config({"orphan_business_hours": 0.25})
        self.put("c3", since=utc(2026, 3, 3, 9, 0))
        self.put("c1", since=utc(2026, 3, 2, 9, 0))
        self.put("c2", since=utc(2026, 3, 2, 12, 0))
        self.put("p3", since=utc(2026, 3, 3, 9, 50))
        self.put("p1", since=utc(2026, 3, 3, 9, 55))
        self.put("p2", state="running", kind=NULL, updated=utc(2026, 3, 3, 9, 52))
        self.put("p4", state="running", kind=NULL, updated=utc(2026, 3, 3, 9, 40))
        self.sb.start_tracker()
        self.sb.write_config({"orphan_business_hours": 100})  # the parked ones must not be flagged either
        for sid in ("p1", "p2", "p3", "p4"):
            self.post(self.key(sid), "park")
        self.assertEqual([k for k, s in self.sections() if s == "cleanup"], [self.key(s) for s in ("c1", "c2", "c3")])
        self.assertEqual([k for k, s in self.sections() if s == "parked"], [self.key(s) for s in ("p4", "p3", "p2", "p1")])

    def test_a_flagged_session_with_a_gone_process_is_ordered_by_the_wait_the_tracker_recorded(self):
        """Rules: R-ENG-05"""
        sg, sn = self.sb.session_proc(), self.sb.session_proc()
        self.put("g", since=self.sb.now - 3000, updated=self.sb.now, pid=sg.pid)  # waited, then updated last
        self.put("n", state="running", kind=NULL, updated=self.sb.now - 1000, pid=sn.pid)  # never waited
        self.sb.start_tracker()
        sg.end()
        sn.end()
        self.eventually(lambda: [s for _, s in self.sections()] == ["cleanup", "cleanup"])
        r = self.row(self.key("g"))
        self.assertEqual((r["state"], r["waiting_since"]), ("gone", None))
        self.assertEqual(self.order(), [self.key("g"), self.key("n")])

    def test_done_sessions_are_ordered_latest_done_first(self):
        """Rules: R-ENG-06"""
        for sid in ("a", "b", "c"):
            self.put(sid)
        self.sb.start_tracker()
        for sid in ("b", "c", "a"):
            self.tick(60)
            self.post(self.key(sid), "done")
        self.assertEqual(self.order(), [self.key(s) for s in ("a", "c", "b")])


class FirstSight(EngineCase):
    def test_a_session_met_for_the_first_time_never_alerts_even_when_it_is_waiting(self):
        """Rules: R-ENG-10"""
        self.put("a")
        self.sb.start_tracker()
        self.write(self.key("b"), "tracker.json", json.dumps({"priority": "high", "lifecycle": "done", "first_seen": 1}))
        self.put("b", since=NULL)  # a folder that first appears while the tracker runs is a first sight as well
        self.eventually(lambda: self.row(self.key("b")))
        r = self.row(self.key("b"))  # a tracker.json met after the start is not read; the wait began at this poll
        self.assertEqual((r["priority"], r["lifecycle"], self.tracker_json(self.key("b"))["waiting_since"]),
                         ("medium", "active", self.sb.now))
        self.sb.wait_polls(2)
        self.assertEqual(self.notices(), [])
        self.edit(self.key("a"), state="running", kind=None)
        self.eventually(lambda: self.row(self.key("a"))["state"] == "running")
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now + 1)
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳ Task a"])  # the first wait it was seen to begin
        self.assertEqual(self.count_after(), 1)

    def test_a_new_hook_session_does_not_alert_at_session_start(self):
        """Rules: R-ENG-10"""
        self.sb.write_config({})
        self.sb.start_tracker()
        s = self.sb.session_proc()
        s.hook(ev("SessionStart", source="startup", cwd=self.sb.root))
        self.eventually(lambda: self.row())
        self.assertEqual(self.row()["state"], "waiting")
        self.sb.wait_polls(2)
        self.assertEqual(self.notices(), [])
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        self.eventually(lambda: self.row()["state"] == "running")
        s.hook(ev("Stop", last_assistant_message="Done"))
        self.eventually(self.notices)

    def test_a_first_sight_counts_the_reminders_already_due_without_sending_them(self):
        """Rules: R-ENG-11"""
        self.put("a", since=utc(2026, 3, 2, 15, 30))  # 1.5 business hours Monday + 1 Tuesday = 2.5: two are due
        self.sb.start_tracker()
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.tracker_json(self.key("a"))["reminders_sent"], 2)
        self.assertEqual(self.tracker_json(self.key("a"))["waiting_since"], utc(2026, 3, 2, 15, 30))
        self.sb.set_now(utc(2026, 3, 3, 10, 29))
        self.sb.wait_polls(2)
        self.assertEqual(self.notices(), [])
        self.sb.set_now(utc(2026, 3, 3, 10, 31))
        self.eventually(self.notices)
        self.assertEqual(self.notices()[0][0], "⏰ Task a · waiting 3h")

    def test_a_first_sight_flags_a_long_wait_or_a_gone_process_for_cleanup_without_an_alert(self):
        """Rules: R-ENG-12"""
        self.put("old", since=self.sb.now - 3 * 86400)
        s = self.hooked()
        s.end()  # its process is gone before the tracker ever looks
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("old"))["orphan_reason"], "no reply after 8 business hours")
        gone = self.row()
        self.assertEqual((gone["state"], gone["lifecycle"], gone["orphan_reason"]),
                         ("gone", "orphan", "process exited without SessionEnd"))
        self.assertEqual(self.count_after(), 0)

    def test_a_first_sight_of_a_session_that_has_ended_is_done_without_an_alert(self):
        """Rules: R-ENG-13"""
        self.put("a", state="ended", kind=NULL)
        self.sb.start_tracker()
        r = self.row(self.key("a"))
        self.assertEqual((r["lifecycle"], r["section"], r["done_at"]), ("done", "done", self.sb.now))
        self.assertEqual(self.count_after(), 0)


class Alerts(EngineCase):
    def test_a_session_that_ends_its_turn_alerts_once_and_not_again_for_the_same_wait(self):
        """Rules: R-ENG-14, R-ENG-15, R-ENG-52"""
        s = self.alerting(message="Shall I open the PR?")
        self.assertEqual(self.notices(), [("⏳ Fix the widget", "Fix the widget · Needs: Shall I open the PR?", "Glass")])
        self.assertEqual(self.count_after(), 1)
        t = self.tracker_json(KEY)
        self.assertEqual((t["waiting_since"], t["alerted_at"], t["reminders_sent"], t["last_state"]),
                         (self.sb.now, self.sb.now, 0, "waiting"))
        self.edit(KEY, kind="question")  # the kind changing inside the wait is no new wait
        self.edit(KEY, kind="permission")
        self.assertEqual(self.count_after(), 1)
        self.sb.stop_tracker()
        self.sb.start_tracker()  # a restart does not repeat it either
        self.assertEqual(self.count_after(), 1)

    def test_a_wait_that_begins_with_no_known_start_counts_from_the_poll_that_sees_it(self):
        """Rules: R-ENG-14"""
        self.put("a", state="running", kind=NULL)
        self.sb.start_tracker()
        self.tick(300)
        self.edit(self.key("a"), state="waiting", kind="permission", since=NULL)
        self.eventually(self.notices)
        self.assertEqual(self.tracker_json(self.key("a"))["waiting_since"], self.sb.now)

    def test_running_again_ends_the_wait_and_the_next_wait_alerts_again(self):
        """Rules: R-ENG-16"""
        s = self.alerting()
        s.hook(ev("UserPromptSubmit", prompt="Next"))
        self.eventually(lambda: self.row()["state"] == "running")
        t = self.tracker_json(KEY)
        self.assertEqual((t["waiting_since"], t["alerted_at"], t["reminders_sent"], t["last_state"]),
                         (None, None, 0, "running"))
        self.assertEqual(self.row()["waiting_since"], None)
        self.tick(60)
        s.hook(ev("Stop", last_assistant_message="Again"))
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles(), ["⏳ Fix the widget"] * 2)

    def test_a_session_that_ran_between_two_polls_is_seen_by_its_newer_wait_start_and_alerts_again(self):
        """Rules: R-ENG-17"""
        self.put("a", since=self.sb.now - 120)
        self.sb.start_tracker()
        self.tick(60)
        self.edit(self.key("a"), since=self.sb.now - 30)  # still waiting, but began later: it ran in between
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳ Task a"])
        self.assertEqual(self.tracker_json(self.key("a"))["waiting_since"], self.sb.now - 30)
        self.assertEqual(self.tracker_json(self.key("a"))["last_state"], "waiting")

    def test_a_newer_wait_start_takes_a_parked_or_flagged_or_done_session_back_to_active_and_alerts(self):
        """Rules: R-ENG-17"""
        for sid in ("park", "orph", "fin"):
            self.put(sid, since=self.sb.now - 600)
        self.sb.write_config({"orphan_business_hours": 0.25})
        self.put("orph", since=self.sb.now - 1200)
        self.sb.start_tracker()
        self.sb.write_config({"orphan_business_hours": 100})
        self.post(self.key("park"), "park")
        self.post(self.key("fin"), "priority", {"priority": "high"})
        self.post(self.key("fin"), "done")
        self.assertEqual(self.row(self.key("orph"))["lifecycle"], "orphan")
        self.tick(60)
        for sid in ("park", "orph", "fin"):
            self.edit(self.key(sid), since=self.sb.now - 5)
        self.eventually(lambda: len(self.notices()) == 3)
        for sid in ("park", "orph", "fin"):
            r = self.row(self.key(sid))
            self.assertEqual((r["lifecycle"], r["parked"], r["orphan_reason"], r["done_at"]),
                             ("active", False, "", None), sid)
        self.assertEqual(self.row(self.key("fin"))["section"], "high")  # a done session keeps its priority

    def test_an_unchanged_or_unknown_wait_start_is_no_evidence_that_the_session_ran(self):
        """Rules: R-ENG-17"""
        self.put("a", since=self.sb.now - 120)
        self.sb.start_tracker()
        self.post(self.key("a"), "park")
        self.edit(self.key("a"), since=self.sb.now - 120, updated=self.sb.now)  # same wait, other facts moved
        self.sb.wait_polls(2)
        self.edit(self.key("a"), since=NULL)  # an unknown start proves nothing
        self.sb.wait_polls(2)
        self.assertEqual((self.row(self.key("a"))["parked"], self.notices()), (True, []))
        self.edit(self.key("a"), since=self.sb.now - 120 + 0.0004)  # a start no more than a millisecond later
        self.sb.wait_polls(2)
        self.assertEqual((self.row(self.key("a"))["parked"], self.notices()), (True, []))

    def test_an_opencode_session_the_user_has_viewed_since_it_went_idle_gets_no_first_alert_but_keeps_its_clock(self):
        """Rules: R-ENG-18"""
        self.oc_world([self.oc_session("ses_v", updated=300)], active=["ses_v"])
        self.sb.start_tracker()
        self.assertEqual(self.row("oc-ses_v")["state"], "running")
        self.tick(10)
        # idle 5 s ago and viewed 5 s ago: viewed at or after the idle moment
        self.oc_world([self.oc_session("ses_v", updated=5, idle=5, viewed=5)])
        self.eventually(lambda: self.row("oc-ses_v")["state"] == "waiting")
        self.sb.wait_polls(2)
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.row("oc-ses_v")["waiting_since"], self.sb.now - 5)
        self.tick(3600)  # its reminders still come
        self.oc_world([self.oc_session("ses_v", updated=3605, idle=3605, viewed=3605)])
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏰ OC task · waiting 1h"])

    def test_a_viewed_wait_still_gets_the_reminders_that_are_already_due_at_that_poll(self):
        """Rules: R-ENG-96
        Quirk: R-ENG-96"""
        self.sb.set_now(utc(2026, 3, 3, 13, 0))
        self.oc_world([self.oc_session("ses_v", updated=300)], active=["ses_v"])
        self.sb.start_tracker()
        three = 3 * 3600  # idle at 10:00, viewed at once: three business hours old
        self.oc_world([self.oc_session("ses_v", updated=three, idle=three, viewed=three)])
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏰ OC task · waiting 3h"])
        self.assertEqual(self.count_after(), 1)

    def test_an_opencode_session_viewed_before_it_went_idle_alerts(self):
        """Rules: R-ENG-18"""
        self.oc_world([self.oc_session("ses_v", updated=300)], active=["ses_v"])
        self.sb.start_tracker()
        self.tick(10)
        self.oc_world([self.oc_session("ses_v", updated=5, idle=5, viewed=60)])
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳ OC task"])

    def test_a_session_flagged_by_a_dead_process_alerts_once_and_a_session_that_ended_never_alerts(self):
        """Rules: R-ENG-26, R-ENG-36"""
        s = self.hooked()
        self.put("end", state="running", kind=NULL)
        self.sb.start_tracker()
        s.end()
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        self.eventually(self.notices)
        self.assertEqual(self.notices(), [("🧹 Fix the widget · possibly orphaned",
                                          "Fix the widget · process exited without SessionEnd", "Glass")])
        self.edit(self.key("end"), state="ended", kind=NULL)
        self.assertEqual(self.count_after(), 1)  # the ended one is done and quiet, the gone one not repeated
        self.assertEqual(self.row(self.key("end"))["lifecycle"], "done")


class Reminders(EngineCase):
    def test_a_waiting_session_gets_a_reminder_for_each_business_hour_of_waiting(self):
        """Rules: R-ENG-19, R-ENG-52"""
        self.alerting()
        for hours in (1, 2):
            self.sb.set_now(DEFAULT_NOW + hours * 3600 - 1)
            self.assertEqual(self.count_after(), hours)  # one second short of the hour: nothing yet
            self.sb.set_now(DEFAULT_NOW + hours * 3600)
            self.eventually(lambda: len(self.notices()) == hours + 1)
            self.assertEqual(self.notices()[-1],
                             ("⏰ Fix the widget · waiting %dh" % hours, "Fix the widget · Needs: All done", "Glass"))
        self.assertEqual(self.tracker_json(KEY)["reminders_sent"], 2)

    def test_the_reminder_hours_are_shown_whole_or_with_one_decimal_place(self):
        """Rules: R-ENG-19"""
        self.alerting({"reminder_business_hours": 0.25})
        self.sb.advance(900)
        self.eventually(lambda: len(self.notices()) == 2)
        self.sb.advance(900)
        self.eventually(lambda: len(self.notices()) == 3)
        self.sb.advance(900)
        self.eventually(lambda: len(self.notices()) == 4)
        self.sb.advance(900)
        self.eventually(lambda: len(self.notices()) == 5)
        self.assertEqual(self.titles()[1:], ["⏰ Fix the widget · waiting 0.2h", "⏰ Fix the widget · waiting 0.5h",
                                              "⏰ Fix the widget · waiting 0.8h", "⏰ Fix the widget · waiting 1h"])

    def test_several_hours_that_fall_due_together_make_one_reminder_naming_all_of_them(self):
        """Rules: R-ENG-20"""
        self.alerting()
        self.sb.advance(5 * 3600)
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Fix the widget · waiting 5h")
        self.assertEqual(self.count_after(), 2)
        self.assertEqual(self.tracker_json(KEY)["reminders_sent"], 5)
        self.sb.advance(3600)
        self.eventually(lambda: len(self.notices()) == 3)
        self.assertEqual(self.titles()[2], "⏰ Fix the widget · waiting 6h")

    def test_the_waiting_clock_stops_outside_working_hours_so_no_reminder_comes_overnight_or_at_the_weekend(self):
        """Rules: R-ENG-21"""
        self.alerting(now=utc(2026, 3, 3, 16, 30))  # Tuesday: half an hour of the working day left
        self.sb.set_now(utc(2026, 3, 4, 9, 29))     # Wednesday morning
        self.assertEqual(self.count_after(), 1)
        self.sb.set_now(utc(2026, 3, 4, 9, 30))
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Fix the widget · waiting 1h")

    def test_a_weekend_adds_no_waiting_time(self):
        """Rules: R-ENG-21"""
        self.alerting(now=utc(2026, 3, 6, 16, 30))  # Friday
        self.sb.set_now(utc(2026, 3, 9, 9, 29))
        self.assertEqual(self.count_after(), 1)
        self.sb.set_now(utc(2026, 3, 9, 9, 31))
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Fix the widget · waiting 1h")

    def test_a_session_not_yet_waiting_long_enough_for_a_second_alert_gets_the_reminder_only_after_its_hour(self):
        """Rules: R-ENG-19"""
        s = self.alerting()
        self.tick(1800)
        s.hook(ev("UserPromptSubmit", prompt="Next"))  # runs again: the reminder count starts over
        self.eventually(lambda: self.row()["state"] == "running")
        s.hook(ev("Stop", last_assistant_message="Second"))
        self.eventually(lambda: len(self.notices()) == 2)
        self.sb.advance(3599)
        self.assertEqual(self.count_after(), 2)  # one hour from the first alert but not from the new wait
        self.sb.advance(2)
        self.eventually(lambda: len(self.notices()) == 3)


class Orphans(EngineCase):
    def test_a_session_waiting_for_the_orphan_hours_is_flagged_with_one_alert_instead_of_a_reminder(self):
        """Rules: R-ENG-22, R-ENG-23, R-ENG-52, R-ENG-53"""
        self.alerting(message="Shall I continue?\nYes or no")
        self.sb.set_now(utc(2026, 3, 3, 17, 0))  # seven business hours: a reminder, not yet an orphan
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Fix the widget · waiting 7h")
        self.sb.set_now(utc(2026, 3, 4, 9, 59))
        self.assertEqual(self.count_after(), 2)  # 7h59: the 7th reminder is sent, the 8th is not due and the flag is not yet
        self.sb.set_now(utc(2026, 3, 4, 10, 0))  # eight business hours
        self.eventually(lambda: len(self.notices()) == 3)
        self.assertEqual(self.notices()[2], ("🧹 Fix the widget · possibly orphaned",
                                            "Fix the widget · no reply after 8 business hours"
                                            " · Needs: Shall I continue? Yes or no", "Glass"))
        r = self.row()
        self.assertEqual((r["lifecycle"], r["section"], r["orphan_reason"]),
                         ("orphan", "cleanup", "no reply after 8 business hours"))
        self.sb.advance(5 * 3600)  # a flagged session gets no more reminders
        self.assertEqual(self.count_after(), 3)
        t = self.tracker_json(KEY)
        self.assertEqual((t["lifecycle"], t["orphan_reason"]), ("orphan", "no reply after 8 business hours"))

    def test_a_wait_that_is_past_the_orphan_hours_when_it_begins_sends_the_first_alert_and_then_the_orphan_alert(self):
        """Rules: R-ENG-95"""
        self.sb.write_config({"orphan_business_hours": 0})
        self.put("a", state="running", kind=NULL)
        self.sb.start_tracker()
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles(), ["⏳ Task a", "🧹 Task a · possibly orphaned"])
        self.assertEqual(self.notices()[1][1], "Task a · no reply after 0 business hours")
        self.assertEqual(self.count_after(), 2)

    def test_a_negative_orphan_time_flags_a_session_as_soon_as_it_waits(self):
        """Rules: R-ENG-99
        Quirk: R-ENG-99"""
        self.sb.write_config({"orphan_business_hours": -1})
        self.put("a", state="running", kind=NULL)
        self.sb.start_tracker()
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.row(self.key("a"))["orphan_reason"], "no reply after -1 business hours")

    def test_the_orphan_hours_may_be_fractional_and_are_written_without_a_decimal_point_only_when_whole(self):
        """Rules: R-ENG-22"""
        self.alerting({"orphan_business_hours": 0.5})
        self.sb.advance(1800)
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        self.assertEqual(self.row()["orphan_reason"], "no reply after 0.5 business hours")

    def test_a_flagged_session_that_runs_again_is_active_again_and_its_reason_is_cleared(self):
        """Rules: R-ENG-24"""
        s = self.alerting({"orphan_business_hours": 0.5})
        self.tick(1800)
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        s.hook(ev("UserPromptSubmit", prompt="Next"))
        self.eventually(lambda: self.row()["lifecycle"] == "active")
        self.assertEqual((self.row()["orphan_reason"], self.row()["section"]), ("", "medium"))
        self.assertIsNone(self.tracker_json(KEY)["waiting_since"])

    def test_keep_restarts_the_orphan_clock_and_skips_the_reminders_already_due(self):
        """Rules: R-ENG-25"""
        self.alerting()
        self.sb.set_now(utc(2026, 3, 4, 10, 0))
        self.eventually(lambda: len(self.notices()) == 2)  # the first alert and the orphan alert (no reminder before it)
        n = 2
        self.assertEqual(self.row()["lifecycle"], "orphan")
        self.assertEqual(self.post(KEY, "keep"), (200, {"ok": True}))
        r = self.row()
        self.assertEqual((r["lifecycle"], r["orphan_reason"], r["section"]), ("active", "", "medium"))
        self.assertEqual(self.tracker_json(KEY)["orphan_restart_at"], self.sb.now)
        self.sb.advance(1800)
        self.assertEqual(self.count_after(), n)  # no reminder for the nine hours already waited
        self.sb.advance(1800)  # Wednesday 11:00: the ninth hour
        self.eventually(lambda: len(self.notices()) == n + 1)
        self.assertEqual(self.titles()[-1], "⏰ Fix the widget · waiting 9h")
        self.sb.set_now(utc(2026, 3, 5, 9, 59))  # seven business hours after the keep (Wednesday 10:00)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["lifecycle"], "active")
        self.sb.set_now(utc(2026, 3, 5, 10, 0))  # eight
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        self.eventually(lambda: self.titles()[-1] == "🧹 Fix the widget · possibly orphaned")

    def test_keep_does_nothing_to_a_session_that_is_not_flagged(self):
        """Rules: R-ENG-25"""
        self.alerting()
        before = self.tracker_json(KEY)
        self.assertEqual(self.post(KEY, "keep"), (200, {"ok": True}))
        self.sb.wait_polls(2)
        self.assertEqual(self.tracker_json(KEY), before)

    def test_a_process_that_is_gone_flags_the_session_with_its_own_reason_and_keep_does_not_hold(self):
        """Rules: R-ENG-26, R-ENG-27
        Quirk: R-ENG-27"""
        s = self.hooked()
        self.sb.start_tracker()
        s.end()
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        self.eventually(self.notices)
        r = self.row()
        self.assertEqual((r["state"], r["kind"], r["orphan_reason"], r["section"]),
                         ("gone", None, "process exited without SessionEnd", "cleanup"))
        self.assertEqual(self.count_after(), 1)  # flagged once, not at every poll
        self.assertEqual(self.post(KEY, "keep"), (200, {"ok": True}))  # the process is still gone: flagged again
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.row()["lifecycle"], "orphan")
        self.assertEqual(self.titles(), ["🧹 Fix the widget · possibly orphaned"] * 2)

    def test_a_parked_session_whose_process_is_gone_is_not_flagged_until_unparked(self):
        """Rules: R-ENG-26"""
        s = self.hooked()
        self.sb.start_tracker()
        self.post(KEY, "park")
        s.end()
        self.eventually(lambda: self.row()["state"] == "gone")
        self.assertEqual((self.row()["lifecycle"], self.count_after()), ("active", 0))
        self.post(KEY, "unpark")
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")
        self.eventually(self.notices)

    def test_a_session_that_ends_its_own_process_with_session_end_is_done_not_flagged(self):
        """Rules: R-ENG-26"""
        s = self.hooked()
        self.sb.start_tracker()
        s.hook(ev("SessionEnd"))
        s.end()
        self.eventually(lambda: self.row()["lifecycle"] == "done")
        self.assertEqual(self.count_after(), 0)


class Parking(EngineCase):
    def test_a_parked_session_gets_no_alert_reminder_or_orphan_flag_but_its_wait_is_still_timed(self):
        """Rules: R-ENG-28"""
        s = self.hooked()
        self.sb.start_tracker()
        self.assertEqual(self.post(KEY, "park"), (200, {"ok": True}))
        s.hook(ev("Stop", last_assistant_message="Done"))
        self.eventually(lambda: self.row()["state"] == "waiting")
        self.sb.advance(3 * 86400)  # three days, nine business hours at least
        self.sb.wait_polls(2)
        r = self.row()
        self.assertEqual((r["parked"], r["lifecycle"], r["section"], r["waiting_since"]), (True, "active", "parked", DEFAULT_NOW))
        self.assertEqual(self.notices(), [])
        self.assertEqual(r["business_wait_seconds"], 24 * 3600)  # Tuesday 10:00 to Friday 10:00

    def test_a_parked_session_that_runs_again_is_unparked(self):
        """Rules: R-ENG-28"""
        s = self.hooked()
        self.sb.start_tracker()
        self.post(KEY, "park")
        s.hook(ev("Stop", last_assistant_message="Done"))
        self.eventually(lambda: self.row()["state"] == "waiting")
        s.hook(ev("UserPromptSubmit", prompt="Next"))
        self.eventually(lambda: self.row()["state"] == "running")
        r = self.row()
        self.assertEqual((r["parked"], r["section"]), (False, "medium"))

    def test_unpark_does_not_replay_the_reminders_it_missed_and_restarts_the_orphan_clock(self):
        """Rules: R-ENG-29"""
        self.alerting()
        self.post(KEY, "park")
        self.tick(3 * 3600)  # Tuesday 13:00
        self.sb.wait_polls(2)
        self.assertEqual(self.post(KEY, "unpark"), (200, {"ok": True}))
        self.assertEqual((self.row()["parked"], self.row()["section"]), (False, "medium"))
        self.assertEqual(self.tracker_json(KEY)["orphan_restart_at"], self.sb.now)
        self.assertEqual(self.count_after(), 1)
        self.sb.advance(1800)
        self.assertEqual(self.count_after(), 1)
        self.sb.advance(1800)  # 14:00: the fourth hour of waiting
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Fix the widget · waiting 4h")
        self.sb.set_now(utc(2026, 3, 4, 12, 59))  # seven business hours after the unpark (Tuesday 13:00)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["lifecycle"], "active")
        self.sb.set_now(utc(2026, 3, 4, 13, 0))
        self.eventually(lambda: self.row()["lifecycle"] == "orphan")

    def test_unpark_of_a_session_that_is_not_parked_changes_nothing(self):
        """Rules: R-ENG-29"""
        self.alerting()
        before = self.tracker_json(KEY)
        self.assertEqual(self.post(KEY, "unpark"), (200, {"ok": True}))
        self.sb.wait_polls(2)
        self.assertEqual(self.tracker_json(KEY), before)

    def test_only_an_active_session_can_be_parked(self):
        """Rules: R-ENG-28"""
        self.put("fin")
        self.put("orph", since=self.sb.now - 3 * 86400)
        self.sb.start_tracker()
        self.post(self.key("fin"), "done")
        self.assertEqual(self.post(self.key("fin"), "park"), (200, {"ok": True}))
        self.assertEqual(self.post(self.key("orph"), "park"), (200, {"ok": True}))
        self.sb.wait_polls(2)
        self.assertEqual((self.row(self.key("fin"))["parked"], self.row(self.key("orph"))["parked"]), (False, False))
        self.assertEqual((self.row(self.key("fin"))["section"], self.row(self.key("orph"))["section"]), ("done", "cleanup"))


class Background(EngineCase):
    def bg(self, **cfg):
        """A running session that has just stopped with background work out, tracker running."""
        self.sb.write_config(cfg)
        self.put("a", state="running", kind=NULL, needs="Waiting on reviewers.")
        self.sb.start_tracker()
        self.edit(self.key("a"), kind="background", since=self.sb.now)
        self.eventually(lambda: self.row(self.key("a"))["kind"] == "background")

    def test_a_session_stopped_with_background_work_out_is_not_alerted_before_the_wait_is_over(self):
        """Rules: R-ENG-31"""
        self.bg()
        self.sb.advance(30 * 60 - 1)
        self.assertEqual(self.count_after(), 0)
        t = self.tracker_json(self.key("a"))
        self.assertEqual((t["waiting_since"], t["last_state"]), (None, "running"))
        self.assertEqual((self.row(self.key("a"))["state"], self.row(self.key("a"))["kind"]), ("running", "background"))

    def test_after_the_wait_it_alerts_once_timed_from_the_stop_with_the_background_text(self):
        """Rules: R-ENG-32, R-ENG-33"""
        self.bg()
        self.sb.advance(30 * 60)
        self.eventually(self.notices)
        self.assertEqual(self.notices(), [("⏳ Task a", "Task a · Needs: Background work not back after 30+ min:"
                                          " Waiting on reviewers.", "Glass")])
        t = self.tracker_json(self.key("a"))
        self.assertEqual((t["waiting_since"], t["alerted_at"], t["reminders_sent"]),
                         (DEFAULT_NOW, DEFAULT_NOW + 1800, 0))
        self.assertEqual(self.count_after(), 1)
        r = self.row(self.key("a"))  # the card keeps saying it is running in the background
        self.assertEqual((r["state"], r["kind"], r["waiting_since"], r["section"]), ("running", "background", None, "medium"))

    def check_wait(self, minutes, shown):
        self.bg(background_wait_minutes=minutes)
        self.sb.advance(minutes * 60 - 1)
        self.assertEqual(self.count_after(), 0)
        self.sb.advance(1)
        self.eventually(self.notices)
        self.assertIn("Needs: Background work not back after %s+ min: " % shown, self.notices()[0][1])

    def test_the_wait_is_background_wait_minutes_and_a_whole_number_of_them_is_written_without_a_decimal_point(self):
        """Rules: R-ENG-32"""
        self.check_wait(90, "90")

    def test_a_fractional_wait_is_written_with_its_decimals(self):
        """Rules: R-ENG-32"""
        self.check_wait(0.5, "0.5")

    def test_the_reminders_of_a_session_alerted_by_the_wait_run_from_the_stop(self):
        """Rules: R-ENG-34"""
        self.bg(background_wait_minutes=90)
        self.sb.advance(90 * 60)  # the alert covers the first hour's reminder
        self.eventually(self.notices)
        self.assertEqual(self.tracker_json(self.key("a"))["reminders_sent"], 1)
        self.sb.advance(30 * 60 - 1)
        self.assertEqual(self.count_after(), 1)
        self.sb.advance(1)  # two business hours after the stop
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Task a · waiting 2h")

    def test_a_stop_that_has_nothing_out_alerts_as_usual_and_waking_clears_the_wait(self):
        """Rules: R-ENG-35"""
        self.bg()
        self.tick(60)
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)  # the next Stop: nothing out
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳ Task a"])
        self.assertEqual(self.notices()[0][1], "Task a · Needs: Waiting on reviewers.")
        self.edit(self.key("a"), state="running", kind=NULL)
        self.eventually(lambda: self.tracker_json(self.key("a"))["waiting_since"] is None)
        self.edit(self.key("a"), kind="background", since=self.sb.now)
        self.sb.advance(1800)
        self.eventually(lambda: len(self.notices()) == 2)

    def test_a_real_stop_after_the_wait_alert_alerts_again_and_waking_after_it_clears_the_wait(self):
        """Rules: R-ENG-35"""
        self.bg()
        self.tick(1800)
        self.eventually(self.notices)
        self.tick(60)
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏳ Task a")
        self.edit(self.key("a"), state="running", kind=NULL, since=self.sb.now)
        self.eventually(lambda: self.tracker_json(self.key("a"))["waiting_since"] is None)
        self.assertEqual(self.count_after(), 2)

    def test_work_stopped_with_no_known_stop_time_never_alerts(self):
        """Rules: R-ENG-31"""
        self.put("a", state="running", kind="background", since=NULL)
        self.sb.start_tracker()
        self.sb.advance(10 * 3600)
        self.assertEqual(self.count_after(), 0)


class Done(EngineCase):
    def finished_lines(self):
        return [l for l in self.worklog_text().splitlines() if "Finished" in l]

    def test_session_end_makes_a_session_done_once_with_no_alert(self):
        """Rules: R-ENG-36"""
        s = self.hooked()
        self.sb.start_tracker()
        self.tick(60)
        s.hook(ev("SessionEnd"))
        self.eventually(lambda: self.row()["lifecycle"] == "done")
        r = self.row()
        self.assertEqual((r["section"], r["state"], r["done_at"]), ("done", "ended", self.sb.now))
        self.sb.advance(60)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["done_at"], DEFAULT_NOW + 60)  # not stamped again
        self.assertEqual(self.notices(), [])
        t = self.tracker_json(KEY)
        self.assertEqual((t["lifecycle"], t["done_at"], t["last_state"]), ("done", DEFAULT_NOW + 60, "ended"))

    def test_a_finish_request_from_the_agent_makes_a_session_done_once(self):
        """Rules: R-ENG-37"""
        self.alerting()
        self.tick(30)
        r = self.sb.run("bin/agent-state", "done", KEY)
        self.assertEqual((r.returncode, r.stdout), (0, "marked %s done\n" % KEY))
        self.eventually(lambda: self.row()["lifecycle"] == "done")
        self.assertEqual(self.row()["done_at"], self.sb.now)
        self.assertEqual(self.tracker_json(KEY)["done_seen_ts"], self.sb.now)
        self.assertEqual(len(self.finished_lines()), 1)
        self.sb.advance(30)
        self.sb.wait_polls(2)
        self.assertEqual((self.row()["done_at"], len(self.finished_lines())), (DEFAULT_NOW + 30, 1))

    def test_the_done_button_finishes_an_active_or_flagged_session_and_does_nothing_to_one_already_done(self):
        """Rules: R-ENG-38"""
        self.put("a")
        self.put("orph", since=self.sb.now - 3 * 86400)
        self.sb.start_tracker()
        for sid in ("a", "orph"):
            self.assertEqual(self.post(self.key(sid), "done"), (200, {"ok": True}))
            self.assertEqual(self.row(self.key(sid))["done_at"], self.sb.now)
        self.tick(120)
        self.assertEqual(self.post(self.key("a"), "done"), (200, {"ok": True}))
        self.assertEqual(self.row(self.key("a"))["done_at"], DEFAULT_NOW)  # the first time stands
        self.assertEqual(self.tracker_json(self.key("a"))["done_at"], DEFAULT_NOW)

    def test_a_done_session_never_alerts_reminds_or_is_flagged_but_still_follows_what_it_does(self):
        """Rules: R-ENG-39"""
        s = self.alerting()
        self.post(KEY, "done")
        n = len(self.notices())
        self.tick(10 * 3600)
        self.assertEqual(self.count_after(), n)
        self.assertEqual((self.row()["lifecycle"], self.row()["state"]), ("done", "waiting"))
        s.hook(ev("SessionEnd"))
        self.eventually(lambda: self.row()["state"] == "ended")
        self.assertEqual(self.row()["lifecycle"], "done")
        self.assertEqual(self.tracker_json(KEY)["last_state"], "waiting")  # `ended` is not recorded for a done session

    def test_a_done_session_that_runs_again_after_waiting_is_active_again_keeping_its_priority(self):
        """Rules: R-ENG-40"""
        s = self.alerting()
        self.post(KEY, "priority", {"priority": "high"})
        self.post(KEY, "done")
        self.assertEqual(self.row()["section"], "done")
        s.hook(ev("UserPromptSubmit", prompt="One more thing"))
        self.eventually(lambda: self.row()["lifecycle"] == "active")
        r = self.row()
        self.assertEqual((r["section"], r["priority"], r["done_at"], r["parked"]), ("high", "high", None, False))
        t = self.tracker_json(KEY)
        self.assertEqual((t["lifecycle"], t["done_at"], t["waiting_since"]), ("active", None, None))
        self.tick(60)
        s.hook(ev("Stop", last_assistant_message="Again"))  # and it alerts again like any session
        self.eventually(lambda: len(self.notices()) == 2)

    def test_a_session_marked_done_while_running_stays_done_until_it_has_waited_and_run_again(self):
        """Rules: R-ENG-40"""
        s = self.hooked()
        self.sb.start_tracker()
        self.post(KEY, "done")
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["lifecycle"], "done")  # still running: nothing new
        s.hook(ev("Stop", last_assistant_message="Done"))
        self.eventually(lambda: self.row()["state"] == "waiting")
        self.assertEqual(self.row()["lifecycle"], "done")
        s.hook(ev("UserPromptSubmit", prompt="Next"))
        self.eventually(lambda: self.row()["lifecycle"] == "active")

    def test_an_old_finish_request_does_not_finish_a_session_that_ran_again(self):
        """Rules: R-ENG-37"""
        s = self.alerting()
        self.tick(30)
        self.sb.run("bin/agent-state", "done", KEY)
        self.eventually(lambda: self.row()["lifecycle"] == "done")
        s.hook(ev("UserPromptSubmit", prompt="Next"))
        self.eventually(lambda: self.row()["lifecycle"] == "active")
        self.tick(30)
        s.hook(ev("Stop", last_assistant_message="Again"))
        self.eventually(lambda: len(self.notices()) == 2)
        self.sb.wait_polls(2)
        self.assertEqual(self.row()["lifecycle"], "active")
        self.tick(30)
        self.sb.run("bin/agent-state", "done", KEY)  # a newer request does finish it
        self.eventually(lambda: self.row()["lifecycle"] == "done")

    def test_a_finish_request_that_arrives_while_the_session_is_done_is_taken_only_after_it_runs_again(self):
        """Rules: R-ENG-92
        Quirk: R-ENG-92"""
        s = self.alerting()
        self.post(KEY, "done")
        self.tick(30)
        r = self.sb.run("bin/agent-state", "done", KEY)  # newer than the button, but the session is done already
        self.assertEqual(r.returncode, 0, r.stderr)
        self.sb.wait_polls(2)
        self.assertEqual((self.tracker_json(KEY)["done_at"], self.tracker_json(KEY)["done_seen_ts"]), (DEFAULT_NOW, 0.0))
        s.hook(ev("UserPromptSubmit", prompt="Next"))  # it runs again: active, then the old request finishes it again
        self.eventually(lambda: self.row()["done_at"] == DEFAULT_NOW + 30)
        r = self.row()
        self.assertEqual((r["lifecycle"], r["state"]), ("done", "running"))
        self.assertEqual(self.tracker_json(KEY)["done_seen_ts"], DEFAULT_NOW + 30)
        self.assertEqual(len(self.finished_lines()), 2)

    def test_done_on_a_parked_session_leaves_it_marked_parked_and_unpark_still_works(self):
        """Rules: R-ENG-98
        Quirk: R-ENG-98"""
        self.put("a")
        self.sb.start_tracker()
        self.post(self.key("a"), "park")
        self.post(self.key("a"), "done")
        r = self.row(self.key("a"))
        self.assertEqual((r["section"], r["lifecycle"], r["parked"]), ("done", "done", True))
        self.tick(60)
        self.assertEqual(self.post(self.key("a"), "unpark"), (200, {"ok": True}))
        r = self.row(self.key("a"))
        self.assertEqual((r["section"], r["parked"], self.tracker_json(self.key("a"))["orphan_restart_at"]),
                         ("done", False, self.sb.now))

    def test_a_done_session_leaves_the_dashboard_after_the_retention_and_its_folder_is_archived(self):
        """Rules: R-ENG-41"""
        self.hooked({"done_retention_hours": 1})
        self.sb.start_tracker()
        self.post(KEY, "done")
        self.sb.advance(3599)
        self.sb.wait_polls(2)
        self.assertIsNotNone(self.row())
        self.sb.advance(1)  # exactly the retention counted from the moment it was marked done
        self.eventually(lambda: self.row() is None)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, ".archive", KEY, "facts.json")))
        self.assertFalse(os.path.exists(self.sdir(KEY)))
        self.assertEqual(self.post(KEY, "park"), (404, {"error": "no such session"}))

    def test_a_done_session_whose_facts_can_no_longer_be_read_still_ages_out(self):
        """Rules: R-ENG-41"""
        self.put("a")
        self.sb.write_config({"done_retention_hours": 1})
        self.sb.start_tracker()
        self.post(self.key("a"), "done")
        os.unlink(os.path.join(self.sdir(self.key("a")), "facts.json"))
        self.sb.advance(3600)
        self.eventually(lambda: os.path.isdir(os.path.join(self.sb.state, ".archive", self.key("a"))))
        self.assertIsNone(self.row(self.key("a")))


class WorkLogHandOff(EngineCase):
    """When the engine hands something to the work log; the entry formats belong to the work-log stage."""

    def test_the_final_entry_is_written_once_when_a_session_is_done_and_names_what_is_known_of_it(self):
        """Rules: R-ENG-42"""
        self.put("plain", state="running", kind=NULL, prompt="Fix the widget")
        self.put("sum", state="running", kind=NULL, prompt="Write the docs")
        self.put("log", state="running", kind=NULL, prompt="Tidy the logs")
        self.sb.start_tracker()
        self.write(self.key("sum"), "summary.txt", "Docs written.\n")
        self.write(self.key("log"), "log.jsonl", json.dumps({"ts": "2026-03-03T10:00:00+00:00", "text": "Opened PR 12"}) + "\n")
        self.sb.wait_polls(2)
        for sid in ("plain", "sum", "log"):
            self.edit(self.key(sid), state="ended", kind=NULL)
        self.eventually(lambda: all(self.row(self.key(s))["lifecycle"] == "done" for s in ("plain", "sum", "log")))
        self.sb.wait_polls(2)
        lines = self.worklog_text().splitlines()
        self.assertIn("- 10:00 · Finished: Fix the widget", lines)
        self.assertIn("- 10:00 · Write the docs: Finished. Docs written.", lines)
        self.assertIn("- 10:00 · Tidy the logs: Finished.", lines)
        self.assertEqual(len([l for l in lines if "Finished" in l]), 3)

    def test_a_session_that_never_showed_anything_leaves_no_final_entry(self):
        """Rules: R-ENG-42"""
        self.put("a", state="ended", kind=NULL, prompt="")
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("a"))["lifecycle"], "done")
        self.sb.wait_polls(2)
        self.assertEqual(self.worklog_text(), "")

    def test_each_way_of_finishing_writes_the_final_entry(self):
        """Rules: R-ENG-42"""
        for sid in ("button", "agent"):
            self.put(sid, prompt="Task " + sid)
        self.sb.start_tracker()
        self.post(self.key("button"), "done")
        self.sb.run("bin/agent-state", "done", self.key("agent"))
        self.eventually(lambda: self.worklog_text().count("Finished") == 2)
        self.assertIn("- 10:00 · Finished: Task button", self.worklog_text())
        self.assertIn("- 10:00 · Finished: Task agent", self.worklog_text())

    def test_each_complete_log_line_becomes_one_entry_labelled_with_the_sessions_title_and_is_never_repeated(self):
        """Rules: R-ENG-43"""
        self.put("a", state="running", kind=NULL, prompt="Fix the widget")
        self.sb.start_tracker()
        r = self.sb.run("bin/agent-state", "log", self.key("a"), "Opened PR 12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.eventually(lambda: "Opened PR 12" in self.worklog_text())
        self.assertIn("- 10:00 · Fix the widget: Opened PR 12", self.worklog_text().splitlines())
        self.sb.wait_polls(2)
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(self.worklog_text().count("Opened PR 12"), 1)
        self.sb.run("bin/agent-state", "title", self.key("a"), "Widget fix (ECHO-123)")
        self.tick(120)
        self.sb.run("bin/agent-state", "log", self.key("a"), "Opened PR 13")
        self.eventually(lambda: "Opened PR 13" in self.worklog_text())
        self.assertIn("- 10:02 · Widget fix (ECHO-123): Opened PR 13", self.worklog_text().splitlines())

    def test_log_lines_of_a_done_session_are_still_taken(self):
        """Rules: R-ENG-43"""
        self.put("a", prompt="Fix the widget")
        self.sb.start_tracker()
        self.post(self.key("a"), "done")
        self.sb.run("bin/agent-state", "log", self.key("a"), "Late note")
        self.eventually(lambda: "Late note" in self.worklog_text())

    def test_deleting_a_flagged_session_writes_no_final_entry(self):
        """Rules: R-ENG-44
        Quirk: R-ENG-44"""
        self.put("a", since=self.sb.now - 3 * 86400, prompt="Fix the widget")
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("a"))["lifecycle"], "orphan")
        self.assertEqual(self.post(self.key("a"), "delete"), (200, {"ok": True}))
        self.sb.wait_polls(2)
        self.assertNotIn("Finished", self.worklog_text())

    def test_deleting_a_flagged_session_drops_the_log_lines_written_since_the_last_poll(self):
        """Rules: R-ENG-44
        Quirk: R-ENG-44"""
        self.sb.write_config({"poll_seconds": 60})
        self.put("a", since=self.sb.now - 3 * 86400, prompt="Fix the widget")
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("a"))["lifecycle"], "orphan")
        r = self.sb.run("bin/agent-state", "log", self.key("a"), "Late note")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.post(self.key("a"), "delete"), (200, {"ok": True}))
        self.assertEqual(self.worklog_text(), "")  # the line was never read, and the folder has moved away

    def test_a_log_file_of_lines_that_cannot_be_read_still_counts_as_something_shown(self):
        """Rules: R-ENG-42"""
        self.put("a", state="running", kind=NULL, prompt="")
        self.write(self.key("a"), "log.jsonl", "not json\n")
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.edit(self.key("a"), state="ended", kind=NULL)
        self.eventually(lambda: "Finished" in self.worklog_text())
        self.assertIn("- 10:00 · Claude Code session in widgets: Finished.", self.worklog_text().splitlines())

    def test_a_record_written_by_the_agent_is_published_at_the_next_poll_if_it_has_a_body(self):
        """Rules: R-ENG-45"""
        self.put("a", prompt="Fix the widget")
        self.sb.start_tracker()
        record = "---\nweight: normal\noutcome: shipped\ntickets: [ECHO-123]\n---\nShipped the fix.\n"
        r = self.sb.run("bin/agent-state", "record", self.key("a"), record)
        self.assertEqual(r.returncode, 0, r.stderr)
        records = os.path.join(self.sb.worklog, "records")
        self.eventually(lambda: os.path.isdir(records) and any(f for _, _, fs in os.walk(records) for f in fs))
        # the file is written while the poll still holds its lock, tracker.json a moment later
        self.eventually(lambda: self.tracker_json(self.key("a"))["record_path"].startswith("records/2026-03/"))

    def test_a_record_with_no_body_is_not_published(self):
        """Rules: R-ENG-45"""
        self.put("a", prompt="Fix the widget")
        self.sb.start_tracker()
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: shipped\n---\n")  # written by hand
        self.sb.wait_polls(3)
        self.assertFalse(os.path.exists(os.path.join(self.sb.worklog, "records")))
        self.assertEqual(self.tracker_json(self.key("a"))["record_path"], "")

    def test_the_done_button_publishes_a_record_written_since_the_last_poll_before_the_entry(self):
        """Rules: R-ENG-45"""
        self.sb.write_config({"poll_seconds": 60})  # the next poll is a minute away: the button comes first
        self.put("a", prompt="Fix the widget")
        self.sb.start_tracker()
        self.write(self.key("a"), "record.md",
                   "---\nweight: normal\noutcome: shipped\n---\nShipped the fix. More detail.\n")
        self.post(self.key("a"), "done")
        rel = self.tracker_json(self.key("a"))["record_path"]
        self.assertTrue(rel.startswith("records/2026-03/"), rel)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.worklog, rel)))
        self.assertIn("- 10:00 · Fix the widget: Finished. Shipped the fix. (record: %s)" % rel, self.worklog_text())

    def published_files(self):
        return sorted(os.path.join(d, f) for d, _, fs in os.walk(os.path.join(self.sb.worklog, "records")) for f in fs)

    def test_a_changed_record_is_published_again_to_the_same_path_and_an_unchanged_one_is_left_alone(self):
        """Rules: R-ENG-90"""
        self.put("a", prompt="Fix the widget")
        self.sb.start_tracker()
        path = os.path.join(self.sdir(self.key("a")), "record.md")
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: shipped\n---\nShipped the fix.\n")
        self.eventually(lambda: self.tracker_json(self.key("a"))["record_path"])
        rel = self.tracker_json(self.key("a"))["record_path"]
        copy = os.path.join(self.sb.worklog, rel)
        write_atomic(copy, "hand edit\n")  # the tracker does not rewrite a copy while record.md is unchanged
        self.sb.wait_polls(3)
        self.assertEqual(read_text(copy), "hand edit\n")
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: shipped\n---\nShipped the real fix.\n")
        later = os.stat(path).st_mtime + 10
        os.utime(path, (later, later))
        self.eventually(lambda: "Shipped the real fix." in read_text(copy))
        self.assertEqual(self.published_files(), [copy])
        self.assertEqual(self.tracker_json(self.key("a"))["record_path"], rel)

    def test_a_record_that_is_not_text_is_not_published_and_does_not_stop_the_poll_or_other_sessions(self):
        """Rules: R-ENG-90"""
        self.put("a", prompt="Fix the widget")
        self.put("b", prompt="Write the docs")
        self.sb.start_tracker()
        with open(os.path.join(self.sdir(self.key("a")), "record.md"), "wb") as f:
            f.write(b"---\nweight: normal\n---\nbad \xff\xfe bytes.\n")
        self.write(self.key("b"), "summary.txt", "Second session summary\n")
        self.eventually(lambda: self.row(self.key("b"))["summary"] == "Second session summary")
        self.sb.wait_polls(2)
        self.assertEqual(self.published_files(), [])
        self.assertEqual(self.tracker_json(self.key("a"))["record_path"], "")
        self.assertTrue(any("record sync failed for %s" % self.key("a") in l for l in self.sb.tracker_log().splitlines()))
        path = os.path.join(self.sdir(self.key("a")), "record.md")
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: shipped\n---\nShipped the fix.\n")
        later = os.stat(path).st_mtime + 10
        os.utime(path, (later, later))
        self.eventually(lambda: len(self.published_files()) == 1)

    def test_the_final_entry_has_no_record_pointer_when_the_published_copy_has_gone(self):
        """Rules: R-ENG-91"""
        self.put("a", prompt="Fix the widget")
        self.sb.start_tracker()
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: shipped\n---\nShipped the fix.\n")
        self.eventually(lambda: self.tracker_json(self.key("a"))["record_path"])
        os.unlink(os.path.join(self.sb.worklog, self.tracker_json(self.key("a"))["record_path"]))
        self.write(self.key("a"), "summary.txt", "Did the work.\n")
        self.edit(self.key("a"), state="ended", kind=NULL)
        self.eventually(lambda: "Finished." in self.worklog_text())
        self.assertIn("- 10:00 · Fix the widget: Finished. Did the work.", self.worklog_text().splitlines())
        self.assertNotIn("(record:", self.worklog_text())

    def test_a_done_json_of_an_opencode_session_finishes_it_once(self):
        """Rules: R-ENG-37"""
        self.oc_world([self.oc_session("ses_f", updated=300)], active=["ses_f"])
        self.sb.start_tracker()
        self.tick(30)
        write_atomic(os.path.join(self.sb.state, "oc-ses_f", "done.json"),
                     json.dumps({"ts": "2026-03-03T10:00:30.000Z", "epoch": self.sb.now, "by": "agent"}))
        self.eventually(lambda: self.row("oc-ses_f")["lifecycle"] == "done")
        self.assertEqual(self.row("oc-ses_f")["done_at"], self.sb.now)
        self.sb.advance(30)
        self.sb.wait_polls(2)
        self.assertEqual(self.row("oc-ses_f")["done_at"], self.sb.now - 30)


class Commands(EngineCase):
    def test_every_command_answers_200_ok_and_is_saved_at_once(self):
        """Rules: R-ENG-46"""
        self.put("a")
        self.sb.start_tracker()
        self.assertEqual(self.post(self.key("a"), "priority", {"priority": "low"}), (200, {"ok": True}))
        self.assertEqual(self.tracker_json(self.key("a"))["priority"], "low")  # before any later poll
        self.assertEqual(self.post(self.key("a"), "park"), (200, {"ok": True}))
        self.assertTrue(self.tracker_json(self.key("a"))["parked"])
        self.assertEqual(self.post(self.key("a"), "unpark"), (200, {"ok": True}))
        self.assertFalse(self.tracker_json(self.key("a"))["parked"])
        self.assertEqual(self.post(self.key("a"), "keep"), (200, {"ok": True}))
        self.assertEqual(self.post(self.key("a"), "done"), (200, {"ok": True}))
        self.assertEqual(self.tracker_json(self.key("a"))["lifecycle"], "done")

    def test_a_session_the_tracker_does_not_have_answers_404_to_every_action(self):
        """Rules: R-ENG-47"""
        self.put("a")
        self.sb.start_tracker()
        for action in ("park", "unpark", "priority", "tab", "done", "keep", "delete"):
            with self.subTest(action=action):
                self.assertEqual(self.post("cc-nobody", action, {"priority": "high", "tab_no": 1}),
                                 (404, {"error": "no such session"}))
        self.assertEqual(self.post("oc-ses_nobody", "park"), (404, {"error": "no such session"}))

    def test_priority_takes_high_medium_or_low_and_refuses_anything_else(self):
        """Rules: R-ENG-48"""
        self.put("a")
        self.sb.start_tracker()
        for p in ("high", "low", "medium"):
            self.assertEqual(self.post(self.key("a"), "priority", {"priority": p}), (200, {"ok": True}))
            self.assertEqual(self.row(self.key("a"))["priority"], p)
        for body in ({"priority": "urgent"}, {"priority": "HIGH"}, {"priority": ["high"]}, {"priority": None},
                     {"priority": 1}, {}):
            with self.subTest(body=body):
                self.assertEqual(self.post(self.key("a"), "priority", body),
                                 (400, {"error": "priority must be one of high, medium, low"}))
        self.assertEqual(self.row(self.key("a"))["priority"], "medium")

    def test_a_priority_can_be_set_on_a_done_or_flagged_session_and_shows_when_it_comes_back(self):
        """Rules: R-ENG-48"""
        self.put("a")
        self.sb.start_tracker()
        self.post(self.key("a"), "done")
        self.post(self.key("a"), "priority", {"priority": "low"})
        self.assertEqual((self.row(self.key("a"))["priority"], self.row(self.key("a"))["section"]), ("low", "done"))

    def test_delete_archives_a_flagged_session_and_refuses_any_other(self):
        """Rules: R-ENG-49"""
        self.put("a")
        self.put("orph", since=self.sb.now - 3 * 86400)
        self.sb.start_tracker()
        self.assertEqual(self.post(self.key("a"), "delete"),
                         (409, {"error": "only sessions flagged for cleanup can be deleted"}))
        self.assertIsNotNone(self.row(self.key("a")))
        self.assertEqual(self.post(self.key("orph"), "delete"), (200, {"ok": True}))
        self.assertIsNone(self.row(self.key("orph")))
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, ".archive", self.key("orph"), "facts.json")))
        self.assertFalse(os.path.exists(self.sdir(self.key("orph"))))
        self.assertEqual(self.post(self.key("orph"), "delete"), (404, {"error": "no such session"}))
        self.post(self.key("a"), "done")
        self.assertEqual(self.post(self.key("a"), "delete")[0], 409)  # a done session is not flagged

    def test_an_archived_session_whose_folder_reappears_is_a_new_session(self):
        """Rules: R-ENG-49"""
        self.put("orph", since=self.sb.now - 3 * 86400)
        self.sb.start_tracker()
        self.post(self.key("orph"), "priority", {"priority": "high"})
        self.post(self.key("orph"), "delete")
        self.put("orph")  # its process wrote again: a new folder under the same key
        self.eventually(lambda: self.row(self.key("orph")))
        r = self.row(self.key("orph"))
        self.assertEqual((r["priority"], r["lifecycle"]), ("medium", "active"))
        self.assertEqual(self.count_after(), 0)  # and, first seen, it does not alert


class Titles(EngineCase):
    def test_the_agents_title_replaces_the_prompt_title_in_the_row_and_in_every_notification(self):
        """Rules: R-ENG-50, R-ENG-51"""
        self.put("a", state="running", kind=NULL, prompt="Fix the widget loader")
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("a"))["title"], "Fix the widget loader")
        r = self.sb.run("bin/agent-state", "title", self.key("a"), "Calendar\n  rate limit (ECHO-123)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.eventually(lambda: self.row(self.key("a"))["title"] == "Calendar rate limit (ECHO-123)")
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(self.notices)
        self.assertEqual(self.notices()[0][0], "⏳ Calendar rate limit (ECHO-123)")
        self.assertEqual(self.notices()[0][1], "Calendar rate limit (ECHO-123)")  # the body falls back to it too
        self.tick(3600)
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.notices()[1][0], "⏰ Calendar rate limit (ECHO-123) · waiting 1h")
        self.sb.run("bin/agent-state", "title", self.key("a"), "Second name")  # read afresh at every poll
        self.eventually(lambda: self.row(self.key("a"))["title"] == "Second name")
        self.sb.advance(3600)
        self.eventually(lambda: len(self.notices()) == 3)
        self.assertEqual(self.notices()[2][0], "⏰ Second name · waiting 2h")

    def test_a_blank_title_file_changes_nothing_and_a_long_one_is_cut_to_80_characters_without_stripping(self):
        """Rules: R-ENG-50"""
        self.put("a", prompt="Fix the widget loader")
        self.sb.start_tracker()
        self.write(self.key("a"), "title.txt", " \n\t \n")
        self.sb.wait_polls(2)
        self.assertEqual(self.row(self.key("a"))["title"], "Fix the widget loader")
        text = "w" * 79 + " tail\nand more"  # the 80th character is a space
        self.write(self.key("a"), "title.txt", text)
        self.eventually(lambda: self.row(self.key("a"))["title"] != "Fix the widget loader")
        self.assertEqual(self.row(self.key("a"))["title"], "w" * 79 + " ")
        self.write(self.key("a"), "title.txt", "x" * 120 + "\n")
        self.eventually(lambda: self.row(self.key("a"))["title"] == "x" * 80)

    def test_a_title_with_stray_whitespace_is_tidied_in_notifications(self):
        """Rules: R-ENG-52"""
        self.oc_world([self.oc_session("ses_s", updated=300, title="  Spaced \t name  ")], active=["ses_s"])
        self.sb.start_tracker()
        self.oc_world([self.oc_session("ses_s", updated=1, idle=1, title="  Spaced \t name  ")])
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳ Spaced name"])

    def test_an_opencode_title_of_only_whitespace_gives_an_alert_with_nothing_after_the_icon(self):
        """Rules: R-ENG-52"""
        self.oc_world([self.oc_session("ses_e", updated=300, title=" \t ")], active=["ses_e"])
        self.sb.start_tracker()
        self.oc_world([self.oc_session("ses_e", updated=1, idle=1, title=" \t ")])
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳"])  # no fallback name: the title is empty after tidying

    def test_an_opencode_sessions_title_file_replaces_its_own_title_in_the_row_and_the_alert(self):
        """Rules: R-ENG-50"""
        self.oc_world([self.oc_session("ses_t", updated=300, title="OpenCode's name")], active=["ses_t"])
        self.sb.start_tracker()
        self.assertEqual(self.row("oc-ses_t")["title"], "OpenCode's name")
        self.write("oc-ses_t", "title.txt", "Our name\n")
        self.eventually(lambda: self.row("oc-ses_t")["title"] == "Our name")
        self.tick(5)
        self.oc_world([self.oc_session("ses_t", updated=1, idle=1, title="OpenCode's name")])
        self.eventually(self.notices)
        self.assertEqual(self.notices()[0][0], "⏳ Our name")


class Notifications(EngineCase):
    def stop(self, sid, n, kind="turn-ended", needs="", summary=None, **kw):
        """Session `sid` (running) ends its turn; wait until notification number `n` is out."""
        key = self.key(sid)
        if summary is not None:
            self.write(key, "summary.txt", summary)
        self.edit(key, state="waiting", kind=kind, needs=needs, since=self.sb.now, **kw)
        self.eventually(lambda: len(self.notices()) >= n)
        return self.notices()[n - 1]

    def running(self, *sids):
        for sid in sids:
            self.put(sid, state="running", kind=NULL)
        self.sb.start_tracker()

    def test_the_first_alert_is_the_hourglass_and_the_title_with_the_summary_or_the_title_and_what_it_needs(self):
        """Rules: R-ENG-52, R-ENG-53"""
        self.running("a", "b", "c")
        self.assertEqual(self.stop("a", 1, needs="Shall I open the PR?"),
                         ("⏳ Task a", "Task a · Needs: Shall I open the PR?", "Glass"))
        self.assertEqual(self.stop("b", 2), ("⏳ Task b", "Task b", "Glass"))  # no summary, nothing needed
        self.assertEqual(self.stop("c", 3, needs="Which one?", summary="  Fixing the flaky\n  test in payments \n"),
                         ("⏳ Task c", "Fixing the flaky test in payments · Needs: Which one?", "Glass"))

    def test_what_is_needed_is_prefixed_for_permissions_and_questions_and_has_its_whitespace_collapsed(self):
        """Rules: R-ENG-54"""
        self.running("a", "b", "c")
        self.assertEqual(self.stop("a", 1, kind="permission", needs="edit /a/b")[1], "Task a · Needs: Permission: edit /a/b")
        self.assertEqual(self.stop("b", 2, kind="question", needs="Which\n\n env?  ")[1], "Task b · Needs: Question: Which env?")
        self.assertEqual(self.stop("c", 3, kind="turn-ended", needs="  a\t\n b  ")[1], "Task c · Needs: a b")

    def test_what_is_needed_is_cut_to_140_characters_ending_in_an_ellipsis(self):
        """Rules: R-ENG-55"""
        self.running("a", "b", "c", "d", "e")
        self.assertEqual(self.stop("a", 1, needs="n" * 140)[1], "Task a · Needs: " + "n" * 140)
        self.assertEqual(self.stop("b", 2, needs="n" * 141)[1], "Task b · Needs: " + "n" * 139 + "…")
        spaced = "n" * 138 + "   " + "m" * 30  # the cut lands just after a space: that space is dropped
        self.assertEqual(self.stop("c", 3, needs=spaced)[1], "Task c · Needs: " + "n" * 138 + "…")
        multibyte = "é" * 150
        self.assertEqual(self.stop("d", 4, needs=multibyte)[1], "Task d · Needs: " + "é" * 139 + "…")
        self.assertEqual(self.stop("e", 5, kind="permission", needs="n" * 141)[1],  # the prefix is not counted
                         "Task e · Needs: Permission: " + "n" * 139 + "…")

    def test_the_title_and_the_body_are_cut_to_100_and_250_characters_after_they_are_put_together(self):
        """Rules: R-ENG-56"""
        self.running("a", "b", "c")
        self.write(self.key("a"), "title.txt", "t" * 80)  # 80 characters: the longest title an agent can set
        self.write(self.key("a"), "summary.txt", "s" * 300)
        t, b, _ = self.stop("a", 1, needs="needs")
        self.assertEqual((len(t), t), (2 + 80, "⏳ " + "t" * 80))  # fits
        self.assertEqual((len(b), b), (250, "s" * 249 + "…"))
        self.sb.set_now(DEFAULT_NOW + 3600)  # a reminder adds " · waiting 1h": still within 100
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.notices()[1][0], "⏰ " + "t" * 80 + " · waiting 1h")
        # an orphan alert is the longest: 2 + 80 + len(" · possibly orphaned") = 102
        self.sb.write_config({"orphan_business_hours": 0.25})
        self.sb.advance(1)
        self.eventually(lambda: len(self.notices()) == 3)
        t = self.notices()[2][0]
        self.assertEqual((len(t), t), (100, "🧹 " + "t" * 80 + " · possibly orpha…"))

    def test_the_script_and_the_text_reach_osascript_as_separate_arguments_never_inside_the_script(self):
        """Rules: R-ENG-57"""
        self.running("a")
        evil = 'x" & do shell script "touch /tmp/pwned" & "'
        self.write(self.key("a"), "title.txt", evil)
        self.stop("a", 1, needs="back\\slash 'q' \"dq\"")
        self.assertEqual(self.alerts(), [OSA_SOUND + ["⏳ " + evil, evil + " · Needs: back\\slash 'q' \"dq\"", "Glass"]])

    def test_an_empty_notification_sound_runs_the_script_with_no_sound_and_no_third_argument(self):
        """Rules: R-ENG-57"""
        self.sb.write_config({"notification_sound": ""})
        self.running("a")
        self.stop("a", 1)
        self.assertEqual(self.alerts(), [OSA_QUIET + ["⏳ Task a", "Task a"]])

    def alerts(self):
        return [c["argv"] for c in self.sb.calls("osascript")]

    def test_up_to_three_alerts_of_one_poll_are_sent_one_each(self):
        """Rules: R-ENG-58"""
        for sid in ("a", "b", "c"):
            self.put(sid)
        self.sb.start_tracker()
        self.sb.advance(3600)  # all three reminders fall due in the same poll
        self.eventually(lambda: len(self.notices()) == 3)
        self.assertEqual(sorted(self.titles()), ["⏰ Task %s · waiting 1h" % s for s in "abc"])
        self.assertEqual(self.count_after(), 3)

    def test_more_than_three_alerts_of_one_poll_are_replaced_by_one_naming_the_first_three_titles(self):
        """Rules: R-ENG-58"""
        for sid in ("a", "b", "c", "d"):
            self.put(sid)
        self.sb.start_tracker()
        self.sb.advance(3600)
        self.eventually(self.notices)
        self.assertEqual(self.count_after(), 1)
        title, body, sound = self.notices()[0]
        self.assertEqual((title, sound), ("4 agents need you", "Glass"))
        full = {"⏰ Task %s · waiting 1h" % s for s in "abcd"}
        m = re.match(r"^(.+); (.+); (.+); and 1 more$", body)
        self.assertIsNotNone(m, body)
        self.assertTrue(set(m.groups()) <= full and len(set(m.groups())) == 3, body)

    def test_a_batch_of_alerts_that_includes_a_pull_request_alert_says_alerts_not_agents(self):
        """Rules: R-ENG-58"""
        for sid in ("a", "b", "c"):
            self.put(sid)
        self.sb.write_config({"pr_watch": True})
        self.gh({"data": {"viewer": {"login": "octocat"}, "search": {
            "issueCount": 0, "nodes": [], "pageInfo": {"hasNextPage": False}}}})
        self.sb.start_tracker()
        node = {"repository": {"nameWithOwner": "testorg/widgets"}, "number": 12, "title": "Fix 12",
                "url": "https://example.test/pr/12", "isDraft": False, "updatedAt": "2026-03-03T09:00:00Z",
                "reviewDecision": "APPROVED", "commits": {"nodes": []}, "reviews": {"nodes": []},
                "comments": {"nodes": [], "totalCount": 0}}
        self.gh({"data": {"viewer": {"login": "octocat"}, "search": {
            "issueCount": 1, "nodes": [node], "pageInfo": {"hasNextPage": False}}}})
        self.sb.advance(3600)  # three session reminders and the new approved PR, all in one poll
        self.eventually(self.notices)
        self.assertEqual(self.count_after(), 1)
        title, body, _ = self.notices()[0]
        self.assertEqual(title, "4 alerts need you")
        self.assertTrue(body.endswith("; and 1 more"), body)
        self.assertEqual(body.count("waiting 1h"), 3)  # the session alerts come first, the PR's last

    def gh(self, reply):
        write_atomic(os.path.join(self.sb.test, "fakes", "gh.json"),
                     json.dumps([{"contains": ["graphql"], "stdout": json.dumps(reply), "stderr": "", "code": 0}]))

    def test_a_notification_that_fails_is_not_retried_and_does_not_stop_the_next_one(self):
        """Rules: R-ENG-59"""
        write_atomic(os.path.join(self.sb.test, "fakes", "osascript.json"),
                     json.dumps([{"contains": [], "stdout": "", "stderr": "not allowed", "code": 1}]))
        self.running("a")
        self.stop("a", 1)
        self.assertEqual(self.count_after(), 1)
        self.sb.advance(3600)
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles(), ["⏳ Task a", "⏰ Task a · waiting 1h"])

    def test_a_notification_command_still_running_after_10_seconds_is_given_up_on(self):
        """Rules: R-ENG-59"""
        write_atomic(os.path.join(self.sb.test, "fakes", "osascript.json"),
                     json.dumps([{"contains": [], "stdout": "", "stderr": "", "code": 0, "delay": 30}]))
        self.running("a")
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(self.notices)
        started = time.monotonic()
        polls = self.sb.polls()
        self.eventually(lambda: self.sb.polls() > polls, timeout=25)
        waited = time.monotonic() - started
        self.assertGreater(waited, 5.0)   # the poll is held while the command runs
        self.assertLess(waited, 20.0)     # but not for the 30 seconds the command would take
        self.assertEqual(len(self.notices()), 1)


class PostGuards(EngineCase):
    """What a session command's POST must satisfy before the command runs (the Host, X-Agent-Tracker and Origin
    checks and the key checks are stage 1's, R-STO-26 and R-STO-91)."""

    def setUp(self):
        super().setUp()
        self.put("a")
        self.sb.start_tracker()

    def send(self, path, body=b"", headers=None, content_length=True, method="POST"):
        """One request with exactly these headers (X-Agent-Tracker always); returns (status, parsed JSON body)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.sb.port, timeout=10)
        try:
            conn.putrequest(method, path)
            conn.putheader("X-Agent-Tracker", "1")
            if content_length:
                conn.putheader("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                conn.putheader(name, value)
            conn.endheaders()
            if body:
                conn.send(body)
            r = conn.getresponse()
            raw = r.read()
            return r.status, json.loads(raw)
        finally:
            conn.close()

    def test_a_path_that_is_not_a_session_command_route_answers_404_not_found(self):
        """Rules: R-ENG-60"""
        for path in ("/api/session/cc-a/park/extra", "/api/session/cc-a", "/api/session//park", "/api/session/",
                     "/api/nothing", "/api/session/cc-a/park/", "/session/cc-a/park"):
            with self.subTest(path=path):
                self.assertEqual(self.send(path, b"{}"), (404, {"error": "not found"}))

    def test_an_action_that_is_not_one_of_the_seven_is_refused_before_the_body_is_read(self):
        """Rules: R-ENG-60"""
        for action in ("nope", "Park", "dismiss", "compact"):
            with self.subTest(action=action):
                self.assertEqual(self.send("/api/session/cc-a/" + action, b"{not json"), (400, {"error": "bad action"}))
        self.assertEqual(self.send("/api/session/cc-a/park?x=1", b"{}"), (200, {"ok": True}))  # a query is ignored

    def test_a_content_length_that_is_not_a_number_is_refused(self):
        """Rules: R-ENG-61"""
        for value in ("abc", "1.5", "0x10", "12 34"):
            with self.subTest(value=value):
                self.assertEqual(self.send("/api/session/cc-a/park", b"{}", {"Content-Length": value}, content_length=False),
                                 (400, {"error": "bad Content-Length"}))

    def test_a_content_length_is_read_as_python_reads_an_int(self):
        """Rules: R-ENG-61"""
        for value, body in (("+2", b"{}"), ("02", b"{}"), ("1_0", b"{}        ")):
            with self.subTest(value=value):
                self.assertEqual(self.send("/api/session/cc-a/park", body, {"Content-Length": value}, content_length=False),
                                 (200, {"ok": True}))
        for value in ("1 9", "2_", "19.0"):
            with self.subTest(value=value):
                self.assertEqual(self.send("/api/session/cc-a/park", b"{}", {"Content-Length": value}, content_length=False),
                                 (400, {"error": "bad Content-Length"}))

    def test_a_body_is_at_most_4096_bytes_and_a_longer_one_is_refused_before_it_is_read(self):
        """Rules: R-ENG-61"""
        pad = b" " * 4094
        self.assertEqual(self.send("/api/session/cc-a/priority", b"{" + pad + b"}"),  # exactly 4096 bytes
                         (400, {"error": "priority must be one of high, medium, low"}))
        self.assertEqual(self.send("/api/session/cc-a/priority", b"{" + pad + b" }"),  # 4097
                         (413, {"error": "body too large"}))
        self.assertEqual(self.send("/api/session/cc-a/park", b"", {"Content-Length": "4097"}, content_length=False),
                         (413, {"error": "body too large"}))  # refused on the header alone
        self.assertEqual(self.send("/api/session/cc-a/park", b"", {"Content-Length": "1000000"}, content_length=False),
                         (413, {"error": "body too large"}))

    def test_no_body_is_an_empty_object_and_a_body_that_is_not_one_json_object_is_refused(self):
        """Rules: R-ENG-62"""
        self.assertEqual(self.send("/api/session/cc-a/park"), (200, {"ok": True}))  # Content-Length 0
        self.assertEqual(self.send("/api/session/cc-a/unpark", content_length=False), (200, {"ok": True}))
        for body in (b"{bad", b"\xff", b"{} {}", b"nope", b"'{}'", b"{'a': 1}"):
            with self.subTest(body=body):
                self.assertEqual(self.send("/api/session/cc-a/park", body), (400, {"error": "body is not JSON"}))
        for body in (b"[]", b"[1]", b"null", b'"x"', b"5", b"true", b"1.5"):
            with self.subTest(body=body):
                self.assertEqual(self.send("/api/session/cc-a/park", body),
                                 (400, {"error": "body must be a JSON object"}))

    def test_a_body_is_read_as_python_reads_json(self):
        """Rules: R-ENG-62"""
        self.assertEqual(self.send("/api/session/cc-a/priority", b'{"priority": "high", "priority": "low"}'),
                         (200, {"ok": True}))  # the last of two equal keys counts
        self.assertEqual(self.row(self.key("a"))["priority"], "low")
        self.assertEqual(self.send("/api/session/cc-a/priority", b'{"priority": NaN, "n": Infinity}'),
                         (400, {"error": "priority must be one of high, medium, low"}))  # both are numbers

    def test_the_renumber_route_answers_whatever_the_request_body_is(self):
        """Rules: R-ENG-80"""
        self.assertEqual(self.send("/api/tabs/compact", b"{bad"), (200, {"ok": True}))
        self.assertEqual(self.send("/api/tabs/compact", b"", {"Content-Length": "abc"}, content_length=False),
                         (200, {"ok": True}))
        self.assertEqual(self.send("/api/tabs/compact", b"[1]"), (200, {"ok": True}))
        conn = http.client.HTTPConnection("127.0.0.1", self.sb.port, timeout=10)  # the request checks still apply
        try:
            conn.request("POST", "/api/tabs/compact", b"{}")
            r = conn.getresponse()
            self.assertEqual((r.status, json.loads(r.read())), (403, {"error": "missing X-Agent-Tracker header"}))
        finally:
            conn.close()

    def test_a_body_without_a_content_length_is_not_read(self):
        """Rules: R-ENG-62"""
        self.assertEqual(self.send("/api/session/cc-a/priority", b'{"priority": "high"}', content_length=False),
                         (400, {"error": "priority must be one of high, medium, low"}))
        self.assertEqual(self.row(self.key("a"))["priority"], "medium")

    def test_the_body_is_checked_before_the_session_is_looked_up_and_extra_keys_are_ignored(self):
        """Rules: R-ENG-63"""
        self.assertEqual(self.send("/api/session/cc-nobody/park", b"{bad"), (400, {"error": "body is not JSON"}))
        self.assertEqual(self.send("/api/session/cc-nobody/park", b"{}"), (404, {"error": "no such session"}))
        self.assertEqual(self.send("/api/session/cc-a/priority", b'{"priority": "low", "extra": [1, 2]}'), (200, {"ok": True}))
        self.assertEqual(self.row(self.key("a"))["priority"], "low")


class OpenCodeSessions(EngineCase):
    """What the engine does with the OpenCode collector's answers (the requests themselves are stage 2's)."""

    def test_while_opencode_cannot_be_reached_its_sessions_are_frozen_but_claude_code_sessions_go_on(self):
        """Rules: R-ENG-64"""
        self.oc_world([self.oc_session("ses_w", updated=300, idle=300)])
        s = self.hooked()
        self.sb.start_tracker()
        self.assertEqual(self.row("oc-ses_w")["lifecycle"], "active")
        self.oc_down()
        self.move(utc(2026, 3, 4, 12, 0))  # ten business hours later
        self.eventually(lambda: not self.sb.api_state()["health"]["oc_reachable"])
        s.hook(ev("Stop", last_assistant_message="Done"))  # a Claude Code session still alerts
        self.eventually(self.notices)
        self.assertEqual(self.titles(), ["⏳ Fix the widget"])
        self.assertEqual((self.row("oc-ses_w")["lifecycle"], self.count_after()), ("active", 1))  # no flag, no reminder
        self.assertEqual(self.tracker_json("oc-ses_w")["reminders_sent"], 0)
        self.oc_world([self.oc_session("ses_w", updated=300 + 100000, idle=300 + 100000)])
        self.eventually(lambda: self.row("oc-ses_w")["lifecycle"] == "orphan")  # the clock resumes where it was
        self.eventually(lambda: "🧹 OC task · possibly orphaned" in self.titles())

    def test_a_done_opencode_session_still_ages_out_while_opencode_cannot_be_reached(self):
        """Rules: R-ENG-64, R-ENG-41"""
        self.sb.write_config({"done_retention_hours": 1})
        self.oc_world([self.oc_session("ses_d", updated=300)], active=["ses_d"])
        self.sb.start_tracker()
        self.post("oc-ses_d", "done")
        self.oc_down()
        self.sb.advance(3600)
        self.eventually(lambda: self.row("oc-ses_d") is None)
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, ".archive", "oc-ses_d")))

    def test_while_opencode_cannot_be_reached_its_sessions_still_read_their_files_and_take_buttons(self):
        """Rules: R-ENG-102"""
        self.oc_world([self.oc_session("ses_w", updated=300)], active=["ses_w"])
        self.sb.start_tracker()
        self.oc_down()
        self.eventually(lambda: not self.sb.api_state()["health"]["oc_reachable"])
        self.write("oc-ses_w", "title.txt", "New name\n")
        r = self.sb.run("bin/agent-state", "log", "oc-ses_w", "Late note")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.eventually(lambda: self.row("oc-ses_w")["title"] == "New name")
        self.eventually(lambda: "- 10:00 · New name: Late note" in self.worklog_text().splitlines())
        self.assertEqual(self.post("oc-ses_w", "park"), (200, {"ok": True}))
        self.assertTrue(self.row("oc-ses_w")["parked"])

    def test_a_dropped_opencode_session_with_no_updated_time_is_remembered_by_the_clock(self):
        """Rules: R-ENG-66"""
        self.sb.write_config({"done_retention_hours": 1})
        self.oc_world([self.oc_session("ses_a", updated=300)], active=["ses_a"])
        self.sb.start_tracker()
        gone_quiet = self.oc_session("ses_a", updated=300)
        del gone_quiet["time"]["updated"]
        self.oc_world([gone_quiet], active=["ses_a"])
        self.eventually(lambda: self.row("oc-ses_a")["updated"] == 0.0)
        self.post("oc-ses_a", "done")
        self.tick(3600)
        self.eventually(lambda: self.row("oc-ses_a") is None)
        self.assertEqual(read_json(os.path.join(self.sb.state, "archived.json"), {}), {"oc-ses_a": self.sb.now})

    def test_an_opencode_session_that_has_gone_from_opencode_is_done_when_it_was_tracked(self):
        """Rules: R-ENG-65"""
        self.oc_world([self.oc_session("ses_g", updated=300), self.oc_session("ses_stay", updated=300)],
                      active=["ses_g", "ses_stay"])
        self.sb.start_tracker()
        self.oc_world([self.oc_session("ses_stay", updated=300)], active=["ses_stay"])
        self.eventually(lambda: self.row("oc-ses_g")["lifecycle"] == "done")
        r = self.row("oc-ses_g")
        self.assertEqual((r["state"], r["section"], r["done_at"]), ("ended", "done", self.sb.now))
        self.assertEqual(self.row("oc-ses_stay")["lifecycle"], "active")
        self.assertEqual(self.count_after(), 0)

    def test_a_dropped_opencode_session_is_not_tracked_again_unless_it_has_been_updated_since(self):
        """Rules: R-ENG-66"""
        self.sb.write_config({"done_retention_hours": 1})
        self.oc_world([self.oc_session("ses_a", updated=300)], active=["ses_a"])
        self.sb.start_tracker()
        self.assertEqual(self.post("oc-ses_a", "done"), (200, {"ok": True}))
        updated = self.sb.now - 300
        self.tick(3600)
        self.oc_world([self.oc_session("ses_a", updated=3900)], active=["ses_a"])  # same time.updated as before
        self.eventually(lambda: self.row("oc-ses_a") is None)
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, ".archive", "oc-ses_a")))
        self.assertEqual(read_json(os.path.join(self.sb.state, "archived.json"), {}), {"oc-ses_a": updated})
        self.sb.wait_polls(3)
        self.assertIsNone(self.row("oc-ses_a"))  # still listed, still unchanged: not picked up again
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.assertIsNone(self.row("oc-ses_a"))  # the index is on disk, so a restart keeps it
        self.tick(10)
        self.oc_world([self.oc_session("ses_a", updated=1)], active=["ses_a"])  # updated since
        self.eventually(lambda: self.row("oc-ses_a"))
        self.assertEqual(self.row("oc-ses_a")["lifecycle"], "active")
        self.assertEqual(read_json(os.path.join(self.sb.state, "archived.json"), {}), {})
        self.assertEqual(self.count_after(), 0)  # a first sight again

    def test_an_update_of_one_second_or_less_does_not_bring_a_dropped_session_back(self):
        """Rules: R-ENG-66"""
        self.sb.write_config({"done_retention_hours": 1})
        self.oc_world([self.oc_session("ses_a", updated=300)], active=["ses_a"])
        self.sb.start_tracker()
        self.post("oc-ses_a", "done")
        self.tick(3600)
        self.eventually(lambda: self.row("oc-ses_a") is None)
        self.oc_world([self.oc_session("ses_a", updated=3900 - 1)], active=["ses_a"])  # exactly one second later
        self.sb.wait_polls(3)
        self.assertIsNone(self.row("oc-ses_a"))

    def test_deleting_a_flagged_opencode_session_drops_it_in_the_same_way(self):
        """Rules: R-ENG-66"""
        self.sb.write_config({"orphan_business_hours": 0.25})
        self.oc_world([self.oc_session("ses_a", updated=3000, idle=3000)])  # waiting for fifty minutes
        self.sb.start_tracker()
        self.assertEqual(self.row("oc-ses_a")["lifecycle"], "orphan")
        self.assertEqual(self.post("oc-ses_a", "delete"), (200, {"ok": True}))
        self.assertEqual(read_json(os.path.join(self.sb.state, "archived.json"), {}), {"oc-ses_a": self.sb.now - 3000})
        self.sb.wait_polls(3)
        self.assertIsNone(self.row("oc-ses_a"))


class TabCase(EngineCase):
    """Terminal tab labels: a number per live Claude Code session whose own titles are off, written as OSC 0 titles
    to the session's tty (here, plain files named like the ttys)."""

    def setUp(self):
        super().setUp()
        self.procs = {}

    def tabbed(self, sid, tty="auto", cfg=None, env=TITLE_OFF, prompt="Task", wait=True):
        """A live session `sid` on terminal `tty` (default ttys + its position), running, hook events as `env` says."""
        self.sb.write_config(dict({"tab_titles": True}, **(cfg or {})))
        s = self.sb.session_proc()
        self.procs[sid] = s
        self.sb.ps(s.pid, tty="ttys%03d" % (len(self.procs) * 10) if tty == "auto" else tty)
        s.hook(ev("SessionStart", sid, source="startup", cwd=self.sb.root), env=env)
        if prompt:
            s.hook(ev("UserPromptSubmit", sid, prompt=prompt + " " + sid), env=env)
        return s

    def tty(self, sid):
        return "ttys%03d" % (list(self.procs).index(sid) * 10 + 10)

    def tab_no(self, sid):
        r = self.row(self.key(sid))
        return r["tab_no"] if r else None

    def numbers(self):
        return {sid: self.tab_no(sid) for sid in self.procs}

    def tty_probes(self, sid):
        pid = str(self.procs[sid].pid)
        return len([c for c in self.sb.calls("ps") if c["argv"] == ["-o", "tty=", "-p", pid]])


class Tabs(TabCase):
    def test_live_sessions_whose_titles_are_off_get_the_lowest_free_numbers_in_the_order_they_were_first_seen(self):
        """Rules: R-ENG-67, R-ENG-70"""
        self.tabbed("zulu")
        self.sb.start_tracker()
        self.tabbed("alpha")  # first seen at a later poll: a later number whatever its name
        self.eventually(lambda: self.tab_no("alpha"))
        self.tick(5)
        self.tabbed("mike")
        self.eventually(lambda: self.tab_no("mike"))
        self.assertEqual(self.numbers(), {"zulu": 1, "alpha": 2, "mike": 3})
        for n, sid in enumerate(("zulu", "alpha", "mike"), start=1):
            self.eventually(lambda: self.sb.tty(self.tty(sid)).endswith(osc(BLUE + " %d" % n)))
        self.assertEqual(self.tracker_json(self.key("alpha"))["tab_no"], 2)

    def test_sessions_first_seen_in_the_same_poll_are_numbered_by_key(self):
        """Rules: R-ENG-70"""
        for sid in ("zulu", "alpha", "mike"):
            self.tabbed(sid)
        self.sb.start_tracker()
        self.assertEqual(self.numbers(), {"zulu": 3, "alpha": 1, "mike": 2})

    def test_the_label_is_a_blue_yellow_or_white_dot_and_the_number_following_the_state_of_the_session(self):
        """Rules: R-ENG-68"""
        self.tabbed("a")
        self.tabbed("b")
        self.tabbed("c")
        self.tabbed("d")
        self.sb.write_config({"tab_titles": True, "orphan_business_hours": 0.25})
        self.sb.start_tracker()
        ttys = {sid: self.tty(sid) for sid in "abcd"}
        for sid, n in (("a", 1), ("b", 2), ("c", 3), ("d", 4)):
            self.eventually(lambda: self.sb.tty(ttys[sid]) == osc(BLUE + " %d" % n))  # all running
        self.procs["a"].hook(ev("Stop", "a", last_assistant_message="Done"), env=TITLE_OFF)
        self.eventually(lambda: self.sb.tty(ttys["a"]).endswith(osc(YELLOW + " 1")))  # waiting on the user
        self.post(self.key("b"), "park")
        self.eventually(lambda: self.sb.tty(ttys["b"]).endswith(osc(WHITE + " 2")))
        self.post(self.key("c"), "done")
        self.eventually(lambda: self.sb.tty(ttys["c"]).endswith(osc(WHITE + " 3")))  # done but its tab is still there
        self.procs["d"].hook(ev("Stop", "d", last_assistant_message="Done"), env=TITLE_OFF)
        self.tick(1000)  # past the orphan limit of a quarter of an hour: flagged for cleanup
        self.eventually(lambda: self.row(self.key("d"))["lifecycle"] == "orphan")
        self.eventually(lambda: self.sb.tty(ttys["d"]).endswith(osc(WHITE + " 4")))
        self.procs["a"].hook(ev("UserPromptSubmit", "a", prompt="again"), env=TITLE_OFF)
        self.eventually(lambda: self.sb.tty(ttys["a"]).endswith(osc(BLUE + " 1")))
        self.assertEqual(self.sb.tty(ttys["a"]),  # a was flagged too, after waiting past the limit
                         osc(BLUE + " 1") + osc(YELLOW + " 1") + osc(WHITE + " 1") + osc(BLUE + " 1"))

    def test_a_label_is_written_only_when_it_changes(self):
        """Rules: R-ENG-71"""
        self.tabbed("a")
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.sb.tty("ttys010"), osc(BLUE + " 1"))

    def test_a_session_that_ends_loses_its_number_its_tab_is_cleared_and_the_number_is_given_again(self):
        """Rules: R-ENG-72, R-ENG-70"""
        self.tabbed("a")
        self.tabbed("b")
        self.sb.start_tracker()
        self.assertEqual(self.numbers(), {"a": 1, "b": 2})
        self.procs["a"].hook(ev("SessionEnd", "a"), env=TITLE_OFF)
        self.eventually(lambda: self.tab_no("a") is None)
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") + osc(""))
        self.assertEqual(self.tracker_json(self.key("a"))["tab_no"], None)
        self.tabbed("c")
        self.eventually(lambda: self.tab_no("c") == 1)
        self.assertEqual(self.tab_no("b"), 2)
        self.eventually(lambda: self.sb.tty("ttys030").endswith(osc(BLUE + " 1")))  # it may first show waiting

    def test_a_session_whose_process_is_gone_is_no_longer_live_and_its_tab_is_cleared(self):
        """Rules: R-ENG-72"""
        self.tabbed("a")
        self.sb.start_tracker()
        self.procs["a"].end()
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") + osc(""))
        self.assertIsNone(self.tab_no("a"))

    def test_a_tab_is_not_cleared_when_another_session_now_owns_it(self):
        """Rules: R-ENG-73"""
        self.tabbed("a", tty="ttys050")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys050") == osc(BLUE + " 1"))
        self.tabbed("b", tty="ttys050", prompt=None)  # a newer session in the same terminal tab, waiting
        self.eventually(lambda: self.tab_no("b") == 1)
        self.eventually(lambda: self.sb.tty("ttys050") == osc(BLUE + " 1") + osc(YELLOW + " 1"))
        self.assertIsNone(self.tab_no("a"))
        self.sb.wait_polls(2)
        self.assertEqual(self.sb.tty("ttys050"), osc(BLUE + " 1") + osc(YELLOW + " 1"))  # never an empty title between

    def test_numbers_are_kept_across_a_restart_and_a_stored_number_stays_with_its_session(self):
        """Rules: R-ENG-69"""
        self.tabbed("a")
        self.tabbed("b")
        self.sb.start_tracker()
        self.assertEqual(self.numbers(), {"a": 1, "b": 2})
        self.procs["a"].hook(ev("SessionEnd", "a"), env=TITLE_OFF)
        self.eventually(lambda: self.tab_no("a") is None)
        self.sb.stop_tracker()
        self.tabbed("c")
        self.sb.start_tracker()
        self.eventually(lambda: self.tab_no("c") == 1)
        self.assertEqual(self.tab_no("b"), 2)

    def test_a_session_whose_claude_code_titles_are_not_off_gets_no_number_and_no_label(self):
        """Rules: R-ENG-67"""
        self.tabbed("a", env={})  # the process was not started with CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual((self.tab_no("a"), self.sb.tty("ttys010")), (None, b""))
        self.assertEqual([c for c in self.sb.calls("ps") if c["argv"][:2] == ["-o", "tty="]], [])  # not even asked

    def test_a_session_needs_a_ttys_terminal_a_known_process_and_a_state_of_running_or_waiting(self):
        """Rules: R-ENG-67"""
        self.tabbed("none", tty="??")
        self.tabbed("short", tty="ttys12")
        self.tabbed("gone", tty="ttys030")
        self.tabbed("ok", tty="ttys040")
        self.procs["gone"].end()  # its process has exited
        self.sb.start_tracker()
        self.eventually(lambda: self.tab_no("ok"))
        self.assertEqual(self.numbers(), {"none": None, "short": None, "gone": None, "ok": 1})
        self.procs["ok"].hook(ev("SessionEnd", "ok"), env=TITLE_OFF)
        self.eventually(lambda: self.tab_no("ok") is None)

    def test_the_terminal_of_a_process_is_asked_of_ps_once_and_asked_again_only_while_there_is_no_answer(self):
        """Rules: R-ENG-74"""
        self.tabbed("a")
        self.tabbed("none", tty="??")
        self.tabbed("dead")
        table = os.path.join(self.sb.test, "fakes", "ps.json")
        ps = read_json(table, {})
        del ps[str(self.procs["dead"].pid)]  # ps knows no such process: exit status 1, no output
        write_atomic(table, json.dumps(ps))
        self.sb.start_tracker()
        self.sb.wait_polls(4)
        self.assertEqual((self.tty_probes("a"), self.tty_probes("none")), (1, 1))  # an answer, even "??", is kept
        self.assertGreaterEqual(self.tty_probes("dead"), 4)  # no answer: asked at every poll
        ps[str(self.procs["dead"].pid)] = {"lstart": "Tue Mar  3 09:59:00 2026", "etime": "00:10", "tty": "ttys099"}
        write_atomic(table, json.dumps(ps))
        self.eventually(lambda: self.tab_no("dead"))

    def test_a_write_that_fails_is_retried_every_poll_and_logged_once(self):
        """Rules: R-ENG-75"""
        os.makedirs(os.path.join(self.sb.test, "dev", "ttys010"))  # opening a directory for writing fails
        self.tabbed("a")
        self.sb.start_tracker()
        self.sb.wait_polls(4)
        log = [l for l in self.sb.tracker_log().splitlines() if "tab title write" in l]
        self.assertEqual(len(log), 1)
        self.assertTrue(log[0].endswith("tab title write to ttys010 failed: IsADirectoryError: Is a directory"), log[0])
        self.assertEqual(self.tab_no("a"), 1)  # it still has its number
        os.rmdir(os.path.join(self.sb.test, "dev", "ttys010"))
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1"))

    def test_turning_tab_titles_off_clears_every_tab_and_frees_the_numbers_and_turning_them_on_numbers_again(self):
        """Rules: R-ENG-76"""
        self.tabbed("a")
        self.tabbed("b")
        self.sb.start_tracker()
        self.assertEqual(self.numbers(), {"a": 1, "b": 2})
        self.sb.write_config({"tab_titles": False})
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") + osc("")
                        and self.sb.tty("ttys020") == osc(BLUE + " 2") + osc(""))
        self.eventually(lambda: self.numbers() == {"a": None, "b": None})
        self.assertEqual(self.tracker_json(self.key("b"))["tab_no"], None)
        self.sb.write_config({"tab_titles": True})
        self.eventually(lambda: self.numbers() == {"a": 1, "b": 2})
        self.eventually(lambda: self.sb.tty("ttys020") == osc(BLUE + " 2") + osc("") + osc(BLUE + " 2"))

    def test_a_number_can_be_set_by_hand_and_a_live_tab_that_holds_it_takes_the_old_number(self):
        """Rules: R-ENG-77, R-ENG-78"""
        for sid in ("a", "b", "c"):
            self.tabbed(sid)
        self.sb.start_tracker()
        self.assertEqual(self.numbers(), {"a": 1, "b": 2, "c": 3})
        self.assertEqual(self.post(self.key("c"), "tab", {"tab_no": 7}), (200, {"ok": True}))  # a free number
        self.assertEqual(self.tracker_json(self.key("c"))["tab_no"], 7)
        self.eventually(lambda: self.sb.tty(self.tty("c")) == osc(BLUE + " 3") + osc(BLUE + " 7"))
        self.assertEqual(self.post(self.key("c"), "tab", {"tab_no": 1}), (200, {"ok": True}))  # a taken one: swap
        self.assertEqual(self.numbers(), {"a": 7, "b": 2, "c": 1})  # a, which held 1, takes the 7 that c leaves
        self.assertEqual(self.tracker_json(self.key("a"))["tab_no"], 7)
        self.eventually(lambda: self.sb.tty(self.tty("c")) == osc(BLUE + " 3") + osc(BLUE + " 7") + osc(BLUE + " 1"))
        self.eventually(lambda: self.sb.tty(self.tty("a")) == osc(BLUE + " 1") + osc(BLUE + " 7"))
        self.assertEqual(self.sb.tty(self.tty("b")), osc(BLUE + " 2"))  # the others are left alone

    def test_setting_the_number_a_session_already_has_changes_nothing(self):
        """Rules: R-ENG-78"""
        self.tabbed("a")
        self.sb.start_tracker()
        self.assertEqual(self.post(self.key("a"), "tab", {"tab_no": 1}), (200, {"ok": True}))
        self.sb.wait_polls(2)
        self.assertEqual((self.tab_no("a"), self.sb.tty("ttys010")), (1, osc(BLUE + " 1")))

    def test_a_number_must_be_a_whole_number_of_one_or_more_and_the_session_must_have_a_number(self):
        """Rules: R-ENG-79"""
        self.tabbed("a")
        self.put("plain", state="running", kind=NULL)  # a session with no tab number
        self.sb.start_tracker()
        msg = {"error": "tab_no must be a whole number of 1 or more"}
        for bad in (0, -1, 2.5, 2.0, "2", True, False, None, [2], {"n": 2}):
            with self.subTest(tab_no=bad):
                self.assertEqual(self.post(self.key("a"), "tab", {"tab_no": bad}), (400, msg))
                self.assertEqual(self.post(self.key("plain"), "tab", {"tab_no": bad}), (400, msg))  # checked first
        self.assertEqual(self.post(self.key("a"), "tab", {}), (400, msg))
        self.assertEqual(self.tab_no("a"), 1)
        self.assertEqual(self.post(self.key("plain"), "tab", {"tab_no": 2}),
                         (409, {"error": "this session has no tab number"}))

    def test_renumbering_makes_the_numbers_one_to_n_in_their_current_order(self):
        """Rules: R-ENG-80"""
        for sid in ("a", "b", "c", "d"):
            self.tabbed(sid)
        self.sb.start_tracker()
        self.post(self.key("c"), "tab", {"tab_no": 9})  # a=1 b=2 c=9 d=4 after the swap below
        self.post(self.key("a"), "tab", {"tab_no": 5})
        self.assertEqual(self.numbers(), {"a": 5, "b": 2, "c": 9, "d": 4})
        self.procs["b"].hook(ev("SessionEnd", "b"), env=TITLE_OFF)
        self.eventually(lambda: self.tab_no("b") is None)
        self.assertEqual(self.sb.post("/api/tabs/compact"), (200, {"ok": True}))
        self.assertEqual(self.numbers(), {"a": 2, "b": None, "c": 3, "d": 1})
        self.assertEqual(self.tracker_json(self.key("c"))["tab_no"], 3)
        self.eventually(lambda: self.sb.tty(self.tty("c")).endswith(osc(BLUE + " 3")))
        self.assertEqual(self.sb.post("/api/tabs/compact"), (200, {"ok": True}))  # already compact: nothing moves
        self.assertEqual(self.numbers(), {"a": 2, "b": None, "c": 3, "d": 1})

    def test_renumbering_with_no_numbered_session_is_allowed(self):
        """Rules: R-ENG-80"""
        self.put("a")
        self.sb.start_tracker()
        self.assertEqual(self.sb.post("/api/tabs/compact"), (200, {"ok": True}))


class TabEdges(TabCase):
    """Less usual paths of the tab labels."""

    def test_a_poll_that_loses_the_claude_code_facts_frees_every_number_and_clears_every_tab(self):
        """Rules: R-ENG-93
        Quirk: R-ENG-93"""
        self.tabbed("a")
        self.tabbed("b")
        self.sb.start_tracker()
        self.assertEqual(self.post(self.key("b"), "tab", {"tab_no": 5}), (200, {"ok": True}))
        self.eventually(lambda: self.sb.tty("ttys020") == osc(BLUE + " 2") + osc(BLUE + " 5"))
        self.put("bad", prompt="", dir=5)  # the Claude Code facts cannot be read as a whole (R-ENG-86)
        self.eventually(lambda: self.numbers() == {"a": None, "b": None})
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") + osc("")
                        and self.sb.tty("ttys020") == osc(BLUE + " 2") + osc(BLUE + " 5") + osc(""))
        os.unlink(os.path.join(self.sdir(self.key("bad")), "facts.json"))
        self.eventually(lambda: self.numbers() == {"a": 1, "b": 2})  # the 5 is gone: numbers are given out afresh
        self.eventually(lambda: self.sb.tty("ttys020").endswith(osc("") + osc(BLUE + " 2")))

    def test_a_session_whose_facts_file_goes_missing_loses_its_number_and_its_tab_is_cleared(self):
        """Rules: R-ENG-93"""
        self.tabbed("a")
        self.tabbed("b")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") and self.sb.tty("ttys020") == osc(BLUE + " 2"))
        os.unlink(os.path.join(self.sdir(self.key("a")), "facts.json"))
        self.eventually(lambda: self.numbers() == {"a": None, "b": 2})
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") + osc(""))
        self.assertIsNotNone(self.row(self.key("a")))  # the row stays (R-ENG-103)
        self.assertEqual(self.sb.tty("ttys020"), osc(BLUE + " 2"))

    def test_what_the_tracker_has_written_to_tabs_is_forgotten_when_it_restarts(self):
        """Rules: R-ENG-94
        Quirk: R-ENG-94"""
        self.tabbed("a")
        self.tabbed("b")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") and self.sb.tty("ttys020") == osc(BLUE + " 2"))
        self.sb.stop_tracker()
        self.procs["b"].hook(ev("SessionEnd", "b"), env=TITLE_OFF)  # b ends while nobody is looking
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") * 2)  # a unchanged label is written again
        self.assertEqual(self.numbers(), {"a": 1, "b": None})
        self.sb.wait_polls(2)
        self.assertEqual(self.sb.tty("ttys020"), osc(BLUE + " 2"))  # and b's tab is not cleared

    def test_a_session_that_moves_to_another_terminal_keeps_its_number_and_the_old_tab_is_cleared(self):
        """Rules: R-ENG-100"""
        self.tabbed("a", tty="ttys010")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1"))
        s2 = self.sb.session_proc()  # the session is resumed from another terminal
        self.sb.ps(s2.pid, tty="ttys020")
        s2.hook(ev("SessionStart", "a", source="resume", cwd=self.sb.root), env=TITLE_OFF)
        s2.hook(ev("UserPromptSubmit", "a", prompt="again"), env=TITLE_OFF)
        self.eventually(lambda: self.sb.tty("ttys020").endswith(osc(BLUE + " 1")))
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1") + osc(""))
        self.assertEqual(self.tab_no("a"), 1)

    def test_a_clear_that_fails_is_not_tried_again(self):
        """Rules: R-ENG-100
        Quirk: R-ENG-100"""
        self.tabbed("a")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.tty("ttys010") == osc(BLUE + " 1"))
        path = os.path.join(self.sb.test, "dev", "ttys010")
        os.unlink(path)
        os.makedirs(path)  # writing to it now fails
        self.procs["a"].hook(ev("SessionEnd", "a"), env=TITLE_OFF)
        self.eventually(lambda: "tab title write to ttys010 failed" in self.sb.tracker_log())
        os.rmdir(path)
        self.sb.wait_polls(3)
        self.assertFalse(os.path.exists(path))

    def test_with_tab_titles_off_ps_is_not_asked_for_a_terminal(self):
        """Rules: R-ENG-76"""
        self.tabbed("a", cfg={"tab_titles": False})
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual((self.tty_probes("a"), self.tab_no("a"), self.sb.tty("ttys010")), (0, None, b""))

    def test_two_live_sessions_holding_the_same_stored_number_leave_it_to_the_older(self):
        """Rules: R-ENG-101"""
        self.tabbed("a")
        self.tabbed("b")
        self.write(self.key("a"), "tracker.json", json.dumps({"first_seen": 100.0, "tab_no": 3}))
        self.write(self.key("b"), "tracker.json", json.dumps({"first_seen": 200.0, "tab_no": 3}))
        self.sb.start_tracker()
        self.assertEqual(self.numbers(), {"a": 3, "b": 1})


class BusinessTime(EngineCase):
    """`business_wait_seconds` is computed when the snapshot is made, from the wait start and the fake clock."""

    n = 0

    def business(self, since, now, cfg=None):
        """Business seconds for a session waiting since `since`, read at `now`. Each call is a new session, because a
        session's wait start does not move back once the tracker has it."""
        self.sb.write_config(dict({"orphan_business_hours": 100000, "reminder_business_hours": 100000}, **(cfg or {})))
        self.n += 1
        sid = "w%d" % self.n
        self.put(sid, since=since)
        if self.sb.tracker is None:
            self.sb.start_tracker()
        self.eventually(lambda: self.row(self.key(sid)))
        self.sb.set_now(now)
        return self.row(self.key(sid))["business_wait_seconds"]

    def test_business_time_is_the_part_of_the_wait_inside_the_working_window_of_working_days(self):
        """Rules: R-ENG-81"""
        cases = [
            # (waiting since, now, expected business seconds)
            ((2026, 3, 3, 8, 0), (2026, 3, 3, 10, 0), 3600),               # starts before the window opens
            ((2026, 3, 3, 9, 15), (2026, 3, 3, 9, 45), 1800),              # wholly inside
            ((2026, 3, 3, 12, 0), (2026, 3, 3, 12, 0), 0),                 # no time at all
            ((2026, 3, 3, 17, 0), (2026, 3, 3, 22, 0), 0),                 # after hours, same evening
            ((2026, 3, 3, 6, 0), (2026, 3, 3, 8, 0), 0),                   # before hours, same morning
            ((2026, 3, 3, 6, 0), (2026, 3, 3, 22, 0), 8 * 3600),           # a whole day around the window
            ((2026, 3, 2, 16, 30), (2026, 3, 3, 9, 30), 3600),             # overnight: half an hour each side
            ((2026, 3, 2, 9, 0), (2026, 3, 4, 17, 0), 24 * 3600),          # three full days
            ((2026, 2, 27, 16, 0), (2026, 3, 3, 10, 0), 10 * 3600),        # over a weekend: 1h + 8h + 1h
            ((2026, 2, 28, 12, 0), (2026, 3, 1, 12, 0), 0),                # a weekend alone
        ]
        for since, now, expected in cases:
            with self.subTest(since=since, now=now):
                self.assertEqual(self.business(utc(*since), utc(*now)), expected)

    def test_the_wall_clock_wait_is_the_plain_difference(self):
        """Rules: R-ENG-81"""
        self.business(utc(2026, 2, 27, 16, 0), utc(2026, 3, 3, 10, 0))
        self.assertEqual(self.row(self.key("w1"))["wall_wait_seconds"], 4 * 86400 - 6 * 3600)

    def test_a_holiday_and_the_day_a_weekend_holiday_falls_on_are_decided_by_the_observed_day(self):
        """Rules: R-ENG-82"""
        # 4 July 2026 is a Saturday: Friday 3 July is the day off, and Saturday itself is only a weekend day
        self.assertEqual(self.business(utc(2026, 7, 3, 9, 0), utc(2026, 7, 3, 17, 0)), 0)
        self.assertEqual(self.business(utc(2026, 7, 2, 16, 0), utc(2026, 7, 6, 10, 0)), 2 * 3600)  # 1h Thu + 1h Mon
        # with Saturday a working day it is an ordinary one: the holiday is not observed twice
        self.assertEqual(self.business(utc(2026, 7, 4, 8, 0), utc(2026, 7, 4, 10, 0), {"workdays": [0, 1, 2, 3, 4, 5]}),
                         3600)
        self.assertEqual(self.business(utc(2026, 7, 3, 8, 0), utc(2026, 7, 3, 10, 0), {"workdays": [0, 1, 2, 3, 4, 5]}), 0)

    def test_a_holiday_on_a_sunday_is_observed_on_the_monday(self):
        """Rules: R-ENG-82"""
        # 1 January 2023 is a Sunday: Monday 2 January is the day off, and Sunday itself only a weekend day
        self.assertEqual(self.business(utc(2023, 1, 2, 9, 0), utc(2023, 1, 2, 17, 0)), 0)
        self.assertEqual(self.business(utc(2023, 1, 3, 9, 0), utc(2023, 1, 3, 17, 0)), 8 * 3600)
        self.assertEqual(self.business(utc(2023, 1, 1, 9, 0), utc(2023, 1, 1, 17, 0), {"workdays": [0, 1, 2, 3, 4, 5, 6]}),
                         8 * 3600)

    def test_the_window_is_in_the_local_time_zone_including_across_a_daylight_saving_change(self):
        """Rules: R-ENG-83"""
        self.sb.tz = "America/New_York"  # before anything starts: every process sees it
        self.assertEqual(self.business(utc(2026, 3, 3, 14, 0), utc(2026, 3, 3, 22, 0)), 8 * 3600)  # 09:00 to 17:00 there
        self.assertEqual(self.business(utc(2026, 3, 3, 14, 0), utc(2026, 3, 3, 21, 0)), 7 * 3600)
        # clocks went forward on Sunday 8 March 2026: Monday 09:00 is 13:00 UTC, no longer 14:00
        self.assertEqual(self.business(utc(2026, 3, 9, 13, 0), utc(2026, 3, 9, 21, 0)), 8 * 3600)
        self.assertEqual(self.business(utc(2026, 3, 9, 13, 0), utc(2026, 3, 9, 14, 0)), 3600)


class Resilience(EngineCase):
    def test_a_tracker_that_was_down_sends_the_missed_reminder_once_and_flags_a_session_that_waited_too_long(self):
        """Rules: R-ENG-20, R-ENG-22"""
        self.alerting()
        self.sb.stop_tracker()
        self.sb.set_now(utc(2026, 3, 3, 15, 0))  # five business hours later
        self.sb.start_tracker()
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles()[1], "⏰ Fix the widget · waiting 5h")
        self.sb.stop_tracker()
        self.sb.set_now(utc(2026, 3, 4, 12, 0))  # and a day later
        self.sb.start_tracker()
        self.eventually(lambda: len(self.notices()) == 3)
        self.assertEqual(self.titles()[2], "🧹 Fix the widget · possibly orphaned")

    def test_a_state_the_tracker_does_not_know_is_shown_as_it_is_and_neither_alerts_nor_ends_the_wait_clock(self):
        """Rules: R-ENG-30"""
        self.put("a", state="running", kind=NULL)
        self.sb.start_tracker()
        self.edit(self.key("a"), state="paused", kind=NULL)
        self.eventually(lambda: self.row(self.key("a"))["state"] == "paused")
        self.tick(20 * 3600)
        self.assertEqual(self.count_after(), 0)
        self.assertEqual(self.tracker_json(self.key("a"))["last_state"], "paused")
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(self.notices)  # a wait that begins from there alerts like any other

    def test_a_claude_code_facts_file_that_cannot_be_read_stops_all_claude_code_updates_and_is_logged_every_poll(self):
        """Rules: R-ENG-86
        Quirk: R-ENG-86"""
        self.put("good", state="running", kind=NULL)
        self.sb.start_tracker()
        self.put("bad", prompt="", dir=5)  # a working directory that is not text, and no prompt to name it by
        self.edit(self.key("good"), state="waiting", kind="turn-ended", since=self.sb.now)
        failed = lambda: [l for l in self.sb.tracker_log().splitlines() if " cc collector failed: " in l]
        self.eventually(lambda: len(failed()) >= 3)
        lines = failed()
        self.assertEqual((self.row(self.key("good"))["state"], self.row(self.key("bad")), self.notices()),
                         ("running", None, []))  # the others are not looked at
        self.assertTrue(all(l.endswith("AttributeError(\"'int' object has no attribute 'rstrip'\")") for l in lines), lines[0])
        os.unlink(os.path.join(self.sdir(self.key("bad")), "facts.json"))  # taking it away lets them be seen again
        self.eventually(lambda: self.row(self.key("good"))["state"] == "waiting")

    def test_a_poll_that_fails_part_way_sends_no_notification(self):
        """Rules: R-ENG-97
        Quirk: R-ENG-97"""
        self.put("a", state="running", kind=NULL)
        self.put("b", state="running", kind=NULL)
        self.sb.start_tracker()
        # b's bad start goes first: any poll after the first edit fails before it sends anything
        self.edit(self.key("b"), state="waiting", kind="turn-ended", since="soon")  # a start that is not a number
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(lambda: "poll failed: " in self.sb.tracker_log())
        self.sb.wait_polls(3)
        self.assertEqual(self.notices(), [])  # whatever was found before the failure is not sent, now or later

    def test_a_reminder_interval_of_zero_makes_every_poll_with_a_waiting_session_fail(self):
        """Rules: R-ENG-99
        Quirk: R-ENG-99"""
        self.sb.write_config({"reminder_business_hours": 0})
        self.put("a")
        self.sb.start_tracker()
        self.assertIn("poll failed: ZeroDivisionError", self.sb.tracker_log())
        self.assertEqual(self.rows(), [])

    def test_a_session_that_was_loaded_before_the_interval_broke_keeps_its_row_through_the_failing_polls(self):
        """Rules: R-ENG-99
        Quirk: R-ENG-99"""
        self.put("a", state="running", kind=NULL)
        self.sb.start_tracker()
        self.sb.write_config({"reminder_business_hours": 0})
        self.edit(self.key("a"), state="waiting", kind="turn-ended", since=self.sb.now)
        self.eventually(lambda: "poll failed: ZeroDivisionError" in self.sb.tracker_log())
        self.sb.wait_polls(2)
        self.assertIsNotNone(self.row(self.key("a")))  # the row stays (it shows the facts read before the failure)
        self.assertIsNone(self.tracker_json(self.key("a"))["waiting_since"])  # nothing of the failing polls is saved
        self.put("b")  # a session new to the tracker gets none
        self.sb.wait_polls(2)
        self.assertIsNone(self.row(self.key("b")))

    def test_a_negative_reminder_interval_sends_no_reminder(self):
        """Rules: R-ENG-99
        Quirk: R-ENG-99"""
        self.alerting({"reminder_business_hours": -1})
        self.sb.advance(3 * 3600)
        self.assertEqual(self.count_after(), 1)

    def test_a_command_that_fails_inside_the_tracker_answers_500(self):
        """Rules: R-ENG-99
        Quirk: R-ENG-99"""
        self.put("a")
        self.sb.start_tracker()
        self.post(self.key("a"), "park")
        self.sb.write_config({"reminder_business_hours": 0})
        self.sb.wait_polls(2)
        status, body = self.post(self.key("a"), "unpark")
        self.assertEqual(status, 500)
        self.assertTrue(body["error"].startswith("command failed: "), body)

    def test_a_done_session_goes_on_aging_while_the_claude_code_collector_fails(self):
        """Rules: R-ENG-86"""
        self.sb.write_config({"done_retention_hours": 1})
        self.put("fin")
        self.sb.start_tracker()
        self.post(self.key("fin"), "done")
        self.put("bad", prompt="", dir=5)
        self.sb.advance(3600)
        self.eventually(lambda: os.path.isdir(os.path.join(self.sb.state, ".archive", self.key("fin"))))

    def test_tracker_json_records_the_sessions_state_for_the_next_run(self):
        """Rules: R-ENG-85"""
        s = self.hooked()
        self.sb.set_now(DEFAULT_NOW + 100)
        self.sb.start_tracker()
        t = self.tracker_json(KEY)
        self.assertEqual((t["first_seen"], t["last_state"], t["waiting_since"], t["lifecycle"], t["priority"]),
                         (DEFAULT_NOW + 100, "running", None, "active", "medium"))
        self.move(DEFAULT_NOW + 160)
        s.hook(ev("Stop", last_assistant_message="Done"))  # the hook stamps the Stop with the clock: +160
        self.eventually(lambda: self.tracker_json(KEY)["last_state"] == "waiting")
        t = self.tracker_json(KEY)
        self.assertEqual((t["waiting_since"], t["alerted_at"], t["reminders_sent"], t["first_seen"]),
                         (DEFAULT_NOW + 160, DEFAULT_NOW + 160, 0, DEFAULT_NOW + 100))
        self.move(DEFAULT_NOW + 160 + 3600)
        self.eventually(lambda: self.tracker_json(KEY)["reminders_sent"] == 1)
        self.assertEqual(self.tracker_json(KEY)["alerted_at"], DEFAULT_NOW + 160)  # the first alert's time stays
        self.post(KEY, "park")
        self.post(KEY, "unpark")
        self.assertEqual(self.tracker_json(KEY)["orphan_restart_at"], self.sb.now)
        s.end()
        self.eventually(lambda: self.tracker_json(KEY)["lifecycle"] == "orphan")
        t = self.tracker_json(KEY)
        self.assertEqual((t["last_state"], t["orphan_reason"]), ("gone", "process exited without SessionEnd"))


class EdgeCases(EngineCase):
    def test_a_session_whose_tracker_json_says_archived_is_not_shown_and_not_touched(self):
        """Rules: R-ENG-87"""
        self.put("a")
        self.put("b")
        write_atomic(os.path.join(self.sdir(self.key("a")), "tracker.json"), json.dumps({"first_seen": 5, "lifecycle": "archived"}))
        self.sb.start_tracker()
        self.assertEqual(self.order(), [self.key("b")])
        self.assertEqual(self.post(self.key("a"), "park"), (404, {"error": "no such session"}))
        self.edit(self.key("a"), state="running", kind=NULL)
        self.sb.wait_polls(2)
        self.assertEqual(self.tracker_json(self.key("a")), {"first_seen": 5, "lifecycle": "archived"})  # left as it was

    def test_a_finish_request_that_is_already_there_when_a_session_is_first_seen_finishes_it_at_once(self):
        """Rules: R-ENG-37"""
        self.put("a")
        self.write(self.key("a"), "done.json", json.dumps({"by": "agent", "epoch": self.sb.now - 50, "ts": "2026-03-03T09:59:10+00:00"}))
        self.sb.start_tracker()
        r = self.row(self.key("a"))
        self.assertEqual((r["lifecycle"], r["done_at"]), ("done", self.sb.now))
        self.assertEqual(self.tracker_json(self.key("a"))["done_seen_ts"], self.sb.now - 50)
        self.assertEqual(self.count_after(), 0)

    def test_a_session_with_only_a_published_record_still_gets_a_final_entry(self):
        """Rules: R-ENG-42"""
        self.put("a", prompt="")
        self.sb.start_tracker()
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: shipped\n---\nShipped the fix. More detail.\n")
        self.eventually(lambda: self.tracker_json(self.key("a"))["record_path"])
        rel = self.tracker_json(self.key("a"))["record_path"]
        self.edit(self.key("a"), state="ended", kind=NULL)
        self.eventually(lambda: "Finished." in self.worklog_text())
        self.assertIn("(record: %s)" % rel, self.worklog_text())

    def test_deleting_a_flagged_session_publishes_a_record_it_wrote_since_the_last_poll(self):
        """Rules: R-ENG-45, R-ENG-44"""
        self.sb.write_config({"poll_seconds": 60})
        self.put("a", since=self.sb.now - 3 * 86400, prompt="Fix the widget")
        self.sb.start_tracker()
        self.assertEqual(self.row(self.key("a"))["lifecycle"], "orphan")
        self.write(self.key("a"), "record.md", "---\nweight: normal\noutcome: abandoned\n---\nStopped half way.\n")
        self.assertEqual(self.post(self.key("a"), "delete"), (200, {"ok": True}))
        published = [f for _, _, fs in os.walk(os.path.join(self.sb.worklog, "records")) for f in fs]
        self.assertEqual(len(published), 1)
        self.assertNotIn("Finished", self.worklog_text())

    def test_a_digest_reminder_is_sent_on_its_own_after_the_alerts_of_the_poll_and_never_batched_with_them(self):
        """Rules: R-ENG-84"""
        self.sb.set_now(utc(2026, 3, 3, 8, 30))
        self.sb.write_config({"digest_reminder": True})
        os.makedirs(self.sb.worklog, exist_ok=True)
        write_atomic(os.path.join(self.sb.worklog, "2026-02.md"), "# Work log: February 2026\n")  # no digest of it yet
        for sid in ("a", "b", "c", "d"):
            self.put(sid, since=self.sb.now)
        self.sb.start_tracker()
        self.assertEqual(self.notices(), [])  # before the working window opens: no digest reminder, no reminders
        self.sb.set_now(utc(2026, 3, 3, 10, 0))  # one business hour for each session and the day's first reminder
        self.eventually(lambda: len(self.notices()) == 2)
        batch, digest = self.notices()
        self.assertEqual(batch[0], "4 agents need you")
        self.assertEqual(digest[0], "🗓 Monthly digest due · February 2026")

    def test_a_wait_that_begins_after_the_clock_has_no_business_time_and_a_negative_wall_time(self):
        """Rules: R-ENG-08, R-ENG-81"""
        self.put("a", since=self.sb.now + 7200)
        self.sb.start_tracker()
        r = self.row(self.key("a"))
        self.assertEqual((r["business_wait_seconds"], r["wall_wait_seconds"]), (0, -7200))
