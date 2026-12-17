"""The demo's "internet": one in-process transport for everything the agent may request, and its fake clients.

`DemoTransport` answers, in this order: robots.txt (allow all), the boards and feeds of the synthetic world
(`demo.world`), the world's RDAP and DNS-over-HTTPS facts, the world companies' web pages, and finally the generic
synthetic infrastructure of `research.offline` (news RSS, GitHub, HN search, RDAP/DNS for other names). Anything
else is a 404. No request ever leaves the process: the transport is an `OfflineTransport` (the "network disabled"
transport of `collect.http`), so the apply module also treats the demo as an offline run and uses its synthetic
application forms. LinkedIn is never requested by the agent; if a request for a LinkedIn host ever reached this
transport, it raises instead of answering, so the demo would fail loudly.

The fakes are the agent's own: `search.FakeSearch` with results about the world's companies, `people.FakeFinder`
(a Hunter stand-in) that knows a few addresses, `apply.browser.FakeBrowser` with a CAPTCHA on chosen forms.
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..collect.http import OfflineTransport, PoliteClient
from ..research.offline import offline_http
from ..search.net import is_linkedin
from .world import BY_DOMAIN, COMPANIES, FINDER, World, api_payload, dns_answer, page_for

CAPTCHA_PAGE = ("<html><head><title>One more step</title></head><body><h1>Verify you are human</h1>"
                "<form><div class='g-recaptcha' data-sitekey='demo-site-key'></div></form></body></html>")


class LinkedInRequested(AssertionError):
    """Something asked the demo network for a LinkedIn URL, which the agent must never request."""


class DemoTransport(OfflineTransport):
    """Serves the synthetic world (see module docstring). Counts requests per host in `hits`."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.hits: dict[str, int] = {}
        self._infra = offline_http({c.domain: c.name for c in COMPANIES})

    def close(self) -> None:
        self._infra.close()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        host, path = (url.hostname or "").lower(), url.path or "/"
        self.hits[host] = self.hits.get(host, 0) + 1
        if is_linkedin(host):
            raise LinkedInRequested(f"the demo agent requested {host}: LinkedIn must never be requested")
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n", request=request)
        payload = api_payload(self.world, host, path, url.query)
        if payload is None and host == "cloudflare-dns.com" and path == "/dns-query":
            payload = dns_answer(url.query)
        if payload is not None:
            kind = "application/dns-json" if host == "cloudflare-dns.com" else "application/json"
            return httpx.Response(200, content=json.dumps(payload), headers={"content-type": kind}, request=request)
        if host.removeprefix("www.") in BY_DOMAIN:
            page = page_for(self.world, host, path)
            if page is None:
                return httpx.Response(404, text="not found (demo)", request=request)
            return httpx.Response(200, text=page, headers={"content-type": "text/html; charset=utf-8"},
                                  request=request)
        if host in ("news.google.com", "api.github.com", "cloudflare-dns.com", "rdap.org", "hn.algolia.com"):
            got = self._infra.send(httpx.Request(request.method, request.url, headers=request.headers))
            return httpx.Response(got.status_code, content=got.content, headers=dict(got.headers), request=request)
        return httpx.Response(404, text="not found (demo)", request=request)


def http_client(world: World, settings: Any) -> tuple[PoliteClient, DemoTransport]:
    """The agent's `clients["http"]`: core's PoliteClient (our user agent, robots.txt) over the demo transport.
    No waiting between requests: every host is inside this process."""
    transport = DemoTransport(world)
    inner = httpx.Client(transport=transport, headers={"User-Agent": settings.user_agent}, follow_redirects=False)
    return PoliteClient(user_agent=settings.user_agent, client=inner, min_interval=0.0, retries=0), transport


def fake_search(world: World) -> Any:
    """FakeSearch answering with the world's search results ([] for names the world does not know)."""
    from ..search import FakeSearch

    return FakeSearch(results=lambda query, kind: world.search(query, kind) or [])


def fake_finder() -> Any:
    """The Hunter stand-in: a few addresses it can find and what its verifier says about them."""
    from ..people import FakeFinder

    finds, verifications = {}, {}
    for (first, last, domain), (address, status, score) in FINDER.items():
        finds[(first, last, domain)] = {"email": address, "score": score}
        verifications[address] = {"email": address, "status": status, "score": score}
    return FakeFinder(finds=finds, verifications=verifications)


def fake_browser() -> Any:
    """FakeBrowser over the synthetic forms; `captcha(url)` puts a CAPTCHA after the submit click of one form."""
    from ..apply.browser import FakeBrowser

    return FakeBrowser(confirmation="Thank you for applying! We received your application.")


def add_captcha(browser: Any, form_url: str) -> None:
    """The form at `form_url` shows a reCAPTCHA when submitted (the agent hands it to the owner)."""
    browser.after_submit[form_url] = CAPTCHA_PAGE


__all__ = ["CAPTCHA_PAGE", "DemoTransport", "LinkedInRequested", "add_captcha", "fake_browser", "fake_finder",
           "fake_search", "http_client"]
