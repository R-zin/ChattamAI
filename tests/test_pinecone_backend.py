"""Pinecone vector backend against an in-memory fake of its REST API (offline).

The fake enforces the parts of the API contract the backend relies on (auth and
version headers, upsert size limits, topK ceiling, paginated list) so a request
the real service would reject fails here too.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
import pytest
import respx

from app.rag import vector_backends
from app.rag.vector_backends import (
    PINECONE_API_VERSION,
    FaissBackend,
    PineconeBackend,
    VectorStoreError,
    make_dense_backend,
)
from app.rag.vectorstore import _INDEX_VERSION, RuleVectorStore
from tests.conftest import FakeEmbeddingProvider

KEY = "pc-test-key"
INDEX = "kbr-test"
HOST = "kbr-test-abc123.svc.aped-4627-b74a.pinecone.io"
RULES = [
    "Rule 5: The minimum front setback for a building up to 10m is 1.8m.",
    "Rule 7: The maximum floor space index (FSI) for residential use is 1.5.",
    "Rule 29: Parking shall be provided at one space per 75 sq.m of floor area.",
]
METAS = [{"rule_id": "Rule 5"}, {"rule_id": "Rule 7"}, {"rule_id": "Rule 29"}]


class FakePinecone:
    """Just enough of Pinecone's control and data planes."""

    def __init__(self, dimension=None, metric="cosine", missing_namespace_404=True):
        self.indexes = {}
        if dimension is not None:
            self.indexes[INDEX] = {"dimension": dimension, "metric": metric}
        self.ns = {}
        self.calls = []
        self.created = []
        self.fail_next = {}  # path -> list of status codes to return first
        self.missing_namespace_404 = missing_namespace_404

    # -- dispatch --------------------------------------------------------
    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        path = url.path
        self.calls.append(f"{request.method} {url.hostname}{path}")
        assert request.headers.get("Api-Key") == KEY
        assert request.headers.get("X-Pinecone-Api-Version") == PINECONE_API_VERSION
        queued = self.fail_next.get(path)
        if queued:
            return httpx.Response(queued.pop(0), json={"message": "try again"})
        body = json.loads(request.content) if request.content else {}
        query = parse_qs(url.query)
        if url.hostname == "api.pinecone.io":
            return self._control(request.method, path, body)
        assert url.hostname == HOST
        handler = {
            "/describe_index_stats": self._stats,
            "/vectors/upsert": self._upsert,
            "/query": self._query,
            "/vectors/list": self._list,
            "/vectors/fetch": self._fetch,
            "/vectors/delete": self._delete,
        }[path]
        return handler(body, query)

    def _control(self, method, path, body):
        if method == "POST" and path == "/indexes":
            self.created.append(body)
            self.indexes[body["name"]] = {
                "dimension": body["dimension"],
                "metric": body["metric"],
            }
            return httpx.Response(201, json=body)
        name = path.rsplit("/", 1)[-1]
        info = self.indexes.get(name)
        if info is None:
            return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})
        return httpx.Response(
            200,
            json={
                "name": name,
                "vector_type": "dense",
                "host": HOST,
                "status": {"ready": True, "state": "Ready"},
                **info,
            },
        )

    def _stats(self, body, query):
        return httpx.Response(
            200,
            json={
                "namespaces": {k: {"vectorCount": len(v)} for k, v in self.ns.items()},
                "dimension": self.indexes[INDEX]["dimension"],
                "totalVectorCount": sum(len(v) for v in self.ns.values()),
            },
        )

    def _upsert(self, body, query):
        vectors = body["vectors"]
        assert 1 <= len(vectors) <= 1000
        assert len(json.dumps(body)) <= 2 * 1024 * 1024
        dim = self.indexes[INDEX]["dimension"]
        space = self.ns.setdefault(body["namespace"], {})
        for v in vectors:
            assert len(v["values"]) == dim
            assert len(json.dumps(v.get("metadata", {}))) <= 40 * 1024
            space[v["id"]] = {"values": v["values"], "metadata": v.get("metadata", {})}
        return httpx.Response(200, json={"upsertedCount": len(vectors)})

    def _query(self, body, query):
        assert 1 <= body["topK"] <= 10_000
        assert body["includeValues"] is False and body["includeMetadata"] is False
        space = self.ns.get(body["namespace"], {})
        q = np.asarray(body["vector"])
        scored = []
        for cid, rec in space.items():
            v = np.asarray(rec["values"])
            denom = float(np.linalg.norm(q) * np.linalg.norm(v)) or 1.0
            scored.append((float(q @ v) / denom, cid))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return httpx.Response(
            200,
            json={
                "matches": [{"id": c, "score": s} for s, c in scored[: body["topK"]]],
                "namespace": body["namespace"],
            },
        )

    def _list(self, body, query):
        ids = sorted(self.ns.get(query["namespace"][0], {}))
        start = int(query.get("paginationToken", ["0"])[0])
        limit = int(query.get("limit", ["100"])[0])
        page = ids[start : start + limit]
        out = {"vectors": [{"id": i} for i in page], "namespace": query["namespace"][0]}
        if start + limit < len(ids):
            out["pagination"] = {"next": str(start + limit)}
        return httpx.Response(200, json=out)

    def _fetch(self, body, query):
        space = self.ns.get(query["namespace"][0], {})
        found = {
            i: {"id": i, "values": space[i]["values"], "metadata": space[i]["metadata"]}
            for i in query["ids"]
            if i in space
        }
        return httpx.Response(200, json={"vectors": found})

    def _delete(self, body, query):
        if body.get("deleteAll"):
            if body["namespace"] not in self.ns and self.missing_namespace_404:
                return httpx.Response(404, json={"message": "Namespace not found"})
            self.ns.pop(body["namespace"], None)
        return httpx.Response(200, json={})


