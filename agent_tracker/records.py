"""Published records (R-LOG-27 to R-LOG-36, R-LOG-56): the copy of a session's `record.md` under `<work log>/records/`."""
import os
import re

from . import clock
from .agentstate import _FRONTMATTER, _parse_frontmatter       # the record reader of R-SES-30 and R-SES-32
from .fsutil import write_atomic
from .monthfile import tidy

SLUG_LIMIT = 50
ID_LENGTH = 8


def split_record(text):
    """(fields, body) of a record text (R-LOG-33): CR LF becomes LF and the text is trimmed; without frontmatter the whole
    text is the body."""
    text = text.replace("\r\n", "\n").strip()
    match = _FRONTMATTER.match(text)
    if match is None:
        return {}, text
    body = text[match.end():]
    if body.startswith("\n"):
        body = body[1:]
    return _parse_frontmatter(match.group(1)), body.strip()


def slug(title):
    """R-LOG-28."""
    text = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:SLUG_LIMIT].rstrip("-")
    return text or "session"


def short_id(key):
    """R-LOG-29: the first 8 letters and digits of a Claude Code id, the last 8 of an OpenCode one."""
    ident = key[3:]
    if ident.startswith("ses_"):
        ident = ident[4:]
    ident = "".join(ch for ch in ident if ch.isalnum())
    if not ident:
        return "session"
    return ident[-ID_LENGTH:] if key.startswith("oc-") else ident[:ID_LENGTH]


def usable_path(stored):
    """A stored `record_path` is kept when it is relative and, with `.` and `..` resolved, names a place inside the
    work-log directory (R-LOG-31)."""
    if not stored or os.path.isabs(stored):
        return False
    resolved = os.path.normpath(stored)
    return resolved != "." and resolved != ".." and not resolved.startswith(".." + os.sep)


def _date(moment):
    return "%04d-%02d-%02d" % (moment.year, moment.month, moment.day)


def render(request, fields, body):
    """The published file (R-LOG-32, R-LOG-34)."""
    started = clock.local_datetime(request.first_seen)
    updated = clock.local_datetime(request.now)
    lines = ["---", "title: " + tidy(request.title), "session: " + request.key, "started: " + _date(started),
             "updated: %s %02d:%02d" % (_date(updated), updated.hour, updated.minute)]
    for name in ("weight", "outcome"):
        if isinstance(fields.get(name), str):
            lines.append("%s: %s" % (name, fields[name]))
    for name in ("tickets", "repos", "prs"):
        if isinstance(fields.get(name), list):
            lines.append("%s: [%s]" % (name, ", ".join(fields[name])))
    lines += ["---", "", body]
    return "\n".join(lines).replace("\r", "\n") + "\n"


def publisher(worklog_dir):
    """The `publisher(RecordRequest)` the engine calls (handoff.py): writes the copy and returns its relative path, or
    None when the record has no body. A write that fails raises (R-LOG-36)."""
    def publish(request):
        fields, body = split_record(request.text)
        if not body:
            return None
        relative = request.record_path
        if not usable_path(relative):
            moment = clock.local_datetime(request.now)
            relative = "records/%04d-%02d/%s-%s-%s.md" % (moment.year, moment.month, _date(moment),
                                                          slug(tidy(request.title)), short_id(request.key))
        path = os.path.join(worklog_dir, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_atomic(path, render(request, fields, body))
        return relative
    return publish


def published_body(worklog_dir, relative):
    """The body of the published copy as it is now, or "" when it is gone, unreadable or empty (R-LOG-21, R-ENG-91)."""
    if not usable_path(relative):
        return ""
    try:
        with open(os.path.join(worklog_dir, relative), encoding="utf-8") as f:
            return split_record(f.read())[1]
    except (OSError, ValueError):
        return ""
