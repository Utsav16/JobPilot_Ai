"""Helpers shared by the apply team's packages (apply, inbox v2, resume studio).

* `event()` is `jobpilot.events.log` (the §3 + §19 vocabulary; payloads redacted there). Kept as one import point.
* Stage changes belong to the runtime (`jobpilot.agent.machine.set_stage`). `set_stage()` calls it when it is
  installed and otherwise updates `opportunities` directly and logs `stage_changed`, never leaving a terminal stage.
"""
from __future__ import annotations

import importlib
import logging
from datetime import datetime
from typing import Any

from .. import events
from ..ai.support import as_now, first, iso

log = logging.getLogger(__name__)

TERMINAL_STAGES: frozenset[str] = frozenset({"rejected", "closed"})
# Later stages of the funnel; an automatic move never goes back down this list (an offer stays an offer).
FUNNEL: tuple[str, ...] = ("discovered", "verified", "qualified", "researched", "people_found", "prepared",
                           "awaiting_approval", "applied", "outreach_sent", "following_up", "interviewing", "offer")


def event(store: Any, type: str, *, company_id: int | None = None, job_id: int | None = None,
          **payload: Any) -> None:
    """Log one event through `jobpilot.events.log` (ValueError for a type outside CONTRACTS §3 / §19)."""
    events.log(store, type, company_id=company_id, job_id=job_id, **payload)


def _machine() -> Any:
    try:
        return importlib.import_module("jobpilot.agent.machine")
    except ModuleNotFoundError as exc:
        if exc.name in ("jobpilot.agent", "jobpilot.agent.machine"):
            return None
        raise


def stage_index(stage: str | None) -> int:
    """Position of a stage in the funnel (-1 for blocked, terminal or unknown stages)."""
    return FUNNEL.index(stage) if stage in FUNNEL else -1


def set_stage(store: Any, opportunity_id: int, stage: str, *, reason: str | None = None,
              now: datetime | str | None = None) -> dict | None:
    """Move an opportunity through the runtime's state machine (`machine.set_stage`), or directly when it is absent.

    The direct fallback never leaves `rejected`/`closed`, treats the same stage as a no-op, and logs
    `stage_changed {opportunity_id, from, to, reason}`. Returns the updated row (None if it does not exist).
    `machine.set_stage` raises ValueError (InvalidTransition) for a transition it does not allow and RuntimeError
    (ConcurrentChange) when another writer moved the row first; callers decide what to do.
    """
    machine = _machine()
    if machine is not None and hasattr(machine, "set_stage"):
        return machine.set_stage(store, opportunity_id, stage, reason=reason, now=now)
    row = first(store.select("opportunities", {"id": opportunity_id}, limit=1))
    if row is None:
        return None
    current = row.get("stage")
    if current == stage:
        return row
    if current in TERMINAL_STAGES:
        raise ValueError(f"opportunity {opportunity_id} is {current}; not moving it to {stage}")
    stamp = iso(as_now(now))
    values: dict[str, Any] = {"stage": stage, "stage_updated_at": stamp, "updated_at": stamp}
    if stage == "blocked":
        values["blocked_reason"] = (reason or "needs the owner")[:300]
    elif current == "blocked":
        values["blocked_reason"] = None
    if stage == "closed" and reason:
        values["closed_reason"] = reason[:300]
    updated = store.update("opportunities", {"id": opportunity_id}, values)
    event(store, "stage_changed", company_id=row.get("company_id"), job_id=row.get("job_id"),
          opportunity_id=opportunity_id, reason=reason, **{"from": current, "to": stage})
    return updated[0] if updated else None


__all__ = ["FUNNEL", "TERMINAL_STAGES", "event", "set_stage", "stage_index"]
