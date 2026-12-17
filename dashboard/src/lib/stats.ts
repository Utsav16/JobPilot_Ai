// Stats: funnel, reply rates with Wilson 95% intervals, LLM cost per day, emails sent per day.
import type { Db, Outreach } from './types';
import { FUNNEL_STAGES, STAGE_LABEL, companyStage, isHumanReply, type Index, type Stage } from './derive';
import { addDays, dayKey, dayRange, parseTime } from './time';
import { label, num } from './safe';

export const Z95 = 1.959963984540054;

export interface Interval { p: number; lo: number; hi: number }

/** Wilson score interval for k successes in n trials. null when n = 0 (no data, no estimate). */
export function wilson(k: number, n: number, z = Z95): Interval | null {
  if (!Number.isFinite(k) || !Number.isFinite(n) || n <= 0 || k < 0 || k > n) return null;
  const p = k / n;
  const z2 = z * z;
  const denom = 1 + z2 / n;
  const centre = (p + z2 / (2 * n)) / denom;
  const half = (z * Math.sqrt((p * (1 - p)) / n + z2 / (4 * n * n))) / denom;
  // Exact at the edges (floating point would give 0.9999999999999999): k = 0 → lo = 0, k = n → hi = 1.
  return { p, lo: k === 0 ? 0 : Math.max(0, centre - half), hi: k === n ? 1 : Math.min(1, centre + half) };
}

/** Range filter: the last `days` calendar days including today, or everything (null). */
export function rangeStart(now: Date, tz: string, days: number | null): string | null {
  return days === null ? null : addDays(dayKey(now, tz), -(days - 1));
}

function inRange(iso: string | null | undefined, start: string | null, end: string, tz: string): boolean {
  const k = dayKey(iso, tz);
  if (!k) return false;
  return (start === null || k >= start) && k <= end;
}

// ------------------------------------------------------------------ funnel

export interface FunnelRow { stage: Stage; label: string; count: number; ofFirst: number | null; ofPrev: number | null }

/** Companies first seen in the range (cohort), counted by the furthest stage they reached. */
export function funnel(db: Db, ix: Index, now: Date, tz: string, days: number | null): FunnelRow[] {
  const start = rangeStart(now, tz, days);
  const end = dayKey(now, tz);
  const reached: number[] = [];
  for (const c of db.companies) {
    const jobs = ix.jobsByCompany.get(c.id) ?? [];
    const first = jobs.map((j) => j.first_seen_at).sort()[0] ?? c.created_at;
    if (!inRange(first, start, end, tz)) continue;
    reached.push(companyStage(c.id, ix, tz).reached);
  }
  const counts = FUNNEL_STAGES.map((_, i) => reached.filter((r) => r >= i).length);
  return FUNNEL_STAGES.map((stage, i) => ({
    stage,
    label: STAGE_LABEL[stage],
    count: counts[i],
    ofFirst: counts[0] ? counts[i] / counts[0] : null,
    ofPrev: i === 0 ? null : counts[i - 1] ? counts[i] / counts[i - 1] : null,
  }));
}

// ------------------------------------------------------------------ reply rates

export interface RateRow { key: string; label: string; n: number; k: number; ci: Interval | null }
export interface ReplyRates { overall: RateRow; byTemplate: RateRow[]; byHook: RateRow[] }

/** Did this first email get a human reply (in its thread, linked to it or to a follow-up in its thread)? */
export function gotReply(o: Outreach, db: Db): boolean {
  const thread = o.gmail_thread_id;
  const threadIds = new Set<number>([o.id]);
  if (thread) for (const x of db.outreach) if (x.gmail_thread_id === thread) threadIds.add(x.id);
  const sentAt = o.sent_at ?? '';
  return db.messages.some((m) => {
    if (!isHumanReply(m)) return false;
    if (m.outreach_id !== null && threadIds.has(m.outreach_id)) return true;
    if (thread && m.gmail_thread_id === thread) return true;
    return m.outreach_id === null && !m.gmail_thread_id && m.company_id !== null && m.company_id === o.company_id && (m.received_at ?? '') >= sentAt;
  });
}

function rateRows(units: { key: string; replied: boolean }[]): RateRow[] {
  const groups = new Map<string, { n: number; k: number }>();
  for (const u of units) {
    const g = groups.get(u.key) ?? { n: 0, k: 0 };
    g.n++;
    if (u.replied) g.k++;
    groups.set(u.key, g);
  }
  return [...groups.entries()]
    .map(([key, g]) => ({ key, label: key === '(none)' ? 'Not recorded' : label(key), n: g.n, k: g.k, ci: wilson(g.k, g.n) }))
    .sort((a, b) => b.n - a.n || a.label.localeCompare(b.label));
}

