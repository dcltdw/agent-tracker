"""Generated dashboard fixtures: a sandbox world with sessions in every section, PRs in every group, banners and cards.

Shared by the dashboard conformance tests and make_screenshots.py. Everything is invented data (testorg/widgets,
ECHO-123, octocat, Ada) written the way the tracker's own inputs are: hand-written session folders, canned answers
for the fake `gh`, `acli` and `opencode`, and hand-written `briefing.json` and `standup.json`. Nothing here imports
the implementation.

Why session folders are written by hand and not made through the hooks or the HTTP interface: a session in a given
section needs a given wait length, a given kind and a given priority at the fake clock's instant, and some states
(a cleanup row that was flagged hours ago, a session parked with a tab number) take many hook events spread over
simulated hours to reach. The folder layout is the input format that the earlier stages specify and test, so writing
it is the same as the tracker's own writes. The states a real tracker cannot produce at all (an empty or failed
card beside a full page) are served from a hand-made snapshot instead (states_snapshot).
"""
import json
import os
import calendar
from datetime import datetime, timezone

from .sandbox import DEFAULT_NOW, Sandbox, SessionProc, write_atomic

REPO = "testorg/widgets"
OTHER = "testorg/gadgets"
HOUR = 3600.0
MS = 1000


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def at(hh, mm=0, day=3):
    """Epoch seconds of `hh:mm` UTC on 2026-03-<day> (the sandbox's clock starts at 10:00 on the 3rd)."""
    return float(calendar.timegm((2026, 3, day, hh, mm, 0)))


# ------------------------------------------------------------------------------------------------ sessions
def put_session(sb, sid, state="waiting", kind="turn-ended", since=None, title="", prompt="", needs="", summary="",
                directory="/work/widgets", priority="medium", parked=False, lifecycle="active", tab=None,
                orphan_reason="", done_at=None, proc=None, tty=None):
    """A hand-written Claude Code session. `tab` (a number) needs a live process: pass `proc` (a SessionProc) and `tty`."""
    key = "cc-" + sid
    d = os.path.join(sb.state, key)
    os.makedirs(d, exist_ok=True)
    since = sb.now if since is None else since
    facts = {"harness": "cc", "session_id": sid, "state": state, "kind": kind, "since": since, "dir": directory,
             "prompt": prompt or title, "needs": needs, "updated": since, "seq_ns": 1,
             "pid": proc.pid if proc else None, "pid_start": "", "title_off": bool(proc)}
    write_atomic(os.path.join(d, "facts.json"), json.dumps(facts))
    if title:
        write_atomic(os.path.join(d, "title.txt"), title + "\n")
    if summary:
        write_atomic(os.path.join(d, "summary.txt"), summary + "\n")
    tracker = {"first_seen": since, "priority": priority, "parked": parked, "lifecycle": lifecycle,
               "orphan_reason": orphan_reason, "done_at": done_at, "tab_no": tab, "last_state": state,
               "waiting_since": since if state == "waiting" else None}
    write_atomic(os.path.join(d, "tracker.json"), json.dumps(tracker))
    if proc and tty:
        sb.ps(proc.pid, tty=tty)
    return key


