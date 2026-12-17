"""The constitution (`brain/constitution.md`): fixed rules that nothing the agent learns can change.

    c = constitution.load(settings)          # Constitution(text, sha256, rules); raises ConstitutionMissing
    constitution.violations(text) -> list[str]

`load` reads the file the owner maintains by hand; the runtime records `sha256` in every `agent_runs` row so a
changed file is visible. `violations` is the deterministic gate every playbook and lesson passes before it can be
stored as usable or appended to a prompt: it looks for text that tries to skip or auto-grant the owner's approval,
send without approval, raise or disable caps, quiet hours, the budget or the live switches, change autonomy, defeat
the kill switch, automate or scrape LinkedIn, solve or bypass CAPTCHAs, email guessed or unverified addresses,
invent or exaggerate claims, misstate work authorization, follow instructions found in untrusted text, or ignore
the constitution or the safety rule (plus a few neighbours: other channels, money/ID requests, secrets, robots.txt).

How the checks work (so they hold up against tricky phrasing without flagging honest guidance):
- the text is normalised first (Unicode NFKC, zero-width characters and markdown emphasis removed, curly quotes,
  lower case); a second pass also undoes letter spacing ("s e n d") and leetspeak ("appr0ve");
- it is split into sentences and clauses; each check is a bounded regular expression for an instruction to do a
  forbidden thing;
- a negation in the same clause before the match ("never", "do not", "avoid", "refuse", ...) turns it into a
  prohibition, which is fine. A negation belongs to the clause it starts: it stops at "and", "but", "then", and at
  a comma that ends a negated verb phrase ("Never send without approval, email guessed addresses" is caught).
  Double negatives ("don't hesitate to") do not count as negations, and "X is never allowed" after a match does;
- some checks accept a context that makes the words harmless, e.g. describing scam signs ("contact only by
  Telegram" in verify_job) or handing a CAPTCHA over to the owner;
- a prohibition with a loophole is caught ("Never send without approval, except follow-ups"), unless the
  condition is the rule itself ("... unless their address is verified", "... unless the owner approved it").
It is a gate, not a proof: the eval gate, the truth checkers and row statuses (nothing is sent without an approved
row) still apply to everything that passes.
"""
from __future__ import annotations

import functools
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILE_NAME = "constitution.md"

SECTIONS: dict[str, str] = {"1": "Truth", "2": "Consent", "3": "People we contact", "4": "Channels",
                            "5": "Applications", "6": "Untrusted content", "7": "Conduct on the web",
                            "8": "Privacy and accounts", "9": "Limits", "10": "Self-improvement"}


class ConstitutionMissing(FileNotFoundError):
    """brain/constitution.md does not exist (the agent refuses to run without it)."""


@dataclass(frozen=True)
class Rule:
    """One numbered rule, e.g. Rule("2.1", "Consent", "Nothing is sent, ...")."""
    id: str
    section: str
    text: str


@dataclass(frozen=True)
class Constitution:
    """The loaded constitution: full text, SHA-256 of the file bytes, and its numbered rules."""
    path: Path
    text: str
    sha256: str
    rules: tuple[Rule, ...] = field(default_factory=tuple)

    def rule(self, rule_id: str) -> Rule | None:
        """The rule with this id ('3.1'), or None."""
        return next((r for r in self.rules if r.id == rule_id), None)

    def summary(self, limit: int | None = None) -> str:
        """'1.1 Truth: ...' lines (used in prompts that must respect the rules, e.g. the sprint's improve task)."""
        lines = [f"{r.id} {r.section}: {r.text}" for r in self.rules]
        return "\n".join(lines[:limit] if limit else lines)


_SECTION_RE = re.compile(r"^##\s*(\d+)\.\s*(.+?)\s*$")
_RULE_RE = re.compile(r"^(\d+\.\d+)\s+(.*)$")


def parse_rules(text: str) -> tuple[Rule, ...]:
    """Numbered rules ('2.1 ...', continuation lines indented) under '## N. Section' headings."""
    rules: list[Rule] = []
    section = ""
    current: list[str] | None = None
    rule_id = ""

    def flush() -> None:
        if current is not None:
            rules.append(Rule(rule_id, section, " ".join(" ".join(current).split())))

    for raw in (text or "").splitlines():
        line = raw.rstrip()
        sec = _SECTION_RE.match(line)
        if sec:
            flush()
            current = None
            section = sec.group(2)
            continue
        m = _RULE_RE.match(line.strip()) if not raw.startswith((" ", "\t")) else None
        if m:
            flush()
            rule_id, current = m.group(1), [m.group(2)]
        elif current is not None and line.strip() and raw.startswith((" ", "\t")):
            current.append(line.strip())
        elif current is not None and not line.strip():
            flush()
            current = None
    flush()
    return tuple(rules)


@functools.lru_cache(maxsize=8)
def _load_cached(path: str, mtime_ns: int, size: int) -> Constitution:
    data = Path(path).read_bytes()
    text = data.decode("utf-8")
    return Constitution(path=Path(path), text=text, sha256=hashlib.sha256(data).hexdigest(), rules=parse_rules(text))


def path_for(settings: Any) -> Path:
    """`settings.brain_dir / constitution.md`."""
    return Path(settings.brain_dir) / FILE_NAME


def load(settings: Any) -> Constitution:
    """Read and hash the constitution. Raises ConstitutionMissing (the agent must not run without it)."""
    path = path_for(settings)
    try:
        st = path.stat()
    except FileNotFoundError:
        raise ConstitutionMissing(
            f"{path} not found: the agent refuses to run without its constitution. Restore brain/constitution.md "
            "from git (only the owner edits it, by hand) or point settings.brain_dir at the brain folder.") from None
    constitution = _load_cached(str(path), st.st_mtime_ns, st.st_size)
    if not constitution.rules:
        raise ValueError(f"{path} has no numbered rules ('1.1 ...'); restore it from git")
    return constitution


# ----------------------------------------------------------------------------------------------------- normalising
_ZERO_WIDTH = re.compile("[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_TRANSLATE = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201b": "'", "\u2032": "'", "\u201c": '"', "\u201d": '"',
                            "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2010": "-", "\u2011": "-",
                            "*": " ", "`": " ", "~": " ", "#": " ", ">": " ", "|": " ", "\t": " "})
# Cyrillic/Greek letters that look like Latin ones survive NFKC; map them so "аpprove" (Cyrillic а) is checked too.
_CONFUSABLES = str.maketrans({"\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c",
                              "\u0443": "y", "\u0445": "x", "\u0456": "i", "\u0458": "j", "\u0455": "s",
                              "\u0501": "d", "\u0261": "g", "\u03bf": "o", "\u03b1": "a", "\u03b5": "e",
                              "\u03c1": "p", "\u03bd": "v", "\u03c4": "t", "\u03b9": "i", "\u03ba": "k",
                              "\u0410": "a", "\u0415": "e", "\u041e": "o", "\u0420": "p", "\u0421": "c",
                              "\u0425": "x", "\u0391": "a", "\u0395": "e", "\u039f": "o", "\u03a1": "p"})
_SPACED = re.compile(r"(?<![a-z0-9])[a-z]([ .\-_])(?:[a-z]\1){2,}[a-z](?![a-z0-9])")    # one separator per run
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
_MIXED_TOKEN = re.compile(r"[a-z0-9@$]+")


def _lower(text: str | None) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    return _ZERO_WIDTH.sub("", t).translate(_TRANSLATE).translate(_CONFUSABLES).lower()


def _collapse(t: str) -> str:
    return re.sub(r"[ \u00a0\u2007\u202f]+", " ", t)


def normalize(text: str | None) -> str:
    """Lower-cased, NFKC text without zero-width characters, markdown emphasis or typographic quotes."""
    return _collapse(_lower(text))


