"""The labels drawn on the README pictures: what they say, where they point, and the two annotated pages.

`measure` finds every zone (an area of the dashboard) and every detail's target on the live page, so the labels follow
the page when its layout changes and a target that is gone stops the script. The dashboard is then photographed, and
`preview_page` / `full_page` build a page that shows that photograph with the labels on it, which `show` opens for the
next photograph. The dashboard itself is never changed.
"""
import base64
import html
import json
import os
import tempfile

MARGIN = 430     # pixels added on each side of the full view for the labels
HEADROOM = 70    # pixels added above it, for the label of the banner at the very top
DIM = 0.15       # how much the preview darkens the dashboard behind its labels

# (name, colour, side of its label in the full view, selector, text in the full view, text in the preview)
ZONES = [
    ("PR news", "#ffd60a", "left", "#pr-banner", "Approvals, change requests, failed CI, new comments", None),
    ("Every agent session, in your priority order", "#ff9f43", "left",
     "#main section.high, #main section.medium, #main section.low",
     "Claude Code and OpenCode side by side. See who is waiting, for how long, and what they need.",
     "Claude Code and OpenCode side by side.\nSee who is waiting, for how long, and what they need.\n"
     "Copy one command to jump back in."),
    ("Forgotten sessions", "#c99bff", "left", "#main section.cleanup", "Quiet too long? Keep, finish or delete", None),
    ("Parked sessions", "#b4c0cc", "left", "#main section.parked", "Off your list until you unpark them", None),
    ("Morning briefing", "#6fb1ff", "left", "#main section.briefing", "Where to pick things up today", None),
    ("Standup recap", "#4fd8e8", "left", "#main section.standup", "What you did since the last one", None),
    ("Your open PRs", "#45d99a", "right", "#prs section:not(.release)", "Grouped by what happens next",
     "Grouped by what happens next: approved, changes requested, CI failed, awaiting review, draft"),
    ("Release cards", "#ff8fb8", "right", "#prs section.release", "What is merged but not in production yet", None),
]
BANNER = ZONES[0][0]

# (zone, label, selector, text the target contains, way the arrow comes in), from top to bottom on each side. "above" runs
# along the gap over the target's row and turns down, for a target that has others between it and the margin.
DETAILS = [
    (ZONES[1][0], "You set the priority", "section.high .row:not(.waiting) select", "", "left"),
    (ZONES[1][0], "What it needs from you", "section.medium .line.needs", "", "left"),
    (ZONES[1][0], "Claude Code or OpenCode", "section.medium .badge", "OpenCode", "above"),
    (ZONES[1][0], "Running: nothing for you to do", "section.medium .divider + .row select", "", "left"),
    (ZONES[1][0], "The same number is on its Terminal tab", "section.medium .row:last-child .badge.tab", "", "above"),
    (ZONES[1][0], "Copy one command to jump back in", "section.low .line.dim", "", "left"),
    ("Your open PRs", "Approved, but CI is still running", "#prs .badge", "Waiting on CI", "right"),
    ("Your open PRs", "CI failures stand out", "section.g-ci_failed .line.dim", "", "right"),
    ("Your open PRs", "New comments are highlighted", "#prs .row.alerting", "", "right"),
    ("Release cards", "Copy the list as text", "section.release:last-of-type button", "Copy", "right"),
]


def measure(browser):
    """Where the zones and the details' arrows are on the dashboard page open in `browser`, in page pixels."""
    found = browser.js("""((zones, details) => {
      const zone = zones.map(selector => { const rects = [...document.querySelectorAll(selector)].map(e => e.getBoundingClientRect());
        return rects.length ? [Math.min(...rects.map(r => r.left)), Math.min(...rects.map(r => r.top)) + scrollY,
          Math.max(...rects.map(r => r.right)), Math.max(...rects.map(r => r.bottom)) + scrollY] : null; });
      const path = details.map(([selector, text, way]) => {
        const e = [...document.querySelectorAll(selector)].find(e => e.textContent.includes(text));
        if (!e) return null;
        let r = e.getBoundingClientRect();
        if (e.matches('.line')) { const g = document.createRange(); g.selectNodeContents(e); r = g.getBoundingClientRect(); }  // (its text, not the whole line)
        const x = (r.left + r.right) / 2, y = (r.top + r.bottom) / 2 + scrollY;
        if (way === 'left') return [[r.left - 4, y]];
        if (way === 'right') return [[r.right + 4, y]];
        const gap = e.closest('.row').getBoundingClientRect().top + scrollY - 4;
        return [[x, gap], [x, r.top + scrollY - 2]]; });
      return {zone, path}; })(%s, %s)""" % (json.dumps([z[3] for z in ZONES]), json.dumps([d[2:] for d in DETAILS])))
    for name, place in zip([z[0] for z in ZONES] + [d[1] for d in DETAILS], found["zone"] + found["path"]):
        if place is None:
            raise SystemExit("nothing on the page to label: " + name)
    return {"zones": found["zone"], "details": [{"path": p} for p in found["path"]]}


