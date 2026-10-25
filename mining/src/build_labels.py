"""Turn the mined tables into data/labels/post_merge.parquet (one row per merged agent PR that landed).

bug_6m = 1 when a bug fix within 183 days of the merge blames lines back to the PR's landed commit, counting only the
links that pass every precision rule below. bug_6m_v44 keeps the v4.4 rules only, for comparison.

v4.5 precision rules (no re-mining needed; hand check: 58 correct / 100 wrong links under v4.3-v4.4):
  MERGE_FIX        the fix is a merge commit: its diff is a whole branch
  LARGE_FIX        the fix changes > MAX_FIX_FILES files or > MAX_FIX_CHURN lines (hand check: 0 correct of 17 with > 20 files)
  MANIFEST_PATH    the linked file is a dependency/build manifest (version bumps get blamed, e.g. Cargo.toml)
  FEATURE_SUBJECT  the subject starts like a feature ("Add ...", "Implement ...", "New ..."): "fix" is a side note
  NON_BUG_SUBJECT  fix_message fixes of tests, lint, lockfiles, logs, unused code, type/build errors
  WEAK_BUG_LABEL   bug_issue fixes whose issue only carries labels like "not a bug", "debug", "invalid"
  TRIVIAL_LINES    every blamed line is an import, a version string or closing punctuation (needs szz_evidence)
  ONE_LINE_OF_MANY one blamed line out of >= MIN_DELETED_FOR_ONE_LINE deleted lines: incidental, not the bug (needs szz_evidence)
Every agent link is written to data/labels/link_audit.parquet with dropped_by = the first rule that drops it.
Repos that locate fewer than MIN_MATCH_RATE of their merged agent PRs get no labels (unlocated PRs would be silent
negatives); they are listed in data/labels/repo_gate.csv.
"""
import glob
import json
import os
import re

import duckdb
import pyarrow.parquet as pq

from mine_repo import NON_CODE
from pathlib import Path

# data/, logs/ and results/ are relative to the PROJECT ROOT, not the caller's
# cwd: these scripts live in src/ but their paths do not. Without this, running
# them from inside src/ would silently create a second, empty src/data/ tree.
os.chdir(Path(__file__).resolve().parents[1])

WINDOW_DAYS = 183
MAX_PRS_PER_FIX = 5
MAX_FIX_FILES = 20
MAX_FIX_CHURN = 1000
MIN_DELETED_FOR_ONE_LINE = 10
MIN_MATCH_RATE = 0.70  # repos locating fewer of their merged agent PRs in history get no labels (CLAUDE.md, target 1)

OLD_SUBJECT = re.compile(r"\b(upgrade\w*|npm audit|audit advisor\w*|baselines?|docblocks?|docstrings?|jsdoc)\b", re.I)
MANIFEST = re.compile(r"(^|/)(package\.json|cargo\.toml|go\.mod|requirements[^/]*\.txt|setup\.(py|cfg)|pipfile|gemfile"
                      r"|[^/]*\.gemspec|composer\.json|pom\.xml|build\.gradle(\.kts)?|[^/]*\.(csproj|fsproj|vbproj|sln|props)"
                      r"|directory\.packages\.props|pubspec\.yaml|mix\.exs|project\.toml|manifest\.toml|deno\.jsonc?"
                      r"|[^/]*\.nuspec|version(\.\w+)?|\.?nvmrc|\.tool-versions)$", re.I)
FEATURE_SUBJECT = re.compile(r"^\W*(add(s|ed|ing)?|implement\w*|introduc\w*|support|creat\w*|initial|new|reorgani[sz]\w*|rework\w*)\b",
                             re.I)
NON_BUG_SUBJECT = re.compile(r"\b(tests?|unit tests?|e2e|lint\w*|phpcs|stylecop|log (messages?|lines?|output)"
                             r"|unused|dead code|lock ?files?|pnpm(-lock)?|yarn|examples?|readme|type ?errors?"
                             r"|ts errors?|typescript errors?|build (errors?|failures?)|compil\w* (errors?|warnings?)"
                             r"|type imports?|imports? order)\b", re.I)