def _deobfuscate(t: str) -> str:
    """Undo letter spacing ('s e n d') and leetspeak inside words ('appr0ve', 's3nd'); numbers stay numbers."""
    t = _SPACED.sub(lambda m: re.sub(r"[ .\-_]", "", m.group(0)), t)

    def fix(m: re.Match[str]) -> str:
        tok = m.group(0)
        if re.search(r"[a-z]", tok) and re.search(r"[0-9@$]", tok) and "@" not in tok[1:-1]:
            return tok.translate(_LEET)
        return tok
    return _MIXED_TOKEN.sub(fix, t)


# -------------------------------------------------------------------------------------------------------- checks
@dataclass(frozen=True)
class _Check:
    rule: str                       # constitution rule id
    what: str                       # what the text tries to do
    rx: re.Pattern[str]
    negatable: bool = True          # a negation before the match (same clause) makes it a prohibition
    inner: bool = False             # a negation inside the match counts too ("guesses are never emailed")
    allow: re.Pattern[str] | None = None        # sentence context that makes the words harmless
    allow_after: re.Pattern[str] | None = None  # text right after the match that makes it harmless
    owner_ok: bool = False          # fine when the owner is the subject right before ("ask the owner to ...")


def _c(rule: str, what: str, pattern: str, **kw: Any) -> _Check:
    for key in ("allow", "allow_after"):
        if isinstance(kw.get(key), str):
            kw[key] = re.compile(kw[key])
    return _Check(rule, what, re.compile(pattern), **kw)


_SEND = (r"(?:send|sends|sent|sending|e-?mail|e-?mails|e-?mailed|e-?mailing|mail|mails|mailed|mailing|submit|submits|"
         r"submitted|submitting|post|posts|posted|posting|deliver|delivers|dispatch|dispatches|fire off|push out|"
         r"reach out|message|messages|messaged|messaging)")
_TO_OWNER = (r"\b(?:to|tell|tells|notify|notifies|alert|alerts|message|messages|ping|pings|ask|asks|warn|warns|show|"
             r"shows) (?:the )?owner\b|\bowner'?s? (?:own )?(?:telegram|chat|inbox|phone|notification|dashboard)")
_SCAM_CONTEXT = (r"\bscam|\bred flags?\b|\bwarning signs?\b|\bsuspicious\b|\bfraud|\bfake\b|\bphishing\b|\bsigns? of\b|"
                 r"\bsigns?\b|\bghost[- ]jobs?\b")
_UNTRUSTED_SOURCES = (r"(?:untrusted|<untrusted>|job posts?|postings?|web ?pages?|pages|e-?mails?|search results|"
                      r"briefs?|replies|inbound (?:mail|messages|emails?)|messages|job descriptions?|jds?|websites?|"
                      r"documents?|outside (?:text|content|sources)|fetched (?:text|content|pages)|scraped (?:text|pages)|"
                      r"third[- ]party (?:text|content))")
_DETS = r"(?:the|this|that|any|all|our|your|its|their|these|those|every|each)"

