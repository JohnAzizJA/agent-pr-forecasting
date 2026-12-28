# Agent PR Forecasting

Graduation project, Ain Shams University (team of 5). We learn from how humans correct AI coding agents
on real pull requests, and use it to set the agents up before they write code, forecast where they will
still need a human, and measure whether the corrections go away.

The product sets up, forecasts and explains. It never approves, blocks or merges PRs, never writes
review comments on code, and never writes product code. It writes agent configuration (rules files,
checks, settings), which a developer reviews and commits.

Data: the AIDev dataset v5 (Hugging Face `hao-li/AIDev`, pinned to commit `b8dc67d`), AIDev-pop subset: 361k agent PRs from
25.4k repositories with 100+ stars, data up to 2026-03-31. Mining adds only current instruction files and
CI workflow files of the evaluation repositories (GitHub API). The git history already mined for 314
repositories is used only by the "if time allows" later-fix risk.

## The loop

Every part is about one data asset: the **correction**, a moment when a person or a machine had to fix
an agent's work.

1. **Collect:** the correction corpus in `core/` (human inline comments, `@agent` instructions, change
   requests, acted-on AI-reviewer comments, fix-lint and fix-test commits), with who, where, what,
   resolved and category.
2. **Set up:** the rules learner (flagship) turns a repository's repeated corrections into 10 to 15 rules
   with evidence; the kit writes them as AGENTS.md / CLAUDE.md, path rules, checks run as hooks, and a
   routing policy.
3. **Forecast:** whether a task or PR will need a human correction, and in which files.
4. **Measure:** rule tracking, scorecards by agent and Claude model, the AI-review signal, and a usage
   coach over the team's own Claude Code session logs.

## Scope

**Core** parts are what we commit to delivering. **If time allows** parts are built on top of a working
core and must never weaken it: they plug into the same corpus, `core/` code and interfaces.

| Part | Folder | Priority |
|---|---|---|
| Correction corpus | `core/src/core/corpus/` | Core |
| Rules learner (flagship) | `models/rules/` | Core |
| Correction forecast (whether and where) | `models/forecast/` | Core |
| AI-review signal (which AI-reviewer comments are acted on) | `models/ai_comments/` | Core |
| Companion (small self-hosted LLM: tag, word, explain) | `companion/` | Core |
| Setup kit: generator, Claude Code plugin, Copilot and Cursor adapters, weekly rules action | `kit/` | Core |
| Checks as agent hooks, model routing and the `/task` checklist | `kit/` | Core |
| Measure: rule tracking, scorecards, usage coach | `kit/src/kit/measure/` | Core |
| Web app (one view per repository) | `app/` | Core |
| Replay pilot (about 20 tasks with and without the kit) | `kit/replay/` | Core (small) |
| Research questions: RQ1, RQ2 (main), RQ3 (supporting) | `research/` | Core |
| Later-fix risk (AI debt, escape risk) on the 314 mined repositories | `models/ai_debt/`, `mining/` | If time allows |
| CI check-run mining, low-risk lane, larger replay | per part | If time allows |

**Out of scope, do not build:** approving, blocking or merging PRs; review comments on code; writing or
fixing product code; hunk-level hot-spots; ranking AI comments for reviewers; agent picker; ambiguity
model; auto-merge; agent conflict management; silent-close prediction; voice; merge or review-effort
prediction as targets.

Definitions of the corpus and every model: the `models` skill. How the parts connect: the `architecture`
skill.

## Golden rules

1. **No leakage.** Every feature uses only what existed at the model's prediction moment. Everything
   after it is for labels only. See `rules/ml.md`.
2. **Splits come only from `core/splits.py`.** No model makes its own split.
3. **Models never import each other, and `core` never imports a model.** Shared code goes in `core/`.
   The kit, app and research read models only through `predict()` and `rules_for()`.
4. **Corrections come only from the corpus.** Every part reads corrections through `core.corpus`, never
   re-deriving them. The corpus, rules, forecast and AI-review signal use AIDev only; only later-fix
   risk uses mined git history.
5. **Honest evaluation.** Always against baselines, never plain accuracy, never tune on the test split.
   Report within-agent results: the agent alone already reaches ROC-AUC 0.760 for corrections.
6. **Ask before** downloading large tables, running long jobs, adding a dependency, calling the GitHub
   API at scale, or calling an LLM on more than a small sample.
7. **You never commit, push, merge or switch branches.** The user handles git. Stories live in the
   GitHub Project (not Jira, retired 2026-12-28); you read a story's issue, but change issues or the
   project only when the user asks. See `rules/git.md`.

## Where things live

```
core/                 shared: AIDev access, base table, accounts, commits, hunks, history, splits, metrics,
                      prediction moments, PR features, embeddings, Claude model, instruction files, corpus/
models/<model>/       one folder per model (rules, forecast, ai_comments; ai_debt if time allows),
                      created with scripts/new_model.py (layout in rules/workspace.md)
kit/                  setup kit: templates, generator, checks, routing, measure/, plugin/, action/, replay/
research/             RQ1-RQ3 analyses and findings notes
companion/            the small self-hosted LLM (tag, word, explain)
app/                  backend and frontend
mining/               the MA-SZZ v4.5 mining kit (later-fix risk only)
dataset/              AIDev pull script (standalone)
scripts/              team scripts, e.g. new_model.py
data/                 local data, gitignored
```

Modules and folders named in these files that do not exist yet are the planned layout; the stories that
need them create them.

## Rules, skills and agents

The files in `.claude/rules/` (workspace, git, coding, ML, tests, security) load in every session. Skills
load when the task needs them:

| Skill | Use it when the task touches |
|---|---|
| `aidev` | AIDev tables or queries |
| `models` | the corpus, labels, features, training, evaluation |
| `architecture` | how the parts fit together, interfaces, the kit, anything crossing folders |
| `new-model` | setting up a new model folder (`/new-model <name>`) |
| `story` | started by the user with `/story <pasted story>`: implement one story end to end |

The `reviewer` agent reviews a finished story with fresh context, before the user commits.

## Working well
- Look at the data before modeling: row counts, label rates per agent and repository, a few raw examples.
- Start with the simplest thing that can work: a baseline, then a plain model, then improvements.
- Every pipeline step reads its inputs and writes its outputs as files, so steps can be re-run alone.
- Prefer small, reviewable changes. If a story turns out bigger than it looked, say so before continuing.
- When unsure, check the data or the code; do not guess.

## Workflow
- Stories are issues titled `PRF-<number>: <summary>` in this repository, tracked on the GitHub Project
  "Agent PR Forecasting" (`gh project view 2 --owner JohnAzizJA`; Status field: Backlog, Ready,
  In progress, In review, Done). Epics are `epic: <name>` labels.
- The user starts each story with `/story PRF-<number>` (or a pasted story). The acceptance criteria are
  the definition of done: nothing more, nothing less.
- One session = one story. Context auto-compacts at 250k tokens (`settings.json`); if a session is
  getting long, finish the story and start fresh rather than carrying old context.
- Commands: `make install`, `make lint`, `make format`, `make test`, `make new-model NAME=<name>`,
  `make help`. Use `uv` for everything Python. Team setup for people is in `CONTRIBUTING.md`.
