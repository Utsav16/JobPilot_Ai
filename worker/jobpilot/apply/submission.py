"""`submit(store, settings, *, application_id, browser=None, now=None, dry_run=None) -> dict` (CONTRACTS §12, §15).

Safety, in order:
1. Only an `approved` application is submitted (anything else is returned untouched). A tailored resume it uploads
   must be approved too. `caps.applications_per_day` (live.caps) is a hard limit.
2. The row is claimed with a compare-and-set (`approved` -> `submitting`) so two runners can never submit twice; a
   run that died mid-way leaves `submitting`, which a later call turns into `needs_human` (check before retrying).
3. A real browser (`browser.real`, default PlaywrightBrowser) obeys the live switch: unless
   `live.switches(...)["submit_enabled"]` is true it fills the form, screenshots it and never clicks the final
   submit; the application becomes `needs_human` with `error='dry run: filled, not submitted'`. `dry_run=True`
   forces that for any browser; `dry_run=False` cannot override the switch. Fakes ignore the switch.
   A real browser opens the form only if robots.txt allows it.
4. CAPTCHA (reCAPTCHA, hCaptcha, Turnstile), a login wall or an email verification-code step -> `needs_human` with
   the reason; nothing is solved, no account is created, no emailed code is used. A required field without an
   approved answer -> `needs_human`. A submit click without a confirmation -> `needs_human` (never retried blindly).
5. Success -> `submitted` (confirmation text, screenshot, submitted_at), opportunity stage `applied`
   (machine.set_stage), jobs.status `applied`, event `applied`. A failure before the click (posting closed, the
   page broke) -> `failed` + event `application_failed`. Each needs_human logs a `needs_human` event with the form
   link and the screenshot (the runtime turns that into a notification).
"""
from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

from .. import live
from ..ai.support import as_now, first, iso, local_day_start, parse_ts, select_since
from ..ai.textutil import short
from ..collect.http import ensure_client
from .browser import BrowserError, BrowserUnavailable, FillOutcome, PlaywrightBrowser
from .common import event, set_stage
from .forms import robots_allows

log = logging.getLogger(__name__)

DRY_RUN_ERROR = "dry run: filled, not submitted"
STALE_SUBMITTING = timedelta(minutes=30)


def screenshot_dir(settings: Any) -> Path:
    """`settings.apply.screenshot_dir`; relative paths live inside settings.data_dir ('data/screenshots' -> <data_dir>/screenshots)."""
    raw = Path(settings.apply.screenshot_dir)
    if raw.is_absolute():
        return raw
    parts = raw.parts
    if parts and parts[0] == "data":
        raw = Path(*parts[1:]) if len(parts) > 1 else Path()
    return Path(settings.data_dir) / raw


def _result(app: dict[str, Any], **kw: Any) -> dict[str, Any]:
    base = {"application_id": app.get("id"), "status": app.get("status"), "submitted": False, "dry_run": False,
            "reason": None, "confirmation": None, "screenshot_path": app.get("screenshot_path"),
            "form_url": app.get("form_url"), "missing": [], "blockers": [], "problems": []}
    base.update(kw)
    return base


