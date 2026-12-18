"""The PR watcher (05-pr-watcher.md): ask `gh` for the user's open PRs, keep a record per PR, publish `prs`, `banner` and
`pr_health`.

  collect (unlocked)  when a gh poll is due (R-PRW-34), ask `gh` (`ghpoll.poll`): the answer goes to `ctx.data["pr"]`
  step    (locked)    apply a complete answer: begin, keep and end each PR's records (`prrecords.advance`), drop the PRs
                      that are gone, or note a failure; first alerts and reminders are queued as Actions in `ctx.data["actions"]` (`prnotify`)
  persist (locked)    write each PR's tracker.json when it changed, move the folders of the gone PRs under `.archive`
  snapshot            `prs`, `banner` and `pr_health`; the request-time finaliser fills each entry's `business_seconds`
"""
import copy
import os

from . import archive, business, prdismiss, prnotify
from .fsutil import read_json, write_json
from .ghpoll import poll
from .log import log
from .prrecords import advance
from .prstate import PrState
from .statedir import scan_keys

GROUPS = ("approved", "changes", "ci_failed", "awaiting", "draft")
BANNER_KINDS = ("approved", "changes", "comments", "ci_failed")
SLOW_POLL_SECONDS = 600          # after three failed polls in a row (R-PRW-34)
FAILURES_BEFORE_SLOW = 3


def group_of(last):
    """R-PRW-37: the first group that fits."""
    if last["ci"] == "failed":
        return "ci_failed"
    if last["draft"]:
        return "draft"
    return last["review"] if last["review"] in ("approved", "changes") else "awaiting"


def _kind_rank(kind):
    return BANNER_KINDS.index(kind) if kind in BANNER_KINDS else len(BANNER_KINDS)


def order_key(repos_last):
    """The sort key of R-PRW-39 for (repo, number): the whole `<owner>/<name>` without regard to case, then the number,
    with the repositories of `pr_repos_last` after all others, in the order the list names them."""
    rank = {}
    for index, name in enumerate(repos_last):
        rank.setdefault(name.lower(), index)

    def key(repo, number):
        lowered = repo.lower()
        return (0, 0, lowered, number) if lowered not in rank else (1, rank[lowered], lowered, number)
    return key


