# 05. The pull-request watcher

<!-- Specifies how the tracker watches the user's open pull requests: the one `gh` call it makes and how it reads the answer,
which PR belongs in which group and in what order, when a PR alerts (approved, changes requested, failing CI, new comments),
the wait for CI before an approval alerts, reminders, the Dismiss request, and what happens when `gh` fails. Tests:
conformance/test_05_pr_watcher.py. The config keys `pr_watch`, `gh_host`, `gh_poll_seconds`, `pr_repos_last`, `approval_ci_wait_minutes`,
`hourly_reminders` and `reminder_business_hours` are in 01-storage.md (R-STO-50, R-STO-59, R-STO-62, R-STO-63, R-STO-67,
R-STO-68); the PR folder name is R-STO-92 and the `tracker.json` of a PR is in its Formats; sending a notification, batching
alerts and business time are in 03-engine.md (R-ENG-56 to R-ENG-59, R-ENG-81); the Host/Origin checks of a request are R-STO-91 in 01-storage.md.
How the dashboard draws the PR column, the banner and the Dismiss button is the dashboard stage; this stage specifies the data it
is given. -->

## Purpose

The tracker asks GitHub, through the `gh` command-line tool and the user's own login, for every open pull request the user has
authored. It sorts them into groups, remembers for each one whether it is approved, has changes requested, has failing CI or has
comments the user has not read, and tells the user about each of those when it begins and again every business hour while it lasts.
An approval waits for its CI to pass before it is announced. When `gh` fails, everything is frozen as it was and a banner says
why. PRs never touch the work log and are not sessions.

## Interfaces

### The outside tool

`gh` (found through `PATH`), run as `gh --hostname <gh_host> api graphql -f query=<query>`, with `-f cursor=<endCursor>` added for
each page after the first (R-PRW-01, R-PRW-02). Nothing on stdin. Its stdout must be one JSON object (R-PRW-06). Fields the
tracker reads from it are in Formats ("The answer"); a field not listed there is not read.

### Files

| Path | Writer | Contract |
|---|---|---|
| `<state dir>/pr-<owner>-<name>-<number>/tracker.json` | the tracker | One per open PR: its last observation and alert records (Formats in 01-storage.md, R-STO-92, R-PRW-51) |
| `<state dir>/.archive/pr-<owner>-<name>-<number>` | the tracker | Where the folder of a PR that is no longer open goes (R-PRW-35; naming as R-STO-20, R-STO-21) |
| `<state dir>/tracker.log` | the tracker | `gh PR poll failed: <error>` and `gh PR poll recovered` (R-PRW-31, R-PRW-32) |

### HTTP

- `GET /api/state` members `prs`, `banner` and `pr_health` (R-PRW-40 to R-PRW-43, R-PRW-44, R-PRW-45). The rest of the snapshot is
  other stages'. `banner` holds only PR entries here and the `gh unavailable` entry.
- `POST /api/pr/<key>/dismiss` with the body `{"dimension": "review" | "ci" | "comments"}` acknowledges one banner entry
  (R-PRW-61 to R-PRW-65). The checks run in the order of the POST request pipeline in `03-engine.md`, and R-PRW-61 gives
  what is particular to this route.

### Configuration

| Key | Effect here |
|---|---|
| `pr_watch` | Off: no `gh` call, `prs` and `banner` empty, `pr_health.enabled` false (R-STO-50, R-PRW-29) |
| `gh_host`, `gh_poll_seconds` | R-STO-67, R-STO-68, R-PRW-34 |
| `pr_repos_last` | R-PRW-39, R-PRW-42 |
| `approval_ci_wait_minutes` | Default 90; wall-clock minutes a pending-CI approval is held (R-PRW-49, R-PRW-50) |
| `reminder_business_hours`, `hourly_reminders` | R-PRW-53 to R-PRW-57 |
| `notification_sound` | The sound of every PR notification (R-STO-61) |

Every key is read again at each tracker poll. Business time and the clock are as R-ENG-81 and the test-mode clock (R-STO-71).

## Rules

A **tracker poll** is one cycle of the tracker's main loop (R-STO-44). A **gh poll** is a tracker poll at which `gh` is asked (R-PRW-34). Here, a bare *poll* is a gh poll, and a *complete poll* is a gh poll that ended complete (R-PRW-13).

### Asking GitHub

