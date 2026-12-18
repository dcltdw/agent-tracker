"""The work-log writer (stage 4): turns the engine's hand-offs (handoff.py) into month-file entries and published records.

`register(engine)` attaches the sink and the publisher; it runs from `Engine.__init__`, so the writer is in place before the
first poll. `add_pickup_block(worklog_dir, epoch, lines)` is what the briefing calls to leave its block (R-LOG-22 to R-LOG-26).
"""
import re

from . import monthfile, records
from .handoff import Finished, LogLine
from .monthfile import entry_body, tidy

LEAD_LIMIT = 160
_SENTENCE_END = re.compile(r"[.!?](?=\s)")


def lead(body):
    """The first sentence of a record body, cut to 160 characters (R-LOG-20)."""
    text = tidy(body)
    found = _SENTENCE_END.search(text)
    if found:
        text = text[:found.end()]
    if len(text) > LEAD_LIMIT:
        text = text[:LEAD_LIMIT - 1].rstrip() + "…"
    return text


def final_body(worklog_dir, item):
    """The body of a final entry: the first shape that applies (R-ENG-42, R-LOG-19, R-LOG-21)."""
    body = records.published_body(worklog_dir, item.record_path) if item.record_path else ""
    if body:
        return entry_body(item.title, "Finished. %s (record: %s)" % (lead(body), item.record_path))
    if item.logged:
        return entry_body(item.title, "Finished.")
    summary = tidy(item.summary)
    if summary:
        return entry_body(item.title, "Finished. " + summary)
    return entry_body("", "Finished: " + item.title)


def sink(worklog_dir):
    """The `sink(items)` the engine calls: one entry per item, in order, each written whole before the next. An item that
    cannot be written raises, leaving the earlier ones in the file (R-LOG-14, R-LOG-61)."""
    def write(items):
        for item in items:
            if isinstance(item, LogLine):
                body = entry_body(item.label, item.text)
            elif isinstance(item, Finished):
                body = final_body(worklog_dir, item)
            else:
                continue
            monthfile.update_month(worklog_dir, item.when, lambda text: monthfile.add_entry(text, item.when, body))
    return write


def add_pickup_block(worklog_dir, epoch, briefing_lines):
    """Leave the day's "Pick up here" block in the work log (R-LOG-22 to R-LOG-25); `epoch` is when the briefing run
    started; `briefing_lines` are complete `- ` bullets, empty ones are dropped (monthfile.add_block). True when the file changed, False when the day already had a block."""
    return monthfile.update_month(worklog_dir, epoch, lambda text: monthfile.add_block(text, epoch, briefing_lines))


def register(engine):
    worklog_dir = engine.tracker.worklog_dir
    engine.worklog.attach(sink(worklog_dir), records.publisher(worklog_dir))
