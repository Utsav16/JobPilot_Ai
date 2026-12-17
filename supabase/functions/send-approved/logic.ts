/**
 * Pure rules for the send-approved Edge Function. No I/O and no Deno APIs, so they are unit-tested with
 * `deno test` (or `node --test`). They mirror worker/jobpilot/gmail.py (send_approved): the same caps, quiet
 * hours, threading, claim markers, live switches (CONTRACTS §12, read from `settings.caps`) and the recipient rule
 * (worker/jobpilot/recipients.py, CONTRACTS §22), so the CLI and the dashboard button behave the same.
 */

export const THREADED_KINDS: ReadonlySet<string> = new Set(["followup1", "followup2", "reply"]);
export const SHAREABLE_ARTIFACT_STATUSES = ["proposed", "chosen", "scaffolded", "built"];
export const CLAIM_PREFIX = "sending:";
export const STALE_CLAIM_MS = 15 * 60 * 1000;
export const MAX_IDS = 100;
export const DEFAULT_QUIET = { start: "21:00", end: "08:00" };

/** The outreach columns this function reads (names = the SQL migration). */
export interface OutreachRow {
  id: number;
  company_id: number | null;
  job_id: number | null;
  contact_id: number | null;
  artifact_id: number | null;
  channel: string;
  kind: string;
  to_email: string | null;
  subject: string | null;
  body: string | null;
  status: string;
  scheduled_for: string | null;
  sent_at: string | null;
  gmail_message_id: string | null;
  gmail_thread_id: string | null;
  error: string | null;
  template_id: string | null;
  hook: string | null;
}

export interface MessageRef {
  id?: number | null;
  gmail_message_id: string | null;
  received_at: string | null;
  created_at: string | null;
}

export interface Policy {
  cap: number;
  quietStart: number; // minutes after local midnight
  quietEnd: number;
  tz: string;
}

/** Bad input from the caller (answered with HTTP 400). */
export class BadRequest extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BadRequest";
  }
}

/** A message we refuse to build (bad address, header injection, empty body). */
export class InvalidMessage extends Error {
  constructor(message: string) {
    super(message);
    this.name = "InvalidMessage";
  }
}

// ------------------------------------------------------------------------------------------------ time
/** "HH:MM" (24-hour) as minutes after midnight. */
export function parseHHMM(value: unknown, field: string): number {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(value ?? "").trim());
  if (!m || Number(m[1]) > 23 || Number(m[2]) > 59) {
    throw new Error(`settings.quiet_hours.${field} must be 'HH:MM' (24-hour), got ${JSON.stringify(value)}`);
  }
  return Number(m[1]) * 60 + Number(m[2]);
}

function wallParts(at: Date, tz: string): { y: number; mo: number; d: number; h: number; mi: number; s: number } {
  let parts: Intl.DateTimeFormatPart[];
  try {
    parts = new Intl.DateTimeFormat("en-US", {
      timeZone: tz,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    }).formatToParts(at);
  } catch {
    throw new Error(`unknown timezone ${JSON.stringify(tz)}`);
  }
  const get = (type: string): number => Number(parts.find((p) => p.type === type)?.value ?? "0");
  return { y: get("year"), mo: get("month"), d: get("day"), h: get("hour") % 24, mi: get("minute"), s: get("second") };
}

/** Offset of `tz` from UTC at instant `at`, in milliseconds (IST: +19800000). */
export function tzOffsetMs(at: Date, tz: string): number {
  const p = wallParts(at, tz);
  const wall = Date.UTC(p.y, p.mo - 1, p.d, p.h, p.mi, p.s);
  return wall - Math.floor(at.getTime() / 1000) * 1000;
}

/** Minutes after local midnight in `tz`. */
export function localMinutes(now: Date, tz: string): number {
  const p = wallParts(now, tz);
  return p.h * 60 + p.mi;
}

