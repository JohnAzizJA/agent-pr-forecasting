"""The commits of every base-table PR in order, with time bounds, and which ones came after an event.

AIDev has no commit times: `pr_commits` has no date column and the `committed` events of `pr_timeline`
have no `created_at`. Every other timeline event is dated and the timeline is in time order, so a commit's
time lies between the last dated event before it (`time_after`) and the next one after it (`time_before`).
The order comes from the timeline's `committed` events when they list every commit of the PR, and
otherwise from the row order of `pr_commits` (`order_source`). Rates and caveats are in `core/README.md`.

Reviews have no commit id, and the timeline's `reviewed` events carry the head sha but no date, review id,
actor or body. `build_review_heads` links each review to its `reviewed` event by order: the dated
events split a PR's timeline into windows, and within one window the reviews (by `submitted_at`) and the
`reviewed` events (by row) are paired in order when their counts are equal. A matched review is placed by
its head's commit position; any other review keeps `submitted_at` (`review_states`).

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
REVIEW_HEADS_TABLE = "review_heads"
FROM_TIMELINE = "timeline"
FROM_PR_COMMITS = "pr_commits"
MAIN_BRANCHES = ("main", "master", "develop", "development", "dev", "trunk")
CHECK_SAMPLE_PRS = 100
AFTER, BEFORE, AMBIGUOUS = "after", "before", "ambiguous"

MATCHED = "matched"
REPLY_ONLY = "reply_only"
SAME_TIME_AS_DATED_EVENT = "same_time_as_a_dated_event"
NO_EVENT_IN_WINDOW = "no_reviewed_event_in_window"
MORE_REVIEWS_IN_WINDOW = "more_reviews_than_events_in_window"
MORE_EVENTS_IN_WINDOW = "more_events_than_reviews_in_window"
SAME_TIME_AS_ANOTHER_REVIEW = "same_time_as_another_review"
HEAD_PUSHED_AFTER_REVIEW = "head_pushed_after_review"
MATCH_REASONS = {
    MATCHED: "paired with the reviewed event in the same window, in order",
    REPLY_ONLY: "the review only replies to existing threads; GitHub lists no reviewed event for it",
    SAME_TIME_AS_DATED_EVENT: "submitted_at equals a dated event's time, so its window is not known",
    NO_EVENT_IN_WINDOW: "no reviewed event lies between the dated events around submitted_at",
    MORE_REVIEWS_IN_WINDOW: "its window has more reviews than reviewed events, so the pairs are not known",
    MORE_EVENTS_IN_WINDOW: "its window has more reviewed events than reviews, so the pairs are not known",
    SAME_TIME_AS_ANOTHER_REVIEW: "another review in its window has the same submitted_at, so their order is "
    "not known",
    HEAD_PUSHED_AFTER_REVIEW: "the paired head commit lies after a dated event later than submitted_at, so "
    "the pair contradicts the commit order",
}
"""Each value of `review_heads.match`, with what it means."""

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

REVIEW_HEADS_SQL = f"""
CREATE OR REPLACE TABLE {REVIEW_HEADS_TABLE}_all AS
WITH timeline AS (
    SELECT
        pr_id, event, commit_id, created_at, file_row_number AS row_number,
        file_row_number - lag(file_row_number) OVER (PARTITION BY pr_id ORDER BY file_row_number) > 1 AS gap
    FROM pr_timeline
    WHERE pr_id IN (SELECT pr_id FROM base_prs)
),
events AS (
    -- A gap in the row numbers is a dated event dropped by the data cutoff: later rows are after it.
    SELECT pr_id, event, commit_id, created_at, row_number
    FROM (
        SELECT *, bool_or(coalesce(gap, false)) OVER (PARTITION BY pr_id ORDER BY row_number) AS after_cutoff
        FROM timeline
    )
    WHERE NOT after_cutoff
),
windowed AS (
    SELECT
        *,
        count(created_at) OVER (
            PARTITION BY pr_id ORDER BY row_number ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS window_index
    FROM events
),
reviewed AS (
    SELECT
        pr_id, commit_id AS head_sha, window_index,
        row_number() OVER (PARTITION BY pr_id, window_index ORDER BY row_number) AS rank_in_window
    FROM windowed
    WHERE event = 'reviewed'
),
dated AS (
    SELECT pr_id, created_at, max(dated_so_far) AS dated_so_far
    FROM (
        SELECT pr_id, created_at, count(*) OVER (PARTITION BY pr_id ORDER BY row_number) AS dated_so_far
        FROM events
        WHERE created_at IS NOT NULL
    )
    GROUP BY pr_id, created_at
),
reply_only AS (
    SELECT pull_request_review_id AS review_id
    FROM pr_review_comments
    GROUP BY pull_request_review_id
    HAVING count(*) FILTER (WHERE in_reply_to_id IS NULL) = 0
),
reviews AS (
    SELECT id AS review_id, pr_id, submitted_at
    FROM pr_reviews
    WHERE pr_id IN (SELECT pr_id FROM base_prs)
),
low AS (
    SELECT r.*, coalesce(d.dated_so_far, 0) AS window_low
    FROM reviews r ASOF LEFT JOIN dated d ON r.pr_id = d.pr_id AND r.submitted_at > d.created_at
),
placed AS (
    SELECT
        r.*,
        coalesce(d.dated_so_far, 0) AS window_high,
        r.review_id IN (SELECT review_id FROM reply_only) AS reply_only
    FROM low r ASOF LEFT JOIN dated d ON r.pr_id = d.pr_id AND r.submitted_at >= d.created_at
),
eligible AS (
    SELECT
        review_id, pr_id, window_low AS window_index,
        row_number() OVER (PARTITION BY pr_id, window_low ORDER BY submitted_at, review_id) AS rank_in_window,
        count(*) OVER (PARTITION BY pr_id, window_low, submitted_at) > 1 AS tied
    FROM placed
    WHERE window_low = window_high AND NOT reply_only
),
review_counts AS (
    SELECT pr_id, window_index, count(*) AS reviews FROM eligible GROUP BY pr_id, window_index
),
event_counts AS (
    SELECT pr_id, window_index, count(*) AS events FROM reviewed GROUP BY pr_id, window_index
),
matched AS (
    SELECT
        p.review_id, p.pr_id, p.submitted_at, p.reply_only, p.window_low, p.window_high,
        rc.reviews, ec.events, e.rank_in_window, e.tied
    FROM placed p
    LEFT JOIN eligible e USING (review_id)
    LEFT JOIN review_counts rc ON rc.pr_id = p.pr_id AND rc.window_index = p.window_low
    LEFT JOIN event_counts ec ON ec.pr_id = p.pr_id AND ec.window_index = p.window_low
),
classified AS (
    SELECT
        m.review_id,
        m.pr_id,
        m.submitted_at,
        v.head_sha,
        k.position AS head_position,
        CASE
            WHEN m.reply_only THEN '{REPLY_ONLY}'
            WHEN m.window_low <> m.window_high THEN '{SAME_TIME_AS_DATED_EVENT}'
            WHEN m.events IS NULL THEN '{NO_EVENT_IN_WINDOW}'
            WHEN m.reviews > m.events THEN '{MORE_REVIEWS_IN_WINDOW}'
            WHEN m.reviews < m.events THEN '{MORE_EVENTS_IN_WINDOW}'
            WHEN m.tied THEN '{SAME_TIME_AS_ANOTHER_REVIEW}'
            WHEN k.time_after >= m.submitted_at THEN '{HEAD_PUSHED_AFTER_REVIEW}'
            ELSE '{MATCHED}'
        END AS match
    FROM matched m
    LEFT JOIN reviewed v
        ON v.pr_id = m.pr_id AND v.window_index = m.window_low AND v.rank_in_window = m.rank_in_window
        AND m.reviews = m.events
    LEFT JOIN {TABLE_NAME}_all k ON k.pr_id = m.pr_id AND k.sha = v.head_sha
)
SELECT
    review_id,
    pr_id,
    submitted_at,
    CASE WHEN match = '{MATCHED}' THEN head_sha END AS head_sha,
    CASE WHEN match = '{MATCHED}' THEN head_position END AS head_position,
    match
FROM classified
ORDER BY pr_id, submitted_at, review_id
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


def build_review_heads(con: duckdb.DuckDBPyConnection) -> dict:
    """Create `review_heads_all` in `con` (one row per review of a base-table PR) after `build`, and count
    the matches and the reasons for the rest."""
    con.execute(REVIEW_HEADS_SQL)
    by_match = dict(
        con.execute(
            f"SELECT match, count(*) FROM {REVIEW_HEADS_TABLE}_all GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
    )
    reviews = sum(by_match.values())
    matched = by_match.get(MATCHED, 0)
    without_position = _count(
        con,
        f"SELECT count(*) FROM {REVIEW_HEADS_TABLE}_all WHERE match = '{MATCHED}' AND head_position IS NULL",
    )
    return {
        "reviews": reviews,
        "matched": matched,
        "match_rate": matched / reviews if reviews else None,
        "matched_head_not_in_commits": without_position,
        "by_match": {
            reason: {"reviews": by_match.get(reason, 0), "why": why} for reason, why in MATCH_REASONS.items()
        },
    }


def register(con: duckdb.DuckDBPyConnection, table: Path, review_heads: Path | None = None) -> None:
    """Add the view `commits` over the saved table and the SQL macro `commit_state`, and with `review_heads`
    the view `review_heads` (`review_id`, `pr_id`, `submitted_at`, `head_sha`, `head_position`, `match`).

    `commit_state(time_after, time_before, position, event_time, anchor_position)` gives 'after', 'before' or
    'ambiguous' for one commit against an event at `event_time`. With `anchor_position` (the position of the
    event's commit_id in the same PR) it compares positions instead and is never ambiguous.
    """
    source = table.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}')")
    con.execute(STATE_MACRO_SQL)
    if review_heads is not None:
        heads = review_heads.as_posix().replace("'", "''")
        con.execute(f"CREATE OR REPLACE VIEW {REVIEW_HEADS_TABLE} AS SELECT * FROM read_parquet('{heads}')")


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


def review_states(con: duckdb.DuckDBPyConnection, review_id: int) -> list[CommitState]:
    """Each commit of a review's PR, in order, marked against the review.

    A review matched to its head commit is placed by that commit's position (never ambiguous); any other
    review by `submitted_at`. In SQL, `commit_state(time_after, time_before, position, submitted_at,
    head_position)` over the `review_heads` view does the same. Needs `register()` with `review_heads`.
    """
    row = con.execute(
        f"SELECT pr_id, submitted_at, head_sha FROM {REVIEW_HEADS_TABLE} WHERE review_id = ?", [review_id]
    ).fetchone()
    if row is None:
        raise ValueError(f"review {review_id} is not in review_heads (not a review of a base-table PR)")
    pr_id, submitted_at, head_sha = row
    return commit_states(con, pr_id, at=submitted_at, commit_id=head_sha)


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
            "review (head commit where matched, else submitted_at)": _ambiguity(
                con, REVIEW_HEADS_TABLE, "submitted_at", "head_position"
            ),
            "review comment (created_at)": _ambiguity(
                con,
                "(SELECT r.pr_id, c.created_at FROM pr_review_comments c "
                "JOIN pr_reviews r ON r.id = c.pull_request_review_id)",
                "created_at",
            ),
            "PR comment (pr_comments.created_at)": _ambiguity(con, "pr_comments", "created_at"),
        },
        "review_head_vs_comment_commit": _head_agreement(con),
    }


