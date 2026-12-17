"""`ai_runs` logging and the daily LLM cost cap.

Why a cap at all: research and drafting run unattended (daily job / GitHub Actions). A bug or a retry storm must not
be able to spend more than `caps.max_llm_cost_usd_per_day`. The check happens *before* each request using a
worst-case estimate (prompt length + max output tokens), so the cap holds even when a single call is expensive.
"""
from __future__ import annotations

import logging
from typing import Any

from . import pricing
from .support import local_day_start, select_since
from .types import BudgetExceeded

log = logging.getLogger(__name__)


def spent_today(store: Any, settings: Any, now: Any = None) -> float:
    """Sum of `ai_runs.cost_usd` since the owner's local midnight."""
    since = local_day_start(settings, now)
    return round(sum(float(r.get("cost_usd") or 0.0) for r in select_since(store, "ai_runs", "created_at", since)), 6)


def estimate(model: str, prompt_chars_text: str, max_output_tokens: int) -> float:
    """Worst-case cost of a request: full prompt + every allowed output token."""
    return pricing.cost(model, pricing.estimate_tokens(prompt_chars_text), max_output_tokens)


def log_run(store: Any, *, task: str, model: str, prompt_version: str | None, input_tokens: int = 0,
            output_tokens: int = 0, cost_usd: float = 0.0, latency_ms: int = 0, ok: bool = True,
            error: str | None = None, score: float | None = None, meta: dict | None = None) -> dict | None:
    """Write one `ai_runs` row. Errors are truncated and never include prompts (they may contain emails)."""
    row = {"task": task, "model": model, "prompt_version": prompt_version, "input_tokens": int(input_tokens),
           "output_tokens": int(output_tokens), "cost_usd": round(float(cost_usd), 6), "latency_ms": int(latency_ms),
           "ok": bool(ok), "error": (error or None) and str(error)[:500], "score": score, "meta": meta or {}}
    rows = store.insert("ai_runs", [row])
    return rows[0] if rows else None


def check_budget(store: Any, settings: Any, *, task: str, estimate_usd: float, already_usd: float = 0.0) -> float:
    """Raise BudgetExceeded if this request could push today's spend over the cap; return today's spend.

    `already_usd` is spend from earlier attempts of the same call that is not logged yet. The caller logs the
    (single) `ai_runs` row for the call, including blocked calls, so the dashboard shows why work stopped.
    """
    cap = float(settings.caps.max_llm_cost_usd_per_day)
    spent = spent_today(store, settings) + already_usd
    if spent + estimate_usd > cap:
        msg = (f"daily LLM budget reached: spent ${spent:.4f} + next request up to ${estimate_usd:.4f} "
               f"> cap ${cap:.2f}")
        log.warning("%s (task=%s)", msg, task)
        raise BudgetExceeded(msg)
    return spent
