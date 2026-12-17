"""Ops tests: GmailClient (httpx.MockTransport, no network), FakeGmail, and send_approved."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from email import message_from_bytes
from email import policy as email_policy
from urllib.parse import parse_qs

import httpx
import pytest

from jobpilot.config import Caps, LiveConfig, Settings
from jobpilot.gmail import (
    CANNED_REPLIES,
    MIN_SEND_INTERVAL_S,
    FakeGmail,
    GmailAuthError,
    GmailClient,
    GmailError,
    GmailNotConfigured,
    GmailRateLimited,
    GmailSendUnknown,
    InvalidMessage,
    ScriptedReply,
    _QuotaBucket,
    html_to_text,
    load_send_policy,
    reply_subject,
    send_approved,
)

try:
    from ops_fakes import FakeStore
except ImportError:  # tests/ became a package
    from tests.ops_fakes import FakeStore

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 5, 0, tzinfo=UTC)            # 10:30 IST
QUIET_NOW = datetime(2026, 12, 16, 16, 30, tzinfo=UTC)     # 22:00 IST
SECRET_CLIENT = "client-secret-value"
SECRET_REFRESH = "refresh-token-value"
API = "https://gmail.googleapis.com/gmail/v1/users/me"


def live_settings(**kw) -> Settings:
    base = dict(gmail_client_id="cid.apps.googleusercontent.com", gmail_client_secret=SECRET_CLIENT,
                gmail_refresh_token=SECRET_REFRESH, sender_email="me@example.com")
    base.update(kw)
    return Settings(**base)


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Recorder:
    """httpx.MockTransport handler that routes token/Gmail requests to small callables and records them."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.token_responses: list[httpx.Response | Exception] = []
        self.routes: dict[tuple[str, str], list[httpx.Response | Exception]] = {}
        self.tokens_issued = 0

    def on(self, method: str, path: str, *responses: httpx.Response | Exception) -> None:
        self.routes.setdefault((method, path), []).extend(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) == "https://oauth2.googleapis.com/token":
            if self.token_responses:
                item = self.token_responses.pop(0)
            else:
                self.tokens_issued += 1
                item = httpx.Response(200, json={"access_token": f"at-{self.tokens_issued}", "expires_in": 3599,
                                                 "token_type": "Bearer"})
            if isinstance(item, Exception):
                raise item
            return item
        key = (request.method, request.url.path)
        queue = self.routes.get(key)
        if not queue:
            raise AssertionError(f"unexpected request {key}")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    def api_calls(self, path_suffix: str = "") -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == "gmail.googleapis.com" and r.url.path.endswith(path_suffix)]


def make_client(rec: Recorder, **kw) -> tuple[GmailClient, list[float]]:
    clock = FakeClock()
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        clock.t += s

    http = httpx.Client(transport=httpx.MockTransport(rec), headers={"User-Agent": "JobPilot-test"})
    return GmailClient(live_settings(**kw), http=http, sleep=sleep, clock=clock), sleeps


def b64(text: str | bytes, charset: str = "utf-8") -> str:
    raw = text.encode(charset) if isinstance(text, str) else text
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")   # Gmail-style, padding stripped


def ms(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000))


def google_error(code: int, reason: str, message: str = "error") -> httpx.Response:
    return httpx.Response(code, json={"error": {"code": code, "message": message,
                                                "errors": [{"domain": "usageLimits", "reason": reason,
                                                            "message": message}]}})


SENT_OK = httpx.Response(200, json={"id": "m-sent-1", "threadId": "t-1", "labelIds": ["SENT"]})


# ------------------------------------------------------------------------------------------- GmailClient
def test_send_posts_base64url_rfc2822_with_threading_headers() -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send", SENT_OK)
    client, _ = make_client(rec)
    out = client.send("ana@acme.example", "Re: Idea for Acme", "Hi Ana,\nfollowing up — one more idea.\n",
                      thread_id="t-1", in_reply_to="<CAB123@mail.gmail.com>")
    assert out == {"id": "m-sent-1", "threadId": "t-1"}

    token_req = rec.requests[0]
    form = parse_qs(token_req.content.decode())
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == [SECRET_REFRESH]
    assert form["client_id"] == ["cid.apps.googleusercontent.com"]

    send_req = rec.api_calls("/messages/send")[0]
    assert send_req.headers["Authorization"] == "Bearer at-1"
    assert send_req.headers["User-Agent"] == "JobPilot-test"
    payload = json.loads(send_req.content)
    assert payload["threadId"] == "t-1"
    assert set(payload["raw"]) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")
    mime = message_from_bytes(base64.urlsafe_b64decode(payload["raw"]), policy=email_policy.default)
    assert mime["To"] == "ana@acme.example"
    assert mime["From"] == "me@example.com"
    assert mime["Subject"] == "Re: Idea for Acme"
    assert mime["In-Reply-To"] == "<CAB123@mail.gmail.com>"
    assert mime["References"] == "<CAB123@mail.gmail.com>"
    assert mime.get_content_type() == "text/plain"
    assert "one more idea" in mime.get_content()


def test_access_token_is_cached_and_refreshed_once_on_401() -> None:
    rec = Recorder()
    rec.on("GET", "/gmail/v1/users/me/messages",
           httpx.Response(401, json={"error": {"code": 401, "message": "Invalid Credentials",
                                               "errors": [{"reason": "authError"}]}}),
           httpx.Response(200, json={"messages": [{"id": "a", "threadId": "a"}]}),
           httpx.Response(200, json={"messages": [{"id": "b", "threadId": "b"}]}))
    client, _ = make_client(rec)
    assert client.list_ids("in:inbox") == ["a"]
    assert client.list_ids("in:inbox") == ["b"]
    calls = rec.api_calls("/messages")
    assert [c.headers["Authorization"] for c in calls] == ["Bearer at-1", "Bearer at-2", "Bearer at-2"]
    assert rec.tokens_issued == 2


