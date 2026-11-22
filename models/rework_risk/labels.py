"""Build the rework-risk labels: was this PR sent back?

Two labels, deliberately. They disagree, and reporting both is the point.

  strict  a human submitted a formal CHANGES_REQUESTED review.
          Unambiguous, and the weaker signal in practice -- most projects
          never press that button. Expect ~11,581 PRs.

  broad   a human reviewed, and then new commits appeared on the PR.
          What "sent back" actually looks like on GitHub: a comment saying
          "can you rename this" followed by a commit. Needs pr_timeline,
          because pr_commits carries no timestamps at all.

Bot reviews are never a positive. An AI reviewer's CHANGES_REQUESTED is this
project's *subject*, not its ground truth -- training on it would just teach
the model to imitate an existing tool, and 3,729 of the change requests in
this dataset come from bots.

Reviews by the PR's own author are excluded. A self-review is not a
maintainer sending work back.

  uv run rework_risk/labels.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config  # noqa: E402

OUT = Path(__file__).resolve().parent / "data" / "labels.parquet"

# Pools measured at the pin. A build that misses these is reading different
# data than the plan was written against -- which has happened once, for
# weeks, and cost more than this check ever will.
#
# MODELS.md quotes 155,758 as the "reviewed" pool and a 7.4% base rate. That
# figure counts PRs with ANY review, and 100,236 of them were reviewed only by
# a bot. A bot's verdict is this project's subject, not its ground truth, so
# the population here is PRs a HUMAN reviewed: 103,051, falling to 95,888 once
# PRs whose only human review is the author's own are excluded. The base rate
# over that population is 12.1%, not 7.4%.
EXPECT = {
    "all_prs": 361296,
    "any_review": 155758,
    "human_review": 103051,
    "human_review_not_self": 95888,
    # 11,581 before excluding self-reviews; exactly one of those is a human
    # requesting changes on their own PR.
    "strict_positives": 11580,
}


def build() -> None:
    config.banner("rework risk -- labels")
    con = config.connect()
    pr = config.table("pull_request")
    reviews = config.table("pr_reviews")
    rcomments = config.table("pr_review_comments")
    timeline = config.table("pr_timeline", required=False)
    print(f"  timeline {'present -- building the broad label' if timeline else 'ABSENT -- strict label only'}")

    con.execute(f"""
        CREATE OR REPLACE TEMP VIEW pr AS
        SELECT id, number, repo_id, agent, "user" AS author,
               TRY_CAST(created_at AS TIMESTAMP) AS created_ts,
               TRY_CAST(closed_at  AS TIMESTAMP) AS closed_ts,
               TRY_CAST(merged_at  AS TIMESTAMP) AS merged_ts
        FROM '{pr}'
    """)

    # Self-reviews dropped here, once, so every count below is consistent.
    con.execute(f"""
        CREATE OR REPLACE TEMP VIEW rv AS
        SELECT r.pr_id,
               r.user_type, r.state,
               TRY_CAST(r.submitted_at AS TIMESTAMP) AS submitted_ts
        FROM '{reviews}' r
        JOIN pr ON pr.id = r.pr_id
        WHERE r."user" IS DISTINCT FROM pr.author
    """)

    con.execute("""
        CREATE OR REPLACE TEMP VIEW agg AS
        SELECT pr_id,
               count(*) FILTER (WHERE user_type = 'User') AS human_reviews,
               count(*) FILTER (WHERE user_type = 'Bot')  AS bot_reviews,
               count(*) FILTER (WHERE user_type = 'User' AND state = 'CHANGES_REQUESTED') AS human_cr,
               count(*) FILTER (WHERE user_type = 'Bot'  AND state = 'CHANGES_REQUESTED') AS bot_cr,
               min(submitted_ts) FILTER (WHERE user_type = 'User') AS first_human_review_ts,
               min(submitted_ts) FILTER (WHERE user_type = 'User' AND state = 'CHANGES_REQUESTED') AS first_human_cr_ts
        FROM rv GROUP BY 1
    """)

    if timeline:
        # The planned broad label -- "a human review at T, then a `committed`
        # event with created_at > T" -- CANNOT BE BUILT. `pr_timeline`
        # carries created_at as NULL for every one of its 1,722,098
        # `committed` events and all 379,286 `reviewed` events: 2,101,384
        # nulls, confirmed in the upstream parquet's own column statistics.
        # `pr_commits` and `pr_commit_details` have no date column at all, so
        # AIDev contains NO COMMIT TIMESTAMPS ANYWHERE. Commit dates exist
        # only in the mined git history, which covers 314 repos, not 25,402.
        #
        # So the broad label is rebuilt from the evidence that IS observable,
        # each piece kept separately so the thesis can report them one by one
        # instead of defending a single opaque union:
        #
        #   force_push  a `head_ref_force_pushed` event dated after the first
        #               human review. Timestamped, and strictly post-review.
        #   moved       a human inline comment whose `commit_id` differs from
        #               its `original_commit_id` -- the line it was attached
        #               to ended up in a different commit, so the code was
        #               revised after the comment.
        #
        # Deliberately NOT used: "two or more human reviews" (40,551 PRs).
        # Two reviewers looking at one PR on the same day is not rework, and
        # nothing in the data separates that from a genuine second round.
        con.execute(f"""
            CREATE OR REPLACE TEMP VIEW force_push AS
            SELECT t.pr_id, count(*) AS force_pushes_after_review,
                   min(TRY_CAST(t.created_at AS TIMESTAMP)) AS first_force_push_ts
            FROM '{timeline}' t
            JOIN agg ON agg.pr_id = t.pr_id
            WHERE t.event = 'head_ref_force_pushed'
              AND agg.first_human_review_ts IS NOT NULL
              AND TRY_CAST(t.created_at AS TIMESTAMP) > agg.first_human_review_ts
            GROUP BY 1
        """)
        # pr_review_comments has no pr_id; the join goes through
        # pr_reviews.pull_request_review_id. Two clean hops, no URL parsing.
        con.execute(f"""
            CREATE OR REPLACE TEMP VIEW moved AS
            SELECT rv.pr_id, count(*) AS moved_comments
            FROM '{rcomments}' rc
            JOIN '{reviews}' rv ON rv.pull_request_review_id = rc.pull_request_review_id
            WHERE rc.user_type = 'User'
              AND rc.commit_id IS DISTINCT FROM rc.original_commit_id
            GROUP BY 1
        """)
        broad_cols = """
               coalesce(fp.force_pushes_after_review, 0) AS force_pushes_after_review,
               fp.first_force_push_ts,
               coalesce(mv.moved_comments, 0) AS moved_comments,
               (coalesce(a.human_reviews, 0) > 0
                AND (coalesce(a.human_cr, 0) > 0
                     OR coalesce(fp.force_pushes_after_review, 0) > 0
                     OR coalesce(mv.moved_comments, 0) > 0)) AS label_broad,"""
        broad_join = ("LEFT JOIN force_push fp ON fp.pr_id = pr.id\n"
                      "        LEFT JOIN moved mv ON mv.pr_id = pr.id")
    else:
        broad_cols = """
               CAST(NULL AS BIGINT) AS force_pushes_after_review,
               CAST(NULL AS TIMESTAMP) AS first_force_push_ts,
               CAST(NULL AS BIGINT) AS moved_comments,
               CAST(NULL AS BOOLEAN) AS label_broad,"""
        broad_join = ""

    sql = f"""
        SELECT pr.id, pr.number, pr.repo_id, pr.agent, pr.author,
               pr.created_ts, pr.closed_ts, pr.merged_ts,
               (pr.merged_ts IS NOT NULL) AS merged,
               coalesce(a.human_reviews, 0) AS human_reviews,
               coalesce(a.bot_reviews, 0)   AS bot_reviews,
               coalesce(a.human_cr, 0)      AS human_cr,
               coalesce(a.bot_cr, 0)        AS bot_cr,
               a.first_human_review_ts, a.first_human_cr_ts,{broad_cols}
               (coalesce(a.human_reviews, 0) > 0) AS reviewed_by_human,
               (coalesce(a.human_cr, 0) > 0)      AS label_strict,
               date_diff('day', pr.created_ts, TIMESTAMP '{config.DATA_CUTOFF} 23:59:59') AS observation_days
        FROM pr
        LEFT JOIN agg a ON a.pr_id = pr.id
        {broad_join}
    """
    rows = config.write_parquet(con, sql, OUT, expect_min=300_000)

    got = con.execute(f"""
        SELECT count(*), count(*) FILTER (WHERE label_strict), count(*) FILTER (WHERE reviewed_by_human),
               count(*) FILTER (WHERE label_strict AND reviewed_by_human),
               count(*) FILTER (WHERE label_broad),
               count(*) FILTER (WHERE bot_reviews > 0 AND NOT reviewed_by_human)
        FROM '{OUT.as_posix()}'
    """).fetchone()
    n_all, n_strict, n_reviewed, n_strict_rev, n_broad, n_bot_only = got
    any_review = con.execute(
        f"SELECT count(DISTINCT pr_id) FROM '{reviews}'").fetchone()[0]
    human_review = con.execute(
        f"SELECT count(DISTINCT pr_id) FROM '{reviews}' WHERE user_type = 'User'").fetchone()[0]

    print(f"\n  wrote {rows:,} rows -> {OUT}")
    print(f"\n  {'pool':<40} {'count':>9} {'expected':>9}")
    for name, value, exp in (
            ("all PRs", n_all, EXPECT["all_prs"]),
            ("reviewed by anyone (incl. bots)", any_review, EXPECT["any_review"]),
            ("reviewed by a human", human_review, EXPECT["human_review"]),
            ("...excluding self-reviews -> POPULATION", n_reviewed, EXPECT["human_review_not_self"]),
            ("strict positives (human CR)", n_strict, EXPECT["strict_positives"])):
        flag = "" if value == exp else "   <-- DIFFERS FROM PLAN"
        print(f"  {name:<40} {value:>9,} {exp:>9,}{flag}")
    print(f"  {'broad positives':<40} {(f'{n_broad:,}' if n_broad else 'n/a'):>9} {'-':>9}")
    print(f"\n  reviewed ONLY by a bot, so not in the population: {n_bot_only:,}")
    print(f"  only human review is the author's own:             {human_review - n_reviewed:,}")

    if timeline:
        # Each piece of broad-label evidence on its own, and how much of it
        # the strict label already covers. A union nobody can decompose is
        # not reportable.
        ev = con.execute(f"""
            SELECT count(*) FILTER (WHERE reviewed_by_human AND human_cr > 0),
                   count(*) FILTER (WHERE reviewed_by_human AND force_pushes_after_review > 0),
                   count(*) FILTER (WHERE reviewed_by_human AND moved_comments > 0),
                   count(*) FILTER (WHERE reviewed_by_human AND human_cr = 0
                                      AND (force_pushes_after_review > 0 OR moved_comments > 0))
            FROM '{OUT.as_posix()}'
        """).fetchone()
        print("\n  broad-label evidence, within the population")
        print(f"    formal change request          {ev[0]:>8,}")
        print(f"    force-push after the review    {ev[1]:>8,}")
        print(f"    inline comment's commit moved  {ev[2]:>8,}")
        print(f"    adds to strict (not a formal CR) {ev[3]:>6,}")
        print("\n  NOTE the planned broad label is impossible: pr_timeline.created_at is")
        print("  NULL for all 1,722,098 'committed' and 379,286 'reviewed' events, and no")
        print("  AIDev table carries a commit date. This is the computable substitute.")

    print("\n  base rates")
    print(f"    strict, over all PRs        {n_strict / n_all:>7.2%}")
    print(f"    strict, over reviewed PRs   {n_strict_rev / n_reviewed:>7.2%}")
    if n_broad:
        print(f"    broad,  over all PRs        {n_broad / n_all:>7.2%}")
        print(f"    broad,  over reviewed PRs   {n_broad / n_reviewed:>7.2%}")
    # Self-review exclusion is cheap to state and easy to forget.
    excl = con.execute(f"""
        SELECT count(*) FROM '{config.table("pr_reviews")}' r JOIN pr ON pr.id = r.pr_id
        WHERE r."user" = pr.author AND r.state = 'CHANGES_REQUESTED'
    """).fetchone()[0]
    print(f"\n  self-review change requests excluded: {excl:,}")


if __name__ == "__main__":
    build()
