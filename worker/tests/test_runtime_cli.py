"""CLI v2 (CONTRACTS §20): agent run/status/stop/start, tasks, live, approve, prepare, brain, telegram, exit codes."""
from __future__ import annotations

import json
import sys
import types

import pytest
from test_runtime_helpers import NOW, FakeTeams, ready_package, seed_job, seed_opportunity

from jobpilot import cli, config, live
from jobpilot.store.local import LocalStore

HIDE = ["brain", "brain.reflect", "brain.sprint", "brain.evals", "inbox", "outreach", "gmail", "report", "verify",
        "people", "search", "research", "ideas", "learn", "apply"]


@pytest.fixture()
def settings_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_load_dotenv", lambda path: None)
    for var in ["JOBPILOT_MODE", "JOBPILOT_OWNER_ID", "JOBPILOT_DATA_DIR", "JOBPILOT_SETTINGS", "LLM_PROVIDER",
                "EMBED_PROVIDER", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET",
                "GMAIL_REFRESH_TOKEN", "SENDER_EMAIL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "BRAVE_API_KEY",
                "TAVILY_API_KEY", "HUNTER_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN"]:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "settings.yaml"
    path.write_text(f"data_dir: {json.dumps(str(tmp_path / 'data'))}\nsources_path: "
                    f"{json.dumps(str(tmp_path / 'sources.yaml'))}\nprofile_dir: "
                    f"{json.dumps(str(config.REPO_ROOT / 'profile.example'))}\n", encoding="utf-8")
    return path


@pytest.fixture()
def hidden(monkeypatch):
    """Other teams' modules look not installed (deterministic, whatever has landed)."""
    for name in HIDE:
        monkeypatch.setitem(sys.modules, f"jobpilot.{name}", None)


def open_store(settings_file) -> LocalStore:
    return LocalStore(config.load_settings(settings_file, mode="local"))


def run(settings_file, *args: str) -> int:
    return cli.main(["--offline", "--settings", str(settings_file), *args])


def owner_at_terminal(monkeypatch, answer: str = "yes") -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)


def test_agent_run_once_offline(settings_file, hidden, capsys):
    store = open_store(settings_file)
    seed_job(store, status="new")
    store.close()
    assert run(settings_file, "agent", "run", "--once") == 0
    out = capsys.readouterr().out
    assert "agent run:" in out and "collect" in out
    store = open_store(settings_file)
    try:
        kinds = [r["kind"] for r in store.select("agent_runs", order="id")]
        assert kinds == ["cycle", "heartbeat"]
        assert store.select("jobs")[0]["status"] in ("shortlisted", "filtered_out")        # screened
    finally:
        store.close()


def test_agent_stop_start_and_status(settings_file, hidden, monkeypatch, capsys):
    assert run(settings_file, "agent", "stop") == 0
    assert "stopped" in capsys.readouterr().out
    s = config.load_settings(settings_file, mode="local")
    assert live.stop_file(s).exists()
    store = open_store(settings_file)
    assert not live.agent_enabled(store, s)
    store.close()
    assert run(settings_file, "agent", "run", "--once") == 1
    assert "only you turn it back on" in capsys.readouterr().out
    assert run(settings_file, "agent", "start") == 1                       # no terminal: refused
    assert "refused: this is the owner's act" in capsys.readouterr().out
    assert live.stop_file(s).exists()
    owner_at_terminal(monkeypatch, "no")
    assert run(settings_file, "agent", "start") == 1
    assert live.stop_file(s).exists()
    owner_at_terminal(monkeypatch, "yes")
    assert run(settings_file, "agent", "start") == 0
    assert not live.stop_file(s).exists()
    store = open_store(settings_file)
    try:
        assert live.agent_enabled(store, s)
        states = [e["payload"]["state"] for e in store.select("events", {"type": "kill_switch"}, order="id")]
        assert states == ["stopped", "released"]
    finally:
        store.close()
    capsys.readouterr()
    assert run(settings_file, "agent", "status") == 0
    out = capsys.readouterr().out
    assert "agent: enabled" in out and "live: stage 1 (read-only" in out and "today:" in out


def test_approve_needs_the_owner_at_a_terminal(settings_file, monkeypatch, capsys):
    store = open_store(settings_file)
    w = ready_package(store)
    store.close()
    assert run(settings_file, "approve", "--opportunity", str(w["opp"]["id"])) == 1
    out = capsys.readouterr().out
    assert "Approve package: Forward Deployed Engineer" in out and "refused" in out
    store = open_store(settings_file)
    assert store.select("opportunities")[0]["approved_at"] is None
    assert store.count("outreach", {"status": "approved"}) == 0
    store.close()
    owner_at_terminal(monkeypatch)
    assert run(settings_file, "approve", "--opportunity", str(w["opp"]["id"])) == 0
    assert "approved: 1 message(s), 1 LinkedIn draft(s) to paste yourself" in capsys.readouterr().out
    store = open_store(settings_file)
    try:
        assert store.select("events", {"type": "package_approved"})[0]["payload"]["by"] == "owner:cli"
    finally:
        store.close()
    assert run(settings_file, "approve", "--opportunity", str(w["opp"]["id"])) == 0      # already approved
    assert "already approved" in capsys.readouterr().out


