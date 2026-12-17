"""Types shared by the LLM layer (CONTRACTS §5)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class LLMResult:
    """What `ai.call` returns. `data` is the parsed, schema-validated JSON when a schema was given."""
    text: str
    data: dict | None
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


class BudgetExceeded(RuntimeError):
    """Today's LLM spend would exceed `caps.max_llm_cost_usd_per_day`.

    Deliberately *not* a subclass of LLMError: pipeline loops catch LLMError to skip one company and continue,
    but a budget stop must end the whole run.
    """


class LLMError(RuntimeError):
    """The provider failed (after retries) or never returned valid output for the schema."""


class ProviderError(Exception):
    """Raised by provider adapters; `retryable` tells `ai.call` whether another attempt can help.

    Truncated or refused responses are still billed, so adapters attach the usage they saw; `ai.call` adds it to
    the run's cost and to the budget.
    """

    def __init__(self, message: str, *, retryable: bool, status: int | None = None, truncated: bool = False,
                 input_tokens: int = 0, output_tokens: int = 0, model: str | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.truncated = truncated
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.model = model


@dataclass
class Completion:
    """Raw provider output before JSON parsing/validation."""
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    stop_reason: str | None = None


class Provider(Protocol):
    """A provider adapter: one request in, one completion out. Retries/validation/logging live in `ai.call`."""
    name: str
    model: str

    def complete(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> Completion:
        """Run one request; raise ProviderError on failure."""
