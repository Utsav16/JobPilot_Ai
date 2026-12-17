// What a sender may send right now. The demo's fake sender uses this; the Today view uses it to preview the
// cap and quiet hours before invoking the real `send-approved` Edge Function, which applies the same rules itself
// (supabase/functions/send-approved/README.md) — the reasons below use its wording.
// Rules (CONTRACTS §9, §15, §22): only `approved` rows with channel `email`; only to verified recipients or people who
// emailed the owner; at most `daily_send_cap` per local day in the owner's time zone; nothing during quiet hours;
// nothing before a row's scheduled_for. (The live switches of §12 guard real senders only; fakes ignore them.)
import type { SendOutcome } from './adapter';
import type { Db, Outreach } from './types';
import { inboundAddresses, recipientCheck } from './recipients';
import { effectiveSettings } from './settings';
import { dayKey, isQuietHours, parseTime } from './time';

/** Both senders (Edge Function and `jobpilot send`) deliver only channel 'email'. Referral asks, applications and
 *  LinkedIn messages are sent by the owner by hand. */
export const SENDABLE_CHANNELS = ['email'];

export function isSendable(o: Pick<Outreach, 'channel' | 'to_email'>): boolean {
  return SENDABLE_CHANNELS.includes(o.channel) && typeof o.to_email === 'string' && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(o.to_email);
}

export function sentToday(db: Pick<Db, 'outreach'>, now: Date, tz: string): number {
  const today = dayKey(now, tz);
  return db.outreach.filter((o) => o.status === 'sent' && dayKey(o.sent_at, tz) === today).length;
}

export interface SendPlan {
  quiet: boolean;
  cap: number;
  sentToday: number;
  remaining: number;
  send: Outreach[];
  skipped: SendOutcome[];
}

function due(o: Outreach, now: Date): boolean {
  const t = parseTime(o.scheduled_for);
  return t === null || t <= now.getTime();
}

export const NOT_APPROVED = 'not an approved email outreach row';

export function planSend(db: Pick<Db, 'outreach' | 'settings'> & Partial<Pick<Db, 'contacts' | 'messages'>>, now: Date, requestedIds?: number[]): SendPlan {
  const eff = effectiveSettings(db.settings[0]);
  const quiet = isQuietHours(now, eff.quiet);
  const done = sentToday(db, now, eff.tz);
  const remaining = Math.max(0, eff.cap - done);
  const skipped: SendOutcome[] = [];
  const approved = db.outreach.filter((o) => o.status === 'approved' && o.channel === 'email');
  let rows: Outreach[];
  if (requestedIds && requestedIds.length) {
    const wanted = new Set(requestedIds);
    rows = approved.filter((o) => wanted.has(o.id));
    const found = new Set(rows.map((o) => o.id));
    for (const id of new Set(requestedIds)) if (!found.has(id)) skipped.push({ id, reason: NOT_APPROVED });
  } else {
    rows = approved;
  }
  rows = [...rows].sort((a, b) => (a.scheduled_for ?? a.updated_at ?? '').localeCompare(b.scheduled_for ?? b.updated_at ?? '') || a.id - b.id);

  if (quiet) {
    for (const o of rows) skipped.push({ id: o.id, reason: `quiet hours (${eff.quiet.start}–${eff.quiet.end} ${eff.quiet.tz})` });
    return { quiet, cap: eff.cap, sentToday: done, remaining, send: [], skipped };
  }
  const send: Outreach[] = [];
  const people = { contacts: db.contacts ?? [], messages: db.messages ?? [] };
  const inbound = inboundAddresses(people);
  for (const o of rows) {
    const who = recipientCheck(people, o, inbound);
    if (!who.ok) skipped.push({ id: o.id, reason: `recipient not allowed (${who.reason})` });
    else if (!due(o, now)) skipped.push({ id: o.id, reason: `scheduled for ${o.scheduled_for}` });
    else if (send.length >= remaining) skipped.push({ id: o.id, reason: `daily cap reached (${done + send.length}/${eff.cap} sent today)` });
    else send.push(o);
  }
  return { quiet, cap: eff.cap, sentToday: done, remaining, send, skipped };
}

/** One line for the UI from a send result. */
export function describeSend(r: { sent: number; skipped: SendOutcome[]; failed: SendOutcome[]; quiet_hours: boolean | null }): string {
  const parts: string[] = [];
  if (r.sent > 0) parts.push(`Sent ${r.sent}.`);
  else if (r.quiet_hours) parts.push('Quiet hours: nothing sent.');
  else parts.push('Nothing sent.');
  if (r.skipped.length) parts.push(`${r.skipped.length} not sent (${[...new Set(r.skipped.map((s) => s.reason.replace(/ \(.*\)$/, '')))].join('; ')}).`);
  if (r.failed.length) parts.push(`${r.failed.length} failed (${r.failed.map((f) => f.reason).join('; ')}).`);
  return parts.join(' ');
}
