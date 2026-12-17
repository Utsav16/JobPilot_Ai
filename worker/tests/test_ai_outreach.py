"""Outreach: drafting with bandit-chosen template/hook, truth checks, rewrite-once, contact choice, follow-ups."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from ai_fakes import NOW, MemoryStore, iso, make_settings, seed_artifact, seed_brief, seed_company, seed_contact, \
    seed_job
from jobpilot import outreach, rag
from jobpilot.ai import client as ai_client
from jobpilot.ai.providers.fake import FakeProvider
from jobpilot.ai.types import Completion
from jobpilot.outreach.checks import RUBRIC_MIN, check_facts, check_links, check_them, claim_like, feedback, run_checks
from jobpilot.outreach.context import DraftContext
from jobpilot.outreach.prompts import HOOKS, TEMPLATES
from jobpilot.rag.profile import load_profile


def _world(tmp_path, *, contact=True, artifact="built", warm=None, clock=None, **caps):
    settings = make_settings(tmp_path, caps={"drafts_per_day": 10, **caps})
    store = MemoryStore(clock=clock)
    rag.ingest_profile(store, settings)
    company = seed_company(store)
    job = seed_job(store, company)
    seed_brief(store, company, job)
    art = seed_artifact(store, company, job, status=artifact) if artifact else None
    if contact:
        seed_contact(store, company, warm_path=warm)
    return settings, store, company, job, art


class Recorder(FakeProvider):
    """Fake LLM that can replace the writer's output and records writer prompts."""

    def __init__(self, write_output: dict | None = None, check_all_supported: bool = False):
        super().__init__()
        self.write_output = write_output
        self.check_all_supported = check_all_supported
        self.write_prompts: list[str] = []

    def complete(self, *, system, prompt, schema, max_tokens, task):
        if task == "write":
            self.write_prompts.append(prompt)
            if self.write_output is not None:
                return Completion(json.dumps(self.write_output), self.model, 10, 10)
        if task == "check" and self.check_all_supported:
            n = prompt.count('source="claim ')
            return Completion(json.dumps({"results": [{"index": i + 1, "supported": True, "reason": "ok"}
                                                      for i in range(n)]}), self.model, 5, 5)
        return super().complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)


def use(monkeypatch, provider):
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: provider)


# ------------------------------------------------------------------------------------------------- drafting
def test_email_draft_to_founder_passes_all_checks(tmp_path):
    settings, store, company, job, art = _world(tmp_path)
    ids = outreach.draft(store, settings)
    assert len(ids) == 1
    o = store.tables["outreach"][0]
    assert (o["status"], o["kind"], o["channel"]) == ("draft", "initial", "email")
    assert o["to_email"] == "priya@acmefreight.example" and o["artifact_id"] == art["id"] and o["job_id"] == job["id"]
    assert o["template_id"] in TEMPLATES and o["hook"] in HOOKS
    checks = o["checks"]
    assert checks["ok"], checks
    assert checks["facts"] == {"ok": True, "unsupported": []} and checks["them"]["ok"] and checks["links"]["ok"]
    assert checks["length_words"] <= 140 and checks["rubric"]["score"] >= RUBRIC_MIN
    assert art["repo_url"] in o["body"] and "Acme Freight" in o["body"]
    valid = {f.id for f in load_profile(settings).usable()} | {f"artifact:{art['id']}"}
    assert all(c["fact_id"] in valid for c in checks["claims"] if c["about"] == "me")
    assert {"template:" + o["template_id"], "hook:" + o["hook"]}                     # arms are well-formed
    ev = [e for e in store.tables["events"] if e["type"] == "drafted"]
    assert ev and ev[0]["payload"]["outreach_id"] == o["id"]


def test_bandit_only_offers_eligible_templates_and_hooks(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, artifact=None)
    profile = load_profile(settings)
    ctx = DraftContext(profile=profile, company=company, job=job, brief=store.tables["briefs"][0], artifact=None,
                       contact=None, channel="email", to_email=None)
    assert "artifact_first" not in outreach.eligible_templates(ctx) and "warm_intro" not in outreach.eligible_templates(ctx)
    assert "open_source" not in outreach.eligible_hooks(ctx) and "recent_news" in outreach.eligible_hooks(ctx)


