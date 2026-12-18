"""The morning briefing (06-model-features.md R-MOD-19 to R-MOD-31, R-MOD-84): when a run starts, the worker thread that
makes it, what a finished run writes (`briefing.json`, the "Pick up here" block, the snapshot's `briefing`), Refresh.

A run is a worker thread: the poll that starts it, and every later poll and request, go on while the model is out
(R-MOD-19). The engine lock is taken only for short reads and writes of the state held here; it is never held across the
model call, the reading of the input or the work-log write. The model call itself is `model.attempt`; the input and the
check of the output are `briefing_input`.

  poll (act phase, unlocked)   `Briefing.poll`: decides whether a scheduled run is due (R-MOD-19, R-MOD-22)
  POST /api/briefing/refresh   `Briefing.refresh` (R-MOD-24 to R-MOD-27), a fixed route: the body is not read
  snapshot                     `briefing` is made at request time by `finalise` (R-MOD-29)
  startup                      `Briefing.load`: reads `briefing.json` leniently (R-MOD-30), a `running` file is a failed
                               attempt (R-MOD-28)
"""
import os
import threading
from typing import List, NamedTuple, Optional

from . import briefing_input, clock, model, notify, rows, worklog
from .fsutil import read_json, write_json
from .log import log
from .server import error_response, json_response

STATUSES = ("", "ok", "running", "retry", "failed", "skipped")
RETRY_SECONDS = 1800
MAX_ATTEMPTS = 3
FAILED_TITLE = "⚠️ Briefing failed"
RESTART_ERROR = "the tracker restarted during a run"

SCHEDULED, REFRESH_MORNING, REFRESH_AGAIN = "scheduled", "refresh-morning", "refresh-again"


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def day_text(epoch):
    moment = clock.local_datetime(epoch)
    return "%04d-%02d-%02d" % (moment.year, moment.month, moment.day)


class State:
    """`briefing.json` (01-storage.md Formats): ten members, read leniently (R-MOD-30)."""

    def __init__(self):
        self.attempts = 0
        self.covers_from = None
        self.day = ""
        self.error = ""
        self.lines: List[str] = []
        self.next_attempt_at = None
        self.refreshed_at = None
        self.started_at = None
        self.status = ""
        self.written_at = None

    @classmethod
    def from_json(cls, data):
        state = cls()
        if not isinstance(data, dict):
            return state
        for name in ("covers_from", "day", "error", "next_attempt_at", "refreshed_at", "started_at", "written_at"):
            if name in data:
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
        return {"attempts": self.attempts, "covers_from": self.covers_from, "day": self.day, "error": self.error,
                "lines": list(self.lines), "next_attempt_at": self.next_attempt_at, "refreshed_at": self.refreshed_at,
                "started_at": self.started_at, "status": self.status, "written_at": self.written_at}


class Job(NamedTuple):
    kind: str
    start: float                  # the clock when the run started: the window's end and the block's heading time
    config: object
    calendar: object
    worklog_dir: str
    sessions: list                # the lines of OPEN SESSIONS
    started_at: object            # `started_at` and `covers_from` of the state when the run began
    covers_from: object
    previous_status: str


class Result(NamedTuple):
    kind: str                     # `ok`, `skipped` or `fail`
    lines: list = []
    covers_from: Optional[float] = None
    error: str = ""


def notify_silently(title, body):
    """Send a silent notification without holding anything up (R-MOD-22, R-ENG-57)."""
    def send():
        notify.send_one(notify.cut(title, notify.TITLE_LIMIT), notify.cut(body, notify.BODY_LIMIT), "")
    threading.Thread(target=send, daemon=True).start()


