"""The two prediction moments of every base-table PR, computed once so no model picks its own.

- **Task moment:** the PR's `created_at`. Only the task is known.
- **First-code moment:** when the PR first has code and is ready for review (definition: the `models`
  skill). A commit "has code" when its `commit_stats` additions plus deletions are above 0; commits are in
  `core.commits` order, and a commit's `time_before` is the first dated timeline event after it. Rules, in
  order:
  - `ready_for_review`: the PR opened as a draft (a `ready_for_review` event with no `convert_to_draft`
    before it) and a commit with code lies before that event: its time;
  - `code_after_ready_for_review`: a draft marked ready before any code: the `time_before` of the first
    commit with code;
  - `created_at`: the first commit has code, or the first commit with code lies before a dated event at or
    before `created_at`;
  - `code_after_open`: the code arrives after open (Copilot "Initial plan" PRs): the `time_before` of the
    first commit with code.
  The moment is exclusive: features use only what happened strictly before it, so the dated event that
  bounds the code commit is left out. PRs with no commit with code (`no_code`) or with no dated event after
  that commit (`no_upper_bound`) have no first-code moment; they are counted.

`code_position` is the last commit (by position) present at the first-code moment: every commit placed
before a dated event at or before the moment, and at least the first commit with code.
`uv run python -m core.moments` after `core.base_table` and `core.commits`. Counts are in `core/README.md`.
"""

import json
import logging
from pathlib import Path

import duckdb

from core import aidev, base_table, commits
from core.config import interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pr_timeline", "pr_commit_details")
"""The `core.aidev` views `build()` reads, besides `base_prs` and `commits`."""
TABLE_NAME = "moments"

READY_FOR_REVIEW = "ready_for_review"
CODE_AFTER_READY_FOR_REVIEW = "code_after_ready_for_review"
CREATED_AT = "created_at"
CODE_AFTER_OPEN = "code_after_open"
MOMENT_RULES = {
    READY_FOR_REVIEW: "opened as a draft, code before it was marked ready: the ready_for_review time",
    CODE_AFTER_READY_FOR_REVIEW: "opened as a draft and marked ready before any code: when the code arrives",
    CREATED_AT: "code present at open: created_at",
    CODE_AFTER_OPEN: "code pushed after open: just before the dated event after the first commit with code",
}
NO_CODE = "no_code"
NO_UPPER_BOUND = "no_upper_bound"
EXCLUSIONS = {
    NO_CODE: "no commit with changed lines in pr_commit_details",
    NO_UPPER_BOUND: "no dated timeline event after the first commit with code, so its time is unknown",
}
RENAMED_EVENT = "renamed"

BUILD_SQL = f"""
CREATE OR REPLACE TABLE {TABLE_NAME}_all AS
WITH code AS (
    SELECT pr_id, sha
    FROM pr_commit_details
    WHERE pr_id IN (SELECT pr_id FROM base_prs)
    GROUP BY pr_id, sha
    HAVING coalesce(any_value(commit_stats_additions), 0) + coalesce(any_value(commit_stats_deletions), 0) > 0
),
draft_events AS (
    SELECT
        pr_id, event, created_at,
        coalesce(bool_or(event = 'convert_to_draft') OVER (
            PARTITION BY pr_id ORDER BY file_row_number ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ), false) AS converted_before
    FROM pr_timeline
    WHERE pr_id IN (SELECT pr_id FROM base_prs) AND event IN ('ready_for_review', 'convert_to_draft')
),
ready AS (
    SELECT pr_id, min(created_at) AS ready_at
    FROM draft_events
    WHERE event = 'ready_for_review' AND NOT converted_before
    GROUP BY pr_id
),
first_code AS (
    SELECT k.pr_id, min(k.position) AS code_position
    FROM commits k JOIN code c USING (pr_id, sha)
    GROUP BY k.pr_id
),
code_before_ready AS (
    SELECT DISTINCT k.pr_id
    FROM commits k
    JOIN code c USING (pr_id, sha)
    JOIN ready r USING (pr_id)
    WHERE k.time_before <= r.ready_at
),
ruled AS (
    SELECT
        b.pr_id,
        b.agent,
        b.created_at AS task_moment,
        f.code_position AS first_code_position,
        k.time_before AS code_bound,
        CASE
            WHEN f.pr_id IS NULL THEN NULL
            WHEN cr.pr_id IS NOT NULL THEN '{READY_FOR_REVIEW}'
            WHEN r.pr_id IS NOT NULL AND k.time_before IS NOT NULL THEN '{CODE_AFTER_READY_FOR_REVIEW}'
            WHEN r.pr_id IS NOT NULL THEN NULL
            WHEN f.code_position = 1 OR k.time_before <= b.created_at THEN '{CREATED_AT}'
            WHEN k.time_before IS NOT NULL THEN '{CODE_AFTER_OPEN}'
        END AS moment_rule,
        CASE
            WHEN f.pr_id IS NULL THEN '{NO_CODE}'
            WHEN cr.pr_id IS NULL AND k.time_before IS NULL AND (r.pr_id IS NOT NULL OR f.code_position > 1)
                THEN '{NO_UPPER_BOUND}'
        END AS exclusion,
        r.ready_at
    FROM base_prs b
    LEFT JOIN first_code f USING (pr_id)
    LEFT JOIN commits k ON k.pr_id = b.pr_id AND k.position = f.code_position
    LEFT JOIN ready r ON r.pr_id = b.pr_id
    LEFT JOIN code_before_ready cr ON cr.pr_id = b.pr_id
),
timed AS (
    SELECT
        *,
        CASE moment_rule
            WHEN '{READY_FOR_REVIEW}' THEN ready_at
            WHEN '{CREATED_AT}' THEN task_moment
            ELSE code_bound
        END AS first_code_moment
    FROM ruled
)
SELECT
    t.pr_id,
    t.agent,
    t.task_moment,
    t.first_code_moment,
    t.moment_rule,
    t.exclusion,
    CASE WHEN t.moment_rule IS NOT NULL THEN greatest(
        t.first_code_position,
        coalesce((
            SELECT max(k.position) FROM commits k
            WHERE k.pr_id = t.pr_id AND k.time_before <= t.first_code_moment
        ), 0)
    ) END AS code_position
FROM timed t
ORDER BY t.pr_id
"""


