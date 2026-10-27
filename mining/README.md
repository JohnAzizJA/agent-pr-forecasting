# AIDev post-merge bug mining (pilot kit)

Mines git history + GitHub issues for repos in AIDev-7.6M and builds the post-merge bug label
(`bug_6m`: a bug fix within ~6 months blames lines back to the agent PR).

## Folder layout

```
run_all.py            one command for the whole pipeline (keep at the root)
src/                  the pipeline: select_targets, run, mine_repo, ma_szz, build_labels
                      plus progress.py (watch a run) and evaluate_links.py (score vs hand verdicts)
config/               requirements.txt (legacy mirror of pyproject.toml, for non-uv setups)
data/                 everything generated (gitignored): mined/, labels/, check/, manifest.jsonl
logs/                 run logs -- redirect here, e.g.  > logs/run_v5.txt
results/              hand_verdicts.csv -- the human audit, the one result kept in git
docs/                 DISTRIBUTED_MINING.md -- how the five of us split the 500-repo run
pyproject.toml, uv.lock, .python-version, .venv/   must stay at the root for uv
```

Scripts in `src/` anchor themselves to the project root on import, so they work
from anywhere: `python src/progress.py` and `cd src && python progress.py` both
read the same `data/`.

## Setup (once)
1. Python 3.10+ and git 2.31+.
2. `uv sync`  (installs the exact versions in `uv.lock` into `.venv`)
3. Each teammate creates a GitHub token: Settings > Developer settings > Personal access tokens >
   Fine-grained, "Public repositories (read-only)". Collect them:
   `export GITHUB_TOKENS=ghp_aaa,ghp_bbb,ghp_ccc`  (Windows PowerShell: `$env:GITHUB_TOKENS="..."`)
4. Optional: `export CLONE_DIR=/path/with/space` (clones are temporary, deleted after each repo).

## Run everything with one command
```
python run_all.py                          # pilot: checks setup, 20 repos, labels, summary, hand-check CSVs
python run_all.py --n-repos 1000 --workers 8   # full run
python run_all.py --skip-select            # resume after a crash (finished repos are skipped)
```

## Or run the steps one by one (20 repos)
```
python src/select_targets.py            # reads AIDev from Hugging Face; writes data/mining_targets.parquet, data/pilot_repos.csv
python src/run.py --workers 4           # mines each repo; resumable (finished repos are skipped)
python src/build_labels.py              # writes data/labels/post_merge.parquet and prints counts per agent
```
Full run later: `python src/select_targets.py --n-repos 1000`, then the same two commands.

## Outputs (all keyed by AIDev ids: repo_id, pr_id, commit sha)
- `data/mined/commits`, `commit_files`: full history of each repo's default branch
- `data/mined/pr_landing`: each merged agent PR -> its commit on the default branch (+ how it was matched)
- `data/mined/pr_commit_map`: every commit each agent PR brought in
- `data/mined/issues`: closed bug-labeled issues and the commit that closed them
- `data/mined/bug_fixes`: candidate bug-fix commits (evidence: bug_issue or fix_message). `filtered_by` (v4.4.1) names the
  message rule that rejects the commit (e.g. NON_BUG_FIX, COSMETIC); such fixes are still traced with SZZ so a link verifier can
  judge them later, but `src/build_labels.py` ignores them, so the raw labels equal v4.4's
- `data/mined/szz_links`: fixed lines traced back to the commits that introduced them
- `data/mined/szz_evidence`: for every link to an agent PR, the evidence behind it (not used by the labels; kept so links can be
  checked or filtered later without re-mining): `n_blamed` lines blamed to the PR out of `n_deleted` code lines the fix changed in
  that file; `lines_json` = each blamed line with what the PR did to it (`pr_action` added / modified, and `pr_before` = the old
  text it replaced); `pr_file_diff` = the PR commit's diff of that file (truncated)
- `data/mined/szz_fix_diffs`: the fix's diff of each file that links to an agent PR, with whole enclosing functions
  (merge-commit fixes diffed against their first parent; evidence diffs truncated at 50,000 characters)
- `data/mined/reverts`: revert commits
- `data/manifest.jsonl`: per-repo status, counts, errors (`szz_failed` / `evidence_failed`: fixes whose blame or evidence failed)
- `data/labels/post_merge.parquet`: the label table. `bug_6m` uses the v4.5 precision rules (see the top of
  `src/build_labels.py`); `bug_6m_v44` keeps the v4.4 rules for comparison; `n_bug_fixes` = distinct fixes that count
- `data/labels/link_audit.parquet`: every agent link with `dropped_by` = the rule that drops it (null = counts)
- `python src/evaluate_links.py`: precision of the kept links against `results/hand_verdicts.csv`, and which rule dropped what

## After the pilot: hand-check before the full run
- 200 random rows of `bug_fixes` with evidence = fix_message: are they real bug fixes?
- 200 `szz_links` with an inducing_pr_id: did that PR really introduce the fixed lines?
- `pr_landing` match_method = unmatched: why?
Tune the regexes at the top of `mine_repo.py`, then run the full sample.
SZZ variant: MA-SZZ (da Costa et al., 2017), implemented in `src/ma_szz.py` following pySZZ (Rosa et al., ICSE 2021).
Validated against pySZZ v2 on SciML/Optimization.jl: identical agent-PR blame on all 30 agent-relevant fixes.
Deliberate differences: non-code files are not blamed; no 20-file max_change_size filter (it would exempt large agent PRs).
