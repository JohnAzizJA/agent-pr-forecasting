# Agent PR Forecasting

**New here?** Follow [CONTRIBUTING.md](CONTRIBUTING.md) before your first story.

Graduation project, Computer Engineering and Software Systems, Ain Shams University.

We learn from how humans correct AI coding agents on real pull requests, and use it to set the agents up
before they write code, forecast where they will still need a human, and measure whether the corrections
go away.

AI coding agents (Claude Code, Copilot, Codex, Cursor, Devin, Jules) now open pull requests on their own,
and the people who use them keep correcting the same things. The AIDev dataset (361k agent PRs from
25.4k repositories) records 123,293 of those corrections by independent humans. We collect them into one
correction corpus and turn it into each repository's agent setup: learned rules with their evidence,
checks the agent runs on itself, and a model choice per task, written as the files the agents already
read (AGENTS.md, CLAUDE.md, path rules, hooks).

The system sets up, forecasts and explains. It never approves, blocks or merges PRs, never writes review
comments on code, and never writes product code. It writes agent configuration, which a developer reviews
and commits.

## Scope

| Part | What it is | Priority |
|---|---|---|
| Correction corpus | One table of every correction: who, where, what, resolved, category | Core |
| Rules learner | 10 to 15 learned rules per repository, with evidence (flagship) | Core |
| Correction forecast | Whether and in which files a task or PR will need a human correction | Core |
| AI-review signal | Which AI-reviewer comments get acted on; noise report | Core |
| Companion | Small self-hosted LLM: tags corrections, words rules, explains forecasts | Core |
| Setup kit and plugin | AGENTS.md, CLAUDE.md, path rules, subagents, hooks, Copilot and Cursor adapters, weekly rules action | Core |
| Checks and routing | Repository lint and tests, secrets, pinned actions, missing tests, description vs diff, duplicate PRs; model and effort per task | Core |
| Measure | Rule tracking, scorecards by agent and Claude model, usage coach | Core |
| Web app | One view per repository | Core |
| Replay pilot | About 20 past tasks with and without the kit | Core (small) |
| Later-fix risk | AI debt and escape risk on 314 mined repositories | If time allows |
| CI check-run mining, low-risk lane, larger replay | Extensions | If time allows |

Research questions: **RQ1** (main) do corrections repeat, and can learned rules anticipate later
corrections and the rules developers later write? **RQ2** (main) how well can we forecast whether and
where a human will correct an agent's work, beyond agent, repository and size? **RQ3** (supporting) does
the Claude model change how often the same developer has to correct the work?

## Repository

```
core/              shared code: AIDev access, account groups, commits, hunks, splits, metrics,
                   prediction interface, and the correction corpus (core/src/core/corpus/)
models/<name>/     one folder per model: rules, forecast, ai_comments (ai_debt if time allows)
kit/               setup kit: templates, generator, checks, routing, measure, plugin, weekly action
research/          RQ1-RQ3 analyses
companion/         the small self-hosted language model (tag, word, explain)
mining/            MA-SZZ mining kit (later-fix risk only, if time allows)
app/               backend (FastAPI) and frontend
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
