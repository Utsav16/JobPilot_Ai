"""Command line: `python -I -m jobpilot <command>` (CONTRACTS §8, v2 §20). Run from `worker/` or anywhere.

v1: doctor · demo · collect · screen · research · ideas · draft · followups · sync-inbox · send · ingest · search ·
    resume · import-connections · daily · report · learn · export · quality (offline quality harness)
v2: agent run [--once] [--cycles N] · agent status · agent stop · agent start · tasks [--status S] ·
    verify --jobs IDS · people --company ID · prepare --opportunity ID · apply --application ID ·
    approve --opportunity ID · live · brain reflect|sprint|lessons · brain eval --playbook NAME · telegram test

Global options (before or after the command):
  --offline        fake LLM, hash embeddings, local SQLite, no network (tests, demo)
  --settings PATH  settings YAML instead of config/settings.yaml
  --demo           operate on the demo database built by `jobpilot demo` (data/demo.sqlite3)
  --debug          show tracebacks instead of one-line errors
Exit codes: 0 ok · 1 a step failed · 2 usage error · 3 the module behind the command is not installed yet.
Each step prints one summary line: "<step>: <what happened>".

Owner acts at the terminal: `approve` and `agent start` ask you to type "yes" and refuse to run without an
interactive terminal (so no script or assistant can approve a package or turn the agent on). `agent stop` always
works.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import config
from .collect.text import one_line
from .daily import Context, offline_settings, optional
from .store.base import Store

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_MISSING = 0, 1, 2, 3
DEFAULT_DEMO_JSON = config.REPO_ROOT / "dashboard" / "public" / "demo.json"
AI_MODULES = ("ai", "rag", "research", "ideas", "outreach", "inbox", "resume", "learn", "report", "gmail")


class NotInstalled(RuntimeError):
    """The command needs a module another team has not delivered yet."""


@dataclass
class Cli:
    settings: Any
    offline: bool
    demo: bool
    settings_path: str | None
    _store: Store | None = field(default=None, repr=False)

    def store(self) -> Store:
        if self._store is None:
            if self.demo:
                from .demo import open_demo_store
                self._store = open_demo_store(self.settings)
            else:
                from .store import open_store
                self._store = open_store(self.settings)
        return self._store

    def close(self) -> None:
        if self._store is not None and hasattr(self._store, "close"):
            self._store.close()
        self._store = None


def say(step: str, detail: Any) -> None:
    print(f"{step}: {detail}")


def need(module: str, attr: str) -> Callable[..., Any]:
    fn = optional(module, attr)
    if fn is None:
        raise NotInstalled(f"jobpilot.{module}.{attr} is not installed yet")
    return fn


def _ids(text: str | None) -> list[int] | None:
    return [int(x) for x in text.split(",") if x.strip()] if text else None


def _names(text: str | None) -> list[str] | None:
    return [x.strip() for x in text.split(",") if x.strip()] if text else None


def _count(result: Any) -> str:
    return f"{len(result)} rows" if isinstance(result, (list, tuple)) else one_line(str(result), 200)


# --------------------------------------------------------------------------------------------- commands
def cmd_doctor(cli: Cli, args: argparse.Namespace) -> int:
    rows = doctor_checks(cli)
    for status, name, detail in rows:
        print(f"[{status:4}] {name}: {detail}")
    failed = [r for r in rows if r[0] == "FAIL"]
    say("doctor", f"{len(failed)} problem(s)" if failed else "all required checks passed")
    return EXIT_FAIL if failed else EXIT_OK


def _key_checks(s: Any, offline: bool) -> list[tuple[str, str, str]]:
    """Which secrets are present; never their values."""
    llm, emb = s.llm.provider, s.embed.provider
    keys = [("SUPABASE_URL", s.supabase_url, s.mode == "supabase"),
            ("SUPABASE_SERVICE_ROLE_KEY", s.supabase_service_key, s.mode == "supabase"),
            ("GEMINI_API_KEY", s.gemini_api_key, not offline and "gemini" in (llm, emb)),
            ("ANTHROPIC_API_KEY", s.anthropic_api_key, not offline and llm == "anthropic"),
            ("GMAIL_CLIENT_ID", s.gmail_client_id, False), ("GMAIL_CLIENT_SECRET", s.gmail_client_secret, False),
            ("GMAIL_REFRESH_TOKEN", s.gmail_refresh_token, False), ("SENDER_EMAIL", s.sender_email, False),
            ("GITHUB_TOKEN", s.github_token, False),
            # v2 (required only when the setting that uses them is on)
            ("BRAVE_API_KEY", s.brave_api_key, not offline and s.search.provider == "brave"),
            ("TAVILY_API_KEY", s.tavily_api_key, not offline and s.search.provider == "tavily"),
            ("HUNTER_API_KEY", s.hunter_api_key, not offline and s.people.email_finder == "hunter"),
            ("TELEGRAM_BOT_TOKEN", s.telegram_bot_token, not offline and s.notify.telegram),
            ("TELEGRAM_CHAT_ID", s.telegram_chat_id, not offline and s.notify.telegram)]
    out = []
    for name, value, required in keys:
        if value:
            out.append(("OK", name, "present"))
        else:
            out.append(("FAIL" if required else "INFO", name, "missing" + (" (required)" if required else "")))
    return out


def doctor_checks(cli: Cli) -> list[tuple[str, str, str]]:
    s = cli.settings
    rows: list[tuple[str, str, str]] = []
    cfg = Path(cli.settings_path or os.environ.get("JOBPILOT_SETTINGS") or config.REPO_ROOT / "config" / "settings.yaml")
    rows.append(("OK", "config", f"{cfg} found") if cfg.exists() else
                ("WARN", "config", f"{cfg} not found; using defaults (copy config/settings.example.yaml)"))
    owner = s.owner_id if len(s.owner_id) <= 12 else s.owner_id[:8] + "…"
    rows.append(("OK", "mode", f"{s.mode}{' (offline)' if cli.offline else ''}{' (demo database)' if cli.demo else ''};"
                               f" owner {owner}; LLM {s.llm.provider}; embeddings {s.embed.provider}"))
    try:
        store = cli.store()
        rows.append(("OK", "store", f"{type(store).__name__} reachable ({store.count('jobs')} jobs, "
                                    f"{store.count('matches')} matches)"))
    except Exception as exc:  # noqa: BLE001 - doctor reports every failure instead of stopping
        rows.append(("FAIL", "store", f"{type(exc).__name__}: {one_line(str(exc), 160)}"))
    rows.append(_profile_check(Path(s.profile_dir)))
    rows.append(_sources_check(Path(s.sources_path)))
    rows += _key_checks(s, cli.offline)
    rows += _module_checks()
    rows += _agent_checks(cli)
    return rows


V2_MODULES = ("verify", "search", "people", "apply", "brain")


def _agent_checks(cli: Cli) -> list[tuple[str, str, str]]:
    """v2: the constitution, the agent's switches, and which v2 modules are installed (import errors: WARN)."""
    from . import live
    from .agent.runner import constitution

    rows: list[tuple[str, str, str]] = []
    sha, refusal = constitution(cli.settings)
    rows.append(("FAIL", "constitution", refusal) if refusal else
                ("OK", "constitution", f"{Path(cli.settings.brain_dir) / 'constitution.md'} (sha256 {sha[:12]}...)"))
    try:
        store = cli.store()
        sw = live.switches(store, cli.settings)
        rows.append(("INFO", "agent", f"{'enabled' if live.agent_enabled(store, cli.settings) else 'stopped'}; "
                                      f"autonomy {live.autonomy(store, cli.settings)}; {_stage_text(sw)}"))
    except Exception as exc:  # noqa: BLE001 - doctor reports every failure instead of stopping
        rows.append(("WARN", "agent", f"switches unavailable: {type(exc).__name__}: {one_line(str(exc), 120)}"))
    missing, broken = [], []
    for m in V2_MODULES:
        try:
            if optional(m, "__name__") is None:
                missing.append(m)
        except Exception as exc:  # noqa: BLE001 - doctor reports every failure instead of stopping
            broken.append(f"jobpilot.{m} ({type(exc).__name__}: {one_line(str(exc), 80)})")
    if broken:
        rows.append(("WARN", "agent modules", f"import errors: {'; '.join(broken)}"))
    rows.append(("OK" if not missing else "INFO", "agent modules",
                 "all installed" if not missing else f"not installed yet: {', '.join(missing)} "
                                                     "(their tasks wait as blocked)"))
    return rows


