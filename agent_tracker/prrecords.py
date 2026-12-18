"""How a complete poll moves one PR's records (R-PRW-46 to R-PRW-49, R-PRW-66 to R-PRW-69).

`advance(state, obs, now, seed, wait_minutes)` takes the new observation, begins, keeps, holds, releases or ends the
`review`, `ci` and `comments` records, and returns the alerts that begin (plain dicts, review first, then CI, then comments:
`what` is `approved`, `changes`, `ci_failed` or `comments`). Sending them, and reminders (R-PRW-53 to R-PRW-57), are the
notification stage's: it slots in after the records here, working on `state.review`, `state.ci` and `state.comments`.
"""
from .prstate import new_record


def _alert(state, what, **extra):
    last = state.last
    return dict(key=state.key, what=what, repo=last["repo"], number=last["number"], title=last["title"], **extra)


def advance(state, obs, now, seed, wait_minutes):
    alerts = []
    if state.mark is None:               # a PR met at the seed poll, or saved without a mark: its comments are read (R-PRW-67)
        state.mark = max(obs["comment_times"], default=0.0)
    state.last = obs

    wanted = obs["review"] if obs["review"] in ("approved", "changes") and not obs["draft"] else None
    record = state.review
    if wanted is None:
        state.review = None                                     # ends silently (R-PRW-46, R-PRW-47)
    else:
        if record is None or record["kind"] != wanted:
            silent = seed and record is None                    # R-PRW-28
            record = state.review = new_record(wanted, now)
            if silent:
                pass
            elif wanted == "approved" and obs["ci"] in ("pending", "failed"):
                record["held"] = True                           # R-PRW-49
            else:
                alerts.append(_alert(state, wanted))
        if record["held"]:
            ci = obs["ci"]
            if ci in ("passed", "none") or (ci == "pending" and now >= record["since"] + wait_minutes * 60):
                record.update(held=False, since=now, reminders_sent=0, dismissed=False)
                alerts.append(_alert(state, "approved", ci_running=ci == "pending"))

    record = state.ci
    if obs["ci"] != "failed":
        state.ci = None
    elif record is None or record["kind"] != "failed":
        state.ci = new_record("failed", now)
        if not (seed and record is None):
            alerts.append(_alert(state, "ci_failed"))

    count, capped = state.new_comments()
    record = state.comments
    if not count:
        state.comments = None
    elif record is None or record["kind"] != "comments":
        state.comments = new_record("comments", now)
        alerts.append(_alert(state, "comments", count=count, capped=capped))
    return alerts
