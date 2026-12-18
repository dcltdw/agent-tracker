# Sourced by install.sh, uninstall.sh and bin/pr-reminder-test: sets PYTHON to the first of $AGENT_TRACKER_PYTHON, /opt/homebrew/bin/python3,
# /usr/local/bin/python3, /usr/bin/python3, /opt/homebrew/bin/python3.15, /usr/local/bin/python3.15 that is executable and reports Python 3.15 or newer (R-INS-01, R-INS-03).
# The Python bin scripts (agent-state, briefing, standup) carry the same candidate list in their re-exec launcher: keep them in step.

find_python() {
    local candidate
    for candidate in "${AGENT_TRACKER_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3 \
        /opt/homebrew/bin/python3.15 /usr/local/bin/python3.15; do
        [ -n "$candidate" ] && [ -x "$candidate" ] || continue
        if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 15) else 1)' >/dev/null 2>&1; then
            PYTHON=$candidate
            return 0
        fi
    done
    return 1
}

pick_python() {
    until find_python; do
        echo "Python 3.15 or newer is needed. The Xcode Command Line Tools do not include one."
        echo "Install Python 3.15+ from Homebrew (brew install python@3.15) or python.org."
        printf 'Press Enter when done (Ctrl-C to quit) '
        read -r _ </dev/tty || exit 1
    done
}
