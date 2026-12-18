"""Stage 5 conformance: the pull-request watcher: the `gh` call, reading its answer, groups, alerts, the CI wait, Dismiss.

Drives only entry points (tracker.py) and HTTP, moves the fake clock, and reads what comes out: the `gh` and `osascript`
call records, the dashboard snapshot (`prs`, `banner`, `pr_health`), the PR folders and `tracker.log`. The `gh` fake answers
with generic GraphQL replies the test teaches it. Rules are in spec/05-pr-watcher.md; each test names the rules it checks on
a `Rules:` line.
"""
import calendar
import http.client
import json
import os
import re
import time
import unittest
from datetime import datetime, timezone

from harness import DEFAULT_NOW, TrackerCase
from harness.sandbox import read_json, write_atomic

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(os.path.dirname(HERE), "spec", "05-pr-watcher.md")
REPO = "testorg/widgets"
ME = "octocat"
KEY = "pr-testorg-widgets-12"
OSA_SOUND = ["-e", "on run argv", "-e",
             "display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)",
             "-e", "end run", "--"]
QUERY = ('query($cursor:String){ viewer{login} search(query:"is:pr is:open author:@me", type:ISSUE, first:100, '
         'after:$cursor){ issueCount pageInfo{hasNextPage endCursor} nodes{ ... on PullRequest { id number title url '
         'isDraft updatedAt reviewDecision repository{nameWithOwner} comments(last:20){totalCount nodes{createdAt '
         'author{login __typename}}} reviews(last:20){totalCount nodes{state submittedAt bodyText author{login '
         '__typename} comments{totalCount}}} commits(last:1){nodes{commit{oid statusCheckRollup{state}}}} } } } }')
HOUR = 3600.0


def utc(y, m, d, hh=0, mm=0):
    return float(calendar.timegm((y, m, d, hh, mm, 0)))


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def pr_key(number=12, repo=REPO):
    return "pr-%s-%d" % (repo.replace("/", "-"), number)


def spec_json(heading):
    """The first ```json block under `heading` in the spec, parsed."""
    text = read_text(SPEC)
    m = re.search(r"^### " + re.escape(heading) + r"\n.*?\n```json\n(.*?)\n```\n", text, re.S | re.M)
    if not m:
        raise AssertionError("%s has no json block under the heading '### %s'" % (SPEC, heading))
    return json.loads(m.group(1))


def spec_query():
    text = read_text(SPEC)
    m = re.search(r"^### The query\n.*?\n```\n(.*?)\n```\n", text, re.S | re.M)
    if not m:
        raise AssertionError("%s has no block under the heading '### The query'" % SPEC)
    return m.group(1)


def who(login, typename="User"):
    return {"login": login, "__typename": typename}


def conv(at, login="ada", typename="User"):
    """One conversation comment made at epoch `at`."""
    return {"createdAt": iso(at), "author": who(login, typename)}


def rev(at, login="ada", state="COMMENTED", body="", inline=0, typename="User"):
    """One review submitted at epoch `at` (None: a pending review nobody can see yet)."""
    return {"state": state, "submittedAt": iso(at) if at is not None else None, "bodyText": body,
            "author": who(login, typename) if login is not None else None, "comments": {"totalCount": inline}}


def pr(number=12, repo=REPO, title=None, draft=False, decision="REVIEW_REQUIRED", ci="SUCCESS", reviews=(), convs=(),
       conv_total=None, review_total=None, commits=True, updated="2026-03-03T09:00:00Z", oid="abc123"):
    """A GraphQL node for one PR. `ci` is the rollup state (None: no rollup); `commits` False: the commit list is empty."""
    node = {"id": "PR_%s" % number, "number": number, "title": "Fix the widget" if title is None else title,
            "url": "https://example.test/%s/pull/%s" % (repo, number), "isDraft": draft, "updatedAt": updated,
            "reviewDecision": decision, "repository": {"nameWithOwner": repo},
            "comments": {"totalCount": len(convs) if conv_total is None else conv_total, "nodes": list(convs)},
            "reviews": {"totalCount": len(reviews) if review_total is None else review_total, "nodes": list(reviews)},
            "commits": {"nodes": []}}
    if commits:
        node["commits"]["nodes"].append({"commit": {"oid": oid, "statusCheckRollup": {"state": ci} if ci else None}})
    return node


def page(nodes, count=None, nxt=None, viewer=ME):
    """One GraphQL answer: `count` is the issueCount, `nxt` an endCursor that says there is another page."""
    data = {"search": {"issueCount": len(nodes) if count is None else count,
                       "pageInfo": {"hasNextPage": nxt is not None, "endCursor": nxt}, "nodes": list(nodes)}}
    if viewer is not None:
        data["viewer"] = {"login": viewer}
    return {"data": data}


def rec(kind, since, reminders_sent=0, dismissed=False, held=False):
    return {"kind": kind, "since": since, "reminders_sent": reminders_sent, "dismissed": dismissed, "held": held}


class PrCase(TrackerCase):
    """Helpers shared by the stage's tests. Every test turns the PR watcher on and polls gh every 10 fake seconds."""

    def setUp(self):
        super().setUp()
        self.sb.answer("osascript", [], stdout="")  # notifications succeed
        self.seen = 0  # notifications already looked at

    # -- teaching the gh fake
    def gh_rules(self, *rules):
        """Replace everything the gh fake knows; earlier rules win, so put specific ones (a cursor) first."""
        write_atomic(os.path.join(self.sb.test, "fakes", "gh.json"), json.dumps(list(rules)))

    @staticmethod
    def ok(body, contains=("graphql",)):
        return {"contains": list(contains), "stdout": body if isinstance(body, str) else json.dumps(body),
                "stderr": "", "code": 0}

    def answer(self, *nodes, **kw):
        """Every `gh` call gets one complete page holding these PRs."""
        self.gh_rules(self.ok(page(nodes, **kw)))

    def raw(self, stdout="", stderr="", code=0):
        self.gh_rules({"contains": ["graphql"], "stdout": stdout, "stderr": stderr, "code": code})

    def gh_fails(self, stderr="not logged in", code=4):
        self.raw("", stderr, code)

    # -- running
    def start(self, cfg=None):
        c = {"pr_watch": True, "gh_poll_seconds": 10}
        c.update(cfg or {})
        self.sb.write_config(c)
        self.sb.start_tracker()

    def cfg(self, **kw):
        c = {"pr_watch": True, "gh_poll_seconds": 10}
        c.update(kw)
        self.sb.write_config(c)

    def refresh(self, dt=11):
        """Move the fake clock `dt` seconds and wait until the poll at the new clock has asked gh (and applied the answer)."""
        before = len(self.sb.calls("gh"))
        self.sb.advance(dt)
        self.sb.settle()
        self.sb.wait_until(lambda: len(self.sb.calls("gh")) > before, "a gh call")

    def step(self, dt=11):
        """refresh(), then wait until the poll is over; returns the notifications it sent as (title, body, sound)."""
        self.refresh(dt)
        self.sb.wait_polls(1)  # the poll that asked gh has finished, so its notifications are out
        new = self.notices()[self.seen:]
        self.seen += len(new)
        return new

    def later(self, *nodes, dt=11):
        """Teach gh a new answer, then step(): the notifications that answer caused."""
        self.answer(*nodes)
        return self.step(dt)

    def quiet(self):
        """Wait two polls, then return the notifications sent since the last look (for 'nothing was sent' checks)."""
        self.sb.wait_polls(2)
        new = self.notices()[self.seen:]
        self.seen += len(new)
        return new

    def restart(self):
        self.sb.stop_tracker()
        self.sb.start_tracker()

    # -- reading
    def notices(self):
        """Every notification sent so far as (title, body, sound)."""
        out = []
        for c in self.sb.calls("osascript"):
            rest = c["argv"][c["argv"].index("--") + 1:]
            out.append((rest[0], rest[1], rest[2] if len(rest) > 2 else None))
        return out

    def titles(self, notes):
        return [t for t, _, _ in notes]

    def prs(self):
        return self.sb.api_state()["prs"]

    def row(self, number=12, repo=REPO):
        for r in self.prs():
            if r["key"] == pr_key(number, repo):
                return r
        return None

    def banner(self):
        return self.sb.api_state()["banner"]

    def health(self):
        return self.sb.api_state()["pr_health"]

    def kinds(self):
        return [(e["number"], e["kind"]) for e in self.banner() if "number" in e]

    def tj(self, number=12, repo=REPO):
        return read_json(os.path.join(self.sb.state, pr_key(number, repo), "tracker.json"), {})

    def log_lines(self, text):
        return [l for l in self.sb.tracker_log().splitlines() if text in l]

    def eventually(self, fn, timeout=30.0):
        return self.sb.wait_until(fn, "condition", timeout)

    def dismiss(self, dimension, number=12, repo=REPO):
        return self.sb.post("/api/pr/%s/dismiss" % pr_key(number, repo), {"dimension": dimension})

    def hand_pr(self, number=12, repo=REPO, review_rec=None, ci_rec=None, comments_rec=None, mark=0.0, first_seen=1.0,
                **obs):
        """Leave a PR folder as an earlier run of the tracker would have; the tracker loads it when it starts."""
        last = {"repo": repo, "number": number, "title": "Fix the widget",
                "url": "https://example.test/%s/pull/%d" % (repo, number), "draft": False, "updated": 1.0,
                "head_oid": "", "review": "pending", "ci": "passed", "comment_times": [], "comment_floor": 0.0}
        last.update(obs)
        d = os.path.join(self.sb.state, pr_key(number, repo))
        os.makedirs(d)
        write_atomic(os.path.join(d, "tracker.json"), json.dumps(
            {"first_seen": first_seen, "last": last, "review": review_rec, "ci": ci_rec, "comments": comments_rec,
             "comments_mark": mark}))

    def waiting_session(self, sid="a"):
        """A hand-written Claude Code session that is already waiting (so it sends reminders but no first alert)."""
        key = "cc-" + sid
        os.makedirs(os.path.join(self.sb.state, key), exist_ok=True)
        facts = {"harness": "cc", "session_id": sid, "state": "waiting", "kind": "turn-ended", "since": self.sb.now,
                 "dir": "/work/widgets", "prompt": "Task " + sid, "needs": "", "updated": self.sb.now, "seq_ns": 1,
                 "pid": None, "pid_start": "", "title_off": False}
        write_atomic(os.path.join(self.sb.state, key, "facts.json"), json.dumps(facts))
        return key


# ---------------------------------------------------------------------------------------------------------------------


