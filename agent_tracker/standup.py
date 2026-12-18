"""The standup recap (06-model-features.md R-MOD-44, R-MOD-51 to R-MOD-60): when a run starts, the worker thread that
makes it, what a finished run writes (`standup.json`, the snapshot's `standup`), Refresh. The recap is not written to the
work log (R-MOD-44).

The structure is that of the morning briefing (briefing.py): the engine lock is taken only for short reads and writes of the
state held here, never across the epic lookups (`acli`), the reading of the input or the model call. The input is
`standup_input`, the epic lookups `epics`, the call `model.attempt`.

  poll (act phase, unlocked)   `Standup.poll`: decides whether a scheduled run is due (R-MOD-44, R-MOD-53)
  POST /api/standup/refresh    `Standup.refresh` (R-MOD-54, R-MOD-55), a fixed route: the body is not read
  snapshot                     `standup` is made at request time by `finalise` (R-MOD-57)
  startup                      `Standup.load`: reads `standup.json` leniently (R-MOD-60), a `running` file is a failed
                               attempt (R-MOD-56)
"""
import os
import threading
from typing import NamedTuple, Optional

from . import clock, epics, model, notify, standup_input
from .briefing import day_text, notify_silently
from .fsutil import read_json, write_json
from .log import log
from .server import error_response, json_response

STATUSES = ("", "ok", "running", "retry", "failed", "skipped")
RETRY_SECONDS = 300
MAX_ATTEMPTS = 2
FAILED_TITLE = "⚠️ Standup recap failed"
RESTART_ERROR = "the tracker restarted during a run"

SCHEDULED, REFRESH = "scheduled", "refresh"


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


class State:
    """`standup.json` (01-storage.md Formats), read leniently (R-MOD-60)."""

    def __init__(self):
        self.attempts = 0
        self.covers_from = None
        self.day = ""
        self.error = ""
        self.error_at = None
        self.jira_error = ""
        self.lines = []
        self.next_attempt_at = None
        self.ok_at = None
        self.refreshed = False
        self.status = ""

    @classmethod
    def from_json(cls, data):
        state = cls()
        if not isinstance(data, dict):
            return state
        for name in ("covers_from", "day", "error", "error_at", "jira_error", "next_attempt_at", "ok_at"):
            if name in data:
                setattr(state, name, data[name])
        if data.get("status") in STATUSES:
            state.status = data["status"]
        if isinstance(data.get("refreshed"), bool):
            state.refreshed = data["refreshed"]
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
        return {"attempts": self.attempts, "covers_from": self.covers_from, "day": self.day, "error": self.error,
                "error_at": self.error_at, "jira_error": self.jira_error, "lines": list(self.lines),
                "next_attempt_at": self.next_attempt_at, "ok_at": self.ok_at, "refreshed": self.refreshed,
                "status": self.status}


class Job(NamedTuple):
    kind: str
    start: float                  # the clock when the run started: the window's end
    config: object
    calendar: object
    worklog_dir: str
    state_dir: str
    previous_status: str


class Result(NamedTuple):
    kind: str                     # `ok`, `skipped` or `fail`
    lines: list = []
    covers_from: Optional[float] = None
    jira_error: str = ""
    error: str = ""


