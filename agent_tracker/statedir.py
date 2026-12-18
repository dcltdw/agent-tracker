"""The state directory's layout (R-STO-10, R-STO-25): which folders are sessions and PRs."""
import os

from . import keys


def ensure_state_dir(state_dir):
    """Create the state directory with its parents when missing (R-STO-25)."""
    os.makedirs(state_dir, exist_ok=True)


def scan_keys(state_dir):
    """(session keys, PR keys): the directories directly under the state dir whose names are valid keys; plain
    files, `.archive`, `.procs` and every other name are ignored (R-STO-10)."""
    sessions, prs = set(), set()
    try:
        entries = list(os.scandir(state_dir))
    except OSError:
        return sessions, prs
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        if keys.is_session_key(entry.name):
            sessions.add(entry.name)
        elif keys.is_pr_key(entry.name):
            prs.add(entry.name)
    return sessions, prs


def session_dir(state_dir, key):
    return os.path.join(state_dir, key)
