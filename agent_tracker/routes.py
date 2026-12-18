"""The routes of this stage: GET /api/health (R-STO-07 to R-STO-09) and GET /api/state (the published snapshot)."""
from .server import error_response, json_response


def register_core_routes(router):
    router.get("/api/health", _health)
    router.get("/api/state", _state)


def _health(req):
    t = req.tracker
    return json_response(200, {"ok": True, "version": t.version, "app_root": t.app_root, "state_dir": t.state_dir})


def _state(req):
    try:
        snapshot = req.tracker.request_snapshot()
    except Exception as exc:        # a finaliser that cannot make its member, e.g. a digest month that does not exist (R-LOG-46)
        return error_response(500, "snapshot failed: %s" % (exc,))
    return json_response(200, snapshot)
