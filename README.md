# Agent PR Forecasting

**New here?** Follow [CONTRIBUTING.md](CONTRIBUTING.md) before your first story.

Graduation project, Computer Engineering and Software Systems, Ain Shams University.

Coding agents now write a large share of pull requests. We learn from what actually happened to real
AI-agent PRs, using the AIDev dataset (361k agent PRs from 25.4k repositories) and git history mined
from a sample of them. We use that to set agents up before they write code, decide where human review is
needed while a PR is open, and learn from the outcomes afterwards.

The system forecasts, prioritizes and explains. It never approves, blocks or merges PRs, never writes
review comments on code, and never writes or fixes code.

## Scope

| Stage | Core | If time allows |
|---|---|---|
| Before the code | Rules files learned from repeated human corrections | Delegation risk and agent picker, ambiguity detection |
| During the PR | Hot-spots, rework risk, AI debt, AI-comment actionability, escape risk at merge | Auto-merge policy |
| After merge | | Rule tracking, scorecards, repository debt map, known agent mistakes |
| Across all | Companion (small self-hosted LLM), web app with the world view | Agent conflict management |
| Research questions | | RQ1, RQ2, RQ6 (main); RQ3, RQ5, RQ7 (supporting); RQ4 (stretch) |

## Repository

```
core/              shared code: AIDev access, account groups, splits, metrics, prediction interface
models/<name>/     one folder per model (hotspots, rework, ai_comments, rules, ai_debt)
mining/            MA-SZZ mining kit for AI debt and escape risk labels
companion/         the explaining language model
app/               backend (FastAPI) and frontend (React + TypeScript)
dataset/           AIDev pull script (standalone)
scripts/           team scripts, e.g. new_model.py
data/              local data, gitignored
docs/              project documents
.claude/           Claude Code rules, skills and agents shared by the team
```

Python 3.12 in one uv workspace. Common commands: `make install`, `make lint`, `make format`,
`make test`, `make new-model NAME=<name>`.

## Team

John Aziz, Carol Moheb, Michael Maged, Farah Fady, Patrick Hany.
Supervised by Dr. Mahmoud Khalil.
