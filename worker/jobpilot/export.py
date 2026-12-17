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


def _repo_relative(value: Any, prefixes: tuple[str, ...]) -> Any:
    """Local file paths under the repository become repo-relative ('data/demo/resumes/x.html'), so an exported file or
    a screenshot of the dashboard never shows the machine's user name or folders. Works through JSON values."""
    if isinstance(value, str):
        for prefix in prefixes:
            if value[:len(prefix)].lower() == prefix.lower():
                return value[len(prefix):].lstrip("\\/").replace("\\", "/")
        return value
    if isinstance(value, list):
        return [_repo_relative(v, prefixes) for v in value]
    if isinstance(value, dict):
        return {k: _repo_relative(v, prefixes) for k, v in value.items()}
    return value


def _prefixes() -> tuple[str, ...]:
    from .config import REPO_ROOT

    root = Path(REPO_ROOT).resolve()
    return tuple(dict.fromkeys([str(root), root.as_posix()]))


def snapshot(store: Store) -> dict[str, Any]:
    """Every table's rows for the store's owner (local paths under the repository made repo-relative)."""
    tables: dict[str, list[dict[str, Any]]] = {}
    prefixes = _prefixes()
    for table, cols in schema.TABLES.items():
        rows = [_repo_relative(r, prefixes) for r in store.select(table)]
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
