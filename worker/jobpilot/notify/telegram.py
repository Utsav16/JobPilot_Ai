"""Telegram Bot API client for the owner's own notification chat (CONTRACTS §16), and a fake for tests/offline.

- Long polling only (`getUpdates`): no webhook, no open port.
- Plain text messages (no parse mode, so text from job posts cannot inject markup) with an inline keyboard:
  Approve / Skip / Stop agent. Button data is `jp1:<action>:<notification id>`.
- The bot token is part of every request URL, so errors never include URLs or response bodies: `TelegramError`
  carries the method, the HTTP status and Telegram's short description only.
"""
from __future__ import annotations

import itertools
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from ..agent.common import short

API = "https://api.telegram.org"
CALLBACK_PREFIX = "jp1"
ACTIONS: tuple[str, ...] = ("approve", "skip", "stop")
MAX_TEXT = 1500                      # Telegram allows 4096; approval summaries stay short
PERMANENT_STATUSES = frozenset({400, 401, 403, 404})


class TelegramError(RuntimeError):
    """A Bot API call failed. `permanent` = retrying will not help (bad chat id, bot blocked, bad token)."""

    def __init__(self, message: str, *, status: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.permanent = status in PERMANENT_STATUSES


class TelegramNotConfigured(TelegramError):
    """TELEGRAM_BOT_TOKEN is missing."""


class TokenLogFilter(logging.Filter):
    """Redacts the bot token from httpx/httpcore log records (it is part of every Bot API URL, and httpx logs each
    request URL at INFO level)."""

    _pattern = re.compile(r"(api\.telegram\.org/bot)[^/\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True
        if "api.telegram.org/bot" in message:
            record.msg = self._pattern.sub(r"\1[redacted]", message)
            record.args = None
        return True


def _install_log_filter() -> None:
    for name in ("httpx", "httpcore.http11", "httpcore.http2", "httpcore.connection"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, TokenLogFilter) for f in logger.filters):
            logger.addFilter(TokenLogFilter())


def callback_data(action: str, notification_id: int) -> str:
    """Button payload for an action on a notification (≤ 64 bytes, as Telegram requires)."""
    if action not in ACTIONS:
        raise ValueError(f"unknown button action {action!r}")
    return f"{CALLBACK_PREFIX}:{action}:{int(notification_id)}"


def parse_callback(data: str | None) -> tuple[str, int] | None:
    """(action, notification id) from button data, or None when it is not one of ours."""
    parts = (data or "").split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX or parts[1] not in ACTIONS or not parts[2].isdigit():
        return None
    return parts[1], int(parts[2])


def keyboard(notification_id: int, *, approve: bool = True, skip: bool = True) -> list[list[dict[str, str]]]:
    """Inline keyboard rows: [Approve, Skip] and [Stop agent]."""
    first_row = []
    if approve:
        first_row.append({"text": "Approve", "callback_data": callback_data("approve", notification_id)})
    if skip:
        first_row.append({"text": "Skip", "callback_data": callback_data("skip", notification_id)})
    rows = [first_row] if first_row else []
    rows.append([{"text": "Stop agent", "callback_data": callback_data("stop", notification_id)}])
    return rows


class TelegramClient:
    """Minimal Bot API client: sendMessage, getUpdates (long polling), answerCallbackQuery, editMessageReplyMarkup.

    `http` lets tests inject an `httpx.Client` with a MockTransport. The client never logs or returns the token.
    """

    def __init__(self, settings: Any, *, http: httpx.Client | None = None, timeout_s: float = 30.0) -> None:
        token = getattr(settings, "telegram_bot_token", None)
        if not token:
            raise TelegramNotConfigured("TELEGRAM_BOT_TOKEN is not set (see docs/LIVE_TESTING.md: phone approvals)")
        _install_log_filter()
        self._base = f"{API}/bot{token}/"
        self._timeout = float(timeout_s)
        self._own = http is None
        self._http = http or httpx.Client(timeout=httpx.Timeout(self._timeout + 15, connect=10.0),
                                          headers={"User-Agent": getattr(settings, "user_agent", "JobPilot")})

    def __repr__(self) -> str:  # never show the token
        return "TelegramClient(api.telegram.org)"

    def close(self) -> None:
        if self._own:
            self._http.close()

    def __enter__(self) -> TelegramClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(self, method: str, payload: dict[str, Any], *, read_timeout: float | None = None) -> Any:
        timeout = httpx.Timeout((read_timeout or self._timeout) + 15, connect=10.0)
        try:
            resp = self._http.post(self._base + method, json=payload, timeout=timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(f"telegram {method}: {type(exc).__name__} (network)") from None
        try:
            data = resp.json()
        except ValueError:
            raise TelegramError(f"telegram {method}: HTTP {resp.status_code}, not JSON", status=resp.status_code) \
                from None
        if not isinstance(data, dict) or not data.get("ok"):
            info = data if isinstance(data, dict) else {}
            retry = (info.get("parameters") or {}).get("retry_after")
            desc = short(info.get("description") or "no description", 160)
            raise TelegramError(f"telegram {method}: HTTP {resp.status_code}: {desc}", status=resp.status_code,
                                retry_after=float(retry) if isinstance(retry, (int, float)) else None)
        return data.get("result")

    def get_me(self) -> dict[str, Any]:
        """The bot's own user ({"id","username",...})."""
        return self._call("getMe", {}) or {}

    def send_message(self, chat_id: str | int, text: str, *, buttons: list[list[dict[str, str]]] | None = None
                     ) -> dict[str, Any]:
        """Send plain text (optionally with an inline keyboard); returns the message ({"message_id", ...})."""
        payload: dict[str, Any] = {"chat_id": chat_id, "text": short_text(text), "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        return self._call("sendMessage", payload) or {}

    def get_updates(self, *, offset: int | None = None, timeout: int = 0) -> list[dict[str, Any]]:
        """Updates after `offset` (long polling for up to `timeout` seconds). Calling with a higher offset confirms
        the earlier ones, so Telegram does not send them again."""
        payload: dict[str, Any] = {"timeout": max(int(timeout), 0), "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = int(offset)
        result = self._call("getUpdates", payload, read_timeout=float(max(int(timeout), 0)))
        return list(result or [])

    def answer_callback(self, callback_query_id: str, text: str | None = None) -> None:
        """Acknowledge a button press (shows a short toast on the phone)."""
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = short(text, 190)
        self._call("answerCallbackQuery", payload)

    def remove_buttons(self, chat_id: str | int, message_id: int) -> None:
        """Remove the inline keyboard of a message (after it was answered)."""
        self._call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": int(message_id),
                                              "reply_markup": {"inline_keyboard": []}})


def short_text(text: str) -> str:
    """Message text capped at MAX_TEXT characters (lines kept)."""
    text = text or ""
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1].rstrip() + "…"


class FakeTelegram:
    """In-memory stand-in with the TelegramClient interface (offline runs and tests).

    `press(label)` / `press_data(data)` simulate the owner tapping a button; `say(text)` simulates a message.
    Updates come from `chat_id` unless another chat id is given (to test that strangers are ignored).
    """

    def __init__(self, *, chat_id: str | int = "1001", clock: Callable[[], float] = time.time) -> None:
        self.chat_id = str(chat_id)
        self.clock = clock
        self.sent: list[dict[str, Any]] = []
        self.answered: list[dict[str, Any]] = []
        self.edited: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.fail_next: TelegramError | None = None
        self.polls: list[dict[str, Any]] = []
        self._update_ids = itertools.count(100)
        self._message_ids = itertools.count(1)
        self._callback_ids = itertools.count(1)

    def close(self) -> None:
        """Nothing to close (same interface as TelegramClient)."""

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc

    def get_me(self) -> dict[str, Any]:
        return {"id": 999, "is_bot": True, "username": "jobpilot_fake_bot"}

    def send_message(self, chat_id: str | int, text: str, *, buttons: list[list[dict[str, str]]] | None = None
                     ) -> dict[str, Any]:
        self._maybe_fail()
        msg = {"message_id": next(self._message_ids), "chat_id": str(chat_id), "text": short_text(text),
               "buttons": buttons or []}
        self.sent.append(msg)
        return {"message_id": msg["message_id"], "chat": {"id": chat_id}, "text": msg["text"]}

    def get_updates(self, *, offset: int | None = None, timeout: int = 0) -> list[dict[str, Any]]:
        self._maybe_fail()
        self.polls.append({"offset": offset, "timeout": timeout})
        if offset is not None:
            self.updates = [u for u in self.updates if u["update_id"] >= offset]
        return [dict(u) for u in self.updates]

    def answer_callback(self, callback_query_id: str, text: str | None = None) -> None:
        self.answered.append({"id": callback_query_id, "text": text})

    def remove_buttons(self, chat_id: str | int, message_id: int) -> None:
        self.edited.append({"chat_id": str(chat_id), "message_id": int(message_id)})

    # -- the owner's phone
    def press_data(self, data: str, *, chat_id: str | int | None = None, from_id: str | int | None = None,
                   message_id: int | None = None) -> dict[str, Any]:
        chat = str(chat_id if chat_id is not None else self.chat_id)
        update = {"update_id": next(self._update_ids), "callback_query": {
            "id": f"cb{next(self._callback_ids)}", "data": data,
            "from": {"id": int(from_id if from_id is not None else chat), "is_bot": False},
            "message": {"message_id": message_id or (self.sent[-1]["message_id"] if self.sent else 0),
                        "chat": {"id": int(chat), "type": "private"}, "date": int(self.clock())}}}
        self.updates.append(update)
        return update

    def press(self, label: str, *, message: int = -1, **kwargs: Any) -> dict[str, Any]:
        """Tap the button `label` ("Approve", "Skip", "Stop agent") on a sent message (default: the last one)."""
        msg = self.sent[message]
        for row in msg["buttons"]:
            for button in row:
                if button["text"] == label:
                    return self.press_data(button["callback_data"], message_id=msg["message_id"], **kwargs)
        raise LookupError(f"no button {label!r} on message {msg['message_id']}")

    def say(self, text: str, *, chat_id: str | int | None = None, age_s: float = 0.0) -> dict[str, Any]:
        chat = str(chat_id if chat_id is not None else self.chat_id)
        update = {"update_id": next(self._update_ids), "message": {
            "message_id": next(self._message_ids), "text": text, "date": int(self.clock() - age_s),
            "from": {"id": int(chat), "is_bot": False}, "chat": {"id": int(chat), "type": "private"}}}
        self.updates.append(update)
        return update


__all__ = ["ACTIONS", "API", "CALLBACK_PREFIX", "FakeTelegram", "TelegramClient", "TelegramError",
           "TelegramNotConfigured", "TokenLogFilter", "callback_data", "keyboard", "parse_callback", "short_text"]
