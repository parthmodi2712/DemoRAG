"""Polite HTTP fetcher: robots.txt, per-host rate limit, on-disk cache, conditional GET."""

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from demorag.scraper.urls import normalize_url

log = logging.getLogger(__name__)


@dataclass
class FetchResult:
    url: str  # canonical requested URL
    final_url: str  # canonical URL after redirects
    status: str  # "fetched" | "cached" | "not_modified" | "not_found" | "blocked" | "error"
    http_status: int | None = None
    html_path: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("fetched", "cached", "not_modified")


def _key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


class PoliteFetcher:
    def __init__(
        self,
        cache_dir: Path,
        user_agent: str,
        delay_s: float = 1.0,
        timeout_s: float = 20,
        max_retries: int = 3,
        max_crawl_delay_s: float = 30.0,
    ):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.user_agent = user_agent
        self.delay_s = delay_s
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.max_crawl_delay_s = max_crawl_delay_s
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept": "text/html"})
        self._robots: dict[str, RobotFileParser] = {}
        self._last_request: dict[str, float] = {}
        self._host_delay: dict[str, float] = {}  # per-host delay raised by robots.txt Crawl-delay

    # ---------- politeness ----------
    def delay_for(self, host: str) -> float:
        """Seconds between requests to `host`: our delay, or longer if robots.txt asks."""
        return self._host_delay.get(host, self.delay_s)

    def _wait_turn(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            wait = self.delay_for(host) - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_request[host] = time.monotonic()

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        rp = RobotFileParser()
        robots_url = origin + "/robots.txt"
        try:
            self._wait_turn(parts.netloc)
            resp = self.session.get(robots_url, timeout=self.timeout_s)
            if resp.status_code in (401, 403):
                rp.disallow_all = True
            elif resp.status_code >= 400:
                rp.allow_all = True  # no robots.txt -> everything allowed
            else:
                rp.parse(resp.text.splitlines())
                asked = self._asked_delay(rp)
                if asked and asked > self.delay_s:
                    self._host_delay[parts.netloc] = asked
                    log.info("%s asks for %ss between requests", robots_url, asked)
        except requests.RequestException as exc:
            log.warning("Could not read %s (%s); assuming allowed", robots_url, exc)
            rp.allow_all = True
        self._robots[origin] = rp
        return rp

    def _asked_delay(self, rp: RobotFileParser) -> float | None:
        """Delay asked by robots.txt for our User-Agent: `Crawl-delay: N` or `Request-rate: R/S`."""
        delays = []
        crawl_delay = rp.crawl_delay(self.user_agent)
        if crawl_delay:
            delays.append(float(crawl_delay))
        rate = rp.request_rate(self.user_agent)
        if rate and rate.requests:
            delays.append(rate.seconds / rate.requests)
        return max(delays) if delays else None

    def allowed(self, url: str) -> bool:
        return self._robots_for(url).can_fetch(self.user_agent, url)

    # ---------- cache ----------
    def _paths(self, url: str) -> tuple[Path, Path]:
        k = _key(url)
        return self.cache_dir / f"{k}.html", self.cache_dir / f"{k}.json"

    def cached_meta(self, url: str) -> dict | None:
        html_p, meta_p = self._paths(url)
        if html_p.exists() and meta_p.exists():
            return json.loads(meta_p.read_text(encoding="utf-8"))
        return None

    # ---------- fetching ----------
    def _get(self, url: str, headers: dict) -> requests.Response:
        host = urlsplit(url).netloc
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            self._wait_turn(host)
            try:
                resp = self.session.get(url, headers=headers, timeout=self.timeout_s)
            except requests.RequestException as exc:
                last_exc = exc
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_exc = requests.HTTPError(f"HTTP {resp.status_code}")
                    retry_after = resp.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        time.sleep(min(int(retry_after), 30))
                else:
                    return resp
            backoff = 2**attempt
            log.info("Retry %s in %ss (%s)", url, backoff, last_exc)
            time.sleep(backoff)
        raise last_exc or RuntimeError("fetch failed")

    def fetch(self, url: str, refresh: bool = False) -> FetchResult:
        """Return the page HTML from cache, or fetch it.

        Without `refresh` a cached page is never requested again. With `refresh` a
        conditional GET (ETag / Last-Modified) is sent so unchanged pages cost a 304.
        """
        url = normalize_url(url)
        html_p, meta_p = self._paths(url)
        meta = self.cached_meta(url)
        if meta and not refresh:
            return FetchResult(url, meta["final_url"], "cached", meta.get("http_status"), str(html_p))

        if not self.allowed(url):
            return FetchResult(url, url, "blocked", error="Disallowed by robots.txt")
        delay = self.delay_for(urlsplit(url).netloc)
        if delay > self.max_crawl_delay_s:  # honour it by not scraping, rather than ignoring it
            return FetchResult(
                url, url, "blocked",
                error=f"robots.txt asks for {delay:g}s between requests (our limit is {self.max_crawl_delay_s:g}s)",
            )

        headers = {}
        if meta:
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]
        try:
            resp = self._get(url, headers)
        except Exception as exc:  # network failure after retries
            return FetchResult(url, url, "error", error=str(exc))

        final_url = normalize_url(resp.url)
        if resp.status_code == 304 and meta:
            return FetchResult(url, meta["final_url"], "not_modified", 304, str(html_p))
        if resp.status_code == 404 or resp.status_code == 410:
            return FetchResult(url, final_url, "not_found", resp.status_code, error=f"HTTP {resp.status_code}")
        if resp.status_code >= 400:
            return FetchResult(url, final_url, "error", resp.status_code, error=f"HTTP {resp.status_code}")
        ctype = resp.headers.get("Content-Type", "")
        if "html" not in ctype:
            return FetchResult(url, final_url, "error", resp.status_code, error=f"Not HTML ({ctype})")
        if final_url != url and not self.allowed(final_url):
            return FetchResult(url, final_url, "blocked", error="Redirect target disallowed by robots.txt")

        resp.encoding = resp.encoding or "utf-8"
        html_p.write_text(resp.text, encoding="utf-8")
        new_meta = {
            "url": url,
            "final_url": final_url,
            "http_status": resp.status_code,
            "etag": resp.headers.get("ETag"),
            "last_modified": resp.headers.get("Last-Modified"),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
        meta_p.write_text(json.dumps(new_meta, indent=2), encoding="utf-8")
        return FetchResult(url, final_url, "fetched", resp.status_code, str(html_p))