/** The instant (UTC) at which the current local day began in `tz`. */
export function localDayStartUtc(now: Date, tz: string): Date {
  const p = wallParts(now, tz);
  const midnightAsUtc = Date.UTC(p.y, p.mo - 1, p.d);
  let start = midnightAsUtc - tzOffsetMs(new Date(midnightAsUtc), tz);
  const corrected = midnightAsUtc - tzOffsetMs(new Date(start), tz); // DST edge: re-check at the real instant
  if (corrected !== start) start = corrected;
  return new Date(start);
}

/** The settings row columns the function reads. */
export interface SettingsRow {
  daily_send_cap?: number | null;
  quiet_hours?: unknown;
  caps?: unknown;
}

/** cap = min(config cap, settings.daily_send_cap). Quiet window from settings.quiet_hours (default 21:00-08:00). */
export function loadPolicy(row: SettingsRow | null, configCap: number, defaultTz: string): Policy {
  let cap = Math.floor(configCap);
  if (row && row.daily_send_cap !== null && row.daily_send_cap !== undefined) {
    cap = Math.min(cap, Math.floor(Number(row.daily_send_cap)));
  }
  const quiet = row?.quiet_hours ?? {};
  if (typeof quiet !== "object" || quiet === null || Array.isArray(quiet)) {
    throw new Error('settings.quiet_hours must be an object like {"start": "21:00", "end": "08:00"}');
  }
  const q = quiet as Record<string, unknown>;
  const tz = typeof q.tz === "string" && q.tz ? q.tz : defaultTz;
  wallParts(new Date(0), tz); // validate the zone now, with a clear error
  return {
    cap: Math.max(0, Number.isFinite(cap) ? cap : 0),
    quietStart: parseHHMM(q.start ?? DEFAULT_QUIET.start, "start"),
    quietEnd: parseHHMM(q.end ?? DEFAULT_QUIET.end, "end"),
    tz,
  };
}

/** True inside the quiet window. It may wrap past midnight; start == end means no quiet hours. */
export function isQuiet(now: Date, policy: Policy): boolean {
  const t = localMinutes(now, policy.tz);
  const { quietStart: s, quietEnd: e } = policy;
  if (s === e) return false;
  return s < e ? t >= s && t < e : t >= s || t < e;
}

function hhmm(minutes: number): string {
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}

export function describeQuiet(policy: Policy): string {
  return `${hhmm(policy.quietStart)}-${hhmm(policy.quietEnd)} ${policy.tz}`;
}

/** ISO-8601 UTC without milliseconds, like the Python side: 2026-12-16T05:00:00+00:00 */
export function isoSeconds(d: Date): string {
  return d.toISOString().replace(/\.\d{3}Z$/, "+00:00");
}

export function parseTs(value: string | null | undefined): Date | null {
  if (!value) return null;
  const d = new Date(value.includes("T") ? value : value.replace(" ", "T"));
  return Number.isNaN(d.getTime()) ? null : d;
}

// --------------------------------------------------------------------------------------------- live switches
/** CONTRACTS §12. The safest values apply until the owner sets `settings.caps` (the dashboard Settings screen). */
export interface LiveSwitches {
  send_enabled: boolean;
  send_to_self: boolean;
  submit_enabled: boolean;
}

export const SAFE_SWITCHES: Readonly<LiveSwitches> = { send_enabled: false, send_to_self: true, submit_enabled: false };
export const TEST_SEND_MARK = "test: sent to self";

/** Booleans in settings.caps override the safe defaults; anything else (missing, "true", 1) is ignored. */
export function readSwitches(caps: unknown): LiveSwitches {
  const out: LiveSwitches = { ...SAFE_SWITCHES };
  if (caps && typeof caps === "object" && !Array.isArray(caps)) {
    const c = caps as Record<string, unknown>;
    for (const key of ["send_enabled", "send_to_self", "submit_enabled"] as const) {
      if (typeof c[key] === "boolean") out[key] = c[key] as boolean;
    }
  }
  return out;
}

/** "[TEST → ana@acme.example] Idea for Acme": the subject of a send_to_self delivery. */
export function testSubject(originalTo: string, subject: string): string {
  return `[TEST \u2192 ${originalTo}] ${subject}`;
}

