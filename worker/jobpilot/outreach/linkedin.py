"""LinkedIn drafts for the owner to paste by hand (channel `linkedin_manual`, CONTRACTS §11, constitution 4.2).

Nothing here talks to LinkedIn: the agent never requests a linkedin.com page and never sends anything there. A
`linkedin_manual` outreach row holds two texts the owner copies:
- `subject`: the connection note, at most 200 characters (LinkedIn's limit for a note with a request). It is built
  from facts only (the recipient's first name, the owner's name and headline from facts.yaml, the role and company),
  so it needs no claim checking beyond its length;
- `body`: the longer message for after the connection is accepted, written and checked like an email.
`checks["linkedin"]` = {"ok", "note_chars", "limit", "profile_url", "connected"}.
"""
from __future__ import annotations

from typing import Any

from ..ai.textutil import lower_first, short

NOTE_LIMIT = 200
MESSAGE_WORDS = 120


def connection_note(profile: Any, contact: dict | None, company: dict, job: dict | None) -> str:
    """A truthful connection note of at most NOTE_LIMIT characters."""
    first = str((contact or {}).get("name") or "").split()[0] if (contact or {}).get("name") else ""
    greet = f"Hi {first}," if first else "Hi,"
    me = getattr(profile, "first_name", "") or getattr(profile, "name", "") or "the owner"
    headline = str(getattr(profile, "headline", "") or "").strip().rstrip(".")
    role = str((job or {}).get("title") or "").strip()
    name = str(company.get("name") or "your company").strip()
    interest = f"the {role} role at {name}" if role else f"the work at {name}"
    options = []
    if headline:
        options.append(f"{greet} I'm {me}, {lower_first(headline)}. I'm interested in {interest} and would like to "
                       "connect.")
    options += [f"{greet} I'm {me}. I'm interested in {interest} and would like to connect.",
                f"{greet} I'm {me}, interested in {name}. I'd like to connect."]
    for text in options:
        if len(text) <= NOTE_LIMIT:
            return text
    return short(options[-1], NOTE_LIMIT)


def check(note: str, contact: dict | None, profile_url: str | None) -> dict:
    """The LinkedIn part of `outreach.checks`."""
    connected = (contact or {}).get("source") == "connections_csv" or bool(((contact or {}).get("warm_path") or "").strip())
    return {"ok": bool(note) and len(note) <= NOTE_LIMIT and bool(profile_url), "note_chars": len(note or ""),
            "limit": NOTE_LIMIT, "profile_url": profile_url, "connected": connected}


__all__ = ["MESSAGE_WORDS", "NOTE_LIMIT", "check", "connection_note"]
