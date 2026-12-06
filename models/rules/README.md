# rules

Rules learner (flagship): learns 10 to 15 rules per repository from the corrections humans keep
repeating, with their evidence, exposed as `rules_for(repo)`. Definition: `.claude/skills/models/SKILL.md`.

## Run
```
uv run python -m rules.labels
uv run python -m rules.features
uv run python -m rules.train
uv run python -m rules.evaluate
```

## Experiment log
| Date | Story | Change | Validation result | Decision |
|---|---|---|---|---|
