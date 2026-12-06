"""Scrape step: URL list -> polite fetch -> clean -> data/pages/*.json (+ .md)."""

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from demorag.config import Settings
from demorag.scraper.cleaner import Page, clean_html, page_markdown
from demorag.scraper.fetcher import PoliteFetcher
from demorag.scraper.urls import InvalidURLError, assert_public_host, dedupe_urls

log = logging.getLogger(__name__)


def page_slug(url: str) -> str:
    parts = urlsplit(url)
    s = f"{parts.hostname}{parts.path}".strip("/")
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower() or "index"


@dataclass
class ScrapeReport:
    started_at: str
    input_count: int = 0
    pages: list[dict] = field(default_factory=list)  # successfully scraped
    duplicates: dict[str, str] = field(default_factory=dict)
    failed: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "started_at": self.started_at,
            "input_count": self.input_count,
            "scraped": len(self.pages),
            "duplicates_skipped": len(self.duplicates),
            "failed_count": len(self.failed),
            "pages": self.pages,
            "duplicates": self.duplicates,
            "failed": self.failed,
        }


def scrape(
    urls: list[str], settings: Settings, refresh: bool = False, report_name: str = "scrape_report.json"
) -> tuple[list[Page], ScrapeReport]:
    report = ScrapeReport(started_at=datetime.now(timezone.utc).isoformat(), input_count=len(urls))
    plan = dedupe_urls(urls)
    report.duplicates.update(plan.duplicates)
    for raw, err in plan.invalid.items():
        report.failed.append({"url": raw, "status": "invalid", "error": err})

    fetcher = PoliteFetcher(
        cache_dir=settings.raw_dir,
        user_agent=settings.user_agent,
        delay_s=settings.request_delay_s,
        timeout_s=settings.request_timeout_s,
        max_crawl_delay_s=settings.max_crawl_delay_s,
    )
    settings.pages_dir.mkdir(parents=True, exist_ok=True)

    pages: list[Page] = []
    seen_final: set[str] = set()
    for url in plan.unique:
        if not settings.allow_private_hosts:
            try:
                assert_public_host(url)
            except InvalidURLError as exc:
                report.failed.append({"url": url, "status": "invalid", "error": str(exc)})
                continue
        res = fetcher.fetch(url, refresh=refresh)
        if not res.ok:
            log.warning("Skip %s: %s %s", url, res.status, res.error)
            report.failed.append({"url": url, "status": res.status, "http_status": res.http_status, "error": res.error})
            continue
        if res.final_url in seen_final:  # two inputs redirecting to the same page
            report.duplicates[url] = res.final_url
            continue
        seen_final.add(res.final_url)

        html = Path(res.html_path).read_text(encoding="utf-8")
        page = clean_html(html, res.final_url)
        if not page.sections:
            report.failed.append({"url": url, "status": "empty", "error": "No content after cleaning"})
            continue
        slug = page_slug(page.url)
        (settings.pages_dir / f"{slug}.json").write_text(
            json.dumps(page.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (settings.pages_dir / f"{slug}.md").write_text(page_markdown(page), encoding="utf-8")
        pages.append(page)
        report.pages.append({
            "url": page.url, "title": page.title, "fetch_status": res.status,
            "sections": len(page.sections),
            "code_blocks": sum(1 for s in page.sections for b in s.blocks if b.type == "code"),
            "file": f"{slug}.json",
        })
        log.info("OK %s (%s, %d sections)", page.url, res.status, len(page.sections))

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / report_name).write_text(
        json.dumps(report.to_dict(), indent=2), encoding="utf-8"
    )
    return pages, report


def load_pages(settings: Settings) -> list[Page]:
    if not settings.pages_dir.exists():
        return []
    return [
        Page.from_dict(json.loads(p.read_text(encoding="utf-8")))
        for p in sorted(settings.pages_dir.glob("*.json"))
    ]