def _module_checks() -> list[tuple[str, str, str]]:
    """Which AI/ops modules are installed; a module that exists but cannot be imported is a failure."""
    missing, broken = [], []
    for m in AI_MODULES:
        try:
            if optional(m, "__name__") is None:
                missing.append(m)
        except Exception as exc:  # noqa: BLE001 - doctor reports every failure instead of stopping
            broken.append(f"jobpilot.{m} ({type(exc).__name__}: {one_line(str(exc), 80)})")
    rows = [("FAIL", "modules", f"import errors: {'; '.join(broken)}")] if broken else []
    rows.append(("OK" if not missing else "WARN", "modules",
                 "all installed" if not missing else f"not installed yet: {', '.join(missing)}"))
    return rows


def _profile_check(profile_dir: Path) -> tuple[str, str, str]:
    facts = profile_dir / "facts.yaml"
    if not facts.exists():
        return "WARN", "profile", f"{facts} missing; copy profile.example/ to profile/ and edit it"
    try:
        data = yaml.safe_load(facts.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return "FAIL", "profile", f"{facts} is not valid YAML: {one_line(str(exc), 120)}"
    records = [r for k in ("facts", "projects", "stories") for r in data.get(k) or [] if isinstance(r, dict)]
    without_id = sum(1 for r in records if not r.get("id"))
    if without_id:
        return "FAIL", "profile", f"{without_id} fact(s) without an id (every claim needs a fact id)"
    return "OK", "profile", f"{len(records)} facts/projects/stories in {facts}"


def _sources_check(path: Path) -> tuple[str, str, str]:
    from .collect.sources import load_sources_file

    try:
        boards, feeds = load_sources_file(path)
    except (ValueError, yaml.YAMLError) as exc:
        return "FAIL", "sources", one_line(str(exc), 160)
    on = [k for k, v in feeds.items() if v]
    return ("OK" if boards or on else "WARN"), "sources", f"{len(boards)} boards; feeds on: {', '.join(on) or 'none'}"


def cmd_demo(cli: Cli, args: argparse.Namespace) -> int:
    from . import demo, export

    summary = demo.init(cli.settings)
    for name, step in summary["steps"].items():
        say(name, step["detail"])
    if not args.no_export:
        store = demo.open_demo_store(cli.settings)
        try:
            out = export.dump(store, args.out or DEFAULT_DEMO_JSON)
        finally:
            store.close()
        say("export", f"{out['path']} ({out['bytes']:,} bytes)")
    say("demo", f"built {summary['db']} ({summary['counts']['jobs']} jobs, {summary['counts']['matches']} matches)")
    return EXIT_OK if summary["ok"] else EXIT_FAIL


def cmd_collect(cli: Cli, args: argparse.Namespace) -> int:
    if cli.offline:
        say("collect", "skipped: offline (no network)")
        return EXIT_OK
    from . import collect

    r = collect.run(cli.store(), cli.settings, kinds=_names(args.kinds), limit_per_source=args.limit)
    for key, st in r["sources"].items():
        if st["status"] != "ok":
            say(f"collect {key}", f"{st['status']}: {one_line(st.get('error'), 160)}")
    say("collect", f"{r['fetched']} postings, {r['kept']} AI roles, {r['new']} new, {r['updated']} updated, "
                   f"{r['closed']} closed; {r['errors']} failed, {r['blocked']} blocked by robots.txt")
    return EXIT_OK


def cmd_screen(cli: Cli, args: argparse.Namespace) -> int:
    from . import screen

    r = screen.run(cli.store(), cli.settings, job_ids=_ids(args.jobs))
    say("screen", f"{r['screened']} screened: {r['shortlisted']} shortlisted, {r['filtered_out']} filtered out "
                  f"{r['by_eligibility'] or ''}")
    for t in r["top"]:
        say("  top", f"{t['score']:.0f} {t['title']} @ {t['company']} (job {t['job_id']})")
    return EXIT_OK


def _company_step(module: str, attr: str, cap: str) -> Callable[[Cli, argparse.Namespace], int]:
    def command(cli: Cli, args: argparse.Namespace) -> int:
        fn = need(module, attr)
        kwargs: dict[str, Any] = {"company_ids": _ids(args.companies),
                                  "limit": args.limit or getattr(cli.settings.caps, cap)}
        live_http = None
        if module == "research":
            # live: always the real web (research falls back to its synthetic offline web when no client is given and
            # the LLM is the fake one, which would invent facts about real companies)
            if cli.offline:
                kwargs["http"] = _offline_http()
            else:
                import httpx

                live_http = kwargs["http"] = httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0))
        try:
            say(args.command, _count(fn(cli.store(), cli.settings, **kwargs)))
        finally:
            if live_http is not None:
                live_http.close()
        return EXIT_OK
    return command


