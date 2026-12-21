"""Every change to an agent instruction file in an AIDev PR, with its date and its added and removed lines.

Instruction files are the paths in `INSTRUCTION_FILES` (one named list for the whole project). Rows come
from the full `pr_commit_details` (one row per file per commit), filtered on `filename` only, so the 12.4 GB
file is streamed and only matching patches are read. Each row keeps the PR's repository, `created_at` and
`merged_at`, and splits the patch into `added_lines` and `removed_lines` (text, one line per line, the
`+`/`-` marker dropped). A row whose patch is missing (very large or license-masked file, binary, pure
rename: the `aidev` skill, gotcha 3) is kept with empty text and `patch_missing` true. Two flags say which
rows carry the PR's own instruction text: `merge_from_main` (the commit merges the base branch in, so its
diff is the base branch's change; rule of `core.commits`) and `instruction_text` (a Markdown or text file,
not code or data under `.claude/skills/**` and the other folders).

`added_rules(repo_id, after, before)` gives the rule-sized items a repository's merged PRs added in a window.
`uv run python -m core.instruction_files` (about 30 s). Counts are in `core/README.md`.
"""

import json
import logging
import re
from datetime import datetime, time, timedelta
from itertools import groupby
from pathlib import Path

import duckdb

from core import aidev, commit_details, commits
from core.config import AIDEV_CUTOFF, interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "pr_commit_details", "pr_commits")
TABLE_NAME = "instruction_changes"

INSTRUCTION_FILES: dict[str, str] = {
    "agents_md": r"(^|/)AGENTS\.md$",
    "claude_md": r"(^|/)CLAUDE\.md$",
    "claude_rules": r"(^|/)\.claude/rules/",
    "claude_agents": r"(^|/)\.claude/agents/",
    "claude_skills": r"(^|/)\.claude/skills/",
    "copilot_instructions": r"(^|/)\.github/copilot-instructions\.md$",
    "github_instructions": r"(^|/)\.github/instructions/",
    "cursorrules": r"(^|/)\.cursorrules$",
    "cursor_rules": r"(^|/)\.cursor/rules/",
    "gemini_md": r"(^|/)GEMINI\.md$",
    "windsurfrules": r"(^|/)\.windsurfrules$",
}
"""File kind -> regular expression on `filename`, matched case-sensitively, in any folder."""
ANY_INSTRUCTION_FILE = "|".join(f"({pattern})" for pattern in INSTRUCTION_FILES.values())
INSTRUCTION_TEXT_PATTERN = r"(?i)(\.(md|mdc|markdown|txt)$)|((^|/)\.(cursorrules|windsurfrules)$)"
"""Files whose lines are instruction text; other files in those folders (scripts, JSON) are code or data."""
CASE_VARIANT_PATTERN = r"(?i)(^|/)(agents|claude|gemini)\.md$"
"""Other spellings of the Markdown names (`agents.md`, `Claude.md`): counted, not kept."""
DATA_END = datetime.combine(AIDEV_CUTOFF + timedelta(days=1), time())
"""`added_rules` windows stop here: later merges are only partly in the v5 snapshot."""

MAX_ITEM_CHARS = 200
"""An added line longer than this is split at sentence ends into bullet-sized items."""
FRONT_MATTER_MARK = "---"
MARKER_PATTERN = re.compile(r"^(#+|>|[-*+]|\d+[.)])\s+(\[[ xX]\]\s+)?")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
HAS_WORD = re.compile(r"\w")

PATCH_MISSING = "(d.patch IS NULL OR d.patch = '')"
LINES_SQL = (
    "array_to_string(list_transform(list_filter(string_split(d.patch, chr(10)), "
    "lambda x: starts_with(x, '{marker}')), lambda x: x[2:]), chr(10))"
)

BUILD_SQL = f"""
CREATE OR REPLACE TABLE {TABLE_NAME}_all AS
SELECT
    CAST(d.pr_id AS BIGINT) AS pr_id,
    p.repo_id,
    d.sha,
    d.filename,
    d.status,
    CASE {
    " ".join(
        f"WHEN regexp_matches(d.filename, '{pattern}') THEN '{kind}'"
        for kind, pattern in INSTRUCTION_FILES.items()
    )
} END AS kind,
    CASE WHEN {PATCH_MISSING} THEN '' ELSE {LINES_SQL.format(marker="+")} END AS added_lines,
    CASE WHEN {PATCH_MISSING} THEN '' ELSE {LINES_SQL.format(marker="-")} END AS removed_lines,
    {PATCH_MISSING} AS patch_missing,
    coalesce(m.merge_from_main, false) AS merge_from_main,
    regexp_matches(d.filename, '{INSTRUCTION_TEXT_PATTERN}') AS instruction_text,
    p.created_at AS pr_created_at,
    p.merged_at
FROM pr_commit_details d
JOIN pull_request p ON p.id = d.pr_id
LEFT JOIN (
    SELECT pr_id, sha, bool_or(coalesce({commits.MERGE_FROM_MAIN_SQL}, false)) AS merge_from_main
    FROM pr_commits GROUP BY pr_id, sha
) m ON m.pr_id = d.pr_id AND m.sha = d.sha
WHERE regexp_matches(d.filename, '{ANY_INSTRUCTION_FILE}')
ORDER BY pr_id, filename, sha
"""


