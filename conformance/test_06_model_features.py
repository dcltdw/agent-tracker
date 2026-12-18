"""Stage 6 conformance: model features: the morning briefing, the standup recap and the "Not yet in prod" cards.

Drives only entry points (tracker.py, bin/briefing, bin/standup, bin/agent-state) and HTTP, moves the fake clock, and reads
what comes out: the calls the `claude`, `acli`, `gh` and `osascript` fakes recorded (argv, stdin, environment, directory),
the dashboard snapshot members `briefing`, `standup` and `release_notes`, the state files and the work log. The fakes answer
with the generic texts a test teaches them. Rules are in spec/06-model-features.md; each test names the rules it checks on a
`Rules:` line. Two spec blocks (the two prompts) are read out of the spec by the tests and compared with what the tracker
sends, so the headings `### The briefing prompt` and `### The standup prompt` must stay as they are.
"""
import calendar
import json
import os
import re
import shutil
import time
import unittest
from datetime import datetime, timezone

from harness import DEFAULT_NOW, TrackerCase
from harness.sandbox import read_json, write_atomic

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(os.path.dirname(HERE), "spec", "06-model-features.md")
REPO = "testorg/widgets"
PROD = "/api/release-notes/prod"
GOOD_BRIEF = "- **Widgets:** Merge the loader PR (you).\n- **Waiting on others:** Nothing.\n"
GOOD_RECAP = "- **Widgets platform:** Widget loading now retries once.\n- **Agent tracker:** Added a recap.\n"
OSA_QUIET_TAIL = ["-e", "end run", "--"]
DAY = 86400.0
LOG = ("# Work log: March 2026\n\n## 2026-03-02 (Mon)\n- 14:00 · Widget loader (ECHO-123): Wrote the retry.\n"
       "- 17:00 · Tracker: Added a recap.\n")


def utc(y, m, d, hh=0, mm=0, ss=0):
    return float(calendar.timegm((y, m, d, hh, mm, ss)))


def stamp(epoch):
    """`YYYY-MM-DD HH:MM` of an epoch in UTC (the sandbox's zone)."""
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M")


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def spec_block(heading):
    """The first plain fenced block under `### <heading>` in the spec."""
    m = re.search(r"^### " + re.escape(heading) + r"\n\n```\n(.*?)\n```\n", read_text(SPEC), re.S | re.M)
    if not m:
        raise AssertionError("%s has no block under the heading '### %s'" % (SPEC, heading))
    return m.group(1)


def issue(key, epic=None, name="", level=0, parent_level=1, summary=None):
    """What `acli jira workitem view` answers for a ticket (with its epic or parent when given)."""
    f = {"summary": "s " + key if summary is None else summary, "issuetype": {"hierarchyLevel": level}}
    if epic:
        f["parent"] = {"key": epic, "fields": {"summary": name, "issuetype": {"hierarchyLevel": parent_level}}}
    return {"key": key, "fields": f}


def commit(message):
    return {"sha": "0" * 40, "commit": {"message": message}}


def compare(*messages, total=None):
    """What `gh api .../compare/...` answers: the commits oldest first."""
    return {"status": "ahead", "total_commits": len(messages) if total is None else total,
            "commits": [commit(m) for m in messages]}


class ModelCase(TrackerCase):
    """Helpers shared by the stage's tests."""

    def setUp(self):
        super().setUp()
        self.sb.answer("osascript", [], stdout="")  # notifications succeed
        os.makedirs(self.sb.worklog, exist_ok=True)

    # -- fixtures
    def write_log(self, text, month="2026-03"):
        write_atomic(os.path.join(self.sb.worklog, month + ".md"), text)

    def log_text(self, month="2026-03"):
        try:
            return read_text(os.path.join(self.sb.worklog, month + ".md"))
        except OSError:
            return ""

    def write_record(self, name, front, body="Shipped the thing.", month="2026-03"):
        """A published record file; `front` is the front-matter text between the two `---` lines."""
        d = os.path.join(self.sb.worklog, "records", month)
        os.makedirs(d, exist_ok=True)
        write_atomic(os.path.join(d, name), "---\n%s\n---\n\n%s\n" % (front, body))

    def write_state_file(self, name, text, mtime=None):
        path = os.path.join(self.sb.home, name)
        write_atomic(path, text)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def claude(self, stdout=GOOD_BRIEF, code=0, stderr="", delay=0, times=0):
        self.sb.answer("claude", [], stdout=stdout, stderr=stderr, code=code, delay=delay, times=times)

    def claude_only(self, stdout=GOOD_BRIEF, **kw):
        self.sb.reset_answers("claude")
        self.claude(stdout, **kw)

    def acli_answers(self, mapping, default=None):
        """Teach the acli fake one answer per ticket key (a dict is the JSON answer, a str is printed as it is)."""
        for key, answer in mapping.items():
            text = answer if isinstance(answer, str) else json.dumps(answer)
            self.sb.answer("acli", ["view %s " % key], stdout=text)
        if default is not None:
            self.sb.answer("acli", ["view"], stdout=json.dumps(default))

    def cfg(self, **kw):
        self.sb.write_config(kw)

    def tool_elsewhere(self, name):
        """A link to the fake `name` in a folder that is not on the sandbox PATH; returns (program path, folder)."""
        folder = os.path.join(self.sb.home, "tools")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            os.symlink(os.path.join(self.sb.bin, name), path)
        return path, folder

    def bin(self, name, *args, **kw):
        return self.sb.run("bin/" + name, *args, **kw)

    def notices(self):
        """Every notification sent so far as (title, body, sound); sound is None for the silent script."""
        out = []
        for c in self.sb.calls("osascript"):
            rest = c["argv"][c["argv"].index("--") + 1:]
            out.append((rest[0], rest[1], rest[2] if len(rest) > 2 else None))
        return out

    def eventually(self, fn, timeout=30.0):
        return self.sb.wait_until(fn, "condition", timeout)

    def move(self, t):
        """Set the fake clock and wait for a poll at it, so what is read next is read with the new clock."""
        self.sb.set_now(t)
        self.sb.settle()

    def quiet(self):
        """Wait two polls, so a run that was due has been started and a run that was not due is known not to be."""
        self.sb.wait_polls(2)

    def post(self, path, body=None, headers=None):
        return self.sb.post(path, body, headers)

    def briefing(self):
        return self.sb.api_state()["briefing"]

    def recap(self):
        return self.sb.api_state()["standup"]

    def bj(self):
        return read_json(os.path.join(self.sb.state, "briefing.json"), {})

    def sj(self):
        return read_json(os.path.join(self.sb.state, "standup.json"), {})

    def ej(self):
        return read_json(os.path.join(self.sb.state, "epics.json"), {})

    def wait_briefing_done(self, calls=None):
        """Wait until no briefing run is out (and, when `calls` is given, until that many `claude` calls were made)."""
        def done():
            if calls is not None and len(self.sb.calls("claude")) < calls:
                return False
            return not self.briefing()["running"] and self.bj().get("status") not in ("running", None)
        self.eventually(done)

    def wait_recap_done(self, calls=None):
        def done():
            if calls is not None and len(self.sb.calls("claude")) < calls:
                return False
            return not self.recap()["running"] and self.sj().get("status") not in ("running", None)
        self.eventually(done)

    def no_more_calls(self, tool="claude"):
        """Assert that two more polls start no new call of `tool`."""
        before = len(self.sb.calls(tool))
        self.quiet()
        self.assertEqual(len(self.sb.calls(tool)), before)

    def put_session(self, sid, state="waiting", since=None, **kw):
        """A hand-written Claude Code session (a documented input of the tracker)."""
        key = "cc-" + sid
        d = os.path.join(self.sb.state, key)
        os.makedirs(d, exist_ok=True)
        facts = {"harness": "cc", "session_id": sid, "state": state, "kind": "turn-ended",
                 "since": self.sb.now if since is None else since, "dir": "/work/widgets", "prompt": "Task " + sid,
                 "needs": "", "updated": self.sb.now, "seq_ns": 1, "pid": None, "pid_start": "", "title_off": False}
        facts.update(kw)
        write_atomic(os.path.join(d, "facts.json"), json.dumps(facts))
        return key

    def write_in(self, key, name, text):
        d = os.path.join(self.sb.state, key)
        os.makedirs(d, exist_ok=True)
        write_atomic(os.path.join(d, name), text)


# ---------------------------------------------------------------------------------------------------------------------
# Calling the model (shared by the briefing and the recap). Most of these use `bin/briefing --dry-run`, which makes one
# attempt exactly as the tracker's morning run does; the tracker's own calls are checked in MorningRun.


class ModelCall(ModelCase):
    def dry(self, **kw):
        return self.bin("briefing", "--dry-run", **kw)

    def test_the_command_line_is_exactly_the_one_of_the_spec(self):
        """Rules: R-MOD-01"""
        self.claude()
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (0, GOOD_BRIEF))
        calls = self.sb.calls("claude")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"], ["-p", "--model", "claude-opus-5-5", "--tools", "",
                                            "--strict-mcp-config", "--no-session-persistence"])
        self.sb.reset_calls("claude")
        self.cfg(briefing_model="model-x")
        self.dry()
        self.assertEqual(self.sb.calls("claude")[0]["argv"][:3], ["-p", "--model", "model-x"])

    def test_the_tracker_runs_the_same_command_with_the_same_environment(self):
        """Rules: R-MOD-01, R-MOD-02, R-MOD-03"""
        self.claude()
        self.write_log(LOG)
        self.cfg(briefing=True, briefing_model="model-y")
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.calls("claude"))
        c = self.sb.calls("claude")[0]
        self.assertEqual(c["argv"], ["-p", "--model", "model-y", "--tools", "", "--strict-mcp-config",
                                     "--no-session-persistence"])
        self.assertEqual(c["env"]["AGENT_TRACKER_IGNORE"], "1")
        self.assertTrue(c["env"]["PATH"].startswith(self.sb.bin + ":"), c["env"]["PATH"])
        self.assertEqual(c["cwd"], os.path.realpath(self.sb.home))
        self.assertTrue(c["stdin"].startswith(spec_block("The briefing prompt") + "\n"))

    def test_the_call_has_the_ignore_variable_the_programs_directory_first_on_path_and_runs_in_home(self):
        """Rules: R-MOD-03"""
        self.claude()
        self.assertEqual(self.dry().returncode, 0)
        c = self.sb.calls("claude")[0]
        self.assertEqual(c["env"]["AGENT_TRACKER_IGNORE"], "1")
        self.assertEqual(c["env"]["PATH"], self.sb.bin + ":" + self.sb.env["PATH"])
        self.assertEqual(c["env"]["AGENT_TRACKER_STATE_DIR"], self.sb.state)  # the rest of the environment is kept
        self.assertEqual(c["cwd"], os.path.realpath(self.sb.home))
        self.sb.reset_calls("claude")
        self.assertEqual(self.dry(unset=["PATH"]).returncode, 0)  # no PATH: the usual default is behind the directory
        self.assertEqual(self.sb.calls("claude")[0]["env"]["PATH"], self.sb.bin + ":/usr/bin:/bin")
        self.sb.reset_calls("claude")
        self.assertEqual(self.dry(env={"PATH": ""}).returncode, 0)  # an empty PATH counts as unset
        self.assertEqual(self.sb.calls("claude")[0]["env"]["PATH"], self.sb.bin + ":/usr/bin:/bin")

    def test_a_call_that_exits_0_succeeds_whatever_it_writes_to_stderr(self):
        """Rules: R-MOD-02"""
        self.claude(stderr="warning: something odd\n")
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, GOOD_BRIEF, ""))

    def test_the_input_is_the_standard_input_in_utf8(self):
        """Rules: R-MOD-02"""
        self.write_log("# Work log: March 2026\n\n## 2026-03-02 (Mon)\n- 14:00 · Café ☃: Wrote the plan.\n")
        self.claude()
        self.assertEqual(self.dry().returncode, 0)
        self.assertIn("2026-03-02 14:00 · Café ☃: Wrote the plan.", self.sb.calls("claude")[0]["stdin"])

    def test_the_search_order_starts_with_the_local_bin_of_the_home_folder(self):
        """Rules: R-MOD-04"""
        local = os.path.join(self.sb.home, ".local", "bin")
        os.makedirs(local)
        os.symlink(os.path.join(self.sb.bin, "claude"), os.path.join(local, "claude"))
        self.claude()
        self.cfg(claude_path="")
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (0, GOOD_BRIEF))
        calls = self.sb.calls("claude")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["env"]["PATH"].startswith(local + ":"), calls[0]["env"]["PATH"])  # found there, not on PATH
        # `claude_path` set wins over the search: a path that is not a program is the answer, with no fallback
        self.cfg(claude_path=os.path.join(self.sb.home, "missing"))
        self.sb.reset_calls("claude")
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(self.sb.calls("claude"), [])

    def test_a_missing_program_is_the_error_claude_not_found_and_nothing_is_run(self):
        """Rules: R-MOD-05"""
        self.cfg(claude_path=os.path.join(self.sb.home, "nope"))
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "briefing failed: claude not found (set claude_path in config.json)\n")
        self.assertEqual(self.sb.calls("claude"), [])
        text = os.path.join(self.sb.home, "plain")
        write_atomic(text, "#!/bin/sh\n")  # exists but is not executable
        self.cfg(claude_path=text)
        self.assertEqual(self.dry().stderr, "briefing failed: claude not found (set claude_path in config.json)\n")

    def test_a_call_that_takes_longer_than_the_timeout_is_stopped(self):
        """Rules: R-MOD-06"""
        self.claude(delay=60)
        self.cfg(briefing_timeout_seconds=2.9)
        start = time.monotonic()
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout, r.stderr), (1, "", "briefing failed: timed out after 2s\n"))
        self.assertLess(time.monotonic() - start, 40)
        self.assertEqual(len(self.sb.calls("claude")), 1)  # not run again

    def test_a_failing_call_is_the_error_claude_exited_n_with_its_stderr_logged_and_is_not_repeated(self):
        """Rules: R-MOD-07"""
        self.claude(stdout=GOOD_BRIEF, code=3, stderr="  auth failed " + "e" * 500 + "\n")
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "briefing: claude exited 3: auth failed " + "e" * 288 + "\nbriefing failed: claude exited 3\n")
        self.assertEqual(len(self.sb.calls("claude")), 1)
        self.claude_only(code=4)  # nothing on stderr: nothing is logged
        self.assertEqual(self.dry().stderr, "briefing failed: claude exited 4\n")

    def test_a_program_that_cannot_be_started_is_could_not_run_claude(self):
        """Rules: R-MOD-08"""
        bad = os.path.join(self.sb.home, "claude-not-a-program")
        write_atomic(bad, "this is not a program\n")
        os.chmod(bad, 0o755)
        self.cfg(claude_path=bad)
        r = self.dry()
        lines = r.stderr.splitlines()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertTrue(lines[0].startswith("briefing: could not run claude: "), r.stderr)
        self.assertEqual(lines[-1], "briefing failed: could not run claude")

    def test_output_that_is_not_valid_utf8_is_could_not_run_claude_and_is_not_repeated(self):
        """Rules: R-MOD-08"""
        script = os.path.join(self.sb.home, "claude-bad-output")
        write_atomic(script, "#!/bin/sh\ncat > /dev/null\nprintf '\\377\\376- **A:** x\\n'\n")
        os.chmod(script, 0o755)
        self.cfg(claude_path=script)
        r = self.dry()
        lines = r.stderr.splitlines()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(len(lines), 2, r.stderr)
        self.assertTrue(lines[0].startswith("briefing: could not run claude: "), r.stderr)
        self.assertEqual(lines[1], "briefing failed: could not run claude")

    def test_output_that_fails_the_check_is_sent_once_more_and_only_once(self):
        """Rules: R-MOD-09"""
        self.claude("Here you go:\n- **A:** x\n", times=1)
        self.claude()
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (0, GOOD_BRIEF))
        self.assertEqual(r.stderr, "briefing output rejected (try 1): line does not start with '- ': 'Here you go:'\n")
        calls = self.sb.calls("claude")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["stdin"], calls[1]["stdin"])
        # rejected twice: the error is the first one of the second output
        self.sb.reset_calls("claude")
        self.sb.reset_answers("claude")
        self.claude("Sure\n", times=1)
        self.claude("")
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "briefing output rejected (try 1): line does not start with '- ': 'Sure'\n"
                                   "briefing output rejected (try 2): empty output\n"
                                   "briefing failed: output failed validation twice: empty output\n")
        self.assertEqual(len(self.sb.calls("claude")), 2)

    def test_a_failed_call_is_not_repeated_even_when_a_later_answer_would_be_good(self):
        """Rules: R-MOD-09"""
        self.claude("", code=1, times=1)
        self.claude()
        r = self.dry()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(len(self.sb.calls("claude")), 1)

    def test_prompt_rules_follow_the_prompt_in_both_inputs(self):
        """Rules: R-MOD-10"""
        self.cfg(prompt_rules=["Name no customers.", "Be brief."], standup_jira_projects=["ECHO"])
        self.write_log("# Work log: March 2026\n\n## 2026-03-03 (Tue)\n- 09:30 · Tracker: Added a recap.\n")
        b = self.bin("briefing", "--show-input").stdout
        s = self.bin("standup", "--show-input").stdout
        bp = spec_block("The briefing prompt")
        sp = spec_block("The standup prompt")
        self.assertTrue(b.startswith(bp + "\n- Name no customers.\n- Be brief.\n\nWINDOW: "), b[:300])
        self.assertTrue(s.startswith(sp + "\n- Name no customers.\n- Be brief.\n\nLAST STANDUP: "), s[:300])
        self.cfg(standup_jira_projects=["ECHO"])  # no rules: nothing between the prompt and the next section
        self.assertTrue(self.bin("briefing", "--show-input").stdout.startswith(bp + "\n\nWINDOW: "))
        self.assertTrue(self.bin("standup", "--show-input").stdout.startswith(sp + "\n\nLAST STANDUP: "))


# ---------------------------------------------------------------------------------------------------------------------
# The briefing's input, read through `bin/briefing --show-input` (the same text a morning run sends).


class BriefingInput(ModelCase):
    def show(self, **kw):
        r = self.bin("briefing", "--show-input", **kw)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def window(self, text):
        return re.search(r"^WINDOW: (.*)$", text, re.M).group(1)

    def section(self, text, heading, nxt):
        """The lines between the heading line and the next heading line (blank line before it left out)."""
        body = text.split("\n" + heading + "\n", 1)[1].split("\n\n" + nxt, 1)[0]
        return body.split("\n")

    def test_the_input_begins_with_the_prompt_word_for_word(self):
        """Rules: R-MOD-11"""
        text = self.show()
        self.assertTrue(text.startswith(spec_block("The briefing prompt") + "\n\nWINDOW: "))

    def test_the_input_has_the_sections_in_order_with_their_headings(self):
        """Rules: R-MOD-12, R-MOD-14, R-MOD-15, R-MOD-16"""
        widgets = self.write_state_file("widgets-state.md", "Next: merge the loader PR.\n", utc(2026, 3, 3, 1, 6))
        gadgets = os.path.join(self.sb.home, "gadgets-state.md")
        self.cfg(briefing_initiatives=[{"name": "Widgets", "file": widgets}, {"name": "Gadgets", "file": gadgets}],
                 prompt_rules=["Name no customers."])
        self.write_log("# Work log: March 2026\n\n## 2026-03-02 (Mon)\n"
                       "- 14:00 · Widget loader (ECHO-123): Wrote the retry.\n"
                       "- 16:30 · Widget loader (ECHO-123): Finished. The widget loader now retries once. "
                       "(record: records/2026-03/2026-03-02-widget-loader-0b9c1f3e.md)\n"
                       "- 17:00 · Tracker: Added a recap.\n")
        self.write_record("2026-03-02-widget-loader-0b9c1f3e.md",
                          "title: Widget loader\nsession: cc-0b9c1f3e-1111\nstarted: 2026-03-02\n"
                          "updated: 2026-03-02 16:30\nweight: normal\noutcome: shipped\ntickets: [ECHO-123]",
                          "The widget loader now retries once.")
        expected = (spec_block("The briefing prompt") + "\n- Name no customers.\n\n"
                    "WINDOW: 2026-03-02 00:00 to 2026-03-03 10:00\n\n"
                    "INITIATIVES (priority order):\n"
                    "1. Widgets (state file %s, last changed 2026-03-03 01:06)\n"
                    "2. Gadgets: state file %s is missing\n\n"
                    "OPEN SESSIONS:\n(none)\n\n"
                    "WORK-LOG ENTRIES IN THE WINDOW:\n"
                    "2026-03-02 14:00 · Widget loader (ECHO-123): Wrote the retry.\n"
                    "2026-03-02 16:30 · Widget loader (ECHO-123): Finished. The widget loader now retries once. "
                    "(record: records/2026-03/2026-03-02-widget-loader-0b9c1f3e.md)\n"
                    "2026-03-02 17:00 · Tracker: Added a recap.\n\n"
                    "SESSION RECORDS UPDATED IN THE WINDOW:\n"
                    "### Widget loader (shipped, updated 2026-03-02 16:30)\n"
                    "The widget loader now retries once.\n\n"
                    "===== STATE FILE: Widgets (%s) =====\n"
                    "Next: merge the loader PR.\n\n") % (widgets, gadgets, widgets)
        self.assertEqual(self.show(), expected)

    def test_with_nothing_to_list_the_sections_say_none(self):
        """Rules: R-MOD-12, R-MOD-16"""
        text = self.show()
        self.assertEqual(text[text.index("INITIATIVES (priority"):],
                         "INITIATIVES (priority order):\n(none listed)\n\nOPEN SESSIONS:\n(none)\n\n"
                         "WORK-LOG ENTRIES IN THE WINDOW:\n(none)\n\nSESSION RECORDS UPDATED IN THE WINDOW:\n(none)\n")

    def test_the_window_ends_at_the_clock_and_a_first_run_starts_at_the_previous_working_days_midnight(self):
        """Rules: R-MOD-13"""
        self.assertEqual(self.window(self.show()), "2026-03-02 00:00 to 2026-03-03 10:00")  # Tuesday: the Monday
        self.sb.set_now(utc(2026, 3, 9, 11, 30))                                          # Monday: the Friday
        self.assertEqual(self.window(self.show()), "2026-03-06 00:00 to 2026-03-09 11:30")
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-03-06\n")           # Friday off: the Thursday
        self.assertEqual(self.window(self.show()), "2026-03-05 00:00 to 2026-03-09 11:30")

    def test_a_later_run_starts_where_the_last_successful_morning_run_started(self):
        """Rules: R-MOD-13"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps({"started_at": utc(2026, 3, 2, 4, 7)}))
        self.assertEqual(self.window(self.show()), "2026-03-02 04:07 to 2026-03-03 10:00")

    def test_with_no_working_day_in_the_last_30_days_the_window_starts_31_days_back(self):
        """Rules: R-MOD-13"""
        self.cfg(workdays=[1])
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-02-03\n2026-02-10\n2026-02-17\n2026-02-24\n")
        self.assertEqual(self.window(self.show()), "2026-01-31 00:00 to 2026-03-03 10:00")
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-02-03\n2026-02-10\n2026-02-17\n")
        self.assertEqual(self.window(self.show()), "2026-02-24 00:00 to 2026-03-03 10:00")  # one working day is found

    def test_work_log_lines_in_the_window_come_from_the_months_it_touches(self):
        """Rules: R-MOD-14"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps({"started_at": utc(2026, 2, 28, 12, 0)}))
        self.write_log("- 09:00 · stray line before any day heading\n# Work log: March 2026\n\n"
                       "## 2026-03-02 (Mon)\n- 25:00 · not a time\n- 14:00 · B: kept.\n  a continuation line\n"
                       "- 09:30 note without the dot\n- 15:00 ·x\tD: odd spacing kept   \n## 2026-03-03 (Tue)\n- 10:00 · C: at the end.\n- 10:01 · C: after.\n",
                       "2026-03")
        self.write_log("# Work log: February 2026\n\n## 2026-02-28 (Sat)\n- 11:59 · A: before.\n- 12:00 · A: at the start.\n"
                       "- 12:01 · A: just after.\n", "2026-02")
        self.write_log("# Work log: January 2026\n\n## 2026-01-15 (Thu)\n- 10:00 · Old: never read.\n", "2026-01")
        text = self.show()
        self.assertEqual(self.section(text, "WORK-LOG ENTRIES IN THE WINDOW:", "SESSION RECORDS"),
                         ["2026-02-28 12:01 · A: just after.", "2026-03-02 14:00 · B: kept.",
                          "2026-03-02 09:30 note without the dot", "2026-03-02 15:00 ·x\tD: odd spacing kept   ",
                          "2026-03-03 10:00 · C: at the end."])

    def test_a_month_without_a_file_adds_nothing(self):
        """Rules: R-MOD-14"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps({"started_at": utc(2026, 1, 30, 12, 0)}))
        self.write_log("# Work log: March 2026\n\n## 2026-03-02 (Mon)\n- 14:00 · B: kept.\n", "2026-03")
        self.assertEqual(self.section(self.show(), "WORK-LOG ENTRIES IN THE WINDOW:", "SESSION RECORDS"),
                         ["2026-03-02 14:00 · B: kept."])

    def test_records_in_the_window_are_listed_by_month_then_name_with_their_titles_and_outcomes(self):
        """Rules: R-MOD-15"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps({"started_at": utc(2026, 3, 2, 0, 0)}))
        self.write_record("b.md", "title: Second\nupdated: 2026-03-02 10:00\noutcome: finding", "Found it.", "2026-03")
        self.write_record("a.md", "title: First\nupdated: 2026-03-03 09:59\noutcome: shipped\nno colon here", "  Shipped.  ",
                          "2026-03")
        self.write_record("0.md", "title: Long-running\nupdated: 2026-03-02 00:01", "Still going.", "2026-02")
        self.write_record("c.md", "updated: 2026-03-02 08:00", "No title, no outcome.", "2026-03")
        self.write_record("d.md", "title: At the start\nupdated: 2026-03-02 00:00", "Not after the start.", "2026-03")
        self.write_record("e.md", "title: After the end\nupdated: 2026-03-03 10:01", "Too late.", "2026-03")
        self.write_record("f.md", "title: Short time\nupdated: 2026-3-2 8:00", "Digits need no padding.", "2026-03")
        self.write_record("l.md", "title: Seconds\nupdated: 2026-03-02 08:00:30", "Seconds are not allowed.", "2026-03")
        self.write_record("m.md", "title: Not a time\nupdated: soon", "No time.", "2026-03")
        self.write_record("g.md", "title: No updated\noutcome: shipped", "No time at all.", "2026-03")
        self.write_record("n.md", "title: At the end\nupdated: 2026-03-03 10:00", "Exactly at the end.", "2026-03")
        self.write_record("p.md", "title: Short minute\nupdated: 2026-03-02 8:0", "One digit minute.", "2026-03")
        self.write_record("q.md", "title: Spaced\nupdated: 2026-03-02   08:30", "Spaces between.", "2026-03")
        self.write_record("h.txt", "title: Not markdown\nupdated: 2026-03-02 10:00", "Wrong extension.", "2026-03")
        self.write_record("i.md", "title: Two words: a colon\nupdated:   2026-03-02 11:00  ", "Split at the first colon.",
                          "2026-03")
        self.write_record("old.md", "title: Too old a folder\nupdated: 2026-03-02 10:00", "Folder before the cut.", "2025-12")
        d = os.path.join(self.sb.worklog, "records", "2026-03")
        write_atomic(os.path.join(d, "j.md"), "No front matter\nupdated: 2026-03-02 10:00\n")
        write_atomic(os.path.join(d, "k.md"), "---\ntitle: Never closed\nupdated: 2026-03-02 10:00\n")
        text = self.show()
        records = text.split("\nSESSION RECORDS UPDATED IN THE WINDOW:\n", 1)[1]
        self.assertEqual(records, "### Long-running (?, updated 2026-03-02 00:01)\nStill going.\n"
                                  "### First (shipped, updated 2026-03-03 09:59)\nShipped.\n"
                                  "### Second (finding, updated 2026-03-02 10:00)\nFound it.\n"
                                  "### c.md (?, updated 2026-03-02 08:00)\nNo title, no outcome.\n"
                                  "### Short time (?, updated 2026-3-2 8:00)\nDigits need no padding.\n"
                                  "### Two words: a colon (?, updated 2026-03-02 11:00)\nSplit at the first colon.\n"
                                  "### At the end (?, updated 2026-03-03 10:00)\nExactly at the end.\n"
                                  "### Short minute (?, updated 2026-03-02 8:0)\nOne digit minute.\n"
                                  "### Spaced (?, updated 2026-03-02   08:30)\nSpaces between.\n")

    def test_records_are_read_from_the_month_of_31_days_before_the_start(self):
        """Rules: R-MOD-15"""
        for started, now, listed in ((utc(2026, 3, 3, 0, 0), utc(2026, 3, 3, 10, 0), True),   # 31 days before: 31 January
                                     (utc(2026, 3, 4, 0, 0), utc(2026, 3, 4, 10, 0), False)):  # 31 days before: 1 February
            self.sb.set_now(now)
            write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps({"started_at": started}))
            self.write_record("jan.md", "title: Filed in January\nupdated: %s" % stamp(started + 5 * 3600), "Old folder.", "2026-01")
            text = self.show()
            self.assertEqual("### Filed in January" in text, listed, stamp(started))

    def test_initiative_files_are_listed_in_order_and_read_up_to_60000_characters(self):
        """Rules: R-MOD-16"""
        exact = self.write_state_file("exact.md", "x" * 60000, utc(2026, 3, 1, 9, 5))
        big = self.write_state_file("big.md", "y" * 60000 + "ZZZ", utc(2026, 3, 1, 9, 6))
        folder = os.path.join(self.sb.home, "a-folder")
        os.makedirs(folder)
        missing = os.path.join(self.sb.home, "gone.md")
        self.cfg(briefing_initiatives=[{"name": "Big", "file": big}, {"name": "Gone", "file": missing},
                                       {"name": "Exact", "file": exact}, {"name": "Folder", "file": folder}])
        text = self.show()
        self.assertEqual(text.split("OPEN SESSIONS:")[0].split("INITIATIVES (priority order):\n")[1],
                         "1. Big (state file %s, last changed 2026-03-01 09:06) [truncated]\n"
                         "2. Gone: state file %s is missing\n"
                         "3. Exact (state file %s, last changed 2026-03-01 09:05)\n"
                         "4. Folder (state file %s, last changed %s)\n\n" % (
                             big, missing, exact, folder, stamp(os.stat(folder).st_mtime)))
        self.assertIn("\n\n===== STATE FILE: Big (%s) =====\n%s\n\n===== STATE FILE: Exact (%s) =====\n%s\n\n"
                      "===== STATE FILE: Folder (%s) =====\n\n" % (big, "y" * 60000, exact, "x" * 60000, folder), text)
        self.assertNotIn("ZZZ", text)
        self.assertNotIn("STATE FILE: Gone", text)

    def test_an_initiative_file_keeps_its_text_as_it_is(self):
        """Rules: R-MOD-16"""
        path = self.write_state_file("w.md", "\n  Next: ship.  \n\n", utc(2026, 3, 1, 9, 5))
        self.cfg(briefing_initiatives=[{"name": "W", "file": path}])
        self.assertTrue(self.show().endswith("===== STATE FILE: W (%s) =====\n\n  Next: ship.  \n\n\n" % path))