def _offline_http() -> Any:
    from .collect.http import offline_http
    return offline_http()


def _gmail(cli: Cli) -> Any:
    from .daily import gmail_for
    from .collect.normalize import utcnow

    gmail, why = gmail_for(Context(store=cli.store(), settings=cli.settings, now=utcnow(), offline=cli.offline))
    if gmail is None:
        raise NotInstalled(why or "no Gmail client") if "not installed" in (why or "") else RuntimeError(why)
    return gmail


def cmd_followups(cli: Cli, args: argparse.Namespace) -> int:
    say("followups", _count(need("outreach", "followups")(cli.store(), cli.settings)))
    return EXIT_OK


def cmd_sync_inbox(cli: Cli, args: argparse.Namespace) -> int:
    fn = need("inbox", "sync")
    say("sync-inbox", _count(fn(cli.store(), cli.settings, gmail=_gmail(cli))))
    return EXIT_OK


def cmd_send(cli: Cli, args: argparse.Namespace) -> int:
    fn = need("gmail", "send_approved")
    gmail = _gmail(cli) if cli.offline else None        # live: the sender builds its own Gmail client
    say("send", _count(fn(cli.store(), cli.settings, gmail=gmail, now=None)))
    return EXIT_OK


def cmd_ingest(cli: Cli, args: argparse.Namespace) -> int:
    say("ingest", f"{need('rag', 'ingest_profile')(cli.store(), cli.settings)} chunks from the profile")
    return EXIT_OK


def cmd_search(cli: Cli, args: argparse.Namespace) -> int:
    fn = need("rag", "search")
    hits = fn(cli.store(), cli.settings, args.query, k=args.k, kinds=_names(args.kinds), company_id=args.company)
    for h in hits:
        print(f"{h.get('score', 0):.4f} [{h.get('kind')}] {h.get('title')}: {one_line(h.get('content'), 110)}")
    say("search", f"{len(hits)} results")
    return EXIT_OK


def cmd_resume(cli: Cli, args: argparse.Namespace) -> int:
    fn = need("resume", "build")
    result = fn(cli.store(), cli.settings, job_id=args.job, family=args.family, out_dir=args.out)
    say("resume", one_line(", ".join(f"{k}: {v}" for k, v in (result or {}).items()), 200))
    return EXIT_OK


def cmd_import_connections(cli: Cli, args: argparse.Namespace) -> int:
    from . import contacts, screen

    store = cli.store()
    n = contacts.import_linkedin_csv(store, args.path)
    info = contacts.summary(store)
    say("import-connections", f"{n} contacts written; {info['connections']} connections, "
                              f"{info['linked_to_companies']} linked to tracked companies")
    warm = contacts.warm_companies(store)
    jobs = [j["id"] for j in store.select("jobs", {"status": "shortlisted"}) if j.get("company_id") in warm]
    if jobs:
        r = screen.run(store, cli.settings, job_ids=jobs)
        say("screen", f"re-scored {r['screened']} shortlisted job(s) at companies with a warm path")
    return EXIT_OK


def cmd_daily(cli: Cli, args: argparse.Namespace) -> int:
    from . import daily

    r = daily.run(cli.store(), cli.settings, offline=cli.offline)
    for name, step in r["steps"].items():
        say(name, step["detail"])
    print(r["digest"])
    return EXIT_OK if r["ok"] else EXIT_FAIL


def cmd_report(cli: Cli, args: argparse.Namespace) -> int:
    markdown = need("report", "weekly")(cli.store(), cli.settings)
    if args.out:
        Path(args.out).write_text(markdown, encoding="utf-8")
        say("report", f"written to {args.out}")
    else:
        print(markdown)
    return EXIT_OK


