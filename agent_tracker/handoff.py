"""What the engine hands to the work log (R-ENG-42 to R-ENG-45, R-ENG-90, R-ENG-91) and when.

The work-log files themselves (the month file, its entries, the published record copies) belong to the work-log stage.
This module is the seam: the engine decides *when* something is written and gives the writer plain data; the writer
(`worklog.py`, a later task) attaches itself with `WorkLog.attach(sink, publisher)`:

  sink(items)        called under the engine lock, in order, with a list of `LogLine` / `Finished` items. A raise fails
                     the poll (or the command); the log offsets of that delivery are then not saved, so nothing is lost.
  publisher(request) called under the engine lock with a `RecordRequest`; writes (or rewrites) the published copy of a
                     session's record and returns its path relative to the work-log directory, or None when the record
                     has no body (nothing published, R-ENG-45). A raise is logged as `record sync failed for <key>:
                     <repr>` and tried again at every poll (R-LOG-36).

Until a writer is attached the items wait in `WorkLog.pending` (handed to the sink on `attach`) and no record is read.

A poll collects its items in a `Batch` (`ctx.data["worklog"]`) while the session phases run and delivers it in the act
phase (`Engine.deliver_worklog`), so a poll that fails hands over nothing and a new session whose step failed is read
again from its start. A button builds its own Batch and delivers it before it answers.

What the engine takes from a session's folder, in the order of R-ENG-42: new `log.jsonl` lines (`take_lines`), a changed
`record.md` (`sync_record`), then, when the session becomes done, the final entry (`finished`).
"""
import json
import os
from dataclasses import dataclass
from datetime import datetime

from .log import log


@dataclass(slots=True)
class LogLine:
    """One complete line of a session's log.jsonl (R-ENG-43): `when` is the line's `ts` as epoch seconds (an
    offset-less stamp read as local time), `label` the session's title at the poll, `text` the line's text."""
    key: str
    when: float
    label: str
    text: str


@dataclass(slots=True)
class Finished:
    """The final entry of a session that became done (R-ENG-42): `when` is the clock. `logged` says log.jsonl held
    lines, `summary` is summary.txt's text (as read, not collapsed), `record_path` the published record's relative path
    ("" when there is none; the writer checks the copy is still readable, R-ENG-91). The writer picks the shape."""
    key: str
    when: float
    title: str
    logged: bool
    summary: str
    record_path: str


@dataclass(slots=True)
class RecordRequest:
    """A record to publish (R-ENG-45): `text` is record.md decoded as UTF-8, `record_path` what tracker.json holds
    ("" before the first publication), `first_seen` the day the session was first seen, `title` the current title."""
    key: str
    text: str
    title: str
    record_path: str
    first_seen: float
    now: float


class Batch:
    """The items one poll (or one button) hands over, and the log offsets that go with them."""

    def __init__(self):
        self.items = []
        self.offsets = {}              # key -> the log offset after this batch's lines (applied once delivered)

    def offset(self, session):
        return self.offsets.get(session.key, session.mem.log_offset)


class WorkLog:
    def __init__(self):
        self.sink = None
        self.publisher = None
        self.pending = []

    def attach(self, sink=None, publisher=None):
        if publisher is not None:
            self.publisher = publisher
        if sink is not None:
            self.sink = sink
            if self.pending:
                items, self.pending = self.pending, []
                sink(items)

    def deliver(self, engine, batch):
        """Hand the batch's items over and only then move the sessions' log offsets on."""
        if batch.items:
            if self.sink is None:
                self.pending.extend(batch.items)
            else:
                self.sink(batch.items)
        for key, offset in batch.offsets.items():
            session = engine.sessions.get(key)
            if session is not None:
                session.mem.log_offset = offset
        batch.items, batch.offsets = [], {}


# -- log.jsonl (R-STO-22, R-STO-23, R-STO-93) ---------------------------------------------------------------------------

def _parse_line(line):
    """(epoch, text) for a usable log line, else None (R-STO-23)."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or "ts" not in data or "text" not in data or not isinstance(data["ts"], str):
        return None
    try:
        when = datetime.fromisoformat(data["ts"]).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return when, str(data["text"])


def read_lines(path, offset):
    """(new offset, [(epoch, text)]): the complete lines of `path` from byte `offset` on. A trailing line without its
    newline waits; unusable lines are consumed and skipped; a file not longer than `offset` yields nothing and leaves
    the offset (R-STO-93)."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return offset, []
    end = data.rfind(b"\n") + 1
    if end == 0:
        return offset, []
    lines = []
    for raw in data[:end].split(b"\n")[:-1]:
        parsed = _parse_line(raw.decode("utf-8", errors="replace"))
        if parsed is not None:
            lines.append(parsed)
    return offset + end, lines


def take_lines(engine, batch, session):
    """R-ENG-43: the session's new complete log lines become entries labelled with its title as it is now."""
    path = os.path.join(session.folder(engine.tracker.state_dir), "log.jsonl")
    offset = batch.offset(session)
    new_offset, lines = read_lines(path, offset)
    if new_offset != offset:
        batch.offsets[session.key] = new_offset
    label = title_of(session)
    batch.items.extend(LogLine(session.key, when, label, text) for when, text in lines)


# -- record.md (R-ENG-45, R-ENG-90) ---------------------------------------------------------------------------------------

def sync_record(engine, session, now):
    """Publish a record.md that changed since the tracker last looked (its modification time differs from
    `record_mtime`). One that is not UTF-8 text is logged and not read again until it changes; a publication that fails is
    logged and tried again at the next poll."""
    worklog, mem = engine.worklog, session.mem
    if worklog.publisher is None:
        return
    path = os.path.join(session.folder(engine.tracker.state_dir), "record.md")
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return
    if mtime == mem.record_mtime:
        return
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, ValueError) as exc:                      # UnicodeDecodeError is a ValueError
        mem.record_mtime = mtime
        log("record sync failed for %s: %r" % (session.key, exc))
        return
    try:
        relative = worklog.publisher(RecordRequest(session.key, text, title_of(session), mem.record_path,
                                                   mem.first_seen, now))
    except Exception as exc:
        log("record sync failed for %s: %r" % (session.key, exc))
        return
    mem.record_mtime = mtime
    if relative:
        mem.record_path = relative


def take_files(engine, batch, session, now):
    """What a poll (or the Done button) takes from the folder before a final entry: log lines, then the record."""
    take_lines(engine, batch, session)
    sync_record(engine, session, now)


# -- the final entry (R-ENG-42) -------------------------------------------------------------------------------------------

def title_of(session):
    return session.obs.title if session.obs is not None else session.key


def finished(batch, session, now):
    """Queue the final entry unless the tracker has never seen the session show anything: no prompt, no summary text, no
    line in log.jsonl (an unreadable one counts) and no published record."""
    obs, mem = session.obs, session.mem
    logged = batch.offset(session) > 0
    shown = (obs is not None and bool(obs.prompt or obs.summary)) or logged or bool(mem.record_path)
    if shown:
        batch.items.append(Finished(session.key, now, title_of(session), logged, obs.summary if obs else "",
                                    mem.record_path))
