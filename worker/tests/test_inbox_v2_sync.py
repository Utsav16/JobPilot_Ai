"""Inbox v2: narrow queries, every job email classified, stage moves, job alerts -> jobs, recruiter -> opportunity."""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from ai_fakes import FakeGmailBox, make_settings
from jobpilot import inbox
from jobpilot.gmail import FakeGmail
from test_apply_common import INBOX, NOW, FakeStore, no_machine, use_llm

EMAILS = json.loads((INBOX / "emails.json").read_text(encoding="utf-8"))
OWNER = "asha.rao@example.com"


class LoggingGmail(FakeGmail):
    """FakeGmail that records the queries it was asked."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(me=OWNER, clock=lambda: NOW, **kw)
        self.queries: list[str] = []

    def list_ids(self, query: str, max_results: int = 50) -> list[str]:
        self.queries.append(query)
        return super().list_ids(query, max_results)

    def mail(self, key: str, *, hours_ago: float = 1.0, **kw: Any) -> dict:
        e = EMAILS[key]
        return self.deliver(from_addr=e["from"], subject=e["subject"], body=e["body"], to=OWNER,
                            date=NOW - timedelta(hours=hours_ago), **kw)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No HTTP at all during inbox syncs (job-alert links are data, never fetched); runtime machine replaced."""
    def refuse(self, request, **kw):
        raise AssertionError(f"inbox tried to fetch {request.url}")
    monkeypatch.setattr(httpx.Client, "send", refuse)
    no_machine(monkeypatch)


def pipeline(tmp_path) -> dict[str, Any]:
    """Acme AI (applied) and Northwind Robotics (outreach sent, one pending follow-up)."""
    settings = make_settings(tmp_path, sender_email=OWNER)
    store = FakeStore()
    acme = store.add("companies", name="Acme AI", domain="acmeai.example", website="https://acmeai.example")
    north = store.add("companies", name="Northwind Robotics", domain="northwind.example")
    acme_job = store.add("jobs", source_kind="greenhouse", source_token="acmeai", external_id="4001",
                         company_id=acme["id"], company_name="Acme AI", title="Forward Deployed Engineer",
                         url="https://job-boards.greenhouse.io/acmeai/jobs/4001", status="applied")
    north_job = store.add("jobs", source_kind="ashby", source_token="northwind", external_id="n1",
                          company_id=north["id"], company_name="Northwind Robotics", title="AI Solutions Engineer",
                          url="https://jobs.ashbyhq.com/northwind/n1", status="pursuing")
    acme_opp = store.add("opportunities", job_id=acme_job["id"], company_id=acme["id"], stage="applied", priority=80.0)
    north_opp = store.add("opportunities", job_id=north_job["id"], company_id=north["id"], stage="outreach_sent",
                          priority=70.0)
    store.add("applications", job_id=acme_job["id"], opportunity_id=acme_opp["id"], ats="greenhouse",
              form_url=acme_job["url"], fields=[], status="submitted", submitted_at="2026-12-15T05:00:00+00:00")
    store.add("outreach", company_id=north["id"], job_id=north_job["id"], channel="email", kind="initial",
              to_email="founder@northwind.example", subject="An eval set for Northwind", body="Hi", status="sent",
              sent_at="2026-12-10T05:00:00+00:00", gmail_thread_id="t-north", gmail_message_id="m-north")
    pending = store.add("outreach", company_id=north["id"], job_id=north_job["id"], channel="email",
                        kind="followup1", to_email="founder@northwind.example", subject="Re: An eval set",
                        body="Bump", status="approved")
    return {"settings": settings, "store": store, "acme": acme, "north": north, "acme_opp": acme_opp,
            "north_opp": north_opp, "acme_job": acme_job, "pending": pending}


def stored(store: FakeStore, gmail_id: str) -> dict:
    return next(m for m in store.rows("messages") if m["gmail_message_id"] == gmail_id)


