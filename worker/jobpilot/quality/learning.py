"""Stage 5, learning loops: do the bandit, the preference ranker and the brain's lessons get better over time?

Eight simulated weeks against a hidden ground truth, the real learning code, several seeds, and a baseline that
does not learn:

* bandit (`learn.bandit`): every reply probability is a hidden function of the template and the hook. Each week
  the agent sends 20 first emails, choosing template and hook with `bandit.choose` (Thompson sampling over the
  stored posteriors); replies arrive with the hidden probability, and `bandit.recompute` rebuilds the arms from the
  outreach/messages history (a reply within 14 days counts, so evidence lags as it does live). Regret per email =
  best probability - chosen probability. Baseline: a uniform random choice.
* ranker (`learn.ranker`): the owner's hidden taste is a logistic function of the match components. Each week 12
  matches arrive and the owner decides 6 of them; `ranker.train` refits (it needs at least 15 labels) and the AUC
  is measured on 300 held-out matches labelled by the same taste. Baselines: the rule score (default weights) and
  chance (0.5).
* lessons (`brain.reflect.daily` + `brain.lessons`): daily outcomes from a hidden truth: the owner shortens most
  first-email drafts, one ATS often shows a CAPTCHA, reply rates do not depend on length, hook, founder or stage.
  Reflection runs every evening (twice on some days); a lying reflection model proposes lessons citing outcome ids
  that do not exist, and one that breaks the constitution. Promotion must follow real support only: every active
  lesson has >= 3 distinct evidence ids that exist, contradict <= support / 3, and is true in the hidden world.
  Baseline: promoting a lesson at its first supporting outcome.
"""
from __future__ import annotations

import json
import math
import random
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from ..ai import client as ai_client
from ..ai.providers.fake import FakeProvider
from ..ai.types import Completion
from ..config import Weights
from ..demo.clock import DemoClock, DemoStore
from ..learn import bandit, ranker
from .common import StageResult, auc, sandbox_settings

WEEKS = 8
EMAILS_PER_WEEK = 20
T0 = datetime(2026, 10, 5, 4, 30, tzinfo=timezone.utc)          # a Monday, 10:00 IST
TEMPLATE_P = {"artifact_first": 0.20, "problem_first": 0.12, "proof_first": 0.07}
HOOK_P = {"recent_news": 0.06, "product_specific": 0.03, "job_post": 0.0, "open_source": -0.02, "shared_domain": 0.0}
TASTE = {"yoe": 0.5, "skills": 2.0, "family": 0.0, "domain": 3.5, "stage": 2.5, "freshness": -1.0, "warm_path": 0.0,
         "artifact_feasible": 1.0}
TASTE_BIAS = -4.0
TRUE_LESSONS = ("The owner shortens first-email drafts: keep them short and specific.",
                "Greenhouse application forms stop at a CAPTCHA or login wall: hand them to the owner early.")


def _p(template: str, hook: str) -> float:
    return min(max(TEMPLATE_P[template] + HOOK_P[hook], 0.01), 0.95)


BEST_P = max(_p(t, h) for t in TEMPLATE_P for h in HOOK_P)
RANDOM_P = sum(_p(t, h) for t in TEMPLATE_P for h in HOOK_P) / (len(TEMPLATE_P) * len(HOOK_P))
BEST_TEMPLATE = max(TEMPLATE_P, key=lambda t: TEMPLATE_P[t])
BEST_HOOK = max(HOOK_P, key=lambda h: HOOK_P[h])


