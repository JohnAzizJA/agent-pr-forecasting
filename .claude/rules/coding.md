# Coding rules

Setup, layout and tools are in `rules/workspace.md`. This file is about the code itself.

## Structure
- Shared logic lives in `core/`. If two models need the same code, move it to `core/` in its own story;
  never copy it between models, and never import one model from another.
- `predict(pr) -> core.prediction.Prediction` has the same signature in every model.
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
