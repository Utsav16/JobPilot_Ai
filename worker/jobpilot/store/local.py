"""SQLite backend for local / offline use (`mode: local`, tests, the demo).

Goal: behave like the Supabase backend so code that passes locally also works on Postgres. So the tables are built
from `schema.TABLES` and mirror the SQL migration: column defaults, NOT NULL columns, foreign keys with their
ON DELETE actions, the enum CHECK constraints, unique natural keys, `updated_at` triggers, generated ids (which,
as in Postgres, callers may not set). JSON and vector columns are stored as JSON text.

`rpc("match_chunks", ...)` re-implements the SQL function in Python: cosine top-50 + keyword top-50 merged with
reciprocal-rank fusion (k = 60). The keyword half imitates `websearch_to_tsquery('english', ...)`: terms are ANDed,
`or` separates alternatives, "quoted phrases" must be adjacent and `-term` excludes; stop words are dropped and a
light suffix stemmer stands in for Snowball.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from .. import schema
from .base import Row, Where

UTC = timezone.utc
NOW = object()            # default sentinel: "the time of the write"

_SQL_TYPES = {"id": "INTEGER PRIMARY KEY AUTOINCREMENT", "int": "INTEGER", "float": "REAL", "text": "TEXT",
              "bool": "INTEGER", "json": "TEXT", "ts": "TEXT", "vector": "TEXT"}

# ---- mirrors of supabase/migrations/20261216000000_init.sql (tests/test_core_store_local.py checks them) ----
DEFAULTS: dict[str, dict[str, Any]] = {
    "settings": {"daily_send_cap": 12, "quiet_hours": {"start": "21:00", "end": "08:00", "tz": "Asia/Kolkata"},
                 "scoring_weights": {}, "preferences": {}, "updated_at": NOW},
    "sources": {"token": "", "enabled": True},
    "companies": {"funding": {}, "domain_tags": [], "created_at": NOW, "updated_at": NOW},
    "jobs": {"source_token": "", "first_seen_at": NOW, "last_seen_at": NOW, "eligibility": "unclear",
             "status": "new"},
    "matches": {"components": {}, "reasons": [], "created_at": NOW},
    "contacts": {"created_at": NOW},
    "briefs": {"recent": [], "problems": [], "team": [], "fit": [], "sources": [], "created_at": NOW},
    "artifacts": {"status": "proposed", "created_at": NOW, "updated_at": NOW},
    "outreach": {"checks": {}, "status": "draft", "created_at": NOW, "updated_at": NOW},
    "messages": {"handled": False, "created_at": NOW},
    "events": {"payload": {}, "created_at": NOW},
    "documents": {"meta": {}, "created_at": NOW, "updated_at": NOW},
    "chunks": {"created_at": NOW},
    "ai_runs": {"ok": True, "meta": {}, "created_at": NOW},
    "bandit_arms": {"alpha": 1, "beta": 1, "updated_at": NOW},
}
NOT_NULL: dict[str, set[str]] = {
    "settings": {"daily_send_cap", "quiet_hours", "scoring_weights", "preferences", "updated_at"},
    "sources": {"kind", "token", "enabled"},
    "companies": {"name", "funding", "domain_tags", "created_at", "updated_at"},
    "jobs": {"source_kind", "source_token", "external_id", "company_name", "title", "url", "first_seen_at",
             "last_seen_at", "eligibility", "status"},
    "matches": {"job_id", "score", "components", "reasons", "created_at"},
    "contacts": {"created_at"},
    "briefs": {"company_id", "summary", "recent", "problems", "team", "fit", "sources", "created_at"},
    "artifacts": {"company_id", "title", "idea", "status", "created_at", "updated_at"},
    "outreach": {"channel", "kind", "body", "checks", "status", "created_at", "updated_at"},
    "messages": {"direction", "handled", "created_at"},
    "events": {"type", "payload", "created_at"},
    "documents": {"kind", "title", "content", "meta", "created_at", "updated_at"},
    "chunks": {"document_id", "ordinal", "content", "created_at"},
    "ai_runs": {"task", "model", "ok", "meta", "created_at"},
    "bandit_arms": {"arm", "alpha", "beta", "updated_at"},
}
FOREIGN_KEYS: dict[tuple[str, str], tuple[str, str]] = {
    ("jobs", "company_id"): ("companies", "SET NULL"),
    ("matches", "job_id"): ("jobs", "CASCADE"),
    ("contacts", "company_id"): ("companies", "CASCADE"),
    ("briefs", "company_id"): ("companies", "CASCADE"),
    ("briefs", "job_id"): ("jobs", "SET NULL"),
    ("artifacts", "company_id"): ("companies", "CASCADE"),
    ("artifacts", "job_id"): ("jobs", "SET NULL"),
    ("outreach", "company_id"): ("companies", "CASCADE"),
    ("outreach", "job_id"): ("jobs", "SET NULL"),
    ("outreach", "contact_id"): ("contacts", "SET NULL"),
    ("outreach", "artifact_id"): ("artifacts", "SET NULL"),
    ("messages", "outreach_id"): ("outreach", "SET NULL"),
    ("messages", "company_id"): ("companies", "SET NULL"),
    ("messages", "contact_id"): ("contacts", "SET NULL"),
    ("events", "company_id"): ("companies", "CASCADE"),
    ("events", "job_id"): ("jobs", "SET NULL"),
    ("documents", "company_id"): ("companies", "CASCADE"),
    ("chunks", "document_id"): ("documents", "CASCADE"),
}
UPDATED_AT_TRIGGER = {"companies", "artifacts", "outreach", "documents", "settings"}

# ---- mirrors of supabase/migrations/20261217000000_v2_agent.sql (new tables + ALTER TABLE … ADD COLUMN) ----
_V2_DEFAULTS: dict[str, dict[str, Any]] = {
    "settings": {"autonomy": "approve_package", "agent_enabled": True, "caps": {}},
    "contacts": {"is_founder": False, "email_status": "unknown", "profile_urls": [], "evidence": []},
    "messages": {"extracted": {}},
    "opportunities": {"stage": "discovered", "stage_updated_at": NOW, "priority": 0, "autonomy": "approve_package",
                      "package": {}, "created_at": NOW, "updated_at": NOW},
    "verifications": {"signals": [], "checked_at": NOW},
    "resume_versions": {"fact_ids": [], "changes": [], "checks": {}, "status": "draft", "created_at": NOW},
    "applications": {"fields": [], "checks": {}, "status": "prepared", "created_at": NOW, "updated_at": NOW},
    "tasks": {"payload": {}, "status": "queued", "priority": 50, "run_after": NOW, "attempts": 0, "max_attempts": 3,
              "created_at": NOW, "updated_at": NOW},
    "agent_runs": {"started_at": NOW, "stats": {}},
    "brain_lessons": {"scope": "global", "evidence": [], "support": 1, "contradict": 0, "status": "proposed",
                      "source": "reflection", "created_at": NOW, "updated_at": NOW},
    "playbooks": {"status": "candidate", "created_at": NOW},
    "eval_runs": {"details": {}, "created_at": NOW},
    "notifications": {"payload": {}, "status": "pending", "created_at": NOW},
}
_V2_NOT_NULL: dict[str, set[str]] = {
    "settings": {"autonomy", "agent_enabled", "caps"},
    "contacts": {"is_founder", "email_status", "profile_urls", "evidence"},
    "messages": {"extracted"},
    "opportunities": {"job_id", "stage", "stage_updated_at", "priority", "autonomy", "package", "created_at",
                      "updated_at"},
    "verifications": {"job_id", "verdict", "score", "signals", "checked_at"},
    "resume_versions": {"version", "fact_ids", "changes", "checks", "status", "created_at"},
    "applications": {"job_id", "ats", "form_url", "fields", "checks", "status", "created_at", "updated_at"},
    "tasks": {"type", "payload", "status", "priority", "run_after", "attempts", "max_attempts", "created_at",
              "updated_at"},
    "agent_runs": {"kind", "started_at", "stats"},
    "brain_lessons": {"text", "scope", "evidence", "support", "contradict", "status", "source", "created_at",
                      "updated_at"},
    "playbooks": {"name", "version", "content", "status", "created_at"},
    "eval_runs": {"playbook", "version", "eval_set", "score", "n", "details", "created_at"},
    "notifications": {"channel", "type", "payload", "status", "created_at"},
}
_V2_FOREIGN_KEYS: dict[tuple[str, str], tuple[str, str]] = {
    ("messages", "job_id"): ("jobs", "SET NULL"),
    ("opportunities", "job_id"): ("jobs", "CASCADE"),
    ("opportunities", "company_id"): ("companies", "CASCADE"),
    ("verifications", "job_id"): ("jobs", "CASCADE"),
    ("verifications", "company_id"): ("companies", "CASCADE"),
    ("resume_versions", "job_id"): ("jobs", "SET NULL"),
    ("applications", "job_id"): ("jobs", "CASCADE"),
    ("applications", "opportunity_id"): ("opportunities", "CASCADE"),
    ("applications", "resume_version_id"): ("resume_versions", "SET NULL"),
    ("tasks", "opportunity_id"): ("opportunities", "CASCADE"),
    ("notifications", "opportunity_id"): ("opportunities", "CASCADE"),
}
for _t, _vals in _V2_DEFAULTS.items():
    DEFAULTS.setdefault(_t, {}).update(_vals)
for _t, _cols in _V2_NOT_NULL.items():
    NOT_NULL.setdefault(_t, set()).update(_cols)
FOREIGN_KEYS.update(_V2_FOREIGN_KEYS)
UPDATED_AT_TRIGGER |= {"opportunities", "applications", "tasks", "brain_lessons"}

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "is", "not_null", "ilike"}
_CMP = {"neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


# --------------------------------------------------------------------------------------------- value conversion
def normalize_ts(value: Any) -> str:
    """ISO-8601 UTC ('+00:00'), so text comparison in SQLite orders like timestamptz does in Postgres."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        s = value.strip()
        s = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        try:
            dt = datetime.fromisoformat(s)
        except ValueError as exc:
            raise ValueError(f"not an ISO-8601 timestamp: {value!r}") from exc
    else:
        raise TypeError(f"timestamp must be datetime/date/ISO string, not {type(value).__name__}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _to_db(table: str, col: str, typ: str, value: Any) -> Any:
    """Python value -> SQLite value, with the type checks Postgres would make."""
    if value is None:
        return None
    where = f"{table}.{col}"
    if typ == "json":
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if typ == "vector":
        vec = [float(x) for x in (value.tolist() if isinstance(value, np.ndarray) else value)]
        if len(vec) != schema.EMBED_DIM:
            raise ValueError(f"{where}: expected {schema.EMBED_DIM} dimensions, got {len(vec)}")
        return json.dumps(vec, separators=(",", ":"))
    if typ == "bool":
        if isinstance(value, bool):
            return int(value)
        raise TypeError(f"{where}: expected bool, got {type(value).__name__}")
    if typ == "ts":
        return normalize_ts(value)
    if typ in ("int", "id"):
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise TypeError(f"{where}: expected int, got {type(value).__name__}")
        number = float(value)
        if not number.is_integer():
            raise ValueError(f"{where}: expected an integer, got {value!r}")
        return int(number)
    if typ == "float":
        if isinstance(value, bool):
            raise TypeError(f"{where}: expected a number, got bool")
        return float(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)        # Postgres casts JSON numbers into text columns
    raise TypeError(f"{where}: expected text, got {type(value).__name__}")


def _from_db(typ: str, value: Any) -> Any:
    if value is None:
        return None
    if typ in ("json", "vector"):
        return json.loads(value)
    if typ == "bool":
        return bool(value)
    return value


@lru_cache(maxsize=256)
def _like_regex(pattern: str) -> re.Pattern[str]:
    """SQL LIKE pattern (%, _, backslash escape) -> case-insensitive regex."""
    out, i = [], 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        out.append(".*" if ch == "%" else "." if ch == "_" else re.escape(ch))
        i += 1
    return re.compile("".join(out), re.IGNORECASE | re.DOTALL)


def _ilike(value: Any, pattern: Any) -> int | None:
    if value is None or pattern is None:
        return None
    return 1 if _like_regex(str(pattern)).fullmatch(str(value)) else 0


# --------------------------------------------------------------------------------------------- keyword search
_STOP = set("""i me my myself we our ours ourselves you your yours yourself yourselves he him his himself she her
hers herself it its itself they them their theirs themselves what which who whom this that these those am is are
was were be been being have has had having do does did doing a an the and but if or because as until while of at by
for with about against between into through during before after above below to from up down in out on off over
under again further then once here there when where why how all any both each few more most other some such no nor
not only own same so than too very s t can will just don should now""".split())
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def _stem(w: str) -> str:
    """Porter step 1 (plurals, -ed/-ing, y→i): enough to match 'engineers' with 'engineering'."""
    if len(w) <= 3:
        return w
    if w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("ies"):
        w = w[:-3] + "i"
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    for suf in ("ing", "ed"):
        stem = w[: -len(suf)]
        if w.endswith(suf) and len(stem) >= 3 and re.search(r"[aeiouy]", stem):
            w = stem
            break
    if len(w) > 3 and w.endswith("y") and w[-2] not in "aeiou":
        w = w[:-1] + "i"
    return w


def _lexemes(text: str) -> list[str]:
    return [_stem(t) for t in _WORD.findall(text.lower()) if t not in _STOP]


def parse_websearch(query: str) -> list[list[tuple[bool, tuple[str, ...]]]]:
    """Alternatives (OR) of AND-lists of (negated, phrase lexemes)."""
    alts: list[list[tuple[bool, tuple[str, ...]]]] = []
    cur: list[tuple[bool, tuple[str, ...]]] = []
    for tok in re.findall(r'-?"[^"]*"?|\S+', query or ""):
        if tok.lower() == "or":
            if cur:
                alts.append(cur)
            cur = []
            continue
        neg = tok.startswith("-") and len(tok) > 1
        body = tok[1:] if neg else tok
        terms = _lexemes(body.strip('"'))
        if not terms:
            continue
        if body.startswith('"'):
            cur.append((neg, tuple(terms)))
        else:
            cur.extend((neg, (t,)) for t in terms)
    if cur:
        alts.append(cur)
    return [a for a in alts if any(not neg for neg, _ in a)]


def _has_phrase(tokens: list[str], phrase: tuple[str, ...]) -> bool:
    n = len(phrase)
    return any(tuple(tokens[i:i + n]) == phrase for i in range(len(tokens) - n + 1))


def keyword_rank(query: list[list[tuple[bool, tuple[str, ...]]]], content: str) -> float:
    """0 when the content does not match the query, else a ts_rank-like frequency score."""
    tokens = _lexemes(content)
    best = 0.0
    for alt in query:
        if any(_has_phrase(tokens, ph) == neg for neg, ph in alt):
            continue
        score = sum(math.log1p(sum(1 for i in range(len(tokens) - len(ph) + 1)
                                   if tuple(tokens[i:i + len(ph)]) == ph)) for neg, ph in alt if not neg)
        best = max(best, score)
    return best


# --------------------------------------------------------------------------------------------- store
class LocalStore:
    """SQLite implementation of the `Store` protocol (see store/base.py for the semantics)."""

    def __init__(self, settings: Any, path: str | Path | None = None):
        self.owner_id: str = settings.owner_id
        self.path = str(path) if path is not None else str(settings.sqlite_path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.create_function("py_ilike", 2, _ilike, deterministic=True)
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._create_tables()

    def __repr__(self) -> str:
        return f"LocalStore({self.path!r}, owner={self.owner_id!r})"

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> LocalStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- schema
    def _create_tables(self) -> None:
        with self._lock, self._conn:
            for table, cols in schema.TABLES.items():
                self._conn.execute(_ddl(table, cols))
                have = {r["name"] for r in self._conn.execute(f'PRAGMA table_info("{table}")')}
                for col, typ in cols.items():        # columns added to schema.py after the file was created
                    if col not in have and typ != "id":
                        self._conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {_SQL_TYPES[typ]}')

    def _cols(self, table: str) -> dict[str, str]:
        try:
            return schema.TABLES[table]
        except KeyError:
            raise ValueError(f"unknown table {table!r}") from None

    def _type(self, table: str, col: str) -> str:
        cols = self._cols(table)
        if col not in cols:
            raise ValueError(f"unknown column {table}.{col}")
        return cols[col]

    # -- writes
    def _check_owner(self, row: Row) -> None:
        if "owner_id" in row and row["owner_id"] != self.owner_id:
            raise ValueError("rows are owner-scoped: owner_id is set by the store and must not differ")

    def _prepare_insert(self, table: str, row: Row, now: str) -> dict[str, Any]:
        cols = self._cols(table)
        self._check_owner(row)
        if "id" in row and cols.get("id") == "id":
            raise ValueError(f"{table}.id is generated by the database; use update() to change existing rows")
        values = {c: _to_db(table, c, self._type(table, c), v) for c, v in row.items() if c != "owner_id"}
        for col, default in DEFAULTS.get(table, {}).items():
            if col not in row:
                values[col] = now if default is NOW else _to_db(table, col, cols[col], default)
        values["owner_id"] = self.owner_id
        return values

    def insert(self, table: str, rows: list[Row]) -> list[Row]:
        now = normalize_ts(datetime.now(UTC))
        out = []
        with self._lock, self._conn:
            for row in rows:
                values = self._prepare_insert(table, row, now)
                cols = list(values)
                sql = (f'INSERT INTO "{table}" ({", ".join(_q(c) for c in cols)}) '
                       f'VALUES ({", ".join("?" for _ in cols)}) RETURNING *')
                out.append(self._decode(table, self._conn.execute(sql, [values[c] for c in cols]).fetchone()))
        return out

    def upsert(self, table: str, rows: list[Row], on_conflict: tuple[str, ...] | None = None) -> list[Row]:
        keys = tuple(on_conflict or schema.UNIQUE.get(table, ()))
        if not keys:
            raise ValueError(f"{table} has no natural key in schema.UNIQUE; pass on_conflict")
        for k in keys:
            self._type(table, k)
        now = normalize_ts(datetime.now(UTC))
        out = []
        with self._lock, self._conn:
            for row in rows:
                out.append(self._upsert_one(table, row, keys, now))
        return out

    def _upsert_one(self, table: str, row: Row, keys: tuple[str, ...], now: str) -> Row:
        values = self._prepare_insert(table, row, now)
        cols = list(values)
        update = [c for c in row if c not in keys and c != "owner_id"]
        if table in UPDATED_AT_TRIGGER and "updated_at" not in row:
            update.append("updated_at")
        action = ("DO UPDATE SET " + ", ".join(f"{_q(c)} = excluded.{_q(c)}" for c in update)) if update \
            else "DO NOTHING"
        sql = (f'INSERT INTO "{table}" ({", ".join(_q(c) for c in cols)}) VALUES ({", ".join("?" for _ in cols)}) '
               f'ON CONFLICT ({", ".join(_q(k) for k in keys)}) {action} RETURNING *')
        got = self._conn.execute(sql, [values[c] for c in cols]).fetchone()
        if got is None:          # DO NOTHING on a conflict: return the stored row
            cond = " AND ".join(f"{_q(k)} IS ?" for k in keys)
            got = self._conn.execute(f'SELECT * FROM "{table}" WHERE {cond} ORDER BY rowid DESC LIMIT 1',
                                     [values[k] for k in keys]).fetchone()
        return self._decode(table, got)

    def update(self, table: str, where: Where, values: Row) -> list[Row]:
        if not values:
            raise ValueError("update() needs at least one column to set")
        self._check_owner(values)
        if "id" in values and self._cols(table).get("id") == "id":
            raise ValueError(f"{table}.id is generated and cannot be updated")
        sets = {c: _to_db(table, c, self._type(table, c), v) for c, v in values.items() if c != "owner_id"}
        if table in UPDATED_AT_TRIGGER and "updated_at" not in values:
            sets["updated_at"] = normalize_ts(datetime.now(UTC))
        clause = self._where(table, where)
        if clause is None:
            return []
        cond, params = clause
        assignments = ", ".join(f"{_q(c)} = ?" for c in sets)
        sql = f'UPDATE "{table}" SET {assignments} WHERE {cond} RETURNING *'
        with self._lock, self._conn:
            rows = self._conn.execute(sql, list(sets.values()) + params).fetchall()
        return [self._decode(table, r) for r in rows]

    def delete(self, table: str, where: Where) -> int:
        clause = self._where(table, where)
        if clause is None:
            return 0
        cond, params = clause
        with self._lock, self._conn:
            return self._conn.execute(f'DELETE FROM "{table}" WHERE {cond}', params).rowcount

    # -- reads
    def select(self, table: str, where: Where | None = None, order: str | None = None, desc: bool = False,
               limit: int | None = None) -> list[Row]:
        clause = self._where(table, where or {})
        if clause is None or limit == 0:
            return []
        cond, params = clause
        sql = f'SELECT * FROM "{table}" WHERE {cond}'
        if order:
            self._type(table, order)
            sql += f' ORDER BY {_q(order)} {"DESC" if desc else "ASC"} NULLS LAST, rowid ASC'
        else:
            sql += " ORDER BY rowid ASC"
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be >= 0")
            sql += f" LIMIT {int(limit)}"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode(table, r) for r in rows]

    def count(self, table: str, where: Where | None = None) -> int:
        clause = self._where(table, where or {})
        if clause is None:
            return 0
        cond, params = clause
        with self._lock:
            return int(self._conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE {cond}', params).fetchone()[0])

    def rpc(self, name: str, params: dict[str, Any]) -> list[Row]:
        if name != "match_chunks":
            raise ValueError(f"unknown database function {name!r} (LocalStore implements only match_chunks)")
        return self._match_chunks(params)

    # -- internals
    def _decode(self, table: str, row: sqlite3.Row) -> Row:
        cols = self._cols(table)
        return {c: _from_db(cols[c], row[c]) for c in cols}

    def _where(self, table: str, where: Where) -> tuple[str, list[Any]] | None:
        """SQL condition (always owner-scoped) + params; None when the filter can match nothing (empty `in`)."""
        self._cols(table)
        parts, params = ['"owner_id" = ?'], [self.owner_id]
        for col, cond in where.items():
            piece = self._condition(table, col, cond)
            if piece is None:
                return None
            parts.append(piece[0])
            params += piece[1]
        return " AND ".join(parts), params

    def _condition(self, table: str, col: str, cond: Any) -> tuple[str, list[Any]] | None:
        typ = self._type(table, col)
        op, val = split_condition(cond)
        q = _q(col)
        if op == "eq":
            if val is None:
                return f"{q} IS NULL", []
            if isinstance(val, (list, tuple, set)) and typ != "json":
                raise ValueError(f"{table}.{col}: use ('in', [...]) to match several values")
            return f"{q} = ?", [_to_db(table, col, typ, val)]
        if op in _CMP:
            if val is None:
                raise ValueError(f"{op} needs a value; use ('is', None) or ('not_null', True) for NULL checks")
            return f"{q} {_CMP[op]} ?", [_to_db(table, col, typ, val)]
        if op == "in":
            vals = list(val)
            if not vals:
                return None
            return f"{q} IN ({', '.join('?' for _ in vals)})", [_to_db(table, col, typ, v) for v in vals]
        if op == "is":
            if val is None:
                return f"{q} IS NULL", []
            if isinstance(val, bool):
                return f"{q} = ?", [int(val)]
            raise ValueError("('is', x) accepts None, True or False")
        if op == "not_null":
            return (f"{q} IS NOT NULL" if val else f"{q} IS NULL"), []
        return f"py_ilike({q}, ?) = 1", [str(val)]

    def _match_chunks(self, p: dict[str, Any]) -> list[Row]:
        """Python twin of public.match_chunks (see module docstring)."""
        count = int(p.get("match_count") or 8)
        sql = ('SELECT c.id, c.document_id, d.kind, d.title, c.content, c.embedding FROM "chunks" c '
               'JOIN "documents" d ON d.id = c.document_id WHERE c.owner_id = ?')
        params: list[Any] = [self.owner_id]
        kinds = p.get("filter_kinds")
        if kinds is not None:
            if not kinds:
                return []
            sql += f" AND d.kind IN ({', '.join('?' for _ in kinds)})"
            params += list(kinds)
        if p.get("filter_company") is not None:
            sql += " AND d.company_id = ?"
            params.append(int(p["filter_company"]))
        with self._lock:
            base = self._conn.execute(sql, params).fetchall()
        v_rank = _vector_ranks(base, p.get("query_embedding"))
        t_rank = _text_ranks(base, p.get("query_text") or "")
        scored = []
        for r in base:
            if r["id"] in v_rank or r["id"] in t_rank:
                score = sum(1.0 / (60 + rank[r["id"]]) for rank in (v_rank, t_rank) if r["id"] in rank)
                scored.append({"chunk_id": r["id"], "document_id": r["document_id"], "kind": r["kind"],
                               "title": r["title"], "content": r["content"], "score": score})
        scored.sort(key=lambda x: (-x["score"], x["chunk_id"]))
        return scored[:count]


def split_condition(cond: Any) -> tuple[str, Any]:
    """`("gte", 5)` -> ("gte", 5); any other value -> ("eq", value). Shared with the Supabase backend."""
    if isinstance(cond, tuple) and len(cond) == 2 and isinstance(cond[0], str):
        if cond[0] not in OPS:
            raise ValueError(f"unknown filter operator {cond[0]!r}; use one of {sorted(OPS)}")
        return cond[0], cond[1]
    return "eq", cond


def _vector_ranks(rows: list[sqlite3.Row], query: Any) -> dict[int, int]:
    """chunk id -> rank (1 = closest) for the 50 nearest chunks by cosine distance."""
    with_emb = [r for r in rows if r["embedding"] is not None]
    if query is None or not with_emb:
        return {}
    q = np.asarray(query, dtype=np.float32)
    m = np.asarray([json.loads(r["embedding"]) for r in with_emb], dtype=np.float32)
    norms = np.linalg.norm(m, axis=1) * float(np.linalg.norm(q))
    with np.errstate(divide="ignore", invalid="ignore"):
        dist = 1.0 - (m @ q) / norms
    dist = np.where(np.isfinite(dist), dist, np.inf)      # zero vectors sort last, like NaN in pgvector
    order = sorted(range(len(with_emb)), key=lambda i: (float(dist[i]), with_emb[i]["id"]))[:50]
    return {with_emb[i]["id"]: rank for rank, i in enumerate(order, start=1)}


def _text_ranks(rows: list[sqlite3.Row], query_text: str) -> dict[int, int]:
    """chunk id -> rank (1 = best) for the 50 best keyword matches."""
    query = parse_websearch(query_text)
    if not query:
        return {}
    scored = [(keyword_rank(query, r["content"] or ""), r["id"]) for r in rows]
    hits = sorted(((s, cid) for s, cid in scored if s > 0), key=lambda x: (-x[0], x[1]))[:50]
    return {cid: rank for rank, (_, cid) in enumerate(hits, start=1)}


def _q(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"bad identifier {name!r}")
    return f'"{name}"'


def _ddl(table: str, cols: dict[str, str]) -> str:
    """CREATE TABLE built from schema.py plus the constraint mirrors above."""
    defs = []
    for col, typ in cols.items():
        d = f"{_q(col)} {_SQL_TYPES[typ]}"
        if col == "owner_id" or col in NOT_NULL.get(table, set()):
            d += " NOT NULL"
        allowed = schema.ENUMS.get((table, col))
        if allowed:
            d += f" CHECK ({_q(col)} IN ({', '.join(repr(a) for a in allowed)}))"
        fk = FOREIGN_KEYS.get((table, col))
        if fk:
            d += f" REFERENCES {_q(fk[0])}(id) ON DELETE {fk[1]}"
        defs.append(d)
    unique = schema.UNIQUE.get(table)
    if unique:
        defs.append(f"UNIQUE ({', '.join(_q(c) for c in unique)})")
    return f"CREATE TABLE IF NOT EXISTS {_q(table)} ({', '.join(defs)})"
