"""The dataset pin, and the paths the pull writes to.

This file is the ONE place the revision is declared. Models do not hardcode it;
they read data/raw/dataset_revision.txt, which pull.py writes next to the data
it fetched. A pin that exists in two places is a pin that will eventually
disagree with itself.
"""
import os
from pathlib import Path

# AIDev v5 is the `v5` tag of hao-li/AIDev. Pin the commit, never the tag or
# main: upstream main moves with new releases.
DATASET = "hao-li/AIDev"
REVISION = "b8dc67df93e7c11f6f20c84129db7232eb1ec253"
BASE = f"hf://datasets/{DATASET}@{REVISION}/"

# pr_task_type is not in v5. It is read, for that one table only, from
# hao-li/AIDev-7.6M: a frozen copy whose other tables are byte-identical to v5.
TASK_TYPE_DATASET = "hao-li/AIDev-7.6M"
TASK_TYPE_REVISION = "87c6c3b38ecaf4d689ac9d88c1905af44480aae7"
TASK_TYPE_BASE = f"hf://datasets/{TASK_TYPE_DATASET}@{TASK_TYPE_REVISION}/"

# The dataset stops here, so nothing after it is observable. Any label with an
# observation window has to account for PRs created close to this date.
DATA_CUTOFF = "2026-03-31"

RAW = Path("data/raw")
REVISION_FILE = RAW / "dataset_revision.txt"

# DuckDB spills to disk when a query exceeds memory. Cap it and name the spill
# directory, so a bad query fails loudly instead of quietly writing tens of GB
# of scratch -- 28 GB has happened once on this machine, which has 7.7 GB RAM
# and usually ~0.3 GB free.
# Overridable: on a machine with little free RAM, a smaller cap makes DuckDB
# spill to disk instead of competing with the OS. The COPY in pull.py streams,
# so a small cap costs little. A background pull was once killed by the OS with
# only 0.5 GB free.
DUCKDB_MEMORY = os.environ.get("DUCKDB_MEMORY", "3GB")
DUCKDB_TMP = ".tmp"
DUCKDB_THREADS = int(os.environ.get("DUCKDB_THREADS", "2"))


def connect():
    """A DuckDB connection with the memory cap and spill directory set."""
    import duckdb
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{DUCKDB_MEMORY}'")
    con.execute(f"SET temp_directory='{DUCKDB_TMP}'")
    con.execute("SET enable_progress_bar=false")
    # A COPY of a large scan buffers the whole result to keep input order.
    # Nothing here depends on row order -- the tables are keyed, not ordered --
    # so let DuckDB flush batches as it goes. Without this, copying the
    # 6,515,552-row pr_timeline died with "failed to allocate 45.4 MiB"
    # against a 512 MB cap. Fewer threads also means fewer parallel buffers,
    # which matters more than speed on a 7.7 GB machine.
    con.execute("SET preserve_insertion_order=false")
    con.execute(f"SET threads={DUCKDB_THREADS}")
    return con


def chdir_project_root():
    """Make data/ relative to dataset/, not to the caller's cwd.

    This script lives in src/ but its paths do not. Without this, running it
    from inside src/ would silently create a second, empty src/data/ tree --
    the same trap mining/ documents.
    """
    os.chdir(Path(__file__).resolve().parents[1])


def check_mining_pin():
    """Warn if mining/ was run against a different dataset commit.

    The mined git history and anything built from these tables must describe
    the same PRs. A silent mismatch is the worst failure mode this project has
    had: a version check that returned a plausible wrong answer cost weeks of
    measuring v4 data.
    """
    f = Path("../mining/data/dataset_revision.txt")
    if not f.exists():
        return
    recorded = f.read_text(encoding="utf-8").strip()
    expected = f"{DATASET}@{REVISION}"
    if recorded != expected:
        raise SystemExit(
            f"dataset pin mismatch\n"
            f"  mining/data/dataset_revision.txt : {recorded}\n"
            f"  dataset/src/config.py            : {expected}\n"
            f"Tables pulled here would not match the mined git history."
        )
