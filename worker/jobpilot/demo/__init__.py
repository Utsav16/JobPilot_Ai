"""`jobpilot demo`: build data/demo.sqlite3 from a synthetic world and let the real v2 agent work it for a week.

Contract (CONTRACTS §4): `init(settings) -> dict` with `steps` (one line each for the CLI) and `counts` (rows per
table). The demo
* never touches the network: boards, feeds, company sites, RDAP, DNS-over-HTTPS, news, GitHub and HN search are
  served by an in-process transport (`demo.net`), and search, the email finder, Gmail, the browser and Telegram are
  the agent's own fakes;
* never touches the owner's real data: its own SQLite file, owner id `demo-user`, and its own folder `data/demo/`
  (a copy of `profile.example/`, sources.yaml, Connections.csv, and whatever the agent writes: resumes, form
  screenshots, reports, the search cache, the Telegram offset). The real `profile/`, `data/STOP` and the owner's
  database are never read or written;
* runs the real pipeline: seed → collect → contacts (the owner's LinkedIn export) → screen → the owner pursues and
  skips → ingest the profile, then `agent.runner.run_cycle` over seven simulated days (`demo.story`), with the
  owner's acts in between, then the brain (reflection, sprint, evals) where the runner has not done it yet;
* runs on simulated time (`demo.clock`), so two runs give the same week, the same rows and the same counts.
"""
from __future__ import annotations

import shutil
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import events, schema
from ..collect.normalize import iso, utcnow
from ..config import REPO_ROOT, Settings
from ..daily import Context, StepResult, offline_settings, optional, run_step
from ..store.base import Store
from .clock import DemoClock, DemoStore, simulation
from .net import fake_browser, fake_finder, fake_search, http_client
from .story import REPLIES, Week, demo_end, play
from .world import COMPANIES, CONNECTIONS_CSV, World, sources_yaml

DEMO_OWNER = "demo-user"
DEMO_SENDER = "asha.rao@example.com"       # the fictional owner in profile.example/facts.yaml
DEMO_CHAT = "1001"                         # FakeTelegram's chat id (the "owner's" chat)
DEMO_TZ = "Asia/Kolkata"                  # the fictional owner lives in Bengaluru
NOTE = ("Synthetic demo world built by `jobpilot demo`: fictional companies and people, fake LLM, FakeGmail, "
        "FakeBrowser and FakeTelegram. Nothing here was sent or submitted anywhere.")
PURSUE = 3
MARKER = ".jobpilot-demo"


@dataclass(frozen=True)
class DemoPaths:
    db: Path
    root: Path

    @property
    def profile_dir(self) -> Path:
        return self.root / "profile"

    @property
    def sources(self) -> Path:
        return self.root / "sources.yaml"

    @property
    def connections(self) -> Path:
        return self.root / "Connections.csv"


def demo_paths(settings: Any) -> DemoPaths:
    return DemoPaths(db=Path(settings.data_dir) / "demo.sqlite3", root=Path(settings.data_dir) / "demo")


DEMO_MIN_SCORE = 55.0


def demo_settings(settings: Any) -> Any:
    """Settings for the demo world. Only where the files go (`data_dir`) and the brain folder (constitution,
    playbooks, eval sets) come from the owner's settings; everything else is the default configuration, so the week
    is the same on every machine whatever the owner's settings.yaml says: local mode, the demo owner in Bengaluru
    time, the demo's profile/sources/data folder, offline providers (fake LLM, hash embeddings, fake search and
    email finder), no Gmail or API keys, and Telegram on (FakeTelegram only; there is no real token)."""
    paths = demo_paths(settings)
    s = offline_settings(Settings().model_copy(update={
        "mode": "local", "owner_id": DEMO_OWNER, "timezone": DEMO_TZ, "profile_dir": paths.profile_dir,
        "sources_path": paths.sources, "data_dir": paths.root, "brain_dir": Path(settings.brain_dir),
        "telegram_chat_id": DEMO_CHAT, "telegram_bot_token": "offline-demo-no-token"}))
    # The story was written for a strong-match bar of 55. Tuning may move the default (it is 50 since 17 Dec 2026,
    # docs/TUNING.md); pinning it here keeps the demo week the same when defaults are re-tuned.
    return s.model_copy(update={"notify": s.notify.model_copy(update={"telegram": True}),
                                "preferences": s.preferences.model_copy(update={"min_score": DEMO_MIN_SCORE})})


def open_demo_store(settings: Any) -> DemoStore:
    """The demo database (built by `init`), for `jobpilot --demo <command>` and the export."""
    return DemoStore(demo_settings(settings), path=demo_paths(settings).db, note=NOTE)


