# 07. The dashboard

<!-- Specifies the web page the tracker serves and the HTTP routes behind it: GET /, GET /background, GET /api/state (the whole
JSON snapshot), the sections and cards the page draws, every button and what it sends, how and when the page refreshes, its
error banners, and the visual design (colours in both colour schemes, fonts, sizes, spacing, radii, breakpoints and the style of
each state). The data the page draws is defined by earlier stages and is referred to by rule: sessions in 03-engine.md,
the work log banner in 04-worklog.md, the pull-request column and banner in 05-pr-watcher.md, the briefing, recap and
"not yet in prod" cards in 06-model-features.md. Tests: conformance/test_07_dashboard.py. Reference pictures:
spec/screenshots/ (made by conformance/make_screenshots.py). -->

## Purpose

The tracker serves one self-contained HTML page on `127.0.0.1:<port>` that shows every session grouped by urgency, the user's
open pull requests, three model-written cards and the problems the tracker has, and refreshes itself every five seconds. All
text from sessions, pull requests and tickets is arbitrary, so the page only ever puts it on the screen as text. Its buttons send
the requests that earlier stages specify. A rebuild must look the same as well as behave the same: the colours, type, spacing and
per-state styles below are exact, and the pictures in `spec/screenshots/` show the result.

A rule that ends with *Browser-tested.* can be checked only in a browser: its tests drive headless Chrome, and they fail (they do not skip) when no Chrome is installed, unless `AGENT_TRACKER_SKIP_BROWSER=1` says the browser tests are skipped on purpose. Every other rule is checked without a browser: its routes, the background picture, the snapshot, and (for R-DSH-30 and R-DSH-104) the document's text. For a marked rule a text check can show only that a word, a number or a declaration is in the page, not that the page behaves or looks that way, so it does not take the marker off.

## Interfaces

### HTTP routes

| Method and path | Answer |
|---|---|
| `GET /` | The page: 200, `text/html; charset=utf-8` (R-DSH-01) |
| `GET /background` | The background picture of the page, or 404 (R-DSH-10 to R-DSH-14) |
| `GET /api/state` | The snapshot the page draws, JSON (R-DSH-20 to R-DSH-25) |
| `GET /api/health` | R-STO-07 to R-STO-09 |
| `POST /api/session/<key>/<action>` | `park`, `unpark`, `priority`, `tab`, `done`, `keep`, `delete` (R-ENG-60 to R-ENG-63, R-STO-91) |
| `POST /api/pr/<key>/dismiss` | R-PRW-61 to R-PRW-65, R-STO-91 |
| `POST /api/briefing/refresh`, `POST /api/standup/refresh` | 202 `{"ok": true}` (R-MOD-24, R-MOD-54) |
| `POST /api/release-notes/prod` | `{"repo", "ref"}` (R-MOD-70) |
| `POST /api/tabs/compact` | 200 `{"ok": true}` (R-ENG-80, R-DSH-08) |

Every route takes a query string and ignores it. Every other method and path is refused (R-DSH-03, R-DSH-06, R-DSH-08).

### Request headers

Every request carries a `Host` of `127.0.0.1:<port>` or `localhost:<port>` (R-DSH-04). A POST also carries `X-Agent-Tracker: 1`
and either no `Origin` or `http://127.0.0.1:<port>` (R-DSH-08). The page sends `X-Agent-Tracker: 1` and
`Content-Type: application/json` on every POST, and a JSON object as the body (`{}` when it has nothing to say).

### Where the background picture lives

`GET /background` reads `background.<ext>` from the folder that holds `dashboard.html` (the app folder), never from the state
directory. The tests copy the app to a temporary folder to put one there.

### The page's document contract

A rebuild may build the page any way it likes but the page must have these elements, with these `id`s and class names, because
the styles below and the tests name them (R-DSH-30):

| Element | Holds |
|---|---|
| `header` | `h1`, then `#tabs`, `#paused`, `#meta` (all three are `span`s) |
| `#alerts` | one `div.banner` for each tracker problem (R-DSH-66) |
| `#pr-banner` | one `div.pr-banner` for each PR alert (R-DSH-70) |
| `#layout` | `main#main` and `aside#prs`, in that order |
| `main#main` | one `section` per section of the agents (R-DSH-35) |
| `aside#prs` | the PR groups, then the "not yet in prod" cards (R-DSH-76, R-DSH-85) |

Inside them: `section.<name>` holds an `h2` and rows; a row is `div.row` (agents, cards) or `div.row.pr` (PRs) whose first child is
`div.top`; other lines are `div.line`; button bars are `div.actions`; badges are `span.badge`; the tab badge is
`span.badge.tab.<running|waiting|idle>`; the "Active sessions" separator is `div.divider`; muted text is `.dim`; empty-state text
is `div.empty`; the red CI text is `.ci-failed`. The sections below name each class where it is used.

## Rules

### The page and the other routes

- **R-DSH-01** `GET /` answers 200 with `Content-Type: text/html; charset=utf-8`, `Cache-Control: no-store`, a `Content-Length` equal to the length of the body, and one HTML document that is read from disk at every request (the same bytes each time). The document starts with `<!doctype html>` (so a browser draws it in standards mode; without it, quirks mode changes box heights and the look), its `<title>` is `Agents`, its `<html>` has `lang="en"`, it declares `<meta charset="utf-8">` and `<meta name="viewport" content="width=device-width, initial-scale=1">`, and it has a `<link rel="icon">` whose `href` is a `data:image/svg+xml,` URL that draws the thinking-face emoji 🤔 (`%F0%9F%A4%94`).
- **R-DSH-02** When the page file cannot be read, `GET /` answers 500 `{"error": "dashboard.html missing"}`.
- **R-DSH-03** `GET` of any path other than `/`, `/background`, `/api/state` and `/api/health` (for example `/index.html`, `/dashboard.html`, `/api/state/`, `/api`, `/static/x`) answers 404 `{"error": "not found"}`. A query string is ignored by every route: `/?x=1` is the page and `/api/state?x=1` the snapshot. What a path that begins with two slashes answers is unspecified.
- **R-DSH-04** Before the path is looked at, every `GET` checks the `Host` header: it must be exactly `127.0.0.1:<the port>` or `localhost:<the port>` (the port the request reached; letters compared as they are, so `LOCALHOST:<port>` fails), otherwise the answer is 403 `{"error": "bad host"}`. A missing `Host`, a `Host` without the port and `127.0.0.1.evil.example:<port>` fail too. This holds for `/`, `/background`, `/api/state`, `/api/health` and unknown paths alike.
- **R-DSH-05** Every answer, whatever its status, carries `Cache-Control: no-store` and a `Content-Length` equal to its body. JSON answers have `Content-Type: application/json`, and a body written with a comma and a colon each followed by one space (`{"error": "not found"}`, `{"ok": true}`). No answer carries an `Access-Control-` header.
- **R-DSH-06** Only `GET` and `POST` are served: `HEAD`, `PUT`, `DELETE`, `PATCH` and `OPTIONS` (so a CORS preflight too) answer 501 on every path, and what the body of that answer says is unspecified.
- **R-DSH-07** `GET /api/state` answers 200 `application/json` without needing any header but a good `Host`; it answers the clock-fresh snapshot of R-ENG-01 at the moment of the request. When the snapshot cannot be built it answers 500 `{"error": "snapshot failed: <message>"}` (for example R-LOG-46).
- **R-DSH-08** Every `POST`, whatever its path, is checked in this order and before the path is looked at (the pipeline in `03-engine.md` has the whole order): `Host` (403 `{"error": "bad host"}`), `X-Agent-Tracker` exactly `1` (403 `{"error": "missing X-Agent-Tracker header"}`; `true` is not `1`), then `Origin`, when one is sent, which must be `http://127.0.0.1:<port>` (403 `{"error": "foreign origin"}`). Then a path that is not one of the POST routes of the table answers 404 `{"error": "not found"}`, a trailing slash (`/api/briefing/refresh/`) making it unknown, and `POST /api/tabs/compact`, `POST /api/briefing/refresh` and `POST /api/standup/refresh` read no body: a body that is missing, `{}` or not JSON at all is all the same, and the query string is ignored. A page opened as `http://localhost:<port>/` can read the snapshot (R-DSH-04 allows that `Host`), but every button on it fails with the alert `Action failed: foreign origin`, because the `Origin` it sends is not the `127.0.0.1` one; the check is meant, not a bug.

### The background picture

- **R-DSH-10** `GET /background` answers 200 with the bytes of the first of `background.png`, `background.jpg`, `background.jpeg`, `background.webp` and `background.gif` (in that order) that is a file in the app folder, with `Content-Type` `image/png`, `image/jpeg`, `image/jpeg`, `image/webp` and `image/gif` respectively. When several exist the earlier one wins.
- **R-DSH-11** A symbolic link to a file counts as that file. A link whose target is missing, and a folder named `background.png`, do not count as a file: the search goes on to the next name.
- **R-DSH-12** With none of the five, `GET /background` answers 404 `{"error": "no background image"}`.
- **R-DSH-13** The folder is searched at every request, so a picture added, replaced or removed shows at the next page load without restarting the tracker. Quirk: a first-choice file that exists but cannot be read answers 404 `{"error": "no background image"}` even when a later name is readable.
- **R-DSH-14** The page asks for the picture through its style sheet (`url(/background)`, R-DSH-111); when the answer is 404 the page shows its plain background colour.

### The snapshot (`GET /api/state`)

