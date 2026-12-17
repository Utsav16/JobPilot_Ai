"""Shared helpers for the runtime tests (test_runtime_*.py): settings, stores, synthetic seeds and fakes.

No network: other teams' entrypoints are replaced by `FakeTeams` (passed to the runner as `entrypoints`), Gmail by
FakeGmail-like fakes, Telegram by `jobpilot.notify.telegram.FakeTelegram`, HTTP by httpx.MockTransport. All data
is synthetic (`.example` domains, the fictional person in profile.example/). This module has no tests itself.
"""
from __future__ import annotations

import itertools
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from jobpilot.config import REPO_ROOT, EmbedConfig, LLMConfig, NotifyConfig, Settings
from jobpilot.store.local import LocalStore

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 6, 30, tzinfo=UTC)          # Wednesday 12:00 IST (outside quiet hours)
EXAMPLE_PROFILE = REPO_ROOT / "profile.example"
FIXTURES = Path(__file__).parent / "fixtures" / "runtime"
GOOD_CHECKS = {"facts": {"ok": True, "unsupported": []}, "them": {"ok": True, "unsourced": []},
               "rubric": {"score": 4.5, "notes": []}, "length_words": 110, "ok": True}
CHAT_ID = "1001"
_SEQ = itertools.count(1)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat()


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Offline-style settings under tmp_path (never from .env): fake LLM, hash embeddings, example profile."""
    base: dict[str, Any] = {"owner_id": "test-owner", "data_dir": tmp_path / "data", "profile_dir": EXAMPLE_PROFILE,
                            "sources_path": tmp_path / "sources.yaml", "llm": LLMConfig(provider="fake"),
                            "embed": EmbedConfig(provider="hash")}
    base.update(overrides)
    return Settings(**base)


def telegram_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Settings with phone approvals on (fake token, the fake owner chat)."""
    return make_settings(tmp_path, notify=NotifyConfig(telegram=True), telegram_bot_token="test-token-123",
                         telegram_chat_id=CHAT_ID, **overrides)


def local_store(tmp_path: Path, settings: Settings, name: str = "runtime.sqlite3") -> LocalStore:
    return LocalStore(settings, path=tmp_path / name)


# --------------------------------------------------------------------------------------------- seeds
def seed_job(store: Any, *, company: str = "Acme Freight", domain: str = "acmefreight.example", score: float = 85.0,
             decided: str | None = None, status: str = "shortlisted", eligibility: str = "india_ok",
             title: str = "Forward Deployed Engineer", external_id: str | None = None,
             url: str | None = None) -> tuple[dict, dict]:
    """A company, a job and its match. Returns (company, job)."""
    rows = store.select("companies", {"name": company}, limit=1)
    comp = rows[0] if rows else store.insert("companies", [{"name": company, "domain": domain,
                                                            "website": f"https://{domain}"}])[0]
    ext = external_id or f"{company}-{title}"
    job = store.insert("jobs", [{"source_kind": "greenhouse", "source_token": "acme", "external_id": ext,
                                 "company_id": comp["id"], "company_name": company, "title": title,
                                 "url": url or f"https://boards.greenhouse.io/acme/jobs/{zlib.crc32(ext.encode())}",
                                 "location_text": "Remote, India", "family": "fde", "eligibility": eligibility,
                                 "status": status, "description": "Python, SQL, LLM evals."}])[0]
    store.insert("matches", [{"job_id": job["id"], "score": score, "decided": decided}])
    return comp, job


def seed_verification(store: Any, job: dict, *, verdict: str = "verified", score: float = 0.9,
                      checked_at: datetime = NOW) -> dict:
    return store.upsert("verifications", [{"job_id": job["id"], "company_id": job.get("company_id"),
                                           "verdict": verdict, "score": score,
                                           "signals": [{"signal": "own_ats_board", "value": True, "weight": 0.3,
                                                        "evidence_url": job["url"]}],
                                           "checked_at": iso(checked_at)}])[0]


def seed_opportunity(store: Any, job: dict, *, stage: str = "discovered", priority: float = 70.0,
                     package: dict | None = None, autonomy: str = "approve_package",
                     approved_at: datetime | None = None, stage_updated_at: datetime = NOW) -> dict:
    row: dict[str, Any] = {"job_id": job["id"], "company_id": job.get("company_id"), "stage": stage,
                           "priority": priority, "package": package or {}, "autonomy": autonomy,
                           "stage_updated_at": iso(stage_updated_at)}
    if approved_at is not None:
        row["approved_at"] = iso(approved_at)
    return store.insert("opportunities", [row])[0]


