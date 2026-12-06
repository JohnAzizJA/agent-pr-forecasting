# forecast

Correction forecast: whether a task or PR will need a human correction, and in which files, at the task
moment (`predict_task()`) and the first-code moment (`predict()`). Replaces the old rework-risk and
hot-spots models. Unit, prediction moment and label: `.claude/skills/models/SKILL.md`.

## Run
```
uv run python -m forecast.labels
uv run python -m forecast.features
uv run python -m forecast.train
uv run python -m forecast.evaluate
```

## Experiment log
| Date | Story | Change | Validation result | Decision |
|---|---|---|---|---|