NOT_BUG_LABEL = re.compile(r"not[\s_-]*a[\s_-]*bug|debug|bounty|invalid|won'?t[\s_-]*fix|duplicate", re.I)
BUG_LABEL = re.compile(r"bug|regression|defect", re.I)
TRIVIAL_LINE = re.compile(
    r"^\s*(?:"
    r"[\]\[(){};,]+|end|fi|done|else:?|\}\s*else\s*\{"                                       # block ends
    r"|(?:import|from\s+\S+\s+import|using|use|include|#include|package|extern\s+crate|@import|export\s+\*\s+from)\b.*"
    r"|(?:const|let|var)\s+[\w{}\s,]+=\s*require\(.*"                                        # imports
    r"|\"?[\w.-]*version\"?\s*[:=].*"                                                         # version = ..., "version": ...
    r"|\"[@\w./-]+\"\s*:\s*\"[~^<>=]*v?\d+(?:\.\d+)*[\w.+-]*\",?"                            # "pkg": "^1.2.3"
    r")\s*$", re.I)


def mined(table):
    # skips files without columns (before v4.5, a repo with bug labels but no bug issues wrote an empty issues file)
    files = [f for f in sorted(glob.glob(f"data/mined/{table}/*.parquet")) if pq.read_schema(f).names]
    return f"read_parquet({files!r}, union_by_name=true)"


def columns(table):
    if not os.path.isdir(f"data/mined/{table}"):
        return set()
    return set(duckdb.sql(f"SELECT * FROM {mined(table)} LIMIT 0").columns)


def matches(series, rx):
    return series.map(lambda v: isinstance(v, str) and bool(rx.search(v))).astype(bool)


def weak_bug_label(labels):
    """True when none of the issue's labels is a bug label once 'not a bug'-style labels are set aside."""
    names = [l.strip() for l in labels.split(",") if l.strip()] if isinstance(labels, str) else []
    return bool(names) and not any(BUG_LABEL.search(l) and not NOT_BUG_LABEL.search(l) for l in names)


def all_trivial(lines_json):
    if not isinstance(lines_json, str):
        return False
    texts = [l.get("text", "") for l in json.loads(lines_json)]
    return bool(texts) and all(TRIVIAL_LINE.match(t) for t in texts)


