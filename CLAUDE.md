# AI Code Review Companion — project context

Graduation project. Predict how AI-agent pull requests will fare, and where
their problems are, from the public AIDev dataset. The tool **triages and
explains**; it never approves, blocks, or replaces the reviewer.

This file is the verified state of the project. Everything here was read off
disk or measured. Where a number is unknown it says so.

How to run the pipeline: `mining/README.md`; to split it across the
five of us, `mining/docs/DISTRIBUTED_MINING.md`.
The v4.4 scripts and the earlier handoff/migration notes were removed once
superseded; `git log` has them if a comparison is ever needed.

---

## Status in one paragraph

Two targets have code. **Target 1** (post-merge bug risk) has a working
mining pipeline: repos are selected from HuggingFace with DuckDB, cloned, mined
with **MA-SZZ**, and turned into a `bug_6m` label. A 500-repo run is **in
progress**, and its hand-audited label precision is the project's main open
problem. **Target 3** (rework risk) is **trained and evaluated** from the
pinned tables alone, no mining: PR-AUC **0.2979** against a 9.84% base rate on
a later-in-time split, beating the mandated PR-size baseline on all 8 folds.
Its 60-row hand audit is **not filled in**, so that label's precision is
unknown and no claim from it is publishable yet. Targets 2, 4 and 5 have no
code.

---

## Dataset

```
repo      hao-li/AIDev-7.6M        <- v5. A SEPARATE HuggingFace repo, not a tag
pin       87c6c3b38ecaf4d689ac9d88c1905af44480aae7
recorded  data/dataset_revision.txt
cutoff    31 March 2026
status    marked WIP upstream
```

**Never un-pin this.** v5 is published as its own repository. The older
`hao-li/AIDev` has tags `v0.1`, `v3`, `v4` and branches `main`, `pr/5` — there
is no `v5` tag, and `pr/5` is a discussion branch, not a version. Scripts that
asked "which revision of `hao-li/AIDev`?" silently answered v4 and the project
measured the wrong data for weeks. Separately, on 2026-10-19 `main` moved
`87c6c3b3` → `64b8ffa6` and **deleted `pr_task_type.parquet`** (14 subsets →
13) within one afternoon. `select_targets.py` pins the commit and writes it to
`data/dataset_revision.txt`.

### Tables at the pin

| Table | Rows | Notes |
|---|---|---|
| `pull_request` | **361,296** | the working table; 246,777 merged |
| `pr_timeline` | 6,515,552 | `event='merged'` → `commit_id` = the merge SHA |
| `pr_commit_details` | 12,116,310 | carries `patch`; never read unpruned |
| `pr_commits` | 1,718,829 | no timestamps |
| `pr_comments` | 676,098 | conversation comments |
| `pr_reviews` | 541,831 | has `pr_id` **and** `pull_request_review_id` |
| `pr_review_comments` | 291,248 | inline comments; still no `pr_id` |
| `related_issue` | 100,050 | `pr_id`, `issue_id`, `source` — 70,335 distinct PRs |
| `issue` | 72,664 | issue bodies |
| `pr_task_type` | 32,702 | `type`, `reason`, `confidence`; **deleted upstream after the pin** |
| `repository` | 25,402 | |
| `user` | *absent* | retired in v5; use `all_user` |

Merged PRs **246,777**, closed-unmerged ~85,600.

**The merge commit is recorded, not guessed.** 245,758 of 246,777 merged PRs
(99.6%) have a 40-char merge SHA in `pr_timeline`. Measured over 14,052 PRs in
11 repos: **95.9% located**, 95.4% by the recorded SHA, 0.4% by the `(#N)`
fallback. And on 1,919 PRs where both the recorded SHA and the `(#N)` guess
answered, **they named the same commit 100% of the time, zero disagreements** —
so the fallback is validated, not merely tolerated. On v4 (no timeline) the
split was 19.6% SHA / 68.6% squash at 88.2% overall.

### The brief was right once pointed at v5

