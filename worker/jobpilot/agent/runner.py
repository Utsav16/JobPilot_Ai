"""The always-on runner (CONTRACTS §13): `run_cycle` once, or `run_forever` every `agent.cycle_minutes`.

One cycle:
1. refuse to run without `brain/constitution.md` (its SHA-256 goes into the run's stats);
2. write an `agent_runs` row (kind `cycle`); stop at once when the kill switch is on (`live.agent_enabled`);
3. re-queue tasks that were blocked only because a module was missing and is now installed;
4. schedule periodic tasks from the task history (idempotent): collect every 6 h (then screen), inbox every
   15 min, notify every cycle, followups daily (09:00 local), reflect daily (22:00 local), sprint weekly
   (Sunday 18:00 local), report weekly (Monday 08:00 local). A periodic task whose module is not installed is
   not scheduled (it would only be blocked again);
5. `machine.discover`, then `machine.advance` for every opportunity in the pipeline;
6. claim and run ready tasks until none are left or `max_tasks`: the policy (kill switch, caps, quiet hours) is
   checked first and a task that may not run now is deferred; a finished per-opportunity task advances its
   opportunity at once, so one cycle can take a job from verify to an approval request;
7. finish the `agent_runs` row and write a `heartbeat` row (every cycle, also when idle or stopped).

Errors in a task -> `queue.fail` (retry with backoff) + event `task_failed` (no secrets or email bodies); the last
failed attempt blocks the opportunity and alerts the owner. `BudgetExceeded` defers the task to the next local day.
`clients` injects fakes ({"http","gmail","browser","search","finder","telegram"}); `offline=True` means the fake
LLM, FakeGmail, FakeBrowser, a fake search client and FakeTelegram, and an HTTP client that refuses the network.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import Counter
from pathlib import Path
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .. import live
from ..daily import offline_settings, optional
from . import handlers as h
from . import machine, policy, queue
from .common import (MISSING_MARK, MISSING_PREFIX, as_now, available, clean_error, entrypoint, get_row, iso,
                     limit_error, local_tz, log_event, next_local_midnight, parse_ts, short, utcnow)

log = logging.getLogger("jobpilot.agent")

PERIODIC_PRIORITY: dict[str, int] = {"notify": 90, "inbox": 80, "followups": 50, "collect": 40, "report": 30,
                                     "reflect": 20, "sprint": 20}
MONDAY, SUNDAY = 0, 6
SLEEP_STEP_S = 1.0
DB_CHECK_EVERY_S = 30.0
TELEGRAM_WAIT_S = 20


# --------------------------------------------------------------------------------------------- schedule
@dataclass(frozen=True)
class Every:
    """Due when the last run is at least `interval` old (or there was none)."""
    interval: timedelta

    def due(self, last: datetime | None, now: datetime, settings: Any) -> bool:
        return last is None or now - last >= self.interval


@dataclass(frozen=True)
class At:
    """Due once per slot: daily at hh:mm local time, or weekly on `weekday` (0 = Monday) at hh:mm.

    A slot missed while the agent was off runs at the next cycle (once)."""
    hour: int
    minute: int = 0
    weekday: int | None = None

    def slot(self, now: datetime, settings: Any) -> datetime:
        local = now.astimezone(local_tz(settings))
        slot = local.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if self.weekday is None:
            if slot > local:
                slot -= timedelta(days=1)
        else:
            slot -= timedelta(days=(local.weekday() - self.weekday) % 7)
            if slot > local:
                slot -= timedelta(days=7)
        return slot

    def due(self, last: datetime | None, now: datetime, settings: Any) -> bool:
        return last is None or last < self.slot(now, settings)


class EveryCycle:
    def due(self, last: datetime | None, now: datetime, settings: Any) -> bool:
        return True


PERIODIC: dict[str, Any] = {
    "notify": EveryCycle(),
    "inbox": Every(timedelta(minutes=15)),
    "collect": Every(timedelta(hours=6)),
    "followups": At(9, 0),
    "reflect": At(22, 0),
    "sprint": At(18, 0, weekday=SUNDAY),
    "report": At(8, 0, weekday=MONDAY),
}


def _last_run(store: Any, task_type: str) -> datetime | None:
    rows = store.select("tasks", {"type": task_type, "opportunity_id": ("is", None)}, order="run_after", desc=True,
                        limit=1)
    return parse_ts(rows[0].get("run_after")) if rows else None


def schedule_periodic(ctx: h.TaskContext, registry: Mapping[str, h.Handler]) -> dict[str, str]:
    """Queue the periodic tasks that are due; returns {type: "queued" | why not}."""
    out: dict[str, str] = {}
    for task_type, rule in PERIODIC.items():
        if task_type not in registry:
            continue
        gap = h.missing(ctx, task_type, registry)
        if gap is not None:
            out[task_type] = str(gap)
            continue
        if task_type == "notify" and ctx.client("telegram") is None:
            out[task_type] = "telegram not configured"
            continue
        if task_type == "inbox" and ctx.client("gmail") is None and not ctx.settings.gmail_configured:
            out[task_type] = "Gmail not configured"
            continue
        if queue.open_task(ctx.store, task_type) is not None:
            out[task_type] = "already queued"
            continue
        if not rule.due(_last_run(ctx.store, task_type), ctx.now, ctx.settings):
            continue
        queue.enqueue(ctx.store, task_type, priority=PERIODIC_PRIORITY.get(task_type, 50), run_after=ctx.now)
        out[task_type] = "queued"
    return out


def resume_unblocked(ctx: h.TaskContext, registry: Mapping[str, h.Handler]) -> list[int]:
    """Tasks blocked because a module was missing go back to the queue once that module is installed."""
    resumed: list[int] = []
    for task in ctx.store.select("tasks", {"status": "blocked", "error": ("ilike", MISSING_PREFIX + "%")}):
        error = str(task.get("error") or "")
        if MISSING_MARK not in error or h.missing(ctx, task["type"], registry) is not None:
            continue
        opp = get_row(ctx.store, "opportunities", task.get("opportunity_id"))
        if task.get("opportunity_id") is not None and (opp is None or opp.get("stage") in machine.TERMINAL):
            queue.cancel(ctx.store, task["id"], "the opportunity is closed")
            continue
        needed = _needed_entrypoint(error)
        if needed is not None and not available(*needed, ctx.entrypoints):
            continue
        if needed is not None and needed[0] == "apply.browser" and ctx.client("browser") is None:
            continue
        rows = ctx.store.update("tasks", {"id": task["id"], "status": "blocked"},
                                {"status": "queued", "run_after": iso(ctx.now), "error": None,
                                 "attempts": max(int(task.get("attempts") or 0) - 1, 0)})
        if rows:
            resumed.append(int(task["id"]))
    return resumed


def _needed_entrypoint(error: str) -> tuple[str, str] | None:
    """('verify', 'check_job') from "module jobpilot.verify not available yet (needs jobpilot.verify.check_job)"."""
    marker = "(needs jobpilot."
    if marker not in error:
        return None
    dotted = error.split(marker, 1)[1].split(")", 1)[0]
    module, _, attr = dotted.rpartition(".")
    return (module, attr) if module and attr else None


# --------------------------------------------------------------------------------------------- clients
def build_clients(settings: Any, *, offline: bool, clients: Mapping[str, Any] | None = None,
                  entrypoints: Mapping[str, Callable[..., Any] | None] | None = None
                  ) -> tuple[dict[str, Any], frozenset[str], list[Any]]:
    """(clients, names the caller injected, clients we created and must close). Offline fakes come from
    `gmail.FakeGmail` and `apply.browser.FakeBrowser` (or their overrides in `entrypoints`)."""
    from ..notify import telegram_configured
    from ..notify.telegram import FakeTelegram, TelegramClient

    overrides = entrypoints or {}

    def factory(module: str, attr: str) -> Any:
        key = f"{module}.{attr}"
        return overrides[key] if key in overrides else optional_safe(module, attr)

    given = dict(clients or {})
    out = dict(given)
    owned: list[Any] = []
    for name in ("http", "gmail", "browser", "search", "finder", "telegram"):
        out.setdefault(name, None)
    if offline:
        if "http" not in given:
            from ..collect.http import offline_http

            out["http"] = offline_http()
            owned.append(out["http"])
        if "gmail" not in given:
            fake = factory("gmail", "FakeGmail")
            out["gmail"] = fake(me=settings.sender_email or "me@example.com") if fake else None
        if "telegram" not in given:
            out["telegram"] = FakeTelegram(chat_id=settings.telegram_chat_id or "1001")
        if "browser" not in given:
            out["browser"] = _construct(factory("apply.browser", "FakeBrowser"), "apply.browser.FakeBrowser")
        # search / finder stay None: with offline settings (search.provider and people.email_finder 'fake') the
        # research team's modules pick their fakes themselves.
    elif "telegram" not in given and telegram_configured(settings):
        out["telegram"] = TelegramClient(settings)
        owned.append(out["telegram"])
    injected = set(given)
    if not offline and "http" not in given:
        # A live run always reads the real web, whatever the LLM provider. Without a client, research, verify and
        # people fall back to their synthetic offline web when the LLM is the fake one (no API key yet), which
        # would invent "facts" about real companies. Each module still applies robots.txt, its user agent and the
        # 1 request/second per host limit on this client.
        import httpx

        out["http"] = httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0))
        owned.append(out["http"])
        injected.add("http")
    return out, frozenset(injected), owned


def optional_safe(module: str, attr: str) -> Any:
    """`daily.optional`, but an import error (e.g. Playwright not installed) counts as missing."""
    try:
        return optional(module, attr)
    except ImportError as exc:
        log.info("jobpilot.%s cannot be imported: %s", module, exc)
        return None


def _construct(factory: Any, name: str) -> Any:
    if factory is None:
        return None
    try:
        return factory()
    except TypeError as exc:
        log.warning("%s() could not be created without arguments: %s", name, exc)
        return None


def _close(owned: list[Any]) -> None:
    for client in owned:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:  # noqa: BLE001 - closing must never hide the cycle's own result
                log.warning("closing %s failed: %s", type(client).__name__, exc)


# --------------------------------------------------------------------------------------------- constitution
def constitution(settings: Any, entrypoints: Mapping[str, Callable[..., Any] | None] | None = None
                 ) -> tuple[str | None, str | None]:
    """(sha256, None) or (None, why the agent refuses to run). Uses brain.constitution.load when installed (it also
    checks that the file has numbered rules); otherwise hashes the file itself."""
    path = Path(settings.brain_dir) / "constitution.md"
    if not path.is_file():
        return None, f"{path} is missing: the agent refuses to run without its constitution"
    overrides = entrypoints or {}
    loader = overrides["brain.constitution.load"] if "brain.constitution.load" in overrides else \
        optional_safe("brain.constitution", "load")
    if loader is not None:
        try:
            loaded = loader(settings)
        except Exception as exc:  # noqa: BLE001 - any failure to load the rules means: do not run
            return None, f"{path} could not be loaded, so the agent refuses to run ({type(exc).__name__}: " \
                         f"{short(exc, 160)})"
        sha = getattr(loaded, "sha256", None) or (loaded.get("sha256") if isinstance(loaded, dict) else None)
        if sha:
            return str(sha), None
    try:
        data = path.read_bytes()
    except OSError as exc:
        return None, f"{path} cannot be read ({type(exc).__name__}), so the agent refuses to run"
    if not data.strip():
        return None, f"{path} is empty: the agent refuses to run without its constitution"
    return hashlib.sha256(data).hexdigest(), None


# --------------------------------------------------------------------------------------------- one task
def _run_task(ctx: h.TaskContext, task: dict[str, Any], registry: Mapping[str, h.Handler]) -> str:
    """Run one claimed task; returns its outcome: done | retry | failed | blocked | deferred | stopped."""
    store, settings = ctx.store, ctx.settings
    task_type = task["type"]
    handler = registry.get(task_type)
    if handler is None:
        queue.block(store, task["id"], f"no handler for task type {task_type}")
        return "blocked"
    gap = h.missing(ctx, task_type, registry)
    if gap is not None:
        queue.block(store, task["id"], str(gap))
        return "blocked"
    decision = policy.check(store, settings, task_type, now=ctx.now)
    if not decision.ok:
        # stopped: ready again as soon as the owner turns the agent back on; otherwise when the limit lifts
        until = decision.retry_at or (ctx.now if decision.kind == "stopped" else ctx.now + timedelta(hours=1))
        queue.defer(store, task["id"], until=until, reason=decision.reason)
        return "stopped" if decision.kind == "stopped" else "deferred"
    try:
        result = handler(ctx, task)
    except h.MissingModule as exc:
        queue.block(store, task["id"], str(exc))
        return "blocked"
    except h.Defer as exc:
        queue.defer(store, task["id"], until=exc.until, reason=exc.reason)
        return "deferred"
    except h.NeedsOwner as exc:
        queue.block(store, task["id"], exc.reason)
        return "blocked"
    except Exception as exc:  # noqa: BLE001 - every task failure is recorded and retried; the cycle goes on
        limit = limit_error(exc)
        if limit is not None:
            what = "today's LLM budget is used up" if limit == "BudgetExceeded" else "a daily cap was reached"
            queue.defer(store, task["id"], until=next_local_midnight(settings, ctx.now),
                        reason=f"{what} ({clean_error(exc, 120)})")
            return "deferred"
        return _failed(ctx, task, exc)
    queue.complete(store, task["id"], result if isinstance(result, dict) else {"result": result})
    return "done"


def _failed(ctx: h.TaskContext, task: dict[str, Any], exc: Exception) -> str:
    store = ctx.store
    error = clean_error(f"{type(exc).__name__}: {exc}")
    log.warning("task %s (%s) failed: %s", task["id"], task["type"], error)
    queue.fail(store, task["id"], error, now=ctx.now)
    fresh = queue.get(store, task["id"])
    final = fresh.get("status") == "failed"
    opp = get_row(store, "opportunities", task.get("opportunity_id"))
    log_event(store, "task_failed", company_id=(opp or {}).get("company_id"), job_id=(opp or {}).get("job_id"),
              task_id=task["id"], task_type=task["type"], attempt=int(fresh.get("attempts") or 0),
              max_attempts=int(fresh.get("max_attempts") or queue.DEFAULT_MAX_ATTEMPTS), final=final, error=error)
    if final and opp is not None and "blocked" in machine.TRANSITIONS.get(opp.get("stage"), frozenset()):
        reason = f"{task['type']} failed {int(fresh.get('attempts') or 0)} time(s): {short(error, 160)}"
        try:
            machine.set_stage(store, opp["id"], "blocked", reason=reason, now=ctx.now)
            h._alert(ctx, f"{h._label(ctx, opp)}: {reason}", opp["id"])
        except (machine.InvalidTransition, machine.ConcurrentChange) as err:
            log.warning("could not block opportunity %s: %s", opp["id"], err)
    return "failed" if final else "retry"


def _advance(ctx: h.TaskContext, opportunity_ids: list[int], stats: dict[str, Any]) -> None:
    for opp_id in opportunity_ids:
        try:
            queued = machine.advance(ctx.store, ctx.settings, opp_id, now=ctx.now)
        except Exception as exc:  # noqa: BLE001 - one broken opportunity must not stop the others
            error = clean_error(f"{type(exc).__name__}: {exc}")
            log.warning("advance %s failed: %s", opp_id, error)
            log_event(ctx.store, "error", stage="advance", opportunity_id=opp_id, error=error)
            stats["advance_errors"] += 1
            continue
        if queued:
            for task_type in queued.split(","):
                stats["queued"][task_type] += 1


# --------------------------------------------------------------------------------------------- the cycle
def _queue_snapshot(store: Any) -> dict[str, int]:
    return {s: store.count("tasks", {"status": s}) for s in ("queued", "running", "blocked")}


def _heartbeat(store: Any, runner: str, now: datetime, *, ok: bool, summary: str, run_id: int | None,
               sha: str | None, enabled: bool) -> None:
    stats = {"cycle_run_id": run_id, "agent_enabled": enabled, "constitution_sha256": sha,
             **_queue_snapshot(store),
             "awaiting_approval": store.count("opportunities", {"stage": "awaiting_approval"})}
    store.insert("agent_runs", [{"kind": "heartbeat", "runner": runner, "started_at": iso(now),
                                 "finished_at": iso(now), "ok": ok, "summary": short(summary, 300), "stats": stats}])


def _summary(stats: dict[str, Any]) -> str:
    outcomes = stats["outcomes"]
    ran = sum(outcomes.values())
    parts = [f"{ran} task(s)" + (": " + ", ".join(f"{n} {k}" for k, n in sorted(outcomes.items())) if ran else "")]
    if stats["discovered"]:
        parts.append(f"{len(stats['discovered'])} new opportunit{'y' if len(stats['discovered']) == 1 else 'ies'}")
    if stats["resumed"]:
        parts.append(f"{len(stats['resumed'])} task(s) unblocked")
    if stats.get("stopped"):
        parts.append(f"stopped: {stats['stopped']}")
    elif stats.get("max_tasks_reached"):
        parts.append("max_tasks reached (more next cycle)")
    return "; ".join(parts)


def run_cycle(store: Any, settings: Any, *, offline: bool = False, now: datetime | str | None = None,
              max_tasks: int = 50, runner: str | None = None, clients: dict[str, Any] | None = None,
              handlers: Mapping[str, h.Handler] | None = None,
              entrypoints: Mapping[str, Callable[..., Any]] | None = None) -> dict[str, Any]:
    """One cycle (see module docstring). Returns {"run_id","ok","stopped","refused","summary","stats"}.

    `now` pins the clock (tests, the demo). `handlers` overrides handlers by task type and `entrypoints` overrides
    other teams' functions ("verify.check_job" -> fn), so tests do not depend on other teams' modules."""
    fixed = as_now(now) if now is not None else None

    def clock() -> datetime:
        return fixed if fixed is not None else utcnow()

    runner = runner or settings.agent.runner_name
    if offline:
        settings = offline_settings(settings)
    registry: dict[str, h.Handler] = {**h.HANDLERS, **dict(handlers or {})}
    started = clock()
    stats: dict[str, Any] = {"offline": offline, "constitution_sha256": None, "resumed": [], "scheduled": {},
                             "discovered": [], "queued": Counter(), "outcomes": Counter(), "by_type": {},
                             "advance_errors": 0, "stopped": None, "max_tasks_reached": False}
    sha, refusal = constitution(settings, entrypoints)
    stats["constitution_sha256"] = sha
    run = store.insert("agent_runs", [{"kind": "cycle", "runner": runner, "started_at": iso(started),
                                       "stats": {"offline": offline, "constitution_sha256": sha}}])[0]
    result: dict[str, Any] = {"run_id": run["id"], "ok": True, "stopped": False, "refused": False}

    def finish(ok: bool, summary: str, error: str | None = None) -> dict[str, Any]:
        end = clock()
        plain = {**stats, "queued": dict(stats["queued"]), "outcomes": dict(stats["outcomes"]),
                 "finished_at": iso(end)}
        store.update("agent_runs", {"id": run["id"]},
                     {"finished_at": iso(end), "ok": ok, "summary": short(summary, 300), "stats": plain,
                      "error": error})
        _heartbeat(store, runner, end, ok=ok, summary=summary, run_id=run["id"], sha=sha,
                   enabled=live.agent_enabled(store, settings))
        result.update(ok=ok, summary=summary, stats=plain)
        return result

    if refusal:
        result["refused"] = True
        log.error("refusing to run: %s", refusal)
        return finish(False, f"refused: {refusal}", refusal)
    if not live.agent_enabled(store, settings):
        result["stopped"] = True
        stats["stopped"] = "kill switch is on"
        return finish(True, "stopped: kill switch is on (the owner turns the agent back on)")

    built, injected, owned = build_clients(settings, offline=offline, clients=clients, entrypoints=entrypoints)
    ctx = h.TaskContext(store=store, settings=settings, now=started, offline=offline, runner=runner, clients=built,
                        injected=injected, entrypoints=dict(entrypoints or {}))
    try:
        if available("brain.playbooks", "mirror_seeds", entrypoints):
            try:      # version-0 playbooks visible to the dashboard (it can't read brain/playbooks/*.md)
                entrypoint("brain.playbooks", "mirror_seeds", entrypoints)(store, settings)
            except Exception as exc:  # noqa: BLE001 - cosmetic for the dashboard; never stop a cycle for it
                log.warning("could not mirror the seed playbooks: %s", clean_error(str(exc)))
        stats["resumed"] = resume_unblocked(ctx, registry)
        stats["scheduled"] = schedule_periodic(ctx, registry)
        stats["discovered"] = machine.discover(store, settings, now=ctx.now)
        _advance(ctx, [o["id"] for o in machine.active(store)], stats)
        lease = int(settings.agent.task_lease_minutes)
        ran = 0
        while ran < max_tasks:
            ctx.now = clock()
            if not live.agent_enabled(store, settings):
                stats["stopped"] = "kill switch"
                result["stopped"] = True
                break
            task = queue.claim(store, runner=runner, types=list(registry), now=ctx.now, lease_minutes=lease)
            if task is None:
                break
            outcome = _run_task(ctx, task, registry)
            ran += 1
            stats["outcomes"][outcome] += 1
            by_type = stats["by_type"].setdefault(task["type"], {})
            by_type[outcome] = by_type.get(outcome, 0) + 1
            if outcome == "stopped":
                stats["stopped"] = "kill switch"
                result["stopped"] = True
                break
            if outcome == "done" and task["type"] in ("collect", "screen", "inbox"):
                new = machine.discover(store, settings, now=ctx.now)
                stats["discovered"] += new
                _advance(ctx, new, stats)
            if outcome == "done" and task.get("opportunity_id") is not None:
                _advance(ctx, [int(task["opportunity_id"])], stats)
            if outcome == "done" and task["type"] == "notify":        # the owner may have approved from Telegram
                waiting = store.select("opportunities", {"stage": "awaiting_approval",
                                                         "approved_at": ("not_null", True)})
                _advance(ctx, [int(o["id"]) for o in waiting], stats)
        else:
            stats["max_tasks_reached"] = True
    except Exception as exc:
        error = clean_error(f"{type(exc).__name__}: {exc}")
        finish(False, f"cycle failed: {error}", error)
        raise
    finally:
        _close(owned)
    return finish(stats["advance_errors"] == 0, _summary(stats))


# --------------------------------------------------------------------------------------------- forever
def _wait(store: Any, settings: Any, *, seconds: float, stop_event: threading.Event,
          sleep: Callable[[float], None], monotonic: Callable[[], float], telegram: Any) -> str | None:
    """Sleep up to `seconds` in short steps; returns why it woke early (stop, kill switch, an answer) or None."""
    deadline = monotonic() + seconds
    next_db = monotonic() + DB_CHECK_EVERY_S
    while True:
        if stop_event.is_set():
            return "stop requested"
        if live.stop_file(settings).exists():
            return "kill switch (data/STOP)"
        now = monotonic()
        if now >= next_db:
            next_db = now + DB_CHECK_EVERY_S
            if not live.agent_enabled(store, settings):
                return "kill switch"
            if telegram is not None:
                from .. import notify

                try:
                    answer = notify.poll(store, settings, telegram=telegram, wait_s=TELEGRAM_WAIT_S)
                except Exception as exc:  # noqa: BLE001 - a failed poll must not end the 24/7 loop
                    log.warning("telegram poll failed: %s", clean_error(f"{type(exc).__name__}: {exc}"))
                    answer = {}
                if answer.get("stopped"):
                    return "kill switch (Telegram)"
                if answer.get("answers"):
                    return "owner answered"
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None
        sleep(min(SLEEP_STEP_S, remaining))


def run_forever(store: Any, settings: Any, *, offline: bool = False, stop_event: threading.Event | None = None,
                max_cycles: int | None = None, clients: dict[str, Any] | None = None,
                handlers: Mapping[str, h.Handler] | None = None,
                entrypoints: Mapping[str, Callable[..., Any]] | None = None,
                sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
                runner: str | None = None) -> None:
    """Run cycles every `agent.cycle_minutes` until stopped: `stop_event`, data/STOP, agent_enabled=false, the
    Telegram Stop button, `max_cycles`, or Ctrl+C (a clean exit). Between cycles it answers Telegram buttons."""
    stop_event = stop_event or threading.Event()
    runner = runner or settings.agent.runner_name
    log_event(store, "agent_started", runner=runner, offline=offline, cycle_minutes=settings.agent.cycle_minutes)
    reason, cycles = "stopped", 0
    telegram = None
    if not offline and clients is None:
        from ..notify import telegram_configured
        from ..notify.telegram import TelegramClient

        telegram = TelegramClient(settings) if telegram_configured(settings) else None
    try:
        while True:
            if stop_event.is_set():
                reason = "stop requested"
                break
            if not live.agent_enabled(store, settings):
                reason = "kill switch"
                break
            try:
                result = run_cycle(store, settings, offline=offline, runner=runner, clients=clients,
                                   handlers=handlers, entrypoints=entrypoints)
            except Exception as exc:  # noqa: BLE001 - a 24/7 loop survives a bad cycle (it is recorded)
                log.error("cycle failed: %s", clean_error(f"{type(exc).__name__}: {exc}"))
                result = {"ok": False}
            cycles += 1
            if result.get("refused"):
                reason = "refused: constitution missing"
                break
            if result.get("stopped"):
                reason = "kill switch"
                break
            if max_cycles is not None and cycles >= max_cycles:
                reason = f"{cycles} cycle(s) done"
                break
            why = _wait(store, settings, seconds=float(settings.agent.cycle_minutes) * 60, stop_event=stop_event,
                        sleep=sleep, monotonic=monotonic, telegram=telegram)
            if why and why != "owner answered":
                reason = why
                break
    except KeyboardInterrupt:
        reason = "interrupted (Ctrl+C)"
    finally:
        if telegram is not None:
            telegram.close()
        log_event(store, "agent_stopped", runner=runner, reason=reason, cycles=cycles)


__all__ = ["At", "Every", "EveryCycle", "PERIODIC", "build_clients", "constitution", "resume_unblocked",
           "run_cycle", "run_forever", "schedule_periodic"]
