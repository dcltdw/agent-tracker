"""What the morning briefing and the standup recap share (06-model-features.md: R-MOD-44 says the recap starts as R-MOD-19
says the briefing does, R-MOD-56 as R-MOD-28, R-MOD-60 as R-MOD-30): the lenient state file, the due test of a scheduled run,
the conversion of a run cut short by a restart, saving, the worker thread and the silent failure notification.

  State              base of `briefing.State` and `standup.State`: subclasses give `DEFAULTS` (and `BOOLS`)
  due(state, now, minutes, calendar)       a scheduled run is due now (R-MOD-19, R-MOD-22, R-MOD-44, R-MOD-53)
  convert_restart(state, now, max_attempts, retry_seconds, title) -> bool      R-MOD-28, R-MOD-56
  save(path, state, label)                 write the state file, logging a failure
  start_worker(fn, job, name)              run `fn(job)` on a daemon thread
  run_job(produce, finish, job, failure)   `finish(job, produce(job))`, a failure of produce becoming `failure(exc)`
  notify_silently(title, body), day_text(epoch)
"""
import threading

from . import clock, notify
from .fsutil import write_json
from .log import log

STATUSES = ("", "ok", "running", "retry", "failed", "skipped")
RESTART_ERROR = "the tracker restarted during a run"


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def day_text(epoch):
    """The local `YYYY-MM-DD` of a clock value."""
    moment = clock.local_datetime(epoch)
    return "%04d-%02d-%02d" % (moment.year, moment.month, moment.day)


def notify_silently(title, body):
    """Send a silent notification without holding anything up (R-MOD-22, R-MOD-53, R-ENG-57)."""
    def send():
        notify.send_one(notify.cut(title, notify.TITLE_LIMIT), notify.cut(body, notify.BODY_LIMIT), "")
    threading.Thread(target=send, daemon=True).start()


class State:
    """A state file read leniently (R-MOD-30, R-MOD-60): not an object is no file, unknown members are ignored, a `status`
    outside STATUSES is `""`, `lines` that is not a list of texts is empty, `attempts` that is not a whole number is 0, a
    member of BOOLS that is not a boolean is false; the others are not checked."""
    DEFAULTS = {}
    BOOLS = ()

    def __init__(self):
        for name, value in self.DEFAULTS.items():
            setattr(self, name, list(value) if isinstance(value, list) else value)

    @classmethod
    def from_json(cls, data):
        state = cls()
        if not isinstance(data, dict):
            return state
        for name in cls.DEFAULTS:
            if name in data and name not in ("status", "lines", "attempts") + tuple(cls.BOOLS):
                setattr(state, name, data[name])
        for name in cls.BOOLS:
            if isinstance(data.get(name), bool):
                setattr(state, name, data[name])
        if data.get("status") in STATUSES:
            state.status = data["status"]
        lines = data.get("lines")
        if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
            state.lines = list(lines)
        attempts = data.get("attempts")
        if isinstance(attempts, int) and not isinstance(attempts, bool):
            state.attempts = attempts
        elif isinstance(attempts, float) and attempts.is_integer():
            state.attempts = int(attempts)
        return state

    def to_json(self):
        return {name: (list(getattr(self, name)) if name == "lines" else getattr(self, name)) for name in self.DEFAULTS}


def due(state, now, minutes, calendar):
    """A scheduled run is due at the first poll of a working day at or after the time of day `minutes` that has no run yet,
    and, in the retry state, at the first poll that has reached `next_attempt_at`."""
    moment = clock.local_datetime(now)
    if moment.hour * 60 + moment.minute < minutes or not calendar.is_working_day(moment.date()):
        return False
    if state.day != day_text(now):
        return True
    after = number(state.next_attempt_at)
    return state.status == "retry" and after is not None and now >= after


def convert_restart(state, now, max_attempts, retry_seconds, title):
    """A state whose status is `running` at start-up is one failed attempt (R-MOD-28, R-MOD-56); True when it was."""
    if state.status != "running":
        return False
    state.error = RESTART_ERROR
    if state.attempts >= max_attempts:
        state.status, state.next_attempt_at = "failed", None
        notify_silently(title, RESTART_ERROR)
    else:
        state.status, state.next_attempt_at = "retry", now + retry_seconds
    return True


def save(path, state, label):
    try:
        write_json(path, state.to_json())
    except OSError as exc:
        log("%s state write failed: %r" % (label, exc))


def start_worker(fn, job, name):
    threading.Thread(target=fn, args=(job,), daemon=True, name=name).start()


def run_job(produce, finish, job, failure):
    """Nothing in `produce` is expected to raise; the run is never lost: an exception becomes `failure(exc)`."""
    try:
        result = produce(job)
    except Exception as exc:
        result = failure(exc)
    finish(job, result)
