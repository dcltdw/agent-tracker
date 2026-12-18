"""The tracker's memory of one session: `<key>/tracker.json` (R-STO-13, R-STO-35, R-ENG-85).

`Memory` holds exactly the sixteen model keys. `Memory.from_json` reads tolerantly (unknown keys dropped, missing keys
default, bad enum values fall back); `to_json` is what is written. The engine reads each file once, at startup
(R-STO-81) and from then on compares the file with what it holds, rewriting the file when they differ (R-STO-14).
"""
from dataclasses import dataclass, fields

PRIORITIES = ("high", "medium", "low")
LIFECYCLES = ("active", "orphan", "done", "archived")


def _number(value, default):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _count(value, default):
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _text(value, default):
    return value if isinstance(value, str) else default


def _tab_no(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


@dataclass(slots=True)
class Memory:
    first_seen: float = 0.0
    priority: str = "medium"
    lifecycle: str = "active"
    parked: bool = False
    last_state: str = ""
    waiting_since: float | None = None   # start of the current wait (null while not waiting)
    alerted_at: float | None = None      # clock of the wait's first alert (Task 6); reminders do not move it
    reminders_sent: int = 0
    orphan_restart_at: float | None = None
    orphan_reason: str = ""
    log_offset: int = 0
    done_at: float | None = None
    done_seen_ts: float = 0.0
    record_mtime: float = 0.0
    record_path: str = ""
    tab_no: int | None = None

    @classmethod
    def from_json(cls, data):
        """A Memory from parsed tracker.json content (a dict), tolerantly (R-STO-35)."""
        d = cls()
        d.first_seen = _number(data.get("first_seen"), d.first_seen)
        priority = data.get("priority")
        d.priority = priority if priority in PRIORITIES else d.priority
        lifecycle = data.get("lifecycle")
        d.lifecycle = lifecycle if lifecycle in LIFECYCLES else d.lifecycle
        d.parked = data.get("parked") is True
        d.last_state = _text(data.get("last_state"), d.last_state)
        d.waiting_since = _number(data.get("waiting_since"), None)
        d.alerted_at = _number(data.get("alerted_at"), None)
        d.reminders_sent = _count(data.get("reminders_sent"), d.reminders_sent)
        d.orphan_restart_at = _number(data.get("orphan_restart_at"), None)
        d.orphan_reason = _text(data.get("orphan_reason"), d.orphan_reason)
        d.log_offset = _count(data.get("log_offset"), d.log_offset)
        d.done_at = _number(data.get("done_at"), None)
        d.done_seen_ts = _number(data.get("done_seen_ts"), d.done_seen_ts)
        d.record_mtime = _number(data.get("record_mtime"), d.record_mtime)
        d.record_path = _text(data.get("record_path"), d.record_path)
        d.tab_no = _tab_no(data.get("tab_no"))
        return d

    def to_json(self):
        return {f.name: getattr(self, f.name) for f in fields(self)}
