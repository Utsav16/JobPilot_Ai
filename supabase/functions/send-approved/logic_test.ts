// Pure-function tests for send-approved. Run with `deno test supabase/functions/` or
// `node --test supabase/functions/send-approved/logic_test.ts` (Node >= 23 runs .ts files directly).
import { test } from "node:test";
import { strict as assert } from "node:assert";
import { checkOrigin, corsConfigFromEnv, corsHeaders } from "../_shared/cors.ts";
import {
  BadRequest,
  bareAddress,
  buildMime,
  claimMarker,
  claimTime,
  decodeHeaderText,
  describeQuiet,
  emailOk,
  encodeHeaderText,
  encodeRaw,
  InvalidMessage,
  isoSeconds,
  isQuiet,
  loadPolicy,
  localDayStartUtc,
  normalizeAddress,
  parseOutreachIds,
  pickLatestMessage,
  pickPreviousOutreach,
  readSwitches,
  replySubject,
  rowProblem,
  SAFE_SWITCHES,
  sanitizeError,
  testSubject,
  tzOffsetMs,
} from "./logic.ts";
import type { OutreachRow } from "./logic.ts";

const IST_MORNING = new Date("2026-12-16T05:00:00Z"); // 10:30 IST
const IST_NIGHT = new Date("2026-12-16T16:30:00Z"); // 22:00 IST

function row(over: Partial<OutreachRow> = {}): OutreachRow {
  return {
    id: 1, company_id: 10, job_id: null, contact_id: null, artifact_id: null, channel: "email", kind: "initial",
    to_email: "ana@acme.example", subject: "Idea for Acme", body: "Hi Ana", status: "approved", scheduled_for: null,
    sent_at: null, gmail_message_id: null, gmail_thread_id: null, error: null, template_id: null, hook: null,
    ...over,
  };
}

function decodeRaw(raw: string): string {
  return atob(raw.replace(/-/g, "+").replace(/_/g, "/"));
}

test("quiet hours wrap past midnight in the owner's timezone", () => {
  const p = loadPolicy(null, 12, "Asia/Kolkata");
  assert.equal(describeQuiet(p), "21:00-08:00 Asia/Kolkata");
  assert.equal(isQuiet(IST_MORNING, p), false);
  assert.equal(isQuiet(IST_NIGHT, p), true);
  assert.equal(isQuiet(new Date("2026-12-16T02:00:00Z"), p), true); // 07:30 IST
  const day = loadPolicy({ quiet_hours: { start: "09:00", end: "17:00", tz: "UTC" } }, 12, "Asia/Kolkata");
  assert.equal(isQuiet(new Date("2026-12-16T10:00:00Z"), day), true);
  assert.equal(isQuiet(new Date("2026-12-16T18:00:00Z"), day), false);
  const none = loadPolicy({ quiet_hours: { start: "00:00", end: "00:00" } }, 12, "UTC");
  assert.equal(isQuiet(IST_NIGHT, none), false);
});

test("the cap is the stricter of config and settings; bad settings fail loudly", () => {
  assert.equal(loadPolicy({ daily_send_cap: 5 }, 12, "UTC").cap, 5);
  assert.equal(loadPolicy({ daily_send_cap: 40 }, 12, "UTC").cap, 12);
  assert.equal(loadPolicy({ daily_send_cap: null }, 3, "UTC").cap, 3);
  assert.throws(() => loadPolicy({ quiet_hours: { start: "9pm" } }, 12, "UTC"), /HH:MM/);
  assert.throws(() => loadPolicy({ quiet_hours: "21-08" }, 12, "UTC"), /must be an object/);
  assert.throws(() => loadPolicy(null, 12, "Mars/Olympus"), /unknown timezone/);
});

