"""The shared evaluation metrics, so every model is scored the same way and results can be compared.

Every metric takes binary labels (1 = positive) and scores (higher = more likely positive) for the same
items, and returns a `MetricResult` carrying its sample size. A metric that is undefined on the given
items (for example recall when there is no positive) returns NaN, never a made-up number.

Ranking metrics order items by score, highest first; tied scores keep their input order.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

CALIBRATION_BINS = 10
"""Equal-width score bins used by the expected calibration error."""

EFFORT_BUDGET = 0.20
"""Share of the total review effort spent by effort-aware recall."""


@dataclass(frozen=True)
class MetricResult:
    """A metric's value and the sample it was computed on."""

    value: float
    n: int
    n_positive: int


def precision_at_k(labels: Sequence[int], scores: Sequence[float], k: int) -> MetricResult:
    """Share of the `k` top-scored items that are positive (all items if there are fewer than `k`)."""
    _check(labels, scores)
    _check_k(k)
    top = _ranked_labels(labels, scores)[:k]
    return _result(sum(top) / len(top), labels)


def recall_at_k(labels: Sequence[int], scores: Sequence[float], k: int) -> MetricResult:
    """Share of all positives that are among the `k` top-scored items."""
    _check(labels, scores)
    _check_k(k)
    n_positive = sum(labels)
    if n_positive == 0:
        return _result(math.nan, labels)
    return _result(sum(_ranked_labels(labels, scores)[:k]) / n_positive, labels)


def pr_auc(labels: Sequence[int], scores: Sequence[float]) -> MetricResult:
    """Area under the precision-recall curve, as average precision over the distinct score thresholds."""
    _check(labels, scores)
    n_positive = sum(labels)
    if n_positive == 0:
        return _result(math.nan, labels)
    area = 0.0
    seen = hits = 0
    for threshold_labels in _groups_by_score(labels, scores):
        seen += len(threshold_labels)
        new_hits = sum(threshold_labels)
        hits += new_hits
        area += (new_hits / n_positive) * (hits / seen)
    return _result(area, labels)


def roc_auc(labels: Sequence[int], scores: Sequence[float]) -> MetricResult:
    """Chance that a random positive scores above a random negative (ties count as half)."""
    _check(labels, scores)
    n_positive = sum(labels)
    n_negative = len(labels) - n_positive
    if n_positive == 0 or n_negative == 0:
        return _result(math.nan, labels)
    wins = 0.0
    negatives_below = 0
    for threshold_labels in reversed(_groups_by_score(labels, scores)):
        positives = sum(threshold_labels)
        negatives = len(threshold_labels) - positives
        wins += positives * (negatives_below + negatives / 2)
        negatives_below += negatives
    return _result(wins / (n_positive * n_negative), labels)


def calibration_error(
    labels: Sequence[int], scores: Sequence[float], bins: int = CALIBRATION_BINS
) -> MetricResult:
    """Expected calibration error: the gap between mean score and positive rate, averaged over score bins."""
    _check(labels, scores)
    if bins < 1:
        raise ValueError(f"bins is {bins}; it must be at least 1")
    if any(not 0.0 <= score <= 1.0 for score in scores):
        raise ValueError("calibration error needs scores that are probabilities in [0, 1]")
    totals = [[0, 0.0, 0] for _ in range(bins)]
    for label, score in zip(labels, scores, strict=True):
        bin_total = totals[min(int(score * bins), bins - 1)]
        bin_total[0] += 1
        bin_total[1] += score
        bin_total[2] += label
    gap = sum(abs(score_sum - positives) for _, score_sum, positives in totals)
    return _result(gap / len(labels), labels)