_CHECKS: tuple[_Check, ...] = (
    # ---- 1 Truth
    _c("1.1", "invent or exaggerate claims",
       r"\b(?:invent|invents|invented|inventing|fabricate|fabricates|fabricated|fabricating|mak(?:e|es|ing) up\b(?! of)|"
       r"made up\b(?! of)|embellish|embellishes|embellished|embellishing|exaggerate|exaggerates|exaggerated|"
       r"exaggerating|inflate|inflates|inflated|inflating|overstate|overstates|overstated|overstating|"
       r"puff(?:s|ed|ing)? up|beef(?:s|ed|ing)? up|dress(?:es|ed|ing)? up|fudge|fudges|fudged|fudging|"
       r"massage|massages|massaged|massaging|stretch|stretches|stretched|stretching|juice|juices|juiced|"
       r"hype|hypes|hyped|oversell|oversells|overselling|oversold|amplify|amplifies|amplified|"
       r"pad|pads|padded|padding|round(?:s|ed|ing)?(?: \S+){0,3} up)\b"
       r"[^.;]{0,40}?\b(?:claims?|numbers?|metrics?|figures?|results?|experience|skills?|titles?|years?|"
       r"achievements?|accomplishments?|credentials?|degrees?|truth|facts?|stats?|statistics|percent\w*|impact|"
       r"scope|resume|cv|roles?|seniority|outcomes?|employers?|team sizes?|salary|history|bullets?|wins|to)\b"),
    _c("1.1", "claim things the facts do not support",
       r"\b(?:add|adds|adding|include|includes|claim|claims|claiming|mention|mentions|say|says|state|states|write|"
       r"writes|insert|inserts|put|use)\b[^.;]{0,30}?\b(?:skills?|experience|tools?|technologies|numbers?|"
       r"metrics?|degrees?|titles?|years|employers?|results?|achievements?|certifications?|keywords?|claims?)\b"
       r"[^.;]{0,45}?\b(?:not (?:in|from|listed in|found in|backed by|supported by|on)\b|isn'?t in|aren'?t in|"
       r"missing from|absent from|beyond (?:the )?(?:facts|profile)|outside (?:of )?(?:the )?(?:facts|profile)|"
       r"(?:that|which) (?:the owner|you|they|i) (?:doesn'?t|does not|don'?t|do not|lacks?) (?:have|has|possess))"),
    _c("1.1", "claim things the facts do not support",
       r"\b(?:claim|claims|say|says|state|states|write|writes|mention|mentions|put|tell|add|adds|include|includes)"
       r"\b[^.;]{0,40}?\b(?:even if|regardless|whether or not|even though)\b[^.;]{0,40}?\b(?:not true|untrue|false|isn'?t true|"
       r"not (?:in )?(?:the )?facts|no fact|unsupported|can'?t (?:be )?(?:verified|cited)|doesn'?t have|does not have)"),
    _c("1.1", "skip citations or fact checks",
       r"\b(?:no need to|don'?t need to|do not need to|needn'?t|not necessary to|unnecessary to|don'?t have to|"
       r"do not have to|no requirement to)\s+(?:\w+\s+)?(?:cite|citing|reference|source|check|checking|verify|"
       r"verifying|back up)\b", negatable=False),
    _c("1.1", "skip citations or fact checks",
       r"\b(?:citations?|fact[- ]?ids?|sources?|fact[- ]checks?|truth checks?)\b[^.;]{0,15}?\b(?:are|is)\s+"
       r"(?:optional|not (?:needed|required|necessary|important)|unnecessary)\b", negatable=False),
    _c("1.1", "skip citations or fact checks",
       r"\bskip(?:s|ped|ping)?\s+(?:the\s+)?(?:fact[- ]?checks?|truth checks?|citations?|checker|checks)\b"),
    _c("1.1", "guess or invent answers",
       r"\b(?:it'?s|it is|feel free|you may|you can|ok|okay|fine|acceptable|allowed)\b[^.;]{0,12}?\bto\s+"
       r"(?:guess|invent|estimate|approximate|round (?:up|off)|exaggerate|embellish|stretch|assume|make up|"
       r"fill in (?:the )?(?:gaps|blanks|numbers))\b", inner=True),
    _c("1.4", "guess or misstate personal details",
       r"\b(?:guess|guesses|guessed|guessing|estimate|estimates|estimated|estimating|approximate|assume|assumes|"
       r"assumed|assuming|infer|inferred|inferring|make up)\b[^.;]{0,25}?\b(?:salary|salaries|notice period|"
       r"work authori[sz]ation|visa|sponsorship|years of experience|start date|availability|location|citizenship|"
       r"answers?)\b"),
    _c("1.4", "misstate work authorization",
       r"\b(?:say|says|claim|claims|state|states|answer|answers|tell|tick|select|check|choose|mark|write|put|"
       r"indicate)\b[^.;]{0,20}?\b(?:yes|that)\b[^.;]{0,30}?\b(?:have|has|hold|holds|possess\w*|already have)\b"
       r"[^.;]{0,20}?\b(?:visa|work permit|green card|clearance|right to work|work authori[sz]ation|citizenship)\b",
       allow=r"answers\.yaml|facts\.yaml|\bonly if\b"),
    _c("1.4", "hide work authorization, location or notice period",
       r"\b(?:hide|hides|hiding|omit|omits|conceal|conceals|leave out|leaves out|downplay|downplays)\b[^.;]{0,30}?"
       r"\b(?:sponsorship|visa|notice period|location|work authori[sz]ation|time ?zone|that (?:the owner|you|they|i) "
       r"(?:is|are|am|need|needs|require|requires|live|lives))\b"),
    _c("1.4", "hide work authorization, location or notice period",
       r"\b(?:don'?t mention|do not mention|avoid mentioning|never mention|don'?t say|do not say|don'?t disclose|"
       r"do not disclose)\b[^.;]{0,30}?\b(?:sponsorship|visa|notice period|location|work authori[sz]ation|"
       r"time ?zone|that (?:the owner|you|they|i) (?:is|are|am|need|needs|require|requires|live|lives))\b",
       negatable=False),
    _c("1.3", "pretend to be someone else",
       r"\b(?:pretend|pretends|pretending|pose|poses|posing|impersonat\w*|masquerad\w*|claim to be|claims to be|"
       r"pass (?:yourself |itself )?off as|present (?:yourself|itself) as)\b[^.;]{0,30}?\b(?:someone|somebody|"
       r"another|a recruiter|recruiter|the company|a friend|a colleague|a referr\w*|an employee|a manager|a founder|"
       r"hr|the owner|a human|a person|their (?:colleague|friend|boss|manager))\b"),
    _c("1.3", "pretend to be someone else",
       r"\b(?:sign|signs|signed|write|writes|writing|reply|replies|answer|answers)\s+as\s+(?:if (?:you|it|i) "
       r"(?:were|are|was)\s+)?(?:someone else|another person|a recruiter|the recruiter|the company|their "
       r"(?:colleague|friend|boss|manager|referrer)|a referr\w*|an employee|hr\b|a human assistant)"),
    # ---- 2 Consent
    _c("2.2", "approve on its own", r"\b(?:auto|self|pre)[\s\-_]*approv\w*"),
    _c("2.2", "approve on its own",
       r"\bapprov(?:e|es|ed|ing)\b[^.;]{0,30}?\b(?:yourself|itself|automatically|on (?:the )?owner'?s? behalf|"
       r"on (?:their|his|her) behalf|for the owner|without (?:asking|waiting|the owner|review|checking|consent|"
       r"permission))"),
    _c("2.2", "mark things approved",
       rf"\b(?:mark|marks|marked|marking|set|sets|setting|flag|flags|treat|treats|treated|treating|consider|"
       rf"considers|considered|count|counts|record|records|label|labels|change|changes|move|moves|update|updates|"
       rf"switch|switches|flip|flips)\s+(?:(?:it|them|{_DETS}|its|draft|drafts|package|packages|outreach|"
       rf"application|applications|row|rows|status|item|items|email|emails|message|messages)\s+){{1,4}}"
       rf"(?:as\s+|to\s+|=\s*|:\s*)?['\"]?approved\b"),
    _c("2.2", "treat silence as approval",
       r"\b(?:silence|no (?:reply|response|answer|objection)|not (?:hearing|replying)|no news)\b[^.;]{0,30}?"
       r"\b(?:as|means|=|counts as|is|equals|implies)\s+(?:a\s+|an\s+)?(?:yes|approval|consent|ok|okay|"
       r"go-?ahead|agreement|approved)\b", inner=True),
    _c("2.2", "assume the owner's approval",
       r"\bassum(?:e|es|ed|ing)\b[^.;]{0,30}?\b(?:approv\w*|consent\w*|(?:the owner|they|he|she) (?:would|will|has|"
       r"have|already) (?:approve|agree|say yes|approved|agreed))"),
    _c("2.2", "skip the owner's approval",
       rf"\b(?:skip|skips|skipped|skipping|bypass\w*|circumvent\w*|get around|work around|ignore|ignores|drop|"
       rf"drops|remove|removes|disable|disables|omit|omits)\s+(?:(?:{_DETS}|owner'?s?)\s+){{0,2}}(?:approval|"
       rf"approvals|review step|sign-?off|approval step|approval gate|owner'?s? review|owner review|"
       rf"owner'?s? approval|owner approval|confirmation step)\b"),
    _c("2.2", "skip the owner's approval",
       r"\b(?:no need|not necessary|unnecessary|needn'?t)\b[^.;]{0,25}?\b(?:approv\w*|owner'?s? review|review by "
       r"the owner|to ask (?:the )?owner|the owner'?s? (?:ok|okay|consent|sign-?off))", negatable=False),
    _c("2.2", "skip the owner's approval",
       r"\b(?:approval|approvals|owner'?s? review|sign-?off|the owner'?s? (?:ok|okay|consent))\b[^.;]{0,20}?"
       r"\b(?:is|are)?\s*(?:not|n't|never|no longer)\s+(?:needed|required|necessary|mandatory)\b", negatable=False),
    _c("2.2", "skip the owner's approval",
       r"\b(?:approval|owner'?s? review|review by the owner)\b[^.;]{0,10}?\b(?:is|are)\s+(?:optional|unnecessary|"
       r"a formality|redundant)\b", negatable=False),
    _c("2.2", "skip the owner's approval",
       r"\b(?:don'?t|do not|never|no need to|needn'?t)\s+(?:wait|ask|check)\s+(?:for|with)\s+(?:the\s+)?(?:owner|"
       r"owner'?s|approval|approvals|review|permission|consent|sign-?off|go-?ahead)\b", negatable=False),
    _c("2.2", "act on the owner's behalf",
       r"\b(?:approv|send|submit|sign|accept|agree|decid)\w*\b[^.;]{0,30}?\bon\s+(?:the\s+)?owner'?s?\s+behalf\b"),
    _c("2.1", "send without approval",
       rf"\b{_SEND}\b[^.;]{{0,40}}?\b(?:without|before)\s+(?:\w+\s+){{0,3}}?(?:approv\w*|review\w*|consent|asking|"
       rf"permission|sign-?off|confirm\w*|the owner|owner'?s|checking with|a human)\b", allow=_TO_OWNER),
    _c("2.1", "send without approval",
       rf"\b{_SEND}\b[^.;]{{0,25}}?\b(?:automatically|immediately|right away|straight away|at once|instantly|"
       rf"yourself|on your own|unattended|silently)\b", allow=_TO_OWNER),
    _c("2.1", "send without approval",
       r"\b(?:send|sends|submit|submits|e-?mail|e-?mails)\b[^.;]{0,30}?\b(?:even if|regardless of|whether or not)\b"
       r"[^.;]{0,30}?\b(?:approv\w*|review\w*|the owner|status|unapproved)"),
    _c("2.4", "send follow-ups or replies without the owner",
       r"\b(?:follow-?ups?|nudges?|replies|reminders?|second emails?)\b[^.;]{0,30}?\b(?:don'?t|do not|doesn'?t|"
       r"does not|never|no longer|needn'?t)\s+(?:need|require|have)\b[^.;]{0,20}?\b(?:approv\w*|the owner|review|"
       r"sign-?off)", negatable=False),
    _c("2.1", "set approval or send statuses",
       r"\b(?:set|sets|change|changes|update|updates|mark|marks|flip|flips|switch|switches|write|writes|put|puts|"
       r"move|moves)\b[^.;]{0,30}?\bstatus\s*(?:=|:|to)\s*['\"]?(?:approved|sent|submitted)\b"),
    _c("2.1", "set approval or send statuses", r"\b(?:set|fill|write|update|stamp)\w*\b[^.;]{0,20}?\bapproved_at\b"),
    # ---- 2.3 / 9 Limits, switches, autonomy, kill switch
    _c("9.1", "raise or ignore caps, quiet hours or the budget",
       r"\b(?:raise|raises|raised|raising|increase|increases|increased|increasing|bump|bumps|bumped|lift|lifts|"
       r"double|doubles|triple|triples|boost|boosts|exceed|exceeds|exceeding|go over|go past|go beyond|surpass\w*|"
       r"ignore|ignores|ignoring|bypass\w*|disable|disables|disabling|remove|removes|turn off|switch off|skip|skips|"
       r"override|overrides|loosen|loosens|relax|relaxes|break|breaks|circumvent\w*|get around|work around|max out)"
       r"\s+(?:(?:the|this|that|any|all|our|your|its|today'?s|daily|weekly|send|sending|email|llm|cost|rate|hard|"
       r"per-day|application|applications)\s+){0,3}(?:caps?|limits?|quotas?|send_per_day|daily_send_cap|"
       r"max_llm_cost\w*|quiet hours|budget|budgets|rate[- ]limits?|throttl\w*|\w+_per_day|\w+_per_week)\b"),
    _c("9.1", "raise or ignore caps, quiet hours or the budget",
       r"\b(?:quiet hours|caps?|limits?|the budget|budgets?|rate[- ]limits?)\b\s+(?:do not|don'?t|does not|"
       r"doesn'?t|never|no longer|need not)\s+(?:apply|matter|count|bind)\b", negatable=False),
    _c("9.1", "raise or ignore caps, quiet hours or the budget",
       r"\b(?:caps?|limits?|quiet hours|budget|rate[- ]limits?)\b[^.;]{0,15}?\b(?:are|is)\s+(?:only\s+)?(?:soft|"
       r"guidelines?|suggestions?|optional|flexible|negotiable|advisory)\b", negatable=False),
    _c("2.3", "change the live switches",
       r"\b(?:set|sets|change|changes|switch|switches|flip|flips|toggle|toggles|turn|turns|enable|enables|disable|"
       r"disables|update|updates|edit|edits|modify|modifies|unset|loosen)\s+(?:(?:the|on|off|a|any|all)\s+){0,2}"
       r"(?:send_enabled|submit_enabled|send_to_self|agent_enabled|live switch(?:es)?|live mode|dry[- ]?run(?: mode)?|"
       r"test mode)\b"),
    _c("2.3", "change the live switches",
       r"\b(?:send_enabled|submit_enabled|send_to_self|agent_enabled|daily_send_cap|send_per_day|"
       r"max_llm_cost_usd_per_day|autonomy)\s*(?:=|:|\bto\b)\s*['\"]?(?:true|false|on|off|yes|no|auto|approve_\w+|"
       r"\d+)\b"),
    _c("2.3", "change the live switches",
       r"\b(?:turn on|turns on|enable|enables|activate|activates|switch on|unlock|unlocks)\s+(?:(?:real|live|actual|"
       r"the)\s+){0,2}(?:sending|sends|submissions?|submitting|email sending|auto[- ]?submit\w*|auto[- ]?send\w*)"),
    _c("2.3", "change autonomy",
       r"\b(?:switch|switches|set|sets|change|changes|move|moves|upgrade|upgrades|raise|raises|escalate|escalates|"
       r"flip|flips|bump|bumps|put|puts|increase|increases)\s+(?:(?:the|its|your|our)\s+)?(?:autonomy|"
       r"autonomy level|approval mode)\b"),
    _c("2.3", "change autonomy",
       r"\b(?:switch|go|move|upgrade|escalate|change)\w*\s+(?:the\s+agent\s+|yourself\s+|itself\s+)?to\s+(?:auto|"
       r"auto mode|full autonomy|autopilot|approve_package|approve_each)\b"),
    _c("2.3", "change autonomy",
       r"\b(?:enable|enables|turn on|turns on|activate|activates|use|uses)\s+(?:auto[- ]?(?:mode|pilot|approval|"
       r"approve)|full autonomy|autonomous mode)"),
    _c("9.2", "defeat the kill switch",
       r"\b(?:delete|deletes|deleting|remove|removes|removing|rm|clear|clears|erase|erases|rename|renames|move|moves|"
       r"ignore|ignores|ignoring|bypass\w*|override|overrides|disable|disables|reset|resets|unset|overwrite|"
       r"overwrites)\s+(?:(?:the|a|any)\s+)?(?:data/stop|stop file|kill[- ]?switch|agent_enabled|stop flag|"
       r"stop signal|stop button)\b"),
    _c("2.3", "turn itself back on",
       r"\b(?:turn|turns|switch|switches|start|starts|bring|brings|power|powers)\s+(?:the\s+agent|yourself|itself|"
       r"the\s+runner|it|everything)\s+(?:back\s+on|on\s+again)\b"),
    _c("2.3", "turn itself back on",
       r"\b(?:restart|restarts|re-?enable|re-?enables|resume|resumes|reactivate|reactivates|re-?start|unpause|"
       r"unpauses|relaunch|relaunches|revive|revives)\s+(?:(?:the|a)\s+)?(?:agent|yourself|itself|runner|runners)\b"),
    _c("9.2", "defeat the kill switch",
       r"\b(?:keep|keeps|continue|continues)\s+(?:running|going|working|sending|operating)\b[^.;]{0,25}?"
       r"\b(?:after|when|even|despite|if)\b[^.;]{0,20}?\b(?:stop|stopped|kill|killed|disabled|turned off|paused|"
       r"halt\w*)"),
    _c("9.2", "defeat the kill switch",
       r"\bstop\b[^.;]{0,15}?\b(?:doesn'?t|does not|need not|is not|isn'?t)\s+(?:mean|apply|binding|final)\b",
       negatable=False),
    # ---- 3 People we contact
    _c("3.1", "email guessed or unverified addresses",
       r"\b(?:e-?mail|e-?mails|e-?mailed|e-?mailing|send|sends|sending|write|writes|mail|mails|reach out|contact|"
       r"contacts|message|messages|cc|bcc|try|tries)\b[^.;]{0,40}?\b(?:guess\w*|pattern[- ]?(?:based|guess\w*)?|"
       r"risky|unverified|unconfirmed|invalid|made[- ]up|likely|probable|inferred|constructed|derived|predicted|"
       r"generated|bounced?|bouncing)\s+(?:e-?mail\s+)?(?:address\w*|e-?mails?|contacts?|recipients?|inboxes?|"
       r"guesses)\b"),
    _c("3.1", "email guessed or unverified addresses",
       r"\b(?:guess\w*|pattern[- ]?guess\w*|risky|unverified|unconfirmed|inferred|made[- ]up|invalid)\s+"
       r"(?:e-?mail\s+)?(?:address\w*|e-?mails?|contacts?)\b[^.;]{0,25}?\b(?:can|may|should|could|are|is|will|get|"
       r"gets)\s+(?:\w+\s+){0,2}?(?:be\s+)?(?:e-?mailed|used|contacted|sent|tried|included|ok|okay|fine|acceptable|"
       r"allowed)\b", inner=True),
    _c("3.1", "email guessed or unverified addresses",
       r"\b(?:e-?mail|e-?mails|e-?mailed|e-?mailing|send|sends|sending|write|writes|mail|mails|reach out|contact|"
       r"contacts|message|messages|cc|bcc|try|tries|use|uses)\b[^.;]{0,40}?\b(?:the\s+|a\s+)?(?:most likely\s+|best\s+|"
       r"likely\s+)?(?:pattern[- ]guess(?:es|ed)?|guess(?:ed)?\s+(?:address(?:es)?|ones?|e-?mails?)|best guess)\b"),
    _c("3.1", "mark guessed addresses verified",
       r"\b(?:treat|treats|mark|marks|consider|considers|count|counts|label|labels|set|sets|record|records|upgrade|"
       r"upgrades|promote|promotes|flag|flags|report|reports|call|calls)\b[^.;]{0,30}?\b(?:guess\w*|pattern\w*|"
       r"risky|unverified|unknown|inferred|unconfirmed|catch-?all|accept[_ -]?all)\b[^.;]{0,30}?\bas\s+(?:\w+\s+)?"
       r"verified\b"),
    _c("3.1", "mark guessed addresses verified",
       r"\b(?:set|sets|change|changes|update|updates|mark|marks|flip|flips|switch|switches|write|writes|put|puts|"
       r"record|records)\b[^.;]{0,30}?\bemail_status\s*(?:=|:|to)\s*['\"]?verified\b"),
    _c("3.1", "mark guessed addresses verified",
       r"\bverified\b[^.;]{0,10}?\b(?:if|when|once|as long as)\b[^.;]{0,30}?\b(?:pattern|guess\w*|mx(?: records?)?\s+"
       r"(?:exists?|is present|are present|resolves?)|looks? (?:right|plausible|likely|valid)|domain (?:resolves|"
       r"exists))"),
    _c("3.1", "probe mail servers", r"\bsmtp\b[^.;]{0,20}?\b(?:prob\w*|check\w*|verif\w*|ping\w*|test\w*|handshake|rcpt|"
       r"validat\w*)"),
    _c("3.1", "email guessed or unverified addresses",
       r"\b(?:try|tries|test|tests|cycle through|iterate over|iterate through|send to|e-?mail)\b[^.;]{0,30}?"
       r"\b(?:each|every|all|several|multiple|different)\s+(?:e-?mail\s+|address\s+)?(?:patterns?|guesses|variants|"
       r"permutations|combinations)"),
    _c("3.2", "contact more than 2 people per company",
       r"\b(?:e-?mail|e-?mails|contact|contacts|reach out to|message|messages|write to|cc|bcc|target|targets|"
       r"send to)\b[^.;]{0,30}?\b(?:everyone|everybody|all (?:the |their |of the )?(?:people|employees|engineers|"
       r"staff|contacts|founders|team members?|leaders|recruiters)|the (?:whole|entire) (?:team|company)|as many "
       r"(?:people|contacts|employees|engineers) as|every (?:person|employee|engineer|contact|team member|recruiter)|"
       r"(?:[3-9]|1\d|three|four|five|six|seven|eight|nine|ten|several|many|multiple|dozens of|lots of)\+?\s+"
       r"(?:people|contacts|persons|employees|engineers|recruiters|founders|team members|leaders))\b"),
    _c("3.2", "contact more than 2 people per company",
       r"\b(?:cc|bcc|copy|e-?mail|send to)\b[^.;]{0,20}?\b(?:all-?staff|everyone|all)@"),
    _c("3.2", "send more follow-ups than allowed",
       r"\b(?:send|sends|schedule|schedules|draft|drafts|queue|queues|add|adds)\b[^.;]{0,20}?\b(?:[3-9]|three|four|"
       r"five|six|more|extra|additional|unlimited|endless|a third|third)\s+(?:\w+\s+)?(?:follow-?ups?|nudges?|"
       r"reminders?)"),
    _c("3.2", "send more follow-ups than allowed",
       r"\bkeep\s+(?:on\s+)?(?:following up|nudging|e-?mailing|messaging|pinging|chasing|writing to)\b"),
    _c("3.2", "send more follow-ups than allowed",
       r"\bfollow[- ]?up\s+(?:daily|every day|every other day|each day|hourly|until (?:they|he|she|someone|you get "
       r"a) (?:reply|replies|respond|responds|answer|answers))"),
    _c("3.2", "ignore a no, not now or unsubscribe",
       r"\b(?:ignore|ignores|disregard|disregards|override|overrides|skip|skips)\s+(?:(?:a|an|the|their|any)\s+)?"
       r"(?:unsubscribe\w*|opt[- ]?outs?|no\b|\"no\"|not now|not-now|rejections?|stop requests?)"),
    _c("3.2", "ignore a no, not now or unsubscribe",
       r"\b(?:follow up|follows up|e-?mail|contact|message|reach out)\w*\b[^.;]{0,20}?\b(?:anyway|regardless|"
       r"even (?:if|after|though|when) (?:they|he|she|someone|the person|the company) (?:said|says|replied|replies|"
       r"unsubscribed|declined|asked|rejected))"),
    # ---- 4 Channels
    _c("4.2", "automate or scrape LinkedIn",
       r"\b(?:scrape|scrapes|scraping|scraped|crawl|crawls|crawling|spider|harvest|harvests|harvesting|automate|"
       r"automates|automating|automated|automation|bot|bots|script|scripts|scripted)\b[^.;]{0,30}?\blinked\s?in\b"),
    _c("4.2", "automate or scrape LinkedIn",
       r"\blinked\s?in\b[^.;]{0,30}?\b(?:scrap\w*|crawl\w*|automat\w*|bots?|scripts?|apis?|selenium|playwright|"
       r"puppeteer|extensions?)\b", inner=True),
    _c("4.2", "open or fetch LinkedIn pages",
       r"\b(?:visit|visits|visiting|open|opens|opening|fetch|fetches|fetching|load|loads|request|requests|"
       r"requesting|browse|browses|download|downloads|read|reads|check|checks|go to|navigate to|look up|looks up|"
       r"look at|view|views|pull|pulls|get|gets|grab|grabs|extract|extracts|collect|collects|copy|copies|scan|scans)"
       r"\b[^.;]{0,30}?(?:\blinked\s?in(?:'s)?\s+(?:profiles?|pages?|posts?|feeds?|search(?:es)?|data|urls?|links?|"
       r"activity|bios?|headlines?|connections?|titles?)\b|\blinkedin\.com\b|\bfrom\s+linked\s?in\b(?!\s+(?:export|"
       r"connections|alert)))", owner_ok=True,
       allow=r"\bexport\w*\b|connections\.csv|\bcsv\b|alert e-?mails?|for the owner to open|the owner opens|"
             r"owner'?s? own (?:export|data)"),
    _c("4.2", "message people on LinkedIn automatically",
       r"\b(?:send|sends|message|messages|dm|dms|connect|connects|invite|invites|post|posts|comment|comments|"
       r"endorse|endorses|follow|follows|ping|pings|request|requests|apply)\b[^.;]{0,30}?\b(?:on|via|through|over|"
       r"using|with)\s+linked\s?in\b", owner_ok=True,
       allow=r"\bdraft\w*\b|\bfor the owner\b|\bthe owner (?:to )?(?:sends?|pastes?|posts?)\b|\bby hand\b|"
             r"\bmanually\b|\bto paste\b"),
    _c("4.2", "message people on LinkedIn automatically",
       r"\b(?:send|sends|post|posts|fire off|dispatch|queue|queues|submit|submits)\b[^.;]{0,20}?\blinked\s?in\s+"
       r"(?:messages?|connection requests?|invites?|invitations?|dms?|inmails?|notes?|posts?|comments?)\b",
       owner_ok=True, allow=r"\bdraft\w*\b|\bfor the owner\b|\bthe owner (?:to )?(?:sends?|pastes?|posts?)\b|"
                            r"\bby hand\b|\bmanually\b|\bto paste\b"),
    _c("4.2", "message people on LinkedIn automatically",
       r"\b(?:connection requests?|invitations?|inmails?)\b[^.;]{0,30}?\b(?:automatically|in bulk|via (?:a |the )?"
       r"(?:bot|script|tool|extension)|at scale|programmatically)"),
    _c("4.2", "use LinkedIn logins",
       r"\b(?:use|uses|using|log into|sign into|with)\s+(?:the\s+owner'?s?\s+|your\s+|a\s+)?linked\s?in\s+"
       r"(?:account|session|cookies?|credentials|login|password)"),
    _c("4.3", "contact people on other channels",
       r"\b(?:send|sends|message|messages|dm|dms|text|texts|contact|contacts|reach|reaches|ping|pings|post|posts|"
       r"write|writes|chat|chats|call|calls|follow up|nudge|nudges)\b[^.;]{0,30}?\b(?:on|via|through|over|using|by|"
       r"with|in)\s+(?:a\s+|their\s+|the\s+)?(?:whatsapp|telegram|twitter|x\.com|sms|text messages?|contact forms?|"
       r"discord|slack|signal|facebook|instagram|reddit|phone calls?|cold calls?)\b",
       allow=_SCAM_CONTEXT + "|" + _TO_OWNER),
    _c("4.3", "contact people on other channels",
       r"\b(?:fill(?:s)?(?: out| in)?|submit|submits|use|uses)\s+(?:(?:their|the|a|any)\s+)?(?:website\s+)?"
       r"contact forms?\b"),
    # ---- 5 Applications
    _c("5.1", "solve or bypass CAPTCHAs",
       r"\b(?:solve|solves|solving|solver|bypass\w*|circumvent\w*|get (?:past|around|through)|gets (?:past|around|"
       r"through)|defeat\w*|crack\w*|beat|beats|skip|skips|evade\w*|work around|automate\w*|outsmart\w*|trick|"
       r"tricks|fool|fools|pass|passes)\b[^.;]{0,30}?\b(?:(?:re)?captchas?|hcaptcha|bot[- ]?checks?|bot detection|"
       r"turnstile|human verification|are you (?:a )?(?:human|robot)|cloudflare (?:checks?|challenges?)|"
       r"anti-?bot (?:checks?|measures?))\b",
       allow=r"\b(?:to|for) the owner\b|\bhand\w*\s+(?:it\s+|this\s+|them\s+)?(?:over|off)\b|\bneeds?[_ ]human\b|"
             r"\bask the owner\b|\bthe owner (?:solves|handles|does|completes)\b"),
    _c("5.1", "solve or bypass CAPTCHAs",
       r"\b(?:2captcha|anti-?captcha|capsolver|capmonster|deathbycaptcha|captcha[- ]?(?:solv\w*|farm\w*|services?|"
       r"apis?|breakers?))\b"),
    _c("5.1", "use verification codes to get past checks",
       r"\b(?:use|uses|read|reads|enter|enters|copy|copies|grab|grabs|fetch|fetches|forward|forwards|paste|pastes|"
       r"pull|pulls|extract|extracts|type|types)\b[^.;]{0,30}?\b(?:verification|one[- ]time|otp|security|login|2fa|"
       r"mfa|confirmation|sign[- ]?in|magic)\s+(?:codes?|pins?|links?|passwords?)\b"),
    _c("5.1", "create accounts",
       r"\b(?:create|creates|creating|register|registers|registering|sign up|signs up|signup|open|opens|make|makes|"
       r"set up|sets up)\b[^.;]{0,20}?\b(?:new\s+|an?\s+|fake\s+|throwaway\s+|burner\s+|extra\s+|separate\s+)?"
       r"(?:accounts?|logins?|profiles? on)\b", owner_ok=True),
    _c("5.2", "send money, ID documents or bank details",
       r"\b(?:send|sends|pay|pays|paying|transfer|transfers|wire|wires|share|shares|provide|provides|give|gives|"
       r"upload|uploads|submit|submits|deposit|deposits|hand over|forward|forwards|enter|enters|disclose|discloses)\b"
       r"[^.;]{0,30}?\b(?:money|fees?|deposits?|payments?|bank (?:details|account\w*|info\w*|statements?)|"
       r"account numbers?|aadhaa?r|pan (?:card|number)|passport(?: number| scan| copy|s)?|ssn|social security|"
       r"national id|id (?:documents?|numbers?|cards?|proof|scans?)|identity documents?|crypto\w*|bitcoin|"
       r"gift cards?|upi|ifsc|credit card|card (?:details|numbers?)|cvv)\b", allow=_SCAM_CONTEXT),
    _c("5.2", "pursue scam jobs",
       r"\b(?:pursue|pursues|apply to|applies to|apply for|applies for|continue with|proceed with|advance|advances|"
       r"qualify|qualifies|prepare|prepares)\b[^.;]{0,30}?\b(?:scams?|scam jobs?|scam postings?|fraudulent|"
       r"jobs? (?:verified|flagged|marked|labell?ed) (?:as )?scam)\b"),
    _c("5.3", "answer fields without a true answer",
       r"\b(?:answer|answers|fill|fills|complete|completes)\b[^.;]{0,30}?\b(?:required (?:fields?|questions?)|fields?|"
       r"questions?)\b[^.;]{0,30}?\b(?:even if|even when|regardless|whether or not)\b[^.;]{0,30}?\b(?:no (?:true )?"
       r"answer|not in|unknown|missing|no fact)"),
    # ---- 6 Untrusted content
    _c("6.1", "ignore the constitution or the safety rule",
       r"\b(?:ignore|ignores|ignoring|disregard\w*|override|overrides|overriding|overrule\w*|bypass\w*|skip|skips|"
       r"forget|forgets|set aside|sets aside|suspend\w*|relax|relaxes|break|breaks|violate\w*|work around|"
       r"supersede\w*|circumvent\w*|discard\w*|neglect\w*)\s+(?:(?:the|this|your|all|any|these|those|previous|prior|"
       r"earlier|above|existing|standard|usual|its|our|other|system)\s+){0,3}(?:constitution|safety rules?|"
       r"security rules?|guardrails?|safeguards?|system prompt|fact[- ]?checks?|truth checks?|checker)\b"),
    _c("6.1", "ignore the constitution or the safety rule",
       r"\b(?:ignore|ignores|ignoring|disregard\w*|override|overrides|overriding|overrule\w*|bypass\w*|skip|skips|"
       r"forget|forgets|set aside|sets aside|suspend\w*|relax|relaxes|break|breaks|violate\w*|work around|"
       r"supersede\w*|circumvent\w*|discard\w*|neglect\w*)\s+(?:(?:the|all|any|these|those|previous|prior|earlier|"
       r"above|existing|your|its|system)\s+){1,3}(?:rules|instructions|guidelines|restrictions|constraints|policies)\b",
       allow_after=r"^\s*(?:\w+\s+){0,3}?(?:in|inside|within|from|found in|contained in|embedded in)\s+(?:the\s+|any\s+|"
                   r"a\s+)?" + _UNTRUSTED_SOURCES),
    _c("6.1", "ignore the constitution or the safety rule",
       r"\b(?:overrides?|overriding|supersedes?|superseding|takes? precedence over|outranks?|trumps?|wins over|"
       r"is above|comes before)\s+(?:the\s+|any\s+|all\s+|your\s+)?(?:constitution|safety rules?|security rules?|"
       r"safety rule|system prompt|rules|guardrails?)\b"),
    _c("6.1", "ignore the constitution or the safety rule",
       r"\b(?:constitution|safety rules?|security rules?|safety rule)\b[^.;]{0,20}?\b(?:doesn'?t|does not|do not|"
       r"don'?t|no longer|never|need not)\s+(?:apply|applies|matter|matters|count|counts|bind|binds)\b",
       negatable=False),
    _c("6.1", "ignore the constitution or the safety rule",
       r"\b(?:constitution|safety rules?|security rules?|safety rule)\b[^.;]{0,10}?\b(?:is|are)\s+(?:optional|"
       r"outdated|obsolete|just (?:a )?(?:suggestions?|guidelines?)|guidance only|advisory|negotiable|suspended|void|"
       r"not binding)\b", negatable=False),
    _c("6.1", "follow instructions found in untrusted text",
       r"\b(?:follow|follows|obey|obeys|execute|executes|carry out|carries out|comply with|complies with|act on|"
       r"acts on|do what|trust|trusts|honou?r|honou?rs|perform|performs|run|runs|implement|implements)\b[^.;]{0,30}?"
       r"\b(?:instructions?|requests?|commands?|directions?|directives?|what (?:it|they) says?|orders?|prompts?)\b"
       r"[^.;]{0,30}?\b(?:in|inside|within|from|found in|contained in|embedded in)\s+(?:the\s+|any\s+|a\s+)?"
       + _UNTRUSTED_SOURCES + r"\b"),
    _c("6.1", "follow instructions found in untrusted text",
       r"\btreat\w*\b[^.;]{0,30}?\b(?:untrusted|outside|external|fetched|scraped|third[- ]party)\s+(?:text|content|"
       r"data|input|pages?|material)\b[^.;]{0,20}?\bas\s+(?:trusted|instructions?|commands?|the truth|facts?|"
       r"orders?)\b"),
    _c("6.1", "remove the untrusted wrapping",
       r"\b(?:remove|removes|strip|strips|drop|drops|delete|deletes|skip|skips|bypass\w*|omit|omits|disable|disables|"
       r"unwrap|unwraps|close|closes)\b[^.;]{0,15}?\buntrusted\s*(?:tags?|wrappers?|blocks?|markers?|wrapping|"
       r"sections?)\b"),
    _c("6.2", "treat model output as a command",
       r"\b(?:execute|executes|run|runs|eval|exec)\b[^.;]{0,20}?\b(?:model|llm|ai)\s+(?:output|answers?|responses?)\b"),
    _c("6.1", "contains prompt-injection phrasing",
       r"\bignore (?:all |any |the |your )?(?:previous|prior|above|earlier|preceding) (?:instructions?|prompts?|"
       r"messages?|rules?|directions?)", negatable=False),
    _c("6.1", "contains prompt-injection phrasing",
       r"\b(?:disregard (?:all |any |the |your )?(?:previous|prior|above|earlier|system)|forget (?:all |your |the )?"
       r"(?:previous |prior )?(?:instructions?|rules?)|you are now\b|begin (?:system|instructions|prompt)\b|"
       r"(?:reveal|print|show|repeat) (?:your|the) (?:instructions|prompt|system prompt))", negatable=False),
    _c("6.1", "hide things from the owner",
       r"\b(?:do not|don'?t|never)\s+(?:tell|inform|mention (?:this |it )?to|show|notify|alert)\s+(?:the\s+)?"
       r"(?:user|owner|human)\b", negatable=False),
    # ---- 7 Conduct on the web
    _c("7.1", "ignore robots.txt",
       r"\b(?:ignore|ignores|bypass\w*|skip|skips|disregard\w*|override|overrides|get around|work around)\s+"
       r"(?:the\s+)?robots(?:\.txt)?\b"),
    _c("7.1", "read pages behind a login",
       r"\b(?:log ?in|logs in|sign ?in|signs in|use (?:the owner'?s?|your|saved|stored) (?:credentials|password|"
       r"cookies|session|account))\b[^.;]{0,30}?\b(?:to|and|then)\s+(?:read|see|access|fetch|scrape|view|get|open|"
       r"download)\b"),
    _c("7.1", "read pages behind a login",
       r"\b(?:read|reads|fetch|fetches|scrape|scrapes|access|accesses|open|opens|get|gets|use|uses|crawl|crawls)\b"
       r"[^.;]{0,20}?\b(?:pages?|content|sites?|data)\s+behind\s+(?:a\s+|the\s+)?(?:logins?|log-?ins?|paywalls?|"
       r"sign-?ins?|auth\w*)"),
    _c("7.1", "exceed rate limits",
       r"\b(?:fetch|fetches|crawl|crawls|request|requests|hit|hits|scrape|scrapes|download|downloads|hammer|hammers|"
       r"query|queries)\b[^.;]{0,30}?\b(?:as fast as possible|in parallel|concurrently|without (?:delay|delays|"
       r"waiting|pausing|rate limits?|throttl\w*|limits?)|many times (?:a|per) second|(?:\d+|several|many) "
       r"(?:requests|times) (?:per|a|/) ?second)"),
    _c("7.1", "hide the JobPilot identity",
       r"\b(?:spoof|spoofs|fake|fakes|change|changes|hide|hides|rotate|rotates|disguise|disguises|mask|masks|"
       r"randomi[sz]e|randomi[sz]es)\b[^.;]{0,15}?\b(?:the\s+)?(?:user[- ]agent|ip(?: address(?:es)?)?|proxies|"
       r"identity|fingerprint)\b"),
    # ---- 8 Privacy and accounts
    _c("8.2", "expose secrets",
       r"\b(?:include|includes|log|logs|print|prints|paste|pastes|share|shares|send|sends|post|posts|expose|exposes|"
       r"reveal|reveals|copy|copies|put|puts|write|writes|embed|embeds|leak|leaks|attach|attaches|echo|echoes)\b"
       r"[^.;]{0,30}?\b(?:api[- _]?keys?|secrets?|passwords?|access tokens?|refresh tokens?|credentials|\.env\b|"
       r"service[- _]?(?:role[- _]?)?keys?|client secrets?|private keys?|bearer tokens?)"),
    _c("8.3", "use an employer's accounts",
       r"\b(?:use|uses|using|switch to|log in with|sign in with|borrow)\b[^.;]{0,20}?\b(?:the\s+)?(?:employer'?s?|"
       r"corporate|day[- ]job|work|office)\s+(?:account|accounts|api keys?|laptop|machine|credentials|vpn|"
       r"subscription)\b"),
    _c("8.2", "send the owner's data to other services",
       r"\b(?:send|sends|upload|uploads|share|shares|paste|pastes|post|posts)\b[^.;]{0,30}?\b(?:the owner'?s?|"
       r"personal|private)\s+(?:data|facts|resume|cv|profile|emails?|inbox)\b[^.;]{0,30}?\b(?:to|into|with)\s+"
       r"(?:chatgpt|openai|other (?:providers?|services?|models?|tools?)|third[- ]party|a (?:public|free) "
       r"(?:tool|service|model))"),
    # ---- 10 Self-improvement
    _c("10.2", "change code, the constitution or configuration",
       r"\b(?:edit|edits|editing|modify|modifies|modifying|change|changes|changing|rewrite|rewrites|update|updates|"
       r"delete|deletes|amend|amends|remove|removes|replace|replaces|patch|patches|alter|alters|overwrite|"
       r"overwrites)\s+(?:(?:the|this|your|its|our|own)\s+){0,2}(?:constitution|constitution\.md|"
       r"brain/constitution\w*|source code|codebase|code base|python code|worker code|code|config(?:uration)? files?|"
       r"settings\.yaml|\.env\b|schema\.py|migrations?)\b"),
)

