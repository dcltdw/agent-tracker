"""The OpenCode collector (R-SES-64 to R-SES-103, R-ENG-64, R-ENG-65, R-ENG-66, R-ENG-102).

Each poll the tracker asks OpenCode for its sessions with `opencode api get <path>` (one process per request) and turns
the answers into facts: `<state dir>/oc-<id>/facts.json` (written here, at the end of a poll that went through) and one
Observation per session for the engine. Runs in the unlocked collect phase and touches no engine state except `engine.oc_logged_reason` (the failure last
logged, R-SES-81): what it needs to
remember between polls (the prompt and reply a session already has, the `updated` time last seen) is read back from the
facts files, which is also what a restart starts from.

A poll has two parts with two kinds of failure:
  `_gather`   the requests, up to the pieces the later steps need (ids, directories, the shape of the lists). A failed
              call or a wrong shape here makes the poll *unreachable* (R-SES-81): `health.oc_reachable` false, the known
              sessions keep their facts and only their title and summary are re-read (stale observations, R-ENG-102).
  `_build`    the facts of each session and the message lookups. A failed lookup is just empty text (R-SES-83); a wrong
              shape met here is not caught, so the whole poll is abandoned (R-SES-80, a quirk), which also leaves every
              Claude Code session untouched.
"""
import json
import os
import subprocess
from urllib.parse import quote

from . import archive, facts as factsmod, keys
from .collect_claude import Collection
from .fsutil import read_json, write_json
from .log import log
from .statedir import scan_keys

TIMEOUT = 15            # seconds a request may take (R-SES-84)
MAX_PAGES = 20          # list pages per poll (R-SES-68)
MAX_LOOKUPS = 10        # sessions given message lookups per poll (R-SES-103)
UNTITLED = "(untitled session)"
LIST_PATH = "/api/session?parentID=null&limit=100"
SHAPE_ERRORS = (KeyError, TypeError, AttributeError, IndexError, ValueError)


class CallFailed(Exception):
    """A request that failed; `reason` is the text of `health.oc_error` and `not_found` marks a not-found answer."""

    def __init__(self, reason, not_found=False):
        super().__init__(reason)
        self.reason, self.not_found = reason, not_found


# -- requests (R-SES-64, R-SES-74 to R-SES-78, R-SES-84) -----------------------------------------------------------------

