# core

Shared code for every model: AIDev access (`aidev`), settings (`config`), account groups (`accounts`),
the base table (`base_table`), repository history features (`history`), the prediction contract
(`prediction`), commit order (`commits`), cumulative diffs and comment hunks (`hunks`), text
embeddings (`embeddings`), prediction moments (`moments`), shared PR features (`pr_features`), the Claude model of
Claude Code PRs (`claude_model`), instruction-file changes (`instruction_files`), metrics and experiment
tracking.
Models import from here and never from each other.
## Base table

One row per agent PR in AIDev-pop: the rows every model starts from. Each model joins the detail tables
it needs only for these PRs.

```
uv run python -m core.base_table
```

It writes `DATA_DIR/interim/base_prs.parquet` and the step counts to `base_prs_steps.json` next to it
(paths from `core.config.interim_paths`). Read it in DuckDB with `core.base_table.register(con, path)`,
which adds the view `base_prs`.

### Columns

| column | source |
|---|---|
| `pr_id`, `agent`, `author`, `created_at`, `merged_at`, `closed_at`, `state` | `pull_request` (`author` is `pull_request.user`) |
| `repo_id`, `repository` | `pull_request.repo_id`, `repository.full_name` |
| `n_commits` | distinct commits of the PR in `pr_commits` |
| `files_changed` | distinct file names of the PR in `pr_commit_details` |
| `additions`, `deletions` | each commit's `commit_stats_additions` / `commit_stats_deletions`, summed over the PR's commits |
| `size_complete` | every commit in `pr_commits` has rows in `pr_commit_details` |
| `force_pushed` | the PR has a `head_ref_force_pushed` event in the uncut `pr_timeline`, at any date |

The saved file keeps force-pushed PRs with `force_pushed = true`; `register()` leaves them out unless
called with `include_force_pushed=True`.

**These columns describe the PR at the v5 snapshot, not when it was opened.** `n_commits`, size, `state`,
`merged_at` and `closed_at` include everything that happened later, such as commits pushed after review.
Use them for labels and for choosing rows, never as PR-open features: a model that needs size at open
builds it from the PR's first commit(s) in its own features step.

### Size: source and caveats

`pull_request` has no size columns (checked with `DESCRIBE` at the pin), so size comes from
`pr_commit_details`, reading only `pr_id`, `sha`, `filename` and the two commit totals, never `patch`.

- **Lines are counted per commit.** `additions` and `deletions` add up every commit's totals, so a line
  changed in several commits of the PR is counted once per commit. They measure the work in the commits,
  not the PR's final diff, and are larger than GitHub's PR diff when a PR rewrites its own lines. Merge
  commits (about 129k of the 1.72M `pr_commits` rows have a message starting with "Merge") can add lines
  from the base branch. The largest PRs reach millions of lines (median 116 added, 99th percentile
  about 77k, maximum 58.8M), so use logs or ranks, not raw values.
- **Commit totals, not file rows.** The per-file `additions` and `deletions` are missing on 102,648 commits'
  file rows and a commit's file list stops at 300 files (10,333 commits stop exactly there), while
  `commit_stats_*` is always set. `files_changed` still counts only the listed files.
- **At most 30 commits per PR have details.** 6,101 PRs have more than 30 commits; their size covers only
  30 of them and `size_complete` is false (350,131 commits missing in total). Filter on `size_complete`
  where size matters.
- **At most 250 commits per PR are listed** in `pr_commits` (671 PRs reach it), so `n_commits` stops at 250.
- 1,558 PRs have no commits at all: `n_commits` is 0 and size is null.
- **Commits have no dates,** so the cutoff cannot reach them: `n_commits` and size can include commits
  pushed after 2026-03-31 to PRs created before it.

### Filtering steps (measured at the pin)

| step | rows | dropped | reason |
|---|---:|---:|---|
| AIDev-pop `pull_request` | 361,296 | | all agent PRs in the pinned v5 file |
| created on or before 2026-03-31 | 361,296 | 0 | the data cutoff; no PR in v5 is created after it |
| with a known repository | 361,296 | 0 | every `repo_id` is in `repository` |
| not force-pushed (default) | 316,049 | 45,247 | a force push breaks the commit order |

Against the proposal: 361k PRs, 25.4k repositories (25,402), the agent counts (Claude Code 172,597,
Copilot 98,384, Codex 62,731, Cursor 12,908, Devin 11,219, Jules 3,457) and about 247k merged (246,777)
all match. **Force-pushed PRs do not:** the proposal says about 3%, but in v5 they are 12.5% (45,247). The
share grew over time, from about 5% of PRs created in mid-2025 to 16% in March 2026, and differs by
agent: Claude Code 20.0%, Cursor 8.0%, Codex 6.0%, Copilot 5.4%, Devin 4.6%, Jules 3.4%. The 3% matches
the earlier, smaller AIDev releases, not v5. 1,267 of them were force-pushed only after the cutoff; they
are flagged too, because their commits come from the later snapshot. Leaving them out removes a fifth of
Claude Code's PRs, so the default changes the agent mix (24,297 repositories and 214,671 merged PRs
remain).

`merged_at` and `closed_at` are as of the v5 snapshot: 1,793 PRs were merged and 3,135 closed after the
cutoff, although every PR was created before it.

## Splits

Every model evaluates on the splits in `core.splits` and makes none of its own. They use only `pr_id`,
`repo_id`, `agent` and `created_at`, never a label or flag, and cover all 361,296 base-table PRs,
force-pushed ones too. A model joins its own rows (files, hunks, comments) to the PR ids of each part, so
all rows of one PR are on the same side.

```python
from core import splits
from core.config import interim_paths, load_settings

prs = splits.load_base_prs(interim_paths(load_settings().data_dir).base_table)
time = splits.time_split(prs)  # time.train / .validation / .test: sets of pr_id
repository = splits.repository_split(prs)  # repository.frame(): pr_id, part, for joins
for agent in splits.agent_splits(prs):  # agent.name is "agent:<agent>"; pass it to core.tracking
    print(agent.name, len(agent.test))
```

Always compute splits on all base-table PRs as above and join your rows to them, so every model reports
the same split sizes. The repository split is also stable on subsets: each repository's part depends only
on its own id, so calling it on fewer PRs gives those PRs the same parts. The agent split
tests a new agent, not time order: train holds other agents' PRs created after many of the held-out
agent's test PRs.

| split | train | validation | test |
|---|---|---|---|
| `time` | created before 2026-02-26 | 2026-02-26 to 2026-03-14 | from 2026-03-15 |
| `repository` | about 65% of repositories | about 15% of repositories | about 20% of repositories |
| `agent:<agent>` | other agents, before 2026-03-15 | other agents, from 2026-03-15 | the held-out agent |

The two dates are fixed in `core.config` (`TIME_SPLIT_VALIDATION_START`, `TIME_SPLIT_TEST_START`): the
day boundaries closest to the 70% and 85% points of `created_at`. `splits.time_cutoffs()` recomputes those
points to show drift but never moves the dates. Each repository's part comes from SHA-256 of
`"{SEED}:{repo_id}"` mapped to [0, 1): below 0.20 test, below 0.35 validation, the rest train
(`REPOSITORY_SPLIT_*_SHARE` in `core.config`). So the repository split is the same on any machine, in any
row order and on any subset of PRs, and its shares are close to, not exactly, 65 / 15 / 20%.

### Sizes (measured at the pin)

`uv run python -m core.splits` writes these to `DATA_DIR/interim/splits_summary.json`, with first and last
`created_at` and PRs per agent for every part.

| split | train | validation | test |
|---|---:|---:|---:|
| `time` | 253,914 (70.3%) | 52,003 (14.4%) | 55,379 (15.3%) |
| `repository` (repositories) | 16,486 (64.9%) | 3,882 (15.3%) | 5,034 (19.8%) |
| `repository` (PRs) | 225,586 (62.4%) | 72,147 (20.0%) | 63,563 (17.6%) |
| `agent:Claude_Code` | 171,886 | 16,813 | 172,597 |
| `agent:Copilot` | 215,671 | 47,241 | 98,384 |
| `agent:Cursor` | 294,432 | 53,956 | 12,908 |
| `agent:Devin` | 295,143 | 54,934 | 11,219 |
| `agent:Google_Jules` | 302,521 | 55,318 | 3,457 |
| `agent:OpenAI_Codex` | 249,932 | 48,633 | 62,731 |

PRs per agent in each part of the time split:

| agent | train | validation | test |
|---|---:|---:|---:|
| Claude_Code | 101,913 | 32,118 | 38,566 |
| Copilot | 79,940 | 10,306 | 8,138 |
| OpenAI_Codex | 48,547 | 7,438 | 6,746 |
| Cursor | 9,960 | 1,525 | 1,423 |
| Devin | 10,180 | 594 | 445 |
| Google_Jules | 3,374 | 22 | 61 |

### What to watch for

