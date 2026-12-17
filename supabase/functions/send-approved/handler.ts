/**
 * send-approved: sends the owner's approved outreach emails through Gmail. The rules are the same as
 * `jobpilot send` (worker/jobpilot/gmail.py).
 *
 * Flow per request:
 *   1. CORS. Only ALLOWED_ORIGINS, plus `null` (file://) if ALLOW_FILE_ORIGIN=true. Other origins get 403.
 *   2. Auth. The caller's JWT is verified with supabase.auth.getUser(jwt) (a request to Supabase Auth), and the
 *      user must be OWNER_USER_ID.
 *   3. The service-role client is used, and every query filters on owner_id = that user.
 *   4. Optional body { "outreach_ids": [...] }. Then the live switches from settings.caps (CONTRACTS §12:
 *      send_enabled=false sends nothing; send_to_self=true delivers to SENDER_EMAIL as "[TEST → original] ..."),
 *      quiet hours, the recipient rule (verified address, proven source, someone who wrote to the owner, or the
 *      owner's own address), the daily cap, threading, a compare-and-set claim, a Gmail send (REST, refresh-token
 *      exchange), and updates to outreach / messages / events / artifacts.
 *   5. Response: { sent: [{id, gmail_message_id, gmail_thread_id}], skipped: [{id, reason}], failed: [{id, error}],
 *      cap, sent_today, quiet_hours, live } plus `refused` when the switches stopped the run and `error` when it
 *      stopped early (502 Gmail auth, 500 config/DB).
 *
 * All I/O goes through `Deps`, so tests run it with a fake Supabase client and a fake fetch.
 */
import type { SupabaseClient } from "npm:@supabase/supabase-js@2.120.1";
import { checkOrigin, corsConfigFromEnv, corsHeaders } from "../_shared/cors.ts";
import {
  bareAddress,
  buildMime,
  claimMarker,
  claimTime,
  decodeHeaderText,
  describeQuiet,
  emailOk,
  encodeRaw,
  InvalidMessage,
  isoSeconds,
  isQuiet,
  loadPolicy,
  localDayStartUtc,
  normalizeAddress,
  normalizeSubject,
  parseOutreachIds,
  parseTs,
  pickLatestMessage,
  pickPreviousOutreach,
  readSwitches,
  replySubject,
  rowProblem,
  sanitizeError,
  SHAREABLE_ARTIFACT_STATUSES,
  snippet,
  STALE_CLAIM_MS,
  TEST_SEND_MARK,
  testSubject,
  THREADED_KINDS,
} from "./logic.ts";
import type { ContactRow, MessageRef, OutreachRow, Policy, SettingsRow } from "./logic.ts";

const TOKEN_URL = "https://oauth2.googleapis.com/token";
const GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me";
const MAX_RETRIES = 2;
const MAX_BACKOFF_MS = 8000;
const MIN_SEND_INTERVAL_MS = 1000;
const MAX_BODY_BYTES = 10_000;
const RATE_REASONS = new Set(["rateLimitExceeded", "userRateLimitExceeded"]);
const SCOPE_REASONS = new Set(["insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"]);

export interface Deps {
  env: Record<string, string | undefined>;
  createClient: (
    url: string,
    key: string,
    options?: { auth?: { persistSession?: boolean; autoRefreshToken?: boolean; detectSessionInUrl?: boolean } },
  ) => SupabaseClient;
  fetch: (input: string, init?: RequestInit) => Promise<Response>;
  now?: () => Date;
  sleep?: (ms: number) => Promise<void>;
  runId?: () => string;
}

export interface SendResult {
  sent: { id: number; gmail_message_id: string; gmail_thread_id: string }[];
  skipped: { id: number; reason: string }[];
  failed: { id: number; error: string }[];
  cap: number;
  sent_today: number;
  quiet_hours: boolean;
  live: { real: boolean; send_enabled: boolean; send_to_self: boolean };
  refused?: string;
  error?: string;
}

// ------------------------------------------------------------------------------------------------ errors
export class ConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ConfigError";
  }
}

export class DbError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DbError";
  }
}

export class GmailError extends Error {
  status: number | null;
  reason: string | null;
  constructor(message: string, status: number | null = null, reason: string | null = null) {
    super(message);
    this.name = new.target.name;
    this.status = status;
    this.reason = reason;
  }
}
export class GmailAuthError extends GmailError {}
export class GmailRateLimited extends GmailError {}
export class GmailSendUnknown extends GmailError {}
export class ThreadingError extends GmailError {}

