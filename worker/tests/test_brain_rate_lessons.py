"""Reply-rate lessons compare rates over closed reply windows: a real difference is learned, noise is not."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from jobpilot.brain import reflect
from jobpilot.config import load_settings
from jobpilot.store.local import LocalStore

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
SHORT = "Short first emails (100 words or fewer) get more positive replies than longer ones."


def _world(tmp_path, short_rate: float, long_rate: float, n: int = 40):
    settings = load_settings(data_dir=tmp_path, llm={"provider": "fake"})
    store = LocalStore(settings, path=tmp_path / "t.sqlite3")
    co = store.insert("companies", [{"name": "Acme", "stage": "seed"}])[0]
    k = 0
    for words, rate in ((60, short_rate), (150, long_rate)):
        replies = round(n * rate)
        replied_at = {round(j * n / replies) for j in range(replies)} if replies else set()   # spread over time
        for i in range(n):
            k += 1
            sent = NOW - timedelta(days=20 + (k % 60))                    # every reply window has closed
            o = store.insert("outreach", [{"company_id": co["id"], "channel": "email", "kind": "initial",
                                           "to_email": f"p{k}@acme.example", "subject": "Hi", "status": "sent",
                                           "body": " ".join(["w"] * words), "sent_at": sent.isoformat(),
                                           "gmail_thread_id": f"t{k}", "checks": {}}])[0]
            if i in replied_at:
                store.insert("messages", [{"outreach_id": o["id"], "company_id": co["id"], "direction": "in",
                                           "gmail_message_id": f"m{k}", "gmail_thread_id": f"t{k}",
                                           "classification": "interested",
                                           "received_at": (sent + timedelta(days=2)).isoformat()}])
    return settings, store


def test_p_better_is_symmetric_and_calibrated():
    assert abs(reflect.p_better(10, 50, 10, 50) - 0.5) < 1e-9
    assert reflect.p_better(20, 40, 4, 40) > 0.99 and reflect.p_better(4, 40, 20, 40) < 0.01


def test_a_real_difference_becomes_a_supported_lesson(tmp_path):
    settings, store = _world(tmp_path, 0.40, 0.10)
    try:
        props = [p for p in reflect.rate_lessons(store, settings, now=NOW) if p["text"] == SHORT]
        assert props and props[0]["stance"] == "support" and len(props[0]["evidence"]) == 16
        assert props[0]["rate"]["with"] == [16, 40] and props[0]["rate"]["without"] == [4, 40]
    finally:
        store.close()


def test_no_difference_is_never_supported(tmp_path):
    settings, store = _world(tmp_path, 0.15, 0.15)
    try:
        props = [p for p in reflect.rate_lessons(store, settings, now=NOW) if p["text"] == SHORT]
        assert all(p["stance"] != "support" for p in props)
    finally:
        store.close()


def test_open_reply_windows_do_not_count(tmp_path):
    settings, store = _world(tmp_path, 0.40, 0.10)
    try:
        early = NOW - timedelta(days=30)        # at that time most of these emails were not sent or still open
        assert not [p for p in reflect.rate_lessons(store, settings, now=early) if p["stance"] == "support"]
    finally:
        store.close()
