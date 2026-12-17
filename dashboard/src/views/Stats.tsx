// Stats: one date-range filter scopes everything below it. Funnel, reply rate (overall + per template and hook,
// with Wilson 95% intervals), LLM cost per day against the cap, emails sent per day against the cap, bandit arms.
import { useMemo, useState } from 'react';
import { armRows, costPerDay, funnel, replyRates, sentPerDay, type RateRow } from '../lib/stats';
import { dayKey, fmtDayKey } from '../lib/time';
import { useApp } from '../store';
import { BarChart, ChartCard, ColumnChart, IntervalChart, type IntervalDatum } from '../ui/charts';
import { Empty, StatTile, fmtPct, fmtUsd } from '../ui/common';

const RANGES: { days: number | null; label: string }[] = [
  { days: 7, label: 'Last 7 days' }, { days: 14, label: 'Last 14 days' }, { days: 30, label: 'Last 30 days' },
  { days: 90, label: 'Last 90 days' }, { days: null, label: 'All time' },
];

function toIntervals(rows: RateRow[]): IntervalDatum[] {
  return rows.filter((r) => r.ci).map((r) => ({ key: r.key, label: r.label, n: r.n, k: r.k, p: r.ci!.p, lo: r.ci!.lo, hi: r.ci!.hi }));
}

