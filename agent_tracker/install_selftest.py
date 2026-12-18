"""The self-test: a hook run, a CLI run and a tracker start against throwaway directories (R-INS-07 to R-INS-12)."""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid


def _clip(text):
    return repr(text[:120])


def _env(base):
    env = dict(os.environ)
    for name in ("AGENT_TRACKER_TEST_DIR", "AGENT_TRACKER_HOME", "AGENT_TRACKER_PYTHON"):
        env.pop(name, None)
    env.update({"HOME": os.path.join(base, "home"), "AGENT_TRACKER_STATE_DIR": os.path.join(base, "state"),
                "AGENT_TRACKER_WORKLOG_DIR": os.path.join(base, "worklog"), "PATH": "/usr/bin:/bin"})
    return env


def _hook_check(app, env, session, scratch, state):
    event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": session, "cwd": scratch,
             "transcript_path": os.path.join(scratch, "transcript.jsonl")}
    try:
        p = subprocess.run([sys.executable, os.path.join(app, "bin", "cc-hook")], input=json.dumps(event),
                           capture_output=True, text=True, env=env, cwd=scratch, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return "hook: could not run bin/cc-hook: %s" % exc
    if "Agent-tracker key: `cc-%s`" % session not in p.stdout:
        return "hook: SessionStart printed no session key (stdout %s, stderr %s)" % (_clip(p.stdout), _clip(p.stderr))
    return None


def _cli_check(app, env, session, scratch, state):
    try:
        p = subprocess.run([sys.executable, os.path.join(app, "bin", "agent-state"), "title", "cc-" + session,
                            "self-test"], capture_output=True, text=True, env=env, cwd=scratch, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return "cli: could not run bin/agent-state: %s" % exc
    if p.returncode != 0:
        return "cli: agent-state title exited %d: %s" % (p.returncode, (p.stderr or p.stdout)[:120].strip())
    try:
        with open(os.path.join(state, "cc-" + session, "title.txt"), encoding="utf-8") as f:
            title = f.read().strip()
    except (OSError, ValueError):
        title = None
    if title != "self-test":
        return "cli: title.txt reads %r, expected 'self-test'" % (title,)
    return None


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _health(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:%d/api/health" % port, timeout=1) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _same_dir(a, b):
    return isinstance(a, str) and os.path.realpath(a) == os.path.realpath(b)


def _tracker_check(app, env, state, base):
    port = _free_port()
    with open(os.path.join(state, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"port": port, "pr_watch": False, "briefing": False, "standup_recap": False, "tab_titles": False,
                   "digest_reminder": False}, f)
    try:
        proc = subprocess.Popen([sys.executable, os.path.join(app, "tracker.py")], env=env, cwd=base,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        return "tracker: no /api/health answer within 10 s (exit None; %s)" % exc
    try:
        answer, deadline = None, time.monotonic() + 10
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            answer = _health(port)
            if answer is not None:
                break
            time.sleep(0.1)
        if answer is None:
            return "tracker: no /api/health answer within 10 s (exit %s)" % (proc.poll(),)
        if not _same_dir(answer.get("state_dir"), state):
            return "tracker: /api/health reports state_dir %r, expected %r" % (answer.get("state_dir"), state)
        if proc.poll() is not None:
            return "tracker: exited on its own with code %s" % proc.returncode
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            return "tracker: still running 5 s after SIGTERM"
        return None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def run_self_test(app):
    """The failure messages (empty when everything passed), in the order hook, cli, tracker. Every check runs."""
    base = tempfile.mkdtemp(prefix="agent-tracker-selftest-")
    try:
        for name in ("home", "state", "worklog", "scratch"):
            os.mkdir(os.path.join(base, name))
        env, state, scratch = _env(base), os.path.join(base, "state"), os.path.join(base, "scratch")
        session = uuid.uuid4().hex
        failures = [_hook_check(app, env, session, scratch, state), _cli_check(app, env, session, scratch, state),
                    _tracker_check(app, env, state, base)]
        return [f for f in failures if f]
    finally:
        shutil.rmtree(base, ignore_errors=True)
