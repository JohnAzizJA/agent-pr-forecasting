---
name: architecture
description: How the project's parts connect offline and online (core and the correction corpus, models, kit, companion, app, research, mining), what each is responsible for, and the predict() and rules_for() contracts. Use when a change crosses folders or touches an interface.
---

# Architecture

One loop around one data asset, the correction. Offline, AIDev becomes the correction corpus in `core/`;
the models learn rules and forecasts from it; the kit turns them into files a repository installs.
Online, the kit's hooks and weekly action run in the user's repository, and the web app shows one view
per repository with the companion explaining.

## Offline
```
AIDev v5 (DuckDB over parquet)       GitHub API (instruction and CI files of the evaluation repositories)
        \                                  /
         -> core/  aidev, base table, accounts, commits, hunks, history, splits, metrics,
                   moments, pr_features, embeddings, claude_model, instruction_files, github_files
         -> core/corpus/  data/interim/corrections.parquet  (human, ai_acted, machine; resolved; category)
         -> models/rules/        groups -> select -> write -> evaluate -> rules_for(repo)
            models/forecast/     labels -> features -> baselines -> train -> evaluate -> predict(pr), predict_task(task)
            models/ai_comments/  labels -> features -> baselines -> train -> evaluate -> predict(pr), noise report
         -> models/<model>/outputs/  labels, features, trained model, evaluation report (gitignored)
         -> research/  RQ1-RQ3 reports from the evaluation outputs and the corpus
mining/ (MA-SZZ v4.5, 314 repos) -> models/ai_debt/   if time allows only
```
`make rebuild` (PRF-53) runs the whole chain in order.

## The kit (what a repository installs)
```
rules_for(repo) + predict_task() + commands found in CI and build files
   -> kit.generate  ->  AGENTS.md, CLAUDE.md          rules routed to "instruction", with evidence counts
                        .claude/rules/<area>.md        rules routed to "path rule"
                        .claude/agents/                explorer (Haiku, read-only), reviewer (Sonnet, never edits)
                        .claude/skills/                task (brief checklist + routing advice), prf-usage
                        hooks                          prf_checks.py on Stop (checks), usage_log.py on SessionEnd (counts)
                        settings.json, .github/copilot-instructions.md, .cursor/rules/*.mdc
   -> kit/plugin/   Claude Code plugin; Copilot and Cursor get instructions only, no hooks
   -> kit/action/   weekly GitHub Action, no LLM: recomputes rules, opens or updates one issue
```
Checks (`kit/src/kit/checks/`): the repository's own lint, format, type and test commands, secrets,
unpinned actions, description vs diff, code changed without tests, duplicate open PR. They report and
exit non-zero so the agent fixes; a check never edits code.
The Stop hook runs them through `kit.checks.run`, which reads git and the `gh` CLI (the developer's own
login, no token in the kit) and skips a check whose input is missing. The description-vs-diff check is
measured on the PR-MCI study's 600 labelled PRs (`data/raw/pr_mci/`, `core.config.kit_paths`). That data
has no license, so it stays local. Its other 374 PRs are a biased development set: most change no file.
The check is a numpy logistic regression (`kit.checks.description_model`, weights shipped as JSON,
refitted with `evaluate description` then `evaluate ship-model`), measured by nested 5-fold CV on the
600. It reaches F1 0.48 there, against 0.60 for the paper's detector. The other two checks have about 0.4
precision on AIDev (judged by Claude, see `kit/README.md`). The main false flags are no-test-needed
changes (types, bumps, CI, generated code) and template or boilerplate PR bodies. A later story that
tightens them should start there.
Thresholded precision, recall and F1 are `core.metrics.*_at_threshold`.

Measure (`kit/src/kit/measure/`): rule tracking, scorecards by agent and Claude model, and the usage coach
over the team's own anonymised Claude Code session logs. No LLM.

## Online
```
GitHub App (read-only) -> backend (FastAPI) -> predict() / rules_for() of each model, cached per head commit
web app (repository view: corrections, rules, setup kit download, forecasts, AI-review noise,
         rule tracking, scorecards, usage) <-> backend <-> companion (local server: /tag, /word, /explain)
```

## Responsibilities
- **core/**: everything more than one part needs, including the correction corpus. It never imports a
  model; it reads a model's output file only through a path in `core.config` (the corpus reads the
  AI-review labels this way).
- **models/<model>/**: one model end to end. Imports only `core`.
- **models/rules/**: same scaffold; its output is a list of rules per repository, not a score.
- **kit/**: templates, generator, checks, routing, measure, plugin, action, replay. Calls models only
  through `rules_for()`, `predict()` and `predict_task()`. It writes configuration files for a developer to
  review and commit; it never commits, opens PRs, comments on code, approves or merges.
- **research/**: RQ1-RQ3 analyses; reads only through `core` and the models' evaluation outputs.
- **companion/**: a small open model run locally; tags corrections, words rules (checked by similarity
  to their cluster), explains from drivers only (checked by a faithfulness checker). Falls back to a
  template when the model is down or a check fails.
- **app/**: backend and frontend. The GitHub App has read-only permissions and never writes to GitHub.
- **mining/**: the validated v4.5 kit, used only for later-fix risk. Any change to it must keep labels
  comparable and be re-validated against real code before its output is used.

## Tech choices
- Embeddings: sentence-transformers, one small frozen model in `core.embeddings` (`all-MiniLM-L6-v2`,
  pinned, 384 dimensions, CPU), cached on disk by text hash. Never load a model of your own: call
  `embed()` and `similarity()`. About 51 texts per second uncached, so the corpus takes ~40 minutes once.
- Models: logistic regression first, then LightGBM; SHAP for drivers.
- Kit templates: Jinja2. App: FastAPI backend.
- Dataframes: DuckDB for large work, pandas for small results. No Polars.
- New dependencies are added only by the story that needs them, after asking.

## Contracts
- `predict(pr) -> Prediction(items: list[ScoredItem])`, where `ScoredItem(id, score, drivers)`, in every
  model; the backend loads every model the same way. The forecast returns one `id = "pr"` item plus one
  item per file; the AI-review signal returns one item per AI-reviewer comment (empty list if none).
- The forecast also exposes `predict_task(task) -> Prediction` for the task moment.
- The rules learner exposes `rules_for(repo, as_of=None) -> list[Rule]` instead of `predict()`; an
  unknown repository gives an empty list.
- Drivers are the top SHAP contributions, so the companion never has to guess a reason.
- All paths come from `core.config`. All splits come from `core.splits`: a time split at fixed cutoff
  dates in `core.config` (roughly the 70/15/15% points of `created_at`), a 20% held-out-repository split
  grouped by repository, and a held-out-agent split with each agent held out in turn.

## If-time-allows parts
They plug into this same structure without changing a core interface: later-fix risk in
`models/ai_debt/` on mined history, CI check-run mining as a `ci` corpus source, a low-risk lane on the
forecast (advice only, never merges), and a larger replay of the kit. Any GitHub API mining (CI check
runs included) uses the `GitHub` client in `core.github_files` (token rotation, rate limits, retries, no
token in logs or files); move it to its own `core` module in that story rather than writing a second one.
Before pointing it at a host other than `api.github.com`, stop `urllib` from following redirects to other
hosts: it resends the `Authorization` header.
