// Dates are stored as ISO-8601 UTC strings. Days, "today" and quiet hours are read in the owner's time zone
// (settings.quiet_hours.tz, default Asia/Kolkata).
import type { QuietHours } from './types';

export const DEFAULT_TZ = 'Asia/Kolkata';
const DAY_MS = 86400000;

export function parseTime(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (value instanceof Date) return Number.isFinite(value.getTime()) ? value.getTime() : null;
  if (typeof value !== 'string' || !value) return null;
  const t = Date.parse(value);
  return Number.isFinite(t) ? t : null;
}

export function validTz(tz: unknown): tz is string {
  if (typeof tz !== 'string' || !tz.trim()) return false;
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

function safeTz(tz: string | undefined): string {
  return tz && validTz(tz) ? tz : DEFAULT_TZ;
}

const fmtCache = new Map<string, Intl.DateTimeFormat>();
function fmt(tz: string, opts: Intl.DateTimeFormatOptions, locale = 'en-GB'): Intl.DateTimeFormat {
  const key = locale + '|' + tz + '|' + JSON.stringify(opts);
  let f = fmtCache.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat(locale, { ...opts, timeZone: tz });
    fmtCache.set(key, f);
  }
  return f;
}

function parts(t: number, tz: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of fmt(tz, { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(t)) {
    out[p.type] = p.value;
  }
  return out;
}

/** 'YYYY-MM-DD' of an instant in a time zone. Returns '' for invalid input. */
export function dayKey(value: unknown, tz?: string): string {
  const t = parseTime(value);
  if (t === null) return '';
  const p = parts(t, safeTz(tz));
  return `${p.year}-${p.month}-${p.day}`;
}

/** 'HH:MM' (24-hour) wall-clock time of an instant in a time zone. */
export function localHM(value: unknown, tz?: string): string {
  const t = parseTime(value);
  if (t === null) return '';
  const p = parts(t, safeTz(tz));
  return `${p.hour === '24' ? '00' : p.hour}:${p.minute}`;
}

export function addDays(key: string, n: number): string {
  const [y, m, d] = key.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d) + n * DAY_MS).toISOString().slice(0, 10);
}

/** n consecutive day keys ending at (and including) endKey. */
export function dayRange(endKey: string, n: number): string[] {
  const out: string[] = [];
  for (let i = n - 1; i >= 0; i--) out.push(addDays(endKey, -i));
  return out;
}

/** Whole days from day key a to day key b (b - a). */
export function dayDiff(a: string, b: string): number {
  const ta = Date.parse(a + 'T00:00:00Z');
  const tb = Date.parse(b + 'T00:00:00Z');
  if (!Number.isFinite(ta) || !Number.isFinite(tb)) return 0;
  return Math.round((tb - ta) / DAY_MS);
}

export const HM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;

/** True when `now` falls inside quiet hours (start inclusive, end exclusive; may wrap past midnight). */
export function isQuietHours(now: Date | number, qh: QuietHours | null | undefined): boolean {
  if (!qh || !HM_RE.test(qh.start) || !HM_RE.test(qh.end) || qh.start === qh.end) return false;
  const hm = localHM(typeof now === 'number' ? new Date(now) : now, qh.tz);
  if (!hm) return false;
  return qh.start < qh.end ? hm >= qh.start && hm < qh.end : hm >= qh.start || hm < qh.end;
}

/** "16 Dec" (or "16 Dec 2025" outside the current year). */
export function fmtDay(value: unknown, tz?: string, now?: Date): string {
  const t = parseTime(value);
  if (t === null) return '—';
  const z = safeTz(tz);
  const sameYear = !now || dayKey(t, z).slice(0, 4) === dayKey(now, z).slice(0, 4);
  return fmt(z, sameYear ? { day: 'numeric', month: 'short' } : { day: 'numeric', month: 'short', year: 'numeric' }).format(t);
}

/** "16 Dec, 11:00" */
export function fmtDateTime(value: unknown, tz?: string, now?: Date): string {
  const t = parseTime(value);
  if (t === null) return '—';
  return `${fmtDay(t, tz, now)}, ${localHM(t, tz)}`;
}

/** Day-key label: '2026-12-16' → "16 Dec". */
export function fmtDayKey(key: string): string {
  const t = Date.parse(key + 'T12:00:00Z');
  if (!Number.isFinite(t)) return '—';
  return fmt('UTC', { day: 'numeric', month: 'short' }).format(t);
}

export function fmtWeekday(value: unknown, tz?: string): string {
  const t = parseTime(value);
  if (t === null) return '';
  return fmt(safeTz(tz), { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }).format(t);
}

/** "today", "yesterday", "3 days ago", "in 2 days" — by calendar day in the time zone. */
export function relDay(value: unknown, now: Date, tz?: string): string {
  const k = dayKey(value, tz);
  if (!k) return '—';
  const d = dayDiff(dayKey(now, tz), k);
  if (d === 0) return 'today';
  if (d === -1) return 'yesterday';
  if (d === 1) return 'tomorrow';
  return d < 0 ? `${-d} days ago` : `in ${d} days`;
}

/** Whole days since an instant (by calendar day), or null. */
export function daysSince(value: unknown, now: Date, tz?: string): number | null {
  const k = dayKey(value, tz);
  if (!k) return null;
  return dayDiff(k, dayKey(now, tz));
}
