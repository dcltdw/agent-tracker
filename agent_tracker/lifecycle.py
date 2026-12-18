"""The per-session step phases this stage owns, and the transitions later phases share.

A step phase is `fn(step)` (see engine.Step); the engine runs the phases of `Engine.phases` in order for every session
that was read at this poll. This module holds the core ones, in the order they are registered:

  files         the session's new log lines and changed record are handed to the work log (R-ENG-43, R-ENG-45)
  done_request  a finish request (done.json) or an ended process makes the session done (R-ENG-13, R-ENG-36, R-ENG-37)
  wait          records when a wait begins and ends (R-ENG-10, R-ENG-14 recording, R-ENG-16, R-ENG-30) and measures it
  first_sight   what a session met for the first time gets instead of alerts (R-ENG-11, R-ENG-12)
  finish        remembers the state seen this poll (`last_state`, R-ENG-85)

and the helpers `mark_done` and `flag_orphan`, the single places those transitions happen (so work added to them, such
as the work-log hand-off of a done session, reaches every path that gets there).
"""
from . import business, handoff

ORPHAN_GONE_REASON = "process exited without SessionEnd"


def set_done(session, now, batch):
    """The session is done at `now` and its final entry is queued on `batch` (R-ENG-42). The caller has taken the
    session's log lines and record into the batch first, so the entry comes after them (R-LOG-16)."""
    mem = session.mem
    mem.lifecycle = "done"
    mem.done_at = now
    handoff.finished(batch, session, now)


def mark_done(step):
    """The session becomes done now, without an alert (R-ENG-36). `done_at` is set once. A finish request, an ended
    process and the OpenCode drop (R-ENG-65) go through here; the Done button calls `set_done` itself."""
    set_done(step.session, step.now, step.ctx.data["worklog"])


def flag_orphan(step, reason):
    """The session is flagged for cleanup with `reason` (R-ENG-12, R-ENG-22, R-ENG-26). The caller decides whether an
    orphan alert goes with it."""
    mem = step.session.mem
    mem.lifecycle = "orphan"
    mem.orphan_reason = reason


def flag_if_waited_too_long(step, waited):
    """Flag the session when `waited` business seconds reach `orphan_business_hours` (R-ENG-12, R-ENG-22); True when it
    was flagged. The one place the reason text is made."""
    hours = step.config.orphan_business_hours
    if not business.waited_at_least(waited, hours):
        return False
    flag_orphan(step, "no reply after %s business hours" % business.hours_text(hours))
    return True


def is_active(session):
    return session.mem.lifecycle == "active"


# -- phases ------------------------------------------------------------------------------------------------------------

def files(step):
    """What the session wrote since the last poll goes to the work log first: its log lines, then its record (R-ENG-42,
    R-ENG-43, R-ENG-45). Runs before everything that can make the session done, so the final entry comes last."""
    handoff.take_files(step.engine, step.ctx.data["worklog"], step.session, step.now)


def done_request(step):
    mem = step.session.mem
    request = step.obs.done_request
    if request is not None and request > mem.done_seen_ts and mem.lifecycle in ("active", "orphan"):
        mem.done_seen_ts = request
        mark_done(step)
    if step.obs.state == "ended" and mem.lifecycle in ("active", "orphan"):
        mark_done(step)


def wait(step):
    """Wait bookkeeping against the state of the previous poll (`last_state`). Phases after this one read `step.state`
    (the state the engine acts on, which may differ from the facts' state, see engine.Step) and set `step.new_wait` /
    `step.wait_ended`; `step.waited` is the business time waited so far (None when not waiting)."""
    mem = step.session.mem
    previous = mem.last_state
    # Everything that can raise (a `since` that is not a number, a bad window) is computed before `mem` is touched, so a
    # failing poll leaves every wait field as it was (R-ENG-97).
    start = mem.waiting_since
    new_wait = step.state == "waiting" and previous != "waiting"
    if new_wait:
        start = step.since if step.since is not None else step.now
    if step.state == "waiting" and start is not None:
        step.waited = business.business_seconds(step.calendar, start, step.now)
    if new_wait:
        mem.waiting_since = start
        mem.alerted_at = None
        mem.reminders_sent = 0
        step.new_wait = True
    elif step.state == "running" and previous != "running":
        mem.waiting_since = None
        mem.alerted_at = None
        mem.reminders_sent = 0
        step.wait_ended = not step.first
    # any other state (gone, ended, one this stage does not know) leaves the wait as it is (R-ENG-30, R-ENG-05)


def first_sight(step):
    """R-ENG-11, R-ENG-12: no alert; the reminders already due are counted as sent, and a long wait or a gone process
    flags the session for cleanup at once. (R-ENG-10: nothing here sends, and the wait began at the facts' `since`.)"""
    if not step.first:
        return
    s, mem, config = step.session, step.session.mem, step.config
    if step.state == "waiting" and step.waited is not None:
        mem.reminders_sent = max(0, business.reminders_due(step.waited, config.reminder_business_hours))
    if not is_active(s) or mem.parked:
        return
    if step.state == "gone":
        flag_orphan(step, ORPHAN_GONE_REASON)
    elif step.state == "waiting" and step.waited is not None:
        flag_if_waited_too_long(step, step.waited)


def finish(step):
    """The state seen at this poll is remembered for the next one (R-ENG-85). Last, so that a phase that raises leaves
    the previous state and the same transition is found again at the next poll."""
    mem = step.session.mem
    if step.was_done and step.state == "ended":
        return                                   # a done session does not take `ended` (R-ENG-85)
    mem.last_state = step.state