def test_list_ids_follows_pages_and_stops_at_max_results() -> None:
    rec = Recorder()
    rec.on("GET", "/gmail/v1/users/me/messages",
           httpx.Response(200, json={"messages": [{"id": f"p1-{i}", "threadId": "x"} for i in range(3)],
                                     "nextPageToken": "NEXT", "resultSizeEstimate": 6}),
           httpx.Response(200, json={"messages": [{"id": f"p2-{i}", "threadId": "x"} for i in range(3)]}))
    client, _ = make_client(rec)
    ids = client.list_ids("from:jobs-noreply@linkedin.com newer_than:7d", max_results=5)
    assert ids == ["p1-0", "p1-1", "p1-2", "p2-0", "p2-1"]
    first, second = rec.api_calls("/messages")
    assert first.url.params["q"] == "from:jobs-noreply@linkedin.com newer_than:7d"
    assert first.url.params["maxResults"] == "5"
    assert second.url.params["pageToken"] == "NEXT"
    assert second.url.params["maxResults"] == "2"


def _alt_message() -> dict:
    received = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
    return {
        "id": "18c1", "threadId": "18c0", "labelIds": ["INBOX", "UNREAD"],
        "snippet": "Thanks for reaching out &amp; for the idea. Could you do a call?",
        "internalDate": ms(received), "sizeEstimate": 2048, "historyId": "991",
        "payload": {
            "partId": "", "mimeType": "multipart/alternative", "filename": "", "body": {"size": 0},
            "headers": [
                {"name": "From", "value": "Ana Lopez <Ana@Acme.example>"},
                {"name": "To", "value": "me@example.com"},
                {"name": "Subject", "value": "Re: Idea for Acme"},
                {"name": "Date", "value": "Wed, 16 Dec 2026 13:30:00 +0530"},
                {"name": "Message-Id", "value": "<CAB123@mail.gmail.com>"},
                {"name": "In-Reply-To", "value": "<orig-1@mail.gmail.com>"},
                {"name": "References", "value": "<orig-1@mail.gmail.com>"},
            ],
            "parts": [
                {"partId": "0", "mimeType": "text/plain", "filename": "",
                 "headers": [{"name": "Content-Type", "value": 'text/plain; charset="UTF-8"'}],
                 "body": {"size": 60, "data": b64("Thanks for reaching out — could you do a call?\r\n\r\nAna\r\n")}},
                {"partId": "1", "mimeType": "text/html", "filename": "",
                 "headers": [{"name": "Content-Type", "value": 'text/html; charset="UTF-8"'}],
                 "body": {"size": 80, "data": b64("<div>Thanks for reaching out</div>")}},
            ],
        },
    }


def test_get_parses_headers_plain_body_date_and_snippet() -> None:
    rec = Recorder()
    rec.on("GET", "/gmail/v1/users/me/messages/18c1", httpx.Response(200, json=_alt_message()))
    client, _ = make_client(rec)
    msg = client.get("18c1")
    assert rec.api_calls("/18c1")[0].url.params["format"] == "full"
    assert set(msg) >= {"id", "threadId", "from", "to", "subject", "date", "snippet", "body", "in_reply_to",
                        "message_id_header"}
    assert msg["id"] == "18c1" and msg["threadId"] == "18c0"
    assert msg["from"] == "Ana Lopez <Ana@Acme.example>"
    assert msg["from_email"] == "ana@acme.example"
    assert msg["subject"] == "Re: Idea for Acme"
    assert msg["date"] == "2026-12-16T08:00:00+00:00"
    assert msg["snippet"] == "Thanks for reaching out & for the idea. Could you do a call?"
    assert msg["body"] == "Thanks for reaching out — could you do a call?\n\nAna"
    assert msg["message_id_header"] == "<CAB123@mail.gmail.com>"
    assert msg["in_reply_to"] == "<orig-1@mail.gmail.com>"
    assert msg["labelIds"] == ["INBOX", "UNREAD"]


def test_get_html_only_body_skips_attachments_and_honours_charset() -> None:
    html_body = ("<html><head><style>p{color:red}</style></head><body><p>Bonjour, merci pour l'id&eacute;e "
                 "caf\xe9.</p><p>Book a slot: <a href='https://cal.example/ana'>my calendar</a></p>"
                 "<script>alert(1)</script></body></html>")
    data = {
        "id": "m2", "threadId": "t2", "labelIds": ["INBOX"], "snippet": "Bonjour", "internalDate": ms(NOW),
        "payload": {
            "mimeType": "multipart/mixed", "filename": "", "body": {"size": 0},
            "headers": [{"name": "Subject", "value": "=?UTF-8?B?Q2Fmw6kgaWRlYQ==?="},
                        {"name": "From", "value": "=?UTF-8?Q?Jos=C3=A9?= <jose@example.org>"}],
            "parts": [
                {"partId": "0", "mimeType": "text/html", "filename": "",
                 "headers": [{"name": "Content-Type", "value": "text/html; charset=iso-8859-1"}],
                 "body": {"data": b64(html_body, "iso-8859-1")}},
                {"partId": "1", "mimeType": "text/plain", "filename": "notes.txt",
                 "headers": [{"name": "Content-Disposition", "value": 'attachment; filename="notes.txt"'}],
                 "body": {"attachmentId": "ANGjdJ8", "size": 12}},
                {"partId": "2", "mimeType": "application/pdf", "filename": "jd.pdf",
                 "body": {"attachmentId": "ANGjdJ9", "size": 90000}},
            ],
        },
    }
    rec = Recorder()
    rec.on("GET", "/gmail/v1/users/me/messages/m2", httpx.Response(200, json=data))
    client, _ = make_client(rec)
    msg = client.get("m2")
    assert msg["subject"] == "Café idea"
    assert msg["from"] == "José <jose@example.org>"
    assert "Bonjour, merci pour l'idée café." in msg["body"]
    assert "my calendar (https://cal.example/ana)" in msg["body"]
    assert "alert(1)" not in msg["body"] and "color:red" not in msg["body"]


