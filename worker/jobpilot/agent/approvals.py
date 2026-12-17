"""Approving or skipping an opportunity's package (CONTRACTS §11). Approval is the owner's act.

`approve_package` sets, together: `resume_versions.status='approved'`, `applications.status='approved'`, every
outreach row of the package `status='approved'`, `opportunities.approved_at=now()`, and logs
`package_approved {by}`. Only rows still waiting for a decision change (a draft resume, a prepared application,
draft outreach); something the owner already skipped stays skipped. `approved_at` is written last: it is what the
agent acts on, so a failure half-way never starts execution.

`skip_package` sets every open outreach row of the package to `skipped`, withdraws an application that was not
submitted (so nothing can submit it later), moves the opportunity to `closed` (closed_reason "skipped by owner")
and logs `package_skipped`.

`by` is "owner:dashboard", "owner:telegram", "owner:cli" or "policy:auto". The only automatic caller is the agent
under autonomy `auto`, and `approve_package(by="policy:auto")` re-checks every gate itself.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from . import machine, policy
from . import package as pkg
from .common import as_now, iso, log_event, short

OWNER_BY: tuple[str, ...] = ("owner:dashboard", "owner:telegram", "owner:cli")
ALLOWED_BY: tuple[str, ...] = OWNER_BY + ("policy:auto",)


class ApprovalError(ValueError):
    """The package cannot be approved or skipped in its current state (the message says why)."""


def _check_by(by: str) -> None:
    if by not in ALLOWED_BY:
        raise ValueError(f"by must be one of {', '.join(ALLOWED_BY)}, not {by!r}")


def _waiting(store: Any, opportunity_id: int) -> dict[str, Any]:
    opp = machine.get(store, opportunity_id)
    if opp.get("stage") != "awaiting_approval":
        raise ApprovalError(f"opportunity {opp['id']} is at stage {opp.get('stage')}; only a package awaiting "
                            "approval can be approved or skipped")
    return opp


def close_requests(store: Any, opportunity_id: int, *, response: str, now: datetime,
                   answered_id: int | None = None) -> None:
    """Open approval requests of the opportunity: the answered one -> answered, the others -> expired."""
    for n in store.select("notifications", {"opportunity_id": int(opportunity_id), "type": "approval_request",
                                            "status": ("in", ["pending", "sent"])}):
        if n["id"] == answered_id:
            store.update("notifications", {"id": n["id"]},
                         {"status": "answered", "response": response, "responded_at": iso(now)})
        else:
            store.update("notifications", {"id": n["id"]}, {"status": "expired"})


def approve_package(store: Any, settings: Any, opportunity_id: int, *, by: str,
                    now: datetime | str | None = None) -> dict[str, Any]:
    """Approve the whole package (see module docstring). Returns what was approved.

    Approving twice is harmless: the second call returns `{"already": True, ...}` without writing anything.
    """
    _check_by(by)
    now = as_now(now)
    opp = _waiting(store, opportunity_id)
    base = {"opportunity_id": opp["id"], "by": by}
    if opp.get("approved_at"):
        return {**base, "already": True, "approved_at": opp["approved_at"]}
    gates: list[str] | None = None
    if by == "policy:auto":
        ok, gates = policy.auto_approvable(store, settings, opp, now=now)
        if not ok:
            raise ApprovalError("auto-approval refused: " + "; ".join(gates))
    items = pkg.load(store, opp.get("package"))
    if items.is_empty:
        raise ApprovalError(f"opportunity {opp['id']} has an empty package; rebuild it with "
                            f"`jobpilot prepare --opportunity {opp['id']}`")
    done: dict[str, Any] = {"resume_version_id": None, "application_id": None, "outreach_ids": [],
                            "linkedin_ids": []}
    open_messages = [o for o in items.messages if o.get("status") == "draft"]
    already = [o for o in items.messages if o.get("status") == "approved"]
    app = items.application
    if not open_messages and not already and not (app is not None and app.get("status") in ("prepared", "approved")):
        raise ApprovalError(f"opportunity {opp['id']}: nothing left to approve (every item was skipped or is done)")
    if items.resume is not None and items.resume.get("status") == "draft":
        if store.update("resume_versions", {"id": items.resume["id"], "status": "draft"}, {"status": "approved"}):
            done["resume_version_id"] = items.resume["id"]
    if app is not None and app.get("status") == "prepared":
        if store.update("applications", {"id": app["id"], "status": "prepared"}, {"status": "approved"}):
            done["application_id"] = app["id"]
    for row in open_messages:
        if store.update("outreach", {"id": row["id"], "status": "draft"}, {"status": "approved"}):
            key = "linkedin_ids" if row.get("channel") == "linkedin_manual" else "outreach_ids"
            done[key].append(row["id"])
    rows = store.update("opportunities", {"id": opp["id"], "stage": "awaiting_approval", "approved_at": ("is", None)},
                        {"approved_at": iso(now), "next_action": "execute the approved package",
                         "next_action_at": iso(now)})
    if not rows:
        raise ApprovalError(f"opportunity {opp['id']} changed while it was being approved; look at it again")
    payload: dict[str, Any] = {"opportunity_id": opp["id"], "by": by, **done}
    if gates is not None:
        payload["gates"] = gates
    log_event(store, "package_approved", company_id=opp.get("company_id"), job_id=opp.get("job_id"), **payload)
    close_requests(store, opp["id"], response="approve", now=now)
    return {**base, "already": False, "approved_at": iso(now), **done}


def skip_package(store: Any, settings: Any, opportunity_id: int, *, by: str, reason: str | None = None,
                 now: datetime | str | None = None) -> dict[str, Any]:
    """Skip the whole package and close the opportunity (see module docstring)."""
    _check_by(by)
    now = as_now(now)
    opp = _waiting(store, opportunity_id)
    items = pkg.load(store, opp.get("package"))
    skipped: list[int] = []
    for row in items.messages:
        if row.get("status") in ("draft", "approved"):
            if store.update("outreach", {"id": row["id"], "status": ("in", ["draft", "approved"])},
                            {"status": "skipped"}):
                skipped.append(row["id"])
    withdrawn = None
    app = items.application
    if app is not None and app.get("status") in ("prepared", "approved", "needs_human"):
        if store.update("applications", {"id": app["id"], "status": app["status"]}, {"status": "withdrawn"}):
            withdrawn = app["id"]
    who = "owner" if by in OWNER_BY else "policy"
    closed_reason = f"skipped by {who}" + (f": {short(reason, 200)}" if reason else "")
    machine.set_stage(store, opp["id"], "closed", reason=closed_reason, now=now)
    log_event(store, "package_skipped", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
              opportunity_id=opp["id"], by=by, reason=short(reason, 200) if reason else None,
              outreach_ids=skipped, application_id=withdrawn)
    close_requests(store, opp["id"], response="skip", now=now)
    return {"opportunity_id": opp["id"], "by": by, "skipped_outreach_ids": skipped,
            "withdrawn_application_id": withdrawn, "closed_reason": closed_reason}


__all__ = ["ALLOWED_BY", "ApprovalError", "OWNER_BY", "approve_package", "close_requests", "skip_package"]
