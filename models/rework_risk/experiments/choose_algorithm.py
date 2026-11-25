"""Does the choice of model matter? Measure it instead of arguing about it.

Every candidate gets exactly the same treatment, so the only thing that varies
is the thing being tested:

  the same 39 PR-open features, the same later-in-time split, the same isotonic
  calibration fitted on the same validation slice, the same seed.

Two separate questions are being asked, and keeping them apart is the point:

  1. ALGORITHM   XGBoost, LightGBM, random forest, an ensemble -- does swapping
                 the learner help?
  2. FEATURES    add the PR's actual words (TF-IDF) -- does giving the current
                 learner more to look at help?

Results are reported with 95% bootstrap confidence intervals, and differences
against the current model use a PAIRED bootstrap (the same resampled rows for
both models), because that is the only way to tell a real gap from noise on a
test set with 1,650 positives.

  uv run rework_risk/experiments/choose_algorithm.py
  uv run rework_risk/experiments/choose_algorithm.py --no-text     # skip the TF-IDF candidates
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

# This file lives one level deeper than the pipeline stages, so both the
# shared code and the pipeline itself have to be put on the path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from aidev_common import config, metrics, splits
import train as _train  # noqa: E402

warnings.filterwarnings("ignore", category=UserWarning)
HERE = Path(__file__).resolve().parents[1]   # the model folder, not experiments/
OUT = HERE / "outputs" / "choose_algorithm"
SEED = 7
N_BOOT = 2000


def fetch_text(ids: np.ndarray) -> pd.DataFrame:
    """Title and a truncated body for every PR in play.

    features.parquet deliberately drops the raw text -- it keeps only measured
    shape -- so the words have to come back from the source table. Bodies are
    cut to 1,500 characters: an agent PR body can be tens of kilobytes of
    generated log, and the opening of it is what a reviewer reads.
    """
    con = config.connect()
    con.execute("CREATE OR REPLACE TEMP TABLE wanted(id BIGINT)")
    con.executemany("INSERT INTO wanted VALUES (?)", [(int(i),) for i in ids])
    return con.execute(f"""
        SELECT w.id,
               coalesce(p.title, '') || ' || ' || substr(coalesce(p.body, ''), 1, 1500) AS text
        FROM wanted w JOIN '{config.table("pull_request")}' p ON p.id = w.id
    """).df().set_index("id")


def main(use_text: bool) -> None:
    config.banner("rework risk -- model bake-off")
    OUT.mkdir(parents=True, exist_ok=True)

    df = _train.load("strict", "reviewed", 14.0)
    feature_cols = [c for c in df.columns if c.startswith(("f_", "s_", "c_"))]
    cat_cols = [c for c in feature_cols if c.startswith("c_")]
    for c in cat_cols:
        df[c] = df[c].astype("object").where(df[c].notna(), "<none>").astype(str)
    num_cols = [c for c in feature_cols if c not in cat_cols]

    split, meta = splits.time_split(df.created_ts)
    tr, va, te = (split == "train").to_numpy(), (split == "valid").to_numpy(), (split == "test").to_numpy()
    y_tr, y_va, y_te = df.y[tr].to_numpy(), df.y[va].to_numpy(), df.y[te].to_numpy()
    print(f"  split       {json.dumps(meta)}")
    print(f"  sizes       train {tr.sum():,} / valid {va.sum():,} / test {te.sum():,}")
    print(f"  test base   {y_te.mean():.2%}  ({y_te.sum():,} sent back)\n")

    # One shared encoding: categoricals ordinal-encoded first, then numerics.
    # Every tree model sees the identical matrix, so a difference between them
    # is the algorithm and not the preprocessing.
    from sklearn.preprocessing import OrdinalEncoder
    enc = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan,
                         encoded_missing_value=np.nan).fit(df[tr][cat_cols])

    def mat(mask):
        return np.hstack([enc.transform(df[mask][cat_cols]),
                          df[mask][num_cols].to_numpy(dtype=float)])

    Xtr, Xva, Xte = mat(tr), mat(va), mat(te)
    names = cat_cols + num_cols
    cat_idx = list(range(len(cat_cols)))
    print(f"  matrix      {Xtr.shape[1]} columns, {len(cat_idx)} categorical\n")

    preds: dict[str, np.ndarray] = {}
    raw: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    timings: dict[str, float] = {}

    from sklearn.isotonic import IsotonicRegression

    def record(name, p_va, p_te, secs):
        """Calibrate on valid, keep the test scores. Identical for every model."""
        raw[name] = (np.asarray(p_va, dtype=float), np.asarray(p_te, dtype=float))
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
        iso.fit(p_va, y_va)
        preds[name] = iso.predict(p_te)
        timings[name] = secs
        s = metrics.score(y_te, preds[name])
        print(f"  {name:<22} PR-AUC {s['pr_auc']:.4f}  ROC {s['roc_auc']:.4f}  "
              f"rec@20% {s['recall_at_20']:.1%}  {secs:>6.1f}s")

    # ---- the reference points ------------------------------------------
    preds["base"] = np.full(te.sum(), float(y_tr.mean()))
    timings["base"] = 0.0
    print(f"  {'base':<22} PR-AUC {metrics.score(y_te, preds['base'])['pr_auc']:.4f}  "
          f"(predicts the training average for everyone)")

    # ---- current model --------------------------------------------------
    from sklearn.ensemble import HistGradientBoostingClassifier
    t0 = time.time()
    hgb = HistGradientBoostingClassifier(
        random_state=SEED, max_iter=400, learning_rate=0.06, max_leaf_nodes=31,
        min_samples_leaf=40, l2_regularization=1.0, early_stopping=True,
        validation_fraction=0.1, n_iter_no_change=25, categorical_features=cat_idx)
    hgb.fit(Xtr, y_tr)
    record("histgb (current)", hgb.predict_proba(Xva)[:, 1], hgb.predict_proba(Xte)[:, 1],
           time.time() - t0)

    # ---- XGBoost --------------------------------------------------------
    # Native categorical support needs the columns typed as `category`, so the
    # same matrix is handed over as a DataFrame with those three marked.
    # XGBoost refuses float category codes ("Category index from DataFrame has
    # floating point dtype"), so it gets the original STRING categories, with
    # levels fixed from the training split. A language that appears only in
    # test becomes NaN, which is the same "unseen category" treatment the
    # other models get.
    import xgboost as xgb
    levels = {c: pd.Index(sorted(df[tr][c].unique())) for c in cat_cols}

    def as_cat(mask):
        d = pd.DataFrame(df[mask][num_cols].to_numpy(dtype=float),
                         columns=num_cols, index=range(int(mask.sum())))
        for c in cat_cols:
            d[c] = pd.Categorical(df[mask][c].to_numpy(), categories=levels[c])
        return d[names]

    dtr, dva, dte = as_cat(tr), as_cat(va), as_cat(te)
    t0 = time.time()
    xg = xgb.XGBClassifier(
        n_estimators=400, learning_rate=0.06, max_depth=5, min_child_weight=10,
        subsample=0.9, colsample_bytree=0.8, reg_lambda=1.0, random_state=SEED,
        enable_categorical=True, tree_method="hist", eval_metric="aucpr",
        early_stopping_rounds=25, n_jobs=2)
    xg.fit(dtr, y_tr, eval_set=[(dva, y_va)], verbose=False)
    record("xgboost", xg.predict_proba(dva)[:, 1], xg.predict_proba(dte)[:, 1],
           time.time() - t0)

    # ---- LightGBM -------------------------------------------------------
    import lightgbm as lgb
    t0 = time.time()
    lg = lgb.LGBMClassifier(
        n_estimators=400, learning_rate=0.06, num_leaves=31, min_child_samples=40,
        subsample=0.9, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
        random_state=SEED, n_jobs=2, verbose=-1)
    lg.fit(Xtr, y_tr, eval_set=[(Xva, y_va)], eval_metric="average_precision",
           categorical_feature=cat_idx,
           callbacks=[lgb.early_stopping(25, verbose=False)])
    record("lightgbm", lg.predict_proba(Xva)[:, 1], lg.predict_proba(Xte)[:, 1],
           time.time() - t0)

    # ---- random forest --------------------------------------------------
    # No native missing-value handling, so it alone needs imputation. That is
    # a real disadvantage of the algorithm here, not a handicap imposed on it:
    # several features are 10-47% missing and "unknown" is meaningful.
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.impute import SimpleImputer
    imp = SimpleImputer(strategy="median").fit(Xtr)
    t0 = time.time()
    rf = RandomForestClassifier(n_estimators=400, min_samples_leaf=10, max_features="sqrt",
                                n_jobs=2, random_state=SEED)
    rf.fit(imp.transform(Xtr), y_tr)
    record("random forest", rf.predict_proba(imp.transform(Xva))[:, 1],
           rf.predict_proba(imp.transform(Xte))[:, 1], time.time() - t0)

    # ---- linear ---------------------------------------------------------
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    sc = StandardScaler().fit(imp.transform(Xtr))
    t0 = time.time()
    lr = LogisticRegression(max_iter=2000, random_state=SEED)
    lr.fit(sc.transform(imp.transform(Xtr)), y_tr)
    record("logreg", lr.predict_proba(sc.transform(imp.transform(Xva)))[:, 1],
           lr.predict_proba(sc.transform(imp.transform(Xte)))[:, 1], time.time() - t0)

    # ---- ensemble of the three boosters ---------------------------------
    # Average the RAW probabilities, then calibrate the average on valid, so
    # the ensemble goes through the identical pipeline as every other
    # candidate and comes out with a real probability.
    #
    # An earlier version averaged test-set RANKS instead. That scored higher
    # but was not deployable: a rank depends on the whole test set, so the
    # ensemble could not score one incoming PR, and the result borrowed
    # information from the test distribution. It also left ECE at 0.40,
    # because a mean rank is not a probability.
    def ens(name, members, secs=0.0):
        record(name,
               np.mean([raw[m][0] for m in members], axis=0),
               np.mean([raw[m][1] for m in members], axis=0),
               secs)

    trio = ["histgb (current)", "xgboost", "lightgbm"]
    ens("ensemble (3 boosters)", trio, sum(timings[m] for m in trio))

    # ---- the other question: more FEATURES, same learner ----------------
    if use_text:
        print("\n  now the other question: does giving the model the PR's WORDS help?")
        from scipy.sparse import csr_matrix, hstack
        from sklearn.feature_extraction.text import TfidfVectorizer
        txt = fetch_text(df.id.to_numpy())
        text_all = df.id.map(txt.text).fillna("").to_numpy()
        tv = TfidfVectorizer(max_features=20000, ngram_range=(1, 2), min_df=5,
                             strip_accents="unicode", lowercase=True,
                             sublinear_tf=True)
        Ttr = tv.fit_transform(text_all[tr])
        Tva, Tte = tv.transform(text_all[va]), tv.transform(text_all[te])
        print(f"  tfidf       {Ttr.shape[1]:,} terms, {Ttr.nnz / Ttr.shape[0]:.0f} per PR")

        # Sparse text beside the dense 39. LightGBM takes CSR directly, so the
        # text needs no dimensionality reduction and nothing is thrown away.
        def join(T, X):
            return hstack([T, csr_matrix(np.nan_to_num(X, nan=-1.0))], format="csr")
        Jtr, Jva, Jte = join(Ttr, Xtr), join(Tva, Xva), join(Tte, Xte)
        t0 = time.time()
        lgt = lgb.LGBMClassifier(n_estimators=600, learning_rate=0.06, num_leaves=31,
                                 min_child_samples=40, colsample_bytree=0.6,
                                 reg_lambda=1.0, random_state=SEED, n_jobs=2, verbose=-1)
        lgt.fit(Jtr, y_tr, eval_set=[(Jva, y_va)], eval_metric="average_precision",
                callbacks=[lgb.early_stopping(30, verbose=False)])
        record("lightgbm + words", lgt.predict_proba(Jva)[:, 1],
               lgt.predict_proba(Jte)[:, 1], time.time() - t0)

        t0 = time.time()
        lrt = LogisticRegression(max_iter=3000, C=1.0, random_state=SEED)
        lrt.fit(Jtr, y_tr)
        record("logreg + words", lrt.predict_proba(Jva)[:, 1],
               lrt.predict_proba(Jte)[:, 1], time.time() - t0)

        ens("ensemble + words", trio + ["lightgbm + words"])

    # ---- bootstrap: is any of this real? --------------------------------
    print(f"\n  bootstrapping {N_BOOT:,} resamples of the test set...")
    rng = np.random.default_rng(SEED)
    n = len(y_te)
    idx = rng.integers(0, n, size=(N_BOOT, n))
    from sklearn.metrics import average_precision_score
    boot = {}
    for name, p in preds.items():
        vals = np.empty(N_BOOT)
        for b in range(N_BOOT):
            i = idx[b]
            yb = y_te[i]
            # A resample with one class has no PR-AUC; with 1,650 positives in
            # 16,762 rows this effectively never happens, but guard anyway.
            vals[b] = average_precision_score(yb, p[i]) if yb.sum() and yb.sum() < len(yb) else np.nan
        boot[name] = vals

    ref = "histgb (current)"
    rows = []
    for name, p in preds.items():
        v = boot[name][~np.isnan(boot[name])]
        s = metrics.score(y_te, p)
        d = boot[name] - boot[ref]           # paired: same resample for both
        d = d[~np.isnan(d)]
        rows.append({
            "model": name, "pr_auc": round(s["pr_auc"], 4),
            "ci_lo": round(float(np.percentile(v, 2.5)), 4),
            "ci_hi": round(float(np.percentile(v, 97.5)), 4),
            "roc_auc": round(s["roc_auc"], 4),
            "recall_at_20": round(s["recall_at_20"], 4),
            "ece": round(s["ece"], 4),
            "vs_ref": round(float(np.mean(d)), 4),
            "vs_ref_lo": round(float(np.percentile(d, 2.5)), 4),
            "vs_ref_hi": round(float(np.percentile(d, 97.5)), 4),
            "beats_ref_in_pct_of_resamples": round(float((d > 0).mean() * 100), 1),
            "fit_seconds": round(timings.get(name, 0.0), 1),
        })
    rows.sort(key=lambda r: -r["pr_auc"])

    print(f"\n  {'model':<22} {'PR-AUC':>7} {'95% CI':>17} {'rec@20%':>8} "
          f"{'ECE':>7} {'vs current':>22} {'wins':>6}")
    for r in rows:
        tag = "" if r["model"] == ref else (
            "  SIGNIFICANT" if r["vs_ref_lo"] > 0 else
            ("  significantly worse" if r["vs_ref_hi"] < 0 else "  not distinguishable"))
        print(f"  {r['model']:<22} {r['pr_auc']:>7.4f} "
              f"[{r['ci_lo']:.4f}, {r['ci_hi']:.4f}] {r['recall_at_20']:>8.1%} "
              f"{r['ece']:>7.4f} {r['vs_ref']:>+8.4f} "
              f"[{r['vs_ref_lo']:+.4f},{r['vs_ref_hi']:+.4f}]"
              f"{r['beats_ref_in_pct_of_resamples']:>6.0f}%{tag}")

    (OUT / "choose_algorithm.json").write_text(json.dumps({
        "pin": config.revision(), "label": "strict", "population": "reviewed",
        "split": meta, "n_test": int(n), "base_rate": round(float(y_te.mean()), 4),
        "n_bootstrap": N_BOOT, "reference": ref, "results": rows,
    }, indent=2), encoding="utf-8")
    print(f"\n  wrote {OUT / 'bakeoff.json'}")
    print("\n  'vs current' is a PAIRED bootstrap difference: the same resampled rows")
    print("  scored by both models. A CI that straddles zero means the two models are")
    print("  not distinguishable on this test set, whatever their point estimates say.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-text", action="store_true", help="skip the TF-IDF candidates")
    a = ap.parse_args()
    main(not a.no_text)