def test_html_to_text_keeps_structure() -> None:
    text = html_to_text("<ul><li>one</li><li>two</li></ul><p>a&nbsp;b</p><br/><a href='https://x.example'>"
                        "https://x.example</a>")
    assert "- one" in text and "- two" in text
    assert "https://x.example (https://x.example)" not in text


def test_reads_retry_rate_limits_with_backoff() -> None:
    rec = Recorder()
    rec.on("GET", "/gmail/v1/users/me/messages",
           httpx.Response(429, headers={"Retry-After": "3"}, json={"error": {"code": 429, "message": "Too many"}}),
           google_error(500, "backendError", "Backend Error"),
           httpx.Response(200, json={"messages": [{"id": "ok", "threadId": "ok"}]}))
    client, sleeps = make_client(rec)
    assert client.list_ids("in:inbox") == ["ok"]
    assert len(rec.api_calls("/messages")) == 3
    assert sleeps[0] >= 3.0          # Retry-After honoured
    assert len(sleeps) == 2


def test_rate_limit_exhausted_raises_rate_limited() -> None:
    rec = Recorder()
    rec.on("GET", "/gmail/v1/users/me/messages", google_error(403, "userRateLimitExceeded", "User Rate Limit"))
    client, _ = make_client(rec, )
    with pytest.raises(GmailRateLimited):
        client.list_ids("in:inbox")
    assert len(rec.api_calls("/messages")) == client.max_retries + 1


def test_send_retries_only_when_gmail_provably_refused() -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send",
           google_error(403, "userRateLimitExceeded"),
           httpx.ConnectError("connection refused"),
           SENT_OK)
    client, _ = make_client(rec)
    assert client.send("ana@acme.example", "Hi", "Body")["id"] == "m-sent-1"
    assert len(rec.api_calls("/messages/send")) == 3


@pytest.mark.parametrize("failure", [google_error(503, "backendError"), httpx.ReadTimeout("read timed out")])
def test_send_never_retries_ambiguous_failures(failure) -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send", failure, SENT_OK)
    client, _ = make_client(rec)
    with pytest.raises(GmailSendUnknown, match="Check Gmail > Sent"):
        client.send("ana@acme.example", "Hi", "Body")
    assert len(rec.api_calls("/messages/send")) == 1


def test_sends_are_paced() -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send", SENT_OK)
    client, sleeps = make_client(rec)
    client.send("ana@acme.example", "Hi", "Body")
    client.send("bo@beta.example", "Hi", "Body")
    assert sleeps == [pytest.approx(MIN_SEND_INTERVAL_S)]


def test_invalid_grant_error_is_explicit_and_secret_free() -> None:
    rec = Recorder()
    rec.token_responses.append(httpx.Response(400, json={"error": "invalid_grant",
                                                         "error_description": "Token has been expired or revoked."}))
    client, _ = make_client(rec)
    with pytest.raises(GmailAuthError) as info:
        client.list_ids("in:inbox")
    text = str(info.value)
    assert "invalid_grant" in text and "gmail_oauth.py" in text and "7 days" in text
    assert SECRET_REFRESH not in text and SECRET_CLIENT not in text
    assert SECRET_REFRESH not in repr(client) and SECRET_CLIENT not in repr(client)


def test_missing_scope_is_an_auth_error() -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send", google_error(403, "insufficientPermissions"))
    client, _ = make_client(rec)
    with pytest.raises(GmailAuthError, match="scope"):
        client.send("ana@acme.example", "Hi", "Body")


@pytest.mark.parametrize("to,subject,body", [
    ("ana@acme.example", "Hi\r\nBcc: everyone@example.com", "Body"),
    ("ana@acme.example, bo@beta.example", "Hi", "Body"),
    ("not-an-address", "Hi", "Body"),
    ("ana@acme.example", "Hi", "   "),
])
def test_unsafe_messages_are_rejected_before_any_request(to, subject, body) -> None:
    rec = Recorder()
    client, _ = make_client(rec)
    with pytest.raises(InvalidMessage):
        client.send(to, subject, body)
    assert rec.requests == []


def test_client_requires_credentials() -> None:
    with pytest.raises(GmailNotConfigured, match=r"gmail_oauth\.py"):
        GmailClient(Settings())


def test_quota_bucket_waits_when_units_run_out() -> None:
    clock = FakeClock()
    waits: list[float] = []
    bucket = _QuotaBucket(600, clock=clock, sleep=waits.append)    # 10 units per second
    bucket.take(600)
    assert waits == []
    bucket.take(60)
    assert waits == [pytest.approx(6.0)]


def test_reply_subject_does_not_stack_prefixes() -> None:
    assert reply_subject("Idea for Acme") == "Re: Idea for Acme"
    assert reply_subject("RE: Re: Idea for Acme") == "Re: Idea for Acme"
    assert reply_subject("Fwd: hello") == "Re: hello"
    assert reply_subject("") == ""