def _frame(name, box, pad=8):
    """The outline of a zone (left, top, right, bottom); the banner spans the window, so its outline stays inside it."""
    left, top, right, bottom = box
    return (left + 4, top, right - 4, bottom) if name == BANNER else (left - pad, top - pad, right + pad, bottom + pad)


def _page(style, width, height, picture, at, body):
    return ("<!doctype html><meta charset=utf-8><style>* { box-sizing: border-box } "
            "body { margin: 0; background: #0b0b0d; font-family: -apple-system, system-ui, sans-serif } "
            "#all { position: relative; overflow: hidden; width: %dpx; height: %dpx } "
            "#all > * { position: absolute } svg { left: 0; top: 0 }\n%s</style>"
            '<div id=all data-width=%d data-height=%d><img style="left: %dpx; top: %dpx" src="data:image/png;base64,%s">%s</div>'
            % (width, height, style, width, height, at[0], at[1], base64.b64encode(picture).decode("ascii"), body))


PREVIEW_STYLE = """
.zone { border: 5px solid; border-radius: 14px; display: flex; justify-content: center; align-items: center }
.plate { background: #141418; border: 3px solid; border-radius: 14px; padding: 14px 26px; margin: 0 14px; text-align: center;
  color: #fff; font-size: 28px; line-height: 1.25; font-weight: 600; white-space: pre-line; box-shadow: 0 4px 24px #000a }
.plate b { display: block; font-size: 42px; font-weight: 700; line-height: 1.12; margin-bottom: 6px }
.small .plate { font-size: 25px; padding: 12px 18px } .small .plate b { font-size: 34px }
.news .plate { font-size: 24px; margin: 0; padding: 3px 18px 5px; border-bottom: 0; border-radius: 12px 12px 0 0; box-shadow: none }
.news .plate b { display: inline; font-size: 30px; margin-right: 16px }
.news { display: flex; justify-content: flex-end; align-items: flex-end }"""


def preview_page(picture, placed, width, height):
    """The README's preview: each zone outlined and named on a plate, the dashboard behind it slightly darkened. A zone
    that starts below the picture is left out, and one that runs past its end is closed there."""
    body = ""
    for (name, colour, side, selector, text, longer), box in zip(ZONES, placed["zones"]):
        left, top, right, bottom = _frame(name, box)
        if top > height - 40:
            continue
        bottom = min(bottom, height - 3)
        plate = '<div class=plate style="border-color: %s"><b style="color: %s">%s</b>%s</div>' % (
            colour, colour, html.escape(name), html.escape(longer or text))
        if name == BANNER:  # its label stands on it, in the empty end of the header, so the banner stays whole
            body += '<div class=news style="left: %dpx; top: 0; width: %dpx; height: %dpx">%s</div>' % (
                left, right - left - 8, top, plate)
            continue
        body += ('<div class="zone%s" style="left: %dpx; top: %dpx; width: %dpx; height: %dpx; border-color: %s; '
                 'background: rgba(8, 8, 10, %s)">%s</div>') % (
            "" if longer and side == "left" else " small", left, top, right - left, bottom - top, colour, DIM, plate)
    return _page(PREVIEW_STYLE, width, height, picture, (0, 0), body)


