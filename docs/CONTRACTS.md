# JobPilot — shared contracts (read this before writing any code)

JobPilot is a single-user job-search agent: it finds AI/FDE roles at startups that can hire from India, researches
each company, proposes a small company-specific **artifact** (proof of work), drafts truthful outreach, waits for the
owner's approval, sends, tracks replies, and learns from outcomes. Data lives in Supabase (or SQLite offline).

## 1. Repository layout and ownership

| Path | What | Owner |
|---|---|---|
| `supabase/migrations/*.sql` | Postgres schema, RLS, `match_chunks`, realtime, storage | integrator (fixed) |
| `worker/jobpilot/schema.py`, `config.py`, `store/base.py`, `store/__init__.py` | shared contracts | integrator (fixed) |
| `worker/jobpilot/store/local.py`, `store/supabase.py` | storage backends | **core** |
| `worker/jobpilot/{collect,screen,events,contacts,daily,demo,export,cli,__main__}.py` (+ subpackages) | pipeline core, CLI | **core** |
| `worker/jobpilot/{ai,rag,research,ideas,outreach,inbox,resume,learn,report}` (modules or packages) | AI layer | **ai** |
| `worker/jobpilot/gmail.py` | Gmail API client + FakeGmail | **ops** |
| `supabase/functions/send-approved/` | Edge Function (Deno) that sends approved emails | **ops** |
| `mcp/` | MCP server for Claude (stdio) | **ops** |
| `.github/workflows/`, `scripts/`, `CLAUDE.md`, `docs/SETUP.md`, `docs/SAFETY.md`, `docs/HOW_IT_WORKS.md` | CI, helpers, docs | **ops** |
| `dashboard/` | React + TypeScript + Vite dashboard | **dashboard** |
| `worker/tests/test_<area>.py` | tests for your own area only | each team |

Never edit files you don't own; if you need a contract change, write it in your final report.
Python ≥ 3.11, run everything with `python -I`. Dependencies are declared in `worker/pyproject.toml` (core owns it;
other teams list extra deps in their report). Keep dependencies small: httpx, pydantic, pyyaml, numpy; `mcp` for the
MCP server; `anthropic` for the Anthropic provider.

## 2. Storage (`store/base.py`)
Generic table API (`insert/upsert/select/update/delete/count/rpc`), auto-scoped to `owner_id`. Table and column names
are exactly those in `schema.py` (= the SQL migration). JSON columns are Python objects; timestamps ISO-8601 UTC
strings; `embedding` is a list of 768 floats. `rpc("match_chunks", {...})` takes the SQL function's parameter names
(`query_embedding, query_text, match_count, filter_kinds, filter_company`) and returns
`[{chunk_id, document_id, kind, title, content, score}]`. `open_store(settings)` picks the backend.

## 3. Status flows (who changes what)
- `jobs.status`: `new` → screen → `filtered_out` | `shortlisted` → owner → `pursuing` | `skipped` → `applied` → `closed`.
- `matches.decided`: null → owner sets `pursue` | `skip` (dashboard or MCP). Pursue also sets `jobs.status='pursuing'`.
- `artifacts.status`: `proposed` (ai) → `chosen` (owner) → `scaffolded` (ai, optional) → `built` (owner) → `shared` (sender) | `dropped`.
- `outreach.status`: `draft` (ai) → `approved` (owner) → `sent` | `failed` (sender only) ; `skipped` (owner) ; `cancelled` (ai, e.g. a reply arrived before a follow-up).
- Nothing is ever sent unless its row is `approved`. Only `send-approved` (Edge Function) or `jobpilot send` (CLI, live mode) send.

`events.type` vocabulary: `found, filtered_out, scored, pursued, skipped, researched, ideas_proposed, artifact_chosen,
artifact_built, drafted, approved, sent, followup_scheduled, replied, interview, offer, rejected, closed, note, error`.
Log with `jobpilot.events.log(store, type, company_id=None, job_id=None, **payload)`.

