"""Simulated time for the demo world: a settable clock, a store that stamps writes with it, and the hooks that keep
an in-process "network" from sleeping in real time.

The demo runs the real agent over a few simulated days in well under a minute. Three things make that work without
changing any module:

* `DemoClock` is the one clock of the world. The runner gets it as `run_cycle(now=...)`, FakeGmail and FakeTelegram
  read it, and owner acts are stamped with it.
* `DemoStore` is the demo database (a LocalStore). While a clock is attached, every timestamp the store fills in
  itself (`created_at`, `updated_at`, `first_seen_at`, ...) follows the demo clock instead of the wall clock, and an
  event-time column that a module wrote from the wall clock (for example `jobs.last_seen_at` from the collector) is
  never later than the demo clock. Schedules (`tasks.run_after`, `outreach.scheduled_for`, ...) may lie in the future
  and are left alone. So daily caps, quiet hours, follow-up delays and the dashboard timeline all agree.
  After the demo, `clock()` reports when the demo world stopped (the agent's last heartbeat); `jobpilot.export`
  uses it as `generated_at`, which is where the dashboard's frozen demo clock starts.
* `simulation()` makes the polite per-host throttles of the research modules (1 request/second, CONTRACTS §9) wait
  in simulated time: every "request" goes to the synthetic world inside this process, so there is no host to be
  polite to, but the throttling code still runs. It also turns off headless-browser PDF printing (resumes stay
  HTML; FakeBrowser uploads the HTML file), so the demo neither launches Edge nor depends on it being installed.
"""
from __future__ import annotations

import contextlib
import importlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import schema
from ..store.local import DEFAULTS, NOW, UPDATED_AT_TRIGGER, LocalStore, normalize_ts

UTC = timezone.utc

# Columns that record when something happened. A module that reads the wall clock (instead of the runner's `now`)
# would write "now" from the real world into the simulated past; those values are pulled back to the demo clock.
EVENT_TIME = frozenset({"created_at", "updated_at", "first_seen_at", "last_seen_at", "last_run_at", "checked_at",
                        "received_at", "sent_at", "submitted_at", "started_at", "finished_at", "decided_at",
                        "responded_at", "stage_updated_at", "locked_at", "approved_at"})
SLACK = timedelta(seconds=1)


class DemoClock:
    """The demo world's clock: callable (returns an aware UTC datetime) and settable."""

    def __init__(self, t: datetime):
        self.t = _aware(t)

    def __call__(self) -> datetime:
        return self.t

    def set(self, t: datetime) -> datetime:
        """Move to `t` (time never runs backwards in the demo world)."""
        t = _aware(t)
        if t < self.t:
            raise ValueError(f"the demo clock cannot go back from {self.t.isoformat()} to {t.isoformat()}")
        self.t = t
        return t

    def timestamp(self) -> float:
        """Seconds since the epoch (FakeTelegram's clock)."""
        return self.t.timestamp()


def _aware(t: datetime) -> datetime:
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC)


def _ts_columns(table: str) -> frozenset[str]:
    return frozenset(c for c, typ in schema.TABLES.get(table, {}).items() if typ == "ts")


