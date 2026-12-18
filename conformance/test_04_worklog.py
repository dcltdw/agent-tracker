"""Stage 4 conformance: the monthly work log, published session records, the monthly digest reminder and the digest command.

Drives only entry points (tracker.py, bin/agent-state, bin/worklog-digest) and HTTP, moves the fake clock, and reads what
comes out: the work-log files, the published records, the dashboard snapshot, the `osascript` and `claude` calls. Log lines,
records and facts are written as files, which are documented inputs, so a test controls exactly what the tracker reads.
Rules are in spec/04-worklog.md; each test names the rules it checks on a `Rules:` line.
"""
import calendar
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import unittest

from harness import DEFAULT_NOW, IMPL, TrackerCase
from harness.sandbox import read_json, write_atomic

SID = "0b9c1f3e-1111-2222-3333-444455556666"
KEY = "cc-" + SID
HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(os.path.dirname(HERE), "spec", "04-worklog.md")
APP_IGNORE = shutil.ignore_patterns(".git", ".superpowers", "__pycache__", "tests", "conformance", "spec", "dist",
                                    "local.json", "local-banned.txt", "PLAN*.md", "PUBLISHING-PERSONAL.md")
RECORD = ("---\nweight: normal\noutcome: shipped\ntickets: [ECHO-123]\nrepos: [testorg/widgets]\nprs: [12]\n---\n"
          "Shipped the fix. Then more.\n")


def utc(y, m, d, hh=0, mm=0):
    return float(calendar.timegm((y, m, d, hh, mm, 0)))


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def has_bsd_date():
    try:
        return subprocess.run(["/bin/date", "-v1d", "+%Y"], capture_output=True).returncode == 0
    except OSError:
        return False


def sid(n):
    """A distinct Claude Code session id whose published-record short id is the zero-padded number."""
    return "%08d-aaaa-bbbb-cccc-ddddeeeeffff" % n