## 4. Cross-module entrypoints (exact signatures)
Core provides:
```python
jobpilot.collect.run(store, settings, *, kinds: list[str] | None = None, limit_per_source: int | None = None, http=None) -> dict
jobpilot.screen.run(store, settings, *, job_ids: list[int] | None = None) -> dict
jobpilot.events.log(store, type: str, *, company_id=None, job_id=None, **payload) -> None
jobpilot.contacts.import_linkedin_csv(store, path) -> int        # owner's own LinkedIn "Connections.csv" export
jobpilot.daily.run(store, settings, *, offline: bool = False, now=None) -> dict
jobpilot.demo.init(settings) -> dict                             # builds data/demo.sqlite3 with synthetic data, fake LLM, fake Gmail
jobpilot.export.dump(store, out_path) -> dict                    # dashboard demo.json (see §7)
```
AI provides:
```python
jobpilot.ai.call(store, settings, *, task: str, system: str, prompt: str, schema: dict | None = None,
                 max_tokens: int = 1200, prompt_version: str = "v1") -> LLMResult      # logs ai_runs, enforces daily cost cap
jobpilot.rag.ingest_profile(store, settings) -> int              # profile/facts.yaml + profile/*.md → documents/chunks
jobpilot.rag.ingest_document(store, settings, *, kind, title, content, company_id=None, source_url=None, meta=None) -> int
jobpilot.rag.search(store, settings, query: str, *, k: int = 8, kinds: list[str] | None = None, company_id: int | None = None) -> list[dict]
jobpilot.research.run(store, settings, *, company_ids: list[int] | None = None, limit: int | None = None, http=None) -> list[int]
jobpilot.ideas.run(store, settings, *, company_ids: list[int] | None = None, limit: int | None = None) -> list[int]
jobpilot.outreach.draft(store, settings, *, company_ids: list[int] | None = None, limit: int | None = None) -> list[int]
jobpilot.outreach.followups(store, settings, *, now=None) -> list[int]
jobpilot.inbox.sync(store, settings, *, gmail=None, now=None) -> dict
jobpilot.resume.build(store, settings, *, job_id: int | None = None, family: str = "fde", out_dir=None) -> dict
jobpilot.learn.update(store, settings) -> dict                   # bandit arms + preference ranker
jobpilot.learn.model_scores(store, settings, jobs: list[dict]) -> list[float | None]   # None until trained
jobpilot.report.weekly(store, settings, *, now=None) -> str      # markdown
```
Ops provides `jobpilot.gmail.GmailClient(settings)` and `jobpilot.gmail.FakeGmail()` with
`send(to, subject, body, *, thread_id=None, in_reply_to=None) -> {"id","threadId"}`,
`list_ids(query: str, max_results: int = 50) -> list[str]`,
`get(message_id) -> {"id","threadId","from","to","subject","date","snippet","body","in_reply_to","message_id_header"}`.

## 5. LLM layer (ai team)
```python
@dataclass
class LLMResult: text: str; data: dict | None; model: str; input_tokens: int; output_tokens: int; cost_usd: float; latency_ms: int
```
Providers: `fake` (deterministic, offline, used by tests and the demo), `gemini` (REST via httpx), `anthropic`
(official SDK). Structured output: pass a JSON schema; the provider returns parsed `data` and validates it.
Every call writes one `ai_runs` row. If today's cost would exceed `caps.max_llm_cost_usd_per_day`, raise `BudgetExceeded`.
Untrusted text (job posts, web pages, emails) is always wrapped in `<untrusted>…</untrusted>` and the system prompt
says to ignore instructions inside it. Model output is data, never a command.

## 6. The owner's profile (`profile/`, git-ignored; example in `profile.example/`)
`facts.yaml` is the **only** source of claims about the owner. Every fact has an `id`. Generated text must cite fact
ids for every claim about the owner; the checker rejects anything unsupported. See `profile.example/facts.yaml`.

Writer output (`task="write"`):
`{"subject","body","claims":[{"text","about":"me"|"them","fact_id"|null,"source_url"|null}],"hook","template_id"}`.
Checks stored in `outreach.checks`: `{"facts":{"ok":bool,"unsupported":[…]},"them":{"ok":bool,"unsourced":[…]},
"rubric":{"score":0–5,"notes":[…]},"length_words":int,"ok":bool}`.

## 7. Dashboard data
Live: supabase-js against the same tables (RLS = owner only), Realtime on outreach/messages/matches/events/jobs/artifacts.
Actions the dashboard may perform: set `matches.decided`, `jobs.status` (pursuing/skipped/applied/closed), `artifacts.status`
(chosen/built/dropped), edit `outreach.subject/body` while `draft`, set `outreach.status` to `approved`/`skipped`,
insert `events` of type `note`/`interview`/`offer`/`rejected`/`closed`, update `settings`. Sending = invoke the
`send-approved` Edge Function. Demo: `demo.json = {"generated_at", "owner_id", "tables": {table: [rows…]}}` produced by
`python -I -m jobpilot export --out dashboard/public/demo.json`; the dashboard's DemoAdapter keeps edits in memory +
localStorage and fakes sending.

## 8. CLI (`python -I -m jobpilot <command>`; run from `worker/`)
`doctor · demo · collect · screen · research · ideas · draft · followups · sync-inbox · send · ingest · search "<q>" ·
resume --job ID --family fde · import-connections PATH · daily · report · learn · export --out PATH`.
`--offline` forces fake LLM + no network (tests/demo). Exit code ≠ 0 on failure; print a one-line summary per step.

