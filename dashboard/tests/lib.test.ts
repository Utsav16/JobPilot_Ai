// Settings validation, safety helpers, time and quiet hours, keyword search helpers, dataset normalisation.
import { describe, expect, it } from 'vitest';
import { normalizeDataset } from '../src/lib/dataset';
import { highlightRuns, likePattern, searchTerms } from '../src/lib/search';
import { effectiveSettings, normaliseWeights, toForm, validateSettings, DEFAULT_WEIGHTS } from '../src/lib/settings';
import { label, safeUrl, toText } from '../src/lib/safe';
import { isSendable } from '../src/lib/sender';
import { dayKey, fmtDateTime, fmtDay, isQuietHours, localHM } from '../src/lib/time';
import type { SettingsRow } from '../src/lib/types';

describe('safeUrl', () => {
  it('allows only http(s)', () => {
    expect(safeUrl('https://queryline.example/docs')).toBe('https://queryline.example/docs');
    expect(safeUrl(' http://a.example ')).toBe('http://a.example/');
    for (const bad of ['javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,<b>', 'file:///C:/x', '/relative', '//evil.example', 'mailto:a@b.example', 'https://', '', null, 42, { url: 'https://x.example' }]) {
      expect(safeUrl(bad)).toBeNull();
    }
  });
});

describe('toText', () => {
  it('never produces [object Object], undefined or NaN', () => {
    expect(toText({ text: 'Built X', fact_id: 'f1' })).toBe('Built X');
    expect(toText({ a: 1, b: 'two', c: { deep: true } })).toBe('a: 1 · b: two');
    expect(toText([{ name: 'Lena' }, 'x', null, Number.NaN])).toBe('Lena; x');
    expect(toText(undefined)).toBe('');
    expect(toText(Number.POSITIVE_INFINITY)).toBe('');
    expect(toText(true)).toBe('yes');
    expect(label('india_ok')).toBe('India OK');
    expect(label('artifact_first')).toBe('Artifact first');
  });
});

describe('time', () => {
  it('reads days and times in the owner time zone', () => {
    expect(dayKey('2026-12-15T19:00:00Z', 'Asia/Kolkata')).toBe('2026-12-16'); // 00:30 IST
    expect(dayKey('2026-12-15T18:00:00Z', 'Asia/Kolkata')).toBe('2026-12-15'); // 23:30 IST
    expect(localHM('2026-12-16T05:30:00Z', 'Asia/Kolkata')).toBe('11:00');
    expect(localHM(Date.parse('2026-12-15T18:30:00Z'), 'Asia/Kolkata')).toBe('00:00');
    expect(dayKey('garbage', 'Asia/Kolkata')).toBe('');
    expect(dayKey('2026-12-16T05:30:00Z', 'Not/AZone')).toBe('2026-12-16'); // falls back to Asia/Kolkata
  });
  it('formats dates from strings, numbers and Dates alike', () => {
    const now = new Date('2026-12-16T05:30:00Z');
    expect(fmtDateTime('2026-12-15T03:30:00Z', 'Asia/Kolkata', now)).toBe('15 Dec, 09:00');
    expect(fmtDateTime(Date.parse('2026-12-15T03:30:00Z'), 'Asia/Kolkata', now)).toBe('15 Dec, 09:00');
    expect(fmtDay('2025-06-01T00:00:00Z', 'Asia/Kolkata', now)).toBe('1 Jun 2025');
    expect(fmtDay(null)).toBe('—');
  });
  it('detects quiet hours, including windows that wrap past midnight', () => {
    const qh = { start: '21:00', end: '08:00', tz: 'Asia/Kolkata' };
    expect(isQuietHours(new Date('2026-12-16T15:30:00Z'), qh)).toBe(true); // 21:00 IST, start inclusive
    expect(isQuietHours(new Date('2026-12-16T02:29:00Z'), qh)).toBe(true); // 07:59 IST
    expect(isQuietHours(new Date('2026-12-16T02:30:00Z'), qh)).toBe(false); // 08:00 IST, end exclusive
    expect(isQuietHours(new Date('2026-12-16T05:30:00Z'), qh)).toBe(false); // 11:00 IST
    const day = { start: '13:00', end: '14:00', tz: 'Asia/Kolkata' };
    expect(isQuietHours(new Date('2026-12-16T07:45:00Z'), day)).toBe(true); // 13:15 IST
    expect(isQuietHours(new Date('2026-12-16T09:00:00Z'), day)).toBe(false);
    expect(isQuietHours(new Date(), { start: 'bad', end: '08:00', tz: 'Asia/Kolkata' })).toBe(false);
  });
});

