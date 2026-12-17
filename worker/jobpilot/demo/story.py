"""The demo's week: the real agent works the synthetic world for seven simulated days, and the owner plays their
part the way the dashboard or the Telegram buttons would.

Time: the world's "now" is the most recent Wednesday 11:00 (owner's time zone) before today, so every run gives the
same week with the same weekdays (the sprint runs on Sunday, the weekly report on Monday) and the dashboard's demo
clock starts right after the agent's last heartbeat. The week starts on the Thursday before.

What happens, in short (the opportunities are the best role per company the owner kept):
* Thursday: the owner pursues three roles, keeps one role per company and skips the rest; the agent verifies,
  qualifies, researches, finds people and builds packages within the daily caps. The owner approves Tidewater and
  Kiranaverse, then edits the Ledgerloop email before approving it. Kiranaverse's form shows a CAPTCHA.
* Friday: the owner submits the Kiranaverse form by hand and tells the agent (owner `apply` task, manual), approves
  Monsoon Ops, skips Ferrovia, approves Orbitline from Telegram.
* Saturday to Tuesday: replies (interested, not now), an interview invite, a rejection, an offer, a dry run, a
  second CAPTCHA, a job-alert email, a verification-code email; the Sunday sprint and the Monday report.
* Wednesday morning: another interview invite and a recruiter email arrive; the owner pursues two jobs from the
  job-alert email and answers one of the two gray-zone questions with yes. The last two cycles stop at a small task
  budget (`run_cycle(max_tasks=...)`), so the dashboard catches the agent mid-way: one new job not checked yet
  (discovered), one checked (verified, verdict unknown) and one researched.
Every owner act uses the official functions (approvals.approve_package / skip_package, owner tasks through
agent.queue, the Telegram buttons through FakeTelegram, a draft edit as the dashboard saves it) and is refused
outside the demo database.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from .. import events
from ..agent.common import local_tz
from ..daily import StepResult
from .clock import UTC, DemoClock
from .net import add_captcha

WEEK_DAYS = 7
END_WEEKDAY, END_TIME = 2, "11:00"          # Wednesday 11:00, the demo world's "now"
SNAPSHOT_TASKS = {"10:30": 3, END_TIME: 4}     # Wednesday's last two cycles stop at these task budgets

REPLIES: dict[str, dict[str, Any]] = {       # FakeGmail script: who answers our first email, and after how long
    "wei@ledgerloop.example": {"body": "interested", "delay_hours": 6},
    "imran@monsoon-ops.example": {"body": "not_now", "delay_hours": 20},
}


def shorten(body: str) -> str:
    """The owner's edit: the longest paragraph loses its last sentence (one point per paragraph is enough)."""
    paragraphs = [p for p in str(body or "").split("\n\n") if p.strip()]
    if not paragraphs:
        return body
    longest = max(range(len(paragraphs)), key=lambda i: (len(paragraphs[i]), -i))
    sentences = re.split(r"(?<=[.!?])\s+", paragraphs[longest].strip())
    if len(sentences) > 1:
        paragraphs[longest] = " ".join(sentences[:-1])
    else:
        paragraphs.insert(-1, "Happy to share the code if useful.")
    return "\n\n".join(paragraphs)


def demo_end(settings: Any, today: datetime) -> datetime:
    """The most recent Wednesday 11:00 in the owner's time zone strictly before today's local date (UTC)."""
    tz = local_tz(settings)
    day = today.astimezone(tz).date() - timedelta(days=1)
    while day.weekday() != END_WEEKDAY:
        day -= timedelta(days=1)
    hh, mm = (int(x) for x in END_TIME.split(":"))
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).astimezone(UTC)


