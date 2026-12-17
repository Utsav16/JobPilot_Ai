"""Email addresses for people: pattern guesses, published addresses and status rules (CONTRACTS §14).

Status (exactly §14; there is **no SMTP probing**, ever):
- `verified`: Hunter's verifier says `valid` with score >= 80, the address is published on the company's own site,
  or the person emailed the owner;
- `risky`: a pattern guess whose domain has MX; Hunter `accept_all`, `unknown`, `webmail` (or `valid` below 80);
- `invalid`: Hunter `invalid` / `disposable`, or the domain has no MX.
Guessed (`risky`) addresses are never emailed (constitution §3.1, `jobpilot.recipients`).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

PATTERNS: tuple[str, ...] = ("{first}", "{first}.{last}", "{first}{last}", "{f}{last}", "{f}.{last}", "{first}{l}",
                             "{first}_{last}", "{first}-{last}", "{last}", "{last}.{first}", "{last}{f}",
                             "{first}.{l}")
GENERIC_LOCALS = frozenset({
    "info", "hello", "hi", "hey", "contact", "contactus", "team", "support", "help", "sales", "press", "media", "pr",
    "careers", "career", "jobs", "job", "hiring", "recruiting", "recruitment", "talent", "hr", "people", "admin",
    "office", "billing", "legal", "privacy", "security", "partnerships", "partners", "partner", "founders",
    "investors", "ir", "marketing", "feedback", "noreply", "no-reply", "donotreply", "enquiries", "inquiries",
    "accounts", "finance", "ops", "operations", "community", "events", "engineering", "dev", "developers", "api",
    "abuse", "postmaster", "webmaster", "mail", "email", "general", "service", "customers", "success", "apply",
})
STATUS_RANK = {"verified": 3, "risky": 2, "unknown": 1, "invalid": 0}
VERIFIED_SCORE = 80
_EMAIL = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}$")
_HONORIFICS = {"dr", "mr", "mrs", "ms", "miss", "prof", "sir", "dame", "jr", "sr", "ii", "iii", "phd", "mba"}


def ascii_token(text: str | None) -> str:
    """'Zoë' -> 'zoe', "O'Neil" -> 'oneil', 'Mary-Jane' -> 'maryjane' (letters and digits only)."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", t.lower())


def name_parts(name: str | None) -> tuple[str, str | None]:
    """(first, last) of a display name, ignoring honorifics and initials; last is None for one-word names."""
    words = [w for w in re.split(r"\s+", (name or "").strip()) if w]
    words = [w for w in words if ascii_token(w.rstrip(".")) not in _HONORIFICS and len(w.rstrip(".")) > 1]
    if not words:
        return "", None
    return words[0], (words[-1] if len(words) > 1 else None)


def name_key(name: str | None) -> str:
    """Dedupe key for people at one company: 'Dr. Priya S. Nair' and 'priya nair' are the same person."""
    words = [ascii_token(w) for w in re.split(r"\s+", (name or "").strip())]
    words = [w for w in words if w and w not in _HONORIFICS and len(w) > 1]
    return " ".join(words)


def clean_domain(domain: str | None) -> str | None:
    """'https://www.Acme.example/team' or '@acme.example' -> 'acme.example'."""
    d = (domain or "").strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.-]*://", "", d).lstrip("@").split("/", 1)[0].split(":", 1)[0].strip(".")
    d = d.removeprefix("www.")
    return d if "." in d and re.fullmatch(r"[a-z0-9.-]+", d) else None


def valid_email(email: str | None) -> bool:
    return bool(_EMAIL.match((email or "").strip().lower()))


def is_generic(email: str | None) -> bool:
    """Role mailboxes (info@, careers@, founders@ …) belong to no single person."""
    local = (email or "").split("@", 1)[0].lower()
    return local in GENERIC_LOCALS or local.split("+", 1)[0] in GENERIC_LOCALS


def _fill(pattern: str, first: str, last: str) -> str | None:
    if ("{last}" in pattern or "{l}" in pattern) and not last:
        return None
    return pattern.format(first=first, last=last, f=first[:1], l=last[:1])


def guess_emails(first: str, last: str | None, domain: str) -> list[str]:
    """Likely addresses for a person, most common startup patterns first ({first}@, {first}.{last}@, …).

    Guesses are only ever `risky` (with MX) or `invalid` (no MX); they are never emailed.
    """
    f, l, d = ascii_token(first), ascii_token(last), clean_domain(domain)
    if not f or not d:
        return []
    out: list[str] = []
    for pattern in PATTERNS:
        local = _fill(pattern, f, l)
        if local and f"{local}@{d}" not in out:
            out.append(f"{local}@{d}")
    return out


def pattern_of(email: str, first: str, last: str | None) -> str | None:
    """Which pattern produced this address for this person ('{first}.{last}'), if any."""
    local = (email or "").split("@", 1)[0].lower()
    f, l = ascii_token(first), ascii_token(last)
    for pattern in PATTERNS:
        if f and _fill(pattern, f, l) == local:
            return pattern
    return None


def apply_pattern(pattern: str | None, first: str, last: str | None, domain: str) -> str | None:
    """Address for a person from a known company pattern (Hunter's '{first}.{last}' syntax)."""
    f, l, d = ascii_token(first), ascii_token(last), clean_domain(domain)
    if not pattern or not f or not d or pattern not in PATTERNS:
        return None
    local = _fill(pattern, f, l)
    return f"{local}@{d}" if local else None


def status_from_hunter(data: dict[str, Any] | None) -> tuple[str, float] | None:
    """(status, confidence 0-1) from a Hunter verifier answer (or the `verification` block of the finder)."""
    if not isinstance(data, dict):
        return None
    status = str(data.get("status") or "").lower()
    result = str(data.get("result") or "").lower()           # deprecated field, used when status is missing
    raw = data.get("score")
    score = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None
    conf = round((score or 0.0) / 100.0, 2)
    if status == "valid" or (not status and result == "deliverable"):
        return ("verified", conf) if (score or 0) >= VERIFIED_SCORE else ("risky", conf)
    if status in ("invalid", "disposable") or (not status and result == "undeliverable"):
        return "invalid", conf
    if status in ("accept_all", "unknown", "webmail") or (not status and result == "risky"):
        return "risky", conf
    return None


__all__ = ["GENERIC_LOCALS", "PATTERNS", "STATUS_RANK", "VERIFIED_SCORE", "apply_pattern", "ascii_token",
           "clean_domain", "guess_emails", "is_generic", "name_key", "name_parts", "pattern_of",
           "status_from_hunter", "valid_email"]
