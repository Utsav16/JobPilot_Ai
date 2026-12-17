"""Synthetic web for the research-team tests (search, verify, people, research v2). Nothing here is real.

`Web` is an httpx.MockTransport handler: routes by URL (a route with a query matches when its query parameters are
present with the same values), records every request with virtual time and headers, and has builders for the
APIs these modules call: DNS-over-HTTPS (cloudflare-dns.com), RDAP (rdap.org, with the registry redirect), company
sites with robots.txt, Brave, Tavily, Hunter and GitHub. JSON bodies come from the fixture files next to this one,
which follow the real API response shapes with synthetic people and `.example` domains only.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx

HERE = Path(__file__).resolve().parent


def load(name: str) -> Any:
    """A fixture file's JSON (a fresh copy each time)."""
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def virtual_time(monkeypatch: Any, clock: Any) -> Any:
    """Route every sleep/clock used for rate limits to `clock` (ai_fakes.FakeClock) and reset the shared throttle."""
    from jobpilot.research import fetch as fetch_mod
    from jobpilot.search import net

    monkeypatch.setattr(net, "_sleep", clock.sleep)
    monkeypatch.setattr(net, "_clock", clock.monotonic)
    monkeypatch.setattr(fetch_mod, "_sleep", clock.sleep)
    monkeypatch.setattr(fetch_mod, "_clock", clock.monotonic)
    net.THROTTLE.reset()
    return clock


class Web:
    """Routes for httpx.MockTransport."""

    def __init__(self, clock: Any = None):
        self.clock = clock
        self.routes: list[tuple[str, str, dict[str, str], int, Any, dict[str, str]]] = []
        self.requests: list[dict[str, Any]] = []

    # ---------------------------------------------------------------- routing
    def add(self, url: str, body: Any = "", *, status: int = 200, method: str = "GET",
            headers: dict[str, str] | None = None) -> "Web":
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}{parts.path or '/'}"
        self.routes.insert(0, (method.upper(), base, dict(parse_qsl(parts.query)), status, body, headers or {}))
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        body = request.content.decode("utf-8") if request.content else ""
        self.requests.append({"t": self.clock.t if self.clock else 0.0, "method": request.method, "url": url,
                              "host": parts.hostname, "headers": dict(request.headers), "body": body})
        base = f"{parts.scheme}://{parts.netloc}{parts.path or '/'}"
        for method, route, want, status, payload, headers in self.routes:
            if method == request.method and route == base and all(query.get(k) == v for k, v in want.items()):
                return self._response(request, status, payload, headers)
        if parts.path == "/robots.txt":
            return httpx.Response(404, text="not found", request=request)
        return httpx.Response(404, text="not found", request=request)

    @staticmethod
    def _response(request: httpx.Request, status: int, payload: Any, headers: dict[str, str]) -> httpx.Response:
        if callable(payload):
            payload = payload(request)
        if isinstance(payload, (dict, list)):
            ctype = headers.get("content-type", "application/json")
            return httpx.Response(status, content=json.dumps(payload).encode("utf-8"),
                                  headers={**headers, "content-type": ctype}, request=request)
        text = payload if isinstance(payload, str) else str(payload)
        ctype = headers.get("content-type", "text/html; charset=utf-8")
        return httpx.Response(status, content=text.encode("utf-8"), headers={**headers, "content-type": ctype},
                              request=request)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler), follow_redirects=False)

    # ---------------------------------------------------------------- inspection
    def urls(self) -> list[str]:
        return [r["url"] for r in self.requests]

    def hosts(self) -> list[str]:
        return [r["host"] for r in self.requests]

    def to(self, host: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["host"] == host]

    # ---------------------------------------------------------------- builders
    def site(self, domain: str, pages: dict[str, str], *, robots: str = "User-agent: *\nAllow: /\n") -> "Web":
        """A company site: robots.txt plus {path: html}."""
        self.add(f"https://{domain}/robots.txt", robots, headers={"content-type": "text/plain"})
        for path, html in pages.items():
            self.add(f"https://{domain}{path}", html)
        return self

    def dns(self, domain: str, *, mx: bool = True, a: bool = True, nxdomain: bool = False,
            null_mx: bool = False, fail: bool = False) -> "Web":
        """Cloudflare DNS JSON answers for one name (shapes from doh_*.json)."""
        base = "https://cloudflare-dns.com/dns-query"
        if fail:
            for t in ("MX", "A", "AAAA"):
                self.add(f"{base}?name={domain}&type={t}", "upstream error", status=502)
            return self
        if nxdomain:
            nx = load("doh_nxdomain.json")
            for t, code in (("MX", 15), ("A", 1), ("AAAA", 28)):
                body = copy.deepcopy(nx)
                body["Question"] = [{"name": domain, "type": code}]
                self.add(f"{base}?name={domain}&type={t}", body, headers={"content-type": "application/dns-json"})
            return self
        mx_body = load("doh_null_mx.json") if null_mx else load("doh_mx.json")
        mx_body["Question"] = [{"name": domain, "type": 15}]
        if null_mx:
            mx_body["Answer"] = [{"name": domain, "type": 15, "TTL": 300, "data": "0 ."}]
        elif mx:
            mx_body["Answer"] = [{"name": domain, "type": 15, "TTL": 300, "data": f"10 mx1.{domain}."}]
        else:
            mx_body.pop("Answer", None)
        self.add(f"{base}?name={domain}&type=MX", mx_body, headers={"content-type": "application/dns-json"})
        a_body = load("doh_a.json")
        a_body["Question"] = [{"name": domain, "type": 1}]
        if a:
            a_body["Answer"] = [{"name": domain, "type": 5, "TTL": 300, "data": f"web.{domain}."},
                                {"name": f"web.{domain}", "type": 1, "TTL": 300, "data": "192.0.2.44"}]
        else:
            a_body.pop("Answer", None)
        self.add(f"{base}?name={domain}&type=A", a_body, headers={"content-type": "application/dns-json"})
        self.add(f"{base}?name={domain}&type=AAAA", {**a_body, "Answer": []},
                 headers={"content-type": "application/dns-json"})
        return self

    def rdap(self, domain: str, registered: str | None) -> "Web":
        """rdap.org redirects to the registry, which answers with the domain record (or 404)."""
        registry = f"https://rdap.registry.example/domain/{domain}"
        self.add(f"https://rdap.org/domain/{domain}", "", status=302, headers={"location": registry})
        if registered is None:
            self.add(registry, {"errorCode": 404, "title": "Not Found"}, status=404,
                     headers={"content-type": "application/rdap+json"})
            return self
        body = load("rdap_domain.json")
        body["ldhName"] = domain.upper()
        body["events"][0]["eventDate"] = registered
        self.add(registry, body, headers={"content-type": "application/rdap+json"})
        return self


def page(title: str, body: str, nav: str = "") -> str:
    """A small HTML page."""
    return f"<html><head><title>{title}</title></head><body><nav>{nav}</nav><main>{body}</main></body></html>"


__all__ = ["HERE", "Web", "load", "page", "virtual_time"]
