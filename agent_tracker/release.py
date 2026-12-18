"""The "Not yet in prod" cards (06-model-features.md R-MOD-69 to R-MOD-83).

  startup             `Release.load`: reads `release-notes.json` (notes, prod refs, Jira titles) leniently (R-MOD-83)
  collect (unlocked)  when a comparison is due (R-MOD-73): `gh` for each repository with a ref, then the Jira titles of its
                      tickets (`release_compare`, `release_titles`); the answers go to `ctx.data["release"]`
  step (locked)       merge the agents' notes (`release_notes`), apply the answers (a stale one is dropped, R-MOD-81)
  persist (locked)    write `release-notes.json` when notes, a ref or titles changed
  POST /api/release-notes/prod   `Release.set_ref` (R-MOD-70, R-MOD-71)
  snapshot            `release_notes`: one card per listed repository (R-MOD-78, R-MOD-79)
"""
import os
import re
from typing import NamedTuple, Optional

from . import clock, release_notes
from .fsutil import write_json
from .log import log
from .release_compare import Compared, compare
from .release_titles import Titles
from .server import error_response, json_response

REF_CHARS = re.compile(r"[A-Za-z0-9._/-]+")
REF_ERROR = "the ref may hold only letters, digits and . _ / -"


class Card:
    """What is known of one repository since its ref was set (guarded by tracker.lock)."""
    def __init__(self):
        self.generation = 0
        self.error = ""
        self.checked_at = None
        self.result: Optional[Compared] = None      # the last good comparison of this ref


class Job(NamedTuple):
    repo: str
    ref: str
    generation: int


class Answer(NamedTuple):
    job: Job
    compared: Compared


def ref_error(ref):
    """The refusal of a trimmed ref (R-MOD-71), or None."""
    if not ref:
        return "the ref is empty"
    if len(ref) > 100:
        return "the ref is longer than 100 characters"
    if (not REF_CHARS.fullmatch(ref) or ".." in ref or "//" in ref or ref[0] in "/-" or ref.endswith("/")):
        return REF_ERROR
    return None