- **Short, recent test windows.** PR volume grows steeply (99,130 PRs in March 2026 alone), so validation
  and test each cover only about 17 days. Test PRs had at most 17 days before the data ends to be
  reviewed, reworked or merged: a label with an observation window must account for this.
- **Agents shift over time.** Claude Code is 40% of time-train but 70% of time-test; Google Jules has 22
  validation and 61 test PRs, too few for a per-agent number on the time split.
- **Repository sizes vary.** The repository split holds out 19.8% / 15.3% of repositories, but its PR
  shares are 62.4 / 20.0 / 17.6%: the largest repository (13,461 PRs) is in validation.
- **Claude Code's agent split** leaves 16,813 validation PRs (4.7%), since the other agents have few PRs
  after 2026-03-15.

## Commit order

Every commit of every base-table PR, in order, with time bounds, and a helper that says which commits
came after a review or comment.

```
uv run python -m core.commits      # after core.base_table
```

It writes `DATA_DIR/interim/commits.parquet`, the step counts in `commits_steps.json`, each review's
head commit in `review_heads.parquet` with its match counts in `review_heads_steps.json`, and the order
check in `commits_check.json` (paths from `core.config.interim_paths`).
`core.commits.register(con, commits_path, review_heads_path)` adds the views `commits` and
`review_heads` and the SQL macro `commit_state`.

### Columns

| column | meaning |
|---|---|
| `pr_id`, `sha` | one row per commit of the PR |
| `position` | 1 for the first commit, in the order below |
| `time_after` | time of the last dated timeline event before the commit (null if none) |
| `time_before` | time of the next dated timeline event after it (null if none) |
| `merge_from_main` | the first line of the message merges `main`, `master`, `develop`, `development`, `dev` or `trunk` into the branch (also via `origin/` or `upstream/`) |
| `order_source` | `timeline` or `pr_commits` |

### Where order and time come from

**AIDev has no commit times.** `pr_commits` and `pr_commit_details` have no date column, and all 1.72M
`committed` events in `pr_timeline` have an empty `created_at` (checked on the raw file; `reviewed`
events are undated too). Every other timeline event is dated, and the timeline is in time order in
99.96% of PRs (311,177 of 311,292), so a commit's time lies between the dated events around it:
`time_after` and `time_before`. 576,767 of 1,421,378 commits have a `time_after` (most first commits come
before any dated event), 1,376,840 have a `time_before`, and 554,009 have both; the window is a median of
21 minutes wide (p75 5 hours, p90 60 hours). GitHub places a commit in the timeline by its commit date,
not when it was pushed.

The order is the row order of the `committed` events when they list every commit of the PR in
`pr_commits`, otherwise the row order of `pr_commits`, with no time bounds. Where both list every commit,
the two orders are identical in all 314,645 PRs.

| step | PRs | dropped | reason |
|---|---:|---:|---|
| base-table PRs (force-pushed left out) | 316,049 | | `core.base_table` |
| with commits | 315,012 | 1,037 | no commit in `pr_commits` or the timeline: order cannot be recovered |

Order source: `timeline` 314,792 PRs, `pr_commits` 220. With `timeline`, a PR can have commits that
`pr_commits` lacks (3,606 commits in 401 PRs, mostly past its 250-commit limit); they have no rows in
`pr_commit_details` either. 115 PRs have a timeline out of time order, which gives 1,691 commits a
`time_after` later than their `time_before`; the helper still calls them before or after.

71,346 commits in 35,137 PRs are flagged `merge_from_main`. The rule reads only the message, since the
PR's base branch is not in AIDev. It flags `Merge pull request #N from owner/main` (1,867 commits, usually
a sync from upstream), and can misfire on "Merge dev to main" (the other direction) or "merge" used as a
plain verb ("Merge duplicate main functions"); about 30 unusual flagged messages read by hand were nearly
all real merges from main. Merges of other branches (`v3`, `next`, feature branches) and a bare "merge"
are not flagged.

### Commits after a review or comment

`commit_states(con, pr_id, at=..., commit_id=...)` (and the macro `commit_state` for bulk SQL) marks each
commit of the PR against an event:

- with a `commit_id` found in the PR: **after** if its position is later than that commit's, otherwise
  **before**; never ambiguous;
- otherwise with the event's time `at`: **after** when `time_after >= at`, **before** when
  `time_before <= at`, and **ambiguous** when the commit's window contains `at`.

Ambiguous cases (all base-table PRs with commits):

| event kind | events | events with an ambiguous commit | (event, commit) pairs | ambiguous pairs |
|---|---:|---:|---:|---:|
| review (`pr_reviews.submitted_at`) | 374,192 | 190,610 (50.9%) | 3,979,697 | 640,542 |
| review (head commit where matched, else `submitted_at`) | 374,192 | 94,535 (25.3%) | 3,979,697 | 330,878 |
| review comment (`created_at`) | 229,585 | 120,986 (52.7%) | 2,832,163 | 389,114 |
| PR comment (`pr_comments.created_at`) | 509,384 | 1,665 (0.3%) | 4,465,731 | 24,814 |

Events of PRs with no commit are not counted (for reviews, 374,192 of the 374,452 in `review_heads`).

PR comments are themselves dated `commented` events in the timeline, so they split commits almost
exactly. Reviews and review comments are not (`reviewed` events are undated), so about half of them have
a commit that could be on either side. Labels can drop ambiguous pairs, or use the commit id: review
comments carry `original_commit_id` (the head when the comment was written), and matched reviews their
head commit (below), which halves the ambiguous reviews.

### Reviews linked to their head commits

`pr_reviews` has no commit id. The timeline's `reviewed` events carry the head sha the review saw
(`commit_id`), but no date, review id, actor or body (all 379,286 rows), so no key joins the two. They are
linked by order: the dated timeline events split a PR's timeline into windows, a review falls in the
window of its `submitted_at`, and within one window the reviews (by `submitted_at`, then id) and the
`reviewed` events (by row) are paired in order when their counts are equal. A gap in a PR's timeline
row numbers is a dated event dropped by the data cutoff, so the rows after it (undated `reviewed` events
included) are left out rather than merged into the last window before the cutoff. `review_states(con,
review_id)` then places a matched review by its head's position (never ambiguous) and any other review by
`submitted_at`; in SQL, `commit_state(time_after, time_before, position, submitted_at, head_position)`
over the `review_heads` view.

