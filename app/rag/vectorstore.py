"""FAISS-backed vector store for Kerala Building Rules chunks.

Embeddings are L2-normalised and stored in a flat inner-product index, so the
returned "score" is a true cosine similarity in [-1, 1] where *higher means
more similar*. Chunk metadata (including a stable content hash used to make
re-ingestion idempotent) is kept alongside the index as JSON.

Hybrid retrieval (T3.3): alongside the dense cosine index the store keeps a
BM25 lexical index over the same chunks. ``similarity_search`` (hybrid, the
default) fuses the two signals — a min-max-normalised dense cosine score and a
non-negative, bounded BM25 score — into a single deterministic score weighted
toward the dense path (``hybrid_weight``). Dense-only retrieval (the previous
behaviour) is preserved via ``dense_only_search`` and by passing
``use_hybrid=False``. An optional approximate-nearest-neighbour (ANN) dense
index (IVF flat / HNSW) is selectable behind ``ann_backend``; the exact
``IndexFlatIP`` flat index stays the default.

Contextual chunks (v4): a chunk whose metadata carries a ``context`` (its heading
breadcrumb, see app/rag/structure.py) is embedded and lexically indexed as
``context + text``, so it is findable by the words of its headings; the stored
and returned text stays the bare excerpt. ``score_queries`` scores a batch of
queries against every chunk in one embedding call and exposes the dense,
lexical and fused channels separately - the primitive the multi-query retriever
(app/rag/retrieval.py) and the search "explain" view are built on.

Where the vectors live is a pluggable backend (app/rag/vector_backends.py):
FAISS in ``INDEX_DIR`` by default, or Pinecone (``VECTOR_STORE_PROVIDER``). The
store keeps the chunk texts, metadata and BM25 index itself, so hybrid scoring
is identical across backends.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

import numpy as np

from app.rag.embeddings import EmbeddingProvider, l2_normalize
from app.rag.lexicon import expand_query_tokens, tokenize
from app.rag.vector_backends import DenseBackend, FaissBackend, VectorStoreError

logger = logging.getLogger(__name__)

# Bump when the on-disk layout or similarity semantics change. A saved index
# whose version does not match is ignored and rebuilt, so we never mix old
# L2-distance vectors with new cosine-similarity vectors. 2 -> 3 introduces
# hybrid (BM25 + cosine) retrieval and the optional ANN dense index. 3 -> 4:
# chunks are structure-aware and embedded together with their heading context,
# so vectors written by v3 are not comparable. 4 -> 5: chunks are embedded as
# passages (input_type) by nvidia/nemotron-3.5-embed-1b, which replaced the
# retired nemotron-3-embed-1b; searches embed as queries.
_INDEX_VERSION = 5

# BM25 is a pure-python optional dependency. If it is not installed we degrade
# gracefully to dense-only retrieval (``hybrid_available`` is False).
try:  # pragma: no cover - exercised indirectly when rank_bm25 is absent
    from rank_bm25 import BM25Okapi
except Exception:  # noqa: BLE001 - any import failure -> dense-only fallback
    BM25Okapi = None  # type: ignore[assignment]


def _tokenize(text: str) -> List[str]:
    """Normalised tokens for the BM25 lexical index (see app/rag/lexicon.py)."""
    return tokenize(text)


_RULE_LABEL_RE = re.compile(
    r"^(?:(?:Rule|Section|Regulation|Clause)\s+\d|\d+(?:\.\d+)*$)"
)


def _index_text(text: str, meta: Optional[dict]) -> str:
    """The text a chunk is embedded and lexically indexed as.

    A chunk's heading breadcrumb (``meta["context"]``) is prepended so the
    chunk matches queries phrased in the words of its headings.
    """
    context = (meta or {}).get("context")
    return f"{context}\n{text}" if context else text


@dataclass
class QueryScores:
    """Per-chunk scores of one query, aligned with chunk ids."""

    query: str
    dense: List[float]  # cosine similarity, [-1, 1]
    lexical: List[float]  # BM25 scaled to [0, 1] for this query
    fused: List[float]  # the hybrid ranking score


def _minmax_normalize(scores: List[float]) -> List[float]:
    """Scale scores to [0, 1]; a constant series maps to all-ones (all equal).

    Used for the dense cosine contribution so it is comparable in scale to the
    bounded BM25 contribution before fusion.
    """
    if not scores:
        return []
    lo = min(scores)
    hi = max(scores)
    if hi - lo < 1e-9:
        return [1.0] * len(scores)
    span = hi - lo
    return [(s - lo) / span for s in scores]


def _max_normalize(scores: List[float]) -> List[float]:
    """Shift to non-negative, then scale to [0, 1] by the max (0.0 if ~0).

    BM25 (``BM25Okapi``) can yield small negative scores for very common terms,
    so we first subtract the per-query minimum to make every score >= 0 while
    preserving relative order, then divide by the max. Dividing by the max keeps
    a hard top score near 1.0 even when only a single chunk is indexed (where
    min-max would collapse to 0).
    """
    if not scores:
        return []
    lo = min(scores)
    shifted = [s - lo for s in scores]
    hi = max(shifted)
    if hi < 1e-9:
        return [0.0] * len(scores)
    return [s / hi for s in shifted]


def default_hybrid_weight() -> float:
    """Dense-vs-BM25 fusion weight, overridable via ``RAG_HYBRID_WEIGHT``.

    The returned weight is the fraction of the fused score contributed by the
    dense cosine signal; the remainder is the BM25 (lexical) signal. Defaults
    to 0.7 (dense weighted higher), clamped to [0, 1].
    """
    raw = os.getenv("RAG_HYBRID_WEIGHT", "0.7")
    try:
        value = float(raw)
    except ValueError:
        return 0.7
    return max(0.0, min(1.0, value))


def default_ann_backend() -> Optional[str]:
    """Optional ANN backend from ``RAG_ANN_BACKEND``: ``None``/``"flat"`` (exact,
    the default), ``"ivf"`` (IndexIVFFlat), or ``"hnsw"`` (IndexHNSWFlat)."""
    raw = os.getenv("RAG_ANN_BACKEND", "").strip().lower()
    return raw or None


def _content_hash(text: str) -> str:
    """Stable hash of the raw chunk text — the dedup key for idempotent ingest."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _chunk_ids(texts: List[str], metas: List[dict]) -> List[str]:
    """Each chunk's id (its content hash) as stored with the vectors."""
    return [
        m.get("sha256") or _content_hash(_index_text(t, m))
        for t, m in zip(texts, metas)
    ]


