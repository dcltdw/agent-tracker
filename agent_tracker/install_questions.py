"""The installer's questions and the new `config.json` content (R-INS-26 to R-INS-37)."""
import re

from .install_files import list_sound_names
from .install_ui import ask_text, ask_yes_no, say

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_WORKDAY = "09:00-17:00"
DEFAULT_DAYS = "Mon,Tue,Thu"
DEFAULT_TIME = "11:00"


def parse_time(text):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text.strip(), re.ASCII)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("expected a time like 09:30, got '%s'" % text.strip())
    return int(m.group(1)), int(m.group(2))


def parse_workday(text):
    parts = text.split("-")
    if len(parts) != 2:
        raise ValueError("expected a range like 09:00-17:00, got '%s'" % text)
    start, end = parse_time(parts[0]), parse_time(parts[1])
    if start >= end:
        raise ValueError("the workday must start before it ends")
    return "%02d:%02d-%02d:%02d" % (start + end)


def parse_time_text(text):
    return "%02d:%02d" % parse_time(text)


def parse_days(text):
    days = []
    for part in text.split(","):
        name = part.strip()
        if name.lower() not in DAY_NAMES:
            raise ValueError("unknown day '%s' (use Mon,Tue,...)" % name)
        n = DAY_NAMES.index(name.lower())
        if n not in days:
            days.append(n)
    return days


def parse_jira_projects(text):
    keys = []
    for part in text.split(","):
        key = part.strip()
        if not key:
            continue
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]+", key, re.ASCII):
            raise ValueError("'%s' is not a Jira project key" % key)
        keys.append(key.upper())
    return keys


def recap_time(standup_time):
    """The standup time minus 15 minutes, wrapping past midnight (R-INS-34)."""
    h, m = parse_time(standup_time)
    total = (h * 60 + m - 15) % (24 * 60)
    return "%02d:%02d" % (total // 60, total % 60)


def default_sound(existing, names):
    """R-INS-37: the name offered, or "" for `none`."""
    configured = existing.get("notification_sound")
    if configured == "":
        return ""
    if isinstance(configured, str) and configured in names:
        return configured
    for candidate in ("agent-tracker-notification", "Glass"):
        if candidate in names:
            return candidate
    return ""


def ask_sound(existing, names):
    default = default_sound(existing, names)

    def parse(answer):
        if answer.strip().lower() == "none":
            return ""
        for name in names:
            if name.lower() == answer.strip().lower():
                return name
        raise ValueError("no sound called '%s'" % answer.strip())
    say("Notification sounds: %s, or none for silent." % ", ".join(names))
    return ask_text("Notification sound", default or "none", parse)


def default_config_values(existing, opencode_found):
    """What `--yes` stores when nothing is kept (R-INS-27, R-INS-34): `opencode` is on when OpenCode is found."""
    names = list_sound_names()
    return {"workday": DEFAULT_WORKDAY, "pr_watch": True, "tab_titles": True, "opencode": opencode_found,
            "briefing": True,
            "standup_recap": True, "digest_reminder": True, "standup_jira_projects": [],
            "standup_days": parse_days(DEFAULT_DAYS), "standup_time": DEFAULT_TIME,
            "notification_sound": default_sound(existing, names)}


def ask_all(existing, opencode_found):
    """R-INS-28: every question, in order. Returns (answers dict in config order, install_plugin bool)."""
    a = {}
    a["workday"] = ask_text("Working hours", DEFAULT_WORKDAY, parse_workday)
    host = existing.get("gh_host")
    host = host if isinstance(host, str) else "github.com"
    a["gh_host"] = ask_text("GitHub host", host, lambda s: s)
    say("The PR watcher watches your open pull requests on %s and alerts you when they need attention." % a["gh_host"])
    a["pr_watch"] = ask_yes_no("Turn on the PR watcher?")
    a["tab_titles"] = ask_yes_no("Let the tracker set your terminal tab titles from each session's title?")
    a["opencode"] = ask_yes_no("Track OpenCode sessions?", default=opencode_found)
    say("The morning briefing makes one Opus call each business day at 04:00 on your Claude account.")
    a["briefing"] = ask_yes_no("Turn on the morning briefing?")
    a["standup_recap"] = ask_yes_no("Turn on the standup recap?")
    if a["standup_recap"]:
        a["standup_days"] = ask_text("Standup days", DEFAULT_DAYS, parse_days)
        a["standup_time"] = ask_text("Standup time", DEFAULT_TIME, parse_time_text)
        a["standup_jira_projects"] = ask_text("Jira projects to group by epic, comma-separated, blank for none", "",
                                              parse_jira_projects)
    else:
        a["standup_jira_projects"] = []
    a["digest_reminder"] = ask_yes_no("Remind you each month to write the work-log digest?")
    a["notification_sound"] = ask_sound(existing, list_sound_names())
    return a, a["opencode"] and opencode_found


def build_config(existing, answers, asked, port):
    """R-INS-34: the new config from the existing one and the answers; new keys follow the existing ones in this order."""
    cfg = dict(existing)
    order = ["gh_host", "workday", "pr_watch", "tab_titles", "opencode", "briefing", "standup_recap",
             "digest_reminder",
             "standup_jira_projects"]
    for key in order:
        if key in answers and (key != "gh_host" or asked):
            cfg[key] = answers[key]
    if answers.get("standup_recap"):
        cfg["standup_days"] = answers["standup_days"]
        cfg["standup_time"] = answers["standup_time"]
        cfg["standup_recap_time"] = recap_time(answers["standup_time"])
    cfg["notification_sound"] = answers["notification_sound"]
    if port is not None:
        cfg["port"] = port
    return cfg

