"""core.moments places both prediction moments, and core.pr_features uses only what existed before them.

Fixture PRs (repository 100 unless noted): 1 has code at open, 2 is a Copilot "Initial plan" PR whose code
arrives after open, 3 is a draft with code before it was marked ready, 4 is a draft marked ready before
any code, 5 never has code, 6 has code with no dated event after it, 7 (repository 200) was converted to
a draft and back, so it did not open as one. 8 is an earlier PR outside the base table (force-pushed).
"""

from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from core import aidev, commits, moments, pr_features

FIXTURES = Path(__file__).parent / "fixtures" / "pr_features"
CASTS = {
    "pull_request": {"id": "BIGINT", "number": "BIGINT", "repo_id": "BIGINT", "user_id": "BIGINT"},
    "pr_commits": {"pr_id": "BIGINT"},
    "pr_timeline": {"pr_id": "BIGINT"},
    "pr_commit_details": {
        "pr_id": "BIGINT",
        "additions": "BIGINT",
        "deletions": "BIGINT",
        "changes": "BIGINT",
        "commit_stats_additions": "BIGINT",
        "commit_stats_deletions": "BIGINT",
    },
    "issue": {"id": "BIGINT", "number": "BIGINT"},
    "related_issue": {"pr_id": "BIGINT", "issue_id": "BIGINT"},
    "all_user": {"id": "DOUBLE", "followers": "DOUBLE", "following": "DOUBLE"},
    "pr_reviews": {"id": "BIGINT", "pr_id": "BIGINT"},
}
LATER_DATA = {
    "pr_commits": ["a3,1,alice,alice,fix after review"],
    "pr_timeline": ["1,committed,a3,,,fix after review"],
    "pr_commit_details": ["a3,1,src/later.py,added,50,0,50,50,0,"],
    "pr_reviews": ["902,2,carol,User,CHANGES_REQUESTED,2025-06-02T09:30:00Z,please rename"],
    "pull_request": ["9,9,100,Claude_Code,1,alice,a later PR,- [ ] test it,open,2025-06-10T08:00:00Z,,"],
    "issue": ["503,53,later issue,filed after,carol,open,2025-06-20T08:00:00Z,"],
    "related_issue": ["1,503,timeline"],
}


def build(
    tmp_path: Path,
    extra: dict[str, list[str]] | None = None,
    corrections: list[tuple[int, str]] | None = None,
) -> duckdb.DuckDBPyConnection:
    """Moments and features from the fixture, with `extra` CSV lines added to its tables."""
    raw = tmp_path / "aidev"
    raw.mkdir(parents=True)
    for table, casts in CASTS.items():
        text = (FIXTURES / f"{table}.csv").read_text(encoding="utf-8").rstrip("\n")
        source = tmp_path / f"{table}.csv"
        source.write_text("\n".join([text, *(extra or {}).get(table, [])]) + "\n", encoding="utf-8")
        typed = ", ".join(f"CAST({column} AS {kind}) AS {column}" for column, kind in casts.items())
        query = f"SELECT * REPLACE ({typed}) FROM read_csv('{source.as_posix()}', all_varchar = true)"
        duckdb.execute(f"COPY ({query}) TO '{(raw / f'{table}.parquet').as_posix()}'")
    con = aidev.connect(base=raw, tables=CASTS)
    base = (FIXTURES / "base_prs.csv").as_posix()
    con.execute(
        "CREATE VIEW base_prs AS SELECT id AS pr_id, agent, created_at FROM pull_request "
        f"WHERE id IN (SELECT id FROM read_csv('{base}'))"
    )
    interim = tmp_path / "interim"
    commits.write(con, commits.build(con), interim / "commits.parquet", interim / "commits_steps.json")
    commits.register(con, interim / "commits.parquet")
    moments.write(con, moments.build(con), interim / "moments.parquet", interim / "moments_steps.json")
    moments.register(con, interim / "moments.parquet")
    if corrections is not None:
        values = ", ".join(f"({pr_id}, TIMESTAMP '{at}')" for pr_id, at in corrections)
        con.execute(f"CREATE VIEW corrections AS SELECT * FROM (VALUES {values}) t(pr_id, created_at)")
    pr_features.build(con, "corrections" if corrections is not None else None)
    return con


