"""Asking GitHub (R-PRW-01 to R-PRW-15): run `gh` once per page, read the answer, say whether the poll is complete.

`poll(host)` is called in the collect phase, outside the engine lock, and returns a `GhResult`; it touches no tracker state.
"""
import json
import os
import re
import signal
import subprocess
from dataclasses import dataclass, field

from . import keys
from .prread import Skip, read_node

QUERY = ('query($cursor:String){ viewer{login} search(query:"is:pr is:open author:@me", type:ISSUE, first:100, '
         'after:$cursor){ issueCount pageInfo{hasNextPage endCursor} nodes{ ... on PullRequest { id number title url '
         'isDraft updatedAt reviewDecision repository{nameWithOwner} comments(last:20){totalCount nodes{createdAt '
         'author{login __typename}}} reviews(last:20){totalCount nodes{state submittedAt bodyText author{login '
         '__typename} comments{totalCount}}} commits(last:1){nodes{commit{oid statusCheckRollup{state}}}} } } } }')
MAX_PAGES = 10
RUN_SECONDS = 30.0         # real time one `gh` run may take (R-PRW-07)


class PollError(Exception):
    """The poll failed or is incomplete; the text is the error shown to the user."""


@dataclass
class GhResult:
    error: str = ""                                        # "" when the poll is complete (R-PRW-13)
    observations: dict = field(default_factory=dict)       # PR key -> observation, in the order `gh` listed them

    @property
    def complete(self):
        return not self.error


def _collapse(text):
    return re.sub(r"\s+", " ", text).strip()


def run_gh(argv):
    """(status, stdout, stderr) of one `gh` run; PollError when it cannot run or lasts over 30 seconds (R-PRW-04, 05, 07)."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
    except (OSError, ValueError) as exc:
        raise PollError("gh failed to run: %s" % (exc,)) from None
    try:
        stdout, stderr = proc.communicate(timeout=RUN_SECONDS)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        raise PollError("gh failed to run: %s" % (subprocess.TimeoutExpired(argv, RUN_SECONDS),)) from None
    return proc.returncode, stdout, stderr


def _graphql_errors(errors):
    """`GraphQL errors: <messages>` for a non-empty `errors` (R-PRW-08); anything odder raises into R-PRW-11."""
    if isinstance(errors, str):
        messages = [errors]
    elif isinstance(errors, list):
        messages = [e if isinstance(e, str) else (e.get("message") if isinstance(e, dict) else None) for e in errors]
        messages = [m if isinstance(m, str) else "" for m in messages]
    else:
        raise TypeError("errors is %r" % (errors,))
    return "GraphQL errors: " + "; ".join(messages)[:200]


def _read_page(out, first, viewer, observations):
    """One page's JSON: apply R-PRW-06 to R-PRW-10 and read its nodes into `observations`. Returns
    (viewer, issueCount or None, next cursor or None)."""
    status, stdout, stderr = out
    if status != 0:
        raise PollError("gh api graphql: exit %s: %s" % (status, _collapse(stderr + " " + stdout)[:200]))
    try:
        answer = json.loads(stdout)
    except (ValueError, RecursionError):
        raise PollError("gh api graphql: output was not JSON") from None
    if not isinstance(answer, dict):
        raise PollError("gh result is not an object")
    if answer.get("errors"):
        raise PollError(_graphql_errors(answer["errors"]))
    data = answer.get("data")
    search = data.get("search") if isinstance(data, dict) else None
    nodes = search.get("nodes") if isinstance(search, dict) else None
    if not isinstance(nodes, list):
        raise PollError("gh result has no search results")
    count = None
    if first:
        view = data.get("viewer")
        viewer = view.get("login") if view is not None else None
        if not isinstance(viewer, str) or not viewer:
            raise PollError("gh result has no viewer login")
        count = search.get("issueCount")
        if not isinstance(count, int) or isinstance(count, bool):
            raise PollError("gh result has no issueCount")
    info = search.get("pageInfo")
    cursor = None
    if isinstance(info, dict) and info.get("hasNextPage") is True:
        cursor = info.get("endCursor")
        if not isinstance(cursor, str) or not cursor:
            raise PollError("gh result has another page but no cursor")
    for node in nodes:
        try:
            obs = read_node(node, viewer)
        except Skip:
            continue
        observations[keys.pr_key(obs["repo"], obs["number"])] = obs       # a later copy replaces, the place stays (R-PRW-15)
    return viewer, count, cursor


def poll(host):
    """Ask for every open PR of the user, a page at a time. Never raises: a failure is a result with an error (R-PRW-12:
    nothing read before it is kept)."""
    base = ["gh", "--hostname", host, "api", "graphql", "-f", "query=" + QUERY]
    observations, viewer, count, cursor = {}, None, None, None
    try:
        for page in range(MAX_PAGES):
            argv = base if cursor is None else base + ["-f", "cursor=" + cursor]
            viewer, found, cursor = _read_page(run_gh(argv), page == 0, viewer, observations)
            if page == 0:
                count = found
            if cursor is None:
                break
        else:
            raise PollError("incomplete PR list: more than 10 pages")
    except PollError as exc:
        return GhResult(error=str(exc))
    except Exception as exc:                     # R-PRW-11: the failure text depends on the interpreter
        return GhResult(error="unexpected gh result: %s" % (exc,))
    if len(observations) != count:
        return GhResult(error="incomplete PR list: collected %d of %d PRs" % (len(observations), count))
    return GhResult(observations=observations)
