"""History features: what earlier agent PRs of the same repository did to the files a PR touches.

Computed with DuckDB over the `core.aidev` views, AIDev only (no mining), so the correction forecast
and the AI-review signal share one definition:
- per PR and file: how many earlier PRs of the repository changed the file (`earlier_changes`) and how
  many human inline review comments those PRs drew on it (`earlier_human_comments`);
- per PR: the number of earlier PRs, the file counts summed and maxed over the PR's files, and the
  repository's earlier outcome rate, from a PR-level label the caller passes in (the `rework` argument,
  named before the forecast replaced the rework model; the forecast passes its whether label).

No peeking. Each model passes its own prediction moment `as_of` per PR (default: the PR's `created_at`).
Only PRs created strictly before the PR's own `created_at`, and before `as_of`, count as earlier. Comments
also count only when posted before `as_of`, and a rework outcome only when the earlier PR was closed
before `as_of`, so nothing still unknown at the prediction moment is used.

Known limits:
- commits have no dates, so an earlier PR's files are all files of its commits in the snapshot, which can
  include commits pushed after `as_of`;
- files are matched by path, so a renamed file starts with no history;
- earlier PRs come from the cut `pull_request` view, force-pushed PRs included: they still happened.

PRs and files with no history get 0 counts and a NULL (missing) rework rate; `coverage()` counts them.
"""

import logging
from dataclasses import dataclass

import duckdb

from core import accounts
from core.accounts import Group

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "pr_reviews", "pr_review_comments", "pr_commit_details")
"""The `core.aidev` views `build()` reads."""

FILE_TABLE = "file_history"
PR_TABLE = "pr_history"

TARGETS_SQL = """
CREATE OR REPLACE TEMP TABLE history_targets AS
SELECT
    CAST(t.pr_id AS BIGINT) AS pr_id,
    CAST(p.repo_id AS BIGINT) AS repo_id,
    p.created_at,
    coalesce(t.as_of, p.created_at) AS as_of
FROM {prs} t
JOIN pull_request p ON CAST(p.id AS BIGINT) = CAST(t.pr_id AS BIGINT)
"""

TOUCHES_SQL = """
CREATE OR REPLACE TEMP TABLE history_touches AS
SELECT DISTINCT CAST(p.repo_id AS BIGINT) AS repo_id, d.filename, CAST(p.id AS BIGINT) AS pr_id, p.created_at
FROM pr_commit_details d
JOIN pull_request p ON CAST(p.id AS BIGINT) = CAST(d.pr_id AS BIGINT)
WHERE CAST(p.repo_id AS BIGINT) IN (SELECT repo_id FROM history_targets)
"""

HUMAN_COMMENTS_SQL = f"""
CREATE OR REPLACE TEMP TABLE history_human_comments AS
SELECT
    CAST(p.repo_id AS BIGINT) AS repo_id,
    c.path AS filename,
    p.created_at AS pr_created_at,
    c.created_at
FROM pr_review_comments c
JOIN pr_reviews r ON CAST(r.id AS BIGINT) = CAST(c.pull_request_review_id AS BIGINT)
JOIN pull_request p ON CAST(p.id AS BIGINT) = CAST(r.pr_id AS BIGINT)
WHERE c.path IS NOT NULL
  AND CAST(p.repo_id AS BIGINT) IN (SELECT repo_id FROM history_targets)
  AND account_group(c."user", p."user", p.agent, c.in_reply_to_id IS NULL) = '{Group.HUMAN}'
"""

