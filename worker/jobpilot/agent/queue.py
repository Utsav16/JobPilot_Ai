"""The task queue (CONTRACTS §13): a `tasks` table worked by one or more runners.

Life of a task: `queued` → (claim) `running` → `done` | `failed` | `blocked`; a failed attempt goes back to `queued`
with exponential backoff (2^attempts minutes) until `max_attempts`, then stays `failed`. `defer` puts a claimed
task back without using up an attempt (quiet hours, a daily cap, a switch that is off). The owner's dashboard may
insert tasks too (`payload.by = "owner"`).

Claiming is an optimistic update: select ready tasks (queued, `run_after` ≤ now; highest priority first, then the
oldest `run_after`), then `update … where id = X and status = 'queued'`; if another runner won the race the update
returns nothing and the next candidate is tried. A running task whose lease (`locked_at`) is older than
`lease_minutes` belonged to a runner that died: it is queued again, or failed when its attempts are used up.

Safety does not live here: `send` only sends `approved` outreach and `apply` only submits `approved` applications.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ..schema import ENUMS
from .common import EPOCH, as_now, clean_error, compact, first, iso, json_safe, parse_ts, utcnow

TASK_TYPES: tuple[str, ...] = ENUMS[("tasks", "type")]
OPEN_STATUSES: tuple[str, ...] = ("queued", "running")
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_PRIORITY = 50
CANDIDATES = 200            # ready tasks considered per claim (ordered by priority in the store, then refined)


def _check_type(type: str) -> None:
    if type not in TASK_TYPES:
        raise ValueError(f"unknown task type {type!r}; allowed: {', '.join(TASK_TYPES)}")


def _opp_filter(opportunity_id: int | None) -> Any:
    return ("is", None) if opportunity_id is None else int(opportunity_id)


def get(store: Any, task_id: int) -> dict[str, Any]:
    """The task row (LookupError if it does not exist)."""
    row = first(store.select("tasks", {"id": int(task_id)}, limit=1))
    if row is None:
        raise LookupError(f"task {task_id} not found")
    return row


def open_task(store: Any, type: str, *, opportunity_id: int | None = None,
              statuses: tuple[str, ...] = OPEN_STATUSES) -> dict[str, Any] | None:
    """An existing task of this type for this opportunity (None = no opportunity) in one of `statuses`."""
    _check_type(type)
    return first(store.select("tasks", {"type": type, "opportunity_id": _opp_filter(opportunity_id),
                                        "status": ("in", list(statuses))}, order="id", limit=1))


def enqueue(store: Any, type: str, *, opportunity_id: int | None = None, payload: dict | None = None,
            priority: int = DEFAULT_PRIORITY, run_after: datetime | str | None = None,
            dedupe: bool = True) -> dict[str, Any] | None:
    """Queue a task; returns the row, or None when `dedupe` found a queued/running task of the same type and
    opportunity. `run_after` defaults to now (the store's clock)."""
    _check_type(type)
    if dedupe and open_task(store, type, opportunity_id=opportunity_id) is not None:
        return None
    when = as_now(run_after) if run_after is not None else utcnow()
    row: dict[str, Any] = {"type": type, "payload": json_safe(payload or {}), "status": "queued",
                           "priority": int(round(float(priority))), "run_after": iso(when), "attempts": 0,
                           "max_attempts": DEFAULT_MAX_ATTEMPTS}
    if opportunity_id is not None:
        row["opportunity_id"] = int(opportunity_id)
    return store.insert("tasks", [row])[0]


def expire_leases(store: Any, *, now: datetime | str | None = None, lease_minutes: int = 20) -> int:
    """Re-queue (or fail, when attempts are used up) running tasks whose lease expired; returns how many."""
    now = as_now(now)
    cutoff = now - timedelta(minutes=max(int(lease_minutes), 1))
    n = 0
    for task in store.select("tasks", {"status": "running"}):
        locked = parse_ts(task.get("locked_at"))
        if locked is not None and locked > cutoff:
            continue
        where: dict[str, Any] = {"id": task["id"], "status": "running"}
        where["locked_at"] = task["locked_at"] if task.get("locked_at") is not None else ("is", None)
        runner = task.get("locked_by") or "unknown runner"
        attempts = int(task.get("attempts") or 0)
        if attempts >= int(task.get("max_attempts") or DEFAULT_MAX_ATTEMPTS):
            values = {"status": "failed", "error": clean_error(f"lease expired after {attempts} attempt(s) "
                                                                f"({runner} stopped mid-task)")}
        else:
            values = {"status": "queued", "run_after": iso(now), "locked_by": None, "locked_at": None,
                      "error": clean_error(f"lease expired ({runner} stopped mid-task); queued again")}
        if store.update("tasks", where, values):
            n += 1
    return n


def _order_key(task: dict[str, Any]) -> tuple[float, datetime, int]:
    return (-float(task.get("priority") or 0), parse_ts(task.get("run_after")) or EPOCH, int(task["id"]))


def claim(store: Any, *, runner: str, types: list[str] | tuple[str, ...] | None = None,
          now: datetime | str | None = None, lease_minutes: int = 20) -> dict[str, Any] | None:
    """Lock the next ready task for `runner` (status running, locked_by/locked_at, attempts + 1); None if none."""
    now = as_now(now)
    expire_leases(store, now=now, lease_minutes=lease_minutes)
    where: dict[str, Any] = {"status": "queued", "run_after": ("lte", iso(now))}
    if types is not None:
        wanted = [t for t in types if t in TASK_TYPES]
        if not wanted:
            return None
        where["type"] = ("in", wanted)
    candidates = store.select("tasks", where, order="priority", desc=True, limit=CANDIDATES)
    for task in sorted(candidates, key=_order_key):
        ready = parse_ts(task.get("run_after"))
        if ready is not None and ready > now:
            continue
        rows = store.update("tasks", {"id": task["id"], "status": "queued"},
                            {"status": "running", "locked_by": runner, "locked_at": iso(now),
                             "attempts": int(task.get("attempts") or 0) + 1})
        if rows:
            return rows[0]
    return None


def complete(store: Any, task_id: int, result: dict) -> None:
    """Mark a task done with a small JSON result (a cancelled/failed/blocked task is left as it is)."""
    store.update("tasks", {"id": int(task_id), "status": ("in", ["running", "queued"])},
                 {"status": "done", "result": compact(result or {}), "error": None})


def fail(store: Any, task_id: int, error: str, *, retry: bool = True, now: datetime | str | None = None) -> None:
    """Record a failed attempt: queued again after 2^attempts minutes, or `failed` after `max_attempts`."""
    now = as_now(now)
    task = get(store, task_id)
    attempts = int(task.get("attempts") or 0)
    message = clean_error(error)
    where = {"id": int(task_id), "status": ("in", ["running", "queued"])}
    if retry and attempts < int(task.get("max_attempts") or DEFAULT_MAX_ATTEMPTS):
        store.update("tasks", where, {"status": "queued", "run_after": iso(now + timedelta(minutes=2 ** attempts)),
                                      "error": message, "locked_by": None, "locked_at": None})
    else:
        store.update("tasks", where, {"status": "failed", "error": message})


def block(store: Any, task_id: int, reason: str) -> None:
    """The task needs the owner (or a module that is not installed yet): status blocked, reason in `error`."""
    store.update("tasks", {"id": int(task_id), "status": ("in", ["running", "queued"])},
                 {"status": "blocked", "error": clean_error(reason), "locked_at": None})


def defer(store: Any, task_id: int, *, until: datetime | str, reason: str) -> None:
    """Put a claimed task back until `until` without using up an attempt (caps, quiet hours, switches)."""
    task = get(store, task_id)
    when = as_now(until)
    attempts = int(task.get("attempts") or 0)
    if task.get("status") == "running":
        attempts = max(attempts - 1, 0)
    store.update("tasks", {"id": int(task_id), "status": ("in", ["running", "queued"])},
                 {"status": "queued", "run_after": iso(when), "attempts": attempts, "locked_by": None,
                  "locked_at": None, "result": {"deferred": clean_error(reason, 200), "until": iso(when)}})


def cancel(store: Any, task_id: int, reason: str) -> None:
    """Cancel a queued or blocked task (e.g. its opportunity was closed)."""
    store.update("tasks", {"id": int(task_id), "status": ("in", ["queued", "blocked"])},
                 {"status": "cancelled", "error": clean_error(reason)})


def counts(store: Any) -> dict[str, int]:
    """How many tasks are in each status."""
    return {status: store.count("tasks", {"status": status}) for status in ENUMS[("tasks", "status")]}


__all__ = ["DEFAULT_MAX_ATTEMPTS", "OPEN_STATUSES", "TASK_TYPES", "block", "cancel", "claim", "complete", "counts",
           "defer", "enqueue", "expire_leases", "fail", "get", "open_task"]
