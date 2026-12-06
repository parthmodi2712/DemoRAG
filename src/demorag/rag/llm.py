"""LLM access through LangChain's provider-agnostic `init_chat_model`.

Default: Gemini via Google AI Studio (provider `google_genai`, key in GOOGLE_API_KEY).
Any other LangChain provider works by changing LLM_PROVIDER / LLM_MODEL.
"""

import os
from functools import lru_cache

from demorag.config import Settings, get_settings
from demorag.errors import LLMAuthError, LLMConfigError, LLMError, LLMRateLimitError, LLMUnavailableError


@lru_cache
def _chat_model(provider: str, model: str, timeout: float, max_retries: int):
    from langchain.chat_models import init_chat_model

    kwargs: dict = {"timeout": timeout, "max_retries": max_retries}
    return init_chat_model(model, model_provider=provider, **kwargs)


def get_chat_model(settings: Settings | None = None):
    s = settings or get_settings()
    if s.llm_provider == "google_genai":
        if not (s.google_api_key or os.environ.get("GOOGLE_API_KEY")):
            raise LLMConfigError("GOOGLE_API_KEY is not set (get a free key at https://aistudio.google.com/apikey)")
        os.environ.setdefault("GOOGLE_API_KEY", s.google_api_key)
    try:
        return _chat_model(s.llm_provider, s.llm_model, s.llm_timeout_s, s.llm_max_retries)
    except Exception as exc:
        raise LLMConfigError(f"Cannot initialise LLM {s.llm_provider}:{s.llm_model}: {exc}") from exc


def classify_llm_exception(exc: Exception) -> LLMError:
    """Map provider SDK exceptions (which differ per provider) to our error types."""
    if isinstance(exc, LLMError):
        return exc
    msg = f"{type(exc).__name__}: {exc}"
    low = msg.lower()
    if "429" in msg or "resource_exhausted" in low or "rate limit" in low or "quota" in low:
        return LLMRateLimitError("LLM rate limit / quota exceeded. Try again shortly.")
    if any(k in low for k in ("api key", "api_key", "permission_denied", "unauthenticated", "401", "403")):
        return LLMAuthError("LLM rejected the credentials (check GOOGLE_API_KEY).")
    if "503" in msg or "unavailable" in low or "overloaded" in low or "high demand" in low:
        return LLMUnavailableError("LLM provider is temporarily unavailable (overloaded). Try again shortly.")
    if "timeout" in low or "timed out" in low or "deadline" in low:
        return LLMError("LLM request timed out.")
    return LLMError(f"LLM call failed: {msg[:300]}")
