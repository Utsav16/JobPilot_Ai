"""Gmail for JobPilot: a small REST client, an in-memory fake, and the sender of approved emails.

* `GmailClient(settings)` calls the Gmail REST API with a refresh token. This is OAuth 2.0 for installed apps; get the
  token once with `scripts/gmail_oauth.py`. Scopes: gmail.readonly (`--readonly`, live-testing stage 1), plus
  gmail.send from stage 2. A send with a read-only token fails with GmailAuthError saying how to add the scope.
* `FakeGmail(script=None)` has the same interface over an in-memory mailbox, for tests and the offline demo. It can
  answer scripted recipients with canned replies ("interested", "not now", ...).
* `send_approved(store, settings, *, gmail=None, now=None)` is the `jobpilot send` command. It sends the outreach rows
  the owner approved (`status='approved'`, `channel='email'`) within the daily cap and outside quiet hours, only to
  recipients `jobpilot.recipients.can_email` allows, threads follow-ups and replies, and records each result in
  outreach / messages / events / artifacts. With the real client it obeys the live switches (CONTRACTS §12):
  `send_enabled=false` sends nothing, `send_to_self=true` delivers every email to SENDER_EMAIL instead.

Both clients implement docs/CONTRACTS.md §4:

    send(to, subject, body, *, thread_id=None, in_reply_to=None) -> {"id", "threadId"}
    list_ids(query, max_results=50) -> list[str]
    get(message_id) -> {"id", "threadId", "from", "to", "subject", "date", "snippet", "body", "in_reply_to",
                        "message_id_header"}   plus the extra keys "references", "labelIds" and "from_email"

`get()["date"]` is an ISO-8601 UTC string, taken from Gmail's internalDate (the time Google received the message).
`from`/`to` are the decoded header values, for example 'Ana Lopez <ana@acme.example>'. `from_email` is the bare
lowercase address.

Nothing in this module logs or raises with tokens, client secrets or message bodies.
"""
from __future__ import annotations

import base64
import codecs
import contextlib
import html
import importlib
import logging
import random
import re
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from datetime import time as dtime
from email import policy as email_policy
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

if TYPE_CHECKING:  # imported for type hints only, so this module never pulls in a storage backend
    from .config import Settings
    from .store.base import Row, Store

log = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
)
READONLY_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/gmail.readonly",)

# Gmail quota units per call (developers.google.com/workspace/gmail/api/reference/quota). Google allows 6,000 units
# per user per minute. We budget 5,000 to keep a margin.
QUOTA_UNITS: dict[str, int] = {"send": 100, "get": 60, "list": 5}
QUOTA_PER_MINUTE = 5000.0
MIN_SEND_INTERVAL_S = 1.0          # never send faster than one message per second
MAX_BACKOFF_S = 32.0
_RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
_SCOPE_REASONS = frozenset({"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"})