- **R-PRW-01** At each `gh` poll (R-PRW-34) the tracker runs `gh` once with exactly the arguments `--hostname <gh_host> api graphql -f query=<query>`, where `<gh_host>` is the host of R-STO-67 and the fifth and sixth arguments are `-f` and `query=` followed by the query of Formats ("The query"), byte for byte, as one argument. Nothing is written to its stdin.
- **R-PRW-02** When a page says `data.search.pageInfo.hasNextPage` is true, the tracker runs `gh` again with the same arguments followed by `-f` and `cursor=<data.search.pageInfo.endCursor>`, and keeps going while pages say there is another. A poll runs `gh` at most 10 times (the query asks for 100 PRs a page). A page with no `pageInfo` (or no `hasNextPage`) is the last one.
- **R-PRW-03** If the tenth page still says there is another, the poll is incomplete with the error `incomplete PR list: more than 10 pages` (R-PRW-13): `gh` is run 10 times, never 11. A page that says there is another but whose `endCursor` is missing, null or `""` fails the poll with the error `gh result has another page but no cursor`; this check comes first, so a tenth page that says there is another and has no cursor fails with that error (after 10 runs of `gh`), not with the 10-page error.
- **R-PRW-04** When `gh` exits with a non-zero status the poll fails with the error `gh api graphql: exit <status>: <text>`, `<text>` being its stderr, a space and its stdout with every run of whitespace collapsed to one space, edges removed, and then only the first 200 characters. Anything `gh` writes to stderr while exiting with status 0 is ignored.
- **R-PRW-05** When `gh` cannot be run at all (no such program on `PATH`, say) the poll fails with an error that begins `gh failed to run: ` and ends with the system's reason (`[Errno 2] No such file or directory: 'gh'` on macOS).
- **R-PRW-06** When `gh` exits with status 0 but its output is not valid JSON (empty output included) the poll fails with the error `gh api graphql: output was not JSON`. Output that is valid JSON but not an object (`null`, `[]`) fails with `gh result is not an object`.
- **R-PRW-07** A `gh` run that lasts more than 30 seconds of real time (not the test-mode clock) is stopped and the poll fails with an error that begins `gh failed to run: Command '[` (the run's argument list follows in square brackets, each argument in quotes, the whole query included: Quirk, no other failure text shows the query) and ends `' timed out after 30.0 seconds`. While `gh` runs, the tracker keeps answering HTTP requests, but its poll, and so every other piece of work a poll does, waits for it.
- **R-PRW-08** A page whose `errors` member is a non-empty list fails the poll with `GraphQL errors: <messages>`, whatever else the page holds (`data` included): the messages are each error's `message` text (an error that is a string stands for itself), joined by `; `, and the whole text after `GraphQL errors: ` is cut to its first 200 characters. An empty `errors` list is ignored. Odd shapes of `errors`: an error object with no text `message`, or an `errors` that is non-empty text, give a `GraphQL errors: ` text whose rest is not specified; an `errors` that is a non-zero number fails as R-PRW-11 says.
- **R-PRW-09** A page whose `data.search.nodes` is not a list (missing `data`, `search` null, `nodes` not a list) fails the poll with `gh result has no search results`. This check comes after R-PRW-06 and R-PRW-08 and applies to every page.
- **R-PRW-10** On the first page `data.viewer.login` must be a non-empty string, else the poll fails with `gh result has no viewer login`; and `data.search.issueCount` must be an integer (a boolean is not one), else it fails with `gh result has no issueCount`. The viewer check comes first. Both are read from the first page only: a later page that lacks them, or has another `issueCount`, changes nothing.
- **R-PRW-11** An answer that breaks the tracker's reading in a way the rules above do not name (a `viewer` that is a string, say) fails the poll with an error that begins `unexpected gh result: ` followed by the text of the failure, which depends on the interpreter and is not specified.
- **R-PRW-12** A poll in which any page fails (R-PRW-03 to R-PRW-11) asks for no further page and keeps no PR from the pages it already read.

### What a complete poll is

- **R-PRW-13** A poll is complete when no page said there was another and the number of distinct PRs read equals the first page's `issueCount`. Otherwise, if `gh` itself worked, it is incomplete with the error `incomplete PR list: collected <n> of <issueCount> PRs` (`<n>` the distinct PRs read), or with the error of R-PRW-03. A failed and an incomplete poll are treated alike (R-PRW-30).
- **R-PRW-14** A node of `search.nodes` that cannot be read as a PR is skipped and so counts as a missing PR (R-PRW-13). Skipped: a node that is not an object (null, `{}`); a missing or null `repository`, or a `repository` without a `nameWithOwner` member; a `number` that is missing, null or not a number (text of digits is accepted; a number with a fraction is cut to its whole part, so `12.5` is 12; other forms are not specified); an `updatedAt` that is missing or is not a time of the form GitHub sends (`2026-03-03T09:00:00Z`; other ISO 8601 forms may or may not be accepted and are unspecified); a `createdAt` or `submittedAt` (R-PRW-23, R-PRW-24) that is a string but not such a time; and a part so malformed that the node cannot be read (a number where `commits.nodes` or `comments.nodes` should be a list; other malformed parts are not specified). One skipped PR makes the whole poll incomplete. A `nameWithOwner` that is present but null or not text is not skipped: it fails the whole poll as R-PRW-11 says (Quirk). A `nameWithOwner` of `""` is accepted, with the folder name `pr--<number>` (R-STO-92).
- **R-PRW-15** PRs are told apart by their folder name (R-STO-92): two PRs of different repositories whose names come to the same key (`a/b-c` number 1 and `a-b/c` number 1) count as one, so the poll is never complete while both are open. A PR listed twice (on two pages) is one PR: the later copy's data is used, and it keeps the place of the first copy in the listing (R-PRW-60).

### Reading a PR

- **R-PRW-16** Each usable node becomes an observation holding the PR's `repo` (`repository.nameWithOwner`), `number`, `title` and `url` (text; missing or null reads as `""`), `draft` (`isDraft` read by truthiness: true, a non-zero number or non-empty text such as `"false"` give true; Quirk. Missing, null, false, 0 and `""` give false), `updated` (`updatedAt` as epoch seconds; it and `head_oid` are only recorded: a new commit or update never ends, restarts or re-alerts a record), `head_oid` (`oid` of the one commit in `commits.nodes`, `""` when there is none), `review` (R-PRW-17 to R-PRW-20), `ci` (R-PRW-21), and the times of its human comments (R-PRW-22 to R-PRW-26). The node's own `id` is not read. The observation of the last complete poll is the `last` of the PR's `tracker.json` and the source of its row (R-PRW-40).
- **R-PRW-17** `reviewDecision` `APPROVED` gives `review` `approved` and `CHANGES_REQUESTED` gives `changes`; any other text (`REVIEW_REQUIRED`, a word GitHub adds later) gives `pending`. Reviews are not looked at then.
- **R-PRW-18** When `reviewDecision` is null (the repository has no required reviews), `review` is worked out from `reviews.nodes`, which holds a PR's 20 latest reviews: reviews without a `submittedAt` and reviews whose `state` is not `APPROVED`, `CHANGES_REQUESTED` or `DISMISSED` (`COMMENTED`, `PENDING`) are ignored; of the rest, each author's latest, by comparing the `submittedAt` texts (on a tie the one later in the list), is that author's verdict. Bots and the viewer count as authors like anyone else, and reviews with no author all count as one author. A `reviewDecision` that is missing is read as null. `changes` when any verdict is `CHANGES_REQUESTED`, else `approved` when any is `APPROVED`, else `pending`.
- **R-PRW-19** In R-PRW-18 an author's `COMMENTED` review does not cancel an earlier verdict, and a `DISMISSED` review is a verdict that is neither approval nor request, so it clears that author's earlier one.
- **R-PRW-20** A null `reviewDecision` with no usable reviews, no `reviews` member or no nodes gives `pending`.
- **R-PRW-21** `ci` comes from `state` of `statusCheckRollup` of the PR's last commit: `FAILURE` and `ERROR` give `failed`; `PENDING` and `EXPECTED` give `pending`; `SUCCESS` gives `passed`; anything else (no rollup, null, no commit, a state not named here) gives `none`. All checks count, not only required ones.

### Which comments count

- **R-PRW-22** A PR's comment times are one epoch time for each human comment, sorted oldest first. A comment is human unless its `author.__typename` is `Bot` or its `author.login` equals the viewer's login (the user's own comments, R-PRW-10), compared exactly; a comment whose author is null (a deleted account) is human.
- **R-PRW-23** Each of the PR's conversation comments (`comments.nodes`, the 20 latest) counts once, at its `createdAt`; a node without a `createdAt` string is ignored.
- **R-PRW-24** Each submitted review (`reviews.nodes` with a `submittedAt` string; the 20 latest; a review without one is invisible to the viewer and ignored) counts once for each of its inline comments (`comments.totalCount` when a positive whole number) and once more when its `bodyText` is not blank, every one of them at the review's `submittedAt`, not at the comment's own time. Reviews by a bot or by the viewer count nothing. Every review state counts (an approval with text, a plain comment review, a change request).
- **R-PRW-25** Comments are collected whatever the PR's group: drafts, approved PRs, PRs with failing or pending CI.
- **R-PRW-26** The observation also holds a floor, `comment_floor`: when `comments.totalCount` is greater than the number of conversation nodes returned, the oldest `createdAt` among those nodes that have one is a candidate; the same for `reviews.totalCount` against the number of review nodes returned and the oldest `submittedAt`; the floor is the larger candidate, and `0` when there is none. It says that comments older than the floor may be missing from the list (R-PRW-68).

### Polling, failure and what stays frozen

- **R-PRW-27** The first poll after the tracker starts runs `gh` at once (when `pr_watch` is on); until that answer arrives, the PR folders the tracker loaded from disk (R-STO-81, R-STO-36) are listed in `prs`, and their records in `banner`, from their saved `last` and records, and `pr_health` is `{"enabled": true, "ok": true, "error": "", "last_poll": null}`. Switching the watcher off and on again does not change when the next `gh` poll is due (R-PRW-34).
- **R-PRW-28** The first complete poll since the tracker started, or since a tracker poll at which the watcher was off (R-PRW-29), is the seed poll. At it a review or CI record that begins for a PR that had no record of that dimension (it had no `tracker.json`, or its record had ended) begins silently (R-PRW-46), and a PR met for the first time has its existing comments adopted as read (R-PRW-67). A record of another kind than the one now wanted (a saved `approved` record while changes are now requested) is a new record even at the seed poll: it alerts as R-PRW-47 says, or is held as R-PRW-49 says. A failed or incomplete poll does not use the seed poll up. Every later complete poll is an ordinary one.
- **R-PRW-29** At every tracker poll at which `pr_watch` is off, even one where no gh poll was due, the next complete poll is a seed poll (R-PRW-28). At such a tracker poll there is no `gh` call, `prs` and `banner` are empty and `pr_health.enabled` is false, and the state the tracker already holds is neither stepped nor archived; `pr_health.ok`, `error` and `last_poll` keep the values they had. PR folders on disk stay.
- **R-PRW-30** After a `gh` poll that failed or was incomplete (R-PRW-13) nothing about any PR changes: no alert, reminder or archive; no record, mark or `tracker.json` is touched; the rows keep the last observations. `pr_health.ok` becomes false, `pr_health.error` is the error text, the banner starts with the entry of R-PRW-43, and the failure is counted for R-PRW-34.
- **R-PRW-31** A failed or incomplete poll's error is written to `tracker.log` as `gh PR poll failed: <error>` once for each distinct error text in a row (another failure with the same text adds no line; a different text adds one).
- **R-PRW-32** The next complete poll after failures clears the failure state: `pr_health.ok` true, `error` `""`, the banner entry gone, the failure count 0; `tracker.log` gets `gh PR poll recovered` when a failure had been logged. State then moves from where it was frozen, as for any complete poll: nothing is replayed that the frozen polls missed (a CI failure that came and went meanwhile is never announced).
- **R-PRW-33** `pr_health.last_poll` is the clock at the start of the last complete poll, `null` before the first.
- **R-PRW-34** The time of the next `gh` poll is fixed when `gh` is asked: `gh_poll_seconds` as the config then holds it after that poll's clock reading, or 600 seconds after it when the three latest polls in a row failed or were incomplete (and after every one that follows until a complete poll). `gh` is asked at the first tracker poll whose clock is at or after that time (before the first gh poll the time is 0). A later change of `gh_poll_seconds` does not move a time already set. The 600 applies whatever `gh_poll_seconds` is, and one complete poll ends it. A poll that fails to run `gh` at all counts like any other failure.

### Dropping PRs that are gone

- **R-PRW-35** A PR known to the tracker that is missing from a complete poll (merged, closed, or its author changed) is archived silently: its folder moves to `<state dir>/.archive/<key>` (R-STO-20, R-STO-21), it leaves `prs`, its banner entries go with it, and nothing is sent or written to the work log. This includes PRs the tracker held from before it started. A PR folder whose `tracker.json` is missing, is not valid JSON or is not a JSON object is not known to the tracker (R-STO-81): no poll archives it, and if its PR is still open the PR counts as new and the file is overwritten.
- **R-PRW-36** A PR that returns after being archived is a new PR for the tracker: it has no memory, and it alerts as a PR first seen after startup (R-PRW-46, R-PRW-67). PRs, archived or not, never appear in the work log.

### Groups and order

- **R-PRW-37** A PR's group is the first of these that fits: `ci_failed` when `ci` is `failed` (a draft too); `draft` when it is a draft; `approved` when `review` is `approved`; `changes` when `review` is `changes`; else `awaiting`.
- **R-PRW-38** The `prs` list is in the group order `approved`, `changes`, `ci_failed`, `awaiting`, `draft` (the dashboard headings: Approved, Changes requested, CI failed, Awaiting review, Draft).
- **R-PRW-39** Within a group PRs are ordered by repository, compared as the whole `<owner>/<name>` text without regard to case (so `other/zeta` comes before `testorg/alpha`, and a bare name is not what is compared), then by number as a number, with the repositories of `pr_repos_last` (R-STO-59) after all the others: among themselves in the order the list names them (the first place of a repeated name counts), each name matched without regard to case but not trimmed. Equal sort keys (the same repository written in two cases with the same number) are in no specified order.
- **R-PRW-40** Each member of `prs` is an object with exactly the keys `key` (the folder name), `group`, `repo`, `number`, `title`, `url`, `draft`, `review`, `ci` (the observation as it stands, `title` as sent), `updated` (epoch seconds), `alerting`, `ci_wait`, `new_comments` and `new_comments_capped`. A PR has a row once it has an observation, so also while `gh` is down (R-PRW-30).
- **R-PRW-41** `alerting` is true when the PR has a review record that is not held, or a CI record, or a comments record (R-PRW-46), whether or not its banner entry was dismissed. `ci_wait` is true when its review record is held (R-PRW-49): the dashboard's "Waiting on CI" badge. A group `ci_failed` row whose `review` is `approved` is the one the dashboard draws with the hot-pink border.
- **R-PRW-42** `pr_repos_last` is read at every tracker poll, so a change reorders the rows at the next tracker poll without a restart.

### The banner

- **R-PRW-43** `banner` is a list of entries. When `pr_health.ok` is false its first entry is `{"id": "gh-unavailable", "kind": "gh_unavailable", "message": "PR watcher: gh unavailable (<pr_health.error>)"}`. After it come one entry for each review, CI and comments record that is neither dismissed nor held, ordered by `kind` (`approved`, `changes`, `comments`, `ci_failed`) and within a kind by repository and then number as R-PRW-39 orders them (`pr_repos_last` included), whatever group the PR is in (so the entries of a kind need not follow the order of `prs`).
- **R-PRW-44** A PR entry has the keys `id` (`<key>:<dimension>`), `key`, `dimension` (`review`, `ci` or `comments`), `kind` (`approved` or `changes` for review, `ci_failed` for ci, `comments`), `repo`, `number`, `title`, `url`, `since` (epoch seconds the record began, R-PRW-46) and `business_seconds` (business time from `since` to the clock at the request, R-ENG-81); a comments entry also has `count` and `capped` (R-PRW-68).
- **R-PRW-45** `pr_health` is `{"enabled": <pr_watch is on>, "ok": <no failure outstanding>, "error": <text, "" when ok>, "last_poll": <R-PRW-33>}`.

### Alert records

- **R-PRW-46** Each PR carries three independent records: `review`, `ci` and `comments`. A record begins at a complete poll that finds its condition (below) and the PR has no record of that dimension, or has one of another kind; it is dated `since` with that poll's clock, sends one first alert (R-PRW-58 gives the text) and starts its reminders (R-PRW-53). The record stays while its condition holds and ends silently (no alert, nothing sent) when the condition stops. Conditions: **review** is `approved` or `changes` and the PR is not a draft; **ci** is `ci` `failed`, drafts included; **comments** is that the PR has new comments (R-PRW-68). At the seed poll (R-PRW-28) a review or CI record that begins for a PR that had no record of that dimension does so silently, with its `since` the poll's clock, not held and with no reminders due; a record of another kind than the one now wanted is a new record that alerts or is held as usual (R-PRW-47, R-PRW-49).
- **R-PRW-47** A review record whose kind changes (`approved` to `changes` or back) is a new record: new `since`, no reminders sent, not dismissed (R-PRW-63), a first alert for the new kind. A review that goes back to `pending`, or a PR that becomes a draft, ends the record silently, and a later approval alerts again; a draft made ready while approved or with changes requested alerts as a new record. A draft with failing CI alerts for CI.
- **R-PRW-48** The CI record is independent of review: a PR that is `changes` with failing CI has two records and two alerts; CI that turns `pending` or `passed` ends the record silently, and failing again later alerts again.
- **R-PRW-49** A new `approved` review record whose PR's `ci` is `pending` or `failed` is held: it sends no alert, has no banner entry and no reminders, its row has `alerting` false and `ci_wait` true, its `tracker.json` record has `held` true, and its `since` is the clock of the poll that first saw the approval. A held record is released at the first complete poll where `ci` is `passed` or `none` (a PR with no checks, or none yet reported), or where `ci` is `pending` and the tracker's clock has reached `since` plus `approval_ci_wait_minutes` minutes (`>=`: at that very second too; plain clock time, not business time). Release sends the first alert, sets `held` false and dates the record from the release (`since` the clock of that poll, no reminders sent); the reminders of R-PRW-53 run from there. `ci` `failed` never releases it (the CI record alerts instead, R-PRW-48). The wait runs from the first sight of the approval, not from when CI turned pending. A PR whose `ci` is `passed` or `none` when its approval begins is not held, and neither is a `changes` record, or an approval already announced when CI fails or restarts later. A held record ends silently as any record does (R-PRW-46), and a held approval that becomes `changes` alerts as a new record.
- **R-PRW-50** `approval_ci_wait_minutes` defaults to 90 (a number; any other value, a boolean included, is ignored and the default stands: R-STO-39) and is read at every poll; the title of an approval released by this time-out, while `ci` is still `pending`, ends `, CI still running` (R-PRW-58). A value of 0 or less releases a pending-CI approval at once, so it is never held for pending CI (it alerts with `, CI still running` at the poll that first sees it); an approval whose CI has failed is still held.
- **R-PRW-51** After every complete poll each PR's folder holds its `tracker.json` (the Formats of 01-storage.md) with `first_seen` (the clock at the poll that first saw it), `last`, the three records and `comments_mark`; a file that would not change is not rewritten. A record's `since`, `reminders_sent`, `dismissed` and `held` are as this stage says; its `kind` is `approved` or `changes` (review), `failed` (ci, where the banner kind is `ci_failed`) or `comments`. Nothing is written for a failed or incomplete poll.
- **R-PRW-52** A PR's state is kept across a restart: an alert is not repeated, a held approval stays held and keeps its clock, reminders continue from the `reminders_sent` kept, a dismissal stays (R-PRW-62). A known PR whose review or CI record begins at the first poll after a restart does so silently (R-PRW-28); a record kept from before the restart whose condition still holds carries on, with one reminder if one is due (R-PRW-54).

### Reminders

- **R-PRW-53** A record that is alerting (not held) sends a reminder when the business time since its `since` reaches the next whole multiple of `reminder_business_hours` (R-STO-63, R-ENG-81): a record has `floor(business hours since / reminder_business_hours)` reminders due (the quotient is allowed one billionth for rounding, so 0.3 business hours at 0.1 an hour is 3 reminders), and it has sent `reminders_sent` of them. A negative `reminder_business_hours` never sends a reminder and raises no error. Reminders count only business hours, so none falls due overnight, at a weekend or on a holiday.
- **R-PRW-54** A poll sends at most one reminder for each record, however many are due (a tracker that was down for 4.5 business hours sends one, `4h`, at its first poll, and no more until the 5 business hours are reached); it then counts all those due as sent. The hours it shows are the number due times `reminder_business_hours`.
- **R-PRW-55** A reminder is sent for a record whose banner entry was dismissed (R-PRW-62), and each record has its own clock, so a CI record and a review record remind at their own times.
- **R-PRW-56** With `hourly_reminders` false (R-STO-62) the reminders that fall due are counted as sent (`reminders_sent` grows) and nothing is sent, for every kind of record, first alerts excepted; turning it on later replays nothing. A PR frozen by R-PRW-30 sends no reminder.
- **R-PRW-57** A `reminder_business_hours` of 0 is not guarded: a poll that works out the reminders of a PR record (a record that exists, or one that begins at the seed poll) fails with `poll failed: ZeroDivisionError(...)` in `tracker.log` (R-STO-49), at the first PR in the order `gh` listed them that has such a record. The PRs listed before it were stepped and saved and have their rows; it and the PRs after it were not (no row, no file when new). Nothing else of the poll is applied: `pr_health` is as it was (`ok` true, `last_poll` null at first, no banner entry), the seed state and the next gh poll time are unchanged, so `gh` is asked again at every tracker poll while the value stays 0. Quirk.

### Notifications

- **R-PRW-58** A first alert's title is `<icon> <what> · <repo>#<number>` with the text of the table in Formats: `✅ Approved`, `✋ Changes requested`, `❌ CI failed`, and `💬 <n> new comment` / `💬 <n> new comments` (R-PRW-68). An approval released by R-PRW-49's time-out while `ci` is `pending` reads `✅ Approved, CI still running`. A reminder's title is `⏰ ` followed by `Approved <h>h, not merged`, `Changes requested <h>h`, `CI failing <h>h` or `New comments <h>h, unread`, then ` · <repo>#<number>`, `<h>` written without a decimal point when whole and else with one decimal place (`0.5h`).
- **R-PRW-59** The body of every PR notification is the PR's title with whitespace runs collapsed and edges removed, or `<repo>#<number>` when that is empty. Titles and bodies are cut as R-ENG-56 says, the sound is `notification_sound` (R-STO-61, R-ENG-57).
- **R-PRW-60** A poll that makes PR alerts sends them after the session alerts of that poll, in the order `gh` listed the PRs, and for one PR review first, then CI, then comments. More than three alerts in a poll are batched as R-ENG-58 says (`<n> alerts need you`, and PR alerts count).

### Dismiss

- **R-PRW-61** `POST /api/pr/<key>/dismiss` goes through the POST request pipeline of `03-engine.md` (R-STO-91, R-STO-27, R-ENG-60 to R-ENG-63) with the path `/api/pr/<one segment>/<one segment>` (else 404 `{"error": "not found"}`) and the one action `dismiss` (any other action answers 400 `{"error": "bad action"}` after the key check, before the body). A key the tracker holds no PR for answers 404 `{"error": "no such PR"}` after the body checks. Then the body's `dimension` must be exactly `review`, `ci` or `comments`, else the answer is 400 `{"error": "dimension must be one of review, ci, comments"}` and nothing changes. Success answers 200 `{"ok": true}`.
- **R-PRW-62** Dismissing `review` or `ci` hides that record's banner entry (R-PRW-43) and marks the record `dismissed` in its `tracker.json`; the row stays `alerting` (R-PRW-41), reminders go on (R-PRW-55) and the dismissal survives a restart. Dismissing a dimension that has no record, or dismissing twice, answers 200 and changes nothing.
- **R-PRW-63** A dismissal belongs to its record: a new record of the dimension (another kind, R-PRW-47; or the same condition begun again after it ended) is not dismissed and has its banner entry. Dismissing a held approval is therefore lost when it is released (R-PRW-49). Quirk.
- **R-PRW-64** Dismissing `comments` ends the comments record (the entry, `alerting`, `new_comments` and the reminders go) and moves the mark of R-PRW-66 to the newest comment time of the last observation, never backwards; comments that came after that poll stay unread.
- **R-PRW-65** A dismissal is accepted whatever `pr_watch` and `pr_health.ok` say, for a PR the tracker still holds (answer 200, the record marked `dismissed`), and a dismissal made while a gh poll is running is kept when that poll's answer is applied.

### Comments

- **R-PRW-66** Each PR keeps `comments_mark`, the time of the newest comment the user has acknowledged. A comment is new when its time is strictly later than the mark. The mark moves only by R-PRW-64 and at the places R-PRW-67 names, never because comments were read in a poll.
- **R-PRW-67** At the seed poll (R-PRW-28) a PR the tracker had no `tracker.json` for has its mark set to its newest existing comment (`0` when it has none), so comments already there are read and nothing alerts; the same happens to a PR whose saved `tracker.json` has no `comments_mark` (null: saved by an older tracker), at whatever poll it is met, and that poll also ends silently any comments record the PR had. A saved `tracker.json` is read leniently: `last.comment_times` entries that are not numbers are dropped, a `last.comment_floor` that is not a number is 0, a `comments_mark` that is text, a boolean or missing is null, and a record with an empty or missing `kind` is no record. A PR first seen at a later poll starts with mark `0`, so every comment is new and alerts. A PR known from before a restart keeps its mark, so comments made while the tracker was down alert at the first poll.
- **R-PRW-68** While a PR has new comments (their number `n` is how many times are later than the mark) it has a comments record (R-PRW-46): the first alert says `💬 <n> new comment(s)`, `<n>` as it was at that poll; a comment that arrives later raises `n` in the row (`new_comments`) and the banner entry (`count`) without a new alert. When the floor of R-PRW-26 is later than the mark the count is a lower bound: `capped` and `new_comments_capped` are true and a title reads `<n>+ new comments`, even for 1. `new_comments` is 0 and `new_comments_capped` false for a PR with no comments record. If every new comment goes away (deleted) the record ends silently with the mark unchanged.
- **R-PRW-69** Comments alert at every poll, including the seed poll, for a PR that was already known (R-PRW-67), and are never held for CI. After a dismissal (R-PRW-64) a comment newer than the mark begins a new record and alerts.
- **R-PRW-70** A comments record sends the reminder of R-PRW-58 every business hour until it ends (the user dismisses, R-PRW-64, or the comments are deleted); its `since` is the poll that first alerted.

## Formats

### The query

The query is this text exactly (one line, single spaces, the three counts being the page size 100, the 20 conversation comments and the 20 reviews a PR is asked for):

```
query($cursor:String){ viewer{login} search(query:"is:pr is:open author:@me", type:ISSUE, first:100, after:$cursor){ issueCount pageInfo{hasNextPage endCursor} nodes{ ... on PullRequest { id number title url isDraft updatedAt reviewDecision repository{nameWithOwner} comments(last:20){totalCount nodes{createdAt author{login __typename}}} reviews(last:20){totalCount nodes{state submittedAt bodyText author{login __typename} comments{totalCount}}} commits(last:1){nodes{commit{oid statusCheckRollup{state}}}} } } } }
```

### The answer

A complete answer for the user `octocat` with one open PR (the fields the tracker reads are all here):

```json
{
  "data": {
    "viewer": {"login": "octocat"},
    "search": {
      "issueCount": 1,
      "pageInfo": {"hasNextPage": false, "endCursor": "Y3Vyc29yOjE="},
      "nodes": [
        {
          "id": "PR_kwDOexample",
          "number": 12,
          "title": "Fix the widget",
          "url": "https://example.test/testorg/widgets/pull/12",
          "isDraft": false,
          "updatedAt": "2026-03-03T09:00:00Z",
          "reviewDecision": "APPROVED",
          "repository": {"nameWithOwner": "testorg/widgets"},
          "comments": {"totalCount": 2, "nodes": [
            {"createdAt": "2026-03-03T08:00:00Z", "author": {"login": "ada", "__typename": "User"}},
            {"createdAt": "2026-03-03T08:30:00Z", "author": {"login": "ci-helper", "__typename": "Bot"}}
          ]},
          "reviews": {"totalCount": 1, "nodes": [
            {"state": "APPROVED", "submittedAt": "2026-03-03T08:45:00Z", "bodyText": "Looks good",
             "author": {"login": "ada", "__typename": "User"}, "comments": {"totalCount": 1}}
          ]},
          "commits": {"nodes": [{"commit": {"oid": "abc123", "statusCheckRollup": {"state": "SUCCESS"}}}]}
        }
      ]
    }
  }
}
```

It gives (R-PRW-16 to R-PRW-26) `review` `approved`, `ci` `passed` and three human comment times: the conversation comment of `ada` at 08:00 and the review's inline comment and its text, both at 08:45 (the Bot comment counts nothing).

### `prs`, `banner` and `pr_health` of `GET /api/state`

What the tracker shows for the answer above when its poll at 10:00:00 UTC on 2026-03-03 is the first to list the PR after the seed poll (so the approval and the three comments alert at that poll) and a request arrives at the same clock reading:

```json
{
  "prs": [
    {"key": "pr-testorg-widgets-12", "group": "approved", "repo": "testorg/widgets", "number": 12,
     "title": "Fix the widget", "url": "https://example.test/testorg/widgets/pull/12", "draft": false,
     "review": "approved", "ci": "passed", "updated": 1772528400.0, "alerting": true, "ci_wait": false,
     "new_comments": 3, "new_comments_capped": false}
  ],
  "banner": [
    {"id": "pr-testorg-widgets-12:review", "key": "pr-testorg-widgets-12", "dimension": "review", "kind": "approved",
     "repo": "testorg/widgets", "number": 12, "title": "Fix the widget",
     "url": "https://example.test/testorg/widgets/pull/12", "since": 1772532000.0, "business_seconds": 0.0},
    {"id": "pr-testorg-widgets-12:comments", "key": "pr-testorg-widgets-12", "dimension": "comments", "kind": "comments",
     "repo": "testorg/widgets", "number": 12, "title": "Fix the widget",
     "url": "https://example.test/testorg/widgets/pull/12", "since": 1772532000.0, "business_seconds": 0.0,
     "count": 3, "capped": false}
  ],
  "pr_health": {"enabled": true, "ok": true, "error": "", "last_poll": 1772532000.0}
}
```

With `gh` down the banner starts with
`{"id": "gh-unavailable", "kind": "gh_unavailable", "message": "PR watcher: gh unavailable (gh api graphql: exit 4: not logged in)"}`
and `pr_health` is `{"enabled": true, "ok": false, "error": "gh api graphql: exit 4: not logged in", "last_poll": 1772532000.0}`.

### A PR's `tracker.json`

The file of the PR above after that poll (the layout is the one in the Formats of 01-storage.md):

```json
{
  "ci": null,
  "comments": {"dismissed": false, "held": false, "kind": "comments", "reminders_sent": 0, "since": 1772532000.0},
  "comments_mark": 0.0,
  "first_seen": 1772532000.0,
  "last": {
    "ci": "passed",
    "comment_floor": 0.0,
    "comment_times": [1772524800.0, 1772527500.0, 1772527500.0],
    "draft": false,
    "head_oid": "abc123",
    "number": 12,
    "repo": "testorg/widgets",
    "review": "approved",
    "title": "Fix the widget",
    "updated": 1772528400.0,
    "url": "https://example.test/testorg/widgets/pull/12"
  },
  "review": {"dismissed": false, "held": false, "kind": "approved", "reminders_sent": 0, "since": 1772532000.0}
}
```

### Notification texts

| Event | Title | Body |
|---|---|---|
| Approved | `✅ Approved · testorg/widgets#12` | `Fix the widget` |
| Approved, released by the time-out while CI still runs | `✅ Approved, CI still running · testorg/widgets#12` | `Fix the widget` |
| Changes requested | `✋ Changes requested · testorg/widgets#12` | `Fix the widget` |
| CI failed | `❌ CI failed · testorg/widgets#12` | `Fix the widget` |
| One new comment | `💬 1 new comment · testorg/widgets#12` | `Fix the widget` |
| Three new comments | `💬 3 new comments · testorg/widgets#12` | `Fix the widget` |
| A window was full | `💬 20+ new comments · testorg/widgets#12` | `Fix the widget` |
| Reminder, approved 1 business hour | `⏰ Approved 1h, not merged · testorg/widgets#12` | `Fix the widget` |
| Reminder, changes requested | `⏰ Changes requested 2h · testorg/widgets#12` | `Fix the widget` |
| Reminder, CI failing | `⏰ CI failing 1h · testorg/widgets#12` | `Fix the widget` |
| Reminder, comments | `⏰ New comments 1h, unread · testorg/widgets#12` | `Fix the widget` |
| Reminder with `reminder_business_hours` 0.5 | `⏰ CI failing 0.5h · testorg/widgets#12` | `Fix the widget` |
| More than three alerts | `5 alerts need you` | the first three titles joined by `; `, then `; and 2 more` |

### `tracker.log`

```
2026-03-03T10:00:03 gh PR poll failed: gh api graphql: exit 4: not logged in
2026-03-03T10:12:07 gh PR poll recovered
```

## Edge cases

- Given a page that says there is another but gives no cursor, when the poll runs, then it fails and no PR of the page is kept (R-PRW-03, R-PRW-12).
- Given three PRs on three pages, when the poll runs, then `gh` is run three times, the second and third with `-f cursor=<endCursor>` (R-PRW-02).
- Given an answer with `errors` and good `data`, when the poll runs, then it fails with `GraphQL errors: ...` and the data is not used (R-PRW-08).
- Given an `issueCount` of 3 and two usable nodes, when the poll runs, then it is incomplete (`collected 2 of 3 PRs`), nothing is archived or alerted and the banner says why (R-PRW-13, R-PRW-30).
- Given a node with an unparsable `updatedAt` beside a good one, when the poll runs, then the whole poll is incomplete; given a `nameWithOwner` that is null, then it fails with `unexpected gh result: ...` instead (R-PRW-14).
- Given a null `reviewDecision` and reviews `APPROVED` then `DISMISSED` by one author, when the poll runs, then `review` is `pending` (R-PRW-18, R-PRW-19).
- Given a bot's comment, the user's own comment and a deleted account's comment, when the poll runs, then only the last counts (R-PRW-22).
- Given a review with 5 inline comments and no text, when the poll runs, then it counts 5 comments at its submission time (R-PRW-24).
- Given a PR met at the first complete poll after startup that is approved with CI pending, when it is polled, then it is not held and sends nothing (R-PRW-28, R-PRW-49).
- Given a first poll that fails and a second that works, when the second runs, then it is the seed poll and sends nothing (R-PRW-28).
- Given `pr_watch` switched off for a tracker poll and on again, when `gh` is next asked, then the answer is a seed poll: PRs that had no record of a dimension begin it silently, even if a gh poll was not due while it was off (R-PRW-28, R-PRW-29).
- Given an approved PR with CI pending for 89 minutes, when polled, then nothing is sent; at 91 minutes it alerts with `, CI still running` (R-PRW-49, R-PRW-50).
- Given an approved PR with failing CI, when CI passes, then `✅ Approved` alerts (R-PRW-49).
- Given an approval that is released and then CI fails, when polled, then only the CI record alerts and the approval is not held again (R-PRW-49).
- Given a PR that is approved, goes back to pending and is approved again, when polled, then it alerts each time (R-PRW-47).
- Given a draft that is approved, when polled, then it has no review record; when it is made ready it alerts (R-PRW-46, R-PRW-47).
- Given `gh` failing for an hour of business time, when it answers again, then reminders that fell due are sent once at that poll and CI failures that came and went meanwhile are never announced (R-PRW-30, R-PRW-32, R-PRW-54).
- Given the tracker down for 4.5 business hours with a record, when it starts, then one reminder `4h` is sent (R-PRW-52, R-PRW-54).
- Given an unchanged answer, when polled, then no file is rewritten (R-PRW-51).
- Given three failed polls in a row and a `gh_poll_seconds` of 1000, when the third fails, then the next poll is 600 seconds later (R-PRW-34).
- Given a PR missing from a complete answer, when polled, then its folder moves to `.archive`, its banner entries vanish and nothing is sent (R-PRW-35).
- Given a dismissed approval that becomes `changes`, when polled, then the new entry shows (R-PRW-63).
- Given a dismissal of `comments` and a comment that arrives afterwards, when the next poll runs, then that comment alerts as a new record (R-PRW-64, R-PRW-69).
- Given a comment in the same second as the mark, when polled, then it is not new (R-PRW-66).
- Given a window of 20 comments all newer than the mark and a `totalCount` of 25, when polled, then the title reads `20+ new comments` (R-PRW-26, R-PRW-68).
- Given a `reminder_business_hours` of 0, a plain PR listed first and an approved one second, when the seed poll runs, then the first has its row and file, the second none, `pr_health` is unchanged and `gh` is asked at every tracker poll (R-PRW-57).
- Given a repository named in `pr_repos_last` in another case, when rows are ordered, then it still sorts last (R-PRW-39).
- Given a dismissed held approval, when it is released, then its banner entry shows, the dismissal being lost (R-PRW-63).
- Given a dismissal of a PR the tracker holds nothing for, when requested, then the answer is 404 `{"error": "no such PR"}`; given a dimension other than `review`, `ci` or `comments`, then 400 (R-PRW-61).
- Given a tenth page that says there is another and has no cursor, when the poll runs, then it fails with the cursor error, not the 10-page error (R-PRW-03).
- Given a saved `approved` review record and `gh` now saying changes are requested, when the seed poll runs, then `✋ Changes requested` alerts; given a saved `changes` record and a pending-CI approval, then the approval is held (R-PRW-28, R-PRW-46, R-PRW-49).
- Given `testorg/zzz#1` and `testorg/aaa#2` both approved and announced, and CI then fails on `aaa#2`, when the banner is read, then the two `approved` entries are `aaa#2` then `zzz#1`, while `prs` lists `zzz#1` before `aaa#2` (R-PRW-43, R-PRW-37).
- Given `testorg/alpha#1` and `other/zeta#1`, when rows are ordered, then `other/zeta` comes first (R-PRW-39).
- Given a PR folder whose `tracker.json` is not valid JSON, when no open PR matches it, then it is never archived; a folder holding `{}` is (R-PRW-35).
- Given an `approval_ci_wait_minutes` of 0 and an approval with pending CI, when polled, then it alerts at once with `, CI still running`; with failing CI it is held (R-PRW-50).
- Given a PR listed on two pages, when the poll runs, then it is one PR with the later copy's data, and it alerts in the position of its first listing (R-PRW-15, R-PRW-60).
- Given `isDraft` of `"false"` or `1`, when the node is read, then the PR is a draft; given `0`, `""` or null, then it is not (R-PRW-16).
- Given a saved `comments_mark` that is missing and a saved comments record, when the PR is next polled, then the mark is adopted and the record ends silently (R-PRW-67).
- Given a dismissal while the watcher is off, when requested for a PR the tracker holds, then the answer is 200 and the record is marked (R-PRW-65).

