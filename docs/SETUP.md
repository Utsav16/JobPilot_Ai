# Setting up JobPilot on your personal laptop

Do this on **your own laptop with your own accounts** (Google, GitHub, Supabase, LLM provider), never on an
employer's device, network or account (see `docs/SAFETY.md`). It takes about an hour. Steps 1-2 work fully offline;
each later step adds one live piece.

You need: git, Python 3.11 or newer (3.12 recommended), Node 22, and the
[Supabase CLI](https://supabase.com/docs/guides/cli). [Deno 2](https://docs.deno.com) is optional (Edge Function
tests). Commands below use macOS/Linux paths; on Windows use `.venv\Scripts\python` instead of `.venv/bin/python`.

## 1. Clone, virtual environment, private copies

```bash
git clone <your-private-repo-url> jobpilot && cd jobpilot
python -m venv .venv
.venv/bin/python -I -m pip install -e "./worker[dev,mcp,anthropic,apply]" -e ./mcp   # apply = Playwright for forms

cp config/settings.example.yaml config/settings.yaml   # preferences, caps, providers (no secrets)
cp -r profile.example profile                          # git-ignored: YOUR facts (facts.yaml) and form answers (answers.yaml)
cp .env.example .env                                   # git-ignored: secrets only
```

Edit `profile/facts.yaml` carefully. It is the **only** source of claims about you. Every fact has an id, and
outreach must cite those ids. Mark anything that must never appear in an email `public: false`, and leave out
anything confidential to your current employer.

## 2. Try the offline demo

```bash
cd worker
../.venv/bin/python -I -m pytest                      # all tests, offline
../.venv/bin/python -I -m jobpilot demo               # data/demo.sqlite3 + dashboard/public/demo.json
cd ../dashboard && npm ci && npm run build:demo       # the dashboard on that synthetic data (no keys at all)
cd ..
```

The demo uses fictional companies, the fake LLM and `FakeGmail`. Nothing leaves your machine.

## 3. Supabase project and migration

