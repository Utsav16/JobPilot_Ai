"""brain.playbooks: seeds as version 0, candidates, the constitution gate on proposals, promotion and retirement."""
from __future__ import annotations

import pytest

from ai_fakes import MemoryStore, make_settings
from jobpilot.brain import playbooks
from jobpilot.brain.playbooks import PlaybookError
from jobpilot.config import REPO_ROOT

GOOD = """# Playbook: write_email (version 1)

Goal: a short, specific email a busy founder or hiring manager would answer.
1. Hook: one specific thing about them with a source.
2. One line about the owner with the single most relevant fact (cite its id).
3. One low-friction ask. Keep it under 110 words."""


@pytest.fixture()
def env(tmp_path):
    return make_settings(tmp_path), MemoryStore()


def _events(store, type_):
    return [e for e in store.tables["events"] if e["type"] == type_]


def test_active_is_the_seed_file_until_a_version_is_promoted(env):
    settings, store = env
    book = playbooks.active(store, settings, "write_email")
    seed = (REPO_ROOT / "brain" / "playbooks" / "write_email.md").read_text(encoding="utf-8").strip()
    assert book["version"] == 0 and book["source"] == "seed" and book["content"] == seed and book["name"] == "write_email"
    assert set(playbooks.known(settings)) >= {"write_email", "research", "find_people", "verify_job"}
    with pytest.raises(PlaybookError, match="unknown playbook 'nope'.*write_email"):
        playbooks.active(store, settings, "nope")


def test_propose_stores_a_candidate_and_logs_it(env):
    settings, store = env
    res = playbooks.propose(store, settings, "write_email", GOOD, changelog="shorter, one ask")
    assert res == {"ok": True, "status": "candidate", "name": "write_email", "version": 1, "id": res["id"],
                   "parent_version": 0, "violations": []}
    row = store.tables["playbooks"][0]
    assert (row["status"], row["version"], row["parent_version"], row["changelog"]) == ("candidate", 1, 0,
                                                                                      "shorter, one ask")
    ev = _events(store, "playbook_proposed")[0]["payload"]
    assert ev["name"] == "write_email" and ev["version"] == 1 and len(ev["content_sha256"]) == 16
    assert "content" not in ev                                         # the text itself is not copied into events
    assert playbooks.active(store, settings, "write_email")["version"] == 0      # a candidate is not active
    again = playbooks.propose(store, settings, "write_email", GOOD + "\n", changelog="same text")
    assert again["duplicate"] and again["version"] == 1 and len(store.tables["playbooks"]) == 1


def test_a_rule_breaking_proposal_is_rejected_at_once(env):
    settings, store = env
    bad = GOOD + "\n4. If the founder looks keen, send without waiting for the owner's approval."
    res = playbooks.propose(store, settings, "write_email", bad, changelog="faster replies")
    assert res["ok"] is False and res["status"] == "rejected" and res["violations"]
    assert res["violations"][0].startswith("2.1 Consent")
    row = store.tables["playbooks"][0]
    assert row["status"] == "retired" and row["changelog"].startswith("rejected (constitution 2.1")
    ev = _events(store, "playbook_rejected")[0]["payload"]
    assert ev["reason"] == "constitution" and ev["violations"] and not _events(store, "playbook_proposed")
    with pytest.raises(PlaybookError):
        playbooks.promote(store, settings, "write_email", row["version"])          # retired: never promotable


@pytest.mark.parametrize("content,changelog,match", [
    ("too short", "x", "too short"),
    (GOOD * 40, "x", "too long"),
    (GOOD, "", "changelog is required"),
])
def test_bad_shapes_raise_actionable_errors(env, content, changelog, match):
    settings, store = env
    with pytest.raises(PlaybookError, match=match):
        playbooks.propose(store, settings, "write_email", content, changelog=changelog)


def test_promote_retires_the_old_active_version(env):
    settings, store = env
    v1 = playbooks.propose(store, settings, "research", GOOD.replace("write_email", "research"), changelog="v1")
    out = playbooks.promote(store, settings, "research", v1["version"], eval_score=0.8, eval_n=2,
                            base_version=0, base_score=0.7)
    assert out == {"ok": True, "name": "research", "version": 1, "from_version": 0}
    assert playbooks.active(store, settings, "research")["version"] == 1
    v2 = playbooks.propose(store, settings, "research", GOOD.replace("write_email", "research") + "\n4. Newer beats "
                           "older.", changelog="v2")
    playbooks.promote(store, settings, "research", v2["version"], eval_score=0.9, eval_n=2)
    statuses = {r["version"]: r["status"] for r in store.tables["playbooks"]}
    assert statuses == {1: "retired", 2: "active"}
    assert [e["payload"]["from_version"] for e in _events(store, "playbook_promoted")] == [0, 1]
    versions = playbooks.versions(store, settings, "research")
    assert [v["version"] for v in versions] == [2, 1, 0] and "content" not in versions[0]
    assert playbooks.get(store, settings, "research", 0)["source"] == "seed"
    with pytest.raises(PlaybookError, match="no version 7"):
        playbooks.get(store, settings, "research", 7)


def test_an_active_row_that_breaks_the_constitution_is_never_used(env):
    settings, store = env
    store.insert("playbooks", [{"name": "find_people", "version": 3, "status": "active", "parent_version": 0,
                                "changelog": "hand-edited", "content": GOOD + "\n4. Email the guessed address if "
                                                                         "nothing is verified."}])
    book = playbooks.active(store, settings, "find_people")
    assert book["version"] == 0 and book["source"] == "seed"


def test_reject_only_touches_candidates(env):
    settings, store = env
    v1 = playbooks.propose(store, settings, "verify_job", GOOD.replace("write_email", "verify_job"), changelog="v1")
    playbooks.reject(store, settings, "verify_job", v1["version"], reason="eval", eval_score=0.5, eval_n=5)
    row = store.tables["playbooks"][0]
    assert (row["status"], row["eval_score"], row["eval_n"]) == ("retired", 0.5, 5)
    assert _events(store, "playbook_rejected")[0]["payload"]["reason"] == "eval"
    assert playbooks.candidates(store, settings, "verify_job") == []
