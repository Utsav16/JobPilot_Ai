# send-approved (Supabase Edge Function)

The dashboard's **Send** button calls this function. It sends the owner's approved outreach emails through Gmail
with the same rules as `jobpilot send` (`worker/jobpilot/gmail.py`):

- only `outreach.status = 'approved'` and `channel = 'email'`, optionally only the ids in `{"outreach_ids": [...]}`;
- the live switches in `settings.caps` (CONTRACTS §12), safest by default: until the owner sets
  `"send_enabled": true` nothing is sent and every row stays `approved` (`refused` in the response says why);
  while `"send_to_self"` is not `false`, every email goes to `SENDER_EMAIL` with the subject
  `[TEST → original@recipient] …`, the row becomes `sent` with `error = 'test: sent to self'`, the `sent` event
  records the redirect and no artifact is marked shared (without a valid `SENDER_EMAIL` nothing is sent);
- the recipient rule (constitution §3.1, same as `worker/jobpilot/recipients.py`): the owner's own address, someone
  who emailed the owner (an inbound `messages.from_addr`), or the contact's own address with
  `email_status = 'verified'` (legacy `unknown` rows only from a proven source: `team_page`, `connections_csv`,
  `owner`, `manual`, `reply`). Anything else becomes `failed` with the reason;
- nothing during quiet hours (`settings.quiet_hours`, default 21:00-08:00 in `Asia/Kolkata`);
- at most `min(SEND_PER_DAY, settings.daily_send_cap)` emails per local day, counting earlier sends (and test sends)
  from the CLI too;
- rows with `scheduled_for` in the future wait;
- `followup1` / `followup2` / `reply` are threaded onto the last message of the conversation (`threadId`,
  `In-Reply-To` / `References`, and `Re: <subject>` when the row has no subject). With nothing to thread onto, the row
  fails instead of starting a confusing new thread. A real follow-up onto a conversation whose earlier email was
  only a test sent to yourself fails too;
- each row is claimed with a compare-and-set on `outreach.error` before sending, so two runs (a double click, or the
  CLI at the same time) can never send it twice. If a run dies mid-send, the next run marks the row `failed`
  ("interrupted, check Gmail Sent") instead of sending it again;
- on success: `outreach` becomes `sent` (with Gmail ids and `sent_at`), a `messages` row (direction `out`) and an
  `events` row of type `sent` are written, and the linked artifact becomes `shared`. On a Gmail error the row becomes
  `failed` with the error text, and an `error` event is written.

Security:

- CORS headers are sent only for the origins in `ALLOWED_ORIGINS`. The `null` origin (dashboard opened from
  `file://`) is allowed only if `ALLOW_FILE_ORIGIN=true`. Any other browser origin gets 403 before any database access.
- The caller's JWT is verified with `supabase.auth.getUser(jwt)`, which asks Supabase Auth, and the user must equal
  `OWNER_USER_ID`. If sign-ups are left open, a stranger could create an account and insert their own "approved" rows.
  This check stops them from sending email from your Gmail.
- The function uses the service-role key internally but filters **every** query on `owner_id = <that user>`.
- Tokens never appear in responses or logs (`sanitizeError` redacts anything token-shaped). Only counts are logged.

## Files

| File | What |
|---|---|
| `index.ts` | Entry point: `Deno.serve(createHandler(...))` |
| `handler.ts` | HTTP, auth, database and Gmail REST calls, all through injected dependencies |
| `logic.ts` | Pure rules (quiet hours, cap, threading, MIME, validation); no I/O |
| `../_shared/cors.ts` | Pure CORS helpers |
| `logic_test.ts`, `handler_test.ts` | Unit tests: a fake Supabase client and a fake Google API, no network |

## Secrets

Provided by Supabase automatically: `SUPABASE_URL`, plus `SUPABASE_SERVICE_ROLE_KEY` (legacy keys) or
`SUPABASE_SECRET_KEYS` (new keys; the `default` key is used).

