"""Which Claude model wrote each Claude Code PR, read once from commit trailers so no part parses its own.

`pull_request.agent` says Claude Code, not the model. The model is named in `Co-Authored-By:` trailers of
`pr_commits.message` (`Co-Authored-By: Claude Opus 4.6 <noreply@anthropic.com>` and many other spellings).
Each trailer line that mentions Claude or Anthropic becomes a **variant** (the text after the colon,
lowercased, runs of whitespace collapsed), and `normalise()` maps a variant to a model name:
- a family and version in either order (`opus-4.6`, `sonnet-4`, `fable-5`; "1M context" and other notes are
  dropped);
- `unspecified`: a Claude trailer that names no model (`Claude <noreply@anthropic.com>`);
- `non_claude`: Claude Code running another vendor's model (`Claude (glm-4.7)`);
- not a Claude trailer (None): a person or tool sharing the word (`claudette`, `<x@claude-flow.ai>`),
  or a person at Anthropic with their own address.

One row per Claude Code base-table PR, in two views:
- all commits (`claude_model`, `n_commits_with_trailer`, `mixed`), for descriptive scorecards;
- commits present at the first-code moment (`core.moments`, the same columns with `_at_first_code`), for
  use as a feature; NULL for PRs with no first-code moment.
`claude_model` is the named model on most commits (a tie goes to the later commit), `unspecified` when the
trailers name none, NULL with no Claude trailer. `mixed` flags more than one named model; such PRs are kept.
`uv run python -m core.claude_model` after `core.moments`. Every variant with its count (people's names and
private addresses masked by `public_variant()`): `core/README.md`.
"""

import json
import logging
import re
from pathlib import Path

import duckdb

from core import aidev, base_table, commits, moments
from core.config import interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pr_commits",)
"""The `core.aidev` views `build()` reads, besides `base_prs`, `commits` and `moments`."""
TABLE_NAME = "claude_model"
AGENT = "Claude_Code"

UNSPECIFIED = "unspecified"
NON_CLAUDE = "non_claude"

TRAILER_PATTERN = r"(?im)^[ \t]*co-authored-by:[^\n]*(claude|anthropic)[^\n]*$"
"""A co-author trailer line that mentions Claude or Anthropic."""
TRAILER_PREFIX_PATTERN = r"^\s*co-authored-by:"
"""The trailer key, matched on the lowercased line."""

CLAUDE_WORD = re.compile(r"(?<![a-z])claude(?![a-z])")
"""Claude as a word in the trailer's name part (not `claudette`)."""
CLAUDE_ADDRESS = re.compile(r"no-?reply@?anthropic")
"""Claude's own no-reply address (people at Anthropic use their own address and are not Claude)."""
FAMILY_FIRST = re.compile(r"(opus|sonnet|haiku|fable)[^a-z0-9]{0,3}(\d)(?!\d)(?:[.-](\d)(?!\d))?")
"""`opus 4.6`, `claude-opus-4-5-20251101`, `sonnet-4-20250514` (major and minor are single digits)."""
VERSION_FIRST = re.compile(r"(?<![\d.])(\d)(?:\.(\d))?(?!\d)[^a-z0-9]{0,3}(opus|sonnet|haiku|fable)")
"""`claude-4.6-opus`, `claude 4.6 (opus)`."""
OTHER_VENDOR = re.compile(r"(?<![a-z])(glm|kimi|minimax|mimo|gpt|qwen|deepseek|gemini|grok|codex)")
"""Another vendor's model, named where no Claude model is."""


def normalise(variant: str) -> str | None:
    """The model name of one trailer variant, `unspecified`, `non_claude`, or None if it is not Claude's."""
    name = variant.split("<", 1)[0]
    if not CLAUDE_WORD.search(name) and not CLAUDE_ADDRESS.search(variant):
        return None
    family_first = FAMILY_FIRST.search(variant)
    if family_first:
        family, major, minor = family_first.groups()
        return _model(family, major, minor)
    version_first = VERSION_FIRST.search(variant)
    if version_first:
        major, minor, family = version_first.groups()
        return _model(family, major, minor)
    if OTHER_VENDOR.search(variant):
        return NON_CLAUDE
    return UNSPECIFIED


KEPT_WORDS = re.compile(
    r"^(claude([^a-z]\S*)?|anthropic\S*|code|cc|ai|assistant|agent|autonomous|bot|worker|latest|model|via|with|running|"
    r"under|context|extended|thinking|opus|sonnet|haiku|fable|glm\S*|kimi\S*|minimax\S*|mimo\S*|gpt\S*|"
    r"gemini\S*|codex|cursor|aider|mastra|kiro|openhands\S*|[\d.v:-]+|1m|&|/|\|)$"
)
"""Words of a variant that name no person: Claude, models, tools, versions and plain words."""
KEPT_LOCAL_PARTS = re.compile(r"^(no-?reply|\d*\+?claude(\[bot\])?|claude-code|claude-opus[\w-]*)$")
KEPT_DOMAINS = ("anthropic.com", "users.noreply.github.com", "example.com")
MASK = "…"


