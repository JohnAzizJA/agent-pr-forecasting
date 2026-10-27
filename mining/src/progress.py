"""Progress of a running mining job, from data/manifest.jsonl.

Usage:
  python progress.py            # print once
  python progress.py --watch    # refresh every 60 s (Ctrl+C to stop; the mining keeps running)
"""
import argparse
import json
import os
import time
from datetime import datetime

import pandas as pd
from pathlib import Path

# data/, logs/ and results/ are relative to the PROJECT ROOT, not the caller's
# cwd: these scripts live in src/ but their paths do not. Without this, running
# them from inside src/ would silently create a second, empty src/data/ tree.
os.chdir(Path(__file__).resolve().parents[1])

MANIFEST = "data/manifest.jsonl"


def show():
    repos = pd.read_csv("data/pilot_repos.csv")
    recs = [json.loads(l) for l in open(MANIFEST) if l.strip()] if os.path.exists(MANIFEST) else []
    last = {r["repo_id"]: r for r in recs}  # a retried repo counts once, with its latest status
    ok = [r for r in last.values() if r["status"] == "ok"]
    deferred = [r for r in last.values() if r["status"] == "deferred"]
    failed = [r for r in last.values() if r["status"] not in ("ok", "deferred")]
    prs_total = int(repos.merged_agent_prs.sum())
    done_ids = set(last)
    prs_done = int(repos[repos.repo_id.isin(done_ids)].merged_agent_prs.sum())

    print(f"\n{datetime.now():%H:%M:%S}")
    print(f"repos  : {len(last)} / {len(repos)} done  ({len(ok)} ok, {len(failed)} failed, "
          f"{len(deferred)} deferred as too large)")
    print(f"PRs    : {prs_done} / {prs_total}  ({100 * prs_done / max(prs_total, 1):.0f}%)")
    if recs:
        start = datetime.fromtimestamp(os.path.getmtime("data/pr_commits.parquet"))  # written right before mining
        elapsed = datetime.now() - start
        left = len(repos) - len(last)
        if len(last) and left:
            # repos are mined biggest first, so the per-repo pace overestimates what is left; PR pace underestimates
            eta = elapsed * (prs_total - prs_done) / max(prs_done, 1)
            print(f"elapsed: {str(elapsed).split('.')[0]}   rough time left: {str(eta).split('.')[0]} "
                  f"(finish ~{datetime.now() + eta:%a %H:%M})")
        print("latest :", ", ".join(f"{r['full_name']} ({r['status']})" for r in recs[-3:]))
    for r in failed[-5:]:
        print(f"failed : {r['full_name']}: {str(r.get('error', ''))[:90]}")
    clones = os.environ.get("CLONE_DIR", "../clones")  # repo root; cwd is the project root (see chdir above)
    if os.path.isdir(clones):
        print(f"mining now: {len([d for d in os.listdir(clones) if d.startswith('clone_')])} repos")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", action="store_true")
    a = ap.parse_args()
    while True:
        show()
        if not a.watch:
            break
        time.sleep(60)
