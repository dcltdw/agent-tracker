"""The per-poll sequence: collect -> step -> act -> persist (09-decisions "The poll loop").

Later tasks add work to a poll by registering functions on the Tracker (`tracker.on_poll(phase, fn)`); fn receives the
PollContext. Phases run in PHASES order, each phase's functions in registration order:

  collect  outside the engine lock: slow outside work (gh, ps, OpenCode, title lookups). Put results in `ctx.data`.
  step     under the engine lock: update the in-memory state from the collected data and the previous poll.
  act      unlocked by default: notifications (osascript, up to 10 s), tab titles, work-log folding. Such a function takes
           `tracker.lock` itself around the state it touches (R-MOD-82).
  persist  under the engine lock: write tracker.json and the shared files. The snapshot is published right after the
           phase, still under the lock (R-MOD-82 keeps the slow work out of it).
"""
from . import clock
from .workcal import WorkCalendar

# step, act (when registered locked=True), persist and the snapshot publish form one critical section: the lock is held
# from the start of step to the end of publish_snapshot and released only around functions registered with locked=False,
# which therefore see state between phases.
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
