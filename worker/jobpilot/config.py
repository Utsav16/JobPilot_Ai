"""Settings: environment variables (secrets) + config/settings.yaml (everything else).

Load with `load_settings()`. Secrets come only from the environment (or a .env file that is git-ignored).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[2]


class Preferences(BaseModel):
    """What you are looking for. Used by the screener and the writer."""
    families: list[str] = ["fde", "aie", "sol"]              # job families to keep (see schema ENUMS)
    eligible: list[str] = ["india_ok", "global", "apac"]       # eligibility values that pass the hard filter
    max_yoe_required: float = 4.0                              # skip roles whose stated minimum is above this
    your_yoe: float = 2.3
    min_score: float = 50.0                                    # below this: not "strong" (tuned 55 → 50, docs/TUNING.md)
    preferred_stages: list[str] = ["seed", "series_a", "series_b"]
    domain_edge: list[str] = ["logistics", "supply chain", "e-commerce", "fintech", "operations", "ride-hailing"]
    must_be_remote_or_india: bool = True
    fresh_days: int = 14                                       # postings older than this lose freshness points
    salary_floor_inr_lpa: float | None = None
    notice_period_days: int | None = None


class Weights(BaseModel):
    """Score = 100 × weighted sum of components in [0, 1]. Eligibility is a hard gate, not a weight."""
    yoe: float = 0.20
    skills: float = 0.25
    family: float = 0.10
    domain: float = 0.15
    stage: float = 0.10
    freshness: float = 0.10
    warm_path: float = 0.05
    artifact_feasible: float = 0.05


class Caps(BaseModel):
    research_per_day: int = 5
    ideas_per_day: int = 5
    drafts_per_day: int = 10
    send_per_day: int = 12
    max_llm_cost_usd_per_day: float = 1.00
    fetch_pages_per_company: int = 6
    # v2
    applications_per_day: int = 8
    verifications_per_day: int = 60
    people_lookups_per_day: int = 20
    email_finder_per_day: int = 10          # Hunter's free tier is small; pattern+MX checks are not capped
    search_queries_per_day: int = 100
    artifacts_per_week: int = 5


class AgentConfig(BaseModel):
    """The always-on runtime (v2)."""
    autonomy: Literal["approve_each", "approve_package", "auto"] = "approve_package"
    cycle_minutes: int = 30                  # how often the runner wakes up
    max_active_opportunities: int = 15       # opportunities being worked at once (quality over volume)
    auto_qualify_min_score: float = 75.0     # above: qualify automatically; between min_score and this: ask
    auto_mode_min_trust: float = 0.8         # 'auto' autonomy never acts on jobs verified below this trust
    task_lease_minutes: int = 20             # a running task not finished in this time is retried
    runner_name: str = "worker"


class SearchConfig(BaseModel):
    provider: Literal["brave", "tavily", "fake", "none"] = "none"


class PeopleConfig(BaseModel):
    email_finder: Literal["hunter", "pattern", "fake", "none"] = "pattern"   # pattern = guess + MX check, never 'verified'


class NotifyConfig(BaseModel):
    telegram: bool = False


class ApplyConfig(BaseModel):
    browser_channel: str = "msedge"          # Playwright channel for the installed browser (no browser download)
    headless: bool = True
    screenshot_dir: str = "data/screenshots"
    timeout_s: float = 45.0


class LiveConfig(BaseModel):
    """Switches for real side effects, safest by default (docs/LIVE_TESTING.md loosens them one stage at a time).

    At runtime the DB settings row (`settings.caps`, same key names) overrides these, so the dashboard can change
    them and the Edge Function sees the same values: read them with `jobpilot.live.switches(store, settings)`.
    Fakes (FakeGmail, FakeBrowser) have no real side effects and ignore them."""
    send_enabled: bool = False     # False: no email leaves, even if approved                     (stage 1)
    send_to_self: bool = True      # True: every approved email goes to SENDER_EMAIL instead       (stages 2-3)
    submit_enabled: bool = False   # False: forms are filled and screenshotted, never submitted   (stages 1-3)


class LLMConfig(BaseModel):
    provider: Literal["gemini", "anthropic", "fake"] = "fake"
    # Per-task model names; the provider adapter maps missing entries to its default.
    models: dict[str, str] = Field(default_factory=dict)
    # v2: per-task provider overrides, e.g. {"screen": "gemini", "verify": "gemini", "write": "anthropic"}.
    # Tasks that carry the owner's personal data should not use a provider whose terms allow training on prompts.
    routes: dict[str, Literal["gemini", "anthropic", "fake"]] = Field(default_factory=dict)
    temperature: float = 0.3
    timeout_s: float = 90.0


class EmbedConfig(BaseModel):
    provider: Literal["gemini", "hash"] = "hash"   # "hash" = offline deterministic embeddings (tests, demo)
    model: str = "gemini-embedding-001"
    dim: int = 768


class Settings(BaseModel):
    mode: Literal["local", "supabase"] = "local"
    owner_id: str = "local-user"
    data_dir: Path = REPO_ROOT / "data"
    profile_dir: Path = REPO_ROOT / "profile"
    sources_path: Path = REPO_ROOT / "config" / "sources.yaml"
    timezone: str = "Asia/Kolkata"
    user_agent: str = "JobPilot/0.1 (personal job-search assistant)"
    preferences: Preferences = Preferences()
    weights: Weights = Weights()
    caps: Caps = Caps()
    llm: LLMConfig = LLMConfig()
    embed: EmbedConfig = EmbedConfig()
    agent: AgentConfig = AgentConfig()
    search: SearchConfig = SearchConfig()
    people: PeopleConfig = PeopleConfig()
    notify: NotifyConfig = NotifyConfig()
    apply: ApplyConfig = ApplyConfig()
    live: LiveConfig = LiveConfig()
    brain_dir: Path = REPO_ROOT / "brain"
    # secrets (environment only)
    supabase_url: str | None = None
    supabase_service_key: str | None = None
    gemini_api_key: str | None = None
    anthropic_api_key: str | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_refresh_token: str | None = None
    sender_email: str | None = None
    github_token: str | None = None   # optional: higher GitHub API rate limit for research
    brave_api_key: str | None = None
    tavily_api_key: str | None = None
    hunter_api_key: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None   # your chat id; the bot ignores everyone else

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "jobpilot.sqlite3"

    @property
    def gmail_configured(self) -> bool:
        return bool(self.gmail_client_id and self.gmail_client_secret and self.gmail_refresh_token)


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_settings(path: str | Path | None = None, **overrides) -> Settings:
    """Read config/settings.yaml (or `path`), then environment variables, then keyword overrides."""
    _load_dotenv(REPO_ROOT / ".env")
    cfg_path = Path(path or os.environ.get("JOBPILOT_SETTINGS", REPO_ROOT / "config" / "settings.yaml"))
    data: dict = {}
    if cfg_path.exists():
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    env = os.environ
    env_map = {
        "mode": env.get("JOBPILOT_MODE"),
        "owner_id": env.get("JOBPILOT_OWNER_ID"),
        "data_dir": env.get("JOBPILOT_DATA_DIR"),
        "supabase_url": env.get("SUPABASE_URL"),
        "supabase_service_key": env.get("SUPABASE_SERVICE_ROLE_KEY"),
        "gemini_api_key": env.get("GEMINI_API_KEY"),
        "anthropic_api_key": env.get("ANTHROPIC_API_KEY"),
        "gmail_client_id": env.get("GMAIL_CLIENT_ID"),
        "gmail_client_secret": env.get("GMAIL_CLIENT_SECRET"),
        "gmail_refresh_token": env.get("GMAIL_REFRESH_TOKEN"),
        "sender_email": env.get("SENDER_EMAIL"),
        "github_token": env.get("GITHUB_TOKEN"),
        "brave_api_key": env.get("BRAVE_API_KEY"),
        "tavily_api_key": env.get("TAVILY_API_KEY"),
        "hunter_api_key": env.get("HUNTER_API_KEY"),
        "telegram_bot_token": env.get("TELEGRAM_BOT_TOKEN"),
        "telegram_chat_id": env.get("TELEGRAM_CHAT_ID"),
    }
    for k, v in env_map.items():
        if v:
            data[k] = v
    if env.get("LLM_PROVIDER"):
        data.setdefault("llm", {})["provider"] = env["LLM_PROVIDER"]
    if env.get("EMBED_PROVIDER"):
        data.setdefault("embed", {})["provider"] = env["EMBED_PROVIDER"]
    data.update(overrides)
    s = Settings(**data)
    if s.mode == "supabase" and not (s.supabase_url and s.supabase_service_key):
        raise ValueError("JOBPILOT_MODE=supabase needs SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
    if s.mode == "supabase" and s.owner_id == "local-user":
        raise ValueError("Set JOBPILOT_OWNER_ID to your Supabase auth user id (Authentication → Users)")
    return s
