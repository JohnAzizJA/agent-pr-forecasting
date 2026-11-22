"""Derive PR size per commit from pr_commit_details, without reading `patch`.

Why this is a separate script. `pr_commit_details` is 12,116,310 rows and
carries `patch`, which is the single most expensive column in the dataset --
src/pull.py refuses to touch the table for exactly that reason. But the
project has a binding rule that **every model must beat PR size**, and size
exists nowhere else: `pull_request` has no additions, deletions or
changed-files columns, and neither does `pr_commits`. So the baseline the
rules demand is unobtainable without this one careful read.

Careful means two things:

  no `patch`, and no `filename`. Parquet is columnar, so naming the six
  columns we want means the rest is never fetched. Dropping `filename` alone
  removes the largest remaining column, and `count(*)` already gives the
  number of file rows per commit, which is what size means here.

  per COMMIT, not per PR. A per-PR total would cover commits pushed after the
  review, and for the broad label those commits ARE the thing being
  predicted. Keeping `sha` lets features.py keep only commits whose timeline
  `committed` event is at or before the PR's open time.

Output: data/raw/pr_commit_size.parquet, one row per (pr_id, sha).

  uv run src/pull_commit_size.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

config.chdir_project_root()

OUT = config.RAW / "pr_commit_size.parquet"

# `commit_stats_*` are per-commit totals repeated on every file row, so max()
# takes them once. The sums of the per-file columns are kept beside them as a
# cross-check: the two disagree when a commit's file list was truncated by the
# GitHub API, and a silent disagreement is worse than a visible one.
SQL = """
SELECT pr_id,
       sha,
       count(*)                      AS file_touches,
       max(commit_stats_additions)   AS additions,
       max(commit_stats_deletions)   AS deletions,
       sum(additions)                AS file_additions,
       sum(deletions)                AS file_deletions
FROM '{base}pr_commit_details.parquet'
GROUP BY 1, 2
"""


def main() -> None:
    print(f"dataset {config.DATASET}@{config.REVISION[:8]}")
    print(f"into    {OUT}")
    if OUT.exists():
        print(f"\n  already present ({OUT.stat().st_size / 1e6:.1f} MB); delete it to re-pull")
        raise SystemExit(0)

    config.check_mining_pin()
    config.RAW.mkdir(parents=True, exist_ok=True)
    con = config.connect()

    print("\n  reading 6 of 14 columns from a 12,116,310-row table; `patch` and")
    print("  `filename` are never fetched. This is network-bound, not CPU-bound.")
    t0 = time.time()
    part = OUT.with_suffix(".parquet.part")
    try:
        con.execute(f"COPY ({SQL.format(base=config.BASE)}) TO '{part.as_posix()}' "
                    f"(FORMAT PARQUET, COMPRESSION ZSTD)")
        # read_parquet() explicitly -- a bare FROM cannot bind ".parquet.part",
        # and it would raise only AFTER the copy succeeded, whereupon the
        # handler below deletes a finished download. That already cost one run.
        rows = con.execute(f"SELECT count(*) FROM read_parquet('{part.as_posix()}')").fetchone()[0]
        # pr_commits has 1,718,829 rows, one per PR commit, so the distinct
        # (pr_id, sha) count here should be in the same order. Far below that
        # means a truncated read, not a small dataset.
        if rows < 1_000_000:
            raise RuntimeError(f"only {rows:,} commits; expected over 1,000,000 "
                               f"(pr_commits has 1,718,829)")
        part.replace(OUT)
    except (Exception, KeyboardInterrupt) as e:
        part.unlink(missing_ok=True)
        raise SystemExit(f"  FAILED {type(e).__name__}: {e}")

    mb = OUT.stat().st_size / 1e6
    print(f"\n  pulled {rows:,} commits  {mb:.1f} MB  {time.time() - t0:.1f}s")

    chk = con.execute(f"""
        SELECT count(*) FILTER (WHERE additions IS DISTINCT FROM file_additions),
               count(*) FILTER (WHERE deletions IS DISTINCT FROM file_deletions),
               median(file_touches), max(file_touches), median(additions + deletions)
        FROM '{OUT.as_posix()}'
    """).fetchone()
    print(f"  commit totals disagreeing with the per-file sums: "
          f"{chk[0]:,} additions, {chk[1]:,} deletions")
    print(f"  median files/commit {chk[2]:.0f}, max {chk[3]:,}, median churn {chk[4]:.0f}")
    print("\n  a disagreement above means GitHub truncated that commit's file list")
    print("  (it caps at 300 files); prefer the `additions`/`deletions` columns.")


if __name__ == "__main__":
    main()
