"""Ops tests: the pure parts of scripts/gmail_oauth.py. No ports are opened and no network is used."""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import parse_qs, urlsplit

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gmail_oauth.py"


@pytest.fixture(scope="module")
def oauth() -> ModuleType:
    spec = importlib.util.spec_from_file_location("jobpilot_gmail_oauth_helper", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_pkce_matches_rfc7636_and_is_well_formed(oauth: ModuleType) -> None:
    # RFC 7636 Appendix B test vector
    assert oauth.pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == \
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    verifier, challenge = oauth.make_pkce()
    assert 43 <= len(verifier) <= 128 and re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier)
    assert challenge == oauth.pkce_challenge(verifier) and "=" not in challenge
    assert oauth.make_pkce()[0] != verifier


def test_auth_url_has_every_installed_app_parameter(oauth: ModuleType) -> None:
    url = oauth.build_auth_url("cid.apps.googleusercontent.com", "http://127.0.0.1:50123", "CHALLENGE", "STATE",
                               login_hint="me@gmail.com")
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == "https://accounts.google.com/o/oauth2/v2/auth"
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert q == {
        "client_id": "cid.apps.googleusercontent.com", "redirect_uri": "http://127.0.0.1:50123",
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly",
        "code_challenge": "CHALLENGE", "code_challenge_method": "S256", "state": "STATE",
        "access_type": "offline", "prompt": "consent", "login_hint": "me@gmail.com",
    }


def test_callback_parsing_checks_state_first(oauth: ModuleType) -> None:
    assert oauth.parse_callback("/?state=S1&code=4/0Abc&scope=x", "S1") == "4/0Abc"
    assert oauth.parse_callback("/?state=forged&code=4/0Abc", "S1") is None
    assert oauth.parse_callback("/favicon.ico", "S1") is None
    with pytest.raises(oauth.OAuthError, match="access_denied"):
        oauth.parse_callback("/?state=S1&error=access_denied", "S1")
    with pytest.raises(oauth.OAuthError, match="no authorization code"):
        oauth.parse_callback("/?state=S1", "S1")


def test_code_exchange_sends_the_verifier_and_requires_a_refresh_token(oauth: ModuleType) -> None:
    seen: dict = {}

    def post(url, form):
        seen.update(url=url, form=dict(form))
        return {"access_token": "ya29.x", "refresh_token": "1//refresh", "expires_in": 3599,
                "scope": " ".join(oauth.SCOPES), "token_type": "Bearer"}

    tokens = oauth.exchange_code(client_id="cid", client_secret="sec", code="CODE", code_verifier="VERIFIER",
                                 redirect_uri="http://127.0.0.1:50123", post=post)
    assert tokens["refresh_token"] == "1//refresh"
    assert seen["url"] == "https://oauth2.googleapis.com/token"
    assert seen["form"] == {"client_id": "cid", "client_secret": "sec", "code": "CODE", "code_verifier": "VERIFIER",
                            "redirect_uri": "http://127.0.0.1:50123", "grant_type": "authorization_code"}
    with pytest.raises(oauth.OAuthError, match="invalid_grant"):
        oauth.exchange_code(client_id="c", client_secret="s", code="x", code_verifier="v", redirect_uri="r",
                            post=lambda u, f: {"error": "invalid_grant", "error_description": "Bad Request"})
    with pytest.raises(oauth.OAuthError, match="no refresh_token"):
        oauth.exchange_code(client_id="c", client_secret="s", code="x", code_verifier="v", redirect_uri="r",
                            post=lambda u, f: {"access_token": "a", "scope": ""})


def test_missing_scopes_detects_unticked_permissions(oauth: ModuleType) -> None:
    assert oauth.missing_scopes(" ".join(oauth.SCOPES)) == []
    assert oauth.missing_scopes("https://www.googleapis.com/auth/gmail.send") == [
        "https://www.googleapis.com/auth/gmail.readonly"]


def test_client_file_must_be_a_desktop_client(oauth: ModuleType, tmp_path: Path) -> None:
    good = tmp_path / "client_secret.json"
    good.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec",
                                              "redirect_uris": ["http://localhost"]}}), encoding="utf-8")
    assert oauth.load_client_file(good) == ("cid", "sec")
    web = tmp_path / "web.json"
    web.write_text(json.dumps({"web": {"client_id": "cid", "client_secret": "sec"}}), encoding="utf-8")
    with pytest.raises(oauth.OAuthError, match="Desktop app"):
        oauth.load_client_file(web)


