"""One command for the whole pipeline: checks -> select repos -> mine -> build labels -> summary + hand-check files.

Usage:
  python run_all.py                       # pilot: 20 repos, 4 workers
  python run_all.py --n-repos 1000 --workers 8
  python run_all.py --skip-select         # reuse data/pilot_repos.csv (e.g. after a crash; mining resumes)

Tokens (recommended): set GITHUB_TOKENS=tok1,tok2,... before running.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)


def step(title):
    print(f"\n{'=' * 70}\n{title}\n{'=' * 70}", flush=True)


def run(script, *args):
    t0 = time.time()
    r = subprocess.run([sys.executable, script, *args])
    if r.returncode != 0:
        sys.exit(f"\n{script} failed (exit code {r.returncode}). Fix the error above, then rerun "
                 f"(add --skip-select if repo selection already finished; finished repos are skipped).")
    print(f"[{script} done in {time.time() - t0:.0f}s]")


def checks():
    step("0. Checking setup")
    ok = True
    git = shutil.which("git")
    if not git:
        print("x git not found: install git 2.31 or newer"); ok = False
    else:
        v = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip()
        nums = [int(x) for x in re.findall(r"\d+", v)[:2]]
        if nums < [2, 31]:
            print(f"x {v}: need git 2.31 or newer"); ok = False
        else:
            print(f"ok {v}")
    for mod in ["duckdb", "pandas", "pyarrow", "pydriller", "requests"]:
        try:
            __import__(mod); print(f"ok {mod}")
        except ImportError:
            print(f"x {mod} missing: run  pip install -r config/requirements.txt"); ok = False
    tokens = [t for t in os.environ.get("GITHUB_TOKENS", os.environ.get("GITHUB_TOKEN", "")).split(",") if t]
    if tokens:
        print(f"ok {len(tokens)} GitHub token(s)")
    else:
        print("! no GITHUB_TOKENS set: bug-labeled issues will be skipped (commit messages only)")
    # CLONE_DIR must exist before disk_usage or mkdtemp touch it: an absent path
    # used to crash the setup check with a bare WinError 3, and tempfile.mkdtemp
    # would have failed the same way for every worker later on.
    clone_dir = os.environ.get("CLONE_DIR") or HERE
    try:
        os.makedirs(clone_dir, exist_ok=True)
    except OSError as e:
        print(f"x CLONE_DIR {clone_dir!r} cannot be created: {e}"); ok = False
    if os.path.isdir(clone_dir):
        free = shutil.disk_usage(clone_dir).free / 1e9
        print(f"{'ok' if free > 20 else '!'} {free:.0f} GB free disk at {clone_dir}"
              + ("" if free > 20 else " (20+ GB recommended)"))
    else:
        print(f"x CLONE_DIR {clone_dir!r} is not a directory"); ok = False
    if not ok:
        sys.exit("\nFix the items marked x, then rerun.")


def summary():
    step("4. Summary")
    import duckdb
    import pandas as pd
    recs = [json.loads(l) for l in open("data/manifest.jsonl") if l.strip()]
    m = pd.DataFrame(recs).drop_duplicates("repo_id", keep="last")
    print(f"repos: {len(m)}  ok: {(m.status == 'ok').sum()}  failed: {(m.status != 'ok').sum()}")
    failed = m[m.status != "ok"]
    if len(failed):
        print(failed[["full_name", "error"]].to_string(index=False))
    if "issue_status" in m:
        print("issue fetching:", m.issue_status.astype(str).str.split(":").str[0].value_counts().to_dict())
    q = lambda s: print(duckdb.sql(s))
    q("""SELECT match_method, COUNT(*) AS prs FROM read_parquet('data/mined/pr_landing/*.parquet', union_by_name=true)
         GROUP BY 1 ORDER BY 2 DESC""")
    q("""SELECT evidence, non_code_only, filtered_by, COUNT(*) AS fixes FROM read_parquet('data/mined/bug_fixes/*.parquet', union_by_name=true)
         GROUP BY ALL ORDER BY 4 DESC""")
    for col in ("szz_failed", "evidence_failed"):
        if col in m:
            print(f"{col}: {int(m[col].fillna(0).sum())} fixes")

    # Files for the hand check (open in Excel / Sheets)
    os.makedirs("data/check", exist_ok=True)
    duckdb.sql("""COPY (SELECT f.repo_id, f.fix_sha, f.evidence, f.issue_number, f.subject,
                        'https://github.com/' || m.full_name || '/commit/' || f.fix_sha AS url
                        FROM read_parquet('data/mined/bug_fixes/*.parquet', union_by_name=true) f
                        JOIN (SELECT DISTINCT repo_id, full_name FROM 'data/pilot_repos.csv') m USING (repo_id)
                        WHERE NOT f.non_code_only AND f.filtered_by IS NULL ORDER BY random() LIMIT 200)
                  TO 'data/check/bug_fixes_sample.csv' (HEADER)""")
    duckdb.sql("""COPY (SELECT s.inducing_pr_id AS pr_id, s.path, f.subject AS fix_subject,
                        'https://github.com/' || m.full_name || '/commit/' || s.fix_sha AS fix_url,
                        'https://github.com/' || m.full_name || '/pull/' || l.number AS pr_url
                        FROM (SELECT pr_id AS inducing_pr_id, repo_id, path, fix_sha, subject
                              FROM 'data/labels/label_links.parquet') s  -- only links that count toward labels
                        JOIN (SELECT DISTINCT repo_id, fix_sha, subject FROM read_parquet('data/mined/bug_fixes/*.parquet', union_by_name=true)) f USING (repo_id, fix_sha)
                        JOIN read_parquet('data/mined/pr_landing/*.parquet', union_by_name=true) l ON l.pr_id = s.inducing_pr_id
                        JOIN (SELECT DISTINCT repo_id, full_name FROM 'data/pilot_repos.csv') m ON m.repo_id = s.repo_id
                        ORDER BY random() LIMIT 200)
                  TO 'data/check/szz_links_sample.csv' (HEADER)""")
    duckdb.sql("""COPY (SELECT l.pr_id, l.number, l.agent, l.merged_at,
                        'https://github.com/' || m.full_name || '/pull/' || l.number AS pr_url
                        FROM read_parquet('data/mined/pr_landing/*.parquet', union_by_name=true) l
                        JOIN (SELECT DISTINCT repo_id, full_name FROM 'data/pilot_repos.csv') m USING (repo_id)
                        WHERE l.match_method = 'unmatched' ORDER BY random() LIMIT 200)
                  TO 'data/check/unmatched_prs_sample.csv' (HEADER)""")
    print("\nHand-check files (open each link, mark real / not real):")
    print("  data/check/bug_fixes_sample.csv     - are these real bug fixes?")
    print("  data/check/szz_links_sample.csv     - did this agent PR really introduce the fixed lines?")
    print("  data/check/unmatched_prs_sample.csv - why could these PRs not be matched?")
    print("Label table: data/labels/post_merge.parquet")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-repos", type=int, default=20)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--skip-select", action="store_true", help="reuse existing data/pilot_repos.csv")
    a = ap.parse_args()

    checks()
    if a.skip_select and os.path.exists("data/pilot_repos.csv"):
        step("1. Selecting repos (skipped: reusing data/pilot_repos.csv)")
    else:
        step(f"1. Selecting {a.n_repos} repos from AIDev-7.6M")
        run("src/select_targets.py", "--n-repos", str(a.n_repos))
    step("2. Mining (resumable: finished repos are skipped)")
    run("src/run.py", "--repos", "data/pilot_repos.csv", "--workers", str(a.workers))
    step("3. Building labels")
    run("src/build_labels.py")
    summary()
