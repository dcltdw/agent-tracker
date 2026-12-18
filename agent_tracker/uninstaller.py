"""uninstall.sh's program: takes exactly the tracker's own entries out again (R-INS-83 to R-INS-89)."""
import argparse
import copy
import os
import sys

from . import install_config as ic
from . import install_files as files
from .install_launchd import plist_path, stop_agent
from .install_ui import say


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write(self.format_usage())
        sys.stderr.write("uninstall.sh: error: %s\n" % message)
        sys.exit(2)


def parse_args(argv):
    p = _Parser(prog="uninstall.sh", usage="uninstall.sh [--no-launchd] [-h]", allow_abbrev=False,
                description="Remove the agent tracker's hooks, skills, plugin link, sound and launchd agent.")
    p.add_argument("--no-launchd", action="store_true", help="leave launchd and the plist alone")
    return p.parse_args(argv)


def remove_launchd():
    plist = plist_path()
    stop_agent()
    if os.path.lexists(plist):
        os.unlink(plist)
        say("launchd: removed " + plist)


def remove_hooks(app):
    settings = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    if not os.path.lexists(settings):
        return
    try:
        data = ic.load_settings(settings)
    except ic.SettingsError:
        say("Hooks: %s is not a JSON object; left alone" % settings)
        return
    original = copy.deepcopy(data)
    backup = files.backup_copy(settings, "bak-agent-tracker")
    from .installer import tracker_home
    for folder in dict.fromkeys([app, os.path.join(tracker_home()[0], "app")]):    # the link-resolved and the installed spelling
        ic.remove_all(data, os.path.join(folder, "bin", "cc-hook"), include_other_trackers=True)
    if data == original:
        os.unlink(backup)
        say("Hooks: none found")
        return
    ic.save_settings(settings, data)
    say("Hooks: removed; backup at " + backup)


def remove_skills(app):
    skills = os.path.join(os.path.expanduser("~"), ".claude", "skills")
    for name in files.SKILLS:
        path = os.path.join(skills, name)
        if os.path.lexists(path) and files.skill_is_ours(path, app):
            files.remove_path(path)
            say("Skill %s: removed" % name)


def remove_plugin(app):
    link = files.plugin_link_path()
    if files.plugin_link_is_ours(link, app):
        os.unlink(link)
        say("OpenCode plugin: removed")
    elif os.path.lexists(link):
        say("OpenCode plugin: %s is not ours; left alone" % link)


def remove_sounds():
    folder = os.path.join(os.path.expanduser("~"), "Library", "Sounds")
    for ext in files.SOUND_EXTS:
        path = os.path.join(folder, "agent-tracker-notification." + ext)
        if os.path.lexists(path):
            os.unlink(path)
            say("Notification sound: removed " + path)


def main(argv, app):
    args = parse_args(argv)
    if not args.no_launchd:
        remove_launchd()
    remove_hooks(app)
    remove_skills(app)
    remove_plugin(app)
    remove_sounds()
    from .installer import tracker_home
    th, _moved = tracker_home()
    say()
    say("Uninstalled. Your data is in %s (delete it yourself if you want it gone)." % th)
    installed = os.path.join(th, "app")
    if os.path.exists(installed):
        say("To remove the program files too, run:  rm -rf " + installed)
    return 0