class AskingGithub(PrCase):
    def errors_for(self, *answers):
        """One gh poll per answer (a stdout text, a JSON value, or a (stdout, stderr, status) tuple); each (ok, error)."""
        out = []
        for i, a in enumerate(answers):
            stdout, stderr, code = a if isinstance(a, tuple) else (a if isinstance(a, str) else json.dumps(a), "", 0)
            self.raw(stdout, stderr, code)
            if self.sb.tracker is None:
                self.start()
            else:
                self.refresh(700)  # past the 600 second wait that follows three failures in a row
            h = self.health()
            out.append((h["ok"], h["error"]))
        return out

    def test_the_first_page_is_asked_with_the_query_and_nothing_on_stdin(self):
        """Rules: R-PRW-01"""
        self.answer()
        self.start()
        calls = self.sb.calls("gh")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"], ["--hostname", "github.com", "api", "graphql", "-f", "query=" + QUERY])
        self.assertEqual(calls[0]["stdin"], "")

    def test_what_gh_writes_to_stderr_while_it_succeeds_is_ignored(self):
        """Rules: R-PRW-04"""
        self.gh_rules({"contains": ["graphql"], "stdout": json.dumps(page([pr(1)])), "stderr": "a warning\n", "code": 0})
        self.start()
        self.assertEqual((self.health()["ok"], [r["number"] for r in self.prs()]), (True, [1]))

    def test_the_spec_quotes_the_query_word_for_word(self):
        """Rules: R-PRW-01"""
        self.assertEqual(spec_query(), QUERY)

    def test_each_further_page_adds_the_cursor_and_a_page_without_page_info_is_the_last(self):
        """Rules: R-PRW-02"""
        self.gh_rules(self.ok(page([pr(3, title="Three")], count=3), ["cursor=c2"]),
                      self.ok(page([pr(2, title="Two")], count=3, nxt="c2"), ["cursor=c1"]),
                      self.ok(page([pr(1, title="One")], count=3, nxt="c1")))
        self.start()
        argvs = [c["argv"] for c in self.sb.calls("gh")]
        self.assertEqual([a[6:] for a in argvs], [[], ["-f", "cursor=c1"], ["-f", "cursor=c2"]])
        self.assertTrue(all(a[:6] == ["--hostname", "github.com", "api", "graphql", "-f", "query=" + QUERY] for a in argvs))
        self.assertEqual(sorted(r["number"] for r in self.prs()), [1, 2, 3])
        self.assertTrue(self.health()["ok"])
        first = pr(1)
        no_info = {"data": {"viewer": {"login": ME}, "search": {"issueCount": 2, "nodes": [pr(2)]}}}
        self.gh_rules(self.ok(no_info, ["cursor=c1"]), self.ok(page([first], count=2, nxt="c1")))
        self.sb.reset_calls("gh")
        self.refresh()
        self.assertEqual(len(self.sb.calls("gh")), 2)  # the page without pageInfo ended the poll
        self.assertEqual(sorted(r["number"] for r in self.prs()), [1, 2])

    def test_a_poll_asks_at_most_ten_times_and_a_tenth_page_with_more_is_incomplete(self):
        """Rules: R-PRW-03"""
        self.gh_rules(self.ok(page([], count=1000, nxt="more")))
        self.start()
        self.assertEqual(len(self.sb.calls("gh")), 10)
        self.assertEqual(self.health()["error"], "incomplete PR list: more than 10 pages")
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), 10)

    def test_a_next_page_without_a_cursor_fails_the_poll(self):
        """Rules: R-PRW-03"""
        missing = page([pr(1)], count=2)
        missing["data"]["search"]["pageInfo"] = {"hasNextPage": True}
        answers = [page([pr(1)], count=2, nxt=None), missing, page([pr(1)], count=2, nxt="")]
        answers[0]["data"]["search"]["pageInfo"] = {"hasNextPage": True, "endCursor": None}
        got = self.errors_for(*answers)
        self.assertEqual(got, [(False, "gh result has another page but no cursor")] * 3)
        self.assertEqual([c["argv"][6:] for c in self.sb.calls("gh")], [[]] * 3)  # no second page was asked for

    def test_a_tenth_page_that_says_more_and_has_no_cursor_fails_with_the_cursor_error(self):
        """Rules: R-PRW-03"""
        nodeless = page([], count=1000)["data"]["search"]
        last = {"data": {"viewer": {"login": ME}, "search": dict(nodeless, pageInfo={"hasNextPage": True, "endCursor": None})}}
        rules = [self.ok(last, ["cursor=c9"])]
        rules += [self.ok(page([], count=1000, nxt="c%d" % (i + 1)), ["cursor=c%d" % i]) for i in range(8, 0, -1)]
        self.gh_rules(*rules, self.ok(page([], count=1000, nxt="c1")))
        self.start()
        self.assertEqual(len(self.sb.calls("gh")), 10)
        self.assertEqual(self.health()["error"], "gh result has another page but no cursor")

    def test_a_non_zero_exit_reports_its_status_and_the_collapsed_output(self):
        """Rules: R-PRW-04"""
        got = self.errors_for(("oops\n", "  not logged in\n (run  gh auth login) ", 4),
                              ("y" * 150, "x" * 150, 2), ("", "", 1))
        self.assertEqual(got[0], (False, "gh api graphql: exit 4: not logged in (run gh auth login) oops"))
        self.assertEqual(got[1], (False, "gh api graphql: exit 2: " + "x" * 150 + " " + "y" * 49))
        self.assertEqual(got[2], (False, "gh api graphql: exit 1: "))

    def test_a_gh_that_cannot_be_run_fails_the_poll(self):
        """Rules: R-PRW-05"""
        os.unlink(os.path.join(self.sb.bin, "gh"))  # PATH holds only the fakes and /usr/bin:/bin
        self.start()
        h = self.health()
        self.assertFalse(h["ok"])
        self.assertTrue(h["error"].startswith("gh failed to run: "), h["error"])
        self.assertTrue(h["error"].endswith("No such file or directory: 'gh'"), h["error"])
        self.assertEqual(self.banner()[0]["message"], "PR watcher: gh unavailable (%s)" % h["error"])

    def test_output_that_is_not_a_json_object_fails_the_poll(self):
        """Rules: R-PRW-06"""
        got = self.errors_for("", "<html>oops</html>", "null", "[]", "5", '"text"')
        self.assertEqual(got[:2], [(False, "gh api graphql: output was not JSON")] * 2)
        self.assertEqual(got[2:], [(False, "gh result is not an object")] * 4)

    def test_graphql_errors_fail_the_poll_even_beside_data(self):
        """Rules: R-PRW-08"""
        with_data = dict(page([pr(1)]), errors=[{"message": "Resource not accessible"}, "plain text"])
        got = self.errors_for(with_data, {"errors": [{"message": "m" * 300}], "data": None},
                              {"errors": [{"message": "one"}, {"message": "two"}]},
                              dict(page([pr(1)]), errors=[]))
        self.assertEqual(got[0], (False, "GraphQL errors: Resource not accessible; plain text"))
        self.assertEqual(got[1], (False, "GraphQL errors: " + "m" * 200))
        self.assertEqual(got[2], (False, "GraphQL errors: one; two"))
        self.assertEqual(got[3], (True, ""))  # an empty list is no error
        self.assertEqual([r["number"] for r in self.prs()], [1])

    def test_odd_shapes_of_errors_still_fail_the_poll(self):
        """Rules: R-PRW-08"""
        base = page([pr(1)])
        got = self.errors_for(dict(base, errors="boom"), dict(base, errors=[{"other": "x"}]), dict(base, errors=[{"message": None}]),
                              dict(base, errors=5))
        for (ok, error), prefix in zip(got, ("GraphQL errors: ",) * 3 + ("unexpected gh result: ",)):
            self.assertFalse(ok)
            self.assertTrue(error.startswith(prefix), error)
        self.assertEqual(self.prs(), [])

    def test_an_answer_without_search_nodes_fails_the_poll_on_any_page(self):
        """Rules: R-PRW-09"""
        got = self.errors_for({}, {"data": None}, {"data": {"search": None}}, {"data": {"search": {"nodes": 5}}},
                              {"data": {"viewer": {"login": ME}, "search": {"issueCount": 1}}})
        self.assertEqual(got, [(False, "gh result has no search results")] * 5)
        self.gh_rules(self.ok({"data": {"viewer": {"login": ME}}}, ["cursor=c1"]),
                      self.ok(page([pr(1)], count=2, nxt="c1")))
        self.refresh(700)
        self.assertEqual(self.health()["error"], "gh result has no search results")

    def test_the_viewer_and_the_count_are_checked_on_the_first_page_viewer_first(self):
        """Rules: R-PRW-10"""
        search = {"issueCount": 0, "nodes": []}
        got = self.errors_for(page([], viewer=None), page([], viewer=""), page([], viewer=5),
                              {"data": {"search": {"nodes": []}}})
        self.assertEqual(got, [(False, "gh result has no viewer login")] * 4)
        got = self.errors_for(*[{"data": {"viewer": {"login": ME}, "search": dict(search, issueCount=v)}}
                                for v in ("0", True, 1.5, None)] + [{"data": {"viewer": {"login": ME},
                                                                              "search": {"nodes": []}}}])
        self.assertEqual(got, [(False, "gh result has no issueCount")] * 5)

    def test_only_the_first_page_gives_the_viewer_and_the_count(self):
        """Rules: R-PRW-10"""
        second = {"data": {"search": {"issueCount": 99, "nodes": [pr(2)], "pageInfo": {"hasNextPage": False}}}}
        self.gh_rules(self.ok(second, ["cursor=c1"]), self.ok(page([pr(1)], count=2, nxt="c1")))
        self.start()
        self.assertEqual((self.health()["ok"], sorted(r["number"] for r in self.prs())), (True, [1, 2]))

    def test_an_answer_the_rules_do_not_name_fails_the_poll_as_unexpected(self):
        """Rules: R-PRW-11"""
        got = self.errors_for({"data": {"viewer": "octocat", "search": {"issueCount": 0, "nodes": []}}})
        self.assertFalse(got[0][0])
        self.assertTrue(got[0][1].startswith("unexpected gh result: "), got)

    def test_a_failing_page_stops_the_poll_and_keeps_nothing_read_before_it(self):
        """Rules: R-PRW-12"""
        self.gh_rules({"contains": ["cursor=c1"], "stdout": "", "stderr": "boom", "code": 3},
                      self.ok(page([pr(1)], count=2, nxt="c1")))
        self.start()
        self.assertEqual(len(self.sb.calls("gh")), 2)
        self.assertEqual(self.health()["error"], "gh api graphql: exit 3: boom")
        self.assertEqual(self.prs(), [])
        self.assertEqual([n for n in os.listdir(self.sb.state) if n.startswith("pr-")], [])


class CompletePolls(PrCase):
    def test_a_poll_is_complete_only_when_the_count_read_equals_the_first_issue_count(self):
        """Rules: R-PRW-13"""
        self.answer(pr(1), pr(2), count=3)
        self.start()
        self.assertEqual(self.health()["error"], "incomplete PR list: collected 2 of 3 PRs")
        self.assertEqual(self.prs(), [])  # nothing was applied
        self.answer(pr(1), pr(2), count=1)
        self.refresh(700)
        self.assertEqual(self.health()["error"], "incomplete PR list: collected 2 of 1 PRs")
        self.answer(pr(1), pr(2))
        self.refresh(700)
        self.assertEqual((self.health()["ok"], self.health()["error"]), (True, ""))
        self.assertEqual(sorted(r["number"] for r in self.prs()), [1, 2])

    def test_a_node_that_cannot_be_read_as_a_pr_is_skipped_and_the_poll_is_incomplete(self):
        """Rules: R-PRW-14"""
        def broken(**changes):
            node = pr(2)
            node.update(changes)
            return node

        no_repo, no_name, no_number, no_time = pr(2), pr(2), pr(2), pr(2)
        del no_repo["repository"]
        no_name["repository"] = {}
        del no_number["number"]
        del no_time["updatedAt"]
        variants = [None, {}, no_repo, broken(repository=None), no_name, broken(number="abc"), broken(number=None), no_number,
                    broken(updatedAt="yesterday"), no_time,
                    pr(2, convs=[{"createdAt": "garbage", "author": who("ada")}]),
                    pr(2, reviews=[{"state": "APPROVED", "submittedAt": "garbage", "author": who("ada")}]),
                    broken(commits={"nodes": 5}), broken(comments={"totalCount": 1, "nodes": 5})]
        for i, bad in enumerate(variants):
            self.answer(pr(1), bad, count=2)
            if i == 0:
                self.start()
            else:
                self.refresh(700)
            self.assertEqual(self.health()["error"], "incomplete PR list: collected 1 of 2 PRs", "variant %d" % i)
        self.assertEqual(self.prs(), [])
        self.answer(pr(1), pr("13"))  # a number written as digits is read as a number
        self.refresh(700)
        self.assertEqual((self.health()["ok"], sorted(r["number"] for r in self.prs())), (True, [1, 13]))

    def test_a_repository_name_that_is_null_or_not_text_fails_the_poll_and_empty_text_is_accepted(self):
        """Rules: R-PRW-14
        Quirk: R-PRW-14"""
        for i, bad in enumerate((None, 5, ["testorg/widgets"])):
            node = pr(2)
            node["repository"]["nameWithOwner"] = bad
            self.answer(pr(1), node)
            if i == 0:
                self.start()
            else:
                self.refresh(700)
            h = self.health()
            self.assertFalse(h["ok"], bad)
            self.assertTrue(h["error"].startswith("unexpected gh result: "), h["error"])
        self.assertEqual(self.prs(), [])
        self.answer(pr(7, repo=""))
        self.refresh(700)
        self.assertEqual((self.health()["ok"], [r["key"] for r in self.prs()]), (True, ["pr--7"]))

    def test_a_number_with_a_fraction_is_cut_to_its_whole_part(self):
        """Rules: R-PRW-14"""
        self.answer(pr(12.5))
        self.start()
        self.assertEqual((self.health()["ok"], [(r["key"], r["number"]) for r in self.prs()]), (True, [(KEY, 12)]))

    def test_two_prs_with_one_folder_name_count_as_one_and_so_does_a_pr_listed_twice(self):
        """Rules: R-PRW-15"""
        self.answer(pr(1, repo="a/b-c"), pr(1, repo="a-b/c"))
        self.start()
        self.assertEqual(self.health()["error"], "incomplete PR list: collected 1 of 2 PRs")
        self.gh_rules(self.ok(page([pr(1)], count=2), ["cursor=c1"]), self.ok(page([pr(1)], count=2, nxt="c1")))
        self.refresh(700)
        self.assertEqual(self.health()["error"], "incomplete PR list: collected 1 of 2 PRs")
        self.assertEqual(self.prs(), [])


class ListedTwice(PrCase):
    def test_a_pr_listed_twice_is_one_pr_with_the_later_copy_and_the_place_of_the_first(self):
        """Rules: R-PRW-15, R-PRW-60"""
        self.answer()
        self.start()
        self.gh_rules(self.ok(page([pr(1, title="second", decision="APPROVED")], count=2), ["cursor=c1"]),
                      self.ok(page([pr(1, title="first", decision="APPROVED"), pr(2, decision="APPROVED")], count=2,
                                   nxt="c1")))
        notes = self.step()
        self.assertEqual([self.row(1)["title"], self.row(2)["title"]], ["second", "Fix the widget"])
        self.assertEqual([(t, b) for t, b, _ in notes], [("✅ Approved · testorg/widgets#1", "second"),
                                                          ("✅ Approved · testorg/widgets#2", "Fix the widget")])


class GhTimeout(PrCase):
    waits_real_time = True

    def test_a_gh_that_runs_longer_than_thirty_seconds_is_stopped_and_http_stays_up(self):
        """Rules: R-PRW-07
        Quirk: R-PRW-07"""
        self.gh_rules({"contains": ["graphql"], "stdout": "", "stderr": "", "code": 0, "delay": 40})
        self.cfg()
        began = time.monotonic()
        self.sb.start_tracker(wait_poll=False)
        time.sleep(2)
        self.assertEqual(self.sb.polls(), 0)  # the poll is waiting for gh, and so is all its other work
        asked = time.monotonic()
        self.assertEqual(self.sb.get("/api/state")[0], 200)
        self.assertLess(time.monotonic() - asked, 20)  # answered while gh was still running; generous for a loaded host
        self.sb.wait_until(lambda: self.sb.polls() >= 1, "the first poll", 50)
        self.assertGreater(time.monotonic() - began, 29)  # the run ended at the 30 second limit, in real time
        error = self.health()["error"]
        self.assertTrue(error.startswith("gh failed to run: Command '["), error[:80])
        self.assertTrue(error.endswith("' timed out after 30.0 seconds"), error[-60:])
        self.assertIn("query=", error)


