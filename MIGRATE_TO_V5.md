# TASK: migrate the data pipeline from AIDev v4 to v5 (AIDev-7.6M)

Read `CLAUDE.md` in this folder first — it holds the project context, the
measured facts, and ten hard-won gotchas. This file is the task.

---

## Background: what went wrong

The project brief describes **AIDev v5 (AIDev-7.6M, cutoff 31 March 2026)**.

Our scripts resolve the dataset revision by listing git refs on
`hao-li/AIDev` and picking the newest known tag. That repo has tags `v0.1`,
`v3`, `v4` and branches `main`, `pr/5`. **No `v5` tag.** So every script
silently fell back to `main`, which is v4 (cutoff November 2025).

**v5 is published as a separate HuggingFace repository:**

```
hao-li/AIDev-7.6M
```

Per its dataset card: 7,685,281 PRs across 961,168 repositories, six agents
(OpenAI Codex, GitHub Copilot, Claude Code, Cursor, Google Jules, Devin),
393,349 human developers, **14 subsets** (v4 has 11). Marked **WIP**.

Consequence: **every number in `CLAUDE.md` describes v4 and must be
re-measured.** The methods are sound; the measurements are against the wrong
data.

---

## Step 1 — repoint the scripts

Four scripts in this folder each define:

```python
REPO_ID = "hao-li/AIDev"
```

Change all four to `"hao-li/AIDev-7.6M"`:

- `aidev_recon.py`
- `repo_feasibility.py`
- `bug_label_probe.py`
- `bug_label_build.py`

Then fix the revision resolution. `AIDev-7.6M` is its own repo, so it will
have its own refs — probably just `main`. The current preference lists
(`["v6", "v5", "main", "v4"]` and similar) still work, but make each script
**print the repo id alongside the resolved revision**, and **print the
resolved commit SHA**. The card says WIP, so pin and record the exact commit
you measure against — results must be reproducible if upstream changes.

Prefer a single shared constant over four copies if you're refactoring
anyway, but don't let that block the measurement work.

---

## Step 2 — do NOT assume the v4 schema carries over

This is the most important instruction here. v5 has 14 subsets to v4's 11, and
column names may differ. **Run the recon first and read the schemas before
touching anything else:**

```powershell
cmd /c "uv run aidev_recon.py > recon_report_v5.txt 2>&1"
```

(The `cmd /c` wrapper is needed — PowerShell throws a spurious
`NativeCommandError` on `uv run x.py > out.txt 2>&1`.)

Then answer these from the report, and record the answers in `CLAUDE.md`:

1. **What are the 14 subsets?** List them against v4's 11 and identify the
   three new ones.
2. **Is there a timeline table?** The brief claims 3.0M timeline events
   carrying merge commit SHAs. If it exists, **target 1 gets much easier** —
   you get merge commits directly and no longer need the `(#number)` squash
   matching. This is the single highest-value question in this task.
3. **Is there a linked-issue field or table?** The brief claims ~38k PRs with
   linked issues. Nothing in v4 had this.
4. **Do these v4 column facts still hold?**
   - `pull_request.repo_url` is an API URL (`api.github.com/repos/owner/name`)
   - `pr_reviews` joins on `pr_id`
   - `pr_review_comments` has **no** `pr_id` — it joins via `pull_request_url`
   - `pr_review_comments` has `position`, `original_position`, `diff_hunk`
   - `pr_reviews.submitted_at` and `pr_review_comments.created_at` exist
   - `pr_commits` has **no** timestamps
   - both review tables have `user_type`
   If any changed, fix the scripts' column detection — several already probe
   for alternatives, but they were written against v4's shapes.
5. **What is `position IS NULL` rate?** Section D. This never completed on v4
   and it determines how strong target 4's label can be. Target 4 is our
   strongest model. Get this number.

---

## Step 3 — watch memory

v5 is roughly 2.8× v4 overall and the curated subset is ~5× larger.

- `all_pull_request` is ~7.69M rows — never load it unpruned.
- `pr_commit_details` carries the `patch` column; in v4 it was 1.78M rows and
  ~1.3 GB. The brief says v5 has **6.1M rows**. Loading it with `patch` will
  exhaust memory. **Always pass `columns=[...]`.**
