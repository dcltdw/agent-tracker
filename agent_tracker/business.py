"""Business-time helpers the engine's rules share (R-ENG-81 to R-ENG-83, R-ENG-19, R-ENG-22).

The calendar itself (working days, the window, holidays) is `workcal.WorkCalendar`, built once per poll by the
PollContext; these functions turn its answers into the numbers the rules talk about.
"""
import math

HOUR = 3600.0


def business_seconds(calendar, start, end):
    """Business time between two epoch times; 0 when the wait begins after `end` (R-ENG-81). A `start` that is not a
    number raises (the poll fails, R-ENG-97)."""
    if end <= start:
        return 0.0
    return calendar.business_seconds(start, end)


def hours_text(hours):
    """A configured hour count as the rules write it: without a decimal point when whole, else as Python writes it
    (`8`, `0.5`, `-1`; R-ENG-22)."""
    if isinstance(hours, float) and hours.is_integer():
        return str(int(hours))
    return str(hours)


def reminders_due(waited_seconds, interval_hours, epsilon=0.0):
    """How many reminders the wait has earned: the floor of waited hours over the interval (R-ENG-19). An interval of
    0 raises ZeroDivisionError (R-ENG-99, a quirk), `epsilon` is the rounding allowance of R-PRW-53, and a negative one gives a number below 0 (no reminder is due)."""
    return math.floor(waited_seconds / (interval_hours * HOUR) + epsilon)


def waited_at_least(waited_seconds, hours):
    """Whether `waited_seconds` of business time has reached `hours` business hours (R-ENG-22)."""
    return waited_seconds >= hours * HOUR