# ------------------------------------------------------------------------------------------------ FakeGmail
def test_fake_script_list_answers_first_and_second_recipient_once() -> None:
    fake = FakeGmail(script=["interested", "not now"], clock=lambda: NOW)
    first = fake.send("ana.lopez@acme.example", "Idea for Acme", "Hi Ana")
    fake.send("bo@beta.example", "Idea for Beta", "Hi Bo")
    fake.send("cy@gamma.example", "Idea for Gamma", "Hi Cy")
    fake.send("ana.lopez@acme.example", "Re: Idea for Acme", "Following up", thread_id=first["threadId"],
              in_reply_to=fake.get(first["id"])["message_id_header"])
    inbox = fake.list_ids("in:inbox")
    assert len(inbox) == 2
    replies = {fake.get(i)["from_email"]: fake.get(i) for i in inbox}
    ana = replies["ana.lopez@acme.example"]
    assert ana["threadId"] == first["threadId"]
    assert ana["in_reply_to"] == fake.get(first["id"])["message_id_header"]
    assert ana["subject"] == "Re: Idea for Acme"
    assert ana["body"].startswith(CANNED_REPLIES["interested"].split("{name}")[0].strip()[:40])
    assert "Ana" in ana["body"]
    assert "not hiring for this right now" in replies["bo@beta.example"]["body"]
    assert len(fake.sent) == 4


def test_fake_dict_script_with_delay_and_default() -> None:
    clock = {"now": NOW}
    fake = FakeGmail(script={"ana@acme.example": ScriptedReply("Sounds great, let's talk.", delay_hours=48),
                             "*": "auto_reply"}, clock=lambda: clock["now"])
    fake.send("ana@acme.example", "Idea", "Hi")
    fake.send("bo@beta.example", "Idea", "Hi")
    visible = fake.list_ids("in:inbox")
    assert [fake.get(i)["from_email"] for i in visible] == ["bo@beta.example"]
    delayed = [m for m in fake.messages if m["from_email"] == "ana@acme.example"][0]
    with pytest.raises(GmailError):
        fake.get(delayed["id"])
    clock["now"] = NOW + timedelta(hours=49)
    assert len(fake.list_ids("in:inbox newer_than:3d")) == 2
    assert fake.get(delayed["id"])["body"] == "Sounds great, let's talk."


def test_fake_query_operators() -> None:
    fake = FakeGmail(clock=lambda: NOW)
    alert = fake.deliver(from_addr="LinkedIn Job Alerts <jobs-noreply@linkedin.com>", subject="New jobs: FDE",
                         body="Forward Deployed Engineer at Acme", date=NOW - timedelta(days=2))
    old = fake.deliver(from_addr="news@example.com", subject="Weekly digest", body="Old news",
                       date=NOW - timedelta(days=40))
    sent = fake.send("ana@acme.example", "Idea for Acme", "Hi Ana")
    assert fake.list_ids("from:jobs-noreply@linkedin.com newer_than:7d") == [alert["id"]]
    assert fake.list_ids('subject:"new jobs"') == [alert["id"]]
    assert fake.list_ids("in:sent") == [sent["id"]]
    assert set(fake.list_ids("-in:sent")) == {alert["id"], old["id"]}
    assert fake.list_ids("older_than:1m") == [old["id"]]
    assert fake.list_ids("after:2026/12/01 before:2026/12/31 -from:me") == [alert["id"]]
    assert fake.list_ids('"forward deployed"') == [alert["id"]]
    assert fake.list_ids(f"rfc822msgid:{alert['message_id_header']}") == [alert["id"]]
    assert fake.list_ids("category:primary in:inbox") == [alert["id"], old["id"]]   # unknown operator ignored
    with pytest.raises(ValueError):
        fake.list_ids("from:a OR from:b")


def test_fake_validates_like_the_real_client() -> None:
    fake = FakeGmail()
    with pytest.raises(InvalidMessage):
        fake.send("ana@acme.example", "x\nBcc: y@z.example", "Body")
    with pytest.raises(GmailError) as info:
        fake.send("ana@acme.example", "x", "Body", thread_id="no-such-thread")
    assert info.value.status == 404
    fake.fail_next(GmailError("boom", status=400))
    with pytest.raises(GmailError, match="boom"):
        fake.send("ana@acme.example", "x", "Body")
    assert fake.send("ana@acme.example", "x", "Body")["id"]


# ------------------------------------------------------------------------------------------- send_approved
def make_store() -> tuple[FakeStore, dict]:
    store = FakeStore()
    company = store.add("companies", name="Acme")
    return store, company


def verified_contact(store: FakeStore, company: dict, email: str, *, status: str = "verified") -> dict:
    """The recipient rule (CONTRACTS §15, §22) only lets verified addresses through; seed one per address."""
    addr = str(email).strip().lower()
    found = store.rows("contacts", company_id=company["id"], email=addr)
    if found:
        return found[0]
    return store.add("contacts", company_id=company["id"], name=addr.split("@")[0].title(), email=addr,
                     email_status=status, source="team_page")


def approved(store: FakeStore, company: dict, *, verified: bool = True, **kw) -> dict:
    row = dict(company_id=company["id"], channel="email", kind="initial", to_email="ana@acme.example",
               subject="Idea for Acme", body="Hi Ana,\n\nI built a small eval harness for your agent.\n", status="approved")
    row.update(kw)
    if verified and row.get("to_email"):
        verified_contact(store, company, row["to_email"])
    return store.add("outreach", **row)


def settings_for_send(cap: int = 5, **kw) -> Settings:
    return Settings(sender_email="me@example.com", caps=Caps(send_per_day=cap), **kw)


