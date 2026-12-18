"""The tracker's memory of one PR: `<key>/tracker.json` (R-STO-36, R-PRW-51, R-PRW-67; Formats of 01-storage.md).

`PrState` holds the last observation, the three alert records (`review`, `ci`, `comments`: dicts with `kind`, `since`,
`reminders_sent`, `dismissed`, `held`, or None) and the comments mark. `from_json` reads a saved file leniently.
"""
from dataclasses import dataclass

REVIEWS = ("approved", "changes", "pending")
CIS = ("failed", "pending", "passed", "none")
DIMENSIONS = ("review", "ci", "comments")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _num(value, default):
    return value if _is_number(value) else default


def new_record(kind, since):
    return {"kind": kind, "since": since, "reminders_sent": 0, "dismissed": False, "held": False}


def _record(value):
    """A saved record, or None when it is not one (an empty or missing `kind` is no record, R-PRW-67)."""
    if not isinstance(value, dict) or not isinstance(value.get("kind"), str) or not value["kind"]:
        return None
    sent = value.get("reminders_sent")
    return {"kind": value["kind"], "since": _num(value.get("since"), 0.0),
            "reminders_sent": sent if isinstance(sent, int) and not isinstance(sent, bool) else 0,
            "dismissed": value.get("dismissed") is True, "held": value.get("held") is True}


def _last(value):
    value = value if isinstance(value, dict) else {}
    number = value.get("number")
    review, ci = value.get("review"), value.get("ci")
    times = value.get("comment_times")
    return {
        "repo": value["repo"] if isinstance(value.get("repo"), str) else "",
        "number": number if isinstance(number, int) and not isinstance(number, bool) else 0,
        "title": value["title"] if isinstance(value.get("title"), str) else "",
        "url": value["url"] if isinstance(value.get("url"), str) else "",
        "draft": value.get("draft") is True,
        "updated": _num(value.get("updated"), 0.0),
        "head_oid": value["head_oid"] if isinstance(value.get("head_oid"), str) else "",
        "review": review if review in REVIEWS else "pending",
        "ci": ci if ci in CIS else "none",
        "comment_times": sorted(t for t in times if _is_number(t)) if isinstance(times, list) else [],
        "comment_floor": _num(value.get("comment_floor"), 0.0),
    }


@dataclass
class PrState:
    key: str
    first_seen: float
    last: dict
    review: dict = None
    ci: dict = None
    comments: dict = None
    mark: object = None          # epoch time of the newest acknowledged comment; None: not known (R-PRW-67)

    @classmethod
    def from_json(cls, key, data):
        return cls(key, _num(data.get("first_seen"), 0.0), _last(data.get("last")), _record(data.get("review")),
                   _record(data.get("ci")), _record(data.get("comments")), _num(data.get("comments_mark"), None))

    def to_json(self):
        return {"first_seen": self.first_seen, "last": dict(self.last, comment_times=list(self.last["comment_times"])),
                "review": dict(self.review) if self.review else None, "ci": dict(self.ci) if self.ci else None,
                "comments": dict(self.comments) if self.comments else None, "comments_mark": self.mark}

    def new_comments(self):
        """(how many comment times are later than the mark, whether that is a lower bound) (R-PRW-66, R-PRW-68)."""
        mark = self.mark if self.mark is not None else 0.0
        count = sum(1 for t in self.last["comment_times"] if t > mark)
        return count, self.last["comment_floor"] > mark
