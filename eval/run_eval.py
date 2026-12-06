"""Evaluate retrieval accuracy and refusal behaviour on labeled questions.

    python eval/run_eval.py                         # full run (retrieval + LLM answers)
    python eval/run_eval.py --retrieval-only        # no LLM calls (free, fast)
    python eval/run_eval.py --questions other.jsonl --via-api http://127.0.0.1:8000

Question file (JSONL), one object per line:
    {"id": "q01", "question": "...", "in_scope": true,
     "expected_urls": ["https://.../pods/"], "expected_anchors": ["pod-lifecycle"]}
    {"id": "o01", "question": "...", "in_scope": false}

`expected_anchors` is optional; an empty string "" means the page introduction.

Metrics
- page hit@1/@3/@5 and MRR: is a chunk from an expected page among the top-k reranked chunks
- section hit@5: is a chunk from an expected section among the top 5
- out-of-scope refusal rate: refused / out-of-scope questions
- false refusals: in-scope questions that were refused
- answer source accuracy: answered in-scope questions whose sources include an expected page
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def load_questions(path: Path) -> list[dict]:
    qs = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if line and not line.startswith("//"):
            try:
                qs.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}:{i}: invalid JSON: {exc}")
    return qs


def norm(u: str) -> str:
    from demorag.scraper.urls import normalize_url

    return normalize_url(u)


# ---------- answering backends ----------


class LocalBackend:
    def __init__(self, rate_limit_retries: int = 3):
        from demorag.rag.pipeline import get_service

        self.svc = get_service()
        self.retries = rate_limit_retries

    def retrieve(self, q):
        return [
            {"url": c.metadata["url"], "anchor": c.metadata.get("anchor", ""), "score": c.rerank_score,
             "section": c.metadata.get("section_path")}
            for c in self.svc.retrieve(q)
        ]

    def answer(self, q) -> dict:
        from demorag.errors import DemoRAGError, LLMRateLimitError

        for attempt in range(self.retries + 1):
            try:
                return self.svc.answer(q).to_dict()
            except LLMRateLimitError as exc:
                if attempt == self.retries:
                    return {"error": {"code": exc.code, "message": str(exc)}, "refused": None, "sources": []}
                wait = 20 * (attempt + 1)
                print(f"    rate limited, waiting {wait}s ...", flush=True)
                time.sleep(wait)
            except DemoRAGError as exc:
                return {"error": {"code": exc.code, "message": str(exc)}, "refused": None, "sources": []}


class ApiBackend:
    def __init__(self, base: str):
        import requests

        self.base = base.rstrip("/")
        self.http = requests

    def retrieve(self, q):
        r = self.http.post(f"{self.base}/ask", json={"question": q, "debug": True}, timeout=180)
        r.raise_for_status()
        out = []
        for c in r.json().get("retrieved", []):
            url, _, anchor = (c["url"] or "").partition("#")
            out.append({"url": url, "anchor": anchor, "score": c["rerank_score"], "section": c["section"]})
        return out

    def answer(self, q) -> dict:
        for attempt in range(4):
            r = self.http.post(f"{self.base}/ask", json={"question": q}, timeout=180)
            if r.status_code == 429:
                time.sleep(20 * (attempt + 1))
                continue
            if not r.ok:
                return {"error": r.json().get("error", {}), "refused": None, "sources": []}
            return r.json()
        return {"error": {"code": "LLM_RATE_LIMITED"}, "refused": None, "sources": []}


# ---------- evaluation ----------


def evaluate(questions, backend, retrieval_only: bool, sleep_s: float, threshold: float) -> dict:
    rows = []
    for i, q in enumerate(questions, 1):
        exp_urls = {norm(u) for u in q.get("expected_urls", [])}
        exp_anchors = q.get("expected_anchors")
        ranked = backend.retrieve(q["question"])
        page_rank = next((r for r, c in enumerate(ranked, 1) if norm(c["url"]) in exp_urls), None)
        sec_rank = None
        if exp_anchors is not None:
            sec_rank = next(
                (r for r, c in enumerate(ranked, 1) if norm(c["url"]) in exp_urls and c["anchor"] in exp_anchors),
                None,
            )
        top_score = ranked[0]["score"] if ranked else 0.0
        row = {
            "id": q["id"], "question": q["question"], "in_scope": q["in_scope"],
            "page_rank": page_rank, "section_rank": sec_rank, "top_score": top_score,
            "top_hits": [f"{c['section']} ({c['score']:.3f})" for c in ranked[:3]],
            "gate_refused": top_score < threshold,
        }
        if not retrieval_only:
            res = backend.answer(q["question"])
            row["refused"] = res.get("refused")
            row["refusal_reason"] = res.get("refusal_reason")
            row["error"] = res.get("error")
            row["answer"] = res.get("answer", "")
            row["source_urls"] = [s["url"].split("#")[0] for s in res.get("sources", [])]
            row["source_ok"] = bool({norm(u) for u in row["source_urls"]} & exp_urls) if q["in_scope"] else None
            if sleep_s:
                time.sleep(sleep_s)
        rows.append(row)
        if row.get("error"):
            mark = f"ERROR {row['error'].get('code', '')}"
        elif "refused" in row:
            mark = "refused" if row["refused"] else "answered"
        else:
            mark = ""
        print(f"[{i:>2}/{len(questions)}] {q['id']:<5} page_rank={page_rank} top={top_score:.3f} {mark}", flush=True)
    return summarize(rows, retrieval_only, threshold)


def summarize(rows, retrieval_only, threshold) -> dict:
    ins = [r for r in rows if r["in_scope"]]
    outs = [r for r in rows if not r["in_scope"]]
    n = max(len(ins), 1)

    def hit(k, key="page_rank"):
        return sum(1 for r in ins if r[key] is not None and r[key] <= k) / n

    metrics = {
        "in_scope_questions": len(ins),
        "out_of_scope_questions": len(outs),
        "page_hit@1": round(hit(1), 3),
        "page_hit@3": round(hit(3), 3),
        "page_hit@5": round(hit(5), 3),
        "page_mrr": round(sum(1 / r["page_rank"] for r in ins if r["page_rank"]) / n, 3),
        "section_hit@5": round(hit(5, "section_rank"), 3),
        "refusal_threshold": threshold,
        "gate_only_oos_refused": f"{sum(r['gate_refused'] for r in outs)}/{len(outs)}",
        "gate_only_false_refusals": f"{sum(r['gate_refused'] for r in ins)}/{len(ins)}",
    }
    failures = {
        "retrieval_misses (expected page not in top 5)": [
            {"id": r["id"], "question": r["question"], "page_rank": r["page_rank"], "top_hits": r["top_hits"]}
            for r in ins if not r["page_rank"] or r["page_rank"] > 5
        ],
        "section_misses (expected section not in top 5)": [
            {"id": r["id"], "question": r["question"], "section_rank": r["section_rank"], "top_hits": r["top_hits"]}
            for r in ins if r["page_rank"] and r["page_rank"] <= 5 and (not r["section_rank"] or r["section_rank"] > 5)
        ],
    }
    if not retrieval_only:
        answered_in = [r for r in ins if r["refused"] is False]
        metrics.update({
            "oos_correctly_refused": f"{sum(1 for r in outs if r['refused'])}/{len(outs)}",
            "oos_refusal_rate": round(sum(1 for r in outs if r["refused"]) / max(len(outs), 1), 3),
            "in_scope_false_refusals": f"{sum(1 for r in ins if r['refused'])}/{len(ins)}",
            "in_scope_answered_with_correct_source": f"{sum(1 for r in answered_in if r['source_ok'])}/{len(answered_in)}",
            "errors": sum(1 for r in rows if r.get("error")),
        })
        failures["out_of_scope_not_refused"] = [
            {"id": r["id"], "question": r["question"], "answer": (r["answer"] or "")[:300], "top_score": r["top_score"]}
            for r in outs if r["refused"] is False
        ]
        failures["in_scope_refused"] = [
            {"id": r["id"], "question": r["question"], "reason": r["refusal_reason"], "top_score": r["top_score"]}
            for r in ins if r["refused"]
        ]
        failures["answered_with_wrong_source"] = [
            {"id": r["id"], "question": r["question"], "sources": r["source_urls"]}
            for r in answered_in if not r["source_ok"]
        ]
        failures["errors"] = [{"id": r["id"], "error": r["error"]} for r in rows if r.get("error")]
    return {"metrics": metrics, "failures": failures, "rows": rows}


def print_report(result: dict) -> None:
    print("\n================ RESULTS ================")
    for k, v in result["metrics"].items():
        print(f"  {k:<42} {v}")
    print("\n================ FAILURES ===============")
    any_fail = False
    for name, items in result["failures"].items():
        if not items:
            continue
        any_fail = True
        print(f"\n-- {name}: {len(items)}")
        for it in items:
            print("   " + json.dumps(it, ensure_ascii=False))
    if not any_fail:
        print("  none")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", default=str(ROOT / "eval" / "questions.jsonl"))
    ap.add_argument("--retrieval-only", action="store_true", help="skip LLM answers (no API quota used)")
    ap.add_argument("--via-api", default=None, help="evaluate through a running API instead of in-process")
    ap.add_argument("--sleep", type=float, default=4.0, help="seconds between LLM calls (free-tier pacing)")
    ap.add_argument("--ids", default=None, help="comma-separated question ids to run (e.g. q05,o02)")
    ap.add_argument("--rate-limit-retries", type=int, default=3, help="retries after an LLM 429 (0 = none)")
    ap.add_argument("--out", default=None, help="where to save the JSON results")
    args = ap.parse_args()

    from demorag.config import get_settings

    questions = load_questions(Path(args.questions))
    if args.ids:
        wanted = {i.strip() for i in args.ids.split(",")}
        questions = [q for q in questions if q["id"] in wanted]
    backend = ApiBackend(args.via_api) if args.via_api else LocalBackend(args.rate_limit_retries)
    result = evaluate(questions, backend, args.retrieval_only, args.sleep, get_settings().refusal_threshold)
    print_report(result)

    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = "retrieval" if args.retrieval_only else "full"
    out = Path(args.out) if args.out else out_dir / f"{mode}_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved: {out}")


if __name__ == "__main__":
    main()
