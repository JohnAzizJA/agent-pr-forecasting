"""core.commits orders each PR's commits, flags merges from main and places commits against events.

Fixture PRs: 1 has a comment between two commits, 2 merges from main, 3 has a commit missing from the
timeline (fallback order), 4 has no commits, 5 is not in the base table.
"""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from core import aidev, commits

FIXTURES = Path(__file__).parent / "fixtures" / "commits"
REVIEW_TIME = datetime(2025, 6, 1, 10, 0, 0)


@pytest.fixture
def built(tmp_path: Path) -> tuple[duckdb.DuckDBPyConnection, list]:
    """The commit order built from the hand-written fixture, saved and registered."""
    raw = tmp_path / "aidev"
    raw.mkdir()
    for table, key in (("pull_request", "id"), ("pr_commits", "pr_id"), ("pr_timeline", "pr_id")):
        source = (FIXTURES / f"{table}.csv").as_posix()
        target = (raw / f"{table}.parquet").as_posix()
        typed = (
            f"SELECT * REPLACE (CAST({key} AS BIGINT) AS {key}) FROM read_csv('{source}', all_varchar = true)"
        )
        duckdb.execute(f"COPY ({typed}) TO '{target}'")
    con = aidev.connect(base=raw, tables=("pr_commits", "pr_timeline"))
    base = (FIXTURES / "base_prs.csv").as_posix()
    con.execute(f"CREATE VIEW base_prs AS SELECT * FROM read_csv('{base}')")
    steps = commits.build(con)
    table = tmp_path / "interim" / "commits.parquet"
    commits.write(con, steps, table, tmp_path / "interim" / "steps.json")
    commits.register(con, table)
    return con, steps


def rows(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple]:
    """All rows a query returns."""
    return con.execute(query).fetchall()


def states(con: duckdb.DuckDBPyConnection, pr_id: int, **event: object) -> list[tuple[str, str]]:
    """(sha, state) of each commit of a PR against one event."""
    return [(c.sha, c.state) for c in commits.commit_states(con, pr_id, **event)]


def test_review_between_two_commits_by_time(built: tuple) -> None:
    con, _ = built
    assert states(con, 1, at=REVIEW_TIME) == [("a1", "before"), ("a2", "after")]


def test_time_inside_a_commit_window_is_ambiguous(built: tuple) -> None:
    con, _ = built
    assert states(con, 1, at=datetime(2025, 6, 1, 10, 30)) == [("a1", "before"), ("a2", "ambiguous")]


def test_commit_id_uses_position_and_is_never_ambiguous(built: tuple) -> None:
    con, _ = built
    later = datetime(2025, 6, 1, 10, 30)
    assert states(con, 1, at=later, commit_id="a1") == [("a1", "before"), ("a2", "after")]


def test_time_bounds_come_from_the_dated_events_around_a_commit(built: tuple) -> None:
    con, _ = built
    assert rows(
        con, "SELECT sha, time_after, time_before FROM commits WHERE pr_id = 1 ORDER BY position"
    ) == [
        ("a1", None, REVIEW_TIME),
        ("a2", REVIEW_TIME, datetime(2025, 6, 1, 11, 0)),
    ]


def test_merges_from_main_are_flagged(built: tuple) -> None:
    con, _ = built
    assert rows(con, "SELECT sha, merge_from_main FROM commits WHERE pr_id = 2 ORDER BY position") == [
        ("b1", False),
        ("b2", True),
        ("b3", False),
        ("b4", True),
    ]


def test_pr_with_a_commit_missing_from_the_timeline_uses_pr_commits_order(built: tuple) -> None:
    con, _ = built
    query = "SELECT sha, position, order_source, time_after FROM commits WHERE pr_id = 3 ORDER BY position"
    assert rows(con, query) == [("c2", 1, "pr_commits", None), ("c1", 2, "pr_commits", None)]
    assert rows(con, "SELECT DISTINCT order_source FROM commits WHERE pr_id = 1") == [("timeline",)]


def test_prs_without_commits_are_dropped_and_counted(built: tuple) -> None:
    con, steps = built
    assert rows(con, "SELECT DISTINCT pr_id FROM commits ORDER BY pr_id") == [(1,), (2,), (3,)]
    assert [(step.rows, step.dropped) for step in steps] == [(4, 0), (3, 1)]


def test_helper_needs_a_time_or_a_commit(built: tuple) -> None:
    con, _ = built
    with pytest.raises(ValueError):
        commits.commit_states(con, 1)


def test_time_with_a_zone_is_read_as_utc(built: tuple) -> None:
    con, _ = built
    cairo = REVIEW_TIME.replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=3)))
    assert states(con, 1, at=cairo) == [("a1", "before"), ("a2", "after")]


def test_unknown_commit_without_a_time_is_an_error(built: tuple) -> None:
    con, _ = built
    with pytest.raises(ValueError):
        commits.commit_states(con, 1, commit_id="not-in-the-pr")
    assert states(con, 1, at=REVIEW_TIME, commit_id="not-in-the-pr") == [("a1", "before"), ("a2", "after")]