class ReadingAPr(PrCase):
    def test_the_spec_sample_answer_gives_the_spec_sample_rows_banner_health_and_file(self):
        """Rules: R-PRW-16, R-PRW-22, R-PRW-24, R-PRW-51, R-PRW-44, R-PRW-45"""
        self.sb.set_now(DEFAULT_NOW - 10)
        self.answer()
        self.start()
        self.gh_rules(self.ok(json.dumps(spec_json("The answer"))))
        self.refresh(10)  # the clock reads exactly 10:00:00 at the poll that first sees the PR
        self.eventually(lambda: len(self.notices()) == 2)
        self.assertEqual(self.titles(self.notices()), ["✅ Approved · testorg/widgets#12",
                                                       "💬 3 new comments · testorg/widgets#12"])
        want = spec_json("`prs`, `banner` and `pr_health` of `GET /api/state`")
        snap = self.sb.api_state()
        self.assertEqual({k: snap[k] for k in ("prs", "banner", "pr_health")}, want)
        self.assertEqual(self.tj(), spec_json("A PR's `tracker.json`"))

    def test_the_fields_of_an_observation_reach_the_row_and_the_saved_file(self):
        """Rules: R-PRW-16"""
        full = pr(12, title="Fix the widget", draft=True, oid="deadbeef", updated="2026-03-02T23:59:58Z")
        sparse = pr(13)
        sparse["title"], sparse["url"] = None, None
        del sparse["isDraft"]
        sparse["commits"] = {"nodes": []}
        self.answer(full, sparse)
        self.start()
        a, b = self.row(12), self.row(13)
        self.assertEqual((a["title"], a["url"], a["draft"], a["review"], a["ci"], a["updated"]),
                         ("Fix the widget", "https://example.test/testorg/widgets/pull/12", True, "pending", "passed",
                          utc(2026, 3, 2, 23, 59) + 58))
        self.assertEqual((b["title"], b["url"], b["draft"], b["ci"]), ("", "", False, "none"))
        self.assertEqual(self.tj(12)["last"]["head_oid"], "deadbeef")
        self.assertEqual(self.tj(13)["last"]["head_oid"], "")
        self.assertNotIn("id", self.tj(12)["last"])
        self.assertEqual(set(self.tj(12)["last"]), {"repo", "number", "title", "url", "draft", "updated", "head_oid",
                                                    "review", "ci", "comment_times", "comment_floor"})

    def test_a_draft_flag_is_read_by_truthiness(self):
        """Rules: R-PRW-16
        Quirk: R-PRW-16"""
        nodes = []
        for n, flag in enumerate((True, "false", 1, False, 0, "", None), 1):
            node = pr(n)
            node["isDraft"] = flag
            nodes.append(node)
        self.answer(*nodes)
        self.start()
        self.assertEqual([r["draft"] for r in sorted(self.prs(), key=lambda r: r["number"])],
                         [True, True, True, False, False, False, False])

    def test_a_new_commit_or_update_ends_restarts_and_re_alerts_nothing(self):
        """Rules: R-PRW-16"""
        self.answer()
        self.start()
        node = pr(12, decision="APPROVED", ci="FAILURE", convs=[conv(utc(2026, 3, 3, 6))])
        self.later(node)
        before = {k: self.tj()[k] for k in ("review", "ci", "comments", "comments_mark")}
        newer = pr(12, decision="APPROVED", ci="FAILURE", convs=[conv(utc(2026, 3, 3, 6))], oid="fffeee",
                   updated="2026-03-03T09:59:00Z")
        self.assertEqual(self.later(newer), [])
        self.assertEqual({k: self.tj()[k] for k in before}, before)
        self.assertEqual((self.tj()["last"]["head_oid"], self.row()["updated"]), ("fffeee", utc(2026, 3, 3, 9, 59)))

    def test_the_review_decision_gives_the_review(self):
        """Rules: R-PRW-17"""
        approving = [rev(utc(2026, 3, 3, 8), "ada", "APPROVED")]
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, decision="REVIEW_REQUIRED"),
                    pr(4, decision="SOMETHING_NEW", reviews=approving), pr(5, decision="REVIEW_REQUIRED", reviews=approving))
        self.start()
        self.assertEqual({r["number"]: r["review"] for r in self.prs()},
                         {1: "approved", 2: "changes", 3: "pending", 4: "pending", 5: "pending"})

    def verdicts(self, cases):
        """One PR per case (number = its index), each with a null decision and these reviews; returns {index: review}."""
        self.answer(*[pr(i, decision=None, reviews=rs) for i, rs in enumerate(cases, 1)])
        self.start()
        return [r["review"] for r in sorted(self.prs(), key=lambda r: r["number"])]

    def test_a_null_decision_takes_each_authors_latest_verdict(self):
        """Rules: R-PRW-18"""
        t = utc(2026, 3, 3, 8)
        got = self.verdicts([
            [rev(t, "ada", "APPROVED")],
            [rev(t, "ada", "APPROVED"), rev(t + 60, "bob", "CHANGES_REQUESTED")],
            [rev(t, "ada", "CHANGES_REQUESTED"), rev(t + 60, "ada", "APPROVED")],
            [rev(t + 60, "ada", "APPROVED"), rev(t, "ada", "CHANGES_REQUESTED")],
            [rev(t + 60, "ada", "CHANGES_REQUESTED"), rev(t, "ada", "APPROVED")],
            [rev(t, "ci-bot", "APPROVED", typename="Bot")],
            [rev(t, "ada", "APPROVED"), rev(t, "ada", "CHANGES_REQUESTED")],
            [rev(t, "ada", "CHANGES_REQUESTED"), rev(t, "ada", "APPROVED")],
            [rev(t, None, "APPROVED"), rev(t + 60, None, "CHANGES_REQUESTED")],
            [rev(t, None, "APPROVED"), rev(t, "ada", "APPROVED"), rev(t + 60, None, "CHANGES_REQUESTED")],
            [rev(t, "ada", "APPROVED"), rev(t + 60, "bob", "DISMISSED")],
        ])
        self.assertEqual(got, ["approved", "changes", "approved", "approved", "changes", "approved", "changes",
                               "approved", "changes", "changes", "approved"])

    def test_the_viewers_own_reviews_count_and_a_missing_decision_is_a_null_one(self):
        """Rules: R-PRW-18"""
        t = utc(2026, 3, 3, 8)
        no_key = pr(2, reviews=[rev(t, "ada", "APPROVED")])
        del no_key["reviewDecision"]
        self.answer(pr(1, decision=None, reviews=[rev(t, ME, "APPROVED")]), no_key,
                    pr(3, decision=None, reviews=[rev(t, "ada", "APPROVED"), rev(t + 60, ME, "CHANGES_REQUESTED")]))
        self.start()
        self.assertEqual([r["review"] for r in sorted(self.prs(), key=lambda r: r["number"])],
                         ["approved", "approved", "changes"])

    def test_a_comment_review_keeps_a_verdict_and_a_dismissal_clears_it(self):
        """Rules: R-PRW-19"""
        t = utc(2026, 3, 3, 8)
        got = self.verdicts([
            [rev(t, "ada", "APPROVED"), rev(t + 60, "ada", "COMMENTED", body="thanks")],
            [rev(t, "ada", "CHANGES_REQUESTED"), rev(t + 60, "ada", "COMMENTED")],
            [rev(t, "ada", "APPROVED"), rev(t + 60, "ada", "DISMISSED")],
            [rev(t, "ada", "CHANGES_REQUESTED"), rev(t + 60, "ada", "DISMISSED"), rev(t + 120, "bob", "APPROVED")],
            [rev(t, "ada", "APPROVED"), rev(t + 60, "ada", "DISMISSED"), rev(t + 120, "ada", "APPROVED")],
        ])
        self.assertEqual(got, ["approved", "changes", "pending", "approved", "approved"])

    def test_a_null_decision_with_nothing_usable_in_the_reviews_is_pending(self):
        """Rules: R-PRW-20"""
        t = utc(2026, 3, 3, 8)
        no_reviews = pr(7, decision=None)
        del no_reviews["reviews"]
        self.answer(*[pr(i, decision=None, reviews=rs) for i, rs in enumerate([
            [], [rev(None, "ada", "APPROVED")], [rev(t, "ada", "PENDING")], [rev(t, "ada", "COMMENTED")],
            [rev(t, "ada", "SOMETHING_NEW")], [{"state": "APPROVED", "author": who("ada")}]], 1)] + [no_reviews])
        self.start()
        self.assertEqual([r["review"] for r in sorted(self.prs(), key=lambda r: r["number"])], ["pending"] * 7)

    def test_the_checks_rollup_of_the_last_commit_gives_ci(self):
        """Rules: R-PRW-21"""
        states = ["FAILURE", "ERROR", "PENDING", "EXPECTED", "SUCCESS", None, "WHATEVER"]
        nodes = [pr(i, ci=s) for i, s in enumerate(states, 1)] + [pr(8, commits=False)]
        self.answer(*nodes)
        self.start()
        self.assertEqual([r["ci"] for r in sorted(self.prs(), key=lambda r: r["number"])],
                         ["failed", "failed", "pending", "pending", "passed", "none", "none", "none"])


class WhichCommentsCount(PrCase):
    """A PR first met after the tracker started has every comment new (mark 0), so what the tracker counted shows at once."""

    def begin(self, *nodes):
        self.answer()
        self.start()
        return self.later(*nodes)

    def times(self, number=12):
        return self.tj(number)["last"]["comment_times"]

    def test_bots_and_the_viewer_do_not_count_and_a_deleted_account_does(self):
        """Rules: R-PRW-22"""
        t = utc(2026, 3, 3, 6)
        node = pr(convs=[conv(t + 500, "ada"), conv(t, "linter", "Bot"), conv(t + 100, ME), conv(t + 300),
                         {"createdAt": iso(t + 200), "author": None}, conv(t + 400, "Octocat")])
        notes = self.begin(node)
        self.assertEqual(self.times(), [t + 200, t + 300, t + 400, t + 500])  # sorted, four human comments
        self.assertEqual(self.titles(notes), ["💬 4 new comments · testorg/widgets#12"])
        self.assertEqual(self.row()["new_comments"], 4)

    def test_a_conversation_comment_counts_at_its_creation_time(self):
        """Rules: R-PRW-23"""
        t = utc(2026, 3, 3, 6)
        node = pr(convs=[conv(t), {"author": who("ada")}, {"createdAt": None, "author": who("ada")},
                         {"createdAt": 5, "author": who("ada")}, None, 7, conv(t + 60)])
        self.begin(node)
        self.assertEqual(self.times(), [t, t + 60])

    def test_a_submitted_review_counts_its_inline_comments_and_its_text_at_its_submission_time(self):
        """Rules: R-PRW-24"""
        t = utc(2026, 3, 3, 6)
        node = pr(reviews=[
            rev(t + 500, inline=5),                                    # five inline comments, no text
            rev(t + 100, state="APPROVED", body="Looks good"),         # text only
            rev(t + 200, body="   \n"),                                # blank text, nothing
            rev(t + 300, "ai-review", body="long", inline=4, typename="Bot"),
            rev(t + 400, ME, body="mine", inline=2),
            rev(None, "carol", body="draft", inline=3),                # not submitted
            rev(t + 600, state="CHANGES_REQUESTED", body="See inline", inline=2),
            rev(t + 700, inline=-1), rev(t + 900, inline=None)])
        node["reviews"]["nodes"][-1]["comments"] = None
        self.begin(node)
        self.assertEqual(self.times(), [t + 100] + [t + 500] * 5 + [t + 600] * 3)

    def test_comments_count_on_drafts_and_while_an_approval_waits_for_ci(self):
        """Rules: R-PRW-25"""
        t = utc(2026, 3, 3, 6)
        notes = self.begin(pr(1, draft=True, ci="PENDING", convs=[conv(t)]),
                           pr(2, decision="APPROVED", ci="PENDING", convs=[conv(t)]))
        self.assertEqual(self.titles(notes), ["💬 1 new comment · testorg/widgets#1",
                                              "💬 1 new comment · testorg/widgets#2"])
        self.assertEqual([r["new_comments"] for r in sorted(self.prs(), key=lambda r: r["number"])], [1, 1])
        self.assertTrue(self.row(2)["ci_wait"])  # the approval is still held while its comments alerted

    def test_the_floor_says_older_comments_may_be_missing_when_a_window_is_full(self):
        """Rules: R-PRW-26"""
        t = utc(2026, 3, 3, 6)
        self.begin(pr(1, convs=[conv(t + 100), conv(t + 200)], conv_total=25),
                   pr(2, convs=[conv(t + 100)], conv_total=40, reviews=[rev(t + 300, inline=1), rev(t + 50, inline=1)],
                      review_total=30),
                   pr(3, convs=[conv(t + 100), conv(t + 200)], reviews=[rev(t + 300, inline=1)]),
                   pr(4, reviews=[rev(t + 300, inline=1)], review_total=21))
        self.assertEqual([self.tj(n)["last"]["comment_floor"] for n in (1, 2, 3, 4)], [t + 100, t + 100, 0.0, t + 300])
        self.assertEqual([self.row(n)["new_comments_capped"] for n in (1, 2, 3, 4)], [True, True, False, True])


class FirstPoll(PrCase):
    """Its own class (about 20 s of real time waiting for a slow gh) so run.py runs it beside the others."""
    waits_real_time = True

    def test_the_first_poll_asks_gh_at_once_and_saved_prs_are_listed_until_the_answer_comes(self):
        """Rules: R-PRW-27"""
        since = self.sb.now - 600
        self.hand_pr(12, review_rec=rec("approved", since), ci_rec=rec("failed", since), title="Saved title",
                     review="approved", ci="failed")
        self.gh_rules({"contains": ["graphql"], "stdout": json.dumps(page([pr(12, title="Fresh title", decision="APPROVED")])),
                       "stderr": "", "code": 0, "delay": 20})
        self.cfg()
        self.sb.start_tracker(wait_poll=False)
        rows = self.prs()  # the gh answer is still about 20 seconds away
        self.assertEqual([(r["key"], r["title"], r["group"], r["alerting"]) for r in rows],
                         [(KEY, "Saved title", "ci_failed", True)])
        self.assertEqual([(e["dimension"], e["kind"]) for e in self.banner()], [("review", "approved"), ("ci", "ci_failed")])
        self.assertEqual(self.health(), {"enabled": True, "ok": True, "error": "", "last_poll": None})
        self.eventually(lambda: self.row() and self.row()["title"] == "Fresh title", 90)
        self.assertEqual(len(self.sb.calls("gh")), 1)
        self.assertEqual(self.row()["group"], "approved")