- `bug_label_build.py` loads `pr_commit_details` with
  `columns=["pr_id", "filename"]` — keep it that way. If even that is too
  large, stream with `pyarrow.parquet.ParquetFile.iter_batches`.

---

## Step 4 — re-measure, then report

Run in this order:

```powershell
uv run repo_feasibility.py --stage A
uv run bug_label_probe.py
```

Produce a comparison table — v4 measured, v5 measured, brief's claim — for:

| Quantity | brief claims |
|---|---|
| curated agent PRs | 361k |
| merged PRs | ~247k |
| per-agent merged counts | Claude Code 173k, Copilot 98k, Codex 63k, Cursor 13k, Devin 11k, Jules 3.5k |
| PRs with any human review or comment | ~90k |
| PRs with human inline comments | ~25k |
| PRs with changes requested | 7.9k |
| PRs with human approvals | ~46.5k |
| PRs with AI-reviewer reviews | ~53k |
| PRs with a linked issue | ~38k |
| timeline events | 3.0M |
| per-file commit changes | 6.1M |
| repos eligible for bug mining | brief assumes 500–1,500 |

Flag every row where measured and claimed differ by more than ~10%. The
brief will be edited from this table, so each figure must come from a query,
not from the dataset card's prose. The card's headline 7.69M is **full
scope**; the brief's 361k is the **>100-star curated subset** — different
quantities, don't conflate them.

Also re-check the agent ordering. In v4, Codex was the largest agent and
Claude Code second-smallest; the brief puts Claude Code first at 173k. One of
those is wrong and it isn't a scale difference.

---

## Step 5 — preserve what already works

These were learned the hard way. Don't regress them:

1. **Rank repos by human review activity, never PR volume.** Volume ranking
   surfaces agent-spam repos (one agent, ~100% merge rate, no review).
2. **Keep the agent-spam filter**: merge_rate ≥ 0.90 AND n_agents ≤ 1 AND
   review_coverage < 0.05.
3. **Map AI reviewers to vendor families.** GitHub's reviewer is
   `copilot-pull-request-reviewer[bot]` in `pr_reviews` but bare `Copilot`
   in `pr_review_comments` — raw name counting both under- and double-counts.
4. **`copilot-swe-agent[bot]` is the writing agent, not a reviewer.** Never
   count it as review activity.
5. **Use `user_type`** ("Bot"/"User") as the authoritative signal.
6. **Treeless clone (`--filter=tree:0 --bare`) for metadata probes; full
   clone only for blame.** Blame needs file contents.
7. **Always `GIT_TERMINAL_PROMPT=0`** or git hangs on credential prompts.
8. **Three samples for three purposes**: all eligible repos for targets
   2/3/4, multi-reviewer-family repos for research question (a), bug-active
   code repos passing the ≥70% match test for target 1.
9. **Exclude documentation/content repos from target 1.**

---

## Step 6 — if the timeline table exists

Simplify `bug_label_probe.py` and `bug_label_build.py`:

- Use merge commit SHAs directly instead of SHA-matching plus `(#number)`
  squash matching.
- Keep the squash path as a fallback and **report how often each is used** —
  on v4 the squash route carried 68.6% of matches versus 19.6% for SHA, which
  was a genuine finding worth preserving as a comparison.
- Re-run the probe and compare match rates. If v5's merge commits push it well
  above 88.2%, that's a real improvement to report.

---

## Step 7 — update CLAUDE.md

Replace every v4 figure with its v5 measurement, remove the warning banner at
the top once the migration is done, and record:

- the exact repo id, revision and **commit SHA** measured against
- the date measured
- the 14 subsets and what the new ones contain
- whether the timeline and linked-issue data exist
- the new match rate for target 1

Keep the v4 numbers in a short "previously measured on v4" note — the
comparison is useful and the probe methodology was validated on it.

---

## Ground rules

- **Measure, don't assume.** The entire v4/v5 mix-up came from trusting a
  check that looked authoritative but asked the wrong question.
- **Cheap probe before expensive run**: schemas before rows, 3 repos before
  100, metadata clone before full clone.
- **Report noise rates** rather than hiding them.
- If a number can't be measured, say so explicitly instead of carrying the
  brief's claim forward.