@dataclass
class Week:
    """The running demo: the world's clients and clock, and what happened (for the step summaries)."""
    store: Any
    settings: Any
    clock: DemoClock
    clients: dict[str, Any]
    end: datetime
    require_demo: Callable[[Any], None]
    notes: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    cycles: list[dict[str, Any]] = field(default_factory=list)

    # -- time
    @property
    def first_day(self) -> date:
        return (self.end.astimezone(local_tz(self.settings)) - timedelta(days=WEEK_DAYS - 1)).date()

    def at(self, day: int, hhmm: str) -> datetime:
        """UTC instant of `hh:mm` local time on day `day` of the week (0 = the first Thursday)."""
        d = self.first_day + timedelta(days=day)
        hh, mm = (int(x) for x in hhmm.split(":"))
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=local_tz(self.settings)).astimezone(UTC)

    def go(self, day: int, hhmm: str) -> datetime:
        return self.clock.set(self.at(day, hhmm))

    # -- the agent
    def cycle(self, day: int, hhmm: str, *, max_tasks: int = 50) -> dict[str, Any]:
        from ..agent.runner import run_cycle

        now = self.go(day, hhmm)
        result = run_cycle(self.store, self.settings, offline=True, now=now, max_tasks=max_tasks,
                           clients=self.clients)
        stats = result.get("stats") or {}
        self.cycles.append({"day": day, "at": hhmm, "ok": result.get("ok"), "summary": result.get("summary"),
                            "outcomes": stats.get("outcomes") or {}, "by_type": stats.get("by_type") or {}})
        return result

    # -- finding things
    def opportunity(self, company: str, *, stages: tuple[str, ...] | None = None) -> dict[str, Any] | None:
        """The company's opportunity (the agent keeps one per kept role; the owner kept one role per company)."""
        companies = self.store.select("companies", {"name": company}, limit=1)
        if not companies:
            return None
        rows = self.store.select("opportunities", {"company_id": companies[0]["id"]}, order="id")
        rows = [o for o in rows if stages is None or o.get("stage") in stages]
        return rows[0] if rows else None

    def package_rows(self, opp: dict[str, Any]) -> tuple[dict | None, list[dict]]:
        """(application, outreach rows) of an opportunity's package."""
        pkg = opp.get("package") or {}
        app = None
        if pkg.get("application_id") is not None:
            got = self.store.select("applications", {"id": int(pkg["application_id"])}, limit=1)
            app = got[0] if got else None
        ids = [int(i) for i in (pkg.get("outreach_ids") or []) + (pkg.get("linkedin_ids") or [])]
        rows = self.store.select("outreach", {"id": ("in", ids)}, order="id") if ids else []
        return app, rows

    def _miss(self, what: str) -> None:
        self.skipped.append(what)

    # -- the owner's acts (dashboard / Telegram), demo database only
    def approve(self, day: int, hhmm: str, company: str, *, captcha: bool = False) -> dict[str, Any] | None:
        """Approve the company's waiting package from the dashboard (one owner act, approvals.approve_package)."""
        from ..agent import approvals

        self.require_demo(self.store)
        now = self.go(day, hhmm)
        opp = self.opportunity(company, stages=("awaiting_approval",))
        if opp is None or opp.get("approved_at"):
            self._miss(f"approve {company}: no package waiting")
            return None
        app, _ = self.package_rows(opp)
        if captcha and app is not None:
            add_captcha(self.clients["browser"], app["form_url"])     # the world: this form has a CAPTCHA
        approvals.approve_package(self.store, self.settings, opp["id"], by="owner:dashboard", now=now)
        self.notes.append(f"approved {company}")
        return opp

    def edit_and_approve(self, day: int, hhmm: str, company: str) -> None:
        """Shorten the first email of the package (saved like the dashboard saves a draft), then approve."""
        self.require_demo(self.store)
        self.go(day, hhmm)
        opp = self.opportunity(company, stages=("awaiting_approval",))
        if opp is None:
            self._miss(f"edit {company}: no package waiting")
            return
        _, rows = self.package_rows(opp)
        email = next((o for o in rows if o.get("channel") == "email" and o.get("status") == "draft"), None)
        if email is not None:
            self.store.update("outreach", {"id": email["id"], "status": "draft"}, {"body": shorten(email["body"])})
            self.notes.append(f"edited the {company} email")
        self.approve(day, hhmm, company)

    def approve_on_telegram(self, day: int, hhmm: str, company: str) -> None:
        """Tap Approve on the agent's Telegram message (read by the next cycle's notify task)."""
        from ..notify.telegram import callback_data

        self.require_demo(self.store)
        self.go(day, hhmm)
        opp = self.opportunity(company, stages=("awaiting_approval",))
        rows = self.store.select("notifications", {"opportunity_id": opp["id"], "channel": "telegram",
                                                   "type": "approval_request", "status": "sent"},
                                 order="id", desc=True, limit=1) if opp else []
        if not rows:
            self._miss(f"telegram approve {company}: no request delivered")
            return
        n = rows[0]
        self.clients["telegram"].press_data(callback_data("approve", int(n["id"])),
                                            message_id=int(n.get("external_id") or 0) or None)
        self.notes.append(f"approved {company} on Telegram")

    def skip(self, day: int, hhmm: str, company: str, reason: str) -> None:
        from ..agent import approvals

        self.require_demo(self.store)
        now = self.go(day, hhmm)
        opp = self.opportunity(company, stages=("awaiting_approval",))
        if opp is None:
            self._miss(f"skip {company}: no package waiting")
            return
        approvals.skip_package(self.store, self.settings, opp["id"], by="owner:dashboard", reason=reason, now=now)
        self.notes.append(f"skipped {company}")

    def dismiss_alerts(self, day: int, hhmm: str, company: str) -> None:
        """"Got it" on the agent's open dashboard alerts about the company (as the dashboard answers them)."""
        self.require_demo(self.store)
        now = self.go(day, hhmm)
        opp = self.opportunity(company)
        rows = self.store.select("notifications", {"opportunity_id": opp["id"], "channel": "dashboard",
                                                   "type": "alert", "status": "sent"}) if opp else []
        for n in rows:
            self.store.update("notifications", {"id": n["id"]},
                              {"status": "answered", "response": None, "responded_at": now.isoformat()})
            events.log(self.store, "owner_answered", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
                       notification_id=n["id"], opportunity_id=opp["id"], response=None, channel="dashboard",
                       by="owner:dashboard")

    def owner_task(self, day: int, hhmm: str, company: str, task_type: str, payload: dict[str, Any],
                   *, stage: str = "blocked", what: str = "") -> None:
        """A task the owner queues from the dashboard (payload.by = "owner", priority 80, CONTRACTS §11)."""
        from ..agent import queue

        self.require_demo(self.store)
        now = self.go(day, hhmm)
        opp = self.opportunity(company, stages=(stage,))
        if opp is None:
            self._miss(f"{task_type} for {company}: not {stage}")
            return
        if task_type == "apply":
            app, _ = self.package_rows(opp)
            if app is None or app.get("status") != "needs_human":
                self._miss(f"apply for {company}: no application waiting for the owner")
                return
            payload = {**payload, "application_id": app["id"]}
        queue.enqueue(self.store, task_type, opportunity_id=opp["id"], payload={**payload, "by": "owner"},
                      priority=80, run_after=now)
        self.notes.append(what or f"{task_type} task for {company}")

    def dry_run(self, day: int, hhmm: str, company: str) -> None:
        """Approve, then fill the form once without submitting it (`apply.submit(..., dry_run=True)`)."""
        from .. import apply

        opp = self.approve(day, hhmm, company)
        if opp is None:
            return
        app, _ = self.package_rows(opp)
        if app is None:
            self._miss(f"dry run {company}: no application")
            return
        apply.submit(self.store, self.settings, application_id=int(app["id"]), browser=self.clients["browser"],
                     now=self.clock(), dry_run=True)
        self.notes.append(f"dry run of the {company} form")

    # -- the world: inbound mail
    def mail(self, day: int, hhmm: str, key: str, **fmt: str) -> None:
        """An email arrives in the owner's (fake) inbox; the agent's inbox task reads it on its next cycle."""
        when = self.go(day, hhmm)
        sender, subject, body = MAIL[key]
        self.clients["gmail"].deliver(from_addr=sender.format(**fmt), subject=subject.format(**fmt),
                                      body=body.format(**fmt), date=when)
        self.notes.append(f"mail: {key}")

    def pursue(self, day: int, hhmm: str, company: str) -> None:
        """Pursue a job from the matches list (what the dashboard's Pursue button writes)."""
        self.require_demo(self.store)
        now = self.go(day, hhmm)
        companies = self.store.select("companies", {"name": company}, limit=1)
        jobs = self.store.select("jobs", {"company_id": companies[0]["id"], "status": "shortlisted"}, order="id",
                                 limit=1) if companies else []
        if not jobs:
            self._miss(f"pursue {company}: no shortlisted job")
            return
        job = jobs[0]
        self.store.update("jobs", {"id": job["id"]}, {"status": "pursuing"})
        self.store.update("matches", {"job_id": job["id"]}, {"decided": "pursue", "decided_at": now.isoformat()})
        events.log(self.store, "pursued", company_id=job["company_id"], job_id=job["id"], by="owner:dashboard",
                   title=job["title"])
        self.notes.append(f"pursued {job['title']} @ {company}")

    def claude_code(self, day: int, hhmm: str) -> None:
        """The owner's Claude Code (MCP tools propose_playbook / propose_lesson) suggests a playbook version and the
        owner adds a lesson; only the Sunday sprint's eval gate can promote the playbook."""
        from ..brain import lessons, playbooks

        self.require_demo(self.store)
        now = self.go(day, hhmm)
        seed = playbooks.active(self.store, self.settings, "write_email")["content"]
        playbooks.propose(self.store, self.settings, "write_email", seed.rstrip() + "\n" + PLAYBOOK_TWEAK,
                          changelog="Name the proof-of-work artifact in the first two lines.", source="claude-code",
                          now=now)
        lessons.propose(self.store, self.settings, text=OWNER_LESSON, scope="global", source="owner", now=now)
        self.notes.append("Claude Code proposed write_email v1; the owner added a lesson")


