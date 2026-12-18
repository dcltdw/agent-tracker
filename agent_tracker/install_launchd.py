"""The launchd agent and the dashboard check (R-INS-60 to R-INS-68, R-INS-83, R-INS-104)."""
import json
import os
import subprocess
import time
import urllib.request

LABEL = "local.agent-tracker"
DEFAULT_PORT = 47823


def plist_path():
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", LABEL + ".plist")


def _esc(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_plist(python, app, state_dir):
    home = os.path.expanduser("~")
    log = os.path.join(state_dir, "tracker.log")
    path = ":".join([os.path.join(home, ".local", "bin"), os.path.join(home, ".opencode", "bin"),
                     "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    tracker = os.path.join(app, "tracker.py")
    comment = "Rendered by the installer: %s, %s, %s, %s, %s are filled in." % (python, tracker, app, log, home)
    return """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- %s -->
<plist version="1.0">
<dict>
  <key>Label</key><string>%s</string>
  <key>ProgramArguments</key>
  <array>
    <string>%s</string>
    <string>%s</string>
  </array>
  <key>WorkingDirectory</key><string>%s</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>%s</string>
  </dict>
  <key>StandardOutPath</key><string>%s</string>
  <key>StandardErrorPath</key><string>%s</string>
</dict>
</plist>
""" % (_esc(comment).replace("--", "- -"), LABEL, _esc(python), _esc(tracker), _esc(app), _esc(path), _esc(log), _esc(log))


def run_tool(*argv):
    """Run an outside tool found by bare name; no input. True when it exits 0."""
    try:
        return subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def stop_agent():
    """R-INS-64/65: bootout, then wait (up to 10 s) while `print` still succeeds."""
    domain = "gui/%d/%s" % (os.getuid(), LABEL)
    run_tool("launchctl", "bootout", domain)
    deadline = time.monotonic() + 10
    while run_tool("launchctl", "print", domain):
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)


def install_agent(python, app, state_dir, write_private):
    """Returns (line, note). `write_private(path, text)` writes by replacement with mode 0600."""
    plist = plist_path()
    os.makedirs(os.path.dirname(plist), exist_ok=True)
    new = plist + ".new"
    write_private(new, render_plist(python, app, state_dir))
    if not run_tool("plutil", "-lint", new):
        try:
            os.unlink(new)
        except OSError:
            pass
        return ("launchd: the rendered plist did not pass plutil -lint; kept the existing one and did not start",
                "The launchd agent was not (re)started: the rendered plist failed plutil -lint, so %s is unchanged" % plist)
    os.replace(new, plist)
    stop_agent()
    uid = os.getuid()
    ok = run_tool("launchctl", "bootstrap", "gui/%d" % uid, plist)
    if not ok:
        time.sleep(1)
        ok = run_tool("launchctl", "bootstrap", "gui/%d" % uid, plist)
    if ok:
        return "launchd: started " + LABEL, None
    return ("launchd: launchctl bootstrap failed",
            "The launchd agent did not start; try: launchctl bootstrap gui/%d %s" % (uid, plist))


def config_port(cfg):
    port = cfg.get("port")
    return port if isinstance(port, int) and not isinstance(port, bool) else DEFAULT_PORT


def dashboard_ok(port, state_dir):
    """R-INS-67: ask /api/health every 0.5 s for up to 15 s; a JSON object with our state_dir passes, any other fails."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 15
    while True:
        try:
            with opener.open("http://127.0.0.1:%d/api/health" % port, timeout=2) as r:
                data = json.loads(r.read().decode("utf-8"))
        except (OSError, ValueError, UnicodeError):
            data = None
        if isinstance(data, dict):
            sd = data.get("state_dir")
            return isinstance(sd, str) and os.path.realpath(sd) == os.path.realpath(state_dir)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)
