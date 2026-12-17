"""Weekly report v2 funnel (opportunities by stage, applications, replies, interviews) and daily's offline settings."""
from __future__ import annotations

from datetime import timedelta

from ai_fakes import NOW as AI_NOW
from ai_fakes import MemoryStore
from ai_fakes import make_settings as ai_settings
from test_runtime_helpers import NOW, iso, local_store, make_settings, seed_job, seed_opportunity

from jobpilot import daily, report


def test_agent_funnel_section(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    try:
        stages = ["discovered", "awaiting_approval", "applied", "applied", "interviewing", "blocked"]
        for i, stage in enumerate(stages):
            _, job = seed_job(store, title=f"Role {i}")
            when = NOW - timedelta(days=2) if i < 4 else NOW - timedelta(days=20)
            seed_opportunity(store, job, stage=stage, stage_updated_at=when)
        job = store.select("jobs")[0]
        store.insert("applications", [{"job_id": job["id"], "ats": "greenhouse", "form_url": job["url"],
                                       "status": "submitted", "submitted_at": iso(NOW - timedelta(days=1))}])
        store.insert("messages", [
            {"direction": "in", "gmail_message_id": "a", "classification": "interview_invite",
             "received_at": iso(NOW - timedelta(days=1))},
            {"direction": "in", "gmail_message_id": "b", "classification": "rejection",
             "received_at": iso(NOW - timedelta(days=30))},
            {"direction": "in", "gmail_message_id": "c", "classification": "newsletter",
             "received_at": iso(NOW - timedelta(days=1))}])
        md = report.weekly(store, settings, now=NOW)
    finally:
        store.close()
    assert "## Funnel" in md and "## Agent funnel" in md and md.index("## Funnel") < md.index("## Agent funnel")
    assert "| Stage | Now | Moved there in the last 7 days |" in md
    assert "| Applied | 2 | 2 |" in md and "| Interviewing | 1 | 0 |" in md and "| Needs you (blocked) | 1 | 0 |" in md
    assert "| Waiting for your approval | 1 | 1 |" in md and "| Offer |" not in md
    assert ("Applications: 1 submitted (1 in the last 7 days), 0 waiting for you, 0 failed, "
            "0 prepared or approved.") in md
    assert "Replies by kind (last 7 days/all time): interview invites 1/1, rejections 0/1." in md
    assert "Interviews: 1 opportunity interviewing now, 1 interview invite(s) received; offers: 0." in md


def test_agent_funnel_when_empty_and_v1_sections_unchanged(tmp_path):
    md = report.weekly(MemoryStore(), ai_settings(tmp_path), now=AI_NOW)
    assert "The agent has not opened any opportunities yet." in md
    for heading in ("# JobPilot weekly report", "## Funnel", "## Reply rate", "## LLM cost", "## Waiting for you",
                    "## Skill gaps"):
        assert heading in md
    assert "Nothing pending." in md


def test_offline_settings_force_every_fake_provider(tmp_path):
    from jobpilot.config import LLMConfig, PeopleConfig, SearchConfig

    s = make_settings(tmp_path, llm=LLMConfig(provider="anthropic"), search=SearchConfig(provider="brave"),
                      people=PeopleConfig(email_finder="hunter"))
    off = daily.offline_settings(s)
    assert (off.llm.provider, off.embed.provider, off.search.provider, off.people.email_finder) == \
        ("fake", "hash", "fake", "fake")
    assert s.search.provider == "brave"                         # a copy; the original is unchanged