def seed_contact(store: Any, company: dict, *, name: str = "Priya Nair", email: str = "priya@acmefreight.example",
                 email_status: str = "verified", title: str = "Co-founder & CEO", source: str = "team_page") -> dict:
    return store.insert("contacts", [{"company_id": company["id"], "name": name, "email": email, "title": title,
                                      "role": title, "email_status": email_status, "source": source,
                                      "email_source": source}])[0]


def seed_outreach(store: Any, company: dict, job: dict | None, contact: dict | None, *, channel: str = "email",
                  status: str = "draft", kind: str = "initial", checks: dict | None = None,
                  subject: str = "A small eval harness for your freight quotes") -> dict:
    return store.insert("outreach", [{"company_id": company["id"], "job_id": (job or {}).get("id"),
                                      "contact_id": (contact or {}).get("id"), "channel": channel, "kind": kind,
                                      "to_email": (contact or {}).get("email") if channel == "email" else None,
                                      "subject": subject, "body": "Hello, synthetic body text.",
                                      "checks": GOOD_CHECKS if checks is None else checks, "status": status}])[0]


def seed_resume(store: Any, job: dict, *, status: str = "draft", ok: bool = True, version: str | None = None) -> dict:
    return store.insert("resume_versions", [{"job_id": job["id"], "family": "fde",
                                             "version": version or f"rv-{job['id']}-{status}",
                                             "checks": {"ok": ok, "facts": {"ok": ok, "unsupported": []}},
                                             "status": status}])[0]


def seed_application(store: Any, job: dict, opp: dict | None = None, *, status: str = "prepared", ok: bool = True,
                     resume: dict | None = None) -> dict:
    return store.insert("applications", [{"job_id": job["id"], "opportunity_id": (opp or {}).get("id"),
                                          "ats": "greenhouse", "form_url": f"{job['url']}#app",
                                          "resume_version_id": (resume or {}).get("id"), "checks": {"ok": ok},
                                          "status": status}])[0]


def ready_package(store: Any, *, application: bool = True, emails: int = 1, linkedin: bool = True,
                  email_status: str = "verified", checks: dict | None = None, autonomy: str = "approve_package",
                  verdict: str = "verified", trust: float = 0.9, score: float = 85.0) -> dict[str, Any]:
    """An opportunity at awaiting_approval with a full package. Returns the rows by name."""
    n = next(_SEQ)
    company, job = seed_job(store, score=score, title=f"Forward Deployed Engineer {n}")
    seed_verification(store, job, verdict=verdict, score=trust)
    opp = seed_opportunity(store, job, stage="awaiting_approval", priority=86, autonomy=autonomy)
    resume = seed_resume(store, job)
    app = seed_application(store, job, opp, resume=resume) if application else None
    contacts = [seed_contact(store, company, name=f"Person {n}-{i}", email=f"person{n}-{i}@acmefreight.example",
                             email_status=email_status) for i in range(emails)]
    mails = [seed_outreach(store, company, job, c, checks=checks) for c in contacts]
    li = seed_outreach(store, company, job, None, channel="linkedin_manual", checks=checks) if linkedin else None
    package = {"resume_version_id": resume["id"], "application_id": app["id"] if app else None,
               "outreach_ids": [m["id"] for m in mails], "linkedin_ids": [li["id"]] if li else [],
               "artifact_id": None}
    store.update("opportunities", {"id": opp["id"]}, {"package": package})
    opp = store.select("opportunities", {"id": opp["id"]})[0]
    return {"company": company, "job": job, "opp": opp, "resume": resume, "application": app, "contacts": contacts,
            "emails": mails, "linkedin": li, "package": package}


def events(store: Any, type: str) -> list[dict]:
    return store.select("events", {"type": type}, order="id")


def tasks(store: Any, **where: Any) -> list[dict]:
    return store.select("tasks", where or None, order="id")


# --------------------------------------------------------------------------------------------- fake teams
class FakeBrowser:
    """Stands in for apply.browser.FakeBrowser (the apply team's fake is not needed by these tests)."""

    def __repr__(self) -> str:
        return "FakeBrowser()"


