"""The Claude Code hook (R-SES-01 to R-SES-23, R-STO-85 to R-STO-88): one event in, facts.json and .procs out.

`run(seq_ns)` is called by bin/cc-hook. Nothing here may print anything but the SessionStart context or fail loudly:
the caller swallows every error (R-STO-88, R-SES-17)."""
import fcntl
import json
import os
import re
import subprocess
import sys
import time

from . import clock, keys, paths, transcript
from .fsutil import read_json, write_json

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "SessionEnd")
PROMPT_LIMIT = 4096
NEEDS_LIMIT = 600
LOCK_WAIT = 1.0
PS_TIMEOUT = 2.0
YOUNG_SECONDS = 300
ASK = "AskUserQuestion"

CONTEXT = ("Agent-tracker key: `%s`. This is a top-level session tracked by the agent tracker. Follow the "
           "`agent-state` skill (title and summary at the start, summary again at milestones, one work-log line per "
           "accomplishment, done when the user confirms the task is finished). Subagents: do nothing.")
_ETIME = re.compile(r"(?:(\d+)-)?(\d+(?::\d+){0,2})", re.ASCII)
_PROC_RECORD = re.compile(r"\d+\.json", re.ASCII)


def run(seq_ns):
    if os.environ.get("AGENT_TRACKER_IGNORE") == "1":
        return
    event = _read_event()
    if event is None:
        return
    session_id = event["session_id"]
    key = keys.cc_key(session_id)
    try:
        answer = _apply(event, key, seq_ns)
    except Exception:
        return  # R-SES-17: nothing printed, nothing changed
    if answer:
        _print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                  "additionalContext": CONTEXT % key}}))


def _print(text):
    """Write the answer; a closed stdout must neither raise nor leave data buffered for a failing flush at exit."""
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except (OSError, ValueError):
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        except OSError:
            pass


def _read_event():
    """The event when it counts (R-SES-01, R-SES-02), else None."""
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, RecursionError, OSError):
        return None
    if not isinstance(event, dict):
        return None
    session_id = event.get("session_id")
    if not isinstance(session_id, str) or not keys.is_session_key(keys.cc_key(session_id)):
        return None
    name = event.get("hook_event_name")
    if not isinstance(name, str) or name not in EVENTS or event.get("agent_id"):
        return None
    return event


def _apply(event, key, seq_ns):
    """Apply the event under the session lock. True when a SessionStart must print its context."""
    state_dir = paths.state_dir()
    # The transcript is read-only input: parse it before the lock so a big file cannot outlast the 1 s wait.
    background = (event["hook_event_name"] == "Stop"
                  and transcript.count_unresolved(event.get("transcript_path")) > 0)
    folder = os.path.join(state_dir, key)
    os.makedirs(folder, exist_ok=True)
    lock = _acquire(os.path.join(folder, ".lock"))
    try:
        _update(event, state_dir, os.path.join(folder, "facts.json"), seq_ns, background)
    finally:
        if lock is not None:
            os.close(lock)  # closing drops the flock
    return event["hook_event_name"] == "SessionStart"


