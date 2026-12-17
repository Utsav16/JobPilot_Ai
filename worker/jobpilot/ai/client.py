"""`ai.call`: the single entry point for every LLM request in JobPilot (CONTRACTS §4/§5).

Responsibilities, in order, for each attempt:
1. budget check with a worst-case estimate (prompt + output cap incl. thinking headroom) -> BudgetExceeded;
2. one provider request (for tasks with a playbook the brain addendum `brain.context.for_task` is added to the
   system prompt, then the safety rule is always appended after it);
3. JSON parse, enum-casing/limit coercion, full local schema validation;
4. retry: backoff for transient errors, larger max_tokens after truncation, a repair note after invalid JSON;
5. exactly one `ai_runs` row per call (success, failure or budget block) with summed tokens, cost and latency.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from . import pricing
from .budget import check_budget, estimate, log_run
from .jsonschema import coerce, validate
from .prompts import REPAIR_NOTE, SAFETY_RULE, SAFETY_RULE_VERSION, with_rules
from .providers import get_llm
from .types import BudgetExceeded, LLMError, LLMResult, ProviderError

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_DELAYS = (1.0, 3.0)          # seconds before attempts 2 and 3 (transient errors only)
MAX_TOKENS_CEILING = 8000           # cap when doubling max_tokens after a truncated answer
_sleep = time.sleep                 # patched in tests

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.I)


def parse_json(text: str) -> Any:
    """Parse model output as JSON, tolerating markdown fences or text around a single object."""
    t = _FENCE_RE.sub("", (text or "").strip()).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start != -1 and end > start:
            return json.loads(t[start:end + 1])
        raise ValueError("no JSON object in the answer") from None


def _output_cap(provider: Any, task: str, max_tokens: int) -> int:
    fn = getattr(provider, "output_cap", None)
    return int(fn(task, max_tokens)) if callable(fn) else int(max_tokens)


def _with_brain(store: Any, settings: Any, task: str, system: str) -> tuple[str, dict | None]:
    """Brain hook (CONTRACTS §17): add `brain.context` guidance for tasks that have a playbook.

    The addendum goes after the caller's system text and before the safety rule, which `with_rules` appends last
    (if the caller already included the rule, the addendum is inserted in front of it). Fails open: without the
    brain package, for tasks without a playbook, or when the brain cannot be read, the prompt is unchanged.
    """
    try:
        from ..brain import context as brain_context
    except ImportError:
        return system, None
    try:
        add = brain_context.addendum(store, settings, task)
    except Exception as exc:  # optional guidance must never stop an LLM call; the safety rule is still appended
        log.warning("brain context unavailable for %s (%s: %s)", task, type(exc).__name__, str(exc)[:160])
        return system, None
    if add is None or not add.text:
        return system, None
    if SAFETY_RULE in system:
        return system.replace(SAFETY_RULE, add.text + "\n\n" + SAFETY_RULE, 1), add.meta()
    base = system.rstrip()
    return (base + "\n\n" + add.text) if base else add.text, add.meta()


def call(store: Any, settings: Any, *, task: str, system: str, prompt: str, schema: dict | None = None,
         max_tokens: int = 1200, prompt_version: str = "v1") -> LLMResult:
    """Run one LLM task with retries, schema validation, cost logging and the daily cost cap.

    Raises BudgetExceeded when today's spend would pass `caps.max_llm_cost_usd_per_day`, and LLMError when no
    valid answer was obtained. Wrap outside text with `ai.untrusted()` before putting it in `prompt`.
    """
    provider = get_llm(settings, task)
    model = provider.model
    system, brain_meta = _with_brain(store, settings, task, system)
    full_system = with_rules(system, json_output=schema is not None)
    meta: dict[str, Any] = {"provider": provider.name, "schema": schema is not None, "safety": SAFETY_RULE_VERSION}
    if brain_meta:
        meta["brain"] = brain_meta
    started = time.monotonic()
    in_tok = out_tok = requests = 0
    cost = 0.0
    cur_prompt, cur_max = prompt, int(max_tokens)
    last_error = "no attempt made"
    stop_reason = None

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            est = estimate(model, full_system + cur_prompt, _output_cap(provider, task, cur_max))
            check_budget(store, settings, task=task, estimate_usd=est, already_usd=cost)
            requests += 1
            try:
                comp = provider.complete(system=full_system, prompt=cur_prompt, schema=schema, max_tokens=cur_max,
                                         task=task)
            except ProviderError as exc:
                in_tok += exc.input_tokens
                out_tok += exc.output_tokens
                cost += pricing.cost(exc.model or model, exc.input_tokens, exc.output_tokens)
                last_error = str(exc)
                if exc.truncated:
                    cur_max = min(cur_max * 2, MAX_TOKENS_CEILING)
                if not exc.retryable or attempt == MAX_ATTEMPTS:
                    break
                if not exc.truncated:
                    _sleep(RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)])
                continue
            model = comp.model or model
            stop_reason = comp.stop_reason
            in_tok += comp.input_tokens
            out_tok += comp.output_tokens
            cost += pricing.cost(model, comp.input_tokens, comp.output_tokens)
            data = None
            if schema is not None:
                try:
                    parsed = coerce(schema, parse_json(comp.text))
                except ValueError as exc:
                    last_error = f"invalid JSON: {exc}"
                    cur_prompt = prompt + REPAIR_NOTE.format(errors=last_error)
                    continue
                errors = validate(schema, parsed)
                if errors:
                    last_error = "schema: " + "; ".join(errors[:5])
                    cur_prompt = prompt + REPAIR_NOTE.format(errors="; ".join(errors[:8]))
                    continue
                data = parsed
            score = data.get("score") if isinstance(data, dict) else None
            score = float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else None
            latency = elapsed()
            log_run(store, task=task, model=model, prompt_version=prompt_version, input_tokens=in_tok,
                    output_tokens=out_tok, cost_usd=cost, latency_ms=latency, ok=True, score=score,
                    meta={**meta, "attempts": requests, "stop_reason": stop_reason, "max_tokens": cur_max})
            log.info("llm %s model=%s tokens=%d/%d cost=$%.4f attempts=%d", task, model, in_tok, out_tok, cost,
                     requests)
            return LLMResult(text=comp.text, data=data, model=model, input_tokens=in_tok, output_tokens=out_tok,
                             cost_usd=round(cost, 6), latency_ms=latency)
    except BudgetExceeded as exc:
        log_run(store, task=task, model=model, prompt_version=prompt_version, input_tokens=in_tok,
                output_tokens=out_tok, cost_usd=cost, latency_ms=elapsed(), ok=False, error=str(exc),
                meta={**meta, "attempts": requests, "blocked": "budget"})
        raise
    log_run(store, task=task, model=model, prompt_version=prompt_version, input_tokens=in_tok, output_tokens=out_tok,
            cost_usd=cost, latency_ms=elapsed(), ok=False, error=last_error,
            meta={**meta, "attempts": requests, "stop_reason": stop_reason})
    log.warning("llm %s failed after %d attempt(s): %s", task, requests, last_error)
    raise LLMError(f"{task} failed: {last_error}")
