"""LocalStore (SQLite) semantics: the Store contract, owner scoping, SQL-migration parity and match_chunks."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from core_helpers import local_store, make_settings

from jobpilot import schema
from jobpilot.config import REPO_ROOT
from jobpilot.store.local import DEFAULTS, FOREIGN_KEYS, NOT_NULL, NOW, LocalStore, keyword_rank, parse_websearch

DIM = schema.EMBED_DIM


def job(n: int, **kw):
    row = {"source_kind": "greenhouse", "source_token": "acme", "external_id": f"j{n}", "company_name": "Acme",
           "title": f"Engineer {n}", "url": f"https://example.com/{n}"}
    row.update(kw)
    return row


@pytest.fixture()
def store(tmp_path):
    s = local_store(tmp_path)
    yield s
    s.close()


def one_hot(i: int) -> list[float]:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


# --------------------------------------------------------------------------------------------- CRUD & types
def test_insert_returns_ids_defaults_and_owner(store):
    co = store.insert("companies", [{"name": "Acme"}])[0]
    assert co["id"] == 1 and co["owner_id"] == "test-owner"
    assert co["funding"] == {} and co["domain_tags"] == [] and co["created_at"].endswith("+00:00")
    j = store.insert("jobs", [job(1, company_id=co["id"])])[0]
    assert j["status"] == "new" and j["eligibility"] == "unclear" and j["source_token"] == "acme"
    assert j["first_seen_at"] and j["last_seen_at"]
    assert store.insert("jobs", []) == []


def test_json_bool_vector_round_trip(store):
    co = store.insert("companies", [{"name": "Acme", "funding": {"round": "A", "usd": 5_000_000},
                                     "domain_tags": ["logistics", "ai"]}])[0]
    assert co["funding"] == {"round": "A", "usd": 5_000_000} and co["domain_tags"] == ["logistics", "ai"]
    j = store.insert("jobs", [job(1, remote_flag=True, comp={"min": 1, "max": 2}, yoe_min=3)])[0]
    assert j["remote_flag"] is True and j["comp"] == {"min": 1, "max": 2} and j["yoe_min"] == 3.0
    doc = store.insert("documents", [{"kind": "note", "title": "t", "content": "c"}])[0]
    ch = store.insert("chunks", [{"document_id": doc["id"], "ordinal": 0, "content": "x", "embedding": one_hot(3)}])[0]
    assert len(ch["embedding"]) == DIM and ch["embedding"][3] == 1.0
    assert store.insert("messages", [{"direction": "in"}])[0]["handled"] is False


def test_timestamps_are_normalised_to_utc(store):
    a = store.insert("events", [{"type": "note", "created_at": "2026-12-01T10:00:00Z"}])[0]
    b = store.insert("events", [{"type": "note", "created_at": "2026-12-01T15:30:00+05:30"}])[0]
    c = store.insert("events", [{"type": "note", "created_at": datetime(2026, 12, 2, tzinfo=timezone.utc)}])[0]
    assert a["created_at"] == b["created_at"] == "2026-12-01T10:00:00+00:00"
    assert c["created_at"] == "2026-12-02T00:00:00+00:00"
    newer = store.select("events", {"created_at": ("gte", datetime(2026, 12, 1, 12, tzinfo=timezone.utc))})
    assert [e["id"] for e in newer] == [c["id"]]
    with pytest.raises(ValueError, match="ISO-8601"):
        store.insert("events", [{"type": "note", "created_at": "yesterday"}])


def test_where_operators(store):
    store.insert("jobs", [job(1, yoe_min=2, title="Forward Deployed Engineer", status="shortlisted"),
                          job(2, yoe_min=5, title="ML engineer", status="new"),
                          job(3, title="Solutions Architect", status="filtered_out")])
    ids = lambda where: [r["id"] for r in store.select("jobs", where)]  # noqa: E731
    assert ids({"status": "new"}) == [2]
    assert ids({"status": ("in", ["new", "shortlisted"])}) == [1, 2]
    assert ids({"status": ("in", [])}) == []
    assert ids({"yoe_min": ("gte", 2)}) == [1, 2]
    assert ids({"yoe_min": ("gt", 2)}) == [2]
    assert ids({"yoe_min": ("lte", 2)}) == [1]
    assert ids({"yoe_min": ("lt", 5)}) == [1]
    assert ids({"yoe_min": ("neq", 2)}) == [2]            # NULL never matches <> (SQL semantics)
    assert ids({"yoe_min": ("is", None)}) == [3]
    assert ids({"yoe_min": None}) == [3]
    assert ids({"yoe_min": ("not_null", True)}) == [1, 2]
    assert ids({"yoe_min": ("not_null", False)}) == [3]
    assert ids({"title": ("ilike", "%ENGINEER%")}) == [1, 2]
    assert ids({"title": ("ilike", "solutions_architect")}) == [3]
    assert ids({"title": ("ilike", "ml%")}) == [2]
    assert ids({"status": "new", "yoe_min": ("gte", 1)}) == [2]
    store.update("jobs", {"id": 1}, {"remote_flag": True})
    store.update("jobs", {"id": 2}, {"remote_flag": False})
    assert ids({"remote_flag": ("is", True)}) == [1]
    assert ids({"remote_flag": ("is", False)}) == [2]
    assert ids({"remote_flag": False}) == [2]
    assert store.count("jobs", {"status": ("in", [])}) == 0
    with pytest.raises(ValueError, match="unknown filter operator"):
        store.select("jobs", {"status": ("like", "x")})
    with pytest.raises(ValueError, match="use \\('in'"):
        store.select("jobs", {"status": ["new"]})


def test_ilike_escapes_and_unicode(store):
    store.insert("companies", [{"name": "100%_Real"}, {"name": "100x Real"}, {"name": "Zürich AG"}])
    assert [c["name"] for c in store.select("companies", {"name": ("ilike", r"100\%\_real")})] == ["100%_Real"]
    assert [c["name"] for c in store.select("companies", {"name": ("ilike", "zÜrich%")})] == ["Zürich AG"]


def test_order_limit_and_nulls_last(store):
    store.insert("jobs", [job(1, yoe_min=3), job(2), job(3, yoe_min=1), job(4, yoe_min=3)])
    asc = [r["id"] for r in store.select("jobs", order="yoe_min")]
    desc = [r["id"] for r in store.select("jobs", order="yoe_min", desc=True)]
    assert asc == [3, 1, 4, 2] and desc == [1, 4, 3, 2]            # NULLs last both ways; ties by id
    assert [r["id"] for r in store.select("jobs", order="yoe_min", desc=True, limit=2)] == [1, 4]
    assert store.select("jobs", limit=0) == []
    with pytest.raises(ValueError, match="unknown column"):
        store.select("jobs", order="nope")


def test_owner_scoping(tmp_path):
    a = LocalStore(make_settings(tmp_path, owner_id="owner-a"), path=tmp_path / "shared.sqlite3")
    b = LocalStore(make_settings(tmp_path, owner_id="owner-b"), path=tmp_path / "shared.sqlite3")
    try:
        a.insert("companies", [{"name": "Acme"}])
        b.insert("companies", [{"name": "Acme"}, {"name": "Beta"}])      # same natural key, other owner: allowed
        assert [c["name"] for c in a.select("companies")] == ["Acme"]
        assert b.count("companies") == 2
        assert a.update("companies", {"name": "Beta"}, {"notes": "x"}) == []
        assert a.delete("companies", {"name": "Beta"}) == 0
        assert b.count("companies", {"name": "Beta"}) == 1
        with pytest.raises(ValueError, match="owner"):
            a.insert("companies", [{"name": "Gamma", "owner_id": "owner-b"}])
        a.insert("companies", [{"name": "Delta", "owner_id": "owner-a"}])   # the store's own id is fine
    finally:
        a.close()
        b.close()


def test_upsert_merges_only_given_columns(store):
    first = store.upsert("companies", [{"name": "Acme", "domain": "acme.example", "stage": "seed"}])[0]
    again = store.upsert("companies", [{"name": "Acme", "notes": "met at a meetup"}])[0]
    assert again["id"] == first["id"]
    assert again["domain"] == "acme.example" and again["stage"] == "seed" and again["notes"] == "met at a meetup"
    assert again["updated_at"] >= first["updated_at"] and again["created_at"] == first["created_at"]
    assert store.count("companies") == 1
    keys_only = store.upsert("companies", [{"name": "Acme"}])[0]        # all columns are keys: DO NOTHING
    assert keys_only["id"] == first["id"] and keys_only["notes"] == "met at a meetup"
    m1 = store.upsert("matches", [{"job_id": store.insert("jobs", [job(1)])[0]["id"], "score": 50}])[0]
    store.update("matches", {"job_id": m1["job_id"]}, {"decided": "pursue"})
    m2 = store.upsert("matches", [{"job_id": m1["job_id"], "score": 70, "reasons": ["better"]}])[0]
    assert m2["score"] == 70 and m2["decided"] == "pursue" and m2["reasons"] == ["better"]


def test_upsert_custom_key_and_errors(store):
    store.insert("jobs", [job(1)])
    got = store.upsert("jobs", [{**job(1), "title": "Renamed"}], on_conflict=("owner_id", "source_kind", "external_id"))
    assert got[0]["title"] == "Renamed" and store.count("jobs") == 1
    with pytest.raises(ValueError, match="no natural key"):
        store.upsert("events", [{"type": "note"}])
    with pytest.raises(ValueError, match="generated"):
        store.upsert("companies", [{"id": 5, "name": "X"}])


def test_update_and_delete(store):
    co = store.insert("companies", [{"name": "Acme"}])[0]
    before = co["updated_at"]
    rows = store.update("companies", {"id": co["id"]}, {"stage": "series_a"})
    assert rows[0]["stage"] == "series_a" and rows[0]["updated_at"] >= before
    assert store.update("companies", {"id": 999}, {"stage": "seed"}) == []
    with pytest.raises(ValueError, match="at least one column"):
        store.update("companies", {"id": co["id"]}, {})
    with pytest.raises(ValueError, match="generated"):
        store.update("companies", {"id": co["id"]}, {"id": 7})
    store.insert("jobs", [job(1), job(2)])
    assert store.delete("jobs", {"external_id": "j1"}) == 1
    assert store.delete("jobs", {"external_id": ("in", [])}) == 0
    assert store.count("jobs") == 1


def test_foreign_keys_mirror_on_delete_actions(store):
    co = store.insert("companies", [{"name": "Acme"}])[0]
    j = store.insert("jobs", [job(1, company_id=co["id"])])[0]
    store.insert("contacts", [{"company_id": co["id"], "name": "Ana"}])
    store.insert("matches", [{"job_id": j["id"], "score": 10}])
    store.delete("companies", {"id": co["id"]})
    assert store.count("contacts") == 0                        # contacts.company_id: on delete cascade
    assert store.select("jobs")[0]["company_id"] is None       # jobs.company_id: on delete set null
    store.delete("jobs", {"id": j["id"]})
    assert store.count("matches") == 0                         # matches.job_id: on delete cascade
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("briefs", [{"company_id": 12345, "summary": "no such company"}])


def test_constraints_enum_not_null_types(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("jobs", [job(1, status="maybe")])          # CHECK enum
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("jobs", [{k: v for k, v in job(2).items() if k != "url"}])   # NOT NULL url
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("jobs", [job(3, eligibility=None)])        # explicit NULL does not take the default
    with pytest.raises(ValueError, match="generated"):
        store.insert("jobs", [job(4, id=10)])
    with pytest.raises(ValueError, match="unknown column"):
        store.insert("jobs", [job(5, colour="blue")])
    with pytest.raises(ValueError, match="unknown table"):
        store.select("nope")
    with pytest.raises(ValueError, match="768"):
        store.insert("chunks", [{"document_id": 1, "ordinal": 0, "content": "x", "embedding": [1.0, 2.0]}])
    with pytest.raises(TypeError):
        store.insert("jobs", [job(6, remote_flag="yes")])
    assert store.insert("jobs", [job(7, external_id=12345)])[0]["external_id"] == "12345"   # number -> text


def test_unique_natural_keys(store):
    store.insert("jobs", [job(1)])
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("jobs", [job(1)])
    store.insert("contacts", [{"name": "A"}, {"name": "B"}])   # NULL email/company never collide (like Postgres)
    assert store.count("contacts") == 2


def test_schema_changes_add_missing_columns(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE "events" ("id" INTEGER PRIMARY KEY AUTOINCREMENT, "owner_id" TEXT NOT NULL, '
                 '"type" TEXT NOT NULL)')
    conn.commit()
    conn.close()
    s = LocalStore(make_settings(tmp_path), path=path)
    try:
        assert s.insert("events", [{"type": "note", "payload": {"a": 1}}])[0]["payload"] == {"a": 1}
    finally:
        s.close()


# --------------------------------------------------------------------------------------------- SQL parity
SQL = "\n".join(p.read_text(encoding="utf-8")
                for p in sorted((REPO_ROOT / "supabase" / "migrations").glob("*.sql")))


def sql_columns():
    for m in re.finditer(r"create table public\.(\w+) \((.*?)\n\);", SQL, re.S):
        table = m.group(1)
        for raw in m.group(2).splitlines():
            line = raw.split("--", 1)[0].strip().rstrip(",")
            cm = re.match(r"(\w+)\s+(\S+)\s*(.*)$", line)
            if cm and cm.group(1) not in ("unique", "primary", "check", "constraint"):
                yield table, cm.group(1), cm.group(2).lower(), cm.group(3)
    for m in re.finditer(r"alter table public\.(\w+)\s+(.*?);", SQL, re.S):     # v2+: ALTER TABLE … ADD COLUMN
        for raw in m.group(2).splitlines():
            line = raw.split("--", 1)[0].strip().rstrip(",")
            cm = re.match(r"add column\s+(\w+)\s+(\S+)\s*(.*)$", line)
            if cm:
                yield m.group(1), cm.group(1), cm.group(2).lower(), cm.group(3)


def test_constraint_mirrors_match_the_sql_migration():
    for table, col, typ, raw in sql_columns():
        rest = raw.lower()
        if col in ("id", "owner_id") or typ == "tsvector":
            continue
        required = "not null" in rest or "primary key" in rest
        assert (col in NOT_NULL.get(table, set())) == required, f"NOT NULL drift: {table}.{col}"
        assert (col in DEFAULTS.get(table, {})) == ("default" in rest), f"DEFAULT drift: {table}.{col}"
        fk = re.search(r"references public\.(\w+) \(id\)(?: on delete (cascade|set null))?", rest)
        if fk:
            assert FOREIGN_KEYS[(table, col)] == (fk.group(1), (fk.group(2) or "no action").upper()), (table, col)
        else:
            assert (table, col) not in FOREIGN_KEYS
        lit = re.search(r"default ('[^']*'|\d+|true|false|now\(\))", raw, re.I)
        if lit:
            value = DEFAULTS[table][col]
            text = lit.group(1)
            if text == "now()":
                assert value is NOW
            elif text in ("true", "false"):
                assert value is (text == "true")
            elif text.isdigit():
                assert value == int(text)
            elif typ.endswith("[]"):
                assert value == []
            elif typ == "jsonb":
                assert value == json.loads(text.strip("'"))
            else:
                assert value == text.strip("'")


# --------------------------------------------------------------------------------------------- match_chunks
@pytest.fixture()
def rag_store(store):
    co = store.insert("companies", [{"name": "Acme"}])[0]
    docs = store.insert("documents", [
        {"kind": "fact_sheet", "title": "facts", "content": "..."},
        {"kind": "brief", "title": "acme brief", "content": "...", "company_id": co["id"]},
        {"kind": "project", "title": "reasoning", "content": "..."},
    ])
    store.insert("chunks", [
        {"document_id": docs[0]["id"], "ordinal": 0, "content": "Built a text-to-SQL assistant for finance teams",
         "embedding": one_hot(0)},
        {"document_id": docs[1]["id"], "ordinal": 0, "content": "Acme ships logistics agents and route planners",
         "embedding": one_hot(1)},
        {"document_id": docs[2]["id"], "ordinal": 0, "content": "Trained a small reasoning model with GRPO",
         "embedding": one_hot(2)},
        {"document_id": docs[2]["id"], "ordinal": 1, "content": "Evaluation of SQL generation quality",
         "embedding": None},
    ])
    return store, co


def test_match_chunks_hybrid_rrf(rag_store):
    store, _ = rag_store
    rows = store.rpc("match_chunks", {"query_embedding": one_hot(0), "query_text": "SQL", "match_count": 8,
                                      "filter_kinds": None, "filter_company": None})
    assert set(rows[0]) == {"chunk_id", "document_id", "kind", "title", "content", "score"}
    assert rows[0]["chunk_id"] == 1 and rows[0]["score"] == pytest.approx(2 / 61)   # rank 1 in both lists
    assert {r["chunk_id"] for r in rows} == {1, 2, 3, 4}       # 3 by vector + chunk 4 by keyword only
    assert next(r for r in rows if r["chunk_id"] == 4)["score"] == pytest.approx(1 / 62)


def test_match_chunks_filters_and_count(rag_store):
    store, co = rag_store
    only_brief = store.rpc("match_chunks", {"query_embedding": one_hot(0), "query_text": "",
                                            "filter_company": co["id"]})
    assert [r["kind"] for r in only_brief] == ["brief"]
    kinds = store.rpc("match_chunks", {"query_embedding": None, "query_text": "grpo reasoning",
                                       "filter_kinds": ["project"]})
    assert [r["chunk_id"] for r in kinds] == [3]
    assert store.rpc("match_chunks", {"query_embedding": one_hot(5), "query_text": "x", "match_count": 2}) and \
        len(store.rpc("match_chunks", {"query_embedding": one_hot(5), "query_text": "x", "match_count": 2})) == 2
    assert store.rpc("match_chunks", {"query_embedding": None, "query_text": "the of and"}) == []
    assert store.rpc("match_chunks", {"query_embedding": one_hot(0), "query_text": "", "filter_kinds": []}) == []
    with pytest.raises(ValueError, match="match_chunks"):
        store.rpc("other_function", {})


def test_match_chunks_is_owner_scoped(tmp_path, rag_store):
    store, _ = rag_store
    other = LocalStore(make_settings(tmp_path, owner_id="someone-else"), path=store.path)
    try:
        assert other.rpc("match_chunks", {"query_embedding": one_hot(0), "query_text": "SQL"}) == []
    finally:
        other.close()


@pytest.mark.parametrize("query, text, matches", [
    ("sql finance", "Built a text-to-SQL assistant for finance teams", True),
    ("sql logistics", "Built a text-to-SQL assistant for finance teams", False),        # AND
    ("logistics or finance", "Built a text-to-SQL assistant for finance teams", True),  # OR
    ("finance -sql", "Built a text-to-SQL assistant for finance teams", False),         # negation
    ('"finance teams"', "Built a text-to-SQL assistant for finance teams", True),       # phrase
    ('"teams finance"', "Built a text-to-SQL assistant for finance teams", False),
    ("engineering", "Two engineers joined", True),                                       # stemming
    ("queries", "One query per request", True),
])
def test_keyword_semantics(query, text, matches):
    assert (keyword_rank(parse_websearch(query), text) > 0) is matches


def test_vector_ignores_zero_and_missing_embeddings(store):
    doc = store.insert("documents", [{"kind": "note", "title": "n", "content": "c"}])[0]
    store.insert("chunks", [{"document_id": doc["id"], "ordinal": 0, "content": "zero", "embedding": [0.0] * DIM},
                            {"document_id": doc["id"], "ordinal": 1, "content": "near", "embedding": one_hot(7)}])
    rows = store.rpc("match_chunks", {"query_embedding": one_hot(7), "query_text": ""})
    assert [r["content"] for r in rows] == ["near", "zero"]     # zero vector sorts last, like NaN in pgvector
    assert rows[0]["score"] > rows[1]["score"]


def test_files_persist_between_connections(tmp_path):
    settings = make_settings(tmp_path)
    s = LocalStore(settings)                  # default path: settings.sqlite_path
    s.insert("companies", [{"name": "Acme"}])
    s.close()
    again = LocalStore(settings)
    try:
        assert again.count("companies") == 1 and str(settings.sqlite_path) == again.path
    finally:
        again.close()


def test_now_default_is_recent(store):
    e = store.insert("events", [{"type": "note"}])[0]
    created = datetime.fromisoformat(e["created_at"])
    assert abs(created - datetime.now(timezone.utc)) < timedelta(minutes=1)
