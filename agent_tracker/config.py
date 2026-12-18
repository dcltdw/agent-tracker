"""config.json: every key, its default, its validation and fallback (R-STO-37 to R-STO-70).

`load_config(state_dir)` always returns a Config: a missing, corrupt or non-object file gives every default, unknown
keys are ignored, and a value of the wrong type is ignored so the key keeps its *default* (R-STO-39). Later tasks read
settings from the Config object, never from raw JSON. The tracker calls load_config at the start of every poll
(R-STO-40) and keeps the first reading of `port` and `backfill_days` (R-STO-41).
"""
import json
import os
import re
from typing import NamedTuple, Tuple

from . import paths


class TimeOfDay(NamedTuple):
    hour: int
    minute: int

    @property
    def text(self):
        """Zero-padded `HH:MM` (what `standup.recap_time` reports)."""
        return "%02d:%02d" % (self.hour, self.minute)

    @property
    def minutes(self):
        return self.hour * 60 + self.minute


class Window(NamedTuple):
    """The working window as written in `workday`: no range or order check (R-STO-45). Counting business time with an
    hour or minute out of range raises ValueError (quirk), see workcal."""
    start_hour: int
    start_minute: int
    end_hour: int
    end_minute: int


DEFAULT_WINDOW = Window(9, 0, 17, 0)
DEFAULT_WORKDAYS = (0, 1, 2, 3, 4)
DEFAULT_STANDUP_DAYS = (0, 1, 3)
FALLBACK_TIME = TimeOfDay(4, 0)  # an unparseable time string means 04:00 (R-STO-51, R-STO-53, R-STO-54)

_TIME = re.compile(r"(\d{1,2}):(\d\d)$")
_WINDOW = re.compile(r"(\d{1,2}):(\d\d)\s*[-–]\s*(\d{1,2}):(\d\d)$")
_JIRA_PROJECT = re.compile(r"[A-Z][A-Z0-9]+$")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_time_of_day(text):
    """`H:MM` or `HH:MM` (hour < 24, minute < 60, surrounding spaces allowed) as a TimeOfDay, else None."""
    m = _TIME.match(text.strip())
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None
    return TimeOfDay(hour, minute)


def _time_key(raw, default):
    """A time-of-day key: a non-string is wrong-typed (the default); an unparseable string means 04:00."""
    if not isinstance(raw, str):
        return default
    return parse_time_of_day(raw) or FALLBACK_TIME


def _window(raw):
    if not isinstance(raw, str):
        return DEFAULT_WINDOW
    m = _WINDOW.match(raw.strip())
    if not m:
        return DEFAULT_WINDOW
    return Window(*(int(g) for g in m.groups()))


def _weekday_list(raw, default, allow_bool):
    if not isinstance(raw, list) or not raw:
        return default
    days = []
    for d in raw:
        if isinstance(d, bool):
            if not allow_bool:
                return default
            d = int(d)
        elif not isinstance(d, int):
            return default
        if not 0 <= d <= 6:
            return default
        days.append(d)
    return tuple(days)


def _jira_projects(raw):
    if not isinstance(raw, list):
        return ()
    out = []
    for entry in raw:
        if isinstance(entry, str):
            name = entry.strip().upper()
            if _JIRA_PROJECT.match(name):
                out.append(name)
    return tuple(out)


def _prompt_rules(raw):
    if not isinstance(raw, list):
        return ()
    return tuple(e.strip() for e in raw if isinstance(e, str) and e.strip())


def _initiatives(raw):
    """Tuple of (name, file) pairs, both trimmed, `~` in file expanded."""
    if not isinstance(raw, list):
        return ()
    out = []
    for e in raw:
        if not isinstance(e, dict):
            continue
        name, file = e.get("name"), e.get("file")
        if isinstance(name, str) and name.strip() and isinstance(file, str) and file.strip():
            out.append((name.strip(), paths.expand_user_path(file.strip())))
    return tuple(out)


def _release_repos(raw):
    if not isinstance(raw, list):
        return ()
    out = []
    for e in raw:
        if isinstance(e, dict) and isinstance(e.get("repo"), str):
            repo = e["repo"].strip()
            if _REPO.match(repo) and repo not in out:
                out.append(repo)
    return tuple(out)