# --------------------------------------------------------------------------------------------------------- errors
class GmailError(RuntimeError):
    """A Gmail call failed. `status` is the HTTP status (None for network errors). `reason` is Google's error reason."""

    def __init__(self, message: str, *, status: int | None = None, reason: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class GmailNotConfigured(GmailError):
    """GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN are missing."""


class GmailAuthError(GmailError):
    """Google rejected the OAuth credentials, for example a revoked or expired refresh token or a missing scope."""


class GmailRateLimited(GmailError):
    """Gmail kept answering 429 or a rate-limit 403 after retries. Nothing was sent; try again later."""


class GmailSendUnknown(GmailError):
    """A send request may have reached Gmail, but no clear answer came back. Check Gmail > Sent before retrying."""


class InvalidMessage(GmailError, ValueError):
    """The message was rejected before any network call: bad address, header injection or an empty body."""


@runtime_checkable
class GmailLike(Protocol):
    """What `send_approved` and `jobpilot.inbox.sync` need from a Gmail client (GmailClient or FakeGmail)."""

    def send(self, to: str, subject: str, body: str, *, thread_id: str | None = None,
             in_reply_to: str | None = None) -> dict[str, str]: ...

    def list_ids(self, query: str, max_results: int = 50) -> list[str]: ...

    def get(self, message_id: str) -> dict[str, Any]: ...


# ------------------------------------------------------------------------------------------- building messages
_ADDR_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
_MSGID_RE = re.compile(r"^<[^<>\s@]+@[^<>\s@]+>$")


def _no_line_breaks(field: str, value: str) -> None:
    if "\r" in value or "\n" in value:
        raise InvalidMessage(f"{field} contains a line break (header injection is not allowed)")


def normalize_address(value: str) -> str:
    """Return the bare lowercase address of exactly one recipient, or raise InvalidMessage."""
    if not value or not value.strip():
        raise InvalidMessage("recipient address is empty")
    _no_line_breaks("recipient", value)
    parsed = [addr for _, addr in getaddresses([value]) if addr]
    if len(parsed) != 1:
        raise InvalidMessage("exactly one recipient is allowed")
    addr = parsed[0]
    if not _ADDR_RE.match(addr):
        raise InvalidMessage(f"not a valid email address: {value.strip()[:100]!r}")
    return addr.lower()


def _message_id(value: str, field: str) -> str:
    value = value.strip()
    _no_line_breaks(field, value)
    if "@" in value and not value.startswith("<"):
        value = f"<{value}>"
    if not _MSGID_RE.match(value):
        raise InvalidMessage(f"{field} is not an RFC 2822 Message-ID: {value[:100]!r}")
    return value


def build_mime(*, to: str, subject: str, body: str, sender: str | None = None, in_reply_to: str | None = None,
               references: str | None = None) -> EmailMessage:
    """Build a plain-text UTF-8 RFC 2822 message. Raises InvalidMessage on unsafe or empty input.

    For replies, `in_reply_to` is the Message-ID header of the message being answered. `References` defaults to the
    same value, which together with the threadId and a matching subject is what Gmail needs to keep the thread.
    """
    normalize_address(to)
    _no_line_breaks("subject", subject or "")
    if sender:
        _no_line_breaks("sender", sender)
    if not body or not body.strip():
        raise InvalidMessage("body is empty")
    msg = EmailMessage(policy=email_policy.SMTP)
    msg["To"] = to.strip()
    if sender:
        msg["From"] = sender.strip()
    msg["Subject"] = subject or ""
    if in_reply_to:
        parent = _message_id(in_reply_to, "in_reply_to")
        refs = " ".join(_message_id(r, "references") for r in (references or parent).split())
        msg["In-Reply-To"] = parent
        msg["References"] = refs
    msg.set_content(body.replace("\r\n", "\n"))
    return msg


def encode_raw(msg: EmailMessage) -> str:
    """base64url-encode a message for the `raw` field of users.messages.send (as in Google's Python sample)."""
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def reply_subject(previous: str | None) -> str:
    """'Re: <previous subject>' without stacking prefixes ('Re: Re: x' becomes 'Re: x')."""
    base = re.sub(r"^\s*((re|fwd?|aw)\s*:\s*)+", "", previous or "", flags=re.I).strip()
    return f"Re: {base}" if base else ""


def _normalize_subject(value: str | None) -> str:
    return reply_subject(value).lower()


# --------------------------------------------------------------------------------------------- parsing messages
def _header(headers: Sequence[Mapping[str, Any]] | None, name: str) -> str | None:
    wanted = name.lower()
    for h in headers or ():
        if str(h.get("name", "")).lower() == wanted:
            return h.get("value")
    return None


def _decode_words(value: str | None) -> str:
    """Decode RFC 2047 encoded words ('=?UTF-8?B?...?=') if any are present."""
    if not value:
        return ""
    if "=?" not in value:
        return value
    try:
        return str(make_header(decode_header(value)))
    except (HeaderParseError, LookupError, UnicodeError, ValueError):
        return value


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


_CHARSET_RE = re.compile(r"""charset\s*=\s*["']?([^"';\s]+)""", re.I)


def _part_text(part: Mapping[str, Any]) -> str:
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    raw = _b64url_decode(data)
    match = _CHARSET_RE.search(_header(part.get("headers"), "Content-Type") or "")
    charset = match.group(1) if match else "utf-8"
    try:
        codecs.lookup(charset)
    except LookupError:
        charset = "utf-8"
    return raw.decode(charset, errors="replace")


def _walk(part: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    yield part
    for child in part.get("parts") or ():
        yield from _walk(child)


class _HTMLText(HTMLParser):
    _BLOCK = frozenset({"p", "div", "br", "li", "tr", "table", "ul", "ol", "blockquote", "section", "article",
                        "header", "footer", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "pre"})
    _SKIP = frozenset({"script", "style", "head", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0
        self._href: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._BLOCK:
            self.out.append("\n")
        if tag == "li":
            self.out.append("- ")
        if tag == "a":
            self._href.append(dict(attrs).get("href"))

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCK:
            self.out.append("\n")
        if tag == "a" and self._href:
            href = self._href.pop()
            last = "".join(self.out[-1:]).strip()
            if href and href.startswith(("http://", "https://")) and last != href:
                self.out.append(f" ({href})")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(data)


def _tidy(text: str) -> str:
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.replace("\r\n", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(markup: str) -> str:
    """Readable plain text from an HTML email body: scripts and styles dropped, links kept as '(url)'."""
    parser = _HTMLText()
    parser.feed(markup)
    parser.close()
    return _tidy("".join(parser.out))


def extract_body(payload: Mapping[str, Any] | None) -> str:
    """Plain-text body of a Gmail `payload` (a MessagePart tree).

    Uses the text/plain parts; if there are none, converts the text/html parts. Attachments are skipped.
    """
    if not payload:
        return ""
    plain: list[str] = []
    rich: list[str] = []
    for part in _walk(payload):
        mime = str(part.get("mimeType") or "").lower()
        if mime not in ("text/plain", "text/html") or part.get("filename"):
            continue
        if (_header(part.get("headers"), "Content-Disposition") or "").lower().startswith("attachment"):
            continue
        text = _part_text(part)
        if text.strip():
            (plain if mime == "text/plain" else rich).append(text)
    if plain:
        return _tidy("\n\n".join(plain))
    return _tidy("\n\n".join(html_to_text(t) for t in rich))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _internal_date_iso(value: Any) -> str | None:
    try:
        return _iso(datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _header_date_iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    return _iso(dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def parse_message(data: Mapping[str, Any]) -> dict[str, Any]:
    """Turn a Gmail Message resource (format=full) into the contract dict (see the module docstring)."""
    payload = data.get("payload") or {}
    headers = payload.get("headers") or []
    sender = _decode_words(_header(headers, "From"))
    return {
        "id": data.get("id"),
        "threadId": data.get("threadId"),
        "from": sender,
        "to": _decode_words(_header(headers, "To")),
        "subject": _decode_words(_header(headers, "Subject")),
        "date": _internal_date_iso(data.get("internalDate")) or _header_date_iso(_header(headers, "Date")),
        "snippet": html.unescape(data.get("snippet") or ""),
        "body": extract_body(payload),
        "in_reply_to": (_header(headers, "In-Reply-To") or "").strip() or None,
        "message_id_header": (_header(headers, "Message-ID") or "").strip() or None,
        "references": (_header(headers, "References") or "").strip() or None,
        "labelIds": list(data.get("labelIds") or []),
        "from_email": parseaddr(sender)[1].lower() or None,
    }


def _google_error(resp: httpx.Response) -> tuple[str | None, str]:
    """(reason, message) from a Google API error body, without echoing anything we sent."""
    try:
        err = resp.json().get("error") or {}
    except ValueError:
        return None, resp.reason_phrase or f"HTTP {resp.status_code}"
    if isinstance(err, str):  # OAuth endpoints answer {"error": "invalid_grant", "error_description": "..."}
        return err, ""
    reason = None
    for item in err.get("errors") or ():
        reason = reason or item.get("reason")
    for item in err.get("details") or ():
        reason = reason or item.get("reason")
    return reason or err.get("status"), str(err.get("message") or "")[:300]


# --------------------------------------------------------------------------------------------------- the client
class _QuotaBucket:
    """Token bucket over Gmail quota units, so bursts stay under Google's per-user-per-minute limit."""

    def __init__(self, units_per_minute: float, *, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self.capacity = units_per_minute
        self.rate = units_per_minute / 60.0
        self.tokens = units_per_minute
        self._clock = clock
        self._sleep = sleep
        self.updated = clock()

    def take(self, units: float) -> None:
        now = self._clock()
        self.tokens = min(self.capacity, self.tokens + max(0.0, now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < units:
            wait = (units - self.tokens) / self.rate
            self._sleep(wait)
            self.tokens = units
            self.updated = now + wait
        self.tokens -= units


class GmailClient:
    """Gmail REST client authorised by a refresh token (settings.gmail_client_id / _secret / _refresh_token).

    * Access tokens are refreshed on demand and cached until a minute before they expire. A 401 triggers one refresh.
    * Requests are paced by a quota-unit token bucket, and sends are at least MIN_SEND_INTERVAL_S apart.
    * Reads (list/get) retry 429, rate-limit 403, 5xx and network errors with exponential backoff.
    * Sends retry only when Google provably did not take the message (429, rate-limit 403, connection refused).
      A 5xx or a timeout during a send raises GmailSendUnknown instead of retrying, so nothing is sent twice.
    """

    real = True          # real side effects: the live switches apply (CONTRACTS §12)

    def __init__(self, settings: Settings, *, http: httpx.Client | None = None, max_retries: int = 3,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        if not settings.gmail_configured:
            raise GmailNotConfigured(
                "Gmail is not configured: set GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN in .env "
                "(run scripts/gmail_oauth.py once). For offline runs use FakeGmail().")
        self._client_id = settings.gmail_client_id or ""
        self._client_secret = settings.gmail_client_secret or ""
        self._refresh_token = settings.gmail_refresh_token or ""
        self.sender = settings.sender_email
        self.max_retries = max(0, max_retries)
        self._sleep = sleep
        self._clock = clock
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0),
                                          headers={"User-Agent": settings.user_agent})
        self._token: str | None = None
        self._token_expiry = 0.0
        self._bucket = _QuotaBucket(QUOTA_PER_MINUTE, clock=clock, sleep=sleep)
        self._last_send: float | None = None

    def __repr__(self) -> str:  # never show credentials
        return f"GmailClient(sender={self.sender!r})"

    def __enter__(self) -> GmailClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the HTTP connection pool if this client created it."""
        if self._owns_http:
            self._http.close()

    # -- public API (CONTRACTS §4)
    def send(self, to: str, subject: str, body: str, *, thread_id: str | None = None,
             in_reply_to: str | None = None) -> dict[str, str]:
        """Send one plain-text email. Returns {"id", "threadId"} of the sent message."""
        payload: dict[str, Any] = {"raw": encode_raw(build_mime(to=to, subject=subject, body=body, sender=self.sender,
                                                                  in_reply_to=in_reply_to))}
        if thread_id:
            payload["threadId"] = thread_id
        data = self._request("POST", "/messages/send", op="send", json=payload)
        if not data.get("id"):
            raise GmailSendUnknown("Gmail accepted the send but returned no message id; check Gmail > Sent")
        return {"id": data["id"], "threadId": data.get("threadId") or thread_id or data["id"]}

    def list_ids(self, query: str, max_results: int = 50) -> list[str]:
        """Ids of messages matching a Gmail search query (newest first), following nextPageToken."""
        ids: list[str] = []
        page_token: str | None = None
        while len(ids) < max_results:
            params: dict[str, Any] = {"q": query, "maxResults": min(500, max_results - len(ids))}
            if page_token:
                params["pageToken"] = page_token
            data = self._request("GET", "/messages", op="list", params=params)
            ids.extend(m["id"] for m in data.get("messages") or () if m.get("id"))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return ids[:max_results]

    def get(self, message_id: str) -> dict[str, Any]:
        """One message (format=full) parsed into the contract dict, with multipart bodies reduced to text."""
        if not message_id:
            raise GmailError("message id is empty")
        data = self._request("GET", f"/messages/{quote(message_id, safe='')}", op="get", params={"format": "full"})
        return parse_message(data)

    # -- internals
    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        delay = min(2.0 ** attempt + random.random(), MAX_BACKOFF_S)
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, float(retry_after))
        self._sleep(delay)

    def _access_token(self) -> str:
        if self._token and self._clock() < self._token_expiry - 60:
            return self._token
        form = {"client_id": self._client_id, "client_secret": self._client_secret,
                "refresh_token": self._refresh_token, "grant_type": "refresh_token"}
        resp: httpx.Response | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._http.post(TOKEN_URL, data=form)
            except httpx.TransportError as exc:
                if attempt < self.max_retries:
                    self._backoff(attempt, None)
                    continue
                raise GmailError(f"could not reach Google's token endpoint ({type(exc).__name__})") from exc
            if (resp.status_code >= 500 or resp.status_code == 429) and attempt < self.max_retries:
                self._backoff(attempt, resp.headers.get("Retry-After"))
                continue
            break
        assert resp is not None
        if not resp.is_success:
            reason, message = _google_error(resp)
            try:
                description = str(resp.json().get("error_description") or message)[:200]
            except ValueError:
                description = message
            hint = ""
            if reason == "invalid_grant":
                hint = (" Re-run scripts/gmail_oauth.py for a new refresh token. While the OAuth app is in 'Testing',"
                        " Google expires refresh tokens after 7 days.")
            elif reason in ("invalid_client", "unauthorized_client"):
                hint = " Check GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET (a Desktop-app OAuth client)."
            raise GmailAuthError(f"Google refused the Gmail refresh token ({resp.status_code} {reason}: "
                                 f"{description}).{hint}", status=resp.status_code, reason=reason)
        body = resp.json()
        token = body.get("access_token")
        if not token:
            raise GmailAuthError("Google's token response had no access_token", status=resp.status_code)
        self._token = str(token)
        self._token_expiry = self._clock() + float(body.get("expires_in") or 3600)
        return self._token

    def _pace_send(self) -> None:
        if self._last_send is not None:
            wait = MIN_SEND_INTERVAL_S - (self._clock() - self._last_send)
            if wait > 0:
                self._sleep(wait)
        self._last_send = self._clock()

    def _request(self, method: str, path: str, *, op: str, params: Mapping[str, Any] | None = None,
                 json: Mapping[str, Any] | None = None) -> dict[str, Any]:
        attempt = 0
        refreshed = False
        while True:
            self._bucket.take(QUOTA_UNITS[op])
            token = self._access_token()
            if op == "send":
                self._pace_send()
            try:
                resp = self._http.request(method, GMAIL_API + path, params=params, json=json,
                                          headers={"Authorization": f"Bearer {token}"})
            except httpx.TransportError as exc:
                never_arrived = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                if op == "send" and not never_arrived:
                    raise GmailSendUnknown(f"no answer from Gmail during send ({type(exc).__name__}); it may have "
                                           "been sent. Check Gmail > Sent before re-approving.") from exc
                if attempt < self.max_retries:
                    self._backoff(attempt, None)
                    attempt += 1
                    continue
                raise GmailError(f"Gmail {op} failed: network error ({type(exc).__name__})") from exc
            status = resp.status_code
            if status == 401 and not refreshed:
                self._token = None
                refreshed = True
                continue
            if resp.is_success:
                return resp.json() if resp.content else {}
            reason, message = _google_error(resp)
            rate_limited = status == 429 or (status == 403 and reason in _RATE_REASONS)
            retry_after = resp.headers.get("Retry-After")
            too_long = False
            if retry_after:
                try:
                    too_long = float(retry_after) > MAX_BACKOFF_S
                except ValueError:
                    too_long = False
            if rate_limited:
                if attempt < self.max_retries and not too_long:
                    self._backoff(attempt, retry_after)
                    attempt += 1
                    continue
                raise GmailRateLimited(f"Gmail rate limit on {op} ({status} {reason or ''}): {message}".strip(),
                                       status=status, reason=reason)
            if status == 403 and reason == "dailyLimitExceeded":
                raise GmailRateLimited(f"Gmail daily API quota exhausted: {message}", status=status, reason=reason)
            if status >= 500:
                if op == "send":
                    raise GmailSendUnknown(f"Gmail answered {status} to a send; it may or may not have been sent. "
                                           "Check Gmail > Sent before re-approving.", status=status, reason=reason)
                if attempt < self.max_retries:
                    self._backoff(attempt, retry_after)
                    attempt += 1
                    continue
            if status == 401:
                raise GmailAuthError("Gmail rejected a freshly refreshed access token (401). Re-run "
                                     "scripts/gmail_oauth.py.", status=status, reason=reason)
            if status == 403 and reason in _SCOPE_REASONS:
                if op == "send":
                    raise GmailAuthError("the Gmail token is read-only (no gmail.send scope), so nothing was sent. "
                                         "To add the send scope, run `python -I scripts/gmail_oauth.py` without "
                                         "--readonly, allow both 'send' and 'read' access, and replace "
                                         "GMAIL_REFRESH_TOKEN with the new token", status=status, reason=reason)
                raise GmailAuthError("the Gmail token lacks the gmail.readonly scope; re-run scripts/gmail_oauth.py "
                                     "and allow read access", status=status, reason=reason)
            raise GmailError(f"Gmail {op} failed: {status} {reason or ''} {message}".strip(), status=status,
                             reason=reason)


# ------------------------------------------------------------------------------------------------- the fake
CANNED_REPLIES: dict[str, str] = {
    "interested": ("Hi,\n\nThanks for reaching out, and for the idea. It is close to what we are working on. "
                   "Could you do a 20-minute call this week? Thursday or Friday afternoon IST works for me.\n\n"
                   "Best,\n{name}"),
    "not_now": ("Hi,\n\nThanks for the note. We are not hiring for this right now, but I'll keep your details "
                "and get back to you if that changes next quarter.\n\nRegards,\n{name}"),
    "referral": ("Hi,\n\nThanks! I'm not the right person for this, but I've copied Priya, who leads the team "
                 "hiring for the role.\n\n{name}"),
    "rejection": ("Hello,\n\nThank you for your interest. We have decided not to move forward at this time and "
                  "wish you the best in your search.\n\n{name}"),
    "auto_reply": "I'm out of the office until Monday with limited access to email. I'll reply when I'm back.",
}


@dataclass(frozen=True)
class ScriptedReply:
    """A canned reply that FakeGmail delivers into the same thread after a scripted recipient is emailed."""

    body: str
    delay_hours: float = 0.0         # visible to list_ids/get only once the fake's clock passes sent time + delay
    subject: str | None = None       # default: "Re: <sent subject>"
    from_addr: str | None = None     # default: the recipient that was emailed


def _canned(text: str) -> str:
    """A CANNED_REPLIES body for keys like 'interested' / 'not now' / 'Not-Now'; any other text is used as is."""
    return CANNED_REPLIES.get(text.strip().lower().replace(" ", "_").replace("-", "_"), text)


def _coerce_reply(item: Any) -> ScriptedReply:
    if isinstance(item, ScriptedReply):
        return item
    if isinstance(item, str):
        return ScriptedReply(body=_canned(item))
    if isinstance(item, Mapping):
        fields = dict(item)
        fields["body"] = _canned(str(fields.get("body", "")))
        return ScriptedReply(**fields)
    raise TypeError(f"FakeGmail script items must be str, ScriptedReply, dict or None, not {type(item).__name__}")


class FakeGmail:
    """In-memory Gmail mailbox with the GmailClient interface, for tests and the offline demo.

    `script` decides who answers:
      * a list: item i answers the i-th distinct recipient emailed. Use None for "no reply".
            FakeGmail(script=["interested", "not_now"])   # 1st recipient is interested, 2nd says not now
      * a dict: recipient address to reply, "*" for everyone else.
            FakeGmail(script={"ana@acme.example": "interested", "*": None})
    An item is a key of CANNED_REPLIES ("interested", "not_now" or "not now", "referral", "rejection",
    "auto_reply"), a literal body string, a ScriptedReply, or a dict of ScriptedReply fields. Each recipient gets
    at most one scripted reply.

    Other helpers: `deliver()` puts any inbound mail (job alerts, replies) in the mailbox. `fail_next(exc)` makes the
    next send raise. `sent` lists outbound messages. `clock` (a callable returning an aware datetime) controls
    message dates and when delayed replies become visible.

    `list_ids` supports the common Gmail search operators: in:/label: (inbox, sent, unread, anywhere), is:unread/read,
    from:, to: (incl. "me"), subject:, newer_than:/older_than: (Nd, Nm, Ny, Nh), after:/before: (YYYY/MM/DD or epoch
    seconds), rfc822msgid:, quoted phrases, bare words and "-" negation. Other operators are ignored (match all);
    `{a b}` groups (Gmail's OR, also as `from:{a b}`) are supported; OR / () groups raise ValueError.
    The fake has no real side effects, so `send_approved` ignores the live switches for it (`real = False`).
    """
    real = False

    def __init__(self, script: Sequence[Any] | Mapping[str, Any] | None = None, *, me: str = "me@example.com",
                 clock: Callable[[], datetime] | None = None) -> None:
        if isinstance(script, (str, bytes)):
            raise TypeError("FakeGmail script must be a list or a dict, not a string")
        self.me = me
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._script_list: list[Any] | None = list(script) if isinstance(script, Sequence) else None
        self._script_map: dict[str, Any] | None = (
            {str(k).lower(): v for k, v in script.items()} if isinstance(script, Mapping) else None)
        self._messages: dict[str, dict[str, Any]] = {}
        self._threads: set[str] = set()
        self._seq = 0
        self._recipients: list[str] = []
        self._answered: set[str] = set()
        self._failures: list[BaseException] = []
        self.sent: list[dict[str, Any]] = []

    # -- public API (CONTRACTS §4)
    def send(self, to: str, subject: str, body: str, *, thread_id: str | None = None,
             in_reply_to: str | None = None) -> dict[str, str]:
        """Store an outbound message and maybe schedule a scripted reply. Validates like GmailClient."""
        if self._failures:
            raise self._failures.pop(0)
        build_mime(to=to, subject=subject, body=body, sender=self.me, in_reply_to=in_reply_to)
        if thread_id is not None and thread_id not in self._threads:
            raise GmailError(f"Requested entity was not found (thread {thread_id})", status=404, reason="notFound")
        msg = self._add(sender=self.me, to=to.strip(), subject=subject, body=body, thread_id=thread_id,
                        in_reply_to=in_reply_to, date=self._now(), labels=("SENT",))
        self.sent.append(self._public(msg))
        self._maybe_reply(msg)
        return {"id": msg["id"], "threadId": msg["threadId"]}

    def list_ids(self, query: str, max_results: int = 50) -> list[str]:
        """Ids of visible messages matching `query`, newest first."""
        now = self._now()
        tests = _parse_query(query, now=now, me=self.me)
        hits = [m for m in self._messages.values() if m["_dt"] <= now and all(t(m) for t in tests)]
        hits.sort(key=lambda m: (m["_dt"], m["_seq"]), reverse=True)
        return [m["id"] for m in hits[:max(0, max_results)]]

    def get(self, message_id: str) -> dict[str, Any]:
        """The stored message in the contract shape, or GmailError(404) if unknown or not yet delivered."""
        msg = self._messages.get(message_id)
        if msg is None or msg["_dt"] > self._now():
            raise GmailError(f"Requested entity was not found (message {message_id})", status=404, reason="notFound")
        return self._public(msg)

    # -- test and demo helpers
    def deliver(self, *, from_addr: str, subject: str, body: str, to: str | None = None, thread_id: str | None = None,
                in_reply_to: str | None = None, date: datetime | None = None,
                labels: Sequence[str] = ("INBOX", "UNREAD")) -> dict[str, Any]:
        """Put an inbound message in the mailbox (for example a job-alert email) and return it in contract shape."""
        msg = self._add(sender=from_addr, to=to or self.me, subject=subject, body=body, thread_id=thread_id,
                        in_reply_to=in_reply_to, date=date or self._now(), labels=tuple(labels))
        return self._public(msg)

    def fail_next(self, exc: BaseException) -> None:
        """Make the next send() raise `exc` (queue several by calling this repeatedly)."""
        self._failures.append(exc)

    @property
    def messages(self) -> list[dict[str, Any]]:
        """Every message in the mailbox, delivered or scheduled, oldest first (contract shape)."""
        return [self._public(m) for m in sorted(self._messages.values(), key=lambda m: m["_seq"])]

    # -- internals
    def _now(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)

    def _add(self, *, sender: str, to: str, subject: str, body: str, thread_id: str | None, in_reply_to: str | None,
             date: datetime, labels: tuple[str, ...]) -> dict[str, Any]:
        self._seq += 1
        mid = f"fake-msg-{self._seq:04d}"
        tid = thread_id or f"fake-thr-{self._seq:04d}"
        self._threads.add(tid)
        date = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
        parent = _message_id(in_reply_to, "in_reply_to") if in_reply_to else None
        msg = {
            "id": mid, "threadId": tid, "from": sender, "to": to, "subject": subject or "", "date": _iso(date),
            "snippet": re.sub(r"\s+", " ", body or "").strip()[:160], "body": body or "",
            "in_reply_to": parent, "message_id_header": f"<{mid}@fakegmail.local>", "references": parent,
            "labelIds": list(labels), "from_email": parseaddr(sender)[1].lower() or None,
            "_dt": date, "_seq": self._seq,
        }
        self._messages[mid] = msg
        return msg

    @staticmethod
    def _public(msg: Mapping[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in msg.items() if not k.startswith("_")}
        out["labelIds"] = list(out["labelIds"])
        return out

    def _maybe_reply(self, sent: Mapping[str, Any]) -> None:
        rcpt = parseaddr(sent["to"])[1].lower()
        item: Any = None
        if self._script_list is not None:
            if rcpt in self._recipients:
                return
            self._recipients.append(rcpt)
            idx = len(self._recipients) - 1
            item = self._script_list[idx] if idx < len(self._script_list) else None
        elif self._script_map is not None:
            if rcpt in self._answered:
                return
            item = self._script_map.get(rcpt, self._script_map.get("*"))
        if item is None:
            return
        self._answered.add(rcpt)
        reply = _coerce_reply(item)
        name = rcpt.split("@")[0].split(".")[0].replace("_", " ").title() or "Team"
        self._add(sender=reply.from_addr or sent["to"], to=self.me,
                  subject=reply.subject or reply_subject(sent["subject"]) or "Re:",
                  body=reply.body.replace("{name}", name), thread_id=sent["threadId"],
                  in_reply_to=sent["message_id_header"], date=sent["_dt"] + timedelta(hours=reply.delay_hours),
                  labels=("INBOX", "UNREAD"))


_QUERY_TOKEN = re.compile(r'(-?)(?:([A-Za-z_][A-Za-z0-9_]*):("[^"]*"|\S+)|"([^"]*)"|(\S+))')
_AGE = re.compile(r"^(\d+)([dmyh])$", re.I)
_AGE_UNIT = {"d": timedelta(days=1), "m": timedelta(days=30), "y": timedelta(days=365), "h": timedelta(hours=1)}


def _query_date(value: str) -> datetime:
    if value.isdigit():
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    return datetime.strptime(value.replace("-", "/"), "%Y/%m/%d").replace(tzinfo=timezone.utc)


def _operator(op: str, value: str, *, now: datetime, me: str) -> Callable[[Mapping[str, Any]], bool] | None:
    v = value.lower()
    if op in ("in", "label", "is"):
        mapping = {"inbox": "INBOX", "sent": "SENT", "unread": "UNREAD", "starred": "STARRED",
                   "important": "IMPORTANT", "spam": "SPAM", "trash": "TRASH"}
        if v in ("anywhere", "all"):
            return lambda m: True
        if v == "read":
            return lambda m: "UNREAD" not in m["labelIds"]
        label = mapping.get(v, value.upper())
        return lambda m: label in m["labelIds"]
    if op == "from":
        if v == "me":
            return lambda m: "SENT" in m["labelIds"]
        return lambda m: v in str(m["from"]).lower()
    if op == "to":
        if v == "me":
            return lambda m: me.lower() in str(m["to"]).lower()
        return lambda m: v in str(m["to"]).lower()
    if op == "subject":
        return lambda m: v in str(m["subject"]).lower()
    if op in ("newer_than", "older_than"):
        match = _AGE.match(v)
        if not match:
            raise ValueError(f"FakeGmail query: bad {op} value {value!r} (use e.g. 7d, 2m, 1y)")
        cutoff = now - int(match.group(1)) * _AGE_UNIT[match.group(2).lower()]
        return (lambda m: m["_dt"] >= cutoff) if op == "newer_than" else (lambda m: m["_dt"] < cutoff)
    if op in ("after", "before"):
        try:
            edge = _query_date(value)
        except ValueError as exc:
            raise ValueError(f"FakeGmail query: bad {op} date {value!r} (use YYYY/MM/DD)") from exc
        return (lambda m: m["_dt"] >= edge) if op == "after" else (lambda m: m["_dt"] < edge)
    if op == "rfc822msgid":
        wanted = value.strip("<>").lower()
        return lambda m: str(m["message_id_header"]).strip("<>").lower() == wanted
    log.debug("FakeGmail ignores query operator %s:", op)
    return None


def _text_test(needle: str) -> Callable[[Mapping[str, Any]], bool]:
    needle = needle.lower()
    return lambda m: needle in " ".join(str(m[k]) for k in ("subject", "body", "from", "to")).lower()


def _negate(test: Callable[[Mapping[str, Any]], bool]) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: not test(m)


_QUERY_GROUP = re.compile(r'(?<!\S)(-?)(?:([A-Za-z_][A-Za-z0-9_]*):)?\{([^{}]*)\}')


def _any_of(tests: list[Callable[[Mapping[str, Any]], bool]]) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: any(t(m) for t in tests)


def _parse_group(op: str | None, inner: str, *, now: datetime, me: str) -> Callable[[Mapping[str, Any]], bool] | None:
    """`{a b}` = a OR b (Gmail); `from:{a b}` = from:a OR from:b. Unknown operators inside are ignored."""
    if op:
        terms = [m.group(1) if m.group(1) is not None else m.group(2)
                 for m in re.finditer(r'"([^"]*)"|(\S+)', inner)]
        tests = [t for t in (_operator(op.lower(), term, now=now, me=me) for term in terms) if t is not None]
    else:
        tests = _parse_query(inner, now=now, me=me)
    return _any_of(tests) if tests else None


def _parse_query(query: str, *, now: datetime, me: str) -> list[Callable[[Mapping[str, Any]], bool]]:
    tests: list[Callable[[Mapping[str, Any]], bool]] = []
    for group in _QUERY_GROUP.finditer(query or ""):
        neg, op, inner = group.groups()
        test = _parse_group(op, inner, now=now, me=me)
        if test is not None:
            tests.append(_negate(test) if neg else test)
    query = _QUERY_GROUP.sub(" ", query or "")
    for match in _QUERY_TOKEN.finditer(query or ""):
        neg, op, value, phrase, word = match.groups()
        test: Callable[[Mapping[str, Any]], bool] | None
        if op:
            test = _operator(op.lower(), value.strip('"'), now=now, me=me)
        else:
            text = phrase if phrase is not None else word
            if text in ("OR", "AND") or text[:1] in ("{", "("):
                raise ValueError(f"FakeGmail query does not support {text!r} groups: {query!r}")
            test = _text_test(text)
        if test is None:
            continue
        tests.append(_negate(test) if neg else test)
    return tests


def open_gmail(settings: Settings, *, offline: bool = False) -> GmailLike:
    """FakeGmail() when offline, else GmailClient(settings). Never falls back silently to the fake."""
    return FakeGmail(me=settings.sender_email or "me@example.com") if offline else GmailClient(settings)


# ------------------------------------------------------------------------------------------ sending approved mail
THREADED_KINDS = frozenset({"followup1", "followup2", "reply"})
SHAREABLE_ARTIFACT_STATUSES = ("proposed", "chosen", "scaffolded", "built")
CLAIM_PREFIX = "sending:"
STALE_CLAIM = timedelta(minutes=15)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_FIXED_ZONES: dict[str, tzinfo] = {
    "Asia/Kolkata": timezone(timedelta(hours=5, minutes=30), "IST"),
    "Asia/Calcutta": timezone(timedelta(hours=5, minutes=30), "IST"),
    "UTC": timezone.utc,
    "Etc/UTC": timezone.utc,
}


def _zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        if name in _FIXED_ZONES:  # Windows without the tzdata package; these zones have no DST
            return _FIXED_ZONES[name]
        raise ValueError(f"unknown timezone {name!r} (on Windows, pip install tzdata)") from exc


def _parse_hhmm(value: Any, field: str) -> dtime:
    match = re.match(r"^(\d{1,2}):(\d{2})$", str(value).strip())
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise ValueError(f"settings.quiet_hours.{field} must be 'HH:MM' (24-hour), got {value!r}")
    return dtime(int(match.group(1)), int(match.group(2)))


def _parse_ts(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp (or datetime) into an aware UTC datetime. Naive values are taken as UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip().replace(" ", "T", 1)
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


@dataclass(frozen=True)
class SendPolicy:
    """The effective limits: the stricter daily cap of config and the settings row, and the quiet window."""

    cap: int
    quiet_start: dtime
    quiet_end: dtime
    tz_name: str
    tz: tzinfo

    def is_quiet(self, now: datetime) -> bool:
        """True if `now` falls in the owner's quiet window. The window may wrap past midnight; start == end: never."""
        local = now.astimezone(self.tz).time().replace(tzinfo=None)
        if self.quiet_start == self.quiet_end:
            return False
        if self.quiet_start < self.quiet_end:
            return self.quiet_start <= local < self.quiet_end
        return local >= self.quiet_start or local < self.quiet_end

    def day_start(self, now: datetime) -> datetime:
        """Midnight that began the owner's current local day, as a UTC datetime."""
        local = now.astimezone(self.tz)
        return datetime(local.year, local.month, local.day, tzinfo=self.tz).astimezone(timezone.utc)

    def describe_quiet(self) -> str:
        return f"{self.quiet_start:%H:%M}-{self.quiet_end:%H:%M} {self.tz_name}"


def load_send_policy(store: Store, settings: Settings) -> SendPolicy:
    """Cap = min(settings.caps.send_per_day, settings row daily_send_cap). Quiet hours come from the settings row
    (default 21:00-08:00), in quiet_hours.tz or else settings.timezone."""
    rows = store.select("settings", limit=1)
    row = rows[0] if rows else {}
    cap = int(settings.caps.send_per_day)
    if row.get("daily_send_cap") is not None:
        cap = min(cap, int(row["daily_send_cap"]))
    quiet = row.get("quiet_hours") or {}
    if not isinstance(quiet, Mapping):
        raise ValueError('settings.quiet_hours must be an object like {"start": "21:00", "end": "08:00"}')
    tz_name = str(quiet.get("tz") or settings.timezone)
    return SendPolicy(cap=max(cap, 0), quiet_start=_parse_hhmm(quiet.get("start", "21:00"), "start"),
                      quiet_end=_parse_hhmm(quiet.get("end", "08:00"), "end"), tz_name=tz_name, tz=_zone(tz_name))


def count_sent_today(store: Store, policy: SendPolicy, now: datetime) -> int:
    """Emails sent since local midnight, plus rows another run is sending right now (they count against the cap)."""
    start = policy.day_start(now)
    rows = store.select("outreach", {"status": "sent", "sent_at": ("gte", _iso(start - timedelta(days=1)))})
    sent = sum(1 for r in rows if (_parse_ts(r.get("sent_at")) or _EPOCH) >= start)
    in_flight = store.count("outreach", {"status": "approved", "error": ("ilike", CLAIM_PREFIX + "%")})
    return sent + in_flight


def _row_problem(row: Mapping[str, Any]) -> str | None:
    """Why an approved row can never be sent as it is (it becomes 'failed'), or None."""
    to = str(row.get("to_email") or "").strip()
    if not to:
        return "to_email is empty"
    try:
        normalize_address(to)
    except InvalidMessage as exc:
        return f"to_email: {exc}"
    if not str(row.get("body") or "").strip():
        return "body is empty"
    subject = str(row.get("subject") or "")
    if "\r" in subject or "\n" in subject:
        return "subject contains a line break"
    if not subject.strip() and row.get("kind") not in THREADED_KINDS:
        return "subject is empty"
    return None


def _claim_time(error: Any) -> datetime | None:
    """When a 'sending:<run> at <iso>' claim marker was written, or None if `error` is not a claim."""
    text = str(error or "")
    if not text.startswith(CLAIM_PREFIX):
        return None
    return _parse_ts(text.rpartition(" at ")[2]) or _EPOCH


def _eq_or_null(value: Any) -> Any:
    return ("is", None) if value is None else value


def _log_event(store: Store, type_: str, *, company_id: int | None, job_id: int | None, **payload: Any) -> None:
    """jobpilot.events.log (core) when it exists; else the same row written directly."""
    core_events: Any
    try:
        core_events = importlib.import_module(".events", __package__ or "jobpilot")
    except ImportError:
        core_events = None
    if core_events is not None and hasattr(core_events, "log"):
        core_events.log(store, type_, company_id=company_id, job_id=job_id, **payload)
        return
    store.insert("events", [{"type": type_, "company_id": company_id, "job_id": job_id, "payload": payload,
                             "created_at": _iso(datetime.now(timezone.utc))}])


class ThreadingError(GmailError):
    """A follow-up or reply has no earlier message to thread onto."""


TEST_SEND_MARK = "test: sent to self"          # outreach.error of a row delivered to SENDER_EMAIL (CONTRACTS §12)


def test_subject(original_to: str, subject: str) -> str:
    """'[TEST → ana@acme.example] Idea for Acme' (the prefix of a send_to_self delivery)."""
    return f"[TEST \u2192 {original_to}] {subject}"


def is_real(gmail: Any) -> bool:
    """Whether a client has real side effects (GmailClient, or any client that does not say otherwise)."""
    return gmail is None or bool(getattr(gmail, "real", True))


@dataclass(frozen=True)
class ThreadContext:
    """Where a threaded email goes: the Gmail thread, the Message-ID it answers, and that message's subject."""

    thread_id: str
    in_reply_to: str
    subject: str


class _Sender:
    """One `send_approved` run: claims rows, sends them, records results. Not reused across runs."""

    def __init__(self, store: Store, settings: Settings, policy: SendPolicy, gmail: GmailLike | None,
                 clock: Callable[[], datetime], *, to_self: str | None = None) -> None:
        self.store = store
        self.settings = settings
        self.policy = policy
        self.clock = clock
        self._gmail = gmail
        self._owned: GmailClient | None = None
        self.run_id = uuid.uuid4().hex[:12]
        self.stop_reason: str | None = None
        self.to_self = to_self          # send_to_self: every email goes to this address (real client only)
        self.real = is_real(gmail)

    def client(self) -> GmailLike:
        if self._gmail is None:
            self._owned = GmailClient(self.settings)
            self._gmail = self._owned
        return self._gmail

    def close(self) -> None:
        if self._owned is not None:
            self._owned.close()

    # -- one row
    def process(self, row: Row, result: dict[str, Any]) -> None:
        rid = row["id"]
        if self.stop_reason:
            result["skipped"].append({"id": rid, "reason": self.stop_reason})
            return
        now = self.clock()
        claimed_at = _claim_time(row.get("error"))
        if claimed_at is not None:
            if now - claimed_at < STALE_CLAIM:
                result["skipped"].append({"id": rid, "reason": "another run is sending this row right now"})
                return
            self.fail(row, f"interrupted: a send attempt started at {_iso(claimed_at)} never recorded its result. "
                           "Check Gmail > Sent and re-approve only if it was not sent.", result)
            return
        scheduled = _parse_ts(row.get("scheduled_for"))
        if scheduled is not None and scheduled > now:
            result["skipped"].append({"id": rid, "reason": f"scheduled for {_iso(scheduled)}"})
            return
        problem = _row_problem(row)
        if problem:
            self.fail(row, problem, result)
            return
        allowed, why = _recipients().can_email(self.store, self.settings, to_email=str(row["to_email"]).strip(),
                                               contact_id=row.get("contact_id"))
        if not allowed:
            self.fail(row, f"recipient not allowed ({why}): only verified addresses or people who wrote to you are "
                           "emailed (constitution §3.1)", result)
            return
        sent_today = count_sent_today(self.store, self.policy, now)
        if sent_today >= self.policy.cap:
            result["skipped"].append(
                {"id": rid, "reason": f"daily cap reached ({sent_today}/{self.policy.cap} sent today)"})
            return
        gmail = self.client()
        try:
            ctx = self.thread_context(row, gmail)
        except GmailRateLimited as exc:
            self.stop(row, result, exc)
            return
        except GmailAuthError:
            raise
        except GmailError as exc:
            self.fail(row, f"threading: {exc}", result)
            return
        subject = str(row.get("subject") or "").strip()
        if ctx is not None and not subject:
            subject = reply_subject(ctx.subject)
        if not subject:
            self.fail(row, "subject is empty and the earlier message has no subject", result)
            return
        marker = self.claim(row, now)
        if marker is None:
            result["skipped"].append({"id": rid, "reason": "the row changed while sending started; not sent"})
            return
        to = str(row["to_email"]).strip()
        deliver_to, send_subject = (self.to_self, test_subject(to, subject)) if self.to_self else (to, subject)
        try:
            res = gmail.send(deliver_to, send_subject, str(row["body"]),
                             thread_id=ctx.thread_id if ctx else None, in_reply_to=ctx.in_reply_to if ctx else None)
        except GmailAuthError:
            self.release(row, marker)
            raise
        except GmailRateLimited as exc:
            self.release(row, marker)
            self.stop(row, result, exc)
            return
        except GmailError as exc:
            self.fail(row, str(exc) or type(exc).__name__, result, expect=marker)
            return
        self.record_sent(row, res, subject, ctx, gmail, result)

    def stop(self, row: Row, result: dict[str, Any], exc: GmailError) -> None:
        self.stop_reason = f"Gmail rate limit, try again later ({exc})"
        result["skipped"].append({"id": row["id"], "reason": self.stop_reason})

    def claim(self, row: Row, now: datetime) -> str | None:
        """Compare-and-set the error column to a claim marker, so two senders never send the same row."""
        marker = f"{CLAIM_PREFIX}{self.run_id} at {_iso(now)}"
        updated = self.store.update("outreach", {"id": row["id"], "status": "approved",
                                                 "error": _eq_or_null(row.get("error"))}, {"error": marker})
        return marker if updated else None

    def release(self, row: Row, marker: str) -> None:
        self.store.update("outreach", {"id": row["id"], "status": "approved", "error": marker},
                          {"error": row.get("error")})

    def fail(self, row: Row, error: str, result: dict[str, Any], *, expect: str | None = None) -> None:
        """Mark the row failed (only if nobody else changed it) and log an 'error' event."""
        error = error[:500]
        current = expect if expect is not None else row.get("error")
        updated = self.store.update("outreach", {"id": row["id"], "status": "approved", "error": _eq_or_null(current)},
                                    {"status": "failed", "error": error, "updated_at": _iso(self.clock())})
        if not updated:
            result["skipped"].append({"id": row["id"], "reason": "the row changed during the run; left as is"})
            return
        result["failed"].append({"id": row["id"], "error": error})
        _log_event(self.store, "error", company_id=row.get("company_id"), job_id=row.get("job_id"),
                   stage="send", outreach_id=row["id"], error=error, via="cli")
        log.warning("outreach %s failed: %s", row["id"], error)

    def thread_context(self, row: Row, gmail: GmailLike) -> ThreadContext | None:
        """Threading for follow-ups and replies (required), or for any row that already carries gmail_thread_id."""
        kind = row.get("kind")
        thread_id = row.get("gmail_thread_id")
        if kind not in THREADED_KINDS and not thread_id:
            return None
        previous: Row | None = None
        if not thread_id:
            previous = self.previous_outreach(row)
            if previous is None:
                raise ThreadingError(f"no earlier sent email to this recipient to thread this {kind} onto")
            thread_id = previous["gmail_thread_id"]
        if self.real and not self.to_self and self.store.count(
                "outreach", {"gmail_thread_id": str(thread_id), "status": "sent", "error": TEST_SEND_MARK}):
            raise ThreadingError("the earlier email in this conversation was a test sent to yourself "
                                 "(send_to_self), so the recipient never got it; send a new initial email instead")
        parent_id = self.latest_message_id(str(thread_id)) or (previous or {}).get("gmail_message_id")
        if not parent_id:
            raise ThreadingError(f"no known message in Gmail thread {thread_id}")
        parent = gmail.get(str(parent_id))
        header = parent.get("message_id_header")
        if not header:
            raise ThreadingError(f"Gmail message {parent_id} has no Message-ID header")
        return ThreadContext(thread_id=str(parent.get("threadId") or thread_id), in_reply_to=str(header),
                             subject=str(parent.get("subject") or ""))

    def previous_outreach(self, row: Row) -> Row | None:
        where: dict[str, Any] = {"status": "sent", "gmail_thread_id": ("not_null", True)}
        if row.get("company_id") is not None:
            where["company_id"] = row["company_id"]
        to = str(row.get("to_email") or "").strip().lower()
        for cand in self.store.select("outreach", where, order="sent_at", desc=True, limit=100):
            if cand.get("id") != row.get("id") and str(cand.get("to_email") or "").strip().lower() == to:
                return cand
        return None

    def latest_message_id(self, thread_id: str) -> str | None:
        msgs = [m for m in self.store.select("messages", {"gmail_thread_id": thread_id}) if m.get("gmail_message_id")]
        if not msgs:
            return None
        latest = max(msgs, key=lambda m: (_parse_ts(m.get("received_at")) or _parse_ts(m.get("created_at"))
                                          or _EPOCH, m.get("id") or 0))
        return str(latest["gmail_message_id"])

    def record_sent(self, row: Row, res: Mapping[str, str], subject: str, ctx: ThreadContext | None,
                    gmail: GmailLike, result: dict[str, Any]) -> None:
        ts = _iso(self.clock())
        msg_id, thread_id = res["id"], res.get("threadId") or res["id"]
        to = str(row["to_email"]).strip()
        test = self.to_self is not None
        values: dict[str, Any] = {"status": "sent", "sent_at": ts, "gmail_message_id": msg_id,
                                  "gmail_thread_id": thread_id, "error": TEST_SEND_MARK if test else None,
                                  "updated_at": ts}
        if subject != str(row.get("subject") or ""):
            values["subject"] = subject
        self.store.update("outreach", {"id": row["id"]}, values)
        body = str(row["body"])
        self.store.upsert("messages", [{
            "outreach_id": row["id"], "company_id": row.get("company_id"), "contact_id": row.get("contact_id"),
            "direction": "out", "gmail_message_id": msg_id, "gmail_thread_id": thread_id,
            "from_addr": self.settings.sender_email or getattr(gmail, "me", None),
            "to_addr": self.to_self if test else to, "subject": test_subject(to, subject) if test else subject,
            "snippet": re.sub(r"\s+", " ", body).strip()[:200], "body": body,
            "received_at": ts, "classification": None, "handled": True, "created_at": ts}])
        extra: dict[str, Any] = {"test": True, "redirect": {"original_to": to, "delivered_to": self.to_self,
                                                            "reason": "send_to_self"}} if test else {}
        _log_event(self.store, "sent", company_id=row.get("company_id"), job_id=row.get("job_id"),
                   outreach_id=row["id"], kind=row.get("kind"), gmail_message_id=msg_id, gmail_thread_id=thread_id,
                   threaded=ctx is not None,
                   subject_matches_thread=(ctx is None or _normalize_subject(subject) == _normalize_subject(ctx.subject)),
                   artifact_id=row.get("artifact_id"), template_id=row.get("template_id"), hook=row.get("hook"),
                   via="cli", **extra)
        if row.get("artifact_id") is not None and not test:
            self.store.update("artifacts", {"id": row["artifact_id"], "status": ("in", list(SHAREABLE_ARTIFACT_STATUSES))},
                              {"status": "shared", "updated_at": ts})
        entry: dict[str, Any] = {"id": row["id"], "gmail_message_id": msg_id, "gmail_thread_id": thread_id}
        if test:
            entry.update(test=True, delivered_to=self.to_self)
        result["sent"].append(entry)
        log.info("sent outreach %s (gmail %s)%s", row["id"], msg_id, " to self (test)" if test else "")


def _recipients() -> Any:
    """`jobpilot.recipients` (the one who-may-receive-email rule, CONTRACTS §22)."""
    return importlib.import_module(".recipients", __package__ or "jobpilot")


def _live() -> Any:
    return importlib.import_module(".live", __package__ or "jobpilot")


def _coerce_now(now: datetime | str | None) -> datetime | None:
    if now is None:
        return None
    parsed = _parse_ts(now)
    if parsed is None:
        raise ValueError(f"now must be a datetime or an ISO-8601 string, got {now!r}")
    return parsed


def send_approved(store: Store, settings: Settings, *, gmail: GmailLike | None = None,
                  now: datetime | str | None = None, outreach_ids: Sequence[int] | None = None) -> dict[str, Any]:
    """Send every approved email outreach row (`jobpilot send`). Nothing else is ever sent.

    Rules, in order, per row (oldest id first):
      * only `status='approved'` and `channel='email'` (optionally only `outreach_ids`);
      * real client only (GmailClient; FakeGmail ignores them), the live switches of `jobpilot.live.switches`
        (CONTRACTS §12): `send_enabled=false` sends nothing and every row stays approved; `send_to_self=true`
        delivers each email to SENDER_EMAIL with the subject `[TEST → original@recipient] …` (refused when
        SENDER_EMAIL is not set), marks the row `sent` with `error='test: sent to self'`, records the redirect in
        the `sent` event and leaves artifacts as they are;
      * nothing at all during quiet hours (rows stay approved for the next run);
      * rows with `scheduled_for` in the future wait;
      * rows that can never be sent (no or bad to_email, empty body, no subject) become `failed`;
      * the recipient must pass `jobpilot.recipients.can_email` (a verified address, a proven source, someone who
        wrote to the owner, or the owner's own address), else the row becomes `failed` with the reason;
      * at most min(caps.send_per_day, settings.daily_send_cap) sends per local day (counting earlier runs and test
        sends);
      * `followup1`/`followup2`/`reply` are threaded onto the last message of the earlier conversation (threadId,
        In-Reply-To/References, "Re: <subject>" if the row has no subject). Without an earlier message they fail,
        and so do real follow-ups to a conversation whose earlier email was only a test sent to self;
      * each row is claimed with a compare-and-set before sending, so concurrent senders cannot double-send;
      * success: outreach -> sent (gmail ids, sent_at), a `messages` row (direction out), an `events` 'sent' row and
        the linked artifact -> shared. Gmail error: outreach -> failed with the error and an 'error' event.

    `gmail` defaults to GmailClient(settings), created only when something is due. `now` (datetime or ISO string)
    pins the clock for tests and the demo. GmailAuthError and GmailNotConfigured propagate; the current row is
    released, still approved.

    Returns {"sent": [{"id", "gmail_message_id", "gmail_thread_id"} (+ "test", "delivered_to")],
             "skipped": [{"id", "reason"}], "failed": [{"id", "error"}], "cap": int, "sent_today": int,
             "quiet_hours": bool, "live": {"real", "send_enabled", "send_to_self"}}.
    """
    fixed = _coerce_now(now)
    clock: Callable[[], datetime] = (lambda: fixed) if fixed is not None else (lambda: datetime.now(timezone.utc))
    start = clock()
    policy = load_send_policy(store, settings)
    real = is_real(gmail)
    switches = _live().switches(store, settings)
    result: dict[str, Any] = {"sent": [], "skipped": [], "failed": [], "cap": policy.cap, "sent_today": 0,
                              "quiet_hours": False,
                              "live": {"real": real, "send_enabled": bool(switches.get("send_enabled")),
                                       "send_to_self": bool(switches.get("send_to_self"))}}
    where: dict[str, Any] = {"status": "approved", "channel": "email"}
    wanted: list[int] | None = None
    if outreach_ids is not None:
        wanted = sorted({int(i) for i in outreach_ids})
        where["id"] = ("in", wanted)
    rows = store.select("outreach", where, order="id") if wanted != [] else []
    if wanted is not None:
        found = {r["id"] for r in rows}
        result["skipped"].extend({"id": i, "reason": "not an approved email outreach row"}
                                 for i in wanted if i not in found)
    result["sent_today"] = count_sent_today(store, policy, start)
    if not rows:
        return result
    to_self: str | None = None
    if real:
        refusal = None
        if not switches.get("send_enabled"):
            refusal = ("sending is off (live switch send_enabled=false; only the owner turns it on); the row stays "
                       "approved")
        elif switches.get("send_to_self"):
            try:
                to_self = normalize_address(settings.sender_email or "")
            except InvalidMessage:
                refusal = ("send_to_self is on but SENDER_EMAIL is not set to a valid address, so nothing was sent; "
                           "the row stays approved")
        if refusal:
            result["refused"] = refusal
            result["skipped"].extend({"id": r["id"], "reason": refusal} for r in rows)
            return result
    if policy.is_quiet(start):
        result["quiet_hours"] = True
        reason = f"quiet hours ({policy.describe_quiet()})"
        result["skipped"].extend({"id": r["id"], "reason": reason} for r in rows)
        return result
    sender = _Sender(store, settings, policy, gmail, clock, to_self=to_self)
    try:
        for row in rows:
            sender.process(row, result)
    finally:
        sender.close()
    result["sent_today"] = count_sent_today(store, policy, clock())
    return result


__all__ = [
    "CANNED_REPLIES", "FakeGmail", "GmailAuthError", "GmailClient", "GmailError", "GmailLike", "GmailNotConfigured",
    "GmailRateLimited", "GmailSendUnknown", "InvalidMessage", "READONLY_SCOPES", "SCOPES", "ScriptedReply",
    "SendPolicy", "TEST_SEND_MARK", "ThreadContext", "ThreadingError", "build_mime", "count_sent_today", "encode_raw",
    "extract_body", "html_to_text", "is_real", "load_send_policy", "normalize_address", "open_gmail", "parse_message",
    "reply_subject", "send_approved", "test_subject",
]