def test_sends_only_approved_email_rows_and_records_everything() -> None:
    store, acme = make_store()
    artifact = store.add("artifacts", company_id=acme["id"], title="Eval harness", idea="Evals", status="built")
    a = approved(store, acme)
    draft = approved(store, acme, status="draft", to_email="x@acme.example")
    referral = approved(store, acme, channel="referral", to_email="y@acme.example")
    d = approved(store, acme, to_email="bo@acme.example", artifact_id=artifact["id"], template_id="artifact_first",
                 hook="product_specific")
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)

    assert [s["id"] for s in result["sent"]] == [a["id"], d["id"]]
    assert result["skipped"] == [] and result["failed"] == []
    assert result["cap"] == 5 and result["sent_today"] == 2 and result["quiet_hours"] is False
    row = store.get("outreach", a["id"])
    assert row["status"] == "sent" and row["sent_at"] == "2026-12-16T05:00:00+00:00"
    assert row["gmail_message_id"] == fake.sent[0]["id"] and row["gmail_thread_id"] == fake.sent[0]["threadId"]
    assert row["error"] is None
    assert store.get("outreach", draft["id"])["status"] == "draft"
    assert store.get("outreach", referral["id"])["status"] == "approved"
    out = store.rows("messages", direction="out")
    assert {m["outreach_id"] for m in out} == {a["id"], d["id"]}
    assert all(m["handled"] is True and m["from_addr"] == "me@example.com" for m in out)
    events = [e for e in store.rows("events") if e["type"] == "sent"]
    assert {e["payload"]["outreach_id"] for e in events} == {a["id"], d["id"]}
    d_event = next(e for e in events if e["payload"]["outreach_id"] == d["id"])
    assert d_event["company_id"] == acme["id"] and d_event["payload"]["template_id"] == "artifact_first"
    assert store.get("artifacts", artifact["id"])["status"] == "shared"
    assert [m["to"] for m in fake.sent] == ["ana@acme.example", "bo@acme.example"]


def test_daily_cap_uses_the_stricter_limit_and_counts_earlier_sends_today() -> None:
    store, acme = make_store()
    store.add("settings", daily_send_cap=2)
    # local day (IST) began at 2026-12-15T18:30Z: the first counts, the second was "yesterday"
    approved(store, acme, status="sent", sent_at="2026-12-15T19:00:00Z", gmail_message_id="g1", gmail_thread_id="t1")
    approved(store, acme, status="sent", sent_at="2026-12-15T18:00:00+00:00", gmail_message_id="g0",
             gmail_thread_id="t0")
    rows = [approved(store, acme, to_email=f"p{i}@acme.example") for i in range(3)]
    result = send_approved(store, settings_for_send(cap=3), gmail=FakeGmail(), now=NOW)
    assert result["cap"] == 2
    assert [s["id"] for s in result["sent"]] == [rows[0]["id"]]
    assert [s["id"] for s in result["skipped"]] == [rows[1]["id"], rows[2]["id"]]
    assert all("daily cap reached (2/2" in s["reason"] for s in result["skipped"])
    assert store.get("outreach", rows[2]["id"])["status"] == "approved"


def test_quiet_hours_send_nothing_and_leave_rows_approved() -> None:
    store, acme = make_store()
    row = approved(store, acme)
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(), gmail=fake, now=QUIET_NOW)
    assert result["quiet_hours"] is True and result["sent"] == []
    assert result["skipped"] == [{"id": row["id"], "reason": "quiet hours (21:00-08:00 Asia/Kolkata)"}]
    assert fake.sent == [] and store.get("outreach", row["id"])["status"] == "approved"


def test_quiet_window_comes_from_the_settings_row() -> None:
    store, _ = make_store()
    store.add("settings", quiet_hours={"start": "09:00", "end": "17:00", "tz": "UTC"})
    policy = load_send_policy(store, settings_for_send())
    assert policy.is_quiet(datetime(2026, 12, 16, 10, 0, tzinfo=UTC))
    assert not policy.is_quiet(datetime(2026, 12, 16, 18, 0, tzinfo=UTC))
    wrap = FakeStore()
    wrap.add("settings", quiet_hours={"start": "22:30", "end": "06:00"})
    p = load_send_policy(wrap, settings_for_send())          # tz falls back to settings.timezone (IST)
    assert p.is_quiet(datetime(2026, 12, 16, 0, 0, tzinfo=UTC))       # 05:30 IST
    assert not p.is_quiet(datetime(2026, 12, 16, 1, 0, tzinfo=UTC))   # 06:30 IST
    assert p.day_start(NOW) == datetime(2026, 12, 15, 18, 30, tzinfo=UTC)
    bad = FakeStore()
    bad.add("settings", quiet_hours={"start": "9pm", "end": "08:00"})
    with pytest.raises(ValueError, match="HH:MM"):
        load_send_policy(bad, settings_for_send())


def test_timezones_work_without_tzdata(monkeypatch) -> None:
    import jobpilot.gmail as gm

    def missing(name):
        raise gm.ZoneInfoNotFoundError(name)

    monkeypatch.setattr(gm, "ZoneInfo", missing)          # Windows without the tzdata package
    ist = gm._zone("Asia/Kolkata")
    assert ist.utcoffset(None) == timedelta(hours=5, minutes=30)
    assert gm._zone("UTC").utcoffset(None) == timedelta(0)
    with pytest.raises(ValueError, match="tzdata"):
        gm._zone("Europe/Paris")


def test_rows_scheduled_for_later_wait() -> None:
    store, acme = make_store()
    later = approved(store, acme, scheduled_for="2026-12-18T04:00:00+00:00")
    result = send_approved(store, settings_for_send(), gmail=FakeGmail(), now=NOW)
    assert result["skipped"] == [{"id": later["id"], "reason": "scheduled for 2026-12-18T04:00:00+00:00"}]


