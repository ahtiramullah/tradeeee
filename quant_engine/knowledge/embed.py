"""Embeddings for the knowledge base (CLAUDE.md Phase B2).

Anthropic has no embeddings endpoint, so embeddings come from a separate provider:
  * "local"  — fastembed (ONNX, no torch) running bge-small, offline and free.
  * "voyage" — Voyage AI (needs VOYAGE_API_KEY), higher quality.

Any object exposing ``dim: int`` and ``embed(texts) -> list[list[float]]`` works
as an embedder (tests inject a deterministic stub so no model download is needed).
The concrete provider model is loaded once and cached — loading is expensive.
"""
from __future__ import annotations

from typing import Any, Protocol

_CACHE: dict[str, Any] = {}


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class _FastEmbed:
    """Local fastembed provider (ONNX)."""

    def __init__(self, model_name: str):
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model_name)
        # bge-small is 384-dim; derive it from a probe to stay model-agnostic.
        self.dim = len(next(iter(self._model.embed(["dimension probe"]))))

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._model.embed(list(texts))]


class _Voyage:
    """Voyage AI provider (remote)."""

    def __init__(self, model_name: str):
        import voyageai

        self._client = voyageai.Client()
        self._model = model_name
        self.dim = len(self._client.embed(["dimension probe"], model=model_name).embeddings[0])

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._client.embed(list(texts), model=self._model).embeddings


def get_embedder(config: dict[str, Any]) -> Embedder:
    """Return a cached embedder for the configured provider."""
    ec = config["knowledge"]["embeddings"]
    provider = ec.get("provider", "local")
    key = f"{provider}:{ec.get('local_model')}:{ec.get('voyage_model')}"
    if key in _CACHE:
        return _CACHE[key]
    if provider == "local":
        emb: Embedder = _FastEmbed(ec["local_model"])
    elif provider == "voyage":
        emb = _Voyage(ec["voyage_model"])
    else:
        raise ValueError(f"unknown embeddings provider: {provider}")
    _CACHE[key] = emb
    return emb