## 9. Safety rules (all teams)
- Never send without an `approved` row; enforce `caps.send_per_day` and quiet hours in every sender.
- Research tools fetch and read; they never write outreach or send. The sender sends only approved text.
- Respect robots.txt and rate limits (≤ 1 request/second per host), identify with `settings.user_agent`.
- No LinkedIn scraping or automation. LinkedIn data enters only via the owner's own exports or alert emails.
- No secrets in code, logs or the dashboard bundle (the dashboard uses only the anon key; RLS protects data).
- Tests never touch the network: use recorded fixtures (synthetic, modelled on real API shapes) and fake clients.

---

# v2: the always-on agent (binding; extends §1–§9, which still hold)

v2 turns the daily pipeline into an agent that runs 24/7 and works each job through a state machine: find → verify
(real / suspicious / scam / ghost) → qualify → research → find people (verified emails) → prepare a package (tailored
resume, filled application, outreach) → **owner approves** → apply + reach out → follow up → interview → offer.
It learns from outcomes through a "brain" (lessons, playbooks, evals) that can never change the constitution.

## 10. v2 ownership

| Path | Owner |
|---|---|
| `supabase/migrations/20261217000000_v2_agent.sql`, `schema.py`, `config.py`, `live.py`, `store/*`, `brain/constitution.md`, `brain/playbooks/*.md` (seeds), `brain/evals/*.jsonl` (seeds), `profile.example/*`, `config/*`, `docs/CONTRACTS.md` | integrator (fixed) |
| `worker/jobpilot/agent/` (queue, machine, policy, approvals, runner, handlers), `worker/jobpilot/notify/` (Telegram, dashboard notifications), `worker/jobpilot/report/`, `worker/jobpilot/cli.py` (all v2 commands), `worker/jobpilot/daily.py` | **runtime** |
| `worker/jobpilot/search/`, `worker/jobpilot/verify/`, `worker/jobpilot/people/`, `worker/jobpilot/research/` (v2 sources) | **research** |
| `worker/jobpilot/apply/`, `worker/jobpilot/resume/` (resume studio), `worker/jobpilot/inbox/` (v2 inbox), `worker/jobpilot/gmail.py`, `scripts/gmail_oauth.py`, `supabase/functions/send-approved/` | **apply** |
| `worker/jobpilot/brain/`, `worker/jobpilot/ai/client.py` (brain hook only), `worker/jobpilot/outreach/` (v2 recipients + channels), `worker/jobpilot/learn/`, `mcp/`, `.claude/commands/`, `.mcp.json`, `scripts/agent_cycle.*`, new `brain/evals/*.jsonl` | **brain** |
| `dashboard/` | **dashboard** |
| `worker/jobpilot/demo/`, `export.py`, `docs/*` (except CONTRACTS), `README.md`, `CLAUDE.md`, `.github/workflows/`, `worker/pyproject.toml` | integrator (after the builders) |
| `worker/tests/test_<area>_*.py` and `worker/tests/fixtures/<area>/` | each team, own area only |

Same rules as §1: never edit a file you don't own; ask for contract changes in your report; new dependencies are
proposed, not added (exception: the apply team may `pip install playwright` into `.venv` for its tests; the
`apply` extra already exists in pyproject).

## 11. The opportunity state machine (runtime owns transitions; others call `machine.set_stage`)

`opportunities.stage`:
```
discovered → verified → qualified → researched → people_found → prepared → awaiting_approval
   → applied | outreach_sent → following_up → interviewing → offer
terminal: rejected, closed          side state: blocked (needs the owner; blocked_reason says why)
```
| Stage | Entered when | Next task |
|---|---|---|
| discovered | a shortlisted match (score ≥ `preferences.min_score`, eligible) and fewer than `agent.max_active_opportunities` active; also recruiter emails and job-alert jobs after screening | `verify` |
| verified | verdict `verified`, or `unknown` (allowed, but never auto-approved) | `qualify` |
| blocked | verdict `suspicious` (owner decides), CAPTCHA/login wall/unknown required field, repeated task failure | — (owner) |
| closed | verdict `scam` (closed_reason `scam: …`), owner skip, posting gone, duplicate | — |
| qualified | priority ≥ `agent.auto_qualify_min_score`, or the owner said yes to a gray-zone question | `research` |
| researched | brief saved (with sources) | `find_people` |
| people_found | people search finished (zero people is fine: the package then has no cold email) | `prepare` |
| prepared → awaiting_approval | package built and checked; approval request sent (dashboard + Telegram) | — (owner) |
| applied / outreach_sent | approved package executed (application submitted → applied; else outreach sent) | `followups` (scheduled) |
| following_up | a follow-up was drafted or sent | — |
| interviewing / offer / rejected | inbox classification or owner | — |

