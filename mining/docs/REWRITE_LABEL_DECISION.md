# The new AI-debt label: what the mining must change, what it costs, and when to do it

Written 18 November 2026, against `Agent PR Forecasting Scope and Brief.pdf`
(dated 18 Nov 2026, 9 pages) and the pipeline at commit `8d15b42` plus the
uncommitted `mine_repo.py` timestamp fix.

**Status, 25 November 2026 — Part 5's scheduling recommendation is
superseded.** The shards were never frozen; modelling started instead on the
targets that need no mining, and `models/rework_risk/` is now trained. The
measured costs below still stand, and they are why no re-mine has been
attempted.

Every number below is either **measured** on the 135 repos already mined, or
**projected** from a measured number. Each one says which.

---

## The short answer

**One mining change is needed, it is not small, and it is cheaper to do now
than later — but only after four label questions are answered.**

| | |
|---|---|
| What breaks | The brief's new **main** label cannot be computed from the mined data |
| Why | The pipeline only `git blame`s commits it has already judged to be **bug fixes** |
| Fix | Widen the blame to every non-merge commit in the window that touches an agent-PR file |
| Measured cost | **5.6× more blame work** |
| Per-repo mining time | **534 s → ~1,426 s** (2.7×) |
| Must re-clone? | **Yes.** SZZ cannot be re-run from the parquet output |
| Doing it now | 365 repos unmined — change the code before the four students start |
| Doing it later | Throws away **~54 hours** of worker time and 1-2 weeks of calendar time |

---

## Part 1 — What the brief changed

Only the mining-relevant change matters here. From page 8, "What changed from
the approved proposal":

| | Before (proposal) | Now |
|---|---|---|
| **Model 1** | Post-merge bug risk | **AI debt: share of the PR's lines rewritten or fixed within 6 months**; verified bugs as the **strict** label |

And page 5 gives the reasoning, which is sound:

> The AI-debt label avoids our biggest data problem: about half of raw SZZ bug
> links are wrong because the later commit is not really a bug fix. Rewriting
> the PR's lines needs no bug judgement, and the verified-bug label stays as
> the strict version.

That matches what was measured here: hand-audited link precision was 45.0%
(v4.3) and 27.5% (v4.4). So the rewrite label is not cosmetic — it is the
stated mitigation for the project's biggest measured data problem, and it is
now the **main** label, with the bug label demoted to strict.

### What needs no mining at all

Four of the six targets read AIDev tables only. Nothing to clone, nothing to
change:

| Target | Label source | Mining needed? |
|---|---|---|
| Hot-spots | AIDev review comments | no |
| Rework risk | AIDev reviews + commits | no |
| AI-comment actionability | AIDev comments + commits | no |
| Rules files | AIDev review comments | no |
| Escape risk | same label as AI debt, + review signals | no *extra* mining |
| **AI debt** | **mined git history, MA-SZZ, LLM link verifier** | **yes — see Part 2** |

### What the mined data already supports, unchanged

- **The strict label** ("verified bug fix") is exactly what the pipeline
  produces today. The 135 repos on HuggingFace fully support it.
- **The LLM link verifier** is new, but it runs *after* mining, on
  `szz_evidence` and `szz_fix_diffs`, both of which are already written with
  `MAX_DIFF_CHARS = 50000`. No re-mining needed for it.
- **Escape risk** reuses the AI-debt label, so it inherits whatever AI debt
  gets and needs nothing of its own.

### Two smaller mismatches, not blockers

1. **The brief says "about 1,000 repositories"; `pilot_repos.csv` has 500.**
   That is a `select_targets.py` change and it changes how the work is sharded.
   Decide it at the same time as the label, because re-sharding after people
   have started is the same coordination cost all over again.
2. **The brief says "MA-SZZ v4.4 kit"; the code is v4.5** (11 drop rules,
   `bug_6m_v44` kept side by side). The code is ahead of the brief, not behind.
   But v4.4 scored *worse* than v4.3 in the hand audit (27.5% vs 45.0%) and
   that regression is still unexplained, so naming a version in the brief is a
   claim worth dropping until it is.

---

## Part 2 — Why the current output cannot produce the new label

### The gap, in code

`mine_repo.py`, `find_bug_fixes()`, around line 258. Every commit in the
window is classified, and anything that is not bug-ish is **discarded**:

```python
if c.sha in issue_fix and not FEATURE_TYPE.search(subject):
    evidence, filtered_by = "bug_issue", None
elif FIX_MSG.search(subject) and rejected_by is None:
    evidence, filtered_by = "fix_message", None
elif c.sha in issue_fix:
    evidence, filtered_by = "bug_issue", "FEATURE_TYPE"
elif FIX_MSG.search(subject):
    evidence, filtered_by = "fix_message", rejected_by
else:
    continue          # <-- dropped here, never recorded, never blamed
```

