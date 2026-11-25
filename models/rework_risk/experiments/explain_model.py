"""Open the trained model up and write down what it actually learned.

Produces the evidence behind every claim in EXPLAIN.md, so none of it has to
be taken on trust:

  outputs/explain/catalog.json    every feature, what it means, how often it
                                  is missing, and its typical value for PRs
                                  that were sent back vs PRs that were not
  outputs/explain/importance.json permutation importance, per feature and per
                                  feature family -- which ones carry the signal
  outputs/explain/trees.txt       the real yes/no questions, two ways: the
                                  first tree the booster actually built, and a
                                  readable depth-3 stand-in
  outputs/explain/examples.json   concrete PRs with GitHub links and their
                                  feature values
  outputs/explain/curves.json     calibration, recall@k and the model's score
                                  distribution, for plotting

  uv run rework_risk/experiments/explain_model.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# This file lives one level deeper than the pipeline stages, so both the
# shared code and the pipeline itself have to be put on the path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from aidev_common import config, metrics, splits
import train as _train  # noqa: E402

HERE = Path(__file__).resolve().parents[1]   # the model folder, not experiments/
OUT = HERE / "outputs" / "explain"
SEED = 7

# Plain-English meaning for every feature, and which family it belongs to.
# Written out longhand rather than generated, because the point of this file is
# to be readable by someone who did not write the SQL.
MEANING = {
    "f_title_chars": ("Writing", "How many characters in the PR title"),
    "f_body_chars": ("Writing", "How many characters in the PR description"),
    "f_title_words": ("Writing", "How many words in the title"),
    "f_body_lines": ("Writing", "How many lines in the description"),
    "f_body_empty": ("Writing", "1 if the description is blank"),
    "f_body_checklist": ("Writing", "1 if the description has a - [ ] checklist"),
    "f_body_code_fence": ("Writing", "1 if the description contains a ``` code block"),
    "f_body_closes_issue": ("Writing", "1 if the description says 'fixes #123'"),
    "f_body_issue_ref": ("Writing", "1 if the description mentions any #123"),
    "f_title_wip": ("Writing", "1 if the title starts with WIP or Draft"),
    "f_body_link_count": ("Writing", "Roughly how many links the description contains"),
    "f_open_hour_utc": ("Timing", "Hour of day (UTC) the PR was opened"),
    "f_open_dow": ("Timing", "Day of week the PR was opened"),
    "f_open_weekend": ("Timing", "1 if opened on a Saturday or Sunday"),
    "f_days_since_start": ("Timing", "Days from Dec 2024 to the PR opening"),
    "f_repo_is_forked": ("Repository", "1 if the repository is a fork"),
    "c_agent": ("Repository", "Which AI agent wrote the PR"),
    "c_language": ("Repository", "The repository's main programming language"),
    "c_license": ("Repository", "The repository's licence"),
    "s_repo_stars": ("Popularity", "GitHub stars (snapshot, not open-time)"),
    "s_repo_forks": ("Popularity", "GitHub forks (snapshot, not open-time)"),
    "s_author_followers": ("Popularity", "Author's followers (snapshot)"),
    "s_author_following": ("Popularity", "Accounts the author follows (snapshot)"),
    "f_author_account_days": ("Author", "How old the author's GitHub account was that day"),
    "f_linked_issues": ("Issues", "How many issues the description links to"),
    "f_issue_body_chars": ("Issues", "Total length of those issues' text"),
    "f_issue_title_chars": ("Issues", "Total length of those issues' titles"),
    "f_oldest_issue_age_days": ("Issues", "Age of the oldest linked issue"),
    "f_repo_prior_prs": ("History: repo", "PRs in this repo that had already closed"),
    "f_repo_prior_merge_rate": ("History: repo", "Share of those that were merged"),
    "f_repo_prior_review_rate": ("History: repo", "Share that a human reviewed at all"),
    "f_repo_prior_cr_rate": ("History: repo", "Share that were SENT BACK"),
    "f_repo_prior_close_hours": ("History: repo", "Average hours those took to close"),
    "f_agent_repo_prior_prs": ("History: agent", "This agent's earlier PRs in this repo"),
    "f_agent_repo_prior_merge_rate": ("History: agent", "Share of those merged"),
    "f_agent_repo_prior_cr_rate": ("History: agent", "Share of those SENT BACK"),
    "f_author_prior_prs": ("History: author", "This author's earlier PRs anywhere"),
    "f_author_prior_merge_rate": ("History: author", "Share of those merged"),
    "f_author_prior_cr_rate": ("History: author", "Share of those SENT BACK"),
}


def tree_to_text(nodes, names, max_depth=4) -> list[str]:
    """Render a HistGradientBoosting tree as indented yes/no questions.

    Reaches into the private `_predictors` structure because scikit-learn
    exposes no public way to read a fitted booster's trees. If the internals
    change this breaks loudly here rather than printing something wrong.
    """
    lines = []

    def walk(i: int, depth: int, prefix: str) -> None:
        n = nodes[i]
        pad = "    " * depth
        if n["is_leaf"] or depth >= max_depth:
            # The leaf value is a log-odds nudge, not a probability: every
            # tree adds its vote and only the total becomes a probability.
            sign = "more likely sent back" if n["value"] > 0 else "less likely sent back"
            lines.append(f"{pad}{prefix}-> {sign}  (nudge {n['value']:+.3f}, "
                         f"{int(n['count']):,} PRs here)")
            return
        name = names[n["feature_idx"]]
        thr = n["num_threshold"]
        lines.append(f"{pad}{prefix}is {name} <= {thr:,.2f} ?")
        walk(n["left"], depth + 1, "YES ")
        walk(n["right"], depth + 1, "NO  ")

    walk(0, 0, "")
    return lines


def main() -> None:
    config.banner("rework risk -- opening up the model")
    OUT.mkdir(parents=True, exist_ok=True)

    df = _train.load("strict", "reviewed", 14.0)
    feature_cols = [c for c in df.columns if c.startswith(("f_", "s_", "c_"))]
    cat_cols = [c for c in feature_cols if c.startswith("c_")]
    for c in cat_cols:
        df[c] = df[c].astype("object").where(df[c].notna(), "<none>").astype(str)
    num_cols = [c for c in feature_cols if c not in cat_cols]
    # The ColumnTransformer emits categoricals first, then numerics, so this
    # is the column order the tree's feature_idx refers to.
    tmat_names = cat_cols + num_cols

    split, meta = splits.time_split(df.created_ts)
    tr, va, te = split == "train", split == "valid", split == "test"
    print(f"  split       {json.dumps(meta)}")

    models = _train.build_models(feature_cols, cat_cols,
                                 have_size="x_churn_total" in df.columns
                                 and df["x_churn_total"].notna().any())
    histgb = models["histgb"]
    histgb.fit(df[tr], df.y[tr].to_numpy())
    p_raw = histgb.predict_proba(df[te])[:, 1]

    # Calibrate exactly as train.py does, so every number this script reports
    # matches REPORT.md instead of being a second, slightly different set.
    # Permutation importance below deliberately uses the RAW model: isotonic is
    # monotonic, so it cannot change which features matter, and wrapping it
    # would only slow the shuffling down.
    from sklearn.isotonic import IsotonicRegression
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(histgb.predict_proba(df[va])[:, 1], df.y[va].to_numpy())
    p_te = iso.predict(p_raw)
    print(f"  fitted      PR-AUC {metrics.score(df.y[te], p_te)['pr_auc']:.4f} calibrated, "
          f"{metrics.score(df.y[te], p_raw)['pr_auc']:.4f} raw, on {int(te.sum()):,} test PRs")

    # ---- 1. feature catalogue -------------------------------------------
    sent, kept = df[df.y == 1], df[df.y == 0]
    catalog = []
    for c in feature_cols:
        fam, desc = MEANING.get(c, ("Other", ""))
        row = {"name": c, "family": fam, "meaning": desc,
               "kind": "category" if c in cat_cols else "number",
               "missing_pct": round(float(df[c].isna().mean() * 100), 1)}
        if c in cat_cols:
            row["top_values"] = [
                {"value": str(v), "n": int(n),
                 "sent_back_pct": round(float(df.y[df[c] == v].mean() * 100), 1)}
                for v, n in df[c].value_counts().head(6).items()]
        else:
            row["median_sent_back"] = None if sent[c].isna().all() else round(float(sent[c].median()), 3)
            row["median_not_sent_back"] = None if kept[c].isna().all() else round(float(kept[c].median()), 3)
        catalog.append(row)
    (OUT / "catalog.json").write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    print(f"  catalogue   {len(catalog)} features -> catalog.json")

    # ---- 2. permutation importance --------------------------------------
    # Shuffle one feature's column and see how much PR-AUC falls. A feature
    # whose shuffling costs nothing was contributing nothing, whatever its
    # name suggests.
    from sklearn.inspection import permutation_importance
    print("  importance  shuffling each feature (this is the slow part)...")
    r = permutation_importance(
        histgb, df[te][feature_cols], df.y[te].to_numpy(),
        scoring="average_precision", n_repeats=5, random_state=SEED, n_jobs=1)
    imp = sorted(
        ({"name": c, "family": MEANING.get(c, ("Other", ""))[0],
          "drop": round(float(m), 5), "std": round(float(s), 5)}
         for c, m, s in zip(feature_cols, r.importances_mean, r.importances_std)),
        key=lambda d: -d["drop"])
    fam: dict[str, float] = {}
    for d in imp:
        fam[d["family"]] = fam.get(d["family"], 0.0) + d["drop"]
    (OUT / "importance.json").write_text(json.dumps(
        {"per_feature": imp,
         "per_family": sorted(({"family": k, "drop": round(v, 5)} for k, v in fam.items()),
                              key=lambda d: -d["drop"]),
         "baseline_pr_auc": round(float(metrics.score(df.y[te], p_te)["pr_auc"]), 5)},
        indent=2), encoding="utf-8")
    print(f"  importance  top: {', '.join(d['name'] for d in imp[:5])}")

    # ---- 3. the actual questions ----------------------------------------
    lines = ["THE FIRST TREE THE BOOSTER ACTUALLY BUILT",
             "=" * 60,
             "This is tree 1 of ~400. Each tree is small and weak on purpose;",
             "the model's answer is the sum of all of their nudges.",
             ""]
    clf = histgb.named_steps["clf"]
    lines += tree_to_text(clf._predictors[0][0].nodes, tmat_names, max_depth=3)

    # A single shallow tree, fitted on the same data. Not the model -- a
    # readable stand-in, so the shape of the reasoning is visible at all.
    from sklearn.tree import DecisionTreeClassifier, export_text
    pre = histgb.named_steps["pre"]
    Xtr = pre.transform(df[tr][feature_cols])
    shallow = DecisionTreeClassifier(max_depth=3, min_samples_leaf=200, random_state=SEED)
    shallow.fit(np.nan_to_num(Xtr, nan=-1.0), df.y[tr].to_numpy())
    lines += ["", "", "A SINGLE DEPTH-3 TREE ON THE SAME DATA (readable stand-in)",
              "=" * 60,
              "Not the real model, which is 400 trees deep in aggregate -- but it",
              "shows the kind of question being asked, and in what order.",
              "'value = [a, b]' means a PRs not sent back, b sent back.",
              ""]
    lines += export_text(shallow, feature_names=tmat_names, max_depth=3,
                         show_weights=True).splitlines()
    (OUT / "trees.txt").write_text("\n".join(lines), encoding="utf-8")
    print(f"  trees       -> trees.txt ({len(lines)} lines)")

    # ---- 4. example PRs --------------------------------------------------
    test = df[te].copy()
    test["p"] = p_te
    con = config.connect()
    picks = {
        "riskiest_and_was_sent_back": test[test.y == 1].nlargest(4, "p"),
        "safest_and_was_not": test[test.y == 0].nsmallest(4, "p"),
        "flagged_but_was_fine": test[test.y == 0].nlargest(4, "p"),
        "missed_it": test[test.y == 1].nsmallest(4, "p"),
    }
    show = ["f_repo_prior_cr_rate", "f_repo_prior_prs", "f_repo_prior_review_rate",
            "f_agent_repo_prior_cr_rate", "f_author_prior_cr_rate", "f_author_prior_prs",
            "f_body_chars", "f_body_empty", "f_title_chars", "f_linked_issues",
            "f_body_checklist", "s_repo_stars", "c_agent", "c_language"]
    ids = [int(i) for g in picks.values() for i in g.id]
    urls = con.execute(f"""
        SELECT id, html_url, title FROM '{config.table("pull_request")}'
        WHERE id IN ({','.join(map(str, ids))})
    """).df().set_index("id")
    examples = {}
    for case, g in picks.items():
        rows = []
        for _, pr in g.iterrows():
            u = urls.loc[int(pr.id)] if int(pr.id) in urls.index else None
            rows.append({
                "url": None if u is None else str(u.html_url),
                "title": None if u is None else str(u.title),
                "predicted_risk_pct": round(float(pr.p) * 100, 1),
                "was_sent_back": bool(pr.y),
                "features": {k: (None if pd.isna(pr[k]) else
                                 (str(pr[k]) if k in cat_cols else round(float(pr[k]), 3)))
                             for k in show},
            })
        examples[case] = rows
    pop = {k: (None if k in cat_cols or df[k].isna().all() else round(float(df[k].median()), 3))
           for k in show}
    (OUT / "examples.json").write_text(json.dumps(
        {"population_median": pop, "cases": examples,
         "feature_meanings": {k: MEANING.get(k, ("", ""))[1] for k in show}},
        indent=2), encoding="utf-8")
    print(f"  examples    4 cases x 4 PRs -> examples.json")

    # ---- 5. curves for plotting -----------------------------------------
    y_te = df.y[te].to_numpy()
    bins = metrics.calibration_bins(y_te, p_te)
    from sklearn.metrics import precision_recall_curve, roc_curve
    prec, rec, _ = precision_recall_curve(y_te, p_te)
    fpr, tpr, _ = roc_curve(y_te, p_te)
    step = max(1, len(prec) // 200)
    (OUT / "curves.json").write_text(json.dumps({
        "n_test": int(te.sum()), "base_rate": round(float(y_te.mean()), 4),
        "calibration": [{"decile": int(b) + 1, "n": int(n),
                         "predicted": round(float(p), 4), "observed": round(float(o), 4)}
                        for b, n, p, o in zip(bins["bin"], bins.n, bins.predicted, bins.observed)],
        "recall_at_k": [{"k": k, "recall": round(metrics.recall_at_k(y_te, p_te, k), 4),
                         "random": round(k, 4)}
                        for k in (0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.75, 1.0)],
        "pr_curve": [{"recall": round(float(a), 4), "precision": round(float(b), 4)}
                     for a, b in zip(rec[::step], prec[::step])],
        "roc_curve": [{"fpr": round(float(a), 4), "tpr": round(float(b), 4)}
                      for a, b in zip(fpr[::max(1, len(fpr) // 200)],
                                      tpr[::max(1, len(tpr) // 200)])],
        "score_hist": [{"bucket": round(float(lo), 3), "n_sent_back": int(((p_te >= lo) & (p_te < lo + 0.05) & (y_te == 1)).sum()),
                        "n_not": int(((p_te >= lo) & (p_te < lo + 0.05) & (y_te == 0)).sum())}
                       for lo in np.arange(0, 1.0, 0.05)],
    }, indent=2), encoding="utf-8")
    print(f"  curves      -> curves.json")
    print(f"\n  all five files in {OUT}")


if __name__ == "__main__":
    main()
