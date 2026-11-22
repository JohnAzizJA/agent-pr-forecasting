# rework_risk — will this PR be sent back?

Target 3. Predicted **at the moment the PR opens**, from what a reviewer could
see then. No mining, no cloning: the label and every feature come from the
pinned AIDev tables.

```powershell
cd D:\GP\agent-pr-forecasting\models
uv run rework_risk/run.py
```

## The two labels

| | strict | broad |
|---|---|---|
| Definition | a human submitted a formal `CHANGES_REQUESTED` review | a human reviewed, and there is evidence the PR was revised afterwards |
| Pool | **11,580** PRs, 12.08% | **28,588** PRs, 29.81% |
| Needs | `pull_request`, `pr_reviews` | **+ `pr_timeline`, `pr_review_comments`** |
| Character | unambiguous, and rare — most projects never press the button | closer to what "sent back" means, assembled from three weaker signals |

Both are reported. They disagree, and which one a reader finds convincing is
not something this project gets to decide for them.

### The broad label is not the one that was planned

The plan was "a human review at time *T*, then a commit after *T*". **That
cannot be built. AIDev has no commit timestamps at all.** `pr_commits` and
`pr_commit_details` have no date column, and `pr_timeline.created_at` is NULL
for every one of its 1,722,098 `committed` events and all 379,286 `reviewed`
events — 2,101,384 nulls, confirmed in the upstream parquet's own column
statistics, so it is not an artefact of our pull.

What replaces it is three pieces of evidence that *are* observable, stored as
separate columns so each can be reported and argued with on its own:

| evidence | PRs | timestamped? |
|---|---|---|
| formal human `CHANGES_REQUESTED` | 11,580 | yes |
| human inline comment whose anchor commit moved (`commit_id != original_commit_id`) | 14,280 | comment is, the move is not |
| `head_ref_force_pushed` after the first human review | 10,268 | yes, and strictly post-review |
| **union** | **28,588** | |

17,008 of those are PRs the strict label misses entirely.

**"Two or more human reviews" (40,551 PRs) is deliberately excluded.** Two
reviewers looking at one PR on the same afternoon is not rework, and nothing
in the data separates that case from a genuine second round.

**Bot reviews are never positive.** 3,729 of the change requests in this
dataset come from bots, and an AI reviewer's verdict is this project's
*subject*, not its ground truth — training on it would teach the model to
imitate a tool that already exists.

**Self-reviews are excluded.** A PR author reviewing their own PR is not a
maintainer sending work back.

## The negative class — a real decision, with a default

Two populations, and the base rate moves by more than 2x between them:

- **`reviewed` (the default)** — PRs that a human actually reviewed. Base rate
  about 7.4%.
- **`all`** — every PR. Base rate about 3.2%.

The default is `reviewed`, because **a PR nobody reviewed is not a PR that
passed review — it is a PR with no recorded outcome.** Counting it as a
negative is the same error this project already documents for target 1, where
`bug_6m = 0` means "no fix found in 183 days", not "no bug".

`--population all` trains the other way, and `run.py --both-populations`
trains both so the cost of the choice is visible rather than argued about.

## Censoring

A PR opened a week before the data cutoff had a week in which to be sent back.
`--min-observation-days` (default 14) drops PRs too close to the cutoff, and
the run prints how many it dropped. PRs still open are **kept**, with the
caveat printed: "not sent back yet" is not "not sent back".

## Features — PR-open only

~40 features in groups. The ones that cost thought:

- **repository, agent and author history** — prior merge rate, review rate and
  change-request rate, computed from PRs **closed strictly before** this PR
  opened. Built with an `ASOF JOIN` over a cumulative window, not a
  `GROUP BY`: a repository's overall change-request rate includes this PR's
  own outcome, and using it would hand the model the answer.
- **linked issues** — only links with `source = 'body'`, parsed from the PR
  description, so they existed at open. `source = 'timeline'` links (44,536 of
  100,050) are cross-reference events that can arrive days later; they are
  dropped by default and available with `--drop` left empty.
- **size is `x_`, not `f_`, and is never a model feature.** Size at open
  cannot be measured, because that needs to know which commits existed when
  the PR opened and there are no commit dates. So `x_commits_total`,
  `x_file_touches_total`, `x_additions_total`, `x_deletions_total` and
  `x_churn_total` cover the PR's *whole* history, including commits pushed in
  response to the review — which for this target is part of the label.
  `train.py` selects only `f_`/`s_`/`c_`, so they cannot reach a model by
  accident. They exist for the PR-size baseline alone, which therefore gets
  to see more than the candidate does. That is deliberate: a leak-free model
  that still beats a baseline allowed to cheat is a stronger result than a
  fair fight.
- **`s_` snapshot features** — stars, forks, follower counts. Recorded when
  AIDev was built, not when the PR opened, so they partly describe the future.
  Kept because repository popularity is genuinely visible to a reviewer,
  prefixed `s_` so they can be dropped with `--drop snapshot` and the number
  reported both ways.

Nothing from `pr_reviews`, `pr_review_comments` or `pr_comments` is a feature.
They are post-open: the label, or input to a different target.

## PR size is the baseline, and it is not free

The project's rules say every model must beat PR size. **Size exists in no
table we pull.** `pull_request` has no additions, deletions or changed-files
columns; neither does `pr_commits`. The only source is `pr_commit_details` —
12,116,310 rows carrying `patch`.

