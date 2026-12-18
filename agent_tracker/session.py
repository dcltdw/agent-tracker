"""One session as the engine holds it: its memory (tracker.json), the facts last read, and runtime-only state.

Later tasks that need per-session runtime state (tab terminals, the last published record, a pending finish) add
attributes here, in `__init__`, with a comment naming the rule; anything that must survive a restart goes in `Memory`
(and so in tracker.json, whose sixteen keys are fixed by R-STO-13).
"""
import os

from .memory import Memory


class Session:
    def __init__(self, key, memory=None, obs=None):
        self.key = key
        self.harness = key[:2]                       # "cc" or "oc"
        self.mem = Memory() if memory is None else memory
        self.obs = obs                               # the last Observation read; None until facts were readable

    @property
    def archived(self):
        return self.mem.lifecycle == "archived"

    @property
    def has_row(self):
        """R-ENG-88, R-ENG-87: a session has a row when it holds readable facts and is not archived."""
        return self.obs is not None and not self.archived

    def folder(self, state_dir):
        return os.path.join(state_dir, self.key)
