"""Hybrid retrieval: dense (Chroma + BGE) and sparse (BM25), fused with Reciprocal Rank Fusion."""

import logging
import re
import threading
from dataclasses import dataclass, field

from rank_bm25 import BM25Okapi

from demorag.config import Settings, get_settings
from demorag.errors import EmptyIndexError, VectorStoreError
from demorag.indexing.store import get_vectorstore

log = logging.getLogger(__name__)

RRF_K = 60

_STOP = set(
    "a an and are as at be by can do does for from how i if in into is it its of on or "
    "should so that the their then there these this to use used using what when where which "
    "who why will with you your my me we".split()
)
_TOKEN = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens; camelCase identifiers also add their parts
    (readinessProbe -> readinessprobe, readiness, probe)."""
    out = []
    for tok in _TOKEN.findall(text):
        low = tok.lower()
        if low in _STOP:
            continue
        out.append(low)
        parts = _CAMEL.findall(tok)
        if len(parts) > 1:
            out.extend(p.lower() for p in parts if p.lower() not in _STOP)
    return out


@dataclass
class Candidate:
    id: str
    text: str
    metadata: dict
    dense_rank: int | None = None
    bm25_rank: int | None = None
    rrf: float = 0.0
    rerank_score: float | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "page_title": self.metadata.get("page_title"),
            "section": self.metadata.get("section_path"),
            "url": self.metadata.get("source_url"),
            "dense_rank": self.dense_rank,
            "bm25_rank": self.bm25_rank,
            "rrf": round(self.rrf, 5),
            "rerank_score": None if self.rerank_score is None else round(self.rerank_score, 4),
        }


class HybridRetriever:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self._lock = threading.Lock()
        self._bm25: BM25Okapi | None = None
        self._ids: list[str] = []
        self._docs: list[str] = []
        self._metas: list[dict] = []
        self._stamp: str | None = None

    # ---------- BM25 index (built from the same chunks stored in Chroma) ----------
    def _current_stamp(self) -> str:
        p = self.settings.data_dir / "index_stamp"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def _ensure_bm25(self) -> None:
        stamp = self._current_stamp()
        # The lock stops two requests (e.g. /ask during /ingest) from rebuilding BM25 at once.
        with self._lock:
            if self._bm25 is not None and stamp == self._stamp:
                return 
            try:
                data = get_vectorstore(self.settings)._collection.get(include=["documents", "metadatas"])
            except VectorStoreError:
                raise
            except Exception as exc:
                raise VectorStoreError(f"Cannot read chunks: {exc}") from exc
            if not data["ids"]:
                raise EmptyIndexError("The index is empty. Call POST /ingest to scrape and index the pages first.")
            self._ids, self._docs, self._metas = data["ids"], data["documents"], data["metadatas"]
            self._bm25 = BM25Okapi([tokenize(d) for d in self._docs])
            self._stamp = stamp
            log.info("BM25 index built over %d chunks", len(self._ids))

    def refresh(self) -> None:
        self._bm25 = None

    # ---------- search ----------
    def dense(self, query: str, k: int) -> list[tuple[str, str, dict]]:
        try:
            docs = get_vectorstore(self.settings).similarity_search(query, k=k)
        except Exception as exc:
            raise VectorStoreError(f"Vector search failed: {exc}") from exc
        # langchain-chroma returns Document.id when available
        out = []
        for d in docs:
            out.append((d.id, d.page_content, d.metadata))
        return out

    def sparse(self, query: str, k: int) -> list[tuple[str, str, dict]]:
        self._ensure_bm25()
        scores = self._bm25.get_scores(tokenize(query))
        order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
        return [(self._ids[i], self._docs[i], self._metas[i]) for i in order if scores[i] > 0]

    def retrieve(self, query: str) -> list[Candidate]:
        self._ensure_bm25()
        s = self.settings
        cands: dict[str, Candidate] = {}
        for rank, (cid, text, meta) in enumerate(self.dense(query, s.dense_k), start=1):
            c = cands.setdefault(cid, Candidate(cid, text, meta))
            c.dense_rank = rank
            c.rrf += 1.0 / (RRF_K + rank)
        for rank, (cid, text, meta) in enumerate(self.sparse(query, s.bm25_k), start=1):
            c = cands.setdefault(cid, Candidate(cid, text, meta))
            c.bm25_rank = rank
            c.rrf += 1.0 / (RRF_K + rank)
        return sorted(cands.values(), key=lambda c: c.rrf, reverse=True)