Then `run_szz()` blames only what survived:

```python
for f in fixes[fixes.szz_needed.astype(bool)].itertuples():
```

So a later commit that **rewrites** an agent PR's lines — a refactor, a
rename, a cleanup, a feature edit, a dependency bump — is never recorded and
never blamed. That is precisely the population the new main label is made of.

### It cannot be recovered after the fact

| Mined table | Has | Missing for this label |
|---|---|---|
| `commits` | every commit, sha, date, message | no line information |
| `commit_files` | per `(sha, path)` added/deleted **counts** | which lines; whose lines |
| `szz_evidence` | `lines_json`, `pr_file_diff` | **only for bug-fix links** |
| `szz_fix_diffs` | the fix's diff | only for bug-fix commits |

Line-level attribution requires `git blame` against the clone. The code says
so itself:

> SZZ cannot be rerun without re-cloning

AIDev cannot fill the gap either: it carries `patch` for **PR** commits only,
so a later *human* commit that rewrote the PR's lines is not in the dataset at
all.

**Conclusion: re-cloning and re-mining is unavoidable for this label.** That
is the expensive fact that drives the whole timing decision.

---

## Part 3 — Two designs, both measured

Measured on a random 6-repo sample of the 135 mined (`random.seed(7)`).

| repo_id | window candidates | PR-file pairs | blamed today |
|---|---|---|---|
| 662334952 | 390 | 56 | 23 |
| 174222522 | 77 | 40 | 3 |
| 813564769 | 1,838 | 166 | 240 |
| 1073337396 | 2,001 | 20,938 | 322 |
| 1091983034 | 419 | 84 | 57 |
| 1124421776 | 1,538 | 300 | 465 |
| **total** | **6,263** | **21,584** | **1,110** |

**Design A — blame every window commit.** Widen `cand` to all non-merge
commits in the window touching an agent-PR file; for each, record which agent
PR's lines it deleted or modified. Same machinery as now, just a wider input
set.

> **5.6× the current blame work.**

**Design B — blame each PR file once at merge + 183 days.** For each landed
PR, blame each file it touched at the cutoff and count how many of its lines
survive. Intuitively cheaper — one blame per `(PR, file)` instead of per
commit.

> **19.4× the current blame work. Worse.**

Design B loses because PR-file pairs explode in busy repos: `1073337396` alone
has 219 landed PRs across 20,938 PR-file pairs. **Design A is the right
choice, and the sample is why — not intuition.**

Caveat: 6 repos, and design B's figure is dominated by that one repo. The
ordering is not close enough for that to matter, but do not quote 19.4 as a
precise number.

---

## Part 4 — What it costs

### The cost model (measured)

Least-squares over all 135 mined repos, mining seconds against blames run:

```
seconds per repo  ~=  1.22 x blames  +  340
```

- **~340 s fixed per repo** — clone, `git log` over full history, bug-issue
  fetch. Mostly network. Paid again on every re-mine.
- **~1.22 s per blame** — the marginal SZZ cost. CPU.

Sanity check: predicted mean is 534 s against a measured mean of 533 s, and
repos with ≤5 blames have a median of 27 s (fast clones) while repos with ≥200
blames have a median of 617 s. The model holds.

### Measured state of the 135 repos

| | |
|---|---|
| repos mined ok | 135 |
| agent PRs covered | 9,592 (45.6% of the 500-repo population) |
| commits walked | 644,089 |
| blames run | 21,467 |
| total mining time | **20.0 hours** of worker time |
| median / mean per repo | 194 s / 533 s |

### Projected cost of the new label

At 159 blames per repo today and 5.6× that under design A (890 per repo):

| | per repo | 135 repos | 365 repos | 500 repos | 1,000 repos |
|---|---|---|---|---|---|
| **today's pipeline** | 534 s | 20 h *(measured)* | 54 h | 74 h | 148 h |
| **with the rewrite label** | ~1,426 s | 53 h | **145 h** | **198 h** | **396 h** |

All figures are **worker-hours**, not wall-clock. Divided across 5 students at
2 workers each, the full 500-repo re-mine is roughly **20 hours of wall clock
per person** — one long overnight run, the same shape as what shard 1 already
did.

### The constraint that actually bites

**Download, not CPU.** The fixed ~340 s per repo is mostly clone, and the
measured link here is **0.5 MB/s**. A full 500-repo pass is ~20 GB, about 11
hours of pure transfer, or ~2.2 hours each across five people. Re-mining does
not avoid one byte of that.

Also note this machine has 7.7 GB RAM and usually ~0.3 GB free. 5.6× the blame
work is CPU-heavy; distributed across five machines it is fine, on one it is
not.

---

## Part 5 — Now or later

### Cost of deciding now

