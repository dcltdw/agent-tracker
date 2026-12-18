# Sourced by install.sh, uninstall.sh and bin/pr-reminder-test: sets PYTHON to the first of $AGENT_TRACKER_PYTHON, /opt/homebrew/bin/python3,
# /usr/local/bin/python3, /usr/bin/python3 that is executable and reports Python 3.15 or newer (R-INS-01, R-INS-03).

find_python() {
    local candidate
    for candidate in "${AGENT_TRACKER_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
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
        echo "Python 3.15 or newer is needed. macOS includes one with the Xcode Command Line Tools."
        if xcode-select -p >/dev/null 2>&1; then
            echo "Install Python 3.15+ (for example: brew install python)."
        else
            xcode-select --install >/dev/null 2>&1
            echo "A dialog should have opened: click Install and wait for it to finish."
        fi
        printf 'Press Enter when done (Ctrl-C to quit) '
        read -r _ </dev/tty || exit 1
    done
}
