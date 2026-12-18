"""The Claude Code collector (R-SES-43 to R-SES-45, R-SES-62, R-SES-63, R-ENG-86).

Each poll it reads every `cc-<id>/facts.json` (written by bin/cc-hook), `title.txt`, `summary.txt` and `done.json`, and
decides whether the session's process is gone. Background work needs nothing here: the hook already recorded it in the
facts (`running` with `kind` `background`, R-SES-58). Runs in the unlocked collect phase and touches no engine state.

A failure while reading any session (a `dir` that is not text, when the title falls back to it) makes the whole
collection fail: it is logged as `cc collector failed: <repr>` at every poll and nothing is read for any Claude Code
session that poll (R-ENG-86, a quirk).
"""
import os
import subprocess

from . import facts as factsmod
from .fsutil import read_json
from .log import log
from .statedir import scan_keys

PS_TIMEOUT = 2   # seconds a `ps` may take before it counts as no answer (R-SES-63)


class Collection:
    """What one harness's collector found at one poll: `ok` false means the poll learned nothing for that harness
    (its sessions are left as they were, not stepped); `observations` maps key -> Observation for readable sessions.
    `info` is free for the collector's own extras (OpenCode's reachability, say)."""

    def __init__(self, ok=True, observations=None, info=None):
        self.ok = ok
        self.observations = {} if observations is None else observations
        self.info = {} if info is None else info


def cc_title(folder, facts):
    """`title.txt`, else the first 60 characters of the prompt, else `Claude Code session in <last part of dir>`
    (R-SES-43). A `dir` that is not text fails here when nothing before it names the session (R-ENG-86)."""
    title = factsmod.read_title_file(folder)
    if title is not None:
        return title
    if facts.prompt:
        text = factsmod.collapse(facts.prompt)
        if text:
            return text[:60]
    last = facts.dir.rstrip("/").rsplit("/", 1)[-1] if facts.dir else ""
    return "Claude Code session in %s" % (last or "?")


def observe(state_dir, key):
    """The Observation of Claude Code session `key`, or None when its facts.json is missing, unreadable, not JSON or
    not a JSON object (R-STO-33). The process verdict is not made here (see `apply_liveness`)."""
    folder = os.path.join(state_dir, key)
    data = read_json(os.path.join(folder, "facts.json"), None)
    if not isinstance(data, dict):
        return None
    obs = factsmod.parse_facts(key, data)
    obs.title = cc_title(folder, obs)
    obs.summary = factsmod.read_summary(folder)
    obs.done_request = factsmod.read_done_request(folder, allow_ts=True)
    return obs


def process_gone(obs):
    """R-SES-62, R-SES-63: the process is gone when the session has not ended, its pid is a non-zero number and either
    no such process exists (a process we may not signal exists) or its recorded start differs from the one `ps` prints.
    A blank, failing or slow `ps`, an empty `pid_start` and a missing or zero pid never make a session gone."""
    pid = obs.pid
    if obs.state == "ended" or isinstance(pid, bool) or not isinstance(pid, (int, float)) or pid == 0:
        return False
    try:
        number = int(pid)
    except (ValueError, OverflowError):   # nan, inf
        return False
    if number < 0:
        return True
    try:
        os.kill(number, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    except (OverflowError, OSError):
        return True
    start = obs.pid_start
    if not start or not isinstance(start, str):
        return False
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(number)], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=PS_TIMEOUT, errors="replace")
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    printed = out.stdout.strip()
    return bool(printed) and printed != start.strip()


def apply_liveness(obs):
    """A session whose process is gone reads `gone` with no kind; the facts file is not changed (R-SES-62)."""
    if process_gone(obs):
        obs.state, obs.kind = "gone", None


def collect(ctx):
    """The collector for the engine's collect phase: a Collection for harness `cc`."""
    try:
        sessions, _prs = scan_keys(ctx.state_dir)
        observations = {}
        for key in sorted(k for k in sessions if k.startswith("cc-")):
            obs = observe(ctx.state_dir, key)
            if obs is not None:
                observations[key] = obs
        for obs in observations.values():
            apply_liveness(obs)
    except Exception as exc:
        log("cc collector failed: %r" % (exc,))
        return Collection(ok=False)
    return Collection(observations=observations)