| Brief claimed | Measured | |
|---|---|---|
| 361k PRs | **361,296** | exact |
| ~247k merged | **246,777** | exact |
| 3.0M timeline events | 6,515,552 | 2× better |
| 6.1M per-file changes | 12,116,310 | 2× bigger |
| ~38k PRs with a linked issue | 70,335 | 1.9× better |

Still unverified or wrong in the brief: **per-agent counts and ordering** (on
v4, Codex was largest and Claude Code second-smallest; the brief puts Claude
Code first at 173k — not a scale difference, so one is wrong);
**"force-pushed PRs (~3%) are excluded"** (name the detection method or drop
it); **"verified by querying the dataset"** (only write it once true).

### Known absences — state as limitations

- **No Anthropic reviewer and no Devin reviewer exist in this data.**
  Claude-on-Claude and Devin-on-Devin are untestable.
- AI reviewers write about as many inline comments as humans do. This is the
  empirical justification for the project and belongs in the intro.

---

## The prediction targets

| # | Target | Unit | Label source | Needs a clone? | Status |
|---|---|---|---|---|---|
| 1 | Post-merge bug risk | merged PR | MA-SZZ: later bug fixes blamed back | **Yes** | **implemented** |
| 2 | Review hot-spots | file, then hunk | human inline comment location | No | not started |
| 3 | Rework risk | PR | human `CHANGES_REQUESTED` (strict); evidence of revision after a human review (broad) | No | **trained**; hand audit outstanding |
| 4 | AI-comment actionability | AI comment | the commented code later changed | No | **label is dead, see below** |
| 5 | Will it merge at all? | PR | `merged_at` null or not | No | not started; free |

Targets stay independent — no model consumes another's output.

**Target 4's intended label does not exist.** It was to be `position IS NULL` +
`original_position NOT NULL`. Measured on v5: both columns are `int64` with
**zero nulls**, min 1, no zeros, no negatives. The signal is absent, not
sentinel-encoded. Untested replacement: `commit_id != original_commit_id`.

**Target 2 must not overclaim.** The label is where reviewers *commented* —
reviewer attention, not defect location. Say "where reviewers historically
found something worth saying."

---

## The target-1 pipeline

`mining/` — run with the **venv interpreter**, not bare `python`.

| Script | Does |
|---|---|
| `select_targets.py` | DuckDB over pinned HF parquet → `mining_targets.parquet`, `pilot_repos.csv`, `pr_commits.parquet`, `dataset_revision.txt`. Seeded random repo sample (`setseed 0.42`), 10–300 merged agent PRs per repo |
| `run.py` | parallel + resumable. Appends `data/manifest.jsonl`; skips repos whose last status is `ok` |
| `mine_repo.py` | one repo: clone → `commits`/`commit_files`/`pr_landing`/`pr_commit_map`/`issues`/`bug_fixes` → SZZ → parquet |
| `ma_szz.py` | the blame algorithm |
| `build_labels.py` | mined tables → `post_merge.parquet` + `link_audit.parquet` |
| `run_all.py` | checks → select → mine → label → summary + 3 hand-check CSVs |
| `main.py` | dead stub |

### The label

`bug_6m = 1` when a counted bug fix lands **> merged_at and ≤ merged_at + 183
days** and blames lines back to the PR's landed commit. Also
`bug_6m_strict` (`bug_issue` evidence only), `bug_6m_v44` (v4.4 rules, for
comparison), `days_to_first_fix`, `reverted`, `match_method`.

**A PR that could not be located produces no row at all** — it must never
become a silent negative.

### Why MA-SZZ and not plain blame

MA-SZZ (da Costa et al., IEEE TSE 2017), following pySZZ (Rosa et al., ICSE
2021). Per fix: take the lines it **deleted or modified** (not added), drop
blank and comment-only lines, `git blame -w -M` them in the fix's parent, then
**iteratively re-blame excluding meta-changes** (merge commits, renames/copies,
mode changes) via `--ignore-rev`, up to 5 rounds.

**Validated against pySZZ v2 on `SciML/Optimization.jl`: identical agent-PR
blame on all 30 agent-relevant fixes.**

