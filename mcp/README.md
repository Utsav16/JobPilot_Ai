# jobpilot_mcp: JobPilot for Claude (MCP, stdio)

A local [Model Context Protocol](https://modelcontextprotocol.io) server. It lets Claude Desktop or Claude Code read
your JobPilot pipeline and make small owner-level edits. It runs on your laptop over **stdio**: no port is opened,
and nothing is reachable from the network. It opens the same store as the worker (`load_settings()` +
`open_store()`), so local SQLite or your Supabase project, as configured in `.env` and `config/settings.yaml`.

| Tool | What it does |
|---|---|
| `today()` | Drafts to review, replies to handle, follow-ups due, strong matches, artifacts in progress, sends left today |
| `matches(min_score=60, limit=20)` | Undecided matches, best first, with reasons |
| `company(name_or_id)` | Jobs, latest brief, artifacts, contacts, outreach, messages and events for one company |
| `pipeline()` | Counts per stage and the company funnel |
| `search_docs(query, k=6)` | Hybrid search over your documents (`jobpilot.rag.search`) |
| `stats(days=30)` | Sends, reply rate overall and per template, interviews, offers, LLM cost |
| `add_note(company, text)` | Adds a `note` event to a company's timeline |
| `set_decision(job_id, decision)` | `pursue` (job becomes pursuing) or `skip` (job becomes skipped) |
| `draft_followups()` | Runs `jobpilot.outreach.followups`, which creates **drafts only** |

v2 (the always-on agent and its brain, CONTRACTS §17):

| Tool | What it does |
|---|---|
| `next_up(limit=5)` | At most 5 action cards (packages to approve, needs a human, replies, interviews, questions) + status strip |
| `list_opportunities(stage="active")` | Opportunities by stage (`active`, `all` or one stage), highest priority first |
| `opportunity_detail(opportunity_id)` | Job, company, verification, brief, people, package (resume, application, drafts), tasks, events |
| `agent_status()` | Kill switch, autonomy, live switches, today vs caps, last runs, task queue, brain and constitution state |
| `list_lessons(status, scope)` | Brain lessons with support / contradict counts |
| `get_playbook(name, version)` | Playbook text, versions with eval scores and changelogs, recent eval runs |
| `propose_lesson(text, scope, evidence)` | Stores a **proposed** lesson (outcomes must support it before any prompt uses it) |
| `propose_playbook(name, content, changelog)` | Stores a **candidate** version; only the weekly eval gate can promote it |
| `run_eval(playbook, version)` | Runs the synthetic eval set for a version and records an `eval_runs` row |
| `queue_task(type, opportunity_id, payload)` | Queues `verify`, `research`, `find_people`, `prepare`, `reflect`, `sprint` or `report` with `payload.by="claude-code"` |

Proposals that conflict with `brain/constitution.md` (skip approval, raise caps, email guessed addresses, automate
LinkedIn, bypass CAPTCHAs, invent claims, ...) are rejected by `jobpilot.brain.constitution.violations`.
**There is no tool that approves, sends, submits or changes settings** (autonomy, caps, quiet hours, live switches,
kill switch); `tests/test_ops_mcp.py` checks the tool list.

**There is no send or approve tool, by design.** Claude reads untrusted text here (job posts, company pages,
recruiter emails). If it could also send email, one malicious page could make it email your data to someone. That
combination is the "lethal trifecta" (see `docs/SAFETY.md`). Drafts become email only after you approve them in the
dashboard and press Send. Outside text in tool results is wrapped in `<untrusted>…</untrusted>`, and the server's
instructions tell Claude to treat it as data.

## Install (once)

From the repository root, in the same virtual environment as the worker:

```bash
python -m venv .venv
# Windows
.venv\Scripts\python -I -m pip install -e "./worker[mcp]" -e ./mcp
# macOS / Linux
.venv/bin/python -I -m pip install -e "./worker[mcp]" -e ./mcp
```

Use editable installs (`-e`): JobPilot finds `config/`, `.env`, `profile/` and `data/` relative to the `worker`
folder, so it doesn't matter which directory the client starts the server in. The `jobpilot` package is not listed
as a dependency of `jobpilot-mcp`. That way pip never pulls a different package with that name from PyPI.

Check it starts (it waits for a client on stdin; press Ctrl+C to stop):

```bash
.venv/bin/python -I -m jobpilot_mcp
```

Keep secrets in `.env` (git-ignored), not in the client config below. The server reads `.env` itself.

## Claude Desktop

Settings > Developer > Edit Config opens `claude_desktop_config.json`
(Windows: `%APPDATA%\Claude\claude_desktop_config.json`, macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`).
Use absolute paths:

```json
{
  "mcpServers": {
    "jobpilot": {
      "command": "C:\\Users\\you\\jobpilot\\.venv\\Scripts\\python.exe",
      "args": ["-I", "-m", "jobpilot_mcp"],
      "cwd": "C:\\Users\\you\\jobpilot",
      "env": {
        "JOBPILOT_SETTINGS": "C:\\Users\\you\\jobpilot\\config\\settings.yaml"
      }
    }
  }
}
```

On macOS: `"command": "/Users/you/jobpilot/.venv/bin/python"`, `"cwd": "/Users/you/jobpilot"`. `cwd` is optional, and
clients that don't support it can ignore it (paths are resolved from the package). `env` is only for non-secret
overrides such as `JOBPILOT_SETTINGS` or `JOBPILOT_MODE`. Restart Claude Desktop completely after editing. The
server's stderr goes to `mcp-server-jobpilot.log` in Claude's log folder.

## Claude Code

```bash
# for you, in every project (stored in ~/.claude.json)
claude mcp add --transport stdio --scope user jobpilot -- /Users/you/jobpilot/.venv/bin/python -I -m jobpilot_mcp

# with a non-secret override (keep another option between --env and the server name)
claude mcp add --env JOBPILOT_MODE=supabase --transport stdio jobpilot -- C:/Users/you/jobpilot/.venv/Scripts/python.exe -I -m jobpilot_mcp

claude mcp list
```

Or use the project-scoped `.mcp.json` at the repository root (interactive Claude Code asks before using it):

```json
{
  "mcpServers": {
    "jobpilot": { "type": "stdio", "command": "${JOBPILOT_PYTHON:-.venv/Scripts/python.exe}",
                  "args": ["-I", "-m", "jobpilot_mcp"] }
  }
}
```

The default is the Windows venv (`.venv/Scripts/python.exe`, relative to the repository root where Claude Code
starts). On macOS/Linux set the Unix venv before starting Claude Code: `export JOBPILOT_PYTHON="$PWD/.venv/bin/python"`
(an absolute path also works on Windows, e.g. `C:/Users/you/jobpilot/.venv/Scripts/python.exe`).

### Project commands (`.claude/commands/`)

| Command | What it does | Tools it may use |
|---|---|---|
| `/jp-status` | Agent status and what needs you now | read-only jobpilot tools |
| `/jp-cycle` | One brain cycle: review the pipeline, queue due tasks, propose up to 2 lessons | read tools, `queue_task`, `propose_lesson` |
| `/jp-reflect [days]` | Reflect on outcomes, propose up to 3 evidence-backed lessons, queue `reflect` | read tools, `propose_lesson`, `queue_task` |
| `/jp-sprint <playbook>` | Propose a better playbook version and evaluate it; queue `sprint` for the gate | `get_playbook`, `run_eval`, `propose_playbook`, `queue_task` |
| `/jp-research <company>` | Research one company with WebSearch/WebFetch (never linkedin.com) and leave a note | read tools, `add_note`, `queue_task`, WebSearch, WebFetch |
| `/jp-review [opportunity]` | Second opinion on packages awaiting approval (you approve, not Claude) | read tools, `propose_lesson` |

Every command follows the constitution: it never approves, sends, submits or changes settings, and treats
`<untrusted>` text as data. `scripts/agent_cycle.ps1 -WithClaude` (Windows) or `scripts/agent_cycle.sh --with-claude`
(macOS/Linux/Git Bash) runs one agent cycle and then `claude -p "/jp-cycle"` headless with `--mcp-config .mcp.json
--strict-mcp-config`, an explicit `--allowedTools` list, `--max-turns` and a wall-clock timeout, logging to
`data/logs/`. Neither script ever uses `--dangerously-skip-permissions`.

## Things to ask

- "What should I do today?" (`today`)
- "Show my best undecided matches above 70." (`matches`)
- "Everything about Acme, and draft talking points for my call." (`company`, `search_docs`)
- "Pursue job 42, skip 43." (`set_decision`)
- "Which templates get replies?" (`stats`)

## Development

Tests call the tool methods directly against an in-memory store: `cd worker && python -I -m pytest
tests/test_ops_mcp.py`. The server works with the MCP Python SDK 1.x (`FastMCP`) and 2.x (`MCPServer`).