- **R-DSH-20** The snapshot is a JSON object with exactly these members, always all present: `now` (epoch seconds, a number), `waiting_count` (an integer), `sessions` (a list), `health` (an object), `digest` (a list), `briefing` (an object), `standup` (an object), `release_notes` (a list), `prs` (a list), `banner` (a list) and `pr_health` (an object).
- **R-DSH-21** `health` is an object with exactly `last_poll` (epoch seconds, or `null` before the first poll), `oc_reachable` (`true`, `false`, or `null` when the `opencode` setting is off, R-SES-127), `oc_error` (a string, `""` when reachable or off) and `poll_seconds` (a number, R-STO-43).
- **R-DSH-22** `sessions` has one object per visible session, with exactly the twenty-one members of R-ENG-01, in the types of the sample under Formats: strings for `key`, `harness`, `title`, `state`, `lifecycle`, `priority`, `section`, `summary`, `needs`, `prompt`, `dir`, `resume`, `orphan_reason`; `kind` a string or `null`; `tab_no` an integer or `null`; `parked` a boolean; `waiting_since`, `business_wait_seconds`, `wall_wait_seconds`, `done_at` and `updated` numbers or `null`.
- **R-DSH-23** `digest` is a list of `{"month", "label", "command"}` objects (R-LOG-38); `release_notes` a list of cards (R-MOD-78); `briefing` and `standup` the objects of R-MOD-29 and R-MOD-57; `prs`, `banner` and `pr_health` those of R-PRW-40 to R-PRW-45.
- **R-DSH-24** With every optional feature off (`pr_watch`, `briefing`, `standup_recap`, `digest_reminder` false, `release_notes` empty) the snapshot still has every member and every member of each object: `prs`, `banner`, `digest` and `release_notes` are `[]`, `pr_health.enabled` false, and `briefing.enabled` and `standup.enabled` false with their other members present (`lines` `[]`).
- **R-DSH-25** The members of a snapshot taken from a full tracker (sessions in every section, pull requests in every group, banner entries of every kind, a briefing, a recap, a card and a pending digest) have the shapes of the complete sample under Formats: the same members, nested the same way, with values of the same JSON types.

### The page: skeleton and refresh

- **R-DSH-30** The page's `body` holds, in this order: `header` (an `h1` reading `Parallel Agents Lookout` with the `title` attribute `Agents and tickets and PRs, oh my!`, then `span#tabs`, `span#paused` and `span#meta`), `div#alerts`, `div#pr-banner`, and `div#layout` with `main#main` and `aside#prs`. Nothing is drawn by the server: the page starts with those containers empty and fills them from `GET /api/state`.
- **R-DSH-31** The page fetches `GET /api/state` as soon as it loads and then every 5000 milliseconds, each time with the fetch option `cache: "no-store"`, and draws the answer. A second request is never started to repair a failed one; the next one is simply the next tick. Browser-tested.
- **R-DSH-32** The page redraws only when the text of the snapshot (as JSON) differs from the last snapshot it drew: a poll that returns the same snapshot leaves the page's elements as they are (an open prompt, a scroll position and a typed value stay), and a changed one replaces everything it draws. Against a live tracker `now` changes at every poll, so every poll draws; typed text, an open menu and a selection survive only because they pause the redraw (R-DSH-33). Browser-tested.
- **R-DSH-33** While the user is working in the page the page does not redraw, so as not to close a menu or drop a selection. It is *paused* when the focused element is a `select` (reason `menu open`), when the focused element is an `input` (`typing`), or when some text is selected (`text selected`), checked in that order. A paused poll does not draw; it sets `#paused` to `Updates paused: <reason>. Click elsewhere to resume.` and still updates `#meta`. The first poll that finds none of the three clears `#paused` to empty text and then draws when the snapshot differs from the last one drawn (R-DSH-32). Browser-tested.
- **R-DSH-34** `#meta` reads `updated <time>` where `<time>` is the snapshot's `now` shown as the browser's `toLocaleTimeString()` (for example `updated 10:00:00 AM`), and `updated <time> (page error)` after a failed draw (R-DSH-102). Browser-tested.
- **R-DSH-35** `main#main` holds these sections in this order, each as `section.<class>` with an `h2`: `high` (High), `medium` (Medium), `low` (Low), `cleanup` (Needs cleanup approval), `parked` (Parked), `briefing` (Pick up here), `standup` (Since last standup), `done` (Done). The `briefing` section is drawn only when `briefing.enabled` is true, the `standup` section only when `standup.enabled` is true, and `done` only when it has at least one row. Browser-tested.
- **R-DSH-36** The `h2` of a session section reads `<label> (<count>)` with the number of rows in it (`High (2)`, `Needs cleanup approval (0)`); the section `h2` of `briefing` and `standup` is the label alone, followed by the muted text of R-DSH-90 and R-DSH-95. A session section with no rows (other than Done, which is not drawn) holds `div.empty` reading `Nothing here.`. Browser-tested.
- **R-DSH-37** A row is placed in the section named by its `section` member, in the order of `sessions`. Browser-tested.
- **R-DSH-38** When the snapshot has a pending digest (`digest` not empty), `#alerts` shows one `div.banner` per entry reading `Monthly digest due for <label>. Run: <command>`. Browser-tested.
- **R-DSH-39** The document title is `Agents`, with `(<waiting_count>) ` in front when `waiting_count` is above 0, and then `🔔 ` in front of that when `banner` is not empty: `Agents`, `(3) Agents`, `🔔 (3) Agents`, `🔔 Agents`. The title changes only when a snapshot is drawn: a paused, unchanged, failed or refused poll leaves it as it was. Browser-tested.

### Session rows

