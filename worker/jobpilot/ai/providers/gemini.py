"""Gemini adapter: REST `models/{model}:generateContent` via httpx (no SDK dependency).

Shape checked on aistudio.google.com/docs (16 Dec 2026): `x-goog-api-key` header; `systemInstruction` + `contents`;
`generationConfig.responseMimeType = application/json` with `responseJsonSchema`; `thinkingConfig.thinkingLevel`
(MINIMAL/LOW/MEDIUM/HIGH; Gemini 4 models and 3.8 Flash do not accept MINIMAL); usage in `usageMetadata`
(`promptTokenCount`, `candidatesTokenCount`, `thoughtsTokenCount`). Thought tokens count toward `maxOutputTokens`
and are billed as output, so we add headroom and report them as output tokens. generateContent is "legacy but fully
supported" (the Interactions API is recommended for new work); it is used here because the contract asks for it.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from ..jsonschema import for_gemini
from ..types import Completion, ProviderError

log = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
# Per-task thinking depth (editable). Short classification work needs little; writing/research a bit more.
THINKING_LEVEL = {"classify_reply": "MINIMAL", "score": "MINIMAL", "check": "LOW", "critic": "LOW", "write": "LOW",
                  "ideas": "LOW", "research": "MEDIUM"}
HEADROOM = {"MINIMAL": 256, "LOW": 1024, "MEDIUM": 4096, "HIGH": 8192}
_NO_MINIMAL = ("gemini-4", "gemini-3.8")
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_BLOCKED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE", "OTHER",
            "IMAGE_SAFETY", "MALFORMED_RESPONSE"}

_shared: httpx.Client | None = None


def _client() -> httpx.Client:
    global _shared
    if _shared is None:
        _shared = httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0))
    return _shared


class GeminiProvider:
    """One generateContent request per `complete()`; `ai.call` handles retries, validation and logging."""
    name = "gemini"

    def __init__(self, settings: Any, model: str, *, http: httpx.Client | None = None):
        self.settings = settings
        self.model = model
        self.http = http

    def _thinking(self, task: str) -> str | None:
        if not self.model.startswith(("gemini-3", "gemini-4")):
            return None
        level = THINKING_LEVEL.get(task, "LOW")
        if level == "MINIMAL" and self.model.startswith(_NO_MINIMAL):
            level = "LOW"
        return level

    def output_cap(self, task: str, max_tokens: int) -> int:
        """Tokens the request may bill as output (answer + thinking headroom); used for the budget estimate."""
        return int(max_tokens) + HEADROOM.get(self._thinking(task) or "", 0)

    def request_body(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> dict:
        """The JSON body sent to generateContent (separate for tests)."""
        level = self._thinking(task)
        gen: dict[str, Any] = {"maxOutputTokens": int(max_tokens) + HEADROOM.get(level or "", 0),
                               "temperature": float(self.settings.llm.temperature)}
        if schema:
            gen["responseMimeType"] = "application/json"
            gen["responseJsonSchema"] = for_gemini(schema)
        if level:
            gen["thinkingConfig"] = {"thinkingLevel": level}
        return {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": gen}

    def complete(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> Completion:
        key = self.settings.gemini_api_key
        if not key:
            raise ProviderError("GEMINI_API_KEY is not set", retryable=False)
        body = self.request_body(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)
        url = f"{BASE_URL}/models/{self.model}:generateContent"
        try:
            resp = (self.http or _client()).post(url, json=body, headers={"x-goog-api-key": key},
                                                 timeout=self.settings.llm.timeout_s)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"gemini timeout: {type(exc).__name__}", retryable=True) from None
        except httpx.HTTPError as exc:
            raise ProviderError(f"gemini network error: {type(exc).__name__}", retryable=True) from None
        if resp.status_code != 200:
            try:
                message = resp.json().get("error", {}).get("message", "")
            except ValueError:
                message = resp.text
            raise ProviderError(f"gemini HTTP {resp.status_code}: {str(message)[:200]}",
                                retryable=resp.status_code in _RETRYABLE, status=resp.status_code)
        data = resp.json()
        usage = data.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or 0)
        out_tok = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
        model = data.get("modelVersion") or self.model
        block = (data.get("promptFeedback") or {}).get("blockReason")
        if block:
            raise ProviderError(f"gemini blocked the prompt: {block}", retryable=False)
        cands = data.get("candidates") or []
        if not cands:
            raise ProviderError("gemini returned no candidates", retryable=True)
        cand = cands[0]
        reason = cand.get("finishReason") or "STOP"
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        billed = {"input_tokens": in_tok, "output_tokens": out_tok, "model": model}
        if reason == "MAX_TOKENS":
            raise ProviderError("gemini output truncated at maxOutputTokens", retryable=True, truncated=True, **billed)
        if reason in _BLOCKED:
            raise ProviderError(f"gemini stopped: {reason}", retryable=False, **billed)
        return Completion(text=text, model=model, input_tokens=in_tok, output_tokens=out_tok, stop_reason=reason)
