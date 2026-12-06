# ai_comments

AI-review signal: whether an AI reviewer's inline comment on an agent PR will be acted on. Acted-on
comments feed the correction corpus; the noise report suggests which comment kinds to turn off. Unit,
prediction moment and label: `.claude/skills/models/SKILL.md`.

## Run
```
uv run python -m ai_comments.labels
uv run python -m ai_comments.features
uv run python -m ai_comments.train
uv run python -m ai_comments.evaluate
```

## Experiment log
| Date | Story | Change | Validation result | Decision |
|---|---|---|---|---|
