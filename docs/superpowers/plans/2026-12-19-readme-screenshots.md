# README Sample Screenshots Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two generated dark-scheme screenshots of the dashboard (a crop and the full page), filled with invented
"Carrots and Kale Store" data and the `pal8000.png` background, shown in the README.

**Architecture:** The real dashboard page is served by the existing stand-in tracker
(`conformance/harness/dashboard_stub.py`), which answers a hand-made snapshot; headless Chrome (the existing
`conformance/harness/browser.py`) photographs it. A new script drives this, as `states_state` in
`conformance/make_screenshots.py` already does.

**Tech Stack:** Python 3 standard library, `unittest`, headless Chrome over the DevTools protocol (existing harness).

**Spec:** `docs/superpowers/specs/2026-12-19-readme-screenshots-design.md` (read it first). Issue: #3.

**Work location:** the worktree `~/Github/.worktrees/agent-tracker/readme-screenshots-3`, branch
`readme-screenshots-3` (already holds the spec and this plan). Run every command from that folder.

## Global Constraints

- All data is invented for the **Carrots and Kale Store**. No real company, person, product brand or repo name.
  None of the generic fixture strings either: `testorg`, `widget`, `gadget`, `ECHO-`, `octocat`.
- Repos: `carrotsandkale/storefront`, `carrotsandkale/checkout`, `carrotsandkale/inventory`. Ticket keys `CK-<n>`.
  PR URLs keep the fixture's reserved `https://example.test/...` form (never a real github.com path).
- Sessions: exactly **2 High, 4 Medium, 1 Low, 1 Needs cleanup approval, 1 Parked**, no Done rows.
- Exactly **one** banner entry, kind `comments`.
- Pictures: dark scheme, window **1500 px** wide; `docs/dashboard.png` (crop) and `docs/dashboard-full.png` (full).
- The background source image is **never committed**; it is passed to the script as a path. On this machine it is
  `~/Library/CloudStorage/Dropbox/Images/pal8000.png`.
- No change to `dashboard.html`, the tracker, or `spec/screenshots/`.
- Commits end with the trailer `Co-Authored-By:` naming the model the session was asked to run as.

## Review Focus

- Background path missing, a folder, or an unsupported extension: the script should stop with one clear line naming the
  path *before* starting Chrome or a tracker. Pinned in Task 3.
- Extension case (`PAL.PNG`, `.jpeg`): mapped case-insensitively to the right content type. Pinned in Task 3.
- A title or needs line long enough to run past its row (the page never wraps, R-DSH-127): keep texts short; caught
  by the visual check in Task 3.
- The crop's bottom edge cutting through a row: the crop ends a fixed gap below `section.low`; checked visually in
  Task 3.
- The stub change leaking into existing dashboard tests: with no picture set, `GET /background` must stay 404. Pinned
  in Task 1.

---

### Task 1: Stand-in tracker serves an optional background picture

**Files:**
- Modify: `conformance/harness/dashboard_stub.py` (constructor state, `do_GET`, new method)
- Test: `conformance/test_00_harness.py` (new class at the end)

**Interfaces:**
- Produces: `StubTracker.set_background(data: bytes, content_type: str) -> None`. After it, `GET /background` answers
  200 with `data` and that `Content-Type`; before it (the default) `GET /background` answers 404 as every unknown path
  does today.

- [ ] **Step 1: Write the failing tests** in a new class `StubBackground(unittest.TestCase)` in
  `conformance/test_00_harness.py`. Each test builds `StubTracker(b"<html></html>")`, closes it in `addCleanup`, and
  fetches with `urllib.request`:
  - `test_background_is_404_until_one_is_set`: `GET <stub.url>background` raises `urllib.error.HTTPError` with
    `code == 404`.
  - `test_a_set_background_is_served_with_its_type`: after `stub.set_background(b"\x89PNG fake", "image/png")`,
    the answer has status 200, body `b"\x89PNG fake"`, header `Content-Type` `image/png`.
  (Import `StubTracker` from `harness.dashboard_stub`. test_00 is exempt from the traceability checker, so no
  `Rules:` line.)

- [ ] **Step 2: Run them and watch them fail**

  Run: `python3 conformance/run.py -p 'test_00_harness.py'`
  Expected: the two new tests fail (`AttributeError: ... set_background`; the 404 one may already pass, that is fine).

- [ ] **Step 3: Implement** `self.background = None` in `__init__`, `set_background` storing `(data, content_type)`
  under `self.lock`, and in `do_GET` a `/background` branch that sends it with `self._send(200, data, content_type)`
  when set and falls through to the existing 404 otherwise. Mention `/background` in the module docstring's list.

