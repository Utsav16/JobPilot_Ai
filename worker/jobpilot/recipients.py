"""Who may receive an email (constitution §3.1; CONTRACTS §14-§15).

One rule, shared by the outreach writer (who to draft for), every sender (`gmail.send_approved`, the Edge Function
mirrors it) and the auto-approval gate:

- the owner's own address (send-to-self tests) is always fine;
- someone who emailed the owner is fine (their address is proven);
- otherwise the address must be the contact's own `email` and the contact's `email_status` must be `verified`;
- legacy rows (`email_status='unknown'`) count as verified only when the address came from a source that proves it:
  published on the company's own site (`team_page`), the owner's own LinkedIn export (`connections_csv`), entered by
  the owner (`owner`, `manual`) or taken from a reply (`reply`).
Guessed addresses (`risky`) and `invalid` ones are never emailed.
"""
from __future__ import annotations

from email.utils import parseaddr
from typing import Any

PROVEN_SOURCES: frozenset[str] = frozenset({"team_page", "connections_csv", "owner", "manual", "reply"})


def normalize(address: str | None) -> str:
    """'Priya <Priya@Northwind.example>' -> 'priya@northwind.example' ('' when there is no address)."""
    return (parseaddr(address or "")[1] or "").strip().lower()


def email_ok(contact: dict[str, Any] | None, *, to_email: str | None, inbound: set[str] | frozenset[str] = frozenset(),
             owner_email: str | None = None) -> tuple[bool, str]:
    """(allowed, reason) for one recipient. `inbound` = normalized addresses that have emailed the owner."""
    to = normalize(to_email)
    if not to:
        return False, "no recipient address"
    if owner_email and to == normalize(owner_email):
        return True, "owner's own address"
    if to in inbound:
        return True, "this person emailed the owner"
    if contact is None:
        return False, "no contact row for this address"
    if normalize(contact.get("email")) != to:
        return False, "address differs from the contact's email"
    status = contact.get("email_status") or "unknown"
    if status == "verified":
        return True, "verified"
    if status in ("risky", "invalid"):
        return False, f"email is {status} (never emailed)"
    sources = {contact.get("source") or "", contact.get("email_source") or ""}
    if sources & PROVEN_SOURCES:
        return True, "address from a proven source"
    return False, "email not verified"


def inbound_addresses(store: Any) -> set[str]:
    """Normalized `from` addresses of every inbound message (people who wrote to the owner)."""
    rows = store.select("messages", {"direction": "in"})
    return {a for a in (normalize(r.get("from_addr")) for r in rows) if a}


def can_email(store: Any, settings: Any, *, to_email: str | None, contact_id: int | None = None) -> tuple[bool, str]:
    """Store-backed `email_ok`: loads the contact (by id, else by address) and the inbound senders."""
    contact = None
    if contact_id is not None:
        rows = store.select("contacts", {"id": contact_id}, limit=1)
        contact = rows[0] if rows else None
    if contact is None and to_email:
        rows = store.select("contacts", {"email": normalize(to_email)}, limit=1)
        contact = rows[0] if rows else None
    return email_ok(contact, to_email=to_email, inbound=inbound_addresses(store),
                    owner_email=getattr(settings, "sender_email", None))


__all__ = ["PROVEN_SOURCES", "can_email", "email_ok", "inbound_addresses", "normalize"]
