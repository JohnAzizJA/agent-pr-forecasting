# models/

One **self-contained uv project per prediction target**, plus one shared
library. Each model has its own `pyproject.toml`, its own `uv.lock`, its own
`.venv` and its own `README.md`, so a model can pin whatever stack it needs
without forcing that choice on the others.

```
models/
  common/                     a LIBRARY, not a project -- no lock, no venv
    pyproject.toml            installed into each model as a path dependency
    aidev_common/
      config.py               paths, the dataset pin, capped DuckDB, atomic writes
      splits.py               the three split schemes + the anti-leak assertion
      metrics.py              PR-AUC, calibration, recall@k, markdown tables
  rework_risk/                target 3 -- will this PR be sent back?
    pyproject.toml  uv.lock  .venv/  README.md  EXPLAIN.md
    labels.py features.py train.py evaluate.py run.py      <- the pipeline
    experiments/                                           <- one-off evidence
      choose_algorithm.py     which library?  (XGBoost vs LightGBM vs ...)
      tune_hyperparams.py     which settings?
      explain_model.py        feature catalogue, importances, trees, examples
      trace_one_pr.py         one PR's score, step by step
    data/  outputs/           gitignored
```

## Run a model

```powershell
cd D:\GP\agent-pr-forecasting\models\rework_risk
uv sync                      # add --extra experiments for the XGBoost comparison
uv run run.py
```

The pulled tables must already exist. **Models never download anything:**

```powershell
cd ..\..\dataset
uv run src/pull.py --verify
```

On a machine short of RAM, every stage honours these:

```powershell
$env:DUCKDB_MEMORY="1GB"; $env:DUCKDB_THREADS="1"
```

## Why per-model projects

`rework_risk` needs LightGBM. A later model may need a transformer stack, or
PyTorch, or nothing beyond DuckDB. One shared environment would mean every
model inherits every other model's dependencies, and a version bump for one
silently changes the numbers of all of them. Separate locks also mean a result
can be reproduced later with the exact versions that produced it — which is
why `uv.lock` is committed while `.venv/` is not.

`common/` carries **no third-party dependencies at all**, for the same reason:
shared code that imported pandas would force one pandas version on everyone.

## Adding a model

1. `mkdir models/<name>` and copy `rework_risk/pyproject.toml`, changing
   `name`, `description` and the dependency list.
2. Keep the path dependency so the shared code comes with it:
   ```toml
   [tool.uv.sources]
   aidev-common = { path = "../common", editable = true }
   ```
3. `cd models/<name> && uv sync`
4. Write `labels.py`, `features.py`, `train.py`, `evaluate.py` and a
   `README.md` that states the label, the population and the known limitations.

## Rules every model is built to

From `MODELS.md`, which plans all 13 parts.

| Rule | Where it is enforced |
|---|---|
| A prediction uses only what was known at its moment | each model's `features.py` — reviews and comments are post-open and never appear; repository history comes from PRs **closed before** this one opened, via an ASOF join |
| Splits by time, held-out repo and held-out agent; never random | `common/aidev_common/splits.py`, with `check_disjoint` asserting it every fold |
| Every model reports both later-in-time and unseen-repo/agent | `train.py` runs all three schemes in one pass |
| Every model must beat PR size | `train.py` fits a `size` baseline, and says loudly when the data for it is absent |
| Every label gets a hand audit | `evaluate.py --audit` writes a stratified sheet with PR URLs and a blank verdict column |

## Status

| Target | Folder | State |
|---|---|---|
| 3 — rework risk | `rework_risk/` | **trained**; hand audit outstanding |
| 2 — review hot-spots | — | not started; needs no mining |
| 5 — will it merge | — | not started; needs no mining |
| 1 — post-merge bug risk | — | needs `mining/` output |
| AI debt | — | needs re-mining |
