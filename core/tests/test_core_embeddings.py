"""core.embeddings gives the same normalised vector for the same text, caches it, and handles empty text.

A fake encoder stands in for the sentence model, so no test loads a model or touches the network.
"""

from pathlib import Path

import numpy as np
import pytest
from core.config import EMBEDDING_DIMENSIONS

from core import embeddings


class FakeEncoder:
    """Deterministic vectors from the text's characters; records every text it is asked to encode."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, texts: list[str]) -> np.ndarray:
        self.seen.extend(texts)
        vectors = np.zeros((len(texts), EMBEDDING_DIMENSIONS), dtype=np.float32)
        for row, text in enumerate(texts):
            for position, character in enumerate(text):
                vectors[row, (ord(character) + position) % EMBEDDING_DIMENSIONS] += 1.0
        return vectors * 3.0


@pytest.fixture
def encoder() -> FakeEncoder:
    """A fresh fake encoder."""
    return FakeEncoder()


def test_vectors_are_normalised_and_in_order(encoder: FakeEncoder, tmp_path: Path) -> None:
    vectors = embeddings.embed(["use a constant", "add a test"], encoder=encoder, cache_dir=tmp_path)
    assert vectors.shape == (2, EMBEDDING_DIMENSIONS)
    assert vectors.dtype == np.float32
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)
    assert not np.allclose(vectors[0], vectors[1])


def test_same_text_gives_the_same_vector_and_is_encoded_once(encoder: FakeEncoder, tmp_path: Path) -> None:
    vectors = embeddings.embed(["add a test", "add a test"], encoder=encoder, cache_dir=tmp_path)
    assert np.array_equal(vectors[0], vectors[1])
    assert encoder.seen == ["add a test"]


def test_cache_hits_skip_the_model(encoder: FakeEncoder, tmp_path: Path) -> None:
    first = embeddings.embed(["add a test", "use a constant"], encoder=encoder, cache_dir=tmp_path)
    again = FakeEncoder()
    second = embeddings.embed(
        ["use a constant", "add a test", "rename it"], encoder=again, cache_dir=tmp_path
    )
    assert again.seen == ["rename it"]
    assert np.array_equal(second[0], first[1])
    assert np.array_equal(second[1], first[0])


def test_fully_cached_call_never_builds_an_encoder(
    encoder: FakeEncoder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    embeddings.embed(["add a test"], encoder=encoder, cache_dir=tmp_path)

    def no_model() -> None:
        raise AssertionError("the model was loaded for a cached text")

    monkeypatch.setattr(embeddings, "_model_encoder", no_model)
    assert embeddings.embed(["add a test"], cache_dir=tmp_path).shape == (1, EMBEDDING_DIMENSIONS)


def test_empty_and_null_texts_get_a_zero_vector_without_the_model(
    encoder: FakeEncoder, tmp_path: Path
) -> None:
    vectors = embeddings.embed(["", None, "   \n", "add a test"], encoder=encoder, cache_dir=tmp_path)
    assert not vectors[:3].any()
    assert np.isclose(np.linalg.norm(vectors[3]), 1.0)
    assert encoder.seen == ["add a test"]


def test_no_text_gives_an_empty_array(encoder: FakeEncoder, tmp_path: Path) -> None:
    assert embeddings.embed([], encoder=encoder, cache_dir=tmp_path).shape == (0, EMBEDDING_DIMENSIONS)
    assert encoder.seen == []


def test_similarity_is_cosine() -> None:
    a, b = np.array([1.0, 0.0]), np.array([1.0, 1.0])
    assert embeddings.similarity(a, a) == pytest.approx(1.0)
    assert embeddings.similarity(a, b) == pytest.approx(2**-0.5)
    assert embeddings.similarity(a, np.array([0.0, 1.0])) == pytest.approx(0.0)
    assert embeddings.similarity(a, np.zeros(2)) == 0.0


def test_similarity_of_stacks_is_a_matrix() -> None:
    rows = np.array([[1.0, 0.0], [0.0, 2.0]])
    assert np.allclose(embeddings.similarity(rows, rows), np.eye(2))


def test_cache_key_is_the_text_hash() -> None:
    assert embeddings.text_key("add a test") == embeddings.text_key("add a test")
    assert embeddings.text_key("add a test") != embeddings.text_key("add a test ")
    assert len(embeddings.text_key("")) == embeddings.KEY_LENGTH


def test_encoder_of_the_wrong_width_is_an_error_and_caches_nothing(tmp_path: Path) -> None:
    def narrow(texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), 3), dtype=np.float32)

    with pytest.raises(ValueError):
        embeddings.embed(["add a test"], encoder=narrow, cache_dir=tmp_path)
    assert not any(tmp_path.iterdir())


def test_cache_leaves_only_complete_shards(encoder: FakeEncoder, tmp_path: Path) -> None:
    embeddings.embed(["add a test"], encoder=encoder, cache_dir=tmp_path)
    assert [path.suffix for path in tmp_path.iterdir()] == [".npz"]
