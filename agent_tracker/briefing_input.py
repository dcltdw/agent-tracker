"""The morning briefing's input and output (R-MOD-11 to R-MOD-18): the prompt, the window, the sections of the input and the
check of what the model writes. Used by the tracker's morning run (briefing.py) and by `bin/briefing`.
"""
import os
from datetime import timedelta
from typing import NamedTuple

from . import clock, model, monthfile, windowread

PROMPT = """You write the user's morning "Pick up here" briefing for their agent sessions. It answers "what needs
doing today, and where do I pick up", not "what did we do yesterday".

Write only these bullets, with nothing before or after them:
- One bullet per initiative listed under INITIATIVES, in the order given (it is the user's priority order):
  "- **<initiative name>:** <the next action, and who holds it: the user, or an open session named by its title>".
  Mention past work only where it changes that next action.
- Then one bullet: "- **Waiting on others:** <who or what, briefly>", or "- **Waiting on others:** Nothing."
- If no initiatives are listed, write one bullet per open session instead, highest priority first.

Rules:
- About 150 words in total. Plain text. Ticket keys and PR numbers are fine; no links, no headings.
- Use only facts in the text below. If an initiative's next step isn't clear from it, say so in a few words.
- Never include secrets, tokens or credentials.
- Never start a line with a time such as "09:21", or with "#"."""

STATE_FILE_LIMIT = 60000
MAX_LINES, MAX_CHARACTERS = 10, 1500
WINDOW_SEARCH_DAYS = 30
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}


class Gathered(NamedTuple):
    text: str            # the model's input
    busy: bool           # a work-log line or a changed initiative file sits in the window (R-MOD-21)


def window_start(started_at, now, calendar):
    """The start of the window (R-MOD-13): `started_at` when it is a number, else the midnight that starts the latest
    working day before today, else the midnight 31 days before today."""
    if isinstance(started_at, (int, float)) and not isinstance(started_at, bool):
        return started_at
    today = clock.local_datetime(now).date()
    for back in range(1, WINDOW_SEARCH_DAYS + 1):
        day = today - timedelta(days=back)
        if calendar.is_working_day(day):
            return windowread.local_midnight(day)
    return windowread.local_midnight(today - timedelta(days=WINDOW_SEARCH_DAYS + 1))


def session_line(priority, parked, title, summary):
    """`- [high] Title: summary` (R-MOD-17)."""
    return "- [%s] %s: %s" % (priority + ", parked" if parked else priority, title, summary or "(no summary)")


def sort_open_sessions(sessions):
    """Unparked before parked, then high, medium, low, then by title in code point order (R-MOD-17). `sessions` are
    (priority, parked, title, summary)."""
    return sorted(sessions, key=lambda s: (bool(s[1]), PRIORITY_RANK.get(s[0], len(PRIORITY_RANK)), s[2]))


def _initiative(index, name, path, start, end):
    """(header line, state file block or None, changed in the window) of one initiative (R-MOD-16)."""
    try:
        info = os.stat(path)
    except OSError:
        return "%d. %s: state file %s is missing" % (index, name, path), None, False
    text = ""
    if not os.path.isdir(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    cut = text[:STATE_FILE_LIMIT]
    header = "%d. %s (state file %s, last changed %s)%s" % (index, name, path, windowread.stamp(info.st_mtime),
                                                          " [truncated]" if len(text) > STATE_FILE_LIMIT else "")
    block = "\n===== STATE FILE: %s (%s) =====\n%s\n" % (name, path, cut)
    return header, block, start < info.st_mtime <= end


def gather(config, worklog_dir, start, end, open_sessions):
    """The input of a run with the window `start` to `end` (R-MOD-11, R-MOD-12). `open_sessions` are the lines of
    `OPEN SESSIONS:` (`session_line`), already in order. Raises UnicodeDecodeError (or another OSError) for a file that
    cannot be read: the caller fails the attempt (R-MOD-31)."""
    lines = windowread.log_lines(worklog_dir, start, end)
    records = windowread.records(worklog_dir, start, end)
    initiatives = [_initiative(n, name, path, start, end) for n, (name, path) in enumerate(config.briefing_initiatives, 1)]
    head = [model.with_rules(PROMPT, config.prompt_rules), "\nWINDOW: %s to %s\n" % (windowread.stamp(start), windowread.stamp(end))]
    listed = "".join(h + "\n" for h, _b, _c in initiatives) or "(none listed)\n"
    opened = "".join(line + "\n" for line in open_sessions) or "(none)\n"
    logged = "".join(line + "\n" for line in lines) or "(none)\n"
    filed = "\n".join("### %s (%s, updated %s)\n%s" % (r.title, r.outcome, r.updated, r.body) for r in records) + "\n" if records else "(none)\n"
    text = "".join(head) + "\nINITIATIVES (priority order):\n" + listed + "\nOPEN SESSIONS:\n" + opened
    text += "\nWORK-LOG ENTRIES IN THE WINDOW:\n" + logged + "\nSESSION RECORDS UPDATED IN THE WINDOW:\n" + filed
    text += "".join(b for _h, b, _c in initiatives if b is not None)
    return Gathered(text, bool(lines) or any(c for _h, _b, c in initiatives))


def check(output):
    """(errors, lines) of the model's output (R-MOD-18): the stripped non-blank lines when there is no error."""
    lines = [line.rstrip() for line in output.strip().splitlines() if line.strip()]
    if not lines:
        return ["empty output"], []
    errors = []
    for line in lines:
        if not line.startswith("- "):
            errors.append("line does not start with '- ': " + model.quoted(line))
        elif monthfile.timed_bullet(line):
            errors.append("line looks like a timed work-log entry: " + model.quoted(line))
    if len(lines) > MAX_LINES:
        errors.append("%d lines (max %d)" % (len(lines), MAX_LINES))
    length = len("\n".join(lines))
    if length > MAX_CHARACTERS:
        errors.append("%d characters (max %d)" % (length, MAX_CHARACTERS))
    return errors, lines
