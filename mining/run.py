"""Mine many repos in parallel, resumably. Finished repos are skipped on rerun.

Usage:
  export GITHUB_TOKENS=ghp_aaa,ghp_bbb     # one or more tokens (comma-separated); spread across workers
  python run.py --repos data/pilot_repos.csv --workers 4
"""
import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import traceback
from multiprocessing import Pool

import pandas as pd

from mine_repo import mine

MANIFEST = "data/manifest.jsonl"


def remove_tree(path):
    """shutil.rmtree that also deletes read-only files: git's pack files are read-only on Windows, and skipping them
    silently left every clone behind (v4.4 pilots: 184 clones, 33 GB)."""
    def force(func, p, _):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    try:
        shutil.rmtree(path, **({"onexc": force} if sys.version_info >= (3, 12) else {"onerror": force}))
    except OSError:
        pass


def done_ids():
    if not os.path.exists(MANIFEST):
        return set()
    last = {}
    for l in open(MANIFEST):
        if l.strip():
            r = json.loads(l)
            last[r["repo_id"]] = r["status"]
    return {k for k, v in last.items() if v == "ok"}  # failed repos are retried on rerun


def work(args):
    i, repo_id, full_name, token = args
    targets = pd.read_parquet("data/mining_targets.parquet", filters=[("repo_id", "==", repo_id)])
    tmp = tempfile.mkdtemp(prefix="clone_", dir=os.environ.get("CLONE_DIR"))
    t0 = time.time()
    try:
        stats = mine(repo_id, full_name, targets, os.path.join(tmp, "repo"), token)
        rec = dict(repo_id=repo_id, full_name=full_name, status="ok", seconds=round(time.time() - t0), **stats)
    except Exception as e:
        rec = dict(repo_id=repo_id, full_name=full_name, status="failed", seconds=round(time.time() - t0),
                   error=f"{type(e).__name__}: {str(e)[:300]}", trace=traceback.format_exc()[-800:])
    finally:
        remove_tree(tmp)
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--repos", default="data/pilot_repos.csv")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    tokens = [t for t in os.environ.get("GITHUB_TOKENS", os.environ.get("GITHUB_TOKEN", "")).split(",") if t]
    if not tokens:
        print("WARNING: no GitHub token; bug-labeled issues will be skipped (fix-message evidence only).")
    repos = pd.read_csv(a.repos)
    if "merged_agent_prs" in repos:  # biggest first, so they overlap with the small ones instead of running last
        repos = repos.sort_values("merged_agent_prs", ascending=False)
    skip = done_ids()
    jobs = [(i, int(r.repo_id), r.full_name, tokens[i % len(tokens)] if tokens else None)
            for i, r in enumerate(repos.itertuples()) if int(r.repo_id) not in skip]
    print(f"{len(jobs)} repos to mine ({len(skip)} already done)")
    os.makedirs("data", exist_ok=True)
    with Pool(a.workers) as pool, open(MANIFEST, "a") as m:
        for rec in pool.imap_unordered(work, jobs):
            m.write(json.dumps(rec, default=str) + "\n")
            m.flush()
            print(rec["status"], rec["full_name"], {k: rec.get(k) for k in ("landed", "prs", "fixes", "agent_links", "error")})