def public_variant(variant: str) -> str:
    """The variant with people's names and private addresses masked, for the README.

    A word is kept when it names Claude, a model, a tool, a version or a plain word; an address keeps its
    local part only when it is a no-reply or Claude address, and its domain only when it is a service's.
    """
    words = []
    for word in variant.split(" "):
        if "@" in word:
            words.append(_public_address(word))
        else:
            core = word.strip("()[],.\"'`<>…·␊🐾")
            words.append(word if not core or KEPT_WORDS.match(core) else word.replace(core, MASK))
    return re.sub(f"{MASK}( {MASK})+", MASK, " ".join(words))


def _public_address(word: str) -> str:
    """One address word with a private local part or domain masked."""
    match = re.match(r"^(.*?)([\w.+\[\]-]*)@([\w.-]*)(.*)$", word)
    if not match:
        return MASK
    before, local, domain, after = match.groups()
    local = local if KEPT_LOCAL_PARTS.match(local) else MASK
    domain = domain if domain.endswith(KEPT_DOMAINS) else MASK
    return f"{before}{local}@{domain}{after}"


def _model(family: str, major: str, minor: str | None) -> str:
    """`opus-4.6` from its parts."""
    return f"{family}-{major}" + (f".{minor}" if minor else "")


LINES_SQL = f"""
CREATE OR REPLACE TEMP TABLE claude_trailers AS
SELECT
    c.pr_id,
    c.sha,
    trim(regexp_replace(regexp_replace(lower(line), '{TRAILER_PREFIX_PATTERN}', ''),
        '\\s+', ' ', 'g')) AS variant
FROM pr_commits c
JOIN base_prs b ON b.pr_id = c.pr_id AND b.agent = '{AGENT}',
    unnest(regexp_extract_all(c.message, '{TRAILER_PATTERN}')) AS u(line)
"""

VIEW_SQL = f"""
WITH picked AS ({{commits_sql}}),
trailer AS (
    SELECT pr_id, count(DISTINCT sha) AS n_commits FROM picked GROUP BY pr_id
),
named AS (
    SELECT pr_id, claude_model, count(DISTINCT sha) AS n_commits, max(position) AS last_position
    FROM picked WHERE claude_model <> '{UNSPECIFIED}'
    GROUP BY pr_id, claude_model
),
ranked AS (
    SELECT
        pr_id, claude_model,
        count(*) OVER (PARTITION BY pr_id) AS models,
        row_number() OVER (
            PARTITION BY pr_id ORDER BY n_commits DESC, last_position DESC NULLS LAST, claude_model
        ) AS rank
    FROM named
)
SELECT
    t.pr_id,
    coalesce(r.claude_model, '{UNSPECIFIED}') AS claude_model,
    t.n_commits AS n_commits_with_trailer,
    coalesce(r.models, 0) > 1 AS mixed
FROM trailer t
LEFT JOIN ranked r ON r.pr_id = t.pr_id AND r.rank = 1
"""

ALL_COMMITS_SQL = "SELECT * FROM commit_models"
AT_FIRST_CODE_SQL = """
SELECT k.* FROM commit_models k JOIN moments m USING (pr_id)
WHERE m.moment_rule IS NOT NULL AND k.position <= m.code_position
"""

BUILD_SQL = f"""
CREATE OR REPLACE TABLE {TABLE_NAME}_all AS
WITH everything AS ({VIEW_SQL.replace("{commits_sql}", ALL_COMMITS_SQL)}),
at_first_code AS ({VIEW_SQL.replace("{commits_sql}", AT_FIRST_CODE_SQL)})
SELECT
    b.pr_id,
    e.claude_model,
    coalesce(e.n_commits_with_trailer, 0) AS n_commits_with_trailer,
    coalesce(e.mixed, false) AS mixed,
    CASE WHEN m.moment_rule IS NOT NULL THEN f.claude_model END AS claude_model_at_first_code,
    CASE WHEN m.moment_rule IS NOT NULL THEN coalesce(f.n_commits_with_trailer, 0) END
        AS n_commits_with_trailer_at_first_code,
    CASE WHEN m.moment_rule IS NOT NULL THEN coalesce(f.mixed, false) END AS mixed_at_first_code
FROM base_prs b
LEFT JOIN everything e USING (pr_id)
LEFT JOIN at_first_code f USING (pr_id)
LEFT JOIN moments m USING (pr_id)
WHERE b.agent = '{AGENT}'
ORDER BY b.pr_id
"""


