"""Train rework-risk models and write test-set predictions.

One run covers all three split schemes, because a result from only one of them
is not reportable. Four models are fitted so that every number has something
to be compared against:

  base      the training base rate, predicted for everyone. Scores 1.0x lift
            by construction. It exists so no table can show a bare PR-AUC and
            imply it is good.
  size      PR size alone. The project's binding baseline -- prior
            review-effort work reached AUC 0.933 on size, so a model that
            does not beat it has demonstrated nothing. SKIPPED, loudly, when
            pr_commit_size has not been pulled.
  logreg    all features, linear. Interpretable, and a strong linear baseline
            is the honest floor for a gradient-boosted claim.
  histgb    all features, gradient-boosted trees. The candidate.

Probabilities are calibrated on the validation split with isotonic
regression, never on the training data (a tree ensemble is near-perfect on
its own training rows, so the calibrator would learn nothing) and never on
test. The product claim is a probability, so an uncalibrated score is not a
finished model.

  uv run rework_risk/train.py
  uv run rework_risk/train.py --label broad --population all
"""
from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from aidev_common import config, metrics, splits

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUTPUTS = HERE / "outputs"

SEED = 7


def load(label: str, population: str, min_obs_days: float) -> pd.DataFrame:
    for f in (DATA / "labels.parquet", DATA / "features.parquet"):
        if not f.exists():
            raise SystemExit(f"missing {f}\n  run:  uv run rework_risk/labels.py "
                             f"&& uv run rework_risk/features.py")
    lab = pd.read_parquet(DATA / "labels.parquet")
    fea = pd.read_parquet(DATA / "features.parquet")
    df = lab.merge(fea.drop(columns=["repo_id", "agent", "author", "created_ts"]), on="id", how="inner")
    if len(df) != len(lab):
        raise SystemExit(f"join lost rows: {len(lab):,} labels -> {len(df):,}; "
                         f"labels and features are out of sync, rebuild both")

    # The PR's own words. Measured to be worth more than any change of
    # algorithm: +0.0246 PR-AUC against +0.006 for XGBoost, both against the
    # same paired bootstrap. Optional so the pipeline still runs if the text
    # file has not been built.
    tpath = DATA / "text.parquet"
    if tpath.exists():
        txt = pd.read_parquet(tpath).set_index("id")
        df["text"] = df.id.map(txt.text).fillna("")
        del txt
    else:
        df["text"] = ""
        print(f"  NOTE  {tpath.name} missing, so the primary model loses the text "
              f"features; rebuild with:  uv run rework_risk/features.py")

    col = f"label_{label}"
    if df[col].isna().all():
        raise SystemExit(
            f"the {label} label is empty.\n"
            f"  it needs pr_timeline:  cd ../dataset && uv run src/pull.py --only pr_timeline\n"
            f"  then rebuild:          uv run rework_risk/labels.py"
        )
    df["y"] = df[col].fillna(False).astype(int)

    n0 = len(df)
    if population == "reviewed":
        # The default, and the defensible one. A PR nobody reviewed is not a
        # PR that passed review -- it is a PR with no outcome recorded. Taking
        # it as a negative is the same error as reading `bug_6m = 0` as "no
        # bug", which this project has already written down as a limitation.
        df = df[df.reviewed_by_human]
    print(f"  population  {population:<9} {len(df):>8,} PRs  (from {n0:,})")

    # Censoring. A PR opened a week before the dataset ends had a week in
    # which to be sent back; the model is asked to predict an outcome that may
    # not have happened yet.
    obs = df["observation_days"].astype(float)
    dropped = int((obs < min_obs_days).sum())
    df = df[obs >= min_obs_days]
    print(f"  censoring   >= {min_obs_days:g}d observed, dropped {dropped:,} "
          f"({dropped / max(n0, 1):.1%} of all)")
    # Open PRs are a second kind of censoring: still open means not yet sent
    # back, which is not the same as never sent back.
    still_open = int(df.closed_ts.isna().sum())
    print(f"  still open  {still_open:,} kept -- 'not sent back yet' is not 'not sent back'")
    print(f"  label       {label:<9} {int(df.y.sum()):>8,} positive  {df.y.mean():.2%}")
    return df.reset_index(drop=True)


