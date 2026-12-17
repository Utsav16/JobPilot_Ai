"""Is a posting on the company's own applicant-tracking-system board? (signal `ats_official`)

A board belongs to the company when it is listed for that company in the owner's sources (the `sources` table or
`config/sources.yaml`: "curated"), or when the board token clearly is the company's name or domain label
("acme" for Acme Freight, "mistral.ai" for Mistral AI). Scammers cannot post on a company's own Greenhouse, Lever
or Ashby board, so a curated board is the strongest single sign that a posting is real.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import yaml

from ..collect.models import ATS_KINDS
from ..collect.normalize import company_key
from ..collect.sources import load_sources_file

log = logging.getLogger(__name__)

PATH_HOSTS: dict[str, str] = {
    "boards.greenhouse.io": "greenhouse", "job-boards.greenhouse.io": "greenhouse",
    "boards.eu.greenhouse.io": "greenhouse", "job-boards.eu.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever", "jobs.eu.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "apply.workable.com": "workable",
    "jobs.smartrecruiters.com": "smartrecruiters", "careers.smartrecruiters.com": "smartrecruiters",
    "jobs.jobvite.com": "jobvite",
}
SUBDOMAIN_HOSTS: dict[str, str] = {
    "workable.com": "workable", "recruitee.com": "recruitee", "breezy.hr": "breezy", "bamboohr.com": "bamboohr",
    "teamtailor.com": "teamtailor", "applytojob.com": "jazzhr", "myworkdayjobs.com": "workday",
    "personio.de": "personio", "personio.com": "personio", "freshteam.com": "freshteam",
    "zohorecruit.com": "zohorecruit", "keka.com": "keka", "rippling-ats.com": "rippling",
}
_NOT_TOKENS = {"www", "apply", "jobs", "job", "careers", "app", "api", "embed", "boards", "job-boards", "en", "us",
               "eu", "o", "j", "p"}
_SUFFIXES = ("technologies", "software", "careers", "labs", "jobs", "team", "tech", "inc", "app", "hq", "ai", "io",
             "co")


@dataclass(frozen=True)
class Board:
    """An ATS board: which system, the board token (company slug) and the job id when the URL has one."""
    ats: str
    token: str
    job_id: str | None = None


def parse_ats_url(url: str | None) -> Board | None:
    """Board for a job URL on a known ATS host, else None."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return None
    seg = [unquote(s) for s in parts.path.split("/") if s]
    ats = PATH_HOSTS.get(host)
    if ats == "greenhouse" and seg[:2] == ["embed", "job_app"]:
        q = parse_qs(parts.query)
        token = (q.get("for") or [""])[0]
        return Board(ats, token, (q.get("token") or [None])[0]) if token else None
    if ats:
        if not seg or seg[0].lower() in _NOT_TOKENS:
            return None
        token, rest = seg[0], seg[1:]
        if ats == "greenhouse":
            job = rest[1] if len(rest) >= 2 and rest[0] == "jobs" else None
        elif ats == "workable":
            job = rest[1] if len(rest) >= 2 and rest[0] == "j" else None
        elif ats == "jobvite":
            job = rest[1] if len(rest) >= 2 and rest[0] == "job" else None
        elif ats == "smartrecruiters":
            job = rest[0].split("-", 1)[0] if rest else None
        else:
            job = rest[0] if rest else None
        return Board(ats, token, job)
    for suffix, name in SUBDOMAIN_HOSTS.items():
        if host.endswith("." + suffix):
            label = host[: -len(suffix) - 1].split(".")[0]
            if label and label not in _NOT_TOKENS:
                return Board(name, label, None)
    return None


def is_ats_host(host: str | None) -> bool:
    h = (host or "").lower()
    return h in PATH_HOSTS or any(h.endswith("." + s) or h == s for s in SUBDOMAIN_HOSTS)


def _squash(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _variants(text: str) -> set[str]:
    base = _squash(text)
    out = {base} if base else set()
    for suffix in _SUFFIXES:
        if base.endswith(suffix) and len(base) - len(suffix) >= 3:
            out.add(base[: -len(suffix)])
    return out


def token_matches(token: str, company_name: str | None, domain: str | None = None) -> bool:
    """Does a board token name this company? Equal after squashing, or one a prefix (>= 4 chars) of the other."""
    names = _variants(company_key(company_name)) | (_variants(domain.split(".")[0]) if domain else set())
    for a in _variants(token):
        for b in names:
            if a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))):
                return True
    return False


@lru_cache(maxsize=8)
def _yaml_boards(path: str, mtime: float) -> tuple[tuple[str, str, str], ...]:
    try:
        boards, _ = load_sources_file(Path(path))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        log.warning("verify: cannot read %s (%s); using the sources table only", path, type(exc).__name__)
        return ()
    return tuple((b.kind, b.token.lower(), company_key(b.company_name)) for b in boards if b.company_name)


def curated_boards(store: Any, settings: Any) -> dict[tuple[str, str], set[str]]:
    """(ats kind, token) -> company keys the owner listed it for (sources table + sources.yaml)."""
    out: dict[tuple[str, str], set[str]] = {}
    for r in store.select("sources", {"kind": ("in", list(ATS_KINDS))}):
        if r.get("token") and r.get("company_name"):
            out.setdefault((r["kind"], str(r["token"]).lower()), set()).add(company_key(r["company_name"]))
    path = Path(getattr(settings, "sources_path", "") or "")
    if path.is_file():
        for kind, token, key in _yaml_boards(str(path), path.stat().st_mtime):
            out.setdefault((kind, token), set()).add(key)
    return out


__all__ = ["Board", "curated_boards", "is_ats_host", "parse_ats_url", "token_matches"]