1. Create a project at [supabase.com](https://supabase.com) (the free plan is enough). Pick a region near you, for
   example Mumbai, and save the database password in your password manager.
2. Apply the schema from the repository root:
   ```bash
   supabase login
   supabase link --project-ref <your-project-ref>      # the ref is in the project URL
   supabase db push --dry-run && supabase db push      # applies supabase/migrations/20261216000000_init.sql
   ```
   (Alternatively, paste the migration file into the dashboard's SQL Editor and run it once.)
3. Create **your** user: Authentication > Users > Add user > Create new user (email and password, auto-confirm).
   Copy its **User UID**. This is your owner id.
4. Turn off public sign-ups: Authentication > Sign In / Providers > "Allow new users to sign up" off. The Edge
   Function also refuses everyone except `OWNER_USER_ID`, but there is no reason to let strangers create accounts.
5. Create your settings row (SQL Editor). You can change the cap and quiet hours from the dashboard later:
   ```sql
   insert into public.settings (owner_id) values ('<your-user-uid>') on conflict do nothing;
   ```

## 4. `.env` for the worker

```bash
JOBPILOT_MODE=supabase
JOBPILOT_OWNER_ID=<your-user-uid>
SUPABASE_URL=https://<your-project-ref>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=<service_role or secret key>   # Project Settings > API Keys. Worker only; never the dashboard
```

The service-role key bypasses row-level security. Keep it in `.env`, Supabase secrets and GitHub secrets, and
nowhere else.

## 5. LLM keys (Gemini and/or Anthropic)

- **Gemini**: create a key in [Google AI Studio](https://aistudio.google.com) ("Get API key"). Set
  `LLM_PROVIDER=gemini`, `EMBED_PROVIDER=gemini` and `GEMINI_API_KEY=...` in `.env`, or `llm.provider` /
  `embed.provider` in `config/settings.yaml`.
  **Important:** on *unpaid* Gemini API quota, Google may use prompts and responses to improve its products, and
  human reviewers may read them. Google's terms say not to submit personal information to the unpaid services.
  JobPilot sends your facts and other people's emails to the model. Enable billing on the Google Cloud project
  (paid quota is not used for training), or use Anthropic for the writing and inbox tasks.
- **Anthropic**: create a key in the Claude Console ([console.anthropic.com](https://console.anthropic.com)) > API
  Keys. Set `ANTHROPIC_API_KEY=...` and `LLM_PROVIDER=anthropic` (or per-task models under `llm.models`). Install
  the extra with `pip install -e "./worker[anthropic]"`.
- Set a daily budget in `config/settings.yaml` (`caps.max_llm_cost_usd_per_day`, default 1.00). JobPilot stops LLM
  calls for the day when it is reached.

Check the configuration: `cd worker && ../.venv/bin/python -I -m jobpilot doctor`. Then load your profile into the
database: `../.venv/bin/python -I -m jobpilot ingest`. GitHub Actions has no `profile/` folder, so this step runs
from your laptop.

## 6. Gmail OAuth (read first, send later)

Start read-only (`--readonly`, live-testing stage 1) and add the send permission at stage 2; see
`docs/LIVE_TESTING.md` for the exact Google Cloud steps.

Follow the instructions at the top of `scripts/gmail_oauth.py`: a Google Cloud project, the Gmail API enabled, an
OAuth consent screen in **Testing** with yourself as a test user, and a **Desktop app** client. Then:

```bash
.venv/bin/python -I scripts/gmail_oauth.py            # opens your browser; approve both permissions
```

The script briefly listens on `127.0.0.1` (a random port, only this computer) for Google's redirect. It prints
`GMAIL_REFRESH_TOKEN=...` and `SENDER_EMAIL=...`. Put them, plus `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET`, in
`.env`.

While the consent screen is in "Testing", **Google expires the refresh token after 7 days**. When a send or the
inbox sync reports `invalid_grant`, run the script again and update the token everywhere it is stored (`.env`,
Supabase secrets, GitHub secrets).

First send, to yourself: create an outreach row addressed to your own address, approve it in the dashboard (or ask
JobPilot to draft one), then run `cd worker && ../.venv/bin/python -I -m jobpilot send`. Check Gmail > Sent.

## 7. Deploy the `send-approved` Edge Function

Full details are in `supabase/functions/send-approved/README.md`. In short:

```bash
supabase secrets set OWNER_USER_ID=<your-user-uid> \
  GMAIL_CLIENT_ID=<...> GMAIL_CLIENT_SECRET=<...> GMAIL_REFRESH_TOKEN=<...> SENDER_EMAIL=<you@gmail.com> \
  ALLOWED_ORIGINS=http://localhost:5173
supabase secrets set ALLOW_FILE_ORIGIN=true            # only if you open the dashboard as a local file
supabase functions deploy send-approved                # add --use-api if Docker is not running
```

`ALLOWED_ORIGINS` must list every origin you open the dashboard from, comma-separated, for example
`http://localhost:5173,https://<you>.github.io`.

## 8. Dashboard (live mode)

Create `dashboard/.env.live.local` (git-ignored by the `.env.*` rule) and build:

```bash
VITE_SUPABASE_URL=https://<your-project-ref>.supabase.co
VITE_SUPABASE_ANON_KEY=<anon or publishable key>      # Project Settings > API Keys; NEVER the service-role key
```

```bash
cd dashboard && npm ci && npm run build:live          # output in dashboard/dist
```

The anon/publishable key is safe in a browser because row-level security only shows a signed-in user their own
rows. Sign in with the user from step 3. Open the build from an origin listed in `ALLOWED_ORIGINS` (or as a local
file with `ALLOW_FILE_ORIGIN=true`; see `dashboard/` for the options), and check that a test send works.

## 9. GitHub: secrets and the daily run

Use a **private** repository. Pushing is your call; Claude never pushes. In Settings > Secrets and variables >
Actions, or with the GitHub CLI (`gh secret set NAME` prompts for the value without echoing it):

| Secret | Value |
|---|---|
| `JOBPILOT_OWNER_ID` | Your user UID |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | As in `.env` |
| `GEMINI_API_KEY` and/or `ANTHROPIC_API_KEY` | As in `.env` |
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `SENDER_EMAIL` | As in `.env` |
| `JOBPILOT_SETTINGS_YAML` (optional) | The whole of `config/settings.yaml`, if you don't commit it: `gh secret set JOBPILOT_SETTINGS_YAML < config/settings.yaml` |
| `JOBPILOT_FACTS_YAML` (optional) | `gh secret set JOBPILOT_FACTS_YAML < profile/facts.yaml`, if the run needs your facts |

Variables (not secret): `LLM_PROVIDER` and `EMBED_PROVIDER` (default `gemini`), and the switch:

```bash
gh variable set JOBPILOT_DAILY_ENABLED --body true    # the workflow does nothing until this is 'true'
gh workflow run daily.yml                             # try it now instead of waiting for 06:30 IST
```

`.github/workflows/daily.yml` runs every day at 01:00 UTC (06:30 IST). It has read-only repository permissions and
passes secrets only to the steps that run JobPilot (`python -I -m jobpilot agent run --cycles 3`, and `report` on Mondays). It
uploads the run summary with the day's digest (`daily-summary.txt`), plus the weekly report on Mondays, as a run
artifact kept for 14 days. Turn it off by setting the variable to anything but `true`.

## 10. Claude Desktop / Claude Code (MCP)

`mcp/README.md` has the `claude_desktop_config.json` example and the `claude mcp add` command. The MCP server runs
locally over stdio, uses the same `.env`, and cannot send, approve, submit or change settings.

The repository also ships a project `.mcp.json` (server `jobpilot`) and Claude Code commands in `.claude/commands/`:
`/jp-status`, `/jp-cycle`, `/jp-reflect`, `/jp-sprint`, `/jp-research <company>`, `/jp-review <opportunity>`. They use
**your own** Claude account. `.mcp.json` starts `.venv/Scripts/python.exe` (Windows); on macOS/Linux set
`export JOBPILOT_PYTHON=.venv/bin/python` before starting `claude`. Optional extra lock: add
`"deny": ["WebFetch(domain:linkedin.com)"]` under `permissions` in your own `.claude/settings.local.json`.

## 11. Run the agent 24/7

The agent is one long-running command. Pick where it lives:

- **Your PC (Windows)**: Task Scheduler → Create Task → "At log on", action
  `C:\path\to\jobpilot\.venv\Scripts\python.exe`, arguments `-I -m jobpilot agent run`, start in
  `C:\path\to\jobpilot\worker`. Tick "Run whether user is logged on or not" only if you want it while signed out.
  Or run `scripts\agent_cycle.ps1` every 30 minutes (one cycle each time, optionally followed by a `/jp-cycle` Claude
  Code review with `-WithClaude`).
- **A free cloud VM (e.g. Oracle Cloud Always Free, Ubuntu)**: clone the private repo, create `.env` there, then a
  systemd service:
  ```ini
  # /etc/systemd/system/jobpilot.service
  [Service]
  WorkingDirectory=/home/ubuntu/jobpilot/worker
  ExecStart=/home/ubuntu/jobpilot/.venv/bin/python -I -m jobpilot agent run
  Restart=on-failure
  User=ubuntu
  [Install]
  WantedBy=multi-user.target
  ```
  `sudo systemctl enable --now jobpilot`; logs with `journalctl -u jobpilot -f`. Or cron `scripts/agent_cycle.sh`
  every 30 minutes (`chmod +x` it first). A VM has no desktop browser: keep `submit_enabled` off there and let
  applications that need a browser come back to you, or install Chrome and run Playwright headless.
- **GitHub Actions** (`daily.yml`, §9) stays as a once-a-day fallback when the agent machine is off.

Check it with `jobpilot agent status` (heartbeat, queue, stages, today vs caps) or the dashboard's status strip.
Stop it with **Stop agent**, Telegram **Stop**, `jobpilot agent stop` or `touch data/STOP`; start it again with
`jobpilot agent start` (asks you to type yes).

## 12. Phone approvals (Telegram, optional)

1. In Telegram, talk to **@BotFather** → `/newbot` → copy the token into `.env` as `TELEGRAM_BOT_TOKEN`.
2. Send your new bot any message, then run `jobpilot telegram test`: it checks the token, shows the chat ids that
   wrote to it and sends a test message. Put yours in `.env` as `TELEGRAM_CHAT_ID`.
3. Set `notify.telegram: true` in `config/settings.yaml`.
The bot uses long polling (no webhook, no open port) and ignores everyone except your chat id. Approval requests
show the company, role, trust and what will happen, with **Approve / Skip / Stop agent** buttons; edits happen in the
dashboard.

## 13. Web search and email finding (optional)

- Search (research, verification, people): `BRAVE_API_KEY` (Brave Search API) or `TAVILY_API_KEY`, then
  `search.provider: brave` or `tavily`. Each query counts against `caps.search_queries_per_day` and is cached 24 h.
- Email finder/verifier: `HUNTER_API_KEY`, then `people.email_finder: hunter`; lookups count against
  `caps.email_finder_per_day`. Without it, addresses published on the company's own site are still verified;
  pattern guesses stay "risky" and are never emailed.

## 14. Applications (Playwright)

`pip install -e "./worker[apply]"` installs Playwright, which drives your installed browser
(`apply.browser_channel: msedge` or `chrome`). Don't run `playwright install`: nothing else is downloaded. Fill in
`profile/answers.yaml` (contact details, links, work authorization, notice period, optional salary, EEO default
"Decline to answer"; an optional `custom:` map of exact question → answer). Screenshots go to `data/screenshots/`.
Real submissions stay off until you turn on `submit_enabled` (docs/LIVE_TESTING.md, stage 4).

## Maintenance

- **Weekly**, while the OAuth app is in Testing: refresh the Gmail token (step 6).
- **Monthly**: check LLM spend (`stats` in Claude, or the `ai_runs` table) and delete what you no longer need
  (`docs/SAFETY.md`, "Data retention").
- **If a key leaks**: rotate it at the provider (Supabase API keys, Google AI Studio, Claude Console, Google Cloud
  OAuth client), then update `.env`, Supabase secrets and GitHub secrets.