`review_heads.parquet`: one row per review of a base-table PR, with `review_id`, `pr_id`,
`submitted_at`, `head_sha`, `head_position` (null when the head is not among the PR's commits) and
`match`:

| `match` | reviews | why |
|---|---:|---|
| `matched` | 248,713 (66.4%) | paired with the `reviewed` event in the same window, in order |
| `reply_only` | 67,827 | the review only replies to existing threads: GitHub lists no `reviewed` event for it |
| `more_reviews_than_events_in_window` | 42,881 | the window has more reviews than events, so the pairs are not known |
| `no_reviewed_event_in_window` | 9,770 | no `reviewed` event between the dated events around `submitted_at` |
| `head_pushed_after_review` | 2,847 | the paired head lies after a dated event later than `submitted_at`: the pair contradicts the order |
| `same_time_as_a_dated_event` | 1,156 | `submitted_at` equals a dated event's time, so the window is not known |
| `more_events_than_reviews_in_window` | 806 | more events than reviews, so the pairs are not known |
| `same_time_as_another_review` | 452 | another review in the window has the same `submitted_at`, so their order is not known |
| all | 374,452 | |

Only `matched` rows carry `head_sha` and `head_position`.

Most unmatched reviews that are not reply-only are bodiless `COMMENTED` reviews with no inline comment,
which GitHub often lists without a `reviewed` event of their own. 541 matched heads are not among the
PR's commits (rebased or squashed away, or past the 250-commit limit); those reviews fall back to
`submitted_at`.

**Check.** On the 76,469 matched reviews with top-level inline comments, the head is every comment's
`original_commit_id` for 75,734 (99.0%; `review_head_vs_comment_commit` in `commits_check.json`).

**Commits pushed before the review but after its head.** For 2,500 matched reviews, a commit after the
head lies before a dated event at or before `submitted_at`: GitHub records the head a review was started
on, so a review drafted before a push and submitted after it keeps the older head. Placed by position,
that commit counts as after the review although it could not respond to it. A label that needs
"commits made in response" can also require `time_after >= submitted_at` and report how many it drops.

### Order check against review comments

For each review comment, the head implied by the order is the last commit **before** the comment's time;
it should be the comment's `original_commit_id`.

| set | PRs | comments | head = `original_commit_id` | head = `commit_id` |
|---|---:|---:|---:|---:|
| sample of 100 PRs (seeded) | 100 | 651 | 566 (86.9%) | 320 |
| all | 40,316 | 229,585 | 179,821 (78.3%) | 102,737 |
| top-level only (`in_reply_to_id` null) | 40,316 | 160,527 | 134,809 (84.0%) | 74,662 |

`commit_id` is the comment's current position, moved to later commits, so `original_commit_id` is the
one to compare. On top-level comments, leaving out the 22,647 whose own commit is ambiguous at the
comment time, 134,809 of 137,880 agree (97.8%). The `original_commit_id` was placed after the comment in
only 132 cases.

**Why the rest disagree** (from about 20 cases read by hand, then counted over all 49,764 disagreements
with one-off queries; these counts and the 97.8% are not produced by `core.commits`):

1. **Replies keep their thread's commit** (20,389). A reply's `original_commit_id` is the commit the
   thread started on, not the head when the reply was written; most are coding-agent replies (13,760),
   usually after the agent pushed a fix. Not an order error: use top-level comments to check order.
2. **The comment's commit is ambiguous at its time** (22,698, including the 132 placed after it). No dated event lies between the push and
   the comment, so the implied head stops at an earlier commit. The helper returns ambiguous here; it is
   not a wrong order.
3. **No commit is placed before the comment** (3,604), for the same reason: all commits sit before the
   first dated event that comes after the comment.
4. **The reviewer commented on an older head** (2,701 top-level). A newer commit is placed before the
   comment (median 11 minutes before), but the comment names the previous one. Most are AI reviewers
   (1,440), which likely post minutes after fetching the head; people (987) likely reviewed a page opened
   before the push. In the cases read, the order looked right and the comment was stale.
5. **`original_commit_id` is not among the PR's commits** (372): the commit was rebased or squashed away
   without a force-push event, or the PR is at the 250-commit limit of `pr_commits`.

## pr_commit_details cut

Per-file patches of the reviewed PRs only, so hunk work does not scan the 12.4 GB file each time:

```
uv run python -m core.commit_details
```

Run it after the base table. It writes `DATA_DIR/interim/pr_commit_details.parquet` and its counts to
`pr_commit_details_steps.json` (paths from `core.config.interim_paths`): the columns in
`commit_details.KEPT_COLUMNS` for the base-table PRs with an inline review comment from a human or an AI
reviewer. Sizes, row counts and why some patches are missing: `dataset/README.md`.

## Hunks: cumulative diffs and review comments

Which file and hunk each inline review comment points at, and what the PR's diff (base to head) looked
like at any commit, built once for the correction corpus (resolved), the forecast's file level and the
AI-review signal:

```
uv run python -m core.hunks
```

Run it after `core.commits` and `core.commit_details`. It takes about 16 minutes, in 70 batches of about
100 MB of patch text each (one progress line per batch), with DuckDB at one thread and 1.5 GB: the cut's
patches add up to 6.9 GB of text and are stored in row groups of about 300 MB. The process stays near
200 MB. It writes, under `DATA_DIR/interim/` (paths from `core.config.interim_paths`):

| file | one row per | columns |
|---|---|---|
| `hunks.parquet` | hunk of a rebuilt diff | `pr_id`, `sha` (the commit the diff stands at), `filename`, `hunk_index`, `old_start`, `old_lines`, `new_start`, `new_lines`, `added`, `removed` |
| `comment_hunks.parquet` | inline review comment | `comment_id`, `pr_id`, `path`, `original_commit_id`, `side` (`LEFT`/`RIGHT`), `line`, `hunk_index`, `header_agrees`, `text_agrees`, `status` (`matched` or the reason it was dropped) |
| `hunks_steps.json` | | the counts below |
| `hunks_check_sheet.md` | | 50 matched comments, one per PR drawn with the seed, for the hand check |

Diffs are rebuilt at every commit a comment was written on. For other commits, call
`hunks.cumulative_diff(commits, sha)` (or `cumulative_diffs` for several) with the PR's commits in order.

### How it works

- **Rebuild.** AIDev has only per-commit patches. Each file is kept as a list of lines, each an unchanged
  base line (its number in the base file) or a line the PR added (its text), and each commit's patch is
  applied in `core.commits` order. Every context and removed line is checked against what the list holds
  there, so a wrong order or a missing commit fails instead of giving a wrong diff. A patch hunk with
  fewer than 3 trailing context lines, or a "No newline at end of file" mark on an old line, fixes where
  the file ends; a line with that mark differs from the same line with a newline, as in git. The diff is
  cut into hunks as `git diff` does: 3 context lines, and changes at most 6 unchanged lines apart share
  a hunk.
- **Match.** A comment's `diff_hunk` is one hunk of the PR diff at its `original_commit_id` (the head when
  it was written; `commit_id` has moved to a later commit for 52% of comments), cut off at the commented
  line. The line comes from the `@@ -a,b +c,d @@` header plus the lines below it: `LEFT` (old file) if the
  last line is removed, `RIGHT` (new file) otherwise. The comment is matched to the rebuilt hunk of its
  `path` that holds that line. Comments reach their PR through `pr_reviews` on
  `pr_review_comments.pull_request_review_id = pr_reviews.id`.
- **Two automatic checks** per matched comment: `header_agrees` (the rebuilt hunk starts at the same old
  and new lines as the comment's own hunk) and `text_agrees` (the comment's lines equal the rebuilt hunk's
  first lines, where the text is known; the "No newline" mark is ignored, since a `diff_hunk` stops
  before it).
- **Drops.** A diff is dropped at the first commit that cannot be used (no file details, a merge from
  main, a 300-file list) or the first file patch that cannot be applied (renamed or copied, no patch for
  changed lines, two different rows for one file, a patch that does not fit); diffs at earlier commits
  are kept. Comments on a dropped diff get its reason.

### Results (measured at the pin, 2026-11-28)

282,404 inline comments in the 45,914 PRs of the cut.

| status | comments |
|---|---:|
| **matched** | **166,209** (58.9% of all; 73.8% of the 225,143 in PRs with a commit order) |
| PR not in `core.commits` (force-pushed) | 57,261 |
| a merge-from-main commit up to the comment's commit | 26,973 |
| a file renamed or copied (old name not in AIDev) | 10,771 |
| a file changed lines but has no patch | 9,638 |
| the comment has no `diff_hunk` | 4,374 |
| a patch does not fit the file rebuilt so far | 3,049 |
| a commit lists 300 files (list may be cut) | 1,556 |
| a commit with no file details (beyond the first 30, or missing) | 1,355 |
| the comment's file is not in the rebuilt diff | 647 |
| `original_commit_id` is not one of the PR's commits | 352 |
| the commented line is in no rebuilt hunk | 167 |
| a file has two different rows in one commit | 52 |

- **Diffs:** 62,867 (PR, commit) diffs, 49,221 rebuilt; 33,826 PRs have at least one. Dropped diffs and
  PRs by reason are in `hunks_steps.json` (PRs by the reason of their first failed diff).
- **Agreement:** of the 166,209 matched comments, the rebuilt hunk starts where GitHub's does for 161,014
  (96.9%) and its lines are identical for 157,319 (94.7%).
- Once a diff is rebuilt, the comment's file or line is missing for only 814 comments (0.5%).
- **Patches that do not fit** (3,049 comments) are histories that do not add up, such as the same patch
  applied twice (a commit missing or repeated in AIDev). On 300 PRs with such failures, the line checks
  drop 8 of 680 diffs the looser first version rebuilt, and never the other way round.
- **Text disagreements** (300 sampled): 46% are line order inside one rewritten block, 27% other
  alignment differences, 17% a GitHub hunk longer than the rebuilt one; the matched hunk is still the
  one holding the commented line.

### Hand check (PRF-90): pending a team member

`hunks_check_sheet.md` holds 50 PRs drawn with the seed (`ORDER BY hash(pr_id + SEED)`, one matched
top-level comment each), with the comment's own hunk (what GitHub showed the reviewer) next to the
rebuilt hunk it was matched to, a GitHub link and boxes to tick.

- **First pass by Claude Code, not yet a hand check:** 49 of the 50 rebuilt hunks are identical to the
  comment's own hunk (both automatic checks true). The other (PR 3133214926,
  `.github/workflows/build.yml`) was read line by line: same file, same start, and it holds the commented
  line; its lines are ordered differently inside a large rewritten block. So the first pass finds 0 wrong
  matches in 50 (95% Wilson interval 0% to 7.1%).
- **To do:** a team member ticks the 50 verdicts in the sheet and records here the count of right and
  wrong hunks. Until then criterion 3 of PRF-90 is open.
- The sample measures how often a match is right (precision). How many comments are matched comes from
  the counts above, by reason.

### Limits

- **Merges from main** drop the most (26,973 comments): their patches mix in base-branch changes, so the
  diff at or after one is not rebuilt.
- **Renamed files** are dropped: `pr_commit_details` has no previous file name.
- **Trailing context** past the last line a patch showed has unknown text, and while no patch has
  reached the file's end, up to 3 such lines are added; start lines are unaffected.
- **Line order in big rewrites:** inside one change block, removals are listed before additions; git may
  interleave them, so `text_agrees` can be false for the right hunk (5.3% of matches).
- **Context text** is known only for base lines some patch showed; others are kept with unknown text.

## History features

What earlier agent PRs of the same repository did to the files a PR touches, from AIDev only (no mining).
A model calls it from its features step:

