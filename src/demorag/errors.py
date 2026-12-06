"""Domain errors, mapped to HTTP responses by the API layer."""


class DemoRAGError(Exception):
    code = "INTERNAL_ERROR"
    http_status = 500


class VectorStoreError(DemoRAGError):
    code = "VECTOR_DB_UNAVAILABLE"
    http_status = 503


class EmptyIndexError(DemoRAGError):  # nothing indexed yet: call POST /ingest
    code = "INDEX_EMPTY"
    http_status = 409


class LLMError(DemoRAGError):
    code = "LLM_ERROR"
    http_status = 502


class LLMRateLimitError(LLMError):
    code = "LLM_RATE_LIMITED"
    http_status = 429


class LLMUnavailableError(LLMError):
    code = "LLM_UNAVAILABLE"
    http_status = 503


class LLMAuthError(LLMError):
    code = "LLM_AUTH_ERROR"
    http_status = 502


class LLMConfigError(LLMError):
    code = "LLM_NOT_CONFIGURED"
    http_status = 503
