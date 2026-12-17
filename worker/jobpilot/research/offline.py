"""Synthetic web for offline runs (demo, `--offline`, tests): no request ever leaves the process.

`offline_http({"acmefreight.example": "Acme Freight"})` returns an httpx.Client whose MockTransport serves a small,
plausible company site (homepage, about, careers, blog, changelog, docs), a Google News RSS result, GitHub repos and
issues, and an HN Algolia hit. Pages are generated from the company name; nothing is real.
v2 adds what verification and people finding ask for: DNS-over-HTTPS answers (cloudflare-dns.com: every name has
an A record in 192.0.2.0/24, the documentation range, and an MX) and an RDAP record (rdap.org) registered in 2023.
"""
from __future__ import annotations

import json
import re
from html import escape
from urllib.parse import parse_qs, urlsplit

import httpx


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "company").lower()) or "company"


def _name_from_host(host: str) -> str:
    label = host.split(".")[0]
    return " ".join(w.capitalize() for w in re.split(r"[-_]", label) if w) or "Company"


def _html(title: str, body: str, *, description: str = "", links: str = "") -> str:
    return (f"<!doctype html><html><head><title>{escape(title)}</title>"
            f'<meta name="description" content="{escape(description)}">'
            f'<meta name="generator" content="JobPilot offline demo"></head>'
            f"<body><nav>{links}</nav><main>{body}</main></body></html>")


def _site(host: str, path: str, name: str) -> str | None:
    s = slug(name)
    nav = ('<a href="/about">About</a> <a href="/careers">Careers</a> <a href="/blog">Blog</a> '
           f'<a href="/changelog">Changelog</a> <a href="/docs">Docs</a> <a href="https://github.com/{s}">GitHub</a>')
    if path in ("", "/"):
        return _html(name, f"<h1>{escape(name)}</h1><p>{escape(name)} builds AI agents that take repetitive "
                           "operations work off logistics and e-commerce teams.</p><p>Teams use the platform to "
                           "turn emails, spreadsheets and portal exports into structured, reviewable actions.</p>",
                     description=f"{name} builds AI agents for operations teams in logistics and e-commerce.",
                     links=nav)
    if path == "/about":
        return _html(f"About {name}", f"<h1>About us</h1><p>{escape(name)} was founded in 2024 and raised a seed "
                     "round to automate back-office operations.</p><h2>Team</h2><ul><li>Maya Iyer, Co-founder &amp; "
                     "CEO</li><li>Arjun Mehta, Co-founder &amp; CTO</li></ul>", links=nav)
    if path == "/careers":
        return _html(f"Careers at {name}", "<h1>Careers</h1><p>We are hiring forward deployed engineers who work "
                     "directly with customers to deploy and evaluate agents.</p>", links=nav)
    if path == "/blog":
        return _html(f"{name} blog", "<h1>Blog</h1><h2>How we evaluate agents before every release</h2><p>Manual "
                     "spot checks did not scale, so we built an evaluation set from real customer workflows.</p>",
                     links=nav)
    if path == "/changelog":
        return _html(f"{name} changelog", "<h1>Changelog</h1><ul><li>December 2026: carrier email parsing is "
                     "generally available.</li><li>November 2026: new Postgres export for audit logs.</li></ul>",
                     links=nav)
    if path == "/docs":
        return _html(f"{name} docs", "<h1>Documentation</h1><p>The REST API accepts documents and returns "
                     "structured actions with confidence scores and an audit trail.</p>", links=nav)
    return None


def _news(query: str) -> str:
    name = query.strip('"') or "The company"
    items = "".join(
        f"<item><title>{escape(t)} - {escape(src)}</title><link>https://news.google.com/rss/articles/offline{i}</link>"
        f"<pubDate>{d}</pubDate><source url=\"https://{slug(src)}.example\">{escape(src)}</source></item>"
        for i, (t, src, d) in enumerate([
            (f"{name} raises seed round to automate operations work", "Startup Daily", "Tue, 03 Nov 2026 08:00:00 GMT"),
            (f"{name} launches carrier email parsing", "Logistics Weekly", "Tue, 01 Dec 2026 08:00:00 GMT")]))
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>{escape(name)}</title>{items}</channel></rss>'


