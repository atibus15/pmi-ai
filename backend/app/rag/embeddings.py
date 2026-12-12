# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/rag/embeddings.py)
#   Purpose   : Embedding providers (Sentence Transformers, default BAAI/bge-m3; hash mock),
#               dimension validation and active-model registration.
#   Data flow : DF-4 (embed step), DF-5 (query embedding)
#   Input     : texts
#   Output    : normalised vectors, EmbeddingModel row
#   Used by   : rag/ingestion.py, rag/retrieval.py, bootstrap.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Embedding providers.

* ``sentence_transformers`` - real models (default BAAI/bge-m3, 1024 dimensions).
* ``hash`` - deterministic hashed n-gram embeddings for development/testing without model downloads.
  It is a *mock* provider and is rejected in production.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import threading
from functools import lru_cache
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models import EmbeddingModel

log = get_logger(__name__)

KNOWN_DIMENSIONS = {
    "BAAI/bge-m3": 1024,
    "BAAI/bge-large-en-v1.5": 1024,
    "BAAI/bge-base-en-v1.5": 768,
    "BAAI/bge-small-en-v1.5": 384,
    "sentence-transformers/all-MiniLM-L6-v2": 384,
    "intfloat/multilingual-e5-large": 1024,
    "intfloat/multilingual-e5-base": 768,
}


class EmbeddingProvider(Protocol):
    provider: str
    model_name: str
    dimension: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class HashEmbeddingProvider:
    """Deterministic feature-hashing embeddings (word unigrams/bigrams + char trigrams)."""

    provider = "hash"

    def __init__(self, dimension: int = 1024, model_name: str = "hash-ngram-v1") -> None:
        self.dimension = dimension
        self.model_name = model_name

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)?", text.lower())
        features: list[tuple[str, float]] = [(w, 1.0) for w in words]
        features += [(f"{a}_{b}", 0.7) for a, b in zip(words, words[1:], strict=False)]
        for w in words:
            padded = f"#{w}#"
            features += [(padded[i : i + 3], 0.3) for i in range(len(padded) - 2)]
        for feat, weight in features:
            h = int(hashlib.blake2b(feat.encode(), digest_size=8).hexdigest(), 16)
            vec[h % self.dimension] += weight if (h >> 63) & 1 else -weight
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class SentenceTransformerProvider:
    provider = "sentence_transformers"
    _lock = threading.Lock()

    def __init__(self, model_name: str, dimension: int, device: str, cache_dir: str, batch_size: int) -> None:
        self.model_name = model_name
        self.dimension = dimension
        self._device = device
        self._cache_dir = cache_dir
        self._batch_size = batch_size
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from sentence_transformers import SentenceTransformer

                    log.info("loading_embedding_model", model=self.model_name)
                    model = SentenceTransformer(self.model_name, device=self._device, cache_folder=self._cache_dir)
                    dim_fn = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
                    actual = dim_fn()
                    if actual != self.dimension:
                        raise ValueError(
                            f"Embedding dimension mismatch for {self.model_name}: configured {self.dimension}, "
                            f"model produces {actual}. Update EMBEDDING_DIMENSION."
                        )
                    self._model = model
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        model = self._load()
        vectors = model.encode(texts, batch_size=self._batch_size, normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


@lru_cache
def get_embedding_provider() -> EmbeddingProvider:
    s = get_settings()
    expected = KNOWN_DIMENSIONS.get(s.embedding_model)
    if s.embedding_provider == "sentence_transformers" and expected and expected != s.embedding_dimension:
        raise ValueError(
            f"EMBEDDING_DIMENSION={s.embedding_dimension} does not match {s.embedding_model} ({expected})"
        )
    if s.embedding_provider == "hash":
        if not s.mock_allowed():
            raise ValueError("Hash (mock) embeddings require ALLOW_MOCK_SERVICES=true outside production")
        return HashEmbeddingProvider(dimension=s.embedding_dimension)
    return SentenceTransformerProvider(
        s.embedding_model, s.embedding_dimension, s.embedding_device, s.model_cache_dir, s.embedding_batch_size
    )


async def aembed_documents(texts: list[str]) -> list[list[float]]:
    return await asyncio.to_thread(get_embedding_provider().embed_documents, texts)


async def aembed_query(text: str) -> list[float]:
    return await asyncio.to_thread(get_embedding_provider().embed_query, text)


async def ensure_active_embedding_model(db: AsyncSession) -> EmbeddingModel:
    """Register the configured embedding model and mark it as the only active one."""
    p = get_embedding_provider()
    row = (
        await db.execute(
            select(EmbeddingModel).where(EmbeddingModel.provider == p.provider, EmbeddingModel.name == p.model_name)
        )
    ).scalar_one_or_none()
    if row is None:
        row = EmbeddingModel(provider=p.provider, name=p.model_name, dimension=p.dimension, is_active=True)
        db.add(row)
        await db.flush()
    elif row.dimension != p.dimension:
        raise ValueError(
            f"Embedding model {p.model_name} was registered with dimension {row.dimension}, now {p.dimension}. "
            "Register it under a new name and reindex."
        )
    if not row.is_active:
        row.is_active = True
    await db.execute(update(EmbeddingModel).where(EmbeddingModel.id != row.id).values(is_active=False))
    return row