test("local day start and offsets", () => {
  assert.equal(tzOffsetMs(IST_MORNING, "Asia/Kolkata"), 5.5 * 3600 * 1000);
  assert.equal(localDayStartUtc(IST_MORNING, "Asia/Kolkata").toISOString(), "2026-12-15T18:30:00.000Z");
  assert.equal(localDayStartUtc(IST_NIGHT, "UTC").toISOString(), "2026-12-16T00:00:00.000Z");
  // a DST zone, on the spring-forward day (US clocks jump 02:00 -> 03:00 on 8 March 2026)
  assert.equal(localDayStartUtc(new Date("2026-03-08T15:00:00Z"), "America/New_York").toISOString(),
    "2026-03-08T05:00:00.000Z");
  assert.equal(isoSeconds(new Date("2026-12-16T05:00:00.123Z")), "2026-12-16T05:00:00+00:00");
});

test("request bodies", () => {
  assert.equal(parseOutreachIds(null), null);
  assert.equal(parseOutreachIds({}), null);
  assert.deepEqual(parseOutreachIds({ outreach_ids: [3, 1, 3] }), [1, 3]);
  assert.deepEqual(parseOutreachIds({ outreach_ids: [] }), []);
  for (const bad of [[1.5], ["1"], [0], [-2]]) {
    assert.throws(() => parseOutreachIds({ outreach_ids: bad }), BadRequest);
  }
  assert.throws(() => parseOutreachIds({ outreach_ids: "1,2" }), BadRequest);
  assert.throws(() => parseOutreachIds([1, 2]), BadRequest);
  assert.throws(() => parseOutreachIds({ outreach_ids: Array.from({ length: 101 }, (_, i) => i + 1) }), /at most 100/);
});

test("rows that can never be sent", () => {
  assert.equal(rowProblem(row()), null);
  assert.equal(rowProblem(row({ to_email: null })), "to_email is empty");
  assert.match(rowProblem(row({ to_email: "a@x.example, b@y.example" })) ?? "", /exactly one recipient/);
  assert.match(rowProblem(row({ to_email: "a@x.example, B <b@y.example>" })) ?? "", /exactly one recipient/);
  assert.match(rowProblem(row({ to_email: "ana(at)acme" })) ?? "", /not a valid email address/);
  assert.equal(rowProblem(row({ body: "  " })), "body is empty");
  assert.equal(rowProblem(row({ subject: "Hi\r\nBcc: all@example.com" })), "subject contains a line break");
  assert.equal(rowProblem(row({ subject: "" })), "subject is empty");
  assert.equal(rowProblem(row({ subject: "", kind: "followup1" })), null); // derived from the thread
  assert.equal(normalizeAddress('"Rao, Asha" <Asha@Example.org>'), "asha@example.org");
});

test("claim markers", () => {
  const marker = claimMarker("abc123", IST_MORNING);
  assert.equal(marker, "sending:abc123 at 2026-12-16T05:00:00+00:00");
  assert.equal(claimTime(marker)?.toISOString(), "2026-12-16T05:00:00.000Z");
  assert.equal(claimTime("Gmail send failed: 400"), null);
  assert.equal(claimTime(null), null);
  assert.equal(claimTime("sending:garbled")?.getTime(), 0);
});

test("threading helpers", () => {
  assert.equal(replySubject("Idea for Acme"), "Re: Idea for Acme");
  assert.equal(replySubject("RE: re: Idea"), "Re: Idea");
  assert.equal(replySubject(""), "");
  const current = row({ id: 9, kind: "followup1" });
  const older = row({ id: 2, status: "sent", sent_at: "2026-12-01T05:00:00+00:00", gmail_thread_id: "t-old" });
  const newer = row({ id: 3, status: "sent", sent_at: "2026-12-05T05:00:00+00:00", gmail_thread_id: "t-new" });
  const otherRecipient = row({ id: 4, status: "sent", sent_at: "2026-12-06T05:00:00+00:00", gmail_thread_id: "t-x",
    to_email: "bo@acme.example" });
  const otherCompany = row({ id: 5, status: "sent", sent_at: "2026-12-07T05:00:00+00:00", gmail_thread_id: "t-y",
    company_id: 99 });
  assert.equal(pickPreviousOutreach(current, [older, newer, otherRecipient, otherCompany])?.id, 3);
  assert.equal(pickPreviousOutreach(current, [otherRecipient]), null);
  assert.equal(pickLatestMessage([
    { id: 1, gmail_message_id: "g1", received_at: "2026-12-05T05:00:00+00:00", created_at: null },
    { id: 2, gmail_message_id: "g2", received_at: "2026-12-06T05:00:00+00:00", created_at: null },
    { id: 3, gmail_message_id: null, received_at: "2026-12-09T05:00:00+00:00", created_at: null },
    { id: 4, gmail_message_id: "g4", received_at: null, created_at: "2026-12-04T05:00:00+00:00" },
  ]), "g2");
  assert.equal(pickLatestMessage([]), null);
});

