# Git rules

The user handles all git. You never commit, push, pull, merge, rebase, stash, restore, create or switch
branches. Most of these commands are also blocked in `settings.json`; the rest are still off limits.

## Branching
- One **feature branch** per area, created from `main`:
  `feature/core`, `feature/hotspots`, `feature/rework`, `feature/ai-comments`, `feature/rules`,
  `feature/ai-debt`, `feature/companion`, `feature/app`.
- One **story branch** per Jira story, created from its feature branch: `PRF-<number>-<short-name>`,
  e.g. `PRF-28-hotspot-labels`.
- Story branches merge back into their feature branch through a PR. A feature branch merges into `main`
  through a PR when it reaches a working milestone. Nobody commits to `main` directly.

## Before you start
- Run `git branch --show-current`. If it is not the branch for the story you were given, stop and tell the user.
- Check `git status`. If there are uncommitted changes you did not make, stop and ask.

## Pre-commit hook
- `.githooks/pre-commit` blocks commits to `main`, data and model files, secrets, files over 2 MB, lint
  errors and notebooks with outputs. Never edit it to get around a failure; fix the cause.

## When you finish
- Leave the changes uncommitted.
- Suggest a commit message in your report: `PRF-<number>: <what changed>`.
