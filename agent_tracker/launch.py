"""Re-exec launcher for the Python bin scripts: run under Python 3.15+, or find one and replace this process with it."""
# MUST STAY IMPORTABLE UNDER ANY PYTHON 3: this module (and agent_tracker/__init__.py) is loaded before the version check,
# under whatever Python started the script (for example macOS's 3.9). Write nothing here that needs a newer Python.
import os
import sys

# Candidate list: keep in step with find_python in pick-python.sh.
CANDIDATES = ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3",
              "/opt/homebrew/bin/python3.15", "/usr/local/bin/python3.15")
_PROBE = "import sys; sys.exit(0 if sys.version_info >= (3, 15) else 1)"


def ensure_python():
    if sys.version_info >= (3, 15):
        return
    import subprocess
    for py in (os.environ.get("AGENT_TRACKER_PYTHON", ""),) + CANDIDATES:
        if not py:
            continue
        try:
            if os.access(py, os.X_OK) and subprocess.call(
                    [py, "-c", _PROBE], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
                os.execv(py, [py] + sys.argv)  # same script path and arguments; environment and stdio unchanged
        except OSError:
            continue  # a directory, a non-executable file, a broken shebang: try the next one
    sys.stderr.write("agent-tracker needs Python 3.15 or newer (found %d.%d); install one (brew install python@3.15) "
                     "or set AGENT_TRACKER_PYTHON\n" % sys.version_info[:2])
    sys.exit(1)
