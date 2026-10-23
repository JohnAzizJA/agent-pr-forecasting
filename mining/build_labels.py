"""Turn the mined tables into data/labels/post_merge.parquet (one row per merged agent PR that landed).

bug_6m = 1 when a bug fix within 183 days of the merge blames lines back to the PR's landed commit.
"""
import os

import duckdb

os.makedirs("data/labels", exist_ok=True)
# v4.4.1 also mines fixes the message rules reject (bug_fixes.filtered_by); they never count toward the raw labels
has_filtered = "filtered_by" in duckdb.sql(
    "SELECT * FROM read_parquet('data/mined/bug_fixes/*.parquet', union_by_name=true) LIMIT 0").columns
duckdb.sql(f"""
CREATE TABLE hits AS
    SELECT s.inducing_pr_id AS pr_id, s.repo_id, s.path, f.fix_sha, f.subject, CAST(f.fixed_at AS TIMESTAMPTZ) AS fixed_at, f.evidence
    FROM read_parquet('data/mined/szz_links/*.parquet', union_by_name=true) s
    JOIN read_parquet('data/mined/bug_fixes/*.parquet', union_by_name=true) f USING (repo_id, fix_sha)
    WHERE s.inducing_pr_id IS NOT NULL
      AND {"f.filtered_by IS NULL" if has_filtered else "TRUE"}
      AND s.fix_sha NOT IN (  -- tangled fixes that blame many agent PRs at once
        SELECT fix_sha FROM read_parquet('data/mined/szz_links/*.parquet', union_by_name=true)
        WHERE inducing_pr_id IS NOT NULL GROUP BY fix_sha HAVING COUNT(DISTINCT inducing_pr_id) > 5)
      AND NOT regexp_matches(replace(s.path, '\\', '/'),
        '(\\.(md|mdx|rst|txt|adoc|lock|snap|svg|png|jpe?g|gif|ico|csv)$)|(^|/)(docs?|[a-z0-9_-]*-docs|tests?|__tests__|spec|e2e|fixtures?|examples?|samples?|demos?|i18n|locales?|translations?|vendor|third_party|node_modules|dist|generated|__generated__|\\.github|\\.circleci|\\.vscode)/|(_test|\\.test|\\.spec)\\.|\\.min\\.(js|css)$|\\.pb\\.go$|_pb2(_grpc)?\\.py$|\\.g\\.dart$|\\.generated\\.[a-z]+$|\\.designer\\.cs$', 'i')
      AND NOT regexp_matches(replace(s.path, '\\', '/'),  -- v4.3: lockfiles, codegen output, dependency manifests, benchmark data
        '(^|/)(package-lock\\.json|npm-shrinkwrap\\.json|pnpm-lock\\.yaml|go\\.sum|pyproject\\.toml|generated\\.[a-z]+)$|(^|/)benchmarks?/.*\\.json$', 'i')
      AND NOT (f.evidence = 'fix_message' AND  -- v4.3: dependency upgrades, audit bumps, doc-comment fixes, baseline refreshes
        regexp_matches(f.subject, '\\b(upgrade\\w*|npm audit|audit advisor\\w*|baselines?|docblocks?|docstrings?|jsdoc)\\b', 'i'))
""")
duckdb.sql("COPY hits TO 'data/labels/label_links.parquet' (FORMAT parquet)")  # the links that count, for the hand check
duckdb.sql("""
COPY (
  WITH l AS (SELECT * FROM read_parquet('data/mined/pr_landing/*.parquet', union_by_name=true) WHERE landed_sha IS NOT NULL)
  SELECT l.pr_id, l.repo_id, l.agent, l.merged_at, l.landed_sha, l.match_method,
         COALESCE(MAX(CASE WHEN h.fixed_at > CAST(l.merged_at AS TIMESTAMPTZ) AND h.fixed_at <= CAST(l.merged_at AS TIMESTAMPTZ) + INTERVAL 183 DAY THEN 1 END), 0) AS bug_6m,
         MIN(CASE WHEN h.fixed_at > CAST(l.merged_at AS TIMESTAMPTZ) AND h.fixed_at <= CAST(l.merged_at AS TIMESTAMPTZ) + INTERVAL 183 DAY
                  THEN date_diff('day', CAST(l.merged_at AS TIMESTAMPTZ), h.fixed_at) END) AS days_to_first_fix,
         COALESCE(MAX(CASE WHEN h.evidence = 'bug_issue' AND h.fixed_at > CAST(l.merged_at AS TIMESTAMPTZ) AND h.fixed_at <= CAST(l.merged_at AS TIMESTAMPTZ) + INTERVAL 183 DAY
                           THEN 1 END), 0) AS bug_6m_strict,
         EXISTS (SELECT 1 FROM read_parquet('data/mined/reverts/*.parquet', union_by_name=true) r
                 WHERE r.repo_id = l.repo_id AND starts_with(l.landed_sha, r.reverted_sha)) AS reverted
  FROM l LEFT JOIN hits h ON h.pr_id = l.pr_id
  GROUP BY ALL
) TO 'data/labels/post_merge.parquet' (FORMAT parquet)
""")
print(duckdb.sql("""SELECT agent, COUNT(*) AS prs, SUM(bug_6m) AS bug_inducing, SUM(bug_6m_strict) AS bug_strict,
                    ROUND(100.0 * SUM(bug_6m) / COUNT(*), 1) AS pct, SUM(reverted::INT) AS reverted
                    FROM 'data/labels/post_merge.parquet' GROUP BY ALL ORDER BY prs DESC"""))
