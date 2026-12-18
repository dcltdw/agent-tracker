"""Stage 7 conformance: the dashboard: its HTTP routes, the /api/state snapshot, what the page draws and sends, its look.

Three kinds of test. Plain HTTP tests reach the tracker (`tracker.py`) and read the served page text, with no browser. Browser
tests load the served page in headless Chrome (harness/browser.py) against a stand-in tracker that serves the real page and
any snapshot the test chooses (harness/dashboard_stub.py), then read the drawn elements, computed styles and the requests a
click sends. The browser tests FAIL when no Chrome is installed (set AGENT_TRACKER_SKIP_BROWSER=1 to skip them on purpose; the
runner then says how many were skipped). Many rules can be checked only in a browser (the duration and plural texts, the
300-character cut, the divider, link filtering, the error banners, polling and pausing, every computed style): the spec says
so in each such rule, and the plain tests (a served-text check) cover only what a text can show. A few classes run the real
tracker with every feature on and click in the real page. Rules are in spec/07-dashboard.md; each test names the rules it checks on a `Rules:` line. The style tables, the palette
and the sample snapshot are read out of the spec, so their headings must stay as they are.
"""
import ast
import http.client
import json
import os
import re
import shutil
import time
import unittest
from urllib.parse import quote

from harness import DEFAULT_NOW, IMPL, Sandbox, TrackerCase
from harness import dashboard_fixture as fx
from harness.browser import Browser, BrowserError, need_chrome
from harness.dashboard_stub import StubTracker
from harness.sandbox import write_atomic

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(os.path.dirname(HERE), "spec", "07-dashboard.md")
APP_IGNORE = shutil.ignore_patterns(".git", ".superpowers", "__pycache__", "tests", "conformance", "spec", "dist",
                                    "local.json", "local-banned.txt", "PLAN*.md", "PUBLISHING-PERSONAL.md",
                                    "background.png", "background.jpg", "background.jpeg", "background.webp",
                                    "background.gif")
NOW = fx.NOW
NOT_FOUND = {"error": "not found"}
BAD_HOST = {"error": "bad host"}
NO_HEADER = {"error": "missing X-Agent-Tracker header"}
FOREIGN = {"error": "foreign origin"}
NEED_CHROME = need_chrome


# ------------------------------------------------------------------------------------------------ reading the spec
def spec_text():
    with open(SPEC, encoding="utf-8") as f:
        return f.read()


def spec_section(heading, level=3):
    """The text under `### heading` up to the next heading of the same or a higher level."""
    text = spec_text()
    m = re.search(r"^%s %s\n(.*?)(?=^#{1,%d} |\Z)" % ("#" * level, re.escape(heading), level), text, re.S | re.M)
    if not m:
        raise AssertionError("%s has no heading '%s %s'" % (SPEC, "#" * level, heading))
    return m.group(1)


def spec_sample():
    m = re.search(r"### A complete `GET /api/state`\n.*?```json\n(.*?)\n```", spec_text(), re.S)
    if not m:
        raise AssertionError("no sample under '### A complete `GET /api/state`'")
    return json.loads(m.group(1))


def style_rows():
    """(selector, property, light, dark) of every row of the style tables; dark is the light value for `=`."""
    rows = []
    for line in spec_section("Style tables").splitlines():
        m = re.match(r"^\| `(.+?)` \| (\S+) \| (.+?) \| (.+?) \|$", line)
        if m:
            sel, prop, light, dark = m.groups()
            rows.append((sel, prop, light, light if dark == "=" else dark))
    return rows


def state_rows():
    """(selector, state, property, light, dark) of every row of the state styles table."""
    rows = []
    for line in spec_section("State styles").splitlines():
        m = re.match(r"^\| `(.+?)` \| (hover|empty) \| (\S+) \| (.+?) \| (.+?) \|$", line)
        if m:
            sel, state, prop, light, dark = m.groups()
            rows.append((sel, state, prop, light, light if dark == "=" else dark))
    return rows


def palette_rows():
    """(role, light hexes, dark hexes) of the palette table of R-DSH-112 (`=` means the light ones)."""
    rows = []
    for line in spec_text().splitlines():
        m = re.match(r"^  \| `(\w[\w-]*)`(?: \([^)]*\))? \| (.+?) \| (.+?) \|$", line)
        if m:
            role, light, dark = m.groups()
            lh = re.findall(r"#[0-9a-f]{3,6}\b", light)
            dh = lh if dark.strip() == "=" else re.findall(r"#[0-9a-f]{3,6}\b", dark)
            rows.append((role, lh, dh))
    return rows


def hexify(value):
    """Computed colours as lowercase six-digit hex; everything else unchanged (Chrome's family name system-ui is the
    spec's BlinkMacSystemFont)."""
    m = re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", value)
    if m:
        return "#%02x%02x%02x" % tuple(int(x) for x in m.groups())
    return value.replace('"system-ui"', "BlinkMacSystemFont")


def expand_hex(h):
    h = h.lower()
    return "#" + "".join(c * 2 for c in h[1:]) if len(h) == 4 else h


def has_hex(squashed_css, h):
    """The colour `h` (either spelling) is in the squashed style sheet as a whole token, not as the start of a longer one."""
    return any(re.search(re.escape(x) + r"(?![0-9a-f])", squashed_css) for x in (expand_hex(h), short_hex(h)))


def has_px(css, n):
    """`n` px appears in the style sheet as a whole number (11px does not count for 1px)."""
    return re.search(r"(?<![\d.])%spx\b" % re.escape(n), css) is not None


def spec_names():
    """Every class and id the spec names inside backticks (`.row`, `div.badge.tab`, `#paused`, ...)."""
    names = set()
    for span in re.findall(r"`([^`\n]+)`", spec_text()):
        names.update(re.findall(r"[.#]([a-zA-Z][\w-]*)", span))
    return names


def short_hex(h):
    h = expand_hex(h)
    return "#" + h[1] + h[3] + h[5] if h[1] == h[2] and h[3] == h[4] and h[5] == h[6] else h