- **R-DSH-40** A session row is `div.row` with the class `waiting` when its `state` is `waiting` and its `section` is not `done`, and then its `section` name as a class (`row waiting high`, `row medium`, `row waiting parked`, `row done`). Its children are `div.top` and then, in this order and each only when it applies: the flagged line (R-DSH-47), the summary line (R-DSH-48), the needs line (R-DSH-49), the prompt (R-DSH-50), the where line (R-DSH-51) and `div.actions` (R-DSH-52). Browser-tested.
- **R-DSH-41** `div.top` holds, in this order: for a row in High, Medium, Low or Parked, a `select` with the options `High`, `Medium` and `Low` in that order (values `high`, `medium`, `low`) with the row's `priority` selected (rows in Needs cleanup approval and Done have no select); the tab badge when the row's `tab_no` is above 0 (R-DSH-42); a `span.badge` reading `OpenCode` when `harness` is `oc` and `Claude Code` otherwise; `span.title` with the row's `title`; and `span.state` (R-DSH-45). Browser-tested.
- **R-DSH-42** The tab badge is `span.badge.tab` with one more class, `running`, `waiting` or `idle`, and the text of `tab_no`. The class is `idle` when the row is `parked`, its `lifecycle` is `done` or `orphan`; else `running` when its `state` is `running`; else `waiting`. Its `title` attribute is `Terminal tab label: look for the tab showing this number. Click to change it.` Its background colour is the colour of the matching dot in the Terminal tab label (R-DSH-114). The badge is a plain `span` (no `tabindex`, no role, no key handler): it can be used with the mouse only. The only key the page binds is Enter in the prod-ref input (R-DSH-86). Browser-tested.
- **R-DSH-43** The `select` of a row, once changed, loses focus and sends the request of R-DSH-53 for the chosen value. Browser-tested.
- **R-DSH-45** `span.state` reads `<state>` followed, when `kind` is a non-empty string (not `null` and not `""`), by ` · <kind>` (` · ` is a space, a middle dot U+00B7 and a space), and for a `waiting` row whose `business_wait_seconds` is not `null` by ` · <business> business` and, when `wall_wait_seconds` is not `null`, ` (<wall> wall)`, the durations in the format of R-DSH-46: `waiting · turn-ended · 1h 0m business (1h 18m wall)`, `running · background`, `ended`. A waiting row's `span.state` has the extra class `wait`. Browser-tested.
- **R-DSH-46** A duration in seconds is shown as whole minutes `<m>m` below one hour, `<h>h <m>m` from one hour (minutes are the remainder), and `<d>d <h>h` from 24 hours (hours are the remainder); everything is rounded down; `null` shows as nothing. So 59 seconds is `0m`, 3600 is `1h 0m`, 4680 is `1h 18m`, 86400 is `1d 0h` and 183000 is `2d 2h`. The same format is used for `business_seconds` in the PR banner (R-DSH-71). Browser-tested.
- **R-DSH-47** A row with a non-empty `orphan_reason` has `div.line.dim` reading `Flagged: <orphan_reason>`. Browser-tested.
- **R-DSH-48** A row with a non-empty `summary` has `div.line` holding the summary as text. Browser-tested.
- **R-DSH-49** A `waiting` row with non-empty `needs` has `div.line.needs` holding `<strong>Needs: </strong>` and then the text of `needs`; a `needs` longer than 300 characters is cut to its first 299 characters followed by `…`. A `needs` of exactly 300 characters is shown whole. A row that is not waiting shows no needs line. Browser-tested.
- **R-DSH-50** A row with a non-empty `prompt` has a `details` element with the `summary` `Original prompt` and a `pre` holding the prompt as text (line breaks kept). A prompt opened by the user stays open when the page redraws, for as long as the row has the same `key`; closing it forgets that. Browser-tested.
- **R-DSH-51** Every row has `div.line.dim` holding the text `<dir>` followed by two spaces, a `code` element with the text of `resume`, a space and a `button` reading `Copy`. A click copies the `resume` text to the clipboard and changes the button's text to `Copied` for 1200 milliseconds, then back to `Copy`. Browser-tested.
- **R-DSH-52** A row has `div.actions` with these buttons, by `section`: High, Medium and Low `Park` and `Done`; Parked `Unpark` and `Done`; Needs cleanup approval `Mark done`, `Keep` and `Delete` (the `Delete` button has the class `danger`); Done none (no bar is drawn). Browser-tested.
- **R-DSH-53** A row button sends `POST /api/session/<key>/<action>` (`<key>` percent-encoded as JavaScript's `encodeURIComponent` does, so a key with a space or a slash stays one path segment) with the headers `X-Agent-Tracker: 1` and `Content-Type: application/json` and the body `{}`, the action being `park`, `done` (also for `Mark done`), `unpark`, `keep` or `delete`; the select sends `priority` with the body `{"priority": "<high|medium|low>"}`. Every body the page sends is JSON, compared as JSON (the page writes it without spaces, `{"priority":"high"}`). Whatever the answer, the page then fetches the snapshot at once (it does not wait for the next tick). When the answer is not a success, the page first shows a browser alert `Action failed: <text>` where `<text>` is the `error` of the JSON answer, else the status number. When the request gets no answer at all (the tracker is stopped, the connection is dropped) the page shows nothing, does not fetch the snapshot, and a button that R-DSH-61, R-DSH-86 or R-DSH-94 disables stays disabled until a later draw replaces it; this holds for every request of the page. Browser-tested.
- **R-DSH-54** A click on a tab badge asks for a new number with the browser prompt `New number for tab <N> (a tab that already has it swaps with this one):`, `<N>` being the current number and the proposed answer the same text of `<N>`. A cancelled prompt, a blank answer, or an answer equal to `<N>` after trimming sends nothing. The trimmed answer is converted as JavaScript's `Number()` does: an answer that is not a whole number of 1 or more (`0`, `-3`, `2.5`, `abc`, `1e1x`) shows the alert `The tab number must be a whole number of 1 or more.` and sends nothing. Any other answer sends `POST /api/session/<key>/tab` with the body `{"tab_no": <number>}`: `1e1` sends 10, `0x10` sends 16, `3.0` sends 3, `+5` sends 5, and `01` sends 1 (the comparison with `<N>` is on the text, so `01` is not "equal to 1"); then as R-DSH-53. Browser-tested.
- **R-DSH-55** In Medium, High and Low, a `div.divider` reading `Active sessions` is drawn once per section, directly before the first row that is not `waiting` and that follows a waiting row. A section whose rows are all waiting, or all not waiting, has none; a section is considered alone. Browser-tested.
- **R-DSH-56** All text of a row (title, summary, needs, prompt, directory, resume, reason) is put on the page as text. A title such as `<img src=x onerror="document.title='x'">` shows as those characters, creates no `img` element and runs nothing. Browser-tested.

### The header controls

- **R-DSH-60** `#tabs` holds the button `Renumber tabs` when the tab numbers of the rows (those above 0) sorted ascending are not exactly 1, 2, 3, ... (a gap, a repeat or a start above 1), and is empty otherwise, also when no row has a number. Its `title` attribute is `Renumber the Terminal tabs <numbers> to 1–<count>, keeping their order`, the numbers joined with `, ` and the dash an en dash (`Renumber the Terminal tabs 1, 2, 4, 6, 8 to 1–5, keeping their order`). Browser-tested.
- **R-DSH-61** A click on `Renumber tabs` disables the button and sends `POST /api/tabs/compact` with the body `{}` and the headers of R-DSH-53, then fetches the snapshot at once. When the answer is not a success it shows the alert `Renumber failed: <text>` (the text as R-DSH-53) and enables the button again. Browser-tested.

### Tracker messages

- **R-DSH-66** `#alerts` is rebuilt at every draw from up to three kinds of message, in this order, each a `div.banner`: `Tracker is not polling (last poll <duration> ago).` when `health.last_poll` is `null` or 0, or the snapshot's `now` is more than 30 seconds after it (the duration is `now - last_poll` in the format of R-DSH-46, so a `null` last poll shows the whole clock value as a duration); `OpenCode service unreachable: <oc_error>. OpenCode state is frozen.` when `health.oc_reachable` is false (`<oc_error>` is `unknown` when it is empty; `null` shows nothing, R-DSH-133); and the digest messages of R-DSH-38. Browser-tested.
- **R-DSH-133** When `health.oc_reachable` is `null` (the `opencode` setting is off, R-SES-127), `#alerts` holds no OpenCode message: the unreachable notice of R-DSH-66 appears only for `false`. Browser-tested.

### The PR banner

- **R-DSH-70** `#pr-banner` holds one `div.pr-banner` per `banner` entry, in the order of `banner`. An entry of kind `gh_unavailable` has only the members `id` (`gh-unavailable`), `kind` and `message` (`PR watcher: gh unavailable (<pr_error>)`; see the sample) and is one `span` with its `message`. Every other entry holds, in this order: a `span` with the label of R-DSH-71, the PR link (R-DSH-72), `span.pr-title` with the entry's `title`, a `span` reading `<business_seconds> business` (R-DSH-46: `1h 0m business`, `0m business`), and a `button` reading `Dismiss`. Browser-tested.
- **R-DSH-71** The label is `✅ Approved` for kind `approved`, `✋ Changes requested` for `changes`, `❌ CI failed` for `ci_failed`, `💬 New comments` for `comments` when the entry has no numeric `count`, and for `comments` with a numeric `count` `💬 ` followed by the comment count of R-DSH-73. Any other kind is shown as its own text. (The emoji are U+2705, U+270B, U+274C and U+1F4AC.) Browser-tested.
- **R-DSH-72** The PR link is an `a` with the text `<repo>#<number>`. When the entry's (or row's) `url` begins with `http://` or `https://` in lower case (`HTTPS://x` is not linked) the link has that `href`, `target` `_blank` and `rel` `noopener`; otherwise it has no `href` at all (so a `javascript:` URL is never linked). Browser-tested.
- **R-DSH-73** The comment count is `<n>` followed by `+` when `capped` is true, then ` new comment` and an `s` unless `n` is 1 and `capped` is false: `1 new comment`, `2 new comments`, `20+ new comments`, `1+ new comments`, `0 new comments`. Browser-tested.
- **R-DSH-74** `Dismiss` sends `POST /api/pr/<key>/dismiss` with the body `{"dimension": "<the entry's dimension>"}` and the headers of R-DSH-53, then fetches the snapshot at once. When the answer is not a success it shows the alert `Dismiss failed: <text>` (text as R-DSH-53). Browser-tested.

### The pull-request column

- **R-DSH-76** When `pr_health.enabled` is true, `aside#prs` holds a `section.g-<group>` for each of the groups `approved` (Approved), `changes` (Changes requested), `ci_failed` (CI failed), `awaiting` (Awaiting review) and `draft` (Draft), in that order and only those that have a PR, each with `h2` `<label> (<count>)` and the PR rows of that group in the order of `prs`. When `prs` is empty it holds `div.empty` reading `No open PRs` instead. When `pr_health.enabled` is false none of this is drawn. The cards of R-DSH-85 follow. Browser-tested.
- **R-DSH-77** A PR row is `div.row.pr` with the classes `g-<group>`, `ci-approved` when its group is `ci_failed`, it is not a draft and its `review` is `approved` (the PR that failed CI although a reviewer approved it), and `alerting` when `alerting` is true. Its `div.top` holds the PR link (R-DSH-72), `span.title` with the title, and the badges of R-DSH-78; below it `div.line.dim` (R-DSH-79) closes the row. A PR row has no buttons. Browser-tested.
- **R-DSH-78** The badges of a PR row, in order, each a `span.badge`: the review badge, which reads `Draft` when `draft` is true, else `Approved`, `Changes requested` or `Awaiting review` for `review` `approved`, `changes` or `pending` (any other review value is shown as its own text), and is drawn only when that text differs from the label of the row's group (so a row in Approved shows none, and a failed-CI row shows `Approved` or `Awaiting review`); `Waiting on CI` when `ci_wait` is true; and the comment count of R-DSH-73 when `new_comments` is above 0 (`new_comments_capped` giving the `+`). Browser-tested.
- **R-DSH-79** The closing line of a PR row is `div.line.dim` with a `span` reading `CI <ci>` (`CI passed`, `CI pending`, `CI failed`), which has the class `ci-failed` when `ci` is `failed`, and then the text ` · updated <ago>`, where `<ago>` is `just now` when the PR's `updated` is less than 60 seconds before the snapshot's `now` (or after it), and otherwise the duration of R-DSH-46 followed by ` ago` (`2h 0m ago`, `1d 3h ago`). Browser-tested.

### The cards

- **R-DSH-85** After the PR groups, `aside#prs` holds one `section.release` for each entry of `release_notes`, in order, whether or not the PR watcher is enabled. Its `h2` reads `<name>: not yet in prod` and its `div.row` holds `div.top` with, in order: `span.dim` reading `prod at`; an `input.ref` whose value is the card's `ref`, whose placeholder is `tag or commit` and whose `aria-label` is `<name> prod ref`; a `button` reading `Save`; `span.dim` reading `set <day>` when `set_at` is not `null` or 0 (the day as R-DSH-91); a `button` reading `Copy` when `copy` is not empty. Browser-tested.
- **R-DSH-86** `Save`, and the Enter key in the input, send `POST /api/release-notes/prod` with the body `{"repo": "<repo>", "ref": "<the input's text with surrounding whitespace removed>"}` and the headers of R-DSH-53. The button is disabled until the answer arrives; when the answer is not a success the page shows the alert `Could not save: <text>` (text as R-DSH-53); then the focused element loses focus and the page fetches the snapshot at once. Browser-tested.
- **R-DSH-87** `Copy` on a card copies the card's `copy` text to the clipboard and shows `Copied` for 1200 milliseconds as R-DSH-51 says. Browser-tested.
- **R-DSH-88** Below `div.top` the card shows, in the first of these cases that applies: when `error` is not empty, `div.line.ci-failed` with the error, always first; then, when `ref` is empty, `div.empty` `Type the tag or commit prod runs, then Save.`; when `loaded` is false, `div.empty` `Checking…` (not drawn when there is an error); when `tickets` is empty and `maintenance` is 0, `div.empty` `Up to date with <branch>.`; otherwise `div.line.dim` `<n> ticket(s) not yet in prod` (`1 ticket not yet in prod`, `2 tickets not yet in prod`, `0 tickets not yet in prod` when only maintenance remains), one `div.rn` per ticket, `div.line.dim` `+ <n> maintenance update(s)` when `maintenance` is above 0 (`+ 1 maintenance update`, `+ 3 maintenance updates`), and, when `truncated` is true, `div.line.dim` `Showing the newest 250 commits; older ones in the range are not listed.` Browser-tested.
- **R-DSH-89** A `div.rn` holds `span.rn-key` with the ticket `key`, a `span` with its `title` followed by ` (includes a revert)` when `reverted` is true, and then either `div.rn-note` with the `note` (when it is not empty) or `span.badge` reading `no note`. Browser-tested.