- The four students wait on a code change: **1-3 days**, including a 2-3 repo
  pilot to confirm the new table is right before 365 repos are spent on it.
- The 135 already-mined repos must be re-mined: **53 h of worker time**, but
  that is one person's overnight runs, not a coordination problem.
- The HuggingFace upload already done is not wasted: it is the strict label's
  data, and it stays valid.

### Cost of deciding later

- The four students mine 365 repos with the old code: **54 h of worker time**
  and, realistically, **1-2 weeks of calendar time** for four people to each
  find a clear day, hit connection resets, and retry.
- Then all 500 repos get re-mined anyway: **198 h**.
- **Total 252 h instead of 198 h.** The 54 h difference is the entire mining
  effort to date, spent twice — and the second pass needs the same four people
  to find the same clear day all over again.

### Why "later" is not as safe as it looks

- **Nothing downstream is blocked by waiting.** There are no features, no
  models and no evaluation yet. Changing the label now costs nothing in
  rework; changing it after models exist costs retraining and re-auditing.
- **The strict label is already fully mined for 135 repos.** Modelling work on
  the strict label can start immediately, in parallel with the re-mine. The
  "proceed with current models" option does not actually require mining 365
  more repos first.
- **The hand audit would have to be redone.** 183 verdicts were collected
  against the bug-link label. The brief asks for ~200 hand-checked PRs for AI
  debt. Auditing the old label now and the new label later means auditing
  twice.

### Recommendation

**Change the code now, before the four students start.** Specifically:

1. **Freeze shards 2-5.** Tell the four to hold. This is the only time-critical
   item — every day of delay risks someone starting a day-long run that will
   be thrown away.
2. **Answer the four label questions in Part 6.** One sitting. Mining before
   they are settled means mining twice regardless of design.
3. **Implement design A** and pilot on 2-3 repos, checking the new table
   against a hand-traced example.
4. **Re-shard for the final repo count** (500 or the brief's 1,000) and hand
   out one new zip.
5. **Start modelling on the strict label meanwhile** — it needs no new mining
   and it is the honest fallback if the rewrite label disappoints.

The one thing that would change this recommendation: if the brief's 1,000-repo
figure is still unsettled, settle that first. Re-sharding twice is worse than
waiting a day.

---

## Part 6 — Four questions that must be answered before any re-mine

The brief's phrase is *"share of the PR's lines rewritten or fixed within 6
months"*. That is not yet precise enough to implement. Mining on a guess is
how 365 repos get spent twice.

1. **Numerator — what counts as "rewritten"?** A later commit deleting the
   line, modifying it, or both? Does a pure reindent count (`git blame -w`
   says no, a raw diff says yes)? MA-SZZ already drops blank and comment-only
   lines; does the rewrite label do the same?
2. **Denominator — share of what?** All lines the PR added, or only code lines
   (`NON_CODE` already exists for this)? Counting a 2,000-line lockfile as
   "the PR's lines" would swamp the signal.
3. **Who rewrote it — does it matter?** RQ3 asks *"When agent code needs
   fixing, who fixes it, and does agent-fixed agent code build up more
   debt?"* That needs the rewriter's identity stored per rewrite, not just a
   count. `pr_commit_map` identifies agent PRs; human commits need an author
   field carried through.
4. **Does a revert count as a rewrite?** `reverts` is already mined
   separately. A reverted PR is 100% rewritten by one definition and a
   different phenomenon by another.

A fifth, cheaper question: **should the window stay 183 days?** The brief says
6 months, which matches, but PRs merged near the 31 March 2026 cutoff have
less observation time. That bias is already a listed thesis limitation and the
new label inherits it.

---

## Appendix — how each number here was obtained

| Number | Method |
|---|---|
| 5.6× blame multiplier | DuckDB over `data/mined/` for 6 random repos (`seed 7`), window candidates vs `szz_needed` rows |
| 19.4× for design B | same sample, distinct `(pr_id, path)` pairs from `pr_commit_map` x `commit_files` |
| `1.22 x blames + 340` | `numpy.linalg.lstsq` over all 135 ok repos: manifest `seconds` vs `szz_needed` count per repo |
| 20.0 h, 21,467 blames, 644,089 commits | sums over `data/manifest.jsonl` (last status per `repo_id`) and `bug_fixes` |
| 0.5 MB/s link speed | clone folder growth sampled during the live `pydantic/pydantic-ai` and `gents83/INOX` clones |
| 9,592 PRs / 45.6% | `pilot_repos.csv` merged_agent_prs for the 135 ok repo ids |

Projections to 365, 500 and 1,000 repos apply the measured per-repo model and
assume the unmined repos resemble the mined ones. They are smaller on average
(the 44 pre-split repos were the biggest), so **the projections are more
likely high than low**.
