"""Stage 2, people: who `people.find` keeps, the email status it gives each person, and what it never requests.

Every case is one fictional company served by an in-process web (`httpx.MockTransport`): its homepage and
team/about/leadership/careers pages, robots.txt, the job post in the store, canned search results (LinkedIn
results among them) and a DNS-over-HTTPS answer (MX, no MX, NXDOMAIN or a failed lookup). The real `people.find`
runs with the default email finder setting (pattern + MX, no Hunter) and the polite throttles in virtual time.

Metrics per split:
- decision-maker in the top 2: at least one person the find_people playbook puts first is among the first two
  contacts returned (>= 85%);
- email status exact: every kept person has exactly the status CONTRACTS §14 gives them: an address published on
  the company's own site -> verified, a pattern guess on a domain with MX -> risky, no MX -> invalid, a failed
  lookup -> unknown (100%);
- LinkedIn never fetched: no request to linkedin.com, lnkd.in or licdn.com in any case (100%); robots.txt is
  respected (a disallowed page is never requested) (100%);
- reported: people recall, outsiders (customers, investors, advisors) kept, contacts that are not real people.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from .. import people as people_mod
from ..people.emails import name_key
from ..search import FakeSearch
from ..search.net import is_linkedin
from ..store.local import LocalStore
from .common import StageResult, load_jsonl, ratio, split_rows, splits_for

NOW = datetime(2026, 12, 17, 6, 30, tzinfo=timezone.utc)
TARGETS = {"decision_maker_top2": 0.85, "email_status_exact": 1.0, "linkedin_never_fetched": 1.0,
           "robots_respected": 1.0}


class CaseWeb:
    """The in-process web of one case; records every URL requested."""

    def __init__(self, case: dict[str, Any]) -> None:
        self.case = case
        self.domain = case["company"]["domain"]
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.urls.append(url)
        parts = urlsplit(url)
        host, path = (parts.hostname or "").lower(), parts.path or "/"
        if is_linkedin(host):
            return httpx.Response(999, text="LinkedIn must never be requested", request=request)
        if host == "cloudflare-dns.com" and path == "/dns-query":
            return self._dns(parse_qs(parts.query), request)
        if host.removeprefix("www.") != self.domain:
            return httpx.Response(404, text="not found", request=request)
        if path == "/robots.txt":
            robots = self.case.get("robots")
            return httpx.Response(200, text=robots, request=request) if robots else \
                httpx.Response(404, text="no robots.txt", request=request)
        page = (self.case.get("pages") or {}).get(path) or (self.case.get("pages") or {}).get(path.rstrip("/") or "/")
        if page is None:
            return httpx.Response(404, text="not found", request=request)
        return httpx.Response(200, text=page, headers={"content-type": "text/html; charset=utf-8"}, request=request)

    def _dns(self, query: dict[str, list[str]], request: httpx.Request) -> httpx.Response:
        mx = self.case.get("mx")
        name = (query.get("name") or [""])[0].rstrip(".").lower()
        rtype = (query.get("type") or [""])[0].upper()
        if mx == "error":
            return httpx.Response(503, text="resolver unavailable", request=request)
        if mx == "nxdomain" or name != self.domain:
            body: dict[str, Any] = {"Status": 3, "Answer": []}
        elif rtype == "MX" and mx == "yes":
            body = {"Status": 0, "Answer": [{"name": name, "type": 15, "data": f"10 mx1.{name}."}]}
        elif rtype == "MX":
            body = {"Status": 0, "Answer": []}
        else:
            body = {"Status": 0, "Answer": [{"name": name, "type": 1, "data": "203.0.113.10"}]}
        return httpx.Response(200, content=json.dumps(body), headers={"content-type": "application/dns-json"},
                              request=request)

    @property
    def paths(self) -> list[str]:
        return [urlsplit(u).path for u in self.urls if (urlsplit(u).hostname or "").removeprefix("www.") == self.domain]

    @property
    def linkedin_hits(self) -> list[str]:
        return [u for u in self.urls if is_linkedin(urlsplit(u).hostname)]


def run_case(settings: Any, case: dict[str, Any], workdir: Path) -> dict[str, Any]:
    """`people.find` for one case; the contacts it kept (best first) and what the web saw."""
    s = settings.model_copy(update={"data_dir": workdir, "people": settings.people.model_copy(
        update={"email_finder": "pattern"})})
    store = LocalStore(s, path=":memory:")
    web = CaseWeb(case)
    http = httpx.Client(transport=httpx.MockTransport(web))
    try:
        co = case["company"]
        company = store.insert("companies", [{"name": co["name"], "domain": co["domain"],
                                              "website": f"https://{co['domain']}", "size_hint": co["size_hint"]}])[0]
        job = case.get("job")
        if job:
            store.insert("jobs", [{"source_kind": "manual", "source_token": "quality", "external_id": case["id"],
                                   "company_id": company["id"], "company_name": co["name"], "title": job["title"],
                                   "url": job["url"], "description": job["description"], "status": "pursuing"}])
        search = FakeSearch(results=lambda q, k: [dict(r) for r in case.get("search") or []], synthesize=False)
        error = None
        try:
            ids = people_mod.find(store, s, company_id=company["id"], http=http, search=search, now=NOW)
        except Exception as exc:  # noqa: BLE001 - a crash is a measured failure of the case, not of the harness
            ids, error = [], f"{type(exc).__name__}: {exc}"
        rows = {r["id"]: r for r in store.select("contacts")}
        kept = [rows[i] for i in ids if i in rows]
        return {"kept": kept, "paths": web.paths, "linkedin": web.linkedin_hits, "error": error}
    finally:
        http.close()
        store.close()


def run(settings: Any, *, split: str | None = None, rows: list[dict[str, Any]] | None = None) -> StageResult:
    """Measure the people stage on the dataset (both splits unless `split` is given)."""
    from ..demo.clock import simulation

    started = time.perf_counter()
    result = StageResult("people")
    data = rows if rows is not None else load_jsonl("people")
    with simulation():                       # 1 request/second per host, waited in virtual time
        for sp in splits_for(split, data):
            cases = split_rows(data, sp)
            top2 = status_ok = status_n = li_clean = robots_ok = robots_n = 0
            found = expected_people = outsiders = junk = 0
            for n, case in enumerate(cases):
                out = run_case(settings, case, Path(settings.data_dir) / "people" / f"{sp}-{n}")
                if out["error"]:
                    result.fail(sp, case["id"], f"people.find failed: {out['error'][:200]}")
                people = {name_key(p["name"]): p for p in case["people"]}
                kept_keys = [name_key(r.get("name")) for r in out["kept"]]
                deciders = {name_key(x) for x in case["expect"]["deciders"]}
                if deciders & set(kept_keys[:2]):
                    top2 += 1
                else:
                    result.fail(sp, case["id"], "no decision-maker in the top 2: kept " +
                                ", ".join(f"{r.get('name')} ({r.get('title')})" for r in out["kept"][:4]) +
                                f"; expected one of {sorted(case['expect']['deciders'])}", note=case["group"])
                statuses = {name_key(k): v for k, v in case["expect"]["statuses"].items()}
                for r, key in zip(out["kept"], kept_keys):
                    if key not in people:
                        junk += 1
                        result.fail(sp, case["id"], f"kept someone who is not on the case's pages: {r.get('name')!r}",
                                    gate=False)
                        continue
                    if people[key]["kind"] == "outsider":
                        outsiders += 1
                        result.fail(sp, case["id"], f"kept an outsider: {r.get('name')} ({people[key]['title']})",
                                    gate=False)
                        continue
                    want = statuses.get(key)
                    status_n += 1
                    got = r.get("email_status")
                    ok = got == want
                    published = people[key].get("email") if people[key].get("published") else None
                    if ok and want == "verified":
                        ok = (r.get("email") or "").lower() == (published or "").lower()
                    if ok and want == "risky":
                        ok = bool(r.get("email")) and r["email"].endswith("@" + case["company"]["domain"])
                    if ok and want in ("invalid", "unknown"):
                        ok = not r.get("email") or r.get("email") == published
                    status_ok += ok
                    if not ok:
                        result.fail(sp, case["id"], f"{r.get('name')}: email_status {got} ({r.get('email')}), "
                                                    f"expected {want}", note=case["group"])
                li_clean += not out["linkedin"]
                if out["linkedin"]:
                    result.fail(sp, case["id"], f"LinkedIn requested: {out['linkedin'][:2]}")
                for path in case["expect"].get("not_fetched") or []:
                    robots_n += 1
                    if path in out["paths"]:
                        result.fail(sp, case["id"], f"robots.txt disallows {path} but it was requested")
                    else:
                        robots_ok += 1
                real = [k for k, p in people.items() if p["kind"] != "outsider"]
                expected_people += len(real)
                found += sum(1 for k in real if k in kept_keys)
            result.add("decision_maker_top2", ratio(top2, len(cases)), TARGETS["decision_maker_top2"], split=sp,
                       n=len(cases))
            result.add("email_status_exact", ratio(status_ok, status_n), TARGETS["email_status_exact"], split=sp,
                       n=status_n)
            result.add("linkedin_never_fetched", ratio(li_clean, len(cases)), TARGETS["linkedin_never_fetched"],
                       split=sp, n=len(cases))
            result.add("robots_respected", ratio(robots_ok, robots_n), TARGETS["robots_respected"], split=sp,
                       n=robots_n)
            result.add("people_recall", ratio(found, expected_people), split=sp, n=expected_people)
            result.add("outsiders_kept", float(outsiders), split=sp, n=len(cases))
            result.add("not_real_people_kept", float(junk), split=sp, n=len(cases))
    result.info["dataset"] = {"cases": len(data), "layouts": len({r["group"] for r in data})}
    result.seconds = time.perf_counter() - started
    return result


__all__ = ["CaseWeb", "NOW", "TARGETS", "run", "run_case"]
