"""`bin/standup --show-input | --dry-run` (R-MOD-61, R-MOD-65 to R-MOD-68): the input a scheduled run would send now, or
one attempt at it. Nothing is written: not `standup.json`, not `epics.json`, not the work log. A file that cannot be read
stops the command with an error trace (R-MOD-31, quirk): the exception is not caught.
"""
import sys

from . import clock, epics, model, paths, standup_input
from .config import load_config
from .workcal import WorkCalendar

USAGE = "usage: standup --show-input | --dry-run\n"


def _stderr(line):
    sys.stderr.write(line + "\n")


def main(argv):
    if len(argv) != 1 or argv[0] not in ("--show-input", "--dry-run"):
        sys.stderr.write(USAGE)
        return 2
    state_dir = paths.state_dir()
    config = load_config(state_dir)
    calendar = WorkCalendar.load(config, state_dir)
    now = clock.now()
    found = standup_input.plan(config, paths.worklog_dir(), calendar, now)
    if not found.items:                                   # R-MOD-67
        sys.stdout.write("Nothing logged since %s.\n" % standup_input.label(found.standup))
        return 0
    answers = epics.lookup(config, state_dir, standup_input.keys_of(found.items), now, _stderr, False)
    built = standup_input.build(config, found, answers)
    if argv[0] == "--show-input":
        sys.stdout.write(built.text)
        return 0
    outcome = model.attempt(config, built.text, standup_input.checker(built.epics), "briefing", _stderr)
    if not outcome.ok:
        sys.stderr.write("standup recap failed: %s\n" % outcome.error)
        return 1
    sys.stdout.write("".join(line + "\n" for line in outcome.value))
    return 0
