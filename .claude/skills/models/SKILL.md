---
name: models
description: Definition of every model in the project (unit, prediction moment, label, data, inputs, baselines, metrics) and the practice shared by all models. Use when building or reviewing labels, features, training or evaluation.
---

# Models

Splits, metrics and account groups come from `core/`. Each model has one **unit** (what gets a score),
one **prediction moment** (the latest point its features may use) and one **label** (what it learns).

**"PR open" for PR-level models** (rework, AI debt, and AI debt's side of escape risk) means the moment the
PR first has code and is ready for review, not `created_at` (decided 2026-11-26):
- PRs that started as drafts: the `ready_for_review` time.
- PRs whose code arrives after open (28.9% of base-table PRs, nearly all Copilot "Initial plan" PRs): just
  before the `time_before` of the first commit with changed lines, excluding that bounding event.
- Otherwise: PR open (`created_at`).
- PRs with no upper bound, or that never show code in `pr_commit_details`, are excluded and counted.

This moves the moment for 111,074 of 316,049 base-table PRs (35.1%; 98.4% of Copilot's). Counts per agent:
the `aidev` skill, gotcha 16. Wherever this file says "PR open", it means this moment.

Every model exposes `predict(pr) -> Prediction(items: list[ScoredItem])`, where
`ScoredItem(id, score, drivers)`, from `core.prediction`. `score` is a probability in [0, 1]; `drivers` is a
tuple of `Driver(feature, contribution)`, the top `MAX_DRIVERS` SHAP contributions by absolute value, built
with `top_drivers`. PR-level models return one item; hot-spots and AI-comment actionability
return many. Rules files expose `rules_for(repo)` instead of `predict()`, in
`models/rules/src/rules/predict.py`, so every model keeps the same scaffold.

The metrics named below are the functions in `core.metrics`, each returning
`MetricResult(value, n, n_positive)` (NaN when undefined, for example recall with no positive):
`precision_at_k` and `recall_at_k` (top-k), `pr_auc` (average precision), `roc_auc`, `calibration_error`
(expected calibration error over `CALIBRATION_BINS = 10` equal-width bins) and `effort_aware_recall`
(positives caught in the top-scored items within `EFFORT_BUDGET = 20%` of total effort; without an effort
column it is recall at the top 20% of items).

Thresholds marked "to confirm on data" are named constants with a starting value; check them against the
data before relying on them, and record the check in the model's README.

## Hot-spots (`models/hotspots/`)
- **Unit:** each file, and each diff hunk, of the PR's cumulative diff (base to head) as it stood at the
  head commit of the first human review, not only the files changed in that one commit.
  **Prediction moment:** that head commit, at the first human review (not PR open).
- **Label:** positive if a human left an inline review comment on it, on that commit. Comments on other
  commits do not count. Variant: also positive if an AI reviewer's comment on it was acted on.
- **Data (AIDev):** `pr_review_comments` (`path`, `diff_hunk`, `commit_id`), matched to the files and
  hunks of the cumulative diff, rebuilt from `pr_commit_details` for every commit up to that head commit.
- **Scope:** PRs with at least `MIN_FILES = 2` files (to confirm on data).
- **Inputs:** file type, lines changed, hunk size and position, test file or not, file history in AIDev,
  hunk embedding from a pretrained code model, not fine-tuned (optional).
- **Baselines:** biggest file or hunk first, most-changed first, files and hunks flagged by AI reviewers
  on the same PR (only AI comments posted before the first human review), CodeReviewer score, LLM judge.
- **Metrics:** recall and precision at top-k, for files (`K_FILES = 1, 3, 5`) and for hunks
  (`K_HUNKS = 5, 10`) (to confirm on data).

## Rework risk (`models/rework/`)
- **Unit:** each reviewed PR. **Prediction moment:** PR open.
- **Label:** positive if a human reviewer asked for changes (a human change request or a human inline
  review comment) and new commits followed (merge-from-main commits ignored). Strict variant: a
  formal human `CHANGES_REQUESTED` review followed by new commits. Later variant: AI-reviewer change
  requests also count (not the main label).
- **Negatives:** approved, with no human inline comment, no change request, and no new commits after the
  review.
- **Excluded:** PRs that are neither (closed or never reviewed); report their count.
- Merge-from-main commits (detected from the commit message) are ignored when looking for new commits.
- **Data (AIDev):** `pr_reviews`, `pr_review_comments`, commit order from `pr_timeline` `committed` events
  (see the `aidev` skill).
- **Inputs:** size and files, description quality, linked issue and its similarity to the code, agent,
  the repository's past rework rate in AIDev.
- **Baselines:** PR size alone (expect it to be strong), the published review-effort model, LLM judge.
- **Metrics:** PR-AUC, ROC-AUC, calibration error, recall at top 20%.

## AI debt (`models/ai_debt/`)
- **Unit:** each merged PR. **Prediction moment:** PR open.
- **Main label:** share of the lines the PR added that were rewritten or fixed within 6 months (cosmetic,
  generated, lockfile and dependency changes skipped). **It does not exist yet:** it needs a new mining
  step (blame on the already-cloned repositories). For PR-AUC the share is made binary with a threshold
  chosen on the training split only, after looking at its distribution.
- **Strict label:** `bug_6m` from `mining/src/build_labels.py` (MA-SZZ v4.5, rule-based precision
  filters; `bug_6m_v44` is kept only for comparison). An LLM verifier is used only to measure its
  precision on a sample, not to build the label.
- **Data:** `mining/` output for the mined repositories (about 500; 314 done so far), joined to AIDev PRs.
- **Inputs:** the same families as rework, plus git history of the touched files up to PR open only.
- **Baselines:** PR size alone, LLM judge.
- **Metrics:** PR-AUC, calibration error, effort-aware recall (share of debt caught in the top 20% flagged);
  reported on the main label, the strict label and a hand-checked test set of about 200 PRs.

## Escape risk (inside `models/ai_debt/`)
- **Unit:** each merged PR. **Prediction moment:** just before merge.
- **Label:** same as AI debt. Until the main AI-debt label exists, escape risk and AI debt both train on
  the strict label (`bug_6m`); both switch to the main label once the new mining step lands.
- **Inputs:** AI debt's inputs plus how the PR was reviewed, using only events before `merged_at`: human
  or AI-only review, same-vendor reviewer, comments, change requests, AI comments acted on.
- **Baseline:** the AI-debt model scored at PR open (escape risk must add information beyond it).
- **Note:** reviewers look harder at risky PRs, so review signals are for prediction, never for causal claims.

## AI-comment actionability (`models/ai_comments/`)
- **Unit:** each inline comment from an AI reviewer. **Prediction moment:** when the comment is posted.
- **Label:** positive (acted on) if a later commit in the PR changed any line in the comment's line range,
  plus or minus `LINE_WINDOW = 3` lines (to confirm on data). High-confidence subset: "apply suggestion"
  commits. Repeated identical comments are deduplicated.
- **Data (AIDev):** AI-reviewer rows in `pr_review_comments`, matched to later patches in `pr_commit_details`.
- **Inputs:** which AI reviewer, comment text and embedding, has a code suggestion, length, the code it
  points at, number of comments from that reviewer on the PR.
- **Baselines:** the reviewer's past acted-on rate, suggestions first, LLM judge.
- **Metrics:** precision at top-k per PR, PR-AUC; also tested on an AI reviewer held out from training.

## Rules files (`models/rules/`)
- Not a predictor: learns a short rules file per repository from repeated human review corrections.
  Exposes `rules_for(repo)` instead of `predict()`, in `models/rules/src/rules/predict.py`.
- **Data (AIDev):** human rows of `pr_review_comments` (`body`, `path`, `diff_hunk`), grouped by meaning.
- **Candidate rule:** a correction that recurs in at least `MIN_PRS = 3` PRs from at least
  `MIN_REVIEWERS = 2` reviewers (to confirm on data).
- **Ranking:** by how strongly a correction is linked to later rework in AIDev. Keep the top 10 to 15
  rules; short and specific beats long and general. Rules files use AIDev only: on the mined repositories,
  their link to AI debt is also reported, as a check, never used for ranking.
- **Evaluation:** rules learned before a cutoff date are scored on the share of later human corrections
  they cover, against most-frequent-comment and LLM-generated baselines.

## Shared practice for every model
- Start from the rows of `core.base_table` (force-pushed PRs left out by default). Its size, commit count,
  state and close times are snapshot values that include commits pushed after review: use them for
  labels and row choice only. PR-open size (inputs and the "PR size alone" baseline) must be built from
  the commits present at the prediction moment, or it leaks the rework label. PR-open size is not in
  `core/` yet: rework and AI debt both need it, and it comes from the shared PR features story (PRF-15).
  Do not build a private copy in a model.
- "What happened after a review or comment" comes only from `core.commits`. Prefer the commit id over
  time: review comments carry `original_commit_id` (the head when written; `commit_id` moves later), and
  with it the result is never ambiguous. By time, about half of reviews and review comments have a commit
  that is `ambiguous` (no dated event between push and review); PR comments almost never do (0.3%).
  Decide per label whether to drop ambiguous pairs and report how many. A reply's `original_commit_id`
  is its thread's first commit, not the head when the reply was written. Order check: 97.8% agreement on
  top-level review comments that are not ambiguous (`core/README.md`). `pr_reviews` rows have no commit
  id; the undated `reviewed` timeline events carry the head sha but are not linked to them yet. Matching
  the two would remove most review ambiguity: a `feature/core` story, not a private copy in a model.
- Use the splits from `core.splits` (`time_split`, `repository_split`, `agent_splits`) and join your rows to
  their PR ids; pass `split.name` to `core.tracking`. Time validation and test each cover only about 17
  days at the end of the data, so a label with an observation window (rework, merge) is censored most
  in test; Google Jules has under 100 PRs in time validation and test. Sizes: `core/README.md`.
- Check label quality by hand on about 50 cases before training; record the agreement rate.
- Report the label rate overall, per agent and per repository size; a model is only as good as its label.
- Error analysis on about 30 cases after evaluation: what the model gets wrong and why.
- Every scored item carries its top drivers (SHAP), so the companion can explain it.
