"""Which boards and feeds to read: `config/sources.yaml` seeds the `sources` table, the table decides.

Why both: the YAML is the reviewed, version-controlled list; the table lets the dashboard or MCP show status
(`last_run_at`, `last_status`) and switch a source off (`enabled = false`) without editing files. Feeds
(HN, RemoteOK, Remotive) are switched on/off in the YAML `feeds:` block, so a feed runs only if both agree.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ..store.base import Store
from .models import ATS_KINDS, COLLECTED_KINDS, SourceSpec

FEED_NAMES = {"hn_whos_hiring": "hn", "remoteok": "remoteok", "remotive": "remotive"}


def load_sources_file(path: Path) -> tuple[list[SourceSpec], dict[str, bool]]:
    """(ATS boards, {feed kind: enabled}) from sources.yaml; a missing file means no sources."""
    if not path.exists():
        return [], {}
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    boards = []
    for item in data.get("sources") or []:
        kind, token = str(item.get("kind") or ""), str(item.get("token") or "")
        if kind not in ATS_KINDS or not token:
            raise ValueError(f"{path}: bad source entry {item!r} (kind must be one of {ATS_KINDS}, token required)")
        boards.append(SourceSpec(kind, token, item.get("company")))
    feeds = {}
    for name, cfg in (data.get("feeds") or {}).items():
        if name in FEED_NAMES:
            feeds[FEED_NAMES[name]] = bool((cfg or {}).get("enabled", True))
    return boards, feeds


def sync_sources(store: Store, path: Path) -> list[SourceSpec]:
    """Upsert the YAML sources into the table and return the enabled ones (YAML order, then table-only rows)."""
    boards, feeds = load_sources_file(path)
    rows = [{"kind": s.kind, "token": s.token, "company_name": s.company_name} for s in boards]
    rows += [{"kind": kind, "token": ""} for kind in feeds]
    if rows:
        store.upsert("sources", rows)
    table = {(r["kind"], r["token"] or ""): r for r in store.select("sources")}
    ordered = [(s.kind, s.token) for s in boards] + [(k, "") for k in feeds]
    ordered += [k for k in table if k not in set(ordered)]
    specs = []
    for kind, token in ordered:
        row = table.get((kind, token))
        if row is None or kind not in COLLECTED_KINDS or row.get("enabled") is False:
            continue
        if kind in feeds and not feeds[kind]:
            continue
        specs.append(SourceSpec(kind, token, row.get("company_name")))
    return specs


def mark_source(store: Store, spec: SourceSpec, when: str, status: str) -> None:
    """Record the outcome of the last run on the source row (shown by the dashboard / doctor)."""
    store.update("sources", {"kind": spec.kind, "token": spec.token}, {"last_run_at": when, "last_status": status[:300]})