class PrWatcher:
    def __init__(self, tracker):
        self.tracker = tracker
        self.prs = {}                 # key -> PrState; guarded by tracker.lock
        self.seed = True              # the next complete poll is a seed poll (R-PRW-28)
        self.next_poll = 0.0          # clock time of the next gh poll (R-PRW-34)
        self.failures = 0             # polls in a row that failed or were incomplete
        self.ok, self.error, self.last_poll = True, "", None      # pr_health (R-PRW-45)
        self.archive_errors = set()   # archive failures already written to tracker.log
        self.logged_error = None      # the failure text last written to tracker.log (R-PRW-31)
        self.gone = []                # keys whose folders the persist phase moves to .archive
        tracker.on_startup(self.load)
        tracker.on_poll("collect", self.collect)
        tracker.on_poll("step", self.step)
        tracker.on_poll("persist", self.persist)
        tracker.contribute_snapshot(self.contribute)
        tracker.on_request_snapshot(self.finalise)
        prdismiss.register(self)

    # -- startup (R-STO-81, R-PRW-27, R-PRW-35)
    def load(self, tracker):
        """Read every PR folder's tracker.json once. A folder without one that is a JSON object is not known."""
        _sessions, folders = scan_keys(tracker.state_dir)
        for key in sorted(folders):
            data = read_json(os.path.join(tracker.state_dir, key, "tracker.json"), None)
            if isinstance(data, dict):
                self.prs[key] = PrState.from_json(key, data)
        self._set_known_keys()

    def _set_known_keys(self):
        self.tracker.set_known_keys(self.tracker.known_session_keys(), set(self.prs))

    # -- the poll
    def collect(self, ctx):
        """Unlocked: `gh` may take its 30 seconds here without holding up a button (R-PRW-07)."""
        ctx.data["pr"] = None
        if ctx.config.pr_watch and ctx.now >= self.next_poll:
            ctx.data["pr"] = poll(ctx.config.gh_host)

    def step(self, ctx):
        if not ctx.config.pr_watch:
            self.seed = True                                   # R-PRW-29: nothing is stepped, asked or archived
            return
        result = ctx.data["pr"]
        if result is None:
            return
        config = ctx.config
        if not result.complete:
            self._fail(result.error, ctx.now, config)
            return
        stepped = []
        try:
            for key, obs in result.observations.items():
                self._step_pr(ctx, key, obs)
                stepped.append(key)
        except Exception:
            # R-PRW-57: the poll fails, but the PRs stepped before the failing one keep their rows and files
            for key in stepped:
                self.save(self.prs[key])
            self._set_known_keys()
            self.tracker.publish_snapshot(ctx)
            raise
        for key in [k for k in self.prs if k not in result.observations]:    # R-PRW-35
            del self.prs[key]
            self.gone.append(key)
        self._set_known_keys()
        self.seed = False
        if self.logged_error is not None:
            log("gh PR poll recovered")
        self.ok, self.error, self.logged_error, self.failures = True, "", None, 0
        self.last_poll = ctx.now
        self.next_poll = ctx.now + config.gh_poll_seconds
        ctx.data["pr_applied"] = True

    def _step_pr(self, ctx, key, obs):
        """Step one PR on a copy, so that a failure leaves it (and a new PR's absence) as it was."""
        config = ctx.config
        existing = self.prs.get(key)
        state = copy.deepcopy(existing) if existing else PrState(key, ctx.now, obs, mark=None if self.seed else 0.0)
        alerts = advance(state, obs, ctx.now, self.seed, config.approval_ci_wait_minutes)
        skip = {prnotify.DIMENSION_OF[a["what"]] for a in alerts}       # a record that alerted now has nothing to remind yet
        later = prnotify.reminders(state, ctx.now, config, ctx.calendar, skip)
        order = ("review", "ci", "comments")            # R-PRW-60: one PR's alerts by dimension, a record sends one
        pairs = sorted(prnotify.first_actions(alerts) + later, key=lambda pair: order.index(pair[0]))
        ctx.data["actions"].extend(action for _dimension, action in pairs)
        self.prs[key] = state

    def _fail(self, error, now, config):
        """R-PRW-30 to R-PRW-34: a failed or incomplete poll changes nothing about any PR."""
        self.failures += 1
        self.ok, self.error = False, error
        if error != self.logged_error:
            self.logged_error = error
            log("gh PR poll failed: %s" % error)
        slow = self.failures >= FAILURES_BEFORE_SLOW
        self.next_poll = now + (SLOW_POLL_SECONDS if slow else config.gh_poll_seconds)

    def persist(self, ctx):
        state_dir = self.tracker.state_dir
        for key in self.gone:
            folder = os.path.join(state_dir, key)
            if os.path.isdir(folder):
                try:
                    os.makedirs(os.path.join(state_dir, ".archive"), exist_ok=True)
                    os.rename(folder, archive.destination(state_dir, key))
                except OSError as exc:       # logged once per distinct error; the key is dropped either way
                    message = "could not archive %s: %s" % (key, exc)
                    if message not in self.archive_errors:
                        self.archive_errors.add(message)
                        log(message)
        self.gone.clear()
        if ctx.data.get("pr_applied"):
            for state in self.prs.values():
                self.save(state)

    def save(self, state):
        """Write the PR's tracker.json when it differs from the file (R-PRW-51). Call with the lock held."""
        folder = os.path.join(self.tracker.state_dir, state.key)
        path = os.path.join(folder, "tracker.json")
        held = state.to_json()
        if read_json(path, None) != held:
            os.makedirs(folder, exist_ok=True)
            write_json(path, held)

    # -- the snapshot
    def contribute(self, snapshot, ctx):
        config = ctx.config if ctx else self.tracker.config
        snapshot["pr_health"] = {"enabled": config.pr_watch, "ok": self.ok, "error": self.error,
                                 "last_poll": self.last_poll}
        rows, banner = [], []
        if config.pr_watch:
            rows, banner = self._rows(config), self._banner(config)
            if not self.ok:
                banner.insert(0, {"id": "gh-unavailable", "kind": "gh_unavailable",
                                  "message": "PR watcher: gh unavailable (%s)" % self.error})
        snapshot["prs"], snapshot["banner"] = rows, banner

    def _rows(self, config):
        order = order_key(config.pr_repos_last)
        rows = []
        for state in self.prs.values():
            last = state.last
            count, capped = state.new_comments() if state.comments else (0, False)
            rows.append({
                "key": state.key, "group": group_of(last), "repo": last["repo"], "number": last["number"],
                "title": last["title"], "url": last["url"], "draft": last["draft"], "review": last["review"],
                "ci": last["ci"], "updated": last["updated"],
                "alerting": bool((state.review and not state.review["held"]) or state.ci or state.comments),
                "ci_wait": bool(state.review and state.review["held"]),
                "new_comments": count, "new_comments_capped": capped})
        rows.sort(key=lambda r: (GROUPS.index(r["group"]),) + order(r["repo"], r["number"]))
        return rows

    def _banner(self, config):
        order = order_key(config.pr_repos_last)
        entries = []
        for state in self.prs.values():
            last = state.last
            for dimension, record in (("review", state.review), ("ci", state.ci), ("comments", state.comments)):
                if record is None or record["dismissed"] or record["held"]:
                    continue
                kind = {"ci": "ci_failed"}.get(dimension, record["kind"])
                entry = {"id": "%s:%s" % (state.key, dimension), "key": state.key, "dimension": dimension, "kind": kind,
                         "repo": last["repo"], "number": last["number"], "title": last["title"], "url": last["url"],
                         "since": record["since"], "business_seconds": 0.0}
                if dimension == "comments":
                    entry["count"], entry["capped"] = state.new_comments()
                entries.append(entry)
        entries.sort(key=lambda e: (_kind_rank(e["kind"]),) + order(e["repo"], e["number"]))
        return entries

    def finalise(self, snapshot, now):
        """R-PRW-44: business time from `since` to the clock of the request."""
        for entry in snapshot.get("banner", ()):
            if "since" in entry:
                entry["business_seconds"] = business.business_seconds(self.tracker.calendar, entry["since"], now)


def register(tracker):
    """Attach the watcher to the tracker; it is kept as `tracker.pr_watcher`."""
    tracker.pr_watcher = PrWatcher(tracker)
