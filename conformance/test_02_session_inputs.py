"""Stage 2 conformance: the inputs that tell the tracker about sessions.

Covers the Claude Code hook (bin/cc-hook), the agent-state command, background work read from a transcript,
the Claude Code collector (liveness, titles, finish requests), the OpenCode collector (a fake `opencode` on
PATH answers `opencode api get <path>`) and the OpenCode plugin (driven with Node and a fake plugin context).
Rules are in spec/02-session-inputs.md; each test names the rules it checks on a `Rules:` line.
"""
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from urllib.parse import quote

from harness import DEFAULT_NOW, IMPL, TrackerCase
from harness.sandbox import FAKE, read_json, write_atomic

SID = "0b9c1f3e-1111-2222-3333-444455556666"
KEY = "cc-" + SID


def real_node():
    """The node binary, found on the real PATH (the sandbox's PATH has only the fakes). A version manager's shim needs
    the real HOME, so ask node itself where the real binary is; None (the plugin tests skip) when that fails."""
    found = shutil.which("node")
    if not found:
        return None
    try:
        out = subprocess.run([found, "-p", "process.execPath"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


NODE = real_node()
PS_START = "Tue Mar  3 09:59:00 2026"  # what the fake `ps` answers for `lstart` unless a test says otherwise
USAGE = ('usage: agent-state title <key> "<text>" | summary <key> "<text>" | log <key> "<text>" | done <key>\n'
         '       | record <key> "<text>"|-   ("-" reads the record from stdin)\n'
         '       | release-note <key> <TICKET> "<one sentence>"\n'
         'key looks like cc-<session id>; Claude Code shows it in the SessionStart context.\n')
CONTEXT = ('{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "Agent-tracker key: `%s`. '
           'This is a top-level session tracked by the agent tracker. Follow the `agent-state` skill (title and '
           'summary at the start, summary again at milestones, one work-log line per accomplishment, done when the '
           'user confirms the task is finished). Subagents: do nothing."}}')
MISSING_FM = "missing frontmatter: start with a '---' line, end it with another"
SKILL_FRONT = """---
name: agent-state
description: "Use in every top-level Claude Code or OpenCode session (never a subagent) to report to the agent tracker: a short title and summary once the task is understood, the summary again at milestones, one work-log line per accomplishment, a release-note sentence when a PR merges, and done when the user confirms the task is finished or says /done."
---
"""
SKILL_ROWS = [
    '| OpenCode | Call the tools `agent_state_title`, `agent_state_summary`, `agent_state_log`, `agent_state_record`, `agent_state_done` (and `agent_state_release_note`, see the Release note row). No key needed. `/done` does the same as `agent_state_done`. |',
    '| Claude Code | Run `@AGENT_STATE@ <title\\|summary\\|log\\|done> <key> "<text>"` via Bash. The key (`cc-<session id>`) is in the `SessionStart` context line "Agent-tracker key: …". If you can\'t see that line, skip reporting rather than guess a key. |',
    '| Record (Claude Code) | Run `@AGENT_STATE@ record <key> - <<\'EOF\' … EOF` via Bash, with the record between the heredoc lines. The heredoc must be quoted (`\'EOF\'`) so `$` and backticks survive. The `-` means "read the text from stdin". In OpenCode, call `agent_state_record`. |',
    '| Release note | Run `@AGENT_STATE@ release-note <key> <TICKET> "<sentence>"` via Bash. In OpenCode, call `agent_state_release_note`. |',
]
RECORD = "---\nweight: normal\noutcome: shipped\ntickets: [ECHO-123]\nrepos: [testorg/widgets]\nprs: []\n---\nFixed the widget loader.\n"


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def ev(name, **kw):
    event = {"session_id": SID, "hook_event_name": name}
    event.update(kw)
    return event


def rec(front, body="Fixed the widget loader."):
    """A record: a frontmatter block (lines joined by newlines), then the body."""
    return "---\n" + front + "\n---\n" + body


def words(n):
    return " ".join(["word"] * n)


class InputsCase(TrackerCase):
    """Helpers shared by the stage's tests."""

    def eventually(self, fn, timeout=15.0):
        return self.sb.wait_until(fn, "condition", timeout)

    def session_dir(self, key=KEY):
        return os.path.join(self.sb.state, key)

    def facts(self, key=KEY):
        return read_json(os.path.join(self.session_dir(key), "facts.json"), {})

    def row(self, key=KEY):
        for r in self.sb.api_state()["sessions"]:
            if r["key"] == key:
                return r
        return None

    def mk_session(self, key=KEY):
        """The folder agent-state insists on (the tracker or the hook would have made it)."""
        os.makedirs(self.session_dir(key), exist_ok=True)

    def agent_state(self, *args, **kw):
        return self.sb.run("bin/agent-state", *args, **kw)

    def cc_facts(self, **kw):
        """The facts of a Claude Code session that stopped ten seconds ago; its process is not recorded."""
        d = {"harness": "cc", "session_id": "x", "state": "waiting", "kind": "turn-ended", "since": self.sb.now - 10,
             "dir": "/work/widgets", "prompt": "Fix the widget", "needs": "", "updated": self.sb.now - 10, "seq_ns": 1,
             "pid": None, "pid_start": "", "title_off": False}
        d.update(kw)
        return d

    def hand_session(self, key, facts=None, **files):
        """A session folder written by hand: facts.json (a dict) and any other files (name -> text)."""
        d = self.session_dir(key)
        os.makedirs(d, exist_ok=True)
        if facts is not None:
            write_atomic(os.path.join(d, "facts.json"), json.dumps(facts))
        for name, text in files.items():
            write_atomic(os.path.join(d, name.replace("_", ".")), text)


# ---------------------------------------------------------------------------------------------------------------------


class Hook(InputsCase):
    def start(self, s=None, **kw):
        s = s or self.sb.session_proc()
        event = ev("SessionStart", source="startup", cwd=self.sb.root)
        event.update(kw)
        s.hook(event)
        return s

    def state_kind(self):
        f = self.facts()
        return f["state"], f["kind"]

    def test_input_that_is_not_a_json_object_has_no_effect(self):
        """Rules: R-SES-01"""
        for stdin in ("", "   ", "not json", "[1]", "null", '"text"', "5", "true", '{"a": '):
            with self.subTest(stdin=stdin):
                r = self.sb.run("bin/cc-hook", stdin=stdin)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])

    def test_events_that_do_not_count_have_no_effect_and_print_nothing(self):
        """Rules: R-SES-02"""
        s = self.sb.session_proc()
        cases = [("subagent SessionStart", ev("SessionStart", agent_id="sub-1")),
                 ("subagent Stop", ev("Stop", agent_id="sub-1", agent_type="Explore")),
                 ("unknown name", ev("Whatever")), ("lowercase name", ev("stop")), ("name not a string", ev(5)),
                 ("no name", {"session_id": SID}), ("session id not a string", dict(ev("SessionStart"), session_id=5)),
                 ("no session id", {"hook_event_name": "SessionStart"}),
                 ("session id with a slash", dict(ev("SessionStart"), session_id="a/b")),
                 ("empty session id", dict(ev("SessionStart"), session_id="")),
                 ("Notification", ev("Notification")), ("SubagentStop", ev("SubagentStop"))]
        for label, event in cases:
            with self.subTest(label):
                self.assertEqual(s.hook(event), "")
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])
        self.start(s)  # the same process still works: nothing above spoiled it
        self.assertEqual(self.state_kind(), ("waiting", "turn-ended"))

    def test_a_falsy_agent_id_does_not_make_an_event_a_subagents(self):
        """Rules: R-SES-03"""
        s = self.sb.session_proc()
        for value in ("", None, 0, False, []):
            with self.subTest(agent_id=value):
                shutil.rmtree(self.session_dir(), ignore_errors=True)
                self.assertEqual(s.hook(ev("SessionStart", agent_id=value)), CONTEXT % KEY)
                self.assertEqual(self.state_kind(), ("waiting", "turn-ended"))

    def test_session_start_resets_to_waiting_unless_the_source_is_compact(self):
        """Rules: R-SES-04"""
        s = self.start()
        self.assertEqual(self.state_kind(), ("waiting", "turn-ended"))
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        s.hook(ev("SessionStart", source="compact"))
        self.assertEqual(self.state_kind(), ("running", None))
        s.hook(ev("PreToolUse", tool_name="AskUserQuestion"))
        s.hook(ev("SessionStart", source="compact"))
        self.assertEqual(self.state_kind(), ("waiting", "question"))
        for source in ({}, {"source": "startup"}, {"source": "resume"}, {"source": "clear"}, {"source": "Compact"}):
            with self.subTest(source=source):
                s.hook(ev("PreToolUse", tool_name="Bash"))
                self.assertEqual(self.state_kind(), ("running", None))
                s.hook(ev("SessionStart", **source))
                self.assertEqual(self.state_kind(), ("waiting", "turn-ended"))
        fresh = "1c0d2f4e-1111-2222-3333-444455556666"  # a first event with source compact: the defaults
        self.sb.session_proc().hook(dict(ev("SessionStart", source="compact"), session_id=fresh))
        facts = self.facts("cc-" + fresh)
        self.assertEqual((facts["state"], facts["kind"]), ("waiting", "turn-ended"))
        path = os.path.join(self.session_dir(), "facts.json")
        for recorded, expected in (({"state": "running"}, ("running", "turn-ended")),  # no kind: turn-ended
                                   ({"state": "running", "kind": None}, ("running", None)),
                                   ({"state": None, "kind": "question"}, ("waiting", "question")),
                                   ({"state": None}, ("waiting", "turn-ended"))):
            with self.subTest(recorded=recorded):
                facts = {k: v for k, v in self.facts().items() if k not in ("state", "kind")}
                facts.update(recorded)
                write_atomic(path, json.dumps(facts))
                s.hook(ev("SessionStart", source="compact"))
                self.assertEqual(self.state_kind(), expected)

    def test_session_start_records_the_parent_process_and_when_it_started(self):
        """Rules: R-SES-05"""
        s = self.start()
        facts = self.facts()
        self.assertEqual((facts["pid"], facts["pid_start"]), (s.pid, PS_START))
        self.assertIn(["-o", "lstart=", "-p", str(s.pid)], [c["argv"] for c in self.sb.calls("ps")])
        self.sb.ps(s.pid, lstart="Tue Mar  3 10:30:00 2026")  # the process "restarted": a new start time is recorded
        self.start(s)
        self.assertEqual(self.facts()["pid_start"], "Tue Mar  3 10:30:00 2026")
        other = self.sb.session_proc()  # the session resumed from another process
        self.start(other, source="resume")
        self.assertEqual((self.facts()["pid"], self.facts()["pid_start"]), (other.pid, PS_START))
        blind = self.sb.session_proc()  # a process the fake ps does not know prints nothing
        table = read_json(os.path.join(self.sb.test, "fakes", "ps.json"), {})
        del table[str(blind.pid)]
        write_atomic(os.path.join(self.sb.test, "fakes", "ps.json"), json.dumps(table))
        self.start(blind)
        self.assertEqual((self.facts()["pid"], self.facts()["pid_start"]), (blind.pid, ""))
        slow = self.sb.session_proc()  # a ps that takes more than 2 seconds counts as no answer
        self.sb.ps(slow.pid, delay={"lstart": 4})
        self.start(slow)
        self.assertEqual((self.facts()["pid"], self.facts()["pid_start"]), (slow.pid, ""))

    def test_other_events_record_the_process_only_when_none_is_recorded(self):
        """Rules: R-SES-06"""
        first, second = self.sb.session_proc(), self.sb.session_proc()
        first.hook(ev("PreToolUse", tool_name="Bash"))  # no SessionStart before it
        self.assertEqual((self.facts()["pid"], self.facts()["pid_start"]), (first.pid, PS_START))
        second.hook(ev("PostToolUse", tool_name="Bash"))
        second.hook(ev("Stop"))
        self.assertEqual(self.facts()["pid"], first.pid)
        ended = "1c0d2f4e-1111-2222-3333-444455556666"
        second.hook(dict(ev("SessionEnd"), session_id=ended))  # SessionEnd never records a process
        facts = self.facts("cc-" + ended)
        self.assertEqual(facts["state"], "ended")
        self.assertNotIn("pid", facts)
        self.assertNotIn("pid_start", facts)

    def test_a_prompt_runs_the_session(self):
        """Rules: R-SES-07"""
        s = self.start()
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        self.assertEqual(self.state_kind(), ("running", None))

    def test_the_first_non_empty_prompt_is_kept(self):
        """Rules: R-SES-08"""
        s = self.start()
        s.hook(ev("UserPromptSubmit", prompt=""))
        self.assertEqual(self.facts()["prompt"], "")
        for value in ("missing", None, False, 0, [], {}):
            with self.subTest(prompt=value):
                s.hook(ev("UserPromptSubmit") if value == "missing" else ev("UserPromptSubmit", prompt=value))
                self.assertEqual(self.facts()["prompt"], "")
        s.hook(ev("UserPromptSubmit", prompt=5))
        self.assertEqual(self.facts()["prompt"], "5")
        s.hook(ev("UserPromptSubmit", prompt="A later prompt"))
        s.hook(ev("SessionStart", source="resume"))
        s.hook(ev("UserPromptSubmit", prompt="Another one"))
        self.assertEqual(self.facts()["prompt"], "5")
        other = "1c0d2f4e-1111-2222-3333-444455556666"
        s.hook(dict(ev("UserPromptSubmit", prompt=True), session_id=other))
        self.assertEqual(self.facts("cc-" + other)["prompt"], "True")

    def test_pre_tool_use_waits_only_for_a_question(self):
        """Rules: R-SES-09"""
        s = self.start()
        for tool, expected in (("Bash", ("running", None)), ("AskUserQuestion", ("waiting", "question")),
                               ("Bash", ("running", None)), ("askuserquestion", ("running", None)),
                               (None, ("running", None))):
            with self.subTest(tool=tool):
                s.hook(ev("PreToolUse", **({} if tool is None else {"tool_name": tool})))
                self.assertEqual(self.state_kind(), expected)

    def test_post_tool_use_returns_to_running(self):
        """Rules: R-SES-10"""
        s = self.start()
        for before in (ev("PreToolUse", tool_name="AskUserQuestion"), ev("PermissionRequest", tool_name="Bash"),
                       ev("Stop")):
            with self.subTest(before=before["hook_event_name"]):
                s.hook(before)
                self.assertEqual(self.facts()["state"], "waiting")
                s.hook(ev("PostToolUse", tool_name="Bash"))
                self.assertEqual(self.state_kind(), ("running", None))

    def test_a_permission_request_waits_with_the_kind_of_the_tool(self):
        """Rules: R-SES-11"""
        s = self.start()
        for tool, kind in (("Bash", "permission"), ("AskUserQuestion", "question"), (None, "permission"),
                           ("Edit", "permission")):
            with self.subTest(tool=tool):
                s.hook(ev("PostToolUse", tool_name="Bash"))
                s.hook(ev("PermissionRequest", **({} if tool is None else {"tool_name": tool})))
                self.assertEqual(self.state_kind(), ("waiting", kind))

    def test_stop_waits_for_the_user_and_replaces_needs_with_the_last_message(self):
        """Rules: R-SES-12"""
        s = self.start()
        s.hook(ev("UserPromptSubmit", prompt="Fix it"))
        s.hook(ev("Stop", last_assistant_message="Done?", transcript_path=os.path.join(self.sb.root, "none.jsonl")))
        facts = self.facts()
        self.assertEqual((facts["state"], facts["kind"], facts["needs"]), ("waiting", "turn-ended", "Done?"))
        for message, expected in ((None, ""), ("", ""), ("Second", "Second"), (False, ""), ("Third", "Third"), (0, ""),
                                  ("Fourth", "Fourth"), ([], ""), ("Fifth", "Fifth"), ({}, ""), (123, "123"),
                                  (True, "True")):
            with self.subTest(message=message):
                s.hook(ev("PreToolUse", tool_name="Bash"))
                s.hook(ev("Stop", **({} if message is None else {"last_assistant_message": message})))
                self.assertEqual((self.facts()["state"], self.facts()["needs"]), ("waiting", expected))

    def test_session_end_marks_ended_and_leaves_the_other_facts(self):
        """Rules: R-SES-13"""
        s = self.start()
        s.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        s.hook(ev("Stop", last_assistant_message="All done"))
        before = self.facts()
        self.sb.advance(60)
        s.hook(ev("SessionEnd", reason="other", cwd="/work/elsewhere"))
        after = self.facts()
        self.assertEqual((after["state"], after["kind"]), ("ended", None))
        for name in ("prompt", "needs", "pid", "pid_start", "title_off", "session_id", "harness"):
            self.assertEqual(after[name], before[name], name)
        self.assertEqual((after["dir"], after["updated"]), ("/work/elsewhere", self.sb.now))  # as for every event

    def test_a_session_end_that_is_the_first_event_creates_only_its_own_facts(self):
        """Rules: R-SES-13"""
        self.sb.session_proc().hook(ev("SessionEnd"))
        facts = self.facts()
        self.assertEqual(sorted(facts), ["dir", "harness", "kind", "needs", "prompt", "seq_ns", "session_id", "since",
                                         "state", "updated"])
        seq = facts.pop("seq_ns")
        self.assertIs(type(seq), int)
        self.assertEqual(facts, {"dir": "", "harness": "cc", "kind": None, "needs": "", "prompt": "", "session_id": SID,
                                 "since": self.sb.now, "state": "ended", "updated": self.sb.now})

    def test_since_moves_only_when_the_state_changes(self):
        """Rules: R-SES-14"""
        t0 = self.sb.now
        s = self.start()
        self.assertEqual(self.facts()["since"], t0)
        steps = [("PreToolUse", {"tool_name": "Bash"}, t0 + 10), ("PostToolUse", {"tool_name": "Bash"}, t0 + 10),
                 ("PermissionRequest", {"tool_name": "Bash"}, t0 + 30),
                 ("PermissionRequest", {"tool_name": "AskUserQuestion"}, t0 + 30),  # kind changed, state did not
                 ("Stop", {}, t0 + 30),  # waiting again, still the same state
                 ("PostToolUse", {"tool_name": "Bash"}, t0 + 60), ("Stop", {}, t0 + 70)]
        for i, (name, extra, since) in enumerate(steps, start=1):
            self.sb.advance(10)
            s.hook(ev(name, **extra))
            self.assertEqual(self.facts()["since"], since, "step %d %s" % (i, name))
            self.assertEqual(self.facts()["updated"], self.sb.now)
        for lost in ("missing", None):  # a lost since is set again by the next event
            self.sb.advance(10)
            facts = self.facts()
            if lost == "missing":
                del facts["since"]
            else:
                facts["since"] = None
            write_atomic(os.path.join(self.session_dir(), "facts.json"), json.dumps(facts))
            s.hook(ev("Stop"))
            self.assertEqual(self.facts()["since"], self.sb.now)

    def test_every_event_records_who_where_and_when(self):
        """Rules: R-SES-15"""
        before_ns = time.time_ns()
        s = self.sb.session_proc()
        s.hook(ev("PreToolUse", tool_name="Bash"))
        facts = self.facts()
        self.assertEqual((facts["harness"], facts["session_id"], facts["updated"], facts["dir"]),
                         ("cc", SID, self.sb.now, ""))
        self.assertEqual((facts["prompt"], facts["needs"]), ("", ""))
        self.assertTrue(before_ns <= facts["seq_ns"] <= time.time_ns() + 1, facts["seq_ns"])
        self.assertIs(type(facts["seq_ns"]), int)
        for cwd, expected in (("/work/widgets", "/work/widgets"), (None, "/work/widgets"), ("", "/work/widgets"),
                              ("/work/other", "/work/other"), (5, 5), (False, 5), (["x"], ["x"]), (None, ["x"])):
            with self.subTest(cwd=cwd):
                s.hook(ev("PostToolUse", **({} if cwd is None else {"cwd": cwd})))
                self.assertEqual(self.facts()["dir"], expected)
        path = os.path.join(self.session_dir(), "facts.json")
        facts = dict(self.facts(), dir=None, title="Kept title", viewed=12.5, extra={"a": 1})
        write_atomic(path, json.dumps(facts))
        s.hook(ev("Stop", last_assistant_message="Done."))  # a recorded null dir stays; unknown keys stay
        after = self.facts()
        self.assertEqual((after["dir"], after["title"], after["viewed"], after["extra"]), (None, "Kept title", 12.5, {"a": 1}))
        self.assertEqual(sorted(os.listdir(self.session_dir())), [".lock", "facts.json"])

    def test_a_facts_file_that_is_not_an_object_is_replaced(self):
        """Rules: R-SES-16"""
        s = self.start()
        for text in ("[1, 2]", "{bad", '"text"', "null", ""):
            with self.subTest(text=text):
                write_atomic(os.path.join(self.session_dir(), "facts.json"), text)
                s.hook(ev("PreToolUse", tool_name="Bash"))
                facts = self.facts()
                self.assertEqual((facts["harness"], facts["state"]), ("cc", "running"))

    def test_a_hook_that_fails_prints_nothing_and_changes_nothing(self):
        """Rules: R-SES-17
        Quirk: R-SES-17"""
        blocker = os.path.join(self.sb.root, "a-file")
        write_atomic(blocker, "x")
        r = self.sb.run("bin/cc-hook", stdin=json.dumps(ev("SessionStart")), env={"AGENT_TRACKER_STATE_DIR": blocker})
        self.assertEqual((r.returncode, r.stdout, r.stderr, read_text(blocker)), (0, "", "", "x"))
        s = self.start()
        path = os.path.join(self.session_dir(), "facts.json")
        for value in (None, "5", [1], {}):
            with self.subTest(seq_ns=value):
                write_atomic(path, json.dumps(dict(self.facts(), seq_ns=value)))
                before = read_text(path)
                self.assertEqual(s.hook(ev("SessionStart", source="startup")), "")
                self.assertEqual(s.hook(ev("PreToolUse", tool_name="Bash")), "")
                self.assertEqual(read_text(path), before)
        for value in (True, 1.5):
            with self.subTest(seq_ns=value):
                write_atomic(path, json.dumps(dict(self.facts(), seq_ns=value, state="waiting")))
                self.assertEqual(s.hook(ev("SessionStart", source="compact")), CONTEXT % KEY)
                s.hook(ev("PreToolUse", tool_name="Bash"))
                self.assertEqual(self.state_kind(), ("running", None))
        write_atomic(path, json.dumps(dict(self.facts(), seq_ns="x")))
        os.unlink(path)  # replacing the file puts the session right again
        self.assertEqual(s.hook(ev("SessionStart")), CONTEXT % KEY)

    def test_a_stale_event_is_dropped_but_a_stale_session_start_still_answers(self):
        """Rules: R-SES-18, R-SES-20"""
        s = self.start()
        s.hook(ev("PreToolUse", tool_name="Bash"))
        path = os.path.join(self.session_dir(), "facts.json")
        facts = self.facts()
        facts["seq_ns"] = 2 ** 62  # an event that started later than any real one
        write_atomic(path, json.dumps(facts))
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        procs = os.path.join(self.sb.state, ".procs")
        stale_record = os.path.join(procs, "%d.json" % gone.pid)
        write_atomic(stale_record, "{}")  # a record of a dead process: a stale event does not prune it
        before = read_text(path)
        self.sb.advance(30)
        self.assertEqual(s.hook(ev("Stop", last_assistant_message="late")), "")
        self.assertEqual(s.hook(ev("PermissionRequest", tool_name="Bash")), "")
        self.assertEqual(s.hook(ev("SessionStart", source="startup")), CONTEXT % KEY)
        self.assertEqual(s.hook(ev("SessionEnd")), "")
        self.assertEqual(read_text(path), before)
        self.assertTrue(os.path.exists(stale_record))
        facts["seq_ns"] = 0  # a zero or missing stamp is older than any event
        write_atomic(path, json.dumps(facts))
        s.hook(ev("Stop"))
        self.assertEqual(self.state_kind(), ("waiting", "turn-ended"))
        self.assertTrue(self.facts()["seq_ns"] < 2 ** 62)
        facts = self.facts()
        del facts["seq_ns"]
        write_atomic(path, json.dumps(facts))
        s.hook(ev("PreToolUse", tool_name="Bash"))
        self.assertEqual(self.state_kind(), ("running", None))

    def test_a_held_lock_delays_an_event_for_a_second_and_then_does_not_stop_it(self):
        """Rules: R-SES-19"""
        s = self.start()
        fd = os.open(os.path.join(self.session_dir(), ".lock"), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        started = time.monotonic()
        out = s.hook(ev("SessionStart", source="resume"))
        waited = time.monotonic() - started
        self.assertEqual(out, CONTEXT % KEY)
        self.assertGreaterEqual(waited, 0.9)  # it waited for the holder before going ahead
        s.hook(ev("PreToolUse", tool_name="Bash"))
        self.assertEqual(self.state_kind(), ("running", None))

    def test_session_start_prints_the_context_answer_and_no_other_event_prints(self):
        """Rules: R-SES-20"""
        s = self.sb.session_proc()
        for extra in ({}, {"source": "startup"}, {"source": "resume"}, {"source": "compact"}, {"source": "clear"}):
            with self.subTest(extra=extra):
                out = s.hook(ev("SessionStart", **extra))
                self.assertEqual(out, CONTEXT % KEY)
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["hookEventName"], "SessionStart")
        for name in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "SessionEnd"):
            with self.subTest(event=name):
                self.assertEqual(s.hook(ev(name, tool_name="Bash", prompt="x")), "")

    def test_a_process_is_young_for_300_seconds(self):
        """Rules: R-SES-21"""
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        cases = [("05:00", True), ("04:59", True), ("00:00", True), ("05:01", False), ("00:05:01", False),
                 ("1-00:00:00", False), ("garbage", False), ("", False), ("5", False)]
        for i, (etime, expected) in enumerate(cases):
            with self.subTest(etime=etime):
                s = self.sb.session_proc()
                self.sb.ps(s.pid, etime=etime)
                sid = "5a5a5a5a-0000-0000-0000-00000000000%d" % i
                s.hook(dict(ev("SessionStart", cwd=self.sb.root), session_id=sid), env=env)
                self.assertIs(self.facts("cc-" + sid)["title_off"], expected)
                record = read_json(os.path.join(self.sb.state, ".procs", "%d.json" % s.pid), {})
                self.assertEqual(record, {"pid_start": PS_START, "title_off": expected})
        slow = self.sb.session_proc()  # an etime that takes more than 2 seconds counts as old
        self.sb.ps(slow.pid, etime="00:10", delay={"etime": 4})
        slow.hook(dict(ev("SessionStart"), session_id="5a5a5a5a-0000-0000-0000-0000000000fe"), env=env)
        self.assertIs(self.facts("cc-5a5a5a5a-0000-0000-0000-0000000000fe")["title_off"], False)
        s = self.sb.session_proc()  # no variable: no etime question is asked at all
        s.hook(dict(ev("SessionStart"), session_id="5a5a5a5a-0000-0000-0000-0000000000ff"))
        asked = [c["argv"] for c in self.sb.calls("ps") if c["argv"][-1] == str(s.pid)]
        self.assertEqual(asked, [["-o", "lstart=", "-p", str(s.pid)]])

    def test_the_title_verdict_belongs_to_the_process(self):
        """Rules: R-SES-22"""
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        young, old = self.sb.session_proc(), self.sb.session_proc()
        self.sb.ps(young.pid, etime="00:10")
        self.sb.ps(old.pid, etime="10:00")
        second = "1c0d2f4e-1111-2222-3333-444455556666"
        young.hook(ev("SessionStart"), env=env)
        old.hook(dict(ev("SessionStart"), session_id="2d1e3f5a-1111-2222-3333-444455556666"), env=env)
        self.sb.ps(young.pid, etime="40:00")  # time passes; the variable goes away; the verdict stays
        self.sb.ps(old.pid, etime="00:01")
        young.hook(ev("PreToolUse", tool_name="Bash"))
        young.hook(dict(ev("SessionStart", source="clear"), session_id=second))  # /clear: a new session, same process
        old.hook(dict(ev("PreToolUse", tool_name="Bash"), session_id="2d1e3f5a-1111-2222-3333-444455556666"), env=env)
        old.hook(dict(ev("SessionStart", source="clear"), session_id="3e2f4a6b-1111-2222-3333-444455556666"), env=env)
        self.assertIs(self.facts()["title_off"], True)
        self.assertIs(self.facts("cc-" + second)["title_off"], True)
        self.assertIs(self.facts("cc-2d1e3f5a-1111-2222-3333-444455556666")["title_off"], False)
        self.assertIs(self.facts("cc-3e2f4a6b-1111-2222-3333-444455556666")["title_off"], False)
        etime_asked = [c["argv"][-1] for c in self.sb.calls("ps") if "etime=" in c["argv"]]
        self.assertEqual(sorted(etime_asked), sorted([str(young.pid), str(old.pid)]))  # once per process

    def test_an_event_from_another_process_leaves_the_title_verdict_alone(self):
        """Rules: R-SES-22"""
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        first, other = self.sb.session_proc(), self.sb.session_proc()
        self.sb.ps(first.pid, etime="00:10")
        self.sb.ps(other.pid, etime="40:00")
        first.hook(ev("SessionStart"), env=env)
        self.assertIs(self.facts()["title_off"], True)
        other.hook(ev("PreToolUse", tool_name="Bash"), env=env)  # the session's recorded process is still `first`
        self.assertEqual((self.facts()["pid"], self.facts()["title_off"]), (first.pid, True))
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, ".procs", "%d.json" % other.pid)))
        self.assertEqual([c for c in self.sb.calls("ps") if c["argv"][-1] == str(other.pid)], [])

    def test_an_unreadable_process_record_is_decided_again_and_only_true_means_titles_off(self):
        """Rules: R-SES-23"""
        env = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}
        s = self.sb.session_proc()
        self.sb.ps(s.pid, etime="00:10")
        record = os.path.join(self.sb.state, ".procs", "%d.json" % s.pid)
        os.makedirs(os.path.dirname(record))
        for text in ("garbage", "[1]", "", '"x"'):
            with self.subTest(record=text):
                write_atomic(record, text)
                s.hook(ev("SessionStart"), env=env)
                self.assertEqual(read_json(record, None), {"pid_start": PS_START, "title_off": True})
                self.assertIs(self.facts()["title_off"], True)
        for value in ("yes", 1, None, "missing"):
            with self.subTest(title_off=value):
                content = {"pid_start": PS_START} if value == "missing" else {"pid_start": PS_START, "title_off": value}
                write_atomic(record, json.dumps(content))
                s.hook(ev("PreToolUse", tool_name="Bash"), env=env)
                self.assertIs(self.facts()["title_off"], False)
                self.assertEqual(read_json(record, None), content)


