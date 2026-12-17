"""Apply-team test helpers (scripted LLM, worlds, polite HTTP doubles) and tests of `jobpilot.apply.common`.

Everything is offline: FakeStore (strict schema), httpx.MockTransport, FakeBrowser and the fake LLM. People and
companies are fictional (`profile.example`, `.example` domains).
"""
from __future__ import annotations

import json
import re
import sys
import types
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from ai_fakes import make_settings
from jobpilot.ai import client as ai_client
from jobpilot.ai.providers.fake import FakeProvider
from jobpilot.ai.types import Completion
from jobpilot.apply import common
from jobpilot.collect.http import PoliteClient

try:
    from ops_fakes import FakeStore as _StrictStore
except ImportError:  # tests/ became a package
    from tests.ops_fakes import FakeStore as _StrictStore

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _widen(where: dict[str, Any] | None) -> dict[str, Any] | None:
    """Date-only bounds ('2026-12-15', the AI budget's coarse filter) as midnight UTC timestamps."""
    if not where:
        return where
    out = {}
    for col, cond in where.items():
        if isinstance(cond, tuple) and len(cond) == 2 and isinstance(cond[1], str) and _DATE_ONLY.match(cond[1]):
            cond = (cond[0], cond[1] + "T00:00:00+00:00")
        out[col] = cond
    return out


class FakeStore(_StrictStore):
    """ops' strict FakeStore, plus date-only range bounds (used by `ai.support.select_since`)."""

    def select(self, table: str, where: dict[str, Any] | None = None, order: str | None = None, desc: bool = False,
               limit: int | None = None) -> list[dict[str, Any]]:
        return super().select(table, _widen(where), order=order, desc=desc, limit=limit)

    def count(self, table: str, where: dict[str, Any] | None = None) -> int:
        return super().count(table, _widen(where))

UTC = timezone.utc
NOW = datetime(2026, 12, 17, 5, 0, tzinfo=UTC)          # 10:30 IST
FIXTURES = Path(__file__).resolve().parent / "fixtures"
ATS = FIXTURES / "ats"
INBOX = FIXTURES / "inbox_v2"
GH_URL = "https://job-boards.greenhouse.io/acmeai/jobs/4001"


def iso_now(dt: datetime = NOW) -> str:
    """ISO-8601 UTC with seconds, the format the code writes."""
    return dt.astimezone(UTC).isoformat(timespec="seconds")

GH_API = "https://boards-api.greenhouse.io/v1/boards/acmeai/jobs/4001"


# ------------------------------------------------------------------------------------------------- LLM double
class ScriptedLLM(FakeProvider):
    """The deterministic fake LLM, with canned answers for some tasks (a dict, or a callable of the prompt)."""

    def __init__(self, responses: dict[str, Any]) -> None:
        super().__init__("scripted-1")
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    def complete(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> Completion:
        self.calls.append((task, prompt))
        if task in self.responses:
            value = self.responses[task]
            value = value(prompt) if callable(value) else value
            if isinstance(value, BaseException):
                raise value
            text = json.dumps(value)
            return Completion(text=text, model=self.model, input_tokens=10, output_tokens=10, stop_reason="end_turn")
        return super().complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)


def use_llm(monkeypatch: pytest.MonkeyPatch, **responses: Any) -> ScriptedLLM:
    """Route every ai.call through a ScriptedLLM (other tasks behave like the fake provider)."""
    llm = ScriptedLLM(responses)
    monkeypatch.setattr(ai_client, "get_llm", lambda settings, task: llm)
    return llm


def no_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the runtime's state machine is not installed (the direct fallback runs)."""
    monkeypatch.setattr(common, "_machine", lambda: None)


# ------------------------------------------------------------------------------------------------- HTTP double
class Web:
    """httpx.MockTransport routes; robots.txt answers 404 (= no rules) unless given. Records every URL."""

    def __init__(self, routes: dict[str, tuple[int, Any]] | None = None) -> None:
        self.routes = dict(routes or {})
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.urls.append(url)
        base = url.split("?")[0]
        status, body = self.routes.get(url) or self.routes.get(base) or (
            (404, "not found") if base.endswith("/robots.txt") else (404, {"error": "not found"}))
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body, request=request)
        return httpx.Response(status, text=str(body), request=request)

    def client(self) -> PoliteClient:
        return PoliteClient(user_agent="JobPilot/0.1 (test)", client=httpx.Client(transport=httpx.MockTransport(self)),
                            sleep=lambda s: None, retries=0)


def greenhouse_web() -> Web:
    return Web({GH_API: (200, json.loads((ATS / "greenhouse_job_questions.json").read_text(encoding="utf-8")))})


