"""`bin/agent-state`: what agents write into their session folder (R-STO-15..18, R-STO-28, R-STO-82, R-SES-24..42).

`main(argv)` returns the exit status and prints through sys.stdout/sys.stderr. It never talks to the tracker. A failure
it does not check for (an unwritable folder) propagates as an exception: the script exits 1 with a traceback and with
nothing on stdout (R-SES-27)."""
import json
import os
import re
import sys

from . import clock, keys, paths
from .fsutil import read_json, write_atomic, write_json

USAGE = ('usage: agent-state title <key> "<text>" | summary <key> "<text>" | log <key> "<text>" | done <key>\n'
         '       | record <key> "<text>"|-   ("-" reads the record from stdin)\n'
         '       | release-note <key> <TICKET> "<one sentence>"\n'
         'key looks like cc-<session id>; Claude Code shows it in the SessionStart context.\n')
COMMANDS = ("title", "summary", "log", "done", "record", "release-note")
TEXT_LIMIT = 500
TITLE_LIMIT = 80
RECORD_LIMIT = 6000
NOTE_LIMIT = 300
WORD_LIMITS = (("normal", 120), ("major", 450))
_WEIGHTS = tuple(w for w, _ in WORD_LIMITS)
OUTCOMES = ("shipped", "partial", "abandoned", "finding", "in-progress")
MISSING_FRONTMATTER = "missing frontmatter: start with a '---' line, end it with another"
_TICKET = re.compile(r"[A-Z][A-Z0-9]+-[0-9]+", re.ASCII)
_URL = re.compile(r"\b(?:https?://|www\.)", re.IGNORECASE)
_FRONTMATTER = re.compile(r"---\n(.*?)\n---", re.DOTALL)


def main(argv):
    """Run one command (`argv` without the program name); return the exit status."""
    if len(argv) < 2 or argv[0] not in COMMANDS:
        return _usage()
    cmd, key, args = argv[0], argv[1], argv[2:]
    if not keys.is_session_key(key):
        sys.stderr.write("bad key %r: expected cc-<id> or oc-<id>\n" % key)
        return 2
    folder = os.path.join(paths.state_dir(), key)
    if not os.path.isdir(folder):
        sys.stderr.write("unknown session key %s (no tracker state yet)\n" % key)
        return 1
    handler = _HANDLERS[cmd]
    return handler(folder, key, args)


def _usage():
    sys.stderr.write(USAGE)
    return 2


def _refuse(heading, reasons):
    sys.stderr.write(heading + ":\n" + "".join("- %s\n" % r for r in reasons))
    return 2


def _done(message):
    sys.stdout.write(message + "\n")
    sys.stdout.flush()
    return 0


def _clean_text(args, collapse=False):
    """R-STO-15: stripped, cut to 500 characters; a title also has whitespace runs collapsed, is cut to 80 and
    stripped again. None when the text is missing or blank."""
    if not args:
        return None
    text = args[0].strip()
    if not text:
        return None
    text = text[:TEXT_LIMIT]
    if collapse:
        text = re.sub(r"\s+", " ", text)[:TITLE_LIMIT].strip()
    return text


def _title(folder, key, args):
    text = _clean_text(args, collapse=True)
    if text is None:
        return _usage()
    write_atomic(os.path.join(folder, "title.txt"), text + "\n")
    return _done("title saved")


def _summary(folder, key, args):
    text = _clean_text(args)
    if text is None:
        return _usage()
    write_atomic(os.path.join(folder, "summary.txt"), text + "\n")
    return _done("summary saved")


