"""The per-poll sequence: collect -> step -> act -> persist (09-decisions "The poll loop").

Later tasks add work to a poll by registering functions on the Tracker (`tracker.on_poll(phase, fn)`); fn receives the
PollContext. Phases run in PHASES order, each phase's functions in registration order:

  collect  outside the engine lock: slow outside work (gh, ps, OpenCode, title lookups). Put results in `ctx.data`.
  step     under the engine lock: update the in-memory state from the collected data and the previous poll.
  act      unlocked by default: notifications (osascript, up to 10 s), tab titles. Unlocked act functions run LAST, after
           persist and the snapshot, with the lock released; they take `tracker.lock` themselves around state they touch
           (R-MOD-82). An act function registered locked=True (work-log delivery) runs under the lock between step and
           persist.
  persist  under the engine lock: write tracker.json and the shared files. The snapshot is published right after the
           phase, still under the lock.

Run order: collect; then, holding the lock throughout, step -> locked act -> persist -> publish; then the unlocked act
functions. A poll whose locked part raises runs no act function (R-ENG-97).
"""
from . import clock
from .workcal import WorkCalendar

# step, locked act functions, persist and the snapshot publish form one critical section; unlocked act functions follow it.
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