# ------------------------------------------------------------------------------------------------- worlds
def world(tmp_path: Path, *, url: str = GH_URL, title: str = "Forward Deployed Engineer", stage: str = "awaiting_approval",
          resume_status: str = "approved", location: str = "Bengaluru, India", source_kind: str = "greenhouse",
          source_token: str = "acmeai", external_id: str = "4001") -> dict[str, Any]:
    """Settings + FakeStore with one company, job, opportunity and an approved resume version with a PDF file."""
    settings = make_settings(tmp_path)
    store = FakeStore()
    company = store.add("companies", name="Acme AI", domain="acmeai.example", website="https://acmeai.example")
    job = store.add("jobs", source_kind=source_kind, source_token=source_token, external_id=external_id,
                    company_id=company["id"], company_name="Acme AI", title=title, url=url, location_text=location,
                    description="Deploy LLM agents with logistics customers. Python, SQL, evals and dashboards.",
                    family="fde", eligibility="india_ok", status="shortlisted")
    opp = store.add("opportunities", job_id=job["id"], company_id=company["id"], stage=stage, priority=70.0,
                    package={})
    pdf = tmp_path / "data" / "resumes" / "resume-test.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.7\n% synthetic resume\n")
    rv = store.add("resume_versions", job_id=job["id"], family="fde", version="2026-12-17-acme-ai-1",
                   html_path=str(pdf.with_suffix(".html")), pdf_path=str(pdf), fact_ids=["acme-text2sql"],
                   changes=[], checks={"ok": True}, status=resume_status)
    store.add("briefs", company_id=company["id"], job_id=job["id"],
              summary="Acme AI builds LLM agents for freight and logistics teams.",
              sources=["https://acmeai.example/", "https://acmeai.example/blog/fleet-api"],
              problems=[{"problem": "Launched a fleet analytics API", "evidence_url": "https://acmeai.example/blog/fleet-api"}])
    return {"settings": settings, "store": store, "company": company, "job": job, "opportunity": opp,
            "resume": rv, "pdf": pdf}


def answer_json(answer: str, claims: list[dict] | None = None, *, needs_human: bool = False,
                reason: str | None = None) -> dict[str, Any]:
    return {"answer": answer, "claims": claims or [], "needs_human": needs_human, "reason": reason}


def install_fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Callable[..., Any]) -> types.ModuleType:
    module = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(module, k, v)
    monkeypatch.setitem(sys.modules, name, module)
    return module


# ------------------------------------------------------------------------------------------------- tests
def test_event_uses_core_log_for_v1_types_and_writes_v2_types_redacted() -> None:
    store = FakeStore()
    common.event(store, "note", kind="x")
    common.event(store, "needs_human", application_id=3, reason="Bearer abcdefghijklmnop token in an error")
    types_ = [e["type"] for e in store.rows("events")]
    assert types_ == ["note", "needs_human"]
    assert "abcdefghijklmnop" not in json.dumps(store.rows("events")[1]["payload"])
    with pytest.raises(ValueError, match="unknown event type"):
        common.event(store, "made_up_type")


def test_set_stage_fallback_moves_logs_and_never_leaves_terminal(monkeypatch) -> None:
    no_machine(monkeypatch)
    store = FakeStore()
    opp = store.add("opportunities", job_id=1, stage="awaiting_approval", priority=0.0)
    row = common.set_stage(store, opp["id"], "applied", reason="application submitted", now=NOW)
    assert row["stage"] == "applied" and row["stage_updated_at"] == "2026-12-17T05:00:00+00:00"
    event = store.rows("events", type="stage_changed")[0]
    assert event["payload"]["from"] == "awaiting_approval" and event["payload"]["to"] == "applied"
    assert common.set_stage(store, opp["id"], "applied")["stage"] == "applied"        # same stage: no-op
    assert len(store.rows("events", type="stage_changed")) == 1
    blocked = common.set_stage(store, opp["id"], "blocked", reason="CAPTCHA on the form")
    assert blocked["blocked_reason"] == "CAPTCHA on the form"
    common.set_stage(store, opp["id"], "rejected", reason="no")
    with pytest.raises(ValueError, match="rejected"):
        common.set_stage(store, opp["id"], "interviewing")
    assert common.set_stage(store, 999, "applied") is None


def test_set_stage_delegates_to_the_runtime_machine_when_installed(monkeypatch) -> None:
    calls = []
    machine = types.SimpleNamespace(set_stage=lambda store, oid, stage, *, reason=None, now=None:
                                    calls.append((oid, stage, reason)) or {"id": oid, "stage": stage})
    monkeypatch.setattr(common, "_machine", lambda: machine)
    assert common.set_stage(FakeStore(), 7, "interviewing", reason="inbox")["stage"] == "interviewing"
    assert calls == [(7, "interviewing", "inbox")]


def test_world_helper_is_consistent(tmp_path) -> None:
    w = world(tmp_path)
    assert w["pdf"].is_file() and w["store"].get("resume_versions", w["resume"]["id"])["status"] == "approved"
    assert w["settings"].profile_dir.joinpath("answers.yaml").is_file()