// ------------------------------------------------------------------------------------------------ config
interface CoreConfig {
  supabaseUrl: string;
  serviceKey: string;
  ownerUserId: string;
  configCap: number;
  defaultTz: string;
}

interface GmailConfig {
  clientId: string;
  clientSecret: string;
  refreshToken: string;
  sender: string | null;
}

/** The service-role key: SUPABASE_SECRET_KEYS (new keys, JSON {"default": ...}) or SUPABASE_SERVICE_ROLE_KEY. */
export function serviceKeyFromEnv(env: Record<string, string | undefined>): string {
  const keys = env.SUPABASE_SECRET_KEYS;
  if (keys) {
    try {
      const parsed = JSON.parse(keys) as Record<string, unknown>;
      const key = parsed.default ?? Object.values(parsed)[0];
      if (typeof key === "string" && key) return key;
    } catch {
      // fall through to the legacy variable
    }
  }
  return (env.SUPABASE_SERVICE_ROLE_KEY ?? env.SUPABASE_SECRET_KEY ?? "").trim();
}

export function readCoreConfig(env: Record<string, string | undefined>): CoreConfig {
  const missing: string[] = [];
  const supabaseUrl = (env.SUPABASE_URL ?? "").trim();
  if (!supabaseUrl) missing.push("SUPABASE_URL");
  const serviceKey = serviceKeyFromEnv(env);
  if (!serviceKey) missing.push("SUPABASE_SERVICE_ROLE_KEY");
  const ownerUserId = (env.OWNER_USER_ID ?? "").trim();
  if (!ownerUserId) missing.push("OWNER_USER_ID");
  if (missing.length) throw new ConfigError(`missing function secrets: ${missing.join(", ")}`);
  const capText = (env.SEND_PER_DAY ?? "").trim();
  const configCap = capText ? Number(capText) : 12;
  if (!Number.isInteger(configCap) || configCap < 0) throw new ConfigError("SEND_PER_DAY must be a whole number >= 0");
  return { supabaseUrl, serviceKey, ownerUserId, configCap, defaultTz: (env.JOBPILOT_TIMEZONE ?? "").trim() || "Asia/Kolkata" };
}

export function readGmailConfig(env: Record<string, string | undefined>): GmailConfig {
  const names = ["GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"];
  const missing = names.filter((n) => !(env[n] ?? "").trim());
  if (missing.length) {
    throw new ConfigError(`missing function secrets: ${missing.join(", ")} (supabase secrets set ...; see README)`);
  }
  return {
    clientId: env.GMAIL_CLIENT_ID!.trim(),
    clientSecret: env.GMAIL_CLIENT_SECRET!.trim(),
    refreshToken: env.GMAIL_REFRESH_TOKEN!.trim(),
    sender: (env.SENDER_EMAIL ?? "").trim() || null,
  };
}

// ------------------------------------------------------------------------------------------------ Gmail
interface GoogleErrorInfo {
  reason: string | null;
  message: string;
}

async function googleError(res: Response): Promise<GoogleErrorInfo> {
  try {
    const body = await res.json() as { error?: unknown };
    const err = body.error;
    if (typeof err === "string") return { reason: err, message: "" };
    const e = (err ?? {}) as { errors?: { reason?: string }[]; details?: { reason?: string }[]; status?: string; message?: string };
    const reason = e.errors?.find((x) => x.reason)?.reason ?? e.details?.find((x) => x.reason)?.reason ?? e.status ?? null;
    return { reason, message: String(e.message ?? "").slice(0, 300) };
  } catch {
    return { reason: null, message: `HTTP ${res.status}` };
  }
}

/** A minimal Gmail REST client: refresh-token exchange, send, and metadata reads with retries. */
export class GmailRest {
  cfg: GmailConfig;
  fetchFn: Deps["fetch"];
  sleep: (ms: number) => Promise<void>;
  now: () => Date;
  token: string | null = null;
  expiresAt = 0;

  constructor(cfg: GmailConfig, fetchFn: Deps["fetch"], sleep: (ms: number) => Promise<void>, now: () => Date) {
    this.cfg = cfg;
    this.fetchFn = fetchFn;
    this.sleep = sleep;
    this.now = now;
  }

