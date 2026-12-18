"""The alert phases of a step: background work that counts as waiting, a wait that began again between two polls, a
flagged session seen running, and the alerts themselves (first alert, orphan flag, reminder).

Registered by the engine around the core phases of lifecycle.py:

  background  before `wait`: a running session stopped with background work out becomes "waiting" once
              `background_wait_minutes` have passed since the Stop (R-ENG-31 to R-ENG-35)
  restart     after `wait`: a still-waiting session whose `since` moved on ran between two polls (R-ENG-17)
  wake        after `restart`: a flagged, parked or done session seen running is active again (R-ENG-24, R-ENG-28, R-ENG-40)
  alerts      after `first_sight`: first alert, orphan flag and reminder (R-ENG-14 to R-ENG-27, R-ENG-95, R-ENG-96, R-ENG-99)

The alerts are Actions (`step.act("alert", ...)`) that notify.send_poll sends once the poll has not failed.
"""
from . import business, lifecycle, notify

SINCE_EPSILON = 0.001       # a `since` this much later is no evidence that the session ran (R-ENG-17)


def background(step):
    """R-ENG-31, R-ENG-32: the engine acts on a Stop with background work out as on a wait that began at the Stop. Its
    row still shows the facts (running, background); `step.state` and `step.since` are what the engine counts."""
    obs = step.obs
    if obs.state == "running" and obs.kind == "background" and obs.since is not None \
            and step.now - obs.since >= step.config.background_wait_minutes * 60:
        step.state, step.since = "waiting", obs.since


def restart(step):
    """R-ENG-17: a wait whose `since` is newer than the recorded start (and whose previous state was waiting) means the
    session ran in between: it is active again and its wait, and so its first alert, begin anew."""
    mem = step.session.mem
    if step.state != "waiting" or step.new_wait or step.first or step.since is None or mem.waiting_since is None \
            or step.since <= mem.waiting_since + SINCE_EPSILON:
        return
    waited = business.business_seconds(step.calendar, step.since, step.now)     # before mem changes: a bad window fails
    mem.lifecycle, mem.parked, mem.orphan_reason = "active", False, ""
    if mem.done_at is not None:
        mem.done_at = None
    mem.waiting_since, mem.alerted_at, mem.reminders_sent = step.since, None, 0
    step.new_wait, step.waited = True, waited


def wake(step):
    """A session seen running after a poll that saw it in another state: a flagged one is active again with its reason
    and orphan clock cleared (R-ENG-24), a parked one is unparked (R-ENG-28), a done one is active again with `done_at`
    cleared and its priority kept (R-ENG-40). This runs after `done_request`, so a finish request that arrives together
    with the run is first seen at the next poll (R-ENG-92)."""
    mem = step.session.mem
    if not step.wait_ended:
        return
    if mem.lifecycle == "orphan":
        mem.lifecycle, mem.orphan_reason, mem.orphan_restart_at = "active", "", None
    elif mem.lifecycle == "done":
        mem.lifecycle, mem.done_at, mem.orphan_reason = "active", None, ""
    mem.parked = False


def _viewed(step):
    """R-ENG-18: an OpenCode wait the user has already looked at, at or after its start, sends no first alert."""
    viewed = step.obs.viewed
    return step.session.harness == "oc" and viewed is not None and viewed >= step.session.mem.waiting_since


def _alert(step, what, hours=None):
    title, body = notify.compose(step, what, hours)
    step.act("alert", title=title, body=body)


def _orphan_waited(step):
    """Business time since the later of the wait's start and the last Keep or unpark (R-ENG-22)."""
    mem = step.session.mem
    if mem.orphan_restart_at is not None and mem.orphan_restart_at > mem.waiting_since:
        return business.business_seconds(step.calendar, mem.orphan_restart_at, step.now)
    return step.waited


def alerts(step):
    session, mem, config = step.session, step.session.mem, step.config
    if step.first or _quiet(step):
        return
    if step.state == "gone":                                            # R-ENG-26, R-ENG-27
        lifecycle.flag_orphan(step, lifecycle.ORPHAN_GONE_REASON)
        _alert(step, "orphan")
        return
    if step.state != "waiting" or step.waited is None:                  # running, ended, unknown states (R-ENG-30)
        return
    first_sent = False
    if step.new_wait:                                                   # R-ENG-14
        due = business.reminders_due(step.waited, config.reminder_business_hours)
        if not _viewed(step):
            _alert(step, "first")
            mem.alerted_at = step.now
            mem.reminders_sent = max(0, due)                            # the reminders already due are counted
            first_sent = True
    if lifecycle.flag_if_waited_too_long(step, _orphan_waited(step)):                     # R-ENG-22, R-ENG-23
        _alert(step, "orphan")
        return
    if first_sent:
        return
    due = business.reminders_due(step.waited, config.reminder_business_hours)           # R-ENG-19, R-ENG-20
    if due > mem.reminders_sent:
        if config.hourly_reminders:                                     # R-STO-62: off, they are only counted
            _alert(step, "reminder", config.reminder_business_hours * due)
        mem.reminders_sent = due


def _quiet(step):
    """Parked, flagged and done sessions send no alert, reminder or flag (R-ENG-14, R-ENG-23, R-ENG-28, R-ENG-39)."""
    mem = step.session.mem
    return mem.lifecycle != "active" or mem.parked
