"""24-hour file cache for search results under `settings.data_dir/cache/search/` (git-ignored with data/).

Why: the same query is often asked by verification, research and people finding for one company within a day, and
search APIs bill per query. A cache hit makes no request, writes no `ai_runs` row and does not count against
`caps.search_queries_per_day`. Files hold only the query and the normalised results, never API keys.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TTL_SECONDS = 24 * 3600
_time = time.time            # patched in tests


def cache_key(provider: str, kind: str, query: str, count: int, freshness: str | None) -> str:
    """sha256 of provider + query (+ kind, count and freshness, so a wider request is not served a narrower one)."""
    material = "\x1f".join([provider, query, kind, str(count), freshness or ""])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class SearchCache:
    """One JSON file per (provider, query, kind, count, freshness)."""

    def __init__(self, root: Path, *, ttl_seconds: float = TTL_SECONDS):
        self.root = Path(root)
        self.ttl = float(ttl_seconds)

    def path(self, provider: str, kind: str, query: str, count: int, freshness: str | None) -> Path:
        return self.root / f"{cache_key(provider, kind, query, count, freshness)}.json"

    def get(self, provider: str, kind: str, query: str, count: int, freshness: str | None) -> list[dict] | None:
        """Cached results younger than the TTL, else None (missing, expired or unreadable files are misses)."""
        p = self.path(provider, kind, query, count, freshness)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.info("search cache: ignoring unreadable %s (%s)", p.name, type(exc).__name__)
            return None
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            return None
        age = _time() - float(data.get("fetched_ts") or 0)
        if age < 0 or age > self.ttl:
            return None
        return copy.deepcopy(data["results"])

    def put(self, provider: str, kind: str, query: str, count: int, freshness: str | None,
            results: list[dict[str, Any]]) -> None:
        """Store results atomically; a failing disk only costs the cache, never the search."""
        p = self.path(provider, kind, query, count, freshness)
        body = {"provider": provider, "kind": kind, "query": query, "count": count, "freshness": freshness,
                "fetched_ts": _time(), "results": results}
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except OSError as exc:
            log.warning("search cache: could not write %s (%s)", p.name, type(exc).__name__)


__all__ = ["SearchCache", "TTL_SECONDS", "cache_key"]