def _log(folder, key, args):
    text = _clean_text(args)
    if text is None:
        return _usage()
    line = json.dumps({"ts": clock.iso_local(clock.now()), "text": text}, ensure_ascii=False) + "\n"
    data = line.encode("utf-8")
    fd = os.open(os.path.join(folder, "log.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return _done("logged")


def _mark_done(folder, key, args):
    now = clock.now()
    write_json(os.path.join(folder, "done.json"), {"by": "agent", "epoch": float(now), "ts": clock.iso_local(now)})
    return _done("marked %s done" % key)


# --- records ----------------------------------------------------------------------------------------------------------

def _unquote(text):
    return text.strip("'\"")


def _parse_frontmatter(block):
    """{key: str | list of str}: R-SES-32."""
    fields = {}
    for line in block.split("\n"):
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        name, value = name.strip(), value.strip()
        if value.startswith("[") and value.endswith("]") and len(value) >= 2:
            fields[name] = [_unquote(item.strip()) for item in value[1:-1].split(",") if item.strip()]
        else:
            fields[name] = _unquote(value)
    return fields


def split_record(record):
    """(fields, body) of a normalised record (R-SES-30, R-SES-32, R-SES-38); fields is None without frontmatter."""
    match = _FRONTMATTER.match(record)
    if match is None:
        return None, record.strip()
    body = record[match.end():]
    if body.startswith("\n"):
        body = body[1:]
    return _parse_frontmatter(match.group(1)), body.strip()


def record_reasons(record):
    """The reasons a normalised record is refused for, in order (R-SES-30..38); empty when it is good."""
    fields, body = split_record(record)
    if fields is None:
        return [MISSING_FRONTMATTER]
    reasons = []
    if len(record) > RECORD_LIMIT:
        reasons.append("record is %d characters; the limit is %d" % (len(record), RECORD_LIMIT))
    weight = fields.get("weight")
    if weight == "housekeeping":
        reasons.append("housekeeping sessions don't write a record; log lines are enough")
    elif weight not in _WEIGHTS:
        reasons.append("weight must be major or normal")
    if fields.get("outcome") not in OUTCOMES:
        reasons.append("outcome must be one of " + ", ".join(OUTCOMES))
    for name in ("tickets", "repos", "prs"):
        if name in fields and not isinstance(fields[name], list):
            reasons.append("%s must be a list, e.g. %s: [PROJ-123]" % (name, name))
    tickets = fields.get("tickets")
    if isinstance(tickets, list):
        bad = [t for t in tickets if not _TICKET.fullmatch(t)]
        if bad:
            reasons.append("not ticket keys: " + ", ".join(bad))
    if not body:
        reasons.append("the record has no body")
    elif weight in _WEIGHTS:
        count, limit = len(body.split()), dict(WORD_LIMITS)[weight]
        if count > limit:
            reasons.append("%s records are at most %d words; this one has %d" % (weight, limit, count))
    return reasons


def _record(folder, key, args):
    if not args:
        return _usage()
    text = sys.stdin.read() if args[0] == "-" else args[0]
    record = text.replace("\r\n", "\n").strip()
    reasons = record_reasons(record)
    if reasons:
        return _refuse("record not saved", reasons)
    write_atomic(os.path.join(folder, "record.md"), record + "\n")
    return _done("record saved")


# --- release notes ----------------------------------------------------------------------------------------------------

def note_reasons(ticket, sentence):
    """The reasons a trimmed ticket and sentence are refused for (R-SES-40)."""
    reasons = []
    if not _TICKET.fullmatch(ticket):
        reasons.append("ticket must look like PROJ-123")
    if not sentence:
        reasons.append("the note is empty")
    elif "\n" in sentence or "\r" in sentence:
        reasons.append("the note must be one line")
    if len(sentence) > NOTE_LIMIT:
        reasons.append("the note is %d characters; the limit is %d" % (len(sentence), NOTE_LIMIT))
    if _URL.search(sentence):
        reasons.append("the note must not contain a URL")
    return reasons


def _release_note(folder, key, args):
    if len(args) != 2:
        return _usage()
    ticket, sentence = args[0].strip(), args[1].strip()
    reasons = note_reasons(ticket, sentence)
    if reasons:
        return _refuse("release note not saved", reasons)
    path = os.path.join(folder, "release-notes.json")
    notes = read_json(path, None)
    if not isinstance(notes, dict):
        notes = {}
    now = clock.now()
    notes[ticket] = {"text": sentence, "written_at": clock.iso_local(now), "epoch": float(now)}
    write_json(path, notes)
    return _done("release note saved for %s" % ticket)


_HANDLERS = {"title": _title, "summary": _summary, "log": _log, "done": _mark_done, "record": _record,
             "release-note": _release_note}
