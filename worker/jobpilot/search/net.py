"""Network rules shared by search, verification, people finding and research (CONTRACTS §9, §14).

Every request these modules make goes through `Api` (JSON APIs) or `research.fetch.Fetcher` (web pages + robots.txt):

- **LinkedIn is never requested.** linkedin.com and every subdomain (plus LinkedIn's lnkd.in short links and its
  licdn.com CDN) are refused before a request exists, with `LinkedInBlocked`. Search results that point there are
  kept only as link + snippet (`contacts.profile_urls`) for the owner to open by hand (constitution §4.2).
- Public hosts only: localhost, private/link-local IP literals and internal names are refused, because URLs come
  from job posts and search results we do not control.
- At most one request per second per host for the whole process (`THROTTLE`), whichever helper makes it; our user
  agent, a timeout on every request, bounded bodies, redirects followed by hand so every hop is checked.
- API keys travel in headers only. Errors and logs name the host and path, never the query string or headers.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

log = logging.getLogger(__name__)

_sleep = time.sleep          # patched in tests (virtual time)
_clock = time.monotonic
REDIRECTS = (301, 302, 303, 307, 308)
LINKEDIN_DOMAINS: tuple[str, ...] = ("linkedin.com", "lnkd.in", "licdn.com")
_KEEP_ON_CROSS_HOST = ("user-agent", "accept")


def host_of(url_or_host: str | None) -> str:
    """Lower-case host of a URL or bare host name ('' when there is none)."""
    text = (url_or_host or "").strip()
    if "://" in text or text.startswith("//"):
        try:
            host = urlsplit(text).hostname or ""
        except ValueError:
            host = ""
    else:
        host = text.split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0]
    return host.strip("[]").lower().rstrip(".")


def is_linkedin(url_or_host: str | None) -> bool:
    """True for linkedin.com and all its subdomains, lnkd.in and licdn.com (never requested)."""
    host = host_of(url_or_host)
    return any(host == d or host.endswith("." + d) for d in LINKEDIN_DOMAINS)


class LinkedInBlocked(ValueError):
    """Raised before any request to LinkedIn: scraping or automating LinkedIn is never allowed."""

    def __init__(self, url: str):
        self.url = url
        super().__init__(f"refusing to request {host_of(url) or 'a LinkedIn URL'}: LinkedIn is never fetched "
                         "(CONTRACTS §14, constitution §4.2); keep the link in contacts.profile_urls for the owner "
                         "to open by hand")


def refuse_linkedin(url: str) -> None:
    """Raise `LinkedInBlocked` when `url` points at LinkedIn."""
    if is_linkedin(url):
        raise LinkedInBlocked(url)


def is_public_host(host: str | None) -> bool:
    """False for localhost, private/loopback/link-local IP literals and internal-only names."""
    if not host:
        return False
    h = host.strip("[]").lower().rstrip(".")
    if h in ("localhost", "localhost.localdomain") or h.endswith((".local", ".internal", ".localhost", ".lan")):
        return False
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return "." in h
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
                or ip.is_unspecified)


def safe_url(url: str) -> str:
    """URL without query string or fragment, for error messages (queries may carry names; never keys)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(unparseable url)"
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}{parts.path}"


class Throttle:
    """At most one request per `min_interval` seconds per host. Slots are reserved under a lock, so callers queue."""

    def __init__(self, min_interval: float = 1.0):
        self.min_interval = float(min_interval)
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> float:
        """Block until this host may be called again; returns the seconds waited."""
        key = (host or "").lower()
        with self._lock:
            now = _clock()
            slot = max(now, self._next.get(key, now))
            self._next[key] = slot + self.min_interval
        delay = slot - now
        if delay > 0:
            _sleep(delay)
        return delay

    def reset(self) -> None:
        """Forget every host (tests)."""
        with self._lock:
            self._next.clear()


THROTTLE = Throttle(1.0)
NO_WAIT = Throttle(0.0)      # the synthetic offline web only: no real host is ever contacted there


def throttle_for(offline: bool) -> Throttle:
    """The process-wide per-host limit for real requests; no waiting for the in-process offline web."""
    return NO_WAIT if offline else THROTTLE