  async accessToken(): Promise<string> {
    if (this.token && this.now().getTime() < this.expiresAt - 60_000) return this.token;
    const f = this.fetchFn;
    let res: Response;
    try {
      res = await f(TOKEN_URL, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({
          client_id: this.cfg.clientId,
          client_secret: this.cfg.clientSecret,
          refresh_token: this.cfg.refreshToken,
          grant_type: "refresh_token",
        }).toString(),
      });
    } catch (e) {
      throw new GmailError(`could not reach Google's token endpoint (${sanitizeError(e)})`);
    }
    const data = await res.json().catch(() => ({})) as Record<string, unknown>;
    if (!res.ok) {
      const err = String(data.error ?? res.status);
      const desc = String(data.error_description ?? "").slice(0, 200);
      const hint = err === "invalid_grant"
        ? " Re-run scripts/gmail_oauth.py and update the GMAIL_REFRESH_TOKEN secret. While the OAuth app is in" +
          " 'Testing', Google expires refresh tokens after 7 days."
        : "";
      throw new GmailAuthError(`Google refused the Gmail refresh token (${res.status} ${err}: ${desc}).${hint}`, res.status, err);
    }
    if (typeof data.access_token !== "string" || !data.access_token) {
      throw new GmailAuthError("Google's token response had no access_token", res.status);
    }
    this.token = data.access_token;
    this.expiresAt = this.now().getTime() + Number(data.expires_in ?? 3600) * 1000;
    return this.token;
  }

  async backoff(attempt: number, retryAfter: string | null): Promise<void> {
    let ms = Math.min(1000 * 2 ** attempt + Math.random() * 1000, MAX_BACKOFF_MS);
    const ra = retryAfter ? Number(retryAfter) * 1000 : NaN;
    if (Number.isFinite(ra)) ms = Math.max(ms, ra);
    await this.sleep(ms);
  }

  async call(method: "GET" | "POST", path: string, op: "send" | "get", body?: unknown): Promise<Record<string, unknown>> {
    const f = this.fetchFn;
    let attempt = 0;
    let refreshed = false;
    while (true) {
      const token = await this.accessToken();
      let res: Response;
      try {
        res = await f(GMAIL_API + path, {
          method,
          headers: body === undefined
            ? { Authorization: `Bearer ${token}` }
            : { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
          body: body === undefined ? undefined : JSON.stringify(body),
        });
      } catch (e) {
        if (op === "send") {
          throw new GmailSendUnknown(
            `no answer from Gmail during send (${sanitizeError(e)}); it may have been sent. Check Gmail > Sent before re-approving.`,
          );
        }
        if (attempt < MAX_RETRIES) {
          await this.backoff(attempt++, null);
          continue;
        }
        throw new GmailError(`Gmail ${op} failed: network error (${sanitizeError(e)})`);
      }
      if (res.status === 401 && !refreshed) {
        this.token = null;
        refreshed = true;
        continue;
      }
      if (res.ok) return await res.json() as Record<string, unknown>;
      const { reason, message } = await googleError(res);
      const retryAfter = res.headers.get("Retry-After");
      const tooLong = retryAfter !== null && Number(retryAfter) * 1000 > MAX_BACKOFF_MS;
      if (res.status === 429 || (res.status === 403 && RATE_REASONS.has(reason ?? ""))) {
        if (attempt < MAX_RETRIES && !tooLong) {
          await this.backoff(attempt++, retryAfter);
          continue;
        }
        throw new GmailRateLimited(`Gmail rate limit on ${op} (${res.status} ${reason ?? ""}): ${message}`, res.status, reason);
      }
      if (res.status === 403 && reason === "dailyLimitExceeded") {
        throw new GmailRateLimited(`Gmail daily API quota exhausted: ${message}`, res.status, reason);
      }
      if (res.status >= 500) {
        if (op === "send") {
          throw new GmailSendUnknown(
            `Gmail answered ${res.status} to a send; it may or may not have been sent. Check Gmail > Sent before re-approving.`,
            res.status,
            reason,
          );
        }
        if (attempt < MAX_RETRIES) {
          await this.backoff(attempt++, retryAfter);
          continue;
        }
      }
      if (res.status === 401) {
        throw new GmailAuthError("Gmail rejected a freshly refreshed access token (401)", res.status, reason);
      }
      if (res.status === 403 && SCOPE_REASONS.has(reason ?? "")) {
        throw new GmailAuthError(
          op === "send"
            ? "the Gmail token is read-only (no gmail.send scope), so nothing was sent. To add the send scope, run " +
              "`python -I scripts/gmail_oauth.py` without --readonly, allow both 'send' and 'read' access, and " +
              "update the GMAIL_REFRESH_TOKEN secret"
            : "the Gmail token lacks a scope; re-run scripts/gmail_oauth.py and allow read access",
          res.status,
          reason,
        );
      }
      throw new GmailError(`Gmail ${op} failed: ${res.status} ${reason ?? ""} ${message}`.replace(/\s+/g, " ").trim(), res.status, reason);
    }
  }

  async send(raw: string, threadId: string | null): Promise<{ id: string; threadId: string }> {
    const data = await this.call("POST", "/messages/send", "send", threadId ? { raw, threadId } : { raw });
    if (!data.id) throw new GmailSendUnknown("Gmail accepted the send but returned no message id; check Gmail > Sent");
    return { id: String(data.id), threadId: String(data.threadId ?? threadId ?? data.id) };
  }

  /** Thread id, Message-ID header and subject of one message (format=metadata, a cheap read). */
  async getHeaders(id: string): Promise<{ threadId: string | null; messageId: string | null; subject: string | null }> {
    const data = await this.call("GET", `/messages/${encodeURIComponent(id)}?format=metadata`, "get");
    const payload = (data.payload ?? {}) as { headers?: { name?: string; value?: string }[] };
    const header = (name: string): string | null =>
      payload.headers?.find((h) => String(h.name ?? "").toLowerCase() === name.toLowerCase())?.value ?? null;
    const subject = header("Subject");
    return {
      threadId: (data.threadId as string | undefined) ?? null,
      messageId: header("Message-ID"),
      subject: subject === null ? null : decodeHeaderText(subject),
    };
  }
}

