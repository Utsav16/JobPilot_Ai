"""Weekly report: Wilson interval, funnel, reply rates, cost per day, pending actions, skill gaps."""
from __future__ import annotations

from datetime import timedelta

import pytest

from ai_fakes import NOW, MemoryStore, iso, make_settings, seed_artifact, seed_company, seed_job
from jobpilot import report
from jobpilot.report import wilson


@pytest.mark.parametrize("k,n,lo,hi", [(0, 0, 0.0, 1.0), (5, 10, 0.2366, 0.7634), (0, 10, 0.0, 0.2775),
                                       (10, 10, 0.7225, 1.0), (1, 1, 0.2065, 1.0)])
def test_wilson_interval(k, n, lo, hi):
    a, b = wilson(k, n)
    assert a == pytest.approx(lo, abs=1e-4) and b == pytest.approx(hi, abs=1e-4)


def test_weekly_report_sections(tmp_path):
    settings = make_settings(tmp_path)
    store = MemoryStore(clock=lambda: NOW)
    company = seed_company(store)
    job = seed_job(store, company)
    seed_artifact(store, company, job, status="chosen")
    for i, (template, replied) in enumerate([("artifact_first", True), ("artifact_first", False), ("proof_first", True)]):
        o = store.insert("outreach", [{"company_id": company["id"], "channel": "email", "kind": "initial", "body": "b",
                                       "status": "sent", "template_id": template, "hook": "recent_news",
                                       "gmail_thread_id": f"t{i}", "sent_at": iso(NOW - timedelta(days=20))}])[0]
        if replied:
            store.insert("messages", [{"outreach_id": o["id"], "direction": "in", "gmail_message_id": f"r{i}",
                                       "gmail_thread_id": f"t{i}", "classification": "interested",
                                       "received_at": iso(NOW - timedelta(days=18))}])
    store.insert("outreach", [{"company_id": company["id"], "channel": "email", "kind": "initial", "body": "draft",
                               "subject": "Evals for Acme Freight", "status": "draft", "checks": {"ok": True}}])
    store.insert("ai_runs", [{"task": "write", "model": "claude-sonnet-5-5", "cost_usd": 0.0123, "ok": True,
                              "input_tokens": 1000, "output_tokens": 200},
                             {"task": "research", "model": "claude-sonnet-5-5", "cost_usd": 0.05, "ok": False,
                              "created_at": iso(NOW - timedelta(days=2))}])
    md = report.weekly(store, settings, now=NOW)
    for heading in ("# JobPilot weekly report", "## Funnel", "## Reply rate", "## LLM cost", "## Waiting for you",
                    "## Skill gaps"):
        assert heading in md
    assert "**2/3 = 67%**" in md and "Wilson 95% CI" in md
    assert "| artifact_first | 2 | 1 | 50% |" in md and "| proof_first | 1 | 1 | 100% |" in md
    assert "$0.0123" in md and "$0.0500" in md and "Total $0.0623" in md
    assert "1 draft(s) to review" in md and "Evals for Acme Freight" in md and "not built yet" in md
    assert "| kubernetes | 1/1 |" in md and "| terraform | 1/1 |" in md


def test_report_with_no_data(tmp_path):
    md = report.weekly(MemoryStore(), make_settings(tmp_path), now=NOW)
    assert "No outreach has finished its 14-day window yet" in md and "No pursued jobs yet." in md
    assert "Nothing pending." in md
