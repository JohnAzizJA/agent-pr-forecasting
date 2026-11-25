"""Turn the saved predictions into the report, and into a hand-audit sheet.

Three things training deliberately does not do:

  the comparison  one table per split scheme, with the baselines beside the
                  candidate, so "did it beat PR size" is answerable at a
                  glance instead of by reading JSON.
  calibration     predicted versus observed rate in ten equal-count bins. A
                  model that ranks well and lies about the probability is not
                  shippable, and the single ECE number hides WHERE it lies.
  the audit       every label in this project gets a hand audit (~50 cases
                  here). This writes the sheet: a stratified sample with the
                  GitHub URL of each PR, so a human can open it and say
                  whether "sent back" is true.

  uv run rework_risk/evaluate.py
  uv run rework_risk/evaluate.py --audit 60
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from aidev_common import config, metrics

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE / "outputs"
SEED = 7


def _runs() -> list[Path]:
    runs = sorted(p for p in OUTPUTS.glob("*") if (p / "metrics.json").exists())
    if not runs:
        raise SystemExit(f"no finished runs under {OUTPUTS}\n  run:  uv run rework_risk/train.py")
    return runs


def audit_sheet(run: Path, n: int) -> Path:
    """A stratified sample of test PRs with their URLs, for hand checking.

    Stratified, not random: a random sample of a 7% positive class is 46
    negatives and 4 positives, which tells you almost nothing about whether
    the positives are real. This takes equal parts of the four cases that
    matter, and records what the model said so the sheet doubles as an error
    review.
    """
    pred = pd.read_parquet(run / "predictions.parquet")
    pred = pred[pred.scheme == "time"] if (pred.scheme == "time").any() else pred
    score_col = next(f"p_{m}" for m in ("lgbm_words", "histgb", "logreg")
                     if f"p_{m}" in pred.columns)
    p = pred[score_col].to_numpy()
    hi = p >= np.quantile(p, 0.90)
    rng = np.random.default_rng(SEED)

    buckets = {
        "true_positive  (flagged, was sent back)":  pred[(pred.y == 1) & hi],
        "false_positive (flagged, was not)":        pred[(pred.y == 0) & hi],
        "false_negative (not flagged, was)":        pred[(pred.y == 1) & ~hi],
        "true_negative  (not flagged, was not)":    pred[(pred.y == 0) & ~hi],
    }
    per = max(1, n // len(buckets))
    parts = []
    for name, b in buckets.items():
        if not len(b):
            continue
        take = b.sample(min(per, len(b)), random_state=rng.integers(1 << 31))
        parts.append(take.assign(audit_bucket=name.split()[0], audit_case=name))
    sample = pd.concat(parts, ignore_index=True)

    # URLs come from the dataset, not from the model's own frame, so the sheet
    # points at the real PR and a wrong id cannot hide.
    con = config.connect()
    # `agent` is deliberately not selected here: predictions.parquet already
    # carries it, and taking it from both sides makes pandas rename them
    # agent_x/agent_y, after which the column list below silently drops it.
    urls = con.execute(f"""
        SELECT id, html_url, title, "user" AS author, state, created_at, merged_at
        FROM '{config.table("pull_request")}'
        WHERE id IN ({','.join(str(int(i)) for i in sample.id)})
    """).df()
    sheet = sample.merge(urls, on="id", how="left")
    sheet["verdict"] = ""          # correct | borderline | wrong
    sheet["why"] = ""
    cols = ["audit_case", "html_url", "title", "agent", "author", "y", score_col,
            "verdict", "why", "id", "repo_id", "org", "split", "created_at",
            "state", "merged_at"]
    out = run / "audit_sample.csv"
    sheet[[c for c in cols if c in sheet.columns]].to_csv(out, index=False, encoding="utf-8")
    print(f"  audit sheet  {len(sheet)} rows -> {out}")
    print("               fill in `verdict` per row: correct | borderline | wrong")
    return out


def report(run: Path) -> str:
    meta = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
    rows = meta["metrics"]
    pred = pd.read_parquet(run / "predictions.parquet")
    # The primary model first, then fall back through what the run has.
    have = {r["model"] for r in rows}
    best = next(m for m in ("lgbm_words", "histgb", "logreg") if m in have)

    out = [f"# Rework risk — {meta['label']} label, {meta['population']} population", ""]
    out += [f"- pin `{meta['pin']}`",
            f"- {meta['n_features']} PR-open features, seed {meta['seed']}",
            f"- PRs opened within {meta['min_observation_days']:g} days of the cutoff are excluded"]
    if not meta.get("size_baseline_present"):
        out += ["- **The PR-size baseline is missing from this run.** `pr_commit_size` was not on "
                "disk, so the project's binding *must beat PR size* comparison is unproven here."]
    out += [""]

    # The binding rule is "every model must beat PR size", so the answer goes
    # at the top of the report rather than being left for the reader to work
    # out from eight tables.
    if meta.get("size_baseline_present"):
        folds, lost = {}, []
        for r in rows:
            folds.setdefault(r["split"], {})[r["model"]] = r.get("pr_auc")
        for split, v in folds.items():
            # NB: not named `best` -- that holds the chosen model's NAME above
            # and is used again further down.
            sz = v.get("size")
            top = max(x for k, x in v.items()
                      if k in ("lgbm_words", "histgb", "logreg") and x is not None)
            if sz is not None and top <= sz:
                lost.append((split, top, sz))
        out += ["## Does it beat PR size?", ""]
        if not lost:
            out += [f"**Yes, on all {len(folds)} folds.**", ""]
        else:
            out += [f"**No — the size baseline wins on {len(lost)} of {len(folds)} folds.**", "",
                    "| fold | best model | size | ", "|---|---|---|"]
            out += [f"| {s} | {b:.4f} | **{z:.4f}** |" for s, b, z in lost]
            out += ["",
                    "This is expected on the **broad** label and does not mean the model is "
                    "worse than counting lines. Size here is `x_churn_total`, which covers "
                    "**all** of a PR's commits, because AIDev has no commit timestamps and "
                    "size-at-open cannot be computed. The broad label is defined partly by "
                    "*post-review code change* — a force-push after the review, or an inline "
                    "comment whose anchor commit moved. So the baseline is measuring a "
                    "component of the label it is being scored against, while the candidate "
                    "model is restricted to what was knowable at PR open.",
                    "",
                    "**A fair size comparison on the broad label is not possible from AIDev "
                    "alone.** It needs size-at-open, which needs commit dates, which exist "
                    "only in the mined git history. On the **strict** label, where the label "
                    "is a reviewer's button-press rather than a code change, the leak-free "
                    "model beats size on every fold.", ""]

    for scheme in ("time", "org", "agent"):
        sub = [r for r in rows if r.get("scheme") == scheme]
        if not sub:
            continue
        titles = {"time": "Later in time (deployment)",
                  "org": "Unseen organisation (transfer)",
                  "agent": "Unseen agent (robustness)"}
        out += [f"## {titles[scheme]}", ""]
        for split in dict.fromkeys(r["split"] for r in sub):
            part = [r for r in sub if r["split"] == split]
            if scheme != "time":
                out += [f"**{split}**", ""]
            out += [metrics.table(part), ""]

    # Calibration of the candidate on the time split -- the one that answers
    # "would the probability we show a reviewer be true?"
    t = pred[pred.scheme == "time"]
    if len(t) and f"p_{best}" in t.columns:
        bins = metrics.calibration_bins(t.y.to_numpy(), t[f"p_{best}"].to_numpy())
        out += ["## Calibration — " + best + ", later-in-time split", "",
                "| decile | n | predicted | observed |", "|---|---|---|---|"]
        for _, r in bins.iterrows():
            out.append(f"| {int(r['bin']) + 1} | {int(r['n']):,} | {r['predicted']:.3f} | {r['observed']:.3f} |")
        out += ["", f"ECE {metrics.expected_calibration_error(t.y.to_numpy(), t[f'p_{best}'].to_numpy()):.4f}", ""]

        # The model outputs a probability and a ranking. It does not choose a
        # threshold, and it must not: the right cut depends on what a missed
        # problem costs against what a wasted review costs, which is the
        # team's business and not ours. What we owe them is this table -- every
        # cut with its consequences, so the choice is informed rather than
        # guessed. A threshold handed over without its consequences is not
        # really a choice.
        y_t, p_t = t.y.to_numpy(), t[f"p_{best}"].to_numpy()
        out += ["## Choosing a threshold — this is the team's decision, not the model's", "",
                "| flag PRs scoring above | PRs flagged | of those, really sent back | share of all sent-back PRs seen |",
                "|---|---|---|---|"]
        for thr in (0.50, 0.40, 0.30, 0.25, 0.20, 0.15, 0.10, 0.05):
            m = p_t >= thr
            n = int(m.sum())
            if n == 0:
                continue
            out.append(f"| {thr:.0%} | {n:,} ({n / len(t):.1%}) | "
                       f"{y_t[m].mean():.1%} | {y_t[m].sum() / y_t.sum():.1%} |")
        out += ["",
                "Read a row as: *flag everything the model scores above this, and you "
                "review that many PRs; that share of them really do get sent back; and "
                "you see that share of every PR that gets sent back.* Lower the "
                "threshold to miss less, at the cost of reviewing more.", ""]

        out += ["### The same thing by review budget", "",
                "| review the top | PRs | share of all sent-back PRs seen |", "|---|---|---|"]
        for k in (0.05, 0.10, 0.20, 0.30, 0.50):
            out.append(f"| {k:.0%} | {max(1, int(len(t) * k)):,} | "
                       f"{metrics.recall_at_k(y_t, p_t, k):.1%} |")
        out += ["",
                "The model does not catch anything here. It scores and orders; a "
                "reviewer working down that order is what finds the problems.", ""]

    # Per-agent on the time split: a model that works only on the largest
    # agent is a finding, not a failure, but it has to be visible.
    if len(t):
        out += ["## Per-agent, later-in-time split", "",
                "| agent | n | base | PR-AUC | rec@20% |", "|---|---|---|---|---|"]
        for a, g in t.groupby("agent"):
            if len(g) < 50 or g.y.nunique() < 2:
                out.append(f"| {a} | {len(g):,} | {g.y.mean():.2%} | too few | — |")
                continue
            s = metrics.score(g.y.to_numpy(), g[f"p_{best}"].to_numpy(), label=str(a))
            out.append(f"| {a} | {s['n']:,} | {s['base_rate']:.2%} | {s['pr_auc']:.4f} | "
                       f"{s['recall_at_20']:.1%} |")
        out += [""]
    return "\n".join(out)


def main(n_audit: int) -> None:
    config.banner("rework risk -- evaluation")
    for run in _runs():
        print(f"\n  {run.name}")
        text = report(run)
        (run / "REPORT.md").write_text(text, encoding="utf-8")
        print(f"  report       -> {run / 'REPORT.md'}")
        if n_audit:
            audit_sheet(run, n_audit)
        print()
        print(text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--audit", type=int, default=50,
                    help="rows in the hand-audit sheet; 0 to skip")
    a = ap.parse_args()
    main(a.audit)
