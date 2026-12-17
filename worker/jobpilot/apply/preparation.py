"""`prepare(store, settings, *, job_id, opportunity_id=None, resume_version_id=None, http=None, browser=None) -> dict`.

Builds (or rebuilds) the job's `applications` row (CONTRACTS §15): the form's fields, each with its answer, the fact
ids behind it and its source; the cover letter (only when the form requires one); and the checks. The row is
`prepared` when every required field has a true answer, otherwise `needs_human` with the reason in `error` (an
unknown required question, a CAPTCHA seen on the form, a form that could not be read without a browser).

Rules that keep approvals meaningful:
* a submitted, submitting or withdrawn application is never touched;
* an approved application keeps its approval only if the rebuilt content is identical; otherwise it goes back to
  `prepared` (the owner approves the new content);
* a closed posting gives a `failed` row (event `application_failed`); a form that may not be read (robots.txt) gives
  `needs_human`; network trouble raises FormUnavailable so the runtime can retry the task.
"""
from __future__ import annotations

import logging
from typing import Any

from ..ai.support import first, iso, utcnow
from ..ai.textutil import iter_unique, short
from ..rag.profile import load_profile
from .answering import AnswerContext, answer_field
from .answers import load_answers
from .common import event
from .forms import FormUnavailable, fetch_form, job_ats

log = logging.getLogger(__name__)

FROZEN = ("submitting", "submitted", "withdrawn")
CONTENT_KEYS = ("form_url", "fields", "cover_letter", "resume_version_id")


def _resume_version(store: Any, job_id: int, resume_version_id: int | None) -> dict | None:
    if resume_version_id is not None:
        row = first(store.select("resume_versions", {"id": int(resume_version_id)}, limit=1))
        if row is None:
            raise ValueError(f"resume version {resume_version_id} not found")
        return row
    rows = [r for r in store.select("resume_versions", {"job_id": job_id}, order="id", desc=True)
            if r.get("status") != "rejected"]
    return rows[0] if rows else None


def _content(row: dict[str, Any]) -> dict[str, Any]:
    fields = [{k: f.get(k) for k in ("name", "label", "answer", "fact_ids", "source")} for f in row.get("fields") or []]
    return {"form_url": row.get("form_url"), "fields": fields, "cover_letter": row.get("cover_letter"),
            "resume_version_id": row.get("resume_version_id")}


def _blocker_reason(blockers: list[str]) -> str:
    return (f"the form has {', '.join(blockers)}; the agent never gets past that. Apply by hand (the answers are "
            "prepared) or retry once it is gone")


def _summary(row: dict[str, Any], **extra: Any) -> dict[str, Any]:
    fields = row.get("fields") or []
    checks = row.get("checks") or {}
    return {"application_id": row.get("id"), "status": row.get("status"), "ats": row.get("ats"),
            "form_url": row.get("form_url"), "fields": len(fields),
            "answered": sum(1 for f in fields if f.get("answer") not in (None, "", [])),
            "unknown_required": list(checks.get("unknown_required") or []), "checks_ok": bool(checks.get("ok")),
            "error": row.get("error"), **extra}