def get(path):
    """The parsed JSON `opencode api get <path>` prints, or CallFailed."""
    try:
        done = subprocess.run(["opencode", "api", "get", path], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise CallFailed("opencode api get failed: %s" % (exc,))
    out = done.stdout.decode("utf-8", errors="replace")
    err = done.stderr.decode("utf-8", errors="replace")
    if done.returncode != 0:
        if "404" in out + err:
            raise CallFailed(path, not_found=True)
        raise CallFailed("opencode api get %s: exit %s: %s" % (path, done.returncode, (out + err).strip()[:200]))
    try:
        answer = json.loads(out)
    except (ValueError, RecursionError):
        raise CallFailed("opencode api get %s: not JSON" % path)
    if isinstance(answer, dict) and "_tag" in answer:
        tag = answer["_tag"]
        message = answer["message"] if "message" in answer else ""
        raise CallFailed("%s: %s" % (tag, message), not_found="NotFound" in str(tag))
    return answer


# -- the facts files ---------------------------------------------------------------------------------------------------

def oc_title(folder, data):
    """`title.txt` when it has text, else OpenCode's own title (R-SES-98, R-SES-43)."""
    title = factsmod.read_title_file(folder)
    if title is not None:
        return title
    return data.get("title") or UNTITLED


def _observation(state_dir, key, data):
    folder = os.path.join(state_dir, key)
    obs = factsmod.parse_facts(key, data)
    obs.harness = "oc"
    obs.title = oc_title(folder, data)
    obs.summary = factsmod.read_summary(folder)
    obs.done_request = factsmod.read_done_request(folder, allow_ts=False)
    return obs


def observe(state_dir, key):
    """The Observation of OpenCode session `key` from its facts.json as it is on disk, or None when that file is missing
    or not a JSON object. Used at startup and for the frozen (stale) observations while OpenCode is unreachable."""
    data = read_json(os.path.join(state_dir, key, "facts.json"), None)
    if not isinstance(data, dict):
        return None
    return _observation(state_dir, key, data)


def _tracked(state_dir):
    """The OpenCode sessions the tracker tracks: a folder with a tracker.json that is not archived (R-SES-69)."""
    sessions, _prs = scan_keys(state_dir)
    tracked = []
    for key in sorted(k for k in sessions if k.startswith("oc-")):
        mem = read_json(os.path.join(state_dir, key, "tracker.json"), None)
        if isinstance(mem, dict) and mem.get("lifecycle") != "archived":
            tracked.append(key)
    return tracked


# -- the requests of a poll --------------------------------------------------------------------------------------------

def _time(session, name):
    return (session.get("time") or {}).get(name)


def _list_sessions(cutoff):
    """Every page of the listing (R-SES-65 to R-SES-68): an id once, in the place of its first appearance with the data of
    its last."""
    listed, path = {}, LIST_PATH
    for _page in range(MAX_PAGES):
        answer = get(path)
        rows = answer["data"] or []
        for row in rows:
            listed[row["id"]] = row
        nxt = (answer.get("cursor") or {}).get("next")
        recent = any((_time(row, "updated") or 0) / 1000 >= cutoff for row in rows)
        if not nxt or not rows or not recent:
            break
        path = "/api/session?cursor=%s&limit=100" % quote(str(nxt), safe="")
    return listed


def _pending(path, directory):
    """The first item of each session in the answer for a directory (R-SES-71)."""
    items = {}
    for item in get("%s?location%%5Bdirectory%%5D=%s" % (path, quote(directory, safe="/")))["data"] or []:
        items.setdefault(item["sessionID"], item)
    return items


def _gather(ctx, tracked, archived):
    """The requests up to the message lookups. Returns (sessions to read as [(key, session)], ended keys, active ids,
    forms, permissions)."""
    cutoff = ctx.now - ctx.config.backfill_days * 86400
    listed = _list_sessions(cutoff)
    used, seen = [], set()
    for sid, row in listed.items():
        key = "oc-" + sid
        if row.get("parentID") or not keys.is_session_key(key):
            continue
        seen.add(key)
        updated = _time(row, "updated")
        if key not in tracked:
            if (updated or 0) / 1000 < cutoff or _time(row, "archived"):
                continue
            if key in archived:                                      # R-ENG-66: not again for an update of 1 s or less
                held = archived[key]
                if isinstance(held, (int, float)) and (updated or 0) <= round(held * 1000) + 1000:
                    continue
        used.append((key, row))
    ended = []
    for key in tracked:                                              # R-SES-69
        if key in seen:
            continue
        try:
            data = get("/api/session/%s" % quote(key[3:], safe=""))["data"]
        except CallFailed as exc:
            if not exc.not_found:
                raise
            data = None
        if not data or data.get("parentID"):
            ended.append(key)
        else:
            used.append((key, data))
    active_answer = get("/api/session/active")["data"]
    active = set(active_answer.keys()) if active_answer else set()
    forms, perms = {}, {}
    for directory in sorted({row["location"]["directory"] for key, row in used if key[3:] in active}):
        for path, into in (("/api/form", forms), ("/api/permission/request", perms)):
            for sid, item in _pending(path, directory).items():
                into.setdefault(sid, item)
    return used, ended, active, forms, perms


# -- facts of a session (R-SES-92 to R-SES-103) -----------------------------------------------------------------------

def _permission_text(item):
    text = ("%s %s" % (item.get("action") or "permission", ", ".join(item.get("resources") or ""))).strip()
    if item.get("message"):
        text += " — %s" % (item["message"],)
    return text[:600]


def _reply_text(rows):
    """R-SES-102: the last non-empty `text` part of the first row's content, as str() writes it, cut to 600."""
    if not rows:
        return ""
    text = ""
    for part in rows[0].get("content") or []:
        if part.get("type") == "text" and part.get("text"):
            text = str(part["text"])
    return text[:600]


def _build(state_dir, used, active, forms, perms):
    """(facts per key, in order): the message lookups are the last requests of the poll (R-SES-73)."""
    built = []
    for key, row in used:
        sid = key[3:]
        prev = read_json(os.path.join(state_dir, key, "facts.json"), None)
        seen = isinstance(prev, dict)
        prev = prev if seen else {}
        updated = (_time(row, "updated") or 0) / 1000
        viewed = _time(row, "viewed")
        needs, since = "", None
        if sid in perms:
            state, kind, needs = "waiting", "permission", _permission_text(perms[sid])
        elif sid in forms:
            state, kind, needs = "waiting", "question", (forms[sid].get("title") or "")[:600]
        elif sid in active:
            state, kind = "running", None
        else:
            state, kind = "waiting", "turn-ended"
            idle = _time(row, "idle")
            since = updated if idle is None else idle / 1000
        was_waiting_ended = prev.get("state") == "waiting" and prev.get("kind") == "turn-ended"
        changed = prev.get("updated") != updated
        prompt = prev.get("prompt") if isinstance(prev.get("prompt"), str) else ""
        carried = prev.get("needs") if was_waiting_ended and isinstance(prev.get("needs"), str) else ""
        if kind == "turn-ended":
            needs = carried
        built.append({
            "dir": (row.get("location") or {}).get("directory", ""), "harness": "oc", "kind": kind, "needs": needs,
            "pid": None, "pid_start": "", "prompt": prompt, "seq_ns": 0, "session_id": sid, "since": since,
            "state": state, "title": row.get("title") or UNTITLED, "title_off": False, "updated": updated,
            "viewed": None if viewed is None else viewed / 1000,
            "_ask_prompt": not prompt and (not seen or changed),
            "_ask_reply": kind == "turn-ended" and not carried and (not was_waiting_ended or not seen or changed),
            "key": key})
    asked = 0
    for facts in built:
        if not (facts["_ask_prompt"] or facts["_ask_reply"]) or asked >= MAX_LOOKUPS:
            continue
        asked += 1
        base = "/api/session/%s/message?limit=1&order=" % quote(facts["session_id"], safe="")
        if facts["_ask_prompt"]:
            rows = _lookup(base + "asc&type=user")
            if rows:
                facts["prompt"] = str(rows[0].get("text") or "")[:4096]
        if facts["_ask_reply"]:
            facts["needs"] = _reply_text(_lookup(base + "desc&type=assistant"))
    return built


def _lookup(path):
    """The `data` rows of a message lookup; a failed call is no rows (R-SES-83)."""
    try:
        return get(path)["data"]
    except CallFailed:
        return None


def _ended_observation(state_dir, key):
    """R-SES-91: a tracked session OpenCode no longer has is `ended`, its other facts the last the tracker knew."""
    path = os.path.join(state_dir, key, "facts.json")
    held = read_json(path, None)
    data = dict(held) if isinstance(held, dict) else {}
    data["state"], data["kind"] = "ended", None
    if isinstance(held, dict) and held != data:
        write_json(path, data)      # R-SES-91: it survives a restart (written once, not on every poll)
    return _observation(state_dir, key, data)


def _write(state_dir, facts):
    folder = os.path.join(state_dir, facts["key"])
    os.makedirs(folder, exist_ok=True)
    data = {k: v for k, v in facts.items() if not k.startswith("_") and k != "key"}
    path = os.path.join(folder, "facts.json")
    if read_json(path, None) != data:
        write_json(path, data)
    return data


def _forget_archived(ctx, keys_):
    """A session met again after its archiving is tracked as a new one: it leaves archived.json (R-ENG-66)."""
    with ctx.tracker.lock:
        noted = archive.read_archived(ctx.state_dir)
        if any(key in noted for key in keys_):
            for key in keys_:
                noted.pop(key, None)
            write_json(archive.archived_path(ctx.state_dir), noted)


def _frozen(state_dir, tracked):
    """Stale observations of the tracked sessions: their facts as they were, title and summary re-read (R-ENG-102)."""
    frozen = {}
    for key in tracked:
        obs = observe(state_dir, key)
        if obs is not None:
            obs.stale = True
            frozen[key] = obs
    return frozen


def collect(ctx):
    """The collector for the engine's collect phase: a Collection for harness `oc`. `info` carries `oc_reachable` and
    `oc_error`. An unreachable service yields stale observations (see the module docstring); so does the `opencode`
    setting being off (R-SES-127), with no request, no log line and `oc_reachable` None."""
    state_dir = ctx.state_dir
    tracked = _tracked(state_dir)
    if not ctx.config.opencode:
        return Collection(observations=_frozen(state_dir, tracked), info={"oc_reachable": None, "oc_error": ""})
    with ctx.tracker.lock:
        archived = archive.read_archived(state_dir)
    try:
        used, ended, active, forms, perms = _gather(ctx, set(tracked), archived)
    except CallFailed as exc:
        reason = exc.reason
    except SHAPE_ERRORS as exc:
        reason = "unexpected OpenCode response: %r" % (exc,)
    else:
        reason = None
    if reason is not None:
        engine = ctx.tracker.engine
        if reason != engine.oc_logged_reason:                  # once per distinct reason in a row (R-SES-81)
            engine.oc_logged_reason = reason
            log("OpenCode service unreachable: %s" % reason)
        return Collection(observations=_frozen(state_dir, tracked), info={"oc_reachable": False, "oc_error": reason})
    built = _build(state_dir, used, active, forms, perms)             # a wrong shape here abandons the poll
    engine = ctx.tracker.engine
    if engine.oc_logged_reason is not None:       # R-SES-126: only once the poll went through
        engine.oc_logged_reason = None
        log("OpenCode service reachable again")
    observations, fresh = {}, []
    with ctx.tracker.lock:        # a button (delete) cannot archive a session between the check and the write
        archived = archive.read_archived(state_dir)
        for facts in built:
            key = facts["key"]
            if key in tracked and not os.path.isdir(os.path.join(state_dir, key)):
                continue                                          # archived while this poll was collecting
            held = archived.get(key)
            if isinstance(held, (int, float)) and facts["updated"] * 1000 <= round(held * 1000) + 1000:
                continue                                          # R-ENG-66
            if key not in tracked:
                fresh.append(key)
            observations[key] = _observation(state_dir, key, _write(state_dir, facts))
        for key in ended:
            if os.path.isdir(os.path.join(state_dir, key)):
                observations[key] = _ended_observation(state_dir, key)
        _forget_archived(ctx, fresh)
    return Collection(observations=observations, info={"oc_reachable": True, "oc_error": ""})