def _string_list(raw):
    if isinstance(raw, list) and all(isinstance(e, str) for e in raw):
        return tuple(raw)
    return ()


class Config(NamedTuple):
    port: int | float = 47823                    # R-STO-90 checks it at startup, not here
    poll_seconds: float = 5
    workday: Window = DEFAULT_WINDOW
    workdays: Tuple[int, ...] = DEFAULT_WORKDAYS
    federal_holidays: bool = True
    reminder_business_hours: float = 1
    hourly_reminders: bool = True
    orphan_business_hours: float = 8
    done_retention_hours: float = 24
    backfill_days: float = 7
    notification_sound: str = "Glass"
    background_wait_minutes: float = 30
    approval_ci_wait_minutes: float = 90
    gh_poll_seconds: float = 120
    gh_host: str = "github.com"
    pr_watch: bool = True
    pr_repos_last: Tuple[str, ...] = ()    # as written; compare with a PR's repo without regard to case (R-STO-59)
    digest_reminder: bool = True
    tab_titles: bool = True
    opencode: bool = True
    briefing: bool = True
    briefing_time: TimeOfDay = TimeOfDay(4, 0)
    briefing_model: str = "claude-opus-5-5"
    briefing_initiatives: Tuple[Tuple[str, str], ...] = ()   # (name, file) in priority order
    briefing_timeout_seconds: float = 300
    claude_path: str = ""
    standup_recap: bool = True
    standup_days: Tuple[int, ...] = DEFAULT_STANDUP_DAYS
    standup_time: TimeOfDay = TimeOfDay(11, 0)
    standup_recap_time: TimeOfDay = TimeOfDay(10, 45)
    standup_jira_projects: Tuple[str, ...] = ()
    acli_path: str = ""
    epic_cache_days: float = 7
    prompt_rules: Tuple[str, ...] = ()     # trimmed, non-blank; the prompts add the `- ` bullet
    release_notes: Tuple[str, ...] = ()    # repos with a "Not yet in prod" card, in order, once each


_BOOLS = ("federal_holidays", "hourly_reminders", "pr_watch", "digest_reminder", "tab_titles", "opencode", "briefing",
          "standup_recap")
_NUMBERS = ("port", "poll_seconds", "reminder_business_hours", "orphan_business_hours", "done_retention_hours",
            "backfill_days", "background_wait_minutes", "approval_ci_wait_minutes", "gh_poll_seconds",
            "briefing_timeout_seconds", "epic_cache_days")
_STRINGS = ("notification_sound", "gh_host", "briefing_model", "claude_path", "acli_path")


def parse_config(data):
    """Config from the parsed content of config.json (any value: a non-object gives all defaults)."""
    if not isinstance(data, dict):
        data = {}
    defaults = Config()
    values = {}
    for name in _BOOLS:
        if isinstance(data.get(name), bool):
            values[name] = data[name]
    for name in _NUMBERS:
        if _is_number(data.get(name)):
            values[name] = data[name]
    for name in _STRINGS:
        if isinstance(data.get(name), str):
            values[name] = data[name]
    values["workday"] = _window(data.get("workday"))
    values["workdays"] = _weekday_list(data.get("workdays"), DEFAULT_WORKDAYS, allow_bool=True)
    values["standup_days"] = _weekday_list(data.get("standup_days"), DEFAULT_STANDUP_DAYS, allow_bool=False)
    values["briefing_time"] = _time_key(data.get("briefing_time"), defaults.briefing_time)
    values["standup_time"] = _time_key(data.get("standup_time"), defaults.standup_time)
    values["standup_recap_time"] = _time_key(data.get("standup_recap_time"), defaults.standup_recap_time)
    values["standup_jira_projects"] = _jira_projects(data.get("standup_jira_projects"))
    values["prompt_rules"] = _prompt_rules(data.get("prompt_rules"))
    values["briefing_initiatives"] = _initiatives(data.get("briefing_initiatives"))
    values["release_notes"] = _release_repos(data.get("release_notes"))
    values["pr_repos_last"] = _string_list(data.get("pr_repos_last"))
    return Config(**values)


def load_config(state_dir):
    """Read `<state dir>/config.json` (R-STO-37): any failure to read or parse it gives every default."""
    try:
        with open(os.path.join(state_dir, "config.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        data = None
    return parse_config(data)