def _model_name(provider: object) -> Optional[str]:
    """Embedding model of a provider, looking through a caching wrapper."""
    return getattr(provider, "model", None) or getattr(
        getattr(provider, "provider", None), "model", None
    )


class RuleVectorStore:
    def __init__(
        self,
        provider: EmbeddingProvider,
        index_dir: Path,
        score_threshold: Optional[float] = None,
        *,
        hybrid_weight: Optional[float] = None,
        ann_backend: Optional[str] = None,
        ann_nlist: int = 8,
        ann_nprobe: int = 1,
        ann_hnsw_m: int = 32,
        backend: Optional[DenseBackend] = None,
    ) -> None:
        self.provider = provider
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        # Where the vectors live. Default: FAISS in index_dir; the optional ANN
        # variants ("ivf"/"hnsw") are FAISS options.
        self.backend: DenseBackend = backend or FaissBackend(
            self.index_dir,
            ann_backend=ann_backend,
            ann_nlist=ann_nlist,
            ann_nprobe=ann_nprobe,
            ann_hnsw_m=ann_hnsw_m,
        )
        self.backend.configure(provider.dim, _model_name(provider), _INDEX_VERSION)
        self.index_path = self.index_dir / "rules.faiss"
        self.meta_path = self.index_dir / self.backend.meta_file
        # Minimum cosine similarity for a hit to be returned. None = no filter.
        self.score_threshold = score_threshold
        # --- Hybrid retrieval (T3.3) -------------------------------------
        # Dense-vs-lexical fusion weight (dense share of the fused score).
        self.hybrid_weight = (
            default_hybrid_weight() if hybrid_weight is None else hybrid_weight
        )
        self._loaded = False
        self._texts: List[str] = []
        self._metas: List[dict] = []
        self._hashes: set[str] = set()
        self._bm25: Optional[object] = None  # BM25Okapi instance, rebuilt lazily
        # Derived, in-memory only: what each chunk is indexed as (context +
        # text) and its token set (for redundancy checks during retrieval).
        self._index_texts: List[str] = []
        self._token_sets: List[FrozenSet[str]] = []

    # -- backend introspection ---------------------------------------------
    @property
    def ann_backend(self) -> str:
        """FAISS index flavour (flat | ivf | hnsw), else the backend name."""
        return getattr(self.backend, "ann_backend", self.backend.name)

    @property
    def _index(self):
        """The in-process FAISS index (None for a remote backend)."""
        return getattr(self.backend, "index", None)

    @property
    def backend_error(self) -> Optional[str]:
        """Why the vector backend could not be loaded, if it could not."""
        return self.backend.error

    def describe_backend(self) -> Dict[str, object]:
        return self.backend.describe()

    # -- lexical (BM25) index ---------------------------------------------
    @property
    def hybrid_available(self) -> bool:
        """True when the BM25 dependency is importable (else dense-only)."""
        return BM25Okapi is not None

    def _rebuild_bm25(self) -> None:
        """(Re)build the BM25 index over the current chunk texts.

        Deterministic and offline. A no-op when the dependency is missing
        (store falls back to dense-only retrieval).
        """
        self._index_texts = [
            _index_text(t, m) for t, m in zip(self._texts, self._metas)
        ]
        tokenized = [_tokenize(t) for t in self._index_texts]
        self._token_sets = [frozenset(toks) for toks in tokenized]
        if not self.hybrid_available or not tokenized:
            self._bm25 = None
            return
        self._bm25 = BM25Okapi(tokenized)

    def content_version(self) -> str:
        """Fingerprint of the index contents (changes on any add/reset/rebuild).

        Derived from the set of per-chunk content hashes, so it reflects WHAT is
        indexed, not just HOW MANY items (unlike ``size``). Used as part of the
        analysis-memo key so a rebuild that swaps content but keeps the same
        count still invalidates cached analyses. Falls back to "size:N" when a
        store has no hashes (empty index).
        """
        if not self._hashes:
            return f"size:{len(self._texts)}"
        joined = "|".join(sorted(self._hashes))
        return f"content:{_content_hash(joined)}"

    # -- persistence -------------------------------------------------------
    def _read_meta(self) -> Optional[dict]:
        """The saved chunk list, or None when missing, unreadable or stale."""
        if not self.meta_path.exists():
            return None
        try:
            with open(self.meta_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (json.JSONDecodeError, OSError):
            return None
        # Reject indexes written under different semantics/versions, or for a
        # different backend location (e.g. another Pinecone namespace).
        if data.get("version") != _INDEX_VERSION:
            return None
        # Vectors from another embedding model are not comparable, even when
        # the dimension is the same (FAISS only checks the dimension).
        model = _model_name(self.provider)
        if model and data.get("model") and data["model"] != model:
            logger.info(
                "Saved index was embedded with %s, not %s; rebuilding.",
                data["model"],
                model,
            )
            return None
        for key, value in self.backend.fingerprint().items():
            if data.get(key) != value:
                return None
        return data

    def _set_chunks(
        self, texts: List[str], metas: List[dict], hashes: Optional[List[str]]
    ) -> None:
        self._texts = list(texts)
        self._metas = list(metas)
        self._hashes = set(
            hashes
            or [m.get("sha256") or _content_hash(t) for t, m in zip(texts, metas)]
        )
        self._rebuild_bm25()

    def _load(self) -> bool:
        """Load saved chunks whose vectors the backend still holds, or have the
        backend restore the chunk list (Pinecone). False -> start empty."""
        data = self._read_meta()
        try:
            if data is not None:
                texts, metas = data["texts"], data["metas"]
                if self.backend.load(_chunk_ids(texts, metas)):
                    self._set_chunks(texts, metas, data.get("hashes"))
                    self.backend.error = None
                    return True
            restored = self.backend.restore()
        except VectorStoreError as exc:
            logger.error("Vector store (%s) unavailable: %s", self.backend.name, exc)
            self.backend.error = str(exc)
            return False
        self.backend.error = None
        if restored is None:
            return False
        self._set_chunks([t for t, _ in restored], [m for _, m in restored], None)
        self._save_meta()
        return True

    def _save_meta(self) -> None:
        with open(self.meta_path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "version": _INDEX_VERSION,
                    "model": _model_name(self.provider),
                    "dim": self.provider.dim,
                    **self.backend.fingerprint(),
                    "texts": self._texts,
                    "metas": self._metas,
                    "hashes": sorted(self._hashes),
                },
                fh,
                ensure_ascii=False,
                indent=2,
            )

    def _save(self) -> None:
        if not self._loaded:
            return
        self.backend.save()
        self._save_meta()

    def load_or_create(self) -> None:
        if not self._load():
            self.backend.create_empty()
            self._set_chunks([], [], None)
        self._loaded = True

    def reset(self) -> None:
        """Drop all vectors and metadata (used for a full rebuild of the index)."""
        self.backend.reset()
        self.backend.error = None
        self._set_chunks([], [], None)
        self._loaded = True
        self._save()

    # -- mutation ----------------------------------------------------------
    def add_texts(
        self,
        texts: List[str],
        metas: Optional[List[dict]] = None,
        dedup: bool = True,
    ) -> int:
        """Embed and index ``texts``.

        When ``dedup`` is on, chunks whose content was already indexed are
        skipped, making re-ingestion of the same documents idempotent.
        Returns the number of *newly added* chunks.
        """
        if not texts:
            return 0
        if not self._loaded:
            self.load_or_create()

        keep_texts: List[str] = []
        keep_metas: List[dict] = []
        fresh: List[str] = []
        # A remote backend keys vectors by content hash, so ids must be unique.
        unique = dedup or self.backend.unique_ids
        for i, text in enumerate(texts):
            meta = metas[i] if metas else {}
            # Hash what is indexed: the same sentence under two different
            # headings is two distinct, separately retrievable chunks.
            h = _content_hash(_index_text(text, meta))
            if unique and (h in self._hashes or h in fresh):
                continue  # already indexed
            fresh.append(h)
            meta = dict(meta)
            meta.setdefault("sha256", h)
            keep_texts.append(text)
            keep_metas.append(meta)

        if not keep_texts:
            return 0

        embeddings = self.provider.embed(
            [_index_text(t, m) for t, m in zip(keep_texts, keep_metas)]
        )
        # Normalise -> inner product ranks by cosine similarity.
        embeddings = l2_normalize(np.ascontiguousarray(embeddings, dtype="float32"))
        self.backend.add(
            [m["sha256"] for m in keep_metas], embeddings, keep_texts, keep_metas
        )
        # Only now are the chunks indexed: a failed add leaves the store as it was.
        self.backend.error = None  # the backend answered: any load error is stale
        self._hashes.update(fresh)
        self._texts.extend(keep_texts)
        self._metas.extend(keep_metas)
        self._rebuild_bm25()
        self._save()
        return len(keep_texts)

    @property
    def size(self) -> int:
        return len(self._texts)

    def _embed_queries(self, queries: List[str]) -> np.ndarray:
        embed_query = getattr(self.provider, "embed_query", self.provider.embed)
        q = embed_query(list(queries))
        return l2_normalize(np.ascontiguousarray(q, dtype="float32"))

    def _dense_rows(self, queries: List[str]) -> List[List[float]]:
        """Cosine similarity of each query against every chunk (-inf = not returned)."""
        n = self.size
        rows = []
        for hits in self.backend.search(self._embed_queries(queries), n):
            dense = [float("-inf")] * n
            for idx, score in hits:
                if 0 <= idx < n:
                    dense[idx] = score
            rows.append(dense)
        return rows

    # -- retrieval ---------------------------------------------------------
    def _dense_cosine_scores(self, query: str) -> List[float]:
        """Cosine similarity of ``query`` against every indexed chunk.

        With the exact flat index this queries all ``ntotal`` vectors; with an
        ANN index it returns approximate scores (still aligned by chunk id).
        An all-``-inf`` row would make min-max fusion degenerate, so ANN misses
        are floored below.
        """
        return self._dense_rows([query])[0]

    def _bm25_scores(self, query: str) -> List[float]:
        """Raw BM25 scores (>= 0) for every indexed chunk, or all-zeros when the
        lexical index is unavailable (dense-only fallback)."""
        if not self.hybrid_available or self._bm25 is None:
            return [0.0] * self.size
        tokens = expand_query_tokens(query, _tokenize(query))
        return [float(s) for s in self._bm25.get_scores(tokens)]  # type: ignore[union-attr]

    def _fuse(self, dense_raw: List[float], bm25_raw: List[float]) -> List[float]:
        """Weighted fusion of the two channels into one score per chunk."""
        # Floor ANN misses (-inf) at the current minimum so min-max works.
        finite = [s for s in dense_raw if s != float("-inf")]
        floor = min(finite) if finite else 0.0
        dense = [s if s != float("-inf") else floor for s in dense_raw]
        if not self.hybrid_available:
            return dense
        dense_norm = _minmax_normalize(dense)
        bm25_norm = _max_normalize(bm25_raw)
        alpha = self.hybrid_weight
        return [
            alpha * dense_norm[i] + (1.0 - alpha) * bm25_norm[i]
            for i in range(len(dense))
        ]

    # -- batch scoring / introspection (used by app/rag/retrieval.py) -------
    def score_queries(self, queries: List[str]) -> List[QueryScores]:
        """Score several queries against every chunk with ONE embedding call.

        Returns one :class:`QueryScores` per query. The dense channel is the
        raw cosine similarity, the lexical channel is BM25 scaled to [0, 1]
        per query, and ``fused`` is the same hybrid score ``similarity_search``
        ranks by. Empty when the index is empty.
        """
        if self.size == 0 or not queries:
            return []
        out: List[QueryScores] = []
        for query, dense in zip(queries, self._dense_rows(list(queries))):
            bm25_raw = self._bm25_scores(query)
            fused = self._fuse(dense, bm25_raw)
            finite = [s for s in dense if s != float("-inf")]
            floor = min(finite) if finite else 0.0
            out.append(
                QueryScores(
                    query=query,
                    dense=[s if s != float("-inf") else floor for s in dense],
                    lexical=_max_normalize(bm25_raw),
                    fused=fused,
                )
            )
        return out

    def chunk(self, idx: int) -> Tuple[str, dict]:
        """The stored ``(text, meta)`` of chunk ``idx``."""
        return self._texts[idx], self._metas[idx]

    def index_text(self, idx: int) -> str:
        """What chunk ``idx`` is indexed as (heading context + text)."""
        return self._index_texts[idx]

    def token_set(self, idx: int) -> FrozenSet[str]:
        """Normalised lexical tokens of chunk ``idx`` (context included)."""
        return self._token_sets[idx]

    def document_stats(self) -> List[Dict[str, object]]:
        """Per-source summary of what is indexed: chunks, rules, pages."""
        stats: Dict[str, Dict[str, object]] = {}
        for meta in self._metas:
            source = str(meta.get("source") or "unknown")
            entry = stats.setdefault(
                source, {"source": source, "chunks": 0, "rules": set(), "pages": 0}
            )
            entry["chunks"] = int(entry["chunks"]) + 1  # type: ignore[arg-type]
            # Count rules and numbered sections ("Rule 26", "5.3"), folding
            # sub-rules and tables into their rule; chapters, appendices and
            # positional chunk ids are not rules.
            rule_id = str(meta.get("rule_id") or "")
            if _RULE_LABEL_RE.match(rule_id):
                entry["rules"].add(rule_id.split("(")[0].split(",")[0].strip())  # type: ignore[union-attr]
            page = meta.get("page")
            if isinstance(page, int) and page > int(entry["pages"]):  # type: ignore[arg-type]
                entry["pages"] = page
        return [
            {
                "source": entry["source"],
                "chunks": entry["chunks"],
                "rules": len(entry["rules"]),  # type: ignore[arg-type]
                "pages": entry["pages"] or None,
            }
            for entry in sorted(stats.values(), key=lambda e: str(e["source"]))
        ]

    def lexical_search(self, query: str, k: int = 6) -> List[Tuple[str, dict, float]]:
        """Keyword-only (BM25) retrieval; score is BM25 scaled to [0, 1].

        Chunks with no lexical match at all are never returned.
        """
        if self.size == 0:
            return []
        scores = _max_normalize(self._bm25_scores(query))
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
        return [
            (self._texts[i], self._metas[i], float(scores[i]))
            for i in order[: min(k, len(order))]
            if scores[i] > 0.0
        ]

    def similarity_search(
        self,
        query: str,
        k: int = 6,
        score_threshold: Optional[float] = None,
        use_hybrid: bool = True,
    ) -> List[Tuple[str, dict, float]]:
        """Return up to ``k`` (text, meta, score) hits, best first.

        By default this fuses the dense cosine signal with the BM25 lexical
        signal (hybrid retrieval, T3.3): both are normalised to comparable
        scales and summed with the dense path weighted ``hybrid_weight``
        (default 0.7). Fused scores retain the dense-only contract (higher =
        more similar, ``score == 1.0`` for an exact-copy query, below-threshold
        hits dropped), so existing thresholding keeps working.

        Pass ``use_hybrid=False`` (or run without the ``rank_bm25`` dependency)
        for dense-only retrieval — the previous cosine-only behaviour. The
        scoring/ordering are deterministic for a given corpus and query.

        Score semantics changed from the original raw ``IndexFlatL2`` distance
        (lower = better): embeddings are L2-normalised and stored in an inner-
        product index, so the dense score is a cosine similarity in [-1, 1]
        where **higher = more similar**. Results below ``score_threshold``
        (or the store default, sourced from the ``MIN_SCORE`` env var, default
        ``0.0``) are dropped.
        """
        if self.size == 0:
            return []
        if not use_hybrid or not self.hybrid_available:
            return self.dense_only_search(query, k=k, score_threshold=score_threshold)
        return self._hybrid_search(query, k=k, score_threshold=score_threshold)

    def _hybrid_search(
        self,
        query: str,
        k: int = 6,
        score_threshold: Optional[float] = None,
    ) -> List[Tuple[str, dict, float]]:
        """Fuse dense cosine + BM25 into a single deterministic ranking."""
        threshold = (
            score_threshold if score_threshold is not None else self.score_threshold
        )
        n = self.size
        k = min(k, n)

        fused = self._fuse(self._dense_cosine_scores(query), self._bm25_scores(query))
        # Deterministic descending sort; ties broken by index (stable).
        order = sorted(range(n), key=lambda i: (-fused[i], i))
        results: List[Tuple[str, dict, float]] = []
        for i in order[:k]:
            score = float(fused[i])
            if threshold is not None and score < threshold:
                continue
            results.append((self._texts[i], self._metas[i], score))
        return results

    def dense_only_search(
        self,
        query: str,
        k: int = 6,
        score_threshold: Optional[float] = None,
    ) -> List[Tuple[str, dict, float]]:
        """Dense-only cosine retrieval (the pre-hybrid behaviour).

        Score is the raw cosine similarity in [-1, 1] from the inner-product
        index (an exact-copy query scores ~1.0), threshold-filtered as before.
        Used when hybrid retrieval is disabled or BM25 is unavailable.
        """
        if self.size == 0:
            return []
        threshold = (
            score_threshold if score_threshold is not None else self.score_threshold
        )
        k = min(k, self.size)
        results: List[Tuple[str, dict, float]] = []
        for idx, score in self.backend.search(self._embed_queries([query]), k)[0]:
            if threshold is not None and score < threshold:
                continue
            results.append((self._texts[idx], self._metas[idx], score))
        return results
