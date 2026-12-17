"""Shared helpers for the runtime (`jobpilot.agent` and `jobpilot.notify`): time, events, lazy entrypoints.

- Timestamps are written as ISO-8601 UTC strings (seconds precision) and parsed before any comparison, because the
  backends format them slightly differently.
- Caps are counted per *local* day of the owner (`settings.timezone`). On Windows without the tz database
  `zoneinfo` cannot load the zone, so common zones fall back to fixed offsets instead of crashing.
- `log_event` accepts the shared vocabulary of CONTRACTS §3 and §19. Core's `jobpilot.events.log` knows only the
  v1 types (§3); v2 types (§19) are written with the same row shape and the same secret redaction until core adds
  them to `events.EVENT_TYPES` (a typo still fails loudly).
- `entrypoint(module, attr)` imports other teams' functions lazily. A missing module or attribute raises
  `MissingModule`; the runner turns that into a *blocked* task ("module jobpilot.X not available yet"), which it
  re-queues by itself once the module is installed.
"""
from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from .. import events
from ..collect.text import one_line
from ..daily import optional

log = logging.getLogger("jobpilot.agent")

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# CONTRACTS §19 (adds to §3).
V2_EVENT_TYPES: frozenset[str] = frozenset({
    "stage_changed", "verified", "flagged", "qualified", "people_found", "prepared", "approval_requested",
    "package_approved", "package_skipped", "applied", "application_failed", "needs_human", "task_failed",
    "notified", "owner_answered", "inbox_classified", "job_alert", "lesson_added", "lesson_promoted",
    "lesson_retired", "playbook_proposed", "playbook_promoted", "playbook_rejected", "eval_run", "agent_started",
    "agent_stopped", "kill_switch", "searched",
})
EVENT_TYPES: frozenset[str] = frozenset(events.EVENT_TYPES) | V2_EVENT_TYPES

# Minutes east of UTC, used only when zoneinfo cannot load the zone (Windows without tzdata).
_FIXED_OFFSETS = {"Asia/Kolkata": 330, "Asia/Calcutta": 330, "UTC": 0, "Etc/UTC": 0, "GMT": 0,
                  "Asia/Singapore": 480, "Asia/Dubai": 240}


# --------------------------------------------------------------------------------------------- time
def utcnow() -> datetime:
    """Current time, timezone-aware UTC."""
    return datetime.now(UTC)


def parse_ts(value: Any) -> datetime | None:
    """ISO-8601 string / datetime / date -> aware UTC datetime; None when missing or unparseable."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip().replace(" ", "T", 1)
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def as_now(now: Any = None) -> datetime:
    """Normalise an optional `now` (datetime, ISO string or None) to aware UTC."""
    if now is None:
        return utcnow()
    parsed = parse_ts(now)
    if parsed is None:
        raise ValueError(f"now must be a datetime or an ISO-8601 string, got {now!r}")
    return parsed


def iso(dt: datetime) -> str:
    """ISO-8601 UTC string with seconds precision (what the runtime writes everywhere)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat()


def local_tz(settings: Any) -> tzinfo:
    """The owner's timezone (`settings.timezone`); a fixed offset when the tz database is unavailable."""
    return zone(getattr(settings, "timezone", None) or "UTC")


def zone(name: str) -> tzinfo:
    """tzinfo for an IANA name; fixed offset for common zones without tzdata; UTC (logged) for unknown names."""
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    except ImportError:  # pragma: no cover - zoneinfo is in the standard library since 3.9
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        minutes = _FIXED_OFFSETS.get(name)
        if minutes is None:
            log.warning("timezone %r unavailable; using UTC (pip install tzdata)", name)
            return UTC
        return timezone(timedelta(minutes=minutes), name)


def local_day_start(settings: Any, now: datetime) -> datetime:
    """UTC instant of the owner's local midnight that began the day containing `now`."""
    local = now.astimezone(local_tz(settings))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def next_local_midnight(settings: Any, now: datetime) -> datetime:
    """UTC instant of the owner's next local midnight (when daily caps reset)."""
    tz = local_tz(settings)
    local = now.astimezone(tz)
    tomorrow = (local + timedelta(days=1)).date()
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=tz).astimezone(UTC)


# --------------------------------------------------------------------------------------------- text, json, events
def short(text: Any, limit: int = 200) -> str:
    """One line, at most `limit` characters."""
    return one_line(str(text) if text is not None else "", limit)


def clean_error(error: Any, limit: int = 300) -> str:
    """An error message safe to store: credentials redacted, one line, length-capped."""
    return short(events.redact(str(error)), limit)


def json_safe(value: Any) -> Any:
    """Round-trip through JSON so datetimes, sets and Paths become plain values (JSON columns)."""
    def default(obj: Any) -> Any:
        if isinstance(obj, (set, frozenset)):
            return sorted(obj, key=str)
        if isinstance(obj, datetime):
            return iso(obj)
        return str(obj)
    return json.loads(json.dumps(value, default=default))


