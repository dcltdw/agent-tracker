"""The snapshot behind `GET /api/state`: built under the engine lock at publish time and stored as plain data. Each request gets a deep copy to which the
request-time finalisers `tracker.on_request_snapshot(fn(snapshot, now))` are applied (`now` and later per-row waits).

`base_snapshot` holds only what this stage can know (the clock, health and the config-derived switches). Each later stage
adds or replaces members by registering a contributor with `tracker.contribute_snapshot(fn)`; fn(snapshot, ctx) edits the
dict in place (`ctx` is the PollContext of the poll that just ended, None for the snapshot published at startup).
"""


def base_snapshot(config, now, last_poll):
    return {
        "now": now,
        "waiting_count": 0,
        "sessions": [],
        "prs": [],
        "health": {"poll_seconds": config.poll_seconds, "last_poll": last_poll},
        "pr_health": {"enabled": config.pr_watch},
        "briefing": {"enabled": config.briefing, "status": ""},
        "standup": {"enabled": config.standup_recap, "recap_time": config.standup_recap_time.text, "status": ""},
        "digest": [],
        "release_notes": [{"repo": repo} for repo in config.release_notes],
    }
