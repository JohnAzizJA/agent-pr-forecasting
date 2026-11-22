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
| Definition | a human submitted a formal `CHANGES_REQUESTED` review | a human reviewed, then new commits appeared on the PR before it closed |
| Pool | **11,581** PRs | built from `pr_timeline` |
| Needs | `pull_request`, `pr_reviews` | **+ `pr_timeline`** |
| Character | unambiguous, and rare — most projects never press the button | what "sent back" actually looks like on GitHub |

Both are reported. They disagree, and which one a reader finds convincing is
not something this project gets to decide for them.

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
- **size at open** — commits, file touches, additions and deletions, counted
  over only those commits whose `pr_timeline` `committed` event is at or
  before the PR's open time. Needs both `pr_timeline` and `pr_commit_size`.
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

- **`pr_timeline`'s `committed` timestamp is the git commit date, not the push
  date.** A commit written before a review but pushed after it reads as
  pre-open. This makes the broad label mildly conservative and slightly
  inflates "size at open".
- **Ties in `closed_at`** mean the cumulative history window can miss a PR
  that closed in the same second as another. The error is bounded by the tie
  group and never includes the PR's own outcome.
- **`file_touches` is not distinct files** — a file edited by two commits
  counts twice. Distinct files would need the `filename` column, which is
  deliberately never fetched.
- **No Anthropic or Devin reviewer exists in this data**, so a model's
  behaviour on those reviewers cannot be tested at all.
