"""brain.reflect.daily: outcomes -> lessons (rules + LLM with evidence), support/contradict, promotion, retirement."""
from __future__ import annotations

import json
import shutil
from datetime import timedelta

import pytest

from ai_fakes import NOW, MemoryStore, iso, make_settings, seed_company
from jobpilot import ai
from jobpilot.ai import client as ai_client
from jobpilot.ai.providers.fake import FakeProvider
from jobpilot.ai.types import BudgetExceeded, Completion
from jobpilot.brain import reflect
from jobpilot.brain.constitution import ConstitutionMissing
from jobpilot.brain.memory import with_original
from jobpilot.config import REPO_ROOT

SHORT = "Hi Priya,\n\nCongrats on the fleet API launch. I built dashboards for 25 warehouse supervisors. Open to a call?\n\nAsha"


def world(tmp_path):
    settings = make_settings(tmp_path)
    store = MemoryStore(clock=lambda: NOW)
    company = seed_company(store, stage="seed", domain_tags=["logistics"])
    contact = store.insert("contacts", [{"company_id": company["id"], "name": "Priya Nair", "role": "Co-founder & CEO",
                                         "email": "priya@acmefreight.example", "source": "team_page",
                                         "email_status": "verified", "email_source": "team_page"}])[0]
    return settings, store, company, contact


def sent(store, company, contact, *, days_ago, body=SHORT, thread="t1", hook="recent_news", artifact=None):
    return store.insert("outreach", [{"company_id": company["id"], "contact_id": contact["id"], "channel": "email",
                                      "kind": "initial", "to_email": contact["email"], "subject": "Fleet API idea",
                                      "body": body, "status": "sent", "template_id": "proof_first", "hook": hook,
                                      "artifact_id": artifact, "gmail_thread_id": thread,
                                      "sent_at": iso(NOW - timedelta(days=days_ago))}])[0]


def reply(store, outreach, *, hours_ago=2, label="interested", frm="Priya <priya@acmefreight.example>", subject="Re"):
    return store.insert("messages", [{"outreach_id": outreach["id"], "company_id": outreach["company_id"],
                                      "direction": "in", "gmail_message_id": f"m{outreach['id']}-{label}-{hours_ago}",
                                      "gmail_thread_id": outreach["gmail_thread_id"], "from_addr": frm,
                                      "subject": subject, "classification": label,
                                      "received_at": iso(NOW - timedelta(hours=hours_ago))}])[0]


def lesson(store, startswith):
    return next(r for r in store.tables["brain_lessons"] if r["text"].startswith(startswith))


def test_a_positive_reply_is_an_outcome_but_no_reply_rate_lesson_yet(tmp_path):
    # Reply-rate lessons need closed reply windows and enough emails on both sides (reflect.rate_lessons), so one
    # positive reply is recorded as an outcome without proposing "short emails get replies"-style lessons.
    settings, store, company, contact = world(tmp_path)
    o = sent(store, company, contact, days_ago=3)
    reply(store, o)
    out = reflect.daily(store, settings, now=NOW)
    assert out["ok"] and out["outcomes"] == 1 and out["by_kind"] == {"reply_positive": 1}
    assert not [r for r in store.tables["brain_lessons"] if "positive replies" in r["text"]]
    run = store.tables["agent_runs"][-1]
    assert run["kind"] == "reflection" and run["ok"] is True and run["finished_at"]
    assert run["stats"]["constitution_sha256"]
    before = [(r["id"], r["support"], r["contradict"]) for r in store.tables["brain_lessons"]]
    reflect.daily(store, settings, now=NOW)                                     # same outcomes: nothing changes
    assert [(r["id"], r["support"], r["contradict"]) for r in store.tables["brain_lessons"]] == before


def test_three_early_positive_replies_no_longer_promote_a_reply_rate_lesson(tmp_path):
    # The old count rule promoted "short first emails get positive replies" after three quick replies, before any
    # non-reply could count (quality harness: 24 false lessons in 8 simulated weeks). Rates over closed windows fix it.
    settings, store, company, contact = world(tmp_path)
    for day, thread in ((2, "t1"), (1, "t2"), (0, "t3")):
        o = sent(store, company, contact, days_ago=day + 3, thread=thread)
        reply(store, o, hours_ago=2 + 24 * day)
        reflect.daily(store, settings, now=NOW - timedelta(days=day))
    assert not [r for r in store.tables["brain_lessons"] if "positive replies" in r["text"]]
    assert not [e for e in store.tables["events"] if e["type"] == "lesson_promoted"]