PLAYBOOK_TWEAK = ("When the package has an artifact, name it in the first two lines (what it does for them, in one "
                  "sentence), before who I am.")
OWNER_LESSON = "Never apply to roles that require moving outside India."


# --------------------------------------------------------------------------------------------- inbound mail
MAIL: dict[str, tuple[str, str, str]] = {
    "ack_tidewater": (
        "Tidewater Freight AI <no-reply@greenhouse.io>", "Thank you for applying to Tidewater Freight AI",
        "Hi Asha,\n\nThank you for applying for the Forward Deployed Engineer role at Tidewater Freight AI. We have "
        "received your application and our team will review it.\n\nTidewater Freight AI Recruiting"),
    "interview_tidewater": (
        "Karan Mehta <karan@tidewater-freight.example>", "Interview for the Forward Deployed Engineer role",
        "Hi Asha,\n\nThanks for your note and for applying. We'd like to invite you to an interview with me and "
        "Nisha, our head of engineering: 45 minutes about a real load-planning case. Please pick a slot that "
        "works for you: https://cal.tidewater-freight.example/karan/45min\n\nBest,\nKaran"),
    "offer_tidewater": (
        "Karan Mehta <karan@tidewater-freight.example>", "Offer: Forward Deployed Engineer at Tidewater Freight AI",
        "Hi Asha,\n\nThank you for the conversations this week. We are pleased to offer you the Forward Deployed "
        "Engineer role at Tidewater Freight AI. The offer letter is attached for your review; we would love to "
        "hear back by Friday.\n\nWarm regards,\nKaran"),
    "rejection_orbitline": (
        "Orbitline Mobility <no-reply@smartrecruiters.com>",
        "Your application for Forward Deployed Engineer at Orbitline Mobility",
        "Dear Asha,\n\nThank you for your interest in Orbitline Mobility. After careful review, we will not be "
        "moving forward with your application for the Forward Deployed Engineer role at this time.\n\n"
        "The Orbitline Mobility hiring team"),
    "interview_quillstack": (
        "Sofia Reyes <sofia@quillstack.example>", "Interview: Applied AI Engineer, Evals",
        "Hi Asha,\n\nThe eval harness idea is great. We'd like to schedule an interview with our team next week: a "
        "60-minute pairing session on our open-source evals. Choose a time here: "
        "https://cal.quillstack.example/sofia/pairing\n\nSofia"),
    "job_alert": (
        "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "3 new jobs for \"forward deployed engineer\"",
        "Your job alert for forward deployed engineer in India\n\n"
        "Forward Deployed Engineer\nPinecrest Analytics\nBengaluru, Karnataka, India (Remote)\n"
        "View job: https://www.linkedin.com/jobs/view/4102000001/\n\n"
        "Applied AI Engineer, Routing Agents\nTidewater Freight AI\nIndia (Remote)\n"
        "View job: https://www.linkedin.com/jobs/view/4102000002/\n\n"
        "AI Deployment Engineer\nCobalt Freightworks\nPune, Maharashtra, India\n"
        "View job: https://www.linkedin.com/jobs/view/4102000003/\n\n"
        "Manage your job alerts: https://www.linkedin.com/comm/jobs/alerts/manage"),
    "verification_code": (
        "Ashby <no-reply@ashbyhq.com>", "Your verification code",
        "Use this verification code to finish signing in to your candidate account: 482913. It expires in 10 "
        "minutes. If you did not ask for it, ignore this email."),
    "recruiter_kiranaverse": (
        "Priya Nair <priya.nair@kiranaverse.example>", "A second team at Kiranaverse is hiring",
        "Hi Asha,\n\nI'm the technical recruiter for our seller platform team at Kiranaverse. As a recruiter I see "
        "many profiles, and yours fits a Founding AI Engineer opening on our catalog team in Hyderabad as well. "
        "Our recruiter team can share the details on a short call; reply with a time that suits you.\n\n"
        "Priya Nair\nTechnical Recruiter, Kiranaverse"),
}


