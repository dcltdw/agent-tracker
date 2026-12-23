#!/usr/bin/env python3
"""Photographs the dashboard for the README and labels its parts: a preview of the top of the page (docs/dashboard.png) and
the whole page (docs/dashboard-full.png).

Usage: make_readme_screenshots.py <background image> [output dir]   (default: docs/ at this repo's root)

The real page is served by the stand-in tracker (harness/dashboard_stub.py) answering a hand-made snapshot of an invented
web shop, the Carrots and Kale Store (harness/readme_fixture.py). Nothing real is involved except the background picture
you pass in, which is served to the page as its background and is never copied into the repository: only the finished
screenshots are. Chrome is driven as in make_screenshots.py (dark scheme, 1500 px wide, the page's clock fixed).

The labels, their colours and what they point at are in harness/callouts.py. They are placed on the live page, so a rerun
moves them with the layout, and the script stops when something they point at is no longer there.

The preview ends a little below the Low section and is taken in a window of its own height, so the background (cover, fixed)
scales as it would in a browser; in the whole-page picture the background stretches over the full height.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from harness import Sandbox  # noqa: E402
from harness import callouts  # noqa: E402
from harness.browser import Browser, chrome_path  # noqa: E402
from harness.dashboard_fixture import NOW  # noqa: E402
from harness.dashboard_stub import StubTracker  # noqa: E402
from harness.readme_fixture import readme_snapshot  # noqa: E402
from make_screenshots import whole_page, write  # noqa: E402

WIDTH = 1500
CROP_GAP = 24  # pixels of page below the Low section kept in the crop
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def background_type(path):
    kind = TYPES.get(os.path.splitext(path)[1].lower())
    if kind is None:
        raise SystemExit("not a picture the dashboard can use (png, jpg, jpeg, webp or gif): " + path)
    return kind


def crop_bottom(browser):
    """The page y where the crop ends: at least CROP_GAP below the Low section, moved down past any text, control or
    bordered box (a card, a row) that the line would otherwise cut, in either column."""
    return int(browser.js("""((gap) => {
      let y = Math.ceil(document.querySelector('section.low').getBoundingClientRect().bottom + scrollY) + gap;
      const spans = [...document.querySelectorAll('body *')].map(e => {
        const r = e.getBoundingClientRect(), c = getComputedStyle(e);
        const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
        const boxed = ['Top', 'Bottom'].some(side => parseFloat(c['border' + side + 'Width']) > 0);
        return (own || boxed || e.matches('input, select, button')) && r.height > 0 && r.height < 600
          ? [r.top + scrollY, r.bottom + scrollY] : null; }).filter(Boolean);
      for (let moved = true; moved; ) {
        moved = false;
        for (const [top, bottom] of spans) if (top < y && bottom > y) { y = Math.ceil(bottom) + 6; moved = true; }
      }
      return y; })(%d)""" % CROP_GAP))


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: make_readme_screenshots.py <background image> [output dir]")
    background = argv[1]
    if not os.path.isfile(background):
        raise SystemExit("the background is not a file: " + background)
    kind = background_type(background)
    if chrome_path() is None:
        raise SystemExit("no Chrome found (set AGENT_TRACKER_CHROME to its binary)")
    out_dir = os.path.abspath(argv[2] if len(argv) > 2 else os.path.join(os.path.dirname(HERE), "docs"))
    os.makedirs(out_dir, exist_ok=True)
    with open(background, "rb") as f:
        data = f.read()
    sb = Sandbox()
    stub = None
    try:
        sb.write_config({})
        sb.start_tracker(wait_poll=False)
        stub = StubTracker(sb.get("/")[1])
        stub.set_state(readme_snapshot())
        stub.set_background(data, kind)
        b = Browser(WIDTH, 1000, True)
        try:
            b.fake_date(NOW)
            b.goto(stub.url)
            b.set_dark(True)
            height = whole_page(b, WIDTH)
            full = callouts.full_page(b.screenshot(), callouts.measure(b), WIDTH, height)
            bottom = crop_bottom(b)
            b.resize(WIDTH, bottom)
            b.idle()
            preview = callouts.preview_page(b.screenshot(), callouts.measure(b), WIDTH, bottom)
            for name, page in (("dashboard-full", full), ("dashboard", preview)):
                width, height = callouts.show(b, page)
                write(out_dir, name, b.screenshot((0, 0, width, height)))
        finally:
            b.close()
    finally:
        if stub:
            stub.close()
        sb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
