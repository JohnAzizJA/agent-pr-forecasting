# models/

One folder per prediction target. Each is self-contained: its own labelling,
features, training, evaluation and outputs, runnable on its own.

```
models/
  pyproject.toml          one uv project -- the whole stack installed once
  common/                 shared by every model, and only what IS shared
    config.py             where the tables are, the pin, a capped DuckDB
    splits.py             the three split schemes; the anti-leak assertions
    metrics.py            PR-AUC, calibration, recall@k, the markdown tables
  rework_risk/            target 3 -- will this PR be sent back?
    labels.py             -> data/labels.parquet
    features.py           -> data/features.parquet
    train.py              -> outputs/<label>_<population>/predictions.parquet
    evaluate.py           -> outputs/<label>_<population>/REPORT.md
    run.py                all four, in order
```

`data/` and `outputs/` are gitignored in every model. Code and reports are
tracked; intermediates and fitted models are not.

## Setup

```powershell
cd D:\GP\agent-pr-forecasting\models
uv sync
```

The tables must already be on disk. Models never download anything:

```powershell
cd ..\dataset
uv run src/pull.py
uv run src/pull.py --verify
```

## Run a model

```powershell
cd D:\GP\agent-pr-forecasting\models
uv run rework_risk/run.py
```

On a machine short of RAM, lower the cap — every stage honours it:

```powershell
$env:DUCKDB_MEMORY="1GB"; $env:DUCKDB_THREADS="1"
```

## What `common/` is for, and what it is not for

It holds the three things that must be **identical** across models, because a
difference in any of them would make two models' numbers incomparable:

- **where the data is and which pin it came from** — read from the file
  `dataset/` wrote, never hardcoded;
- **the split schemes** — time, held-out organisation, held-out agent, plus
  `check_disjoint`, which fails the run if a group straddles two splits;
- **the metrics** — so "PR-AUC 0.31" means the same thing in two chapters.

Anything a single model happens to need lives in that model's folder, even if
a second model might want it later. Shared code that only one caller uses is
how a `common/` turns into a dumping ground.

## Rules these models are built to

From `MODELS.md`, which is the planning document for all 13 parts:

| Rule | Where it is enforced |
|---|---|
| A prediction uses only what was known at its moment | `features.py` — reviews, review comments and conversation comments never appear; repository history comes from PRs **closed before** this one opened, via an ASOF join |
| Splits by time, held-out repo and held-out agent; never random | `common/splits.py`, and `check_disjoint` asserts it |
| Every model reports both later-in-time and unseen-repo/agent | `train.py` runs all three schemes in one pass |
| Every model must beat PR size | `train.py` fits a `size` baseline — and says loudly when `pr_commit_size` is absent and the comparison could not be made |
| Every label gets a hand audit | `evaluate.py --audit` writes a stratified sheet with PR URLs and a blank `verdict` column |
| Noisy labels with a stated precision are publishable; clean-looking ones with unknown precision are not | the audit sheet, and `REPORT.md` states what is missing from each run |

## Status

| Target | Folder | State |
|---|---|---|
| 3 — rework risk | `rework_risk/` | pipeline built; strict label trainable now |
| 2 — review hot-spots | — | not started; needs no mining |
| 5 — will it merge | — | not started; needs no mining |
| 1 — post-merge bug risk | — | needs `mining/` output |
| AI debt | — | needs re-mining; see `mining/docs/REWRITE_LABEL_DECISION.md` |
