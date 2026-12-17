"""Multi-company feeds: HN "Who is hiring?", RemoteOK and Remotive.

HN posts are free text. The thread asks posters to start with `Company | Role | Location | REMOTE ...`, so we split
that header on `|`, find which parts are places (geo vocabulary) and which are role titles (family classifier),
and emit one posting per AI role. RemoteOK and Remotive require attribution: the stored `url` is always their job
page, which links back to them.
"""
from __future__ import annotations

import html
import re
from typing import Any

from .families import classify_title
from .geo import RE_ONSITE, RE_REMOTE, looks_like_location
from .http import FetchError, PoliteClient
from .models import Posting, SourceSpec
from .normalize import guess_domain, to_iso
from .text import html_to_text, one_line

# --------------------------------------------------------------------------------------------- HN
HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM_URL = "https://hn.algolia.com/api/v1/items/{id}"
HN_COMMENT_URL = "https://news.ycombinator.com/item?id={id}"
_HIRING_TITLE = re.compile(r"^\s*ask hn:\s*who is hiring\??", re.I)
_HEADER_SPLIT = re.compile(r"\s+[|•·]\s+|\s*\|\s*")
_ROLE_SPLIT = re.compile(r",|;|\s+and\s+|\s*&\s*|\s+/\s+|\s+or\s+", re.I)
_HREF = re.compile(r"""href=["']([^"']+)["']""", re.I)
_LOCATION_LINE = re.compile(r"^\s*(?:locations?|based in|office)\s*:\s*(.+)$", re.I | re.M)
_BULLET = re.compile(r"^\s*(?:[•*\-–]|\d+[.)])\s*")
MAX_ROLES_PER_COMMENT = 5


def latest_hiring_thread(http: PoliteClient) -> dict[str, Any]:
    """Newest 'Ask HN: Who is hiring? (Month Year)' story by the whoishiring account."""
    data = http.get_json(HN_SEARCH_URL, params={"tags": "story,author_whoishiring", "hitsPerPage": 10})
    for hit in data.get("hits") or []:                 # search_by_date = newest first
        if _HIRING_TITLE.search(hit.get("title") or ""):
            return hit
    raise FetchError(HN_SEARCH_URL, "no 'Who is hiring?' thread among the latest whoishiring stories")


def _company_name(part: str) -> str:
    """'Acme (YC W24) (https://acme.ai)' -> 'Acme'; keeps names like 'Acme.ai'."""
    s = re.sub(r"https?://[^\s)\]]+", " ", part)
    s = re.sub(r"\((?:yc|y combinator)[^)]*\)|\[[^\]]*\]|\(\s*\)", " ", s, flags=re.I)
    return one_line(s.strip(" -–:,"), 80)


def _company_link(text_html: str, header_part: str) -> str | None:
    """First link in the comment that points at the employer (not a job board), else a domain-looking name."""
    for raw in _HREF.findall(text_html or ""):
        url = html.unescape(raw)                 # HN encodes "/" as &#x2F; even inside href attributes
        if guess_domain(url):
            return url
    for url in re.findall(r"https?://[^\s)\]]+", header_part):
        if guess_domain(url):
            return url
    m = re.search(r"\b([a-z0-9-]+\.(?:ai|com|io|co|dev|app|tech|so|in|xyz|org|net))\b", header_part, re.I)
    return m.group(1) if m else None


def _roles_from_part(part: str, company: str, body: str) -> list[str]:
    """A header segment may hold several titles ("ML Engineer & Forward Deployed Engineer")."""
    pieces = [p.strip() for p in _ROLE_SPLIT.split(part) if p and p.strip()]
    kept = [p for p in pieces if classify_title(p, company=company, text=body).keep]
    if len(kept) >= 2:
        return kept
    if classify_title(part, company=company, text=body).keep:
        return [part.strip()]
    return kept


def _roles_from_body(body: str, company: str) -> list[str]:
    """Fallback when the header has no role: short lines / bullets in the first part of the post."""
    roles = []
    for line in body.split("\n")[1:40]:
        line = _BULLET.sub("", line).strip(" :")
        if 0 < len(line.split()) <= 10 and classify_title(line, company=company, text=body).keep:
            roles.append(line)
    return roles


def _header_parts(header: str) -> list[str]:
    """Split the first line on '|' (the thread's convention), falling back to ' - ' separators."""
    parts = [p.strip() for p in _HEADER_SPLIT.split(header) if p.strip()]
    if len(parts) < 2:
        parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", header) if p.strip()]
    return parts


def _roles_and_locations(parts: list[str], company: str, body: str) -> tuple[list[str], list[str]]:
    """Roles first ("Senior ML Engineer (Remote)" is a role whose bracket is a location hint), then places."""
    roles: list[str] = []
    locations: list[str] = []
    for p in parts:
        found = _roles_from_part(p, company, body)
        if found:
            roles += found
            locations += [f.strip() for f in re.findall(r"\(([^)]*)\)", p) if looks_like_location(f)]
        elif looks_like_location(p):
            locations.append(p)
    return roles, locations


