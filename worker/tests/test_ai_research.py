"""Research: polite fetching (robots, rate limit, page cap, UA), sources, brief validation, storage, caps."""
from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlsplit

import httpx
import pytest

from ai_fakes import NEWS_FEED_PREFIX, SITE, FakeClock, FakeWeb, MemoryStore, acme_web, make_settings, seed_company, \
    seed_job
from jobpilot import research
from jobpilot.ai.textutil import url_key
from jobpilot.rag.profile import load_profile
from jobpilot.research import fetch as fetch_mod
from jobpilot.research.fetch import Fetcher, is_public_host
from jobpilot.research.robots import Robots
from jobpilot.research.sources import parse_feed

NEWS_ROBOTS = """User-agent: *
Disallow: /
Allow: /$
Allow: /?
Allow: /home$
Allow: /topics/
Allow: /about/

User-agent: GPTBot
Disallow: /
"""


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(fetch_mod, "_sleep", c.sleep)
    monkeypatch.setattr(fetch_mod, "_clock", c.monotonic)
    return c


def _world(tmp_path, **caps):
    settings = make_settings(tmp_path, caps={"research_per_day": 5, "fetch_pages_per_company": 6, **caps})
    store = MemoryStore()
    company = seed_company(store)
    job = seed_job(store, company)
    return settings, store, company, job


# ------------------------------------------------------------------------------------------------- end to end
def test_research_writes_a_traceable_brief_and_updates_the_company(tmp_path, clock):
    settings, store, company, job = _world(tmp_path)
    web = acme_web(clock)
    ids = research.run(store, settings, http=web.client())
    assert len(ids) == 1
    brief = store.tables["briefs"][0]
    known = {url_key(u) for u in web.urls()} | {url_key(job["url"]), url_key("https://github.com/acmefreight"),
                                                url_key("https://news.ycombinator.com/item?id=123"),
                                                url_key("https://github.com/acmefreight/router"),
                                                url_key("https://github.com/acmefreight/router/issues/42")}
    assert brief["sources"] and all(url_key(u) in known for u in brief["sources"])
    assert brief["problems"] and all(url_key(p["evidence_url"]) in {url_key(u) for u in brief["sources"]}
                                     for p in brief["problems"])
    titles = {r["title"]: r for r in brief["recent"]}
    assert titles["Acme Freight raises $12M Series A"]["date"] == "2026-11-02"            # " - TechCrunch" stripped
    assert titles["Acme Freight raises $12M Series A"]["url"].startswith(NEWS_FEED_PREFIX)
    assert any(r["url"] == "https://news.ycombinator.com/item?id=123" for r in brief["recent"])
    assert {t["name"] for t in brief["team"]} == {"Priya Nair", "Rahul Verma"}
    ids_ok = {f.id for f in load_profile(settings).usable()}
    assert brief["fit"] and all(f["fact_id"] in ids_ok for f in brief["fit"])
    assert "Acme Freight" in brief["summary"] and brief["model"] == "fake-1"
    updated = store.select("companies", {"id": company["id"]})[0]
    assert updated["stage"] == "series_a" and "logistics" in updated["domain_tags"]
    docs = {(d["kind"], d["title"]) for d in store.tables["documents"]}
    assert ("brief", f"brief {company['id']}: Acme Freight") in docs
    assert all(d["company_id"] == company["id"] for d in store.tables["documents"])
    researched = [e for e in store.tables["events"] if e["type"] == "researched"]
    assert researched and researched[0]["payload"]["brief_id"] == ids[0] and researched[0]["payload"]["pages"] == 6


def test_fetching_is_polite(tmp_path, clock):
    settings, store, _, _ = _world(tmp_path)
    web = acme_web(clock)
    research.run(store, settings, http=web.client())
    urls = web.urls()
    assert not any("/private" in u for u in urls)                                  # robots.txt respected
    assert not any("/rss/articles/" in u for u in urls)                            # news links never followed
    assert all(h.get("user-agent") == settings.user_agent for h in web.headers)
    by_host = defaultdict(list)
    for t, u in web.requests:
        by_host[urlsplit(u).hostname].append(t)
    for host, times in by_host.items():
        gaps = [b - a for a, b in zip(times, times[1:])]
        assert all(g >= 1.0 - 1e-9 for g in gaps), (host, gaps)                    # <= 1 request/second per host
    site_pages = [u for u in urls if u.startswith(SITE) and not u.endswith("/robots.txt")]
    assert len(site_pages) <= settings.caps.fetch_pages_per_company


def test_page_cap_limits_site_requests(tmp_path, clock):
    settings, store, _, _ = _world(tmp_path, fetch_pages_per_company=3)
    web = acme_web(clock)
    research.run(store, settings, http=web.client())
    site_pages = [u for u in web.urls() if u.startswith(SITE) and not u.endswith("/robots.txt")]
    assert len(site_pages) == 3 and not any(u.endswith("/feed.xml") for u in site_pages)


def test_feed_items_are_used_when_a_page_slot_is_left(tmp_path, clock):
    settings, store, _, _ = _world(tmp_path, fetch_pages_per_company=7)
    web = acme_web(clock)
    research.run(store, settings, http=web.client())
    brief = store.tables["briefs"][0]
    assert any(r["url"] == f"{SITE}/blog/parsing-ga" for r in brief["recent"])