# ---------------------------------------------------------------------------------------------------------------------
# The briefing's output check, through `bin/briefing --dry-run` (two attempts of the same answer).


class BriefingChecks(ModelCase):
    def rejected(self, output):
        """The errors of the first rejection of `output`, or None when it is accepted (and then what was printed)."""
        self.sb.reset_answers("claude")
        self.claude(output)
        r = self.bin("briefing", "--dry-run")
        lines = r.stderr.splitlines()
        if r.returncode == 0:
            self.assertEqual(lines, [])
            return None, r.stdout
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")
        first = re.match(r"briefing output rejected \(try 1\): (.*)$", lines[0])
        second = re.match(r"briefing output rejected \(try 2\): (.*)$", lines[1])
        self.assertEqual(first.group(1), second.group(1))
        self.assertEqual(lines[2], "briefing failed: output failed validation twice: " + first.group(1).split("; ")[0])
        return first.group(1), None

    def test_the_errors_of_a_rejected_output(self):
        """Rules: R-MOD-18"""
        ten = "\n".join("- l%d" % i for i in range(10))
        long_case = "- 08:30 early\nnote\n" + ten + "\n" + "- " + "z" * 1500
        cases = [
            ("", "empty output"),
            ("  \n\n  ", "empty output"),
            ("Here you go:\n- **A:** x.", "line does not start with '- ': 'Here you go:'"),
            ("- **A:** x.\n### Heading", "line does not start with '- ': '### Heading'"),
            ("- **A:** x.\n  - **B:** y.", "line does not start with '- ': '  - **B:** y.'"),
            ("-no space", "line does not start with '- ': '-no space'"),
            ("- 09:21 · fake entry", "line looks like a timed work-log entry: '- 09:21 · fake entry'"),
            ("- **A:** x.\n- 23:59 late", "line looks like a timed work-log entry: '- 23:59 late'"),
            ("Here " + "y" * 100, "line does not start with '- ': 'Here " + "y" * 55 + "'"),
            ("it's not a bullet", "line does not start with '- ': \"it's not a bullet\""),
            (ten + "\n- l10", "11 lines (max 10)"),
            ("note\n" + ten, "line does not start with '- ': 'note'; 11 lines (max 10)"),
            ("- " + "x" * 1499, "1501 characters (max 1500)"),
            (long_case, "line looks like a timed work-log entry: '- 08:30 early'; line does not start with '- ': 'note'; "
                        "13 lines (max 10); %d characters (max 1500)" % len(long_case)),
        ]
        for output, expected in cases:
            self.assertEqual(self.rejected(output), (expected, None), repr(output)[:80])

    def test_an_accepted_output_is_the_stripped_non_blank_lines(self):
        """Rules: R-MOD-18"""
        ten = "\n".join("- l%d" % i for i in range(10))
        self.assertEqual(self.rejected("\n\n- **A:** x.   \n\n- **B:** y.\t\n\n"), (None, "- **A:** x.\n- **B:** y.\n"))
        self.assertEqual(self.rejected(ten), (None, ten + "\n"))
        self.assertEqual(self.rejected("- " + "x" * 1498), (None, "- " + "x" * 1498 + "\n"))
        for ok in ("- 9:21 not a time", "- 0921 not a time", "- 09:21abc not a time", "- #1 is fine here"):
            self.assertEqual(self.rejected(ok), (None, ok + "\n"), ok)


# ---------------------------------------------------------------------------------------------------------------------
# The tracker's morning run: when it starts, what it writes, what a failure does, Refresh.

MON, TUE, WED, THU, FRI = (utc(2026, 3, d) for d in (2, 3, 4, 5, 6))
BRIEF_LINES = ["- **Widgets:** Merge the loader PR (you).", "- **Waiting on others:** Nothing."]
RUN_KEYS = {"enabled", "day", "lines", "status", "error", "written_at", "refreshed_at", "running"}


class MorningRun(ModelCase):
    def start(self, now=DEFAULT_NOW, log=LOG, **cfg):
        self.sb.set_now(now)
        if log:
            self.write_log(log)
        cfg.setdefault("briefing", True)
        self.cfg(**cfg)
        self.sb.start_tracker()

    def calls(self):
        return len(self.sb.calls("claude"))

    def attempts(self):
        return self.bj().get("attempts")

    def test_a_run_starts_once_a_day_at_the_time_and_never_before_it(self):
        """Rules: R-MOD-19"""
        self.claude()
        entries = LOG + "\n## 2026-03-03 (Tue)\n- 12:00 · Tracker: Wrote more.\n"
        self.start(utc(2026, 3, 3, 3, 59, 59), log=entries)
        self.assertEqual((self.calls(), self.attempts()), (0, None))
        self.move(utc(2026, 3, 3, 4, 0, 0))
        self.wait_briefing_done(1)
        self.assertEqual(self.attempts(), 1)
        self.move(utc(2026, 3, 3, 9, 0, 0))
        self.assertEqual((self.calls(), self.attempts()), (1, 1))  # once a day
        self.move(utc(2026, 3, 4, 3, 59, 59))
        self.assertEqual((self.calls(), self.attempts()), (1, 1))
        self.move(utc(2026, 3, 4, 4, 0, 0))
        self.wait_briefing_done(2)
        self.assertEqual((self.calls(), self.bj()["day"]), (2, "2026-03-04"))

    def test_a_tracker_that_wakes_late_runs_at_its_first_poll_after_the_time(self):
        """Rules: R-MOD-19"""
        self.claude()
        self.start(utc(2026, 3, 3, 15, 42))
        self.wait_briefing_done(1)
        self.assertEqual(self.bj()["started_at"], utc(2026, 3, 3, 15, 42))
        self.assertIn("### Pick up here (15:42)\n", self.log_text())

    def test_no_run_starts_on_a_weekend_a_holiday_or_a_day_off(self):
        """Rules: R-MOD-19"""
        self.claude()
        log = ("# Work log: March 2026\n\n## 2026-03-06 (Fri)\n- 02:00 · A: early.\n\n## 2026-03-07 (Sat)\n- 11:00 · B: weekend.\n"
               "\n## 2026-03-10 (Tue)\n- 09:00 · C: holiday.\n\n## 2026-03-11 (Wed)\n- 09:00 · D: day off.\n")
        self.start(utc(2026, 3, 6, 3, 0), log=log)
        self.move(utc(2026, 3, 6, 4, 0))
        self.wait_briefing_done(1)
        self.assertEqual(self.bj()["day"], "2026-03-06")
        for day in (7, 8):                                            # Saturday, Sunday
            self.move(utc(2026, 3, day, 4, 0))
            self.assertEqual((self.calls(), self.attempts(), self.bj()["day"]), (1, 1, "2026-03-06"))
        self.move(utc(2026, 3, 9, 4, 0))                              # Monday
        self.wait_briefing_done(2)
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-03-10 # a day off\n")
        self.move(utc(2026, 3, 10, 4, 0))                             # Tuesday: listed in holidays.txt
        self.assertEqual((self.calls(), self.attempts(), self.bj()["day"]), (2, 1, "2026-03-09"))
        self.cfg(briefing=True, workdays=[0, 1, 3, 4])
        self.move(utc(2026, 3, 11, 4, 0))                             # Wednesday: not a working day
        self.assertEqual((self.calls(), self.attempts(), self.bj()["day"]), (2, 1, "2026-03-09"))
        self.move(utc(2026, 3, 12, 4, 0))                             # Thursday
        self.wait_briefing_done(3)
        self.assertEqual(self.bj()["day"], "2026-03-12")

    def test_with_the_briefing_off_nothing_runs_and_nothing_is_read(self):
        """Rules: R-MOD-19, R-MOD-29"""
        self.claude()
        self.start(briefing=False)
        self.quiet()
        self.assertEqual((self.calls(), self.bj()), (0, {}))
        b = self.briefing()
        self.assertEqual(set(b), RUN_KEYS)
        self.assertEqual((b["enabled"], b["status"], b["lines"], b["running"]), (False, "", [], False))

    def test_a_good_run_writes_the_state_the_snapshot_and_the_block_in_the_work_log(self):
        """Rules: R-MOD-20, R-MOD-29, R-MOD-02"""
        self.claude(delay=8)
        self.start()
        b = self.eventually(lambda: (lambda x: x if x["running"] else None)(self.briefing()))
        self.assertEqual((b["status"], b["error"], b["lines"]), ("running", "", []))
        self.assertEqual(self.bj()["status"], "running")
        self.sb.set_now(DEFAULT_NOW + 120)  # the run finishes two minutes after it started
        self.wait_briefing_done(1)
        self.assertEqual(self.bj(), {"attempts": 1, "covers_from": MON, "day": "2026-03-03", "error": "",
                                     "lines": BRIEF_LINES, "next_attempt_at": None, "refreshed_at": None,
                                     "started_at": DEFAULT_NOW, "status": "ok", "written_at": DEFAULT_NOW + 120})
        b = self.briefing()
        self.assertEqual(set(b), RUN_KEYS)
        self.assertEqual(b, {"enabled": True, "day": "2026-03-03", "lines": BRIEF_LINES, "status": "ok", "error": "",
                             "written_at": DEFAULT_NOW + 120, "refreshed_at": None, "running": False})
        self.assertEqual(self.log_text(), LOG + "\n## 2026-03-03 (Tue)\n### Pick up here (10:00)\n" + GOOD_BRIEF)
        self.sb.settle()
        self.assertEqual(self.calls(), 1)

    def test_the_heading_time_is_the_local_time_of_the_start_of_the_run(self):
        """Rules: R-MOD-20"""
        self.sb.tz = "America/New_York"  # 10:00 UTC is 05:00 in New York, so the 04:00 time has passed
        self.claude()
        self.start()
        self.wait_briefing_done(1)
        self.assertIn("## 2026-03-03 (Tue)\n### Pick up here (05:00)\n", self.log_text())

    def test_a_quiet_window_makes_no_call_and_keeps_the_last_briefing(self):
        """Rules: R-MOD-21"""
        self.claude()
        self.start()
        self.wait_briefing_done(1)
        first = self.bj()
        text = self.log_text()
        self.write_record("late.md", "title: Late\nupdated: 2026-03-04 02:00\noutcome: shipped")  # records alone: quiet
        self.move(utc(2026, 3, 4, 4, 0))
        self.eventually(lambda: self.bj().get("status") == "skipped")  # the poll starts the run; it ends a moment later
        self.eventually(lambda: self.briefing()["status"] == "skipped")
        b = self.briefing()
        self.assertEqual((b["status"], b["error"], b["lines"], b["written_at"], b["day"]),
                         ("skipped", "", BRIEF_LINES, first["written_at"], "2026-03-04"))
        self.assertEqual(self.bj()["started_at"], first["started_at"])
        self.assertEqual(self.bj()["covers_from"], first["covers_from"])
        self.assertEqual((self.calls(), self.log_text()), (1, text))
        self.move(utc(2026, 3, 4, 9, 0))
        self.quiet()
        self.assertEqual(self.calls(), 1)  # the skipped run counted as the day's run
        # a line logged later makes the next window busy, and it starts at the last successful run, not at the skipped one
        write_atomic(os.path.join(self.sb.worklog, "2026-03.md"), text.rstrip("\n") + "\n- 12:00 · Tracker: More.\n")
        self.move(utc(2026, 3, 5, 4, 0))
        self.wait_briefing_done(2)
        self.assertIn("WINDOW: 2026-03-03 10:00 to 2026-03-05 04:00\n", self.sb.calls("claude")[1]["stdin"])

    def test_a_first_run_with_nothing_to_summarise_is_skipped(self):
        """Rules: R-MOD-21"""
        self.claude()
        self.start(log="")
        self.eventually(lambda: self.bj().get("status") == "skipped")
        self.assertEqual((self.bj()["lines"], self.bj()["written_at"], self.bj()["started_at"], self.calls()), ([], None, None, 0))
        self.assertEqual(self.log_text(), "")

    def test_a_work_log_that_cannot_be_written_leaves_the_state_file_running_while_the_dashboard_shows_ok(self):
        """Rules: R-MOD-84
        Quirk: R-MOD-84"""
        self.claude()
        self.write_log(LOG)
        os.chmod(self.sb.worklog, 0o555)  # the block cannot be written; reading still works
        self.addCleanup(os.chmod, self.sb.worklog, 0o755)
        self.assertFalse(os.access(self.sb.worklog, os.W_OK))
        self.cfg(briefing=True)
        self.sb.start_tracker()
        self.eventually(lambda: self.briefing()["status"] == "ok")
        self.assertEqual(self.briefing()["lines"], BRIEF_LINES)
        self.assertFalse(self.briefing()["running"])
        self.assertEqual(self.bj()["status"], "running")
        self.assertTrue(any("briefing commit failed: " in l for l in self.sb.tracker_log().splitlines()))
        self.sb.wait_polls(2)
        self.assertEqual((self.calls(), self.notices(), self.bj()["status"]), (1, [], "running"))  # no retry follows
        self.assertEqual(self.log_text(), LOG)

    def test_a_state_file_changed_inside_the_window_makes_it_busy_on_its_own(self):
        """Rules: R-MOD-21"""
        self.claude()
        path = self.write_state_file("widgets-state.md", "Next: merge.\n", utc(2026, 2, 20, 9, 0))
        self.start(log="", briefing_initiatives=[{"name": "Widgets", "file": path}])
        self.eventually(lambda: self.bj().get("status") == "skipped")  # changed before the window: quiet
        os.utime(path, (utc(2026, 3, 3, 11, 0), utc(2026, 3, 3, 11, 0)))
        self.move(utc(2026, 3, 4, 4, 0))
        self.wait_briefing_done(1)
        self.assertEqual(self.bj()["status"], "ok")
        self.assertIn("===== STATE FILE: Widgets (%s) =====\nNext: merge.\n" % path, self.sb.calls("claude")[0]["stdin"])

    def test_a_state_file_changed_exactly_at_the_end_of_the_window_counts_and_exactly_at_its_start_does_not(self):
        """Rules: R-MOD-21"""
        self.claude()
        path = self.write_state_file("widgets-state.md", "Next: merge.\n", MON)  # the first window starts at Monday's midnight
        self.start(log="", briefing_initiatives=[{"name": "Widgets", "file": path}])
        self.eventually(lambda: self.bj().get("status") == "skipped")
        self.assertEqual(self.calls(), 0)
        self.sb.stop_tracker()
        os.unlink(os.path.join(self.sb.state, "briefing.json"))
        os.utime(path, (DEFAULT_NOW, DEFAULT_NOW))  # exactly the moment the run starts
        self.sb.start_tracker()
        self.wait_briefing_done(1)
        self.assertEqual(self.bj()["status"], "ok")

    def test_failures_retry_half_an_hour_apart_and_the_third_fails_with_one_silent_notification(self):
        """Rules: R-MOD-22, R-MOD-07"""
        self.claude("", code=1, stderr="boom\n")
        self.start()
        self.wait_briefing_done(1)
        self.assertEqual({k: self.bj()[k] for k in ("status", "error", "attempts", "next_attempt_at", "lines", "started_at")},
                         {"status": "retry", "error": "claude exited 1", "attempts": 1,
                          "next_attempt_at": DEFAULT_NOW + 1800, "lines": [], "started_at": None})
        b = self.briefing()
        self.assertEqual((b["status"], b["error"], b["running"]), ("retry", "claude exited 1", False))
        self.assertTrue(any("briefing: claude exited 1: boom" in l for l in self.sb.tracker_log().splitlines()))
        self.assertEqual(len([l for l in self.sb.tracker_log().splitlines() if "claude exited 1" in l]), 1)  # and no other line
        self.move(DEFAULT_NOW + 1799)
        self.assertEqual((self.calls(), self.attempts()), (1, 1))
        self.move(DEFAULT_NOW + 1800)
        self.wait_briefing_done(2)
        self.assertEqual((self.attempts(), self.bj()["status"], self.bj()["next_attempt_at"]), (2, "retry", DEFAULT_NOW + 3600))
        self.sb.wait_polls(2)  # an absence is only shown by waiting for polls after the event
        self.assertEqual(self.notices(), [])
        self.move(DEFAULT_NOW + 3600)
        self.wait_briefing_done(3)
        self.assertEqual((self.attempts(), self.bj()["status"], self.bj()["next_attempt_at"]), (3, "failed", None))
        self.eventually(lambda: self.notices())
        self.assertEqual(self.notices(), [("⚠️ Briefing failed", "claude exited 1", None)])
        self.assertEqual(self.sb.calls("osascript")[0]["argv"][:6], ["-e", "on run argv", "-e",
                         "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run"])
        self.move(DEFAULT_NOW + 7200)
        self.move(DEFAULT_NOW + 4 * 3600)
        self.assertEqual((self.calls(), self.attempts(), len(self.notices())), (3, 3, 1))
        self.assertEqual((self.briefing()["status"], self.briefing()["error"]), ("failed", "claude exited 1"))
        self.assertNotIn("Pick up here", self.log_text())

    def test_bad_output_is_one_attempt_with_two_calls(self):
        """Rules: R-MOD-22, R-MOD-09"""
        self.claude("Here you go:\n", code=0)
        self.start()
        self.wait_briefing_done(2)
        self.assertEqual((self.attempts(), self.bj()["status"]), (1, "retry"))
        self.assertEqual(self.bj()["error"], "output failed validation twice: line does not start with '- ': 'Here you go:'")
        self.assertEqual(self.calls(), 2)
        self.assertTrue(any("briefing output rejected (try 2): line does not start with '- ': 'Here you go:'" in l
                            for l in self.sb.tracker_log().splitlines()))

    def test_a_new_day_starts_with_no_attempts_and_no_error(self):
        """Rules: R-MOD-23"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 3, "status": "failed", "error": "yesterday's failure", "lines": ["- **Old:** x"]}))
        self.claude(delay=4)
        self.start(utc(2026, 3, 4, 4, 5), log=LOG + "\n## 2026-03-03 (Tue)\n- 12:00 · Tracker: Wrote more.\n")
        b = self.eventually(lambda: (lambda x: x if x["running"] else None)(self.briefing()))
        self.assertEqual((b["status"], b["error"], b["day"], b["lines"]), ("running", "", "2026-03-04", ["- **Old:** x"]))
        self.wait_briefing_done(1)
        self.assertEqual((self.attempts(), self.bj()["status"], self.bj()["error"]), (1, "ok", ""))

    def test_the_same_day_does_not_start_again_once_it_has_failed(self):
        """Rules: R-MOD-22, R-MOD-23"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 3, "status": "failed", "error": "claude exited 1"}))
        self.claude()
        self.start()
        self.quiet()
        self.assertEqual((self.calls(), self.attempts(), self.briefing()["status"]), (0, 3, "failed"))


