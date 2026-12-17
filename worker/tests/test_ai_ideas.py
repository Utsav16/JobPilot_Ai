"""Artifact ideas: 3 grounded ideas per pursued company, validation of fact ids/resources, caps, no duplicates."""
from __future__ import annotations

import json

import pytest

from ai_fakes import MemoryStore, make_settings, seed_brief, seed_company, seed_job
from jobpilot import ideas, rag
from jobpilot.ai import client as ai_client
from jobpilot.ai.providers.fake import FakeProvider
from jobpilot.ai.types import Completion
from jobpilot.ideas import format_notes, parse_notes
from jobpilot.rag.profile import load_profile


def _world(tmp_path, **caps):
    settings = make_settings(tmp_path, caps={"ideas_per_day": 5, **caps})
    store = MemoryStore()
    rag.ingest_profile(store, settings)
    company = seed_company(store)
    job = seed_job(store, company)
    brief = seed_brief(store, company, job)
    return settings, store, company, job, brief


def test_three_grounded_ideas_are_proposed(tmp_path):
    settings, store, company, job, brief = _world(tmp_path)
    ids = ideas.run(store, settings)
    arts = store.tables["artifacts"]
    assert len(ids) == 3 and [a["id"] for a in arts] == ids
    valid = {f.id for f in load_profile(settings).usable()}
    for a in arts:
        notes = parse_notes(a["notes"])
        assert a["status"] == "proposed" and a["company_id"] == company["id"] and a["job_id"] == job["id"]
        assert 0 < a["effort_hours"] <= 4 and a["title"] and a["idea"] and a["why"]
        assert notes["fact_ids"] and set(notes["fact_ids"]) <= valid
        assert set(notes["resources"]) <= set(brief["sources"])
    ev = [e for e in store.tables["events"] if e["type"] == "ideas_proposed"]
    assert ev and ev[0]["payload"]["artifact_ids"] == ids and ev[0]["payload"]["brief_id"] == brief["id"]


def test_no_duplicates_and_new_ideas_after_all_were_dropped(tmp_path):
    settings, store, *_ = _world(tmp_path)
    first = ideas.run(store, settings)
    assert ideas.run(store, settings) == []
    for aid in first:
        store.update("artifacts", {"id": aid}, {"status": "dropped"})
    roomy = settings.model_copy(update={"caps": settings.caps.model_copy(update={"ideas_per_day": 9})})
    assert len(ideas.run(store, roomy)) == 3


def test_daily_cap_counts_companies(tmp_path):
    settings, store, *_ = _world(tmp_path, ideas_per_day=1)
    other = seed_company(store, name="Beta Ledger", website="https://betaledger.example")
    seed_brief(store, other, seed_job(store, other))
    assert len(ideas.run(store, settings)) == 3
    assert ideas.run(store, settings) == []
    assert {a["company_id"] for a in store.tables["artifacts"]} == {store.tables["companies"][0]["id"]}


def test_companies_without_a_brief_are_skipped(tmp_path):
    settings = make_settings(tmp_path)
    store = MemoryStore()
    seed_job(store, seed_company(store))
    assert ideas.run(store, settings) == [] and store.tables["artifacts"] == []


def test_model_output_is_filtered_to_known_facts_and_flags_unknown_resources(tmp_path, monkeypatch):
    settings, store, company, job, brief = _world(tmp_path)
    data = {"ideas": [{"title": f"Idea {i}", "idea": "Do a thing.", "why": "Because.", "effort_hours": 2,
                       "resources": [brief["sources"][0], "https://random.example/data", "ftp://x"],
                       "fact_ids": ["made-up-fact", "acme-text2sql"]} for i in range(3)]}

    class Writer(FakeProvider):
        def complete(self, **kw):
            return Completion(json.dumps(data), "fake-1", 10, 10)
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: Writer())
    ideas.run(store, settings)
    notes = parse_notes(store.tables["artifacts"][0]["notes"])
    assert notes["fact_ids"] == ["acme-text2sql"] and notes["resources"] == [brief["sources"][0]]
    assert "random.example" in store.tables["artifacts"][0]["notes"]                  # listed as unverified


def test_effort_over_four_hours_is_rejected_by_the_schema(tmp_path, monkeypatch):
    settings, store, *_ = _world(tmp_path)
    big = {"ideas": [{"title": "Big", "idea": "x", "why": "y", "effort_hours": 12, "resources": [], "fact_ids": []}] * 3}

    class Writer(FakeProvider):
        def complete(self, **kw):
            return Completion(json.dumps(big), "fake-1", 10, 10)
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: Writer())
    monkeypatch.setattr(ai_client, "_sleep", lambda s: None)
    assert ideas.run(store, settings) == []
    assert any(e["type"] == "error" and e["payload"]["stage"] == "ideas" for e in store.tables["events"])


@pytest.mark.parametrize("facts,resources", [(["a", "b"], ["https://x.example"]), ([], [])])
def test_notes_round_trip(facts, resources):
    assert parse_notes(format_notes(facts, resources, ["https://u.example"])) == {"fact_ids": facts,
                                                                                  "resources": resources}
