"""The three split schemes every model in this project must report.

A random split is not offered, on purpose. Pull requests inside one repository
share conventions, reviewers, a CI config and often a template, so a random
split lets the test set learn the answer from its own neighbours and the
resulting number means nothing. The three schemes here each answer a different
question, and a model is only as good as its worst one:

  time   -- can it predict the future from the past?           (deployment)
  org    -- does it work on a project it has never seen?        (transfer)
  agent  -- does it work on an agent it has never seen?         (robustness)

`org`, not `repo`: two repositories under the same owner share maintainers,
house style and review habits, so holding out a repository while training on
its sibling is a milder version of the same leak.
"""
from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

TRAIN, VALID, TEST = "train", "valid", "test"


def _unit_hash(key: str, seed: int) -> float:
    """Deterministic value in [0, 1) -- stable across machines and runs.

    Python's hash() is salted per process, so it would silently reshuffle the
    split between the training run and the evaluation run.
    """
    h = hashlib.md5(f"{seed}:{key}".encode("utf-8")).hexdigest()
    return int(h[:16], 16) / 2 ** 64


def time_split(created_at: pd.Series, valid_frac: float = 0.15,
               test_frac: float = 0.20) -> tuple[pd.Series, dict]:
    """Oldest PRs train, newest test, by quantile of open time.

    Quantiles, not fixed dates: AIDev's PR volume grows steeply over its
    fifteen months, so a calendar midpoint would put a small fraction of the
    data in train.
    """
    t = pd.to_datetime(created_at, utc=True, errors="coerce")
    if t.isna().any():
        raise ValueError(f"{int(t.isna().sum())} rows have no open time; a time split needs one")
    q_valid = t.quantile(1.0 - valid_frac - test_frac)
    q_test = t.quantile(1.0 - test_frac)
    out = pd.Series(TRAIN, index=t.index, dtype=object)
    out[t >= q_valid] = VALID
    out[t >= q_test] = TEST
    return out, {"scheme": "time", "train_end": str(q_valid), "test_start": str(q_test)}


def org_split(org: pd.Series, seed: int = 7, valid_frac: float = 0.15,
              test_frac: float = 0.20) -> tuple[pd.Series, dict]:
    """Whole organisations held out. No org appears in two splits."""
    u = org.fillna("<none>").astype(str).map(lambda k: _unit_hash(k, seed))
    out = pd.Series(TRAIN, index=org.index, dtype=object)
    out[u >= 1.0 - valid_frac - test_frac] = VALID
    out[u >= 1.0 - test_frac] = TEST
    n_org = org.nunique()
    return out, {"scheme": "org", "seed": seed, "orgs": int(n_org),
                 "test_orgs": int(org[out == TEST].nunique())}


def agent_folds(agent: pd.Series, created_at: pd.Series,
                min_test: int = 200) -> list[tuple[str, pd.Series, dict]]:
    """Leave-one-agent-out: train on the others, test on the held-out agent.

    Validation still comes from the newest slice of the training agents, so
    nothing from the held-out agent is seen at any point -- not for early
    stopping, and not for calibration.

    Agents with fewer than `min_test` PRs are skipped: a PR-AUC on a handful
    of rows swings so wildly that reporting it would be misleading, and this
    dataset has one agent two orders of magnitude smaller than the largest.
    """
    t = pd.to_datetime(created_at, utc=True, errors="coerce")
    folds = []
    for a, n in agent.value_counts().items():
        if n < min_test:
            continue
        is_held = agent == a
        out = pd.Series(TRAIN, index=agent.index, dtype=object)
        out[is_held] = TEST
        train_t = t[~is_held]
        cut = train_t.quantile(0.85)
        out[(~is_held) & (t >= cut)] = VALID
        folds.append((str(a), out, {"scheme": "agent", "held_out": str(a), "n_test": int(n)}))
    return folds


def summarise(split: pd.Series, y: pd.Series) -> str:
    """One line per split showing size and positive rate.

    Printed on every run because a split whose test base rate is far from its
    train base rate explains more about a bad result than any metric does.
    """
    lines = []
    for name in (TRAIN, VALID, TEST):
        m = split == name
        n = int(m.sum())
        if n == 0:
            lines.append(f"    {name:<6} empty")
            continue
        pos = int(y[m].sum())
        lines.append(f"    {name:<6} {n:>8,} PRs   {pos:>7,} positive   {pos / n:>6.2%}")
    return "\n".join(lines)


def check_disjoint(split: pd.Series, group: pd.Series, scheme: str) -> None:
    """Fail loudly if a held-out group also appears in training.

    The condition checked is that no group in TEST appears in TRAIN or VALID.
    It is deliberately not "every group is in exactly one split": under the
    agent scheme the *training* agents are split by time into train and valid,
    so they appear in two splits by design, and asserting otherwise would fire
    on a correct split.

    This runs on every fold rather than living in a test file, because a leak
    here does not crash anything -- it just returns a number that is too good.
    """
    if scheme not in ("org", "agent"):
        return
    g = group.fillna("<none>").astype(str)
    in_test = set(g[split == TEST].unique())
    in_fit = set(g[split.isin([TRAIN, VALID])].unique())
    both = in_test & in_fit
    if both:
        raise AssertionError(
            f"{scheme} split leaks: {len(both)} held-out group(s) also appear in "
            f"train/valid, e.g. {sorted(both)[:5]}"
        )
    if scheme == "org":
        overlap = set(g[split == TRAIN].unique()) & set(g[split == VALID].unique())
        if overlap:
            raise AssertionError(
                f"org split leaks between train and valid: {len(overlap)} org(s), "
                f"e.g. {sorted(overlap)[:5]}"
            )


def observation_days(created_at: pd.Series, cutoff: str) -> pd.Series:
    """Days between a PR opening and the dataset ending.

    A PR opened three days before the cutoff had three days in which to be
    sent back. Counting it as a clean negative is the same mistake as reading
    `bug_6m = 0` as "no bug".
    """
    t = pd.to_datetime(created_at, utc=True, errors="coerce")
    end = pd.Timestamp(cutoff, tz="UTC")
    return (end - t).dt.total_seconds() / 86400.0