class BriefingRefresh(ModelCase):
    def start(self, now=DEFAULT_NOW, log=LOG, **cfg):
        self.sb.set_now(now)
        if log:
            self.write_log(log)
        cfg.setdefault("briefing", True)
        self.cfg(**cfg)
        self.sb.start_tracker()

    def calls(self):
        return len(self.sb.calls("claude"))

    def test_refresh_answers_202_starts_an_uncounted_run_and_is_refused_while_one_is_out(self):
        """Rules: R-MOD-24"""
        self.claude(delay=6)
        self.start()
        self.eventually(lambda: self.briefing()["running"])
        status, body = self.post("/api/briefing/refresh")
        self.assertEqual((status, body), (409, {"error": "a briefing is already being written"}))
        self.wait_briefing_done(1)
        self.assertEqual(self.calls(), 1)  # the refused request started nothing
        self.claude_only(GOOD_BRIEF)
        status, body = self.post("/api/briefing/refresh")
        self.assertEqual((status, body), (202, {"ok": True}))
        self.wait_briefing_done(2)
        self.assertEqual(self.bj()["attempts"], 1)  # the click did not count

    def test_refresh_is_refused_with_404_while_the_briefing_is_off(self):
        """Rules: R-MOD-24"""
        self.claude()
        self.start(briefing=False)
        self.assertEqual(self.post("/api/briefing/refresh"), (404, {"error": "the briefing is turned off"}))
        self.quiet()
        self.assertEqual((self.calls(), self.bj(), self.briefing()["enabled"]), (0, {}, False))

    def test_a_refresh_after_the_days_briefing_replaces_the_lines_for_the_dashboard_only(self):
        """Rules: R-MOD-25"""
        self.claude()
        self.start()
        self.wait_briefing_done(1)
        before, text = self.bj(), self.log_text()
        self.claude_only("- **Widgets:** Promote release 1469.\n")
        self.move(utc(2026, 3, 3, 13, 12))
        self.assertEqual(self.post("/api/briefing/refresh"), (202, {"ok": True}))  # nothing new in the window, still called
        self.wait_briefing_done(2)
        after = self.bj()
        self.assertEqual(after["lines"], ["- **Widgets:** Promote release 1469."])
        self.assertEqual((after["status"], after["error"], after["refreshed_at"]), ("ok", "", utc(2026, 3, 3, 13, 12)))
        for k in ("started_at", "covers_from", "written_at", "attempts", "day", "next_attempt_at"):
            self.assertEqual(after[k], before[k], k)
        self.assertEqual(self.log_text(), text)
        self.assertIn("WINDOW: 2026-03-02 00:00 to 2026-03-03 13:12\n", self.sb.calls("claude")[1]["stdin"])
        b = self.briefing()
        self.assertEqual((b["lines"], b["refreshed_at"], b["written_at"]),
                         (["- **Widgets:** Promote release 1469."], utc(2026, 3, 3, 13, 12), before["written_at"]))

    def test_a_refresh_calls_the_model_even_when_nothing_new_was_logged_since_the_briefing(self):
        """Rules: R-MOD-25"""
        self.claude()
        self.start()
        self.wait_briefing_done(1)
        covers = self.bj()["covers_from"]
        # nothing in the work log is newer than the day's briefing, and no initiative file changed
        self.write_log("# Work log: March 2026\n\n## 2026-02-20 (Fri)\n- 09:00 · Tracker: Long ago.\n", "2026-03")
        self.assertTrue(covers > utc(2026, 2, 20, 9, 0))
        self.claude_only("- **Widgets:** Nothing new, still asked.\n")
        self.move(utc(2026, 3, 3, 13, 12))
        self.assertEqual(self.post("/api/briefing/refresh"), (202, {"ok": True}))
        self.wait_briefing_done(2)
        self.assertEqual(self.bj()["lines"], ["- **Widgets:** Nothing new, still asked."])
        self.assertEqual(self.bj()["refreshed_at"], utc(2026, 3, 3, 13, 12))

    def test_a_refresh_on_a_new_day_resets_the_attempts_and_the_error_of_the_old_day(self):
        """Rules: R-MOD-26"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-02", "attempts": 3, "status": "failed", "error": "claude exited 1", "lines": ["- **Old:** x"]}))
        self.claude(delay=4)
        self.start(utc(2026, 3, 3, 3, 0))  # before briefing_time: only the click starts a run
        self.assertEqual(self.post("/api/briefing/refresh"), (202, {"ok": True}))
        b = self.eventually(lambda: (lambda x: x if x["running"] else None)(self.briefing()))
        self.assertEqual((b["day"], b["error"], b["status"]), ("2026-03-03", "", "running"))
        self.assertEqual((self.bj()["attempts"], self.bj()["error"], self.bj()["day"]), (0, "", "2026-03-03"))
        self.wait_briefing_done(1)
        self.assertEqual((self.bj()["attempts"], self.bj()["status"], self.bj()["error"]), (0, "ok", ""))

    def test_a_failed_morning_refresh_after_the_time_reopens_a_skipped_day_with_a_counted_run(self):
        """Rules: R-MOD-27"""
        self.claude("", code=1)
        self.start(log="")  # nothing in the window: the morning run is skipped and counts as the day's run
        self.eventually(lambda: self.bj().get("status") == "skipped")
        self.assertEqual((self.calls(), self.bj()["attempts"]), (0, 1))
        self.assertEqual(self.post("/api/briefing/refresh"), (202, {"ok": True}))
        self.eventually(lambda: self.calls() == 1 and self.bj().get("attempts") == 2)  # the failed click, then a counted run
        self.wait_briefing_done()
        self.sb.wait_polls(2)
        self.assertEqual((self.bj()["status"], self.bj()["attempts"], self.calls()), ("skipped", 2, 1))  # window still empty

    def test_a_failed_morning_refresh_after_the_time_can_bring_the_day_to_failed_through_its_retry(self):
        """Rules: R-MOD-27, R-MOD-22"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 2, "status": "retry", "error": "claude exited 1",
             "next_attempt_at": DEFAULT_NOW + 9999}))
        self.claude("", code=1)
        self.start()
        self.assertEqual(self.post("/api/briefing/refresh"), (202, {"ok": True}))
        self.eventually(lambda: self.calls() == 2 and self.bj().get("status") == "failed")  # the click, then the third attempt
        self.eventually(lambda: self.notices())
        self.assertEqual(self.notices(), [("⚠️ Briefing failed", "claude exited 1", None)])
        self.assertEqual((self.bj()["attempts"], self.bj()["next_attempt_at"]), (3, None))
        self.sb.wait_polls(2)
        self.assertEqual((self.calls(), len(self.notices())), (2, 1))

    def test_a_failed_refresh_keeps_the_lines_sends_nothing_and_is_not_retried(self):
        """Rules: R-MOD-25"""
        self.claude()
        self.start()
        self.wait_briefing_done(1)
        before = self.bj()
        self.claude_only("", code=1)
        self.move(utc(2026, 3, 3, 13, 12))
        self.post("/api/briefing/refresh")
        self.wait_briefing_done(2)
        after = self.bj()
        self.assertEqual((after["lines"], after["status"], after["error"], after["refreshed_at"]),
                         (BRIEF_LINES, "ok", "claude exited 1", None))
        self.assertEqual((after["attempts"], after["next_attempt_at"]), (before["attempts"], None))
        self.move(utc(2026, 3, 3, 14, 12))
        self.move(utc(2026, 3, 3, 16, 0))
        self.sb.wait_polls(2)  # an absence is only shown by waiting for polls after the event
        self.assertEqual((self.calls(), self.notices()), (2, []))
        b = self.briefing()
        self.assertEqual((b["lines"], b["status"], b["error"]), (BRIEF_LINES, "ok", "claude exited 1"))
        # the next good run clears the error
        self.claude_only()
        self.post("/api/briefing/refresh")
        self.wait_briefing_done(3)
        self.assertEqual((self.bj()["error"], self.bj()["refreshed_at"]), ("", utc(2026, 3, 3, 16, 0)))

    def test_a_refresh_before_any_briefing_today_is_the_morning_run_even_before_the_time(self):
        """Rules: R-MOD-26"""
        self.claude()
        self.start(utc(2026, 3, 3, 3, 0), log="")  # nothing in the window: the call is made all the same
        self.assertEqual(self.post("/api/briefing/refresh"), (202, {"ok": True}))
        self.wait_briefing_done(1)
        t = utc(2026, 3, 3, 3, 0)
        self.assertEqual(self.bj(), {"attempts": 0, "covers_from": MON, "day": "2026-03-03", "error": "",
                                     "lines": BRIEF_LINES, "next_attempt_at": None, "refreshed_at": None,
                                     "started_at": t, "status": "ok", "written_at": t})
        self.assertEqual(self.log_text(), "# Work log: March 2026\n\n## 2026-03-03 (Tue)\n### Pick up here (03:00)\n" + GOOD_BRIEF)
        self.move(utc(2026, 3, 3, 4, 0))
        self.assertEqual(self.calls(), 1)  # the day's morning run is done

    def test_a_refresh_on_a_day_with_failed_attempts_does_not_reset_them(self):
        """Rules: R-MOD-26"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 2, "status": "retry", "error": "claude exited 1",
             "next_attempt_at": DEFAULT_NOW + 1800}))
        self.claude()
        self.start()
        self.post("/api/briefing/refresh")
        self.wait_briefing_done(1)
        self.assertEqual((self.bj()["attempts"], self.bj()["status"], self.bj()["error"]), (2, "ok", ""))
        self.assertIn("### Pick up here (10:00)\n", self.log_text())

    def test_a_failed_morning_refresh_leaves_the_scheduled_run_to_start_at_its_time(self):
        """Rules: R-MOD-27"""
        self.claude("", code=1)
        self.start(utc(2026, 3, 3, 3, 0))
        self.post("/api/briefing/refresh")
        self.wait_briefing_done(1)
        t = utc(2026, 3, 3, 3, 0)
        self.assertEqual({k: self.bj()[k] for k in ("status", "error", "attempts", "next_attempt_at", "day")},
                         {"status": "retry", "error": "claude exited 1", "attempts": 0, "next_attempt_at": t, "day": "2026-03-03"})
        self.sb.wait_polls(2)
        self.assertEqual((self.calls(), self.notices()), (1, []))  # not before the time
        self.claude_only()
        self.move(utc(2026, 3, 3, 4, 0))
        self.wait_briefing_done(2)
        self.assertEqual((self.bj()["status"], self.bj()["attempts"]), ("ok", 1))  # the scheduled run counted its own

    def test_a_failed_morning_refresh_with_every_attempt_used_is_failed_and_silent(self):
        """Rules: R-MOD-27"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 3, "status": "failed", "error": "old failure"}))
        self.claude("", code=2)
        self.start()
        self.post("/api/briefing/refresh")
        self.wait_briefing_done(1)
        self.assertEqual((self.bj()["status"], self.bj()["error"], self.bj()["attempts"], self.bj()["next_attempt_at"]),
                         ("failed", "claude exited 2", 3, DEFAULT_NOW))
        self.sb.wait_polls(2)
        self.assertEqual((self.calls(), self.notices()), (1, []))


class BriefingRestart(ModelCase):
    def test_a_run_cut_short_by_a_restart_counts_as_a_failed_attempt(self):
        """Rules: R-MOD-28"""
        self.write_log(LOG)
        self.claude(delay=30)
        self.cfg(briefing=True)
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.calls("claude"))
        self.assertEqual(self.bj()["status"], "running")
        self.sb.stop_tracker()
        self.assertEqual(self.bj()["status"], "running")
        self.claude_only()
        self.sb.start_tracker()
        self.assertEqual({k: self.bj()[k] for k in ("status", "error", "attempts", "next_attempt_at")},
                         {"status": "retry", "error": "the tracker restarted during a run", "attempts": 1,
                          "next_attempt_at": DEFAULT_NOW + 1800})
        b = self.briefing()
        self.assertEqual((b["status"], b["error"], b["running"]), ("retry", "the tracker restarted during a run", False))
        self.sb.wait_polls(2)  # an absence is only shown by waiting for polls after the event
        self.assertEqual(self.notices(), [])
        self.move(DEFAULT_NOW + 1800)
        self.wait_briefing_done(2)
        self.assertEqual((self.bj()["status"], self.bj()["attempts"]), ("ok", 2))

    def test_a_restart_after_the_third_attempt_fails_the_briefing_with_one_silent_notification(self):
        """Rules: R-MOD-28"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 3, "status": "running"}))
        self.write_log(LOG)
        self.claude()
        self.cfg(briefing=True)
        self.sb.start_tracker()
        self.eventually(lambda: self.notices())
        self.assertEqual(self.notices(), [("⚠️ Briefing failed", "the tracker restarted during a run", None)])
        self.assertEqual((self.bj()["status"], self.bj()["next_attempt_at"], len(self.sb.calls("claude"))), ("failed", None, 0))
        self.sb.wait_polls(2)
        self.assertEqual(len(self.notices()), 1)


class BriefingState(ModelCase):
    def test_a_state_file_that_is_not_an_object_is_no_file(self):
        """Rules: R-MOD-30"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), "[1, 2]")
        self.write_log(LOG)
        self.claude()
        self.cfg(briefing=True)
        self.sb.start_tracker()
        self.eventually(lambda: self.bj().get("status") == "ok")

    def test_odd_values_in_the_state_file_are_replaced_by_defaults(self):
        """Rules: R-MOD-30"""
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
            {"day": "2026-03-03", "status": "weird", "lines": "nope", "attempts": True, "bogus": 1, "error": "kept"}))
        self.write_log(LOG)
        self.claude("", code=1)
        self.cfg(briefing=True)
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        b = self.briefing()
        self.assertEqual((b["status"], b["lines"], b["error"], b["day"]), ("", [], "kept", "2026-03-03"))
        self.assertEqual(len(self.sb.calls("claude")), 0)  # a status of "" on today's date is not due
        self.sb.stop_tracker()
        for bad in (True, "2", 2.5, None, [1]):
            self.sb.reset_calls("claude")
            write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps(
                {"day": "2026-03-03", "status": "retry", "attempts": bad, "next_attempt_at": 0, "lines": ["- a", 5]}))
            self.sb.start_tracker()
            self.wait_briefing_done(1)
            self.assertEqual((self.bj()["attempts"], self.bj()["lines"]), (1, []), repr(bad))
            self.sb.stop_tracker()

    def test_input_that_cannot_be_read_fails_the_attempt_without_calling_the_model(self):
        """Rules: R-MOD-31"""
        write_atomic(os.path.join(self.sb.worklog, "2026-03.md"), "")
        with open(os.path.join(self.sb.worklog, "2026-03.md"), "wb") as f:
            f.write(b"# Work log\n\n## 2026-03-02 (Mon)\n- 14:00 \xff\xfe broken\n")
        self.claude()
        self.cfg(briefing=True)
        self.sb.start_tracker()
        self.wait_briefing_done()
        self.assertEqual(self.bj()["status"], "retry")
        self.assertTrue(self.bj()["error"].startswith("briefing failed: UnicodeDecodeError("), self.bj()["error"])
        self.assertEqual(len(self.sb.calls("claude")), 0)
        self.sb.wait_polls(2)  # an absence is only shown by waiting for polls after the event
        self.assertEqual(self.notices(), [])

    def test_the_preview_stops_with_a_traceback_on_input_that_cannot_be_read(self):
        """Rules: R-MOD-31
        Quirk: R-MOD-31"""
        path = os.path.join(self.sb.home, "bad.md")
        with open(path, "wb") as f:
            f.write(b"Next: \xff\n")
        self.cfg(briefing_initiatives=[{"name": "Bad", "file": path}])
        r = self.bin("briefing", "--show-input")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("UnicodeDecodeError", r.stderr)
        self.assertEqual(self.sb.calls("claude"), [])

    def test_the_standup_preview_stops_with_an_error_trace_on_a_record_that_cannot_be_read(self):
        """Rules: R-MOD-31
        Quirk: R-MOD-31"""
        self.write_log(mon(("14:00", "Tracker: Added a recap.")))
        d = os.path.join(self.sb.worklog, "records", "2026-03")
        os.makedirs(d)
        with open(os.path.join(d, "bad.md"), "wb") as f:
            f.write(b"---\ntitle: Bad \xff\nupdated: 2026-03-02 15:00\n---\n\nx\n")
        for mode in ("--show-input", "--dry-run"):
            r = self.bin("standup", mode)
            self.assertEqual((r.returncode, r.stdout), (1, ""), mode)
            self.assertIn("UnicodeDecodeError", r.stderr)
        self.assertEqual(self.sb.calls("claude"), [])

    def serve(self, body):
        """Answer every GET on the tracker's port with `body` (the tracker is not running)."""
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", self.sb.port), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def test_the_open_sessions_are_none_when_the_answer_is_not_json(self):
        """Rules: R-MOD-64"""
        self.write_log(LOG)
        self.serve("this is not json")
        r = self.bin("briefing", "--show-input")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("\nOPEN SESSIONS:\n(none)\n\n", r.stdout)

    def test_a_tracker_answer_that_is_json_but_not_an_object_with_sessions_stops_the_briefing_preview(self):
        """Rules: R-MOD-64
        Quirk: R-MOD-64"""
        self.write_log(LOG)
        self.serve("[]")
        r = self.bin("briefing", "--show-input")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("Traceback", r.stderr)


class Requests(ModelCase):
    """The three POST routes of this stage check the headers before anything else."""

    ROUTES = ("/api/briefing/refresh", "/api/standup/refresh", "/api/release-notes/prod")

    def raw(self, path, headers):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.sb.port, timeout=5)
        try:
            body = json.dumps({"repo": REPO, "ref": "v1"})
            conn.request("POST", path, body, dict({"Content-Type": "application/json"}, **headers))
            r = conn.getresponse()
            return r.status, json.loads(r.read())
        finally:
            conn.close()

    def test_a_bad_host_header_or_origin_is_refused_before_any_other_check(self):
        """Rules: R-MOD-32"""
        self.cfg()  # everything off: without the header checks these would answer 404
        self.sb.start_tracker()
        good = {"X-Agent-Tracker": "1"}
        for path in self.ROUTES:
            self.assertEqual(self.raw(path, {}), (403, {"error": "missing X-Agent-Tracker header"}), path)
            self.assertEqual(self.raw(path, {"X-Agent-Tracker": "0"}), (403, {"error": "missing X-Agent-Tracker header"}), path)
            self.assertEqual(self.raw(path, dict(good, Origin="http://evil.test")), (403, {"error": "foreign origin"}), path)
            self.assertEqual(self.raw(path, dict(good, Host="evil.test")), (403, {"error": "bad host"}), path)
        self.assertEqual(self.raw("/api/briefing/refresh", dict(good, Origin="http://127.0.0.1:%d" % self.sb.port))[0], 404)
        self.assertEqual(self.sb.calls("claude"), [])
        for name in ("briefing.json", "standup.json", "release-notes.json", "epics.json"):  # a refused request changes nothing
            self.assertFalse(os.path.exists(os.path.join(self.sb.state, name)), name)


class OpenSessions(ModelCase):
    def sessions(self):
        """Sessions A-G as hand-written facts; returns nothing, the tracker is not started yet."""
        t = DEFAULT_NOW
        for sid, title, summary in (("a", "Alpha", "Working on alpha."), ("b", "Bravo", ""), ("c", "Charlie", "Parked for now."),
                                    ("d", "Delta", "Low priority."), ("e", "Echo", "All done."), ("f", "Foxtrot", "Waited long."),
                                    ("g", "Zulu", "Same priority as Alpha."), ("h", "alpha", "Lower case sorts last.")):
            if sid == "e":
                self.put_session(sid, state="ended")
            elif sid == "f":
                self.put_session(sid, state="waiting", since=t - 4 * 3600)  # waited past orphan_business_hours
            else:
                self.put_session(sid, state="running")
            self.write_in("cc-" + sid, "title.txt", title + "\n")
            if summary:
                self.write_in("cc-" + sid, "summary.txt", summary + "\n")

    def section(self, text):
        return text.split("\nOPEN SESSIONS:\n", 1)[1].split("\n\nWORK-LOG ENTRIES", 1)[0].split("\n")

    def test_the_tracker_lists_open_sessions_with_unparked_first_then_priority_then_title(self):
        """Rules: R-MOD-17, R-MOD-64"""
        self.sessions()
        self.write_log(LOG)
        self.cfg(orphan_business_hours=0.5)
        self.sb.start_tracker()
        for sid, prio in (("b", "high"), ("d", "low")):
            self.assertEqual(self.post("/api/session/cc-%s/priority" % sid, {"priority": prio})[0], 200)
        self.assertEqual(self.post("/api/session/cc-c/park")[0], 200)
        rows = {r["key"]: r for r in self.sb.api_state()["sessions"]}
        self.assertEqual((rows["cc-e"]["section"], rows["cc-f"]["section"], rows["cc-c"]["section"]), ("done", "cleanup", "parked"))
        self.claude()
        self.cfg(orphan_business_hours=0.5, briefing=True)
        self.wait_briefing_done(1)
        engine = self.section(self.sb.calls("claude")[0]["stdin"])
        self.assertEqual(engine, ["- [high] Bravo: (no summary)", "- [medium] Alpha: Working on alpha.",
                                  "- [medium] Foxtrot: Waited long.", "- [medium] Zulu: Same priority as Alpha.",
                                  "- [medium] alpha: Lower case sorts last.", "- [low] Delta: Low priority.",
                                  "- [medium, parked] Charlie: Parked for now."])
        # the preview asks the running tracker and keeps the snapshot's order, with the done session left out
        order = [r["key"] for r in self.sb.api_state()["sessions"] if r["section"] != "done"]
        want = {"cc-a": "- [medium] Alpha: Working on alpha.", "cc-b": "- [high] Bravo: (no summary)",
                "cc-c": "- [medium, parked] Charlie: Parked for now.", "cc-d": "- [low] Delta: Low priority.",
                "cc-f": "- [medium] Foxtrot: Waited long.", "cc-g": "- [medium] Zulu: Same priority as Alpha.",
                "cc-h": "- [medium] alpha: Lower case sorts last."}
        r = self.bin("briefing", "--show-input")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.section(r.stdout), [want[k] for k in order])
        self.assertEqual(sorted(self.section(r.stdout)), sorted(engine))
        r = self.bin("standup", "--show-input")  # the recap's input has no sessions: it is still made
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_preview_has_no_sessions_when_no_tracker_answers(self):
        """Rules: R-MOD-64"""
        r = self.bin("briefing", "--show-input")
        self.assertEqual(self.section(r.stdout), ["(none)"])


# ---------------------------------------------------------------------------------------------------------------------
# The recap's input and the epic lookup, read through `bin/standup --show-input`.

E1 = ("ECHO-895", "Widgets platform")
E2 = ("ECHO-370", "Booking")


def epic_of(key, epic):
    """What acli answers for a ticket that sits in `epic` (a (key, name) pair)."""
    return issue(key, epic[0], epic[1])


def mon(*bullets):
    """A March work log with timed bullets on Monday 2 March; each bullet is `(HH:MM, body)`."""
    return "# Work log: March 2026\n\n## 2026-03-02 (Mon)\n" + "".join("- %s · %s\n" % b for b in bullets)


