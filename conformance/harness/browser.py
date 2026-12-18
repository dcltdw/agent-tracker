"""A headless Chrome the dashboard tests drive over the DevTools pipe (no packages, no network port).

Used only by the dashboard stage: it loads the served page in a throwaway profile, runs JavaScript in it and reads the
results, so a test can check what the page draws, what its computed styles are and what its buttons send. Tests that need
Tests that need it FAIL, with a message saying so, when no Chrome is installed (`chrome_path()` is None); they are
skipped only when AGENT_TRACKER_SKIP_BROWSER=1 is set (see `need_chrome`). Many rules (for example the duration texts, the
300-character cut, the divider, link filtering, the plural, error banners) can be checked only in a browser: the
spec marks them. The browser never touches the user's own profile: it always gets a fresh `--user-data-dir`, and every
launch carries `--use-mock-keychain --password-store=basic` so macOS shows no keychain prompt.
"""
import base64
import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

from . import png

DEFAULT_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FLAGS = ["--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
         "--disable-extensions", "--disable-background-networking", "--disable-sync", "--disable-component-update",
         "--lang=en-US", "--use-mock-keychain", "--password-store=basic", "--remote-debugging-pipe"]


def chrome_path():
    """The Chrome binary to use (AGENT_TRACKER_CHROME, else the macOS default), or None when there is none."""
    path = os.environ.get("AGENT_TRACKER_CHROME") or DEFAULT_CHROME
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else None


class BrowserError(Exception):
    pass


SKIP_BROWSER = os.environ.get("AGENT_TRACKER_SKIP_BROWSER") == "1"
NO_CHROME = ("Chrome not found: set AGENT_TRACKER_CHROME, or set AGENT_TRACKER_SKIP_BROWSER=1 to skip the browser tests")


def need_chrome(cls):
    """Class decorator for the tests that need a browser. With Chrome present it does nothing. Without Chrome every test of
    the class fails with `NO_CHROME`; only AGENT_TRACKER_SKIP_BROWSER=1 skips them (the runner then reports how many)."""
    if SKIP_BROWSER:
        return unittest.skip("browser tests skipped: AGENT_TRACKER_SKIP_BROWSER=1")(cls)
    if chrome_path() is not None:
        return cls

    def failing(_self):
        raise AssertionError(NO_CHROME)

    for name in list(vars(cls)):
        if name.startswith("test"):
            setattr(cls, name, failing)
    cls.setUpClass = classmethod(lambda c: None)
    cls.tearDownClass = classmethod(lambda c: None)
    cls.setUp = lambda self: None
    return cls


