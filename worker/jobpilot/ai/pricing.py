"""LLM and embedding prices in USD per 1M tokens: (input, output). Edit this table when prices change.

Sources checked 16 Dec 2026:
- Anthropic: Claude API skill model table (cached 2026-11-03) — platform.claude.com/docs/en/about-claude/pricing
- Google: aistudio.google.com/docs/pricing (Standard tier)

Thinking tokens are billed as output tokens by both providers; adapters report them inside `output_tokens`.
Unknown models are priced high on purpose so the daily cap still protects the owner.
"""
from __future__ import annotations

PRICES: dict[str, tuple[float, float]] = {
    # Anthropic
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),        # server-side fallback target for Sonnet 5.5
    "claude-haiku-5-5": (0.10, 0.50),        # prompts <= 100K tokens; see LONG_PROMPT
    # Google Gemini (generateContent)
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.8-flash": (1.50, 7.50),        # 0.75 / 3.75 until 31 Dec 2026; the 2027 price is used (conservative)
    "gemini-3.6-flash": (1.50, 7.50),        # same promotion as 3.8 Flash
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    # Embeddings (input only)
    "gemini-embedding-001": (0.15, 0.0),
    "gemini-embedding-2": (0.20, 0.0),
    # Offline
    "fake": (0.0, 0.0),
    "hash": (0.0, 0.0),
}

# Models whose price changes above a prompt-length threshold: model -> (threshold tokens, (input, output)).
LONG_PROMPT: dict[str, tuple[int, tuple[float, float]]] = {
    "claude-haiku-5-5": (100_000, (0.50, 2.50)),
}

UNKNOWN_MODEL_PRICE: tuple[float, float] = (5.00, 25.00)


def price_for(model: str, input_tokens: int = 0) -> tuple[float, float]:
    """(input, output) USD per 1M tokens; longest matching prefix wins ('gemini-4-hydrogen-001' -> hydrogen)."""
    name = (model or "").lower().removeprefix("models/")
    best = None
    for key in PRICES:
        if name.startswith(key):
            if best is None or len(key) > len(best):
                best = key
    if best is None:
        return UNKNOWN_MODEL_PRICE
    long = LONG_PROMPT.get(best)
    if long and input_tokens > long[0]:
        return long[1]
    return PRICES[best]


def cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Dollar cost of one request."""
    pin, pout = price_for(model, input_tokens)
    return round((input_tokens * pin + output_tokens * pout) / 1_000_000, 6)


def estimate_tokens(text: str | None) -> int:
    """Rough token estimate (about 4 characters per token for English) used for budgeting before a call."""
    return max(1, len(text or "") // 4)
