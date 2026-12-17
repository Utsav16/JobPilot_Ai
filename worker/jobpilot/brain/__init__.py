"""The brain (CONTRACTS §17): the agent's memory, and the loop that improves it from outcomes.

    from jobpilot.brain import constitution, context, evals, memory, playbooks, reflect, sprint

Memory kinds:
- episodic: events and outcomes (the `events`, `messages`, `outreach`, `applications` tables);
- semantic: lessons (`brain_lessons`, see `lessons`) with support/contradict counts from later outcomes;
- procedural: playbooks (`playbooks`; the seed files in `brain/playbooks/<name>.md` are version 0);
- preferences: learned from the owner's edits, approvals and skips (`memory`).

How it is used: `jobpilot.ai.call` appends `context.for_task(...)` (active playbook + top lessons + preferences) to
the system prompt of tasks that have a playbook, before the safety rule. `reflect.daily` turns the last day's
outcomes into lessons; `sprint.weekly` proposes better playbooks and promotes one only through the eval gate.

The brain may change only playbooks, lesson text, ranking weights and bandit priors (constitution §10). It never
approves, sends or submits anything, and never touches caps, switches, autonomy or the constitution. Every playbook
and lesson passes `constitution.violations` before it can be stored as usable.

Submodules are imported on demand (this file only holds shared names), so `jobpilot.ai` can import the brain lazily
without an import cycle.
"""
from __future__ import annotations

# Playbook names = seed files in brain/playbooks/ (version 0 of each).
PLAYBOOK_NAMES: tuple[str, ...] = ("write_email", "application_answers", "tailor_resume", "research", "verify_job",
                                   "artifact_pitch", "find_people")

# ai.call task -> playbook appended to its system prompt (CONTRACTS §17). Tasks not listed get no addendum.
TASK_PLAYBOOK: dict[str, str] = {
    "write": "write_email", "critic": "write_email",
    "answer": "application_answers",
    "tailor": "tailor_resume",
    "research": "research",
    "verify": "verify_job",
    "ideas": "artifact_pitch",
    "extract": "find_people", "people": "find_people",
}

# The task an eval case of each playbook runs through (brain.evals).
PLAYBOOK_TASK: dict[str, str] = {"write_email": "write", "application_answers": "answer", "tailor_resume": "tailor",
                                 "research": "research", "verify_job": "verify", "artifact_pitch": "ideas",
                                 "find_people": "people"}


def playbook_for(task: str | None) -> str | None:
    """Playbook name for an `ai.call` task, or None when the task has no playbook."""
    return TASK_PLAYBOOK.get(task or "")


__all__ = ["PLAYBOOK_NAMES", "PLAYBOOK_TASK", "TASK_PLAYBOOK", "playbook_for"]
