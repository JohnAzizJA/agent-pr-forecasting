# Coding rules

Setup, layout and tools are in `rules/workspace.md`. This file is about the code itself.

## Structure
- Shared logic lives in `core/`. If two models need the same code, move it to `core/` in its own story;
  never copy it between models, and never import one model from another.
- `predict(pr) -> core.prediction.Prediction` has the same signature in every model, where
  `Prediction(items: list[ScoredItem])` and `ScoredItem(id, score, drivers)`. `score` is a probability in
  [0, 1]; `drivers` is a tuple of `Driver(feature, contribution)`, the top SHAP contributions, built with
  `core.prediction.top_drivers` (at most `MAX_DRIVERS`). The correction forecast returns one PR item plus one
  item per file; the AI-review signal returns one item per AI-reviewer comment. The rules learner exposes
  `rules_for(repo)` instead, in `models/rules/src/rules/predict.py`, so every model keeps the same scaffold.
- The kit, app and research use models only through `predict()`, `predict_task()` and `rules_for()`.
- Corrections are read only through `core.corpus`; never re-derive them from the raw tables.
- Evaluation metrics come only from `core.metrics`; a model never writes its own. Each returns a
  `MetricResult(value, n, n_positive)`, so every number carries its sample size.
- Logic lives in `src/`. Nothing a pipeline depends on lives in a notebook.
- Each pipeline step reads its inputs from files and writes its outputs to files, so it can be re-run alone.

## Style
- Code passes `make lint` and is formatted with `make format` before a story is done.
- Type hints on every function. A short docstring saying what it does, not how.
- Names: snake_case for files, functions and variables; PascalCase for classes; UPPER_CASE for constants.
- Prefer DuckDB SQL for large joins and aggregations; use pandas for small results.
- Small functions with one job. Clear names over comments.
- Use `logging`, not `print`, in `src/`.
- No dead code, no commented-out code, no TODOs left in finished work: either do it or note it in the report.
- No hardcoded paths, dates or thresholds in logic: read them from `core.config` or a named constant.
