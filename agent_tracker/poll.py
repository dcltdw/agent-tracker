"""The per-poll sequence: collect -> step -> act -> persist (09-decisions "The poll loop").

Later tasks add work to a poll by registering functions on the Tracker (`tracker.on_poll(phase, fn)`); fn receives the
PollContext. Phases run in PHASES order, each phase's functions in registration order:

  collect  outside the engine lock: slow outside work (gh, ps, OpenCode, title lookups). Put results in `ctx.data`.
  step     under the engine lock: update the in-memory state from the collected data and the previous poll.
  act      under the engine lock: notifications, tab titles, work-log folding. A function that is slow may register with
           locked=False and take `tracker.lock` itself around the state it touches.
  persist  under the engine lock: write tracker.json and the shared files. The snapshot is published right after the
           phase, still under the lock (R-MOD-82 keeps the slow work out of it).
"""
from . import clock
from .workcal import WorkCalendar

PHASES = ("collect", "step", "act", "persist")


class PollContext:
    """What one poll knows. `now` is read once, at the start (R-STO-71); `calendar` is built from this poll's config and
    holidays.txt, so reading it can raise (R-STO-49). `data` is scratch space for the phases of this poll."""

    def __init__(self, tracker, config):
        self.tracker = tracker
        self.state_dir = tracker.state_dir
        self.worklog_dir = tracker.worklog_dir
        self.now = clock.now()
        self.config = config
        self.calendar = WorkCalendar.load(config, tracker.state_dir)
        self.data = {}