- [ ] **Step 4: Run the tests and the traceability check**

  Run: `python3 conformance/run.py -p 'test_00_harness.py' && python3 conformance/check_traceability.py`
  Expected: all pass, exit 0.

- [ ] **Step 5: Commit**

  ```bash
  git add conformance/harness/dashboard_stub.py conformance/test_00_harness.py
  git commit -m "Stand-in tracker: optional GET /background picture (refs #3)"
  ```

---

### Task 2: The Carrots and Kale snapshot

**Files:**
- Create: `conformance/harness/readme_fixture.py`
- Test: `conformance/test_00_harness.py` (new class)

**Interfaces:**
- Consumes: `srow`, `prow`, `bentry`, `card`, `briefing_view`, `standup_view`, `snapshot`, `NOW` from
  `harness.dashboard_fixture` (see their defaults there; override every visible text).
- Produces: `readme_snapshot() -> dict`, a complete `/api/state` snapshot.

- [ ] **Step 1: Write the failing tests** in a class `ReadmeSnapshot(unittest.TestCase)`, `s = readme_snapshot()`:
  - `test_sessions_by_section`: counting `r["section"]` over `s["sessions"]` gives exactly
    `{"high": 2, "medium": 4, "low": 1, "cleanup": 1, "parked": 1}`.
  - `test_medium_mixes_waiting_and_running`: Medium has at least one `waiting` and one non-waiting row, and at least
    one row has `harness == "oc"`.
  - `test_one_banner_for_new_comments`: `len(s["banner"]) == 1`, its `kind == "comments"`; the PR with the same `key`
    in `s["prs"]` has `alerting` true and `new_comments == banner["count"]`; every other PR has `alerting` false.
  - `test_pr_groups`: the set of `group` over `s["prs"]` is a superset of
    `{"approved", "changes", "ci_failed", "awaiting", "draft"}`.
  - `test_cards_briefing_and_recap_are_filled`: `s["briefing"]["enabled"]` and `s["standup"]["enabled"]` are true with
    non-empty `lines`; `s["release_notes"]` is non-empty and its first card has `loaded` true and tickets.
  - `test_only_invented_names`: `json.dumps(s)` contains none of `testorg`, `widget`, `gadget`, `ECHO-`, `octocat`
    (case-insensitive), and contains `carrotsandkale/`.

- [ ] **Step 2: Run and watch them fail**

  Run: `python3 conformance/run.py -p 'test_00_harness.py'`
  Expected: the new tests fail with `ModuleNotFoundError: ... readme_fixture`.

- [ ] **Step 3: Implement `readme_snapshot()`** in `conformance/harness/readme_fixture.py` (module docstring: what it
  is for and that it is invented data). Use this content; small wording changes are fine if a text runs past its row.
  Directories are `/work/<repo>`; a Claude Code `resume` is `cd /work/<repo> && claude --resume <key without cc->`.

  Sessions (`srow(key, section, ...)`):

  | key | section | state / kind | tab | title | other fields |
  |---|---|---|---|---|---|
  | `cc-picker` | high | waiting, turn-ended | 1 | Add the bunch-size picker to product pages | summary `Picker works for carrots, kale and beets; tests pass.`, needs `Open the PR against storefront now?`, prompt `Add a bunch-size picker (single, bunch, crate) to product pages.`, business 3120 / wall 4500 s, dir storefront |
  | `cc-charge` | high | running | 2 | Fix the double charge on reordered subscriptions | dir checkout, `updated` NOW-300 |
  | `cc-slots` | medium | waiting, permission | 3 | Migrate the delivery-slot calendar | needs `Allow edit of checkout/slots.py?`, dir checkout, business/wall 2400 s |
  | `oc-ses_kale42` | medium | waiting, turn-ended | — | Write the kale storage care guide | needs `Should the guide cover freezing too?`, resume `opencode --session ses_kale42`, dir storefront, business/wall 600 s |
  | `cc-sku` | medium | running | 4 | Rename SKU fields in the inventory export | dir inventory |
  | `cc-seeds` | medium | running, kind background | 5 | Re-import the spring seed catalogue | dir inventory |
  | `cc-footer` | low | waiting, turn-ended | — | Tidy the farm partner list in the footer | needs `Alphabetical, or grouped by region?`, dir storefront |
  | `cc-smoothie` | cleanup | ended | — | Spike: kale smoothie recommender | `orphan_reason` `no reply after 4 business hours`, dir storefront |
  | `cc-banner` | parked | waiting, turn-ended | 7 | Seasonal carrot banner | summary `On hold until the spring range is announced.`, dir storefront |

  PRs (`prow(number, group, repo=..., title=...)`), repo short names as above:

  | # | repo | group | title | other |
  |---|---|---|---|---|
  | 211 | storefront | approved | Add organic badges to product cards | |
  | 214 | checkout | approved | Bump the payments SDK | `ci="pending"`, `ci_wait=True` |
  | 208 | storefront | changes | Rework the produce search filters | `ci="pending"` |
  | 57 | inventory | ci_failed | Track harvest dates per batch | |
  | 219 | storefront | awaiting | Show delivery windows in the cart | `alerting=True`, `new_comments=3` |
  | 61 | inventory | awaiting | Low-stock alerts for leafy greens | |
  | 222 | storefront | draft | Draft: recipe ideas on kale pages | |

  Banner: one `bentry("comments", 219, repo=storefront, title=<PR 219's title>, count=3, since=NOW - 2700,
  business_seconds=2700.0)`.

  Briefing lines (`briefing_view(lines=...)`):
  - `- **Storefront:** Open the bunch-size picker PR (you); the search filters PR needs your changes.`
  - `- **Checkout:** The double-charge fix is in progress; the payments SDK bump is waiting on CI.`
  - `- **Inventory:** Harvest-date tracking fails CI on a time zone test.`

  Standup lines (`standup_view(lines=...)`):
  - `- **CK-142: Product pages:** Bunch-size picker built and tested.`
  - `- **CK-151: Checkout:** Found the cause of the double charge on reordered subscriptions.`
  - `Waiting on others: a review of the delivery windows PR.`

  Cards (`card(...)`): storefront, ref `v3.4.0`, tickets `CK-138 Organic badges` (note `Badges show on every certified
  product.`) and `CK-133 Bulk-buy discount` (`reverted: True`), `maintenance=2`, `copy` in the fixture's form
  (`storefront: not yet in prod (prod at v3.4.0)\nCK-138  Organic badges`); and checkout, ref `v1.9.2`, one ticket
  `CK-147 Gift notes at checkout` (note `Shoppers can add a note to gift boxes.`), `maintenance=0`, matching `copy`.

  Return `snapshot(sessions, prs, banner, cards, briefing, standup)`.

