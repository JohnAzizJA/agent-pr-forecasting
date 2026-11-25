---
name: models
description: Definition of every model in the project (unit, prediction moment, label, data, inputs, baselines, metrics) and the practice shared by all models. Use when building or reviewing labels, features, training or evaluation.
---

# Models

Splits, metrics and account groups come from `core/`. Each model has one **unit** (what gets a score),
one **prediction moment** (the latest point its features may use) and one **label** (what it learns).

## Hot-spots (`models/hotspots/`)
- **Unit:** each file, and each diff hunk, in a reviewed PR. **Prediction moment:** PR open.
- **Label:** positive if a human left an inline review comment on it. Variant: also positive if an AI
  reviewer's comment on it was acted on.
- **Data (AIDev):** `pr_review_comments` (`path`, `diff_hunk`, `commit_id`), matched to files and hunks
  rebuilt from `pr_commit_details` at the commented commit.
- **Inputs:** file type, lines changed, hunk size and position, test file or not, file history in AIDev,
  hunk embedding from a pretrained code model, not fine-tuned (optional).
- **Baselines:** biggest file or hunk first, most-changed first, CodeReviewer score, LLM judge.
- **Metrics:** recall and precision at top-k, for files and for hunks.

## Rework risk (`models/rework/`)
- **Unit:** each reviewed PR. **Prediction moment:** PR open.
- **Label:** positive if a reviewer asked for changes and new commits followed. Strict variant: a formal
  `CHANGES_REQUESTED` review followed by new commits. Negatives: PRs approved with no change asked and no
  new commits after review.
- **Data (AIDev):** `pr_reviews`, `pr_review_comments`, commit order from `pr_commits`.
- **Inputs:** size and files, description quality, linked issue and its similarity to the code, agent,
  the repository's past rework rate in AIDev.
- **Baselines:** PR size alone (expect it to be strong), the published review-effort model, LLM judge.
- **Metrics:** PR-AUC, ROC-AUC, calibration error, recall at top 20%.

## AI debt (`models/ai_debt/`)
- **Unit:** each merged PR. **Prediction moment:** PR open.
- **Label:** share of the lines this PR wrote that were rewritten or fixed within 6 months, traced with
  MA-SZZ on mined git history (cosmetic, generated, lockfile and dependency changes skipped). Strict
  variant: an LLM-verified bug fix traces back to the PR.
- **Data:** `mining/` output for the mined repositories, joined to AIDev PRs.
- **Inputs:** the same families as rework, plus full git history of the touched files.
- **Baselines:** PR size alone, LLM judge.
- **Metrics:** PR-AUC, calibration error, effort-aware recall (share of debt caught in the top 20% flagged);
  reported on mined labels, verified labels and a hand-checked test set of about 200 PRs.

## Escape risk (inside `models/ai_debt/`)
- **Unit:** each merged PR. **Prediction moment:** just before merge.
- **Label:** same as AI debt.
- **Inputs:** AI debt's inputs plus how the PR was reviewed, using only events before `merged_at`: human
  or AI-only review, same-vendor reviewer, comments, change requests, AI comments acted on.
- **Baseline:** the AI-debt model scored at PR open (escape risk must add information beyond it).
- **Note:** reviewers look harder at risky PRs, so review signals are for prediction, never for causal claims.

## AI-comment actionability (`models/ai_comments/`)
- **Unit:** each inline comment from an AI reviewer. **Prediction moment:** when the comment is posted.
- **Label:** positive if a later commit in the PR changed the lines the comment pointed at.
  High-confidence subset: "apply suggestion" commits. Repeated identical comments are deduplicated.
- **Data (AIDev):** AI-reviewer rows in `pr_review_comments`, matched to later patches in `pr_commit_details`.
- **Inputs:** which AI reviewer, comment text and embedding, has a code suggestion, length, the code it
  points at, number of comments from that reviewer on the PR.
- **Baselines:** the reviewer's past acted-on rate, suggestions first, LLM judge.
- **Metrics:** precision at top-k per PR, PR-AUC; also tested on an AI reviewer held out from training.

## Rules files (`models/rules/`)
- Not a predictor: learns a short rules file per repository from repeated human review corrections.
- **Data (AIDev):** human rows of `pr_review_comments` (`body`, `path`, `diff_hunk`), grouped by meaning.
- **Ranking:** by how strongly a correction is linked to later rework and AI debt. Keep the top 10 to 15
  rules; short and specific beats long and general.
- **Evaluation:** rules learned before a cutoff date are scored on the share of later human corrections
  they cover, against most-frequent-comment and LLM-generated baselines.

## Shared practice for every model
- Check label quality by hand on about 50 cases before training; record the agreement rate.
- Report the label rate overall, per agent and per repository size; a model is only as good as its label.
- Error analysis on about 30 cases after evaluation: what the model gets wrong and why.
- Every prediction carries its top drivers (SHAP), so the companion can explain it.
