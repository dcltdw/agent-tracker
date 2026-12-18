"""Terminal tab labels (R-ENG-67 to R-ENG-80, R-ENG-93, R-ENG-94, R-ENG-100, R-ENG-101).

A poll touches the tabs in three places, each where its cost belongs:

  collect (unlocked)  `ps -o tty=` for every session that could have a tab, with the answers kept per process
                      (R-ENG-74): the result is `ctx.data["tab_ttys"]`, key -> terminal name. A failed Claude Code
                      collection yields no terminals at all and empties the kept answers (R-ENG-93).
  step (locked)       who is live, who owns a shared tab, the numbers (stored in each session's memory) and the plan of
                      writes: `ctx.data["tab_writes"]`, a list of `(kind, key, tty, label)` with kind `label`, `clear` or
                      `forget` (drop the record of a tab another session now owns, without writing it).
  act (unlocked)      the writes themselves; what has been written (and so what an unchanged label is) is learnt here.

`Tabs` keeps its own memory (what was written where, the kept `ps` answers, the failures already logged). Only the poll
thread touches it, so it needs no lock; it lives only while the tracker runs (R-ENG-94).
"""
import re
import subprocess

from . import testmode
from .collect_claude import PS_TIMEOUT
from .log import log

TTY_NAME = re.compile(r"ttys[0-9]{3,}", re.ASCII)
DOTS = {"running": "\U0001F535", "waiting": "\U0001F7E1", "quiet": "⚪"}   # blue, yellow, white (R-ENG-68)
EMPTY = ""


def osc_title(label):
    """The bytes that set a tab's title: `ESC ] 0 ; <label> ESC \\` (R-ENG-68); the empty title clears it."""
    return b"\x1b]0;" + label.encode("utf-8") + b"\x1b\\"


def _is_pid(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class Tabs:
    def __init__(self, engine):
        self.engine = engine
        self.answers = {}      # (pid, pid_start) -> the terminal name `ps` printed (R-ENG-74)
        self.written = {}      # key -> (tty, label) last written successfully
        self.logged = set()    # failure messages already logged (R-ENG-75)
        tracker = engine.tracker
        tracker.on_poll("collect", self.collect)       # registered after the engine's: its collections exist
        tracker.on_poll("step", self.step)
        tracker.on_poll("act", self.act)

    # -- collect (unlocked)
    def probe(self, pid, pid_start):
        """The terminal of a process, from the kept answer or from `ps`; None when `ps` gave no answer (not kept)."""
        known = (pid, pid_start)
        if known in self.answers:
            return self.answers[known]
        try:
            out = subprocess.run(["ps", "-o", "tty=", "-p", str(pid)], capture_output=True, text=True,
                                 stdin=subprocess.DEVNULL, timeout=PS_TIMEOUT, errors="replace")
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        answer = out.stdout.strip() if out.returncode == 0 else ""
        if not answer:
            return None
        self.answers[known] = answer
        return answer

    def collect(self, ctx):
        ttys = ctx.data["tab_ttys"] = {}
        cc = ctx.data["collections"].get("cc")
        if cc is None or not cc.ok:
            self.answers.clear()
            return
        if ctx.config.tab_titles is not True:
            return
        seen = set()
        for key, obs in cc.observations.items():
            if _is_pid(obs.pid):
                seen.add((obs.pid, obs.pid_start))
            if obs.state in ("running", "waiting") and _is_pid(obs.pid) and obs.title_off:
                tty = self.probe(obs.pid, obs.pid_start)
                if tty is not None and TTY_NAME.fullmatch(tty):
                    ttys[key] = tty
        for known in [k for k in self.answers if k not in seen]:
            del self.answers[known]

    # -- step (locked)
    def step(self, ctx):
        sessions = {k: s for k, s in self.engine.sessions.items() if not s.archived}
        candidates = {k: t for k, t in ctx.data["tab_ttys"].items() if k in sessions}
        order = lambda key: (sessions[key].mem.first_seen, key)          # noqa: E731  (R-ENG-70)
        owners = {}                                                       # tty -> the newest session on it (R-ENG-73)
        for key in sorted(candidates, key=order):
            owners[candidates[key]] = key
        live = sorted((k for k, t in candidates.items() if owners[t] == k), key=order)
        taken, fresh = set(), []
        for key in live:                                                  # R-ENG-69, R-ENG-101
            number = sessions[key].mem.tab_no
            if number is None or number in taken:
                fresh.append(key)
            else:
                taken.add(number)
        for key in fresh:                                                 # R-ENG-70
            number = 1
            while number in taken:
                number += 1
            taken.add(number)
            sessions[key].mem.tab_no = number
        for key, session in sessions.items():
            if key not in candidates or owners[candidates[key]] != key:
                session.mem.tab_no = None
        writes = ctx.data["tab_writes"] = []
        for key in live:
            session = sessions[key]
            writes.append(("label", key, candidates[key], self.label(session)))
        for key, (tty, _label) in self.written.items():
            if key not in live or candidates[key] != tty:                 # no longer there: clear unless owned (R-ENG-73)
                if tty not in owners:
                    writes.append(("clear", key, tty, EMPTY))
                else:
                    writes.append(("forget", key, tty, EMPTY))

    @staticmethod
    def label(session):
        mem, state = session.mem, session.obs.state
        dot = DOTS[state] if state in DOTS and mem.lifecycle == "active" and not mem.parked else DOTS["quiet"]
        return "%s %d" % (dot, mem.tab_no)

    # -- act (unlocked)
    def act(self, ctx):
        for kind, key, tty, label in ctx.data.get("tab_writes", []):
            if kind == "forget":
                self._forget(key, tty)
                continue
            if kind == "label" and self.written.get(key) == (tty, label):
                continue                                                  # R-ENG-71
            ok = self.write(tty, label)
            if kind == "clear":
                self._forget(key, tty)                                    # never tried again (R-ENG-100)
            elif ok:
                self.written[key] = (tty, label)

    def _forget(self, key, tty):
        """Drop the record of `tty` for `key` (not the record of the tab the session has moved to meanwhile)."""
        if self.written.get(key, (None,))[0] == tty:
            del self.written[key]

    def write(self, tty, label):
        try:
            testmode.write_tty(tty, osc_title(label))
            return True
        except Exception as exc:
            detail = getattr(exc, "strerror", None) or str(exc)
            message = "tab title write to %s failed: %s: %s" % (tty, type(exc).__name__, detail)
            if message not in self.logged:
                self.logged.add(message)
                log(message)
            return False