def _check_demo_db(db: Path) -> None:
    """Refuse to replace a database that holds anything but demo rows (it might be the owner's real data)."""
    if not db.exists():
        return
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            foreign = sum(conn.execute(f'SELECT COUNT(*) FROM "{t}" WHERE owner_id <> ?', (DEMO_OWNER,)).fetchone()[0]
                          for t in schema.TABLES if t in tables)
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise RuntimeError(f"{db} is not a readable demo database ({exc}); move it away and run the demo again") \
            from exc
    if foreign:
        raise RuntimeError(f"{db} contains {foreign} rows that are not demo data; refusing to replace it. "
                           "Move it away (it may be real data) and run the demo again.")


def _reset(paths: DemoPaths) -> None:
    """Replace the previous demo (database + WAL files + demo folder) after checking they really are the demo's."""
    _check_demo_db(paths.db)
    if paths.root.exists() and not (paths.root / MARKER).exists():
        raise RuntimeError(f"{paths.root} exists but was not created by `jobpilot demo`; move it away first")
    example = REPO_ROOT / "profile.example"
    if not (example / "facts.yaml").exists():
        raise FileNotFoundError(f"{example / 'facts.yaml'} is missing; the demo profile is copied from there")
    for suffix in ("", "-wal", "-shm"):
        Path(str(paths.db) + suffix).unlink(missing_ok=True)
    if paths.root.exists():
        shutil.rmtree(paths.root)
    paths.root.mkdir(parents=True)
    (paths.root / MARKER).write_text("Created by `jobpilot demo` (synthetic data); safe to delete.\n", encoding="utf-8")
    shutil.copytree(example, paths.profile_dir)
    paths.sources.write_text(sources_yaml(), encoding="utf-8")
    paths.connections.write_text(CONNECTIONS_CSV, encoding="utf-8")


def _require_demo(store: Store) -> None:
    """Owner actions are simulated only inside the demo world, never on real data."""
    if store.owner_id != DEMO_OWNER or not isinstance(store, DemoStore) or Path(store.path).name != "demo.sqlite3":
        raise RuntimeError("owner actions are simulated only in the demo database")


# --------------------------------------------------------------------------------------------- setup steps
def _seed(store: Store, settings: Any) -> StepResult:
    store.upsert("settings", [{"daily_send_cap": settings.caps.send_per_day,
                               "preferences": settings.preferences.model_dump(),
                               "scoring_weights": settings.weights.model_dump()}])
    rows = [{"name": c.name, "domain": c.domain, "website": f"https://{c.domain}", "stage": c.stage, "hq": c.hq,
             "size_hint": c.size, "domain_tags": list(c.tags), "remote_policy": None,
             "notes": f"Demo company (fictional). Builds {c.product}."} for c in COMPANIES if c.listed]
    store.upsert("companies", rows)
    return StepResult("ok", f"{len(rows)} fictional companies; the owner's settings at their safe defaults")


def _collect(store: Store, settings: Any, http: Any) -> StepResult:
    from .. import collect
    from ..contacts import relink_contacts

    r = collect.run(store, settings, http=http)
    relink_contacts(store)
    return StepResult("ok", f"{r['fetched']} postings read, {r['kept']} AI roles kept, {r['new']} new jobs",
                      {k: v for k, v in r.items() if k != "sources"})


def _contacts(store: Store, paths: DemoPaths) -> StepResult:
    from ..contacts import import_linkedin_csv

    imported = import_linkedin_csv(store, paths.connections)
    return StepResult("ok", f"{imported} contacts from the owner's LinkedIn export (Connections.csv); the agent "
                            "finds everyone else")


def _screen(store: Store, settings: Any) -> StepResult:
    from .. import screen

    r = screen.run(store, settings)
    return StepResult("ok", f"{r['shortlisted']} shortlisted, {r['filtered_out']} filtered out", r)


def _owner_decides(store: Store, now: datetime) -> StepResult:
    """One role per company: pursue the best role at each of the top companies, skip the next company's best role
    (not a fit), and skip every other role at a company whose best role is kept (as the dashboard would)."""
    from ..daily import top_matches

    _require_demo(store)
    best: dict[str, dict] = {}
    others: list[dict] = []
    for m in top_matches(store, n=200):
        if m["company"] not in best:
            best[m["company"]] = m
        else:
            others.append(m)
    ranked = list(best.values())
    pursue, skip = ranked[:PURSUE], ranked[PURSUE:PURSUE + 1] + others
    stamp = iso(now)
    for m, decision in [(m, "pursue") for m in pursue] + [(m, "skip") for m in skip]:
        job = store.update("jobs", {"id": m["job_id"]}, {"status": "pursuing" if decision == "pursue" else "skipped"})[0]
        store.update("matches", {"job_id": m["job_id"]}, {"decided": decision, "decided_at": stamp})
        events.log(store, "pursued" if decision == "pursue" else "skipped", company_id=job["company_id"],
                   job_id=job["id"], by="owner:dashboard", title=job["title"])
    names = ", ".join(f"{m['title']} @ {m['company']}" for m in pursue)
    return StepResult("ok", f"pursuing {names}; skipped {len(skip)} (one role per company)")


