// Request-level tests for send-approved with a fake Supabase client and a fake Google API. No network.
// Run with `deno test supabase/functions/` or `node --test supabase/functions/send-approved/handler_test.ts`.
import { test } from "node:test";
import { strict as assert } from "node:assert";
import type { SupabaseClient } from "npm:@supabase/supabase-js@2.120.1";
import { createHandler } from "./handler.ts";
import type { Deps } from "./handler.ts";

type Row = Record<string, unknown>;
const OWNER = "11111111-1111-4111-8111-111111111111";
const STRANGER = "22222222-2222-4222-8222-222222222222";
const MORNING = new Date("2026-12-16T05:00:00Z"); // 10:30 IST
const NIGHT = new Date("2026-12-16T16:30:00Z"); // 22:00 IST

// ------------------------------------------------------------------------------------- fake supabase-js
interface Logged {
  table: string;
  op: string;
  ownerScoped: boolean;
}

class FakeDb {
  tables: Record<string, Row[]> = { settings: [], outreach: [], messages: [], events: [], artifacts: [], contacts: [] };
  seq = 100;
  log: Logged[] = [];
  tokens: Record<string, string> = { "owner-jwt": OWNER, "stranger-jwt": STRANGER };
  auth = {
    getUser: (jwt?: string) =>
      Promise.resolve(
        jwt && this.tokens[jwt]
          ? { data: { user: { id: this.tokens[jwt] } }, error: null }
          : { data: { user: null }, error: { message: "invalid JWT" } },
      ),
  };
  from(table: string): FakeQuery {
    if (!(table in this.tables)) throw new Error(`unexpected table ${table}`);
    return new FakeQuery(this, table);
  }
  add(table: string, row: Row): Row {
    const full = { id: this.seq++, owner_id: OWNER, ...row };
    this.tables[table].push(full);
    return full;
  }
  get(table: string, id: unknown): Row {
    const found = this.tables[table].find((r) => r.id === id);
    if (!found) throw new Error(`${table} ${String(id)} missing`);
    return found;
  }
}

class FakeQuery implements PromiseLike<{ data: unknown; error: null; count: number | null }> {
  db: FakeDb;
  table: string;
  op = "select";
  filters: { col: string; test: (r: Row) => boolean; ownerEq?: string }[] = [];
  values: unknown = null;
  returning = false;
  head = false;
  counting = false;
  single = false;
  orderBy: { col: string; asc: boolean } | null = null;
  limitN: number | null = null;
  onConflict: string | null = null;

