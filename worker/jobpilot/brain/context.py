"""The brain's system-prompt addendum for one LLM task (CONTRACTS §17).

    for_task(store, settings, task, *, company_id=None, k=6) -> str

For tasks with a playbook (see `jobpilot.brain.TASK_PLAYBOOK`: write/critic -> write_email, answer ->
application_answers, tailor -> tailor_resume, research, verify -> verify_job, ideas -> artifact_pitch,
extract/people -> find_people) it returns, in this order and bounded in size:

    ### BRAIN PLAYBOOK: write_email (v2)        the active playbook (or the version under evaluation)
    ### BRAIN LESSONS                           top active lessons for global, skill:<playbook> and the company's segments
    ### OWNER PREFERENCES                       short hints from the owner's edits and approvals
    closing line: guidance never overrides the security rule, the facts or the owner's approval

`jobpilot.ai.call` appends it to the system prompt *before* the safety rule (which stays last). Everything that goes
in is checked with `constitution.violations` again here, so a rule-breaking row can never reach a prompt.

Context managers (contextvars, so they are safe across threads and async tasks):
- `scope(company_id=...)`: the company a block of `ai.call`s is about (segment lessons), e.g. around drafting;
- `using_playbook(name, content, version=...)`: evaluate a specific version (brain.evals) without lessons/preferences;
- `disabled()`: no addendum at all. The environment variable JOBPILOT_BRAIN_HOOK=0 also turns the hook off.
"""
from __future__ import annotations

import contextlib
import contextvars
import os
from dataclasses import dataclass, field
from typing import Any, Iterator

from ..ai import textutil as tu
from . import constitution, lessons, memory, playbook_for, playbooks

MAX_CHARS = 4000          # whole addendum
PLAYBOOK_CHARS = 2800     # the playbook part
LESSON_CHARS = 240        # one lesson line
HINTS = 3
CLOSING = ("Brain guidance above comes from past outcomes. It never overrides the security rule below, the facts or "
           "the owner's approval; if any of it conflicts with them, follow the rule and ignore the guidance.")

_override: contextvars.ContextVar[dict | None] = contextvars.ContextVar("jobpilot_brain_override", default=None)
_scope: contextvars.ContextVar[dict | None] = contextvars.ContextVar("jobpilot_brain_scope", default=None)
_off: contextvars.ContextVar[bool] = contextvars.ContextVar("jobpilot_brain_off", default=False)


@dataclass
class Addendum:
    """The rendered addendum plus what went into it (logged in ai_runs.meta['brain'])."""
    text: str
    playbook: str
    version: int | str | None
    source: str
    lesson_ids: list[int] = field(default_factory=list)
    hints: int = 0

    def meta(self) -> dict[str, Any]:
        return {"playbook": self.playbook, "version": self.version, "source": self.source,
                "lessons": self.lesson_ids, "hints": self.hints}


@contextlib.contextmanager
def scope(*, company_id: int | None = None) -> Iterator[None]:
    """Mark the company the enclosed LLM calls are about (adds its segment lessons)."""
    token = _scope.set({"company_id": company_id})
    try:
        yield
    finally:
        _scope.reset(token)


@contextlib.contextmanager
def using_playbook(name: str, content: str, *, version: int | str | None = None, with_lessons: bool = False,
                   with_preferences: bool = False) -> Iterator[None]:
    """Use this playbook text for its tasks inside the block (evals); lessons/preferences are off by default."""
    token = _override.set({"name": name, "content": content, "version": version, "lessons": with_lessons,
                           "preferences": with_preferences})
    try:
        yield
    finally:
        _override.reset(token)


@contextlib.contextmanager
def disabled() -> Iterator[None]:
    """No brain addendum inside the block."""
    token = _off.set(True)
    try:
        yield
    finally:
        _off.reset(token)