class Polling(PrCase):
    def test_switching_the_watcher_off_and_on_does_not_move_the_next_poll(self):
        """Rules: R-PRW-27"""
        self.answer()
        self.start()
        self.assertEqual(len(self.sb.calls("gh")), 1)
        self.cfg(pr_watch=False)
        self.sb.wait_polls(2)
        self.cfg()
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), 1)  # the next poll is still not due
        self.refresh()
        self.assertEqual(len(self.sb.calls("gh")), 2)

    def test_prs_met_at_the_seed_poll_begin_their_records_silently(self):
        """Rules: R-PRW-28, R-PRW-46"""
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, ci="FAILURE"),
                    pr(4, decision="APPROVED", ci="PENDING"), pr(5))
        self.start()
        self.assertEqual(self.quiet(), [])
        self.assertEqual(self.kinds(), [(1, "approved"), (4, "approved"), (2, "changes"), (3, "ci_failed")])
        for n, field in ((1, "review"), (2, "review"), (3, "ci"), (4, "review")):
            self.assertEqual(self.tj(n)[field], rec(self.tj(n)[field]["kind"], self.sb.now), n)
        self.assertEqual((self.tj(5)["review"], self.tj(5)["ci"]), (None, None))
        self.assertFalse(self.tj(4)["review"]["held"])  # a seeded approval is never held

    def test_a_failed_poll_does_not_use_up_the_seed(self):
        """Rules: R-PRW-28"""
        self.gh_fails()
        self.start()
        self.later(pr(1, decision="APPROVED"))
        self.assertEqual(self.quiet(), [])
        self.assertEqual(self.kinds(), [(1, "approved")])
        notes = self.later(pr(1, decision="APPROVED"), pr(2, decision="APPROVED"))
        self.assertEqual(self.titles(notes), ["✅ Approved · testorg/widgets#2"])

    def test_a_known_pr_whose_record_begins_at_the_seed_poll_is_silent_and_not_held(self):
        """Rules: R-PRW-28, R-PRW-49"""
        self.hand_pr(12)
        self.answer(pr(12, decision="APPROVED", ci="PENDING"))
        self.start()
        self.assertEqual(self.quiet(), [])
        row = self.row()
        self.assertEqual((row["alerting"], row["ci_wait"]), (True, False))
        self.assertEqual(self.tj()["review"], rec("approved", self.sb.now))
        self.assertEqual(self.kinds(), [(12, "approved")])

    def test_a_saved_record_of_another_kind_is_a_new_record_even_at_the_seed_poll(self):
        """Rules: R-PRW-28, R-PRW-46"""
        self.hand_pr(1, review_rec=rec("approved", self.sb.now - 600), review="approved")
        self.hand_pr(2, review_rec=rec("changes", self.sb.now - 600), review="changes")
        self.hand_pr(3, ci_rec=rec("failed", self.sb.now - 600), ci="failed")
        self.answer(pr(1, decision="CHANGES_REQUESTED"), pr(2, decision="APPROVED", ci="PENDING"),
                    pr(3, decision="APPROVED", ci="FAILURE"))
        self.start()
        self.assertEqual(self.titles(self.notices()), ["✋ Changes requested · testorg/widgets#1"])  # alerts at once
        self.assertEqual(self.tj(1)["review"], rec("changes", self.sb.now))
        self.assertEqual(self.tj(2)["review"], rec("approved", self.sb.now, held=True))  # held under R-PRW-49
        self.assertEqual(self.tj(3)["ci"], rec("failed", self.sb.now - 600))  # the same kind carries on
        self.assertEqual(self.tj(3)["review"], rec("approved", self.sb.now))  # no record before: silent, not held
    def test_the_watcher_seeds_again_when_it_comes_back_after_being_off(self):
        """Rules: R-PRW-28, R-PRW-29"""
        # the watcher is off for tracker polls at which no gh poll was due; coming back, the next gh poll still seeds
        self.answer(pr(1))
        self.start()
        self.cfg(pr_watch=False)
        self.sb.wait_polls(2)
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"))
        self.cfg()
        self.assertEqual(self.step(), [])  # gh is asked again (its time has come) and the answer is the seed
        self.assertEqual(self.kinds(), [(1, "approved"), (2, "changes")])
        notes = self.later(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, decision="APPROVED"))
        self.assertEqual(self.titles(notes), ["✅ Approved · testorg/widgets#3"])

    def test_with_the_watcher_off_nothing_is_asked_listed_stepped_or_archived(self):
        """Rules: R-PRW-29"""
        self.hand_pr(12, review_rec=rec("approved", self.sb.now - 60))
        self.hand_pr(13)
        self.gh_fails()
        self.cfg(pr_watch=False)
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertEqual((self.prs(), self.banner(), self.sb.calls("gh")), ([], [], []))
        self.assertEqual(self.health(), {"enabled": False, "ok": True, "error": "", "last_poll": None})
        self.cfg()  # on: gh fails
        self.sb.wait_until(lambda: self.sb.calls("gh"), "a gh call")
        self.eventually(lambda: not self.health()["ok"])
        self.cfg(pr_watch=False)
        self.sb.wait_polls(2)
        h = self.health()
        self.assertEqual((h["enabled"], h["ok"], h["error"]), (False, False, "gh api graphql: exit 4: not logged in"))
        self.assertEqual((self.prs(), self.banner()), ([], []))
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, KEY)))
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, pr_key(13))))

    def test_a_pr_missing_from_the_answer_while_the_watcher_was_off_goes_at_the_next_complete_poll(self):
        """Rules: R-PRW-29, R-PRW-35"""
        self.hand_pr(12)
        self.answer()
        self.cfg(pr_watch=False)
        self.sb.start_tracker()
        self.sb.wait_polls(2)
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, KEY)))
        self.cfg()
        self.refresh()
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, KEY)))
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, ".archive", KEY)))


class FailureAndCadence(PrCase):
    def test_a_failed_or_incomplete_poll_freezes_every_pr_and_says_why(self):
        """Rules: R-PRW-30, R-PRW-40, R-PRW-43, R-PRW-33"""
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED", ci="FAILURE"), pr(3))
        self.start()
        polled = self.health()["last_poll"]
        self.assertEqual(polled, self.sb.now)
        before = {n: read_text(os.path.join(self.sb.state, pr_key(n), "tracker.json")) for n in (1, 2, 3)}
        rows = self.prs()
        self.gh_fails("not logged in")
        self.assertEqual(self.step(), [])
        self.assertEqual(self.prs(), rows)
        self.assertEqual(self.banner()[0], {"id": "gh-unavailable", "kind": "gh_unavailable",
                                            "message": "PR watcher: gh unavailable (gh api graphql: exit 4: not logged in)"})
        self.assertEqual([e["dimension"] for e in self.banner()[1:]], ["review", "review", "ci"])
        self.assertEqual(self.health(), {"enabled": True, "ok": False, "last_poll": polled,
                                         "error": "gh api graphql: exit 4: not logged in"})
        # an incomplete answer: one PR changed, one is missing; nothing of it is used, an hour of business time passes
        self.answer(pr(1, decision="CHANGES_REQUESTED"), pr(3), count=3)
        self.assertEqual(self.step(3600), [])
        self.assertEqual(self.health()["error"], "incomplete PR list: collected 2 of 3 PRs")
        self.assertEqual(self.prs(), rows)
        self.assertEqual(self.row(1)["review"], "approved")
        self.assertEqual({n: read_text(os.path.join(self.sb.state, pr_key(n), "tracker.json")) for n in (1, 2, 3)}, before)
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, ".archive", pr_key(2))))
        self.assertEqual(self.health()["last_poll"], polled)

    def test_the_next_complete_poll_clears_the_failure_and_moves_state_from_where_it_froze(self):
        """Rules: R-PRW-32, R-PRW-30, R-PRW-53"""
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED", ci="FAILURE"), pr(3))
        self.start()
        self.gh_fails()
        self.step()
        self.answer(pr(1), count=3)
        self.assertEqual(self.step(3600), [])  # frozen: no reminder falls due either
        notes = self.later(pr(1, decision="CHANGES_REQUESTED"), pr(2, decision="CHANGES_REQUESTED"), pr(3))
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#1",
                                              "⏰ Changes requested 1h · testorg/widgets#2"])
        self.assertEqual(self.health(), {"enabled": True, "ok": True, "error": "", "last_poll": self.sb.now})
        self.assertEqual(self.kinds(), [(1, "changes"), (2, "changes")])  # the CI failure that came and went is never told
        self.assertIsNone(self.tj(2)["ci"])

    def test_each_distinct_failure_is_logged_once_in_a_row_and_recovery_is_logged(self):
        """Rules: R-PRW-31, R-PRW-32"""
        def lines():
            return [l.split(" ", 1)[1] for l in self.sb.tracker_log().splitlines() if " gh PR poll " in l]

        self.gh_fails("first")
        self.start()
        self.step()
        self.step()  # the same failure again
        self.gh_fails("second")
        self.step(700)
        self.assertEqual(lines(), ["gh PR poll failed: gh api graphql: exit 4: first",
                                   "gh PR poll failed: gh api graphql: exit 4: second"])
        self.answer()
        self.step(700)
        self.assertEqual(lines()[2:], ["gh PR poll recovered"])
        self.step()
        self.assertEqual(len(lines()), 3)  # a good poll after a good poll logs nothing
        self.gh_fails("first")
        self.step()
        self.assertEqual(lines()[3:], ["gh PR poll failed: gh api graphql: exit 4: first"])

    def test_last_poll_is_the_clock_of_the_last_complete_poll(self):
        """Rules: R-PRW-33"""
        self.gh_fails()
        self.start()
        self.assertEqual(self.health()["last_poll"], None)
        self.answer()
        self.step()
        good = self.sb.now
        self.assertEqual(self.health()["last_poll"], good)
        self.gh_fails()
        self.step()
        self.assertEqual(self.health(), {"enabled": True, "ok": False, "error": "gh api graphql: exit 4: not logged in",
                                         "last_poll": good})

    def test_the_next_poll_time_is_fixed_when_gh_is_asked(self):
        """Rules: R-PRW-34"""
        self.answer()
        self.start({"gh_poll_seconds": 1000})
        start = self.sb.now
        self.cfg(gh_poll_seconds=30)
        self.sb.advance(31)
        self.sb.settle()
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), 1)  # the 1000 second wait set at the first poll stands
        self.refresh(start + 1000 - self.sb.now)
        self.assertEqual(len(self.sb.calls("gh")), 2)
        self.sb.advance(29)
        self.sb.settle()
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), 2)
        self.refresh(1)  # 30 seconds after the second poll
        self.assertEqual(len(self.sb.calls("gh")), 3)

    def test_after_three_failures_in_a_row_the_wait_is_600_seconds_whatever_gh_poll_seconds_is(self):
        """Rules: R-PRW-34"""
        self.answer(pr(1), pr(2), count=3)  # incomplete: counts as a failure like any other
        self.start({"gh_poll_seconds": 1000})
        self.refresh(1000)
        self.refresh(1000)
        self.assertEqual(len(self.sb.calls("gh")), 3)
        self.answer(pr(1))  # complete from now on
        self.sb.advance(599)
        self.sb.settle()
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), 3)
        self.refresh(1)  # 600 seconds after the third failure
        self.assertEqual((len(self.sb.calls("gh")), self.health()["ok"]), (4, True))
        self.sb.advance(999)
        self.sb.settle()
        self.sb.wait_polls(2)
        self.assertEqual(len(self.sb.calls("gh")), 4)  # one complete poll ended the 600 second wait
        self.refresh(1)
        self.assertEqual(len(self.sb.calls("gh")), 5)


class GonePrs(PrCase):
    def test_a_pr_missing_from_a_complete_poll_is_archived_silently(self):
        """Rules: R-PRW-35"""
        self.answer(pr(1, decision="APPROVED"), pr(2))
        self.start()
        self.assertEqual([e["number"] for e in self.banner()], [1])
        notes = self.later(pr(2))
        self.assertEqual(notes, [])
        self.assertEqual([r["number"] for r in self.prs()], [2])
        self.assertEqual(self.banner(), [])
        self.assertFalse(os.path.exists(os.path.join(self.sb.state, pr_key(1))))
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, ".archive", pr_key(1), "tracker.json")))
        self.assertEqual(os.listdir(self.sb.worklog), [])

    def test_prs_the_tracker_held_from_before_it_started_are_archived_at_the_first_complete_poll(self):
        """Rules: R-PRW-35"""
        self.hand_pr(1, review_rec=rec("approved", self.sb.now - 60))
        self.hand_pr(2)
        self.answer(pr(2))
        self.start()
        self.assertEqual([r["number"] for r in self.prs()], [2])
        self.assertEqual(self.banner(), [])
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, ".archive", pr_key(1))))
        self.assertEqual(self.quiet(), [])

    def test_a_folder_whose_file_cannot_be_read_as_an_object_is_not_known_and_is_never_archived(self):
        """Rules: R-PRW-35"""
        for number, text in ((1, "not json{"), (2, "[]"), (3, "{}"), (5, "garbage")):
            d = os.path.join(self.sb.state, pr_key(number))
            os.makedirs(d)
            write_atomic(os.path.join(d, "tracker.json"), text)
        os.makedirs(os.path.join(self.sb.state, pr_key(4)))  # no file at all
        self.answer(pr(5))
        self.start()
        self.quiet()
        left = sorted(n for n in os.listdir(self.sb.state) if n.startswith("pr-"))
        self.assertEqual(left, [pr_key(n) for n in (1, 2, 4, 5)])  # {} is an object: known, so archived
        self.assertTrue(os.path.isdir(os.path.join(self.sb.state, ".archive", pr_key(3))))
        self.assertEqual((self.tj(5)["first_seen"], self.tj(5)["last"]["number"]), (self.sb.now, 5))  # a new PR: file replaced

    def test_a_pr_that_comes_back_is_a_new_pr_with_no_memory(self):
        """Rules: R-PRW-36"""
        old = utc(2026, 3, 3, 6)
        node = pr(12, decision="APPROVED", convs=[conv(old)])
        self.answer(node)
        self.start()
        self.assertEqual(self.quiet(), [])  # seeded: comment adopted as read
        self.assertEqual(self.later(), [])
        notes = self.later(node)
        self.assertEqual(self.titles(notes), ["✅ Approved · testorg/widgets#12", "💬 1 new comment · testorg/widgets#12"])
        self.assertEqual(self.later(), [])
        names = sorted(n for n in os.listdir(os.path.join(self.sb.state, ".archive")))
        self.assertEqual(len(names), 2)
        self.assertEqual(names[0], KEY)
        self.assertRegex(names[1], r"^" + KEY + r"\.\d+$")