```python
from core import aidev, history

con = aidev.connect(tables=history.TABLES)
# The model creates three inputs in `con`:
#   prs(pr_id, as_of)         its PRs and prediction moment (as_of NULL = the PR's created_at)
#   files(pr_id, filename)    the files of each PR it scores (at the first-code moment: the commits present then, `core.moments`)
#   rework(pr_id, reworked)   optional: a PR-level outcome label (the forecast's whether label),
#                             for the earlier outcome rate; the names predate the forecast
coverage = history.build(con, "prs", "files", "rework")
```

It creates two tables:

| table | one row per | columns |
|---|---|---|
| `file_history` | PR and file | `earlier_changes` (earlier PRs that changed the file), `earlier_human_comments` (human inline review comments on it in earlier PRs) |
| `pr_history` | PR | `earlier_prs`, `files`, `files_with_earlier_changes`, `earlier_changes_total`, `earlier_changes_max`, `earlier_human_comments_total`, `earlier_rework_prs`, `earlier_rework_rate` |

**Only the past counts.** An earlier PR is one of the same repository created strictly before the PR's
own `created_at` and before `as_of`. Comments count only if posted before `as_of`, and a rework outcome
only if the earlier PR was closed before `as_of`. Humans are `core.accounts` humans.
`tests/test_core_history.py` proves that later PRs, comments and closings change nothing.

**No history is explicit.** Counts are 0, and `earlier_rework_rate` is NULL when no earlier PR has a
known outcome (always NULL without rework labels; `earlier_rework_prs` is its sample size).
`build()` returns a `Coverage` with how many PRs and files had no history; report it.

**Limits.** Commits have no dates, so an earlier PR's files include commits it received after `as_of`.
Files are matched by path, so a renamed file starts with no history. Force-pushed PRs count as earlier
PRs: they still happened.