def test_read_dotenv_does_not_touch_the_environment(oauth: ModuleType, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GMAIL_CLIENT_ID", raising=False)
    env = tmp_path / ".env"
    env.write_text("# comment\nGMAIL_CLIENT_ID='cid'\nGMAIL_CLIENT_SECRET=\"sec\"\nGMAIL_CLIENT_ID=second\n",
                   encoding="utf-8")
    assert oauth.read_dotenv(env) == {"GMAIL_CLIENT_ID": "cid", "GMAIL_CLIENT_SECRET": "sec"}
    import os
    assert "GMAIL_CLIENT_ID" not in os.environ


# ------------------------------------------------------------------------------- v2: --readonly (live-testing stage 1)
READONLY = "https://www.googleapis.com/auth/gmail.readonly"


def test_scopes_for_readonly_and_full_access(oauth: ModuleType) -> None:
    assert oauth.scopes_for(True) == (READONLY,) == oauth.READONLY_SCOPES
    assert oauth.scopes_for(False) == oauth.SCOPES and READONLY in oauth.SCOPES
    assert oauth.missing_scopes(READONLY, oauth.READONLY_SCOPES) == []
    assert oauth.missing_scopes(READONLY) == ["https://www.googleapis.com/auth/gmail.send"]


def _stub_flow(oauth: ModuleType, monkeypatch: pytest.MonkeyPatch, granted: str) -> dict:
    """Replace every step that opens a port or touches the network; record the authorization URL."""
    seen: dict = {}
    monkeypatch.setattr(oauth, "resolve_client", lambda client_file: ("cid.apps.googleusercontent.com", "sec"))

    def wait_for_code(state, build_url, open_url, *, timeout):
        seen["url"] = build_url("http://127.0.0.1:50123")
        return "CODE", "http://127.0.0.1:50123"
    monkeypatch.setattr(oauth, "wait_for_code", wait_for_code)
    monkeypatch.setattr(oauth, "exchange_code", lambda **kw: {"refresh_token": "1//test-refresh",
                                                              "access_token": "ya29.test", "scope": granted})
    monkeypatch.setattr(oauth, "fetch_profile_email", lambda token: "me@example.com")
    return seen


def test_readonly_flag_asks_google_for_read_access_only(oauth, monkeypatch, capsys) -> None:
    seen = _stub_flow(oauth, monkeypatch, READONLY)
    assert oauth.main(["--readonly", "--no-browser", "--print"]) == 0
    scope = parse_qs(urlsplit(seen["url"]).query)["scope"][0]
    assert scope == READONLY
    out = capsys.readouterr()
    assert "GMAIL_REFRESH_TOKEN=1//test-refresh" in out.out and "read-only" in out.err
    assert "ya29.test" not in out.out + out.err                     # the access token is never printed


def test_by_default_secrets_go_to_the_env_file_and_are_never_printed(oauth, monkeypatch, capsys, tmp_path) -> None:
    _stub_flow(oauth, monkeypatch, READONLY)
    env = tmp_path / ".env"
    env.write_text("# my settings\nGEMINI_API_KEY=keep-me\nGMAIL_REFRESH_TOKEN=old\n", encoding="utf-8")
    assert oauth.main(["--readonly", "--no-browser", "--env-file", str(env)]) == 0
    text = env.read_text(encoding="utf-8")
    assert "# my settings" in text and "GEMINI_API_KEY=keep-me" in text and "GMAIL_REFRESH_TOKEN=old" not in text
    for line in ("GMAIL_REFRESH_TOKEN=1//test-refresh", "GMAIL_CLIENT_ID=cid.apps.googleusercontent.com",
                 "GMAIL_CLIENT_SECRET=sec", "SENDER_EMAIL=me@example.com"):
        assert line in text
    out = capsys.readouterr()
    assert "1//test-refresh" not in out.out + out.err and "sec" not in out.out
    assert "Saved" in out.err and "values not shown" in out.err


def test_no_terminal_and_no_client_gives_a_clear_next_step(oauth, monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GMAIL_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(oauth, "read_dotenv", lambda path: {})
    monkeypatch.setattr(oauth.sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(oauth.OAuthError, match="--client-file"):
        oauth.resolve_client(None)


def test_without_the_flag_a_read_only_grant_is_refused(oauth, monkeypatch, capsys) -> None:
    seen = _stub_flow(oauth, monkeypatch, READONLY)
    assert oauth.main(["--no-browser"]) == 2
    assert parse_qs(urlsplit(seen["url"]).query)["scope"][0] == " ".join(oauth.SCOPES)
    err = capsys.readouterr().err
    assert "gmail.send" in err and "both send and read access" in err
