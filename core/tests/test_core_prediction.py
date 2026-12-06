"""core.prediction holds scores with their drivers and rejects scores that are not probabilities."""

import math

import pytest
from core.prediction import MAX_DRIVERS, Driver, Prediction, ScoredItem, top_drivers


def test_prediction_holds_scored_items_with_drivers() -> None:
    item = ScoredItem(id="pr-1", score=0.3, drivers=(Driver("lines_changed", 0.12),))
    prediction = Prediction(items=[item])
    assert prediction.items[0].score == 0.3
    assert prediction.items[0].drivers[0].feature == "lines_changed"


@pytest.mark.parametrize("score", [-0.1, 1.1, math.nan])
def test_score_outside_zero_to_one_fails(score: float) -> None:
    with pytest.raises(ValueError, match="probability"):
        ScoredItem(id="pr-1", score=score, drivers=())


def test_top_drivers_keeps_the_largest_contributions_by_absolute_value() -> None:
    contributions = {"a": 0.1, "b": -0.5, "c": 0.3, "d": 0.0}
    assert top_drivers(contributions, k=2) == (Driver("b", -0.5), Driver("c", 0.3))


def test_top_drivers_keeps_at_most_max_drivers() -> None:
    contributions = {f"feature_{index}": float(index) for index in range(MAX_DRIVERS + 3)}
    assert len(top_drivers(contributions)) == MAX_DRIVERS