def _ai(module: str, attr: str, call: Any) -> StepResult:
    fn = optional(module, attr)
    if fn is None:
        return StepResult("skipped", f"skipped: not installed (jobpilot.{module})")
    result = call(fn)
    return StepResult("ok", f"{result} profile chunks indexed" if isinstance(result, int) else str(result), result)


# --------------------------------------------------------------------------------------------- the brain
def _brain(store: Store, settings: Any, now: datetime) -> StepResult:
    """The brain's view of the week: today's reflection, a sprint if the runner did not run one, and an eval run
    for every playbook that has none yet."""
    from ..brain import PLAYBOOK_NAMES

    done: list[str] = []
    reflect = optional("brain.reflect", "daily")
    if reflect is not None:
        r = reflect(store, settings, now=now)
        done.append(f"reflection: {r.get('summary') or 'done'}" if isinstance(r, dict) else "reflection")
    week_ago = now - timedelta(days=7)
    sprints = [r for r in store.select("agent_runs", {"kind": "sprint"})
               if (r.get("started_at") or "") >= iso(week_ago)]
    sprint = optional("brain.sprint", "weekly")
    if sprint is not None and not sprints:
        sprint(store, settings, now=now)
        done.append("sprint")
    elif sprints:
        done.append(f"sprint already run by the agent ({len(sprints)})")
    run_eval = optional("brain.evals", "run")
    evaluated = {r["playbook"] for r in store.select("eval_runs")}
    missing = [p for p in PLAYBOOK_NAMES if p not in evaluated]
    if run_eval is not None:
        for name in missing:
            run_eval(store, settings, name)
        done.append(f"evals: {len(missing)} playbook(s) evaluated now, {len(evaluated)} by the sprint")
    counts = {t: store.count(t) for t in ("brain_lessons", "playbooks", "eval_runs")}
    return StepResult("ok", "; ".join(done) + f" ({counts['brain_lessons']} lessons, {counts['playbooks']} playbook "
                            f"versions, {counts['eval_runs']} eval runs)", counts)


# --------------------------------------------------------------------------------------------- init
def init(settings: Any) -> dict[str, Any]:
    """Build the demo database and run the week over it (see module docstring). Returns a summary."""
    started = time.monotonic()
    paths = demo_paths(settings)
    s = demo_settings(settings)
    _reset(paths)                      # the safety checks come first: nothing else runs on a foreign database

    from ..gmail import FakeGmail
    from ..notify.telegram import FakeTelegram

    end = demo_end(s, utcnow())
    clock = DemoClock(end - timedelta(days=6, hours=3))          # Thursday 08:00 in the owner's time zone
    world = World(start=clock())
    store = DemoStore(s, path=paths.db, clock=clock, note=NOTE)
    http, transport = http_client(world, s)
    clients = {"http": http, "gmail": FakeGmail(script=REPLIES, me=DEMO_SENDER, clock=clock),
               "browser": fake_browser(), "search": fake_search(world), "finder": fake_finder(),
               "telegram": FakeTelegram(chat_id=DEMO_CHAT, clock=clock.timestamp)}
    week = Week(store=store, settings=s, clock=clock, clients=clients, end=end, require_demo=_require_demo)
    ctx = Context(store=store, settings=s, now=clock(), offline=True, http=http, gmail=clients["gmail"])
    setup: list[tuple[str, Any]] = [
        ("seed", lambda c: _seed(store, s)),
        ("collect", lambda c: _collect(store, s, http)),
        ("contacts", lambda c: _contacts(store, paths)),
        ("screen", lambda c: _screen(store, s)),
        ("decide", lambda c: _owner_decides(store, clock())),
        ("ingest", lambda c: _ai("rag", "ingest_profile", lambda fn: fn(store, s))),
    ]
    steps: dict[str, StepResult] = {}
    try:
        with simulation() as vt:
            for name, fn in setup:
                steps[name] = run_step(name, fn, ctx)
            play(week, steps)
            steps["brain"] = run_step("brain", lambda c: _brain(store, s, clock()), ctx)
        store.sim_clock = None                                    # from now on clock() = the last heartbeat
        counts = {t: store.count(t) for t in schema.TABLES}
        steps["world"] = StepResult("ok", f"simulated {iso(world.start)} to {iso(clock())} in "
                                          f"{time.monotonic() - started:.1f} s; {sum(transport.hits.values())} "
                                          f"requests to {len(transport.hits)} synthetic hosts, "
                                          f"{vt.slept:.0f} s of polite waiting done in simulated time",
                                    {"hits": dict(sorted(transport.hits.items())), "end": iso(end)})
    finally:
        store.close()
        http.close()
        transport.close()
    return {"db": str(paths.db), "owner_id": DEMO_OWNER, "profile_dir": str(paths.profile_dir),
            "now": iso(end), "ok": not any(r.status == "error" for r in steps.values()),
            "steps": {k: v.as_dict() for k, v in steps.items()}, "counts": counts}


__all__ = ["DEMO_OWNER", "DemoPaths", "DemoStore", "demo_paths", "demo_settings", "init", "open_demo_store"]