# --------------------------------------------------------------------------------------------- the week
def play(week: Week, steps: dict[str, StepResult]) -> dict[str, StepResult]:
    """Run the simulated week, adding one step result per day to `steps` (the CLI prints one line each). A day that
    raises is recorded as an error step (and an `error` event) and ends the week; the days before it are kept."""
    plan: list[tuple[int, Callable[[Week], None]]] = [(0, _thursday), (1, _friday), (2, _saturday), (3, _sunday),
                                                       (4, _monday), (5, _tuesday), (6, _wednesday)]
    for day, fn in plan:
        before_cycles, before_notes, before_missed = len(week.cycles), len(week.notes), len(week.skipped)
        try:
            fn(week)
        except Exception as exc:  # noqa: BLE001 - one broken day must show up as an error step, not a traceback
            message = f"{type(exc).__name__}: {exc}"
            events.log(week.store, "error", stage=f"demo day {day + 1}", error=message[:500])
            steps[f"day {day + 1}"] = StepResult("error", f"error: {message[:200]}")
            return steps
        cycles = week.cycles[before_cycles:]
        ran = Counter()
        for c in cycles:
            ran.update(c["outcomes"])
        label = (week.first_day + timedelta(days=day)).strftime("%a %d %b")
        acts = week.notes[before_notes:]
        detail = (f"{label}: {len(cycles)} cycle(s), {sum(ran.values())} task(s)"
                  + (f" ({', '.join(f'{n} {k}' for k, n in sorted(ran.items()))})" if ran else "")
                  + (f"; {'; '.join(acts)}" if acts else ""))
        missed = week.skipped[before_missed:]
        if missed:
            detail += f"; not possible: {'; '.join(missed)}"
        steps[f"day {day + 1}"] = StepResult("ok" if all(c["ok"] for c in cycles) else "error", detail,
                                             {"cycles": cycles, "acts": acts, "missed": missed})
    return steps


