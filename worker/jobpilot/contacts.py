"""Import the owner's own LinkedIn export (`Connections.csv`) as contacts with a warm path.

LinkedIn data only enters through the owner's own export (CONTRACTS §9: no scraping). The export starts with a few
"Notes:" lines before the real header, most emails are blank (LinkedIn only includes them when the connection
allows it) and company names are free text, so:
* the header row is found by content, not position;
* re-imports are idempotent: rows match existing contacts by profile URL, then by (company, email);
* companies are matched by normalised name; connections at companies we do not track yet are kept unlinked and
  `relink_contacts` links them once the collector creates that company.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from .collect.normalize import company_key
from .store.base import Row, Store

SOURCE = "connections_csv"
WARM_PATH = "direct connection"
REQUIRED_COLUMNS = {"First Name", "Last Name", "Company"}
_NOTE_COMPANY = re.compile(r"(?:^|; )company: (.+?)(?:;|$)")


def _normalise_url(url: str | None) -> str | None:
    if not url or not url.strip():
        return None
    u = url.strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
    u = re.sub(r"^http://", "https://", u, flags=re.I)
    return u.lower()


def read_connections(path: str | Path) -> list[dict[str, str]]:
    """Rows of a Connections.csv export (header located after any 'Notes:' preamble)."""
    text = Path(path).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    header_at = next((i for i, ln in enumerate(lines)
                      if "First Name" in ln and "Last Name" in ln and "Company" in ln), None)
    if header_at is None:
        raise ValueError(f"{path}: header row not found; is this LinkedIn's Connections.csv export?")
    reader = csv.DictReader(io.StringIO("\n".join(lines[header_at:])))
    missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    return [{k.strip(): (v or "").strip() for k, v in row.items() if k} for row in reader]


def _company_index(store: Store) -> dict[str, int]:
    return {company_key(c["name"]): c["id"] for c in store.select("companies")}


def _contact_values(row: dict[str, str], company_id: int | None) -> Row | None:
    name = " ".join(x for x in (row.get("First Name"), row.get("Last Name")) if x).strip()
    url = _normalise_url(row.get("URL"))
    if not name and not url:
        return None
    notes = [f"company: {row['Company']}"] if row.get("Company") else []
    if row.get("Connected On"):
        notes.append(f"connected: {row['Connected On']}")
    return {"company_id": company_id, "name": name or None, "role": row.get("Position") or None,
            "email": (row.get("Email Address") or "").lower() or None, "linkedin_url": url, "source": SOURCE,
            "warm_path": WARM_PATH, "notes": "; ".join(notes) or None}


def _changed(existing: Row, values: Row) -> Row:
    """Only the fields that differ, keeping data the import cannot know (an email or notes found elsewhere)."""
    foreign = existing.get("source") not in (None, SOURCE)
    out = {}
    for k, v in values.items():
        if v is None and existing.get(k) is not None:
            continue
        if foreign and k in ("source", "notes", "name", "role") and existing.get(k):
            continue
        if existing.get(k) != v:
            out[k] = v
    return out


def import_linkedin_csv(store: Store, path: str | Path) -> int:
    """Import/refresh contacts from Connections.csv; returns how many contacts were inserted or updated."""
    companies = _company_index(store)
    existing = store.select("contacts")
    by_url = {c["linkedin_url"]: c for c in existing if c.get("linkedin_url")}
    by_email = {(c.get("company_id"), c["email"]): c for c in existing if c.get("email")}
    new_rows: list[Row] = []
    written = 0
    for row in read_connections(path):
        values = _contact_values(row, companies.get(company_key(row.get("Company"))))
        if values is None:
            continue
        match = by_url.get(values["linkedin_url"]) if values["linkedin_url"] else None
        match = match or (by_email.get((values["company_id"], values["email"])) if values["email"] else None)
        if match is not None:
            if match.get("id") is None:
                continue                         # duplicate line within this file
            diff = _changed(match, values)
            if diff:
                store.update("contacts", {"id": match["id"]}, diff)
                written += 1
            continue
        new_rows.append(values)
        placeholder = {**values, "id": None}
        if values["linkedin_url"]:
            by_url[values["linkedin_url"]] = placeholder
        if values["email"]:
            by_email[(values["company_id"], values["email"])] = placeholder
    if new_rows:
        written += len(store.insert("contacts", new_rows))
    relink_contacts(store)
    return written


def relink_contacts(store: Store) -> int:
    """Link imported connections to companies created since the import; returns how many were linked."""
    companies = _company_index(store)
    linked = 0
    for c in store.select("contacts", {"company_id": ("is", None), "source": SOURCE}):
        m = _NOTE_COMPANY.search(c.get("notes") or "")
        company_id = companies.get(company_key(m.group(1))) if m else None
        if company_id:
            store.update("contacts", {"id": c["id"]}, {"company_id": company_id})
            linked += 1
    return linked


def warm_companies(store: Store) -> dict[int, int]:
    """company_id -> number of contacts with a warm path (used by the CLI to re-screen affected jobs)."""
    counts: dict[int, int] = {}
    for c in store.select("contacts", {"warm_path": ("not_null", True)}):
        if c.get("company_id"):
            counts[c["company_id"]] = counts.get(c["company_id"], 0) + 1
    return counts


def summary(store: Store) -> dict[str, Any]:
    """Counts for CLI output."""
    total = store.count("contacts", {"source": SOURCE})
    linked = store.count("contacts", {"source": SOURCE, "company_id": ("not_null", True)})
    return {"connections": total, "linked_to_companies": linked}