test("MIME: plain text, UTF-8, threading headers, base64url raw", () => {
  const mime = buildMime({
    to: "Ana@Acme.example",
    from: "Asha Rāo <asha@example.org>",
    subject: "Re: Idée for Acme — evals",
    body: "Hi Ana,\nI built a small eval harness ✓\n",
    inReplyTo: "CAB123@mail.gmail.com",
  });
  assert.match(mime, /^To: ana@acme\.example\r\n/);
  assert.match(mime, /\r\nFrom: =\?UTF-8\?B\?[A-Za-z0-9+/=]+\?= <asha@example\.org>\r\n/);
  assert.match(mime, /\r\nIn-Reply-To: <CAB123@mail\.gmail\.com>\r\nReferences: <CAB123@mail\.gmail\.com>\r\n/);
  assert.match(mime, /Content-Type: text\/plain; charset="UTF-8"\r\nContent-Transfer-Encoding: base64\r\n\r\n/);
  const subjectLine = /\r\nSubject: (.*?)\r\n(?! )/s.exec(mime)?.[1] ?? "";
  assert.equal(decodeHeaderText(subjectLine.replace(/\r\n /g, " ")), "Re: Idée for Acme — evals");
  const body = mime.split("\r\n\r\n")[1].replace(/\r\n/g, "");
  const text = new TextDecoder().decode(Uint8Array.from(atob(body), (c) => c.charCodeAt(0)));
  assert.equal(text, "Hi Ana,\r\nI built a small eval harness ✓\r\n");
  const raw = encodeRaw(mime);
  assert.match(raw, /^[A-Za-z0-9_-]+$/);
  assert.equal(decodeRaw(raw), mime);
  assert.throws(() => buildMime({ to: "a@x.example", subject: "x\nBcc: y@z.example", body: "b" }), InvalidMessage);
  assert.throws(() => buildMime({ to: "a@x.example", subject: "x", body: "b", inReplyTo: "not-an-id" }), InvalidMessage);
  assert.throws(() => buildMime({ to: "a@x.example", subject: "x", body: " " }), /body is empty/);
});

test("long non-ASCII subjects are split into short encoded words", () => {
  const subject = "Ideé ".repeat(30).trim();
  const encoded = encodeHeaderText(subject);
  for (const word of encoded.split("\r\n ")) assert.ok(word.length <= 75, `encoded word too long: ${word.length}`);
  assert.equal(decodeHeaderText(encoded.replace(/\r\n /g, " ")), subject);
  assert.equal(encodeHeaderText("plain ascii"), "plain ascii");
  assert.equal(decodeHeaderText("=?UTF-8?Q?Caf=C3=A9_idea?="), "Café idea");
});

test("errors never carry tokens", () => {
  const msg = sanitizeError(new Error("bad Authorization: Bearer ya29.a0AfB_secret and 1//0gRefreshSecret"));
  assert.ok(!msg.includes("secret") && !msg.includes("Secret"), msg);
  assert.ok(sanitizeError("x".repeat(900)).length <= 500);
});

