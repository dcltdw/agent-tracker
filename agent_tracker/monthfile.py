"""The month file `<work log dir>/YYYY-MM.md`: where an entry or a "Pick up here" block goes in the text (R-LOG-01 to
R-LOG-13, R-LOG-22 to R-LOG-26, R-LOG-57 to R-LOG-60).

`add_entry` and `add_block` are pure text functions (old text or None -> new text); `update_month` does the file
work: read (a missing, empty or unreadable file is a new one), change, write whole by replacement.
"""
import os
import re
import threading

from . import clock
from .fsutil import write_atomic

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
BODY_LIMIT = 400
BLOCK_HEADING = "### Pick up here"

_write_lock = threading.Lock()      # the briefing's thread and the poll both read-modify-write month files
_DAY_HEADING = re.compile(r"## (\d{4}-\d\d-\d\d)(?!\w)")           # Unicode digits and letters, R-LOG-04
_TIMED_BULLET = re.compile(r"- (\d\d):(\d\d)(?!\w)")                # R-LOG-10


def day_heading(line):
    """The match of a day heading (R-LOG-04) at the start of `line`, or None; group 1 is the date text."""
    return _DAY_HEADING.match(line)


def timed_bullet(line):
    """The match of a timed bullet (R-LOG-10) at the start of `line`, or None."""
    return _TIMED_BULLET.match(line)


def tidy(text):
    """Whitespace runs become one space and the edges are trimmed (R-LOG-07: what `str.split()` calls whitespace)."""
    return " ".join(text.split())


def entry_body(label, text):
    """`<label>: <text>`, the label or the text alone when the other is empty, cut to 400 characters (R-LOG-06, R-LOG-08)."""
    label, text = tidy(label), tidy(text)
    body = "%s: %s" % (label, text) if label and text else label or text
    if len(body) > BODY_LIMIT:
        body = body[:BODY_LIMIT - 1].rstrip() + "…"
    return body


def local_parts(epoch):
    """(date text, `HH:MM`, datetime) of an instant in local time. A time with no local equivalent between the years 1
    and 9999 raises OverflowError (R-LOG-57)."""
    try:
        moment = clock.local_datetime(epoch)
    except (ValueError, OSError, OverflowError) as exc:
        raise OverflowError("%s: %s" % (epoch, exc)) from None
    return "%04d-%02d-%02d" % (moment.year, moment.month, moment.day), "%02d:%02d" % (moment.hour, moment.minute), moment


def _heading(moment):
    return "## %04d-%02d-%02d (%s)" % (moment.year, moment.month, moment.day, WEEKDAYS[moment.weekday()])


def _lines(text, moment):
    """The file's lines: LF only, trailing empty lines dropped (R-LOG-12); a new or empty file is its title (R-LOG-02)."""
    if not text:
        return ["# Work log: %s %d" % (MONTHS[moment.month - 1], moment.year)]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return lines or [""]


def _day_headings(lines):
    return [(i, m.group(1)) for i, line in enumerate(lines) if (m := _DAY_HEADING.match(line))]


def _is_day_heading(line):
    return _DAY_HEADING.match(line) is not None


def _new_section(lines, date, moment, body):
    """Insert a day section whose lines are `heading + body` where R-LOG-03 says; `body` is the section's own lines."""
    section = [_heading(moment)] + body
    for index, found in _day_headings(lines):
        if found > date:
            lines[index:index] = section + [""]
            return
    lines.extend([""] + section)


def _section(lines, date):
    """(heading index, end index) of the first section for `date`, or None (R-LOG-04)."""
    headings = _day_headings(lines)
    for n, (index, found) in enumerate(headings):
        if found == date:
            return index, headings[n + 1][0] if n + 1 < len(headings) else len(lines)
    return None


def _has_block(lines, heading, end):
    return heading + 1 < end and lines[heading + 1].startswith(BLOCK_HEADING)


def _block_end(lines, heading, end):
    """Index after the block of a day (R-LOG-22), or None when the day has none (R-LOG-25)."""
    if not _has_block(lines, heading, end):
        return None
    index = heading + 2
    while index < end and lines[index].startswith("- ") and not _TIMED_BULLET.match(lines[index]):
        index += 1
    return index


def _join(lines):
    return "\n".join(lines) + "\n"


def add_entry(text, epoch, body):
    """The month file's new text with the entry `- HH:MM · <body>` added (R-LOG-05, R-LOG-09 to R-LOG-11)."""
    date, hhmm, moment = local_parts(epoch)
    lines = _lines(text, moment)
    entry = "- %s · %s" % (hhmm, body)
    found = _section(lines, date)
    if found is None:
        _new_section(lines, date, moment, [entry])
        return _join(lines)
    heading, end = found
    timed = [(i, m.group(1) + ":" + m.group(2)) for i in range(heading + 1, end) if (m := _TIMED_BULLET.match(lines[i]))]
    position = next((i for i, t in timed if t > hhmm), None)
    if position is None:
        position = timed[-1][0] + 1 if timed else heading + 1
    block_end = _block_end(lines, heading, end)
    new = [entry]
    if block_end is not None:
        position = max(position, block_end)
        if position == block_end:
            new = ["", entry]                                        # the first entry below a block follows a blank line
    lines[position:position] = new
    after = position + len(new)
    if after < len(lines) and _is_day_heading(lines[after]):
        lines.insert(after, "")                                      # R-LOG-11
    return _join(lines)


def add_block(text, epoch, briefing_lines):
    """The month file's new text with the day's "Pick up here" block, or None when the day already has one (R-LOG-22
    to R-LOG-25). `epoch` is when the briefing run started. Callers pass complete `- ` bullet lines (R-LOG-22; the
    block is the heading plus the run of `- ` lines that are not timed bullets); each line has its whitespace collapsed
    (R-LOG-23) and a line that is empty after that is dropped."""
    date, hhmm, moment = local_parts(epoch)
    lines = _lines(text, moment)
    block = ["%s (%s)" % (BLOCK_HEADING, hhmm)] + [t for t in (tidy(line) for line in briefing_lines) if t]
    found = _section(lines, date)
    if found is None:
        _new_section(lines, date, moment, block)
        return _join(lines)
    heading, end = found
    if _has_block(lines, heading, end):
        return None
    following = heading + 1
    blank_after = following < len(lines) and lines[following] != ""
    lines[following:following] = block + ([""] if blank_after else [])
    return _join(lines)


def month_path(worklog_dir, moment):
    return os.path.join(worklog_dir, "%04d-%02d.md" % (moment.year, moment.month))


def read_month(path):
    """The file's text, or None for a new one: missing, empty or unreadable (R-LOG-02, R-LOG-59). A file that is not
    UTF-8 text or is a folder raises (R-LOG-14, R-LOG-59)."""
    try:
        with open(path, encoding="utf-8") as f:                      # CR LF and lone CR are line ends (R-LOG-12)
            return f.read() or None
    except (FileNotFoundError, PermissionError):
        return None


def update_month(worklog_dir, epoch, change):
    """Apply `change(old text or None) -> new text or None` to the month file of the local month of `epoch`; None writes
    nothing. The file is written whole by replacement with mode 0600 (R-LOG-13)."""
    moment = local_parts(epoch)[2]
    path = month_path(worklog_dir, moment)
    with _write_lock:
        new = change(read_month(path))
        if new is None:
            return False
        os.makedirs(worklog_dir, exist_ok=True)
        write_atomic(path, new)
        return True