def cmd_learn(cli: Cli, args: argparse.Namespace) -> int:
    from .daily import summarise

    say("learn", summarise(need("learn", "update")(cli.store(), cli.settings)))
    return EXIT_OK


def cmd_export(cli: Cli, args: argparse.Namespace) -> int:
    from . import export

    out = export.dump(cli.store(), args.out)
    rows = sum(out["tables"].values())
    say("export", f"{out['path']}: {rows} rows from {'the demo database' if cli.demo else cli.settings.mode} "
                  f"({out['bytes']:,} bytes)")
    return EXIT_OK


# --------------------------------------------------------------------------------------------- v2 commands
class NotInteractive(RuntimeError):
    """An owner act (approve, agent start) was attempted without an interactive terminal."""


def _interactive() -> bool:
    """True only when a person can answer at this terminal: stdin and stdout are both terminals (piped input,
    captured output and, on Windows, the NUL device do not count as a person)."""
    streams = (sys.stdin, sys.stdout)
    if not all(s is not None and hasattr(s, "isatty") and s.isatty() for s in streams):
        return False
    if os.name == "nt":                          # isatty() is also true for NUL; a console has a console mode
        try:
            import ctypes
            import msvcrt

            handle = msvcrt.get_osfhandle(sys.stdin.fileno())
            mode = ctypes.c_uint32()
            return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))  # type: ignore[attr-defined]
        except (ImportError, OSError, ValueError, AttributeError):
            return False
    return True


def _confirm(prompt: str) -> bool:
    """Ask the owner to type "yes" (NotInteractive without a terminal: scripts and assistants cannot confirm)."""
    if not _interactive():
        raise NotInteractive("this is the owner's act: run it yourself in an interactive terminal and type yes")
    try:
        return input(prompt).strip().lower() == "yes"
    except EOFError:
        return False


def _stage_text(sw: dict[str, Any]) -> str:
    """Which live-testing stage (docs/LIVE_TESTING.md) the switches describe."""
    send, to_self, submit = bool(sw.get("send_enabled")), bool(sw.get("send_to_self")), bool(sw.get("submit_enabled"))
    if not send and not submit:
        return "stage 1 (read-only: nothing is emailed or submitted)"
    if send and to_self and not submit:
        return "stage 2-3 (approved emails go only to you; forms are filled, never submitted)"
    if send and not to_self and submit:
        return "stage 4 (real: approved emails and applications go out)"
    emails = "off" if not send else ("to you only" if to_self else "to the recipients")
    return f"custom (emails {emails}; forms {'submitted' if submit else 'filled, not submitted'})"


class _AgentContext:
    """A handler context for one CLI command; closes the clients it created."""

    def __init__(self, cli: Cli) -> None:
        self.cli = cli
        self._owned: list[Any] = []

    def __enter__(self) -> Any:
        from .agent.handlers import TaskContext
        from .agent.runner import build_clients
        from .agent.common import utcnow

        clients, injected, self._owned = build_clients(self.cli.settings, offline=self.cli.offline)
        return TaskContext(store=self.cli.store(), settings=self.cli.settings, now=utcnow(), offline=self.cli.offline,
                           runner="cli", clients=clients, injected=injected)

    def __exit__(self, *exc: object) -> None:
        from .agent.runner import _close

        _close(self._owned)


def _missing_to_cli(exc: Exception) -> NotInstalled:
    return NotInstalled(str(exc))


def _print_cycle(result: dict[str, Any]) -> None:
    stats = result.get("stats") or {}
    say("agent run", result.get("summary") or "done")
    for task_type, outcomes in sorted((stats.get("by_type") or {}).items()):
        say(f"  {task_type}", ", ".join(f"{n} {k}" for k, n in sorted(outcomes.items())))
    scheduled = [k for k, v in (stats.get("scheduled") or {}).items() if v == "queued"]
    if scheduled:
        say("  scheduled", ", ".join(scheduled))
    waiting = {k: v for k, v in (stats.get("scheduled") or {}).items() if str(v).startswith("module ")}
    for task_type, why in sorted(waiting.items()):
        say(f"  {task_type}", f"not scheduled: {why}")


def cmd_agent_run(cli: Cli, args: argparse.Namespace) -> int:
    from .agent import runner

    store = cli.store()
    if not cli.offline and cli.settings.llm.provider == "fake":
        say("agent", "WARNING: no LLM key (provider 'fake'): research, checks and forms use the real web, but briefs, "
                     "emails and answers are offline placeholders. Add ANTHROPIC_API_KEY or GEMINI_API_KEY to .env "
                     "and set llm.provider in config/settings.yaml before approving anything.")
    if args.once or args.cycles is not None:
        cycles = 1 if args.once else max(int(args.cycles), 1)
        code = EXIT_OK
        for _ in range(cycles):
            result = runner.run_cycle(store, cli.settings, offline=cli.offline)
            _print_cycle(result)
            if result.get("refused"):
                return EXIT_FAIL
            if result.get("stopped"):
                say("agent", "stopped: the kill switch is on; only you turn it back on (`jobpilot agent start`)")
                return EXIT_FAIL
            if not result.get("ok"):
                code = EXIT_FAIL
        return code
    say("agent", f"running every {cli.settings.agent.cycle_minutes} min; stop it with Ctrl+C, `jobpilot agent stop`, "
                 "the dashboard, Telegram or a data/STOP file")
    runner.run_forever(store, cli.settings, offline=cli.offline)
    last = store.select("events", {"type": "agent_stopped"}, order="id", desc=True, limit=1)
    say("agent", f"stopped ({(last[0].get('payload') or {}).get('reason', 'done') if last else 'done'})")
    return EXIT_OK


