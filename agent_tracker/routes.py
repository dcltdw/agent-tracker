"""The routes of this stage: GET /api/health (R-STO-07 to R-STO-09) and GET /api/state (the published snapshot)."""
from .server import Response, json_response


def register_core_routes(router):
    router.get("/api/health", _health)
    router.get("/api/state", _state)


def _health(req):
    t = req.tracker
    return json_response(200, {"ok": True, "version": t.version, "app_root": t.app_root, "state_dir": t.state_dir})


def _state(req):
    return Response(200, req.tracker.snapshot_bytes())
