"""Where data lives (R-STO-01 to R-STO-06, R-STO-08): app root, state dir, work-log dir, version."""
import json
import os

ENV_STATE_DIR = "AGENT_TRACKER_STATE_DIR"
ENV_WORKLOG_DIR = "AGENT_TRACKER_WORKLOG_DIR"
# AGENT_TRACKER_HOME is for the installer only: nothing here reads it (R-STO-06).


def app_root():
    """The real path (symlinks resolved) of the directory that holds tracker.py (R-STO-05)."""
    return os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def clean_dir(text):
    """Trim surrounding whitespace, then expand a leading `~` to $HOME, in that order (R-STO-03). A relative path
    stays relative."""
    return os.path.expanduser(text.strip())


def _local_json_value(key):
    """The string value of `key` in `<app root>/local.json`, or None when the file or the value is unusable (R-STO-04)."""
    try:
        with open(os.path.join(app_root(), "local.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    value = data.get(key)
    if isinstance(value, str) and value.strip():
        return value
    return None


def _resolve(env_name, local_key, default_leaf):
    value = os.environ.get(env_name)
    if not value:  # unset or empty
        value = _local_json_value(local_key)
    if value is None:
        return os.path.join(os.path.expanduser("~"), ".agent-tracker", default_leaf)
    return clean_dir(value)


def state_dir():
    """The state directory (R-STO-01): env, else local.json `state_dir`, else ~/.agent-tracker/states."""
    return _resolve(ENV_STATE_DIR, "state_dir", "states")


def worklog_dir():
    """The work-log directory (R-STO-02): env, else local.json `worklog_dir`, else ~/.agent-tracker/worklog."""
    return _resolve(ENV_WORKLOG_DIR, "worklog_dir", "worklog")


def version():
    """The trimmed content of `<app root>/VERSION`, or `dev` when missing, unreadable or blank (R-STO-08)."""
    try:
        with open(os.path.join(app_root(), "VERSION"), encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, ValueError):
        return "dev"
    return text or "dev"


def expand_user_path(text):
    """A configured path with a leading `~` expanded to $HOME (claude_path, acli_path, initiative files)."""
    return os.path.expanduser(text)