test("CORS: only listed origins, null only with ALLOW_FILE_ORIGIN", () => {
  const cfg = corsConfigFromEnv({ ALLOWED_ORIGINS: "http://localhost:5173, https://Me.github.io/ ,*,null" });
  assert.deepEqual(cfg.origins, ["http://localhost:5173", "https://me.github.io"]);
  assert.equal(checkOrigin("https://me.github.io", cfg), "allowed");
  assert.equal(checkOrigin("https://evil.example", cfg), "denied");
  assert.equal(checkOrigin(null, cfg), "none");
  assert.equal(checkOrigin("null", cfg), "denied");
  const withFile = corsConfigFromEnv({ ALLOWED_ORIGINS: "", ALLOW_FILE_ORIGIN: "true" });
  assert.equal(checkOrigin("null", withFile), "allowed");
  assert.equal(corsHeaders("null", withFile)["Access-Control-Allow-Origin"], "null");
  const denied = corsHeaders("https://evil.example", cfg);
  assert.equal(denied["Access-Control-Allow-Origin"], undefined);
  assert.equal(denied["Vary"], "Origin");
  assert.match(corsHeaders("http://localhost:5173", cfg)["Access-Control-Allow-Headers"], /x-client-info/);
});

// ------------------------------------------------------------------------------- v2: switches, recipients, cap

test("live switches: safest defaults; only real booleans in settings.caps change them", () => {
  assert.deepEqual(readSwitches(null), { send_enabled: false, send_to_self: true, submit_enabled: false });
  assert.deepEqual(readSwitches({}), SAFE_SWITCHES);
  assert.deepEqual(readSwitches({ send_enabled: "yes", send_to_self: 0, submit_enabled: null }), SAFE_SWITCHES);
  assert.deepEqual(readSwitches({ send_enabled: true, send_to_self: false }),
    { send_enabled: true, send_to_self: false, submit_enabled: false });
  assert.deepEqual(readSwitches([true]), SAFE_SWITCHES);
  assert.equal(testSubject("ana@acme.example", "Idea for Acme"), "[TEST → ana@acme.example] Idea for Acme");
});

test("recipient rule mirrors recipients.email_ok", () => {
  const none = new Set<string>();
  assert.deepEqual(emailOk(null, "", none, null), [false, "no recipient address"]);
  assert.deepEqual(emailOk(null, "Me <ME@example.com>", none, "me@example.com"), [true, "owner's own address"]);
  assert.deepEqual(emailOk(null, "hr@acme.example", new Set(["hr@acme.example"]), null),
    [true, "this person emailed the owner"]);
  assert.deepEqual(emailOk(null, "hr@acme.example", none, null), [false, "no contact row for this address"]);
  const c = (over: Record<string, unknown>) => ({ email: "ana@acme.example", ...over });
  assert.equal(emailOk(c({ email_status: "verified" }), "Ana <ana@acme.example>", none, null)[0], true);
  assert.equal(emailOk(c({ email: "x@acme.example", email_status: "verified" }), "ana@acme.example", none, null)[1],
    "address differs from the contact's email");
  assert.deepEqual(emailOk(c({ email_status: "risky", source: "manual" }), "ana@acme.example", none, null),
    [false, "email is risky (never emailed)"]);
  assert.deepEqual(emailOk(c({ email_status: "invalid" }), "ana@acme.example", none, null),
    [false, "email is invalid (never emailed)"]);
  for (const source of ["team_page", "connections_csv", "owner", "manual", "reply"]) {
    assert.deepEqual(emailOk(c({ email_status: "unknown", source }), "ana@acme.example", none, null),
      [true, "address from a proven source"]);
  }
  assert.equal(emailOk(c({ email_status: null, email_source: "reply" }), "ana@acme.example", none, null)[0], true);
  assert.deepEqual(emailOk(c({ email_status: "unknown", source: "search" }), "ana@acme.example", none, null),
    [false, "email not verified"]);
  assert.equal(bareAddress("  Priya <Priya@Northwind.example> "), "priya@northwind.example");
});