def build_models(feature_cols: list[str], cat_cols: list[str], have_size: bool,
                 have_text: bool = False):
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

    num_cols = [c for c in feature_cols if c not in cat_cols]

    # Trees: ordinal-encode the categories and tell the model they are
    # categorical. 195 languages one-hot would be 195 near-empty columns.
    # NaN, not -1, for an unseen category. HistGradientBoosting requires
    # categorical codes to be non-negative integers below max_bins, so -1
    # would be rejected outright; NaN is its native "missing", which is the
    # right meaning for a language or an agent the training split never saw.
    # The held-out-agent split produces exactly that on every fold.
    tree_pre = ColumnTransformer(
        [("cat", OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan,
                                encoded_missing_value=np.nan), cat_cols),
         ("num", "passthrough", num_cols)],
        remainder="drop", verbose_feature_names_out=False)
    histgb = Pipeline([
        ("pre", tree_pre),
        ("clf", HistGradientBoostingClassifier(
            random_state=SEED, max_iter=400, learning_rate=0.06,
            max_leaf_nodes=31, min_samples_leaf=40, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.1, n_iter_no_change=25,
            categorical_features=list(range(len(cat_cols)))))])

    # Linear: one-hot with a frequency floor, median imputation, scaling.
    # min_frequency collapses the long tail of languages into one column
    # instead of 195 coefficients fitted on a handful of rows each.
    lin_pre = ColumnTransformer(
        [("cat", OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=200,
                               sparse_output=False), cat_cols),
         ("num", Pipeline([("imp", SimpleImputer(strategy="median")),
                           ("sc", StandardScaler())]), num_cols)],
        remainder="drop", verbose_feature_names_out=False)
    logreg = Pipeline([
        ("pre", lin_pre),
        ("clf", LogisticRegression(max_iter=2000, C=1.0, random_state=SEED))])

    models = {"logreg": logreg, "histgb": histgb}

    # ---- the primary model: LightGBM over the dense features AND the words --
    # Chosen by measurement, not preference. Against the same split and the
    # same paired bootstrap over 2,000 resamples:
    #
    #   lightgbm + words   0.2815  +0.0246 [+0.0122, +0.0376]  adopted
    #   random forest      0.2640  +0.0069 [-0.0028, +0.0172]  noise
    #   lightgbm (dense)   0.2631  +0.0061 [-0.0018, +0.0143]  noise
    #   xgboost            0.2629  +0.0062 [-0.0023, +0.0146]  noise
    #   histgb (dense)     0.2571   reference
    #
    # So the win is the text, not the library. LightGBM earns its place by
    # taking a sparse matrix directly, which lets the 20,000 TF-IDF columns sit
    # beside the dense features with nothing thrown away -- and it fits in a
    # quarter of HistGradientBoosting's time.
    if have_text:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.preprocessing import FunctionTransformer

        # -1 for missing, not NaN: the dense block is hstacked into a sparse
        # matrix beside the text, and a sentinel keeps "unknown" distinct from
        # a true zero without relying on sparse NaN semantics. This is the
        # exact encoding the measurement above was made with.
        fill = FunctionTransformer(
            lambda a: np.nan_to_num(np.asarray(a, dtype=float), nan=-1.0),
            feature_names_out="one-to-one")
        text_pre = ColumnTransformer(
            [("txt", TfidfVectorizer(max_features=20000, ngram_range=(1, 2), min_df=5,
                                     strip_accents="unicode", lowercase=True,
                                     sublinear_tf=True), "text"),
             ("cat", Pipeline([("ord", OrdinalEncoder(handle_unknown="use_encoded_value",
                                                      unknown_value=np.nan,
                                                      encoded_missing_value=np.nan)),
                               ("fill", fill)]), cat_cols),
             ("num", fill, num_cols)],
            remainder="drop", sparse_threshold=1.0)
        # Capacity settings from rework_risk/tune.py. Seven variants were tried
        # and this is the ONLY one whose paired-bootstrap interval cleared zero
        # on its own: +0.0073 [+0.0006, +0.0140] against the 600-tree/31-leaf
        # default.
        #
        # A combination that also dropped the low-importance features and added
        # title character n-grams scored higher still (0.2962 against 0.2928),
        # but tested directly against this config it came to +0.0034
        # [-0.0027, +0.0099] -- indistinguishable, at 2.7x the training time.
        # Both of those components measured as no-evidence individually, so
        # taking the bundle because it topped the table is precisely the
        # test-set overfitting the bootstrap is there to prevent.
        import lightgbm as lgb
        models["lgbm_words"] = Pipeline([
            ("pre", text_pre),
            ("clf", lgb.LGBMClassifier(
                n_estimators=1500, learning_rate=0.035, num_leaves=63,
                min_child_samples=25, colsample_bytree=0.4, reg_lambda=5.0,
                subsample=0.85, subsample_freq=1,
                random_state=SEED, n_jobs=2, verbose=-1))])

    if have_size:
        # x_, not f_: these cover the PR's whole history because AIDev has no
        # commit timestamps, so the baseline sees post-review commits that the
        # candidate model is not allowed to see. Deliberate -- see README.
        size_cols = ["x_churn_total", "x_file_touches_total", "x_commits_total"]
        models["size"] = Pipeline([
            ("pre", ColumnTransformer([("num", Pipeline([
                ("imp", SimpleImputer(strategy="median")),
                ("sc", StandardScaler())]), size_cols)], remainder="drop")),
            ("clf", LogisticRegression(max_iter=1000, random_state=SEED))])
    return models


