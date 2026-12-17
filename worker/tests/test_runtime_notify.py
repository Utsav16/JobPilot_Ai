"""Notifications (CONTRACTS §16): dashboard rows, Telegram delivery and answers (owner chat only), Bot API client."""
from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from test_runtime_helpers import (CHAT_ID, FIXTURES, NOW, events, local_store, make_settings, ready_package,
                                  telegram_settings)

from jobpilot import live, notify
from jobpilot.agent import machine
from jobpilot.notify import telegram as tg

TOKEN = "test-token-123"


@pytest.fixture()
def env(tmp_path):
    settings = telegram_settings(tmp_path)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------------------------- dashboard + rows
def test_request_approval_writes_dashboard_and_telegram_rows_with_a_short_summary(env):
    settings, store = env
    w = ready_package(store)
    rows = notify.request_approval(store, settings, w["opp"]["id"], now=NOW)
    assert [(r["channel"], r["status"], r["type"]) for r in rows] == [("dashboard", "sent", "approval_request"),
                                                                       ("telegram", "pending", "approval_request")]
    p = rows[0]["payload"]
    assert p["title"].startswith("Approve package: Forward Deployed Engineer") and p["company"] == "Acme Freight"
    assert p["trust"] == 0.9 and p["verdict"] == "verified" and p["approve_button"] is True
    assert any(a.startswith("submit the application (greenhouse) with resume rv-") for a in p["actions"])
    assert any(a.startswith('email the Co-founder & CEO: "A small eval harness') for a in p["actions"])
    assert any("LinkedIn message(s) for you to paste by hand" in a for a in p["actions"])
    text = json.dumps(p)
    assert "synthetic body" not in text.lower() and "@acmefreight.example" not in text and TOKEN not in text
    ev = events(store, "approval_requested")[-1]["payload"]
    assert ev["channels"] == ["dashboard", "telegram"] and ev["opportunity_id"] == w["opp"]["id"]
    again = notify.request_approval(store, settings, w["opp"]["id"], now=NOW)
    assert {n["status"] for n in store.select("notifications", {"id": ("in", [r["id"] for r in rows])})} == {"expired"}
    assert len(again) == 2


