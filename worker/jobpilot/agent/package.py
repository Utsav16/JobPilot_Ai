"""The approval package of an opportunity (CONTRACTS §11) and its plain-words summary.

`opportunities.package = {"resume_version_id": int|null, "application_id": int|null, "outreach_ids": [int],
"linkedin_ids": [int], "artifact_id": int|null}`. `linkedin_ids` are outreach rows with channel `linkedin_manual`
that the owner pastes by hand; nothing is ever sent to LinkedIn.

The summary is what the owner sees in an approval request (dashboard and Telegram): company, role, trust and what
will happen. It never contains email bodies, addresses or secrets.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .common import first, get_row, short

KEYS: tuple[str, ...] = ("resume_version_id", "application_id", "outreach_ids", "linkedin_ids", "artifact_id")
OUTREACH_APPROVED = ("approved", "sent")
APPLICATION_APPROVED = ("approved", "submitting", "submitted")


def empty() -> dict[str, Any]:
    return {"resume_version_id": None, "application_id": None, "outreach_ids": [], "linkedin_ids": [],
            "artifact_id": None}


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def normalize(package: Any) -> dict[str, Any]:
    """Every key present, ids as ints, id lists without duplicates."""
    src = package if isinstance(package, dict) else {}
    out = empty()
    for key in ("resume_version_id", "application_id", "artifact_id"):
        out[key] = _int(src.get(key))
    for key in ("outreach_ids", "linkedin_ids"):
        ids = [_int(v) for v in (src.get(key) or []) if _int(v) is not None]
        out[key] = list(dict.fromkeys(ids))
    return out


@dataclass
class Items:
    """The rows a package points to (rows that no longer exist are listed in `missing`)."""

    package: dict[str, Any]
    resume: dict[str, Any] | None = None
    application: dict[str, Any] | None = None
    outreach: list[dict[str, Any]] = field(default_factory=list)
    linkedin: list[dict[str, Any]] = field(default_factory=list)
    artifact: dict[str, Any] | None = None
    missing: list[str] = field(default_factory=list)

    @property
    def messages(self) -> list[dict[str, Any]]:
        """Every outreach row in the package (emails, notes and LinkedIn drafts)."""
        return self.outreach + self.linkedin

    @property
    def emails(self) -> list[dict[str, Any]]:
        """Outreach rows the sender may email (channel `email`)."""
        return [o for o in self.outreach if o.get("channel") == "email"]

    @property
    def is_empty(self) -> bool:
        """No application and no message: nothing the owner could approve."""
        return self.application is None and not self.messages


def load(store: Any, package: Any) -> Items:
    """Fetch the rows of a package."""
    pkg = normalize(package)
    items = Items(package=pkg)
    if pkg["resume_version_id"] is not None:
        items.resume = get_row(store, "resume_versions", pkg["resume_version_id"])
        if items.resume is None:
            items.missing.append(f"resume version {pkg['resume_version_id']}")
    if pkg["application_id"] is not None:
        items.application = get_row(store, "applications", pkg["application_id"])
        if items.application is None:
            items.missing.append(f"application {pkg['application_id']}")
    for key, target in (("outreach_ids", items.outreach), ("linkedin_ids", items.linkedin)):
        ids = pkg[key]
        rows = {r["id"]: r for r in store.select("outreach", {"id": ("in", ids)})} if ids else {}
        for oid in ids:
            if oid in rows:
                target.append(rows[oid])
            else:
                items.missing.append(f"outreach {oid}")
    if pkg["artifact_id"] is not None:
        items.artifact = get_row(store, "artifacts", pkg["artifact_id"])
    return items


def decision(items: Items) -> str | None:
    """What the owner decided item by item (approve_each): 'approved', 'skipped' or None (still undecided).

    Approved = every item decided and at least one action (application or message) approved; skipped = every item
    decided and no action approved. The resume alone is not an action.
    """
    actions: list[str] = []
    if items.application is not None:
        status = items.application.get("status")
        if status in ("prepared", "needs_human", "failed"):
            # undecided: waiting for the owner (approve it, answer a question the agent could not answer
            # truthfully, or skip it). Only the owner's own "withdrawn" counts as skipping the application.
            return None
        actions.append("approved" if status in APPLICATION_APPROVED else "skipped")
    for row in items.messages:
        status = row.get("status")
        if status == "draft":
            return None
        actions.append("approved" if status in OUTREACH_APPROVED else "skipped")
    if items.resume is not None and items.resume.get("status") == "draft" and "approved" in actions:
        return None                       # the resume goes out with the application or email: decide it too
    if not actions:
        return None
    return "approved" if "approved" in actions else "skipped"


# --------------------------------------------------------------------------------------------- summary
def _contact_label(store: Any, row: dict[str, Any]) -> str:
    contact = get_row(store, "contacts", row.get("contact_id"))
    if contact is None:
        return "the contact"
    role = contact.get("title") or contact.get("role")
    return f"the {short(role, 40)}" if role else "the contact"


def actions(store: Any, items: Items) -> list[str]:
    """Plain-words list of what approving the package will do (no bodies, no addresses)."""
    out: list[str] = []
    app = items.application
    if app is not None:
        status = app.get("status")
        ats = app.get("ats") or "the company's form"
        resume = f" with resume {items.resume.get('version')}" if items.resume and items.resume.get("version") else ""
        if status in ("prepared", "approved"):
            out.append(f"submit the application ({ats}){resume}")
        elif status == "needs_human":
            out.append(f"application needs you first: {short(app.get('error') or 'a field has no true answer', 80)}")
        else:
            out.append(f"application is {status}")
    for row in items.outreach:
        status = row.get("status")
        if status not in ("draft", "approved"):
            continue
        subject = f': "{short(row.get("subject"), 70)}"' if row.get("subject") else ""
        if row.get("channel") == "email":
            out.append(f"email {_contact_label(store, row)}{subject}")
        else:
            out.append(f"{row.get('channel')} note for {_contact_label(store, row)} (you send it yourself){subject}")
    pending_linkedin = [r for r in items.linkedin if r.get("status") in ("draft", "approved")]
    if pending_linkedin:
        out.append(f"{len(pending_linkedin)} LinkedIn message(s) for you to paste by hand (never sent by the agent)")
    if items.artifact is not None and items.artifact.get("title"):
        out.append(f'mention the artifact "{short(items.artifact.get("title"), 60)}"')
    return out


def describe(store: Any, opportunity: dict[str, Any], *, approve_each: bool = False) -> dict[str, Any]:
    """Summary for an approval request: {"title","text","company","role","trust","verdict","actions",...}."""
    job = get_row(store, "jobs", opportunity.get("job_id")) or {}
    company = get_row(store, "companies", opportunity.get("company_id") or job.get("company_id")) or {}
    verification = first(store.select("verifications", {"job_id": int(opportunity["job_id"])}, limit=1)) \
        if opportunity.get("job_id") is not None else None
    items = load(store, opportunity.get("package"))
    company_name = short(company.get("name") or job.get("company_name") or "unknown company", 60)
    role = short(job.get("title") or "unknown role", 80)
    trust = float(verification["score"]) if verification and verification.get("score") is not None else None
    verdict = (verification or {}).get("verdict") or "not verified yet"
    todo = actions(store, items)
    trust_text = f"{round(trust * 100)}% ({verdict})" if trust is not None else verdict
    priority = float(opportunity.get("priority") or 0)
    lines = [f"{role} @ {company_name}", f"Trust: {trust_text} · priority {priority:.0f}"]
    if todo:
        lines.append("Approving will:")
        lines += [f"• {a}" for a in todo]
    else:
        lines.append("Nothing to approve in this package.")
    if approve_each:
        lines.append("Autonomy is approve_each: approve each item in the dashboard.")
    else:
        lines.append("Details and edits: the dashboard.")
    title = f"Approve package: {role} @ {company_name}"
    return {"title": title, "text": "\n".join([title] + lines[1:]), "company": company_name, "role": role,
            "trust": trust, "verdict": verdict, "actions": todo, "opportunity_id": opportunity.get("id"),
            "job_id": opportunity.get("job_id"), "stage": opportunity.get("stage")}


__all__ = ["KEYS", "Items", "actions", "decision", "describe", "empty", "load", "normalize"]