def _acquire(path):
    """Open the lock file (0600) and take an exclusive flock, waiting at most a second (R-SES-19). The fd is
    returned either way; going on without the lock is the rule."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except OSError:
                if time.monotonic() >= deadline:
                    return fd
                time.sleep(0.01)
    except BaseException:
        os.close(fd)
        raise


def _update(event, state_dir, facts_path, seq_ns, background):
    """Read, decide and write. Returns False for a stale event (nothing written). Raises when the stored seq_ns is
    not a number (R-SES-17)."""
    name = event["hook_event_name"]
    facts = read_json(facts_path, None)
    if not isinstance(facts, dict):
        facts = {}
    recorded_seq = facts.get("seq_ns", 0)
    if not isinstance(recorded_seq, (int, float)):
        raise ValueError("seq_ns is not a number")
    if seq_ns < recorded_seq:
        return False
    now = clock.now()
    old_state = facts.get("state")

    if name == "SessionStart":
        if event.get("source") == "compact":
            facts["state"] = old_state if old_state is not None else "waiting"
            facts["kind"] = facts["kind"] if "kind" in facts else "turn-ended"
        else:
            facts["state"], facts["kind"] = "waiting", "turn-ended"
    elif name == "UserPromptSubmit":
        facts["state"], facts["kind"] = "running", None
        if not facts.get("prompt"):
            facts["prompt"] = _text(event.get("prompt"), PROMPT_LIMIT)
    elif name == "PreToolUse":
        facts["state"], facts["kind"] = ("waiting", "question") if event.get("tool_name") == ASK else ("running", None)
    elif name == "PostToolUse":
        facts["state"], facts["kind"] = "running", None
    elif name == "PermissionRequest":
        facts["state"], facts["kind"] = "waiting", "question" if event.get("tool_name") == ASK else "permission"
    elif name == "Stop":
        facts["needs"] = _text(event.get("last_assistant_message"), NEEDS_LIMIT)
        if background:
            facts["state"], facts["kind"] = "running", "background"
            old_state = None  # R-SES-58: every such Stop moves `since`
        else:
            facts["state"], facts["kind"] = "waiting", "turn-ended"
    else:  # SessionEnd
        facts["state"], facts["kind"] = "ended", None

    if facts["state"] != old_state or facts.get("since") is None:
        facts["since"] = now
    cwd = event.get("cwd")
    facts["dir"] = cwd if cwd else (facts["dir"] if "dir" in facts else "")
    facts["harness"] = "cc"
    facts["session_id"] = event["session_id"]
    facts["updated"] = now
    facts["seq_ns"] = seq_ns
    facts.setdefault("prompt", "")
    facts.setdefault("needs", "")

    procs_dir = os.path.join(state_dir, ".procs")
    pending_record = _track_process(name, facts, procs_dir)
    write_json(facts_path, facts)
    if pending_record is not None:
        parent, record = pending_record
        os.makedirs(procs_dir, exist_ok=True)
        write_json(os.path.join(procs_dir, "%d.json" % parent), record)
    if name == "SessionStart":
        _prune_procs(procs_dir)
    return True


def _text(value, limit):
    """A falsy value is "", a string is cut, anything else becomes str() of it first (R-SES-08, R-SES-12)."""
    if not value:
        return ""
    return (value if isinstance(value, str) else str(value))[:limit]


# -- the hook's process: pid, start time, tab-title verdict ---------------------------------------------------------

def _ps(field, pid):
    """`ps -o <field>= -p <pid>` found through PATH, stripped; "" when it fails, prints nothing or takes > 2 s."""
    try:
        out = subprocess.run(["ps", "-o", field + "=", "-p", str(pid)], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=PS_TIMEOUT, errors="replace")
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return out.stdout.strip()


def _track_process(name, facts, procs_dir):
    """Update the facts' pid, pid_start and title_off for this event (R-SES-05, R-SES-06, R-SES-22) and return the
    `(pid, record)` to write in `.procs`, or None (R-STO-85)."""
    parent = os.getppid()
    start = None
    if name == "SessionStart":
        start = _ps("lstart", parent)
        facts["pid"], facts["pid_start"] = parent, start
    elif name != "SessionEnd" and not facts.get("pid"):
        start = _ps("lstart", parent)
        facts["pid"], facts["pid_start"] = parent, start
    if name == "SessionEnd" or facts.get("pid") != parent:
        return None
    if start is None:
        start = _ps("lstart", parent)
    if not start:
        if name == "SessionStart" or "title_off" not in facts:
            facts["title_off"] = False
        return None
    record = read_json(os.path.join(procs_dir, "%d.json" % parent), None)
    if isinstance(record, dict) and record.get("pid_start") == start:
        facts["title_off"] = record.get("title_off") is True
        return None
    title_off = os.environ.get("CLAUDE_CODE_DISABLE_TERMINAL_TITLE") == "1" and _is_young(_ps("etime", parent))
    facts["title_off"] = title_off
    return parent, {"pid_start": start, "title_off": title_off}


def _is_young(etime):
    """True when `[[dd-]hh:]mm:ss` text shows at most 300 seconds (R-SES-21); anything else is old. A days prefix
    takes one to three groups after it, no prefix two or three."""
    match = _ETIME.fullmatch(etime)
    if not match:
        return False
    days, rest = match.groups()
    groups = [int(g) for g in rest.split(":")]
    if days is None and len(groups) < 2:
        return False
    seconds = 0
    for value, factor in zip(reversed(groups), (1, 60, 3600)):
        seconds += value * factor
    return seconds + int(days or 0) * 86400 <= YOUNG_SECONDS


def _prune_procs(procs_dir):
    """Delete `<digits>.json` records of processes that no longer exist (R-STO-86)."""
    try:
        names = os.listdir(procs_dir)
    except OSError:
        return
    for name in names:
        if _PROC_RECORD.fullmatch(name) and not _alive(int(name[:-5])):
            try:
                os.unlink(os.path.join(procs_dir, name))
            except OSError:
                pass


def _alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, OSError):
        return False
    return True
