"""PR notifications: the text of a first alert and of a reminder (R-PRW-58, R-PRW-59) and the reminders a record has
earned (R-PRW-53 to R-PRW-56).

The alerts are `Action("alert", key, pr=True, title=, body=)`, appended to the poll's actions during the locked step; the
unlocked `notify.send_poll` batches and sends them after the session alerts (R-PRW-60).
"""
from . import business
from .engine import Action
from .facts import collapse
from .notify import BODY_LIMIT, TITLE_LIMIT, cut, hours_label

ICONS = {"approved": "✅ Approved", "changes": "✋ Changes requested", "ci_failed": "❌ CI failed"}
REMINDER_TEXT = {"review": {"approved": "Approved %sh, not merged", "changes": "Changes requested %sh"},
                 "ci": {"failed": "CI failing %sh"}, "comments": {"comments": "New comments %sh, unread"}}
DIMENSION_OF = {"approved": "review", "changes": "review", "ci_failed": "ci", "comments": "comments"}
EPSILON = 1e-9           # the quotient is allowed one billionth for rounding (R-PRW-53)


def _body(alert):
    return cut(collapse(alert["title"]) or "%s#%s" % (alert["repo"], alert["number"]), BODY_LIMIT)


def _suffix(alert):
    return " · %s#%s" % (alert["repo"], alert["number"])


def first_alert(alert):
    """(title, body) of a first alert as `prrecords.advance` returns it."""
    what = alert["what"]
    if what == "comments":
        count = "%d%s" % (alert["count"], "+" if alert["capped"] else "")
        text = "💬 %s new comment%s" % (count, "" if alert["count"] == 1 and not alert["capped"] else "s")
    elif what == "approved" and alert.get("ci_running"):
        text = ICONS[what] + ", CI still running"
    else:
        text = ICONS[what]
    return cut(collapse(text + _suffix(alert)), TITLE_LIMIT), _body(alert)


def _action(alert, title, body):
    return Action("alert", alert["key"], pr=True, title=title, body=body)


def first_actions(alerts):
    """[(dimension, Action)] for the first alerts of one PR."""
    return [(DIMENSION_OF[a["what"]], _action(a, *first_alert(a))) for a in alerts]


def reminders(state, now, config, calendar, skip):
    """Count the reminders each alerting record of `state` has earned and return [(dimension, Action)] to send, at most one per
    record. `skip` names the dimensions whose record began at this poll and alerted (nothing to remind yet). An interval
    of 0 raises ZeroDivisionError (R-PRW-57: a quirk); a negative one earns nothing."""
    actions = []
    last = state.last
    alert = {"key": state.key, "repo": last["repo"], "number": last["number"], "title": last["title"]}
    for dimension in ("review", "ci", "comments"):
        record = getattr(state, dimension)
        if record is None or record["held"] or dimension in skip:
            continue
        waited = business.business_seconds(calendar, record["since"], now)
        due = business.reminders_due(waited, config.reminder_business_hours, EPSILON)
        if due <= record["reminders_sent"]:
            continue
        if config.hourly_reminders:
            hours = hours_label(config.reminder_business_hours * due)
            text = REMINDER_TEXT[dimension][record["kind"]] % hours
            actions.append((dimension, _action(alert, cut(collapse("⏰ " + text + _suffix(alert)), TITLE_LIMIT),
                                               _body(alert))))
        record["reminders_sent"] = due
    return actions