class GroupsAndRows(PrCase):
    def numbers(self):
        return [r["number"] for r in self.prs()]

    def test_a_pr_is_in_the_first_group_that_fits_and_groups_come_in_a_fixed_order(self):
        """Rules: R-PRW-37, R-PRW-38"""
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"),
                    pr(3, decision="APPROVED", ci="FAILURE"), pr(4, draft=True, ci="FAILURE"),
                    pr(5, draft=True, decision="APPROVED"), pr(6), pr(7, draft=True),
                    pr(8, decision="CHANGES_REQUESTED", ci="ERROR"), pr(9, decision="APPROVED", ci="PENDING"),
                    pr(10, decision="REVIEW_REQUIRED", ci="FAILURE"), pr(11, draft=True, decision="CHANGES_REQUESTED"))
        self.start()
        self.assertEqual({r["number"]: r["group"] for r in self.prs()},
                         {1: "approved", 2: "changes", 3: "ci_failed", 4: "ci_failed", 5: "draft", 6: "awaiting",
                          7: "draft", 8: "ci_failed", 9: "approved", 10: "ci_failed", 11: "draft"})
        self.assertEqual(self.numbers(), [1, 9, 2, 3, 4, 8, 10, 6, 5, 7, 11])

    def test_within_a_group_rows_follow_repository_without_case_then_number_with_the_last_repos_at_the_end(self):
        """Rules: R-PRW-39"""
        self.answer(pr(2, repo="testorg/Beta"), pr(10, repo="testorg/alpha"), pr(9, repo="testorg/alpha"),
                    pr(1, repo="testorg/zeta"), pr(5, repo="testorg/mailer"), pr(1, repo="testorg/Other"),
                    pr(100, repo="testorg/alpha", decision="APPROVED"))
        self.start({"pr_repos_last": ["testorg/zeta", "TESTORG/MAILER", "testorg/Other ", "testorg/zeta"]})
        got = [(r["group"], r["repo"].split("/")[1], r["number"]) for r in self.prs()]
        self.assertEqual(got, [("approved", "alpha", 100), ("awaiting", "alpha", 9), ("awaiting", "alpha", 10),
                               ("awaiting", "Beta", 2), ("awaiting", "Other", 1),  # the name with a space matches nothing
                               ("awaiting", "zeta", 1), ("awaiting", "mailer", 5)])  # last repos in list order, case ignored

    def test_the_whole_owner_and_name_is_what_is_compared(self):
        """Rules: R-PRW-39"""
        self.answer(pr(1, repo="testorg/alpha"), pr(2, repo="Other/zeta"), pr(3, repo="another/mu"))
        self.start()
        self.assertEqual([r["repo"] for r in self.prs()], ["another/mu", "Other/zeta", "testorg/alpha"])

    def test_the_last_repos_setting_applies_at_the_next_poll_without_a_restart(self):
        """Rules: R-PRW-42"""
        self.answer(pr(1, repo="testorg/alpha"), pr(2, repo="testorg/beta"))
        self.start()
        self.assertEqual([r["repo"] for r in self.prs()], ["testorg/alpha", "testorg/beta"])
        self.cfg(pr_repos_last=["testorg/alpha"])
        self.eventually(lambda: [r["repo"] for r in self.prs()] == ["testorg/beta", "testorg/alpha"])
        self.cfg(pr_repos_last=[])
        self.eventually(lambda: [r["repo"] for r in self.prs()] == ["testorg/alpha", "testorg/beta"])

    def test_a_row_has_exactly_these_keys(self):
        """Rules: R-PRW-40"""
        self.answer(pr(12, decision="APPROVED"))
        self.start()
        row = self.row()
        self.assertEqual(set(row), {"key", "group", "repo", "number", "title", "url", "draft", "review", "ci", "updated",
                                    "alerting", "ci_wait", "new_comments", "new_comments_capped"})
        self.assertEqual((row["key"], row["repo"], row["number"], row["review"], row["ci"]),
                         (KEY, REPO, 12, "approved", "passed"))
        self.assertEqual(row["updated"], utc(2026, 3, 3, 9))

    def test_alerting_and_waiting_on_ci_show_which_records_a_row_has(self):
        """Rules: R-PRW-41"""
        self.answer()
        self.start()
        t = utc(2026, 3, 3, 6)
        self.later(pr(1), pr(2, decision="APPROVED"), pr(3, decision="APPROVED", ci="PENDING"), pr(4, ci="FAILURE"),
                   pr(5, convs=[conv(t)]), pr(6, decision="APPROVED", ci="FAILURE"))
        flags = {r["number"]: (r["alerting"], r["ci_wait"]) for r in self.prs()}
        self.assertEqual(flags, {1: (False, False), 2: (True, False), 3: (False, True), 4: (True, False),
                                 5: (True, False), 6: (True, True)})
        self.assertEqual((self.row(6)["group"], self.row(6)["review"]), ("ci_failed", "approved"))  # the hot-pink border
        self.dismiss("review", 2)
        self.assertEqual(self.row(2)["alerting"], True)  # a dismissed record still marks the row


class Banner(PrCase):
    def test_entries_come_by_kind_then_repository_and_number_and_hold_back_held_and_dismissed_records(self):
        """Rules: R-PRW-43"""
        t = utc(2026, 3, 3, 6)
        self.answer()
        self.start()
        self.later(pr(5, repo="testorg/alpha", decision="CHANGES_REQUESTED"), pr(1, repo="testorg/zeta", decision="APPROVED"),
                   pr(7, repo="testorg/alpha", decision="APPROVED"), pr(8, repo="testorg/alpha", convs=[conv(t)]),
                   pr(2, repo="testorg/beta", ci="FAILURE"), pr(9, repo="testorg/alpha", decision="CHANGES_REQUESTED",
                                                                ci="FAILURE"),
                   pr(3, repo="testorg/beta", decision="APPROVED", ci="PENDING"),
                   pr(4, repo="testorg/beta", decision="APPROVED"))
        want = [("testorg/alpha", 7, "approved"), ("testorg/beta", 4, "approved"), ("testorg/zeta", 1, "approved"),
                ("testorg/alpha", 5, "changes"), ("testorg/alpha", 9, "changes"), ("testorg/alpha", 8, "comments"),
                ("testorg/alpha", 9, "ci_failed"), ("testorg/beta", 2, "ci_failed")]
        self.assertEqual([(e["repo"], e["number"], e["kind"]) for e in self.banner()], want)
        self.dismiss("review", 4, "testorg/beta")
        self.assertEqual([(e["repo"], e["number"], e["kind"]) for e in self.banner()],
                         [w for w in want if w[:2] != ("testorg/beta", 4)])  # no entry for the held approval (#3) either

    def test_entries_of_one_kind_follow_repository_and_number_whatever_the_group_of_their_pr(self):
        """Rules: R-PRW-43"""
        self.answer()
        self.start()
        both = [pr(1, repo="testorg/zzz", decision="APPROVED"), pr(2, repo="testorg/aaa", decision="APPROVED")]
        self.later(*both)
        self.later(both[0], pr(2, repo="testorg/aaa", decision="APPROVED", ci="FAILURE"))
        self.assertEqual([r["number"] for r in self.prs()], [1, 2])  # aaa#2 is in the CI failed group, after the approved one
        self.assertEqual([(e["repo"], e["kind"]) for e in self.banner()],
                         [("testorg/aaa", "approved"), ("testorg/zzz", "approved"), ("testorg/aaa", "ci_failed")])

    def test_the_unavailable_entry_comes_first_and_names_the_error(self):
        """Rules: R-PRW-43"""
        self.answer(pr(1, decision="APPROVED"))
        self.start()
        self.gh_fails("auth required")
        self.step()
        b = self.banner()
        self.assertEqual(b[0], {"id": "gh-unavailable", "kind": "gh_unavailable",
                                "message": "PR watcher: gh unavailable (gh api graphql: exit 4: auth required)"})
        self.assertEqual([e["dimension"] for e in b[1:]], ["review"])

    def test_an_entry_has_these_keys_and_its_business_seconds_follow_the_clock(self):
        """Rules: R-PRW-44"""
        t = utc(2026, 3, 3, 6)
        self.answer()
        self.start()
        self.later(pr(1, decision="APPROVED"), pr(2, ci="FAILURE"), pr(3, convs=[conv(t), conv(t + 1)]))
        asked = self.sb.now
        base = {"id", "key", "dimension", "kind", "repo", "number", "title", "url", "since", "business_seconds"}
        by = {e["dimension"] + str(e["number"]): e for e in self.banner()}
        self.assertEqual(set(by), {"review1", "ci2", "comments3"})
        self.assertEqual(set(by["review1"]), base)
        self.assertEqual(set(by["ci2"]), base)
        self.assertEqual(set(by["comments3"]), base | {"count", "capped"})
        self.assertEqual((by["review1"]["id"], by["ci2"]["id"], by["comments3"]["id"]),
                         (pr_key(1) + ":review", pr_key(2) + ":ci", pr_key(3) + ":comments"))
        self.assertEqual((by["review1"]["since"], by["review1"]["business_seconds"]), (asked, 0.0))
        self.assertEqual((by["comments3"]["count"], by["comments3"]["capped"]), (2, False))
        self.step(1800)
        self.assertEqual({e["dimension"] + str(e["number"]): (e["since"], e["business_seconds"]) for e in self.banner()},
                         {k: (asked, 1800.0) for k in ("review1", "ci2", "comments3")})

    def test_pr_health_says_whether_the_watcher_is_on_and_how_the_last_poll_went(self):
        """Rules: R-PRW-45"""
        self.answer()
        self.start()
        self.assertEqual(self.health(), {"enabled": True, "ok": True, "error": "", "last_poll": self.sb.now})
        self.gh_fails("nope")
        self.step()
        self.assertEqual(self.health(), {"enabled": True, "ok": False, "error": "gh api graphql: exit 4: nope",
                                         "last_poll": self.sb.now - 11})
        self.cfg(pr_watch=False)
        self.eventually(lambda: self.health()["enabled"] is False)


class Records(PrCase):
    def fresh(self, *nodes):
        """A tracker that has done its seed poll with no PRs, then an answer with these (PRs first seen after startup)."""
        self.answer()
        self.start()
        return self.later(*nodes)

    def test_a_pr_first_seen_after_startup_alerts_for_approval_changes_and_failing_ci_once(self):
        """Rules: R-PRW-46, R-PRW-51, R-PRW-58, R-PRW-59"""
        notes = self.fresh(pr(1, decision="APPROVED"))
        self.assertEqual(notes, [("✅ Approved · testorg/widgets#1", "Fix the widget", "Glass")])
        self.assertEqual(self.tj(1)["review"], rec("approved", self.sb.now))
        notes = self.later(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"))
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#2"])
        notes = self.later(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, ci="FAILURE"))
        self.assertEqual(self.titles(notes), ["❌ CI failed · testorg/widgets#3"])
        self.assertEqual(self.tj(3)["ci"], rec("failed", self.sb.now))
        notes = self.later(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, ci="FAILURE"),
                           pr(4, draft=True, ci="FAILURE"), pr(5, draft=True, decision="APPROVED"))
        self.assertEqual(self.titles(notes), ["❌ CI failed · testorg/widgets#4"])  # a draft's approval says nothing
        self.assertEqual((self.tj(5)["review"], self.row(5)["group"]), (None, "draft"))
        self.assertEqual(self.later(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, ci="FAILURE"),
                                    pr(4, draft=True, ci="FAILURE"), pr(5, draft=True, decision="APPROVED")), [])

    def test_a_review_record_that_changes_kind_is_a_new_one_and_one_that_ends_alerts_again_when_it_returns(self):
        """Rules: R-PRW-47"""
        self.fresh(pr(12, decision="APPROVED"))
        first = self.sb.now
        self.dismiss("review")
        notes = self.later(pr(12, decision="CHANGES_REQUESTED"))
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#12"])
        self.assertEqual(self.tj()["review"], rec("changes", first + 11))  # new clock, nothing sent, not dismissed
        self.assertEqual(self.kinds(), [(12, "changes")])
        self.assertEqual(self.later(pr(12)), [])  # back to pending: ends silently
        self.assertEqual((self.tj()["review"], self.banner()), (None, []))
        self.assertEqual(self.titles(self.later(pr(12, decision="APPROVED"))), ["✅ Approved · testorg/widgets#12"])
        self.assertEqual(self.later(pr(12, decision="APPROVED", draft=True)), [])  # made a draft: ends silently
        self.assertEqual((self.tj()["review"], self.row()["group"]), (None, "draft"))
        self.assertEqual(self.titles(self.later(pr(12, decision="APPROVED"))), ["✅ Approved · testorg/widgets#12"])
        self.assertEqual(self.later(pr(12, decision="CHANGES_REQUESTED", draft=True)), [])
        self.assertEqual(self.titles(self.later(pr(12, decision="CHANGES_REQUESTED"))),
                         ["✋ Changes requested · testorg/widgets#12"])  # a draft made ready alerts

    def test_ci_has_its_own_record_beside_the_review(self):
        """Rules: R-PRW-48"""
        notes = self.fresh(pr(12, decision="CHANGES_REQUESTED", ci="FAILURE"))
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#12",
                                              "❌ CI failed · testorg/widgets#12"])
        self.assertEqual(self.later(pr(12, decision="CHANGES_REQUESTED", ci="SUCCESS")), [])
        self.assertEqual((self.tj()["ci"], self.tj()["review"]["kind"]), (None, "changes"))
        self.assertEqual(self.titles(self.later(pr(12, decision="CHANGES_REQUESTED", ci="FAILURE"))),
                         ["❌ CI failed · testorg/widgets#12"])
        self.assertEqual(self.tj()["ci"]["since"], self.sb.now)
        self.assertEqual(self.later(pr(12, decision="CHANGES_REQUESTED", ci="PENDING")), [])  # a re-run ends it too
        self.assertEqual(self.tj()["ci"], None)
        self.assertEqual(self.titles(self.later(pr(12, decision="CHANGES_REQUESTED", ci="ERROR"))),
                         ["❌ CI failed · testorg/widgets#12"])

    def test_the_file_is_written_when_it_changes_and_not_otherwise(self):
        """Rules: R-PRW-51"""
        self.fresh(pr(12, decision="APPROVED"))
        path = os.path.join(self.sb.state, KEY, "tracker.json")
        stamp = lambda: (os.stat(path).st_ino, os.stat(path).st_mtime_ns)  # noqa: E731
        before = stamp()
        self.later(pr(12, decision="APPROVED"))
        self.assertEqual(stamp(), before)
        self.assertEqual(self.tj()["first_seen"], self.sb.now - 11)
        self.later(pr(12, decision="APPROVED", title="Renamed"))
        self.assertNotEqual(stamp(), before)
        self.assertEqual(self.tj()["last"]["title"], "Renamed")
        self.assertEqual([n for n in os.listdir(os.path.join(self.sb.state, KEY))], ["tracker.json"])


