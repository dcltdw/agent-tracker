"""Session and pull-request keys (R-STO-26, R-STO-27, R-STO-92).

The patterns end in `$`, which also matches before one trailing newline: `cc-abc\\n` is a valid key, as the spec says.
"""
import re

_SESSION_KEY = re.compile(r"(?:cc|oc)-[A-Za-z0-9_-]+$")
_PR_KEY = re.compile(r"pr-[A-Za-z0-9_.-]+$")


def is_session_key(key):
    return isinstance(key, str) and _SESSION_KEY.match(key) is not None


def is_pr_key(key):
    return isinstance(key, str) and _PR_KEY.match(key) is not None and ".." not in key


def cc_key(session_id):
    """The key of a Claude Code session: `cc-` plus the hook's session_id (may be invalid: check is_session_key)."""
    return "cc-" + session_id


def oc_key(session_id):
    """The key of an OpenCode session: `oc-` plus its OpenCode session id."""
    return "oc-" + session_id


def pr_key(repo, number):
    """`pr-<owner>-<name>-<number>` for `owner/name` (R-STO-92): `/` becomes `-`, each character outside
    `A-Z a-z 0-9 _ . -` becomes `_`, and each `..` is collapsed to `.` until none is left."""
    text = re.sub(r"[^A-Za-z0-9_.-]", "_", "%s-%s" % (repo.replace("/", "-"), number))
    while ".." in text:
        text = text.replace("..", ".")
    return "pr-" + text