@pytest.fixture
def con(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    """Moments and features built from the fixture."""
    return build(tmp_path)


def one(con: duckdb.DuckDBPyConnection, query: str) -> tuple:
    """The single row a query returns."""
    row = con.execute(query).fetchone()
    assert row is not None
    return row


def feature(con: duckdb.DuckDBPyConnection, pr_id: int, moment: str, columns: str) -> tuple:
    """Some feature columns of one PR at one moment."""
    return one(con, f"SELECT {columns} FROM pr_features_all WHERE pr_id = {pr_id} AND moment = '{moment}'")


def test_each_pr_gets_its_moment_rule_or_exclusion(con: duckdb.DuckDBPyConnection) -> None:
    rows = con.execute(
        "SELECT pr_id, task_moment, first_code_moment, moment_rule, exclusion, code_position "
        "FROM moments_all ORDER BY pr_id"
    ).fetchall()
    assert rows == [
        (1, datetime(2025, 6, 1, 8), datetime(2025, 6, 1, 8), moments.CREATED_AT, None, 1),
        (2, datetime(2025, 6, 2, 8), datetime(2025, 6, 2, 9), moments.CODE_AFTER_OPEN, None, 2),
        (3, datetime(2025, 6, 3, 8), datetime(2025, 6, 3, 12), moments.READY_FOR_REVIEW, None, 1),
        (4, datetime(2025, 6, 4, 8), datetime(2025, 6, 4, 10), moments.CODE_AFTER_READY_FOR_REVIEW, None, 2),
        (5, datetime(2025, 6, 5, 8), None, None, moments.NO_CODE, None),
        (6, datetime(2025, 6, 6, 8), None, None, moments.NO_UPPER_BOUND, None),
        (7, datetime(2025, 6, 7, 8), datetime(2025, 6, 7, 8), moments.CREATED_AT, None, 1),
    ]


def test_counts_per_rule_and_agent(con: duckdb.DuckDBPyConnection) -> None:
    summary = moments.counts(con)
    assert (summary["prs"], summary["with_first_code_moment"], summary["moment_moved_from_created_at"]) == (
        7,
        5,
        3,
    )
    assert summary["by_agent"]["Copilot"] == {
        moments.CODE_AFTER_OPEN: 1,
        moments.CODE_AFTER_READY_FOR_REVIEW: 1,
        moments.NO_UPPER_BOUND: 1,
    }
    assert summary["by_outcome"][moments.NO_CODE]["prs"] == 1


def test_rows_per_moment(con: duckdb.DuckDBPyConnection) -> None:
    assert con.execute("SELECT moment, count(*) FROM pr_features_all GROUP BY 1 ORDER BY 1").fetchall() == [
        (pr_features.FIRST_CODE, 5),
        (pr_features.TASK, 7),
    ]


def test_task_text_features(con: duckdb.DuckDBPyConnection) -> None:
    columns = "title_length, has_checklist, has_code_block, mentions_tests, agent"
    assert feature(con, 1, pr_features.TASK, columns) == (10, True, True, True, "Claude_Code")
    assert feature(con, 3, pr_features.TASK, columns) == (15, False, False, False, "Cursor")


def test_linked_issues_count_only_issues_created_before_the_moment(con: duckdb.DuckDBPyConnection) -> None:
    columns = "linked_issues, linked_issue_title_length, linked_issue_body_length"
    assert feature(con, 1, pr_features.TASK, columns) == (1, 10, 8)
    assert feature(con, 2, pr_features.TASK, columns) == (1, 9, 10)
    assert feature(con, 3, pr_features.TASK, columns) == (0, 0, 0)


def test_author_features(con: duckdb.DuckDBPyConnection) -> None:
    columns = "author_account_age_days, author_followers, author_earlier_prs_in_repo"
    assert feature(con, 1, pr_features.TASK, columns) == (31, 7.0, 1)
    assert feature(con, 3, pr_features.FIRST_CODE, columns) == (
        (datetime(2025, 6, 3) - datetime(2020, 1, 1)).days,
        0.0,
        0,
    )
    assert feature(con, 2, pr_features.TASK, columns) == (None, None, 0)


def test_history_counts_only_prs_created_before(con: duckdb.DuckDBPyConnection) -> None:
    assert [feature(con, pr_id, pr_features.TASK, "repo_earlier_prs")[0] for pr_id in (1, 2, 3, 7)] == [
        1,
        2,
        3,
        0,
    ]
    assert feature(con, 1, pr_features.TASK, "earlier_corrected_prs, earlier_correction_rate") == (None, None)


def test_code_features_come_from_commits_present_at_the_moment(con: duckdb.DuckDBPyConnection) -> None:
    columns = "commits, additions, deletions, files, test_files, file_types, directories, size_complete"
    assert feature(con, 1, pr_features.FIRST_CODE, columns) == (1, 10, 2, 2, 1, 1, 2, True)
    assert feature(con, 2, pr_features.FIRST_CODE, columns) == (2, 20, 0, 2, 0, 2, 1, True)
    assert feature(con, 4, pr_features.FIRST_CODE, columns) == (2, 3, 0, 1, 0, 1, 1, True)
    assert feature(con, 7, pr_features.FIRST_CODE, columns) == (1, 1, 1, 1, 0, 1, 1, True)


def test_task_rows_have_no_code_features(con: duckdb.DuckDBPyConnection) -> None:
    assert one(
        con,
        "SELECT count(*) FROM pr_features_all WHERE moment = 'task' "
        "AND (commits IS NOT NULL OR additions IS NOT NULL OR files IS NOT NULL OR test_files IS NOT NULL)",
    ) == (0,)


def test_later_commit_review_pr_and_issue_change_no_feature(tmp_path: Path) -> None:
    before = (
        build(tmp_path / "before").execute("SELECT * FROM pr_features_all ORDER BY pr_id, moment").fetchall()
    )
    after = (
        build(tmp_path / "after", LATER_DATA)
        .execute("SELECT * FROM pr_features_all WHERE pr_id <> 9 ORDER BY pr_id, moment")
        .fetchall()
    )
    assert after == before


def test_correction_rate_counts_earlier_prs_corrected_before_the_moment(tmp_path: Path) -> None:
    con = build(tmp_path, corrections=[(8, "2025-05-20 12:00:00"), (1, "2025-06-02 12:00:00")])
    columns = "repo_earlier_prs, earlier_corrected_prs, earlier_correction_rate"
    assert feature(con, 2, pr_features.TASK, columns) == (2, 1, 0.5)
    assert feature(con, 3, pr_features.TASK, columns) == (3, 2, 2 / 3)
    assert feature(con, 1, pr_features.TASK, columns) == (1, 1, 1.0)


def test_correction_rate_is_zero_when_no_earlier_pr_was_corrected(tmp_path: Path) -> None:
    con = build(tmp_path, corrections=[(1, "2025-06-02 12:00:00")])
    columns = "repo_earlier_prs, earlier_corrected_prs, earlier_correction_rate"
    assert feature(con, 1, pr_features.TASK, columns) == (1, 0, 0.0)
    assert feature(con, 2, pr_features.TASK, columns) == (2, 0, 0.0)
    assert feature(con, 7, pr_features.TASK, columns) == (0, 0, None)
