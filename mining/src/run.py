"""Mine many repos in parallel, resumably. Finished repos are skipped on rerun.

Usage:
  export GITHUB_TOKENS=ghp_aaa,ghp_bbb     # one or more tokens (comma-separated); spread across workers
  python run.py --repos data/pilot_repos.csv --workers 4
"""
import argparse
import json
import os
import re
import socket
import shutil
import stat
import sys
import tempfile
import time
import traceback
from multiprocessing import Pool

import pandas as pd

from mine_repo import Deferred, mine
from pathlib import Path

# data/, logs/ and results/ are relative to the PROJECT ROOT, not the caller's
# cwd: these scripts live in src/ but their paths do not. Without this, running
# them from inside src/ would silently create a second, empty src/data/ tree.
os.chdir(Path(__file__).resolve().parents[1])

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


NET_DOWN = re.compile(r"could not resolve host|temporary failure in name resolution|network is unreachable"
                     r"|failed to connect to|connection timed out|could not resolve proxy", re.I)
NET_WAIT = int(os.environ.get("NET_WAIT", 60))      # seconds to wait before retrying
NET_TRIES = int(os.environ.get("NET_TRIES", 10))    # how many times


def network_up():
    try:
        socket.getaddrinfo("github.com", 443)
        return True
    except OSError:
        return False


def new_tmp():
    """A fresh clone dir, creating CLONE_DIR first.

    CLONE_DIR has gone missing mid-run twice. Whatever removes it (cleanup
    tooling, an antivirus sweep, a stray rmtree), mkdtemp then raises WinError 3
    and -- because the exception escaped work() -- killed the whole Pool and
    aborted the run. Recreating it here costs nothing and removes the failure
    mode entirely.
    """
    d = os.environ.get("CLONE_DIR") or None
    if d:
        os.makedirs(d, exist_ok=True)
    return tempfile.mkdtemp(prefix="clone_", dir=d)


def work(args):
    """Always returns a record. Never raises.

    pool.imap_unordered re-raises a worker exception in the parent, which ends
    the run: a single mkdtemp failure threw away 484 queued repos. Anything
    unexpected is now recorded as a failed repo -- and failed repos are retried
    on the next run -- so one bad repo can no longer stop the other 483.
    """
    try:
        return _work(args)
    except Exception as e:
        return dict(repo_id=int(args[1]), full_name=args[2], status="failed", seconds=0,
                    error=f"{type(e).__name__}: {str(e)[:300]}",
                    trace=traceback.format_exc()[-800:])


def _work(args):
    i, repo_id, full_name, token = args
    targets = pd.read_parquet("data/mining_targets.parquet", filters=[("repo_id", "==", repo_id)])
    pr_commits = None  # the PRs' own commits (select_targets.py v4.5+), used to map rebase merges
    if os.path.exists("data/pr_commits.parquet"):
        pr_commits = pd.read_parquet("data/pr_commits.parquet", filters=[("pr_id", "in", list(targets.pr_id))])
    tmp = new_tmp()
    t0 = time.time()
    # A DNS outage used to burn through the repo list at ~1 repo/second, marking
    # every one "failed" in 0s: one blip cost 12 repos, and a two-minute one
    # would have consumed the whole run. So a network error waits for the
    # network instead of being recorded as a verdict about the repo.
    try:
        for attempt in range(NET_TRIES):
            try:
                stats = mine(repo_id, full_name, targets, os.path.join(tmp, "repo"), token, pr_commits)
                rec = dict(repo_id=repo_id, full_name=full_name, status="ok",
                           seconds=round(time.time() - t0), **stats)
                break
            except Deferred:
                raise
            except Exception as e:
                if not NET_DOWN.search(str(e)) or attempt == NET_TRIES - 1:
                    raise
                print(f"  network down, waiting {NET_WAIT}s "
                      f"(attempt {attempt + 1}/{NET_TRIES}): {full_name}", flush=True)
                remove_tree(tmp)
                tmp = new_tmp()
                deadline = time.time() + NET_WAIT * NET_TRIES
                while not network_up() and time.time() < deadline:
                    time.sleep(NET_WAIT)
    except Deferred as e:  # too large for this run; retried on rerun, mined with MINE_LARGE=1
        rec = dict(repo_id=repo_id, full_name=full_name, status="deferred", seconds=round(time.time() - t0), error=str(e))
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
            print(rec["status"], rec["full_name"], {k: rec.get(k) for k in ("landed", "prs", "fixes", "agent_links", "error")},
                  flush=True)  # stdout is block-buffered when redirected to a log file