function RateTable({ rows, first }: { rows: RateRow[]; first: string }) {
  return (
    <table className="table">
      <thead><tr><th scope="col">{first}</th><th scope="col" className="num">First emails</th><th scope="col" className="num">Replies</th><th scope="col" className="num">Reply rate</th><th scope="col" className="num">95% interval</th></tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.key}>
            <th scope="row">{r.label}</th><td className="num">{r.n}</td><td className="num">{r.k}</td>
            <td className="num">{fmtPct(r.ci?.p)}</td><td className="num">{r.ci ? `${fmtPct(r.ci.lo)}–${fmtPct(r.ci.hi)}` : '—'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function StatsView() {
  const { db, ix, eff, now, tz } = useApp();
  const [days, setDays] = useState<number | null>(30);
  const rangeLabel = RANGES.find((r) => r.days === days)?.label ?? 'All time';

  const f = useMemo(() => funnel(db, ix, now, tz, days), [db, ix, now, tz, days]);
  const rates = useMemo(() => replyRates(db, now, tz, days), [db, now, tz, days]);
  const cost = useMemo(() => costPerDay(db, now, tz, days), [db, now, tz, days]);
  const sent = useMemo(() => sentPerDay(db, now, tz, days), [db, now, tz, days]);
  const arms = useMemo(() => armRows(db), [db]);
  const start = cost[0]?.key ?? dayKey(now, tz);
  const inWindow = (iso: string) => { const k = dayKey(iso, tz); return k >= start && k <= dayKey(now, tz); };
  const interviews = db.events.filter((e) => e.type === 'interview' && inWindow(e.created_at)).length;
  const offers = db.events.filter((e) => e.type === 'offer' && inWindow(e.created_at)).length;
  const costTotal = cost.reduce((s, d) => s + d.value, 0);
  const sentTotal = sent.reduce((s, d) => s + d.value, 0);
  const daysOverCap = cost.filter((d) => d.value > eff.llmCap).length;
  const o = rates.overall;

  return (
    <section className="section stats" aria-labelledby="stats-h">
      <div className="section-head"><h1 id="stats-h">Stats</h1></div>
      <div className="filters" role="group" aria-label="Date range for every chart below">
        {RANGES.map((r) => (
          <button key={r.label} type="button" className={r.days === days ? 'btn btn-sm btn-selected' : 'btn btn-sm btn-ghost'} aria-pressed={r.days === days} onClick={() => setDays(r.days)}>
            {r.days === days && <span aria-hidden="true" className="check">✓</span>}{r.label}
          </button>
        ))}
        <span className="meta">{fmtDayKey(start)} – {fmtDayKey(dayKey(now, tz))}</span>
      </div>

      <div className="stats-top">
        <div className="card hero" aria-label="Reply rate on first emails">
          <p className="tile-label">Reply rate on first emails</p>
          <p className="hero-value">{o.ci ? fmtPct(o.ci.p) : '—'}</p>
          <p className="tile-sub">
            {o.ci ? `${o.k} of ${o.n} got a human reply · 95% interval ${fmtPct(o.ci.lo)}–${fmtPct(o.ci.hi)}` : 'No first emails were sent in this range.'}
          </p>
        </div>
        <div className="kpis kpis-compact">
          <StatTile label="Emails sent" value={sentTotal} sub={rangeLabel.toLowerCase()} />
          <StatTile label="Interviews logged" value={interviews} sub={rangeLabel.toLowerCase()} />
          <StatTile label="Offers" value={offers} sub={rangeLabel.toLowerCase()} />
          <StatTile label="LLM spend" value={fmtUsd(costTotal)} sub={daysOverCap ? `${daysOverCap} day${daysOverCap > 1 ? 's' : ''} over the cap` : 'no day over the cap'} />
        </div>
      </div>

      <div className="stats-grid">
        <ChartCard id="funnel" title="Funnel" subtitle="Companies first found in the range, by the furthest stage reached"
          table={(
            <table className="table">
              <thead><tr><th scope="col">Stage</th><th scope="col" className="num">Companies</th><th scope="col" className="num">Of found</th><th scope="col" className="num">Of previous stage</th></tr></thead>
              <tbody>{f.map((r) => <tr key={r.stage}><th scope="row">{r.label}</th><td className="num">{r.count}</td><td className="num">{fmtPct(r.ofFirst)}</td><td className="num">{fmtPct(r.ofPrev)}</td></tr>)}</tbody>
            </table>
          )}>
          {f[0].count === 0 ? <Empty>No companies were first found in this range.</Empty> : (
            <BarChart ariaLabel={`Funnel: ${f.map((r) => `${r.label} ${r.count}`).join(', ')}`} format={(v) => String(v)}
              data={f.map((r) => ({ key: r.stage, label: r.label, value: r.count, detail: r.ofPrev === null ? 'companies' : `${fmtPct(r.ofFirst)} of found · ${fmtPct(r.ofPrev)} of previous stage` }))} />
          )}
        </ChartCard>

        <ChartCard id="reply-template" title="Reply rate by template" subtitle="Dot = rate, line = Wilson 95% interval; dashed line = all first emails"
          table={<RateTable rows={rates.byTemplate} first="Template" />}>
          {toIntervals(rates.byTemplate).length === 0 ? <Empty>No first emails sent in this range.</Empty> : (
            <IntervalChart data={toIntervals(rates.byTemplate)} reference={o.ci ? { value: o.ci.p, name: 'All' } : undefined}
              ariaLabel={`Reply rate by template: ${rates.byTemplate.map((r) => `${r.label} ${fmtPct(r.ci?.p)} of ${r.n}`).join(', ')}`} />
          )}
        </ChartCard>

        <ChartCard id="reply-hook" title="Reply rate by hook" subtitle="Small groups give wide intervals: read the line, not just the dot"
          table={<RateTable rows={rates.byHook} first="Hook" />}>
          {toIntervals(rates.byHook).length === 0 ? <Empty>No first emails sent in this range.</Empty> : (
            <IntervalChart data={toIntervals(rates.byHook)} reference={o.ci ? { value: o.ci.p, name: 'All' } : undefined}
              ariaLabel={`Reply rate by hook: ${rates.byHook.map((r) => `${r.label} ${fmtPct(r.ci?.p)} of ${r.n}`).join(', ')}`} />
          )}
        </ChartCard>

        <ChartCard id="llm-cost" title="LLM cost per day" subtitle={`From ai_runs, in ${tz}. Cap ${fmtUsd(eff.llmCap)}/day${eff.llmCapFromRow ? '' : ' (config default; set caps.max_llm_cost_usd_per_day in config/settings.yaml)'}`}
          table={(
            <table className="table">
              <thead><tr><th scope="col">Day</th><th scope="col" className="num">Cost (USD)</th><th scope="col" className="num">Calls</th><th scope="col" className="num">Of cap</th></tr></thead>
              <tbody>{[...cost].reverse().map((d) => <tr key={d.key}><th scope="row">{fmtDayKey(d.key)}</th><td className="num">{fmtUsd(d.value, 3)}</td><td className="num">{d.count}</td><td className="num">{fmtPct(d.value / eff.llmCap)}</td></tr>)}</tbody>
            </table>
          )}>
          <ColumnChart data={cost.map((d) => ({ key: d.key, label: fmtDayKey(d.key), value: d.value, detail: `${d.count} call${d.count === 1 ? '' : 's'}` }))}
            format={(v) => fmtUsd(v)} axisFormat={(v) => (eff.llmCap * 1.12 >= 10 ? '$' + Math.round(v) : fmtUsd(v))}
            refLine={{ value: eff.llmCap, name: 'Daily cap' }} ariaLabel={`LLM cost per day, ${rangeLabel.toLowerCase()}: total ${fmtUsd(costTotal)}, cap ${fmtUsd(eff.llmCap)} per day`} />
        </ChartCard>

        <ChartCard id="sent-per-day" title="Emails sent per day" subtitle={`All kinds, in ${tz}. Current cap ${eff.cap}/day`}
          table={(
            <table className="table">
              <thead><tr><th scope="col">Day</th><th scope="col" className="num">Sent</th><th scope="col" className="num">Of cap</th></tr></thead>
              <tbody>{[...sent].reverse().map((d) => <tr key={d.key}><th scope="row">{fmtDayKey(d.key)}</th><td className="num">{d.value}</td><td className="num">{fmtPct(eff.cap ? d.value / eff.cap : null)}</td></tr>)}</tbody>
            </table>
          )}>
          <ColumnChart data={sent.map((d) => ({ key: d.key, label: fmtDayKey(d.key), value: d.value }))} format={(v) => String(Math.round(v))}
            axisFormat={(v) => String(v)} refLine={{ value: eff.cap, name: 'Daily cap' }}
            ariaLabel={`Emails sent per day, ${rangeLabel.toLowerCase()}: total ${sentTotal}, cap ${eff.cap} per day`} />
        </ChartCard>

        <section className="card" aria-labelledby="arms-h">
          <h3 id="arms-h" className="card-title">What the learner believes</h3>
          <p className="meta">Bandit arms (Beta posteriors): mean = α ÷ (α + β). Updated by <code>jobpilot learn</code>; not filtered by date.</p>
          {arms.length === 0 ? <Empty>No bandit arms yet.</Empty> : (
            <div className="table-wrap">
              <table className="table">
                <thead><tr><th scope="col">Group</th><th scope="col">Arm</th><th scope="col" className="num">α</th><th scope="col" className="num">β</th><th scope="col" className="num">Mean</th><th scope="col" className="num">Outcomes</th></tr></thead>
                <tbody>{arms.map((a) => <tr key={a.arm}><td>{a.group}</td><th scope="row">{a.name}</th><td className="num">{a.alpha}</td><td className="num">{a.beta}</td><td className="num">{fmtPct(a.mean)}</td><td className="num">{a.n}</td></tr>)}</tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </section>
  );
}
