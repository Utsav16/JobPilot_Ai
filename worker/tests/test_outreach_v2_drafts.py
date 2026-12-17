"""Outreach v2 drafts: two people per round (email + LinkedIn manual), the AI original kept for edit learning,
`package()` for the runtime's prepare task, caps, and the real SQLite store."""
from __future__ import annotations

import pytest

from ai_fakes import MemoryStore, make_settings, seed_artifact, seed_brief, seed_company, seed_job
from jobpilot import outreach, rag
from jobpilot.ai.textutil import emails, urls, word_count
from jobpilot.outreach.linkedin import NOTE_LIMIT, connection_note
from jobpilot.rag.profile import load_profile

LINKEDIN = "https://www.linkedin.com/in/rahul-verma-example"


def world(tmp_path, store=None, **caps):
    settings = make_settings(tmp_path, caps={"drafts_per_day": 10, **caps})
    store = store or MemoryStore()
    rag.ingest_profile(store, settings)
    company = seed_company(store, size_hint="35")
    job = seed_job(store, company)
    seed_brief(store, company, job)
    seed_artifact(store, company, job)
    founder = store.insert("contacts", [{"company_id": company["id"], "name": "Priya Nair", "title": "Co-founder & CEO",
                                         "email": "priya@acmefreight.example", "email_status": "verified",
                                         "email_source": "team_page", "source": "team_page"}])[0]
    cto = store.insert("contacts", [{"company_id": company["id"], "name": "Rahul Verma", "title": "Co-founder & CTO",
                                     "email": "rahul@acmefreight.example", "email_status": "risky",
                                     "email_source": "pattern+mx", "source": "search",
                                     "profile_urls": [{"url": LINKEDIN, "snippet": "CTO at Acme Freight"}]}])[0]
    return settings, store, company, job, founder, cto


def test_a_round_drafts_one_email_and_one_linkedin_message(tmp_path):
    settings, store, company, job, founder, cto = world(tmp_path)
    ids = outreach.draft(store, settings)
    rows = {r["channel"]: r for r in store.tables["outreach"]}
    assert len(ids) == 2 and set(rows) == {"email", "linkedin_manual"}
    email, li = rows["email"], rows["linkedin_manual"]
    assert (email["contact_id"], email["to_email"], email["status"]) == (founder["id"], founder["email"], "draft")
    assert email["checks"]["ok"] and email["checks"]["recipient"] == {"channel": "email", "reason": "verified"}
    assert (li["contact_id"], li["to_email"], li["status"]) == (cto["id"], None, "draft")
    note = li["subject"]
    assert len(note) <= NOTE_LIMIT and note.startswith("Hi Rahul,") and "Acme Freight" in note
    assert not urls(note) and not emails(note)
    assert li["checks"]["linkedin"] == {"ok": True, "note_chars": len(note), "limit": NOTE_LIMIT, "profile_url": LINKEDIN,
                                        "connected": False}
    assert word_count(li["body"]) <= 120 and li["checks"]["max_words"] == 120 and li["checks"]["ok"]
    for row in (email, li):                                       # the AI's text is kept to learn from owner edits
        assert row["checks"]["original"] == {"subject": row["subject"], "body": row["body"]}
    assert outreach.draft(store, settings) == []                  # one round per company


def test_room_in_the_daily_cap_limits_people(tmp_path):
    settings, store, *_ = world(tmp_path, drafts_per_day=1)
    assert len(outreach.draft(store, settings)) == 1 and store.tables["outreach"][0]["channel"] == "email"


def test_package_splits_email_and_linkedin_and_reuses_drafts(tmp_path):
    settings, store, company, job, founder, cto = world(tmp_path)
    store.insert("contacts", [{"company_id": company["id"], "name": "Sam Lee", "title": "Staff Engineer",
                               "email": "sam@acmefreight.example", "email_status": "verified"}])
    pkg = outreach.package(store, settings, company_id=company["id"], job_id=job["id"], opportunity_id=7)
    assert len(pkg["outreach_ids"]) == 1 and len(pkg["linkedin_ids"]) == 1 and pkg["reused"] is False
    assert pkg["opportunity_id"] == 7 and pkg["deferred"] is None
    assert {p["channel"] for p in pkg["people"]} == {"email", "linkedin_manual"}
    assert any(s["reason"] == "not a decision-maker for this role" for s in pkg["skipped"])
    assert all(r["job_id"] == job["id"] for r in store.tables["outreach"])
    again = outreach.package(store, settings, company_id=company["id"])
    assert again["reused"] and again["outreach_ids"] == pkg["outreach_ids"] and len(store.tables["outreach"]) == 2
    store.update("outreach", {"id": pkg["outreach_ids"][0]}, {"status": "sent"})
    done = outreach.package(store, settings, company_id=company["id"])
    assert done["outreach_ids"] == [] and "already contacted" in done["deferred"]
    with pytest.raises(ValueError, match="no company"):
        outreach.package(store, settings, company_id=9999)


def test_package_waits_when_the_draft_cap_is_reached_and_skips_unreachable_people(tmp_path):
    settings, store, company, job, founder, cto = world(tmp_path, drafts_per_day=0)
    pkg = outreach.package(store, settings, company_id=company["id"])
    assert pkg["outreach_ids"] == [] and "drafts_per_day" in pkg["deferred"]
    other = seed_company(store, name="Beta Ledger", website="https://betaledger.example")
    store.insert("contacts", [{"company_id": other["id"], "name": "Wei Tan", "title": "CTO",
                               "email": "wei@betaledger.example", "email_status": "invalid"}])
    settings = make_settings(tmp_path, caps={"drafts_per_day": 10})
    pkg = outreach.package(store, settings, company_id=other["id"])
    assert pkg["outreach_ids"] == [] and pkg["linkedin_ids"] == [] and "invalid" in pkg["skipped"][0]["reason"]


def test_connection_notes_stay_within_200_characters(tmp_path):
    settings = make_settings(tmp_path)
    profile = load_profile(settings)
    long_company = {"name": "The Extremely Long Named Logistics And Supply Chain Optimisation Company Of Examples"}
    note = connection_note(profile, {"name": "Bartholomew Example"}, long_company,
                           {"title": "Senior Forward Deployed AI Engineer, Enterprise Logistics Integrations"})
    assert len(note) <= NOTE_LIMIT and note.startswith("Hi Bartholomew,")
    assert connection_note(profile, None, {"name": "Acme"}, None).startswith("Hi, I'm Asha")


def test_package_on_the_real_sqlite_store(tmp_path):
    from core_helpers import local_store
    settings = make_settings(tmp_path, caps={"drafts_per_day": 10})
    store = local_store(tmp_path, settings)
    try:
        _, _, company, job, *_ = world(tmp_path, store=store)
        pkg = outreach.package(store, settings, company_id=company["id"], job_id=job["id"])
        rows = store.select("outreach", order="id")
        assert len(pkg["outreach_ids"]) == 1 and len(pkg["linkedin_ids"]) == 1 and len(rows) == 2
        li = next(r for r in rows if r["channel"] == "linkedin_manual")
        assert li["to_email"] is None and li["checks"]["linkedin"]["ok"] and li["checks"]["original"]["body"]
    finally:
        store.close()