// ------------------------------------------------------------------------------------------------ database
interface QueryResult {
  data: unknown;
  error: { message: string } | null;
  count?: number | null;
}

async function db<T = unknown>(query: PromiseLike<QueryResult>, what: string): Promise<{ data: T; count: number | null }> {
  const res = await query;
  if (res.error) throw new DbError(`${what}: ${res.error.message}`);
  return { data: res.data as T, count: res.count ?? null };
}

interface Run {
  sb: SupabaseClient;
  uid: string;
  core: CoreConfig;
  env: Record<string, string | undefined>;
  fetch: Deps["fetch"];
  now: () => Date;
  sleep: (ms: number) => Promise<void>;
  runId: string;
  gmail: GmailRest | null;
  gmailCfg: GmailConfig | null;
  lastSendAt: number | null;
  stopReason: string | null;
  failure: { status: number; message: string } | null;
  toSelf: string | null; // send_to_self: every email goes to this address (SENDER_EMAIL)
}

interface ThreadCtx {
  threadId: string;
  inReplyTo: string;
  subject: string;
}

function gmailFor(run: Run): GmailRest {
  if (!run.gmail) {
    run.gmailCfg = readGmailConfig(run.env);
    run.gmail = new GmailRest(run.gmailCfg, run.fetch, run.sleep, run.now);
  }
  return run.gmail;
}

async function countSentToday(run: Run, policy: Policy, now: Date): Promise<number> {
  const start = localDayStartUtc(now, policy.tz).toISOString();
  const sent = await db(
    run.sb.from("outreach").select("id", { count: "exact", head: true })
      .eq("owner_id", run.uid).eq("status", "sent").gte("sent_at", start),
    "count sent today",
  );
  const inFlight = await db(
    run.sb.from("outreach").select("id", { count: "exact", head: true })
      .eq("owner_id", run.uid).eq("status", "approved").like("error", "sending:%"),
    "count in-flight sends",
  );
  return (sent.count ?? 0) + (inFlight.count ?? 0);
}

async function logEvent(run: Run, row: OutreachRow, type: string, payload: Record<string, unknown>): Promise<void> {
  await db(
    run.sb.from("events").insert({
      owner_id: run.uid,
      company_id: row.company_id,
      job_id: row.job_id,
      type,
      payload: { ...payload, via: "edge" },
    }),
    `log ${type} event`,
  );
}

