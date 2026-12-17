"""Export the store as the dashboard's demo.json (CONTRACTS §7):
`{"generated_at", "owner_id", "tables": {table: [rows…]}}` (+ `"note"` for a synthetic demo world).

Embeddings are dropped (set to null): 768 floats per chunk would make the file tens of megabytes and the dashboard
never uses them. The file is written atomically so a dev server never serves half a file.

`generated_at` is when the snapshot is "as of": now, or, for a store that keeps its own clock (the demo database,
whose world runs on simulated time), that clock, so the dashboard's frozen demo clock lines up with the data. A
store that describes itself (`export_note`, the demo) adds a `note`, which tells the dashboard the data is synthetic.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from . import schema
from .collect.normalize import iso, utcnow
from .store.base import Store

DROPPED_COLUMNS = {("chunks", "embedding")}


def as_of(store: Store) -> datetime:
    """The store's own clock when it has one (see module docstring), else now."""
    clock = getattr(store, "clock", None)
    when = clock() if callable(clock) else None
    return when if isinstance(when, datetime) else utcnow()


def snapshot(store: Store) -> dict[str, Any]:
    """Every table's rows for the store's owner."""
    tables: dict[str, list[dict[str, Any]]] = {}
    for table, cols in schema.TABLES.items():
        rows = store.select(table)
        drop = [c for c in cols if (table, c) in DROPPED_COLUMNS]
        tables[table] = [{**r, **{c: None for c in drop}} for r in rows] if drop else rows
    doc: dict[str, Any] = {"generated_at": iso(as_of(store)), "owner_id": store.owner_id, "tables": tables}
    note = getattr(store, "export_note", None)
    if isinstance(note, str) and note:
        doc["note"] = note
    return doc


def dump(store: Store, out_path: str | Path) -> dict[str, Any]:
    """Write demo.json to `out_path`; returns {"path", "bytes", "tables": {table: row count}}."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = snapshot(store)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, out)
    return {"path": str(out), "bytes": out.stat().st_size,
            "tables": {t: len(rows) for t, rows in doc["tables"].items()}}