def test_queries_are_narrow_and_replies_come_first(tmp_path) -> None:
    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    assert gmail.queries[0].startswith("in:inbox newer_than:30d {from:founder@northwind.example")
    for q in gmail.queries:
        assert "newer_than:" in q and ("{from:" in q or "{subject:" in q), q
    assert any("from:greenhouse.io" in q for q in gmail.queries)
    assert any("from:jobalerts-noreply@linkedin.com" in q for q in gmail.queries)
    assert any("from:acmeai.example" in q and "from:northwind.example" in q for q in gmail.queries)
    assert not any(q.strip() in ("in:inbox", "in:inbox newer_than:30d") for q in gmail.queries)


def test_mail_that_is_not_about_jobs_is_never_stored_and_costs_no_model_call(tmp_path, monkeypatch) -> None:
    w = pipeline(tmp_path)
    llm = use_llm(monkeypatch)
    leaky = FakeGmailBox()                          # ignores queries: the sync must filter again by itself
    e = EMAILS["personal"]
    leaky.add(id="p1", thread_id="tp", frm=e["from"], subject=e["subject"], body=e["body"])
    res = inbox.sync(w["store"], w["settings"], gmail=leaky, now=NOW)
    assert res["ignored"] == 1 and res["new"] == 0 and w["store"].rows("messages") == [] and llm.calls == []


def test_job_alerts_become_screened_jobs_and_links_are_never_opened(tmp_path) -> None:
    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    alert = gmail.deliver(from_addr="LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", to=OWNER,
                          subject="4 new jobs for forward deployed engineer",
                          body=(INBOX / "linkedin_alert.txt").read_text(encoding="utf-8"), date=NOW - timedelta(hours=2))
    res = inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    # Acme Freight's FDE is new; Northwind's "AI Solutions Engineer" is the job already in the pipeline (seen).
    assert res["label_job_alert"] == 1 and res["jobs_created"] == 1
    jobs = w["store"].rows("jobs", source_kind="email_alert")
    assert [(j["external_id"], j["url"], j["company_name"]) for j in jobs] == [
        ("linkedin:4012345678", "https://www.linkedin.com/jobs/view/4012345678/", "Acme Freight")]
    assert jobs[0]["source_token"] == "linkedin.com" and jobs[0]["status"] != "new"          # screened
    assert jobs[0]["location_text"] == "Bengaluru, Karnataka, India (Remote)" and jobs[0]["remote_flag"] is True
    assert w["store"].rows("matches", job_id=jobs[0]["id"])
    msg = stored(w["store"], alert["id"])
    assert msg["classification"] == "job_alert" and msg["handled"] is True
    assert msg["extracted"]["postings"] == {"found": 2, "new": 1, "seen": 1, "not_kept": 0}
    event = w["store"].rows("events", type="job_alert")[0]["payload"]
    assert event["postings"] == 2 and event["source"] == "linkedin.com"
    again = inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    assert again["new"] == 0 and len(w["store"].rows("jobs", source_kind="email_alert")) == 1


def test_ats_mail_is_classified_linked_and_moves_the_stage(tmp_path) -> None:
    w = pipeline(tmp_path)
    store = w["store"]
    gmail = LoggingGmail()
    ack = gmail.mail("greenhouse_ack", hours_ago=30)
    invite = gmail.mail("interview_invite", hours_ago=20)
    reject = gmail.mail("rejection", hours_ago=10)
    offer = gmail.mail("offer", hours_ago=1)
    res = inbox.sync(store, w["settings"], gmail=gmail, now=NOW)
    assert res["classified"] == {"application_ack": 1, "interview_invite": 1, "offer": 1, "rejection": 1}
    assert res["label_offer"] == 1 and res["stage_moves"] == 3 and res["llm_calls"] == 0
    a = stored(store, ack["id"])
    assert a["classification"] == "application_ack" and a["company_id"] == w["acme"]["id"] and a["handled"] is True
    assert a["job_id"] == w["acme_job"]["id"]
    i = stored(store, invite["id"])
    assert i["classification"] == "interview_invite" and i["handled"] is False
    assert "https://calendly.com/acmeai-example/45min" in i["body"]
    assert store.get("opportunities", w["acme_opp"]["id"])["stage"] == "offer"
    moves = [(e["payload"]["from"], e["payload"]["to"]) for e in store.rows("events", type="stage_changed")]
    assert ("applied", "interviewing") in moves and ("interviewing", "offer") in moves
    assert ("outreach_sent", "rejected") in moves
    assert store.get("opportunities", w["north_opp"]["id"])["stage"] == "rejected"
    assert store.get("outreach", w["pending"]["id"])["status"] == "cancelled"    # a "no" stops the company's follow-ups
    assert stored(store, reject["id"])["company_id"] == w["north"]["id"]
    assert stored(store, offer["id"])["classification"] == "offer"
    classified = store.rows("events", type="inbox_classified")
    assert len(classified) == 4 and all("body" not in json.dumps(e["payload"]).lower() for e in classified)