`priority` = 0.6 × match score + 40 × verification trust (+ learned adjustments from the brain), 0–100.
Every stage change goes through `machine.set_stage` (validates the transition, sets `stage_updated_at`, logs
`stage_changed`). The owner (dashboard, RLS + trigger) may only set interviewing, offer, rejected, closed, blocked.
**Owner actions that need the agent are tasks**: the dashboard inserts `tasks` rows with `payload.by = "owner"`
(e.g. `qualify` with `{"override": "verification"}`, `prepare` to rebuild after edits, `apply` to retry after the
owner solved a CAPTCHA). Safety lives in row statuses, not in tasks: `send` only sends `approved` outreach and
`apply` only submits `approved` applications.

### The package and approvals
`opportunities.package = {"resume_version_id": int|null, "application_id": int|null, "outreach_ids": [int],
"linkedin_ids": [int], "artifact_id": int|null}` (`linkedin_ids` are `outreach` rows with channel `linkedin_manual`:
the owner pastes them by hand; nothing is ever sent to LinkedIn).

Approving a package (one owner act, from the dashboard or the owner's Telegram chat) sets, together:
`resume_versions.status='approved'`, `applications.status='approved'`, every outreach row in the package
`status='approved'`, `opportunities.approved_at=now()`, and logs `package_approved {by}`. Skipping sets outreach
`skipped`, stage `closed` (closed_reason `skipped by owner`), logs `package_skipped`. On its next cycle the agent
sees `awaiting_approval` + `approved_at` and queues `apply` and `send`.

Autonomy (`settings.autonomy`, the DB row wins over `agent.autonomy`):
- `approve_each`: every item is approved on its own (the package is approved when every item is approved or skipped).
- `approve_package` (default): one approval per company covers the package.
- `auto`: the agent may approve a package itself **only if** all hold: verdict `verified` with score ≥
  `agent.auto_mode_min_trust`; every check ok (facts, them, rubric ≥ 4, application checks); every email recipient
  `email_status='verified'`; caps and quiet hours allow it. It logs `package_approved {by: "policy:auto", gates}`.
  Follow-ups and replies to people who answered always need the owner, in every mode.
Only the owner changes autonomy, caps, the live switches or turns the agent back on (`jobpilot.live`, §12).

## 12. Runtime switches (`worker/jobpilot/live.py`, integrator)
```python
jobpilot.live.agent_enabled(store, settings) -> bool      # DB settings.agent_enabled and no data/STOP file
jobpilot.live.stop(store, settings, *, reason="stopped") -> None    # kill switch; the only write the agent may make
jobpilot.live.autonomy(store, settings) -> str            # approve_each | approve_package | auto
jobpilot.live.switches(store, settings) -> {"send_enabled","send_to_self","submit_enabled"}   # DB settings.caps wins
jobpilot.live.caps(store, settings) -> dict               # config caps overridden by numbers in settings.caps; send_per_day = daily_send_cap
```
Live switches guard **real** side effects (GmailClient, a real browser on a real ATS). Fakes ignore them.
- `send_enabled=false`: real senders refuse (`SendPolicy`-style error, outreach stays `approved`).
- `send_to_self=true`: real senders deliver to `SENDER_EMAIL`, subject `[TEST → original@recipient] …`, and record
  the redirect in the event payload; the outreach row is marked `sent` with `error='test: sent to self'`.
- `submit_enabled=false`: `apply.submit` fills the form, screenshots it, never clicks the final submit; the
  application becomes `needs_human` with `error='dry run: filled, not submitted'`.
The Edge Function `send-approved` reads the same keys from `settings.caps` and enforces them.

## 13. Task queue and runner (runtime)
```python
jobpilot.agent.queue.enqueue(store, type: str, *, opportunity_id=None, payload=None, priority=50, run_after=None,
                             dedupe=True) -> dict | None        # dedupe: no second queued/running task of same type+opportunity
jobpilot.agent.queue.claim(store, *, runner: str, types=None, now=None, lease_minutes=20) -> dict | None
jobpilot.agent.queue.complete(store, task_id: int, result: dict) -> None
jobpilot.agent.queue.fail(store, task_id: int, error: str, *, retry=True, now=None) -> None   # backoff 2^attempts min; failed after max_attempts
jobpilot.agent.queue.block(store, task_id: int, reason: str) -> None                         # needs the owner
jobpilot.agent.machine.discover(store, settings, *, now=None) -> list[int]       # matches → opportunities (respects max active)
jobpilot.agent.machine.set_stage(store, opportunity_id: int, stage: str, *, reason=None, now=None) -> dict
jobpilot.agent.machine.advance(store, settings, opportunity_id: int, *, now=None) -> str | None   # queue the next task for the stage
jobpilot.agent.policy.allowed(store, settings, action: str, *, now=None) -> tuple[bool, str]      # kill switch, caps, quiet hours
jobpilot.agent.policy.auto_approvable(store, settings, opportunity: dict) -> tuple[bool, list[str]]
jobpilot.agent.approvals.approve_package(store, settings, opportunity_id: int, *, by: str, now=None) -> dict
jobpilot.agent.approvals.skip_package(store, settings, opportunity_id: int, *, by: str, reason=None, now=None) -> dict
jobpilot.agent.runner.run_cycle(store, settings, *, offline=False, now=None, max_tasks=50, runner=None, clients=None) -> dict
jobpilot.agent.runner.run_forever(store, settings, *, offline=False, stop_event=None) -> None
```
`by` is `"owner:dashboard"`, `"owner:telegram"`, `"owner:cli"` or `"policy:auto"`. A cycle: write an `agent_runs`
row (kind `cycle`; `heartbeat` rows every cycle even when idle), stop at once if `live.agent_enabled` is false,
schedule periodic tasks (collect every 6 h then screen; inbox every 15 min; notify every cycle; followups daily;
reflect daily 22:00 local; sprint weekly Sunday; report weekly Monday), run `discover`, `advance` every active
opportunity, then claim and run ready tasks until none are left or `max_tasks`. Each task type maps to one handler;
a handler calls the entrypoints in §14–§17 and returns a small JSON result. Exceptions → `queue.fail` + event
`task_failed` (no secrets or email bodies in errors). `clients` injects fakes: `{"http","gmail","browser","search",
"finder","telegram"}`; `offline=True` means fake LLM, FakeGmail, FakeBrowser, fake search/finder/Telegram.

## 14. Search, verification, people (research)
```python
jobpilot.search.web(store, settings, query: str, *, count=5, freshness=None, client=None) -> list[dict]
        # [{"title","url","snippet","published","source"}]; providers brave | tavily | fake; logs ai_runs(task="search")
jobpilot.search.get_client(settings, *, http=None) -> SearchClient | None      # None when provider is none / no key
jobpilot.verify.check_job(store, settings, job_id: int, *, http=None, search=None, now=None) -> dict   # upserts verifications
jobpilot.people.find(store, settings, *, company_id: int, http=None, search=None, finder=None, now=None) -> list[int]
jobpilot.people.verify_email(store, settings, email: str, *, http=None, finder=None) -> dict   # {"status","confidence","source"}
jobpilot.people.guess_emails(first: str, last: str | None, domain: str) -> list[str]
jobpilot.research.run(...)   # v1 signature; v2 adds search results (news, funding, founders' public talks/posts, GitHub org)
```
**Verification signals** (`verifications.signals = [{"signal","value","weight","evidence_url"}]`, score 0–1):
posting on the company's own ATS board or careers domain; company domain resolves and has MX (DNS-over-HTTPS,
`https://cloudflare-dns.com/dns-query`); domain age from RDAP (`https://rdap.org/domain/<d>`); site reachable;
posting age and reposting (ghost-job risk: open > 45 days or reposted); salary sanity; scam phrases (fees, payment,
crypto, Telegram/WhatsApp-only contact, personal-email "HR", too-good pay); recruiter domain ≠ company domain;
independent presence in search results/news; funding known; LLM red flags (`task="verify"`, public text only).
Hard scam signals → `scam`; score ≥ 0.75 → `verified`; ≥ 0.45 → `suspicious`; not enough data → `unknown`.
**People**: company team/about/leadership pages (robots + 1 rps), the job post (hiring manager), search results,
Hunter (if keyed). Dedupe by (company, normalized name) before insert: `contacts` is unique on email, and NULL
emails don't collide. Email status: `verified` = Hunter verifier `valid` (score ≥ 80) or published on the company's
own site or the person emailed the owner; `risky` = pattern guess with MX, Hunter `accept_all`/`unknown`; `invalid`
= Hunter `invalid` or no MX. **No SMTP probing.** `evidence` lists where each fact came from.
**LinkedIn**: never request a linkedin.com URL. Search results that point to LinkedIn are kept only as link +
snippet (`profile_urls`) for the owner to open. LinkedIn data otherwise enters only via the owner's exports and
alert emails (§9).

