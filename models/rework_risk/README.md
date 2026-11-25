# rework_risk — will this PR be sent back?

Target 3. Predicted **at the moment the PR opens**, from what a reviewer could
see then. No mining, no cloning: the label and every feature come from the
pinned AIDev tables.

```powershell
cd D:\GP\agent-pr-forecasting\models\rework_risk
uv sync
uv run run.py
```

## This folder is its own project

It has its own `pyproject.toml`, `uv.lock` and `.venv`, so its LightGBM pin is
its own business and no other model inherits it. The shared code arrives as an
editable path dependency on `../common`, which is why `from aidev_common import
config` works with no path juggling.

```powershell
uv sync                      # the model
uv sync --extra experiments  # + XGBoost, only experiments/ needs it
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

Two populations, and the base rate moves by nearly 4x between them:

- **`reviewed` (the default)** — the **95,888** PRs that a human other than the
  author reviewed. Base rate **12.08%** (11,580 sent back, 84,308 not).
- **`all`** — every one of the 361,296 PRs. Base rate **3.21%**.

The default is `reviewed`, because **a PR nobody reviewed is not a PR that
passed review — it is a PR with no recorded outcome.** Counting it as a
negative is the same error this project already documents for target 1, where
`bug_6m = 0` means "no fix found in 183 days", not "no bug".

The three exclusions, which have to add back up to the whole table:

| | PRs | why |
|---|---|---|
| nobody reviewed it at all | 205,538 | the outcome is **unobserved**, not negative |
| only a bot reviewed it | 52,707 | still no human verdict — and a bot's verdict is this project's *subject*, not its ground truth |
| the only human review was the author's own | 7,163 | self-correction, not a maintainer sending work back |
| **a human other than the author reviewed it** | **95,888** | **the population** |

205,538 + 52,707 + 103,051 = 361,296, and 103,051 − 7,163 = 95,888.

Training on all 361,296 would quietly change the question to *"will anyone
review this at all?"*, which is driven by whether the repository is still
alive. A model that scores well by spotting abandoned projects is no use to a
maintainer standing in front of their own queue.

`--population all` trains the other way, and `run.py --both-populations`
trains both so the cost of the choice is visible rather than argued about.

## Censoring

A PR opened a week before the data cutoff had a week in which to be sent back.
`--min-observation-days` (default 14) drops PRs too close to the cutoff, and
the run prints how many it dropped. PRs still open are **kept**, with the
caveat printed: "not sent back yet" is not "not sent back".

## Features — PR-open only

**50 dense features** in groups, plus the PR's own words. The primary model
hstacks a TF-IDF matrix of title and body (20,000 word 1–2 grams) beside the
dense columns; measured against the dense-only model that is **+0.0246 PR-AUC
[+0.0122, +0.0376]**, the largest single gain in this model. The dense
features that cost thought:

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

## Results — `lgbm_words`, 25 Nov 2026

Strict label, `reviewed` population, 50 dense features plus the PR's words,
isotonic calibration fitted on the validation split only. Later-in-time split,
16,762 test PRs, 9.84% base rate.

| model | PR-AUC | vs base | ROC-AUC | Brier | ECE | rec@10% | rec@20% |
|---|---|---|---|---|---|---|---|
| base rate | 0.0984 | 1.0x | 0.5000 | 0.0901 | 0.0371 | 10.2% | 21.3% |
| size (baseline) | 0.1510 | 1.5x | 0.6488 | 0.0865 | 0.0157 | 18.8% | 35.3% |
| logreg | 0.2318 | 2.4x | 0.6982 | 0.0831 | 0.0134 | 29.5% | 44.8% |
| histgb | 0.2567 | 2.6x | 0.7416 | 0.0811 | 0.0100 | 30.1% | 48.2% |
| **lgbm_words** | **0.2979** | **3.0x** | **0.7740** | **0.0784** | **0.0061** | **34.1%** | **52.9%** |

**The output is a probability, not a verdict.** The model does not catch
anything and it does not pick a threshold: where to cut depends on what a
missed problem costs against what a wasted review costs, which is the team's
business and not this model's. `REPORT.md` prints every cut with its
consequences — on this split, flag at 30% and you review 898 PRs of which
40.2% really were sent back; flag at 15% and you review 3,000 at 27.4%
precision, covering half of everything that was sent back.

Calibration holds decile by decile, ECE 0.0061, so a "37%" shown to a reviewer
means roughly 37 in 100.

### All eight folds, and the binding comparison

| fold | n | base | PR-AUC | lift | size | rec@20% | ECE |
|---|---|---|---|---|---|---|---|
| later in time | 16,762 | 9.84% | 0.2979 | 3.03x | 0.1510 | 52.9% | 0.0061 |
| unseen organisation | 21,003 | 11.91% | 0.3414 | 2.87x | 0.1896 | 52.6% | 0.0065 |
| held-out Copilot | 39,057 | 15.51% | 0.3936 | 2.54x | 0.2444 | 50.7% | 0.0357 |
| held-out Devin | 4,436 | 11.70% | 0.2883 | 2.46x | 0.1860 | 51.8% | 0.0390 |
| held-out Google_Jules | 676 | 12.87% | 0.2669 | 2.07x | 0.1516 | 36.8% | 0.0365 |
| held-out Claude_Code | 33,418 | 9.52% | 0.2114 | 2.22x | 0.1401 | 43.7% | 0.0167 |
| held-out Cursor | 1,944 | 5.92% | 0.1907 | 3.22x | 0.0997 | 51.3% | 0.0193 |
| held-out OpenAI_Codex | 4,275 | 8.35% | 0.1652 | 1.98x | 0.1203 | 43.7% | 0.0085 |

**It beats PR size on all eight**, and `check_disjoint` passed on every fold.
Lift never falls below 2x, even on an agent the model has never seen, so the
signal is not one agent's habits.

**Calibration degrades on an unseen agent** — ECE rises from 0.0061 to 0.0357
on held-out Copilot. The *ranking* transfers; the *probability* does not. A new
agent needs the calibrator refitted before the number on screen can be read as
a percentage.

### How the model was chosen, not assumed

Paired bootstrap, 2,000 resamples, the same resampled rows scored by both
models, so the interval is on the *difference* rather than on either score:

| change | delta PR-AUC | 95% interval | adopted |
|---|---|---|---|
| **+ the PR's words (TF-IDF)** | **+0.0246** | **[+0.0122, +0.0376]** | **yes** |
| **+ more capacity** | **+0.0073** | **[+0.0006, +0.0140]** | **yes** |
| XGBoost instead of histgb | +0.0062 | [−0.0023, +0.0146] | no — indistinguishable |
| LightGBM instead of histgb | +0.0061 | [−0.0018, +0.0143] | no — indistinguishable |
| random forest | +0.0069 | [−0.0028, +0.0172] | no — indistinguishable |
| three further tuning changes | +0.0034 | [−0.0027, +0.0099] | no |
| dropping zero-importance features | −0.0041 | — | no, it was worse |

**Which library barely matters; what you feed it does.** The negative results
are kept on purpose: character n-grams and separate title/body vectorizers did
nothing measurable. `experiments/choose_algorithm.py` and
`experiments/tune_hyperparams.py` reproduce every row.

Permutation importance by feature family: agent history +0.0848, repo history
+0.0662, writing +0.0593, popularity +0.0196, repository +0.0110, author
history +0.0099, author +0.0075, timing +0.0004, issues −0.0037.

### The broad label

These broad-label numbers are from the **earlier 39-feature run**;
`lgbm_words` has never been fitted on the broad label. `histgb` scored 0.3971
against a 26.00% base rate and the size baseline scored 0.3933, which looks
like a tie and is not a fair fight:

| label | verdict |
|---|---|
| strict | **yes, beats size on all 8 folds** |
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

From the build log (`uv run features.py` prints this every run):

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
