"""FastAPI service.

POST /ask      question -> answer + sources, or a refusal (refused=true)
POST /ingest   scrape + index URLs 
GET  /pages    pages currently in the index
GET  /health   readiness of vector store, models and LLM config

"""

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from demorag.api.schemas import AskRequest, AskResponse, ErrorResponse, IngestRequest
from demorag.config import get_settings
from demorag.errors import DemoRAGError
from demorag.indexing.indexer import index_pages, indexed_pages
from demorag.rag.pipeline import get_service
from demorag.scraper.pipeline import scrape
from demorag.scraper.urls import load_urls

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("demorag.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Load models up front so the first question is not slow. Failures are not fatal:
    # /health reports them and /ask returns a clear error.
    if os.environ.get("DEMORAG_SKIP_WARMUP") != "1":
        try:
            svc = get_service()
            _ = svc.reranker
            from demorag.indexing.store import get_vectorstore

            get_vectorstore()
            log.info("Models loaded")
        except Exception as exc:
            log.warning("Warm-up failed: %s", exc)
    yield


app = FastAPI(title="DemoRAG docs Q&A", version="0.1.0", lifespan=lifespan)

ERRORS = {
    422: {"model": ErrorResponse, "description": "Invalid input"},
    409: {"model": ErrorResponse, "description": "Index is empty"},
    429: {"model": ErrorResponse, "description": "LLM rate limited"},
    502: {"model": ErrorResponse, "description": "LLM failure"},
    503: {"model": ErrorResponse, "description": "Vector DB unavailable / LLM not configured"},
}


def _error(status: int, code: str, message: str, details=None) -> JSONResponse:
    body = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status, content=body)


@app.exception_handler(DemoRAGError)
async def _domain_error(_: Request, exc: DemoRAGError):
    log.warning("%s: %s", exc.code, exc)
    return _error(exc.http_status, exc.code, str(exc))


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError):
    if any(e.get("type") == "json_invalid" for e in exc.errors()):
        return _error(422, "INVALID_INPUT", "Request body is not valid JSON")
    details = [
        {"field": ".".join(str(p) for p in e.get("loc", [])[1:]), "message": e.get("msg", "")}
        for e in exc.errors()
    ]
    msg = "; ".join(f"{d['field']}: {d['message']}" if d["field"] else d["message"] for d in details)
    return _error(422, "INVALID_INPUT", msg or "Invalid request", details)


@app.exception_handler(Exception)
async def _unhandled(_: Request, exc: Exception):
    log.exception("Unhandled error")
    return _error(500, "INTERNAL_ERROR", "Unexpected server error")


@app.post("/ask", response_model=AskResponse, response_model_exclude_none=True, responses=ERRORS)
def ask(req: AskRequest):
    result = get_service().answer(req.question)
    return result.to_dict(debug=req.debug)


@app.post("/ingest", responses=ERRORS)
def ingest(req: IngestRequest | None = None):
    req = req or IngestRequest()
    settings = get_settings()
    urls = req.urls if req.urls is not None else load_urls(settings.urls_file)
    pages, scrape_report = scrape(urls, settings, refresh=req.refresh, report_name="last_ingest_report.json")
    index_report = index_pages(pages, settings)
    get_service().retriever.refresh()
    return {"scrape": scrape_report.to_dict(), "index": index_report.to_dict()}


@app.get("/pages", responses=ERRORS)
def pages():
    return {"pages": indexed_pages()}


@app.get("/health")
def health():
    settings = get_settings()
    status = {"status": "ok", "vector_store": "ok", "indexed_chunks": 0, "llm_configured": True}
    try:
        from demorag.indexing.store import get_vectorstore

        status["indexed_chunks"] = get_vectorstore()._collection.count()
    except Exception as exc:
        status["vector_store"] = f"error: {exc}"
        status["status"] = "degraded"
    if settings.llm_provider == "google_genai" and not (settings.google_api_key or os.environ.get("GOOGLE_API_KEY")):
        status["llm_configured"] = False
        status["status"] = "degraded"
    status["llm"] = f"{settings.llm_provider}:{settings.llm_model}"
    if status["indexed_chunks"] == 0 and status["vector_store"] == "ok":
        status["status"] = "degraded"
        status["hint"] = "Index is empty - call POST /ingest (no body = scrape and index url.txt)"
    code = 200 if status["status"] == "ok" else 503
    return JSONResponse(status_code=code, content=status)
