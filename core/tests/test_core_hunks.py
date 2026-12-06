"""core.hunks rebuilds a PR's cumulative diff at any commit and matches inline comments to its hunks.

Fixture PR 1 has three commits on `f.py` (base lines L1, L2, ...): commit a adds NEW after L2, commit b
changes L10 to L10x and adds `g.py`, commit c changes L18 to L18x. Its comments sit on each commit,
including comment 101 on the first commit, whose `commit_id` has since moved to the head (c). PRs 2 to 6
each fail one way: a file with no patch, a merge from main, a commit with no details, not in the commit
order (force-pushed), a renamed file.
"""

import json
from pathlib import Path

import duckdb
import pytest

from core import aidev, hunks
from core import commits as commit_order

FIXTURES = Path(__file__).parent / "fixtures" / "hunks"


def csv_source(table: str) -> str:
    """A fixture CSV read with every column as text."""
    return f"read_csv('{(FIXTURES / f'{table}.csv').as_posix()}', all_varchar = true)"


@pytest.fixture
def con(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    """AIDev views, the commit order and the patch cut over the fixture."""
    raw = tmp_path / "aidev"
    raw.mkdir()
    for table in hunks.TABLES:
        duckdb.execute(
            f"COPY (SELECT * FROM {csv_source(table)}) TO '{(raw / f'{table}.parquet').as_posix()}'"
        )
    commits_file = tmp_path / "commits.parquet"
    duckdb.execute(f"""
        COPY (SELECT CAST(pr_id AS BIGINT) AS pr_id, sha, CAST(position AS BIGINT) AS position,
                     NULL::TIMESTAMP AS time_after, NULL::TIMESTAMP AS time_before,
                     CAST(merge_from_main AS BOOLEAN) AS merge_from_main, 'timeline' AS order_source
              FROM {csv_source("commits")}) TO '{commits_file.as_posix()}'
    """)
    connection = aidev.connect(base=raw, tables=hunks.TABLES)
    commit_order.register(connection, commits_file)
    connection.execute(f"""
        CREATE VIEW cut AS
        SELECT sha, CAST(pr_id AS BIGINT) AS pr_id, filename, status,
               CAST(additions AS BIGINT) AS additions, CAST(deletions AS BIGINT) AS deletions, patch
        FROM {csv_source("cut")}
    """)
    return connection


@pytest.fixture
def built(
    con: duckdb.DuckDBPyConnection, tmp_path: Path
) -> tuple[duckdb.DuckDBPyConnection, hunks.Counts, list]:
    """The fixture run through `build()`, with its outputs under `tmp_path`."""
    counts, sheet = hunks.build(con, tmp_path / "hunks.parquet", tmp_path / "comment_hunks.parquet")
    for view, name in (("out_hunks", "hunks"), ("out_comments", "comment_hunks")):
        source = (tmp_path / f"{name}.parquet").as_posix()
        con.execute(f"CREATE VIEW {view} AS SELECT * FROM read_parquet('{source}')")
    return con, counts, sheet


def rows(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple]:
    """All rows a query returns."""
    return con.execute(query).fetchall()


def test_cumulative_diff_of_a_pr_with_several_commits(built: tuple) -> None:
    con, _, _ = built
    assert rows(
        con,
        """SELECT sha, filename, hunk_index, old_start, old_lines, new_start, new_lines, added, removed
           FROM out_hunks WHERE pr_id = 1 ORDER BY sha, filename, hunk_index""",
    ) == [
        ("a", "f.py", 0, 1, 5, 1, 6, 1, 0),
        ("b", "f.py", 0, 1, 5, 1, 6, 1, 0),
        ("b", "f.py", 1, 7, 7, 8, 7, 1, 1),
        ("b", "g,1.py", 0, 0, 0, 1, 3, 3, 0),
        ("c", "f.py", 0, 1, 5, 1, 6, 1, 0),
        ("c", "f.py", 1, 7, 7, 8, 7, 1, 1),
        ("c", "f.py", 2, 15, 7, 16, 7, 1, 1),
        ("c", "g,1.py", 0, 0, 0, 1, 3, 3, 0),
    ]


def test_comments_match_the_hunk_at_their_original_commit(built: tuple) -> None:
    con, _, _ = built
    assert rows(
        con,
        """SELECT comment_id, original_commit_id, side, line, hunk_index, header_agrees, text_agrees, status
           FROM out_comments WHERE status = 'matched' ORDER BY comment_id""",
    ) == [
        (101, "a", "RIGHT", 3, 0, True, True, "matched"),
        (102, "b", "RIGHT", 11, 1, True, True, "matched"),
        (103, "b", "LEFT", 10, 1, True, True, "matched"),
        (104, "b", "RIGHT", 11, 1, True, True, "matched"),
        (105, "c", "RIGHT", 2, 0, True, True, "matched"),
    ]


def test_a_comment_on_an_earlier_commit_uses_the_diff_of_that_commit(built: tuple) -> None:
    """Comment 101's commit_id moved to the head (c), but it is matched in the diff at its original a."""
    con, _, _ = built
    moved = "SELECT commit_id, original_commit_id FROM pr_review_comments WHERE CAST(id AS BIGINT) = 101"
    assert rows(con, moved) == [("c", "a")]
    assert rows(con, "SELECT original_commit_id, hunk_index FROM out_comments WHERE comment_id = 101") == [
        ("a", 0)
    ]


def test_failed_diffs_and_comments_are_counted_with_their_reason(built: tuple) -> None:
    con, counts, _ = built
    R = hunks.Reason
    assert dict(rows(con, "SELECT comment_id, status FROM out_comments WHERE status <> 'matched'")) == {
        106: R.LINE_NOT_IN_HUNK,
        107: R.NO_DIFF_HUNK,
        108: R.COMMIT_NOT_IN_PR,
        109: R.FILE_NOT_IN_DIFF,
        201: R.MISSING_PATCH,
        301: R.MERGE_FROM_MAIN,
        401: R.COMMIT_WITHOUT_DETAILS,
        501: R.NOT_IN_COMMIT_ORDER,
        601: R.RENAMED,
    }
    assert (counts.prs_with_comments, counts.prs_with_a_rebuilt_diff) == (6, 1)
    assert counts.prs_dropped == {
        R.MISSING_PATCH: 1,
        R.MERGE_FROM_MAIN: 1,
        R.COMMIT_WITHOUT_DETAILS: 1,
        R.NOT_IN_COMMIT_ORDER: 1,
        R.RENAMED: 1,
    }
    assert (counts.diffs, counts.diffs_rebuilt) == (8, 3)
    assert counts.diffs_dropped == {
        R.COMMIT_NOT_IN_PR: 1,
        R.MISSING_PATCH: 1,
        R.MERGE_FROM_MAIN: 1,
        R.COMMIT_WITHOUT_DETAILS: 1,
        R.RENAMED: 1,
    }
    assert (counts.comments, counts.comments_by_status["matched"]) == (14, 5)
    assert (counts.matched_header_agrees, counts.matched_text_agrees) == (5, 5)


def test_hand_check_sheet_shows_both_hunks_with_a_link(built: tuple, tmp_path: Path) -> None:
    con, _, sheet = built
    assert [(entry.pr_id, entry.comment.comment_id) for entry in sheet] == [(1, 101)]
    target = tmp_path / "sheet.md"
    hunks.write_sheet(con, sheet, target)
    text = target.read_text(encoding="utf-8")
    assert "https://github.com/org/alpha/pull/11" in text
    assert "@@ -1,5 +1,6 @@\n L1\n L2\n+NEW\n L3\n L4\n L5" in text


def patches(*items: tuple[str, str | None]) -> list[hunks.FilePatch]:
    """File patches of one file in commit order, from (status, patch) pairs."""
    return [hunks.FilePatch("f.py", status, patch, 1, 1) for status, patch in items]


def test_a_line_added_then_removed_leaves_no_change() -> None:
    added = "@@ -1,2 +1,3 @@\n L1\n+tmp\n L2"
    removed = "@@ -1,3 +1,2 @@\n L1\n-tmp\n L2"
    assert hunks.rebuild_file(patches(("modified", added), ("modified", removed))) == []


def test_a_line_removed_then_restored_leaves_no_change() -> None:
    removed = "@@ -1,3 +1,2 @@\n L1\n-L2\n L3"
    restored = "@@ -1,2 +1,3 @@\n L1\n+L2\n L3"
    assert hunks.rebuild_file(patches(("modified", removed), ("modified", restored))) == []


def test_a_patch_that_does_not_fit_fails() -> None:
    """Commit 2 expects `L2` where commit 1 left `NEW`: the order or a commit is wrong."""
    first = "@@ -1,2 +1,2 @@\n L1\n-L2\n+NEW"
    second = "@@ -1,2 +1,2 @@\n L1\n-L2\n+L2b"
    with pytest.raises(hunks.RebuildError) as error:
        hunks.rebuild_file(patches(("modified", first), ("modified", second)))
    assert error.value.reason == hunks.Reason.PATCH_DOES_NOT_FIT


def test_comment_line_reads_side_and_line_from_the_header() -> None:
    assert hunks.comment_line("@@ -10,4 +12,5 @@\n a\n-b\n+c").line == 13
    left = hunks.comment_line("@@ -10,4 +12,5 @@\n a\n-b")
    assert (left.side, left.line) == ("LEFT", 11)
    with pytest.raises(hunks.RebuildError):
        hunks.comment_line("no header")


@pytest.mark.parametrize(("gap", "hunk_count"), [(6, 1), (7, 2)])
def test_changes_six_unchanged_lines_apart_share_a_hunk_as_in_git(gap: int, hunk_count: int) -> None:
    """git merges two changes into one hunk when at most twice the context (6 lines) separates them."""
    lines = [f" L{n}" for n in range(2, 2 + gap)]
    patch = "\n".join(
        [f"@@ -1,{gap + 2} +1,{gap + 2} @@", "-L1", "+L1x", *lines, f"-L{gap + 2}", f"+L{gap + 2}x"]
    )
    assert len(hunks.rebuild_file(patches(("modified", patch)))) == hunk_count


def test_a_later_failure_leaves_earlier_commits_rebuilt() -> None:
    good = hunks.CommitPatches(
        "a", False, (hunks.FilePatch("f.py", "modified", "@@ -1,1 +1,2 @@\n L1\n+L2", 1, 0),)
    )
    no_patch = hunks.CommitPatches("b", False, (hunks.FilePatch("big.lock", "modified", None, 900, 0),))
    diffs = hunks.cumulative_diffs([good, no_patch], ["a", "b"])
    assert list(diffs["a"]) == ["f.py"]
    assert diffs["b"] == hunks.Reason.MISSING_PATCH


def test_steps_are_saved_as_json_with_each_reason(built: tuple, tmp_path: Path) -> None:
    _, counts, _ = built
    target = tmp_path / "steps.json"
    hunks.write_steps(counts, target)
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["comments_by_status"]["matched"] == 5
    assert saved["prs_dropped"][hunks.Reason.RENAMED] == 1
    assert saved["diffs"] == 8


def headers(hunk_list: list[hunks.Hunk]) -> list[tuple[int, int, int, int]]:
    """The @@ numbers of each hunk."""
    return [(h.old_start, h.old_lines, h.new_start, h.new_lines) for h in hunk_list]


def test_a_deleted_file_has_no_lines_past_its_end() -> None:
    assert headers(hunks.rebuild_file(patches(("removed", "@@ -1,2 +0,0 @@\n-a\n-b")))) == [(1, 2, 0, 0)]


def test_a_patch_that_reaches_the_file_end_fixes_where_the_file_ends() -> None:
    """Only one context line follows the change, so the file ends there: no extra context lines."""
    assert headers(hunks.rebuild_file(patches(("modified", "@@ -1,3 +1,4 @@\n a\n b\n+X\n c")))) == [
        (1, 3, 1, 4)
    ]


def test_a_new_file_starts_at_zero() -> None:
    assert headers(hunks.rebuild_file(patches(("added", "@@ -0,0 +1,2 @@\n+a\n+b")))) == [(0, 0, 1, 2)]


def test_adding_a_final_newline_changes_the_last_line_as_in_git() -> None:
    patch = "@@ -1,2 +1,3 @@\n a\n-b\n\\ No newline at end of file\n+b\n+c"
    [hunk] = hunks.rebuild_file(patches(("modified", patch)))
    assert [line.kind for line in hunk.lines] == [" ", "-", "+", "+"]
    assert (hunk.old_start, hunk.old_lines, hunk.new_start, hunk.new_lines) == (1, 2, 1, 3)


def test_an_empty_patch_counts_as_missing() -> None:
    with pytest.raises(hunks.RebuildError) as error:
        hunks.rebuild_file([hunks.FilePatch("f.py", "modified", "", 3, 0)])
    assert error.value.reason == hunks.Reason.MISSING_PATCH
    assert hunks.rebuild_file([hunks.FilePatch("logo.png", "modified", "", 0, 0)]) == []


def test_a_comment_on_a_context_line_points_at_the_new_file() -> None:
    target = hunks.comment_line("@@ -5,4 +7,5 @@\n a\n-b\n+c\n d")
    assert (target.side, target.line) == ("RIGHT", 9)


def test_two_different_rows_for_one_file_in_a_commit_drop_the_diff() -> None:
    conflicting = hunks.FilePatch("f.py", hunks.CONFLICTING, None, None, None)
    commit = hunks.CommitPatches("a", False, (conflicting,))
    assert hunks.cumulative_diffs([commit], ["a"])["a"] == hunks.Reason.CONFLICTING_ROWS


def test_a_comment_on_a_last_line_without_newline_agrees_with_its_hunk() -> None:
    """GitHub cuts diff_hunk at the commented line, before the "No newline" mark that follows it."""
    patch = "@@ -1,2 +1,3 @@\n a\n b\n+c\n\\ No newline at end of file"
    diff = {"f.py": hunks.rebuild_file(patches(("modified", patch)))}
    match = hunks.match_comment(diff, "f.py", "@@ -1,2 +1,3 @@\n a\n b\n+c")
    assert (match.header_agrees, match.text_agrees) == (True, True)


def test_a_patch_past_a_known_file_end_does_not_fit() -> None:
    """The first patch shows the file ends after line 3; a later patch on line 10 cannot be right."""
    first = "@@ -1,3 +1,4 @@\n a\n b\n+X\n c"
    later = "@@ -8,3 +8,4 @@\n h\n i\n+Y\n j"
    with pytest.raises(hunks.RebuildError) as error:
        hunks.rebuild_file(patches(("modified", first), ("modified", later)))
    assert error.value.reason == hunks.Reason.PATCH_DOES_NOT_FIT


def test_read_prs_merges_identical_rows_and_flags_different_ones() -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE hunk_batch AS SELECT 1::BIGINT AS pr_id")
    con.execute(
        "CREATE TABLE commits AS "
        "SELECT 1::BIGINT AS pr_id, 'a' AS sha, 1 AS position, false AS merge_from_main"
    )
    con.execute("""
        CREATE TABLE cut AS SELECT * FROM (VALUES
            ('a', 1::BIGINT, 'same.py', 'modified', 1::BIGINT, 0::BIGINT, '@@ -1,1 +1,2 @@\n a\n+b'),
            ('a', 1::BIGINT, 'same.py', 'modified', 1::BIGINT, 0::BIGINT, '@@ -1,1 +1,2 @@\n a\n+b'),
            ('a', 1::BIGINT, 'differs.py', 'modified', 1::BIGINT, 0::BIGINT, '@@ -1,1 +1,2 @@\n a\n+b'),
            ('a', 1::BIGINT, 'differs.py', 'modified', 1::BIGINT, 0::BIGINT, '@@ -1,1 +1,2 @@\n a\n+c')
        ) AS t(sha, pr_id, filename, status, additions, deletions, patch)
    """)
    [(pr_id, [commit])] = list(hunks.read_prs(con))
    statuses = {item.filename: item.status for item in commit.files}
    assert (pr_id, statuses) == (1, {"same.py": "modified", "differs.py": hunks.CONFLICTING})