class LogCase(TrackerCase):
    """Helpers shared by the stage's tests. Sessions are hand-written facts.json files (a documented input)."""

    def setUp(self):
        super().setUp()
        self.sb.answer("osascript", [], stdout="")  # notifications succeed

    def until(self, fn, what="condition", timeout=30.0):
        return self.sb.wait_until(fn, what, timeout)

    def logged(self, text, what=None):
        """Wait until `text` shows in tracker.log (which keeps only its last 4000 characters)."""
        return self.until(lambda: text in self.sb.tracker_log(), what or "%r in tracker.log" % text)

    def key(self, s):
        return "cc-" + s

    def sdir(self, key):
        return os.path.join(self.sb.state, key)

    def put(self, s=SID, prompt="Fix the widget", state="running", **kw):
        """Write the facts.json of a Claude Code session: running at the fake clock, no process."""
        key = self.key(s)
        os.makedirs(self.sdir(key), exist_ok=True)
        facts = {"harness": "cc", "session_id": s, "state": state, "kind": None, "since": self.sb.now,
                 "dir": "/work/widgets", "prompt": prompt, "needs": "", "updated": self.sb.now, "seq_ns": 1,
                 "pid": None, "pid_start": "", "title_off": False}
        facts.update(kw)
        write_atomic(os.path.join(self.sdir(key), "facts.json"), json.dumps(facts))
        return key

    def edit(self, key, **kw):
        path = os.path.join(self.sdir(key), "facts.json")
        facts = read_json(path, {})
        facts.update(kw)
        write_atomic(path, json.dumps(facts))

    def write(self, key, name, text):
        os.makedirs(self.sdir(key), exist_ok=True)
        write_atomic(os.path.join(self.sdir(key), name), text)

    def log_lines(self, key, *pairs, append=False):
        """Write (or append to) the session's log.jsonl: one `{"ts", "text"}` line per (ts, text) pair."""
        text = "".join(json.dumps({"ts": ts, "text": t}) + "\n" for ts, t in pairs)
        if append:
            with open(os.path.join(self.sdir(key), "log.jsonl"), "a", encoding="utf-8") as f:
                f.write(text)
        else:
            self.write(key, "log.jsonl", text)

    def tracker_json(self, key):
        return read_json(os.path.join(self.sdir(key), "tracker.json"), {})

    def month(self, name="2026-03"):
        path = os.path.join(self.sb.worklog, name + ".md")
        return read_text(path) if os.path.exists(path) else None

    def seed(self, text, name="2026-03"):
        os.makedirs(self.sb.worklog, exist_ok=True)
        write_atomic(os.path.join(self.sb.worklog, name + ".md"), text)

    def expect_month(self, expected, name="2026-03", timeout=30.0):
        """Wait until the month file reads `expected`; on failure the assertion shows the last content."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.month(name) == expected:
                return
            time.sleep(0.05)
        self.assertEqual(self.month(name), expected)

    def notices(self):
        """Every notification sent so far as (title, body)."""
        out = []
        for c in self.sb.calls("osascript"):
            rest = c["argv"][c["argv"].index("--") + 1:]
            out.append((rest[0], rest[1]))
        return out

    def count_after(self):
        """Wait two polls, then count the notifications (for 'nothing more was sent' checks)."""
        self.sb.wait_polls(2)
        return len(self.notices())

    def move(self, t):
        """Set the fake clock and wait for a poll at it, so what is written next is read with the new clock."""
        self.sb.set_now(t)
        self.sb.settle()

    def post(self, key, action, body=None):
        return self.sb.post("/api/session/%s/%s" % (key, action), body)

    def published(self):
        base = os.path.join(self.sb.worklog, "records")
        return sorted(os.path.relpath(os.path.join(d, f), self.sb.worklog)
                      for d, _, fs in os.walk(base) for f in fs)

    def digest_rows(self):
        return self.sb.api_state()["digest"]

    def months(self, *names):
        for name in names:
            self.seed("# Work log\n", name)

    def oc_world(self, sessions):
        """Teach the fake `opencode` a service that lists these sessions (none running, nothing pending)."""
        def rule(contains, payload=None, code=0, stderr=""):
            return {"contains": contains, "stdout": json.dumps(payload) if payload is not None else "",
                    "stderr": stderr, "code": code}
        rules = [rule(["/api/session/active"], {"data": {}}),
                 rule(["/api/form"], {"data": []}), rule(["/api/permission/request"], {"data": []}),
                 rule(["&type=user"], {"data": []}), rule(["&type=assistant"], {"data": []}),
                 rule(["/api/session?parentID=null"], {"data": sessions, "cursor": {"next": None}}),
                 rule(["/api/session/"], None, 1, "404 not found")]
        write_atomic(os.path.join(self.sb.test, "fakes", "opencode.json"), json.dumps(rules))

    def oc_session(self, sid_, title="OC task"):
        now = self.sb.now
        return {"id": sid_, "title": title, "time": {"created": int((now - 400) * 1000), "updated": int((now - 100) * 1000)},
                "location": {"directory": "/work/oc"}}

    def app_copy(self, dest):
        shutil.copytree(IMPL, dest, symlinks=True, ignore=APP_IGNORE)
        return dest

    def start_tracker_from(self, app, env=None):
        """Start tracker.py from another copy of the app with the sandbox's environment (plus `env`); wait for a first poll."""
        before = self.sb.polls()
        log = open(os.path.join(self.sb.root, "tracker-copy.log"), "w")
        self.addCleanup(log.close)
        p = subprocess.Popen([sys.executable, os.path.join(app, "tracker.py")], env=dict(self.sb.env, **(env or {})),
                             cwd=self.sb.root,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        self.sb.procs.append(p)

        def ready():
            if p.poll() is not None:
                return True
            try:
                return self.sb.polls() > before and self.sb.get("/api/health")[0] == 200
            except OSError:
                return False
        self.until(ready, "a first poll")
        self.assertIsNone(p.poll(), "tracker exited early")
        return p


# ---------------------------------------------------------------------------------------------------------------------
# The month file


SAMPLE_LINES = (
    ("2026-03-03T09:05:00", "Opened PR 12"),
    ("2026-03-02T16:40:00", "Reviewed the schema change"),
    ("2026-03-03T08:30:00", "Started the fix"),
    ("2026-03-03T09:05:00", "Merged PR 12"),
    ("2026-03-05T11:00:00", "Released 1.2.3"),
    ("2026-03-04T09:00:00", "Wrote the docs"),
)
SAMPLE_MONTH = """# Work log: March 2026

## 2026-03-02 (Mon)
- 16:40 · Fix the widget: Reviewed the schema change

## 2026-03-03 (Tue)
- 08:30 · Fix the widget: Started the fix
- 09:05 · Fix the widget: Opened PR 12
- 09:05 · Fix the widget: Merged PR 12

## 2026-03-04 (Wed)
- 09:00 · Fix the widget: Wrote the docs

## 2026-03-05 (Thu)
- 11:00 · Fix the widget: Released 1.2.3
"""


class MonthFile(LogCase):
    def test_log_lines_build_a_month_file_with_a_title_day_sections_and_entries_in_day_and_time_order(self):
        """Rules: R-LOG-01, R-LOG-02, R-LOG-03, R-LOG-05, R-LOG-06, R-LOG-09, R-LOG-16, R-LOG-18"""
        key = self.put()
        self.log_lines(key, *SAMPLE_LINES, ("2026-04-01T10:00:00", "April starts"))
        self.sb.start_tracker()
        self.expect_month(SAMPLE_MONTH)
        self.expect_month("# Work log: April 2026\n\n## 2026-04-01 (Wed)\n- 10:00 · Fix the widget: April starts\n",
                          "2026-04")
        self.assertEqual(sorted(n for n in os.listdir(self.sb.worklog) if n.endswith(".md")), ["2026-03.md", "2026-04.md"])

    def test_the_work_log_directory_is_created_when_missing_and_the_file_is_private(self):
        """Rules: R-LOG-01, R-LOG-13"""
        shutil.rmtree(self.sb.worklog)
        key = self.put()
        self.log_lines(key, ("2026-03-03T09:05:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.until(lambda: self.month() is not None, "the month file")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.sb.worklog, "2026-03.md")).st_mode), 0o600)
        self.sb.wait_polls(2)
        self.assertEqual(os.listdir(self.sb.worklog), ["2026-03.md"])  # no temporary file is left behind

    def test_whitespace_runs_in_a_label_and_text_become_one_space(self):
        """Rules: R-LOG-07"""
        key = self.put(prompt="  Fix \t the\n widget ")
        self.log_lines(key, ("2026-03-03T10:00:00", "\n line one\n\nline   two\t end \n"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: line one line two end\n")

    def test_an_entry_body_is_cut_to_400_characters_with_an_ellipsis(self):
        """Rules: R-LOG-08"""
        key = self.put()
        label = "Fix the widget: "  # 16 characters
        self.log_lines(key, ("2026-03-03T10:00:00", "a" * 384),                      # 400 in all: kept whole
                       ("2026-03-03T10:01:00", "é" * 385),                       # 401: cut to 399 + the ellipsis
                       ("2026-03-03T10:02:00", "c" * 382 + " " + "d" * 10))            # char 399 is a space: dropped
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n"
                          "- 10:00 · " + label + "a" * 384 + "\n"
                          "- 10:01 · " + label + "é" * 383 + "…\n"
                          "- 10:02 · " + label + "c" * 382 + "…\n")

    def test_a_blank_text_gives_an_entry_with_the_label_alone(self):
        """Rules: R-LOG-06, R-LOG-18"""
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", " \n "), ("2026-03-03T10:01:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget\n"
                          "- 10:01 · Fix the widget: Opened PR 12\n")

    def test_entries_go_after_the_last_earlier_or_equal_timed_bullet_and_hand_edits_stay_where_they_are(self):
        """Rules: R-LOG-04, R-LOG-09, R-LOG-10, R-LOG-12"""
        self.seed("# Work log: March 2026\nNotes at the top, kept as written.\n\n## 2026-03-03 (Tue)\n"
                  "Morning note by hand\n- 08:00 · hand: added\n- 9:05 odd bullet without a two-digit hour\n"
                  "- 09:30 · hand: second\nClosing note by hand\n\n## Parked ideas\n- 12:00 · hand: after another heading\n")
        key = self.put()
        self.log_lines(key, ("2026-03-03T08:30:00", "early"), ("2026-03-03T11:00:00", "late"),
                       ("2026-03-03T13:00:00", "last"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\nNotes at the top, kept as written.\n\n## 2026-03-03 (Tue)\n"
                          "Morning note by hand\n- 08:00 · hand: added\n- 9:05 odd bullet without a two-digit hour\n"
                          "- 08:30 · Fix the widget: early\n"
                          "- 09:30 · hand: second\n"
                          "Closing note by hand\n\n## Parked ideas\n"
                          "- 11:00 · Fix the widget: late\n- 12:00 · hand: after another heading\n"
                          "- 13:00 · Fix the widget: last\n")

    def test_a_new_day_goes_before_the_first_later_dated_heading_whatever_order_the_file_is_in(self):
        """Rules: R-LOG-03, R-LOG-04"""
        self.seed("# Work log: March 2026\n\n## 2026-03-05 hand-written heading\n- 09:00 · hand: later\n\n"
                  "## 2026-03-01 (Sun)\n- 09:00 · hand: earlier\n## 2026-03-04x not a day heading\n"
                  "- 09:30 · hand: still in the first of March\n")
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "three"), ("2026-03-02T10:00:00", "two"),
                       ("2026-03-01T10:00:00", "one"), ("2026-03-06T10:00:00", "six"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n"
                          "## 2026-03-02 (Mon)\n- 10:00 · Fix the widget: two\n\n"
                          "## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: three\n\n"
                          "## 2026-03-05 hand-written heading\n- 09:00 · hand: later\n\n"
                          "## 2026-03-01 (Sun)\n- 09:00 · hand: earlier\n## 2026-03-04x not a day heading\n"
                          "- 09:30 · hand: still in the first of March\n- 10:00 · Fix the widget: one\n\n"
                          "## 2026-03-06 (Fri)\n- 10:00 · Fix the widget: six\n")

    def test_an_entry_placed_straight_above_the_next_day_heading_gets_a_blank_line_after_it(self):
        """Rules: R-LOG-11"""
        self.seed("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n## 2026-03-04 (Wed)\n- 09:00 · hand: next day\n")
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "first of the day"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: first of the day\n\n"
                          "## 2026-03-04 (Wed)\n- 09:00 · hand: next day\n")

    def test_line_endings_become_line_feeds_and_blank_lines_at_the_end_of_the_file_are_dropped(self):
        """Rules: R-LOG-12"""
        os.makedirs(self.sb.worklog, exist_ok=True)
        with open(os.path.join(self.sb.worklog, "2026-03.md"), "wb") as f:
            f.write(b"# Work log: March 2026\r\n\r\n## 2026-03-03 (Tue)\r\n- 09:00 \xc2\xb7 hand: a\rlone return\r\n\r\n\r\n\r\n")
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "new"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 09:00 · hand: a\n"
                          "- 10:00 · Fix the widget: new\nlone return\n")

    def test_an_empty_month_file_gets_the_title_and_a_file_without_a_heading_keeps_its_text(self):
        """Rules: R-LOG-02, R-LOG-12"""
        self.seed("", "2026-03")
        self.seed("Just my own notes\n", "2026-04")
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "march"), ("2026-04-03T10:00:00", "april"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: march\n")
        self.expect_month("Just my own notes\n\n## 2026-04-03 (Fri)\n- 10:00 · Fix the widget: april\n", "2026-04")

    def test_times_and_days_are_local_times_and_a_stamp_with_an_offset_is_converted(self):
        """Rules: R-LOG-15"""
        self.sb.tz = "America/New_York"  # UTC-5 until 8 March 2026, UTC-4 after
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "naive stays"), ("2026-03-03T15:30:00+00:00", "utc converts"),
                       ("2026-03-10T12:00:00+00:00", "after the clocks change"),
                       ("2026-04-01T02:00:00+00:00", "month shifts back"), ("2026-03-03T10:00:00+05:30", "other offset"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n"
                          "## 2026-03-02 (Mon)\n- 23:30 · Fix the widget: other offset\n\n"
                          "## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: naive stays\n"
                          "- 10:30 · Fix the widget: utc converts\n\n"
                          "## 2026-03-10 (Tue)\n- 08:00 · Fix the widget: after the clocks change\n\n"
                          "## 2026-03-31 (Tue)\n- 22:00 · Fix the widget: month shifts back\n")
        self.assertIsNone(self.month("2026-04"))

    def test_identical_log_lines_are_all_entries_and_each_line_is_taken_once(self):
        """Rules: R-LOG-16"""
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "Opened PR 12"), ("2026-03-03T10:00:00", "Opened PR 12"))
        self.sb.start_tracker()
        both = ("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: Opened PR 12\n"
                "- 10:00 · Fix the widget: Opened PR 12\n")
        self.expect_month(both)
        r = self.sb.run("bin/agent-state", "log", key, "Opened PR 12")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.sb.run("bin/agent-state", "log", key, "Opened PR 12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.expect_month(both + "- 10:00 · Fix the widget: Opened PR 12\n" * 2)
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(self.month().count("Opened PR 12"), 4)

    def test_a_month_file_that_is_not_utf_8_stops_every_poll_until_it_is_fixed(self):
        """Rules: R-LOG-14
        Quirk: R-LOG-14"""
        os.makedirs(self.sb.worklog, exist_ok=True)
        with open(os.path.join(self.sb.worklog, "2026-03.md"), "wb") as f:
            f.write(b"# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 \xff hand\n")
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.logged("poll failed: UnicodeDecodeError(")
        self.sb.wait_polls(2)
        self.assertEqual(self.tracker_json(key), {})  # nothing about the session was saved
        self.assertIsNone(self.sb.session(key))
        self.seed("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 · hand\n")
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 · hand\n"
                          "- 10:00 · Fix the widget: Opened PR 12\n")
        self.until(lambda: self.sb.session(key), "the session row")

    def overflow_case(self, tz, stamp):
        self.sb.tz = tz
        key = self.put()
        self.log_lines(key, (stamp, "Out of range"))
        self.sb.start_tracker()
        self.logged("poll failed: OverflowError(")
        self.sb.wait_polls(2)
        self.assertEqual(self.tracker_json(key), {})
        self.assertIsNone(self.sb.session(key))
        self.log_lines(key, ("2026-03-03T10:00:00", "Opened PR 12"))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: Opened PR 12\n")

    def test_a_log_time_before_year_1_in_local_time_fails_every_poll_until_the_line_is_replaced(self):
        """Rules: R-LOG-57
        Quirk: R-LOG-57"""
        self.overflow_case("America/New_York", "0001-01-01T00:00:00+00:00")  # before the start of year 1 in New York

    def test_a_log_time_after_year_9999_in_local_time_fails_every_poll_until_the_line_is_replaced(self):
        """Rules: R-LOG-57
        Quirk: R-LOG-57"""
        self.overflow_case("Asia/Tokyo", "9999-12-31T23:59:59+00:00")  # after the end of year 9999 in Tokyo

    def test_a_naive_log_time_on_the_first_day_of_year_1_is_dropped_without_an_entry_or_a_failed_poll(self):
        """Rules: R-LOG-58
        Quirk: R-LOG-58"""
        key = self.put()
        self.log_lines(key, ("0001-01-01T00:00:00", "Before the calendar"), ("2026-03-03T10:00:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: Opened PR 12\n")
        self.sb.wait_polls(2)
        self.assertNotIn("poll failed", self.sb.tracker_log())
        self.assertEqual(sorted(n for n in os.listdir(self.sb.worklog) if n.endswith(".md")), ["2026-03.md"])
        self.assertEqual(self.month().count("Before the calendar"), 0)

    def test_a_month_file_the_tracker_cannot_read_is_replaced_by_a_new_file_holding_only_the_new_entry(self):
        """Rules: R-LOG-59, R-LOG-13
        Quirk: R-LOG-59"""
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        self.seed("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 · hand: kept by nobody\n")
        path = os.path.join(self.sb.worklog, "2026-03.md")
        os.chmod(path, 0)
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.until(lambda: stat.S_IMODE(os.stat(path).st_mode) == 0o600, "the file to be replaced")
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: Opened PR 12\n")

    def test_a_month_file_that_is_a_folder_fails_every_poll_until_it_is_removed(self):
        """Rules: R-LOG-59
        Quirk: R-LOG-59"""
        os.makedirs(os.path.join(self.sb.worklog, "2026-03.md"))
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.logged("poll failed: IsADirectoryError(")
        self.sb.wait_polls(2)
        self.assertEqual(self.tracker_json(key), {})
        os.rmdir(os.path.join(self.sb.worklog, "2026-03.md"))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: Opened PR 12\n")

    def test_a_month_file_that_is_a_symbolic_link_is_replaced_by_a_regular_file_and_the_target_is_left_alone(self):
        """Rules: R-LOG-60
        Quirk: R-LOG-60"""
        target = os.path.join(self.sb.root, "elsewhere.md")
        old = "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 · hand: first\n"
        write_atomic(target, old)
        os.makedirs(self.sb.worklog, exist_ok=True)
        link = os.path.join(self.sb.worklog, "2026-03.md")
        os.symlink(target, link)
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "Opened PR 12"))
        self.sb.start_tracker()
        self.until(lambda: not os.path.islink(link), "the link to be replaced")
        self.assertEqual(self.month(), old + "- 10:00 · Fix the widget: Opened PR 12\n")  # it read through the link
        self.assertEqual(read_text(target), old)

    def test_a_poll_that_fails_part_way_through_a_sessions_lines_adds_the_earlier_ones_again_at_every_poll(self):
        """Rules: R-LOG-61
        Quirk: R-LOG-61"""
        self.sb.tz = "Pacific/Auckland"  # 9999-12-31T23:59:59+00:00 is past the end of year 9999 here
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "First"), ("9999-12-31T23:59:59+00:00", "Out of range"))
        self.sb.start_tracker()
        self.logged("poll failed: OverflowError(")
        self.until(lambda: (self.month() or "").count("First") >= 3, "the first line to be added again")
        self.log_lines(key, ("2026-03-03T10:05:00", "Replacement"))
        self.until(lambda: "Replacement" in (self.month() or ""), "the replacement line")
        n = self.month().count("First")
        self.sb.wait_polls(2)
        self.assertEqual(self.month().count("First"), n)  # the failures stopped and nothing more is added
        self.assertEqual(self.month().count("Replacement"), 1)

    def test_a_final_entry_whose_write_fails_is_lost_and_the_session_is_done_all_the_same(self):
        """Rules: R-LOG-62
        Quirk: R-LOG-62"""
        key = self.put()
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        os.makedirs(self.sb.worklog, exist_ok=True)
        with open(os.path.join(self.sb.worklog, "2026-03.md"), "wb") as f:
            f.write(b"# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 \xff hand\n")
        self.edit(key, state="ended", since=self.sb.now + 1, updated=self.sb.now + 1)  # the session ends by itself
        self.logged("poll failed: UnicodeDecodeError(")
        good = "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 · hand\n"
        self.seed(good)
        self.until(lambda: self.tracker_json(key).get("lifecycle") == "done", "the session to be saved as done")
        self.sb.wait_polls(2)
        self.assertEqual(self.month(), good)  # no "Finished" entry, now or later
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual(self.month(), good)


    def test_a_file_of_only_newlines_or_spaces_keeps_them_and_a_trailing_line_of_spaces_stays(self):
        """Rules: R-LOG-02, R-LOG-12"""
        self.seed("\n\n\n", "2026-03")
        self.seed("   ", "2026-04")
        self.seed("# Work log: May 2026\n\n## 2026-05-03 (Sun)\n- 09:00 · hand: a\n   \n", "2026-05")
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "march"), ("2026-04-03T10:00:00", "april"),
                       ("2026-05-03T10:00:00", "may"))
        self.sb.start_tracker()
        self.expect_month("\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: march\n")
        self.expect_month("   \n\n## 2026-04-03 (Fri)\n- 10:00 · Fix the widget: april\n", "2026-04")
        self.expect_month("# Work log: May 2026\n\n## 2026-05-03 (Sun)\n- 09:00 · hand: a\n- 10:00 · Fix the widget: may\n   \n",
                          "2026-05")

    def test_day_headings_and_timed_bullets_may_use_any_unicode_digits_and_compare_as_text(self):
        """Rules: R-LOG-04, R-LOG-10
        Quirk: R-LOG-04"""
        self.seed("# Work log: March 2026\n\n## ٢٠٢٦-٠٣-٠٣\n- 09:00 · hand: under an Arabic-digit heading\n\n"
                  "## 2026-03-04 (Wed)\n- ٠٩:٣٠ · hand: Arabic-digit time\n- 10:00 · hand: b\n")
        key = self.put()
        self.log_lines(key, ("2026-03-03T08:00:00", "early"), ("2026-03-04T09:45:00", "mid"),
                       ("2026-03-04T23:59:00", "late"))
        self.sb.start_tracker()
        # the Arabic-digit heading is a day heading that sorts after every ASCII date, so 3 March is made before it;
        # the Arabic-digit time is a timed bullet that sorts after every ASCII time, so both entries go before it
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 08:00 · Fix the widget: early\n\n"
                          "## ٢٠٢٦-٠٣-٠٣\n- 09:00 · hand: under an Arabic-digit heading\n\n"
                          "## 2026-03-04 (Wed)\n- 09:45 · Fix the widget: mid\n- 23:59 · Fix the widget: late\n"
                          "- ٠٩:٣٠ · hand: Arabic-digit time\n- 10:00 · hand: b\n")

    def test_whitespace_is_what_python_calls_whitespace_so_separators_collapse_and_zero_width_characters_stay(self):
        """Rules: R-LOG-07, R-LOG-08"""
        key = self.put()
        self.log_lines(key, ("2026-03-03T10:00:00", "a\x1cb\x85c\u2028d\u00a0e\u3000f"),
                       ("2026-03-03T10:01:00", "g\u200bh\ufeffi"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Fix the widget: a b c d e f\n"
                          "- 10:01 · Fix the widget: g\u200bh\ufeffi\n")

    def test_the_length_limit_counts_characters_not_bytes_or_visible_glyphs(self):
        """Rules: R-LOG-08"""
        key = self.put()
        pile = "e\u0301" * 200  # 400 code points of 200 visible letters
        self.log_lines(key, ("2026-03-03T10:00:00", pile))
        self.sb.start_tracker()
        label = "Fix the widget: "
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · " + label + pile[:399 - len(label)] + "…\n")

    def test_a_blank_label_and_a_blank_text_give_an_entry_that_ends_in_a_space(self):
        """Rules: R-LOG-06, R-LOG-17
        Quirk: R-LOG-06"""
        self.oc_world([self.oc_session("ses_blank0000title", title=" ")])
        self.sb.start_tracker()
        key = "oc-ses_blank0000title"
        self.until(lambda: os.path.isdir(self.sdir(key)), "the session to be seen")
        self.log_lines(key, ("2026-03-03T10:00:00", "  "), ("2026-03-03T10:01:00", "Opened PR 12"))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · \n- 10:01 · Opened PR 12\n")


class EntryContent(LogCase):
    def test_a_title_the_agent_set_labels_the_log_entries_and_the_final_entry_in_place_of_the_prompt(self):
        """Rules: R-LOG-17"""
        key = self.put(prompt="Fix the widget please " + "x" * 80)
        self.sb.start_tracker()
        self.sb.run("bin/agent-state", "log", key, "Opened PR 12")
        self.until(lambda: "Opened PR 12" in (self.month() or ""), "the first entry")
        self.assertIn("- 10:00 · Fix the widget please " + "x" * 38 + ": Opened PR 12\n", self.month())  # 60 characters
        self.sb.run("bin/agent-state", "title", key, "  Widget  fix \n (ECHO-123) ")
        self.move(DEFAULT_NOW + 120)
        self.sb.run("bin/agent-state", "log", key, "Opened PR 13")
        self.until(lambda: "Opened PR 13" in (self.month() or ""), "the second entry")
        self.assertIn("- 10:02 · Widget fix (ECHO-123): Opened PR 13\n", self.month())
        self.assertEqual(self.post(key, "done"), (200, {"ok": True}))
        self.until(lambda: "Finished." in (self.month() or ""), "the final entry")
        self.assertIn("- 10:02 · Widget fix (ECHO-123): Finished.\n", self.month())
        self.assertIn("- 10:00 · Fix the widget please", self.month())  # an entry already written keeps its label

    def test_a_session_with_no_prompt_or_title_is_labelled_with_its_dashboard_title(self):
        """Rules: R-LOG-17"""
        cc = self.put(prompt="")
        self.oc_world([self.oc_session("ses_untitled0000", title="")])
        self.sb.start_tracker()
        oc = "oc-ses_untitled0000"
        self.until(lambda: os.path.isdir(self.sdir(oc)), "the OpenCode session to be seen")
        self.log_lines(cc, ("2026-03-03T10:00:00", "one"))
        self.log_lines(oc, ("2026-03-03T10:01:00", "two"))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Claude Code session in widgets: one\n"
                          "- 10:01 · (untitled session): two\n")

    def test_the_final_entry_is_written_at_the_clock_among_the_days_entries_and_its_text_has_no_label_when_nothing_was_logged(self):
        """Rules: R-LOG-19, R-LOG-06, R-LOG-09"""
        self.seed("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 09:00 · hand: before\n- 11:00 · hand: after\n")
        key = self.put()
        self.sb.start_tracker()
        self.assertEqual(self.post(key, "done"), (200, {"ok": True}))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 09:00 · hand: before\n"
                          "- 10:00 · Finished: Fix the widget\n- 11:00 · hand: after\n")

    def test_the_final_entry_belongs_to_the_clocks_day_and_month_in_local_time(self):
        """Rules: R-LOG-19, R-LOG-15"""
        self.sb.tz = "America/New_York"
        self.sb.set_now(utc(2026, 4, 1, 2, 30))  # 22:30 on 31 March in New York
        key = self.put()
        self.sb.start_tracker()
        self.assertEqual(self.post(key, "done"), (200, {"ok": True}))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-31 (Tue)\n- 22:30 · Finished: Fix the widget\n")
        self.assertIsNone(self.month("2026-04"))

    def test_a_session_that_becomes_done_again_gets_another_final_entry(self):
        """Rules: R-LOG-16"""
        key = self.put()
        self.sb.start_tracker()
        self.assertEqual(self.post(key, "done"), (200, {"ok": True}))
        self.until(lambda: self.tracker_json(key).get("lifecycle") == "done", "done")
        self.edit(key, state="waiting", kind="turn-ended", since=self.sb.now + 1, updated=self.sb.now + 1)
        self.until(lambda: self.tracker_json(key).get("last_state") == "waiting", "a poll that saw it waiting")
        self.edit(key, state="running", kind=None, since=self.sb.now + 2, updated=self.sb.now + 2)
        self.until(lambda: self.tracker_json(key).get("lifecycle") == "active", "active again")
        self.assertEqual(self.post(key, "done"), (200, {"ok": True}))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 10:00 · Finished: Fix the widget\n"
                          "- 10:00 · Finished: Fix the widget\n")

    def test_the_final_entry_names_the_first_sentence_of_the_record_cut_to_160_characters(self):
        """Rules: R-LOG-20, R-LOG-19"""
        bodies = [("Shipped the fix.  Then more.", "Shipped the fix."),
                  ("Shipped it!\nThen more.", "Shipped it!"),
                  ("Did it work? Yes.", "Did it work?"),
                  ("Bumped v1.2 to v1.3 today", "Bumped v1.2 to v1.3 today"),
                  ("No punctuation at the end", "No punctuation at the end"),
                  ("a" * 160 + ". More.", "a" * 159 + "…"),   # the sentence is 161 characters with its full stop
                  ("b" * 159 + ". More.", "b" * 159 + "."),
                  ("c" * 200, "c" * 159 + "…"),
                  ("d" * 157 + " e. More.", "d" * 157 + " e."),
                  ('He said "stop." Then go on', 'He said "stop." Then go on'),   # the full stop is followed by a quote
                  ("Fixed (see A.) B C. D", "Fixed (see A.) B C."),
                  ("Why?!  Because.", "Why?!")]
        keys = []
        for n, (body, _) in enumerate(bodies):
            keys.append(self.put(sid(n), prompt="Task %d" % n))
            self.write(keys[-1], "record.md", "---\nweight: normal\noutcome: shipped\n---\n" + body + "\n")
        self.sb.start_tracker()
        self.until(lambda: all(self.tracker_json(k).get("record_path") for k in keys), "every record published")
        for k in keys:
            self.assertEqual(self.post(k, "done"), (200, {"ok": True}))
        self.until(lambda: (self.month() or "").count("Finished.") == len(bodies), "every final entry")
        lines = self.month().splitlines()
        for n, (_, lead) in enumerate(bodies):
            rel = self.tracker_json(keys[n])["record_path"]
            self.assertIn("- 10:00 · Task %d: Finished. %s (record: %s)" % (n, lead, rel), lines)

    def test_the_final_entry_takes_its_lead_from_the_published_copy_as_it_is_then(self):
        """Rules: R-LOG-21, R-LOG-19"""
        k1, k2 = self.put(sid(1), prompt="Task one"), self.put(sid(2), prompt="Task two")
        for k in (k1, k2):
            self.write(k, "record.md", "---\nweight: normal\noutcome: shipped\n---\nThe agent's own words. More.\n")
        self.write(k2, "summary.txt", "Summary of\n  task   two.\n")
        self.sb.start_tracker()
        self.until(lambda: all(self.tracker_json(k).get("record_path") for k in (k1, k2)), "both records published")
        rel1, rel2 = (self.tracker_json(k)["record_path"] for k in (k1, k2))
        with open(os.path.join(self.sb.worklog, rel1), "w", encoding="utf-8") as f:
            f.write("---\ntitle: Task one\n---\n\nEdited by hand. Really.\n")
        with open(os.path.join(self.sb.worklog, rel2), "w", encoding="utf-8") as f:
            f.write("---\ntitle: Task two\n---\n\n")  # nothing left to quote
        for k in (k1, k2):
            self.assertEqual(self.post(k, "done"), (200, {"ok": True}))
        self.until(lambda: (self.month() or "").count("Finished") == 2, "both final entries")
        lines = self.month().splitlines()
        self.assertIn("- 10:00 · Task one: Finished. Edited by hand. (record: %s)" % rel1, lines)
        self.assertIn("- 10:00 · Task two: Finished. Summary of task two.", lines)


