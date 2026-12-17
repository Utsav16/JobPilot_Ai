"""Notifications to the owner (CONTRACTS §16): dashboard rows and the owner's own Telegram chat.

    request_approval(store, settings, opportunity_id, *, now=None) -> list[dict]   # dashboard + telegram rows
    alert(store, settings, text, *, opportunity_id=None, now=None) -> list[dict]
    poll(store, settings, *, telegram=None, now=None) -> dict                      # deliver pending, read answers

- A dashboard notification is a `notifications` row (channel `dashboard`, status `sent`: the dashboard reads the
  table). A Telegram notification is created `pending`; `poll` delivers it (status `sent`, `external_id` = message
  id) and reads the owner's answers with long polling (no webhook, no open port).
- Only updates from `settings.telegram_chat_id` count (both the chat and the sender must be that id, i.e. the
  owner's private chat with the bot). Everything else is ignored, never answered, and logged as a `note` event.
- Buttons: Approve → `approvals.approve_package(by="owner:telegram")`; Skip → `approvals.skip_package(...)`;
  Stop agent → `live.stop`. Text commands from the owner: /stop, /status. A button only works while its
  notification is open, so a replayed update changes nothing; text commands older than 10 minutes are ignored.
- Messages carry short summaries only (company, role, trust, what will happen): no email bodies, addresses or
  secrets. Under autonomy approve_each the Approve button is left out (approve each item in the dashboard).
- The update offset is kept in `data/telegram_offset.json`, so answers are read once.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import events, live
from ..agent import package as pkg
from ..agent import policy
from ..agent.common import as_now, clean_error, get_row, iso, log_event, parse_ts, short
from .telegram import FakeTelegram, TelegramClient, TelegramError, keyboard, parse_callback

log = logging.getLogger("jobpilot.notify")

COMMAND_MAX_AGE = timedelta(minutes=10)
ALERT_REPEAT_WINDOW = timedelta(hours=6)
DELIVER_BATCH = 20


def telegram_configured(settings: Any) -> bool:
    """notify.telegram is on and both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set."""
    return bool(settings.notify.telegram and settings.telegram_bot_token and settings.telegram_chat_id)


def _rows(store: Any, settings: Any, *, type: str, payload: dict[str, Any], opportunity_id: int | None,
          telegram: bool = True) -> list[dict[str, Any]]:
    base: dict[str, Any] = {"type": type, "payload": payload}
    if opportunity_id is not None:
        base["opportunity_id"] = int(opportunity_id)
    rows = [{**base, "channel": "dashboard", "status": "sent"}]
    if telegram and telegram_configured(settings):
        rows.append({**base, "channel": "telegram", "status": "pending"})
    return store.insert("notifications", rows)


def request_approval(store: Any, settings: Any, opportunity_id: int, *, now: datetime | str | None = None
                     ) -> list[dict[str, Any]]:
    """Ask the owner to approve an opportunity's package (dashboard row + Telegram when configured).

    Earlier open requests for the same opportunity expire (the package may have been rebuilt)."""
    now = as_now(now)
    opp = get_row(store, "opportunities", opportunity_id)
    if opp is None:
        raise LookupError(f"opportunity {opportunity_id} not found")
    approve_each = policy.effective_autonomy(store, settings, opp) == "approve_each"
    info = pkg.describe(store, opp, approve_each=approve_each)
    for n in store.select("notifications", {"opportunity_id": opp["id"], "type": "approval_request",
                                            "status": ("in", ["pending", "sent"])}):
        store.update("notifications", {"id": n["id"]}, {"status": "expired"})
    payload = {**info, "approve_button": not approve_each, "requested_at": iso(now)}
    rows = _rows(store, settings, type="approval_request", payload=payload, opportunity_id=opp["id"])
    log_event(store, "approval_requested", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
              opportunity_id=opp["id"], channels=[r["channel"] for r in rows],
              notification_ids=[r["id"] for r in rows])
    return rows


def alert(store: Any, settings: Any, text: str, *, opportunity_id: int | None = None,
          now: datetime | str | None = None) -> list[dict[str, Any]]:
    """Tell the owner something short (dashboard + Telegram). The same text for the same opportunity is not
    repeated within 6 hours; returns the new rows ([] when it was a repeat)."""
    now = as_now(now)
    body = short(events.redact(text or ""), 500)
    since = now - ALERT_REPEAT_WINDOW
    where: dict[str, Any] = {"type": "alert", "channel": "dashboard",
                             "opportunity_id": ("is", None) if opportunity_id is None else int(opportunity_id)}
    for n in store.select("notifications", where):
        created = parse_ts((n.get("payload") or {}).get("at")) or parse_ts(n.get("created_at"))
        if (n.get("payload") or {}).get("text") == body and created is not None and created >= since:
            return []
    return _rows(store, settings, type="alert", payload={"title": short(body, 80), "text": body, "at": iso(now)},
                 opportunity_id=opportunity_id)


def digest(store: Any, settings: Any, title: str, text: str, *, path: str | None = None,
           now: datetime | str | None = None) -> list[dict[str, Any]]:
    """A periodic summary (e.g. the weekly report): dashboard + Telegram."""
    now = as_now(now)
    payload = {"title": short(title, 80), "text": short(events.redact(text), 900), "at": iso(now)}
    if path:
        payload["path"] = str(path)
    return _rows(store, settings, type="digest", payload=payload, opportunity_id=None)


# --------------------------------------------------------------------------------------------- polling
def offset_path(settings: Any) -> Path:
    return Path(settings.data_dir) / "telegram_offset.json"


def load_offset(settings: Any) -> int | None:
    path = offset_path(settings)
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("offset")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("ignoring unreadable %s: %s", path, exc)
        return None
    return int(value) if isinstance(value, int) else None


def save_offset(settings: Any, offset: int) -> None:
    path = offset_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offset": int(offset)}), encoding="utf-8")
    tmp.replace(path)


def _deliver(store: Any, settings: Any, client: Any, summary: dict[str, Any]) -> None:
    chat = settings.telegram_chat_id
    pending = store.select("notifications", {"channel": "telegram", "status": "pending"}, order="id",
                           limit=DELIVER_BATCH)
    if pending and not chat:
        summary["errors"].append("TELEGRAM_CHAT_ID is not set; Telegram notifications wait")
        return
    for n in pending:
        payload = n.get("payload") or {}
        text = payload.get("text") or payload.get("title") or "JobPilot"
        if n.get("type") == "approval_request":
            buttons = keyboard(n["id"], approve=bool(payload.get("approve_button", True)))
        elif n.get("type") == "alert":
            buttons = keyboard(n["id"], approve=False, skip=False)
        else:
            buttons = None
        try:
            msg = client.send_message(chat, f"JobPilot: {text}", buttons=buttons)
        except TelegramError as exc:
            if exc.permanent:
                store.update("notifications", {"id": n["id"]},
                             {"status": "failed", "payload": {**payload, "error": clean_error(exc, 200)}})
                summary["failed"] += 1
                continue
            summary["errors"].append(clean_error(exc, 200))
            return                                   # network trouble: try again on the next poll
        store.update("notifications", {"id": n["id"]},
                     {"status": "sent", "external_id": str(msg.get("message_id") or "")})
        summary["delivered"] += 1
        log_event(store, "notified", notification_id=n["id"], channel="telegram", kind=n.get("type"),
                  opportunity_id=n.get("opportunity_id"))


def _is_owner(settings: Any, chat: dict[str, Any] | None, sender: dict[str, Any] | None) -> bool:
    owner = str(settings.telegram_chat_id or "").strip()
    if not owner:
        return False
    return str((chat or {}).get("id")) == owner and str((sender or {}).get("id")) == owner


def _status_text(store: Any, settings: Any) -> str:
    enabled = live.agent_enabled(store, settings)
    waiting = store.count("opportunities", {"stage": "awaiting_approval", "approved_at": ("is", None)})
    blocked = store.count("opportunities", {"stage": "blocked"})
    queued = store.count("tasks", {"status": "queued"})
    return (f"JobPilot: agent {'on' if enabled else 'STOPPED'} · autonomy {live.autonomy(store, settings)} · "
            f"{waiting} package(s) waiting for you · {blocked} need you · {queued} task(s) queued")


def _stop(store: Any, settings: Any, now: datetime) -> None:
    live.stop(store, settings, reason=f"stopped from Telegram at {iso(now)}")
    log_event(store, "kill_switch", by="owner:telegram", state="stopped")


def _answer(client: Any, query_id: str, text: str) -> None:
    try:
        client.answer_callback(query_id, text)
    except TelegramError as exc:            # an old button press cannot be acknowledged; the action still counts
        log.info("answerCallbackQuery failed: %s", exc)


def _handle_callback(store: Any, settings: Any, client: Any, cq: dict[str, Any], now: datetime,
                     summary: dict[str, Any]) -> None:
    from ..agent import approvals

    message = cq.get("message") or {}
    parsed = parse_callback(cq.get("data"))
    if parsed is None:
        _answer(client, cq.get("id", ""), "Unknown button")
        return
    action, notification_id = parsed
    n = get_row(store, "notifications", notification_id)
    if n is None or n.get("channel") != "telegram":
        _answer(client, cq.get("id", ""), "This request is no longer known")
        return
    if n.get("status") not in ("sent", "pending"):
        _answer(client, cq.get("id", ""), "Already handled")
        return
    result: dict[str, Any] = {}
    if action == "stop":
        _stop(store, settings, now)
        summary["stopped"] = True
        text = "Agent stopped. Turn it back on at your terminal: jobpilot agent start"
    elif n.get("type") != "approval_request" or n.get("opportunity_id") is None:
        _answer(client, cq.get("id", ""), "Nothing to approve here")
        return
    else:
        try:
            if action == "approve":
                result = approvals.approve_package(store, settings, n["opportunity_id"], by="owner:telegram",
                                                   now=now)
                text = "Already approved" if result.get("already") else "Approved. The agent will carry it out."
            else:
                result = approvals.skip_package(store, settings, n["opportunity_id"], by="owner:telegram",
                                                reason="skipped from Telegram", now=now)
                text = "Skipped. The opportunity is closed."
        except (approvals.ApprovalError, LookupError) as exc:
            store.update("notifications", {"id": n["id"]}, {"status": "expired"})
            _answer(client, cq.get("id", ""), short(str(exc), 180))
            return
    store.update("notifications", {"id": n["id"]},
                 {"status": "answered", "response": action, "responded_at": iso(now)})
    summary["answers"] += 1
    log_event(store, "owner_answered", notification_id=n["id"], channel="telegram", response=action,
              opportunity_id=n.get("opportunity_id"), already=bool(result.get("already")))
    _answer(client, cq.get("id", ""), text)
    if message.get("message_id"):
        try:
            client.remove_buttons(settings.telegram_chat_id, int(message["message_id"]))
        except TelegramError as exc:
            log.info("could not remove buttons: %s", exc)


def _handle_message(store: Any, settings: Any, client: Any, msg: dict[str, Any], now: datetime,
                    summary: dict[str, Any]) -> None:
    sent_at = msg.get("date")
    if isinstance(sent_at, (int, float)) and now - datetime.fromtimestamp(sent_at, tz=now.tzinfo) > COMMAND_MAX_AGE:
        return                                      # an old message (e.g. read again after a lost offset)
    command = (msg.get("text") or "").strip().split(" ", 1)[0].split("@", 1)[0].lower()
    if command in ("/stop", "stop"):
        _stop(store, settings, now)
        summary["stopped"] = True
        summary["answers"] += 1
        log_event(store, "owner_answered", channel="telegram", response="stop", command=command)
        client.send_message(settings.telegram_chat_id, "JobPilot: agent stopped. Turn it back on at your terminal: "
                                                       "jobpilot agent start")
    elif command in ("/status", "status", "/start"):
        client.send_message(settings.telegram_chat_id, _status_text(store, settings))


def _read_answers(store: Any, settings: Any, client: Any, now: datetime, summary: dict[str, Any],
                  wait_s: int) -> None:
    offset = load_offset(settings)
    updates = client.get_updates(offset=offset, timeout=wait_s)
    last: int | None = None
    strangers: list[str] = []
    for update in updates:
        try:
            uid = int(update.get("update_id"))
        except (TypeError, ValueError):
            continue
        last = uid if last is None else max(last, uid)
        if offset is not None and uid < offset:
            continue
        cq = update.get("callback_query")
        msg = update.get("message")
        part = cq or msg or {}
        chat = (cq.get("message") or {}).get("chat") if cq else (msg or {}).get("chat")
        if not _is_owner(settings, chat, part.get("from")):
            summary["ignored"] += 1
            strangers.append(str((chat or {}).get("id")))
            continue
        try:
            if cq:
                _handle_callback(store, settings, client, cq, now, summary)
            elif msg:
                _handle_message(store, settings, client, msg, now, summary)
        except TelegramError as exc:
            summary["errors"].append(clean_error(exc, 200))
    if last is not None:
        save_offset(settings, last + 1)
    if strangers:
        log.warning("telegram: ignored %d update(s) from chats that are not the owner's", len(strangers))
        log_event(store, "note", kind="telegram_ignored", count=len(strangers),
                  chat_ids=sorted(set(strangers))[:5])


def poll(store: Any, settings: Any, *, telegram: Any = None, now: datetime | str | None = None,
         wait_s: int = 0) -> dict[str, Any]:
    """Deliver pending Telegram notifications, then read the owner's answers (long poll up to `wait_s` seconds).

    Returns {"delivered","failed","answers","ignored","stopped","errors"} (+ "skipped" without a client)."""
    now = as_now(now)
    summary: dict[str, Any] = {"delivered": 0, "failed": 0, "answers": 0, "ignored": 0, "stopped": False,
                               "errors": []}
    client = telegram
    owned = False
    if client is None:
        if not telegram_configured(settings):
            summary["skipped"] = "telegram not configured (notify.telegram, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)"
            return summary
        client, owned = TelegramClient(settings), True
    try:
        _deliver(store, settings, client, summary)
        try:
            _read_answers(store, settings, client, now, summary, wait_s)
        except TelegramError as exc:
            summary["errors"].append(clean_error(exc, 200))
    finally:
        if owned:
            client.close()
    return summary


__all__ = ["FakeTelegram", "TelegramClient", "TelegramError", "alert", "digest", "load_offset", "offset_path",
           "poll", "request_approval", "save_offset", "telegram_configured"]