Documented deviations: non-code files are not blamed; **no `max_change_size`
filter** (pySZZ drops candidates touching >20 files, which would systematically
exempt large agent PRs — the population under study). Note that v4.5 re-adds a
size limit on the **fix** side (`LARGE_FIX`), which is not a contradiction:
large *fixes* proved to be noise, large *inducing PRs* are the subject.

### Evidence tiers

- `bug_issue` — the fix closed an issue carrying a bug-ish label, found via
  **GitHub GraphQL** (`BUG_LABEL = bug|regression|defect`, then
  `timelineItems(CLOSED_EVENT)` for the closing commit or PR merge commit).
  Stronger.
- `fix_message` — the subject matches `FIX_MSG` and **none** of five negative
  rules fire: `NON_FIX_TYPE`, `COSMETIC`, `NON_BUG_FIX`, `NON_BUG_SCOPE`,
  `BARE_FIX`. The rejecting rule is recorded in `bug_fixes.filtered_by`;
  rejected fixes are still mined and SZZ-traced (SZZ cannot be re-run without
  re-cloning) but never counted.

### Speedups and guards

- **`szz_needed`** — blame only fixes touching a code file an agent PR changed
  within `WINDOW_DAYS` before. Others cannot produce a label, so they are never
  opened. `agent_file_times` is also keyed by basename so matching survives
  directory moves.
- **`MAX_REPO_MB = 1500`** — repos larger than this are **deferred** via a
  cheap GitHub API size check instead of a 3600 s clone timeout. Override with
  `MINE_LARGE=1` for a separate one-worker run. (`OpenAgentsInc/openagents` is
  3,991 MB and burned 5,671 s before this existed.)
- **`MAX_PRS_PER_FIX = 5`** — a fix blaming more agent PRs than this is tangled
  and dropped.
- **`MAX_DIFF_CHARS = 50000`** — v4.4 used 6,000 and that hid every blamed line
  in ~9% of links.

---

## Results

### Mining run (in progress)

500 repos selected. As of the last check: **16 ok · 4 failed · 2 deferred**.
First 12 averaged 12.5 min each but were the largest (208–292 agent PRs);
the remaining have a median of 23, so expect faster. Harvested so far:
4,826 bug issues, 6,138 agent links.

### Repo screening (earlier, v5)

16,588 repos → **937 eligible** after dropping 4,027 as agent-spam (one agent,
~100% merge rate, no review), 586 docs/content, 916 non-code. On v4 only 126
were eligible. The current `select_targets.py` uses a **seeded random sample**
instead, which is more defensible for population estimates — but it does not
apply the spam filter, so that trade is worth stating.

### The hand audit — the number that matters

`mining/hand_verdicts.csv`, **183 verdicts, 34 repos, 124 PRs**:

| Source | n | correct | borderline | wrong | correct % |
|---|---|---|---|---|---|
| `check1_v43_link` | 40 | 18 | 5 | 17 | **45.0%** |
| `check2_v44_link` | 40 | 11 | 5 | 24 | **27.5%** |
| `check3_version_comparison_pair` | 103 | 30 | 14 | 59 | 29.1% |
| **all** | **183** | **59** | **24** | **100** | **32.2%** |

- Published SZZ precision is ~50%. v4.3 at 45.0% sits in range. Noisy labels
  with a **stated** precision are publishable; clean-looking labels with
  unknown precision are not.
- **v4.4 scored worse than v4.3 (27.5% vs 45.0%).** It added filters and
  precision fell. **This is the most important open question in the project.**
  40 per version is small (95% CI on 45% of 40 is roughly ±15 points), so it
  may be noise — audit more before trusting either figure.
- `check3` is **not** a precision estimate: "version comparison pair" means
  links where v4.3 and v4.4 disagree, a deliberately adversarial sample. Only
  `check1`/`check2` are per-version link precision.
- `bug_6m_strict` has **never been separately audited.** It should be — it is
  the tier expected to be most precise.

### v4.5 response to the audit

