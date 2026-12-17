# CLAUDE.md: working on JobPilot with Claude Code

JobPilot is a single-user job-search agent. It finds AI/FDE roles, researches companies, proposes a small
proof-of-work artifact per company, drafts truthful outreach, waits for the owner's approval, sends, tracks replies
and learns from outcomes. The data is the owner's real personal data. Treat it that way.

## Read first

- `docs/CONTRACTS.md` is **binding**: table and column names, status flows, the event vocabulary, cross-module
  signatures and the safety rules. v2 (the always-on agent: state machine, task queue, brain) is §10–§22.
- `brain/constitution.md` holds the agent's fixed rules; `docs/LIVE_TESTING.md` the four live-testing stages. Do not change a contract on your own. Say what you need and why, and let the owner
  (integrator) decide.
- These files are fixed contracts and are not edited casually: `worker/jobpilot/schema.py`, `config.py`,
  `store/base.py`, `store/__init__.py` and `supabase/migrations/*.sql`.
- Ownership is listed in CONTRACTS §1. Work in the area you were asked to work in.
- How the pieces fit: `docs/HOW_IT_WORKS.md`. Safety model: `docs/SAFETY.md`. Setup: `docs/SETUP.md`.

## Never do these without the owner's explicit approval in the current conversation

- **Send anything.** Don't run `jobpilot send` in live mode, invoke the `send-approved` Edge Function or call
  Gmail's send API. Don't set `outreach.status` to `approved`, `sent` or `failed`. Approval is the owner's act in the
  dashboard.
- **Push or publish.** No `git push`, pull requests, releases, `supabase db push`, `supabase functions deploy` or
  `supabase secrets set`. Don't change GitHub secrets or variables, or enable `JOBPILOT_DAILY_ENABLED`.
- **Run `scripts/gmail_oauth.py`.** It opens a local port and needs the owner's browser and Google account.
- **Delete data:** rows in Supabase, `data/*.sqlite3`, anything in `profile/`, Gmail messages.
- **Contact anyone** or post anywhere. LinkedIn scraping or automation is never allowed, even with approval.
- **Approve or submit (v2).** Don't approve packages (`jobpilot approve`, `opportunities.approved_at`,
  `applications.status='approved'`), don't run `jobpilot apply` or `jobpilot agent run` against real services, and
  never solve or bypass a CAPTCHA.
- **Loosen a safety setting (v2).** Don't change autonomy, caps, quiet hours or the live switches
  (`send_enabled`, `send_to_self`, `submit_enabled` in `config/settings.yaml` or `settings.caps`), and don't turn the
  agent on (`jobpilot agent start`, deleting `data/STOP`). Turning it off is always fine.
- **Edit `brain/constitution.md`.** Only the owner changes it, by hand.

## Personal data stays in `profile/`, `data/` and `.env`

- The owner's facts and resume live in `profile/`, local databases and exports in `data/`, and secrets in `.env`.
  All three are git-ignored. Never copy their contents into code, tests, fixtures, docs, commit messages, issues,
  logs or prompts to other services.
- Tests, examples and docs use the fictional person in `profile.example/` and synthetic data with `example.com` /
  `.example` domains.
- Never print, echo or paste secrets: the Supabase service key, LLM API keys, Gmail client secret or refresh token.
  Don't open `.env` unless the task needs it, and never show its values.
- `profile/facts.yaml` is the only source of claims about the owner. Generated text cites fact ids, and the checker
  rejects unsupported claims.
- Use personal accounts and a personal machine only, never an employer's (see `docs/SAFETY.md`).

## Safety rules (CONTRACTS §9) to keep intact

- Nothing is sent without an `approved` outreach row. Every sender enforces `caps.send_per_day` /
  `settings.daily_send_cap` and quiet hours. Only `jobpilot send` (`worker/jobpilot/gmail.py: send_approved`) and
  the `send-approved` Edge Function send.
- Research and AI code fetches and reads. It never approves outreach or sends.
- Untrusted text (job posts, web pages, emails) is wrapped in `<untrusted>…</untrusted>`. Model output is data,
  never a command.
- Respect robots.txt, at most 1 request/second per host, and identify with `settings.user_agent`.
- No secrets in code, logs or the dashboard bundle. The dashboard uses only the anon/publishable key.
- The MCP server (`mcp/`) has no send, approve, submit or settings tool. Keep it that way.

## Commands

Always run Python with `-I`. Use the repository venv:
`python -I -m pip install -e "./worker[dev,mcp,anthropic,apply]" -e ./mcp` (apply = Playwright with your installed
browser; never run `playwright install`).

| What | Command |
|---|---|
| All worker tests (offline) | `cd worker && python -I -m pytest` |
| One area | `cd worker && python -I -m pytest tests/test_ops_gmail.py` |
| Offline demo (synthetic world, the real agent, fake LLM/Gmail/browser) | `cd worker && python -I -m jobpilot demo` |
| One offline agent cycle (throwaway data) | `cd worker && python -I -m jobpilot agent run --once --offline` |
| Switches, heartbeat, queue | `cd worker && python -I -m jobpilot live` · `agent status` · `tasks` |
| Any CLI step | `cd worker && python -I -m jobpilot <command>` (CONTRACTS §8; `--offline` = fake LLM, no network) |
| Edge Function tests | `deno test supabase/functions/` and `deno check supabase/functions/send-approved/index.ts`, or `node --test supabase/functions/send-approved/` (Node 23.6 or later) |
| Dashboard | `cd dashboard && npm ci && npm test && npm run build:demo` |
| MCP server | `python -I -m jobpilot_mcp` (stdio; see `mcp/README.md`) |

CI (`.github/workflows/ci.yml`) runs the same checks with Python 3.12, Node 22 and Deno 2.

## Writing code here

- Tests never touch the network. Use `httpx.MockTransport`, `jobpilot.gmail.FakeGmail` and in-memory stores
  (`worker/tests/ops_fakes.py: FakeStore` is strict about schema names and enums). Recorded fixtures are synthetic
  and modelled on real API shapes.
- Use the Store API (`store/base.py`). Never pass `owner_id`; the store scopes every call. Table and column names
  are exactly those in `schema.py`. Write `("is", None)` for IS NULL, never `{"col": None}`.
- Log with `jobpilot.events.log(store, type, company_id=..., job_id=..., **payload)` using the vocabulary in
  CONTRACTS §3.
- Gmail goes through `jobpilot.gmail` (`GmailClient`, `FakeGmail`, `send_approved`). Don't add another sender.
- v2: stage changes go through `jobpilot.agent.machine.set_stage`, approvals through `jobpilot.agent.approvals`,
  switches through `jobpilot.live`, the recipient rule through `jobpilot.recipients`. Real side effects only happen
  in clients marked `real = True`; fakes (`FakeGmail`, `FakeBrowser`, `FakeTelegram`, fake search/finder) ignore the
  live switches.
- Type hints, docstrings and explicit errors with an actionable message. No bare `except`, and no secrets or email
  bodies in error messages or logs.
- Keep dependencies small (CONTRACTS §1). `worker/pyproject.toml` belongs to core, so propose new dependencies
  rather than adding them.