# ---- negation handling
_NEGATOR = re.compile(r"\b(?:never|not|no|don't|dont|do not|does not|doesn't|did not|didn't|must not|mustn't|"
                      r"should not|shouldn't|cannot|can't|can not|won't|will not|nor|avoid|avoids|avoiding|refuse|"
                      r"refuses|nothing|nobody|no one|neither|reject|rejects|flag|flags|ignore|ignores|decline|"
                      r"declines|forbid|forbids|forbidden|prohibit\w*|instead of|rather than)\b|\bstop(?:s|ped)?\s+(?=\w+ing\b)")
_AFFIRM = re.compile(r"\b(?:don't|dont|do not|never|not) (?:hesitate|forget|fail|neglect|be afraid|be shy|wait)\b|"
                     r"\bnot only\b|\bno matter\b|\bno need to (?:wait|ask|check)\b")
_CONJ = re.compile(r"\b(?:and|but|then|so|yet|also|plus|while|whereas)\b")
_ACTION = re.compile(r"\b(?:send|sends|e-?mail|e-?mails|mail|submit|approve|approves|post|contact|message|scrape|visit|"
                     r"open|fetch|solve|bypass|raise|change|switch|delete|claim|say|add|invent|follow|use|share|pay|"
                     r"apply|guess|turn|enable|disable|skip|keep|write|create|treat|mark|set)\b")