def test_followup_threads_onto_the_latest_message_in_the_conversation() -> None:
    store, acme = make_store()
    initial = approved(store, acme)
    fake = FakeGmail(script=["interested"], clock=lambda: NOW)
    send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    first = fake.sent[0]

    # what jobpilot.inbox.sync would store for the reply
    reply = fake.get(fake.list_ids("in:inbox")[0])
    store.add("messages", company_id=acme["id"], direction="in", gmail_message_id=reply["id"],
              gmail_thread_id=reply["threadId"], from_addr=reply["from"], subject=reply["subject"],
              received_at="2026-12-16T05:30:00+00:00", classification="interested")

    follow = approved(store, acme, kind="followup1", subject=None, body="Thanks Ana! Thursday 3pm works.")
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW + timedelta(hours=1))
    assert [s["id"] for s in result["sent"]] == [follow["id"]]
    second = fake.sent[1]
    assert second["threadId"] == first["threadId"]
    assert second["in_reply_to"] == reply["message_id_header"]
    assert second["subject"] == "Re: Idea for Acme"
    stored = store.get("outreach", follow["id"])
    assert stored["subject"] == "Re: Idea for Acme" and stored["gmail_thread_id"] == first["threadId"]
    event = [e for e in store.rows("events") if e["type"] == "sent"][-1]
    assert event["payload"]["threaded"] is True and event["payload"]["subject_matches_thread"] is True
    assert initial["id"] != follow["id"]


def test_followup_without_inbound_reply_answers_our_own_last_email() -> None:
    store, acme = make_store()
    approved(store, acme)
    fake = FakeGmail()
    send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    store.tables["messages"].clear()      # e.g. sent before message logging existed: falls back to outreach ids
    follow = approved(store, acme, kind="followup2", subject="Re: Idea for Acme", body="One last nudge.")
    send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert fake.sent[1]["in_reply_to"] == fake.sent[0]["message_id_header"]
    assert fake.sent[1]["threadId"] == fake.sent[0]["threadId"]
    assert store.get("outreach", follow["id"])["status"] == "sent"


def test_reply_kind_uses_the_thread_on_the_row() -> None:
    store, acme = make_store()
    fake = FakeGmail()
    inbound = fake.deliver(from_addr="Recruiter <hr@acme.example>", subject="Your application", body="Free Friday?")
    store.add("messages", company_id=acme["id"], direction="in", gmail_message_id=inbound["id"],
              gmail_thread_id=inbound["threadId"], received_at="2026-12-16T04:00:00+00:00")
    row = approved(store, acme, kind="reply", to_email="hr@acme.example", subject="",
                   gmail_thread_id=inbound["threadId"], body="Friday works, thank you.")
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert [s["id"] for s in result["sent"]] == [row["id"]]
    assert fake.sent[0]["threadId"] == inbound["threadId"]
    assert fake.sent[0]["in_reply_to"] == inbound["message_id_header"]
    assert fake.sent[0]["subject"] == "Re: Your application"


def test_followup_with_nothing_to_thread_onto_fails_explicitly() -> None:
    store, acme = make_store()
    row = approved(store, acme, kind="followup1", subject=None)
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert result["failed"][0]["id"] == row["id"]
    assert "threading: no earlier sent email" in result["failed"][0]["error"]
    assert store.get("outreach", row["id"])["status"] == "failed"
    errors = [e for e in store.rows("events") if e["type"] == "error"]
    assert errors and errors[0]["payload"]["outreach_id"] == row["id"]
    assert fake.sent == []


@pytest.mark.parametrize("fields,expected", [
    ({"to_email": None}, "to_email is empty"),
    ({"to_email": "ana@acme.example, bo@beta.example"}, "exactly one recipient"),
    ({"to_email": "ana(at)acme"}, "not a valid email address"),
    ({"body": "  "}, "body is empty"),
    ({"subject": "Hi\nBcc: all@example.com"}, "line break"),
    ({"subject": ""}, "subject is empty"),
])
def test_unsendable_rows_fail_with_a_clear_reason(fields, expected) -> None:
    store, acme = make_store()
    row = approved(store, acme, **fields)
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert len(result["failed"]) == 1 and expected in result["failed"][0]["error"]
    stored = store.get("outreach", row["id"])
    assert stored["status"] == "failed" and expected in stored["error"]
    assert fake.sent == []


def test_gmail_error_fails_that_row_and_continues() -> None:
    store, acme = make_store()
    bad = approved(store, acme)
    good = approved(store, acme, to_email="bo@acme.example")
    fake = FakeGmail()
    fake.fail_next(GmailError("Gmail send failed: 400 badRequest Invalid To header", status=400))
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert result["failed"] == [{"id": bad["id"], "error": "Gmail send failed: 400 badRequest Invalid To header"}]
    assert [s["id"] for s in result["sent"]] == [good["id"]]
    assert store.get("outreach", bad["id"])["status"] == "failed"


def test_unknown_send_outcome_fails_without_resending() -> None:
    store, acme = make_store()
    row = approved(store, acme)
    fake = FakeGmail()
    fake.fail_next(GmailSendUnknown("no answer from Gmail during send; check Gmail > Sent before re-approving."))
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert result["failed"][0]["id"] == row["id"]
    assert "check Gmail > Sent" in store.get("outreach", row["id"])["error"]


def test_auth_error_releases_the_claim_and_propagates() -> None:
    store, acme = make_store()
    row = approved(store, acme)
    fake = FakeGmail()
    fake.fail_next(GmailAuthError("Google refused the Gmail refresh token (400 invalid_grant)"))
    with pytest.raises(GmailAuthError):
        send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    stored = store.get("outreach", row["id"])
    assert stored["status"] == "approved" and stored["error"] is None


def test_rate_limit_stops_the_run_and_keeps_rows_approved() -> None:
    store, acme = make_store()
    rows = [approved(store, acme, to_email=f"p{i}@acme.example") for i in range(2)]
    fake = FakeGmail()
    fake.fail_next(GmailRateLimited("Gmail rate limit on send (429)"))
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert result["sent"] == [] and [s["id"] for s in result["skipped"]] == [r["id"] for r in rows]
    assert all("rate limit" in s["reason"] for s in result["skipped"])
    assert all(store.get("outreach", r["id"])["status"] == "approved" for r in rows)
    assert all(store.get("outreach", r["id"])["error"] is None for r in rows)