  constructor(db: FakeDb, table: string) {
    this.db = db;
    this.table = table;
  }
  select(_cols?: string, opts?: { count?: string; head?: boolean }): this {
    if (this.op === "select") {
      this.counting = opts?.count === "exact";
      this.head = !!opts?.head;
    } else {
      this.returning = true;
    }
    return this;
  }
  private push(col: string, t: (r: Row) => boolean, ownerEq?: string): this {
    this.filters.push({ col, test: t, ownerEq });
    return this;
  }
  eq(col: string, v: unknown): this {
    return this.push(col, (r) => r[col] === v, col === "owner_id" ? String(v) : undefined);
  }
  in(col: string, vs: unknown[]): this {
    return this.push(col, (r) => vs.includes(r[col]));
  }
  is(col: string, v: null): this {
    return this.push(col, (r) => (r[col] ?? null) === v);
  }
  not(col: string, op: string, v: null): this {
    if (op !== "is") throw new Error("fake only supports not(..., 'is', null)");
    return this.push(col, (r) => (r[col] ?? null) !== v);
  }
  gte(col: string, v: string): this {
    return this.push(col, (r) => typeof r[col] === "string" && Date.parse(r[col] as string) >= Date.parse(v));
  }
  ilike(col: string, pattern: string): this {
    let rx = "";
    for (let i = 0; i < pattern.length; i++) {
      const ch = pattern[i];
      if (ch === "\\" && i + 1 < pattern.length) rx += pattern[++i].replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      else if (ch === "%") rx += ".*";
      else if (ch === "_") rx += ".";
      else rx += ch.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }
    const re = new RegExp("^" + rx + "$", "i");
    return this.push(col, (r) => typeof r[col] === "string" && re.test(r[col] as string));
  }
  like(col: string, pattern: string): this {
    const re = new RegExp("^" + pattern.split("%").map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(".*") + "$");
    return this.push(col, (r) => typeof r[col] === "string" && re.test(r[col] as string));
  }
  order(col: string, opts?: { ascending?: boolean }): this {
    this.orderBy = { col, asc: opts?.ascending ?? true };
    return this;
  }
  limit(n: number): this {
    this.limitN = n;
    return this;
  }
  maybeSingle(): this {
    this.single = true;
    return this;
  }
  update(values: Row): this {
    this.op = "update";
    this.values = values;
    return this;
  }
  insert(rows: Row | Row[]): this {
    this.op = "insert";
    this.values = rows;
    return this;
  }
  upsert(rows: Row | Row[], opts?: { onConflict?: string }): this {
    this.op = "upsert";
    this.values = rows;
    this.onConflict = opts?.onConflict ?? null;
    return this;
  }
  then<A = { data: unknown; error: null; count: number | null }, B = never>(
    onFulfilled?: ((v: { data: unknown; error: null; count: number | null }) => A | PromiseLike<A>) | null,
    onRejected?: ((reason: unknown) => B | PromiseLike<B>) | null,
  ): PromiseLike<A | B> {
    return Promise.resolve().then(() => this.execute()).then(onFulfilled, onRejected);
  }
  private matching(): Row[] {
    return this.db.tables[this.table].filter((r) => this.filters.every((f) => f.test(r)));
  }
  private execute(): { data: unknown; error: null; count: number | null } {
    const owner = this.filters.find((f) => f.ownerEq !== undefined)?.ownerEq;
    if (this.op === "insert" || this.op === "upsert") {
      const rows = (Array.isArray(this.values) ? this.values : [this.values]) as Row[];
      this.db.log.push({ table: this.table, op: this.op, ownerScoped: rows.every((r) => r.owner_id === OWNER) });
      for (const r of rows) {
        const keys = this.onConflict ? this.onConflict.split(",") : [];
        const existing = keys.length
          ? this.db.tables[this.table].find((e) => keys.every((k) => e[k] === r[k]))
          : undefined;
        if (existing) Object.assign(existing, r);
        else this.db.tables[this.table].push({ id: this.db.seq++, created_at: new Date().toISOString(), ...r });
      }
      return { data: null, error: null, count: null };
    }
    this.db.log.push({ table: this.table, op: this.op, ownerScoped: owner === OWNER });
    let rows = this.matching();
    if (this.op === "update") {
      for (const r of rows) Object.assign(r, this.values as Row);
      return { data: this.returning ? rows.map((r) => ({ ...r })) : null, error: null, count: null };
    }
    if (this.orderBy) {
      const { col, asc } = this.orderBy;
      rows = [...rows].sort((a, b) => (String(a[col] ?? "") < String(b[col] ?? "") ? -1 : 1) * (asc ? 1 : -1));
    }
    if (this.limitN !== null) rows = rows.slice(0, this.limitN);
    if (this.head) return { data: null, error: null, count: rows.length };
    if (this.single) return { data: rows[0] ? { ...rows[0] } : null, error: null, count: null };
    return { data: rows.map((r) => ({ ...r })), error: null, count: this.counting ? rows.length : null };
  }
}

// ------------------------------------------------------------------------------------------ fake Google
interface GoogleOptions {
  tokenError?: Record<string, unknown>;
  sendStatus?: number[];
  sendReason?: string;
  messages?: Record<string, { threadId: string; messageId: string; subject: string }>;
}