def compact(value: Any, *, max_items: int = 20, max_chars: int = 300, depth: int = 0) -> Any:
    """A small JSON-safe copy for task results: long lists cut, long strings shortened, nesting bounded."""
    value = json_safe(value) if depth == 0 else value
    if isinstance(value, dict):
        if depth > 3:
            return "…"
        return {str(k): compact(v, max_items=max_items, max_chars=max_chars, depth=depth + 1)
                for k, v in list(value.items())[:50]}
    if isinstance(value, list):
        if depth > 3:
            return f"[{len(value)} items]"
        return [compact(v, max_items=max_items, max_chars=max_chars, depth=depth + 1) for v in value[:max_items]]
    if isinstance(value, str) and len(value) > max_chars:
        return value[: max_chars - 1] + "…"
    return value


def log_event(store: Any, type: str, *, company_id: int | None = None, job_id: int | None = None,
              **payload: Any) -> None:
    """Append one event from the §3 + §19 vocabulary (ValueError for anything else). Payloads are redacted.

    Payloads never carry email bodies or secrets: callers pass ids, counts, stages and short reasons only.
    """
    if type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {type!r}; allowed: {', '.join(sorted(EVENT_TYPES))}")
    if type in events.EVENT_TYPES:
        events.log(store, type, company_id=company_id, job_id=job_id, **payload)
        return
    store.insert("events", [{"type": type, "company_id": company_id, "job_id": job_id,
                             "payload": events.redact(json_safe(payload))}])


def first(rows: list[dict] | None) -> dict | None:
    return rows[0] if rows else None


def get_row(store: Any, table: str, row_id: Any) -> dict | None:
    """The row with this id, or None (also None for a missing id)."""
    if row_id is None:
        return None
    return first(store.select(table, {"id": int(row_id)}, limit=1))


def settings_row(store: Any) -> dict[str, Any]:
    """The owner's settings row ({} before the first write)."""
    return first(store.select("settings", limit=1)) or {}


# --------------------------------------------------------------------------------------------- other teams' code
class MissingModule(RuntimeError):
    """An entrypoint of another team is not installed yet (the task is blocked, not failed)."""

    def __init__(self, module: str, attr: str | None = None, *, detail: str | None = None) -> None:
        self.module = module
        self.attr = attr
        name = f"jobpilot.{module}"
        text = f"module {name} not available yet"
        if attr:
            text += f" (needs {name}.{attr})"
        if detail:
            text += f": {detail}"
        super().__init__(text)


MISSING_PREFIX = "module jobpilot."
MISSING_MARK = "not available yet"


def entrypoint(module: str, attr: str, overrides: Mapping[str, Callable[..., Any] | None] | None = None
               ) -> Callable[..., Any]:
    """`jobpilot.<module>.<attr>` (or an injected override "module.attr"; an override of None = not installed);
    MissingModule when absent.

    A module that exists but fails to import raises its ImportError: that is a bug to see, not a missing module.
    """
    key = f"{module}.{attr}"
    if overrides and key in overrides:
        if overrides[key] is None:
            raise MissingModule(module, attr)
        return overrides[key]  # type: ignore[return-value]
    fn = optional(module, attr)
    if fn is None:
        raise MissingModule(module, attr)
    return fn


def available(module: str, attr: str, overrides: Mapping[str, Callable[..., Any] | None] | None = None) -> bool:
    """True when `entrypoint(module, attr)` would succeed (import errors count as unavailable here)."""
    if overrides and f"{module}.{attr}" in overrides:
        return overrides[f"{module}.{attr}"] is not None
    try:
        return optional(module, attr) is not None
    except ImportError as exc:
        log.warning("jobpilot.%s cannot be imported: %s", module, exc)
        return False


LIMIT_ERRORS: tuple[str, ...] = ("BudgetExceeded", "CapReached")   # ai.BudgetExceeded, search.limits.CapReached


def limit_error(exc: BaseException) -> str | None:
    """'BudgetExceeded' / 'CapReached' when `exc` is a hard daily limit (matched by class name, including
    subclasses, so the runtime does not import other teams' modules), else None."""
    for cls in type(exc).__mro__:
        if cls.__name__ in LIMIT_ERRORS:
            return cls.__name__
    return None


def call_supported(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call `fn`, dropping keyword arguments its signature does not accept (other teams' signatures may lag)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def id_of(result: Any, *keys: str) -> int | None:
    """The row id in another module's return value: an int, a row dict ('id'), or a dict with one of `keys`."""
    if isinstance(result, bool):
        return None
    if isinstance(result, int):
        return result
    if isinstance(result, dict):
        for key in (*keys, "id"):
            value = result.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        for nested in ("row", "version", "application"):
            if isinstance(result.get(nested), dict) and isinstance(result[nested].get("id"), int):
                return int(result[nested]["id"])
    return None


__all__ = [
    "EPOCH", "EVENT_TYPES", "LIMIT_ERRORS", "MISSING_MARK", "MISSING_PREFIX", "MissingModule", "UTC",
    "V2_EVENT_TYPES", "as_now", "available", "call_supported", "clean_error", "compact", "entrypoint", "first",
    "get_row", "id_of", "iso", "json_safe", "limit_error", "local_day_start", "local_tz", "log_event",
    "next_local_midnight", "parse_ts", "settings_row", "short", "utcnow", "zone",
]