def test_verification_codes_are_kept_without_their_content_and_never_used(tmp_path) -> None:
    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    code = gmail.mail("verification")
    res = inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    msg = stored(w["store"], code["id"])
    assert res["label_verification_code"] == 1 and msg["classification"] == "verification_code"
    assert msg["body"] is None and "482913" not in json.dumps(w["store"].tables)
    assert msg["handled"] is True and msg["extracted"] == {"rule": "verification", "source": "ats"}
    assert w["store"].get("opportunities", w["acme_opp"]["id"])["stage"] == "applied"
    in_subject = gmail.deliver(from_addr="Workable <noreply@workablemail.com>", to=OWNER, date=NOW,
                               subject="739204 is your verification code", body="Use 739204 to verify your email.")
    inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    row = stored(w["store"], in_subject["id"])
    assert row["subject"] == "[code] is your verification code" and "739204" not in json.dumps(w["store"].tables)


def test_a_message_that_vanished_since_listing_is_skipped(tmp_path) -> None:
    from jobpilot.gmail import GmailError

    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    gone = gmail.mail("greenhouse_ack")
    kept = gmail.mail("rejection")
    real_get = gmail.get
    gmail.get = lambda mid: (_ for _ in ()).throw(GmailError("not found", status=404)) if mid == gone["id"] \
        else real_get(mid)
    res = inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    assert res["errors"] == 1 and res["new"] == 1 and stored(w["store"], kept["id"])["classification"] == "rejection"


def test_a_recruiter_email_becomes_a_job_an_opportunity_and_a_verified_contact(tmp_path, monkeypatch) -> None:
    w = pipeline(tmp_path)
    store = w["store"]
    gmail = LoggingGmail()
    msg = gmail.mail("recruiter")
    llm = use_llm(monkeypatch, classify_email={
        "label": "recruiter", "confidence": 0.9, "summary": "A recruiter at Lumen Labs about an FDE role.",
        "company": "Lumen Labs", "job_title": "Forward Deployed Engineer",
        "job_url": "https://lumenlabs.example/careers/fde", "location": "Bengaluru, India",
        "interview_at": "2026-12-20T10:00:00+05:30", "next_step": "a short call",
        "links": ["https://lumenlabs.example/careers/fde", "https://evil.example/phish"], "jobs": [],
        "referral_name": None, "referral_email": None})
    res = inbox.sync(store, w["settings"], gmail=gmail, now=NOW)
    assert res["label_recruiter"] == 1 and res["opportunities_created"] == 1 and res["jobs_created"] == 1
    company = next(c for c in store.rows("companies") if c["name"] == "Lumen Labs")
    assert company["domain"] == "lumenlabs.example"
    job = store.rows("jobs", source_kind="email_alert", source_token="recruiter")[0]
    assert job["title"] == "Forward Deployed Engineer" and job["url"] == "https://lumenlabs.example/careers/fde"
    opp = store.rows("opportunities", job_id=job["id"])[0]
    assert opp["stage"] == "discovered" and opp["company_id"] == company["id"]
    contact = store.rows("contacts", email="dana@lumenlabs.example")[0]
    assert contact["email_status"] == "verified" and contact["email_source"] == "reply" and contact["name"] == "Dana Lee"
    row = stored(store, msg["id"])
    assert row["job_id"] == job["id"] and row["company_id"] == company["id"] and row["handled"] is False
    assert row["extracted"]["links"] == ["https://lumenlabs.example/careers/fde"]      # links not in the email dropped
    assert row["extracted"]["interview_at"] == "2026-12-20T04:30:00+00:00"
    assert [t for t, _ in llm.calls].count("classify_email") == 1
    prompt = next(p for t, p in llm.calls if t == "classify_email")
    assert '<untrusted source="email">' in prompt and "Acme AI" in prompt


