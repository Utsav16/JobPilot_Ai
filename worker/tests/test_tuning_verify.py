"""Verify tuning on synthetic fixtures: re-scoring parity, the case set, constraints, the staleness rule, the
request budget and an offline `collect_real` run (MockTransport, virtual time)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from ai_fakes import FakeClock
from fixtures.research_v2.web import Web, page, virtual_time
from jobpilot.config import Settings
from jobpilot.store.local import LocalStore
from jobpilot.tuning import datasets
from jobpilot.tuning import verify as tv
from jobpilot.verify.scoring import decide
from jobpilot.verify.signals import W, sig

NOW = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)
CASES_PATH = datasets.FIXTURES_DIR / "verify_cases.jsonl"


@pytest.fixture(scope="module")
def cases() -> list[tv.Case]:
    return tv.load_synthetic(CASES_PATH, now=NOW)


def test_the_case_set_is_large_varied_and_fictional():
    rows = datasets.load_jsonl(CASES_PATH)
    labels = [r["label"] for r in rows]
    assert len(rows) >= 60 and set(labels) == set(tv.LABELS)
    assert sum(lab != "real" for lab in labels) >= 60 and labels.count("scam") >= 30
    assert {r["split"] for r in rows} == {"dev", "test"} and len({r["pattern"] for r in rows}) >= 50
    text = json.dumps(rows)
    domains = set(re.findall(r"\b[a-z0-9.-]+\.(?:com|io|ai|co|in|org|net)\b", text))
    assert not domains, f"fixtures must use .example domains only: {sorted(domains)[:5]}"


def test_rescoring_with_the_current_table_reproduces_decide(cases):
    for c in cases:
        assert tv.decide_with(tv.reweight(c.signals, {})) == decide(c.signals), c.id
        assert [s["weight"] for s in tv.reweight(c.signals, {})] == pytest.approx([s["weight"] for s in c.signals])


def test_current_rules_catch_every_synthetic_scam_and_never_call_a_real_post_a_scam(cases):
    ev = tv.evaluate(cases)
    assert ev["scam_recall"] == 1.0 and ev["real_called_scam"] == 0.0
    assert sum(map(sum, ev["confusion"]["matrix"])) == len(cases)


def test_the_proposal_is_safe_and_at_least_as_accurate(cases):
    now, prop = tv.evaluate(cases), tv.evaluate(cases, tv.PROPOSED["weights"], tv.PROPOSED["thresholds"])
    assert tv.feasible(prop) and prop["not_real_called_verified"] == 0
    assert prop["accuracy"] >= now["accuracy"] and now["not_real_called_verified"] == 0   # proposal applied


def test_stale_or_reposted_postings_are_never_verified():
    strong = [sig("ats_official", "greenhouse board 'acme' (listed in your sources)", W["ats_curated"]),
              sig("domain_mx", True, W["mx"]), sig("domain_age_days", 3000, W["age_2y"]),
              sig("site_reachable", True, W["site_ok"]), sig("domain_resolves", True, W["resolves"])]
    old = strong + [sig("posting_age_days", 400, W["age_180"]), sig("reposts", 0, 0.0)]
    reposted = strong + [sig("posting_age_days", 20, W["fresh"]), sig("reposts", 3, W["repost_2"])]
    fresh = strong + [sig("posting_age_days", 20, W["fresh"]), sig("reposts", 0, 0.0)]
    th = tv.PROPOSED["thresholds"]
    assert decide(old)[0] == decide(reposted)[0] == "suspicious"           # applied in verify.scoring.decide
    assert tv.decide_with(old, th)[0] == tv.decide_with(reposted, th)[0] == "suspicious"
    assert tv.decide_with(fresh, th)[0] == "verified"


def test_feature_keys_cover_every_weighted_signal(cases):
    for c in cases:
        for s in c.signals:
            key, _ = tv.feature(s)
            assert key is not None or float(s["weight"] or 0) == 0, (c.id, s)


def test_tune_meets_the_constraints_and_never_touches_doubt_side_weights(cases):
    dev = [c for c in cases if c.split == "dev"]
    best = tv.tune(dev, seed=0, n_random=200, stale_days=180, stale_reposts=3)
    assert set(best["weights"]) <= set(tv.TUNABLE)
    assert tv.feasible(tv.evaluate(dev, best["weights"], best["thresholds"]))
    assert best["thresholds"]["suspicious_at"] < best["thresholds"]["verified_at"]


def test_budget_transport_refuses_past_the_cap():
    inner = httpx.MockTransport(lambda r: httpx.Response(200, text="ok"))
    budget = tv.BudgetTransport(inner, 2)
    with httpx.Client(transport=budget) as client:
        assert client.get("https://one.example/").status_code == 200
        client.get("https://two.example/")
        with pytest.raises(httpx.ConnectError, match="budget"):
            client.get("https://three.example/")
    assert budget.used == 2 and budget.hosts == ["one.example", "two.example"]


def test_collect_real_runs_check_job_offline_within_the_budget(tmp_path, monkeypatch):
    virtual_time(monkeypatch, FakeClock())
    settings = Settings(owner_id="local-user", data_dir=tmp_path)
    with LocalStore(settings) as store:
        co = store.insert("companies", [{"name": "Acme Freight"}])[0]
        other = store.insert("companies", [{"name": "Beta Parcel"}])[0]
        base = {"source_kind": "greenhouse", "source_token": "acme", "title": "Forward Deployed Engineer",
                "description": "Deploy AI agents for freight customers. " * 12,
                "posted_at": (NOW - timedelta(days=5)).isoformat()}
        a = store.insert("jobs", [{**base, "external_id": "1", "company_id": co["id"], "company_name": "Acme Freight",
                                   "url": "https://boards.greenhouse.io/acme/jobs/1"}])[0]
        b = store.insert("jobs", [{**base, "external_id": "2", "company_id": other["id"], "company_name": "Beta Parcel",
                                   "url": "https://boards.greenhouse.io/betaparcel/jobs/2"}])[0]
    web = Web(FakeClock()).dns("acmefreight.example").rdap("acmefreight.example", "2019-04-02T09:15:00Z")
    web.site("acmefreight.example", {"/": page("Acme Freight", "<p>Freight AI</p>")})
    out = tmp_path / "signals.jsonl"
    summary = tv.collect_real(tmp_path, [{"job_id": a["id"], "domain": "acmefreight.example"},
                                         {"job_id": b["id"], "domain": None}], out, max_requests=40, now=NOW,
                              sources_path=tmp_path / "none.yaml", transport=httpx.MockTransport(web.handler))
    rows = datasets.load_jsonl(out)
    assert summary["jobs"] == 2 and 0 < summary["requests"] <= 40 and [r["networked"] for r in rows] == [True, False]
    first = {s["signal"]: s for s in rows[0]["signals"]}
    assert first["domain_mx"]["value"] is True and first["site_reachable"]["value"] is True
    assert rows[1]["requests"] == 0 and not any(s["signal"] == "domain_mx" for s in rows[1]["signals"])
    assert all(h.endswith(".example") or h in ("cloudflare-dns.com", "rdap.org") for h in web.hosts())
    assert rows[0]["domain"] == "acmefreight.example" and rows[1]["domain"] is None


def test_refresh_reruns_the_text_rules_and_keeps_network_answers():
    job = {"title": "AI Engineer", "description": "Send your CV to jobs@acmefreight.example. Agents score leads.",
           "url": "https://acmefreight.example/careers/1", "company_name": "Acme Freight"}
    cached = {"domain": None, "signals": [
        sig("ats_official", False, W["ats_none"]), sig("domain_mx", True, W["mx"]),
        sig("prompt_injection", ["Agents score"], W["injection"]),
        sig("recruiter_domain", "email at another domain (acmefreight.example)", W["recruiter_other"] / 2)]}
    fresh = {s["signal"]: s for s in tv.refresh_local_signals(cached, job)}
    assert "prompt_injection" not in fresh and fresh["domain_mx"]["value"] is True
    assert fresh["recruiter_domain"]["weight"] == 0.0 and fresh["scam_phrases"]["value"] == []
