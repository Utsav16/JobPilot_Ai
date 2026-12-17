"""One-time Gmail authorisation for JobPilot. It saves the client and a refresh token in your .env file.

Run it yourself, on your own laptop, signed in to the personal Google account that will send the emails. Do not
run it on a work machine or with a work account. Uses only the Python standard library:

    python -I scripts/gmail_oauth.py                          # reads GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET (.env)
    python -I scripts/gmail_oauth.py --readonly               # live-testing stage 1: read access only, no sending
    python -I scripts/gmail_oauth.py --client-file ~/Downloads/client_secret_XXXX.json
    python -I scripts/gmail_oauth.py --no-browser             # print the URL instead of opening a browser

Scopes: without flags the token gets gmail.readonly + gmail.send. With `--readonly` it gets gmail.readonly only, so
JobPilot can read and classify the inbox but Gmail itself refuses every send (docs/LIVE_TESTING.md, stage 1). When
you reach stage 2, run the script again without `--readonly` and replace GMAIL_REFRESH_TOKEN.

Before the first run, set up Google Cloud (https://console.cloud.google.com) with that personal account:
  1. Create a project, e.g. "jobpilot".
  2. APIs & Services > Library > "Gmail API" > Enable.
  3. Google Auth Platform (the OAuth consent screen):
       Branding: an app name and your email.
       Audience: User type "External", publishing status "Testing"; add your own Gmail address as a Test user.
       Data access: add the scopes .../auth/gmail.send and .../auth/gmail.readonly.
  4. Clients > Create client > Application type "Desktop app" > Create. Copy the client ID and secret, or download
     the JSON and pass it with --client-file.
  5. Download the client JSON (or put GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env), run this script with
     --client-file PATH, and approve the permissions it asks for in the browser. The script saves the client,
     GMAIL_REFRESH_TOKEN and SENDER_EMAIL into .env (git-ignored) without printing them; --print prints instead.

What the script does:
  * The OAuth 2.0 flow for installed apps with a loopback redirect, PKCE (S256) and a random `state`.
  * It briefly opens a local HTTP port on 127.0.0.1 (a random free port, reachable only from this computer) to
    receive Google's redirect. The port closes when the redirect arrives, or after --timeout seconds (default 300).
  * It exchanges the code for tokens and checks that every requested scope was granted (Google lets you untick
    them). Then it saves the client id/secret, GMAIL_REFRESH_TOKEN and SENDER_EMAIL into .env (only those lines
    change) and prints just their names; with --print it prints GMAIL_REFRESH_TOKEN=... instead and writes nothing.
    The access token is never printed or saved.

Good to know:
  * While the app is in "Testing", Google expires refresh tokens after 7 days. When `jobpilot send` or the Edge
    Function reports `invalid_grant`, run this script again and replace the old value everywhere it is stored
    (.env, `supabase secrets set`, GitHub secrets). Publishing the app ("In production") avoids the weekly expiry.
    An unverified app shows Google's "unverified app" warning and is limited to 100 users. See Google's
    "Unverified apps" help page before choosing.
  * Remove the access at any time at https://myaccount.google.com/permissions.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import html
import http.server
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
)
READONLY_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/gmail.readonly",)
REPO_ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = "JobPilot-oauth-helper/0.1"

PostForm = Callable[[str, Mapping[str, str]], dict[str, Any]]


class OAuthError(RuntimeError):
    """The authorisation did not complete. The message says what to do next."""


# ----------------------------------------------------------------------------------------------- pure helpers
def pkce_challenge(verifier: str) -> str:
    """S256 code challenge: base64url(SHA-256(verifier)) without padding (RFC 7636)."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def make_pkce() -> tuple[str, str]:
    """A fresh (code_verifier, code_challenge) pair. The verifier is 86 URL-safe characters (43-128 allowed)."""
    verifier = secrets.token_urlsafe(64)
    return verifier, pkce_challenge(verifier)


def build_auth_url(client_id: str, redirect_uri: str, code_challenge: str, state: str, *,
                   scopes: tuple[str, ...] = SCOPES, login_hint: str | None = None) -> str:
    """Google's authorization URL for the installed-app flow.

    prompt=consent makes Google issue a new refresh token even if you authorised before.
    """
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def parse_callback(path: str, expected_state: str) -> str | None:
    """The authorization code in a redirect request path.

    Returns None for requests that are not ours (wrong or missing state). Those are ignored, and we keep waiting.
    Raises OAuthError if Google reports an error for our state, or if our redirect carries no code.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
    state = (query.get("state") or [""])[0]
    if not secrets.compare_digest(state.encode("utf-8"), expected_state.encode("utf-8")):
        return None
    if "error" in query:
        raise OAuthError(f"Google returned error={query['error'][0]!s}. Run the script again and allow access "
                         "(you must be listed as a Test user on the OAuth consent screen).")
    code = (query.get("code") or [""])[0]
    if not code:
        raise OAuthError("the redirect had no authorization code")
    return code


def scopes_for(readonly: bool) -> tuple[str, ...]:
    """The scopes to request: gmail.readonly only with --readonly, else readonly + send."""
    return READONLY_SCOPES if readonly else SCOPES


def missing_scopes(granted: str, required: tuple[str, ...] = SCOPES) -> list[str]:
    """Required scopes that the token response's space-separated `scope` does not include."""
    have = set(granted.split())
    return [s for s in required if s not in have]


