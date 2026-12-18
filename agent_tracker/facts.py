"""The facts of a session as the tracker reads them now (R-STO-32), plus what agents wrote beside them.

`Observation` is one poll's reading of one session: the tolerant `facts.json` fields (raw values: a `since` that is not
a number is not caught here, it fails the poll later, R-ENG-97), the dashboard `title` and `summary`, and the finish
request of `done.json`. A collector builds one per session per poll; the engine keeps the last one a session had.
"""
import os
from dataclasses import dataclass
from datetime import datetime

from .fsutil import read_json


@dataclass(slots=True)
class Observation:
    key: str
    harness: str = ""
    state: str = "waiting"        # running, waiting, ended or gone (anything else is shown as it is, R-ENG-30)
    kind: object = "turn-ended"
    since: object = None          # epoch seconds the state began; None: the poll's clock
    dir: object = ""
    prompt: object = ""
    needs: object = ""
    updated: object = None
    viewed: object = None
    pid: object = None
    pid_start: object = ""
    title_off: bool = False       # only a JSON true counts
    title: str = ""
    summary: str = ""
    done_request: float | None = None   # epoch of a finish request (done.json), None when there is none
    stale: bool = False           # facts could not be refreshed: only title and summary are taken, the session is not stepped


def parse_facts(key, data):
    """An Observation (without title, summary or done request) from the parsed facts.json object `data`: unknown keys
    are ignored and a missing key takes its default (R-STO-32)."""
    return Observation(
        key=key, harness=data.get("harness", ""), state=data.get("state", "waiting"),
        kind=data.get("kind", "turn-ended"), since=data.get("since"), dir=data.get("dir", ""),
        prompt=data.get("prompt", ""), needs=data.get("needs", ""), updated=data.get("updated"),
        viewed=data.get("viewed"), pid=data.get("pid"), pid_start=data.get("pid_start", ""),
        title_off=data.get("title_off") is True)


def read_text(path):
    """The text of a small agent-written file, `""` when it is missing or unreadable."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def collapse(text):
    """Whitespace runs become one space and the edges go."""
    return " ".join(text.split())


def read_summary(folder):
    """`summary.txt` with surrounding whitespace removed, read afresh at every poll (R-SES-44)."""
    return read_text(os.path.join(folder, "summary.txt")).strip()


def read_title_file(folder):
    """The non-blank text of `title.txt` (whitespace collapsed, cut to 80 characters, the cut not trimmed), else
    None (R-SES-43, R-ENG-50)."""
    text = collapse(read_text(os.path.join(folder, "title.txt")))
    return text[:80] if text else None


def read_done_request(folder, allow_ts):
    """The date of a finish request in `done.json` (R-SES-45): its `epoch` when that is a JSON number, else, when
    `allow_ts` (Claude Code), its `ts` read as ISO 8601 (an offset-less one as local time); None when there is no
    request or it has neither."""
    data = read_json(os.path.join(folder, "done.json"), None)
    if not isinstance(data, dict):
        return None
    epoch = data.get("epoch")
    if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
        return float(epoch)
    ts = data.get("ts")
    if allow_ts and isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts).timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return None
