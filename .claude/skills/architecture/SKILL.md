---
name: architecture
description: How the project's parts connect offline and online, what core, models, mining, companion and app are each responsible for, and the predict() contract. Use when a change crosses folders or touches an interface.
---

# Architecture

Offline, AIDev and mined git history become labels and features that train the models and the rules
learner. Online, a GitHub App sends PR events to a backend that scores each PR, proposes rules-file
updates, and serves the web app and the companion.

## Offline
```
AIDev (DuckDB over parquet)          mining/ (MA-SZZ v4.5, ~500 repos, AI debt and escape risk only)
        \                                  /
         -> core/  aidev access, base table, account groups, commit ordering, hunk matching, history, splits, metrics
         -> models/<model>/  labels -> features -> train -> baselines -> evaluate -> predict
         -> models/<model>/outputs/  labels, features, trained model, evaluation report (gitignored)
```

## Online
```
GitHub App (PR, review, commit events) -> backend (FastAPI + Redis + RQ worker) -> each model's predict()
                                           -> PostgreSQL + pgvector (predictions, drivers, rules, past comments)
                                           -> rules service (rules_for(repo), proposes rules-file updates as a PR)
web app (React + TypeScript, world view) <-> backend <-> companion (small self-hosted LLM, reason check)
```

## Tech choices
- Background jobs: Redis + RQ.
- Embeddings: sentence-transformers (frozen, not fine-tuned).
- Dataframes: DuckDB for large work, pandas for small results. No Polars.

## Responsibilities
- **core/**: everything more than one model needs. It never imports a model.
- **models/<model>/**: one model end to end. Imports only `core`.
- **models/rules/**: same pipeline shape; its output is a rules file per repository, not a score.
- **mining/**: the validated v4.5 kit (v4.4 kept only as `bug_6m_v44`), covering about 500 repositories
  (314 done so far). Any change to it must keep labels comparable and be re-validated against real code
  before its output is used.
- **companion/**: explains predictions using only their drivers; every claim is checked against them (the
  reason check). Grounded in (hunk, comment, fix) triples from AIDev; retrieves similar past hunks and what
  reviewers said through pgvector. Voice: faster-whisper for speech in, Piper or Kokoro for speech out.
- **app/**: backend and frontend.

## Contracts
- `predict(pr) -> Prediction(items: list[ScoredItem])`, where `ScoredItem(id, score, drivers)`, in every
  model; the backend loads every model the same way. PR-level models return one item; hot-spots (files and
  hunks) and AI-comment actionability (comments) return many.
- Rules files expose `rules_for(repo)` instead of `predict()`.
- Drivers are the top SHAP contributions, so the companion never has to guess a reason.
- All paths come from `core.config`. All splits come from `core.splits`: a time split at fixed cutoff
  dates in `core.config` (roughly the 70/15/15% points of `created_at`), a 20% held-out-repository split
  grouped by repository, and a held-out-agent split with each agent held out in turn.

## If-time-allows parts
They plug into this same structure: a delegation model and a known-mistakes miner offline; an outcome
tracker (rule tracking, scorecards, debt map), an auto-merge policy on escape risk, and ambiguity and
conflict checks online. None of them changes a core interface.