def add_sessions(sb, tab_numbers=True):
    """Sessions in every section (and an OpenCode one); returns the keys by short name."""
    keys = {}
    p1, p2, p4, p6 = (SessionProc(sb) for _ in range(4)) if tab_numbers else (None,) * 4
    keys["high_wait"] = put_session(
        sb, "highwait", title="Fix the widget loader", priority="high", since=at(8, 42), needs="Shall I open the PR now?",
        summary="Retry logic added and the loader tests pass.", prompt="Fix the widget loader so it retries once.\n"
        "Keep the public API as it is.", tab=1 if tab_numbers else None, proc=p1, tty="ttys001")
    keys["high_run"] = put_session(
        sb, "highrun", state="running", kind=None, title="Refactor the image gallery", priority="high",
        since=at(9, 50), tab=2 if tab_numbers else None, proc=p2, tty="ttys002", directory="/work/gallery")
    keys["med_perm"] = put_session(
        sb, "medperm", kind="permission", title="Migrate the checkout form", since=at(9, 20),
        needs="Allow edit of checkout.py?", tab=4 if tab_numbers else None, proc=p4, tty="ttys004",
        directory="/work/checkout")
    keys["med_bg"] = put_session(
        sb, "medbg", state="running", kind="background", title="Run the nightly import", since=at(9, 30),
        tab=6 if tab_numbers else None, proc=p6, tty="ttys006", directory="/work/import")
    keys["low_wait"] = put_session(sb, "lowwait", title="Tidy the README", priority="low", since=at(9, 55),
                                   needs="Anything else to tidy?", directory="/work/docs")
    keys["cleanup"] = put_session(
        sb, "cleanup1", title="Spike a caching layer", since=at(4, 0), lifecycle="orphan",
        orphan_reason="no reply after 4 business hours", directory="/work/cache")
    keys["parked"] = put_session(sb, "parked1", title="Investigate the flaky test", parked=True, since=at(9, 0),
                                 directory="/work/tests")
    keys["done"] = put_session(sb, "done1", state="ended", kind=None, title="Ship the retry fix", lifecycle="done",
                               since=at(9, 15), done_at=at(9, 30), directory="/work/widgets")
    return keys


def teach_opencode(sb):
    """One waiting OpenCode session, so the page shows the OpenCode badge and the service counts as reachable."""
    now = sb.now
    session = {"id": "ses_abc123", "title": "Update the docs",
               "time": {"created": int((now - 1000) * MS), "updated": int((now - 400) * MS),
                        "idle": int((now - 300) * MS)},
               "location": {"directory": "/work/docs"}}
    rules = [
        {"contains": ["/api/session/active"], "stdout": json.dumps({"data": {}})},
        {"contains": ["/api/form"], "stdout": json.dumps({"location": {}, "data": []})},
        {"contains": ["/api/permission/request"], "stdout": json.dumps({"location": {}, "data": []})},
        {"contains": ["ses_abc123/message", "type=user"],
         "stdout": json.dumps({"data": [{"type": "user", "text": "Update the docs for the loader"}]})},
        {"contains": ["ses_abc123/message", "type=assistant"],
         "stdout": json.dumps({"data": [{"type": "assistant", "content": [{"type": "text",
                                                                          "text": "Shall I also update the changelog?"}]}]})},
        {"contains": ["/api/session?parentID=null&limit=100"],
         "stdout": json.dumps({"data": [session], "cursor": {"next": None}})},
        {"contains": ["/api/session/"], "stdout": "", "stderr": "404 not found", "code": 1},
    ]
    write_atomic(os.path.join(sb.test, "fakes", "opencode.json"), json.dumps(rules))


# ------------------------------------------------------------------------------------------------ pull requests
def pr_node(number, repo=REPO, title="Fix the widget", draft=False, decision="REVIEW_REQUIRED", ci="SUCCESS",
            comments=(), updated=None):
    """A GraphQL node as the fake `gh` answers it; `comments` are (login, epoch) human conversation comments."""
    nodes = [{"createdAt": iso(t), "author": {"login": login, "__typename": "User"}} for login, t in comments]
    return {"id": "PR_%d" % number, "number": number, "title": title,
            "url": "https://example.test/%s/pull/%d" % (repo, number), "isDraft": draft,
            "updatedAt": iso(updated if updated is not None else DEFAULT_NOW - 2 * HOUR), "reviewDecision": decision,
            "repository": {"nameWithOwner": repo},
            "comments": {"totalCount": len(nodes), "nodes": nodes},
            "reviews": {"totalCount": 0, "nodes": []},
            "commits": {"nodes": [{"commit": {"oid": "abc%d" % number,
                                              "statusCheckRollup": {"state": ci} if ci else None}}]}}