def prepare(store: Any, settings: Any, *, job_id: int, opportunity_id: int | None = None,
            resume_version_id: int | None = None, http: Any = None, browser: Any = None) -> dict[str, Any]:
    """Upsert the job's application (see module docstring). Returns a summary with `application_id` and `status`."""
    job = first(store.select("jobs", {"id": int(job_id)}, limit=1))
    if job is None:
        raise ValueError(f"job {job_id} not found")
    company = (first(store.select("companies", {"id": job["company_id"]}, limit=1)) if job.get("company_id")
               else None) or {"id": job.get("company_id"), "name": job.get("company_name") or ""}
    if opportunity_id is None:
        opp = first(store.select("opportunities", {"job_id": job["id"]}, limit=1))
        opportunity_id = opp["id"] if opp else None
    existing = first(store.select("applications", {"job_id": job["id"]}, limit=1))
    if existing and existing.get("status") in FROZEN:
        return _summary(existing, unchanged=True, note=f"application is {existing['status']}; not rebuilt")
    answers = load_answers(settings)
    profile = load_profile(settings)
    resume = _resume_version(store, job["id"], resume_version_id)
    now = iso(utcnow())
    base = {"job_id": job["id"], "opportunity_id": opportunity_id, "resume_version_id": (resume or {}).get("id"),
            "updated_at": now}
    try:
        form = fetch_form(settings, job, http=http, browser=browser)
    except FormUnavailable as exc:
        if not exc.permanent:
            raise
        closed = exc.status in (404, 410) or "closed" in str(exc)
        status = "failed" if closed else "needs_human"
        ats, _ = job_ats(job)
        row = store.upsert("applications", [{**base, "ats": ats, "form_url": job.get("url") or "", "fields": [],
                                             "checks": {"ok": False, "form": {"known": False, "error": str(exc)}},
                                             "status": status, "error": short(str(exc), 300)}])[0]
        kind = "application_failed" if closed else "needs_human"
        event(store, kind, company_id=company.get("id"), job_id=job["id"], application_id=row["id"],
              stage="prepare", reason=short(str(exc), 300), form_url=row["form_url"])
        return _summary(row)
    ctx = AnswerContext(store=store, settings=settings, job=job, company=company, answers=answers, profile=profile,
                        brief=_latest_brief(store, company.get("id")), resume=resume,
                        offline=form.get("source") == "offline")
    fields = [answer_field(ctx, f) for f in form["fields"]]
    cover = next((f.get("cover_letter_text") or f.get("answer") for f in fields
                  if f.get("key") == "cover_letter" and f.get("answer")), None)
    unknown = [f["label"] or f["name"] for f in fields if f.get("needs_human")]
    unsupported = [u for f in fields for u in ((f.get("checks") or {}).get("facts") or {}).get("unsupported", [])]
    problems: list[str] = []
    if unknown:
        problems.append("needs your answer: " + "; ".join(short(u, 80) for u in unknown[:6]))
    if not form["known"]:
        problems.append("the form could not be read (" + "; ".join(form.get("notes") or ["no fields"]) + ")")
    if form.get("blockers"):
        problems.append(_blocker_reason(form["blockers"]))
    checks = {
        "ok": not problems,
        "unknown_required": unknown,
        "facts": {"ok": not unsupported, "unsupported": unsupported},
        "form": {"known": form["known"], "source": form["source"], "fields": len(fields), "notes": form.get("notes")},
        "blockers": form.get("blockers") or [],
        "resume": {"resume_version_id": (resume or {}).get("id"), "pdf": bool((resume or {}).get("pdf_path")),
                   "status": (resume or {}).get("status")},
        "review": iter_unique(f["review"] for f in fields if f.get("review")),
        "required": sum(1 for f in fields if f.get("required")),
        "answered": sum(1 for f in fields if f.get("answer") not in (None, "", [])),
        "ai_answers": sum(1 for f in fields if f.get("source") in ("ai:answer", "offline:facts")),
    }
    status = "prepared" if not problems else "needs_human"
    row: dict[str, Any] = {**base, "ats": form["ats"], "form_url": form["form_url"] or job.get("url") or "",
                           "fields": fields, "cover_letter": cover, "checks": checks, "status": status,
                           "error": short(" | ".join(problems), 500) if problems else None}
    note = None
    if existing and existing.get("status") == "approved":
        if _content(existing) == _content(row) and status == "prepared":
            row["status"] = "approved"
        else:
            note = "the application changed after it was approved; it needs a new approval"
    stored = store.upsert("applications", [row])[0]
    event(store, "note", company_id=company.get("id"), job_id=job["id"], kind="application_prepared",
          application_id=stored["id"], status=stored["status"], ats=stored["ats"], fields=len(fields),
          unknown_required=len(unknown), ai_answers=checks["ai_answers"], reapproval_needed=bool(note))
    if status == "needs_human":
        event(store, "needs_human", company_id=company.get("id"), job_id=job["id"], application_id=stored["id"],
              stage="prepare", reason=stored["error"], form_url=stored["form_url"])
    log.info("application %s for job %s: %s (%d fields, %d unknown)", stored["id"], job["id"], stored["status"],
             len(fields), len(unknown))
    return _summary(stored, note=note)


def _latest_brief(store: Any, company_id: int | None) -> dict | None:
    if company_id is None:
        return None
    rows = store.select("briefs", {"company_id": company_id}, order="id", desc=True, limit=1)
    return rows[0] if rows else None


__all__ = ["prepare"]
