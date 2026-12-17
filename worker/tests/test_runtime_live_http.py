"""A live (non-offline) run always gets a real web client, so modules never fall back to the synthetic offline web
just because no LLM key is configured yet (that would invent facts about real companies)."""
from __future__ import annotations

import httpx
from test_runtime_helpers import make_settings

from jobpilot.agent import runner


def test_live_runs_inject_a_real_http_client_even_with_the_fake_llm(tmp_path):
    settings = make_settings(tmp_path)
    assert settings.llm.provider == "fake"
    clients, injected, owned = runner.build_clients(settings, offline=False)
    try:
        assert isinstance(clients["http"], httpx.Client) and "http" in injected and clients["http"] in owned
    finally:
        for c in owned:
            c.close()


def test_offline_runs_keep_the_synthetic_client(tmp_path):
    settings = make_settings(tmp_path)
    clients, injected, owned = runner.build_clients(settings, offline=True)
    try:
        assert "http" not in injected and clients["gmail"] is not None   # fakes, no real network
    finally:
        for c in owned:
            c.close()