**Inputs are checked.** `prs` must list each PR once, with `as_of` (naive UTC, like AIDev's times) not
before its `created_at`, or `build()` raises `HistoryError`. PRs missing from AIDev and files of PRs not in
`prs` or with no name are dropped and counted in `Coverage`.

**Scale (untested on the full data).** Each count joins a PR with the earlier PRs of its repository, so a
file every PR touches (a lockfile, a changelog) in a repository with thousands of agent PRs means millions
of pairs. DuckDB streams them into the counts, and only `pr_id` and `filename` are read from
`pr_commit_details`; if it gets slow on the full data, rank PRs per file by `created_at` instead.

## Embeddings

One shared way to embed short texts, so grouping corrections by meaning and text features agree across
parts.

```python
from core import embeddings

vectors = embeddings.embed(["please add a test", None, "add tests for this"])  # shape (3, 384)
embeddings.similarity(vectors[0], vectors[2])  # cosine; a matrix for two stacks of rows
```

- **Model:** `sentence-transformers/all-MiniLM-L6-v2` at a pinned Hugging Face commit, 384 dimensions,
  CPU only (`EMBEDDING_MODEL`, `EMBEDDING_MODEL_REVISION`, `EMBEDDING_DIMENSIONS`, `EMBEDDING_BATCH_SIZE`
  in `core.config`). The first call that needs the model downloads it (about 90 MB) to the Hugging Face
  cache. Texts longer than 256 tokens are cut by the model.
- **Vectors** are float32 and L2-normalised, so cosine similarity is a dot product. The feasibility tests
  grouped texts at a similarity of 0.4 or more (`EMBEDDING_SIMILARITY_THRESHOLD`, compared with `>=`).
- **Empty or null texts** (`None`, `""`, only whitespace) get a zero vector, never reach the model and are
  not cached. Their similarity to anything is 0, so they never join a group; drop them first if a zero
  row would skew a mean.
- **Cache:** `DATA_DIR/interim/embeddings/<model>@<revision>/`, keyed by the SHA-256 of the text (exact
  text, no trimming). Each call that embeds new texts adds one `.npz` shard; texts already cached never
  reach the model, and a call with only cached texts never loads it. A new model or revision gets its own
  folder. Repeated texts in one call are encoded once. Each call reads the whole cache (about 220 MB for
  the corpus), so pass all texts in one call rather than one call per repository. Shards are written under
  a temporary name and renamed when complete, so an interrupted run leaves no broken shard.

**Throughput** (`uv run python -m core.embeddings`, without the cache): 2,000 review comment bodies
(seeded sample of all `pr_review_comments`, AI-reviewer and bot comments included, median 241
characters) in 39.4 s, **51 texts per second**, on a Windows laptop CPU (Intel, 16 logical cores; torch
from PyPI, a CPU build on Windows and macOS, a CUDA build on Linux, which still runs on CPU here). At that rate the ~123k corpus corrections take
about **40 minutes** once; later runs read them from the cache. Long texts dominate the time and AI-reviewer comments
are often long, so human corrections likely go faster.

## Prediction moments and shared PR features

Two moments per base-table PR, computed once (`core.moments`, `data/interim/moments.parquet`), and the
features every model shares at each of them (`core.pr_features`, `data/interim/pr_features.parquet`). A
model adds only its own features on top and never rebuilds these.

```bash
uv run python -m core.moments       # after core.base_table and core.commits (under a second)
uv run python -m core.pr_features   # after core.moments (about 5 s)
```

```python
from core import pr_features

pr_features.build(con)  # earlier_correction_rate NULL
pr_features.build(con, "corrections")  # a table or view (pr_id, created_at) from core.corpus
pr_features.register(con, path)  # the view pr_features over the saved table
```

- **Task moment:** `created_at`. **First-code moment:** when the PR first has code and is ready for
  review (rules in `core/src/core/moments.py`, definition in the `models` skill). A commit has code when
  its `commit_stats` additions plus deletions are above 0. The moment is exclusive: features use only what
  happened strictly before it.
- **`moments` columns:** `pr_id`, `agent`, `task_moment`, `first_code_moment`, `moment_rule`, `exclusion`,
  `code_position` (the last commit present at the first-code moment: every commit placed before a dated
  event at or before it, and at least the first commit with code).
- **`pr_features`:** one row per PR and moment (`task` for every PR, `first_code` for PRs with that
  moment), with `moment_time`, and:
  - task text: `title_length`, `body_length`, `has_checklist`, `has_code_block`, `mentions_tests`
    (title and body), `linked_issues`, `linked_issue_title_length`, `linked_issue_body_length`;
  - `agent`;
  - author: `author_account_age_days` (at the moment), `author_followers`, `author_earlier_prs_in_repo`;
  - repository: `repo_earlier_prs`, `earlier_corrected_prs`, `earlier_correction_rate` (the corpus hook);
  - first-code rows only (NULL on task rows): `commits`, `additions`, `deletions`, `files`, `test_files`,
    `file_types` (distinct extensions), `directories` (distinct top-level folders, the root counts as one),
    `size_complete` (false when a present commit has no row in `pr_commit_details`).
  Earlier PRs are those of the same repository created strictly before the PR's own `created_at`, from all
  of `pull_request` (force-pushed PRs included: they existed). Size comes only from the commits present at
  the moment, never from the base table's snapshot size.

### Counts (measured at the pin, 2026-12-07)

316,049 base-table PRs; 305,605 (96.7%) have a first-code moment, and it differs from `created_at` for
100,342 (31.7%).

| Agent | PRs | `created_at` | `ready_for_review` | `code_after_open` | `code_after_ready_for_review` | `no_code` | `no_upper_bound` |
|---|---:|---:|---:|---:|---:|---:|---:|
| Claude_Code | 138,094 | 129,989 | 6,440 | 253 | 11 | 1,393 | 8 |
| Copilot | 93,106 | 1,530 | 57,843 | 22,974 | 1,983 | 8,594 | 182 |
| OpenAI_Codex | 58,940 | 56,583 | 2,235 | 45 | 1 | 74 | 2 |
| Cursor | 11,872 | 6,464 | 5,257 | 9 | 2 | 138 | 2 |
| Devin | 10,699 | 9,352 | 1,319 | 4 | 0 | 24 | 0 |
| Google_Jules | 3,338 | 1,345 | 1,962 | 3 | 1 | 27 | 0 |
| **All** | **316,049** | **205,263** | **75,056** | **23,288** | **1,998** | **10,250** | **194** |

- `ready_for_review`: opened as a draft (a `ready_for_review` with no `convert_to_draft` before it) with
  code before it was marked ready. `code_after_ready_for_review`: a draft marked ready before any code; the
  moment is when the code arrives. `code_after_open`: code pushed after open (Copilot "Initial plan").
- `no_code` (excluded): 1,186 PRs have no `pr_commit_details` rows, 9,064 have rows but no changed lines.
  `no_upper_bound` (excluded): no dated timeline event after the first commit with code.

**Feature rows:** 316,049 task rows and 305,605 first-code rows. At the first-code moment the size is
smaller than the snapshot size for 39.2% of PRs (Claude_Code 48.9%, Devin 55.1%, Copilot 31.2%), and never
larger; median additions 69 against 112 in the snapshot. Part of that gap is the conservative cut below
(commits of unknown time at open), not growth after open. 553 first-code rows (0.2%) have a present commit
with no `pr_commit_details` row (`size_complete` false).

### Caveats

- **Title and body are the v5 snapshot**, not the text at open (the `aidev` skill, gotcha 17): 97,063
  base-table PRs (30.7%) were renamed after open: Copilot 83,373 of 93,106, Claude_Code 7,685,
  OpenAI_Codex 3,073, Cursor 1,842, Devin 984, Google_Jules 106. Report text features with and without
  title and body. A "renamed" flag is not a feature: the rename happens after open.
- **Linked issues** count an issue only if it was created strictly before the moment. Links themselves are
  undated (timeline links may be made after open), so this bounds the issue, not the link. PRs with a link
  to an issue created before open: 43,157 through the body, 14,844 through the timeline (51,701 PRs in
  all); 7,932 PRs link only issues created at or after open, which do not count.
- **Author:** `followers` is a snapshot value (all_user has no history). The author's account is unknown
  for every Copilot PR (the `Copilot` account is not in `all_user`) and for 176 other task rows, so
  `author_account_age_days` and `author_followers` are NULL there; within-agent results are unaffected.
- **Commits of unknown time at open:** for a `created_at` PR, only commits placed before a dated event at
  or before open count, plus the first commit with code. Commits that come before the first dated event
  after open may have been pushed before or after open, so they are left out: 45,319 of the 205,263
  `created_at` PRs have such commits, and their first-code size is a lower bound. Models that need the full
  size at open should treat these PRs apart.
- **Merges from main** count as code and as size (`commit_stats` cannot separate them, aidev gotcha 12): a
  merge-from-main commit is present at the moment for 6,903 first-code rows.
- **Drafts never marked ready** have no `ready_for_review` event, so they fall under `code_after_open` or
  `created_at`: their moment is when the code arrived, not when they were ready.
- **`author_earlier_prs_in_repo`** counts PRs by the PR's `user`: for Copilot that is the Copilot account,
  and for Devin and Jules their bot accounts, so it counts the agent's earlier PRs there, not the human's.
- **Copilot rewrites its body while it works** (progress checklists with `- [x]`), so `has_checklist` and
  `mentions_tests` lean on the snapshot most for Copilot.
- **Correction rate:** NULL until `core.corpus` exists; pass its corrections to `build()`. A correction
  counts only if it happened before the moment, on a PR created before the PR's own. It is 0 when no
  earlier PR was corrected and NULL when the repository has no earlier PR. Earlier PRs include force-pushed
  ones, so pass corrections for all of `pull_request`.

## Claude model

Which Claude model wrote each Claude Code PR (`core.claude_model`, `data/interim/claude_model.parquet`),
read once from the `Co-Authored-By:` trailers in `pr_commits.message`. No part parses trailers itself.

```bash
uv run python -m core.claude_model   # after core.moments (about 2 s)
```

- **Rows:** one per Claude Code base-table PR. Two views:
  - all commits: `claude_model`, `n_commits_with_trailer`, `mixed`, for descriptive scorecards;
  - commits present at the first-code moment (`core.moments`, `position <= code_position`):
    `claude_model_at_first_code`, `n_commits_with_trailer_at_first_code`, `mixed_at_first_code`, for use
    as a feature. NULL for PRs with no first-code moment.
- **Variant:** a trailer line that mentions Claude or Anthropic, after the colon, lowercased, runs of
  whitespace collapsed. `normalise()` maps it with the rules in `core/src/core/claude_model.py`:
  - a family (opus, sonnet, haiku, fable) and a version in either order give `<family>-<version>`, e.g.
    `opus-4.6`. Notes such as "1M context" or "thinking" are dropped.
  - Claude with no model named (`Claude <noreply@anthropic.com>`, `claude[bot]`, a renamed persona at
    Claude's no-reply address) gives `unspecified`. So does a family with no version (`claude sonnet`,
    `claude opus`: 17 commits).
  - Claude Code running another vendor's model (`Claude (glm-4.7)`, `kimi k2.5`) gives `non_claude`.
  - Not Claude: people whose name only starts with "claude", people at Anthropic with their own address,
    and claude-flow helper agents. These do not count as trailers.
- **PR value:**
  - `claude_model` is the named model on the most commits; a tie goes to the later commit.
  - It is `unspecified` when the trailers name no model, and NULL when there is no Claude trailer.
  - `mixed` means more than one named model (`unspecified` does not count). Mixed PRs are kept and
    flagged, never dropped.

### Counts (measured at the pin, 2026-12-07)

138,094 Claude Code PRs:
- 123,208 (89.2%) have a Claude trailer, and
  95,645 (69.3%) name a model.
- 3,477 are mixed.
- At the first-code moment: 115,774 have a Claude trailer, 179 are
  mixed, and the model differs from the all-commits view for 9,122.

| Model | PRs (all commits) | of them mixed | PRs (at first code) |
|---|---:|---:|---:|
| `opus-4.6` | 59,086 | 1,725 | 55,743 |
| `unspecified` | 27,563 | 0 | 25,843 |
| `opus-4.5` | 23,334 | 821 | 21,622 |
| `sonnet-4.6` | 7,793 | 576 | 7,168 |
| `sonnet-4.5` | 4,238 | 205 | 4,004 |
| `haiku-4.5` | 879 | 65 | 1,182 |
| `sonnet-4` | 172 | 8 | 153 |
| `opus-4.7` | 62 | 46 | 11 |
| `opus-4.8` | 27 | 21 | 4 |
| `opus-4` | 25 | 4 | 20 |
| `non_claude` | 12 | 1 | 12 |
| `opus-4.1` | 10 | 2 | 8 |
| `fable-5` | 7 | 3 | 4 |

**PRs per month** (month of the PR's `created_at`, all-commits view; models with fewer than 100 PRs are
in *other*):

| Month | `opus-4.6` | `unspecified` | `opus-4.5` | `sonnet-4.6` | `sonnet-4.5` | `haiku-4.5` | `sonnet-4` | other |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2025-02 | 0 | 20 | 0 | 0 | 0 | 0 | 0 | 0 |
| 2025-03 | 0 | 198 | 0 | 0 | 0 | 0 | 0 | 0 |
| 2025-04 | 0 | 211 | 0 | 0 | 0 | 0 | 0 | 0 |
| 2025-05 | 0 | 378 | 1 | 0 | 0 | 0 | 0 | 0 |
| 2025-06 | 0 | 1,753 | 1 | 0 | 0 | 0 | 0 | 10 |
| 2025-07 | 1 | 3,024 | 0 | 0 | 0 | 0 | 0 | 7 |
| 2025-08 | 1 | 3,353 | 1 | 0 | 1 | 0 | 0 | 4 |
| 2025-09 | 1 | 2,959 | 2 | 0 | 2 | 0 | 0 | 1 |
| 2025-10 | 1 | 4,638 | 3 | 0 | 0 | 0 | 0 | 1 |
| 2025-11 | 2 | 4,865 | 12 | 2 | 2 | 0 | 0 | 2 |
| 2025-12 | 8 | 2,853 | 4,919 | 0 | 894 | 100 | 12 | 5 |
| 2026-01 | 47 | 1,423 | 13,757 | 4 | 1,582 | 361 | 17 | 13 |
| 2026-02 | 19,835 | 1,188 | 4,177 | 1,863 | 1,451 | 223 | 10 | 35 |
| 2026-03 | 39,190 | 700 | 461 | 5,924 | 306 | 195 | 133 | 65 |

### Caveats

- **Trailers are free text,** written by each user's Claude Code version and settings.
  - Before 2025-12 almost every trailer is the generic `Claude <noreply@anthropic.com>`: Claude Code began
    naming the model then. So `unspecified` mostly means an earlier PR, not an unknown model. Compare
    models only from 2025-12 on.
  - 24 PRs created before 2025-12, most merged within days, name models that appear only later
    (`opus-4.7`, `opus-4.8`, `fable-5`). 16 of them still do in the first-code view. So their commits as
    AIDev holds them were written later than their place in the PR: the branch was likely rewritten with
    no force-push event, so the v5 commit list is the later one (aidev gotcha 2). They are kept as written.
    Such PRs can only be found when the model is newer than the PR. The same issue affects
    `core.commits` and `core.moments` beyond this table.
- **Two models in one commit:** 906 commits in 177 PRs name two different models in one message. They
  make the PR `mixed`.
- **Which view to use:** use the first-code view for features. A model can change after the first-code
  moment, e.g. Haiku on early commits and Opus later: `haiku-4.5` leads more PRs at first code than over
  all commits.
- **Other agents:** trailers on other agents' PRs (humans using Claude alongside them) are not read. This
  table covers Claude Code PRs only.

<details>
<summary>Every trailer variant found in Claude Code PRs (202), with its model, commits and PRs</summary>

People's names and private addresses are masked with `…` (`public_variant()`). Variants that are the same
once masked are counted together (the *variants* column). PRs are summed over variants, so a PR with two
variants counts twice.

| Variant | Model | Variants | Commits | PRs |
|---|---|---:|---:|---:|
| claude opus 4.6 &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 135,335 | 41,199 |
| claude &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 89,191 | 28,315 |
| claude opus 4.5 &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 87,374 | 23,890 |
| claude opus 4.6 (1m context) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 62,294 | 19,846 |
| claude sonnet 4.6 &lt;noreply@anthropic.com&gt; | `sonnet-4.6` | 1 | 28,292 | 8,550 |
| claude sonnet 4.5 &lt;noreply@anthropic.com&gt; | `sonnet-4.5` | 1 | 13,024 | 4,692 |
| claude haiku 4.5 &lt;noreply@anthropic.com&gt; | `haiku-4.5` | 1 | 2,369 | 1,409 |
| claude sonnet 4.6 (1m context) &lt;noreply@anthropic.com&gt; | `sonnet-4.6` | 1 | 769 | 272 |
| claude opus 4.7 (1m context) &lt;noreply@anthropic.com&gt; | `opus-4.7` | 1 | 486 | 101 |
| claude sonnet 4.5 (1m context) &lt;noreply@anthropic.com&gt; | `sonnet-4.5` | 1 | 376 | 131 |
| claude sonnet 4 &lt;noreply@anthropic.com&gt; | `sonnet-4` | 1 | 316 | 182 |
| claude-flow &lt;…@…&gt; | `unspecified` | 1 | 242 | 17 |
| claude opus 4.8 (1m context) &lt;noreply@anthropic.com&gt; | `opus-4.8` | 1 | 194 | 32 |
| claude &lt;claude@anthropic.com&gt; | `unspecified` | 1 | 175 | 71 |
| claude | `unspecified` | 1 | 173 | 49 |
| codex sonnet 4.6 &lt;noreply@anthropic.com&gt; | `sonnet-4.6` | 1 | 126 | 4 |
| claude code &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 117 | 50 |
| ai … agent &lt;noreply@anthropic.com&gt; | `unspecified` | 2 | 115 | 58 |
| claude opus 4.7 &lt;noreply@anthropic.com&gt; | `opus-4.7` | 1 | 110 | 35 |
| claude[bot] &lt;41898282+claude[bot]@users.noreply.github.com&gt; | `unspecified` | 1 | 90 | 37 |
| claude fable 5 &lt;noreply@anthropic.com&gt; | `fable-5` | 1 | 71 | 23 |
| claude opus 4.8 &lt;noreply@anthropic.com&gt; | `opus-4.8` | 1 | 71 | 21 |
| claude[bot] &lt;209825114+claude[bot]@users.noreply.github.com&gt; | `unspecified` | 1 | 71 | 43 |
| claude code | `unspecified` | 1 | 69 | 30 |
| … (claude opus 4.6) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 2 | 66 | 6 |
| … &lt;noreply@anthropic.com&gt; | `unspecified` | 17 | 58 | 27 |
| claude opus 4 &lt;noreply@anthropic.com&gt; | `opus-4` | 1 | 54 | 28 |
| claude &lt;noreply@anthropic.com) | `unspecified` | 1 | 51 | 21 |
| claude &lt;no-reply@anthropic.com&gt; | `unspecified` | 1 | 47 | 31 |
| claude (claude-opus-4-5-alan) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 41 | 4 |
| claude &lt;noreply@anthropic.com&gt; via … &lt;…@…&gt; | `unspecified` | 1 | 41 | 26 |
| claude code 2.1.63 / claude opus 4.6 &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 41 | 10 |
| claude (…) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 2 | 39 | 4 |
| claude-flow &lt;noreply@…&gt; | `unspecified` | 1 | 36 | 10 |
| claude opus 4.6 | `opus-4.6` | 1 | 32 | 16 |
| claude opus 4.1 &lt;noreply@anthropic.com&gt; | `opus-4.1` | 1 | 31 | 12 |
| claude (claude-opus-4-5) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 21 | 17 |
| claude (claude-opus-4-6) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 17 | 14 |
| claude bot &lt;…@…&gt; | `unspecified` | 1 | 17 | 4 |
| mastra code (anthropic/claude-opus-4-6) &lt;noreply@…&gt; | `opus-4.6` | 1 | 17 | 5 |
| claude (glm-4.7) &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 16 | 4 |
| claude &lt;…&gt; | `unspecified` | 1 | 16 | 11 |
| claude (claude-4.6-opus) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 14 | 3 |
| claude (gemini-claude-opus-4-5-thinking) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 12 | 5 |
| … (claude opus 4.6, 1m context) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 12 | 4 |
| aider (claude-sonnet-4-5) &lt;…@…&gt; | `sonnet-4.5` | 1 | 11 | 1 |
| claude &lt;claude@users.noreply.github.com&gt; | `unspecified` | 1 | 11 | 5 |
| claude (claude-opus-4-5-thinking) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 10 | 1 |
| claude &lt;…@…&gt; | `unspecified` | 4 | 10 | 7 |
| claude (claude-sonnet-4-5) &lt;noreply@anthropic.com&gt; | `sonnet-4.5` | 1 | 9 | 5 |
| claude code 2.1.81 / claude opus 4.6 &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 8 | 3 |
| claude code &lt;claude-code@anthropic.com&gt; | `unspecified` | 1 | 8 | 8 |
| claude opus 4.6 […🐾] | `opus-4.6` | 1 | 8 | 6 |
| claude (claude-sonnet) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 7 | 6 |
| claude code &lt;claude@anthropic.com&gt; | `unspecified` | 1 | 7 | 4 |
| claude code opus 4.6 &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 7 | 7 |
| claude opus 5 (1m context) &lt;noreply@anthropic.com&gt; | `opus-5` | 1 | 7 | 2 |
| claude sonnet 4.6 | `sonnet-4.6` | 1 | 7 | 5 |
| claude sonnet &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 7 | 5 |
| assistant &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 6 | 3 |
| claude (…) &lt;noreply@anthropic.com&gt; | `sonnet-4` | 1 | 6 | 3 |
| claude (…) &lt;noreply@anthropic.com&gt; | `unspecified` | 4 | 6 | 6 |
| claude &lt;claude@…&gt; | `unspecified` | 1 | 5 | 2 |
| claude noreply@anthropic.com | `unspecified` | 1 | 5 | 5 |
| claude opus 4.6 (1m context) | `opus-4.6` | 1 | 5 | 3 |
| claude opus 4.6 🐾 | `opus-4.6` | 1 | 5 | 3 |
| claude sonnet 4.5 &lt;noreply@anthropic.com) | `sonnet-4.5` | 1 | 5 | 3 |
| … claude code &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 5 | 3 |
| … with claude code | `unspecified` | 1 | 5 | 1 |
| claude (opus 4.6) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 4 | 1 |
| claude (…) &lt;claude@…&gt; | `unspecified` | 1 | 4 | 4 |
| claude &lt;…@anthropic.com&gt; | `unspecified` | 1 | 4 | 2 |
| claude code (…, …) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 4 | 1 |
| claude code 2.1.161 / claude opus 4.7 &lt;noreply@anthropic.com&gt; | `opus-4.7` | 1 | 4 | 1 |
| claude code &lt;…@…&gt; | `unspecified` | 1 | 4 | 2 |
| claude opus 4.5 (claude-opus-4-5-20251101) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 4 | 2 |
| claude opus 4.6 &lt;noreply@anthropic.com&gt; […] | `opus-4.6` | 1 | 4 | 1 |
| claude sonnet 4.5 | `sonnet-4.5` | 1 | 4 | 4 |
| claude (claude opus 4.5) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 3 | 1 |
| claude (claude-fudge-eap-cc) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 3 | 1 |
| claude (mimo-v2-flash) &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 3 | 2 |
| claude ai … &lt;…@…&gt; | `unspecified` | 1 | 3 | 3 |
| claude code (claude-opus-4-6) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 3 | 3 |
| claude opus 4.5… | `opus-4.5` | 1 | 3 | 3 |
| claude sonnet 4.6 running under … &lt;noreply@anthropic.com&gt; | `sonnet-4.6` | 1 | 3 | 2 |
| claude sonnet 5 &lt;noreply@anthropic.com&gt; | `sonnet-5` | 1 | 3 | 3 |
| ai assistant &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 2 | 2 |
| claude (kimi-k2.5) &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 2 | 2 |
| claude (… bot) &lt;…@users.noreply.github.com&gt; | `unspecified` | 1 | 2 | 1 |
| claude code noreply@anthropic.com | `unspecified` | 1 | 2 | 2 |
| claude gpt-5.3 […🐾] | `non_claude` | 1 | 2 | 2 |
| claude haiku &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 2 | 2 |
| claude latest model &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 2 | 1 |
| claude opus 4.6 (1m context, extended thinking) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 2 | 1 |
| claude opus 4.6 (claude …) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 2 | 1 |
| claude opus 4.6 (…) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 2 | 1 |
| claude opus 4.6 &lt;[…]&gt; | `opus-4.6` | 1 | 2 | 1 |
| claude opus 4.6 &lt;noreply@example.com&gt; | `opus-4.6` | 1 | 2 | 1 |
| claude sonnet 4.6 &lt;…@…&gt; | `sonnet-4.6` | 1 | 2 | 1 |
| claude worker &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 2 | 2 |
| claude … &lt;…@…&gt; | `unspecified` | 1 | 2 | 2 |
| codex &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 2 | 1 |
| gemini &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 2 | 1 |
| ·claude·opus·4.6·(1m·context)·&lt;noreply@anthropic.com&gt;␊ | `opus-4.6` | 1 | 2 | 2 |
| … (…) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 2 | 2 |
| claude &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude (anthropic ai assistant) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude (anthropic ai) | `unspecified` | 1 | 1 | 1 |
| claude (anthropic) | `unspecified` | 1 | 1 | 1 |
| claude (anthropic/claude-opus-4-5) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 1 | 1 |
| claude (claude-haiku-4-5) &lt;noreply@anthropic.com&gt; | `haiku-4.5` | 1 | 1 | 1 |
| claude (claude-opus-4.5) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 1 | 1 |
| claude (claude-sonnet-4-6) &lt;noreply@anthropic.com&gt; | `sonnet-4.6` | 1 | 1 | 1 |
| claude (claude-sonnet-4.5) &lt;noreply@anthropic.com&gt; | `sonnet-4.5` | 1 | 1 | 1 |
| claude (glm-5) &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 1 | 1 |
| claude (kimi-k2.5) | `non_claude` | 1 | 1 | 1 |
| claude (minimax-m2.1) &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 1 | 1 |
| claude (via … ai assistant) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude (… v3.0) &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude (…) &lt;noreply@anthropic.com&gt; | `sonnet-4.5` | 1 | 1 | 1 |
| claude 4.6 (opus) | `opus-4.6` | 1 | 1 | 1 |
| claude &lt;81847+claude@users.noreply.github.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude &lt;claude-opus-4-5-20251101@anthropic.com&gt; | `opus-4.5` | 1 | 1 | 1 |
| claude &lt;noreply@anthropic.com&gt; […] | `unspecified` | 1 | 1 | 1 |
| claude &lt;noreply@anthropic.com&gt; … &lt;…@users.noreply.github.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude &lt;noreply@anthropic.com&gt;" | `unspecified` | 1 | 1 | 1 |
| claude &lt;noreply@anthropic.com&gt;") | `unspecified` | 1 | 1 | 1 |
| claude &lt;noreply@anthropic.com&gt;# …. … | `unspecified` | 1 | 1 | 1 |
| claude autonomous agent &lt;claude-code@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| claude claude-opus-4-5-20251101 | `opus-4.5` | 1 | 1 | 1 |
| claude claude-opus-4-6 20250627 &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 1 | 1 |
| claude code &lt;noreply@…&gt; | `unspecified` | 1 | 1 | 1 |
| claude code &lt;…&gt; | `unspecified` | 1 | 1 | 1 |
| claude code assistant | `unspecified` | 1 | 1 | 1 |
| claude opus | `unspecified` | 1 | 1 | 1 |
| claude opus 4 (1m context) &lt;noreply@anthropic.com&gt; | `opus-4` | 1 | 1 | 1 |
| claude opus 4.5 (1m context) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 1 | 1 |
| claude opus 4.5 (thinking) &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 1 | 1 |
| claude opus 4.5 (via claude code) | `opus-4.5` | 1 | 1 | 1 |
| claude opus 4.5 &lt;noreply@anthropic.com | `opus-4.5` | 1 | 1 | 1 |
| claude opus 4.6 &lt;noreply@anthropic.com&gt;" | `opus-4.6` | 1 | 1 | 1 |
| claude opus 4.6 noreply@anthropic.com | `opus-4.6` | 1 | 1 | 1 |
| claude sonnet 4.5 &lt;noreply@…&gt; | `sonnet-4.5` | 1 | 1 | 1 |
| claude … 4.6 &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 1 | 1 |
| claude-opus-4-6 | `opus-4.6` | 1 | 1 | 1 |
| claude-opus-4-6 (…) &lt;noreply@anthropic.com&gt; | `opus-4.6` | 1 | 1 | 1 |
| claude-sonnet-4-6 &lt;noreply@anthropic.com&gt; | `sonnet-4.6` | 1 | 1 | 1 |
| cursor (claude-4) | `unspecified` | 1 | 1 | 1 |
| kimi … &lt;noreply@anthropic.com&gt; | `non_claude` | 1 | 1 | 1 |
| ·claude·sonnet·4.6·&lt;noreply@anthropic.com&gt;␊ | `sonnet-4.6` | 1 | 1 | 1 |
| … & claude opus 4.5 &lt;noreply@anthropic.com&gt; | `opus-4.5` | 1 | 1 | 1 |
| …, … &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| …, …, … &lt;noreply@anthropic.com&gt; | `unspecified` | 1 | 1 | 1 |
| …@… | `unspecified` | 1 | 1 | 1 |
| *not Claude: people and claude-flow helper agents* | none | 23 | 47 | 39 |

