"""Reading one GraphQL node as a PR observation (R-PRW-14 to R-PRW-26).

`read_node(node, viewer)` returns the observation as a plain dict (the `last` of a PR's tracker.json) or raises `Skip`
when the node cannot be read as a PR (it then counts as a missing PR, R-PRW-13). A `nameWithOwner` that is present but
not text raises `Unexpected`: it fails the whole poll (R-PRW-14, a quirk).
"""
from datetime import datetime, timezone

GITHUB_TIME = "%Y-%m-%dT%H:%M:%SZ"


class Skip(Exception):
    """The node cannot be read as a PR."""


class Unexpected(Exception):
    """An answer the rules do not name (R-PRW-11)."""


def parse_time(text):
    """Epoch seconds of a time in the form GitHub sends; Skip for anything else (R-PRW-14)."""
    if not isinstance(text, str):
        raise Skip("not a time")
    try:
        return datetime.strptime(text, GITHUB_TIME).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        raise Skip("not a time") from None


def _member(value, name):
    """`value[name]` for an object, None for anything else."""
    return value.get(name) if isinstance(value, dict) else None


def _text(value):
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def _number(value):
    """A PR number: a number, or text of digits; a fraction is cut to its whole part (R-PRW-14)."""
    if isinstance(value, bool) or value is None:
        raise Skip("no number")
    try:
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            return int(value)
    except (ValueError, OverflowError):
        pass
    raise Skip("no number")


def _list(parent, name):
    """The list `parent[name]` ([] when missing or null); Skip when it is there and not a list (R-PRW-14)."""
    if parent is not None and not isinstance(parent, dict):
        raise Skip("%s is not an object" % name)
    value = None if parent is None else parent.get("nodes")
    if value is None:
        return []
    if not isinstance(value, list):
        raise Skip("%s.nodes is not a list" % name)
    return value


def _is_human(author, viewer):
    """R-PRW-22: a comment is human unless its author is a Bot or the viewer; a deleted account (no author) is human."""
    if not isinstance(author, dict):
        return True
    return author.get("__typename") != "Bot" and author.get("login") != viewer


def _total(section):
    total = _member(section, "totalCount")
    return total if isinstance(total, int) and not isinstance(total, bool) else None


def _review_state(node, reviews):
    """R-PRW-17 to R-PRW-20: `review` of the PR."""
    decision = node.get("reviewDecision")
    if decision == "APPROVED":
        return "approved"
    if decision == "CHANGES_REQUESTED":
        return "changes"
    if decision is not None:
        return "pending"
    verdicts = {}
    for review in reviews:
        state = _member(review, "state")
        submitted = _member(review, "submittedAt")
        if not isinstance(submitted, str) or state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            continue
        author = _member(_member(review, "author"), "login")
        held = verdicts.get(author)
        if held is None or submitted >= held[0]:       # on a tie the one later in the list
            verdicts[author] = (submitted, state)
    states = {state for _when, state in verdicts.values()}
    if "CHANGES_REQUESTED" in states:
        return "changes"
    return "approved" if "APPROVED" in states else "pending"


def _ci_state(commits):
    """R-PRW-21: `ci` from the checks rollup of the PR's last commit."""
    commit = _member(commits[-1], "commit") if commits else None
    state = _member(_member(commit, "statusCheckRollup"), "state")
    if state in ("FAILURE", "ERROR"):
        return "failed"
    if state in ("PENDING", "EXPECTED"):
        return "pending"
    return "passed" if state == "SUCCESS" else "none"


def read_node(node, viewer):
    if not isinstance(node, dict):
        raise Skip("not an object")
    repository = node.get("repository")
    if not isinstance(repository, dict) or "nameWithOwner" not in repository:
        raise Skip("no repository")
    repo = repository["nameWithOwner"]
    if not isinstance(repo, str):
        raise Unexpected("nameWithOwner is %r" % (repo,))
    number = _number(node.get("number"))
    updated = parse_time(node.get("updatedAt"))

    commits = _list(node.get("commits"), "commits")
    comments_section, reviews_section = node.get("comments"), node.get("reviews")
    conversation = _list(comments_section, "comments")
    reviews = _list(reviews_section, "reviews")

    times, floors = [], []
    for comment in conversation:                                          # R-PRW-23
        created = _member(comment, "createdAt")
        if not isinstance(created, str):
            continue
        when = parse_time(created)
        floors.append(when)
        if _is_human(_member(comment, "author"), viewer):
            times.append(when)
    review_floors = []
    for review in reviews:                                                # R-PRW-24
        submitted = _member(review, "submittedAt")
        if not isinstance(submitted, str):
            continue
        when = parse_time(submitted)
        review_floors.append(when)
        if not _is_human(_member(review, "author"), viewer):
            continue
        inline = _total(_member(review, "comments"))
        if inline is not None and inline > 0:
            times.extend([when] * inline)
        body = _member(review, "bodyText")
        if isinstance(body, str) and body.strip():
            times.append(when)
    candidates = [0.0]                                                    # R-PRW-26
    for section, nodes, found in ((comments_section, conversation, floors), (reviews_section, reviews, review_floors)):
        total = _total(section)
        if total is not None and total > len(nodes) and found:
            candidates.append(min(found))
    last = commits[-1] if commits else None
    return {
        "repo": repo, "number": number, "title": _text(node.get("title")), "url": _text(node.get("url")),
        "draft": bool(node.get("isDraft")), "updated": updated,
        "head_oid": _text(_member(_member(last, "commit"), "oid")),
        "review": _review_state(node, reviews), "ci": _ci_state(commits),
        "comment_times": sorted(times), "comment_floor": max(candidates),
    }