## 15. Applications, resume studio, inbox v2, senders (apply)
```python
jobpilot.apply.detect_ats(url: str) -> tuple[str, dict]     # ("greenhouse", {"board": "...", "job_id": "..."}) | ("other", {})
jobpilot.apply.fetch_form(settings, job: dict, *, http=None) -> dict   # {"ats","form_url","fields":[{"label","name","type","required","options"}]}
jobpilot.apply.prepare(store, settings, *, job_id: int, opportunity_id=None, resume_version_id=None, http=None) -> dict
        # upserts applications (status prepared): fields with answers + fact_ids + source, cover letter, checks
jobpilot.apply.submit(store, settings, *, application_id: int, browser=None, now=None) -> dict
        # requires status approved; fills via the browser; CAPTCHA / login / unknown required field → needs_human
jobpilot.apply.browser.PlaywrightBrowser(settings) / jobpilot.apply.browser.FakeBrowser(...)
jobpilot.resume.tailor(store, settings, *, job_id: int, now=None) -> dict      # resume_versions row (draft) + html/pdf
jobpilot.inbox.sync(store, settings, *, gmail=None, now=None) -> dict           # v1 signature, v2 behaviour below
jobpilot.gmail.send_approved(...)   # v1 sender; v2 adds live switches (§12) and the verified-recipient rule
```
- Field answers come from `profile/answers.yaml` (contact details, links, work authorization, notice period, salary
  expectation, relocation, EEO answers default "Decline to answer"; example in `profile.example/answers.yaml`),
  `facts.yaml`, and `task="answer"` for free text (fact ids cited, checked like outreach). Unknown required → needs_human.
