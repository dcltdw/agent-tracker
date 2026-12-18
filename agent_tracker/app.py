"""The tracker process: HTTP server thread + main-thread poll loop + one engine lock (09-decisions "Architecture").

`Tracker` is the object every later task extends. Extension points:

  tracker.on_startup(fn)               fn(tracker) at startup step 3 (load shared state and tracker.json files), before the
                                       port is bound (R-STO-81, R-MOD-28, R-MOD-56, R-MOD-83)
  tracker.on_poll(phase, fn, locked)   work for the per-poll collect/step/act/persist sequence (see poll.py); act is
                                       unlocked by default and runs AFTER persist and the snapshot; act functions
                                       registered locked=True run before persist, under the lock
  tracker.contribute_snapshot(fn)      fn(snapshot, ctx) adds members to GET /api/state (see snapshot.py); runs under
                                       the lock at publish time and stores plain data
  tracker.on_request_snapshot(fn)      fn(snapshot, now): request-time finaliser run on a copy of the published snapshot
                                       for each GET /api/state, with the clock at that moment (R-ENG-01); it sets `now`
                                       and, later, per-row wait seconds (R-ENG-08). Must not touch engine state.
  tracker.router                       HTTP routes (see server.py); `routes.register_core_routes` is this stage's
  tracker.set_known_keys(s, p)         the session and PR keys the POST pipeline answers 404 against (R-STO-26/27)
  tracker.lock                         the one engine lock; take it for every command that touches engine state
  tracker.publish_snapshot(ctx=None)   rebuild the snapshot (call with the lock held, e.g. after a button command)
  tracker.config / tracker.calendar    the settings and calendar of the latest poll (port/backfill_days: startup_config)
"""
import copy
import signal
import threading
import time
import traceback

from . import briefing, clock, paths, prs, release, routes, standup, statedir, testmode
from .config import load_config
from .engine import Engine
from .log import log
from .poll import PHASES, PollContext
from .server import Router, start_server
from .snapshot import base_snapshot
from .workcal import WorkCalendar

MAX_WAIT = threading.TIMEOUT_MAX   # Event.wait raises OverflowError beyond this
MIN_POLL_WAIT = 0.5          # seconds: polls never start closer together than this (R-STO-44)
DEFAULT_POLL_SECONDS = 5


def _set_now(snapshot, now):
    snapshot["now"] = now


def validate_port(port):
    """`port` must be an integer from 0 to 65535 (0: a free port chosen by the OS). Anything else stops the tracker
    before it binds anything, with a traceback and no `cannot bind` line (R-STO-90 quirk)."""
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("port must be an integer from 1 to 65535 (or 0), not %r" % (port,))
    return port


