# Models and requirements

Every part the project has to build, what each one needs, and the steps to
build it. Source: `Agent PR Forecasting Scope and Brief.pdf` (18 Nov 2026,
9 pages).

Each number below is tagged:

- **[brief]** — stated in the PDF.
- **[measured]** — counted against the pinned dataset or the mined output. The
  query is named so it can be re-run.
- **[open]** — not decided yet. Decide before building the part that needs it.

`CLAUDE.md` holds the verified state of the mining pipeline. This file holds
the plan for everything that consumes it.

---

## 1. What the system is

We learn from what happened to real agent pull requests, and use it to set
coding agents up before they write code, decide where human review is needed
while a PR is open, and learn from outcomes afterwards. **[brief]**

**The system never** approves, blocks or merges PRs; never writes review
comments, code or fixes; never does single-PR checks that AI reviewers already
do (scope creep, description-versus-diff, test changes — those are *inputs*
only); never traces agent sessions live. Merge prediction and review-effort
prediction are **not targets** — prior work did them, and review effort is a
baseline only. **[brief]**

It forecasts, prioritises and explains, and every claim it makes is grounded in
a real outcome.

---

## 2. Rules that apply to every model

These are not per-model choices. Breaking one invalidates the result.

| Rule | Why |
|---|---|
| **A prediction uses only what was known at its moment** — PR open, or merge for escape risk. Everything later is label-only. **[brief]** | Anything else is leakage and the number is fiction. |
| **Splits are by time, by held-out repository and by held-out agent. Never random within a repository.** **[brief]** | Random splits let the same repo's conventions appear in train and test. |
| **Every model reports both** the later-in-time result and the unseen-repo/agent result. **[brief]** | One number alone hides which kind of generalisation failed. |
| **Every model must beat PR size.** Size reached AUC 0.933 in prior review-effort work. **[brief]** | Beating a majority-class guess proves nothing. |
| **Every label gets a hand audit**: ~200 PRs for AI debt, ~50 cases for each of the others. **[brief]** | Label noise is this project's largest known risk. |
| **Noisy labels with a stated precision are publishable; clean-looking labels with unknown precision are not.** | The SZZ audit is the precedent: 32.2% correct over 183 verdicts. |

### Leakage traps specific to this dataset

- `pr_reviews`, `pr_review_comments`, `pr_comments` are all **post-open**. They
  are labels or escape-risk inputs, never PR-open features.
- **A PR's commits cannot be dated at all. AIDev has no commit timestamps
  anywhere.** `pr_commits` and `pr_commit_details` have no date column, and
  `pr_timeline.created_at` is **NULL for every one of its 1,722,098
  `committed` events** and all 379,286 `reviewed` events — 2,101,384 nulls,
  confirmed in the upstream parquet's own column statistics. **[measured,
  23 Nov 2026]**

  This paragraph previously claimed the opposite and tagged it `[measured]`.
  It was not. Two consequences, both load-bearing:

  1. **"Commits at open" is unobservable**, so PR size cannot be measured as
     of PR open. Any size feature covers the whole PR including commits
     pushed in response to review — which, for rework risk, is the label.
     `models/rework_risk/` therefore prefixes size `x_`, keeps it out of
     every model's feature set, and uses it only for the required PR-size
     baseline. The baseline is allowed to see more than the candidate; a
     leak-free model that still beats it is the stronger claim.
  2. **Commit dates exist only in the mined git history** (`mining/`
     produces `commits.committed_at`), which covers 314 repositories, not
     25,402. Any target that genuinely needs commit timing needs mining.
- Repo-level aggregates (past merge rate, past comment density) must be
  computed from PRs **closed before** the current PR opened, or they leak.

---

## 3. The data

### Pin — never change it

```
repo      hao-li/AIDev-7.6M        <- v5. A SEPARATE HuggingFace repo, not a tag
pin       87c6c3b38ecaf4d689ac9d88c1905af44480aae7
recorded  mining/data/dataset_revision.txt
cutoff    31 March 2026
```