class StandupInput(ModelCase):
    def show(self, **kw):
        r = self.bin("standup", "--show-input", **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def since(self, now, **cfg):
        """The `Nothing logged since ...` answer for an empty work log at `now`: names the last standup."""
        self.sb.set_now(now)
        self.cfg(**cfg)
        r = self.bin("standup", "--show-input")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        m = re.match(r"Nothing logged since (.*)\.\n$", r.stdout)
        self.assertTrue(m, r.stdout)
        return m.group(1)

    def test_the_last_standup_is_the_latest_one_that_has_started_on_a_working_standup_day(self):
        """Rules: R-MOD-43, R-MOD-67"""
        for now, want in (
                (utc(2026, 3, 3, 10, 45), "Mon 2026-03-02 11:00"),
                (utc(2026, 3, 4, 10, 45), "Tue 2026-03-03 11:00"),
                (utc(2026, 3, 5, 10, 45), "Tue 2026-03-03 11:00"),
                (utc(2026, 3, 6, 10, 45), "Thu 2026-03-05 11:00"),
                (utc(2026, 3, 7, 18, 0), "Thu 2026-03-05 11:00"),
                (utc(2026, 3, 9, 10, 45), "Thu 2026-03-05 11:00"),
                (utc(2026, 3, 10, 10, 59, 59), "Mon 2026-03-09 11:00"),
                (utc(2026, 3, 10, 11, 0, 0), "Tue 2026-03-10 11:00"),
                (utc(2026, 3, 10, 13, 0, 0), "Tue 2026-03-10 11:00")):
            self.assertEqual(self.since(now), want, stamp(now))

    def test_a_holiday_standup_is_skipped_and_other_days_and_times_can_be_set(self):
        """Rules: R-MOD-43"""
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-03-05\n")
        self.assertEqual(self.since(utc(2026, 3, 6, 10, 45)), "Tue 2026-03-03 11:00")
        self.assertEqual(self.since(utc(2026, 3, 9, 10, 45)), "Tue 2026-03-03 11:00")
        os.unlink(os.path.join(self.sb.state, "holidays.txt"))
        self.assertEqual(self.since(utc(2026, 3, 6, 10, 45), standup_days=[0]), "Mon 2026-03-02 11:00")
        self.assertEqual(self.since(utc(2026, 3, 10, 9, 29), standup_time="09:30"), "Mon 2026-03-09 09:30")
        self.assertEqual(self.since(utc(2026, 3, 10, 9, 30), standup_time="09:30"), "Tue 2026-03-10 09:30")
        self.assertEqual(self.since(utc(2026, 3, 10, 10, 0), standup_time="25:00"), "Tue 2026-03-10 04:00")  # unusable time

    def test_with_no_standup_day_in_60_days_the_last_standup_is_seven_days_back_at_the_time(self):
        """Rules: R-MOD-43"""
        self.assertEqual(self.since(utc(2026, 3, 10, 10, 45), standup_days=[5]), "Tue 2026-03-03 11:00")  # Saturdays are off
        self.assertEqual(self.since(utc(2026, 3, 10, 10, 45), standup_days=[5], workdays=[0, 1, 2, 3, 4, 5]),
                         "Sat 2026-03-07 11:00")

    def test_a_standup_59_days_back_is_found_and_one_60_days_back_is_not(self):
        """Rules: R-MOD-43"""
        now = utc(2026, 3, 10, 10, 45)
        day = lambda k: datetime.fromtimestamp(now - k * DAY, timezone.utc).strftime("%Y-%m-%d")
        weekday = datetime.fromtimestamp(now - 59 * DAY, timezone.utc).weekday()
        for last, want in ((52, "Sat 2026-01-10 11:00"), (59, "Tue 2026-03-03 11:00")):  # offsets 3, 10 ... `last` are holidays
            write_atomic(os.path.join(self.sb.state, "holidays.txt"), "".join(day(k) + "\n" for k in range(3, last + 1, 7)))
            self.assertEqual(self.since(now, standup_days=[weekday], workdays=[0, 1, 2, 3, 4, 5, 6]), want)
        weekday = datetime.fromtimestamp(now - 60 * DAY, timezone.utc).weekday()  # only 60 days back: out of reach
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "".join(day(k) + "\n" for k in range(4, 60, 7)))
        self.assertEqual(self.since(now, standup_days=[weekday], workdays=[0, 1, 2, 3, 4, 5, 6]), "Tue 2026-03-03 11:00")

    def test_items_are_the_work_log_lines_then_the_records_of_the_window(self):
        """Rules: R-MOD-45"""
        self.write_log(mon(
            ("10:59", "Shop cutover (ECHO-194): Before the standup."),
            ("11:30", "Shop cutover (ECHO-194): Merged the cutover PR."),
            ("12:00", "Shop cutover (ECHO-194): Finished."),
            ("12:01", "Finished: Some untitled session"),
            ("12:02", "Tracker: Finished. Shipped the recap. (record: records/2026-03/x.md)"),
            ("12:03", "Finished."),
            ("12:04", "Tracker: mid (record: a) trailing words"),
            ("12:05", "Tracker: Finished. (record: records/2026-03/y.md)")))
        body = ("Shipped the route. " * 200).strip()
        self.write_record("long.md", "title: Calendar route operation\nupdated: 2026-03-02 15:00\noutcome: shipped\n"
                                     "tickets: [ECHO-195, ECHO-202]", body)
        self.write_record("plain.md", "title: ECHO-777 tracking\nupdated: 2026-03-02 16:00", "x" * 1500)
        self.write_record("early.md", "title: Before\nupdated: 2026-03-02 10:00", "Not in the window.")
        self.cfg(standup_jira_projects=["ECHO"])
        self.acli_answers({"ECHO-194": epic_of("ECHO-194", E1), "ECHO-195": epic_of("ECHO-195", E2)}, default=issue("X"))
        text = self.show()
        body_cut = body[:1500].rstrip() + " [truncated]"
        self.assertEqual(text.split("\nEPICS (in this order):\n", 1)[1],
                         "1. Booking\n2. Widgets platform\n\n"
                         "===== EPIC: Booking =====\n"
                         "[record: Calendar route operation, shipped, updated 2026-03-02 15:00]\n" + body_cut + "\n\n"
                         "===== EPIC: Widgets platform =====\n"
                         "2026-03-02 11:30 · Shop cutover (ECHO-194): Merged the cutover PR.\n\n"
                         "===== NO EPIC =====\n"
                         "2026-03-02 12:02 · Tracker: Finished. Shipped the recap.\n"
                         "2026-03-02 12:03 · Finished.\n"
                         "2026-03-02 12:04 · Tracker: mid\n"
                         "2026-03-02 12:05 · Tracker: Finished.\n"
                         "[record: ECHO-777 tracking, ?, updated 2026-03-02 16:00]\n" + "x" * 1500 + "\n")
        keys = [c["argv"][3] for c in self.sb.calls("acli")]
        self.assertEqual(keys, ["ECHO-194", "ECHO-195", "ECHO-202", "ECHO-777"])  # lines first, then records' tickets, title

    def test_an_item_belongs_to_the_epic_of_its_first_key_that_has_one_and_epics_are_ordered_by_key(self):
        """Rules: R-MOD-46"""
        self.write_log(mon(("11:10", "First (ECHO-1): one."), ("11:20", "Second (ECHO-2, ECHO-3): two."),
                           ("11:30", "Third (ECHO-4, ECHO-1): three."), ("11:40", "Fourth (ALPHA-5): four."),
                           ("11:50", "Fifth: no ticket."), ("12:00", "Sixth (ECHO-1): six.")))
        self.cfg(standup_jira_projects=["ECHO", "ALPHA"])
        self.acli_answers({"ECHO-1": epic_of("ECHO-1", ("ECHO-1000", "Thousand")), "ECHO-2": issue("ECHO-2"),
                           "ECHO-3": epic_of("ECHO-3", ("ECHO-999", "Nine")), "ECHO-4": epic_of("ECHO-4", ("ECHO-999", "Nine")),
                           "ALPHA-5": epic_of("ALPHA-5", ("ALPHA-9", "Alpha epic"))})
        text = self.show()
        self.assertEqual(text.split("\nEPICS (in this order):\n", 1)[1],
                         "1. Alpha epic\n2. Nine\n3. Thousand\n\n"
                         "===== EPIC: Alpha epic =====\n2026-03-02 11:40 · Fourth (ALPHA-5): four.\n\n"
                         "===== EPIC: Nine =====\n2026-03-02 11:20 · Second (ECHO-2, ECHO-3): two.\n"
                         "2026-03-02 11:30 · Third (ECHO-4, ECHO-1): three.\n\n"
                         "===== EPIC: Thousand =====\n2026-03-02 11:10 · First (ECHO-1): one.\n"
                         "2026-03-02 12:00 · Sixth (ECHO-1): six.\n\n"
                         "===== NO EPIC =====\n2026-03-02 11:50 · Fifth: no ticket.\n")

    def test_the_input_begins_with_the_prompt_word_for_word(self):
        """Rules: R-MOD-47"""
        self.write_log(mon(("12:00", "Tracker: Added a recap.")))
        self.assertTrue(self.show().startswith(spec_block("The standup prompt") + "\n\nLAST STANDUP: "))

    def test_the_input_has_the_headings_epics_and_items_in_order(self):
        """Rules: R-MOD-48"""
        self.write_log(mon(("14:00", "Widget loader (ECHO-123): Wrote the retry."),
                           ("16:30", "Widget loader (ECHO-123): Finished. The widget loader now retries once. "
                                     "(record: records/2026-03/2026-03-02-widget-loader-0b9c1f3e.md)"),
                           ("17:00", "Tracker: Added a recap.")))
        self.write_record("2026-03-02-widget-loader-0b9c1f3e.md",
                          "title: Widget loader\nupdated: 2026-03-02 16:30\noutcome: shipped\ntickets: [ECHO-123]",
                          "The widget loader now retries once.")
        self.cfg(standup_jira_projects=["ECHO"], prompt_rules=["Name no customers."])
        self.sb.set_now(utc(2026, 3, 3, 10, 50))
        self.acli_answers({"ECHO-123": epic_of("ECHO-123", E1)})
        expected = (spec_block("The standup prompt") + "\n- Name no customers.\n\n"
                    "LAST STANDUP: Mon 2026-03-02 11:00\nWINDOW: 2026-03-02 11:00 to 2026-03-03 10:50\n\n"
                    "EPICS (in this order):\n1. Widgets platform\n\n"
                    "===== EPIC: Widgets platform =====\n"
                    "2026-03-02 14:00 · Widget loader (ECHO-123): Wrote the retry.\n"
                    "2026-03-02 16:30 · Widget loader (ECHO-123): Finished. The widget loader now retries once.\n"
                    "[record: Widget loader, shipped, updated 2026-03-02 16:30]\nThe widget loader now retries once.\n\n"
                    "===== NO EPIC =====\n2026-03-02 17:00 · Tracker: Added a recap.\n")
        self.assertEqual(self.show(), expected)
        self.assertNotIn("ECHO-895", expected)  # epic keys are not shown

    def test_with_no_epic_or_no_other_item_the_sections_say_none_and_a_failed_lookup_is_noted(self):
        """Rules: R-MOD-48, R-MOD-58"""
        self.write_log(mon(("14:00", "Widget loader (ECHO-123): Wrote the retry.")))
        self.cfg(standup_jira_projects=["ECHO"])
        self.sb.answer("acli", ["view"], stderr="boom\n", code=1)
        r = self.bin("standup", "--show-input")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-123: acli exit 1: boom\n")
        self.assertEqual(r.stdout.split("\nLAST STANDUP: ", 1)[1],
                         "Mon 2026-03-02 11:00\nWINDOW: 2026-03-02 11:00 to 2026-03-03 10:00\n\nEPICS (in this order):\n(none)\n\n"
                         "NOTE: the epic lookup was incomplete (Jira lookup failed for ECHO-123: acli exit 1: boom), "
                         "so some epic work may sit under NO EPIC.\n\n"
                         "===== NO EPIC =====\n2026-03-02 14:00 · Widget loader (ECHO-123): Wrote the retry.\n")
        self.sb.reset_answers("acli")
        self.acli_answers({"ECHO-123": epic_of("ECHO-123", E1)})
        r = self.bin("standup", "--show-input")
        self.assertTrue(r.stdout.endswith("\n\n===== EPIC: Widgets platform =====\n2026-03-02 14:00 · Widget loader (ECHO-123): "
                                          "Wrote the retry.\n\n===== NO EPIC =====\n(none)\n"), r.stdout[-300:])
        self.assertNotIn("NOTE:", r.stdout)

    def test_with_no_ticket_key_no_lookup_is_made_and_acli_need_not_exist(self):
        """Rules: R-MOD-59"""
        self.write_log(mon(("14:00", "Widget loader (ECHO-123): Wrote the retry."), ("15:00", "Tracker: No key here.")))
        self.cfg(standup_jira_projects=[])
        text = self.show()
        self.assertEqual((self.sb.calls("acli"), "NOTE:" in text), ([], False))
        self.assertIn("===== NO EPIC =====\n2026-03-02 14:00 · Widget loader (ECHO-123): Wrote the retry.\n", text)
        self.cfg(standup_jira_projects=["ECHO"], acli_path=os.path.join(self.sb.home, "missing"))
        self.write_log(mon(("15:00", "Tracker: No key here.")))  # no key in the window: acli is not even looked for
        r = self.bin("standup", "--show-input")
        self.assertEqual((r.returncode, r.stderr, self.sb.calls("acli")), (0, "", []))
        self.assertNotIn("NOTE:", r.stdout)

    def test_the_preview_says_so_when_nothing_was_logged_since_the_last_standup(self):
        """Rules: R-MOD-67"""
        self.write_log(mon(("10:59", "Tracker: Before the standup.")))
        self.cfg(standup_jira_projects=["ECHO"])
        for mode in ("--show-input", "--dry-run"):
            r = self.bin("standup", mode)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "Nothing logged since Mon 2026-03-02 11:00.\n", ""))
        self.assertEqual((self.sb.calls("claude"), self.sb.calls("acli")), ([], []))


class EpicLookup(ModelCase):
    """The ticket-to-epic lookup, seen through `bin/standup --show-input` (one work-log bullet per ticket key)."""

    def ask(self, *keys, projects=("ECHO",), cache=None, timeout=None, **cfg):
        """Run the preview over a log with one bullet per key; return (result, {key: epic name or ''}, acli calls)."""
        self.write_log(mon(*[("%02d:%02d" % (11 + (i + 1) // 60, (i + 1) % 60), "Work (%s): done." % k)
                             for i, k in enumerate(keys)]))
        self.cfg(standup_jira_projects=list(projects), **cfg)
        if cache is not None:
            write_atomic(os.path.join(self.sb.state, "epics.json"), json.dumps(cache) if not isinstance(cache, str) else cache)
        r = self.bin("standup", "--show-input", **({} if timeout is None else {"timeout": timeout}))
        self.assertEqual(r.returncode, 0, r.stderr)
        found, heading = {}, None
        for line in r.stdout.split("\n"):
            m = re.match(r"===== (EPIC: (.*)|NO EPIC) =====$", line)
            if m:
                heading = m.group(2) or ""
            m = re.search(r"Work \((.*?)\): done\.", line)
            if m:
                found[m.group(1)] = heading
        return r, found, [c["argv"][3] for c in self.sb.calls("acli")]

    def age(self, seconds):
        return self.sb.now - seconds

    def test_keys_are_whole_words_of_the_configured_projects_found_once_in_the_order_seen(self):
        """Rules: R-MOD-33"""
        self.write_log(mon(("12:00", "One (ECHO-2, ECHO-1, ECHO-2): a. SHA-256 and A-5 and echo-9 and _ECHO-7 and ECHO-8_ "
                                     "and ECHO-9x and xECHO-10 and E2E-5 and ECHO-207/209 and ECHO-007."),
                           ("12:01", "Two: ECHO-1 again, ALPHA-4 and ECHOES-3; (ECHO-5) ECHO-6,")))
        self.cfg(standup_jira_projects=["ECHO", "E2E"])
        self.acli_answers({}, default=issue("X"))
        r = self.bin("standup", "--show-input")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c["argv"][3] for c in self.sb.calls("acli")],
                         ["ECHO-2", "ECHO-1", "E2E-5", "ECHO-207", "ECHO-007", "ECHO-5", "ECHO-6"])

    def test_each_key_is_asked_with_the_acli_command_in_the_home_folder_with_its_directory_first_on_path(self):
        """Rules: R-MOD-34"""
        program, folder = self.tool_elsewhere("acli")
        self.ask("ECHO-1", acli_path=program)
        calls = self.sb.calls("acli")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"], ["jira", "workitem", "view", "ECHO-1", "--fields", "summary,parent,issuetype", "--json"])
        self.assertEqual(calls[0]["env"]["PATH"], folder + ":" + self.sb.env["PATH"])  # the folder is not on PATH otherwise
        self.assertEqual(os.path.realpath(calls[0]["cwd"]), os.path.realpath(self.sb.home))
        for env, unset, tail in (({}, ["PATH"], "/usr/bin:/bin"), ({"PATH": ""}, [], "/usr/bin:/bin")):
            self.sb.reset_calls("acli")
            r = self.bin("standup", "--show-input", env=env, unset=unset)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.sb.calls("acli")[0]["env"]["PATH"], folder + ":" + tail)

    def test_an_issue_is_an_epic_has_an_epic_as_parent_or_has_none(self):
        """Rules: R-MOD-35"""
        names = {
            "ECHO-1": issue("ECHO-1", level=1, summary="Own epic"),
            "ECHO-2": issue("ECHO-2", level=1, summary=""),
            "ECHO-3": issue("ECHO-3", "ECHO-30", "Parent epic", level=0),
            "ECHO-4": issue("ECHO-4", "ECHO-40", "", level=0),
            "ECHO-5": issue("ECHO-5", "ECHO-50", "Not an epic", level=0, parent_level=0),
            "ECHO-6": issue("ECHO-6", "ECHO-60", "Too high", level=0, parent_level=2),
            "ECHO-7": issue("ECHO-7"),
            "ECHO-8": issue("ECHO-8", "ECHO-80", "Direct", level=-1),
            "ECHO-9": {"key": "ECHO-9", "fields": None},
            "ECHO-10": {"key": "ECHO-10"},
        }
        self.acli_answers(names)
        r, found, calls = self.ask(*names)
        self.assertEqual(found, {"ECHO-1": "Own epic", "ECHO-2": "ECHO-2", "ECHO-3": "Parent epic", "ECHO-4": "ECHO-40",
                                 "ECHO-5": "", "ECHO-6": "", "ECHO-7": "", "ECHO-8": "Direct", "ECHO-9": "", "ECHO-10": ""})
        self.assertEqual(calls, list(names))  # one call each: an epic-parent needs no second one

    def test_a_subtask_takes_the_epic_of_its_parent_and_a_subtask_of_a_subtask_has_none(self):
        """Rules: R-MOD-35"""
        self.acli_answers({
            "ECHO-1": issue("ECHO-1", "ECHO-2", "Parent task", level=-1, parent_level=0),
            "ECHO-2": issue("ECHO-2", "ECHO-3", "Booking epic", level=0),
            "ECHO-4": issue("ECHO-4", "ECHO-5", "Parent subtask", level=-1, parent_level=-1),
            "ECHO-5": issue("ECHO-5", "ECHO-6", "Deeper", level=-1, parent_level=0),
            "ECHO-6": issue("ECHO-6", "ECHO-7", "Real epic", level=0),
            "ECHO-8": issue("ECHO-8", level=-1),
            "ECHO-9": issue("ECHO-9", "ECHO-10", "Gone", level=-1, parent_level=0)})
        self.sb.answer("acli", ["view ECHO-10 "], stderr="Issue does not exist\n", code=1)
        r, found, calls = self.ask("ECHO-1", "ECHO-4", "ECHO-8", "ECHO-9")
        self.assertEqual(found, {"ECHO-1": "Booking epic", "ECHO-4": "", "ECHO-8": "", "ECHO-9": ""})
        self.assertEqual(calls, ["ECHO-1", "ECHO-2", "ECHO-4", "ECHO-5", "ECHO-8", "ECHO-9", "ECHO-10"])
        self.assertNotIn("NOTE:", r.stdout)

    def test_an_answer_that_is_not_one_json_object_is_a_failure(self):
        """Rules: R-MOD-35, R-MOD-39"""
        for text, why in (("hello", "acli output was not JSON"), ("", "acli output was not JSON"),
                          ("[1, 2]", "acli output was not an object"), ("null", "acli output was not an object"),
                          ('"x"', "acli output was not an object")):
            self.sb.reset_answers("acli")
            self.acli_answers({"ECHO-1": text})
            r, found, calls = self.ask("ECHO-1")
            self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-1: %s\n" % why, text)
            self.assertEqual(found, {"ECHO-1": ""})

    def test_an_answer_is_used_again_for_the_cache_days_and_one_without_an_epic_for_one_day(self):
        """Rules: R-MOD-36, R-MOD-37"""
        epic = lambda age, name="Cached epic", key="ECHO-90": {"at": self.age(age), "epic": key, "name": name}
        none = lambda age: {"at": self.age(age), "epic": "", "name": ""}
        self.acli_answers({}, default=issue("X", level=1, summary="Fresh epic"))
        r, found, calls = self.ask("ECHO-1", "ECHO-2", "ECHO-3", "ECHO-4", "ECHO-5", "ECHO-6", "ECHO-7", "ECHO-8", cache={
            "ECHO-1": epic(7 * DAY - 1), "ECHO-2": epic(7 * DAY), "ECHO-3": none(DAY - 1), "ECHO-4": none(DAY),
            "ECHO-5": epic(0, "", "ECHO-91"), "ECHO-6": epic(2 * DAY, "Two days old", "ECHO-92"), "ECHO-7": none(0), "ECHO-8": epic(-100)})
        self.assertEqual(calls, ["ECHO-2", "ECHO-4"])
        self.assertEqual(found, {"ECHO-1": "Cached epic", "ECHO-2": "Fresh epic", "ECHO-3": "", "ECHO-4": "Fresh epic",
                                 "ECHO-5": "ECHO-91", "ECHO-6": "Two days old", "ECHO-7": "", "ECHO-8": "Cached epic"})

    def test_epic_cache_days_sets_the_age_an_epic_answer_is_kept_and_a_negative_number_counts_as_0(self):
        """Rules: R-MOD-36, R-MOD-37"""
        self.acli_answers({}, default=issue("X", level=1, summary="Fresh epic"))
        def cache():
            c = {k: {"at": self.age(a), "epic": "ECHO-90", "name": "Cached epic"}
                 for k, a in (("ECHO-1", 2 * DAY - 1), ("ECHO-2", 2 * DAY), ("ECHO-3", 0))}
            c["ECHO-4"] = {"at": self.age(10), "epic": "", "name": ""}  # no epic: kept one day whatever epic_cache_days says
            return c
        for days, asked in ((2, ["ECHO-2"]), (0, ["ECHO-1", "ECHO-2", "ECHO-3"]), (-5, ["ECHO-1", "ECHO-2", "ECHO-3"]),
                            (30, [])):
            self.sb.reset_calls("acli")
            r, found, calls = self.ask("ECHO-1", "ECHO-2", "ECHO-3", "ECHO-4", cache=cache(), epic_cache_days=days)
            self.assertEqual(calls, asked, "epic_cache_days %s" % days)

    def test_an_epic_answer_is_kept_7_days_when_the_config_does_not_say(self):
        """Rules: R-MOD-37"""
        self.acli_answers({}, default=issue("X", level=1, summary="Fresh epic"))
        r, found, calls = self.ask("ECHO-1", "ECHO-2", cache={
            "ECHO-1": {"at": self.age(7 * DAY - 1), "epic": "ECHO-90", "name": "n"},
            "ECHO-2": {"at": self.age(7 * DAY), "epic": "ECHO-90", "name": "n"}})
        self.assertEqual(calls, ["ECHO-2"])

    def test_cache_entries_of_another_shape_are_ignored_and_a_file_that_is_not_an_object_is_empty(self):
        """Rules: R-MOD-36"""
        self.acli_answers({}, default=issue("X", level=1, summary="Fresh epic"))
        at = self.age(10)
        cache = {"ECHO-1": {"at": "x", "epic": "ECHO-90", "name": "n"}, "ECHO-2": {"at": True, "epic": "ECHO-90", "name": "n"},
                 "ECHO-3": {"at": at, "epic": 5, "name": "n"}, "ECHO-4": [at, "ECHO-90"], "ECHO-5": {"epic": "ECHO-90"},
                 "ECHO-6": "ECHO-90", "ECHO-7": {"at": at, "epic": "ECHO-90", "name": "kept"}, "ECHO-8": None}
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 9)], cache=cache)
        self.assertEqual(calls, ["ECHO-%d" % n for n in (1, 2, 3, 4, 5, 6, 8)])
        self.assertEqual(found["ECHO-7"], "kept")
        for text in ("[1, 2]", "not json", '"x"'):
            self.sb.reset_calls("acli")
            r, found, calls = self.ask("ECHO-1", cache=text)
            self.assertEqual((calls, found), (["ECHO-1"], {"ECHO-1": "Fresh epic"}), text)

    def test_the_command_line_tool_reads_the_cache_and_never_writes_it(self):
        """Rules: R-MOD-42"""
        self.acli_answers({}, default=issue("X", level=1, summary="Fresh epic"))
        self.ask("ECHO-1", "ECHO-2", cache={"ECHO-2": {"at": self.age(5), "epic": "ECHO-90", "name": "kept"}})
        self.assertEqual(read_json(os.path.join(self.sb.state, "epics.json"), None),
                         {"ECHO-2": {"at": self.age(5), "epic": "ECHO-90", "name": "kept"}})
        os.unlink(os.path.join(self.sb.state, "epics.json"))
        self.ask("ECHO-1")
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, "epics.json")))

    def test_an_issue_that_does_not_exist_is_no_epic_and_no_failure(self):
        """Rules: R-MOD-38"""
        texts = (("Issue does not exist or you do not have permission", ""), ("", "ISSUE NOT FOUND"),
                 ("error: workitem not found", ""), ("", "Work Item Not Found"), ("x\n  issue   not\nfound", ""))
        keys = ["ECHO-%d" % (i + 1) for i in range(len(texts))]
        for key, (err, out) in zip(keys, texts):
            self.sb.answer("acli", ["view %s " % key], stdout=out, stderr=err, code=1)
        r, found, calls = self.ask(*keys[:4])
        self.assertEqual((calls, r.stderr), (keys[:4], ""))
        self.assertNotIn("NOTE:", r.stdout)
        # a line break is a whitespace run like another: the words are matched as one string with single spaces
        self.sb.reset_calls("acli")
        r, found, calls = self.ask(keys[4])
        self.assertEqual((calls, r.stderr), (keys[4:], ""))
        # the words are looked for in the first 200 characters of the stderr and stdout text only
        self.sb.reset_answers("acli")
        self.sb.answer("acli", ["view"], stderr="x" * 210 + " Issue does not exist", code=1)
        r, found, calls = self.ask("ECHO-1")
        self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-1: acli exit 1: " + "x" * 200 + "\n")
        # only a failing exit counts: the same words with exit 0 are an answer that is not JSON
        self.sb.reset_answers("acli")
        self.sb.answer("acli", ["view"], stdout="Issue not found", code=0)
        r, found, calls = self.ask("ECHO-1")
        self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-1: acli output was not JSON\n")

    def test_failures_are_described_by_the_exit_status_and_the_first_200_characters_of_the_output(self):
        """Rules: R-MOD-39"""
        self.sb.answer("acli", ["view ECHO-1 "], stderr="  boom\n\tsecond   line  \n", stdout="out\n", code=7)
        r, found, calls = self.ask("ECHO-1")
        self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-1: acli exit 7: boom second line out\n")
        self.assertIn("NOTE: the epic lookup was incomplete (Jira lookup failed for ECHO-1: acli exit 7: boom second line out)",
                      r.stdout)
        self.sb.reset_answers("acli")
        self.sb.answer("acli", ["view"], stderr="e" * 150 + " " + "f" * 150, code=2)
        r, found, calls = self.ask("ECHO-1")
        self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-1: acli exit 2: %s %s\n" % ("e" * 150, "f" * 49))
        self.sb.reset_answers("acli")
        self.sb.answer("acli", ["view"], stderr="", stdout="", code=9)
        r, found, calls = self.ask("ECHO-1")
        self.assertEqual(r.stderr, "epic lookup: Jira lookup failed for ECHO-1: acli exit 9: \n")

    def test_a_program_that_cannot_run_is_a_failure_described_as_not_able_to_run(self):
        """Rules: R-MOD-39"""
        bad = os.path.join(self.sb.home, "acli-not-a-program")
        write_atomic(bad, "this is not a program\n")
        os.chmod(bad, 0o755)
        r, found, calls = self.ask("ECHO-1", acli_path=bad)
        self.assertTrue(r.stderr.startswith("epic lookup: Jira lookup failed for ECHO-1: acli failed to run: "), r.stderr)
        self.assertEqual(found, {"ECHO-1": ""})

    def test_three_failures_in_a_row_stop_the_lookup_and_a_success_or_not_found_resets_the_count(self):
        """Rules: R-MOD-39"""
        self.sb.answer("acli", ["view"], stderr="down", code=1)
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 7)])
        self.assertEqual(calls, ["ECHO-1", "ECHO-2", "ECHO-3"])
        self.assertEqual(r.stderr, "".join("epic lookup: Jira lookup failed for ECHO-%d: acli exit 1: down\n" % n for n in (1, 2, 3)))
        self.assertIn("(Jira lookup failed for ECHO-3: acli exit 1: down)", r.stdout)
        self.assertEqual(set(found.values()), {""})
        # a success (or a not-found) between the failures starts the count again; the error is the last failure's
        self.sb.reset_answers("acli")
        self.sb.reset_calls("acli")
        self.sb.answer("acli", ["view ECHO-6 "], stderr="Issue not found", code=1)
        self.acli_answers({"ECHO-3": issue("ECHO-3", level=1, summary="Good")})
        self.sb.answer("acli", ["view"], stderr="down", code=1)
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 9)])
        self.assertEqual(calls, ["ECHO-1", "ECHO-2", "ECHO-3", "ECHO-4", "ECHO-5", "ECHO-6", "ECHO-7", "ECHO-8"])
        self.assertEqual(found["ECHO-3"], "Good")
        self.assertIn("(Jira lookup failed for ECHO-8: acli exit 1: down)", r.stdout)

    def test_an_earlier_failure_stays_the_error_when_later_keys_succeed(self):
        """Rules: R-MOD-39"""
        self.acli_answers({"ECHO-2": issue("ECHO-2", level=1, summary="Good")})
        self.sb.answer("acli", ["view"], stderr="down", code=1)
        r, found, calls = self.ask("ECHO-1", "ECHO-2")
        self.assertEqual(found, {"ECHO-1": "", "ECHO-2": "Good"})
        self.assertIn("(Jira lookup failed for ECHO-1: acli exit 1: down)", r.stdout)

    def test_a_lookup_makes_at_most_80_calls(self):
        """Rules: R-MOD-40"""
        # timeout=90: 80 fake `acli` calls take ~27 s of waiting on child processes, which times out the default 30 s under load
        self.acli_answers({}, default=issue("X"))
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 81)], timeout=90)
        self.assertEqual((len(calls), "NOTE:" in r.stdout, r.stderr), (80, False, ""))
        self.sb.reset_calls("acli")
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 86)], timeout=90)
        self.assertEqual(calls, ["ECHO-%d" % n for n in range(1, 81)])
        self.assertIn("NOTE: the epic lookup was incomplete (stopped after 80 Jira lookups)", r.stdout)
        self.assertEqual(r.stderr, "")  # only a key that failed is printed on standard error
        # answers from the cache cost nothing
        self.sb.reset_calls("acli")
        cache = {"ECHO-%d" % n: {"at": self.age(5), "epic": "ECHO-90", "name": "kept"} for n in range(1, 11)}
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 91)], cache=cache, timeout=90)
        self.assertEqual(calls, ["ECHO-%d" % n for n in range(11, 91)])
        self.assertNotIn("NOTE:", r.stdout)

    def test_a_failure_before_the_cap_keeps_its_own_error(self):
        """Rules: R-MOD-40"""
        self.sb.answer("acli", ["view ECHO-2 "], stderr="down", code=1)
        self.acli_answers({}, default=issue("X"))
        r, found, calls = self.ask(*["ECHO-%d" % n for n in range(1, 83)])
        self.assertEqual(len(calls), 80)
        self.assertIn("(Jira lookup failed for ECHO-2: acli exit 1: down)", r.stdout)

    def test_with_no_acli_nothing_is_run_and_the_cache_still_answers(self):
        """Rules: R-MOD-41"""
        missing = os.path.join(self.sb.home, "no-acli")
        cache = {"ECHO-1": {"at": self.age(5), "epic": "ECHO-90", "name": "Cached"}}
        r, found, calls = self.ask("ECHO-1", "ECHO-2", acli_path=missing, cache=cache)
        self.assertEqual((calls, r.stderr, found), ([], "", {"ECHO-1": "Cached", "ECHO-2": ""}))
        self.assertIn("NOTE: the epic lookup was incomplete (acli not found (set acli_path in config.json))", r.stdout)
        text = os.path.join(self.sb.home, "plain-acli")
        write_atomic(text, "#!/bin/sh\n")
        r, found, calls = self.ask("ECHO-2", acli_path=text)
        self.assertEqual((calls, r.stderr), ([], ""))
        self.assertIn("acli not found (set acli_path in config.json)", r.stdout)

    def test_with_acli_path_empty_the_acli_of_the_local_bin_is_used(self):
        """Rules: R-MOD-41"""
        local = os.path.join(self.sb.home, ".local", "bin")
        os.makedirs(local)
        os.symlink(os.path.join(self.sb.bin, "acli"), os.path.join(local, "acli"))
        self.acli_answers({"ECHO-1": issue("ECHO-1", level=1, summary="Found")})
        r, found, calls = self.ask("ECHO-1", acli_path="")
        self.assertEqual((calls, found), (["ECHO-1"], {"ECHO-1": "Found"}))
        self.assertEqual(self.sb.calls("acli")[0]["env"]["PATH"].split(":")[0], local)


