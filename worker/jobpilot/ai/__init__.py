"""JobPilot LLM layer (CONTRACTS §5).

    from jobpilot import ai
    res = ai.call(store, settings, task="write", system="...", prompt=ai.untrusted(page_text), schema=SCHEMA)

- `call` logs one `ai_runs` row per call and raises `BudgetExceeded` past `caps.max_llm_cost_usd_per_day`.
- `untrusted(text)` wraps outside text; the standard safety rule is appended to every system prompt automatically.
- Providers: fake (offline, deterministic), gemini (REST via httpx), anthropic (official SDK) via `get_llm`.
"""
from __future__ import annotations

from .client import call, parse_json
from .guard import injection_signals, looks_like_injection, untrusted
from .jsonschema import validate
from .prompts import SAFETY_RULE, SAFETY_RULE_VERSION
from .providers import PERSONAL_TASKS, get_llm, model_for, provider_for
from .types import BudgetExceeded, Completion, LLMError, LLMResult, ProviderError

__all__ = ["BudgetExceeded", "Completion", "LLMError", "LLMResult", "ProviderError", "SAFETY_RULE",
           "SAFETY_RULE_VERSION", "PERSONAL_TASKS", "call", "get_llm", "injection_signals", "looks_like_injection", "model_for",
           "parse_json", "provider_for", "untrusted", "validate"]