// --------------------------------------------------------------------------------------------- recipients
/** Sources that prove an address for legacy rows (`email_status='unknown'`), as in recipients.py. */
export const PROVEN_SOURCES: ReadonlySet<string> = new Set(["team_page", "connections_csv", "owner", "manual", "reply"]);

export interface ContactRow {
  id?: number | null;
  email: string | null;
  email_status?: string | null;
  source?: string | null;
  email_source?: string | null;
}

/** 'Priya <Priya@Northwind.example>' -> 'priya@northwind.example' ('' when there is no address). */
export function bareAddress(value: string | null | undefined): string {
  const v = (value ?? "").trim();
  const angle = /<([^<>]+)>\s*$/.exec(v);
  return (angle ? angle[1] : v).trim().toLowerCase();
}

/**
 * Who may receive an email (constitution §3.1; mirrors recipients.email_ok): the owner's own address; someone who
 * emailed the owner; else the contact's own address with email_status 'verified', or 'unknown' from a proven source.
 */
export function emailOk(
  contact: ContactRow | null,
  toEmail: string | null,
  inbound: ReadonlySet<string>,
  ownerEmail: string | null,
): [boolean, string] {
  const to = bareAddress(toEmail);
  if (!to) return [false, "no recipient address"];
  if (ownerEmail && to === bareAddress(ownerEmail)) return [true, "owner's own address"];
  if (inbound.has(to)) return [true, "this person emailed the owner"];
  if (!contact) return [false, "no contact row for this address"];
  if (bareAddress(contact.email) !== to) return [false, "address differs from the contact's email"];
  const status = contact.email_status || "unknown";
  if (status === "verified") return [true, "verified"];
  if (status === "risky" || status === "invalid") return [false, `email is ${status} (never emailed)`];
  if (PROVEN_SOURCES.has(contact.source ?? "") || PROVEN_SOURCES.has(contact.email_source ?? "")) {
    return [true, "address from a proven source"];
  }
  return [false, "email not verified"];
}

// --------------------------------------------------------------------------------------------- request
/** `{ "outreach_ids": [1, 2] }` gives [1, 2]. A missing body or key gives null (all approved rows). */
export function parseOutreachIds(body: unknown): number[] | null {
  if (body === null || body === undefined) return null;
  if (typeof body !== "object" || Array.isArray(body)) throw new BadRequest("body must be a JSON object");
  const ids = (body as Record<string, unknown>).outreach_ids;
  if (ids === undefined || ids === null) return null;
  if (!Array.isArray(ids)) throw new BadRequest("outreach_ids must be an array of positive integers");
  if (ids.length > MAX_IDS) throw new BadRequest(`at most ${MAX_IDS} outreach_ids per call`);
  const out = new Set<number>();
  for (const id of ids) {
    if (typeof id !== "number" || !Number.isSafeInteger(id) || id <= 0) {
      throw new BadRequest("outreach_ids must be an array of positive integers");
    }
    out.add(id);
  }
  return [...out].sort((a, b) => a - b);
}

// --------------------------------------------------------------------------------------------- rows
const ADDR_RE =
  /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;
const MSGID_RE = /^<[^<>\s@]+@[^<>\s@]+>$/;

function noLineBreaks(field: string, value: string): void {
  if (/[\r\n]/.test(value)) throw new InvalidMessage(`${field} contains a line break (header injection is not allowed)`);
}

/** The bare lower-case address of exactly one recipient ("Ana <ana@x.io>" is accepted too). */
export function normalizeAddress(value: string): string {
  if (!value || !value.trim()) throw new InvalidMessage("recipient address is empty");
  noLineBreaks("recipient", value);
  let v = value.trim();
  const angle = /^([^<>]*)<([^<>]+)>$/.exec(v);
  if (angle) {
    const displayName = angle[1].replace(/"[^"]*"/g, "");
    if (/[@,;]/.test(displayName)) throw new InvalidMessage("exactly one recipient is allowed");
    v = angle[2].trim();
  }
  if (/[,;]/.test(v)) throw new InvalidMessage("exactly one recipient is allowed");
  if (!ADDR_RE.test(v)) throw new InvalidMessage(`not a valid email address: ${JSON.stringify(value.trim().slice(0, 100))}`);
  return v.toLowerCase();
}

