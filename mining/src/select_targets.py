"""Step 0: pick what to mine, straight from AIDev v5 (hao-li/AIDev) on Hugging Face (no full download).

Writes:
  data/mining_targets.parquet  one row per merged agent PR: pr_id, number, repo_id, full_name, agent, merged_at, merge_sha
  data/pr_commits.parquet      the PR's own commits (pr_id, sha, subject): mine_repo maps rebase-merged commits with them
  data/pilot_repos.csv         the repos to mine in this run (default: 20 for the pilot)
  data/dataset_revision.txt    the dataset commit read (upstream is WIP and has already deleted a table once)

Repos are eligible for bug mining when they are code repos (not docs/content, not forks) and not agent spam
(merge rate >= 0.90, one agent, human review on < 5% of agent PRs; see CLAUDE.md). The sample is drawn round-robin over
each repo's main agent so every agent is represented (v4 pilot: Codex, the largest agent, had 5 PRs).

Usage:
  python select_targets.py                 # pilot: 20 repos
  python select_targets.py --n-repos 1000  # full run
"""
import argparse
import os

import duckdb
from pathlib import Path

# data/, logs/ and results/ are relative to the PROJECT ROOT, not the caller's
# cwd: these scripts live in src/ but their paths do not. Without this, running
# them from inside src/ would silently create a second, empty src/data/ tree.
os.chdir(Path(__file__).resolve().parents[1])

REVISION = "b8dc67df93e7c11f6f20c84129db7232eb1ec253"  # hao-li/AIDev, the v5 tag (main moves with new releases)
NON_CODE_LANGS = ("Markdown", "MDX", "TeX", "reStructuredText", "AsciiDoc", "Text", "Roff", "Jupyter Notebook", "HTML", "CSS")
DOCS_NAME = r"(^|/|-|_)(docs?|documentation|website|blog|handbook|awesome[\w-]*|[\w-]*\.github\.io)($|-|_)"

ap = argparse.ArgumentParser()
ap.add_argument("--n-repos", type=int, default=20)
ap.add_argument("--min-prs", type=int, default=10, help="min merged agent PRs per repo")
ap.add_argument("--max-prs", type=int, default=300, help="skip repos with more (very large, slow to mine)")
ap.add_argument("--merged-before", default="2026-04-01", help="needs enough history after merge")
ap.add_argument("--seed", type=float, default=0.42)
ap.add_argument("--revision", default=REVISION, help="dataset commit to read")
args = ap.parse_args()
BASE = f"hf://datasets/hao-li/AIDev@{args.revision}/"

os.makedirs("data", exist_ok=True)
with open("data/dataset_revision.txt", "w") as f:
    f.write(f"hao-li/AIDev@{args.revision}\n")
con = duckdb.connect()
con.execute(f"SELECT setseed({args.seed})")

# Merged agent PRs + the merge commit recorded in the timeline (99.6% of curated merged PRs have one).
con.execute(f"""
CREATE TABLE targets AS
SELECT p.id AS pr_id, p.number, p.repo_id, r.full_name, p.agent,
       CAST(p.merged_at AS TIMESTAMP) AS merged_at, t.merge_sha
FROM (SELECT id, number, repo_id, agent, merged_at FROM '{BASE}pull_request.parquet'
      WHERE merged_at IS NOT NULL AND CAST(merged_at AS TIMESTAMP) < TIMESTAMP '{args.merged_before}') p
JOIN (SELECT id, full_name FROM '{BASE}repository.parquet') r ON r.id = p.repo_id
LEFT JOIN (SELECT pr_id, any_value(commit_id) AS merge_sha FROM '{BASE}pr_timeline.parquet'
           WHERE event = 'merged' GROUP BY pr_id) t ON t.pr_id = p.id
""")