</details>

## Instruction-file changes

Every change to an agent instruction file inside an AIDev PR (`core.instruction_files`,
`data/interim/instruction_changes.parquet`). It feeds the rules learner's second evaluation (PRF-99) and
shows which rules a repository already states.

```bash
uv run python -m core.instruction_files   # reads the full pr_commit_details (about 30 s)
```

- **Files:** `INSTRUCTION_FILES`, one named list:
  - `AGENTS.md`, `CLAUDE.md` and `GEMINI.md` in any folder;
  - `.claude/rules/**`, `.claude/agents/**`, `.claude/skills/**`;
  - `.github/copilot-instructions.md`, `.github/instructions/**`;
  - `.cursorrules`, `.cursor/rules/**`, `.windsurfrules`.

  Names match case-sensitively, as the tools read them. 790 PRs change a file spelled
  otherwise (`agents.md`, `Claude.md`); 427 of them have no kept row at all.
  Some of these are documentation, such as `docs/agents.md`, not instruction files. Other kinds' spellings
  (`.Cursorrules`) are not counted.
- **Source:** the full `pr_commit_details` (not the reviewed-PR cut), filtered on `filename` only, so every
  PR is covered. The cutoff applies through `pull_request`.
- **Rows:** one per file per commit, as in AIDev:
  - `pr_id`, `repo_id`, `sha`, `filename`, `status`, and `kind` (the file kind);
  - `added_lines` and `removed_lines`: the patch's `+` and `-` lines without the marker, one per line;
  - `patch_missing`, `merge_from_main`, `instruction_text`;
  - `pr_created_at`, `merged_at`.

  464 rows repeat a (`pr_id`, `sha`, `filename`) key. AIDev has these duplicates (12,431 in
  the whole table), and they are kept as they are.
