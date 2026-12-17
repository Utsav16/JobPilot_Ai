"""Who to write to, and through which channel (v1 + v2 recipient rules, CONTRACTS §11/§14/§22).

v1 (`pick_contact`, one recipient per company): a warm path first (channel "referral"), else a founder or hiring
manager with an email address (channel "email"), else the company's application form (channel "application", no
recipient; the body holds pre-filled answers).

v2 (`pick_people`, used by `draft` and `package`):
- at most 2 people per company per outreach round (constitution 3.2), decision-makers first, ordered like the
  find_people playbook: up to 50 people -> founders, then the hiring manager; 50-200 -> heads of engineering / AI /
  solutions or the hiring manager, then founders; over 200 -> the hiring manager plus the recruiter for the role.
  Warm paths (the owner's own connections) always come first;
- channel "email" (or "referral" for a warm path) only when `jobpilot.recipients.email_ok` allows the address:
  `verified`, someone who wrote to the owner, or a legacy `unknown` row from a proven source (team page, the
  owner's Connections.csv, owner/manual entry, a reply). Guessed (`risky`) and `invalid` addresses never qualify;
- no usable email but a LinkedIn link (`linkedin_url`, or a linkedin.com URL in `profile_urls` that search
  returned) -> channel "linkedin_manual": a draft the owner pastes by hand. Nothing ever requests linkedin.com.
Recipients only ever come from the contacts table, never from model output or fetched pages.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .. import recipients

_FOUNDER = re.compile(r"\b(co-?founder|founder|ceo|cto|chief\b|founding)", re.I)
_HIRING = re.compile(r"\b(hiring manager|engineering manager|head of (engineering|ai|ml|data|solutions|product|"
                     r"platform|deployment|customer engineering)|vp,? (of )?engineering|vp engineering|director of "
                     r"engineering|engineering lead|tech lead)\b", re.I)
_RECRUITER = re.compile(r"\b(recruit\w*|talent (acquisition|partner|lead)|sourcer|people partner)\b", re.I)
_NUMBER = re.compile(r"\d[\d,]*")
MAX_PEOPLE = 2
_ORDER = {  # size bucket -> rank of (founder, hiring manager, recruiter); lower comes first
    "small": {"founder": 0, "hiring": 1, "recruiter": 4},
    "mid": {"founder": 1, "hiring": 0, "recruiter": 4},
    "large": {"founder": 2, "hiring": 0, "recruiter": 1},
}


def role_of(contact: dict) -> str:
    """The person's title (v2 `title`, else v1 `role`)."""
    return str(contact.get("title") or contact.get("role") or "")


def kind_of(contact: dict) -> str:
    """'founder' | 'hiring' | 'recruiter' | 'other'."""
    role = role_of(contact)
    if contact.get("is_founder") or _FOUNDER.search(role):
        return "founder"
    if _HIRING.search(role):
        return "hiring"
    if _RECRUITER.search(role):
        return "recruiter"
    return "other"


def size_bucket(company: dict | None) -> str:
    """'small' (<= 50 people or unknown), 'mid' (51-200) or 'large' (> 200), from `size_hint` ('35', '51-200', '1000+')."""
    nums = [int(n.replace(",", "")) for n in _NUMBER.findall(str((company or {}).get("size_hint") or ""))]
    if not nums:
        return "small"
    size = (nums[0] + nums[1]) / 2 if len(nums) >= 2 else nums[0]
    return "small" if size <= 50 else "mid" if size <= 200 else "large"


def linkedin_link(contact: dict) -> str | None:
    """A LinkedIn profile URL we already have (owner's export or a search result), or None. Never fetched."""
    candidates: list[Any] = [contact.get("linkedin_url")]
    for item in contact.get("profile_urls") or []:
        candidates.append(item.get("url") if isinstance(item, dict) else item)
    for url in candidates:
        if isinstance(url, str) and re.match(r"^https?://([a-z]{2,3}\.)?(www\.)?linkedin\.com/", url.strip(), re.I):
            return url.strip()
    return None