def build(con: duckdb.DuckDBPyConnection) -> dict:
    """Create `instruction_changes_all` from the `TABLES` views and count it."""
    con.execute(BUILD_SQL)
    return counts(con)


def counts(con: duckdb.DuckDBPyConnection) -> dict:
    """Rows, PRs and repositories overall, per file kind, per agent and per month; missing patches and flags.

    PRs "with own changes" have at least one row not from a merge-from-main commit.
    """
    table = f"{TABLE_NAME}_all c JOIN pull_request p ON p.id = c.pr_id"
    total = _one(con, f"SELECT count(*), count(DISTINCT c.pr_id), count(DISTINCT c.repo_id) FROM {table}")
    merged = _one(
        con,
        f"SELECT count(DISTINCT c.pr_id), count(DISTINCT c.repo_id) FROM {table} "
        "WHERE c.merged_at IS NOT NULL",
    )
    missing = _one(
        con,
        f"""
        SELECT count(*), count(DISTINCT c.pr_id),
               count(*) FILTER (WHERE c.status = 'renamed'),
               count(*) FILTER (WHERE c.status = 'removed')
        FROM {table} WHERE c.patch_missing
        """,
    )
    case_variants = _one(
        con,
        f"""
        SELECT count(DISTINCT pr_id), count(DISTINCT pr_id) FILTER (
            WHERE pr_id NOT IN (SELECT pr_id FROM {TABLE_NAME}_all)
        )
        FROM pr_commit_details
        WHERE regexp_matches(filename, '{CASE_VARIANT_PATTERN}')
          AND NOT regexp_matches(filename, '{ANY_INSTRUCTION_FILE}')
        """,
    )
    flags = _one(
        con,
        f"""
        SELECT count(*) FILTER (WHERE merge_from_main),
               count(DISTINCT pr_id) FILTER (WHERE NOT merge_from_main),
               count(DISTINCT pr_id) FILTER (WHERE NOT merge_from_main AND merged_at IS NOT NULL),
               count(DISTINCT repo_id) FILTER (WHERE NOT merge_from_main AND merged_at IS NOT NULL),
               count(*) FILTER (WHERE NOT instruction_text),
               count(DISTINCT pr_id) FILTER (WHERE merged_at >= TIMESTAMP '{DATA_END}')
        FROM {TABLE_NAME}_all
        """,
    )
    return {
        "rows": total[0],
        "prs": total[1],
        "repositories": total[2],
        "merged_prs": merged[0],
        "merged_repositories": merged[1],
        "patch_missing": {
            "rows": missing[0],
            "prs": missing[1],
            "renamed": missing[2],
            "removed": missing[3],
            "other": missing[0] - missing[2] - missing[3],
        },
        "merge_from_main_rows": flags[0],
        "prs_with_own_changes": flags[1],
        "merged_prs_with_own_changes": flags[2],
        "merged_repositories_with_own_changes": flags[3],
        "not_instruction_text_rows": flags[4],
        "merged_after_cutoff_prs": flags[5],
        "case_variant_prs": case_variants[0],
        "case_variant_prs_not_kept": case_variants[1],
        "repeated_keys": _one(
            con, f"SELECT count(*) - count(DISTINCT (pr_id, sha, filename)) FROM {TABLE_NAME}_all"
        )[0],
        "by_status": _grouped(con, f"SELECT c.status, count(*) FROM {table} GROUP BY 1 ORDER BY 2 DESC"),
        "by_kind": _breakdown(con, table, "c.kind"),
        "by_agent": _breakdown(con, table, "p.agent"),
        "by_month": _breakdown(con, table, "strftime(c.pr_created_at, '%Y-%m')", order="1"),
    }


