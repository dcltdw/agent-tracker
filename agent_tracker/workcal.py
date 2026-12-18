"""Working days, the working window and business time (R-STO-45 to R-STO-48, 09-decisions "Reminders count business time").

A WorkCalendar is built once per poll from that poll's Config and holidays.txt; every later module that counts business
time (reminders, orphans, briefing/recap schedule, digest reminder, PR reminders) asks it, so the whole tracker sees one
calendar. All arithmetic is in the machine's local time zone.
"""
import calendar
import functools
import os
from datetime import date, datetime, time, timedelta


def _nth_weekday(year, month, weekday, n):
    """The n-th (1-based) given weekday of a month; n=-1 is the last."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = date(year, month, calendar.monthrange(year, month)[1])
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d):
    """A fixed-date holiday is observed on the Friday before a Saturday and the Monday after a Sunday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@functools.lru_cache(maxsize=None)
def _federal_days_generated_by(year):
    fixed = [date(year, 1, 1), date(year, 6, 19), date(year, 7, 4), date(year, 11, 11), date(year, 12, 25)]
    days = {_observed(d) for d in fixed}
    days.add(_nth_weekday(year, 1, 0, 3))    # third Monday of January
    days.add(_nth_weekday(year, 2, 0, 3))    # third Monday of February
    days.add(_nth_weekday(year, 5, 0, -1))   # last Monday of May
    days.add(_nth_weekday(year, 9, 0, 1))    # first Monday of September
    days.add(_nth_weekday(year, 10, 0, 2))   # second Monday of October
    days.add(_nth_weekday(year, 11, 3, 4))   # fourth Thursday of November
    return frozenset(days)


def is_federal_holiday(d):
    """Whether `d` (a date) is a US federal day off, observed days included (R-STO-47). 1 January of next year can be
    observed on 31 December of this one, so two years of holidays are consulted."""
    return d in _federal_days_generated_by(d.year) or d in _federal_days_generated_by(d.year + 1)


def load_extra_days(state_dir):
    """The dates in `<state dir>/holidays.txt` (R-STO-48): `#` starts a comment, blank and non-date lines are skipped,
    a missing file means none. A file that exists but cannot be read (a directory, say) raises: the poll fails
    (R-STO-49)."""
    try:
        with open(os.path.join(state_dir, "holidays.txt"), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return frozenset()
    days = set()
    for line in lines:
        text = line.split("#", 1)[0].strip()
        if not text:
            continue
        try:
            days.add(datetime.strptime(text, "%Y-%m-%d").date())
        except ValueError:
            continue
    return frozenset(days)


class WorkCalendar:
    def __init__(self, config, extra_days=frozenset()):
        self.config = config
        self.extra_days = extra_days

    @classmethod
    def load(cls, config, state_dir):
        return cls(config, load_extra_days(state_dir))

    def is_working_day(self, d):
        """`d` is a date. Working day: in `workdays`, not a federal holiday (when those are on), not in holidays.txt."""
        if d.weekday() not in self.config.workdays:
            return False
        if self.config.federal_holidays and is_federal_holiday(d):
            return False
        return d not in self.extra_days

    def window_on(self, d):
        """(start, end) epoch seconds of the working window on date `d`. An hour or minute out of range raises
        ValueError (R-STO-45 quirk), as does anything that counts business time with such a window."""
        w = self.config.workday
        start = datetime.combine(d, time(w.start_hour, w.start_minute)).timestamp()
        end = datetime.combine(d, time(w.end_hour, w.end_minute)).timestamp()
        return start, end

    def in_working_hours(self, epoch):
        """Whether `epoch` is on a working day at or after the window start and before its end (R-STO-60)."""
        d = datetime.fromtimestamp(epoch).date()
        if not self.is_working_day(d):
            return False
        start, end = self.window_on(d)
        return start <= epoch < end

    def business_seconds(self, start, end):
        """Seconds of working window on working days between two epoch times (0 when `end` <= `start`)."""
        first = datetime.fromtimestamp(start).date()
        last = datetime.fromtimestamp(end).date()
        total = 0.0
        self.window_on(first)  # a bad window fails even when there is nothing to count
        d = first
        while d <= last:
            w_start, w_end = self.window_on(d)  # always evaluated, so a bad window fails whatever the days are
            if self.is_working_day(d):
                lo, hi = max(start, w_start), min(end, w_end)
                if hi > lo:
                    total += hi - lo
            d += timedelta(days=1)
        return total

    def last_working_day_on_or_before(self, d, weekdays=None):
        """The latest working day at or before date `d` (optionally only among `weekdays`, Monday 0)."""
        for _ in range(3660):
            if self.is_working_day(d) and (weekdays is None or d.weekday() in weekdays):
                return d
            d -= timedelta(days=1)
        return d
