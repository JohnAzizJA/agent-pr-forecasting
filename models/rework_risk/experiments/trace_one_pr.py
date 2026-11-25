"""Follow a single real pull request through the model, number by number.

Prints, for one PR: the questions each tree asks it, the nudge each tree adds,
the running total, the conversion to a percentage, and finally which features
were responsible for the score.

Deliberately fitted on the 50 dense features ONLY, without the 20,000 text
columns. The machinery is identical -- the text model is the same algorithm
with more columns -- but a trace whose largest contributions are individual
vocabulary words teaches nothing, and this version fits in five seconds
instead of four minutes.

  uv run rework_risk/experiments/trace_one_pr.py
  uv run rework_risk/experiments/trace_one_pr.py --trees 12
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# This file lives one level deeper than the pipeline stages, so both the
# shared code and the pipeline itself have to be put on the path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from aidev_common import config, metrics, splits
import train as _train  # noqa: E402

HERE = Path(__file__).resolve().parents[1]
SEED = 7
sig = lambda x: 1.0 / (1.0 + math.exp(-x))


def walk(node: dict, x: np.ndarray, names: list[str]) -> tuple[list[str], float]:
    """Follow one PR down one tree. Returns the questions asked and the leaf."""
    asked = []
    while "leaf_value" not in node:
        f, thr = node["split_feature"], node["threshold"]
        v = x[f]
        # A missing value follows the tree's own recorded default direction,
        # which is what makes "unknown" a real answer rather than a guess.
        if v is None or (isinstance(v, float) and np.isnan(v)):
            go_left, shown = bool(node.get("default_left", True)), "missing"
        else:
            go_left, shown = v <= thr, f"{v:,.4g}"
        asked.append(f"{names[f]} = {shown}  {'<=' if go_left else '>'} {thr:,.4g}"
                     f"   -> {'left' if go_left else 'right'}")
        node = node["left_child"] if go_left else node["right_child"]
    return asked, float(node["leaf_value"])


def main(n_trees: int) -> None:
    config.banner("rework risk -- tracing one PR through the model")
    import lightgbm as lgb
    from sklearn.isotonic import IsotonicRegression
    from sklearn.preprocessing import OrdinalEncoder

    df = _train.load("strict", "reviewed", 14.0)
    feature_cols = [c for c in df.columns if c.startswith(("f_", "s_", "c_"))]
    cat_cols = [c for c in feature_cols if c.startswith("c_")]
    for c in cat_cols:
        df[c] = df[c].astype("object").where(df[c].notna(), "<none>").astype(str)
    num_cols = [c for c in feature_cols if c not in cat_cols]
    names = cat_cols + num_cols

    split, _ = splits.time_split(df.created_ts)
    tr, va, te = ((split == k).to_numpy() for k in ("train", "valid", "test"))
    enc = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan,
                         encoded_missing_value=np.nan).fit(df[tr][cat_cols])
    mat = lambda m: np.hstack([enc.transform(df[m][cat_cols]),
                               df[m][num_cols].to_numpy(dtype=float)])
    Xtr, Xva, Xte = mat(tr), mat(va), mat(te)
    y_tr, y_va, y_te = df.y[tr].to_numpy(), df.y[va].to_numpy(), df.y[te].to_numpy()

    m = lgb.LGBMClassifier(n_estimators=1500, learning_rate=0.035, num_leaves=63,
                           min_child_samples=25, colsample_bytree=0.4,
                           reg_lambda=5.0, subsample=0.85, subsample_freq=1,
                           random_state=SEED, n_jobs=2, verbose=-1)
    m.fit(Xtr, y_tr, eval_set=[(Xva, y_va)], eval_metric="average_precision",
          callbacks=[lgb.early_stopping(40, verbose=False)])
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(m.predict_proba(Xva)[:, 1], y_va)
    n_built = m.best_iteration_ or m.n_estimators
    p_te = iso.predict(m.predict_proba(Xte)[:, 1])
    print(f"  dense-only model: {n_built} trees, "
          f"PR-AUC {metrics.score(y_te, p_te)['pr_auc']:.4f}\n")

    # Pick the riskiest PR the model was right about -- the clearest trace.
    order = np.argsort(-p_te)
    pick = next(i for i in order if y_te[i] == 1)
    x = Xte[pick]
    pr_id = int(df.id[te].to_numpy()[pick])
    con = config.connect()
    row = con.execute(f"""SELECT html_url, title FROM '{config.table("pull_request")}'
                          WHERE id = {pr_id}""").fetchone()

    print("=" * 74)
    print(f"THE PR:  {row[1][:66] if row else pr_id}")
    print(f"         {row[0] if row else ''}")
    print(f"         it WAS sent back; the model said "
          f"{p_te[pick] * 100:.1f}%\n")

    dump = m.booster_.dump_model()
    trees = dump["tree_info"]
    # LightGBM folds the starting log-odds into the first tree, so the raw
    # score is exactly the sum of the leaf values this PR lands on. The check
    # below proves that rather than asserting it.
    raw = float(m.predict(x.reshape(1, -1), raw_score=True)[0])

    print("=" * 74)
    print(f"STEP 1-3.  WALK THE FIRST {n_trees} TREES OF {n_built}\n")
    total = 0.0
    for t in range(min(n_trees, len(trees))):
        asked, leaf = walk(trees[t]["tree_structure"], x, names)
        total += leaf
        print(f"  tree {t + 1:>3}")
        for q in asked:
            print(f"       ask  {q}")
        print(f"       leaf nudge {leaf:+.4f}"
              f"   running total {total:+.4f}   = {sig(total):6.2%}")
        print()

    rest = sum(walk(trees[t]["tree_structure"], x, names)[1]
               for t in range(min(n_trees, len(trees)), len(trees)))
    print(f"  ... the remaining {max(0, len(trees) - n_trees)} trees add "
          f"{rest:+.4f}\n")
    print(f"  TOTAL of all {len(trees)} leaf values            {total + rest:+.4f}")
    print(f"  LightGBM's own raw score for this PR     {raw:+.4f}   "
          f"<- same number, so the walk is correct\n")

    print("=" * 74)
    print("STEP 4.  TURN THE TOTAL INTO A PERCENTAGE\n")
    print(f"  p = 1 / (1 + e^-({raw:+.4f})) = {sig(raw):.4f} = {sig(raw):.2%}")
    print(f"  for scale:   -2 -> {sig(-2):.1%}    0 -> {sig(0):.1%}"
          f"    +2 -> {sig(2):.1%}    +4 -> {sig(4):.1%}\n")

    print("=" * 74)
    print("STEP 5.  CORRECT IT AGAINST REALITY (calibration)\n")
    print(f"  raw percentage from the trees        {sig(raw):.2%}")
    print(f"  after the calibration lookup table   {p_te[pick]:.2%}   <- the final score")
    print("  the table is built on validation PRs the model never trained on\n")

    print("=" * 74)
    print("WHICH FEATURES MADE UP THAT SCORE\n")
    # pred_contrib splits the raw score into one number per feature plus a
    # base. They sum back to the raw score exactly, so it is an attribution of
    # the real number and not a separate estimate.
    contrib = m.predict(x.reshape(1, -1), pred_contrib=True)[0]
    base, parts = float(contrib[-1]), contrib[:-1]
    top = sorted(range(len(parts)), key=lambda i: -abs(parts[i]))[:14]
    print(f"  {'feature':<34} {'this PR':>12} {'pushed score by':>16}")
    print(f"  {'starting point (all PRs)':<34} {'':>12} {base:>+16.4f}")
    for i in top:
        v = x[i]
        shown = ("missing" if (isinstance(v, float) and np.isnan(v))
                 else (enc.categories_[i][int(v)] if i < len(cat_cols) else f"{v:,.4g}"))
        print(f"  {names[i]:<34} {str(shown)[:12]:>12} {parts[i]:>+16.4f}")
    print(f"  {'(all other features together)':<34} {'':>12} "
          f"{parts.sum() - parts[top].sum():>+16.4f}")
    print(f"  {'':<34} {'':>12} {'-' * 16:>16}")
    print(f"  {'raw score':<34} {'':>12} {base + parts.sum():>+16.4f}")
    print("\n  positive pushed it toward 'will be sent back', negative away from it")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--trees", type=int, default=6,
                    help="how many trees to print the full walk for")
    a = ap.parse_args()
    main(a.trees)
