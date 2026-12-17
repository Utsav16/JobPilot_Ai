"""v2 end to end, offline: one opportunity through every real module, and the safety gates around it.

discovered → verified → qualified → researched → people_found → prepared → awaiting_approval (verify, research,
people, resume, apply, ideas, outreach, notify) → the owner approves → applied (apply.submit with FakeBrowser) and
the email sent (gmail.send_approved with FakeGmail) → interviewing (inbox.sync reads an invite). The world is the
demo's synthetic one (`jobpilot.demo.world` / `demo.net`), reduced to one company's board.

Safety gates: nothing is sent before approval; a `risky` contact is never emailed (not drafted as an email, and the
sender refuses it even when an email to them is approved); a "real" client (`real = True`) with send_enabled=false
sends nothing; the kill switch stops the next cycle.
"""
from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from jobpilot import collect, config, gmail as gmail_mod, live, rag, screen
from jobpilot.agent import approvals, queue
from jobpilot.agent.runner import run_cycle
from jobpilot.apply.browser import FakeBrowser
from jobpilot.daily import offline_settings
from jobpilot.demo.clock import DemoClock, DemoStore, simulation
from jobpilot.demo.net import fake_search, http_client
from jobpilot.demo.world import BY_NAME, World
from jobpilot.gmail import FakeGmail
from jobpilot.notify.telegram import FakeTelegram
from jobpilot.people import FakeFinder

COMPANY = "Tidewater Freight AI"
OWNER = "asha.rao@example.com"
T0 = datetime(2026, 12, 10, 4, 30, tzinfo=timezone.utc)          # Thursday 10:00 IST: outside quiet hours
PIPELINE = ["discovered", "verified", "qualified", "researched", "people_found", "prepared", "awaiting_approval"]


class RealGmail(FakeGmail):
    """A client with real side effects as far as the sender can tell (`real = True`); it must never be used."""
    real = True

    def send(self, *args: Any, **kwargs: Any) -> dict[str, str]:
        raise AssertionError("a real Gmail client was asked to send while send_enabled is off")


class World1:
    """One company's synthetic world, its store and the agent's fakes, on a settable clock."""

    def __init__(self, root: Path) -> None:
        profile = root / "profile"
        shutil.copytree(config.REPO_ROOT / "profile.example", profile)
        co = BY_NAME[COMPANY]
        sources = root / "sources.yaml"
        sources.write_text(f'sources:\n  - {{company: "{co.name}", kind: {co.kind}, token: "{co.token}"}}\nfeeds:\n'
                           "  hn_whos_hiring: {enabled: false}\n  remoteok: {enabled: false}\n"
                           "  remotive: {enabled: false}\n  email_alerts: {enabled: false}\n", encoding="utf-8")
        self.settings = offline_settings(config.Settings().model_copy(update={
            "owner_id": "it-owner", "data_dir": root / "data", "profile_dir": profile, "sources_path": sources}))
        self.clock = DemoClock(T0)
        self.store = DemoStore(self.settings, path=root / "data" / "it.sqlite3", clock=self.clock)
        self.world = World(start=T0)
        self.http, self.transport = http_client(self.world, self.settings)
        self.gmail = FakeGmail(me=OWNER, clock=self.clock)
        self.browser = FakeBrowser()
        self.clients: dict[str, Any] = {
            "http": self.http, "gmail": self.gmail, "browser": self.browser, "search": fake_search(self.world),
            "finder": FakeFinder(), "telegram": FakeTelegram(chat_id="1001", clock=self.clock.timestamp)}
        self.store.upsert("settings", [{"daily_send_cap": 12}])
        self.store.upsert("companies", [{"name": co.name, "domain": co.domain, "website": f"https://{co.domain}",
                                         "stage": co.stage, "size_hint": co.size, "domain_tags": list(co.tags)}])

    def close(self) -> None:
        self.store.close()
        self.http.close()
        self.transport.close()

    def cycle(self, minutes: int, **clients: Any) -> dict[str, Any]:
        """One agent cycle `minutes` after T0 (clients overrides the agent's fakes for this cycle)."""
        now = self.clock.set(T0 + timedelta(minutes=minutes))
        return run_cycle(self.store, self.settings, offline=True, now=now, clients={**self.clients, **clients})

    def opportunity(self) -> dict[str, Any]:
        rows = self.store.select("opportunities")
        assert len(rows) == 1, [r["stage"] for r in rows]
        return rows[0]

    def outreach(self, **where: Any) -> list[dict[str, Any]]:
        return self.store.select("outreach", where or None, order="id")