class ApprovalWaitsForCi(PrCase):
    def fresh(self, *nodes):
        self.answer()
        self.start()
        return self.later(*nodes)

    def test_an_approval_with_unfinished_ci_is_held_and_alerts_when_ci_passes(self):
        """Rules: R-PRW-49"""
        self.assertEqual(self.fresh(pr(12, decision="APPROVED", ci="PENDING")), [])
        seen = self.sb.now
        row = self.row()
        self.assertEqual((row["group"], row["alerting"], row["ci_wait"]), ("approved", False, True))
        self.assertEqual(self.banner(), [])
        self.assertEqual(self.tj()["review"], rec("approved", seen, held=True))
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING")), [])
        notes = self.later(pr(12, decision="APPROVED", ci="SUCCESS"))
        self.assertEqual(notes, [("✅ Approved · testorg/widgets#12", "Fix the widget", "Glass")])
        self.assertEqual(self.tj()["review"], rec("approved", self.sb.now))  # held false, clock from the release
        self.assertEqual((self.row()["alerting"], self.row()["ci_wait"]), (True, False))
        self.assertEqual(self.kinds(), [(12, "approved")])

    def test_a_pr_without_checks_or_with_passed_checks_is_not_held_and_changes_are_never_held(self):
        """Rules: R-PRW-49"""
        self.assertEqual(self.titles(self.fresh(pr(1, decision="APPROVED", ci=None))), ["✅ Approved · testorg/widgets#1"])
        self.assertEqual(self.titles(self.later(pr(1, decision="APPROVED", ci=None),
                                                pr(2, decision="APPROVED", commits=False))),
                         ["✅ Approved · testorg/widgets#2"])
        notes = self.later(pr(1, decision="APPROVED", ci=None), pr(2, decision="APPROVED", commits=False),
                           pr(3, decision="CHANGES_REQUESTED", ci="PENDING"))
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#3"])
        self.assertEqual([self.tj(n)["review"]["held"] for n in (1, 2, 3)], [False, False, False])

    def test_failing_ci_holds_an_approval_for_good_and_the_ci_record_speaks_instead(self):
        """Rules: R-PRW-49"""
        notes = self.fresh(pr(12, decision="APPROVED", ci="FAILURE"))
        self.assertEqual(self.titles(notes), ["❌ CI failed · testorg/widgets#12"])
        self.assertEqual(self.row()["ci_wait"], True)
        notes = self.later(pr(12, decision="APPROVED", ci="FAILURE"), dt=3 * 3600)  # three hours, far past 90 minutes
        self.assertEqual(self.titles(notes), ["⏰ CI failing 3h · testorg/widgets#12"])
        self.assertEqual(self.tj()["review"]["held"], True)
        self.assertEqual(self.tj()["review"]["reminders_sent"], 0)
        notes = self.later(pr(12, decision="APPROVED", ci="SUCCESS"))
        self.assertEqual(self.titles(notes), ["✅ Approved · testorg/widgets#12"])

    def test_by_default_a_pending_approval_alerts_after_ninety_minutes_not_before(self):
        """Rules: R-PRW-49, R-PRW-50"""
        self.assertEqual(self.fresh(pr(12, decision="APPROVED", ci="PENDING")), [])
        seen = self.sb.now
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=89 * 60), [])  # 89 minutes
        self.assertEqual(self.tj()["review"]["held"], True)
        notes = self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=2 * 60)  # 91 minutes
        self.assertEqual(notes, [("✅ Approved, CI still running · testorg/widgets#12", "Fix the widget", "Glass")])
        self.assertEqual(self.tj()["review"], rec("approved", seen + 91 * 60))
        notes = self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=3600)  # the reminder clock began at the alert
        self.assertEqual(self.titles(notes), ["⏰ Approved 1h, not merged · testorg/widgets#12"])

    def test_the_wait_is_configurable_ends_at_the_minute_and_ignores_values_that_are_not_numbers(self):
        """Rules: R-PRW-50"""
        self.answer()
        self.start({"approval_ci_wait_minutes": "1", "gh_poll_seconds": 1})  # not a number: the default 90 stands
        self.later(pr(12, decision="APPROVED", ci="PENDING"))
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=120), [])
        self.cfg(approval_ci_wait_minutes=True, gh_poll_seconds=1)  # nor is a boolean
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=120), [])
        self.cfg(approval_ci_wait_minutes=10, gh_poll_seconds=1)
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=359), [])  # 599 s since the first sight
        notes = self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=1)  # 600 s: the minute itself
        self.assertEqual(self.titles(notes), ["✅ Approved, CI still running · testorg/widgets#12"])

    def test_a_zero_wait_alerts_at_the_next_poll_even_with_ci_running(self):
        """Rules: R-PRW-50"""
        self.answer()
        self.start({"approval_ci_wait_minutes": 0})
        notes = self.later(pr(12, decision="APPROVED", ci="PENDING"))
        self.assertEqual(self.titles(notes), ["✅ Approved, CI still running · testorg/widgets#12"])

    def test_a_wait_of_zero_or_less_never_holds_for_pending_ci_but_failing_ci_still_holds(self):
        """Rules: R-PRW-50"""
        self.answer()
        self.start({"approval_ci_wait_minutes": -5})
        notes = self.later(pr(1, decision="APPROVED", ci="PENDING"), pr(2, decision="APPROVED", ci="FAILURE"))
        self.assertEqual(self.titles(notes), ["✅ Approved, CI still running · testorg/widgets#1",
                                              "❌ CI failed · testorg/widgets#2"])
        self.assertEqual((self.tj(1)["review"]["held"], self.tj(2)["review"]["held"]), (False, True))

    def test_the_wait_runs_from_the_first_sight_of_the_approval_not_from_when_ci_turned_pending(self):
        """Rules: R-PRW-49"""
        self.fresh(pr(12, decision="APPROVED", ci="FAILURE"))
        notes = self.later(pr(12, decision="APPROVED", ci="FAILURE"), dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ CI failing 1h · testorg/widgets#12"])
        notes = self.later(pr(12, decision="APPROVED", ci="PENDING"), dt=31 * 60)  # 91 minutes since first seen
        self.assertEqual(self.titles(notes), ["✅ Approved, CI still running · testorg/widgets#12"])
        self.assertIsNone(self.tj()["ci"])

    def test_a_held_approval_ends_silently_and_a_new_verdict_is_not_held(self):
        """Rules: R-PRW-49"""
        self.assertEqual(self.fresh(pr(12, decision="CHANGES_REQUESTED", ci="PENDING")),
                         [("✋ Changes requested · testorg/widgets#12", "Fix the widget", "Glass")])
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING")), [])  # changes to approved: held
        self.assertEqual(self.row()["ci_wait"], True)
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING", draft=True)), [])  # made a draft
        self.assertEqual((self.tj()["review"], self.row()["ci_wait"]), (None, False))
        self.assertEqual(self.later(pr(12, decision="APPROVED", ci="PENDING")), [])  # ready again: a new hold
        self.assertEqual(self.tj()["review"], rec("approved", self.sb.now, held=True))
        notes = self.later(pr(12, decision="CHANGES_REQUESTED", ci="PENDING"))  # a held approval then changes requested
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#12"])
        self.assertEqual(self.tj()["review"]["held"], False)

    def test_an_approval_that_was_announced_is_not_held_again_when_ci_fails_later(self):
        """Rules: R-PRW-49"""
        self.fresh(pr(12, decision="APPROVED"))
        notes = self.later(pr(12, decision="APPROVED", ci="FAILURE"))
        self.assertEqual(self.titles(notes), ["❌ CI failed · testorg/widgets#12"])
        self.assertEqual((self.tj()["review"]["held"], self.row()["ci_wait"]), (False, False))
        notes = self.later(pr(12, decision="APPROVED", ci="FAILURE"), dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ Approved 1h, not merged · testorg/widgets#12",
                                              "⏰ CI failing 1h · testorg/widgets#12"])

    def test_a_held_approval_keeps_its_clock_across_a_restart_and_alerts_when_it_is_released(self):
        """Rules: R-PRW-49, R-PRW-52"""
        self.fresh(pr(12, decision="APPROVED", ci="PENDING"))
        saved = self.tj()["review"]
        self.restart()
        self.assertEqual(self.quiet(), [])
        self.assertEqual((self.tj()["review"], self.row()["ci_wait"]), (saved, True))
        notes = self.later(pr(12, decision="APPROVED", ci="SUCCESS"))
        self.assertEqual(self.titles(notes), ["✅ Approved · testorg/widgets#12"])


class Reminders(PrCase):
    def fresh(self, *nodes):
        self.answer()
        self.start()
        return self.later(*nodes)

    def step_to(self, t):
        """Set the fake clock to the instant `t`, wait for the poll there, and return its notifications."""
        before = len(self.sb.calls("gh"))
        self.sb.set_now(t)
        self.sb.settle()
        self.sb.wait_until(lambda: len(self.sb.calls("gh")) > before, "a gh call")
        return self.quiet()

    def test_reminders_count_business_hours_only(self):
        """Rules: R-PRW-53"""
        self.sb.set_now(utc(2026, 3, 6, 16, 30))  # Friday
        node = pr(12, decision="APPROVED")
        self.fresh(node)
        self.assertEqual(self.step_to(utc(2026, 3, 6, 17, 5)), [])  # 29 business minutes
        self.assertEqual(self.step_to(utc(2026, 3, 7, 12, 0)), [])  # Saturday
        self.assertEqual(self.step_to(utc(2026, 3, 9, 9, 29)), [])  # Monday: 58 business minutes in all
        notes = self.step_to(utc(2026, 3, 9, 9, 31))
        self.assertEqual(notes, [("⏰ Approved 1h, not merged · testorg/widgets#12", "Fix the widget", "Glass")])

    def test_a_poll_sends_one_reminder_per_record_however_many_are_due(self):
        """Rules: R-PRW-54"""
        self.fresh(pr(12, decision="CHANGES_REQUESTED"))
        notes = self.later(pr(12, decision="CHANGES_REQUESTED"), dt=16200)  # 4.5 business hours later
        self.assertEqual(self.titles(notes), ["⏰ Changes requested 4h · testorg/widgets#12"])
        self.assertEqual(self.tj()["review"]["reminders_sent"], 4)
        self.assertEqual(self.later(pr(12, decision="CHANGES_REQUESTED"), dt=60), [])
        notes = self.later(pr(12, decision="CHANGES_REQUESTED"), dt=1740)  # the fifth hour
        self.assertEqual(self.titles(notes), ["⏰ Changes requested 5h · testorg/widgets#12"])

    def test_the_interval_is_reminder_business_hours_and_the_hours_shown_are_a_multiple_of_it(self):
        """Rules: R-PRW-54"""
        self.answer()
        self.start({"reminder_business_hours": 0.5})
        self.later(pr(12, ci="FAILURE"))
        self.assertEqual(self.titles(self.later(pr(12, ci="FAILURE"), dt=1800)), ["⏰ CI failing 0.5h · testorg/widgets#12"])
        self.assertEqual(self.titles(self.later(pr(12, ci="FAILURE"), dt=1800)), ["⏰ CI failing 1h · testorg/widgets#12"])
        self.assertEqual(self.tj()["ci"]["reminders_sent"], 2)

    def test_a_dismissed_record_still_reminds_and_each_record_keeps_its_own_clock(self):
        """Rules: R-PRW-55"""
        self.fresh(pr(12, decision="CHANGES_REQUESTED"))
        self.dismiss("review")
        both = pr(12, decision="CHANGES_REQUESTED", ci="FAILURE")
        notes = self.later(both, dt=2400)  # the CI record begins 40 minutes in
        self.assertEqual(self.titles(notes), ["❌ CI failed · testorg/widgets#12"])
        notes = self.later(both, dt=1200)  # the review record's first hour, dismissed or not
        self.assertEqual(self.titles(notes), ["⏰ Changes requested 1h · testorg/widgets#12"])
        notes = self.later(both, dt=2400)  # the CI record's first hour
        self.assertEqual(self.titles(notes), ["⏰ CI failing 1h · testorg/widgets#12"])
        self.assertEqual(self.tj()["review"]["dismissed"], True)

    def test_with_reminders_off_they_are_counted_as_sent_for_every_kind_of_record(self):
        """Rules: R-PRW-56"""
        t = utc(2026, 3, 3, 6)
        self.answer()
        self.start({"hourly_reminders": False})
        self.later(pr(1, decision="CHANGES_REQUESTED"), pr(2, ci="FAILURE"), pr(3, convs=[conv(t)]))
        self.assertEqual(self.later(pr(1, decision="CHANGES_REQUESTED"), pr(2, ci="FAILURE"), pr(3, convs=[conv(t)]),
                                    dt=7200), [])
        self.assertEqual([self.tj(1)["review"]["reminders_sent"], self.tj(2)["ci"]["reminders_sent"],
                          self.tj(3)["comments"]["reminders_sent"]], [2, 2, 2])
        self.cfg()
        self.assertEqual(self.later(pr(1, decision="CHANGES_REQUESTED"), pr(2, ci="FAILURE"), pr(3, convs=[conv(t)]),
                                    dt=60), [])  # nothing is replayed
        notes = self.later(pr(1, decision="CHANGES_REQUESTED"), pr(2, ci="FAILURE"), pr(3, convs=[conv(t)]), dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ Changes requested 3h · testorg/widgets#1",
                                              "⏰ CI failing 3h · testorg/widgets#2",
                                              "⏰ New comments 3h, unread · testorg/widgets#3"])

    def test_a_reminder_interval_of_zero_fails_every_poll_that_works_out_a_reminder(self):
        """Rules: R-PRW-57
        Quirk: R-PRW-57"""
        self.answer(pr(1), pr(2, decision="APPROVED"), pr(3))
        self.start({"reminder_business_hours": 0})  # the seed poll begins PR 2's record and divides by the interval
        self.assertEqual([r["number"] for r in self.prs()], [1])  # the PR listed before the failing one was stepped and saved
        self.assertTrue(os.path.isfile(os.path.join(self.sb.state, pr_key(1), "tracker.json")))
        self.assertEqual(self.tj(2), {})
        self.assertEqual(self.health(), {"enabled": True, "ok": True, "error": "", "last_poll": None})
        self.assertEqual(self.banner(), [])
        self.sb.wait_polls(2)
        self.assertGreaterEqual(len(self.sb.calls("gh")), 3)  # gh is asked again at every tracker poll
        self.assertEqual(len(self.log_lines("poll failed: ZeroDivisionError")), 1)  # logged once for the same error
        self.assertEqual([r["number"] for r in self.prs()], [1])

    def test_reminders_continue_from_the_count_kept_across_a_restart(self):
        """Rules: R-PRW-52, R-PRW-53"""
        self.sb.set_now(utc(2026, 3, 3, 14, 0))
        since = self.sb.now - 3 * 3600 - 10
        self.hand_pr(1, review_rec=rec("approved", since, reminders_sent=2), review="approved")
        self.hand_pr(2, review_rec=rec("approved", since, reminders_sent=3), review="approved")
        self.answer(pr(1, decision="APPROVED"), pr(2, decision="APPROVED"))
        self.cfg()
        self.sb.start_tracker()
        self.assertEqual(self.titles(self.notices()), ["⏰ Approved 3h, not merged · testorg/widgets#1"])
        self.assertEqual([self.tj(n)["review"]["reminders_sent"] for n in (1, 2)], [3, 3])

    def test_the_reminder_count_allows_a_billionth_for_rounding_and_a_negative_interval_sends_none(self):
        """Rules: R-PRW-53"""
        self.sb.set_now(utc(2026, 3, 3, 14, 0))
        self.hand_pr(1, review_rec=rec("approved", self.sb.now - 1080), review="approved")  # 0.3 business hours
        self.answer(pr(1, decision="APPROVED"))
        self.cfg(reminder_business_hours=0.1)
        self.sb.start_tracker()
        self.assertEqual(self.titles(self.notices()), ["⏰ Approved 0.3h, not merged · testorg/widgets#1"])
        self.assertEqual(self.tj(1)["review"]["reminders_sent"], 3)  # a plain floor of 0.3 / 0.1 would give 2
        self.sb.stop_tracker()
        self.sb.reset_calls("osascript")
        self.cfg(reminder_business_hours=-1)
        self.sb.start_tracker()
        self.quiet()
        self.assertEqual((self.notices(), self.health()["ok"], [r["number"] for r in self.prs()]), ([], True, [1]))

    def test_a_record_kept_from_before_a_restart_sends_one_reminder_when_one_is_due(self):
        """Rules: R-PRW-52, R-PRW-54"""
        self.sb.set_now(utc(2026, 3, 3, 14, 0))
        self.hand_pr(12, review_rec=rec("approved", self.sb.now - 3 * 3600 - 10), review="approved")
        self.answer(pr(12, decision="APPROVED"))
        self.cfg()
        self.sb.start_tracker()
        notes = self.notices()
        self.assertEqual(self.titles(notes), ["⏰ Approved 3h, not merged · testorg/widgets#12"])
        self.assertEqual(self.tj()["review"]["reminders_sent"], 3)


