"""Paths, the dataset pin, and a memory-capped DuckDB connection.

Shared by every model. Two things live here and nowhere else:

1. Where the pulled tables are. Models never download anything -- dataset/
   does that once, and a missing table is an error with instructions, not a
   silent empty result.
2. The pin check. The revision is READ from the file dataset/ wrote next to
   the data; it is never hardcoded here. A pin declared in two places
   eventually disagrees with itself, and this project has already lost weeks
   to a version check that returned a plausible wrong answer.
"""
import os
from pathlib import Path

def _find_root() -> Path:
    """Walk up until the directory holding both dataset/ and models/ is found.

    Searched rather than counted: this file has already moved one level
    deeper once (common/ -> common/aidev_common/), and a hardcoded
    parents[2] silently resolves to the wrong directory when that happens,
    leaving every path plausible and wrong.
    """
    here = Path(__file__).resolve()
    for d in here.parents:
        if (d / "dataset").is_dir() and (d / "models").is_dir():
            return d
    raise SystemExit(
        f"cannot locate the project root above {here}\n"
        f"  expected an ancestor directory containing both dataset/ and models/"
    )


ROOT = _find_root()
RAW = ROOT / "dataset" / "data" / "raw"
MODELS = ROOT / "models"

# The dataset stops here, so nothing after it is observable. A PR opened two
# days before this had two days in which to be sent back; one opened a year
# before had a year. Any label with an observation window has to say so.
DATA_CUTOFF = "2026-03-31"

# Every model shares one RAM budget on a 7.7 GB machine. Override per run:
#   DUCKDB_MEMORY=2GB uv run rework_risk/features.py
DUCKDB_MEMORY = os.environ.get("DUCKDB_MEMORY", "2GB")
DUCKDB_THREADS = int(os.environ.get("DUCKDB_THREADS", "2"))
DUCKDB_TMP = str(MODELS / ".tmp")

# Tables dataset/ pulls. Values say which are optional, and why -- so a model
# can degrade honestly instead of crashing or, worse, quietly dropping a
# feature group and reporting the number as if nothing were missing.
OPTIONAL = {
    "pr_timeline": "commit timing, draft->open, force-push (dataset/src/pull.py --only pr_timeline)",
    "pr_commit_size": "PR size, which is a REQUIRED baseline (dataset/src/pull_commit_size.py)",
}


def table(name: str, required: bool = True) -> str | None:
    """Return a POSIX path to a pulled table, or None if optional and absent."""
    p = RAW / f"{name}.parquet"
    if p.exists():
        return p.as_posix()
    if not required and name in OPTIONAL:
        return None
    hint = OPTIONAL.get(name, "dataset/src/pull.py")
    raise SystemExit(
        f"missing table: {p}\n"
        f"  pull it with:  cd {ROOT / 'dataset'} && uv run {hint}"
    )


def have(name: str) -> bool:
    return (RAW / f"{name}.parquet").exists()


def revision() -> str:
    """The pin the local data was actually fetched at, read off disk."""
    f = RAW / "dataset_revision.txt"
    if not f.exists():
        raise SystemExit(
            f"missing {f}\n"
            f"  the tables cannot be trusted without the pin they came from\n"
            f"  pull with:  cd {ROOT / 'dataset'} && uv run src/pull.py"
        )
    return f.read_text(encoding="utf-8").strip()


def connect():
    """DuckDB with the memory cap, spill directory and streaming COPY set.

    Backed by a scratch database FILE, not :memory:. An in-memory database
    cannot evict table data, so `CREATE TEMP TABLE` has to fit entirely in
    the cap and a 361,296-row intermediate died at 512 MB. With a file, the
    buffer manager spills and the same query runs in a fraction of the RAM.

    One file per process, removed on exit, so two stages running at once
    cannot fight over a database lock.
    """
    import atexit
    import os

    import duckdb
    Path(DUCKDB_TMP).mkdir(parents=True, exist_ok=True)
    db = Path(DUCKDB_TMP) / f"scratch_{os.getpid()}.duckdb"
    db.unlink(missing_ok=True)
    con = duckdb.connect(str(db))

    def _cleanup():
        try:
            con.close()
        except Exception:
            pass
        for p in (db, db.with_suffix(".duckdb.wal")):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass  # Windows may still hold it; .tmp/ is gitignored anyway

    atexit.register(_cleanup)
    con.execute(f"SET memory_limit='{DUCKDB_MEMORY}'")
    con.execute(f"SET temp_directory='{DUCKDB_TMP}'")
    con.execute("SET enable_progress_bar=false")
    # Nothing here depends on row order, and buffering a whole result to
    # preserve it is what killed the pr_timeline pull. See dataset/src/config.py.
    con.execute("SET preserve_insertion_order=false")
    con.execute(f"SET threads={DUCKDB_THREADS}")
    return con


def write_parquet(con, sql: str, out: Path, expect_min: int = 1) -> int:
    """COPY a query to parquet atomically, and refuse to write an empty table.

    A half-written file under its real name is worse than no file: the next
    run reads it as finished. mining/ and dataset/ both learned this the
    expensive way, so the pattern is the same here -- .part, check, rename.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".parquet.part")
    try:
        con.execute(f"COPY ({sql}) TO '{part.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        # read_parquet() explicitly: DuckDB picks its reader from the file
        # extension, and ".parquet.part" matches nothing. A bare FROM on the temp
        # name raises a Binder Error AFTER the COPY has already succeeded, and the
        # handler below would then delete a finished file.
        rows = con.execute(f"SELECT count(*) FROM read_parquet('{part.as_posix()}')").fetchone()[0]
        if rows < expect_min:
            raise RuntimeError(f"wrote {rows:,} rows, expected at least {expect_min:,}")
        part.replace(out)
        return rows
    except (Exception, KeyboardInterrupt):
        part.unlink(missing_ok=True)
        raise


def banner(what: str) -> None:
    print(f"{what}")
    print(f"  pin      {revision()}")
    print(f"  tables   {RAW}")
    print(f"  duckdb   {DUCKDB_MEMORY}, {DUCKDB_THREADS} thread(s)")
