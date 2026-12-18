"""One conformance test's world: temp HOME, state and work-log dirs, test-mode dir, fakes, processes, HTTP.

Nothing here imports the implementation. The implementation is the app at AGENT_TRACKER_IMPL (default:
the repo containing conformance/), reached only through its entry points and its HTTP server.
"""
import calendar
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
SUITE = os.path.dirname(HERE)
IMPL = os.path.abspath(os.environ.get("AGENT_TRACKER_IMPL") or os.path.dirname(SUITE))
FAKE = os.path.join(SUITE, "fakes", "fake.py")
SESSION_PROC = os.path.join(HERE, "session_proc.py")
FAKE_TOOLS = ("gh", "acli", "claude", "opencode", "ps", "osascript", "launchctl", "plutil", "open")
DEFAULT_NOW = float(calendar.timegm((2026, 3, 3, 10, 0, 0)))  # Tuesday 10:00 UTC, a working day, no holiday
WAIT = 10.0           # a hook, or one step of a test, that does not depend on the tracker's speed
POLL_WAIT = 30.0      # the tracker's own work: a poll spawns a fake tool per session, so under load it is slow
# Optional features start off, so a test reaches only the tools it planned for; tests turn them on.
BASE_CONFIG = {"pr_watch": False, "briefing": False, "standup_recap": False, "release_notes": [],
               "digest_reminder": False, "tab_titles": False, "poll_seconds": 0.5}


# one folder per user: on a shared /tmp a second user could not write into the first one's folder
PORT_LOCKS = os.path.join(tempfile.gettempdir(), "at-conformance-ports-%d" % os.getuid())
PORT_LOCK_SECONDS = 900  # a reservation older than this is stale: the batch that made it is long over


def free_port() -> int:
    """A port that was free a moment ago and that no other process of the suite was handed in the last 15 minutes.

    The operating system may give the same port to two callers that bind and close one after the other, and the suite
    runs many batches at once, so each port is also reserved by a file made with O_EXCL in a folder all batches share."""
    os.makedirs(PORT_LOCKS, exist_ok=True)
    now = time.time()
    if random.random() < 0.05:  # now and then forget the reservations that are long over
        for entry in os.scandir(PORT_LOCKS):
            try:
                if now - entry.stat().st_mtime > PORT_LOCK_SECONDS:
                    os.unlink(entry.path)
            except OSError:
                pass
    for _ in range(200):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        lock = os.path.join(PORT_LOCKS, str(port))
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return port
        except FileExistsError:
            try:
                stale = now - os.stat(lock).st_mtime > PORT_LOCK_SECONDS
            except OSError:
                continue
            if stale:  # take it over: the file's time starts again
                try:
                    os.utime(lock)
                    return port
                except OSError:
                    pass
    raise RuntimeError("no free port found")


