"""Split the repo list into one shard per student.

Why this works without any coordination: every mined table is written as
data/mined/<table>/<repo_id>.parquet, so disjoint shards produce disjoint
filenames. Merging five students' output is a file copy, and build_labels.py
globs with union_by_name=true, so it does not care who mined what.

Balancing: repos are dealt in a snake order (0,1,2,3,4,4,3,2,1,0,...) after
sorting by merged_agent_prs descending. Repo sizes are very skewed -- in a
40-repo sample the median was 43 MB and the mean 206 MB -- so dealing randomly
would hand one student most of the heavy tail.

Usage:
  python src/make_shards.py                      # 5 shards, skips repos already mined
  python src/make_shards.py --students 3
  python src/make_shards.py --include-done       # re-deal everything from scratch
"""
import argparse
import json
import os
from pathlib import Path

import pandas as pd

os.chdir(Path(__file__).resolve().parents[1])

ap = argparse.ArgumentParser()
ap.add_argument("--students", type=int, default=5)
ap.add_argument("--repos", default="data/pilot_repos.csv")
ap.add_argument("--out", default="data/shards")
ap.add_argument("--include-done", action="store_true",
                help="also deal repos already mined ok (default: skip them)")
a = ap.parse_args()

repos = pd.read_csv(a.repos)

done = set()
if not a.include_done and os.path.exists("data/manifest.jsonl"):
    last = {}
    for line in open("data/manifest.jsonl"):
        if line.strip():
            r = json.loads(line)
            last[r["repo_id"]] = r["status"]
    done = {k for k, v in last.items() if v == "ok"}   # failed/deferred are re-dealt
    repos = repos[~repos.repo_id.isin(done)]
    print(f"skipping {len(done)} repos already mined ok")

# Heaviest first, then snake-deal so each student gets a comparable mix.
key = "merged_agent_prs" if "merged_agent_prs" in repos else "repo_id"
repos = repos.sort_values(key, ascending=False).reset_index(drop=True)
n = a.students
order = []
for block_start in range(0, len(repos), n):
    block = list(range(n))
    if (block_start // n) % 2:
        block.reverse()
    order.extend(block)
repos["student"] = order[:len(repos)]

os.makedirs(a.out, exist_ok=True)
print(f"\n{len(repos)} repos -> {n} shards in {a.out}/\n")
print(f"{'shard':>6} {'repos':>6} {'agent PRs':>10}  file")
for s, g in repos.groupby("student"):
    path = f"{a.out}/shard_{s + 1}.csv"
    g.drop(columns=["student"]).to_csv(path, index=False)
    print(f"{s + 1:>6} {len(g):>6} {int(g[key].sum()):>10}  {path}")

assert repos.repo_id.nunique() == len(repos), "duplicate repo in the deal"
print("\nshards are disjoint by repo_id, so the mined files cannot collide.")
print("\nEach student runs ONLY their own shard:")
print("    python src/run.py --repos data/shards/shard_<N>.csv --workers 2")
