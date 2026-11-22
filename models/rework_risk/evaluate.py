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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config, metrics  # noqa: E402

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
    score_col = "p_histgb" if "p_histgb" in pred.columns else "p_logreg"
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
    urls = con.execute(f"""
        SELECT id, html_url, title, agent, "user" AS author, state, created_at, merged_at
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
    best = "histgb" if any(r["model"] == "histgb" for r in rows) else "logreg"

    out = [f"# Rework risk — {meta['label']} label, {meta['population']} population", ""]
    out += [f"- pin `{meta['pin']}`",
            f"- {meta['n_features']} PR-open features, seed {meta['seed']}",
            f"- PRs opened within {meta['min_observation_days']:g} days of the cutoff are excluded"]
    if not meta.get("size_baseline_present"):
        out += ["- **The PR-size baseline is missing from this run.** `pr_commit_size` was not on "
                "disk, so the project's binding *must beat PR size* comparison is unproven here."]
    out += [""]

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

        out += ["## What a reviewer would see", "",
                "| review the top | PRs | share of sent-back PRs caught |", "|---|---|---|"]
        for k in (0.05, 0.10, 0.20, 0.30, 0.50):
            out.append(f"| {k:.0%} | {max(1, int(len(t) * k)):,} | "
                       f"{metrics.recall_at_k(t.y.to_numpy(), t[f'p_{best}'].to_numpy(), k):.1%} |")
        out += [""]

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