def test_compare_and_set_claim_prevents_double_sends() -> None:
    store, acme = make_store()
    row = approved(store, acme)

    def other_sender_wins(table, where, values):
        if table == "outreach" and str(values.get("error", "")).startswith("sending:"):
            store.tables["outreach"][0]["error"] = "sending:otherrun at 2026-12-16T05:00:00+00:00"

    store.before_update = other_sender_wins
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)
    assert fake.sent == []
    assert result["skipped"] == [{"id": row["id"], "reason": "the row changed while sending started; not sent"}]


def test_fresh_claims_are_skipped_and_count_against_the_cap_stale_ones_fail() -> None:
    store, acme = make_store()
    fresh = approved(store, acme, error=f"sending:r1 at {(NOW - timedelta(minutes=5)).isoformat()}")
    stale = approved(store, acme, to_email="bo@acme.example",
                     error=f"sending:r0 at {(NOW - timedelta(hours=2)).isoformat()}")
    waiting = approved(store, acme, to_email="cy@acme.example")
    result = send_approved(store, settings_for_send(cap=2), gmail=FakeGmail(), now=NOW)
    reasons = {s["id"]: s["reason"] for s in result["skipped"]}
    assert reasons[fresh["id"]] == "another run is sending this row right now"
    assert result["failed"][0]["id"] == stale["id"] and "interrupted" in result["failed"][0]["error"]
    # in-flight claims count against the cap: the fresh claim makes it 1/2, so the waiting row still sends
    assert [s["id"] for s in result["sent"]] == [waiting["id"]]


def test_a_reapproved_row_with_an_old_error_can_send() -> None:
    store, acme = make_store()
    row = approved(store, acme, error="Gmail send failed: 400 earlier attempt")
    result = send_approved(store, settings_for_send(), gmail=FakeGmail(), now=NOW)
    assert [s["id"] for s in result["sent"]] == [row["id"]]
    assert store.get("outreach", row["id"])["error"] is None


def test_outreach_ids_limit_the_run() -> None:
    store, acme = make_store()
    a = approved(store, acme)
    b = approved(store, acme, to_email="bo@acme.example")
    draft = approved(store, acme, status="draft")
    result = send_approved(store, settings_for_send(), gmail=FakeGmail(), now=NOW,
                           outreach_ids=[a["id"], draft["id"], 999])
    assert [s["id"] for s in result["sent"]] == [a["id"]]
    assert {s["id"] for s in result["skipped"]} == {draft["id"], 999}
    assert store.get("outreach", b["id"])["status"] == "approved"


def test_gmail_is_only_needed_when_something_is_due() -> None:
    store, acme = make_store()
    live_on = LiveConfig(send_enabled=True, send_to_self=False)
    assert send_approved(store, settings_for_send(live=live_on), now=NOW)["sent"] == []
    approved(store, acme)
    with pytest.raises(GmailNotConfigured):
        send_approved(store, settings_for_send(live=live_on), now=NOW)
    assert store.rows("outreach")[0]["status"] == "approved"


# ------------------------------------------------------------------------------- v2: live switches (CONTRACTS §12)
def decoded_send(rec: Recorder) -> Any:
    raw = json.loads(rec.api_calls("/messages/send")[-1].content)["raw"]
    return message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email_policy.default)


def live_on(*, to_self: bool, **kw) -> Settings:
    return live_settings(live=LiveConfig(send_enabled=True, send_to_self=to_self), caps=Caps(send_per_day=5), **kw)


def test_the_real_client_sends_nothing_while_send_enabled_is_off() -> None:
    rec = Recorder()
    client, _ = make_client(rec)
    store, acme = make_store()
    row = approved(store, acme)
    result = send_approved(store, live_settings(), gmail=client, now=NOW)        # config default: send_enabled=false
    assert result["sent"] == [] and "send_enabled=false" in result["refused"]
    assert result["skipped"] == [{"id": row["id"], "reason": result["refused"]}]
    assert result["live"] == {"real": True, "send_enabled": False, "send_to_self": True}
    assert rec.requests == [] and store.get("outreach", row["id"])["status"] == "approved"
    store.add("settings", caps={"send_enabled": True, "send_to_self": False})    # the DB row wins over config
    rec.on("POST", "/gmail/v1/users/me/messages/send", SENT_OK)
    result = send_approved(store, live_settings(), gmail=client, now=NOW)
    assert [s["id"] for s in result["sent"]] == [row["id"]] and decoded_send(rec)["To"] == "ana@acme.example"


def test_send_to_self_delivers_to_the_owner_with_a_test_subject_and_records_the_redirect() -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send", SENT_OK)
    client, _ = make_client(rec)
    store, acme = make_store()
    artifact = store.add("artifacts", company_id=acme["id"], title="Eval harness", idea="Evals", status="built")
    row = approved(store, acme, artifact_id=artifact["id"])
    result = send_approved(store, live_on(to_self=True), gmail=client, now=NOW)
    assert result["sent"] == [{"id": row["id"], "gmail_message_id": "m-sent-1", "gmail_thread_id": "t-1",
                               "test": True, "delivered_to": "me@example.com"}]
    mime = decoded_send(rec)
    assert mime["To"] == "me@example.com" and mime["Subject"] == "[TEST → ana@acme.example] Idea for Acme"
    stored = store.get("outreach", row["id"])
    assert stored["status"] == "sent" and stored["error"] == "test: sent to self"
    assert stored["to_email"] == "ana@acme.example" and stored["subject"] == "Idea for Acme"
    out = store.rows("messages", direction="out")[0]
    assert out["to_addr"] == "me@example.com" and out["subject"].startswith("[TEST → ana@acme.example]")
    sent = [e for e in store.rows("events") if e["type"] == "sent"][0]["payload"]
    assert sent["test"] is True and sent["redirect"] == {"original_to": "ana@acme.example",
                                                         "delivered_to": "me@example.com", "reason": "send_to_self"}
    assert store.get("artifacts", artifact["id"])["status"] == "built"          # nothing was really shared


