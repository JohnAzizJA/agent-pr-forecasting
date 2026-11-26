"""The AIDev views apply the data cutoff and keep the file order of commits."""

from pathlib import Path

import duckdb
import pytest

from core import aidev

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_TABLES = ("pull_request", "pr_reviews", "pr_timeline", "pr_commits")


@pytest.fixture
def con(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    """Views over parquet files built from the hand-written CSV fixtures."""
    for table in FIXTURE_TABLES:
        source = (FIXTURES / f"{table}.csv").as_posix()
        target = (tmp_path / f"{table}.parquet").as_posix()
        duckdb.execute(f"COPY (SELECT * FROM read_csv('{source}', all_varchar = true)) TO '{target}'")
    return aidev.connect(base=tmp_path, tables=FIXTURE_TABLES)


def test_cutoff_keeps_the_last_day_and_drops_later_prs(con: duckdb.DuckDBPyConnection) -> None:
    ids = {row[0] for row in con.execute("SELECT id FROM pull_request").fetchall()}
    assert ids == {"1", "3"}


def test_cutoff_drops_later_reviews(con: duckdb.DuckDBPyConnection) -> None:
    bodies = [row[0] for row in con.execute("SELECT body FROM pr_reviews").fetchall()]
    assert bodies == ["before the cutoff"]


def test_cutoff_drops_later_events_and_keeps_undated_ones(con: duckdb.DuckDBPyConnection) -> None:
    rows = con.execute("SELECT event, commit_id FROM pr_timeline ORDER BY file_row_number").fetchall()
    assert rows == [("committed", "c1"), ("commented", None), ("committed", "c2")]


def test_tables_without_time_are_cut_through_their_pr(con: duckdb.DuckDBPyConnection) -> None:
    shas = {row[0] for row in con.execute("SELECT sha FROM pr_commits").fetchall()}
    assert shas == {"c1", "c2", "c4"}


def test_commit_file_order_is_kept(con: duckdb.DuckDBPyConnection) -> None:
    query = "SELECT sha FROM pr_commits WHERE pr_id = '1' ORDER BY file_row_number"
    assert [row[0] for row in con.execute(query).fetchall()] == ["c2", "c1"]


def test_timestamps_are_parsed(con: duckdb.DuckDBPyConnection) -> None:
    column_type = con.execute("SELECT typeof(created_at) FROM pull_request LIMIT 1").fetchone()
    assert column_type == ("TIMESTAMP",)


def test_missing_table_file_fails_clearly(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="pull_request.parquet is missing"):
        aidev.connect(base=tmp_path, tables=["pull_request"])
