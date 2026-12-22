"""Word similarity and lemmatization backend."""

import json
from collections.abc import Sequence
from functools import cache
from pathlib import Path

import cappa
import numpy as np
import simplemma
from model2vec import StaticModel
from safetensors import safe_open
from tokenizers import Tokenizer

from neatfile.utils.model_download import ensure_model
from neatfile.views.messages import NO_FILES_CHANGED_MESSAGE, print_error

MODEL_LOAD_FAILED_MESSAGE = "Could not load the word-matching model from {folder}: {error}"
MODEL_LOAD_FAILED_HELP = (
    f"{NO_FILES_CHANGED_MESSAGE} Delete that folder, then run the same command again to download "
    "a fresh copy."
)


def _read_model(target: Path) -> StaticModel:
    """Read the model from its folder.

    `StaticModel.from_pretrained` reads the same files, but loads huggingface_hub first, which takes
    longer than reading them.

    Args:
        target (Path): The folder with the pinned model.

    Returns:
        StaticModel: The static embedding model.
    """
    config = json.loads((target / "config.json").read_text(encoding="utf-8"))
    with safe_open(target / "model.safetensors", framework="numpy") as tensors:
        vectors = tensors.get_tensor("embeddings")
    return StaticModel(
        vectors=vectors,
        tokenizer=Tokenizer.from_file(str(target / "tokenizer.json")),
        config=config,
        normalize=config["normalize"],
    )


@cache
def _model() -> StaticModel:
    """Load the similarity model once per process.

    Returns:
        StaticModel: The loaded static embedding model.

    Raises:
        cappa.Exit: If the model files exist but cannot be loaded.
    """
    target = ensure_model()
    try:
        return _read_model(target)
    except Exception as error:
        print_error(
            MODEL_LOAD_FAILED_MESSAGE.format(folder=target, error=error), MODEL_LOAD_FAILED_HELP
        )
        raise cappa.Exit(code=1) from error


# Unit-length vectors keyed by lowercased token, filled in batches by embed().
_vectors: dict[str, np.ndarray] = {}


def embed(tokens: Sequence[str]) -> np.ndarray:
    """Embed tokens as unit vectors, encoding any unseen tokens in a single model call.

    Args:
        tokens (Sequence[str]): Words to embed. Case is ignored.

    Returns:
        np.ndarray: Matrix with one row per token, in input order. Rows are unit length, except for tokens the model cannot represent, which are all zeros.
    """
    lowered = [token.lower() for token in tokens]
    missing = list(dict.fromkeys(token for token in lowered if token not in _vectors))
    if missing:
        raw = _model().encode(missing)
        norms = np.linalg.norm(raw, axis=1, keepdims=True)
        unit = np.divide(raw, norms, out=np.zeros_like(raw), where=norms != 0)
        _vectors.update(zip(missing, unit, strict=True))

    if not lowered:
        return np.empty((0, _model().dim), dtype=np.float32)
    return np.stack([_vectors[token] for token in lowered])


def lemmatize(token: str) -> str:
    """Reduce a token to its English dictionary form.

    Args:
        token (str): Word to lemmatize. Case is ignored.

    Returns:
        str: Lowercase lemma, or the lowercase token itself when no dictionary entry exists.
    """
    if not token:  # simplemma rejects empty input
        return token
    return simplemma.lemmatize(token.lower(), lang="en")


def similarity(a: str, b: str) -> float:
    """Score how semantically close two single tokens are.

    Args:
        a (str): First token.
        b (str): Second token.

    Returns:
        float: Cosine similarity clamped to the range 0.0 to 1.0.
    """
    vec_a, vec_b = embed((a, b))
    cosine = float(np.dot(vec_a, vec_b))
    return min(max(cosine, 0.0), 1.0)