`build_labels.py` now applies **11 rules** (v4.4's 4 plus 7 new), each written
against an audit finding, and records the first rule that drops each link in
`link_audit.parquet.dropped_by`. `bug_6m_v44` is kept side by side.

New rules: `MERGE_FIX`, `LARGE_FIX`, `MANIFEST_PATH`, `NON_BUG_SUBJECT`,
`WEAK_BUG_LABEL`, `TRIVIAL_LINES`, `ONE_LINE_OF_MANY`.

Strongest single finding: **`LARGE_FIX` — 0 correct of 17 audited links from
fixes touching >20 files.** Every one was wrong.

### Pilot on v4 (archived, superseded)

3 repos, 8 min: 1,171 labelled PRs, 210 bug-inducing (17.9%) — a healthy class
balance. By agent: Copilot 709 PRs/14.2% · Devin 433/22.9% · Claude Code
24/41.7% · Codex 5/0%. **That agent mix is badly skewed** — Codex is the
largest agent in reality and had 5 PRs. Fix before any per-agent claim.

---

## How to run

**Use the venv.** Bare `python` is `D:\python\python.exe` and lacks duckdb,
pyarrow and pydriller; `mining\.venv\Scripts\python.exe` has all five.

```powershell
cd D:\GP\agent-pr-forecasting\mining
$env:GITHUB_TOKENS="ghp_real1,ghp_real2,ghp_real3"   # REAL tokens
$env:CLONE_DIR="..\clones"
cmd /c ".venv\Scripts\python.exe run_all.py --skip-select --workers 4 > run_log.txt 2>&1"
```

Track from a **second** terminal — the log is created by the run, so it does
not exist until then:

```powershell
Get-Content D:\GP\agent-pr-forecasting\mining\run_log.txt -Wait -Tail 20
```

Alive-or-not: `data/manifest.jsonl` gains one line per repo. A quiet log during
a clone is normal.

Resume after any interruption: the same command. `done_ids()` skips only
`status == "ok"`, so **`failed` and `deferred` repos are retried automatically**.

---

## Gotchas — do not rediscover these

1. **Use the venv interpreter.** `run_all.py` launches children with
   `sys.executable`, so naming the venv python once is enough.
2. **Environment variables die with the shell.** `GITHUB_TOKENS` and
   `CLONE_DIR` must be set in the same window that launches the run.
3. **`ghp_aaa,ghp_bbb,ghp_ccc` are placeholders.** The setup check only counts
   comma-separated strings and prints "ok 3 tokens" for nonsense. Fake tokens
   401, `fetch_bug_issues` fails, and **mining continues silently** with
   `issue_status: failed` — producing a split dataset where some repos have
   bug-labelled issues and others do not. Verify with a real API call.
4. **`curl 92 ... CANCEL (err 8)` on clone = git over HTTP/2.** Fixed globally:
   `http.version HTTP/1.1`, `http.postBuffer 524288000`,
   `http.lowSpeedLimit 1000`, `http.lowSpeedTime 300`. Four repos failed this
   way before the fix; none after. Concurrent clones saturating the uplink are
   the other half — drop to `--workers 2` if it returns.
5. **PowerShell**: `python x.py > out.txt 2>&1` throws a spurious
   `NativeCommandError`. Wrap in `cmd /c`.
6. **Windows cannot delete a git repo normally.** Pack files are read-only;
   `rmtree` raises and `ignore_errors=True` hides it, leaving a directory that
   *exists* but is not a repository. Code gating on `path.exists()` then skips
   re-cloning and **silently produces zero labels**. Validate with
   `git rev-parse --verify HEAD`; chmod in the rmtree handler. v4.4 pilots left
   184 clones and 33 GB behind this way.
7. **Repos get RENAMED between dataset versions.** `dotnet/aspire` (v4) is
   `microsoft/aspire` (v5): 0 rows under the old name, 731 merged PRs under the
   new one. A v4-derived repo list yields a silent zero. A clone of the old name
   still works — GitHub redirects.
8. **`git blame` never attributes a line to a merge commit.** Map a PR's branch
   commits too (`rev-list M^1..M^2`), or merge-style repos link nothing.
9. **`repo_url` is an API URL**: `https://api.github.com/repos/owner/name`.
10. **`pr_review_comments` has no `pr_id`.** v5 added
    `pull_request_review_id`, so join via `pr_reviews` — two clean hops, no
    URL parsing.
11. **The Copilot reviewer has two names**:
    `copilot-pull-request-reviewer[bot]` in `pr_reviews`, bare **`Copilot`** in
    `pr_review_comments`. Map reviewers to a **vendor family**, never by name.
12. **`copilot-swe-agent[bot]` is the writing agent, not a reviewer** — 24% of
    v4 review rows, mostly the agent replying in its own PR.
13. **Use `user_type`** ("Bot"/"User"). Authoritative; name heuristics are not.
14. **This machine: 7.7 GB RAM, usually ~0.3 GB free.** Two background jobs were
    OS-killed for low memory. Prefer DuckDB (predicate pushdown) over loading
    parquet into pandas. Close Chrome before a 4-worker run.
15. **Do not use `hf_hub_download` for a wide table** to get caching: it fetches
    the whole file including `patch` (gigabytes). fsspec + `columns=[…]` does
    ranged reads of only what is needed.
16. **Always `GIT_TERMINAL_PROMPT=0`** or git hangs forever on a credential
    prompt for a repo that went private.

---

## Next steps, in order

1. **Let the 500-repo run finish**, then rerun once to pick up `failed` and
   `deferred` repos (now over HTTP/1.1).
2. **Explain the v4.4 precision regression** (27.5% vs 45.0%). Audit more links
   per version. **This blocks quoting any precision figure.**
3. **Audit `bug_6m_strict` separately** — never measured, expected best.
4. **Reconcile a documented discrepancy:** `select_targets.py` says the timeline
   merge SHA is present for "roughly half" of PRs; independent measurement at
   the pin says 99.6%. The `--max-prs 300` cap may explain it.
5. **Fix the agent imbalance** before any per-agent claim.
6. **Build target 5** (will it merge) — free, clean, zero mining; the cheapest
   real model available.
7. **Fill in target 3's hand audit** — `models/rework_risk/outputs/*/`
   `audit_sample.csv`, 60 rows with a PR URL and a blank verdict column. Until
   it is filled, that label's precision is unknown, and this project's own rule
   is that a clean-looking label with unknown precision is not publishable.
8. **Measure target 2's label pool on v5.** No cloning. The v4 pool was 8,558
   PRs with human inline comments. Target 3's is now measured: **95,888
   human-reviewed PRs, 11,580 of them sent back (12.08%)**.
9. **Define target 4's label.** `position IS NULL` is dead; test
   `commit_id != original_commit_id`.
10. **Then the remaining models.** Hold out whole **organisations** and whole
    **agents**, never random PRs — `models/common/aidev_common/splits.py`
    implements all three schemes with an assertion per fold.

Items 1–5 and 7 are days. Items 6 and 8–10 are 3–4 weeks.

---

## Honest limitations for the thesis

- **SZZ labels are noisy**: 27.5–45.0% measured, ~50% in published work. Report
  the number.
- **`bug_6m = 0` means "no fix found in 183 days", not "no bug."**
- **`git blame` misattributes** across reformatting and moves. MA-SZZ's
  meta-change skipping and `-w -M` reduce this, not eliminate it.
- **Bug-fix detection from commit messages is a heuristic.** The `bug_issue`
  tier is stronger; `fix_message` is not ground truth.
- **The 183-day window is a choice.** PRs merged near the cutoff have less
  observation time; check and report any resulting bias.
- **`MAX_PRS_PER_FIX = 5` and `MAX_REPO_MB = 1500` are arbitrary** and exclude
  real data. Report both, and report what the deferred repos were.
- **No Anthropic or Devin reviewer exists.** Two natural experiments impossible.

---

## Working style

- **Verify against data before building on a claim.** Several brief numbers
  looked wrong and turned out exact once the right dataset was found.
- **Cheap probe before expensive run**: schemas before rows, 3 repos before
  100, a size check before a 3600 s clone.
- **Fail loudly; never silently downgrade.** The worst bug in this project's
  history was a version check that returned a plausible wrong answer.
- **Checkpoint after every unit of work.** The manifest does this; an earlier
  version wrote only at the end and lost hours to one crash.
- **Report noise rates rather than hiding them.**