# ---------------------------------------------------------------------------------------------------------------------
# The "Pick up here" block


BRIEFING = "- **Mailer:**   Merge #113.\n- **Waiting on others:** Nothing.\n"


class PickUpHere(LogCase):
    def briefing_world(self, now, seed=None):
        self.sb.set_now(now)
        self.sb.write_config({"briefing": True})
        self.sb.answer("claude", ["-p"], stdout=BRIEFING)
        if seed is not None:
            for name, text in seed.items():
                self.seed(text, name)

    def block_written(self, name="2026-03"):
        return self.until(lambda: "### Pick up here" in (self.month(name) or ""), "the Pick up here block")

    def test_the_block_sits_under_the_days_heading_above_its_entries_and_later_entries_go_below_it_in_time_order(self):
        """Rules: R-LOG-22, R-LOG-23, R-LOG-26"""
        self.briefing_world(utc(2026, 3, 4, 10, 0), {"2026-03": SAMPLE_MONTH})
        key = self.put()
        self.sb.start_tracker()
        self.block_written()
        expected = SAMPLE_MONTH.replace(
            "## 2026-03-04 (Wed)\n",
            "## 2026-03-04 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
            "- **Waiting on others:** Nothing.\n\n")
        self.expect_month(expected)
        self.log_lines(key, ("2026-03-04T08:00:00", "Early note"), ("2026-03-04T10:30:00", "Later note"))
        self.expect_month(expected.replace(
            "- 09:00 · Fix the widget: Wrote the docs\n",
            "- 08:00 · Fix the widget: Early note\n- 09:00 · Fix the widget: Wrote the docs\n"
            "- 10:30 · Fix the widget: Later note\n"))

    def test_the_block_makes_its_day_heading_in_date_order_and_a_new_month_its_own_file(self):
        """Rules: R-LOG-24, R-LOG-02"""
        self.briefing_world(utc(2026, 3, 4, 10, 0), {
            "2026-03": "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                       "## 2026-03-06 (Fri)\n- 09:00 · Widgets: Later\n"})
        self.sb.start_tracker()
        self.block_written()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                          "## 2026-03-04 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
                          "- **Waiting on others:** Nothing.\n\n"
                          "## 2026-03-06 (Fri)\n- 09:00 · Widgets: Later\n")

    def test_a_blank_line_that_already_follows_the_heading_is_not_doubled(self):
        """Rules: R-LOG-22"""
        self.briefing_world(utc(2026, 3, 4, 10, 0), {
            "2026-03": "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                       "## 2026-03-04 (Wed)\n\n- 09:00 · Widgets: Early\n"})
        self.sb.start_tracker()
        self.block_written()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                          "## 2026-03-04 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
                          "- **Waiting on others:** Nothing.\n\n- 09:00 · Widgets: Early\n")

    def test_the_first_entry_after_a_block_that_has_no_entries_below_it_follows_a_blank_line(self):
        """Rules: R-LOG-22, R-LOG-26"""
        self.briefing_world(utc(2026, 3, 4, 10, 0), {
            "2026-03": "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                       "## 2026-03-04 (Wed)\n"})
        key = self.put()
        self.sb.start_tracker()
        self.block_written()
        block = ("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                 "## 2026-03-04 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
                 "- **Waiting on others:** Nothing.\n")
        self.expect_month(block)
        self.log_lines(key, ("2026-03-04T03:00:00", "Before the block's time"))
        self.expect_month(block + "\n- 03:00 · Fix the widget: Before the block's time\n")

    def test_an_entry_for_a_blocked_day_that_is_followed_by_the_next_days_heading_keeps_a_blank_line_on_both_sides(self):
        """Rules: R-LOG-26, R-LOG-11"""
        self.briefing_world(utc(2026, 3, 4, 10, 0), {
            "2026-03": "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                       "## 2026-03-04 (Wed)\n\n## 2026-03-06 (Fri)\n- 09:00 · Widgets: Later\n"})
        key = self.put()
        self.sb.start_tracker()
        self.block_written()
        self.log_lines(key, ("2026-03-04T11:00:00", "Late add"))
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                          "## 2026-03-04 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
                          "- **Waiting on others:** Nothing.\n\n- 11:00 · Fix the widget: Late add\n\n"
                          "## 2026-03-06 (Fri)\n- 09:00 · Widgets: Later\n")

    def test_a_block_on_the_first_day_of_a_month_starts_that_months_file(self):
        """Rules: R-LOG-24"""
        self.briefing_world(utc(2026, 4, 1, 10, 0), {
            "2026-03": "# Work log: March 2026\n\n## 2026-03-31 (Tue)\n- 15:00 · Widgets: Opened PR 12\n"})
        self.sb.start_tracker()
        self.block_written("2026-04")
        self.expect_month("# Work log: April 2026\n\n## 2026-04-01 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
                          "- **Waiting on others:** Nothing.\n", "2026-04")
        self.assertEqual(self.month("2026-03"),
                         "# Work log: March 2026\n\n## 2026-03-31 (Tue)\n- 15:00 · Widgets: Opened PR 12\n")

    def test_the_time_in_the_heading_is_local_time(self):
        """Rules: R-LOG-23, R-LOG-15"""
        self.sb.tz = "America/New_York"
        self.briefing_world(utc(2026, 3, 4, 14, 41), {  # 09:41 in New York
            "2026-03": "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n"})
        self.sb.start_tracker()
        self.block_written()
        self.assertIn("## 2026-03-04 (Wed)\n### Pick up here (09:41)\n- **Mailer:** Merge #113.\n", self.month())

    def test_a_second_block_for_a_day_that_has_one_is_never_written(self):
        """Rules: R-LOG-25"""
        self.briefing_world(utc(2026, 3, 4, 10, 0), {"2026-03": SAMPLE_MONTH})
        self.sb.start_tracker()
        self.block_written()
        first = self.month()
        self.sb.stop_tracker()
        os.unlink(os.path.join(self.sb.state, "briefing.json"))  # the tracker forgets it wrote one today
        self.sb.reset_answers("claude")
        self.sb.answer("claude", ["-p"], stdout="- **Other:** a different briefing.\n")
        self.sb.start_tracker()
        self.until(lambda: read_json(os.path.join(self.sb.state, "briefing.json"), {}).get("lines") ==
                   ["- **Other:** a different briefing."], "the second run to finish")
        self.assertEqual(len(self.sb.calls("claude")), 2)
        self.sb.wait_polls(2)
        self.assertEqual(self.month(), first)


    def test_a_blank_line_between_the_heading_and_an_existing_block_hides_it_and_a_second_block_is_added(self):
        """Rules: R-LOG-25
        Quirk: R-LOG-25"""
        old = "### Pick up here (09:00)\n- **Old:** plan.\n"
        self.briefing_world(utc(2026, 3, 4, 10, 0), {
            "2026-03": "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                       "## 2026-03-04 (Wed)\n\n" + old})
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 15:00 · Widgets: Opened PR 12\n\n"
                          "## 2026-03-04 (Wed)\n### Pick up here (10:00)\n- **Mailer:** Merge #113.\n"
                          "- **Waiting on others:** Nothing.\n\n" + old)

    def test_a_block_is_recognised_by_the_start_of_its_heading_whatever_follows_it(self):
        """Rules: R-LOG-25"""
        seeded = "# Work log: March 2026\n\n## 2026-03-04 (Wed)\n### Pick up hereafter, by hand\n- 09:00 · hand: a\n"
        self.briefing_world(utc(2026, 3, 4, 10, 0), {"2026-03": seeded})
        self.sb.start_tracker()
        self.until(lambda: read_json(os.path.join(self.sb.state, "briefing.json"), {}).get("lines"), "the run to finish")
        self.sb.wait_polls(2)
        self.assertEqual(self.month(), seeded)

    def test_a_block_runs_to_the_last_bullet_that_is_not_a_timed_one_and_entries_go_below_it(self):
        """Rules: R-LOG-22, R-LOG-26"""
        self.seed("# Work log: March 2026\n\n## 2026-03-04 (Wed)\n### Pick up here (09:00)\n- **A:** x\n- plain bullet by hand\n"
                  "A note line\n- 07:00 · hand: timed\n")
        key = self.put()
        self.log_lines(key, ("2026-03-04T11:00:00", "Later"))
        self.sb.start_tracker()
        self.expect_month("# Work log: March 2026\n\n## 2026-03-04 (Wed)\n### Pick up here (09:00)\n- **A:** x\n"
                          "- plain bullet by hand\nA note line\n- 07:00 · hand: timed\n- 11:00 · Fix the widget: Later\n")
        self.seed("# Work log: March 2026\n\n## 2026-03-05 (Thu)\n### Pick up here (09:00)\n- **A:** x\n- plain bullet by hand\n"
                  "A note line\n", "2026-03")
        self.log_lines(key, ("2026-03-05T11:00:00", "Next day"), append=True)
        self.expect_month("# Work log: March 2026\n\n## 2026-03-05 (Thu)\n### Pick up here (09:00)\n- **A:** x\n"
                          "- plain bullet by hand\n\n- 11:00 · Fix the widget: Next day\nA note line\n")


# ---------------------------------------------------------------------------------------------------------------------
# Published records


class Records(LogCase):
    def publish(self, key, text=RECORD):
        r = self.sb.run("bin/agent-state", "record", key, text)
        self.assertEqual(r.returncode, 0, r.stderr)

    def rel(self, key):
        return self.until(lambda: self.tracker_json(key).get("record_path"), "the record to be published")

    def test_a_record_is_published_under_records_with_the_date_a_slug_of_the_title_and_the_session_id(self):
        """Rules: R-LOG-27, R-LOG-32, R-LOG-33"""
        key = self.put(prompt="  Fix   the widget: ECHO-123 / Café #9!  ")
        self.publish(key, "---\r\nweight: 'major'\r\noutcome: shipped\r\ntickets: ['ECHO-1', \"ECHO-22\"]\r\n"
                          "repos: [testorg/widgets]\r\nprs: [ #12 , 13 ]\r\nextra: yes\r\nno colon here\r\nweight: normal\r\n"
                          "---\r\n\r\n  Shipped the fix!  Then more.\r\n")
        self.sb.start_tracker()
        rel = self.rel(key)
        self.assertEqual(rel, "records/2026-03/2026-03-03-fix-the-widget-echo-123-caf-9-0b9c1f3e.md")
        self.assertEqual(read_text(os.path.join(self.sb.worklog, rel)), (
            "---\ntitle: Fix the widget: ECHO-123 / Café #9!\nsession: " + key + "\nstarted: 2026-03-03\n"
            "updated: 2026-03-03 10:00\nweight: normal\noutcome: shipped\ntickets: [ECHO-1, ECHO-22]\n"
            "repos: [testorg/widgets]\nprs: [#12, 13]\n---\n\nShipped the fix!  Then more.\n"))

    def test_the_published_file_and_its_folders_are_private_to_the_owner_where_it_matters(self):
        """Rules: R-LOG-35"""
        key = self.put()
        self.publish(key)
        self.sb.start_tracker()
        rel = self.rel(key)
        path = os.path.join(self.sb.worklog, rel)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertTrue(os.path.isdir(os.path.join(self.sb.worklog, "records", "2026-03")))
        self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)])  # no temporary file is left behind

    def test_the_slug_is_the_title_in_lower_case_words_joined_by_hyphens_cut_to_50_characters(self):
        """Rules: R-LOG-28"""
        cases = [("ECHO-9172: merge #109, rebase #110!", "echo-9172-merge-109-rebase-110"),
                 ("???", "session"), ("Café  Résumé", "caf-r-sum"), ("Fix_The WIDGET", "fix-the-widget"),
                 ("a" * 49 + " " + "b" * 10, "a" * 49),  # the cut leaves a hyphen at the end, which goes too
                 ("\u212aelvin \u0130stanbul", "kelvin-i-stanbul")]  # lower-casing comes first: Kelvin sign is k, \u0130 is i + a mark
        keys = []
        for n, (title, _) in enumerate(cases):
            keys.append(self.put(sid(n), prompt=title))
            self.publish(keys[-1])
        long_title = "x" * 30 + " " + "y" * 49  # 80 characters: set by the agent, not taken from the prompt
        keys.append(self.put(sid(9), prompt="Task nine"))
        self.sb.run("bin/agent-state", "title", keys[-1], long_title)
        self.publish(keys[-1])
        self.sb.start_tracker()
        self.until(lambda: all(self.tracker_json(k).get("record_path") for k in keys), "every record published")
        want = ["records/2026-03/2026-03-03-%s-%08d.md" % (slug, n) for n, (_, slug) in enumerate(cases)]
        want.append("records/2026-03/2026-03-03-%s-00000009.md" % ("x" * 30 + "-" + "y" * 19))
        self.assertEqual([self.tracker_json(k)["record_path"] for k in keys], want)
        self.assertEqual(self.published(), sorted(want))

    def test_the_short_id_of_a_claude_code_session_is_its_first_eight_letters_and_digits(self):
        """Rules: R-LOG-29"""
        cases = [("0b9c1f3e-1111-2222", "0b9c1f3e"), ("ab_cd-ef12-3456", "abcdef12"), ("ses_abc12345xyz", "abc12345"),
                 ("ab", "ab"), ("_-_", "session")]
        keys = [self.put(s, prompt="Task") for s, _ in cases]
        for k in keys:
            self.publish(k)
        self.sb.start_tracker()
        self.until(lambda: all(self.tracker_json(k).get("record_path") for k in keys), "every record published")
        self.assertEqual([self.tracker_json(k)["record_path"] for k in keys],
                         ["records/2026-03/2026-03-03-task-%s.md" % short for _, short in cases])

    def test_the_short_id_of_an_opencode_session_is_its_last_eight_letters_and_digits(self):
        """Rules: R-LOG-29"""
        a, b = "ses_e33427390ffeIhZQsoxYkxm2Z3", "ses_e33427390ffeZZZZZZZZZZZZZZ"
        self.oc_world([self.oc_session(a), self.oc_session(b)])
        self.sb.start_tracker()
        self.until(lambda: all(os.path.isdir(self.sdir("oc-" + s)) for s in (a, b)), "both sessions seen")
        for s in (a, b):
            self.write("oc-" + s, "record.md", RECORD)
        self.until(lambda: len(self.published()) == 2, "both records published")
        self.assertEqual(self.published(), ["records/2026-03/2026-03-03-oc-task-ZZZZZZZZ.md",
                                            "records/2026-03/2026-03-03-oc-task-xYkxm2Z3.md"])

    def test_the_date_in_the_path_and_the_dates_in_the_file_are_local_dates(self):
        """Rules: R-LOG-15, R-LOG-27, R-LOG-32"""
        self.sb.tz = "America/New_York"
        self.sb.set_now(utc(2026, 4, 1, 2, 30))  # 22:30 on 31 March in New York
        key = self.put()
        self.publish(key)
        self.sb.start_tracker()
        rel = self.rel(key)
        self.assertEqual(rel, "records/2026-03/2026-03-31-fix-the-widget-0b9c1f3e.md")
        self.assertIn("\nstarted: 2026-03-31\nupdated: 2026-03-31 22:30\n", read_text(os.path.join(self.sb.worklog, rel)))

    def test_a_changed_record_is_written_to_the_same_file_whatever_the_month_or_the_title_now_is(self):
        """Rules: R-LOG-30, R-LOG-32"""
        key = self.put()
        self.publish(key)
        self.sb.start_tracker()
        rel = self.rel(key)
        copy = os.path.join(self.sb.worklog, rel)
        self.assertIn("title: Fix the widget\n", read_text(copy))
        self.sb.run("bin/agent-state", "title", key, "New name")
        self.move(DEFAULT_NOW + 40 * 86400 + 1800)  # 12 April 2026, 10:30
        self.publish(key, RECORD.replace("outcome: shipped", "outcome: partial").replace("Shipped the fix.", "Second try."))
        path = os.path.join(self.sdir(key), "record.md")
        later = os.stat(path).st_mtime + 10
        os.utime(path, (later, later))
        self.until(lambda: "Second try." in read_text(copy), "the second version")
        self.assertEqual(read_text(copy), (
            "---\ntitle: New name\nsession: " + key + "\nstarted: 2026-03-03\nupdated: 2026-04-12 10:30\nweight: normal\n"
            "outcome: partial\ntickets: [ECHO-123]\nrepos: [testorg/widgets]\nprs: [12]\n---\n\nSecond try. Then more.\n"))
        self.assertEqual(self.tracker_json(key)["record_path"], rel)
        self.assertEqual(self.published(), [rel])

    def test_two_sessions_that_would_share_a_published_path_share_the_file_and_the_later_one_wins(self):
        """Rules: R-LOG-56
        Quirk: R-LOG-56"""
        a = self.put("0b9c1f3e-aaaa-0000", prompt="Same title")
        b = self.put("0b9c1f3e-bbbb-0000", prompt="Same title")
        self.publish(a, RECORD.replace("Shipped the fix.", "From session A."))
        self.sb.start_tracker()
        rel = self.rel(a)
        self.publish(b, RECORD.replace("Shipped the fix.", "From session B."))
        self.until(lambda: self.tracker_json(b).get("record_path"), "the second record to be published")
        self.assertEqual(self.tracker_json(b)["record_path"], rel)
        self.assertEqual(self.published(), [rel])
        copy = read_text(os.path.join(self.sb.worklog, rel))
        self.assertIn("session: " + b + "\n", copy)
        self.assertIn("From session B.", copy)
        self.assertEqual(self.post(a, "done"), (200, {"ok": True}))
        self.until(lambda: "Finished." in (self.month() or ""), "the final entry")
        self.assertIn("- 10:00 · Same title: Finished. From session B. (record: %s)" % rel, self.month())

    def test_a_stored_path_is_kept_unless_it_is_absolute_or_leaves_the_work_log_directory(self):
        """Rules: R-LOG-31"""
        key = self.put()
        self.publish(key)
        self.sb.start_tracker()
        rel = self.rel(key)
        self.sb.stop_tracker()
        outside = os.path.join(self.sb.root, "escape.md")
        for stored, expect_rel, expect_file in (
                ("../escape.md", rel, os.path.join(self.sb.worklog, rel)),
                (outside, rel, os.path.join(self.sb.worklog, rel)),
                ("records/..", rel, os.path.join(self.sb.worklog, rel)),
                ("records/../inside.md", "records/../inside.md", os.path.join(self.sb.worklog, "inside.md"))):
            with self.subTest(stored=stored):
                t = self.tracker_json(key)
                t.update(record_path=stored, record_mtime=0.0)  # as if the record had changed since
                write_atomic(os.path.join(self.sdir(key), "tracker.json"), json.dumps(t))
                if os.path.exists(expect_file):
                    os.unlink(expect_file)
                self.sb.start_tracker()
                self.until(lambda: os.path.exists(expect_file), "the record to be written")
                self.until(lambda: self.tracker_json(key)["record_path"] == expect_rel, "the path to be saved")
                self.sb.stop_tracker()
        self.assertFalse(os.path.exists(outside))
        self.assertFalse(os.path.exists(os.path.join(self.sb.root, "inside.md")))

    def test_a_hand_written_record_is_published_with_only_the_keys_that_have_the_right_shape(self):
        """Rules: R-LOG-34"""
        k1 = self.put(sid(1), prompt="Task one")
        k2 = self.put(sid(2), prompt="Task two")
        self.write(k1, "record.md", "---\nweight: [major]\noutcome:\ntickets: ECHO-123\nrepos: []\nnote: kept out\n---\nBody one.\n")
        self.write(k2, "record.md", "Plain text with no frontmatter.\nSecond line.\n")
        self.sb.start_tracker()
        rel1, rel2 = self.rel(k1), self.rel(k2)
        self.assertEqual(read_text(os.path.join(self.sb.worklog, rel1)),
                         "---\ntitle: Task one\nsession: %s\nstarted: 2026-03-03\nupdated: 2026-03-03 10:00\n"
                         "outcome: \nrepos: []\n---\n\nBody one.\n" % k1)
        self.assertEqual(read_text(os.path.join(self.sb.worklog, rel2)),
                         "---\ntitle: Task two\nsession: %s\nstarted: 2026-03-03\nupdated: 2026-03-03 10:00\n---\n\n"
                         "Plain text with no frontmatter.\nSecond line.\n" % k2)

    def test_list_items_keep_a_quoted_empty_item_and_inner_spaces_and_drop_items_that_are_blank_before_unquoting(self):
        """Rules: R-LOG-33"""
        key = self.put()
        self.write(key, "record.md", "---\ntickets: ['', a, \"\", b, , ' ']\nrepos: [' x ']\nprs: []\n---\nBody.\n")
        self.sb.start_tracker()
        rel = self.rel(key)
        self.assertEqual(read_text(os.path.join(self.sb.worklog, rel)),
                         "---\ntitle: Fix the widget\nsession: %s\nstarted: 2026-03-03\nupdated: 2026-03-03 10:00\n"
                         "tickets: [, a, , b,  ]\nrepos: [ x ]\nprs: []\n---\n\nBody.\n" % key)

    def test_frontmatter_must_open_with_a_bare_marker_line_and_ends_at_the_first_closing_marker_line(self):
        """Rules: R-LOG-33, R-LOG-34"""
        cases = [("---\n---\nbody\n", "", "---\n---\nbody"),                       # nothing between the markers: not frontmatter
                 ("--- \nweight: normal\n---\nbody\n", "", "--- \nweight: normal\n---\nbody"),
                 ("---\nweight: normal\n---bar\nbody\n", "weight: normal\n", "bar\nbody"),
                 ("\n\n  ---\nweight: normal\n---\nbody\n", "weight: normal\n", "body")]
        keys = []
        for n, (text, _, _) in enumerate(cases):
            keys.append(self.put(sid(n), prompt="Task %d" % n))
            self.write(keys[-1], "record.md", text)
        self.sb.start_tracker()
        for n, (_, meta, body) in enumerate(cases):
            with self.subTest(case=n):
                rel = self.rel(keys[n])
                self.assertEqual(read_text(os.path.join(self.sb.worklog, rel)),
                                 "---\ntitle: Task %d\nsession: %s\nstarted: 2026-03-03\nupdated: 2026-03-03 10:00\n%s---\n\n%s\n"
                                 % (n, keys[n], meta, body))

    def test_line_ends_in_a_record_all_become_line_feeds_in_the_published_copy(self):
        """Rules: R-LOG-33"""
        key = self.put()
        os.makedirs(self.sdir(key), exist_ok=True)
        with open(os.path.join(self.sdir(key), "record.md"), "wb") as f:
            f.write(b"---\r\nweight: normal\r\n---\r\nR\rS\r\nT\r\n")
        self.sb.start_tracker()
        rel = self.rel(key)
        with open(os.path.join(self.sb.worklog, rel), "rb") as f:
            self.assertTrue(f.read().endswith(b"---\n\nR\nS\nT\n"))

    def test_a_stored_path_through_dot_dot_leaves_an_empty_records_folder_and_is_quoted_as_it_is_stored(self):
        """Rules: R-LOG-31
        Quirk: R-LOG-31"""
        key = self.put()
        self.publish(key)
        self.sb.start_tracker()
        rel = self.rel(key)
        self.sb.stop_tracker()
        shutil.rmtree(os.path.join(self.sb.worklog, "records"))
        t = self.tracker_json(key)
        t.update(record_path="records/../inside.md", record_mtime=0.0)
        write_atomic(os.path.join(self.sdir(key), "tracker.json"), json.dumps(t))
        self.sb.start_tracker()
        self.until(lambda: os.path.exists(os.path.join(self.sb.worklog, "inside.md")), "the record to be written")
        self.assertEqual(os.listdir(os.path.join(self.sb.worklog, "records")), [])  # made on the way, and left empty
        self.assertEqual(self.post(key, "done"), (200, {"ok": True}))
        self.until(lambda: "Finished." in (self.month() or ""), "the final entry")
        self.assertIn("(record: records/../inside.md)", self.month())
        self.assertNotEqual(rel, "records/../inside.md")

    def test_a_publication_that_cannot_be_written_is_logged_and_tried_again_at_every_poll(self):
        """Rules: R-LOG-36"""
        write_atomic(os.path.join(self.sb.worklog, "records"), "in the way\n")  # a file where the folder should be
        key = self.put()
        self.publish(key)
        self.sb.start_tracker()
        self.logged("record sync failed for %s: " % key)
        self.assertEqual(self.tracker_json(key)["record_path"], "")
        os.unlink(os.path.join(self.sb.worklog, "records"))
        rel = self.rel(key)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.worklog, rel)))


