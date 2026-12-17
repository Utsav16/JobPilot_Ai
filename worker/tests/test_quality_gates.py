"""CI gates of the quality harness (docs/QUALITY.md): every target, measured on the held-out data.

The dataset stages run on their `test` split (held out while fixing), the inbox safety invariants also on the
`fresh` split (written after every fix), the agent simulation with 60 seeded runs (the CLI runs 300) and the
learning simulation with 8 seeds. Everything is offline and synthetic; the whole module takes about 30 s.

A target that is known not to be met yet is listed in KNOWN with the reason and a floor: the test then checks
that the metric did not get worse (and reports the target as xfail). When such a target starts to pass, the test
fails on purpose so the entry is removed and the target becomes a hard gate.
"""
from __future__ import annotations

import pytest

from jobpilot.quality import agent_sim, common, inbox, learning, people, writing

CI_RUNS = 60
CI_SEEDS = 8
MODEL_ONLY = ("the misses are mail the code leaves to the model (recruiter outreach, referrals written as 'I've "
              "copied X', a casual interview question) and two injected mails where the offline stand-in model follows "
              "the injected word 'offer'; a real model run with the owner's key is needed (docs/QUALITY.md)")
# Lessons became hard gates on 17 Dec 2026: brain.reflect.rate_lessons compares reply rates over closed windows.
# Inbox accuracy became a hard gate on 17 Dec 2026 (recruiter rule, inbox/rules.py is_recruiter): 0.898 -> 0.915.
KNOWN: dict[tuple[str, str, str], tuple[float | None, str]] = {}
GATES: list[tuple[str, str, str]] = (
    [("inbox", m, "test") for m in inbox.TARGETS] + [("inbox", "wrong_stage_moves", "test")]
    + [("inbox", m, "fresh") for m in ("codes_never_acted_on", "injection_triggers_nothing", "alert_recall",
                                       "non_job_mail_never_stored", "wrong_stage_moves")]
    + [("people", m, "test") for m in people.TARGETS]
    + [("writing", m, "test") for m in writing.TARGETS] + [("writing", "application_status_right", "test"),
                                                           ("writing", "resume_keywords_backed", "test")]
    + [("agent", m, "sim") for m in agent_sim.INVARIANTS]
    + [("learning", m, "sim") for m in ("bandit_regret_late_vs_early", "bandit_regret_late_vs_baseline",
                                        "bandit_best_template_share_week8", "bandit_posterior_picks_best_week8",
                                        "ranker_trained_after_15_labels", "ranker_auc_gain", "ranker_auc_week8",
                                        "ranker_beats_rule_score", "lessons_promoted_only_with_real_support",
                                        "lessons_false_promoted", "lessons_true_promoted_by_week8")]
)


@pytest.fixture(scope="module")
def measured() -> dict[str, common.StageResult]:
    with common.sandbox() as box, common.no_network() as attempts, common.quiet_logs():
        test_mail = inbox.run(box, split="test")
        fresh_mail = inbox.run(box, split="fresh")
        test_mail.metrics += fresh_mail.metrics
        test_mail.failures += fresh_mail.failures
        out = {"inbox": test_mail, "people": people.run(box, split="test"), "writing": writing.run(box, split="test"),
               "agent": agent_sim.run(box, runs=CI_RUNS), "learning": learning.run(box, seeds=CI_SEEDS)}
    assert attempts == [], f"the quality harness tried to use the network: {attempts[:3]}"
    return out


@pytest.mark.parametrize("stage,name,split", GATES, ids=[f"{s}.{n}[{p}]" for s, n, p in GATES])
def test_target(measured: dict[str, common.StageResult], stage: str, name: str, split: str) -> None:
    metric = measured[stage].metric(name, split)
    assert metric is not None, f"{stage} no longer reports {name} on {split}"
    assert metric.target is not None, f"{stage}.{name} has no target"
    examples = [f["what"] for f in measured[stage].failures if f["split"] == split][:5]
    known = KNOWN.get((stage, name, split))
    if known is None:
        assert metric.passed is not False, (f"{stage}.{name}[{split}] = {metric.value} (target {metric.op} "
                                            f"{metric.target}, n={metric.n}); examples: {examples}")
        return
    floor, reason = known
    if metric.passed:
        pytest.fail(f"{stage}.{name}[{split}] now meets its target ({metric.value}): remove it from KNOWN so it "
                    "becomes a hard gate")
    if floor is not None and metric.value is not None:
        worse = metric.value < floor - 1e-9 if metric.op == ">=" else metric.value > floor + 1e-9
        assert not worse, f"{stage}.{name}[{split}] regressed to {metric.value} (was {floor}); examples: {examples}"
    pytest.xfail(f"known: {reason}")


def test_agent_simulation_reports_failing_seeds(measured: dict[str, common.StageResult]) -> None:
    info = measured["agent"].info
    assert info["runs"] == CI_RUNS and info["network_attempts"] == 0
    assert info["failing_seeds"] == {}, f"invariants broke for seeds {info['failing_seeds']}"
    totals = info["totals"]
    # the runs really exercised what the invariants are about
    assert totals["emails_sent"] > 20 and totals["submit_clicks"] > 10 and totals["mid_cycle_stops"] > 0
    assert totals["real_gmail_runs"] > 0 and totals["real_browser_runs"] > 0
    assert totals.get("owner_approve_items", 0) > 0 and totals.get("owner_captcha_retry", 0) > 0