# ---------------------------------------------------------------------------------------------------------------------


# (label, record text, the reasons it is refused with; [] means saved). Used for the command and for the plugin.
RECORD_CASES = [
    ("good", rec("weight: normal\noutcome: shipped\ntickets: [ECHO-1]\nrepos: [a, b]\nprs: []"), []),
    ("no frontmatter", "just text", [MISSING_FM]),
    ("unterminated frontmatter", "---\nweight: normal\noutcome: shipped\n", [MISSING_FM]),
    ("empty frontmatter block", "---\n---\nbody", [MISSING_FM]),
    ("empty", "", [MISSING_FM]),
    ("one blank line between the markers", "---\n\n---\nBody", ["weight must be major or normal",
     "outcome must be one of shipped, partial, abandoned, finding, in-progress"]),
    ("opening marker with a trailing space", "--- \nweight: normal\noutcome: shipped\n---\nbody", [MISSING_FM]),
    ("housekeeping", rec("weight: housekeeping\noutcome: shipped"),
     ["housekeeping sessions don't write a record; log lines are enough"]),
    ("bad weight", rec("weight: huge\noutcome: shipped"), ["weight must be major or normal"]),
    ("capitalised weight", rec("weight: Major\noutcome: shipped"), ["weight must be major or normal"]),
    ("no weight", rec("outcome: shipped"), ["weight must be major or normal"]),
    ("list weight", rec("weight: [major]\noutcome: shipped"), ["weight must be major or normal"]),
    ("bad outcome", rec("weight: normal\noutcome: done"),
     ["outcome must be one of shipped, partial, abandoned, finding, in-progress"]),
    ("no outcome", rec("weight: normal"),
     ["outcome must be one of shipped, partial, abandoned, finding, in-progress"]),
    ("scalar repos", rec("weight: normal\noutcome: shipped\nrepos: foo"), ["repos must be a list, e.g. repos: [PROJ-123]"]),
    ("scalar prs", rec("weight: normal\noutcome: shipped\nprs: foo"), ["prs must be a list, e.g. prs: [PROJ-123]"]),
    ("scalar tickets", rec("weight: normal\noutcome: shipped\ntickets: ECHO-1"),
     ["tickets must be a list, e.g. tickets: [PROJ-123]"]),
    ("repos and prs items are not checked", rec("weight: normal\noutcome: shipped\nrepos: [a b, 1]\nprs: [x#y]"), []),
    ("bad tickets", rec("weight: normal\noutcome: shipped\ntickets: [echo-1, ECHO-2, X-1, ECHO-]"),
     ["not ticket keys: echo-1, X-1, ECHO-"]),
    ("empty quoted ticket", rec("weight: normal\noutcome: shipped\ntickets: ['']"), ["not ticket keys: "]),
    ("empty ticket list", rec("weight: normal\noutcome: shipped\ntickets: [ ]"), []),
    ("blank items are dropped", rec("weight: normal\noutcome: shipped\ntickets: [ECHO-1,, ECHO-2 ,]"), []),
    ("quotes around values and items", rec("weight: 'normal'\noutcome: \"shipped\"\ntickets: ['ECHO-1', \"ECHO-2\"]"), []),
    ("empty body", rec("weight: normal\noutcome: shipped", ""), ["the record has no body"]),
    ("whitespace body", rec("weight: normal\noutcome: shipped", "  \n \n"), ["the record has no body"]),
    ("120 words, normal", rec("weight: normal\noutcome: shipped", words(120)), []),
    ("121 words, normal", rec("weight: normal\noutcome: shipped", words(121)),
     ["normal records are at most 120 words; this one has 121"]),
    ("450 words, major", rec("weight: major\noutcome: shipped", words(450)), []),
    ("451 words, major", rec("weight: major\noutcome: shipped", words(451)),
     ["major records are at most 450 words; this one has 451"]),
    ("no word limit when the weight is wrong", rec("weight: huge\noutcome: shipped", words(500)),
     ["weight must be major or normal"]),
    ("duplicate keys keep the last", rec("weight: normal\noutcome: shipped\nweight: major", words(200)), []),
    ("lines without a colon and unknown keys", rec("a line\nweight: normal\ncolor: blue\noutcome: shipped"), []),
    ("closing marker followed by text", "---\nweight: normal\noutcome: shipped\n---Body text.", []),
    ("CRLF line ends and leading blank lines", "\r\n\r\n---\r\nweight: normal\r\noutcome: finding\r\n---\r\nok\r\n", []),
    ("every reason in order", rec("weight: housekeeping\noutcome: done\ntickets: [echo-1]", ""),
     ["housekeeping sessions don't write a record; log lines are enough",
      "outcome must be one of shipped, partial, abandoned, finding, in-progress", "not ticket keys: echo-1",
      "the record has no body"]),
    ("all three lists wrong", rec("weight: normal\noutcome: shipped\ntickets: a\nrepos: b\nprs: c"),
     ["tickets must be a list, e.g. tickets: [PROJ-123]", "repos must be a list, e.g. repos: [PROJ-123]",
      "prs must be a list, e.g. prs: [PROJ-123]"]),
]
FM_MAJOR = "---\nweight: major\noutcome: shipped\n---\n"
# 6000 characters after normalising (one long word: the word limit is not what is tested), 6001, and the same in
# two-byte characters: lengths count characters, not bytes.
LENGTH_CASES = [("6000 characters", FM_MAJOR + "x" * (6000 - len(FM_MAJOR)), []),
                ("6001 characters", FM_MAJOR + "x" * (6001 - len(FM_MAJOR)),
                 ["record is 6001 characters; the limit is 6000"]),
                ("6000 two-byte characters", FM_MAJOR + "é" * (6000 - len(FM_MAJOR)), []),
                ("6001 two-byte characters", FM_MAJOR + "é" * (6001 - len(FM_MAJOR)),
                 ["record is 6001 characters; the limit is 6000"])]
# (ticket, sentence, reasons); the same for the command and the plugin.
NOTE_CASES = [
    ("PROJ-1", "Fine.", []), ("proj-1", "Fine.", ["ticket must look like PROJ-123"]),
    ("PROJ", "Fine.", ["ticket must look like PROJ-123"]), ("P-1", "Fine.", ["ticket must look like PROJ-123"]),
    ("PROJ-1x", "Fine.", ["ticket must look like PROJ-123"]), ("  PROJ-1 ", "  Fine.  ", []),
    ("PROJ-1", "   ", ["the note is empty"]), ("PROJ-1", "a\nb", ["the note must be one line"]),
    ("PROJ-1", "a\rb", ["the note must be one line"]), ("PROJ-1", "a\tb", []),
    ("PROJ-1", "x" * 300, []), ("PROJ-1", "x" * 301, ["the note is 301 characters; the limit is 300"]),
    ("PROJ-1", "é" * 300, []), ("PROJ-1", "é" * 301, ["the note is 301 characters; the limit is 300"]),
    ("PROJ-1", "see http://x.example", ["the note must not contain a URL"]),
    ("PROJ-1", "see HTTPS://x.example", ["the note must not contain a URL"]),
    ("PROJ-1", "see www.x.example", ["the note must not contain a URL"]),
    ("PROJ-1", "see (www.x.example)", ["the note must not contain a URL"]),
    ("PROJ-1", "awww.example", []), ("PROJ-1", "the www site", []), ("PROJ-1", "see https:// alone", ["the note must not contain a URL"]),
    ("proj-1", "a\nb", ["ticket must look like PROJ-123", "the note must be one line"]),
    ("proj-1", "see https://x.example", ["ticket must look like PROJ-123", "the note must not contain a URL"]),
    ("PROJ-1", "x" * 301 + " www.x", ["the note is 307 characters; the limit is 300", "the note must not contain a URL"]),
]


def refusal(prefix, reasons):
    return prefix + ":\n" + "".join("- %s\n" % r for r in reasons)


