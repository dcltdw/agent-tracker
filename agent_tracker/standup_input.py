"""The standup recap's input and output (R-MOD-43 to R-MOD-50): the last standup, the items of the window, their grouping
under epics, the input text and the check and numbering of what the model writes. Used by the tracker's scheduled run
(standup.py) and by `bin/standup` (standup_preview.py).

  plan(config, worklog_dir, calendar, now) -> Plan      the window and its items (raises on a file that cannot be read)
  build(config, plan, lookup) -> Built                  the model's input and the epics it names
  checker(sections) -> check                            `check(output) -> (errors, numbered lines)` for `model.attempt`
"""
import re
from datetime import datetime, timedelta
from typing import NamedTuple

from . import clock, epics, model, monthfile, windowread

PROMPT = """You write the user's standup recap for a project manager: what got done since the last team
standup. Nobody else on the team works on these tickets, so ticket keys, PR numbers and links mean
nothing to the reader. Use plain words.

Write only these bullets, with nothing before or after them:
- One bullet per epic listed under EPICS, in the order given, using the epic's name exactly as given:
  "- **<epic name>:** <one or two sentences on what was accomplished>".
- Then, for the entries under NO EPIC, one bullet per theme you choose, named in a few words
  (for example "Agent tracker" or "AI tooling"): "- **<theme>:** <one or two sentences>".
- Leave out an epic or theme whose entries are only housekeeping (branch or worktree cleanup, status
  page updates, rebases) or progress chatter.

Rules:
- About 200 words in total. Plain text. No ticket keys (like ABC-123), no PR or issue numbers (like
  #123), no links, no headings.
- Say what changed for the business or the team (shipped, decided, found, unblocked), not how it was
  done. Work still in progress may be mentioned as in progress.
- Use only facts in the text below. Don't invent outcomes.
- Never include secrets, tokens or credentials.
- Never start a line with a time such as "09:21", or with "#"."""

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SEARCH_DAYS = 60
RECORD_LIMIT = 1500
MAX_LINES, MAX_CHARACTERS = 12, 2000

_NAMED_LINE = re.compile(r"- \*\*[^*]+:\*\* \S")
_ANY_KEY = re.compile(r"(?<!\w)[A-Z][A-Z0-9]+-[0-9]+(?!\w)")
_NUMBER = re.compile(r"(?<![\w&])#[0-9]+(?!\w)")


class Item(NamedTuple):
    text: str            # what the input shows: a work-log line, or a record with its text
    keys: list           # its ticket keys (R-MOD-33), in order


class Plan(NamedTuple):
    standup: float       # the last standup before the run: the window's start
    end: float
    items: list


class Built(NamedTuple):
    text: str
    epics: list          # (epic key, epic name) of each section, in the input's order


def last_standup(now, config, calendar):
    """The latest standup time not after `now` (R-MOD-43): `standup_time` on a working day whose weekday is in
    `standup_days`, among the day itself and the 59 days before it; else seven days before today at that time."""
    today = clock.local_datetime(now).date()
    hour, minute = config.standup_time.hour, config.standup_time.minute
    for back in range(SEARCH_DAYS):
        day = today - timedelta(days=back)
        if day.weekday() in config.standup_days and calendar.is_working_day(day):
            moment = datetime(day.year, day.month, day.day, hour, minute).timestamp()
            if moment <= now:
                return moment
    day = today - timedelta(days=7)
    return datetime(day.year, day.month, day.day, hour, minute).timestamp()


def label(epoch):
    """`Mon 2026-03-02 11:00` (R-MOD-48, R-MOD-67)."""
    return "%s %s" % (WEEKDAYS[clock.local_datetime(epoch).weekday()], windowread.stamp(epoch))


def _line_item(line, projects):
    """The item of a work-log line, or None when it is a `Finished` line (R-MOD-45)."""
    text = line.split(" · ", 1)[1] if " · " in line else line
    if text.endswith(": Finished.") or text.startswith("Finished: "):
        return None
    cut = line.find("(record: ")
    if cut >= 0:
        line = line[:cut].rstrip()
    return Item(line, epics.ticket_keys(line, projects))


