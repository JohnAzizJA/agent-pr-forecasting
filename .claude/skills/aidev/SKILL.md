---
name: aidev
description: AIDev dataset tables, key columns and gotchas (no commit timestamps, the 2026-03-31 cutoff, missing patches, bot authors). Use when writing or reviewing any query or code that reads AIDev.
---

# AIDev: tables and gotchas

Source: Hugging Face `hao-li/AIDev`, v5, pinned to commit `b8dc67df93e7c11f6f20c84129db7232eb1ec253` (the `v5` tag; `AIDEV_REVISION`).
The repo's `main` branch moves with new releases, so always use the pin. Read it only through
`core.aidev.connect()`: DuckDB views over the local files in `AIDEV_BASE` (`data/raw/aidev`), with the
cutoff applied, timestamps parsed and only the columns below.
Column names below come from the dataset's schema page. Run `DESCRIBE` on a table before relying on a
column you have not used yet.

## Two levels
- **Full scope (961k repos):** `all_pull_request`, `all_repository`, `all_user`. PR metadata only.
- **AIDev-pop (25.4k repos, 100+ stars):** everything below. This is what we use.

## Tables we use
| Table | Rows | Key columns |
|---|---|---|
| `pull_request` | 361k | `id`, `number`, `repo_id`, `agent`, `user`, `title`, `body`, `state`, `created_at`, `closed_at`, `merged_at` |
| `pr_reviews` | 542k | `id`, `pr_id`, `user`, `user_type`, `state`, `submitted_at`, `body` |
| `pr_review_comments` | 291k | `id`, `pull_request_review_id`, `user`, `user_type`, `path`, `diff_hunk`, `position`, `original_position`, `commit_id`, `original_commit_id`, `body`, `created_at`, `in_reply_to_id`, `pull_request_url` |
| `pr_comments` | 676k | `id`, `pr_id`, `user`, `user_type`, `created_at`, `body` |
| `pr_commits` | 1.72M | `sha`, `pr_id`, `author`, `committer`, `message` |
| `pr_commit_details` | 12.1M | `sha`, `pr_id`, `filename`, `status`, `additions`, `deletions`, `changes`, `commit_stats_additions`, `commit_stats_deletions`, `patch` (one row per file per commit; `commit_stats_*` are the commit totals) |
| `pr_timeline` | 6.52M | `pr_id`, `event`, `commit_id`, `created_at`, `actor`, `message` |
| `issue`, `related_issue` | 72.7k, 100k | linked issues and which PR links to which (task-moment features use the linked issue) |
| `repository` | 25.4k | language, stars, forks |
| `all_user` | 400k | followers, account age (author features) |

`dataset/README.md` gives the `hf download` command for these tables plus `all_repository`, whole and
unfiltered. `all_pull_request` is not downloaded. `pr_task_type` is not used: it was dropped after v3 and
covers only a small, outdated share of PRs; take task kind from the PR title and the linked issue.

## Gotchas
1. **No commit times anywhere.** `pr_commits` and `pr_commit_details` have no date column, and the
   `committed` and `reviewed` timeline events have no `created_at` (all 1.72M and 379k rows); every other
   timeline event is dated and in time order. Never order commits yourself: use `core.commits` (one row
   per commit with `position`, `time_after`/`time_before` bounds from the dated events around it,
   `merge_from_main`) and its `commit_states()` / `commit_state` macro for "after this review or
   comment". Timeline order and `pr_commits` row order are identical where both are complete. Rates and
   caveats: `core/README.md`.
2. **Cutoff.** v5 re-fetched comments, reviews, commits and timelines as a later snapshot. Keep only
   records with `created_at` on or before 2026-03-31. `core.aidev` does this; rows with no time (the
   `committed` and `reviewed` timeline events) are kept, and tables with no time column are cut through
   their PR. `closed_at` and `merged_at` can fall after the cutoff. An undated `reviewed` or `committed`
   event of an early PR may still come from after the cutoff; take review times from
   `pr_reviews.submitted_at`, which is cut.
