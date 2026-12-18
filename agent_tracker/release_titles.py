"""The Jira titles of a card's tickets (06-model-features.md R-MOD-75, R-MOD-76): which tickets are asked for in a poll and
what `acli` says. Runs outside the engine lock, in the collect phase.

`Titles(config, titles, now)` holds the stored `titles` (read only) and the entries stamped in this poll (`stamped`);
`ask(keys)` looks up the keys that have no fresh title, newest first.
"""
from . import clock, epics, model
from .log import log

DAY = 86400.0
MAX_ASKS = 10             # per poll
MAX_CLOCK_SECONDS = 5     # of the clock, since the first lookup of the poll


def fresh(entry, now):
    """A stored entry younger than a day; at exactly a day it is asked for again."""
    return now - entry["at"] < DAY


def _summary(program, key):
    """The title `acli` gives for `key` (possibly empty); a failure is a ValueError with the reason for the log."""
    kind, value = epics.answer(program, key)
    if kind != epics.ANSWERED:
        raise ValueError(value)
    fields = value.get("fields")
    summary = fields.get("summary") if isinstance(fields, dict) else None
    return summary.strip() if isinstance(summary, str) else ""


class Titles:
    def __init__(self, config, titles, now):
        self.config, self.titles, self.now = config, titles, now
        self.stamped = {}             # key -> {"at", "title"} written by this poll's lookups
        self.program = False          # not yet looked for
        self.asks = 0
        self.first = None             # the clock at the first lookup

    def _needs(self, key):
        if key in self.stamped:
            return False
        entry = self.titles.get(key)
        return entry is None or not fresh(entry, self.now)

    def _may_ask(self):
        if self.asks >= MAX_ASKS:
            return False
        if self.first is not None and clock.now() - self.first >= MAX_CLOCK_SECONDS:
            return False
        if self.program is False:
            self.program = model.find_program("acli", self.config.acli_path)
        return self.program is not None

    def ask(self, keys):
        for key in keys:
            if not self._needs(key):
                continue
            if not self._may_ask():
                return
            if self.first is None:
                self.first = clock.now()
            self.asks += 1
            old = (self.titles.get(key) or {}).get("title", "")
            title = old
            try:
                found = _summary(self.program, key)
                title = found or old
            except ValueError as exc:
                log("release notes: no Jira title for %s: %s" % (key, exc))
            self.stamped[key] = {"at": self.now, "title": title}
