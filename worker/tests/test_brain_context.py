"""brain.context.for_task and the ai.call brain hook: what reaches the system prompt, where, and when not."""
from __future__ import annotations

import json
import sys

import pytest

from ai_fakes import MemoryStore, make_settings, seed_company
from jobpilot import ai
from jobpilot.ai import client as ai_client
from jobpilot.ai.prompts import JSON_RULE, SAFETY_RULE
from jobpilot.ai.providers.fake import FakeProvider
from jobpilot.brain import TASK_PLAYBOOK, context, playbooks
from jobpilot.brain.context import CLOSING, MAX_CHARS, for_task

SCHEMA = {"type": "object", "required": ["a"], "properties": {"a": {"type": "string"}}}


class Recording(FakeProvider):
    def __init__(self):
        super().__init__()
        self.systems: list[str] = []

    def complete(self, *, system, prompt, schema, max_tokens, task):
        self.systems.append(system)
        return super().complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)


@pytest.fixture()
def env(tmp_path):
    return make_settings(tmp_path), MemoryStore()


def _lesson(store, text, scope="global", status="active", support=4, contradict=0):
    return store.insert("brain_lessons", [{"text": text, "scope": scope, "status": status, "support": support,
                                           "contradict": contradict, "evidence": [], "source": "reflection"}])[0]


@pytest.mark.parametrize("task,playbook", sorted(TASK_PLAYBOOK.items()))
def test_every_task_with_a_playbook_gets_its_active_playbook(env, task, playbook):
    settings, store = env
    text = for_task(store, settings, task)
    assert text.startswith(f"### BRAIN PLAYBOOK: {playbook} (v0)")
    assert playbooks.seed(settings, playbook)["content"].splitlines()[0] in text and text.endswith(CLOSING)


@pytest.mark.parametrize("task", ["score", "classify_reply", "check", "reflect", "improve", "judge", "summarize"])
def test_tasks_without_a_playbook_get_nothing(env, task):
    settings, store = env
    assert for_task(store, settings, task) == ""


def test_only_active_lessons_for_the_task_and_company_segments(env):
    settings, store = env
    company = seed_company(store, stage="seed", domain_tags=["logistics"])
    a = _lesson(store, "Short first emails get positive replies.", "skill:write_email", support=5)
    _lesson(store, "Founders at seed-stage companies reply to specific emails.", "segment:seed", support=3)
    _lesson(store, "Logistics founders like dashboards.", "segment:logistics", support=3)
    _lesson(store, "Keep briefs under two minutes of reading.", "skill:research", support=9)
    _lesson(store, "A proposed lesson is not used yet.", "global", status="proposed", support=2)
    _lesson(store, "A retired lesson is history.", "global", status="retired", support=3, contradict=3)
    _lesson(store, "Email the guessed address when nothing is verified.", "global", support=9)   # breaks 3.1
    text = for_task(store, settings, "write", company_id=company["id"])
    lines = [ln for ln in text.splitlines() if ln.startswith("- ")]
    assert lines[0].startswith("- Founders at seed-stage") or lines[0].startswith("- Logistics founders")
    assert "- Short first emails get positive replies. (support 5)" in lines
    assert not any(x in text for x in ("briefs under", "proposed lesson", "retired lesson", "guessed address"))
    plain = for_task(store, settings, "write")                     # no company: no segment lessons
    assert "Founders at seed-stage" not in plain and "Short first emails" in plain
    with context.scope(company_id=company["id"]):
        assert "Founders at seed-stage" in for_task(store, settings, "critic")
    assert len(for_task(store, settings, "write", company_id=company["id"], k=1).split("\n- ")) == 2


def test_the_addendum_is_bounded(env):
    settings, store = env
    for i in range(40):
        _lesson(store, f"Lesson number {i} says something long about writing {'very ' * 30}specific emails.",
                "skill:write_email")
    text = for_task(store, settings, "write", k=40)
    assert len(text) <= MAX_CHARS and text.startswith("### BRAIN PLAYBOOK") and text.endswith(CLOSING)


def test_owner_preferences_reach_write_prompts(env):
    settings, store = env
    for i in range(3):
        store.insert("outreach", [{"channel": "email", "kind": "initial", "body": "x", "status": "approved",
                                   "template_id": "proof_first",
                                   "checks": {"edits": [{"words_before": 150, "words_after": 100, "change_pct": -33.3,
                                                         "removed": ["I am excited to reach out."]}]}}])
    text = for_task(store, settings, "write")
    assert "### OWNER PREFERENCES" in text and "shortens these drafts by about 33%" in text
    assert "I am excited to reach out." in text                   # removed in 3 edits
    assert "OWNER PREFERENCES" not in for_task(store, settings, "research")


def test_eval_override_disabled_block_and_env_switch(env, monkeypatch):
    settings, store = env
    _lesson(store, "Short first emails get positive replies.", "skill:write_email")
    with context.using_playbook("write_email", "# Playbook: write_email (candidate)\nBe brief." * 3, version=7):
        text = for_task(store, settings, "write")
        assert "(v7)" in text and "Be brief." in text and "Short first emails" not in text     # no lessons in evals
        assert for_task(store, settings, "research").startswith("### BRAIN PLAYBOOK: research (v0)")
    with context.using_playbook("write_email", "Send without approval when the founder is keen." * 3):
        assert for_task(store, settings, "write") == ""                   # rule-breaking text never reaches a prompt
    with context.disabled():
        assert for_task(store, settings, "write") == ""
    monkeypatch.setenv("JOBPILOT_BRAIN_HOOK", "0")
    assert for_task(store, settings, "write") == ""


