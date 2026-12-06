
from pydantic import BaseModel, Field, field_validator

from demorag.config import get_settings


class AskRequest(BaseModel):
    question: str = Field(..., description="The question to answer from the documentation")
    debug: bool = Field(False, description="Include the retrieved chunks and their scores")

    @field_validator("question")
    @classmethod
    def _check_question(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("question must contain at least 3 non-space characters")
        limit = get_settings().max_question_chars
        if len(v) > limit:
            raise ValueError(f"question must be at most {limit} characters")
        return v


class SourceOut(BaseModel):
    page_title: str
    section: str
    url: str


class AskResponse(BaseModel):
    question: str
    answer: str
    refused: bool
    refusal_reason: str | None = None
    sources: list[SourceOut]
    top_score: float | None = None
    retrieved: list[dict] | None = None


class IngestRequest(BaseModel):
    urls: list[str] | None = Field(
        None, description="URLs to scrape and index. Omit to use the project's url.txt", max_length=50
    )
    refresh: bool = Field(False, description="Re-check cached pages with a conditional GET")

    @field_validator("urls")
    @classmethod
    def _check_urls(cls, v):
        if v is None:
            return v
        v = [u.strip() for u in v if u and u.strip()]
        if not v:
            raise ValueError("urls must contain at least one non-empty URL")
        for u in v:
            if not u.lower().startswith(("http://", "https://")):
                raise ValueError(f"not an http(s) URL: {u}")
        return v


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list | dict | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
