"""What the model features read from a time window (R-MOD-13 to R-MOD-15): the work-log lines and the published records
whose time falls in it. Shared by the briefing and the standup recap (R-MOD-45); the standup recap reuses `log_lines`,
`records` and `stamp` as they are.

Reading a file that is not valid UTF-8 raises UnicodeDecodeError: the caller fails its attempt (R-MOD-31, R-MOD-53).
"""
import os
import re
from datetime import datetime, timedelta
from typing import NamedTuple

from . import clock, monthfile

_DAY_HEADING = re.compile(r"## (\d{4}-\d\d-\d\d)(?!\w)")
_UPDATED = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2}) +(\d{1,2}):(\d{1,2})$", re.ASCII)


def stamp(epoch):
    """`YYYY-MM-DD HH:MM` in local time (R-MOD-12)."""
    moment = clock.local_datetime(epoch)
    return "%04d-%02d-%02d %02d:%02d" % (moment.year, moment.month, moment.day, moment.hour, moment.minute)


def local_midnight(day):
    """The epoch of the local midnight that starts the date `day`."""
    return datetime(day.year, day.month, day.day).timestamp()


def months(first_day, last_day):
    """`(year, month)` pairs from the month of the date `first_day` to that of `last_day`, in order."""
    year, month = first_day.year, first_day.month
    out = []
    while (year, month) <= (last_day.year, last_day.month):
        out.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def log_lines(worklog_dir, start, end):
    """The timed bullets of the month files from `start` to `end` whose time is after `start` and not after `end`, each as
    `<date> <bullet text>`, in file order, month by month (R-MOD-14)."""
    out = []
    for year, month in months(clock.local_datetime(start).date(), clock.local_datetime(end).date()):
        text = monthfile.read_month(os.path.join(worklog_dir, "%04d-%02d.md" % (year, month)))
        date = None
        for line in (text or "").split("\n"):
            heading = _DAY_HEADING.match(line)
            if heading:
                date = heading.group(1)
                continue
            bullet = monthfile.timed_bullet(line)
            if date is None or bullet is None:
                continue
            try:
                moment = datetime(int(date[:4]), int(date[5:7]), int(date[8:10]), int(bullet.group(1)),
                                  int(bullet.group(2))).timestamp()
            except (ValueError, OverflowError, OSError):         # not a real date or time (`25:00`)
                continue
            if start < moment <= end:
                out.append("%s %s" % (date, line[2:]))
    return out


class Record(NamedTuple):
    title: str          # the front matter's title, else the file name
    outcome: str        # the front matter's outcome, else `?`
    updated: str        # the front matter's `updated` text as written
    tickets: str        # the front matter's `tickets` value as written ("" when none)
    body: str           # the text after the closing line, trimmed


def _front_matter(text):
    """(fields, body) of a file that begins with a `---` line and has a closing `---` line, else None (R-MOD-15)."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return None
    close = lines.index("---", 1)
    fields = {}
    for line in lines[1:close]:
        if ":" in line:
            name, value = line.split(":", 1)
            fields[name.strip()] = value.strip()
    return fields, "\n".join(lines[close + 1:]).strip()


def _updated_epoch(text):
    found = _UPDATED.match(text)
    if not found:
        return None
    try:
        return datetime(*(int(g) for g in found.groups())).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def records(worklog_dir, start, end):
    """The published records updated after `start` and not after `end`: the `.md` files of `records/<YYYY-MM>/` for each
    month from 31 days before `start` to `end`, in month order and file-name order (R-MOD-15)."""
    first = clock.local_datetime(start).date() - timedelta(days=31)
    out = []
    for year, month in months(first, clock.local_datetime(end).date()):
        folder = os.path.join(worklog_dir, "records", "%04d-%02d" % (year, month))
        try:
            names = sorted(name for name in os.listdir(folder) if name.endswith(".md"))
        except (FileNotFoundError, NotADirectoryError):
            continue
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as f:
                parsed = _front_matter(f.read())
            if parsed is None:
                continue
            fields, body = parsed
            moment = _updated_epoch(fields.get("updated", ""))
            if moment is None or not start < moment <= end:
                continue
            out.append(Record(fields.get("title") or name, fields.get("outcome") or "?", fields["updated"],
                              fields.get("tickets", ""), body))
    return out
