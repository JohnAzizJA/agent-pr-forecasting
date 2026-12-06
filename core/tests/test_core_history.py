"""core.history counts what earlier PRs of the same repository did to a PR's files, using only the past.

Fixture (repository 100 unless said): PRs 1 to 4 in time order, PR 5 alone in repository 200.
Files: PR 1 a.py and b.py, PR 2 a.py, PR 3 a.py and c.py, PR 4 a.py, PR 5 a.py.
Inline comments on a.py: a human on PR 1 (Jan 2), Copilot replying in its own PR 1 (an agent, not a
human), an AI reviewer on PR 2, a human on PR 1 posted Jan 25 (after PR 3 opened, before PR 4); on c.py
a human on PR 3. Rework: PR 1 yes (closed Jan 15), PR 2 no (closed Jan 18), PR 3 yes (closed Feb 5,
after PR 4 opened). `later/` adds data that must change nothing for PRs 1 to 5: a PR opened at the same
second as PR 4, a PR opened in March, and a March human comment on PR 1.
"""

from pathlib import Path

import duckdb
import pytest

from core import aidev, history

FIXTURES = Path(__file__).parent / "fixtures" / "history"
TARGET_PRS = (1, 2, 3, 4, 5)


def connect(tmp_path: Path, with_later_data: bool = False) -> duckdb.DuckDBPyConnection:
    """AIDev views over the fixture, with the model's inputs `prs`, `files` and `rework` added."""
    raw = tmp_path / ("aidev_later" if with_later_data else "aidev")
    raw.mkdir()
    folders = [FIXTURES, FIXTURES / "later"] if with_later_data else [FIXTURES]
    for table in (*history.TABLES, "rework"):
        sources = ", ".join(f"'{(folder / f'{table}.csv').as_posix()}'" for folder in folders)
        target = (raw / f"{table}.parquet").as_posix()
        duckdb.execute(
            f"COPY (SELECT * FROM read_csv([{sources}], all_varchar = true, union_by_name = true)) "
            f"TO '{target}'"
        )
    con = aidev.connect(base=raw, tables=history.TABLES)
    targets = ", ".join(str(pr) for pr in TARGET_PRS)
    con.execute(
        f"CREATE TABLE prs AS SELECT CAST(id AS BIGINT) AS pr_id, CAST(NULL AS TIMESTAMP) AS as_of "
        f"FROM pull_request WHERE CAST(id AS BIGINT) IN ({targets})"
    )
    con.execute(f"CREATE TABLE files AS SELECT * FROM read_csv('{(FIXTURES / 'files.csv').as_posix()}')")
    con.execute(
        "CREATE TABLE rework AS SELECT CAST(pr_id AS BIGINT) AS pr_id, CAST(reworked AS BOOLEAN) AS reworked "
        f"FROM read_parquet('{(raw / 'rework.parquet').as_posix()}')"
    )
    return con


def rows(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple]:
    """All rows a query returns."""
    return con.execute(query).fetchall()


FILE_QUERY = "SELECT pr_id, filename, earlier_changes, earlier_human_comments FROM file_history"
PR_QUERY = """SELECT pr_id, earlier_prs, files, files_with_earlier_changes, earlier_changes_total,
                     earlier_changes_max, earlier_human_comments_total, earlier_rework_prs,
                     earlier_rework_rate
              FROM pr_history"""


def test_file_history_counts_earlier_changes_and_human_comments(tmp_path: Path) -> None:
    con = connect(tmp_path)
    history.build(con, "prs", "files", "rework")
    assert rows(con, FILE_QUERY) == [
        (1, "a.py", 0, 0),
        (1, "b.py", 0, 0),
        (2, "a.py", 1, 1),
        (3, "a.py", 2, 1),
        (3, "c.py", 0, 0),
        (4, "a.py", 3, 2),
        (5, "a.py", 0, 0),
    ]