class DemoStore(LocalStore):
    """The demo database (see module docstring). Without a clock it behaves exactly like LocalStore."""

    def __init__(self, settings: Any, *, path: Any, clock: Callable[[], datetime] | None = None,
                 note: str | None = None):
        super().__init__(settings, path=path)
        self.sim_clock = clock
        self.export_note = note

    def __repr__(self) -> str:
        return f"DemoStore({self.path!r}, owner={self.owner_id!r})"

    # -- the world's time
    def clock(self) -> datetime | None:
        """The demo world's time: the simulation clock while the demo runs, afterwards the time of the agent's last
        heartbeat (when the demo world stopped); None for a database the agent never ran on."""
        if self.sim_clock is not None:
            return _aware(self.sim_clock())
        rows = self.select("agent_runs", {"kind": "heartbeat"}, order="started_at", desc=True, limit=1)
        if not rows:
            return None
        stamp = rows[0].get("finished_at") or rows[0].get("started_at")
        return _aware(datetime.fromisoformat(normalize_ts(stamp)))

    # -- stamping
    def _now(self) -> datetime | None:
        return _aware(self.sim_clock()) if self.sim_clock is not None else None

    def _clamp(self, table: str, values: dict[str, Any], now: datetime) -> dict[str, Any]:
        out = dict(values)
        for col in _ts_columns(table) & EVENT_TIME:
            value = out.get(col)
            if value is None or value is NOW:
                continue
            try:
                stamp = datetime.fromisoformat(normalize_ts(value))
            except (TypeError, ValueError):
                continue                      # let LocalStore report the bad value
            if stamp > now + SLACK:
                out[col] = normalize_ts(now)
        return out

    def _stamp_new(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        now = self._now()
        if now is None:
            return row
        out = dict(row)
        for col, default in DEFAULTS.get(table, {}).items():
            if default is NOW and col not in out:
                out[col] = normalize_ts(now)
        return self._clamp(table, out, now)

    def _stamp_change(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        now = self._now()
        if now is None:
            return values
        out = dict(values)
        if table in UPDATED_AT_TRIGGER and "updated_at" not in out:
            out["updated_at"] = normalize_ts(now)
        return self._clamp(table, out, now)

    def _exists(self, table: str, row: dict[str, Any], keys: tuple[str, ...]) -> bool:
        """Would this upsert hit an existing row? (`owner_id` is part of most natural keys; the store adds it.)"""
        own = tuple(k for k in keys if k != "owner_id")
        if not keys or any(row.get(k) is None for k in own):
            return False                      # NULLs never conflict, so this upsert inserts
        return bool(self.select(table, {k: row[k] for k in own}, limit=1))

    def insert(self, table: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return super().insert(table, [self._stamp_new(table, r) for r in rows])

    def upsert(self, table: str, rows: list[dict[str, Any]], on_conflict: tuple[str, ...] | None = None
               ) -> list[dict[str, Any]]:
        if self._now() is None:
            return super().upsert(table, rows, on_conflict)
        keys = tuple(on_conflict or schema.UNIQUE.get(table, ()))
        out: list[dict[str, Any]] = []
        for row in rows:
            stamped = self._stamp_change(table, row) if self._exists(table, row, keys) else \
                self._stamp_new(table, row)
            out += super().upsert(table, [stamped], on_conflict)
        return out

    def update(self, table: str, where: Any, values: dict[str, Any]) -> list[dict[str, Any]]:
        return super().update(table, where, self._stamp_change(table, values))


# --------------------------------------------------------------------------------------------- simulation hooks
class VirtualTime:
    """A monotonic clock that only moves when something "sleeps" (the throttles of the synthetic network)."""

    def __init__(self, start: float):
        self.t = float(start)
        self.slept = 0.0

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.t += float(seconds)
            self.slept += float(seconds)


# (module, attribute) pairs swapped for the duration of the demo; the modules document them as test hooks.
_THROTTLE_HOOKS = (("jobpilot.search.net", "_sleep", "sleep"), ("jobpilot.search.net", "_clock", "clock"),
                   ("jobpilot.research.fetch", "_sleep", "sleep"), ("jobpilot.research.fetch", "_clock", "clock"))


@contextlib.contextmanager
def simulation(start_monotonic: float = 0.0) -> Iterator[VirtualTime]:
    """Polite throttles wait in virtual time and no headless browser prints PDFs (see module docstring); restored
    on exit, also after an error."""
    vt = VirtualTime(start_monotonic)
    saved: list[tuple[Any, str, Any]] = []
    throttle = None
    try:
        for module_name, attr, kind in _THROTTLE_HOOKS:
            module = importlib.import_module(module_name)
            saved.append((module, attr, getattr(module, attr)))
            setattr(module, attr, vt.sleep if kind == "sleep" else vt.clock)
        net = importlib.import_module("jobpilot.search.net")
        throttle = net.THROTTLE
        net.THROTTLE = net.Throttle(throttle.min_interval)     # its own slots, in virtual time
        pdf = importlib.import_module("jobpilot.resume.pdf")
        saved.append((pdf, "find_browser", pdf.find_browser))
        pdf.find_browser = lambda: None
        yield vt
    finally:
        for module, attr, value in reversed(saved):
            setattr(module, attr, value)
        if throttle is not None:
            importlib.import_module("jobpilot.search.net").THROTTLE = throttle


__all__ = ["DemoClock", "DemoStore", "EVENT_TIME", "VirtualTime", "simulation"]
