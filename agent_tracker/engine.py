"""The engine: the per-session state of every session and the step that runs for each of them at every poll.

Structure (all of it runs inside the Tracker's poll, see poll.py):

  collect (unlocked)  each registered collector (`add_collector`) reads its harness's facts and returns a
                      `Collection`; they are kept in `ctx.data["collections"][name]`.
  step    (locked)    for every session a collection read: build a `Step` and run the session phases in order
                      (`Engine.phases`, extended with `add_phase`). Sessions are `Session` objects in `engine.sessions`.
                      A phase that wants something done outside the lock (a notification, a tab title, a work-log entry)
                      appends an `Action` with `step.act(kind, **data)`; notify.send_poll (the act phase) sends the
                      alerts among `ctx.data["actions"]`.
  persist (locked)    each session's tracker.json is written when it differs from what the engine holds.
  publish             the snapshot contributor in rows.py builds `sessions` and `waiting_count`.

A session that is new at this poll is only added to `engine.sessions` once its step has not raised, so a failing poll
leaves no trace of it (R-ENG-99). Sessions whose harness collection failed or whose facts could not be read keep the last
facts they had and are not stepped (R-ENG-86, R-ENG-103).
"""
import os

from . import alerts, archive, collect_claude, collect_opencode, commands, digest, handoff, lifecycle, notify, rows, tabs, worklog
from .fsutil import read_json, write_json
from .log import log
from .memory import Memory
from .session import Session
from .statedir import scan_keys


class Action:
    """Something a step decided to do outside the engine lock: `kind` names it, `key` the session, `data` is plain."""

    def __init__(self, kind, key, **data):
        self.kind, self.key, self.data = kind, key, data


class Step:
    """One session at one poll, as the phases see it.

    session, obs      the Session and this poll's Observation of it
    ctx, now, config, calendar   the poll's context, clock, settings and business calendar
    first             True at the session's first sight
    was_done          the session was already done when this poll began
    state, since      the state and wait start the engine acts on: they start as the facts' own and an earlier phase may
                      change them (the background wait of R-ENG-31 ff. makes a running session count as waiting)
    new_wait          a wait began at this poll (set by the `wait` phase)
    wait_ended        a wait ended at this poll (set by `wait`)
    waited            business seconds waited so far, None when not waiting (set by `wait`)
    """

    def __init__(self, engine, ctx, session, obs, first):
        self.engine, self.ctx, self.session, self.obs, self.first = engine, ctx, session, obs, first
        self.now, self.config, self.calendar = ctx.now, ctx.config, ctx.calendar
        self.state, self.since = obs.state, obs.since
        self.was_done = session.mem.lifecycle == "done"   # done before this poll (R-ENG-85: it does not take `ended`)
        self.new_wait = self.wait_ended = False
        self.waited = None

    def act(self, kind, **data):
        self.ctx.data["actions"].append(Action(kind, self.session.key, **data))