class Notifications(PrCase):
    def fresh(self, *nodes):
        self.answer()
        self.start()
        return self.later(*nodes)

    def test_a_reminder_title_says_what_is_still_open(self):
        """Rules: R-PRW-58"""
        t = utc(2026, 3, 3, 6)
        self.fresh(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"))
        notes = self.later(pr(1, decision="APPROVED"), pr(2, decision="CHANGES_REQUESTED"), pr(3, ci="FAILURE"),
                           dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ Approved 1h, not merged · testorg/widgets#1",
                                              "⏰ Changes requested 1h · testorg/widgets#2",
                                              "❌ CI failed · testorg/widgets#3"])
        notes = self.later(pr(1), pr(2), pr(3, ci="FAILURE"), pr(4, convs=[conv(t)]), dt=11)
        self.assertEqual(self.titles(notes), ["💬 1 new comment · testorg/widgets#4"])
        notes = self.later(pr(1), pr(2), pr(3, ci="FAILURE"), pr(4, convs=[conv(t)]), dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ CI failing 1h · testorg/widgets#3",
                                              "⏰ New comments 1h, unread · testorg/widgets#4"])

    def test_the_comment_count_is_written_singular_plural_and_with_a_plus_when_a_window_was_full(self):
        """Rules: R-PRW-58, R-PRW-68"""
        old = utc(2026, 3, 3, 6)
        new = utc(2026, 3, 3, 7)
        self.answer(pr(1, convs=[conv(old)]), pr(2, convs=[conv(old)]), pr(3, convs=[conv(old)]))
        self.start()
        notes = self.later(pr(1, convs=[conv(old), conv(new), conv(new + 1)]),
                           pr(2, convs=[conv(new + i) for i in range(20)], conv_total=25),
                           pr(3, convs=[conv(new)], conv_total=30))
        self.assertEqual(self.titles(notes), ["💬 2 new comments · testorg/widgets#1",
                                              "💬 20+ new comments · testorg/widgets#2",
                                              "💬 1+ new comments · testorg/widgets#3"])
        rows = {r["number"]: (r["new_comments"], r["new_comments_capped"]) for r in self.prs()}
        self.assertEqual(rows, {1: (2, False), 2: (20, True), 3: (1, True)})
        entries = {e["number"]: (e["count"], e["capped"]) for e in self.banner()}
        self.assertEqual(entries, {1: (2, False), 2: (20, True), 3: (1, True)})

    def test_a_floor_that_is_not_after_the_mark_does_not_make_the_count_a_lower_bound(self):
        """Rules: R-PRW-68"""
        old = utc(2026, 3, 3, 6)
        self.answer(pr(1, convs=[conv(old)]))
        self.start()
        notes = self.later(pr(1, convs=[conv(old), conv(old + 60)], conv_total=30))  # the oldest fetched is the mark
        self.assertEqual(self.titles(notes), ["💬 1 new comment · testorg/widgets#1"])
        self.assertEqual(self.row(1)["new_comments_capped"], False)

    def test_the_body_is_the_pr_title_tidied_or_the_repository_and_number_and_long_text_is_cut(self):
        """Rules: R-PRW-59"""
        self.answer()
        self.start()
        long = "word " * 80
        notes = self.later(pr(1, decision="APPROVED", title="  Fix   the\n widget  "),
                           pr(2, decision="APPROVED", title=""),
                           pr(3, decision="APPROVED", title=long))
        self.assertEqual([b for _, b, _ in notes], ["Fix the widget", "testorg/widgets#2", long.strip()[:249].rstrip() + "…"])
        self.assertEqual(self.row(1)["title"], "  Fix   the\n widget  ")  # the row keeps the title as sent
        wide = "testorg/" + "w" * 120
        notes = self.later(pr(1, decision="APPROVED", title="  Fix   the\n widget  "), pr(2, decision="APPROVED", title=""),
                           pr(3, decision="APPROVED", title=long), pr(4, repo=wide, decision="APPROVED"))
        self.assertEqual(len(notes), 1)
        self.assertEqual(len(notes[0][0]), 100)
        self.assertTrue(notes[0][0].startswith("✅ Approved · testorg/www") and notes[0][0].endswith("…"), notes[0][0])

    def test_the_sound_is_the_configured_notification_sound_and_empty_means_the_quiet_script(self):
        """Rules: R-PRW-59"""
        self.answer()
        self.start({"notification_sound": "Frog"})
        self.assertEqual([s for _, _, s in self.later(pr(1, decision="APPROVED"))], ["Frog"])
        self.cfg(notification_sound="")
        self.assertEqual([s for _, _, s in self.later(pr(1, decision="APPROVED"), pr(2, decision="APPROVED"))], [None])
        last = self.sb.calls("osascript")[-1]["argv"]
        self.assertEqual(last[-2:], ["✅ Approved · testorg/widgets#2", "Fix the widget"])

    def test_a_pr_alerts_come_in_the_order_gh_listed_the_prs_and_review_before_ci_for_one_pr(self):
        """Rules: R-PRW-60"""
        notes = self.fresh(pr(20, decision="CHANGES_REQUESTED", ci="FAILURE"), pr(10, decision="APPROVED"))
        self.assertEqual(self.titles(notes), ["✋ Changes requested · testorg/widgets#20",
                                              "❌ CI failed · testorg/widgets#20",
                                              "✅ Approved · testorg/widgets#10"])

    def test_pr_alerts_follow_the_session_alerts_of_the_same_poll(self):
        """Rules: R-PRW-60"""
        self.waiting_session("a")
        self.answer(pr(20))
        self.start()
        notes = self.later(pr(20, decision="CHANGES_REQUESTED", ci="FAILURE"), dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ Task a · waiting 1h", "✋ Changes requested · testorg/widgets#20",
                                              "❌ CI failed · testorg/widgets#20"])

    def test_more_than_three_alerts_become_one_notification_that_counts_the_pr_alerts(self):
        """Rules: R-PRW-60"""
        self.answer()
        self.start()
        notes = self.later(*[pr(i, decision="APPROVED") for i in range(1, 6)])
        self.assertEqual(len(notes), 1)
        title, body, sound = notes[0]
        self.assertEqual((title, sound), ("5 alerts need you", "Glass"))
        self.assertEqual(body, "✅ Approved · testorg/widgets#1; ✅ Approved · testorg/widgets#2; "
                               "✅ Approved · testorg/widgets#3; and 2 more")