class Briefing:
    def __init__(self, tracker):
        self.tracker = tracker
        self.state = State()          # guarded by tracker.lock
        self.running = False          # a run is out (guarded by tracker.lock)
        self.path = os.path.join(tracker.state_dir, "briefing.json")

    # -- startup (R-MOD-28, R-MOD-30)
    def load(self, tracker):
        if not os.path.exists(self.path):
            return
        self.state = State.from_json(read_json(self.path, None))
        st = self.state
        if st.status != "running":
            return
        st.error = RESTART_ERROR
        if st.attempts >= MAX_ATTEMPTS:
            st.status, st.next_attempt_at = "failed", None
            notify_silently(FAILED_TITLE, RESTART_ERROR)
        else:
            st.status, st.next_attempt_at = "retry", clock.now() + RETRY_SECONDS
        self._save()

    def _save(self):
        try:
            write_json(self.path, self.state.to_json())
        except OSError as exc:
            log("briefing state write failed: %r" % (exc,))

    # -- the snapshot (R-MOD-29): made per request from the state held here
    def finalise(self, snapshot, now):
        st = self.state
        snapshot["briefing"] = {
            "enabled": self.tracker.config.briefing, "day": st.day, "lines": list(st.lines),
            "status": "running" if self.running else st.status, "error": st.error, "written_at": st.written_at,
            "refreshed_at": st.refreshed_at, "running": self.running}

    # -- starting a run
    def open_session_lines(self):
        """OPEN SESSIONS (R-MOD-17); called with the lock held."""
        entries = []
        for session in self.tracker.engine.sessions.values():
            if session.has_row and session.mem.lifecycle != "done":
                row = rows.row(session)
                entries.append((row["priority"], row["parked"], row["title"], row["summary"]))
        return [briefing_input.session_line(*entry) for entry in briefing_input.sort_open_sessions(entries)]

    def _begin(self, kind, now, config, calendar):
        """Count the run and mark it running; start the worker. Called with the lock held and no run out."""
        st = self.state
        today = day_text(now)
        job = Job(kind, now, config, calendar, self.tracker.worklog_dir, self.open_session_lines(), st.started_at,
                  st.covers_from, st.status)
        if kind == SCHEDULED:
            if st.day != today:                       # the day's first morning run (R-MOD-23)
                st.attempts, st.error, st.day = 0, "", today
            st.attempts += 1
        elif kind == REFRESH_MORNING and st.day != today:      # R-MOD-26
            st.attempts, st.error, st.day = 0, "", today
        st.status = "running"
        self.running = True
        self._save()
        threading.Thread(target=self._work, args=(job,), daemon=True, name="briefing").start()

    def poll(self, ctx):
        """A scheduled run is due at the first poll of a working day at or after `briefing_time` that has no morning run
        yet, and, in the retry state, at the first poll that has reached `next_attempt_at` (R-MOD-19, R-MOD-22)."""
        config = ctx.config
        if not config.briefing:
            return
        with self.tracker.lock:
            if self.running:
                return
            moment = clock.local_datetime(ctx.now)
            if moment.hour * 60 + moment.minute < config.briefing_time.minutes:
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
        """POST /api/briefing/refresh (R-MOD-24 to R-MOD-27)."""
        tracker = self.tracker
        with tracker.lock:
            if not tracker.config.briefing:
                return error_response(404, "the briefing is turned off")
            if self.running:
                return error_response(409, "a briefing is already being written")
            now = clock.now()
            written = _number(self.state.written_at)
            again = written is not None and day_text(written) == day_text(now)
            self._begin(REFRESH_AGAIN if again else REFRESH_MORNING, now, tracker.config, tracker.calendar)
        return json_response(202, {"ok": True})

    # -- the worker (no lock held while it reads, calls the model or writes the work log)
    def _produce(self, job):
        try:
            if job.kind == REFRESH_AGAIN and _number(job.covers_from) is not None:
                start = job.covers_from
            else:
                start = briefing_input.window_start(job.started_at, job.start, job.calendar)
            gathered = briefing_input.gather(job.config, job.worklog_dir, start, job.start, job.sessions)
        except Exception as exc:                         # R-MOD-31: the model is not called
            return Result("fail", error="briefing failed: %r" % (exc,))
        if job.kind == SCHEDULED and not gathered.busy:  # R-MOD-21
            return Result("skipped", covers_from=start)
        outcome = model.attempt(job.config, gathered.text, briefing_input.check, "briefing", log)
        if not outcome.ok:
            return Result("fail", error=outcome.error)
        return Result("ok", outcome.value, start)

    def _work(self, job):
        try:
            result = self._produce(job)
        except Exception as exc:                         # nothing here is expected to raise; never lose the run
            result = Result("fail", error="briefing failed: %r" % (exc,))
        self._finish(job, result)

    def _finish(self, job, result):
        finished = clock.now()
        commit_error = None
        if result.kind == "ok" and job.kind != REFRESH_AGAIN:       # R-MOD-20: the block, with the run's start time
            try:
                worklog.add_pickup_block(job.worklog_dir, job.start, result.lines)
            except Exception as exc:
                commit_error = exc
        failed_for_good = False
        with self.tracker.lock:
            st = self.state
            if result.kind == "ok":
                st.lines, st.status, st.error = list(result.lines), "ok", ""
                if job.kind == REFRESH_AGAIN:                       # R-MOD-25
                    st.refreshed_at = finished
                else:
                    st.started_at, st.covers_from, st.written_at = job.start, result.covers_from, finished
                    st.next_attempt_at = None
            elif result.kind == "skipped":                          # R-MOD-21
                st.status, st.error, st.next_attempt_at = "skipped", "", None
            elif job.kind == REFRESH_AGAIN:                         # R-MOD-25: lines and status stay
                st.status, st.error = job.previous_status, result.error
            elif job.kind == REFRESH_MORNING:                       # R-MOD-27: no notification, no attempt used
                st.error, st.next_attempt_at = result.error, finished
                st.status = "failed" if st.attempts >= MAX_ATTEMPTS else "retry"
            else:                                                   # R-MOD-22
                st.error = result.error
                failed_for_good = st.attempts >= MAX_ATTEMPTS
                st.status = "failed" if failed_for_good else "retry"
                st.next_attempt_at = None if failed_for_good else finished + RETRY_SECONDS
            self.running = False
            if commit_error is None:
                self._save()
        if commit_error is not None:                                # R-MOD-84: the file keeps `running`, no retry follows
            log("briefing commit failed: %r" % (commit_error,))
        if failed_for_good:
            notify.send_one(notify.cut(FAILED_TITLE, notify.TITLE_LIMIT), notify.cut(result.error, notify.BODY_LIMIT), "")


def register(tracker):
    briefing = Briefing(tracker)
    tracker.on_startup(briefing.load)
    tracker.on_poll("act", briefing.poll, locked=False)
    tracker.on_request_snapshot(briefing.finalise)
    tracker.router.post_fixed("/api/briefing/refresh", briefing.refresh)
    return briefing
