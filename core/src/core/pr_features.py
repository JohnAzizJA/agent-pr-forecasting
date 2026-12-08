"""Shared PR features at each prediction moment, built once so no model leaks later data or keeps a copy.

One row per PR and moment (`core.moments`): a `task` row for every base-table PR, and a `first_code` row
for every PR with a first-code moment. Everything uses only what existed strictly before the row's moment
(`moment_time`), and earlier PRs are those created strictly before the PR's own `created_at`:
- task text: title and body length, checklist, code block, mentions of tests; linked issues created
  before the moment, with their title and body length. Title and body are the v5 snapshot (renamed PRs:
  the `aidev` skill, gotcha 17);
- agent;
- author: account age at the moment and followers (a snapshot value) from `all_user`, and the author's
  earlier PRs in the repository;
- repository: earlier agent PRs, and the earlier correction rate when a corrections table is passed (the
  hook for `core.corpus`; NULL until then);
- first-code rows only: size and files of the commits present at the moment (`code_position`), never the
  snapshot size of `core.base_table`.
`uv run python -m core.pr_features` after `core.moments`. Caveats are in `core/README.md`.
"""

import json
import logging
from pathlib import Path

import duckdb

from core import aidev, base_table, commits, moments
from core.config import interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "pr_commit_details", "issue", "related_issue", "all_user")
"""The `core.aidev` views `build()` reads, besides `moments` and `commits`."""
TABLE_NAME = "pr_features"

TASK = "task"
FIRST_CODE = "first_code"

CHECKLIST_PATTERN = r"(?m)^\s*[-*+] \[[ xX]\]"
"""A Markdown task-list item."""
CODE_BLOCK_MARK = "```"
TESTS_PATTERN = r"(?i)\b(tests?|testing|tested|specs?)\b"
"""A mention of tests in the title or body."""
TEST_FILE_PATTERN = (
    r"(?i)((^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$)"
)
"""A test file: in a test folder, or named test_*, *_test.* or *.test.* / *.spec.*."""
EXTENSION_PATTERN = r"\.([^./]+)$"

CORRECTIONS_SQL = """
SELECT
    r.pr_id, r.moment,
    count(DISTINCT e.pr_id) AS earlier_corrected_prs
FROM rows r
JOIN prs e ON e.repo_id = r.repo_id AND e.created_at < r.created_at
JOIN {corrections} c ON c.pr_id = e.pr_id AND c.created_at < r.moment_time
GROUP BY r.pr_id, r.moment
"""

NO_CORRECTIONS_SQL = (
    "SELECT NULL::BIGINT AS pr_id, NULL::VARCHAR AS moment, NULL::BIGINT AS earlier_corrected_prs WHERE false"
)

BUILD_SQL = f"""
CREATE OR REPLACE TABLE {TABLE_NAME}_all AS
WITH prs AS (
    SELECT
        id AS pr_id, repo_id, "user" AS author, created_at,
        rank() OVER (PARTITION BY repo_id ORDER BY created_at) - 1 AS repo_earlier_prs,
        rank() OVER (PARTITION BY repo_id, "user" ORDER BY created_at) - 1 AS author_earlier_prs_in_repo
    FROM pull_request
),
rows AS (
    SELECT m.pr_id, '{TASK}' AS moment, m.task_moment AS moment_time, p.repo_id, p.created_at
    FROM moments m JOIN prs p USING (pr_id)
    UNION ALL
    SELECT m.pr_id, '{FIRST_CODE}', m.first_code_moment, p.repo_id, p.created_at
    FROM moments m JOIN prs p USING (pr_id)
    WHERE m.moment_rule IS NOT NULL
),
links AS (
    SELECT DISTINCT pr_id, issue_id FROM related_issue
),
issues AS (
    SELECT
        r.pr_id, r.moment,
        count(*) AS linked_issues,
        sum(length(coalesce(i.title, ''))) AS linked_issue_title_length,
        sum(length(coalesce(i.body, ''))) AS linked_issue_body_length
    FROM rows r
    JOIN links l ON l.pr_id = r.pr_id
    JOIN issue i ON i.id = l.issue_id AND i.created_at < r.moment_time
    GROUP BY r.pr_id, r.moment
),
users AS (
    SELECT login, min(created_at) AS account_created_at, max(followers) AS followers
    FROM all_user
    GROUP BY login
),
corrected AS ({{corrections_sql}}),
present AS (
    SELECT k.pr_id, k.sha
    FROM moments m JOIN commits k ON k.pr_id = m.pr_id AND k.position <= m.code_position
    WHERE m.moment_rule IS NOT NULL
),
commit_sizes AS (
    SELECT
        c.pr_id, c.sha,
        any_value(d.commit_stats_additions) AS additions,
        any_value(d.commit_stats_deletions) AS deletions,
        count(d.sha) > 0 AS has_details
    FROM present c
    LEFT JOIN pr_commit_details d ON d.pr_id = c.pr_id AND d.sha = c.sha
    GROUP BY c.pr_id, c.sha
),
sizes AS (
    SELECT
        pr_id,
        count(*) AS commits,
        CAST(sum(additions) AS BIGINT) AS additions,
        CAST(sum(deletions) AS BIGINT) AS deletions,
        bool_and(has_details) AS size_complete
    FROM commit_sizes
    GROUP BY pr_id
),
files AS (
    SELECT DISTINCT c.pr_id, d.filename
    FROM present c
    JOIN pr_commit_details d ON d.pr_id = c.pr_id AND d.sha = c.sha
    WHERE d.filename IS NOT NULL
),
file_counts AS (
    SELECT
        pr_id,
        count(*) AS files,
        count(*) FILTER (WHERE regexp_matches(filename, '{TEST_FILE_PATTERN}')) AS test_files,
        count(DISTINCT lower(regexp_extract(filename, '{EXTENSION_PATTERN}', 1))) AS file_types,
        count(DISTINCT CASE WHEN contains(filename, '/') THEN split_part(filename, '/', 1) ELSE '' END)
            AS directories
    FROM files
    GROUP BY pr_id
)
SELECT
    r.pr_id,
    r.moment,
    r.moment_time,
    p.agent,
    length(coalesce(p.title, '')) AS title_length,
    length(coalesce(p.body, '')) AS body_length,
    regexp_matches(coalesce(p.body, ''), '{CHECKLIST_PATTERN}') AS has_checklist,
    contains(coalesce(p.body, ''), '{CODE_BLOCK_MARK}') AS has_code_block,
    regexp_matches(coalesce(p.title, '') || ' ' || coalesce(p.body, ''), '{TESTS_PATTERN}') AS mentions_tests,
    coalesce(i.linked_issues, 0) AS linked_issues,
    coalesce(i.linked_issue_title_length, 0) AS linked_issue_title_length,
    coalesce(i.linked_issue_body_length, 0) AS linked_issue_body_length,
    CASE WHEN u.account_created_at < r.moment_time
        THEN date_diff('day', u.account_created_at, r.moment_time) END AS author_account_age_days,
    u.followers AS author_followers,
    h.author_earlier_prs_in_repo,
    h.repo_earlier_prs,
    {{corrected_prs}} AS earlier_corrected_prs,
    CASE WHEN h.repo_earlier_prs > 0 THEN {{corrected_prs}} / h.repo_earlier_prs END
        AS earlier_correction_rate,
    s.commits,
    s.additions,
    s.deletions,
    s.size_complete,
    CASE WHEN r.moment = '{FIRST_CODE}' THEN coalesce(f.files, 0) END AS files,
    CASE WHEN r.moment = '{FIRST_CODE}' THEN coalesce(f.test_files, 0) END AS test_files,
    CASE WHEN r.moment = '{FIRST_CODE}' THEN coalesce(f.file_types, 0) END AS file_types,
    CASE WHEN r.moment = '{FIRST_CODE}' THEN coalesce(f.directories, 0) END AS directories
FROM rows r
JOIN pull_request p ON p.id = r.pr_id
JOIN prs h ON h.pr_id = r.pr_id
LEFT JOIN issues i ON i.pr_id = r.pr_id AND i.moment = r.moment
LEFT JOIN users u ON u.login = p."user"
LEFT JOIN corrected c ON c.pr_id = r.pr_id AND c.moment = r.moment
LEFT JOIN sizes s ON s.pr_id = r.pr_id AND r.moment = '{FIRST_CODE}'
LEFT JOIN file_counts f ON f.pr_id = r.pr_id AND r.moment = '{FIRST_CODE}'
ORDER BY r.pr_id, r.moment DESC
"""


