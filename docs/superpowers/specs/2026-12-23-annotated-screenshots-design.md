# Annotated README screenshots: design

Issue: dcltdw/agent-tracker#5. Builds on `2026-12-19-readme-screenshots-design.md`. Approved by dcltdw on 2026-12-23
from rendered mockups.

## Intent

A developer who has never used agent-tracker should see at a glance what the dashboard does.

## Goals

- **Preview** (`docs/dashboard.png`, in the README): each area ("zone") outlined in its own colour, one large label per
  zone on a solid plate, the dashboard behind dimmed 15%.
- **Full view** (`docs/dashboard-full.png`, behind the preview's link): the same zones, names and colours, nothing dimmed.
  Zone names sit in the side margins, attached to their outline; ten smaller labels point at specific details with
  arrows that cross no text.
- Every zone is named, so nothing depends on telling colours apart.

## Non-goals

- No change to the dashboard, the tracker or `spec/screenshots/`. Nothing outside the dashboard (notifications, work log).
- The plain pictures are replaced, not kept beside the annotated ones.

## Approaches

1. **Labels placed by finding each element on the live page.** A layout change moves the labels with it, and an element
   that is gone stops the script. **Picked.**
2. Fixed coordinates (as in the mockups). Rejected: after a layout change they silently point at the wrong thing.
3. Drawing by hand in an image editor. Rejected: every wording or data change would mean redrawing.

For the look, three styles were mocked up on both pictures (labels on the picture, dimmed zones, labels in the margins).
dcltdw picked zones for the preview and margins plus undimmed zones for the full view.

## The parts decided

- `conformance/harness/callouts.py` holds the zones, the detail labels and the two annotated pages;
  `conformance/make_readme_screenshots.py` photographs the dashboard, then the annotated pages.
- A zone or arrow target that is not on the page stops the script with a line naming it.
- Tests: every target is found, each arrow ends at its target and crosses no text, no labels overlap or leave the picture.