/** Why an approved row can never be sent as it is (it becomes 'failed'), or null. */
export function rowProblem(row: OutreachRow): string | null {
  const to = (row.to_email ?? "").trim();
  if (!to) return "to_email is empty";
  try {
    normalizeAddress(to);
  } catch (e) {
    return `to_email: ${(e as Error).message}`;
  }
  if (!(row.body ?? "").trim()) return "body is empty";
  const subject = row.subject ?? "";
  if (/[\r\n]/.test(subject)) return "subject contains a line break";
  if (!subject.trim() && !THREADED_KINDS.has(row.kind)) return "subject is empty";
  return null;
}

export function claimMarker(runId: string, now: Date): string {
  return `${CLAIM_PREFIX}${runId} at ${isoSeconds(now)}`;
}

/** When a claim marker was written; null if `error` is not a claim. Unreadable claims count as very old. */
export function claimTime(error: string | null): Date | null {
  if (!error || !error.startsWith(CLAIM_PREFIX)) return null;
  const at = error.slice(error.lastIndexOf(" at ") + 4);
  return parseTs(at) ?? new Date(0);
}

/** "Re: <previous>" without stacking prefixes. An empty previous subject gives "". */
export function replySubject(previous: string | null | undefined): string {
  const base = (previous ?? "").replace(/^\s*((re|fwd?|aw)\s*:\s*)+/i, "").trim();
  return base ? `Re: ${base}` : "";
}

export function normalizeSubject(value: string | null | undefined): string {
  return replySubject(value).toLowerCase();
}

/** The most recent sent outreach to the same address (same company if the row has one), excluding the row. */
export function pickPreviousOutreach(row: OutreachRow, candidates: OutreachRow[]): OutreachRow | null {
  const to = (row.to_email ?? "").trim().toLowerCase();
  const eligible = candidates.filter((c) =>
    c.id !== row.id && c.status === "sent" && !!c.gmail_thread_id &&
    (row.company_id === null || c.company_id === row.company_id) &&
    (c.to_email ?? "").trim().toLowerCase() === to
  );
  eligible.sort((a, b) => (parseTs(b.sent_at)?.getTime() ?? 0) - (parseTs(a.sent_at)?.getTime() ?? 0));
  return eligible[0] ?? null;
}

/** Gmail id of the newest message (by received_at, else created_at, then id) in a thread's messages rows. */
export function pickLatestMessage(messages: MessageRef[]): string | null {
  let best: { t: number; id: number; gid: string } | null = null;
  for (const m of messages) {
    if (!m.gmail_message_id) continue;
    const t = (parseTs(m.received_at) ?? parseTs(m.created_at))?.getTime() ?? 0;
    const id = m.id ?? 0;
    if (!best || t > best.t || (t === best.t && id > best.id)) best = { t, id, gid: m.gmail_message_id };
  }
  return best?.gid ?? null;
}