/** recipients.can_email in TypeScript: the contact (by id, else by address) and whether the address wrote to us. */
async function recipientAllowed(run: Run, row: OutreachRow): Promise<[boolean, string]> {
  const to = bareAddress(row.to_email);
  let contact: ContactRow | null = null;
  if (row.contact_id !== null && row.contact_id !== undefined) {
    const byId = await db<ContactRow[] | null>(
      run.sb.from("contacts").select("id, email, email_status, source, email_source")
        .eq("owner_id", run.uid).eq("id", row.contact_id).limit(1),
      "read contact",
    );
    contact = byId.data?.[0] ?? null;
  }
  if (!contact && to) {
    const byEmail = await db<ContactRow[] | null>(
      run.sb.from("contacts").select("id, email, email_status, source, email_source")
        .eq("owner_id", run.uid).eq("email", to).limit(1),
      "read contact",
    );
    contact = byEmail.data?.[0] ?? null;
  }
  const inbound = new Set<string>();
  if (to) {
    const pattern = `%${to.replace(/[\\%_]/g, (c) => "\\" + c)}%`;
    const msgs = await db<{ from_addr: string | null }[] | null>(
      run.sb.from("messages").select("from_addr").eq("owner_id", run.uid).eq("direction", "in")
        .ilike("from_addr", pattern).limit(20),
      "read inbound senders",
    );
    for (const m of msgs.data ?? []) if (bareAddress(m.from_addr) === to) inbound.add(to);
  }
  return emailOk(contact, to, inbound, (run.env.SENDER_EMAIL ?? "").trim() || null);
}

async function markFailed(run: Run, row: OutreachRow, message: string, expect: string | null, result: SendResult): Promise<void> {
  const error = message.slice(0, 500);
  let q = run.sb.from("outreach").update({ status: "failed", error })
    .eq("owner_id", run.uid).eq("id", row.id).eq("status", "approved");
  q = expect === null ? q.is("error", null) : q.eq("error", expect);
  const updated = await db<{ id: number }[] | null>(q.select("id"), "mark outreach failed");
  if (!updated.data || updated.data.length === 0) {
    result.skipped.push({ id: row.id, reason: "the row changed during the run; left as is" });
    return;
  }
  result.failed.push({ id: row.id, error });
  await logEvent(run, row, "error", { stage: "send", outreach_id: row.id, error });
}

/** Compare-and-set the error column to a claim marker so two senders can never send the same row. */
async function claim(run: Run, row: OutreachRow, now: Date): Promise<string | null> {
  const marker = claimMarker(run.runId, now);
  let q = run.sb.from("outreach").update({ error: marker })
    .eq("owner_id", run.uid).eq("id", row.id).eq("status", "approved");
  q = row.error === null ? q.is("error", null) : q.eq("error", row.error);
  const updated = await db<{ id: number }[] | null>(q.select("id"), "claim outreach row");
  return updated.data && updated.data.length === 1 ? marker : null;
}

async function release(run: Run, row: OutreachRow, marker: string): Promise<void> {
  await db(
    run.sb.from("outreach").update({ error: row.error })
      .eq("owner_id", run.uid).eq("id", row.id).eq("status", "approved").eq("error", marker),
    "release claim",
  );
}

async function threadContext(run: Run, row: OutreachRow, gmail: GmailRest): Promise<ThreadCtx | null> {
  let threadId = row.gmail_thread_id;
  if (!THREADED_KINDS.has(row.kind) && !threadId) return null;
  let previous: OutreachRow | null = null;
  if (!threadId) {
    let q = run.sb.from("outreach").select("*")
      .eq("owner_id", run.uid).eq("status", "sent").not("gmail_thread_id", "is", null);
    if (row.company_id !== null) q = q.eq("company_id", row.company_id);
    const candidates = await db<OutreachRow[] | null>(
      q.order("sent_at", { ascending: false, nullsFirst: false }).limit(100),
      "read earlier outreach",
    );
    previous = pickPreviousOutreach(row, candidates.data ?? []);
    if (!previous) throw new ThreadingError(`no earlier sent email to this recipient to thread this ${row.kind} onto`);
    threadId = previous.gmail_thread_id as string;
  }
  if (!run.toSelf) {
    const tests = await db(
      run.sb.from("outreach").select("id", { count: "exact", head: true })
        .eq("owner_id", run.uid).eq("gmail_thread_id", threadId).eq("status", "sent").eq("error", TEST_SEND_MARK),
      "check for test sends",
    );
    if ((tests.count ?? 0) > 0) {
      throw new ThreadingError("the earlier email in this conversation was a test sent to yourself (send_to_self), " +
        "so the recipient never got it; send a new initial email instead");
    }
  }
  const messages = await db<MessageRef[] | null>(
    run.sb.from("messages").select("id, gmail_message_id, received_at, created_at")
      .eq("owner_id", run.uid).eq("gmail_thread_id", threadId),
    "read thread messages",
  );
  const parentId = pickLatestMessage(messages.data ?? []) ?? previous?.gmail_message_id ?? null;
  if (!parentId) throw new ThreadingError(`no known message in Gmail thread ${threadId}`);
  const parent = await gmail.getHeaders(parentId);
  if (!parent.messageId) throw new ThreadingError(`Gmail message ${parentId} has no Message-ID header`);
  return { threadId: parent.threadId ?? threadId, inReplyTo: parent.messageId, subject: parent.subject ?? "" };
}

