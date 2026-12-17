"""Inbox sync: match by thread, store + classify, reply drafts to the header sender, cancel follow-ups, bandit."""
from __future__ import annotations

import logging
from datetime import timedelta

from ai_fakes import NOW, FakeGmailBox, MemoryStore, iso, make_settings, seed_artifact, seed_brief, seed_company, \
    seed_contact, seed_job
from jobpilot import inbox, rag
from jobpilot.ai import client as ai_client
from jobpilot.ai.providers.fake import FakeProvider

OWNER = "asha.rao@example.com"


def _world(tmp_path):
    settings = make_settings(tmp_path, caps={"drafts_per_day": 20})
    store = MemoryStore(clock=lambda: NOW)
    rag.ingest_profile(store, settings)
    company = seed_company(store, domain="acmefreight.example")
    job = seed_job(store, company)
    seed_brief(store, company, job)
    art = seed_artifact(store, company, job)
    contact = seed_contact(store, company)
    initial = store.insert("outreach", [{
        "company_id": company["id"], "job_id": job["id"], "contact_id": contact["id"], "artifact_id": art["id"],
        "channel": "email", "kind": "initial", "to_email": contact["email"], "subject": "Freight evals for Acme Freight",
        "body": "Hi Priya, ...", "template_id": "artifact_first", "hook": "recent_news", "status": "sent",
        "sent_at": iso(NOW - timedelta(days=5)), "gmail_thread_id": "t1", "gmail_message_id": "m1",
        "created_at": iso(NOW - timedelta(days=6))}])[0]
    pending = store.insert("outreach", [{
        "company_id": company["id"], "job_id": job["id"], "contact_id": contact["id"], "channel": "email",
        "kind": "followup1", "to_email": contact["email"], "subject": "Re: Freight evals", "body": "bump",
        "status": "approved", "gmail_thread_id": "t1", "created_at": iso(NOW - timedelta(days=1))}])[0]
    return settings, store, company, initial, pending


def test_sync_matches_classifies_drafts_and_cancels(tmp_path):
    settings, store, company, initial, pending = _world(tmp_path)
    gm = FakeGmailBox()
    gm.add(id="own", thread_id="t1", frm=f"Asha Rao <{OWNER}>", subject="Freight evals", body="my own sent mail")
    gm.add(id="auto", thread_id="t1", frm="Priya Nair <priya@acmefreight.example>", subject="Out of office",
           body="I am out of the office until Monday with limited access to email.")
    gm.add(id="r1", thread_id="t1", frm="Priya Nair <priya@acmefreight.example>", subject="Re: Freight evals",
           body="Thanks Asha! We'd love to chat. Are you free on Tuesday?")
    gm.add(id="spam", thread_id="zz", frm="deals@shop.example", subject="Sale", body="Everything 50% off")
    res = inbox.sync(store, settings, gmail=gm, now=NOW)
    assert gm.queries and "from:me" not in gm.queries[0] and "in:inbox" in gm.queries[0]
    assert res["new"] == 2 and res["ignored"] == 1 and res["drafts"] == 1 and res["cancelled"] == 1
    msgs = {m["gmail_message_id"]: m for m in store.tables["messages"]}
    assert set(msgs) == {"auto", "r1"}                                       # unrelated and own mail never stored
    assert msgs["r1"]["classification"] == "interested" and msgs["auto"]["classification"] == "auto_reply"
    assert msgs["r1"]["outreach_id"] == initial["id"] and msgs["r1"]["from_addr"] == "priya@acmefreight.example"
    assert msgs["auto"]["handled"] is True and msgs["r1"]["handled"] is False
    assert store.select("outreach", {"id": pending["id"]})[0]["status"] == "cancelled"
    reply = store.select("outreach", {"kind": "reply"})[0]
    assert reply["status"] == "draft" and reply["to_email"] == "priya@acmefreight.example"
    assert reply["gmail_thread_id"] == "t1" and reply["subject"].startswith("Re:") and reply["checks"]["ok"]
    replied = [e for e in store.tables["events"] if e["type"] == "replied"]
    assert {e["payload"]["classification"] for e in replied} == {"interested", "auto_reply"}
    arms = {a["arm"]: (a["alpha"], a["beta"]) for a in store.tables["bandit_arms"]}
    assert arms["template:artifact_first"] == (2.0, 1.0) and arms["hook:recent_news"] == (2.0, 1.0)