3. **Missing patches.** `patch` is empty for very large files and where licensing forbids it. Handle
   nulls explicitly and count what is dropped.
4. **Agent PRs only.** Human-written PRs and human commits outside agent PRs are not in the data.
5. **Account groups.** Copilot, Devin and Jules PRs are authored by bot accounts, and `user_type` alone
   does not separate humans, AI reviewers, other bots and agents. Always group accounts with
   `core.accounts` (`account_group()` in Python, or `register(con)` and the `account_group(account,
   pr_author, pr_agent, reviewing)` macro in SQL); never filter on `user_type` or `[bot]` yourself.
6. **Dual-role accounts.** `Copilot`, `cursor[bot]`, `claude[bot]` and `devin-ai-integration[bot]` are
   the coding agent when replying in their own PR and an AI reviewer otherwise, so the group needs the
   PR author (`pull_request.user`), the PR agent (`pull_request.agent`) and whether the row is a review.
   Most Cursor and all Codex PRs are opened by people, not by the agent's account. Pass `reviewing` true for
   `pr_reviews` rows and top-level inline comments (`in_reply_to_id IS NULL`), false for `pr_comments`
   and inline replies. Inline comments reach their PR through
   `pr_review_comments.pull_request_review_id = pr_reviews.id`. Decision and counts: `core/accounts.py`.
7. **Force-pushed PRs** break commit order and are excluded by default. Detect them with the
   `head_ref_force_pushed` timeline event. In v5 they are 12.5% of PRs (45,247), not the 3% of earlier
   releases, and 20% of Claude Code's, so excluding them shifts the agent mix. Read the event from the
   uncut timeline: 1,267 PRs were force-pushed after the cutoff, and their commits (undated, later
   snapshot) already show it. `core.base_table` flags them. The proposal's "about 3%" is out of date:
   quote the v5 number in reports and the thesis.
8. **No issue labels** in `issue`; bug labels need the GitHub API (mining only).
9. **Timeline columns.** The `pr_timeline` view keeps `pr_id`, `event`, `commit_id`, `created_at`,
   `actor`, `message` only, for all event types.
10. **Memory.** `core.aidev.connect()` sets no DuckDB memory limit, and the machines have about 8 GB of
   RAM. Query `pr_commit_details` (12.4 GB) only with a column list and a `pr_id` or `sha` filter, and
   select `patch` only when the task needs it. For patches of reviewed PRs, read the cut instead
   (`core.commit_details`, `data/interim/pr_commit_details.parquet`, 1.2 GB; see `dataset/README.md`).
11. **Start from the base table.** `core.base_table` (`uv run python -m core.base_table`) saves one row per
   PR with repository, agent, author, times, state, size and commit count; `register(con, path)` gives the
   view `base_prs` without force-pushed PRs. Join detail tables to it instead of rebuilding the PR set.
   Its size, commit count, state and close times are snapshot values: labels only, never PR-open features.
12. **Size and commit limits.** `pull_request` has no size columns. `pr_commit_details` has details for at
   most 30 commits per PR (6,101 PRs have more; 350k commits have no detail rows), a commit's file list
   stops at 300 files, and per-file `additions`/`deletions` are null on 102,648 commits, while
   `commit_stats_additions`/`commit_stats_deletions` are always set. `pr_commits` lists at most 250
   commits per PR and has 2,155 duplicate (pr_id, sha) rows. About 129k commits are merge commits
   ("Merge ..." messages) that can add base-branch lines to commit-level sums. Details in `core/README.md`.
13. **Sampling in DuckDB.** `USING SAMPLE` in a query with a `WHERE` samples before the filter and can
   return nothing. For a reproducible sample of filtered rows use `ORDER BY hash(<id> + SEED) LIMIT n`.
