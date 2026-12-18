#!/usr/bin/env python3
"""Runs the conformance suite in parallel: one `python -m unittest` subprocess per batch of tests.

Every test builds its own sandbox (temp dirs, free port, fake tools), so batches never share state. Test
classes are the unit of work; a class with many tests is split into batches of at most --batch tests so
the slowest class does not set the wall-clock time; a class that sets `waits_real_time = True` (it waits out a
real timeout) is started first. `python3 -m unittest discover -s conformance` still
runs the same tests serially.

    python3 conformance/run.py [-j N] [-p PATTERN] [--batch N] [--start-dir DIR] [-v]

N defaults to min(8, cpu count); PATTERN defaults to test_*.py, e.g. -p 'test_0[0-2]_*.py'. The
implementation under test is AGENT_TRACKER_IMPL (default: the checkout holding conformance/). Exit status is 0
only when every discovered test ran and passed. A test that needs Chrome fails when there is none; with
AGENT_TRACKER_SKIP_BROWSER=1 those tests are skipped instead. A run that skips tests prints how many, then each skip
reason with its count (a skip says why it is not run on this machine).
"""
import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))


SLOW: set = set()  # classes that set `waits_real_time = True` (a test waiting out a real timeout); started first


def flatten(suite) -> List[str]:
    ids = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            ids.extend(flatten(item))
        else:
            ids.append(item.id())
            if getattr(item, "waits_real_time", False):
                SLOW.add(item.id().rsplit(".", 1)[0])
    return ids


def discover(start_dir: str, pattern: str) -> List[str]:
    suite = unittest.TestLoader().discover(start_dir, pattern=pattern, top_level_dir=start_dir)
    ids = flatten(suite)
    bad = [i for i in ids if i.startswith("unittest.loader._FailedTest")]
    if bad:
        raise SystemExit("could not import: " + ", ".join(bad))
    return ids


def batches(ids: List[str], size: int) -> List[List[str]]:
    """Group test ids by class, split big classes, biggest batches first (they start earliest)."""
    by_class: Dict[str, List[str]] = {}
    for tid in ids:
        by_class.setdefault(tid.rsplit(".", 1)[0], []).append(tid)
    out = []
    for tests in by_class.values():
        parts = max(1, -(-len(tests) // size))
        per = -(-len(tests) // parts)
        out.extend(tests[i:i + per] for i in range(0, len(tests), per))
    return sorted(out, key=lambda b: (b[0].rsplit(".", 1)[0] in SLOW, len(b)), reverse=True)


def run_batch(start_dir: str, tests: List[str]) -> Tuple[List[str], int, str, float]:
    started = time.monotonic()
    p = subprocess.run([sys.executable, "-m", "unittest", "-v"] + tests, cwd=start_dir, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return tests, p.returncode, p.stdout, time.monotonic() - started


def ran_count(output: str) -> int:
    m = re.search(r"^Ran (\d+) tests? in ", output, re.M)
    return int(m.group(1)) if m else 0


def skipped_count(output: str) -> int:
    m = re.search(r"^(?:OK|FAILED) \(.*?skipped=(\d+)", output, re.M)
    return int(m.group(1)) if m else 0


def skip_reasons(output: str) -> List[str]:
    """The reason of every skipped test in one batch's `-v` output."""
    return [a or b for a, b in re.findall(r"\.\.\. skipped (?:'(.*)'|\"(.*)\")\s*$", output, re.M)]


def main(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("-j", "--jobs", type=int, default=min(8, os.cpu_count() or 1))
    ap.add_argument("-p", "--pattern", default="test_*.py")
    ap.add_argument("--batch", type=int, default=8, help="most tests of one class run in one subprocess")
    ap.add_argument("--start-dir", default=HERE)
    ap.add_argument("-v", "--verbose", action="store_true", help="print each batch's output, not only failures")
    args = ap.parse_args(argv)
    start_dir = os.path.abspath(args.start_dir)
    ids = discover(start_dir, args.pattern)
    if not ids:
        print("no tests match %r in %s" % (args.pattern, start_dir), file=sys.stderr)
        return 1
    work = batches(ids, max(1, args.batch))
    started = time.monotonic()
    failed, ran, skipped = 0, 0, 0
    reasons: Dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for tests, code, output, took in pool.map(lambda t: run_batch(start_dir, t), work):
            ran += ran_count(output)
            skipped += skipped_count(output)
            for reason in skip_reasons(output):
                reasons[reason] = reasons.get(reason, 0) + 1
            if code != 0:
                failed += 1
            if code != 0 or args.verbose:
                print("=== %s (%d tests, %.1fs, exit %d)" % (tests[0].rsplit(".", 1)[0], len(tests), took, code))
                print(output.rstrip())
    elapsed = time.monotonic() - started
    ok = failed == 0 and ran == len(ids)
    print("%s: %d of %d tests ran in %d batches on %d workers in %.1fs; %d batches failed"
          % ("OK" if ok else "FAILED", ran, len(ids), len(work), args.jobs, elapsed, failed))
    if skipped:
        browser = " (AGENT_TRACKER_SKIP_BROWSER=1 is set, so the browser tests are among them; the rest skip for their own reasons)" \
            if os.environ.get("AGENT_TRACKER_SKIP_BROWSER") == "1" else ""
        print("%d tests skipped%s" % (skipped, browser))
        for reason, count in sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0])):
            print("  %d x %s" % (count, reason))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