def test_sync_is_idempotent(tmp_path):
    settings, store, *_ = _world(tmp_path)
    gm = FakeGmailBox()
    gm.add(id="r1", thread_id="t1", frm="priya@acmefreight.example", body="Sounds great, let's chat next week.")
    inbox.sync(store, settings, gmail=gm, now=NOW)
    again = inbox.sync(store, settings, gmail=gm, now=NOW)
    assert again["new"] == 0 and len(store.tables["messages"]) == 1 and store.count("outreach", {"kind": "reply"}) == 1


def test_rejection_gets_a_thank_you_and_referrals_on_the_company_domain_become_contacts(tmp_path):
    settings, store, company, *_ = _world(tmp_path)
    gm = FakeGmailBox()
    gm.add(id="no", thread_id="t1", frm="priya@acmefreight.example", date="Wed, 16 Dec 2026 08:00:00 +0000",
           body="Unfortunately we have decided to move forward with other candidates.")
    inbox.sync(store, settings, gmail=gm, now=NOW)
    assert store.select("outreach", {"kind": "thankyou"})[0]["to_email"] == "priya@acmefreight.example"
    assert store.tables["messages"][0]["received_at"] == "2026-12-16T08:00:00+00:00"

    settings2, store2, company2, *_ = _world(tmp_path / "b")
    gm2 = FakeGmailBox()
    gm2.add(id="ref", thread_id="t1", frm="priya@acmefreight.example",
            body="I'm not the right person, but please talk to Ravi Kumar (ravi@acmefreight.example), he runs hiring.")
    gm2.add(id="ref2", thread_id="t1", frm="priya@acmefreight.example",
            body="Also talk to Sam at sam@othercorp.example about this.")
    inbox.sync(store2, settings2, gmail=gm2, now=NOW)
    emails = {c["email"] for c in store2.tables["contacts"]}
    assert "ravi@acmefreight.example" in emails and "sam@othercorp.example" not in emails


def test_auto_replies_and_other_mail_get_no_reply_draft(tmp_path):
    settings, store, *_ = _world(tmp_path)
    gm = FakeGmailBox()
    gm.add(id="a", thread_id="t1", frm="priya@acmefreight.example", body="Automatic reply: I am on annual leave.")
    gm.add(id="o", thread_id="t1", frm="priya@acmefreight.example", body="Got it.")
    res = inbox.sync(store, settings, gmail=gm, now=NOW)
    assert res["new"] == 2 and res["drafts"] == 0 and store.count("outreach", {"kind": "reply"}) == 0


def test_sync_without_gmail_or_sent_outreach_is_a_clean_skip(tmp_path):
    settings = make_settings(tmp_path)
    assert inbox.sync(MemoryStore(), settings)["skipped"] == "gmail not configured"
    assert "no sent outreach" in inbox.sync(MemoryStore(), settings, gmail=FakeGmailBox())["skipped"]


def test_email_bodies_are_not_logged(tmp_path, caplog):
    settings, store, *_ = _world(tmp_path)
    gm = FakeGmailBox()
    gm.add(id="r1", thread_id="t1", frm="priya@acmefreight.example", body="Confidential: salary band 40 LPA. Let's chat!")
    with caplog.at_level(logging.DEBUG, logger="jobpilot"):
        inbox.sync(store, settings, gmail=gm, now=NOW)
    assert "salary band" not in caplog.text and "Confidential" not in caplog.text


def test_reply_drafting_failure_keeps_the_message(tmp_path, monkeypatch):
    settings, store, *_ = _world(tmp_path)

    class Broken(FakeProvider):
        def complete(self, *, task, **kw):
            if task == "write":
                from jobpilot.ai.types import ProviderError
                raise ProviderError("writer down", retryable=False)
            return super().complete(task=task, **kw)
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: Broken())
    gm = FakeGmailBox()
    gm.add(id="r1", thread_id="t1", frm="priya@acmefreight.example", body="We'd love to chat next week.")
    res = inbox.sync(store, settings, gmail=gm, now=NOW)
    assert res["new"] == 1 and res["drafts"] == 0
    assert any(e["type"] == "error" and e["payload"]["stage"] == "inbox.reply_draft" for e in store.tables["events"])
