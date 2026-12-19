"""A stand-in tracker for the dashboard tests: serves the real page and any /api/state a test chooses.

The page (GET /) is fetched once from the implementation under test and then served as it is; /api/state answers
the JSON the test sets (and records each request), every POST is recorded (path, headers, body) and answered with a
configurable status and body. GET /background answers a picture a test sets with set_background (404 until then). This lets a test put the page in any state (a failed gh, a 30-hour wait, a card with every
field) without building that state in a real tracker, and see exactly what a button sends. Nothing here imports the
implementation.
"""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .sandbox import free_port


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):  # a browser leaving a page mid-answer is not an error here
        pass


class StubTracker:
    def __init__(self, page_html: bytes):
        self.page = page_html
        self.state = {}
        self.state_status = 200
        self.state_delay = 0.0
        self.posts = []          # {"path", "headers", "body"} in arrival order
        self.state_requests = []  # {"time", "headers"} in arrival order
        self.post_status = 200
        self.post_body = {"ok": True}
        self.post_raw = None     # bytes to answer a POST with instead of post_body
        self.post_delay = 0.0    # seconds to wait before answering a POST
        self.post_drop = False   # close the connection without answering a POST (the page's fetch fails)
        self.background = None   # (bytes, content type) answered at GET /background; 404 while None
        self.lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, raw, ctype="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/":
                    return self._send(200, stub.page, "text/html; charset=utf-8")
                if path == "/api/state":
                    with stub.lock:
                        stub.state_requests.append({"time": time.monotonic(), "headers": dict(self.headers)})
                        status, state, delay = stub.state_status, stub.state, stub.state_delay
                    if delay:
                        time.sleep(delay)
                    raw = state if isinstance(state, bytes) else json.dumps(state).encode("utf-8")
                    return self._send(status, raw)
                if path == "/background":
                    with stub.lock:
                        background = stub.background
                    if background is not None:
                        return self._send(200, background[0], background[1])
                self._send(404, b'{"error": "not found"}')

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                with stub.lock:
                    stub.posts.append({"path": self.path, "headers": dict(self.headers), "body": body.decode("utf-8")})
                    status, answer, raw = stub.post_status, stub.post_body, stub.post_raw
                if stub.post_drop:
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    return
                if stub.post_delay:
                    time.sleep(stub.post_delay)
                self._send(status, raw if raw is not None else json.dumps(answer).encode("utf-8"))

        self.port = free_port()
        self.server = _QuietServer(("127.0.0.1", self.port), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "http://127.0.0.1:%d/" % self.port

    def set_state(self, state):
        with self.lock:
            self.state = state

    def set_background(self, data, content_type):
        with self.lock:
            self.background = (data, content_type)

    def post_count(self):
        with self.lock:
            return len(self.posts)

    def last_post(self):
        with self.lock:
            return self.posts[-1] if self.posts else None

    def close(self):
        self.server.shutdown()
        self.server.server_close()
