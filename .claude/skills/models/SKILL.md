---
name: models
description: Definition of the correction corpus and of every model in the project (unit, prediction moment, label, data, inputs, baselines, metrics), and the practice shared by all models. Use when building or reviewing the corpus, labels, features, training or evaluation.
---

# Models

Splits, metrics and account groups come from `core/`. Each model has one **unit** (what gets a score),
one **prediction moment** (the latest point its features may use) and one **label** (what it learns).
Every model learns from the **correction corpus** (below), never from its own copy of the corrections.
The label rules document `docs/labels.md` (PRF-18, once written) gives the exact rules and drop counts;
this skill is the summary.

## Prediction moments (`core.moments`, PRF-15)

- **Task moment:** the PR's `created_at`. Only the task is known: title, body, linked issues dated before
  it, the agent, the author, and the repository's history from earlier PRs. No code features.
- **First-code moment** (called "PR open" before 2026-12-06; decided 2026-11-26): the moment the PR first
  has code and is ready for review, not `created_at`:
  - PRs that opened as drafts (a `ready_for_review` with no `convert_to_draft` before it) with code before
    it was marked ready: the `ready_for_review` time (`ready_for_review`).
  - Drafts marked ready before any code: when the code arrives, as below (`code_after_ready_for_review`,
    counted apart).
  - PRs whose code arrives after open (nearly all Copilot "Initial plan" PRs): just before the
    `time_before` of the first commit with changed lines, excluding that bounding event (`code_after_open`).
  - Otherwise: `created_at` (`created_at`).
  - PRs with no upper bound (`no_upper_bound`, 194), or that never show code in `pr_commit_details`
    (`no_code`, 10,250), are excluded and counted.

  305,605 of 316,049 base-table PRs have a first-code moment; it differs from `created_at` for 100,342
  (31.7%; 82,800 of Copilot's 93,106). Counts per rule and agent: `core/README.md`. Code features count only
  the commits present at the moment (`moments.code_position`), never the snapshot size.
- Shared PR features at both moments are built once in `core.pr_features`
  (`data/interim/pr_features.parquet`). A model adds only its own features on top; it never rebuilds them.

## Interfaces and metrics

Every model exposes `predict(pr) -> Prediction(items: list[ScoredItem])`, where
`ScoredItem(id, score, drivers)`, from `core.prediction`. `score` is a probability in [0, 1]; `drivers` is a
tuple of `Driver(feature, contribution)`, the top `MAX_DRIVERS` SHAP contributions by absolute value, built
with `top_drivers`. The forecast returns one PR item (`id = "pr"`) plus one item per file; the AI-review
signal returns one item per AI-reviewer comment. The rules learner exposes `rules_for(repo)` instead of
`predict()`, in `models/rules/src/rules/predict.py`, so every model keeps the same scaffold.

The metrics named below are the functions in `core.metrics`, each returning
`MetricResult(value, n, n_positive)` (NaN when undefined, for example recall with no positive):
`precision_at_k` and `recall_at_k` (top-k), `pr_auc` (average precision), `roc_auc`, `calibration_error`
(expected calibration error over `CALIBRATION_BINS = 10` equal-width bins) and `effort_aware_recall`
(positives caught in the top-scored items within `EFFORT_BUDGET = 20%` of total effort; without an effort
column it is recall at the top 20% of items).

Thresholds marked "to confirm on data" are named constants with a starting value; check them against the
data before relying on them, and record the check in the README of the part that owns them.

## Correction corpus (`core/src/core/corpus/`, PRF-8, PRF-28 to 34)

- **Unit:** one correction: a time a person or a machine check told an agent to change its work in an
  AIDev-pop PR. One table, `data/interim/corrections.parquet`, built by `uv run python -m core.corpus`.
  Read it only with `core.corpus.load(sources=..., before=...)` or the DuckDB view from `register(con)`.
- **Human sources** (feasibility: 123,293 corrections in 38,386 PRs and 6,194 repositories):
  - `inline`: top-level human `pr_review_comments` (`in_reply_to_id IS NULL`), about 59,136; path and
    line range from the `diff_hunk` header, `original_commit_id` as the head.
  - `agent_mention`: human `pr_comments` that address the agent (`@copilot`, `@claude`, ...; one named
    constant) and ask for a change, about 56,139; pure thanks or approval texts dropped and counted.
  - `change_request`: human `pr_reviews` with `state = CHANGES_REQUESTED` and a non-empty body, about 8,018.
- **Extra sources:** `ai_acted` (AI-reviewer inline comments whose AI-review label is acted on; ignored
  ones are not rows) and `machine` (fix-lint / format / types / test commits and CI bot failure comments;
  18.0% of PRs have one; merge-from-main commits excluded). The rules learner can include or exclude
  `ai_acted` with one flag; it is evidence, never enough for a rule alone.
- **Columns:** `correction_id`, `source`, `pr_id`, `repo_id`, `agent`, `author`, `author_role`
  (`delegator` = the human who gave the agent the task, `independent`, or `unknown`), `created_at`,
  `commit_id`, `path`, `line_start`, `line_end`, `body`, `resolved`, `resolved_by_sha`, `resolve_rule`,
  `category`, `category_rule`, and for machine rows `machine_kind` and `tool`.
- **Delegator** (`corpus/delegator.py`): a PR opened by a human: its author. Opened by an agent account:
  the human in the earliest `assigned` / `review_requested` event, or the first human who `@`-mentions
  the agent before or at open; else the first human commenter; else unknown (to confirm on data).
- **Resolved** (`corpus/resolved.py`): line-level corrections are resolved if a later commit changed any
  line in their range ±`LINE_WINDOW = 3` of the same file (lines followed with `core.hunks`); PR-level
  ones if any later non-merge-from-main commit follows (`core.commits`). Ambiguous order: `resolved = null`,
  counted.
- **Category** (`corpus/category.py`): a transparent keyword tagger, first match wins in a fixed order:
  `tests`, `style_lint`, `naming`, `docs_comments`, `error_handling`, `types`, `dependencies`, `security`,
  `performance`, `api_design`, `scope_unrelated_change`, `logic_bug`, `build_ci`, `revert_simplify`,
  `question`, `other`. The companion refines it later; the tagger is its baseline.
- **Humans only** in the human sources: `core.accounts` group human. The PR's own agent replying in its
  PR is never a correction.
- **Checks:** a 50-row hand check per source; any source below 80% precision is flagged in `core/README.md`.
- **Risk:** 89% of human corrections are on Copilot PRs. Report Copilot and non-Copilot repositories
  separately wherever a result pools repositories.

## Rules learner (`models/rules/`, flagship, PRF-6, PRF-92 to 99, 103)

- Not a predictor: learns 10 to 15 rules per repository from the corrections humans keep repeating.
  Exposes `rules_for(repo: str, as_of: date | None = None) -> list[Rule]`.
- **Data:** human corpus sources before a cutoff T (`core.corpus.load(before=T)`), embeddings from
  `core.embeddings`, instruction files from `core.instruction_files` and the mined GitHub files
  (`core.github_files`: snapshots before the validation start, before the test start and at the cutoff;
  take the latest snapshot before T, never a later one. Symbolic links are already followed (`link_to`),
  but a file that only says `@AGENTS.md` imports another file: follow it when reading the rules. A
  snapshot is the latest default-branch commit by committer date, which can be a branch tip merged after
  T; `commit_after_until` in the counts checks the date, not the merge).
- **Recurrence first** (`recurrence.py`): Test A (share of corrections with a similar earlier one in
  another PR of the repository; feasibility 21.8%) and Test B (corrections after T matching one before T,
  vs a shuffled-repository control; feasibility 17.2% vs 0.5%, 25.0% with 100+ earlier corrections), at
  `core.config.EMBEDDING_SIMILARITY_THRESHOLD` = 0.4 (cosine over `core.embeddings` vectors, to confirm
  with a 50-pair hand check).
- **Groups** (`groups.py`): agglomerative clustering of embeddings, then split by file area (top directory
  or file type; PR-level corrections get area `*`). Deterministic for a fixed seed and input.
- **Selection** (`select.py`): keep a group spanning `MIN_PRS = 3` PRs, or `MIN_PRS_MULTI = 2` PRs from
  `MIN_AUTHORS = 2` people. Score = corrections in the group (corrections prevented), ties by recency then
  authors. Drop groups the repository's own instruction file already states. Keep the top
  `MAX_RULES = 15`, at least `MIN_RULES = 10` when available (to confirm on data).
- **Rule record** (`write.py`): `rule_id`, `text` (one imperative sentence, at most 25 words), `area`
  (glob), `category`, `route`, `evidence` (correction and PR counts, 3 example ids with links),
  `first_seen`, `last_seen`; `source = "cross_repo"` marks fallback rules (PRF-103) and `wording_source`
  (`companion` / `fallback`) is added when the companion rewords rules (PRF-59).
- **Routing:** `check` if the category is `style_lint`, `types`, `tests` or `build_ci` and the repository
  has a matching command; `path_rule` if the area is narrower than the repository; `agents_md` otherwise.
- **Small repositories** (`cross_repo.py`): groups repeating in at least `MIN_REPOS = 5` repositories,
  picked by language and file type.
- **Evaluation** (RQ1): learn at T, score on human corrections after T, in repositories with at least 20
  human corrections before T. Coverage (later corrections matched by a rule, same area) and precision
  (rules matching a later correction), per rule budget, category, agent and repository size. Second
  evaluation: agreement with the rules developers added to instruction files after T
  (`core.instruction_files.added_rules`; 13,249 merged PRs in 3,405 repositories change these files
  themselves). Plus 50 rules rated by two teammates.
- **Baselines (same rule budget):** the repository's own instruction file at T; the most common themes
  across all repositories; an LLM-generated rules file (at most 200 repositories, ask first); the 15 most
  recent corrections, ungrouped.
- **Claim:** prediction of later corrections only. Test C found no measurable drop after a rule is added
  (0.8% to 0.6%, n = 219, same as placebo), so the rules' effect is tested only in the replay pilot.

## Correction forecast (`models/forecast/`, PRF-9, PRF-35 to 42)

Replaces the old rework-risk and hot-spots models. Two questions.

**Whether (PR level).**
- **Unit:** each base-table PR seen by a human. **Prediction moments:** the task moment and the
  first-code moment (two models).
- **Label:** positive if at least one human correction from the corpus (`inline`, `agent_mention` or
  `change_request`) was followed by at least one new non-merge-from-main commit. Negative: at least one
  human review or human comment and no human correction.
- **Excluded (counted):** PRs never seen by a human; PRs whose only corrections were never followed by a
  commit; force-pushed PRs; PRs excluded by `core.moments`.
- **Variants (columns):** `label_strict` (a formal `CHANGES_REQUESTED` review followed by commits) and
  `label_with_ai` (acted-on AI corrections also count). Delegator and independent corrections are also
  reported apart.
- **Inputs:** shared PR features from `core.pr_features` at the moment (task text, agent, author,
  repository history; size and files only at first code, from commits present then), plus the
  repository's and author's past correction rate from `core.corpus.load(before=moment)`, past corrections
  on the touched files (first code only), a reduced task-text embedding (fit on train only), and the
  Claude model for Claude Code PRs.
- **Baselines:** agent only (per-agent train rate); the repository's past correction rate; PR size at
  first code; LLM judge on at most 200 PRs (ask first).
- **Metrics:** PR-AUC, ROC-AUC, calibration error, recall at top 20%, at both moments, per agent.

**Where (file level).**
- **Unit:** each file in the PR's cumulative diff (base to head) at the first-code moment, for PRs with
  at least `MIN_FILES = 2` files and a positive whether label (to confirm on data). No hunks.
- **Label:** positive if any human `inline` correction in the corpus points at that file in this PR, at
  any later time. PRs with only PR-level corrections keep their files as negatives and are counted.
- **Inputs:** lines added and deleted, file type, test file, generated or lockfile flag, depth, new file,
  share of the PR's change, the file's and directory's past correction count, past corrections of each
  category on the file.
- **Baselines:** biggest file first; the file's past correction count first.
- **Metrics:** recall and precision at top 1 and 3 files.

- **Interface:** `predict(pr)` (one `id = "pr"` item at the latest moment available, plus one item per
  file when code exists) and `predict_task(task) -> Prediction` (task-moment score from title, body,
  agent and repository, for the kit's routing policy).
- **Headline:** the agent alone reaches ROC-AUC 0.760 vs 0.824 with all features (feasibility), so report
  within-agent results and say plainly when the model does not beat the agent baseline.
- **Censoring:** time validation and test cover about 17 days each, so late corrections are missing in
  test; report the label rate per split.

## AI-review signal (`models/ai_comments/`, PRF-10, PRF-45 to 51, 86)

Renamed from AI-comment actionability. Not used to rank comments for reviewers.
- **Unit:** each deduplicated top-level inline comment from an AI reviewer (`core.accounts` group AI
  reviewer). **Prediction moment:** when the comment is posted.
- **Label:** acted on if a commit after the comment's `original_commit_id` changed any line in its range
  ±`LINE_WINDOW = 3` of the same file (lines followed with `core.hunks`; to confirm on data).
  High-confidence subset: "Apply suggestion(s) from code review" commits, or a later commit applying the
  suggestion text exactly. Comments whose PR got no later commit are not acted on, flagged
  `no_later_commit`. Ambiguous order: dropped and counted.
- **Uses:** acted-on comments become the corpus `ai_acted` source (the corpus reads
  `models/ai_comments/outputs/labels.parquet` through a path in `core.config`, never importing the model);
  the noise report (`noise.py`) gives the acted-on rate per AI reviewer and comment category per repository
  and suggests which categories to turn off (`NOISE_THRESHOLD`, `MIN_COMMENTS = 20`), as a file to copy.
- **Inputs:** which AI reviewer, severity words, has a suggestion block, length, category (corpus keyword
  tagger), reduced embedding (fit on train only), the code it points at, the reviewer's earlier comments
  on the PR, the reviewer's past acted-on rate in the repository, agent.
- **Baselines:** the reviewer's past acted-on rate; suggestions first; length; LLM judge on at most 200
  comments (ask first).
- **Metrics:** PR-AUC and calibration error per reviewer and agent, precision at top-k per PR; also tested
  with each main AI reviewer held out in turn.

## Companion checks (`companion/`, PRF-12)

Not a model in `models/`, but evaluated like one: tagging must reach Cohen's kappa ≥ 0.6 against 200
hand-labelled corrections, compared with the keyword tagger; worded rules must stay similar to their
cluster (`MIN_RULE_SIMILARITY`); explanations may use only the item's real drivers.

## Later-fix risk (`models/ai_debt/`, if time allows, PRF-7)

Moved out of the core on 2026-12-06: the hand check found only 59 of 183 MA-SZZ bug links correct.
Built only on a finished core, on the 314 already-mined repositories.
- **AI debt:** each merged PR, at the first-code moment; label: its added lines fixed or rewritten
  later (strict label `bug_6m` from `mining/src/build_labels.py`, MA-SZZ v4.5).
- **Escape risk:** each merged PR, just before merge; same label, plus how it was reviewed (events
  before `merged_at` only). Baseline: the AI-debt model at first code. Review signals are for
  prediction, never causal claims.
- **First step if attempted:** a label precision check on a fresh hand sample, then a model compared with
  PR size alone, reported honestly even if it does not beat it.

## Shared practice for every model
- Start from the rows of `core.base_table` (force-pushed PRs left out by default). Its size, commit count,
  state and close times are snapshot values that include commits pushed after review: use them for
  labels and row choice only. Size at a prediction moment comes from the commits present at that moment
  (`core.pr_features`), or it leaks the label. Do not build a private copy in a model.
- Corrections come only from `core.corpus`; a model never re-derives them from the raw tables.
- "What happened after a review or comment" comes only from `core.commits`. Prefer the commit id over
  time: review comments carry `original_commit_id` (the head when written; `commit_id` moves later), and
  with it the result is never ambiguous. By time, about half of reviews and review comments have a commit
  that is `ambiguous` (no dated event between push and review); PR comments almost never do (0.3%).
  Decide per label whether to drop ambiguous pairs and report how many. A reply's `original_commit_id`
  is its thread's first commit, not the head when the reply was written. Order check: 97.8% agreement on
  top-level review comments that are not ambiguous (`core/README.md`). `pr_reviews` rows have no commit
  id: use `core.commits.review_states` or the `review_heads` view, which places the 66.4% of reviews
  matched to their `reviewed` event by head position and the rest by `submitted_at`. Report how many
  reviews a label places by each.
- Use the splits from `core.splits` (`time_split`, `repository_split`, `agent_splits`) and join your rows to
  their PR ids; pass `split.name` to `core.tracking`. Time validation and test each cover only about 17
  days at the end of the data, so a label with an observation window is censored most in test; Google
  Jules has under 100 PRs in time validation and test. Sizes: `core/README.md`.
- The Claude model behind a Claude Code PR comes from `core.claude_model` (commit trailers: 95,645 of
  138,094 Claude Code PRs name a model, 3,477 are mixed). As a feature, use `claude_model_at_first_code`
  (commits present at the first-code moment); `claude_model` (all commits) is for descriptive scorecards
  only. Models are named only from 2025-12 on; before that nearly every trailer is `unspecified`, so
  compare models within 2025-12 to 2026-03.
- Check label quality by hand on about 50 cases before training; record the agreement rate.
- Report the label rate overall, per agent and per repository size; a model is only as good as its label.
- Error analysis on about 30 cases after evaluation: what the model gets wrong and why.
- Every scored item carries its top drivers (SHAP), so the companion can explain it.
