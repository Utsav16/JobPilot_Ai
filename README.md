# JobPilot

A personal job-search **agent** for AI engineer and forward-deployed engineer roles at startups. It runs around
the clock on your own machine or a free cloud VM and works each job like a careful assistant would:

```
 FIND ──► VERIFY ──► QUALIFY ──► RESEARCH ──► FIND PEOPLE ──► PREPARE ──► ✋ YOU APPROVE ──► APPLY + REACH OUT ──► FOLLOW UP ──► INTERVIEW
 job boards,  real, scam    fit score +  product, news,  founders and     tailored resume,                     form filled in    you approve
 alert emails or ghost job? your taste   funding, team   hiring managers  form answers,                       your browser;     each one
 recruiters   (with evidence)             (with sources)  + verified email emails, LinkedIn notes              email from Gmail
```

Then it moves to the next job, keeps the board up to date, reads your inbox for replies, interview invites and
rejections, and learns from every outcome.

> **Nothing goes out without your approval.** One tap per company approves a package (or approve every item, or let
> it act on its own only above a strict trust bar). Emails go only to verified addresses, every claim about you cites
> your own fact sheet, CAPTCHAs are handed to you, and LinkedIn is never automated. The rules live in
> [brain/constitution.md](brain/constitution.md); the agent can't change them.

## Screenshots

All screenshots show the offline demo: a simulated week of the real agent on fictional companies and a fictional
candidate (Asha Rao, `.example` addresses). Your own data never appears in the repository.

| | |
|---|---|
| **Next up**: the few things that need you, with the agent's status and the Stop button | **Board**: every job by stage, with trust badge and score |
| ![Next up](docs/screenshots/next-up.png) | ![Board](docs/screenshots/board.png) |
| **Verify**: a scam caught ("pay a training fee", Telegram-only HR, 12-day-old domain) with every signal and its evidence | **People**: founders and hiring managers, email status (verified / risky), evidence, LinkedIn notes to paste |
| ![Verify a scam](docs/screenshots/verify-scam.png) | ![People](docs/screenshots/people.png) |
| **Resume**: what was changed for this job, keyword coverage, checks that every line comes from your facts | **Application**: each form answer and where it came from; screenshot of the filled form |
| ![Resume](docs/screenshots/resume.png) | ![Application](docs/screenshots/application.png) |
| **Messages**: drafts to edit and approve, the thread, the inbox's classification | **Brain**: lessons learned from outcomes, playbook versions and their test scores |
| ![Messages](docs/screenshots/messages.png) | ![Brain](docs/screenshots/brain.png) |
| **Activity**: what the agent did, live | **Settings**: approval mode, Stop agent, live switches, limits |
| ![Activity](docs/screenshots/activity.png) | ![Settings](docs/screenshots/settings.png) |

<p align="center"><img src="docs/screenshots/phone-next-up.png" alt="Next up on a phone" width="300"><br><em>It works on a phone too.</em></p>

## Where each part of the job search happens

| You asked | Where it happens | What you see |
|---|---|---|
| Is the job real? | `worker/jobpilot/verify/`: official ATS board, domain age (RDAP), mail servers, posting age and reposts, scam phrases, independent mentions | Opportunity → **Verify** tab: verdict, trust score, every signal with its evidence link |
| Research on the company | `worker/jobpilot/research/` + web search: site, blog, changelog, GitHub, HN, news, funding | **Research** tab: brief with a source for every claim |
| Founders and their emails | `worker/jobpilot/people/`: team pages, the job post, search results, Hunter; MX checks; never SMTP probing | **People** tab: name, title, founder flag, email + status (verified / risky / invalid), evidence |
| Refining the resume | `worker/jobpilot/resume/tailor.py`: picks and rewords your facts for this job, same numbers, keyword coverage | **Resume** tab: every change in plain words, missing keywords as suggestions, PDF |
| Applying | `worker/jobpilot/apply/`: Greenhouse, Lever, Ashby, Workable forms filled by Playwright in your installed browser | **Application** tab: each answer with its fact id, screenshot, status |
| Email and other channels | `worker/jobpilot/outreach/` drafts, `gmail.py` sends approved ones; LinkedIn notes drafted for you to paste | **Messages** tab: drafts to edit and approve, threads, copy buttons |
| Searching the mail | `worker/jobpilot/inbox/`: narrow Gmail queries (replies, ATS mail, job alerts, recruiters) | Replies, interviews and rejections move the board; job alerts become new jobs |
| Progress | `worker/jobpilot/agent/`: task queue, state machine, heartbeat | **Next up** (≤ 5 things that need you), **Board**, **Activity** |
| Getting better | `worker/jobpilot/brain/`: lessons from outcomes, playbooks improved only when evals prove it | **Brain** screen: lessons, playbook versions, eval scores |

| Piece | Tech | Where |
|---|---|---|
| Database, auth, files, realtime | Supabase (Postgres + pgvector + row-level security) | `supabase/` |
| Agent runtime (24/7) | Python worker: `python -I -m jobpilot agent run` | `worker/` |
| AI | your own Claude and/or Gemini key, routed per task; offline fake for tests/demo | `worker/jobpilot/ai` |
| Dashboard | React + TypeScript + Vite, live via Supabase Realtime; works on a phone | `dashboard/` |
| Sending | `jobpilot send` or the `send-approved` Edge Function (Gmail API) | `worker/`, `supabase/functions/` |
| Phone approvals | Telegram bot (long polling, no open port) | `worker/jobpilot/notify/` |
| Claude Code as a stronger brain | MCP server + `/jp-*` commands, with your own Claude account | `mcp/`, `.claude/commands/` |

## Try it offline in 2 minutes (no accounts, no keys)

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e "worker[dev]"     # macOS/Linux: .venv/bin/python
cd worker
../.venv/Scripts/python -I -m jobpilot demo              # synthetic world, fake LLM, fake Gmail, fake browser
cd ../dashboard && npm install && npm run build:demo     # then open dashboard/dist/index.html
```

The demo runs the real agent over a few simulated days on fictional companies (`.example` domains) and writes
`dashboard/public/demo.json`. Nothing leaves your machine.

## Go live, one stage at a time

1. [docs/LIVE_TESTING.md](docs/LIVE_TESTING.md): read-only → send to yourself → dry run → real.
2. [docs/SETUP.md](docs/SETUP.md): Supabase, keys, Gmail, the dashboard, running 24/7, Telegram, Claude Code.

Use your **personal** accounts, machine and API keys, never an employer's.

## Docs
- [Set up on your personal laptop](docs/PERSONAL_LAPTOP.md): clone, install, private files, go live
- [Repository map](docs/REPO_MAP.md): what every folder and file is for
- [How it works](docs/HOW_IT_WORKS.md): the agent's loop, stages and learning
- [Safety](docs/SAFETY.md): approvals, autonomy, live switches, prompt injection, LinkedIn and email rules
- [Live testing](docs/LIVE_TESTING.md) and [Setup](docs/SETUP.md)
- [Quality](docs/QUALITY.md) and [tuning](docs/TUNING.md): measured accuracy per stage and what was tuned
- [Architecture](docs/ARCHITECTURE.md) and [shared contracts](docs/CONTRACTS.md)
- [MCP server for Claude](mcp/README.md)

## Your data
Your fact sheet and form answers (`profile/`), local databases and screenshots (`data/`), `.env` and any LinkedIn
export are git-ignored. Keep them on your own machine.