def _breakdown(con: duckdb.DuckDBPyConnection, table: str, key: str, order: str = "3 DESC") -> dict:
    """Rows, PRs, repositories, merged PRs and merged PRs with own changes for each value of `key`."""
    rows = con.execute(
        f"""
        SELECT {key}, count(*), count(DISTINCT c.pr_id), count(DISTINCT c.repo_id),
               count(DISTINCT c.pr_id) FILTER (WHERE c.merged_at IS NOT NULL),
               count(DISTINCT c.pr_id) FILTER (WHERE c.merged_at IS NOT NULL AND NOT c.merge_from_main)
        FROM {table} GROUP BY 1 ORDER BY {order}
        """
    ).fetchall()
    return {
        value: {"rows": n_rows, "prs": prs, "repositories": repos, "merged_prs": merged, "merged_own": own}
        for value, n_rows, prs, repos, merged, own in rows
    }


def _grouped(con: duckdb.DuckDBPyConnection, query: str) -> dict:
    """A two-column query as a dict."""
    return dict(con.execute(query).fetchall())


def _one(con: duckdb.DuckDBPyConnection, query: str) -> tuple:
    """The single row a query returns."""
    row = con.execute(query).fetchone()
    return row if row is not None else ()


def write(con: duckdb.DuckDBPyConnection, summary: dict, table: Path, steps_file: Path) -> None:
    """Save `instruction_changes_all` as parquet and its counts as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {TABLE_NAME}_all TO '{target}' (FORMAT parquet, COMPRESSION zstd)")
    steps_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def register(con: duckdb.DuckDBPyConnection, table: Path) -> None:
    """Add the view `instruction_changes` over the saved table."""
    source = table.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}')")


def rule_items(text: str) -> list[str]:
    """Lines as bullet-sized items: markers dropped; headings, front matter, markup skipped; long split."""
    lines = text.splitlines()
    if lines and lines[0].strip() == FRONT_MATTER_MARK:
        ends = [n for n, line in enumerate(lines[1:], 1) if line.strip() == FRONT_MATTER_MARK]
        lines = lines[ends[0] + 1 :] if ends else lines
    items = []
    for line in lines:
        if line.lstrip().startswith(("#", "```")):
            continue
        stripped = MARKER_PATTERN.sub("", line.strip()).strip()
        if not HAS_WORD.search(stripped):
            continue
        if len(stripped) <= MAX_ITEM_CHARS:
            items.append(stripped)
        else:
            items.extend(part for part in SENTENCE_END.split(stripped) if HAS_WORD.search(part))
    return items


def added_rules(repo_id: int, after: datetime, before: datetime, table: Path | None = None) -> list[str]:
    """Items a repository's merged PRs added to its instruction files and kept, merged in [`after`, `before`).

    Only the PR's own instruction text counts: rows from merge-from-main commits, code or data files and
    missing patches are skipped. Within a PR and file, an item added and also removed is dropped (commits
    have no order, so a rule added then deleted cancels out); an item a later PR in the window removes from
    the same file is dropped too. Each item is returned once, in merge order. `before` is capped at the end
    of the data (`DATA_END`). `table` defaults to the saved `instruction_changes.parquet`.
    """
    source = (
        (table or interim_paths(load_settings().data_dir).instruction_changes).as_posix().replace("'", "''")
    )
    rows = duckdb.execute(
        f"""
        SELECT pr_id, filename, added_lines, removed_lines
        FROM read_parquet('{source}')
        WHERE repo_id = ? AND merged_at >= ? AND merged_at < ?
          AND NOT patch_missing AND NOT merge_from_main AND instruction_text
        ORDER BY merged_at, pr_id, filename, sha
        """,
        [repo_id, after, min(before, DATA_END)],
    ).fetchall()
    kept: dict[tuple[str, str], None] = {}
    for (_, filename), changes in groupby(rows, key=lambda row: (row[0], row[1])):
        changes = list(changes)
        added = [item for change in changes for item in rule_items(change[2])]
        removed = {item for change in changes for item in rule_items(change[3])}
        for item in removed - set(added):
            kept.pop((filename, item), None)
        kept.update(dict.fromkeys((filename, item) for item in added if item not in removed))
    return list(dict.fromkeys(item for _, item in kept))


def main() -> None:
    """Extract every instruction-file change from the full `pr_commit_details` into `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    commit_details.stream_settings(con, paths.duckdb_temp)
    summary = build(con)
    write(con, summary, paths.instruction_changes, paths.instruction_changes_steps)
    logger.info("%s", json.dumps({k: v for k, v in summary.items() if not k.startswith("by_")}, indent=2))
    logger.info("Saved %s and %s", paths.instruction_changes, paths.instruction_changes_steps)


if __name__ == "__main__":
    main()