async function recordSent(
  run: Run,
  row: OutreachRow,
  res: { id: string; threadId: string },
  subject: string,
  thread: ThreadCtx | null,
  result: SendResult,
): Promise<void> {
  const ts = isoSeconds(run.now());
  const test = run.toSelf !== null;
  const to = (row.to_email ?? "").trim();
  const values: Record<string, unknown> = {
    status: "sent",
    sent_at: ts,
    gmail_message_id: res.id,
    gmail_thread_id: res.threadId,
    error: test ? TEST_SEND_MARK : null,
  };
  if (subject !== (row.subject ?? "")) values.subject = subject;
  await db(run.sb.from("outreach").update(values).eq("owner_id", run.uid).eq("id", row.id), "mark outreach sent");
  const body = row.body ?? "";
  await db(
    run.sb.from("messages").upsert({
      owner_id: run.uid,
      outreach_id: row.id,
      company_id: row.company_id,
      contact_id: row.contact_id,
      direction: "out",
      gmail_message_id: res.id,
      gmail_thread_id: res.threadId,
      from_addr: run.gmailCfg?.sender ?? null,
      to_addr: test ? run.toSelf : to,
      subject: test ? testSubject(to, subject) : subject,
      snippet: snippet(body),
      body,
      received_at: ts,
      handled: true,
    }, { onConflict: "owner_id,gmail_message_id" }),
    "record sent message",
  );
  await logEvent(run, row, "sent", {
    outreach_id: row.id,
    kind: row.kind,
    gmail_message_id: res.id,
    gmail_thread_id: res.threadId,
    threaded: thread !== null,
    subject_matches_thread: thread === null || normalizeSubject(subject) === normalizeSubject(thread.subject),
    artifact_id: row.artifact_id,
    template_id: row.template_id,
    hook: row.hook,
    ...(test ? { test: true, redirect: { original_to: to, delivered_to: run.toSelf, reason: "send_to_self" } } : {}),
  });
  if (row.artifact_id !== null && !test) {
    await db(
      run.sb.from("artifacts").update({ status: "shared" })
        .eq("owner_id", run.uid).eq("id", row.artifact_id).in("status", SHAREABLE_ARTIFACT_STATUSES),
      "mark artifact shared",
    );
  }
  result.sent.push({
    id: row.id,
    gmail_message_id: res.id,
    gmail_thread_id: res.threadId,
    ...(test ? { test: true, delivered_to: run.toSelf as string } : {}),
  });
}

function stop(run: Run, row: OutreachRow, result: SendResult, reason: string): void {
  run.stopReason = reason;
  result.skipped.push({ id: row.id, reason });
}