class DismissRequests(PrCase):
    """What a Dismiss request must satisfy (the Host, X-Agent-Tracker and Origin checks and the key checks are stage 1's)."""

    def setUp(self):
        super().setUp()
        self.answer(pr(12, decision="APPROVED"))
        self.start()

    def send(self, path, body=b"", headers=None, content_length=True):
        """One POST with exactly these headers (X-Agent-Tracker always); returns (status, parsed JSON body)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.sb.port, timeout=10)
        try:
            conn.putrequest("POST", path)
            conn.putheader("X-Agent-Tracker", "1")
            if content_length:
                conn.putheader("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                conn.putheader(name, value)
            conn.endheaders()
            if body:
                conn.send(body)
            r = conn.getresponse()
            return r.status, json.loads(r.read())
        finally:
            conn.close()

    def test_a_path_that_is_not_a_dismiss_route_answers_404_and_another_action_answers_400(self):
        """Rules: R-PRW-61"""
        for path in ("/api/pr/%s/dismiss/extra" % KEY, "/api/pr/%s" % KEY, "/api/pr//dismiss", "/api/pr/",
                     "/api/pr/%s/dismiss/" % KEY, "/api/prs/%s/dismiss" % KEY):
            with self.subTest(path=path):
                self.assertEqual(self.send(path, b"{}"), (404, {"error": "not found"}))
        for path in ("/api/pr/%s/park" % KEY, "/api/pr/%s/Dismiss" % KEY, "/api/pr/pr-nobody-1/park"):
            with self.subTest(path=path):  # before the body is read and before the PR is looked for
                self.assertEqual(self.send(path, b"{not json"), (400, {"error": "bad action"}))
        self.assertEqual(self.send("/api/pr/%s/dismiss?x=1" % KEY, b'{"dimension": "ci"}'), (200, {"ok": True}))

    def test_a_bad_key_is_refused_before_the_action_and_the_body(self):
        """Rules: R-PRW-61"""
        for key in ("bad", "pr-a..b-1", "cc-abc"):
            with self.subTest(key=key):
                self.assertEqual(self.send("/api/pr/%s/park" % key, b"{not json"), (400, {"error": "bad PR key"}))

    def test_the_body_is_checked_as_for_a_session_command_and_before_the_pr_is_looked_for(self):
        """Rules: R-PRW-61"""
        path, ghost = "/api/pr/%s/dismiss" % KEY, "/api/pr/pr-nobody-1/dismiss"
        for p in (path, ghost):
            for body in (b"{bad", b"\xff", b"nope"):
                with self.subTest(path=p, body=body):
                    self.assertEqual(self.send(p, body), (400, {"error": "body is not JSON"}))
            for body in (b"[]", b"null", b'"x"', b"5"):
                with self.subTest(path=p, body=body):
                    self.assertEqual(self.send(p, body), (400, {"error": "body must be a JSON object"}))
            self.assertEqual(self.send(p, b"", {"Content-Length": "abc"}, content_length=False),
                             (400, {"error": "bad Content-Length"}))
            self.assertEqual(self.send(p, b"", {"Content-Length": "4097"}, content_length=False),
                             (413, {"error": "body too large"}))
        pad = b" " * 4071
        self.assertEqual(self.send(path, b'{"dimension": "ci"' + pad + b"}"), (200, {"ok": True}))  # 4096 bytes

    def test_an_unknown_pr_answers_404_and_a_bad_dimension_400_in_that_order(self):
        """Rules: R-PRW-61"""
        ghost = "/api/pr/pr-nobody-1/dismiss"
        self.assertEqual(self.send(ghost, b'{"dimension": "ci"}'), (404, {"error": "no such PR"}))
        self.assertEqual(self.send(ghost, b'{"dimension": "bogus"}'), (404, {"error": "no such PR"}))
        self.assertEqual(self.send(ghost), (404, {"error": "no such PR"}))  # no body at all
        text = "dimension must be one of review, ci, comments"
        path = "/api/pr/%s/dismiss" % KEY
        for body in (b"", b"{}", b'{"dimension": "x"}', b'{"dimension": "Review"}', b'{"dimension": 3}',
                     b'{"dimension": null}', b'{"dimension": ["review"]}', b'{"dimension": {"a": 1}}',
                     b'{"dimension": true}', b'{"Dimension": "review"}'):
            with self.subTest(body=body):
                self.assertEqual(self.send(path, body), (400, {"error": text}))
        self.assertEqual(self.tj()["review"]["dismissed"], False)  # nothing changed
        self.assertEqual(self.send(path, b'{"dimension": "review", "other": [1]}'), (200, {"ok": True}))
        self.assertEqual(self.tj()["review"]["dismissed"], True)


class Dismissing(PrCase):
    def fresh(self, *nodes):
        self.answer()
        self.start()
        return self.later(*nodes)

    def test_dismissing_review_or_ci_hides_the_entry_but_keeps_the_row_the_reminders_and_the_file_mark(self):
        """Rules: R-PRW-62, R-PRW-55"""
        a, b = pr(1, decision="APPROVED"), pr(2, ci="FAILURE")
        self.fresh(a, b)
        self.assertEqual(self.dismiss("review", 1), (200, {"ok": True}))
        self.assertEqual([(e["number"], e["dimension"]) for e in self.banner()], [(2, "ci")])
        self.assertEqual((self.row(1)["alerting"], self.tj(1)["review"]["dismissed"]), (True, True))
        self.assertEqual(self.tj(2)["ci"]["dismissed"], False)
        notes = self.later(a, b, dt=3600)
        self.assertEqual(self.titles(notes), ["⏰ Approved 1h, not merged · testorg/widgets#1",
                                              "⏰ CI failing 1h · testorg/widgets#2"])
        self.assertEqual([(e["number"], e["dimension"]) for e in self.banner()], [(2, "ci")])
        self.restart()
        self.assertEqual(self.quiet(), [])  # nothing is announced again
        self.assertEqual([(e["number"], e["dimension"]) for e in self.banner()], [(2, "ci")])  # kept across a restart
        self.assertEqual(self.tj(1)["review"]["dismissed"], True)

    def test_dismissing_a_dimension_with_no_record_or_twice_answers_200_and_changes_nothing(self):
        """Rules: R-PRW-62"""
        self.fresh(pr(1, decision="APPROVED"))
        path = os.path.join(self.sb.state, pr_key(1), "tracker.json")
        self.assertEqual(self.dismiss("ci", 1), (200, {"ok": True}))
        self.assertEqual(self.dismiss("comments", 1), (200, {"ok": True}))
        after = read_json(path, {})
        self.assertEqual({k: after[k] for k in ("review", "ci", "comments")},
                         {"review": rec("approved", self.sb.now), "ci": None, "comments": None})
        self.assertEqual(self.dismiss("review", 1), (200, {"ok": True}))
        self.assertEqual(self.dismiss("review", 1), (200, {"ok": True}))
        self.assertEqual(self.tj(1)["review"]["dismissed"], True)

    def test_a_new_record_is_not_dismissed_and_a_held_approvals_dismissal_is_lost_when_it_is_released(self):
        """Rules: R-PRW-63
        Quirk: R-PRW-63"""
        self.fresh(pr(1, decision="APPROVED"))
        self.dismiss("review", 1)
        self.later(pr(1, decision="CHANGES_REQUESTED"))
        self.assertEqual(self.kinds(), [(1, "changes")])
        self.dismiss("review", 1)
        self.later(pr(1))
        self.later(pr(1, decision="CHANGES_REQUESTED"))
        self.assertEqual(self.kinds(), [(1, "changes")])  # begun again after it ended: shown again
        self.later(pr(1, decision="APPROVED", ci="PENDING"))
        self.assertEqual(self.dismiss("review", 1), (200, {"ok": True}))  # the held approval accepts it
        self.assertEqual(self.tj(1)["review"]["dismissed"], True)
        notes = self.later(pr(1, decision="APPROVED", ci="SUCCESS"))
        self.assertEqual(self.titles(notes), ["✅ Approved · testorg/widgets#1"])
        self.assertEqual((self.tj(1)["review"]["dismissed"], self.kinds()), (False, [(1, "approved")]))


    def test_a_dismissal_is_accepted_while_the_watcher_is_off(self):
        """Rules: R-PRW-65"""
        self.fresh(pr(1, decision="APPROVED"))
        self.cfg(pr_watch=False)
        self.eventually(lambda: self.health()["enabled"] is False)
        self.assertEqual(self.dismiss("review", 1), (200, {"ok": True}))
        self.assertEqual(self.tj(1)["review"]["dismissed"], True)

    def test_a_dismissal_made_while_gh_is_being_asked_is_kept(self):
        """Rules: R-PRW-65"""
        node = pr(1, decision="APPROVED")
        self.fresh(node)
        self.gh_rules({"contains": ["graphql"], "stdout": json.dumps(page([node])), "stderr": "", "code": 0, "delay": 6})
        before = len(self.sb.calls("gh"))
        self.sb.advance(11)
        self.sb.wait_until(lambda: len(self.sb.calls("gh")) > before, "gh asked")
        self.assertEqual(self.dismiss("review", 1), (200, {"ok": True}))  # gh is still thinking
        self.sb.settle(60)
        self.assertEqual((self.tj(1)["review"]["dismissed"], self.banner()), (True, []))


class CommentRecords(PrCase):
    OLD, C2, C3 = utc(2026, 3, 3, 6), utc(2026, 3, 3, 7), utc(2026, 3, 3, 8)

    def seeded(self, *convs, number=12, cfg=None):
        self.answer(pr(number, convs=list(convs)))
        self.start(cfg)
        return pr_key(number)

    def test_comments_already_there_at_the_seed_poll_are_read(self):
        """Rules: R-PRW-66, R-PRW-67"""
        self.answer(pr(1, convs=[conv(self.OLD), conv(self.C2)]), pr(2))
        self.start()
        self.assertEqual(self.quiet(), [])
        self.assertEqual((self.tj(1)["comments_mark"], self.tj(1)["comments"]), (self.C2, None))
        self.assertEqual((self.tj(2)["comments_mark"], self.row(1)["new_comments"]), (0.0, 0))

    def test_a_pr_first_seen_later_has_every_comment_new(self):
        """Rules: R-PRW-67"""
        self.answer()
        self.start()
        notes = self.later(pr(12, convs=[conv(self.OLD), conv(self.C2)]))
        self.assertEqual(self.titles(notes), ["💬 2 new comments · testorg/widgets#12"])
        self.assertEqual(self.tj()["comments_mark"], 0.0)

    def test_a_known_pr_alerts_for_comments_made_while_the_tracker_was_down_and_an_old_file_adopts_them(self):
        """Rules: R-PRW-67, R-PRW-69"""
        self.hand_pr(1, mark=self.OLD)
        self.hand_pr(2, mark=None)  # saved by a tracker that had no mark
        both = [conv(self.OLD), conv(self.C2)]
        self.answer(pr(1, convs=both), pr(2, convs=both))
        self.start()
        self.assertEqual(self.titles(self.notices()), ["💬 1 new comment · testorg/widgets#1"])
        self.assertEqual((self.tj(1)["comments"]["kind"], self.tj(1)["comments_mark"]), ("comments", self.OLD))
        self.assertEqual((self.tj(2)["comments"], self.tj(2)["comments_mark"]), (None, self.C2))
        self.later(pr(1, convs=both), pr(2, convs=both + [conv(self.C3)]))
        self.assertEqual(self.row(2)["new_comments"], 1)  # an ordinary poll after the seed

    def edit_file(self, number, **changes):
        """Rewrite one saved tracker.json before the tracker starts (a value of KeyError removes the key)."""
        path = os.path.join(self.sb.state, pr_key(number), "tracker.json")
        doc = read_json(path, {})
        for k, v in changes.items():
            if v is KeyError:
                doc.pop(k, None)
            else:
                doc[k] = v
        write_atomic(path, json.dumps(doc))

    def test_a_saved_file_is_read_leniently(self):
        """Rules: R-PRW-67"""
        since = self.sb.now - 60
        self.hand_pr(1, comments_rec=rec("comments", since), mark=0.0, comment_times=[5.0, "x", True, 9.0, None], comment_floor="abc")
        self.gh_fails()
        self.start()  # gh fails, so the rows still show what was saved
        self.assertEqual((self.row(1)["new_comments"], self.row(1)["new_comments_capped"]), (2, False))

    def test_a_mark_that_is_not_a_number_or_is_missing_is_adopted_and_ends_a_comments_record_silently(self):
        """Rules: R-PRW-67"""
        since = self.sb.now - 60
        for n, bad in ((1, "x"), (2, True), (3, KeyError)):
            self.hand_pr(n, comments_rec=rec("comments", since))
            self.edit_file(n, comments_mark=bad)
        both = [conv(self.OLD), conv(self.C2)]
        self.answer(*[pr(n, convs=both) for n in (1, 2, 3)])
        self.start()
        self.assertEqual((self.notices(), self.banner()), ([], []))
        self.assertEqual([(self.tj(n)["comments_mark"], self.tj(n)["comments"]) for n in (1, 2, 3)], [(self.C2, None)] * 3)

    def test_a_record_with_an_empty_kind_is_no_record(self):
        """Rules: R-PRW-67, R-PRW-28"""
        self.hand_pr(1, review_rec={"kind": "", "since": 1.0, "reminders_sent": 0, "dismissed": False, "held": False})
        self.answer(pr(1, decision="APPROVED"))
        self.start()
        self.assertEqual(self.quiet(), [])  # no record: begun silently at the seed poll (a record of another kind would alert)
        self.assertEqual(self.tj(1)["review"], rec("approved", self.sb.now))

    def test_a_new_comment_alerts_once_and_later_ones_only_raise_the_count(self):
        """Rules: R-PRW-68, R-PRW-66"""
        self.seeded(conv(self.OLD))
        notes = self.later(pr(12, convs=[conv(self.OLD), conv(self.C2)]))
        self.assertEqual(notes, [("💬 1 new comment · testorg/widgets#12", "Fix the widget", "Glass")])
        self.assertEqual((self.row()["new_comments"], self.row()["new_comments_capped"], self.row()["alerting"]),
                         (1, False, True))
        since = self.tj()["comments"]["since"]
        self.assertEqual(self.later(pr(12, convs=[conv(self.OLD), conv(self.C2), conv(self.C3)])), [])
        self.assertEqual(self.row()["new_comments"], 2)
        e = self.banner()[0]
        self.assertEqual((e["dimension"], e["kind"], e["count"], e["capped"]), ("comments", "comments", 2, False))
        self.assertEqual((self.tj()["comments"]["since"], self.tj()["comments_mark"]), (since, self.OLD))
        # a comment made in the same second as the mark is not newer than it
        self.assertEqual(self.later(pr(12, convs=[conv(self.OLD), conv(self.OLD), conv(self.C2), conv(self.C3)])), [])
        self.assertEqual(self.row()["new_comments"], 2)

    def test_deleting_every_new_comment_ends_the_record_silently_with_the_mark_unchanged(self):
        """Rules: R-PRW-68"""
        self.seeded(conv(self.OLD))
        self.later(pr(12, convs=[conv(self.OLD), conv(self.C2)]))
        self.assertEqual(self.later(pr(12, convs=[conv(self.OLD)])), [])
        self.assertEqual((self.tj()["comments"], self.tj()["comments_mark"], self.banner()), (None, self.OLD, []))
        self.assertEqual((self.row()["new_comments"], self.row()["alerting"]), (0, False))

    def test_a_comments_record_reminds_every_business_hour_from_its_alert(self):
        """Rules: R-PRW-70"""
        self.seeded(conv(self.OLD), cfg={"gh_poll_seconds": 1})
        both = pr(12, convs=[conv(self.OLD), conv(self.C2)])
        self.later(both)
        alerted = self.sb.now
        self.assertEqual(self.later(both, dt=3599), [])
        notes = self.later(both, dt=1)
        self.assertEqual(self.titles(notes), ["⏰ New comments 1h, unread · testorg/widgets#12"])
        self.assertEqual(self.sb.now, alerted + 3600)
        self.assertEqual(self.titles(self.later(both, dt=3600)), ["⏰ New comments 2h, unread · testorg/widgets#12"])

    def test_dismissing_comments_marks_what_the_last_poll_saw_as_read_and_a_later_comment_alerts_again(self):
        """Rules: R-PRW-64, R-PRW-69"""
        self.seeded(conv(self.OLD))
        both = [conv(self.OLD), conv(self.C2)]
        self.later(pr(12, convs=both))
        self.answer(pr(12, convs=both + [conv(self.C3)]))  # gh will say so at the next poll; not yet seen
        self.assertEqual(self.dismiss("comments"), (200, {"ok": True}))
        self.assertEqual(self.banner(), [])
        self.assertEqual((self.row()["new_comments"], self.row()["alerting"]), (0, False))
        self.assertEqual((self.tj()["comments"], self.tj()["comments_mark"]), (None, self.C2))
        notes = self.step()
        self.assertEqual(self.titles(notes), ["💬 1 new comment · testorg/widgets#12"])  # only C3 is newer than the mark
        self.dismiss("comments")
        self.assertEqual(self.tj()["comments_mark"], self.C3)
        self.assertEqual(self.later(pr(12, convs=both + [conv(self.C3)]), dt=3600), [])  # a dismissal stops the reminders
        self.answer(pr(12, convs=[conv(self.OLD)]))  # the comments are deleted: the mark never moves back
        self.step()
        self.dismiss("comments")
        self.assertEqual(self.tj()["comments_mark"], self.C3)
