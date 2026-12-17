"""The daily run: collect → screen → research → ideas → drafts → follow-ups → inbox → learn (Sundays).

AI-layer and Gmail functions are imported lazily with `optional()`: a module that is not installed yet makes its
step "skipped: not installed" instead of failing the run, so the core pipeline works while other teams' modules
land. A module that exists but fails to import or raises is an error (bugs must stay visible). One failing step
never stops the others. Caps from `settings.caps` bound the LLM-heavy steps; when the AI layer raises
`BudgetExceeded`, the remaining LLM steps are skipped for the day.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import events
from .collect.normalize import iso, utcnow
from .store.base import Store

NOT_INSTALLED = "skipped: not installed"
LLM_STEPS = {"research", "ideas", "draft", "followups", "inbox"}


def optional(module: str, attr: str) -> Callable[..., Any] | None:
    """`jobpilot.<module>.<attr>` if that module is installed, else None (missing attribute counts as missing)."""
    name = f"jobpilot.{module}"
    if name in sys.modules:
        mod = sys.modules[name]
        return getattr(mod, attr, None) if mod is not None else None
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    return getattr(importlib.import_module(name), attr, None)


def offline_settings(settings: Any) -> Any:
    """Copy of settings forced to the fake LLM and hash embeddings (no API calls); v2: the fake web-search
    provider and the fake email finder too, so search/verify/people code never calls Brave, Tavily or Hunter."""
    update: dict[str, Any] = {"llm": settings.llm.model_copy(update={"provider": "fake"}),
                              "embed": settings.embed.model_copy(update={"provider": "hash"})}
    if hasattr(settings, "search"):
        update["search"] = settings.search.model_copy(update={"provider": "fake"})
    if hasattr(settings, "people"):
        update["people"] = settings.people.model_copy(update={"email_finder": "fake"})
    return settings.model_copy(update=update)


def local_time(settings: Any, now: datetime) -> datetime:
    """`now` in the owner's timezone (falls back to UTC when the zone name is unknown)."""
    try:
        return now.astimezone(ZoneInfo(settings.timezone))
    except ZoneInfoNotFoundError:
        return now.astimezone(timezone.utc)


@dataclass
class StepResult:
    status: str                 # ok | skipped | error
    detail: str                 # one line for humans
    data: Any = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Context:
    store: Store
    settings: Any
    now: datetime
    offline: bool
    http: Any = None
    gmail: Any = None
    budget_hit: bool = False
    notes: list[str] = field(default_factory=list)


def run_step(name: str, fn: Callable[[Context], StepResult], ctx: Context) -> StepResult:
    """Run one step; errors become an `error` event + result instead of stopping the pipeline."""
    if ctx.budget_hit and name in LLM_STEPS:
        return StepResult("skipped", "skipped: today's LLM budget is used up")
    try:
        return fn(ctx)
    except Exception as exc:  # noqa: BLE001 - isolation between steps is the point; logged below
        if type(exc).__name__ == "BudgetExceeded":
            ctx.budget_hit = True
            return StepResult("skipped", f"skipped: today's LLM budget is used up ({exc})")
        message = f"{type(exc).__name__}: {exc}"
        events.log(ctx.store, "error", stage=name, error=message[:500])
        return StepResult("error", f"error: {message[:200]}")


# --------------------------------------------------------------------------------------------- targets
def _unique(ids: list[int | None]) -> list[int]:
    return [i for i in dict.fromkeys(ids) if i is not None]


def pursued_company_ids(store: Store) -> list[int]:
    return _unique([j.get("company_id") for j in store.select("jobs", {"status": "pursuing"}, order="id")])


def top_match_company_ids(store: Store, limit: int = 50) -> list[int]:
    """Companies of the best undecided shortlisted matches, best first."""
    matches = store.select("matches", {"decided": ("is", None)}, order="score", desc=True, limit=limit)
    jobs = {j["id"]: j for j in store.select("jobs", {"id": ("in", [m["job_id"] for m in matches]),
                                                      "status": "shortlisted"})} if matches else {}
    return _unique([jobs[m["job_id"]].get("company_id") for m in matches if m["job_id"] in jobs])


def research_targets(store: Store, limit: int) -> list[int]:
    briefed = {b["company_id"] for b in store.select("briefs")}
    return [c for c in _unique(pursued_company_ids(store) + top_match_company_ids(store)) if c not in briefed][:limit]


