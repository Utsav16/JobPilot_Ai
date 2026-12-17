# Set up JobPilot on your personal laptop

Everything in git is code, docs and fictional examples. **Your private files are not in git** (`profile/`, `.env`,
`config/settings.yaml`, `data/`): you create them on the new machine. Use your personal accounts and keys only.

## 1. Install the tools (once)

- Git, Python 3.12 (3.11+ works), Node.js 22, and a browser (Edge or Chrome for form filling; Firefox is fine for
  the dashboard).
- Optional: [Claude Code](https://claude.com/claude-code) with your own Claude account, the Supabase CLI.

## 2. Clone and install

```bash
git clone https://github.com/Utsav16/JobPilot_Ai.git
cd JobPilot_Ai
python -m venv .venv
# Windows: .venv\Scripts\python   macOS/Linux: .venv/bin/python
.venv/Scripts/python -I -m pip install -e "./worker[dev,mcp,anthropic,apply]" -e ./mcp
cd dashboard && npm ci && cd ..
```

Check that everything works offline (no keys needed):

```bash
cd worker
../.venv/Scripts/python -I -m pytest -q                    # the whole suite, offline
../.venv/Scripts/python -I -m jobpilot demo                # a simulated week of the agent on fictional companies
cd ../dashboard && npm run build:demo                      # open dashboard/dist/index.html in your browser
```

## 3. Create your private files

```bash
cp config/settings.example.yaml config/settings.yaml      # preferences, caps, providers, live switches
cp -r profile.example profile                              # then replace the fictional person with you
cp .env.example .env                                       # secrets: fill in with a text editor
```

- `profile/facts.yaml`: the only claims the agent may make about you. Each fact has an id, the text, metrics,
  tags and `public: true/false`. Mark anything confidential to an employer `public: false` or leave it out.
  Easiest: open Claude Code in the repo and ask *"Read my resume at <path> and write profile/facts.yaml in the format
  of profile.example/facts.yaml; ask me before marking anything about my employer public."*
- `profile/answers.yaml`: contact details, links, work authorization, notice period, optional salary, EEO default,
  and an optional `custom:` map of exact question → answer.
- `.env`: your own keys only (`ANTHROPIC_API_KEY` and/or `GEMINI_API_KEY`; later Supabase, Gmail via the script,
  optional Brave/Tavily, Hunter, Telegram). Never paste keys into a chat.

## 4. Go live one stage at a time

Follow [LIVE_TESTING.md](LIVE_TESTING.md):
1. Read-only: connect Gmail with
   `.venv/Scripts/python -I scripts/gmail_oauth.py --readonly --client-file <downloaded client_secret_….json>`
   (it saves the tokens into `.env` and prints nothing secret), then `jobpilot doctor`, `jobpilot live`,
   `jobpilot sync-inbox`, `jobpilot agent run --once`.
2. Send to yourself. 3. Dry run on real companies. 4. Real, with per-item approval first.

## 5. Run it 24/7 and use the live dashboard

[SETUP.md](SETUP.md): Supabase (§3, §8) for the live dashboard and phone access, running the agent continuously
(§11: Task Scheduler, a free cloud VM with systemd, or the GitHub Actions fallback), Telegram approvals (§12),
search and email finding (§13), applications with Playwright (§14).

## 6. Working with Claude Code

Open the repo folder in Claude Code. It reads `CLAUDE.md` (the rules: never send, approve, submit, push or loosen a
safety setting without you) and the docs. Useful: `/jp-status`, `/jp-review <opportunity>`, `/jp-cycle`. The MCP
server in `.mcp.json` gives it read access and lets it queue research, never send or approve.