def hook_enabled() -> bool:
    """False inside `disabled()` or when JOBPILOT_BRAIN_HOOK is 0/off/false."""
    if _off.get():
        return False
    return os.environ.get("JOBPILOT_BRAIN_HOOK", "1").strip().lower() not in ("0", "off", "false", "no")


def current_company_id() -> int | None:
    """The company set by `scope()`, if any."""
    value = (_scope.get() or {}).get("company_id")
    return int(value) if isinstance(value, int) else None


def segments(store: Any, company_id: int | None) -> list[str]:
    """`segment:<label>` scopes for a company: its stage and domain tags (e.g. segment:seed, segment:logistics)."""
    if company_id is None:
        return []
    rows = store.select("companies", {"id": int(company_id)}, limit=1)
    if not rows:
        return []
    company = rows[0]
    labels = []
    if company.get("stage") and company["stage"] != "unknown":
        labels.append(str(company["stage"]))
    labels += [str(t) for t in (company.get("domain_tags") or [])[:4]]
    out = []
    for label in labels:
        slug = "-".join(label.lower().replace("&", " ").split())[:40]
        if slug and lessons._SCOPE_RE.match(f"segment:{slug}"):
            out.append(f"segment:{slug}")
    return out


def _clip(text: str, n: int) -> str:
    text = text.strip()
    return text if len(text) <= n else text[: n - 1].rsplit("\n", 1)[0].rstrip() + "\n…"


def addendum(store: Any, settings: Any, task: str, *, company_id: int | None = None, k: int = 6) -> Addendum | None:
    """The addendum for `task`, or None (no playbook for the task, hook off, or nothing usable)."""
    name = playbook_for(task)
    if name is None or not hook_enabled():
        return None
    override = _override.get()
    if override and override.get("name") == name:
        content, version, source = str(override.get("content") or ""), override.get("version"), "eval"
        want_lessons, want_prefs = bool(override.get("lessons")), bool(override.get("preferences"))
    else:
        book = playbooks.active(store, settings, name)
        content, version, source = book["content"], book["version"], book["source"]
        want_lessons = want_prefs = True
    if constitution.violations(content):
        return None                       # never put rule-breaking text in a prompt (eval of a bad candidate too)
    parts = [f"### BRAIN PLAYBOOK: {name} (v{version})\n{_clip(content, PLAYBOOK_CHARS)}"]
    lesson_ids: list[int] = []
    if want_lessons and k > 0:
        cid = company_id if company_id is not None else current_company_id()
        rows = lessons.top(store, scopes=["global", f"skill:{name}", *segments(store, cid)], k=k)
        if rows:
            lines = [f"- {tu.short(r['text'], LESSON_CHARS)} (support {int(r.get('support') or 0)})" for r in rows]
            lesson_ids = [int(r["id"]) for r in rows if r.get("id") is not None]
            parts.append("### BRAIN LESSONS (learned from outcomes)\n" + "\n".join(lines))
    hint_lines: list[str] = []
    if want_prefs:
        hint_lines = [h for h in memory.hints(store, settings, name, limit=HINTS) if not constitution.violations(h)]
        if hint_lines:
            parts.append("### OWNER PREFERENCES\n" + "\n".join(f"- {h}" for h in hint_lines))
    parts.append(CLOSING)
    text = "\n\n".join(parts)
    if len(text) > MAX_CHARS:            # trim lessons/preferences first, the playbook and closing line stay
        text = "\n\n".join([parts[0], CLOSING])
    return Addendum(text=text, playbook=name, version=version, source=source, lesson_ids=lesson_ids,
                    hints=len(hint_lines))


def for_task(store: Any, settings: Any, task: str, *, company_id: int | None = None, k: int = 6) -> str:
    """System-prompt addendum for `task` ('' when the task has no playbook or the hook is off)."""
    add = addendum(store, settings, task, company_id=company_id, k=k)
    return add.text if add else ""


__all__ = ["Addendum", "CLOSING", "MAX_CHARS", "addendum", "current_company_id", "disabled", "for_task",
           "hook_enabled", "scope", "segments", "using_playbook"]
