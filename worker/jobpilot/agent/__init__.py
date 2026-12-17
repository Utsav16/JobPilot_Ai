"""The always-on agent (CONTRACTS §11-§13): a task queue, the opportunity state machine, the policy, approvals,
task handlers and the runner.

    from jobpilot.agent import queue, machine, policy, approvals
    from jobpilot.agent.runner import run_cycle, run_forever

Safety lives in row statuses: `send` only sends `approved` outreach, `apply` only submits `approved`
applications, and approving is the owner's act (dashboard, the owner's Telegram chat, `jobpilot approve`). The
only automatic approver is autonomy `auto`, after every gate in `policy.auto_approvable` passed.
"""
from __future__ import annotations

from . import approvals, machine, policy, queue

__all__ = ["approvals", "machine", "policy", "queue"]
