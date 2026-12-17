"""Resumes: v1 `build` (CONTRACTS §4) and the v2 resume studio `tailor` (CONTRACTS §15, see resume/tailor.py).

`build(store, settings, *, job_id=None, family="fde", out_dir=None) -> dict` selects and orders the owner's public
facts by relevance to the job (RAG + required skills + family tags), turns each into one bullet made only of that
fact's text and metrics (trimmed, never invented), renders a single-column ATS-friendly HTML file, prints a PDF with
headless Edge/Chrome when available, and runs the checks: truth (every bullet maps to a fact id and adds no words),
bullet quality (action + number + how, advisory), length (<= 2 pages, estimated; least relevant bullets are dropped
to fit), clean text extraction, and a gap report (job requirements without evidence). Returns paths, a version id
and the checks. No LLM is needed.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from ..ai.support import first, log_event
from ..rag.profile import load_profile
from .checks import all_bullets, check_bullets, check_extraction, check_truth, gap_report
from .pdf import find_browser, print_pdf
from .render import render_html, summary_text
from .select import build_sections, fit_pages, ordered_skills, rank_facts
from .tailor import tailor

log = logging.getLogger(__name__)

FAMILIES = ("fde", "aie", "sol", "mle", "ds", "other")
MAX_PAGES = 2.0


def _summary(profile: Any) -> str:
    """Summary sentence from profile fields only (headline, years, location, work authorisation)."""
    return summary_text(profile)


def build(store: Any, settings: Any, *, job_id: int | None = None, family: str = "fde", out_dir: Any = None) -> dict:
    """Build the resume files and checks; see module docstring."""
    if family not in FAMILIES:
        raise ValueError(f"family must be one of {', '.join(FAMILIES)}")
    profile = load_profile(settings)
    job = None
    if job_id is not None:
        job = first(store.select("jobs", {"id": int(job_id)}, limit=1))
        if job is None:
            raise ValueError(f"job {job_id} not found")
    ranked = rank_facts(store, settings, profile, job, family)
    roles, projects = build_sections(ranked)
    skills = ordered_skills(profile, job)
    education = [f.text for f in profile.usable(("education",))]
    roles, projects, pages = fit_pages(roles, projects, len(skills), extra_lines=2 + len(education),
                                       max_pages=MAX_PAGES)
    title = f"{profile.name} — {(job or {}).get('title') or family.upper()}"
    html = render_html(profile=profile, summary=_summary(profile), roles=roles, projects=projects, skills=skills,
                       education=education, title=title)
    version = f"{family}-{job_id if job_id is not None else 'base'}-{hashlib.sha1(html.encode('utf-8')).hexdigest()[:8]}"
    folder = Path(out_dir) if out_dir is not None else Path(settings.data_dir) / "resumes"
    folder.mkdir(parents=True, exist_ok=True)
    html_path = folder / f"resume-{version}.html"
    html_path.write_text(html, encoding="utf-8")
    browser = find_browser()
    pdf_path = print_pdf(html_path, folder / f"resume-{version}.pdf", browser=browser) if browser else None
    bullets = all_bullets(roles, projects)
    checks = {
        "truth": check_truth(bullets, profile),
        "bullets": check_bullets(bullets, profile),
        "length": {"ok": pages <= MAX_PAGES, "pages_estimate": pages, "max_pages": MAX_PAGES},
        "extraction": check_extraction(html, bullets, profile, pdf_path),
        "gaps": gap_report(job, profile),
        "pdf": {"ok": pdf_path is not None, "skipped": browser is None,
                "reason": None if pdf_path else ("no Edge/Chrome found" if browser is None else "printing failed")},
    }
    checks["ok"] = all(checks[k]["ok"] for k in ("truth", "length", "extraction"))
    log_event(store, "note", company_id=(job or {}).get("company_id"), job_id=job_id, kind="resume_built",
              version=version, family=family, pages=pages, truth_ok=checks["truth"]["ok"],
              missing_skills=checks["gaps"]["missing"][:10])
    return {"version": version, "html": str(html_path), "pdf": str(pdf_path) if pdf_path else None,
            "checks": checks, "fact_ids": [b.fact_id for b in bullets], "job_id": job_id, "family": family}


__all__ = ["build", "find_browser", "print_pdf", "tailor"]