def write_atomic(path: str, text: str) -> None:
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read_json(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class SessionProc:
    """A live stand-in Claude Code process; hook() runs bin/cc-hook as its child."""

    def __init__(self, sb: "Sandbox"):
        self.sb = sb
        self.inbox = tempfile.mkdtemp(prefix="session-", dir=sb.root)
        self.proc = subprocess.Popen([sys.executable, SESSION_PROC, self.inbox, os.path.join(IMPL, "bin", "cc-hook")],
                                     env=sb.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        sb.procs.append(self.proc)
        self.pid = self.proc.pid
        self.n = 0
        sb.ps(self.pid)

    def hook(self, event: dict, env: Optional[dict] = None) -> str:
        self.n += 1
        stem = os.path.join(self.inbox, "%04d" % self.n)
        if env:
            write_atomic(stem + ".env.json", json.dumps(env))
        write_atomic(stem + ".json", json.dumps(event))
        deadline = time.monotonic() + WAIT
        while not os.path.exists(stem + ".done"):
            if time.monotonic() > deadline:
                raise AssertionError("cc-hook did not finish event %d" % self.n)
            time.sleep(0.01)
        with open(stem + ".done", encoding="utf-8") as f:
            return f.read()

    def end(self) -> None:
        self.proc.kill()
        self.proc.wait(5)


class Sandbox:
    def __init__(self, now: float = DEFAULT_NOW):
        if os.path.exists(os.path.join(IMPL, "local.json")):
            # local.json points a dev checkout at real data; a test that unsets the env overrides would write there.
            raise AssertionError("%s has a local.json; run the suite against a clean checkout" % IMPL)
        self.root = tempfile.mkdtemp(prefix="at-conf-")
        self.home = os.path.join(self.root, "home")
        self.state = os.path.join(self.root, "state")
        self.worklog = os.path.join(self.root, "worklog")
        self.test = os.path.join(self.root, "test")
        self.bin = os.path.join(self.test, "bin")
        for d in (self.home, self.state, self.worklog, self.bin,
                  os.path.join(self.test, "calls"), os.path.join(self.test, "fakes")):
            os.makedirs(d)
        for name in FAKE_TOOLS:
            os.symlink(FAKE, os.path.join(self.bin, name))
        self.port = free_port()
        self.procs: List[subprocess.Popen] = []
        self.tracker: Optional[subprocess.Popen] = None
        self.now = 0.0
        self.tz = "UTC"  # the TZ every process sees; a test may change it before starting anything
        self.set_now(now)
        self.write_config({})

    # -- environment, clock, config
    @property
    def env(self) -> Dict[str, str]:
        return {
            "PATH": self.bin + os.pathsep + "/usr/bin:/bin",
            "HOME": self.home,
            "TZ": self.tz,
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "AGENT_TRACKER_STATE_DIR": self.state,
            "AGENT_TRACKER_WORKLOG_DIR": self.worklog,
            "AGENT_TRACKER_HOME": os.path.join(self.home, ".agent-tracker"),
            "AGENT_TRACKER_TEST_DIR": self.test,
        }

    def set_now(self, t: float) -> None:
        self.now = float(t)
        write_atomic(os.path.join(self.test, "now"), repr(self.now))

    def advance(self, seconds: float) -> None:
        self.set_now(self.now + seconds)

    def write_config(self, overrides: dict, base: bool = True) -> None:
        cfg = dict(BASE_CONFIG) if base else {}
        cfg.update({"port": self.port, "claude_path": os.path.join(self.bin, "claude"),
                    "acli_path": os.path.join(self.bin, "acli")})
        cfg.update(overrides)
        write_atomic(os.path.join(self.state, "config.json"), json.dumps(cfg, indent=2))

    # -- fakes
    def answer(self, tool: str, contains: List[str], stdout: str = "", stderr: str = "", code: int = 0,
               delay: float = 0, times: int = 0) -> None:
        """Teach a fake one reply; earlier rules win, so add specific rules before general ones.

        `delay` seconds pass before the fake answers (to model a hung tool). `times` n (above 0) makes the rule
        answer only the first n matching calls and then be skipped, so a later rule answers the following calls."""
        path = os.path.join(self.test, "fakes", tool + ".json")
        rules = read_json(path, [])
        rules.append({"contains": list(contains), "stdout": stdout, "stderr": stderr, "code": code, "delay": delay,
                      "times": times})
        write_atomic(path, json.dumps(rules))

    def reset_answers(self, tool: str) -> None:
        """Forget every reply taught to a fake (and how often each was used), so the next `answer` starts clean."""
        for name in (tool + ".json", tool + ".used.json"):
            try:
                os.unlink(os.path.join(self.test, "fakes", name))
            except FileNotFoundError:
                pass

    def reset_calls(self, *tools: str) -> None:
        """Forget the calls recorded for these tools, so `calls` counts from here on."""
        for tool in tools:
            try:
                os.unlink(os.path.join(self.test, "calls", tool + ".jsonl"))
            except FileNotFoundError:
                pass

    def ps(self, pid: int, lstart: str = "Tue Mar  3 09:59:00 2026", etime: str = "00:10", tty: str = "??",
           delay: Optional[dict] = None) -> None:
        """Teach the fake `ps` one process. `delay` maps a field name to seconds the fake waits before printing it."""
        path = os.path.join(self.test, "fakes", "ps.json")
        table = read_json(path, {})
        table[str(pid)] = {"lstart": lstart, "etime": etime, "tty": tty}
        if delay:
            table[str(pid)]["delay"] = delay
        write_atomic(path, json.dumps(table))

    def calls(self, tool: str) -> List[dict]:
        try:
            with open(os.path.join(self.test, "calls", tool + ".jsonl"), encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def tty(self, name: str) -> bytes:
        try:
            with open(os.path.join(self.test, "dev", name), "rb") as f:
                return f.read()
        except OSError:
            return b""

    # -- commands
    def _env(self, env: Optional[dict], unset: Sequence[str]) -> Dict[str, str]:
        e = dict(self.env, **(env or {}))
        for k in unset:
            e.pop(k, None)
        return e

    def run(self, rel: str, *args: str, stdin: str = "", env: Optional[dict] = None, unset: Sequence[str] = (),
            timeout: float = 30) -> subprocess.CompletedProcess:
        """Run one of the implementation's Python entry points (e.g. "bin/agent-state") with this interpreter."""
        return subprocess.run([sys.executable, os.path.join(IMPL, rel)] + list(args), input=stdin,
                              capture_output=True, text=True, env=self._env(env, unset),
                              cwd=self.root, timeout=timeout)

    def run_sh(self, rel: str, *args: str, stdin: str = "", env: Optional[dict] = None, unset: Sequence[str] = (),
               timeout: float = 120) -> subprocess.CompletedProcess:
        """Run one of the implementation's shell entry points (install.sh, uninstall.sh, make-dist.sh)."""
        return subprocess.run(["/bin/bash", os.path.join(IMPL, rel)] + list(args), input=stdin,
                              capture_output=True, text=True, env=self._env(env, unset),
                              cwd=self.root, timeout=timeout)

    def session_proc(self) -> SessionProc:
        return SessionProc(self)

    # -- the tracker process
    def start_tracker(self, wait_poll: bool = True, app: Optional[str] = None) -> None:
        """Start tracker.py (of the app at `app`, default the implementation under test) and wait until it answers
        /api/health and, unless `wait_poll` is false, has finished a poll."""
        before = self.polls()
        for attempt in range(3):
            with open(os.path.join(self.root, "tracker.log"), "w") as log:
                self.tracker = subprocess.Popen([sys.executable, os.path.join(app or IMPL, "tracker.py")], env=self.env,
                                                cwd=self.root, stdin=subprocess.DEVNULL, stdout=log,
                                                stderr=subprocess.STDOUT)
            if self._answers(retry_on_port=attempt < 2):
                break
        if wait_poll:
            self.wait_first_poll(before)

    def _answers(self, retry_on_port: bool) -> bool:
        """Wait until the tracker answers /api/health; False when it died because its port was taken (and the port is
        changed), an AssertionError for any other failure."""
        deadline = time.monotonic() + POLL_WAIT
        while True:
            if self.tracker.poll() is not None:
                if retry_on_port and "in use" in self.tracker_log():  # another process took the port after it was chosen
                    self.move_to_new_port()
                    return False
                raise AssertionError("tracker exited early:\n" + self.tracker_log())
            try:
                if self.get("/api/health")[0] == 200:
                    return True
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise AssertionError("tracker never answered /api/health:\n" + self.tracker_log())
            time.sleep(0.05)

    def move_to_new_port(self) -> None:
        """Use another port from now on, in the config file too."""
        self.port = free_port()
        path = os.path.join(self.state, "config.json")
        cfg = read_json(path, {})
        cfg["port"] = self.port
        write_atomic(path, json.dumps(cfg, indent=2))

    def stop_tracker(self) -> int:
        if self.tracker is None or self.tracker.poll() is not None:
            return self.tracker.returncode if self.tracker else 0
        self.tracker.send_signal(signal.SIGTERM)
        try:
            return self.tracker.wait(5)
        except subprocess.TimeoutExpired:
            self.tracker.kill()
            return self.tracker.wait(5)

    def tracker_log(self) -> str:
        try:
            with open(os.path.join(self.root, "tracker.log"), encoding="utf-8") as f:
                return f.read()[-4000:]
        except OSError:
            return ""

    def polls(self) -> int:
        try:
            with open(os.path.join(self.test, "poll-count"), encoding="utf-8") as f:
                return int(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    def wait_first_poll(self, before: int = 0) -> None:
        """Wait until the tracker has completed one poll beyond `before`, so its first snapshot exists."""
        deadline = time.monotonic() + POLL_WAIT
        while self.polls() <= before:
            if self.tracker is not None and self.tracker.poll() is not None:
                raise AssertionError("tracker exited:\n" + self.tracker_log())
            if time.monotonic() > deadline:
                raise AssertionError("tracker did not finish its first poll:\n" + self.tracker_log())
            time.sleep(0.02)

    def wait_until(self, fn, what: str = "condition", timeout: float = 15.0):
        """Poll fn() every 50 ms until it returns something truthy, and return that; fail after timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            value = fn()
            if value:
                return value
            if time.monotonic() > deadline:
                raise AssertionError("%s not met in %.0fs:\n%s" % (what, timeout, self.tracker_log()))
            time.sleep(0.05)

    def wait_polls(self, n: int = 2) -> None:
        """Wait until the tracker finishes n more polls (two after a change guarantees one full poll saw it)."""
        target = self.polls() + n
        deadline = time.monotonic() + POLL_WAIT + 5 * n
        while self.polls() < target:
            if self.tracker is not None and self.tracker.poll() is not None:
                raise AssertionError("tracker exited:\n" + self.tracker_log())
            if time.monotonic() > deadline:
                raise AssertionError("tracker did not finish %d polls:\n%s" % (n, self.tracker_log()))
            time.sleep(0.02)

    def settle(self, timeout: float = POLL_WAIT) -> None:
        """After a clock move: wait until a poll that read the new clock has started (`health.last_poll` equals it).
        A poll reads the clock once, at its start, then the facts; without this a fact stamped from the new clock
        can be read by a poll still using the old one. Does nothing when no tracker is running."""
        if self.tracker is None or self.tracker.poll() is not None:
            return
        self.wait_until(lambda: self.api_state()["health"]["last_poll"] == self.now,
                        "a poll at clock %s" % self.now, timeout)

    # -- HTTP
    def get(self, path: str) -> Tuple[int, bytes]:
        try:
            with urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5) as r:
                return r.status, r.read()
        except HTTPError as e:
            return e.code, e.read()

    def get_json(self, path: str) -> Any:
        status, raw = self.get(path)
        if status != 200:
            raise AssertionError("GET %s -> %d %r" % (path, status, raw[:300]))
        return json.loads(raw)

    def post(self, path: str, body: Optional[dict] = None, headers: Optional[dict] = None) -> Tuple[int, Any]:
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        h = {"X-Agent-Tracker": "1", "Content-Type": "application/json"}
        h.update(headers or {})
        req = Request("http://127.0.0.1:%d%s" % (self.port, path), data=data, headers=h, method="POST")
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw.decode("utf-8", "replace")

    def api_state(self) -> dict:
        """The dashboard snapshot (GET /api/state); not `state`, which is the state directory path."""
        return self.get_json("/api/state")

    def session(self, key: str) -> Optional[dict]:
        for row in self.api_state().get("sessions", []):
            if row.get("key") == key:
                return row
        return None

    # -- cleanup
    def close(self) -> None:
        self.stop_tracker()
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(5)
        shutil.rmtree(self.root, ignore_errors=True)


class TrackerCase(unittest.TestCase):
    _MAY_OVERRIDE = ("setUp", "tearDown", "setUpClass", "tearDownClass")

    def __init_subclass__(cls, **kw):
        # A helper named like a unittest.TestCase member (fail, run, id, assertEqual ...) silently changes what
        # the assertions do, so a subclass may not define one. Fails at import, in serial and run.py runs alike.
        super().__init_subclass__(**kw)
        # the class and every plain mixin among its bases (TrackerCase itself and unittest's own classes are exempt)
        for base in cls.__mro__:
            if base is TrackerCase or base is object or base.__module__.startswith("unittest"):
                continue
            clash = sorted(n for n in vars(base) if hasattr(unittest.TestCase, n) and not n.startswith("__")
                           and n not in cls._MAY_OVERRIDE)
            if clash:
                raise TypeError("%s.%s shadows a unittest.TestCase member; rename it" % (base.__name__, ", ".join(clash)))

    def setUp(self):
        self.sb = Sandbox()
        self.addCleanup(self.sb.close)
