"""core.claude_model maps trailer variants to model names and gives each Claude Code PR its model.

Fixture PRs (Claude Code unless noted): 1 has two Opus 4.6 trailers in different spellings, 2 has no
trailer, 3 mixes Opus 4.5 then Sonnet 4.6 twice, 4 has a generic Claude trailer then Opus 4.6, 5 has only
people as co-authors, 6 is a Copilot PR, 7 has no first-code moment, 8 ties Opus 4.5 and Sonnet 4.5.
"""

from pathlib import Path

import duckdb
import pytest

from core import claude_model

FIXTURES = Path(__file__).parent / "fixtures" / "claude_model"
COLUMNS = (
    "claude_model, n_commits_with_trailer, mixed, "
    "claude_model_at_first_code, n_commits_with_trailer_at_first_code, mixed_at_first_code"
)


def load() -> duckdb.DuckDBPyConnection:
    """The fixture tables `build()` reads, in a new connection."""
    con = duckdb.connect()
    for table in ("base_prs", "moments", "commits", "pr_commits"):
        source = (FIXTURES / f"{table}.csv").as_posix()
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv('{source}', header = true)")
    return con


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    """The fixture with `claude_model_all` built."""
    con = load()
    claude_model.build(con)
    return con


def row(con: duckdb.DuckDBPyConnection, pr_id: int) -> tuple:
    """Both views of one PR."""
    found = con.execute(f"SELECT {COLUMNS} FROM claude_model_all WHERE pr_id = {pr_id}").fetchone()
    assert found is not None
    return found


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ("claude opus 4.6 <noreply@anthropic.com>", "opus-4.6"),
        ("claude opus 4.6 (1m context) <noreply@anthropic.com>", "opus-4.6"),
        ("claude sonnet 4 <noreply@anthropic.com>", "sonnet-4"),
        ("claude haiku 4.5 <noreply@anthropic.com>", "haiku-4.5"),
        ("claude fable 5 <noreply@anthropic.com>", "fable-5"),
        ("claude (claude-opus-4-5) <noreply@anthropic.com>", "opus-4.5"),
        ("claude (us.anthropic.claude-sonnet-4-20250514-v1:0) <noreply@anthropic.com>", "sonnet-4"),
        ("claude (claude-4.6-opus) <noreply@anthropic.com>", "opus-4.6"),
        ("claude 4.6 (opus)", "opus-4.6"),
        ("claude code 2.1.63 / claude opus 4.6 <noreply@anthropic.com>", "opus-4.6"),
        ("·claude·sonnet·4.6·<noreply@anthropic.com>␊", "sonnet-4.6"),
        ("kai (claude opus 4.6) <noreply@anthropic.com>", "opus-4.6"),
        ("claude <noreply@anthropic.com>", claude_model.UNSPECIFIED),
        ("claude code", claude_model.UNSPECIFIED),
        ("claude sonnet <noreply@anthropic.com>", claude_model.UNSPECIFIED),
        ("alfred <noreply@anthropic.com>", claude_model.UNSPECIFIED),
        ("claude[bot] <209825114+claude[bot]@users.noreply.github.com>", claude_model.UNSPECIFIED),
        ("claude (glm-4.7) <noreply@anthropic.com>", claude_model.NON_CLAUDE),
        ("kimi k2.5 <noreply@anthropic.com>", claude_model.NON_CLAUDE),
        ("claudette <1+claudette@users.noreply.github.com>", None),
        ("jane doe <jane+git@anthropic.com>", None),
        ("test-suite-agent <testing@claude-flow.ai>", None),
    ],
)
def test_variants_map_to_model_names(variant: str, expected: str | None) -> None:
    assert claude_model.normalise(variant) == expected


def test_one_model_in_two_spellings(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 1) == ("opus-4.6", 2, False, "opus-4.6", 2, False)


def test_no_trailer(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 2) == (None, 0, False, None, 0, False)


def test_people_are_not_a_claude_trailer(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 5) == (None, 0, False, None, 0, False)


def test_mixed_models_are_flagged_and_kept(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 3) == ("sonnet-4.6", 3, True, "opus-4.5", 1, False)


def test_a_tie_goes_to_the_later_commit(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 8) == ("sonnet-4.5", 2, True, "sonnet-4.5", 2, True)


def test_unspecified_trailers_do_not_make_a_pr_mixed(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 4) == ("opus-4.6", 2, False, claude_model.UNSPECIFIED, 1, False)


def test_no_first_code_moment_leaves_that_view_null(con: duckdb.DuckDBPyConnection) -> None:
    assert row(con, 7) == ("sonnet-4.5", 1, False, None, None, None)


def test_only_claude_code_prs_get_a_row(con: duckdb.DuckDBPyConnection) -> None:
    assert [pr_id for (pr_id,) in con.execute("SELECT pr_id FROM claude_model_all").fetchall()] == [
        1,
        2,
        3,
        4,
        5,
        7,
        8,
    ]


def test_counts(con: duckdb.DuckDBPyConnection) -> None:
    summary = claude_model.counts(con)
    assert (summary["claude_code_prs"], summary["with_claude_trailer"], summary["mixed"]) == (7, 5, 2)
    assert summary["by_model"]["sonnet-4.5"] == {"prs": 2, "mixed": 1, "prs_at_first_code": 1}
    assert summary["by_month"]["2026-02"] == {"opus-4.6": 1, "sonnet-4.6": 1}
    assert {v["variant"]: v["claude_model"] for v in summary["variants"]}[
        "… <…@users.noreply.github.com>"
    ] is None


def test_a_later_commit_changes_no_first_code_value() -> None:
    first_code = "claude_model_at_first_code, n_commits_with_trailer_at_first_code, mixed_at_first_code"
    before = load()
    claude_model.build(before)
    after = load()
    after.execute("INSERT INTO commits VALUES (1, 'a3', 3), (2, 'b2', 2)")
    after.execute(
        "INSERT INTO pr_commits VALUES "
        "(1, 'a3', 'Co-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>'), "
        "(2, 'b2', 'Co-Authored-By: Claude Haiku 4.5 <noreply@anthropic.com>')"
    )
    claude_model.build(after)
    query = f"SELECT pr_id, {first_code} FROM claude_model_all ORDER BY pr_id"
    assert after.execute(query).fetchall() == before.execute(query).fetchall()
    assert row(after, 1)[:3] == ("opus-4.6", 3, True)


@pytest.mark.parametrize(
    ("variant", "public"),
    [
        ("claude opus 4.6 <noreply@anthropic.com>", "claude opus 4.6 <noreply@anthropic.com>"),
        ("jane doe <jane+git@anthropic.com>", "… <…@anthropic.com>"),
        ("claudette <1+claudette@users.noreply.github.com>", "… <…@users.noreply.github.com>"),
        ("kai (claude opus 4.6) <noreply@anthropic.com>", "… (claude opus 4.6) <noreply@anthropic.com>"),
        ("claude <claude@my-laptop.local>", "claude <claude@…>"),
        (
            "claude[bot] <41898282+claude[bot]@users.noreply.github.com>",
            "claude[bot] <41898282+claude[bot]@users.noreply.github.com>",
        ),
    ],
)
def test_public_variant_masks_people_and_private_addresses(variant: str, public: str) -> None:
    assert claude_model.public_variant(variant) == public
