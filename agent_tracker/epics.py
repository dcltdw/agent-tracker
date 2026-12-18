"""The ticket-to-epic lookup (06-model-features.md R-MOD-33 to R-MOD-42): which ticket keys a text holds, what `acli` says
about each, and the cache `epics.json`. The lookups are made by the tracker through `acli`, never by the model.

  ticket_keys(text, projects)                            the keys of a text (R-MOD-33)
  lookup(config, state_dir, keys, now, emit, write)      -> Lookup(epics, error): `epics[key]` is (epic key, name) or None
        `emit(line)` receives `epic lookup: <error>` for each failed key (R-MOD-39). `write` False (the preview command)
        leaves `epics.json` alone (R-MOD-42).
"""
import json
import os
import re
from typing import NamedTuple

from . import clock, model
from .fsutil import read_json, write_json

KEY = re.compile(r"(?<!\w)[A-Z][A-Z0-9]+-[0-9]+(?!\w)")
ISSUE_NOT_FOUND = re.compile(r"issue does not exist|issue not found|work ?item not found", re.I)
ACLI_SECONDS = 20
MAX_CALLS = 80
MAX_FAILURES = 3
DAY = 86400.0
NOT_FOUND_ERROR = "acli not found (set acli_path in config.json)"
CAP_ERROR = "stopped after 80 Jira lookups"


class Lookup(NamedTuple):
    epics: dict          # ticket key -> (epic key, epic name), or None for "no epic"
    error: str           # "" when every key was answered (R-MOD-58)


def ticket_keys(text, projects):
    """The words `<PROJECT>-<number>` of `text` whose project is listed, each once, in the order first seen (R-MOD-33)."""
    keys = []
    for found in KEY.finditer(text):
        key = found.group()
        if key.rpartition("-")[0] in projects and key not in keys:
            keys.append(key)
    return keys


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class _Cache:
    """`epics.json`: `{key: {"at", "epic", "name"}}`; an entry of another shape is ignored (R-MOD-36)."""

    def __init__(self, path, days):
        self.path = path
        data = read_json(path, None)
        self.entries = data if isinstance(data, dict) else {}
        self.keep = max(days, 0) * DAY
        self.changed = False

    def get(self, key, now):
        """(True, epic or None) when a fresh entry answers `key`, else (False, None)."""
        entry = self.entries.get(key)
        if not (isinstance(entry, dict) and _number(entry.get("at")) and isinstance(entry.get("epic"), str)
                and isinstance(entry.get("name") or "", str)):
            return False, None
        epic = entry["epic"]
        if now - entry["at"] >= (self.keep if epic else DAY):
            return False, None
        return True, ((epic, entry.get("name") or epic) if epic else None)

    def put(self, key, epic, now):
        self.entries[key] = {"at": now, "epic": epic[0] if epic else "", "name": epic[1] if epic else ""}
        self.changed = True


def _level(issue):
    kind = issue.get("issuetype") if isinstance(issue, dict) else None
    return kind.get("hierarchyLevel") if isinstance(kind, dict) else None


def view(program, key):
    """One `acli jira workitem view <key> --fields summary,parent,issuetype --json` call (R-MOD-34, R-MOD-76): (exit status,
    stderr text, stdout text). Raises OSError when `program` cannot run and TimeoutError after 20 seconds."""
    argv = [program, "jira", "workitem", "view", key, "--fields", "summary,parent,issuetype", "--json"]
    code, out, err = model.run_tool(argv, None, ACLI_SECONDS, model.tool_environment(program), model.home_folder())
    return code, err.decode("utf-8", "replace"), out.decode("utf-8", "replace")


MISSING, FAILED, ANSWERED = "missing", "failed", "answered"


