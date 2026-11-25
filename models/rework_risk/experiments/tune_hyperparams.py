"""Try specific improvements to the LightGBM + words model, keep only what wins.

Each variant changes ONE thing against the reference, is calibrated the same
way on the same validation slice, and is compared with a paired bootstrap. A
variant whose confidence interval crosses zero is not adopted, however good its
point estimate looks -- that is how a model quietly gets tuned on its own test
set.

Memory discipline matters more than speed here. The first version of this
script built four TF-IDF matrices and two dense copies and held them all at
once; on a machine with 7.7 GB it reached 3.4 GB resident with 0.3 GB free and
stopped making progress. So each variant now builds the blocks it needs, is
scored, and frees them again, and every variant's result is written to disk as
soon as it exists.

  uv run rework_risk/experiments/tune_hyperparams.py
"""
from __future__ import annotations

import gc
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
OUT = HERE / "outputs" / "tune_hyperparams"
SEED = 7
N_BOOT = 2000

# Families that measured at or below zero permutation importance: shuffling
# Timing cost +0.0004 and shuffling Issues made the model slightly BETTER.
NOISE = ("f_open_hour_utc", "f_open_dow", "f_open_weekend",
         "f_linked_issues", "f_issue_body_chars", "f_issue_title_chars",
         "f_oldest_issue_age_days")

BASE = dict(n_estimators=600, learning_rate=0.06, num_leaves=31,
            min_child_samples=40, colsample_bytree=0.6, reg_lambda=1.0,
            random_state=SEED, n_jobs=2, verbose=-1)
BIG = dict(BASE, n_estimators=1500, learning_rate=0.035, num_leaves=63,
           min_child_samples=25, colsample_bytree=0.4, reg_lambda=5.0,
           subsample=0.85, subsample_freq=1)


