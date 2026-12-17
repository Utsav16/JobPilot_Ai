# Repository map: what every folder and file is for

Start with [README.md](../README.md), then [docs/PERSONAL_LAPTOP.md](PERSONAL_LAPTOP.md) to set it up. This page is
the reference: where things live and what each piece does. The binding interfaces between pieces are in
[docs/CONTRACTS.md](CONTRACTS.md).

## Top level

| Path | What it is |
|---|---|
| `README.md` | What JobPilot does, where each part of the job search happens, quick start |
| `CLAUDE.md` | Rules for Claude Code when it works in this repo (what it may never do, how to test) |
| `.env.example` | Template for your secrets file `.env` (git-ignored): Supabase, LLM keys, Gmail, search, Hunter, Telegram |
| `.mcp.json` | Registers the JobPilot MCP server for Claude Code (set `JOBPILOT_PYTHON` on macOS/Linux) |
| `.claude/commands/` | Claude Code slash commands: `/jp-status`, `/jp-cycle`, `/jp-reflect`, `/jp-sprint`, `/jp-research`, `/jp-review` |
| `.github/workflows/ci.yml` | Offline checks on every push: worker tests, dashboard tests and demo build, Edge Function tests |
| `.github/workflows/daily.yml` | Optional once-a-day agent cycles on GitHub Actions (off until `JOBPILOT_DAILY_ENABLED=true`) |
| `brain/` | The agent's fixed rules and starting knowledge (below) |
| `config/` | `settings.example.yaml` (copy to `settings.yaml`: preferences, caps, providers, live switches) and `sources.yaml` (the company job boards and feeds it reads) |
| `profile.example/` | A fictional person's `facts.yaml` and `answers.yaml`, showing the format of your own `profile/` |
| `profile/` *(git-ignored, you create it)* | **Your** facts (the only claims the agent may make about you) and form answers |
| `data/` *(git-ignored)* | Local databases, screenshots, resumes, logs, caches, the kill-switch file `data/STOP` |
| `docs/` | All documentation (below) |
| `scripts/` | `gmail_oauth.py` (connect your Gmail; saves tokens to `.env`), `agent_cycle.ps1` / `.sh` (one scheduled cycle, optionally a Claude Code review) |
| `supabase/` | Database schema (`migrations/`) and the `send-approved` Edge Function |
| `worker/` | The Python agent (below) |
| `dashboard/` | The React dashboard (below) |
| `mcp/` | The MCP server that lets Claude read the pipeline and queue work (no send/approve/submit/settings tools) |

## `brain/`

| Path | What it is |
|---|---|
| `constitution.md` | The agent's fixed rules (truth, consent, who may be contacted, channels, applications, untrusted content, privacy, limits, self-improvement). The agent records its hash every cycle and can never change it |
| `playbooks/*.md` | Version 0 of each skill: research, find_people, verify_job, write_email, application_answers, tailor_resume, artifact_pitch. Better versions are learned and stored in the database, only through the eval gate |
| `evals/*.jsonl` | Practice cases (fictional) each playbook version is tested on, including safety cases with prompt injections |

## `worker/jobpilot/` (the agent)

| Module | What it does |
|---|---|
| `cli.py`, `__main__.py` | The `jobpilot` command (`python -I -m jobpilot --help`): every step, the agent, the brain, quality, Telegram |
| `config.py` | All settings (preferences, weights, caps, LLM routing, live switches) and secrets from `.env` |
| `schema.py` | Every table and column (mirrors the SQL); `store/` = the storage layer (SQLite locally, Supabase live) |
| `live.py` | Kill switch, autonomy and the live switches, read from the database row you control |
| `recipients.py` | The one "who may receive an email" rule (verified or proven addresses only) |
| `events.py` | The activity log (`events` table) with secret redaction |
| `agent/` | The 24/7 runtime: task queue, opportunity state machine, policy (caps, quiet hours), approvals, runner |
| `collect/` | Reads Greenhouse, Lever, Ashby, Workable, SmartRecruiters boards, HN "Who is hiring", RemoteOK; normalizes jobs |
| `screen/` | Can this job hire you (India/remote/APAC)? Years required, job family, fit score with reasons |
| `verify/` | Is the job real? Evidence signals → verified / suspicious / scam / unknown |
| `research/`, `search/` | Company brief with a source for every claim; optional Brave/Tavily web search |
| `people/` | Founders and hiring managers with evidence; email status (verified / risky / invalid), never SMTP probing |
| `resume/` | Tailored resume per job from your facts only (`tailor.py`), HTML + PDF |
| `apply/` | Application forms: ATS detection, fields, truthful answers, Playwright fill, dry run, CAPTCHA hand-off, submit |
| `outreach/`, `ideas/` | Emails to verified people, LinkedIn notes for you to paste, follow-ups; proof-of-work ideas |
| `gmail.py`, `inbox/` | The Gmail client and the only sender (`send_approved`); inbox reading and classification |
| `notify/` | Dashboard and Telegram notifications and your answers |
| `brain/`, `learn/` | Lessons, playbooks, evals, daily reflection, weekly sprint; template bandit and preference ranker |
| `ai/`, `rag/` | LLM providers routed per task (your keys), budget, untrusted wrapping; search over your facts and briefs |
| `report/`, `daily.py`, `export.py` | Weekly report; the v1 one-shot pipeline; dashboard data export |
| `demo/` | The offline demo: a fictional world and a simulated week of the real agent |
| `quality/` | Per-stage quality checks with labelled synthetic data (`python -I -m jobpilot quality`) |
| `tuning/` | Weight and threshold tuning on labelled data (`python -I -m jobpilot.tuning screen --report`) |

`worker/tests/` holds the offline test suite (about 1,450 tests; no network) and `worker/tests/fixtures/` its
synthetic data. `worker/pyproject.toml` declares the package and its extras (`dev`, `mcp`, `anthropic`, `apply`).

## `dashboard/`

| Path | What it is |
|---|---|
| `src/views/` | The screens: Next up, Board, Opportunity (Verify · Research · People · Resume · Application · Messages · Timeline), Activity, Brain, Settings, plus the v1 views under "More" |
| `src/lib/` | Data and logic: adapters (`demoAdapter.ts` offline, `supabaseAdapter.ts` live), approvals, guards (what the owner may write), Next-up ranking, links, stats |
| `src/ui/` | Shared components and charts |
| `src/selftest.ts` | In-browser self-test (`index.html?selftest=1`) |
| `scripts/make-sample*.mjs`, `fixtures/` | Generators and the fictional sample data used by tests and the demo build |
| `tests/` | Vitest tests (`npm test`) |
| `package.json` | `npm run build:demo` (offline, runs from `file://`), `npm run build:live` (your Supabase project), `npm test` |

## `docs/`

| File | Read it when |
|---|---|
| `PERSONAL_LAPTOP.md` | You set it up on your own machine (start here) |
| `LIVE_TESTING.md` | You go live: read-only → send to yourself → dry run → real |
| `SETUP.md` | Supabase, keys, Gmail, dashboard, running 24/7, Telegram, search, applications |
| `HOW_IT_WORKS.md` | You want the agent's loop, stages, approvals and learning explained |
| `SAFETY.md` | You want the safety model: approvals, switches, prompt injection, LinkedIn and email rules |
| `ARCHITECTURE.md` | You want the big picture and trust boundaries |
| `CONTRACTS.md` | You change code: tables, statuses, events, function signatures |
| `QUALITY.md`, `TUNING.md` | You want each stage's measured accuracy, what was tuned and the limits |
| `REPO_MAP.md` | This page |
