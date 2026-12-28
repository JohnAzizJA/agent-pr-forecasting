# Git rules

The user handles all git. You never commit, push, pull, merge, rebase, stash, restore, create or switch
branches. Most of these commands are also blocked in `settings.json`; the rest are still off limits.

## Branching
- One **feature branch** per area, created from `main`:
  `feature/core` (shared code and the correction corpus), `feature/rules`, `feature/forecast`,
  `feature/ai-comments`, `feature/kit` (setup kit and measure), `feature/research`, `feature/companion`,
  `feature/app`, and `feature/ai-debt` (if time allows). `feature/hotspots` and `feature/rework` are
  retired and deleted (`feature/rework` is kept as the tag `archive/feature-rework`): the correction
  forecast replaces both.
- One **story branch** per story (a `PRF-<number>` issue on the GitHub Project), created from its
  feature branch: `PRF-<number>-<short-name>`,
  e.g. `PRF-28-corpus-human-corrections`.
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