FULL_STYLE = """
.zone { border: 4px solid; border-radius: 12px }
.tab { width: 396px; color: #160c00; padding: 12px 18px; font-size: 25px; line-height: 1.25; font-weight: 500 }
.tab b { display: block; font-size: 35px; font-weight: 700; line-height: 1.12; margin-bottom: 5px }
.tab.left { border-radius: 12px 0 0 12px } .tab.right { border-radius: 0 12px 12px 0 }
.detail { width: 320px; background: #1d1d22; border: 3px solid; border-radius: 10px; padding: 8px 14px; color: #fff;
  font-size: 27px; line-height: 1.2; font-weight: 600 }
polyline { fill: none; stroke-width: 4 } polyline.edge { stroke: #000; stroke-opacity: .8; stroke-width: 8 }"""

# Each detail's label is centred on its arrow, or as near as the label above it lets it be; then its arrow is drawn.
FULL_SCRIPT = """<script>
for (const side of ['left', 'right']) {
  const tabs = [...document.querySelectorAll('.tab.' + side)].map(e => [e.offsetTop, e.offsetTop + e.offsetHeight]);
  let last = 0;
  for (const e of document.querySelectorAll('.detail.' + side)) {
    const path = JSON.parse(e.dataset.path), h = e.offsetHeight, y = path[0][1];
    let top = Math.max(y - h / 2, last + 12);
    for (const [t, b] of tabs) if (top < b + 12 && top + h > t && y > t) top = b + 12;
    e.style.top = top + 'px'; last = top + h;
    path.unshift([side === 'left' ? e.offsetLeft + e.offsetWidth : e.offsetLeft, Math.min(Math.max(y, top + 14), top + h - 14)]);
    for (const line of document.querySelectorAll('[data-for="' + e.id + '"]')) line.setAttribute('points', path.join(' '));
  }
}
</script>"""


def full_page(picture, placed, width, height):
    """The full view: the dashboard as it is, each zone outlined with its name beside it, and the details' labels."""
    body, lines = "", ""
    all_width, all_height = width + 2 * MARGIN, height + HEADROOM
    colours = {z[0]: z[1] for z in ZONES}
    for (name, colour, side, selector, text, longer), box in zip(ZONES, placed["zones"]):
        left, top, right, bottom = _frame(name, box)
        body += '<div class=zone style="left: %dpx; top: %dpx; width: %dpx; height: %dpx; border-color: %s"></div>' % (
            MARGIN + left, HEADROOM + top, right - left, bottom - top, colour)
        across = "right: %dpx" % (all_width - MARGIN - left - 4) if side == "left" else "left: %dpx" % (MARGIN + right - 4)
        down = "bottom: %dpx" % (all_height - HEADROOM - bottom) if name == BANNER else "top: %dpx" % (HEADROOM + top)
        body += '<div class="tab %s" style="%s; %s; background: %s"><b>%s</b>%s</div>' % (
            side, across, down, colour, html.escape(name), html.escape(text))
    for i, ((zone, label, selector, text, way), detail) in enumerate(zip(DETAILS, placed["details"])):
        side = "right" if way == "right" else "left"
        path = json.dumps([[MARGIN + x, HEADROOM + y] for x, y in detail["path"]])
        body += '<div class="detail %s" id=d%d data-path="%s" style="%s: 38px; border-color: %s">%s</div>' % (
            side, i, path, side, colours[zone], html.escape(label))
        lines += '<polyline class=edge data-for=d%d /><polyline data-for=d%d stroke="%s" marker-end="url(#head)"/>' % (
            i, i, colours[zone])
    body += ('<svg width=%d height=%d><defs><marker id=head viewBox="0 0 10 10" refX=8 refY=5 markerWidth=4.4 '
             'markerHeight=4.4 orient=auto><path d="M0 0L10 5L0 10z" fill=context-stroke /></marker></defs>%s</svg>'
             % (all_width, all_height, lines))
    return _page(FULL_STYLE, all_width, all_height, picture, (MARGIN, HEADROOM), body) + FULL_SCRIPT


def show(browser, page):
    """Open an annotated page with the window sized to it; returns its width and height."""
    with tempfile.TemporaryDirectory(prefix="at-callouts-") as folder:
        path = os.path.join(folder, "page.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(page)
        browser.goto("file://" + path, "document.images.length && document.images[0].complete")
    width, height = browser.js("(d => [+d.width, +d.height])(document.getElementById('all').dataset)")
    browser.resize(width, height)
    browser.idle()
    return width, height
