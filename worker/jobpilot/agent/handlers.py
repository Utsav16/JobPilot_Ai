"""Task handlers: one per task type (`schema.ENUMS[("tasks", "type")]`), each returning a small JSON result.

Handlers call other teams' entrypoints (CONTRACTS §4, §14-§17) through lazy imports. A module or attribute that
is not installed yet raises `MissingModule`, and the runner *blocks* the task ("module jobpilot.X not available
yet") instead of failing it. Tests and the offline demo inject fakes through `TaskContext.entrypoints`
("verify.check_job" -> fn), `TaskContext.clients` and the runner's `handlers` registry.

| task | calls | stage effect |
|---|---|---|
| collect | collect.run (+ contacts.relink_contacts), then screen.run | — (discover runs after it) |
| screen | screen.run(job_ids=payload.job_ids) | — |
| verify | verify.check_job (a check < 24 h old is reused) | discovered → verified / blocked / closed (scam) |
| qualify | — (priority vs agent.auto_qualify_min_score) | verified → qualified / blocked (question) / closed |
| research | research.run(company_ids=[…]) unless a brief exists | qualified → researched |
| find_people | people.find(company_id=…) | researched → people_found |
| prepare | resume.tailor, apply.detect_ats + apply.prepare, ideas.run | → prepared → awaiting_approval |
|  | (optional), outreach.draft, notify.request_approval | |
| apply | apply.submit (approved applications only) | → applied, or blocked (needs_human/failed) |
| send | gmail.send_approved(outreach_ids=…) (approved emails only) | → outreach_sent |
| inbox | inbox.sync (+ screen.run for job-alert jobs) | — (the inbox moves stages itself) |
| followups | outreach.followups | applied / outreach_sent → following_up |
| reflect, sprint | brain.reflect.daily, brain.sprint.weekly | — |
| report | report.weekly → data/reports/weekly-<date>.md + digest | — |
| notify | notify.poll (deliver to Telegram, read the owner's answers) | via approvals |

Per-opportunity handlers either move the stage, or raise (the runner retries with backoff, then blocks the
opportunity). Tasks the owner queued from the dashboard (`payload.by = "owner"`) may re-run a step at a later
stage: the work is redone, the stage only moves where the owner's request makes sense.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import live
from . import machine, policy, queue
from . import package as pkg
from .common import (MissingModule, as_now, available, call_supported, clean_error, entrypoint, first, get_row,
                     id_of, iso, limit_error, local_tz, log_event, parse_ts, short)

FRESH_VERIFICATION = timedelta(hours=24)
NOTIFY_PRIORITY = 90
ARTIFACT_RANK = {"built": 0, "shared": 0, "scaffolded": 1, "chosen": 2, "proposed": 3}

Handler = Callable[["TaskContext", dict[str, Any]], dict[str, Any]]


class Defer(Exception):
    """Not now: put the task back until `until` without using up an attempt."""

    def __init__(self, until: datetime, reason: str) -> None:
        super().__init__(reason)
        self.until = until
        self.reason = reason


class NeedsOwner(Exception):
    """The task cannot go on without the owner: the runner blocks it with this reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class TaskContext:
    """What a handler gets besides the task: store, settings, clock, fakes/clients and entrypoint overrides."""

    store: Any
    settings: Any
    now: datetime
    offline: bool = False
    runner: str = "worker"
    clients: dict[str, Any] = field(default_factory=dict)
    injected: frozenset[str] = frozenset()
    entrypoints: Mapping[str, Callable[..., Any]] = field(default_factory=dict)

    def entry(self, module: str, attr: str) -> Callable[..., Any]:
        """Another team's function (or an injected override); MissingModule when not installed."""
        return entrypoint(module, attr, self.entrypoints)

    def has(self, module: str, attr: str) -> bool:
        return available(module, attr, self.entrypoints)

    def client(self, name: str) -> Any:
        return self.clients.get(name)

    def own_world_http(self) -> Any:
        """`http` for research.run / verify.check_job / people.find: the injected client, else None. With the fake
        LLM (offline) those modules then use their own synthetic web; live, they build a polite real client."""
        return self.clients.get("http") if "http" in self.injected else None

    def strict_http(self) -> Any:
        """`http` for code that builds a real client from None (apply.prepare): offline this is a client that
        refuses every request, so an offline run never touches the network."""
        return self.clients.get("http")