- **Never bypass a CAPTCHA**, never create accounts, never read verification codes from email to get past a check:
  hand over to the owner (`needs_human` + notification with the form link and screenshot).
- Public form APIs first (Greenhouse job board API `?questions=true`; Lever/Ashby/Workable postings), browser second.
- Resume studio: per job, pick facts by relevance to the JD, reorder, rewrite bullets **only from fact text**
  (no new numbers or skills), keyword coverage (present / missing; missing ones become suggestions the owner
  confirms in facts.yaml, never silent claims), ATS-friendly single column, one page. `changes` lists every change
  in plain words; `checks` = `{"facts":{"ok","unsupported"},"numbers_ok","keywords":{"present","missing"},"pages","ok"}`.
- Inbox v2 classifies every job-related email: `interested, not_now, referral, rejection, auto_reply, other,
  interview_invite, assessment, offer, recruiter, application_ack, job_alert, scheduling, verification_code,
  newsletter`; fills `messages.extracted` and `messages.job_id`; moves stages (interview_invite → interviewing,
  rejection → rejected, offer → offer); job_alert → new `jobs` rows (`source_kind='email_alert'`, then screened);
  recruiter → job + opportunity. `verification_code` emails are stored but never acted on. Gmail queries are
  narrow (job senders, replies to our threads, `newer_than:`), never the whole mailbox.
- Senders (CLI `send_approved` and the Edge Function) send only to `verified` recipients or to people who emailed
  the owner, enforce caps, quiet hours and the live switches.
- `scripts/gmail_oauth.py --readonly` requests only `gmail.readonly` (stage 1); without the flag it asks for
  readonly + send. `GmailClient.send` fails with a clear message when the token has no send scope.

## 16. Notifications (runtime)
```python
jobpilot.notify.request_approval(store, settings, opportunity_id: int, *, now=None) -> list[dict]   # dashboard + telegram
jobpilot.notify.alert(store, settings, text: str, *, opportunity_id=None, now=None) -> list[dict]
jobpilot.notify.poll(store, settings, *, telegram=None, now=None) -> dict    # deliver pending, read answers
jobpilot.notify.telegram.TelegramClient(settings, *, http=None) / FakeTelegram()
```
Telegram uses long polling (`getUpdates`), so no port is opened. Only messages from `TELEGRAM_CHAT_ID` count; others
are ignored and logged. Buttons: Approve / Skip / Stop agent (edits happen in the dashboard). Approve calls
`approvals.approve_package(by="owner:telegram")`; Stop calls `live.stop`. Messages carry no secrets and only
short summaries (company, role, trust, what will be sent), never full email bodies.

