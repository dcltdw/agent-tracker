"""Rows and sections of `GET /api/state` (R-ENG-01 to R-ENG-09, R-ENG-88, R-ENG-89).

`contributor(engine)` (a snapshot contributor) builds `sessions` and `waiting_count` from the engine's sessions each time the
snapshot is published (every poll, at startup, and after a command). The two wait columns depend on the clock of each
request, so they are left null there and filled by `finalise_waits`, the request-time finaliser (R-ENG-08).
A later task adds a row field by adding it in `row()` (a contributor must not replace `sessions`).
"""
import shlex

from . import business, clock

SECTIONS = ("high", "medium", "low", "cleanup", "parked", "done")


def section_of(mem):
    """R-ENG-02: done, else cleanup (flagged), else parked, else the priority."""
    if mem.lifecycle == "done":
        return "done"
    if mem.lifecycle == "orphan":
        return "cleanup"
    if mem.parked:
        return "parked"
    return mem.priority


def resume_command(key, directory):
    """R-ENG-09: how to pick the session up again, the folder quoted for a shell (`'~'` when there is none)."""
    session_id = key[3:]
    if key.startswith("oc-"):
        return "opencode --session %s" % session_id
    where = shlex.quote(str(directory)) if directory else "'~'"
    return "cd %s && claude --resume %s" % (where, session_id)


def row(session):
    """The row of a session (R-ENG-89). `waiting_since` is the wait start only while the facts say `waiting`; the two
    wait-seconds columns are filled per request."""
    obs, mem = session.obs, session.mem
    return {
        "key": session.key, "harness": obs.harness, "title": obs.title, "state": obs.state, "kind": obs.kind,
        "lifecycle": mem.lifecycle, "priority": mem.priority, "tab_no": mem.tab_no, "parked": mem.parked,
        "section": section_of(mem),
        "waiting_since": mem.waiting_since if obs.state == "waiting" else None,
        "business_wait_seconds": None, "wall_wait_seconds": None,
        "summary": obs.summary, "needs": obs.needs, "prompt": obs.prompt, "dir": obs.dir,
        "resume": resume_command(session.key, obs.dir), "orphan_reason": mem.orphan_reason,
        "done_at": mem.done_at, "updated": obs.updated,
    }


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _sort_key(section, session, row_, waited):
    """The order within a section (R-ENG-04 to R-ENG-06); equal keys are in no specified order."""
    if section in ("high", "medium", "low"):
        if row_["waiting_since"] is not None:
            return (0, -waited)                            # waiting first, longest business wait first
        return (1, -_number(session.obs.updated))          # then the others, most recently updated first
    if section in ("cleanup", "parked"):
        recorded = session.mem.waiting_since
        return (recorded if recorded is not None else _number(session.obs.updated),)
    return (-_number(session.mem.done_at),)                # done: the one marked last first


def build_rows(sessions, now, calendar, strict):
    """Rows for the sessions that have one, section by section. `strict` lets a business-time error out (a poll that
    cannot count fails, R-STO-49); the startup snapshot, made before any poll, falls back to 0 instead."""
    entries = []
    for session in sessions:
        if not session.has_row:
            continue
        r = row(session)
        waited = 0.0
        if r["waiting_since"] is not None:
            try:
                waited = business.business_seconds(calendar, r["waiting_since"], now)
            except Exception:
                if strict:
                    raise
        entries.append((r, session, waited))
    out = []
    for section in SECTIONS:
        group = [e for e in entries if e[0]["section"] == section]
        group.sort(key=lambda e: _sort_key(section, e[1], e[0], e[2]))
        out.extend(e[0] for e in group)
    return out


def contributor(engine):
    """The snapshot contributor: `sessions` and `waiting_count`. Runs under the engine lock; the rows are plain data."""
    tracker = engine.tracker

    def contribute(snapshot, ctx):
        now = ctx.now if ctx else clock.now()
        calendar = ctx.calendar if ctx else tracker.calendar
        sessions = build_rows(engine.sessions.values(), now, calendar, strict=ctx is not None)
        snapshot["sessions"] = sessions
        snapshot["waiting_count"] = sum(1 for r in sessions if r["state"] == "waiting" and r["section"] in SECTIONS[:3])
    return contribute


def finalise_waits(tracker):
    """Request-time finaliser (R-ENG-08): for each row with a wait, `wall_wait_seconds` is the clock of this request
    minus `waiting_since` and `business_wait_seconds` the business time between them (0 for a wait in the future)."""
    def finalise(snapshot, now):
        for r in snapshot["sessions"]:
            since = r["waiting_since"]
            if since is not None:
                r["wall_wait_seconds"] = now - since
                r["business_wait_seconds"] = business.business_seconds(tracker.calendar, since, now)
    return finalise