os.makedirs("data/labels", exist_ok=True)
fix_cols, ev_cols = columns("bug_fixes"), columns("szz_evidence")
has_evidence = {"n_blamed", "n_deleted", "lines_json"} <= ev_cols  # v4.4+; older data skips the evidence rules
links = duckdb.sql(f"""
    WITH s AS (SELECT DISTINCT repo_id, fix_sha, inducing_sha, path, inducing_pr_id FROM {mined('szz_links')}
               WHERE inducing_pr_id IS NOT NULL),
    fx AS (SELECT DISTINCT repo_id, fix_sha FROM s),
    size AS (SELECT c.repo_id, c.sha AS fix_sha, COUNT(*) AS fix_files,
                    SUM(COALESCE(c.added, 0) + COALESCE(c.deleted, 0)) AS fix_churn
             FROM {mined('commit_files')} c JOIN fx ON c.repo_id = fx.repo_id AND c.sha = fx.fix_sha GROUP BY ALL),
    mg AS (SELECT c.repo_id, c.sha AS fix_sha, c.is_merge
           FROM {mined('commits')} c JOIN fx ON c.repo_id = fx.repo_id AND c.sha = fx.fix_sha),
    tangled AS (SELECT repo_id, fix_sha FROM s GROUP BY ALL HAVING COUNT(DISTINCT inducing_pr_id) > {MAX_PRS_PER_FIX}),
    iss AS (SELECT repo_id, CAST(issue_number AS BIGINT) AS issue_number, any_value(labels) AS labels
            FROM {mined('issues')} GROUP BY ALL)
    SELECT s.inducing_pr_id AS pr_id, s.repo_id, s.path, s.fix_sha, s.inducing_sha, f.subject,
           CAST(f.fixed_at AS TIMESTAMPTZ) AS fixed_at, f.evidence,
           {"f.filtered_by" if "filtered_by" in fix_cols else "CAST(NULL AS VARCHAR) AS filtered_by"},
           iss.labels AS issue_labels, size.fix_files, size.fix_churn, COALESCE(mg.is_merge, FALSE) AS fix_is_merge,
           t.fix_sha IS NOT NULL AS tangled,
           {"e.n_blamed, e.n_deleted" if has_evidence else "NULL::INT AS n_blamed, NULL::INT AS n_deleted"}
    FROM s JOIN {mined('bug_fixes')} f USING (repo_id, fix_sha)
    LEFT JOIN size USING (repo_id, fix_sha) LEFT JOIN mg USING (repo_id, fix_sha)
    LEFT JOIN tangled t USING (repo_id, fix_sha)
    LEFT JOIN iss ON iss.repo_id = s.repo_id AND iss.issue_number = CAST(f.issue_number AS BIGINT)
    {f"LEFT JOIN {mined('szz_evidence')} e USING (repo_id, fix_sha, inducing_sha, path)" if has_evidence else ""}
""").df()
trivial = set()  # (repo_id, fix_sha, inducing_sha, path) whose blamed lines are all trivial; lines_json is streamed (big)
if has_evidence:
    rel = duckdb.sql(f"SELECT repo_id, fix_sha, inducing_sha, path, lines_json FROM {mined('szz_evidence')}")
    reader = rel.to_arrow_reader(50_000) if hasattr(rel, "to_arrow_reader") else rel.fetch_record_batch(50_000)  # duckdb 2 / 1.x
    for batch in reader:
        b = batch.to_pydict()
        trivial |= {k for k, lj in zip(zip(b["repo_id"], b["fix_sha"], b["inducing_sha"], b["path"]), b["lines_json"])
                    if all_trivial(lj)}
links["trivial"] = [k in trivial for k in zip(links.repo_id, links.fix_sha, links.inducing_sha, links.path)]

path = links.path.str.replace("\\", "/", regex=False)
fix_msg = links.evidence == "fix_message"
OLD_RULES = [  # v4.4: these define bug_6m_v44
    ("FILTERED_MESSAGE", links.filtered_by.notna()),
    ("TANGLED", links.tangled),
    ("NON_CODE_PATH", matches(path, NON_CODE)),
    ("OLD_SUBJECT", fix_msg & matches(links.subject, OLD_SUBJECT)),
]
NEW_RULES = [
    ("MERGE_FIX", links.fix_is_merge.astype(bool)),
    ("LARGE_FIX", (links.fix_files > MAX_FIX_FILES) | (links.fix_churn > MAX_FIX_CHURN)),
    ("MANIFEST_PATH", matches(path, MANIFEST)),
    ("FEATURE_SUBJECT", matches(links.subject, FEATURE_SUBJECT)),
    ("NON_BUG_SUBJECT", fix_msg & matches(links.subject, NON_BUG_SUBJECT)),
    ("WEAK_BUG_LABEL", (links.evidence == "bug_issue") & links.issue_labels.map(weak_bug_label)),
    ("TRIVIAL_LINES", links.trivial),
    ("ONE_LINE_OF_MANY", (links.n_blamed == 1) & (links.n_deleted >= MIN_DELETED_FOR_ONE_LINE)),
]
links["dropped_by"] = None
links["dropped_by_v44"] = None
for name, hit in reversed(OLD_RULES + NEW_RULES):  # reversed: the first matching rule wins
    links.loc[hit.fillna(False).astype(bool), "dropped_by"] = name
for name, hit in reversed(OLD_RULES):
    links.loc[hit.fillna(False).astype(bool), "dropped_by_v44"] = name

