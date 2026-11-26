"""The pr_commit_details cut keeps the needed columns for reviewed base-table PRs and counts missing patches.

Fixture PRs: 1 human inline comment (a file that changed lines has no patch), 2 AI-reviewer inline comment
(a binary file with no line change and a commit with no file, both without patch), 3 only another
bot comments, 4 only the agent replies in its own PR, 5 human comment but not in the base table, 6 no
inline comments, 7 human comment only after the cutoff, 8 force-pushed with a human comment (a file with
no line counts).
"""

from pathlib import Path

import duckdb
import pytest

from core import aidev, commit_details

FIXTURES = Path(__file__).parent / "fixtures" / "commit_details"


@pytest.fixture
def cut(tmp_path: Path) -> tuple[commit_details.Counts, Path]:
    """The cut built from the hand-written fixture, saved under `tmp_path`."""
    raw = tmp_path / "aidev"
    raw.mkdir()
    for table in commit_details.TABLES:
        source = (FIXTURES / f"{table}.csv").as_posix()
        duckdb.execute(
            f"COPY (SELECT * FROM read_csv('{source}', all_varchar = true)) TO '{raw / table}.parquet'"
        )
    base_table = tmp_path / "base_prs.parquet"
    duckdb.execute(
        f"COPY (SELECT * FROM read_csv('{(FIXTURES / 'base_prs.csv').as_posix()}')) TO '{base_table}'"
    )
    con = aidev.connect(base=raw, tables=commit_details.TABLES)
    commit_details.stream_settings(con, tmp_path / "tmp")
    output = tmp_path / "interim" / "pr_commit_details.parquet"
    return commit_details.build(con, base_table, output), output


def rows(output: Path, query: str) -> list[tuple]:
    """All rows a query over the saved cut (as `cut`) returns."""
    con = duckdb.connect()
    con.execute(f"CREATE VIEW cut AS SELECT * FROM read_parquet('{output.as_posix()}')")
    return con.execute(query).fetchall()


def test_keeps_only_prs_with_human_or_ai_reviewer_inline_comments(cut: tuple) -> None:
    _, output = cut
    assert rows(output, "SELECT DISTINCT pr_id FROM cut ORDER BY pr_id") == [(1,), (2,), (8,)]


def test_keeps_only_the_needed_columns(cut: tuple) -> None:
    _, output = cut
    con = duckdb.connect()
    described = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{output.as_posix()}')").fetchall()
    assert [(name, kind) for name, kind, *_ in described] == [
        ("sha", "VARCHAR"),
        ("pr_id", "BIGINT"),
        ("filename", "VARCHAR"),
        ("status", "VARCHAR"),
        ("additions", "BIGINT"),
        ("deletions", "BIGINT"),
        ("patch", "VARCHAR"),
    ]


def test_keeps_every_file_row_of_a_kept_pr_with_missing_values_as_null(cut: tuple) -> None:
    _, output = cut
    query = "SELECT sha, filename, additions, patch FROM cut WHERE pr_id IN (1, 8) ORDER BY sha, filename"
    assert rows(output, query) == [
        ("c1", "a.py", 5, "@@ -0 +1 @@ a"),
        ("c1", "big.json", 4, None),
        ("c2", "a.py", 2, "@@ -1 +1 @@ b"),
        ("c9", "t.py", None, "@@ -1 +1 @@ i"),
    ]


def test_counts_each_step_and_the_missing_patches(cut: tuple) -> None:
    counts, _ = cut
    assert counts == commit_details.Counts(
        base_prs=7,
        reviewed_prs=4,
        kept_prs=3,
        rows=7,
        rows_missing_patch=3,
        prs_with_missing_patch=2,
        missing_no_file=1,
        missing_no_line_change=1,
        missing_with_line_change=1,
    )
