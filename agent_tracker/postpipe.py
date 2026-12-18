"""The POST request pipeline (03-engine.md, "The POST request pipeline").

Steps 1-3 (guards, R-STO-91), 4 (fixed routes), 5 (path shape), 6 (key syntax, R-STO-26/27), 7 (action names), 8
(Content-Length, R-ENG-61) and 9 (the body, R-ENG-62) are done here, in that order; the first that fails answers.
Step 10 (the session or PR exists, the action's own checks, the effect) belongs to the handler registered with
`router.post_keyed(kind, fn)` for `"session"`, `"pr"` or `"release-notes"` (the last has no key or action: both are
None): `fn(request, key, action, body)` with `body` the parsed JSON object. Fixed routes (`router.post_fixed`) read no
body. Without a handler the release-notes path answers 404 `not found` and a PR path 404 `no such PR` / 501.
"""
import json
from urllib.parse import unquote

from . import keys
from .server import error_response

MAX_BODY = 4096
RELEASE_NOTES_PATH = "/api/release-notes/prod"

SESSION_ACTIONS = ("park", "unpark", "priority", "done", "tab", "keep", "delete")
PR_ACTIONS = ("dismiss",)

# kind -> (path prefix, key check, bad-key message, valid actions, missing-key message)
_KINDS = {
    "session": ("/api/session/", keys.is_session_key, "bad session key", SESSION_ACTIONS, "no such session"),
    "pr": ("/api/pr/", keys.is_pr_key, "bad PR key", PR_ACTIONS, "no such PR"),
}


def check_post_headers(headers, port):
    """Steps 1-3: the Host, X-Agent-Tracker and Origin checks (R-STO-91). Returns an error Response or None."""
    if headers.get("Host") not in ("127.0.0.1:%d" % port, "localhost:%d" % port):
        return error_response(403, "bad host")
    if headers.get("X-Agent-Tracker") != "1":
        return error_response(403, "missing X-Agent-Tracker header")
    origin = headers.get("Origin")
    if origin is not None and origin != "http://127.0.0.1:%d" % port:
        return error_response(403, "foreign origin")
    return None


def _split_keyed_path(path):
    """(kind, raw key, raw action) when `path` is /api/<session|pr>/<one segment>/<one segment> (or the keyless
    release-notes path), else None."""
    if path == RELEASE_NOTES_PATH:
        return "release-notes", None, None
    for kind, (prefix, *_rest) in _KINDS.items():
        if path.startswith(prefix):
            segments = path[len(prefix):].split("/")
            if len(segments) == 2 and all(segments):
                return kind, segments[0], segments[1]
    return None


def default_keyed_handler(req, key, action, body):
    """Placeholder for step 10 of a kind nothing has registered a handler for yet (the PR watcher's dismissal): 404 for a
    key the tracker does not hold, else 501."""
    held = req.tracker.known_pr_keys()
    if key not in held:
        return error_response(404, _KINDS["pr"][4])
    return error_response(501, "not implemented")


def read_body(req):
    """Steps 8 and 9: (the body as a dict, None), or (None, the error Response). No `Content-Length` or a length of 0
    is the body `{}` and a body sent without a length is not read (R-ENG-62)."""
    text = req.headers.get("Content-Length")
    if text is None:
        return {}, None
    try:
        length = int(text)
    except ValueError:
        return None, error_response(400, "bad Content-Length")
    if length < 0:
        return None, error_response(400, "bad Content-Length")       # unspecified (R-ENG-61)
    if length > MAX_BODY:
        return None, error_response(413, "body too large")
    if length == 0:
        return {}, None
    raw = req.rfile.read(length)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):                              # UnicodeDecodeError is a ValueError
        return None, error_response(400, "body is not JSON")
    if not isinstance(body, dict):
        return None, error_response(400, "body must be a JSON object")
    return body, None


def handle_post(router, req):
    resp = check_post_headers(req.headers, req.port)
    if resp:
        return resp
    fixed = router.fixed_handler(req.path)
    if fixed:
        return fixed(req)
    shape = _split_keyed_path(req.path)
    if shape is None:
        return error_response(404, "not found")
    kind, raw_key, raw_action = shape
    key = action = None
    if kind != "release-notes":
        _prefix, valid_key, bad_key_message, actions, _missing = _KINDS[kind]
        key = unquote(raw_key)
        if not valid_key(key):
            return error_response(400, bad_key_message)
        action = unquote(raw_action)
        if action not in actions:
            return error_response(400, "bad action")
    handler = router.keyed_handler(kind)
    if handler is None:
        if kind == "release-notes":
            return error_response(404, "not found")
        handler = default_keyed_handler
    body, failure = read_body(req)
    if failure:
        return failure
    return handler(req, key, action, body)
