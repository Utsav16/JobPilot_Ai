"""Resume studio: `tailor(store, settings, *, job_id, now=None) -> dict` (CONTRACTS §15, playbook tailor_resume).

Per job:
1. pick the owner's public facts by relevance to the job description (RAG + required skills + family tags) and
   order them, most relevant first within each role (roles stay newest first, projects by relevance);
2. rewrite bullets with `task="tailor"` **only from fact text**: a rewrite is kept only if it adds no number, no
   skill or tool the fact lacks, shares most of its words with the fact and the fact checker (`task="check"`)
   confirms it; otherwise the bullet is the fact's own text (always true);
3. keyword coverage: the job's skills (canonical vocabulary) present / missing on the resume. Missing ones become
   suggestions for the owner to confirm in facts.yaml, never silent claims;
4. one page, single column (the ATS-friendly renderer), HTML and a PDF through headless Edge/Chrome when one is
   installed; when the printed PDF has more than one page, the least relevant bullet is dropped and it is printed again;
5. `changes` lists every change against the base resume (facts.yaml order) in plain words;
   `checks` = {"facts": {"ok", "unsupported"}, "numbers_ok", "keywords": {"present", "missing"}, "pages", "ok", ...};
6. a `resume_versions` row (status draft, version like `2026-12-17-acme-123`) and files under `data/resumes/`.

Re-running for an unchanged job returns the existing version instead of writing a duplicate.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import ai
from ..ai.support import as_now, first, iso, local_tz
from ..ai.textutil import (content_tokens, find_skills, has_skill, iter_unique, short, support_score,
                           unsupported_numbers)
from ..apply.common import event
from ..rag.profile import Fact, Profile, load_profile
from . import pdf as pdf_mod
from .checks import check_extraction, check_truth
from .prompts import (CHECK_PROMPT_VERSION, CHECK_SCHEMA, CHECK_SYSTEM, MAX_BULLET_CHARS, TAILOR_PROMPT_VERSION,
                      TAILOR_SCHEMA, TAILOR_SYSTEM, check_prompt, tailor_prompt)
from .render import render_html, summary_text
from .select import Bullet, Role, build_sections, estimate_pages, fit_pages, ordered_skills, rank_facts

log = logging.getLogger(__name__)

FAMILIES = ("fde", "aie", "sol", "mle", "ds", "other")
MAX_PAGES = 1.0
REWRITE_MIN_SUPPORT = 0.6
REWRITE_NEW_WORDS = 0.2      # at most this share of a rewrite's content words may be absent from the fact (min. 2)
# Words that add a result or a recognition: a rewrite may use them only when the fact already does.
_SUBSTANCE = re.compile(r"\b(awards?|awarded|won|wins?|winning|winners?|prizes?|patents?|ranked|rank(ing)?|top|best|"
                        r"first|record|recogni[sz]ed|promoted|featured|keynote|published|certified|national|"
                        r"international|global|world(wide)?|millions?|billions?|revenue|profits?|saved|savings|"
                        r"doubled|tripled|led|managed|mentored|headed|founded|launched)\b", re.I)
MAX_KEYWORDS = 15
MAX_PRINTS = 4


def _slug(text: str | None, limit: int = 24) -> str:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return ("-".join(words)[:limit].strip("-")) or "company"


def job_keywords(job: dict[str, Any]) -> list[str]:
    """The job's skills in order of first mention (title first), from the shared skills vocabulary."""
    return iter_unique(find_skills(job.get("title") or "") + find_skills(job.get("description") or ""))[:MAX_KEYWORDS]


def _fact_label(fact: Fact) -> str:
    return short(fact.title or fact.text, 70)


# ------------------------------------------------------------------------------------------------- rewrites
def check_rewrite(fact: Fact, text: str) -> str | None:
    """Why a rewritten bullet is not allowed (None = allowed): new numbers, new skills, results or recognition the
    fact does not state (an award, "led", "revenue"), or more than a few words the fact does not have."""
    corpus = fact.corpus
    bad = sorted(unsupported_numbers(text, corpus))
    if bad:
        return "numbers not in the fact: " + ", ".join(bad)
    new_skills = [s for s in find_skills(text) if not has_skill(corpus, s)]
    if new_skills:
        return "skills not in the fact: " + ", ".join(new_skills)
    if support_score(text, corpus) < REWRITE_MIN_SUPPORT:
        return "too many words that are not in the fact"
    fact_words = {w.lower() for w in re.findall(r"[A-Za-z]+", corpus)}
    added = sorted({m.group(0).lower() for m in _SUBSTANCE.finditer(text)} - fact_words)
    if added:
        return "adds results or recognition the fact does not state: " + ", ".join(added)
    words = set(content_tokens(text))
    new = sorted(words - set(content_tokens(corpus)))
    if len(new) > max(2, round(REWRITE_NEW_WORDS * len(words))):
        return "adds words the fact does not have: " + ", ".join(new[:6])
    if len(text) > MAX_BULLET_CHARS + 20:
        return "too long"
    return None