class Standup:
    def __init__(self, tracker):
        self.tracker = tracker
        self.state = State()          # guarded by tracker.lock
        self.running = False          # a run is out (guarded by tracker.lock)
        self.path = os.path.join(tracker.state_dir, "standup.json")

    # -- startup (R-MOD-56, R-MOD-60)
    def load(self, tracker):
        if not os.path.exists(self.path):
            return
        self.state = State.from_json(read_json(self.path, None))
        st = self.state
        if st.status != "running":
            return
        now = clock.now()
        st.error, st.error_at = RESTART_ERROR, now
        if st.attempts >= MAX_ATTEMPTS:
            st.status, st.next_attempt_at = "failed", None
            notify_silently(FAILED_TITLE, RESTART_ERROR)
        else:
            st.status, st.next_attempt_at = "retry", now + RETRY_SECONDS
        self._save()

    def _save(self):
        try:
            write_json(self.path, self.state.to_json())
        except OSError as exc:
            log("standup state write failed: %r" % (exc,))

    # -- the snapshot (R-MOD-57): made per request from the state held here
    def finalise(self, snapshot, now):
        st = self.state
        today = day_text(now)
        error_at, ok_at = _number(st.error_at), _number(st.ok_at)
        snapshot["standup"] = {
            "enabled": self.tracker.config.standup_recap, "lines": list(st.lines),
            "status": "running" if self.running else st.status,
            "error": st.error if error_at is not None and day_text(error_at) == today else "",
            "jira_error": st.jira_error, "covers_from": st.covers_from, "ok_at": st.ok_at, "refreshed": st.refreshed,
            "running": self.running, "fresh": ok_at is not None and day_text(ok_at) == today,
            "business_day": self.tracker.calendar.is_working_day(clock.local_datetime(now).date()),
            "recap_time": self.tracker.config.standup_recap_time.text}

    # -- starting a run
    def _begin(self, kind, now, config, calendar):
        """Count the run when scheduled and mark it running; start the worker. Called with the lock held, no run out."""
        st = self.state
        job = Job(kind, now, config, calendar, self.tracker.worklog_dir, self.tracker.state_dir, st.status)
        if kind == SCHEDULED:
            today = day_text(now)
            if st.day != today:                       # a new day: attempts start again (R-MOD-53)
                st.attempts, st.day = 0, today
            st.attempts += 1
        st.status = "running"
        self.running = True
        self._save()
        threading.Thread(target=self._work, args=(job,), daemon=True, name="standup").start()

    def poll(self, ctx):
        """A scheduled run is due at the first poll of a working day at or after `standup_recap_time` that has no
        scheduled run yet, and, in the retry state, at the first poll that has reached `next_attempt_at`."""
        config = ctx.config
        if not config.standup_recap:
            return
        with self.tracker.lock:
            if self.running:
                return
            moment = clock.local_datetime(ctx.now)
            if moment.hour * 60 + moment.minute < config.standup_recap_time.minutes:
                return
            if not ctx.calendar.is_working_day(moment.date()):
                return
            st = self.state
            due = st.day != day_text(ctx.now)
            if not due and st.status == "retry":
                after = _number(st.next_attempt_at)
                due = after is not None and ctx.now >= after
            if due:
                self._begin(SCHEDULED, ctx.now, config, ctx.calendar)

    def refresh(self, req):
        """POST /api/standup/refresh (R-MOD-54, R-MOD-55)."""
        tracker = self.tracker
        with tracker.lock:
            if not tracker.config.standup_recap:
                return error_response(404, "the standup recap is turned off")
            if self.running:
                return error_response(409, "a standup recap is already being written")
            self._begin(REFRESH, clock.now(), tracker.config, tracker.calendar)
        return json_response(202, {"ok": True})

    # -- the worker (no lock held while it reads, looks tickets up, calls the model or writes files)
    def _produce(self, job):
        try:
            found = standup_input.plan(job.config, job.worklog_dir, job.calendar, job.start)
        except Exception as exc:                         # R-MOD-53: the model is not called
            return Result("fail", error="standup recap failed: %r" % (exc,))
        if not found.items:                              # R-MOD-52: no lookup, no call
            return Result("skipped", covers_from=found.standup)
        answers = epics.lookup(job.config, job.state_dir, standup_input.keys_of(found.items), clock.now(), log, True)
        built = standup_input.build(job.config, found, answers)
        outcome = model.attempt(job.config, built.text, standup_input.checker(built.epics), "standup briefing", log)
        if not outcome.ok:
            return Result("fail", error=outcome.error)
        return Result("ok", outcome.value, found.standup, answers.error)

    def _work(self, job):
        try:
            result = self._produce(job)
        except Exception as exc:                         # nothing here is expected to raise; never lose the run
            result = Result("fail", error="standup recap failed: %r" % (exc,))
        self._finish(job, result)

    def _finish(self, job, result):
        finished = clock.now()
        if result.kind == "fail":
            log("standup: " + result.error)
        failed_for_good = False
        with self.tracker.lock:
            st = self.state
            scheduled = job.kind == SCHEDULED
            if result.kind == "fail":
                st.error, st.error_at = result.error, finished
                if scheduled:                                       # R-MOD-53
                    failed_for_good = st.attempts >= MAX_ATTEMPTS
                    st.status = "failed" if failed_for_good else "retry"
                    st.next_attempt_at = None if failed_for_good else finished + RETRY_SECONDS
                else:                                               # R-MOD-55: lines and status stay
                    st.status = job.previous_status
            else:
                st.status = result.kind
                st.lines = list(result.lines)
                st.error, st.error_at, st.jira_error = "", None, result.jira_error
                st.covers_from, st.ok_at, st.refreshed = result.covers_from, finished, not scheduled
                if scheduled:
                    st.next_attempt_at = None
            self.running = False
            self._save()
        if failed_for_good:
            notify.send_one(notify.cut(FAILED_TITLE, notify.TITLE_LIMIT), notify.cut(result.error, notify.BODY_LIMIT), "")


def register(tracker):
    standup = Standup(tracker)
    tracker.on_startup(standup.load)
    tracker.on_poll("act", standup.poll, locked=False)
    tracker.on_request_snapshot(standup.finalise)
    tracker.router.post_fixed("/api/standup/refresh", standup.refresh)
    return standup