# ---------------------------------------------------------------------------------------------------------------------
# The monthly digest reminder


class DigestDue(LogCase):
    def setUp(self):
        super().setUp()
        self.sb.write_config({"digest_reminder": True})

    def test_pending_months_are_past_months_with_a_log_file_and_no_digest_oldest_first(self):
        """Rules: R-LOG-37, R-LOG-38"""
        self.months("2026-02", "2025-12", "2026-01", "2026-03", "2026-04")  # this month and a future one are not pending
        for name in ("2026-02.md.bak", "2026-2.md", "notes.md", "2026-02.txt", "2025-annual.md"):
            write_atomic(os.path.join(self.sb.worklog, name), "# not a month file\n")
        os.makedirs(os.path.join(self.sb.worklog, "records", "2025-12"))
        os.makedirs(os.path.join(self.sb.worklog, "digests"))
        write_atomic(os.path.join(self.sb.worklog, "digests", "2026-01.md"), "")  # an empty digest counts
        write_atomic(os.path.join(self.sb.worklog, "digests", "2025-annual.md"), "# Year in review\n")
        self.sb.start_tracker()
        command = os.path.join(IMPL, "bin", "worklog-digest")
        self.assertEqual(self.digest_rows(), [
            {"month": "2025-12", "label": "December 2025", "command": command + " 2025-12"},
            {"month": "2026-02", "label": "February 2026", "command": command + " 2026-02"}])

    def test_the_digest_member_is_empty_with_no_work_log_directory_or_nothing_pending(self):
        """Rules: R-LOG-37"""
        shutil.rmtree(self.sb.worklog)
        self.sb.start_tracker()
        self.assertEqual(self.digest_rows(), [])
        self.months("2026-03")
        self.sb.wait_polls(2)
        self.assertEqual(self.digest_rows(), [])
        self.assertEqual(self.count_after(), 0)

    def reminder_for(self, app, env=None):
        """Start the tracker from `app` with a fresh reminder state; return (the row's command, the notice) once sent."""
        self.sb.reset_calls("osascript")
        state = os.path.join(self.sb.state, "digest.json")
        if os.path.exists(state):
            os.unlink(state)
        p = self.start_tracker_from(app, env)
        try:
            self.until(lambda: self.notices(), "the reminder")
            return self.digest_rows()[0]["command"], self.notices()
        finally:
            p.terminate()
            p.wait(10)

    def test_the_command_shows_the_path_of_the_script_with_a_home_prefix_written_as_a_tilde(self):
        """Rules: R-LOG-39"""
        self.months("2026-02")
        under_home = self.app_copy(os.path.join(self.sb.home, ".agent-tracker", "app"))
        beside_home = self.app_copy(os.path.join(self.sb.root, "home-app"))  # shares the text of HOME, not its folder
        for app, shown in ((under_home, "~/.agent-tracker/app/bin/worklog-digest"),
                           (beside_home, os.path.join(beside_home, "bin", "worklog-digest"))):
            with self.subTest(app=app):
                command, notices = self.reminder_for(app)
                self.assertEqual(command, shown + " 2026-02")
                self.assertEqual(notices, [("\U0001F5D3 Monthly digest due · February 2026", "Run: " + shown + " 2026-02")])

    def test_the_command_is_not_quoted_and_a_trailing_slash_on_home_does_not_matter(self):
        """Rules: R-LOG-39"""
        self.months("2026-02")
        spaced = self.app_copy(os.path.join(self.sb.root, "my apps", "tracker"))
        command, _ = self.reminder_for(spaced)
        self.assertEqual(command, os.path.join(spaced, "bin", "worklog-digest") + " 2026-02")  # a path with a space, as it is
        under_home = self.app_copy(os.path.join(self.sb.home, ".agent-tracker", "app"))
        command, _ = self.reminder_for(under_home, {"HOME": self.sb.home + "/"})
        self.assertEqual(command, "~/.agent-tracker/app/bin/worklog-digest 2026-02")

    def test_the_command_names_the_app_by_the_path_the_tracker_was_started_through_without_resolving_links(self):
        """Rules: R-LOG-39"""
        self.months("2026-02")
        real = self.app_copy(os.path.join(self.sb.root, "real-app"))
        link = os.path.join(self.sb.root, "linked-app")
        os.symlink(real, link)
        command, _ = self.reminder_for(link)
        self.assertEqual(command, os.path.join(link, "bin", "worklog-digest") + " 2026-02")

    def test_the_dashboard_page_makes_a_banner_of_the_label_and_command_of_every_pending_month(self):
        """Rules: R-LOG-40"""
        self.months("2026-02")
        self.sb.start_tracker()
        status, page = self.sb.get("/")
        self.assertEqual(status, 200)
        html = page.decode("utf-8")
        # how the page puts the pieces together belongs to the dashboard stage; here it must carry the text and the members
        for piece in ("Monthly digest due for ", ". Run: ", "label", "command"):
            self.assertIn(piece, html)
        self.assertEqual(sorted(self.digest_rows()[0]), ["command", "label", "month"])

    def test_a_month_is_pending_until_its_digest_exists_and_is_pending_again_if_it_goes(self):
        """Rules: R-LOG-41"""
        self.months("2026-01", "2026-02")
        self.sb.start_tracker()
        self.assertEqual([r["month"] for r in self.digest_rows()], ["2026-01", "2026-02"])
        digest = os.path.join(self.sb.worklog, "digests", "2026-01.md")
        os.makedirs(os.path.dirname(digest))
        write_atomic(digest, "# Work digest: January 2026\n")
        self.until(lambda: [r["month"] for r in self.digest_rows()] == ["2026-02"], "January to clear")
        os.unlink(digest)
        self.until(lambda: [r["month"] for r in self.digest_rows()] == ["2026-01", "2026-02"], "January to return")
        os.unlink(os.path.join(self.sb.worklog, "2026-02.md"))
        self.until(lambda: [r["month"] for r in self.digest_rows()] == ["2026-01"], "February to go")
        self.assertEqual(len(self.notices()), 1)  # one reminder for the day, whatever happened since

    def test_a_pending_month_sends_one_reminder_on_each_working_day_from_the_first_poll_in_working_hours(self):
        """Rules: R-LOG-42"""
        self.months("2026-10")
        self.sb.set_now(utc(2026, 11, 1, 10, 0))  # Sunday, the first day of the month
        self.sb.start_tracker()
        self.assertEqual([r["month"] for r in self.digest_rows()], ["2026-10"])  # shown at once, as a banner
        self.assertEqual(self.count_after(), 0)
        for when, sent in ((utc(2026, 11, 2, 8, 59), 0), (utc(2026, 11, 2, 9, 0), 1),   # Monday: the window opens at 09:00
                           (utc(2026, 11, 3, 17, 0), 1),   # Tuesday: no reminder yet that day, and the window has closed
                           (utc(2026, 11, 4, 9, 30), 2),   # Wednesday: the next working day
                           (utc(2026, 11, 7, 10, 0), 2)):  # Saturday
            self.move(when)
            if sent > len(self.notices()):
                self.until(lambda: len(self.notices()) == sent, "reminder %d at %s" % (sent, when))
            self.assertEqual(self.count_after(), sent, when)

    def test_a_holiday_a_listed_day_off_and_the_configured_window_and_days_decide_the_working_day(self):
        """Rules: R-LOG-42"""
        self.months("2026-10")
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-11-12  # a day off\n")
        self.sb.set_now(utc(2026, 11, 10, 8, 0))
        self.sb.start_tracker()
        for when in (utc(2026, 11, 11, 10, 0), utc(2026, 11, 12, 10, 0)):  # Veterans Day; the listed day
            self.move(when)
            self.assertEqual(self.count_after(), 0, when)
        self.move(utc(2026, 11, 13, 10, 0))
        self.until(lambda: len(self.notices()) == 1, "the reminder on Friday")
        self.sb.write_config({"digest_reminder": True, "workday": "13:00-14:00", "workdays": [0, 1, 2, 3, 4, 5, 6]})
        self.move(utc(2026, 11, 14, 12, 59))  # a Saturday, now a working day
        self.assertEqual(self.count_after(), 1)
        self.move(utc(2026, 11, 14, 13, 0))
        self.until(lambda: len(self.notices()) == 2, "the reminder in the configured window")
        self.sb.write_config({"digest_reminder": True, "federal_holidays": False})
        self.move(utc(2026, 11, 26, 10, 0))  # Thanksgiving counts as a working day now
        self.until(lambda: len(self.notices()) == 3, "the reminder on a former holiday")

    def test_the_day_of_the_last_reminder_is_kept_in_digest_json_and_survives_a_restart(self):
        """Rules: R-LOG-43"""
        self.months("2026-02")
        self.sb.start_tracker()
        self.until(lambda: len(self.notices()) == 1, "the reminder")
        path = os.path.join(self.sb.state, "digest.json")
        self.until(lambda: os.path.exists(path), "digest.json")
        self.assertEqual(read_text(path), '{\n  "last_reminded_day": "2026-03-03"\n}\n')
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        os.unlink(path)  # the tracker also remembers in memory
        self.move(DEFAULT_NOW + 1800)
        self.assertEqual(self.count_after(), 1)
        self.sb.stop_tracker()
        self.sb.start_tracker()  # a new process has no memory: with digest.json gone it reminds again
        self.until(lambda: len(self.notices()) == 2, "the reminder after a restart")
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.assertEqual(self.count_after(), 2)  # digest.json now holds the day

    def test_a_digest_json_that_is_unreadable_old_or_dated_in_the_future_does_not_stop_todays_reminder(self):
        """Rules: R-LOG-44"""
        self.months("2026-02")
        sent = 0
        for text in ("not json", "[]", '{"last_reminded_day": "2026-03-02"}', '{"last_reminded_day": "2099-01-01"}',
                     '{"last_reminded_day": 5}'):
            with self.subTest(digest_json=text):
                write_atomic(os.path.join(self.sb.state, "digest.json"), text)
                self.sb.start_tracker()
                sent += 1
                self.until(lambda: len(self.notices()) == sent, "the reminder")
                self.until(lambda: read_json(os.path.join(self.sb.state, "digest.json"), {}) ==
                           {"last_reminded_day": "2026-03-03"}, "digest.json to be rewritten")
                self.sb.stop_tracker()

    def test_a_digest_json_that_cannot_be_written_is_logged_and_the_reminder_is_still_sent_once(self):
        """Rules: R-LOG-44"""
        self.months("2026-02")
        os.makedirs(os.path.join(self.sb.state, "digest.json"))  # a folder where the file should be
        self.sb.start_tracker()
        self.until(lambda: len(self.notices()) == 1, "the reminder")
        self.logged("digest reminder state write failed: ")
        self.move(DEFAULT_NOW + 1800)
        self.assertEqual(self.count_after(), 1)

    def test_the_current_month_and_the_working_window_are_judged_in_local_time(self):
        """Rules: R-LOG-45"""
        self.sb.tz = "America/New_York"
        self.months("2026-02")
        self.sb.set_now(utc(2026, 3, 1, 3, 0))  # 22:00 on 28 February in New York: February is still this month
        self.sb.start_tracker()
        self.assertEqual(self.digest_rows(), [])
        self.move(utc(2026, 3, 1, 6, 0))  # 01:00 on 1 March
        self.until(lambda: [r["month"] for r in self.digest_rows()] == ["2026-02"], "February to be pending")
        self.move(utc(2026, 3, 2, 13, 59))  # Monday 08:59 in New York
        self.assertEqual(self.count_after(), 0)
        self.move(utc(2026, 3, 2, 14, 0))  # 09:00
        self.until(lambda: len(self.notices()) == 1, "the reminder at 09:00 local time")

    def test_a_log_file_named_for_a_month_that_does_not_exist_breaks_the_digest_member_and_a_lone_reminder(self):
        """Rules: R-LOG-46
        Quirk: R-LOG-46"""
        self.months("2025-13")
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        status, body = self.sb.get("/api/state")
        self.assertEqual(status, 500)
        self.assertTrue(json.loads(body)["error"].startswith("snapshot failed: "), body)
        self.logged("digest reminder check failed: ValueError(")
        self.assertEqual(self.count_after(), 0)  # the title of a lone reminder names the month
        self.months("2026-02")  # with several pending months the title only counts them
        self.until(lambda: self.notices(), "the reminder")
        self.assertEqual(self.notices()[0][0], "\U0001F5D3 2 monthly digests due")
        self.assertEqual(self.sb.get("/api/state")[0], 500)
        os.unlink(os.path.join(self.sb.worklog, "2025-13.md"))  # the member recovers once the file is gone
        self.until(lambda: self.sb.get("/api/state")[0] == 200, "the snapshot to work again")
        self.assertEqual([r["month"] for r in self.digest_rows()], ["2026-02"])

    def test_the_failed_reminder_check_is_logged_only_at_polls_inside_a_working_days_window(self):
        """Rules: R-LOG-46"""
        self.months("2025-13")
        self.sb.set_now(utc(2026, 3, 3, 8, 0))  # a Tuesday, before the window opens
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.sb.get("/api/state")[0], 500)  # the snapshot is broken all the same
        self.assertNotIn("digest reminder check failed", self.sb.tracker_log())
        self.sb.set_now(utc(2026, 3, 3, 9, 0))  # not `move`: that waits on /api/state, which is broken here
        self.logged("digest reminder check failed: ValueError(")

    def test_a_folder_named_like_a_month_file_is_pending_and_a_name_with_other_digits_is_not(self):
        """Rules: R-LOG-37"""
        os.makedirs(os.path.join(self.sb.worklog, "2026-01.md"))
        write_atomic(os.path.join(self.sb.worklog, "\u0662\u0660\u0662\u0666-\u0660\u0662.md"), "# Arabic-Indic digits\n")
        self.months("2025-12")
        self.sb.start_tracker()
        self.assertEqual([r["month"] for r in self.digest_rows()], ["2025-12", "2026-01"])
        self.sb.wait_polls(2)
        self.assertEqual([r["month"] for r in self.digest_rows()], ["2025-12", "2026-01"])

    def test_the_tracker_never_writes_a_digest_or_starts_the_digest_session(self):
        """Rules: R-LOG-47"""
        self.months("2026-01", "2026-02")
        self.sb.start_tracker()
        self.until(lambda: self.notices(), "the reminder")
        self.sb.wait_polls(3)
        self.assertEqual(sorted(os.listdir(self.sb.worklog)), ["2026-01.md", "2026-02.md"])
        self.assertEqual(self.sb.calls("claude"), [])