def build(con: duckdb.DuckDBPyConnection) -> dict:
    """Create `moments_all` in `con` (needs `base_prs`, `commits` and the `TABLES` views) and count it."""
    con.execute(BUILD_SQL)
    return counts(con)


def counts(con: duckdb.DuckDBPyConnection) -> dict:
    """PRs per moment rule and per exclusion, overall and per agent, and how many PRs were renamed."""
    rows = con.execute(
        f"""
        SELECT agent, coalesce(moment_rule, exclusion) AS outcome, count(*)
        FROM {TABLE_NAME}_all GROUP BY ALL ORDER BY ALL
        """
    ).fetchall()
    by_agent: dict[str, dict[str, int]] = {}
    for agent, outcome, prs in rows:
        by_agent.setdefault(agent, {})[outcome] = prs
    outcomes = {**MOMENT_RULES, **EXCLUSIONS}
    total = {name: sum(agent.get(name, 0) for agent in by_agent.values()) for name in outcomes}
    renamed = con.execute(
        f"""
        SELECT count(DISTINCT pr_id) FROM pr_timeline
        WHERE event = '{RENAMED_EVENT}' AND pr_id IN (SELECT pr_id FROM {TABLE_NAME}_all)
        """
    ).fetchone()
    return {
        "prs": sum(total.values()),
        "with_first_code_moment": sum(total[name] for name in MOMENT_RULES),
        "moment_moved_from_created_at": sum(total[name] for name in MOMENT_RULES if name != CREATED_AT),
        "renamed_after_open": renamed[0] if renamed else 0,
        "by_outcome": {name: {"prs": total[name], "why": why} for name, why in outcomes.items()},
        "by_agent": by_agent,
    }


def write(con: duckdb.DuckDBPyConnection, summary: dict, table: Path, steps_file: Path) -> None:
    """Save `moments_all` as parquet and its counts as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {TABLE_NAME}_all TO '{target}' (FORMAT parquet)")
    steps_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def register(con: duckdb.DuckDBPyConnection, table: Path) -> None:
    """Add the view `moments` over the saved table."""
    source = table.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}')")


def main() -> None:
    """Compute both moments for the base table and save them under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    for needed, step in ((paths.base_table, "core.base_table"), (paths.commits, "core.commits")):
        if not needed.is_file():
            raise FileNotFoundError(f"{needed} is missing. Run `uv run python -m {step}` first.")
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    base_table.register(con, paths.base_table)
    commits.register(con, paths.commits)
    summary = build(con)
    write(con, summary, paths.moments, paths.moments_steps)
    logger.info("%s", json.dumps(summary, indent=2))
    logger.info("Saved %s and %s", paths.moments, paths.moments_steps)


if __name__ == "__main__":
    main()
