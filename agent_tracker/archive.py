"""Archiving a session (R-STO-20, R-STO-21, R-ENG-41, R-ENG-49, R-ENG-66): its folder moves under `.archive` and the
engine forgets it, so a folder that appears under the same key later is a new session (R-ENG-10, R-ENG-49)."""
import os

from . import clock
from .fsutil import read_json, write_json


def archived_path(state_dir):
    return os.path.join(state_dir, "archived.json")


def read_archived(state_dir):
    """`archived.json` as a dict: OpenCode session key -> the `updated` time it had when archived (R-ENG-66). The
    OpenCode collector reads it; a file that is not an object counts as empty."""
    data = read_json(archived_path(state_dir), {})
    return data if isinstance(data, dict) else {}


def _destination(state_dir, key):
    base = os.path.join(state_dir, ".archive", key)
    if os.path.exists(base):                                         # R-STO-21: the real clock, in milliseconds
        return "%s.%d" % (base, int(clock.real_now() * 1000))
    return base


def archive_session(engine, session, now):
    """Move the session's folder to `.archive/<key>`, note an OpenCode session in `archived.json` and drop it from the
    engine. Its tracker.json is brought up to date first so the archived copy holds the final memory."""
    state_dir = engine.tracker.state_dir
    engine.save(session)
    folder = session.folder(state_dir)
    os.makedirs(os.path.join(state_dir, ".archive"), exist_ok=True)
    if os.path.isdir(folder):
        os.rename(folder, _destination(state_dir, session.key))
    if session.harness == "oc":
        updated = session.obs.updated if session.obs is not None else None
        noted = read_archived(state_dir)
        noted[session.key] = updated if isinstance(updated, (int, float)) and not isinstance(updated, bool) and updated else now
        write_json(archived_path(state_dir), noted)
    engine.sessions.pop(session.key, None)
    engine.archived_since_collect.add(session.key)
    engine.tracker.set_known_keys(engine.known_keys(), engine.tracker.known_pr_keys())
