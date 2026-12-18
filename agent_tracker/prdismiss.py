"""`POST /api/pr/<key>/dismiss` (R-PRW-61 to R-PRW-65): step 10 of the POST pipeline for a PR."""
from .server import error_response, json_response

DIMENSIONS = ("review", "ci", "comments")


def register(watcher):
    watcher.tracker.router.post_keyed("pr", lambda req, key, action, body: dismiss(watcher, key, body))


def dismiss(watcher, key, body):
    tracker = watcher.tracker
    with tracker.lock:
        state = watcher.prs.get(key)
        if state is None:
            return error_response(404, "no such PR")
        dimension = body.get("dimension")
        if not isinstance(dimension, str) or dimension not in DIMENSIONS:
            return error_response(400, "dimension must be one of review, ci, comments")
        record = getattr(state, dimension)
        if record is not None:
            if dimension == "comments":                     # R-PRW-64: the record ends, the mark moves, never back
                newest = max(state.last["comment_times"], default=0.0)
                state.comments, state.mark = None, max(state.mark or 0.0, newest)
            else:
                record["dismissed"] = True
            watcher.save(state)
            tracker.publish_snapshot()
        return json_response(200, {"ok": True})
