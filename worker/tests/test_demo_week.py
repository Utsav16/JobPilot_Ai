"""The offline demo (`jobpilot demo`): the real v2 agent works the synthetic world for a simulated week.

One CLI run is shared by the module (about 5 s); one more run checks that the demo is deterministic. The assertions
mirror what the dashboard needs: every stage the agent can rest in, every Next-up card, the four verdicts, every
email status, the brain's content, and the safety properties (no network, nothing outside data/demo*, nobody
emailed without a verified address).
"""
from __future__ import annotations

import contextlib
import io
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from jobpilot import cli, config, demo, recipients, schema
from jobpilot.agent.machine import STAGES
from jobpilot.brain import PLAYBOOK_NAMES
from jobpilot.demo.clock import EVENT_TIME
from jobpilot.store.local import LocalStore, normalize_ts

ENV = ["JOBPILOT_MODE", "JOBPILOT_OWNER_ID", "JOBPILOT_DATA_DIR", "JOBPILOT_SETTINGS", "LLM_PROVIDER",
       "EMBED_PROVIDER", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY",
       "GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN", "SENDER_EMAIL", "GITHUB_TOKEN",
       "BRAVE_API_KEY", "TAVILY_API_KEY", "HUNTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
TRANSIENT = {"qualified", "people_found", "prepared"}     # passed within one cycle (see story.py)


@dataclass
class Built:
    root: Path
    code: int
    printed: str
    export: dict[str, Any]
    settings: Any
    tables: dict[str, list[dict[str, Any]]]

    def rows(self, table: str, **where: Any) -> list[dict[str, Any]]:
        return [r for r in self.tables[table] if all(r.get(k) == v for k, v in where.items())]


def _settings_file(root: Path) -> Path:
    path = root / "settings.yaml"
    path.write_text(f"data_dir: {json.dumps(str(root / 'data'))}\n", encoding="utf-8")
    return path


@contextlib.contextmanager
def _isolated() -> Any:
    """No .env, no JOBPILOT_* or secret variables from the machine running the tests."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "_load_dotenv", lambda path: None)
        for var in ENV:
            mp.delenv(var, raising=False)
        yield mp


def _tables(settings: Any) -> dict[str, list[dict[str, Any]]]:
    store = demo.open_demo_store(settings)
    try:
        return {t: store.select(t) for t in schema.TABLES}
    finally:
        store.close()


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Built:
    root = tmp_path_factory.mktemp("demo-week")
    with _isolated():
        path = _settings_file(root)
        out = root / "public" / "demo.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--settings", str(path), "demo", "--out", str(out)])
        settings = config.load_settings(path, mode="local")
        return Built(root=root, code=code, printed=buf.getvalue(),
                     export=json.loads(out.read_text(encoding="utf-8")), settings=settings,
                     tables=_tables(settings))


def _ts(value: Any) -> datetime:
    return datetime.fromisoformat(normalize_ts(value))


def _end(built: Built) -> datetime:
    return _ts(built.export["generated_at"])


# --------------------------------------------------------------------------------------------- the CLI and export
def test_the_cli_runs_the_week_and_exports_it(built: Built) -> None:
    assert built.code == 0, built.printed
    lines = [ln.split(":", 1)[0] for ln in built.printed.splitlines()]
    assert lines[:6] == ["seed", "collect", "contacts", "screen", "decide", "ingest"]
    assert [f"day {d}" for d in range(1, 8)] == [ln for ln in lines if ln.startswith("day ")]
    assert {"brain", "world", "export", "demo"} <= set(lines)
    assert "error" not in built.printed.lower()
    doc = built.export
    assert set(doc) == {"generated_at", "owner_id", "tables", "note"} and doc["owner_id"] == "demo-user"
    assert "Synthetic" in doc["note"] and set(doc["tables"]) == set(schema.TABLES)
    assert doc["tables"]["opportunities"], "the dashboard's build:demo uses the export only when it has opportunities"
    assert all(c["embedding"] is None for c in doc["tables"]["chunks"])


def test_the_demo_clock_ends_on_a_wednesday_morning_with_a_fresh_heartbeat(built: Built) -> None:
    end = _end(built)
    local = end.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert (local.weekday(), local.hour, local.minute) == (2, 11, 0)
    assert local.date() < datetime.now(timezone.utc).astimezone(local.tzinfo).date()
    beats = sorted(_ts(r["started_at"]) for r in built.rows("agent_runs", kind="heartbeat"))
    assert beats[-1] == end, "export generated_at = the agent's last heartbeat (the dashboard shows 'running')"
    assert (beats[-1] - beats[0]) >= timedelta(days=6)


def test_no_timestamp_lies_in_the_future_of_the_demo_world(built: Built) -> None:
    end = _end(built) + timedelta(seconds=1)
    late = [(t, c, r.get(c)) for t, rows in built.tables.items() for r in rows
            for c, typ in schema.TABLES[t].items() if typ == "ts" and c in EVENT_TIME and r.get(c)
            and _ts(r[c]) > end]
    assert late == []
    days = {_ts(e["created_at"]).date() for e in built.tables["events"]}
    assert len(days) >= 6, "events are spread over the simulated week, not stamped with the wall clock"


# --------------------------------------------------------------------------------------------- what the screens need
def test_every_restable_stage_and_all_four_verdicts(built: Built) -> None:
    at_rest = {o["stage"] for o in built.tables["opportunities"]}
    assert set(STAGES) - TRANSIENT <= at_rest, set(STAGES) - TRANSIENT - at_rest
    assert {"discovered", "verified", "researched"} <= at_rest    # the last two cycles stopped at a task budget
    seen = {e["payload"].get("to") for e in built.rows("events", type="stage_changed")} | \
           {e["payload"].get("from") for e in built.rows("events", type="stage_changed")}
    assert set(STAGES) <= seen, set(STAGES) - seen
    assert {v["verdict"] for v in built.tables["verifications"]} == {"verified", "suspicious", "scam", "unknown"}
    closed = {o["closed_reason"] for o in built.rows("opportunities", stage="closed")}
    assert any(r.startswith("scam:") for r in closed) and any(r.startswith("skipped by owner") for r in closed)


def test_every_next_up_card_has_a_source(built: Built) -> None:
    """The dashboard's Next-up rules (dashboard/src/lib/nextup.ts), read from the data."""
    closed = {o["id"] for o in built.tables["opportunities"] if o["stage"] in ("rejected", "closed")}
    inbound = [m for m in built.rows("messages", direction="in") if not m["handled"]]
    assert any(m["classification"] == "interview_invite" for m in inbound)
    assert {"interested", "not_now", "offer", "recruiter"} <= {m["classification"] for m in inbound}
    apps = built.rows("applications", status="needs_human")
    assert any((a["error"] or "").startswith("dry run") for a in apps)
    assert any("CAPTCHA" in (a["error"] or "") and a["opportunity_id"] not in closed for a in apps)
    waiting = built.rows("opportunities", stage="awaiting_approval")
    assert waiting and all(o["approved_at"] is None for o in waiting)
    blocked = {o["job_id"]: o for o in built.rows("opportunities", stage="blocked")}
    verdicts = {v["job_id"]: v["verdict"] for v in built.tables["verifications"]}
    assert any(verdicts.get(j) == "suspicious" for j in blocked)
    assert any((o["blocked_reason"] or "").startswith("question:") for o in blocked.values())
    end = _end(built)
    follow = [o for o in built.rows("outreach", status="draft") if o["kind"] == "followup1"]
    assert follow and all(_ts(o["scheduled_for"]) <= end for o in follow)


def test_people_packages_and_the_recipient_rule(built: Built) -> None:
    contacts = {c["id"]: c for c in built.tables["contacts"]}
    assert {"verified", "risky", "invalid"} <= {c["email_status"] for c in contacts.values()}
    assert built.rows("outreach", channel="linkedin_manual")
    inbound = {recipients.normalize(m["from_addr"]) for m in built.rows("messages", direction="in")}
    for o in built.tables["outreach"]:
        if o["channel"] in ("email", "referral") and o["status"] in ("approved", "sent"):
            ok, why = recipients.email_ok(contacts.get(o["contact_id"]), to_email=o["to_email"], inbound=inbound)
            assert ok, (o["id"], why)
    risky = {c["email"] for c in contacts.values() if c["email_status"] in ("risky", "invalid") and c["email"]}
    assert not {o["to_email"] for o in built.tables["outreach"] if o["channel"] == "email"} & risky
    assert not {m["to_addr"] for m in built.rows("messages", direction="out")} & risky
    tailored = [r for r in built.tables["resume_versions"] if r["changes"]]
    assert any(r["checks"]["keywords"]["present"] and r["checks"]["keywords"]["missing"] for r in tailored)
    assert {"draft", "approved"} <= {r["status"] for r in built.tables["resume_versions"]}
    assert {"submitted", "needs_human", "prepared", "withdrawn"} <= {a["status"] for a in built.tables["applications"]}


def test_the_owner_acts_through_the_official_paths(built: Built) -> None:
    approved_by = {e["payload"].get("by") for e in built.rows("events", type="package_approved")}
    assert {"owner:dashboard", "owner:telegram"} <= approved_by
    assert built.rows("events", type="package_skipped")
    owner_tasks = [t for t in built.tables["tasks"] if (t["payload"] or {}).get("by") == "owner"]
    assert {(t["type"], t["status"]) for t in owner_tasks} == {("qualify", "done"), ("apply", "done")}
    manual = built.rows("applications", confirmation="submitted by the owner")
    assert len(manual) == 1 and manual[0]["status"] == "submitted"
    assert any(o["checks"].get("edits") for o in built.tables["outreach"]), "the owner's edit is in the brain's memory"
    assert built.rows("brain_lessons", source="owner")
    retired = built.rows("playbooks", name="write_email", status="retired")
    assert retired and retired[0]["eval_score"] is not None, "Claude Code's candidate went through the eval gate"
    answered = built.rows("notifications", channel="telegram", status="answered")
    assert answered and answered[0]["response"] == "approve"


def test_the_brain_screen_has_content(built: Built) -> None:
    kinds = {r["kind"] for r in built.tables["agent_runs"]}
    assert {"cycle", "heartbeat", "reflection", "sprint"} <= kinds
    assert {"active", "proposed"} <= {lesson["status"] for lesson in built.tables["brain_lessons"]}
    assert set(PLAYBOOK_NAMES) <= {r["playbook"] for r in built.tables["eval_runs"]}
    seeds = {r["name"]: r["status"] for r in built.tables["playbooks"] if r["version"] == 0}
    assert seeds == {name: "active" for name in PLAYBOOK_NAMES}, "version 0 (the seed file) is in use everywhere"
    notes = {(n["channel"], n["type"]) for n in built.tables["notifications"]}
    assert {("dashboard", "approval_request"), ("telegram", "approval_request"), ("dashboard", "alert"),
            ("dashboard", "digest")} <= notes
    assert {"done", "queued"} <= {t["status"] for t in built.tables["tasks"]}


def test_every_job_email_is_linked_and_codes_are_never_kept(built: Built) -> None:
    mail = built.rows("messages", direction="in")
    labels = {m["classification"] for m in mail}
    assert {"interested", "not_now", "interview_invite", "rejection", "offer", "job_alert", "verification_code",
            "recruiter", "application_ack"} <= labels
    for m in mail:
        if m["classification"] not in ("job_alert", "verification_code"):
            assert m["company_id"] is not None, m["subject"]
    code = built.rows("messages", classification="verification_code")[0]
    assert code["body"] is None and "482913" not in json.dumps(code)
    assert built.rows("jobs", source_kind="email_alert")
    stages = {o["company_id"]: o["stage"] for o in built.tables["opportunities"]}
    names = {c["name"]: c["id"] for c in built.tables["companies"]}
    assert stages[names["Tidewater Freight AI"]] == "offer"
    assert stages[names["Quillstack"]] == "interviewing"
    assert stages[names["Orbitline Mobility"]] == "rejected"
    rejected = [o for o in built.rows("outreach", company_id=names["Orbitline Mobility"]) if o["kind"] != "initial"]
    assert rejected == [], "a 'no' stops follow-ups for the whole company (constitution 3.2)"


def test_the_demo_stays_offline_and_in_its_own_folder(built: Built) -> None:
    data = built.root / "data"
    assert sorted(p.name for p in data.iterdir()) in (["demo", "demo.sqlite3"],
                                                       ["demo", "demo.sqlite3", "demo.sqlite3-shm",
                                                        "demo.sqlite3-wal"])
    assert not (data / "STOP").exists() and not (data / "profile").exists()
    assert (data / "demo" / ".jobpilot-demo").exists() and (data / "demo" / "reports").is_dir()
    assert sorted(p.name for p in built.root.iterdir()) == ["data", "public", "settings.yaml"]
    world = [ln for ln in built.printed.splitlines() if ln.startswith("world:")][0]
    assert "synthetic hosts" in world
    assert not built.rows("events", type="error") and not built.rows("tasks", status="failed")
    hosts = {e["payload"].get("url", "") for e in built.tables["events"]}
    assert not any("linkedin.com" in h and "/jobs/view/" not in h for h in hosts if h)


def test_two_runs_give_the_same_week(built: Built, tmp_path: Path) -> None:
    with _isolated():
        settings = config.load_settings(_settings_file(tmp_path), mode="local")
        again = demo.init(settings)
        tables = _tables(settings)
    assert again["ok"] and again["now"] == built.export["generated_at"]
    assert again["counts"] == {t: len(rows) for t, rows in built.tables.items()}

    def story(t: dict[str, list[dict[str, Any]]]) -> list[tuple[Any, ...]]:
        names = {c["id"]: c["name"] for c in t["companies"]}
        return sorted((names[o["company_id"]], o["stage"], o["priority"]) for o in t["opportunities"])

    assert story(tables) == story(built.tables)


# --------------------------------------------------------------------------------------------- guards
def test_the_demo_owner_keeps_the_safe_live_switches(built: Built) -> None:
    """The fakes ignore the switches; the demo database keeps the safe defaults (changing them is the owner's act)."""
    from jobpilot import live

    store = demo.open_demo_store(built.settings)
    try:
        assert live.switches(store, demo.demo_settings(built.settings)) == {
            "send_enabled": False, "send_to_self": True, "submit_enabled": False}
        assert live.autonomy(store, demo.demo_settings(built.settings)) == "approve_package"
    finally:
        store.close()


def test_every_command_on_the_demo_database_is_offline(tmp_path: Path) -> None:
    """`--demo send/apply/agent run` must only ever meet the fakes (no real Gmail, browser or LLM on demo rows)."""
    with _isolated():
        path = _settings_file(tmp_path)
        for argv in (["--demo", "send"], ["--demo", "apply", "--application", "1"], ["--demo", "agent", "run"]):
            loaded = cli.load_cli(cli.build_parser().parse_args(["--settings", str(path), *argv]))
            assert loaded.offline and loaded.demo and loaded.settings.llm.provider == "fake", argv
        assert not cli.load_cli(cli.build_parser().parse_args(["--settings", str(path), "send"])).offline


def test_owner_acts_are_simulated_only_in_the_demo_database(tmp_path: Path) -> None:
    with _isolated():
        settings = config.load_settings(_settings_file(tmp_path), mode="local")
    store = LocalStore(settings, path=tmp_path / "mine.sqlite3")
    try:
        with pytest.raises(RuntimeError, match="only in the demo database"):
            demo._require_demo(store)
    finally:
        store.close()


def test_the_demo_store_follows_the_demo_clock(tmp_path: Path) -> None:
    """Defaults follow the clock, an upsert that hits a row keeps created_at, wall-clock event times are pulled back,
    schedules in the future stay; without a clock the store is a plain LocalStore."""
    from jobpilot.demo.clock import DemoClock, DemoStore

    t0 = datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc)
    clock = DemoClock(t0)
    settings = config.Settings().model_copy(update={"owner_id": "demo-user", "data_dir": tmp_path})
    store = DemoStore(settings, path=tmp_path / "demo.sqlite3", clock=clock)
    try:
        doc = store.upsert("documents", [{"kind": "note", "title": "t", "content": "a"}])[0]
        clock.set(t0 + timedelta(days=1))
        again = store.upsert("documents", [{"kind": "note", "title": "t", "content": "b"}])[0]
        assert (doc["created_at"], again["created_at"]) == (normalize_ts(t0), normalize_ts(t0))
        assert again["updated_at"] == normalize_ts(t0 + timedelta(days=1))
        wall = datetime.now(timezone.utc)
        task = store.insert("tasks", [{"type": "inbox", "run_after": normalize_ts(t0 + timedelta(days=9)),
                                       "locked_at": normalize_ts(wall)}])[0]
        assert task["created_at"] == normalize_ts(t0 + timedelta(days=1))
        assert task["locked_at"] == normalize_ts(t0 + timedelta(days=1))          # wall clock pulled back
        assert task["run_after"] == normalize_ts(t0 + timedelta(days=9))          # a schedule may be in the future
        with pytest.raises(ValueError, match="cannot go back"):
            clock.set(t0)
        store.sim_clock = None
        assert store.clock() is None                                              # no heartbeat yet
    finally:
        store.close()
