"""Central settings, read from environment variables / .env."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # LLM
    google_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_provider: str = "google_genai"
    llm_timeout_s: float = 60
    llm_max_retries: int = 2

    # Models
    embed_model: str = "BAAI/bge-small-en-v1.5"
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    # Retrieval
    dense_k: int = 20
    bm25_k: int = 20
    rerank_candidates: int = 20
    context_k: int = 5
    refusal_threshold: float = 0.1

    # Chunking (characters; ~4 chars per token -> ~400 tokens)
    chunk_target_chars: int = 1600
    chunk_max_chars: int = 2400

    # Scraping
    user_agent: str = "DemoRAG-docs-bot/0.1 (+educational project)"
    request_delay_s: float = 1.0
    max_crawl_delay_s: float = 30.0  # robots.txt asking for a longer delay -> site is skipped
    request_timeout_s: float = 20
    allow_private_hosts: bool = False

    # Storage
    data_dir: Path = PROJECT_ROOT / "data"
    collection_name: str = "k8s_docs"
    urls_file: Path = PROJECT_ROOT / "url.txt"

    # Limits
    max_question_chars: int = 1000

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def pages_dir(self) -> Path:
        return self.data_dir / "pages"

    @property
    def chroma_dir(self) -> Path:
        return self.data_dir / "chroma"

    def resolve_paths(self) -> "Settings":
        if not self.data_dir.is_absolute():
            self.data_dir = PROJECT_ROOT / self.data_dir
        if not self.urls_file.is_absolute():
            self.urls_file = PROJECT_ROOT / self.urls_file
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings().resolve_paths()