@dataclass
class Recipient:
    """One person chosen for an outreach round and the channel to use."""
    contact: dict
    channel: str                 # email | referral | linkedin_manual
    to_email: str | None
    reason: str
    linkedin_url: str | None = None


def _email_rank(contact: dict) -> int:
    status = contact.get("email_status") or "unknown"
    return 0 if status == "verified" else 1 if contact.get("email") and status == "unknown" else 2


def _rank(contact: dict, bucket: str = "small") -> tuple[int, int, int, int]:
    """Warm paths first (reachable address first among them, as in v1), then decision-makers by company size."""
    role = _ORDER[bucket].get(kind_of(contact), 5)
    if (contact.get("warm_path") or "").strip():
        return (0, _email_rank(contact), role, int(contact.get("id") or 0))
    return (1, role, _email_rank(contact), int(contact.get("id") or 0))


def _usable(contact: dict, inbound: set[str], owner_email: str | None) -> tuple[bool, str]:
    email = contact.get("email")
    if not email:
        return False, "no email address"
    return recipients.email_ok(contact, to_email=email, inbound=inbound, owner_email=owner_email)


def pick_people(store: Any, settings: Any, company_id: int, *, company: dict | None = None,
                max_people: int = MAX_PEOPLE) -> tuple[list[Recipient], list[dict]]:
    """Up to `max_people` recipients for one company, decision-makers first; plus why the others were skipped."""
    if company is None:
        rows = store.select("companies", {"id": company_id}, limit=1)
        company = rows[0] if rows else {}
    bucket = size_bucket(company)
    contacts = sorted(store.select("contacts", {"company_id": company_id}, order="id"), key=lambda c: _rank(c, bucket))
    inbound = recipients.inbound_addresses(store)
    owner_email = getattr(settings, "sender_email", None)
    chosen: list[Recipient] = []
    skipped: list[dict] = []
    for contact in contacts:
        warm = bool((contact.get("warm_path") or "").strip())
        kind = kind_of(contact)
        decider = warm or kind in ("founder", "hiring") or (kind == "recruiter" and bucket == "large")
        if not decider:
            skipped.append({"contact_id": contact.get("id"), "reason": "not a decision-maker for this role"})
            continue
        if len(chosen) >= max_people:
            skipped.append({"contact_id": contact.get("id"), "reason": f"at most {max_people} people per company"})
            continue
        ok, why = _usable(contact, inbound, owner_email)
        link = linkedin_link(contact)
        if ok:
            chosen.append(Recipient(contact, "referral" if warm else "email", contact["email"], why, link))
        elif link:
            chosen.append(Recipient(contact, "linkedin_manual", None, f"{why}: LinkedIn draft for the owner", link))
        else:
            skipped.append({"contact_id": contact.get("id"), "reason": why})
    return chosen, skipped


def pick_contact(store: Any, company_id: int, settings: Any = None) -> tuple[str, dict | None, str | None]:
    """(channel, contact row or None, to_email or None) for a company: the v1 single-recipient rule, with the v2
    address check (a guessed address is never a recipient, so such a decider falls back to the application)."""
    contacts = store.select("contacts", {"company_id": company_id}, order="id")
    inbound = recipients.inbound_addresses(store)
    owner_email = getattr(settings, "sender_email", None)
    warm = [c for c in contacts if (c.get("warm_path") or "").strip()]
    if warm:
        warm.sort(key=lambda c: (not _usable(c, inbound, owner_email)[0], _rank(c)))
        best = warm[0]
        return "referral", best, (best["email"] if _usable(best, inbound, owner_email)[0] else None)
    deciders = [c for c in contacts if kind_of(c) in ("founder", "hiring") and _usable(c, inbound, owner_email)[0]]
    if deciders:
        deciders.sort(key=_rank)
        return "email", deciders[0], deciders[0]["email"]
    return "application", None, None


__all__ = ["MAX_PEOPLE", "Recipient", "kind_of", "linkedin_link", "pick_contact", "pick_people", "role_of",
           "size_bucket"]
