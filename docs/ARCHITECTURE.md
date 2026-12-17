# Architecture

```
                         SUPABASE (Postgres · Auth · Storage · Realtime · Edge Functions)   or SQLite locally
┌────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ v1: settings · sources · companies · jobs · matches · contacts · briefs · artifacts · outreach         │
│     messages · events · ai_runs · bandit_arms · documents + chunks (pgvector)                          │
│ v2: opportunities (state machine) · verifications · resume_versions · applications · tasks (queue)     │
│     agent_runs (heartbeat) · brain_lessons · playbooks · eval_runs · notifications                     │
│ RLS: every row has owner_id; guard triggers keep "sent"/"submitted"/agent stages for the service role  │
└──────▲─────────────────────▲───────────────────────▲─────────────────────▲───────────────▲────────────┘
       │ service key         │ anon key + login       │ user JWT            │ service key    │ Bot API (poll)
  AGENT RUNTIME (worker)  DASHBOARD (React)       EDGE FUNCTION          MCP SERVER       TELEGRAM BOT
  24/7 cycles: queue,     Next up · Board ·       send-approved          + /jp-* commands  approve · skip ·
  state machine, verify,  Opportunity tabs ·      Gmail, caps, quiet     Claude Code as    stop, from your
  research, people,       Activity · Brain ·      hours, live switches,  a stronger brain  own chat only
  prepare, apply, send,   Settings (autonomy,     verified recipients    (no send/approve/
  inbox, brain            kill switch, switches)                         submit tools)
```

## Modules (worker/jobpilot)

| Module | Job |
|---|---|
| `collect`, `screen` | job boards, feeds, alert emails → jobs; eligibility gate + weighted fit score → matches |
| `agent` | task queue (claim/lease/retry), opportunity state machine, policy (caps, quiet hours, kill switch), approvals, runner |
| `verify` | real / suspicious / scam / unknown from evidence signals |
| `research`, `search` | company brief with sources; Brave/Tavily search (cached, capped) |
| `people` | decision-makers with evidence; email status from the company site, Hunter and MX checks |
| `resume` | tailored resume per job from facts only; keyword coverage; HTML + PDF |
| `apply` | ATS detection, form fields, truthful answers, Playwright fill, dry-run/CAPTCHA hand-off, submit |
| `outreach`, `ideas` | emails to verified people (≤ 2 per company), LinkedIn notes to paste, follow-ups; artifact ideas |
| `gmail`, `inbox` | the sender (switches + recipient rule); narrow inbox reading and classification |
| `notify` | dashboard and Telegram notifications, owner answers |
| `brain`, `learn` | constitution, lessons, playbooks, evals, reflection, sprints; bandit + ranker |
| `ai`, `rag` | provider routing per task (your keys), budget, untrusted wrapping; hybrid search over your facts and briefs |
| `live`, `recipients` | the runtime switches and the "who may receive an email" rule, shared by everyone |

## Trust boundaries
| Component | Reads untrusted content | Holds private data | Acts outside | Why it's safe |
|---|---|---|---|---|
| verify / research / people | yes (web, search) | public facts | no | output is data in tables; LinkedIn never requested |
| writer / resume / answers | briefs (derived) | yes | no | drafts only; fact-id checks block unsupported claims |
| inbox | yes (emails) | yes | no | classification, stage moves, draft replies only |
| apply bot | form pages | answers.yaml | submits forms | only approved applications, only with `submit_enabled`, never past a CAPTCHA |
| senders | no (approved rows only) | yes | sends email | approved rows, verified recipients, caps, quiet hours, live switches |
| brain | outcomes (derived) | yes | no | can edit playbooks/lessons/weights only, through the constitution and the eval gate |
| MCP server / Claude Code | via tools | yes | no | no send, approve, submit or settings tool |
| Telegram | your taps | summaries only | no | only your chat id counts |

## Repository
See [CONTRACTS.md](CONTRACTS.md) §1 and §10 for the full layout and ownership, and §11–§23 for the v2 contracts.