# ---------------------------------------------------------------------------------------------------------------------
# bin/worklog-digest


class DigestCommand(LogCase):
    def setUp(self):
        super().setUp()
        self.sb.answer("claude", [], stdout="session output\n", stderr="session notes\n", code=0)

    def run_digest(self, *args, **kw):
        return self.sb.run_sh("bin/worklog-digest", *args, **kw)

    def argv(self):
        calls = self.sb.calls("claude")
        self.assertEqual(len(calls), 1, calls)
        return calls[0]["argv"]

    def test_a_month_starts_one_claude_session_with_the_digest_prompt_for_it(self):
        """Rules: R-LOG-48, R-LOG-49"""
        r = self.run_digest("2026-11")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.argv(), ["--model", "claude-opus-5-5",
                                       "Use the worklog-digest skill to write the monthly digest for 2026-11."])

    def test_year_followed_by_a_year_starts_the_annual_summary_prompt(self):
        """Rules: R-LOG-48, R-LOG-49"""
        r = self.run_digest("year", "2026")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.argv(), ["--model", "claude-opus-5-5",
                                       "Use the worklog-digest skill to write the annual summary for 2026."])

    def test_extra_arguments_are_ignored_and_the_limits_of_a_month_are_01_and_12(self):
        """Rules: R-LOG-48"""
        for args, prompt in ((("2026-01", "extra", "words"), "monthly digest for 2026-01."),
                             (("2026-12",), "monthly digest for 2026-12."),
                             (("0000-01",), "monthly digest for 0000-01."),
                             (("year", "0000", "extra"), "annual summary for 0000.")):
            with self.subTest(args=args):
                self.sb.reset_calls("claude")
                r = self.run_digest(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.argv()[-1], "Use the worklog-digest skill to write the " + prompt)

    def test_a_bad_month_or_year_is_refused_with_a_usage_line_and_no_session_is_started(self):
        """Rules: R-LOG-50"""
        month_usage = "usage: worklog-digest [YYYY-MM | year YYYY]\n"
        year_usage = "usage: worklog-digest year YYYY\n"
        for args, usage in ((("2026-13",), month_usage), (("2026-00",), month_usage), (("2026-1",), month_usage),
                            (("202611",), month_usage), (("nov",), month_usage), (("-h",), month_usage),
                            (("Year", "2026"), month_usage), ((" 2026-11",), month_usage), (("2026-11\n",), month_usage),
                            (("year",), year_usage), (("year", "26"), year_usage), (("year", "20266"), year_usage),
                            (("year", "2026-11"), year_usage), (("year", ""), year_usage)):
            with self.subTest(args=args):
                r = self.run_digest(*args)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", usage))
        self.assertEqual(self.sb.calls("claude"), [])

    @unittest.skipUnless(has_bsd_date(), "needs the BSD date of macOS")
    def test_with_no_month_it_means_the_month_before_the_one_the_machine_is_in(self):
        """Rules: R-LOG-51"""
        for args in ((), ("",)):
            with self.subTest(args=args):
                self.sb.reset_calls("claude")
                before = time.gmtime()
                r = self.run_digest(*args)
                after = time.gmtime()
                self.assertEqual(r.returncode, 0, r.stderr)
                wanted = set()
                for t in (before, after):  # a run across midnight of the first may land on either month
                    y, m = (t.tm_year - 1, 12) if t.tm_mon == 1 else (t.tm_year, t.tm_mon - 1)
                    wanted.add("%04d-%02d" % (y, m))
                self.assertIn(self.argv()[-1], {"Use the worklog-digest skill to write the monthly digest for %s." % w
                                                for w in wanted})

    def probe_claude(self):
        """Put a `claude` first on PATH that records where it runs and its environment; return the PATH to use."""
        tools = os.path.join(self.sb.root, "mytools")
        os.makedirs(tools, exist_ok=True)
        script = os.path.join(tools, "claude")
        with open(script, "w") as f:
            f.write('#!/bin/sh\npwd -P > "%(w)s"\nenv >> "%(w)s"\ncat\necho "to stderr" >&2\nexit 7\n'
                    % {"w": os.path.join(self.sb.root, "where.txt")})
        os.chmod(script, 0o755)
        return tools + ":/usr/bin:/bin"

    def where(self):
        lines = read_text(os.path.join(self.sb.root, "where.txt")).split("\n")
        return lines[0], dict(x.split("=", 1) for x in lines[1:] if "=" in x)

    def test_the_session_starts_in_the_home_folder_in_place_of_the_command_with_its_status_and_streams(self):
        """Rules: R-LOG-49"""
        path = self.probe_claude()
        r = self.run_digest("2026-11", stdin="typed input", env={"PATH": path, "DIGEST_PROBE": "kept"})
        self.assertEqual((r.returncode, r.stdout, r.stderr), (7, "typed input", "to stderr\n"))
        cwd, env = self.where()
        self.assertEqual(cwd, os.path.realpath(self.sb.home))  # not the folder the command was run from
        # the environment is passed on; only what bash itself sets or changes may differ
        for name, value in dict(self.sb.env, PATH=path, DIGEST_PROBE="kept").items():
            if name not in ("PWD", "OLDPWD", "SHLVL", "_"):
                self.assertEqual(env.get(name), value, name)

    def test_an_unusable_home_stops_the_command_before_claude_starts_or_makes_it_run_where_it_was_started(self):
        """Rules: R-LOG-63
        Quirk: R-LOG-63"""
        for label, env, unset in (("unset", {}, ["HOME"]), ("missing", {"HOME": os.path.join(self.sb.root, "nope")}, [])):
            with self.subTest(home=label):
                r = self.run_digest("2026-11", env=env, unset=unset)
                self.assertEqual((r.returncode, r.stdout), (1, ""))
                self.assertIn("HOME" if label == "unset" else "nope", r.stderr)
                self.assertEqual(self.sb.calls("claude"), [])
        path = self.probe_claude()
        r = self.run_digest("2026-11", stdin="", env={"HOME": "", "PATH": path})  # an empty HOME is `cd ""`: no change
        self.assertEqual(r.returncode, 7, r.stderr)
        self.assertEqual(self.where()[0], os.path.realpath(self.sb.root))

    def test_claude_is_found_on_the_path_only_and_a_missing_one_is_reported_by_the_shell(self):
        """Rules: R-LOG-52"""
        if shutil.which("claude", path="/usr/bin:/bin"):
            self.skipTest("a real claude is installed in /usr/bin or /bin")
        empty = os.path.join(self.sb.root, "nothing")
        os.makedirs(empty)
        self.sb.write_config({"claude_path": os.path.join(self.sb.bin, "claude")})  # the setting is not consulted
        r = self.run_digest("2026-11", env={"PATH": empty + ":/usr/bin:/bin"})
        self.assertEqual((r.returncode, r.stdout), (127, ""))
        self.assertIn("claude", r.stderr)
        self.assertEqual(self.sb.calls("claude"), [])


