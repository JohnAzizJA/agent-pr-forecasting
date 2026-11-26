"""The commits of every base-table PR in order, with time bounds, and which ones came after an event.

AIDev has no commit times: `pr_commits` has no date column and the `committed` events of `pr_timeline`
have no `created_at`. Every other timeline event is dated and the timeline is in time order, so a commit's
time lies between the last dated event before it (`time_after`) and the next one after it (`time_before`).
The order comes from the timeline's `committed` events when they list every commit of the PR, and
otherwise from the row order of `pr_commits` (`order_source`). Rates and caveats are in `core/README.md`.

Run it with `uv run python -m core.commits` after `core.base_table`.
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from core import aidev, base_table
from core.config import SEED, interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "pr_commits", "pr_timeline", "pr_reviews", "pr_review_comments", "pr_comments")
TABLE_NAME = "commits"
FROM_TIMELINE = "timeline"
FROM_PR_COMMITS = "pr_commits"
MAIN_BRANCHES = ("main", "master", "develop", "development", "dev", "trunk")
CHECK_SAMPLE_PRS = 100
AFTER, BEFORE, AMBIGUOUS = "after", "before", "ambiguous"

_MAIN = "|".join(MAIN_BRANCHES)
MERGE_FROM_MAIN_SQL = f"""(
    regexp_matches(lower(split_part(message, chr(10), 1)), '^merge\\b')
    AND regexp_matches(
        regexp_replace(lower(split_part(message, chr(10), 1)), ' into \\S+', '', 'g'),
        '(^|[\\s''"/:])({_MAIN})([''"\\s,:]|$)'
    )
)"""

BUILD_SQL = f"""
CREATE OR REPLACE TABLE {TABLE_NAME}_all AS
WITH prs AS (
    SELECT pr_id FROM base_prs
),
events AS (
    SELECT pr_id, event, commit_id, created_at, message, file_row_number AS row_number
    FROM pr_timeline
    WHERE pr_id IN (SELECT pr_id FROM prs)
),
bounded AS (
    SELECT
        *,
        max(created_at) OVER (
            PARTITION BY pr_id ORDER BY row_number ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS time_after,
        min(created_at) OVER (
            PARTITION BY pr_id ORDER BY row_number ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING
        ) AS time_before
    FROM events
),
from_timeline AS (
    SELECT
        pr_id,
        commit_id AS sha,
        min(row_number) AS row_number,
        arg_min(time_after, row_number) AS time_after,
        arg_min(time_before, row_number) AS time_before,
        arg_min(message, row_number) AS message
    FROM bounded
    WHERE event = 'committed'
    GROUP BY pr_id, commit_id
),
from_pr_commits AS (
    SELECT pr_id, sha, min(file_row_number) AS row_number, arg_min(message, file_row_number) AS message
    FROM pr_commits
    WHERE pr_id IN (SELECT pr_id FROM prs)
    GROUP BY pr_id, sha
),
missing_in_timeline AS (
    SELECT DISTINCT c.pr_id
    FROM from_pr_commits c
    ANTI JOIN from_timeline t USING (pr_id, sha)
),
uses_timeline AS (
    SELECT DISTINCT pr_id FROM from_timeline WHERE pr_id NOT IN (SELECT pr_id FROM missing_in_timeline)
),
ordered AS (
    SELECT
        t.pr_id, t.sha, t.row_number, t.time_after, t.time_before,
        coalesce(c.message, t.message) AS message, '{FROM_TIMELINE}' AS order_source
    FROM from_timeline t
    LEFT JOIN from_pr_commits c USING (pr_id, sha)
    WHERE t.pr_id IN (SELECT pr_id FROM uses_timeline)
    UNION ALL
    SELECT
        pr_id, sha, row_number, NULL::TIMESTAMP, NULL::TIMESTAMP, message, '{FROM_PR_COMMITS}'
    FROM from_pr_commits
    WHERE pr_id NOT IN (SELECT pr_id FROM uses_timeline)
)
SELECT
    pr_id,
    sha,
    CAST(row_number() OVER (PARTITION BY pr_id ORDER BY row_number) AS BIGINT) AS position,
    time_after,
    time_before,
    coalesce({MERGE_FROM_MAIN_SQL}, false) AS merge_from_main,
    order_source
FROM ordered
ORDER BY pr_id, position
"""

STATE_MACRO_SQL = f"""
CREATE OR REPLACE MACRO commit_state(time_after, time_before, position, event_time, anchor_position) AS
    CASE
        WHEN anchor_position IS NOT NULL THEN
            CASE WHEN position > anchor_position THEN '{AFTER}' ELSE '{BEFORE}' END
        WHEN time_after >= event_time THEN '{AFTER}'
        WHEN time_before <= event_time THEN '{BEFORE}'
        ELSE '{AMBIGUOUS}'
    END
"""


@dataclass(frozen=True)
class CommitState:
    """Where one commit of a PR stands against an event: after, before or ambiguous."""

    sha: str
    position: int
    state: str


def build(con: duckdb.DuckDBPyConnection) -> list[base_table.Step]:
    """Create `commits_all` in `con` for the PRs of the `base_prs` view, and count what is dropped."""
    con.execute(BUILD_SQL)
    prs = _count(con, "SELECT count(*) FROM base_prs")
    kept = _count(con, f"SELECT count(DISTINCT pr_id) FROM {TABLE_NAME}_all")
    return [
        base_table.Step("base-table PRs", prs, 0, "core.base_table, force-pushed PRs left out"),
        base_table.Step(
            "with commits",
            kept,
            prs - kept,
            "no commit in pr_commits or the timeline: order cannot be recovered",
        ),
    ]


def register(con: duckdb.DuckDBPyConnection, table: Path) -> None:
    """Add the view `commits` over the saved table and the SQL macro `commit_state`.

    `commit_state(time_after, time_before, position, event_time, anchor_position)` gives 'after', 'before' or
    'ambiguous' for one commit against an event at `event_time`. With `anchor_position` (the position of the
    event's commit_id in the same PR) it compares positions instead and is never ambiguous.
    """
    source = table.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}')")
    con.execute(STATE_MACRO_SQL)


def commit_states(
    con: duckdb.DuckDBPyConnection, pr_id: int, at: datetime | None = None, commit_id: str | None = None
) -> list[CommitState]:
    """Each commit of a PR, in order, marked after, before or ambiguous against a review or comment.

    With `commit_id` found in the PR, a commit is after when its position is later than that commit's.
    Otherwise `at` is used: after when `time_after >= at`, before when `time_before <= at`, else ambiguous.
    AIDev times are UTC without a zone; an `at` with a zone is converted to UTC. Raises ValueError when
    neither is given, or when `commit_id` is not in the PR and there is no `at`. Needs `register()` first.
    """
    if at is None and commit_id is None:
        raise ValueError("give the event's time, its commit_id, or both")
    anchor = None
    if commit_id is not None:
        row = con.execute(
            f"SELECT position FROM {TABLE_NAME} WHERE pr_id = ? AND sha = ?", [pr_id, commit_id]
        ).fetchone()
        anchor = row[0] if row else None
        if anchor is None and at is None:
            raise ValueError(f"commit {commit_id} is not in PR {pr_id}, and no time was given")
    if at is not None and at.tzinfo is not None:
        at = at.astimezone(UTC).replace(tzinfo=None)
    rows = con.execute(
        f"""
        SELECT sha, position, commit_state(time_after, time_before, position, ?::TIMESTAMP, ?::BIGINT)
        FROM {TABLE_NAME}
        WHERE pr_id = ?
        ORDER BY position
        """,
        [at, anchor, pr_id],
    ).fetchall()
    return [CommitState(sha, position, state) for sha, position, state in rows]


def check(con: duckdb.DuckDBPyConnection, sample_prs: int = CHECK_SAMPLE_PRS) -> dict:
    """Compare the order with review comments' commit ids, and count ambiguous commits per event kind.

    For each review comment the head implied by the order is the last commit 'before' its time; it should
    be the comment's `original_commit_id`. Reported on `sample_prs` PRs chosen with the seed, on all, and
    on top-level comments only (replies keep their thread's commit).
    """
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE review_comment_heads AS
        SELECT
            r.pr_id, c.id, c.created_at, c.commit_id, c.original_commit_id, c.in_reply_to_id,
            (SELECT arg_max(k.sha, k.position) FROM {TABLE_NAME} k
             WHERE k.pr_id = r.pr_id
               AND commit_state(k.time_after, k.time_before, k.position, c.created_at, NULL) = '{BEFORE}'
            ) AS implied_head,
            (SELECT commit_state(k.time_after, k.time_before, k.position, c.created_at, NULL)
             FROM {TABLE_NAME} k WHERE k.pr_id = r.pr_id AND k.sha = c.original_commit_id
            ) AS original_state
        FROM pr_review_comments c
        JOIN pr_reviews r ON r.id = c.pull_request_review_id
        WHERE r.pr_id IN (SELECT pr_id FROM {TABLE_NAME})
        """
    )
    sampled = f"""
        SELECT pr_id FROM (SELECT DISTINCT pr_id FROM review_comment_heads)
        ORDER BY hash(pr_id + {SEED}) LIMIT {sample_prs}
    """
    return {
        "sample": _agreement(con, f"WHERE pr_id IN ({sampled})"),
        "all": _agreement(con, ""),
        "all_top_level": _agreement(con, "WHERE in_reply_to_id IS NULL"),
        "ambiguous_by_event_kind": {
            "review (pr_reviews.submitted_at)": _ambiguity(con, "pr_reviews", "submitted_at"),
            "review comment (created_at)": _ambiguity(
                con,
                "(SELECT r.pr_id, c.created_at FROM pr_review_comments c "
                "JOIN pr_reviews r ON r.id = c.pull_request_review_id)",
                "created_at",
            ),
            "PR comment (pr_comments.created_at)": _ambiguity(con, "pr_comments", "created_at"),
        },
    }


def write(
    con: duckdb.DuckDBPyConnection, steps: list[base_table.Step], table: Path, steps_file: Path
) -> None:
    """Save `commits_all` as parquet, and the step counts and PRs per order source as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {TABLE_NAME}_all TO '{target}' (FORMAT parquet)")
    sources = con.execute(
        f"SELECT order_source, count(DISTINCT pr_id) FROM {TABLE_NAME}_all GROUP BY 1 ORDER BY 1"
    ).fetchall()
    summary = {"steps": [asdict(step) for step in steps], "prs_by_order_source": dict(sources)}
    steps_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    """Build the commit order for the base table, check it, and save both under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    base_table.register(con, paths.base_table)
    steps = build(con)
    write(con, steps, paths.commits, paths.commits_steps)
    register(con, paths.commits)
    result = check(con)
    paths.commits_check.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    for step in steps:
        logger.info("%-16s %9d PRs  %7d dropped  (%s)", step.step, step.rows, step.dropped, step.reason)
    logger.info("Order check: %s", json.dumps(result, default=str))
    logger.info("Saved %s, %s and %s", paths.commits, paths.commits_steps, paths.commits_check)


def _agreement(con: duckdb.DuckDBPyConnection, where: str) -> dict:
    """How often the implied head matches the review comments' commit ids, with the sample size."""
    row = con.execute(
        f"""
        SELECT
            count(DISTINCT pr_id), count(*),
            count(*) FILTER (WHERE implied_head = original_commit_id),
            count(*) FILTER (WHERE implied_head = commit_id),
            count(*) FILTER (WHERE original_state = '{BEFORE}'),
            count(*) FILTER (WHERE original_state = '{AMBIGUOUS}'),
            count(*) FILTER (WHERE original_state = '{AFTER}'),
            count(*) FILTER (WHERE original_state IS NULL)
        FROM review_comment_heads {where}
        """
    ).fetchone()
    prs, comments, original, current, before, ambiguous, after, unknown = row or (0,) * 8
    return {
        "prs": prs,
        "review_comments": comments,
        "head_is_original_commit_id": original,
        "head_is_original_commit_id_rate": original / comments if comments else None,
        "head_is_commit_id": current,
        "original_commit_state": {
            BEFORE: before,
            AMBIGUOUS: ambiguous,
            AFTER: after,
            "not in the PR's commits": unknown,
        },
    }


def _ambiguity(con: duckdb.DuckDBPyConnection, source: str, time_column: str) -> dict:
    """For one kind of event, how many (event, commit) pairs and events have an ambiguous commit."""
    row = con.execute(
        f"""
        WITH states AS (
            SELECT
                e.event_key,
                commit_state(k.time_after, k.time_before, k.position, e.event_time, NULL) AS state
            FROM (
                SELECT row_number() OVER () AS event_key, pr_id, {time_column} AS event_time FROM {source}
            ) e
            JOIN {TABLE_NAME} k USING (pr_id)
        )
        SELECT
            count(DISTINCT event_key), count(DISTINCT event_key) FILTER (WHERE state = '{AMBIGUOUS}'),
            count(*), count(*) FILTER (WHERE state = '{AMBIGUOUS}')
        FROM states
        """
    ).fetchone()
    events, events_ambiguous, pairs, pairs_ambiguous = row or (0, 0, 0, 0)
    return {
        "events": events,
        "events_with_an_ambiguous_commit": events_ambiguous,
        "event_commit_pairs": pairs,
        "ambiguous_pairs": pairs_ambiguous,
    }


def _count(con: duckdb.DuckDBPyConnection, query: str) -> int:
    """The single number a COUNT query returns."""
    row = con.execute(query).fetchone()
    return int(row[0]) if row else 0


if __name__ == "__main__":
    main()
