"""Shared helpers for the core team's tests (test_core_*.py). No network: HTTP goes through httpx.MockTransport."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from jobpilot.collect.http import PoliteClient
from jobpilot.config import REPO_ROOT, Settings
from jobpilot.store.local import LocalStore

FIXTURES = Path(__file__).parent / "fixtures" / "core"
EXAMPLE_PROFILE = REPO_ROOT / "profile.example"


def fixture(name: str) -> Any:
    """Parsed JSON fixture (or raw text for non-JSON files)."""
    path = FIXTURES / name
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if path.suffix == ".json" else text


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Settings built directly (never from .env), everything under tmp_path."""
    base: dict[str, Any] = {"owner_id": "test-owner", "data_dir": tmp_path / "data", "profile_dir": EXAMPLE_PROFILE,
                            "sources_path": tmp_path / "sources.yaml"}
    base.update(overrides)
    return Settings(**base)


def local_store(tmp_path: Path, settings: Settings | None = None, name: str = "test.sqlite3") -> LocalStore:
    return LocalStore(settings or make_settings(tmp_path), path=tmp_path / name)


class Router:
    """MockTransport handler: (host, path) -> payload | (status, payload) | callable(request) -> Response.

    Every request is recorded in `calls` (method, url). robots.txt answers 404 (no rules) unless routed.
    """

    def __init__(self, routes: dict[tuple[str, str], Any] | None = None):
        self.routes: dict[tuple[str, str], Any] = dict(routes or {})
        self.calls: list[tuple[str, str]] = []

    def add(self, host: str, path: str, answer: Any) -> Router:
        self.routes[(host, path)] = answer
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        self.calls.append((request.method, str(request.url)))
        answer = self.routes.get((url.hostname or "", url.path))
        if answer is None:
            if url.path == "/robots.txt":
                return httpx.Response(404, text="no robots here")
            return httpx.Response(404, json={"error": "not routed in test"})
        if callable(answer):
            return answer(request)
        status, payload = answer if isinstance(answer, tuple) else (200, answer)
        if isinstance(payload, str):
            return httpx.Response(status, text=payload)
        return httpx.Response(status, json=payload)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def paths(self, host: str | None = None) -> list[str]:
        return [urlsplit(u).path for _, u in self.calls if host is None or urlsplit(u).hostname == host]


class FakeClock:
    """Monotonic clock + sleep recorder, so rate limits and backoff are testable without waiting."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def polite(router: Router, *, clock: FakeClock | None = None, min_interval: float = 1.0, retries: int = 3,
           respect_robots: bool = True) -> PoliteClient:
    clock = clock or FakeClock()
    return PoliteClient(user_agent="JobPilot/0.1 (test)", transport=router.transport(), min_interval=min_interval,
                        retries=retries, respect_robots=respect_robots, sleep=clock.sleep, clock=clock.clock)


def write_sources(path: Path, boards: list[tuple[str, str, str]], feeds: dict[str, bool] | None = None) -> Path:
    """Write a sources.yaml with (company, kind, token) boards and feed switches."""
    lines = ["sources:"] + [f'  - {{company: "{c}", kind: {k}, token: "{t}"}}' for c, k, t in boards]
    if feeds is not None:
        lines.append("feeds:")
        lines += [f"  {name}: {{enabled: {'true' if on else 'false'}}}" for name, on in feeds.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def responder(status: int, payload: Any = None, headers: dict[str, str] | None = None
              ) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        if isinstance(payload, str):
            return httpx.Response(status, text=payload, headers=headers)
        return httpx.Response(status, json=payload, headers=headers)
    return answer
