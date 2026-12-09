"""The description-vs-diff model: a logistic regression over features of a PR's text and diff.

The features follow the published study's three dimensions (scope adequacy, file-type consistency,
task-type alignment) and add the concrete mismatches of `kit.checks.description` (claims the diff does
not back). The model is trained on the study's 600 labelled PRs: `kit.checks.evaluate description`
measures it by nested 5-fold cross-validation and fits it on all 600; `kit.checks.evaluate ship-model`
copies it to `MODEL_FILE`, which the Stop hook loads. Plain numpy, so the hook needs nothing more than `kit`.
"""

import json
import logging
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from kit.checks import description
from kit.checks.findings import Finding, is_doc, is_source, is_test

logger = logging.getLogger(__name__)

MODEL_FILE = Path(__file__).with_name("description_model.json")
"""The fitted model shipped with the kit (numbers only, no study text)."""
KIND = "inconsistent_description"
L2_GRID = (1.0, 10.0, 100.0)
"""Ridge strengths tried; one is chosen by inner cross-validation on the training PRs only."""
ITERATIONS = 3000
LEARNING_RATE = 0.1
MIN_SCALE = 1e-9
MANY_FILES_FOR_A_FIX = 20
MANY_SOURCE_FILES_FOR_A_CHORE = 5
DRIVERS_IN_REASON = 2
MOSTLY_CODE = 0.5
"""Share of source files under which a refactor title counts as little code changed."""
AGENT_PREFIX = re.compile(r"^\s*(?:codex|cursor|copilot|devin|claude)/", re.IGNORECASE)
"""Branch-name prefixes some agents put in front of the title."""
TASK_TYPES = {
    "docs": re.compile(r"^\s*(?:docs?|documentation)\b|\b(?:readme|documentation)\b", re.IGNORECASE),
    "test": re.compile(r"^\s*tests?\b|\badd(?:s|ed)? tests?\b", re.IGNORECASE),
    "fix": re.compile(r"^\s*fix\b|\bfix(?:es|ed)?\b|\bbug\b", re.IGNORECASE),
    "feat": re.compile(r"^\s*feat\b|\b(?:add|implement|introduce|support)\b", re.IGNORECASE),
    "refactor": re.compile(r"^\s*refactor\b|\b(?:refactor|clean ?up|rename|simplify)\b", re.IGNORECASE),
    "chore": re.compile(r"^\s*(?:chore|ci|build|deps?)\b|\b(?:bump|upgrade|update dependenc)", re.IGNORECASE),
}
"""What the title says the task is, from conventional-commit prefixes and common verbs."""
FEATURE_TEXT = {
    "log_files": "many files changed",
    "log_churn": "many lines changed",
    "log_words": "a long description",
    "empty_body": "an empty description",
    "files_per_word": "many files for a short description",
    "source_share": "mostly code files",
    "doc_share": "mostly documentation files",
    "test_share": "mostly test files",
    "docs_title_code_changed": "a docs title but code changed",
    "test_title_no_test": "a test title but no test file changed",
    "fix_title_many_files": "a fix title for a change to many files",
    "refactor_title_little_code": "a refactor title but little code changed",
    "chore_title_much_code": "a chore title but much code changed",
    "no_task_in_title": "a title that does not say what the task is",
    **{kind: kind.replace("_", " ") for kind in description.WEIGHTS},
}
"""Each feature in words, for the reason a flag gives."""
FEATURES = tuple(FEATURE_TEXT)


def _churn(patch: str) -> int:
    """Lines added or removed in a patch."""
    return sum(1 for line in patch.splitlines() if line[:1] in "+-" and not line.startswith(("+++", "---")))


def features(title: str, body: str, changed_files: Sequence[str], patch: str = "") -> list[float]:
    """The model's features of one PR, in the order of `FEATURES`."""
    files = list(dict.fromkeys(changed_files))
    count = len(files)
    words = len(f"{title} {body}".split())
    task = {name: bool(pattern.search(AGENT_PREFIX.sub("", title))) for name, pattern in TASK_TYPES.items()}
    sources = sum(is_source(path) for path in files)
    docs = sum(is_doc(path) for path in files)
    tests = sum(is_test(path) for path in files)
    kinds = Counter(finding.kind for finding in description.description_vs_diff(title, body, files, patch))
    values = {
        "log_files": math.log1p(count),
        "log_churn": math.log1p(_churn(patch)),
        "log_words": math.log1p(words),
        "empty_body": float(not body.strip()),
        "files_per_word": math.log1p(count) - math.log1p(words),
        "source_share": sources / count if count else 0.0,
        "doc_share": docs / count if count else 0.0,
        "test_share": tests / count if count else 0.0,
        "docs_title_code_changed": float(task["docs"] and sources > 0),
        "test_title_no_test": float(task["test"] and tests == 0),
        "fix_title_many_files": float(task["fix"] and count >= MANY_FILES_FOR_A_FIX),
        "refactor_title_little_code": float(task["refactor"] and count > 0 and sources / count < MOSTLY_CODE),
        "chore_title_much_code": float(task["chore"] and sources > MANY_SOURCE_FILES_FOR_A_CHORE),
        "no_task_in_title": float(not any(task.values())),
        **{kind: float(min(kinds[kind], description.MAX_PER_KIND)) for kind in description.WEIGHTS},
    }
    return [values[name] for name in FEATURES]


