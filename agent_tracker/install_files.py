"""What the installer puts on disk: tool lookup, the app copy, background carry-over, the bundled sound, skills and the
OpenCode plugin link (R-INS-13 to R-INS-23, R-INS-38, R-INS-49 to R-INS-59)."""
import os
import re
import shutil
import time

APP_COPY_SKIPS = ("__pycache__", ".git", ".superpowers", "dist", "tests", "local.json")
BACKGROUNDS = ("background.png", "background.jpg", "background.jpeg", "background.webp", "background.gif")
SOUND_EXTS = ("aiff", "aif", "wav", "caf")
MARKER = ".installed-by-agent-tracker"
SKILLS = ("agent-state", "worklog-digest")


def home():
    return os.path.expanduser("~")


def tool_dirs():
    h = home()
    return [os.path.join(h, ".local", "bin"), os.path.join(h, ".opencode", "bin"), "/opt/homebrew/bin", "/usr/local/bin"]


def is_executable_file(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_tool(name):
    """The full path of `name`: on PATH first, else in the usual install folders (Interfaces, "Outside tools")."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and is_executable_file(os.path.join(d, name)):
            return os.path.join(d, name)
    for d in tool_dirs():
        if is_executable_file(os.path.join(d, name)):
            return os.path.join(d, name)
    return None


def stamp():
    return time.strftime("%Y%m%d-%H%M%S")


def unique_path(path):
    """`path`, or `path-2`, `path-3`... when taken, so a second run in the same second never touches the first's backup."""
    candidate, n = path, 1
    while os.path.lexists(candidate):
        n += 1
        candidate = "%s-%d" % (path, n)
    return candidate


def backup_copy(path, tag):
    """Copy `path` (bytes and permissions) to `<path>.<tag>-<stamp>`; returns the new path."""
    dest = unique_path("%s.%s-%s" % (path, tag, stamp()))
    shutil.copy2(path, dest)
    return dest


def local_json_dirs(app):
    """(state_dir, worklog_dir) from `<app>/local.json` (R-STO-04), each None when unusable."""
    import json
    from .paths import clean_dir
    try:
        with open(os.path.join(app, "local.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    out = []
    for key in ("state_dir", "worklog_dir"):
        v = data.get(key)
        out.append(clean_dir(v) if isinstance(v, str) and v.strip() else None)
    return tuple(out)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _copy_tree(source, dest, ancestors=(), root=None, dest_real=None):
    """Copy a folder: entries named in APP_COPY_SKIPS left out at any depth, permission bits kept (folders always
    owner-writable, so a read-only source can still be removed later), a link copied as the file or folder it points
    to, a dangling link left out (shutil.copytree tests relative link targets against the cwd). A folder link is not
    followed when it points back to an ancestor, outside the source root, or at a folder holding the destination.
    Folder stats are set after the children (a read-only source works)."""
    real = os.path.realpath(source)
    if root is None:
        root = real
    os.makedirs(dest)
    if dest_real is None:
        dest_real = os.path.realpath(dest)
    for name in sorted(os.listdir(source)):
        if name in APP_COPY_SKIPS:
            continue
        src, dst = os.path.join(source, name), os.path.join(dest, name)
        if os.path.isdir(src):
            target = os.path.realpath(src)
            if os.path.islink(src) and (not _inside(target, root) or _inside(dest_real, target)):
                continue
            if target not in ancestors + (real,):
                _copy_tree(src, dst, ancestors + (real,), root, dest_real)
        elif os.path.isfile(src):
            shutil.copy2(src, dst)
    shutil.copystat(source, dest)
    os.chmod(dest, os.stat(dest).st_mode | 0o700)


def remove_path(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def copy_app(source, tracker_home, moved):
    """R-INS-13/14/16/18: build `app.new`, rename the old `app` to `app.prev`, rename `app.new` into place.
    Returns (app, previous or None)."""
    app = os.path.join(tracker_home, "app")
    new, prev = app + ".new", app + ".prev"
    os.makedirs(tracker_home, exist_ok=True)
    remove_path(new)
    remove_path(prev)
    _copy_tree(source, new)
    if moved:
        import json
        text = json.dumps({"state_dir": os.path.join(tracker_home, "states"),
                           "worklog_dir": os.path.join(tracker_home, "worklog")}, indent=2) + "\n"
        with open(os.path.join(new, "local.json"), "w", encoding="utf-8") as f:
            f.write(text)
    previous = None
    if os.path.lexists(app):
        os.rename(app, prev)
        previous = prev
    os.rename(new, app)
    return app, previous


def restore_app(app, previous):
    """R-INS-19: delete the new copy and put the previous one back exactly as it was."""
    remove_path(app)
    if previous:
        os.rename(previous, app)


def picture_in(folder):
    """R-INS-107: the first of the five names that is a file (a link to a file counts) in `folder`, else None.
    The one test the background question and the carry-over (R-INS-21, R-INS-23) share."""
    for name in BACKGROUNDS:
        if os.path.isfile(os.path.join(folder, name)):
            return name
    return None


def carry_background(app, previous, carry=True):
    """R-INS-21 to R-INS-23 (`carry` false: R-INS-108, the picture was removed), then delete `app.prev`."""
    if carry and picture_in(app) is None:
        name = picture_in(previous)
        if name:
            try:
                shutil.copyfile(os.path.join(previous, name), os.path.join(app, name))   # a link: copied as a file
            except OSError:
                pass
    shutil.rmtree(previous, ignore_errors=True)


def install_sound(app):
    """R-INS-38: the bundled `notification.<ext>` becomes ~/Library/Sounds/agent-tracker-notification.<ext>. Returns
    the printed line or None."""
    for ext in SOUND_EXTS:
        src = os.path.join(app, "notification." + ext)
        if os.path.isfile(src):
            folder = os.path.join(home(), "Library", "Sounds")
            os.makedirs(folder, exist_ok=True)
            for other in SOUND_EXTS:
                if other != ext:
                    try:
                        os.unlink(os.path.join(folder, "agent-tracker-notification." + other))
                    except OSError:
                        pass
            dest = os.path.join(folder, "agent-tracker-notification." + ext)
            shutil.copyfile(src, dest)
            return "Notification sound: copied notification.%s to %s" % (ext, dest)
    return None


def list_sound_names():
    """R-INS-37, R-INS-105: names of the sound files of ~/Library/Sounds, then /System/Library/Sounds."""
    names = []
    for folder in (os.path.join(home(), "Library", "Sounds"), "/System/Library/Sounds"):
        try:
            entries = sorted(os.listdir(folder), key=os.fsencode)
        except OSError:
            continue
        for entry in entries:
            for ext in SOUND_EXTS:
                if entry.lower().endswith("." + ext):
                    name = entry[:-(len(ext) + 1)]
                    if name and name not in names:
                        names.append(name)
                    break
    return names


# --- skills

def skill_is_ours(path, app):
    """R-INS-53: holds the marker, or is a link into this app or into any `agent-tracker/skill/` folder."""
    if os.path.islink(path):
        target = os.readlink(path)
        real = os.path.realpath(path)
        app_real = os.path.realpath(app)
        for t, a in ((target, app), (real, app_real)):
            if t == a or t.startswith(a.rstrip("/") + "/") or "agent-tracker/skill/" in t + "/":
                return True
        return False
    return os.path.isfile(os.path.join(path, MARKER))


class UnfilledPlaceholders(RuntimeError):
    pass


def render_template(text, values):
    """R-INS-49, R-INS-55: replace every @NAME@ (capitals and underscores) with its value."""
    out = re.sub(r"@([A-Z_]+)@", lambda m: values.get(m.group(1), m.group(0)), text)
    left = re.findall(r"@([A-Z_]+)@", out)
    if left:
        raise UnfilledPlaceholders("unfilled placeholders: %s" % ", ".join(sorted(set(left))))
    return out


def install_skill(name, app, values, skills_dir):
    """Returns the line to print and an optional note."""
    path = os.path.join(skills_dir, name)
    existed = os.path.lexists(path)
    if existed and not skill_is_ours(path, app):
        line = "Skill %s: skipped: %s exists and is not ours" % (name, path)
        return line, line
    with open(os.path.join(app, "skill", name, "SKILL.md.in"), encoding="utf-8") as f:
        rendered = render_template(f.read(), values)
    if os.path.islink(path):
        os.unlink(path)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(rendered)
    with open(os.path.join(path, MARKER), "w"):
        pass
    return "Skill %s: %s" % (name, "updated" if existed else "installed"), None


# --- OpenCode plugin

def plugin_link_path():
    return os.path.join(home(), ".config", "opencode", "plugins", "agent-tracker")


def link_plugin(app):
    """R-INS-56 to R-INS-58. Returns (line, note)."""
    link = plugin_link_path()
    target = os.path.join(app, "opencode-plugin")
    if os.path.islink(link):
        current = os.readlink(link)
        if current == target:
            return "OpenCode plugin: already linked", None
        if "agent-tracker" in current:
            os.unlink(link)
        else:
            return _plugin_not_ours(link)
    elif os.path.lexists(link):
        return _plugin_not_ours(link)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.symlink(target, link)
    return "OpenCode plugin: linked " + link, None


def _plugin_not_ours(link):
    return ("OpenCode plugin: %s exists and is not ours; left alone" % link,
            "OpenCode plugin was not linked: %s already exists" % link)


def plugin_link_is_ours(link, app):
    """R-INS-57 as the uninstaller reads it."""
    if not os.path.islink(link):
        return False
    current = os.readlink(link)
    return current == os.path.join(app, "opencode-plugin") or "agent-tracker" in current
