"""Edits of Claude Code's settings.json: the tracker's hooks and the terminal-title env entry (R-INS-42 to R-INS-48,
R-INS-84, R-INS-98), and the command line `python3 -m agent_tracker.install_config add|remove ...`."""
import copy
import json
import os
import stat
import sys

from .fsutil import write_atomic

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "SessionEnd")
ENV_KEY = "CLAUDE_CODE_DISABLE_TERMINAL_TITLE"
USAGE = "usage: install_config.py add|remove <settings.json> <cc-hook path> <python path> [--no-env]"


class SettingsError(Exception):
    """The settings cannot be edited; the message is what the installer reports."""


def dump_settings(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def load_settings(path):
    """The parsed settings object, or raise SettingsError (missing/unreadable/not JSON/not an object)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as exc:
        raise SettingsError("cannot read %s: %s" % (path, exc.strerror or exc))
    except (ValueError, RecursionError):
        raise SettingsError("%s is not a JSON object" % path)
    if not isinstance(data, dict):
        raise SettingsError("%s is not a JSON object" % path)
    return data


def save_settings(path, data, mode=None):
    """Write by replacement; an existing file keeps its permission bits, a new one gets 0600 (R-INS-43, R-INS-101)."""
    if mode is None:
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
        except OSError:
            mode = 0o600
    write_atomic(os.path.realpath(path), dump_settings(data), mode)   # through a link: a dotfiles link stays a link


def _handlers(group):
    inner = group.get("hooks") if isinstance(group, dict) else None
    return inner if isinstance(inner, list) else []


def _args(handler):
    args = handler.get("args") if isinstance(handler, dict) else None
    return args if isinstance(args, list) else []


def _is_other_tracker_hook(handler, hook):
    args = _args(handler)
    first = args[0] if args else None
    return (isinstance(first, str) and first.endswith("/bin/cc-hook") and "agent-tracker" in first and first != hook)


def _strip(data, matches):
    """Drop the handlers `matches` accepts from the seven events (and groups and events left empty); True when anything went."""
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in EVENTS:
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            handlers = _handlers(group)
            kept = [h for h in handlers if not matches(h)]
            if len(kept) == len(handlers):
                kept_groups.append(group)
                continue
            changed = True
            if kept:
                group["hooks"] = kept
                kept_groups.append(group)
        if len(kept_groups) != len(groups):
            changed = True
        if kept_groups:
            hooks[event] = kept_groups
        elif groups:
            del hooks[event]
    return changed


def remove_older_hooks(data, hook):
    """R-INS-48: the tracker's hook entries that point at another path."""
    return _strip(data, lambda h: _is_other_tracker_hook(h, hook))


def remove_title_env(data):
    """R-INS-46: the env entry while it is still "1" (and `env` when that empties it)."""
    env = data.get("env")
    if isinstance(env, dict) and env.get(ENV_KEY) == "1":
        del env[ENV_KEY]
        if not env:
            del data["env"]
        return True
    return False


def check_env(data):
    """R-INS-47: with the title entry wanted, `env` must be absent or an object."""
    if "env" in data and not isinstance(data["env"], dict):
        raise SettingsError('settings.json "env" is not an object')


def add_hooks(data, hook, python):
    """R-INS-42/44: append the tracker's group to each of the seven events that has no handler naming `hook`."""
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SettingsError('settings.json "hooks" is not an object')
    changed = False
    for event in EVENTS:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise SettingsError('settings.json "hooks.%s" is not a list' % event)
        if any(hook in _args(h) for g in groups for h in _handlers(g)):
            continue
        handler = {"type": "command", "command": python, "args": [hook]}
        if event != "SessionStart":
            handler["async"] = True
        groups.append({"hooks": [handler]})
        changed = True
    return changed


def add_title_env(data):
    """R-INS-45: the entry, unless the key already has a value."""
    env = data.setdefault("env", {})
    if ENV_KEY in env:
        return False
    env[ENV_KEY] = "1"
    return True


def add_all(data, hook, python, with_env, early_write=None):
    """All the edits of `add` on `data` in memory; raises SettingsError (data may be half edited, nothing is written).
    Returns True when changed. `early_write(data)` is called only on the R-INS-102 path: the title entry is wanted, `env`
    is not an object, and older hooks were already removed; it writes them before the refusal is raised."""
    changed = remove_older_hooks(data, hook)
    if with_env:
        try:
            check_env(data)
        except SettingsError:
            if changed and early_write:
                early_write(data)
            raise
    changed = add_hooks(data, hook, python) or changed
    if with_env:
        changed = add_title_env(data) or changed
    else:
        env = data.get("env")
        if isinstance(env, dict):
            changed = remove_title_env(data) or changed
    return changed


def remove_all(data, hook, include_other_trackers=False):
    """Everything `remove` takes out: handlers naming `hook` (and, for uninstall.sh, other agent-tracker hooks), the env entry."""
    def matches(h):
        return hook in _args(h) or (include_other_trackers and _is_other_tracker_hook(h, hook))
    changed = _strip(data, matches)
    if changed and isinstance(data.get("hooks"), dict) and not data["hooks"]:
        del data["hooks"]
    return remove_title_env(data) or changed


def main(argv):
    flags = [a for a in argv if a == "--no-env"]
    rest = [a for a in argv if a != "--no-env"]
    if (len(rest) != 4 or rest[0] not in ("add", "remove") or len(argv) - len(rest) > 1
            or any(a.startswith("--") for a in rest)):
        sys.stderr.write(USAGE + "\n")
        return 2
    verb, path, hook, python = rest
    try:
        data = load_settings(path)
        before = copy.deepcopy(data)
        if verb == "add":
            add_all(data, hook, python, not flags)
        else:
            remove_all(data, hook)
    except SettingsError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    if data == before:
        print("unchanged")
        return 0
    try:
        save_settings(path, data)
    except OSError as exc:
        sys.stderr.write("error: %s\n" % (exc.strerror or exc))
        return 1
    print("changed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