- [ ] **Step 4: Run the tests and the traceability check**

  Run: `python3 conformance/run.py -p 'test_00_harness.py' && python3 conformance/check_traceability.py`
  Expected: all pass, exit 0.

- [ ] **Step 5: Commit**

  ```bash
  git add conformance/harness/readme_fixture.py conformance/test_00_harness.py
  git commit -m "Carrots and Kale Store snapshot for the README screenshots (refs #3)"
  ```

---

### Task 3: The screenshot script and the two pictures

**Files:**
- Create: `conformance/make_readme_screenshots.py` (executable, `#!/usr/bin/env python3`)
- Create: `docs/dashboard.png`, `docs/dashboard-full.png` (generated)
- Modify: `.gitattributes` (add `docs/superpowers/ export-ignore` under the existing comment; the PNGs ship so the
  README's pictures work in an unpacked archive)
- Test: `conformance/test_00_harness.py` (new class)

**Interfaces:**
- Consumes: `StubTracker.set_background` (Task 1), `readme_snapshot()` (Task 2), `write` and `whole_page` from
  `make_screenshots`, `Browser`/`chrome_path` from `harness.browser`, `Sandbox` from `harness`, `NOW` from
  `harness.dashboard_fixture`.
- Produces: `background_type(path: str) -> str` and `main(argv: list) -> int` in `make_readme_screenshots`.
  Usage: `make_readme_screenshots.py <background image> [output dir]`; output dir defaults to `docs/` at the repo root
  (`os.path.join(os.path.dirname(HERE), "docs")`), whatever the current directory.

- [ ] **Step 1: Write the failing tests** in `ReadmeScreenshotArgs(unittest.TestCase)` (`import make_readme_screenshots
  as mrs`; conformance/ is on the path as for `harness`):
  - `test_background_type_by_extension`: `.png` → `image/png`, `.jpg` and `.JPEG` → `image/jpeg`, `.webp` →
    `image/webp`, `PAL.GIF` → `image/gif`.
  - `test_unsupported_extension_stops`: `background_type("x.bmp")` raises `SystemExit` whose message contains `x.bmp`.
  - `test_missing_or_folder_background_stops_before_chrome`: `mrs.main(["prog", "/nonexistent/pal.png"])` and
    `mrs.main(["prog", <a temp folder named "pal.png">])` each raise `SystemExit` whose message contains that path;
    patch `mrs.chrome_path` with `unittest.mock` to raise if called, proving the check comes first.
  - `test_no_arguments_prints_usage`: `mrs.main(["prog"])` raises `SystemExit` whose message starts with `usage:`.

- [ ] **Step 2: Run and watch them fail**

  Run: `python3 conformance/run.py -p 'test_00_harness.py'`
  Expected: the new tests fail with `ModuleNotFoundError: ... make_readme_screenshots`.

- [ ] **Step 3: Implement the script.** Module docstring in the style of `make_screenshots.py` (what it makes, from
  what, that nothing real is involved except the given background). `main` order: usage check; path is an existing
  file (`os.path.isfile`); `background_type`; `chrome_path()` (same message as `make_screenshots`); then:
  1. `Sandbox()`, `sb.write_config({})`, `sb.start_tracker(wait_poll=False)`, `StubTracker(sb.get("/")[1])` (as
     `states_state` does), `stub.set_state(readme_snapshot())`, `stub.set_background(<file bytes>, <type>)`.
  2. `Browser(1500, 1000, True)`, `fake_date(NOW)`, `goto(stub.url)`, `set_dark(True)`.
  3. Full picture: `height = whole_page(b, 1500)`, `write(out_dir, "dashboard-full", b.screenshot((0, 0, 1500, height)))`.
  4. Crop: bottom = `Math.ceil(document.querySelector('section.low').getBoundingClientRect().bottom + scrollY) + 24`;
     `b.resize(1500, bottom)`, `b.idle()`, `write(out_dir, "dashboard", b.screenshot((0, 0, 1500, bottom)))`. Taken
     in its own window size so the `cover`/`fixed` background scales as it would in a browser (spec).
  5. Close browser, stub and sandbox in `finally` blocks, as the existing script does.

- [ ] **Step 4: Run the tests**

  Run: `python3 conformance/run.py -p 'test_00_harness.py' && python3 conformance/check_traceability.py`
  Expected: all pass, exit 0.

- [ ] **Step 5: Generate the pictures**

  Run: `python3 conformance/make_readme_screenshots.py ~/Library/CloudStorage/Dropbox/Images/pal8000.png`
  Expected: two lines `.../docs/dashboard-full.png: <n> bytes` and `.../docs/dashboard.png: <n> bytes`.

- [ ] **Step 6: Look at both pictures** (open them with the Read tool). Check: dark scheme; the pal8000 picture behind
  the page; one yellow banner reading `3 new comments` for storefront#219; High (2), Medium (4) with an Active
  sessions divider, Low (1); the PR column with every group; in the full picture also Needs cleanup approval (1),
  Parked (1), Pick up here, Since last standup and two release cards, and no Done section; no text running past its
  row; the crop ends in the gap after Low. Fix texts in `readme_fixture.py` (re-run Task 2's tests) and regenerate if
  anything is off. If the stretched background in the full picture looks broken rather than just large, stop and
  report it instead of working around it.

- [ ] **Step 7: Confirm the source image is not staged, then commit**

  Run: `git status --short` (expected: only the files below; no `pal8000`, no `background.*`).

  ```bash
  git add conformance/make_readme_screenshots.py conformance/test_00_harness.py .gitattributes docs/dashboard.png docs/dashboard-full.png
  git commit -m "Generate the README dashboard screenshots (refs #3)"
  ```

---

### Task 4: README section, push and PR

**Files:**
- Modify: `README.md` (insert after the first paragraph, before `The dashboard listens on ...`)

- [ ] **Step 1: Add the pictures to the README:**

  ```markdown
  [![The dashboard in the dark colour scheme: sessions by priority, open pull requests and a new-comments banner](docs/dashboard.png)](docs/dashboard-full.png)

  *Click the picture for the full dashboard. All names and data in it are invented.*
  ```

- [ ] **Step 2: Run the whole suite** (the README is shipped; nothing else should move)

  Run: `python3 conformance/run.py`
  Expected: exit 0. If any test fails, check whether it also fails on `origin/main` before touching it, and report it.

- [ ] **Step 3: Commit and push**

  ```bash
  git add README.md
  git commit -m "README: sample dashboard screenshots (refs #3)"
  git push -u origin readme-screenshots-3
  ```
  The pre-push hook scans for secrets; if it warns that gitleaks is missing, scan `git diff origin/main` by hand first.

- [ ] **Step 4: Verify on GitHub:** open the branch's README
  (`https://github.com/dcltdw/agent-tracker/blob/readme-screenshots-3/README.md`) and confirm the crop shows and
  clicking it opens `docs/dashboard-full.png`.

- [ ] **Step 5: Open the PR** with the `dcltdw:opening-a-pr` skill, body `Closes #3`, and move the issue's board card
  (project 12) to In Progress. Do not merge: wait for dcltdw's approval.