def cmd_agent_status(cli: Cli, args: argparse.Namespace) -> int:
    from collections import Counter

    from . import live
    from .agent import policy, queue

    store, s = cli.store(), cli.settings
    stop_file = live.stop_file(s).exists()
    say("agent", f"{'enabled' if live.agent_enabled(store, s) else 'STOPPED'}"
                 f"{' (data/STOP exists)' if stop_file else ''}; autonomy {live.autonomy(store, s)}; "
                 f"cycle every {s.agent.cycle_minutes} min")
    say("live", _stage_text(live.switches(store, s)))
    for kind in ("heartbeat", "cycle"):
        row = store.select("agent_runs", {"kind": kind}, order="started_at", desc=True, limit=1)
        if row:
            r = row[0]
            say(f"last {kind}", f"{r.get('started_at')} ({r.get('runner')}, {'ok' if r.get('ok') else 'not ok'}): "
                                f"{one_line(r.get('summary') or '', 160)}")
        else:
            say(f"last {kind}", "none yet")
    counts = queue.counts(store)
    say("tasks", ", ".join(f"{n} {k}" for k, n in counts.items() if n) or "none")
    opps = store.select("opportunities")
    stages = Counter(o.get("stage") for o in opps)
    say("opportunities", ", ".join(f"{n} {k}" for k, n in sorted(stages.items())) or "none yet")
    for o in [o for o in opps if o.get("stage") == "blocked"][:5]:
        say(f"  needs you ({o['id']})", one_line(o.get("blocked_reason") or "", 140))
    used, caps = policy.usage(store, s), live.caps(store, s)
    parts = []
    for cap_key, used_key in policy.CAP_USAGE.items():
        cap = caps.get(cap_key)
        value = used.get(used_key, 0)
        parts.append(f"{used_key} ${value:.4f}/${float(cap):.2f}" if cap_key == policy.LLM else
                     f"{used_key} {value:g}/{cap}")
    say("today", ", ".join(parts))
    return EXIT_OK


def cmd_agent_stop(cli: Cli, args: argparse.Namespace) -> int:
    from . import live
    from .agent.common import log_event

    store = cli.store()
    live.stop(store, cli.settings, reason="stopped from the terminal (jobpilot agent stop)")
    log_event(store, "kill_switch", by="owner:cli", state="stopped")
    say("agent", "stopped: settings.agent_enabled = false and data/STOP created; every runner stops at its next check")
    return EXIT_OK


def cmd_agent_start(cli: Cli, args: argparse.Namespace) -> int:
    from . import live
    from .agent.common import log_event, settings_row

    store = cli.store()
    sw = live.switches(store, cli.settings)
    print(f"Turning the agent on. Autonomy {live.autonomy(store, cli.settings)}; {_stage_text(sw)}.")
    if not _confirm("Type yes to turn the agent on: "):
        say("agent start", "not confirmed; the agent stays off")
        return EXIT_FAIL
    if settings_row(store):
        store.update("settings", {}, {"agent_enabled": True})
    else:
        store.upsert("settings", [{"agent_enabled": True}])
    live.stop_file(cli.settings).unlink(missing_ok=True)
    log_event(store, "kill_switch", by="owner:cli", state="released")
    say("agent", "enabled (data/STOP removed); run `jobpilot agent run` to start working")
    return EXIT_OK


def cmd_tasks(cli: Cli, args: argparse.Namespace) -> int:
    from .schema import ENUMS

    statuses = ENUMS[("tasks", "status")]
    if args.status and args.status not in statuses:
        raise ValueError(f"--status must be one of {', '.join(statuses)}")
    rows = cli.store().select("tasks", {"status": args.status} if args.status else None, order="id", desc=True,
                              limit=args.limit)
    for t in rows:
        note = t.get("error") or (t.get("result") or {}).get("deferred") or ""
        print(f"{t['id']:>6} {t.get('status', ''):<9} {t.get('type', ''):<11} opp {t.get('opportunity_id') or '-':<6} "
              f"try {t.get('attempts') or 0}/{t.get('max_attempts') or 3} after {t.get('run_after')} "
              f"{one_line(str(note), 100)}".rstrip())
    say("tasks", f"{len(rows)} shown" + (f" with status {args.status}" if args.status else ""))
    return EXIT_OK


def cmd_verify(cli: Cli, args: argparse.Namespace) -> int:
    from .agent.common import call_supported, first

    check_job = need("verify", "check_job")
    with _AgentContext(cli) as ctx:
        for job_id in _ids(args.jobs) or []:
            call_supported(check_job, ctx.store, ctx.settings, job_id, http=ctx.own_world_http(),
                           search=ctx.client("search"))
            v = first(ctx.store.select("verifications", {"job_id": job_id}, limit=1)) or {}
            say("verify", f"job {job_id}: {v.get('verdict', 'no verdict')} (trust {float(v.get('score') or 0):.2f}, "
                          f"{len(v.get('signals') or [])} signals)")
    return EXIT_OK


def cmd_people(cli: Cli, args: argparse.Namespace) -> int:
    from .agent.common import call_supported

    find = need("people", "find")
    with _AgentContext(cli) as ctx:
        ids = call_supported(find, ctx.store, ctx.settings, company_id=args.company, http=ctx.own_world_http(),
                             search=ctx.client("search"), finder=ctx.client("finder")) or []
        rows = ctx.store.select("contacts", {"id": ("in", list(ids))}) if ids else []
        statuses = [c.get("email_status") for c in rows]
    verified = sum(1 for st in statuses if st == "verified")
    say("people", f"{len(ids)} people for company {args.company} ({verified} with a verified email)")
    return EXIT_OK


