"""Tests for the similarity and lemmatization backend."""

from collections.abc import Generator
from pathlib import Path

import cappa
import numpy as np
import pytest
from model2vec import StaticModel
from pytest_mock import MockerFixture

from neatfile.utils import nlp


@pytest.fixture(autouse=True)
def _clear_model_caches() -> Generator[None, None, None]:
    """Reset cached model state so each test observes its own environment."""
    nlp._model.cache_clear()
    nlp._vectors.clear()
    yield
    nlp._model.cache_clear()
    nlp._vectors.clear()


def test_model_load_failure_exits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    """Verify an unloadable model directory exits non-zero and names the directory."""
    # Given: A model directory without model files
    monkeypatch.setattr(nlp, "ensure_model", lambda: tmp_path / "model-folder")

    # When: Loading the model
    with pytest.raises(cappa.Exit) as excinfo:
        nlp._model()

    # Then: Exit code 1 and the message points at the directory
    assert excinfo.value.code == 1
    assert "model-folder" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("", ""),
        ("running", "run"),
        ("taxes", "tax"),
        ("Invoices", "invoice"),
        ("receipts", "receipt"),
        ("xyzzy123", "xyzzy123"),
    ],
)
def test_lemmatize(token: str, expected: str) -> None:
    """Verify lemmatization lowercases and reduces to the dictionary form."""
    assert nlp.lemmatize(token) == expected


def test_model_gives_the_vectors_its_library_gives() -> None:
    """Verify words get the vectors that the sorting thresholds were measured with."""
    words = ["invoice", "receipt", "travel", "xyzzy123"]

    expected = StaticModel.from_pretrained(str(nlp.ensure_model())).encode(words)

    np.testing.assert_array_equal(nlp._model().encode(words), expected)


def test_similarity_identical_tokens_is_one() -> None:
    """Verify identical tokens score 1.0 regardless of case."""
    assert nlp.similarity("Invoice", "invoice") == pytest.approx(1.0)


def test_similarity_is_symmetric_and_bounded() -> None:
    """Verify similarity is order-independent and clamped to the unit interval."""
    # When: Scoring a pair both ways and an unrelated pair
    forward = nlp.similarity("photo", "pictures")
    backward = nlp.similarity("pictures", "photo")
    unrelated = nlp.similarity("dog", "finance")

    # Then: Symmetric, related pair scores higher, everything within [0, 1]
    assert forward == pytest.approx(backward)
    assert forward > unrelated
    assert 0.0 <= unrelated <= 1.0
    assert 0.0 <= forward <= 1.0


def test_embed_returns_one_unit_row_per_token() -> None:
    """Verify embed returns a unit-length row per token in input order."""
    # When: Embedding two tokens
    matrix = nlp.embed(("invoice", "photo"))

    # Then: One row per token, each of unit length
    assert matrix.shape == (2, nlp._model().dim)
    assert np.linalg.norm(matrix, axis=1) == pytest.approx([1.0, 1.0])


def test_embed_is_case_insensitive() -> None:
    """Verify embeddings ignore case."""
    matrix = nlp.embed(("Invoice", "invoice"))

    assert matrix[0] == pytest.approx(matrix[1])


def test_embed_empty_input_returns_empty_matrix() -> None:
    """Verify an empty token sequence yields a zero-row matrix instead of crashing the model."""
    matrix = nlp.embed(())

    assert matrix.shape == (0, nlp._model().dim)


def test_embed_encodes_each_new_token_set_in_one_call(mocker: MockerFixture) -> None:
    """Verify unseen tokens are encoded together and seen tokens are served from the cache."""
    # Given: A spy on the model's encode
    encode = mocker.spy(nlp._model(), "encode")

    # When: Embedding three tokens, then two of them again plus a new one
    nlp.embed(("alpha", "beta", "gamma"))
    nlp.embed(("beta", "gamma", "delta"))

    # Then: Two encode calls, the second holding only the unseen token
    assert encode.call_count == 2
    assert encode.call_args_list[0].args[0] == ["alpha", "beta", "gamma"]
    assert encode.call_args_list[1].args[0] == ["delta"]
