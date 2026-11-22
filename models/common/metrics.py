"""Scoring every model reports, in the order of how much it matters here.

PR-AUC leads, not ROC-AUC. These labels are rare -- roughly 3% of all PRs and
7% of reviewed ones -- and on a rare positive, ROC-AUC is dominated by how
well the model orders the overwhelming negative class, which nobody acts on.
PR-AUC and recall@k describe what the tool would actually do: put the PRs a
human should look at first on top of the list.

Calibration is reported because the product claim is a probability. A model
can rank perfectly and still say "80%" about things that happen 20% of the
time, and a reviewer who is told 80% will act on it.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score


def recall_at_k(y: np.ndarray, p: np.ndarray, k: float) -> float:
    """Share of all positives caught in the top k fraction by predicted risk.

    This is the number to quote to a reviewer: "look at the top 20% this flags
    and you see X% of the PRs that get sent back."
    """
    n = max(1, int(round(len(p) * k)))
    order = np.argsort(-p, kind="stable")[:n]
    total = y.sum()
    return float(y[order].sum() / total) if total else float("nan")


def precision_at_k(y: np.ndarray, p: np.ndarray, k: float) -> float:
    n = max(1, int(round(len(p) * k)))
    order = np.argsort(-p, kind="stable")[:n]
    return float(y[order].mean())


def calibration_bins(y: np.ndarray, p: np.ndarray, bins: int = 10) -> pd.DataFrame:
    """Predicted vs observed rate, in equal-count bins.

    Equal-count, not equal-width: with a rare positive almost every
    prediction sits in the lowest width-bin and the curve shows nothing.
    """
    df = pd.DataFrame({"y": y, "p": p})
    df["bin"] = pd.qcut(df.p.rank(method="first"), bins, labels=False)
    g = df.groupby("bin").agg(n=("y", "size"), predicted=("p", "mean"), observed=("y", "mean"))
    return g.reset_index()


def expected_calibration_error(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    g = calibration_bins(y, p, bins)
    return float((g.n / g.n.sum() * (g.predicted - g.observed).abs()).sum())


def score(y, p, label: str = "") -> dict:
    """Every metric for one model on one split."""
    y = np.asarray(y).astype(int)
    p = np.asarray(p, dtype=float)
    pos = int(y.sum())
    out = {"model": label, "n": int(len(y)), "positives": pos,
           "base_rate": float(y.mean()) if len(y) else float("nan")}
    # A split with one class gives no ranking metric. Say so rather than
    # letting sklearn raise and lose the rest of the report.
    if pos == 0 or pos == len(y):
        out.update(pr_auc=float("nan"), roc_auc=float("nan"), brier=float("nan"),
                   ece=float("nan"), recall_at_10=float("nan"), recall_at_20=float("nan"),
                   precision_at_20=float("nan"), lift_at_20=float("nan"),
                   note="single-class split; ranking metrics undefined")
        return out
    base = float(y.mean())
    out.update(
        pr_auc=float(average_precision_score(y, p)),
        roc_auc=float(roc_auc_score(y, p)),
        brier=float(brier_score_loss(y, p)),
        ece=expected_calibration_error(y, p),
        recall_at_10=recall_at_k(y, p, 0.10),
        recall_at_20=recall_at_k(y, p, 0.20),
        precision_at_20=precision_at_k(y, p, 0.20),
    )
    # PR-AUC has no fixed floor -- a useless model scores the base rate, so
    # "0.18" is good at a 3% base rate and bad at a 30% one. Carry the ratio
    # so the number can be read without looking anything up.
    out["pr_auc_lift"] = out["pr_auc"] / base if base else float("nan")
    out["lift_at_20"] = out["precision_at_20"] / base if base else float("nan")
    return out


def table(rows: list[dict]) -> str:
    """Markdown table, models as rows. Goes straight into the thesis."""
    cols = [("model", "model", "{}"), ("n", "n", "{:,}"), ("base_rate", "base", "{:.2%}"),
            ("pr_auc", "PR-AUC", "{:.4f}"), ("pr_auc_lift", "vs base", "{:.1f}x"),
            ("roc_auc", "ROC-AUC", "{:.4f}"), ("brier", "Brier", "{:.4f}"),
            ("ece", "ECE", "{:.4f}"), ("recall_at_10", "rec@10%", "{:.1%}"),
            ("recall_at_20", "rec@20%", "{:.1%}"), ("lift_at_20", "lift@20%", "{:.1f}x")]
    head = "| " + " | ".join(c[1] for c in cols) + " |"
    rule = "|" + "|".join("---" for _ in cols) + "|"
    body = []
    for r in rows:
        cells = []
        for key, _, fmt in cols:
            v = r.get(key)
            cells.append("-" if v is None or (isinstance(v, float) and np.isnan(v)) else fmt.format(v))
        body.append("| " + " | ".join(cells) + " |")
    return "\n".join([head, rule, *body])


def save(rows: list[dict], out_dir: Path, name: str, extra: dict | None = None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"metrics": rows, **(extra or {})}
    (out_dir / f"{name}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out_dir / f"{name}.md").write_text(table(rows) + "\n", encoding="utf-8")