class Browser:
    """One headless Chrome with one page. Call close() (or use `addCleanup`) so no process is left behind."""

    def __init__(self, width=1440, height=1000, dark=False, timeout=30.0):
        path = chrome_path()
        if path is None:
            raise BrowserError("no Chrome installed")
        self.timeout = timeout
        self.profile = tempfile.mkdtemp(prefix="at-chrome-")
        to_chrome_r, self._w = os.pipe()
        self._r, from_chrome_w = os.pipe()
        # Chrome's ends are moved above 9 so that dup2 onto 3 and 4 in the child can never overwrite one of them
        to_chrome_r = self._above(to_chrome_r)
        from_chrome_w = self._above(from_chrome_w)

        def child():  # Chrome reads commands on fd 3 and answers on fd 4
            os.dup2(to_chrome_r, 3)
            os.dup2(from_chrome_w, 4)

        env = {"PATH": "/usr/bin:/bin", "HOME": self.profile, "TZ": "UTC", "LANG": "en_US.UTF-8"}
        self.proc = None
        try:
            self.proc = subprocess.Popen([path] + FLAGS + ["--user-data-dir=" + self.profile, "--window-size=%d,%d" % (width, height),
                                                           "about:blank"],
                                         env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         preexec_fn=child, close_fds=False, start_new_session=True)
        except BaseException:
            for fd in (to_chrome_r, from_chrome_w, self._w, self._r):
                os.close(fd)
            shutil.rmtree(self.profile, ignore_errors=True)
            raise
        os.close(to_chrome_r)
        os.close(from_chrome_w)
        self._buf = b""
        self._id = 0
        try:
            target = self._call("Target.createTarget", {"url": "about:blank"})["targetId"]
            self.session = self._call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
            self._call("Page.enable", session=self.session)
            self.resize(width, height)
            self.set_dark(dark)
        except Exception:
            self.close()
            raise

    @staticmethod
    def _above(fd):
        """A copy of `fd` numbered 10 or more (not inherited by children), the original closed."""
        moved = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
        os.close(fd)
        return moved

    # -- protocol
    def _call(self, method, params=None, session=None):
        self._id += 1
        message = {"id": self._id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        os.write(self._w, json.dumps(message).encode("utf-8") + b"\0")
        deadline = time.monotonic() + self.timeout
        while True:
            while b"\0" in self._buf:
                raw, self._buf = self._buf.split(b"\0", 1)
                answer = json.loads(raw)
                if answer.get("id") == self._id:
                    if "error" in answer:
                        raise BrowserError("%s: %s" % (method, answer["error"]))
                    return answer.get("result", {})
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrowserError("%s: no answer in %.0f s" % (method, self.timeout))
            if select.select([self._r], [], [], min(left, 1.0))[0]:
                data = os.read(self._r, 1 << 20)
                if not data:
                    raise BrowserError("Chrome closed the pipe")
                self._buf += data

    def js(self, expression):
        """Run JavaScript in the page; a promise is awaited. Returns the JSON-able result."""
        result = self._call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True},
                            self.session)
        if "exceptionDetails" in result:
            d = result["exceptionDetails"]
            raise BrowserError("page error: %s" % ((d.get("exception") or {}).get("description") or d.get("text")))
        return result["result"].get("value")

    def wait(self, expression, timeout=20.0):
        """Poll a JavaScript expression every 50 ms until it is truthy; returns its value."""
        deadline = time.monotonic() + timeout
        while True:
            value = self.js(expression)
            if value:
                return value
            if time.monotonic() > deadline:
                raise BrowserError("not true in %.0f s: %s" % (timeout, expression))
            time.sleep(0.05)

    # -- page control
    def goto(self, url, ready="document.getElementById('main') && document.getElementById('main').children.length > 0"):
        """Load a page and wait until `ready` is truthy and the page's first fetch has been drawn."""
        self._call("Page.navigate", {"url": url}, self.session)
        self.wait("document.readyState === 'complete'")
        self.wait(ready)
        self.stub_dialogs()

    def stub_dialogs(self):
        """Replace alert, prompt and the clipboard with recorders: window.__alerts, window.__prompts, window.__clip.
        window.__answer is what prompt() returns (a string, or null for Cancel)."""
        self.js("""(() => {
          window.__alerts = []; window.__prompts = []; window.__clip = []; window.__answer = null;
          window.alert = (m) => { window.__alerts.push(String(m)); };
          window.prompt = (m, d) => { window.__prompts.push([String(m), String(d)]); return window.__answer; };
          navigator.clipboard.writeText = (t) => { window.__clip.push(t); return Promise.resolve(); };
        })()""")

    def fake_date(self, epoch_seconds):
        """From the next page load on, `Date` in the page starts at this moment (and keeps running), so the
        clock texts the page writes (R-DSH-34, R-DSH-90) do not depend on the day the test runs."""
        self._call("Page.addScriptToEvaluateOnNewDocument", {"source": """(() => { const R = Date; const off = %d * 1000 - R.now();
          class D extends R { constructor(...a) { if (a.length === 0) super(R.now() + off); else super(...a); }
            static now() { return R.now() + off; } }
          window.Date = D; })()""" % epoch_seconds}, self.session)

    def screenshot(self, clip=None):
        """The page as PNG bytes (the whole viewport, or the `clip` = (x, y, width, height) in CSS pixels)."""
        params = {"format": "png"}
        if clip:
            params["clip"] = {"x": clip[0], "y": clip[1], "width": clip[2], "height": clip[3], "scale": 1}
        return base64.b64decode(self._call("Page.captureScreenshot", params, self.session)["data"])

    def region(self, x, y, width=1, height=1):
        """The pixels of a small area of the page: rows of (r, g, b) triples."""
        w, h, rows = png.decode(self.screenshot((int(x), int(y), width, height)))
        return [[tuple(row[i * 3:i * 3 + 3]) for i in range(w)] for row in rows]

    def count_polls(self):
        """Count the page's snapshot answers as they are read: window.__polls goes up by one each time the page has
        read (or failed to read) the JSON of a poll, just before the page goes on to draw it. Polls that finished
        before this call are not counted. Use `settle_poll` to wait for the page to have finished handling one."""
        self.js("""(() => { window.__polls = 0; const read = Response.prototype.json;
          Response.prototype.json = function () { return read.call(this).then(
            v => { window.__polls++; return v; }, e => { window.__polls++; throw e; }); }; })()""")

    def settle_poll(self, n, timeout=15.0):
        """Wait until `n` polls have been counted by count_polls and the page has drawn (or refused) the last one."""
        self.wait("window.__polls >= %d" % n, timeout)
        self.js("new Promise(r => setTimeout(r, 0))")  # the page's continuation is a microtask: this task comes after it

    def idle(self):
        """Let every task and animation frame already queued in the page run."""
        self.js("new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)))")

    def resize(self, width, height):
        self._call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1,
                                                          "mobile": False}, self.session)

    def set_dark(self, dark):
        self._call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme",
                                                                "value": "dark" if dark else "light"}]}, self.session)

    def hover(self, selector):
        """Move the mouse over the first element matching `selector` (scrolled into view first)."""
        x, y = self.js("""(() => { const e = document.querySelector(%s); e.scrollIntoView({block: 'center'});
          const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()"""
                       % json.dumps(selector))
        self._call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y}, self.session)

    def close(self):
        for fd in (self._w, self._r):
            try:
                os.close(fd)
            except OSError:
                pass
        # Nothing has reaped the leader before this point, so its pid, and with it the process group's id, is still ours
        # even if Chrome has already exited (a zombie keeps the id): whatever it left in its group can be stopped by that
        # id and by nothing else. Only after that is the leader reaped, when the id may become anyone else's.
        if self.proc.returncode is None:  # (a second close() finds it reaped: do nothing)
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        shutil.rmtree(self.profile, ignore_errors=True)
