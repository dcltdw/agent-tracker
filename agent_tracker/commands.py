"""The session buttons: step 10 of the POST pipeline for `/api/session/<key>/<action>` and `POST /api/tabs/compact`
(R-ENG-25, R-ENG-28, R-ENG-29, R-ENG-38, R-ENG-46 to R-ENG-49, R-ENG-77 to R-ENG-80, R-ENG-99).

Every command takes the engine lock for its whole run, changes the session's memory, writes tracker.json and publishes the
snapshot before it answers (R-ENG-46, 09-decisions "Locking"). Order of the checks: the session exists (404), then the
action's own checks (400/409), then the effect. A command that raises answers 500 `command failed: <message>`
(R-ENG-99). Nothing is rolled back: a command that fails part-way (a file write for Done, the folder rename for Delete)
leaves the changes it already made in memory.
"""
from . import archive, business, clock, handoff, lifecycle
from .memory import PRIORITIES
from .server import error_response, json_response

OK = {"ok": True}


def register(engine):
    router = engine.tracker.router
    router.post_keyed("session", lambda req, key, action, body: _session_command(engine, key, action, body))
    router.post_fixed("/api/tabs/compact", lambda req: _compact(engine))


def _session_command(engine, key, action, body):
    tracker = engine.tracker
    with tracker.lock:
        session = engine.sessions.get(key)
        if session is None or session.archived:
            return error_response(404, "no such session")
        try:
            failure = _COMMANDS[action](engine, session, clock.now(), body)
            if failure:
                return failure
            tracker.publish_snapshot()
        except Exception as exc:
            return error_response(500, "command failed: %s" % exc)
        return json_response(200, OK)


def _compact(engine):
    """R-ENG-80: every numbered session is renumbered 1, 2, 3 ... in the order of its current numbers."""
    tracker = engine.tracker
    with tracker.lock:
        try:
            numbered = sorted((s for s in engine.sessions.values() if not s.archived and s.mem.tab_no is not None),
                              key=lambda s: (s.mem.tab_no, s.key))
            for number, session in enumerate(numbered, start=1):
                if session.mem.tab_no != number:
                    session.mem.tab_no = number
                    engine.save(session)
            tracker.publish_snapshot()
        except Exception as exc:
            return error_response(500, "command failed: %s" % exc)
    return json_response(200, OK)


def _reminders_due_now(engine, session, now):
    """The reminders a session's current wait has already earned, to be counted as sent without being sent (R-ENG-25,
    R-ENG-29); what is counted now when it is not waiting. Raises for a reminder interval of 0 (R-ENG-99)."""
    mem = session.mem
    if mem.last_state != "waiting" or mem.waiting_since is None:
        return mem.reminders_sent
    waited = business.business_seconds(engine.tracker.calendar, mem.waiting_since, now)
    return max(0, business.reminders_due(waited, engine.tracker.config.reminder_business_hours))


def _park(engine, session, now, body):
    if session.mem.lifecycle == "active":                     # a flagged or done session is left as it is
        session.mem.parked = True
        engine.save(session)


def _unpark(engine, session, now, body):
    mem = session.mem
    if not mem.parked:
        return
    due = _reminders_due_now(engine, session, now)
    mem.parked, mem.orphan_restart_at, mem.reminders_sent = False, now, due
    engine.save(session)


def _keep(engine, session, now, body):
    mem = session.mem
    if mem.lifecycle != "orphan":
        return
    due = _reminders_due_now(engine, session, now)
    mem.lifecycle, mem.orphan_reason, mem.orphan_restart_at, mem.reminders_sent = "active", "", now, due
    engine.save(session)


def _priority(engine, session, now, body):
    priority = body.get("priority")
    if not isinstance(priority, str) or priority not in PRIORITIES:
        return error_response(400, "priority must be one of high, medium, low")
    session.mem.priority = priority
    engine.save(session)


def _done(engine, session, now, body):
    """R-ENG-38: the session's new log lines and record go to the work log first, then its final entry (R-ENG-42,
    R-ENG-45)."""
    if session.mem.lifecycle not in ("active", "orphan"):
        return
    batch = handoff.Batch()
    handoff.take_files(engine, batch, session, now)
    lifecycle.set_done(session, now, batch)
    engine.worklog.deliver(engine, batch)
    engine.save(session)


def _delete(engine, session, now, body):
    """R-ENG-49, R-ENG-44: a flagged session is archived; a record it wrote since the last poll is published first but
    its log.jsonl is not read and no final entry is written."""
    if session.mem.lifecycle != "orphan":
        return error_response(409, "only sessions flagged for cleanup can be deleted")
    handoff.sync_record(engine, session, now)
    archive.archive_session(engine, session, now)


def _tab(engine, session, now, body):
    """R-ENG-77 to R-ENG-79: the session takes number N; a session already holding N takes the number it leaves."""
    number = body.get("tab_no")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return error_response(400, "tab_no must be a whole number of 1 or more")
    mine = session.mem.tab_no
    if mine is None:
        return error_response(409, "this session has no tab number")
    if number == mine:
        return
    for other in engine.sessions.values():
        if other is not session and not other.archived and other.mem.tab_no == number:
            other.mem.tab_no = mine
            engine.save(other)
    session.mem.tab_no = number
    engine.save(session)


_COMMANDS = {"park": _park, "unpark": _unpark, "priority": _priority, "done": _done, "tab": _tab, "keep": _keep,
             "delete": _delete}