@pytest.fixture()
def w(tmp_path: Path):
    world = World1(tmp_path)
    with simulation():          # the polite 1 s/host throttles wait in simulated time (everything is in-process)
        yield world
    world.close()


def _discover_one(w: World1) -> None:
    """Collect and screen the board, then the owner pursues the best role and skips the others (dashboard)."""
    collect.run(w.store, w.settings, http=w.http)
    screen.run(w.store, w.settings)
    matches = sorted(w.store.select("matches"), key=lambda m: -m["score"])
    for i, m in enumerate(matches):
        decision = "pursue" if i == 0 else "skip"
        w.store.update("matches", {"job_id": m["job_id"]}, {"decided": decision, "decided_at": T0.isoformat()})
        w.store.update("jobs", {"id": m["job_id"]}, {"status": "pursuing" if i == 0 else "skipped"})
    rag.ingest_profile(w.store, w.settings)


def test_one_opportunity_through_every_module_and_the_safety_gates(w: World1) -> None:
    _discover_one(w)

    # --- the agent builds the package in one cycle and waits for the owner
    w.cycle(0)
    opp = w.opportunity()
    assert opp["stage"] == "awaiting_approval"
    path = [e["payload"]["to"] for e in w.store.select("events", {"type": "stage_changed"}, order="id")]
    assert path == PIPELINE
    assert w.store.select("verifications")[0]["verdict"] == "verified" and w.store.select("briefs")
    pkg = opp["package"]
    app = w.store.select("applications", {"id": pkg["application_id"]})[0]
    assert app["status"] == "prepared" and pkg["resume_version_id"] and pkg["outreach_ids"] and pkg["linkedin_ids"]
    assert w.store.select("notifications", {"type": "approval_request", "channel": "dashboard", "status": "sent"})

    # gate 1: nothing is sent before approval (another cycle, and the sender run directly)
    w.cycle(60)
    assert gmail_mod.send_approved(w.store, w.settings, gmail=w.gmail, now=w.clock())["sent"] == []
    assert w.gmail.sent == [] and w.browser.submits == []
    assert {o["status"] for o in w.outreach()} == {"draft"} and w.opportunity()["stage"] == "awaiting_approval"

    # gate 2: a risky contact is never drafted as an email (LinkedIn draft for the owner instead)
    contacts = {c["id"]: c for c in w.store.select("contacts")}
    risky = {c["id"] for c in contacts.values() if c["email_status"] == "risky"}
    assert risky, "the founder's address is only a pattern guess in this world"
    for o in w.outreach():
        if o["contact_id"] in risky:
            assert o["channel"] == "linkedin_manual" and o["to_email"] is None
    emailed = {o["to_email"] for o in w.outreach(channel="email")}
    assert emailed and all(contacts[o["contact_id"]]["email_status"] == "verified" for o in w.outreach(channel="email"))

    # --- the owner approves; the next cycle submits the form and sends the email
    approvals.approve_package(w.store, w.settings, opp["id"], by="owner:dashboard", now=w.clock())
    w.cycle(90)
    app = w.store.select("applications", {"id": app["id"]})[0]
    assert app["status"] == "submitted" and w.browser.submits == [app["form_url"]]
    assert {m["to"] for m in w.gmail.sent} == emailed
    assert w.opportunity()["stage"] == "applied"
    assert {o["status"] for o in w.outreach(channel="email")} == {"sent"}

    # gate 2 (sender side): even an approved email to the risky address is refused, nothing is sent
    founder = next(contacts[i] for i in risky if contacts[i]["email"])
    row = w.store.insert("outreach", [{"company_id": founder["company_id"], "job_id": opp["job_id"],
                                       "contact_id": founder["id"], "channel": "email", "kind": "initial",
                                       "to_email": founder["email"], "subject": "Hello", "body": "Hi",
                                       "status": "approved"}])[0]
    res = gmail_mod.send_approved(w.store, w.settings, gmail=w.gmail, now=w.clock(), outreach_ids=[row["id"]])
    assert res["sent"] == [] and "recipient not allowed" in res["failed"][0]["error"]
    assert founder["email"] not in {m["to"] for m in w.gmail.sent}

    # --- an interview invite arrives in the same thread: the inbox moves the stage
    w.gmail.deliver(from_addr=f"Nisha Rao <{next(iter(emailed))}>", subject="Interview: Forward Deployed Engineer",
                    body="Hi Asha, thanks for writing. We'd like to invite you to an interview with our team next "
                         "week. Best, Nisha", date=w.clock() + timedelta(minutes=5))
    w.cycle(120)
    assert w.opportunity()["stage"] == "interviewing"
    invite = w.store.select("messages", {"direction": "in", "classification": "interview_invite"})
    assert len(invite) == 1 and invite[0]["job_id"] == opp["job_id"] and invite[0]["handled"] is False

    # gate 3: a real client with send_enabled=false sends nothing (the sender and the agent's send task)
    reply = w.outreach(kind="reply", status="draft")[0]
    w.store.update("outreach", {"id": reply["id"]}, {"status": "approved"})          # the owner approves the reply
    real = RealGmail(me=OWNER, clock=w.clock)
    assert live.switches(w.store, w.settings)["send_enabled"] is False
    res = gmail_mod.send_approved(w.store, w.settings, gmail=real, now=w.clock())
    assert res["sent"] == [] and "send_enabled=false" in res["refused"]
    task = queue.enqueue(w.store, "send", opportunity_id=opp["id"], payload={"outreach_ids": [reply["id"]],
                                                                             "by": "owner"}, priority=80,
                         run_after=w.clock() + timedelta(minutes=1))
    w.cycle(150, gmail=real)
    task = queue.get(w.store, task["id"])
    assert task["status"] == "queued" and "sending is off" in task["result"]["deferred"]
    assert w.store.select("outreach", {"id": reply["id"]})[0]["status"] == "approved"

    # gate 4: the kill switch stops the next cycle at once
    research = queue.enqueue(w.store, "research", opportunity_id=opp["id"], payload={"by": "owner"}, priority=80,
                             run_after=w.clock())
    live.stop(w.store, w.settings, reason="the owner pressed Stop")
    tasks_before = {t["id"]: (t["status"], t["attempts"]) for t in w.store.select("tasks")}
    result = w.cycle(180)
    assert result["stopped"] is True and result["stats"]["outcomes"] == {}
    assert {t["id"]: (t["status"], t["attempts"]) for t in w.store.select("tasks")} == tasks_before
    assert queue.get(w.store, research["id"])["status"] == "queued"
    beat = w.store.select("agent_runs", {"kind": "heartbeat"}, order="id", desc=True, limit=1)[0]
    assert beat["stats"]["agent_enabled"] is False
    assert (w.settings.data_dir / "STOP").exists()
    assert len(w.gmail.sent) == len(emailed) and w.browser.submits == [app["form_url"]]
    assert not any(h.endswith("linkedin.com") for h in w.transport.hits)


