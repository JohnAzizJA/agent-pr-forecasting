"""Step 0: pick what to mine, straight from AIDev-7.6M on Hugging Face (no full download).

Writes:
  data/mining_targets.parquet  one row per merged agent PR: pr_id, number, repo_id, full_name, agent, merged_at, merge_sha
  data/pilot_repos.csv         the repos to mine in this run (default: 20 for the pilot)

Usage:
  python select_targets.py                 # pilot: 20 repos
  python select_targets.py --n-repos 1000  # full run
"""
import argparse
import os

import duckdb

BASE = "hf://datasets/hao-li/AIDev-7.6M/"

ap = argparse.ArgumentParser()
ap.add_argument("--n-repos", type=int, default=20)
ap.add_argument("--min-prs", type=int, default=10, help="min merged agent PRs per repo")
ap.add_argument("--max-prs", type=int, default=300, help="skip repos with more (very large, slow to mine)")
ap.add_argument("--merged-before", default="2026-04-01", help="needs enough history after merge")
ap.add_argument("--seed", type=float, default=0.42)
args = ap.parse_args()

os.makedirs("data", exist_ok=True)
con = duckdb.connect()
con.execute(f"SELECT setseed({args.seed})")

# Merged agent PRs + the merge commit recorded in the timeline (present for roughly half of them).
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
con.execute("COPY targets TO 'data/mining_targets.parquet' (FORMAT parquet)")

# Repos with a workable number of merged agent PRs; random sample (seeded, reproducible).
con.execute(f"""
COPY (
  SELECT repo_id, full_name, COUNT(*) AS merged_agent_prs,
         string_agg(DISTINCT agent, ',') AS agents
  FROM targets
  GROUP BY repo_id, full_name
  HAVING COUNT(*) BETWEEN {args.min_prs} AND {args.max_prs}
  ORDER BY random()
  LIMIT {args.n_repos}
) TO 'data/pilot_repos.csv' (HEADER)
""")
print(con.sql("SELECT COUNT(*) AS merged_agent_prs, COUNT(merge_sha) AS with_merge_sha FROM targets"))
print(con.sql("SELECT * FROM 'data/pilot_repos.csv'"))
