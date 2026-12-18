"""Test mode (R-STO-71 to R-STO-80): AGENT_TRACKER_TEST_DIR gives a fake clock, osascript, ttys and a poll counter.

Test mode is on when the variable is set to a non-empty value. The directory is never checked (R-STO-89). The
variable is read on every call, so a process sees what its environment says now.
"""
import os

ENV_VAR = "AGENT_TRACKER_TEST_DIR"
REAL_OSASCRIPT = "/usr/bin/osascript"


def test_dir():
    """The test directory, or None when test mode is off (unset or empty)."""
    return os.environ.get(ENV_VAR) or None


def read_fake_now():
    """The float in `<dir>/now`, or None when test mode is off or the file is missing/unreadable/not a number
    (R-STO-72); the text goes through float(), so `1e9`, `+1772532000` and surrounding whitespace are numbers."""
    d = test_dir()
    if d is None:
        return None
    try:
        with open(os.path.join(d, "now"), encoding="utf-8") as f:
            value = float(f.read())
    except (OSError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")):  # nan/inf parse but do nothing sensible: unspecified
        return None
    return value


def osascript_path():
    """The program a notification runs: `<dir>/bin/osascript` in test mode, else /usr/bin/osascript (R-STO-73)."""
    d = test_dir()
    return os.path.join(d, "bin", "osascript") if d else REAL_OSASCRIPT


def tty_path(tty_name):
    """Where a tab-title write for the terminal `ttysNNN` goes: a plain file `<dir>/dev/<name>` in test mode, else
    `/dev/<name>`. Only the caller decides whether a name is writable at all (`ttys` + 3 or more digits, R-STO-74)."""
    d = test_dir()
    return os.path.join(d, "dev", tty_name) if d else os.path.join("/dev", tty_name)


def write_tty(tty_name, data):
    """Write `data` (bytes) to a terminal. In test mode it is appended to `<dir>/dev/<name>`, creating `dev/`;
    otherwise it is written to the real device."""
    path = tty_path(tty_name)
    if test_dir():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab") as f:
            f.write(data)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)


def bump_poll_count():
    """After every completed poll (failed ones too, R-STO-75/76) add 1 to `<dir>/poll-count`; a no-op when test mode
    is off (R-STO-77). The file is replaced whole through `poll-count.tmp`. Errors propagate (R-STO-89)."""
    d = test_dir()
    if d is None:
        return
    path = os.path.join(d, "poll-count")
    try:
        with open(path, encoding="utf-8") as f:
            count = int(f.read().strip())
    except (OSError, ValueError):
        count = 0
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(count + 1))
    os.replace(tmp, path)
