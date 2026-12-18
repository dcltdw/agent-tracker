"""The monthly digest reminder (R-LOG-37 to R-LOG-47): the `digest` member of the snapshot, the notification and digest.json.

`register(tracker)` runs from `Engine.__init__`. Each poll (step phase, under the lock) lists the pending months and, on a
working day inside the working window, queues one `Action("digest", ...)` for notify.send_poll unless one went out today;
the unlocked act function after it records the day (memory, then digest.json). The snapshot holds only the pending month
names; the request-time finaliser makes the labels and commands, so a month that does not exist (`2025-13`) breaks
`GET /api/state` (R-LOG-46) without failing the poll.
"""
import os
import re
import sys
from datetime import datetime

from . import clock, fsutil
from .log import log

BIN_NAME = "worklog-digest"
_MONTH_FILE = re.compile(r"\d{4}-\d{2}\.md")        # str patterns match any Unicode digit, as R-LOG-37 wants


def pending_months(worklog_dir, now):
    """The `YYYY-MM` names of past months with a log entry and no digest file, oldest first (R-LOG-37). Names compare as
    text, so a year written in non-ASCII digits is never pending."""
    here = datetime.fromtimestamp(now)
    current = "%04d-%02d" % (here.year, here.month)
    try:
        names = os.listdir(worklog_dir)
    except OSError:
        return []
    months = [n[:-3] for n in names if _MONTH_FILE.fullmatch(n) and n[:-3] < current]
    return sorted(m for m in months if not os.path.exists(os.path.join(worklog_dir, "digests", m + ".md")))


_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
          "December")


def label(month):
    """`February 2026`; raises ValueError for a month that does not exist (R-LOG-46)."""
    parsed = datetime.strptime(month, "%Y-%m")        # ASCII digits only, months 1 to 12, years 1 to 9999
    return "%s %d" % (_NAMES[parsed.month - 1], parsed.year)


def command_for(app_dir, month, home):
    """`<app dir>/bin/worklog-digest <month>` with the home folder written `~` (R-LOG-39)."""
    path = os.path.join(app_dir, "bin", BIN_NAME)
    base = home[:-1] if home.endswith("/") else home
    if base and path.startswith(base + "/"):
        path = "~" + path[len(base):]
    return "%s %s" % (path, month)


def _collapse(text):
    return " ".join(text.split())


def compose(months, app_dir, home):
    """(title, body) of the reminder (R-STO-60); makes the label of a lone month, so it can raise (R-LOG-46)."""
    commands = [command_for(app_dir, m, home) for m in months]
    if len(months) == 1:
        title = "\U0001F5D3 Monthly digest due · %s" % label(months[0])
    else:
        title = "\U0001F5D3 %d monthly digests due" % len(months)
    return _collapse(title), _collapse("Run: " + "; ".join(commands))


class DigestReminder:
    def __init__(self, tracker):
        self.tracker = tracker
        # the path the tracker was started through, symbolic links not resolved (R-LOG-39)
        self.app_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        self.reminded_day = None          # remembered in memory too, so deleting digest.json does not bring it back (R-LOG-43)

    def home(self):
        return os.environ.get("HOME", "")

    def contribute(self, snapshot, ctx):
        config = ctx.config if ctx else self.tracker.config
        if not config.digest_reminder:
            return
        now = ctx.now if ctx else clock.now()
        snapshot["digest"] = [{"month": m} for m in pending_months(self.tracker.worklog_dir, now)]

    def finalise(self, snapshot, now):
        """Request time: make the full rows (label, command); a month with no label breaks the request (R-LOG-46)."""
        home = self.home()
        snapshot["digest"] = [{"month": r["month"], "label": label(r["month"]),
                               "command": command_for(self.app_dir, r["month"], home)} for r in snapshot["digest"]]

    def _already_today(self, ctx, today):
        if self.reminded_day == today:
            return True
        data = fsutil.read_json(os.path.join(ctx.state_dir, "digest.json"), None)
        if isinstance(data, dict) and data.get("last_reminded_day") == today:
            self.reminded_day = today
            return True
        return False

    def step(self, ctx):
        config = ctx.config
        if not config.digest_reminder:
            return
        months = pending_months(ctx.worklog_dir, ctx.now)
        if not months or not ctx.calendar.in_working_hours(ctx.now):
            return
        today = datetime.fromtimestamp(ctx.now).date().isoformat()
        if self._already_today(ctx, today):
            return
        try:
            title, body = compose(months, self.app_dir, self.home())
        except Exception as exc:
            log("digest reminder check failed: %r" % (exc,))
            return
        from .engine import Action      # late: engine imports this module
        ctx.data.setdefault("actions", []).append(Action("digest", "digest", title=title, body=body))
        ctx.data["digest_day"] = today

    def act(self, ctx):
        """After the notifications went out: record the day (R-LOG-43, R-LOG-44)."""
        today = ctx.data.get("digest_day")
        if not today:
            return
        self.reminded_day = today
        try:
            fsutil.write_json(os.path.join(ctx.state_dir, "digest.json"), {"last_reminded_day": today})
        except Exception as exc:
            log("digest reminder state write failed: %r" % (exc,))


def register(tracker):
    reminder = DigestReminder(tracker)
    tracker.contribute_snapshot(reminder.contribute)
    tracker.on_request_snapshot(reminder.finalise)
    tracker.on_poll("step", reminder.step)
    tracker.on_poll("act", reminder.act)
    return reminder
