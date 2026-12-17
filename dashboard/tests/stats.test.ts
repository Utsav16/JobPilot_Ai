import { describe, expect, it } from 'vitest';
import { buildIndex } from '../src/lib/derive';
import { armRows, costPerDay, funnel, gotReply, niceTicks, replyRates, sentPerDay, wilson } from '../src/lib/stats';
import { SAMPLE_NOW, TZ, sampleDb } from './helpers';

describe('wilson', () => {
  it('matches known 95% intervals', () => {
    const a = wilson(5, 13)!;
    expect(a.p).toBeCloseTo(5 / 13, 10);
    expect(a.lo).toBeCloseTo(0.1771, 3);
    expect(a.hi).toBeCloseTo(0.6448, 3);
    const half = wilson(2, 4)!;
    expect(half.lo).toBeCloseTo(0.1500, 3);
    expect(half.hi).toBeCloseTo(0.8500, 3);
  });
  it('stays inside [0, 1] at the edges', () => {
    const zero = wilson(0, 10)!;
    expect(zero.lo).toBe(0);
    expect(zero.hi).toBeCloseTo(0.2775, 3);
    const all = wilson(10, 10)!;
    expect(all.lo).toBeCloseTo(0.7225, 3);
    expect(all.hi).toBe(1);
  });
  it('gives no estimate without data or with impossible counts', () => {
    expect(wilson(0, 0)).toBeNull();
    expect(wilson(3, 2)).toBeNull();
    expect(wilson(-1, 5)).toBeNull();
    expect(wilson(Number.NaN, 5)).toBeNull();
  });
  it('narrows as n grows', () => {
    const small = wilson(5, 10)!;
    const big = wilson(500, 1000)!;
    expect(big.hi - big.lo).toBeLessThan(small.hi - small.lo);
  });
});

describe('niceTicks', () => {
  it('rounds the axis to clean steps', () => {
    expect(niceTicks(0.97 * 1.12)).toEqual({ top: 1.5, ticks: [0, 0.5, 1, 1.5] });
    expect(niceTicks(0.42)).toEqual({ top: 0.6, ticks: [0, 0.2, 0.4, 0.6] });
    expect(niceTicks(13)).toEqual({ top: 15, ticks: [0, 5, 10, 15] });
    expect(niceTicks(0).top).toBeGreaterThan(0);
    expect(niceTicks(Number.NaN).ticks.every(Number.isFinite)).toBe(true);
  });
});

describe('funnel', () => {
  const db = sampleDb();
  const ix = buildIndex(db);
  it('counts companies by the furthest stage reached (all time)', () => {
    const f = funnel(db, ix, SAMPLE_NOW, TZ, null);
    expect(f.map((r) => [r.stage, r.count])).toEqual([
      ['found', 12], ['shortlisted', 10], ['pursuing', 9], ['contacted', 7], ['replied', 5], ['interview', 2], ['offer', 1],
    ]);
    for (let i = 1; i < f.length; i++) expect(f[i].count).toBeLessThanOrEqual(f[i - 1].count);
    expect(f[1].ofPrev).toBeCloseTo(10 / 12);
    expect(f[0].ofPrev).toBeNull();
  });
  it('uses a cohort of companies first found in the range', () => {
    const f = funnel(db, ix, SAMPLE_NOW, TZ, 7);
    expect(f[0].count).toBe(3); // Evalcraft, Kirana OS, Northwind Health AI
  });
});

describe('reply rates', () => {
  const db = sampleDb();
  it('counts first emails with a human reply in their thread (auto-replies do not count)', () => {
    const r = replyRates(db, SAMPLE_NOW, TZ, null);
    expect(r.overall.n).toBe(12);
    expect(r.overall.k).toBe(7);
    expect(r.overall.ci!.p).toBeCloseTo(7 / 12);
    const routekit = db.outreach.find((o) => o.id === 15)!; // only an out-of-office reply
    expect(gotReply(routekit, db)).toBe(false);
    const ledgerloop = db.outreach.find((o) => o.id === 5)!; // reply came to the follow-up in the same thread
    expect(gotReply(ledgerloop, db)).toBe(true);
  });
  it('splits by template and hook, each with an interval', () => {
    const r = replyRates(db, SAMPLE_NOW, TZ, null);
    const t = Object.fromEntries(r.byTemplate.map((x) => [x.key, [x.k, x.n]]));
    expect(t).toEqual({ artifact_first: [3, 5], problem_first: [1, 3], short_direct: [2, 3], referral_ask: [1, 1] });
    expect(r.byTemplate.reduce((s, x) => s + x.n, 0)).toBe(r.overall.n);
    expect(r.byHook.every((x) => x.ci && x.ci.lo <= x.ci.p && x.ci.p <= x.ci.hi)).toBe(true);
  });
  it('respects the date range', () => {
    const r = replyRates(db, SAMPLE_NOW, TZ, 30);
    expect([r.overall.k, r.overall.n]).toEqual([5, 10]);
    const today = replyRates(db, SAMPLE_NOW, TZ, 1).overall; // only o21 went out today, no reply yet
    expect([today.k, today.n]).toEqual([0, 1]);
    expect(today.ci!.lo).toBe(0);
  });
});

describe('per-day series', () => {
  const db = sampleDb();
  it('sums LLM cost per local day with zero days included', () => {
    const c = costPerDay(db, SAMPLE_NOW, TZ, 30);
    expect(c).toHaveLength(30);
    expect(c[29].key).toBe('2026-12-16');
    const total = db.ai_runs.reduce((s, r) => s + (r.cost_usd ?? 0), 0);
    expect(c.reduce((s, d) => s + d.value, 0)).toBeCloseTo(total, 4);
    const heavy = c.find((d) => d.key === '2026-12-05')!;
    expect(heavy.value).toBeGreaterThan(0.9);
    expect(heavy.value).toBeLessThanOrEqual(1);
    expect(c.every((d) => Number.isFinite(d.value))).toBe(true);
  });
  it('counts sent emails per local day', () => {
    const s = sentPerDay(db, SAMPLE_NOW, TZ, 30);
    expect(s).toHaveLength(30);
    expect(s[29].value).toBe(1); // o21, 08:20 IST today
    const inRange = db.outreach.filter((o) => o.status === 'sent' && o.sent_at! >= '2026-11-16T18:30:00Z').length;
    expect(s.reduce((a, d) => a + d.value, 0)).toBe(inRange);
  });
  it('"all time" spans from the first day with data', () => {
    const s = sentPerDay(db, SAMPLE_NOW, TZ, null);
    expect(s[0].key <= '2026-11-12').toBe(true);
  });
});

describe('bandit arms', () => {
  it('reads alpha/beta into posterior means', () => {
    const rows = armRows(sampleDb());
    const a = rows.find((r) => r.arm === 'hook:product_specific')!;
    expect(a.mean).toBeCloseTo(0.75);
    expect(a.n).toBe(2);
    expect(a.group).toBe('Hook');
  });
});