def write_review_heads(con: duckdb.DuckDBPyConnection, counts: dict, table: Path, steps_file: Path) -> None:
    """Save `review_heads_all` as parquet and its match counts as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {REVIEW_HEADS_TABLE}_all TO '{target}' (FORMAT parquet)")
    steps_file.write_text(json.dumps(counts, indent=2) + "\n", encoding="utf-8")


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
    review_counts = build_review_heads(con)
    write_review_heads(con, review_counts, paths.review_heads, paths.review_heads_steps)
    register(con, paths.commits, paths.review_heads)
    result = check(con)
    paths.commits_check.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    for step in steps:
        logger.info("%-16s %9d PRs  %7d dropped  (%s)", step.step, step.rows, step.dropped, step.reason)
    logger.info("Review heads: %s", json.dumps(review_counts))
    logger.info("Order check: %s", json.dumps(result, default=str))
    logger.info(
        "Saved %s, %s, %s, %s and %s",
        paths.commits,
        paths.commits_steps,
        paths.review_heads,
        paths.review_heads_steps,
        paths.commits_check,
    )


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


def _ambiguity(
    con: duckdb.DuckDBPyConnection, source: str, time_column: str, anchor_column: str = "NULL"
) -> dict:
    """For one kind of event, how many (event, commit) pairs and events have an ambiguous commit.

    `anchor_column` is the event's commit position, when it has one (the event is then placed by position).
    """
    row = con.execute(
        f"""
        WITH states AS (
            SELECT
                e.event_key,
                commit_state(k.time_after, k.time_before, k.position, e.event_time, e.anchor) AS state
            FROM (
                SELECT
                    row_number() OVER () AS event_key, pr_id, {time_column} AS event_time,
                    {anchor_column} AS anchor
                FROM {source}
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


def _head_agreement(con: duckdb.DuckDBPyConnection) -> dict:
    """For matched reviews with top-level inline comments, how often the head is the comments'
    `original_commit_id` (the head when they were written): a check of the match."""
    row = con.execute(
        f"""
        SELECT count(DISTINCT h.review_id), count(DISTINCT h.review_id) FILTER (WHERE agrees)
        FROM (
            SELECT h.review_id, bool_and(coalesce(c.original_commit_id = h.head_sha, false)) AS agrees
            FROM {REVIEW_HEADS_TABLE} h
            JOIN pr_review_comments c ON c.pull_request_review_id = h.review_id
            WHERE h.match = '{MATCHED}' AND c.in_reply_to_id IS NULL
            GROUP BY h.review_id
        ) h
        """
    ).fetchone()
    reviews, agree = row or (0, 0)
    earlier_after_head = _count(
        con,
        f"""
        SELECT count(DISTINCT h.review_id)
        FROM {REVIEW_HEADS_TABLE} h
        JOIN {TABLE_NAME} k ON k.pr_id = h.pr_id AND k.position > h.head_position
        WHERE h.match = '{MATCHED}' AND k.time_before <= h.submitted_at
        """,
    )
    return {
        "matched_reviews_with_top_level_comments": reviews,
        "head_is_every_comments_original_commit_id": agree,
        "rate": agree / reviews if reviews else None,
        "matched_reviews_with_a_commit_after_the_head_pushed_before_the_review": earlier_after_head,
    }


def _count(con: duckdb.DuckDBPyConnection, query: str) -> int:
    """The single number a COUNT query returns."""
    row = con.execute(query).fetchone()
    return int(row[0]) if row else 0


if __name__ == "__main__":
    main()