def _github(path: str) -> tuple[int, str]:
    seg = [s for s in path.split("/") if s]
    if len(seg) == 3 and seg[0] in ("orgs", "users") and seg[2] == "repos":
        org = seg[1]
        return 200, json.dumps([{"name": f"{org}-sdk", "html_url": f"https://github.com/{org}/{org}-sdk",
                                 "description": "Python SDK for the actions API", "stargazers_count": 42,
                                 "pushed_at": "2026-12-10T10:00:00Z", "language": "Python", "fork": False,
                                 "archived": False}])
    if len(seg) == 4 and seg[0] == "repos" and seg[3] == "issues":
        org, repo = seg[1], seg[2]
        return 200, json.dumps([{"title": "Retries on large carrier manifests time out",
                                 "html_url": f"https://github.com/{org}/{repo}/issues/7",
                                 "created_at": "2026-12-08T09:00:00Z"}])
    return 404, "{}"


_DNS_TYPES = {"A": 1, "AAAA": 28, "MX": 15, "TXT": 16, "CNAME": 5, "NS": 2}


def _dns(query: str) -> dict:
    """Cloudflare-style DNS JSON: an A record (TEST-NET-1) and an MX for any name."""
    params = parse_qs(query)
    name = (params.get("name", [""])[0] or "").rstrip(".").lower()
    rtype = (params.get("type", ["A"])[0] or "A").upper()
    code = _DNS_TYPES.get(rtype, 1)
    data = {"A": "192.0.2.10", "MX": f"10 mx1.{name}.", "AAAA": "2001:db8::10"}.get(rtype)
    answer = [{"name": f"{name}.", "type": code, "TTL": 300, "data": data}] if data and name else []
    return {"Status": 0 if name else 2, "TC": False, "RD": True, "RA": True, "AD": False, "CD": False,
            "Question": [{"name": f"{name}.", "type": code}], "Answer": answer}


def _rdap(path: str) -> tuple[int, dict]:
    domain = path.rsplit("/", 1)[-1].lower()
    if not domain or "." not in domain:
        return 404, {"errorCode": 404, "title": "Not Found"}
    return 200, {"objectClassName": "domain", "ldhName": domain.upper(), "status": ["active"],
                 "events": [{"eventAction": "registration", "eventDate": "2023-03-01T10:00:00Z"},
                            {"eventAction": "expiration", "eventDate": "2027-03-01T10:00:00Z"},
                            {"eventAction": "last changed", "eventDate": "2026-03-01T10:00:00Z"}]}


def offline_http(sites: dict[str, str] | None = None) -> httpx.Client:
    """httpx.Client serving synthetic responses; `sites` maps host -> company name."""
    names = {k.lower(): v for k, v in (sites or {}).items()}

    def handler(request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        host = (url.hostname or "").lower()
        if url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n", request=request)
        if host == "news.google.com":
            q = parse_qs(url.query).get("q", [""])[0]
            return httpx.Response(200, text=_news(q), headers={"content-type": "application/rss+xml"},
                                  request=request)
        if host == "api.github.com":
            status, body = _github(url.path)
            return httpx.Response(status, text=body, headers={"content-type": "application/json"}, request=request)
        if host == "cloudflare-dns.com" and url.path == "/dns-query":
            return httpx.Response(200, text=json.dumps(_dns(url.query)),
                                  headers={"content-type": "application/dns-json"}, request=request)
        if host == "rdap.org" and url.path.startswith("/domain/"):
            status, body = _rdap(url.path)
            return httpx.Response(status, text=json.dumps(body), headers={"content-type": "application/rdap+json"},
                                  request=request)
        if host == "hn.algolia.com":
            q = parse_qs(url.query).get("query", [""])[0]
            hits = [{"title": f"Launch HN: {q} – AI agents for operations teams", "points": 120,
                     "created_at": "2026-03-04T12:00:00Z", "objectID": "40000001"}] if q else []
            return httpx.Response(200, text=json.dumps({"hits": hits}), headers={"content-type": "application/json"},
                                  request=request)
        page = _site(host, url.path.rstrip("/") or "/", names.get(host) or _name_from_host(host))
        if page is None:
            return httpx.Response(404, text="not found", request=request)
        return httpx.Response(200, text=page, headers={"content-type": "text/html; charset=utf-8"}, request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))