def test_warm_path_contact_means_referral(tmp_path):
    settings, store, *_ = _world(tmp_path, warm="ex-colleague at ShipCo")
    outreach.draft(store, settings)
    o = store.tables["outreach"][0]
    assert o["channel"] == "referral" and o["to_email"] == "priya@acmefreight.example"


def test_no_contact_means_application_answers(tmp_path):
    settings, store, *_ = _world(tmp_path, contact=False)
    outreach.draft(store, settings)
    o = store.tables["outreach"][0]
    assert o["channel"] == "application" and o["to_email"] is None and o["contact_id"] is None
    assert o["checks"]["max_words"] == 350 and "Why Acme Freight?" in o["body"] and o["checks"]["ok"]


def test_recruiters_are_not_cold_emailed(tmp_path):
    settings, store, company, *_ = _world(tmp_path, contact=False)
    seed_contact(store, company, name="Rita", role="Technical Recruiter", email="rita@acmefreight.example")
    assert outreach.pick_contact(store, company["id"])[0] == "application"


def test_companies_with_built_artifacts_are_drafted_first_and_caps_hold(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, artifact=None)
    other = seed_company(store, name="Beta Ledger", website="https://betaledger.example")
    ojob = seed_job(store, other, score=50)
    seed_brief(store, other, ojob)
    seed_artifact(store, other, ojob, status="built")
    ids = outreach.draft(store, settings, limit=1)
    assert store.select("outreach", {"id": ids[0]})[0]["company_id"] == other["id"]
    outreach.draft(store, settings)
    assert outreach.draft(store, settings) == []                                   # both have an initial draft
    capped = settings.model_copy(update={"caps": settings.caps.model_copy(update={"drafts_per_day": 2})})
    store.update("outreach", {"kind": "initial"}, {"status": "skipped"})
    assert outreach.draft(store, capped) == []                                    # 2 drafts already today


def test_companies_without_a_brief_are_not_drafted(tmp_path):
    settings = make_settings(tmp_path)
    store = MemoryStore()
    seed_job(store, seed_company(store))
    assert outreach.draft(store, settings) == []


# ------------------------------------------------------------------------------------------------- truth checks
BAD_DRAFT = {
    "subject": "Freight evals for Acme Freight",
    "body": "Hi Priya,\n\nAt Google I led a team of 20 engineers building LLM agents. I built an LLM assistant that "
            "answers plain-English insurance-claims questions in SQL over 12 tables.\n\nWould you be open to a call?\n\n"
            "Thanks,\nAsha",
    "claims": [{"text": "At Google I led a team of 20 engineers building LLM agents", "about": "me",
                "fact_id": "acme-text2sql", "source_url": None},
               {"text": "I built an LLM assistant that answers plain-English insurance-claims questions in SQL over 12 tables",
                "about": "me", "fact_id": "acme-text2sql", "source_url": None}],
    "hook": "product_specific", "template_id": "proof_first"}


def test_unsupported_claim_draft_is_rejected_even_after_rewrite(tmp_path, monkeypatch):
    settings, store, *_ = _world(tmp_path)
    rec = Recorder(write_output=BAD_DRAFT)
    use(monkeypatch, rec)
    outreach.draft(store, settings)
    o = store.tables["outreach"][0]
    checks = o["checks"]
    assert checks["ok"] is False and checks["facts"]["ok"] is False and checks["rewrites"] == 1
    bad = [u for u in checks["facts"]["unsupported"] if "Google" in (u["text"] or "")]
    assert bad and "20" in bad[0]["reason"] or "fact" in bad[0]["reason"]
    assert len(rec.write_prompts) == 2 and "### FEEDBACK" in rec.write_prompts[1] and "Google" in rec.write_prompts[1]
    assert o["status"] == "draft"                                                  # stored for the owner, never approved


def _ctx(settings, store, company, job, art=None):
    return DraftContext(profile=load_profile(settings), company=company, job=job, brief=store.tables["briefs"][0],
                        artifact=art, contact=None, channel="email", to_email="priya@acmefreight.example")


