"""One shared way to turn short texts into vectors, so every part groups and compares text the same way.

`embed(texts)` returns one L2-normalised float32 vector per text from `core.config.EMBEDDING_MODEL` (a small
sentence model run on CPU). Empty, whitespace-only and null texts get a zero vector, and the model never
sees them. Vectors are cached on disk under `DATA_DIR/interim/embeddings/<model>@<revision>/`, keyed by the
SHA-256 of the text, so a text already embedded never reaches the model again. `similarity(a, b)` is the
cosine similarity. Throughput is in `core/README.md`; `uv run python -m core.embeddings` measures it again.
"""

import hashlib
import logging
import os
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from core import aidev
from core.config import (
    EMBEDDING_BATCH_SIZE,
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    EMBEDDING_MODEL_REVISION,
    SEED,
    interim_paths,
    load_settings,
)

logger = logging.getLogger(__name__)

Encoder = Callable[[list[str]], np.ndarray]
"""Turns a list of non-empty texts into one row per text."""

KEY_LENGTH = 64
"""Characters of a SHA-256 hex digest."""
BENCHMARK_TEXTS = 2000
"""Review comment bodies embedded by `main()` to measure throughput."""
CORPUS_CORRECTIONS = 123_000
"""About how many corrections the corpus holds, to turn throughput into a time to embed them all."""


def embed(
    texts: Sequence[str | None], encoder: Encoder | None = None, cache_dir: Path | None = None
) -> np.ndarray:
    """One normalised vector per text, in order (shape `(len(texts), EMBEDDING_DIMENSIONS)`).

    Empty or null texts get a zero vector. `encoder` defaults to the pinned sentence model, loaded only
    when a text is not in the cache; `cache_dir` defaults to the model's folder under `DATA_DIR`.
    """
    folder = cache_dir if cache_dir is not None else default_cache_dir()
    result = np.zeros((len(texts), EMBEDDING_DIMENSIONS), dtype=np.float32)
    keys = [text_key(text) if _has_text(text) else None for text in texts]
    wanted = {key for key in keys if key is not None}
    cached = _read_cache(folder, wanted)

    missing: dict[str, str] = {}
    for key, text in zip(keys, texts, strict=True):
        if key is not None and key not in cached and key not in missing:
            missing[key] = str(text)
    if missing:
        vectors = _normalise(
            np.asarray((encoder or _model_encoder())(list(missing.values())), dtype=np.float32)
        )
        expected = (len(missing), EMBEDDING_DIMENSIONS)
        if vectors.shape != expected:
            raise ValueError(f"the encoder returned shape {vectors.shape}, expected {expected}")
        new = dict(zip(missing, vectors, strict=True))
        _write_cache(folder, new)
        cached.update(new)

    for row, key in enumerate(keys):
        if key is not None:
            result[row] = cached[key]
    return result


def similarity(a: np.ndarray, b: np.ndarray) -> float | np.ndarray:
    """Cosine similarity: a number for two vectors, a matrix for two stacks of rows. Zero vectors give 0."""
    left, right = np.atleast_2d(a).astype(np.float32), np.atleast_2d(b).astype(np.float32)
    scores = _normalise(left) @ _normalise(right).T
    return float(scores[0, 0]) if np.ndim(a) == 1 and np.ndim(b) == 1 else scores


def text_key(text: str) -> str:
    """The cache key of a text: the SHA-256 hex digest of its UTF-8 bytes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def default_cache_dir() -> Path:
    """The cache folder of the pinned model under `DATA_DIR/interim/embeddings/`."""
    model = f"{EMBEDDING_MODEL.replace('/', '--')}@{EMBEDDING_MODEL_REVISION[:12]}"
    return interim_paths(load_settings().data_dir).embeddings / model


def _has_text(text: str | None) -> bool:
    """Whether a text has anything to embed (not null, not only whitespace)."""
    return isinstance(text, str) and text.strip() != ""


def _normalise(vectors: np.ndarray) -> np.ndarray:
    """Rows scaled to length 1; zero rows stay zero."""
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)


def _read_cache(folder: Path, wanted: set[str]) -> dict[str, np.ndarray]:
    """The cached vectors of the wanted keys, from every shard in `folder`."""
    found: dict[str, np.ndarray] = {}
    if not wanted or not folder.is_dir():
        return found
    for shard in sorted(folder.glob("*.npz")):
        with np.load(shard, allow_pickle=False) as data:
            for key, vector in zip(data["keys"], data["vectors"], strict=True):
                if key in wanted:
                    found[str(key)] = vector
    return found


def _write_cache(folder: Path, vectors: dict[str, np.ndarray]) -> None:
    """Save new vectors as one more shard, so earlier shards are never rewritten.

    The shard is written under a temporary name and renamed when complete, so an interrupted run never
    leaves a broken shard for later reads.
    """
    folder.mkdir(parents=True, exist_ok=True)
    keys = np.array(list(vectors), dtype=f"<U{KEY_LENGTH}")
    shard = folder / f"{uuid.uuid4().hex}.npz"
    partial = shard.with_name(shard.name + ".tmp")
    with partial.open("wb") as file:
        np.savez(file, keys=keys, vectors=np.stack(list(vectors.values())))
    os.replace(partial, shard)


def _model_encoder() -> Encoder:
    """The pinned sentence model on CPU, as an encoder."""
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(EMBEDDING_MODEL, revision=EMBEDDING_MODEL_REVISION, device="cpu")

    def encode(texts: list[str]) -> np.ndarray:
        return model.encode(texts, batch_size=EMBEDDING_BATCH_SIZE, convert_to_numpy=True)

    return encode


def main() -> None:
    """Measure throughput on a seeded sample of review comment bodies, without the cache."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    con = aidev.connect(base=load_settings().aidev_base, tables=("pr_review_comments",))
    texts = [
        row[0]
        for row in con.execute(
            f"SELECT body FROM pr_review_comments WHERE trim(coalesce(body, '')) <> '' "
            f"ORDER BY hash(id + {SEED}) LIMIT {BENCHMARK_TEXTS}"
        ).fetchall()
    ]
    encoder = _model_encoder()
    encoder(texts[:EMBEDDING_BATCH_SIZE])
    start = time.perf_counter()
    encoder(texts)
    seconds = time.perf_counter() - start
    rate = len(texts) / seconds
    lengths = sorted(len(text) for text in texts)
    logger.info(
        "%d texts (median %d characters) in %.1f s: %.0f texts per second; %d corrections in about %.1f min",
        len(texts),
        lengths[len(lengths) // 2],
        seconds,
        rate,
        CORPUS_CORRECTIONS,
        CORPUS_CORRECTIONS / rate / 60,
    )


if __name__ == "__main__":
    main()
