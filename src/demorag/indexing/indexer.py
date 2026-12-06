"""Idempotent indexing into Chroma.

For each page:
- unchanged (same content hash already stored)  -> skipped, nothing written
- new                                           -> its chunks are added
- changed                                       -> all its old chunks are deleted, new ones added

Chunk ids are deterministic (hash of url, section anchor, position and content), and
Chroma itself is the record of what is indexed, so running indexing again never
creates duplicates.
"""

import logging
import time
from dataclasses import dataclass, field

from demorag.config import Settings, get_settings
from demorag.errors import VectorStoreError
from demorag.indexing.chunker import chunk_page, index_hash
from demorag.indexing.store import get_vectorstore
from demorag.scraper.cleaner import Page

log = logging.getLogger(__name__)

BATCH = 64


@dataclass
class IndexReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    chunks_written: int = 0
    chunks_deleted: int = 0
    total_chunks: int = 0

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _stamp(settings: Settings) -> None:
    """Touch a file so running API processes know the index changed (BM25 rebuild)."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "index_stamp").write_text(str(time.time()), encoding="utf-8")


def index_pages(pages: list[Page], settings: Settings | None = None, prune: bool = False) -> IndexReport:
    settings = settings or get_settings()
    store = get_vectorstore(settings)
    col = store._collection  # raw chromadb collection for metadata queries
    report = IndexReport()
    try:
        for page in pages:
            existing = col.get(where={"url": page.url}, include=["metadatas"])
            old_ids = existing["ids"]
            old_hashes = {m.get("page_hash") for m in existing["metadatas"]}
            fingerprint = index_hash(page, settings.chunk_target_chars, settings.chunk_max_chars, settings.embed_model)
            if old_ids and old_hashes == {fingerprint}:
                report.unchanged.append(page.url)
                continue
            chunks = chunk_page(page, settings.chunk_target_chars, settings.chunk_max_chars, settings.embed_model)
            if old_ids:
                col.delete(ids=old_ids)
                report.chunks_deleted += len(old_ids)
                report.updated.append(page.url)
            else:
                report.added.append(page.url)
            for i in range(0, len(chunks), BATCH):
                batch = chunks[i : i + BATCH]
                store.add_texts(
                    texts=[c.text for c in batch],
                    metadatas=[c.metadata for c in batch],
                    ids=[c.id for c in batch],
                )
            report.chunks_written += len(chunks)
            log.info("Indexed %s (%d chunks)", page.url, len(chunks))

        if prune:
            keep = {p.url for p in pages}
            all_meta = col.get(include=["metadatas"])
            stale_ids = [i for i, m in zip(all_meta["ids"], all_meta["metadatas"]) if m.get("url") not in keep]
            if stale_ids:
                report.removed = sorted({m["url"] for m in all_meta["metadatas"] if m.get("url") not in keep})
                col.delete(ids=stale_ids)
                report.chunks_deleted += len(stale_ids)
        report.total_chunks = col.count()
    except VectorStoreError:
        raise
    except Exception as exc:
        raise VectorStoreError(f"Indexing failed: {exc}") from exc

    if report.added or report.updated or report.removed:
        _stamp(settings)
    return report


def indexed_pages(settings: Settings | None = None) -> list[dict]:
    settings = settings or get_settings()
    try:
        col = get_vectorstore(settings)._collection
        data = col.get(include=["metadatas"])
    except VectorStoreError:
        raise
    except Exception as exc:
        raise VectorStoreError(str(exc)) from exc
    pages: dict[str, dict] = {}
    for m in data["metadatas"]:
        p = pages.setdefault(m["url"], {"url": m["url"], "title": m.get("page_title"), "chunks": 0})
        p["chunks"] += 1
    return sorted(pages.values(), key=lambda p: p["url"])