def build(con: duckdb.DuckDBPyConnection) -> dict:
    """Create `claude_model_all` in `con` from `base_prs`, `commits`, `moments`, `pr_commits`; count it."""
    con.execute(LINES_SQL)
    variants = [row[0] for row in con.execute("SELECT DISTINCT variant FROM claude_trailers").fetchall()]
    con.execute("CREATE OR REPLACE TEMP TABLE variant_models (variant VARCHAR, claude_model VARCHAR)")
    if variants:
        con.executemany(
            "INSERT INTO variant_models VALUES (?, ?)",
            [(variant, normalise(variant)) for variant in variants],
        )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE commit_models AS
        SELECT DISTINCT t.pr_id, t.sha, v.claude_model, k.position
        FROM claude_trailers t
        JOIN variant_models v USING (variant)
        LEFT JOIN commits k ON k.pr_id = t.pr_id AND k.sha = t.sha
        WHERE v.claude_model IS NOT NULL
        """
    )
    con.execute(BUILD_SQL)
    return counts(con)


def counts(con: duckdb.DuckDBPyConnection) -> dict:
    """Every variant with its model and counts, PRs per model (both views) and per month, and totals."""
    variants = con.execute(
        """
        SELECT t.variant, v.claude_model, count(DISTINCT (t.pr_id, t.sha)), count(DISTINCT t.pr_id)
        FROM claude_trailers t JOIN variant_models v USING (variant)
        GROUP BY ALL ORDER BY 3 DESC, 1
        """
    ).fetchall()
    by_model = con.execute(
        f"""
        WITH everything AS (
            SELECT claude_model AS model, count(*) AS prs, count(*) FILTER (WHERE mixed) AS mixed
            FROM {TABLE_NAME}_all WHERE claude_model IS NOT NULL GROUP BY 1
        ),
        at_first_code AS (
            SELECT claude_model_at_first_code AS model, count(*) AS prs
            FROM {TABLE_NAME}_all WHERE claude_model_at_first_code IS NOT NULL GROUP BY 1
        )
        SELECT model, coalesce(e.prs, 0), coalesce(e.mixed, 0), coalesce(f.prs, 0)
        FROM everything e FULL JOIN at_first_code f USING (model)
        ORDER BY 2 DESC, 1
        """
    ).fetchall()
    by_month = con.execute(
        f"""
        SELECT strftime(b.created_at, '%Y-%m') AS month, c.claude_model, count(*)
        FROM {TABLE_NAME}_all c JOIN base_prs b USING (pr_id)
        WHERE c.claude_model IS NOT NULL
        GROUP BY ALL ORDER BY ALL
        """
    ).fetchall()
    month_counts: dict[str, dict[str, int]] = {}
    for month, model, prs in by_month:
        month_counts.setdefault(month, {})[model] = prs
    totals = con.execute(
        f"""
        SELECT
            count(*),
            count(*) FILTER (WHERE claude_model IS NOT NULL),
            count(*) FILTER (WHERE claude_model IS NOT NULL AND claude_model <> '{UNSPECIFIED}'),
            count(*) FILTER (WHERE mixed),
            count(*) FILTER (WHERE claude_model_at_first_code IS NOT NULL),
            count(*) FILTER (WHERE mixed_at_first_code),
            count(*) FILTER (WHERE claude_model_at_first_code IS DISTINCT FROM claude_model
                AND n_commits_with_trailer_at_first_code IS NOT NULL)
        FROM {TABLE_NAME}_all
        """
    ).fetchone()
    names = (
        "claude_code_prs",
        "with_claude_trailer",
        "with_named_model",
        "mixed",
        "with_claude_trailer_at_first_code",
        "mixed_at_first_code",
        "model_differs_at_first_code",
    )
    return {
        **dict(zip(names, totals or (0,) * len(names), strict=True)),
        "by_model": {
            model: {"prs": prs, "mixed": mixed, "prs_at_first_code": at_first_code}
            for model, prs, mixed, at_first_code in by_model
        },
        "by_month": month_counts,
        "variants": [
            {"variant": public_variant(variant), "claude_model": model, "commits": n_commits, "prs": prs}
            for variant, model, n_commits, prs in variants
        ],
    }


def write(con: duckdb.DuckDBPyConnection, summary: dict, table: Path, steps_file: Path) -> None:
    """Save `claude_model_all` as parquet and its counts as JSON."""
    table.parent.mkdir(parents=True, exist_ok=True)
    target = table.as_posix().replace("'", "''")
    con.execute(f"COPY {TABLE_NAME}_all TO '{target}' (FORMAT parquet)")
    steps_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def register(con: duckdb.DuckDBPyConnection, table: Path) -> None:
    """Add the view `claude_model` over the saved table."""
    source = table.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE VIEW {TABLE_NAME} AS SELECT * FROM read_parquet('{source}')")


def main() -> None:
    """Find the Claude model of every Claude Code PR and save it under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    needed_steps = (
        (paths.base_table, "core.base_table"),
        (paths.commits, "core.commits"),
        (paths.moments, "core.moments"),
    )
    for needed, step in needed_steps:
        if not needed.is_file():
            raise FileNotFoundError(f"{needed} is missing. Run `uv run python -m {step}` first.")
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    base_table.register(con, paths.base_table)
    commits.register(con, paths.commits)
    moments.register(con, paths.moments)
    summary = build(con)
    write(con, summary, paths.claude_model, paths.claude_model_steps)
    brief = {key: value for key, value in summary.items() if key not in ("variants", "by_month")}
    logger.info("%s", json.dumps(brief, indent=2))
    logger.info("Saved %s and %s", paths.claude_model, paths.claude_model_steps)


if __name__ == "__main__":
    main()