def ideas_targets(store: Store, limit: int) -> list[int]:
    has_ideas = {a["company_id"] for a in store.select("artifacts", {"status": ("neq", "dropped")})}
    return [c for c in pursued_company_ids(store) if c not in has_ideas][:limit]


def draft_targets(store: Store, limit: int) -> list[int]:
    started = {o["company_id"] for o in store.select("outreach", {"kind": "initial",
                                                                  "status": ("in", ["draft", "approved", "sent"])})}
    return [c for c in pursued_company_ids(store) if c not in started][:limit]


# --------------------------------------------------------------------------------------------- steps
def _missing(module: str) -> StepResult:
    return StepResult("skipped", f"{NOT_INSTALLED} (jobpilot.{module})")


def _step_collect(ctx: Context) -> StepResult:
    from . import collect
    from .contacts import relink_contacts

    r = collect.run(ctx.store, ctx.settings, http=ctx.http)
    relink_contacts(ctx.store)
    detail = f"{r['new']} new, {r['updated']} updated, {r['closed']} closed ({len(r['sources'])} sources)"
    failed = [k for k, s in r["sources"].items() if s["status"] == "error"]
    if failed:
        detail += f"; {len(failed)} failed: {', '.join(failed[:5])}"
    if r["blocked"]:
        detail += f"; {r['blocked']} blocked by robots.txt"
    return StepResult("ok", detail, {k: v for k, v in r.items() if k != "sources"})


def _step_screen(ctx: Context) -> StepResult:
    from . import screen

    r = screen.run(ctx.store, ctx.settings)
    return StepResult("ok", f"{r['shortlisted']} shortlisted, {r['filtered_out']} filtered out "
                            f"of {r['screened']} new", r)


def _step_research(ctx: Context) -> StepResult:
    fn = optional("research", "run")
    if fn is None:
        return _missing("research")
    cap = ctx.settings.caps.research_per_day
    targets = research_targets(ctx.store, cap)
    if not targets:
        return StepResult("skipped", "skipped: nothing new to research")
    ids = fn(ctx.store, ctx.settings, company_ids=targets, limit=cap, http=ctx.http)
    return StepResult("ok", f"{len(ids)} companies researched", list(ids))


def _step_ideas(ctx: Context) -> StepResult:
    fn = optional("ideas", "run")
    if fn is None:
        return _missing("ideas")
    cap = ctx.settings.caps.ideas_per_day
    targets = ideas_targets(ctx.store, cap)
    if not targets:
        return StepResult("skipped", "skipped: no pursued company without ideas")
    ids = fn(ctx.store, ctx.settings, company_ids=targets, limit=cap)
    return StepResult("ok", f"{len(ids)} artifact ideas proposed", list(ids))


def _step_draft(ctx: Context) -> StepResult:
    fn = optional("outreach", "draft")
    if fn is None:
        return _missing("outreach")
    cap = ctx.settings.caps.drafts_per_day
    targets = draft_targets(ctx.store, cap)
    if not targets:
        return StepResult("skipped", "skipped: no pursued company waiting for a first draft")
    ids = fn(ctx.store, ctx.settings, company_ids=targets, limit=cap)
    return StepResult("ok", f"{len(ids)} drafts waiting for approval", list(ids))


def _step_followups(ctx: Context) -> StepResult:
    fn = optional("outreach", "followups")
    if fn is None:
        return _missing("outreach")
    ids = fn(ctx.store, ctx.settings, now=ctx.now)
    return StepResult("ok", f"{len(ids)} follow-ups drafted", list(ids))


def gmail_for(ctx: Context) -> tuple[Any, str | None]:
    """(gmail client, reason it is unavailable): FakeGmail offline, GmailClient when configured."""
    if ctx.gmail is not None:
        return ctx.gmail, None
    if ctx.offline:
        fake = optional("gmail", "FakeGmail")
        return (fake(), None) if fake else (None, f"{NOT_INSTALLED} (jobpilot.gmail)")
    if not ctx.settings.gmail_configured:
        return None, "skipped: Gmail not configured"
    client = optional("gmail", "GmailClient")
    return (client(ctx.settings), None) if client else (None, f"{NOT_INSTALLED} (jobpilot.gmail)")


def summarise(result: Any) -> str:
    if isinstance(result, dict):
        parts = [f"{k}: {v}" for k, v in result.items() if isinstance(v, (int, float, str)) and not isinstance(v, bool)]
        return ", ".join(parts)[:160] or "done"
    return str(result)[:160]


