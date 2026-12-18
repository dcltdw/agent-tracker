#!/usr/bin/env python3
"""Builds generated dashboard states and photographs them with headless Chrome: the reference pictures of spec/screenshots/.

Usage: make_screenshots.py [output dir]   (default: spec/screenshots next to this repo's conformance/)

Every state is made of generated fixture data only (testorg/widgets, ECHO-123, octocat, Ada): sessions in every section
through hand-written session folders, pull requests in every group through the fake `gh`, banners and the model cards,
all on the tracker's fake clock (10:00 UTC on 3 March 2026, moved 11 seconds for the later PRs, so the page reads
`updated 10:00:11 AM`; 22 seconds in the problems picture). No real state, tool or background image is involved.

Chrome runs as in harness/browser.py (headless, `--use-mock-keychain --password-store=basic`, a fresh throwaway
`--user-data-dir`, TZ=UTC, LANG=en_US.UTF-8, an empty HOME) and is driven over the DevTools protocol: the window size and
the colour scheme (`prefers-color-scheme`) are set by emulation and the page's `Date` is fixed at 10:00 UTC on
3 March 2026, so nothing in a picture depends on the day it is taken or on the machine's time zone. The pictures are
cut from one screenshot where they are tall, and rewritten without alpha and with the strongest compression
(harness/png.py), which changes no pixel. Run it against another implementation with AGENT_TRACKER_IMPL=<app dir> and
compare the pictures with the reference ones.
"""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from harness import IMPL, Sandbox  # noqa: E402
from harness import dashboard_fixture as fx  # noqa: E402
from harness import png  # noqa: E402
from harness.browser import Browser, chrome_path  # noqa: E402
from harness.dashboard_stub import StubTracker  # noqa: E402

APP_IGNORE = shutil.ignore_patterns(".git", ".superpowers", "__pycache__", "tests", "conformance", "spec", "dist",
                                    "local.json", "local-banned.txt", "PLAN*.md", "PUBLISHING-PERSONAL.md",
                                    "background.png", "background.jpg", "background.jpeg", "background.webp",
                                    "background.gif")

# name: (width, height or None for the whole page, dark, parts) from the full state (parts: 1 picture, or 2 stacked,
# cut at the gap between rows that is nearest the middle)
FULL_SHOTS = {
    "full-1500": (1500, None, False, 2),  # two columns (1500 px and wider): agents left, PR column and cards right
    "dark-1500": (1500, None, True, 2),   # the same in the dark colour scheme
    "medium-1440": (1440, 1000, False, 1),  # one column (below 1500 px): the PR column sits below Done
    "narrow-700": (700, 1400, False, 1),  # a narrow window: same single column
}
PROBLEM_SHOTS = {"problems-1440": (1440, 2500, False, 1)}
STATES_SHOT = ("states-1500", 1500, False)


def app_copy(sb):
    """The implementation copied to <home>/.agent-tracker/app, where an install keeps it (so paths in the page are generic)."""
    dest = os.path.join(sb.home, ".agent-tracker", "app")
    shutil.copytree(IMPL, dest, symlinks=True, ignore=APP_IGNORE)
    return dest


def write(out_dir, name, data):
    path = os.path.join(out_dir, name + ".png")
    if os.path.exists(path):
        os.remove(path)  # a picture left from an earlier run must never stand in for a failed capture
    with open(path, "wb") as f:
        f.write(png.recompress(data))
    if os.path.getsize(path) == 0:
        raise SystemExit("no picture for " + name)
    print("%s: %d bytes" % (path, os.path.getsize(path)))


def whole_page(browser, width):
    """Size the window to the page, so the whole of it is in view; returns the page's height."""
    browser.resize(width, 4000)
    height = int(browser.js("Math.ceil(document.body.getBoundingClientRect().height)"))  # not the root: it is as tall as the window
    browser.resize(width, height)
    browser.idle()
    return height


