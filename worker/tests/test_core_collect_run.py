"""collect.run end to end over MockTransport: filtering, companies, dedupe, closing, isolation of failures."""
from __future__ import annotations

import copy
from datetime import timedelta

import httpx
import pytest
from core_helpers import FakeClock, Router, fixture, local_store, make_settings, polite, responder, write_sources

from jobpilot import collect
from jobpilot.collect.normalize import iso, utcnow

BOARDS = [("Acme AI", "greenhouse", "acmeai"), ("LedgerCo", "lever", "ledgerco"),
          ("Vectorly", "ashby", "vectorly"), ("Broken Co", "greenhouse", "broken")]
FEEDS = {"hn_whos_hiring": True, "remoteok": True, "remotive": False}


def routes(override: dict | None = None):
    r = {("boards-api.greenhouse.io", "/v1/boards/acmeai/jobs"): fixture("greenhouse_board.json"),
         ("boards-api.greenhouse.io", "/v1/boards/broken/jobs"): (500, {"error": "down"}),
         ("api.lever.co", "/v0/postings/ledgerco"): fixture("lever_postings.json"),
         ("api.ashbyhq.com", "/posting-api/job-board/vectorly"): fixture("ashby_board.json"),
         ("hn.algolia.com", "/api/v1/search_by_date"): fixture("hn_search.json"),
         ("hn.algolia.com", "/api/v1/items/50716606"): fixture("hn_thread.json"),
         ("remoteok.com", "/api"): fixture("remoteok.json")}
    r.update(override or {})
    return r


@pytest.fixture()
def env(tmp_path):
    settings = make_settings(tmp_path)
    write_sources(settings.sources_path, BOARDS, FEEDS)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def run(settings, store, router, clock=None, **kw):
    return collect.run(store, settings, http=polite(router, clock=clock or FakeClock(), retries=1), **kw)


def test_collects_keeps_ai_roles_and_isolates_a_failing_source(env):
    settings, store = env
    router = Router(routes())
    r = run(settings, store, router)
    assert r["sources"]["greenhouse:broken"]["status"] == "error" and r["errors"] == 1 and not r["ok"]
    for key in ("greenhouse:acmeai", "lever:ledgerco", "ashby:vectorly", "hn", "remoteok"):
        assert r["sources"][key]["status"] == "ok", key
    assert "remotive" not in r["sources"]                                 # switched off in sources.yaml
    titles = sorted(j["title"] for j in store.select("jobs"))
    assert titles == sorted(["Forward Deployed Engineer", "Applied AI Engineer", "AI Engineer, Ledger Agents",
                             "Solutions Engineer", "Senior ML Engineer", "Forward Deployed Engineer",
                             "AI Solutions Engineer", "Applied AI Engineer (Remote)", "Senior AI Engineer"])
    assert r["new"] == 9 and r["kept"] == 9 and r["fetched"] > r["kept"]
    assert {j["status"] for j in store.select("jobs")} == {"new"}
    fams = {j["title"]: j["family"] for j in store.select("jobs", {"source_kind": "greenhouse"})}
    assert fams == {"Forward Deployed Engineer": "fde", "Applied AI Engineer": "aie"}
    errors = store.select("events", {"type": "error"})
    assert len(errors) == 1 and errors[0]["payload"]["source"] == "greenhouse:broken"
    found = store.select("events", {"type": "found"})
    assert sum(e["payload"]["new"] for e in found) == 9
    statuses = {(s["kind"], s["token"]): s["last_status"] for s in store.select("sources")}
    assert statuses[("greenhouse", "broken")].startswith("error:") and statuses[("lever", "ledgerco")] == \
        "ok: 1 kept, 1 new"