def load_client_file(path: Path) -> tuple[str, str]:
    """(client_id, client_secret) from the JSON that Google Cloud downloads for a Desktop-app client."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OAuthError(f"cannot read client file {path}: {exc}") from exc
    if "installed" not in data:
        kind = next(iter(data), "unknown")
        raise OAuthError(f"{path} is a {kind!r} client; create an OAuth client of type 'Desktop app'")
    info = data["installed"]
    if not info.get("client_id") or not info.get("client_secret"):
        raise OAuthError(f"{path} has no client_id/client_secret")
    return str(info["client_id"]), str(info["client_secret"])


def read_dotenv(path: Path) -> dict[str, str]:
    """KEY=value pairs from a .env file (same rules as jobpilot.config), without touching os.environ."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return out


# -------------------------------------------------------------------------------------------------- network
def post_form(url: str, form: Mapping[str, str]) -> dict[str, Any]:
    """POST an x-www-form-urlencoded body and return the JSON answer, including Google's error bodies."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(dict(form)).encode("ascii"), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except ValueError:
            raise OAuthError(f"token endpoint answered HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise OAuthError(f"cannot reach Google ({exc.reason})") from None


def exchange_code(*, client_id: str, client_secret: str, code: str, code_verifier: str, redirect_uri: str,
                  post: PostForm = post_form) -> dict[str, Any]:
    """Exchange the authorization code (plus PKCE verifier) for tokens. Requires a refresh_token in the answer."""
    tokens = post(TOKEN_URL, {"client_id": client_id, "client_secret": client_secret, "code": code,
                              "code_verifier": code_verifier, "redirect_uri": redirect_uri,
                              "grant_type": "authorization_code"})
    if tokens.get("error"):
        raise OAuthError(f"token exchange failed: {tokens['error']}: {tokens.get('error_description', '')}".strip())
    if not tokens.get("refresh_token"):
        raise OAuthError("Google returned no refresh_token. Remove the app at https://myaccount.google.com/permissions"
                         " and run the script again.")
    return tokens


def fetch_profile_email(access_token: str) -> str | None:
    """The Gmail address the token belongs to (users.getProfile), or None if that call fails."""
    req = urllib.request.Request(PROFILE_URL, headers={"Authorization": f"Bearer {access_token}",
                                                       "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8")).get("emailAddress")
    except (urllib.error.URLError, ValueError):
        return None


# ------------------------------------------------------------------------------------------ loopback receiver
class _LoopbackServer(http.server.HTTPServer):
    expected_state = ""
    code: str | None = None
    error: str | None = None


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    server: _LoopbackServer

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        if urllib.parse.urlsplit(self.path).path != "/":
            self._reply(404, "Not found.")
            return
        try:
            code = parse_callback(self.path, self.server.expected_state)
        except OAuthError as exc:
            self.server.error = str(exc)
            self._reply(400, f"JobPilot: authorisation failed. {exc}")
            return
        if code is None:
            self._reply(400, "This request did not come from the JobPilot sign-in; ignoring it.")
            return
        self.server.code = code
        self._reply(200, "JobPilot: Gmail access granted. You can close this tab and go back to the terminal.")

    def _reply(self, status: int, text: str) -> None:
        body = (f"<!doctype html><meta charset='utf-8'><title>JobPilot</title>"
                f"<p style='font:16px system-ui'>{html.escape(text)}</p>").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # keep the code out of the terminal
        return


def wait_for_code(expected_state: str, build_url: Callable[[str], str], open_url: Callable[[str], None], *,
                  timeout: float = 300.0) -> tuple[str, str]:
    """Listen on 127.0.0.1:<random port> until Google redirects back. Returns (code, redirect_uri)."""
    server = _LoopbackServer(("127.0.0.1", 0), _RedirectHandler)
    server.expected_state = expected_state
    server.timeout = 1.0
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        open_url(build_url(redirect_uri))
        deadline = time.monotonic() + timeout
        while server.code is None and server.error is None:
            if time.monotonic() > deadline:
                raise OAuthError(f"no redirect from Google within {int(timeout)} s; run the script again")
            server.handle_request()
    finally:
        server.server_close()
    if server.error:
        raise OAuthError(server.error)
    assert server.code is not None
    return server.code, redirect_uri


# ---------------------------------------------------------------------------------------------------- main
def resolve_client(client_file: str | None) -> tuple[str, str]:
    """Client id/secret from --client-file, the environment, .env, or (last) an interactive prompt."""
    if client_file:
        return load_client_file(Path(client_file).expanduser())
    dotenv = read_dotenv(REPO_ROOT / ".env")
    client_id = os.environ.get("GMAIL_CLIENT_ID") or dotenv.get("GMAIL_CLIENT_ID") or ""
    client_secret = os.environ.get("GMAIL_CLIENT_SECRET") or dotenv.get("GMAIL_CLIENT_SECRET") or ""
    if (not client_id or not client_secret) and not sys.stdin.isatty():
        raise OAuthError("no OAuth client found and no terminal to ask in. Download your Desktop-app client from "
                         "Google Cloud (Google Auth Platform > Clients > your client > Download JSON) and run again "
                         "with --client-file PATH, or put GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env")
    if not client_id:
        client_id = input("OAuth client ID (Desktop app): ").strip()
    if not client_secret:
        client_secret = getpass.getpass("OAuth client secret (input hidden): ").strip()
    if not client_id or not client_secret:
        raise OAuthError("a client ID and secret are required (see the setup steps at the top of this script)")
    return client_id, client_secret


def update_env_file(path: Path, values: dict[str, str]) -> list[str]:
    """Set KEY=value lines in a .env file (replacing active lines for those keys, appending the rest), keeping every
    other line as it was. Written atomically; created if missing. Returns the keys written. Never prints values."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    todo = {k: v for k, v in values.items() if v}
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in todo:
            out.append(f"{key}={todo.pop(key)}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in todo.items()]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return [k for k in values if values[k]]


def main(argv: list[str] | None = None) -> int:
    """Run the flow and save the tokens to .env (or print them with --print). Returns a process exit code."""
    parser = argparse.ArgumentParser(description="Authorise JobPilot to read (and, without --readonly, send) your "
                                                 "Gmail; prints a refresh token for .env.")
    parser.add_argument("--readonly", action="store_true",
                        help="request only gmail.readonly (live-testing stage 1: Gmail refuses every send)")
    parser.add_argument("--client-file", help="client_secret_*.json downloaded for a Desktop-app OAuth client")
    parser.add_argument("--login-hint", help="the Gmail address to pre-select on Google's sign-in page")
    parser.add_argument("--no-browser", action="store_true", help="print the URL instead of opening a browser")
    parser.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for the redirect (default 300)")
    parser.add_argument("--env-file", default=str(REPO_ROOT / ".env"),
                        help="where to save the client and tokens (default: the repository's git-ignored .env)")
    parser.add_argument("--print", dest="print_tokens", action="store_true",
                        help="print GMAIL_REFRESH_TOKEN=... instead of saving it (don't use this inside a chat or a log)")
    args = parser.parse_args(argv)
    scopes = scopes_for(args.readonly)
    try:
        client_id, client_secret = resolve_client(args.client_file)
        verifier, challenge = make_pkce()
        state = secrets.token_urlsafe(24)

        def open_url(url: str) -> None:
            print("Opening Google sign-in. If no browser opens, visit this URL on this computer:\n\n"
                  f"{url}\n", file=sys.stderr)
            if not args.no_browser:
                webbrowser.open(url)

        code, redirect_uri = wait_for_code(
            state, lambda uri: build_auth_url(client_id, uri, challenge, state, scopes=scopes,
                                              login_hint=args.login_hint),
            open_url, timeout=args.timeout)
        tokens = exchange_code(client_id=client_id, client_secret=client_secret, code=code, code_verifier=verifier,
                               redirect_uri=redirect_uri)
    except OAuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("cancelled", file=sys.stderr)
        return 130
    missing = missing_scopes(str(tokens.get("scope", "")), scopes)
    if missing:
        need = "read access" if args.readonly else "both send and read access"
        print("error: Google did not grant " + ", ".join(missing) + f". JobPilot needs {need}. "
              "Run the script again and tick every permission it asks for.", file=sys.stderr)
        return 2
    email = fetch_profile_email(str(tokens.get("access_token", "")))
    if args.print_tokens:
        print("\nSuccess. Put these lines in .env (replace any old values; never commit them), and in "
              "`supabase secrets set` / GitHub secrets if you use them:\n", file=sys.stderr)
        print(f"GMAIL_REFRESH_TOKEN={tokens['refresh_token']}")
        if email:
            print(f"SENDER_EMAIL={email}")
    else:
        saved = update_env_file(Path(args.env_file), {"GMAIL_CLIENT_ID": client_id, "GMAIL_CLIENT_SECRET": client_secret,
                                                      "GMAIL_REFRESH_TOKEN": str(tokens["refresh_token"]),
                                                      "SENDER_EMAIL": email or ""})
        print(f"\nSuccess. Saved {', '.join(saved)} to {args.env_file} (values not shown; the file is git-ignored). "
              "Copy them to `supabase secrets set` / GitHub secrets yourself if you use those.", file=sys.stderr)
    if args.readonly:
        print("\nThis token is read-only: JobPilot can read and classify your inbox, and Gmail refuses every send. "
              "Run the script again without --readonly when you are ready to send (stage 2).", file=sys.stderr)
    print("\nWhile the OAuth app is in 'Testing', Google expires this token after 7 days. Revoke it any time at "
          "https://myaccount.google.com/permissions", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
