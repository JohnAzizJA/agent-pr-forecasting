"""The prediction contract every model returns, so the backend and the companion read all models alike.

Every model's `predict(pr)` returns a `Prediction`: the correction forecast gives one PR item plus one item
per file, and the AI-review signal one item per AI-reviewer comment. Each item carries its drivers, the top
SHAP contributions behind its score, so the companion can explain it without guessing.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass

MAX_DRIVERS = 5
"""How many SHAP contributions an item keeps as its drivers."""


@dataclass(frozen=True)
class Driver:
    """One feature's SHAP contribution to a score: positive pushes the score up, negative pushes it down."""

    feature: str
    contribution: float


@dataclass(frozen=True)
class ScoredItem:
    """One scored unit (a PR, file, hunk or comment): its id, its score in [0, 1] and its drivers."""

    id: str
    score: float
    drivers: tuple[Driver, ...]

    def __post_init__(self) -> None:
        if not math.isfinite(self.score) or not 0.0 <= self.score <= 1.0:
            raise ValueError(f"score of {self.id!r} is {self.score}; it must be a probability in [0, 1]")


@dataclass(frozen=True)
class Prediction:
    """What `predict(pr)` returns: the scored items of one PR."""

    items: list[ScoredItem]


def top_drivers(contributions: Mapping[str, float], k: int = MAX_DRIVERS) -> tuple[Driver, ...]:
    """The `k` contributions largest in absolute value, largest first, as drivers."""
    ranked = sorted(contributions.items(), key=lambda pair: abs(pair[1]), reverse=True)
    return tuple(Driver(feature, contribution) for feature, contribution in ranked[:k])