def _plan(store: Any, app: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """(fill plan from the approved answers, reasons the application cannot be submitted as approved)."""
    plan: list[dict[str, Any]] = []
    problems: list[str] = []
    for f in app.get("fields") or []:
        answer = f.get("answer")
        if answer in (None, "", []):
            if f.get("required"):
                problems.append(f"no approved answer for required field {f.get('label') or f.get('name')!r}")
            continue
        if f.get("type") == "file" and not Path(str(answer)).is_file():
            problems.append(f"the file for {f.get('label') or f.get('name')!r} is missing")
            continue
        source = str(f.get("source") or "")
        if source.startswith("resume_versions:"):
            rv_id = source.split(":", 1)[1]
            rv = first(store.select("resume_versions", {"id": int(rv_id)}, limit=1)) if rv_id.isdigit() else None
            if rv is None or rv.get("status") != "approved":
                problems.append(f"the tailored resume (version {rv_id}) is not approved")
                continue
        plan.append({"name": f.get("name"), "label": f.get("label"), "type": f.get("type"),
                     "required": bool(f.get("required")), "options": f.get("options") or [], "value": answer,
                     "key": f.get("key")})
    return plan, problems


def _submitted_today(store: Any, settings: Any, now: Any) -> int:
    start = local_day_start(settings, now)
    return len(select_since(store, "applications", "submitted_at", start, where={"status": "submitted"}))


def _finish(store: Any, app: dict[str, Any], status: str, now: Any, **values: Any) -> dict[str, Any]:
    stamp = iso(as_now(now))
    updated = store.update("applications", {"id": app["id"], "status": "submitting"},
                           {"status": status, "updated_at": stamp, **values})
    return updated[0] if updated else {**app, "status": status, **values}


def _needs_human(store: Any, app: dict[str, Any], job: dict[str, Any], reason: str, now: Any, *,
                 outcome: FillOutcome | None = None, dry: bool = False) -> dict[str, Any]:
    shot = (outcome.screenshot_path if outcome else None) or app.get("screenshot_path")
    row = _finish(store, app, "needs_human", now, error=short(reason, 500), screenshot_path=shot)
    event(store, "needs_human", company_id=job.get("company_id"), job_id=job.get("id"), application_id=app["id"],
          opportunity_id=app.get("opportunity_id"), stage="submit", reason=short(reason, 300), dry_run=dry,
          form_url=app.get("form_url"), screenshot_path=shot)
    return _result(row, dry_run=dry, reason=reason, screenshot_path=shot,
                   missing=list(outcome.missing_required) if outcome else [],
                   blockers=list(outcome.blockers) if outcome else [],
                   problems=list(outcome.problems) if outcome else [])


def _failed(store: Any, app: dict[str, Any], job: dict[str, Any], error: str, now: Any, *,
            outcome: FillOutcome | None = None) -> dict[str, Any]:
    shot = outcome.screenshot_path if outcome else None
    row = _finish(store, app, "failed", now, error=short(error, 500), **({"screenshot_path": shot} if shot else {}))
    event(store, "application_failed", company_id=job.get("company_id"), job_id=job.get("id"),
          application_id=app["id"], opportunity_id=app.get("opportunity_id"), stage="submit",
          error=short(error, 300), form_url=app.get("form_url"))
    return _result(row, reason=error, problems=list(outcome.problems) if outcome else [])


def _applied(store: Any, settings: Any, app: dict[str, Any], job: dict[str, Any], outcome: FillOutcome,
             now: Any) -> dict[str, Any]:
    stamp = iso(as_now(now))
    shot = outcome.after_screenshot_path or outcome.screenshot_path
    row = _finish(store, app, "submitted", now, submitted_at=stamp, error=None, screenshot_path=shot,
                  confirmation=short(outcome.confirmation or "", 500))
    store.update("jobs", {"id": job["id"]}, {"status": "applied"})
    stage_error = None
    if app.get("opportunity_id"):
        try:
            set_stage(store, int(app["opportunity_id"]), "applied", reason=f"application {app['id']} submitted",
                      now=now)
        except (ValueError, RuntimeError, LookupError) as exc:   # refused/concurrent move: reported, not fatal
            stage_error = short(str(exc), 200)
            event(store, "error", company_id=job.get("company_id"), job_id=job.get("id"), stage="apply.stage",
                  application_id=app["id"], error=stage_error)
    event(store, "applied", company_id=job.get("company_id"), job_id=job.get("id"), application_id=app["id"],
          opportunity_id=app.get("opportunity_id"), ats=app.get("ats"), form_url=app.get("form_url"),
          confirmation=short(outcome.confirmation or "", 200), screenshot_path=shot)
    log.info("application %s submitted", app["id"])
    return _result(row, submitted=True, confirmation=outcome.confirmation, screenshot_path=shot,
                   problems=list(outcome.problems), stage_error=stage_error)


def submit(store: Any, settings: Any, *, application_id: int, browser: Any = None, now: Any = None,
           dry_run: bool | None = None) -> dict[str, Any]:
    """Submit one approved application (see module docstring). Returns a summary; raises only for setup problems
    (unknown id, Playwright/Edge unavailable: the row is then released back to `approved`)."""
    now = as_now(now)
    app = first(store.select("applications", {"id": int(application_id)}, limit=1))
    if app is None:
        raise ValueError(f"application {application_id} not found")
    job = first(store.select("jobs", {"id": app["job_id"]}, limit=1)) or {"id": app["job_id"]}
    if app.get("status") == "submitting":
        started = parse_ts(app.get("updated_at"))
        if started is not None and now - started < STALE_SUBMITTING:
            return _result(app, reason="another run is submitting this application right now")
        return _needs_human(store, app, job, "interrupted: a submit attempt never recorded its result. Check the "
                                             "ATS and your inbox before approving it again.", now)
    if app.get("status") != "approved":
        return _result(app, reason=f"application is {app.get('status')}, not approved; nothing was submitted")
    cap = int(live.caps(store, settings).get("applications_per_day") or 0)
    done = _submitted_today(store, settings, now)
    if done >= cap:
        return _result(app, reason=f"daily application cap reached ({done}/{cap} today)")
    own = browser is None
    browser = browser if browser is not None else PlaywrightBrowser(settings)
    real = bool(getattr(browser, "real", True))     # unknown browsers count as real (fail safe)
    dry = bool(dry_run) or (real and not live.switches(store, settings).get("submit_enabled", False))
    claimed = store.update("applications", {"id": app["id"], "status": "approved"},
                           {"status": "submitting", "updated_at": iso(now), "error": None})
    if not claimed:
        return _result(app, reason="the application changed while submitting started; nothing was submitted")
    app = claimed[0]
    try:
        plan, problems = _plan(store, app)
        if problems:
            return _needs_human(store, app, job, "; ".join(problems), now)
        form_url = app.get("form_url") or job.get("url") or ""
        if real:
            client, owned = ensure_client(None, settings)
            try:
                ok, why = robots_allows(client, form_url)
            finally:
                if owned:
                    client.close()
            if not ok:
                return _needs_human(store, app, job, f"{why}; apply by hand with the prepared answers", now)
        folder = screenshot_dir(settings)
        shot = folder / f"application-{app['id']}-{as_now(now).strftime('%Y%m%dT%H%M%S')}.png"
        try:
            outcome = browser.fill_form(form_url, plan, submit=not dry, screenshot_path=shot)
        except BrowserUnavailable:
            store.update("applications", {"id": app["id"], "status": "submitting"},
                         {"status": "approved", "updated_at": iso(now)})
            raise
        except BrowserError as exc:
            return _failed(store, app, job, str(exc), now)
        if outcome.blockers:
            return _needs_human(store, app, job, "a person must take over: " + ", ".join(outcome.blockers) +
                                f" (open {form_url})", now, outcome=outcome, dry=dry)
        if outcome.closed and not outcome.submitted:
            return _failed(store, app, job, f"the posting looks closed: {outcome.closed!r}", now, outcome=outcome)
        if outcome.missing_required:
            return _needs_human(store, app, job, "the form asks for fields that have no approved answer: " +
                                "; ".join(short(m, 80) for m in outcome.missing_required[:6]) +
                                ". Run prepare again and approve the new answers.", now, outcome=outcome, dry=dry)
        if dry:
            return _needs_human(store, app, job, DRY_RUN_ERROR, now, outcome=outcome, dry=True)
        if not outcome.submitted:
            return _needs_human(store, app, job, "the form was filled but not submitted: " +
                                ("; ".join(outcome.problems) or "no submit button"), now, outcome=outcome)
        if outcome.confirmation:
            return _applied(store, settings, app, job, outcome, now)
        reason = ("clicked submit but saw no confirmation" +
                  (f" (the form shows: {'; '.join(outcome.errors[:3])})" if outcome.errors else "") +
                  ". Check the screenshot and your inbox before retrying.")
        return _needs_human(store, app, job, reason, now, outcome=outcome)
    except Exception:
        current = first(store.select("applications", {"id": app["id"]}, limit=1)) or {}
        if current.get("status") == "submitting":
            _finish(store, app, "needs_human", now, error="interrupted by an unexpected error during submit; check "
                                                           "the ATS and your inbox before approving it again")
        raise
    finally:
        if own:
            browser.close()


__all__ = ["DRY_RUN_ERROR", "screenshot_dir", "submit"]