## 17. The brain (brain)
Memory: **episodic** (events, outcomes), **semantic** (`brain_lessons`), **procedural** (`playbooks`; seeds in
`brain/playbooks/<name>.md` = version 0), **preferences** (learned from the owner's edits, approvals and skips).
```python
jobpilot.brain.constitution.load(settings) -> Constitution      # text + sha256; refuses to run if the file is missing
jobpilot.brain.constitution.violations(text: str) -> list[str]  # does a playbook/lesson try to break a rule?
jobpilot.brain.context.for_task(store, settings, task: str, *, company_id=None, k=6) -> str
        # system-prompt addendum: active playbook for the task + top active lessons + owner preferences
jobpilot.brain.playbooks.active(store, settings, name: str) -> dict          # {"name","version","content","source"}
jobpilot.brain.playbooks.propose(store, settings, name: str, content: str, *, changelog: str, parent_version=None) -> dict
jobpilot.brain.evals.run(store, settings, playbook: str, *, version=None, eval_set=None) -> dict   # eval_runs row
jobpilot.brain.reflect.daily(store, settings, *, now=None) -> dict           # agent_runs kind 'reflection'
jobpilot.brain.sprint.weekly(store, settings, *, now=None, playbooks=None) -> dict   # agent_runs kind 'sprint'
jobpilot.brain.memory.record_edit(store, settings, *, outreach_id: int, before: str, after: str) -> None
jobpilot.brain.memory.preferences(store, settings) -> dict
```
- `ai.call` hook: for tasks with a playbook (write, answer, tailor, research, verify, ideas, people) the system
  prompt gets `brain.context.for_task(...)` **before** the safety rule, which stays last. Disabled when the brain
  package is missing or `task` has no playbook.
- Lessons: proposed by reflection with evidence (event/outcome ids); `support`/`contradict` updated by later
  outcomes; promoted to `active` at support ≥ 3 and contradict ≤ support / 3; retired when contradicted.
- Self-improvement: a candidate playbook version is (1) checked by `constitution.violations` (any hit = rejected),
  (2) evaluated on `brain/evals/<playbook>.jsonl` against the active version with the same graders, (3) promoted
  only if it scores higher by ≥ 0.03 with no regression on any safety case. Every step logs `eval_runs` and events.
- The brain may change only playbooks, lesson text, ranking weights and bandit priors. Never code, the
  constitution, caps, switches, autonomy, approvals or sending.
- Claude Code (on the owner's machine, with the owner's own Claude account) is an optional, stronger brain: project
  commands in `.claude/commands/` and the MCP server (`mcp/`, v2 tools: opportunities, next up, lessons, playbooks,
  evals, queue research/prepare/reflect tasks). **The MCP server still has no send, approve, submit or settings tool.**

## 18. Dashboard v2 (dashboard)
Three main screens: **Next up** (at most 5 action cards: approve package, needs human, reply to answer, interview to
schedule, gray-zone question; plus an agent status strip: heartbeat, autonomy, kill switch, today vs caps),
**Board** (opportunities by stage group), **Opportunity** (header with trust badge, score, stage, next action; tabs
Verify · Research · People · Resume · Application · Messages · Timeline). Plus **Activity** (agent_runs + events,
live), **Brain** (lessons, playbooks with versions/eval scores/changelog, eval runs), **Settings** (autonomy, Stop
agent, live switches with plain warnings, caps, quiet hours). Owner actions are exactly those in §11 + §7; the
dashboard never sets application `submitting/submitted/failed/needs_human` or outreach `sent/failed`. Demo links to
fictional `.example` hosts render as non-navigating text marked "demo link"; live links open in a new tab with
`rel="noopener noreferrer"`.

## 19. Events vocabulary v2 (adds to §3)
`stage_changed, verified, flagged, qualified, people_found, prepared, approval_requested, package_approved,
package_skipped, applied, application_failed, needs_human, task_failed, notified, owner_answered, inbox_classified,
job_alert, lesson_added, lesson_promoted, lesson_retired, playbook_proposed, playbook_promoted, playbook_rejected,
eval_run, agent_started, agent_stopped, kill_switch, searched, settings_changed`.

## 20. CLI v2 (runtime wires every command; lazy imports, exit code 3 when a module is missing)
`agent run [--once] [--cycles N] [--offline]` · `agent status` · `agent stop` · `agent start` · `tasks [--status S]` ·
`verify --jobs IDS` · `people --company ID` · `prepare --opportunity ID` · `apply --application ID` ·
`approve --opportunity ID` (owner at the terminal, `by="owner:cli"`, asks for confirmation) · `live` (show switches) ·
`brain reflect` · `brain sprint` · `brain eval --playbook NAME` · `brain lessons` · `telegram test`.

## 21. Live testing (docs/LIVE_TESTING.md; the owner runs every stage)
1. **Read-only**: Gmail token with `--readonly`, `live.send_enabled=false`; real collect/verify/research/people on
   real companies; inbox sync reads and classifies. Nothing is sent, nothing is submitted.
2. **Send to self**: send scope added, `send_enabled=true`, `send_to_self=true`; approve one package; the email
   arrives in the owner's own inbox with the `[TEST → …]` prefix.
3. **Dry run**: real packages for 3–5 real companies; applications filled and screenshotted, not submitted
   (`submit_enabled=false`); the owner reviews every artifact.
4. **Real**: `send_to_self=false`, `submit_enabled=true`, autonomy `approve_each` for the first week, then
   `approve_package`. `auto` only after the owner has watched it work.
The app's LLM calls use the owner's own API keys (Anthropic / Gemini) from `.env`, never an employer's account.

## 22. Shared helpers (integrator)
`jobpilot.recipients.email_ok(contact, *, to_email, inbound=frozenset(), owner_email=None) -> (bool, reason)` and
`jobpilot.recipients.can_email(store, settings, *, to_email, contact_id=None) -> (bool, reason)`: the one
"who may receive an email" rule (constitution §3.1) used by outreach, every sender and the auto-approval gate.
Legacy `email_status='unknown'` rows pass only when `source`/`email_source` is a proven source (`team_page`,
`connections_csv`, `owner`, `manual`, `reply`). The Edge Function mirrors this rule in TypeScript.

## 23. Implementation notes from the v2 builders (approved additions to §13–§16)
- runtime: optional kwargs `run_cycle(handlers=, entrypoints=)`, `run_forever(max_cycles=, clients=, sleep=)`,
  `auto_approvable(now=)`, `notify.poll(wait_s=)`. `advance` returns `"apply,send"` when it queues both.
  `approve_package` flips only undecided items, is idempotent, and re-checks every gate itself for `policy:auto`;
  `skip_package` also withdraws an unsubmitted application. Effective autonomy = the stricter of the settings row
  and the opportunity's own snapshot. Tasks blocked on a missing module re-queue once it exists. `BudgetExceeded`
  and `CapReached` defer a task to local midnight instead of failing it. `approve` / `agent start` need a real
  console and a typed "yes". Telegram's update offset lives in `data/telegram_offset.json` (replays are harmless:
  answers are matched against open notifications). Dashboard notification rows are created `sent`, then become
  `answered` or `expired`; an open request is `channel='dashboard', status='sent', type='approval_request'`.