class NetError(RuntimeError):
    """A request could not be completed: refused host, network error, too many redirects or an oversized body."""


def as_httpx(http: Any) -> httpx.Client | None:
    """Accept an httpx.Client or a wrapper holding one (core's PoliteClient) as `http=`; None stays None."""
    if http is None or isinstance(http, httpx.Client):
        return http
    inner = getattr(http, "_client", None) or getattr(http, "client", None)
    if isinstance(inner, httpx.Client):
        return inner
    raise TypeError(f"http=... expects an httpx.Client, not {type(http).__name__}")


def json_or_none(resp: httpx.Response) -> Any:
    """Parsed JSON body, or None when the body is not JSON."""
    try:
        return json.loads(resp.content or b"null")
    except ValueError:
        return None


class Api:
    """Polite JSON API requests (no robots.txt: these are APIs, not web pages).

    `http=None` creates a client with timeouts that `close()` (or the `with` block) closes; a caller's client is
    used as is and never closed here.
    """

    def __init__(self, http: httpx.Client | None, user_agent: str, *, throttle: Throttle | None = None,
                 timeout: float = 15.0, max_bytes: int = 2_000_000):
        self._own = http is None
        self.http = http if http is not None else httpx.Client(timeout=httpx.Timeout(timeout,
                                                                                     connect=min(10.0, timeout)))
        self.user_agent = user_agent
        self.throttle = throttle or THROTTLE
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.requests = 0

    def close(self) -> None:
        if self._own:
            self.http.close()

    def __enter__(self) -> "Api":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None, json_body: Any = None, follow_redirects: bool = False,
                max_redirects: int = 5) -> httpx.Response:
        """One request (plus checked redirect hops for GET). Raises LinkedInBlocked or NetError."""
        current, verb = url, method.upper()
        hdrs = {"User-Agent": self.user_agent, **(headers or {})}
        origin = host_of(url)
        for hop in range(max_redirects + 1):
            refuse_linkedin(current)
            parts = urlsplit(current)
            if parts.scheme not in ("http", "https") or not is_public_host(parts.hostname):
                raise NetError(f"refusing to request {safe_url(current)}: not a public http(s) host")
            self.throttle.wait(host_of(current))
            self.requests += 1
            try:
                resp = self.http.request(verb, current, params=params if hop == 0 else None, headers=hdrs,
                                         json=json_body if hop == 0 else None, timeout=self.timeout,
                                         follow_redirects=False)
            except httpx.HTTPError as exc:
                raise NetError(f"{verb} {safe_url(current)} failed: {type(exc).__name__}") from None
            location = resp.headers.get("location")
            if follow_redirects and verb == "GET" and resp.status_code in REDIRECTS and location:
                nxt = urljoin(current, location)
                if host_of(nxt) != origin:      # never forward credentials to another host
                    hdrs = {k: v for k, v in hdrs.items() if k.lower() in _KEEP_ON_CROSS_HOST}
                current = nxt
                continue
            if len(resp.content) > self.max_bytes:
                raise NetError(f"response from {safe_url(current)} is larger than {self.max_bytes} bytes")
            return resp
        raise NetError(f"too many redirects from {safe_url(url)}")

    def get_json(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
                 follow_redirects: bool = False) -> tuple[int, Any]:
        """(HTTP status, parsed JSON or None)."""
        resp = self.request("GET", url, params=params, headers={"Accept": "application/json", **(headers or {})},
                            follow_redirects=follow_redirects)
        return resp.status_code, json_or_none(resp)

    def post_json(self, url: str, body: Any, *, headers: dict[str, str] | None = None) -> tuple[int, Any]:
        """(HTTP status, parsed JSON or None) for a JSON POST."""
        resp = self.request("POST", url, json_body=body,
                            headers={"Accept": "application/json", "Content-Type": "application/json",
                                     **(headers or {})})
        return resp.status_code, json_or_none(resp)


__all__ = ["Api", "LINKEDIN_DOMAINS", "LinkedInBlocked", "NO_WAIT", "NetError", "THROTTLE", "Throttle", "as_httpx",
           "host_of", "is_linkedin", "is_public_host", "json_or_none", "refuse_linkedin", "safe_url", "throttle_for"]