### The briefing and the recap

- **R-DSH-90** The `h2` of the briefing section is `Pick up here` followed by `span.when`: nothing when there is no time, else ` · refreshed <time>` when `refreshed_at` is above `written_at` (`written_at` 0 when `null`), otherwise ` · written <time>` (using `written_at`); `<time>` is the day of R-DSH-91 and a space before the clock of R-DSH-91 unless the time is on the browser's current day, in which case it is the clock alone. When both times are `null` there is no `span.when`. Browser-tested.
- **R-DSH-91** A *day* is the browser's `toLocaleDateString` with weekday and month shortened and the day numeric (`Tue, Mar 3`, not `Mar 03`); a *clock* is its `toLocaleTimeString` with two-digit hour and minute (`09:00 AM`); both in the browser's own time zone and locale. (A browser may put a narrow no-break space before `AM` or `PM`; it counts as the space.) Browser-tested.
- **R-DSH-92** The briefing card is `div.row.briefing`, in this order: when `running`, `div.line.dim` `Writing the briefing…`; when `error` is not empty, `div.line.needs` reading `Briefing failed: <error>` when `status` is `failed` and `Last attempt failed: <error>` otherwise; when `lines` is empty and the briefing is not running and there is no error, `div.empty` `No briefing yet.`; each of `lines` as R-DSH-93; and `div.actions` with the button `Refresh`, which is disabled while `running` is true. Browser-tested.
- **R-DSH-93** A text line (of the briefing and of the recap) is a `div.line`. A line of the form `- **<name>** <text>` is exactly `- **`, one or more characters other than `*` (`<name>`, which may contain spaces), `**`, optional whitespace and `<text>` (the rest of the line). It is drawn as a `b` holding only `<name>`, followed by a text node of a space and `<text>`. Any other line (`-  **C** x` with two spaces after the dash is one) is drawn as its text with one leading `- ` removed, so `- - x` shows `- x`. The `b` of a card is semibold and the accent colour (R-DSH-123). Browser-tested.
- **R-DSH-94** `Refresh` in the briefing card disables itself and sends `POST /api/briefing/refresh` with the body `{}` and the headers of R-DSH-53, then fetches the snapshot at once; when the answer is not a success it shows the alert `Refresh failed: <text>` (text as R-DSH-53) and enables the button again; on success the button stays disabled until the next draw replaces it. Browser-tested.
- **R-DSH-95** The `h2` of the recap section is `Since last standup` followed, only when `fresh` is true and `covers_from` and `ok_at` are set, by `span.when` ` · since <day> <clock of covers_from> · <refreshed|written> <clock of ok_at>`, `refreshed` when `refreshed` is true and `written` otherwise (`Since last standup · since Mon, Mar 2 11:00 AM · written 09:15 AM`). Browser-tested.
- **R-DSH-96** The recap card is `div.row.standup`, in this order: when `running`, `div.line.dim` `Writing the recap…`; when `error` is not empty, `div.line.needs` reading `Recap failed: <error>` when `status` is `failed` and `Last attempt failed: <error>` otherwise; then, when `fresh` is true, `div.line.dim` `Epic grouping incomplete: <jira_error>` when `jira_error` is not empty, `div.empty` `Nothing logged since the last standup.` when `lines` is empty, and each of `lines` as R-DSH-93; when `fresh` is false and the recap is not running, `div.empty` reading `Next recap at <recap_time>.` on a business day and `No recap today (not a business day).` otherwise; and `div.actions` with `Refresh` (disabled while `running`), which sends `POST /api/standup/refresh` and behaves as R-DSH-94. Browser-tested.

### Failures

- **R-DSH-100** When the request for the snapshot fails (the tracker is stopped, the connection is refused or the answer is not JSON) the page replaces `#alerts` with the one banner `Cannot reach the tracker at this address. Is it running?` and draws nothing else: the rest of the page stays as it was. The first later poll that returns a snapshot different from the last drawn one redraws the page and `#alerts`. Quirk: a snapshot identical to the last drawn one redraws nothing, so the banner stays until the data changes (with the real clock `now` changes at every poll). Browser-tested.
- **R-DSH-102** When drawing a snapshot throws (for example `sessions` is `null`), the page replaces `#alerts` with the one banner `The tracker is running, but this page failed to draw it: <error>. Details are in the browser console.` (`<error>` is the error as the browser prints it, such as `TypeError: Cannot read properties of null (reading 'filter')`), sets `#meta` to `updated <time> (page error)`, writes the text `dashboard render failed` and the error to the browser console (`console.error`), and does not remember the snapshot as drawn, so the next poll tries again. The status of the answer is not looked at: an answer with an error status that holds JSON is taken as a snapshot, so `{"error": "snapshot failed: <message>"}` (R-DSH-07) takes this path too, with `#meta` reading `updated Invalid Date (page error)` and an error such as `TypeError: Cannot read properties of undefined (reading 'filter')`. The page is drawn in this order: `main`, the header button, the PR column, the PR banner, the tracker messages, the document title and `#meta`; a throw leaves everything before the failing step already replaced by the new snapshot and the rest as it was. Browser-tested.

### Security and the page's requests

- **R-DSH-103** The page never builds markup from data: its served text contains none of `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write` and `eval(`, and it contains no `<script src` and no `<link rel="stylesheet"`: it is one document with one inline script and one inline style sheet and loads nothing from another origin.
- **R-DSH-104** The only requests the page's script makes are `GET /api/state` and the six `POST` paths of R-DSH-53, R-DSH-61, R-DSH-74, R-DSH-86 and R-DSH-94: `/api/session/<key>/<action>`, `/api/pr/<key>/dismiss`, `/api/briefing/refresh`, `/api/standup/refresh`, `/api/release-notes/prod`, `/api/tabs/compact`; every one is a relative path on the page's own origin.

### Visual design

The values below are exact. "Computed value" means what a browser reports for the element's computed style (Chrome's `getComputedStyle`), so shorthand sizes read like `12px 20px` and colours are given as the six-digit hex of the colour (a colour with transparency as `rgba(...)`). The tests read the style tables of Formats and check each row in Chrome, in both colour schemes; they also check the other way round that every declaration of the page's style sheet has a row, so a rule the tables leave out fails. A plain text check (no browser) covers only what a text can show: the colour literals, the sizes and the class names of the served style sheet. The look itself, drawn, is checked by pixel samples and by box sizes (R-DSH-130, R-DSH-131), and the reference pictures in `spec/screenshots/` show it (R-DSH-132).

- **R-DSH-110** The page declares `color-scheme: light dark`, uses the light palette by default and the dark palette (the *Dark* column below) when the browser prefers a dark colour scheme (`@media (prefers-color-scheme: dark)`). Only the colours of the palette table change between schemes; sizes and spacing never do. Browser-tested.
- **R-DSH-111** The `body` has margin 0, text colour `fg`, and the background `bg` colour plus the picture of `GET /background` (R-DSH-14): `no-repeat`, centred both ways, `cover`, `fixed`. The `body` font is 14px with line height 1.4 (19.6px) in the stack `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`; every `button`, `select` and `input` takes the whole font of its parent (`font: inherit`: family, weight and line height, not the family alone) at 12px: so their line height is 16.8px (1.4 of 12px, except `select`, which keeps `normal`) and the Dismiss button of the PR banner is semibold (600) like the banner, while the others are regular (400). Browser-tested.
- **R-DSH-112** The palette is this table. *Light* applies in the light scheme, *Dark* in the dark one (`=` means the same). Roles: `bg` the page; `fg` normal text; `muted` secondary text (meta line, badges, dim lines); `card` the fill of rows and controls; `line` borders and rules; `high`, `medium` and `low` the priority section marks (and the hover colour of Delete); `accent` the blue used for waiting rows, links in PR rows, the card headings and the hover border; `warn-bg` and `warn-fg` the tracker-problem banner; `ci-bad` red CI text; `pr-*` the pull-request group colours. Browser-tested.

  | Role | Light | Dark |
  |---|---|---|
  | `bg` | `#fafafa` | `#161618` |
  | `fg` | `#1d1d1f` | `#ececf0` |
  | `muted` | `#6b6b70` | `#9a9aa3` |
  | `card` | `#fff` (`#ffffff`) | `#222226` |
  | `line` | `#d8d8dc` | `#3a3a40` |
  | `high` | `#c62828` | = |
  | `medium` | `#b26a00` | = |
  | `low` | `#2e7d32` | = |
  | `accent` | `#0b5fff` | `#6ea0ff` |
  | `warn-bg` | `#ffe08a` | = |
  | `warn-fg` | `#000` (`#000000`) | = |
  | `ci-bad` | `#b71c1c` | `#ff8a80` |
  | `pr-approved` | `#00897b` | `#26a69a` |
  | `pr-changes` | `#c2185b` | `#f06292` |
  | `pr-ci_failed` (yellow) | `#e0a800` | `#ffca28` |
  | `pr-ci_approved` (hot pink) | `#ff1493` | `#ff5cb8` |
  | `pr-awaiting` | `#5e35b1` | `#9575cd` |
  | `pr-draft` | `#78909c` | `#b0bec5` |