class EpicLookupTimeout(ModelCase):
    waits_real_time = True

    def test_an_acli_call_that_takes_more_than_20_seconds_is_stopped_as_a_failure(self):
        """Rules: R-MOD-34, R-MOD-39"""
        self.write_log(mon(("11:30", "Work (ECHO-1): done.")))
        self.cfg(standup_jira_projects=["ECHO"])
        self.sb.answer("acli", ["view"], stdout=json.dumps(issue("X", level=1)), delay=45)
        start = time.monotonic()
        r = self.bin("standup", "--show-input", timeout=90)
        took = time.monotonic() - start
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stderr.startswith("epic lookup: Jira lookup failed for ECHO-1: acli failed to run: "), r.stderr)
        self.assertGreater(took, 19.5)  # the call is stopped after 20 s, not earlier (load only makes it later)
        self.assertLess(took, 32)
        self.assertEqual(len(self.sb.calls("acli")), 1)


class StandupChecks(ModelCase):
    """The recap's output check and numbering, seen through `bin/standup --dry-run` over one epic and one theme."""

    def setUp(self):
        super().setUp()
        self.write_log(mon(("14:00", "Widget loader (ECHO-123): Wrote the retry."), ("17:00", "Tracker: Added a recap.")))
        self.cfg(standup_jira_projects=["ECHO"])
        self.acli_answers({"ECHO-123": epic_of("ECHO-123", E1)})

    def rejected(self, output):
        """The errors of the first rejection of `output`, or None when it is accepted (and then what was printed)."""
        self.sb.reset_answers("claude")
        self.claude(output)
        r = self.bin("standup", "--dry-run")
        lines = r.stderr.splitlines()
        if r.returncode == 0:
            self.assertEqual(lines, [])
            return None, r.stdout
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        first = re.match(r"briefing output rejected \(try 1\): (.*)$", lines[0])
        second = re.match(r"briefing output rejected \(try 2\): (.*)$", lines[1])
        self.assertEqual(first.group(1), second.group(1))
        self.assertEqual(lines[2], "standup recap failed: output failed validation twice: " + first.group(1).split("; ")[0])
        return first.group(1), None

    def test_the_errors_of_a_rejected_recap(self):
        """Rules: R-MOD-49"""
        twelve = "\n".join("- **T%d:** x" % i for i in range(12))
        wide = "\n".join("- **T%d:** %s" % (i, "w" * 170) for i in range(12))
        wide_n = len("\n".join(wide.split("\n")))
        cases = [
            ("", "empty output"),
            (" \n \n", "empty output"),
            ("- 09:21 · Foo: bar", "line looks like a timed work-log entry: '- 09:21 · Foo: bar'"),
            ("- 23:59 **A:** x", "line looks like a timed work-log entry: '- 23:59 **A:** x'"),
            ("Plain line", "line is not '- **Name:** text': 'Plain line'"),
            ("- **A:**", "line is not '- **Name:** text': '- **A:**'"),
            ("- **A:**  two spaces", "line is not '- **Name:** text': '- **A:**  two spaces'"),
            ("- **A*B:** x", "line is not '- **Name:** text': '- **A*B:** x'"),
            ("- A: x", "line is not '- **Name:** text': '- A: x'"),
            ("- **:** x", "line is not '- **Name:** text': '- **:** x'"),
            ("- **A:** x\n  - **B:** y", "line is not '- **Name:** text': '  - **B:** y'"),
            ("- **A:** see ECHO-123 now", "line has a ticket key: '- **A:** see ECHO-123 now'"),
            ("- **A:** see XY-9 and E2E-12", "line has a ticket key: '- **A:** see XY-9 and E2E-12'"),
            ("- **A:** see a-ECHO-1 now", "line has a ticket key: '- **A:** see a-ECHO-1 now'"),
            ("- **A:** version ECHO-1.5", "line has a ticket key: '- **A:** version ECHO-1.5'"),
            ("- **A:** see #12 now", "line has a #number: '- **A:** see #12 now'"),
            ("- **A:** (#7)", "line has a #number: '- **A:** (#7)'"),
            ("- **A:** see http://x.test", "line has a link: '- **A:** see http://x.test'"),
            ("- **A:** see https://x.test", "line has a link: '- **A:** see https://x.test'"),
            ("- **A:** ECHO-1 #2 https://x", "line has a ticket key: '- **A:** ECHO-1 #2 https://x'; "
                                              "line has a #number: '- **A:** ECHO-1 #2 https://x'; "
                                              "line has a link: '- **A:** ECHO-1 #2 https://x'"),
            ("- **A:** ok\nbad ECHO-1\n- **B:** #3", "line is not '- **Name:** text': 'bad ECHO-1'; line has a ticket key: 'bad ECHO-1'; "
                                                      "line has a #number: '- **B:** #3'"),
            ("- 09:21 · " + "q" * 80, "line looks like a timed work-log entry: '- 09:21 · " + "q" * 50 + "'"),
            (twelve + "\n- **T12:** x", "13 lines (max 12)"),
            (wide, "%d characters (max 2000)" % wide_n),
        ]
        for output, expected in cases:
            self.assertEqual(self.rejected(output), (expected, None), repr(output)[:80])

    def test_an_accepted_recap_is_the_stripped_non_blank_lines(self):
        """Rules: R-MOD-49"""
        twelve = "\n".join("- **T%d:** x" % i for i in range(12))
        self.assertEqual(self.rejected("\n\n- **A:** x.  \n\n- **B:** y.\t\n\n"), (None, "- **A:** x.\n- **B:** y.\n"))
        self.assertEqual(self.rejected(twelve), (None, twelve + "\n"))
        for ok in ("- **A:** xECHO-1 and ECHO-1x and _ECHO-1 and ECHO-1_",
                   "- **A:** C#12 and a&#12 and #12a and #12_ and ABC and A1-5x", "- **A:** 9X-5 and echo-12 and A-12",
                   "- **A:** www.example.test and http:/x", "- **A:** 09:21 is fine mid-line"):
            self.assertEqual(self.rejected(ok), (None, ok + "\n"), ok)

    def test_the_characters_are_counted_over_the_lines_joined_by_newlines(self):
        """Rules: R-MOD-49"""
        for width, accepted in ((2000, True), (2001, False)):
            lines = ["- **T%d:** %s" % (i, "w" * 100) for i in range(11)]
            head = "\n".join(lines)
            last = "- **Z:** " + "w" * (width - len(head) - 1 - len("- **Z:** "))
            text = head + "\n" + last
            self.assertEqual(len(text), width)
            got = self.rejected(text)
            self.assertEqual(got, (None, text + "\n") if accepted else ("%d characters (max 2000)" % width, None))

    def test_an_epics_line_gets_its_number_and_a_line_with_other_words_is_left_alone(self):
        """Rules: R-MOD-50"""
        out = ("- **Widgets platform:** Widget loading now retries once.\n- **Widgets Platform:** Different case.\n"
               "- **Agent tracker:** Added a recap.\n- **Widgets platform and more:** Longer name.")
        self.assertEqual(self.rejected(out), (None, "- **895: Widgets platform:** Widget loading now retries once.\n"
                                                    "- **Widgets Platform:** Different case.\n"
                                                    "- **Agent tracker:** Added a recap.\n"
                                                    "- **Widgets platform and more:** Longer name.\n"))
        # the number is the digits after the epic key's last hyphen
        self.sb.reset_answers("acli")
        self.acli_answers({"ECHO-123": issue("ECHO-123", "ECHO-42", "Booking", level=0)})
        self.assertEqual(self.rejected("- **Booking:** Slots."), (None, "- **42: Booking:** Slots.\n"))
        # an epic that has no section (no key in the work) is not numbered
        self.write_log(mon(("14:00", "Tracker: Added a recap.")))
        self.assertEqual(self.rejected("- **Widgets platform:** x."), (None, "- **Widgets platform:** x.\n"))


# ---------------------------------------------------------------------------------------------------------------------
# The tracker's scheduled recap: when it starts, what it writes, what a failure does, Refresh, restart, the snapshot.

SLOG = mon(("14:00", "Widget loader: Wrote the retry."), ("17:00", "Tracker: Added a recap.")) + \
    "\n## 2026-03-03 (Tue)\n- 09:00 · Tracker: Before the standup of the day.\n"
SLOG_LATE = SLOG + "- 12:00 · Tracker: After the standup.\n"
RECAP_NOW = utc(2026, 3, 3, 10, 50)  # Tuesday, after the 10:45 run time; the last standup is Monday 11:00
STANDUP_KEYS = {"enabled", "lines", "status", "error", "jira_error", "covers_from", "ok_at", "refreshed", "running", "fresh",
                "business_day", "recap_time"}
RECAP_LINES = ["- **Widgets platform:** Widget loading now retries once.", "- **Agent tracker:** Added a recap."]


class RecapCase(ModelCase):
    """Starts a tracker with the recap on, at a clock after the recap time."""

    def start(self, now=RECAP_NOW, log=SLOG, **cfg):
        self.sb.set_now(now)
        if log:
            self.write_log(log)
        cfg.setdefault("standup_recap", True)
        cfg.setdefault("standup_jira_projects", [])
        self.cfg(**cfg)
        self.sb.start_tracker()

    def calls(self):
        return len(self.sb.calls("claude"))

    def attempts(self):
        return self.sj().get("attempts")

    def good(self, **kw):
        self.claude_only(GOOD_RECAP, **kw)


class StandupRun(RecapCase):
    def test_a_run_starts_once_a_day_at_the_recap_time_on_a_working_day(self):
        """Rules: R-MOD-44"""
        self.good()
        log = SLOG + "\n## 2026-03-04 (Wed)\n- 09:00 · Tracker: Wrote more.\n"
        self.start(utc(2026, 3, 3, 10, 44, 59), log=log)
        self.assertEqual((self.calls(), self.attempts()), (0, None))
        self.move(utc(2026, 3, 3, 10, 45, 0))
        self.wait_recap_done(1)
        self.assertEqual((self.attempts(), self.sj()["day"]), (1, "2026-03-03"))
        self.move(utc(2026, 3, 3, 15, 0))
        self.assertEqual((self.calls(), self.attempts()), (1, 1))  # once a day
        self.move(utc(2026, 3, 4, 10, 44))
        self.assertEqual(self.calls(), 1)
        self.move(utc(2026, 3, 4, 10, 45))
        self.wait_recap_done(2)
        self.assertEqual((self.calls(), self.sj()["day"]), (2, "2026-03-04"))

    def test_no_run_starts_on_a_weekend_a_holiday_or_a_day_off_and_the_time_can_be_set(self):
        """Rules: R-MOD-44"""
        self.good()
        log = ("# Work log: March 2026\n\n## 2026-03-05 (Thu)\n- 12:00 · A: thursday.\n\n## 2026-03-06 (Fri)\n- 09:00 · B: friday.\n"
               "\n## 2026-03-07 (Sat)\n- 11:00 · C: weekend.\n\n## 2026-03-10 (Tue)\n- 09:00 · D: holiday.\n")
        self.start(utc(2026, 3, 7, 10, 50), log=log)
        self.move(utc(2026, 3, 8, 11, 0))
        self.assertEqual((self.calls(), self.attempts()), (0, None))  # Saturday and Sunday
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-03-10\n")
        self.move(utc(2026, 3, 10, 11, 0))
        self.assertEqual((self.calls(), self.attempts()), (0, None))
        self.cfg(standup_recap=True, standup_jira_projects=[], standup_recap_time="11:30")
        self.move(utc(2026, 3, 11, 11, 29))
        self.assertEqual(self.calls(), 0)
        self.write_log(log + "\n## 2026-03-11 (Wed)\n- 10:00 · E: wednesday.\n")
        self.move(utc(2026, 3, 11, 11, 30))
        self.wait_recap_done(1)
        self.assertEqual(self.sj()["day"], "2026-03-11")

    def test_with_the_recap_off_nothing_runs_and_the_snapshot_says_so(self):
        """Rules: R-MOD-44, R-MOD-57"""
        self.good()
        self.start(standup_recap=False)
        self.quiet()
        self.assertEqual((self.calls(), self.sj()), (0, {}))
        s = self.recap()
        self.assertEqual(set(s), STANDUP_KEYS)
        self.assertEqual((s["enabled"], s["status"], s["lines"], s["running"], s["fresh"], s["business_day"], s["recap_time"]),
                         (False, "", [], False, False, True, "10:45"))

    def test_a_good_run_writes_the_state_the_snapshot_and_nothing_to_the_work_log(self):
        """Rules: R-MOD-51, R-MOD-57, R-MOD-02"""
        self.good(delay=8)
        self.start()
        s = self.eventually(lambda: (lambda x: x if x["running"] else None)(self.recap()))
        self.assertEqual((s["status"], s["error"], s["lines"], s["fresh"]), ("running", "", [], False))
        self.assertEqual(self.sj()["status"], "running")
        self.sb.set_now(RECAP_NOW + 90)
        self.wait_recap_done(1)
        done = RECAP_NOW + 90
        self.assertEqual(self.sj(), {"attempts": 1, "covers_from": MON + 11 * 3600, "day": "2026-03-03", "error": "",
                                     "error_at": None, "jira_error": "", "lines": RECAP_LINES, "next_attempt_at": None,
                                     "ok_at": done, "refreshed": False, "status": "ok"})
        s = self.recap()
        self.assertEqual(set(s), STANDUP_KEYS)
        self.assertEqual(s, {"enabled": True, "lines": RECAP_LINES, "status": "ok", "error": "", "jira_error": "",
                             "covers_from": MON + 11 * 3600, "ok_at": done, "refreshed": False, "running": False,
                             "fresh": True, "business_day": True, "recap_time": "10:45"})
        self.assertEqual(self.log_text(), SLOG)
        self.sb.settle()
        self.assertEqual(self.calls(), 1)
        stdin = self.sb.calls("claude")[0]["stdin"]
        self.assertTrue(stdin.startswith(spec_block("The standup prompt") + "\n\nLAST STANDUP: Mon 2026-03-02 11:00\n"))
        self.assertIn("WINDOW: 2026-03-02 11:00 to 2026-03-03 10:50\n", stdin)

    def test_the_snapshot_is_not_fresh_on_a_later_day_and_is_not_a_business_day_on_a_weekend(self):
        """Rules: R-MOD-57"""
        write_atomic(os.path.join(self.sb.state, "standup.json"), json.dumps(
            {"day": "2026-03-06", "status": "ok", "lines": ["- **A:** x"], "ok_at": utc(2026, 3, 6, 23, 59), "covers_from": 5.0}))
        self.start(utc(2026, 3, 7, 0, 0), log="")
        self.sb.settle()
        s = self.recap()
        self.assertEqual((s["fresh"], s["business_day"], s["lines"], s["ok_at"], s["covers_from"]),
                         (False, False, ["- **A:** x"], utc(2026, 3, 6, 23, 59), 5.0))
        self.move(utc(2026, 3, 6, 23, 59))
        self.assertEqual(self.recap()["fresh"], True)
        self.cfg(standup_recap=True, standup_recap_time="08:05")
        self.move(utc(2026, 3, 6, 23, 59, 1))
        self.assertEqual(self.recap()["recap_time"], "08:05")

    def test_a_window_with_nothing_in_it_is_skipped_without_a_call_and_counts_as_the_days_run(self):
        """Rules: R-MOD-52"""
        write_atomic(os.path.join(self.sb.state, "standup.json"), json.dumps(
            {"day": "2026-03-02", "status": "ok", "lines": ["- **Old:** x"], "jira_error": "old", "error": "e", "error_at": 1.0}))
        self.good()
        self.start(log=mon(("10:59", "Tracker: Before the standup.")), standup_jira_projects=["ECHO"])
        self.eventually(lambda: self.sj().get("status") == "skipped")
        self.assertEqual({k: self.sj()[k] for k in ("lines", "error", "error_at", "jira_error", "covers_from", "refreshed", "day",
                                                   "attempts", "next_attempt_at")},
                         {"lines": [], "error": "", "error_at": None, "jira_error": "", "covers_from": MON + 11 * 3600,
                          "refreshed": False, "day": "2026-03-03", "attempts": 1, "next_attempt_at": None})
        self.assertEqual(self.sj()["ok_at"], RECAP_NOW)
        self.move(utc(2026, 3, 3, 15, 0))
        self.assertEqual((self.calls(), self.sb.calls("acli"), self.recap()["status"], self.recap()["lines"]), (0, [], "skipped", []))

    def test_a_refresh_with_nothing_in_the_window_is_skipped_too_and_clears_the_lines(self):
        """Rules: R-MOD-52"""
        self.good()
        self.start()
        self.wait_recap_done(1)
        self.write_log(mon(("10:59", "Tracker: Before the standup.")))
        self.move(utc(2026, 3, 3, 12, 0))
        self.assertEqual(self.post("/api/standup/refresh"), (202, {"ok": True}))
        self.eventually(lambda: self.sj().get("status") == "skipped")
        self.assertEqual((self.sj()["lines"], self.sj()["refreshed"], self.sj()["ok_at"], self.calls()), ([], True, utc(2026, 3, 3, 12, 0), 1))

    def test_a_refresh_with_nothing_in_the_window_does_not_count_as_the_days_run(self):
        """Rules: R-MOD-52"""
        self.good()
        self.start(utc(2026, 3, 3, 9, 0), log=mon(("10:59", "Tracker: Before the standup.")))
        self.assertEqual(self.post("/api/standup/refresh"), (202, {"ok": True}))
        self.eventually(lambda: self.sj().get("status") == "skipped")
        sj = self.sj()
        self.assertEqual((sj["refreshed"], sj["day"], sj["attempts"], sj["lines"]), (True, "", 0, []))
        self.write_log(SLOG)
        self.move(RECAP_NOW)  # 10:50: the scheduled run is still due
        self.wait_recap_done(1)
        sj = self.sj()
        self.assertEqual((sj["status"], sj["refreshed"], sj["day"], sj["attempts"]), ("ok", False, "2026-03-03", 1))

    def test_failures_retry_five_minutes_apart_and_the_second_fails_with_one_silent_notification(self):
        """Rules: R-MOD-53, R-MOD-07"""
        write_atomic(os.path.join(self.sb.state, "standup.json"), json.dumps(
            {"day": "2026-03-02", "status": "ok", "lines": ["- **Old:** x"], "attempts": 2, "ok_at": MON}))
        self.claude("", code=1, stderr="boom\n")
        self.start()
        self.wait_recap_done(1)
        self.assertEqual({k: self.sj()[k] for k in ("status", "error", "error_at", "attempts", "next_attempt_at", "lines", "day")},
                         {"status": "retry", "error": "claude exited 1", "error_at": RECAP_NOW, "attempts": 1,
                          "next_attempt_at": RECAP_NOW + 300, "lines": ["- **Old:** x"], "day": "2026-03-03"})
        s = self.recap()
        self.assertEqual((s["status"], s["error"], s["lines"], s["running"]), ("retry", "claude exited 1", ["- **Old:** x"], False))
        self.assertTrue(any("standup: claude exited 1" in l for l in self.sb.tracker_log().splitlines()))
        self.assertTrue(any("standup briefing: claude exited 1: boom" in l for l in self.sb.tracker_log().splitlines()))
        self.move(RECAP_NOW + 299)
        self.assertEqual((self.calls(), self.attempts()), (1, 1))
        self.move(RECAP_NOW + 300)
        self.wait_recap_done(2)
        self.assertEqual((self.attempts(), self.sj()["status"], self.sj()["next_attempt_at"]), (2, "failed", None))
        self.eventually(lambda: self.notices())
        self.assertEqual(self.notices(), [("⚠️ Standup recap failed", "claude exited 1", None)])
        self.move(RECAP_NOW + 7200)
        self.assertEqual((self.calls(), self.attempts(), len(self.notices())), (2, 2, 1))
        s = self.recap()
        self.assertEqual((s["status"], s["error"], s["lines"]), ("failed", "claude exited 1", ["- **Old:** x"]))
        self.move(utc(2026, 3, 4, 3, 0))  # the error is shown on the day it happened only
        self.assertEqual((self.recap()["error"], self.recap()["status"]), ("", "failed"))

    def test_bad_output_is_one_attempt_with_two_calls(self):
        """Rules: R-MOD-53, R-MOD-09"""
        self.claude("Here you go:\n- **A:** x ECHO-1\n")
        self.start()
        self.wait_recap_done(2)
        self.assertEqual((self.attempts(), self.sj()["status"]), (1, "retry"))
        self.assertEqual(self.sj()["error"], "output failed validation twice: line is not '- **Name:** text': 'Here you go:'")
        log = self.sb.tracker_log().splitlines()
        for n in (1, 2):
            self.assertTrue(any(l.endswith("standup briefing output rejected (try %d): line is not '- **Name:** text': "
                                           "'Here you go:'; line has a ticket key: '- **A:** x ECHO-1'" % n) for l in log), n)

    def test_input_that_cannot_be_read_fails_the_attempt_with_a_description_of_the_error(self):
        """Rules: R-MOD-53"""
        self.good()
        d = os.path.join(self.sb.worklog, "records", "2026-03")
        os.makedirs(d)
        with open(os.path.join(d, "bad.md"), "wb") as f:
            f.write(b"---\ntitle: Bad \xff\nupdated: 2026-03-03 09:00\n---\n\nx\n")
        self.start()
        self.eventually(lambda: self.sj().get("status") == "retry")
        sj = self.sj()
        self.assertTrue(sj["error"].startswith("standup recap failed: UnicodeDecodeError("), sj["error"])
        self.assertTrue(any("standup: standup recap failed: UnicodeDecodeError(" in l for l in self.sb.tracker_log().splitlines()))
        self.assertEqual((sj["attempts"], sj["next_attempt_at"], self.calls()), (1, RECAP_NOW + 300, 0))