/** Unit = a first email (kind initial) sent in the range. */
export function replyRates(db: Db, now: Date, tz: string, days: number | null): ReplyRates {
  const start = rangeStart(now, tz, days);
  const end = dayKey(now, tz);
  const units = db.outreach
    .filter((o) => o.status === 'sent' && o.kind === 'initial' && inRange(o.sent_at, start, end, tz))
    .map((o) => ({ o, replied: gotReply(o, db) }));
  const k = units.filter((u) => u.replied).length;
  return {
    overall: { key: 'all', label: 'All first emails', n: units.length, k, ci: wilson(k, units.length) },
    byTemplate: rateRows(units.map((u) => ({ key: u.o.template_id || '(none)', replied: u.replied }))),
    byHook: rateRows(units.map((u) => ({ key: u.o.hook || '(none)', replied: u.replied }))),
  };
}

// ------------------------------------------------------------------ per day

export interface DayValue { key: string; value: number; count: number }

function days(now: Date, tz: string, n: number | null, firstIso: (string | null | undefined)[]): string[] {
  const end = dayKey(now, tz);
  if (n !== null) return dayRange(end, n);
  const first = firstIso.map((s) => dayKey(s, tz)).filter(Boolean).sort()[0] ?? end;
  const span = Math.min(180, Math.max(7, Math.round((Date.parse(end) - Date.parse(first)) / 86400000) + 1));
  return dayRange(end, span);
}

export function costPerDay(db: Db, now: Date, tz: string, n: number | null): DayValue[] {
  const keys = days(now, tz, n, db.ai_runs.map((r) => r.created_at));
  const map = new Map(keys.map((k) => [k, { key: k, value: 0, count: 0 }]));
  for (const r of db.ai_runs) {
    const d = map.get(dayKey(r.created_at, tz));
    if (!d) continue;
    d.value += num(r.cost_usd) ?? 0;
    d.count++;
  }
  return keys.map((k) => ({ ...map.get(k)!, value: Math.round(map.get(k)!.value * 1e6) / 1e6 }));
}

export function sentPerDay(db: Db, now: Date, tz: string, n: number | null): DayValue[] {
  const sent = db.outreach.filter((o) => o.status === 'sent' && parseTime(o.sent_at) !== null);
  const keys = days(now, tz, n, sent.map((o) => o.sent_at));
  const map = new Map(keys.map((k) => [k, { key: k, value: 0, count: 0 }]));
  for (const o of sent) {
    const d = map.get(dayKey(o.sent_at, tz));
    if (d) { d.value++; d.count++; }
  }
  return keys.map((k) => map.get(k)!);
}

// ------------------------------------------------------------------ axes

/** Round axis maximum and evenly spaced ticks (1, 2, 2.5, 5 × 10^k steps). */
export function niceTicks(maxValue: number, target = 4): { top: number; ticks: number[] } {
  const max = Number.isFinite(maxValue) && maxValue > 0 ? maxValue : 1;
  const rough = max / target;
  const pow = Math.pow(10, Math.floor(Math.log10(rough)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * pow).find((s) => s >= rough) ?? 10 * pow;
  const top = Math.round(Math.ceil(max / step - 1e-9) * step * 1e6) / 1e6; // no 0.6000000000000001
  const ticks: number[] = [];
  for (let v = 0; v <= top + step / 2; v += step) ticks.push(Math.round(v * 1e6) / 1e6);
  return { top, ticks };
}

// ------------------------------------------------------------------ bandit arms

export interface ArmRow { arm: string; group: string; name: string; alpha: number; beta: number; mean: number | null; n: number }

export function armRows(db: Db): ArmRow[] {
  return db.bandit_arms
    .map((a) => {
      const alpha = num(a.alpha) ?? 1;
      const beta = num(a.beta) ?? 1;
      const [group, ...rest] = String(a.arm).split(':');
      return {
        arm: a.arm, group: rest.length ? label(group) : 'Arm', name: rest.length ? label(rest.join(':')) : label(a.arm),
        alpha, beta, mean: alpha + beta > 0 ? alpha / (alpha + beta) : null, n: Math.max(0, Math.round(alpha + beta - 2)),
      };
    })
    .sort((a, b) => a.group.localeCompare(b.group) || (b.mean ?? 0) - (a.mean ?? 0));
}