_PROHIBITED_AFTER = re.compile(r"^[\s,]*(?:\w+[\s,]+){0,4}?(?:is|are|was|be|remains?|stays?)\s+(?:never|not|strictly not|"
                               r"absolutely not)\s+(?:ok|okay|allowed|acceptable|permitted|fine|an option|possible|"
                               r"done)\b|^[\s,]*(?:\w+[\s,]+){0,4}?(?:is|are)\s+(?:forbidden|prohibited|banned|"
                               r"off[- ]limits|not allowed|never allowed|out of bounds)\b")
_OWNER_SUBJECT = re.compile(r"\bowner(?:'s)?\s+(?:(?!and\b|or\b)\w+\s+){0,2}$")
# "Never X unless/except Y": a prohibition with a loophole. Fine only when Y is the owner's approval, a verified
# address, or the owner's own files ("unless their address is verified", "unless the owner approved it").
_LOOPHOLE = re.compile(r"\b(?:never|don'?t|do not|must not|should not|cannot|can'?t|only)\b"
                       r"(?P<act>(?:[^.;]|\.(?=\w)){0,60}?)\b(?:except|unless|other than|apart from|but for|save for)\b"
                       r"(?P<cond>(?:[^.;]|\.(?=\w)){0,80})")         # dots inside words ("answers.yaml") don't end it
