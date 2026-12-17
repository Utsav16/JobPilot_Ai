# How JobPilot works

JobPilot is an agent with one human checkpoint per company. Machines find, verify, research, find people and
prepare everything. **You** approve what goes out. The agent then applies, sends, follows up, reads replies and
learns. Every step is also a CLI command (`cd worker && python -I -m jobpilot <command>`) working on the same
tables (`docs/CONTRACTS.md`), so you can run or inspect any part by hand.

```
                 the agent (worker, every 30 min, 24/7)                       you (dashboard, Telegram, CLI)
  +---------------------------------------------------------------------+     +-------------------------------+
  | collect + screen -> verify -> qualify -> research -> find people     | --> | Next up: approve / skip a     |
  |   -> prepare (resume, application, emails, LinkedIn notes)           |     | package, answer a question,   |
  |   -> ask you                                                         |     | solve a CAPTCHA, edit drafts  |
  | approved? -> apply (browser) + send (Gmail) -> follow up -> inbox    | <-- | Stop agent / switches         |
  | reflect (daily) . sprint (weekly) . report (weekly)                  |     |                               |
  +---------------------------------------------------------------------+     +-------------------------------+
          | reads the web (robots.txt, 1 req/s/host) and Gmail (narrow queries)       | approved rows only
          v                                                                          v
   Supabase or SQLite (owner-only rows)  <------------------------  senders: `jobpilot send`, `send-approved`
```

## One cycle

`jobpilot agent run` wakes every `agent.cycle_minutes` (default 30) and runs one cycle
(`worker/jobpilot/agent/runner.py`):

1. Write a heartbeat (`agent_runs`) with the SHA-256 of `brain/constitution.md`. No constitution, no run.
2. Stop at once if the kill switch is on (dashboard **Stop agent**, Telegram **Stop**, `jobpilot agent stop`, or the
   file `data/STOP`).
3. Schedule periodic work: collect every 6 h (then screen), inbox every 15 min, notifications every cycle,
   follow-ups daily, reflection daily at 22:00, the brain sprint on Sundays, the report on Mondays.
4. **Discover**: shortlisted matches become opportunities, up to `agent.max_active_opportunities` (default 15).
   Quality over volume.
5. **Advance** every active opportunity: queue the next task for its stage.
6. Run ready tasks from the queue (highest priority first). Each task is claimed, so two runners never do the same
   work. Failures retry with back-off. A cap or the LLM budget defers work to tomorrow instead of failing it.

## The stages of one job

| Stage | What the agent did | What you see |
|---|---|---|
| discovered | a good match appeared (board, job alert, recruiter email) | Board → Found |
| verified | **is it real?** official ATS board, domain age, mail servers, posting age and reposts, scam phrases, independent mentions → verified / suspicious / scam / unknown | Verify tab with evidence. Scams are closed and you're warned; suspicious ones wait for you |
| qualified | priority = 60% match score + 40% trust (+ what it learned about your taste); above `auto_qualify_min_score` it goes on, in the gray zone it asks you | "Worth pursuing?" card |
| researched | product, customers, recent news and funding, problems they talk about, team, how your facts fit; every claim has a source | Research tab |
| people_found | founders / hiring managers with evidence, emails verified (company site, Hunter) or marked risky/invalid | People tab |
| prepared → awaiting_approval | the **package**: tailored resume, filled application, emails to verified people, LinkedIn notes for you to paste, maybe a proof-of-work idea | "Approve package" card (+ Telegram) |
| applied / outreach_sent | after your approval: the form submitted in your browser, emails sent from your Gmail | Application and Messages tabs |
| following_up | follow-ups drafted after 4 business days; **each one asks you** | Follow-up cards |
| interviewing / offer / rejected | the inbox read an invite, an offer or a rejection (or you marked it) | Interview card, board moves |
| blocked | it needs you: suspicious job, CAPTCHA, login wall, a required question without a true answer, repeated failure | "Needs you" card with the reason |
| closed | scam, skipped, not a fit, posting gone | folded away |

## Approvals and autonomy

You choose the autonomy in Settings:

- **approve_each**: approve every resume, application and message on its own. Recommended for the first week live.
- **approve_package** (default): one tap per company approves the whole package.
- **auto**: the agent approves a package itself, and only when every gate passes: verdict `verified` with trust
  ≥ `auto_mode_min_trust`, every check green, every email recipient verified, caps and quiet hours allow it.
  Follow-ups and replies still always ask you.

Approving a package (dashboard, Telegram, or `jobpilot approve --opportunity ID` at your terminal) sets every item to
approved. On its next cycle the agent queues `apply` and `send`. Skipping closes the opportunity and withdraws the
unsent items.

## Applying

`worker/jobpilot/apply/`: find the form (public Greenhouse/Lever APIs first, then the page), answer each field from
`profile/answers.yaml` and `profile/facts.yaml` (free-text answers cite fact ids and are checked), then fill the form
with Playwright in your installed Edge or Chrome, upload the approved resume and take a screenshot. It submits only
when the application is approved **and** `submit_enabled` is on. Otherwise it stops before the button ("dry run").
A CAPTCHA, a login wall, an email code or a question it can't answer truthfully → it stops and hands it to you
("I fixed it, try again" or "I submitted it myself").

## The inbox

`worker/jobpilot/inbox/` reads Gmail with narrow, time-bounded queries: people you emailed, ATS senders, job-alert
senders, the companies in your pipeline, job keywords in subjects. Everything else is never stored. Rules classify
first, then the model: interested, not now, referral, rejection, interview invite, assessment, offer, recruiter,
application received, job alert, scheduling, verification code, newsletter. Invites, offers and rejections move the
board. Job alerts become new jobs (screened like any other). Recruiter emails become opportunities. Verification
codes are stored without the code and never used.

## How it gets better (the brain)

| Loop | When | What changes | Guard |
|---|---|---|---|
| Fast | every outcome | bandit arms (which hooks/templates get replies), the preference ranker (your pursue/skip and approve/skip choices, from 15 labels) | numbers only |
| Daily reflection | 22:00 | lessons with evidence ("emails that offered a demo got 2 of 3 replies") gain support or contradictions; promoted at 3 supports, retired when contradicted | constitution check on every lesson |
| Weekly sprint | Sunday | a new version of a playbook (research, find people, verify, write email, answers, resume, artifact pitch) | must beat the current version on `brain/evals/` by ≥ 0.03 and never regress a safety case |
| Your edits | when you edit a draft | the AI's original is kept, so the brain learns what you change | |
| Claude Code (optional) | when you run `/jp-cycle` | deeper reviews, lessons and playbook proposals through the MCP server | no send/approve/submit/settings tools |

The brain can change playbooks, lesson text, ranking weights and bandit priors. It can never change code, the
constitution, caps, switches, autonomy, approvals or sending.

## Where things run

| Piece | Runs on | Talks to |
|---|---|---|
| Agent (`jobpilot agent run`) | your personal PC (Task Scheduler / login item) or a free cloud VM (systemd) | Supabase or SQLite, job boards, your LLM keys, Gmail, Telegram |
| Dashboard (`dashboard/`) | your browser (also on a phone) | Supabase (anon key + your session, RLS), `send-approved` |
| `send-approved` | Supabase Edge Functions | Supabase (service key, scoped to you), Gmail API |
| MCP server + `/jp-*` commands | your machine, started by Claude Code over stdio | the same store, through the worker |
| `daily.yml` (optional) | GitHub Actions, once a day | a fallback when the agent machine is off |

See `docs/SETUP.md` §11 for running it 24/7 and `docs/LIVE_TESTING.md` for going live safely.
