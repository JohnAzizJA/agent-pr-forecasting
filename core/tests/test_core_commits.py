"""core.commits orders each PR's commits, flags merges from main and places commits against events.

Fixture PRs: 1 has a comment between two commits, 2 merges from main, 3 has a commit missing from the
timeline (fallback order), 4 has no commits, 5 is not in the base table, 6 has reviews to link to their
head commits. PR 6's dated events (09:00 to 13:00) split its timeline into windows: d1 before 09:00, d2 and
d3 between 09:00 and 10:00, d4 between 10:00 and 11:00; reviewed events on d2 (09:00-10:00), twice on d4
(11:00-12:00) and once on d4 (12:00-13:00). PR 7 has reviews that cannot be linked: a head committed after
the review, two reviews at the same second, a window with more reviewed events than reviews, and a
reviewed event after a dated event dropped by the data cutoff.
"""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from core import aidev, commits

FIXTURES = Path(__file__).parent / "fixtures" / "commits"
REVIEW_TIME = datetime(2025, 6, 1, 10, 0, 0)
INTEGER_KEYS = {
    "pull_request": ("id",),
    "pr_commits": ("pr_id",),
    "pr_timeline": ("pr_id",),
    "pr_reviews": ("id", "pr_id"),
    "pr_review_comments": ("id", "pull_request_review_id", "in_reply_to_id"),
}


@pytest.fixture
def built(tmp_path: Path) -> tuple[duckdb.DuckDBPyConnection, list, dict]:
    """The commit order built from the hand-written fixture, saved and registered."""
    raw = tmp_path / "aidev"
    raw.mkdir()
    for table, keys in INTEGER_KEYS.items():
        source = (FIXTURES / f"{table}.csv").as_posix()
        target = (raw / f"{table}.parquet").as_posix()
        casts = ", ".join(f"CAST({key} AS BIGINT) AS {key}" for key in keys)
        typed = f"SELECT * REPLACE ({casts}) FROM read_csv('{source}', all_varchar = true)"
        duckdb.execute(f"COPY ({typed}) TO '{target}'")
    con = aidev.connect(base=raw, tables=INTEGER_KEYS)
    base = (FIXTURES / "base_prs.csv").as_posix()
    con.execute(f"CREATE VIEW base_prs AS SELECT * FROM read_csv('{base}')")
    steps = commits.build(con)
    table = tmp_path / "interim" / "commits.parquet"
    commits.write(con, steps, table, tmp_path / "interim" / "steps.json")
    review_counts = commits.build_review_heads(con)
    heads = tmp_path / "interim" / "review_heads.parquet"
    commits.write_review_heads(con, review_counts, heads, tmp_path / "interim" / "review_heads_steps.json")
    commits.register(con, table, heads)
    return con, steps, review_counts


def rows(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple]:
    """All rows a query returns."""
    return con.execute(query).fetchall()


def states(con: duckdb.DuckDBPyConnection, pr_id: int, **event: object) -> list[tuple[str, str]]:
    """(sha, state) of each commit of a PR against one event."""
    return [(c.sha, c.state) for c in commits.commit_states(con, pr_id, **event)]


def test_review_between_two_commits_by_time(built: tuple) -> None:
    con, _, _ = built
    assert states(con, 1, at=REVIEW_TIME) == [("a1", "before"), ("a2", "after")]


def test_time_inside_a_commit_window_is_ambiguous(built: tuple) -> None:
    con, _, _ = built
    assert states(con, 1, at=datetime(2025, 6, 1, 10, 30)) == [("a1", "before"), ("a2", "ambiguous")]


def test_commit_id_uses_position_and_is_never_ambiguous(built: tuple) -> None:
    con, _, _ = built
    later = datetime(2025, 6, 1, 10, 30)
    assert states(con, 1, at=later, commit_id="a1") == [("a1", "before"), ("a2", "after")]


def test_time_bounds_come_from_the_dated_events_around_a_commit(built: tuple) -> None:
    con, _, _ = built
    assert rows(
        con, "SELECT sha, time_after, time_before FROM commits WHERE pr_id = 1 ORDER BY position"
    ) == [
        ("a1", None, REVIEW_TIME),
        ("a2", REVIEW_TIME, datetime(2025, 6, 1, 11, 0)),
    ]


def test_merges_from_main_are_flagged(built: tuple) -> None:
    con, _, _ = built
    assert rows(con, "SELECT sha, merge_from_main FROM commits WHERE pr_id = 2 ORDER BY position") == [
        ("b1", False),
        ("b2", True),
        ("b3", False),
        ("b4", True),
    ]


def test_pr_with_a_commit_missing_from_the_timeline_uses_pr_commits_order(built: tuple) -> None:
    con, _, _ = built
    query = "SELECT sha, position, order_source, time_after FROM commits WHERE pr_id = 3 ORDER BY position"
    assert rows(con, query) == [("c2", 1, "pr_commits", None), ("c1", 2, "pr_commits", None)]
    assert rows(con, "SELECT DISTINCT order_source FROM commits WHERE pr_id = 1") == [("timeline",)]


