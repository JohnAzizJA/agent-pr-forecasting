# dataset/

How every teammate gets the same AIDev v5 files. **One download serves every model.** Models never
download data: they read these files through `core.aidev`, which finds them with `AIDEV_BASE` in `.env`.

## Download

From the repository root, with uv installed (about 15.6 GB; ask the team before starting it on a
shared or metered connection):

```powershell
uvx --from huggingface_hub hf download hao-li/AIDev `
  pull_request.parquet repository.parquet pr_reviews.parquet pr_review_comments.parquet `
  pr_comments.parquet pr_commits.parquet pr_commit_details.parquet pr_timeline.parquet `
  issue.parquet related_issue.parquet all_user.parquet all_repository.parquet `
  --repo-type dataset --revision b8dc67df93e7c11f6f20c84129db7232eb1ec253 --local-dir data/raw/aidev
```

On macOS or Linux, end each line with `\` instead of `` ` ``. Then set `AIDEV_BASE=./data/raw/aidev` in
`.env` (it is the default in `.env.example`).

The command is safe to re-run: files already present and complete are skipped. To check a copy without
downloading anything, add `--dry-run`. `hf download` checks every file against the hash at the pinned
commit and records that commit in `data/raw/aidev/.cache/huggingface/`.

## Setup on each machine

1. Run the download above.
2. `uv run python -m core.base_table` (a few seconds): `data/interim/base_prs.parquet`.
3. `uv run python -m core.commit_details` (about a minute): the cut, `data/interim/pr_commit_details.parquet`
   (see below).
4. `make test`.

Keep the full `pr_commit_details` after building the cut: `core.base_table` and `core.history` read it
(never `patch`), and it is the source of the cut. Code that needs patches reads the cut unless its story
says otherwise.

## Tables the plan uses

One list for everyone. Row counts are measured at the pin, before the cutoff that `core.aidev` applies.

| table | rows | size |
|---|---:|---:|
| `pull_request` | 361,296 | 362 MB |
| `repository` | 25,402 | 1.5 MB |
| `pr_reviews` | 541,831 | 212 MB |
| `pr_review_comments` | 291,248 | 326 MB |
| `pr_comments` | 676,098 | 690 MB |
| `pr_commits` | 1,718,829 | 341 MB |
| `pr_commit_details` (sizes and file lists; patches only through the cut) | 12,116,310 | 12.4 GB |
| `pr_timeline` | 6,515,552 | 1.1 GB |
| `issue` | 72,664 | 75 MB |
| `related_issue` | 100,050 | 1.3 MB |
| `all_user` | 399,962 | 14 MB |
| `data/interim/pr_commit_details.parquet` (the cut, built in step 3) | 2,683,817 | 1,161.5 MB |

Also downloaded but unused: `all_repository` (957,209 rows, 58 MB), full-scope repository metadata.
`core.aidev` has a view for it, but no part of the plan reads it.

**Not downloaded:**
- `all_pull_request` (full scope, 6.7 GB): we use the AIDev-pop subset only.
- `pr_task_type`: not used. It was dropped after v3 and covers only a small, outdated share of PRs. Task
  kind comes from the PR title and the linked issue instead.

## The pr_commit_details cut (data/interim/)

The correction corpus, the forecast's file level and the AI-review signal need per-file patches, but
`pr_commit_details` is 12.4 GB, mostly `patch`. `uv run python -m core.commit_details` (after `uv run python -m core.base_table`) streams it once
with DuckDB and keeps `sha`, `pr_id`, `filename`, `status`, `additions`, `deletions` and `patch` for the
base-table PRs with at least one inline review comment from a human or an AI reviewer (`core.accounts`).
Force-pushed PRs are kept; join `base_prs` to leave them out. Measured at the pin:

| | rows | PRs | size |
|---|---:|---:|---:|
| `pr_commit_details` (downloaded) | 12,116,310 | | 12.4 GB |
| `data/interim/pr_commit_details.parquet` (the cut) | 2,683,817 | 45,940 | 1,161.5 MB |

The 45,940 PRs (6,577 of them force-pushed) are all the PRs with a human or AI-reviewer inline comment;
every one is in the base table. The run takes about a minute and writes its counts to
`data/interim/pr_commit_details_steps.json`.

**Missing patches.** 340,028 rows of the cut (12.7%), in 27,549 PRs, have no `patch` (always null, never
empty). The downloaded table has the same share (1,596,792 rows, 13.2%).

| why the patch is missing | rows |
|---|---:|
| no file: placeholder row of a commit with no listed file | 25,016 |
| the file changed no lines (binary files such as images, pure renames, mode changes) | 104,784 |
| the file changed lines but the patch is absent: very large or license-masked | 210,228 |

Rows without a patch are kept, so file lists and line counts stay complete; hunk work drops them and says
how many.

## The pin

```
hao-li/AIDev @ b8dc67df93e7c11f6f20c84129db7232eb1ec253
```

**Never un-pin it.** v5 is the `v5` tag of `hao-li/AIDev`; the pin is the commit that tag points to.
Upstream `main` moves with new releases, and on 2026-10-19 a whole table was deleted within one
afternoon. The pin lives in `core/src/core/config.py` (`AIDEV_V5_REVISION`), `.env.example`
(`AIDEV_REVISION`), `src/config.py` and `mining/src/select_targets.py`: change all of them together.
`core.config` refuses any other revision.

## Legacy pull script

`src/pull.py` is the earlier way to get the data: a standalone uv project that copies the tables to
`data/raw/` (not `data/raw/aidev/`), keeps only eight `pr_timeline` events, skips `pr_commit_details` and
also pulls `pr_task_type`. Its files do not match the download above, so do not mix the two. Use
`hf download` for anything the models read. To run it anyway: `cd dataset`, `uv sync`,
`uv run src/pull.py` (`--verify` row-counts what is on disk).

## What is NOT here

The mined git history (the repositories at `agent-pr-forecasting/aidev-bug-mining` on Hugging Face) is
produced by `../mining/`, not by AIDev. Only later-fix risk (AI debt and escape risk, if time allows) uses it.
