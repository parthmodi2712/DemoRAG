"""Embeddings + Chroma vector store (persistent, embedded - no separate server)."""

import logging
import os
from functools import lru_cache

from demorag.config import Settings, get_settings
from demorag.errors import VectorStoreError

log = logging.getLogger(__name__)

# BGE models expect this instruction on queries (not on passages)
BGE_QUERY_PROMPT = "Represent this sentence for searching relevant passages: "


@lru_cache
def get_embeddings(model_name: str | None = None):
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    from langchain_huggingface import HuggingFaceEmbeddings

    name = model_name or get_settings().embed_model
    query_kwargs = {"normalize_embeddings": True}
    if "bge" in name.lower() and "m3" not in name.lower():
        query_kwargs["prompt"] = BGE_QUERY_PROMPT
    log.info("Loading embedding model %s", name)
    return HuggingFaceEmbeddings(
        model_name=name,
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True},
        query_encode_kwargs=query_kwargs,
    )


_stores: dict[str, object] = {}


def get_vectorstore(settings: Settings | None = None):
    """LangChain Chroma wrapper over a persistent local Chroma DB (cosine distance)."""
    settings = settings or get_settings()
    key = f"{settings.chroma_dir}|{settings.collection_name}"
    if key in _stores:
        return _stores[key]
    try:
        from langchain_chroma import Chroma

        settings.chroma_dir.mkdir(parents=True, exist_ok=True)
        store = Chroma(
            collection_name=settings.collection_name,
            embedding_function=get_embeddings(settings.embed_model),
            persist_directory=str(settings.chroma_dir),
            collection_metadata={"hnsw:space": "cosine"},
        )
    except Exception as exc:  # chromadb raises many different types
        raise VectorStoreError(f"Cannot open vector store: {exc}") from exc
    _stores[key] = store
    return store


def reset_store_cache() -> None:
    _stores.clear()