14. **Review comments have no `pr_id`.** Join `pr_review_comments.pull_request_review_id = pr_reviews.id`
   (all 291,248 rows join), then `pr_reviews.pr_id`. `pr_reviews` has no commit id either: the head a
   review saw is only in the undated `reviewed` event, which has no review id. `core.commits` links them
   by order (`review_heads`, 66.4% matched, reasons for the rest in `core/README.md`); reply-only reviews
   have no `reviewed` event. Placed by `submitted_at` alone, about half of reviews have an ambiguous
   commit; with the head where matched, a quarter.
15. **Comment lines come from the `diff_hunk` header.** Review comments have no file line columns:
   `position` and `original_position` count lines inside the diff. Take file lines from the
   `@@ -a,b +c,d @@` header of `diff_hunk`. Use `original_commit_id` (the head when the comment was
   written); `commit_id` moves to later commits as the PR is updated (implied head matches
   `original_commit_id` 78.3% of the time, `commit_id` 44.7%). Replies keep their thread's commit.
16. **Many PRs are empty at open.** 28.9% of base-table PRs (91,217) have no changed lines in their first
   commit, mostly Copilot (90,258 of its 93,106: an "Initial plan" commit, with the code pushed later),
   and 25.1% start as drafts. Code features use the first-code moment (`core.moments`), not `created_at`: the
   `ready_for_review` time for drafts with code before it (drafts marked ready before any code: when the
   code arrives); just before the `time_before` of the first commit with changed
   lines when code arrives after open; otherwise PR open. PRs with no upper bound or no code in
   `pr_commit_details` are excluded and counted. Definition: the `models` skill.
17. **Title and body are as of the v5 snapshot, not as of open.** 97,063 base-table PRs were renamed after
   open (83,373 of 93,106 Copilot PRs; per agent in `core/README.md`), and the `renamed` event's
   `message` is null, so the old title is lost. Count renamed PRs and report text features with and without title and body.
18. **Issue links may be undated.** `related_issue` has 100,050 links for 70,335 PRs (not the proposal's
   ~38k). 55,514 come from the PR `body` and 44,536 from the timeline; timeline links have no date and may
   have been made after open. Use them as PR-open features only if they can be dated before the moment;
   otherwise report with and without them. `core.pr_features` counts a linked issue only if the issue was
   created before the moment (the link itself stays undated).
19. **The Claude model is only in commit trailers.** `pull_request.agent` says Claude Code, not which
   model. 95,645 of 138,094 Claude Code PRs name a model in a `Co-Authored-By: Claude <model>
   <noreply@anthropic.com>` (or similar) trailer in `pr_commits.message`. There are 202 raw spellings,
   3,477 PRs mix models, and before 2025-12 trailers name no model. People at Anthropic and people named
   Claude also appear as co-authors. Read it from `core.claude_model` (PRF-100), never parse trailers in a
   model; as a feature, use only `claude_model_at_first_code`.
20. **Instruction-file changes are in the patches.** Changes to `AGENTS.md`, `CLAUDE.md`, `.claude/**`,
   `.github/copilot-instructions.md`, `.cursor/rules/**` and similar files appear as rows of the full
   `pr_commit_details`: 26,075 PRs in 5,062 repositories (18,087 merged), not the feasibility count of
   3,121 in 830 (an earlier release). Only 4,381 of these PRs are in the reviewed cut. Read them from
   `core.instruction_files` (PRF-109; `INSTRUCTION_FILES` is the one list of patterns, and `added_rules()`
   gives a repository's added rules in a window), never with a private filter. Flags: `patch_missing`
   (9,342 rows), `merge_from_main` (36,060 rows, the base branch's changes: only 13,249 merged PRs change
   the files themselves) and `instruction_text` (13,630 rows are code or data under the folders). The
   files as they stood at a date are not in AIDev: they come from the GitHub API (`core.github_files`,
   snapshots at the split dates and the cutoff, for the evaluation repositories only).