def test_send_to_self_without_a_sender_address_refuses_instead_of_mailing_the_recipient() -> None:
    rec = Recorder()
    client, _ = make_client(rec)
    store, acme = make_store()
    row = approved(store, acme)
    result = send_approved(store, live_on(to_self=True, sender_email=None), gmail=client, now=NOW)
    assert "SENDER_EMAIL" in result["refused"] and result["sent"] == [] and rec.requests == []
    assert store.get("outreach", row["id"])["status"] == "approved"


def test_fake_gmail_ignores_the_live_switches() -> None:
    store, acme = make_store()
    approved(store, acme)
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(), gmail=fake, now=NOW)      # config default: sending off
    assert len(result["sent"]) == 1 and result["live"]["real"] is False and fake.sent[0]["to"] == "ana@acme.example"


def test_real_followups_never_thread_onto_a_test_send() -> None:
    rec = Recorder()
    client, _ = make_client(rec)
    store, acme = make_store()
    approved(store, acme, status="sent", sent_at="2026-12-10T05:00:00+00:00", gmail_thread_id="t-test",
             gmail_message_id="g-test", error="test: sent to self")
    follow = approved(store, acme, kind="followup1", subject=None, body="Following up.")
    result = send_approved(store, live_on(to_self=False), gmail=client, now=NOW)
    assert result["failed"][0]["id"] == follow["id"] and "test sent to yourself" in result["failed"][0]["error"]
    assert rec.api_calls("/messages/send") == []


# ------------------------------------------------------------------------------- v2: the recipient rule (§15, §22)
def test_only_verified_or_proven_recipients_are_emailed() -> None:
    store, acme = make_store()
    ok = approved(store, acme, to_email="ana@acme.example")
    risky = approved(store, acme, to_email="guess@acme.example", verified=False)
    verified_contact(store, acme, "guess@acme.example", status="risky")
    unknown = approved(store, acme, to_email="who@acme.example", verified=False)
    store.add("contacts", company_id=acme["id"], email="who@acme.example", email_status="unknown", source="search")
    legacy = approved(store, acme, to_email="old@acme.example", verified=False)
    store.add("contacts", company_id=acme["id"], email="old@acme.example", email_status="unknown",
              source="connections_csv")
    wrote = approved(store, acme, to_email="hr@acme.example", verified=False)
    store.add("messages", company_id=acme["id"], direction="in", gmail_message_id="in-1",
              from_addr="HR <hr@acme.example>")
    owner = approved(store, acme, to_email="me@example.com", verified=False)
    stranger = approved(store, acme, to_email="nobody@else.example", verified=False)
    other = store.add("contacts", company_id=acme["id"], email="someone@acme.example", email_status="verified")
    mismatch = approved(store, acme, to_email="ana2@acme.example", verified=False, contact_id=other["id"])
    fake = FakeGmail()
    result = send_approved(store, settings_for_send(cap=20), gmail=fake, now=NOW)
    assert sorted(s["id"] for s in result["sent"]) == sorted([ok["id"], legacy["id"], wrote["id"], owner["id"]])
    errors = {f["id"]: f["error"] for f in result["failed"]}
    assert "email is risky (never emailed)" in errors[risky["id"]]
    assert "email not verified" in errors[unknown["id"]]
    assert "no contact row" in errors[stranger["id"]] and "differs from the contact" in errors[mismatch["id"]]
    assert all(e.startswith("recipient not allowed") and "§3.1" in e for e in errors.values())
    assert store.get("outreach", risky["id"])["status"] == "failed"
    assert {m["to"] for m in fake.sent} == {"ana@acme.example", "old@acme.example", "hr@acme.example",
                                            "me@example.com"}


# ------------------------------------------------------------------------------- v2: read-only tokens
def test_a_read_only_token_explains_how_to_add_the_send_scope() -> None:
    rec = Recorder()
    rec.on("POST", "/gmail/v1/users/me/messages/send", google_error(403, "insufficientPermissions",
                                                                    "Request had insufficient authentication scopes."))
    rec.on("GET", "/gmail/v1/users/me/messages", google_error(403, "insufficientPermissions"))
    client, _ = make_client(rec)
    with pytest.raises(GmailAuthError) as info:
        client.send("ana@acme.example", "Hi", "Body")
    text = str(info.value)
    assert "read-only" in text and "gmail.send" in text and "--readonly" in text and "GMAIL_REFRESH_TOKEN" in text
    assert SECRET_REFRESH not in text and SECRET_CLIENT not in text
    with pytest.raises(GmailAuthError, match="gmail.readonly"):
        client.list_ids("in:inbox")


def test_fake_query_groups_are_gmail_or() -> None:
    fake = FakeGmail(clock=lambda: NOW)
    a = fake.deliver(from_addr="Acme <no-reply@greenhouse.io>", subject="Thanks for applying", body="x")
    b = fake.deliver(from_addr="jobalerts-noreply@linkedin.com", subject="New jobs", body="y")
    fake.deliver(from_addr="deals@shop.example", subject="Sale", body="z")
    assert set(fake.list_ids("newer_than:14d {from:greenhouse.io from:lever.co}")) == {a["id"]}
    assert set(fake.list_ids("from:{greenhouse.io jobalerts-noreply@linkedin.com}")) == {a["id"], b["id"]}
    assert set(fake.list_ids('{subject:"thanks for applying" subject:jobs} -{from:shop.example}')) == {a["id"], b["id"]}
