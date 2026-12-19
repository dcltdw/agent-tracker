# README sample screenshots: design

Issue: dcltdw/agent-tracker#3

## Intent

Give the README a picture of the dashboard so a reader sees what the tracker does before installing it. All data is
invented for a fictional web shop, the **Carrots and Kale Store**; nothing names a real company, person or repo.

## Goals

- Two PNGs in a new `docs/` folder, both dark colour scheme, 1500 px wide (the two-column layout), with `pal8000.png`
  as the page background:
  - **crop**: header, the one PR banner entry, High / Medium / Low, and the PR column beside them. Shown in the README.
  - **full**: the whole page, tall. The README's crop links to it, with a line under it saying to click for the full
    screenshot.
- Sessions: **2 High, 4 Medium, 1 Low**, plus **one in Needs cleanup approval** (an abandoned spike, e.g. a kale
  smoothie recommender) and **one Parked** (e.g. a seasonal carrot banner on hold until spring). A mix of waiting
  (with Needs lines) and running rows, Claude Code and OpenCode, tab badges.
- PRs in several groups (approved, changes requested, CI failed, awaiting review, draft), store-themed repos and titles.
- Exactly **one** PR banner entry: a PR with new comments.
- Briefing ("Pick up here"), standup recap and release cards filled with store-themed content.
- Clock and date fixed so the picture is reproducible.

## Non-goals / anti-goals

- No change to the dashboard itself or to the existing reference pictures in `spec/screenshots/`.
- The source `pal8000.png` is **not** committed (copyright); only the finished screenshots are. dcltdw accepted that the
  public screenshots contain it.
- No real names, companies, ticket keys or repos in the data.

## Approaches

1. **Stand-in tracker with a hand-made snapshot** (as `states_state` in `make_screenshots.py` does): the real page is
   served by `harness/dashboard_stub.py`, answering a snapshot built with the fixture helpers (`srow`, `prow`, `bentry`,
   `card`, `briefing_view`, `standup_view`, `snapshot`). Every visible value is chosen directly. **Picked.**
2. Real tracker in a sandbox with fake `gh` and session folders (as `full_state` does). Rejected: the PR watcher makes a
   banner entry for every approved / changes / CI-failed PR, so "exactly one banner" would need dismissals and careful
   seeding, and text like durations follows from the fake clock rather than being chosen.

## The parts decided

- New script `conformance/make_readme_screenshots.py` (under `conformance/`, so export-ignored from release archives).
  Usage: `make_readme_screenshots.py <background image> [output dir]` (default output `docs/`). It reuses `Browser`,
  `png.recompress`, `whole_page` / `write` from `make_screenshots.py`, and the fixture helpers.
- Output names: `docs/dashboard.png` (crop) and `docs/dashboard-full.png` (full).
- README: a short section near the top, the crop as an image wrapped in a link to the full picture, and a one-line note
  to click through for the full screenshot.

## Left to the builder

- **Background serving.** The stub has no `GET /background` route; add an optional picture (bytes + content type) to
  `StubTracker`, answering 404 when none is set, so the existing tests are unaffected.
- **How the crop is taken.** The background is `cover` + `fixed`, so it scales to the window. Take the crop as its own
  window-sized screenshot (window 1500 wide, height ending just after the Low section, found from the page), not cut
  from the tall picture, so the picture looks as it would in a browser. In the tall picture the background stretches
  over the whole page height; accept that unless it looks broken.
- The invented texts (titles, prompts, needs lines, repo names such as `carrotsandkale/storefront`, ticket keys such as
  `CK-142`, briefing and recap lines, card tickets).
- Verification: run the script, look at both pictures, and check the README renders the linked image on GitHub
  (branch view).
