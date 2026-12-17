"""Job-title → role family, adapted from the market analysis (checked by hand on ~1,500 AI-company titles).

Families (schema `jobs.family`): fde = forward-deployed engineer, aie = applied AI / AI engineer, sol = AI solutions
engineer/architect, mle = ML engineer, ds = deployment strategist / other deployment roles.

A title is *kept* when it gets a family and no exclusion. Exclusions exist because the family regexes alone also
match interns, managers, researchers, recruiters and AI-adjacent specialities (GPU kernels, SRE, hardware ...)
that are not what the owner is looking for. Order of the tests below = precedence.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .normalize import company_key
from .text import strip_boilerplate

FAMILY_LABELS: dict[str, str] = {
    "fde": "Forward-deployed engineer",
    "aie": "Applied AI engineer",
    "sol": "AI solutions engineer / architect",
    "mle": "ML engineer",
    "ds": "Deployment strategist",
    "other": "Other",
}

# Companies whose product is AI itself: a solutions/deployment role there is AI-focused even if the title is not.
AI_NATIVE = {company_key(n) for n in (
    "Anthropic", "OpenAI", "Scale AI", "Cohere", "Mistral AI", "ElevenLabs", "Perplexity", "Glean", "Harvey",
    "Sierra", "Decagon", "Writer", "Hebbia", "Rogo", "Abridge", "Hippocratic AI", "Cognition", "LangChain",
    "LlamaIndex", "Pinecone", "Weaviate", "Modal", "Together AI", "Fireworks AI", "Baseten", "Hugging Face",
    "Mercor", "Distyl AI", "Snorkel AI", "CoreWeave", "Arize AI", "Braintrust", "Vapi", "Cresta", "Intercom (Fin)",
    "C3 AI", "Poolside", "Lovable", "Exa", "Ema", "Level AI", "Lyzr AI", "Giga ML", "Sarvam AI", "Composio",
    "Observe.AI", "Tennr", "Anterior", "Ambience Healthcare", "Legora", "Typeface", "Character.AI", "Vectara",
    "Unstructured", "Zilliz", "E2B", "Deepgram", "AssemblyAI", "Cartesia", "Invisible Technologies", "TrueFoundry",
    "Smallest.ai", "Profound", "Uniphore", "CrewAI", "Turing", "Replit", "LiveKit",
)}

_AI_TERM = (r"(?:ai|a\.i\.|llms?|gen\s?ai|generative[\s-]ai|agents?|agentic|ai[\s-]agents?|applied[\s-]ai|"
            r"conversational[\s-]ai|ai/ml|ml/ai|artificial intelligence|agentforce|einstein)")
_EXCL_INTERN = re.compile(r"\b(intern|interns|internship|co-?op|apprentice(ship)?|working student|trainee|fellows?|"
                          r"fellowship|residency)\b", re.I)
# "Solutions Engineer Lead", "FDE Lead", "Team Lead" run a team (Dec 2026 posts: hire, coach, direct reports);
# "Lead Engineer", "AI Engineer, Lead" and "Deployment Lead" are levels or delivery roles and stay.
_EXCL_MANAGER = re.compile(r"(?<!product )(?<!success )(?<!account )\bmanager\b|\bleader\b|"
                           r"\b(director|head of|head,|vp|vice president|chief|cto|president|svp|evp)\b|"
                           r"\bteam\s+lead\b|\b(engineer|engineering|engineers|architect|fdes?)\s+lead\b", re.I)
_EXCL_NONENG = re.compile(r"\b(recruit\w*|sourcer|talent (acquisition|partner|sourcing|operations|management)|"
                          r"account executive|account manager|sales development|marketing manager|counsel|attorney|"
                          r"paralegal|accountant|payroll|executive assistant|strategy (&|and) operations)\b", re.I)
_RESEARCH = re.compile(r"\bresearch(er)?\b", re.I)
_TRACK_EXCL = re.compile(
    r"\b(qa|quality|test|support|security|reliability)\s+(software\s+)?engineer|\bsite reliability\b|"
    r"\bsre\b|\bsecurity\b|\badvocate\b|\bdesigner\b|\bscientist\b|\bproduct manager\b|"
    r"\bprogram manager\b|\bproduct strategy\b|\bstrategy lead\b|\btechnical marketing\b|"
    r"\bmarketing engineer\b|\bdeveloper technology\b|\bsoc\b|\bverification\b|\bvlsi\b|"
    r"\bpcb\b|\beda\b|\bcompilers?\b|\bmath libraries\b|\btensorrt|\bfield applications? engineer|"
    r"\bdfx\b|\bcontent engineer\b|\bcad\b|\bnetwork\w* architecture\b|\bnetworking\b", re.I)
_EXCL_ADJ = re.compile(
    r"\b(hardware|thermal|mechanical|electrical|materials?|manufacturing|process engineer|packaging|tooling engineer|"
    r"optical|power (systems|electronics)|construction|safety engineer|environmental|gnc|integration (&|and) test|"
    r"test engineer|network(ing)?|data cent(er|re)s?|hpc|facilities|chip|silicon|asic|firmware|embedded|"
    r"satellites?|spacecraft|starship|starmind|starshield|security|reliability|sre|site reliability|"
    r"support engineer(ing)?|quality engineer|qa engineer|developer advocate|advocate|community engineer|"
    r"product manager|program manager|product strategy|strategy lead|scientist|designer|design engineer|"
    r"accelerator|kernels?|gpu|storage|compute|infrastructure|infra|inference|devops|devsecops|data engineer|"
    r"analytics engineer)\b", re.I)
_HARD_EXCL = re.compile(r"\b(thermal|mechanical|electrical|materials|manufacturing|packaging|optical|construction|"
                        r"environmental|gnc|satellites?|spacecraft|data cent(er|re)s?|hpc|chip design|asic|"
                        r"hardware|firmware)\b", re.I)

_FD_ANY = re.compile(r"\bforward[\s-]*deploy(ed|ment)?\b|\bforwarded deployed\b", re.I)
_ENG_WORD = re.compile(r"\b(engineer|engineers|engineering|developer|swe|architect|member of technical staff|mts)\b",
                       re.I)
_FDE_ABBR = re.compile(r"\bfd(s)?e\b|\bdeployed\s+(ai\s+|systems\s+)?engineer\b", re.I)
_BUILDER = re.compile(r"\b(technical|solutions?|ai|agent|specialist|strategic)\s+builders?\b", re.I)
_DEPLOY_ENG = re.compile(r"\bdeployment\s+(engineer(ing)?|architect)\b", re.I)
_DEPLOY_OTHER = re.compile(r"\bdeployment\s+(lead|manager|specialist|consultant)\b", re.I)
_STRATEGIST = re.compile(r"\bdeployment\s+strateg(ist|y)\b|\b(ai|agent\w*|llm|gen\s?ai)\s+strategist\b", re.I)
_IMPLEMENTATION = re.compile(r"\bimplementation\b", re.I)
_SOLUTIONS = re.compile(r"\bsolutions?\s+(engineer|engineering|architect|architecture)\b|\bcustomer\s+engineer(ing)?\b|"
                        r"\btechnical\s+success\b|\bsales\s+engineer(ing)?\b|\bpre-?sales\s+(engineer|architect)\b|"
                        r"\bfield\s+engineer\b", re.I)
_AI_ARCHITECT = re.compile(r"\b(" + _AI_TERM + r"|data (and|&) ai)\s+(technical\s+|solutions?\s+|ecosystem\s+)?"
                           r"architect\b", re.I)
_AI_IN_TITLE = re.compile(r"\b" + _AI_TERM + r"\b|\bml\b|\bmachine[\s-]learning\b|\bnlp\b", re.I)
_APPLIED_AI = re.compile(r"\bapplied[\s-]ai\b", re.I)
_CORE_AI = re.compile(
    r"\bapplied[\s-]ai\b|\b(ai|a\.i\.|ai/ml|ml/ai|llms?|gen\s?ai|gen[\s-]ai|generative[\s-]ai|conversational[\s-]ai|"
    r"agentic(\s+ai)?|agents?|ai[\s-]agents?|prompt)\s+(software\s+|product\s+|applications?\s+|platform\s+|"
    r"full[\s-]?stack\s+|backend\s+|back[\s-]end\s+|frontend\s+|front[\s-]end\s+|automation\s+|enablement\s+|data\s+|"
    r"integration\s+|acceleration\s+|systems\s+|solutions\s+)?(engineer|engineers|developer)\b", re.I)
_SWE_QUAL = re.compile(
    r"\b((software|backend|back[\s-]end|frontend|front[\s-]end|full[\s-]?stack|product|application|applications|"
    r"platform|founding)\s+(software\s+)?(engineer|developer)|member of (the )?technical staff|mts|engineer)\b.*"
    r"\b(ai|a\.i\.|llms?|gen\s?ai|generative[\s-]ai|agents?|agentic|ai[\s-]agents?|applied[\s-]ai|prompts?|"
    r"conversational[\s-]ai|agentforce)\b", re.I)
_STRONG_GENAI = re.compile(r"\b(llms?|gen\s?ai|generative[\s-]ai|agents?|agentic|applied[\s-]ai|prompts?)\b", re.I)
_ML_EXPLICIT = re.compile(r"\b(ml|machine[\s-]learning|mlops|ml\s?ops)\s+(\w+\s+)?engineer\b|\bmle\b", re.I)
_ML_ANY = re.compile(r"\b(ml|mle|mlops|ml\s?ops|machine[\s-]learning)\b", re.I)
_DESC_AI = re.compile(r"\bllms?\b|large language models?|generative ai|\bgen\s?ai\b|\bai agents?\b|\bagentic\b|"
                      r"foundation models?|\brag\b|retrieval[- ]augmented|machine learning|\bai/ml\b|"
                      r"\bagentforce\b|\bai[- ]powered\b|\bai[- ]native\b|\bcopilots?\b", re.I)

_ADJ_REASON = "AI-adjacent speciality (hardware/infra/security/support)"


@dataclass(frozen=True)
class TitleClass:
    """Outcome of classifying one title."""
    family: str | None       # schema code, or None when this is not an AI/FDE/solutions/ML title at all
    excluded: str | None     # why a family-matching title is still dropped
    basis: str = ""          # what made the AI focus clear: "title", "AI-native company" or "description"

    @property
    def keep(self) -> bool:
        return self.family is not None and self.excluded is None


def ai_focus(title: str, company: str, text: str) -> str:
    """Why a generic solutions/deployment title counts as AI-focused ("" when it does not)."""
    if _AI_IN_TITLE.search(title):
        return "title"
    if company_key(company) in AI_NATIVE:
        return "AI-native company"
    cleaned = strip_boilerplate(text or "")
    # Long JDs mention AI in passing; short posts (HN comments) cannot reach 10 hits, so scale the bar.
    need = max(3, min(10, len(cleaned.split()) // 80))
    if len(_DESC_AI.findall(cleaned)) >= need:
        return "description"
    return ""


def _forward_deployed(t: str) -> str:
    if _STRATEGIST.search(t) or _DEPLOY_OTHER.search(t):
        return "ds"
    if _ENG_WORD.search(t) or _FDE_ABBR.search(t) or re.search(r"\bbuilders?\b", t, re.I):
        return "fde"
    return "ds"   # forward-deployed PMs, data scientists, strategists ...


def _engineering_family(t: str) -> TitleClass | str:
    """Family for engineer titles that mention AI/ML; a TitleClass when the title is already decided."""
    if _HARD_EXCL.search(t):
        return TitleClass("aie", _ADJ_REASON)
    if _ML_EXPLICIT.search(t):
        fam = "mle"
    elif _CORE_AI.search(t):
        fam = "aie"
    elif _ML_ANY.search(t) and not _STRONG_GENAI.search(t):
        fam = "mle"
    else:
        fam = "aie"
    # qualifier-only matches ("Software Engineer, AI Infrastructure") must not be an adjacent speciality
    if not _CORE_AI.search(t) and not _ML_EXPLICIT.search(t) and _EXCL_ADJ.search(t):
        return TitleClass(fam, _ADJ_REASON)
    if _ML_EXPLICIT.search(t) and re.search(r"\b(network\w*|hardware|interconnects?|advocate)\b", t, re.I):
        return TitleClass(fam, _ADJ_REASON)
    return fam


def _family(t: str, company: str, text: str) -> TitleClass | tuple[str | None, str]:
    """First pass: (family, basis), or a final TitleClass for titles decided early."""
    if _FD_ANY.search(t) or _FDE_ABBR.search(t):
        return _forward_deployed(t), ""
    if _BUILDER.search(t) and not re.search(r"engineer|developer|architect", t, re.I):
        return ("ds" if re.search(r"strategic builder", t, re.I) else "fde"), ""
    if _STRATEGIST.search(t):
        return "ds", ""
    if _DEPLOY_ENG.search(t) or _DEPLOY_OTHER.search(t):
        basis = ai_focus(t, company, text)
        return (("fde" if _DEPLOY_ENG.search(t) else "ds") if basis else None), basis
    if _SOLUTIONS.search(t) or (_AI_ARCHITECT.search(t) and not re.search(r"\bengineer", t, re.I)):
        if _HARD_EXCL.search(t):
            return TitleClass("sol", _ADJ_REASON)
        if re.search(r"technical success", t, re.I) and re.search(r"strategy|operations", t, re.I):
            return TitleClass(None, None)
        basis = ai_focus(t, company, text)
        return ("sol" if basis else None), basis
    if _IMPLEMENTATION.search(t) and _ENG_WORD.search(t):
        basis = ai_focus(t, company, text)
        return ("ds" if basis else None), basis
    if _ENG_WORD.search(t) and (_ML_EXPLICIT.search(t) or _CORE_AI.search(t) or _SWE_QUAL.search(t)
                                or _ML_ANY.search(t)):
        fam = _engineering_family(t)
        return fam if isinstance(fam, TitleClass) else (fam, "")
    return None, ""


def _exclusion(t: str, fam: str) -> str | None:
    """Second pass: reasons to drop a title that did get a family."""
    if _EXCL_NONENG.search(t):
        return "non-engineering title"
    if fam in ("aie", "mle", "sol") and _TRACK_EXCL.search(t):
        return _ADJ_REASON
    if _EXCL_INTERN.search(t):
        return "intern/fellow"
    if _EXCL_MANAGER.search(t) and not re.search(r"\bdeployment manager\b", t, re.I):
        return "people manager / exec"
    if _RESEARCH.search(t) and not _APPLIED_AI.search(t) and fam in ("aie", "mle"):
        return "research role"
    return None


def classify_title(title: str | None, *, company: str = "", text: str = "") -> TitleClass:
    """Classify a job title. `text` (the description) only matters for generic solutions/deployment titles."""
    t = re.sub(r"[–—]", "-", title or "")
    first = _family(t, company, text)
    if isinstance(first, TitleClass):
        return first
    fam, basis = first
    if fam is None:
        return TitleClass(None, None)
    return TitleClass(fam, _exclusion(t, fam), basis)