def test_without_telegram_only_the_dashboard_row(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    try:
        w = ready_package(store)
        rows = notify.request_approval(store, settings, w["opp"]["id"], now=NOW)
        assert [r["channel"] for r in rows] == ["dashboard"]
        assert notify.poll(store, settings, now=NOW)["skipped"].startswith("telegram not configured")
    finally:
        store.close()


def test_alert_is_short_redacted_and_not_repeated(env):
    settings, store = env
    rows = notify.alert(store, settings, "Gmail said: Bearer abcdefghijklmnopqrstuvwxyz012345 was rejected", now=NOW)
    assert len(rows) == 2 and "abcdefghijklmnop" not in rows[0]["payload"]["text"]
    assert notify.alert(store, settings, "Gmail said: Bearer abcdefghijklmnopqrstuvwxyz012345 was rejected",
                        now=NOW + timedelta(hours=1)) == []
    assert len(notify.alert(store, settings, "Gmail said: Bearer abcdefghijklmnopqrstuvwxyz012345 was rejected",
                            now=NOW + timedelta(hours=7))) == 2


# --------------------------------------------------------------------------------------------- Telegram flow (fake)
def _requested(store, settings):
    w = ready_package(store)
    notify.request_approval(store, settings, w["opp"]["id"], now=NOW)
    return w


def test_poll_delivers_with_buttons_and_the_owner_approves(env):
    settings, store = env
    w = _requested(store, settings)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    first = notify.poll(store, settings, telegram=phone, now=NOW)
    assert first["delivered"] == 1 and first["answers"] == 0
    msg = phone.sent[0]
    assert msg["chat_id"] == CHAT_ID and msg["text"].startswith("JobPilot: Approve package")
    labels = [b["text"] for row in msg["buttons"] for b in row]
    assert labels == ["Approve", "Skip", "Stop agent"]
    note = store.select("notifications", {"channel": "telegram"})[0]
    assert note["status"] == "sent" and note["external_id"] == str(msg["message_id"])
    assert events(store, "notified")[-1]["payload"]["channel"] == "telegram"
    press = phone.press("Approve")
    second = notify.poll(store, settings, telegram=phone, now=NOW)
    assert second["answers"] == 1 and second["ignored"] == 0
    assert notify.load_offset(settings) == press["update_id"] + 1
    opp = machine.get(store, w["opp"]["id"])
    assert opp["approved_at"] is not None
    assert events(store, "package_approved")[-1]["payload"]["by"] == "owner:telegram"
    note = store.select("notifications", {"id": note["id"]})[0]
    assert note["status"] == "answered" and note["response"] == "approve" and note["responded_at"]
    assert events(store, "owner_answered")[-1]["payload"]["response"] == "approve"
    assert phone.answered[-1]["text"].startswith("Approved") and phone.edited[-1]["message_id"] == msg["message_id"]
    third = notify.poll(store, settings, telegram=phone, now=NOW)
    assert third["answers"] == 0 and len(events(store, "package_approved")) == 1


def test_answers_from_other_chats_are_ignored_and_logged(env):
    settings, store = env
    w = _requested(store, settings)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    notify.poll(store, settings, telegram=phone, now=NOW)
    phone.press("Approve", chat_id="2002")                     # someone else's chat
    phone.press("Approve", chat_id=CHAT_ID, from_id="2002")    # a group member in a forwarded chat id
    phone.say("/stop", chat_id="2002")
    result = notify.poll(store, settings, telegram=phone, now=NOW)
    assert result["ignored"] == 3 and result["answers"] == 0 and not result["stopped"]
    assert machine.get(store, w["opp"]["id"])["approved_at"] is None and live.agent_enabled(store, settings)
    assert phone.answered == [] and len(phone.sent) == 1        # strangers get no answer at all
    note = events(store, "note")[-1]["payload"]
    assert note["kind"] == "telegram_ignored" and note["count"] == 3 and note["chat_ids"] == ["1001", "2002"]


def test_skip_and_stop_buttons(env):
    settings, store = env
    w = _requested(store, settings)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    notify.poll(store, settings, telegram=phone, now=NOW)
    phone.press("Skip")
    assert notify.poll(store, settings, telegram=phone, now=NOW)["answers"] == 1
    assert machine.get(store, w["opp"]["id"])["closed_reason"] == "skipped by owner: skipped from Telegram"
    w2 = _requested(store, settings)
    notify.poll(store, settings, telegram=phone, now=NOW)
    phone.press("Stop agent")
    result = notify.poll(store, settings, telegram=phone, now=NOW)
    assert result["stopped"] is True and not live.agent_enabled(store, settings)
    assert live.stop_file(settings).exists()
    assert events(store, "kill_switch")[-1]["payload"] == {"by": "owner:telegram", "state": "stopped"}
    assert machine.get(store, w2["opp"]["id"])["approved_at"] is None


def test_a_replayed_button_changes_nothing(env):
    settings, store = env
    _requested(store, settings)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    notify.poll(store, settings, telegram=phone, now=NOW)
    press = phone.press("Approve")
    notify.poll(store, settings, telegram=phone, now=NOW)
    notify.offset_path(settings).unlink()                       # offset lost: Telegram sends the update again
    phone.updates.append(press)
    result = notify.poll(store, settings, telegram=phone, now=NOW)
    assert result["answers"] == 0 and phone.answered[-1]["text"] == "Already handled"
    assert len(events(store, "package_approved")) == 1


def test_text_commands_from_the_owner(env):
    settings, store = env
    phone = tg.FakeTelegram(chat_id=CHAT_ID, clock=lambda: NOW.timestamp())
    phone.say("/status")
    phone.say("/stop", age_s=20 * 60)                           # too old: ignored
    result = notify.poll(store, settings, telegram=phone, now=NOW)
    assert not result["stopped"] and phone.sent[-1]["text"].startswith("JobPilot: agent on")
    phone.say("/stop")
    assert notify.poll(store, settings, telegram=phone, now=NOW)["stopped"] is True
    assert not live.agent_enabled(store, settings)


def test_approve_each_has_no_approve_button(env):
    settings, store = env
    store.upsert("settings", [{"autonomy": "approve_each"}])
    _requested(store, settings)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    notify.poll(store, settings, telegram=phone, now=NOW)
    labels = [b["text"] for row in phone.sent[0]["buttons"] for b in row]
    assert labels == ["Skip", "Stop agent"] and "approve each item in the dashboard" in phone.sent[0]["text"]


def test_delivery_failures(env):
    settings, store = env
    _requested(store, settings)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    phone.fail_next = tg.TelegramError("telegram sendMessage: network", status=None)
    r = notify.poll(store, settings, telegram=phone, now=NOW)
    assert r["delivered"] == 0 and r["errors"]
    assert store.select("notifications", {"channel": "telegram"})[0]["status"] == "pending"
    phone.fail_next = tg.TelegramError("telegram sendMessage: HTTP 400: Bad Request: chat not found", status=400)
    r = notify.poll(store, settings, telegram=phone, now=NOW)
    row = store.select("notifications", {"channel": "telegram"})[0]
    assert r["failed"] == 1 and row["status"] == "failed" and "chat not found" in row["payload"]["error"]


def test_alerts_carry_only_a_stop_button(env):
    settings, store = env
    notify.alert(store, settings, "verify failed 3 time(s)", now=NOW)
    phone = tg.FakeTelegram(chat_id=CHAT_ID)
    notify.poll(store, settings, telegram=phone, now=NOW)
    assert [b["text"] for row in phone.sent[0]["buttons"] for b in row] == ["Stop agent"]
    phone.press("Stop agent")
    assert notify.poll(store, settings, telegram=phone, now=NOW)["stopped"] is True


def test_callback_data_round_trip():
    assert tg.parse_callback(tg.callback_data("approve", 42)) == ("approve", 42)
    for bad in (None, "", "jp1:approve", "jp1:delete:4", "jp2:approve:4", "jp1:approve:x"):
        assert tg.parse_callback(bad) is None
    with pytest.raises(ValueError):
        tg.callback_data("send", 1)


# --------------------------------------------------------------------------------------------- the Bot API client
class Api:
    """MockTransport handler for api.telegram.org: records (method, json) and answers from a script."""

    def __init__(self, answers: dict[str, object] | None = None):
        self.answers = answers or {}
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegram.org"
        method = request.url.path.rsplit("/", 1)[1]
        assert request.url.path == f"/bot{TOKEN}/{method}"
        self.calls.append((method, json.loads(request.content or b"{}")))
        answer = self.answers.get(method, {"ok": True, "result": True})
        if isinstance(answer, Exception):
            raise answer
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        return httpx.Response(status, json=body) if not isinstance(body, str) else httpx.Response(status, text=body)

    def client(self, settings) -> tg.TelegramClient:
        return tg.TelegramClient(settings, http=httpx.Client(transport=httpx.MockTransport(self)))


def test_client_requests_and_parsing(env):
    settings, _ = env
    api = Api({"sendMessage": _fixture("telegram_send_message.json"), "getMe": _fixture("telegram_get_me.json"),
               "getUpdates": {"ok": True, "result": []}})
    client = api.client(settings)
    assert client.get_me()["username"] == "jobpilot_example_bot"
    msg = client.send_message(CHAT_ID, "hello", buttons=tg.keyboard(5))
    assert msg["message_id"] == 7
    method, body = api.calls[1]
    assert method == "sendMessage" and body["chat_id"] == CHAT_ID and body["text"] == "hello"
    assert body["reply_markup"]["inline_keyboard"][0][0] == {"text": "Approve", "callback_data": "jp1:approve:5"}
    assert "parse_mode" not in body
    assert client.get_updates(offset=10, timeout=20) == []
    assert api.calls[2][1] == {"timeout": 20, "allowed_updates": ["message", "callback_query"], "offset": 10}
    client.answer_callback("abc", "Approved")
    client.remove_buttons(CHAT_ID, 7)
    assert api.calls[-1] == ("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": 7,
                                                        "reply_markup": {"inline_keyboard": []}})
    assert TOKEN not in repr(client)