def _record_item(record, projects):
    body = record.body
    if len(body) > RECORD_LIMIT:
        body = body[:RECORD_LIMIT].rstrip() + " [truncated]"
    text = "[record: %s, %s, updated %s]\n%s" % (record.title, record.outcome, record.updated, body)
    return Item(text, epics.ticket_keys(record.tickets + "\n" + record.title, projects))


def plan(config, worklog_dir, calendar, now):
    """The window from the last standup to `now` and its items: the work-log lines, then the records (R-MOD-45)."""
    start = last_standup(now, config, calendar)
    projects = config.standup_jira_projects
    items = [item for item in (_line_item(l, projects) for l in windowread.log_lines(worklog_dir, start, now)) if item]
    items += [_record_item(r, projects) for r in windowread.records(worklog_dir, start, now)]
    return Plan(start, now, items)


def keys_of(items):
    """Every key of the items, once, in the order first seen (R-MOD-58)."""
    seen = []
    for item in items:
        seen += [k for k in item.keys if k not in seen]
    return seen


def _epic_order(key):
    head, sep, tail = key.rpartition("-")
    return (head, int(tail), key) if sep and tail.isdigit() else (key, -1, key)


def build(config, found, answers):
    """The input of R-MOD-47 and R-MOD-48 for the plan `found` and the epic answers `answers` (an `epics.Lookup`)."""
    groups, other = {}, []
    for item in found.items:
        epic = next((answers.epics[k] for k in item.keys if answers.epics.get(k)), None)
        if epic is None:
            other.append(item)
        else:
            groups.setdefault(epic[0], (epic[1], []))[1].append(item)
    order = sorted(groups, key=_epic_order)
    text = model.with_rules(PROMPT, config.prompt_rules)
    text += "\nLAST STANDUP: %s\nWINDOW: %s to %s\n" % (label(found.standup), windowread.stamp(found.standup),
                                                       windowread.stamp(found.end))
    text += "\nEPICS (in this order):\n" + ("".join("%d. %s\n" % (n, groups[k][0]) for n, k in enumerate(order, 1))
                                             or "(none)\n")
    if answers.error:
        text += "\nNOTE: the epic lookup was incomplete (%s), so some epic work may sit under NO EPIC.\n" % answers.error
    for key in order:
        text += "\n===== EPIC: %s =====\n" % groups[key][0] + "".join(i.text + "\n" for i in groups[key][1])
    text += "\n===== NO EPIC =====\n" + ("".join(i.text + "\n" for i in other) or "(none)\n")
    return Built(text, [(key, groups[key][0]) for key in order])


def checker(sections):
    """`check(output) -> (errors, lines)` for `model.attempt` (R-MOD-49, R-MOD-50); `sections` are the (epic key, name)
    pairs of the input. The accepted lines come back numbered."""
    def check(output):
        lines = [line.rstrip() for line in output.strip().splitlines() if line.strip()]
        if not lines:
            return ["empty output"], []
        errors = []
        for line in lines:
            if monthfile.timed_bullet(line):
                errors.append("line looks like a timed work-log entry: " + model.quoted(line))
            elif not _NAMED_LINE.match(line):
                errors.append("line is not '- **Name:** text': " + model.quoted(line))
            if _ANY_KEY.search(line):
                errors.append("line has a ticket key: " + model.quoted(line))
            if _NUMBER.search(line):
                errors.append("line has a #number: " + model.quoted(line))
            if "http://" in line or "https://" in line:
                errors.append("line has a link: " + model.quoted(line))
        if len(lines) > MAX_LINES:
            errors.append("%d lines (max %d)" % (len(lines), MAX_LINES))
        length = len("\n".join(lines))
        if length > MAX_CHARACTERS:
            errors.append("%d characters (max %d)" % (length, MAX_CHARACTERS))
        if errors:
            return errors, []
        return [], [_numbered(line, sections) for line in lines]
    return check


def _numbered(line, sections):
    for key, name in sections:
        prefix = "- **%s:**" % name
        if line.startswith(prefix):
            return "- **%s: %s:**%s" % (key.rpartition("-")[2], name, line[len(prefix):])
    return line