class FakeTeams:
    """Fake entrypoints of the research, apply, brain and ai teams, recording every call.

    `entrypoints()` maps "module.attr" -> function, the runner's override registry."""

    def __init__(self, *, verdict: str = "verified", trust: float = 0.9, ats: str = "greenhouse",
                 people: int = 1, email_status: str = "verified", submit_status: str = "submitted",
                 drafts: bool = True, linkedin: bool = True) -> None:
        self.verdict, self.trust, self.ats = verdict, trust, ats
        self.people, self.email_status, self.submit_status = people, email_status, submit_status
        self.drafts, self.linkedin = drafts, linkedin
        self.calls: list[tuple[str, dict]] = []
        self.gmail_sent: list[dict] = []

    def _log(self, name: str, **kw: Any) -> None:
        self.calls.append((name, kw))

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    # research team
    def check_job(self, store: Any, settings: Any, job_id: int, *, http: Any = None, search: Any = None,
                  now: Any = None) -> dict:
        self._log("verify.check_job", job_id=job_id, http=http, search=search)
        job = store.select("jobs", {"id": job_id})[0]
        return store.upsert("verifications", [{"job_id": job_id, "company_id": job.get("company_id"),
                                               "verdict": self.verdict, "score": self.trust,
                                               "signals": [{"signal": "scam_phrases" if self.verdict == "scam"
                                                            else "own_ats_board", "value": True,
                                                            "weight": -1.0 if self.verdict == "scam" else 0.3,
                                                            "evidence_url": job["url"]}],
                                               "checked_at": iso(now or NOW)}])[0]

    def research_run(self, store: Any, settings: Any, *, company_ids: list[int] | None = None,
                     limit: int | None = None, http: Any = None) -> list[int]:
        self._log("research.run", company_ids=company_ids, limit=limit, http=http)
        rows = store.insert("briefs", [{"company_id": c, "summary": "Synthetic brief.",
                                        "sources": [f"https://co{c}.example/about"]} for c in company_ids or []])
        return [r["id"] for r in rows]

    def people_find(self, store: Any, settings: Any, *, company_id: int, http: Any = None, search: Any = None,
                    finder: Any = None, now: Any = None) -> list[int]:
        self._log("people.find", company_id=company_id)
        ids = []
        for i in range(self.people):
            email = f"lead{i}@acmefreight.example"
            found = store.select("contacts", {"company_id": company_id, "email": email})
            row = found[0] if found else store.insert("contacts", [{
                "company_id": company_id, "name": f"Lead {i}", "email": email, "title": "Head of Engineering",
                "email_status": self.email_status, "source": "team_page", "email_source": "team_page"}])[0]
            ids.append(row["id"])
        return ids

    # apply team
    def tailor(self, store: Any, settings: Any, *, job_id: int, now: Any = None) -> dict:
        self._log("resume.tailor", job_id=job_id)
        n = len(store.select("resume_versions", {"job_id": job_id}))
        return store.insert("resume_versions", [{"job_id": job_id, "family": "fde", "version": f"rv-{job_id}-{n + 1}",
                                                 "checks": {"ok": True}, "status": "draft"}])[0]

    def detect_ats(self, url: str) -> tuple[str, dict]:
        self._log("apply.detect_ats", url=url)
        return (self.ats, {"board": "acme"} if self.ats != "other" else {})

    def prepare_application(self, store: Any, settings: Any, *, job_id: int, opportunity_id: int | None = None,
                            resume_version_id: int | None = None, http: Any = None) -> dict:
        self._log("apply.prepare", job_id=job_id, opportunity_id=opportunity_id, resume_version_id=resume_version_id)
        job = store.select("jobs", {"id": job_id})[0]
        return store.upsert("applications", [{"job_id": job_id, "opportunity_id": opportunity_id, "ats": self.ats,
                                              "form_url": job["url"], "resume_version_id": resume_version_id,
                                              "checks": {"ok": True}, "status": "prepared"}])[0]

    def submit(self, store: Any, settings: Any, *, application_id: int, browser: Any = None, now: Any = None) -> dict:
        self._log("apply.submit", application_id=application_id, browser=browser)
        app = store.select("applications", {"id": application_id})[0]
        if app["status"] != "approved":
            raise AssertionError("the fake ATS was asked to submit an application that is not approved")
        values: dict[str, Any] = {"status": self.submit_status}
        if self.submit_status == "submitted":
            values["submitted_at"] = iso(now or NOW)
        else:
            values["error"] = "CAPTCHA on the form"
        return store.update("applications", {"id": application_id}, values)[0]

    def send_approved(self, store: Any, settings: Any, *, gmail: Any = None, now: Any = None,
                      outreach_ids: list[int] | None = None) -> dict:
        self._log("gmail.send_approved", outreach_ids=outreach_ids, gmail=gmail)
        sent = []
        for row in store.select("outreach", {"id": ("in", list(outreach_ids or [])), "status": "approved",
                                             "channel": "email"}):
            self.gmail_sent.append({"to": row["to_email"], "subject": row["subject"]})
            store.update("outreach", {"id": row["id"]}, {"status": "sent", "sent_at": iso(now or NOW),
                                                        "gmail_thread_id": f"t{row['id']}"})
            sent.append({"id": row["id"]})
        return {"sent": sent, "skipped": [], "failed": [], "cap": 12, "sent_today": len(sent), "quiet_hours": False}

    # brain / ai teams
    def draft(self, store: Any, settings: Any, *, company_ids: list[int] | None = None,
              limit: int | None = None) -> list[int]:
        self._log("outreach.draft", company_ids=company_ids, limit=limit)
        if not self.drafts:
            return []
        out = []
        for cid in company_ids or []:
            if store.select("outreach", {"company_id": cid, "kind": "initial",
                                         "status": ("in", ["draft", "approved", "sent"])}):
                continue                                          # like outreach.draft: one first round per company
            contact = (store.select("contacts", {"company_id": cid, "email_status": "verified"}, limit=1) or [None])[0]
            if contact is not None:
                out.append(store.insert("outreach", [{"company_id": cid, "contact_id": contact["id"],
                                                      "channel": "email", "kind": "initial",
                                                      "to_email": contact["email"], "subject": "A small demo",
                                                      "body": "Synthetic draft.", "checks": GOOD_CHECKS}])[0]["id"])
            if self.linkedin:
                out.append(store.insert("outreach", [{"company_id": cid, "channel": "linkedin_manual",
                                                      "kind": "initial", "subject": None, "body": "Synthetic note.",
                                                      "checks": GOOD_CHECKS}])[0]["id"])
        return out

    def package(self, store: Any, settings: Any, *, company_id: int, job_id: int | None = None,
                opportunity_id: int | None = None, now: Any = None) -> dict[str, Any]:
        """Like outreach.package (brain team): draft the first round, return the ids split by channel."""
        self.draft(store, settings, company_ids=[company_id], limit=1)
        rows = store.select("outreach", {"company_id": company_id, "kind": "initial",
                                         "status": ("in", ["draft", "approved"])}, order="id")
        return {"outreach_ids": [o["id"] for o in rows if o.get("channel") != "linkedin_manual"],
                "linkedin_ids": [o["id"] for o in rows if o.get("channel") == "linkedin_manual"],
                "people": [], "skipped": [], "reused": False, "deferred": None}

    def followups(self, store: Any, settings: Any, *, now: Any = None) -> list[int]:
        self._log("outreach.followups")
        return []

    def inbox_sync(self, store: Any, settings: Any, *, gmail: Any = None, now: Any = None) -> dict:
        self._log("inbox.sync", gmail=gmail)
        return {"listed": 0, "new": 0}

    def collect_run(self, store: Any, settings: Any, **kw: Any) -> dict:
        self._log("collect.run", **kw)
        return {"fetched": 0, "kept": 0, "new": 0, "updated": 0, "closed": 0, "errors": 0, "blocked": 0,
                "sources": {}}

    def reflect(self, store: Any, settings: Any, *, now: Any = None) -> dict:
        self._log("brain.reflect.daily")
        return {"lessons": 0}

    def sprint(self, store: Any, settings: Any, *, now: Any = None) -> dict:
        self._log("brain.sprint.weekly")
        return {"candidates": 0}

    def entrypoints(self, *, without: tuple[str, ...] = ()) -> dict[str, Any]:
        table = {"verify.check_job": self.check_job, "research.run": self.research_run,
                 "people.find": self.people_find, "resume.tailor": self.tailor, "apply.detect_ats": self.detect_ats,
                 "apply.prepare": self.prepare_application, "apply.submit": self.submit,
                 "gmail.send_approved": self.send_approved, "outreach.draft": self.draft,
                 "outreach.package": self.package,
                 "outreach.followups": self.followups, "inbox.sync": self.inbox_sync,
                 "collect.run": self.collect_run, "brain.reflect.daily": self.reflect,
                 "brain.sprint.weekly": self.sprint}
        return {k: (None if k in without else v) for k, v in table.items()} | {k: None for k in without
                                                                                 if k not in table}


class FakeMail:
    """A minimal Gmail fake (send/list_ids/get) for handlers that only pass the client through."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send(self, to: str, subject: str, body: str, *, thread_id: str | None = None,
             in_reply_to: str | None = None) -> dict:
        self.sent.append({"to": to, "subject": subject})
        return {"id": f"m{len(self.sent)}", "threadId": thread_id or f"t{len(self.sent)}"}

    def list_ids(self, query: str, max_results: int = 50) -> list[str]:
        return []

    def get(self, message_id: str) -> dict:
        raise KeyError(message_id)


def later(minutes: float = 0, hours: float = 0, days: float = 0) -> datetime:
    return NOW + timedelta(minutes=minutes, hours=hours, days=days)