def cmd_prepare(cli: Cli, args: argparse.Namespace) -> int:
    from .agent import handlers, machine
    from .agent.common import MissingModule

    with _AgentContext(cli) as ctx:
        opp = machine.get(ctx.store, args.opportunity)
        task = {"id": None, "type": "prepare", "opportunity_id": opp["id"], "payload": {"by": "owner"}}
        try:
            result = handlers.handle_prepare(ctx, task)
        except MissingModule as exc:
            raise _missing_to_cli(exc) from None
    if result.get("skipped"):
        say("prepare", f"not prepared: {result['skipped']}")
        return EXIT_FAIL
    pkg = result.get("package") or {}
    say("prepare", f"opportunity {opp['id']}: {result.get('stage')}; resume {pkg.get('resume_version_id')}, "
                   f"application {pkg.get('application_id')}, {len(pkg.get('outreach_ids') or [])} message(s), "
                   f"{len(pkg.get('linkedin_ids') or [])} LinkedIn draft(s)")
    return EXIT_OK


def cmd_apply(cli: Cli, args: argparse.Namespace) -> int:
    from .agent import handlers, policy
    from .agent.common import MissingModule, get_row

    need("apply", "submit")
    with _AgentContext(cli) as ctx:
        app = get_row(ctx.store, "applications", args.application)
        if app is None:
            raise LookupError(f"application {args.application} not found")
        decision = policy.check(ctx.store, ctx.settings, "apply", now=ctx.now, kill_switch=False)
        if not decision.ok:
            say("apply", f"not now: {decision.reason}")
            return EXIT_FAIL
        task = {"id": None, "type": "apply", "opportunity_id": app.get("opportunity_id"),
                "payload": {"application_id": app["id"], "by": "owner"}}
        try:
            result = handlers.handle_apply(ctx, task)
        except MissingModule as exc:
            raise _missing_to_cli(exc) from None
        except handlers.Defer as exc:
            say("apply", f"not submitted: {exc.reason}")
            return EXIT_FAIL
    if result.get("skipped"):
        say("apply", f"not submitted: {result['skipped']}")
        return EXIT_FAIL
    say("apply", f"application {args.application}: {result.get('status')}")
    return EXIT_OK


def cmd_approve(cli: Cli, args: argparse.Namespace) -> int:
    from .agent import approvals, machine
    from .agent import package as pkg

    store = cli.store()
    opp = machine.get(store, args.opportunity)
    info = pkg.describe(store, opp)
    print(info["text"])
    if opp.get("stage") != "awaiting_approval":
        say("approve", f"opportunity {opp['id']} is at stage {opp.get('stage')}; nothing to approve")
        return EXIT_FAIL
    if opp.get("approved_at"):
        say("approve", f"opportunity {opp['id']} was already approved at {opp['approved_at']}")
        return EXIT_OK
    if not _confirm(f"Type yes to approve the package for opportunity {opp['id']}: "):
        say("approve", "not approved")
        return EXIT_FAIL
    result = approvals.approve_package(store, cli.settings, opp["id"], by="owner:cli")
    say("approve", f"approved: {len(result.get('outreach_ids') or [])} message(s), "
                   f"{len(result.get('linkedin_ids') or [])} LinkedIn draft(s) to paste yourself, application "
                   f"{result.get('application_id') or '-'}, resume {result.get('resume_version_id') or '-'}; the agent "
                   "carries it out on its next cycle (within caps, quiet hours and the live switches)")
    return EXIT_OK


def cmd_live(cli: Cli, args: argparse.Namespace) -> int:
    from . import live
    from .agent import policy

    store, s = cli.store(), cli.settings
    sw = live.switches(store, s)
    say("live", f"agent {'enabled' if live.agent_enabled(store, s) else 'STOPPED'}; "
                f"autonomy {live.autonomy(store, s)}")
    say("live", " ".join(f"{k}={str(bool(sw.get(k))).lower()}" for k in live.SWITCH_KEYS) + f" -> {_stage_text(sw)}")
    caps = live.caps(store, s)
    say("live", "caps: " + ", ".join(f"{k} {v}" for k, v in caps.items()))
    try:
        say("live", f"quiet hours {policy.quiet_hours(store, s).describe()} (no sending or submitting)")
    except ValueError as exc:
        say("live", f"quiet hours misconfigured: {exc}")
    return EXIT_OK


def cmd_brain_reflect(cli: Cli, args: argparse.Namespace) -> int:
    from .daily import summarise

    say("brain reflect", summarise(need("brain.reflect", "daily")(cli.store(), cli.settings)))
    return EXIT_OK


def cmd_brain_sprint(cli: Cli, args: argparse.Namespace) -> int:
    from .daily import summarise

    say("brain sprint", summarise(need("brain.sprint", "weekly")(cli.store(), cli.settings)))
    return EXIT_OK


def cmd_brain_eval(cli: Cli, args: argparse.Namespace) -> int:
    from .daily import summarise

    say("brain eval", summarise(need("brain.evals", "run")(cli.store(), cli.settings, args.playbook)))
    return EXIT_OK


def cmd_brain_lessons(cli: Cli, args: argparse.Namespace) -> int:
    rows = cli.store().select("brain_lessons", {"status": args.status} if args.status else None, order="support",
                              desc=True, limit=args.limit)
    for r in rows:
        votes = f"+{r.get('support') or 0}/-{r.get('contradict') or 0}"
        print(f"[{r.get('status')}] {r.get('scope') or 'global'} ({votes}) {one_line(r.get('text'), 140)}")
    say("brain lessons", f"{len(rows)} lesson(s)")
    return EXIT_OK


