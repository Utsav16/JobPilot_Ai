"""CLI smoke tests (offline): doctor, exit codes, the demo's safety guards (the demo itself: test_demo_week.py)."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

import pytest
from core_helpers import FIXTURES

from jobpilot import cli, config, demo

AI_MODULES = ["rag", "research", "ideas", "outreach", "inbox", "learn", "resume", "report", "gmail", "ai"]
SECRET_ENV = {"SUPABASE_SERVICE_ROLE_KEY": "srv-key-SECRET-0001", "GEMINI_API_KEY": "AIza-SECRET-0002",
              "ANTHROPIC_API_KEY": "sk-ant-SECRET-0003", "GMAIL_CLIENT_SECRET": "gmail-SECRET-0004",
              "GMAIL_REFRESH_TOKEN": "1//SECRET-0005"}


@pytest.fixture()
def settings_file(tmp_path, monkeypatch):
    """A settings YAML under tmp_path; .env and JOBPILOT_* variables are kept out of the test."""
    monkeypatch.setattr(config, "_load_dotenv", lambda path: None)
    for var in ["JOBPILOT_MODE", "JOBPILOT_OWNER_ID", "JOBPILOT_DATA_DIR", "JOBPILOT_SETTINGS", "LLM_PROVIDER",
                "EMBED_PROVIDER", "SUPABASE_URL", "GMAIL_CLIENT_ID", "SENDER_EMAIL", "GITHUB_TOKEN", *SECRET_ENV]:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "settings.yaml"
    path.write_text(f"data_dir: {json.dumps(str(tmp_path / 'data'))}\nsources_path: "
                    f"{json.dumps(str(tmp_path / 'sources.yaml'))}\n", encoding="utf-8")
    return path


@pytest.fixture()
def no_ai(monkeypatch):
    for name in AI_MODULES:
        monkeypatch.setitem(sys.modules, f"jobpilot.{name}", None)


def test_demo_refuses_to_replace_a_database_with_real_rows(tmp_path, settings_file, no_ai, capsys):
    db = tmp_path / "data" / "demo.sqlite3"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE jobs (owner_id TEXT)")
    conn.execute("INSERT INTO jobs VALUES ('real-owner-uuid')")
    conn.commit()
    conn.close()
    assert cli.main(["--settings", str(settings_file), "demo", "--no-export"]) == 1
    assert "refusing to replace it" in capsys.readouterr().err
    assert db.exists()


def test_demo_refuses_a_foreign_demo_folder(tmp_path, settings_file, no_ai):
    folder = tmp_path / "data" / "demo"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not created by `jobpilot demo`"):
        demo.init(config.load_settings(settings_file, mode="local"))
    assert (folder / "notes.txt").exists()


def test_doctor_reports_presence_never_values(tmp_path, settings_file, monkeypatch, capsys):
    for var, value in SECRET_ENV.items():
        monkeypatch.setenv(var, value)
    code = cli.main(["--settings", str(settings_file), "doctor"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "[OK  ] GEMINI_API_KEY: present" in out and "[INFO] GMAIL_CLIENT_ID: missing" in out
    assert "[OK  ] store: LocalStore reachable (0 jobs, 0 matches)" in out
    assert "profile:" in out and "sources:" in out and "modules:" in out
    for value in SECRET_ENV.values():
        assert value not in out


def test_doctor_fails_when_a_required_key_is_missing(tmp_path, settings_file, capsys):
    settings_file.write_text(settings_file.read_text(encoding="utf-8") + "llm: {provider: gemini}\n",
                             encoding="utf-8")
    assert cli.main(["--settings", str(settings_file), "doctor"]) == 1
    assert "[FAIL] GEMINI_API_KEY: missing (required)" in capsys.readouterr().out
    assert cli.main(["--offline", "--settings", str(settings_file), "doctor"]) == 0     # offline: fake LLM


def test_exit_codes(settings_file, no_ai, capsys):
    assert cli.main(["--offline", "--settings", str(settings_file), "research"]) == cli.EXIT_MISSING
    assert "research: skipped: not installed" in capsys.readouterr().out
    assert cli.main(["--offline", "--settings", str(settings_file), "no-such-command"]) == cli.EXIT_USAGE
    assert cli.main(["--offline", "--settings", str(settings_file), "screen"]) == 0
    assert cli.main(["--offline", "--settings", str(settings_file), "collect"]) == 0     # offline: skipped
    assert "collect: skipped: offline" in capsys.readouterr().out
    assert cli.main(["--offline", "--settings", str(settings_file), "screen", "--jobs", "x"]) == cli.EXIT_FAIL


def test_import_connections_and_daily(settings_file, no_ai, capsys):
    args = ["--offline", "--settings", str(settings_file)]
    assert cli.main(args + ["import-connections", str(FIXTURES / "linkedin_connections.csv")]) == 0
    assert "3 contacts written" in capsys.readouterr().out
    assert cli.main(args + ["daily"]) == 0
    out = capsys.readouterr().out
    assert "collect: skipped: offline (no network)" in out and "JobPilot daily -" in out


def test_options_work_after_the_command(settings_file, no_ai, capsys):
    assert cli.main(["screen", "--offline", "--settings", str(settings_file)]) == 0
    assert "screen: 0 screened" in capsys.readouterr().out


def test_module_entry_point_runs(tmp_path, settings_file):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JOBPILOT_", "SUPABASE_", "GMAIL_"))}
    env.update(JOBPILOT_DATA_DIR=str(tmp_path / "data"), JOBPILOT_MODE="local")
    proc = subprocess.run([sys.executable, "-I", "-m", "jobpilot", "--offline", "--settings", str(settings_file),
                           "doctor"], capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "doctor: all required checks passed" in proc.stdout


def test_doctor_reports_a_module_that_fails_to_import(settings_file, monkeypatch, capsys):
    real = cli.optional

    def flaky(module, attr):
        if module == "ai":
            raise ImportError("No module named 'anthropic'")
        return real(module, attr)

    monkeypatch.setattr(cli, "optional", flaky)
    assert cli.main(["--offline", "--settings", str(settings_file), "doctor"]) == 1
    assert "[FAIL] modules: import errors: jobpilot.ai (ImportError: No module named 'anthropic')" in \
        capsys.readouterr().out
