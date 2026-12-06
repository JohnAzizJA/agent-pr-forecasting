"""The cut of `pr_commit_details`: per-file patches of the reviewed PRs only, in one small local file.

The correction corpus, the forecast's file level and the AI-review signal need per-file patches, but the
AIDev file is 12.4 GB, mostly `patch`. This step keeps `KEPT_COLUMNS` for the base-table PRs
(force-pushed ones included, flagged in the base table) that have at least one inline review comment from
a human or an AI reviewer (`core.accounts`). DuckDB streams the file from disk to the output, so it is
never loaded whole into memory. Rows whose patch is missing (very large or license-masked files) are kept
and counted.

Run it after the base table: `uv run python -m core.commit_details`.
"""

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb

from core import accounts, aidev
from core.config import interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "pr_reviews", "pr_review_comments", "pr_commit_details")
KEPT_COLUMNS = ("sha", "pr_id", "filename", "status", "additions", "deletions", "patch")
INTEGER_COLUMNS = frozenset({"pr_id", "additions", "deletions"})
"""Kept columns saved as BIGINT (AIDev stores the line counts as DOUBLE)."""
REVIEWER_GROUPS = (accounts.Group.HUMAN, accounts.Group.AI_REVIEWER)

DUCKDB_MEMORY_LIMIT = "3GB"
"""Memory cap for the cut; DuckDB spills to `duckdb_temp` beyond it, so the machine never runs out."""
DUCKDB_THREADS = 2
"""Fewer threads means fewer row groups in memory at once while streaming the 12.4 GB file."""


@dataclass(frozen=True)
class Counts:
    """What the cut kept and dropped, measured on one run."""

    base_prs: int
    reviewed_prs: int
    kept_prs: int
    rows: int
    rows_missing_patch: int
    prs_with_missing_patch: int
    missing_no_file: int
    """Placeholder rows of commits with no listed file: nothing to diff."""
    missing_no_line_change: int
    """Files that changed no lines (binary files, pure renames, mode changes): GitHub has no text diff."""
    missing_with_line_change: int
    """Files that changed lines but have no patch: very large or license-masked files."""


def build(con: duckdb.DuckDBPyConnection, base_table: Path, output: Path) -> Counts:
    """Write the cut to `output` from the views of `core.aidev.connect(tables=TABLES)` and count it."""
    accounts.register(con)
    con.execute(
        f"CREATE OR REPLACE TEMP VIEW base AS SELECT pr_id FROM read_parquet('{_quoted(base_table)}')"
    )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE reviewed_prs AS
        SELECT DISTINCT CAST(r.pr_id AS BIGINT) AS pr_id
        FROM pr_review_comments c
        JOIN pr_reviews r ON r.id = c.pull_request_review_id
        JOIN pull_request p ON p.id = r.pr_id
        WHERE account_group(c."user", p."user", p.agent, c.in_reply_to_id IS NULL)
              IN ({", ".join(f"'{group}'" for group in REVIEWER_GROUPS)})
    """)
    con.execute(
        "CREATE OR REPLACE TEMP TABLE kept_prs AS SELECT pr_id FROM base JOIN reviewed_prs USING (pr_id)"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    columns = ", ".join(
        f"CAST({column} AS BIGINT) AS {column}" if column in INTEGER_COLUMNS else column
        for column in KEPT_COLUMNS
    )
    con.execute(f"""
        COPY (
            SELECT {columns}
            FROM pr_commit_details
            WHERE CAST(pr_id AS BIGINT) IN (SELECT pr_id FROM kept_prs)
        ) TO '{_quoted(output)}' (FORMAT parquet, COMPRESSION zstd)
    """)
    missing = "(patch IS NULL OR patch = '')"
    changed_lines = "coalesce(additions, 0) + coalesce(deletions, 0)"
    cut = f"read_parquet('{_quoted(output)}')"
    missing_where = f"SELECT count(*) FROM {cut} WHERE {missing} AND"
    return Counts(
        base_prs=_count(con, "SELECT count(*) FROM base"),
        reviewed_prs=_count(con, "SELECT count(*) FROM reviewed_prs"),
        kept_prs=_count(con, "SELECT count(*) FROM kept_prs"),
        rows=_count(con, f"SELECT count(*) FROM {cut}"),
        rows_missing_patch=_count(con, f"SELECT count(*) FROM {cut} WHERE {missing}"),
        prs_with_missing_patch=_count(con, f"SELECT count(DISTINCT pr_id) FROM {cut} WHERE {missing}"),
        missing_no_file=_count(con, f"{missing_where} filename IS NULL"),
        missing_no_line_change=_count(con, f"{missing_where} filename IS NOT NULL AND {changed_lines} = 0"),
        missing_with_line_change=_count(con, f"{missing_where} filename IS NOT NULL AND {changed_lines} > 0"),
    )


def stream_settings(con: duckdb.DuckDBPyConnection, temp_directory: Path) -> None:
    """Cap memory and let DuckDB write the cut as it reads, instead of buffering to keep row order."""
    temp_directory.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET memory_limit = '{DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET threads = {DUCKDB_THREADS}")
    con.execute(f"SET temp_directory = '{_quoted(temp_directory)}'")
    con.execute("SET preserve_insertion_order = false")


def main() -> None:
    """Cut the local `pr_commit_details` down to the reviewed base-table PRs, under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    if not paths.base_table.is_file():
        raise FileNotFoundError(
            f"{paths.base_table} is missing. Run `uv run python -m core.base_table` first."
        )
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    stream_settings(con, paths.duckdb_temp)
    counts = build(con, paths.base_table, paths.commit_details)
    size_mb = paths.commit_details.stat().st_size / 1e6
    paths.commit_details_steps.write_text(
        json.dumps(asdict(counts) | {"size_mb": round(size_mb, 1)}, indent=2) + "\n", encoding="utf-8"
    )
    for name, value in asdict(counts).items():
        logger.info("%-24s %12d", name, value)
    logger.info("Saved %s (%.1f MB) and %s", paths.commit_details, size_mb, paths.commit_details_steps)


def _quoted(path: Path) -> str:
    """A path as a SQL string literal body."""
    return path.as_posix().replace("'", "''")


def _count(con: duckdb.DuckDBPyConnection, query: str) -> int:
    """The single number a COUNT query returns."""
    row = con.execute(query).fetchone()
    return int(row[0]) if row else 0


if __name__ == "__main__":
    main()