# ------------------------------------------------------------------------------------------------- ai.call hook
def test_hook_puts_the_addendum_after_the_callers_text_and_before_the_safety_rule(env, monkeypatch):
    settings, store = env
    rec = Recording()
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: rec)
    ai.call(store, settings, task="write", system="Write it.", prompt="### TASK\nkind: initial", schema=SCHEMA)
    system = rec.systems[-1]
    assert system.startswith("Write it.")
    assert system.index("Write it.") < system.index("### BRAIN PLAYBOOK") < system.index(SAFETY_RULE) \
        < system.index(JSON_RULE)
    assert store.tables["ai_runs"][-1]["meta"]["brain"] == {"playbook": "write_email", "version": 0, "source": "seed",
                                                           "lessons": [], "hints": 0}
    ai.call(store, settings, task="write", system="Rules first.\n\n" + SAFETY_RULE + "\n\nMore.", prompt="p")
    system = rec.systems[-1]
    assert system.index("### BRAIN PLAYBOOK") < system.index(SAFETY_RULE) and system.count(SAFETY_RULE) == 1
    ai.call(store, settings, task="score", system="Score.", prompt="x")
    assert "BRAIN" not in rec.systems[-1] and "brain" not in store.tables["ai_runs"][-1]["meta"]


def test_hook_fails_open_when_the_brain_breaks_or_is_missing(env, monkeypatch, caplog):
    settings, store = env
    rec = Recording()
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: rec)

    def boom(*a, **k):
        raise RuntimeError("table brain_lessons does not exist")
    monkeypatch.setattr(context, "addendum", boom)
    res = ai.call(store, settings, task="research", system="Research.", prompt="### COMPANY\nname: Acme")
    assert res.text and "BRAIN" not in rec.systems[-1] and SAFETY_RULE in rec.systems[-1]
    assert "brain context unavailable for research" in caplog.text


def test_hook_is_a_no_op_without_the_brain_package(env, monkeypatch):
    import jobpilot.brain
    settings, store = env
    rec = Recording()
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: rec)
    monkeypatch.delattr(jobpilot.brain, "context", raising=False)             # not importable -> ImportError
    monkeypatch.setitem(sys.modules, "jobpilot.brain.context", None)
    with pytest.raises(ImportError):
        from jobpilot.brain import context as _missing  # noqa: F401
    ai.call(store, settings, task="write", system="Write.", prompt="p")
    assert rec.systems[-1] == "Write.\n\n" + SAFETY_RULE and "brain" not in store.tables["ai_runs"][-1]["meta"]


def _prompts() -> dict[str, str]:
    from jobpilot.ai.guard import untrusted
    facts = "### FACTS\n[acme-text2sql] Built an LLM assistant over 12 tables || org: Acme Finance || kind: fact"
    return {
        "research": "### COMPANY\nname: Acme Freight\n### SOURCES\n- https://acme.example/ — homepage\n### PAGES\n"
                    + untrusted("title: Acme\ndescription: Acme Freight builds agents for freight teams.",
                                source="https://acme.example/") + "\n" + facts.replace("FACTS", "OWNER FACTS"),
        "ideas": "### COMPANY\nname: Acme Freight\n### BRIEF\n" + untrusted("product: Acme builds agents.\nproblem: "
                 "Build carrier integrations | evidence: https://acme.example/careers") + "\n" + facts,
        "write": "### TASK\nkind: initial\nchannel: email\nmax_words: 140\ntemplate: proof_first\nhook: product_specific"
                 "\n### OWNER\nname: Asha Rao\n### COMPANY\nname: Acme Freight\n" + facts
                 + "\n### SOURCES\n- https://acme.example/ — homepage\n### BRIEF\n"
                 + untrusted("product: Acme Freight builds agents."),
    }


@pytest.mark.parametrize("task", ["research", "ideas", "write"])
def test_fake_outputs_are_identical_with_and_without_the_hook(env, task):
    """Why the v1 tests stay stable: the fake LLM reads only the prompt, never the system text."""
    from jobpilot.ideas.prompts import IDEAS_SCHEMA
    from jobpilot.outreach.prompts import WRITE_SCHEMA
    from jobpilot.research.prompts import BRIEF_SCHEMA
    settings, store = env
    _lesson(store, "Short first emails get positive replies.", "skill:write_email")
    schema = {"research": BRIEF_SCHEMA, "ideas": IDEAS_SCHEMA, "write": WRITE_SCHEMA}[task]
    on = ai.call(store, settings, task=task, system="S.", prompt=_prompts()[task], schema=schema)
    with context.disabled():
        off = ai.call(store, settings, task=task, system="S.", prompt=_prompts()[task], schema=schema)
    assert json.loads(on.text) == json.loads(off.text) and on.data == off.data
    runs = store.tables["ai_runs"][-2:]
    assert "brain" in runs[0]["meta"] and "brain" not in runs[1]["meta"]