Upstream is marked WIP. On 2026-10-19 `main` moved `87c6c3b3` → `64b8ffa6` and
**deleted `pr_task_type.parquet`** within one afternoon. Any script that reads
the dataset must pin the commit and record it.

### Tables, and which parts need them

| Table | Rows **[measured]** | Needed by |
|---|---|---|
| `pull_request` | 361,296 | everything (361,296 total; 246,777 merged; 114,519 not merged) |
| `pr_timeline` | 6,515,552 | merge SHA, force-push, draft→open. **NOT commit timing — `created_at` is NULL for every `committed` event** |
| `pr_reviews` | 541,831 | rework risk, escape risk, scorecards, RQ1, RQ2 |
| `pr_review_comments` | 291,248 | hot-spots, actionability, rules files |
| `pr_comments` | 676,098 | rules files, conversation features |
| `pr_commits` | 1,718,829 | commit→PR mapping. No timestamps, and nothing else has them either |
| `related_issue` | 100,050 | delegation risk, ambiguity, RQ5 |
| `issue` | 72,664 | delegation risk, ambiguity, RQ5 |
| `repository` | 25,402 | repo features, splits |
| `all_user` | — | author features (no `user_type` column; use the review tables') |
| `pr_commit_details` | 12,116,310 | **avoid.** Carries `patch`; gigabytes. Never read unpruned |
| `pr_task_type` | 32,702 | RQ7 — **deleted upstream after our pin**, so only readable at the pin |

### Mined git history — current state **[measured]**

On HuggingFace at `agent-pr-forecasting/aidev-bug-mining` (private):

| | |
|---|---|
| repos uploaded | **314 of 500** |
| agent PRs covered | **15,151 of 21,033 (72.0%)** |
| shards complete | 1 (91/91), 4 (90/91), 5 (89/92), plus the pre-split 44 |
| shards missing | **2 (0/91) and 3 (0/91)** — not uploaded |
| tables per repo | 10 (`commits`, `commit_files`, `pr_landing`, `pr_commit_map`, `issues`, `bug_fixes`, `szz_links`, `szz_evidence`, `szz_fix_diffs`, `reverts`) |

**The mined data supports the strict AI-debt label today. It does not support
the main one** — see `mining/docs/REWRITE_LABEL_DECISION.md`. The pipeline only
`git blame`s commits it has already judged to be bug fixes, so later commits
that merely *rewrote* a PR's lines were never recorded. Re-mining is required,
costs ~5.6× the blame work, and needs re-cloning.

### Measured label pools

Run against the pin on 22 Nov 2026. These are the sizes you plan against.

| Target | Pool | **[measured]** |
|---|---|---|
| Rework risk, strict | PRs with a **human** `CHANGES_REQUESTED` | **11,580** |
| Rework risk | PRs reviewed by **anyone, bots included** | 155,758 |
| Rework risk | PRs reviewed by a **human** | 103,051 |
| Rework risk, population | ...excluding self-reviews | **95,888** |
| Hot-spots | PRs with a **human** inline comment | **24,963** |
| Hot-spots | human inline comments / (PR, file) pairs | 111,493 / **49,680** |
| AI-comment actionability | **bot** inline comments / PRs / (PR, file) pairs | **179,744** / 41,222 / 88,441 |
| AI debt, strict | agent PRs with mined history | 15,151 (72% of 21,033) |

**Correction, 23 Nov 2026.** The 155,758 figure counts PRs with *any* review,
and **100,236 of them were reviewed only by a bot**. A bot's verdict is this
project's subject, not its ground truth, so it cannot define the population.
Human-reviewed is **103,051**, falling to **95,888** once PRs whose only human
review is the author's own are excluded — 7,163 PRs. The strict label is
**11,580**, one below the earlier count, and the missing one is the single
self-review change request.

**So the base rate is 12.08%, not 7.4%.** The 7.4% came from dividing by the
any-review pool. Over all 361,296 PRs it is 3.21%.

Agent counts at the pin, which settle a discrepancy flagged in `CLAUDE.md`:
Claude_Code **172,597**, Copilot 98,384, OpenAI_Codex 62,731, Cursor 12,908,
Devin 11,219, Google_Jules 3,457. **The brief's "Claude Code first at ~173k"
is correct on v5** — the v4 ordering was the wrong one.

Review states, by reviewer type **[measured]**:

| state | Bot | User |
|---|---|---|
| COMMENTED | 241,474 | 163,287 |
| APPROVED | 4,868 | 105,958 |
| CHANGES_REQUESTED | 3,729 | **17,733** |
| DISMISSED | 936 | 3,754 |

Both pools grew as hoped from v4: rework risk 2,848 → 11,581 (**4.1×**),
hot-spots 8,558 → 24,963 (**2.9×**).

### Dataset gotchas that will bite a model

1. **`pr_review_comments` has no `pr_id`.** Join via
   `pr_reviews.pull_request_review_id`.
2. **The Copilot reviewer has two names**: `copilot-pull-request-reviewer[bot]`
   in `pr_reviews`, bare `Copilot` in `pr_review_comments`. Map reviewers to a
   **vendor family**, never by name.
3. **`copilot-swe-agent[bot]` is the writing agent, not a reviewer** — mostly
   the agent replying in its own PR.
4. **Use `user_type`** ("Bot"/"User"). Name heuristics are not authoritative.
5. **Repos get renamed between dataset versions.** `dotnet/aspire` (v4) is
   `microsoft/aspire` (v5).
6. **`repo_url` is an API URL**: `https://api.github.com/repos/owner/name`.
7. **No Anthropic reviewer and no Devin reviewer exist in this data.**
   Claude-on-Claude and Devin-on-Devin are untestable — state as a limitation.
8. **This machine has 7.7 GB RAM, usually ~0.3 GB free.** Prefer DuckDB with
   predicate pushdown over loading parquet into pandas. Cap DuckDB memory and
   set its temp directory, or a bad join silently writes tens of GB of spill.
9. **PR size exists in no table we pull.** `pull_request` has no `additions`,
   `deletions` or `changed_files`; neither does `pr_commits`. The only source
   is `pr_commit_details`, the 12,116,310-row table carrying `patch`. Since
   every model **must beat PR size**, that baseline is not free —
   `dataset/src/pull_commit_size.py` reads 6 of its 14 columns, never `patch`
   and never `filename`. **[measured]**
10. **`related_issue.source` splits 55,514 `body` / 44,536 `timeline`.** A
    `timeline` link is a cross-reference event that can be added days after
    the PR opened, so only `body` links are PR-open features. **[measured]**
11. **Copilot's `all_user` row exists but is empty** — `created_at`,
    `followers` and `following` are NULL. Copilot wrote 98,384 PRs, so the
    *missingness* of every author feature is a perfect proxy for
    `agent = Copilot`. **[measured]**
12. **`pull_request.body` is 682 MB uncompressed in 3 row groups.** One
    row-group chunk is ~227 MB, so any query that scans `body` alongside
    other work needs a large memory cap — or a narrow pass that reads `body`
    and keeps only the derived numbers. **[measured]**
13. **DuckDB's default connection is in-memory and cannot evict table data**,
    so `CREATE TEMP TABLE` must fit entirely inside `memory_limit`. Connect
    to a scratch database **file** and the buffer manager spills instead.

---

## 4. The parts

13 parts. **6 are Core** — what we commit to delivering. The rest are built
only if Core is on track; anything not built goes in the thesis as future work.
**[brief]**

### Status key

`not started` for all of them **except 4.3 rework risk, which is trained**
(`models/rework_risk/`). Strict label, later-in-time split, 16,762 test PRs at
a 9.84% base rate: calibrated gradient boosting reaches **PR-AUC 0.2571
(2.6x base), ROC-AUC 0.7401, ECE 0.0104, recall@20% 48.7%**, and beats the
PR-size baseline on **all 8 folds**. Unseen organisation 2.5x; every held-out
agent between 1.7x and 3.1x.

**Its hand audit has not been done.** 60-row sheets are written to
`models/rework_risk/outputs/*/audit_sample.csv`, 15 per confusion quadrant
with PR URLs and a blank `verdict` column. Label precision is unknown until
they are filled in — and this project's own rule is that a clean-looking
label with unknown precision is not publishable.

---

### 4.1 Rules files, always learning — **CORE**

*Before. Turn the corrections maintainers keep repeating into a short
instruction file the agent reads before its next task, ranked by how strongly
each correction links to later rework or debt.*

| | |
|---|---|
| Label | Repeated human corrections per repository **[brief]** |
| Source | AIDev review comments — no mining |
| Pool | 111,493 human inline comments over 24,963 PRs **[measured]** |
| Evaluation | Rules learned before a cutoff date cover a measurable share of the human corrections made after it **[brief]** |
| Baselines | Most frequent past comments; LLM-generated AGENTS.md **[brief]** |
| Depends on | nothing — buildable now |

**Steps**

1. Extract human inline comments per repo; drop bot comments by `user_type`.
2. Normalise comment text; cluster into recurring correction types per repo.
3. Rank clusters by how strongly each links to later rework or debt — needs the
   rework label (4.3) and ideally AI debt (4.4) to rank by outcome rather than
   by frequency. **This is the project's claimed difference from Qodo.**
4. Generate a short rules file per repo from the top-ranked clusters.
5. Split by cutoff date: learn on before, measure coverage on after.
6. Compare against the two baselines.

**Risk [brief]:** rules files are Core but their evaluation (rule tracking, RQ6)
is "if time allows" — so the Core feature could ship with no proof it works,
and generated instruction files are *known* not to help on their own (ICLR 2026
found AGENTS.md slightly lowered success and raised cost ~20%). **Mitigation:
keep a small coverage check inside the Core work.**

---

### 4.2 Hot-spots — **CORE**

*During. Which files and hunks will draw comments.*

| | |
|---|---|
| Label | A file or hunk got a **human** inline comment. Variant: also an AI comment that was acted on **[brief]** |
| Source | AIDev review comments — no mining |
| Unit | file first, then hunk |
| Pool | 24,963 PRs; 49,680 (PR, file) pairs **[measured]** |
| Evaluation | Top-k recall and precision, for files and for hunks, beat baselines **[brief]** |
| Baselines | Biggest file or hunk first; CodeReviewer score; LLM judge **[brief]** |
| Depends on | nothing — buildable now |

**Steps**

1. Build the candidate set: every file each PR touched. Needs per-PR file lists
   **without** `pr_commit_details` — resolve from `pr_commits` + the mined
   `commit_files`, or accept mining-dependence here. **[open]**
2. Mark positives from `pr_review_comments.path` joined through `pr_reviews`.
3. PR-open features only: path, extension, size of change, directory depth,
   file's past comment rate (from earlier PRs only), language, agent.
4. Rank files within a PR; evaluate top-k per PR, not globally.
5. Repeat at hunk level using `diff_hunk` / `original_position`.
6. Compare against the three baselines.

**Must not overclaim:** the label is where reviewers *commented* — reviewer
attention, not defect location. Say "where reviewers historically found
something worth saying". **[brief]**

---

### 4.3 Rework risk — **CORE**

*During. Will the PR be sent back.*

| | |
|---|---|
| Label | A reviewer asked for changes **and new code followed**. Strict: a formal change request **[brief]** |
| Source | AIDev reviews and commits — no mining |
| Pool | strict **11,580** PRs over a **95,888**-PR human-reviewed population — base rate **12.08%** **[measured]** |
| Evaluation | PR-AUC, ROC-AUC and calibration beat baselines, on **both** broad and strict labels **[brief]** |
| Baselines | PR size; published review-effort model; LLM judge **[brief]** |
| Depends on | nothing — **the best first build** |

**Steps**

1. Strict label: `pr_reviews.state = 'CHANGES_REQUESTED'` and
   `user_type = 'User'`, self-reviews excluded. **11,580** PRs. **[built]**
2. ~~Broad label: a human review at *T*, then a `committed` event with
   `created_at > T`~~ — **impossible, there are no commit timestamps.** Built
   instead from three pieces of evidence that *are* observable, each reported
   separately: **[measured]**

   | evidence | PRs in the population |
   |---|---|
   | formal human `CHANGES_REQUESTED` | 11,580 |
   | human inline comment whose anchor commit moved (`commit_id != original_commit_id`) | 14,280 |
   | `head_ref_force_pushed` dated after the first human review | 10,268 |
   | **union — the broad label** | **28,588 (29.81%)** |

   "Two or more human reviews" (40,551 PRs) is deliberately **not** used: two
   reviewers looking at one PR on the same day is not rework, and nothing in
   the data separates that from a real second round.
3. ~~Define the negative class explicitly~~ **decided, and overridable.**
   Default is PRs a **human** reviewed, self-reviews excluded: 95,888 PRs,
   base rate **12.08%**. `--population all` uses all 361,296 at 3.21%, and
   `run.py --both-populations` reports both. The default is the defensible
   one: a PR nobody reviewed is not a PR that passed review, it is a PR with
   no recorded outcome — the same trap as reading `bug_6m = 0` as "no bug".
   **[measured]**
4. PR-open features: title, body, agent, author, files/lines at open, repo
   history from PRs closed earlier, draft status, time of day, issue link.
5. Splits: time, held-out repo, held-out agent.
6. Train, calibrate, report PR-AUC + ROC-AUC + calibration on both labels.
7. Beat PR size. Hand-audit ~50 cases.

---

### 4.4 AI debt — **CORE**

*During. How much of the PR's code will be rewritten or fixed within 6 months.*

| | |
|---|---|
| Label | **Share of the PR's lines rewritten or fixed within 6 months.** Strict: verified bug fix **[brief]** |
| Source | Mined git history, MA-SZZ, **LLM link verifier** **[brief]** |
| Pool | strict: 15,151 agent PRs mined (72%) **[measured]** |
| Evaluation | PR-AUC and calibration beat baselines; **effort-aware recall** — debt caught when reviewing the top 20% flagged **[brief]** |
| Baselines | PR size; LLM judge **[brief]** |
| Depends on | **re-mining** for the main label; strict label ready now |
| Hand audit | ~200 PRs — the largest human cost in the project **[brief]** |

**Why the label changed [brief]:** *"about half of raw SZZ bug links are wrong
because the later commit is not really a bug fix. Rewriting the PR's lines
needs no bug judgement."* Matches the measurement here: hand-audited link
precision was 45.0% (v4.3) and 27.5% (v4.4) over 183 verdicts.

**Steps**

1. **Strict label now** from `szz_links` + `bug_fixes` over the 314 mined repos.
2. Answer the four label questions in `mining/docs/REWRITE_LABEL_DECISION.md`
   before re-mining: what counts as "rewritten", share of what denominator,
   whether the rewriter's identity is stored, whether a revert counts. **[open]**
3. Change `mine_repo.py` to blame every non-merge window commit touching an
   agent-PR file, not only bug-fix commits. ~5.6× blame work. **[measured]**
4. Re-mine 500 repos (~198 worker-hours, ~20 h wall clock each across five
   people). **[measured]**
5. Build the LLM link verifier over `szz_evidence` + `szz_fix_diffs` — both are
   already mined, so this needs no re-mining.
6. Train on the strict label meanwhile; swap in the main label when ready.
7. Hand-audit ~200 PRs **on the main label**, not the strict one — that audit is
   expensive and should not be spent twice.

---

### 4.5 AI-comment actionability — **CORE**

*During. Which AI-reviewer comments are worth acting on.*

| | |
|---|---|
| Label | A later commit changed the lines an AI comment pointed at. High confidence: an applied suggestion **[brief]** |
| Source | AIDev comments and commits — no mining |
| Pool | 179,744 bot inline comments over 41,222 PRs **[measured]** |
| Evaluation | Precision@k per PR and PR-AUC beat baselines, **including on a held-out AI reviewer** **[brief]** |
| Baselines | Reviewer's past acted-on rate; suggestions first; LLM judge **[brief]** |
| Depends on | nothing — buildable now |

**The originally planned label is dead.** It was `position IS NULL` +
`original_position NOT NULL`. Measured on v5: both columns are `int64` with
**zero nulls**, min 1, no zeros, no negatives. The signal is absent, not
sentinel-encoded. Untested replacement: `commit_id != original_commit_id`.
**[measured]**

**Steps**

1. Test `commit_id != original_commit_id` as the "lines changed after the
   comment" signal. If it fails too, fall back to diffing the commented hunk
   across subsequent commits. **[open — blocks this part]**
2. Detect applied suggestions (GitHub suggestion blocks in `body`) for the
   high-confidence tier.
3. Map reviewers to vendor families, not names (Copilot has two names).
4. Features known at comment time: comment text, hunk, path, reviewer family,
   PR context, reviewer's past acted-on rate.
5. Evaluate precision@k within each PR, plus a held-out AI reviewer.

---

### 4.6 Escape risk at merge — **CORE**

*During. Re-score debt at merge using how the PR was reviewed.*

| | |
|---|---|
| Label | Same as AI debt, predicted at **merge** time with review signals added **[brief]** |
| Source | Mined history plus AIDev reviews |
| Evaluation | Must **beat the PR-open AI-debt model**, showing review signals add information **[brief]** |
| Baseline | The AI-debt model at PR open **[brief]** |
| Depends on | 4.4 |

**Steps**

1. Take the AI-debt label and model.
2. Add merge-time review features: number and type of reviews, reviewer family,
   time to approve, comment count, whether any human commented, force-pushes.
3. Train at the merge moment; compare directly against AI debt at PR open.
4. Backs **RQ2** (do quick or comment-free approvals let more through).

**Risk [brief]:** escape risk **mixes cause and effect** — reviewers look harder
at risky PRs. Use it for prediction only; never claim reviewing causes problems.

---

### 4.7 Companion SLM — **CORE**

*Across. A small self-hostable language model that explains every score, rule
and scorecard.*

| | |
|---|---|
| Requirement | **Every claim it makes must match a real driver** **[brief]** |
| Evaluation | Every claim passes the reason check; fine-tuned version compared with the prompted version and the teacher on faithfulness, clarity and speed **[brief]** |
| Baseline | Prompted small model **[brief]** |
| Depends on | at least one trained model to explain |

**Steps**

1. Define the "reason check": a claim is valid only if it names a feature that
   actually drove the prediction.
2. Prompted baseline over model outputs + feature attributions.
3. Build a teacher-generated explanation set; fine-tune the small model.
4. Score faithfulness, clarity and speed against prompted and teacher.

---

### 4.8 World view, retuned — **CORE**

*Across. Each repository as a world, each PR as a character, retuned to show
debt and rule health.*

| | |
|---|---|
| Change from proposal | Was "PRs as characters"; now retuned to show debt and rule health per repository **[brief]** |
| Depends on | 4.1 (rule health) and 4.4 (debt) |

**Steps**

1. Decide what maps to what: repo → world, PR → character, debt → ?, rule
   health → ? **[open]**
2. Aggregate debt and rule health per repository.
3. Build the visualisation over real model output, not mock data.

---

### 4.9–4.13 If time allows

Built only if Core is on track. Anything not built goes in the thesis as future
work. **[brief]**

| # | Part | Stage | Label / data | Depends on |
|---|---|---|---|---|
| 4.9 | **Delegation risk and agent picker** | Before | Issue text → PR outcome | 4.3, 4.4; backs RQ5, RQ7 |
| 4.10 | **Ambiguity detection** | Before | Run a few cheap attempts, ask the task author where they disagree | issue/`related_issue` |
| 4.11 | **Auto-merge policy** | During | Turns escape risk into a threshold with a guaranteed error rate | 4.6 |
| 4.12 | **Rule tracking** | After | Do the rules reduce repeat corrections | 4.1; backs RQ6 |
| 4.13 | **Scorecards** for agents and AI reviewers | After | Rate each by real outcomes | 4.4, 4.6; backs RQ1 |
| 4.14 | **Repo debt map** | After | Where agent code piles up and who fixes it | 4.4; backs RQ3 |
| 4.15 | **Known agent mistakes** | After | Recurring failures per agent across repos | 4.1, 4.4; backs RQ7 |
| 4.16 | **Agent conflict management** | Across | Warn when agents touch the same files at the same time | `pr_commits`, timeline |

**Delegation risk risk [brief]:** prior work found size drives predictions, and
size is unknown before code exists. **Plan: a two-week feasibility check on
issue-only features before building it.**

---

## 5. Research questions

**All research is "if time allows."** Each question backs a part, so answering
it also proves that part works. **[brief]**

| RQ | Question | Role | Backs |
|---|---|---|---|
| **RQ1** | Do AI reviewers do worse on code from their own company's agent than on code from other agents? | **Main** | Scorecards |
| **RQ2** | Do quick or comment-free human approvals let more problems through? | **Main** | Escape risk |
| **RQ6** | Do rules learned from repeated human corrections predict the corrections reviewers make later? | **Main** | Rules files, rule tracking |
| RQ3 | When agent code needs fixing, who fixes it, and does agent-fixed agent code build up more debt? | Supporting | Repo debt map |
| RQ5 | Does how a task is written predict how the agent PR turns out? | Supporting | Delegation risk |
| RQ7 | Do different agents fail on the same kinds of tasks? | Supporting | Agent picker, known mistakes |
| RQ4 | Does a debt model trained on human-written code work on agent PRs? | Stretch | Generalisation |

**RQ1 and RQ2 close what two 2026 studies left open**: the ESEM 2026 AI-to-AI
review study mapped who reviews whom but not whether it works; the habituation
study found rising rubber-stamping but did not link it to defects. **[brief]**

**The biggest structural risk in the brief [brief]:** research is all optional,
but *"a thesis without them is a system with no findings."* Plan: confirm with
Dr. Mahmoud Khalil; **if needed, make RQ1 Core.** This is a decision to take
early, not late — RQ3 needs the rewriter's identity stored during mining, so
"optional" research still constrains the mining schema.

---

## 6. Risks

From the brief, plus what has been measured since.

| Risk | Effect | Plan |
|---|---|---|
| Research is all optional | A system with no findings | Confirm with Dr. Mahmoud Khalil; make RQ1 Core if needed |
| Rules files Core, evaluation optional | No proof the Core feature works | Keep a coverage check inside Core |
| Rules mining is not unique (Qodo) | Contribution questioned | Ours: ranked by outcome, kept short, checked against later corrections |
| **Raw SZZ links ~half wrong** | Noisy debt and escape-risk labels | Rewritten-lines label as main; LLM-verified bug as strict; **report both** |
| Delegation risk may be weak | Wasted build | Two-week feasibility check on issue-only features first |
| Selection bias | Only tasks someone gave an agent | State as a limitation |
| Escape risk mixes cause and effect | Wrong causal claim | Prediction only |
| Scope is large for five people | Core slips | Core first; every optional part waits |
| Recent papers are preprints | Citation risk | Re-check each link and venue before citing |
| **Mining is 72% done and the main label needs a re-mine** **[measured]** | AI debt and escape risk blocked on it | Train on strict now; re-mine in background |
| **Shards 2 and 3 have uploaded nothing** **[measured]** | 182 repos, 5,738 PRs missing | Ask whether they mined but did not upload — may be one command |

---

## 7. Build order and branches

Dependency-driven. Each line is one branch off `main`.

| Order | Branch | Part | Why here |
|---|---|---|---|
| 1 | `dataset-download` | Pull the pinned AIDev tables to local parquet | Everything needs it; nothing else can start |
| 2 | `features-and-splits` | Shared PR-open feature builder + time/repo/agent splits | Every model reuses it; building it twice is the main duplication risk |
| 3 | `model-rework-risk` | 4.3 | Simplest Core model, PR-level, 11,581 positives, no mining |
| 4 | `model-hotspots` | 4.2 | File-level; reuses the harness |
| 5 | `model-actionability` | 4.5 | Needs the dead-label replacement tested first |
| 6 | `rules-files` | 4.1 | Ranking needs 4.3's label to rank by outcome |
| 7 | `model-ai-debt-strict` | 4.4 strict | Uses the 314 mined repos as they are |
| 8 | `mining-rewrite-label` | 4.4 main | Re-mine; runs in parallel with 3–7 |
| 9 | `model-escape-risk` | 4.6 | Needs 4.4 |
| 10 | `companion-slm` | 4.7 | Needs something to explain |
| 11 | `world-view` | 4.8 | Needs 4.1 and 4.4 |

**Parallel-safe:** 3, 4, 5 and 6 touch different label builders once 2 exists.
8 is mining work and blocks nothing else.

### Start here

**Branch 1 — `dataset-download`.** Pull `pull_request`, `repository`,
`pr_reviews`, `pr_review_comments`, `pr_comments`, `pr_commits`,
`related_issue`, `issue`, `all_user`, and `pr_timeline` filtered to the events
that matter, into local parquet. **Never pull `pr_commit_details`.** Record the
pin and fail loudly if it does not match `mining/data/dataset_revision.txt`.

---

## 8. Open decisions

Each one blocks the part named. Settle them before building it, not during.

| # | Decision | Blocks |
|---|---|---|
| 1 | What counts as "rewritten": delete, modify, reindent? Blank/comment lines? | 4.4 re-mine |
| 2 | Share of **what** denominator: all added lines, or code lines only? | 4.4 re-mine |
| 3 | Is the rewriter's identity stored per rewrite? **RQ3 needs it** | 4.4 re-mine |
| 4 | Does a revert count as a rewrite? | 4.4 re-mine |
| 5 | Rework risk negative class: reviewed-not-sent-back, or all PRs? | 4.3 |
| 6 | Does `commit_id != original_commit_id` work as the actionability signal? | 4.5 |
| 7 | Per-PR file lists without `pr_commit_details` — from `pr_commits` + mined `commit_files`, or accept mining-dependence? | 4.2 |
| 8 | **500 repos or the brief's ~1,000?** Re-sharding twice is worse than deciding once | 4.4 re-mine |
| 9 | World-view mapping: what represents debt and rule health? | 4.8 |
| 10 | Is RQ1 Core? | thesis structure |

---

## 9. Honest limitations for the thesis

- **SZZ labels are noisy**: 27.5–45.0% measured here, ~50% in published work.
  Report the number.
- **`bug_6m = 0` means "no fix found in 183 days", not "no bug."**
- **`git blame` misattributes** across reformatting and moves. MA-SZZ's
  meta-change skipping and `-w -M` reduce this, not eliminate it.
- **Bug-fix detection from commit messages is a heuristic.** The `bug_issue`
  tier is stronger; `fix_message` is not ground truth.
- **The 183-day window is a choice.** PRs merged near the 31 March 2026 cutoff
  have less observation time; check and report the bias.
- **`MAX_PRS_PER_FIX = 5` and `MAX_REPO_MB = 1500` are arbitrary** and exclude
  real data. Report both, and report what the deferred repos were.
- **No Anthropic or Devin reviewer exists.** Two natural experiments are
  impossible.
- **One repo is permanently unmineable**: `dvlin-dev/moryflow` was deleted or
  made private upstream.
- **Hot-spots measure reviewer attention, not defect location.**
- **Selection bias**: we only see tasks someone chose to give an agent.