def test_companies_are_created_once_with_domains_from_urls(env):
    settings, store = env
    run(settings, store, Router(routes()))
    companies = {c["name"]: c for c in store.select("companies")}
    assert companies["Acme AI"]["domain"] == "acme-ai.example"           # from the careers URL, not the ATS
    assert companies["Acme AI"]["website"] == "https://acme-ai.example"
    assert companies["Acme Robotics"]["domain"] == "acmerobotics.example"
    assert companies["Gamma Labs"]["domain"] == "gammalabs.example"
    assert companies["Orbital Data"]["domain"] == "orbitaldata.example"
    assert companies["Delta AI"]["domain"] is None                       # never invented from the name
    assert companies["LedgerCo"]["domain"] is None
    jobs = store.select("jobs")
    assert all(j["company_id"] == companies[j["company_name"]]["id"] for j in jobs)
    store.update("companies", {"name": "LedgerCo"}, {"domain": "ledger.example", "stage": "seed"})
    run(settings, store, Router(routes()))
    again = {c["name"]: c for c in store.select("companies")}
    assert len(again) == len(companies) and again["LedgerCo"]["domain"] == "ledger.example"


def test_rerun_refreshes_last_seen_without_duplicates(env):
    settings, store = env
    run(settings, store, Router(routes()))
    old = iso(utcnow() - timedelta(days=5))
    store.update("jobs", {"source_kind": "lever"}, {"last_seen_at": old, "status": "shortlisted"})
    r = run(settings, store, Router(routes()))
    assert r["new"] == 0 and r["sources"]["lever:ledgerco"]["unchanged"] == 1
    lever = store.select("jobs", {"source_kind": "lever"})
    assert len(lever) == 1 and lever[0]["last_seen_at"] > old and lever[0]["status"] == "shortlisted"
    assert store.count("jobs") == 9


def test_changed_content_is_updated_and_rescreened(env):
    settings, store = env
    run(settings, store, Router(routes()))
    store.update("jobs", {"source_kind": "lever"}, {"status": "shortlisted"})
    edited = copy.deepcopy(fixture("lever_postings.json"))
    edited[0]["description"] = "<div>Now also owns evals for our agents.</div>"
    r = run(settings, store, Router(routes({("api.lever.co", "/v0/postings/ledgerco"): edited})))
    assert r["sources"]["lever:ledgerco"]["updated"] == 1
    job = store.select("jobs", {"source_kind": "lever"})[0]
    assert job["status"] == "new" and "owns evals" in job["description"]


def test_reposts_are_deduped_by_content_hash_but_other_locations_are_kept(env):
    settings, store = env
    run(settings, store, Router(routes()))
    board = copy.deepcopy(fixture("greenhouse_board.json"))
    repost = copy.deepcopy(board["jobs"][0])
    repost["id"] = 4999                                                # same JD, same place, new id
    elsewhere = copy.deepcopy(board["jobs"][0])
    elsewhere["id"] = 5000
    elsewhere["location"] = {"name": "London, United Kingdom"}         # same JD, different place
    board["jobs"] += [repost, elsewhere]
    r = run(settings, store, Router(routes({("boards-api.greenhouse.io", "/v1/boards/acmeai/jobs"): board})))
    gh = r["sources"]["greenhouse:acmeai"]
    assert gh["duplicates"] == 1 and gh["new"] == 1
    ids = sorted(j["external_id"] for j in store.select("jobs", {"source_kind": "greenhouse"}))
    assert ids == ["4001", "4003", "5000"]


def test_jobs_unseen_for_21_days_are_closed_unless_the_owner_acted(env):
    settings, store = env
    co = store.insert("companies", [{"name": "Old Co"}])[0]
    stale = iso(utcnow() - timedelta(days=30))
    base = {"company_id": co["id"], "company_name": "Old Co", "title": "Forward Deployed Engineer",
            "url": "https://old.example/1", "last_seen_at": stale, "source_token": "oldco"}
    store.insert("jobs", [{**base, "source_kind": "greenhouse", "external_id": "s1", "status": "shortlisted"},
                          {**base, "source_kind": "greenhouse", "external_id": "s2", "status": "pursuing"},
                          {**base, "source_kind": "manual", "external_id": "s3", "status": "shortlisted"},
                          {**base, "source_kind": "lever", "external_id": "s4", "status": "new",
                           "last_seen_at": iso(utcnow() - timedelta(days=20))}])
    r = run(settings, store, Router(routes()))
    status = {j["external_id"]: j["status"] for j in store.select("jobs", {"company_id": co["id"]})}
    assert status == {"s1": "closed", "s2": "pursuing", "s3": "shortlisted", "s4": "new"}
    assert r["closed"] == 1
    closed = store.select("events", {"type": "closed"})
    assert closed[0]["payload"]["count"] == 1


