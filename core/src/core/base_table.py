"""The base table: one row per agent PR in AIDev-pop, the rows every model starts from.

Built from the `core.aidev` views: the PR with its repository, agent, author, times and state, its number
of commits (`pr_commits`), its size (`pr_commit_details`, never `patch`), and whether it was force-pushed
(`head_ref_force_pushed` in the uncut `pr_timeline`, since commits come from the later snapshot). The
saved table keeps force-pushed PRs with their flag; `register()` leaves them out unless asked. Sources
and caveats are in `core/README.md`.

Run it with `uv run python -m core.base_table`.
"""

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb

from core import aidev
from core.config import AIDEV_CUTOFF, interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "repository", "pr_commits", "pr_commit_details")
FORCE_PUSH_EVENT = "head_ref_force_pushed"
TABLE_NAME = "base_prs"

BUILD_SQL = f"""
CREATE OR REPLACE TABLE {TABLE_NAME}_all AS
WITH commits AS (
    SELECT DISTINCT pr_id, sha FROM pr_commits
),
commit_sizes AS (
    SELECT
        pr_id,
        sha,
        CAST(any_value(commit_stats_additions) AS BIGINT) AS additions,
        CAST(any_value(commit_stats_deletions) AS BIGINT) AS deletions
    FROM pr_commit_details
    GROUP BY pr_id, sha
),
files AS (
    SELECT pr_id, CAST(count(DISTINCT filename) AS BIGINT) AS files_changed
    FROM pr_commit_details
    GROUP BY pr_id
),
per_pr AS (
    SELECT
        c.pr_id,
        count(*) AS n_commits,
        count(s.sha) AS n_commits_with_size,
        CAST(sum(s.additions) AS BIGINT) AS additions,
        CAST(sum(s.deletions) AS BIGINT) AS deletions
    FROM commits c
    LEFT JOIN commit_sizes s USING (pr_id, sha)
    GROUP BY c.pr_id
),
force_pushed AS (
    SELECT DISTINCT pr_id FROM raw_force_pushes
)
SELECT
    CAST(p.id AS BIGINT) AS pr_id,
    CAST(p.repo_id AS BIGINT) AS repo_id,
    r.full_name AS repository,
    p.agent,
    p."user" AS author,
    p.created_at,
    p.merged_at,
    p.closed_at,
    p.state,
    f.files_changed,
    c.additions,
    c.deletions,
    CAST(coalesce(c.n_commits, 0) AS BIGINT) AS n_commits,
    coalesce(c.n_commits > 0 AND c.n_commits_with_size = c.n_commits, false) AS size_complete,
    fp.pr_id IS NOT NULL AS force_pushed
FROM pull_request p
JOIN repository r ON r.id = p.repo_id
LEFT JOIN per_pr c ON c.pr_id = p.id
LEFT JOIN files f ON f.pr_id = p.id
LEFT JOIN force_pushed fp ON fp.pr_id = p.id
ORDER BY pr_id
"""


@dataclass(frozen=True)
class Step:
    """One filtering step: rows left after it, rows it dropped and why."""

    step: str
    rows: int
    dropped: int
    reason: str


def build(con: duckdb.DuckDBPyConnection, raw: Path) -> list[Step]:
    """Create the table `base_prs_all` in `con` (views from `core.aidev.connect`) and count each step.

    `raw` is the folder of uncut AIDev files: `pull_request` is read to count what the cutoff drops, and
    `pr_timeline` to flag every force push, also those after the cutoff, because `pr_commits` and
    `pr_commit_details` come from the later snapshot and already show the rewritten history.
    """
    timeline = _raw_file(raw, "pr_timeline")
    con.execute(
        "CREATE OR REPLACE TEMP VIEW raw_force_pushes AS "
        f"SELECT pr_id FROM read_parquet('{timeline}') WHERE event = '{FORCE_PUSH_EVENT}'"
    )
    con.execute(BUILD_SQL)
    counts = [
        _count(con, f"SELECT count(*) FROM read_parquet('{_raw_file(raw, 'pull_request')}')"),
        _count(con, "SELECT count(*) FROM pull_request"),
        _count(con, f"SELECT count(*) FROM {TABLE_NAME}_all"),
        _count(con, f"SELECT count(*) FROM {TABLE_NAME}_all WHERE NOT force_pushed"),
    ]
    names_and_reasons = [
        ("AIDev-pop pull_request", "all agent PRs in the pinned AIDev v5 file"),
        (f"created on or before {AIDEV_CUTOFF}", "the data cutoff (core.aidev)"),
        ("with a known repository", "PRs whose repo_id is not in the repository table"),
        ("not force-pushed (default)", f"a {FORCE_PUSH_EVENT} event breaks the commit order"),
    ]
    previous = counts[0]
    steps = []
    for (name, reason), rows in zip(names_and_reasons, counts, strict=True):
        steps.append(Step(step=name, rows=rows, dropped=previous - rows, reason=reason))
        previous = rows
    return steps


def register(con: duckdb.DuckDBPyConnection, table: Path, include_force_pushed: bool = False) -> None:
    """Add the view `base_prs` over the saved base table; force-pushed PRs are left out by default."""
    source = table.as_posix().replace("'", "''")
    where = "TRUE" if include_force_pushed else "NOT force_pushed"
    con.execute(
        f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}') WHERE {where}"
    )


def write(con: duckdb.DuckDBPyConnection, steps: list[Step], table: Path, steps_file: Path) -> None:
    """Save `base_prs_all` as parquet and the step counts as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {TABLE_NAME}_all TO '{target}' (FORMAT parquet)")
    steps_file.write_text(json.dumps([asdict(step) for step in steps], indent=2) + "\n", encoding="utf-8")


def main() -> None:
    """Build the base table from the local AIDev copy and save it under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    steps = build(con, settings.aidev_base)
    write(con, steps, paths.base_table, paths.base_table_steps)
    for step in steps:
        logger.info("%-32s %9d rows  %8d dropped  (%s)", step.step, step.rows, step.dropped, step.reason)
    logger.info("Saved %s and %s", paths.base_table, paths.base_table_steps)


def _raw_file(raw: Path, table: str) -> str:
    """The uncut parquet file of one AIDev table, quoted for SQL."""
    return (raw / f"{table}.parquet").as_posix().replace("'", "''")


def _count(con: duckdb.DuckDBPyConnection, query: str) -> int:
    """The single number a COUNT query returns."""
    row = con.execute(query).fetchone()
    return int(row[0]) if row else 0


if __name__ == "__main__":
    main()