def rewrite_bullets(store: Any, settings: Any, *, job: dict, company: dict, facts: list[Fact],
                    keywords: list[str]) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """({fact_id: accepted rewrite}, [{"fact_id","text","reason"} rejected]). Never raises for model trouble."""
    if not facts:
        return {}, []
    by_id = {f.id: f for f in facts}
    try:
        res = ai.call(store, settings, task="tailor", system=TAILOR_SYSTEM,
                      prompt=tailor_prompt(job=job, company=company, keywords=keywords,
                                           fact_lines=[f.prompt_line() for f in facts]),
                      schema=TAILOR_SCHEMA, max_tokens=1600, prompt_version=TAILOR_PROMPT_VERSION)
    except ai.LLMError as exc:
        log.warning("tailor: rewrite failed (%s); using the facts' own text", type(exc).__name__)
        return {}, [{"fact_id": None, "text": "", "reason": f"rewriter unavailable: {short(str(exc), 120)}"}]
    candidates: dict[str, str] = {}
    rejected: list[dict[str, Any]] = []
    for item in (res.data or {}).get("bullets") or []:
        fid, text = str(item.get("fact_id") or ""), " ".join(str(item.get("text") or "").split()).rstrip(".")
        fact = by_id.get(fid)
        if fact is None or not text or fid in candidates:
            continue
        if text.lower() == fact.text.rstrip(".").lower():
            continue
        why = check_rewrite(fact, text)
        if why:
            rejected.append({"fact_id": fid, "text": text, "reason": why})
            continue
        candidates[fid] = text
    if not candidates:
        return {}, rejected
    items = [(i, text, fid, by_id[fid].corpus) for i, (fid, text) in enumerate(candidates.items(), 1)]
    try:
        verdict = ai.call(store, settings, task="check", system=CHECK_SYSTEM, prompt=check_prompt(items),
                          schema=CHECK_SCHEMA, max_tokens=700, prompt_version=CHECK_PROMPT_VERSION)
    except ai.LLMError as exc:          # fail closed: unchecked rewrites are not used
        rejected += [{"fact_id": fid, "text": text, "reason": "fact check unavailable"} for fid, text in
                     candidates.items()]
        log.warning("tailor: fact check failed (%s); keeping the facts' own text", type(exc).__name__)
        return {}, rejected
    results = {r.get("index"): r for r in (verdict.data or {}).get("results") or []}
    accepted: dict[str, str] = {}
    for i, text, fid, _ in items:
        r = results.get(i)
        if r and r.get("supported"):
            accepted[fid] = text
        else:
            rejected.append({"fact_id": fid, "text": text,
                             "reason": "llm: " + str((r or {}).get("reason") or "not confirmed by the fact checker")})
    return accepted, rejected


# ------------------------------------------------------------------------------------------------- changes
def _base_order(profile: Profile) -> list[str]:
    return [f.id for f in profile.usable(("fact", "project"))]


def describe_changes(profile: Profile, roles: list[Role], projects: list[Bullet], rewrites: dict[str, str],
                     keywords: list[str], skills: list[tuple[str, list[str]]], dropped: list[str]) -> list[str]:
    """Every change against the base resume (facts.yaml order, original wording), in plain words."""
    base = _base_order(profile)
    changes: list[str] = []
    for role in roles:
        ids = [b.fact_id for b in role.bullets]
        base_ids = [i for i in base if i in ids]
        if ids and ids != base_ids:
            top = profile.get(ids[0])
            why = [k for k in keywords if top and has_skill(top.corpus, k)][:3]
            changes.append(f"Moved \"{_fact_label(top)}\" to the top of {role.org or role.role}" +
                           (f" (the job asks for {', '.join(why)})" if why else " (closest to the job)"))
    pids = [b.fact_id for b in projects]
    if pids and pids != [i for i in base if i in pids]:
        changes.append(f"Put the project \"{_fact_label(profile.get(pids[0]))}\" first among projects")
    for fid, text in rewrites.items():
        fact = profile.get(fid)
        if fact is not None:
            changes.append(f"Reworded \"{_fact_label(fact)}\" as \"{short(text, 110)}\" (same facts and numbers)")
    for fid in dropped:
        fact = profile.get(fid)
        if fact is not None:
            changes.append(f"Left out \"{_fact_label(fact)}\" to keep one page (least relevant to this job)")
    originals = {c.replace("_", " ").title(): list(v) for c, v in profile.skills.items()}
    for cat, values in skills:
        if list(values) == originals.get(cat, list(values)):
            continue
        moved = [v for v in values if any(has_skill(v, k) or k in v.lower() for k in keywords)]
        if moved:
            changes.append(f"Listed {', '.join(moved[:4])} first under {cat} (the job mentions them)")
    return changes