// --------------------------------------------------------------------------------------------- MIME
function utf8(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function base64(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

/** base64url without padding (RFC 4648 §5), as in Google's JavaScript samples. */
export function base64UrlEncode(bytes: Uint8Array): string {
  return base64(bytes).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** RFC 2047 encoded words for non-ASCII header text, each word at most 75 characters. */
export function encodeHeaderText(value: string): string {
  if (/^[\x20-\x7e]*$/.test(value) && !value.includes("=?")) return value;
  const words: string[] = [];
  let chunk: number[] = [];
  for (const ch of value) {
    const bytes = [...utf8(ch)];
    if (chunk.length + bytes.length > 45) {
      words.push(`=?UTF-8?B?${base64(new Uint8Array(chunk))}?=`);
      chunk = [];
    }
    chunk.push(...bytes);
  }
  if (chunk.length) words.push(`=?UTF-8?B?${base64(new Uint8Array(chunk))}?=`);
  return words.join("\r\n ");
}

/** Decode UTF-8 RFC 2047 encoded words ("=?UTF-8?B?...?=" / "=?UTF-8?Q?...?="). Other charsets are left as is. */
export function decodeHeaderText(value: string): string {
  const joined = value.replace(/\?=\s+=\?/g, "?==?"); // whitespace between adjacent encoded words is ignored
  return joined.replace(/=\?utf-8\?([bq])\?([^?]*)\?=/gi, (whole, enc: string, text: string) => {
    try {
      const binary = enc.toLowerCase() === "b"
        ? atob(text)
        : text.replace(/_/g, " ").replace(/=([0-9a-f]{2})/gi, (_m, hex: string) => String.fromCharCode(parseInt(hex, 16)));
      return new TextDecoder("utf-8", { fatal: true }).decode(Uint8Array.from(binary, (c) => c.charCodeAt(0)));
    } catch {
      return whole;
    }
  });
}

function encodeMailbox(value: string): string {
  const m = /^\s*(.*?)\s*<([^<>]+)>\s*$/.exec(value);
  if (!m || !m[1]) return value.trim();
  const name = m[1].replace(/^"(.*)"$/, "$1");
  return `${encodeHeaderText(name)} <${m[2].trim()}>`;
}

export function checkMessageId(value: string, field: string): string {
  let v = value.trim();
  noLineBreaks(field, v);
  if (v.includes("@") && !v.startsWith("<")) v = `<${v}>`;
  if (!MSGID_RE.test(v)) throw new InvalidMessage(`${field} is not an RFC 2822 Message-ID: ${JSON.stringify(v.slice(0, 100))}`);
  return v;
}

export interface MimeInput {
  to: string;
  subject: string;
  body: string;
  from?: string | null;
  inReplyTo?: string | null;
}

/** A plain-text UTF-8 RFC 2822 message (CRLF line ends, base64 body). Throws InvalidMessage on unsafe input. */
export function buildMime(m: MimeInput): string {
  const to = normalizeAddress(m.to);
  noLineBreaks("subject", m.subject ?? "");
  if (m.from) noLineBreaks("sender", m.from);
  if (!m.body || !m.body.trim()) throw new InvalidMessage("body is empty");
  const lines = [`To: ${to}`];
  if (m.from) lines.push(`From: ${encodeMailbox(m.from)}`);
  lines.push(`Subject: ${encodeHeaderText(m.subject ?? "")}`);
  if (m.inReplyTo) {
    const parent = checkMessageId(m.inReplyTo, "in_reply_to");
    lines.push(`In-Reply-To: ${parent}`, `References: ${parent}`);
  }
  lines.push("MIME-Version: 1.0", 'Content-Type: text/plain; charset="UTF-8"', "Content-Transfer-Encoding: base64");
  const encoded = base64(utf8(m.body.replace(/\r?\n/g, "\r\n")));
  const wrapped = encoded.match(/.{1,76}/g) ?? [];
  return `${lines.join("\r\n")}\r\n\r\n${wrapped.join("\r\n")}\r\n`;
}

/** The `raw` field for users.messages.send. */
export function encodeRaw(mime: string): string {
  return base64UrlEncode(utf8(mime));
}

export function snippet(body: string, n = 200): string {
  return body.replace(/\s+/g, " ").trim().slice(0, n);
}

/** An error message safe to return or store: at most 500 characters, with Google tokens redacted. */
export function sanitizeError(e: unknown): string {
  const text = e instanceof Error ? e.message : String(e);
  return text
    .replace(/ya29\.[\w.-]+/g, "[redacted]")
    .replace(/1\/\/[\w.-]+/g, "[redacted]")
    .replace(/(Bearer\s+)[\w.-]+/gi, "$1[redacted]")
    .slice(0, 500);
}