def test_prs_without_commits_are_dropped_and_counted(built: tuple) -> None:
    con, steps, _ = built
    assert rows(con, "SELECT DISTINCT pr_id FROM commits ORDER BY pr_id") == [(1,), (2,), (3,), (6,), (7,)]
    assert [(step.rows, step.dropped) for step in steps] == [(6, 0), (5, 1)]


def test_helper_needs_a_time_or_a_commit(built: tuple) -> None:
    con, _, _ = built
    with pytest.raises(ValueError):
        commits.commit_states(con, 1)


def test_time_with_a_zone_is_read_as_utc(built: tuple) -> None:
    con, _, _ = built
    cairo = REVIEW_TIME.replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=3)))
    assert states(con, 1, at=cairo) == [("a1", "before"), ("a2", "after")]


def test_unknown_commit_without_a_time_is_an_error(built: tuple) -> None:
    con, _, _ = built
    with pytest.raises(ValueError):
        commits.commit_states(con, 1, commit_id="not-in-the-pr")
    assert states(con, 1, at=REVIEW_TIME, commit_id="not-in-the-pr") == [("a1", "before"), ("a2", "after")]


def review_states(con: duckdb.DuckDBPyConnection, review_id: int) -> list[tuple[str, str]]:
    """(sha, state) of each commit of a review's PR against the review."""
    return [(c.sha, c.state) for c in commits.review_states(con, review_id)]


def test_review_is_matched_to_its_reviewed_event_and_head(built: tuple) -> None:
    con, _, _ = built
    query = "SELECT review_id, head_sha, head_position, match FROM review_heads WHERE match = 'matched'"
    assert rows(con, query + " ORDER BY review_id") == [(601, "d2", 2, "matched"), (608, "d4", 4, "matched")]


def test_unmatched_reviews_are_counted_with_their_reason(built: tuple) -> None:
    con, _, counts = built
    query = "SELECT review_id, head_sha, match FROM review_heads WHERE match <> 'matched' ORDER BY review_id"
    assert rows(con, query) == [
        (602, None, commits.SAME_TIME_AS_DATED_EVENT),
        (603, None, commits.REPLY_ONLY),
        (604, None, commits.NO_EVENT_IN_WINDOW),
        (605, None, commits.MORE_REVIEWS_IN_WINDOW),
        (606, None, commits.MORE_REVIEWS_IN_WINDOW),
        (607, None, commits.MORE_REVIEWS_IN_WINDOW),
        (701, None, commits.HEAD_PUSHED_AFTER_REVIEW),
        (702, None, commits.SAME_TIME_AS_ANOTHER_REVIEW),
        (703, None, commits.SAME_TIME_AS_ANOTHER_REVIEW),
        (704, None, commits.MORE_EVENTS_IN_WINDOW),
        (705, None, commits.NO_EVENT_IN_WINDOW),
    ]
    assert (counts["reviews"], counts["matched"], counts["match_rate"]) == (13, 2, 2 / 13)
    assert {reason: item["reviews"] for reason, item in counts["by_match"].items()} == {
        commits.MATCHED: 2,
        commits.REPLY_ONLY: 1,
        commits.SAME_TIME_AS_DATED_EVENT: 1,
        commits.NO_EVENT_IN_WINDOW: 2,
        commits.MORE_REVIEWS_IN_WINDOW: 3,
        commits.MORE_EVENTS_IN_WINDOW: 1,
        commits.SAME_TIME_AS_ANOTHER_REVIEW: 2,
        commits.HEAD_PUSHED_AFTER_REVIEW: 1,
    }
    assert counts["matched_head_not_in_commits"] == 0


def test_reviews_of_prs_outside_the_base_table_are_left_out(built: tuple) -> None:
    con, _, _ = built
    assert rows(con, "SELECT count(*) FROM review_heads WHERE pr_id = 5") == [(0,)]


def test_matched_review_is_placed_by_position_where_its_time_is_ambiguous(built: tuple) -> None:
    con, _, _ = built
    by_time = [(c.sha, c.state) for c in commits.commit_states(con, 6, at=datetime(2025, 6, 6, 9, 30))]
    assert by_time == [("d1", "before"), ("d2", "ambiguous"), ("d3", "ambiguous"), ("d4", "after")]
    assert review_states(con, 601) == [("d1", "before"), ("d2", "before"), ("d3", "after"), ("d4", "after")]


def test_unmatched_review_is_placed_by_submitted_at(built: tuple) -> None:
    con, _, _ = built
    assert review_states(con, 604) == [
        ("d1", "before"),
        ("d2", "before"),
        ("d3", "before"),
        ("d4", "ambiguous"),
    ]


def test_sql_placement_over_review_heads_matches_the_helper(built: tuple) -> None:
    con, _, _ = built
    query = """
        SELECT k.sha, commit_state(k.time_after, k.time_before, k.position, h.submitted_at, h.head_position)
        FROM review_heads h JOIN commits k USING (pr_id)
        WHERE h.review_id = 601 ORDER BY k.position
    """
    assert rows(con, query) == review_states(con, 601)


def test_unknown_review_is_an_error(built: tuple) -> None:
    con, _, _ = built
    with pytest.raises(ValueError):
        commits.review_states(con, 501)