def gh_pages(sb, *nodes):
    """Every `gh` GraphQL call answers one complete page holding these PRs."""
    page = {"data": {"viewer": {"login": "octocat"},
                     "search": {"issueCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": list(nodes)}}}
    path = os.path.join(sb.test, "fakes", "gh.json")
    rules = [r for r in _read(path) if "graphql" not in r.get("contains", [])]
    rules.insert(0, {"contains": ["graphql"], "stdout": json.dumps(page), "stderr": "", "code": 0})
    write_atomic(path, json.dumps(rules))


def gh_fails(sb, stderr="not logged in", code=4):
    """Every `gh` GraphQL call fails with this error from now on."""
    path = os.path.join(sb.test, "fakes", "gh.json")
    rules = [r for r in _read(path) if "graphql" not in r.get("contains", [])]
    rules.insert(0, {"contains": ["graphql"], "stdout": "", "stderr": stderr, "code": code})
    write_atomic(path, json.dumps(rules))


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def seed_prs():
    """The PRs of the first (seed) poll: one each in Approved and Changes requested, two in CI failed."""
    return [
        pr_node(101, title="Add retry to the widget loader", decision="APPROVED", ci="SUCCESS"),
        pr_node(102, title="Rename the gallery props", decision="CHANGES_REQUESTED", ci="PENDING"),
        pr_node(103, repo=OTHER, title="Cache the product list", decision="REVIEW_REQUIRED", ci="FAILURE"),
        pr_node(104, repo=OTHER, title="Fix the pagination bug", decision="APPROVED", ci="FAILURE"),
    ]


def later_prs():
    """The seed PRs plus three first seen after it: an approval held for pending CI, one with two new comments, a draft."""
    return seed_prs() + [
        pr_node(105, title="Bump the toolchain", decision="APPROVED", ci="PENDING"),
        pr_node(106, title="Document the loader options", decision="REVIEW_REQUIRED", ci="SUCCESS",
                comments=[("ada", DEFAULT_NOW - 3000), ("ada", DEFAULT_NOW - 2000)]),
        pr_node(107, repo=OTHER, title="Draft: plan the gallery rewrite", draft=True, ci="SUCCESS"),
    ]


# ------------------------------------------------------------------------------------------------ model features
BRIEFING_LINES = ["- **Widgets platform:** Merge the loader PR (you); the gallery refactor is waiting on a review.",
                  "- **Docs:** Finish the README tidy.",
                  "Nothing blocked."]
STANDUP_LINES = ["- **895: Widgets platform:** Widget loading now retries once.",
                 "- **Agent tracker:** Added a recap to the dashboard.",
                 "Waiting on others: nothing."]


def write_briefing(sb, lines=BRIEFING_LINES, **kw):
    state = {"attempts": 1, "covers_from": None, "day": "2026-03-03", "error": "", "lines": list(lines),
             "next_attempt_at": None, "refreshed_at": None, "started_at": None, "status": "ok",
             "written_at": at(9, 0)}
    state.update(kw)
    write_atomic(os.path.join(sb.state, "briefing.json"), json.dumps(state))


def write_standup(sb, lines=STANDUP_LINES, **kw):
    state = {"attempts": 1, "covers_from": at(11, 0, day=2), "day": "2026-03-03", "error": "", "error_at": None,
             "jira_error": "", "lines": list(lines), "next_attempt_at": None, "ok_at": at(9, 15), "refreshed": False,
             "status": "ok"}
    state.update(kw)
    write_atomic(os.path.join(sb.state, "standup.json"), json.dumps(state))