@pytest.mark.parametrize("claim,reason", [
    ({"text": "I built an LLM assistant for finance", "fact_id": None}, "no fact id"),
    ({"text": "I built an LLM assistant for finance", "fact_id": "not-a-fact"}, "unknown"),
    ({"text": "I built an LLM assistant that cut turnaround by 90%", "fact_id": "acme-text2sql"}, "numbers"),
    ({"text": "I managed a marketing budget for a bank", "fact_id": "acme-text2sql"}, "words"),
])
def test_claims_about_the_owner_need_a_supporting_fact(tmp_path, claim, reason):
    settings, store, company, job, _ = _world(tmp_path)
    data = {"subject": "s", "body": "Hi.", "claims": [{"about": "me", "source_url": None, **claim}]}
    res = check_facts(store, settings, _ctx(settings, store, company, job), data)
    assert res["ok"] is False and reason in res["unsupported"][0]["reason"]


def test_supported_paraphrase_passes_and_undeclared_body_claims_are_caught(tmp_path):
    settings, store, company, job, _ = _world(tmp_path)
    ctx = _ctx(settings, store, company, job)
    good = {"subject": "s", "body": "At Acme Finance I built an LLM assistant that turns finance questions into SQL.",
            "claims": [{"text": "I built an LLM assistant that turns finance questions into SQL over 12 tables",
                        "about": "me", "fact_id": "acme-text2sql", "source_url": None}]}
    assert check_facts(store, settings, ctx, good)["ok"]
    sneaky = dict(good, body=good["body"] + " I also led a 12-person ML team at Google for 5 years.")
    res = check_facts(store, settings, ctx, sneaky)
    assert not res["ok"] and "not backed" in res["unsupported"][0]["reason"]
    assert not claim_like("I'd like to build a small eval set for you.") and claim_like("I shipped 3 dashboards.")


def test_artifact_claims_only_once_built(tmp_path):
    settings, store, company, job, art = _world(tmp_path, artifact="chosen")
    claim = {"text": "I built Freight quote eval set for Acme Freight", "about": "me", "fact_id": f"artifact:{art['id']}",
             "source_url": None}
    data = {"subject": "s", "body": "Hi.", "claims": [claim]}
    assert not check_facts(store, settings, _ctx(settings, store, company, job, art), data)["ok"]
    built = dict(art, status="built")
    assert check_facts(store, settings, _ctx(settings, store, company, job, built), data)["ok"]


def test_lenient_llm_checker_cannot_pass_an_invented_number(tmp_path, monkeypatch):
    settings, store, company, job, _ = _world(tmp_path)
    use(monkeypatch, Recorder(check_all_supported=True))
    data = {"subject": "s", "body": "x", "claims": [{"text": "Detected anomalies across 9M+ ledger transactions",
                                                     "about": "me", "fact_id": "acme-anomaly", "source_url": None}]}
    assert not check_facts(store, settings, _ctx(settings, store, company, job), data)["ok"]


def test_fact_check_fails_closed_when_the_checker_is_down(tmp_path, monkeypatch):
    settings, store, company, job, _ = _world(tmp_path)

    class Down(FakeProvider):
        def complete(self, *, task, **kw):
            if task == "check":
                from jobpilot.ai.types import ProviderError
                raise ProviderError("checker offline", retryable=False)
            return super().complete(task=task, **kw)
    use(monkeypatch, Down())
    data = {"subject": "s", "body": "x", "claims": [{"text": "Built an LLM assistant over 12 tables", "about": "me",
                                                     "fact_id": "acme-text2sql", "source_url": None}]}
    res = check_facts(store, settings, _ctx(settings, store, company, job), data)
    assert not res["ok"] and "unavailable" in res["unsupported"][-1]["text"]


def test_company_claims_need_a_brief_source_and_links_must_be_allowed(tmp_path):
    settings, store, company, job, art = _world(tmp_path)
    ctx = _ctx(settings, store, company, job, art)
    data = {"subject": "s", "body": "See https://evil.example/x or mail me@evil.example. "
                                    "Repo: https://github.com/example/acme-quote-evals",
            "claims": [{"text": "Acme Freight raised $50M", "about": "them", "fact_id": None,
                        "source_url": "https://evil.example/x"},
                       {"text": "Acme Freight builds agents", "about": "them", "fact_id": None,
                        "source_url": "https://acmefreight.example/"}]}
    them = check_them(ctx, data)
    assert not them["ok"] and them["unsourced"] == [{"text": "Acme Freight raised $50M",
                                                     "source_url": "https://evil.example/x"}]
    links = check_links(ctx, data)
    assert not links["ok"] and set(links["unknown"]) == {"https://evil.example/x", "me@evil.example"}