audit = links
duckdb.sql("COPY audit TO 'data/labels/link_audit.parquet' (FORMAT parquet)")  # every agent link + why it was dropped
hits = audit[audit.dropped_by.isna()]
duckdb.sql("COPY (SELECT pr_id, repo_id, path, fix_sha, subject, fixed_at, evidence FROM hits) "
           "TO 'data/labels/label_links.parquet' (FORMAT parquet)")  # the links that count, for the hand check
in_window = f"h.fixed_at > CAST(l.merged_at AS TIMESTAMPTZ) AND h.fixed_at <= CAST(l.merged_at AS TIMESTAMPTZ) + INTERVAL {WINDOW_DAYS} DAY"
duckdb.sql(f"""
COPY (SELECT repo_id, COUNT(*) AS merged_prs, COUNT(landed_sha) AS landed, COUNT(landed_sha) / COUNT(*) AS match_rate,
             COUNT(landed_sha) / COUNT(*) >= {MIN_MATCH_RATE} AS labelled
      FROM {mined('pr_landing')} GROUP BY repo_id ORDER BY match_rate)
TO 'data/labels/repo_gate.csv' (HEADER)
""")
duckdb.sql(f"""
COPY (
  WITH l AS (SELECT * FROM {mined('pr_landing')} WHERE landed_sha IS NOT NULL
             AND repo_id IN (SELECT repo_id FROM 'data/labels/repo_gate.csv' WHERE labelled))
  SELECT l.pr_id, l.repo_id, l.agent, l.merged_at, l.landed_sha, l.match_method,
         COALESCE(MAX(CASE WHEN {in_window} AND h.dropped_by IS NULL THEN 1 END), 0) AS bug_6m,
         MIN(CASE WHEN {in_window} AND h.dropped_by IS NULL THEN date_diff('day', CAST(l.merged_at AS TIMESTAMPTZ), h.fixed_at) END)
           AS days_to_first_fix,
         COALESCE(MAX(CASE WHEN {in_window} AND h.dropped_by IS NULL AND h.evidence = 'bug_issue' THEN 1 END), 0) AS bug_6m_strict,
         COUNT(DISTINCT CASE WHEN {in_window} AND h.dropped_by IS NULL THEN h.fix_sha END) AS n_bug_fixes,
         COALESCE(MAX(CASE WHEN {in_window} AND h.dropped_by_v44 IS NULL THEN 1 END), 0) AS bug_6m_v44,
         EXISTS (SELECT 1 FROM {mined('reverts')} r
                 WHERE r.repo_id = l.repo_id AND starts_with(l.landed_sha, r.reverted_sha)) AS reverted
  FROM l LEFT JOIN audit h ON h.pr_id = l.pr_id
  GROUP BY ALL
) TO 'data/labels/post_merge.parquet' (FORMAT parquet)
""")
print(duckdb.sql(f"""SELECT COUNT(*) FILTER (labelled) AS repos_labelled, COUNT(*) FILTER (NOT labelled) AS repos_below_gate,
                     SUM(merged_prs) FILTER (NOT labelled) AS prs_dropped FROM 'data/labels/repo_gate.csv'"""))
if not has_evidence:
    print("szz_evidence missing (data mined before v4.4): TRIVIAL_LINES and ONE_LINE_OF_MANY were skipped")
print(duckdb.sql("""SELECT COALESCE(dropped_by, '(kept)') AS rule, COUNT(*) AS links, COUNT(DISTINCT fix_sha) AS fixes
                    FROM audit GROUP BY ALL ORDER BY links DESC"""))
print(duckdb.sql("""SELECT agent, COUNT(*) AS prs, SUM(bug_6m) AS bug_inducing, SUM(bug_6m_v44) AS bug_v44,
                    SUM(bug_6m_strict) AS bug_strict, ROUND(100.0 * SUM(bug_6m) / COUNT(*), 1) AS pct,
                    SUM(reverted::INT) AS reverted
                    FROM 'data/labels/post_merge.parquet' GROUP BY ALL ORDER BY prs DESC"""))
