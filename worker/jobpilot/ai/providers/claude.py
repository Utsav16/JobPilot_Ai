"""Anthropic adapter using the official `anthropic` SDK (named claude.py so it never shadows the SDK package).

Request shape (per the Claude API skill, Dec 2026; SDK 2.x sends API version 2026-10-21):
- `messages.create(model, max_tokens, system, messages=[user], output_config={"effort", "format": json_schema})`.
- No `temperature`/`top_p`/`top_k`: Sonnet 5.5 and Haiku 5.5 reject non-default sampling, and API version
  2026-10-21 rejects the fields on every model.
- Thinking is adaptive by default on these models; we set `effort` explicitly (low for classification/extraction/
  writing, medium for research) and add `max_tokens` headroom because thinking tokens count toward the cap.
- Server-side refusal fallback (`fallbacks="default"`, beta `server-side-fallback-2026-07-01`) is on for Sonnet 5.5
  and Opus 5.5. Haiku 5.5 has no server-side fallback, so it is never sent there.
- `stop_reason == "refusal"` is checked before reading content; `max_tokens` means truncated JSON.
- The SDK already retries connection errors, 429 and 5xx (`max_retries=2`), so API errors are not retried again by
  `ai.call` (no compounding retry storms); only truncation and invalid JSON are retried there.
"""
from __future__ import annotations

import logging
from typing import Any

from ..jsonschema import for_anthropic
from ..types import Completion, ProviderError

log = logging.getLogger(__name__)

EFFORT = {"research": "medium"}           # every other task uses DEFAULT_EFFORT (editable)
DEFAULT_EFFORT = "low"
HEADROOM = {"low": 1024, "medium": 4096, "high": 8192}
FALLBACK_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5")
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    """One Messages API request per `complete()`; `ai.call` handles validation, budget and logging."""
    name = "anthropic"

    def __init__(self, settings: Any, model: str, *, client: Any = None):
        self.settings = settings
        self.model = model
        self._client = client

    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:  # optional dependency
                raise ProviderError("the 'anthropic' package is not installed (pip install anthropic)",
                                    retryable=False) from exc
            kwargs: dict[str, Any] = {"timeout": float(self.settings.llm.timeout_s), "max_retries": 2}
            if self.settings.anthropic_api_key:
                kwargs["api_key"] = self.settings.anthropic_api_key
            self._client = anthropic.Anthropic(**kwargs)
        return self._client

    def output_cap(self, task: str, max_tokens: int) -> int:
        """Tokens the request may bill as output (answer + thinking headroom); used for the budget estimate."""
        return int(max_tokens) + HEADROOM[EFFORT.get(task, DEFAULT_EFFORT)]

    def request_kwargs(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> dict:
        """Keyword arguments for messages.create (separate so tests can assert the exact request)."""
        effort = EFFORT.get(task, DEFAULT_EFFORT)
        output_config: dict[str, Any] = {"effort": effort}
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": for_anthropic(schema)}
        kwargs: dict[str, Any] = {"model": self.model, "max_tokens": int(max_tokens) + HEADROOM[effort],
                                  "system": system, "messages": [{"role": "user", "content": prompt}],
                                  "output_config": output_config}
        if self.model in FALLBACK_MODELS:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    def complete(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> Completion:
        client = self.client()
        kwargs = self.request_kwargs(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)
        try:
            import anthropic
        except ImportError:  # only possible with an injected test client
            anthropic = None  # type: ignore[assignment]
        try:
            if "fallbacks" in kwargs:
                msg = client.beta.messages.create(**kwargs)
            else:
                msg = client.messages.create(**kwargs)
        except Exception as exc:
            raise _translate(exc, anthropic) from None
        usage = getattr(msg, "usage", None)
        in_tok = sum(int(getattr(usage, f, 0) or 0) for f in
                     ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        out_tok = int(getattr(usage, "output_tokens", 0) or 0)
        model = getattr(msg, "model", None) or self.model
        billed = {"input_tokens": in_tok, "output_tokens": out_tok, "model": model}
        stop = getattr(msg, "stop_reason", None)
        if stop == "refusal":
            details = getattr(msg, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise ProviderError(f"claude declined the request (category: {category or 'unspecified'})",
                                retryable=False, **billed)
        text = "".join(getattr(b, "text", "") for b in (getattr(msg, "content", None) or [])
                       if getattr(b, "type", None) == "text")
        if stop == "max_tokens":
            raise ProviderError("claude output truncated at max_tokens", retryable=True, truncated=True, **billed)
        return Completion(text=text, model=model, input_tokens=in_tok, output_tokens=out_tok, stop_reason=stop)


def _translate(exc: Exception, anthropic: Any) -> ProviderError:
    """Map SDK exceptions (most specific first) to ProviderError; never include request content."""
    if anthropic is None:
        return ProviderError(f"claude error: {type(exc).__name__}", retryable=False)
    status = getattr(exc, "status_code", None)
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderError("claude authentication failed (check ANTHROPIC_API_KEY or `ant auth login`)",
                             retryable=False, status=status)
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ProviderError("claude permission denied for this model or workspace", retryable=False, status=status)
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderError("claude model not found or not available to this organization", retryable=False,
                             status=status)
    if isinstance(exc, anthropic.BadRequestError):
        return ProviderError(f"claude rejected the request: {str(getattr(exc, 'message', exc))[:200]}",
                             retryable=False, status=status)
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError("claude rate limit (after SDK retries)", retryable=False, status=status)
    if isinstance(exc, anthropic.APIStatusError):
        return ProviderError(f"claude API error {status} (after SDK retries)", retryable=False, status=status)
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError(f"claude connection error: {type(exc).__name__} (after SDK retries)", retryable=False)
    return ProviderError(f"claude error: {type(exc).__name__}", retryable=False)
