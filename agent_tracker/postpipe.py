"""The POST request pipeline (03-engine.md, "The POST request pipeline").

Implemented here (storage stage): steps 1-3 (guards, R-STO-91), 4 (fixed routes), 5 (path shape), 6 (key syntax,
R-STO-26/27), 7 (action names) and, as a placeholder for Task 7, the existence check of step 10.

Task 7 (the engine's session commands and the PR dismissal) registers handlers with `router.post_keyed("session"|"pr", fn)`;
the handler gets (request, key, action) after steps 1-7 and owns steps 8-10 (Content-Length, body, existence, the action).
Until a handler is registered, `default_keyed_handler` answers 404 for a key the tracker does not hold and 501 otherwise.
"""
from urllib.parse import unquote

from . import keys
from .server import error_response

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
    """(kind, raw key, raw action) when `path` is /api/<session|pr>/<one segment>/<one segment>, else None."""
    for kind, (prefix, *_rest) in _KINDS.items():
        if path.startswith(prefix):
            segments = path[len(prefix):].split("/")
            if len(segments) == 2 and all(segments):
                return kind, segments[0], segments[1]
    return None


def default_keyed_handler(req, key, action):
    """Placeholder for steps 8-10 until Task 7 registers the real handlers."""
    kind = "session" if req.path.startswith(_KINDS["session"][0]) else "pr"
    held = req.tracker.known_session_keys() if kind == "session" else req.tracker.known_pr_keys()
    if key not in held:
        return error_response(404, _KINDS[kind][4])
    return error_response(501, "not implemented")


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
    _prefix, valid_key, bad_key_message, actions, _missing = _KINDS[kind]
    key = unquote(raw_key)
    if not valid_key(key):
        return error_response(400, bad_key_message)
    action = unquote(raw_action)
    if action not in actions:
        return error_response(400, "bad action")
    handler = router.keyed_handler(kind) or default_keyed_handler
    return handler(req, key, action)