def suggestions_for(profile: Profile, missing: list[str], used: set[str]) -> list[str]:
    """What the owner could add for missing keywords; nothing here is claimed on the resume."""
    out = []
    for k in missing:
        unused = [f for f in profile.usable(("fact", "project")) if f.id not in used and has_skill(f.corpus, k)]
        if unused:
            out.append(f"The job asks for {k}: fact {unused[0].id} mentions it but did not fit; swap it in if it "
                       "matters more than what is there.")
        else:
            out.append(f"The job asks for {k}. If you really have experience with it, add a fact with evidence to "
                       "profile/facts.yaml and rebuild; it is not claimed on this resume.")
    return out


# ------------------------------------------------------------------------------------------------- main
def _apply_rewrites(roles: list[Role], projects: list[Bullet], rewrites: dict[str, str],
                    profile: Profile) -> tuple[list[Role], list[Bullet]]:
    def text_for(b: Bullet) -> str:
        if b.fact_id not in rewrites:
            return b.text
        fact = profile.get(b.fact_id)
        new = rewrites[b.fact_id] + "."
        return f"{fact.title}: {new}" if fact is not None and fact.kind == "project" and fact.title else new

    new_roles = [replace(r, bullets=[replace(b, text=text_for(b)) for b in r.bullets]) for r in roles]
    return new_roles, [replace(b, text=text_for(b)) for b in projects]


def _drop_least(roles: list[Role], projects: list[Bullet]) -> str | None:
    """Remove the least relevant bullet (one per role is kept); returns its fact id, None when nothing can go."""
    candidates = [(b.score, "p", i) for i, b in enumerate(projects)]
    candidates += [(b.score, "r", (ri, bi)) for ri, r in enumerate(roles) for bi, b in enumerate(r.bullets)
                   if len(r.bullets) > 1]
    if not candidates:
        return None
    _, where, idx = min(candidates, key=lambda c: c[0])
    if where == "p":
        return projects.pop(idx).fact_id
    return roles[idx[0]].bullets.pop(idx[1]).fact_id


def _unique_version(store: Any, stem: str) -> str:
    version, n = stem, 1
    while store.select("resume_versions", {"version": version}, limit=1):
        n += 1
        version = f"{stem}-{n}"
    return version