class AgentState(InputsCase):
    def setUp(self):
        super().setUp()
        self.mk_session()

    def files(self):
        return sorted(os.listdir(self.session_dir()))

    def test_extra_arguments_are_ignored_except_for_a_release_note(self):
        """Rules: R-SES-24"""
        cases = [("title", "A task", "ignored"), ("summary", "Short.", "ignored"), ("log", "Did it.", "ignored"),
                 ("record", RECORD, "ignored")]
        for cmd, text, extra in cases:
            with self.subTest(cmd=cmd):
                r = self.agent_state(cmd, KEY, text, extra, "more")
                self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(read_text(os.path.join(self.session_dir(), "title.txt")), "A task\n")
        self.assertEqual(read_text(os.path.join(self.session_dir(), "record.md")), RECORD)
        r = self.agent_state("done", KEY, "extra")
        self.assertEqual((r.returncode, r.stdout), (0, "marked %s done\n" % KEY))
        for args in (("release-note", KEY, "ECHO-123"), ("release-note", KEY, "ECHO-123", "One.", "Two."),
                     ("release-note", KEY)):
            with self.subTest(args=args):
                r = self.agent_state(*args)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", USAGE))
        self.assertNotIn("release-notes.json", self.files())

    def test_arguments_are_checked_command_first_then_key_then_folder_then_text(self):
        """Rules: R-SES-25"""
        for args, code, err in [(("bogus", "not a key", "x"), 2, USAGE), (("title", "not a key", "  "), 2, None),
                                (("title", "cc-missing", "  "), 1, "unknown session key cc-missing (no tracker state yet)\n"),
                                (("title", KEY, "  "), 2, USAGE), (("record", "cc-missing"), 1, None),
                                (("record", KEY), 2, USAGE)]:
            with self.subTest(args=args):
                r = self.agent_state(*args)
                self.assertEqual((r.returncode, r.stdout), (code, ""))
                if err is not None:
                    self.assertEqual(r.stderr, err)
                else:
                    self.assertTrue(r.stderr.startswith("bad key " if code == 2 else "unknown session key "), r.stderr)
        self.assertEqual(self.files(), [])

    def test_a_second_done_replaces_done_json_and_writes_nothing_else(self):
        """Rules: R-SES-26"""
        self.assertEqual(self.agent_state("done", KEY).returncode, 0)
        self.assertEqual(self.files(), ["done.json"])
        first = read_json(os.path.join(self.session_dir(), "done.json"), {})
        self.sb.advance(3600)
        self.assertEqual(self.agent_state("done", KEY).returncode, 0)
        second = read_json(os.path.join(self.session_dir(), "done.json"), {})
        self.assertEqual((first["epoch"], second["epoch"]), (DEFAULT_NOW, DEFAULT_NOW + 3600))
        self.assertEqual(second["ts"], "2026-03-03T11:00:00+00:00")
        self.assertEqual(self.files(), ["done.json"])

    def test_a_session_folder_that_cannot_be_written_ends_the_command_with_neither_0_nor_2(self):
        """Rules: R-SES-27"""
        if os.geteuid() == 0:
            self.skipTest("a superuser can write into a read-only folder")
        os.chmod(self.session_dir(), 0o500)
        self.addCleanup(os.chmod, self.session_dir(), 0o700)
        for args in (("summary", KEY, "x"), ("log", KEY, "x"), ("done", KEY), ("record", KEY, RECORD)):
            with self.subTest(args=args):
                r = self.agent_state(*args)
                self.assertNotIn(r.returncode, (0, 2))
                self.assertEqual(r.stdout, "")
        self.assertEqual(self.files(), [])

    def test_a_record_comes_from_the_argument_or_from_standard_input(self):
        """Rules: R-SES-28"""
        path = os.path.join(self.session_dir(), "record.md")
        r = self.agent_state("record", KEY, RECORD.replace("Fixed", "From the argument. Fixed"))
        self.assertEqual((r.returncode, r.stdout), (0, "record saved\n"))
        self.assertIn("From the argument.", read_text(path))
        r = self.agent_state("record", KEY, "-", stdin=RECORD)
        self.assertEqual((r.returncode, r.stdout), (0, "record saved\n"))
        self.assertEqual(read_text(path), RECORD)
        r = self.agent_state("record", KEY, "-", stdin="")  # an empty input is a record without frontmatter
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", refusal("record not saved", [MISSING_FM])))
        self.assertEqual(read_text(path), RECORD)
        r = self.agent_state("record", KEY, "-", "ignored", stdin=RECORD.replace("loader", "reader"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("reader", read_text(path))

    def test_a_record_is_normalised_before_it_is_checked_and_saved(self):
        """Rules: R-SES-29"""
        messy = "\n\n  " + RECORD.replace("\n", "\r\n") + "\r\n\r\n   \n"
        r = self.agent_state("record", KEY, "-", stdin=messy)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(read_text(os.path.join(self.session_dir(), "record.md")), RECORD)
        padded = FM_MAJOR + "x" * (6000 - len(FM_MAJOR))  # 6000 characters once the padding is gone
        r = self.agent_state("record", KEY, "-", stdin="\r\n" + padded.replace("\n", "\r\n") + "  \r\n\r\n")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_record_without_frontmatter_is_refused_with_that_one_reason(self):
        """Rules: R-SES-30"""
        bad = [c for c in RECORD_CASES if c[2] == [MISSING_FM]]
        self.assertGreaterEqual(len(bad), 5)
        for label, text, reasons in bad:
            with self.subTest(label):
                r = self.agent_state("record", KEY, "-", stdin=text)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", refusal("record not saved", reasons)))
        self.assertEqual(self.files(), [])

    def test_a_refused_record_lists_every_reason_and_keeps_the_old_one(self):
        """Rules: R-SES-31"""
        self.assertEqual(self.agent_state("record", KEY, RECORD).returncode, 0)
        before = os.stat(os.path.join(self.session_dir(), "record.md"))
        label, text, reasons = [c for c in RECORD_CASES if c[0] == "every reason in order"][0]
        r = self.agent_state("record", KEY, text)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", refusal("record not saved", reasons)))
        self.assertEqual(read_text(os.path.join(self.session_dir(), "record.md")), RECORD)
        self.assertEqual(self.files(), ["record.md"])
        self.assertEqual(os.stat(os.path.join(self.session_dir(), "record.md")).st_mtime_ns, before.st_mtime_ns)

    def test_record_reasons_for_weight_outcome_lists_tickets_body_and_limits(self):
        """Rules: R-SES-32, R-SES-34, R-SES-35, R-SES-36, R-SES-37, R-SES-38"""
        for label, text, reasons in RECORD_CASES:
            with self.subTest(label):
                r = self.agent_state("record", KEY, "-", stdin=text)
                if reasons:
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", refusal("record not saved", reasons)))
                else:
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "record saved\n", ""))

    def test_a_record_over_6000_characters_is_refused(self):
        """Rules: R-SES-33"""
        for label, text, reasons in LENGTH_CASES:
            with self.subTest(label):
                r = self.agent_state("record", KEY, "-", stdin=text)
                if reasons:
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (2, "", refusal("record not saved", reasons)))
                else:
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "record saved\n", ""))

    def test_a_good_record_is_saved_as_record_md_and_nothing_else_is_written(self):
        """Rules: R-SES-39"""
        r = self.agent_state("record", KEY, "-", stdin=RECORD)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "record saved\n", ""))
        self.assertEqual(self.files(), ["record.md"])
        self.assertEqual(read_text(os.path.join(self.session_dir(), "record.md")), RECORD)

    def test_release_note_checks_and_their_reasons(self):
        """Rules: R-SES-40"""
        for ticket, text, reasons in NOTE_CASES:
            with self.subTest(ticket=ticket, text=text[:30]):
                r = self.agent_state("release-note", KEY, ticket, text)
                if reasons:
                    self.assertEqual((r.returncode, r.stdout, r.stderr),
                                     (2, "", refusal("release note not saved", reasons)))
                else:
                    self.assertEqual((r.returncode, r.stderr), (0, ""))
                    self.assertEqual(r.stdout, "release note saved for %s\n" % ticket.strip())

    def test_a_refused_note_writes_nothing(self):
        """Rules: R-SES-41"""
        r = self.agent_state("release-note", KEY, "proj-1", "see https://example.test")
        self.assertEqual((r.returncode, r.stdout, r.stderr),
                         (2, "", "release note not saved:\n- ticket must look like PROJ-123\n"
                                 "- the note must not contain a URL\n"))
        self.assertEqual(self.files(), [])
        self.assertEqual(self.agent_state("release-note", KEY, "ECHO-123", "Widgets now retry once.").returncode, 0)
        before = read_text(os.path.join(self.session_dir(), "release-notes.json"))
        self.assertEqual(self.agent_state("release-note", KEY, "ECHO-123", "").returncode, 2)
        self.assertEqual(read_text(os.path.join(self.session_dir(), "release-notes.json")), before)

    def test_a_note_replaces_the_one_for_its_ticket_and_keeps_the_others(self):
        """Rules: R-SES-42"""
        path = os.path.join(self.session_dir(), "release-notes.json")
        r = self.agent_state("release-note", KEY, " ECHO-123 ", "  Widgets now retry once.  ")
        self.assertEqual((r.returncode, r.stdout), (0, "release note saved for ECHO-123\n"))
        self.assertEqual(read_text(path), json.dumps(
            {"ECHO-123": {"epoch": DEFAULT_NOW, "text": "Widgets now retry once.",
                          "written_at": "2026-03-03T10:00:00+00:00"}}, indent=2, sort_keys=True) + "\n")
        self.sb.advance(60)
        self.assertEqual(self.agent_state("release-note", KEY, "ECHO-124", "Other work.").returncode, 0)
        self.assertEqual(self.agent_state("release-note", KEY, "ECHO-123", "Widgets retry twice.").returncode, 0)
        notes = read_json(path, {})
        self.assertEqual(sorted(notes), ["ECHO-123", "ECHO-124"])
        self.assertEqual((notes["ECHO-123"]["text"], notes["ECHO-123"]["epoch"]), ("Widgets retry twice.", DEFAULT_NOW + 60))
        self.assertEqual(notes["ECHO-124"]["text"], "Other work.")
        for broken in ("[not an object", "[1]", "null", ""):
            with self.subTest(file=broken):
                write_atomic(path, broken)
                self.assertEqual(self.agent_state("release-note", KEY, "ECHO-125", "Fresh.").returncode, 0)
                self.assertEqual(sorted(read_json(path, {})), ["ECHO-125"])


# ---------------------------------------------------------------------------------------------------------------------


def tool_use(tid, name="Agent"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tid, "name": name,
         "input": {"description": "Check the widget tests", "prompt": "Run the widget tests"}}]}}


def tool_result(tid, result, is_error=False, content="done"):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "is_error": is_error, "content": content}]},
        "toolUseResult": result}


def launched(tid, agent_id):
    return tool_result(tid, {"isAsync": True, "status": "async_launched", "agentId": agent_id,
                             "description": "Check the widget tests", "prompt": "Run the widget tests"},
                       content="Async agent launched")


def notification_text(task_id, tool_use_id=None, status="completed"):
    text = "<task-notification>\n<task-id>%s</task-id>\n" % task_id
    if tool_use_id:
        text += "<tool-use-id>%s</tool-use-id>\n" % tool_use_id
    text += "<output-file>/tmp/%s.output</output-file>\n" % task_id
    if status:
        text += "<status>%s</status>\n" % status
    return text + "<summary>Widget tests pass</summary>\n</task-notification>"


def notification(task_id, tool_use_id=None, status="completed", form="attachment"):
    text = notification_text(task_id, tool_use_id, status)
    if form == "attachment":
        return {"type": "attachment", "attachment": {"type": "queued_command", "prompt": text}}
    return {"type": "queue-operation", "operation": "enqueue", "content": text}


def stopped(tid, task_id, message=None):
    return tool_result(tid, {"message": message or "Successfully stopped task: %s (check widgets)" % task_id,
                             "task_id": task_id}, content="stopped")


