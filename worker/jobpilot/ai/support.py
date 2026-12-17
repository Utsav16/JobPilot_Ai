"""Small shared helpers for the AI layer: time, local days, robust timestamp parsing and event logging.

Why this module exists:
- Caps (LLM cost, research/ideas/drafts per day) are per *local* day of the owner, so we need the owner's timezone.
  On Windows `zoneinfo` has no system tz database unless the `tzdata` package is installed, so we fall back to fixed
  offsets for common zones instead of crashing.
- Different backends write timestamps slightly differently ("Z" vs "+00:00", space vs "T"). We never compare
  timestamps as strings in Python; we parse them. Store filters use a coarse date-only bound that compares correctly
  in both SQLite (text) and Postgres (timestamptz) and we filter precisely in Python.
- `jobpilot.events.log` belongs to core and may not exist yet while teams work in parallel; `log_event` uses it when
  present and otherwise writes the same row shape directly.
"""
from __future__ import annotations

import importlib
import json
import logging
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterable, Iterator, Sequence, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")

# Minutes east of UTC, used only when zoneinfo cannot load the zone (Windows without tzdata).
_FIXED_OFFSETS = {"Asia/Kolkata": 330, "Asia/Calcutta": 330, "UTC": 0, "Etc/UTC": 0, "GMT": 0, "Europe/London": 0,
                  "Asia/Singapore": 480, "Asia/Dubai": 240, "America/New_York": -300, "America/Los_Angeles": -480}


def utcnow() -> datetime:
    """Current time, timezone-aware UTC."""
    return datetime.now(timezone.utc)


def parse_ts(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp (or datetime/date) into an aware UTC datetime; None if missing/unparseable."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip().replace(" ", "T", 1)
        if text.endswith("Z") or text.endswith("z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            try:
                dt = datetime.fromisoformat(text[:19])
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def as_now(now: Any = None) -> datetime:
    """Normalise an optional `now` argument (datetime, ISO string or None) to aware UTC."""
    return parse_ts(now) or utcnow()


def iso(dt: datetime | None = None) -> str:
    """ISO-8601 UTC string with seconds precision (the format we write everywhere)."""
    return (dt or utcnow()).astimezone(timezone.utc).isoformat(timespec="seconds")


def local_tz(settings: Any) -> tzinfo:
    """The owner's timezone; fixed-offset fallback when the tz database is unavailable."""
    name = getattr(settings, "timezone", None) or "UTC"
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # ZoneInfoNotFoundError, missing tzdata on Windows, bad name
        minutes = _FIXED_OFFSETS.get(name)
        if minutes is None:
            log.warning("timezone %r unavailable (install tzdata); using UTC for daily caps", name)
            minutes = 0
        return timezone(timedelta(minutes=minutes), name)


def local_day_start(settings: Any, now: Any = None) -> datetime:
    """UTC instant of the owner's local midnight for the day containing `now`."""
    tz = local_tz(settings)
    local = as_now(now).astimezone(tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc)


def coarse_bound(since: datetime) -> str:
    """A date-only lower bound one day before `since`.

    String comparison of '2026-12-15' against any timestamp format starting with a date works in SQLite, and Postgres
    casts it to a timestamp; the precise filter then happens in Python with `parse_ts`.
    """
    return (since - timedelta(days=1)).date().isoformat()


def select_since(store: Any, table: str, column: str, since: datetime, where: dict | None = None,
                 until: datetime | None = None) -> list[dict]:
    """Rows of `table` whose `column` timestamp is >= since (and < until), robust to timestamp formats."""
    flt = dict(where or {})
    flt[column] = ("gte", coarse_bound(since))
    out = []
    for row in store.select(table, flt):
        ts = parse_ts(row.get(column))
        if ts is None or ts < since or (until is not None and ts >= until):
            continue
        out.append(row)
    return out


def chunked(seq: Sequence[T] | Iterable[T], n: int) -> Iterator[list[T]]:
    """Yield lists of at most n items (used for `in` filters and batched API calls)."""
    buf: list[T] = []
    for item in seq:
        buf.append(item)
        if len(buf) >= n:
            yield buf
            buf = []
    if buf:
        yield buf


def jsonable(value: Any) -> Any:
    """Make a payload JSON-safe (events/meta are JSON columns); unknown objects become strings."""
    try:
        json.dumps(value)
        return value
    except TypeError:
        if isinstance(value, dict):
            return {str(k): jsonable(v) for k, v in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [jsonable(v) for v in value]
        if isinstance(value, datetime):
            return iso(value)
        return str(value)


_core_events: Any = None
_core_checked = False


def log_event(store: Any, type: str, *, company_id: int | None = None, job_id: int | None = None,
              **payload: Any) -> None:
    """Log a pipeline event via core's `jobpilot.events.log`, or write the same row if core's module is absent.

    Payloads must never contain secrets or full email bodies (they are shown in the dashboard timeline).
    """
    global _core_events, _core_checked
    if not _core_checked:
        try:
            _core_events = importlib.import_module("jobpilot.events")
        except ModuleNotFoundError as exc:
            if exc.name != "jobpilot.events":
                raise
            _core_events = None
        _core_checked = True
    payload = jsonable(payload)
    if _core_events is not None and hasattr(_core_events, "log"):
        _core_events.log(store, type, company_id=company_id, job_id=job_id, **payload)
        return
    store.insert("events", [{"type": type, "company_id": company_id, "job_id": job_id, "payload": payload}])


def first(rows: Sequence[dict] | None) -> dict | None:
    """First row or None (store selects return lists)."""
    return rows[0] if rows else None
