"""The storage contract every backend implements (LocalStore = SQLite, SupabaseStore = PostgREST).

Design: a small generic table API instead of one method per query, so the pipeline code never depends on the
backend. Every call is scoped to `owner_id` automatically: inserts/upserts stamp it, selects/updates/deletes
filter by it. Callers never pass owner_id themselves.

`where` filters (all ANDed):
    {"status": "draft"}                     equality
    {"status": ("in", ["draft", "approved"])}
    {"score": ("gte", 60)}  ("gt" | "lte" | "lt" | "neq")
    {"decided": ("is", None)}               IS NULL      ("not_null", True) → IS NOT NULL
    {"title": ("ilike", "%engineer%")}      case-insensitive LIKE
JSON columns are passed and returned as Python objects (dict/list). Timestamps are ISO-8601 strings (UTC).
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

Row = dict[str, Any]
Where = dict[str, Any]


@runtime_checkable
class Store(Protocol):
    owner_id: str

    def insert(self, table: str, rows: list[Row]) -> list[Row]:
        """Insert rows; returns them with generated ids/defaults."""

    def upsert(self, table: str, rows: list[Row], on_conflict: tuple[str, ...] | None = None) -> list[Row]:
        """Insert or update on the table's natural key (schema.UNIQUE[table] unless given). Returns the stored rows."""

    def select(self, table: str, where: Where | None = None, order: str | None = None, desc: bool = False,
               limit: int | None = None) -> list[Row]:
        """Return matching rows (all columns)."""

    def update(self, table: str, where: Where, values: Row) -> list[Row]:
        """Update matching rows; returns the updated rows."""

    def delete(self, table: str, where: Where) -> int:
        """Delete matching rows; returns how many."""

    def count(self, table: str, where: Where | None = None) -> int:
        """Count matching rows."""

    def rpc(self, name: str, params: dict[str, Any]) -> list[Row]:
        """Call a database function (only 'match_chunks' is defined; LocalStore implements it in Python)."""