def fit_predict(models: dict, df: pd.DataFrame, split: pd.Series) -> dict:
    """Fit on train, calibrate on valid, predict test. Returns name -> p_test."""
    from sklearn.isotonic import IsotonicRegression

    tr, va, te = (split == splits.TRAIN), (split == splits.VALID), (split == splits.TEST)
    y_tr = df.y[tr].to_numpy()
    preds = {}

    # The reference everything is read against.
    preds["base"] = np.full(int(te.sum()), float(y_tr.mean()))

    for name, model in models.items():
        t0 = time.time()
        clf = model.named_steps["clf"] if hasattr(model, "named_steps") else model
        # Detect LightGBM by its class, NOT by hasattr(clf, "best_iteration_").
        # That attribute is a property raising NotFittedError before the model
        # is fitted, so hasattr() returns False and the check silently never
        # matches. It cost a 35-minute run that built all 1,500 trees with no
        # early stopping and scored 0.2605 instead of 0.2928.
        if type(clf).__module__.split(".")[0] == "lightgbm":
            # LightGBM needs early stopping or 1,500 trees all get built, which
            # both overfits and wastes minutes. A Pipeline cannot forward an
            # eval_set, because that set has to be transformed first -- so the
            # preprocessor is fitted, both splits are transformed, and only
            # then is the classifier fitted with its stopping set. This is the
            # same two-stage fit the tuning run measured.
            import lightgbm as lgb
            pre = model.named_steps["pre"]
            Xtr = pre.fit_transform(df[tr], y_tr)
            Xva = pre.transform(df[va])
            clf.fit(Xtr, y_tr, eval_set=[(Xva, df.y[va].to_numpy())],
                    eval_metric="average_precision",
                    callbacks=[lgb.early_stopping(40, verbose=False)])
            # Free each matrix as soon as it is finished with, rather than
            # holding train, valid and test alive together. The 20,000 TF-IDF
            # columns make each one large, and this run has already been
            # killed once for system memory pressure on a 7.7 GB machine.
            del Xtr
            gc.collect()
            p_va = clf.predict_proba(Xva)[:, 1]
            del Xva
            gc.collect()
            Xte = pre.transform(df[te])
            p_te = clf.predict_proba(Xte)[:, 1]
            del Xte
            gc.collect()
        else:
            model.fit(df[tr], y_tr)
            p_va = model.predict_proba(df[va])[:, 1]
            p_te = model.predict_proba(df[te])[:, 1]
        # Isotonic on the validation split only. out_of_bounds="clip" keeps
        # test scores outside the validation range from becoming NaN.
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
        iso.fit(p_va, df.y[va].to_numpy())
        # Keep the shown probability away from 0% and 100%. Isotonic's end
        # bins are flat, so without this it emitted exactly 0.0% for 386 test
        # PRs -- one of which WAS sent back -- and exactly 100% for 5, on the
        # strength of 5 validation PRs. Neither claim is supportable, and a
        # reviewer told "0%" reads it as "cannot happen".
        #
        # Every clipped PR already shared one isotonic value, so they stay
        # tied: the ranking, PR-AUC and ROC-AUC are untouched. Only the
        # honesty of the displayed number changes.
        preds[name] = np.clip(iso.predict(p_te), 0.001, 0.99)
        print(f"    {name:<8} fitted in {time.time() - t0:>6.1f}s")
    return preds