def duration(seconds):
    """The page's duration text of R-DSH-46."""
    if seconds is None:
        return ""
    m = int(seconds // 60)
    h = m // 60
    if h >= 24:
        return "%dd %dh" % (h // 24, h % 24)
    if h > 0:
        return "%dh %dm" % (h, m % 60)
    return "%dm" % m


def comment_count(n, capped=False):
    return "%d%s new comment%s" % (n, "+" if capped else "", "" if n == 1 and not capped else "s")


def decode_js(text):
    """Served text with JavaScript \\uXXXX escapes (and surrogate pairs) turned into characters."""
    text = re.sub(r"\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})",
                  lambda m: (chr(0x10000 + ((int(m.group(1), 16) - 0xD800) << 10) + (int(m.group(2), 16) - 0xDC00))), text)
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)


def shape_ok(sample, live, path="$"):
    """Problems in `live` compared with `sample`: the same keys in objects, the same JSON type in values (null in the live
    value, or in the sample, matches anything); in a list every live element is checked against the sample's first."""
    if sample is None or live is None:
        return []
    if isinstance(sample, dict):
        if not isinstance(live, dict):
            return ["%s: expected an object, got %r" % (path, live)]
        out = []
        if set(sample) != set(live):
            out.append("%s: members differ: only in sample %s, only live %s" % (path, sorted(set(sample) - set(live)),
                                                                              sorted(set(live) - set(sample))))
        for k in sample:
            if k in live:
                out += shape_ok(sample[k], live[k], path + "." + k)
        return out
    if isinstance(sample, list):
        if not isinstance(live, list):
            return ["%s: expected a list, got %r" % (path, live)]
        out = []
        if sample:
            for i, item in enumerate(live):
                out += shape_ok(sample[0], item, "%s[%d]" % (path, i))
        return out
    kinds = {bool: "boolean", int: "number", float: "number", str: "string"}
    if kinds.get(type(sample)) != kinds.get(type(live)):
        return ["%s: expected %s, got %r" % (path, kinds.get(type(sample)), live)]
    return []


# ------------------------------------------------------------------------------------------------ plain HTTP helpers
def raw_request(sb, method, path, headers=None, body=None, host="default"):
    """One request with exactly these headers; returns (status, headers dict, body bytes). host=None sends no Host."""
    c = http.client.HTTPConnection("127.0.0.1", sb.port, timeout=10)
    try:
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host == "default":
            host = "127.0.0.1:%d" % sb.port
        if host is not None:
            c.putheader("Host", host)
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        if body is not None:
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def jbody(raw):
    return json.loads(raw)


def post(sb, path, headers=None, body=b"{}", host="default"):
    h = {"X-Agent-Tracker": "1"}
    if headers is not None:
        h = headers
    return raw_request(sb, "POST", path, h, body, host)


class AppCase(TrackerCase):
    """A tracker run from a copy of the app, so a test can put files beside dashboard.html."""

    def start_app(self, cfg=None):
        self.app = os.path.join(self.sb.root, "app")
        shutil.copytree(IMPL, self.app, symlinks=True, ignore=APP_IGNORE)
        self.sb.write_config(cfg or {})
        self.sb.start_tracker(wait_poll=False, app=self.app)

    def bg(self, ext, data=b"x", link_to=None):
        path = os.path.join(self.app, "background." + ext)
        if link_to:
            os.symlink(link_to, path)
        else:
            with open(path, "wb") as f:
                f.write(data)
        return path

    def bg_get(self):
        status, headers, body = raw_request(self.sb, "GET", "/background")
        return status, headers.get("content-type"), body


class Routes(TrackerCase):
    def setUp(self):
        super().setUp()
        self.sb.write_config({})
        self.sb.start_tracker(wait_poll=False)

    def get(self, path, **kw):
        return raw_request(self.sb, "GET", path, **kw)

    def test_the_page_is_served_whole_with_its_headers_and_head_tags(self):
        """Rules: R-DSH-01"""
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertEqual(self.get("/")[2], body)
        html = body.decode("utf-8")
        self.assertTrue(html.startswith("<!doctype html>"), html[:20])
        self.assertEqual(html.count("<title>Agents</title>"), 1)
        self.assertIn('<html lang="en">', html)
        self.assertIn('<meta charset="utf-8">', html)
        self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1">', html)
        icon = re.search(r'<link rel="icon" href="([^"]+)"', html)
        self.assertIsNotNone(icon)
        self.assertTrue(icon.group(1).startswith("data:image/svg+xml,"))
        self.assertIn("%F0%9F%A4%94", icon.group(1))

    def test_the_page_is_read_from_disk_at_every_request(self):
        """Rules: R-DSH-01, R-DSH-02"""
        app = os.path.join(self.sb.root, "app")
        shutil.copytree(IMPL, app, symlinks=True, ignore=APP_IGNORE)
        self.sb.stop_tracker()
        self.sb.start_tracker(wait_poll=False, app=app)
        page = os.path.join(app, "dashboard.html")
        with open(page, "a", encoding="utf-8") as f:
            f.write("<!-- changed -->\n")
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertTrue(body.endswith(b"<!-- changed -->\n"))
        os.unlink(page)
        status, headers, body = self.get("/")
        self.assertEqual((status, jbody(body)), (500, {"error": "dashboard.html missing"}))
        self.assertEqual(headers["content-type"], "application/json")

    def test_unknown_paths_are_404_and_a_query_string_is_ignored_by_every_route(self):
        """Rules: R-DSH-03"""
        for path in ("/index.html", "/dashboard.html", "/api/state/", "/api", "/api/", "/static/x", "/background/", "/apistate",
                     "/api/health/", "/favicon.ico"):
            status, headers, body = self.get(path)
            self.assertEqual((status, jbody(body)), (404, NOT_FOUND), path)
        page = self.get("/")[2]
        self.assertEqual(self.get("/?x=1&y=2")[2], page)
        self.assertEqual(self.get("/?x=1")[0], 200)
        self.assertEqual(set(jbody(self.get("/api/state?x=1")[2])), set(jbody(self.get("/api/state")[2])))
        self.assertEqual(self.get("/api/health?x=1")[0], 200)
        self.assertEqual(self.get("/background?x=1")[0], 404)  # a 404 of its own, not of the path
        self.assertEqual(jbody(self.get("/background?x=1")[2]), {"error": "no background image"})

    def test_every_get_checks_the_host_before_the_path(self):
        """Rules: R-DSH-04"""
        port = self.sb.port
        for host in ("evil.example:%d" % port, "127.0.0.1", "localhost", "LOCALHOST:%d" % port, "127.0.0.1.evil.example:%d" % port,
                     "127.0.0.1:%d" % (port + 1), "0.0.0.0:%d" % port, "", None):
            for path in ("/", "/background", "/api/state", "/api/health", "/nope"):
                status, headers, body = self.get(path, host=host)
                self.assertEqual((status, jbody(body)), (403, BAD_HOST), (host, path))
        for host in ("127.0.0.1:%d" % port, "localhost:%d" % port):
            self.assertEqual(self.get("/api/health", host=host)[0], 200, host)
            self.assertEqual(self.get("/", host=host)[0], 200, host)
            self.assertEqual(self.get("/nope", host=host)[0], 404, host)

    def test_every_answer_has_no_store_a_length_and_the_default_json_spelling(self):
        """Rules: R-DSH-05"""
        answers = [self.get("/"), self.get("/api/state"), self.get("/api/health"), self.get("/background"),
                   self.get("/nope"), self.get("/", host="evil.example"), post(self.sb, "/api/tabs/compact"),
                   post(self.sb, "/nope"), post(self.sb, "/api/tabs/compact", headers={}),
                   post(self.sb, "/api/session/cc-nokey/park"), post(self.sb, "/api/session/bad/park")]
        for status, headers, body in answers:
            self.assertEqual(headers["cache-control"], "no-store", status)
            self.assertEqual(int(headers["content-length"]), len(body), status)
            self.assertFalse([h for h in headers if h.startswith("access-control-")], headers)
            if status != 200 or headers["content-type"] != "text/html; charset=utf-8":
                self.assertEqual(headers["content-type"], "application/json", status)
                json.loads(body)
        self.assertEqual(self.get("/nope")[2], b'{"error": "not found"}')
        self.assertEqual(post(self.sb, "/api/tabs/compact")[2], b'{"ok": true}')
        self.assertEqual(self.get("/", host="evil.example")[2], b'{"error": "bad host"}')

    def test_only_get_and_post_are_served(self):
        """Rules: R-DSH-06"""
        for method in ("HEAD", "PUT", "DELETE", "PATCH", "OPTIONS"):
            for path in ("/", "/api/state", "/api/tabs/compact", "/nope"):
                status, headers, _ = raw_request(self.sb, method, path, {"X-Agent-Tracker": "1",
                                                                         "Origin": "http://127.0.0.1:%d" % self.sb.port,
                                                                         "Access-Control-Request-Method": "POST"})
                self.assertEqual(status, 501, (method, path))
                self.assertFalse([h for h in headers if h.startswith("access-control-")], headers)

    def test_the_snapshot_needs_only_a_good_host(self):
        """Rules: R-DSH-07"""
        status, headers, body = self.get("/api/state")
        self.assertEqual((status, headers["content-type"]), (200, "application/json"))
        snap = jbody(body)
        self.assertEqual(snap["now"], DEFAULT_NOW)
        self.sb.advance(5)
        self.assertEqual(jbody(self.get("/api/state")[2])["now"], DEFAULT_NOW + 5)  # the clock at the request, not at a poll
        self.assertEqual(self.get("/api/state", headers={"Origin": "http://evil.example"})[0], 200)
        self.assertEqual(self.get("/api/state", host="localhost:%d" % self.sb.port)[0], 200)

    def test_every_post_is_checked_in_order_before_its_path_is_known(self):
        """Rules: R-DSH-08"""
        port = self.sb.port
        own = "http://127.0.0.1:%d" % port
        for path in ("/api/tabs/compact", "/nope", "/api/briefing/refresh", "/api/standup/refresh",
                     "/api/release-notes/prod", "/api/session/cc-nokey/park", "/api/pr/pr-a-b-1/dismiss"):
            tag = path
            self.assertEqual(jbody(post(self.sb, path, host="evil.example")[2]), BAD_HOST, tag)
            self.assertEqual(jbody(post(self.sb, path, host="evil.example", headers={})[2]), BAD_HOST, tag)  # host first
            self.assertEqual(jbody(post(self.sb, path, headers={})[2]), NO_HEADER, tag)
            self.assertEqual(jbody(post(self.sb, path, headers={"X-Agent-Tracker": "true"})[2]), NO_HEADER, tag)
            self.assertEqual(jbody(post(self.sb, path, headers={"X-Agent-Tracker": "0"})[2]), NO_HEADER, tag)
            self.assertEqual(jbody(post(self.sb, path, headers={"Origin": "http://evil.example"})[2]), NO_HEADER, tag)  # header before origin
            for origin in ("http://evil.example", "null", "http://localhost:%d" % port, "https://127.0.0.1:%d" % port, own + "/"):
                s, _, b = post(self.sb, path, headers={"X-Agent-Tracker": "1", "Origin": origin})
                self.assertEqual((s, jbody(b)), (403, FOREIGN), (tag, origin))
        for headers in ({"X-Agent-Tracker": "1"}, {"X-Agent-Tracker": "1", "Origin": own}):
            for path in ("/nope", "/api/tabs/compact/", "/api/briefing/refresh/", "/api/standup/refresh/", "/api/state", "/",
                         "/api/release-notes/prod/"):
                s, _, b = post(self.sb, path, headers=headers)
                self.assertEqual((s, jbody(b)), (404, NOT_FOUND), path)
        s, _, b = post(self.sb, "/api/tabs/compact", headers={"X-Agent-Tracker": "1", "Origin": own})
        self.assertEqual((s, jbody(b)), (200, {"ok": True}))
        for body in (None, b"", b"{}", b"garbage", b'[1, 2]'):
            s, _, b = post(self.sb, "/api/tabs/compact", body=body)
            self.assertEqual((s, jbody(b)), (200, {"ok": True}), body)
        self.assertEqual(post(self.sb, "/api/tabs/compact?x=1")[0], 200)
        self.assertEqual(post(self.sb, "/api/tabs/compact", host="localhost:%d" % port)[0], 200)
        self.assertEqual(post(self.sb, "/nope?x=1")[0], 404)


class Background(AppCase):
    def test_the_first_existing_name_wins_and_the_type_follows_the_extension(self):
        """Rules: R-DSH-10, R-DSH-13"""
        self.start_app()
        contents = {"png": (b"\x89PNG one", "image/png"), "jpg": (b"JPG two", "image/jpeg"),
                    "jpeg": (b"JPEG three", "image/jpeg"), "webp": (b"RIFF four", "image/webp"),
                    "gif": (b"GIF89a five", "image/gif")}
        paths = {ext: self.bg(ext, data) for ext, (data, _) in contents.items()}
        for ext in ("png", "jpg", "jpeg", "webp", "gif"):  # remove the winner each time: the next name takes over
            status, ctype, body = self.bg_get()
            self.assertEqual((status, body, ctype), (200, contents[ext][0], contents[ext][1]), ext)
            headers = raw_request(self.sb, "GET", "/background")[1]
            self.assertEqual((headers["cache-control"], int(headers["content-length"])), ("no-store", len(contents[ext][0])))
            os.unlink(paths[ext])
        self.assertEqual(self.bg_get()[0], 404)
        self.bg("webp", b"added later")  # a picture added while the tracker runs shows at the next request
        self.assertEqual(self.bg_get(), (200, "image/webp", b"added later"))
        write_atomic(os.path.join(self.app, "background.webp"), "replaced")
        self.assertEqual(self.bg_get()[2], b"replaced")

    def test_a_symlink_to_a_file_counts_but_a_dangling_link_and_a_folder_do_not(self):
        """Rules: R-DSH-11"""
        self.start_app()
        target = os.path.join(self.sb.root, "my picture.gif")
        with open(target, "wb") as f:
            f.write(b"GIF89a linked")
        self.bg("png", link_to=os.path.join(self.sb.root, "nowhere.png"))      # dangling: skipped
        os.mkdir(os.path.join(self.app, "background.jpg"))                      # a folder: skipped
        self.assertEqual(self.bg_get()[0], 404)
        self.bg("gif", link_to=target)
        self.assertEqual(self.bg_get(), (200, "image/gif", b"GIF89a linked"))
        os.unlink(os.path.join(self.app, "background.gif"))
        self.bg("jpeg", b"JPEG after the skipped ones")
        self.assertEqual(self.bg_get(), (200, "image/jpeg", b"JPEG after the skipped ones"))

    def test_with_no_picture_the_answer_is_404_with_its_own_message(self):
        """Rules: R-DSH-12"""
        self.start_app()
        status, headers, body = raw_request(self.sb, "GET", "/background")
        self.assertEqual((status, jbody(body)), (404, {"error": "no background image"}))
        self.assertEqual(headers["content-type"], "application/json")

    def test_a_picture_that_exists_but_cannot_be_read_answers_404_even_when_a_later_name_could_be(self):
        """Rules: R-DSH-13
        Quirk: R-DSH-13
        """
        self.start_app()
        first = self.bg("png", b"unreadable")
        self.bg("jpg", b"readable")
        os.chmod(first, 0)
        try:
            if os.access(first, os.R_OK):
                self.skipTest("this account can read a mode 0 file")
            status, _, body = raw_request(self.sb, "GET", "/background")
            self.assertEqual((status, jbody(body)), (404, {"error": "no background image"}))
        finally:
            os.chmod(first, 0o644)
        self.assertEqual(self.bg_get(), (200, "image/png", b"unreadable"))


# ------------------------------------------------------------------------------------------------ the snapshot
class World(unittest.TestCase):
    """One sandbox shared by the tests of a class: a tracker with every feature on (sessions in every section, PRs in
    every group, banner entries, cards), started once. Read-only tests only."""
    sb = None

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox()
        cls.addClassCleanup(cls.sb.close)
        cls.keys = fx.build_full(cls.sb)


class SnapshotShape(World):
    def snap(self):
        return self.sb.api_state()

    def test_the_snapshot_has_exactly_these_members(self):
        """Rules: R-DSH-20"""
        s = self.snap()
        self.assertEqual(set(s), {"now", "waiting_count", "sessions", "health", "digest", "briefing", "standup",
                                  "release_notes", "prs", "banner", "pr_health"})
        self.assertIsInstance(s["now"], float)
        self.assertIsInstance(s["waiting_count"], int)
        for name in ("sessions", "digest", "release_notes", "prs", "banner"):
            self.assertIsInstance(s[name], list, name)
        for name in ("health", "briefing", "standup", "pr_health"):
            self.assertIsInstance(s[name], dict, name)
        self.assertTrue(all(s[n] for n in ("sessions", "digest", "release_notes", "prs", "banner")))  # a full world

    def test_health_members_and_their_types(self):
        """Rules: R-DSH-21"""
        h = self.snap()["health"]
        self.assertEqual(set(h), {"last_poll", "oc_reachable", "oc_error", "poll_seconds"})
        self.assertIsInstance(h["last_poll"], float)
        self.assertIs(h["oc_reachable"], True)
        self.assertEqual(h["oc_error"], "")
        self.assertIsInstance(h["poll_seconds"], (int, float))

    def test_a_session_row_has_the_twenty_one_members_in_the_documented_types(self):
        """Rules: R-DSH-22"""
        rows = self.snap()["sessions"]
        self.assertEqual({r["section"] for r in rows}, {"high", "medium", "low", "cleanup", "parked", "done"})
        text = ("key", "harness", "title", "state", "lifecycle", "priority", "section", "summary", "needs", "prompt", "dir",
                "resume", "orphan_reason")
        for r in rows:
            self.assertEqual(len(r), 21)
            for name in text:
                self.assertIsInstance(r[name], str, (r["key"], name))
            self.assertIsInstance(r["kind"], (str, type(None)))
            self.assertIsInstance(r["tab_no"], (int, type(None)))
            self.assertIsInstance(r["parked"], bool)
            for name in ("waiting_since", "business_wait_seconds", "wall_wait_seconds", "done_at", "updated"):
                self.assertIsInstance(r[name], (int, float, type(None)), (r["key"], name))
        self.assertTrue(any(r["tab_no"] for r in rows) and any(r["kind"] is None for r in rows))

    def test_the_other_members_are_the_objects_earlier_stages_define(self):
        """Rules: R-DSH-23"""
        s = self.snap()
        self.assertEqual(set(s["digest"][0]), {"month", "label", "command"})
        self.assertEqual(set(s["briefing"]), {"enabled", "day", "lines", "status", "error", "written_at", "refreshed_at",
                                              "running"})
        self.assertEqual(set(s["standup"]), {"enabled", "lines", "status", "error", "jira_error", "covers_from", "ok_at",
                                             "refreshed", "running", "fresh", "business_day", "recap_time"})
        self.assertEqual(set(s["release_notes"][0]), {"repo", "name", "ref", "set_at", "checked_at", "error", "branch",
                                                      "loaded", "tickets", "maintenance", "truncated", "copy"})
        self.assertEqual(set(s["release_notes"][0]["tickets"][0]), {"key", "title", "note", "reverted"})
        self.assertEqual(set(s["prs"][0]), {"key", "group", "repo", "number", "title", "url", "draft", "review", "ci", "updated",
                                            "alerting", "ci_wait", "new_comments", "new_comments_capped"})
        kinds = {e["kind"] for e in s["banner"]}
        self.assertEqual(kinds, {"approved", "changes", "comments", "ci_failed"})
        for e in s["banner"]:
            base = {"id", "key", "dimension", "kind", "repo", "number", "title", "url", "since", "business_seconds"}
            self.assertEqual(set(e), base | ({"count", "capped"} if e["kind"] == "comments" else set()))
        self.assertEqual(set(s["pr_health"]), {"enabled", "ok", "error", "last_poll"})

    def test_a_full_snapshot_has_the_shapes_of_the_spec_sample(self):
        """Rules: R-DSH-25"""
        sample, live = spec_sample(), self.snap()
        by_kind = {e["kind"]: e for e in sample["banner"]}  # a comments entry has two more members than the others
        for e in live["banner"]:
            self.assertEqual(shape_ok(by_kind["comments" if e["kind"] == "comments" else "approved"], e), [], e["id"])
        self.assertEqual(shape_ok(dict(sample, banner=[]), dict(live, banner=[])), [])
        for name in ("briefing", "standup", "pr_health", "health"):
            self.assertEqual(set(sample[name]), set(live[name]), name)
        self.assertEqual(set(sample), set(live))

    def test_the_sample_is_a_whole_snapshot_the_page_could_draw(self):
        """Rules: R-DSH-25"""
        sample = spec_sample()
        self.assertEqual(set(sample), {"now", "waiting_count", "sessions", "health", "digest", "briefing", "standup",
                                       "release_notes", "prs", "banner", "pr_health"})
        self.assertEqual(sample["now"], DEFAULT_NOW)
        self.assertEqual(set(sample["sessions"][0]), set(self.snap()["sessions"][0]))


class SnapshotGhDown(TrackerCase):
    def test_a_failing_gh_adds_the_banner_entry_with_only_an_id_a_kind_and_a_message(self):
        """Rules: R-DSH-25"""
        fx.gh_pages(self.sb)
        fx.gh_fails(self.sb, stderr="not logged in", code=4)
        self.sb.write_config({"pr_watch": True, "gh_poll_seconds": 10})
        self.sb.start_tracker()
        state = self.sb.api_state()
        self.assertFalse(state["pr_health"]["ok"])
        entry = state["banner"][0]
        sample = [e for e in spec_sample()["banner"] if e["kind"] == "gh_unavailable"][0]
        self.assertEqual(entry, sample)
        self.assertEqual(set(entry), {"id", "kind", "message"})


class SnapshotOff(TrackerCase):
    def test_with_every_optional_feature_off_every_member_is_still_there(self):
        """Rules: R-DSH-24"""
        self.sb.write_config({})  # the harness base config has them all off
        self.sb.start_tracker()
        s = self.sb.api_state()
        self.assertEqual(set(s), set(spec_sample()))
        self.assertEqual((s["prs"], s["banner"], s["digest"], s["release_notes"], s["sessions"]), ([], [], [], [], []))
        self.assertEqual(s["pr_health"]["enabled"], False)
        self.assertEqual((s["briefing"]["enabled"], s["briefing"]["lines"]), (False, []))
        self.assertEqual((s["standup"]["enabled"], s["standup"]["lines"]), (False, []))
        sample = spec_sample()
        for name in ("health", "briefing", "standup", "pr_health"):
            self.assertEqual(set(s[name]), set(sample[name]), name)
        self.assertEqual(shape_ok(sample["briefing"], s["briefing"]), [])
        self.assertEqual(shape_ok(sample["standup"], s["standup"]), [])


# ------------------------------------------------------------------------------------------------ the served page, as text
# Every user-visible string the spec states, by the rules that state it. A rebuild may build a string from pieces, but each
# piece named here must be in the page's text (JavaScript \u escapes are decoded first).
UI_STRINGS = {
    "R-DSH-30": ["Parallel Agents Lookout", "Agents and tickets and PRs, oh my!"],
    "R-DSH-33": ["Updates paused: ", ". Click elsewhere to resume.", "menu open", "typing", "text selected"],
    "R-DSH-34": ["updated ", "page error"],
    "R-DSH-35": ["High", "Medium", "Low", "Needs cleanup approval", "Parked", "Pick up here", "Since last standup", "Done"],
    "R-DSH-36": ["Nothing here."],
    "R-DSH-38": ["Monthly digest due for ", ". Run: "],
    "R-DSH-39": ["Agents", "\U0001F514 "],
    "R-DSH-42": ["Terminal tab label: look for the tab showing this number. Click to change it."],
    "R-DSH-41": ["OpenCode", "Claude Code"],
    "R-DSH-47": ["Flagged: "],
    "R-DSH-49": ["Needs: "],
    "R-DSH-50": ["Original prompt"],
    "R-DSH-51": ["Copy", "Copied"],
    "R-DSH-52": ["Park", "Unpark", "Done", "Mark done", "Keep", "Delete"],
    "R-DSH-53": ["Action failed: "],
    "R-DSH-54": ["New number for tab ", " (a tab that already has it swaps with this one):",
                 "The tab number must be a whole number of 1 or more."],
    "R-DSH-55": ["Active sessions"],
    "R-DSH-60": ["Renumber tabs", "Renumber the Terminal tabs ", " to 1–", ", keeping their order"],
    "R-DSH-61": ["Renumber"],
    "R-DSH-66": ["Tracker is not polling (last poll ", " ago).", "OpenCode service unreachable: ", ". OpenCode state is frozen.",
                 "unknown"],
    "R-DSH-70": ["Dismiss", " business"],
    "R-DSH-71": ["✅ Approved", "✋ Changes requested", "❌ CI failed", "\U0001F4AC New comments", "\U0001F4AC "],
    "R-DSH-73": [" new comment", "+"],
    "R-DSH-74": ["Dismiss failed: "],
    "R-DSH-76": ["Approved", "Changes requested", "CI failed", "Awaiting review", "Draft", "No open PRs"],
    "R-DSH-78": ["Waiting on CI"],
    "R-DSH-79": ["just now", " ago", " · updated "],
    "R-DSH-85": ["prod at", "tag or commit", " prod ref", "Save", "set ", ": not yet in prod"],
    "R-DSH-86": ["Could not save: "],
    "R-DSH-88": ["Type the tag or commit prod runs, then Save.", "Checking…", "Up to date with ", " not yet in prod",
                 "+ ", "maintenance update", "Showing the newest 250 commits; older ones in the range are not listed."],
    "R-DSH-89": [" (includes a revert)", "no note"],
    "R-DSH-92": ["Writing the briefing…", "Briefing failed: ", "Last attempt failed: ", "No briefing yet.", "Refresh"],
    "R-DSH-94": [" failed: "],
    "R-DSH-90": ["refreshed ", "written "],
    "R-DSH-95": ["since "],
    "R-DSH-96": ["Writing the recap…", "Recap failed: ", "Epic grouping incomplete: ", "Nothing logged since the last standup.",
                 "Next recap at ", "No recap today (not a business day)."],
    "R-DSH-100": ["Cannot reach the tracker at this address. Is it running?"],
    "R-DSH-102": ["The tracker is running, but this page failed to draw it: ", ". Details are in the browser console."],
}


class ServedPage(unittest.TestCase):
    """What `GET /` serves, read as text."""

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox()
        cls.addClassCleanup(cls.sb.close)
        cls.sb.write_config({})
        cls.sb.start_tracker(wait_poll=False)
        cls.html = cls.sb.get("/")[1].decode("utf-8")
        cls.text = decode_js(cls.html)
        cls.css = re.search(r"<style>(.*?)</style>", cls.html, re.S).group(1)
        cls.script = re.search(r"<script>(.*?)</script>", cls.html, re.S).group(1)

    def squash(self, css):
        return re.sub(r"\s+", "", css).lower()

    def test_the_page_builds_no_markup_and_loads_nothing_from_elsewhere(self):
        """Rules: R-DSH-103"""
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(bad, self.html)
        self.assertNotIn("<script src", self.html)
        self.assertNotRegex(self.html, r"<script[^>]*\ssrc=")
        self.assertNotRegex(self.html, r'<link[^>]*rel="stylesheet"')
        self.assertEqual(len(re.findall(r"<script\b", self.html)), 1)
        self.assertEqual(len(re.findall(r"<style\b", self.html)), 1)
        self.assertNotRegex(self.script, r"https?://[^\s\"']*\.(com|org|net|io)")
        self.assertNotIn("@import", self.css)
        for name in ("import(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon"):
            self.assertNotIn(name, self.script)

    def test_the_only_paths_the_script_requests_are_the_six_posts_and_the_snapshot(self):
        """Rules: R-DSH-104"""
        paths = set(re.findall(r"""["'`](/api/[^"'`]*)["'`]""", self.script))
        self.assertEqual(paths, {"/api/state", "/api/session/", "/api/pr/", "/api/briefing/refresh", "/api/standup/refresh",
                                 "/api/release-notes/prod", "/api/tabs/compact"})
        self.assertIn('"/dismiss"', self.script)
        self.assertEqual(len(re.findall(r"\bfetch\(", self.script)), 5)  # state + session + dismiss + prod ref + refresh helper
        self.assertNotRegex(self.script, r"""fetch\(\s*["'`]https?:""")

    def test_the_document_starts_with_the_doctype_and_binds_no_key_but_enter_in_the_prod_ref_input(self):
        """Rules: R-DSH-01, R-DSH-42, R-DSH-86"""
        self.assertTrue(self.html.startswith("<!doctype html>\n"), self.html[:30])
        self.assertNotRegex(self.html, r"(?i)tabindex|accesskey|contenteditable")
        self.assertEqual(len(re.findall(r"keydown|keyup|keypress", self.script)), 1)
        self.assertRegex(self.script, r'addEventListener\("keydown",\s*\(?e\)?\s*=>\s*\{?\s*if \(e\.key === "Enter"\)')

    def test_the_rules_that_only_a_browser_can_check_are_marked_browser_tested_in_the_spec(self):
        """Rules: R-DSH-116"""
        weak = {"test_every_user_visible_string_of_the_spec_is_in_the_page", "test_the_spec_names_every_string_it_quotes_from_the_page"}
        # Rules that the document's text settles whole: the order of the skeleton, and the paths the script requests.
        # For any other rule a test of this class reads only that a word, a number or a declaration is in the page.
        text_settles = {"R-DSH-30", "R-DSH-104"}
        checked, browser = set(text_settles), set()
        with open(os.path.join(HERE, "test_07_dashboard.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            chrome = any(isinstance(d, ast.Name) and d.id == "NEED_CHROME" for d in cls.decorator_list)
            for f in cls.body:
                if isinstance(f, ast.FunctionDef) and f.name.startswith("test") and f.name not in weak:
                    rules = re.findall(r"R-DSH-\d+", ast.get_docstring(f) or "")
                    if chrome:
                        browser.update(rules)
                    elif cls.name != "ServedPage":
                        checked.update(rules)
        marked = {m.group(1) for m in re.finditer(r"^- \*\*(R-DSH-\d+)\*\* .*Browser-tested\.$", spec_text(), re.M)}
        self.assertEqual(sorted(marked ^ (browser - checked)), [])
        self.assertGreater(len(marked), 50)

    def test_the_skeleton_is_in_the_documented_order(self):
        """Rules: R-DSH-30"""
        body = self.html[self.html.index("<body>"):]
        order = ["<header>", "<h1 ", ">Parallel Agents Lookout</h1>", 'id="tabs"', 'id="paused"', 'id="meta"', "</header>",
                 'id="alerts"', 'id="pr-banner"', 'id="layout"', '<main id="main">', '<aside id="prs">', "<script>"]
        last = -1
        for token in order:
            at = body.find(token, last + 1)
            self.assertGreater(at, last, token)
            last = at
        self.assertIn('title="Agents and tickets and PRs, oh my!"', body)
        self.assertRegex(body, r'<div id="alerts"></div>\s*<div id="pr-banner"></div>\s*<div id="layout">')
        self.assertRegex(body, r'<span id="tabs"></span><span id="paused"></span><span id="meta"></span>')

    def test_the_page_polls_every_five_seconds_without_the_cache(self):
        """Rules: R-DSH-31"""
        self.assertRegex(self.script, r"setInterval\(\s*refresh\s*,\s*5000\s*\)")
        self.assertRegex(self.script, r'fetch\("/api/state",\s*\{\s*cache:\s*"no-store"\s*\}\)')

    def test_every_user_visible_string_of_the_spec_is_in_the_page(self):
        """Rules: R-DSH-30, R-DSH-33, R-DSH-34, R-DSH-35, R-DSH-36, R-DSH-38, R-DSH-39, R-DSH-41, R-DSH-42, R-DSH-47, R-DSH-49
        Rules: R-DSH-50, R-DSH-51, R-DSH-52, R-DSH-53, R-DSH-54, R-DSH-55, R-DSH-60, R-DSH-61, R-DSH-66, R-DSH-70, R-DSH-71
        Rules: R-DSH-73, R-DSH-74, R-DSH-76, R-DSH-78, R-DSH-79, R-DSH-85, R-DSH-86, R-DSH-88, R-DSH-89, R-DSH-90, R-DSH-92
        Rules: R-DSH-94, R-DSH-95, R-DSH-96, R-DSH-100, R-DSH-102
        """
        missing = ["%s: %r" % (rule, s) for rule, strings in sorted(UI_STRINGS.items()) for s in strings if s not in self.text]
        self.assertEqual(missing, [])

    def test_the_spec_names_every_string_it_quotes_from_the_page(self):
        """Rules: R-DSH-35, R-DSH-96"""
        spec = spec_text()
        for s in ("Needs cleanup approval", "Nothing here.", "Type the tag or commit prod runs, then Save.",
                  "No recap today (not a business day).", "Cannot reach the tracker at this address. Is it running?"):
            self.assertIn(s, spec)
            self.assertIn(s, self.text)

    def test_every_palette_colour_of_the_spec_is_in_the_style_sheet(self):
        """Rules: R-DSH-110, R-DSH-112, R-DSH-113, R-DSH-114"""
        css = self.squash(self.css)
        rows = palette_rows()
        self.assertGreaterEqual(len(rows), 18)
        for role, light, dark in rows:
            for h in light + dark:
                self.assertTrue(has_hex(css, h), (role, h))
        for fixed in ("#d000d0", "#fff", "#8e24aa", "#ffd400", "#000", "#64b5f6", "#d0d0d4"):
            self.assertTrue(has_hex(css, fixed), fixed)
        self.assertIn("rgba(127,127,127,.15)", css)
        self.assertIn("color-scheme:lightdark", css)
        self.assertIn("@media(prefers-color-scheme:dark)", css)

    def test_every_colour_in_the_style_sheet_is_in_the_spec(self):
        """Rules: R-DSH-112, R-DSH-113"""
        spec = self.squash(spec_text())
        literals = set(re.findall(r"#[0-9a-fA-F]{3,6}\b", self.css))
        self.assertGreaterEqual(len(literals), 30)
        unknown = sorted(h for h in literals if not has_hex(spec, h))
        self.assertEqual(unknown, [])

    def test_the_style_sheet_has_the_documented_sizes_breakpoint_and_background(self):
        """Rules: R-DSH-111, R-DSH-115, R-DSH-116, R-DSH-117, R-DSH-14"""
        css = self.squash(self.css)
        for token in ("@media(min-width:1500px)", "minmax(0,1100px)minmax(380px,1fr)", "grid-template-columns:minmax(0,1fr)",
                      "url(/background)", "no-repeatcentercenter/coverfixed", 'font:14px/1.4-apple-system,blinkmacsystemfont,"segoeui",sans-serif',
                      "ui-monospace,menlo,monospace", "max-width:1100px"):
            self.assertIn(token, css, token)
        derived = {"0", "19.6", "0.78", "0.88", "16.5", "16.8", "21.6", "84", "500"}  # computed from em values, not written as px
        wanted = set()
        for sel, prop, light, dark in style_rows():
            wanted.update(re.findall(r"(\d+(?:\.\d+)?)px", light + " " + dark))
        raw = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        missing = sorted(n for n in wanted - derived if not has_px(raw, n))
        self.assertEqual(missing, [])
        self.assertIn("letter-spacing:.06em", css)
        self.assertIn("opacity:.55", css)
        self.assertIn("color-mix(insrgb,var(--c)14%,var(--card))", css)

    def test_every_class_and_id_the_style_sheet_names_is_in_the_spec(self):
        """Rules: R-DSH-116"""
        css = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        names = set(re.findall(r"[.#]([a-zA-Z][\w-]*)", re.sub(r"\{[^}]*\}", "{}", css)))
        self.assertGreaterEqual(len(names), 40)
        self.assertEqual(sorted(names - spec_names()), [])
        self.assertGreaterEqual(len(style_rows()), 220)

    def test_the_spec_names_are_read_whole_not_as_parts_of_other_words(self):
        """Rules: R-DSH-116"""
        self.assertTrue(has_px("a{margin:11px}", "11"))
        self.assertFalse(has_px("a{margin:11px}", "1"))
        self.assertFalse(has_px("a{margin:1.5px}", "5"))
        self.assertTrue(has_px("a{margin:0 1px}", "1"))
        self.assertTrue(has_hex("color:#ffffff;", "#fff"))
        self.assertFalse(has_hex("color:#ffffff1a;", "#fff"))  # the start of a longer colour does not count
        self.assertFalse(has_hex("color:#1d1d1f;", "#1d1d1e"))
        self.assertIn("row", spec_names())
        self.assertNotIn("ro", spec_names())

    def test_every_class_and_id_the_page_draws_is_in_the_spec(self):
        """Rules: R-DSH-116"""
        calls = set(re.findall(r'el\("[a-z0-9]+",\s*"([^"]+)"', self.script))
        names = {n for c in calls for n in c.split()}
        self.assertGreaterEqual(len(names), 20)
        self.assertEqual(sorted(n for n in names if n not in spec_names() and not n.endswith("-")), [])


# ------------------------------------------------------------------------------------------------ the page, drawn in Chrome
ROWS_JS = """(() => Object.fromEntries([...document.querySelectorAll('#main .row, #prs .row')]
  .filter(r => r.querySelector('.title')).map(r => [r.querySelector('.title').textContent, {
    cls: r.className, section: r.parentElement.className,
    top: [...r.querySelector('.top').children].map(c => [c.tagName.toLowerCase(), c.className, c.textContent]),
    kids: [...r.children].map(c => [c.tagName.toLowerCase(), c.className]),
    texts: [...r.children].map(c => c.textContent),
    select: r.querySelector('select') ? {value: r.querySelector('select').value,
        options: [...r.querySelector('select').options].map(o => [o.value, o.textContent])} : null,
    actions: r.querySelector('.actions') ? [...r.querySelector('.actions').children].map(b => [b.textContent, b.className, b.disabled]) : null,
    tab: r.querySelector('.badge.tab') ? [r.querySelector('.badge.tab').className, r.querySelector('.badge.tab').title] : null,
    where: r.querySelector('.line.dim code') ? r.querySelector('.line.dim code').parentElement.textContent : null,
    details: r.querySelector('details') ? [r.querySelector('details summary').textContent, r.querySelector('details pre').textContent] : null,
  }])))()"""


def plain_spaces(value):
    """The answer of a script with each narrow no-break space (that newer browsers put before AM and PM) as a plain space."""
    if isinstance(value, str):
        return value.replace("\u202f", " ")
    if isinstance(value, list):
        return [plain_spaces(v) for v in value]
    if isinstance(value, dict):
        return {k: plain_spaces(v) for k, v in value.items()}
    return value


class BrowserCase(unittest.TestCase):
    """A stand-in tracker serving the real page and a chosen snapshot, and one headless Chrome looking at it."""
    width, height, dark = 1600, 1000, False

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox()
        cls.addClassCleanup(cls.sb.close)
        cls.sb.write_config({})
        cls.sb.start_tracker(wait_poll=False)
        cls.stub = StubTracker(cls.sb.get("/")[1])
        cls.addClassCleanup(cls.stub.close)
        cls.b = Browser(cls.width, cls.height, cls.dark)
        cls.addClassCleanup(cls.b.close)
        cls.b.fake_date(NOW)  # the page's own idea of "today" is the day of the fixtures (R-DSH-90)

    def load(self, snap, ready=None, status=200):
        """Serve this snapshot (with this status), forget earlier requests and load the page afresh."""
        self.stub.set_state(snap)
        self.stub.posts.clear()
        self.stub.state_requests.clear()
        self.stub.post_status, self.stub.post_body, self.stub.post_raw, self.stub.state_status = 200, {"ok": True}, None, status
        self.stub.post_drop, self.stub.post_delay = False, 0.0
        if ready:
            self.b.goto(self.stub.url, ready=ready)
        else:
            self.b.goto(self.stub.url)

    def js(self, expression):
        return plain_spaces(self.b.js(expression))

    def q(self, selector, expr="e.textContent"):
        return self.js("[...document.querySelectorAll(%s)].map(e => %s)" % (json.dumps(selector), expr))

    def one(self, selector, expr="e.textContent"):
        return self.js("(e => e ? %s : null)(document.querySelector(%s))" % (expr, json.dumps(selector)))

    def rows(self):
        return self.js(ROWS_JS)

    def sections(self):
        return self.js("[...document.querySelectorAll('#main > section')].map(s => [s.className, s.querySelector('h2').textContent])")

    def wait_posts(self, n=1, timeout=10.0):
        deadline = time.monotonic() + timeout
        while self.stub.post_count() < n:
            if time.monotonic() > deadline:
                raise AssertionError("expected %d POST(s), saw %d" % (n, self.stub.post_count()))
            time.sleep(0.02)
        return self.stub.posts[:n] if n > 1 else self.stub.posts[0]

    def click(self, selector, nth=0):
        self.js("document.querySelectorAll(%s)[%d].click()" % (json.dumps(selector), nth))

    def button(self, text, nth=0):
        """Click the nth button whose text is `text`."""
        self.js("[...document.querySelectorAll('button')].filter(b => b.textContent === %s)[%d].click()" % (json.dumps(text), nth))


@NEED_CHROME
class DrawnFullPage(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snap = fx.full_snapshot()
        cls.stub.set_state(cls.snap)
        cls.b.goto(cls.stub.url)
        cls.all = cls.b.js(ROWS_JS)

    def test_the_body_holds_the_header_the_alert_areas_and_the_two_columns_in_order(self):
        """Rules: R-DSH-30, R-DSH-34"""
        self.assertEqual(self.js("[...document.body.children].map(e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : ''))"),
                         ["header", "div#alerts", "div#pr-banner", "div#layout", "script"])
        self.assertEqual(self.js("[...document.querySelector('header').children].map(e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : ''))"),
                         ["h1", "span#tabs", "span#paused", "span#meta"])
        self.assertEqual(self.js("[...document.getElementById('layout').children].map(e => e.tagName.toLowerCase() + '#' + e.id)"),
                         ["main#main", "aside#prs"])
        self.assertEqual(self.one("h1"), "Parallel Agents Lookout")
        self.assertEqual(self.one("h1", "e.title"), "Agents and tickets and PRs, oh my!")
        self.assertEqual(self.one("#meta"), "updated 10:00:00 AM")

    def test_sections_come_in_order_with_their_counts_and_hold_their_rows(self):
        """Rules: R-DSH-35, R-DSH-36, R-DSH-37"""
        self.assertEqual(self.sections(), [
            ["high", "High (2)"], ["medium", "Medium (3)"], ["low", "Low (1)"], ["cleanup", "Needs cleanup approval (1)"],
            ["parked", "Parked (1)"], ["briefing", "Pick up here · written 09:00 AM"],
            ["standup", "Since last standup · since Mon, Mar 2 10:00 AM · written 09:15 AM"], ["done", "Done (1)"]])
        want = {"high": ["Fix the widget loader", "Refactor the image gallery"],
                "medium": ["Migrate the checkout form", "Update the docs", "Run the nightly import"],
                "low": ["Tidy the README"], "cleanup": ["Spike a caching layer"], "parked": ["Investigate the flaky test"],
                "done": ["Ship the retry fix"]}
        for section, titles in want.items():
            self.assertEqual(self.q("#main > section.%s .top .title" % section), titles, section)
        self.assertEqual(self.q("#main > section h2", "e.firstChild.textContent")[5:7], ["Pick up here", "Since last standup"])

    def test_a_row_has_its_classes_select_badges_title_and_state_in_order(self):
        """Rules: R-DSH-40, R-DSH-41, R-DSH-42, R-DSH-45"""
        r = self.all["Fix the widget loader"]
        self.assertEqual(r["cls"], "row waiting high")
        self.assertEqual([t[:2] for t in r["top"]], [["select", ""], ["span", "badge tab waiting"], ["span", "badge"],
                                                      ["span", "title"], ["span", "state wait"]])
        self.assertEqual([t[2] for t in r["top"][1:]], ["1", "Claude Code", "Fix the widget loader",
                                                         "waiting · turn-ended · 1h 0m business (1h 18m wall)"])
        self.assertEqual(r["select"], {"value": "high", "options": [["high", "High"], ["medium", "Medium"], ["low", "Low"]]})
        self.assertEqual(r["tab"][1], "Terminal tab label: look for the tab showing this number. Click to change it.")
        run = self.all["Refactor the image gallery"]
        self.assertEqual(run["cls"], "row high")
        self.assertEqual([t[:2] for t in run["top"]], [["select", ""], ["span", "badge tab running"], ["span", "badge"],
                                                        ["span", "title"], ["span", "state"]])
        self.assertEqual(run["top"][-1][2], "running")
        self.assertEqual(self.all["Run the nightly import"]["top"][-1][2], "running · background")
        self.assertEqual(self.all["Migrate the checkout form"]["top"][-1][2], "waiting · permission · 30m business (30m wall)")
        self.assertEqual(self.all["Ship the retry fix"]["top"][-1][2], "ended")
        oc = self.all["Update the docs"]
        self.assertEqual([t[2] for t in oc["top"] if t[1] == "badge"], ["OpenCode"])
        self.assertIsNone(oc["tab"])
        self.assertEqual(oc["cls"], "row waiting medium")

    def test_cleanup_and_done_rows_have_no_select_and_parked_rows_keep_theirs(self):
        """Rules: R-DSH-41, R-DSH-40, R-DSH-42"""
        for title in ("Spike a caching layer", "Ship the retry fix"):
            self.assertIsNone(self.all[title]["select"], title)
        parked = self.all["Investigate the flaky test"]
        self.assertEqual((parked["cls"], parked["select"]["value"]), ("row waiting parked", "medium"))
        self.assertEqual(self.all["Spike a caching layer"]["cls"], "row waiting cleanup")
        self.assertEqual(self.all["Ship the retry fix"]["cls"], "row done")
        self.assertEqual(self.all["Ship the retry fix"]["top"][0][:2], ["span", "badge"])

    def test_the_tab_badge_colour_class_follows_the_dot_rule(self):
        """Rules: R-DSH-42"""
        self.assertEqual(self.all["Fix the widget loader"]["tab"][0], "badge tab waiting")
        self.assertEqual(self.all["Refactor the image gallery"]["tab"][0], "badge tab running")
        self.assertEqual(self.all["Investigate the flaky test"]["tab"][0], "badge tab idle")  # parked

    def test_the_lines_of_a_row_come_in_the_documented_order(self):
        """Rules: R-DSH-40, R-DSH-47, R-DSH-48, R-DSH-49, R-DSH-50, R-DSH-51"""
        r = self.all["Fix the widget loader"]
        self.assertEqual([k[1] for k in r["kids"]], ["top", "line", "line needs", "", "line dim", "actions"])
        self.assertEqual(r["texts"][1], "Retry logic added and the loader tests pass.")
        self.assertEqual(r["texts"][2], "Needs: Shall I open the PR now?")
        self.assertEqual(r["details"], ["Original prompt", "Fix the widget loader so it retries once."])
        self.assertEqual(r["where"], "/work/widgets  cd /work/widgets && claude --resume hw" + " Copy")
        flagged = self.all["Spike a caching layer"]
        self.assertEqual([k[1] for k in flagged["kids"]], ["top", "line dim", "line dim", "actions"])
        self.assertEqual(flagged["texts"][1], "Flagged: no reply after 4 business hours")
        self.assertEqual(self.all["Update the docs"]["where"], "/work/widgets  opencode --session ses_abc123 Copy")
        self.assertEqual(self.all["Tidy the README"]["kids"][-1], ["div", "actions"])

    def test_a_row_that_is_not_waiting_shows_no_needs_line(self):
        """Rules: R-DSH-49"""
        for title in ("Refactor the image gallery", "Run the nightly import", "Ship the retry fix"):
            self.assertNotIn("line needs", [k[1] for k in self.all[title]["kids"]], title)

    def test_the_buttons_of_a_row_depend_on_its_section(self):
        """Rules: R-DSH-52"""
        want = {"Fix the widget loader": [["Park", ""], ["Done", ""]], "Tidy the README": [["Park", ""], ["Done", ""]],
                "Migrate the checkout form": [["Park", ""], ["Done", ""]],
                "Investigate the flaky test": [["Unpark", ""], ["Done", ""]],
                "Spike a caching layer": [["Mark done", ""], ["Keep", ""], ["Delete", "danger"]]}
        for title, buttons in want.items():
            self.assertEqual([b[:2] for b in self.all[title]["actions"]], buttons, title)
        self.assertIsNone(self.all["Ship the retry fix"]["actions"])
        self.assertNotIn("actions", [k[1] for k in self.all["Ship the retry fix"]["kids"]])

    def test_the_active_sessions_divider_marks_the_end_of_the_waiting_rows_in_each_priority_section(self):
        """Rules: R-DSH-55"""
        for section, expect in (("high", ["h2", "row", "divider", "row"]), ("medium", ["h2", "row", "row", "divider", "row"]),
                                ("low", ["h2", "row"]), ("cleanup", ["h2", "row"]), ("parked", ["h2", "row"])):
            self.assertEqual(self.q("#main > section.%s > *" % section, "e.tagName === 'H2' ? 'h2' : e.className.split(' ')[0]"), expect, section)
        self.assertEqual(self.q(".divider"), ["Active sessions", "Active sessions"])

    def test_the_header_button_the_title_and_the_digest_banner(self):
        """Rules: R-DSH-60, R-DSH-39, R-DSH-38, R-DSH-66"""
        self.assertEqual(self.q("#tabs > *", "e.tagName + ':' + e.textContent + ':' + e.title"),
                         ["BUTTON:Renumber tabs:Renumber the Terminal tabs 1, 2, 4, 6, 8 to 1–5, keeping their order"])
        self.assertEqual(self.js("document.title"), "\U0001F514 (4) Agents")
        self.assertEqual(self.q("#alerts > *", "e.className + ':' + e.textContent"),
                         ["banner:Monthly digest due for February 2026. Run: ~/.agent-tracker/app/bin/worklog-digest 2026-02"])

    def test_the_pr_banner_has_one_entry_per_alert_with_label_link_title_time_and_dismiss(self):
        """Rules: R-DSH-70, R-DSH-71, R-DSH-72"""
        entries = self.js("[...document.querySelectorAll('#pr-banner > .pr-banner')].map(d => [...d.children].map(c => [c.tagName.toLowerCase(), c.className, c.textContent, c.getAttribute('href'), c.target, c.rel]))")
        self.assertEqual([e[0][2] for e in entries], ["✅ Approved", "✋ Changes requested", "\U0001F4AC 2 new comments", "❌ CI failed"])
        self.assertEqual([e[1][2] for e in entries], ["testorg/widgets#101", "testorg/widgets#102", "testorg/widgets#106",
                                                       "testorg/gadgets#103"])
        for e in entries:
            self.assertEqual([c[0] for c in e], ["span", "a", "span", "span", "button"])
            self.assertEqual([c[1] for c in e], ["", "", "pr-title", "", ""])
            self.assertEqual([e[2][2], e[3][2], e[4][2]], ["Fix the widget", "1h 0m business", "Dismiss"])
            self.assertEqual((e[1][4], e[1][5]), ("_blank", "noopener"))
        self.assertEqual(entries[0][1][3], "https://example.test/testorg/widgets/pull/101")
        self.assertEqual(entries[3][1][3], "https://example.test/testorg/gadgets/pull/103")

    def test_the_pr_column_has_a_section_per_group_with_the_rows_in_order(self):
        """Rules: R-DSH-76, R-DSH-77"""
        self.assertEqual(self.q("#prs > section", "e.className + '|' + e.querySelector('h2').textContent"), [
            "g-approved|Approved (2)", "g-changes|Changes requested (1)", "g-ci_failed|CI failed (2)",
            "g-awaiting|Awaiting review (1)", "g-draft|Draft (1)", "release|widgets: not yet in prod",
            "release|gadgets: not yet in prod"])
        self.assertEqual(self.q("#prs > section.g-approved .row", "e.className"),
                         ["row pr g-approved alerting", "row pr g-approved"])
        self.assertEqual(self.q("#prs > section.g-ci_failed .row", "e.className"),
                         ["row pr g-ci_failed alerting", "row pr g-ci_failed ci-approved alerting"])
        self.assertEqual(self.q("#prs > section.g-draft .row, #prs > section.g-awaiting .row", "e.className"),
                         ["row pr g-awaiting alerting", "row pr g-draft"])
        self.assertEqual(self.q("#prs .row.pr button"), [])  # a PR row has no buttons

    def test_a_pr_row_has_a_link_title_the_badges_that_differ_from_its_heading_and_a_closing_line(self):
        """Rules: R-DSH-77, R-DSH-78, R-DSH-79"""
        a = self.all
        self.assertEqual([t[1:] for t in a["Add retry to the widget loader"]["top"]], [["", "testorg/widgets#101"], ["title", "Add retry to the widget loader"]])
        self.assertEqual([(t[1], t[2]) for t in a["Bump the toolchain"]["top"]],
                         [("", "testorg/widgets#105"), ("title", "Bump the toolchain"), ("badge", "Waiting on CI")])
        self.assertEqual([t[2] for t in a["Cache the product list"]["top"]], ["testorg/gadgets#103", "Cache the product list", "Awaiting review"])
        self.assertEqual([t[2] for t in a["Fix the pagination bug"]["top"]], ["testorg/gadgets#104", "Fix the pagination bug", "Approved"])
        self.assertEqual([t[2] for t in a["Document the loader options"]["top"]],
                         ["testorg/widgets#106", "Document the loader options", "2 new comments"])  # no review badge: it is Awaiting review already
        self.assertEqual([t[2] for t in a["Rename the gallery props"]["top"]], ["testorg/widgets#102", "Rename the gallery props"])
        self.assertEqual([t[2] for t in a["Draft: plan the gallery rewrite"]["top"]], ["testorg/gadgets#107", "Draft: plan the gallery rewrite"])
        self.assertEqual(a["Cache the product list"]["texts"][-1], "CI failed · updated 2h 0m ago")
        self.assertEqual(a["Bump the toolchain"]["texts"][-1], "CI pending · updated 2h 0m ago")
        self.assertEqual(self.q("#prs .row.pr .line.dim > span", "e.className + ':' + e.textContent"),
                         [":CI passed", ":CI pending", ":CI pending", "ci-failed:CI failed", "ci-failed:CI failed", ":CI passed", ":CI passed"])

    def test_the_cards_show_their_ticket_lines_and_the_one_without_a_ref_asks_for_one(self):
        """Rules: R-DSH-85, R-DSH-88, R-DSH-89"""
        top = self.js("[...document.querySelectorAll('#prs > section.release')].map(s => [...s.querySelector('.top').children].map(c => [c.tagName.toLowerCase(), c.className, c.textContent, c.value === undefined ? null : c.value, c.placeholder || null, c.getAttribute('aria-label')]))")
        self.assertEqual(top[0], [["span", "dim", "prod at", None, None, None], ["input", "ref", "", "v1.2.3", "tag or commit", "widgets prod ref"],
                                  ["button", "", "Save", "", None, None], ["span", "dim", "set Mon, Mar 2", None, None, None],
                                  ["button", "", "Copy", "", None, None]])
        self.assertEqual([t[2] for t in top[1]], ["prod at", "", "Save"])
        self.assertEqual(top[1][1][3:], ["", "tag or commit", "gadgets prod ref"])
        first = self.js("[...document.querySelector('#prs > section.release .row').children].slice(1).map(c => [c.className, c.textContent, [...c.children].map(x => x.className + ':' + x.textContent)])")
        self.assertEqual(first, [["line dim", "2 tickets not yet in prod", []],
                                 ["rn", "ECHO-124Gallery fetch retry (includes a revert)no note",
                                  ["rn-key:ECHO-124", ":Gallery fetch retry (includes a revert)", "badge:no note"]],
                                 ["rn", "ECHO-123Widget loaderWidgets now load faster.",
                                  ["rn-key:ECHO-123", ":Widget loader", "rn-note:Widgets now load faster."]],
                                 ["line dim", "+ 1 maintenance update", []]])
        self.assertEqual(self.js("[...document.querySelectorAll('#prs > section.release')][1].querySelector('.row > :nth-child(2)').outerHTML"),
                         '<div class="empty">Type the tag or commit prod runs, then Save.</div>')

    def test_the_briefing_card_shows_its_lines_with_the_lead_in_bold_and_a_refresh_button(self):
        """Rules: R-DSH-90, R-DSH-91, R-DSH-92, R-DSH-93"""
        card = self.js("[...document.querySelector('#main > section.briefing .row').children].map(c => [c.tagName.toLowerCase(), c.className, c.textContent, [...c.children].map(x => x.tagName.toLowerCase() + ':' + x.textContent)])")
        self.assertEqual(card, [
            ["div", "line", "Widgets platform: Merge the loader PR (you); the gallery refactor is waiting on a review.", ["b:Widgets platform:"]],
            ["div", "line", "Docs: Finish the README tidy.", ["b:Docs:"]],
            ["div", "line", "Nothing blocked.", []],
            ["div", "actions", "Refresh", ["button:Refresh"]]])
        self.assertEqual(self.one("#main > section.briefing h2 .when", "e.className + '|' + e.textContent"),
                         "when| · written 09:00 AM")
        self.assertEqual(self.one("#main > section.briefing .row", "e.className"), "row briefing")

    def test_the_recap_card_shows_its_lines_and_when_it_covers(self):
        """Rules: R-DSH-95, R-DSH-96, R-DSH-93, R-DSH-91"""
        card = self.js("[...document.querySelector('#main > section.standup .row').children].map(c => [c.className, c.textContent])")
        self.assertEqual(card, [["line", "895: Widgets platform: Widget loading now retries once."],
                                ["line", "Agent tracker: Added a recap to the dashboard."], ["line", "Waiting on others: nothing."],
                                ["actions", "Refresh"]])
        self.assertEqual(self.one("#main > section.standup .row", "e.className"), "row standup")


def S(title, section="medium", state="waiting", **kw):
    """A session row with this title (the key follows from it)."""
    return fx.srow("cc-" + re.sub(r"\W+", "-", title).strip("-"), section, state, title=title, **kw)


def P(title, number=12, group="awaiting", **kw):
    return fx.prow(number, group, title=title, **kw)


@NEED_CHROME
class DrawnVariants(BrowserCase):
    """The page in the states a real tracker rarely shows at once, one snapshot per test."""

    def state_texts(self, *rows):
        self.load(fx.snapshot(rows))
        got = self.rows()
        return [got[r["title"]]["top"][-1][2] for r in rows]

    def test_durations_are_whole_minutes_hours_or_days_rounded_down(self):
        """Rules: R-DSH-46, R-DSH-45"""
        cases = {0: "0m", 59: "0m", 60: "1m", 3599: "59m", 3600: "1h 0m", 4680: "1h 18m", 86399: "23h 59m", 86400: "1d 0h",
                 183000: "2d 2h", 1772532000: "20515d 10h"}
        rows = [S("w%d" % s, business_wait_seconds=float(s), wall_wait_seconds=None) for s in cases]
        self.assertEqual(self.state_texts(*rows), ["waiting · turn-ended · %s business" % t for t in cases.values()])
        self.assertEqual([duration(s) for s in cases], list(cases.values()))
        self.assertEqual(duration(None), "")

    def test_the_state_text_adds_the_kind_and_the_wait_only_when_they_are_there(self):
        """Rules: R-DSH-45"""
        rows = [S("a", business_wait_seconds=3600.0, wall_wait_seconds=4680.0),
                S("b", business_wait_seconds=3600.0, wall_wait_seconds=None),
                S("c", business_wait_seconds=None, wall_wait_seconds=4680.0),
                S("d", kind=None, business_wait_seconds=0.0, wall_wait_seconds=0.0),
                S("e", "high", state="running", kind="background", business_wait_seconds=3600.0, wall_wait_seconds=4680.0),
                S("f", "medium", state="gone", kind=None), S("g", "high", state="running", kind=None),
                S("h", "high", state="running", kind="")]
        self.assertEqual(self.state_texts(*rows), ["waiting · turn-ended · 1h 0m business (1h 18m wall)",
                                                   "waiting · turn-ended · 1h 0m business", "waiting · turn-ended",
                                                   "waiting · 0m business (0m wall)", "running · background", "gone", "running",
                                                   "running"])  # an empty kind adds nothing, like null
        got = self.rows()
        self.assertEqual([got[t]["top"][-1][1] for t in "abcdefgh"], ["state wait"] * 4 + ["state"] * 4)

    def test_a_needs_text_is_cut_to_299_characters_and_an_ellipsis_above_300(self):
        """Rules: R-DSH-49"""
        rows = [S("n299", needs="x" * 299), S("n300", needs="y" * 300), S("n301", needs="z" * 301),
                S("n900", needs="é" * 900), S("none", needs=""),
                S("run", "high", state="running", kind=None, needs="not shown"),
                S("tag", needs="<b>bold</b> & more")]
        self.load(fx.snapshot(rows))
        got = self.rows()
        self.assertEqual(got["n299"]["texts"][1], "Needs: " + "x" * 299)
        self.assertEqual(got["n300"]["texts"][1], "Needs: " + "y" * 300)
        self.assertEqual(got["n301"]["texts"][1], "Needs: " + "z" * 299 + "…")
        self.assertEqual(got["n900"]["texts"][1], "Needs: " + "é" * 299 + "…")
        self.assertEqual(got["tag"]["texts"][1], "Needs: <b>bold</b> & more")
        for t in ("none", "run"):
            self.assertNotIn("line needs", [k[1] for k in got[t]["kids"]], t)
        self.assertEqual(self.js("document.querySelector('.needs strong').textContent"), "Needs: ")

    def test_the_prompt_the_summary_and_the_flag_line_appear_only_when_there_is_text(self):
        """Rules: R-DSH-47, R-DSH-48, R-DSH-50"""
        rows = [S("plain"), S("full", summary="Sum.", prompt="Line one\nLine two", orphan_reason="why")]
        self.load(fx.snapshot(rows))
        got = self.rows()
        self.assertEqual([k[1] for k in got["plain"]["kids"]], ["top", "line dim", "actions"])
        self.assertEqual([k[1] for k in got["full"]["kids"]], ["top", "line dim", "line", "", "line dim", "actions"])
        self.assertEqual(got["full"]["texts"][1:3], ["Flagged: why", "Sum."])
        self.assertEqual(got["full"]["details"], ["Original prompt", "Line one\nLine two"])
        self.assertEqual(self.one("details pre", "getComputedStyle(e).whiteSpace"), "pre-wrap")
        self.assertEqual(self.one("details", "e.open"), False)

    def test_empty_sections_say_nothing_here_and_done_and_the_two_cards_appear_only_when_they_have_something(self):
        """Rules: R-DSH-35, R-DSH-36"""
        self.load(fx.snapshot([]))
        self.assertEqual(self.sections(), [["high", "High (0)"], ["medium", "Medium (0)"], ["low", "Low (0)"],
                                           ["cleanup", "Needs cleanup approval (0)"], ["parked", "Parked (0)"]])
        self.assertEqual(self.q("#main > section .empty", "e.className + ':' + e.textContent"), ["empty:Nothing here."] * 5)
        self.load(fx.snapshot([S("d1", "done", state="ended")], briefing=fx.briefing_view(), standup=None))
        self.assertEqual([s[0] for s in self.sections()], ["high", "medium", "low", "cleanup", "parked", "briefing", "done"])
        self.load(fx.snapshot([S("d1", "done", state="ended")], standup=fx.standup_view()))
        self.assertEqual([s[0] for s in self.sections()], ["high", "medium", "low", "cleanup", "parked", "standup", "done"])
        self.assertEqual(self.sections()[-1], ["done", "Done (1)"])

    def test_a_json_answer_with_an_error_status_is_drawn_as_a_snapshot_and_fails_to_draw(self):
        """Rules: R-DSH-100, R-DSH-102"""
        self.load({"error": "snapshot failed: bad month"}, ready="document.getElementById('meta').textContent.indexOf('page error') >= 0", status=500)
        self.assertEqual(self.one("#meta"), "updated Invalid Date (page error)")
        self.assertRegex(self.one("#alerts .banner"), r"^The tracker is running, but this page failed to draw it: TypeError: .+\. Details are in the browser console\.$")
        self.assertNotIn("Cannot reach", self.one("#alerts"))

    def test_a_snapshot_that_fails_to_draw_leaves_the_steps_after_the_failing_one_as_they_were(self):
        """Rules: R-DSH-102"""
        snap = fx.full_snapshot()
        snap["waiting_count"], snap["banner"] = 0, snap["banner"][:1]
        self.assertTrue(snap["pr_health"]["enabled"])
        probe = """({row: document.querySelector('#main .row .title').textContent, tabs: document.getElementById('tabs').innerHTML,
          pr: document.querySelector('#prs .row .title').textContent, banner: document.querySelectorAll('#pr-banner .pr-banner').length,
          alerts: document.getElementById('alerts').textContent, title: document.title, meta: document.getElementById('meta').textContent})"""

        def after(poison):
            self.load(snap)
            old = self.js(probe)
            new = json.loads(json.dumps(snap))
            new["now"] += 60
            new["sessions"][0]["title"] = "Changed row"
            new["prs"][0]["title"] = "Changed PR"
            new["banner"] = fx.full_snapshot()["banner"]
            new["waiting_count"] = 7
            new["sessions"][-1]["tab_no"] = 9  # the header button's text depends on the tab numbers
            new.update(poison)
            self.stub.set_state(new)
            self.js("refresh()")
            self.b.wait("document.getElementById('meta').textContent.indexOf('page error') >= 0", timeout=10)
            got = self.js(probe)
            return {k: got[k] != old[k] for k in old}

        # `sessions` fails at the first step: nothing was replaced, but the failure shows and the meta line says so
        self.assertEqual(after({"sessions": None}), {"row": False, "tabs": False, "pr": False, "banner": False, "alerts": True, "title": False, "meta": True})
        # `prs` fails in the PR column, the third step: the rows were replaced, the PR banner and the title were not
        self.assertEqual(after({"prs": 5}), {"row": True, "tabs": True, "pr": False, "banner": False, "alerts": True, "title": False, "meta": True})
        # `health` fails at the tracker messages, after the PR banner: only the title is still the old one
        self.assertEqual(after({"health": None}), {"row": True, "tabs": True, "pr": True, "banner": True, "alerts": True, "title": False, "meta": True})

    def test_the_key_in_a_posted_path_is_percent_encoded(self):
        """Rules: R-DSH-53, R-DSH-74, R-DSH-104"""
        odd = "cc-a b/c?d#e%f"
        self.load(fx.snapshot([fx.srow(odd, "medium", title="Odd key")], banner=[fx.bentry("approved", 7)]))
        self.button("Park")
        self.assertEqual(self.wait_posts(1)["path"], "/api/session/cc-a%20b%2Fc%3Fd%23e%25f/park")
        self.stub.posts.clear()
        self.click("#pr-banner button")
        self.assertEqual(self.wait_posts(1)["path"], "/api/pr/%s/dismiss" % quote(fx.bentry("approved", 7)["key"], safe=""))

    def test_the_tab_badge_and_the_page_have_no_keyboard_way_to_act_except_enter_in_the_prod_ref_input(self):
        """Rules: R-DSH-42, R-DSH-86"""
        self.load(fx.full_snapshot())
        self.assertEqual(self.js("[...document.querySelectorAll('.badge.tab')].every(b => b.tagName === 'SPAN' && !b.hasAttribute('tabindex') && !b.hasAttribute('role'))"), True)
        self.assertEqual(self.js("document.compatMode"), "CSS1Compat")  # R-DSH-01: standards mode

    def test_rows_stay_in_the_order_the_snapshot_lists_them_within_their_section(self):
        """Rules: R-DSH-37"""
        rows = [S("zed", "low"), S("alpha", "low"), S("mid", "low"), S("top", "high"), S("p2", "parked"), S("p1", "parked")]
        self.load(fx.snapshot(rows))
        self.assertEqual(self.q("#main > section.low .top .title"), ["zed", "alpha", "mid"])
        self.assertEqual(self.q("#main > section.parked .top .title"), ["p2", "p1"])
        self.assertEqual(self.q("#main > section.high h2"), ["High (1)"])

    def test_the_divider_appears_once_per_section_before_the_first_row_that_is_not_waiting_after_a_waiting_one(self):
        """Rules: R-DSH-55"""
        def layout(rows):
            self.load(fx.snapshot(rows))
            return self.q("#main > section.medium > *", "e.tagName === 'H2' ? 'h2' : (e.className.split(' ')[0] === 'divider' ? 'divider' : e.querySelector('.title').textContent)")
        run = dict(state="running", kind=None, business_wait_seconds=None, wall_wait_seconds=None)
        self.assertEqual(layout([S("w1"), S("w2")]), ["h2", "w1", "w2"])
        self.assertEqual(layout([S("r1", **run), S("r2", **run)]), ["h2", "r1", "r2"])
        self.assertEqual(layout([S("r1", **run), S("w1")]), ["h2", "r1", "w1"])
        self.assertEqual(layout([S("w1"), S("r1", **run), S("r2", **run)]), ["h2", "w1", "divider", "r1", "r2"])
        self.assertEqual(layout([S("w1"), S("r1", **run), S("w2"), S("r2", **run)]), ["h2", "w1", "divider", "r1", "w2", "r2"])
        self.assertEqual(layout([S("w1"), S("e1", state="ended", kind=None)]), ["h2", "w1", "divider", "e1"])

    def test_row_text_is_never_read_as_markup(self):
        """Rules: R-DSH-56"""
        evil = '<img src=x onerror="document.title=\'pwned\'">'
        rows = [S(evil, summary=evil, needs=evil, prompt=evil, orphan_reason=evil, dir=evil, resume=evil, tab_no=1)]
        self.load(fx.snapshot(rows, prs=[P(evil)], banner=[fx.bentry("approved", title=evil)]))
        self.b.idle()
        self.assertEqual(self.js("document.querySelectorAll('img').length"), 0)
        self.assertEqual(self.js("document.title.includes('pwned')"), False)
        self.assertEqual(self.q("#main .title")[0], evil)
        self.assertEqual(self.one("#main .line:not(.dim):not(.needs)"), evil)
        self.assertEqual(self.one("#main .needs"), "Needs: " + evil)
        self.assertEqual(self.one("#main details pre"), evil)
        self.assertEqual(self.one("#main .line.dim code"), evil)
        self.assertEqual(self.one("#pr-banner .pr-title"), evil)

    def test_the_tracker_problem_banners_come_in_order_and_with_their_own_thresholds(self):
        """Rules: R-DSH-66, R-DSH-133, R-DSH-38, R-DSH-46"""
        digests = [{"month": "2026-01", "label": "January 2026", "command": "~/a/worklog-digest 2026-01"},
                   {"month": "2026-02", "label": "February 2026", "command": "~/a/worklog-digest 2026-02"}]

        def alerts(**kw):
            self.load(fx.snapshot([], **kw))
            return self.q("#alerts > *", "e.className + '|' + e.textContent")
        self.assertEqual(alerts(), [])
        self.assertEqual(alerts(last_poll=NOW - 30), [])
        self.assertEqual(alerts(last_poll=NOW - 31), ["banner|Tracker is not polling (last poll 0m ago)."])
        self.assertEqual(alerts(last_poll=NOW - 3 * 3600 - 20 * 60), ["banner|Tracker is not polling (last poll 3h 20m ago)."])
        self.assertEqual(alerts(last_poll=0), ["banner|Tracker is not polling (last poll %s ago)." % duration(NOW)])
        self.assertEqual(alerts(oc_reachable=False, oc_error="exit 1: boom"),
                         ["banner|OpenCode service unreachable: exit 1: boom. OpenCode state is frozen."])
        self.assertEqual(alerts(oc_reachable=False, oc_error=""),
                         ["banner|OpenCode service unreachable: unknown. OpenCode state is frozen."])
        self.assertEqual(alerts(oc_reachable=None), [])  # R-DSH-133: null (the setting is off) shows nothing
        self.assertEqual(alerts(last_poll=NOW - 90, oc_reachable=False, oc_error="x", digest=digests),
                         ["banner|Tracker is not polling (last poll 1m ago).",
                          "banner|OpenCode service unreachable: x. OpenCode state is frozen.",
                          "banner|Monthly digest due for January 2026. Run: ~/a/worklog-digest 2026-01",
                          "banner|Monthly digest due for February 2026. Run: ~/a/worklog-digest 2026-02"])

    def test_the_document_title_has_the_bell_and_the_waiting_count_in_front_of_agents(self):
        """Rules: R-DSH-39"""
        entry = [fx.bentry("approved")]

        def title(**kw):
            self.load(fx.snapshot([], **kw))
            return self.js("document.title")
        self.assertEqual(title(), "Agents")
        self.assertEqual(title(waiting_count=3), "(3) Agents")
        self.assertEqual(title(banner=entry), "\U0001F514 Agents")
        self.assertEqual(title(banner=entry, waiting_count=3), "\U0001F514 (3) Agents")
        self.assertEqual(title(waiting_count=0), "Agents")

    def test_renumber_tabs_shows_only_when_the_numbers_have_gaps_repeats_or_start_above_one(self):
        """Rules: R-DSH-60"""
        def shown(*numbers):
            rows = [S("t%d" % i, tab_no=n) for i, n in enumerate(numbers)] + [S("untabbed", tab_no=None)]
            self.load(fx.snapshot(rows))
            return self.q("#tabs > *", "e.textContent + '|' + e.title")
        self.assertEqual(shown(), [])
        self.assertEqual(shown(1), [])
        self.assertEqual(shown(1, 2, 3), [])
        self.assertEqual(shown(3, 1, 2), [])
        self.assertEqual(shown(1, 3), ["Renumber tabs|Renumber the Terminal tabs 1, 3 to 1–2, keeping their order"])
        self.assertEqual(shown(2), ["Renumber tabs|Renumber the Terminal tabs 2 to 1–1, keeping their order"])
        self.assertEqual(shown(8, 1, 2, 6, 4), ["Renumber tabs|Renumber the Terminal tabs 1, 2, 4, 6, 8 to 1–5, keeping their order"])
        self.assertEqual(shown(1, 1), ["Renumber tabs|Renumber the Terminal tabs 1, 1 to 1–2, keeping their order"])
        self.assertEqual(shown(10, 9), ["Renumber tabs|Renumber the Terminal tabs 9, 10 to 1–2, keeping their order"])

    # -- pull requests and their banner
    def pr_rows(self, *prs, **kw):
        self.load(fx.snapshot([], prs, **kw))
        return self.rows()

    def test_the_pr_column_is_drawn_only_when_the_watcher_is_on_and_says_so_when_it_has_no_pr(self):
        """Rules: R-DSH-76"""
        self.load(fx.snapshot([], [P("Hidden")], pr_enabled=False, cards=[fx.card()]))
        self.assertEqual(self.q("#prs > *", "e.className"), ["release"])  # the cards do not depend on the watcher
        self.load(fx.snapshot([], [], pr_enabled=True))
        self.assertEqual(self.q("#prs > *", "e.className + ':' + e.textContent"), ["empty:No open PRs"])
        self.load(fx.snapshot([], [], pr_enabled=False))
        self.assertEqual(self.q("#prs > *"), [])
        self.load(fx.snapshot([], [P("One", 1, "draft"), P("Two", 2, "approved"), P("Three", 3, "draft"), P("Four", 4, "approved")]))
        self.assertEqual(self.sections_of_prs(), [["g-approved", "Approved (2)", ["Two", "Four"]], ["g-draft", "Draft (2)", ["One", "Three"]]])
        self.load(fx.snapshot([], [P("c", 1, "changes"), P("a", 2, "awaiting"), P("f", 3, "ci_failed")]))
        self.assertEqual([s[1] for s in self.sections_of_prs()], ["Changes requested (1)", "CI failed (1)", "Awaiting review (1)"])

    def sections_of_prs(self):
        return self.js("[...document.querySelectorAll('#prs > section')].map(s => [s.className, s.querySelector('h2').textContent, [...s.querySelectorAll('.title')].map(t => t.textContent)])")

    def test_a_pr_row_gets_ci_approved_only_for_a_non_draft_approved_pr_whose_ci_failed_and_alerting_when_it_alerts(self):
        """Rules: R-DSH-77"""
        prs = [P("plain", 1, "ci_failed"), P("approved", 2, "ci_failed", review="approved"),
               P("draft approved", 3, "ci_failed", review="approved", draft=True),
               P("alerting", 4, "approved", alerting=True), P("quiet", 5, "approved"),
               P("changes failed", 6, "ci_failed", review="changes", alerting=True)]
        got = self.pr_rows(*prs)
        self.assertEqual({t: got[t]["cls"] for t in got}, {
            "plain": "row pr g-ci_failed", "approved": "row pr g-ci_failed ci-approved",
            "draft approved": "row pr g-ci_failed", "alerting": "row pr g-approved alerting", "quiet": "row pr g-approved",
            "changes failed": "row pr g-ci_failed alerting"})

    def test_the_badges_of_a_pr_row_are_the_review_when_it_differs_from_the_heading_then_waiting_on_ci_then_the_comment_count(self):
        """Rules: R-DSH-78, R-DSH-73"""
        prs = [P("a", 1, "approved"), P("b", 2, "ci_failed", review="approved"), P("c", 3, "ci_failed", review="changes"),
               P("d", 4, "ci_failed", review="pending"), P("e", 5, "awaiting"), P("f", 6, "draft"),
               P("g", 7, "ci_failed", draft=True, review="pending"), P("h", 8, "changes"),
               P("i", 9, "awaiting", review="strange"), P("j", 10, "approved", ci_wait=True, new_comments=1),
               P("k", 11, "awaiting", new_comments=3), P("l", 12, "awaiting", new_comments=20, new_comments_capped=True),
               P("m", 13, "awaiting", new_comments=1, new_comments_capped=True), P("n", 14, "awaiting", new_comments=0),
               P("o", 15, "ci_failed", review="approved", ci_wait=True, new_comments=2)]
        got = self.pr_rows(*prs)
        badges = {t: [x[2] for x in got[t]["top"] if x[1] == "badge"] for t in got}
        self.assertEqual(badges, {
            "a": [], "b": ["Approved"], "c": ["Changes requested"], "d": ["Awaiting review"], "e": [], "f": [], "g": ["Draft"],
            "h": [], "i": ["strange"], "j": ["Waiting on CI", "1 new comment"], "k": ["3 new comments"],
            "l": ["20+ new comments"], "m": ["1+ new comments"], "n": [],
            "o": ["Approved", "Waiting on CI", "2 new comments"]})
        self.assertEqual([comment_count(*a) for a in ((1,), (2,), (20, True), (1, True), (0,))],
                         ["1 new comment", "2 new comments", "20+ new comments", "1+ new comments", "0 new comments"])

    def test_the_closing_line_says_just_now_below_a_minute_and_ago_otherwise_and_marks_failed_ci(self):
        """Rules: R-DSH-79"""
        ages = {"s30": 30, "s59": 59, "s60": 60, "future": -500, "h2": 7200, "d1": 100000, "m1": 119}
        prs = [P(name, i + 1, "awaiting", updated=NOW - age) for i, (name, age) in enumerate(ages.items())]
        prs += [P("failed", 20, "ci_failed", updated=NOW - 3600), P("pending", 21, "awaiting", ci="pending", updated=NOW - 3600)]
        got = self.pr_rows(*prs)
        last = {t: got[t]["texts"][-1] for t in got}
        self.assertEqual(last, {"s30": "CI passed · updated just now", "s59": "CI passed · updated just now",
                                "s60": "CI passed · updated 1m ago", "future": "CI passed · updated just now",
                                "h2": "CI passed · updated 2h 0m ago", "d1": "CI passed · updated 1d 3h ago",
                                "m1": "CI passed · updated 1m ago", "failed": "CI failed · updated 1h 0m ago",
                                "pending": "CI pending · updated 1h 0m ago"})
        self.assertEqual(self.q(".row.pr .line.dim > span", "e.className"), ["ci-failed"] + [""] * 8)  # the failed PR's group comes first
        self.assertEqual(self.q(".row.pr .line.dim", "e.className"), ["line dim"] * 9)

    def test_banner_labels_cover_every_kind_the_count_and_an_unknown_kind(self):
        """Rules: R-DSH-70, R-DSH-71, R-DSH-73"""
        entries = [fx.bentry("approved", 1), fx.bentry("changes", 2), fx.bentry("ci_failed", 3), fx.bentry("comments", 4, count=1),
                   fx.bentry("comments", 5, count=3), fx.bentry("comments", 6, count=20, capped=True),
                   fx.bentry("comments", 7, count=1, capped=True), fx.bentry("comments", 8, count="2"),
                   fx.bentry("weird", 9)]
        del entries[7]["count"]
        self.load(fx.snapshot([], banner=entries))
        labels = self.q("#pr-banner > .pr-banner > :first-child")
        self.assertEqual(labels, ["✅ Approved", "✋ Changes requested", "❌ CI failed", "\U0001F4AC 1 new comment",
                                  "\U0001F4AC 3 new comments", "\U0001F4AC 20+ new comments", "\U0001F4AC 1+ new comments",
                                  "\U0001F4AC New comments", "weird"])
        self.assertEqual([ord(labels[i][0]) for i in (0, 1, 2, 3)], [0x2705, 0x270B, 0x274C, 0x1F4AC])

    def test_the_banner_durations_use_the_business_seconds_and_a_gh_failure_is_one_message(self):
        """Rules: R-DSH-70, R-DSH-46"""
        entries = [{"id": "gh-unavailable", "kind": "gh_unavailable", "message": "PR watcher: gh unavailable (exit 4: not logged in)"},
                   fx.bentry("approved", 1, business_seconds=0.0), fx.bentry("changes", 2, business_seconds=5400.0),
                   fx.bentry("ci_failed", 3, business_seconds=200000.0)]
        self.load(fx.snapshot([], banner=entries))
        got = self.js("[...document.querySelectorAll('#pr-banner > .pr-banner')].map(d => [...d.children].map(c => c.tagName.toLowerCase() + ':' + c.textContent))")
        self.assertEqual(got[0], ["span:PR watcher: gh unavailable (exit 4: not logged in)"])
        self.assertEqual([g[3] for g in got[1:]], ["span:0m business", "span:1h 30m business", "span:2d 7h business"])
        self.assertEqual([len(g) for g in got], [1, 5, 5, 5])

    def test_a_link_has_an_href_only_for_an_http_or_https_url(self):
        """Rules: R-DSH-72"""
        urls = {"http": "http://example.test/a", "https": "https://example.test/b", "js": "javascript:alert(1)",
                "ftp": "ftp://example.test/c", "empty": "", "upper": "HTTPS://example.test/d", "data": "data:text/html,x"}
        prs = [P(name, i + 1, "awaiting", url=url) for i, (name, url) in enumerate(urls.items())]
        self.load(fx.snapshot([], prs, banner=[fx.bentry("approved", 30, url="javascript:alert(2)"),
                                               fx.bentry("changes", 31, url="https://example.test/e")]))
        links = self.js("[...document.querySelectorAll('#prs .row.pr .top > a')].map(a => [a.getAttribute('href'), a.target, a.rel, a.textContent])")
        self.assertEqual([l[0] for l in links], ["http://example.test/a", "https://example.test/b", None, None, None, None, None])
        self.assertEqual([(l[1], l[2]) for l in links[:2]], [("_blank", "noopener")] * 2)
        self.assertEqual([(l[1], l[2]) for l in links[2:]], [("", "")] * 5)
        self.assertEqual([l[3] for l in links][:2], ["testorg/widgets#1", "testorg/widgets#2"])
        banner = self.js("[...document.querySelectorAll('#pr-banner a')].map(a => a.getAttribute('href'))")
        self.assertEqual(banner, [None, "https://example.test/e"])

    # -- the "not yet in prod" cards
    def card_body(self, **kw):
        """The children of the first card's row after `div.top`, as (class, text) pairs."""
        self.load(fx.snapshot([], cards=[fx.card(**kw)]))
        return self.js("[...document.querySelector('#prs > section.release .row').children].slice(1).map(c => [c.className, c.textContent])")

    def test_a_card_shows_the_first_matching_case_below_its_top_line(self):
        """Rules: R-DSH-88"""
        none = dict(tickets=[], maintenance=0)
        self.assertEqual(self.card_body(ref="", loaded=False, **none), [["empty", "Type the tag or commit prod runs, then Save."]])
        self.assertEqual(self.card_body(ref="", loaded=True, **none), [["empty", "Type the tag or commit prod runs, then Save."]])
        self.assertEqual(self.card_body(loaded=False, **none), [["empty", "Checking…"]])
        self.assertEqual(self.card_body(loaded=False, error="gh failed to run: boom", **none), [["line ci-failed", "gh failed to run: boom"]])
        self.assertEqual(self.card_body(error="repo x not found", **none),
                         [["line ci-failed", "repo x not found"], ["empty", "Up to date with main."]])
        self.assertEqual(self.card_body(ref="", error="oops", loaded=False, **none),
                         [["line ci-failed", "oops"], ["empty", "Type the tag or commit prod runs, then Save."]])
        self.assertEqual(self.card_body(branch="trunk", **none), [["empty", "Up to date with trunk."]])

    def test_a_card_counts_its_tickets_and_maintenance_commits_and_says_when_the_list_is_cut(self):
        """Rules: R-DSH-88, R-DSH-89"""
        one = [{"key": "ECHO-1", "title": "Only one", "note": "", "reverted": False}]
        self.assertEqual(self.card_body(tickets=one, maintenance=0), [["line dim", "1 ticket not yet in prod"],
                                                                      ["rn", "ECHO-1Only oneno note"]])
        self.assertEqual(self.card_body(tickets=[], maintenance=1), [["line dim", "0 tickets not yet in prod"],
                                                                     ["line dim", "+ 1 maintenance update"]])
        self.assertEqual(self.card_body(tickets=[], maintenance=3, truncated=True),
                         [["line dim", "0 tickets not yet in prod"], ["line dim", "+ 3 maintenance updates"],
                          ["line dim", "Showing the newest 250 commits; older ones in the range are not listed."]])
        self.assertEqual(self.card_body(tickets=one, maintenance=0, truncated=True)[-1],
                         ["line dim", "Showing the newest 250 commits; older ones in the range are not listed."])
        body = self.card_body(tickets=[{"key": "ECHO-2", "title": "Reverted one", "note": "Note text.", "reverted": True}], maintenance=0)
        self.assertEqual(body[1], ["rn", "ECHO-2Reverted one (includes a revert)Note text."])
        self.assertEqual(self.js("[...document.querySelector('.rn').children].map(c => c.className)"), ["rn-key", "", "rn-note"])

    def test_the_top_line_of_a_card_shows_set_and_copy_only_when_there_is_something_for_them(self):
        """Rules: R-DSH-85"""
        def top(**kw):
            self.load(fx.snapshot([], cards=[fx.card(**kw)]))
            return self.js("[...document.querySelector('#prs > section.release .top').children].map(c => c.tagName.toLowerCase() + ':' + c.textContent)")
        self.assertEqual(top(), ["span:prod at", "input:", "button:Save", "span:set Mon, Mar 2", "button:Copy"])
        self.assertEqual(top(set_at=None, copy=""), ["span:prod at", "input:", "button:Save"])
        self.assertEqual(top(set_at=0, copy="x"), ["span:prod at", "input:", "button:Save", "button:Copy"])
        self.assertEqual(top(set_at=NOW - 20 * 86400), ["span:prod at", "input:", "button:Save", "span:set Wed, Feb 11", "button:Copy"])
        self.assertEqual(self.one("#prs section.release h2"), "widgets: not yet in prod")
        self.assertEqual(self.js("[...document.querySelectorAll('#prs .row.pr')].length"), 0)
        self.assertEqual(self.js("document.querySelector('#prs input.ref').value"), "v1.2.3")

    # -- the briefing and the recap
    def briefing_card(self, **kw):
        self.load(fx.snapshot([], briefing=fx.briefing_view(**kw)))
        return self.js("[...document.querySelector('#main > section.briefing .row').children].map(c => [c.className, c.textContent])")

    def test_the_briefing_card_shows_the_run_the_error_or_the_empty_text_and_disables_refresh_while_running(self):
        """Rules: R-DSH-92"""
        refresh = ["actions", "Refresh"]
        self.assertEqual(self.briefing_card(lines=[], status="", written_at=None), [["empty", "No briefing yet."], refresh])
        self.assertEqual(self.briefing_card(lines=[], running=True, status="running"),
                         [["line dim", "Writing the briefing…"], refresh])
        self.assertEqual(self.js("document.querySelector('#main > section.briefing .actions button').disabled"), True)
        self.assertEqual(self.briefing_card(lines=[], error="claude exited 1", status="failed"),
                         [["line needs", "Briefing failed: claude exited 1"], refresh])
        self.assertEqual(self.briefing_card(lines=[], error="claude exited 1", status="retry"),
                         [["line needs", "Last attempt failed: claude exited 1"], refresh])
        self.assertEqual(self.briefing_card(lines=["- **A:** one"], error="late", status="ok"),
                         [["line needs", "Last attempt failed: late"], ["line", "A: one"], refresh])
        self.assertEqual(self.briefing_card(lines=["- **A:** one"], running=True, error="e", status="failed"),
                         [["line dim", "Writing the briefing…"], ["line needs", "Briefing failed: e"], ["line", "A: one"], refresh])
        self.assertEqual(self.briefing_card(lines=[], error="e", running=True), [["line dim", "Writing the briefing…"],
                                                                                   ["line needs", "Last attempt failed: e"], refresh])
        self.briefing_card()
        self.assertEqual(self.js("document.querySelector('#main > section.briefing .actions button').disabled"), False)

    def test_lines_are_drawn_with_a_bold_lead_when_they_start_with_a_dash_and_a_starred_name(self):
        """Rules: R-DSH-93"""
        lines = ["- **Widgets:** Merge it.", "- **895: Platform** Done", "- **A**text", "- **a*b** c", "- plain bullet",
                 "no dash", "- **Name**   spaced", "- **Name**", "-**x** y", "  - **x** y", "- **<i>x</i>** <b>y</b>", "-  **C** x", "- - twice"]
        self.briefing_card(lines=lines)
        got = self.js("[...document.querySelectorAll('#main > section.briefing .row > .line')].map(d => [d.textContent, [...d.children].map(c => c.tagName.toLowerCase() + ':' + c.textContent)])")
        self.assertEqual(got, [["Widgets: Merge it.", ["b:Widgets:"]], ["895: Platform Done", ["b:895: Platform"]],
                               ["A text", ["b:A"]], ["**a*b** c", []], ["plain bullet", []], ["no dash", []],
                               ["Name spaced", ["b:Name"]], ["Name ", ["b:Name"]], ["-**x** y", []], ["  - **x** y", []],
                               ["<i>x</i> <b>y</b>", ["b:<i>x</i>"]], [" **C** x", []], ["- twice", []]])

    def test_the_briefing_heading_says_written_or_refreshed_and_drops_the_day_for_today(self):
        """Rules: R-DSH-90, R-DSH-91"""
        def when(**kw):
            self.load(fx.snapshot([], briefing=fx.briefing_view(**kw)))
            text = self.one("#main > section.briefing h2", "e.textContent + '|' + (e.querySelector('.when') ? e.querySelector('.when').className : '')")
            return text.replace("\u202f", " ")  # newer browsers put a narrow no-break space before AM and PM
        self.assertEqual(when(written_at=None, refreshed_at=None), "Pick up here|")
        # the page's own "today" is the fixtures' day (BrowserCase fakes the date): the same day shows the clock alone
        self.assertEqual(when(written_at=NOW - 3600), "Pick up here · written 09:00 AM|when")
        self.assertEqual(when(written_at=NOW - 3600, refreshed_at=NOW), "Pick up here · refreshed 10:00 AM|when")
        self.assertEqual(when(written_at=NOW, refreshed_at=NOW), "Pick up here · written 10:00 AM|when")
        self.assertEqual(when(written_at=None, refreshed_at=NOW - 60), "Pick up here · refreshed 09:59 AM|when")
        # another day shows the day too
        self.assertEqual(when(written_at=NOW - 86400), "Pick up here · written Mon, Mar 2 10:00 AM|when")
        self.assertEqual(when(written_at=NOW - 3600 - 10 * 86400), "Pick up here · written Sat, Feb 21 09:00 AM|when")
        self.assertEqual(when(written_at=NOW - 3600, refreshed_at=NOW - 86400), "Pick up here · written 09:00 AM|when")

    def recap_card(self, **kw):
        self.load(fx.snapshot([], standup=fx.standup_view(**kw)))
        return self.js("[...document.querySelector('#main > section.standup .row').children].map(c => [c.className, c.textContent])")

    def test_the_recap_card_shows_the_run_the_errors_the_lines_or_when_the_next_recap_comes(self):
        """Rules: R-DSH-96"""
        refresh = ["actions", "Refresh"]
        self.assertEqual(self.recap_card(lines=[]), [["empty", "Nothing logged since the last standup."], refresh])
        self.assertEqual(self.recap_card(fresh=False, lines=[]), [["empty", "Next recap at 10:45."], refresh])
        self.assertEqual(self.recap_card(fresh=False, lines=["- **x** y"], recap_time="11:30"), [["empty", "Next recap at 11:30."], refresh])
        self.assertEqual(self.recap_card(fresh=False, business_day=False, lines=[]),
                         [["empty", "No recap today (not a business day)."], refresh])
        self.assertEqual(self.recap_card(fresh=False, running=True, lines=[]), [["line dim", "Writing the recap…"], refresh])
        self.assertEqual(self.js("document.querySelector('#main > section.standup .actions button').disabled"), True)
        self.assertEqual(self.recap_card(fresh=False, error="claude exited 1", status="failed", lines=[]),
                         [["line needs", "Recap failed: claude exited 1"], ["empty", "Next recap at 10:45."], refresh])
        self.assertEqual(self.recap_card(error="bad", status="retry"),
                         [["line needs", "Last attempt failed: bad"],
                          ["line", "895: Widgets platform: Widget loading now retries once."],
                          ["line", "Agent tracker: Added a recap to the dashboard."], ["line", "Waiting on others: nothing."], refresh])
        self.assertEqual(self.recap_card(jira_error="acli exit 1", lines=["- **E:** one"]),
                         [["line dim", "Epic grouping incomplete: acli exit 1"], ["line", "E: one"], refresh])
        self.assertEqual(self.recap_card(jira_error="acli exit 1", lines=[]),
                         [["line dim", "Epic grouping incomplete: acli exit 1"], ["empty", "Nothing logged since the last standup."], refresh])
        self.assertEqual(self.recap_card(fresh=False, jira_error="not shown", lines=[], business_day=True),
                         [["empty", "Next recap at 10:45."], refresh])
        self.assertEqual(self.recap_card(running=True, lines=["- **E:** one"]),
                         [["line dim", "Writing the recap…"], ["line", "E: one"], refresh])

    def test_the_recap_heading_names_the_window_and_the_time_only_when_it_is_fresh_and_has_both_times(self):
        """Rules: R-DSH-95"""
        def head(**kw):
            self.load(fx.snapshot([], standup=fx.standup_view(**kw)))
            return self.one("#main > section.standup h2")
        self.assertEqual(head(), "Since last standup · since Mon, Mar 2 10:00 AM · written 09:15 AM")
        self.assertEqual(head(refreshed=True), "Since last standup · since Mon, Mar 2 10:00 AM · refreshed 09:15 AM")
        self.assertEqual(head(fresh=False), "Since last standup")
        self.assertEqual(head(covers_from=None), "Since last standup")
        self.assertEqual(head(ok_at=None), "Since last standup")
        self.assertEqual(head(covers_from=NOW + 3600, ok_at=NOW), "Since last standup · since Tue, Mar 3 11:00 AM · written 10:00 AM")


def header(post, name):
    return {k.lower(): v for k, v in post["headers"].items()}.get(name.lower())


@NEED_CHROME
class Clicks(BrowserCase):
    """Every button of the page against a stand-in that records what it receives."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snap = fx.full_snapshot()

    def setUp(self):
        self.load(self.snap)

    def fresh_start(self):
        """Count of snapshot requests so far, taken when the page is young enough that its 5 s tick cannot have fired:
        a page older than 1.5 s is loaded again first. Whatever a test did to the old page is lost, so call this first."""
        for _ in range(6):
            if time.monotonic() - self.stub.state_requests[0]["time"] < 1.5:
                return len(self.stub.state_requests)
            self.load(self.snap)
        raise AssertionError("the page was never young when the test was ready to click")

    def fetched_by_the_click(self, n_before):
        """The page asked for the snapshot again because of the click: a request after the n_before-th arrives before
        the tick could have (the tick is 5 s after the page's first request; 4.5 s leaves margin for the clock of the
        two threads)."""
        end = self.stub.state_requests[0]["time"] + 4.5
        while len(self.stub.state_requests) <= n_before:
            if time.monotonic() > end:
                raise AssertionError("no snapshot request after the click, before the 5 s tick could have fired")
            time.sleep(0.02)
        self.assertLess(self.stub.state_requests[n_before]["time"], end)

    def sent(self, path, body, action):
        n = self.fresh_start()
        action()
        post_ = self.wait_posts(1)
        self.assertEqual((post_["path"], json.loads(post_["body"])), (path, body))
        self.assertEqual(header(post_, "X-Agent-Tracker"), "1")
        self.assertEqual(header(post_, "Content-Type"), "application/json")
        self.fetched_by_the_click(n)
        self.assertEqual(self.stub.post_count(), 1)

    def test_each_row_button_posts_its_action_with_the_headers_and_an_empty_object_and_then_refetches(self):
        """Rules: R-DSH-53"""
        cases = [("Fix the widget loader", "Park", "cc-hw", "park"), ("Investigate the flaky test", "Unpark", "cc-pk", "unpark"),
                 ("Tidy the README", "Done", "cc-lw", "done"), ("Spike a caching layer", "Mark done", "cc-cl", "done"),
                 ("Spike a caching layer", "Keep", "cc-cl", "keep"), ("Spike a caching layer", "Delete", "cc-cl", "delete")]
        for title, label, key, action in cases:
            self.load(self.snap)
            self.sent("/api/session/%s/%s" % (key, action), {},
                      lambda: self.js("[...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === %s)"
                                      ".querySelector('.actions').querySelectorAll('button')[%d].click()" % (json.dumps(title), 
                                      [b[0] for b in self.rows()[title]["actions"]].index(label))))

    def test_changing_the_priority_posts_it_and_gives_up_the_focus(self):
        """Rules: R-DSH-53, R-DSH-43"""
        self.sent("/api/session/cc-hw/priority", {"priority": "low"}, lambda: self.js(
            "(() => { const s = document.querySelector('select'); s.focus(); s.value = 'low'; s.dispatchEvent(new Event('change')); })()"))
        self.assertEqual(self.js("document.activeElement.tagName"), "BODY")
        self.load(self.snap)
        self.sent("/api/session/cc-pk/priority", {"priority": "high"}, lambda: self.js(
            "(() => { const r = [...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === 'Investigate the flaky test');"
            " const s = r.querySelector('select'); s.value = 'high'; s.dispatchEvent(new Event('change')); })()"))

    def test_a_refusal_shows_the_error_text_or_the_status_number_in_an_alert(self):
        """Rules: R-DSH-53"""
        self.stub.post_status, self.stub.post_body = 409, {"error": "only sessions flagged for cleanup can be deleted"}
        self.button("Park")
        self.wait_posts(1)
        self.b.wait("window.__alerts.length === 1")
        self.assertEqual(self.js("window.__alerts"), ["Action failed: only sessions flagged for cleanup can be deleted"])
        self.stub.post_status, self.stub.post_body = 404, {"detail": "nothing"}
        self.button("Park")
        self.b.wait("window.__alerts.length === 2")
        self.assertEqual(self.js("window.__alerts[1]"), "Action failed: 404")
        self.stub.post_status, self.stub.post_raw = 500, b"not json at all"
        self.button("Park")
        self.b.wait("window.__alerts.length === 3")
        self.assertEqual(self.js("window.__alerts[2]"), "Action failed: 500")
        self.assertEqual(self.js("window.__alerts.length"), 3)
        n = self.fresh_start()  # a young page (a new one if this was too old)
        self.stub.post_status, self.stub.post_body, self.stub.post_raw = 200, {"ok": True}, None  # now the tracker says yes
        self.stub.posts.clear()
        shown = self.js("window.__alerts.length")
        self.button("Park")
        self.wait_posts(1)
        self.fetched_by_the_click(n)  # the page goes on to refetch only after it has looked at the answer
        self.assertEqual(self.js("window.__alerts.length"), shown)  # a success shows nothing

    def test_a_click_on_the_tab_badge_asks_for_a_number_and_sends_a_good_one(self):
        """Rules: R-DSH-54"""
        self.sent("/api/session/cc-hw/tab", {"tab_no": 5},
                  lambda: (self.js("window.__answer = ' 5 '"), self.click(".badge.tab")))  # set after sent() may have reloaded the page
        self.assertEqual(self.js("window.__prompts"), [["New number for tab 1 (a tab that already has it swaps with this one):", "1"]])
        self.assertEqual(self.js("window.__alerts"), [])
        self.load(self.snap)
        self.js("window.__answer = '12'")
        self.click(".badge.tab", 3)  # the fourth badge is the one of the session numbered 6
        self.assertEqual(self.wait_posts(1)["path"], "/api/session/cc-mb/tab")
        self.assertEqual(self.js("window.__prompts[0]"), ["New number for tab 6 (a tab that already has it swaps with this one):", "6"])

    def test_a_cancelled_blank_or_unchanged_answer_sends_nothing_and_a_bad_one_alerts(self):
        """Rules: R-DSH-54"""
        for answer in ("null", "''", "'   '", "'1'", "' 1 '"):
            self.js("window.__answer = %s" % answer)
            self.click(".badge.tab")
        for answer in ("'0'", "'-3'", "'2.5'", "'abc'", "'1e1x'", "'-0'"):
            self.js("window.__answer = %s" % answer)
            self.click(".badge.tab")
        self.assertEqual(self.stub.post_count(), 0)  # (a later send would arrive after the ones below)
        self.assertEqual(self.js("window.__alerts"), ["The tab number must be a whole number of 1 or more."] * 6)
        self.assertEqual(len(self.js("window.__prompts")), 11)
        # the answer goes through Number(): any spelling of a whole number of 1 or more counts; only the text `1` is "unchanged"
        sent = []
        for answer, number in (("1e1", 10), ("0x10", 16), ("3.0", 3), ("+5", 5), ("01", 1)):
            self.js("window.__answer = %s" % json.dumps(answer))
            self.click(".badge.tab")
            self.wait_posts(len(sent) + 1)
            sent.append(json.loads(self.stub.posts[len(sent)]["body"]))
            self.assertEqual(sent[-1], {"tab_no": number}, answer)
        self.assertEqual(self.stub.post_count(), 5)  # none of the refused answers sent anything

    def test_renumber_tabs_posts_to_compact_and_stays_disabled_until_the_answer_and_a_failure_alerts(self):
        """Rules: R-DSH-61"""
        n = self.fresh_start()
        self.stub.post_delay = 0.6
        self.button("Renumber tabs")
        post_ = self.wait_posts(1)
        self.assertEqual((post_["path"], post_["body"]), ("/api/tabs/compact", "{}"))
        self.assertEqual((header(post_, "X-Agent-Tracker"), header(post_, "Content-Type")), ("1", "application/json"))
        self.assertEqual(self.one("#tabs button", "e.disabled"), True)
        self.fetched_by_the_click(n)
        self.assertEqual(self.js("window.__alerts"), [])
        self.stub.post_delay = 0.0
        self.load(self.snap)
        self.stub.post_status, self.stub.post_body = 409, {"error": "busy now"}
        self.button("Renumber tabs")
        self.b.wait("window.__alerts.length === 1")
        self.assertEqual(self.js("window.__alerts"), ["Renumber failed: busy now"])
        self.b.wait("document.querySelector('#tabs button').disabled === false")

    def test_dismiss_posts_the_dimension_of_its_entry_and_a_failure_alerts(self):
        """Rules: R-DSH-74"""
        want = [("pr-testorg-widgets-101", "review"), ("pr-testorg-widgets-102", "review"), ("pr-testorg-widgets-106", "comments"),
                ("pr-testorg-gadgets-103", "ci")]
        for i, (key, dim) in enumerate(want):
            self.load(self.snap)
            self.sent("/api/pr/%s/dismiss" % key, {"dimension": dim}, lambda i=i: self.click("#pr-banner button", i))
        self.load(self.snap)
        self.stub.post_status, self.stub.post_body = 404, {"error": "no such PR"}
        self.click("#pr-banner button")
        self.b.wait("window.__alerts.length === 1")
        self.assertEqual(self.js("window.__alerts"), ["Dismiss failed: no such PR"])

    def test_save_posts_the_trimmed_ref_for_its_repository_from_the_button_or_the_enter_key(self):
        """Rules: R-DSH-86"""
        n = self.fresh_start()
        self.stub.post_delay = 0.5
        self.js("(() => { const i = document.querySelector('input.ref'); i.focus(); i.value = '  v2.0.1  '; })()")
        self.button("Save")
        post_ = self.wait_posts(1)
        self.assertEqual((post_["path"], json.loads(post_["body"])), ("/api/release-notes/prod", {"repo": "testorg/widgets", "ref": "v2.0.1"}))
        self.assertEqual((header(post_, "X-Agent-Tracker"), header(post_, "Content-Type")), ("1", "application/json"))
        self.assertEqual(self.js("[...document.querySelectorAll('button')].find(b => b.textContent === 'Save').disabled"), True)
        self.b.wait("[...document.querySelectorAll('button')].find(b => b.textContent === 'Save').disabled === false")
        self.assertEqual(self.js("document.activeElement.tagName"), "BODY")  # focus given up so redraws resume
        self.fetched_by_the_click(n)
        self.stub.post_delay = 0.0
        self.js("(() => { const i = document.querySelectorAll('input.ref')[1]; i.focus(); i.value = 'abc123'; i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
        second = self.wait_posts(2)[1]
        self.assertEqual(json.loads(second["body"]), {"repo": "testorg/gadgets", "ref": "abc123"})
        self.js("(() => { const i = document.querySelector('input.ref'); i.dispatchEvent(new KeyboardEvent('keydown', {key: 'a'})); })()")
        self.button("Refresh", 0)  # a later request: when it has arrived the key press has long been handled
        self.wait_posts(3)
        self.assertEqual([p["path"] for p in self.stub.posts], ["/api/release-notes/prod"] * 2 + ["/api/briefing/refresh"])

    def test_a_post_that_gets_no_answer_does_nothing_visible_and_its_button_stays_disabled(self):
        """Rules: R-DSH-53, R-DSH-61, R-DSH-74, R-DSH-86, R-DSH-94"""
        cases = [("Park", 0, None), ("Renumber tabs", 0, "#tabs button"), ("Save", 0, None), ("Refresh", 0, None), ("Dismiss", 0, None)]
        for label, nth, _ in cases:
            self.load(self.snap)
            n = self.fresh_start()
            self.stub.post_drop = True
            self.js("window.__lost = 0; window.addEventListener('unhandledrejection', e => { window.__lost++; e.preventDefault(); })")
            self.button(label, nth)
            self.wait_posts(1)
            self.b.wait("window.__lost >= 1")  # the page's request failed: that is all it learns
            self.assertEqual(self.js("window.__alerts"), [], label)
            self.assertEqual(len(self.stub.state_requests), n, label)  # no refetch
            if label in ("Renumber tabs", "Save", "Refresh"):
                self.assertTrue(self.js("[...document.querySelectorAll('button')].filter(b => b.textContent === %s)[0].disabled" % json.dumps(label)), label)

    def test_a_save_that_fails_alerts_and_enables_the_button_again(self):
        """Rules: R-DSH-86"""
        self.stub.post_status, self.stub.post_body = 400, {"error": "the ref may hold only letters, digits and . _ / -"}
        self.button("Save")
        self.b.wait("window.__alerts.length === 1")
        self.assertEqual(self.js("window.__alerts"), ["Could not save: the ref may hold only letters, digits and . _ / -"])
        self.assertEqual(self.js("[...document.querySelectorAll('button')].find(b => b.textContent === 'Save').disabled"), False)

    def test_refresh_posts_with_an_empty_object_and_stays_disabled_on_success_but_not_on_failure(self):
        """Rules: R-DSH-94, R-DSH-96"""
        for path, nth in (("/api/briefing/refresh", 0), ("/api/standup/refresh", 1)):
            self.load(self.snap)
            n = self.fresh_start()
            self.stub.post_status = 202
            self.button("Refresh", nth)
            post_ = self.wait_posts(1)
            self.assertEqual((post_["path"], post_["body"]), (path, "{}"))
            self.assertEqual((header(post_, "X-Agent-Tracker"), header(post_, "Content-Type")), ("1", "application/json"))
            self.fetched_by_the_click(n)
            self.assertEqual(self.js("[...document.querySelectorAll('button')].filter(b => b.textContent === 'Refresh')[%d].disabled" % nth), True)
            self.assertEqual(self.js("window.__alerts"), [])
        for path, nth in (("/api/briefing/refresh", 0), ("/api/standup/refresh", 1)):
            self.load(self.snap)
            self.stub.post_status, self.stub.post_body = 409, {"error": "a briefing is already being written"}
            self.button("Refresh", nth)
            self.b.wait("window.__alerts.length === 1")
            self.assertEqual(self.js("window.__alerts"), ["Refresh failed: a briefing is already being written"])
            self.b.wait("[...document.querySelectorAll('button')].filter(b => b.textContent === 'Refresh')[%d].disabled === false" % nth)

    def test_copy_puts_the_resume_command_or_the_card_text_on_the_clipboard_and_says_copied_for_a_moment(self):
        """Rules: R-DSH-51, R-DSH-87"""
        labels = self.js("""(async () => { const b = [...document.querySelectorAll('button')].filter(b => b.textContent === 'Copy')[0];
          b.click(); await new Promise(r => setTimeout(r, 0)); return [b.textContent, window.__clip]; })()""")
        self.assertEqual(labels, ["Copied", ["cd /work/widgets && claude --resume hw"]])  # read in the same task as the click
        self.b.wait("[...document.querySelectorAll('button')].filter(b => b.textContent === 'Copied').length === 0", timeout=8)
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row .line.dim button')].length"), 9)
        card = self.js("[...document.querySelectorAll('#prs section.release button')].filter(b => b.textContent === 'Copy').length")
        self.assertEqual(card, 1)
        seen = self.js("""(async () => { const q = () => [...document.querySelectorAll('#prs section.release button')];
          q().find(b => b.textContent === 'Copy').click(); await new Promise(r => setTimeout(r, 0));
          return [window.__clip[1], q().map(b => b.textContent)]; })()""")  # one task: the label lasts 1.2 s
        self.assertEqual(seen, ["widgets: not yet in prod (prod at v1.2.3)\nECHO-124  Gallery", ["Save", "Copied", "Save"]])


class Timed(BrowserCase):
    """Base of the classes that wait for the page's own five-second tick."""
    waits_real_time = True

    def wait_requests(self, n, timeout=12.0):
        end = time.monotonic() + timeout
        while len(self.stub.state_requests) < n:
            if time.monotonic() > end:
                raise AssertionError("expected %d snapshot requests, saw %d" % (n, len(self.stub.state_requests)))
            time.sleep(0.02)

    def after_tick(self, n):
        """Wait for the n-th snapshot request (the first is the load's) and for the page to have handled its answer."""
        self.wait_requests(n)
        self.b.settle_poll(n - 1)

    def load(self, snap, ready=None, status=200):
        super().load(snap, ready, status)
        self.b.count_polls()

    def changed(self, **extra):
        snap = json.loads(json.dumps(self.snap))
        snap["now"] += 60
        snap.update(extra)
        self.stub.set_state(snap)
        return snap

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snap = fx.full_snapshot()


@NEED_CHROME
class PollCadence(Timed):
    """How often the page asks, and that a failure is not chased."""

    def test_the_page_asks_at_once_and_then_every_five_seconds_without_the_cache(self):
        """Rules: R-DSH-31"""
        self.load(self.snap)
        self.wait_requests(3, timeout=16)
        times = [r["time"] for r in self.stub.state_requests[:3]]
        gaps = [times[1] - times[0], times[2] - times[1]]
        for gap in gaps:
            self.assertGreaterEqual(gap, 4.4)  # arrival times: the first request of a page that starts under load may be stamped late
            self.assertLessEqual(gap, 7.0)  # one late tick is timer jitter under load
        self.assertGreaterEqual(sum(gaps) / 2, 4.6)  # but two ticks both early is an interval that is not 5 s
        self.assertLessEqual(sum(gaps) / 2, 6.0)  # but two ticks both late is an interval that is not 5 s
        for req in self.stub.state_requests[:3]:
            self.assertEqual({k.lower(): v for k, v in req["headers"].items()}.get("cache-control"), "no-cache")

    def test_a_failed_request_is_not_repeated_before_the_next_tick(self):
        """Rules: R-DSH-31"""
        self.load(self.snap)
        self.stub.state = b"this is not json"
        t0 = time.monotonic()
        self.wait_requests(3, timeout=16)
        stamps = [r["time"] for r in self.stub.state_requests[1:3]]
        self.assertGreaterEqual(stamps[1] - stamps[0], 4.4)  # nothing in between, however the second one failed
        self.assertEqual(len(self.stub.state_requests), 3)
        self.assertGreater(time.monotonic() - t0, 4.0)


@NEED_CHROME
class Redraws(Timed):
    """A poll that brings nothing new leaves the page alone; one that does replaces it."""

    def test_an_unchanged_snapshot_keeps_the_elements_and_a_changed_one_replaces_them_keeping_an_open_prompt(self):
        """Rules: R-DSH-32, R-DSH-50"""
        self.load(self.snap)
        self.js("""(() => { for (const r of document.querySelectorAll('#main .row')) r.__mark = 1;
          document.querySelector('#main .row details').open = true; })()""")
        self.after_tick(2)
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row')].every(r => r.__mark === 1)"), True)
        self.assertEqual(self.js("document.querySelector('#main .row details').open"), True)
        title = self.js("document.querySelector('#main .row details').closest('.row').querySelector('.title').textContent")
        self.changed()
        self.after_tick(3)
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row')].some(r => r.__mark === 1)"), False)
        self.assertEqual(self.js("document.querySelector('#meta').textContent.indexOf('10:01') >= 0"), True)
        reopened = self.js("(() => { const r = [...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === %s);"
                           " return r.querySelector('details').open; })()" % json.dumps(title))
        self.assertEqual(reopened, True)
        # closing it forgets that: the next change draws it closed
        self.js("(() => { const r = [...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === %s);"
                " r.querySelector('details').open = false; })()" % json.dumps(title))
        self.changed(now=self.snap["now"] + 120)
        self.after_tick(4)
        closed = self.js("(() => { const r = [...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === %s);"
                         " return r.querySelector('details').open; })()" % json.dumps(title))
        self.assertEqual(closed, False)


@NEED_CHROME
class PausedWhileWorking(Timed):
    """A menu or a text field in use holds the redraw back, whatever the snapshot says."""

    def test_a_focused_menu_then_a_focused_field_pause_the_redraw_with_their_reason_while_the_clock_still_moves(self):
        """Rules: R-DSH-33"""
        self.load(self.snap)
        self.js("""(() => { for (const r of document.querySelectorAll('#main .row')) r.__mark = 1;
          document.querySelector('select').focus();
          const range = document.createRange(); range.selectNodeContents(document.querySelector('h1'));
          window.getSelection().removeAllRanges(); window.getSelection().addRange(range); })()""")
        self.assertEqual(self.js("document.activeElement.tagName"), "SELECT")
        title = self.js("document.title")
        self.changed(waiting_count=self.snap["waiting_count"] + 3)
        self.after_tick(2)
        self.assertEqual(self.js("document.title"), title)  # a paused poll draws nothing, the title included
        self.assertEqual(self.one("#paused"), "Updates paused: menu open. Click elsewhere to resume.")
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row')].every(r => r.__mark === 1)"), True)
        self.assertIn("10:01", self.one("#meta"))
        self.assertNotIn("page error", self.one("#meta"))
        self.js("document.activeElement.blur(); document.querySelector('input.ref').focus();")
        self.changed(now=self.snap["now"] + 120)
        self.after_tick(3)
        self.assertEqual(self.one("#paused"), "Updates paused: typing. Click elsewhere to resume.")
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row')].every(r => r.__mark === 1)"), True)
        self.assertIn("10:02", self.one("#meta"))


@NEED_CHROME
class PausedForASelection(Timed):

    def test_selected_text_pauses_the_redraw_and_the_first_free_poll_clears_the_notice_and_draws(self):
        """Rules: R-DSH-33"""
        self.load(self.snap)
        self.js("""(() => { for (const r of document.querySelectorAll('#main .row')) r.__mark = 1;
          const range = document.createRange(); range.selectNodeContents(document.querySelector('h1'));
          window.getSelection().removeAllRanges(); window.getSelection().addRange(range); })()""")
        title = self.js("document.title")
        self.changed(waiting_count=self.snap["waiting_count"] + 3)
        self.after_tick(2)
        self.assertEqual(self.js("document.title"), title)
        self.assertEqual(self.one("#paused"), "Updates paused: text selected. Click elsewhere to resume.")
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row')].every(r => r.__mark === 1)"), True)
        self.js("window.getSelection().removeAllRanges()")
        self.after_tick(3)
        self.assertEqual(self.one("#paused"), "")
        self.assertEqual(self.js("document.title"), "🔔 (%d) Agents" % (self.snap["waiting_count"] + 3))  # drawn now
        self.assertEqual(self.js("[...document.querySelectorAll('#main .row')].some(r => r.__mark === 1)"), False)
        self.assertIn("10:01", self.one("#meta"))


@NEED_CHROME
class Unreachable(Timed):

    def test_a_failed_poll_shows_one_banner_and_keeps_the_page_and_it_stays_until_the_data_changes(self):
        """Rules: R-DSH-100
        Quirk: R-DSH-100
        """
        self.load(self.snap)
        rows = self.rows()
        self.stub.state = b"<html>not json</html>"
        self.after_tick(2)
        self.assertEqual(self.q("#alerts .banner"), ["Cannot reach the tracker at this address. Is it running?"])
        self.assertEqual(self.js("document.querySelectorAll('#alerts > *').length"), 1)
        self.assertEqual(self.rows(), rows)
        self.stub.set_state(self.snap)  # back, but identical to what was drawn last
        self.after_tick(3)
        self.assertEqual(self.q("#alerts .banner")[:1], ["Cannot reach the tracker at this address. Is it running?"])
        self.changed()
        self.after_tick(4)
        self.assertNotIn("Cannot reach", self.js("document.getElementById('alerts').textContent"))
        self.assertIn("10:01", self.one("#meta"))


@NEED_CHROME
class PageError(Timed):

    def test_a_snapshot_that_cannot_be_drawn_gives_the_page_error_banner_and_is_tried_again_at_the_next_poll(self):
        """Rules: R-DSH-102"""
        bad = json.loads(json.dumps(self.snap))
        bad["sessions"] = None
        self.stub.set_state(bad)
        self.stub.posts.clear()
        self.stub.state_requests.clear()
        self.b.goto(self.stub.url, ready="document.getElementById('meta').textContent.indexOf('page error') >= 0")
        self.b.count_polls()
        self.assertEqual(self.one("#meta"), "updated %s (page error)" % self.js("new Date(%d * 1000).toLocaleTimeString()" % bad["now"]))
        banner = self.one("#alerts .banner")
        self.assertRegex(banner, r"^The tracker is running, but this page failed to draw it: TypeError: .+\. Details are in the browser console\.$")
        self.assertEqual(self.js("document.querySelectorAll('#alerts > *').length"), 1)
        self.js("window.__errors = []; console.error = (...a) => window.__errors.push(a.map(String).join(' '))")
        self.after_tick(2)
        self.assertEqual(len(self.js("window.__errors")), 1)  # drawn again, and failed again: it was not remembered as drawn
        self.assertTrue(self.js("window.__errors[0]").startswith("dashboard render failed"))
        self.stub.set_state(self.snap)
        self.after_tick(3)
        self.assertEqual(self.js("document.getElementById('alerts').textContent.indexOf('failed to draw') < 0"), True)
        self.assertGreater(len(self.rows()), 5)
        self.assertNotIn("page error", self.one("#meta"))


# ------------------------------------------------------------------------------------------------ the style sheet, read back
SIDES = ("top", "right", "bottom", "left")
# What a shorthand sets, as far as the style tables name it: a declaration is covered by a table row of its own
# name or of every longhand it sets.
SHORTHANDS = {
    "margin": ["margin-" + x for x in SIDES], "padding": ["padding-" + x for x in SIDES],
    "border": ["border-%s-%s" % (x, y) for x in SIDES for y in ("width", "style", "color")],
    "border-top": ["border-top-" + y for y in ("width", "style", "color")],
    "border-bottom": ["border-bottom-" + y for y in ("width", "style", "color")],
    "border-left": ["border-left-" + y for y in ("width", "style", "color")],
    "border-color": ["border-%s-color" % x for x in SIDES],
    "outline": ["outline-width", "outline-style", "outline-color"],
    "gap": ["column-gap", "row-gap"], "overflow": ["overflow-x", "overflow-y"],
    "text-decoration": ["text-decoration-line"],
}
# Declarations whose computed value is not a plain string a table row can hold; each has its own test.
OWN_TEST = {(".row.pr.alerting", "background"): "R-DSH-119 (fill is a mix of two colours)"}


STATES = (":hover", ":empty")


def css_declarations(css):
    """([selector, property, [longhands]], [selector, state, property, [longhands]]): every declaration of the style sheet
    except custom properties, the plain ones first and then those of a `:hover` or `:empty` rule (the selector without the
    state); `:root` is `html`."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, states = [], []

    def walk(text):
        i = 0
        while i < len(text):
            j = text.find("{", i)
            if j < 0:
                break
            sel, depth, k = text[i:j].strip(), 1, j + 1
            while depth:
                depth += {"{": 1, "}": -1}.get(text[k], 0)
                k += 1
            body = text[j + 1:k - 1]
            i = k
            if sel.startswith("@media"):
                walk(body)
                continue
            for one in (x.strip() for x in sel.split(",")):
                state = next((st for st in STATES if one.endswith(st)), None)
                if state:
                    one = one[:-len(state)]
                other = re.findall(r"(?<!:):[a-z-]+", one.replace(":root", ""))
                assert not other, "a pseudo-class that the state tests do not know (%s): %s" % (other, one)
                one = "html" if one == ":root" else one
                for decl in (d.strip() for d in body.split(";") if d.strip()):
                    prop, value = (x.strip() for x in decl.split(":", 1))
                    if prop.startswith("--") or (one, prop) in OWN_TEST:
                        continue
                    if state:
                        states.append([one, state[1:], prop, expand_declaration(prop, value)])
                    else:
                        out.append([one, prop, expand_declaration(prop, value)])

    walk(css)
    return out, states


def expand_declaration(prop, value):
    if prop == "font":  # what the value names; `inherit` takes the parent's weight and line height too
        if value == "inherit":
            return ["font-family", "font-weight", "line-height"]
        return ["font-size", "font-family"] + (["line-height"] if "/" in value.split(" ")[0] else [])
    if prop == "background":
        return ["background-" + x for x in ("color", "image", "repeat", "position", "size", "attachment")] if "url(" in value \
            else ["background-color"]
    if prop == "flex":
        return ["flex-grow", "flex-shrink", "flex-basis"] if len(value.split()) == 3 else ["flex-grow"]
    return SHORTHANDS.get(prop, [prop])


# Run in the page: every declaration must be covered, on at least one element of the full page that its selector matches,
# by rows of the style tables (a row of the declaration's own name, or one row per longhand it sets).
REVERSE_JS = """(decls, rows) => {
  const split = s => { const i = s.indexOf('::'); return i < 0 ? [s, null] : [s.slice(0, i), s.slice(i)]; };
  const R = rows.map(([s, p]) => { const [b, ps] = split(s); return {b, ps, p}; });
  const bad = [];
  for (const [sel, prop, longs] of decls) {
    const [base, ps] = split(sel);
    const els = [...document.querySelectorAll(base)];
    if (!els.length) { bad.push(sel + ' { ' + prop + ' }: matches nothing in the full page'); continue; }
    let worst = null;
    const ok = els.some(e => {
      const c = getComputedStyle(e, ps), mine = R.filter(r => r.ps === ps && e.matches(r.b));
      const has = p => mine.some(r => r.p === p);
      if (has(prop)) return true;
      const missing = longs.filter(L => {
        if (has(L) || mine.some(r => L.startsWith(r.p + '-') || (r.p === 'border-radius' && L === r.p))) return false;
        const m = /^border-(top|right|bottom|left)-(style|color)$/.exec(L);
        if (m && c.getPropertyValue('border-' + m[1] + '-width') === '0px') return false;  // no visible border there
        const u = /^border-(right|bottom|left)-(width|style|color)$/.exec(L);
        if (u && has('border-top-' + u[2]) && c.getPropertyValue(L) === c.getPropertyValue('border-top-' + u[2])) return false;
        return true;
      });
      if (!missing.length) return true;
      if (worst === null || missing.length < worst.length) worst = missing;
      return false;
    });
    if (!ok) bad.push(sel + ' { ' + prop + ' }: no table row for ' + worst.join(', '));
  }
  return bad;
}"""


def css_rgb(value):
    """(r, g, b) of 0-255 from a computed colour in `rgb(...)`, `rgba(...)` or `color(srgb ...)` form."""
    m = re.match(r"rgba?\((\d+), (\d+), (\d+)", value)
    if m:
        return tuple(float(x) for x in m.groups())
    m = re.match(r"color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)", value)
    if m:
        return tuple(float(x) * 255 for x in m.groups())
    raise AssertionError("not a colour: " + value)


STYLE_DUMP = "Object.fromEntries([...getComputedStyle(e)].map(k => [k, getComputedStyle(e).getPropertyValue(k)]))"
# A new text colour reaches the properties that default to the current colour.
CURRENT_COLOUR = {"caret-color", "column-rule-color", "row-rule-color", "outline-color", "text-decoration-color", "text-emphasis-color",
                  "-webkit-text-fill-color", "-webkit-text-stroke-color", "-webkit-text-emphasis-color", "-webkit-border-before-color"}


def followers(names):
    """The properties a change of the named ones changes by itself: the current colour's followers, and the logical or
    shorthand-free spelling of a border colour."""
    out = set(CURRENT_COLOUR) if "color" in names else set()
    for side, logical in (("top", "block-start"), ("bottom", "block-end"), ("left", "inline-start"), ("right", "inline-end")):
        if "border-%s-color" % side in names:
            out.add("border-%s-color" % logical)
    return out


STATE_REVERSE_JS = """(decls, rows) => {
  const bad = [];
  for (const [sel, state, prop, longs] of decls) {
    const els = [...document.querySelectorAll(sel)];
    if (!els.length) { bad.push(sel + ':' + state + ' { ' + prop + ' }: matches nothing in the full page'); continue; }
    const mine = rows.filter(([s, st]) => st === state && els.some(e => e.matches(s)));
    const names = new Set(mine.map(r => r[2]));
    if (!(names.has(prop) || longs.every(L => names.has(L)))) bad.push(sel + ':' + state + ' { ' + prop + ' }: no row in the state styles table');
  }
  return bad;
}"""


STYLE_JS = """(rows) => rows.map(([sel, prop]) => {
  const pseudo = sel.includes('::') ? '::' + sel.split('::')[1] : null;
  const e = document.querySelector(sel.split('::')[0]);
  return e ? getComputedStyle(e, pseudo).getPropertyValue(prop) : null; })"""


@NEED_CHROME
class Styles(BrowserCase):
    """The look of the full page, checked against the style tables and the palette of the spec in both colour schemes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snap = fx.full_snapshot()

    def setUp(self):
        self.load(self.snap)
        self.js("document.querySelector('details').open = true")

    def check_tables(self, dark):
        self.b.set_dark(dark)
        self.b.resize(1600, 1000)
        rows = style_rows()
        self.assertGreater(len(rows), 220)
        self.js("document.getElementById('paused').textContent = 'Updates paused: menu open. Click elsewhere to resume.'")
        values = self.js("(%s)(%s)" % (STYLE_JS, json.dumps([[s, p] for s, p, _, _ in rows])))
        wrong = []
        for (sel, prop, light, darkv), got in zip(rows, values):
            want = (darkv if dark else light).replace("<origin>", self.stub.url.rstrip("/"))
            if got is None:
                wrong.append("%s: no such element" % sel)
            elif hexify(got) != want:
                wrong.append("%s %s: %s, want %s" % (sel, prop, hexify(got), want))
        self.assertEqual(wrong, [])

    def test_every_row_of_the_style_tables_holds_in_the_light_scheme(self):
        """Rules: R-DSH-110, R-DSH-111, R-DSH-115, R-DSH-116, R-DSH-121, R-DSH-122, R-DSH-123, R-DSH-124, R-DSH-125, R-DSH-126, R-DSH-127, R-DSH-128, R-DSH-129"""
        self.check_tables(False)

    def test_every_row_of_the_style_tables_holds_in_the_dark_scheme(self):
        """Rules: R-DSH-110, R-DSH-112, R-DSH-113, R-DSH-116"""
        self.check_tables(True)

    def test_every_declaration_of_the_style_sheet_has_a_row_in_the_style_tables(self):
        """Rules: R-DSH-116"""
        self.js("document.getElementById('paused').textContent = 'x'")
        css = re.search(r"<style>(.*?)</style>", self.stub.page.decode("utf-8"), re.S).group(1)
        decls, states = css_declarations(css)
        self.assertGreater(len(decls), 150)
        self.assertGreaterEqual(len(states), 3)
        rows = [[s, p] for s, p, _, _ in style_rows()]
        self.assertEqual(self.js("(%s)(%s, %s)" % (REVERSE_JS, json.dumps(decls), json.dumps(rows))), [])
        self.assertEqual(self.js("(%s)(%s, %s)" % (STATE_REVERSE_JS, json.dumps(states), json.dumps([list(r[:3]) for r in state_rows()]))), [])

    def forced(self, row, dark):
        """Force the state of a state-table row on its element; returns the element's computed values before and after."""
        sel, state, prop, light, darkv = row
        self.b.set_dark(dark)
        self.b.hover("h1")  # the pointer is somewhere that is not on the element
        if state == "empty":
            self.assertEqual(self.one(sel, "e.textContent"), "")
            return self.one(sel, "getComputedStyle(e).getPropertyValue(%s)" % json.dumps(prop)), None
        before = self.one(sel, STYLE_DUMP)
        self.b.hover(sel)
        after = self.one(sel, STYLE_DUMP)
        return before, after

    def test_every_state_style_row_holds_and_a_state_changes_nothing_else(self):
        """Rules: R-DSH-120, R-DSH-121, R-DSH-127"""
        rows = state_rows()
        self.assertGreaterEqual(len(rows), 5)
        wrong = []
        for dark in (False, True):
            for row in rows:
                sel, state, prop, light, darkv = row
                want = (darkv if dark else light)
                before, after = self.forced(row, dark)
                if state == "empty":
                    got = before
                else:
                    names = set(n for r in rows if r[0] == sel and r[1] == state for n in expand_declaration(r[2], ""))
                    changed = sorted(k for k in after if after[k] != before[k] and k not in followers(names))
                    if not names >= set(changed):
                        wrong.append("%s :%s changes %s, the table names only %s" % (sel, state, sorted(set(changed) - names), sorted(names)))
                    got = self.one(sel, "getComputedStyle(e).getPropertyValue(%s)" % json.dumps(prop))
                if hexify(got) != want:
                    wrong.append("%s :%s %s (%s scheme): %s, want %s" % (sel, state, prop, "dark" if dark else "light", hexify(got), want))
        self.assertEqual(wrong, [])

    def test_a_pointer_over_a_row_a_heading_a_badge_or_a_link_changes_nothing_and_a_disabled_button_looks_enabled(self):
        """Rules: R-DSH-120, R-DSH-127"""
        self.b.set_dark(False)
        for sel in ("#main .row", "#main > section h2", ".badge.tab", "#prs .row.pr", "#prs .row.pr .top a", "#main .row .top .title"):
            self.b.hover("h1")
            before = self.one(sel, STYLE_DUMP)
            self.b.hover(sel)
            after = self.one(sel, STYLE_DUMP)
            self.assertEqual({k: (before[k], after[k]) for k in before if before[k] != after[k]}, {}, sel)
        for sel in ("#main .actions button", "#pr-banner button", "button.danger"):
            self.b.hover("h1")
            enabled = self.one(sel, STYLE_DUMP)
            self.js("document.querySelector(%s).disabled = true" % json.dumps(sel))
            disabled = self.one(sel, STYLE_DUMP)
            self.assertEqual({k: (enabled[k], disabled[k]) for k in enabled if enabled[k] != disabled[k]}, {}, sel)

    def test_every_class_and_id_of_the_drawn_full_page_is_named_in_the_spec(self):
        """Rules: R-DSH-116, R-DSH-40, R-DSH-42"""
        names = set(self.js("""(() => { const out = new Set(); for (const e of document.querySelectorAll('*')) {
          for (const c of e.classList) out.add(c); if (e.id) out.add(e.id); } return [...out]; })()"""))
        self.assertGreaterEqual(len(names), 40)
        self.assertEqual(sorted(names - spec_names()), [])

    def test_the_body_background_is_the_background_route_and_only_the_palette_changes_between_schemes(self):
        """Rules: R-DSH-110, R-DSH-111"""
        probe = "(() => { const e = document.querySelector('body'); const c = getComputedStyle(e); return [c.backgroundImage.replace(/^url\\(\"?https?:\\/\\/[^/]+/, 'url(').replace(/\"?\\)$/, ')'), c.backgroundColor, c.fontSize, c.lineHeight, document.querySelector('.row').getBoundingClientRect().height, document.querySelector('header').getBoundingClientRect().height]; })()"
        self.b.set_dark(False)
        light = self.js(probe)
        self.b.set_dark(True)
        dark = self.js(probe)
        self.assertEqual(light[0], "url(/background)")
        self.assertNotEqual(light[1], dark[1])
        self.assertEqual(light[2:], dark[2:])  # sizes and spacing never change

    def test_the_colours_of_the_palette_reach_the_page_in_both_schemes(self):
        """Rules: R-DSH-112"""
        by_role = {r: (l, d) for r, l, d in palette_rows()}
        probes = {"bg": ("body", "background-color"), "fg": ("body", "color"), "muted": ("#meta", "color"),
                  "line": ("header", "border-bottom-color"), "high": ("#main > section.high h2", "border-left-color"),
                  "medium": ("#main > section.medium h2", "border-left-color"), "low": ("#main > section.low h2", "border-left-color"),
                  "accent": ("#main > section.briefing h2", "border-left-color"), "warn-bg": (".banner", "background-color"),
                  "warn-fg": (".banner", "color"), "ci-bad": (".ci-failed", "color"),
                  "pr-approved": ("#prs > section.g-approved h2", "border-left-color"),
                  "pr-changes": ("#prs > section.g-changes h2", "border-left-color"),
                  "pr-ci_failed": ("#prs > section.g-ci_failed h2", "border-left-color"),
                  "pr-awaiting": ("#prs > section.g-awaiting h2", "border-left-color"),
                  "pr-draft": ("#prs > section.g-draft h2", "border-left-color"),
                  "pr-ci_approved": (".row.pr.ci-approved", "border-left-color"),
                  "card": ("#main .row", "background-color")}
        self.assertEqual(sorted(probes), sorted(by_role))
        for dark in (False, True):
            self.b.set_dark(dark)
            values = self.js("(%s)(%s)" % (STYLE_JS, json.dumps(list(probes.values()))))
            for (role, _), got in zip(probes.items(), values):
                want = [expand_hex(h) for h in by_role[role][1 if dark else 0]]
                self.assertIn(hexify(got), want, "%s in the %s scheme" % (role, "dark" if dark else "light"))

    def test_the_colours_that_never_change_are_the_same_in_both_schemes(self):
        """Rules: R-DSH-113, R-DSH-114"""
        probes = [["#paused", "color"], [".pr-banner", "background-color"], [".pr-banner", "color"], [".pr-banner button", "background-color"],
                  [".pr-banner button", "color"], ["#main > section.cleanup h2", "border-left-color"], [".badge.tab", "color"],
                  [".badge.tab.running", "background-color"], [".badge.tab.waiting", "background-color"], [".badge.tab.idle", "background-color"],
                  ["code", "background-color"]]
        want = ["#ffffff", "#ffd400", "#000000", "#ffffff", "#000000", "#8e24aa", "#000000", "#64b5f6", "#ffd400", "#d0d0d4"]
        self.js("(() => { const p = document.getElementById('paused'); p.textContent = 'x'; })()")
        for dark in (False, True):
            self.b.set_dark(dark)
            got = [hexify(v) for v in self.js("(%s)(%s)" % (STYLE_JS, json.dumps(probes)))]
            self.assertEqual(got[:10], want)
            self.assertEqual(got[10], "rgba(127, 127, 127, 0.15)")

    def test_the_paused_chip_is_hidden_while_empty_and_loud_with_text(self):
        """Rules: R-DSH-121"""
        self.assertEqual(self.one("#paused", "getComputedStyle(e).display"), "none")
        self.js("document.getElementById('paused').textContent = 'Updates paused: menu open. Click elsewhere to resume.'")
        self.assertEqual(self.one("#paused", "[getComputedStyle(e).display, getComputedStyle(e).fontWeight, getComputedStyle(e).fontSize, getComputedStyle(e).lineHeight, getComputedStyle(e).padding, getComputedStyle(e).borderRadius].join('|')"),
                         "block|700|18px|21.6px|1px 10px|6px")
        self.assertEqual(self.one("h1", "getComputedStyle(e).lineHeight"), "25.2px")

    def test_an_alerting_pr_row_is_filled_with_fourteen_percent_of_its_colour_over_the_card_colour(self):
        """Rules: R-DSH-119"""
        for dark in (False, True):
            self.b.set_dark(dark)
            bg, card, outline, width, style, cls = self.js("""(() => { const e = document.querySelector('.row.pr.alerting'); const c = getComputedStyle(e);
              return [c.backgroundColor, getComputedStyle(document.querySelector('#main .row')).backgroundColor, c.outlineColor,
                      c.outlineWidth, c.outlineStyle, e.className]; })()""")
            self.assertEqual((width, style), ("2px", "solid"))
            role = "pr-" + re.search(r"\bg-(\w+)", cls).group(1)
            wanted = [expand_hex(h) for r, l, d in palette_rows() if r == role for h in (d if dark else l)]
            self.assertEqual(hexify(outline), wanted[0])
            c_out, c_card, c_bg = css_rgb(outline), css_rgb(card), css_rgb(bg)
            for i in range(3):
                self.assertAlmostEqual(c_bg[i], 0.14 * c_out[i] + 0.86 * c_card[i], delta=1.0, msg=(dark, i, bg))

    def test_the_hovered_button_border_turns_the_accent_colour_and_the_hovered_delete_button_turns_high(self):
        """Rules: R-DSH-120"""
        roles = {r: (l, d) for r, l, d in palette_rows()}
        for dark in (False, True):
            self.b.set_dark(dark)
            idx = 1 if dark else 0
            self.b.hover("#main .actions button")
            first = self.one("#main .actions button", "getComputedStyle(e).borderTopColor")
            self.assertEqual(hexify(first), expand_hex(roles["accent"][idx][0]))
            self.b.hover("#pr-banner button")
            self.assertEqual(hexify(self.one("#pr-banner button", "getComputedStyle(e).borderTopColor")), expand_hex(roles["accent"][idx][0]))
            self.b.hover("button.danger")
            colours = self.one("button.danger", "[getComputedStyle(e).borderTopColor, getComputedStyle(e).color]")
            self.assertEqual([hexify(c) for c in colours], [expand_hex(roles["high"][idx][0])] * 2)
            self.b.hover("h1")
            self.assertNotEqual(hexify(self.one("button.danger", "getComputedStyle(e).borderTopColor")), expand_hex(roles["high"][idx][0]))

    def test_the_columns_follow_the_window_width(self):
        """Rules: R-DSH-117"""
        probe = """(() => { const r = s => document.querySelector(s).getBoundingClientRect();
          const m = r('main'), a = r('aside'); const last = [...document.querySelectorAll('#main > section')].pop().getBoundingClientRect();
          return {main: m.width, aside: a.width, asideLeft: a.left, asideTop: a.top, mainTop: m.top, mainBottom: m.bottom, lastBottom: last.bottom,
                  columns: getComputedStyle(document.getElementById('layout')).gridTemplateColumns, width: document.documentElement.clientWidth}; })()"""
        seen = {}
        for width in (1600, 1500, 1499, 1440, 700):
            self.b.resize(width, 1000)
            seen[width] = self.js(probe)
        self.assertEqual((seen[1600]["main"], seen[1600]["aside"], seen[1600]["asideLeft"]), (1100, 500, 1100))
        self.assertEqual((seen[1500]["main"], seen[1500]["aside"]), (1100, 400))
        for width in (1600, 1500):
            self.assertEqual(seen[width]["asideTop"], seen[width]["mainTop"])
        for width in (1499, 1440, 700):
            got = seen[width]
            self.assertEqual((got["main"], got["aside"], got["asideLeft"]), (min(width, 1140),) * 2 + (0,))
            self.assertGreaterEqual(got["asideTop"], got["lastBottom"])
        self.assertEqual(len(seen[1440]["columns"].split()), 1)

    def test_quirk_the_pr_column_stops_growing_at_1140_pixels_while_its_grid_column_does_not(self):
        """Rules: R-DSH-118
        Quirk: R-DSH-118
        """
        self.b.resize(2400, 1000)
        got = self.js("""(() => ({aside: document.querySelector('aside').getBoundingClientRect().width, main: document.querySelector('main').getBoundingClientRect().width,
          columns: getComputedStyle(document.getElementById('layout')).gridTemplateColumns}))()""")
        self.assertEqual((got["main"], got["aside"]), (1100, 1140))
        self.assertEqual(got["columns"], "1100px 1300px")
        self.b.resize(1600, 1000)


@NEED_CHROME
class AgainstTheRealTracker(unittest.TestCase):
    """The real page driven against the real tracker: a click changes what the tracker holds and the page shows it."""

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox()
        cls.addClassCleanup(cls.sb.close)
        cls.keys = fx.build_full(cls.sb)
        cls.b = Browser(1600, 1000, False)
        cls.addClassCleanup(cls.b.close)

    def setUp(self):
        self.b.goto("http://127.0.0.1:%d/" % self.sb.port)

    def titles(self, section):
        return self.b.js("[...document.querySelectorAll('#main > section.%s .row .title')].map(e => e.textContent)" % section)

    def test_park_and_then_unpark_move_the_row_between_sections_in_the_page_and_in_the_tracker(self):
        """Rules: R-DSH-53"""
        self.assertIn("Tidy the README", self.titles("low"))
        self.b.js("[...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === 'Tidy the README')"
                  ".querySelector('.actions').querySelectorAll('button')[0].click()")
        self.b.wait("[...document.querySelectorAll('#main > section.parked .row .title')].some(e => e.textContent === 'Tidy the README')", timeout=10)
        self.assertNotIn("Tidy the README", self.titles("low"))
        parked = {s["title"]: s for s in self.sb.api_state()["sessions"]}["Tidy the README"]
        self.assertEqual((parked["parked"], parked["section"]), (True, "parked"))
        self.b.js("[...document.querySelectorAll('#main .row')].find(r => r.querySelector('.title').textContent === 'Tidy the README')"
                  ".querySelector('.actions').querySelectorAll('button')[0].click()")
        self.b.wait("[...document.querySelectorAll('#main > section.low .row .title')].some(e => e.textContent === 'Tidy the README')", timeout=10)

    def test_renumber_tabs_closes_the_gaps_in_the_tracker_and_the_header(self):
        """Rules: R-DSH-61"""
        before = sorted(s["tab_no"] for s in self.sb.api_state()["sessions"] if s["tab_no"])
        self.assertNotEqual(before, list(range(1, len(before) + 1)))
        self.b.js("document.querySelector('#tabs button').click()")
        self.b.wait("[...document.querySelectorAll('.badge.tab')].map(e => e.textContent).sort().join() === %s" %
                    json.dumps(",".join(sorted(str(i) for i in range(1, len(before) + 1)))), timeout=10)
        after = sorted(s["tab_no"] for s in self.sb.api_state()["sessions"] if s["tab_no"])
        self.assertEqual(after, list(range(1, len(before) + 1)))

    def test_dismiss_removes_the_entry_in_the_page_and_in_the_tracker(self):
        """Rules: R-DSH-74"""
        before = self.sb.api_state()["banner"]
        self.assertGreater(len(before), 0)
        n = self.b.js("document.querySelectorAll('#pr-banner .pr-banner').length")
        self.assertGreater(n, 0)
        self.b.js("document.querySelector('#pr-banner button').click()")
        self.b.wait("document.querySelectorAll('#pr-banner .pr-banner').length === %d" % (n - 1), timeout=10)
        self.assertLess(len(self.sb.api_state()["banner"]), len(before))

    def test_saving_a_prod_ref_stores_it_and_the_card_shows_it_and_the_day_it_was_set(self):
        """Rules: R-DSH-86"""
        self.b.js("(() => { const i = document.querySelector('input.ref'); i.focus(); i.value = ' v9.9.9 '; i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
        self.b.wait("document.querySelector('#prs section.release input.ref').value === 'v9.9.9' && document.querySelector('#prs section.release').textContent.indexOf('set Tue, Mar 3') >= 0", timeout=10)
        self.assertEqual({c["repo"]: c["ref"] for c in self.sb.api_state()["release_notes"]}["testorg/widgets"], "v9.9.9")


def hex_rgb(h):
    h = expand_hex(h)
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, share):
    """`share` of colour a over the rest of colour b, per channel."""
    return tuple(share * x + (1 - share) * y for x, y in zip(a, b))


@NEED_CHROME
class Pixels(BrowserCase):
    """What the eye sees, sampled from a screenshot of the full page: the fills, borders and marks of the style tables, in both
    colour schemes. Everything here is independent of the fonts installed (it samples the middle of borders and fills,
    never text)."""
    height = 2600

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snap = fx.full_snapshot()
        cls.roles = {r: (l, d) for r, l, d in palette_rows()}

    def setUp(self):
        self.load(self.snap)
        self.b.resize(1600, 2600)

    def colour(self, role, dark):
        return hex_rgb(self.roles[role][1 if dark else 0][0])

    def rect(self, selector):
        r = self.js("(e => { if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + scrollX, r.top + scrollY, r.width, r.height]; })(document.querySelector(%s))" % json.dumps(selector))
        self.assertIsNotNone(r, selector)
        return r

    def pixel(self, x, y):
        return self.b.region(x, y)[0][0]

    def assertPixel(self, got, want, what, delta=0):
        self.assertTrue(all(abs(g - w) <= delta for g, w in zip(got, want)), "%s: %s, want %s" % (what, got, tuple(round(v) for v in want)))

    def test_left_borders_and_section_marks_have_the_colours_of_their_roles(self):
        """Rules: R-DSH-130, R-DSH-122, R-DSH-124, R-DSH-119, R-DSH-112"""
        for dark in (False, True):
            self.b.set_dark(dark)
            checks = [("#main .row.waiting", 2, "accent"), (".row.pr.ci-approved", 2, "pr-ci_approved"),
                      (".row.pr.g-ci_failed:not(.ci-approved)", 2, "pr-ci_failed"), (".row.pr.g-approved", 2, "pr-approved"),
                      (".row.pr.g-changes", 2, "pr-changes"), (".row.pr.g-awaiting", 2, "pr-awaiting"), (".row.pr.g-draft", 2, "pr-draft")]
            for sel, dx, role in checks:
                x, y, w, h = self.rect(sel)
                self.assertPixel(self.pixel(x + dx, y + h / 2), self.colour(role, dark), "%s %s" % ("dark" if dark else "light", sel))
            marks = [("#main > section.high h2", "high"), ("#main > section.medium h2", "medium"), ("#main > section.low h2", "low"),
                     ("#main > section.parked h2", "line"), ("#main > section.briefing h2", "accent"), ("#main > section.standup h2", "accent"),
                     ("#prs > section.release h2", "accent"), ("#prs > section.g-approved h2", "pr-approved"),
                     ("#prs > section.g-changes h2", "pr-changes"), ("#prs > section.g-ci_failed h2", "pr-ci_failed"),
                     ("#prs > section.g-awaiting h2", "pr-awaiting"), ("#prs > section.g-draft h2", "pr-draft")]
            for sel, role in marks:
                x, y, w, h = self.rect(sel)
                self.assertPixel(self.pixel(x + 1, y + h / 2), self.colour(role, dark), "%s %s" % ("dark" if dark else "light", sel))
            x, y, w, h = self.rect("#main > section.cleanup h2")
            self.assertPixel(self.pixel(x + 1, y + h / 2), hex_rgb("#8e24aa"), "cleanup mark")

    def test_fills_banners_and_badges_have_the_colours_of_their_roles(self):
        """Rules: R-DSH-130, R-DSH-112, R-DSH-113, R-DSH-119, R-DSH-122, R-DSH-114"""
        for dark in (False, True):
            self.b.set_dark(dark)
            tag = "dark" if dark else "light"
            card, bg = self.colour("card", dark), self.colour("bg", dark)
            x, y, w, h = self.rect("#main .row.high:not(.waiting)")
            self.assertPixel(self.pixel(x + w - 8, y + h - 5), card, tag + " plain row")
            x, y, w, h = self.rect("#main .row.done")
            self.assertPixel(self.pixel(x + w - 8, y + h - 5), mix(card, bg, 0.55), tag + " done row (55% of the card over the page)", 2)
            x, y, w, h = self.rect(".row.pr.alerting")
            accent_role = "pr-" + re.search(r"\bg-(\w+)", self.js("document.querySelector('.row.pr.alerting').className")).group(1)
            self.assertPixel(self.pixel(x + w - 8, y + h - 5), mix(self.colour(accent_role, dark), card, 0.14), tag + " alerting row (14% of its colour)", 2)
            self.assertPixel(self.pixel(x - 1, y + h / 2), self.colour(accent_role, dark), tag + " alerting outline")
            x, y, w, h = self.rect("#alerts .banner")
            self.assertPixel(self.pixel(x + w - 6, y + h / 2), self.colour("warn-bg", dark), tag + " tracker banner")
            x, y, w, h = self.rect("#pr-banner .pr-banner")
            self.assertPixel(self.pixel(x + 4, y + 4), hex_rgb("#ffd400"), tag + " PR banner")
            self.assertPixel(self.pixel(x + 4, y + h - 1), (0, 0, 0), tag + " PR banner bottom border")
            for cls, want in (("running", "#64b5f6"), ("waiting", "#ffd400"), ("idle", "#d0d0d4")):
                x, y, w, h = self.rect(".badge.tab." + cls)
                self.assertPixel(self.pixel(x + 3, y + h / 2), hex_rgb(want), "%s %s badge" % (tag, cls))
            x, y, w, h = self.rect("header")
            self.assertPixel(self.pixel(x + 1590 - x, y + h / 2), bg, tag + " page")
            near = [p for row in self.b.region(700, y + h - 3, 1, 4) for p in row]  # the rule is 1 px at a fractional position
            self.assertIn(self.colour("line", dark), near, tag + " header rule")
            x, y, w, h = self.rect(".divider")
            near = [p for row in self.b.region(x + 8, y + h / 2 - 3, 4, 7) for p in row]
            self.assertIn(self.colour("line", dark), near, tag + " divider rule")

    def test_the_paused_chip_is_magenta(self):
        """Rules: R-DSH-130, R-DSH-121"""
        self.js("document.getElementById('paused').textContent = 'Updates paused: menu open. Click elsewhere to resume.'")
        x, y, w, h = self.rect("#paused")
        self.assertPixel(self.pixel(x + 3, y + h / 2), hex_rgb("#d000d0"), "paused chip")
        self.assertPixel(self.pixel(x + w - 3, y + h / 2), hex_rgb("#d000d0"), "paused chip right")


GEOMETRY_JS = """(() => { const R = s => { const e = document.querySelector(s); const r = e.getBoundingClientRect(); return {l: r.left, t: r.top + scrollY, w: r.width, h: r.height, r: r.right, b: r.bottom + scrollY}; };
  const main = R('main'), aside = R('aside'), h2 = R('#main > section h2'), row = R('#main > section .row'), pr = R('#prs .row.pr');
  const st = document.querySelector('#main .row .top .state').getBoundingClientRect();
  return {"digest banner height": R('#alerts .banner').h, "PR banner height": R('#pr-banner .pr-banner').h,
    "main width": main.w, "aside width": aside.w, "aside left": aside.l, "aside top minus main top": aside.t - main.t,
    "aside top minus main bottom": aside.t - main.b, "first h2 top minus main top": h2.t - main.t, "h2 height": h2.h,
    "first row top minus its h2 bottom": row.t - h2.b, "first row left": row.l, "first row width": row.w,
    "tab badge height": R('.badge.tab').h, "actions height": R('#main .actions').h, "divider height": R('.divider').h,
    "state right inset": row.r - st.right, "PR row left minus aside left": pr.l - aside.l, "PR row width": pr.w}; })()"""


def geometry_rows():
    """{measure: [1500 value, 1440 value, 700 value]} from the geometry table of the spec (`-` = not applicable)."""
    rows = {}
    for line in spec_section("Geometry").splitlines():
        m = re.match(r"^\| (.+?) \| (\S+) \| (\S+) \| (\S+) \|$", line)
        if m and m.group(1) not in ("Measure", "---"):
            rows[m.group(1)] = [None if v == "-" else float(v) for v in m.groups()[1:]]
    return rows


@NEED_CHROME
class Geometry(BrowserCase):
    """Where things sit in the full page at three window widths, in the measures that do not depend on the fonts."""
    height = 2600

    def test_the_boxes_of_the_full_page_have_the_sizes_and_places_of_the_geometry_table(self):
        """Rules: R-DSH-131"""
        rows = geometry_rows()
        self.assertGreaterEqual(len(rows), 15)
        self.load(fx.full_snapshot())
        wrong = []
        for column, width in enumerate((1500, 1440, 700)):
            self.b.resize(width, 2600)
            got = self.js(GEOMETRY_JS)
            for name, values in rows.items():
                want = values[column]
                if want is not None and abs(got[name] - want) > 0.2:
                    wrong.append("%d px: %s is %.2f, want %s" % (width, name, got[name], want))
        self.assertEqual(wrong, [])