FILE_SQL = f"""
CREATE OR REPLACE TABLE {FILE_TABLE} AS
WITH files AS (
    SELECT DISTINCT CAST(f.pr_id AS BIGINT) AS pr_id, f.filename
    FROM {{files}} f
    WHERE f.filename IS NOT NULL
),
changes AS (
    SELECT f.pr_id, f.filename, count(h.pr_id) AS earlier_changes
    FROM files f
    JOIN history_targets t USING (pr_id)
    LEFT JOIN history_touches h
        ON h.repo_id = t.repo_id AND h.filename = f.filename
        AND h.created_at < t.created_at AND h.created_at < t.as_of
    GROUP BY f.pr_id, f.filename
),
comments AS (
    SELECT f.pr_id, f.filename, count(c.created_at) AS earlier_human_comments
    FROM files f
    JOIN history_targets t USING (pr_id)
    LEFT JOIN history_human_comments c
        ON c.repo_id = t.repo_id AND c.filename = f.filename
        AND c.pr_created_at < t.created_at AND c.pr_created_at < t.as_of
        AND c.created_at < t.as_of
    GROUP BY f.pr_id, f.filename
)
SELECT pr_id, filename, earlier_changes, earlier_human_comments
FROM changes JOIN comments USING (pr_id, filename)
ORDER BY pr_id, filename
"""

EARLIER_PRS_SQL = """
SELECT t.pr_id, count(e.id) AS earlier_prs
FROM history_targets t
LEFT JOIN pull_request e
    ON CAST(e.repo_id AS BIGINT) = t.repo_id
    AND e.created_at < t.created_at AND e.created_at < t.as_of
GROUP BY t.pr_id
"""

REWORK_SQL = """
SELECT
    t.pr_id,
    count(l.reworked) AS earlier_rework_prs,
    avg(CAST(l.reworked AS INTEGER)) AS earlier_rework_rate
FROM history_targets t
LEFT JOIN (
    SELECT CAST(e.repo_id AS BIGINT) AS repo_id, e.created_at, e.closed_at, r.reworked
    FROM pull_request e
    JOIN {rework} r ON CAST(r.pr_id AS BIGINT) = CAST(e.id AS BIGINT)
    WHERE r.reworked IS NOT NULL
) l
    ON l.repo_id = t.repo_id
    AND l.created_at < t.created_at AND l.closed_at < t.as_of
GROUP BY t.pr_id
"""

NO_REWORK_SQL = """
SELECT pr_id, CAST(0 AS BIGINT) AS earlier_rework_prs, CAST(NULL AS DOUBLE) AS earlier_rework_rate
FROM history_targets
"""

PR_SQL = f"""
CREATE OR REPLACE TABLE {PR_TABLE} AS
WITH earlier AS ({EARLIER_PRS_SQL}),
rework AS ({{rework_sql}}),
per_file AS (
    SELECT
        pr_id,
        count(*) AS files,
        count(*) FILTER (WHERE earlier_changes > 0) AS files_with_earlier_changes,
        sum(earlier_changes) AS earlier_changes_total,
        max(earlier_changes) AS earlier_changes_max,
        sum(earlier_human_comments) AS earlier_human_comments_total
    FROM {FILE_TABLE}
    GROUP BY pr_id
)
SELECT
    t.pr_id,
    t.as_of,
    e.earlier_prs,
    CAST(coalesce(f.files, 0) AS BIGINT) AS files,
    CAST(coalesce(f.files_with_earlier_changes, 0) AS BIGINT) AS files_with_earlier_changes,
    CAST(coalesce(f.earlier_changes_total, 0) AS BIGINT) AS earlier_changes_total,
    CAST(coalesce(f.earlier_changes_max, 0) AS BIGINT) AS earlier_changes_max,
    CAST(coalesce(f.earlier_human_comments_total, 0) AS BIGINT) AS earlier_human_comments_total,
    r.earlier_rework_prs,
    r.earlier_rework_rate
FROM history_targets t
JOIN earlier e USING (pr_id)
JOIN rework r USING (pr_id)
LEFT JOIN per_file f USING (pr_id)
ORDER BY t.pr_id
"""


class HistoryError(ValueError):
    """The inputs passed to `build()` are inconsistent."""