def test_robots_txt_disallow_blocks_a_source_without_an_error(env):
    settings, store = env
    router = Router(routes({("api.lever.co", "/robots.txt"): "User-agent: *\nDisallow: /v0/\n"}))
    r = run(settings, store, router)
    assert r["sources"]["lever:ledgerco"]["status"] == "blocked" and r["blocked"] == 1
    assert "/v0/postings/ledgerco" not in router.paths("api.lever.co")
    assert not [e for e in store.select("events", {"type": "error"}) if "lever" in e["payload"]["source"]]


def test_kinds_filter_limit_and_unknown_kind(env):
    settings, store = env
    router = Router(routes())
    r = run(settings, store, router, kinds=["greenhouse"], limit_per_source=1)
    assert set(r["sources"]) == {"greenhouse:acmeai", "greenhouse:broken"}
    assert r["sources"]["greenhouse:acmeai"]["kept"] == 1 and store.count("jobs") == 1
    assert not router.paths("api.lever.co")
    with pytest.raises(ValueError, match="unknown source kinds"):
        collect.run(store, settings, kinds=["myspace"])


def test_requests_are_spaced_per_host_and_identify_themselves(env):
    settings, store = env
    clock = FakeClock()
    seen: list[tuple[str, float, str]] = []
    router = Router(routes())

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, clock.t, request.headers.get("user-agent", "")))
        return router(request)

    client = collect.http.PoliteClient(user_agent="JobPilot/0.1 (test)", transport=httpx.MockTransport(recording),
                                       retries=1, sleep=clock.sleep, clock=clock.clock)
    collect.run(store, settings, http=client)
    by_host: dict[str, list[float]] = {}
    for host, t, ua in seen:
        by_host.setdefault(host, []).append(t)
        assert ua == "JobPilot/0.1 (test)"
    for host, times in by_host.items():
        assert all(b - a >= 1.0 for a, b in zip(times, times[1:])), host
    assert sum(1 for h, _, _ in seen if h == "hn.algolia.com") == 3       # robots + search + thread


def test_sources_table_controls_enabled(env):
    settings, store = env
    run(settings, store, Router(routes()))
    store.update("sources", {"kind": "ashby", "token": "vectorly"}, {"enabled": False})
    router = Router(routes())
    r = run(settings, store, router)
    assert "ashby:vectorly" not in r["sources"] and not router.paths("api.ashbyhq.com")


def test_bad_sources_yaml_is_an_explicit_error(tmp_path):
    settings = make_settings(tmp_path)
    settings.sources_path.write_text("sources:\n  - {company: X, kind: myspace, token: x}\n", encoding="utf-8")
    store = local_store(tmp_path, settings)
    try:
        with pytest.raises(ValueError, match="bad source entry"):
            collect.run(store, settings, http=polite(Router()))
    finally:
        store.close()


def test_missing_sources_file_collects_nothing(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    try:
        r = collect.run(store, settings, http=polite(Router({("x", "/"): responder(200, {})})))
        assert r["sources"] == {} and r["new"] == 0
    finally:
        store.close()


def test_same_external_id_twice_in_one_fetch_is_written_once(env):
    settings, store = env
    board = copy.deepcopy(fixture("greenhouse_board.json"))
    board["jobs"].append(copy.deepcopy(board["jobs"][0]))
    board["jobs"][-1]["content"] = "&lt;p&gt;Edited copy with LLM agents.&lt;/p&gt;"
    r = run(settings, store, Router(routes({("boards-api.greenhouse.io", "/v1/boards/acmeai/jobs"): board})))
    assert r["sources"]["greenhouse:acmeai"]["duplicates"] == 1
    assert store.count("jobs", {"external_id": "4001"}) == 1
