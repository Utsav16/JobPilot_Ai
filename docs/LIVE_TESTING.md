# Live testing: four stages, each one your decision

The automated tests stay offline. Live testing uses **your** accounts and keys and loosens the safety switches one
stage at a time. Stop at any point with **Stop agent** in the dashboard, `jobpilot agent stop`, the Telegram
**Stop** button, or by creating the file `data/STOP`.

| Stage | What is real | What cannot happen | Switches (`live:` in `config/settings.yaml`, or Settings in the dashboard) |
|---|---|---|---|
| 1. Read-only | job boards, verification, research, people search, your inbox (read) | any email, any form submit | `send_enabled: false`, `submit_enabled: false` |
| 2. Send to yourself | + one approved email | email to anyone but you | `send_enabled: true`, `send_to_self: true` |
| 3. Dry run | + full packages for 3–5 real companies, forms filled in a real browser | submit, email to anyone but you | as stage 2, `submit_enabled: false` |
| 4. Real | + real emails and applications you approved | anything you did not approve | `send_to_self: false`, `submit_enabled: true`, autonomy `approve_each` |

The database row (`settings.caps`) wins over the YAML file at runtime, so what the dashboard shows is what the agent
uses. Only you change these switches; the agent can only turn itself off.

Commands below run from `worker/`. On Windows the venv python is `../.venv/Scripts/python`; on macOS/Linux it is
`../.venv/bin/python`. Inside this Claude Code session, prefix a command with `!` to run it yourself, for example
`! cd worker && ../.venv/Scripts/python -I -m jobpilot doctor`.

## Before stage 1: your keys (10–20 minutes)

1. **Settings file.** `cp config/settings.example.yaml config/settings.yaml`, then check `preferences` and `caps`.
   Keep `live:` exactly as in the example (stage 1 values).
2. **Your profile.** `profile/facts.yaml` holds the only claims the agent may make about you. Copy
   `profile.example/answers.yaml` to `profile/answers.yaml` and fill in your contact details, work authorization,
   notice period and (optionally) salary expectations. Anything you leave empty makes the apply bot stop and ask.