@dataclass(frozen=True)
class Coverage:
    """What `build()` dropped and how many PRs and files had no history, so nothing is hidden."""

    prs: int
    prs_dropped_not_in_aidev: int
    prs_without_earlier_prs: int
    prs_without_rework_history: int
    files: int
    files_dropped: int
    files_without_earlier_changes: int
    files_without_earlier_human_comments: int


def build(con: duckdb.DuckDBPyConnection, prs: str, files: str, rework: str | None = None) -> Coverage:
    """Create the tables `file_history` and `pr_history` in `con` and count what had no history.

    `con` holds the `core.aidev` views in `TABLES`. The other arguments name tables or views in `con`:
    - `prs`: `pr_id`, `as_of`, one row per PR. `as_of` is the model's prediction moment as a naive UTC
      TIMESTAMP, like AIDev's times; NULL means the PR's `created_at`. It may not be earlier than that;
    - `files`: `pr_id`, `filename`, the files of each PR to describe (the model's own unit);
    - `rework`: `pr_id`, `reworked` (boolean), the rework label. Without it the rate is NULL.

    PRs missing from the cut `pull_request` view, and files of PRs not in `prs` or with no name, are
    dropped and counted in the returned `Coverage`.
    """
    _check_prs(con, prs)
    accounts.register(con)
    con.execute(TARGETS_SQL.format(prs=prs))
    _check_moments(con)
    con.execute(TOUCHES_SQL)
    con.execute(HUMAN_COMMENTS_SQL)
    con.execute(FILE_SQL.format(files=files))
    rework_sql = REWORK_SQL.format(rework=rework) if rework else NO_REWORK_SQL
    con.execute(PR_SQL.format(rework_sql=rework_sql))
    result = coverage(
        con,
        prs_given=_count(con, f"SELECT count(*) FROM {prs}"),
        files_given=_count(con, f"SELECT count(*) FROM (SELECT DISTINCT pr_id, filename FROM {files})"),
    )
    logger.info("History coverage: %s", result)
    return result


def _check_prs(con: duckdb.DuckDBPyConnection, prs: str) -> None:
    """Fail if a PR appears twice in `prs`, which would multiply every count."""
    repeated = _count(con, f"SELECT count(*) - count(DISTINCT pr_id) FROM {prs}")
    if repeated:
        raise HistoryError(f"{prs} lists {repeated} PR(s) more than once; give one as_of per PR.")


def _check_moments(con: duckdb.DuckDBPyConnection) -> None:
    """Fail if a prediction moment comes before its PR was opened."""
    early = _count(con, "SELECT count(*) FROM history_targets WHERE as_of < created_at")
    if early:
        raise HistoryError(f"{early} PR(s) have as_of before their created_at.")


def _count(con: duckdb.DuckDBPyConnection, query: str) -> int:
    """The single number a COUNT query returns."""
    row = con.execute(query).fetchone()
    return int(row[0]) if row else 0


def coverage(con: duckdb.DuckDBPyConnection, prs_given: int, files_given: int) -> Coverage:
    """Count what was dropped from the inputs and what in the history tables had no earlier history."""
    pr_row = con.execute(f"""
        SELECT count(*), count(*) FILTER (WHERE earlier_prs = 0),
               count(*) FILTER (WHERE earlier_rework_rate IS NULL)
        FROM {PR_TABLE}
    """).fetchone()
    file_row = con.execute(f"""
        SELECT count(*), count(*) FILTER (WHERE earlier_changes = 0),
               count(*) FILTER (WHERE earlier_human_comments = 0)
        FROM {FILE_TABLE}
    """).fetchone()
    assert pr_row is not None and file_row is not None
    return Coverage(
        prs=pr_row[0],
        prs_dropped_not_in_aidev=prs_given - pr_row[0],
        prs_without_earlier_prs=pr_row[1],
        prs_without_rework_history=pr_row[2],
        files=file_row[0],
        files_dropped=files_given - file_row[0],
        files_without_earlier_changes=file_row[1],
        files_without_earlier_human_comments=file_row[2],
    )
