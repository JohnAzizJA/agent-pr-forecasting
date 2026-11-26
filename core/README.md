# core

Shared code for every model: AIDev access (`aidev`), settings (`config`), account groups (`accounts`),
the base table (`base_table`), the prediction contract (`prediction`), metrics and experiment tracking.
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
