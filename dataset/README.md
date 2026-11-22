# dataset/

Pulls the pinned AIDev v5 tables from HuggingFace to local parquet. **One
pull serves every model.** Nothing else in the project downloads this data.

Standalone uv project with a single dependency, so the pull can be re-run on a
machine with no modelling stack, and a model's dependencies can change without
touching the thing that fetches the data.

## Run it

```powershell
cd dataset    # from the repository root
uv sync
uv run src/pull.py
uv run src/pull.py --verify
```

`--verify` row-counts every table against the counts measured at the pin. Run
it before building anything: a truncated download looks exactly like a small
dataset until a label comes out wrong.

```powershell
uv run src/pull.py --dry-run            # what is missing
uv run src/pull.py --force              # re-pull everything
uv run src/pull.py --only pr_reviews    # one table
```

Re-running is cheap — files already present are skipped.

## What lands in data/raw/

| table | rows | used by |
|---|---|---|
| `pull_request` | 361,296 | every model |
| `repository` | 25,402 | every model (features, splits) |
| `pr_timeline` | filtered to 8 events | rework risk, escape risk, hot-spots |
| `pr_reviews` | 541,831 | rework risk, escape risk, scorecards |
| `pr_review_comments` | 291,248 | hot-spots, actionability, rules files |
| `pr_comments` | 676,098 | rules files |
| `pr_commits` | 1,718,829 | hot-spots, actionability |
| `related_issue` | 100,050 | delegation risk, ambiguity |
| `issue` | 72,664 | delegation risk, ambiguity |
| `all_user` | — | author features |
| `pr_task_type` | 32,702 | RQ7 — **deleted upstream after our pin**; it survives only in the frozen `hao-li/AIDev-7.6M` copy |
| `pr_commit_size` | ~1.7M | PR size — the required baseline; separate script, see below |

Plus `dataset_revision.txt`, which records the exact commit the data came from.

**`pr_commit_details` is deliberately not pulled whole.** 12,116,310 rows
carrying `patch` — gigabytes.

But PR size lives nowhere else, and the project's rules make PR size a
**required baseline** for every model. So one derived table is pulled from it
by a separate script, reading 6 of its 14 columns and never `patch` or
`filename`:

```powershell
uv run src/pull_commit_size.py      # -> data/raw/pr_commit_size.parquet
```

One row per `(pr_id, sha)`: `file_touches`, `additions`, `deletions`. Keyed by
commit, not by PR, so a model can count only the commits that existed when the
PR opened — a per-PR total would include commits pushed after the review,
which for the rework-risk broad label is the label itself.

**`pr_timeline` is filtered, not whole.** 6,515,552 rows reduced to eight event
types. `committed` is the one that matters most: it carries the commit timing
that `pr_commits` lacks entirely, which is the only way to tell whether new
code followed a review.

## The pin

```
hao-li/AIDev @ b8dc67df93e7c11f6f20c84129db7232eb1ec253
```

**Never un-pin it.** v5 is the `v5` tag of `hao-li/AIDev`; the pin is the commit
that tag points to. Upstream `main` moves with new releases, and on 2026-10-19 a
whole table was deleted within one afternoon.

`hao-li/AIDev-7.6M` is a frozen copy of v5: every table it shares with the `v5`
tag is byte-identical. It is used for one table only, `pr_task_type`, which v5
does not have (`TASK_TYPE_BASE` in `src/config.py`).

`src/config.py` is the source of the pin. `.env.example` (`AIDEV_REVISION`) and
`mining/src/select_targets.py` must match it: change all three together. Models
never hardcode it — they read `data/raw/dataset_revision.txt`, written next to
the data it describes.

Before pulling, `check_mining_pin()` compares against
`../mining/data/dataset_revision.txt` and stops if they differ. The mined git
history and these tables have to describe the same PRs.

## What is NOT here

The mined git history — the 314 repos at
`agent-pr-forecasting/aidev-bug-mining` on HuggingFace. That is produced by
`../mining/`, not by AIDev, and the models that need it (AI debt, escape risk)
fetch it separately.