def _step_inbox(ctx: Context) -> StepResult:
    fn = optional("inbox", "sync")
    if fn is None:
        return _missing("inbox")
    gmail, why = gmail_for(ctx)
    if gmail is None:
        return StepResult("skipped", why or "skipped")
    result = fn(ctx.store, ctx.settings, gmail=gmail, now=ctx.now)
    return StepResult("ok", summarise(result), result)


def _step_learn(ctx: Context) -> StepResult:
    if local_time(ctx.settings, ctx.now).weekday() != 6:
        return StepResult("skipped", "skipped: runs on Sundays")
    fn = optional("learn", "update")
    if fn is None:
        return _missing("learn")
    result = fn(ctx.store, ctx.settings)
    return StepResult("ok", summarise(result), result)


STEPS: list[tuple[str, Callable[[Context], StepResult]]] = [
    ("collect", _step_collect), ("screen", _step_screen), ("research", _step_research), ("ideas", _step_ideas),
    ("draft", _step_draft), ("followups", _step_followups), ("inbox", _step_inbox), ("learn", _step_learn),
]


# --------------------------------------------------------------------------------------------- digest
def top_matches(store: Store, n: int = 5) -> list[dict[str, Any]]:
    """Best undecided shortlisted matches with their job and company names."""
    matches = store.select("matches", {"decided": ("is", None)}, order="score", desc=True, limit=n * 3)
    if not matches:
        return []
    jobs = {j["id"]: j for j in store.select("jobs", {"id": ("in", [m["job_id"] for m in matches]),
                                                      "status": "shortlisted"})}
    return [{"score": m["score"], "title": jobs[m["job_id"]]["title"], "company": jobs[m["job_id"]]["company_name"],
             "location": jobs[m["job_id"]].get("location_text"), "job_id": m["job_id"]}
            for m in matches if m["job_id"] in jobs][:n]


def digest(store: Store, settings: Any, steps: dict[str, StepResult], now: datetime) -> str:
    day = local_time(settings, now).strftime("%a %d %b %Y")
    lines = [f"JobPilot daily - {day}"]
    lines += [f"- {name}: {r.detail}" for name, r in steps.items()]
    top = top_matches(store)
    if top:
        lines.append("Top matches:")
        lines += [f"  {t['score']:.0f}  {t['title']} @ {t['company']} ({t['location'] or 'location n/a'})" for t in top]
    drafts = store.count("outreach", {"status": "draft"})
    replies = store.count("messages", {"direction": "in", "handled": False})
    if drafts or replies:
        lines.append(f"Waiting for you: {drafts} draft(s) to review, {replies} unhandled repl(ies).")
    return "\n".join(lines)


def run(store: Store, settings: Any, *, offline: bool = False, now: datetime | None = None, http: Any = None,
        gmail: Any = None) -> dict[str, Any]:
    """Run every step once. `http`/`gmail` let the demo and tests inject fakes; see module docstring."""
    now = now or utcnow()
    ctx_http = http
    live_http = None
    if offline:
        settings = offline_settings(settings)
        if http is None:                      # research etc. get a client that refuses the network
            from .collect.http import offline_http
            ctx_http = offline_http()
    elif http is None:
        # live: always the real web. Without a client, research falls back to its synthetic offline web when the
        # LLM is the fake one (no API key yet), which would invent facts about real companies.
        import httpx

        ctx_http = live_http = httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0))
    ctx = Context(store=store, settings=settings, now=now, offline=offline, http=ctx_http, gmail=gmail)
    started = utcnow()
    results: dict[str, StepResult] = {}
    try:
        for name, fn in STEPS:
            if name == "collect" and offline and http is None:
                results[name] = StepResult("skipped", "skipped: offline (no network)")
                continue
            results[name] = run_step(name, fn, ctx)
    finally:
        if ctx_http is not http:              # we created the offline client, so we close it
            ctx_http.close()
    text = digest(store, settings, results, now)
    events.log(store, "note", kind="daily_digest", digest=text,
               steps={k: v.status for k, v in results.items()})
    return {"started_at": iso(started), "finished_at": iso(utcnow()), "offline": offline,
            "ok": not any(r.status == "error" for r in results.values()),
            "steps": {k: v.as_dict() for k, v in results.items()}, "digest": text}