def cmd_quality(cli: Cli, args: argparse.Namespace) -> int:
    """Measure every stage on the synthetic datasets (always offline; docs/QUALITY.md)."""
    run = need("quality", "run")
    report = run(cli.settings, stages=[args.stage] if args.stage else None, out_dir=args.out, split=args.split,
                 runs=args.runs, seeds=args.seeds)
    for name, stage in report["stages"].items():
        gated = [m for m in stage["metrics"] if m["gate"]]
        bad = [f"{m['name']}[{m['split']}]" for m in gated if m["passed"] is False]
        say(f"quality {name}", f"{len(gated) - len(bad)}/{len(gated)} gated metrics pass in {stage['seconds']:.1f} s"
            + (f"; FAIL: {', '.join(bad[:6])}" if bad else ""))
    say("quality", f"{report['summary']}; report: {report['files']['markdown']}")
    return EXIT_OK if report["ok"] else EXIT_FAIL


def cmd_telegram_test(cli: Cli, args: argparse.Namespace) -> int:
    from .notify import telegram as tg

    s = cli.settings
    if cli.offline:
        client: Any = tg.FakeTelegram(chat_id=s.telegram_chat_id or "1001")
    elif not s.telegram_bot_token:
        say("telegram", "TELEGRAM_BOT_TOKEN is not set in .env (docs/LIVE_TESTING.md: phone approvals)")
        return EXIT_FAIL
    else:
        client = tg.TelegramClient(s)
    try:
        me = client.get_me()
        say("telegram", f"bot @{me.get('username') or '?'} reachable")
        chats: dict[str, str] = {}
        for update in client.get_updates(timeout=0):         # no offset: nothing is marked as read
            part = update.get("message") or (update.get("callback_query") or {}).get("message") or {}
            chat = part.get("chat") or {}
            if chat.get("id") is not None:
                chats[str(chat["id"])] = str(chat.get("type") or "?")
        if chats:
            say("telegram", "chats that wrote to the bot: " + ", ".join(f"{c} ({t})" for c, t in chats.items()))
        else:
            say("telegram", "no recent messages: send your bot any message, then run this again to see your chat id")
        if s.telegram_chat_id:
            client.send_message(s.telegram_chat_id, "JobPilot test message: phone notifications work. Nothing else "
                                                     "happened.")
            say("telegram", "test message sent to TELEGRAM_CHAT_ID; notify.telegram is "
                            + ("on" if s.notify.telegram else "off (set notify.telegram: true to get approvals)"))
        else:
            say("telegram", "TELEGRAM_CHAT_ID is not set: put your chat id (above) in .env")
    except tg.TelegramError as exc:
        say("telegram", f"error: {exc}")
        return EXIT_FAIL
    finally:
        client.close()
    return EXIT_OK


