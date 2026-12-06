"""The base table has one row per PR, applies the cutoff and leaves out force-pushed PRs by default.

Fixture PRs: 1 created on the cutoff day, 2 after it, 3 with a commit missing from the details,
4 force-pushed, 5 with no commits, 6 in an unknown repository, 7 force-pushed only after the cutoff.
"""

import json
from pathlib import Path

import duckdb
import pytest

from core import aidev, base_table

FIXTURES = Path(__file__).parent / "fixtures" / "base_table"


@pytest.fixture
def built(tmp_path: Path) -> tuple[duckdb.DuckDBPyConnection, list[base_table.Step], Path]:
    """The base table built from the hand-written fixture and saved under `tmp_path`."""
    raw = tmp_path / "aidev"
    raw.mkdir()
    for table in (*base_table.TABLES, "pr_timeline"):
        source = (FIXTURES / f"{table}.csv").as_posix()
        target = (raw / f"{table}.parquet").as_posix()
        duckdb.execute(f"COPY (SELECT * FROM read_csv('{source}', all_varchar = true)) TO '{target}'")
    con = aidev.connect(base=raw, tables=base_table.TABLES)
    steps = base_table.build(con, raw)
    table = tmp_path / "interim" / "base_prs.parquet"
    base_table.write(con, steps, table, tmp_path / "interim" / "steps.json")
    return con, steps, table


def rows(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple]:
    """All rows a query returns."""
    return con.execute(query).fetchall()


def test_one_row_per_pr_and_cutoff_applied(built: tuple) -> None:
    con, _, table = built
    base_table.register(con, table, include_force_pushed=True)
    assert rows(con, "SELECT pr_id FROM base_prs ORDER BY pr_id") == [(1,), (3,), (4,), (5,), (7,)]


def test_force_pushed_prs_are_flagged_and_left_out_by_default(built: tuple) -> None:
    con, _, table = built
    base_table.register(con, table)
    assert rows(con, "SELECT pr_id FROM base_prs ORDER BY pr_id") == [(1,), (3,), (5,)]
    base_table.register(con, table, include_force_pushed=True)
    assert rows(con, "SELECT pr_id FROM base_prs WHERE force_pushed ORDER BY pr_id") == [(4,), (7,)]


def test_size_and_commits_count_each_commit_once(built: tuple) -> None:
    con, _, table = built
    base_table.register(con, table)
    query = """SELECT pr_id, repository, n_commits, files_changed, additions, deletions, size_complete
               FROM base_prs ORDER BY pr_id"""
    assert rows(con, query) == [
        (1, "org/alpha", 2, 2, 13, 5, True),
        (3, "org/beta", 2, 1, 5, 5, False),
        (5, "org/alpha", 0, None, None, None, False),
    ]


def test_steps_record_what_each_filter_dropped(built: tuple, tmp_path: Path) -> None:
    _, steps, _ = built
    assert [(step.rows, step.dropped) for step in steps] == [(7, 0), (6, 1), (5, 1), (3, 2)]
    saved = json.loads((tmp_path / "interim" / "steps.json").read_text(encoding="utf-8"))
    assert [step["dropped"] for step in saved] == [0, 1, 1, 2]
