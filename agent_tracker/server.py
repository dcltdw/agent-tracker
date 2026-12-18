"""The HTTP server thread: routing, responses and the POST request guards (R-STO-91, R-STO-07).

Later tasks register behaviour with the Router; nothing here knows what a session or a dashboard is:

    router.get("/api/state", fn)            exact GET path -> fn(request) -> Response
    router.get_prefix("/background", fn)    GET path prefix (dashboard stage)
    router.post_fixed("/api/tabs/compact", fn)   step 4 of the POST pipeline: no key, no body read by the pipeline
    router.post_keyed("session", fn)        steps 5-9 are done by postpipe; fn(request, key, action, body) -> Response

`Request.tracker` gives a handler the Tracker (lock, config, snapshot). Handlers run on the HTTP server's threads: take
`tracker.lock` for anything that touches engine state.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit


def host_ok(headers, port):
    """R-DSH-04, R-STO-91: the Host header names this server (the one guard against DNS rebinding)."""
    return headers.get("Host") in ("127.0.0.1:%d" % port, "localhost:%d" % port)


class Response(NamedTuple):
    status: int
    body: bytes
    content_type: str = "application/json"
    headers: Tuple[Tuple[str, str], ...] = ()


def json_response(status, obj):
    return Response(status, json.dumps(obj).encode("utf-8"))


def error_response(status, message):
    return json_response(status, {"error": message})


NOT_FOUND = lambda: error_response(404, "not found")  # noqa: E731


class Request:
    """One HTTP request as the routes see it. `path` is the raw path without the query string."""

    def __init__(self, method, path, query, headers, rfile, tracker, port):
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.rfile = rfile
        self.tracker = tracker
        self.port = port  # the port actually bound (what Host and Origin are compared with)


class Router:
    def __init__(self):
        self._get: Dict[str, Callable] = {}
        self._get_prefix: List[Tuple[str, Callable]] = []
        self._post_fixed: Dict[str, Callable] = {}
        self._post_keyed: Dict[str, Callable] = {}

    def get(self, path, fn):
        self._get[path] = fn

    def get_prefix(self, prefix, fn):
        self._get_prefix.append((prefix, fn))

    def post_fixed(self, path, fn):
        self._post_fixed[path] = fn

    def post_keyed(self, kind, fn):
        """`kind` is `session`, `pr` or `release-notes`; fn(request, key, action, body) runs after the pipeline's steps 1
        to 9 (body: the parsed JSON object; key and action are None for release-notes) and owns step 10."""
        self._post_keyed[kind] = fn

    def keyed_handler(self, kind) -> Optional[Callable]:
        return self._post_keyed.get(kind)

    def fixed_handler(self, path) -> Optional[Callable]:
        return self._post_fixed.get(path)

    def handle_get(self, req):
        if not host_ok(req.headers, req.port):
            return error_response(403, "bad host")                        # R-DSH-04: before the path is looked at
        fn = self._get.get(req.path)
        if fn is None:
            for prefix, candidate in self._get_prefix:
                if req.path.startswith(prefix):
                    fn = candidate
                    break
        return fn(req) if fn else NOT_FOUND()

    def handle_post(self, req):
        from . import postpipe  # late: postpipe imports this module's helpers
        return postpipe.handle_post(self, req)


class _Handler(BaseHTTPRequestHandler):
    server_version = "agent-tracker"

    def _serve(self, method):
        parts = urlsplit(self.path)
        req = Request(method, parts.path, parts.query, self.headers, self.rfile, self.server.tracker,
                      self.server.server_address[1])
        try:
            resp = self.server.router.handle_get(req) if method == "GET" else self.server.router.handle_post(req)
        except Exception as exc:  # a route that raises must not kill the server thread
            from .log import log
            log("request failed: %s %s: %r" % (method, self.path, exc))
            resp = error_response(500, "internal error")
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.content_type)
        self.send_header("Content-Length", str(len(resp.body)))
        self.send_header("Cache-Control", "no-store")                     # R-DSH-05: every answer
        for name, value in resp.headers:
            self.send_header(name, value)
        self.end_headers()
        if method != "HEAD":
            try:
                self.wfile.write(resp.body)
            except (BrokenPipeError, ConnectionResetError):      # the browser tab closed mid-answer
                pass

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def _refuse(self):                                                    # R-DSH-06: only GET and POST are served
        body = json.dumps({"error": "not implemented"}).encode("utf-8")
        self.send_response(501)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _refuse

    def log_message(self, format, *args):  # the access log would drown tracker.log
        pass


class TrackerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, router, tracker):
        self.router = router
        self.tracker = tracker
        super().__init__(address, _Handler)


def start_server(port, router, tracker):
    """Bind 127.0.0.1:<port> (OSError if it cannot be) and serve on a daemon thread; returns the server."""
    server = TrackerHTTPServer(("127.0.0.1", port), router, tracker)
    thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    thread.start()
    return server
