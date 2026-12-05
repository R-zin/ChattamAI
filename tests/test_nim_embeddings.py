"""Tests for NVIDIA NIM Nemotron Embedding Provider and Factory."""

from __future__ import annotations

import os
from typing import List
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from app.rag.embeddings import (
    EmbeddingCache,
    NvidiaEmbeddingProvider,
    get_embedding_provider,
)
from app.rag.vectorstore import RuleVectorStore
from app.config import get_settings
from tests.conftest import FakeEmbeddingProvider


def test_nim_embeddings_missing_key(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    get_settings.cache_clear()

    try:
        with pytest.raises(RuntimeError) as exc_info:
            NvidiaEmbeddingProvider(api_key=None)

        assert "No NVIDIA credentials found for embeddings" in str(exc_info.value)
    finally:
        get_settings.cache_clear()


def test_nim_embeddings_init_hosted():
    with patch("openai.OpenAI") as mock_client_cls:
        provider = NvidiaEmbeddingProvider(
            api_key="nvapi-test-key",
            model="nvidia/nemotron-3.5-embed-1b",
            dim=2048,
        )
        assert provider.model == "nvidia/nemotron-3.5-embed-1b"
        assert provider.dim == 2048
        assert provider.base_url == "https://integrate.api.nvidia.com/v1"
        mock_client_cls.assert_called_once()
        _, kwargs = mock_client_cls.call_args
        assert kwargs["api_key"] == "nvapi-test-key"
        assert kwargs["base_url"] == "https://integrate.api.nvidia.com/v1"


def test_nim_embeddings_self_hosted(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    get_settings.cache_clear()

    try:
        with patch("openai.OpenAI") as mock_client_cls:
            provider = NvidiaEmbeddingProvider(base_url="http://localhost:8000/v1")
            assert provider.base_url == "http://localhost:8000/v1"
            mock_client_cls.assert_called_once()
            _, kwargs = mock_client_cls.call_args
            assert kwargs["api_key"] == "not-used"
    finally:
        get_settings.cache_clear()


class _Datum:
    def __init__(self, i: int, size: int) -> None:
        self.index = i
        self.embedding = [0.1] * size


class _Resp:
    def __init__(self, data) -> None:
        self.data = data


def _fake_create(size: int = 2048, calls: list = None):
    """embeddings.create double: records each call's input_type."""

    def create(model, input, extra_body=None):
        if calls is not None:
            calls.append((list(input), (extra_body or {}).get("input_type")))
        return _Resp([_Datum(i, size) for i in range(len(input))])

    return create


def test_nim_embeddings_batching():
    with patch("openai.OpenAI") as mock_client_cls:
        mock_instance = MagicMock()
        mock_client_cls.return_value = mock_instance
        mock_instance.embeddings.create.side_effect = _fake_create()

        provider = NvidiaEmbeddingProvider(
            api_key="nvapi-test-key",
            dim=2048,
            batch_size=2,
        )
        texts = ["chunk 1", "chunk 2", "chunk 3", "chunk 4", "chunk 5"]
        matrix = provider.embed(texts)

        # 5 texts with batch_size=2 should produce 3 create() calls: [2, 2, 1]
        assert mock_instance.embeddings.create.call_count == 3
        assert matrix.shape == (5, 2048)
        assert matrix.dtype == np.float32


def test_nim_embeddings_empty_input():
    with patch("openai.OpenAI"):
        provider = NvidiaEmbeddingProvider(api_key="nvapi-test-key", dim=2048)
        matrix = provider.embed([])
        assert matrix.shape == (0, 2048)


def test_get_embedding_provider_factory(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key")
    with patch("openai.OpenAI"):
        for alias in ("nim", "nvidia", "nemotron"):
            provider = get_embedding_provider(alias)
            assert isinstance(provider, NvidiaEmbeddingProvider)
            assert provider.dim == 2048
            assert provider.model == "nvidia/nemotron-3.5-embed-1b"


def test_nim_embeddings_send_passage_and_query_input_type():
    # NVIDIA retrieval models are asymmetric: indexed text is a "passage",
    # a search is a "query" (nemotron-3.5-embed-1b requires input_type).
    calls: List[tuple] = []
    with patch("openai.OpenAI") as mock_client_cls:
        mock_client_cls.return_value.embeddings.create.side_effect = _fake_create(
            calls=calls
        )
        provider = NvidiaEmbeddingProvider(api_key="nvapi-test-key", dim=2048)
        provider.embed(["Rule 26 yards"])
        provider.embed_query(["minimum rear yard"])
    assert calls == [(["Rule 26 yards"], "passage"), (["minimum rear yard"], "query")]


def test_nim_embeddings_reject_vectors_of_the_wrong_size():
    with patch("openai.OpenAI") as mock_client_cls:
        mock_client_cls.return_value.embeddings.create.side_effect = _fake_create(
            size=1024
        )
        provider = NvidiaEmbeddingProvider(api_key="nvapi-test-key", dim=2048)
        with pytest.raises(RuntimeError, match="size 1024, expected 2048"):
            provider.embed(["text"])


def test_cache_keeps_queries_and_passages_apart():
    calls: List[tuple] = []
    with patch("openai.OpenAI") as mock_client_cls:
        mock_client_cls.return_value.embeddings.create.side_effect = _fake_create(
            calls=calls
        )
        cached = EmbeddingCache(
            NvidiaEmbeddingProvider(api_key="nvapi-test-key", dim=2048)
        )
        cached.embed(["setbacks"])
        cached.embed_query(["setbacks"])  # same text, other input_type: not a hit
        cached.embed_query(["setbacks"])  # now a hit
        cached.embed(["setbacks"])  # hit
    assert [kind for _, kind in calls] == ["passage", "query"]


class _AsymmetricFake(FakeEmbeddingProvider):
    def __init__(self, dim: int = 256) -> None:
        super().__init__(dim)
        self.query_calls: List[List[str]] = []

    def embed_query(self, texts: List[str]) -> np.ndarray:
        self.query_calls.append(list(texts))
        return self.embed(texts)


def test_vectorstore_searches_with_query_embeddings(tmp_path):
    provider = _AsymmetricFake()
    store = RuleVectorStore(provider, tmp_path / "index")
    store.load_or_create()
    store.add_texts(["rear yard minimum 1.5 m"], [{"source": "kbr.txt"}])
    assert provider.query_calls == []  # indexing embeds passages
    assert store.similarity_search("rear yard", k=1)
    assert provider.query_calls == [["rear yard"]]


def test_vectorstore_index_from_another_model_is_rebuilt(tmp_path):
    old = FakeEmbeddingProvider(dim=256)
    old.model = "nvidia/nemotron-3-embed-1b"
    store1 = RuleVectorStore(old, tmp_path / "index")
    store1.load_or_create()
    store1.add_texts(["sample text"], [{"source": "test.txt"}])
    assert store1.size == 1

    # Same dimension, different model: the vectors are not comparable.
    new = FakeEmbeddingProvider(dim=256)
    new.model = "nvidia/nemotron-3.5-embed-1b"
    store2 = RuleVectorStore(new, tmp_path / "index")
    store2.load_or_create()
    assert store2.size == 0

    # The model that wrote it still loads it.
    again = FakeEmbeddingProvider(dim=256)
    again.model = "nvidia/nemotron-3-embed-1b"
    store3 = RuleVectorStore(again, tmp_path / "index")
    store3.load_or_create()
    assert store3.size == 1


@pytest.mark.live_nvidia
def test_live_default_embedding_model_answers_queries_and_passages():
    """The default NVIDIA embedding model is live (catches an end-of-life)."""
    if not (os.getenv("NVIDIA_API_KEY") or os.getenv("NIM_API_KEY")):
        pytest.skip("NVIDIA_API_KEY not set")
    get_settings.cache_clear()
    try:
        provider = NvidiaEmbeddingProvider()
        passages = provider.embed(["Rule 26: minimum rear yard 1.5 metres."])
        queries = provider.embed_query(["What is the minimum rear yard?"])
    finally:
        get_settings.cache_clear()
    assert provider.model == NvidiaEmbeddingProvider.DEFAULT_MODEL
    assert passages.shape == (1, 2048) and queries.shape == (1, 2048)
    cosine = float(
        passages[0]
        @ queries[0]
        / np.linalg.norm(passages[0])
        / np.linalg.norm(queries[0])
    )
    assert cosine > 0.2


def test_vectorstore_dimension_mismatch_triggers_recreate(tmp_path):
    # Create an initial store with dimension 256
    prov256 = FakeEmbeddingProvider(dim=256)
    store1 = RuleVectorStore(prov256, tmp_path / "index")
    store1.load_or_create()
    store1.add_texts(["sample text"], [{"source": "test.txt"}])
    assert store1.size == 1

    # Open store with a different dimension (e.g. 2048)
    prov2048 = FakeEmbeddingProvider(dim=2048)
    store2 = RuleVectorStore(prov2048, tmp_path / "index")
    store2.load_or_create()
    # Dimension mismatch detected, store cleanly resets
    assert store2.size == 0
    assert store2._index.d == 2048