def shoot(browser, out_dir, name, width, height, dark, parts):
    """Photograph the page loaded in `browser` at this window size and colour scheme, in `parts` pictures stacked."""
    browser.set_dark(dark)
    if height is None:
        height = whole_page(browser, width)
    else:
        browser.resize(width, height)
        browser.idle()
    if parts == 1:
        write(out_dir, name, browser.screenshot((0, 0, width, height)))
        return
    cut = row_gap_near(browser, height // 2)
    for label, top, bottom in (("top", 0, cut), ("bottom", cut, height)):
        write(out_dir, "%s-%s" % (name, label), browser.screenshot((0, top, width, bottom - top)))


def row_gap_near(browser, target):
    """The y (in the page) of the gap between rows and headings that is nearest `target`, so no row is cut in two."""
    return int(browser.js("""((target) => {
      const spans = [...document.querySelectorAll('.row, h2, .divider')].map(e => { const r = e.getBoundingClientRect();
        return [r.top + scrollY, r.bottom + scrollY + (e.tagName === 'H2' ? 10 : 0)]; }).sort((a, b) => a[0] - b[0]);  // (a heading stays with its first row)
      const gaps = []; let end = 0;
      for (const [t, b] of spans) { if (t > end + 2) gaps.push((end + t) / 2); end = Math.max(end, b); }
      gaps.sort((a, b) => Math.abs(a - target) - Math.abs(b - target));
      return Math.round(gaps.length ? gaps[0] : target); })(%d)""" % target))


def with_browser(url, shots, out_dir):
    b = Browser(1500, 1000, False)
    try:
        b.fake_date(fx.NOW)
        b.goto(url)
        for name, (width, height, dark, parts) in shots.items():
            shoot(b, out_dir, name, width, height, dark, parts)
    finally:
        b.close()


def full_state(out_dir):
    sb = Sandbox()
    try:
        fx.build_full(sb, app=app_copy(sb))
        with_browser("http://127.0.0.1:%d/" % sb.port, FULL_SHOTS, out_dir)
    finally:
        sb.close()


def problem_state(out_dir):
    """Everything on, then `gh` and OpenCode fail and a briefing and a recap that failed are shown."""
    sb = Sandbox()
    try:
        failed = {"status": "failed", "error": "claude exited 1: not logged in", "lines": []}
        fx.build_full(sb, app=app_copy(sb), briefing=dict(failed, written_at=None),
                      standup=dict(failed, error_at=fx.at(9, 15), ok_at=None))
        sb.reset_answers("opencode")
        sb.answer("opencode", [], stderr="connection refused", code=1)
        fx.gh_fails(sb)
        sb.advance(11)
        sb.settle()
        sb.wait_until(lambda: not sb.api_state()["pr_health"]["ok"] and not sb.api_state()["health"]["oc_reachable"],
                      "both failures shown", 30)
        with_browser("http://127.0.0.1:%d/" % sb.port, PROBLEM_SHOTS, out_dir)
    finally:
        sb.close()


def states_state(out_dir):
    """The states a real tracker rarely shows together: the page is served by a stand-in that answers a hand-made snapshot
    (harness/dashboard_stub.py), a menu has the focus so the page says its updates are paused, the Delete button is
    hovered, the first prompt is open and a Copy button has just been pressed (it reads Copied for 1.2 seconds)."""
    sb = Sandbox()
    stub = None
    try:
        sb.write_config({})
        sb.start_tracker(wait_poll=False)
        stub = StubTracker(sb.get("/")[1])
        stub.set_state(fx.states_snapshot())
        name, width, dark = STATES_SHOT
        b = Browser(width, 1000, dark)
        try:
            b.fake_date(fx.NOW)
            b.goto(stub.url)
            b.js("document.querySelector('details').open = true; document.querySelector('select').focus(); refresh()")
            b.wait("document.getElementById('paused').textContent.indexOf('menu open') >= 0")
            height = whole_page(b, width)
            b.hover("button.danger")
            for _ in range(5):  # the label goes back after 1.2 s: press and photograph at once, and check it was still there
                b.js("[...document.querySelectorAll('#main .row .line.dim button')][0].click()")
                shot = b.screenshot((0, 0, width, height))
                if b.js("[...document.querySelectorAll('#main .row .line.dim button')][0].textContent") == "Copied":
                    break
            else:
                raise SystemExit("the Copied label never showed in the picture")
            write(out_dir, name, shot)
        finally:
            b.close()
    finally:
        if stub:
            stub.close()
        sb.close()


def main(argv):
    if chrome_path() is None:
        raise SystemExit("no Chrome found (set AGENT_TRACKER_CHROME to its binary)")
    out_dir = os.path.abspath(argv[1] if len(argv) > 1 else os.path.join(os.path.dirname(HERE), "spec", "screenshots"))
    os.makedirs(out_dir, exist_ok=True)
    full_state(out_dir)
    problem_state(out_dir)
    states_state(out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