@dataclass(frozen=True)
class DescriptionModel:
    """A fitted logistic regression on standardised features, with its flag threshold."""

    mean: list[float]
    scale: list[float]
    weights: list[float]
    bias: float
    threshold: float
    l2: float

    def contributions(self, row: Sequence[float]) -> np.ndarray:
        """Each feature's push towards a flag (standardised value times weight)."""
        return (np.asarray(row) - np.asarray(self.mean)) / np.asarray(self.scale) * np.asarray(self.weights)

    def probabilities(self, rows: np.ndarray) -> np.ndarray:
        """The model's score in [0, 1] for each row of features."""
        z = (np.asarray(rows) - np.asarray(self.mean)) / np.asarray(self.scale) @ np.asarray(self.weights)
        return 1.0 / (1.0 + np.exp(-(z + self.bias)))


def fit(
    rows: np.ndarray, labels: np.ndarray, l2: float, threshold: float = 0.5, iterations: int = ITERATIONS
) -> DescriptionModel:
    """Fit a class-balanced, ridge-penalised logistic regression by gradient descent (deterministic)."""
    positive = labels.mean()
    if positive in (0.0, 1.0):
        raise ValueError("the training PRs must include both classes")
    mean = rows.mean(axis=0)
    scale = np.maximum(rows.std(axis=0), MIN_SCALE)
    standard = (rows - mean) / scale
    balance = np.where(labels == 1, 0.5 / positive, 0.5 / (1 - positive))
    weights = np.zeros(standard.shape[1])
    bias = 0.0
    for _ in range(iterations):
        probability = 1.0 / (1.0 + np.exp(-(standard @ weights + bias)))
        gradient = balance * (probability - labels)
        step = (standard.T @ gradient + l2 * weights) / len(labels)
        weights -= LEARNING_RATE * step
        bias -= LEARNING_RATE * gradient.mean()
    logger.debug("fit l2=%s: final gradient norm %.2e", l2, float(np.linalg.norm(step)))
    return DescriptionModel(mean.tolist(), scale.tolist(), weights.tolist(), float(bias), threshold, l2)


def save(model: DescriptionModel, target: Path = MODEL_FILE) -> None:
    """Write the model as JSON, with the feature names it expects."""
    target.write_text(json.dumps({"features": FEATURES, **asdict(model)}, indent=2) + "\n", encoding="utf-8")


def load(source: Path = MODEL_FILE) -> DescriptionModel | None:
    """The saved model, or None (with a warning) if it is missing, unreadable or fitted on other features."""
    try:
        saved = json.loads(source.read_text(encoding="utf-8"))
        if tuple(saved.pop("features", ())) != FEATURES:
            raise ValueError("fitted on other features")
        return DescriptionModel(**saved)
    except (OSError, ValueError, TypeError) as error:
        logger.warning("description model %s not used (%s); falling back to the rules", source, error)
        return None


def _rules_only(found: list[Finding]) -> list[Finding]:
    """The rule findings, when there is no model: reported only if the rules flag the PR."""
    return found if description.flagged(found) else []


def check(
    title: str,
    body: str,
    changed_files: Sequence[str],
    patch: str = "",
    model: DescriptionModel | None = None,
    model_file: Path = MODEL_FILE,
) -> list[Finding]:
    """Findings on the description: work claimed with no file changed always; otherwise, when the model
    flags the PR, one summary finding and the mismatches the model counts towards a flag."""
    found = description.description_vs_diff(title, body, changed_files, patch)
    if any(finding.kind == description.NO_CHANGES for finding in found):
        return found
    model = model if model is not None else load(model_file)
    if model is None:
        return _rules_only(found)
    row = features(title, body, changed_files, patch)
    score = float(model.probabilities(np.array([row]))[0])
    if score < model.threshold:
        return []
    pushes = dict(zip(FEATURES, model.contributions(row), strict=True))
    ranked = sorted(pushes, key=lambda name: -pushes[name])[:DRIVERS_IN_REASON]
    top = [FEATURE_TEXT[name] for name in ranked if pushes[name] > 0]
    reason = (
        f"The title and description do not seem to match the diff (score {score:.2f}; "
        f"mostly {' and '.join(top)}). Update the description so it says what the diff "
        "really changes."
    )
    return [
        Finding(description.CHECK, KIND, reason),
        *(finding for finding in found if pushes.get(finding.kind, 0.0) > 0),
    ]
