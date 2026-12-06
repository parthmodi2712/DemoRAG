"""Question answering: retrieve -> rerank -> refusal gate -> LLM -> validated sources."""

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache

from pydantic import BaseModel, Field

from demorag.config import Settings, get_settings
from demorag.rag.llm import classify_llm_exception, get_chat_model
from demorag.rag.prompts import SYSTEM_PROMPT, USER_TEMPLATE, format_context
from demorag.rag.reranker import CrossEncoderReranker
from demorag.rag.retriever import Candidate, HybridRetriever

log = logging.getLogger(__name__)


class LLMAnswer(BaseModel):
    """Structured output requested from the LLM."""

    answerable: bool = Field(description="true only if the excerpts contain the answer")
    answer: str = Field(default="", description="the answer in markdown; empty if not answerable")
    citations: list[str] = Field(default_factory=list, description="ids of excerpts used, e.g. ['S1','S2']")


@dataclass
class Source:
    page_title: str
    section: str
    url: str

    def to_dict(self) -> dict:
        return {"page_title": self.page_title, "section": self.section, "url": self.url}


@dataclass
class AnswerResult:
    question: str
    answer: str
    refused: bool
    refusal_reason: str | None
    sources: list[Source]
    retrieved: list[Candidate] = field(default_factory=list)
    top_score: float | None = None

    def to_dict(self, debug: bool = False) -> dict:
        d = {
            "question": self.question,
            "answer": self.answer,
            "refused": self.refused,
            "refusal_reason": self.refusal_reason,
            "sources": [s.to_dict() for s in self.sources],
            "top_score": None if self.top_score is None else round(self.top_score, 4),
        }
        if debug:
            d["retrieved"] = [c.to_dict() for c in self.retrieved]
        return d


REFUSAL_TEXT = "I can't answer that from the indexed documentation."
_CITE_RE = re.compile(r"\bS(\d+)\b")
_BRACKET_CITE_RE = re.compile(r"\s?\[\s*S\d+(?:\s*,\s*S\d+)*\s*\]")


def _source(c: Candidate) -> Source:
    m = c.metadata
    title, path = m.get("page_title", ""), m.get("section_path", "")
    section = path[len(title) + 3:] if path.startswith(title + " > ") else "(introduction)"
    return Source(page_title=title, section=section, url=m.get("source_url", m.get("url", "")))


def _dedupe_sources(cands: list[Candidate]) -> list[Source]:
    seen, out = set(), []
    for c in cands:
        s = _source(c)
        if (s.url, s.section) not in seen:
            seen.add((s.url, s.section))
            out.append(s)
    return out


class RAGService:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.retriever = HybridRetriever(self.settings)
        self._reranker: CrossEncoderReranker | None = None

    @property
    def reranker(self) -> CrossEncoderReranker:
        # Loaded on first use (the API loads it at startup), so tests can skip it.
        if self._reranker is None:
            self._reranker = CrossEncoderReranker(self.settings.rerank_model)
        return self._reranker

    # ---------- retrieval only (used by eval) ----------
    def retrieve(self, question: str) -> list[Candidate]:
        cands = self.retriever.retrieve(question)[: self.settings.rerank_candidates]
        return self.reranker.rerank(question, cands)

    # ---------- full answer ----------
    def answer(self, question: str) -> AnswerResult:
        question = question.strip()
        ranked = self.retrieve(question)
        context = ranked[: self.settings.context_k]
        top = context[0].rerank_score if context else None

        # Gate 1: nothing relevant retrieved -> refuse without spending an LLM call
        if not context or top < self.settings.refusal_threshold:
            return AnswerResult(question, REFUSAL_TEXT, True, "no_relevant_context", [], context, top)

        # Gate 2: the LLM decides whether the excerpts actually answer the question
        ctx_text, labels = format_context(context)
        llm = get_chat_model(self.settings).with_structured_output(LLMAnswer)
        try:
            out: LLMAnswer = llm.invoke(
                [("system", SYSTEM_PROMPT), ("human", USER_TEMPLATE.format(context=ctx_text, question=question))]
            )
        except Exception as exc:
            raise classify_llm_exception(exc) from exc
        if out is None:
            raise classify_llm_exception(RuntimeError("LLM returned no parseable structured output"))

        if not out.answerable or not out.answer.strip():
            return AnswerResult(question, REFUSAL_TEXT, True, "not_in_documentation", [], context, top)

        # Sources come from citations the LLM gave, checked against what was retrieved.
        cited = []
        for c in out.citations:
            for num in _CITE_RE.findall(c) or ([c] if c in labels else []):
                label = f"S{num}" if num.isdigit() else num
                if label in labels and labels[label] not in cited:
                    cited.append(labels[label])
        if not cited:  # answer without valid citations -> fall back to the best excerpt
            cited = [context[0]]
        answer = _BRACKET_CITE_RE.sub("", out.answer).strip()
        return AnswerResult(question, answer, False, None, _dedupe_sources(cited), context, top)


@lru_cache
def get_service() -> RAGService:
    """The one shared RAGService (created on first call)."""
    return RAGService()
