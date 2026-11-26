"""DuckDB views over the local AIDev v5 tables, with the data cutoff applied.

Each view selects only the columns the project uses and parses timestamps to TIMESTAMP (UTC). The cutoff
(`core.config.AIDEV_CUTOFF`, inclusive) is applied as follows:
- tables with their own time column keep rows timed on or before the cutoff. Rows with no time are kept,
  because they cannot be dated: in `pr_timeline` every `committed` and `reviewed` event has no time;
- tables with a `pr_id` also keep only rows whose PR is in the cut `pull_request` view, so undated rows
  and tables with no time column (`pr_commits`, `pr_commit_details`, `related_issue`) are cut too;
- reference tables (`repository`, `all_repository`, `all_user`) describe repositories and accounts, not
  events, and are not cut.

`pr_commits` and `pr_timeline` carry no commit times, so their only commit order is the row order of the
file. Their views add `file_row_number` so that order survives filtering and joins.
"""

from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path

import duckdb

from core.config import AIDEV_CUTOFF, load_settings

TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "pull_request": (
        "id",
        "number",
        "repo_id",
        "agent",
        "user_id",
        "user",
        "title",
        "body",
        "state",
        "created_at",
        "closed_at",
        "merged_at",
    ),
    "pr_reviews": ("id", "pr_id", "user", "user_type", "state", "submitted_at", "body"),
    "pr_review_comments": (
        "id",
        "pull_request_review_id",
        "user",
        "user_type",
        "path",
        "diff_hunk",
        "position",
        "original_position",
        "commit_id",
        "original_commit_id",
        "body",
        "created_at",
        "in_reply_to_id",
        "pull_request_url",
    ),
    "pr_comments": ("id", "pr_id", "user", "user_type", "created_at", "body"),
    "pr_commits": ("sha", "pr_id", "author", "committer", "message"),
    "pr_commit_details": (
        "sha",
        "pr_id",
        "filename",
        "status",
        "additions",
        "deletions",
        "changes",
        "commit_stats_additions",
        "commit_stats_deletions",
        "patch",
    ),
    "pr_timeline": ("pr_id", "event", "commit_id", "created_at", "actor", "message"),
    "issue": ("id", "number", "title", "body", "user", "state", "created_at", "closed_at"),
    "related_issue": ("pr_id", "issue_id", "source"),
    "repository": ("id", "full_name", "language", "stars", "forks", "is_forked"),
    "all_repository": ("id", "full_name", "language", "stars", "forks", "is_forked"),
    "all_user": ("id", "login", "followers", "following", "created_at"),
}

TIMESTAMP_COLUMNS = frozenset({"created_at", "closed_at", "merged_at", "submitted_at"})
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

CUTOFF_COLUMN: dict[str, str] = {
    "pull_request": "created_at",
    "pr_reviews": "submitted_at",
    "pr_review_comments": "created_at",
    "pr_comments": "created_at",
    "pr_timeline": "created_at",
    "issue": "created_at",
}
ORDERED_BY_FILE = frozenset({"pr_commits", "pr_timeline"})


def connect(base: Path | None = None, tables: Iterable[str] | None = None) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB connection with one view per AIDev table, cut at the data cutoff.

    `base` is the folder of parquet files (default: `AIDEV_BASE`); `tables` limits the views created
    (default: all). `pull_request` is always created, since other views are cut through it.
    """
    folder = base if base is not None else load_settings().aidev_base
    wanted = set(TABLE_COLUMNS) if tables is None else set(tables) | {"pull_request"}
    unknown = wanted - set(TABLE_COLUMNS)
    if unknown:
        raise ValueError(f"unknown AIDev tables: {sorted(unknown)}")

    con = duckdb.connect()
    for table in TABLE_COLUMNS:
        if table in wanted:
            con.execute(_view_sql(table, folder))
    return con


def _view_sql(table: str, folder: Path) -> str:
    """The CREATE VIEW statement for one table."""
    path = folder / f"{table}.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"{path} is missing. Download the AIDev tables as dataset/README.md says.")
    source = path.as_posix().replace("'", "''")
    ordered = table in ORDERED_BY_FILE
    columns = [_column_sql(c) for c in TABLE_COLUMNS[table]] + (["file_row_number"] if ordered else [])
    select = f"SELECT {', '.join(columns)} FROM read_parquet('{source}', file_row_number = {ordered})"
    return f"CREATE VIEW {table} AS SELECT * FROM ({select}) WHERE {_cutoff_sql(table)}"


def _column_sql(column: str) -> str:
    """A column of the view, with timestamps parsed from their ISO text."""
    if column in TIMESTAMP_COLUMNS:
        return f"strptime({column}, '{TIMESTAMP_FORMAT}') AS {column}"
    return f'"{column}"'


def _cutoff_sql(table: str) -> str:
    """The WHERE condition that applies the data cutoff to one table."""
    conditions = []
    if table in CUTOFF_COLUMN:
        column = CUTOFF_COLUMN[table]
        end = AIDEV_CUTOFF + timedelta(days=1)
        conditions.append(f"({column} IS NULL OR {column} < TIMESTAMP '{end.isoformat()}')")
    if "pr_id" in TABLE_COLUMNS[table]:
        conditions.append("pr_id IN (SELECT id FROM pull_request)")
    return " AND ".join(conditions) or "TRUE"
