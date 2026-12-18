"""`bin/briefing --show-input | --dry-run` (R-MOD-61 to R-MOD-64, R-MOD-68): the input a morning run would send now, or one
attempt at it. Nothing is written: no `briefing.json`, no work-log change. The `OPEN SESSIONS:` section comes from the
running tracker's `GET /api/state` (R-MOD-64).
"""
import http.client
import json
import os
import sys

from . import briefing_input, clock, model, paths
from .briefing import State
from .config import load_config
from .fsutil import read_json
from .workcal import WorkCalendar

USAGE = "usage: briefing --show-input | --dry-run\n"


def open_sessions(config):
    """The lines of OPEN SESSIONS from the tracker on 127.0.0.1:<port>, asked with a timeout of 2 seconds: every row whose
    section is not `done`, in the snapshot's order; none when the tracker does not answer with JSON (R-MOD-64). A JSON
    answer that is not an object stops the command (quirk)."""
    try:
        port = config.port
        port = int(port) if float(port).is_integer() else port
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/api/state")
            data = json.loads(conn.getresponse().read().decode("utf-8"))
        finally:
            conn.close()
    except (OSError, ValueError, http.client.HTTPException, OverflowError):
        return []
    rows = data.get("sessions", [])
    return [briefing_input.session_line(r["priority"], r["parked"], r["title"], r["summary"])
            for r in rows if r["section"] != "done"]


def main(argv):
    if len(argv) != 1 or argv[0] not in ("--show-input", "--dry-run"):
        sys.stderr.write(USAGE)
        return 2
    state_dir = paths.state_dir()
    config = load_config(state_dir)
    calendar = WorkCalendar.load(config, state_dir)
    end = clock.now()
    state = State.from_json(read_json(os.path.join(state_dir, "briefing.json"), None))
    start = briefing_input.window_start(state.started_at, end, calendar)
    gathered = briefing_input.gather(config, paths.worklog_dir(), start, end, open_sessions(config))
    if argv[0] == "--show-input":
        sys.stdout.write(gathered.text)
        return 0
    outcome = model.attempt(config, gathered.text, briefing_input.check, "briefing",
                            lambda line: sys.stderr.write(line + "\n"))
    if not outcome.ok:
        sys.stderr.write("briefing failed: %s\n" % outcome.error)
        return 1
    sys.stdout.write("".join(line + "\n" for line in outcome.value))
    return 0