- **Missing patches** (aidev gotcha 3): 9,342 rows in 801 PRs, kept with empty text and
  `patch_missing` true. They are:
  - 1,679 renames;
  - 1,458 removed files;
  - 6,205 added or modified files. 4,432 of these are `.claude/skills/**` files, in 522 very large
    commits.
- **Merge-from-main commits:** 36,060 rows (`merge_from_main`, the rule of
  `core.commits`, aidev gotcha 12) come from commits that merge the base branch in. Their diff is the base
  branch's change, not the PR's. Only 13,249 of the 18,087 merged PRs
  (3,405 repositories) have a row of their own.
- **Not instruction text:** 13,630 rows (`instruction_text` false) are code or data
  files inside the folders, mostly `.ts`, `.py`, `.json`, `.sh` and `.yaml` under `.claude/skills/**`.
- **`added_rules(repo_id, after, before)`:** the rules a repository's **merged** PRs added and kept, for PRs
  merged in [`after`, `before`). Only the PR's own instruction text counts: merge-from-main rows, code and
  data files, and missing patches are skipped.
  - **Items:** list, quote and checkbox markers are stripped. Headings, YAML front matter and lines with no
    word are skipped. Lines over 200 characters are split at sentence ends.
  - **Netting:** commits have no order. So within a PR and file, an item that is both added and removed is
    dropped: a rule added then deleted cancels out, and so does a moved line. An item that a later PR in
    the window removes from the same file is dropped too.
  - **Window end:** `before` is capped at the end of the data (2026-03-31). 222 PRs
    were merged after it, and later merges are only partly in v5.

### Counts (measured at the pin, 2026-12-07)

113,224 rows in 26,075 PRs and 5,062 repositories. 18,087 of the PRs were
merged, in 3,715 repositories. 18,671 PRs have a row that is not
from a merge-from-main commit. By status: modified 60,021, added 40,843, removed 9,726, renamed 2,634.

