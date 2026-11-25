# Agent PR Forecasting

Graduation project, Ain Shams University (team of 5). We learn from what actually happened to real
AI-agent pull requests and use it to set coding agents up before they write code, decide where human
review is needed while a PR is open, and learn from the outcomes afterwards.

The product forecasts, prioritizes and explains. It never approves, blocks or merges PRs, never writes
review comments on code, and never writes or fixes code.

Data: the AIDev dataset v5 (Hugging Face `hao-li/AIDev`, pinned to commit `b8dc67d`), AIDev-pop subset: 361k agent PRs from
25.4k repositories with 100+ stars, data up to 2026-03-31, plus git history mined from a sample of
those repositories.

## Scope

**Core** parts are what we commit to delivering. **If time allows** parts are built on top of a working
core and must never weaken it: they plug into the same data, `core/` code and interfaces.

| Stage | Core | If time allows |
|---|---|---|
| Before the code | Rules files learned from repeated human corrections | Delegation risk and agent picker, ambiguity detection |
| During the PR | Hot-spots, rework risk, AI debt, AI-comment actionability, escape risk at merge | Auto-merge policy |
| After merge | | Rule tracking, scorecards, repository debt map, known agent mistakes |
| Across all | Companion (small self-hosted LLM), web app with the world view | Agent conflict management |
| Research questions | | RQ1, RQ2, RQ6 (main); RQ3, RQ5, RQ7 (supporting); RQ4 (stretch) |

Model definitions: the `models` skill. How the parts connect: the `architecture` skill.

## Golden rules

1. **No leakage.** Every feature uses only what existed at the model's prediction moment. Everything
   after it is for labels only. See `rules/ml.md`.
2. **Splits come only from `core/splits.py`.** No model makes its own split.
3. **Models never import each other.** Shared code goes in `core/`.
4. **Use the right data source.** Hot-spots, rework, AI-comment actionability and rules files use
   AIDev only. Only AI debt and escape risk use mined git history.
5. **Honest evaluation.** Always against baselines, never plain accuracy, never tune on the test split.
6. **Ask before** downloading large tables, running long jobs, adding a dependency, or calling an LLM on
   more than a small sample.
7. **You never commit, push, merge or switch branches, and you never fetch Jira.** The user handles git
   and pastes the story. See `rules/git.md`.

## Where things live

```
core/                 shared: AIDev access, account groups, commit ordering, hunks, history, splits, metrics
models/<model>/       one folder per model, created with scripts/new_model.py (layout in rules/workspace.md)
mining/               the validated MA-SZZ v4.5 mining kit (AI debt and escape risk labels)
companion/            the explaining language model
app/                  backend and frontend
dataset/              AIDev pull script (standalone)
scripts/              team scripts, e.g. new_model.py
data/                 local data, gitignored
```

Modules named in these files that do not exist yet (`core/splits.py`, `core/accounts.py`, `core.config`,
`core.prediction`) are the planned layout; they are created by `feature/core` stories.

## Rules, skills and agents

The files in `.claude/rules/` (workspace, git, coding, ML, tests, security) load in every session. Skills
load when the task needs them:

| Skill | Use it when the task touches |
|---|---|
| `aidev` | AIDev tables or queries |
| `models` | labels, features, training, evaluation |
| `architecture` | how the parts fit together, interfaces, anything crossing folders |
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
- The user starts each story with `/story` and the pasted Jira story (project PRF). The acceptance
  criteria are the definition of done: nothing more, nothing less.
- One session = one story. Context auto-compacts at 250k tokens (`settings.json`); if a session is
  getting long, finish the story and start fresh rather than carrying old context.
- Commands: `make install`, `make lint`, `make format`, `make test`, `make new-model NAME=<name>`,
  `make help`. Use `uv` for everything Python. Team setup for people is in `CONTRIBUTING.md`.