def test_live_and_tasks(settings_file, capsys):
    assert run(settings_file, "live") == 0
    out = capsys.readouterr().out
    assert "send_enabled=false send_to_self=true submit_enabled=false -> stage 1" in out
    assert "quiet hours 21:00-08:00" in out
    store = open_store(settings_file)
    from jobpilot.agent import queue
    queue.enqueue(store, "collect", run_after=NOW)
    t = queue.enqueue(store, "verify", run_after=NOW, dedupe=False)
    queue.claim(store, runner="r", types=["verify"], now=NOW)
    queue.block(store, t["id"], "module jobpilot.verify not available yet")
    store.close()
    assert run(settings_file, "tasks") == 0
    out = capsys.readouterr().out
    assert "blocked" in out and "module jobpilot.verify not available yet" in out and "tasks: 2 shown" in out
    assert run(settings_file, "tasks", "--status", "queued") == 0
    assert "tasks: 1 shown with status queued" in capsys.readouterr().out
    assert run(settings_file, "tasks", "--status", "nope") == 1


def test_missing_modules_exit_3(settings_file, hidden, capsys):
    assert run(settings_file, "verify", "--jobs", "1") == cli.EXIT_MISSING
    assert "verify: skipped: not installed (jobpilot.verify.check_job" in capsys.readouterr().out
    assert run(settings_file, "people", "--company", "1") == cli.EXIT_MISSING
    assert run(settings_file, "brain", "reflect") == cli.EXIT_MISSING
    assert "brain reflect: skipped: not installed" in capsys.readouterr().out
    assert run(settings_file, "brain", "sprint") == cli.EXIT_MISSING
    assert run(settings_file, "brain", "eval", "--playbook", "write_email") == cli.EXIT_MISSING
    assert run(settings_file, "apply", "--application", "1") == cli.EXIT_MISSING
    assert run(settings_file, "agent") == cli.EXIT_USAGE                     # an action is required


def test_prepare_from_the_terminal(settings_file, monkeypatch, capsys):
    teams = FakeTeams()
    for name, fns in {"resume": {"tailor": teams.tailor}, "apply": {"detect_ats": teams.detect_ats,
                                                                   "prepare": teams.prepare_application},
                      "outreach": {"draft": teams.draft}}.items():
        module = types.ModuleType(f"jobpilot.{name}")
        for attr, fn in fns.items():
            setattr(module, attr, fn)
        monkeypatch.setitem(sys.modules, f"jobpilot.{name}", module)
    store = open_store(settings_file)
    company, job = seed_job(store)
    from test_runtime_helpers import seed_contact
    seed_contact(store, company)
    opp = seed_opportunity(store, job, stage="people_found")
    store.close()
    assert run(settings_file, "prepare", "--opportunity", str(opp["id"])) == 0
    out = capsys.readouterr().out
    assert "prepare: opportunity" in out and "awaiting_approval" in out and "1 message(s), 1 LinkedIn draft(s)" in out


def test_brain_lessons_and_telegram_test(settings_file, capsys):
    store = open_store(settings_file)
    store.insert("brain_lessons", [{"text": "Short subject lines get more replies.", "support": 3, "status": "active"},
                                   {"text": "Founders answer on Tuesdays.", "support": 1}])
    store.close()
    assert run(settings_file, "brain", "lessons") == 0
    out = capsys.readouterr().out
    assert "[active] global (+3/-0) Short subject lines" in out and "brain lessons: 2 lesson(s)" in out
    assert run(settings_file, "brain", "lessons", "--status", "proposed") == 0
    assert "1 lesson(s)" in capsys.readouterr().out
    assert run(settings_file, "telegram", "test") == 0                       # offline: the fake bot
    out = capsys.readouterr().out
    assert "bot @jobpilot_fake_bot reachable" in out and "TELEGRAM_CHAT_ID is not set" in out
    assert cli.main(["--settings", str(settings_file), "telegram", "test"]) == 1      # live without a token
    assert "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().out


def test_doctor_shows_the_constitution_and_the_agent(settings_file, capsys):
    assert run(settings_file, "doctor") == 0
    out = capsys.readouterr().out
    assert "[OK  ] constitution:" in out and "sha256" in out
    assert "[INFO] agent: enabled; autonomy approve_package; stage 1 (read-only" in out
    assert "agent modules:" in out and "TELEGRAM_BOT_TOKEN: missing" in out