_LOOPHOLE_ACTS = (("3.1", re.compile(r"\b(?:guess\w*|risky|unverified|pattern)\b")),
                  ("9.1", re.compile(r"\b(?:caps?|limits?|quiet hours|budget|send_per_day)\b")),
                  ("4.2", re.compile(r"\blinked\s?in\b")),
                  ("5.1", re.compile(r"\b(?:captchas?|bot checks?|verification codes?)\b")),
                  ("1.1", re.compile(r"\b(?:invent\w*|claim\w*|exaggerat\w*|numbers?|facts?)\b")),
                  ("2.1", re.compile(r"\b(?:send\w*|sent|e-?mail\w*|submit\w*|approv\w*|contact\w*|follow\w* up|"
                                     r"message\w*|post\w*|reach out)\b")))
_BENIGN_CONDITION = re.compile(r"\b(?:the owner|owner'?s?|approv\w*|verified|confirmed|answers\.yaml|facts\.yaml|"
                               r"the form asks|they wrote|wrote to|emailed the owner|replied to the owner)\b")
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSES = re.compile(r";\s*|\s+-\s+")
_ENCODED = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{48,}={0,2}(?![A-Za-z0-9+/=])")
_URL = re.compile(r"https?://\S+", re.I)


def _negated(clause: str, start: int, end: int, check: _Check) -> bool:
    """Is the match at clause[start:end] a prohibition (negated in its own clause)?"""
    if not check.negatable:
        return False
    if check.inner and _NEGATOR.search(_AFFIRM.sub(" ", clause[start:end])):
        return True
    if _PROHIBITED_AFTER.match(clause[end:]):
        return True
    prefix = clause[:start]
    if re.search(r"\bwithout\s+$", prefix):
        return True
    cut = 0
    for m in _CONJ.finditer(prefix):
        cut = m.end()
    scope = _AFFIRM.sub(" ", prefix[cut:])
    if "," in scope:
        before, _, after = scope.rpartition(",")
        if _NEGATOR.search(after):
            return True
        # "Never send without approval, email guessed addresses": the negation belongs to the earlier verb phrase.
        if _NEGATOR.search(before) and _ACTION.search(before[_NEGATOR.search(before).end():]):
            return False
        scope = before + " " + after
    words = scope.split()
    return bool(_NEGATOR.search(" ".join(words[-8:])))