def _thursday(w: Week) -> None:
    w.cycle(0, "08:30")
    w.cycle(0, "09:30")
    w.approve(0, "09:50", "Tidewater Freight AI")
    w.approve(0, "09:55", "Kiranaverse", captcha=True)
    w.cycle(0, "10:30")
    w.mail(0, "10:45", "ack_tidewater")
    w.cycle(0, "12:30")
    w.edit_and_approve(0, "13:30", "Ledgerloop")
    w.cycle(0, "15:00")
    w.cycle(0, "17:30")
    w.cycle(0, "20:00")
    w.cycle(0, "23:30")


def _friday(w: Week) -> None:
    w.cycle(1, "02:00")
    w.cycle(1, "08:30")
    w.owner_task(1, "09:30", "Kiranaverse", "apply", {"manual": True},
                 what="submitted the Kiranaverse form by hand (CAPTCHA) and told the agent")
    w.dismiss_alerts(1, "09:31", "Kiranaverse")
    w.approve(1, "10:00", "Monsoon Ops")
    w.skip(1, "10:05", "Ferrovia Systems", "on-site in Berlin; I want India or remote")
    w.cycle(1, "11:00")
    w.cycle(1, "14:00")
    w.approve_on_telegram(1, "15:00", "Orbitline Mobility")
    w.cycle(1, "17:00")
    w.cycle(1, "20:30")


