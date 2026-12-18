"""The notes agents write for a card (06-model-features.md R-MOD-77): `<state dir>/<key>/release-notes.json` of every session
merged into the tracker's `release-notes.json` under `notes`, and the stored file itself (R-MOD-83).

  load(path) -> (notes, prod, titles)   the stored file read leniently
  Merger(state_dir).merge(notes)        reads the session files whose modification time changed; True when `notes` changed
"""
import math
import os

from . import statedir
from .agentstate import note_reasons
from .fsutil import read_json


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def finite(value):
    """The number as a float when it is a finite JSON number (not a boolean), else None."""
    if not _number(value):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def load(path):
    """(notes, prod, titles) of the stored file; anything of another type counts as empty (R-MOD-83)."""
    data = read_json(path, None)
    data = data if isinstance(data, dict) else {}
    notes, prod, titles = data.get("notes"), data.get("prod"), data.get("titles")
    notes = {k: v for k, v in notes.items() if isinstance(v, dict) and isinstance(v.get("text"), str)} \
        if isinstance(notes, dict) else {}
    prod = {repo: {"ref": e["ref"], "set_at": e["set_at"] if _number(e.get("set_at")) else None}
            for repo, e in (prod.items() if isinstance(prod, dict) else ())
            if isinstance(e, dict) and isinstance(e.get("ref"), str) and e["ref"]}
    titles = {k: {"at": e["at"], "title": e["title"] if isinstance(e.get("title"), str) else ""}
              for k, e in (titles.items() if isinstance(titles, dict) else ()) if isinstance(e, dict) and _number(e.get("at"))}
    return notes, prod, titles


def valid_notes(data):
    """(ticket, text, written_at, epoch) for each note of one session's file that R-SES-40 would accept."""
    if not isinstance(data, dict):
        return
    for ticket, note in data.items():
        if not isinstance(note, dict) or not isinstance(note.get("text"), str):
            continue
        ticket, text = ticket.strip(), note["text"].strip()
        epoch = finite(note.get("epoch"))
        if epoch is None or note_reasons(ticket, text):
            continue
        written = note.get("written_at")
        yield ticket, text, written if isinstance(written, str) else "", epoch


class Merger:
    def __init__(self, state_dir):
        self.state_dir = state_dir
        self.seen = {}                # path -> modification time (ns) of the file as last read

    def merge(self, notes):
        changed = False
        sessions, _prs = statedir.scan_keys(self.state_dir)
        for key in sorted(sessions):
            path = os.path.join(self.state_dir, key, "release-notes.json")
            try:
                stamp = os.stat(path).st_mtime_ns
            except OSError:
                self.seen.pop(path, None)
                continue
            if self.seen.get(path) == stamp:
                continue
            self.seen[path] = stamp
            for ticket, text, written, epoch in valid_notes(read_json(path, None)):
                held = notes.get(ticket)
                if held is not None and finite(held.get("epoch")) is not None and epoch <= finite(held["epoch"]):
                    continue
                notes[ticket] = {"text": text, "written_at": written, "epoch": epoch, "session": key}
                changed = True
        return changed
