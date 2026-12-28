# Working on Agent PR Forecasting

Everyone works the same way. The full conventions are in `.claude/rules/` and apply to people as much as
to Claude Code: `workspace.md` (tools, layout, outputs, notebooks, experiments), `git.md`, `coding.md`,
`ml.md`, `test.md`, `security.md`.

## One-time setup
1. Install Git and uv 0.11 or newer, and check with `uv --version`. If it shows an older version, run
   `where.exe uv` (Windows) or `which -a uv` (macOS/Linux) and remove the old copy listed first.
2. Leave any conda or virtual environment first (`conda deactivate` or `deactivate`). uv uses its own
   `.venv` in the repo.
3. Clone the repo, then from its root:
   ```
   uv sync --all-packages                    # or: make install
   git config core.hooksPath .githooks       # shared pre-commit hook
   cp .env.example .env                      # PowerShell: copy .env.example .env
   ```
   Fill in your values in `.env`. Never commit it.
4. Check everything works: `make lint` and `make test`.
5. Open Claude Code in the repo root and accept the folder trust prompt, so the shared settings apply.

**Windows:** `make install`, `make lint`, `make format`, `make test` and `make new-model` work in
PowerShell; `make help` does not. If `make` is not installed, run the `uv` commands from the `Makefile`
directly.

## Every story
1. Start from the feature branch for your area (`feature/core`, `feature/rules`, `feature/forecast`,
   `feature/ai-comments`, `feature/kit`, `feature/research`, `feature/companion`, `feature/app`, or
   `feature/ai-debt` if time allows; the list and what each holds are in `.claude/rules/git.md`; a new
   feature branch is created once from `main`):
   ```
   git checkout feature/<area>
   git pull
   git checkout -b PRF-<number>-<short-name>
   make install
   ```
2. Move the card to In progress on the board. In Claude Code: `/story PRF-<number>` (Claude reads the
   issue) or `/story` with the pasted story. Claude implements it, runs lint and tests, and has the
   reviewer agent check it. Or build it yourself to the same rules.
3. Read the diff yourself, then commit: `PRF-<number>: <what changed>`.
4. Push and open a PR into the feature branch (not `main`). Fill in the template; one teammate approves.
5. Feature branches merge into `main` through a PR at milestones. Nobody commits to `main` directly.

## A new model
`make new-model NAME=<name>` (or `uv run python scripts/new_model.py <name>`, or `/new-model <name>` in
Claude Code). Never create a model folder by hand.

## The data
Follow `dataset/README.md` to download the pinned AIDev tables into `data/raw/aidev`, then build the base
table with `uv run python -m core.base_table`. Every part reads corrections from the correction corpus
(`uv run python -m core.corpus`, once its stories land), never from its own copy.

## After pulling
Run `make install` whenever `uv.lock` changed. If `.env.example` gained a variable, add it to your `.env`.

## If the pre-commit hook stops a commit
Read its message and fix the cause: `make format` for formatting, `make lint` for lint errors, clear
notebook outputs, or move data files to `data/`. Then `git add` and commit again. `--no-verify` is for
emergencies only.

## What never goes into git
Data (including `mining/data/` and `mining/logs/`), model outputs, trained models, MLflow runs, notebook
outputs, Claude Code session logs, `.env` and anything over 2 MB. `.gitignore` and the pre-commit hook enforce this.
