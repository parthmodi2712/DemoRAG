"""Cross-encoder reranker. Scores are passed through a sigmoid so they are in 0..1,
which makes a single refusal threshold meaningful."""

import logging
import threading

from demorag.rag.retriever import Candidate

log = logging.getLogger(__name__)


class CrossEncoderReranker:
    def __init__(self, model_name: str, max_length: int = 512, batch_size: int = 16):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        log.info("Loading reranker %s", model_name)
        self._torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(model_name)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_name)
        self.model.eval()
        self.max_length = max_length
        self.batch_size = batch_size
        self._lock = threading.Lock()  # the Hugging Face tokenizer is not safe to share between threads

    def score(self, query: str, passages: list[str]) -> list[float]:
        torch = self._torch
        scores: list[float] = []
        with self._lock, torch.no_grad():
            for i in range(0, len(passages), self.batch_size):
                batch = passages[i : i + self.batch_size]
                feats = self.tokenizer(
                    [query] * len(batch), batch, padding=True, truncation="only_second",
                    max_length=self.max_length, return_tensors="pt",
                )
                logits = self.model(**feats).logits
                logits = logits[:, -1] if logits.shape[-1] > 1 else logits.squeeze(-1)
                scores.extend(torch.sigmoid(logits).tolist())
        return scores

    def rerank(self, query: str, cands: list[Candidate], top_k: int | None = None) -> list[Candidate]:
        if not cands:
            return []
        for c, s in zip(cands, self.score(query, [c.text for c in cands])):
            c.rerank_score = float(s)
        ranked = sorted(cands, key=lambda c: c.rerank_score, reverse=True)
        return ranked[:top_k] if top_k else ranked