async function processRow(run: Run, policy: Policy, row: OutreachRow, result: SendResult): Promise<void> {
  if (run.stopReason) {
    result.skipped.push({ id: row.id, reason: run.stopReason });
    return;
  }
  const now = run.now();
  const claimedAt = claimTime(row.error);
  if (claimedAt) {
    if (now.getTime() - claimedAt.getTime() < STALE_CLAIM_MS) {
      result.skipped.push({ id: row.id, reason: "another run is sending this row right now" });
      return;
    }
    await markFailed(run, row, `interrupted: a send attempt started at ${isoSeconds(claimedAt)} never recorded its ` +
      "result. Check Gmail > Sent and re-approve only if it was not sent.", row.error, result);
    return;
  }
  const scheduled = parseTs(row.scheduled_for);
  if (scheduled && scheduled.getTime() > now.getTime()) {
    result.skipped.push({ id: row.id, reason: `scheduled for ${isoSeconds(scheduled)}` });
    return;
  }
  const problem = rowProblem(row);
  if (problem) {
    await markFailed(run, row, problem, row.error, result);
    return;
  }
  const [allowed, why] = await recipientAllowed(run, row);
  if (!allowed) {
    await markFailed(run, row, `recipient not allowed (${why}): only verified addresses or people who wrote to you ` +
      "are emailed (constitution §3.1)", row.error, result);
    return;
  }
  const sentToday = await countSentToday(run, policy, now);
  if (sentToday >= policy.cap) {
    result.skipped.push({ id: row.id, reason: `daily cap reached (${sentToday}/${policy.cap} sent today)` });
    return;
  }
  const gmail = gmailFor(run);
  let thread: ThreadCtx | null;
  try {
    thread = await threadContext(run, row, gmail);
  } catch (e) {
    if (e instanceof GmailRateLimited) return stop(run, row, result, `Gmail rate limit, try again later (${e.message})`);
    if (e instanceof GmailAuthError || !(e instanceof GmailError)) throw e;
    await markFailed(run, row, `threading: ${sanitizeError(e)}`, row.error, result);
    return;
  }
  let subject = (row.subject ?? "").trim();
  if (thread && !subject) subject = replySubject(thread.subject);
  if (!subject) {
    await markFailed(run, row, "subject is empty and the earlier message has no subject", row.error, result);
    return;
  }
  let raw: string;
  const deliverTo = run.toSelf ?? (row.to_email ?? "");
  try {
    raw = encodeRaw(buildMime({
      to: deliverTo,
      subject: run.toSelf ? testSubject((row.to_email ?? "").trim(), subject) : subject,
      body: row.body ?? "",
      from: run.gmailCfg?.sender ?? null,
      inReplyTo: thread?.inReplyTo ?? null,
    }));
  } catch (e) {
    if (!(e instanceof InvalidMessage)) throw e;
    await markFailed(run, row, `invalid message: ${e.message}`, row.error, result);
    return;
  }
  const marker = await claim(run, row, now);
  if (!marker) {
    result.skipped.push({ id: row.id, reason: "the row changed while sending started; not sent" });
    return;
  }
  if (run.lastSendAt !== null) {
    const wait = MIN_SEND_INTERVAL_MS - (Date.now() - run.lastSendAt);
    if (wait > 0) await run.sleep(wait);
  }
  run.lastSendAt = Date.now();
  let res: { id: string; threadId: string };
  try {
    res = await gmail.send(raw, thread?.threadId ?? null);
  } catch (e) {
    if (e instanceof GmailAuthError) {
      await release(run, row, marker);
      throw e;
    }
    if (e instanceof GmailRateLimited) {
      await release(run, row, marker);
      return stop(run, row, result, `Gmail rate limit, try again later (${e.message})`);
    }
    if (e instanceof GmailError) {
      await markFailed(run, row, sanitizeError(e), marker, result);
      return;
    }
    throw e; // unexpected: the claim stays, and the stale-claim rule reports it on a later run
  }
  await recordSent(run, row, res, subject, thread, result);
}

/** The whole run for one authenticated owner. Never throws for Gmail/config problems; see `run.failure`. */
export async function sendApproved(run: Run, ids: number[] | null): Promise<SendResult> {
  const result: SendResult = {
    sent: [],
    skipped: [],
    failed: [],
    cap: 0,
    sent_today: 0,
    quiet_hours: false,
    live: { real: true, send_enabled: false, send_to_self: true },
  };
  const settings = await db<SettingsRow | null>(
    run.sb.from("settings").select("daily_send_cap, quiet_hours, caps").eq("owner_id", run.uid).maybeSingle(),
    "read settings",
  );
  const policy = loadPolicy(settings.data, run.core.configCap, run.core.defaultTz);
  const switches = readSwitches(settings.data?.caps);
  result.live = { real: true, send_enabled: switches.send_enabled, send_to_self: switches.send_to_self };
  result.cap = policy.cap;
  if (ids !== null && ids.length === 0) return result;
  let q = run.sb.from("outreach").select("*").eq("owner_id", run.uid).eq("status", "approved").eq("channel", "email");
  if (ids !== null) q = q.in("id", ids);
  const rows = (await db<OutreachRow[] | null>(q.order("id", { ascending: true }), "read approved outreach")).data ?? [];
  if (ids !== null) {
    const found = new Set(rows.map((r) => r.id));
    for (const id of ids) if (!found.has(id)) result.skipped.push({ id, reason: "not an approved email outreach row" });
  }
  const start = run.now();
  result.sent_today = await countSentToday(run, policy, start);
  if (rows.length === 0) return result;
  let refusal: string | null = null;
  if (!switches.send_enabled) {
    refusal = "sending is off (live switch send_enabled=false; only the owner turns it on); the row stays approved";
  } else if (switches.send_to_self) {
    try {
      run.toSelf = normalizeAddress(run.env.SENDER_EMAIL ?? "");
    } catch {
      refusal = "send_to_self is on but SENDER_EMAIL is not set to a valid address, so nothing was sent; the row " +
        "stays approved";
    }
  }
  if (refusal) {
    result.refused = refusal;
    for (const r of rows) result.skipped.push({ id: r.id, reason: refusal });
    return result;
  }
  if (isQuiet(start, policy)) {
    result.quiet_hours = true;
    for (const r of rows) result.skipped.push({ id: r.id, reason: `quiet hours (${describeQuiet(policy)})` });
    return result;
  }
  for (const row of rows) {
    try {
      await processRow(run, policy, row, result);
    } catch (e) {
      if (!(e instanceof GmailAuthError) && !(e instanceof ConfigError)) throw e;
      run.failure = { status: e instanceof GmailAuthError ? 502 : 500, message: sanitizeError(e) };
      run.stopReason = `stopped: ${sanitizeError(e)}`;
      result.skipped.push({ id: row.id, reason: run.stopReason });
    }
  }
  result.sent_today = await countSentToday(run, policy, run.now());
  if (run.failure) result.error = run.failure.message;
  return result;
}