def run(label: str, population: str, min_obs_days: float, schemes: list[str]) -> None:
    config.banner("rework risk -- training")
    print(f"  seed        {SEED}")
    df = load(label, population, min_obs_days)

    feature_cols = [c for c in df.columns if c.startswith(("f_", "s_", "c_"))]
    cat_cols = [c for c in feature_cols if c.startswith("c_")]
    for c in cat_cols:
        df[c] = df[c].astype("object").where(df[c].notna(), "<none>").astype(str)
    have_size = "x_churn_total" in df.columns and df["x_churn_total"].notna().any()
    have_text = bool(df["text"].str.len().gt(0).any())
    print(f"  features    {len(feature_cols)} dense ({len(cat_cols)} categorical)"
          + ("  + the PR text" if have_text else "  (no text)"))
    if not have_size:
        print("  BASELINE MISSING: no PR size on disk, so the binding "
              "'must beat PR size' comparison is NOT in this run")

    out_dir = OUTPUTS / f"{label}_{population}"
    out_dir.mkdir(parents=True, exist_ok=True)
    all_rows: list[dict] = []
    pred_frames: list[pd.DataFrame] = []

    for scheme in schemes:
        if scheme == "time":
            folds = [("time", *splits.time_split(df.created_ts))]
        elif scheme == "org":
            folds = [("org", *splits.org_split(df.org, seed=SEED))]
        elif scheme == "agent":
            folds = [(f"agent-{a}", s, m) for a, s, m in
                     splits.agent_folds(df.agent, df.created_ts)]
        else:
            raise SystemExit(f"unknown split scheme: {scheme}")

        for fold_name, split, meta in folds:
            group = df.org if scheme == "org" else df.agent if scheme == "agent" else None
            if group is not None:
                splits.check_disjoint(split, group, scheme)
            print(f"\n  == {fold_name} ==  {json.dumps(meta)}")
            print(splits.summarise(split, df.y))
            if (split == splits.TEST).sum() == 0 or df.y[split == splits.TRAIN].sum() == 0:
                print("    skipped: empty test split, or no positives to learn from")
                continue

            models = build_models(feature_cols, cat_cols, have_size, have_text)
            preds = fit_predict(models, df, split)

            te = split == splits.TEST
            y_te = df.y[te].to_numpy()
            for name, p in preds.items():
                row = metrics.score(y_te, p, label=name)
                row.update(split=fold_name, scheme=scheme)
                all_rows.append(row)
            pred_frames.append(pd.DataFrame({
                "id": df.id[te].to_numpy(), "repo_id": df.repo_id[te].to_numpy(),
                "agent": df.agent[te].to_numpy(), "org": df.org[te].to_numpy(),
                "created_ts": df.created_ts[te].to_numpy(), "y": y_te,
                "scheme": scheme, "split": fold_name,
                **{f"p_{n}": p for n, p in preds.items()}}))
            print("\n" + metrics.table([r for r in all_rows if r["split"] == fold_name]))

    if not all_rows:
        raise SystemExit("nothing was trained")

    pd.concat(pred_frames, ignore_index=True).to_parquet(out_dir / "predictions.parquet", index=False)
    metrics.save(all_rows, out_dir, "metrics", extra={
        "label": label, "population": population, "seed": SEED,
        "min_observation_days": min_obs_days,
        "pin": config.revision(), "size_baseline_present": bool(have_size),
        "n_features": len(feature_cols), "features": feature_cols})
    print(f"\n  wrote {out_dir / 'metrics.json'}")
    print(f"  wrote {out_dir / 'predictions.parquet'}")
    print("\nnow run:  uv run rework_risk/evaluate.py")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="strict", choices=["strict", "broad"])
    ap.add_argument("--population", default="reviewed", choices=["reviewed", "all"],
                    help="negative class: PRs a human reviewed (default) or every PR")
    ap.add_argument("--min-observation-days", type=float, default=14.0,
                    help="drop PRs opened fewer than this many days before the data cutoff")
    ap.add_argument("--splits", nargs="*", default=["time", "org", "agent"],
                    choices=["time", "org", "agent"])
    a = ap.parse_args()
    run(a.label, a.population, a.min_observation_days, a.splits)