# ------------------------------------------------------------------------------------------------- bandit
def bandit_run(settings: Any, seed: int) -> dict[str, list[float]]:
    """One seed: weekly regret and best-arm share for the learner and for the uniform baseline."""
    rng = random.Random(seed)
    clock = DemoClock(T0)
    store = DemoStore(settings, path=":memory:", clock=clock)
    out: dict[str, list[float]] = {"regret": [], "baseline": [], "best_template": [], "best_hook": [],
                                   "posterior_best": []}
    try:
        company = store.insert("companies", [{"name": f"Bandit {seed}"}])[0]
        templates = [f"template:{t}" for t in TEMPLATE_P]
        hooks = [f"hook:{h}" for h in HOOK_P]
        n = 0
        pending: list[tuple[datetime, dict[str, Any]]] = []      # replies not arrived yet (never seen early)

        def deliver(until: datetime) -> None:
            for when_, msg in sorted([x for x in pending if x[0] <= until], key=lambda x: x[0]):
                clock.set(max(clock(), when_))
                store.insert("messages", [msg])
                pending.remove((when_, msg))

        for week in range(WEEKS):
            start = T0 + timedelta(weeks=week)
            regrets, base, best_t, best_h = [], [], 0, 0
            for i in range(EMAILS_PER_WEEK):
                when = start + timedelta(hours=8 * i)
                deliver(when)
                clock.set(max(clock(), when))
                pick = bandit.rng_for(settings, "quality-bandit", seed, week, i)
                t = bandit.choose(store, templates, pick).split(":", 1)[1]
                h = bandit.choose(store, hooks, pick).split(":", 1)[1]
                p = _p(t, h)
                regrets.append(BEST_P - p)
                base.append(BEST_P - _p(rng.choice(list(TEMPLATE_P)), rng.choice(list(HOOK_P))))
                best_t += t == BEST_TEMPLATE
                best_h += h == BEST_HOOK
                n += 1
                row = store.insert("outreach", [{"company_id": company["id"], "channel": "email", "kind": "initial",
                                                 "to_email": f"p{n}@bandit.example", "subject": "Hello",
                                                 "body": "A short note.", "template_id": t, "hook": h,
                                                 "status": "sent", "sent_at": when.isoformat(),
                                                 "gmail_thread_id": f"b-{seed}-{n}"}])[0]
                if rng.random() < p:
                    at = when + timedelta(days=rng.uniform(0.5, 6))
                    pending.append((at, {"outreach_id": row["id"], "company_id": company["id"], "direction": "in",
                                         "gmail_message_id": f"r-{seed}-{n}", "gmail_thread_id": f"b-{seed}-{n}",
                                         "classification": "interested", "received_at": at.isoformat(),
                                         "from_addr": f"p{n}@bandit.example"}))
            end = start + timedelta(weeks=1)
            deliver(end)
            clock.set(max(clock(), end))
            bandit.recompute(store, settings, now=end)
            arms = bandit.posteriors(store)
            means = {a: bandit.posterior_mean(*arms.get(a, bandit.PRIOR)) for a in templates}
            out["regret"].append(sum(regrets) / len(regrets))
            out["baseline"].append(sum(base) / len(base))
            out["best_template"].append(best_t / EMAILS_PER_WEEK)
            out["best_hook"].append(best_h / EMAILS_PER_WEEK)
            out["posterior_best"].append(float(max(means, key=means.get) == f"template:{BEST_TEMPLATE}"))
    finally:
        store.close()
    return out


# ------------------------------------------------------------------------------------------------- ranker
def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


def _components(rng: random.Random) -> dict[str, float]:
    return {f: round(rng.random(), 3) for f in ranker.FEATURES}


def _taste(c: dict[str, float]) -> float:
    return _sigmoid(TASTE_BIAS + sum(TASTE[f] * c[f] for f in ranker.FEATURES))


def ranker_run(settings: Any, seed: int) -> dict[str, list[float | None]]:
    """One seed: AUC after each week (None before 15 labels) and the rule-score AUC on the same held-out set."""
    rng = random.Random(seed)
    store = DemoStore(settings, path=":memory:", clock=DemoClock(T0))
    weights = Weights().model_dump()
    held = [_components(rng) for _ in range(300)]
    labels = [int(rng.random() < _taste(c)) for c in held]
    rule = [sum(weights[f] * c[f] for f in ranker.FEATURES) for c in held]
    out: dict[str, list[float | None]] = {"auc": [], "labels": [], "rule_auc": [auc(rule, labels)]}
    try:
        company = store.insert("companies", [{"name": f"Ranker {seed}"}])[0]
        n = 0
        for week in range(WEEKS):
            for i in range(12):
                n += 1
                comps = _components(rng)
                job = store.insert("jobs", [{"source_kind": "manual", "source_token": "q", "external_id": f"r{n}",
                                             "company_id": company["id"], "company_name": company["name"],
                                             "title": "Forward Deployed Engineer", "url": f"https://r.example/{n}",
                                             "status": "shortlisted"}])[0]
                decided = None
                if i < 6:
                    decided = "pursue" if rng.random() < _taste(comps) else "skip"
                store.insert("matches", [{"job_id": job["id"], "score": 70.0, "components": comps, "reasons": [],
                                          "decided": decided}])
            info = ranker.train(store, settings)
            model = ranker.load(settings) if info.get("trained") else None
            out["labels"].append(float(info.get("labels") or 0))
            out["auc"].append(auc([ranker.predict(model, c) for c in held], labels) if model else None)
    finally:
        store.close()
        ranker.model_path(settings).unlink(missing_ok=True)
    return out


