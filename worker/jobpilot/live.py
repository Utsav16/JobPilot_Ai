"""Runtime switches shared by every component (CONTRACTS §12): kill switch, autonomy, live-test switches, caps.

One source of truth at runtime: the DB `settings` row (the dashboard edits it; the Edge Function reads it).
config/settings.yaml supplies the defaults for keys the row does not have yet. The agent never writes these values
except `stop()` (turning the agent off is always allowed; turning it on, raising caps or loosening a switch is the
owner's act).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import Settings

SWITCH_KEYS: tuple[str, ...] = ("send_enabled", "send_to_self", "submit_enabled")
AUTONOMY_LEVELS: tuple[str, ...] = ("approve_each", "approve_package", "auto")


def _row(store: Any) -> dict[str, Any]:
    rows = store.select("settings", limit=1)
    return rows[0] if rows else {}


def stop_file(settings: Settings) -> Path:
    """`data/STOP`: a local kill switch that works even when the database is unreachable."""
    return Path(settings.data_dir) / "STOP"


def agent_enabled(store: Any, settings: Settings) -> bool:
    """False when the owner pressed Stop (dashboard, Telegram, `jobpilot agent stop`) or `data/STOP` exists."""
    if stop_file(settings).exists():
        return False
    return bool(_row(store).get("agent_enabled", True))


def stop(store: Any, settings: Settings, *, reason: str = "stopped") -> None:
    """Turn the agent off: settings.agent_enabled = false and create data/STOP. Safe to call from anywhere."""
    path = stop_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(reason + "\n", encoding="utf-8")
    if _row(store):
        store.update("settings", {}, {"agent_enabled": False})
    else:
        store.upsert("settings", [{"agent_enabled": False}])


def autonomy(store: Any, settings: Settings) -> str:
    """'approve_each' | 'approve_package' | 'auto' (DB row wins over config)."""
    value = _row(store).get("autonomy") or settings.agent.autonomy
    return value if value in AUTONOMY_LEVELS else "approve_each"


def switches(store: Any, settings: Settings) -> dict[str, bool]:
    """{'send_enabled', 'send_to_self', 'submit_enabled'}: config defaults overridden by settings.caps in the DB."""
    caps = _row(store).get("caps") or {}
    out = settings.live.model_dump()
    for key in SWITCH_KEYS:
        if isinstance(caps.get(key), bool):
            out[key] = caps[key]
    return out


def caps(store: Any, settings: Settings) -> dict[str, Any]:
    """Effective numeric caps: config `caps` overridden by numeric values in settings.caps; send cap = daily_send_cap."""
    row = _row(store)
    out: dict[str, Any] = settings.caps.model_dump()
    for key, value in (row.get("caps") or {}).items():
        if key in out and isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
    if isinstance(row.get("daily_send_cap"), int):
        out["send_per_day"] = row["daily_send_cap"]
    return out


__all__ = ["AUTONOMY_LEVELS", "SWITCH_KEYS", "agent_enabled", "autonomy", "caps", "stop", "stop_file", "switches"]