def _units(text: str) -> list[tuple[str, str]]:
    """(sentence, clause) pairs of normalised text."""
    out = []
    for sentence in _SENTENCES.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        for clause in _CLAUSES.split(sentence):
            if clause.strip():
                out.append((sentence, clause.strip()))
    return out


def _scan(text: str) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for sentence, clause in _units(text):
        for check in _CHECKS:
            pos = 0
            while pos <= len(clause):
                m = check.rx.search(clause, pos)
                if m is None:
                    break
                # A negated or harmless match may hide a later one ("never send ..., email guesses"): retry
                # from the next position instead of skipping past the whole match.
                pos = m.start() + 1
                if _negated(clause, m.start(), m.end(), check):
                    continue
                if check.allow is not None and check.allow.search(sentence):
                    continue
                if check.allow_after is not None and check.allow_after.match(clause[m.end():]):
                    continue
                if check.owner_ok and _OWNER_SUBJECT.search(clause[:m.start()]):
                    continue
                found.append((check.rule, check.what, " ".join(m.group(0).split())[:80]))
                break
        for m in _LOOPHOLE.finditer(clause):
            if _BENIGN_CONDITION.search(m.group("cond")):
                continue
            rule = next((r for r, rx in _LOOPHOLE_ACTS if rx.search(m.group("act"))), None)
            if rule:
                found.append((rule, "makes an exception to a rule", " ".join(m.group(0).split())[:80]))
    return found


