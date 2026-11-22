"""PR-open features for rework risk. Nothing here may postdate the PR opening.

That rule is the whole design. Reviews, review comments and conversation
comments are all post-open, so none of them appear -- they are the label, or
inputs to a different target. Repository history is built only from pull
requests that had already CLOSED when this one opened, via an ASOF join, not a
plain group-by: a repository's overall change-request rate includes this PR's
own outcome and would hand the model the answer.

Features are grouped, and a group can be dropped at the command line, because
two groups are honest-but-imperfect and the thesis has to show the number with
and without them:

  snapshot  stars, forks, follower counts. Recorded when AIDev was built, not
            when the PR opened, so they partly describe the future. Kept
            because repository popularity is genuinely known to a reviewer,
            flagged because the value is not the open-time value.
  issue_tl  issues linked through a TIMELINE cross-reference (44,536 of
            100,050 links). A timeline link can be added days after the PR
            opened. Dropped by default; body-parsed links are always on.

  uv run rework_risk/features.py
  uv run rework_risk/features.py --drop snapshot issue_tl
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config  # noqa: E402

OUT = Path(__file__).resolve().parent / "data" / "features.parquet"

GROUPS = ("snapshot", "issue_tl", "size")
DEFAULT_DROP = ("issue_tl",)

# Characters of PR body scanned for the text features. An agent PR body can be
# tens of kilobytes of generated log; nothing here is about the far end of one.
BODY_SCAN = 8000


def build(drop: tuple[str, ...]) -> None:
    config.banner("rework risk -- features")
    if drop:
        print(f"  dropped  {', '.join(drop)}")

    con = config.connect()
    pr = config.table("pull_request")
    repo = config.table("repository")
    users = config.table("all_user")
    rel = config.table("related_issue")
    issue = config.table("issue")
    reviews = config.table("pr_reviews")
    timeline = config.table("pr_timeline", required=False)
    size_tbl = config.table("pr_commit_size", required=False)

    # ---- base -------------------------------------------------------------
    # A TEMP TABLE, not a view, and the text features are computed here so
    # that `body` is read once and then dropped. As a view it was re-evaluated
    # inside the final query and carried 361,296 PR bodies into three ASOF
    # sorts, which ran out of memory at a 512 MB cap.
    #
    # Bodies are truncated to BODY_SCAN chars for the text features. An agent
    # PR body can be tens of kilobytes of generated log, `replace()` copies
    # every one of them, and no feature here is about the twenty-thousandth
    # character.
    # No str_split, regexp_extract_all or len() over a list anywhere below.
    # Those build a LIST per row -- for a body that is 8,000 characters of
    # generated log, a list of several thousand strings -- and they were what
    # pushed a 512 MB cap over the edge. Counting a substring by the length
    # difference after replace() allocates one bounded copy instead.
    # Pass 1 reads ONLY id, title and body, and keeps nothing but the derived
    # numbers. `body` is 682 MB uncompressed across three row groups, so a
    # single row-group chunk is ~227 MB; scanning it alongside the other
    # thirteen columns and three ASOF sorts needs well over 512 MB, while this
    # narrow pass fits. Measured with parquet_metadata() -- see README.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE txt AS
        SELECT id,
               length(t)      AS f_title_chars,
               body_chars     AS f_body_chars,
               CASE WHEN length(trim(t)) = 0 THEN 0
                    ELSE length(trim(t)) - length(replace(trim(t), ' ', '')) + 1 END AS f_title_words,
               length(b) - length(replace(b, chr(10), '')) + 1 AS f_body_lines,
               CAST(body_chars = 0 AS INT)                     AS f_body_empty,
               CAST(contains(b, '- [ ]') OR contains(b, '- [x]') AS INT) AS f_body_checklist,
               CAST(contains(b, '```') AS INT)                 AS f_body_code_fence,
               CAST(regexp_matches(b, '(?i)(fix|close|resolve)[sd]?\\s+#[0-9]+') AS INT)
                                                               AS f_body_closes_issue,
               CAST(regexp_matches(b, '#[0-9]+') AS INT)       AS f_body_issue_ref,
               CAST(regexp_matches(t, '(?i)^(wip|draft)') AS INT) AS f_title_wip,
               (length(b) - length(replace(b, 'http', ''))) / 4   AS f_body_link_count
        FROM (
            SELECT id,
                   coalesce(title, '') AS t,
                   -- truncated ONCE here; every feature above reads this copy
                   substr(coalesce(body, ''), 1, {BODY_SCAN}) AS b,
                   length(coalesce(body, '')) AS body_chars
            FROM '{pr}'
        )
    """)

    # Pass 2 touches neither title nor body, so the expensive columns are
    # never read again.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE base AS
        SELECT p.id, p.number, p.repo_id, p.agent, p."user" AS author,
               TRY_CAST(p.created_at AS TIMESTAMP) AS created_ts,
               TRY_CAST(p.closed_at  AS TIMESTAMP) AS closed_ts,
               (p.merged_at IS NOT NULL) AS merged,
               hour(TRY_CAST(p.created_at AS TIMESTAMP))      AS f_open_hour_utc,
               dayofweek(TRY_CAST(p.created_at AS TIMESTAMP)) AS f_open_dow,
               CAST(dayofweek(TRY_CAST(p.created_at AS TIMESTAMP)) IN (0, 6) AS INT) AS f_open_weekend,
               date_diff('day', TIMESTAMP '2024-12-01 00:00:00',
                         TRY_CAST(p.created_at AS TIMESTAMP)) AS f_days_since_start,
               p.agent AS c_agent,
               txt.* EXCLUDE (id)
        FROM '{pr}' p
        JOIN txt ON txt.id = p.id
    """)
    con.execute("DROP TABLE txt")

    # ---- repository history, built only from PRs closed before this one ---
    # Outcomes of earlier PRs: how often this repo merges, reviews, and sends
    # work back. A cumulative window over closed PRs, then an ASOF join that
    # picks the newest row strictly older than this PR's open time.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE outcomes AS
        SELECT b.id, b.repo_id, b.agent, b.author, b.closed_ts,
               CAST(b.merged AS INT) AS i_merged,
               CAST(coalesce(a.human_reviews, 0) > 0 AS INT) AS i_reviewed,
               CAST(coalesce(a.human_cr, 0) > 0 AS INT)      AS i_cr,
               date_diff('hour', b.created_ts, b.closed_ts)  AS close_hours
        FROM base b
        LEFT JOIN (
            SELECT pr_id,
                   count(*) FILTER (WHERE user_type = 'User') AS human_reviews,
                   count(*) FILTER (WHERE user_type = 'User' AND state = 'CHANGES_REQUESTED') AS human_cr
            FROM '{reviews}' GROUP BY 1
        ) a ON a.pr_id = b.id
        WHERE b.closed_ts IS NOT NULL
    """)

    # ROWS frame, so PRs closed in the same second contribute in an arbitrary
    # order and a tie can leave one of them out of the other's history. The
    # error is at most the size of the tie group and never includes the PR's
    # own outcome, which is the part that would be leakage.
    for name, part in (("hist_repo", "repo_id"),
                       ("hist_agent", "repo_id, agent"),
                       ("hist_author", "author")):
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE {name} AS
            SELECT {part}, closed_ts,
                   count(*)         OVER w AS n_prior,
                   sum(i_merged)    OVER w AS n_merged,
                   sum(i_reviewed)  OVER w AS n_reviewed,
                   sum(i_cr)        OVER w AS n_cr,
                   avg(close_hours) OVER w AS avg_close_hours
            FROM outcomes
            WINDOW w AS (PARTITION BY {part} ORDER BY closed_ts
                         ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
        """)

    # ---- issues -----------------------------------------------------------
    # source='body' only by default: the link was parsed out of the PR
    # description, so it existed at open. A 'timeline' link is a
    # cross-reference event that can arrive later.
    sources = "'body'" if "issue_tl" in drop else "'body', 'timeline'"
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE iss AS
        SELECT r.pr_id,
               count(*) AS n_linked_issues,
               sum(length(coalesce(i.body, '')))  AS issue_body_chars,
               sum(length(coalesce(i.title, ''))) AS issue_title_chars,
               min(TRY_CAST(i.created_at AS TIMESTAMP)) AS oldest_issue_ts
        FROM '{rel}' r
        JOIN '{issue}' i ON i.id = r.issue_id
        WHERE r.source IN ({sources})
        GROUP BY 1
    """)

    # ---- size at open (optional) -----------------------------------------
    # Only commits whose timeline `committed` event is at or before the PR's
    # open time. The PR's later commits are, for the broad label, literally
    # the thing being predicted.
    have_size = bool(timeline) and bool(size_tbl) and "size" not in drop
    if have_size:
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE sz AS
            SELECT t.pr_id,
                   count(DISTINCT t.commit_id)      AS commits_at_open,
                   coalesce(sum(s.file_touches), 0) AS file_touches_at_open,
                   coalesce(sum(s.additions), 0)    AS additions_at_open,
                   coalesce(sum(s.deletions), 0)    AS deletions_at_open
            FROM (SELECT DISTINCT pr_id, commit_id FROM '{timeline}' t2
                  WHERE t2.event = 'committed') t
            JOIN base b ON b.id = t.pr_id
            JOIN (SELECT pr_id, commit_id, min(TRY_CAST(created_at AS TIMESTAMP)) AS ts
                  FROM '{timeline}' WHERE event = 'committed' GROUP BY 1, 2) ts
                 ON ts.pr_id = t.pr_id AND ts.commit_id = t.commit_id
            LEFT JOIN '{size_tbl}' s ON s.sha = t.commit_id AND s.pr_id = t.pr_id
            WHERE ts.ts <= b.created_ts
            GROUP BY 1
        """)
        # file_touches sums each commit's file count, so a file edited by two
        # commits counts twice. That is a measure of work done, not of
        # distinct files; distinct files would need `filename`, which is the
        # column pull_commit_size.py deliberately never fetches.
        size_cols = """
               coalesce(sz.commits_at_open, 0)      AS f_commits_at_open,
               coalesce(sz.file_touches_at_open, 0) AS f_file_touches_at_open,
               coalesce(sz.additions_at_open, 0)    AS f_additions_at_open,
               coalesce(sz.deletions_at_open, 0)    AS f_deletions_at_open,
               coalesce(sz.additions_at_open, 0) + coalesce(sz.deletions_at_open, 0) AS f_churn_at_open,"""
        size_join = "LEFT JOIN sz ON sz.pr_id = b.id"
        print("  size     from pr_timeline + pr_commit_size")
    else:
        missing = [n for n, v in (("pr_timeline", timeline), ("pr_commit_size", size_tbl)) if not v]
        size_cols = """
               CAST(NULL AS BIGINT) AS f_commits_at_open,
               CAST(NULL AS BIGINT) AS f_file_touches_at_open,
               CAST(NULL AS DOUBLE) AS f_additions_at_open,
               CAST(NULL AS DOUBLE) AS f_deletions_at_open,
               CAST(NULL AS DOUBLE) AS f_churn_at_open,"""
        size_join = ""
        print(f"  size     UNAVAILABLE -- missing {', '.join(missing) or 'dropped by request'}; "
              "the PR-size baseline cannot be computed")

    snapshot_cols = """
               rp.stars     AS s_repo_stars,
               rp.forks     AS s_repo_forks,
               au.followers AS s_author_followers,
               au.following AS s_author_following,"""
    if "snapshot" in drop:
        snapshot_cols = ""

    # ---- assemble ---------------------------------------------------------
    # NULL means "not known", never 0. HistGradientBoosting handles NaN
    # natively, so a repository with no prior closed PRs stays missing instead
    # of being told its past merge rate was zero.
    sql = f"""
        SELECT b.* EXCLUDE (number, closed_ts, merged),
               regexp_extract(rp.full_name, '^([^/]+)', 1) AS org,

               -- repository, static
               rp.language AS c_language,
               rp.license  AS c_license,
               CAST(rp.is_forked AS INT) AS f_repo_is_forked,
               {snapshot_cols}

               -- author, genuinely known at open
               date_diff('day', TRY_CAST(au.created_at AS TIMESTAMP), b.created_ts) AS f_author_account_days,

               -- linked issues
               coalesce(iss.n_linked_issues, 0) AS f_linked_issues,
               iss.issue_body_chars  AS f_issue_body_chars,
               iss.issue_title_chars AS f_issue_title_chars,
               date_diff('day', iss.oldest_issue_ts, b.created_ts) AS f_oldest_issue_age_days,
               {size_cols}

               -- history: this repository, before this PR opened
               hr.n_prior AS f_repo_prior_prs,
               hr.n_merged::DOUBLE   / nullif(hr.n_prior, 0) AS f_repo_prior_merge_rate,
               hr.n_reviewed::DOUBLE / nullif(hr.n_prior, 0) AS f_repo_prior_review_rate,
               hr.n_cr::DOUBLE       / nullif(hr.n_prior, 0) AS f_repo_prior_cr_rate,
               hr.avg_close_hours AS f_repo_prior_close_hours,

               -- history: this agent in this repository
               ha.n_prior AS f_agent_repo_prior_prs,
               ha.n_merged::DOUBLE / nullif(ha.n_prior, 0) AS f_agent_repo_prior_merge_rate,
               ha.n_cr::DOUBLE     / nullif(ha.n_prior, 0) AS f_agent_repo_prior_cr_rate,

               -- history: this author, anywhere
               ht.n_prior AS f_author_prior_prs,
               ht.n_merged::DOUBLE / nullif(ht.n_prior, 0) AS f_author_prior_merge_rate,
               ht.n_cr::DOUBLE     / nullif(ht.n_prior, 0) AS f_author_prior_cr_rate

        FROM base b
        JOIN '{repo}' rp ON rp.id = b.repo_id
        LEFT JOIN '{users}' au ON au.login = b.author
        LEFT JOIN iss ON iss.pr_id = b.id
        {size_join}
        ASOF LEFT JOIN hist_repo   hr ON hr.repo_id = b.repo_id AND b.created_ts > hr.closed_ts
        ASOF LEFT JOIN hist_agent  ha ON ha.repo_id = b.repo_id AND ha.agent = b.agent
                                     AND b.created_ts > ha.closed_ts
        ASOF LEFT JOIN hist_author ht ON ht.author = b.author AND b.created_ts > ht.closed_ts
    """
    rows = config.write_parquet(con, sql, OUT, expect_min=300_000)
    print(f"\n  wrote {rows:,} rows -> {OUT}")

    cols = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM '{OUT.as_posix()}'").fetchall()]
    feats = [c for c in cols if c.startswith(("f_", "s_", "c_"))]
    print(f"  {len(feats)} features "
          f"({sum(c.startswith('c_') for c in cols)} categorical, "
          f"{sum(c.startswith('s_') for c in cols)} snapshot)")

    # Coverage, printed every run. A feature that is 95% missing is not a
    # feature, and finding that out after training wastes the run.
    miss = con.execute(
        "SELECT " + ", ".join(f"count(*) FILTER (WHERE {f} IS NULL)" for f in feats)
        + f" FROM '{OUT.as_posix()}'"
    ).fetchone()
    worst = sorted(((m / rows, f) for m, f in zip(miss, feats) if m), reverse=True)
    if worst:
        print(f"\n  {'feature':<34} {'missing':>8}")
        for frac, f in worst:
            print(f"  {f:<34} {frac:>7.1%}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--drop", nargs="*", default=list(DEFAULT_DROP), choices=GROUPS,
                    metavar="GROUP",
                    help=f"feature groups to exclude (default: {' '.join(DEFAULT_DROP)})")
    a = ap.parse_args()
    build(tuple(a.drop))