class StandupRefresh(RecapCase):

    def test_refresh_answers_202_starts_an_uncounted_run_and_is_refused_while_one_is_out(self):
        """Rules: R-MOD-54"""
        self.good(delay=6)
        self.start()
        self.eventually(lambda: self.recap()["running"])
        self.assertEqual(self.post("/api/standup/refresh"), (409, {"error": "a standup recap is already being written"}))
        self.wait_recap_done(1)
        self.assertEqual(self.calls(), 1)  # the refused request started nothing
        self.good()
        self.assertEqual(self.post("/api/standup/refresh"), (202, {"ok": True}))
        self.wait_recap_done(2)
        self.assertEqual(self.attempts(), 1)  # the click did not count

    def test_refresh_is_refused_with_404_while_the_recap_is_off(self):
        """Rules: R-MOD-54"""
        self.good()
        self.start(standup_recap=False)
        self.assertEqual(self.post("/api/standup/refresh"), (404, {"error": "the standup recap is turned off"}))
        self.quiet()
        self.assertEqual((self.calls(), self.sj()), (0, {}))

    def test_a_refresh_after_the_days_run_replaces_the_lines_and_covers_from_the_last_standup_before_the_click(self):
        """Rules: R-MOD-55"""
        self.good()
        log = SLOG_LATE
        self.start(log=log)
        self.wait_recap_done(1)
        before = self.sj()
        self.assertEqual(before["covers_from"], MON + 11 * 3600)
        self.claude_only("- **Agent tracker:** Added a recap and more.\n")
        self.move(utc(2026, 3, 3, 13, 12))  # after Tuesday's standup at 11:00
        self.assertEqual(self.post("/api/standup/refresh"), (202, {"ok": True}))
        self.wait_recap_done(2)
        after = self.sj()
        self.assertEqual(after["lines"], ["- **Agent tracker:** Added a recap and more."])
        self.assertEqual((after["status"], after["refreshed"], after["ok_at"], after["covers_from"], after["error"]),
                         ("ok", True, utc(2026, 3, 3, 13, 12), TUE + 11 * 3600, ""))
        for k in ("day", "attempts", "next_attempt_at"):
            self.assertEqual(after[k], before[k], k)
        stdin = self.sb.calls("claude")[1]["stdin"]
        self.assertIn("LAST STANDUP: Tue 2026-03-03 11:00\nWINDOW: 2026-03-03 11:00 to 2026-03-03 13:12\n", stdin)
        self.assertIn("2026-03-03 12:00 · Tracker: After the standup.", stdin)
        self.assertNotIn("Tracker: Before the standup of the day", stdin)
        self.assertEqual(self.log_text(), log)
        s = self.recap()
        self.assertEqual((s["lines"], s["refreshed"], s["ok_at"], s["covers_from"]),
                         (after["lines"], True, utc(2026, 3, 3, 13, 12), TUE + 11 * 3600))

    def test_a_failed_refresh_keeps_the_lines_and_status_sends_nothing_and_is_not_retried(self):
        """Rules: R-MOD-55, R-MOD-53"""
        self.good()
        self.start(log=SLOG_LATE)
        self.wait_recap_done(1)
        before = self.sj()
        self.claude_only("", code=1)
        self.move(utc(2026, 3, 3, 13, 12))
        self.post("/api/standup/refresh")
        self.wait_recap_done(2)
        after = self.sj()
        self.assertEqual((after["lines"], after["status"], after["error"], after["error_at"], after["ok_at"], after["refreshed"]),
                         (RECAP_LINES, "ok", "claude exited 1", utc(2026, 3, 3, 13, 12), before["ok_at"], False))
        self.assertEqual((after["attempts"], after["next_attempt_at"]), (1, None))
        self.assertTrue(any("standup: claude exited 1" in l for l in self.sb.tracker_log().splitlines()))
        self.move(utc(2026, 3, 3, 16, 0))
        self.sb.wait_polls(2)  # an absence is only shown by waiting for polls after the event
        self.assertEqual((self.calls(), self.notices()), (2, []))
        s = self.recap()
        self.assertEqual((s["lines"], s["status"], s["error"]), (RECAP_LINES, "ok", "claude exited 1"))
        self.move(utc(2026, 3, 4, 1, 0))
        self.assertEqual(self.recap()["error"], "")  # a day later it is no longer shown
        self.good()
        self.post("/api/standup/refresh")
        self.wait_recap_done(3)
        self.assertEqual((self.sj()["error"], self.sj()["error_at"], self.sj()["refreshed"]), ("", None, True))

    def test_a_successful_refresh_ends_a_pending_retry_of_the_day(self):
        """Rules: R-MOD-55"""
        self.claude("", code=1)
        self.start()
        self.wait_recap_done(1)
        self.assertEqual((self.sj()["status"], self.sj()["next_attempt_at"]), ("retry", RECAP_NOW + 300))
        self.good()
        self.assertEqual(self.post("/api/standup/refresh"), (202, {"ok": True}))
        self.wait_recap_done(2)
        sj = self.sj()
        self.assertEqual((sj["status"], sj["refreshed"], sj["attempts"], sj["next_attempt_at"], sj["error"]),
                         ("ok", True, 1, RECAP_NOW + 300, ""))
        self.move(RECAP_NOW + 400)
        self.sb.wait_polls(2)
        self.assertEqual((self.calls(), self.attempts(), self.sj()["status"]), (2, 1, "ok"))  # the retry never starts

    def test_a_failed_refresh_during_a_retry_leaves_the_retry_as_it_was(self):
        """Rules: R-MOD-55"""
        write_atomic(os.path.join(self.sb.state, "standup.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 1, "status": "retry", "error": "claude exited 1", "error_at": RECAP_NOW - 10,
             "next_attempt_at": RECAP_NOW + 300, "lines": ["- **Old:** x"]}))
        self.claude("", code=2)
        self.start(log=SLOG_LATE)
        self.post("/api/standup/refresh")
        self.wait_recap_done(1)
        sj = self.sj()
        self.assertEqual((sj["status"], sj["error"], sj["attempts"], sj["next_attempt_at"], sj["lines"]),
                         ("retry", "claude exited 2", 1, RECAP_NOW + 300, ["- **Old:** x"]))
        self.move(RECAP_NOW + 299)
        self.assertEqual(self.calls(), 1)
        self.good()
        self.move(RECAP_NOW + 300)
        self.wait_recap_done(2)
        self.assertEqual((self.sj()["status"], self.attempts()), ("ok", 2))

    def test_a_refresh_before_the_recap_time_leaves_the_scheduled_run_due(self):
        """Rules: R-MOD-55"""
        self.good()
        self.start(utc(2026, 3, 3, 9, 0))
        self.post("/api/standup/refresh")
        self.wait_recap_done(1)
        sj = self.sj()
        self.assertEqual((sj["status"], sj["refreshed"], sj["attempts"], sj["day"]), ("ok", True, 0, ""))
        self.move(utc(2026, 3, 3, 10, 45))
        self.wait_recap_done(2)
        sj = self.sj()
        self.assertEqual((self.calls(), sj["attempts"], sj["refreshed"], sj["day"]), (2, 1, False, "2026-03-03"))


class StandupRestart(ModelCase):
    def test_a_run_cut_short_by_a_restart_counts_as_a_failed_attempt(self):
        """Rules: R-MOD-56"""
        self.write_log(SLOG)
        self.sb.set_now(RECAP_NOW)
        self.claude(delay=30)
        self.cfg(standup_recap=True)
        self.sb.start_tracker()
        self.eventually(lambda: self.sb.calls("claude"))
        self.assertEqual(self.sj()["status"], "running")
        self.sb.stop_tracker()
        self.assertEqual(self.sj()["status"], "running")
        self.claude_only(GOOD_RECAP)
        self.sb.start_tracker()
        self.assertEqual({k: self.sj()[k] for k in ("status", "error", "error_at", "attempts", "next_attempt_at")},
                         {"status": "retry", "error": "the tracker restarted during a run", "error_at": RECAP_NOW,
                          "attempts": 1, "next_attempt_at": RECAP_NOW + 300})
        s = self.recap()
        self.assertEqual((s["status"], s["error"], s["running"]), ("retry", "the tracker restarted during a run", False))
        self.sb.wait_polls(2)  # an absence is only shown by waiting for polls after the event
        self.assertEqual(self.notices(), [])
        self.move(RECAP_NOW + 300)
        self.wait_recap_done(2)
        self.assertEqual((self.sj()["status"], self.sj()["attempts"]), ("ok", 2))

    def test_a_restart_after_the_second_attempt_fails_the_recap_with_one_silent_notification(self):
        """Rules: R-MOD-56"""
        write_atomic(os.path.join(self.sb.state, "standup.json"), json.dumps(
            {"day": "2026-03-03", "attempts": 2, "status": "running"}))
        self.write_log(SLOG)
        self.sb.set_now(RECAP_NOW)
        self.claude(GOOD_RECAP)
        self.cfg(standup_recap=True)
        self.sb.start_tracker()
        self.eventually(lambda: self.notices())
        self.assertEqual(self.notices(), [("⚠️ Standup recap failed", "the tracker restarted during a run", None)])
        self.assertEqual((self.sj()["status"], self.sj()["next_attempt_at"], len(self.sb.calls("claude"))), ("failed", None, 0))
        self.sb.wait_polls(2)
        self.assertEqual(len(self.notices()), 1)


class StandupState(ModelCase):
    def start(self, raw, **cfg):
        if raw is not None:
            write_atomic(os.path.join(self.sb.state, "standup.json"), raw if isinstance(raw, str) else json.dumps(raw))
        self.cfg(standup_recap=True, standup_recap_time="23:59", **cfg)
        self.sb.start_tracker()
        self.sb.settle()

    def test_the_state_file_is_read_leniently(self):
        """Rules: R-MOD-60"""
        cases = [
            ('[1, 2]', {"status": "", "lines": []}),
            ("not json at all", {"status": "", "lines": []}),
            ({"status": "bogus", "lines": ["- **A:** x"]}, {"status": "", "lines": ["- **A:** x"]}),
            ({"status": "ok", "lines": "text"}, {"status": "ok", "lines": []}),
            ({"status": "skipped", "lines": ["- **A:** x", 5]}, {"status": "skipped", "lines": []}),
            ({"status": "retry", "error": "claude exited 1", "unknown": 1, "refreshed": "yes"},
             {"status": "retry", "refreshed": False}),
            ({"status": "failed", "refreshed": True, "lines": ["- **A:** x"]}, {"status": "failed", "refreshed": True}),
        ]
        for raw, want in cases:
            self.sb.stop_tracker()
            self.start(raw)
            s = self.recap()
            for k, v in want.items():
                self.assertEqual(s[k], v, "%r: %s" % (raw, k))

    def test_an_error_is_shown_only_on_the_day_it_happened(self):
        """Rules: R-MOD-57"""
        raw = {"status": "retry", "error": "claude exited 1", "error_at": utc(2026, 3, 3, 0, 0, 1), "day": "2026-03-03",
               "attempts": 1, "next_attempt_at": utc(2026, 3, 5)}
        self.start(raw)
        self.assertEqual(self.recap()["error"], "claude exited 1")
        self.sb.set_now(utc(2026, 3, 3, 23, 59, 59))
        self.sb.settle()
        self.assertEqual(self.recap()["error"], "claude exited 1")
        self.sb.set_now(utc(2026, 3, 4, 0, 0, 0))
        self.sb.settle()
        self.assertEqual(self.recap()["error"], "")
        self.assertEqual(self.sj()["error"], "claude exited 1")

    def test_the_epic_lookup_error_of_the_run_is_kept_and_shown(self):
        """Rules: R-MOD-57, R-MOD-58"""
        self.start({"status": "ok", "lines": ["- **A:** x"], "jira_error": "Jira lookup failed for ECHO-1: acli exit 1: down"})
        self.assertEqual(self.recap()["jira_error"], "Jira lookup failed for ECHO-1: acli exit 1: down")


class StandupEpics(RecapCase):
    """The recap's epic lookup as the tracker makes it."""

    def test_the_tracker_makes_the_recap_with_epics_and_keeps_the_answers_in_the_cache(self):
        """Rules: R-MOD-36, R-MOD-42, R-MOD-58, R-MOD-50"""
        log = mon(("14:00", "Widget loader (ECHO-123): Wrote the retry."), ("15:00", "Tracker (ECHO-9): Added a recap."),
                  ("16:00", "Gone (ECHO-5): Old."), ("17:00", "Tracker: Added more."))
        self.acli_answers({"ECHO-123": epic_of("ECHO-123", E1), "ECHO-9": issue("ECHO-9")})
        self.sb.answer("acli", ["view ECHO-5 "], stderr="Issue does not exist", code=1)
        self.good()
        self.start(log=log + "\n## 2026-03-03 (Tue)\n- 09:00 · Z: later.\n", standup_jira_projects=["ECHO"])
        self.wait_recap_done(1)
        self.assertEqual(self.sj()["lines"], ["- **895: Widgets platform:** Widget loading now retries once.",
                                             "- **Agent tracker:** Added a recap."])
        self.assertEqual(self.sj()["jira_error"], "")
        self.assertEqual(self.ej(), {"ECHO-123": {"at": RECAP_NOW, "epic": "ECHO-895", "name": "Widgets platform"},
                                     "ECHO-9": {"at": RECAP_NOW, "epic": "", "name": ""},
                                     "ECHO-5": {"at": RECAP_NOW, "epic": "", "name": ""}})
        self.assertEqual([c["argv"][3] for c in self.sb.calls("acli")], ["ECHO-123", "ECHO-9", "ECHO-5"])
        self.assertIn("EPICS (in this order):\n1. Widgets platform\n", self.sb.calls("claude")[0]["stdin"])

    def test_the_epic_is_named_by_the_key_the_answer_holds(self):
        """Rules: R-MOD-35"""
        self.acli_answers({"ECHO-123": issue("ECHO-777", level=1, summary="Moved epic")})
        self.claude_only("- **Moved epic:** Retries.\n")
        self.start(log=mon(("14:00", "Widget loader (ECHO-123): Wrote the retry.")) + "\n## 2026-03-03 (Tue)\n- 09:00 · Z: x.\n",
                   standup_jira_projects=["ECHO"])
        self.wait_recap_done(1)
        self.assertEqual(self.ej(), {"ECHO-123": {"at": RECAP_NOW, "epic": "ECHO-777", "name": "Moved epic"}})
        self.assertEqual(self.sj()["lines"], ["- **777: Moved epic:** Retries."])

    def test_an_incomplete_lookup_still_makes_the_recap_and_is_noted_for_the_model_and_the_snapshot(self):
        """Rules: R-MOD-58"""
        self.sb.answer("acli", ["view"], stderr="down", code=1)
        self.good()
        self.start(log=mon(("14:00", "Widget loader (ECHO-123): Wrote the retry.")) + "\n## 2026-03-03 (Tue)\n- 09:00 · Z: x.\n",
                   standup_jira_projects=["ECHO"])
        self.wait_recap_done(1)
        err = "Jira lookup failed for ECHO-123: acli exit 1: down"
        self.assertEqual((self.sj()["status"], self.sj()["jira_error"], self.recap()["jira_error"]), ("ok", err, err))
        stdin = self.sb.calls("claude")[0]["stdin"]
        self.assertIn("NOTE: the epic lookup was incomplete (%s), so some epic work may sit under NO EPIC.\n" % err, stdin)
        self.assertTrue(any("epic lookup: " + err in l for l in self.sb.tracker_log().splitlines()))
        self.assertEqual(self.ej(), {})

    def test_with_no_key_in_the_window_acli_is_not_asked_and_there_is_no_error(self):
        """Rules: R-MOD-59"""
        self.good()
        self.start(standup_jira_projects=["ECHO"], acli_path=os.path.join(self.sb.home, "missing"))
        self.wait_recap_done(1)
        self.assertEqual((self.sj()["status"], self.sj()["jira_error"], self.sb.calls("acli")), ("ok", "", []))


class PreviewCommands(ModelCase):
    """`bin/briefing` and `bin/standup`: arguments, exit codes, and that they write nothing."""

    def snapshot(self):
        """Every file under the state and work-log directories with its bytes and modification time."""
        out = {}
        for top in (self.sb.state, self.sb.worklog):
            for base, _dirs, files in os.walk(top):
                for name in files:
                    path = os.path.join(base, name)
                    if os.path.basename(path) in ("tracker.log",):
                        continue
                    with open(path, "rb") as f:
                        out[path] = (f.read(), os.stat(path).st_mtime_ns)
        return out

    def test_exactly_one_known_argument_is_taken_and_anything_else_is_a_usage_error(self):
        """Rules: R-MOD-61"""
        self.write_log(mon(("14:00", "Widget loader (ECHO-123): Wrote the retry.")))
        self.cfg(standup_jira_projects=["ECHO"])
        self.claude()
        for name in ("briefing", "standup"):
            usage = "usage: %s --show-input | --dry-run\n" % name
            for args in ((), ("--bogus",), ("show-input",), ("--show-input", "--dry-run"), ("--dry-run", "x"), ("",), ("--help",)):
                r = self.bin(name, *args)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", usage), (name, args))
        self.assertEqual((self.sb.calls("claude"), self.sb.calls("acli")), ([], []))

    def test_the_briefing_previews_make_no_call_for_the_input_and_write_nothing(self):
        """Rules: R-MOD-62, R-MOD-68"""
        self.write_log(LOG)
        self.write_record("a.md", "title: A record\nupdated: 2026-03-03 09:00")
        write_atomic(os.path.join(self.sb.state, "briefing.json"), json.dumps({"day": "2026-03-02", "started_at": MON + 3600}))
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-03-09\n")
        self.cfg(briefing=False)
        before = self.snapshot()
        r = self.bin("briefing", "--show-input")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("WINDOW: 2026-03-02 01:00 to 2026-03-03 10:00\n", r.stdout)  # from started_at, with the briefing off
        self.assertTrue(r.stdout.startswith(spec_block("The briefing prompt") + "\n\nWINDOW: "))
        self.assertEqual(self.sb.calls("claude"), [])
        self.assertEqual(self.snapshot(), before)

    def test_a_dry_run_makes_one_attempt_prints_the_lines_and_writes_nothing(self):
        """Rules: R-MOD-63, R-MOD-68"""
        self.write_log(LOG)
        self.claude(GOOD_BRIEF)
        before = self.snapshot()
        r = self.bin("briefing", "--dry-run")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, GOOD_BRIEF, ""))
        self.assertEqual(len(self.sb.calls("claude")), 1)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, "briefing.json")))
        self.sb.reset_answers("claude")
        self.claude("Here you go:\n", times=1)  # a rejected first try shows on stderr even when the second one is accepted
        self.claude(GOOD_BRIEF)
        r = self.bin("briefing", "--dry-run")
        self.assertEqual((r.returncode, r.stdout), (0, GOOD_BRIEF))
        self.assertEqual(r.stderr, "briefing output rejected (try 1): line does not start with '- ': 'Here you go:'\n")
        self.claude_only("", code=3, stderr="auth failed\n")
        r = self.bin("briefing", "--dry-run")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "briefing: claude exited 3: auth failed\nbriefing failed: claude exited 3\n")
        self.assertEqual(self.snapshot(), before)

    def test_the_standup_previews_write_nothing_not_even_the_epic_cache(self):
        """Rules: R-MOD-65, R-MOD-66, R-MOD-68"""
        self.write_log(mon(("14:00", "Widget loader (ECHO-123): Wrote the retry."), ("17:00", "Tracker: Added a recap.")))
        self.write_record("a.md", "title: A record\nupdated: 2026-03-02 15:00\ntickets: [ECHO-124]")
        write_atomic(os.path.join(self.sb.state, "standup.json"), json.dumps({"day": "2026-03-02", "status": "ok"}))
        self.cfg(standup_jira_projects=["ECHO"], standup_recap=False)
        self.acli_answers({"ECHO-123": epic_of("ECHO-123", E1), "ECHO-124": epic_of("ECHO-124", E2)})
        self.claude(GOOD_RECAP)
        before = self.snapshot()
        r = self.bin("standup", "--show-input")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("EPICS (in this order):\n1. Booking\n2. Widgets platform\n", r.stdout)
        self.assertEqual(self.sb.calls("claude"), [])
        self.assertEqual(len(self.sb.calls("acli")), 2)
        self.assertEqual(self.snapshot(), before)
        self.sb.reset_calls("acli")
        r = self.bin("standup", "--dry-run")
        self.assertEqual((r.returncode, r.stdout, r.stderr),
                         (0, GOOD_RECAP.replace("- **Widgets", "- **895: Widgets"), ""))
        self.assertEqual(len(self.sb.calls("claude")), 1)
        self.assertEqual(self.sb.calls("claude")[0]["stdin"], self.bin("standup", "--show-input").stdout)
        self.assertEqual(self.snapshot(), before)

    def test_a_standup_dry_run_that_fails_prints_the_error_and_the_log_lines_on_stderr(self):
        """Rules: R-MOD-66"""
        self.write_log(mon(("14:00", "Tracker: Added a recap.")))
        self.claude("", code=3, stderr="auth failed\n")
        r = self.bin("standup", "--dry-run")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "briefing: claude exited 3: auth failed\nstandup recap failed: claude exited 3\n")
        self.assertEqual(len(self.sb.calls("claude")), 1)

    def test_the_previews_use_the_clock_the_holidays_and_the_directories_of_the_tracker(self):
        """Rules: R-MOD-68"""
        self.write_log(mon(("14:00", "Tracker: Added a recap.")))
        for now, want in ((utc(2026, 3, 10, 10, 0), "Mon 2026-03-09 11:00"), (utc(2026, 3, 11, 10, 0), "Tue 2026-03-10 11:00")):
            self.sb.set_now(now)
            r = self.bin("standup", "--show-input")
            self.assertEqual(r.stdout, "Nothing logged since %s.\n" % want)
        write_atomic(os.path.join(self.sb.state, "holidays.txt"), "2026-03-10\n")
        self.assertEqual(self.bin("standup", "--show-input").stdout, "Nothing logged since Mon 2026-03-09 11:00.\n")
        self.sb.set_now(DEFAULT_NOW)
        self.assertIn("2026-03-02 14:00 · Tracker: Added a recap.", self.bin("standup", "--show-input").stdout)  # the work-log dir
        self.write_state_file("widgets-state.md", "Next: merge.\n")
        self.cfg(briefing_initiatives=[{"name": "Widgets", "file": os.path.join(self.sb.home, "widgets-state.md")}])
        self.assertIn("Next: merge.", self.bin("briefing", "--show-input").stdout)