def _remote_flag(location_parts: list[str]) -> bool | None:
    joined = " ".join(location_parts)
    if re.search(r"\b(no|not)\s+remote\b", joined, re.I):
        return False
    if RE_REMOTE.search(joined):
        return True
    if RE_ONSITE.search(joined):
        return False
    return None


def parse_hn_comment(c: dict[str, Any]) -> list[Posting]:
    """One top-level comment -> zero or more postings (one per AI role it advertises)."""
    raw = c.get("text") or ""
    if not raw or c.get("type", "comment") != "comment":
        return []
    header = html_to_text(re.split(r"(?i)<p>", raw, maxsplit=1)[0])
    body = html_to_text(raw)
    parts = _header_parts(header)
    if len(parts) < 2:
        return []
    company = _company_name(parts[0])
    if not company:
        return []
    roles, location_parts = _roles_and_locations(parts[1:], company, body)
    if not roles:
        roles = _roles_from_body(body, company)
    roles = list(dict.fromkeys(roles))[:MAX_ROLES_PER_COMMENT]
    if not location_parts:
        m = _LOCATION_LINE.search(body)
        location_parts = [one_line(m.group(1), 120)] if m else []
    location = " | ".join(location_parts) or None
    cid = str(c.get("id"))
    return [Posting(
        source_kind="hn", source_token="", external_id=cid if len(roles) == 1 else f"{cid}:{n}",
        company_name=company, title=one_line(role, 140), url=HN_COMMENT_URL.format(id=cid),
        location_text=location, remote_flag=_remote_flag(location_parts),
        posted_at=to_iso(c.get("created_at") or c.get("created_at_i")), description=body[:20_000],
        company_url=_company_link(raw, parts[0]), extra={"hn_author": c.get("author")})
        for n, role in enumerate(roles, start=1)]


def parse_hn_thread(item: dict[str, Any]) -> list[Posting]:
    """All postings in a thread (only top-level comments are job posts; replies are discussion)."""
    out = []
    for child in item.get("children") or []:
        out += parse_hn_comment(child)
    return out


def fetch_hn(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    thread = latest_hiring_thread(http)
    item = http.get_json(HN_ITEM_URL.format(id=thread["objectID"]))
    return parse_hn_thread(item)


# --------------------------------------------------------------------------------------------- RemoteOK
REMOTEOK_URL = "https://remoteok.com/api"


def _remote_location(loc: str | None) -> str:
    loc = (loc or "").strip()
    if not loc:
        return "Remote"
    return loc if re.search(r"\bremote\b", loc, re.I) else f"Remote ({loc})"


def parse_remoteok(data: list[dict[str, Any]], spec: SourceSpec) -> list[Posting]:
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or "id" not in item or "legal" in item:
            continue                     # the first element is RemoteOK's terms notice
        lo, hi = item.get("salary_min") or None, item.get("salary_max") or None
        out.append(Posting(
            source_kind="remoteok", source_token="", external_id=str(item["id"]),
            company_name=one_line(item.get("company"), 80) or "Unknown company",
            title=one_line(item.get("position"), 140),
            url=item.get("url") or f"https://remoteok.com/remote-jobs/{item['id']}",
            location_text=_remote_location(item.get("location")), remote_flag=True,
            posted_at=to_iso(item.get("date") or item.get("epoch")),
            description=html_to_text(item.get("description"))[:20_000],
            comp={"currency": "USD", "min": lo, "max": hi, "interval": "year", "source": "remoteok"} if lo or hi else None,
            company_url=item.get("apply_url"), extra={"attribution": "Remote OK"}))
    return out


def fetch_remoteok(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    return parse_remoteok(http.get_json(REMOTEOK_URL), spec)


# --------------------------------------------------------------------------------------------- Remotive
REMOTIVE_URL = "https://remotive.com/api/remote-jobs"


def parse_remotive(data: dict[str, Any], spec: SourceSpec) -> list[Posting]:
    out = []
    for j in data.get("jobs") or []:
        salary = (j.get("salary") or "").strip()
        out.append(Posting(
            source_kind="remotive", source_token="", external_id=str(j.get("id")),
            company_name=one_line(j.get("company_name"), 80) or "Unknown company",
            title=one_line(j.get("title"), 140), url=j.get("url") or "",
            location_text=_remote_location(j.get("candidate_required_location")), remote_flag=True,
            posted_at=to_iso(j.get("publication_date")), description=html_to_text(j.get("description"))[:20_000],
            comp={"summary": salary, "source": "remotive"} if salary else None,
            extra={"attribution": "Remotive"}))
    return out


def fetch_remotive(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    return parse_remotive(http.get_json(REMOTIVE_URL, params={"category": "software-dev"}), spec)


FEED_FETCHERS = {"hn": fetch_hn, "remoteok": fetch_remoteok, "remotive": fetch_remotive}