class Engine:
    def __init__(self, tracker):
        self.tracker = tracker
        self.age_out_errors = set()         # archive failures already written to tracker.log
        self.sessions = {}                  # key -> Session; guarded by tracker.lock
        self.collectors = []                # (name, fn(ctx) -> Collection)
        self.phases = []                    # (name, fn(step))
        self.add_collector("cc", collect_claude.collect)
        self.add_collector("oc", collect_opencode.collect)
        self.archived_since_collect = set()   # keys archived since this poll's collect began: their observations are stale
        self.oc_health = {"oc_reachable": True, "oc_error": ""}   # R-SES-81, R-SES-82: set by the step of each poll
        self.oc_logged_reason = None        # the unreachable reason last written to tracker.log (R-SES-81, R-SES-126)
        self.worklog = handoff.WorkLog()    # where the work-log stage attaches (handoff.py)
        for name, fn in (("files", lifecycle.files), ("done_request", lifecycle.done_request),
                         ("wait", lifecycle.wait), ("first_sight", lifecycle.first_sight), ("finish", lifecycle.finish)):
            self.add_phase(name, fn)
        self.add_phase("background", alerts.background, before="wait")
        self.add_phase("restart", alerts.restart, after="wait")
        self.add_phase("wake", alerts.wake, after="restart")
        self.add_phase("alerts", alerts.alerts, after="first_sight")
        tracker.on_startup(self.load)
        tracker.on_poll("collect", self.collect)
        tracker.on_poll("step", self.step)
        tracker.on_poll("act", notify.send_poll)
        tracker.on_poll("act", self.deliver_worklog, locked=True)
        tracker.on_poll("persist", self.persist)
        tracker.contribute_snapshot(rows.contributor(self))
        tracker.contribute_snapshot(lambda snapshot, ctx: snapshot["health"].update(self.oc_health))
        tracker.on_request_snapshot(rows.finalise_waits(tracker))
        self.tabs = tabs.Tabs(self)      # terminal tab labels: its own poll hooks (tabs.py)
        commands.register(self)
        worklog.register(self)           # the work-log writer attaches before the first poll (worklog.py)
        digest.register(tracker)         # the monthly digest reminder (digest.py); its act runs after notify's

    # -- extension points
    def add_collector(self, name, fn):
        """Register `fn(ctx) -> Collection` as the collector of harness `name` (the key prefix, `cc` or `oc`). Runs
        unlocked in the collect phase and must not touch engine state."""
        self.collectors.append((name, fn))

    def add_phase(self, name, fn, before=None, after=None):
        """Register `fn(step)` as a session phase: at the end, or just before/after the phase named `before`/`after`."""
        index = len(self.phases)
        anchor = before or after
        if anchor is not None:
            names = [existing for existing, _fn in self.phases]
            if anchor not in names:
                raise ValueError("no session phase named %r (phases: %s)" % (anchor, ", ".join(names)))
            index = names.index(anchor) + (0 if before else 1)
        self.phases.insert(index, (name, fn))

    def session(self, key):
        """The Session held for `key`, or None (also for an archived one: check `.archived`)."""
        return self.sessions.get(key)

    def save(self, session):
        """Write the session's tracker.json now if it differs from what is on disk (R-STO-14). Commands call this, with
        the lock held, before they answer (R-ENG-46)."""
        if session.archived:
            return
        folder = session.folder(self.tracker.state_dir)
        if not os.path.isdir(folder):
            return
        path = os.path.join(folder, "tracker.json")
        held = session.mem.to_json()
        if read_json(path, None) != held:
            write_json(path, held)

    def known_keys(self):
        """The session keys the POST pipeline answers 404 against: every one held and not archived (R-STO-26)."""
        return {k for k, s in self.sessions.items() if not s.archived}

    # -- startup (R-STO-81, R-ENG-88)
    def load(self, tracker):
        """Read every session folder's tracker.json once. A folder holding one is a session the tracker already knew; its
        facts are read now so that it has a row before the first poll ends. Folders without a usable one are met at the
        first poll."""
        sessions, _prs = scan_keys(self.tracker.state_dir)
        for key in sorted(sessions):
            data = read_json(os.path.join(self.tracker.state_dir, key, "tracker.json"), None)
            if not isinstance(data, dict):
                continue
            session = Session(key, Memory.from_json(data))
            if not session.archived:
                observe = collect_claude.observe if key.startswith("cc-") else collect_opencode.observe
                try:
                    session.obs = observe(self.tracker.state_dir, key)
                except Exception:
                    session.obs = None
            self.sessions[key] = session
        self.tracker.set_known_keys(self.known_keys(), self.tracker.known_pr_keys())

    # -- the poll
    def collect(self, ctx):
        with self.tracker.lock:
            self.archived_since_collect.clear()
        ctx.data["collections"] = {}
        ctx.data["actions"] = []
        ctx.data["worklog"] = handoff.Batch()
        for name, fn in self.collectors:
            ctx.data["collections"][name] = fn(ctx)

    def step(self, ctx):
        oc = ctx.data["collections"].get("oc")
        if oc is not None and oc.ok:
            self.oc_health = {"oc_reachable": oc.info["oc_reachable"], "oc_error": oc.info["oc_error"]}
        for name, collection in ctx.data["collections"].items():
            if not collection.ok:
                continue
            for key, obs in collection.observations.items():
                session = self.sessions.get(key)
                if (session is not None and session.archived) or key in self.archived_since_collect:
                    continue          # archived (a button, or aging) after this poll's collect read it
                first = session is None          # nothing held for this folder: first sight (R-ENG-10)
                if obs.stale:
                    # facts frozen (R-ENG-64/102): only title and summary follow the files and the log lines are
                    # still taken; no phase runs
                    if session is not None and session.obs is not None:
                        session.obs.title, session.obs.summary = obs.title, obs.summary
                        handoff.take_lines(self, ctx.data["worklog"], session)
                    continue
                if first:
                    session = Session(key)
                    session.mem.first_seen = ctx.now
                session.obs = obs
                step = Step(self, ctx, session, obs, first)
                for _name, fn in self.phases:
                    fn(step)
                self.sessions[key] = session
        self.age_out(ctx.now, ctx.config.done_retention_hours)
        self.tracker.set_known_keys(self.known_keys(), self.tracker.known_pr_keys())

    def age_out(self, now, retention_hours):
        """R-ENG-41: a done session leaves when `retention_hours` of wall-clock time have passed since `done_at`. Every
        session is looked at, also those whose facts can no longer be read, whose harness failed to collect or whose
        facts are frozen (R-ENG-64, R-ENG-86)."""
        for session in list(self.sessions.values()):
            mem = session.mem
            if mem.lifecycle == "done" and mem.done_at is not None and now - mem.done_at >= retention_hours * 3600:
                try:
                    archive.archive_session(self, session, now)
                except OSError as exc:       # one session that will not move must not stop the poll or the others
                    message = "could not archive %s: %s" % (session.key, exc)
                    if message not in self.age_out_errors:
                        self.age_out_errors.add(message)
                        log(message)

    def deliver_worklog(self, ctx):
        """Act phase (locked): the poll went through, so what it collected for the work log is handed over."""
        self.worklog.deliver(self, ctx.data["worklog"])

    def persist(self, ctx):
        for session in self.sessions.values():
            self.save(session)
