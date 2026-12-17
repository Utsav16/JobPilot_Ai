"""From signals to a verdict (CONTRACTS §14, playbook verify_job).

    score = clamp(PRIOR + sum(weights), 0, 1)
    any hard scam signal            -> scam
    score >= 0.75                   -> verified
    score >= 0.45                   -> suspicious        (the owner decides; the opportunity is blocked)
    score <  0.45, thin evidence    -> unknown           (allowed to proceed, never auto-approved)
    score <  0.45, enough evidence  -> suspicious        (low trust is never "unknown", because unknown proceeds)

"Thin evidence" = fewer than two independent identity checks (DNS, RDAP age, site, search, funding) and no positive
board/careers-site match, with no strong negative signal (< 0.20 in total).
"""
from __future__ import annotations

from .phrases import HARD_CATEGORIES

PRIOR = 0.30
VERIFIED_AT = 0.75
SUSPICIOUS_AT = 0.45
STRONG_NEGATIVE = 0.20
HARD_SIGNALS = frozenset(HARD_CATEGORIES)
HARD_LABELS = {
    "fee_request": "asks the candidate to pay a fee, a deposit or for equipment",
    "crypto_request": "asks the candidate to send or buy crypto",
    "messaging_app_only": "contact only through a messaging app",
    "personal_email_hr": "recruiting from a personal email address",
    "no_interview_offer": "offers a job without an interview",
    "id_or_bank_request": "asks for ID numbers or bank details",
}


def score_of(signals: list[dict]) -> float:
    total = PRIOR + sum(float(s.get("weight") or 0.0) for s in signals)
    return round(min(1.0, max(0.0, total)), 3)


def enough_data(signals: list[dict]) -> bool:
    """A positive board/careers match, or at least two independent identity checks with an answer."""
    by = {s["signal"]: s for s in signals}
    if float(by.get("ats_official", {}).get("weight") or 0) > 0:
        return True
    checks = int(any(by.get(n, {}).get("value") is not None for n in ("domain_resolves", "domain_mx")
                     if n in by))
    checks += sum(1 for n in ("domain_age_days", "site_reachable", "search_presence")
                  if n in by and by[n].get("value") is not None)
    checks += int(bool(by.get("funding_known", {}).get("value")))
    return checks >= 2


STALE_DAYS = 180       # tuned on real postings (docs/TUNING.md): a 4.5-year-old post scored 0.78 and "verified"
STALE_REPOSTS = 3


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def stale(signals: list[dict]) -> bool:
    """Open more than STALE_DAYS or reposted STALE_REPOSTS+ times: a ghost-job risk that is never "verified"."""
    for s in signals:
        v = _number(s.get("value"))
        if v is None:
            continue
        if s["signal"] == "posting_age_days" and v > STALE_DAYS:
            return True
        if s["signal"] == "reposts" and v >= STALE_REPOSTS:
            return True
    return False


def decide(signals: list[dict]) -> tuple[str, float]:
    """(verdict, score) for a list of signals."""
    score = score_of(signals)
    if any(s["signal"] in HARD_SIGNALS and s.get("value") for s in signals):
        return "scam", score
    if score >= VERIFIED_AT:
        return ("suspicious", score) if stale(signals) else ("verified", score)
    if score >= SUSPICIOUS_AT:
        return "suspicious", score
    negative = -sum(min(float(s.get("weight") or 0.0), 0.0) for s in signals)
    if not enough_data(signals) and negative < STRONG_NEGATIVE:
        return "unknown", score
    return "suspicious", score


def label(s: dict) -> str:
    """Plain-words description of one signal for the owner."""
    n, v, w = s["signal"], s.get("value"), float(s.get("weight") or 0.0)
    if n in HARD_LABELS:
        return f"{HARD_LABELS[n]} (\"{v}\")"
    if n == "ats_official":
        return f"posted on {v}" if w > 0 else ("not on the company's own job board or careers site" if v is False
                                               else str(v))
    if n == "domain_resolves":
        return "the company domain exists" if v else "the company domain does not exist"
    if n == "domain_mx":
        return "the domain receives email (MX)" if v else "the domain has no mail server (no MX)"
    if n == "domain_age_days":
        return (f"domain registered about {int(v) // 365} year(s) ago" if int(v) >= 365
                else f"domain registered only {int(v)} days ago")
    if n == "site_reachable":
        return "the company website is up" if v else "the company website is unreachable"
    if n == "posting_age_days":
        return f"first seen {v} days ago" + (" (ghost-job risk)" if w < 0 else "")
    if n == "reposts":
        return f"reposted {v} time(s)"
    if n == "salary":
        return f"salary {v}"
    if n == "red_flag_phrases":
        return "warning phrases: " + "; ".join(str(x) for x in (v or [])[:2])
    if n == "search_presence":
        return f"{v} independent mention(s) in search results"
    if n == "news_red_flags":
        return "news: " + "; ".join(str(x) for x in (v or [])[:2])
    if n == "funding_known":
        return f"funding known ({v})"
    if n == "llm_red_flags":
        return ("the model flagged: " + "; ".join(str(x) for x in v[:2])) if isinstance(v, list) and v else str(v)
    if n == "prompt_injection":
        return "the post contains instructions aimed at AI checkers (ignored)"
    return str(v) if v not in (None, "", []) else n


def explain(signals: list[dict], verdict: str) -> str:
    """One plain sentence explaining the verdict (playbook: 'explain the verdict in one plain sentence')."""
    if verdict == "scam":
        hard = [label(s) for s in signals if s["signal"] in HARD_SIGNALS and s.get("value")]
        return "Scam signs: " + "; ".join(hard[:3]) + "."
    if verdict == "verified":
        good = sorted((s for s in signals if float(s.get("weight") or 0) > 0), key=lambda s: -float(s["weight"]))
        return "Looks real: " + "; ".join(label(s) for s in good[:3]) + "."
    bad = sorted((s for s in signals if float(s.get("weight") or 0) < 0), key=lambda s: float(s["weight"]))
    if verdict == "unknown":
        why = "; ".join(label(s) for s in bad[:2])
        return ("Not enough data to judge: no company board, domain or independent mention could be checked"
                + (f" ({why})" if why else "") + ".")
    return "Needs your review: " + ("; ".join(label(s) for s in bad[:3]) or
                                   "only weak evidence that the job is real") + "."


__all__ = ["HARD_LABELS", "HARD_SIGNALS", "PRIOR", "STRONG_NEGATIVE", "SUSPICIOUS_AT", "VERIFIED_AT", "decide",
           "enough_data", "explain", "label", "score_of"]