**Against the feasibility count** (3,121 PRs in 830 repositories): no v5 scope reproduces it, and it is far
smaller than the full count. It lies between the PRs created up to 2025-07 (2,310 PRs, 704 repositories) and
up to 2025-08 (3,693 PRs, 1,223 repositories). So it was most likely taken on an earlier, shorter AIDev
release. v5 runs to 2026-03, and most PRs come later: only 9,348 were created up to 2025-12. Other scopes,
for reference:
- the reviewed-PR cut (`core.commit_details`): 4,381 PRs in 1,259 repositories, 3,265 of them merged;
- that cut without force-pushed PRs: 3,772 PRs in 1,120 repositories;
- root-level files only (full table): 20,041 PRs.

*Merged, own changes* counts merged PRs with at least one row of the kind, agent or month that is not from a
merge-from-main commit.

**Per file kind**

| Kind | Rows | PRs | Repositories | Merged PRs | Merged, own changes |
|---|---:|---:|---:|---:|---:|
| `claude_md` | 27,300 | 12,842 | 2,903 | 8,690 | 6,663 |
| `agents_md` | 16,968 | 8,112 | 1,865 | 5,316 | 3,592 |
| `copilot_instructions` | 6,200 | 4,128 | 1,314 | 2,905 | 1,721 |
| `claude_skills` | 43,716 | 3,855 | 684 | 2,534 | 1,795 |
| `github_instructions` | 3,629 | 1,101 | 160 | 767 | 445 |
| `claude_agents` | 10,653 | 1,070 | 274 | 697 | 521 |
| `cursor_rules` | 2,571 | 781 | 237 | 522 | 291 |
| `claude_rules` | 1,654 | 430 | 109 | 311 | 223 |
| `gemini_md` | 277 | 207 | 109 | 127 | 91 |
| `cursorrules` | 230 | 187 | 93 | 128 | 86 |
| `windsurfrules` | 26 | 25 | 13 | 12 | 9 |

**Per agent**

| Agent | Rows | PRs | Repositories | Merged PRs | Merged, own changes |
|---|---:|---:|---:|---:|---:|
| `Claude_Code` | 89,596 | 16,881 | 3,265 | 11,580 | 9,047 |
| `Copilot` | 12,678 | 5,653 | 1,516 | 4,089 | 2,481 |
| `OpenAI_Codex` | 7,838 | 2,451 | 695 | 1,698 | 1,266 |
| `Cursor` | 2,052 | 755 | 265 | 489 | 349 |
| `Devin` | 961 | 282 | 35 | 191 | 78 |
| `Google_Jules` | 99 | 53 | 24 | 40 | 28 |

**Per month (month of `pr_created_at`)**

| Month | Rows | PRs | Repositories | Merged PRs | Merged, own changes |
|---|---:|---:|---:|---:|---:|
| 2025-01 | 3 | 2 | 1 | 2 | 2 |
| 2025-02 | 34 | 19 | 15 | 13 | 11 |
| 2025-03 | 52 | 31 | 22 | 19 | 14 |
| 2025-04 | 80 | 40 | 19 | 27 | 21 |
| 2025-05 | 1,065 | 422 | 138 | 322 | 253 |
| 2025-06 | 1,718 | 809 | 290 | 648 | 520 |
| 2025-07 | 2,484 | 987 | 384 | 742 | 562 |
| 2025-08 | 3,448 | 1,383 | 666 | 969 | 732 |
| 2025-09 | 2,981 | 1,147 | 548 | 832 | 578 |
| 2025-10 | 7,053 | 1,545 | 561 | 1,145 | 797 |
| 2025-11 | 6,920 | 1,343 | 514 | 978 | 664 |
| 2025-12 | 5,291 | 1,620 | 609 | 1,137 | 811 |
| 2026-01 | 15,744 | 3,406 | 1,033 | 2,426 | 1,784 |
| 2026-02 | 26,649 | 5,709 | 1,586 | 3,932 | 2,900 |
| 2026-03 | 39,702 | 7,612 | 1,958 | 4,895 | 3,600 |

### Caveats

- **The files as they stood are not here.** Rows are changes made inside agent PRs only: human commits
  outside agent PRs, and the file contents at a cutoff, are not in AIDev (aidev gotcha 4). The current
  files come from the GitHub API (`core.github_files`).
- **Claude Code dominates.** 16,881 of the PRs are Claude Code's, and `.claude/skills/**` alone has 43,716
  rows. Report Claude Code and other agents separately.
- **Order within a PR:** rows have no commit time (aidev gotcha 1). `added_rules` nets the changes within a
  PR and orders PRs by merge time. Use `core.commits` when commit order matters.
- **Lines are diff lines.** A rule reworded, or moved to another file, in the window shows as new.
  Removals are netted only within the same file.

## Mined GitHub files

The instruction files, CI workflows and root build files of the evaluation repositories, as they stood
at three dates (`core.github_files`, `data/mined/github_files/`). They feed the rules learner's "the
repository's own instruction file at T" baseline and the kit's "commands from CI" checks. AIDev has no
file contents, so this is the one core step that calls the GitHub API.

```bash
uv run python -m core.github_files --limit 100   # dry run on the first 100 repositories
uv run python -m core.github_files               # the rest; resumable, needs GITHUB_TOKENS in .env
```

- **Repositories:** the 970 with at least 20 human inline review comments (`core.accounts`), fixed once in
  `repositories.parquet` (median 43 comments, 20 to 3,704). This stands in for the rules learner's
  evaluation sample until the corpus (PRF-34) gives the exact list. It counts inline replies as well as
  top-level comments, unlike the corpus `inline` source.
- **Snapshots:** the last default-branch commit until 2026-02-25 (`before_validation`), 2026-03-14
  (`before_test`) and 2026-03-31 (`cutoff`). A model with cutoff T reads the latest snapshot before T,
  never a later one.
- **Files:** instruction files (`core.instruction_files.INSTRUCTION_FILES`), `.github/workflows/*.yml` and
  `package.json`, `pyproject.toml`, `Makefile`, `tox.ini` and `.pre-commit-config.yaml` at the root. They
  are saved raw under `<owner>__<name>/<snapshot>/<path>`. `index.parquet` has one row per repository,
  snapshot and file (`group`, `kind`, `size`, `link_to`, `skipped`, `local_path`); `manifest.json` per
  repository; counts in `github_files_steps.json`.

### Counts (full run, December 2026)

970 repositories: 956 fetched, 8 not found (deleted or private, HTTP 404), and 6 with no commit on the
default branch before the cutoff (for example `dotnet/razor`, whose current history starts later).

| Snapshot | With a commit | Instruction file | Workflow | Build file | Files | Links followed |
|---|---|---|---|---|---|---|
| `before_validation` (until 2026-02-25) | 953 | 681 | 921 | 617 | 15,825 | 158 |
| `before_test` (until 2026-03-14) | 956 | 710 | 929 | 624 | 16,738 | 184 |
| `cutoff` (until 2026-03-31) | 956 | 728 | 929 | 627 | 17,124 | 208 |

Repositories per instruction file kind, at `before_test` and `cutoff`: `agents_md` 382 and 409,
`copilot_instructions` 357 and 365, `claude_md` 296 and 322, `claude_skills` 95 and 104,
`github_instructions` 85 and 89, `cursor_rules` 72 and 70, `claude_agents` 37 and 37, `cursorrules` 23 and
22, `gemini_md` 16 and 15, `claude_rules` 14 and 18, `windsurfrules` 1 and 1. Build files at `cutoff`:
`package.json` 347, `Makefile` 199, `.pre-commit-config.yaml` 156, `pyproject.toml` 149, `tox.ini` 13.

Cost: 5,829 API calls and 28,507 file downloads in about 11 hours, with no rate-limit wait (one token).
The 100-repository dry run took 616 API calls and 4,669 downloads. Each unchanged file is downloaded once
per repository. 22 repositories failed with network errors on the first pass and were fetched on a re-run.

### Caveats

- **Commit choice:** a snapshot is the latest default-branch commit by committer date. In a repository
  that merges with merge commits, this can be the tip of a branch merged only after the snapshot date.
  `commit_after_until` (0 at every snapshot) checks the date, not the merge.
- **Truncated trees:** 20 repositories have more files than one recursive tree call returns. Their root
  files and `.github/`, `.claude/` and `.cursor/` are read in full; nested instruction files elsewhere can
  still be missing (`tree_truncated`).
- **Links and imports:** symbolic links (often `CLAUDE.md` to `AGENTS.md`) are saved with the content of
  the file they point to (`link_to`); 4 to 6 per snapshot point outside the repository or to a missing
  file (`broken_link`). A file that only says `@AGENTS.md` imports another file: follow it when reading.
- **Renamed repositories:** files are downloaded under the current name (`current_name` in the manifest).
- **Root build files only:** monorepos keep more build files in sub-folders. The workflows (median 12 per
  repository in the dry run) carry most commands.
- **Sample:** these are large, active repositories; 75% have an instruction file at the cutoff, far more
  than AIDev-pop as a whole.