# --------------------------------------------------------------------------------------------- parser
def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--offline", action="store_true", default=argparse.SUPPRESS,
                   help="fake LLM, hash embeddings, local store, no network")
    p.add_argument("--settings", metavar="PATH", default=argparse.SUPPRESS, help="settings YAML file")
    p.add_argument("--demo", action="store_true", default=argparse.SUPPRESS,
                   help="use the demo database built by `jobpilot demo`")
    p.add_argument("--debug", action="store_true", default=argparse.SUPPRESS, help="show tracebacks")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    parser = argparse.ArgumentParser(prog="jobpilot", parents=[common],
                                     description="JobPilot: find AI/FDE roles, research, draft, track.")
    sub = parser.add_subparsers(dest="command", metavar="command", required=True)

    def add(name: str, fn: Callable[[Cli, argparse.Namespace], int], help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        p.set_defaults(func=fn)
        return p

    add("doctor", cmd_doctor, "check config, store, profile and keys (presence only)")
    p = add("demo", cmd_demo, "build data/demo.sqlite3 offline and write the dashboard demo.json")
    p.add_argument("--out", help=f"demo.json path (default {DEFAULT_DEMO_JSON})")
    p.add_argument("--no-export", action="store_true", help="only build the database")
    p = add("collect", cmd_collect, "read job boards and feeds")
    p.add_argument("--kinds", help="comma-separated source kinds (greenhouse,lever,ashby,...)")
    p.add_argument("--limit", type=int, help="max kept postings per source")
    p = add("screen", cmd_screen, "eligibility + scoring for new jobs")
    p.add_argument("--jobs", help="comma-separated job ids to re-screen")
    for name, module, attr, cap, text in (("research", "research", "run", "research_per_day", "research companies"),
                                          ("ideas", "ideas", "run", "ideas_per_day", "propose artifacts"),
                                          ("draft", "outreach", "draft", "drafts_per_day", "draft outreach")):
        p = add(name, _company_step(module, attr, cap), text)
        p.add_argument("--companies", help="comma-separated company ids")
        p.add_argument("--limit", type=int, help="override the daily cap")
    add("followups", cmd_followups, "draft follow-ups that are due")
    add("sync-inbox", cmd_sync_inbox, "read replies from Gmail (FakeGmail when offline)")
    add("send", cmd_send, "send approved outreach (respects caps and quiet hours)")
    add("ingest", cmd_ingest, "index profile/ into the RAG store")
    p = add("search", cmd_search, "search the RAG store")
    p.add_argument("query")
    p.add_argument("--k", type=int, default=8)
    p.add_argument("--kinds", help="comma-separated document kinds")
    p.add_argument("--company", type=int)
    p = add("resume", cmd_resume, "build a tailored resume")
    p.add_argument("--job", type=int)
    p.add_argument("--family", default="fde")
    p.add_argument("--out", help="output directory")
    p = add("import-connections", cmd_import_connections, "import your LinkedIn Connections.csv export")
    p.add_argument("path")
    add("daily", cmd_daily, "run the whole daily pipeline")
    p = add("report", cmd_report, "weekly markdown report")
    p.add_argument("--out", help="write to a file instead of stdout")
    add("learn", cmd_learn, "update bandit arms and the preference ranker")
    p = add("export", cmd_export, "write the dashboard demo.json")
    p.add_argument("--out", required=True)
    p = add("quality", cmd_quality, "measure every stage on synthetic data (offline): metrics, targets, PASS/FAIL")
    p.add_argument("--stage", choices=("inbox", "people", "writing", "agent", "learning"), help="one stage only")
    p.add_argument("--split", choices=("dev", "test", "fresh"), help="one dataset split only (default: all)")
    p.add_argument("--runs", type=int, help="agent simulation runs (default 300)")
    p.add_argument("--seeds", type=int, help="learning simulation seeds (default 20)")
    p.add_argument("--out", help="report folder (default <data_dir>/quality-report)")
    _add_v2(sub, common, add)
    return parser


def _add_v2(sub: Any, common: argparse.ArgumentParser,
            add: Callable[[str, Callable[[Cli, argparse.Namespace], int], str], argparse.ArgumentParser]) -> None:
    """v2 commands (CONTRACTS §20)."""
    def group(name: str, help_text: str) -> Callable[..., argparse.ArgumentParser]:
        p = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        actions = p.add_subparsers(dest=f"{name}_command", metavar="action", required=True)

        def action(verb: str, fn: Callable[[Cli, argparse.Namespace], int], text: str) -> argparse.ArgumentParser:
            q = actions.add_parser(verb, parents=[common], help=text, description=text)
            q.set_defaults(func=fn, step=f"{name} {verb}")
            return q
        return action

    agent = group("agent", "the always-on agent: run cycles, show status, stop or start it")
    p = agent("run", cmd_agent_run, "run the agent (every agent.cycle_minutes until stopped)")
    p.add_argument("--once", action="store_true", help="run one cycle and exit")
    p.add_argument("--cycles", type=int, metavar="N", help="run N cycles back to back and exit")
    agent("status", cmd_agent_status, "heartbeat, queue, opportunities by stage, today's usage vs caps")
    agent("stop", cmd_agent_stop, "kill switch: stop every runner (settings.agent_enabled=false + data/STOP)")
    agent("start", cmd_agent_start, "turn the agent back on (owner only: asks you to type yes)")
    p = add("tasks", cmd_tasks, "list the task queue")
    p.add_argument("--status", help="queued | running | done | failed | blocked | cancelled")
    p.add_argument("--limit", type=int, default=30)
    p = add("verify", cmd_verify, "check whether jobs are real (verified / suspicious / scam / unknown)")
    p.add_argument("--jobs", required=True, help="comma-separated job ids")
    p = add("people", cmd_people, "find people (and verified emails) at a company")
    p.add_argument("--company", type=int, required=True)
    p = add("prepare", cmd_prepare, "build (or rebuild) an opportunity's package and ask for approval")
    p.add_argument("--opportunity", type=int, required=True)
    p = add("apply", cmd_apply, "submit an approved application (respects caps, quiet hours, live switches)")
    p.add_argument("--application", type=int, required=True)
    p = add("approve", cmd_approve, "approve an opportunity's package (owner only: asks you to type yes)")
    p.add_argument("--opportunity", type=int, required=True)
    add("live", cmd_live, "show the kill switch, autonomy, live switches, caps and quiet hours")
    brain = group("brain", "the agent's brain: reflection, sprints, evals, lessons")
    brain("reflect", cmd_brain_reflect, "daily reflection: propose lessons from outcomes")
    brain("sprint", cmd_brain_sprint, "weekly sprint: propose and evaluate playbook versions")
    p = brain("eval", cmd_brain_eval, "evaluate a playbook on its eval set")
    p.add_argument("--playbook", required=True)
    p = brain("lessons", cmd_brain_lessons, "list lessons")
    p.add_argument("--status", help="proposed | active | retired")
    p.add_argument("--limit", type=int, default=30)
    telegram = group("telegram", "phone notifications")
    telegram("test", cmd_telegram_test, "check the bot token, show chat ids, send a test message to your chat")


def load_cli(args: argparse.Namespace) -> Cli:
    # The demo is offline by definition: it must work without (and never touch) Supabase, LLM keys or Gmail. The
    # same holds for every command on the demo database (`--demo`): its synthetic rows (approved outreach, prepared
    # applications) must only ever meet the fakes, never the real Gmail client, browser or LLM provider.
    offline = bool(getattr(args, "offline", False)) or args.command == "demo" or bool(getattr(args, "demo", False))
    path = getattr(args, "settings", None)
    overrides = {"mode": "local"} if offline else {}
    settings = config.load_settings(path, **overrides)
    if offline:
        settings = offline_settings(settings)
    return Cli(settings=settings, offline=offline, demo=bool(getattr(args, "demo", False)), settings_path=path)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")      # Windows consoles: never crash on "→" or "₹"
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:                          # argparse already printed the usage message
        return EXIT_USAGE if exc.code not in (0, None) else EXIT_OK
    debug = bool(getattr(args, "debug", False))
    cli: Cli | None = None
    try:
        cli = load_cli(args)
        return args.func(cli, args)
    except NotInstalled as exc:
        say(getattr(args, "step", args.command), f"skipped: not installed ({exc})")
        return EXIT_MISSING
    except NotInteractive as exc:
        say(getattr(args, "step", args.command), f"refused: {exc}")
        return EXIT_FAIL
    except Exception as exc:  # noqa: BLE001 - one-line error for humans; --debug re-raises with the traceback
        if debug:
            raise
        print(f"{getattr(args, 'step', args.command)}: error: {type(exc).__name__}: {one_line(str(exc), 300)}",
              file=sys.stderr)
        return EXIT_FAIL
    finally:
        if cli is not None:
            cli.close()