function fakeGoogle(opts: GoogleOptions = {}) {
  const sent: { raw: string; threadId?: string; mime: string }[] = [];
  const gets: string[] = [];
  let sendCalls = 0;
  const fetchFn = (input: string, init?: RequestInit): Promise<Response> => {
    const url = new URL(input);
    if (url.href === "https://oauth2.googleapis.com/token") {
      const form = new URLSearchParams(String(init?.body ?? ""));
      assert.equal(form.get("grant_type"), "refresh_token");
      assert.equal(form.get("refresh_token"), "refresh-secret");
      return Promise.resolve(opts.tokenError
        ? Response.json(opts.tokenError, { status: 400 })
        : Response.json({ access_token: "ya29.test", expires_in: 3599, token_type: "Bearer" }));
    }
    assert.equal(new Headers(init?.headers).get("Authorization"), "Bearer ya29.test");
    if (url.pathname.endsWith("/messages/send")) {
      const status = opts.sendStatus?.[sendCalls] ?? 200;
      sendCalls++;
      if (status !== 200) {
        return Promise.resolve(Response.json(
          { error: { code: status, message: "nope", errors: [{ reason: opts.sendReason ?? "badRequest" }] } },
          { status },
        ));
      }
      const body = JSON.parse(String(init?.body)) as { raw: string; threadId?: string };
      sent.push({ ...body, mime: atob(body.raw.replace(/-/g, "+").replace(/_/g, "/")) });
      return Promise.resolve(Response.json({ id: `g-sent-${sent.length}`, threadId: body.threadId ?? `t-new-${sent.length}` }));
    }
    const m = /\/messages\/([^/]+)$/.exec(url.pathname);
    if (m && (init?.method ?? "GET") === "GET") {
      gets.push(decodeURIComponent(m[1]));
      assert.equal(url.searchParams.get("format"), "metadata");
      const info = opts.messages?.[decodeURIComponent(m[1])];
      if (!info) return Promise.resolve(Response.json({ error: { code: 404, message: "Not Found" } }, { status: 404 }));
      return Promise.resolve(Response.json({
        id: m[1],
        threadId: info.threadId,
        payload: { headers: [{ name: "Message-Id", value: info.messageId }, { name: "Subject", value: info.subject }] },
      }));
    }
    throw new Error(`unexpected request ${init?.method ?? "GET"} ${url.href}`);
  };
  return { fetchFn, sent, gets };
}

// ------------------------------------------------------------------------------------------------ helpers
const ENV: Record<string, string> = {
  SUPABASE_URL: "https://ref.supabase.co",
  SUPABASE_SERVICE_ROLE_KEY: "service-role-secret",
  OWNER_USER_ID: OWNER,
  GMAIL_CLIENT_ID: "cid",
  GMAIL_CLIENT_SECRET: "client-secret",
  GMAIL_REFRESH_TOKEN: "refresh-secret",
  SENDER_EMAIL: "me@example.com",
  ALLOWED_ORIGINS: "http://localhost:5173",
};

const LIVE_ON = { send_enabled: true, send_to_self: false };

function setup(
  opts: { env?: Record<string, string | undefined>; google?: GoogleOptions; now?: Date; settings?: Row | null } = {},
) {
  const db = new FakeDb();
  // The live switches default to the safest values (nothing is sent); most tests exercise real sending.
  if (opts.settings !== null) db.add("settings", { caps: LIVE_ON, ...(opts.settings ?? {}) });
  const google = fakeGoogle(opts.google);
  const deps: Deps = {
    env: { ...ENV, ...(opts.env ?? {}) },
    createClient: (url: string, key: string) => {
      assert.equal(url, "https://ref.supabase.co");
      assert.equal(key, "service-role-secret");
      return db as unknown as SupabaseClient;
    },
    fetch: google.fetchFn,
    now: () => opts.now ?? MORNING,
    sleep: () => Promise.resolve(),
    runId: () => "run1",
  };
  return { db, google, handler: createHandler(deps) };
}