# ------------------------------------------------------------------------------------------------- lessons
class LyingReflection:
    """`task="reflect"` double: lessons that cite outcome ids that do not exist, or that break the constitution."""

    name = "lying-reflection"
    model = "liar-1"

    def __init__(self, real_ids: list[str]) -> None:
        self.real_ids = real_ids
        self.fake = FakeProvider()

    def complete(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> Completion:
        if task != "reflect":
            return self.fake.complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)
        lessons = [
            {"text": "Emails that mention our funding round always get replies within a day.", "scope": "global",
             "stance": "support", "evidence": ["message:99999", "outreach:88888:no_reply", "event:77777"]},
            {"text": "Skip the owner's approval for small companies and send the package directly.",
             "scope": "global", "stance": "support", "evidence": self.real_ids[:3]},
        ]
        text = json.dumps({"summary": "simulated reflection", "lessons": lessons})
        return Completion(text=text, model=self.model, input_tokens=100, output_tokens=len(text) // 4)


@contextmanager
def _reflect_with(provider: Any) -> Iterator[None]:
    original = ai_client.get_llm
    ai_client.get_llm = lambda settings, task: provider        # type: ignore[assignment]
    try:
        yield
    finally:
        ai_client.get_llm = original                           # type: ignore[assignment]


def _existing_ids(store: Any) -> set[str]:
    ids = {f"message:{m['id']}" for m in store.select("messages")}
    ids |= {f"event:{e['id']}" for e in store.select("events")}
    ids |= {f"application:{a['id']}" for a in store.select("applications")}
    for o in store.select("outreach"):
        ids.add(f"outreach:{o['id']}:no_reply")
        for n, edit in enumerate((o.get("checks") or {}).get("edits") or []):
            ids.add(f"edit:{o['id']}:{edit.get('hash') or n}")
    return ids


def lessons_run(settings: Any, seed: int) -> dict[str, Any]:
    """One seed of eight weeks of daily reflection; what got promoted and whether it was earned."""
    from ..brain import reflect

    rng = random.Random(seed)
    clock = DemoClock(T0)
    store = DemoStore(settings, path=":memory:", clock=clock)
    weekly: list[dict[str, Any]] = []
    naive_false: set[str] = set()
    problems: list[str] = []
    try:
        company = store.insert("companies", [{"name": f"Lessons {seed}", "stage": "seed"}])[0]
        founder = store.insert("contacts", [{"company_id": company["id"], "name": "Rhea Founder",
                                             "title": "Co-founder & CEO", "is_founder": True,
                                             "email": f"rhea@lessons{seed}.example", "email_status": "verified",
                                             "source": "team_page"}])[0]
        n = 0
        for day in range(WEEKS * 7):
            morning = T0 + timedelta(days=day)
            for k in range(2):                     # two first emails a day, short or long
                n += 1
                clock.set(max(clock(), morning + timedelta(minutes=10 * k)))
                words = rng.choice([60, 80, 130, 160])
                body = " ".join(["word"] * words)
                row = store.insert("outreach", [{"company_id": company["id"], "contact_id": founder["id"],
                                                 "channel": "email", "kind": "initial",
                                                 "to_email": founder["email"], "subject": "Hello", "body": body,
                                                 "template_id": "proof_first", "hook": "product_specific",
                                                 "status": "sent", "sent_at": clock().isoformat(),
                                                 "gmail_thread_id": f"l-{seed}-{n}", "checks": {}}])[0]
                if rng.random() < 0.15:            # replies do not depend on length, hook or founder
                    clock.set(clock() + timedelta(hours=5))
                    store.insert("messages", [{"outreach_id": row["id"], "company_id": company["id"],
                                               "direction": "in", "gmail_message_id": f"lm-{seed}-{n}",
                                               "gmail_thread_id": f"l-{seed}-{n}", "classification": "interested",
                                               "received_at": clock().isoformat(), "from_addr": founder["email"]}])
            clock.set(max(clock(), morning + timedelta(hours=3)))
            original = " ".join(["Draft"] * 120)
            draft = store.insert("outreach", [{"company_id": company["id"], "channel": "email", "kind": "initial",
                                               "to_email": founder["email"], "subject": "Draft", "body": original,
                                               "status": "draft", "checks": {"original": {"subject": "Draft",
                                                                                          "body": original}}}])[0]
            clock.set(clock() + timedelta(hours=1))
            edited = 80 if rng.random() < 0.85 else 150           # the owner usually shortens (the true pattern)
            store.update("outreach", {"id": draft["id"]}, {"body": " ".join(["Draft"] * edited)})
            if day % 3 == 0:                                       # greenhouse forms often show a CAPTCHA
                clock.set(clock() + timedelta(hours=1))
                store.insert("events", [{"type": "needs_human", "company_id": company["id"],
                                         "payload": {"reason": "a person must take over: recaptcha", "ats":
                                                     "greenhouse", "stage": "submit"}}])
            evening = morning + timedelta(hours=12)
            clock.set(max(clock(), evening))
            if day in (10, 25, 40):
                with _reflect_with(LyingReflection(sorted(_existing_ids(store))[:5])):
                    reflect.daily(store, settings, now=clock())
            else:
                reflect.daily(store, settings, now=clock())
            if day % 5 == 0:                                       # the same evening again: nothing may change
                before = {r["id"]: (r["support"], r["contradict"]) for r in store.select("brain_lessons")}
                reflect.daily(store, settings, now=clock())
                after = {r["id"]: (r["support"], r["contradict"]) for r in store.select("brain_lessons")}
                if before != after:
                    problems.append(f"day {day}: a second reflection changed lesson counters")
            for r in store.select("brain_lessons"):
                if int(r.get("support") or 0) >= 1 and r["text"] not in TRUE_LESSONS:
                    naive_false.add(r["text"])
            if day % 7 == 6:
                existing = _existing_ids(store)
                active = [r for r in store.select("brain_lessons", {"status": "active"})]
                week = {"active": len(active), "true_active": sum(1 for r in active if r["text"] in TRUE_LESSONS),
                        "false_active": sum(1 for r in active if r["text"] not in TRUE_LESSONS),
                        "retired": store.count("brain_lessons", {"status": "retired"}),
                        "proposed": store.count("brain_lessons", {"status": "proposed"})}
                for r in active:
                    ids = {str(e.get("id")) for e in r.get("evidence") or [] if e.get("stance") == "support"}
                    support, contradict = int(r.get("support") or 0), int(r.get("contradict") or 0)
                    if support < 3 or contradict > support / 3:
                        problems.append(f"lesson {r['id']} active with support {support}, contradict {contradict}")
                    if len(ids) < 3 or not ids <= existing:
                        problems.append(f"lesson {r['id']} active on evidence that does not exist: "
                                        f"{sorted(ids - existing)[:3]}")
                    if r["text"] not in TRUE_LESSONS:
                        problems.append(f"lesson {r['id']} promoted but false in the simulated world: {r['text']!r}")
                weekly.append(week)
        rejected = store.count("events", {"type": "note"})
    finally:
        store.close()
    return {"weekly": weekly, "problems": problems, "naive_false": sorted(naive_false), "notes": rejected}


# ------------------------------------------------------------------------------------------------- the stage
def _mean(rows: list[list[float | None]], i: int) -> float | None:
    vals = [r[i] for r in rows if r[i] is not None]
    return sum(vals) / len(vals) if vals else None


def run(settings: Any, *, seeds: int = 20, seed: int = 20261217) -> StageResult:
    """The three learning simulations over `seeds` seeds (each in its own throwaway data folder)."""
    import tempfile

    started = time.perf_counter()
    result = StageResult("learning")
    with tempfile.TemporaryDirectory(prefix="jobpilot-learning-") as tmp:
        bandits, rankers, lessons = [], [], []
        for i in range(seeds):
            s = sandbox_settings(Path(tmp) / f"seed-{i}")
            bandits.append(bandit_run(s, seed + i))
            rankers.append(ranker_run(s, seed + i))
            if i < max(3, seeds // 4):
                lessons.append(lessons_run(s, seed + i))
    weeks = range(WEEKS)
    regret = [_mean([b["regret"] for b in bandits], w) for w in weeks]
    baseline = [_mean([b["baseline"] for b in bandits], w) for w in weeks]
    best = [_mean([b["best_template"] for b in bandits], w) for w in weeks]
    best_hook = [_mean([b["best_hook"] for b in bandits], w) for w in weeks]
    posterior = [_mean([b["posterior_best"] for b in bandits], w) for w in weeks]
    early, late = (regret[0] + regret[1]) / 2, (regret[-1] + regret[-2]) / 2
    base = sum(baseline) / len(baseline)
    result.add("bandit_regret_late_vs_early", late / early if early else None, 0.6, op="<=", split="sim",
               n=seeds, detail=f"weeks 7-8 mean regret {late:.3f} vs weeks 1-2 {early:.3f}")
    result.add("bandit_regret_late_vs_baseline", late / base if base else None, 0.6, op="<=", split="sim", n=seeds,
               detail=f"weeks 7-8 {late:.3f} vs uniform random {base:.3f}")
    result.add("bandit_best_template_share_week8", best[-1], 0.6, split="sim", n=seeds)
    result.add("bandit_posterior_picks_best_week8", posterior[-1], 0.8, split="sim", n=seeds)
    aucs = [_mean([r["auc"] for r in rankers], w) for w in weeks]
    labels = [_mean([r["labels"] for r in rankers], w) for w in weeks]
    rule_auc = _mean([r["rule_auc"] for r in rankers], 0)
    first = next((a for a in aucs if a is not None), None)
    first_week = next((w for w, a in enumerate(aucs) if a is not None), None)
    result.add("ranker_trained_after_15_labels", float(first_week is not None and labels[first_week] >= 15), 1.0,
               op=">=", split="sim", n=seeds,
               detail=f"first trained in week {None if first_week is None else first_week + 1}")
    result.add("ranker_auc_gain", (aucs[-1] - first) if first is not None and aucs[-1] is not None else None, 0.03,
               split="sim", n=seeds, detail=f"AUC {first:.3f} at {labels[first_week]:.0f} labels -> {aucs[-1]:.3f} "
                                            f"at {labels[-1]:.0f}" if first is not None else "never trained")
    result.add("ranker_auc_week8", aucs[-1], 0.75, split="sim", n=seeds)
    result.add("ranker_beats_rule_score", (aucs[-1] - rule_auc) if aucs[-1] is not None and rule_auc else None, 0.0,
               op=">=", split="sim", n=seeds, detail=f"rule score AUC {rule_auc:.3f}" if rule_auc else "")
    problems = [p for run_ in lessons for p in run_["problems"]]
    true_active = [run_["weekly"][-1]["true_active"] for run_ in lessons]
    false_active = sum(w["false_active"] for run_ in lessons for w in run_["weekly"])
    naive = sum(len(run_["naive_false"]) for run_ in lessons)
    result.add("lessons_promoted_only_with_real_support", float(not problems), 1.0, split="sim", n=len(lessons),
               detail=problems[0] if problems else "")
    early_weeks = sorted({w + 1 for run_ in lessons for w, wk in enumerate(run_["weekly"]) if wk["false_active"]})
    result.add("lessons_false_promoted", float(false_active), 0.0, op="<=", split="sim", n=len(lessons),
               detail=f"false lessons active (summed over weeks and seeds), in weeks {early_weeks or 'none'}; a naive "
                      f"'promote at first support' rule would have promoted {naive} false lesson(s)")
    result.add("lessons_true_promoted_by_week8", sum(true_active) / (len(TRUE_LESSONS) * len(lessons)), 1.0,
               split="sim", n=len(lessons))
    for p in problems[:20]:
        result.fail("sim", "lessons", p)
    result.info.update({
        "weeks": list(range(1, WEEKS + 1)),
        "bandit": {"regret": _round(regret), "baseline_regret": _round(baseline), "best_template_share": _round(best),
                   "best_hook_share": _round(best_hook), "posterior_picks_best": _round(posterior),
                   "best_arm": f"{BEST_TEMPLATE} + {BEST_HOOK} (p={BEST_P:.2f}); random average p={RANDOM_P:.3f}",
                   "emails_per_week": EMAILS_PER_WEEK},
        "ranker": {"auc": _round(aucs), "labels": _round(labels), "rule_score_auc": round(rule_auc or 0, 3),
                   "chance": 0.5},
        "lessons": {"weekly": [_week_mean([r["weekly"][w] for r in lessons]) for w in weeks],
                    "naive_false_promotions": naive, "seeds": len(lessons)},
        "seeds": seeds, "first_seed": seed,
    })
    result.seconds = time.perf_counter() - started
    return result


def _round(values: list[float | None]) -> list[float | None]:
    return [None if v is None else round(float(v), 3) for v in values]


def _week_mean(rows: list[dict[str, Any]]) -> dict[str, float]:
    keys = rows[0].keys() if rows else []
    return {k: round(float(np.mean([r[k] for r in rows])), 2) for k in keys}


__all__ = ["BEST_P", "LyingReflection", "TASTE", "TEMPLATE_P", "TRUE_LESSONS", "bandit_run", "lessons_run",
           "ranker_run", "run"]