3. **Your LLM key** (never an employer's account). Put one or both in `.env`:
   - `ANTHROPIC_API_KEY` from console.anthropic.com (recommended for writing and anything with your data);
   - `GEMINI_API_KEY` from aistudio.google.com (free tier: public data only, because Google may use free-tier
     prompts to improve its products; `llm.routes` in the settings file sends only public-data tasks there).
   Set `caps.max_llm_cost_usd_per_day` to what you are happy to spend.
4. **Gmail, read-only.** In the Google Cloud console, signed in with your **personal** Google account:
   1. Create a project (for example "jobpilot-personal").
   2. APIs & Services → Library → **Gmail API** → Enable.
   3. Google Auth Platform → Branding/Audience: External, **Testing**, add your own address as a test user.
   4. Data access: add `.../auth/gmail.readonly` (add `.../auth/gmail.send` later, at stage 2).
   5. Clients → Create client → **Desktop app** → **Download JSON** (a `client_secret_….json` file).
   6. Run the consent flow yourself (it opens your browser and listens on 127.0.0.1 for Google's answer):
      `! .venv/Scripts/python -I scripts/gmail_oauth.py --readonly --client-file "C:\Users\<you>\Downloads\client_secret_….json"`
   7. Approve in the browser. The script saves `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` and
      `SENDER_EMAIL` into `.env` and prints only "Saved …", so no secret ever appears in the chat. (`--print` shows the
      token instead: use it only in your own terminal.) You can delete the downloaded JSON afterwards.
   In Testing mode Google expires the refresh token after 7 days; run step 6 again when you see `invalid_grant`.
5. **Optional services** (each has a free tier; the agent works without them, just with less reach):
   - Web search for research and people: `BRAVE_API_KEY` (search.brave.com/api) or `TAVILY_API_KEY`
     (tavily.com), then `search.provider: brave` or `tavily`.
   - Email finding and verification: `HUNTER_API_KEY` (hunter.io), then `people.email_finder: hunter`. Without it,
     guessed addresses stay "risky" and are never emailed.
   - Phone approvals: create a bot with @BotFather, put `TELEGRAM_BOT_TOKEN` in `.env`, send your bot any message,
     run `jobpilot telegram test` to see your chat id, put it in `TELEGRAM_CHAT_ID`, set `notify.telegram: true`.
6. **Check:** `jobpilot doctor` reports what is configured (it shows presence only, never values) and
   `jobpilot live` shows the switches. Both must say stage 1 before you continue.

Local mode (SQLite in `data/`) is enough for stages 1–3. For the live dashboard, set up Supabase first
(`docs/SETUP.md` §3, §8); you run the migration yourself.

## Stage 1: read-only

```bash
../.venv/Scripts/python -I -m jobpilot sync-inbox          # reads job-related mail only and classifies it
../.venv/Scripts/python -I -m jobpilot collect --limit 20  # real job boards (robots.txt, 1 request/second/host)
../.venv/Scripts/python -I -m jobpilot screen
../.venv/Scripts/python -I -m jobpilot agent run --once    # one full cycle: verify, research, people, prepare
../.venv/Scripts/python -I -m jobpilot agent status
```
Check: the inbox classes look right (interviews, rejections, job alerts, recruiters); verdicts on real jobs make
sense and every signal has an evidence link; research briefs cite real pages; people have evidence and honest
email statuses; nothing appears in Gmail → Sent.

## Stage 2: one email, to yourself

1. Add the send permission: in Data access add `.../auth/gmail.send`, then run
   `! .venv/Scripts/python -I scripts/gmail_oauth.py` (no `--readonly`; the client is already in `.env`). It replaces
   `GMAIL_REFRESH_TOKEN` in `.env` for you.
2. Set `send_enabled: true` and keep `send_to_self: true` (dashboard Settings, or the YAML file).
3. Approve **one** package in the dashboard (or `jobpilot approve --opportunity ID`).
4. `../.venv/Scripts/python -I -m jobpilot send`
Check: the email arrives in **your** inbox with the subject `[TEST → their@address] …`; the dashboard marks it
"sent to self"; nothing went to the real recipient (Gmail → Sent shows your own address).

## Stage 3: dry run on real companies

1. `python -I -m pip install -e "./worker[apply]"` (Playwright, using your installed Edge or Chrome; nothing else
   is downloaded). Keep `submit_enabled: false`.
2. Let the agent prepare 3–5 real packages: `../.venv/Scripts/python -I -m jobpilot agent run --cycles 3`.
3. Approve them. Applications are filled in a real browser, screenshotted to `data/screenshots/`, and stop before
   the final submit (status "needs you: dry run"). Emails still go only to you.
Check every artifact: the tailored resume (every change listed, no new claims), each form answer and its fact id,
each email and LinkedIn message, the people and their email status. Edit anything you would not send; the brain
learns from your edits.

## Stage 4: real

1. `send_to_self: false`, `submit_enabled: true`, autonomy **approve_each** for the first week.
2. Run the agent continuously (`jobpilot agent run`, or the scheduled task in `docs/SETUP.md`).
3. After a week of approvals you agree with, switch to **approve_package** (one tap per company). Consider `auto`
   only after you have watched it work; it still never acts on jobs below the trust bar, never emails unverified
   addresses, and every follow-up still needs you.

## If something looks wrong

- **Stop** first (dashboard, Telegram, `jobpilot agent stop`, or `data/STOP`). Nothing more is sent or submitted.
- Revoke Gmail access any time: myaccount.google.com → Security → Third-party connections → your app.
- An email that went out by mistake cannot be unsent; reply with a short apology and let the brain record the lesson.
- Tell Claude what happened (without pasting secrets); the fix goes into code, a playbook or a lesson, and the
  safety rules in `brain/constitution.md` stay as they are unless you change them yourself.
