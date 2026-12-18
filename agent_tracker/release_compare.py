"""Asking `gh` for a repository's comparison with the ref production runs, and reading it (06-model-features.md R-MOD-72,
R-MOD-74, R-MOD-80, R-MOD-82). Runs outside the engine lock; touches no tracker state.

  compare(host, repo, ref, branches, projects) -> Compared   `branches` is the default branch kept per repository until
        the tracker restarts (R-MOD-72); a failure to learn it is not kept.
"""
import json
import re
from typing import NamedTuple
from urllib.parse import quote

from . import epics
from .ghpoll import PollError, run_gh

_PR_NUMBER = re.compile(r"\s*\(#[0-9]+\)\s*$")
_PREFIX = re.compile(r"\s*(?:\[[A-Z][A-Z0-9]+-[0-9]+\]\s*(?::\s*)?|[A-Z][A-Z0-9]+-[0-9]+\s*:\s*)")


class Ticket(NamedTuple):
    key: str
    subject: str
    reverted: bool


class Compared(NamedTuple):
    error: str = ""                    # "" when the comparison succeeded
    branch: str = ""
    tickets: tuple = ()                # newest first (R-MOD-74)
    maintenance: int = 0
    truncated: bool = False


class Failure(Exception):
    """A comparison that failed; the text is the card's error."""


def _collapse(text):
    return " ".join(text.split())


def _escape(text):
    return quote(text, safe="-._~")


def _get(host, path, missing):
    """The JSON object `gh --hostname <host> api <path>` answers (R-MOD-80); `missing` is the error for HTTP 404."""
    try:
        status, out, err = run_gh(["gh", "--hostname", host, "api", path])
    except PollError as exc:
        raise Failure(str(exc)) from None
    if status != 0:
        text = _collapse(err + " " + out)[:200]
        if "HTTP 404" in text:
            raise Failure(missing)
        raise Failure("gh api: exit %d: %s" % (status, text))
    try:
        data = json.loads(out)
    except (ValueError, RecursionError):
        raise Failure("gh api: output was not JSON") from None
    if not isinstance(data, dict):
        raise Failure("gh api: output was not an object")
    return data


def subject(first_line):
    """R-MOD-74: the first line without a trailing `(#<number>)` and then one leading key prefix; the whole line when nothing
    is left."""
    text = _PR_NUMBER.sub("", first_line)
    prefix = _PREFIX.match(text)
    text = (text[prefix.end():] if prefix else text).strip()
    return text or first_line


def summarise(data, projects):
    """(tickets newest first, maintenance count, truncated) of a compare answer (R-MOD-74)."""
    commits = data.get("commits")
    commits = commits if isinstance(commits, list) else []
    newest, maintenance = {}, 0               # key -> (index, subject); key -> reverted
    reverted = {}
    for index, entry in enumerate(commits):
        commit = entry.get("commit") if isinstance(entry, dict) else None
        message = commit.get("message") if isinstance(commit, dict) else None
        if message is None or message == "":
            maintenance += 1
            continue
        first = message.split("\n", 1)[0]
        found = epics.ticket_keys(first, projects)
        if not found:
            maintenance += 1
            continue
        key = found[0]
        newest[key] = (index, subject(first))
        reverted[key] = reverted.get(key, False) or message.startswith('Revert "')
    tickets = tuple(Ticket(key, newest[key][1], reverted[key]) for key in sorted(newest, key=lambda k: -newest[k][0]))
    total = data.get("total_commits")
    truncated = isinstance(total, int) and not isinstance(total, bool) and total > len(commits)
    return tickets, maintenance, truncated


def compare(host, repo, ref, branches, projects):
    try:
        branch = branches.get(repo)
        if branch is None:
            learned = _get(host, "repos/" + repo, "repo %s not found" % repo).get("default_branch")
            if not isinstance(learned, str) or not learned:
                raise Failure("GitHub gave no default branch for %s" % repo)
            branch = branches[repo] = learned
        path = "repos/%s/compare/%s...%s" % (repo, _escape(ref), _escape(branch))
        data = _get(host, path, "ref %s not found in %s" % (ref, repo))
        return Compared("", branch, *summarise(data, projects))
    except Failure as exc:
        return Compared(str(exc))
    except Exception as exc:                          # an answer the rules do not handle makes the comparison fail
        return Compared("unexpected gh result: %s" % (exc,))