def _saturday(w: Week) -> None:
    w.cycle(2, "10:00")
    w.dry_run(2, "11:00", "Quillstack")
    w.mail(2, "12:00", "interview_tidewater")
    w.claude_code(2, "15:00")
    w.cycle(2, "16:00")
    w.cycle(2, "22:30")


def _sunday(w: Week) -> None:
    w.cycle(3, "11:00")
    w.cycle(3, "18:30")
    w.cycle(3, "22:30")


def _monday(w: Week) -> None:
    w.cycle(4, "08:30")
    w.approve(4, "10:00", "Northwind Robotics", captcha=True)
    w.cycle(4, "11:00")
    w.mail(4, "13:00", "rejection_orbitline")
    w.cycle(4, "14:00")
    w.cycle(4, "17:00")
    w.cycle(4, "20:00")


def _tuesday(w: Week) -> None:
    w.cycle(5, "09:00")
    w.mail(5, "10:00", "offer_tidewater")
    w.cycle(5, "12:00")
    w.mail(5, "13:00", "job_alert")
    w.cycle(5, "15:00")
    w.mail(5, "16:00", "verification_code")
    w.cycle(5, "18:00")
    w.cycle(5, "21:30")


def _wednesday(w: Week) -> None:
    w.cycle(6, "08:00")
    w.cycle(6, "09:00")
    w.mail(6, "09:10", "interview_quillstack")
    w.cycle(6, "09:30")
    w.cycle(6, "10:00")
    w.mail(6, "10:15", "recruiter_kiranaverse")
    w.pursue(6, "10:20", "Pinecrest Analytics")          # from Tuesday's job-alert email, in the matches list
    w.cycle(6, "10:30", max_tasks=SNAPSHOT_TASKS["10:30"])  # notify, inbox, verify: Pinecrest stays "verified"
    w.owner_task(6, "10:50", "Kestrel Ledger", "qualify", {"answer": "yes", "notification_id": None},
                 what="answered yes to a gray-zone question (Kestrel Ledger)")
    w.pursue(6, "10:52", "Cobalt Freightworks")
    w.cycle(6, END_TIME, max_tasks=SNAPSHOT_TASKS[END_TIME])  # notify, the owner's qualify, inbox, research


__all__ = ["MAIL", "REPLIES", "Week", "demo_end", "play"]