def test_rubric_catches_cliches_and_multiple_asks(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, artifact=None)
    ctx = _ctx(settings, store, company, job)
    data = {"subject": "Hello", "body": "I hope this email finds you well. I am passionate about AI. Can we talk? "
                                        "Can you refer me?", "claims": []}
    checks = run_checks(store, settings, ctx, data)
    assert checks["rubric"]["score"] < RUBRIC_MIN and not checks["ok"]
    assert any("Rubric" in line for line in feedback(checks))


# ------------------------------------------------------------------------------------------------- follow-ups
def _sent(store, company, job, contact_id, *, days, thread="t1"):
    return store.insert("outreach", [{"company_id": company["id"], "job_id": job["id"], "contact_id": contact_id,
                                      "channel": "email", "kind": "initial", "to_email": "priya@acmefreight.example",
                                      "subject": "Freight evals for Acme Freight", "body": "Hi Priya, ...",
                                      "template_id": "proof_first", "hook": "job_post", "status": "sent",
                                      "sent_at": iso(NOW - timedelta(days=days)), "gmail_thread_id": thread,
                                      "gmail_message_id": "m1", "checks": {"claims": []},
                                      "created_at": iso(NOW - timedelta(days=days + 1))}])[0]


def test_followup_schedule_day_4_then_day_10(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, clock=lambda: NOW)
    contact = store.tables["contacts"][0]
    initial = _sent(store, company, job, contact["id"], days=3)
    assert outreach.followups(store, settings, now=NOW) == []                      # day 3: nothing yet
    store.update("outreach", {"id": initial["id"]}, {"sent_at": iso(NOW - timedelta(days=5))})
    ids = outreach.followups(store, settings, now=NOW)
    f1 = store.select("outreach", {"id": ids[0]})[0]
    assert f1["kind"] == "followup1" and f1["status"] == "draft" and f1["gmail_thread_id"] == "t1"
    assert f1["subject"].startswith("Re: ") and f1["to_email"] == initial["to_email"] and f1["checks"]["ok"]
    assert f1["scheduled_for"] >= iso(NOW - timedelta(days=1))
    assert outreach.followups(store, settings, now=NOW) == []                      # no duplicate follow-up 1
    later = NOW + timedelta(days=6)                                                 # day 11 since the first email
    assert outreach.followups(store, settings, now=later) == []                    # follow-up 1 not sent yet
    store.update("outreach", {"id": f1["id"]}, {"status": "sent", "sent_at": iso(NOW)})
    ids2 = outreach.followups(store, settings, now=later)
    assert store.select("outreach", {"id": ids2[0]})[0]["kind"] == "followup2"
    assert any(e["type"] == "followup_scheduled" for e in store.tables["events"])


def test_a_reply_cancels_pending_followups(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, clock=lambda: NOW)
    initial = _sent(store, company, job, store.tables["contacts"][0]["id"], days=5)
    [fid] = outreach.followups(store, settings, now=NOW)
    store.insert("messages", [{"outreach_id": initial["id"], "company_id": company["id"], "direction": "in",
                               "gmail_message_id": "r1", "gmail_thread_id": "t1", "classification": "interested",
                               "received_at": iso(NOW)}])
    assert outreach.followups(store, settings, now=NOW + timedelta(days=1)) == []
    assert store.select("outreach", {"id": fid})[0]["status"] == "cancelled"


def test_auto_replies_do_not_stop_followups_and_caps_hold(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, clock=lambda: NOW, drafts_per_day=1)
    initial = _sent(store, company, job, None, days=5)
    store.insert("messages", [{"outreach_id": initial["id"], "direction": "in", "gmail_message_id": "auto",
                               "gmail_thread_id": "t1", "classification": "auto_reply", "received_at": iso(NOW)}])
    _sent(store, company, job, None, days=6, thread="t2")
    assert len(outreach.followups(store, settings, now=NOW)) == 1                  # cap: one draft today


def test_applications_get_no_followups(tmp_path):
    settings, store, company, job, _ = _world(tmp_path, clock=lambda: NOW)
    row = _sent(store, company, job, None, days=8)
    store.update("outreach", {"id": row["id"]}, {"channel": "application", "to_email": None})
    assert outreach.followups(store, settings, now=NOW) == []