def build(con: duckdb.DuckDBPyConnection, corrections: str | None = None) -> dict:
    """Create `pr_features_all` in `con` (needs `moments`, `commits` and the `TABLES` views) and count it.

    `corrections` names a table or view `(pr_id, created_at)` of corrections (from `core.corpus`); with it,
    `earlier_corrected_prs` counts the repository's earlier PRs with a correction before the moment, and
    `earlier_correction_rate` divides it by `repo_earlier_prs` (0 when none was corrected; NULL with no
    earlier PR). Without it both are NULL. Earlier PRs include force-pushed ones, so the corrections should
    cover all of `pull_request`, not only the base table.
    """
    corrections_sql = CORRECTIONS_SQL.format(corrections=corrections) if corrections else NO_CORRECTIONS_SQL
    corrected_prs = "coalesce(c.earlier_corrected_prs, 0)" if corrections else "c.earlier_corrected_prs"
    con.execute(
        BUILD_SQL.replace("{corrections_sql}", corrections_sql).replace("{corrected_prs}", corrected_prs)
    )
    return counts(con)


def counts(con: duckdb.DuckDBPyConnection) -> dict:
    """Rows per moment, and how many rows have each feature family missing."""
    rows = con.execute(
        f"""
        SELECT
            moment, count(*),
            count(*) FILTER (WHERE linked_issues > 0),
            count(*) FILTER (WHERE author_account_age_days IS NULL),
            count(*) FILTER (WHERE size_complete IS false)
        FROM {TABLE_NAME}_all GROUP BY 1 ORDER BY 1 DESC
        """
    ).fetchall()
    return {
        moment: {
            "rows": total,
            "with_linked_issue": linked,
            "author_age_unknown": unknown_author,
            "size_incomplete": incomplete,
        }
        for moment, total, linked, unknown_author, incomplete in rows
    }


def write(con: duckdb.DuckDBPyConnection, summary: dict, table: Path, steps_file: Path) -> None:
    """Save `pr_features_all` as parquet and its counts as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {TABLE_NAME}_all TO '{target}' (FORMAT parquet)")
    steps_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def register(con: duckdb.DuckDBPyConnection, table: Path) -> None:
    """Add the view `pr_features` over the saved table."""
    source = table.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}')")


def main() -> None:
    """Build the shared PR features at both moments and save them under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    for needed, step in ((paths.commits, "core.commits"), (paths.moments, "core.moments")):
        if not needed.is_file():
            raise FileNotFoundError(f"{needed} is missing. Run `uv run python -m {step}` first.")
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    base_table.register(con, paths.base_table)
    commits.register(con, paths.commits)
    moments.register(con, paths.moments)
    summary = build(con)
    write(con, summary, paths.pr_features, paths.pr_features_steps)
    logger.info("%s", json.dumps(summary, indent=2))
    logger.info("Saved %s and %s", paths.pr_features, paths.pr_features_steps)


if __name__ == "__main__":
    main()