@pytest.mark.parametrize("answer,status,permanent,retry", [
    ((400, _fixture("telegram_error_400.json")), 400, True, None),
    ((429, _fixture("telegram_error_429.json")), 429, False, 7.0),
    ((502, "<html>bad gateway</html>"), 502, False, None),
])
def test_client_errors_never_show_the_token(env, answer, status, permanent, retry):
    settings, _ = env
    client = Api({"sendMessage": answer}).client(settings)
    with pytest.raises(tg.TelegramError) as info:
        client.send_message(CHAT_ID, "x")
    err = info.value
    assert err.status == status and err.permanent is permanent and err.retry_after == retry
    assert TOKEN not in str(err) and "api.telegram.org" not in str(err)


def test_client_network_error_never_shows_the_token(env):
    settings, _ = env
    client = Api({"getUpdates": httpx.ConnectError(f"cannot reach https://api.telegram.org/bot{TOKEN}/getUpdates")}
                 ).client(settings)
    with pytest.raises(tg.TelegramError) as info:
        client.get_updates()
    assert TOKEN not in str(info.value) and info.value.__cause__ is None
    with pytest.raises(tg.TelegramNotConfigured):
        tg.TelegramClient(make_settings(env[0].data_dir.parent))


def test_poll_over_http_end_to_end(env):
    settings, store = env
    w = _requested(store, settings)
    note = store.select("notifications", {"channel": "telegram"})[0]
    updates = json.loads(json.dumps(_fixture("telegram_get_updates.json")).replace("{notification_id}",
                                                                                   str(note["id"])))
    api = Api({"sendMessage": _fixture("telegram_send_message.json"), "getUpdates": updates})
    client = api.client(settings)
    result = notify.poll(store, settings, telegram=client, now=NOW)
    assert result["delivered"] == 1 and result["answers"] == 1 and result["ignored"] == 1
    assert [m for m, _ in api.calls] == ["sendMessage", "getUpdates", "answerCallbackQuery", "editMessageReplyMarkup"]
    assert machine.get(store, w["opp"]["id"])["approved_at"] is not None
    assert live.agent_enabled(store, settings)                      # the stranger's /stop did nothing
    assert notify.load_offset(settings) == 502
    notify.poll(store, settings, telegram=client, now=NOW)
    assert api.calls[-1] == ("getUpdates", {"timeout": 0, "allowed_updates": ["message", "callback_query"],
                                            "offset": 502})


def test_httpx_request_logs_never_show_the_token(env, caplog):
    import logging

    settings, _ = env
    client = Api({"getMe": _fixture("telegram_get_me.json")}).client(settings)
    with caplog.at_level(logging.DEBUG):
        client.get_me()
    assert "api.telegram.org/bot[redacted]/getMe" in caplog.text
    assert TOKEN not in caplog.text