// ------------------------------------------------------------------------------------------------ HTTP
function bearerToken(header: string | null): string | null {
  const m = /^Bearer\s+(\S+)\s*$/i.exec(header ?? "");
  return m ? m[1] : null;
}

async function readJsonBody(req: Request): Promise<unknown> {
  const text = await req.text();
  if (text.length > MAX_BODY_BYTES) throw new Error("request body too large");
  if (!text.trim()) return null;
  try {
    return JSON.parse(text);
  } catch {
    throw new Error("request body must be JSON, e.g. {\"outreach_ids\": [1, 2]}");
  }
}

function randomId(): string {
  return crypto.randomUUID().replace(/-/g, "").slice(0, 12);
}

export function createHandler(deps: Deps): (req: Request) => Promise<Response> {
  return async (req: Request): Promise<Response> => {
    const cors = corsConfigFromEnv(deps.env);
    const origin = req.headers.get("Origin");
    const originCheck = checkOrigin(origin, cors);
    const headers = corsHeaders(origin, cors);
    const reply = (status: number, body: unknown): Response =>
      new Response(JSON.stringify(body), {
        status,
        headers: { ...headers, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
      });

    if (req.method === "OPTIONS") {
      return originCheck === "denied"
        ? new Response(null, { status: 403, headers: { "Vary": "Origin" } })
        : new Response(null, { status: 204, headers });
    }
    if (originCheck === "denied") return reply(403, { error: "origin not allowed (see ALLOWED_ORIGINS)" });
    if (req.method !== "POST") return reply(405, { error: "use POST" });

    let core: CoreConfig;
    try {
      core = readCoreConfig(deps.env);
    } catch (e) {
      console.error(`send-approved: ${sanitizeError(e)}`);
      return reply(500, { error: "send-approved is not configured; see the function logs" });
    }
    const token = bearerToken(req.headers.get("Authorization"));
    if (!token) return reply(401, { error: "sign in first: missing Authorization: Bearer <access token>" });

    const sb = deps.createClient(core.supabaseUrl, core.serviceKey, {
      auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
    });
    let uid: string;
    try {
      const { data, error } = await sb.auth.getUser(token);
      if (error || !data?.user) return reply(401, { error: "invalid or expired session; sign in again" });
      uid = data.user.id;
    } catch {
      return reply(401, { error: "could not verify the session; sign in again" });
    }
    if (uid !== core.ownerUserId) return reply(403, { error: "only the JobPilot owner can send" });

    let ids: number[] | null;
    try {
      ids = parseOutreachIds(await readJsonBody(req));
    } catch (e) {
      return reply(400, { error: sanitizeError(e) });
    }

    const run: Run = {
      sb,
      uid,
      core,
      env: deps.env,
      fetch: deps.fetch,
      now: deps.now ?? (() => new Date()),
      sleep: deps.sleep ?? ((ms: number) => new Promise((resolve) => setTimeout(resolve, ms))),
      runId: (deps.runId ?? randomId)(),
      gmail: null,
      gmailCfg: null,
      lastSendAt: null,
      stopReason: null,
      failure: null,
      toSelf: null,
    };
    try {
      const result = await sendApproved(run, ids);
      console.log(`send-approved: sent=${result.sent.length} skipped=${result.skipped.length} failed=${result.failed.length}`);
      return reply(run.failure ? run.failure.status : 200, result);
    } catch (e) {
      console.error(`send-approved failed: ${sanitizeError(e)}`);
      return reply(500, { error: sanitizeError(e) });
    }
  };
}