# ---------------------------------------------------------------------------------------------------------------------
# The "Not yet in prod" cards.

CARD_KEYS = {"repo", "name", "ref", "set_at", "checked_at", "error", "branch", "loaded", "tickets", "maintenance",
             "truncated", "copy"}
OTHER = "testorg/gadgets"
TWO = compare("ECHO-1: Add the loader (#10)", "ECHO-2: Fix the retry (#11)", "Bump a dependency (#12)")


class ReleaseCase(ModelCase):
    def start(self, repos=(REPO,), **cfg):
        cfg.setdefault("standup_jira_projects", ["ECHO"])
        cfg.setdefault("acli_path", os.path.join(self.sb.home, "no-acli"))  # no title lookups unless a test wants them
        self.cfg(release_notes=[{"repo": r} for r in repos], **cfg)
        self.sb.start_tracker()

    def gh_answers(self, data=TWO, branch="main", repo=REPO, **kw):
        """Teach the gh fake the repository answer and the compare answer of `repo` (compare rules go first)."""
        self.sb.answer("gh", ["api repos/%s/compare/" % repo], stdout=json.dumps(data) if not isinstance(data, str) else data, **kw)
        self.sb.answer("gh", ["api repos/%s" % repo], stdout=json.dumps({"default_branch": branch}))

    def gh_paths(self):
        """The `repos/...` path of each gh call so far."""
        return [c["argv"][c["argv"].index("api") + 1] for c in self.sb.calls("gh")]

    def cards(self):
        return self.sb.api_state()["release_notes"]

    def card(self, repo=REPO):
        return [c for c in self.cards() if c["repo"] == repo][0]

    def set_ref(self, ref="v1.0.0", repo=REPO):
        return self.post(PROD, {"repo": repo, "ref": ref})

    def rn(self):
        return read_json(os.path.join(self.sb.state, "release-notes.json"), None)

    def wait_card(self, repo=REPO, **want):
        """Wait until the card shows `want` (member: value), and return it."""
        def ok():
            c = self.card(repo)
            return c if all(c[k] == v for k, v in want.items()) else None
        return self.eventually(ok)

    def loaded(self, repo=REPO):
        return self.wait_card(repo, loaded=True)

    def force(self, seconds=0):
        """Move the clock by `seconds` (at least the gh cadence makes the next poll compare)."""
        self.move(self.sb.now + seconds)


class ReleaseCards(ReleaseCase):
    def test_every_listed_repository_has_a_card_and_none_listed_means_no_cards_and_no_gh(self):
        """Rules: R-MOD-69"""
        write_atomic(os.path.join(self.sb.state, "release-notes.json"),
                     json.dumps({"prod": {REPO: {"ref": "v1", "set_at": 5}}}))
        self.gh_answers()
        self.start(repos=())
        self.quiet()
        self.assertEqual((self.cards(), self.sb.calls("gh")), ([], []))
        self.sb.stop_tracker()
        self.start(repos=(OTHER, REPO))
        self.loaded(REPO)
        cards = self.cards()
        self.assertEqual([c["repo"] for c in cards], [OTHER, REPO])
        self.assertEqual(cards[0], {"repo": OTHER, "name": "gadgets", "ref": "", "set_at": None, "checked_at": None, "error": "",
                                    "branch": "", "loaded": False, "tickets": [], "maintenance": 0, "truncated": False,
                                    "copy": ""})
        self.assertEqual(set(cards[1]), CARD_KEYS)
        self.assertEqual(set(self.gh_paths()), {"repos/" + REPO, "repos/%s/compare/v1...main" % REPO})  # none for the other

    def test_a_card_is_an_object_with_the_ticket_lines_the_branch_and_the_copy_text(self):
        """Rules: R-MOD-78, R-MOD-79"""
        self.gh_answers(compare("ECHO-1: Add the loader (#10)", "Bump a dependency (#12)", "ECHO-2: Fix the retry (#11)"), branch="trunk")
        self.start()
        self.set_ref("v1.2.3")
        c = self.loaded()
        self.assertEqual(set(c), CARD_KEYS)
        self.assertEqual(c, {"repo": REPO, "name": "widgets", "ref": "v1.2.3", "set_at": DEFAULT_NOW, "checked_at": DEFAULT_NOW,
                             "error": "", "branch": "trunk", "loaded": True, "maintenance": 1, "truncated": False,
                             "tickets": [{"key": "ECHO-2", "title": "Fix the retry", "note": "", "reverted": False},
                                         {"key": "ECHO-1", "title": "Add the loader", "note": "", "reverted": False}],
                             "copy": "widgets: not yet in prod (prod at v1.2.3)\nECHO-2  Fix the retry\nECHO-1  Add the loader\n"
                                     "+ 1 maintenance update"})
        self.assertEqual(set(c["tickets"][0]), {"key", "title", "note", "reverted"})

    def test_the_copy_text_says_up_to_date_lists_notes_counts_and_marks_a_partial_list(self):
        """Rules: R-MOD-79"""
        self.gh_answers(compare())
        self.start()
        self.set_ref("v9")
        self.assertEqual(self.loaded()["copy"], "widgets: prod (v9) is up to date with main")
        self.assertEqual(self.card()["tickets"], [])
        self.sb.reset_answers("gh")
        self.gh_answers(compare("Chore one", "Chore two", "Chore three", total=500))
        self.set_ref("v9")
        c = self.wait_card(maintenance=3)
        self.assertEqual((c["truncated"], c["copy"]), (True, "widgets: not yet in prod (prod at v9)\n+ 3 maintenance updates\n"
                                                              "(older commits not listed)"))
        self.sb.reset_answers("gh")
        self.gh_answers(compare("ECHO-1: Add the loader", "Chore one", total=2))
        self.put_session("n1")
        self.write_in("cc-n1", "release-notes.json", json.dumps(
            {"ECHO-1": {"text": " Widgets load faster. ", "written_at": "2026-03-03T10:00:00+00:00", "epoch": 5}}))
        self.set_ref("v9")
        c = self.wait_card(maintenance=1, truncated=False)
        self.assertEqual(c["tickets"], [{"key": "ECHO-1", "title": "Add the loader", "note": "Widgets load faster.",
                                         "reverted": False}])
        self.assertEqual(c["copy"], "widgets: not yet in prod (prod at v9)\nECHO-1  Add the loader: Widgets load faster.\n"
                                    "+ 1 maintenance update")


class ReleaseSetRef(ReleaseCase):
    def test_setting_the_ref_stores_it_trimmed_forgets_the_old_result_and_compares_at_once(self):
        """Rules: R-MOD-70"""
        self.gh_answers(compare("ECHO-1: Add the loader"))
        self.start()
        self.quiet()
        self.assertEqual(self.sb.calls("gh"), [])  # no ref yet: nothing to ask
        self.assertEqual(self.set_ref("  v1.0.0\n"), (200, {"ok": True}))
        c = self.loaded()
        self.assertEqual((c["ref"], c["set_at"], c["checked_at"]), ("v1.0.0", DEFAULT_NOW, DEFAULT_NOW))
        self.assertEqual(self.rn()["prod"], {REPO: {"ref": "v1.0.0", "set_at": DEFAULT_NOW}})
        self.sb.reset_answers("gh")
        self.sb.answer("gh", ["api repos/%s/compare/v2" % REPO], stdout=json.dumps(compare("ECHO-1: Add the loader", "ECHO-2: Fix the retry")),
                       delay=6)  # the new answer takes a while, so the card is seen unloaded
        self.sb.answer("gh", ["api repos/%s" % REPO], stdout=json.dumps({"default_branch": "main"}))
        self.sb.set_now(DEFAULT_NOW + 5)  # no cadence wait: the new ref is compared at the next poll
        self.assertEqual(self.set_ref("v2"), (200, {"ok": True}))
        c = self.card()
        self.assertEqual((c["ref"], c["set_at"], c["loaded"], c["tickets"], c["copy"], c["checked_at"], c["branch"]),
                         ("v2", DEFAULT_NOW + 5, False, [], "", None, ""))
        self.eventually(lambda: any(p.endswith("compare/v2...main") for p in self.gh_paths()))
        self.assertEqual(self.rn()["prod"], {REPO: {"ref": "v2", "set_at": DEFAULT_NOW + 5}})

    def test_the_ref_survives_a_restart_and_is_compared_when_the_tracker_starts(self):
        """Rules: R-MOD-70"""
        self.gh_answers()
        self.start()
        self.set_ref("v1.0.0")
        self.loaded()
        self.sb.stop_tracker()
        self.sb.reset_calls("gh")
        self.sb.start_tracker()
        c = self.loaded()
        self.assertEqual((c["ref"], c["set_at"]), ("v1.0.0", DEFAULT_NOW))
        self.assertIn("repos/%s/compare/v1.0.0...main" % REPO, self.gh_paths())

    def test_a_ref_for_a_repository_that_is_not_listed_and_one_that_is_not_text_are_refused(self):
        """Rules: R-MOD-71"""
        self.gh_answers()
        self.start()
        self.assertEqual(self.set_ref("v1", repo="testorg/other"), (404, {"error": "testorg/other is not in release_notes"}))
        self.assertEqual(self.post(PROD, {"repo": REPO, "ref": 5}), (400, {"error": "repo and ref must be strings"}))
        self.assertEqual(self.post(PROD, {"repo": REPO}), (400, {"error": "repo and ref must be strings"}))
        self.assertEqual(self.post(PROD, {"repo": None, "ref": "v1"}), (400, {"error": "repo and ref must be strings"}))
        self.assertEqual(self.post(PROD, {"ref": "v1"}), (400, {"error": "repo and ref must be strings"}))
        self.assertEqual(self.post(PROD, {"repo": ["a"], "ref": ["b"]}), (400, {"error": "repo and ref must be strings"}))
        self.assertEqual(self.set_ref("", repo="testorg/other"), (404, {"error": "testorg/other is not in release_notes"}))
        self.assertEqual(self.post(PROD, []), (400, {"error": "body must be a JSON object"}))
        self.assertEqual((self.rn(), self.sb.calls("gh")), (None, []))

    def test_a_ref_that_is_empty_too_long_or_not_plain_is_refused_and_changes_nothing(self):
        """Rules: R-MOD-71"""
        self.gh_answers()
        self.start()
        self.set_ref("v1")
        self.loaded()
        before = self.rn()
        plain = {"error": "the ref may hold only letters, digits and . _ / -"}
        cases = [("", {"error": "the ref is empty"}), (" \t\n ", {"error": "the ref is empty"}),
                 ("v" * 101, {"error": "the ref is longer than 100 characters"}),
                 (" " + "v" * 101 + " ", {"error": "the ref is longer than 100 characters"})]
        cases += [(ref, plain) for ref in ("a b", "a?b", "a:b", "a~b", "a^b", "a\\b", "a*b", "é", "a..b", "..", "a//b", "/a",
                                           "-a", "-", "a/", "a@{1}", "a#b", "a%2Fb", "a\nb", "a b ")]
        for ref, err in cases:
            self.assertEqual(self.set_ref(ref), (400, err), repr(ref))
        self.assertEqual(self.rn(), before)
        self.assertEqual((self.card()["ref"], self.card()["loaded"]), ("v1", True))
        for ref in ("v1.2.3", "release/2026-03-03", "a_b-c.d", "v" * 100, "a/b/c", ".a", "a.", "1", "A-"):
            self.assertEqual(self.set_ref(ref), (200, {"ok": True}), ref)
            self.assertEqual(self.rn()["prod"][REPO]["ref"], ref)

    def test_the_checks_of_the_request_come_before_everything(self):
        """Rules: R-MOD-71"""
        self.start()
        for bad, expect in (({"Host": "evil.test"}, 403), ({"X-Agent-Tracker": ""}, 403), ({"Origin": "http://evil.test"}, 403)):
            self.assertEqual(self.post(PROD, {"repo": 5}, bad)[0], expect, bad)
        self.assertEqual(self.post(PROD, {"repo": 5})[0], 400)


class ReleaseGh(ReleaseCase):
    def test_gh_is_asked_for_the_default_branch_once_and_for_the_comparison_each_time(self):
        """Rules: R-MOD-72, R-MOD-73"""
        self.gh_answers()
        self.start(gh_host="ghe.example.test")
        self.set_ref("release/v1.0")
        self.loaded()
        calls = self.sb.calls("gh")
        self.assertEqual([c["argv"] for c in calls],
                         [["--hostname", "ghe.example.test", "api", "repos/" + REPO],
                          ["--hostname", "ghe.example.test", "api", "repos/%s/compare/release%%2Fv1.0...main" % REPO]])
        self.assertEqual(calls[0]["env"]["PATH"], self.sb.env["PATH"])  # no directory is put in front of it
        self.force(120)
        self.eventually(lambda: len(self.sb.calls("gh")) == 3)
        self.assertEqual(self.gh_paths()[2], "repos/%s/compare/release%%2Fv1.0...main" % REPO)  # no second branch request

    def test_a_branch_name_is_written_with_percent_escapes(self):
        """Rules: R-MOD-72"""
        self.gh_answers(branch="feature/x y~z+é.1_a-b")
        self.start()
        self.set_ref("v1")
        c = self.loaded()
        self.assertEqual(c["branch"], "feature/x y~z+é.1_a-b")
        self.assertEqual(self.gh_paths()[1], "repos/%s/compare/v1...feature%%2Fx%%20y~z%%2B%%C3%%A9.1_a-b" % REPO)

    def test_the_default_branch_is_asked_again_after_a_restart(self):
        """Rules: R-MOD-72"""
        self.gh_answers()
        self.start()
        self.set_ref("v1")
        self.loaded()
        self.sb.stop_tracker()
        self.sb.reset_calls("gh")
        self.sb.start_tracker()
        self.eventually(lambda: len(self.sb.calls("gh")) >= 2)
        self.assertEqual(self.gh_paths()[:2], ["repos/" + REPO, "repos/%s/compare/v1...main" % REPO])

    def test_comparisons_come_at_the_cadence_counted_from_when_the_last_was_due(self):
        """Rules: R-MOD-73"""
        self.gh_answers()
        self.start()
        self.set_ref("v1")
        self.loaded()

        def compares():
            return len([p for p in self.gh_paths() if "/compare/" in p])
        self.assertEqual(compares(), 1)
        self.force(119)
        self.assertEqual(compares(), 1)
        self.force(1)  # 120 after the first
        self.eventually(lambda: compares() == 2)
        self.force(119)
        self.assertEqual(compares(), 2)
        self.force(1)
        self.eventually(lambda: compares() == 3)
        self.force(1000)  # a long gap is one comparison, then 120 s from that one
        self.eventually(lambda: compares() == 4)
        self.force(119)
        self.assertEqual(compares(), 4)
        self.force(1)
        self.eventually(lambda: compares() == 5)

    def test_gh_poll_seconds_sets_the_cadence_and_all_repositories_are_compared_together(self):
        """Rules: R-MOD-73"""
        self.gh_answers()
        self.gh_answers(repo=OTHER, branch="trunk")
        self.start(repos=(REPO, OTHER, "testorg/noref"), gh_poll_seconds=30)
        self.set_ref("v1")
        self.set_ref("v2", repo=OTHER)
        self.loaded(REPO)
        self.loaded(OTHER)
        n = len(self.sb.calls("gh"))
        self.force(29)
        self.assertEqual(len(self.sb.calls("gh")), n)
        self.force(1)
        self.eventually(lambda: len(self.sb.calls("gh")) == n + 2)
        paths = self.gh_paths()[n:]
        self.assertEqual(sorted(paths), sorted(["repos/%s/compare/v1...main" % REPO, "repos/%s/compare/v2...trunk" % OTHER]))
        self.assertFalse(any("noref" in p for p in self.gh_paths()))

    def test_a_ref_set_between_comparisons_is_compared_at_once(self):
        """Rules: R-MOD-70, R-MOD-73"""
        self.gh_answers()
        self.gh_answers(repo=OTHER)
        self.start(repos=(REPO, OTHER))
        self.set_ref("v1")
        self.loaded()
        self.force(10)
        self.set_ref("v2", repo=OTHER)
        self.loaded(OTHER)  # not 110 seconds later

    def test_a_failed_comparison_keeps_the_last_good_result_and_the_next_success_clears_the_error(self):
        """Rules: R-MOD-80"""
        self.gh_answers()
        self.start()
        self.set_ref("v1")
        good = self.loaded()
        self.sb.reset_answers("gh")
        self.sb.answer("gh", ["compare/"], stderr="gh: Not Found (HTTP 404)\n", code=1)
        self.sb.answer("gh", ["api repos/%s" % REPO], stdout=json.dumps({"default_branch": "main"}))
        self.force(120)
        c = self.wait_card(error="ref v1 not found in %s" % REPO)
        self.assertEqual({k: v for k, v in c.items() if k != "error"}, {k: v for k, v in good.items() if k != "error"})
        self.sb.reset_answers("gh")
        self.gh_answers()
        self.force(120)
        self.wait_card(error="")

    def test_the_error_texts_of_a_failed_comparison(self):
        """Rules: R-MOD-80"""
        long = " ".join(["w" * 30] * 10)
        cases = [
            # (repo call answer, compare call answer, error)
            (dict(stderr="gh: Not Found (HTTP 404)\n", code=1), None, "repo %s not found" % REPO),
            (dict(stdout='{"message": "Not Found"}', stderr="gh: HTTP 404: Not Found\n", code=1), None, "repo %s not found" % REPO),
            (dict(stdout=json.dumps({})), None, "GitHub gave no default branch for %s" % REPO),
            (dict(stdout=json.dumps({"default_branch": ""})), None, "GitHub gave no default branch for %s" % REPO),
            (dict(stdout=json.dumps({"default_branch": None})), None, "GitHub gave no default branch for %s" % REPO),
            (dict(stdout=json.dumps({"default_branch": 5})), None, "GitHub gave no default branch for %s" % REPO),
            (dict(stderr="  boom\n\n second   line ", code=4), None, "gh api: exit 4: boom second line"),
            (dict(stderr="request 404 timed out", code=1), None, "gh api: exit 1: request 404 timed out"),
            (dict(stderr=long, stdout="more", code=1), None, "gh api: exit 1: " + (long + " more")[:200]),
            (dict(stdout="HTTP 404: Not Found", code=1), None, "repo %s not found" % REPO),
            (dict(stderr="y" * 210 + " HTTP 404", code=1), None, "gh api: exit 1: " + "y" * 200),
            (dict(stdout="not json"), None, "gh api: output was not JSON"),
            (dict(stdout="[1]"), None, "gh api: output was not an object"),
            (dict(stdout=json.dumps({"default_branch": "main"})), dict(stderr="HTTP 404", code=1), "ref v1 not found in %s" % REPO),
            (dict(stdout=json.dumps({"default_branch": "main"})), dict(stderr="rate limited", code=1), "gh api: exit 1: rate limited"),
            (dict(stdout=json.dumps({"default_branch": "main"})), dict(stdout=""), "gh api: output was not JSON"),
            (dict(stdout=json.dumps({"default_branch": "main"})), dict(stdout="null"), "gh api: output was not an object"),
        ]
        self.start()
        self.set_ref("v1")
        for repo_answer, compare_answer, error in cases:
            self.sb.stop_tracker()
            self.sb.reset_answers("gh")
            if compare_answer is not None:
                self.sb.answer("gh", ["compare/"], **compare_answer)
            self.sb.answer("gh", ["api repos/%s" % REPO], **repo_answer)
            self.sb.start_tracker()
            c = self.wait_card(error=error)
            self.assertEqual((c["loaded"], c["tickets"], c["copy"], c["checked_at"], c["ref"]), (False, [], "", None, "v1"), error)

    def test_the_default_branch_is_asked_again_at_the_next_comparison_after_a_failure_to_learn_it(self):
        """Rules: R-MOD-80"""
        self.sb.answer("gh", ["api repos/%s" % REPO], stderr="boom", code=1, times=1)
        self.gh_answers()
        self.start()
        self.set_ref("v1")
        self.wait_card(error="gh api: exit 1: boom")
        self.assertEqual(self.gh_paths(), ["repos/" + REPO])
        self.force(120)
        self.wait_card(loaded=True, error="")
        self.assertEqual(self.gh_paths(), ["repos/" + REPO, "repos/" + REPO, "repos/%s/compare/v1...main" % REPO])

    def test_an_answer_for_a_ref_that_was_changed_meanwhile_is_dropped(self):
        """Rules: R-MOD-81"""
        self.sb.answer("gh", ["compare/v1..."], stdout=json.dumps(compare("ECHO-1: Old ref work")), delay=8)
        self.sb.answer("gh", ["compare/v2..."], stderr="HTTP 404", code=1)
        self.sb.answer("gh", ["api repos/%s" % REPO], stdout=json.dumps({"default_branch": "main"}))
        self.start()
        self.set_ref("v1")
        self.eventually(lambda: any("compare/v1" in p for p in self.gh_paths()))
        self.assertFalse(self.card()["loaded"])  # the answer for v1 has not come yet: this is what the drop is tested on
        self.assertEqual(self.set_ref("v2"), (200, {"ok": True}))  # while the answer for v1 is still on its way
        c = self.wait_card(error="ref v2 not found in %s" % REPO)
        self.assertEqual((c["ref"], c["loaded"], c["tickets"], c["checked_at"], c["copy"]), ("v2", False, [], None, ""))
        self.quiet()
        c = self.card()
        self.assertEqual((c["loaded"], c["tickets"], c["branch"]), (False, [], ""))


class ReleaseGhTimeout(ReleaseCase):
    waits_real_time = True

    def test_a_gh_call_that_takes_more_than_30_seconds_is_stopped_and_the_tracker_keeps_answering(self):
        """Rules: R-MOD-82"""
        self.sb.answer("gh", ["api repos/%s" % REPO], stdout=json.dumps({"default_branch": "main"}), delay=60)
        self.start()
        began = time.monotonic()  # before the ref is set, so the call cannot have begun earlier
        self.set_ref("v1")
        self.eventually(lambda: self.sb.calls("gh"))
        for _ in range(5):  # the snapshot is served while gh hangs
            t = time.monotonic()
            self.cards()
            self.assertLess(time.monotonic() - t, 5)
            time.sleep(0.5)
        c = self.wait_card(loaded=False, ref="v1")
        self.assertEqual(c["error"], "")
        c = self.eventually(lambda: self.card()["error"] and self.card(), timeout=60)
        elapsed = time.monotonic() - began
        self.assertGreater(elapsed, 29.5)  # stopped after 30 s, not earlier (load only makes it later)
        self.assertLess(elapsed, 42)
        self.assertTrue(c["error"].startswith("gh failed to run: "), c["error"])
        self.assertEqual((c["loaded"], c["tickets"]), (False, []))


