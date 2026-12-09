"""core.metrics gives the hand-worked answer on small examples, with its sample size."""

import math
from collections.abc import Callable

import pytest

from core import metrics

# Five items ranked by score: positive, negative, positive, negative, negative.
LABELS = [1, 0, 1, 0, 0]
SCORES = [0.9, 0.8, 0.7, 0.3, 0.1]


@pytest.mark.parametrize(("k", "expected"), [(1, 1.0), (2, 0.5), (3, 2 / 3), (10, 0.4)])
def test_precision_at_k(k: int, expected: float) -> None:
    assert metrics.precision_at_k(LABELS, SCORES, k).value == pytest.approx(expected)


@pytest.mark.parametrize(("k", "expected"), [(1, 0.5), (2, 0.5), (3, 1.0)])
def test_recall_at_k(k: int, expected: float) -> None:
    assert metrics.recall_at_k(LABELS, SCORES, k).value == pytest.approx(expected)


def test_pr_auc() -> None:
    # Positives at ranks 1 and 3: each adds half the recall, at precision 1 and 2/3.
    assert metrics.pr_auc(LABELS, SCORES).value == pytest.approx(0.5 * 1 + 0.5 * 2 / 3)


def test_pr_auc_treats_tied_scores_as_one_threshold() -> None:
    # The tie at 0.5 is one step to precision 1/2, then 0.2 reaches precision 2/3.
    assert metrics.pr_auc([1, 0, 1], [0.5, 0.5, 0.2]).value == pytest.approx(0.5 * 0.5 + 0.5 * 2 / 3)


def test_roc_auc() -> None:
    # 0.9 beats all 3 negatives, 0.7 beats 2 of them: 5 of 6 pairs.
    assert metrics.roc_auc(LABELS, SCORES).value == pytest.approx(5 / 6)


def test_roc_auc_counts_ties_as_half() -> None:
    assert metrics.roc_auc([1, 0], [0.5, 0.5]).value == pytest.approx(0.5)


def test_calibration_error_one_item_per_bin() -> None:
    # Gaps 0.1, 0.8, 0.3, 0.3 and 0.1, each weighted 1/5.
    assert metrics.calibration_error(LABELS, SCORES).value == pytest.approx(1.6 / 5)


def test_calibration_error_shared_bin() -> None:
    # Mean score 0.15 against a positive rate of 0.25.
    assert metrics.calibration_error([1, 0, 0, 0], [0.15] * 4).value == pytest.approx(0.1)


def test_calibration_error_perfect() -> None:
    assert metrics.calibration_error([1, 0], [1.0, 0.0]).value == pytest.approx(0.0)


def test_effort_aware_recall_with_effort() -> None:
    # Total effort 20, budget 4: the top three items cost 2 + 1 + 1 and hold both positives.
    effort = [2, 1, 1, 10, 6]
    assert metrics.effort_aware_recall(LABELS, SCORES, effort).value == pytest.approx(1.0)


def test_effort_aware_recall_stops_at_the_first_item_over_budget() -> None:
    # Total effort 20, budget 4: the second item (cost 10) does not fit, so only the first is reviewed.
    effort = [1, 10, 1, 1, 7]
    assert metrics.effort_aware_recall(LABELS, SCORES, effort).value == pytest.approx(0.5)


def test_effort_aware_recall_without_effort_is_recall_at_top_20_percent() -> None:
    # 20% of 5 items is the top item only, which holds one of the two positives.
    assert metrics.effort_aware_recall(LABELS, SCORES).value == pytest.approx(0.5)


def test_every_metric_reports_its_sample_size() -> None:
    results = [
        metrics.precision_at_k(LABELS, SCORES, 2),
        metrics.recall_at_k(LABELS, SCORES, 2),
        metrics.pr_auc(LABELS, SCORES),
        metrics.roc_auc(LABELS, SCORES),
        metrics.calibration_error(LABELS, SCORES),
        metrics.effort_aware_recall(LABELS, SCORES),
    ]
    for result in results:
        assert (result.n, result.n_positive) == (5, 2)


@pytest.mark.parametrize(
    "metric",
    [
        lambda labels, scores: metrics.recall_at_k(labels, scores, 1),
        metrics.pr_auc,
        metrics.roc_auc,
        metrics.effort_aware_recall,
    ],
)
def test_undefined_without_positives_is_nan(
    metric: Callable[[list[int], list[float]], metrics.MetricResult],
) -> None:
    assert math.isnan(metric([0, 0, 0], [0.3, 0.2, 0.1]).value)


def test_roc_auc_undefined_without_negatives_is_nan() -> None:
    assert math.isnan(metrics.roc_auc([1, 1], [0.3, 0.2]).value)


@pytest.mark.parametrize(
    ("labels", "scores", "message"),
    [
        ([1, 0], [0.5], "2 labels but 1 scores"),
        ([], [], "no items"),
        ([2, 0], [0.5, 0.4], "0 or 1"),
        ([1, 0], [math.nan, 0.4], "finite"),
    ],
)
def test_bad_input_fails_clearly(labels: list[int], scores: list[float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        metrics.pr_auc(labels, scores)


def test_k_below_one_fails() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        metrics.precision_at_k(LABELS, SCORES, 0)


def test_calibration_error_needs_probabilities() -> None:
    with pytest.raises(ValueError, match="probabilities"):
        metrics.calibration_error([1, 0], [1.5, 0.2])


def test_effort_needs_one_cost_per_item() -> None:
    with pytest.raises(ValueError, match="one finite, non-negative cost per item"):
        metrics.effort_aware_recall(LABELS, SCORES, effort=[1, 2])


@pytest.mark.parametrize(
    ("threshold", "precision", "recall", "f1"),
    [(0.7, 2 / 3, 1.0, 0.8), (0.9, 1.0, 0.5, 2 / 3), (0.8, 0.5, 0.5, 0.5)],
)
def test_threshold_metrics(threshold: float, precision: float, recall: float, f1: float) -> None:
    assert metrics.precision_at_threshold(LABELS, SCORES, threshold).value == pytest.approx(precision)
    assert metrics.recall_at_threshold(LABELS, SCORES, threshold).value == pytest.approx(recall)
    result = metrics.f1_at_threshold(LABELS, SCORES, threshold)
    assert result.value == pytest.approx(f1)
    assert (result.n, result.n_positive) == (5, 2)


def test_threshold_metrics_when_undefined() -> None:
    assert math.isnan(metrics.precision_at_threshold(LABELS, SCORES, 1.0).value)
    assert metrics.f1_at_threshold(LABELS, SCORES, 1.0).value == 0.0
    assert math.isnan(metrics.recall_at_threshold([0, 0], [0.5, 0.1], 0.3).value)
    assert math.isnan(metrics.f1_at_threshold([0, 0], [0.5, 0.1], 0.3).value)
