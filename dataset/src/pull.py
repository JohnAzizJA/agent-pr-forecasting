"""Copy the AIDev tables the project needs from HuggingFace to data/raw/.

Everything downstream reads the local copy, so cleaning, labelling and training
run offline and in seconds instead of re-reading the pinned remote parquet over
the network every time.

Writes one parquet per table into data/raw/, plus data/raw/dataset_revision.txt
so the pin travels with the data. Files already present are skipped, so
re-running is cheap; --force re-pulls.

NOT pulled: pr_commit_details. 12,116,310 rows carrying `patch`, which is
gigabytes. Nothing planned needs it, and a careless read of it is the most
expensive mistake available in this dataset. If something later needs per-file
patches, read it remotely with a column list and a predicate -- never whole.

Usage:
  uv run src/pull.py                      # pull whatever is missing
  uv run src/pull.py --dry-run            # list what would be pulled
  uv run src/pull.py --force              # re-pull everything
  uv run src/pull.py --only pr_reviews    # one table
  uv run src/pull.py --verify             # row counts of what is on disk
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config

config.chdir_project_root()

# pr_timeline is 6,515,552 rows and only these events matter. The counts are
# measured at the pin. `committed` is the important one: it carries the commit
# timing that pr_commits lacks entirely, which is what makes a "did new code
# follow the review?" label possible at all.
TIMELINE_EVENTS = (
    "committed",              # 1,722,098 rows / 359,858 PRs -- commit timing
    "reviewed",               #   379,286 / 155,733
    "merged",                 #   248,524 / 248,420 -- commit_id is the merge SHA
    "closed",                 #   344,409 / 340,495
    "head_ref_force_pushed",  #   107,345 /  45,247
    "ready_for_review",       #    93,054 /  91,330 -- draft -> open moment
    "convert_to_draft",
    "auto_merge_enabled",
)

# SELECT * for the small tables: an explicit column list would silently drop a
# column upstream adds, and each of these fits in memory comfortably.
TABLES = {
    "pull_request": "SELECT * FROM '{base}pull_request.parquet'",
    "repository": "SELECT * FROM '{base}repository.parquet'",
    "pr_reviews": "SELECT * FROM '{base}pr_reviews.parquet'",
    "pr_review_comments": "SELECT * FROM '{base}pr_review_comments.parquet'",
    "pr_comments": "SELECT * FROM '{base}pr_comments.parquet'",
    "pr_commits": "SELECT * FROM '{base}pr_commits.parquet'",
    "related_issue": "SELECT * FROM '{base}related_issue.parquet'",
    "issue": "SELECT * FROM '{base}issue.parquet'",
    "all_user": "SELECT * FROM '{base}all_user.parquet'",
    # Not in v5: read from the frozen hao-li/AIDev-7.6M copy (config.TASK_TYPE_BASE),
    # the only table that does not come from config.BASE. RQ7 (do different
    # agents fail on the same kinds of tasks) needs it.
    "pr_task_type": "SELECT * FROM '" + config.TASK_TYPE_BASE + "pr_task_type.parquet'",
    "pr_timeline": (
        "SELECT pr_id, event, commit_id, created_at, actor, message "
        "FROM '{base}pr_timeline.parquet' WHERE event IN " + str(TIMELINE_EVENTS)
    ),
}

# Row counts measured at the pin. A pulled table that does not match is a
# truncated download or a changed upstream -- either way, do not build on it.
EXPECTED_ROWS = {
    "pull_request": 361296,
    "repository": 25402,
    "pr_reviews": 541831,
    "pr_review_comments": 291248,
    "pr_comments": 676098,
    "pr_commits": 1718829,
    "related_issue": 100050,
    "issue": 72664,
    "pr_task_type": 32702,  # measured at config.TASK_TYPE_REVISION
    # Filtered to the 8 events in TIMELINE_EVENTS, so this is the count AFTER
    # the WHERE clause, not the 6,515,552 rows upstream.
    "pr_timeline": 2910807,
}

ap = argparse.ArgumentParser()
ap.add_argument("--force", action="store_true", help="re-pull tables already on disk")
ap.add_argument("--only", nargs="*", metavar="TABLE", help="pull only these tables")
ap.add_argument("--dry-run", action="store_true", help="say what would be pulled, pull nothing")
ap.add_argument("--verify", action="store_true", help="row-count what is on disk, pull nothing")
a = ap.parse_args()

wanted = a.only or list(TABLES)
unknown = [t for t in wanted if t not in TABLES]
if unknown:
    raise SystemExit(f"unknown table(s): {unknown}\nknown: {list(TABLES)}")


def verify():
    """Row-count every pulled table against the counts measured at the pin."""
    con = config.connect()
    print(f"{'table':<22} {'rows':>12} {'expected':>12}  {'MB':>8}")
    bad = 0
    for name in TABLES:
        f = config.RAW / f"{name}.parquet"
        if not f.exists():
            print(f"{name:<22} {'MISSING':>12}")
            bad += 1
            continue
        rows = con.execute(f"SELECT count(*) FROM '{f.as_posix()}'").fetchone()[0]
        exp = EXPECTED_ROWS.get(name)
        mb = f.stat().st_size / 1e6
        flag = ""
        if exp is not None and rows != exp:
            flag = "  <-- MISMATCH"
            bad += 1
        print(f"{name:<22} {rows:>12,} {('-' if exp is None else f'{exp:,}'):>12}  {mb:>8.1f}{flag}")
    print()
    print("all tables match" if bad == 0 else f"{bad} table(s) missing or mismatched")
    return 1 if bad else 0


if a.verify:
    raise SystemExit(verify())

config.check_mining_pin()
config.RAW.mkdir(parents=True, exist_ok=True)
config.REVISION_FILE.write_text(f"{config.DATASET}@{config.REVISION}\n", encoding="utf-8")

print(f"dataset {config.DATASET}@{config.REVISION[:8]}")
print(f"into    {config.RAW.resolve()}\n")

if a.dry_run:
    for name in wanted:
        state = "present" if (config.RAW / f"{name}.parquet").exists() else "MISSING"
        print(f"  {state:<8} {name}")
    raise SystemExit(0)

con = config.connect()
total_mb = 0.0
pulled = failed = 0
for name in wanted:
    out = config.RAW / f"{name}.parquet"
    if out.exists() and not a.force:
        mb = out.stat().st_size / 1e6
        total_mb += mb
        print(f"  skip   {name:<20} {mb:>8.1f} MB  (already pulled)")
        continue
    sql = TABLES[name].format(base=config.BASE)
    t0 = time.time()
    # Write to a .part file and rename only once the COPY has returned. A table
    # is then either absent or complete -- never half-written under its real
    # name. This matters because the loop above SKIPS a file that already
    # exists: pr_timeline was once killed mid-write and left a 0-byte file that
    # the next run would happily have accepted as "already pulled".
    part = out.with_suffix(".parquet.part")
    try:
        # COPY streams straight to disk, so a wide table never has to fit in RAM.
        con.execute(f"COPY ({sql}) TO '{part.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        # read_parquet() explicitly: DuckDB picks its reader from the file
        # extension, and ".parquet.part" matches nothing. A bare FROM on the temp
        # name raises a Binder Error AFTER the COPY has already succeeded, and the
        # handler below would then delete a finished file.
        rows = con.execute(f"SELECT count(*) FROM read_parquet('{part.as_posix()}')").fetchone()[0]
        exp = EXPECTED_ROWS.get(name)
        if exp is not None and rows != exp:
            raise RuntimeError(f"row count {rows:,}, expected {exp:,}")
        part.replace(out)
    except (Exception, KeyboardInterrupt) as e:
        # Fail loudly per table but keep going: one table missing upstream
        # should not throw away the ten that downloaded fine.
        part.unlink(missing_ok=True)
        print(f"  FAILED {name:<20} {type(e).__name__}: {str(e)[:120]}")
        failed += 1
        continue
    mb = out.stat().st_size / 1e6
    total_mb += mb
    pulled += 1
    print(f"  pulled {name:<20} {mb:>8.1f} MB  {rows:>10,} rows  {time.time()-t0:>6.1f}s")

print(f"\n  {'total on disk':<27} {total_mb:>8.1f} MB   ({pulled} pulled, {failed} failed)")
print("\nnow run:  uv run src/pull.py --verify")