def test_daily_cap_and_freshness(tmp_path, clock):
    settings, store, company, _ = _world(tmp_path, research_per_day=1)
    other = seed_company(store, name="Beta Ledger", website="https://betaledger.example")
    seed_job(store, other, score=70)
    web = acme_web(clock)
    assert len(research.run(store, settings, http=web.client())) == 1             # cap 1 per day
    assert research.run(store, settings, http=web.client()) == []                  # cap reached today
    roomy = settings.model_copy(update={"caps": settings.caps.model_copy(update={"research_per_day": 5})})
    again = research.run(store, roomy, http=web.client())
    assert len(again) == 1 and store.tables["briefs"][-1]["company_id"] == other["id"]   # fresh one skipped
    forced = research.run(store, roomy, company_ids=[company["id"]], http=web.client())
    assert len(forced) == 1                                                         # explicit ids re-research


def test_unreachable_sites_still_get_a_brief_from_the_job_post(tmp_path, clock):
    settings, store, company, job = _world(tmp_path)
    refusing = httpx.Client(transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("network disabled", request=r))))
    ids = research.run(store, settings, http=refusing)
    brief = store.tables["briefs"][0]
    assert ids and brief["sources"] == [job["url"]] and brief["problems"]


def test_offline_run_without_http_uses_the_synthetic_web(tmp_path, clock, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("tests must not touch the network")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    settings, store, _, _ = _world(tmp_path)
    assert len(research.run(store, settings)) == 1 and store.tables["briefs"][0]["sources"]


def test_website_is_taken_from_the_job_post_when_missing(tmp_path, clock):
    settings = make_settings(tmp_path)
    store = MemoryStore()
    company = seed_company(store, name="Gamma Ops", website=None)
    job = seed_job(store, company, description="Apply at https://boards.greenhouse.io/x. Learn more at "
                                                "https://gammaops.example/about and https://gammaops.example/blog")
    assert research.resolve_website(company, job) == "https://gammaops.example/"


def test_one_failing_company_does_not_stop_the_others(tmp_path, clock, monkeypatch):
    settings, store, company, _ = _world(tmp_path)
    other = seed_company(store, name="Beta Ledger", website="https://betaledger.example")
    seed_job(store, other, score=10)
    real = research.research_company

    def flaky(store_, settings_, fetcher, profile, comp, job, **kw):
        if comp["id"] == company["id"]:
            raise RuntimeError("boom")
        return real(store_, settings_, fetcher, profile, comp, job, **kw)
    monkeypatch.setattr(research, "research_company", flaky)
    ids = research.run(store, settings, http=acme_web(clock).client())
    assert len(ids) == 1 and any(e["type"] == "error" and e["payload"]["stage"] == "research"
                                 for e in store.tables["events"])


# ------------------------------------------------------------------------------------------------- robots & fetcher
def test_robots_longest_match_wins_and_wildcards_work():
    r = Robots.parse(NEWS_ROBOTS)
    ua = "JobPilot/0.1 (personal job-search assistant)"
    assert r.allowed("https://news.google.com/", ua)
    assert not r.allowed("https://news.google.com/rss/search?q=%22Acme%22", ua)       # live Google News today
    assert r.allowed("https://news.google.com/topics/abc", ua)
    assert not Robots.parse("User-agent: jobpilot\nDisallow: /x\n").allowed("https://a.example/x/y", ua)
    assert Robots.parse("User-agent: jobpilot\nDisallow:\n\nUser-agent: *\nDisallow: /").allowed("https://a.example/", ua)
    star = Robots.parse("User-agent: *\nDisallow: /*.pdf$\nAllow: /docs/*.pdf$\n")
    assert not star.allowed("https://a.example/files/x.pdf", ua) and star.allowed("https://a.example/docs/x.pdf", ua)
    assert star.allowed("https://a.example/files/x.pdf?v=1", ua)
    assert Robots.parse("").allowed("https://a.example/anything", ua)


def test_fetcher_robots_status_codes(clock):
    web = FakeWeb(clock)
    web.add("https://down.example/robots.txt", "oops", status=503)
    web.add("https://down.example/page", "<p>hi</p>")
    web.add("https://open.example/page", "<p>hi</p>")                   # robots.txt 404 -> allowed
    f = Fetcher(web.client(), "JobPilot/0.1")
    assert f.get("https://down.example/page") is None and ("https://down.example/page", "robots") in f.skipped
    assert f.get("https://open.example/page").text == "<p>hi</p>"


def test_fetcher_follows_redirects_with_checks_and_refuses_private_hosts(clock):
    web = FakeWeb(clock)
    web.add("https://a.example/old", "", status=301, headers={"location": "https://a.example/new"})
    web.add("https://a.example/new", "<p>moved</p>")
    web.add("https://a.example/evil", "", status=302, headers={"location": "http://169.254.169.254/latest/meta-data"})
    f = Fetcher(web.client(), "JobPilot/0.1")
    got = f.get("https://a.example/old")
    assert got.final_url == "https://a.example/new" and got.text == "<p>moved</p>"
    assert f.get("https://a.example/evil") is None and not any("169.254" in u for u in web.urls())
    for host in ("localhost", "127.0.0.1", "10.1.2.3", "169.254.169.254", "[::1]", "printer.local"):
        assert not is_public_host(host.strip("[]")), host
    assert is_public_host("acmefreight.example")


def test_feed_parser_handles_rss_atom_and_refuses_dtds():
    atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Release 2</title>'
            '<link href="https://a.example/r2"/><updated>2026-12-01T10:00:00Z</updated></entry></feed>')
    assert parse_feed(atom) == [{"title": "Release 2", "url": "https://a.example/r2", "date": "2026-12-01",
                                 "source": ""}]
    bomb = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><rss><channel><item><title>&lol;</title>' \
           '</item></channel></rss>'
    assert parse_feed(bomb) == [] and parse_feed("not xml") == []