def effort_aware_recall(
    labels: Sequence[int],
    scores: Sequence[float],
    effort: Sequence[float] | None = None,
    budget: float = EFFORT_BUDGET,
) -> MetricResult:
    """Share of all positives caught by reviewing top-scored items until `budget` of total effort is spent.

    `effort` is the cost of reviewing each item, for example its lines changed. Without it every item costs
    the same, which makes this recall at the top 20% of items. Review stops at the first item that does not
    fit in the remaining budget.
    """
    _check(labels, scores)
    if not 0.0 < budget <= 1.0:
        raise ValueError(f"budget is {budget}; it must be in (0, 1]")
    costs = [1.0] * len(labels) if effort is None else list(effort)
    if len(costs) != len(labels) or any(not math.isfinite(cost) or cost < 0 for cost in costs):
        raise ValueError("effort needs one finite, non-negative cost per item")
    n_positive = sum(labels)
    if n_positive == 0:
        return _result(math.nan, labels)
    allowed = budget * sum(costs)
    spent = 0.0
    caught = 0
    for index in _ranking(scores):
        spent += costs[index]
        if spent > allowed:
            break
        caught += labels[index]
    return _result(caught / n_positive, labels)


def precision_at_threshold(labels: Sequence[int], scores: Sequence[float], threshold: float) -> MetricResult:
    """Share of the items scored at or above `threshold` that are positive (NaN if none is)."""
    _check(labels, scores)
    flagged = [label for label, score in zip(labels, scores, strict=True) if score >= threshold]
    return _result(sum(flagged) / len(flagged) if flagged else math.nan, labels)


def recall_at_threshold(labels: Sequence[int], scores: Sequence[float], threshold: float) -> MetricResult:
    """Share of all positives scored at or above `threshold`."""
    _check(labels, scores)
    n_positive = sum(labels)
    if n_positive == 0:
        return _result(math.nan, labels)
    hits = sum(label for label, score in zip(labels, scores, strict=True) if score >= threshold)
    return _result(hits / n_positive, labels)


def f1_at_threshold(labels: Sequence[int], scores: Sequence[float], threshold: float) -> MetricResult:
    """Harmonic mean of precision and recall at `threshold`.

    NaN when there is no positive; 0 when nothing is flagged or nothing flagged is positive.
    """
    recall = recall_at_threshold(labels, scores, threshold).value
    if math.isnan(recall):
        return _result(math.nan, labels)
    precision = precision_at_threshold(labels, scores, threshold).value
    if math.isnan(precision) or precision + recall == 0:
        return _result(0.0, labels)
    return _result(2 * precision * recall / (precision + recall), labels)


def _check(labels: Sequence[int], scores: Sequence[float]) -> None:
    """Fail clearly on inputs no metric can use."""
    if len(labels) != len(scores):
        raise ValueError(f"{len(labels)} labels but {len(scores)} scores")
    if not labels:
        raise ValueError("no items to score")
    if any(label not in (0, 1) for label in labels):
        raise ValueError("labels must be 0 or 1")
    if any(not math.isfinite(score) for score in scores):
        raise ValueError("scores must be finite numbers")


def _check_k(k: int) -> None:
    """Fail clearly on a k that selects nothing."""
    if k < 1:
        raise ValueError(f"k is {k}; it must be at least 1")


def _ranking(scores: Sequence[float]) -> list[int]:
    """Item indexes from highest to lowest score; tied scores keep their input order."""
    return sorted(range(len(scores)), key=lambda index: -scores[index])


def _ranked_labels(labels: Sequence[int], scores: Sequence[float]) -> list[int]:
    """Labels in ranking order."""
    return [labels[index] for index in _ranking(scores)]


def _groups_by_score(labels: Sequence[int], scores: Sequence[float]) -> list[list[int]]:
    """Labels grouped by distinct score, from the highest score to the lowest."""
    groups: list[list[int]] = []
    previous = None
    for index in _ranking(scores):
        if scores[index] != previous:
            groups.append([])
            previous = scores[index]
        groups[-1].append(labels[index])
    return groups


def _result(value: float, labels: Sequence[int]) -> MetricResult:
    """A metric value with the sample size it was computed on."""
    return MetricResult(value=value, n=len(labels), n_positive=sum(labels))