# Per-repo eligibility over all agent PRs (merged or not): agent spam and docs/content repos are excluded.
langs = ", ".join(f"'{l}'" for l in NON_CODE_LANGS)
con.execute(f"""
CREATE TABLE repos AS
WITH pr AS (SELECT id, repo_id, agent, "user", merged_at FROM '{BASE}pull_request.parquet'),
human AS (SELECT DISTINCT r.pr_id FROM '{BASE}pr_reviews.parquet' r JOIN pr ON pr.id = r.pr_id
          WHERE r.user_type = 'User' AND r."user" IS DISTINCT FROM pr."user")
SELECT pr.repo_id, any_value(r.full_name) AS full_name, any_value(r.language) AS language,
       any_value(r.is_forked) AS is_forked, COUNT(*) AS agent_prs,
       AVG((pr.merged_at IS NOT NULL)::INT) AS merge_rate, COUNT(DISTINCT pr.agent) AS n_agents,
       AVG((h.pr_id IS NOT NULL)::INT) AS review_coverage, mode(pr.agent) AS main_agent
FROM pr JOIN '{BASE}repository.parquet' r ON r.id = pr.repo_id LEFT JOIN human h ON h.pr_id = pr.id
GROUP BY pr.repo_id
""")
con.execute(f"""
ALTER TABLE repos ADD COLUMN excluded VARCHAR;
UPDATE repos SET excluded = CASE
    WHEN is_forked THEN 'fork'
    WHEN language IS NULL OR language IN ({langs}) THEN 'non_code_language'
    WHEN regexp_matches(lower(full_name), '{DOCS_NAME}') THEN 'docs_name'
    WHEN merge_rate >= 0.90 AND n_agents <= 1 AND review_coverage < 0.05 THEN 'agent_spam'
END
""")
con.execute("COPY targets TO 'data/mining_targets.parquet' (FORMAT parquet)")

# Eligible repos with a workable number of merged agent PRs; seeded random order within each main agent, then
# round-robin across agents so each is represented.
con.execute(f"""
COPY (
  WITH c AS (SELECT repo_id, COUNT(*) AS merged_agent_prs, string_agg(DISTINCT agent, ',') AS agents
             FROM targets GROUP BY repo_id HAVING COUNT(*) BETWEEN {args.min_prs} AND {args.max_prs})
  SELECT repo_id, full_name, merged_agent_prs, agents, main_agent, language FROM (
    SELECT r.repo_id, r.full_name, c.merged_agent_prs, c.agents, r.main_agent, r.language,
           -- hash, not random(): DuckDB rejects volatile window ordering, and a hash keeps the sample reproducible
           row_number() OVER (PARTITION BY r.main_agent ORDER BY hash(r.repo_id, {args.seed})) AS turn
    FROM c JOIN repos r USING (repo_id)
    WHERE r.excluded IS NULL)
  ORDER BY turn, main_agent
  LIMIT {args.n_repos}
) TO 'data/pilot_repos.csv' (HEADER)
""")
con.execute(f"""
COPY (SELECT c.pr_id, c.sha, split_part(c.message, chr(10), 1) AS subject
      FROM '{BASE}pr_commits.parquet' c
      JOIN targets t ON t.pr_id = c.pr_id JOIN 'data/pilot_repos.csv' p ON p.repo_id = t.repo_id)
TO 'data/pr_commits.parquet' (FORMAT parquet)
""")
print(f"dataset: hao-li/AIDev@{args.revision}")
print(con.sql("SELECT COUNT(*) AS merged_agent_prs, COUNT(merge_sha) AS with_merge_sha FROM targets"))
print(con.sql("SELECT COALESCE(excluded, '(eligible)') AS repos, COUNT(*) AS n FROM repos GROUP BY 1 ORDER BY 2 DESC"))
print(con.sql("""SELECT main_agent, COUNT(*) AS repos, SUM(merged_agent_prs) AS merged_prs
                 FROM 'data/pilot_repos.csv' GROUP BY 1 ORDER BY 2 DESC"""))