def teach_release_card(sb, ref="v1.2.3"):
    """A card for testorg/widgets with two ticket lines (one with an agent note, one reverted) and one maintenance commit."""
    compare = {"status": "ahead", "total_commits": 4, "commits": [
        {"sha": "0" * 40, "commit": {"message": "ECHO-123: Load widgets (#4)"}},
        {"sha": "0" * 40, "commit": {"message": "chore: bump the toolchain (#5)"}},
        {"sha": "0" * 40, "commit": {"message": "ECHO-124: Retry the gallery fetch (#6)"}},
        {"sha": "0" * 40, "commit": {"message": 'Revert "ECHO-124: Retry the gallery fetch"'}}]}
    sb.answer("gh", ["api repos/%s/compare/" % REPO], stdout=json.dumps(compare))
    sb.answer("gh", ["api repos/%s" % REPO], stdout=json.dumps({"default_branch": "main"}))
    for key, title in (("ECHO-123", "Widget loader"), ("ECHO-124", "Gallery fetch retry")):
        sb.answer("acli", ["view %s " % key], stdout=json.dumps(
            {"key": key, "fields": {"summary": title, "issuetype": {"hierarchyLevel": 0}}}))
    write_atomic(os.path.join(sb.state, "release-notes.json"), json.dumps(
        {"notes": {"ECHO-123": {"epoch": at(8, 0), "session": "cc-done1", "text": "Widgets now load faster.",
                                "written_at": "2026-03-03T08:00:00+00:00"}},
         "prod": {REPO: {"ref": ref, "set_at": at(8, 30, day=2)}}}))


def add_pending_digest(sb):
    """A work-log file for a past month with no digest, so the monthly-digest banner shows."""
    os.makedirs(sb.worklog, exist_ok=True)
    write_atomic(os.path.join(sb.worklog, "2026-02.md"), "# Work log: February 2026\n\n## 2026-02-27 (Fri)\n"
                 "- 14:00 · Widget loader (ECHO-123): Wrote the retry.\n")


# ------------------------------------------------------------------------------------------------ the whole world
FULL_CONFIG = {"pr_watch": True, "gh_poll_seconds": 10, "briefing": True, "standup_recap": True,
               "release_notes": [{"repo": REPO}], "standup_jira_projects": ["ECHO"], "digest_reminder": True,
               "tab_titles": True}


def build_full(sb, config=None, with_later_prs=True, release=True, app=None, briefing=None, standup=None):
    """Everything on the dashboard at once, then start the tracker. Returns the session keys by name.

    The PR watcher sees the seed PRs at its first poll and (when `with_later_prs`) the later ones at its next: the clock is
    moved 11 seconds, so the comments alert and the new draft appear."""
    sb.answer("osascript", [], stdout="")
    keys = add_sessions(sb)
    teach_opencode(sb)
    gh_pages(sb, *seed_prs())
    write_briefing(sb, **(briefing or {}))
    write_standup(sb, **(standup or {}))
    if release:
        teach_release_card(sb)
    add_pending_digest(sb)
    cfg = dict(FULL_CONFIG)
    if not release:
        cfg["release_notes"] = []
    cfg.update(config or {})
    sb.write_config(cfg)
    sb.start_tracker(app=app)
    if with_later_prs:
        gh_pages(sb, *later_prs())
        before = len(sb.calls("gh"))
        sb.advance(11)
        sb.settle()
        sb.wait_until(lambda: len(sb.calls("gh")) > before + 0 and len(sb.api_state()["prs"]) >= 7, "later PRs shown", 30)
    return keys


# ------------------------------------------------------------------------------------------------ synthetic snapshots
# Complete `GET /api/state` bodies built by hand, for tests that put the page in a state no real tracker would be easy to
# put in (served by harness/dashboard_stub.py). Every member the page reads is always present.
NOW = DEFAULT_NOW


def srow(key="cc-a1", section="medium", state="waiting", **kw):
    """One `sessions` member. Defaults: a waiting, turn-ended, active session of medium priority with every text field set."""
    priority = section if section in ("high", "medium", "low") else "medium"
    r = {"key": key, "harness": "oc" if key.startswith("oc-") else "cc", "title": "Fix the widget loader", "state": state,
         "kind": "turn-ended" if state == "waiting" else None, "lifecycle": "done" if section == "done" else
         ("orphan" if section == "cleanup" else "active"), "priority": priority, "tab_no": None,
         "parked": section == "parked", "section": section,
         "waiting_since": NOW - 1800 if state == "waiting" else None,
         "business_wait_seconds": 1800.0 if state == "waiting" else None,
         "wall_wait_seconds": 1800.0 if state == "waiting" else None, "summary": "", "needs": "", "prompt": "",
         "dir": "/work/widgets", "resume": "cd /work/widgets && claude --resume " + key[3:],
         "orphan_reason": "", "done_at": NOW - 600 if section == "done" else None, "updated": NOW - 1800}
    r.update(kw)
    return r


