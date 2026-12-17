"""Test doubles for the ops tests: an in-memory Store that behaves like the real backends.

FakeStore implements the Store protocol (jobpilot/store/base.py) and is strict on purpose. Unknown tables or
columns raise KeyError. Values outside schema.ENUMS raise ValueError. Equality with None raises (write
("is", None)). Natural-key uniqueness (schema.UNIQUE) is enforced. Code that passes here should behave the same on
LocalStore and SupabaseStore.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from jobpilot.schema import ENUMS, TABLES, UNIQUE

Row = dict[str, Any]

# Column defaults from the SQL migration that the code under test may rely on.
DEFAULTS: dict[str, dict[str, Any]] = {
    "jobs": {"status": "new", "eligibility": "unclear", "source_token": ""},
    "artifacts": {"status": "proposed"},
    "outreach": {"status": "draft", "checks": {}},
    "messages": {"handled": False},
    "events": {"payload": {}},
    "sources": {"enabled": True, "token": ""},
    "companies": {"funding": {}, "domain_tags": []},
    "documents": {"meta": {}},
    "ai_runs": {"ok": True, "meta": {}},
    "matches": {"components": {}, "reasons": []},
    "settings": {"daily_send_cap": 12, "quiet_hours": {"start": "21:00", "end": "08:00", "tz": "Asia/Kolkata"},
                 "scoring_weights": {}, "preferences": {},
                 "autonomy": "approve_package", "agent_enabled": True, "caps": {}},
    # v2 (supabase/migrations/20261217000000_v2_agent.sql)
    "contacts": {"is_founder": False, "email_status": "unknown", "profile_urls": [], "evidence": []},
    "opportunities": {"stage": "discovered", "priority": 0, "autonomy": "approve_package", "package": {}},
    "verifications": {"signals": []},
    "resume_versions": {"fact_ids": [], "changes": [], "checks": {}, "status": "draft"},
    "applications": {"fields": [], "checks": {}, "status": "prepared"},
    "tasks": {"payload": {}, "status": "queued", "priority": 50, "attempts": 0, "max_attempts": 3},
    "agent_runs": {"stats": {}},
    "brain_lessons": {"scope": "global", "evidence": [], "support": 1, "contradict": 0, "status": "proposed",
                      "source": "reflection"},
    "playbooks": {"status": "candidate"},
    "eval_runs": {"details": {}},
    "notifications": {"payload": {}, "status": "pending"},
}
DEFAULTS["messages"]["extracted"] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_time(value: Any) -> Any:
    """Compare ISO timestamps as datetimes (like Postgres timestamptz), everything else as is.

    A date-only string ('2026-12-17') is midnight UTC, as Postgres casts it for a timestamptz comparison."""
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        except ValueError:
            return value
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", value):
        text = value.replace(" ", "T", 1).replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return value
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return value


def _like(pattern: str) -> re.Pattern[str]:
    out = []
    for ch in pattern:
        out.append(".*" if ch == "%" else "." if ch == "_" else re.escape(ch))
    return re.compile("^" + "".join(out) + "$", re.I | re.S)


def _matches(row: Row, where: dict[str, Any] | None) -> bool:
    for col, cond in (where or {}).items():
        value = row.get(col)
        if isinstance(cond, tuple):
            op, arg = cond
            if op == "in":
                if value is None or value not in list(arg):
                    return False
            elif op == "is":
                if value is not arg and not (arg is None and value is None):
                    return False
            elif op == "not_null":
                if (value is not None) != bool(arg):
                    return False
            elif op == "ilike":
                if value is None or not _like(str(arg)).match(str(value)):
                    return False
            elif op in ("gte", "gt", "lte", "lt", "neq"):
                if value is None:
                    return False
                a, b = _as_time(value), _as_time(arg)
                ok = {"gte": a >= b, "gt": a > b, "lte": a <= b, "lt": a < b, "neq": a != b}[op]
                if not ok:
                    return False
            else:
                raise ValueError(f"unknown where operator {op!r}")
        else:
            if cond is None:
                raise ValueError(f"where {col!r}: equality with None never matches in SQL; use ('is', None)")
            if value != cond:
                return False
    return True


class FakeStore:
    """Strict in-memory Store. `owner_id` scopes every call, like the real backends.

    `before_update` (optional) runs before each update with (table, where, values). Tests use it to simulate another
    writer changing a row mid-run.
    """

    def __init__(self, owner_id: str = "owner-1") -> None:
        self.owner_id = owner_id
        self.tables: dict[str, list[Row]] = {t: [] for t in TABLES}
        self._next_id: dict[str, int] = {t: 1 for t in TABLES}
        self.before_update: Callable[[str, dict[str, Any], Row], None] | None = None
        self.calls: list[tuple[str, str]] = []

    # -- validation
    def _check(self, table: str, row: Row) -> None:
        if table not in TABLES:
            raise KeyError(f"unknown table {table!r}")
        for col, value in row.items():
            if col not in TABLES[table]:
                raise KeyError(f"{table}.{col} is not a column in schema.py")
            allowed = ENUMS.get((table, col))
            if allowed is not None and value is not None and value not in allowed:
                raise ValueError(f"{table}.{col}={value!r} is not one of {allowed}")

    def _scoped(self, table: str) -> list[Row]:
        rows = self.tables[table]
        if "owner_id" in TABLES[table]:
            return [r for r in rows if r.get("owner_id") == self.owner_id]
        return list(rows)

    def _key(self, table: str, row: Row, cols: tuple[str, ...]) -> tuple[Any, ...]:
        return tuple(row.get(c) for c in cols)

    def _new_row(self, table: str, row: Row) -> Row:
        full: Row = {c: None for c in TABLES[table]}
        full.update(copy.deepcopy(DEFAULTS.get(table, {})))
        for ts in ("created_at", "updated_at", "first_seen_at", "last_seen_at"):
            if ts in full:
                full[ts] = _now_iso()
        full.update(copy.deepcopy(row))
        if "owner_id" in full:
            full["owner_id"] = self.owner_id
        if TABLES[table].get("id") == "id" and full.get("id") is None:
            full["id"] = self._next_id[table]
        if isinstance(full.get("id"), int):
            self._next_id[table] = max(self._next_id[table], full["id"] + 1)
        self._check(table, full)
        return full

    # -- Store protocol
    def insert(self, table: str, rows: list[Row]) -> list[Row]:
        self.calls.append(("insert", table))
        out = []
        for row in rows:
            self._check(table, row)
            full = self._new_row(table, row)
            key_cols = UNIQUE.get(table)
            key = self._key(table, full, key_cols) if key_cols else None
            if key and None not in key and any(self._key(table, r, key_cols) == key for r in self.tables[table]):
                raise ValueError(f"duplicate key {key_cols} in {table}")
            self.tables[table].append(full)
            out.append(copy.deepcopy(full))
        return out

    def upsert(self, table: str, rows: list[Row], on_conflict: tuple[str, ...] | None = None) -> list[Row]:
        self.calls.append(("upsert", table))
        key_cols = on_conflict or UNIQUE[table]
        out = []
        for row in rows:
            self._check(table, row)
            probe = dict(row)
            if "owner_id" in TABLES[table]:
                probe["owner_id"] = self.owner_id
            existing = next((r for r in self.tables[table]
                             if self._key(table, r, key_cols) == self._key(table, probe, key_cols)), None)
            if existing is None:
                full = self._new_row(table, row)
                self.tables[table].append(full)
                out.append(copy.deepcopy(full))
            else:
                existing.update(copy.deepcopy({k: v for k, v in row.items() if k != "owner_id"}))
                out.append(copy.deepcopy(existing))
        return out

    def select(self, table: str, where: dict[str, Any] | None = None, order: str | None = None, desc: bool = False,
               limit: int | None = None) -> list[Row]:
        self.calls.append(("select", table))
        if table not in TABLES:
            raise KeyError(f"unknown table {table!r}")
        for col in where or {}:
            if col not in TABLES[table]:
                raise KeyError(f"{table}.{col} is not a column in schema.py")
        rows = [r for r in self._scoped(table) if _matches(r, where)]
        if order:
            if order not in TABLES[table]:
                raise KeyError(f"{table}.{order} is not a column in schema.py")
            present = [r for r in rows if r.get(order) is not None]
            missing = [r for r in rows if r.get(order) is None]
            present.sort(key=lambda r: _as_time(r[order]), reverse=desc)
            rows = (missing + present) if desc else (present + missing)   # Postgres: NULLS FIRST only for DESC
        if limit is not None:
            rows = rows[:limit]
        return copy.deepcopy(rows)

    def update(self, table: str, where: dict[str, Any], values: Row) -> list[Row]:
        self.calls.append(("update", table))
        self._check(table, values)
        if self.before_update is not None:
            self.before_update(table, where, values)
        out = []
        for row in self._scoped(table):
            if _matches(row, where):
                row.update(copy.deepcopy(values))
                out.append(copy.deepcopy(row))
        return out

    def delete(self, table: str, where: dict[str, Any]) -> int:
        self.calls.append(("delete", table))
        doomed = [r for r in self._scoped(table) if _matches(r, where)]
        self.tables[table] = [r for r in self.tables[table] if r not in doomed]
        return len(doomed)

    def count(self, table: str, where: dict[str, Any] | None = None) -> int:
        self.calls.append(("count", table))
        return len([r for r in self._scoped(table) if _matches(r, where)])

    def rpc(self, name: str, params: dict[str, Any]) -> list[Row]:
        raise NotImplementedError("FakeStore has no database functions")

    # -- helpers for tests
    def add(self, table: str, **fields: Any) -> Row:
        """Insert one row and return it."""
        return self.insert(table, [fields])[0]

    def get(self, table: str, row_id: int) -> Row:
        """The stored row with this id (KeyError if missing)."""
        for row in self._scoped(table):
            if row.get("id") == row_id:
                return copy.deepcopy(row)
        raise KeyError(f"{table} id {row_id} not found")

    def rows(self, table: str, **where: Any) -> list[Row]:
        """Rows with simple equality filters (None allowed here, meaning IS NULL)."""
        return [copy.deepcopy(r) for r in self._scoped(table)
                if all(r.get(k) == v for k, v in where.items())]