def answer(program, key):
    """One lookup of `key` read as R-MOD-34, R-MOD-38, R-MOD-39: (ANSWERED, the JSON object), (MISSING, the output text) for
    an issue that does not exist, or (FAILED, the reason)."""
    try:
        code, err, out = view(program, key)
    except (OSError, ValueError, TimeoutError) as exc:
        reason = "timed out after %ds" % ACLI_SECONDS if isinstance(exc, TimeoutError) else str(exc)
        return FAILED, "acli failed to run: %s" % (" ".join(reason.split()) or type(exc).__name__)
    if code != 0:
        text = " ".join((err + " " + out).split())[:200]
        if ISSUE_NOT_FOUND.search(text):
            return MISSING, text
        return FAILED, "acli exit %d: %s" % (code, text)
    try:
        data = json.loads(out)
    except (ValueError, RecursionError):      # deeply nested output overflows the parser's stack
        return FAILED, "acli output was not JSON"
    if not isinstance(data, dict):
        return FAILED, "acli output was not an object"
    return ANSWERED, data


class _Asker:
    def __init__(self, config, cache, now, emit):
        self.config, self.cache, self.now, self.emit = config, cache, now, emit
        self.program = False          # not yet looked for
        self.calls = 0
        self.failures = 0             # in a row
        self.error = ""

    def _fail(self, key, reason):
        self.failures += 1
        self.error = "Jira lookup failed for %s: %s" % (key, reason)
        self.emit("epic lookup: " + self.error)

    def _may_call(self):
        if self.failures >= MAX_FAILURES:
            return False
        if self.program is False:
            self.program = model.find_program("acli", self.config.acli_path)
        if self.program is None:
            self.error = NOT_FOUND_ERROR
            return False
        if self.calls >= MAX_CALLS:
            self.error = self.error or CAP_ERROR
            return False
        return True

    def _answer(self, key):
        """The JSON object `acli` gives for `key`, None for "no such issue", or False for a failure (already recorded)."""
        self.calls += 1
        kind, value = answer(self.program, key)
        if kind == MISSING:
            self.failures = 0
            return None
        if kind == FAILED:
            self._fail(key, value)
            return False
        self.failures = 0
        return value

    def resolve(self, key, follow=True):
        """(answered, epic) for `key`: from the cache or one `acli` call (R-MOD-35, R-MOD-36)."""
        hit, epic = self.cache.get(key, self.now)
        if hit:
            return True, epic
        if not self._may_call():
            return False, None
        data = self._answer(key)
        if data is False:
            return False, None
        epic = None
        if data is not None:
            answered, epic = self._epic_of(key, data, follow)
            if not answered:
                return False, None
            if not follow and epic is None and _level(data.get("fields")) == -1:
                return True, None            # a subtask met as a parent gives no epic and is not kept as such
        self.cache.put(key, epic, self.now)
        return True, epic

    def _epic_of(self, key, data, follow):
        fields = data.get("fields")
        fields = fields if isinstance(fields, dict) else {}
        own = data.get("key") if isinstance(data.get("key"), str) and data.get("key") else key
        if _level(fields) == 1:
            summary = fields.get("summary")
            return True, (own, summary if isinstance(summary, str) and summary else own)
        parent = fields.get("parent")
        if not isinstance(parent, dict) or not isinstance(parent.get("key"), str) or not parent["key"]:
            return True, None
        pfields = parent.get("fields")
        if _level(pfields) == 1:
            summary = pfields.get("summary")
            return True, (parent["key"], summary if isinstance(summary, str) and summary else parent["key"])
        if _level(fields) == -1 and follow:
            return self.resolve(parent["key"], follow=False)
        return True, None


def lookup(config, state_dir, keys, now, emit, write):
    """Look every key up, in order (R-MOD-58). With no key nothing is read and `acli` is not looked for (R-MOD-59)."""
    if not keys:
        return Lookup({}, "")
    cache = _Cache(os.path.join(state_dir, "epics.json"), config.epic_cache_days)
    asker = _Asker(config, cache, now, emit)
    epics = {}
    for key in keys:
        epics[key] = asker.resolve(key)[1]
    if write and cache.changed:
        try:
            write_json(cache.path, cache.entries)
        except OSError as exc:
            emit("epic cache write failed: %r" % (exc,))
    return Lookup(epics, asker.error)