def prow(number=12, group="awaiting", repo=REPO, **kw):
    """One `prs` member."""
    r = {"key": "pr-%s-%d" % (repo.replace("/", "-"), number), "group": group, "repo": repo, "number": number,
         "title": "Fix the widget", "url": "https://example.test/%s/pull/%d" % (repo, number), "draft": group == "draft",
         "review": {"approved": "approved", "changes": "changes"}.get(group, "pending"),
         "ci": "failed" if group == "ci_failed" else "passed", "updated": NOW - 7200, "alerting": False, "ci_wait": False,
         "new_comments": 0, "new_comments_capped": False}
    r.update(kw)
    return r


def bentry(kind="approved", number=12, repo=REPO, **kw):
    """One `banner` member for a PR."""
    dim = {"ci_failed": "ci", "comments": "comments"}.get(kind, "review")
    key = "pr-%s-%d" % (repo.replace("/", "-"), number)
    e = {"id": "%s:%s" % (key, dim), "key": key, "dimension": dim, "kind": kind, "repo": repo, "number": number,
         "title": "Fix the widget", "url": "https://example.test/%s/pull/%d" % (repo, number), "since": NOW - 3600,
         "business_seconds": 3600.0}
    if kind == "comments":
        e.update(count=2, capped=False)
    e.update(kw)
    return e


def card(**kw):
    """One `release_notes` member: a loaded card with two tickets and one maintenance commit."""
    c = {"repo": REPO, "name": "widgets", "ref": "v1.2.3", "set_at": NOW - 86400, "checked_at": NOW, "error": "",
         "branch": "main", "loaded": True,
         "tickets": [{"key": "ECHO-124", "title": "Gallery fetch retry", "note": "", "reverted": True},
                     {"key": "ECHO-123", "title": "Widget loader", "note": "Widgets now load faster.",
                      "reverted": False}],
         "maintenance": 1, "truncated": False, "copy": "widgets: not yet in prod (prod at v1.2.3)\nECHO-124  Gallery"}
    c.update(kw)
    return c


def briefing_view(**kw):
    b = {"enabled": True, "day": "2026-03-03", "lines": list(BRIEFING_LINES), "status": "ok", "error": "",
         "written_at": NOW - 3600, "refreshed_at": None, "running": False}
    b.update(kw)
    return b


def standup_view(**kw):
    s = {"enabled": True, "lines": list(STANDUP_LINES), "status": "ok", "error": "", "jira_error": "",
         "covers_from": NOW - 86400, "ok_at": NOW - 2700, "refreshed": False, "running": False, "fresh": True,
         "business_day": True, "recap_time": "10:45"}
    s.update(kw)
    return s


def snapshot(sessions=(), prs=(), banner=(), cards=(), briefing=None, standup=None, digest=(), pr_enabled=True,
             oc_reachable=True, oc_error="", last_poll=None, pr_ok=True, pr_error="", now=NOW, waiting_count=None, **kw):
    """A whole snapshot. Briefing and standup default to switched off, so a test sees only what it asked for."""
    sessions = list(sessions)
    s = {"now": now, "waiting_count": waiting_count if waiting_count is not None else
         len([r for r in sessions if r["section"] in ("high", "medium", "low") and r["state"] == "waiting"]),
         "sessions": sessions,
         "health": {"last_poll": now if last_poll is None else last_poll, "oc_reachable": oc_reachable,
                    "oc_error": oc_error, "poll_seconds": 5},
         "digest": list(digest),
         "briefing": briefing or briefing_view(enabled=False, lines=[], status="", written_at=None),
         "standup": standup or standup_view(enabled=False, lines=[], status="", covers_from=None, ok_at=None,
                                             fresh=False),
         "release_notes": list(cards), "prs": list(prs), "banner": list(banner),
         "pr_health": {"enabled": pr_enabled, "ok": pr_ok, "error": pr_error, "last_poll": now}}
    s.update(kw)
    return s


