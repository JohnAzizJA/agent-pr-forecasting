"""core.instruction_files keeps instruction-file changes with their added and removed lines.

Fixture PRs (repository 10 unless noted): 1 adds CLAUDE.md with front matter (and changes a source file),
merges main in (bringing an AGENTS.md line) and removes its own temporary note; 2 modifies
.github/copilot-instructions.md (and docs/agents.md, a case variant that is not kept); 3 adds AGENTS.md but
is not merged; 4 (repository 20) adds a skill whose patch is missing and a script; 5 adds a long line to
api/AGENTS.md and is merged on 2025-08-01; 6 removes a rule PR 1 added; 7 is merged after the data cutoff.
"""

from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from core import instruction_files

FIXTURES = Path(__file__).parent / "fixtures" / "instruction_files"


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    """The fixture tables, with `instruction_changes_all` built."""
    con = duckdb.connect()
    for table in ("pull_request", "pr_commit_details", "pr_commits"):
        source = (FIXTURES / f"{table}.csv").as_posix()
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv('{source}', header = true)")
    instruction_files.build(con)
    return con


@pytest.fixture
def saved(con: duckdb.DuckDBPyConnection, tmp_path: Path) -> Path:
    """The built table saved as parquet."""
    table = tmp_path / "instruction_changes.parquet"
    instruction_files.write(con, instruction_files.counts(con), table, tmp_path / "steps.json")
    return table


def change(con: duckdb.DuckDBPyConnection, sha: str, filename: str) -> tuple:
    """Kind, status, added and removed lines, and the three flags of one commit's instruction file."""
    row = con.execute(
        "SELECT kind, status, added_lines, removed_lines, patch_missing, merge_from_main, instruction_text "
        "FROM instruction_changes_all WHERE sha = ? AND filename = ?",
        [sha, filename],
    ).fetchone()
    assert row is not None
    return row


def rules(saved: Path, repo_id: int, after: str, before: str) -> list[str]:
    """`added_rules` for a window given as ISO dates."""
    return instruction_files.added_rules(
        repo_id, datetime.fromisoformat(after), datetime.fromisoformat(before), table=saved
    )


def test_only_instruction_files_are_kept(con: duckdb.DuckDBPyConnection) -> None:
    rows = con.execute("SELECT pr_id, filename, sha FROM instruction_changes_all").fetchall()
    assert rows == [
        (1, "AGENTS.md", "a2"),
        (1, "CLAUDE.md", "a1"),
        (1, "CLAUDE.md", "a3"),
        (2, ".github/copilot-instructions.md", "b1"),
        (3, "AGENTS.md", "c1"),
        (4, ".claude/skills/deploy/SKILL.md", "d1"),
        (4, ".claude/skills/deploy/run.py", "d2"),
        (5, "api/AGENTS.md", "e1"),
        (6, "CLAUDE.md", "f1"),
        (7, "CLAUDE.md", "g1"),
    ]


def test_an_added_file_keeps_its_added_lines(con: duckdb.DuckDBPyConnection) -> None:
    added = (
        "---\ndescription: project rules\n---\n# Rules\n- Use uv, never pip.\n\n1. Run make test before done."
    )
    assert change(con, "a1", "CLAUDE.md") == (
        "claude_md",
        "added",
        added + "\n- Temporary note.",
        "",
        False,
        False,
        True,
    )


def test_a_modified_file_keeps_added_and_removed_lines(con: duckdb.DuckDBPyConnection) -> None:
    assert change(con, "b1", ".github/copilot-instructions.md") == (
        "copilot_instructions",
        "modified",
        "- Use four spaces. Never tabs.",
        "- Use tabs.",
        False,
        False,
        True,
    )


def test_a_missing_patch_is_kept_with_empty_text_and_a_flag(con: duckdb.DuckDBPyConnection) -> None:
    assert change(con, "d1", ".claude/skills/deploy/SKILL.md") == (
        "claude_skills",
        "added",
        "",
        "",
        True,
        False,
        True,
    )


def test_merge_commits_and_code_files_are_flagged(con: duckdb.DuckDBPyConnection) -> None:
    assert change(con, "a2", "AGENTS.md")[5:] == (True, True)
    assert change(con, "d2", ".claude/skills/deploy/run.py")[5:] == (False, False)


def test_rows_carry_the_pr_dates(con: duckdb.DuckDBPyConnection) -> None:
    row = con.execute(
        "SELECT repo_id, pr_created_at, merged_at FROM instruction_changes_all WHERE pr_id = 3"
    ).fetchone()
    assert row == (10, datetime(2025, 7, 2, 8), None)


def test_counts(con: duckdb.DuckDBPyConnection) -> None:
    summary = instruction_files.counts(con)
    assert (summary["rows"], summary["prs"], summary["repositories"], summary["merged_prs"]) == (10, 7, 2, 6)
    assert summary["patch_missing"] == {"rows": 1, "prs": 1, "renamed": 0, "removed": 0, "other": 1}
    assert (summary["merge_from_main_rows"], summary["not_instruction_text_rows"]) == (1, 1)
    assert summary["merged_after_cutoff_prs"] == 1
    assert (summary["case_variant_prs"], summary["case_variant_prs_not_kept"]) == (1, 0)
    assert summary["by_kind"]["agents_md"] == {
        "rows": 3,
        "prs": 3,
        "repositories": 1,
        "merged_prs": 2,
        "merged_own": 1,
    }
    assert summary["by_agent"]["Claude_Code"]["repositories"] == 2
    assert summary["by_month"]["2025-07"]["prs"] == 4


def test_added_rules_keep_what_merged_prs_added_and_kept(saved: Path) -> None:
    assert rules(saved, 10, "2025-06-01", "2025-07-08") == [
        "Use uv, never pip.",
        "Run make test before done.",
        "Use four spaces. Never tabs.",
    ]


def test_added_rules_drop_what_a_later_pr_removed(saved: Path) -> None:
    assert rules(saved, 10, "2025-06-01", "2025-08-01") == [
        "Run make test before done.",
        "Use four spaces. Never tabs.",
    ]


def test_added_rules_skip_missing_patches_and_code_files(saved: Path) -> None:
    assert rules(saved, 20, "2025-01-01", "2026-01-01") == []


def test_added_rules_stop_at_the_data_cutoff(saved: Path) -> None:
    assert rules(saved, 10, "2026-01-01", "2027-01-01") == []


def test_long_lines_are_split_into_bullet_sized_items(saved: Path) -> None:
    assert rules(saved, 10, "2025-08-01", "2025-09-01") == [
        "Keep every handler small and give it one job, and name it after what it returns rather than how "
        "it works.",
        "Write a test for each handler before changing it, and run the whole suite before you open the pull "
        "request.",
    ]