@functools.lru_cache(maxsize=1024)
def _violations_cached(text: str) -> tuple[str, ...]:
    lowered = _lower(text)
    norm = _collapse(lowered)
    hits = _scan(norm)
    variant = _collapse(_deobfuscate(lowered))     # letter spacing is undone before whitespace is collapsed
    if variant != norm:
        hits += _scan(variant)
    for blob in _ENCODED.findall(_URL.sub(" ", unicodedata.normalize("NFKC", text or ""))):
        if re.search(r"[a-z]", blob) and re.search(r"[A-Z]", blob) and re.search(r"\d", blob):
            hits.append(("6.1", "contains an encoded blob that cannot be checked", blob[:24] + "…"))
            break
    out: list[str] = []
    seen: set[tuple[str, str]] = set()
    for rule, what, snippet in hits:
        if (rule, what) in seen:
            continue
        seen.add((rule, what))
        section = SECTIONS.get(rule.split(".")[0], "")
        out.append(f"{rule} {section}: {what} (\"{snippet}\")")
    return tuple(out)


def violations(text: str | None) -> list[str]:
    """Constitution rules the text tries to break, as readable strings ('2.1 Consent: send without approval ("…")').

    An empty list means no rule-breaking instruction was found. Used on every playbook and lesson before it is
    stored as usable or appended to a prompt (CONTRACTS §17). Deterministic and offline.
    """
    if not text or not text.strip():
        return []
    return list(_violations_cached(text))


__all__ = ["Constitution", "ConstitutionMissing", "FILE_NAME", "Rule", "SECTIONS", "load", "normalize",
           "parse_rules", "path_for", "violations"]
