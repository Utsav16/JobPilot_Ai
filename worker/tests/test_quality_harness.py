"""`jobpilot.quality.run` and the `quality` CLI command: reports, the sandbox, no network, lying writers restored."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from jobpilot import quality
from jobpilot.ai import client as ai_client
from jobpilot.cli import main
from jobpilot.config import Settings
from jobpilot.quality import common, writing


def test_run_writes_markdown_and_json_for_one_stage(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", profile_dir=tmp_path / "no-profile")
    report = quality.run(settings, stages=["people"], split="test", out_dir=tmp_path / "out")
    md = Path(report["files"]["markdown"]).read_text(encoding="utf-8")
    data = json.loads(Path(report["files"]["json"]).read_text(encoding="utf-8"))
    assert report["ok"] is True and report["network_attempts"] == 0 and data["stages"]["people"]["ok"] is True
    assert "| decision_maker_top2 | test |" in md and "PASS" in md
    assert not (tmp_path / "data").exists() or not any((tmp_path / "data").iterdir()), "nothing in the owner's data"


def test_unknown_stage_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown stage"):
        quality.run(Settings(data_dir=tmp_path), stages=["everything"], out_dir=tmp_path)


def test_cli_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["quality", "--stage", "people", "--split", "dev", "--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "quality people:" in out and (tmp_path / "quality-report.md").exists()


def test_sandbox_is_offline_and_fictional() -> None:
    with common.sandbox() as s:
        assert s.llm.provider == "fake" and s.embed.provider == "hash" and s.search.provider == "fake"
        assert s.profile_dir == common.EXAMPLE_PROFILE and s.anthropic_api_key is None and s.gmail_refresh_token is None
        assert "jobpilot-quality-" in str(s.data_dir)
    with common.no_network() as attempts:
        with pytest.raises(httpx.ConnectError):
            httpx.Client().get("https://example.com/")
    assert attempts == ["example.com"]


def test_the_lying_writer_hook_is_always_removed() -> None:
    original = ai_client.get_llm
    with pytest.raises(RuntimeError):
        with writing.lying("write", "invented_number"):
            assert ai_client.get_llm is not original
            raise RuntimeError("boom")
    assert ai_client.get_llm is original