def tailor(store: Any, settings: Any, *, job_id: int, now: Any = None) -> dict[str, Any]:
    """Build a tailored, truthful one-page resume for one job (see module docstring)."""
    now = as_now(now)
    profile = load_profile(settings)
    job = first(store.select("jobs", {"id": int(job_id)}, limit=1))
    if job is None:
        raise ValueError(f"job {job_id} not found")
    company = (first(store.select("companies", {"id": job["company_id"]}, limit=1)) if job.get("company_id")
               else None) or {"id": job.get("company_id"), "name": job.get("company_name") or ""}
    family = job.get("family") if job.get("family") in FAMILIES else "fde"
    keywords = job_keywords(job)
    ranked = rank_facts(store, settings, profile, job, family)
    roles, projects = build_sections(ranked)
    skills = ordered_skills(profile, job)
    education = [f.text for f in profile.usable(("education",))]
    extra_lines = 2 + len(education)
    all_ids = [b.fact_id for r in roles for b in r.bullets] + [b.fact_id for b in projects]
    roles, projects, _ = fit_pages(roles, projects, len(skills), extra_lines=extra_lines, max_pages=MAX_PAGES)
    kept = {b.fact_id for r in roles for b in r.bullets} | {b.fact_id for b in projects}
    offered = [f for f, _ in ranked if f.id in kept]
    rewrites, rejected = rewrite_bullets(store, settings, job=job, company=company, facts=offered, keywords=keywords)
    roles, projects = _apply_rewrites(roles, projects, rewrites, profile)
    roles, projects, _ = fit_pages(roles, projects, len(skills), extra_lines=extra_lines, max_pages=MAX_PAGES)
    folder = Path(settings.data_dir) / "resumes"
    folder.mkdir(parents=True, exist_ok=True)
    local_day = now.astimezone(local_tz(settings)).date().isoformat()
    stem = f"{local_day}-{_slug(company.get('name') or job.get('company_name'))}-{job['id']}"
    title = f"{profile.name} — {job.get('title') or family.upper()}"
    summary = summary_text(profile)
    browser = pdf_mod.find_browser()
    html, pdf_path, pdf_pages = "", None, None
    tmp_html = folder / f"resume-{stem}.draft.html"
    for attempt in range(MAX_PRINTS):
        html = render_html(profile=profile, summary=summary, roles=roles, projects=projects, skills=skills,
                           education=education, title=title)
        if not browser:
            break
        tmp_html.write_text(html, encoding="utf-8")
        pdf_path = pdf_mod.print_pdf(tmp_html, folder / f"resume-{stem}.draft.pdf", browser=browser)
        pdf_pages = pdf_mod.pdf_pages(pdf_path)
        if pdf_pages is None or pdf_pages <= MAX_PAGES or attempt == MAX_PRINTS - 1:
            break
        if _drop_least(roles, projects) is None:
            break
    final_ids = [b.fact_id for r in roles for b in r.bullets] + [b.fact_id for b in projects]
    rewrites = {k: v for k, v in rewrites.items() if k in final_ids}
    digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
    previous = first(store.select("resume_versions", {"job_id": job["id"]}, order="id", desc=True, limit=1))
    if previous and (previous.get("checks") or {}).get("html_sha256") == digest and previous.get("html_path") \
            and Path(previous["html_path"]).is_file() and previous.get("status") != "rejected":
        tmp_html.unlink(missing_ok=True)
        (folder / f"resume-{stem}.draft.pdf").unlink(missing_ok=True)
        return _result(previous, reused=True)
    version = _unique_version(store, stem)
    html_path = folder / f"resume-{version}.html"
    html_path.write_text(html, encoding="utf-8")
    tmp_html.unlink(missing_ok=True)
    final_pdf = None
    if pdf_path is not None and Path(pdf_path).is_file():
        final_pdf = folder / f"resume-{version}.pdf"
        Path(pdf_path).replace(final_pdf)
    bullets = [b for r in roles for b in r.bullets] + list(projects)
    base_bullets = [b for b in bullets if b.fact_id not in rewrites]
    truth = check_truth(base_bullets, profile)
    unsupported = list(truth["issues"])
    numbers_ok = all(not unsupported_numbers(b.text, (profile.get(b.fact_id) or Fact("", "", "")).corpus)
                     for b in bullets)
    resume_text = " ".join([summary] + [f"{r.role} {r.org}" for r in roles] + [b.text for b in bullets]
                           + [", ".join(v) for _, v in skills] + education)
    present = [k for k in keywords if has_skill(resume_text, k)]
    missing = [k for k in keywords if k not in present]
    pages = pdf_pages if pdf_pages is not None else round(estimate_pages(roles, projects, len(skills), extra_lines), 2)
    extraction = check_extraction(html, bullets, profile, final_pdf)
    dropped = [i for i in all_ids if i not in final_ids]
    changes = describe_changes(profile, roles, projects, rewrites, keywords, skills, dropped)
    suggestions = suggestions_for(profile, missing, set(final_ids))
    checks = {
        "facts": {"ok": not unsupported, "unsupported": unsupported},
        "numbers_ok": numbers_ok,
        "keywords": {"present": present, "missing": missing},
        "pages": pages,
        "ok": bool(not unsupported and numbers_ok and pages <= MAX_PAGES and extraction["ok"]),
        "pages_source": "pdf" if pdf_pages is not None else "estimate",
        "single_column": True,
        "extraction": extraction,
        "rewrites": {"accepted": len(rewrites), "rejected": rejected[:20]},
        "pdf": {"ok": final_pdf is not None, "skipped": browser is None,
                "reason": None if final_pdf else ("no Edge/Chrome found" if browser is None else "printing failed")},
        "suggestions": suggestions,
        "html_sha256": digest,
    }
    row = store.insert("resume_versions", [{
        "job_id": job["id"], "family": family, "version": version, "html_path": str(html_path),
        "pdf_path": str(final_pdf) if final_pdf else None, "storage_path": None, "fact_ids": final_ids,
        "changes": changes, "checks": checks, "status": "draft", "created_at": iso(now)}])[0]
    event(store, "note", company_id=company.get("id"), job_id=job["id"], kind="resume_tailored",
          resume_version_id=row["id"], version=version, pages=pages, ok=checks["ok"], rewrites=len(rewrites),
          missing_keywords=missing[:10])
    log.info("resume %s for job %s: %d bullets, %d rewritten, pages=%s", version, job["id"], len(bullets),
             len(rewrites), pages)
    return _result(row, reused=False)


def _result(row: dict[str, Any], *, reused: bool) -> dict[str, Any]:
    checks = row.get("checks") or {}
    return {"resume_version_id": row["id"], "version": row["version"], "html": row.get("html_path"),
            "pdf": row.get("pdf_path"), "fact_ids": list(row.get("fact_ids") or []),
            "changes": list(row.get("changes") or []), "checks": checks,
            "suggestions": list(checks.get("suggestions") or []), "job_id": row.get("job_id"),
            "family": row.get("family"), "status": row.get("status"), "reused": reused}


__all__ = ["check_rewrite", "describe_changes", "job_keywords", "rewrite_bullets", "suggestions_for", "tailor"]
