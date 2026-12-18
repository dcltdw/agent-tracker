"""Notifications: the text of an alert (R-ENG-52 to R-ENG-56), how a poll's alerts are batched (R-ENG-58, R-ENG-84) and
the `osascript` run that shows one (R-ENG-57, R-ENG-59, R-STO-73).

A step phase decides an alert is due and appends an Action of kind `alert` (`step.act("alert", title=, body=)`, built
with `compose`); `send_poll` is the act function that sends everything the poll collected, outside the engine lock, so
that an alert is never sent by a poll that failed (R-ENG-97). Other sources add to the same batch by appending
`Action("alert", key, title=, body=, pr=True)` (pull-request alerts: they sort after the session alerts and make the
batch title say "alerts") and `Action("digest", key, title=, body=)` (sent alone, after the alerts).
"""
import os
import signal
import subprocess

from . import testmode
from .facts import collapse

SCRIPT_SOUND = "display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)"
SCRIPT_QUIET = "display notification (item 2 of argv) with title (item 1 of argv)"
RUN_SECONDS = 10                      # real time a notification command may take (R-ENG-59)
TITLE_LIMIT, BODY_LIMIT, NEEDS_LIMIT = 100, 250, 140


def cut(text, limit):
    """`text` unchanged when it has at most `limit` characters, else its first limit-1 characters with trailing
    whitespace removed and `…` (R-ENG-55, R-ENG-56)."""
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _plain(value):
    return "" if value is None else collapse(str(value))


def minutes_text(minutes):
    """`background_wait_minutes` without a decimal point when whole, else as `%g` writes it (R-ENG-32)."""
    return str(int(minutes)) if float(minutes).is_integer() else "%g" % minutes


def hours_label(hours):
    """Reminder hours: no decimal point when whole, else one decimal place as `%.1f` writes it (R-ENG-19)."""
    return str(int(hours)) if float(hours).is_integer() else "%.1f" % hours


def needs_text(obs, config):
    """What the session needs, collapsed, cut to 140 characters and prefixed by its kind (R-ENG-54, R-ENG-55)."""
    text = cut(_plain(obs.needs), NEEDS_LIMIT)
    if not text:
        return ""
    if obs.kind == "permission":
        return "Permission: " + text
    if obs.kind == "question":
        return "Question: " + text
    if obs.kind == "background":
        return "Background work not back after %s+ min: %s" % (minutes_text(config.background_wait_minutes), text)
    return text


def compose(step, what, hours=None):
    """(title, body) of an alert of `what` (`first`, `reminder` with `hours`, `orphan`) for the session of `step`, from
    the title, summary, needs and orphan reason as they are at this poll (R-ENG-51 to R-ENG-56)."""
    obs, reason = step.obs, step.session.mem.orphan_reason
    name = _plain(obs.title)
    if what == "first":
        title = "⏳ " + name
    elif what == "reminder":
        title = "⏰ %s · waiting %sh" % (name, hours_label(hours))
    else:
        title = "🧹 %s · possibly orphaned" % name
    body = _plain(obs.summary) or name
    if what == "orphan":
        body += " · " + reason
    needs = needs_text(obs, step.config)
    if needs:
        body += " · Needs: " + needs
    return cut(collapse(title), TITLE_LIMIT), cut(collapse(body), BODY_LIMIT)


def osascript_argv(title, body, sound):
    """The arguments of one notification: the script lines, `--`, then the text as separate arguments (R-ENG-57)."""
    argv = [testmode.osascript_path(), "-e", "on run argv", "-e", SCRIPT_SOUND if sound else SCRIPT_QUIET,
            "-e", "end run", "--", title, body]
    if sound:
        argv.append(sound)
    return argv


def send_one(title, body, sound):
    """Run one notification. A failure is neither retried nor raised; a command still running after 10 seconds of real
    time is stopped (R-ENG-59)."""
    try:
        proc = subprocess.Popen(osascript_argv(title, body, sound), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, ValueError):      # also a NUL or a lone surrogate in the text: one failed notification
        return
    try:
        proc.wait(timeout=RUN_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.wait()


def batch(alerts):
    """The (title, body) pairs one poll sends for its alerts, session alerts first: each alone up to three, else one
    naming the first three (R-ENG-58). `alerts` are Actions of kind `alert`."""
    ordered = sorted(alerts, key=lambda a: bool(a.data.get("pr")))     # stable: session alerts keep their order
    pairs = [(a.data["title"], a.data["body"]) for a in ordered]
    if len(pairs) <= 3:
        return pairs
    word = "alerts" if any(a.data.get("pr") for a in ordered) else "agents"
    names = "; ".join(title for title, _body in pairs[:3])
    return [("%d %s need you" % (len(pairs), word), cut("%s; and %d more" % (names, len(pairs) - 3), BODY_LIMIT))]


def send_poll(ctx):
    """The act function: send the alerts of this poll, then its digest reminders (R-ENG-84). Takes no engine state."""
    actions = ctx.data.get("actions", [])
    sound = ctx.config.notification_sound
    for title, body in batch([a for a in actions if a.kind == "alert"]):
        send_one(cut(title, TITLE_LIMIT), cut(body, BODY_LIMIT), sound)
    for a in actions:
        if a.kind == "digest":
            send_one(cut(a.data["title"], TITLE_LIMIT), cut(a.data["body"], BODY_LIMIT), sound)
