"""Check: an open PR in the same repository already does the same thing (similar title and body)."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from kit.checks.findings import Finding

CHECK = "duplicate_open_pr"
DUPLICATE_SIMILARITY_THRESHOLD = 0.9
"""Cosine similarity of title and body at or above which two PRs count as doing the same thing."""

Embedder = Callable[[Sequence[str | None]], np.ndarray]
"""Turns texts into L2-normalised vectors, one row per text (`core.embeddings.embed`)."""


@dataclass(frozen=True)
class PullRequest:
    """The part of a PR the duplicate check compares."""

    number: int
    title: str
    body: str

    @property
    def text(self) -> str:
        """Title and body, as one text to embed."""
        return f"{self.title}\n\n{self.body}".strip()


def duplicate_open_pr(
    pr: PullRequest,
    open_prs: Sequence[PullRequest],
    embed: Embedder,
    threshold: float = DUPLICATE_SIMILARITY_THRESHOLD,
) -> list[Finding]:
    """One finding per other open PR whose title and body are at least `threshold` similar to this PR's."""
    others = [other for other in open_prs if other.number != pr.number and other.text]
    if not others or not pr.text:
        return []
    vectors = embed([pr.text] + [other.text for other in others])
    scores = vectors[1:] @ vectors[0]
    findings = []
    for other, score in sorted(zip(others, scores, strict=True), key=lambda pair: -pair[1]):
        if score >= threshold:
            reason = (
                f'Open PR #{other.number} ("{other.title}") looks like the same change '
                f"(similarity {score:.2f}). Check it before continuing, so the work is not done twice."
            )
            findings.append(Finding(CHECK, "similar_open_pr", reason, ref=str(other.number)))
    return findings