| Name | Required | Value |
|---|---|---|
| `OWNER_USER_ID` | yes | Your Supabase auth user id (Authentication > Users), the same as `JOBPILOT_OWNER_ID` |
| `GMAIL_CLIENT_ID` | yes | Desktop-app OAuth client id (see `scripts/gmail_oauth.py`) |
| `GMAIL_CLIENT_SECRET` | yes | Its client secret |
| `GMAIL_REFRESH_TOKEN` | yes | Printed by `python -I scripts/gmail_oauth.py` |
| `SENDER_EMAIL` | recommended | The Gmail address (`From:` header) |
| `ALLOWED_ORIGINS` | yes, for the dashboard | Comma-separated, e.g. `http://localhost:5173,https://you.github.io` |
| `ALLOW_FILE_ORIGIN` | no | `true` only if you open the dashboard as a local file |
| `SEND_PER_DAY` | no | Default 12. The stricter of this and `settings.daily_send_cap` wins |
| `JOBPILOT_TIMEZONE` | no | Default `Asia/Kolkata` (used when `settings.quiet_hours.tz` is not set) |

## Deploy

From the repository root, with the [Supabase CLI](https://supabase.com/docs/guides/cli), on your personal laptop:

```bash
supabase login
supabase link --project-ref <your-project-ref>

supabase secrets set OWNER_USER_ID=<your-user-uuid> \
  GMAIL_CLIENT_ID=<client-id> GMAIL_CLIENT_SECRET=<client-secret> GMAIL_REFRESH_TOKEN=<refresh-token> \
  SENDER_EMAIL=<you@gmail.com> ALLOWED_ORIGINS=http://localhost:5173
supabase secrets set ALLOW_FILE_ORIGIN=true          # only for a dashboard opened from file://
# or put them in supabase/functions/.env (git-ignored) and run: supabase secrets set --env-file supabase/functions/.env

supabase functions deploy send-approved               # add --use-api if Docker is not running
supabase secrets list                                 # check the names are there
```

By default the platform also checks the JWT before the function runs (`verify_jwt = true`). If your project uses the
new JWT signing keys and valid dashboard calls get a 401 from the gateway, redeploy with
`supabase functions deploy send-approved --no-verify-jwt`. The function still verifies the user with `getUser` and
`OWNER_USER_ID` either way.

When Google expires the refresh token (every 7 days while the OAuth app is in "Testing"), the function answers 502
with `invalid_grant`. Run `python -I scripts/gmail_oauth.py` again and `supabase secrets set GMAIL_REFRESH_TOKEN=<new>`.

## Call it

From the dashboard (signed in, so supabase-js sends the user's access token):

```ts
const { data, error } = await supabase.functions.invoke("send-approved", { body: { outreach_ids: [12, 13] } });
// error is a FunctionsHttpError for non-2xx answers: await error.context.json() gives the body below
```

With curl (use your user access token, not the anon or service key):

```bash
curl -X POST "https://<ref>.supabase.co/functions/v1/send-approved" \
  -H "Authorization: Bearer <user-access-token>" -H "apikey: <anon-or-publishable-key>" \
  -H "Content-Type: application/json" -d '{"outreach_ids": [12]}'
```

Response (`200`):

```json
{"sent": [{"id": 12, "gmail_message_id": "18c...", "gmail_thread_id": "18c..."}],
 "skipped": [{"id": 13, "reason": "daily cap reached (12/12 sent today)"}],
 "failed": [{"id": 14, "error": "to_email is empty"}],
 "cap": 12, "sent_today": 12, "quiet_hours": false,
 "live": {"real": true, "send_enabled": true, "send_to_self": false}}
```

Other statuses: `400` bad body, `401` no or invalid session, `403` origin not allowed or not the owner, `405` not
POST, `500` missing secrets or a database error (with `error`), `502` Gmail authorisation failed (with `error`;
earlier results are still in `sent`/`skipped`/`failed`, and unsent rows stay `approved`). A token created with
`scripts/gmail_oauth.py --readonly` cannot send: the `502` says so and how to add the send scope.

## Tests

```bash
deno test supabase/functions/              # Deno 2 (runs node:test suites too)
deno check supabase/functions/send-approved/index.ts
node --test supabase/functions/send-approved/   # Node >= 23.6 runs .ts directly
```

The tests use no network and no secrets. CI (`.github/workflows/ci.yml`) runs `deno check` and `deno test`.
