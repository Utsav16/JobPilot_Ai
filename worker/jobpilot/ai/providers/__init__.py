"""Provider adapters behind `get_llm(settings, task)`.

Default models per task (override any of them with `llm.models: {task: model}` in config/settings.yaml; the key
"default" overrides the fallback for tasks not listed):

- anthropic: claude-sonnet-5-5 for write/critic/check/research/ideas; claude-haiku-5-5 for classify*/score.
- gemini: gemini-4-hydrogen for writing/reasoning; gemini-3.5-flash-lite for classify*/score
  (model IDs from aistudio.google.com/docs/models, checked 16 Dec 2026).
- fake: deterministic offline model.
"""
from __future__ import annotations

from typing import Any

from ..types import Provider

DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "anthropic": {"*": "claude-sonnet-5-5", "classify": "claude-haiku-5-5", "score": "claude-haiku-5-5",
                  "verify": "claude-haiku-5-5", "extract": "claude-haiku-5-5"},
    "gemini": {"*": "gemini-4-hydrogen", "classify": "gemini-3.5-flash-lite", "score": "gemini-3.5-flash-lite",
               "verify": "gemini-3.5-flash-lite", "extract": "gemini-3.5-flash-lite"},
    "fake": {"*": "fake-1"},
}


# Tasks whose prompts carry the owner's personal data (facts, resume, inbox, edits). `doctor` warns when one of
# these is routed to a provider whose free tier may use prompts for training (Gemini free tier).
PERSONAL_TASKS: frozenset[str] = frozenset({"write", "critic", "check", "answer", "tailor", "classify_reply",
                                            "classify_email", "reflect", "improve", "judge", "ideas", "research"})


def _family(task: str) -> str:
    return "classify" if task.startswith("classify") else task


def provider_for(settings: Any, task: str) -> str:
    """Provider name for a task: `llm.routes[task]`, then `llm.routes[family]`, then `llm.provider`.

    The fake provider always wins (offline runs and tests never reach a real provider through a route)."""
    default = settings.llm.provider
    if default == "fake":
        return "fake"
    routes = dict(getattr(settings.llm, "routes", None) or {})
    return routes.get(task) or routes.get(_family(task)) or default


def model_for(settings: Any, task: str) -> str:
    """Model name for a task: explicit override, provider default for the task family, provider fallback."""
    provider = provider_for(settings, task)
    overrides = dict(settings.llm.models or {})
    if task in overrides:
        return overrides[task]
    defaults = DEFAULT_MODELS.get(provider, DEFAULT_MODELS["fake"])
    if task in defaults:
        return defaults[task]
    family = _family(task)
    if family in defaults:
        return defaults[family]
    return overrides.get("default") or defaults["*"]


def get_llm(settings: Any, task: str) -> Provider:
    """Provider adapter configured for `task` (imports SDKs lazily so offline runs need none of them)."""
    provider = provider_for(settings, task)
    model = model_for(settings, task)
    if provider == "anthropic":
        from .claude import AnthropicProvider

        return AnthropicProvider(settings, model)
    if provider == "gemini":
        from .gemini import GeminiProvider

        return GeminiProvider(settings, model)
    from .fake import FakeProvider

    return FakeProvider(model)


__all__ = ["DEFAULT_MODELS", "PERSONAL_TASKS", "get_llm", "model_for", "provider_for"]