# --------------------------------------------------------------------------------------------- helpers
def _by_owner(task: dict[str, Any]) -> bool:
    return (task.get("payload") or {}).get("by") == "owner"


def _opportunity(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    if task.get("opportunity_id") is None:
        raise ValueError(f"{task.get('type')} task {task.get('id')} has no opportunity_id")
    return machine.get(ctx.store, task["opportunity_id"])


def _job(ctx: TaskContext, opp: dict[str, Any]) -> dict[str, Any]:
    job = get_row(ctx.store, "jobs", opp.get("job_id"))
    if job is None:
        raise LookupError(f"job {opp.get('job_id')} of opportunity {opp['id']} not found")
    return job


def _company_id(ctx: TaskContext, opp: dict[str, Any]) -> int:
    cid = opp.get("company_id") or _job(ctx, opp).get("company_id")
    if cid is None:
        raise ValueError(f"opportunity {opp['id']} has no company (job {opp.get('job_id')} has no company_id)")
    return int(cid)


def _move(ctx: TaskContext, opp: dict[str, Any], stage: str, reason: str) -> dict[str, Any]:
    return machine.set_stage(ctx.store, opp["id"], stage, reason=reason, now=ctx.now)


def _alert(ctx: TaskContext, text: str, opportunity_id: int | None = None) -> None:
    from .. import notify

    notify.alert(ctx.store, ctx.settings, text, opportunity_id=opportunity_id, now=ctx.now)


def _label(ctx: TaskContext, opp: dict[str, Any]) -> str:
    job = get_row(ctx.store, "jobs", opp.get("job_id")) or {}
    return f"{short(job.get('title') or 'job', 60)} @ {short(job.get('company_name') or 'company', 40)}"


def summarise(result: Any) -> Any:
    """Scalars of a dict result (lists become their length); other values as a short string."""
    if isinstance(result, dict):
        out: dict[str, Any] = {}
        for key, value in result.items():
            if isinstance(value, (bool, int, float)) or value is None:
                out[str(key)] = value
            elif isinstance(value, str):
                out[str(key)] = short(value, 160)
            elif isinstance(value, (list, tuple, set)):
                out[str(key)] = len(value)
        return out
    if isinstance(result, (list, tuple)):
        return {"count": len(result)}
    return short(result, 160) if result is not None else None


def _counts(result: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: result.get(k) for k in keys if isinstance(result, dict) and k in result}


# --------------------------------------------------------------------------------------------- collect / screen
def handle_collect(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    run_collect = ctx.entry("collect", "run")
    run_screen = ctx.entry("screen", "run")
    out: dict[str, Any] = {}
    if ctx.offline and "http" not in ctx.injected:
        out["collect"] = "skipped: offline (no network)"
    else:
        from ..contacts import relink_contacts

        result = run_collect(ctx.store, ctx.settings, http=ctx.client("http"))
        relink_contacts(ctx.store)
        out["collect"] = _counts(result, ("fetched", "kept", "new", "updated", "closed", "errors", "blocked"))
    out["screen"] = _counts(run_screen(ctx.store, ctx.settings), ("screened", "shortlisted", "filtered_out"))
    return out


def handle_screen(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    run_screen = ctx.entry("screen", "run")
    ids = (task.get("payload") or {}).get("job_ids")
    result = run_screen(ctx.store, ctx.settings, job_ids=[int(i) for i in ids] if ids else None)
    return _counts(result, ("screened", "shortlisted", "filtered_out"))


# --------------------------------------------------------------------------------------------- verify / qualify
def _verification(ctx: TaskContext, job_id: int) -> dict[str, Any] | None:
    return first(ctx.store.select("verifications", {"job_id": int(job_id)}, limit=1))


def _scam_signals(v: dict[str, Any]) -> str:
    signals = [s for s in (v.get("signals") or []) if isinstance(s, dict)]
    signals.sort(key=lambda s: float(s.get("weight") or 0))
    names = [str(s.get("signal")) for s in signals[:2] if s.get("signal")]
    return ", ".join(names) or "hard scam signals"


def handle_verify(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    opp = _opportunity(ctx, task)
    stage = opp.get("stage")
    if stage in machine.TERMINAL:
        return {"skipped": f"opportunity is {stage}"}
    owner = _by_owner(task)
    v = _verification(ctx, opp["job_id"])
    checked = parse_ts((v or {}).get("checked_at"))
    reused = v is not None and not owner and checked is not None and ctx.now - checked < FRESH_VERIFICATION
    if not reused:
        check_job = ctx.entry("verify", "check_job")
        result = call_supported(check_job, ctx.store, ctx.settings, int(opp["job_id"]), http=ctx.own_world_http(),
                                search=ctx.client("search"), now=ctx.now)
        v = _verification(ctx, opp["job_id"]) or (result if isinstance(result, dict) and result.get("verdict")
                                                  else None)
    if v is None:
        raise RuntimeError(f"verify.check_job saved no verification for job {opp['job_id']}")
    verdict = v.get("verdict")
    trust = float(v.get("score") or 0.0)
    priority = machine.refresh_priority(ctx.store, opp)
    reason = f"verdict {verdict} (trust {trust:.2f})"
    if verdict == "scam":
        if "closed" in machine.TRANSITIONS.get(stage, frozenset()):
            _move(ctx, opp, "closed", f"scam: {_scam_signals(v)}")
            _alert(ctx, f"{_label(ctx, opp)} looks like a scam ({_scam_signals(v)}); closed. Never send money, ID "
                        "documents or bank details.", opp["id"])
    elif stage == "discovered" or (stage == "blocked" and owner):
        if verdict in ("verified", "unknown"):
            _move(ctx, opp, "verified", reason)
        elif verdict == "suspicious":
            _move(ctx, opp, "blocked", f"verification suspicious (trust {trust:.0%}): you decide. To go on, "
                                       "queue qualify with override 'verification'")
        else:
            raise ValueError(f"unknown verdict {verdict!r} for job {opp['job_id']}")
    return {"verdict": verdict, "trust": trust, "priority": priority, "reused": reused,
            "stage": machine.get(ctx.store, opp["id"]).get("stage")}


def handle_qualify(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    from ..screen import effective_config

    opp = _opportunity(ctx, task)
    owner = _by_owner(task)
    stage = opp.get("stage")
    if stage == "blocked" and not owner:
        return {"skipped": "blocked: waiting for the owner"}
    if stage not in ("verified", "blocked"):
        return {"skipped": f"opportunity is {stage}"}
    priority = machine.refresh_priority(ctx.store, opp)
    score, trust, pursued = machine.job_signals(ctx.store, opp["job_id"])
    prefs, _ = effective_config(ctx.store, ctx.settings)
    floor, bar = float(prefs.min_score), float(ctx.settings.agent.auto_qualify_min_score)
    override = (task.get("payload") or {}).get("override")
    if owner:
        target, reason = "qualified", "the owner said yes" + (f" (override: {short(override, 60)})" if override else "")
    elif pursued:
        target, reason = "qualified", "the owner pursued this job"
    elif priority >= bar:
        target, reason = "qualified", f"priority {priority:.0f} ≥ {bar:.0f}"
    elif priority >= floor:
        target, reason = "blocked", (f"question: pursue this job? priority {priority:.0f} is between {floor:.0f} and "
                                     f"{bar:.0f} (match {score:.0f}, trust {(trust or 0):.0%}); answer by queueing "
                                     "qualify (yes) or closing it (no)")
    else:
        target, reason = "closed", f"priority {priority:.0f} below {floor:.0f}"
    _move(ctx, opp, target, reason)
    if target == "qualified":
        log_event(ctx.store, "qualified", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
                  opportunity_id=opp["id"], priority=priority, reason=reason)
    return {"stage": target, "priority": priority, "reason": reason}


# --------------------------------------------------------------------------------------------- research / people
def _latest_brief(ctx: TaskContext, company_id: int) -> dict[str, Any] | None:
    return first(ctx.store.select("briefs", {"company_id": company_id}, order="created_at", desc=True, limit=1))


def handle_research(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    opp = _opportunity(ctx, task)
    cid = _company_id(ctx, opp)
    brief = _latest_brief(ctx, cid)
    ran = False
    if brief is None or _by_owner(task):
        run = ctx.entry("research", "run")
        call_supported(run, ctx.store, ctx.settings, company_ids=[cid], limit=1, http=ctx.own_world_http())
        ran = True
        brief = _latest_brief(ctx, cid) or brief
    if brief is None:
        raise RuntimeError(f"research saved no brief for company {cid} (see the error events)")
    sources = len(brief.get("sources") or [])
    if opp.get("stage") == "qualified":
        _move(ctx, opp, "researched", f"brief {brief['id']} ({sources} sources)")
    return {"brief_id": brief["id"], "sources": sources, "ran": ran}


def handle_find_people(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    opp = _opportunity(ctx, task)
    cid = _company_id(ctx, opp)
    find = ctx.entry("people", "find")
    ids = call_supported(find, ctx.store, ctx.settings, company_id=cid, http=ctx.own_world_http(),
                         search=ctx.client("search"), finder=ctx.client("finder"), now=ctx.now)
    ids = [int(i) for i in (ids or []) if isinstance(i, int)]
    if opp.get("stage") == "researched":
        _move(ctx, opp, "people_found", f"{len(ids)} people found")
    return {"people": len(ids), "contact_ids": ids[:20]}


# --------------------------------------------------------------------------------------------- prepare
PREPARE_STAGES = ("people_found", "prepared")
REBUILD_STAGES = ("awaiting_approval", "blocked")


def _ideas_room(ctx: TaskContext) -> bool:
    caps = live.caps(ctx.store, ctx.settings)
    since = ctx.now - timedelta(days=7)
    week = [a for a in ctx.store.select("artifacts", {"created_at": ("gte", iso(since))})
            if (parse_ts(a.get("created_at")) or since) >= since]
    return len(week) < int(caps.get("artifacts_per_week", 5))


def _artifact(ctx: TaskContext, company_id: int) -> int | None:
    """The company's best artifact; asks ideas.run for one when there is none (optional, within the weekly cap)."""
    def best() -> int | None:
        arts = [a for a in ctx.store.select("artifacts", {"company_id": company_id})
                if a.get("status") in ARTIFACT_RANK]
        arts.sort(key=lambda a: (ARTIFACT_RANK[a["status"]], -int(a["id"])))
        return int(arts[0]["id"]) if arts else None

    found = best()
    if found is not None or not ctx.has("ideas", "run") or not _ideas_room(ctx):
        return found
    try:
        call_supported(ctx.entry("ideas", "run"), ctx.store, ctx.settings, company_ids=[company_id], limit=1)
    except Exception as exc:  # noqa: BLE001 - ideas are optional; the package is built without one
        if limit_error(exc) is not None:
            raise
        log_event(ctx.store, "error", company_id=company_id, stage="prepare.ideas",
                  error=clean_error(f"{type(exc).__name__}: {exc}"))
    return best()


def _package_messages(ctx: TaskContext, company_id: int) -> list[dict[str, Any]]:
    rows = ctx.store.select("outreach", {"company_id": company_id, "kind": "initial",
                                         "status": ("in", ["draft", "approved"])}, order="id")
    return rows


def handle_prepare(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    opp = _opportunity(ctx, task)
    stage = opp.get("stage")
    owner = _by_owner(task)
    if stage not in PREPARE_STAGES and not (owner and stage in REBUILD_STAGES):
        return {"skipped": f"opportunity is {stage}"}
    if stage == "awaiting_approval" and opp.get("approved_at"):
        return {"skipped": "the package is already approved; skip it before rebuilding"}
    job = _job(ctx, opp)
    cid = _company_id(ctx, opp)
    tailor = ctx.entry("resume", "tailor")
    detect_ats = ctx.entry("apply", "detect_ats")
    prepare_application = ctx.entry("apply", "prepare")
    draft = ctx.entry("outreach", "draft")

    resume = call_supported(tailor, ctx.store, ctx.settings, job_id=int(job["id"]), now=ctx.now)
    resume_id = id_of(resume, "resume_version_id")
    if ctx.has("apply.forms", "job_ats") and "apply.detect_ats" not in (ctx.entrypoints or {}):
        # URL + the collector's metadata (a careers-page URL can still be a Greenhouse/Lever/Ashby board job)
        ats, _info = ctx.entry("apply.forms", "job_ats")(job)
    else:
        ats, _info = detect_ats(job.get("url") or "")
    application_id = None
    if ats != "other":
        app = call_supported(prepare_application, ctx.store, ctx.settings, job_id=int(job["id"]),
                             opportunity_id=opp["id"], resume_version_id=resume_id, http=ctx.strict_http(),
                             browser=ctx.client("browser"))
        application_id = id_of(app, "application_id") or \
            (first(ctx.store.select("applications", {"job_id": int(job["id"])}, limit=1)) or {}).get("id")
    artifact_id = _artifact(ctx, cid)
    if ctx.has("outreach", "package"):
        # v2 (brain team): verified recipients only, ≤ 2 people, LinkedIn drafts for the owner; no v1
        # channel='application' placeholder rows in the package.
        made = call_supported(ctx.entry("outreach", "package"), ctx.store, ctx.settings, company_id=cid,
                              job_id=int(job["id"]), opportunity_id=opp["id"], now=ctx.now) or {}
        outreach_ids = [int(i) for i in made.get("outreach_ids") or []]
        linkedin_ids = [int(i) for i in made.get("linkedin_ids") or []]
    else:
        call_supported(draft, ctx.store, ctx.settings, company_ids=[cid], limit=1)
        messages = _package_messages(ctx, cid)
        outreach_ids = [o["id"] for o in messages if o.get("channel") != "linkedin_manual"]
        linkedin_ids = [o["id"] for o in messages if o.get("channel") == "linkedin_manual"]
    package = {"resume_version_id": resume_id, "application_id": application_id,
               "outreach_ids": outreach_ids, "linkedin_ids": linkedin_ids, "artifact_id": artifact_id}
    ctx.store.update("opportunities", {"id": opp["id"]},
                     {"package": package, "approved_at": None, "autonomy": live.autonomy(ctx.store, ctx.settings)})
    if application_id is None and not package["outreach_ids"] and not package["linkedin_ids"]:
        form = "no supported application form" if ats == "other" else "no application"
        _move(ctx, opp, "blocked", f"nothing to prepare: {form} and nobody to write to; add a contact or apply "
                                   "by hand, then queue prepare")
        return {"package": package, "stage": "blocked", "ats": ats}
    if stage != "prepared":
        opp = _move(ctx, opp, "prepared", "package rebuilt by the owner" if owner and stage in REBUILD_STAGES
                    else "package built")
    log_event(ctx.store, "prepared", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
              opportunity_id=opp["id"], ats=ats, **package)
    from .. import notify

    notify.request_approval(ctx.store, ctx.settings, opp["id"], now=ctx.now)
    _move(ctx, opp, "awaiting_approval", "approval requested")
    if ctx.client("telegram") is not None:
        queue.enqueue(ctx.store, "notify", priority=NOTIFY_PRIORITY, run_after=ctx.now)
    return {"package": package, "stage": "awaiting_approval", "ats": ats}


# --------------------------------------------------------------------------------------------- apply / send
def _after_application(ctx: TaskContext, opp: dict[str, Any] | None, app: dict[str, Any]) -> None:
    if opp is None:
        return
    opp = machine.get(ctx.store, opp["id"])
    status = app.get("status")
    if status == "submitted":
        if "applied" in machine.TRANSITIONS.get(opp.get("stage"), frozenset()):
            _move(ctx, opp, "applied", "application submitted")
    elif status in ("needs_human", "failed"):
        raw = app.get("error") or ("a CAPTCHA, login or unknown required field" if status == "needs_human"
                                   else "see the application")
        # plain words for the board and the phone; the form link is added once below (and is on the application)
        raw = re.sub(r"\s*\([^()]*https?://[^()]*\)", "", raw)
        why = short(re.sub(r"\s{2,}", " ", re.sub(r"https?://\S+", "", raw)).strip(" :("), 160)
        if opp.get("stage") not in machine.TERMINAL:
            _move(ctx, opp, "blocked", f"application {status.replace('_', ' ')}: {why}")
            _alert(ctx, f"{_label(ctx, opp)}: the application needs you ({why}). Form: {app.get('form_url') or 'n/a'}",
                   opp["id"])


def handle_apply(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    submit = ctx.entry("apply", "submit")
    payload = task.get("payload") or {}
    opp = machine.get(ctx.store, task["opportunity_id"]) if task.get("opportunity_id") is not None else None
    app_id = payload.get("application_id") or (pkg.normalize((opp or {}).get("package"))["application_id"])
    if app_id is None:
        raise ValueError(f"apply task {task.get('id')} has no application_id")
    app = get_row(ctx.store, "applications", app_id)
    if app is None:
        raise LookupError(f"application {app_id} not found")
    if opp is None and app.get("opportunity_id") is not None:
        opp = get_row(ctx.store, "opportunities", app["opportunity_id"])
    if app.get("status") == "submitted":
        _after_application(ctx, opp, app)
        return {"application_id": app["id"], "status": "submitted", "note": "already submitted"}
    if payload.get("manual") and _by_owner(task):
        # The owner submitted the form themselves (e.g. after a CAPTCHA) and says so; the agent only records it.
        if app.get("status") not in ("approved", "needs_human", "failed", "prepared"):
            return {"application_id": app["id"], "skipped": f"application is {app.get('status')}"}
        app = ctx.store.update("applications", {"id": app["id"]},
                               {"status": "submitted", "submitted_at": iso(ctx.now), "error": None,
                                "confirmation": "submitted by the owner"})[0]
        log_event(ctx.store, "applied", company_id=(opp or {}).get("company_id"), job_id=app.get("job_id"),
                  opportunity_id=(opp or {}).get("id"), application_id=app["id"], by="owner", manual=True)
        _after_application(ctx, opp, app)
        return {"application_id": app["id"], "status": "submitted", "note": "recorded: submitted by the owner"}
    if app.get("status") != "approved":
        return {"application_id": app["id"], "skipped": f"application is {app.get('status')}, not approved"}
    browser = ctx.client("browser")
    if browser is None and ctx.offline:
        raise MissingModule("apply.browser", "FakeBrowser", detail="offline runs never open a real browser")
    call_supported(submit, ctx.store, ctx.settings, application_id=int(app["id"]), browser=browser, now=ctx.now)
    app = get_row(ctx.store, "applications", app["id"]) or app
    _after_application(ctx, opp, app)
    if app.get("status") == "approved":
        raise Defer(ctx.now + timedelta(hours=1), "the application is still approved after apply.submit")
    return {"application_id": app["id"], "status": app.get("status")}


def handle_send(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    send_approved = ctx.entry("gmail", "send_approved")
    payload = task.get("payload") or {}
    opp = machine.get(ctx.store, task["opportunity_id"]) if task.get("opportunity_id") is not None else None
    ids = [int(i) for i in (payload.get("outreach_ids") or [])]
    if not ids and opp is not None:
        ids = [o["id"] for o in pkg.load(ctx.store, opp.get("package")).emails]
    rows = ctx.store.select("outreach", {"id": ("in", ids), "status": "approved", "channel": "email"}) if ids else []
    if not rows:
        return {"sent": 0, "note": "nothing approved to send"}
    gmail = ctx.client("gmail")
    if gmail is None and ctx.offline:
        raise MissingModule("gmail", "FakeGmail", detail="offline runs never use Gmail")
    if gmail is None and not ctx.settings.gmail_configured:
        raise Defer(ctx.now + timedelta(hours=6), "Gmail is not configured (GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, "
                                                  "GMAIL_REFRESH_TOKEN in .env)")
    if gmail is None and not live.switches(ctx.store, ctx.settings).get("send_enabled"):
        raise Defer(ctx.now + timedelta(hours=6), "live switch send_enabled is off (the owner turns it on)")
    result = call_supported(send_approved, ctx.store, ctx.settings, gmail=gmail, now=ctx.now,
                            outreach_ids=[r["id"] for r in rows])
    after = ctx.store.select("outreach", {"id": ("in", [r["id"] for r in rows])})
    sent = [o["id"] for o in after if o.get("status") == "sent"]
    failed = [o["id"] for o in after if o.get("status") == "failed"]
    waiting = [o["id"] for o in after if o.get("status") == "approved"]
    if opp is not None and sent:
        fresh = machine.get(ctx.store, opp["id"])
        if fresh.get("stage") == "awaiting_approval":
            _move(ctx, fresh, "outreach_sent", f"{len(sent)} email(s) sent")
    if waiting:
        decision = policy.check(ctx.store, ctx.settings, "send", now=ctx.now)
        until = decision.retry_at if (not decision.ok and decision.retry_at) else ctx.now + timedelta(hours=1)
        skipped = [s.get("reason") for s in (result or {}).get("skipped", []) if isinstance(s, dict)] \
            if isinstance(result, dict) else []
        reason = decision.reason if not decision.ok else (short(skipped[0], 160) if skipped and skipped[0]
                                                          else "approved emails are still waiting")
        raise Defer(until, f"{len(waiting)} approved email(s) not sent yet: {reason}")
    return {"sent": len(sent), "failed": len(failed), "outreach_ids": [r["id"] for r in rows]}


# --------------------------------------------------------------------------------------------- inbox / follow-ups
def handle_inbox(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    sync = ctx.entry("inbox", "sync")
    gmail, owned = ctx.client("gmail"), False
    if gmail is None:
        if ctx.offline:
            raise MissingModule("gmail", "FakeGmail", detail="offline runs never use Gmail")
        if not ctx.settings.gmail_configured:
            return {"skipped": "Gmail not configured"}
        gmail, owned = ctx.entry("gmail", "GmailClient")(ctx.settings), True
    try:
        result = sync(ctx.store, ctx.settings, gmail=gmail, now=ctx.now)
    finally:
        if owned and hasattr(gmail, "close"):
            gmail.close()
    out: dict[str, Any] = {"inbox": summarise(result)}
    if ctx.store.count("jobs", {"status": "new"}):              # job-alert emails become new jobs: screen them
        out["screen"] = _counts(ctx.entry("screen", "run")(ctx.store, ctx.settings),
                                ("screened", "shortlisted", "filtered_out"))
    return out


def _opportunity_for(ctx: TaskContext, row: dict[str, Any]) -> dict[str, Any] | None:
    if row.get("job_id") is not None:
        found = first(ctx.store.select("opportunities", {"job_id": int(row["job_id"])}, limit=1))
        if found is not None:
            return found
    if row.get("company_id") is not None:
        rows = ctx.store.select("opportunities", {"company_id": int(row["company_id"]),
                                                  "stage": ("in", list(machine.EXECUTED))}, order="id", desc=True)
        return first(rows)
    return None


def handle_followups(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    followups = ctx.entry("outreach", "followups")
    ids = [int(i) for i in (followups(ctx.store, ctx.settings, now=ctx.now) or [])]
    moved: list[int] = []
    rows = ctx.store.select("outreach", {"id": ("in", ids)}) if ids else []
    for row in rows:
        opp = _opportunity_for(ctx, row)
        if opp is not None and opp.get("stage") in ("applied", "outreach_sent") and opp["id"] not in moved:
            _move(ctx, opp, "following_up", f"follow-up drafted (outreach {row['id']})")
            moved.append(opp["id"])
    if ids:
        _alert(ctx, f"{len(ids)} follow-up draft(s) to review in the dashboard (follow-ups always need you).")
    return {"drafted": len(ids), "opportunities": moved}


# --------------------------------------------------------------------------------------------- brain / report / notify
def handle_reflect(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    result = call_supported(ctx.entry("brain.reflect", "daily"), ctx.store, ctx.settings, now=ctx.now)
    return {"reflection": summarise(result)}


def handle_sprint(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    result = call_supported(ctx.entry("brain.sprint", "weekly"), ctx.store, ctx.settings, now=ctx.now)
    return {"sprint": summarise(result)}


def _report_digest(store: Any) -> str:
    def stage(name: str) -> int:
        return store.count("opportunities", {"stage": name})
    waiting = store.count("opportunities", {"stage": "awaiting_approval", "approved_at": ("is", None)})
    return (f"applied {stage('applied')}, emailed {stage('outreach_sent')}, following up {stage('following_up')}, "
            f"interviewing {stage('interviewing')}, offers {stage('offer')}; {waiting} package(s) waiting for you.")


def handle_report(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    from .. import notify

    markdown = ctx.entry("report", "weekly")(ctx.store, ctx.settings, now=ctx.now)
    day = ctx.now.astimezone(local_tz(ctx.settings)).date().isoformat()
    path = Path(ctx.settings.data_dir) / "reports" / f"weekly-{day}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    notify.digest(ctx.store, ctx.settings, f"Weekly report {day}", _report_digest(ctx.store), path=str(path),
                  now=ctx.now)
    log_event(ctx.store, "note", kind="weekly_report", path=str(path), chars=len(markdown))
    return {"path": str(path), "chars": len(markdown)}


def handle_notify(ctx: TaskContext, task: dict[str, Any]) -> dict[str, Any]:
    from .. import notify

    telegram = ctx.client("telegram")
    if telegram is None:
        return {"skipped": "telegram not configured"}
    return notify.poll(ctx.store, ctx.settings, telegram=telegram, now=ctx.now)


# --------------------------------------------------------------------------------------------- registry
HANDLERS: dict[str, Handler] = {
    "collect": handle_collect, "screen": handle_screen, "verify": handle_verify, "qualify": handle_qualify,
    "research": handle_research, "find_people": handle_find_people, "prepare": handle_prepare,
    "apply": handle_apply, "send": handle_send, "inbox": handle_inbox, "followups": handle_followups,
    "reflect": handle_reflect, "sprint": handle_sprint, "notify": handle_notify, "report": handle_report,
}

# Entry points each default handler needs before it can run (checked before the task runs, and again each cycle
# for tasks blocked because a module was missing).
REQUIRES: dict[str, tuple[tuple[str, str], ...]] = {
    "collect": (("collect", "run"), ("screen", "run")),
    "screen": (("screen", "run"),),
    "verify": (("verify", "check_job"),),
    "qualify": (),
    "research": (("research", "run"),),
    "find_people": (("people", "find"),),
    "prepare": (("resume", "tailor"), ("apply", "detect_ats"), ("apply", "prepare"), ("outreach", "draft")),
    "apply": (("apply", "submit"),),
    "send": (("gmail", "send_approved"),),
    "inbox": (("inbox", "sync"),),
    "followups": (("outreach", "followups"),),
    "reflect": (("brain.reflect", "daily"),),
    "sprint": (("brain.sprint", "weekly"),),
    "notify": (),
    "report": (("report", "weekly"),),
}


def missing(ctx: TaskContext, task_type: str, registry: Mapping[str, Handler] | None = None) -> MissingModule | None:
    """The first entrypoint a default handler needs that is not installed (None for injected handlers)."""
    handler = (registry or HANDLERS).get(task_type)
    if handler is None or handler is not HANDLERS.get(task_type):
        return None
    for module, attr in REQUIRES.get(task_type, ()):
        if not ctx.has(module, attr):
            return MissingModule(module, attr)
    return None


__all__ = ["Defer", "HANDLERS", "Handler", "NeedsOwner", "REQUIRES", "TaskContext", "missing", "summarise"]