# --------------------------------------------------------------------------------------------- regressions found by the demo
def test_hunter_invalid_marks_the_found_address_invalid(w: World1) -> None:
    """people.find: the verifier's `invalid` about the finder's own address wins over the provisional `risky`."""
    from jobpilot import people

    co = w.store.select("companies")[0]
    address = "karan.m@tidewater-freight.example"
    finder = FakeFinder(finds={("karan", "mehta", "tidewater-freight.example"): {"email": address, "score": 40}},
                        verifications={address: {"email": address, "status": "invalid", "score": 5}})
    people.find(w.store, w.settings, company_id=co["id"], http=w.http, search=w.clients["search"], finder=finder)
    karan = w.store.select("contacts", {"name": "Karan Mehta"})[0]
    assert (karan["email"], karan["email_status"], karan["email_source"]) == (address, "invalid", "hunter")


def test_a_no_from_the_company_stops_its_follow_ups(w: World1) -> None:
    """outreach.followups: an ATS rejection (not in our thread) stops follow-ups for the company (constitution 3.2)."""
    from jobpilot import outreach

    co = w.store.select("companies")[0]
    sent = w.store.insert("outreach", [{"company_id": co["id"], "channel": "email", "kind": "initial",
                                        "to_email": "nisha@tidewater-freight.example", "subject": "Hello",
                                        "body": "Hi Nisha", "status": "sent",
                                        "sent_at": (T0 - timedelta(days=5)).isoformat(),
                                        "gmail_thread_id": "thr-1", "gmail_message_id": "msg-1"}])[0]
    no = w.store.insert("messages", [{"company_id": co["id"], "direction": "in", "classification": "rejection",
                                      "from_addr": "no-reply@greenhouse.io", "gmail_message_id": "ats-1",
                                      "gmail_thread_id": "ats-thread", "subject": "Your application"}])[0]
    assert outreach.followups(w.store, w.settings, now=T0) == []
    w.store.delete("messages", {"id": no["id"]})
    drafted = outreach.followups(w.store, w.settings, now=T0)
    assert len(drafted) == 1 and w.store.select("outreach", {"id": drafted[0]})[0]["gmail_thread_id"] == \
        sent["gmail_thread_id"]