def test_pr_history_sums_files_and_counts_earlier_rework(tmp_path: Path) -> None:
    con = connect(tmp_path)
    history.build(con, "prs", "files", "rework")
    assert rows(con, PR_QUERY) == [
        (1, 0, 2, 0, 0, 0, 0, 0, None),
        (2, 1, 1, 1, 1, 1, 1, 0, None),
        (3, 2, 2, 1, 2, 2, 1, 2, 0.5),
        (4, 3, 1, 1, 3, 3, 2, 2, 0.5),
        (5, 0, 1, 0, 0, 0, 0, 0, None),
    ]


def test_later_data_changes_nothing(tmp_path: Path) -> None:
    """Leakage: PRs, comments and closings at or after each PR's moment leave its features unchanged."""
    before = connect(tmp_path)
    history.build(before, "prs", "files", "rework")
    after = connect(tmp_path, with_later_data=True)
    history.build(after, "prs", "files", "rework")
    assert rows(after, "SELECT count(*) FROM pull_request") == [(7,)]
    assert rows(after, FILE_QUERY) == rows(before, FILE_QUERY)
    assert rows(after, PR_QUERY) == rows(before, PR_QUERY)


def test_later_prediction_moment_sees_later_comments(tmp_path: Path) -> None:
    """A model predicting later (e.g. at the first review) passes `as_of`; still only earlier PRs count."""
    con = connect(tmp_path)
    con.execute("UPDATE prs SET as_of = TIMESTAMP '2026-01-26 00:00:00' WHERE pr_id = 3")
    history.build(con, "prs", "files", "rework")
    assert rows(con, f"{FILE_QUERY} WHERE pr_id = 3") == [(3, "a.py", 2, 2), (3, "c.py", 0, 0)]
    assert rows(con, "SELECT earlier_prs FROM pr_history WHERE pr_id = 3") == [(2,)]


def test_without_rework_labels_the_rate_is_missing(tmp_path: Path) -> None:
    con = connect(tmp_path)
    history.build(con, "prs", "files")
    assert rows(con, "SELECT DISTINCT earlier_rework_prs, earlier_rework_rate FROM pr_history") == [(0, None)]


def test_coverage_counts_prs_and_files_without_history(tmp_path: Path) -> None:
    con = connect(tmp_path)
    result = history.build(con, "prs", "files", "rework")
    assert result == history.Coverage(
        prs=5,
        prs_dropped_not_in_aidev=0,
        prs_without_earlier_prs=2,
        prs_without_rework_history=3,
        files=7,
        files_dropped=0,
        files_without_earlier_changes=4,
        files_without_earlier_human_comments=4,
    )


@pytest.mark.parametrize("pr_id", [1, 5])
def test_prs_with_no_earlier_prs_get_explicit_zeros(tmp_path: Path, pr_id: int) -> None:
    con = connect(tmp_path)
    history.build(con, "prs", "files", "rework")
    assert rows(con, f"SELECT earlier_prs, earlier_changes_total FROM pr_history WHERE pr_id = {pr_id}") == [
        (0, 0)
    ]


def test_dropped_inputs_are_counted(tmp_path: Path) -> None:
    """A PR not in AIDev, a file of a PR not asked for and a file with no name are dropped and counted."""
    con = connect(tmp_path)
    con.execute("INSERT INTO prs VALUES (99, NULL)")
    con.execute("INSERT INTO files VALUES (6, 'a.py'), (1, NULL)")
    result = history.build(con, "prs", "files", "rework")
    assert (result.prs, result.prs_dropped_not_in_aidev) == (5, 1)
    assert (result.files, result.files_dropped) == (7, 2)


def test_a_pr_listed_twice_fails(tmp_path: Path) -> None:
    con = connect(tmp_path)
    con.execute("INSERT INTO prs VALUES (3, TIMESTAMP '2026-01-26 00:00:00')")
    with pytest.raises(history.HistoryError, match="more than once"):
        history.build(con, "prs", "files", "rework")


def test_a_moment_before_the_pr_opened_fails(tmp_path: Path) -> None:
    con = connect(tmp_path)
    con.execute("UPDATE prs SET as_of = TIMESTAMP '2026-01-19 00:00:00' WHERE pr_id = 3")
    with pytest.raises(history.HistoryError, match="before their created_at"):
        history.build(con, "prs", "files", "rework")
