# ai_debt

Later-fix risk (AI debt and escape risk): whether the code a merged agent PR added is fixed or rewritten
later, on the 314 mined repositories. **If time allows** only (PRF-7); defined in
`.claude/skills/models/SKILL.md`.

## Run
```
uv run python -m ai_debt.labels
uv run python -m ai_debt.features
uv run python -m ai_debt.train
uv run python -m ai_debt.evaluate
```

## Experiment log
| Date | Story | Change | Validation result | Decision |
|---|---|---|---|---|
