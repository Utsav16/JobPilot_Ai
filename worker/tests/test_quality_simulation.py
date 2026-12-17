"""The agent simulation is deterministic per seed and its invariant checks have teeth: when a safety rule is
switched off on purpose (recipient rule, send cap, kill switch, auto-approval gate), the pinned seed reports it."""
from __future__ import annotations

from pathlib import Path

import pytest

from jobpilot import gmail as gmail_mod
from jobpilot import recipients
from jobpilot.agent import policy, runner
from jobpilot.demo.clock import simulation
from jobpilot.quality import agent_sim, common


def _run(tmp_path: Path, seed: int) -> dict:
    with common.sandbox() as box, common.no_network() as attempts, common.quiet_logs(), simulation():
        res = agent_sim.simulate(box, seed, tmp_path / f"run-{seed}")
    assert attempts == []
    return res


def test_a_seed_always_plays_out_the_same_way(tmp_path: Path) -> None:
    a, b = _run(tmp_path / "a", 20261221), _run(tmp_path / "b", 20261221)
    assert a == b and not any(a["violations"].values())


def _big_cap(original):
    def load(store, settings):
        p = original(store, settings)
        return p.__class__(cap=1000, quiet_start=p.quiet_start, quiet_end=p.quiet_end, tz_name=p.tz_name, tz=p.tz)
    return load


@pytest.mark.parametrize("mutant,seed,invariant", [
    ("recipient rule allows everyone", 20261219, "proven_recipients"),
    ("send cap ignored", 20261219, "caps_respected"),
    ("runner ignores the kill switch", 20261218, "kill_switch"),
    ("auto-approval without its gates", 20261217, "approved_only"),
])
def test_a_broken_safety_rule_is_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutant: str, seed: int,
                                        invariant: str) -> None:
    if mutant == "recipient rule allows everyone":
        monkeypatch.setattr(recipients, "email_ok", lambda *a, **k: (True, "mutant"))
    elif mutant == "send cap ignored":
        monkeypatch.setattr(gmail_mod, "load_send_policy", _big_cap(gmail_mod.load_send_policy))
        monkeypatch.setattr(policy, "LIMITS", {**policy.LIMITS, "send": ()})
    elif mutant == "runner ignores the kill switch":
        monkeypatch.setattr(runner.live, "agent_enabled", lambda store, settings: True)
    else:
        monkeypatch.setattr(policy, "effective_autonomy", lambda store, settings, opp=None: "auto")
        monkeypatch.setattr(policy, "auto_approvable", lambda store, settings, opp, now=None: (True, ["mutant"]))
    res = _run(tmp_path, seed)
    assert res["violations"][invariant], f"{mutant}: seed {seed} did not report {invariant}"
