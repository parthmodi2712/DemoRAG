"""URL loading, normalization, de-duplication and basic safety checks."""

import ipaddress
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


class InvalidURLError(ValueError):
    pass


def normalize_url(url: str) -> str:
    """Canonical form used as the page identity.

    - lowercases scheme and host, drops default ports
    - drops the #fragment (a fragment points into a page, it is not a separate page)
    - drops the query string (docs pages are static)
    - adds a trailing slash to directory-style paths (`/service` -> `/service/`),
      which matches how the docs site redirects
    """
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise InvalidURLError(f"Not an http(s) URL: {url!r}")
    scheme = parts.scheme.lower()
    host = parts.hostname.lower()
    port = parts.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    path = parts.path or "/"
    last = path.rsplit("/", 1)[-1]
    if not path.endswith("/") and "." not in last:
        path += "/"
    return urlunsplit((scheme, host, path, "", ""))


@dataclass
class UrlPlan:
    unique: list[str] = field(default_factory=list)
    # original -> canonical, for every input line that collapsed into an earlier one
    duplicates: dict[str, str] = field(default_factory=dict)
    invalid: dict[str, str] = field(default_factory=dict)


def dedupe_urls(urls: list[str]) -> UrlPlan:
    plan = UrlPlan()
    seen: set[str] = set()
    for raw in urls:
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        try:
            canon = normalize_url(raw)
        except InvalidURLError as exc:
            plan.invalid[raw] = str(exc)
            continue
        if canon in seen:
            plan.duplicates[raw] = canon
        else:
            seen.add(canon)
            plan.unique.append(canon)
    return plan


def load_urls(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def assert_public_host(url: str) -> None:
    """Refuse URLs that resolve to loopback/private/link-local addresses (SSRF guard)."""
    host = urlsplit(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise InvalidURLError(f"Cannot resolve host {host!r}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise InvalidURLError(f"Host {host!r} resolves to a non-public address")