- **R-DSH-113** These colours do not change with the scheme: the "Updates paused" chip is white (`#fff`) on magenta `#d000d0`; the heading mark of Needs cleanup approval is `#8e24aa`; the PR banner is black (`#000`) text on bright yellow `#ffd400` with a black bottom border and white (`#fff`) buttons with black text and a black border; the tab badge text is black; the tab badge fills are `#64b5f6` (running), `#ffd400` (waiting) and `#d0d0d4` (idle); inline `code` is grey with transparency, `rgba(127, 127, 127, 0.15)`. Browser-tested.
- **R-DSH-114** The tab badge colours are those of the dot in the Terminal tab label (R-ENG-68): blue for a running session, yellow for a waiting one, light grey for idle (parked, done or flagged for cleanup). Browser-tested.
- **R-DSH-115** Type: headings `h1` 18px bold; section `h2` 13px, uppercase, letter spacing 0.06em (0.78px); everything in a card 14px unless a rule says 12px (state text, dim lines, buttons, inputs, `details` summary and prompt, empty text, notes) or 11px (badges, the "Active sessions" divider). Monospace text (`code`, the opened prompt, a ticket key) is 12px in `ui-monospace, Menlo, monospace`. Browser-tested.
- **R-DSH-116** Each row of the style tables (Formats) holds: the computed value of the property on the first element of the full page (drawn in a window 1600 pixels wide) that matches the selector is the *Light* value in the light scheme and the *Dark* value in the dark scheme (`=`: the same as Light). The selectors name the elements of the document contract; the full page is the page drawn for a snapshot that has sessions in every section, a tab number of every colour, pull requests in every group (one of them approved with failing CI, one alerting), a banner entry of every kind, a card with tickets, a card with no ref, a briefing and a recap, and a pending digest (the tests build one). Browser-tested.
- **R-DSH-117** At a window 1500 pixels wide or wider the page has two columns: `#layout` is a grid whose columns are the first `minmax(0, 1100px)` (so `main` is exactly 1100px wide, padding included, when the window is wider than 1100px) and the second `minmax(380px, 1fr)` (the rest of the window: 400px at a 1500px window, 500px at 1600px), the PR column `aside` standing at the right of the agents with its top aligned with the top of `main`. Below 1500 pixels `#layout` is a single column of the whole window width and the PR column sits below the last section of `main` (below Done), starting at the left edge: `main` and `aside` are each as wide as the window up to 1140px (the 1100px `max-width` of the content plus 40px of padding). Browser-tested.
- **R-DSH-118** Quirk. The page's media query for 1500 pixels also sets `max-width: none` on `aside`, but the plain `aside` rule that follows it in the style sheet sets `max-width: 1100px` again and wins: in a window wider than 2240px the PR column stops growing at 1140px (1100px plus padding) while its grid column goes on growing. A rebuild must keep that. Browser-tested.
- **R-DSH-119** A PR row has a 5px solid left border in its group's colour (`pr-approved`, `pr-changes`, `pr-ci_failed`, `pr-awaiting`, `pr-draft`), and `pr-ci_approved` (hot pink) instead of yellow for the `ci-approved` row; the heading mark of each PR group is the same colour. An alerting PR row also gets a 2px solid outline in that colour and a fill that is 14% of that colour mixed with `card` (in sRGB): for the light Approved row `#00897b` at 14% over `#ffffff`, that is a pale teal, `rgb(219, 238, 237)` (each channel of the mix within one of the exact value). Browser-tested.
- **R-DSH-120** A hovered `button` gets the border colour `accent` (the rows of the state styles table, which also say that nothing else changes on hover). A hovered `button.danger` (Delete) gets the border colour `high` and the text colour `high`. The PR banner buttons follow the same hover rule, so their border turns `accent` on hover. Browser-tested.
- **R-DSH-121** The "Updates paused" chip (`#paused`, R-DSH-33) is hidden (`display: none`) while empty, and while it has text it is bold (700) 18px text with line height 1.2 (21.6px), white on `#d000d0`, padding `1px 10px`, radius 6px: the size of the title, so that showing it does not move the page. Browser-tested.
- **R-DSH-122** A done row is drawn at 55% opacity (`opacity: 0.55`); a waiting row (not done) has a 5px solid left border in `accent`; a session row that is neither keeps the plain 1px `line` border all round. Browser-tested.
- **R-DSH-123** In the briefing and recap cards the bold lead (`b`) is semibold (600) in `accent`, so that initiative names are one colour, not the body text's. The muted `span.when` of an `h2` is not uppercase, has no letter spacing, is regular weight (400) and `muted`. Browser-tested.
- **R-DSH-124** The heading mark of a section is a 4px solid left border on its `h2`: `high` for High, `medium` for Medium, `low` for Low, `#8e24aa` for Needs cleanup approval, `accent` for Pick up here, Since last standup and the "not yet in prod" cards, and `line` for Parked and Done. Browser-tested.
- **R-DSH-125** The "Active sessions" divider is a row of muted 11px uppercase text, letter spacing 0.08em (0.88px), with a 1px `line` rule growing on each side of it, 10px apart. Browser-tested.
- **R-DSH-126** The `Dismiss` button of a PR banner entry and the other controls are plain buttons: 12px, padding `2px 8px`, radius 6px, 1px `line` border, `card` fill, `fg` text, pointer cursor; a `select` and the prod-ref `input` are the same (the input has padding `2px 6px` and is 7em, 84px, wide). Browser-tested.
- **R-DSH-127** Row structure: a row has a 1px `line` border, radius 8px, `card` fill, padding `10px 12px` and a bottom margin of 8px; its first line (`div.top`) is a wrapping flex row with 8px gaps whose title grows from a 300px basis (120px in a PR row, 200px in a banner entry); a section starts 22px below the previous one; `main` and `aside` have padding `12px 20px 60px`; the header has padding `12px 20px`, a 1px `line` bottom border and a 16px gap between its children, aligned on their text baseline, and it never wraps (`flex-wrap: nowrap`). Also part of the look and not in a table row of its own: every `h2` is bold (700) by the browser's default; the `title` class is semibold (600) wherever it is used, so a PR row's title is semibold; links in PR rows keep the browser's underline (only the PR banner's links set it explicitly); there is no `overflow-wrap` or `word-break` rule, so a long unbroken directory, title or ref runs past the row instead of wrapping; no focus style is set (the browser's own outline shows); a disabled button looks exactly like an enabled one (same colours, still a pointer cursor); and the tab badge is `display: inline-block`, which computes to `block` as a flex item. Browser-tested.
- **R-DSH-128** Banners: a tracker-problem banner (`div.banner`) is `warn-fg` bold (600) text on `warn-bg` with padding `8px 20px`, and `#alerts` has no margin or padding; a PR banner entry (`div.pr-banner`) is a wrapping flex row, 10px gaps, items centred, padding `8px 20px`, semibold black text on `#ffd400` with a 1px black bottom border; its links are black and underlined and its `span.pr-title` is regular weight (400) and grows from a 200px basis. Browser-tested.
- **R-DSH-129** `.ci-failed` text (the `CI failed` text of a PR row and a card's error line) is bold (700) in `ci-bad`. Browser-tested.
- **R-DSH-130** In the full page (R-DSH-116, a window 1600 pixels wide and tall enough to show all of it), in both colour schemes, the pixel in the middle of each of these is the colour of its role: the 5px left border of a waiting row (`accent`), of the PR rows of each group (`pr-approved`, `pr-changes`, `pr-awaiting`, `pr-draft`, `pr-ci_failed` yellow, and `pr-ci_approved` hot pink on the approved failed-CI row); the 4px marks at the left of each section heading (`high`, `medium`, `low`, `line` for Parked, `#8e24aa` for Needs cleanup approval, `accent` for Pick up here, Since last standup and the cards, the group colours for the PR groups); the fill of a plain row (`card`), of a done row (55% of `card` over `bg`), of an alerting PR row (14% of its group colour over `card`) and its 2px outline in the group colour; the tracker banner (`warn-bg`); the PR banner (`#ffd400`) and its black bottom line; the three tab badges (`#64b5f6`, `#ffd400`, `#d0d0d4`); the page (`bg`); the line under the header (`line`) and the rule of the "Active sessions" divider (`line`); and the "Updates paused" chip (`#d000d0`). Each sample is taken from where there is no text, so the result does not depend on the fonts installed. The tests take the samples from a screenshot, so a rebuild whose computed styles are right but whose drawing differs still fails. Browser-tested.
- **R-DSH-131** In the full page the boxes have the sizes and places of the geometry table of Formats at windows 1500, 1440 and 700 pixels wide: every measure there is independent of the installed fonts (heights come from the 1.4 line height, widths from the layout of R-DSH-117). Browser-tested.
- **R-DSH-132** (untestable: whether two pages look alike to a person is a judgement a test cannot make) A rebuild drawn in the states of the reference pictures looks the same as they do: letter shapes, the weight of the text, emoji, spacing that is not measured, and the feel of hover and focus. Manual check: run `AGENT_TRACKER_IMPL=<rebuild> python3 conformance/make_screenshots.py /tmp/rebuild-shots`, then compare each picture with the one of the same name in `spec/screenshots/`, side by side; the clock texts and the letter shapes may differ with the fonts installed, nothing else may.


## Formats

### A complete `GET /api/state`

What the tracker answers (R-DSH-20 to R-DSH-25; the sample fixes the shapes, not the values a given state would give) with one waiting session, one approved PR with three new comments, a banner with the `gh` warning first (as R-PRW-43 says, which is why `pr_health.ok` is false), then the approval and the comments, a pending digest, a briefing, a recap and one card. The clock is 10:00 UTC on Tuesday 3 March 2026. Members that are lists hold more than one object in a busy tracker; `briefing`, `standup` and the card are as stage 6 specifies them, and the PR and banner objects as stage 5 does.

```json
{
  "now": 1772532000.0,
  "waiting_count": 1,
  "sessions": [
    {
      "key": "cc-0b9c1f3e-1111-2222-3333-444455556666",
      "harness": "cc",
      "title": "Fix the widget loader",
      "state": "waiting",
      "kind": "turn-ended",
      "lifecycle": "active",
      "priority": "medium",
      "tab_no": 1,
      "parked": false,
      "section": "medium",
      "waiting_since": 1772530200.0,
      "business_wait_seconds": 1800.0,
      "wall_wait_seconds": 1800.0,
      "summary": "",
      "needs": "Shall I open the PR?",
      "prompt": "Fix the widget loader",
      "dir": "/work/widgets",
      "resume": "cd /work/widgets && claude --resume 0b9c1f3e-1111-2222-3333-444455556666",
      "orphan_reason": "",
      "done_at": null,
      "updated": 1772530200.0
    }
  ],
  "health": {
    "last_poll": 1772532000.0,
    "oc_reachable": true,
    "oc_error": "",
    "poll_seconds": 5
  },
  "digest": [
    {
      "month": "2026-02",
      "label": "February 2026",
      "command": "~/.agent-tracker/app/bin/worklog-digest 2026-02"
    }
  ],
  "briefing": {
    "enabled": true,
    "day": "2026-03-03",
    "lines": [
      "- **Widgets:** Merge the loader PR (you)."
    ],
    "status": "ok",
    "error": "",
    "written_at": 1772528400.0,
    "refreshed_at": null,
    "running": false
  },
  "standup": {
    "enabled": true,
    "lines": [
      "- **895: Widgets platform:** Widget loading now retries once."
    ],
    "status": "ok",
    "error": "",
    "jira_error": "",
    "covers_from": 1772449200.0,
    "ok_at": 1772529300.0,
    "refreshed": false,
    "running": false,
    "fresh": true,
    "business_day": true,
    "recap_time": "10:45"
  },
  "release_notes": [
    {
      "repo": "testorg/widgets",
      "name": "widgets",
      "ref": "v1.2.3",
      "set_at": 1772446200.0,
      "checked_at": 1772532000.0,
      "error": "",
      "branch": "main",
      "loaded": true,
      "tickets": [
        {
          "key": "ECHO-123",
          "title": "Widget loader",
          "note": "Widgets now load faster.",
          "reverted": false
        }
      ],
      "maintenance": 1,
      "truncated": false,
      "copy": "widgets: not yet in prod (prod at v1.2.3)\nECHO-123  Widget loader: Widgets now load faster.\n+ 1 maintenance update"
    }
  ],
  "prs": [
    {
      "key": "pr-testorg-widgets-12",
      "group": "approved",
      "repo": "testorg/widgets",
      "number": 12,
      "title": "Fix the widget",
      "url": "https://example.test/testorg/widgets/pull/12",
      "draft": false,
      "review": "approved",
      "ci": "passed",
      "updated": 1772528400.0,
      "alerting": true,
      "ci_wait": false,
      "new_comments": 3,
      "new_comments_capped": false
    }
  ],
  "banner": [
    {
      "id": "gh-unavailable",
      "kind": "gh_unavailable",
      "message": "PR watcher: gh unavailable (gh api graphql: exit 4: not logged in)"
    },
    {
      "id": "pr-testorg-widgets-12:review",
      "key": "pr-testorg-widgets-12",
      "dimension": "review",
      "kind": "approved",
      "repo": "testorg/widgets",
      "number": 12,
      "title": "Fix the widget",
      "url": "https://example.test/testorg/widgets/pull/12",
      "since": 1772532000.0,
      "business_seconds": 0.0
    },
    {
      "id": "pr-testorg-widgets-12:comments",
      "key": "pr-testorg-widgets-12",
      "dimension": "comments",
      "kind": "comments",
      "repo": "testorg/widgets",
      "number": 12,
      "title": "Fix the widget",
      "url": "https://example.test/testorg/widgets/pull/12",
      "since": 1772532000.0,
      "business_seconds": 0.0,
      "count": 3,
      "capped": false
    }
  ],
  "pr_health": {
    "enabled": true,
    "ok": false,
    "error": "gh api graphql: exit 4: not logged in",
    "last_poll": 1772532000.0
  }
}
```

In `health`, `oc_reachable` is `true`, `false`, or `null` when the `opencode` setting is off (R-SES-127).

### The page's requests

Every POST the page makes (one example each):

```
POST /api/session/cc-0b9c1f3e-1111-2222-3333-444455556666/park      {}
POST /api/session/cc-0b9c1f3e-1111-2222-3333-444455556666/priority  {"priority": "high"}
POST /api/session/cc-0b9c1f3e-1111-2222-3333-444455556666/tab       {"tab_no": 3}
POST /api/pr/pr-testorg-widgets-12/dismiss                          {"dimension": "review"}
POST /api/briefing/refresh                                          {}
POST /api/standup/refresh                                           {}
POST /api/release-notes/prod                                        {"repo": "testorg/widgets", "ref": "v1.2.3"}
POST /api/tabs/compact                                              {}
```

All with `X-Agent-Tracker: 1` and `Content-Type: application/json`. The answers are 200 `{"ok": true}` (202 for the two refreshes) or `{"error": "<text>"}` with a 4xx or 5xx status.

### Style tables

Header of every table: `| Element | Property | Light | Dark |`. `=` in *Dark* means the Light value. The selectors are CSS selectors that match elements of the full page (R-DSH-116); `::before` and `::after` name the pseudo-elements. The page is 1600 pixels wide, its "Updates paused" chip (`#paused`) shows text (R-DSH-33, R-DSH-121), and `<origin>` stands for the scheme, host and port the page was loaded from. A family `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif` is the stack of R-DSH-111 (some Chrome versions report `BlinkMacSystemFont` as `"system-ui"`; the two count as the same).

#### Page

| Element | Property | Light | Dark |
|---|---|---|---|
| `html` | color-scheme | light dark | = |
| `body` | margin | 0px | = |
| `body` | font-size | 14px | = |
| `body` | line-height | 19.6px | = |
| `body` | font-family | -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif | = |
| `body` | color | #1d1d1f | #ececf0 |
| `body` | background-color | #fafafa | #161618 |
| `body` | background-repeat | no-repeat | = |
| `body` | background-position | 50% 50% | = |
| `body` | background-size | cover | = |
| `body` | background-attachment | fixed | = |
| `body` | background-image | url("<origin>/background") | = |

#### Header

| Element | Property | Light | Dark |
|---|---|---|---|
| `header` | display | flex | = |
| `header` | column-gap | 16px | = |
| `header` | align-items | baseline | = |
| `header` | padding | 12px 20px | = |
| `header` | border-bottom-width | 1px | = |
| `header` | border-bottom-style | solid | = |
| `header` | border-bottom-color | #d8d8dc | #3a3a40 |
| `header` | row-gap | 16px | = |
| `h1` | font-size | 18px | = |
| `h1` | font-weight | 700 | = |
| `h1` | margin | 0px | = |
| `#meta` | color | #6b6b70 | #9a9aa3 |
| `#meta` | font-size | 12px | = |
| `#paused` | border-radius | 6px | = |
| `#paused` | padding | 1px 10px | = |
| `#paused` | background-color | #d000d0 | = |
| `#paused` | color | #ffffff | = |
| `#paused` | font-weight | 700 | = |
| `#paused` | line-height | 21.6px | = |
| `#paused` | font-size | 18px | = |
| `#paused` | display | block | = |
| `#alerts` | margin | 0px | = |
| `#alerts` | padding | 0px | = |

#### Banners

| Element | Property | Light | Dark |
|---|---|---|---|
| `.banner` | padding | 8px 20px | = |
| `.banner` | font-weight | 600 | = |
| `.banner` | background-color | #ffe08a | = |
| `.banner` | color | #000000 | = |
| `.pr-banner` | display | flex | = |
| `.pr-banner` | column-gap | 10px | = |
| `.pr-banner` | row-gap | 10px | = |
| `.pr-banner` | align-items | center | = |
| `.pr-banner` | flex-wrap | wrap | = |
| `.pr-banner` | padding | 8px 20px | = |
| `.pr-banner` | background-color | #ffd400 | = |
| `.pr-banner` | color | #000000 | = |
| `.pr-banner` | font-weight | 600 | = |
| `.pr-banner` | border-bottom-width | 1px | = |
| `.pr-banner` | border-bottom-style | solid | = |
| `.pr-banner` | border-bottom-color | #000000 | = |
| `.pr-banner a` | color | #000000 | = |
| `.pr-banner a` | text-decoration-line | underline | = |
| `.pr-banner .pr-title` | font-weight | 400 | = |
| `.pr-banner .pr-title` | flex-grow | 1 | = |
| `.pr-banner .pr-title` | flex-shrink | 1 | = |
| `.pr-banner .pr-title` | flex-basis | 200px | = |
| `.pr-banner button` | background-color | #ffffff | = |
| `.pr-banner button` | color | #000000 | = |
| `.pr-banner button` | border-top-color | #000000 | = |
| `.pr-banner button` | font-weight | 600 | = |
| `.pr-banner button` | line-height | 16.8px | = |

#### Layout

| Element | Property | Light | Dark |
|---|---|---|---|
| `#layout` | display | grid | = |
| `#layout` | grid-template-columns | 1100px 500px | = |
| `main` | padding | 12px 20px 60px | = |
| `main` | max-width | 1100px | = |
| `aside` | padding | 12px 20px 60px | = |
| `aside` | min-width | 0px | = |
| `aside` | max-width | 1100px | = |
| `#main > section` | margin-top | 22px | = |

#### Section headings

| Element | Property | Light | Dark |
|---|---|---|---|
| `#main > section h2` | font-size | 13px | = |
| `#main > section h2` | font-weight | 700 | = |
| `#main > section h2` | letter-spacing | 0.78px | = |
| `#main > section h2` | text-transform | uppercase | = |
| `#main > section h2` | margin | 0px 0px 8px | = |
| `#main > section h2` | padding-left | 8px | = |
| `#main > section h2` | border-left-width | 4px | = |
| `#main > section h2` | border-left-style | solid | = |
| `#main > section.high h2` | border-left-color | #c62828 | = |
| `#main > section.medium h2` | border-left-color | #b26a00 | = |
| `#main > section.low h2` | border-left-color | #2e7d32 | = |
| `#main > section.cleanup h2` | border-left-color | #8e24aa | = |
| `#main > section.briefing h2` | border-left-color | #0b5fff | #6ea0ff |
| `#main > section.standup h2` | border-left-color | #0b5fff | #6ea0ff |
| `#main > section.parked h2` | border-left-color | #d8d8dc | #3a3a40 |
| `#main > section.done h2` | border-left-color | #d8d8dc | #3a3a40 |
| `#prs > section.g-approved h2` | border-left-color | #00897b | #26a69a |
| `#prs > section.g-changes h2` | border-left-color | #c2185b | #f06292 |
| `#prs > section.g-ci_failed h2` | border-left-color | #e0a800 | #ffca28 |
| `#prs > section.g-awaiting h2` | border-left-color | #5e35b1 | #9575cd |
| `#prs > section.g-draft h2` | border-left-color | #78909c | #b0bec5 |
| `#prs > section.release h2` | border-left-color | #0b5fff | #6ea0ff |
| `h2 .when` | text-transform | none | = |
| `h2 .when` | letter-spacing | normal | = |
| `h2 .when` | font-weight | 400 | = |
| `h2 .when` | color | #6b6b70 | #9a9aa3 |

#### Rows

| Element | Property | Light | Dark |
|---|---|---|---|
| `.row.briefing .line b` | font-weight | 600 | = |
| `.row.briefing .line b` | color | #0b5fff | #6ea0ff |
| `.row.standup .line b` | color | #0b5fff | #6ea0ff |
| `.row.standup .line b` | font-weight | 600 | = |
| `.row.pr.g-approved:not(.ci-approved)` | border-left-width | 5px | = |
| `.row.pr.g-approved:not(.ci-approved)` | border-left-style | solid | = |
| `.row.pr.g-approved:not(.ci-approved)` | border-left-color | #00897b | #26a69a |
| `.row.pr.g-changes:not(.ci-approved)` | border-left-width | 5px | = |
| `.row.pr.g-changes:not(.ci-approved)` | border-left-style | solid | = |
| `.row.pr.g-changes:not(.ci-approved)` | border-left-color | #c2185b | #f06292 |
| `.row.pr.g-ci_failed:not(.ci-approved)` | border-left-width | 5px | = |
| `.row.pr.g-ci_failed:not(.ci-approved)` | border-left-style | solid | = |
| `.row.pr.g-ci_failed:not(.ci-approved)` | border-left-color | #e0a800 | #ffca28 |
| `.row.pr.g-awaiting:not(.ci-approved)` | border-left-width | 5px | = |
| `.row.pr.g-awaiting:not(.ci-approved)` | border-left-style | solid | = |
| `.row.pr.g-awaiting:not(.ci-approved)` | border-left-color | #5e35b1 | #9575cd |
| `.row.pr.g-draft:not(.ci-approved)` | border-left-width | 5px | = |
| `.row.pr.g-draft:not(.ci-approved)` | border-left-style | solid | = |
| `.row.pr.g-draft:not(.ci-approved)` | border-left-color | #78909c | #b0bec5 |
| `.row.pr.ci-approved` | border-left-color | #ff1493 | #ff5cb8 |
| `.row.pr.alerting` | outline-width | 2px | = |
| `.row.pr.alerting` | outline-style | solid | = |
| `.row.pr.alerting` | outline-color | #00897b | #26a69a |
| `.row.pr .title` | font-weight | 600 | = |
| `#prs .row.pr .top a` | text-decoration-line | underline | = |
| `.row.pr .title` | flex-grow | 1 | = |
| `.row.pr .title` | flex-shrink | 1 | = |
| `.row.pr .title` | flex-basis | 120px | = |
| `.row.pr a` | color | #0b5fff | #6ea0ff |
| `.ci-failed` | color | #b71c1c | #ff8a80 |
| `.ci-failed` | font-weight | 700 | = |
| `#main .row` | background-color | #ffffff | #222226 |
| `#main .row` | border-top-width | 1px | = |
| `#main .row` | border-top-style | solid | = |
| `#main .row` | border-top-color | #d8d8dc | #3a3a40 |
| `#main .row` | border-radius | 8px | = |
| `#main .row` | padding | 10px 12px | = |
| `#main .row` | margin-bottom | 8px | = |
| `.row.waiting` | border-left-width | 5px | = |
| `.row.waiting` | border-left-style | solid | = |
| `.row.waiting` | border-left-color | #0b5fff | #6ea0ff |
| `.row.done` | opacity | 0.55 | = |
| `.top` | display | flex | = |
| `.top` | column-gap | 8px | = |
| `.top` | align-items | center | = |
| `.top` | flex-wrap | wrap | = |
| `.top` | row-gap | 8px | = |
| `#main .top .title` | font-weight | 600 | = |
| `#main .top .title` | flex-grow | 1 | = |
| `#main .top .title` | flex-shrink | 1 | = |
| `#main .top .title` | flex-basis | 300px | = |
| `#main .line` | margin-top | 4px | = |

#### Text and controls

| Element | Property | Light | Dark |
|---|---|---|---|
| `.empty` | color | #6b6b70 | #9a9aa3 |
| `.empty` | font-size | 12px | = |
| `.empty` | padding | 4px 8px | = |
| `.needs` | color | #1d1d1f | #ececf0 |
| `.dim` | color | #6b6b70 | #9a9aa3 |
| `.dim` | font-size | 12px | = |
| `code` | font-size | 12px | = |
| `code` | font-family | ui-monospace, Menlo, monospace | = |
| `code` | background-color | rgba(127, 127, 127, 0.15) | = |
| `code` | padding | 1px 4px | = |
| `code` | border-radius | 4px | = |
| `.actions button` | font-size | 12px | = |
| `.actions button` | font-family | -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif | = |
| `.actions button` | padding | 2px 8px | = |
| `.actions button` | border-radius | 6px | = |
| `.actions button` | border-top-width | 1px | = |
| `.actions button` | border-top-style | solid | = |
| `.actions button` | border-top-color | #d8d8dc | #3a3a40 |
| `.actions button` | background-color | #ffffff | #222226 |
| `.actions button` | color | #1d1d1f | #ececf0 |
| `.actions button` | cursor | pointer | = |
| `.actions button` | font-weight | 400 | = |
| `.actions button` | line-height | 16.8px | = |
| `select` | font-size | 12px | = |
| `select` | font-family | -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif | = |
| `select` | padding | 2px 8px | = |
| `select` | border-radius | 6px | = |
| `select` | border-top-width | 1px | = |
| `select` | border-top-style | solid | = |
| `select` | border-top-color | #d8d8dc | #3a3a40 |
| `select` | background-color | #ffffff | #222226 |
| `select` | color | #1d1d1f | #ececf0 |
| `select` | cursor | pointer | = |
| `select` | font-weight | 400 | = |
| `select` | line-height | normal | = |
| `details summary` | cursor | pointer | = |
| `details summary` | color | #6b6b70 | #9a9aa3 |
| `details summary` | font-size | 12px | = |
| `details pre` | white-space | pre-wrap | = |
| `details pre` | margin | 4px 0px 0px | = |
| `details pre` | font-size | 12px | = |
| `details pre` | font-family | ui-monospace, Menlo, monospace | = |
| `details pre` | max-height | 200px | = |
| `details pre` | overflow-y | auto | = |
| `details pre` | overflow-x | auto | = |
| `.actions` | margin-top | 6px | = |
| `.actions` | display | flex | = |
| `.actions` | column-gap | 6px | = |
| `.actions` | row-gap | 6px | = |

#### Badges and state text

| Element | Property | Light | Dark |
|---|---|---|---|
| `.badge:not(.tab)` | font-size | 11px | = |
| `.badge:not(.tab)` | padding | 1px 6px | = |
| `.badge:not(.tab)` | border-radius | 10px | = |
| `.badge:not(.tab)` | border-top-width | 1px | = |
| `.badge:not(.tab)` | border-top-style | solid | = |
| `.badge:not(.tab)` | border-top-color | #d8d8dc | #3a3a40 |
| `.badge:not(.tab)` | color | #6b6b70 | #9a9aa3 |
| `.badge.tab` | font-weight | 700 | = |
| `.badge.tab` | color | #000000 | = |
| `.badge.tab` | border-top-color | rgba(0, 0, 0, 0) | = |
| `.badge.tab` | min-width | 16.5px | = |
| `.badge.tab` | padding | 1px 4px | = |
| `.badge.tab` | text-align | center | = |
| `.badge.tab` | box-sizing | border-box | = |
| `.badge.tab` | cursor | pointer | = |
| `.badge.tab` | font-size | 11px | = |
| `.badge.tab` | border-radius | 10px | = |
| `.badge.tab` | display | block | = |
| `.badge.tab.running` | background-color | #64b5f6 | = |
| `.badge.tab.waiting` | background-color | #ffd400 | = |
| `.badge.tab.idle` | background-color | #d0d0d4 | = |
| `.state:not(.wait)` | font-size | 12px | = |
| `.state:not(.wait)` | color | #6b6b70 | #9a9aa3 |
| `.state.wait` | color | #1d1d1f | #ececf0 |
| `.state.wait` | font-weight | 600 | = |

#### Dividers and cards

| Element | Property | Light | Dark |
|---|---|---|---|
| `.divider` | display | flex | = |
| `.divider` | align-items | center | = |
| `.divider` | column-gap | 10px | = |
| `.divider` | margin | 10px 0px | = |
| `.divider` | color | #6b6b70 | #9a9aa3 |
| `.divider` | font-size | 11px | = |
| `.divider` | letter-spacing | 0.88px | = |
| `.divider` | text-transform | uppercase | = |
| `.divider` | row-gap | 10px | = |
| `.divider::before` | content | "" | = |
| `.divider::before` | flex-grow | 1 | = |
| `.divider::before` | border-top-width | 1px | = |
| `.divider::before` | border-top-style | solid | = |
| `.divider::before` | border-top-color | #d8d8dc | #3a3a40 |
| `.divider::after` | content | "" | = |
| `.divider::after` | flex-grow | 1 | = |
| `.divider::after` | border-top-width | 1px | = |
| `.divider::after` | border-top-style | solid | = |
| `.divider::after` | border-top-color | #d8d8dc | #3a3a40 |
| `.rn` | margin | 4px 0px | = |
| `.rn-key` | font-size | 12px | = |
| `.rn-key` | font-family | ui-monospace, Menlo, monospace | = |
| `.rn-key` | margin-right | 8px | = |
| `.rn-note` | color | #6b6b70 | #9a9aa3 |
| `.rn-note` | font-size | 12px | = |
| `.rn-note` | margin | 2px 0px 0px | = |
| `input.ref` | font-size | 12px | = |
| `input.ref` | font-family | -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif | = |
| `input.ref` | width | 84px | = |
| `input.ref` | padding | 2px 6px | = |
| `input.ref` | border-radius | 6px | = |
| `input.ref` | border-top-width | 1px | = |
| `input.ref` | border-top-style | solid | = |
| `input.ref` | border-top-color | #d8d8dc | #3a3a40 |
| `input.ref` | background-color | #ffffff | #222226 |
| `input.ref` | color | #1d1d1f | #ececf0 |
| `input.ref` | font-weight | 400 | = |
| `input.ref` | line-height | 16.8px | = |

### State styles

The page also styles two states of an element: a hovered button and the empty "Updates paused" chip. Header of the table: `| Element | State | Property | Light | Dark |`. A row holds when the state is forced on the first element the selector matches (the mouse over it, or the chip empty). Every `:hover` and `:empty` declaration of the style sheet needs a row here, and a state changes nothing but what its rows name (a hovered row, heading, badge or button shows no other change; a disabled button looks exactly like an enabled one, R-DSH-127).

| Element | State | Property | Light | Dark |
|---|---|---|---|---|
| `#main .actions button` | hover | border-color | #0b5fff | #6ea0ff |
| `#pr-banner button` | hover | border-color | #0b5fff | #6ea0ff |
| `button.danger` | hover | border-color | #c62828 | = |
| `button.danger` | hover | color | #c62828 | = |
| `#paused` | empty | display | none | = |

### Geometry

Measures of the full page (R-DSH-116) in pixels, at the three window widths of R-DSH-131 (`-`: not applicable at that width; a column's width is the window's width). "Top minus top" is the difference of the two boxes' top edges in the page, so it is also the height of what comes between.

| Measure | 1500 | 1440 | 700 |
|---|---|---|---|
| digest banner height | 35.6 | 35.6 | 35.6 |
| PR banner height | 39.8 | 39.8 | 39.8 |
| main width | 1100 | 1140 | 700 |
| aside width | 400 | 1140 | 700 |
| aside left | 1100 | 0 | 0 |
| aside top minus main top | 0 | - | - |
| aside top minus main bottom | - | 0 | 0 |
| first h2 top minus main top | 34 | 34 | 34 |
| h2 height | 18.2 | 18.2 | 18.2 |
| first row top minus its h2 bottom | 8 | 8 | 8 |
| first row left | 20 | 20 | 20 |
| first row width | 1060 | 1100 | 660 |
| tab badge height | 19.4 | 19.4 | 19.4 |
| actions height | 22.8 | 22.8 | 22.8 |
| divider height | 15.4 | 15.4 | 15.4 |
| state right inset | 13 | 13 | - |
| PR row left minus aside left | 20 | 20 | 20 |
| PR row width | 360 | 1100 | 660 |

### Reference pictures

Made by `python3 conformance/make_screenshots.py [output dir]`. It needs Chrome and builds each state from generated data in throwaway sandboxes (`testorg/widgets`, `ECHO-123`, `octocat`, `Ada`); no picture shows a real name, path or background image.

How a picture is made, so another implementation can be photographed the same way:

- Chrome is started headless with `--headless=new --disable-gpu --hide-scrollbars --no-first-run --no-default-browser-check --disable-extensions --disable-background-networking --disable-sync --disable-component-update --lang=en-US --use-mock-keychain --password-store=basic --remote-debugging-pipe` and a fresh `--user-data-dir`, with `TZ=UTC`, `LANG=en_US.UTF-8` and an empty `HOME`. It is driven over the DevTools pipe: the window size and `prefers-color-scheme` (light or dark) are set by emulation and the picture is `Page.captureScreenshot`.
- The page's `Date` is fixed at 10:00:00 UTC on Tuesday 3 March 2026 for every new document, so no picture depends on the day it is taken or on the machine's zone. The tracker runs on its fake clock at the same instant. The "full" and "problems" states advance that clock (11 seconds, and 22 seconds in the problems picture) so the pull request watcher has polled once: the header reads `updated 10:00:11 AM` (`10:00:22 AM` in the problems picture, `10:00:00 AM` in the states picture, which a stand-in tracker answers). The text that depends on the date is only the clock times (header, "written 09:00 AM", "since Mon, Mar 2 11:00 AM", "Next recap at 10:45"), the "updated 2h 0m ago" lines and the digest banner's month; the fonts are the machine's system fonts, so small differences in glyph shapes and line breaks are expected.
- A tall page is photographed with a window as tall as the page (its body's height) and cut in two, `-top` and `-bottom`, at the gap between rows that is nearest the middle (a heading stays with its first row, so no row is cut in two and the halves are not of equal height), so that nothing depends on scrolling or on the fixed background. Each PNG is rewritten without alpha and compressed as far as it will go, and is at most about 400 KB.

| Picture | Window | Shows |
|---|---|---|
| [full-1500-top.png](screenshots/full-1500-top.png), [full-1500-bottom.png](screenshots/full-1500-bottom.png) | 1500 x 2274 in all: 1074 (top) and 1200 (bottom) high | Everything at once in the two-column layout, light: the header with `Renumber tabs`, the yellow digest banner, six PR banner entries (approved x2, changes requested, comments, CI failed x2), High (a waiting and a running row with the "Active sessions" divider), Medium (a permission wait, an OpenCode row, a background run), Low, Needs cleanup approval, Parked, Pick up here, Since last standup and Done (dimmed); at the right every PR group (the teal, rose, yellow, hot-pink, violet and grey rows, the "Waiting on CI" and comment badges) and the "not yet in prod" card |
| [dark-1500-top.png](screenshots/dark-1500-top.png), [dark-1500-bottom.png](screenshots/dark-1500-bottom.png) | 1500 x 2274 in all: 1074 (top) and 1200 (bottom) high | The same page in the dark colour scheme, the whole of it |
| [medium-1440.png](screenshots/medium-1440.png) | 1440 x 1000 | The single-column layout just below the 1500 pixel breakpoint (top of the page only) |
| [narrow-700.png](screenshots/narrow-700.png) | 700 x 1400 | A narrow window: the same single column, rows wrapping, the state text under the title |
| [problems-1440.png](screenshots/problems-1440.png) | 1440 x 2500 | The same agents when OpenCode is unreachable (yellow tracker banner), `gh` is unavailable (the PR banner line) and the briefing and the recap have failed (with "Next recap at 10:45.") |
| [states-1500.png](screenshots/states-1500.png) | 1500 x 1282 | The states a live tracker rarely shows together, from a hand-made snapshot: the magenta `Updates paused: menu open...` chip (a select has the focus), `Tracker is not polling (last poll 2m ago).`, empty sections (`Nothing here.`), an opened original prompt, the grey idle tab badge, the red Delete button hovered, a Copy button reading `Copied`, `No open PRs`, the four states of the "not yet in prod" card (no ref, checking, error, up to date), `No briefing yet.`, a recap still being written after a failed attempt, and a dimmed Done row |

Everything else in the style tables can be checked against these pictures by eye; the pixel and geometry rules (R-DSH-130, R-DSH-131) are checked by tests.

## Edge cases

- Given a snapshot whose `health.last_poll` is 45 seconds before `now`, when the page draws it, then `#alerts` holds `Tracker is not polling (last poll 0m ago).` (R-DSH-66, R-DSH-46).
- Given a snapshot with `waiting_count` 0 and an empty `banner`, then the document title is `Agents` (R-DSH-39).
- Given a row with `tab_no` 1 and a second with 3, when the page draws them, then `Renumber tabs` is shown, and with 1 and 2 it is not (R-DSH-60).
- Given a waiting row whose `business_wait_seconds` is 3600 and `wall_wait_seconds` 4680, then `span.state` reads `waiting · turn-ended · 1h 0m business (1h 18m wall)` (R-DSH-45, R-DSH-46).
- Given a `needs` of 301 characters, then the line shows its first 299 characters and `…`; given 300, all of it (R-DSH-49).
- Given a PR whose `url` is `javascript:alert(1)`, then its link has no `href` (R-DSH-72).
- Given a PR in `ci_failed` with `review` `approved`, then its row has `ci-approved` and a hot-pink border; with `review` `pending` it is yellow (R-DSH-77, R-DSH-119).
- Given a card with `ref` `""` and an `error`, then the error line is drawn above `Type the tag or commit prod runs, then Save.` (R-DSH-88).
- Given `background.png` unreadable and `background.jpg` readable, then `GET /background` answers 404 (R-DSH-13).
- Given the select of a row has focus when the next poll arrives, then nothing is redrawn and `#paused` reads `Updates paused: menu open. Click elsewhere to resume.` (R-DSH-33).
- Given a snapshot that is the same as the last one drawn, then the row elements stay the same objects (R-DSH-32).
- Given a tab badge answered with `1e1`, `0x10`, `3.0`, `+5` or `01`, then the page sends 10, 16, 3, 5 and 1; given `0`, `-3`, `2.5` or `1e1x`, it alerts and sends nothing (R-DSH-54).
- Given a session key `a b/c`, then Park posts to `/api/session/a%20b%2Fc/park` (R-DSH-53).
- Given a POST that gets no answer, then there is no alert, no snapshot fetch from it and the button stays disabled (R-DSH-53).
- Given `/api/state` answers 500 with `{"error": "snapshot failed: x"}`, then `#meta` reads `updated Invalid Date (page error)` and the banner says the page failed to draw it (R-DSH-102, R-DSH-07).
- Given a PR `url` of `HTTPS://example.test/x`, then its link has no `href`; given `https://example.test/x` it has one (R-DSH-72).
- Given a waiting row whose `kind` is `""`, then `span.state` reads `waiting` with no ` · ` after it (R-DSH-45).
- Given a document that starts without `<!doctype html>`, then a browser draws it in quirks mode and the boxes are a different height; a rebuild keeps the doctype (R-DSH-01).