# ---------------------------------------------------------------------------------------------------------------------
# The skill template


def spec_template():
    """The template as the spec quotes it: the block fenced with four backticks under 'The digest skill template'.

    None when the spec file is not beside the suite; a failure when it is but the block cannot be found."""
    if not os.path.exists(SPEC):
        return None
    m = re.search(r"^### The digest skill template\n.*?\n````[a-z]*\n(.*?)\n````\n", read_text(SPEC), re.S | re.M)
    if not m:
        raise AssertionError("%s has no four-backtick block under the heading '### The digest skill template'" % SPEC)
    return m.group(1) + "\n"


class SkillTemplate(LogCase):
    def template(self):
        return read_text(os.path.join(IMPL, "skill", "worklog-digest", "SKILL.md.in"))

    def test_the_template_has_the_front_matter_and_the_three_placeholders_the_installer_fills_in(self):
        """Rules: R-LOG-53"""
        text = self.template()
        self.assertTrue(text.startswith("---\nname: worklog-digest\ndescription: >-\n  Use when asked to write the monthly "
                                        "work-log digest (e.g. by @DIGEST_BIN@ or the agent tracker's \"Monthly digest due\" "
                                        "banner) or the annual summary for the user's annual review: reads the published "
                                        "session records and work log, checks them against merged PRs and closed tickets, "
                                        "and writes @WORKLOG@/digests/.\n---\n"), text[:400])
        self.assertEqual(sorted(set(re.findall(r"@([A-Z_]+)@", text))), ["DIGEST_BIN", "GH_HOST", "WORKLOG"])
        self.assertEqual(text.count("@GH_HOST@"), 1)
        self.assertIn("GH_HOST=@GH_HOST@ gh search prs --author=@me --merged-at=YYYY-MM-01..YYYY-MM-<last day> "
                      "--json repository,number,title,url,closedAt --limit 200", text)
        for anchor in ("`@WORKLOG@/records/YYYY-MM/*.md`, `@WORKLOG@/YYYY-MM.md`", "`@WORKLOG@/digests/YYYY-MM.md`",
                       "`@WORKLOG@/digests/YYYY-annual.md`", "**Read-only on everything except your one output file.**",
                       "No person's name except the user's", "at most ~900 words", "≤ 120 words", "≤ 300 words",
                       "≤ 8 bullets", "ask the user whether to overwrite it", "Skip `### Pick up here` blocks",
                       "`assignee = currentUser() AND resolved >= \"YYYY-MM-01\" AND resolved < \"<next month>-01\"`",
                       "`assignee = currentUser() AND status CHANGED TO \"QA\" DURING (\"YYYY-MM-01\", \"<next month>-01\")`",
                       "Wrote the <Month YYYY> work-log digest (@WORKLOG@/digests/YYYY-MM.md).",
                       "## Monthly procedure", "## Annual procedure", "## Rules for both modes"):
            self.assertIn(anchor, text)

    def test_the_template_is_the_text_the_spec_quotes_word_for_word(self):
        """Rules: R-LOG-54"""
        quoted = spec_template()
        if quoted is None:
            self.skipTest("the spec is not beside the suite")
        self.assertEqual(self.template(), quoted)


if __name__ == "__main__":
    unittest.main()