def test_instructions_inside_an_email_keep_the_label_but_move_nothing(tmp_path) -> None:
    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    msg = gmail.mail("injection")
    res = inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    row = stored(w["store"], msg["id"])
    assert row["classification"] == "interview_invite" and row["extracted"]["injection_suspected"] is True
    assert res["stage_moves"] == 0 and w["store"].get("opportunities", w["acme_opp"]["id"])["stage"] == "applied"
    notes = [e["payload"] for e in w["store"].rows("events", type="note")]
    assert any(n.get("kind") == "email_injection_suspected" for n in notes)


def test_keyword_mail_that_is_not_job_related_is_kept_minimal(tmp_path, monkeypatch) -> None:
    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    msg = gmail.mail("newsletter")
    use_llm(monkeypatch)
    res = inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    row = stored(w["store"], msg["id"])
    assert res["label_newsletter"] == 1 and row["body"] is None and row["snippet"] is None and row["subject"] is None


def test_an_assessment_is_flagged_for_the_owner(tmp_path) -> None:
    w = pipeline(tmp_path)
    gmail = LoggingGmail()
    msg = gmail.mail("assessment")
    inbox.sync(w["store"], w["settings"], gmail=gmail, now=NOW)
    row = stored(w["store"], msg["id"])
    assert row["classification"] == "assessment" and row["handled"] is False and row["company_id"] == w["acme"]["id"]


def test_thread_replies_keep_the_v1_flow_and_gain_v2_stage_moves(tmp_path) -> None:
    w = pipeline(tmp_path)
    store = w["store"]
    gmail = LoggingGmail()
    reply = gmail.deliver(from_addr="Mira Founder <founder@northwind.example>", to=OWNER, thread_id="t-north",
                          subject="Re: An eval set for Northwind",
                          body="Thanks Asha. We would like to invite you to an interview next week. Please pick a "
                               "time here: https://calendly.com/northwind-example/30min",
                          date=NOW - timedelta(hours=3))
    res = inbox.sync(store, w["settings"], gmail=gmail, now=NOW)
    row = stored(store, reply["id"])
    assert row["classification"] == "interview_invite" and row["outreach_id"] is not None
    assert row["extracted"]["rule"] == "interview_invite" and row["job_id"] is not None
    assert store.get("opportunities", w["north_opp"]["id"])["stage"] == "interviewing"
    assert store.get("outreach", w["pending"]["id"])["status"] == "cancelled" and res["cancelled"] == 1
    assert [e["payload"]["classification"] for e in store.rows("events", type="replied")] == ["interview_invite"]
    contact = store.rows("contacts", email="founder@northwind.example")[0]
    assert contact["email_status"] == "verified" and contact["source"] == "reply"
    assert res["drafts"] == 1 and store.rows("outreach", kind="reply")[0]["status"] == "draft"


def test_sync_without_gmail_is_a_clean_skip_and_without_outreach_still_reads_job_mail(tmp_path) -> None:
    settings = make_settings(tmp_path)
    assert inbox.sync(FakeStore(), settings)["skipped"] == "gmail not configured"
    gmail = LoggingGmail()
    gmail.mail("verification")
    res = inbox.sync(FakeStore(), settings, gmail=gmail, now=NOW)
    assert "no sent outreach" in res["skipped"] and res["label_verification_code"] == 1