describe('settings', () => {
  const row: SettingsRow = {
    owner_id: 'u1', daily_send_cap: 12, quiet_hours: { start: '21:00', end: '08:00', tz: 'Asia/Kolkata' },
    scoring_weights: { ...DEFAULT_WEIGHTS, custom_weight: 0 }, preferences: { min_score: 60, families: ['fde'], extra_key: 'kept' }, updated_at: '2026-12-01T00:00:00Z',
  };
  it('fills defaults for a missing or malformed row', () => {
    const e = effectiveSettings(null);
    expect(e).toMatchObject({ cap: 12, tz: 'Asia/Kolkata', llmCap: 1, llmCapFromRow: false });
    expect(e.prefs.min_score).toBe(55);
    const bad = effectiveSettings({ ...row, daily_send_cap: 999, quiet_hours: { start: 'x', end: '08:00', tz: 'Nope/Zone' } as never, scoring_weights: { yoe: 'abc' } });
    expect(bad.cap).toBe(12);
    expect(bad.quiet).toEqual({ start: '21:00', end: '08:00', tz: 'Asia/Kolkata' });
    expect(bad.weights.yoe).toBe(0.2);
  });
  it('validates the form and keeps unknown JSON keys', () => {
    const form = toForm(effectiveSettings(row));
    const ok = validateSettings(form, row);
    expect(ok.ok).toBe(true);
    expect(ok.values!.preferences).toMatchObject({ extra_key: 'kept', min_score: 60, families: ['fde'] });
    expect(ok.values!.scoring_weights).toMatchObject({ custom_weight: 0, skills: 0.25 });
    expect(validateSettings({ ...form, daily_send_cap: '51' }, row).errors.daily_send_cap).toMatch(/between 0 and 50/);
    expect(validateSettings({ ...form, daily_send_cap: '2.5' }, row).errors.daily_send_cap).toMatch(/whole number/);
    expect(validateSettings({ ...form, qh_start: '25:00' }, row).errors.qh_start).toBeTruthy();
    expect(validateSettings({ ...form, qh_end: form.qh_start }, row).errors.qh_end).toMatch(/differ/);
    expect(validateSettings({ ...form, qh_tz: 'Mars/Olympus' }, row).errors.qh_tz).toBeTruthy();
    expect(validateSettings({ ...form, families: [] }, row).errors.families).toBeTruthy();
    expect(validateSettings({ ...form, weights: { ...form.weights, yoe: '0.5' } }, row).errors.weights).toMatch(/add up to 1.30/);
    expect(validateSettings({ ...form, min_score: '101' }, row).ok).toBe(false);
    expect(validateSettings({ ...form, notice_period_days: '' }, row).values!.preferences.notice_period_days).toBeNull();
  });
  it('rescales weights to exactly 1', () => {
    const w = normaliseWeights({ ...toForm(effectiveSettings(null)).weights, yoe: '0.5' });
    const sum = Object.values(w).reduce((s, v) => s + Number(v), 0);
    expect(Math.round(sum * 1000) / 1000).toBe(1);
  });
});

describe('search helpers', () => {
  it('extracts safe terms and escapes LIKE patterns', () => {
    expect(searchTerms('What is the schema drift in text-to-SQL?')).toEqual(['schema', 'drift', 'text-to-sql']);
    expect(searchTerms('100% _wild_ (card)')).toEqual(['100', 'wild', 'card']);
    expect(searchTerms('a b c d e f g h i j k l m n o')).toEqual([]);
    expect(likePattern('a_b%c')).toBe('%a\\_b\\%c%');
  });
  it('splits text into highlighted runs without HTML', () => {
    expect(highlightRuns('Schema drift, drift', ['drift'])).toEqual([
      { text: 'Schema ', hit: false }, { text: 'drift', hit: true }, { text: ', ', hit: false }, { text: 'drift', hit: true },
    ]);
  });
});

describe('dataset + sender helpers', () => {
  it('normalises SQLite-style exports', () => {
    const ds = normalizeDataset({ generated_at: 'not a date', tables: { outreach: [{ id: 1, checks: '{"ok": true}' }], chunks: [{ id: 1, embedding: [0.1, 0.2] }], bogus: [{}] } });
    expect(ds.tables.outreach![0].checks).toEqual({ ok: true });
    expect('embedding' in ds.tables.chunks![0]).toBe(false);
    expect(Number.isFinite(Date.parse(ds.generated_at))).toBe(true);
    expect(ds.owner_id).toBe('demo-owner');
    expect(() => normalizeDataset([])).toThrow();
  });
  it('treats only email rows with a real address as sendable', () => {
    expect(isSendable({ channel: 'email', to_email: 'a@b.example' })).toBe(true);
    expect(isSendable({ channel: 'email', to_email: 'sameer@brightdock' })).toBe(false);
    expect(isSendable({ channel: 'referral', to_email: 'a@b.example' })).toBe(false);
    expect(isSendable({ channel: 'linkedin_manual', to_email: null })).toBe(false);
  });
});