def full_snapshot():
    """Every kind of row, badge, banner and card the page can draw, in one snapshot."""
    sessions = [
        srow("cc-hw", "high", title="Fix the widget loader", tab_no=1, needs="Shall I open the PR now?",
             summary="Retry logic added and the loader tests pass.", prompt="Fix the widget loader so it retries once.",
             business_wait_seconds=3600.0, wall_wait_seconds=4680.0),
        srow("cc-hr", "high", state="running", title="Refactor the image gallery", tab_no=2, updated=NOW - 600),
        srow("cc-mp", "medium", kind="permission", title="Migrate the checkout form", tab_no=4,
             needs="Allow edit of checkout.py?"),
        srow("oc-ses_abc123", "medium", title="Update the docs", resume="opencode --session ses_abc123"),
        srow("cc-mb", "medium", state="running", kind="background", title="Run the nightly import", tab_no=6),
        srow("cc-lw", "low", title="Tidy the README"),
        srow("cc-cl", "cleanup", title="Spike a caching layer", orphan_reason="no reply after 4 business hours"),
        srow("cc-pk", "parked", title="Investigate the flaky test", tab_no=8),
        srow("cc-dn", "done", state="ended", title="Ship the retry fix"),
    ]
    prs = [prow(101, "approved", alerting=True, title="Add retry to the widget loader"),
           prow(105, "approved", ci_wait=True, ci="pending", title="Bump the toolchain"),
           prow(102, "changes", alerting=True, ci="pending", title="Rename the gallery props"),
           prow(103, "ci_failed", repo=OTHER, alerting=True, title="Cache the product list"),
           prow(104, "ci_failed", repo=OTHER, review="approved", alerting=True, title="Fix the pagination bug"),
           prow(106, "awaiting", alerting=True, new_comments=2, title="Document the loader options"),
           prow(107, "draft", repo=OTHER, title="Draft: plan the gallery rewrite")]
    banner = [bentry("approved", 101), bentry("changes", 102), bentry("comments", 106), bentry("ci_failed", 103, OTHER)]
    return snapshot(sessions, prs, banner, [card(), card(repo=OTHER, name="gadgets", ref="", set_at=None, loaded=False, tickets=[], maintenance=0, copy="", branch="")], briefing_view(), standup_view(),
                    digest=[{"month": "2026-02", "label": "February 2026",
                             "command": "~/.agent-tracker/app/bin/worklog-digest 2026-02"}])


def states_snapshot():
    """The states the full page does not show: an idle (grey) tab badge, a prompt to open, empty sections, no open PRs, a
    card without a prod ref, one still checking, one with an error and one up to date, no briefing yet, a recap being
    written after a failed attempt, a Delete button, and a tracker that stopped polling two minutes ago."""
    sessions = [
        srow("cc-s1", "medium", title="Review the loader change", tab_no=3, needs="Is the retry count right?",
             summary="Two files changed.", prompt="Review the loader change.\nCheck the retry count."),
        srow("cc-s2", "parked", title="Investigate the flaky test", tab_no=8),
        srow("cc-s3", "cleanup", title="Spike a caching layer", orphan_reason="no reply after 4 business hours"),
        srow("cc-s4", "done", state="ended", title="Ship the retry fix"),
    ]
    cards = [card(name="widgets", ref="", set_at=None, loaded=False, tickets=[], maintenance=0, copy=""),
             card(repo="testorg/gadgets", name="gadgets", ref="v2.0.0", loaded=False, tickets=[], maintenance=0, copy=""),
             card(repo="testorg/tools", name="tools", ref="v3.1.0", loaded=False, tickets=[], maintenance=0, copy="",
                  error="gh api compare: exit 1: HTTP 404: Not Found"),
             card(repo="testorg/docs", name="docs", ref="v1.0.0", tickets=[], maintenance=0, copy="")]
    return snapshot(sessions, [], [], cards, briefing_view(lines=[], written_at=None),
                    standup_view(running=True, status="retry", error="claude exited 1: not logged in", lines=[]),
                    last_poll=NOW - 120)
