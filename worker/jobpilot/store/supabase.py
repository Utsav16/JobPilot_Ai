"""Supabase backend: PostgREST over httpx with the service-role key (worker only; never in the dashboard).

Mapping of the Store API (store/base.py) onto PostgREST:
* every request: `apikey` + `Authorization: Bearer <service key>`; rows are owner-scoped by adding
  `owner_id=eq.<owner>` to every read/update/delete and stamping `owner_id` on every insert/upsert;
* writes ask for `Prefer: return=representation`; upserts add `on_conflict=<natural key>` and
  `Prefer: resolution=merge-duplicates` (only the columns sent are updated, like LocalStore);
* filters: eq. / neq. / gt. / gte. / lt. / lte. / in.(…) / is.null|true|false / not.is.null / ilike.;
* ordering: NULLs last in both directions (same as LocalStore) with `id` as a tie-break so paging is stable;
* selects page through results `page_size` rows at a time (keep it ≤ the project's max-rows, 1000 by default);
* `rpc` POSTs to /rest/v1/rpc/<name> with `p_owner = owner_id` added.
The key never appears in errors or reprs.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import httpx
import numpy as np

from .. import schema
from .base import Row, Where
from .local import split_condition

RETRY_STATUSES = {502, 503, 504}
_BATCH = 500


class StoreError(RuntimeError):
    """PostgREST returned an error (message from the response, never credentials)."""


class SupabaseStore:
    """PostgREST implementation of the `Store` protocol."""

    def __init__(self, settings: Any, *, transport: httpx.BaseTransport | None = None, page_size: int = 1000,
                 timeout: float = 30.0, retries: int = 2, sleep: Callable[[float], None] = time.sleep):
        if not settings.supabase_url or not settings.supabase_service_key:
            raise ValueError("SupabaseStore needs SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
        self.owner_id: str = settings.owner_id
        self.page_size = page_size
        self.retries = retries
        self._sleep = sleep
        key = settings.supabase_service_key
        self._client = httpx.Client(
            base_url=settings.supabase_url.rstrip("/") + "/rest/v1/", transport=transport, timeout=timeout,
            headers={"apikey": key, "Authorization": f"Bearer {key}", "Accept": "application/json",
                     "Content-Type": "application/json", "User-Agent": settings.user_agent})

    def __repr__(self) -> str:
        return f"SupabaseStore({self._client.base_url!s}, owner={self.owner_id!r})"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> SupabaseStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- Store API
    def insert(self, table: str, rows: list[Row]) -> list[Row]:
        return self._write(table, rows, params=[], prefer="return=representation", retry=False)

    def upsert(self, table: str, rows: list[Row], on_conflict: tuple[str, ...] | None = None) -> list[Row]:
        keys = tuple(on_conflict or schema.UNIQUE.get(table, ()))
        if not keys:
            raise ValueError(f"{table} has no natural key in schema.UNIQUE; pass on_conflict")
        for k in keys:
            self._type(table, k)
        return self._write(table, rows, params=[("on_conflict", ",".join(keys))],
                           prefer="resolution=merge-duplicates,return=representation", retry=True)

    def select(self, table: str, where: Where | None = None, order: str | None = None, desc: bool = False,
               limit: int | None = None) -> list[Row]:
        filters = self._filters(table, where or {})
        if filters is None or limit == 0:
            return []
        if limit is not None and limit < 0:
            raise ValueError("limit must be >= 0")
        base = filters + [("select", "*"), ("order", self._order(table, order, desc))]
        out: list[Row] = []
        while True:
            page = self.page_size if limit is None else min(self.page_size, limit - len(out))
            resp = self._request("GET", table, params=base + [("limit", str(page)), ("offset", str(len(out)))])
            rows = resp.json()
            out += [self._decode(table, r) for r in rows]
            if len(rows) < page or (limit is not None and len(out) >= limit):
                return out

    def update(self, table: str, where: Where, values: Row) -> list[Row]:
        if not values:
            raise ValueError("update() needs at least one column to set")
        self._check_owner(values)
        if "id" in values and self._cols(table).get("id") == "id":
            raise ValueError(f"{table}.id is generated and cannot be updated")
        filters = self._filters(table, where)
        if filters is None:
            return []
        body = {c: self._encode(table, c, v) for c, v in values.items() if c != "owner_id"}
        resp = self._request("PATCH", table, params=filters, json_body=body, prefer="return=representation")
        return [self._decode(table, r) for r in resp.json()]

    def delete(self, table: str, where: Where) -> int:
        filters = self._filters(table, where)
        if filters is None:
            return 0
        resp = self._request("DELETE", table, params=filters + [("select", "owner_id")],
                             prefer="return=representation")
        return len(resp.json())

    def count(self, table: str, where: Where | None = None) -> int:
        filters = self._filters(table, where or {})
        if filters is None:
            return 0
        resp = self._request("GET", table, params=filters + [("select", "owner_id"), ("limit", "1")],
                             prefer="count=exact")
        content_range = resp.headers.get("content-range", "")
        try:
            return int(content_range.rsplit("/", 1)[1])
        except (IndexError, ValueError):
            raise StoreError(f"count {table}: missing total in Content-Range {content_range!r}") from None

    def rpc(self, name: str, params: dict[str, Any]) -> list[Row]:
        body = {k: _plain(v) for k, v in params.items()}
        body["p_owner"] = self.owner_id
        resp = self._request("POST", f"rpc/{name}", json_body=body)
        data = resp.json()
        return data if isinstance(data, list) else [data]

    # -- encoding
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

    def _check_owner(self, row: Row) -> None:
        if "owner_id" in row and row["owner_id"] != self.owner_id:
            raise ValueError("rows are owner-scoped: owner_id is set by the store and must not differ")

    def _encode(self, table: str, col: str, value: Any) -> Any:
        self._type(table, col)
        return _plain(value)

    def _row_body(self, table: str, row: Row) -> Row:
        self._check_owner(row)
        if "id" in row and self._cols(table).get("id") == "id":
            raise ValueError(f"{table}.id is generated by the database; use update() to change existing rows")
        body = {c: self._encode(table, c, v) for c, v in row.items() if c != "owner_id"}
        body["owner_id"] = self.owner_id
        return body

    def _decode(self, table: str, row: Row) -> Row:
        cols = self._cols(table)
        out = dict(row)
        for col, typ in cols.items():
            value = out.get(col)
            if typ == "vector" and isinstance(value, str):     # pgvector comes back as text "[0.1,0.2,…]"
                out[col] = json.loads(value)
        return out

    def _write(self, table: str, rows: list[Row], *, params: list[tuple[str, str]], prefer: str,
               retry: bool) -> list[Row]:
        """POST rows grouped by key set (PostgREST bulk bodies need identical keys), returned in input order."""
        bodies = [self._row_body(table, r) for r in rows]
        groups: dict[tuple[str, ...], list[int]] = {}
        for i, b in enumerate(bodies):
            groups.setdefault(tuple(sorted(b)), []).append(i)
        out: list[Row | None] = [None] * len(bodies)
        for idx in groups.values():
            for start in range(0, len(idx), _BATCH):
                part = idx[start:start + _BATCH]
                resp = self._request("POST", table, params=params, json_body=[bodies[i] for i in part],
                                     prefer=prefer, retry=retry)
                for i, got in zip(part, resp.json()):
                    out[i] = self._decode(table, got)
        return [r for r in out if r is not None]

    # -- filters
    def _filters(self, table: str, where: Where) -> list[tuple[str, str]] | None:
        params = [("owner_id", f"eq.{self.owner_id}")]
        for col, cond in where.items():
            self._type(table, col)
            expr = _filter_expr(col, cond)
            if expr is None:
                return None
            params.append((col, expr))
        return params

    def _order(self, table: str, order: str | None, desc: bool) -> str:
        cols = self._cols(table)
        if order:
            self._type(table, order)
            expr = f"{order}.{'desc' if desc else 'asc'}.nullslast"
            return expr + (",id.asc" if "id" in cols and order != "id" else "")
        if "id" in cols:
            return "id.asc"
        return ",".join(f"{c}.asc" for c in schema.UNIQUE.get(table, ()) if c != "owner_id") or "owner_id.asc"

    # -- HTTP
    def _request(self, method: str, path: str, *, params: list[tuple[str, str]] | None = None,
                 json_body: Any = None, prefer: str | None = None, retry: bool = True) -> httpx.Response:
        headers = {"Prefer": prefer} if prefer else {}
        attempts = (self.retries + 1) if retry else 1
        for attempt in range(attempts):
            try:
                resp = self._client.request(method, path, params=params, headers=headers,
                                            content=None if json_body is None else json.dumps(json_body))
            except httpx.TransportError as exc:
                if attempt + 1 < attempts:
                    self._sleep(0.5 * 2 ** attempt)
                    continue
                raise StoreError(f"{method} {path}: {type(exc).__name__}") from exc
            if resp.status_code in RETRY_STATUSES and attempt + 1 < attempts:
                self._sleep(0.5 * 2 ** attempt)
                continue
            if resp.status_code >= 400:
                raise StoreError(_describe(method, path, resp))
            return resp
        raise StoreError(f"{method} {path}: no response")   # unreachable: the loop returns or raises


def _plain(value: Any) -> Any:
    """JSON-ready value: datetimes -> ISO strings, numpy -> lists/floats (json.dumps handles the rest)."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def _quoted(value: Any) -> str:
    """Item inside in.(…): strings are double-quoted so commas, dots and parentheses survive."""
    if value is None:
        return "null"
    if isinstance(value, (bool, int, float)):
        return _literal(value)
    s = _literal(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _filter_expr(col: str, cond: Any) -> str | None:
    """Store `where` condition -> PostgREST operator expression; None when nothing can match."""
    op, val = split_condition(cond)
    if op == "eq":
        if val is None:
            return "is.null"
        if isinstance(val, (list, tuple, set)):
            raise ValueError(f"{col}: use ('in', [...]) to match several values")
        return f"eq.{_literal(val)}"
    if op in ("neq", "gt", "gte", "lt", "lte"):
        if val is None:
            raise ValueError(f"{op} needs a value; use ('is', None) or ('not_null', True) for NULL checks")
        return f"{op}.{_literal(val)}"
    if op == "in":
        vals = list(val)
        return f"in.({','.join(_quoted(v) for v in vals)})" if vals else None
    if op == "is":
        if val is None:
            return "is.null"
        if isinstance(val, bool):
            return f"is.{_literal(val)}"
        raise ValueError("('is', x) accepts None, True or False")
    if op == "not_null":
        return "not.is.null" if val else "is.null"
    return f"ilike.{str(val).replace('%', '*')}"


def _describe(method: str, path: str, resp: httpx.Response) -> str:
    """Readable error from a PostgREST error body ({"message","code","details","hint"})."""
    try:
        body = resp.json()
    except ValueError:
        body = {"message": resp.text[:300]}
    if not isinstance(body, dict):
        body = {"message": str(body)[:300]}
    bits = [str(body.get(k)) for k in ("code", "message", "details", "hint") if body.get(k)]
    return f"{method} {path}: HTTP {resp.status_code}: " + " | ".join(bits)
