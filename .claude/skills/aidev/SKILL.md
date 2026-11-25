---
name: aidev
description: AIDev dataset tables, key columns and gotchas (no commit timestamps, the 2026-03-31 cutoff, missing patches, bot authors). Use when writing or reviewing any query or code that reads AIDev.
---

# AIDev: tables and gotchas

Source: Hugging Face `hao-li/AIDev`, v5, pinned to commit `b8dc67df93e7c11f6f20c84129db7232eb1ec253` (the `v5` tag; `AIDEV_REVISION`).
The repo's `main` branch moves with new releases, so always use the pin. Read with DuckDB from `AIDEV_BASE`.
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
| `pr_commit_details` | 12.1M | `sha`, `pr_id`, `filename`, `status`, `additions`, `deletions`, `changes`, `patch` (one row per file per commit) |
| `pr_timeline` | 6.52M | `pr_id`, `event`, `commit_id`, `created_at`, `actor`, `label`, `message` |
| `issue`, `related_issue` | 72.7k, 100k | linked issues and which PR links to which |
| `repository`, `user` | 25.4k, … | language, stars, forks; followers, account age |

## Gotchas
1. **Commits have no timestamps.** Order commits within a PR by their sequence, and place reviews among
   them with the `commit_id` on review comments (the head commit at comment time).
2. **Cutoff.** v5 re-fetched comments, reviews, commits and timelines as a later snapshot. Keep only
   records with `created_at` on or before 2026-03-31.
3. **Missing patches.** `patch` is empty for very large files and where licensing forbids it. Handle
   nulls explicitly and count what is dropped.
4. **Agent PRs only.** Human-written PRs and human commits outside agent PRs are not in the data.
5. **Bot authors.** Copilot, Devin and Jules PRs are authored by bot accounts. `user_type` alone does
   not separate humans, AI reviewers, other bots and agents: use the groups in `core/accounts.py`.
6. **Open question:** whether `devin-ai-integration[bot]` comments are real reviews.
7. **Force-pushed PRs** (about 3%) break commit order and are excluded.
8. **No issue labels** in `issue`; bug labels need the GitHub API (mining only).
9. `pr_task_type` is not in v5; it comes from the frozen `hao-li/AIDev-7.6M` copy.
