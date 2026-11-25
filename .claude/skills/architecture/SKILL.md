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
AIDev (DuckDB over parquet)          mining/ (MA-SZZ v4.4, AI debt and escape risk only)
        \                                  /
         -> core/  aidev access, account groups, commit ordering, hunk matching, history, splits, metrics
         -> models/<model>/  labels -> features -> train -> baselines -> evaluate -> predict
         -> models/<model>/outputs/  labels, features, trained model, evaluation report (gitignored)
```

## Online
```
GitHub App (PR, review, commit events) -> backend (FastAPI + Redis worker) -> each model's predict()
                                           -> PostgreSQL + pgvector (predictions, drivers, rules, past comments)
                                           -> rules service (proposes rules-file updates as a PR)
web app (React + TypeScript, world view) <-> backend <-> companion (small self-hosted LLM, reason check)
```

## Responsibilities
- **core/**: everything more than one model needs. It never imports a model.
- **models/<model>/**: one model end to end. Imports only `core`.
- **models/rules/**: same pipeline shape; its output is a rules file per repository, not a score.
- **mining/**: the validated v4.4 kit. Any change to it must keep labels comparable and be re-validated
  against real code before its output is used.
- **companion/**: explains predictions using only their drivers; every claim is checked against them.
- **app/**: backend and frontend.

## Contracts
- `predict(pr) -> Prediction(score, drivers)` in every model; the backend loads every model the same way.
- Drivers are the top SHAP contributions, so the companion never has to guess a reason.
- All paths come from `core.config`. All splits come from `core.splits`.

## If-time-allows parts
They plug into this same structure: a delegation model and a known-mistakes miner offline; an outcome
tracker (rule tracking, scorecards, debt map), an auto-merge policy on escape risk, and ambiguity and
conflict checks online. None of them changes a core interface.
