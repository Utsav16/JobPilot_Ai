"""Activity log (`events` table): one row per thing that happened, shown in the dashboard feed.

`log()` validates the type against the shared vocabulary (CONTRACTS §3) so a typo fails loudly instead of creating
an event type the dashboard does not know, and it scrubs anything that looks like a credential: payloads often carry
error messages, and error messages sometimes carry headers or tokens.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .store.base import Store

EVENT_TYPES = frozenset({
    "found", "filtered_out", "scored", "pursued", "skipped", "researched", "ideas_proposed", "artifact_chosen",
    "artifact_built", "drafted", "approved", "sent", "followup_scheduled", "replied", "interview", "offer",
    "rejected", "closed", "note", "error",
    # v2 (CONTRACTS §19)
    "stage_changed", "verified", "flagged", "qualified", "people_found", "prepared", "approval_requested",
    "package_approved", "package_skipped", "applied", "application_failed", "needs_human", "task_failed",
    "notified", "owner_answered", "inbox_classified", "job_alert", "lesson_added", "lesson_promoted",
    "lesson_retired", "playbook_proposed", "playbook_promoted", "playbook_rejected", "eval_run", "agent_started",
    "agent_stopped", "kill_switch", "searched", "settings_changed",
})

_SECRET_KEY = re.compile(r"(api[_-]?key|secret|password|passwd|authori[sz]ation|bearer|access[_-]?token|"
                         r"refresh[_-]?token|service[_-]?(role[_-]?)?key|client[_-]?secret|cookie)", re.I)
_SECRET_VALUE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}|\bsk-[A-Za-z0-9_-]{16,}|\bAIza[0-9A-Za-z_-]{20,}|"
                           r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}|\bgh[pousr]_[A-Za-z0-9]{20,}|"
                           r"\bxox[abprs]-[A-Za-z0-9-]{10,}|\bya29\.[A-Za-z0-9._-]{20,}|\b1//[A-Za-z0-9_-]{20,}")
REDACTED = "[redacted]"


def redact(value: Any) -> Any:
    """Copy of `value` with credential-looking keys and strings replaced by '[redacted]'."""
    if isinstance(value, dict):
        return {k: (REDACTED if _SECRET_KEY.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(REDACTED, value)
    return value


def _json_safe(payload: dict[str, Any]) -> dict[str, Any]:
    """Round-trip through JSON so datetimes, sets or Paths become plain values before they reach the store."""
    return json.loads(json.dumps(payload, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)))


def log(store: Store, type: str, *, company_id: int | None = None, job_id: int | None = None,
        **payload: Any) -> None:
    """Append one event. Raises ValueError for a type outside the shared vocabulary."""
    if type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {type!r}; allowed: {', '.join(sorted(EVENT_TYPES))}")
    store.insert("events", [{"type": type, "company_id": company_id, "job_id": job_id,
                             "payload": redact(_json_safe(payload))}])