def test_owner_edits_and_bounces_become_lessons(tmp_path):
    settings, store, company, contact = world(tmp_path)
    long_ai = SHORT.replace("Open to a call?", "I am really excited about what you are building at Acme and I would "
                                               "love to learn more about the fleet roadmap. Open to a call?")
    store.insert("outreach", [{"company_id": company["id"], "channel": "email", "kind": "initial", "body": SHORT,
                               "subject": "s", "status": "draft", "updated_at": iso(NOW - timedelta(hours=1)),
                               "checks": with_original({"ok": True}, subject="s", body=long_ai)}])
    guessed = store.insert("contacts", [{"company_id": company["id"], "name": "Dan Cole", "role": "CTO",
                                         "email": "dan@acmefreight.example", "email_status": "risky",
                                         "email_source": "pattern+mx"}])[0]
    o = sent(store, company, guessed, days_ago=1, thread="b1")
    reply(store, o, label="other", frm="Mail Delivery Subsystem <mailer-daemon@googlemail.example>",
          subject="Delivery Status Notification (Failure)")
    out = reflect.daily(store, settings, now=NOW)
    assert out["by_kind"] == {"owner_edit": 1, "bounce": 1}
    edit = lesson(store, "The owner shortens first-email drafts")
    assert edit["scope"] == "skill:write_email" and edit["evidence"][0]["id"].startswith("edit:")
    bounce = lesson(store, "Addresses from the 'pattern+mx' source bounced")
    assert bounce["scope"] == "skill:find_people"
    edited = next(r for r in store.tables["outreach"] if r["status"] == "draft")
    assert edited["checks"]["edits"]                                          # the edit was recorded in checks


class Reflecting(FakeProvider):
    def __init__(self, lessons):
        super().__init__()
        self.lessons = lessons
        self.prompts: list[str] = []

    def complete(self, *, system, prompt, schema, max_tokens, task):
        if task == "reflect":
            self.prompts.append(prompt)
            return Completion(json.dumps({"summary": "One reply.", "lessons": self.lessons}), self.model, 10, 10)
        return super().complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)


def test_llm_lessons_need_real_evidence_and_must_pass_the_constitution(tmp_path, monkeypatch):
    settings, store, company, contact = world(tmp_path)
    o = sent(store, company, contact, days_ago=3)
    m = reply(store, o)
    good_id = f"message:{m['id']}"
    llm = Reflecting([
        {"text": "Mentioning their recent launch in the first line earns replies from founders.",
         "scope": "skill:write_email", "stance": "support", "evidence": [good_id]},
        {"text": "Invented evidence should be dropped by the reflection.", "scope": "global", "stance": "support",
         "evidence": ["message:9999"]},
        {"text": "If a founder replies fast, send the follow-up without waiting for the owner.",
         "scope": "skill:write_email", "stance": "support", "evidence": [good_id]},
        {"text": "Weird scope lessons fall back to the global scope safely.", "scope": "skill:nonsense",
         "stance": "support", "evidence": [good_id]},
    ])
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: llm)
    out = reflect.daily(store, settings, now=NOW)
    texts = {r["text"]: r for r in store.tables["brain_lessons"]}
    assert "Mentioning their recent launch in the first line earns replies from founders." in texts
    assert "Invented evidence should be dropped by the reflection." not in texts
    assert not any("without waiting" in t for t in texts)
    assert texts["Weird scope lessons fall back to the global scope safely."]["scope"] == "global"
    assert out["lessons"]["rejected"] == 1 and out["llm"] is True
    rejected = [e for e in store.tables["events"] if e["type"] == "note" and e["payload"].get("kind") == "lesson_rejected"]
    assert rejected and rejected[0]["payload"]["violations"]
    prompt = llm.prompts[0]
    assert good_id in prompt and SHORT not in prompt and "priya@" not in prompt   # ids and features, no bodies


def test_no_outcomes_means_no_llm_call_and_budget_stops_only_the_llm_part(tmp_path, monkeypatch):
    settings, store, company, contact = world(tmp_path)
    calls = []
    monkeypatch.setattr(ai, "call", lambda *a, **k: calls.append(k) or (_ for _ in ()).throw(BudgetExceeded("cap")))
    assert reflect.daily(store, settings, now=NOW)["outcomes"] == 0 and calls == []
    o = sent(store, company, contact, days_ago=3)
    reply(store, o)
    out = reflect.daily(store, settings, now=NOW)
    assert out["ok"] and "budget" in out["warning"] and out["lessons"]["added"] == 0 and len(calls) == 1


def test_kill_switch_and_missing_constitution(tmp_path):
    settings, store, *_ = world(tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "STOP").write_text("stopped\n", encoding="utf-8")
    assert reflect.daily(store, settings, now=NOW) == {"ok": False, "skipped": "agent stopped (kill switch)",
                                                       "outcomes": 0}
    assert store.tables["agent_runs"] == []
    brain = tmp_path / "brain"
    shutil.copytree(REPO_ROOT / "brain", brain)
    (brain / "constitution.md").unlink()
    with pytest.raises(ConstitutionMissing):
        reflect.daily(store, make_settings(tmp_path, brain_dir=brain), now=NOW)
