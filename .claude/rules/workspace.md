# Workspace rules

Everyone on the team, human or Claude, sets up and works in the repository the same way.

## Tools
- Python 3.12, pinned in the root `.python-version`. Members do not pin their own.
- uv 0.11 or newer for everything Python (the root `pyproject.toml` sets this minimum).
  Never use pip, conda or a hand-made virtualenv.
- One workspace, one `uv.lock` at the root, one `.venv` at the root. After pulling, run `make install`
  (`uv sync --all-packages`).
- Run code with `uv run`. Run checks with `make lint`, `make format`, `make test`.
- ruff and pytest are configured only in the root `pyproject.toml`. pytest uses `--import-mode=importlib`
  so members' test folders cannot collide.

## Dependencies
- Add a dependency only to the member that needs it: `uv add --package <member> <dependency>`. Ask first.
- Development tools (ruff, pytest) go in the root dev group: `uv add --dev <tool>`.
- `pyproject.toml` and `uv.lock` change in the same commit. Never edit `uv.lock` by hand.

## Layout of a model
Every model is created with `uv run python scripts/new_model.py <name>` (the `new-model` skill does
this), never by hand. `<name>` is snake_case and is also the package name.
```
models/<name>/
  pyproject.toml          depends on core through the workspace
  README.md               what it predicts, how to run it, experiment log
  src/<name>/             labels.py features.py baselines.py train.py evaluate.py predict.py
  tests/                  test_<name>_<thing>.py, fixtures/ with small hand-written CSV or JSON
  notebooks/              exploration only
  outputs/                created by the code, gitignored
```
Each step is runnable alone: `uv run python -m <name>.<step>`.

## Outputs of a model
Every model writes the same files, at paths from `core.config`:
- `outputs/labels.parquet`, `outputs/features.parquet`
- `outputs/model/` (the trained model)
- `outputs/eval/metrics.json` and `outputs/eval/report.md` (metrics with sample sizes, against baselines)

## Configuration and data
- Settings come from `.env` through `core.config`. `.env.example` lists every variable; add a new variable
  there in the same change. Never read `os.environ` outside `core.config`.
- AIDev comes from one source for everyone: `hao-li/AIDev` (v5) at the commit pinned in `AIDEV_REVISION`.
  Never switch the repo or the revision in one place only. Model code reads AIDev through `core/`.
- Local data lives under `data/`: `data/raw/` (downloaded tables), `data/mined/` (mining output),
  `data/interim/` (anything else, including the correction corpus). It is gitignored.
- One random seed, `core.config.SEED`, used everywhere.

## Notebooks
- Named `NN-initials-topic.ipynb`, e.g. `01-ja-label-check.ipynb`.
- Committed with outputs cleared (the pre-commit hook checks). Anything worth keeping moves into `src/`.

## Experiments
- MLflow, one experiment per model named after it. Run names `PRF-<number>-<short-name>`; each run is
  tagged with the story, the git commit, the data revision and the split.
- `mlruns/` is local and gitignored. Results the team needs go in the model's README experiment log.

## Standalone tools
- `mining/` (the MA-SZZ kit) and `dataset/` (the AIDev pull script) are standalone uv projects with
  their own `uv.lock` and Python pin. They are not workspace members and are excluded from ruff and
  pytest. Run them from their own folder as their README says.

## Code that is not a model
- `core/`, `models/*` and `app/backend/` are the uv workspace members. `kit/`, `research/` and
  `companion/` become members, with the same `src/` and `tests/` layout, when their first story creates
  them (add them to the root `pyproject.toml` workspace list and `testpaths` in the same change).
- `app/frontend/` uses npm (Vite, React, TypeScript), and its `package-lock.json` is committed. It is
  outside ruff and pytest; `npm run build` type-checks it.