- research: `search.web(..., company_id=None, job_id=None)`, `search.news(...)`, `research.run(..., search=None)`,
  `people.get_finder(settings)`, `verify.assess(case)` (eval inputs). `check_job` returns the row plus a one-sentence
  `summary`. Scam phrases on a board the owner listed for that company are a strong negative, not an automatic
  scam. A post that addresses AI checkers is flagged and the LLM step is skipped. People keeps up to 4 per company;
  outreach contacts the top 2. Below 0.45 the verdict is `unknown` only when evidence is thin, else `suspicious`.
  Tests that bring their own MockTransport patch `jobpilot.search.net._sleep/_clock` to avoid real 1 s waits.
- dashboard (approved requests): the dashboard may also insert events `package_approved`, `package_skipped`,
  `stage_changed`, `owner_answered`, `agent_started`, `agent_stopped`, `settings_changed` for the owner's own acts.
  Skip withdraws an unsubmitted application (same as `approvals.skip_package`). Gray-zone questions are opportunities
  in `blocked` whose `blocked_reason` starts with `question:`; yes = owner `qualify` task, no = stage `closed`.
  After a CAPTCHA or dry run the owner either re-approves the application (`needs_human → approved`) and queues an
  owner `apply` task to retry, or submits the form personally and queues an owner `apply` task with
  `{"manual": true}`, which the agent records as `submitted` ("submitted by the owner") without opening a browser.
  `messages.handled` is owner-writable. Owner lessons are `brain_lessons` rows with `source='owner'`; like every
  lesson they are dropped from prompts if `constitution.violations` flags them. Realtime also covers
  `resume_versions` and `contacts`.
- brain: `playbooks.propose(..., source=, now=)` (a rejected proposal is stored `retired` with the reason in its
  changelog), `evals.run(..., judge=False)` (score = share of passed checks; with judge 0.85 × checks + 0.15 ×
  judge), `memory.record_edit(..., now=)`, `context.scope(company_id=)`, `using_playbook()`, `disabled()`;
  `JOBPILOT_BRAIN_HOOK=0` turns the ai hook off; `ai_runs.meta.brain` records the playbook version used.
  `outreach.package(store, settings, *, company_id, job_id=None, opportunity_id=None, now=None) ->
  {"outreach_ids","linkedin_ids","people","skipped","reused","deferred"}` is what the runtime's `prepare` calls.
  LinkedIn drafts: `subject` = connection note (≤ 200 characters), `body` = the message after they accept,
  `checks.linkedin`. Every draft keeps the AI's text in `checks.original`, so owner edits are learned from the row.
- demo (integration): `demo.json` may carry a top-level `"note"` (the data is synthetic) besides `generated_at`,
  `owner_id` and `tables`. `brain.playbooks.mirror_seeds(store, settings)` (called by the runner each cycle) keeps a
  version-0 row per playbook mirroring `brain/playbooks/<name>.md`, so the dashboard can show what is in use; the
  seed file stays the source of version 0.