def main() -> None:
    config.banner("rework risk -- tuning the LightGBM + words model")
    OUT.mkdir(parents=True, exist_ok=True)
    say = lambda *a: print(*a, flush=True)

    import lightgbm as lgb
    from scipy.sparse import csr_matrix, hstack
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.isotonic import IsotonicRegression
    from sklearn.preprocessing import OrdinalEncoder

    df = _train.load("strict", "reviewed", 14.0)
    feature_cols = [c for c in df.columns if c.startswith(("f_", "s_", "c_"))]
    cat_cols = [c for c in feature_cols if c.startswith("c_")]
    for c in cat_cols:
        df[c] = df[c].astype("object").where(df[c].notna(), "<none>").astype(str)

    split, meta = splits.time_split(df.created_ts)
    tr, va, te = ((split == k).to_numpy() for k in ("train", "valid", "test"))
    y_tr, y_va, y_te = df.y[tr].to_numpy(), df.y[va].to_numpy(), df.y[te].to_numpy()
    say(f"  sizes       train {tr.sum():,} / valid {va.sum():,} / test {te.sum():,}")
    say(f"  test base   {y_te.mean():.2%}  ({y_te.sum():,} sent back)")
    say(f"  features    {len(feature_cols)} dense ({len(cat_cols)} categorical)\n")

    text = df.id.map(pd.read_parquet(HERE / "data" / "text.parquet")
                     .set_index("id").text).fillna("").to_numpy()

    enc = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan,
                         encoded_missing_value=np.nan).fit(df[tr][cat_cols])

    def dense(cols):
        """Sparse copy of the dense block; -1 marks missing, as in the bake-off."""
        num = [c for c in cols if c not in cat_cols]
        return {k: csr_matrix(np.nan_to_num(
                    np.hstack([enc.transform(df[m][cat_cols]),
                               df[m][num].to_numpy(dtype=float)]), nan=-1.0))
                for k, m in (("tr", tr), ("va", va), ("te", te))}

    def vec(corpus, **kw):
        v = TfidfVectorizer(strip_accents="unicode", lowercase=True,
                            sublinear_tf=True, **kw)
        return {"tr": v.fit_transform(corpus[tr]), "va": v.transform(corpus[va]),
                "te": v.transform(corpus[te]), "n": len(v.vocabulary_)}

    def titles():
        return np.array([t.split(" || ", 1)[0] for t in text])

    def bodies():
        return np.array([t.split(" || ", 1)[1] if " || " in t else "" for t in text])

    # The word block is wanted by almost every variant and costs ~40s, so it is
    # built once. Everything else is built per variant and freed.
    say("  vectorising the shared word block...")
    t0 = time.time()
    WORDS = vec(text, max_features=20000, ngram_range=(1, 2), min_df=5)
    say(f"    {WORDS['n']:,} terms, {WORDS['tr'].nnz / tr.sum():.0f} per PR"
        f"   ({time.time() - t0:.0f}s)\n")

    # name -> (block builder, lightgbm params). Builders return a list of
    # blocks; each is called only when that variant runs.
    VARIANTS = {
        "dense only (no words)":     (lambda: [dense(feature_cols)], BASE),
        "REFERENCE  dense + words":  (lambda: [dense(feature_cols), WORDS], BASE),
        "drop noise features":       (lambda: [dense([c for c in feature_cols
                                                      if c not in NOISE]), WORDS], BASE),
        "+ title char n-grams":      (lambda: [dense(feature_cols), WORDS,
                                               vec(titles(), analyzer="char_wb",
                                                   ngram_range=(3, 5), max_features=8000,
                                                   min_df=10)], BASE),
        "+ title/body separate":     (lambda: [dense(feature_cols),
                                               vec(titles(), max_features=6000,
                                                   ngram_range=(1, 2), min_df=5),
                                               vec(bodies(), max_features=20000,
                                                   ngram_range=(1, 2), min_df=5)], BASE),
        "+ more capacity":           (lambda: [dense(feature_cols), WORDS], BIG),
        "noise+chars+capacity":      (lambda: [dense([c for c in feature_cols
                                                      if c not in NOISE]), WORDS,
                                               vec(titles(), analyzer="char_wb",
                                                   ngram_range=(3, 5), max_features=8000,
                                                   min_df=10)], BIG),
    }

    preds: dict[str, np.ndarray] = {}
    info: dict[str, dict] = {}
    for name, (build, params) in VARIANTS.items():
        t0 = time.time()
        blocks = build()
        X = {k: hstack([b[k] for b in blocks], format="csr") for k in ("tr", "va", "te")}
        del blocks
        gc.collect()
        m = lgb.LGBMClassifier(**params)
        m.fit(X["tr"], y_tr, eval_set=[(X["va"], y_va)],
              eval_metric="average_precision",
              callbacks=[lgb.early_stopping(40, verbose=False)])
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
        iso.fit(m.predict_proba(X["va"])[:, 1], y_va)
        preds[name] = iso.predict(m.predict_proba(X["te"])[:, 1])
        s = metrics.score(y_te, preds[name])
        info[name] = {"cols": int(X["tr"].shape[1]),
                      "trees": int(m.best_iteration_ or params["n_estimators"]),
                      "secs": round(time.time() - t0, 1)}
        say(f"  {name:<28} {info[name]['cols']:>6} cols  PR-AUC {s['pr_auc']:.4f}  "
            f"rec@20% {s['recall_at_20']:.1%}  ECE {s['ece']:.4f}  "
            f"{info[name]['trees']:>4} trees  {info[name]['secs']:>5.0f}s")
        # Free before the next variant, and checkpoint so a kill loses nothing.
        del X, m, iso
        gc.collect()
        np.save(OUT / "preds.npy", np.vstack([preds[k] for k in preds]))
        (OUT / "partial.json").write_text(json.dumps(
            {"order": list(preds), "info": info}, indent=2), encoding="utf-8")

    # ---- paired bootstrap against the reference -------------------------
    ref = "REFERENCE  dense + words"
    say(f"\n  bootstrapping {N_BOOT:,} resamples...")
    from sklearn.metrics import average_precision_score
    rng = np.random.default_rng(SEED)
    boot = {k: np.empty(N_BOOT) for k in preds}
    for b in range(N_BOOT):
        i = rng.integers(0, len(y_te), len(y_te))
        yb = y_te[i]
        for k, p in preds.items():
            boot[k][b] = average_precision_score(yb, p[i])

    rows = []
    for name, p in preds.items():
        s = metrics.score(y_te, p)
        d = boot[name] - boot[ref]
        rows.append({"variant": name, "pr_auc": round(s["pr_auc"], 4),
                     "ci_lo": round(float(np.percentile(boot[name], 2.5)), 4),
                     "ci_hi": round(float(np.percentile(boot[name], 97.5)), 4),
                     "roc_auc": round(s["roc_auc"], 4),
                     "recall_at_20": round(s["recall_at_20"], 4),
                     "ece": round(s["ece"], 4), **info[name],
                     "vs_ref": round(float(d.mean()), 4),
                     "vs_ref_lo": round(float(np.percentile(d, 2.5)), 4),
                     "vs_ref_hi": round(float(np.percentile(d, 97.5)), 4)})
    rows.sort(key=lambda r: -r["pr_auc"])

    say(f"\n  {'variant':<28} {'PR-AUC':>7} {'95% CI':>18} {'rec@20%':>8} {'ECE':>7}"
        f" {'vs reference':>24}")
    for r in rows:
        v = ("reference" if r["variant"] == ref else
             "ADOPT" if r["vs_ref_lo"] > 0 else
             "reject (worse)" if r["vs_ref_hi"] < 0 else "reject (no evidence)")
        say(f"  {r['variant']:<28} {r['pr_auc']:>7.4f} [{r['ci_lo']:.4f},{r['ci_hi']:.4f}]"
            f" {r['recall_at_20']:>8.1%} {r['ece']:>7.4f}  {r['vs_ref']:>+7.4f}"
            f" [{r['vs_ref_lo']:+.4f},{r['vs_ref_hi']:+.4f}]  {v}")

    (OUT / "tune_hyperparams.json").write_text(json.dumps(
        {"pin": config.revision(), "split": meta, "n_test": int(len(y_te)),
         "base_rate": round(float(y_te.mean()), 4), "reference": ref,
         "n_bootstrap": N_BOOT, "results": rows}, indent=2), encoding="utf-8")
    say(f"\n  wrote {OUT / 'tune.json'}")


if __name__ == "__main__":
    main()
