"""Dense-vector backends for :class:`app.rag.vectorstore.RuleVectorStore`.

The store owns the chunks (text, metadata, BM25 index) and the hybrid scoring;
a backend only holds the embedding vectors and answers nearest-neighbour
queries, by chunk position. Two backends:

* :class:`FaissBackend` (default, ``VECTOR_STORE_PROVIDER=faiss``): an
  in-process FAISS index saved next to the chunk metadata in ``INDEX_DIR``.
* :class:`PineconeBackend` (``VECTOR_STORE_PROVIDER=pinecone``): a Pinecone
  serverless index over its REST API. Vectors live in Pinecone; each record
  also carries its chunk text and metadata, so a container with an empty
  ``INDEX_DIR`` restores the chunk list from Pinecone instead of re-embedding
  the rulebook. The local metadata file is a cache of that list.

Pinecone namespaces are versioned (``<prefix>-v<index version>-<embedding
fingerprint>``): a chunking change or a different embedding model starts an
empty namespace, which the startup ingest fills, exactly as a FAISS index is
discarded and rebuilt. Old namespaces are left alone (the index may be shared).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import faiss
import numpy as np

logger = logging.getLogger(__name__)

#: ``(chunk position, cosine similarity)`` hits of one query, best first.
Hits = List[Tuple[int, float]]


class VectorStoreError(RuntimeError):
    """The vector backend is misconfigured or unreachable."""


class DenseBackend:
    """Interface of a dense-vector backend (positions are chunk indices)."""

    name = "base"
    #: Local file (in ``INDEX_DIR``) holding the chunk texts and metadata.
    meta_file = "rules_meta.json"
    #: Last load error, reported by the health endpoint.
    error: Optional[str] = None
    #: Vectors are keyed by chunk id, so one id can be stored only once.
    unique_ids = False

    def configure(self, dim: int, model: Optional[str], version: int) -> None:
        """Called once before use with the embedding dimension/model and index version."""

    def fingerprint(self) -> Dict[str, Any]:
        """Saved with the chunk metadata; a mismatch on load invalidates it."""
        return {}

    def load(self, ids: List[str]) -> bool:
        """Whether persisted vectors exist for exactly these chunk ids, in order."""
        raise NotImplementedError

    def restore(self) -> Optional[List[Tuple[str, dict]]]:
        """``(text, meta)`` of every persisted chunk, or None if not possible."""
        return None

    def create_empty(self) -> None:
        """Start an empty local index (never deletes remote data)."""
        raise NotImplementedError

    def reset(self) -> None:
        """Delete every vector (full rebuild)."""
        raise NotImplementedError

    def add(
        self,
        ids: List[str],
        vectors: np.ndarray,
        texts: List[str],
        metas: List[dict],
    ) -> None:
        """Append vectors for new chunks (their positions follow the existing ones)."""
        raise NotImplementedError

    def save(self) -> None:
        """Persist local artefacts after a change."""

    def search(self, queries: np.ndarray, k: int) -> List[Hits]:
        """Top-``k`` hits for each L2-normalised query vector."""
        raise NotImplementedError

    def describe(self) -> Dict[str, Any]:
        return {"provider": self.name}


# ---------------------------------------------------------------------------
# FAISS (local, default)
# ---------------------------------------------------------------------------
class FaissBackend(DenseBackend):
    """Exact ``IndexFlatIP`` cosine index, or an IVF / HNSW approximation."""

    name = "faiss"

    def __init__(
        self,
        index_dir: Path,
        *,
        ann_backend: Optional[str] = None,
        ann_nlist: int = 8,
        ann_nprobe: int = 1,
        ann_hnsw_m: int = 32,
    ) -> None:
        self.index_path = Path(index_dir) / "rules.faiss"
        self.ann_backend = (ann_backend or "flat").strip().lower() or "flat"
        if self.ann_backend in ("flat", "exact", "none"):
            self.ann_backend = "flat"
        self.ann_nlist = max(1, int(ann_nlist))
        self.ann_nprobe = max(1, int(ann_nprobe))
        self.ann_hnsw_m = max(2, int(ann_hnsw_m))
        self.dim = 0
        self.index: Optional[faiss.Index] = None

    def configure(self, dim: int, model: Optional[str], version: int) -> None:
        self.dim = dim

    def _new_index(self) -> faiss.Index:
        """``flat`` is exact inner product (== cosine on L2-normalised vectors);
        ``ivf`` / ``hnsw`` are approximate. IVF is trained on first add."""
        if self.ann_backend == "ivf":
            quantizer = faiss.IndexFlatIP(self.dim)
            index = faiss.IndexIVFFlat(
                quantizer, self.dim, self.ann_nlist, faiss.METRIC_INNER_PRODUCT
            )
            index.nprobe = self.ann_nprobe
            return index
        if self.ann_backend == "hnsw":
            return faiss.IndexHNSWFlat(
                self.dim, self.ann_hnsw_m, faiss.METRIC_INNER_PRODUCT
            )
        return faiss.IndexFlatIP(self.dim)

    def _train_if_needed(self, vectors: np.ndarray) -> None:
        """Train an IVF index on its first batch (nlist capped at the sample count)."""
        index = self.index
        if index is None or getattr(index, "is_trained", True):
            return
        n = int(vectors.shape[0])
        if n == 0:
            return
        if isinstance(index, faiss.IndexIVFFlat) and index.nlist > n:
            index.nlist = max(1, n)
        index.train(vectors)

    def load(self, ids: List[str]) -> bool:
        if not self.index_path.exists():
            return False
        try:
            index = faiss.read_index(str(self.index_path))
        except Exception:  # noqa: BLE001 - unreadable index -> rebuild
            return False
        if getattr(index, "d", None) != self.dim:
            logger.info(
                "Saved index dimension (%s) does not match provider dimension (%s); "
                "rebuilding index.",
                getattr(index, "d", None),
                self.dim,
            )
            return False
        self.index = index
        return True

    def create_empty(self) -> None:
        self.index = self._new_index()

    def reset(self) -> None:
        self.index = self._new_index()

    def add(self, ids, vectors, texts, metas) -> None:
        if self.index is None:
            self.index = self._new_index()
        self._train_if_needed(vectors)
        self.index.add(vectors)

    def save(self) -> None:
        if self.index is not None:
            faiss.write_index(self.index, str(self.index_path))

    def search(self, queries: np.ndarray, k: int) -> List[Hits]:
        if self.index is None or k <= 0:
            return [[] for _ in range(len(queries))]
        scores, idxs = self.index.search(queries, k)
        return [
            [(int(i), float(s)) for s, i in zip(srow, irow) if i != -1]
            for srow, irow in zip(scores, idxs)
        ]

    def describe(self) -> Dict[str, Any]:
        return {"provider": self.name, "ann": self.ann_backend}


# ---------------------------------------------------------------------------
# Pinecone (managed, over REST)
# ---------------------------------------------------------------------------
PINECONE_API_VERSION = "2026-04"
PINECONE_CONTROL_URL = "https://api.pinecone.io"
_MAX_TOP_K = 10_000  # Pinecone's topK ceiling (without metadata/values)
_UPSERT_MAX_VECTORS = 1000
_UPSERT_MAX_BYTES = 1_800_000  # requests are capped at 2 MB
_METADATA_MAX_BYTES = 38_000  # records are capped at 40 KB of metadata
_FETCH_BATCH = 40  # ids per fetch (they go in the query string)
_LIST_LIMIT = 100
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def _round(vectors: np.ndarray) -> List[List[float]]:
    """Vectors as JSON-friendly lists; 7 decimals is below float32 precision
    for unit vectors and keeps request bodies small."""
    return np.round(np.asarray(vectors, dtype=np.float64), 7).tolist()


class PineconeBackend(DenseBackend):
    """Vectors in a Pinecone serverless index; chunk ids are content hashes."""

    name = "pinecone"
    meta_file = "pinecone_meta.json"
    unique_ids = True

    def __init__(
        self,
        *,
        api_key: str,
        index_name: str,
        namespace_prefix: str = "kbr",
        host: Optional[str] = None,
        cloud: str = "aws",
        region: str = "us-east-1",
        create_index: bool = True,
        client: Optional[Any] = None,
        timeout: float = 30.0,
        workers: int = 8,
        retries: int = 2,
        retry_backoff: float = 0.5,
        ready_timeout: float = 120.0,
    ) -> None:
        if not api_key:
            raise VectorStoreError(
                "VECTOR_STORE_PROVIDER=pinecone needs PINECONE_API_KEY."
            )
        if not index_name:
            raise VectorStoreError(
                "VECTOR_STORE_PROVIDER=pinecone needs PINECONE_INDEX."
            )
        import httpx

        self._httpx = httpx
        self._http = client or httpx.Client(
            timeout=httpx.Timeout(timeout, connect=10.0)
        )
        self._headers = {
            "Api-Key": api_key,
            "X-Pinecone-Api-Version": PINECONE_API_VERSION,
            "Accept": "application/json",
        }
        self.index_name = index_name
        self.namespace_prefix = namespace_prefix or "kbr"
        self.host = self._base(host) if host else None
        self.cloud = cloud
        self.region = region
        self.create_index = create_index
        self.workers = max(1, workers)
        self.retries = max(0, retries)
        self.retry_backoff = max(0.0, retry_backoff)
        self.ready_timeout = ready_timeout
        self.dim = 0
        self.namespace = self.namespace_prefix
        self.error: Optional[str] = None
        self._ids: List[str] = []
        self._pos: Dict[str, int] = {}
        self._ready = False

    # -- plumbing -----------------------------------------------------------
    @staticmethod
    def _base(host: str) -> str:
        host = host.strip().rstrip("/")
        return host if host.startswith(("https://", "http://")) else f"https://{host}"

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        """One API call with retries on 429/5xx and network errors; JSON or None."""
        attempt = 0
        while True:
            try:
                resp = self._http.request(method, url, headers=self._headers, **kwargs)
            except self._httpx.HTTPError as exc:
                if attempt < self.retries:
                    attempt += 1
                    time.sleep(self.retry_backoff * 2 ** (attempt - 1))
                    continue
                raise VectorStoreError(f"Pinecone is unreachable: {exc}") from exc
            if resp.status_code in _RETRY_STATUS and attempt < self.retries:
                attempt += 1
                time.sleep(self.retry_backoff * 2 ** (attempt - 1))
                continue
            return resp

    def _json(self, method: str, url: str, ok=(200,), **kwargs: Any) -> Any:
        resp = self._request(method, url, **kwargs)
        if resp.status_code in (401, 403):
            raise VectorStoreError("Pinecone rejected the API key (PINECONE_API_KEY).")
        if resp.status_code not in ok:
            raise VectorStoreError(
                f"Pinecone {method} {url.split('?')[0]} failed: HTTP {resp.status_code} "
                f"{resp.text[:200]}"
            )
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError as exc:
            raise VectorStoreError("Pinecone returned a non-JSON response.") from exc

    def _data(self, path: str) -> str:
        if not self.host:
            raise VectorStoreError("Pinecone index host is unknown.")
        return f"{self.host}{path}"

    # -- index lifecycle ----------------------------------------------------
    def configure(self, dim: int, model: Optional[str], version: int) -> None:
        self.dim = dim
        fp = hashlib.sha256(f"{model or 'unknown'}:{dim}".encode()).hexdigest()[:8]
        self.namespace = f"{self.namespace_prefix}-v{version}-{fp}"

    def fingerprint(self) -> Dict[str, Any]:
        return {
            "backend": self.name,
            "index": self.index_name,
            "namespace": self.namespace,
        }

    def _check_dimension(self, dimension: Any) -> None:
        if dimension is not None and int(dimension) != self.dim:
            raise VectorStoreError(
                f"Pinecone index '{self.index_name}' has dimension {dimension}, but the "
                f"embedding provider produces {self.dim}. Set PINECONE_INDEX to an index "
                f"of dimension {self.dim} (or to a new name, which is created)."
            )

    def _describe_index(self) -> Optional[dict]:
        resp = self._request("GET", f"{PINECONE_CONTROL_URL}/indexes/{self.index_name}")
        if resp.status_code == 404:
            return None
        if resp.status_code in (401, 403):
            raise VectorStoreError("Pinecone rejected the API key (PINECONE_API_KEY).")
        if resp.status_code != 200:
            raise VectorStoreError(
                f"Could not describe Pinecone index '{self.index_name}': HTTP {resp.status_code}"
            )
        return resp.json()

    def _create(self) -> None:
        logger.info(
            "Creating Pinecone index %s (dim=%d, %s/%s)",
            self.index_name,
            self.dim,
            self.cloud,
            self.region,
        )
        self._json(
            "POST",
            f"{PINECONE_CONTROL_URL}/indexes",
            ok=(200, 201, 202, 409),  # 409: created concurrently
            json={
                "name": self.index_name,
                "vector_type": "dense",
                "dimension": self.dim,
                "metric": "cosine",
                "spec": {"serverless": {"cloud": self.cloud, "region": self.region}},
                "deletion_protection": "disabled",
                "tags": {"app": "chattamai"},
            },
        )

    def _ensure_index(self) -> None:
        """Resolve the data-plane host, creating the index when allowed."""
        if self._ready:
            return
        if self.host:  # explicit host: validate through the data plane only
            stats = self._json("POST", self._data("/describe_index_stats"), json={})
            self._check_dimension(stats.get("dimension"))
            self._ready = True
            return
        info = self._describe_index()
        if info is None:
            if not self.create_index:
                raise VectorStoreError(
                    f"Pinecone index '{self.index_name}' does not exist "
                    "(PINECONE_CREATE_INDEX is off)."
                )
            self._create()
            info = self._describe_index()
        deadline = time.monotonic() + self.ready_timeout
        while info is not None and not (info.get("status") or {}).get("ready"):
            if time.monotonic() > deadline:
                raise VectorStoreError(
                    f"Pinecone index '{self.index_name}' is not ready."
                )
            time.sleep(2.0)
            info = self._describe_index()
        if info is None or not info.get("host"):
            raise VectorStoreError(f"Pinecone index '{self.index_name}' has no host.")
        self._check_dimension(info.get("dimension"))
        metric = str(info.get("metric") or "cosine").lower()
        if metric not in ("cosine", "dotproduct"):
            raise VectorStoreError(
                f"Pinecone index '{self.index_name}' uses metric '{metric}'; "
                "cosine or dotproduct is required."
            )
        self.host = self._base(info["host"])
        self._ready = True

    def _count(self) -> int:
        stats = self._json("POST", self._data("/describe_index_stats"), json={})
        ns = (stats.get("namespaces") or {}).get(self.namespace) or {}
        return int(ns.get("vectorCount") or ns.get("vector_count") or 0)

    def _remember(self, ids: Sequence[str]) -> None:
        self._ids = list(ids)
        self._pos = {cid: i for i, cid in enumerate(self._ids)}

    # -- DenseBackend -------------------------------------------------------
    def load(self, ids: List[str]) -> bool:
        self._ensure_index()
        count = self._count()
        if count != len(ids):
            if ids:
                logger.info(
                    "Pinecone namespace %s holds %d vectors, local cache %d; restoring",
                    self.namespace,
                    count,
                    len(ids),
                )
            return False
        self._remember(ids)
        return True

    def restore(self) -> Optional[List[Tuple[str, dict]]]:
        self._ensure_index()
        ids: List[str] = []
        token: Optional[str] = None
        while True:
            params: Dict[str, Any] = {"namespace": self.namespace, "limit": _LIST_LIMIT}
            if token:
                params["paginationToken"] = token
            page = self._json("GET", self._data("/vectors/list"), params=params)
            ids += [v["id"] for v in page.get("vectors") or [] if v.get("id")]
            token = (page.get("pagination") or {}).get("next")
            if not token:
                break
        if not ids:
            self._remember([])
            return []

        def fetch(batch: List[str]) -> Dict[str, Any]:
            params = [("ids", i) for i in batch] + [("namespace", self.namespace)]
            return (
                self._json("GET", self._data("/vectors/fetch"), params=params).get(
                    "vectors"
                )
                or {}
            )

        batches = [ids[i : i + _FETCH_BATCH] for i in range(0, len(ids), _FETCH_BATCH)]
        records: Dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for part in pool.map(fetch, batches):
                records.update(part)
        rows: List[Tuple[int, str, str, dict]] = []
        for cid in ids:
            md = (records.get(cid) or {}).get("metadata") or {}
            if "text" not in md:
                logger.warning(
                    "Pinecone record %s has no stored text; cannot restore", cid
                )
                return None
            try:
                meta = json.loads(md.get("meta") or "{}")
            except ValueError:
                return None
            rows.append((int(md.get("ord", 0)), cid, md["text"], meta))
        rows.sort(key=lambda r: (r[0], r[1]))
        self._remember([r[1] for r in rows])
        logger.info(
            "Restored %d chunks from Pinecone namespace %s", len(rows), self.namespace
        )
        return [(text, meta) for _, _, text, meta in rows]

    def create_empty(self) -> None:
        self._remember([])

    def reset(self) -> None:
        self._ensure_index()
        resp = self._request(
            "POST",
            self._data("/vectors/delete"),
            json={"deleteAll": True, "namespace": self.namespace},
        )
        if resp.status_code not in (200, 202, 404):  # 404: namespace already empty
            raise VectorStoreError(f"Pinecone delete failed: HTTP {resp.status_code}")
        self._remember([])

    def _records(self, ids, vectors, texts, metas) -> List[dict]:
        out = []
        start = len(self._ids)
        for i, (cid, values) in enumerate(zip(ids, _round(vectors))):
            meta_json = json.dumps(metas[i], ensure_ascii=False, default=str)
            md: Dict[str, Any] = {"ord": start + i, "meta": meta_json, "text": texts[i]}
            if (
                len(texts[i].encode("utf-8")) + len(meta_json.encode("utf-8"))
                > _METADATA_MAX_BYTES
            ):
                # Too large for Pinecone metadata: searchable, but not restorable.
                md = {"ord": start + i, "meta": "{}"}
            out.append({"id": cid, "values": values, "metadata": md})
        return out

    def add(self, ids, vectors, texts, metas) -> None:
        self._ensure_index()
        batch: List[dict] = []
        size = 0
        for record in self._records(ids, vectors, texts, metas):
            rsize = len(json.dumps(record))
            if batch and (
                len(batch) >= _UPSERT_MAX_VECTORS or size + rsize > _UPSERT_MAX_BYTES
            ):
                self._upsert(batch)
                batch, size = [], 0
            batch.append(record)
            size += rsize
        if batch:
            self._upsert(batch)
        self._remember(self._ids + list(ids))

    def _upsert(self, records: List[dict]) -> None:
        self._json(
            "POST",
            self._data("/vectors/upsert"),
            json={"vectors": records, "namespace": self.namespace},
        )

    def search(self, queries: np.ndarray, k: int) -> List[Hits]:
        if k <= 0 or not self._ids:
            return [[] for _ in range(len(queries))]
        self._ensure_index()
        top_k = min(k, _MAX_TOP_K)
        vectors = _round(queries)

        def one(vector: List[float]) -> Hits:
            out = self._json(
                "POST",
                self._data("/query"),
                json={
                    "namespace": self.namespace,
                    "vector": vector,
                    "topK": top_k,
                    "includeValues": False,
                    "includeMetadata": False,
                },
            )
            hits = []
            for match in out.get("matches") or []:
                pos = self._pos.get(match.get("id"))
                if pos is not None:  # ignore vectors this replica has not indexed
                    hits.append((pos, float(match.get("score") or 0.0)))
            return hits

        if len(vectors) == 1:
            return [one(vectors[0])]
        with ThreadPoolExecutor(max_workers=min(self.workers, len(vectors))) as pool:
            return list(pool.map(one, vectors))

    def describe(self) -> Dict[str, Any]:
        return {
            "provider": self.name,
            "index": self.index_name,
            "namespace": self.namespace,
        }


def make_dense_backend(settings: Any, index_dir: Path) -> DenseBackend:
    """The backend selected by ``VECTOR_STORE_PROVIDER`` (raises VectorStoreError)."""
    provider = (getattr(settings, "vector_store_provider", "faiss") or "faiss").lower()
    if provider == "faiss":
        return FaissBackend(index_dir)  # exact flat index, as before
    if provider == "pinecone":
        return PineconeBackend(
            api_key=settings.pinecone_api_key or "",
            index_name=settings.pinecone_index,
            namespace_prefix=settings.pinecone_namespace,
            host=settings.pinecone_host,
            cloud=settings.pinecone_cloud,
            region=settings.pinecone_region,
            create_index=settings.pinecone_create_index,
            timeout=settings.pinecone_timeout,
        )
    raise VectorStoreError(
        f"Unknown VECTOR_STORE_PROVIDER '{provider}' (use faiss or pinecone)."
    )
