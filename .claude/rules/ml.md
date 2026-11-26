# ML rules

These protect the results. Breaking one makes the numbers worthless, however good they look.

## Leakage
- Each model has one prediction moment (see the `models` skill). Features use only data that existed
  before it: PR-level models use the PR as it was when opened; hot-spots use the head commit at the first
  human review; escape risk uses events before merge; AI-comment actionability uses what existed
  when the comment was posted.
- Anything after the prediction moment (later reviews, commits, merge, closing) is used only to build labels.
- History features use only earlier PRs in the same repository (`created_at` strictly before the PR's own).
- Every feature module has a test proving it ignores later data (see `rules/test.md`).

## Splits
- Splits are defined only in `core/splits.py`. Every model uses the same ones:
  - **Time split:** train on older PRs, validate and test on newer ones, at fixed cutoff dates stored in
    `core.config`, set at roughly the 70/15/15% points of `created_at`.
  - **Held-out repositories:** 20% of repositories, grouped so a repository never appears on both sides.
  - **Held-out agent:** each agent held out in turn.
- Never split randomly across one repository's timeline.
- The test split is touched only in `evaluate.py`. Tune and calibrate on validation only.

## Labels
- Label definitions live in the `models` skill. Do not change a definition unless the story says to.
- Bots and agents never count as human reviewers. Use the account groups from `core.accounts`, never `user_type` or the `[bot]` suffix alone.
- Labels are mined, not hand-made. Hand-checked samples are only for validating labels.
- Record how many items each filtering step drops, and why.

## Evaluation
- Always compare against the baselines listed for the model, on the same splits and metrics.
- Never report plain accuracy. Use the metrics in the `models` skill (top-k, PR-AUC, calibration).
- Report every number with its sample size. Never estimate a number that can be computed.
- If a model does not beat its baselines, say so plainly; do not tune on the test set to fix it.

## Reproducibility
- Fixed random seeds. Every output records the data version, the parameters and the split used.
- Outputs go to `models/<model>/outputs/` (gitignored). Paths come from `core.config`, never hardcoded.

## Good practice
- Before modeling, look at the label: its rate overall, per agent and per repository, and 20 raw examples.
- Build in order: baseline first, then the simplest model, then improvements one at a time, each
  compared with the previous step on validation.
- Keep a short experiment log in the model's README: what changed, the validation result, the decision.
- Check calibration, not just ranking: a score of 0.3 should mean about 30 in 100 really are positive.
- Look for shortcuts: if one feature explains almost everything (for example the repository or the agent),
  check whether the model learned the task or just the source.

## Data handling
- Read AIDev with DuckDB from `AIDEV_BASE`; select only the columns you need.
- Apply the cutoff: keep only records with `created_at` on or before 2026-03-31.
- Ask before downloading a full table locally or starting a job expected to take more than a few minutes.