class Tracker:
    def __init__(self):
        self.app_root = paths.app_root()
        self.version = paths.version()
        self.state_dir = paths.state_dir()
        self.worklog_dir = paths.worklog_dir()
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.router = Router()
        routes.register_core_routes(self.router)
        self.startup_config = None        # config.json as read at startup: `port` and `backfill_days` are taken from it
        self.config = load_config(self.state_dir)
        self.calendar = WorkCalendar(self.config)
        self.last_poll = None             # the clock at the start of the latest completed poll
        self._startup_steps = []
        self._phases = {phase: [] for phase in PHASES}
        self._contributors = []
        self._snapshot = {}
        self._finalisers = [_set_now]
        self._session_keys = frozenset()
        self._pr_keys = frozenset()
        self._last_error = None
        self.engine = Engine(self)        # the sessions and their step each poll (engine.py)
        prs.register(self)                # the PR watcher (prs.py); its act work runs after the engine's
        briefing.register(self)           # the morning briefing (briefing.py)
        standup.register(self)            # the standup recap (standup.py)
        release.register(self)            # the "Not yet in prod" cards (release.py)

    # -- extension points
    def on_startup(self, fn):
        self._startup_steps.append(fn)

    def on_poll(self, phase, fn, locked=None):
        """Register fn(ctx) for a phase. `locked` defaults to False for collect and act, True for step and persist.
        Step and persist always run under the lock, so `locked=False` for them is refused (ValueError)."""
        if phase not in self._phases:
            raise ValueError("unknown poll phase %r" % (phase,))
        if locked is False and phase in ("step", "persist"):
            raise ValueError("the %s phase always runs locked" % phase)
        self._phases[phase].append((fn, phase in ("step", "persist") if locked is None else locked))

    def contribute_snapshot(self, fn):
        self._contributors.append(fn)

    def on_request_snapshot(self, fn):
        self._finalisers.append(fn)

    def set_known_keys(self, session_keys, pr_keys):
        with self.lock:
            self._session_keys = frozenset(session_keys)
            self._pr_keys = frozenset(pr_keys)

    def known_session_keys(self):
        with self.lock:
            return self._session_keys

    def known_pr_keys(self):
        with self.lock:
            return self._pr_keys

    def publish_snapshot(self, ctx=None):
        """Build the snapshot from the current state and publish it. Call with `self.lock` held (the poll does)."""
        now = ctx.now if ctx else clock.now()
        snapshot = base_snapshot(self.config, now, self.last_poll)
        for contribute in self._contributors:
            contribute(snapshot, ctx)
        with self.lock:
            self._snapshot = snapshot

    def request_snapshot(self):
        """A copy of the published snapshot, made under the lock, with every request-time finaliser applied (the
        finalisers run with the clock read once, now). The caller serialises it."""
        with self.lock:
            snapshot = copy.deepcopy(self._snapshot)
            now = clock.now()
            for finalise in self._finalisers:
                finalise(snapshot, now)
        return snapshot

    # -- one poll
    def poll_once(self):
        """One poll (R-STO-40: config.json is re-read at its start; holidays.txt too, via the calendar)."""
        # port and backfill_days keep their startup values for everyone reading the per-poll config (R-STO-41)
        config = load_config(self.state_dir)._replace(port=self.startup_config.port,
                                                      backfill_days=self.startup_config.backfill_days)
        with self.lock:
            self.config = config
        ctx = PollContext(self, config)
        for fn, locked in self._phases["collect"]:
            self._run(fn, ctx, locked)
        # One continuous hold of the lock: step, the locked act functions (work-log delivery), persist and the snapshot.
        # Then the lock is released and the unlocked act functions run (notifications, tab labels): they see a finished
        # poll, no button can interleave with a half-delivered one, and tracker.json is already written when a
        # notification goes out. If a locked phase raises, no act function runs (R-ENG-97).
        with self.lock:
            for fn, locked in self._phases["step"]:
                fn(ctx)
            for fn, locked in self._phases["act"]:
                if locked:
                    fn(ctx)
            for fn, locked in self._phases["persist"]:
                fn(ctx)
            self.calendar = ctx.calendar
            self.last_poll = ctx.now
            self.publish_snapshot(ctx)
        for fn, locked in self._phases["act"]:
            if not locked:
                fn(ctx)

    def _run(self, fn, ctx, locked):
        if locked:
            with self.lock:
                fn(ctx)
        else:
            fn(ctx)

    def _poll_guarded(self):
        """A poll that raises is logged as `poll failed: <repr>` plus the traceback; the same error as the previous
        poll's is not logged again, and a good poll forgets it (R-STO-49)."""
        try:
            self.poll_once()
            self._last_error = None
        except Exception as exc:
            error = repr(exc)
            if error != self._last_error:
                self._last_error = error
                log("poll failed: %s\n%s" % (error, traceback.format_exc()))

    def _wait_after(self, started):
        poll_seconds = self.config.poll_seconds
        if not isinstance(poll_seconds, (int, float)) or poll_seconds != poll_seconds or poll_seconds == float("inf"):
            poll_seconds = DEFAULT_POLL_SECONDS
        return min(MAX_WAIT, max(MIN_POLL_WAIT, poll_seconds - (time.monotonic() - started)))

    def poll_loop(self):
        """Polls until stopped: the first at once, each later one `poll_seconds` after the last one started (R-STO-44).
        Counting the poll in test mode is not guarded: an error there ends the process (R-STO-89)."""
        while not self.stop_event.is_set():
            started = time.monotonic()
            self._poll_guarded()
            testmode.bump_poll_count()
            self.stop_event.wait(self._wait_after(started))

    # -- the process
    def run(self):
        """Startup in the spec's order, then the loop; returns the exit status."""
        statedir.ensure_state_dir(self.state_dir)                                   # (1)
        self.startup_config = self.config = load_config(self.state_dir)             # (2)
        self.set_known_keys(*statedir.scan_keys(self.state_dir))                    # (3)
        for step in self._startup_steps:
            step(self)
        port = validate_port(self.startup_config.port)                              # (4)
        try:
            server = start_server(port, self.router, self)
        except OSError as exc:
            log("cannot bind 127.0.0.1:%s: %s" % (port, exc.strerror or exc))
            return 1
        port = server.server_address[1]
        with self.lock:
            self.publish_snapshot()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda signum, frame: self.stop_event.set())
        log("agent tracker started: http://127.0.0.1:%d/ (state %s)" % (port, self.state_dir))   # (5)
        try:
            self.poll_loop()                                                        # (6)
        finally:
            server.shutdown()
            server.server_close()
        log("stopping")
        return 0


def main():
    return Tracker().run()