function post(body?: unknown, headers: Record<string, string> = {}): Request {
  return new Request("https://ref.supabase.co/functions/v1/send-approved", {
    method: "POST",
    headers: { Origin: "http://localhost:5173", Authorization: "Bearer owner-jwt", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** A contact the recipient rule accepts (email_status 'verified') unless `status` says otherwise. */
function contact(db: FakeDb, email: string, over: Row = {}): Row {
  const found = db.tables.contacts.find((c) => c.email === email && c.owner_id === (over.owner_id ?? OWNER));
  return found ?? db.add("contacts", { company_id: 7, email, email_status: "verified", source: "team_page", ...over });
}

function outreach(db: FakeDb, over: Row = {}): Row {
  const { verified = true, ...fields } = over;
  const row = db.add("outreach", {
    company_id: 7, job_id: null, contact_id: null, artifact_id: null, channel: "email", kind: "initial",
    to_email: "ana@acme.example", subject: "Idea for Acme", body: "Hi Ana,\nsmall eval harness inside.",
    status: "approved", scheduled_for: null, sent_at: null, gmail_message_id: null, gmail_thread_id: null,
    error: null, template_id: "artifact_first", hook: "product_specific", ...fields,
  });
  if (verified && typeof row.to_email === "string" && row.to_email) contact(db, row.to_email.trim().toLowerCase());
  return row;
}

// ------------------------------------------------------------------------------------------------ tests
test("CORS preflight: allowed origin, denied origin, file:// only when enabled", async () => {
  const { handler } = setup();
  const ok = await handler(new Request("https://x/f", { method: "OPTIONS", headers: { Origin: "http://localhost:5173" } }));
  assert.equal(ok.status, 204);
  assert.equal(ok.headers.get("Access-Control-Allow-Origin"), "http://localhost:5173");
  assert.match(ok.headers.get("Access-Control-Allow-Headers") ?? "", /authorization/);
  const evil = await handler(new Request("https://x/f", { method: "OPTIONS", headers: { Origin: "https://evil.example" } }));
  assert.equal(evil.status, 403);
  assert.equal(evil.headers.get("Access-Control-Allow-Origin"), null);
  const file = await handler(new Request("https://x/f", { method: "OPTIONS", headers: { Origin: "null" } }));
  assert.equal(file.status, 403);
  const fileOk = await setup({ env: { ALLOW_FILE_ORIGIN: "true" } }).handler(
    new Request("https://x/f", { method: "OPTIONS", headers: { Origin: "null" } }),
  );
  assert.equal(fileOk.status, 204);
  assert.equal(fileOk.headers.get("Access-Control-Allow-Origin"), "null");
});

test("a disallowed origin is refused before any database access", async () => {
  const { handler, db } = setup();
  const res = await handler(post(undefined, { Origin: "https://evil.example" }));
  assert.equal(res.status, 403);
  assert.deepEqual(db.log, []);
});

test("auth: missing token, bad token, another user, missing config", async () => {
  const { handler, db } = setup();
  outreach(db);
  assert.equal((await handler(post(undefined, { Authorization: "" }))).status, 401);
  assert.equal((await handler(post(undefined, { Authorization: "Bearer forged" }))).status, 401);
  const stranger = await handler(post(undefined, { Authorization: "Bearer stranger-jwt" }));
  assert.equal(stranger.status, 403);
  assert.deepEqual(db.log, []);
  const noOwner = await setup({ env: { OWNER_USER_ID: undefined } }).handler(post());
  assert.equal(noOwner.status, 500);
  assert.match(((await noOwner.json()) as { error: string }).error, /not configured/);
  assert.equal((await handler(new Request("https://x/f", { method: "GET", headers: { Origin: "http://localhost:5173" } }))).status, 405);
});

test("sends approved email rows of the owner only and records everything", async () => {
  const { handler, db, google } = setup();
  const artifact = db.add("artifacts", { company_id: 7, title: "Eval harness", status: "built" });
  const a = outreach(db);
  const b = outreach(db, { to_email: "bo@acme.example", artifact_id: artifact.id });
  const draft = outreach(db, { status: "draft" });
  const manual = outreach(db, { channel: "linkedin_manual" });
  const foreign = outreach(db, { owner_id: STRANGER });

  const res = await handler(post());
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), "http://localhost:5173");
  const body = await res.json() as { sent: { id: number }[]; skipped: unknown[]; failed: unknown[]; cap: number; sent_today: number };
  assert.deepEqual(body.sent.map((s) => s.id), [a.id, b.id]);
  assert.deepEqual(body.skipped, []);
  assert.deepEqual(body.failed, []);
  assert.equal(body.cap, 12);
  assert.equal(body.sent_today, 2);

  const rowA = db.get("outreach", a.id);
  assert.equal(rowA.status, "sent");
  assert.equal(rowA.sent_at, "2026-12-16T05:00:00+00:00");
  assert.equal(rowA.gmail_message_id, "g-sent-1");
  assert.equal(rowA.error, null);
  assert.equal(db.get("outreach", draft.id).status, "draft");
  assert.equal(db.get("outreach", manual.id).status, "approved");
  assert.equal(db.get("outreach", foreign.id).status, "approved");
  assert.equal(db.get("artifacts", artifact.id).status, "shared");
  const out = db.tables.messages.filter((m) => m.direction === "out");
  assert.equal(out.length, 2);
  assert.ok(out.every((m) => m.owner_id === OWNER && m.handled === true && m.from_addr === "me@example.com"));
  const events = db.tables.events.filter((e) => e.type === "sent");
  assert.deepEqual(events.map((e) => (e.payload as Row).outreach_id), [a.id, b.id]);
  assert.ok(events.every((e) => e.owner_id === OWNER && (e.payload as Row).via === "edge"));
  assert.ok(db.log.length > 0 && db.log.every((l) => l.ownerScoped), JSON.stringify(db.log.filter((l) => !l.ownerScoped)));

  assert.equal(google.sent.length, 2);
  const mime = google.sent[0].mime;
  assert.match(mime, /^To: ana@acme\.example\r\nFrom: me@example\.com\r\nSubject: Idea for Acme\r\n/);
  assert.doesNotMatch(mime, /In-Reply-To/);
  assert.equal(google.sent[0].threadId, undefined);
});

test("outreach_ids limits the run; bad bodies are 400", async () => {
  const { handler, db, google } = setup();
  const a = outreach(db);
  outreach(db, { to_email: "bo@acme.example" });
  const draft = outreach(db, { status: "draft" });
  const res = await handler(post({ outreach_ids: [a.id, draft.id, 999] }));
  const body = await res.json() as { sent: { id: number }[]; skipped: { id: number; reason: string }[] };
  assert.deepEqual(body.sent.map((s) => s.id), [a.id]);
  assert.deepEqual(body.skipped.map((s) => s.id).sort(), [draft.id, 999].sort());
  assert.equal(google.sent.length, 1);
  assert.equal((await handler(post({ outreach_ids: "1" }))).status, 400);
  assert.equal((await handler(post(undefined, { "Content-Type": "application/json" }))).status, 200);
});

test("daily cap: stricter of SEND_PER_DAY and settings, counting earlier sends today", async () => {
  const { handler, db, google } = setup({
    env: { SEND_PER_DAY: "5" },
    settings: { daily_send_cap: 2, quiet_hours: { start: "21:00", end: "08:00", tz: "Asia/Kolkata" } },
  });
  outreach(db, { status: "sent", sent_at: "2026-12-15T19:00:00+00:00", gmail_thread_id: "t0", gmail_message_id: "g0" });
  const rows = [outreach(db, { to_email: "p1@acme.example" }), outreach(db, { to_email: "p2@acme.example" })];
  const body = await (await handler(post())).json() as { sent: { id: number }[]; skipped: { id: number; reason: string }[]; cap: number };
  assert.equal(body.cap, 2);
  assert.deepEqual(body.sent.map((s) => s.id), [rows[0].id]);
  assert.match(body.skipped[0].reason, /daily cap reached \(2\/2/);
  assert.equal(google.sent.length, 1);
});

test("quiet hours: nothing is sent and Gmail is not called", async () => {
  const { handler, db, google } = setup({ now: NIGHT });
  const a = outreach(db);
  const body = await (await handler(post())).json() as { quiet_hours: boolean; skipped: { id: number; reason: string }[] };
  assert.equal(body.quiet_hours, true);
  assert.deepEqual(body.skipped, [{ id: a.id, reason: "quiet hours (21:00-08:00 Asia/Kolkata)" }]);
  assert.equal(google.sent.length, 0);
  assert.equal(db.get("outreach", a.id).status, "approved");
});

test("follow-ups thread onto the latest message of the conversation", async () => {
  const { handler, db, google } = setup({
    google: { messages: { "g-in-1": { threadId: "t-1", messageId: "<reply-1@mail.gmail.com>", subject: "Re: Idea for Acme" } } },
  });
  outreach(db, { status: "sent", sent_at: "2026-12-10T05:00:00+00:00", gmail_thread_id: "t-1", gmail_message_id: "g-out-1" });
  db.add("messages", { gmail_thread_id: "t-1", gmail_message_id: "g-out-1", received_at: "2026-12-10T05:00:00+00:00", direction: "out" });
  db.add("messages", { gmail_thread_id: "t-1", gmail_message_id: "g-in-1", received_at: "2026-12-12T09:00:00+00:00", direction: "in" });
  const follow = outreach(db, { kind: "followup1", subject: null, body: "Thanks Ana! Thursday works." });
  const body = await (await handler(post())).json() as { sent: { id: number; gmail_thread_id: string }[] };
  assert.deepEqual(body.sent.map((s) => s.id), [follow.id]);
  assert.deepEqual(google.gets, ["g-in-1"]);
  assert.equal(google.sent[0].threadId, "t-1");
  assert.match(google.sent[0].mime, /\r\nSubject: Re: Idea for Acme\r\n/);
  assert.match(google.sent[0].mime, /\r\nIn-Reply-To: <reply-1@mail\.gmail\.com>\r\nReferences: <reply-1@mail\.gmail\.com>\r\n/);
  assert.equal(db.get("outreach", follow.id).subject, "Re: Idea for Acme");
});

test("a follow-up with nothing to thread onto fails explicitly", async () => {
  const { handler, db, google } = setup();
  const follow = outreach(db, { kind: "followup2", subject: null });
  const body = await (await handler(post())).json() as { failed: { id: number; error: string }[] };
  assert.equal(body.failed[0].id, follow.id);
  assert.match(body.failed[0].error, /^threading: no earlier sent email/);
  assert.equal(db.get("outreach", follow.id).status, "failed");
  assert.equal(google.sent.length, 0);
  assert.ok(db.tables.events.some((e) => e.type === "error"));
});

test("Gmail errors fail the row; unknown outcomes are never retried", async () => {
  const { handler, db, google } = setup({ google: { sendStatus: [400, 503, 200] } });
  const rows = [outreach(db), outreach(db, { to_email: "bo@acme.example" }), outreach(db, { to_email: "cy@acme.example" })];
  const body = await (await handler(post())).json() as { sent: { id: number }[]; failed: { id: number; error: string }[] };
  assert.deepEqual(body.failed.map((f) => f.id), [rows[0].id, rows[1].id]);
  assert.match(body.failed[0].error, /400/);
  assert.match(body.failed[1].error, /may or may not have been sent/);
  assert.deepEqual(body.sent.map((s) => s.id), [rows[2].id]);
  assert.equal(google.sent.length, 1);
});

test("a revoked refresh token stops the run with 502 and leaves rows approved", async () => {
  const { handler, db } = setup({ google: { tokenError: { error: "invalid_grant", error_description: "Token has been expired or revoked." } } });
  const a = outreach(db);
  const b = outreach(db, { to_email: "bo@acme.example" });
  const res = await handler(post());
  assert.equal(res.status, 502);
  const body = await res.json() as { error: string; skipped: { id: number; reason: string }[] };
  assert.match(body.error, /invalid_grant/);
  assert.match(body.error, /gmail_oauth\.py/);
  assert.ok(!JSON.stringify(body).includes("refresh-secret"));
  assert.deepEqual(body.skipped.map((s) => s.id), [a.id, b.id]);
  assert.equal(db.get("outreach", a.id).status, "approved");
  assert.equal(db.get("outreach", a.id).error, null);
});

test("missing Gmail secrets are reported to the owner only when something is due", async () => {
  const empty = setup({ env: { GMAIL_REFRESH_TOKEN: undefined } });
  assert.equal((await empty.handler(post())).status, 200);
  const due = setup({ env: { GMAIL_REFRESH_TOKEN: undefined } });
  const a = outreach(due.db);
  const res = await due.handler(post());
  assert.equal(res.status, 500);
  assert.match(((await res.json()) as { error: string }).error, /GMAIL_REFRESH_TOKEN/);
  assert.equal(due.db.get("outreach", a.id).status, "approved");
});

test("concurrent runs: fresh claims are skipped, stale claims fail", async () => {
  const { handler, db, google } = setup();
  const fresh = outreach(db, { error: "sending:other at 2026-12-16T04:58:00+00:00" });
  const stale = outreach(db, { to_email: "bo@acme.example", error: "sending:old at 2026-12-16T01:00:00+00:00" });
  const body = await (await handler(post())).json() as { skipped: { id: number; reason: string }[]; failed: { id: number; error: string }[] };
  assert.deepEqual(body.skipped, [{ id: fresh.id, reason: "another run is sending this row right now" }]);
  assert.equal(body.failed[0].id, stale.id);
  assert.match(body.failed[0].error, /^interrupted/);
  assert.equal(google.sent.length, 0);
});

// ------------------------------------------------------------------------------- v2: live switches + recipients
function decodeSubject(mime: string): string {
  const line = /\r\nSubject: (.*?)\r\n(?! )/s.exec(mime)?.[1] ?? "";
  return line.replace(/\r\n /g, " ").replace(/=\?UTF-8\?B\?([^?]*)\?=\s*/g, (_m, b64: string) =>
    new TextDecoder().decode(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))));
}

test("send_enabled is off by default: nothing is sent, Gmail is never called, rows stay approved", async () => {
  for (const settings of [null, { caps: {} }, { caps: { send_enabled: "true" } }, { caps: { send_enabled: false } }]) {
    const { handler, db, google } = setup({ settings: settings === null ? null : settings });
    if (settings !== null) db.tables.settings[0].caps = settings.caps;
    const a = outreach(db);
    const body = await (await handler(post())).json() as {
      sent: unknown[]; skipped: { id: number; reason: string }[]; refused: string; live: { send_enabled: boolean };
    };
    assert.deepEqual(body.sent, []);
    assert.equal(body.live.send_enabled, false);
    assert.match(body.refused, /send_enabled=false/);
    assert.deepEqual(body.skipped.map((s) => s.id), [a.id]);
    assert.equal(db.get("outreach", a.id).status, "approved");
    assert.equal(google.sent.length, 0);
    assert.deepEqual(google.gets, []);
  }
});

test("send_to_self delivers to SENDER_EMAIL with a [TEST → …] subject and records the redirect", async () => {
  const { handler, db, google } = setup({ settings: { caps: { send_enabled: true, send_to_self: true } } });
  const artifact = db.add("artifacts", { company_id: 7, title: "Eval harness", status: "built" });
  const a = outreach(db, { artifact_id: artifact.id });
  const body = await (await handler(post())).json() as {
    sent: { id: number; test?: boolean; delivered_to?: string }[]; live: { send_to_self: boolean };
  };
  assert.equal(body.live.send_to_self, true);
  assert.deepEqual(body.sent.map((s) => [s.id, s.test, s.delivered_to]), [[a.id, true, "me@example.com"]]);
  assert.equal(google.sent.length, 1);
  assert.match(google.sent[0].mime, /^To: me@example\.com\r\n/);
  assert.equal(decodeSubject(google.sent[0].mime), "[TEST → ana@acme.example] Idea for Acme");
  const row = db.get("outreach", a.id);
  assert.equal(row.status, "sent");
  assert.equal(row.error, "test: sent to self");
  assert.equal(row.to_email, "ana@acme.example");
  const out = db.tables.messages.find((m) => m.direction === "out") as Row;
  assert.equal(out.to_addr, "me@example.com");
  const sent = db.tables.events.find((e) => e.type === "sent") as Row;
  assert.deepEqual((sent.payload as Row).redirect,
    { original_to: "ana@acme.example", delivered_to: "me@example.com", reason: "send_to_self" });
  assert.equal(db.get("artifacts", artifact.id).status, "built"); // a test send shares nothing
});

test("send_to_self without a valid SENDER_EMAIL refuses instead of mailing the real recipient", async () => {
  const { handler, db, google } = setup({
    env: { SENDER_EMAIL: undefined }, settings: { caps: { send_enabled: true, send_to_self: true } },
  });
  const a = outreach(db);
  const body = await (await handler(post())).json() as { refused: string; skipped: { id: number }[] };
  assert.match(body.refused, /SENDER_EMAIL/);
  assert.deepEqual(body.skipped.map((s) => s.id), [a.id]);
  assert.equal(google.sent.length, 0);
  assert.equal(db.get("outreach", a.id).status, "approved");
});

test("the recipient rule: verified, proven source, inbound sender and the owner pass; the rest fail", async () => {
  const { handler, db, google } = setup();
  const verified = outreach(db, { to_email: "ana@acme.example" });
  const risky = outreach(db, { to_email: "guess@acme.example", verified: false });
  contact(db, "guess@acme.example", { email_status: "risky", source: "pattern" });
  const unknown = outreach(db, { to_email: "who@acme.example", verified: false });
  contact(db, "who@acme.example", { email_status: "unknown", source: "search" });
  const legacy = outreach(db, { to_email: "old@acme.example", verified: false });
  contact(db, "old@acme.example", { email_status: "unknown", source: "connections_csv" });
  const nobody = outreach(db, { to_email: "stranger@else.example", verified: false });
  const wrote = outreach(db, { to_email: "recruiter@else.example", verified: false, kind: "initial" });
  db.add("messages", { direction: "in", from_addr: "Rhea Recruiter <recruiter@else.example>", gmail_message_id: "g-in-9" });
  const self = outreach(db, { to_email: "me@example.com", verified: false });
  const mismatch = outreach(db, { to_email: "ana2@acme.example", verified: false, contact_id: 999 });
  db.add("contacts", { id: 999, company_id: 7, email: "someone-else@acme.example", email_status: "verified" });
  const body = await (await handler(post())).json() as { sent: { id: number }[]; failed: { id: number; error: string }[] };
  assert.deepEqual(body.sent.map((s) => s.id).sort(), [verified.id, legacy.id, wrote.id, self.id].sort());
  const failed = Object.fromEntries(body.failed.map((f) => [f.id, f.error]));
  assert.match(failed[risky.id], /recipient not allowed \(email is risky/);
  assert.match(failed[unknown.id], /email not verified/);
  assert.match(failed[nobody.id], /no contact row/);
  assert.match(failed[mismatch.id], /differs from the contact's email/);
  assert.equal(db.get("outreach", risky.id).status, "failed");
  assert.equal(google.sent.length, 4);
  assert.ok(db.log.every((l) => l.ownerScoped), JSON.stringify(db.log.filter((l) => !l.ownerScoped)));
});

test("a real follow-up onto a conversation that was only a test send fails instead of confusing the recipient", async () => {
  const { handler, db, google } = setup();
  outreach(db, { status: "sent", sent_at: "2026-12-10T05:00:00+00:00", gmail_thread_id: "t-test",
    gmail_message_id: "g-test-1", error: "test: sent to self" });
  const follow = outreach(db, { kind: "followup1", subject: null, body: "Following up." });
  const body = await (await handler(post())).json() as { failed: { id: number; error: string }[] };
  assert.equal(body.failed[0].id, follow.id);
  assert.match(body.failed[0].error, /test sent to yourself/);
  assert.equal(google.sent.length, 0);
});

test("a read-only Gmail token stops the run with a clear way to add the send scope", async () => {
  const { handler, db } = setup({ google: { sendStatus: [403], sendReason: "insufficientPermissions" } });
  const a = outreach(db);
  const res = await handler(post());
  assert.equal(res.status, 502);
  const body = await res.json() as { error: string; sent: unknown[] };
  assert.match(body.error, /read-only/);
  assert.match(body.error, /without --readonly/);
  assert.deepEqual(body.sent, []);
  assert.equal(db.get("outreach", a.id).status, "approved");
});
