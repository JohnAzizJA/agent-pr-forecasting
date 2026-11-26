# core

Shared code for every model: AIDev access (`aidev`), settings (`config`), account groups (`accounts`),
the base table (`base_table`), repository history features (`history`), the prediction contract
(`prediction`), metrics and experiment tracking.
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

## pr_commit_details cut

Per-file patches of the reviewed PRs only, so hunk work does not scan the 12.4 GB file each time:

```
uv run python -m core.commit_details
```

Run it after the base table. It writes `DATA_DIR/interim/pr_commit_details.parquet` and its counts to
`pr_commit_details_steps.json` (paths from `core.config.interim_paths`): the columns in
`commit_details.KEPT_COLUMNS` for the base-table PRs with an inline review comment from a human or an AI
reviewer. Sizes, row counts and why some patches are missing: `dataset/README.md`.

## History features

What earlier agent PRs of the same repository did to the files a PR touches, from AIDev only (no mining).
A model calls it from its features step:

```python
from core import aidev, history

con = aidev.connect(tables=history.TABLES)
# The model creates three inputs in `con`:
#   prs(pr_id, as_of)         its PRs and prediction moment (as_of NULL = the PR's created_at)
#   files(pr_id, filename)    the files of each PR it scores (at PR open: the first commit's files)
#   rework(pr_id, reworked)   optional: the rework label, for the earlier rework rate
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