class Release:
    def __init__(self, tracker):
        self.tracker = tracker
        self.path = os.path.join(tracker.state_dir, "release-notes.json")
        self.notes, self.prod, self.titles = {}, {}, {}      # the three members of the file; guarded by tracker.lock
        self.cards = {}                                       # repo -> Card
        self.next_due = 0.0                                   # clock time of the next comparison (R-MOD-73)
        self.branches = {}                                    # repo -> default branch (poll thread only, R-MOD-72)
        self.merger = release_notes.Merger(tracker.state_dir)
        self.dirty = False

    def card_of(self, repo):
        return self.cards.setdefault(repo, Card())

    # -- startup (R-MOD-83)
    def load(self, tracker):
        self.notes, self.prod, self.titles = release_notes.load(self.path)

    # -- the poll
    def collect(self, ctx):
        ctx.data["release"] = None
        config = ctx.config
        with self.tracker.lock:
            if ctx.now < self.next_due:
                return
            jobs = [Job(repo, self.prod[repo]["ref"], self.card_of(repo).generation)
                    for repo in config.release_notes if repo in self.prod]
            if not jobs:
                return
            self.next_due = ctx.now + config.gh_poll_seconds
            titles = dict(self.titles)
        asking = Titles(config, titles, ctx.now)
        answers = []
        for job in jobs:
            compared = compare(config.gh_host, job.repo, job.ref, self.branches, config.standup_jira_projects)
            if not compared.error:
                asking.ask([t.key for t in compared.tickets])
            answers.append(Answer(job, compared))
        ctx.data["release"] = (answers, asking.stamped)

    def step(self, ctx):
        if self.merger.merge(self.notes):
            self.dirty = True
        found = ctx.data.get("release")
        if not found:
            return
        answers, stamped = found
        if stamped:
            self.titles.update(stamped)
            self.dirty = True
        for answer in answers:
            card = self.card_of(answer.job.repo)
            if card.generation != answer.job.generation:
                continue                                   # the ref was changed meanwhile (R-MOD-81)
            if answer.compared.error:
                card.error = answer.compared.error         # the last good result stays (R-MOD-80)
            else:
                card.error, card.checked_at, card.result = "", ctx.now, answer.compared

    def persist(self, ctx):
        if self.dirty:
            self.write()

    def write(self):
        try:
            write_json(self.path, {"notes": self.notes, "prod": self.prod, "titles": self.titles})
        except OSError as exc:
            log("release notes write failed: %r" % (exc,))
            return False
        self.dirty = False
        return True

    # -- POST /api/release-notes/prod (R-MOD-70, R-MOD-71)
    def set_ref(self, req, _key, _action, body):
        repo, ref = body.get("repo"), body.get("ref")
        if not isinstance(repo, str) or not isinstance(ref, str):
            return error_response(400, "repo and ref must be strings")
        tracker = self.tracker
        with tracker.lock:
            if repo not in tracker.config.release_notes:
                return error_response(404, "%s is not in release_notes" % repo)
            ref = ref.strip()
            problem = ref_error(ref)
            if problem:
                return error_response(400, problem)
            previous = self.prod.get(repo)
            self.prod[repo] = {"ref": ref, "set_at": clock.now()}
            if not self.write():
                if previous is None:
                    del self.prod[repo]
                else:
                    self.prod[repo] = previous
                return error_response(500, "command failed: release-notes.json could not be written")
            card = self.card_of(repo)
            card.generation += 1
            card.error, card.checked_at, card.result = "", None, None
            self.next_due = 0.0
            tracker.publish_snapshot()
        return json_response(200, {"ok": True})

    # -- the snapshot (R-MOD-78, R-MOD-79)
    def contribute(self, snapshot, ctx):
        config = ctx.config if ctx else self.tracker.config
        snapshot["release_notes"] = [self._card(repo) for repo in config.release_notes]

    def _title(self, ticket):
        entry = self.titles.get(ticket.key)
        title = entry.get("title") if entry else None
        return title if isinstance(title, str) and title else ticket.subject

    def _card(self, repo):
        held = self.prod.get(repo)
        card = self.card_of(repo)
        name, ref = repo.rpartition("/")[2], held["ref"] if held else ""
        done = card.result
        tickets = []
        for ticket in (done.tickets if done else ()):
            note = self.notes.get(ticket.key)
            tickets.append({"key": ticket.key, "title": self._title(ticket), "note": note["text"] if note else "",
                            "reverted": ticket.reverted})
        out = {"repo": repo, "name": name, "ref": ref, "set_at": held["set_at"] if held else None,
               "checked_at": card.checked_at, "error": card.error, "branch": done.branch if done else "",
               "loaded": done is not None, "tickets": tickets, "maintenance": done.maintenance if done else 0,
               "truncated": done.truncated if done else False, "copy": ""}
        if done:
            out["copy"] = _copy(name, ref, done.branch, tickets, done.maintenance, done.truncated)
        return out


def _copy(name, ref, branch, tickets, maintenance, truncated):
    if not tickets and not maintenance:
        return "%s: prod (%s) is up to date with %s" % (name, ref, branch)
    lines = ["%s: not yet in prod (prod at %s)" % (name, ref)]
    for t in tickets:
        lines.append("%s  %s%s" % (t["key"], t["title"], ": " + t["note"] if t["note"] else ""))
    if maintenance:
        lines.append("+ %d maintenance update%s" % (maintenance, "" if maintenance == 1 else "s"))
    if truncated:
        lines.append("(older commits not listed)")
    return "\n".join(lines)


def register(tracker):
    release = Release(tracker)
    tracker.release = release
    tracker.on_startup(release.load)
    tracker.on_poll("collect", release.collect, locked=False)
    tracker.on_poll("step", release.step)
    tracker.on_poll("persist", release.persist)
    tracker.contribute_snapshot(release.contribute)
    tracker.router.post_keyed("release-notes", release.set_ref)
    return release
