"""Resume checks: truth, bullet quality, length, clean text extraction and the gap report."""
from __future__ import annotations

import re
from pathlib import Path

from ..ai.textutil import (SKILLS, content_tokens, find_skills, has_skill, requirement_lines, short,
                           unsupported_numbers)
from ..rag.html import html_to_text, parse_html
from ..rag.profile import Profile
from .select import Bullet, Role

ACTION_VERBS = frozenset("""built shipped led launched trained designed developed created deployed reduced cut
increased grew improved automated migrated managed delivered founded ran owned wrote published scaled saved detected
replaced implemented architected traced analysed analyzed optimised optimized evaluated integrated modelled modeled
forecasted cleaned consolidated standardised standardized mentored taught coordinated negotiated""".split())
_HOW = re.compile(r"\b(with|using|via|by|through|in|on|over|across)\b", re.I)
_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd\u200b\ufeff]")


def _source(profile: Profile, fact_id: str) -> str | None:
    f = profile.get(fact_id)
    if f is None or not f.public:
        return None
    return " ".join([f.title or "", f.text, *f.metrics])


def check_truth(bullets: list[Bullet], profile: Profile) -> dict:
    """Every bullet maps to a public fact and uses only that fact's words and numbers (trimming is allowed)."""
    issues = []
    for b in bullets:
        src = _source(profile, b.fact_id)
        if src is None:
            issues.append({"fact_id": b.fact_id, "text": b.text, "reason": "unknown or private fact id"})
            continue
        extra = sorted(set(content_tokens(b.text)) - set(content_tokens(src)))
        nums = sorted(unsupported_numbers(b.text, src))
        if extra or nums:
            issues.append({"fact_id": b.fact_id, "text": b.text,
                           "reason": "not in the fact: " + ", ".join(nums + extra)})
    return {"ok": not issues, "bullets": len(bullets), "issues": issues}


def check_bullets(bullets: list[Bullet], profile: Profile) -> dict:
    """Advisory quality check: does each bullet start with an action, include a number and say how?"""
    tools = {s.lower() for s in profile.skill_terms()}
    details, weak = [], []
    for b in bullets:
        text = b.text.split(": ", 1)[1] if ": " in b.text[:80] else b.text
        first = (re.findall(r"[A-Za-z]+", text) or [""])[0].lower()
        action = first in ACTION_VERBS or (first.endswith("ed") and len(first) > 4)
        number = bool(re.search(r"\d", text))
        how = bool(_HOW.search(text)) or any(t and t in text.lower() for t in tools) or bool(find_skills(text))
        missing = [name for name, ok in (("action", action), ("number", number), ("how", how)) if not ok]
        details.append({"fact_id": b.fact_id, "action": action, "number": number, "how": how})
        if missing:
            weak.append({"fact_id": b.fact_id, "missing": missing})
    return {"ok": not weak, "weak": weak, "details": details}


def check_extraction(html: str, bullets: list[Bullet], profile: Profile, pdf: Path | None = None) -> dict:
    """Parse the HTML the way a simple ATS would: name, email and every bullet must come out as clean text, in order."""
    text = " ".join(html_to_text(html).split())
    issues = []
    for label, value in (("name", profile.name), ("email", profile.email)):
        if value and value not in text:
            issues.append(f"{label} missing from extracted text")
    pos = 0
    for b in bullets:
        needle = " ".join(b.text.split())
        found = text.find(needle, pos)
        if found == -1:
            issues.append(f"bullet [{b.fact_id}] not extractable in order")
        else:
            pos = found + len(needle)
    if _BAD_CHARS.search(text):
        issues.append("control or replacement characters in the text")
    page = parse_html(html)
    if any(href.startswith(("javascript:", "data:")) for href, _ in page.links):
        issues.append("script or data links")
    if pdf is not None:
        head = Path(pdf).read_bytes()[:5] if Path(pdf).exists() else b""
        if head != b"%PDF-":
            issues.append("PDF file is not a valid PDF")
    return {"ok": not issues, "issues": issues, "characters": len(text)}


def gap_report(job: dict | None, profile: Profile) -> dict:
    """Requirements in the job description (skills vocabulary) with or without evidence in the owner's facts."""
    if not job:
        return {"requirements": [], "covered": {}, "missing": [], "lines": []}
    description = job.get("description") or ""
    reqs = find_skills(description)
    covered: dict[str, list[str]] = {}
    missing = []
    skills_text = ", ".join(profile.skill_terms())
    for req in reqs:
        ev = [f.id for f in profile.usable(("fact", "project", "story")) if has_skill(f.corpus, req)]
        if has_skill(skills_text, req):
            ev.append("skills")
        if ev:
            covered[req] = ev
        else:
            missing.append(req)
    lines = [short(x, 160) for x in requirement_lines(description)]
    return {"requirements": reqs, "covered": covered, "missing": missing, "lines": lines,
            "vocabulary_size": len(SKILLS)}


def all_bullets(roles: list[Role], projects: list[Bullet]) -> list[Bullet]:
    return [b for r in roles for b in r.bullets] + list(projects)