@pytest.fixture
def pinecone():
    fake = FakePinecone()
    with respx.mock(assert_all_called=False) as router:
        router.route(host="api.pinecone.io").mock(side_effect=fake)
        router.route(host=HOST).mock(side_effect=fake)
        yield fake


def backend(**kwargs) -> PineconeBackend:
    opts = {"api_key": KEY, "index_name": INDEX, "retry_backoff": 0.0}
    opts.update(kwargs)
    return PineconeBackend(**opts)


def pinecone_store(index_dir, provider=None, **kwargs) -> RuleVectorStore:
    store = RuleVectorStore(
        provider or FakeEmbeddingProvider(), index_dir, backend=backend(**kwargs)
    )
    store.load_or_create()
    return store


class CountingProvider(FakeEmbeddingProvider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.embedded = 0

    def embed(self, texts):
        self.embedded += len(texts)
        return super().embed(texts)


# -- lifecycle -----------------------------------------------------------------
def test_creates_a_cosine_index_with_the_embedding_dimension(pinecone, tmp_path):
    store = pinecone_store(tmp_path)
    (created,) = pinecone.created
    assert created["dimension"] == store.provider.dim
    assert created["metric"] == "cosine"
    assert created["spec"] == {"serverless": {"cloud": "aws", "region": "us-east-1"}}
    assert store.size == 0 and store.backend_error is None
    assert store.backend.namespace.startswith(f"kbr-v{_INDEX_VERSION}-")


def test_add_and_search_round_trip(pinecone, tmp_path):
    store = pinecone_store(tmp_path)
    assert store.add_texts(RULES, METAS) == 3
    assert store.add_texts(RULES, METAS) == 0  # idempotent by content hash
    text, meta, score = store.similarity_search(RULES[0], k=3)[0]
    assert (text, meta["rule_id"]) == (RULES[0], "Rule 5")
    assert score == pytest.approx(1.0)
    dense = store.dense_only_search(RULES[2], k=1)
    assert dense[0][1]["rule_id"] == "Rule 29"
    assert dense[0][2] == pytest.approx(1.0, abs=1e-5)


def test_scores_match_the_faiss_backend(pinecone, tmp_path):
    remote = pinecone_store(tmp_path / "pc")
    local = RuleVectorStore(FakeEmbeddingProvider(), tmp_path / "faiss")
    local.load_or_create()
    for store in (remote, local):
        store.add_texts(RULES, METAS)
    queries = ["front setback", "parking spaces", "floor space index residential"]
    for r, f in zip(remote.score_queries(queries), local.score_queries(queries)):
        np.testing.assert_allclose(r.dense, f.dense, atol=1e-5)
        np.testing.assert_allclose(r.fused, f.fused, atol=1e-4)
        assert r.lexical == f.lexical


def test_restores_chunks_from_pinecone_without_re_embedding(pinecone, tmp_path):
    first = pinecone_store(tmp_path / "a")
    first.add_texts(RULES, METAS)
    provider = CountingProvider()
    # A fresh container: empty INDEX_DIR, same Pinecone namespace.
    restored = pinecone_store(tmp_path / "b", provider=provider)
    assert restored.size == 3
    assert restored._texts == first._texts
    assert [m["rule_id"] for m in restored._metas] == ["Rule 5", "Rule 7", "Rule 29"]
    assert restored.add_texts(RULES, METAS) == 0  # startup ingest finds nothing new
    assert provider.embedded == 0
    assert (tmp_path / "b" / "pinecone_meta.json").exists()
    assert restored.similarity_search(RULES[1], k=1)[0][1]["rule_id"] == "Rule 7"


def test_local_cache_is_used_when_it_matches(pinecone, tmp_path):
    pinecone_store(tmp_path).add_texts(RULES, METAS)
    pinecone.calls.clear()
    again = pinecone_store(tmp_path)
    assert again.size == 3
    assert not any(
        "/vectors/list" in c or "/vectors/fetch" in c for c in pinecone.calls
    )


def test_restore_pages_through_a_long_listing(pinecone, tmp_path, monkeypatch):
    monkeypatch.setattr(vector_backends, "_LIST_LIMIT", 2)
    monkeypatch.setattr(vector_backends, "_FETCH_BATCH", 2)
    texts = [f"Rule {i}: requirement number {i} applies." for i in range(7)]
    pinecone_store(tmp_path / "a").add_texts(
        texts, [{"rule_id": f"R{i}"} for i in range(7)]
    )
    restored = pinecone_store(tmp_path / "b")
    assert restored._texts == texts  # original order kept


def test_reset_deletes_the_namespace(pinecone, tmp_path):
    store = pinecone_store(tmp_path)
    store.add_texts(RULES, METAS)
    store.reset()
    assert store.size == 0
    assert store.backend.namespace not in pinecone.ns
    store.reset()  # an already-empty namespace (HTTP 404) is fine
    assert store.add_texts(RULES, METAS) == 3


def test_upserts_are_batched_under_the_request_limit(pinecone, tmp_path, monkeypatch):
    monkeypatch.setattr(vector_backends, "_UPSERT_MAX_BYTES", 6000)
    store = pinecone_store(tmp_path)
    texts = [f"Rule {i}: requirement number {i} applies." for i in range(12)]
    store.add_texts(texts, [{"rule_id": f"R{i}"} for i in range(12)])
    upserts = [c for c in pinecone.calls if c.endswith("/vectors/upsert")]
    assert len(upserts) > 1
    assert len(pinecone.ns[store.backend.namespace]) == 12


def test_rebuild_with_duplicate_chunks_keeps_ids_unique(pinecone, tmp_path):
    store = pinecone_store(tmp_path)
    store.reset()
    assert store.add_texts(RULES + RULES[:1], METAS + METAS[:1], dedup=False) == 3
    assert store.size == len(pinecone.ns[store.backend.namespace]) == 3


def test_oversized_chunk_is_searchable_but_forces_a_reingest(pinecone, tmp_path):
    store = pinecone_store(tmp_path / "a")
    store.add_texts(["Rule 9: " + "x" * 40_000], [{"rule_id": "Rule 9"}])
    assert store.size == 1
    assert pinecone_store(tmp_path / "b").size == 0  # cannot restore; ingest refills


# -- failures --------------------------------------------------------------------
def test_dimension_mismatch_is_reported_not_fatal(tmp_path):
    fake = FakePinecone(dimension=1536)
    with respx.mock(assert_all_called=False) as router:
        router.route(host="api.pinecone.io").mock(side_effect=fake)
        store = pinecone_store(tmp_path)
        assert store.size == 0
        assert "dimension 1536" in store.backend_error
        with pytest.raises(VectorStoreError, match="dimension"):
            store.add_texts(RULES, METAS)


def test_rejects_a_euclidean_index(tmp_path):
    fake = FakePinecone(dimension=FakeEmbeddingProvider().dim, metric="euclidean")
    with respx.mock(assert_all_called=False) as router:
        router.route(host="api.pinecone.io").mock(side_effect=fake)
        assert "metric 'euclidean'" in pinecone_store(tmp_path).backend_error


def test_missing_index_is_an_error_when_creation_is_off(pinecone, tmp_path):
    store = pinecone_store(tmp_path, create_index=False)
    assert "does not exist" in store.backend_error
    assert pinecone.created == []


def test_rejected_key_is_reported(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="api.pinecone.io").mock(return_value=httpx.Response(401))
        store = pinecone_store(tmp_path)
    assert "rejected the API key" in store.backend_error


def test_transient_errors_are_retried(pinecone, tmp_path):
    store = pinecone_store(tmp_path)
    store.add_texts(RULES, METAS)
    pinecone.fail_next["/query"] = [503, 429]
    assert store.similarity_search(RULES[0], k=1)[0][1]["rule_id"] == "Rule 5"


def test_persistent_errors_raise_a_runtime_error(pinecone, tmp_path):
    store = pinecone_store(tmp_path, retries=1)
    store.add_texts(RULES, METAS)
    pinecone.fail_next["/query"] = [503, 503]
    with pytest.raises(RuntimeError, match="HTTP 503"):
        store.similarity_search(RULES[0], k=1)


def test_explicit_host_skips_the_control_plane(tmp_path):
    fake = FakePinecone(dimension=FakeEmbeddingProvider().dim)
    with respx.mock(assert_all_called=False) as router:
        router.route(host=HOST).mock(side_effect=fake)
        store = pinecone_store(tmp_path, host=HOST)
        store.add_texts(RULES, METAS)
    assert store.size == 3
    assert not any("api.pinecone.io" in c for c in fake.calls)


def test_namespace_follows_model_and_index_version():
    a, b, c = backend(), backend(), backend()
    a.configure(256, "model-a", 4)
    b.configure(256, "model-b", 4)
    c.configure(256, "model-a", 5)
    assert len({a.namespace, b.namespace, c.namespace}) == 3


# -- configuration -----------------------------------------------------------------
class _Settings:
    vector_store_provider = "pinecone"
    pinecone_api_key = None
    pinecone_index = INDEX
    pinecone_namespace = "kbr"
    pinecone_host = None
    pinecone_cloud = "aws"
    pinecone_region = "us-east-1"
    pinecone_create_index = True
    pinecone_timeout = 30.0


def test_factory_selects_and_validates_the_backend(tmp_path):
    settings = _Settings()
    with pytest.raises(VectorStoreError, match="PINECONE_API_KEY"):
        make_dense_backend(settings, tmp_path)
    settings.pinecone_api_key = KEY
    assert isinstance(make_dense_backend(settings, tmp_path), PineconeBackend)
    settings.vector_store_provider = "faiss"
    assert isinstance(make_dense_backend(settings, tmp_path), FaissBackend)
    settings.vector_store_provider = "milvus"
    with pytest.raises(VectorStoreError, match="Unknown VECTOR_STORE_PROVIDER"):
        make_dense_backend(settings, tmp_path)


def test_misconfigured_vector_store_is_reported_in_health(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.rag.system import RAGSystem
    from app.routes.rag import _build_health
    from tests.conftest import FakeLLM

    monkeypatch.setenv("VECTOR_STORE_PROVIDER", "pinecone")
    monkeypatch.delenv("PINECONE_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        rag = RAGSystem(
            provider=FakeEmbeddingProvider(), llm=FakeLLM(), index_dir=str(tmp_path)
        )
        health = _build_health(rag)
    finally:
        get_settings.cache_clear()
    assert rag.index_size == 0
    assert health.status == "degraded"
    assert health.vector_store_provider == "pinecone"
    assert any(
        "Vector store not ready" in i and "PINECONE_API_KEY" in i for i in health.issues
    )
    with pytest.raises(RuntimeError, match="PINECONE_API_KEY"):
        rag.ingest()


def test_failed_upsert_leaves_the_store_unchanged(pinecone, tmp_path):
    store = pinecone_store(tmp_path, retries=0)
    pinecone.fail_next["/vectors/upsert"] = [500]
    with pytest.raises(VectorStoreError):
        store.add_texts(RULES, METAS)
    assert store.size == 0
    # The chunks were not recorded as indexed, so a retry adds them.
    assert store.add_texts(RULES, METAS) == 3


def test_load_error_clears_once_pinecone_answers(pinecone, tmp_path):
    pinecone.fail_next["/indexes/kbr-test"] = [503, 503, 503]
    store = pinecone_store(tmp_path)
    assert (
        store.backend_error == "Could not describe Pinecone index 'kbr-test': HTTP 503"
    )
    store.add_texts(RULES, METAS)  # e.g. the startup ingest, once Pinecone is back
    assert store.backend_error is None and store.size == 3
