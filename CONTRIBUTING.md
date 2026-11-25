# Working on Agent PR Forecasting

Everyone works the same way. The full conventions are in `.claude/rules/` and apply to people as much as
to Claude Code: `workspace.md` (tools, layout, outputs, notebooks, experiments), `git.md`, `coding.md`,
`ml.md`, `test.md`, `security.md`.

## One-time setup
1. Install uv (the version pinned in the root `pyproject.toml`) and Git. On Windows, use Git Bash for
   `make` and the hook, or run the `uv` commands directly.
2. Clone the repo, then from its root:
   ```
   uv sync --all-packages                    # or: make install
   git config core.hooksPath .githooks       # shared pre-commit hook
   cp .env.example .env                      # fill in your values; never commit .env
   ```
3. Open Claude Code in the repo root and accept the folder trust prompt, so the shared settings apply.

## Every story
1. Pull the feature branch for your area (`feature/hotspots`, `feature/core`, ...) and create the story
   branch from it: `PRF-<number>-<short-name>`.
2. In Claude Code: `/story` followed by the pasted Jira story. Claude implements it, runs lint and tests,
   and has the reviewer agent check it. Or build it yourself to the same rules.
3. Read the diff yourself. Commit with `PRF-<number>: <what changed>`.
4. Push and open a PR into the feature branch. Fill in the template; one teammate approves.
5. Feature branches merge into `main` through a PR at milestones. Nobody commits to `main` directly.

## A new model
`make new-model NAME=<name>` (or `uv run python scripts/new_model.py <name>`, or `/new-model <name>` in
Claude Code). Never create a model folder by hand.

## After pulling
Run `make install` whenever `uv.lock` changed. If `.env.example` gained a variable, add it to your `.env`.

## What never goes into git
Data, model outputs, trained models, MLflow runs, notebook outputs, `.env` and anything over 2 MB.
`.gitignore` and the pre-commit hook enforce this; `--no-verify` is for emergencies only.
