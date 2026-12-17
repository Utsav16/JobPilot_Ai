"""SupabaseStore: the PostgREST requests it makes (headers, filters, upserts, paging, rpc) via httpx.MockTransport."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from core_helpers import make_settings

from jobpilot.store.supabase import StoreError, SupabaseStore

KEY = "service-role-key-for-tests-only"
OWNER = "6f1c2e8a-0000-4000-8000-000000000001"


class FakePostgrest:
    """Records requests; answers with canned rows (or a callable per (method, path))."""

    def __init__(self, answers=None):
        self.requests: list[httpx.Request] = []
        self.answers = answers or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, urlsplit(str(request.url)).path)
        answer = self.answers.get(key)
        if callable(answer):
            return answer(request)
        if answer is not None:
            return answer
        if request.method in ("POST", "PATCH"):
            body = json.loads(request.content or b"[]")
            rows = body if isinstance(body, list) else [body]
            return httpx.Response(201, json=[{**r, "id": i + 1} for i, r in enumerate(rows)])
        return httpx.Response(200, json=[])

    def last(self) -> httpx.Request:
        return self.requests[-1]


def params(request: httpx.Request) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(str(request.url)).query, keep_blank_values=True)


@pytest.fixture()
def api():
    return FakePostgrest()


@pytest.fixture()
def store(tmp_path, api):
    settings = make_settings(tmp_path, mode="supabase", owner_id=OWNER, supabase_url="https://proj.supabase.co",
                             supabase_service_key=KEY)
    s = SupabaseStore(settings, transport=httpx.MockTransport(api), page_size=2, sleep=lambda _s: None)
    yield s
    s.close()


def test_headers_owner_stamp_and_representation(store, api):
    rows = store.insert("companies", [{"name": "Acme", "domain_tags": ["ai"]}])
    req = api.last()
    assert req.method == "POST" and req.url.path == "/rest/v1/companies"
    assert req.headers["apikey"] == KEY and req.headers["authorization"] == f"Bearer {KEY}"
    assert req.headers["prefer"] == "return=representation"
    assert json.loads(req.content) == [{"name": "Acme", "domain_tags": ["ai"], "owner_id": OWNER}]
    assert rows[0]["id"] == 1
    assert KEY not in repr(store)


def test_upsert_on_conflict_and_merge_duplicates(store, api):
    store.upsert("jobs", [{"source_kind": "lever", "external_id": "x1", "company_name": "A", "title": "T",
                           "url": "https://e.example/1"}])
    req = api.last()
    assert ("on_conflict", "owner_id,source_kind,external_id") in params(req)
    assert req.headers["prefer"] == "resolution=merge-duplicates,return=representation"
    store.upsert("matches", [{"job_id": 3, "score": 50.0}])
    assert ("on_conflict", "job_id") in params(api.last())


def test_bulk_bodies_are_grouped_by_key_set_and_keep_order(store, api):
    out = store.insert("events", [{"type": "note"}, {"type": "found", "job_id": 2}, {"type": "note"}])
    posts = [r for r in api.requests if r.method == "POST"]
    assert len(posts) == 2                                         # PostgREST bulk bodies need identical keys
    assert [r["type"] for r in out] == ["note", "found", "note"]


@pytest.mark.parametrize("table, where, expected", [
    ("outreach", {"status": "draft"}, ("status", "eq.draft")),
    ("outreach", {"status": ("in", ["draft", "approved"])}, ("status", 'in.("draft","approved")')),
    ("jobs", {"title": ("in", ["a,b", 'say "hi"'])}, ("title", 'in.("a,b","say \\"hi\\"")')),
    ("jobs", {"id": ("in", [1, 2])}, ("id", "in.(1,2)")),
    ("matches", {"score": ("gte", 60)}, ("score", "gte.60")),
    ("matches", {"score": ("gt", 1.5)}, ("score", "gt.1.5")),
    ("matches", {"score": ("lte", 3)}, ("score", "lte.3")),
    ("matches", {"score": ("lt", 3)}, ("score", "lt.3")),
    ("outreach", {"status": ("neq", "sent")}, ("status", "neq.sent")),
    ("matches", {"decided": ("is", None)}, ("decided", "is.null")),
    ("matches", {"decided": None}, ("decided", "is.null")),
    ("messages", {"handled": ("is", False)}, ("handled", "is.false")),
    ("messages", {"handled": True}, ("handled", "eq.true")),
    ("contacts", {"email": ("not_null", True)}, ("email", "not.is.null")),
    ("jobs", {"title": ("ilike", "%engineer%")}, ("title", "ilike.*engineer*")),
    ("events", {"created_at": ("gte", datetime(2026, 12, 1, tzinfo=timezone.utc))},
     ("created_at", "gte.2026-12-01T00:00:00+00:00")),
])
def test_filters_map_to_postgrest(store, api, table, where, expected):
    store.select(table, where)
    got = params(api.last())
    assert ("owner_id", f"eq.{OWNER}") in got
    assert expected in got


def test_empty_in_short_circuits_without_a_request(store, api):
    assert store.select("jobs", {"id": ("in", [])}) == []
    assert store.count("jobs", {"id": ("in", [])}) == 0
    assert store.update("jobs", {"id": ("in", [])}, {"status": "closed"}) == []
    assert store.delete("jobs", {"id": ("in", [])}) == 0
    assert api.requests == []


def test_select_pages_until_a_short_page(store, api):
    pages = [[{"id": 1}, {"id": 2}], [{"id": 3}, {"id": 4}], [{"id": 5}]]
    api.answers[("GET", "/rest/v1/jobs")] = lambda req: httpx.Response(200, json=pages.pop(0))
    rows = store.select("jobs", {"status": "new"}, order="posted_at", desc=True)
    assert [r["id"] for r in rows] == [1, 2, 3, 4, 5]
    offsets = [dict(params(r))["offset"] for r in api.requests]
    assert offsets == ["0", "2", "4"]
    assert dict(params(api.requests[0]))["order"] == "posted_at.desc.nullslast,id.asc"


def test_select_limit_and_default_order(store, api):
    api.answers[("GET", "/rest/v1/jobs")] = lambda req: httpx.Response(200, json=[{"id": 1}, {"id": 2}])
    assert len(store.select("jobs", limit=2)) == 2
    q = dict(params(api.last()))
    assert q["limit"] == "2" and q["order"] == "id.asc" and q["select"] == "*"
    store.select("matches")
    assert dict(params(api.last()))["order"] == "job_id.asc"
    store.select("bandit_arms")
    assert dict(params(api.last()))["order"] == "arm.asc"


def test_update_patch_and_delete(store, api):
    api.answers[("DELETE", "/rest/v1/outreach")] = httpx.Response(200, json=[{"owner_id": OWNER}] * 3)
    store.update("outreach", {"id": 7}, {"status": "cancelled"})
    req = api.last()
    assert req.method == "PATCH" and ("id", "eq.7") in params(req) and ("owner_id", f"eq.{OWNER}") in params(req)
    assert json.loads(req.content) == {"status": "cancelled"} and req.headers["prefer"] == "return=representation"
    assert store.delete("outreach", {"status": "skipped"}) == 3
    with pytest.raises(ValueError, match="generated"):
        store.update("outreach", {"id": 7}, {"id": 8})
    with pytest.raises(ValueError, match="owner"):
        store.update("outreach", {"id": 7}, {"owner_id": "someone-else"})


def test_count_reads_content_range(store, api):
    api.answers[("GET", "/rest/v1/jobs")] = httpx.Response(200, json=[{"owner_id": OWNER}],
                                                          headers={"Content-Range": "0-0/42"})
    assert store.count("jobs", {"status": "new"}) == 42
    assert api.last().headers["prefer"] == "count=exact"
    api.answers[("GET", "/rest/v1/jobs")] = httpx.Response(200, json=[], headers={"Content-Range": "*/0"})
    assert store.count("jobs") == 0


def test_rpc_adds_owner_and_parses_vectors(store, api):
    api.answers[("POST", "/rest/v1/rpc/match_chunks")] = httpx.Response(200, json=[
        {"chunk_id": 1, "document_id": 2, "kind": "fact_sheet", "title": "facts", "content": "x", "score": 0.03}])
    rows = store.rpc("match_chunks", {"query_embedding": [0.1] * 768, "query_text": "sql", "match_count": 8,
                                      "filter_kinds": None, "filter_company": None})
    body = json.loads(api.last().content)
    assert body["p_owner"] == OWNER and body["query_text"] == "sql" and len(body["query_embedding"]) == 768
    assert api.last().url.path == "/rest/v1/rpc/match_chunks"
    assert rows[0]["chunk_id"] == 1
    api.answers[("GET", "/rest/v1/chunks")] = httpx.Response(200, json=[{"id": 1, "embedding": "[0.5,0.25]"}])
    assert store.select("chunks")[0]["embedding"] == [0.5, 0.25]   # pgvector comes back as text


def test_errors_are_explicit_and_never_leak_the_key(store, api):
    api.answers[("GET", "/rest/v1/jobs")] = httpx.Response(
        400, json={"code": "42703", "message": "column jobs.colour does not exist", "details": None, "hint": None})
    with pytest.raises(StoreError) as err:
        store.select("jobs")
    assert "42703" in str(err.value) and KEY not in str(err.value)
    with pytest.raises(ValueError, match="unknown column"):
        store.select("jobs", {"colour": "blue"})
    with pytest.raises(ValueError, match="unknown table"):
        store.insert("nope", [{}])


def test_transient_errors_are_retried_for_idempotent_calls(store, api):
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        return httpx.Response(503, json={"message": "busy"}) if calls["n"] < 3 else httpx.Response(200, json=[])

    api.answers[("GET", "/rest/v1/jobs")] = flaky
    assert store.select("jobs") == []
    assert calls["n"] == 3
    api.answers[("POST", "/rest/v1/events")] = httpx.Response(503, json={"message": "busy"})
    with pytest.raises(StoreError, match="503"):
        store.insert("events", [{"type": "note"}])             # inserts are not retried (not idempotent)
    assert sum(1 for r in api.requests if r.method == "POST") == 1


def test_requires_url_and_key(tmp_path):
    with pytest.raises(ValueError, match="SUPABASE_URL"):
        SupabaseStore(make_settings(tmp_path, mode="supabase", owner_id=OWNER))
