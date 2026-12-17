"""Daily caps for the research team's modules.

Caps come from `jobpilot.live.caps` (config defaults overridden by the DB `settings.caps`, CONTRACTS §12). Usage is
counted from rows the modules already write, per local day of the owner:
- search queries: `ai_runs` rows with task "search" (one per provider request; cache hits are free);
- email-finder calls (Hunter): `ai_runs` rows with task "email_finder";
- verifications: `verified` / `flagged` events (one per `verify.check_job`);
- people lookups: `people_found` events (one per `people.find`).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Iterable

from .. import live
from ..ai.support import iso, local_day_start, parse_ts

log = logging.getLogger(__name__)

class CapReached(RuntimeError):
    """A daily cap is used up. Try again tomorrow; only the owner can raise caps (settings.caps)."""

    def __init__(self, cap: str, limit: int, used: int):
        self.cap, self.limit, self.used = cap, int(limit), int(used)
        super().__init__(f"daily cap {cap}={self.limit} reached ({self.used} used today); it resets at local "
                         "midnight, and only the owner can raise it (settings.caps)")


def cap(store: Any, settings: Any, name: str) -> int:
    """Effective value of one numeric cap (DB settings.caps wins over config)."""
    value = live.caps(store, settings).get(name, getattr(settings.caps, name, 0))
    return int(value)


def rows_since(store: Any, table: str, since: datetime, where: dict | None = None,
               column: str = "created_at") -> list[dict]:
    """Rows whose `column` is at or after `since`.

    The store filter is a coarse full timestamp one day earlier (Postgres casts it, SQLite and the strict test stores
    compare it correctly whatever the stored format: 'Z' or '+00:00', 'T' or space); the exact cut is made here.
    """
    flt = dict(where or {})
    flt[column] = ("gte", iso(since - timedelta(days=1)))
    out = []
    for row in store.select(table, flt):
        ts = parse_ts(row.get(column))
        if ts is not None and ts >= since:
            out.append(row)
    return out


def runs_today(store: Any, settings: Any, task: str, *, now: Any = None) -> int:
    """`ai_runs` rows of `task` since the owner's local midnight."""
    return len(rows_since(store, "ai_runs", local_day_start(settings, now), where={"task": task}))


def events_today(store: Any, settings: Any, types: Iterable[str], *, now: Any = None) -> int:
    """Events of these types since the owner's local midnight."""
    return len(rows_since(store, "events", local_day_start(settings, now), where={"type": ("in", sorted(set(types)))}))


def require(store: Any, settings: Any, name: str, used: int) -> int:
    """Raise CapReached when `used` has reached cap `name`; otherwise return how many are left today."""
    limit = cap(store, settings, name)
    if used >= limit:
        raise CapReached(name, limit, used)
    return limit - used


__all__ = ["CapReached", "cap", "events_today", "require", "rows_since", "runs_today"]
