---
name: new-model
description: Create a new model folder under models/ with the team's standard layout, using scripts/new_model.py. Use when the user or a story asks to set up a new model.
argument-hint: "[snake_case_name]"
---

Create the model `$ARGUMENTS`.

1. The name must be snake_case (for example `forecast`, `ai_comments`). If it is not, propose one and wait.
2. Check `git branch --show-current`: you should be on the model's feature branch or a story branch from
   it. If not, stop and tell the user.
3. Run `uv run python scripts/new_model.py <name>` from the repository root. Never create or rearrange
   the folder by hand; if the script fails, report the error and stop.
4. If the model has no section in the `models` skill, stop and ask the user for its unit, prediction
   moment, label and baselines. Do not invent a definition.
5. In the new `README.md`, replace the first paragraph with one or two sentences from the model's definition.
6. Run `make lint` and `make test`.
7. Report the files created and suggest a commit message: `PRF-<number>: scaffold <name> model`.
