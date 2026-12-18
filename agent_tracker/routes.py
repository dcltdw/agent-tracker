"""The GET routes: /api/health (R-STO-07 to R-STO-09), /api/state (the published snapshot), the page `/` (R-DSH-01,
R-DSH-02) and `/background` (R-DSH-10 to R-DSH-13). Any other path is the router's 404."""
import os

from .server import Response, error_response, json_response

PAGE_NAME = "dashboard.html"
BACKGROUNDS = (("background.png", "image/png"), ("background.jpg", "image/jpeg"), ("background.jpeg", "image/jpeg"),
               ("background.webp", "image/webp"), ("background.gif", "image/gif"))


def register_core_routes(router):
    router.get("/api/health", _health)
    router.get("/api/state", _state)
    router.get("/", _page)
    router.get("/background", _background)


def _page(req):
    """The page file is read at every request (R-DSH-01)."""
    try:
        with open(os.path.join(req.tracker.app_root, PAGE_NAME), "rb") as f:
            body = f.read()
    except OSError:
        return error_response(500, "dashboard.html missing")
    return Response(200, body, "text/html; charset=utf-8")


def _background(req):
    """The first of the five names that is a file (a symlink to a file counts; a dangling link or a folder does not). Quirk:
    when that file cannot be read the answer is the 404, whatever later names hold (R-DSH-13)."""
    for name, content_type in BACKGROUNDS:
        path = os.path.join(req.tracker.app_root, name)
        if os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    return Response(200, f.read(), content_type)
            except OSError:
                break
    return error_response(404, "no background image")


def _health(req):
    t = req.tracker
    return json_response(200, {"ok": True, "version": t.version, "app_root": t.app_root, "state_dir": t.state_dir})


def _state(req):
    try:
        snapshot = req.tracker.request_snapshot()
    except Exception as exc:        # a finaliser that cannot make its member, e.g. a digest month that does not exist (R-LOG-46)
        return error_response(500, "snapshot failed: %s" % (exc,))
    return json_response(200, snapshot)