`dataset/src/pull_commit_size.py` reads 6 of its 14 columns, never `patch` and
never `filename`, and aggregates to one row per `(pr_id, sha)`:

```powershell
cd ..\dataset
uv run src/pull_commit_size.py
```

Until that exists, `train.py` prints **BASELINE MISSING** and `REPORT.md`
states that the binding comparison is unproven in that run. The run is still
useful; it is just not yet a claim.

## Outputs

```
data/labels.parquet                       one row per PR, both labels
data/features.parquet                     one row per PR, PR-open features
outputs/<label>_<population>/
  metrics.json                            every metric, plus the pin and feature list
  metrics.md                              the same as a markdown table
  predictions.parquet                     per test PR, per model, calibrated
  REPORT.md                               the three split schemes, calibration, per-agent
  audit_sample.csv                        stratified hand-audit sheet with PR URLs
```

## Results — first trained models, 23 Nov 2026

Strict label, later-in-time split. 16,762 test PRs, 9.84% base rate.
`histgb` is calibrated with isotonic regression on the validation split.

| model | PR-AUC | vs base | ROC-AUC | Brier | ECE | rec@10% | rec@20% |
|---|---|---|---|---|---|---|---|
| base rate | 0.0984 | 1.0x | 0.5000 | 0.0901 | 0.0371 | 10.2% | 21.3% |
| size (baseline) | 0.1510 | 1.5x | 0.6488 | 0.0865 | 0.0157 | 18.8% | 35.3% |
| logreg | 0.2103 | 2.1x | 0.6867 | 0.0840 | 0.0113 | 27.8% | 43.1% |
| **histgb** | **0.2571** | **2.6x** | **0.7401** | **0.0812** | **0.0104** | **30.2%** | **48.7%** |

**Reviewing the top 20% this flags catches 48.7% of the PRs that get sent
back**, against 21.3% for reviewing 20% at random. Calibration holds decile by
decile — predicted 0.012 against observed 0.016 in the lowest, 0.329 against
0.299 in the highest.

Transfer, PR-AUC against base rate: unseen organisation **2.5x**; held-out
agent between **1.7x** (Google_Jules) and **3.1x** (Cursor). `check_disjoint`
passed on every fold.

### Does it beat PR size?

| label | verdict |
|---|---|
| strict | **yes, on all 8 folds** |
| broad | **no — size wins on the 6 agent folds**, ties on time and org |

The broad result is a property of the comparison, not a weak model. Size is
`x_churn_total`, which covers *all* of a PR's commits because size-at-open
cannot be computed; the broad label is defined partly by post-review code
change. The baseline is therefore scoring against a label it partly contains,
while the model sees only PR-open information. **A fair size comparison on the
broad label needs size-at-open, so it needs commit dates, so it needs the
mined git history.** On the strict label, where the label is a reviewer's
button-press rather than a code change, the leak-free model wins everywhere.

### Not yet done

**The hand audit.** `outputs/*/audit_sample.csv` holds 60 rows each, 15 per
confusion quadrant, with the GitHub URL of every PR and blank `verdict` and
`why` columns. Until those are filled in, the label's precision is unknown,
and the project's own rule is that a clean-looking label with unknown
precision is not publishable.

## Measured feature coverage, and two things it revealed

From the build log (`uv run rework_risk/features.py` prints this every run):

| feature | missing | why |
|---|---|---|
| issue features | 85.5% | only ~15% of PRs carry a `source='body'` issue link |
| author account age, followers | 27.3% | **see below** |
| agent-in-repo history | 12.6% | first PR by that agent in that repo |
| author history | 11.5% | author's first PR in the dataset |
| repo history | 10.0% | no PR in that repo had closed yet |

**Copilot's author row in `all_user` exists but is empty.** `created_at`,
`followers` and `following` are NULL for it, and Copilot wrote 98,384 of the
361,296 PRs — which is exactly the 27.3%. So *whether the author features are
missing* is a perfect proxy for `agent = Copilot`. It is not leakage, because
the agent is a legitimate open-time feature and is already given as `c_agent`,
but it does mean those three features carry less author information than their
names suggest, and a tree that splits on their missingness has really split on
the agent.

**`body` is 682 MB uncompressed in three row groups**, measured with
`parquet_metadata()`. One row-group chunk is ~227 MB, which is why the text
features are computed in a narrow first pass that reads only `id`, `title` and
`body` and keeps nothing but the derived numbers. Without that split the build
needs well over 512 MB; with it, the whole feature build runs in 512 MB on a
machine with 0.8 GB free.

## Known limitations

- **The broad label is a proxy, not the definition.** Each of its three
  signals is partial: a force-push is only one way to revise a branch, and an
  anchor commit moving means the file changed, not necessarily that the
  reviewer's point was addressed. The label is reported beside the strict one
  precisely because neither is ground truth.
- **A revision with no formal change request, no force-push and no moved
  comment anchor is invisible.** An ordinary `git push` of a fixup commit
  leaves no dated trace in AIDev. The broad label therefore undercounts, and
  by an unmeasured amount — measuring it would need the mined git history.
- **Ties in `closed_at`** mean the cumulative history window can miss a PR
  that closed in the same second as another. The error is bounded by the tie
  group and never includes the PR's own outcome.
- **`file_touches` is not distinct files** — a file edited by two commits
  counts twice. Distinct files would need the `filename` column, which is
  deliberately never fetched.
- **No Anthropic or Devin reviewer exists in this data**, so a model's
  behaviour on those reviewers cannot be tested at all.