class ReleaseTicketLines(ReleaseCase):
    def card_of(self, data, **cfg):
        self.sb.stop_tracker()
        self.sb.reset_answers("gh")
        self.gh_answers(data)
        self.sb.start_tracker()
        return self.loaded()

    def test_tickets_are_the_first_key_of_each_first_line_listed_newest_first_and_the_rest_is_maintenance(self):
        """Rules: R-MOD-74"""
        self.start(standup_jira_projects=["ECHO"])
        self.set_ref("v1")
        c = self.card_of(compare(
            "ECHO-1: First (#1)",                       # oldest
            "OTHER-5: Another project (#2)",
            "ECHO-2: Second\n\nECHO-9 in the body",
            "No key at all",
            "ECHO-1: First again, later (#3)",
            "Add ECHO-3 and ECHO-2 together",
            "  ECHO-4  : leading spaces",
            "Body only\nECHO-8: second line"))        # newest
        self.assertEqual([(t["key"], t["title"]) for t in c["tickets"]],
                         [("ECHO-4", "leading spaces"), ("ECHO-3", "Add ECHO-3 and ECHO-2 together"),
                          ("ECHO-1", "First again, later"), ("ECHO-2", "Second")])
        self.assertEqual((c["maintenance"], c["truncated"]), (3, False))

    def test_the_title_of_a_line_loses_one_leading_key_and_the_pull_request_number(self):
        """Rules: R-MOD-74"""
        self.start()
        self.set_ref("v1")
        msgs = ["ECHO-1: Add retry (#34)", "[ECHO-2] Add queue (#5)", "[ECHO-3]: Add cache", "ECHO-4 Add log (#6)",
                "Add backoff for ECHO-5 (#7)", "ECHO-6: (#8)", "[ECHO-7]", "ECHO-8:   Spaces   ", "ECHO-9: Two (#1) in (#2)",
                "ECHO-10: Keep (#12) middle", "ECHO-11: No number (#x)", "ECHO-12: A (#3)  ", "[ECHO-14][ECHO-15] x",
                "OTHER-1: ECHO-13 thing"]
        c = self.card_of(compare(*msgs))
        self.assertEqual({t["key"]: t["title"] for t in c["tickets"]},
                         {"ECHO-1": "Add retry", "ECHO-2": "Add queue", "ECHO-3": "Add cache", "ECHO-4": "ECHO-4 Add log",
                          "ECHO-5": "Add backoff for ECHO-5", "ECHO-6": "ECHO-6: (#8)", "ECHO-7": "[ECHO-7]",
                          "ECHO-8": "Spaces", "ECHO-9": "Two (#1) in", "ECHO-10": "Keep (#12) middle",
                          "ECHO-11": "No number (#x)", "ECHO-12": "A", "ECHO-14": "[ECHO-15] x",
                          "ECHO-13": "ECHO-13 thing"})

    def test_a_ticket_is_reverted_when_any_of_its_commits_starts_with_revert(self):
        """Rules: R-MOD-74"""
        self.start()
        self.set_ref("v1")
        c = self.card_of(compare("ECHO-1: Add retry", 'Revert "ECHO-1: Add retry"', "ECHO-2: Other", 'ECHO-3: Revert "x"',
                                 'Revert "ECHO-4: Gone"', "ECHO-4: Gone", 'revert "ECHO-5: lower"', "ECHO-5: lower"))
        self.assertEqual({t["key"]: t["reverted"] for t in c["tickets"]},
                         {"ECHO-1": True, "ECHO-2": False, "ECHO-3": False, "ECHO-4": True, "ECHO-5": False})
        self.assertEqual([t["key"] for t in c["tickets"]], ["ECHO-5", "ECHO-4", "ECHO-3", "ECHO-2", "ECHO-1"])
        self.assertEqual(c["tickets"][-1]["title"], 'Revert "ECHO-1: Add retry"')  # the newest commit of ECHO-1 gives the title

    def test_the_list_is_truncated_only_when_the_total_is_a_whole_number_above_the_commits_listed(self):
        """Rules: R-MOD-74"""
        self.start()
        self.set_ref("v1")
        for total, want in ((3, False), (4, True), (1000, True), (2, False), (4.0, False), (3.5, False), ("9", False), (None, False)):
            data = compare("ECHO-1: a", "ECHO-2: b", "ECHO-3: c")
            data["total_commits"] = total
            self.assertEqual(self.card_of(data)["truncated"], want, repr(total))
        data = compare("ECHO-1: a")
        del data["total_commits"]
        self.assertEqual(self.card_of(data)["truncated"], False)

    def test_odd_compare_answers_have_no_tickets_and_count_entries_without_a_message_as_maintenance(self):
        """Rules: R-MOD-74"""
        self.start()
        self.set_ref("v1")
        c = self.card_of({"commits": [None, {}, {"commit": {}}, {"commit": {"message": None}}, {"commit": {"message": ""}}], "total_commits": 5})
        self.assertEqual((c["tickets"], c["maintenance"], c["truncated"]), ([], 5, False))
        for data in ({}, {"commits": "x"}, {"commits": None, "total_commits": 4}):
            c = self.card_of(data)
            self.assertEqual((c["tickets"], c["maintenance"], c["loaded"], c["error"]), ([], 0, True, ""), data)
        self.assertEqual(self.card()["copy"], "widgets: prod (v1) is up to date with main")

    def test_only_the_projects_of_standup_jira_projects_make_tickets(self):
        """Rules: R-MOD-74"""
        self.start(standup_jira_projects=["ECHO", "ALPHA"])
        self.set_ref("v1")
        c = self.card_of(compare("ALPHA-1: a", "ECHO-2: b", "BETA-3: c"))
        self.assertEqual(([t["key"] for t in c["tickets"]], c["maintenance"]), (["ECHO-2", "ALPHA-1"], 1))
        self.sb.stop_tracker()
        self.cfg(release_notes=[{"repo": REPO}], standup_jira_projects=[])
        self.sb.start_tracker()
        c = self.wait_card(maintenance=3)
        self.assertEqual(c["tickets"], [])


class ReleaseTitles(ReleaseCase):
    def acli_default(self, **by_key):
        self.sb.reset_answers("acli")
        for key, summary in by_key.items():
            self.sb.answer("acli", ["view %s " % key.replace("_", "-")], stdout=json.dumps(issue(key.replace("_", "-"), summary=summary)))

    def asked(self):
        return [c["argv"][3] for c in self.sb.calls("acli")]

    def titles(self):
        return (self.rn() or {}).get("titles")

    def test_a_ticket_shows_its_jira_title_and_the_title_is_kept_for_a_day(self):
        """Rules: R-MOD-75, R-MOD-76"""
        self.gh_answers(compare("ECHO-1: Subject one (#1)", "ECHO-2: Subject two (#2)"))
        self.acli_default(ECHO_1="  Jira one  ", ECHO_2="")
        self.start(acli_path=self.tool_elsewhere("acli")[0])
        self.set_ref("v1")
        c = self.loaded()
        self.assertEqual([(t["key"], t["title"]) for t in c["tickets"]], [("ECHO-2", "Subject two"), ("ECHO-1", "Jira one")])
        self.assertEqual(self.asked(), ["ECHO-2", "ECHO-1"])  # the newest first
        self.assertEqual(self.titles(), {"ECHO-1": {"at": DEFAULT_NOW, "title": "Jira one"},
                                         "ECHO-2": {"at": DEFAULT_NOW, "title": ""}})
        self.assertEqual(self.sb.calls("acli")[0]["argv"], ["jira", "workitem", "view", "ECHO-2", "--fields",
                                                            "summary,parent,issuetype", "--json"])
        self.assertEqual(os.path.realpath(self.sb.calls("acli")[0]["cwd"]), os.path.realpath(self.sb.home))
        self.assertEqual(self.sb.calls("acli")[0]["env"]["PATH"], self.tool_elsewhere("acli")[1] + ":" + self.sb.env["PATH"])
        # asked again only when a day (on the clock) has passed since it was stamped
        for t, n in ((DEFAULT_NOW + DAY - 1, 2), (DEFAULT_NOW + DAY, 4)):
            self.sb.set_now(t)
            self.assertEqual(self.set_ref("v1"), (200, {"ok": True}))
            self.eventually(lambda: self.card()["checked_at"] == t)
            self.assertEqual(len(self.asked()), n, t)

    def test_a_failed_lookup_is_logged_stamped_and_keeps_an_older_title_and_a_title_with_no_text_is_stamped_too(self):
        """Rules: R-MOD-76"""
        self.gh_answers(compare("ECHO-1: Subject one", "ECHO-2: Subject two", "ECHO-3: Subject three"))
        write_atomic(os.path.join(self.sb.state, "release-notes.json"), json.dumps(
            {"titles": {"ECHO-1": {"at": DEFAULT_NOW - DAY, "title": "Old good title"}, "ECHO-2": {"at": DEFAULT_NOW - 5 * DAY, "title": "Older"}}}))
        self.sb.answer("acli", ["view ECHO-3 "], stderr="Issue does not exist\n", code=1)
        self.sb.answer("acli", ["view ECHO-2 "], stderr="down\n", code=2)
        self.sb.answer("acli", ["view ECHO-1 "], stdout="not json")
        self.start(acli_path=os.path.join(self.sb.bin, "acli"))
        self.set_ref("v1")
        c = self.loaded()
        self.assertEqual([(t["key"], t["title"]) for t in c["tickets"]],
                         [("ECHO-3", "Subject three"), ("ECHO-2", "Older"), ("ECHO-1", "Old good title")])
        self.assertEqual(self.titles(), {"ECHO-1": {"at": DEFAULT_NOW, "title": "Old good title"},
                                         "ECHO-2": {"at": DEFAULT_NOW, "title": "Older"},
                                         "ECHO-3": {"at": DEFAULT_NOW, "title": ""}})
        log = self.sb.tracker_log().splitlines()
        for key, why in (("ECHO-3", "Issue does not exist"), ("ECHO-2", "acli exit 2: down"), ("ECHO-1", "acli output was not JSON")):
            self.assertTrue(any(l.endswith("release notes: no Jira title for %s: %s" % (key, why)) for l in log), (key, log[-5:]))
        self.sb.reset_calls("acli")
        self.force(120)
        self.eventually(lambda: self.card()["checked_at"] == DEFAULT_NOW + 120)
        self.assertEqual(self.sb.calls("acli"), [])  # failures are not asked for again within the day

    def test_a_title_fresh_in_the_file_is_used_without_asking(self):
        """Rules: R-MOD-76"""
        self.gh_answers(compare("ECHO-1: Subject one", "ECHO-2: Subject two"))
        write_atomic(os.path.join(self.sb.state, "release-notes.json"), json.dumps(
            {"titles": {"ECHO-1": {"at": DEFAULT_NOW - DAY + 1, "title": "Fresh title"}}}))
        self.acli_default(ECHO_2="Asked title")
        self.start(acli_path=os.path.join(self.sb.bin, "acli"))
        self.set_ref("v1")
        c = self.loaded()
        self.assertEqual(self.asked(), ["ECHO-2"])
        self.assertEqual({t["key"]: t["title"] for t in c["tickets"]}, {"ECHO-1": "Fresh title", "ECHO-2": "Asked title"})

    def test_at_most_ten_titles_are_asked_for_in_a_comparison_and_the_rest_at_the_next(self):
        """Rules: R-MOD-76"""
        self.gh_answers(compare(*["ECHO-%d: Subject %d" % (n, n) for n in range(1, 13)]))
        self.sb.answer("acli", ["view"], stdout=json.dumps(issue("X", summary="From Jira")))
        self.start(acli_path=os.path.join(self.sb.bin, "acli"))
        self.set_ref("v1")
        self.loaded()
        self.assertEqual(self.asked(), ["ECHO-%d" % n for n in range(12, 2, -1)])
        titles = {t["key"]: t["title"] for t in self.card()["tickets"]}
        self.assertEqual((titles["ECHO-12"], titles["ECHO-3"], titles["ECHO-2"], titles["ECHO-1"]),
                         ("From Jira", "From Jira", "Subject 2", "Subject 1"))
        self.force(120)
        self.wait_card(checked_at=DEFAULT_NOW + 120)
        self.eventually(lambda: len(self.asked()) == 12)
        self.assertEqual(self.asked()[10:], ["ECHO-2", "ECHO-1"])

    def test_lookups_stop_once_five_seconds_of_the_clock_have_gone_and_the_rest_wait_for_the_next_comparison(self):
        """Rules: R-MOD-76"""
        self.gh_answers(compare("ECHO-1: Subject one", "ECHO-2: Subject two", "ECHO-3: Subject three"))
        self.sb.answer("acli", ["view"], stdout=json.dumps(issue("X", summary="From Jira")), delay=8)
        self.start(acli_path=os.path.join(self.sb.bin, "acli"))
        self.set_ref("v1")
        self.eventually(lambda: self.asked())
        self.sb.set_now(DEFAULT_NOW + 6)  # six seconds on the clock pass during the first lookup
        c = self.wait_card(loaded=True)
        self.quiet()
        self.assertEqual(self.asked(), ["ECHO-3"])
        self.assertEqual(self.titles(), {"ECHO-3": {"at": DEFAULT_NOW, "title": "From Jira"}})
        self.assertEqual([t["title"] for t in c["tickets"]], ["From Jira", "Subject two", "Subject one"])
        self.sb.reset_answers("acli")
        self.sb.answer("acli", ["view"], stdout=json.dumps(issue("X", summary="From Jira")))
        self.force(120)
        self.eventually(lambda: self.asked() == ["ECHO-3", "ECHO-2", "ECHO-1"])

    def test_with_no_acli_the_subjects_are_the_titles_and_nothing_is_run_or_logged(self):
        """Rules: R-MOD-76, R-MOD-75"""
        self.gh_answers(compare("ECHO-1: Subject one"))
        self.start()  # acli_path points at a file that is not there
        self.set_ref("v1")
        c = self.loaded()
        self.assertEqual((c["tickets"][0]["title"], self.sb.calls("acli"), self.titles()), ("Subject one", [], {}))
        self.assertFalse(any("no Jira title" in l for l in self.sb.tracker_log().splitlines()))


class ReleaseNotesMerge(ReleaseCase):
    def note(self, text="Widgets load faster.", epoch=100, written="2026-03-03T10:00:00+00:00"):
        return {"text": text, "written_at": written, "epoch": epoch}

    def put_notes(self, sid, notes):
        key = self.put_session(sid)
        self.write_in(key, "release-notes.json", notes if isinstance(notes, str) else json.dumps(notes))
        return key

    def stored(self):
        return (self.rn() or {}).get("notes", {})

    def wait_stored(self, ticket, **want):
        def ok():
            n = self.stored().get(ticket)
            return n if n is not None and all(n.get(k) == v for k, v in want.items()) else None
        return self.eventually(ok)

    def test_a_note_written_by_an_agent_is_merged_stored_and_shown_on_the_ticket(self):
        """Rules: R-MOD-77, R-MOD-78"""
        self.gh_answers(compare("ECHO-1: Subject one", "ECHO-2: Subject two"))
        self.start()
        key = self.put_notes("a", {"ECHO-1": self.note(" Widgets load faster. ", 100),
                                   "ECHO-9": {"text": "Not on the card.", "epoch": 7}})
        self.wait_stored("ECHO-9")
        self.assertEqual(self.stored()["ECHO-9"], {"text": "Not on the card.", "written_at": "", "epoch": 7.0, "session": key})
        raw = read_text(os.path.join(self.sb.state, "release-notes.json"))
        self.assertIn('"epoch": 7.0', raw)  # stored as a number with a fraction part
        self.assertEqual(self.stored()["ECHO-1"], {"text": "Widgets load faster.", "written_at": "2026-03-03T10:00:00+00:00",
                                                    "epoch": 100.0, "session": key})
        self.set_ref("v1")
        c = self.loaded()
        self.assertEqual({t["key"]: t["note"] for t in c["tickets"]}, {"ECHO-1": "Widgets load faster.", "ECHO-2": ""})

    def test_the_note_with_the_larger_epoch_wins_and_the_stored_one_wins_a_tie(self):
        """Rules: R-MOD-77"""
        self.start()
        a = self.put_notes("a", {"ECHO-1": self.note("From a.", 100)})
        self.wait_stored("ECHO-1", text="From a.")
        self.put_notes("b", {"ECHO-1": self.note("From b, same epoch.", 100), "ECHO-2": self.note("B two.", 50)})
        self.wait_stored("ECHO-2")
        self.assertEqual((self.stored()["ECHO-1"]["text"], self.stored()["ECHO-1"]["session"]), ("From a.", a))
        c = self.put_notes("c", {"ECHO-1": self.note("From c, newer.", 100.5)})
        self.wait_stored("ECHO-1", text="From c, newer.")
        self.assertEqual(self.stored()["ECHO-1"]["session"], c)
        self.put_notes("d", {"ECHO-1": self.note("From d, older.", 99), "ECHO-2": self.note("D two, newer.", 51)})
        self.wait_stored("ECHO-2", text="D two, newer.")
        self.assertEqual(self.stored()["ECHO-1"]["text"], "From c, newer.")

    def test_a_note_that_would_be_refused_or_has_a_bad_epoch_is_skipped_and_the_others_are_merged(self):
        """Rules: R-MOD-77"""
        self.start()
        self.put_notes("a", {
            "ECHO-1": self.note("Fine.", 1),
            "echo-2": self.note("Bad ticket.", 2), "ECHO-3": self.note("Two\nlines.", 3), "ECHO-4": self.note("   ", 4),
            "ECHO-5": self.note("See https://example.test now.", 5), "ECHO-6": self.note("See www.example.test now.", 6),
            "ECHO-7": self.note("x" * 301, 7), "ECHO-8": self.note("Epoch is a boolean.", True),
            "ECHO-9": self.note("Epoch is text.", "5"), "ECHO-10": {"text": 5, "epoch": 5}, "ECHO-11": "just text",
            "ECHO-12": {"text": "No epoch."}, "ECHO-13": self.note("Epoch is null.", None), "ECHO-14": [1],
            "ECHO-15": self.note("x" * 300, 15), "ECHO-16": self.note("Last.", 16)})
        self.wait_stored("ECHO-16")
        self.assertEqual(sorted(self.stored()), ["ECHO-1", "ECHO-15", "ECHO-16"])
        self.assertEqual(self.stored()["ECHO-15"]["text"], "x" * 300)

    def test_an_epoch_that_is_not_a_finite_number_is_skipped(self):
        """Rules: R-MOD-77"""
        self.start()
        self.put_notes("a", '{"ECHO-1": {"text": "Nan.", "epoch": NaN}, "ECHO-2": {"text": "Inf.", "epoch": Infinity},'
                            ' "ECHO-3": {"text": "Minus.", "epoch": -Infinity}, "ECHO-4": {"text": "Big.", "epoch": 1e999},'
                            ' "ECHO-5": {"text": "Fine.", "epoch": 3}, "ECHO-6": {"text": "Zero.", "epoch": 0}}')
        self.wait_stored("ECHO-5")
        self.assertEqual(sorted(self.stored()), ["ECHO-5", "ECHO-6"])

    def test_a_file_that_is_not_an_object_is_skipped_and_other_sessions_are_still_merged(self):
        """Rules: R-MOD-77"""
        self.start()
        for sid, text in (("a", "not json"), ("b", "[1, 2]"), ("c", "")):
            self.put_notes(sid, text)
        self.put_notes("d", {"ECHO-1": self.note("Fine.", 1)})
        self.wait_stored("ECHO-1")
        self.assertEqual(sorted(self.stored()), ["ECHO-1"])

    def test_a_stored_note_with_an_epoch_that_is_not_a_number_is_replaced_by_a_valid_note(self):
        """Rules: R-MOD-77"""
        write_atomic(os.path.join(self.sb.state, "release-notes.json"), json.dumps(
            {"notes": {"ECHO-1": {"text": "Bad stored.", "written_at": "w", "epoch": "x", "session": "cc-old"}}}))
        self.start()
        self.put_notes("a", {"ECHO-1": self.note("Valid.", 1)})
        self.wait_stored("ECHO-1", text="Valid.")

    def test_notes_stay_after_the_sessions_folder_is_gone(self):
        """Rules: R-MOD-77"""
        self.gh_answers(compare("ECHO-1: Subject one"))
        self.start()
        key = self.put_notes("a", {"ECHO-1": self.note("Kept.", 1)})
        self.wait_stored("ECHO-1")
        folder = os.path.join(self.sb.state, key)

        def removed():  # the tracker may write into the folder while it is being removed: try again
            shutil.rmtree(folder, ignore_errors=True)
            return not os.path.exists(folder)
        self.eventually(removed)
        self.sb.wait_polls(2)
        self.assertEqual(self.stored()["ECHO-1"]["text"], "Kept.")
        self.sb.stop_tracker()
        self.sb.start_tracker()
        self.set_ref("v1")
        self.assertEqual(self.loaded()["tickets"][0]["note"], "Kept.")

    def test_a_file_is_read_again_when_its_modification_time_changed(self):
        """Rules: R-MOD-77"""
        self.start()
        key = self.put_notes("a", {"ECHO-1": self.note("First.", 1)})
        self.wait_stored("ECHO-1")
        path = os.path.join(self.sb.state, key, "release-notes.json")
        seen = os.stat(path)
        write_atomic(path, json.dumps({"ECHO-1": self.note("Second.", 2)}))
        os.utime(path, ns=(seen.st_atime_ns, seen.st_mtime_ns))  # same modification time: not read again
        self.sb.wait_polls(3)
        self.assertEqual(self.stored()["ECHO-1"]["text"], "First.")
        os.utime(path, (seen.st_atime + 5, seen.st_mtime + 5))
        self.wait_stored("ECHO-1", text="Second.")

    def test_a_note_saved_by_the_agent_command_is_merged(self):
        """Rules: R-MOD-77"""
        self.start()
        key = self.put_session("a")
        r = self.sb.run("bin/agent-state", "release-note", key, "ECHO-123", "Widgets now retry once.")
        self.assertEqual((r.returncode, r.stdout), (0, "release note saved for ECHO-123\n"))
        n = self.wait_stored("ECHO-123")
        self.assertEqual(n, {"text": "Widgets now retry once.", "written_at": "2026-03-03T10:00:00+00:00",
                             "epoch": DEFAULT_NOW, "session": key})


class ReleaseFile(ReleaseCase):
    def test_the_file_holds_notes_prod_and_titles_and_is_written_when_one_of_them_changes(self):
        """Rules: R-MOD-83, R-MOD-70"""
        self.start()
        self.assertIsNone(self.rn())
        self.set_ref("v1")
        self.assertEqual(self.rn(), {"notes": {}, "prod": {REPO: {"ref": "v1", "set_at": DEFAULT_NOW}}, "titles": {}})
        self.assertEqual(sorted(os.listdir(self.sb.state)).count("release-notes.json"), 1)

    def test_a_file_that_is_not_an_object_or_has_members_of_another_type_counts_as_empty(self):
        """Rules: R-MOD-83"""
        self.gh_answers()
        for raw in ("[1, 2]", "not json", "", '{"notes": [], "prod": 5, "titles": "x"}',
                    '{"prod": {"%s": "v1"}}' % REPO, '{"prod": {"%s": {"ref": 5}}}' % REPO, '{"prod": {"%s": [1]}}' % REPO):
            self.sb.stop_tracker()
            write_atomic(os.path.join(self.sb.state, "release-notes.json"), raw)
            self.start()
            self.sb.wait_polls(2)
            c = self.card()
            self.assertEqual((c["ref"], c["loaded"], c["error"]), ("", False, ""), raw)
        self.assertEqual(self.sb.calls("gh"), [])

    def test_stored_prod_titles_and_notes_are_read_at_start_up(self):
        """Rules: R-MOD-83"""
        self.gh_answers(compare("ECHO-1: Subject one"))
        write_atomic(os.path.join(self.sb.state, "release-notes.json"), json.dumps({
            "prod": {REPO: {"ref": "v7", "set_at": 42.0}},
            "titles": {"ECHO-1": {"at": DEFAULT_NOW, "title": "Stored title"}},
            "notes": {"ECHO-1": {"text": "Stored note.", "written_at": "w", "epoch": 3.0, "session": "cc-x"}}}))
        self.start()
        c = self.loaded()
        self.assertEqual((c["ref"], c["set_at"]), ("v7", 42.0))
        self.assertEqual(c["tickets"], [{"key": "ECHO-1", "title": "Stored title", "note": "Stored note.", "reverted": False}])
