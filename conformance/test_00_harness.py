"""Proves the harness drives the implementation: it starts, counts polls, takes the fake clock, and its tools are fakes."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from harness import IMPL, TrackerCase

CHECKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_traceability.py")
RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run.py")

SID = "0b9c1f3e-1111-2222-3333-444455556666"


class Harness(TrackerCase):
    def test_tracker_starts_answers_health_and_stops_cleanly(self):
        self.sb.start_tracker()
        health = self.sb.get_json("/api/health")
        self.assertTrue(health["ok"])
        self.assertEqual(health["state_dir"], self.sb.state)
        self.assertEqual(self.sb.stop_tracker(), 0)

    def test_polls_are_counted(self):
        self.sb.start_tracker()
        before = self.sb.polls()
        self.sb.wait_polls(2)
        self.assertGreaterEqual(self.sb.polls(), before + 2)

    def test_agent_state_takes_the_fake_clock(self):
        os.makedirs(os.path.join(self.sb.state, "cc-" + SID))  # agent-state only writes for a session the tracker knows
        r = self.sb.run("bin/agent-state", "log", "cc-" + SID, "Did a thing.")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.sb.state, "cc-" + SID, "log.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["ts"], "2026-03-03T10:00:00+00:00")

    def test_hook_runs_as_the_session_procs_child(self):
        s = self.sb.session_proc()
        out = s.hook({"session_id": SID, "hook_event_name": "SessionStart", "source": "startup", "cwd": self.sb.root})
        self.assertIn("cc-" + SID, out)
        with open(os.path.join(self.sb.state, "cc-" + SID, "facts.json")) as f:
            facts = json.load(f)
        self.assertEqual(facts["pid"], s.pid)
        self.assertEqual(facts["updated"], self.sb.now)

    def test_fakes_record_and_answer(self):
        self.sb.answer("gh", ["auth", "status"], stdout="ok\n")
        r = subprocess.run(["gh", "auth", "status"], env=self.sb.env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, "ok\n"))
        self.assertEqual(self.sb.calls("gh")[0]["argv"], ["auth", "status"])

    def test_reset_helpers_forget_recorded_calls_and_taught_answers(self):
        self.sb.answer("gh", ["a"], stdout="first\n")
        subprocess.run(["gh", "a"], env=self.sb.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(len(self.sb.calls("gh")), 1)
        self.sb.reset_calls("gh", "acli")  # a tool that was never called is fine
        self.assertEqual(self.sb.calls("gh"), [])
        self.sb.reset_answers("gh")
        self.sb.reset_answers("gh")
        self.sb.answer("gh", ["a"], stdout="second\n")
        r = subprocess.run(["gh", "a"], env=self.sb.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(r.stdout, "second\n")
        self.assertEqual(len(self.sb.calls("gh")), 1)

    def test_a_fake_rule_with_a_delay_waits_that_long_before_answering(self):
        self.sb.answer("gh", ["slow"], stdout="late\n", delay=1.5)
        self.sb.answer("gh", ["quick"], stdout="now\n")
        timings = {}
        for arg in ("quick", "slow"):
            start = time.monotonic()
            r = subprocess.run(["gh", arg], env=self.sb.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            timings[arg] = (time.monotonic() - start, r.stdout)
        self.assertEqual((timings["quick"][1], timings["slow"][1]), ("now\n", "late\n"))
        self.assertGreaterEqual(timings["slow"][0], 1.4)
        self.assertLess(timings["quick"][0], timings["slow"][0])

    def test_a_fake_rule_with_times_answers_only_that_many_calls_and_calls_record_their_directory(self):
        self.sb.answer("gh", ["x"], stdout="first\n", times=2)
        self.sb.answer("gh", ["x"], stdout="later\n")
        got = []
        for _ in range(4):
            r = subprocess.run(["gh", "x"], env=self.sb.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               cwd=self.sb.root)
            got.append(r.stdout)
        self.assertEqual(got, ["first\n", "first\n", "later\n", "later\n"])
        self.assertEqual(self.sb.calls("gh")[0]["cwd"], os.path.realpath(self.sb.root))
        self.sb.reset_answers("gh")
        self.sb.answer("gh", ["x"], stdout="again\n", times=1)
        r = subprocess.run(["gh", "x"], env=self.sb.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(r.stdout, "again\n")  # reset_answers also reset the count

    def test_a_fake_ps_field_with_a_delay_waits_before_printing_only_that_field(self):
        self.sb.ps(4242, lstart="Tue Mar  3 09:00:00 2026", etime="01:00", delay={"etime": 1.5})
        timings = {}
        for field in ("lstart", "etime"):
            start = time.monotonic()
            r = subprocess.run(["ps", "-o", field + "=", "-p", "4242"], env=self.sb.env, capture_output=True, text=True)
            timings[field] = (time.monotonic() - start, r.stdout)
        self.assertEqual((timings["lstart"][1], timings["etime"][1]), ("Tue Mar  3 09:00:00 2026\n", "01:00\n"))
        self.assertGreaterEqual(timings["etime"][0], 1.4)
        self.assertLess(timings["lstart"][0], timings["etime"][0])

    def test_fake_records_piped_stdin_in_full_even_when_it_arrives_in_chunks(self):
        p = subprocess.Popen(["claude", "-p"], env=self.sb.env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        p.stdin.write("first \u00e9 part, ".encode("utf-8"))
        p.stdin.flush()
        time.sleep(0.5)
        p.stdin.write(b"second part")
        p.stdin.close()
        p.wait(10)
        self.assertEqual(self.sb.calls("claude")[0]["stdin"], "first \u00e9 part, second part")
        big = "x" * 300000
        subprocess.run(["claude", "-p"], env=self.sb.env, input=big, capture_output=True, text=True)
        self.assertEqual(self.sb.calls("claude")[1]["stdin"], big)

    def test_fake_does_not_hang_on_a_stdin_pipe_that_never_closes(self):
        p = subprocess.Popen(["gh", "auth", "status"], env=self.sb.env, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            start = time.monotonic()
            p.wait(10)
            self.assertLess(time.monotonic() - start, 6)
        finally:
            p.stdin.close()
            if p.poll() is None:
                p.kill()
                p.wait(5)
        calls = self.sb.calls("gh")
        self.assertEqual((len(calls), calls[0]["argv"], calls[0]["stdin"]), (1, ["auth", "status"], ""))

    def test_impl_is_a_tracker_checkout(self):
        for rel in ("tracker.py", "bin/cc-hook", "bin/agent-state", "install.sh"):
            self.assertTrue(os.path.exists(os.path.join(IMPL, rel)), rel)


class Runner(unittest.TestCase):
    """run.py against a throwaway test directory: it runs every test, in batches, and fails when any does."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="at-run-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def add(self, name, body):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write("import unittest\n\n\n" + body)

    def run_runner(self, *args):
        r = subprocess.run([sys.executable, RUNNER, "--start-dir", self.dir] + list(args), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_a_passing_suite_exits_zero_and_counts_every_test_across_batches(self):
        self.add("test_a.py", "class A(unittest.TestCase):\n    def test_1(self): pass\n    def test_2(self): pass\n"
                              "    def test_3(self): pass\n\n\nclass B(unittest.TestCase):\n    def test_1(self): pass\n")
        code, out, err = self.run_runner("-j", "2", "--batch", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("OK: 4 of 4 tests ran in 3 batches on 2 workers", out)

    def test_a_failing_test_prints_its_output_and_exits_non_zero(self):
        self.add("test_a.py", "class A(unittest.TestCase):\n    def test_ok(self): pass\n")
        self.add("test_b.py", "class B(unittest.TestCase):\n    def test_bad(self): self.fail('boom marker')\n")
        code, out, err = self.run_runner()
        self.assertEqual(code, 1)
        self.assertIn("boom marker", out)
        self.assertIn("FAILED: 2 of 2 tests ran", out)

    def test_the_pattern_picks_files_and_a_pattern_matching_nothing_fails(self):
        self.add("test_01_a.py", "class A(unittest.TestCase):\n    def test_ok(self): pass\n")
        self.add("test_02_b.py", "class B(unittest.TestCase):\n    def test_bad(self): self.fail('not run')\n")
        code, out, _ = self.run_runner("-p", "test_01_*.py")
        self.assertEqual(code, 0)
        self.assertIn("OK: 1 of 1 tests ran", out)
        self.assertEqual(self.run_runner("-p", "test_09_*.py")[0], 1)

    def test_a_test_file_that_cannot_be_imported_fails_the_run(self):
        self.add("test_a.py", "import no_such_module_anywhere\n")
        code, out, err = self.run_runner()
        self.assertNotEqual(code, 0)


class Checker(unittest.TestCase):
    """check_traceability.py against a throwaway spec/ + conformance/ layout, so its failure paths run too."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="at-trace-")
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "conformance"))
        os.makedirs(os.path.join(self.root, "spec"))
        shutil.copy(CHECKER, os.path.join(self.root, "conformance", "check_traceability.py"))

    def layout(self, spec, test, name="test_01_x.py"):
        with open(os.path.join(self.root, "spec", "01-x.md"), "w") as f:
            f.write(spec)
        if test is not None:
            with open(os.path.join(self.root, "conformance", name), "w") as f:
                f.write(test)

    def check(self, *args):
        r = subprocess.run([sys.executable, os.path.join(self.root, "conformance", "check_traceability.py")] + list(args),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=self.root)
        return r.returncode, r.stdout, r.stderr

    @staticmethod
    def make_test_file(*rule_lines):
        body = "".join('    def test_%d(self):\n        """Doc.\n\n        %s\n        """\n' % (i, line)
                       for i, line in enumerate(rule_lines))
        return "import unittest\n\n\nclass T(unittest.TestCase):\n" + body

    def test_valid_rule_and_test_pair_passes_and_matrix_lists_it(self):
        self.layout("- **R-STO-01** A.\n- **R-SES-02** (untestable: manual) B. Manual check: look.\n",
                    self.make_test_file("Rules: R-STO-01"))
        code, out, err = self.check("--matrix")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("R-STO-01\ttest_01_x.T.test_0", out)
        self.assertIn("R-SES-02\tuntestable", out)
        self.assertIn("2 rules (1 untestable), 1 tests", out)

    def test_a_quirk_line_naming_a_quirk_rule_is_listed_and_any_other_fails(self):
        spec = "- **R-STO-01** Quirk. Odd.\n- **R-STO-02** Plain.\n"
        self.layout(spec, self.make_test_file("Rules: R-STO-01\n        Quirk: R-STO-01", "Rules: R-STO-02"))
        code, out, err = self.check()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("quirk R-STO-01 pinned by test_01_x.T.test_0", out)
        self.assertIn("1 quirk-tagged rules, 1 pinned", out)
        for line, message in (("Rules: R-STO-02\n        Quirk: R-STO-02", "does not tag Quirk"),
                              ("Rules: R-STO-02\n        Quirk: R-STO-09", "unknown rule R-STO-09"),
                              ("Rules: R-STO-02\n        Quirk: R-STO-01", "does not name")):
            self.layout(spec, self.make_test_file("Rules: R-STO-01", line))
            code, out, err = self.check()
            self.assertEqual(code, 1, line)
            self.assertIn(message, err)

    def test_testable_rule_with_no_test_fails(self):
        self.layout("- **R-STO-01** A.\n- **R-STO-02** B.\n", self.make_test_file("Rules: R-STO-01"))
        code, out, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("testable rule has no test: R-STO-02", err)

    def test_unknown_area_is_not_a_rule_and_a_test_naming_it_is_reported(self):
        self.layout("- **R-STOR-01** A.\n- **R-STO-01** B.\n", self.make_test_file("Rules: R-STO-01, R-STOR-01"))
        code, out, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("names unknown rule R-STOR-01", err)
        self.assertIn("1 rules (0 untestable)", out)

    def test_test_naming_an_untestable_rule_fails(self):
        self.layout("- **R-STO-01** (untestable: manual) A. Manual check: look.\n", self.make_test_file("Rules: R-STO-01"))
        code, out, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("rule marked untestable but a test names it: R-STO-01", err)

    def test_duplicate_rule_ids_fail(self):
        self.layout("- **R-STO-01** A.\n- **R-STO-01** B.\n", self.make_test_file("Rules: R-STO-01"))
        code, out, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("duplicate rule id: R-STO-01", err)

    def test_test_without_a_rules_line_or_naming_no_rule_fails(self):
        self.layout("- **R-STO-01** A.\n", self.make_test_file("Rules: R-STO-01", "Something else", "Rules: none"))
        code, out, err = self.check()
        self.assertEqual(code, 1)
        self.assertNotIn("test_0\n", err)
        self.assertIn("test_01_x.T.test_1", err)
        self.assertIn("test_01_x.T.test_2", err)

    def test_harness_proof_file_is_not_checked_for_rules(self):
        self.layout("- **R-STO-01** A.\n", self.make_test_file("Rules: R-STO-01"))
        with open(os.path.join(self.root, "conformance", "test_00_harness.py"), "w") as f:
            f.write(self.make_test_file("No rules here"))
        code, out, err = self.check()
        self.assertEqual((code, err), (0, ""))


class StubBackground(unittest.TestCase):
    def stub(self):
        from harness.dashboard_stub import StubTracker
        stub = StubTracker(b"<html></html>")
        self.addCleanup(stub.close)
        return stub

    def test_background_is_404_until_one_is_set(self):
        import urllib.error
        import urllib.request
        stub = self.stub()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(stub.url + "background")
        self.assertEqual(caught.exception.code, 404)

    def test_a_set_background_is_served_with_its_type(self):
        import urllib.request
        stub = self.stub()
        stub.set_background(b"\x89PNG fake", "image/png")
        with urllib.request.urlopen(stub.url + "background") as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.read(), b"\x89PNG fake")
            self.assertEqual(r.headers["Content-Type"], "image/png")


class ReadmeSnapshot(unittest.TestCase):
    def setUp(self):
        from harness.readme_fixture import readme_snapshot
        self.s = readme_snapshot()

    def test_sessions_by_section(self):
        counts = {}
        for r in self.s["sessions"]:
            counts[r["section"]] = counts.get(r["section"], 0) + 1
        self.assertEqual(counts, {"high": 2, "medium": 4, "low": 1, "cleanup": 1, "parked": 1})

    def test_medium_mixes_waiting_and_running(self):
        medium = [r for r in self.s["sessions"] if r["section"] == "medium"]
        self.assertTrue(any(r["state"] == "waiting" for r in medium))
        self.assertTrue(any(r["state"] != "waiting" for r in medium))
        self.assertTrue(any(r["harness"] == "oc" for r in self.s["sessions"]))

    def test_one_banner_for_new_comments(self):
        self.assertEqual(len(self.s["banner"]), 1)
        banner = self.s["banner"][0]
        self.assertEqual(banner["kind"], "comments")
        for pr in self.s["prs"]:
            if pr["key"] == banner["key"]:
                self.assertTrue(pr["alerting"])
                self.assertEqual(pr["new_comments"], banner["count"])
            else:
                self.assertFalse(pr["alerting"])

    def test_pr_groups(self):
        groups = {pr["group"] for pr in self.s["prs"]}
        self.assertTrue({"approved", "changes", "ci_failed", "awaiting", "draft"} <= groups)

    def test_cards_briefing_and_recap_are_filled(self):
        self.assertTrue(self.s["briefing"]["enabled"] and self.s["briefing"]["lines"])
        self.assertTrue(self.s["standup"]["enabled"] and self.s["standup"]["lines"])
        self.assertTrue(self.s["release_notes"])
        first = self.s["release_notes"][0]
        self.assertTrue(first["loaded"] and first["tickets"])

    def test_only_invented_names(self):
        text = json.dumps(self.s).lower()
        for word in ("testorg", "widget", "gadget", "echo-", "octocat"):
            self.assertNotIn(word, text)
        self.assertIn("carrotsandkale/", text)


class ReadmeScreenshotArgs(unittest.TestCase):
    def setUp(self):
        import make_readme_screenshots as mrs
        self.mrs = mrs

    def test_background_type_by_extension(self):
        for name, kind in (("a.png", "image/png"), ("a.jpg", "image/jpeg"), ("a.JPEG", "image/jpeg"),
                           ("a.webp", "image/webp"), ("PAL.GIF", "image/gif")):
            self.assertEqual(self.mrs.background_type(name), kind)

    def test_unsupported_extension_stops(self):
        with self.assertRaises(SystemExit) as caught:
            self.mrs.background_type("x.bmp")
        self.assertIn("x.bmp", str(caught.exception))

    def test_missing_or_folder_background_stops_before_chrome(self):
        from unittest import mock
        folder = os.path.join(tempfile.mkdtemp(), "pal.png")
        os.mkdir(folder)
        self.addCleanup(shutil.rmtree, os.path.dirname(folder), True)
        for path in ("/nonexistent/pal.png", folder):
            with mock.patch.object(self.mrs, "chrome_path", side_effect=AssertionError("Chrome was looked for")):
                with self.assertRaises(SystemExit) as caught:
                    self.mrs.main(["prog", path])
            self.assertIn(path, str(caught.exception))

    def test_no_arguments_prints_usage(self):
        with self.assertRaises(SystemExit) as caught:
            self.mrs.main(["prog"])
        self.assertTrue(str(caught.exception).startswith("usage:"))


class ReadmeCrop(unittest.TestCase):
    def test_crop_ends_below_low_and_cuts_no_text_in_either_column(self):
        from harness.browser import Browser, chrome_path, SKIP_BROWSER
        from harness.dashboard_fixture import NOW
        from harness.dashboard_stub import StubTracker
        from harness.readme_fixture import readme_snapshot
        import make_readme_screenshots as mrs
        if SKIP_BROWSER or chrome_path() is None:
            self.skipTest("no Chrome")
        from harness import Sandbox
        sb = Sandbox()
        self.addCleanup(sb.close)
        sb.write_config({})
        sb.start_tracker(wait_poll=False)
        stub = StubTracker(sb.get("/")[1])
        self.addCleanup(stub.close)
        stub.set_state(readme_snapshot())
        b = Browser(1500, 1000, True)
        self.addCleanup(b.close)
        b.fake_date(NOW)
        b.goto(stub.url)
        mrs.whole_page(b, 1500)
        bottom = mrs.crop_bottom(b)
        low = b.js("Math.ceil(document.querySelector('section.low').getBoundingClientRect().bottom + scrollY)")
        self.assertGreaterEqual(bottom, low + mrs.CROP_GAP)
        cut = b.js("""((y) => [...document.querySelectorAll('body *')].filter(e => {
          const r = e.getBoundingClientRect();
          const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
          return (own || e.matches('input, select, button')) && r.height > 0 && r.top + scrollY < y && r.bottom + scrollY > y;
        }).map(e => e.textContent.trim().slice(0, 40)))(%d)""" % bottom)
        self.assertEqual(cut, [])


class ReadmeCallouts(unittest.TestCase):
    """The labels drawn on the README pictures, placed on the live page and checked in Chrome."""

    @classmethod
    def setUpClass(cls):
        from harness import Sandbox
        from harness.browser import SKIP_BROWSER, Browser, chrome_path
        from harness.dashboard_fixture import NOW
        from harness.dashboard_stub import StubTracker
        from harness.readme_fixture import readme_snapshot
        if SKIP_BROWSER or chrome_path() is None:
            raise unittest.SkipTest("no Chrome")
        import make_readme_screenshots as mrs
        from harness import callouts
        cls.mrs, cls.callouts = mrs, callouts
        sb = Sandbox()
        cls.addClassCleanup(sb.close)
        sb.write_config({})
        sb.start_tracker(wait_poll=False)
        cls.stub = StubTracker(sb.get("/")[1])
        cls.addClassCleanup(cls.stub.close)
        cls.stub.set_state(readme_snapshot())
        cls.b = Browser(1500, 1000, True)
        cls.addClassCleanup(cls.b.close)
        cls.b.fake_date(NOW)

    def setUp(self):
        self.b.goto(self.stub.url)
        self.height = self.mrs.whole_page(self.b, 1500)

    def boxes(self, selector):
        return self.b.js("""[...document.querySelectorAll(%s)].map(e => { const r = e.getBoundingClientRect();
          return [e.textContent, r.left, r.top, r.right, r.bottom]; })""" % json.dumps(selector))

    def assert_apart_and_inside(self, boxes, width, height):
        for i, (name, left, top, right, bottom) in enumerate(boxes):
            self.assertTrue(left >= 0 and top >= 0 and right <= width and bottom <= height, name + " leaves the picture")
            for other, l2, t2, r2, b2 in boxes[i + 1:]:
                self.assertFalse(left < r2 and l2 < right and top < b2 and t2 < bottom, name + " overlaps " + other)

    def test_each_arrow_ends_at_its_target_and_crosses_no_text_or_control(self):
        placed = self.callouts.measure(self.b)
        self.assertEqual(len(placed["details"]), len(self.callouts.DETAILS))
        texts = self.b.js("""(() => { const out = [], w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          while (w.nextNode()) { if (!w.currentNode.textContent.trim() || w.currentNode.parentElement.closest('select, script, style')) continue;
            const g = document.createRange(); g.selectNodeContents(w.currentNode);
            for (const r of g.getClientRects()) if (r.width) out.push([w.currentNode.textContent, r.left, r.top, r.right, r.bottom]); }
          for (const e of document.querySelectorAll('select, input, button')) { const r = e.getBoundingClientRect();
            out.push([e.tagName, r.left, r.top, r.right, r.bottom]); }
          return out; })()""")
        self.assertGreater(len(texts), 100)
        for detail, (zone, label, selector, text, way) in zip(placed["details"], self.callouts.DETAILS):
            (x, y), step = detail["path"][-1], {"left": (8, 0), "right": (-8, 0), "above": (0, 8)}[way]
            hit = self.b.js("(e => !!e.closest(%s))(document.elementFromPoint(%f, %f))"
                            % (json.dumps(selector), x + step[0], y + step[1]))
            self.assertTrue(hit, label + " does not end at its target")
            edge = 0 if way != "right" else 1500
            path = [(edge, detail["path"][0][1])] + [tuple(p) for p in detail["path"]]
            for (x1, y1), (x2, y2) in zip(path, path[1:]):
                for words, left, top, right, bottom in texts:
                    self.assertFalse(min(x1, x2) < right and left < max(x1, x2) and min(y1, y2) < bottom and
                                     top < max(y1, y2) + 0.1, "%s: its arrow crosses %r" % (label, words))

    def test_full_view_labels_stay_apart_and_inside(self):
        placed = self.callouts.measure(self.b)
        width, height = self.callouts.show(self.b, self.callouts.full_page(self.b.screenshot(), placed, 1500, self.height))
        zones, details = self.boxes(".tab"), self.boxes(".detail")
        self.assertEqual((len(zones), len(details)), (len(self.callouts.ZONES), len(self.callouts.DETAILS)))
        self.assert_apart_and_inside(zones + details, width, height)
        slopes = self.b.js("[...document.querySelectorAll('polyline.edge')].map(e => Math.abs(e.points[0].y - e.points[1].y))")
        for (zone, label, *_), slope in zip(self.callouts.DETAILS, slopes):
            self.assertLess(slope, 12, label + " was pushed away from its arrow")

    def test_preview_labels_the_zones_above_the_cut_only(self):
        bottom = self.mrs.crop_bottom(self.b)
        self.b.resize(1500, bottom)
        placed = self.callouts.measure(self.b)
        width, height = self.callouts.show(self.b, self.callouts.preview_page(self.b.screenshot(), placed, 1500, bottom))
        self.assertEqual((width, height), (1500, bottom))
        labels = self.boxes(".plate")
        self.assertEqual(self.b.js("[...document.querySelectorAll('.plate b')].map(e => e.textContent)"),
                         ["PR news", "Every agent session, in your priority order", "Forgotten sessions", "Your open PRs",
                          "Release cards"])
        self.assert_apart_and_inside(labels, width, height)

    def test_a_target_that_is_gone_stops_with_its_name(self):
        self.b.js("document.querySelectorAll('section.release').forEach(e => e.remove())")
        with self.assertRaises(SystemExit) as caught:
            self.callouts.measure(self.b)
        self.assertIn("Release cards", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