class Background(InputsCase):
    """A Stop reads the transcript the event names; launched work that has not reported keeps the session running."""

    def setUp(self):
        super().setUp()
        self.proc = self.sb.session_proc()
        self.proc.hook(ev("SessionStart", source="startup", cwd=self.sb.root))
        self.n = 0

    def transcript(self, *entries, raw=b""):
        self.n += 1
        path = os.path.join(self.sb.root, "t%d.jsonl" % self.n)
        with open(path, "wb") as f:
            for e in entries:
                line = e if isinstance(e, bytes) else (e if isinstance(e, str) else json.dumps(e)).encode("utf-8")
                f.write(line + b"\n")
            f.write(raw)
        return path

    def stop(self, *entries, **kw):
        """Fire a Stop that names a transcript of these entries; returns (state, kind)."""
        self.proc.hook(ev("PreToolUse", tool_name="Bash"))
        self.proc.hook(ev("Stop", transcript_path=self.transcript(*entries, **kw)))
        return self.facts()["state"], self.facts()["kind"]

    BACKGROUND = ("running", "background")
    WAITING = ("waiting", "turn-ended")

    def test_a_launched_agent_that_has_not_reported_is_background_work(self):
        """Rules: R-SES-48"""
        self.assertEqual(self.stop(tool_use("t1"), launched("t1", "a1")), self.BACKGROUND)
        self.assertEqual(self.stop(tool_use("t1"), launched("t1", "a1"), tool_use("t2"), launched("t2", "a2"),
                                   notification("a1", "t1")), self.BACKGROUND)
        self.assertEqual(self.stop(tool_use("t1"), tool_result("t1", {"status": "async_launched"})),
                         self.BACKGROUND)  # the block's own tool_use_id is the launch id even with no agent id

    def test_a_resumed_agent_is_background_work_again_until_its_next_report(self):
        """Rules: R-SES-49"""
        first_run = (tool_use("t1"), launched("t1", "a1"), notification("a1", "t1"))
        resumed = tool_result("s1", {"success": True, "message": "Resuming agent a1", "resumedAgentId": "a1"})
        self.assertEqual(self.stop(*first_run), self.WAITING)
        self.assertEqual(self.stop(*first_run, tool_use("s1", "SendMessage"), resumed), self.BACKGROUND)
        self.assertEqual(self.stop(*first_run, tool_use("s1", "SendMessage"), resumed, notification("a1")), self.WAITING)
        queued = tool_result("s2", {"success": True, "message": "Message queued for a1"})
        self.assertEqual(self.stop(*first_run, tool_use("s2", "SendMessage"), queued), self.WAITING)
        self.assertEqual(self.stop(tool_use("t1"), launched("t1", "a1"), tool_use("s2", "SendMessage"), queued),
                         self.BACKGROUND)  # still the first launch; the queued message adds nothing

    def test_a_workflow_that_has_not_reported_is_background_work(self):
        """Rules: R-SES-50"""
        call = tool_use("w1", "Workflow")
        cases = [
            ("object result with a task id", [call, tool_result("w1", {"taskId": "wf_check-1", "status": "running"})],
             notification("wf_check-1"), self.BACKGROUND),
            ("answered by the tool use id", [call, tool_result("w1", {"status": "running"})],
             notification("zzz", "w1"), self.BACKGROUND),
            ("string result with a wf_ token", [call, tool_result("w1", "Workflow started. Task ID: wf_abc-123")],
             notification("wf_abc-123"), self.BACKGROUND),
            ("run id and workflow id keys", [call, tool_result("w1", {"Run_ID": "run-7", "workflowId": "flow-8"})],
             notification("run-7"), self.BACKGROUND),
            ("object result with a wf_ token in a nested value", [call, tool_result("w1", {"info": {"id": "wf_nest-1"}})],
             notification("wf_nest-1"), self.BACKGROUND),
            ("an error result is not a launch", [call, tool_result("w1", "bad script", is_error=True)], None, self.WAITING),
            ("a call with no result yet", [call], None, self.WAITING),
            ("a result for a call that is not a Workflow", [tool_use("w1", "Bash"), tool_result("w1", {"x": 1})], None,
             self.WAITING),
        ]
        for label, entries, report, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.stop(*entries), expected)
                if report is not None:
                    self.assertEqual(self.stop(*entries, report), self.WAITING)

    def test_a_workflow_result_that_is_an_async_launch_has_only_the_agent_ids_and_an_odd_result_has_only_the_block_id(self):
        """Rules: R-SES-50, R-SES-48"""
        call = tool_use("w1", "Workflow")
        launch = {"status": "async_launched", "taskId": "task9", "runId": "wf_abc"}
        for label, result, error in (("async_launched", launch, False), ("async_launched and an error", launch, True)):
            with self.subTest(label):
                entries = (call, tool_result("w1", launch, is_error=error))
                self.assertEqual(self.stop(*entries), self.BACKGROUND)  # an error result that is async_launched still counts
                self.assertEqual(self.stop(*entries, notification("wf_abc")), self.BACKGROUND)  # not an id of the launch
                self.assertEqual(self.stop(*entries, notification("task9")), self.WAITING)
        entries = (call, tool_result("w1", "Started. id: _wf_x and wf_abc_def"))
        self.assertEqual(self.stop(*entries), self.BACKGROUND)
        self.assertEqual(self.stop(*entries, notification("wf_x")), self.BACKGROUND)  # no word boundary before it
        self.assertEqual(self.stop(*entries, notification("wf_abc_def")), self.BACKGROUND)  # the token ends at the underscore
        self.assertEqual(self.stop(*entries, notification("wf_abc")), self.WAITING)
        entries = (call, tool_result("w1", ["wf_listed"]))  # neither an object nor a string: the block's id alone
        self.assertEqual(self.stop(*entries, notification("wf_listed")), self.BACKGROUND)
        self.assertEqual(self.stop(*entries, notification("x", "w1")), self.WAITING)

    def test_a_line_gives_one_launch_and_its_own_report_text_only_resolves_earlier_ones(self):
        """Rules: R-SES-51"""
        two_blocks = launched("t1", "a1")
        two_blocks["message"]["content"].append(dict(two_blocks["message"]["content"][0], tool_use_id="t2"))
        self.assertEqual(self.stop(tool_use("t1"), two_blocks, notification("x", "t2")), self.BACKGROUND)
        self.assertEqual(self.stop(tool_use("t1"), two_blocks, notification("a1")), self.WAITING)  # one launch, resolved
        quoting = tool_result("t1", {"status": "async_launched", "agentId": "a1"}, content=notification_text("a1"))
        self.assertEqual(self.stop(tool_use("t1"), quoting), self.BACKGROUND)
        self.assertEqual(self.stop(tool_use("t1"), quoting, notification("a1")), self.WAITING)

    def test_a_report_is_found_in_the_raw_text_of_any_line_with_or_without_json_around_it(self):
        """Rules: R-SES-46, R-SES-52
        Quirk: R-SES-52"""
        base = (tool_use("t1"), launched("t1", "a1"))
        block = "<task-notification>\\n<task-id>a1</task-id>\\n<status>completed</status>\\n</task-notification>"
        cases = [
            ("a line that is not JSON", "log: " + block + " {broken", self.WAITING),
            ("escaped angle brackets", json.dumps({"x": "<task-notification><task-id>a1</task-id>"
                                                       "<status>completed</status></task-notification>"})
             .replace("<", "\\u003c").replace(">", "\\u003e"), self.BACKGROUND),
            ("whitespace around the id and the status", "<task-notification><task-id> a1 </task-id>"
                                                         "<status>\\n completed </status></task-notification>", self.WAITING),
            ("an id with a space inside", "<task-notification><task-id>a 1</task-id>"
                                           "<status>completed</status></task-notification>", self.BACKGROUND),
            ("an id with a tag inside", "<task-notification><task-id>a<b>1</task-id>"
                                         "<status>completed</status></task-notification>", self.BACKGROUND),
            ("a status in capitals", "<task-notification><task-id>a1</task-id><status>Completed</status>"
                                     "</task-notification>", self.WAITING),
            ("a status with a hyphen", "<task-notification><task-id>a1</task-id><status>in-progress</status>"
                                       "</task-notification>", self.BACKGROUND),
            ("a status with a digit", "<task-notification><task-id>a1</task-id><status>done2</status>"
                                      "</task-notification>", self.BACKGROUND),
            ("a tag that is never closed", "<task-notification><task-id>a1</task-id><status>completed</status>",
             self.BACKGROUND),
        ]
        for label, line, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.stop(*base, line), expected)
        pieces = ["<task-notification>", "<task-id>a1</task-id>", "<status>completed</status>", "</task-notification>"]
        self.assertEqual(self.stop(*base, *pieces), self.BACKGROUND)  # the block spans physical lines
        two = (tool_use("t1"), launched("t1", "a1"), tool_use("t2"), launched("t2", "a2"))
        one_line = ("<task-notification><task-id>a1</task-id><status>completed</status></task-notification> and "
                    "<task-notification><task-id>a2</task-id><status>failed</status></task-notification>")
        self.assertEqual(self.stop(*two, one_line), self.WAITING)  # several blocks on one line
        mixed = ("<task-notification><task-id>a1</task-id></task-notification>"
                 "<task-notification><task-id>a2</task-id><status>failed</status></task-notification>")
        self.assertEqual(self.stop(*two, mixed), self.BACKGROUND)  # the block without a status reports nothing
        both = ("<task-notification><task-id>a1</task-id><tool-use-id>t2</tool-use-id><task-id>zz</task-id>"
                "<status>completed</status></task-notification>")
        self.assertEqual(self.stop(*two, both), self.WAITING)  # every id of a block counts

    def test_a_notification_with_a_status_reports_by_task_id_or_tool_use_id(self):
        """Rules: R-SES-52"""
        base = (tool_use("t1"), launched("t1", "a1"))
        for label, report in [("completed", notification("a1", "t1", "completed")),
                              ("failed", notification("a1", "t1", "failed")),
                              ("killed", notification("a1", "t1", "killed")),
                              ("another status word", notification("a1", "t1", "timed_out")),
                              ("task id alone", notification("a1")), ("tool use id alone", notification("other", "t1")),
                              ("queue operation form", notification("a1", "t1", form="queue"))]:
            with self.subTest(label):
                self.assertEqual(self.stop(*base, report), self.WAITING)
        for label, report in [("another agent", notification("a9", "t9")),
                              ("a status that is not a word", notification("a1", "t1", "123")),
                              ("an empty status", notification("a1", "t1", "  "))]:
            with self.subTest(label):
                self.assertEqual(self.stop(*base, report), self.BACKGROUND)

    def test_a_notification_without_a_status_reports_nothing(self):
        """Rules: R-SES-53"""
        base = (tool_use("t1"), launched("t1", "a1"))
        self.assertEqual(self.stop(*base, notification("a1", "t1", status=None)), self.BACKGROUND)
        event_only = {"type": "attachment", "attachment": {"prompt":
                      "<task-notification>\n<task-id>a1</task-id>\n<event>widgets built</event>\n</task-notification>"}}
        self.assertEqual(self.stop(*base, event_only), self.BACKGROUND)

    def test_a_stopped_task_reports_when_the_stop_succeeded(self):
        """Rules: R-SES-54"""
        wf = tool_result("w1", {"status": "async_launched", "taskId": "task9", "runId": "wf_abc123"})
        base = (tool_use("w1", "Workflow"), wf)
        self.assertEqual(self.stop(*base), self.BACKGROUND)
        self.assertEqual(self.stop(*base, tool_use("s1", "TaskStop"), stopped("s1", "task9")), self.WAITING)
        self.assertEqual(self.stop(*base, tool_use("s1", "TaskStop"), stopped("s1", "other")), self.BACKGROUND)
        failed = stopped("s1", "task9", message="No task found with ID: task9")
        self.assertEqual(self.stop(*base, tool_use("s1", "TaskStop"), failed), self.BACKGROUND)
        self.assertEqual(self.stop(*base, "Successfully stopped task: task9 (not JSON)"), self.BACKGROUND)

    def test_only_a_report_after_the_launch_counts_and_each_launch_counts_separately(self):
        """Rules: R-SES-55"""
        self.assertEqual(self.stop(notification("a1", "t1"), tool_use("t1"), launched("t1", "a1")), self.BACKGROUND)
        two = (tool_use("t1"), launched("t1", "a1"), tool_use("t2"), launched("t2", "a2"))
        self.assertEqual(self.stop(*two), self.BACKGROUND)
        self.assertEqual(self.stop(*two, notification("a1", "t1")), self.BACKGROUND)
        self.assertEqual(self.stop(*two, notification("a1", "t1"), notification("a2", "t2")), self.WAITING)
        self.assertEqual(self.stop(*two, stopped("s1", "a2"), notification("a1", "t1")), self.WAITING)
        again = (tool_use("t1"), launched("t1", "a1"), notification("a1", "t1"), tool_use("t3"), launched("t3", "a1"))
        self.assertEqual(self.stop(*again), self.BACKGROUND)  # the same agent launched a second time
        self.assertEqual(self.stop(*again, notification("a1")), self.WAITING)

    def test_background_commands_monitors_foreground_agents_and_quoted_text_are_not_launches(self):
        """Rules: R-SES-56"""
        cases = [
            ("background Bash", [tool_use("b1", "Bash"), tool_result("b1", {
                "stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "bash-1"})]),
            ("Monitor", [tool_use("m1", "Monitor"), tool_result("m1", {
                "taskId": "mon-1", "timeoutMs": 300000, "persistent": False})]),
            ("foreground agent", [tool_use("t1"), tool_result("t1", {"status": "completed", "agentId": "a1"})]),
            ("launch quoted in output text", [tool_use("t9", "Bash"), tool_result("t9", {
                "stdout": '{"status": "async_launched", "agentId": "a7"}'})]),
            ("launch word in a plain line", ["a note about async_launched agents and resumedAgentId"]),
            ("no tool results at all", [tool_use("t1")]),
            ("a launch result whose block has no tool use id", [{"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "x"}]}, "toolUseResult": {"status": "async_launched"}}]),
        ]
        for label, entries in cases:
            with self.subTest(label):
                self.assertEqual(self.stop(*entries), self.WAITING)

    def test_a_quoted_notification_can_resolve_work_but_never_adds_any(self):
        """Rules: R-SES-57"""
        base = (tool_use("t1"), launched("t1", "a1"))
        quoted = tool_result("t5", {"stdout": "log: <task-notification><task-id>a1</task-id>"
                                              "<status>completed</status></task-notification>"})
        self.assertEqual(self.stop(*base, tool_use("t5", "Bash"), quoted), self.WAITING)
        only = (tool_use("t5", "Bash"), quoted)
        self.assertEqual(self.stop(*only), self.WAITING)

    def test_bad_lines_and_unreadable_transcripts_count_as_no_background_work(self):
        """Rules: R-SES-46"""
        good = (tool_use("t1"), launched("t1", "a1"))
        self.assertEqual(self.stop("{not json", *good, "[1, 2]", "", '"text"', raw=b"{broken"), self.BACKGROUND)
        self.assertEqual(self.stop(b"\xff\xfe not utf-8 \x80", *good), self.BACKGROUND)  # bad bytes: the rest is read
        content_not_list = {"type": "user", "message": {"role": "user", "content": "text"}, "toolUseResult": {
            "status": "async_launched"}}
        self.assertEqual(self.stop(content_not_list, "null", json.dumps({"message": 5})), self.WAITING)
        for label, path in [("missing file", os.path.join(self.sb.root, "missing.jsonl")), ("empty path", ""),
                            ("a directory", self.sb.root), ("not a string", 123), ("a list", ["x"])]:
            with self.subTest(label):
                self.proc.hook(ev("PreToolUse", tool_name="Bash"))
                self.proc.hook(ev("Stop", transcript_path=path))
                self.assertEqual((self.facts()["state"], self.facts()["kind"]), self.WAITING)
        self.proc.hook(ev("PreToolUse", tool_name="Bash"))
        self.proc.hook(ev("Stop"))  # no transcript path at all
        self.assertEqual((self.facts()["state"], self.facts()["kind"]), self.WAITING)

    def test_a_relative_transcript_path_is_read_from_the_working_directory_and_a_tilde_is_not_expanded(self):
        """Rules: R-SES-47"""
        self.transcript(tool_use("t1"), launched("t1", "a1"))  # t1.jsonl in the hook's working directory
        os.makedirs(os.path.join(self.sb.root, "~"))
        shutil.copy(os.path.join(self.sb.root, "t1.jsonl"), os.path.join(self.sb.root, "~", "t.jsonl"))
        for path in ("t1.jsonl", "./t1.jsonl", "~/t.jsonl"):
            with self.subTest(path):
                self.proc.hook(ev("PreToolUse", tool_name="Bash"))
                r = self.sb.run("bin/cc-hook", stdin=json.dumps(ev("Stop", transcript_path=path)))
                self.assertEqual((r.returncode, r.stdout), (0, ""))
                self.assertEqual((self.facts()["state"], self.facts()["kind"]), self.BACKGROUND)
        os.unlink(os.path.join(self.sb.root, "~", "t.jsonl"))
        write_atomic(os.path.join(self.sb.home, "t.jsonl"), read_text(os.path.join(self.sb.root, "t1.jsonl")))
        self.proc.hook(ev("PreToolUse", tool_name="Bash"))  # the home folder is not consulted
        self.sb.run("bin/cc-hook", stdin=json.dumps(ev("Stop", transcript_path="~/t.jsonl")))
        self.assertEqual((self.facts()["state"], self.facts()["kind"]), self.WAITING)

    def test_a_stop_with_work_out_runs_in_the_background_and_restarts_the_clock_each_time(self):
        """Rules: R-SES-58"""
        path = self.transcript(tool_use("t1"), launched("t1", "a1"))
        self.sb.advance(10)
        self.proc.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        self.sb.advance(60)
        self.proc.hook(ev("Stop", transcript_path=path, last_assistant_message="Waiting for its report."))
        facts = self.facts()
        self.assertEqual((facts["state"], facts["kind"], facts["since"], facts["needs"]),
                         ("running", "background", self.sb.now, "Waiting for its report."))
        self.sb.advance(600)
        self.proc.hook(ev("PreToolUse", tool_name="Agent"))
        self.proc.hook(ev("Stop", transcript_path=path))
        self.proc.hook(ev("Stop", transcript_path=path))  # a second Stop in a row also moves it
        self.assertEqual((self.facts()["kind"], self.facts()["since"]), ("background", self.sb.now))
        self.sb.advance(300)
        self.proc.hook(ev("Stop", transcript_path=path))
        self.assertEqual(self.facts()["since"], self.sb.now)

    def test_the_first_stop_after_the_work_reported_waits_for_the_user(self):
        """Rules: R-SES-59"""
        self.proc.hook(ev("Stop", transcript_path=self.transcript(tool_use("t1"), launched("t1", "a1"))))
        self.assertEqual(self.facts()["kind"], "background")
        self.sb.advance(900)
        self.proc.hook(ev("Stop", transcript_path=self.transcript(tool_use("t1"), launched("t1", "a1"),
                                                                  notification("a1", "t1"))))
        facts = self.facts()
        self.assertEqual((facts["state"], facts["kind"], facts["since"]), ("waiting", "turn-ended", self.sb.now))

    def test_only_a_stop_reads_the_transcript(self):
        """Rules: R-SES-60"""
        path = self.transcript(tool_use("t1"), launched("t1", "a1"))
        self.proc.hook(ev("PermissionRequest", tool_name="Bash", transcript_path=path))
        self.assertEqual((self.facts()["state"], self.facts()["kind"]), ("waiting", "permission"))
        self.proc.hook(ev("PreToolUse", tool_name="Bash", transcript_path=path))
        self.assertEqual((self.facts()["state"], self.facts()["kind"]), ("running", None))
        self.proc.hook(ev("UserPromptSubmit", prompt="x", transcript_path=path))
        self.proc.hook(ev("PostToolUse", tool_name="Bash", transcript_path=path))
        self.assertEqual((self.facts()["state"], self.facts()["kind"]), ("running", None))

    def test_the_dashboard_shows_a_session_with_work_out_as_running_in_the_background(self):
        """Rules: R-SES-61"""
        self.proc.hook(ev("UserPromptSubmit", prompt="Fix the widget"))
        base = (tool_use("t1"), launched("t1", "a1"))
        self.proc.hook(ev("Stop", transcript_path=self.transcript(*base), last_assistant_message="Waiting."))
        self.sb.start_tracker()
        row = self.row()
        self.assertEqual((row["state"], row["kind"], row["needs"]), ("running", "background", "Waiting."))
        self.proc.hook(ev("Stop", transcript_path=self.transcript(*base, notification("a1", "t1")),
                          last_assistant_message="All done."))
        self.eventually(lambda: self.row()["state"] == "waiting")
        self.assertEqual((self.row()["kind"], self.row()["needs"]), ("turn-ended", "All done."))


# ---------------------------------------------------------------------------------------------------------------------


class ClaudeCollector(InputsCase):
    def facts_for(self, pid=None, pid_start=PS_START, state="running", **kw):
        kw.setdefault("kind", None if state == "running" else "turn-ended")
        return self.cc_facts(pid=pid, pid_start=pid_start, state=state, **kw)

    def test_a_session_is_gone_when_its_process_is_missing_or_was_replaced(self):
        """Rules: R-SES-62, R-SES-63"""
        alive, dead, replaced, blind, plain, nopid, slow = (self.sb.session_proc() for _ in range(7))
        dead.end()
        table = read_json(os.path.join(self.sb.test, "fakes", "ps.json"), {})
        del table[str(blind.pid)]  # ps prints nothing for it
        write_atomic(os.path.join(self.sb.test, "fakes", "ps.json"), json.dumps(table))
        self.sb.ps(slow.pid, delay={"lstart": 5})  # a ps that takes more than 2 seconds counts as no answer
        cases = {
            "cc-alive": (self.facts_for(alive.pid), ("running", None)),
            "cc-dead": (self.facts_for(dead.pid), ("gone", None)),
            "cc-dead-waiting": (self.facts_for(dead.pid, state="waiting"), ("gone", None)),
            "cc-replaced": (self.facts_for(replaced.pid, pid_start="Mon Mar  2 08:00:00 2026"), ("gone", None)),
            "cc-blind": (self.facts_for(blind.pid, pid_start="Mon Mar  2 08:00:00 2026"), ("running", None)),
            "cc-slow": (self.facts_for(slow.pid, pid_start="Mon Mar  2 08:00:00 2026"), ("running", None)),
            "cc-nostart": (self.facts_for(plain.pid, pid_start=""), ("running", None)),
            "cc-nopid": (self.facts_for(None), ("running", None)),
            "cc-zeropid": (self.facts_for(0), ("running", None)),
            "cc-ended": (self.facts_for(dead.pid, state="ended", kind=None), ("ended", None)),
            "cc-otheruser": (self.facts_for(1, pid_start=""), ("running", None)),  # process 1 is not ours to signal
        }
        for key, (facts, _) in cases.items():
            self.hand_session(key, facts)
        self.sb.start_tracker()
        for key, (_, expected) in cases.items():
            with self.subTest(key):
                row = self.row(key)
                self.assertEqual((row["state"], row["kind"]), expected)
        self.assertEqual(self.facts("cc-dead")["state"], "running")  # the facts file is left as the hook wrote it
        alive.end()  # the verdict is made again at every poll
        self.eventually(lambda: self.row("cc-alive")["state"] == "gone")
        self.assertEqual(self.row("cc-ended")["state"], "ended")


class Shown(InputsCase):
    def test_the_title_comes_from_title_txt_else_from_the_prompt(self):
        """Rules: R-SES-43"""
        prompt = "Fix the widget loader\n\nand   then open a PR for it in testorg/widgets please"
        flat = " ".join(prompt.split())
        self.assertGreater(len(flat), 60)
        self.hand_session("cc-plain", self.cc_facts(prompt=prompt))
        self.hand_session("cc-named", self.cc_facts(prompt=prompt), title_txt="  Real\n  task  \n")
        self.hand_session("cc-long", self.cc_facts(prompt=prompt), title_txt="abcdefghij" * 10)
        self.hand_session("cc-blank", self.cc_facts(prompt=prompt), title_txt="  \n \n")
        self.hand_session("cc-later", self.cc_facts(prompt=prompt))
        self.sb.start_tracker()
        self.assertEqual(self.row("cc-plain")["title"], flat[:60])
        self.assertEqual(self.row("cc-named")["title"], "Real task")
        self.assertEqual(self.row("cc-long")["title"], "abcdefghij" * 8)
        self.assertEqual(self.row("cc-blank")["title"], flat[:60])
        self.assertEqual(self.row("cc-later")["title"], flat[:60])
        self.assertEqual(self.agent_state("title", "cc-later", "Widget loader retries (ECHO-123)").returncode, 0)
        self.eventually(lambda: self.row("cc-later")["title"] == "Widget loader retries (ECHO-123)")

    def test_the_summary_is_summary_txt_trimmed_and_read_at_every_poll(self):
        """Rules: R-SES-44"""
        self.hand_session("cc-a", self.cc_facts(), summary_txt="  Doing X for ECHO-123.  \n\n")
        self.hand_session("cc-b", self.cc_facts())
        self.sb.start_tracker()
        self.assertEqual((self.row("cc-a")["summary"], self.row("cc-b")["summary"]), ("Doing X for ECHO-123.", ""))
        self.assertEqual(self.agent_state("summary", "cc-b", "Now doing Y.").returncode, 0)
        self.eventually(lambda: self.row("cc-b")["summary"] == "Now doing Y.")

    def test_a_finish_request_marks_a_claude_code_session_done_by_its_epoch_or_its_ts(self):
        """Rules: R-SES-45"""
        cases = {"cc-epoch": ({"epoch": self.sb.now - 5, "ts": "ignored", "by": "agent"}, "done"),
                 "cc-ts": ({"ts": "2026-03-03T09:00:00+00:00", "by": "agent"}, "done"),
                 "cc-local": ({"ts": "2026-03-03T09:00:00", "by": "agent"}, "done"),
                 "cc-text-epoch": ({"epoch": "1772532000", "by": "agent"}, "active"),
                 "cc-no-time": ({"by": "agent"}, "active"), "cc-bad-ts": ({"ts": "yesterday"}, "active")}
        for key, (done, _) in cases.items():
            self.hand_session(key, self.cc_facts(), done_json=json.dumps(done))
        self.sb.start_tracker()
        for key, (_, lifecycle) in cases.items():
            with self.subTest(key):
                self.assertEqual(self.row(key)["lifecycle"], lifecycle)
        self.assertEqual(self.row("cc-ts")["section"], "done")


# ---------------------------------------------------------------------------------------------------------------------


MS = 1000
LIST = "/api/session?parentID=null&limit=100"
ACTIVE = "/api/session/active"


def form_path(directory):
    return "/api/form?location%5Bdirectory%5D=" + quote(directory, safe="/")


def permission_path(directory):
    return "/api/permission/request?location%5Bdirectory%5D=" + quote(directory, safe="/")


def message_path(sid, kind):
    order, role = ("asc", "user") if kind == "user" else ("desc", "assistant")
    return "/api/session/%s/message?limit=1&order=%s&type=%s" % (sid, order, role)


class OpenCode(InputsCase):
    """The tracker reads OpenCode through `opencode api get <path>`; a fake `opencode` on PATH answers each path."""

    def session(self, sid, directory="/work/a", parent=None, updated=100, idle=None, viewed=None, title="Fix the widget",
                archived=None):
        """A session as the service lists it; every time is given as seconds before the fake clock."""
        now = self.sb.now
        t = {"created": int((now - updated - 50) * MS), "updated": int((now - updated) * MS)}
        for name, ago in (("idle", idle), ("viewed", viewed), ("archived", archived)):
            if ago is not None:
                t[name] = int((now - ago) * MS)
        s = {"id": sid, "title": title, "time": t, "location": {"directory": directory}}
        if parent:
            s["parentID"] = parent
        if title is None:
            del s["title"]
        return s

    def world(self, pages=(), active=(), forms=None, perms=None, first=None, assistant=None, byid=None, raw=()):
        """Teach the fake the whole service. pages: a list of (sessions, next cursor or None); `raw` rules go first."""
        rules = list(raw)

        def add(contains, payload=None, code=0, stdout=None, stderr=""):
            rules.append({"contains": contains, "stdout": json.dumps(payload) if stdout is None else stdout,
                          "stderr": stderr, "code": code})
        add([ACTIVE], {"data": {sid: {"type": "running"} for sid in active}})
        for directory, items in (forms or {}).items():
            add([form_path(directory)], {"location": {}, "data": items})
        for directory, items in (perms or {}).items():
            add([permission_path(directory)], {"location": {}, "data": items})
        add(["/api/form"], {"location": {}, "data": []})
        add(["/api/permission/request"], {"location": {}, "data": []})
        for sid, text in (first or {}).items():
            add([message_path(sid, "user")], {"data": [{"type": "user", "text": text}]})
        for sid, parts in (assistant or {}).items():
            add([message_path(sid, "assistant")], {"data": [{"type": "assistant", "content": parts}]})
        add(["&type=user"], {"data": []})
        add(["&type=assistant"], {"data": []})
        for sid, s in (byid or {}).items():
            add(["/api/session/%s" % sid], {"data": s})
        for i, (sessions, nxt) in enumerate(pages):
            contains = [LIST] if i == 0 else ["cursor=%s&limit=100" % quote(pages[i - 1][1], safe="")]
            add(contains, {"data": sessions, "cursor": {"next": nxt}})
        add(["/api/session/"], stdout="", stderr="404 not found", code=1)  # any other session by id
        write_atomic(os.path.join(self.sb.test, "fakes", "opencode.json"), json.dumps(rules))

    @staticmethod
    def rule(contains, payload=None, stdout=None, stderr="", code=0, delay=0):
        """A raw fake rule (for `raw=` in world()): answers `payload` as JSON, or the text `stdout`."""
        return {"contains": [contains] if isinstance(contains, str) else contains,
                "stdout": json.dumps(payload) if stdout is None else stdout, "stderr": stderr, "code": code,
                "delay": delay}

    def one_page(self, *sessions, **kw):
        self.world(pages=[(list(sessions), None)], **kw)

    def paths(self):
        calls = self.sb.calls("opencode")
        for c in calls:
            self.assertEqual(c["argv"][:2], ["api", "get"])
            self.assertEqual(len(c["argv"]), 3)
        return [c["argv"][2] for c in calls]

    def first_poll_paths(self):
        paths = self.paths()
        starts = [i for i, p in enumerate(paths) if p == LIST]
        return paths[:starts[1]] if len(starts) > 1 else paths

    def count(self, text):
        return len([p for p in self.paths() if text in p])

    def key(self, sid):
        return "oc-" + sid

    def oc_row(self, sid):
        return self.row(self.key(sid))

    def track(self, *sids):
        """Make the tracker know these sessions already (a tracker.json, as an earlier run would have left)."""
        for sid in sids:
            self.hand_session(self.key(sid))
            write_atomic(os.path.join(self.session_dir(self.key(sid)), "tracker.json"),
                         json.dumps({"first_seen": self.sb.now - 1000}))

    def health(self):
        return self.sb.api_state()["health"]

    # -- the requests --------------------------------------------------------------------------------------------
    def test_each_poll_makes_its_requests_in_order_through_opencode_api_get(self):
        """Rules: R-SES-64, R-SES-65, R-SES-70, R-SES-71, R-SES-72"""
        self.one_page(self.session("ses_1", "/work/zeta"), self.session("ses_2", "/work/alpha"),
                      self.session("ses_3", "/work/mid", idle=60),
                      active=["ses_1", "ses_2"], first={"ses_1": "One", "ses_2": "Two", "ses_3": "Three"},
                      assistant={"ses_3": [{"type": "text", "text": "Done?"}]})
        self.sb.start_tracker()
        self.assertEqual(self.first_poll_paths(), [
            LIST, ACTIVE,
            form_path("/work/alpha"), permission_path("/work/alpha"), form_path("/work/zeta"),
            permission_path("/work/zeta"),
            message_path("ses_1", "user"), message_path("ses_2", "user"), message_path("ses_3", "user"),
            message_path("ses_3", "assistant")])

    def test_a_directory_is_percent_encoded_with_slashes_kept(self):
        """Rules: R-SES-71"""
        self.one_page(self.session("ses_1", "/work/my dir/x&y"), active=["ses_1"])
        self.sb.start_tracker()
        self.assertIn("/api/form?location%5Bdirectory%5D=/work/my%20dir/x%26y", self.first_poll_paths())
        self.assertIn("/api/permission/request?location%5Bdirectory%5D=/work/my%20dir/x%26y", self.first_poll_paths())

    def test_further_pages_are_requested_by_cursor_until_there_is_no_next(self):
        """Rules: R-SES-66"""
        self.world(pages=[([self.session("ses_1")], "c1"), ([self.session("ses_2")], "x y/z"),
                          ([self.session("ses_3")], None)])
        self.sb.start_tracker()
        self.assertEqual(self.first_poll_paths()[:4], [LIST, "/api/session?cursor=c1&limit=100",
                                                       "/api/session?cursor=x%20y%2Fz&limit=100", ACTIVE])
        self.assertEqual(sorted(r["key"] for r in self.sb.api_state()["sessions"]),
                         ["oc-ses_1", "oc-ses_2", "oc-ses_3"])

    def test_an_id_repeated_on_a_later_page_is_listed_once_with_the_later_data(self):
        """Rules: R-SES-66"""
        self.world(pages=[([self.session("ses_1", title="Early title"), self.session("ses_2")], "c1"),
                          ([self.session("ses_1", title="Later title")], None)],
                   first={"ses_1": "One", "ses_2": "Two"})
        self.sb.start_tracker()
        self.assertEqual(sorted(r["key"] for r in self.sb.api_state()["sessions"]), ["oc-ses_1", "oc-ses_2"])
        self.assertEqual(self.oc_row("ses_1")["title"], "Later title")
        lookups = [p for p in self.first_poll_paths() if "type=user" in p]
        self.assertEqual(lookups, [message_path("ses_1", "user"), message_path("ses_2", "user")])  # first place kept

    def test_paging_stops_at_an_empty_page_or_a_page_of_sessions_older_than_the_cutoff(self):
        """Rules: R-SES-67"""
        old = [self.session("ses_old1", updated=10 * 86400), self.session("ses_old2", updated=9 * 86400)]
        self.world(pages=[(old, "c1"), ([self.session("ses_new")], None)])
        self.sb.start_tracker()
        self.assertEqual(self.first_poll_paths()[:2], [LIST, ACTIVE])
        self.assertEqual(self.sb.api_state()["sessions"], [])
        self.sb.stop_tracker()
        os.unlink(os.path.join(self.sb.test, "calls", "opencode.jsonl"))
        mixed = [self.session("ses_old1", updated=10 * 86400), self.session("ses_recent", updated=60)]
        self.world(pages=[(mixed, "c1"), ([], "c2"), ([self.session("ses_unseen")], None)])
        self.sb.start_tracker()
        self.assertEqual(self.first_poll_paths()[:3], [LIST, "/api/session?cursor=c1&limit=100", ACTIVE])
        self.assertEqual([r["key"] for r in self.sb.api_state()["sessions"]], ["oc-ses_recent"])

    def test_every_row_of_a_page_counts_for_the_stop_a_subagent_row_and_a_row_without_a_time_too(self):
        """Rules: R-SES-67"""
        old = self.session("ses_old", updated=10 * 86400)
        recent_child = self.session("ses_child", parent="ses_old", updated=60)
        undated = self.session("ses_undated")
        del undated["time"]["updated"]
        for label, page, further in (("a recent subagent row keeps paging", [old, recent_child], True),
                                     ("only old rows stop it", [old], False),
                                     ("a row without a time counts as old", [undated], False)):
            with self.subTest(label):
                self.sb.stop_tracker()
                if os.path.exists(os.path.join(self.sb.test, "calls", "opencode.jsonl")):
                    os.unlink(os.path.join(self.sb.test, "calls", "opencode.jsonl"))
                self.world(pages=[(page, "c1"), ([self.session("ses_next")], None)])
                self.sb.start_tracker()
                self.assertEqual("/api/session?cursor=c1&limit=100" in self.first_poll_paths(), further)

    def test_at_most_20_pages_are_requested_per_poll(self):
        """Rules: R-SES-68"""
        page = {"data": [self.session("ses_1")], "cursor": {"next": "more"}}
        self.world(raw=[{"contains": [LIST], "stdout": json.dumps(page), "stderr": "", "code": 0},
                        {"contains": ["cursor="], "stdout": json.dumps(page), "stderr": "", "code": 0}])
        self.sb.start_tracker()
        paths = self.first_poll_paths()
        self.assertEqual(paths[0], LIST)
        self.assertEqual(paths[1:20], ["/api/session?cursor=more&limit=100"] * 19)
        self.assertEqual(paths[20], ACTIVE)

    def test_message_lookups_come_after_everything_else_in_a_poll(self):
        """Rules: R-SES-73"""
        self.track("ses_far")
        self.one_page(self.session("ses_1"), active=["ses_1"], first={"ses_1": "One"},
                      byid={"ses_far": self.session("ses_far", updated=30 * 86400)})
        self.sb.start_tracker()
        self.assertEqual(self.first_poll_paths()[:5], [LIST, "/api/session/ses_far", ACTIVE, form_path("/work/a"),
                                                       permission_path("/work/a")])
        self.assertTrue(all("/message?" in p for p in self.first_poll_paths()[5:]))
        self.assertEqual(len(self.first_poll_paths()[5:]), 3)

    # -- which sessions -------------------------------------------------------------------------------------------
    def test_a_session_has_the_key_oc_plus_its_id_and_a_subagent_is_ignored(self):
        """Rules: R-SES-85"""
        self.one_page(self.session("ses_a"), self.session("ses_sub", parent="ses_a"))
        self.sb.start_tracker()
        self.assertEqual([r["key"] for r in self.sb.api_state()["sessions"]], ["oc-ses_a"])
        self.assertNotIn("oc-ses_sub", os.listdir(self.sb.state))
        self.assertEqual(self.oc_row("ses_a")["harness"], "oc")

    def test_sessions_older_than_seven_days_are_not_picked_up_by_default(self):
        """Rules: R-SES-86"""
        self.one_page(self.session("ses_6d", updated=6 * 86400), self.session("ses_7d", updated=7 * 86400),
                      self.session("ses_8d", updated=8 * 86400))
        self.sb.start_tracker()
        self.assertEqual(sorted(r["key"] for r in self.sb.api_state()["sessions"]), ["oc-ses_6d", "oc-ses_7d"])

    def test_backfill_days_sets_how_far_back_sessions_are_picked_up(self):
        """Rules: R-SES-87"""
        self.sb.write_config({"backfill_days": 0.5})
        self.one_page(self.session("ses_11h", updated=11 * 3600), self.session("ses_13h", updated=13 * 3600))
        self.sb.start_tracker()
        self.assertEqual([r["key"] for r in self.sb.api_state()["sessions"]], ["oc-ses_11h"])
        self.sb.stop_tracker()
        self.sb.write_config({"backfill_days": 0})
        self.one_page(self.session("ses_now", updated=0), self.session("ses_1s", updated=1))
        self.sb.start_tracker()  # nothing older than the clock; ses_11h is tracked now and stays
        self.assertEqual(sorted(r["key"] for r in self.sb.api_state()["sessions"]), ["oc-ses_11h", "oc-ses_now"])
        self.sb.stop_tracker()
        self.sb.write_config({"backfill_days": -1})
        self.one_page(self.session("ses_fresh", updated=0))
        self.sb.start_tracker()  # the cutoff is in the future: only tracked sessions
        self.assertNotIn("oc-ses_fresh", [r["key"] for r in self.sb.api_state()["sessions"]])

    def test_backfill_days_is_read_once_at_startup(self):
        """Rules: R-SES-88"""
        self.one_page(self.session("ses_6d", updated=6 * 86400), self.session("ses_20d", updated=20 * 86400))
        self.sb.start_tracker()
        self.assertEqual([r["key"] for r in self.sb.api_state()["sessions"]], ["oc-ses_6d"])
        self.sb.write_config({"backfill_days": 30})
        self.sb.wait_polls(3)
        self.assertEqual([r["key"] for r in self.sb.api_state()["sessions"]], ["oc-ses_6d"])

    def test_an_archived_session_is_not_picked_up_but_a_tracked_one_is_kept_whatever_its_age(self):
        """Rules: R-SES-89"""
        self.track("ses_tracked", "ses_tracked_old")
        self.one_page(self.session("ses_archived", archived=10), self.session("ses_tracked", archived=10),
                      self.session("ses_tracked_old", updated=30 * 86400), self.session("ses_plain"))
        self.sb.start_tracker()
        self.assertEqual(sorted(r["key"] for r in self.sb.api_state()["sessions"]),
                         ["oc-ses_plain", "oc-ses_tracked", "oc-ses_tracked_old"])

    def test_a_session_with_no_update_time_counts_as_updated_at_time_zero(self):
        """Rules: R-SES-90"""
        self.track("ses_x")
        sessions = [self.session("ses_x"), self.session("ses_y")]
        for s in sessions:
            del s["time"]["updated"]
        self.one_page(*sessions)
        self.sb.start_tracker()
        self.assertEqual([r["key"] for r in self.sb.api_state()["sessions"]], ["oc-ses_x"])
        facts = self.facts("oc-ses_x")
        self.assertEqual((facts["updated"], facts["since"]), (0.0, 0.0))

    def test_a_tracked_session_missing_from_the_list_is_fetched_by_id(self):
        """Rules: R-SES-69"""
        self.track("ses_far")
        self.one_page(self.session("ses_new"), byid={"ses_far": self.session("ses_far", updated=30 * 86400, idle=29 * 86400)},
                      first={"ses_new": "New", "ses_far": "Far"})
        self.sb.start_tracker()
        self.assertIn("/api/session/ses_far", self.first_poll_paths())
        lookups = [p for p in self.first_poll_paths() if "type=user" in p]  # fetched sessions come after the listed ones
        self.assertEqual(lookups, [message_path("ses_new", "user"), message_path("ses_far", "user")])
        row = self.oc_row("ses_far")
        self.assertEqual((row["state"], row["kind"]), ("waiting", "turn-ended"))
        self.assertEqual(self.paths().count("/api/session/ses_new"), 0)  # listed sessions are not fetched again

    def test_a_tracked_session_the_service_no_longer_has_is_ended(self):
        """Rules: R-SES-91"""
        self.track("ses_gone", "ses_child", "ses_tagged", "ses_null", "ses_empty")
        self.hand_session("oc-ses_gone", self.cc_facts(harness="oc", session_id="ses_gone", title="Old title",
                                                       prompt="Old prompt", needs="Old reply"))
        tagged = {"_tag": "NotFound", "message": "session not found"}
        self.one_page(self.session("ses_new"), byid={"ses_child": self.session("ses_child", parent="ses_new")},
                      raw=[self.rule("/api/session/ses_tagged", tagged), self.rule("/api/session/ses_null", {"data": None}),
                           self.rule("/api/session/ses_empty", {"data": {}})])
        self.sb.start_tracker()
        for sid in ("ses_gone", "ses_child", "ses_tagged", "ses_null", "ses_empty"):
            with self.subTest(sid):
                row = self.oc_row(sid)
                self.assertEqual((row["state"], row["kind"]), ("ended", None))
        row = self.oc_row("ses_gone")  # what the tracker knew of it stays
        self.assertEqual((row["title"], row["prompt"], row["needs"]), ("Old title", "Old prompt", "Old reply"))
        self.assertTrue(self.health()["oc_reachable"])

    # -- what a session is doing ---------------------------------------------------------------------------------
    def test_a_session_is_running_when_active_waiting_for_a_form_or_a_permission_else_waiting_for_the_user(self):
        """Rules: R-SES-92, R-SES-93, R-SES-94, R-SES-95"""
        sessions = [self.session("ses_run", "/d1"), self.session("ses_q", "/d1"), self.session("ses_p", "/d1"),
                    self.session("ses_both", "/d1"), self.session("ses_idle", "/d1", idle=60, viewed=30),
                    self.session("ses_old", "/d2", updated=500), self.session("ses_far", "/d3")]
        self.one_page(*sessions, active=["ses_run", "ses_q", "ses_p", "ses_both"],
                      forms={"/d1": [{"id": "f1", "sessionID": "ses_q", "title": "Which env?", "fields": []},
                                     {"id": "f2", "sessionID": "ses_both", "title": "Which one?", "fields": []},
                                     {"id": "f3", "sessionID": "ses_idle", "title": "Not active, same directory"}],
                             "/d3": [{"id": "f4", "sessionID": "ses_far", "title": "Never asked about"}]},
                      perms={"/d1": [{"id": "r1", "sessionID": "ses_p", "action": "edit", "resources": ["/x/y.py"]},
                                     {"id": "r2", "sessionID": "ses_both", "action": "bash", "resources": ["ls"]}]})
        self.sb.start_tracker()
        expected = {"ses_run": ("running", None, ""), "ses_q": ("waiting", "question", "Which env?"),
                    "ses_p": ("waiting", "permission", "edit /x/y.py"), "ses_both": ("waiting", "permission", "bash ls"),
                    "ses_idle": ("waiting", "question", "Not active, same directory"),
                    "ses_old": ("waiting", "turn-ended", ""), "ses_far": ("waiting", "turn-ended", "")}
        for sid, (state, kind, needs) in expected.items():
            with self.subTest(sid):
                row = self.oc_row(sid)
                self.assertEqual((row["state"], row["kind"], row["needs"]), (state, kind, needs))
        since = {sid: self.facts(self.key(sid))["since"] for sid in expected}
        self.assertEqual(since, {"ses_run": None, "ses_q": None, "ses_p": None, "ses_both": None,
                                 "ses_idle": None, "ses_old": self.sb.now - 500, "ses_far": self.sb.now - 100})
        self.assertEqual(self.oc_row("ses_q")["waiting_since"], self.sb.now)  # no start time: waiting from this poll
        self.assertEqual(self.oc_row("ses_old")["waiting_since"], self.sb.now - 500)

    def test_a_waiting_session_waits_from_its_idle_time_else_from_its_last_update(self):
        """Rules: R-SES-95"""
        self.one_page(self.session("ses_idle", idle=60), self.session("ses_noidle", updated=300))
        self.sb.start_tracker()
        self.assertEqual(self.oc_row("ses_idle")["waiting_since"], self.sb.now - 60)
        self.assertEqual(self.oc_row("ses_noidle")["waiting_since"], self.sb.now - 300)

    def test_the_text_of_a_question_or_a_permission_request(self):
        """Rules: R-SES-96, R-SES-97"""
        ids = ["ses_p1", "ses_p2", "ses_p3", "ses_p4", "ses_p5", "ses_q1", "ses_q2"]
        permission = lambda sid, **kw: dict({"id": "r-" + sid, "sessionID": sid}, **kw)
        self.one_page(*[self.session(sid, "/d1") for sid in ids], active=ids, forms={"/d1": [
            {"id": "f1", "sessionID": "ses_q1"}, {"id": "f2", "sessionID": "ses_q2", "title": "q" * 700}]},
            perms={"/d1": [
                permission("ses_p1", action="edit", resources=["/x/y.py", "/x/z.py"], message="Allow the edit?"),
                permission("ses_p2"), permission("ses_p3", action="bash", resources=[], message="Run it?"),
                permission("ses_p4", action="edit", resources=["/x/y.py"], message="m" * 700),
                permission("ses_p5", resources=["/x/y.py"])]})
        self.sb.start_tracker()
        text = {sid: self.oc_row(sid)["needs"] for sid in ids}
        self.assertEqual(text["ses_p1"], "edit /x/y.py, /x/z.py — Allow the edit?")
        self.assertEqual(text["ses_p2"], "permission")
        self.assertEqual(text["ses_p3"], "bash — Run it?")
        self.assertEqual(text["ses_p4"], ("edit /x/y.py — " + "m" * 700)[:600])
        self.assertEqual(text["ses_p5"], "permission /x/y.py")
        self.assertEqual((text["ses_q1"], text["ses_q2"]), ("", "q" * 600))

    def test_the_active_list_decides_which_sessions_are_running_and_a_missing_data_means_none(self):
        """Rules: R-SES-70"""
        self.one_page(self.session("ses_run"), self.session("ses_idle", "/d2"), active=["ses_run"],
                      raw=[{"contains": [ACTIVE], "stdout": json.dumps({"data": None}), "stderr": "", "code": 0}])
        self.sb.start_tracker()
        self.assertEqual(self.oc_row("ses_run")["state"], "waiting")  # the raw rule answered first: no active sessions
        self.one_page(self.session("ses_run"), self.session("ses_idle", "/d2"), active=["ses_run"])
        self.eventually(lambda: self.oc_row("ses_run")["state"] == "running")
        self.assertEqual(self.oc_row("ses_idle")["state"], "waiting")

    def test_a_session_titles_directory_and_times_come_from_its_listing(self):
        """Rules: R-SES-98, R-SES-99"""
        listing = self.session("ses_abc123", "/work/widgets", title="Fix the widget", idle=60, viewed=30, updated=100)
        nameless = self.session("ses_nameless", title=None)
        placeless = dict(self.session("ses_placeless", title=""), location={})
        self.one_page(listing, nameless, placeless, first={"ses_abc123": "Fix the widget loader"},
                      assistant={"ses_abc123": [{"type": "reasoning", "text": "hmm"},
                                                {"type": "text", "text": "Shall I also update the docs?"}]})
        self.sb.start_tracker()
        now = self.sb.now
        self.assertEqual(self.facts("oc-ses_abc123"), {
            "dir": "/work/widgets", "harness": "oc", "kind": "turn-ended", "needs": "Shall I also update the docs?",
            "pid": None, "pid_start": "", "prompt": "Fix the widget loader", "seq_ns": 0, "session_id": "ses_abc123",
            "since": now - 60, "state": "waiting", "title": "Fix the widget", "title_off": False, "updated": now - 100,
            "viewed": now - 30})
        raw = read_text(os.path.join(self.session_dir("oc-ses_abc123"), "facts.json"))
        self.assertEqual(raw, json.dumps(self.facts("oc-ses_abc123"), indent=2, sort_keys=True) + "\n")
        self.assertEqual(self.facts("oc-ses_nameless")["title"], "(untitled session)")
        self.assertEqual(self.facts("oc-ses_placeless")["title"], "(untitled session)")
        self.assertEqual((self.facts("oc-ses_placeless")["dir"], self.facts("oc-ses_nameless")["viewed"]), ("", None))
        self.assertEqual(self.oc_row("ses_abc123")["title"], "Fix the widget")
        self.assertNotIn("done_ts", self.facts("oc-ses_abc123"))

    def test_a_finish_request_marks_an_opencode_session_done_only_by_its_epoch(self):
        """Rules: R-SES-45"""
        self.hand_session("oc-ses_epoch", done_json=json.dumps({"epoch": self.sb.now - 5, "ts": "x", "by": "agent"}))
        self.hand_session("oc-ses_ts", done_json=json.dumps({"ts": "2026-03-03T09:00:00+00:00", "by": "agent"}))
        self.one_page(self.session("ses_epoch"), self.session("ses_ts"))
        self.sb.start_tracker()
        self.assertEqual((self.oc_row("ses_epoch")["lifecycle"], self.oc_row("ses_ts")["lifecycle"]),
                         ("done", "active"))

    # -- prompts and replies --------------------------------------------------------------------------------------
    def test_the_first_prompt_is_fetched_once_and_cut_to_4096_characters(self):
        """Rules: R-SES-100"""
        self.one_page(self.session("ses_a"), self.session("ses_long"),
                      first={"ses_a": "Fix the widget loader", "ses_long": "p" * 5000})
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.oc_row("ses_a")["prompt"], "Fix the widget loader")
        self.assertEqual(self.oc_row("ses_long")["prompt"], "p" * 4096)
        self.assertEqual(self.paths().count(message_path("ses_a", "user")), 1)

    def test_a_session_without_a_prompt_is_asked_again_only_when_it_changes(self):
        """Rules: R-SES-100"""
        self.one_page(self.session("ses_e", updated=100))
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.paths().count(message_path("ses_e", "user")), 1)
        self.one_page(self.session("ses_e", updated=40), first={"ses_e": "At last"})
        self.eventually(lambda: self.oc_row("ses_e")["prompt"] == "At last")
        self.assertEqual(self.paths().count(message_path("ses_e", "user")), 2)

    def test_a_prompt_and_a_reply_kept_in_the_facts_file_are_not_fetched_again_after_a_restart(self):
        """Rules: R-SES-100, R-SES-101"""
        self.hand_session("oc-ses_k", {
            "dir": "/work/a", "harness": "oc", "kind": "turn-ended", "needs": "Kept reply", "pid": None,
            "pid_start": "", "prompt": "Kept prompt", "seq_ns": 0, "session_id": "ses_k", "since": self.sb.now - 100,
            "state": "waiting", "title": "Fix the widget", "title_off": False, "updated": self.sb.now - 100,
            "viewed": None})
        self.one_page(self.session("ses_k", updated=100), first={"ses_k": "Fresh prompt"},
                      assistant={"ses_k": [{"type": "text", "text": "Fresh reply"}]})
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        row = self.oc_row("ses_k")
        self.assertEqual((row["prompt"], row["needs"]), ("Kept prompt", "Kept reply"))
        self.assertEqual(self.count("/message?"), 0)

    def test_the_latest_reply_is_fetched_when_a_turn_ends_and_kept_until_the_next_turn(self):
        """Rules: R-SES-101"""
        parts = lambda text: [{"type": "text", "text": text}]
        self.one_page(self.session("ses_n", idle=60, updated=100), assistant={"ses_n": parts("First")})
        self.sb.start_tracker()
        self.assertEqual(self.oc_row("ses_n")["needs"], "First")
        self.sb.wait_polls(2)
        self.assertEqual(self.count("type=assistant"), 1)
        self.one_page(self.session("ses_n", idle=60, updated=40), assistant={"ses_n": parts("Changed text")})
        self.sb.wait_polls(3)  # updated moved, but the reply it already has is kept
        self.assertEqual((self.oc_row("ses_n")["needs"], self.count("type=assistant")), ("First", 1))
        self.one_page(self.session("ses_n", updated=20), active=["ses_n"], assistant={"ses_n": parts("Second")})
        self.eventually(lambda: self.oc_row("ses_n")["state"] == "running")
        self.assertEqual(self.oc_row("ses_n")["needs"], "")
        self.one_page(self.session("ses_n", idle=10, updated=10), assistant={"ses_n": parts("Second")})
        self.eventually(lambda: self.oc_row("ses_n")["needs"] == "Second")
        self.assertEqual(self.count("type=assistant"), 2)

    def test_only_the_first_message_row_is_read_whatever_its_own_type(self):
        """Rules: R-SES-100, R-SES-102"""
        def reply(*texts):
            return {"type": "assistant", "content": [{"type": "text", "text": t} for t in texts]}
        self.one_page(*[self.session(sid) for sid in ("ses_1", "ses_2", "ses_3")], raw=[
            self.rule(message_path("ses_1", "user"), {"data": [{"type": "assistant", "text": "first row"},
                                                               {"type": "user", "text": "second row"}]}),
            self.rule(message_path("ses_1", "assistant"), {"data": [dict(reply("from a user row"), type="user"),
                                                                    reply("second row")]}),
            self.rule(message_path("ses_2", "user"), {"data": [{"type": "user", "text": 5}]}),
            self.rule(message_path("ses_2", "assistant"), {"data": [reply(7)]}),
            self.rule(message_path("ses_3", "user"), {"data": [{"type": "user", "text": ""},
                                                                {"type": "user", "text": "second row"}]}),
            self.rule(message_path("ses_3", "assistant"), {"data": [{"type": "assistant", "content": []}, reply("second")]})])
        self.sb.start_tracker()
        got = {sid: (self.oc_row(sid)["prompt"], self.oc_row(sid)["needs"]) for sid in ("ses_1", "ses_2", "ses_3")}
        self.assertEqual(got, {"ses_1": ("first row", "from a user row"), "ses_2": ("5", "7"), "ses_3": ("", "")})

    def test_the_reply_is_the_last_text_part_cut_to_600_characters(self):
        """Rules: R-SES-102"""
        texts = {"ses_1": [{"type": "reasoning", "text": "hmm"}, {"type": "text", "text": "first"}, {"type": "tool"},
                           {"type": "text", "text": "last words"}],
                 "ses_2": [{"type": "tool"}, {"type": "reasoning", "text": "thinking"}],
                 "ses_3": [{"type": "text", "text": "real"}, {"type": "text", "text": ""}, {"type": "text"}],
                 "ses_4": [{"type": "text", "text": "r" * 700}]}
        self.one_page(*[self.session(sid) for sid in ["ses_1", "ses_2", "ses_3", "ses_4", "ses_5"]], assistant=texts)
        self.sb.start_tracker()
        self.assertEqual({sid: self.oc_row(sid)["needs"] for sid in ["ses_1", "ses_2", "ses_3", "ses_4", "ses_5"]},
                         {"ses_1": "last words", "ses_2": "", "ses_3": "real", "ses_4": "r" * 600, "ses_5": ""})

    def test_a_failed_message_lookup_leaves_the_text_empty_and_the_poll_reachable(self):
        """Rules: R-SES-83"""
        broken = [{"contains": ["/api/session/ses_a/message"], "stdout": "", "stderr": "boom", "code": 1}]
        self.one_page(self.session("ses_a"), raw=broken)
        self.sb.start_tracker()
        row = self.oc_row("ses_a")
        self.assertEqual((row["prompt"], row["needs"], row["state"]), ("", "", "waiting"))
        self.assertTrue(self.health()["oc_reachable"])

    def test_at_most_ten_sessions_per_poll_get_message_lookups(self):
        """Rules: R-SES-103"""
        ids = ["ses_%02d" % i for i in range(1, 13)]
        first = {sid: "Prompt of " + sid for sid in ids}
        assistant = {sid: [{"type": "text", "text": "Reply of " + sid}] for sid in ids}
        self.one_page(*[self.session(sid, updated=100) for sid in ids], first=first, assistant=assistant)
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual((self.count("type=user"), self.count("type=assistant")), (10, 10))
        self.assertEqual([self.oc_row(sid)["prompt"] for sid in ids[:10]], [first[sid] for sid in ids[:10]])
        self.assertEqual([self.oc_row(sid)["prompt"] for sid in ids[10:]], ["", ""])  # not retried until they change
        self.one_page(*[self.session(sid, updated=100) for sid in ids[:11]], self.session(ids[11], updated=30),
                      first=first, assistant=assistant)
        self.eventually(lambda: self.oc_row(ids[11])["prompt"] == first[ids[11]])
        self.assertEqual(self.oc_row(ids[10])["prompt"], "")

    # -- failures -------------------------------------------------------------------------------------------------
    def test_a_failed_request_makes_the_poll_unreachable_with_the_reason(self):
        """Rules: R-SES-75, R-SES-76, R-SES-77, R-SES-78, R-SES-79, R-SES-74, R-SES-82"""
        def listing(**rule):
            return [dict({"contains": [LIST], "stdout": "", "stderr": "", "code": 0}, **rule)]
        self.one_page(self.session("ses_a"))
        self.sb.start_tracker()
        self.assertEqual((self.health()["oc_reachable"], self.health()["oc_error"]), (True, ""))
        long_out = "o" * 300
        cases = [
            ("exit status", listing(stdout="boom", stderr=" bad\n", code=3),
             "opencode api get %s: exit 3: boom bad" % LIST),
            ("output cut to 200 characters", listing(stdout=long_out, code=2),
             "opencode api get %s: exit 2: %s" % (LIST, "o" * 200)),
            ("output trimmed before it is cut", listing(stdout="  \n" + "p" * 250, stderr="\n  ", code=2),
             "opencode api get %s: exit 2: %s" % (LIST, "p" * 200)),
            ("padding before the text is trimmed away first", listing(stdout=" " * 250 + "boom", code=2),
             "opencode api get %s: exit 2: boom" % LIST),
            ("standard output and error joined with nothing between", listing(stdout="one", stderr="two", code=2),
             "opencode api get %s: exit 2: onetwo" % LIST),
            ("404 beyond the shown 200 characters", listing(stdout="q" * 300 + " 404", code=1), LIST),
            ("404 in the output", listing(stderr="HTTP 404", code=1), LIST),
            ("not JSON", listing(stdout="<html>"), "opencode api get %s: not JSON" % LIST),
            ("an error object", listing(stdout=json.dumps({"_tag": "Unauthorized", "message": "no token"})),
             "Unauthorized: no token"),
            ("an error object without a message", listing(stdout=json.dumps({"_tag": "Busy"})), "Busy: "),
            ("an error object with a null message", listing(stdout=json.dumps({"_tag": "Busy", "message": None})),
             "Busy: None"),
            ("an error object with a null tag", listing(stdout=json.dumps({"_tag": None})), "None: "),
            ("not found tag", listing(stdout=json.dumps({"_tag": "SessionNotFound", "message": "gone"})),
             "SessionNotFound: gone"),
            ("a session without an id", listing(stdout=json.dumps({"data": [{"title": "x"}]})),
             "unexpected OpenCode response: KeyError('id')"),
        ]
        for label, raw, expected in cases:
            with self.subTest(label):
                self.one_page(self.session("ses_a"), raw=raw)
                self.eventually(lambda: self.health()["oc_error"] == expected)
                self.assertFalse(self.health()["oc_reachable"])
                self.eventually(lambda: "OpenCode service unreachable: " + expected in self.sb.tracker_log())
        with self.subTest("opencode cannot be run"):
            os.unlink(os.path.join(self.sb.bin, "opencode"))
            self.eventually(lambda: self.health()["oc_error"].startswith("opencode api get failed: "))
            self.assertFalse(self.health()["oc_reachable"])
            os.symlink(FAKE, os.path.join(self.sb.bin, "opencode"))
        self.one_page(self.session("ses_a"))
        self.eventually(lambda: self.health()["oc_reachable"])
        self.assertEqual(self.health()["oc_error"], "")

    def test_a_failed_lookup_of_a_tracked_session_by_id_makes_the_poll_unreachable(self):
        """Rules: R-SES-75"""
        self.track("ses_flaky")
        self.one_page(self.session("ses_new"), raw=[{"contains": ["/api/session/ses_flaky"], "stdout": "boom",
                                                       "stderr": "", "code": 1}])
        self.sb.start_tracker()
        self.assertFalse(self.health()["oc_reachable"])
        self.assertEqual(self.health()["oc_error"], "opencode api get /api/session/ses_flaky: exit 1: boom")

    def test_a_404_is_a_not_found_answer_only_in_a_failing_call_and_never_in_one_that_succeeded(self):
        """Rules: R-SES-76"""
        self.track("ses_gone")
        self.one_page(self.session("ses_a"), active=["ses_a"], raw=[
            self.rule("/api/session/ses_gone", stdout="q" * 300, stderr="HTTP 404 in the error text", code=1),
            self.rule("/api/form", {"data": [], "note": "404 means nothing here"})])
        self.sb.start_tracker()
        self.assertTrue(self.health()["oc_reachable"])
        self.assertEqual(self.oc_row("ses_gone")["state"], "ended")  # the 404 came after 300 characters
        self.assertEqual(self.oc_row("ses_a")["state"], "running")  # a 404 in an answer that exited 0 is just text

    def test_a_request_that_hangs_is_stopped_after_15_seconds_and_fails_the_poll(self):
        """Rules: R-SES-84"""
        self.one_page(self.session("ses_a"))
        self.sb.start_tracker()
        self.assertTrue(self.health()["oc_reachable"])
        asked = len([p for p in self.paths() if p == LIST])
        self.world(pages=[([self.session("ses_a")], None)], raw=[self.rule(LIST, {"data": []}, delay=25)])
        self.eventually(lambda: len([p for p in self.paths() if p == LIST]) > asked, timeout=15)
        began = time.monotonic()  # no earlier than the slow request started
        self.eventually(lambda: not self.health()["oc_reachable"], timeout=40)
        took = time.monotonic() - began
        self.assertTrue(self.health()["oc_error"].startswith("opencode api get failed: "), self.health()["oc_error"])
        self.assertIn("timed out after 15", self.health()["oc_error"])
        self.assertGreaterEqual(took, 14)
        self.assertLess(took, 24)

    def test_a_wrong_shape_met_late_abandons_the_whole_poll_and_logs_it_once(self):
        """Rules: R-SES-80
        Quirk: R-SES-80"""
        self.hand_session("cc-bystander", self.cc_facts())
        viewed = self.session("ses_a")
        viewed["time"]["viewed"] = "yesterday"
        cases = [
            ("viewed is not a number", dict(pages=[([viewed], None)])),
            ("resources is not a list of strings", dict(
                active=["ses_a"], perms={"/work/a": [{"id": "r", "sessionID": "ses_a", "resources": [5]}]})),
            ("a message row that is not an object", dict(raw=[self.rule(message_path("ses_a", "user"), {"data": [5]})])),
            ("message data that is an object", dict(raw=[self.rule(message_path("ses_a", "user"), {"data": {"a": 1}})])),
            ("content that is a string", dict(assistant={"ses_a": "abc"})),
            ("content parts that are not objects", dict(assistant={"ses_a": [5]})),
            ("idle is not a number", dict(pages=[([dict(self.session("ses_a"), time=dict(
                self.session("ses_a")["time"], idle="soon"))], None)])),
            ("a form title that is not text", dict(
                active=["ses_a"], forms={"/work/a": [{"id": "f", "sessionID": "ses_a", "title": 5}]})),
        ]
        failures = lambda: read_text(os.path.join(self.sb.root, "tracker.log")).count("poll failed: ")
        for i, (label, kw) in enumerate(cases, start=1):
            with self.subTest(label):
                kw = dict(kw)
                if "pages" not in kw:
                    kw["pages"] = [([self.session("ses_a")], None)]
                self.world(**kw)
                if i == 1:
                    self.sb.start_tracker()
                self.eventually(lambda: failures() == i)
                self.sb.wait_polls(2)  # the same error is not logged again at every poll
                self.assertEqual(failures(), i)
                self.assertEqual(self.sb.api_state()["sessions"], [])  # not even the Claude Code session
                self.assertEqual((self.health()["oc_reachable"], self.health()["oc_error"]), (True, ""))
        self.one_page(self.session("ses_a"))
        self.eventually(lambda: sorted(r["key"] for r in self.sb.api_state()["sessions"]) == ["cc-bystander", "oc-ses_a"])

    def test_while_the_service_is_unreachable_the_known_sessions_keep_their_last_state(self):
        """Rules: R-SES-81"""
        self.one_page(self.session("ses_a", idle=60), first={"ses_a": "Fix the widget loader"},
                      assistant={"ses_a": [{"type": "text", "text": "Shall I?"}]})
        self.sb.start_tracker()
        before = (self.oc_row("ses_a"), read_text(os.path.join(self.session_dir("oc-ses_a"), "facts.json")))
        self.world(raw=[{"contains": ["/api/session"], "stdout": "", "stderr": "down", "code": 1}])
        self.eventually(lambda: not self.health()["oc_reachable"])
        self.sb.wait_polls(2)
        after = self.oc_row("ses_a")
        for name in ("state", "kind", "needs", "prompt", "title", "waiting_since", "lifecycle"):
            self.assertEqual(after[name], before[0][name], name)
        self.assertEqual(read_text(os.path.join(self.session_dir("oc-ses_a"), "facts.json")), before[1])
        self.assertIn("OpenCode service unreachable: opencode api get /api/session?parentID=null&limit=100: "
                      "exit 1: down", self.sb.tracker_log())
        self.one_page(self.session("ses_a", idle=60))
        self.eventually(lambda: self.health()["oc_reachable"])
        self.assertEqual(self.health()["oc_error"], "")

    def test_an_unreachable_reason_is_logged_once_in_a_row_and_a_recovery_line_follows(self):
        """Rules: R-SES-81, R-SES-126, R-SES-82"""
        def down(text):
            self.world(raw=[{"contains": ["/api/session"], "stdout": "", "stderr": text, "code": 1}])

        def lines(text):
            return self.sb.tracker_log().count(text)
        self.one_page(self.session("ses_a"))
        self.sb.start_tracker()
        self.assertEqual(lines("OpenCode service reachable again"), 0)  # no failure was logged
        down("down")
        self.eventually(lambda: lines("OpenCode service unreachable: ") == 1)
        self.sb.wait_polls(3)
        self.assertEqual(lines("OpenCode service unreachable: "), 1)  # the same reason adds no line
        down("other")
        self.eventually(lambda: lines("OpenCode service unreachable: ") == 2)  # a different reason adds one
        self.sb.wait_polls(3)
        self.assertEqual(lines("OpenCode service unreachable: "), 2)
        self.assertEqual(lines("reachable again"), 0)
        self.one_page(self.session("ses_a"))
        self.eventually(lambda: lines("OpenCode service reachable again") == 1)
        self.sb.wait_polls(3)
        self.assertEqual(lines("OpenCode service reachable again"), 1)  # once, not at every poll
        down("other")  # the recovery ended the run, so the same reason is logged again
        self.eventually(lambda: lines("OpenCode service unreachable: ") == 3)
        self.assertEqual(lines("OpenCode service reachable again"), 1)

    def test_with_the_opencode_setting_off_nothing_is_asked_logged_or_shown_and_sessions_stay_frozen(self):
        """Rules: R-SES-127, R-STO-94"""
        self.one_page(self.session("ses_a", idle=60), first={"ses_a": "Fix the widget loader"},
                      assistant={"ses_a": [{"type": "text", "text": "Shall I?"}]})
        self.sb.start_tracker()
        before = (self.oc_row("ses_a"), read_text(os.path.join(self.session_dir("oc-ses_a"), "facts.json")))
        self.assertIs(self.health()["oc_reachable"], True)
        self.sb.write_config({"opencode": False})
        self.eventually(lambda: self.health()["oc_reachable"] is None)
        asked = len(self.paths())
        self.sb.wait_polls(3)
        self.assertEqual(len(self.paths()), asked)  # no `opencode` process is started
        self.assertEqual(self.health()["oc_error"], "")
        for name in ("state", "kind", "needs", "prompt", "title", "waiting_since", "lifecycle"):
            self.assertEqual(self.oc_row("ses_a")[name], before[0][name], name)
        self.assertEqual(read_text(os.path.join(self.session_dir("oc-ses_a"), "facts.json")), before[1])
        write_atomic(os.path.join(self.session_dir("oc-ses_a"), "title.txt"), "New name\n")
        self.eventually(lambda: self.oc_row("ses_a")["title"] == "New name")  # agent-written files are still read
        self.assertEqual(self.sb.post("/api/session/oc-ses_a/park")[0], 200)  # buttons still answer
        self.assertTrue(self.oc_row("ses_a")["parked"])
        self.assertNotIn("OpenCode service", self.sb.tracker_log())  # no line, either way
        self.sb.write_config({"opencode": True})  # back on: the next poll asks as usual
        self.eventually(lambda: self.health()["oc_reachable"] is True)
        self.assertGreater(len(self.paths()), asked)
        self.assertNotIn("OpenCode service", self.sb.tracker_log())

    def test_switching_the_setting_off_does_not_end_a_run_of_failures(self):
        """Rules: R-SES-127, R-SES-81, R-SES-126"""
        def lines(text):
            return self.sb.tracker_log().count(text)

        def switch(on):
            self.sb.write_config({"opencode": on})
            self.eventually(lambda: (self.health()["oc_reachable"] is not None) == on)
        self.one_page(self.session("ses_a"))
        self.world(raw=[{"contains": ["/api/session"], "stdout": "", "stderr": "down", "code": 1}])
        self.sb.start_tracker()
        self.eventually(lambda: lines("OpenCode service unreachable: ") == 1)
        switch(False)
        switch(True)  # still down with the same reason: no new line
        self.eventually(lambda: self.health()["oc_reachable"] is False)
        self.sb.wait_polls(3)
        self.assertEqual((lines("OpenCode service unreachable: "), lines("reachable again")), (1, 0))
        switch(False)
        self.one_page(self.session("ses_a"))  # reachable when it is switched back on
        switch(True)
        self.eventually(lambda: self.health()["oc_reachable"] is True)
        self.eventually(lambda: lines("OpenCode service reachable again") == 1)
        self.assertEqual(lines("OpenCode service unreachable: "), 1)

    def test_with_the_opencode_setting_off_from_the_start_no_request_is_ever_made(self):
        """Rules: R-SES-127, R-STO-94"""
        self.sb.write_config({"opencode": False})
        self.one_page(self.session("ses_a"))
        self.sb.start_tracker()
        self.sb.wait_polls(3)
        self.assertEqual(self.paths(), [])
        self.assertEqual((self.health()["oc_reachable"], self.health()["oc_error"]), (None, ""))
        self.assertEqual(self.sb.api_state()["sessions"], [])


DRIVER = r"""
import { readFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
const [pluginPath, specPath] = process.argv.slice(2)
const spec = JSON.parse(readFileSync(specPath, "utf8"))
const plugin = (await import(pathToFileURL(pluginPath).href)).default
const tools = {}, commands = {}, order = [], lookups = []
const ctx = {
  session: { get: async ({ sessionID }) => {
    lookups.push(sessionID)
    if ((spec.throws || []).includes(sessionID)) throw new Error("lookup failed")
    return { id: sessionID, parentID: (spec.parents || {})[sessionID] }
  } },
  tool: { transform: async (cb) => cb({ add: (t) => { tools[t.name] = t; order.push(t.name) } }) },
  command: { transform: async (cb) => cb({ add: (c) => { commands[c.name] = c } }) },
}
await plugin.setup(ctx)
const results = []
for (const c of spec.calls) {
  if (c.command) results.push((await commands[c.command].execute({ sessionID: c.session, prompt: {}, delivery: "steer" })) ?? null)
  else results.push(await tools[c.tool].execute(c.input || {}, { sessionID: c.session }))
}
console.log(JSON.stringify({ id: plugin.id, setup: typeof plugin.setup,
  tools: order.map((n) => ({ name: n, description: tools[n].description, input: tools[n].input })),
  commands: Object.values(commands).map((c) => ({ name: c.name, description: c.description })), results, lookups }))
"""
REGISTERED_TOOLS = json.loads(r'''[
 {
  "name": "agent_state_title",
  "description": "Agent tracker: set this session's title, a short name for the real task (at most 80 characters, e.g. 'Checkout rate-limit question (PROJ-123)'). Shown on the dashboard and in the work log in place of the prompt-derived title. Set it once the task is understood. Top-level sessions only.",
  "input": {
   "type": "object",
   "properties": {
    "text": {
     "type": "string",
     "description": "Plain text, at most 500 characters."
    }
   },
   "required": [
    "text"
   ],
   "additionalProperties": false
  }
 },
 {
  "name": "agent_state_summary",
  "description": "Agent tracker: record a 1-2 sentence present-tense summary of what this session is doing and for which ticket or repo. Overwrites the previous summary. Top-level sessions only.",
  "input": {
   "type": "object",
   "properties": {
    "text": {
     "type": "string",
     "description": "Plain text, at most 500 characters."
    }
   },
   "required": [
    "text"
   ],
   "additionalProperties": false
  }
 },
 {
  "name": "agent_state_log",
  "description": "Agent tracker: add one work-log line for something just accomplished (past tense, one or two sentences, at most 40 words; say why it mattered when that isn't obvious). Not progress chatter or housekeeping (status page updated, branch deleted, rebased). Never secrets or tokens. Top-level sessions only.",
  "input": {
   "type": "object",
   "properties": {
    "text": {
     "type": "string",
     "description": "Plain text, at most 500 characters."
    }
   },
   "required": [
    "text"
   ],
   "additionalProperties": false
  }
 },
 {
  "name": "agent_state_record",
  "description": "Agent tracker: save this session's review record (overwrites the last one). Markdown, at most 6000 characters: a frontmatter block (weight: major|normal, outcome: shipped|partial|abandoned|finding|in-progress, optional tickets/repos/prs as [a, b] lists), then paragraphs whose first sentence is the headline. Write it at milestones and before done; housekeeping-only sessions write none. See the agent-state skill. Top-level sessions only.",
  "input": {
   "type": "object",
   "properties": {
    "text": {
     "type": "string",
     "description": "The whole record, frontmatter included."
    }
   },
   "required": [
    "text"
   ],
   "additionalProperties": false
  }
 },
 {
  "name": "agent_state_release_note",
  "description": "Agent tracker: when a PR you worked on merges, save one plain-words sentence on what its ticket's merged work changes, for a manager (under about 25 words; no PR numbers, links or jargon). It shows on the dashboard's 'not yet in prod' card. The latest note for a ticket wins, so cover everything merged on it so far. Top-level sessions only.",
  "input": {
   "type": "object",
   "properties": {
    "ticket": {
     "type": "string",
     "description": "The Jira key, e.g. PROJ-123."
    },
    "text": {
     "type": "string",
     "description": "One sentence, at most 300 characters, no links."
    }
   },
   "required": [
    "ticket",
    "text"
   ],
   "additionalProperties": false
  }
 },
 {
  "name": "agent_state_done",
  "description": "Agent tracker: mark this session finished. Call it only when the user confirms the task is finished, or says /done. Top-level sessions only.",
  "input": {
   "type": "object",
   "properties": {},
   "additionalProperties": false
  }
 }
]''')
PLUGIN = os.path.join(IMPL, "opencode-plugin", "index.js")
ISO_MS = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z"


def instant(stamp):
    """Epoch seconds of a plugin timestamp (UTC, milliseconds, trailing Z)."""
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


@unittest.skipUnless(NODE, "node not installed")
class Plugin(InputsCase):
    """The OpenCode plugin, loaded by Node and given a fake plugin context written by the test."""

    def run_plugin(self, calls=(), parents=None, throws=None, env=None, unset=(), umask=None, plugin=PLUGIN):
        script = os.path.join(self.sb.root, "driver.mjs")
        spec = os.path.join(self.sb.root, "spec.json")
        write_atomic(script, DRIVER)
        write_atomic(spec, json.dumps({"calls": list(calls), "parents": parents or {}, "throws": throws or []}))
        e = dict(self.sb.env, **(env or {}))
        for name in unset:
            e.pop(name, None)
        r = subprocess.run([NODE, script, plugin, spec], capture_output=True, text=True, env=e, cwd=self.sb.root,
                           timeout=60, preexec_fn=(lambda: os.umask(umask)) if umask is not None else None)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def call(self, tool, session="ses_top", **input):
        return {"tool": tool, "session": session, "input": input}

    def one(self, tool, session="ses_top", **kw):
        """Run a single tool call and return what it answered."""
        return self.run_plugin([self.call(tool, session, **kw)])["results"][0]["content"]

    def oc_dir(self, sid="ses_top"):
        return os.path.join(self.sb.state, "oc-" + sid)

    def test_the_plugin_registers_its_six_tools_and_the_done_command(self):
        """Rules: R-SES-106"""
        out = self.run_plugin()
        self.assertEqual(out["tools"], REGISTERED_TOOLS)
        self.assertEqual(out["commands"], [{"name": "done", "description": "Tell the agent tracker this session is finished"}])
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])  # setting up writes nothing

    def test_the_default_export_has_the_id_agent_tracker_and_a_setup_function(self):
        """Rules: R-SES-105"""
        out = self.run_plugin()
        self.assertEqual((out["id"], out["setup"]), ("agent-tracker", "function"))

    def test_every_tool_answers_an_object_with_its_message_as_content_and_the_command_answers_nothing(self):
        """Rules: R-SES-107"""
        calls = [self.call("agent_state_title", text="A task"), self.call("agent_state_summary", text="Doing X."),
                 self.call("agent_state_log", text="Did it."), self.call("agent_state_record", text=RECORD),
                 self.call("agent_state_release_note", ticket="ECHO-123", text="Widgets retry."),
                 self.call("agent_state_done"), {"command": "done", "session": "ses_top"}]
        out = self.run_plugin(calls)["results"]
        self.assertEqual([r["content"] for r in out[:6]], ["title saved", "summary saved", "logged", "record saved",
                                                           "release note saved for ECHO-123", "marked done"])
        self.assertEqual([sorted(r) for r in out[:6]], [["content"]] * 6)
        self.assertIsNone(out[6])

    def test_the_package_makes_the_plugin_folder_an_es_module(self):
        """Rules: R-SES-104"""
        package = read_json(os.path.join(IMPL, "opencode-plugin", "package.json"), {})
        self.assertEqual((package["name"], package["private"], package["type"]),
                         ("agent-tracker-opencode", True, "module"))

    # -- where it writes -----------------------------------------------------------------------------------------
    def test_a_state_dir_variable_is_used_exactly_as_written(self):
        """Rules: R-SES-108"""
        spaced = os.path.join(self.sb.root, "states with a trailing space ")
        self.run_plugin([self.call("agent_state_log", text="x")], env={"AGENT_TRACKER_STATE_DIR": spaced})
        self.assertTrue(os.path.isdir(os.path.join(spaced, "oc-ses_top")))
        self.assertFalse(os.path.exists(spaced.rstrip()))
        self.run_plugin([self.call("agent_state_log", text="x")], env={"AGENT_TRACKER_STATE_DIR": "~/tilde-states"})
        self.assertTrue(os.path.isdir(os.path.join(self.sb.root, "~", "tilde-states", "oc-ses_top")))  # in the cwd
        self.assertFalse(os.path.exists(os.path.join(self.sb.home, "tilde-states")))

    def test_without_the_variable_the_state_dir_comes_from_local_json_or_the_home_default(self):
        """Rules: R-SES-108"""
        app = os.path.join(self.sb.root, "app")
        shutil.copytree(os.path.join(IMPL, "opencode-plugin"), os.path.join(app, "opencode-plugin"))
        plugin = os.path.join(app, "opencode-plugin", "index.js")
        absolute = os.path.join(self.sb.root, "abs-states")
        default = os.path.join(self.sb.home, ".agent-tracker", "states")
        cases = [("  ~/lj-states  ", os.path.join(self.sb.home, "lj-states")), ("~", self.sb.home),
                 (absolute, absolute), ("~other/x", os.path.join(self.sb.root, "~other", "x")),
                 ("   ", default), (5, default), (None, default)]
        for value, expected in cases:
            with self.subTest(state_dir=value):
                shutil.rmtree(os.path.join(expected, "oc-ses_top"), ignore_errors=True)
                write_atomic(os.path.join(app, "local.json"), json.dumps({} if value is None else {"state_dir": value}))
                self.run_plugin([self.call("agent_state_log", text="x")], plugin=plugin, unset=("AGENT_TRACKER_STATE_DIR",))
                self.assertTrue(os.path.isdir(os.path.join(expected, "oc-ses_top")), expected)
        write_atomic(os.path.join(app, "local.json"), json.dumps({"state_dir": absolute}))
        shutil.rmtree(absolute)
        self.run_plugin([self.call("agent_state_log", text="x")], plugin=plugin, env={"AGENT_TRACKER_STATE_DIR": ""})
        self.assertTrue(os.path.isdir(os.path.join(absolute, "oc-ses_top")))  # an empty variable counts as unset

    def test_a_session_id_with_other_characters_than_letters_digits_underscore_and_hyphen_is_refused(self):
        """Rules: R-SES-109"""
        ids = ["../evil", "", "a b", "ses_x\n", "a/b", "ses.x", "é"]
        out = self.run_plugin([self.call("agent_state_log", sid, text="x") for sid in ids] +
                              [self.call(tool, "../evil", text="x", ticket="ECHO-1") for tool in
                               ("agent_state_title", "agent_state_summary", "agent_state_record",
                                "agent_state_release_note", "agent_state_done")])["results"]
        self.assertEqual([r["content"] for r in out], ["ignored: bad session id"] * (len(ids) + 5))
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])
        self.assertEqual(self.one("agent_state_log", "ses_ok-1_A", text="x"), "logged")

    def test_a_subagent_session_is_ignored_and_a_failed_lookup_counts_as_top_level(self):
        """Rules: R-SES-112"""
        calls = [self.call(tool, "ses_sub", text="x") for tool in ("agent_state_title", "agent_state_log")]
        calls += [self.call("agent_state_release_note", "ses_sub", ticket="ECHO-1", text="x"),
                  self.call("agent_state_done", "ses_sub"), {"command": "done", "session": "ses_sub"},
                  self.call("agent_state_log", "ses_err", text="still tracked"),
                  self.call("agent_state_log", "ses_top", text="a"), self.call("agent_state_log", "ses_top", text="b")]
        out = self.run_plugin(calls, parents={"ses_sub": "ses_top"}, throws=["ses_err"])
        self.assertEqual([r["content"] for r in out["results"][:4]], ["ignored: subagent sessions are not tracked"] * 4)
        self.assertEqual([r["content"] for r in out["results"][5:]], ["logged"] * 3)
        self.assertFalse(os.path.exists(self.oc_dir("ses_sub")))
        self.assertTrue(os.path.exists(os.path.join(self.oc_dir("ses_err"), "log.jsonl")))
        self.assertEqual(sorted(set(out["lookups"])), ["ses_err", "ses_sub", "ses_top"])
        self.assertEqual(sorted(out["lookups"]), sorted(set(out["lookups"])))  # asked once per session id

    def test_the_subagent_lookup_comes_before_the_id_check(self):
        """Rules: R-SES-110"""
        out = self.run_plugin([self.call("agent_state_log", "../x", text="x"), self.call("agent_state_log", "../y", text="x")],
                              parents={"../x": "ses_top"})
        self.assertEqual([r["content"] for r in out["results"]],
                         ["ignored: subagent sessions are not tracked", "ignored: bad session id"])
        self.assertEqual(out["lookups"], ["../x", "../y"])
        self.assertEqual(os.listdir(self.sb.state), ["config.json"])

    def test_a_call_without_a_usable_session_id_writes_under_the_text_of_whatever_it_got(self):
        """Rules: R-SES-111
        Quirk: R-SES-111"""
        calls = [{"tool": "agent_state_log", "input": {"text": "no id"}},
                 {"tool": "agent_state_log", "session": None, "input": {"text": "null id"}},
                 {"tool": "agent_state_log", "session": 5, "input": {"text": "number id"}},
                 {"command": "done"}]
        out = self.run_plugin(calls)
        self.assertEqual([r and r["content"] for r in out["results"]], ["logged", "logged", "logged", None])
        self.assertEqual(sorted(os.listdir(self.sb.state)), ["config.json", "oc-5", "oc-null", "oc-undefined"])
        self.assertEqual(sorted(os.listdir(self.oc_dir("undefined"))), ["done.json", "log.jsonl"])

    def test_the_folder_is_made_before_the_text_is_checked_except_for_a_release_note(self):
        """Rules: R-SES-113
        Quirk: R-SES-113"""
        out = self.run_plugin([self.call("agent_state_record", "ses_r", text="no frontmatter"),
                               self.call("agent_state_log", "ses_e", text="  "),
                               self.call("agent_state_release_note", "ses_n", ticket="nope", text="x")])["results"]
        self.assertEqual([r["content"].split("\n")[0] for r in out],
                         ["record not saved:", "ignored: empty text", "release note not saved:"])
        self.assertEqual((os.listdir(self.oc_dir("ses_r")), os.listdir(self.oc_dir("ses_e"))), ([], []))
        self.assertFalse(os.path.exists(self.oc_dir("ses_n")))

    def test_the_plugin_creates_the_session_folder_and_agent_state_does_not(self):
        """Rules: R-SES-113"""
        self.assertFalse(os.path.exists(self.oc_dir()))
        self.assertEqual(self.one("agent_state_summary", text="Doing X."), "summary saved")
        self.assertEqual(os.listdir(self.oc_dir()), ["summary.txt"])
        r = self.agent_state("summary", "oc-ses_other", "x")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertFalse(os.path.exists(self.oc_dir("ses_other")))

    def test_a_state_dir_that_cannot_be_written_is_reported_not_thrown(self):
        """Rules: R-SES-114"""
        blocker = os.path.join(self.sb.root, "a-file")
        write_atomic(blocker, "x")
        out = self.run_plugin([self.call(tool, text="x", ticket="ECHO-1") for tool in (
            "agent_state_title", "agent_state_log", "agent_state_record", "agent_state_release_note", "agent_state_done")],
            env={"AGENT_TRACKER_STATE_DIR": blocker})["results"]
        for answer in out:
            self.assertTrue(answer["content"].startswith("could not write tracker state: "), answer)
        self.assertGreater(len(out[0]["content"]), len("could not write tracker state: "))

    # -- what it writes ------------------------------------------------------------------------------------------
    def test_title_summary_and_log_text_is_trimmed_cut_to_500_and_refused_when_empty(self):
        """Rules: R-SES-115"""
        for tool in ("agent_state_title", "agent_state_summary", "agent_state_log"):
            with self.subTest(tool):
                out = self.run_plugin([self.call(tool, text="   \n "), {"tool": tool, "session": "ses_top"},
                                       self.call(tool, text="")])["results"]
                self.assertEqual([r["content"] for r in out], ["ignored: empty text"] * 3)
        self.assertEqual(os.listdir(self.oc_dir()) if os.path.exists(self.oc_dir()) else [], [])
        self.one("agent_state_summary", text="  " + "s" * 600 + "  ")
        self.assertEqual(read_text(os.path.join(self.oc_dir(), "summary.txt")), "s" * 500 + "\n")
        self.one("agent_state_log", text="l" * 700)
        self.assertEqual(json.loads(read_text(os.path.join(self.oc_dir(), "log.jsonl")))["text"], "l" * 500)

    def test_lengths_count_utf16_units_and_whitespace_is_javascripts_unlike_agent_state(self):
        """Rules: R-SES-115, R-SES-116
        Quirk: R-SES-116"""
        smile = "\U0001F600"
        self.one("agent_state_title", text=smile * 300)
        self.assertEqual(read_text(os.path.join(self.oc_dir(), "title.txt")), smile * 40 + "\n")  # 500 units, then 80
        self.one("agent_state_log", text=smile * 300)
        self.assertEqual(json.loads(read_text(os.path.join(self.oc_dir(), "log.jsonl")))["text"], smile * 250)
        self.mk_session("cc-" + SID)
        self.agent_state("title", KEY, smile * 300)
        self.assertEqual(read_text(os.path.join(self.session_dir(), "title.txt")), smile * 80 + "\n")  # code points
        self.one("agent_state_summary", "ses_num", text=5)  # not a string: JavaScript's text for it
        self.assertEqual(read_text(os.path.join(self.oc_dir("ses_num"), "summary.txt")), "5\n")
        self.assertEqual(self.one("agent_state_summary", "ses_num", text=None), "ignored: empty text")
        self.one("agent_state_title", "ses_cut", text="a" + smile * 60)  # the cut splits the 40th emoji
        raw = open(os.path.join(self.oc_dir("ses_cut"), "title.txt"), "rb").read()
        self.assertEqual(raw.decode("utf-8"), "a" + smile * 39 + "\ufffd\n")
        self.one("agent_state_log", "ses_cut", text="a" + smile * 300)
        line = read_text(os.path.join(self.oc_dir("ses_cut"), "log.jsonl"))
        self.assertIn("\\ud83d", line)
        self.assertEqual(json.loads(line)["text"], "a" + smile * 249 + "\ud83d")
        text = "\ufeff\u00a0 x \u0085"
        self.one("agent_state_log", "ses_ws", text=text)
        self.assertEqual(json.loads(read_text(os.path.join(self.oc_dir("ses_ws"), "log.jsonl")))["text"], "x \u0085")
        self.one("agent_state_title", "ses_ws", text="a\u001c\u0085b  c")  # U+001C and U+0085 are not whitespace here
        self.assertEqual(read_text(os.path.join(self.oc_dir("ses_ws"), "title.txt")), "a\u001c\u0085b c\n")
        self.agent_state("log", KEY, text)  # the command strips U+0085 and keeps the U+FEFF
        last = [json.loads(l) for l in read_text(os.path.join(self.session_dir(), "log.jsonl")).splitlines()][-1]
        self.assertEqual(last["text"], "\ufeff\u00a0 x")

    def test_a_title_is_flattened_cut_to_80_characters_and_stored_with_a_newline(self):
        """Rules: R-SES-116"""
        self.assertEqual(self.one("agent_state_title", text=" Real\n  task\t "), "title saved")
        self.assertEqual(read_text(os.path.join(self.oc_dir(), "title.txt")), "Real task\n")
        self.one("agent_state_title", text="y" * 200)
        self.assertEqual(read_text(os.path.join(self.oc_dir(), "title.txt")), "y" * 80 + "\n")
        self.one("agent_state_title", text="x" * 79 + "   tail")  # the cut can end in a space: trimmed again
        self.assertEqual(read_text(os.path.join(self.oc_dir(), "title.txt")), "x" * 79 + "\n")

    def test_a_summary_keeps_its_inner_whitespace_and_replaces_the_last_one(self):
        """Rules: R-SES-117"""
        self.one("agent_state_summary", text="First.")
        self.assertEqual(self.one("agent_state_summary", text="  Doing\n  X for ECHO-123.  "), "summary saved")
        self.assertEqual(read_text(os.path.join(self.oc_dir(), "summary.txt")), "Doing\n  X for ECHO-123.\n")

    def test_a_log_call_appends_one_compact_line_stamped_with_the_real_utc_time(self):
        """Rules: R-SES-118, R-SES-119"""
        before = time.time()
        self.assertEqual(self.one("agent_state_log", text='Fixed "the" \u00e9 loader.'), "logged")
        self.assertEqual(self.one("agent_state_log", text="Second."), "logged")
        lines = read_text(os.path.join(self.oc_dir(), "log.jsonl")).splitlines(keepends=True)
        self.assertEqual(len(lines), 2)
        match = re.fullmatch(r'\{"ts":"(%s)","text":"Fixed \\"the\\" \u00e9 loader\."\}\n' % ISO_MS, lines[0])
        self.assertIsNotNone(match, lines[0])
        self.assertTrue(before - 1 <= instant(match.group(1)) <= time.time() + 1)  # not the test clock (2026-03-03)
        self.assertRegex(lines[1], r'^\{"ts":"%s","text":"Second\."\}\n$' % ISO_MS)

    def test_a_stamp_with_a_trailing_z_is_read_by_the_work_log_only_on_pythons_that_accept_it(self):
        """Rules: R-SES-118"""
        self.run_plugin([self.call("agent_state_title", "ses_z", text="A task"),
                         self.call("agent_state_log", "ses_z", text="Did the plugin thing.")])
        listing = {"data": [{"id": "ses_z", "title": "x", "location": {"directory": "/work/a"},
                             "time": {"created": int((self.sb.now - 150) * 1000), "updated": int((self.sb.now - 100) * 1000)}}],
                   "cursor": {"next": None}}
        rules = [{"contains": ["/api/session/active"], "stdout": json.dumps({"data": {}}), "stderr": "", "code": 0},
                 {"contains": ["/api/session?parentID=null"], "stdout": json.dumps(listing), "stderr": "", "code": 0}]
        write_atomic(os.path.join(self.sb.test, "fakes", "opencode.json"), json.dumps(rules))
        self.sb.start_tracker()
        size = os.path.getsize(os.path.join(self.oc_dir("ses_z"), "log.jsonl"))
        tracker_json = os.path.join(self.oc_dir("ses_z"), "tracker.json")
        self.eventually(lambda: read_json(tracker_json, {}).get("log_offset") == size)  # the line is consumed
        entries = lambda: [read_text(os.path.join(self.sb.worklog, n)) for n in os.listdir(self.sb.worklog)
                           if n.endswith(".md")]
        if sys.version_info >= (3, 11):
            self.eventually(lambda: any("Did the plugin thing." in text for text in entries()))
        else:
            self.sb.wait_polls(2)
            self.assertFalse(any("Did the plugin thing." in text for text in entries()), entries())

    def test_record_reasons_are_the_commands_reasons_and_a_good_record_is_saved_normalised(self):
        """Rules: R-SES-120"""
        cases = RECORD_CASES + LENGTH_CASES
        out = self.run_plugin([self.call("agent_state_record", "ses_r%d" % i, text=text)
                               for i, (_, text, _) in enumerate(cases)])["results"]
        for i, ((label, text, reasons), answer) in enumerate(zip(cases, out)):
            with self.subTest(label):
                path = os.path.join(self.oc_dir("ses_r%d" % i), "record.md")
                if reasons:
                    self.assertEqual(answer["content"], "record not saved:\n- " + "\n- ".join(reasons))
                    self.assertFalse(os.path.exists(path))
                else:
                    self.assertEqual(answer["content"], "record saved")
                    self.assertEqual(read_text(path), text.replace("\r\n", "\n").strip() + "\n")
        self.assertEqual(self.one("agent_state_record", "ses_missing"), "record not saved:\n- " + MISSING_FM)

    def test_release_note_reasons_are_the_commands_reasons_and_notes_replace_by_ticket(self):
        """Rules: R-SES-121"""
        out = self.run_plugin([self.call("agent_state_release_note", "ses_n%d" % i, ticket=ticket, text=text)
                               for i, (ticket, text, _) in enumerate(NOTE_CASES)])["results"]
        for i, ((ticket, text, reasons), answer) in enumerate(zip(NOTE_CASES, out)):
            with self.subTest(ticket=ticket, text=text[:30]):
                if reasons:
                    self.assertEqual(answer["content"], "release note not saved:\n- " + "\n- ".join(reasons))
                    self.assertFalse(os.path.exists(os.path.join(self.oc_dir("ses_n%d" % i), "release-notes.json")))
                else:
                    self.assertEqual(answer["content"], "release note saved for %s" % ticket.strip())
        self.assertEqual(self.one("agent_state_release_note", "ses_missing", ticket="ECHO-1"),
                         "release note not saved:\n- the note is empty")
        out = self.run_plugin([self.call("agent_state_release_note", ticket=" ECHO-123 ", text="  Widgets now retry once. "),
                               self.call("agent_state_release_note", ticket="ECHO-124", text="Other work \u00e9."),
                               self.call("agent_state_release_note", ticket="ECHO-123", text="Widgets retry twice.")])
        path = os.path.join(self.oc_dir(), "release-notes.json")
        raw = read_text(path)
        notes = json.loads(raw)
        self.assertEqual(list(notes), ["ECHO-123", "ECHO-124"])
        self.assertEqual(list(notes["ECHO-123"]), ["text", "written_at", "epoch"])
        self.assertEqual((notes["ECHO-123"]["text"], notes["ECHO-124"]["text"]), ("Widgets retry twice.", "Other work \u00e9."))
        self.assertEqual(raw, json.dumps(notes, indent=2, ensure_ascii=False) + "\n")
        self.assertRegex(notes["ECHO-123"]["written_at"], "^%s$" % ISO_MS)
        self.assertAlmostEqual(notes["ECHO-123"]["epoch"], instant(notes["ECHO-123"]["written_at"]), delta=0.002)
        self.assertAlmostEqual(notes["ECHO-123"]["epoch"], time.time(), delta=120)
        write_atomic(path, "[not an object")
        self.one("agent_state_release_note", ticket="ECHO-125", text="Fresh.")
        self.assertEqual(list(read_json(path, {})), ["ECHO-125"])

    def test_done_writes_one_compact_line_from_the_tool_and_from_the_command(self):
        """Rules: R-SES-122"""
        out = self.run_plugin([self.call("agent_state_done", text="ignored", ticket="x")])
        self.assertEqual(out["results"][0]["content"], "marked done")
        raw = read_text(os.path.join(self.oc_dir(), "done.json"))
        match = re.fullmatch(r'\{"ts":"(%s)","epoch":([0-9.]+),"by":"agent"\}\n' % ISO_MS, raw)
        self.assertIsNotNone(match, raw)
        self.assertAlmostEqual(float(match.group(2)), instant(match.group(1)), delta=0.002)
        self.assertAlmostEqual(float(match.group(2)), time.time(), delta=120)
        out = self.run_plugin([{"command": "done", "session": "ses_cmd"}])
        self.assertIsNone(out["results"][0])
        self.assertRegex(read_text(os.path.join(self.oc_dir("ses_cmd"), "done.json")),
                         r'^\{"ts":"%s","epoch":[0-9.]+,"by":"agent"\}\n$' % ISO_MS)

    def test_files_are_replaced_whole_leaving_no_temporary_file_and_get_the_modes_of_the_umask(self):
        """Rules: R-SES-123, R-SES-124"""
        calls = [self.call("agent_state_title", text="A task"), self.call("agent_state_summary", text="Doing X."),
                 self.call("agent_state_log", text="Did it."), self.call("agent_state_record", text=RECORD),
                 self.call("agent_state_release_note", ticket="ECHO-123", text="Widgets retry."),
                 self.call("agent_state_done")]
        self.run_plugin(calls * 2, umask=0)
        self.assertEqual(sorted(os.listdir(self.oc_dir())), ["done.json", "log.jsonl", "record.md", "release-notes.json",
                                                             "summary.txt", "title.txt"])
        self.assertEqual(stat.S_IMODE(os.stat(self.oc_dir()).st_mode), 0o777)  # folders: 0777 filtered by the umask
        for name in ("title.txt", "summary.txt", "record.md", "release-notes.json", "done.json"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.oc_dir(), name)).st_mode), 0o644, name)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.oc_dir(), "log.jsonl")).st_mode), 0o666)
        self.assertEqual(len(read_text(os.path.join(self.oc_dir(), "log.jsonl")).splitlines()), 2)
        shutil.rmtree(self.oc_dir())
        self.run_plugin(calls, umask=0o077)  # the umask filters both modes
        for name in os.listdir(self.oc_dir()):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.oc_dir(), name)).st_mode), 0o600, name)
        self.assertEqual(stat.S_IMODE(os.stat(self.oc_dir()).st_mode), 0o700)
        shutil.rmtree(self.oc_dir())
        self.run_plugin(calls[:1], umask=0o022)
        self.assertEqual(stat.S_IMODE(os.stat(self.oc_dir()).st_mode), 0o755)


class Skill(InputsCase):
    def test_the_skill_names_every_tool_and_limit_and_carries_its_how_to_report_rows(self):
        """Rules: R-SES-125"""
        text = read_text(os.path.join(IMPL, "skill", "agent-state", "SKILL.md.in"))
        self.assertTrue(text.startswith(SKILL_FRONT), text[:200])
        self.assertIn("@AGENT_STATE@", text)
        for row in SKILL_ROWS:
            self.assertIn(row + "\n", text)
        for name in ("agent_state_title", "agent_state_summary", "agent_state_log", "agent_state_record",
                     "agent_state_release_note", "agent_state_done", "/done"):
            self.assertIn(name, text)
        for limit in ("At most 80 characters", "\u2264 40 words", "\u2264 450 words", "\u2264 120 words",
                      "under about 25 words", "Top-level sessions only", "Agent-tracker key"):
            self.assertIn(limit, text)


if __name__ == "__main__":
    unittest.main()


