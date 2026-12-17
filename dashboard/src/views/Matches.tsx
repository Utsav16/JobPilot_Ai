// Matches: every scored posting in a sortable, filterable table, with reasons, Pursue / Skip and the posting link.
import { useMemo, useState } from 'react';
import { matchItems, type MatchItem } from '../lib/derive';
import { asStringArray, isRecord, label, num } from '../lib/safe';
import { daysSince, fmtDay } from '../lib/time';
import { ELIGIBILITY, FAMILY } from '../lib/types';
import { useApp } from '../store';
import { Badge, Empty, ExtLink, fmtScore } from '../ui/common';

type SortKey = 'score' | 'title' | 'company' | 'family' | 'eligibility' | 'fresh';
const FRESH = [{ v: 'any', l: 'Any age' }, { v: '7', l: 'Posted ≤ 7 days' }, { v: '14', l: 'Posted ≤ 14 days' }, { v: '30', l: 'Posted ≤ 30 days' }];
const DECISION = [{ v: 'all', l: 'All decisions' }, { v: 'undecided', l: 'Undecided' }, { v: 'pursue', l: 'Pursuing' }, { v: 'skip', l: 'Skipped' }];

const ELIG_TONE: Record<string, 'good' | 'warn' | 'bad' | 'neutral'> = { india_ok: 'good', global: 'good', apac: 'good', unclear: 'warn', us_only: 'bad', eu_only: 'bad', onsite_other: 'bad' };

export function MatchesView() {
  const { db, ix, eff, now, tz } = useApp();
  const [elig, setElig] = useState('all');
  const [family, setFamily] = useState('all');
  const [minScore, setMinScore] = useState('');
  const [fresh, setFresh] = useState('any');
  const [decision, setDecision] = useState('all');
  const [q, setQ] = useState('');
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: 'score', desc: true });

  const all = useMemo(() => matchItems(db, ix), [db, ix]);
  const ageOf = (m: MatchItem) => daysSince(m.job.posted_at ?? m.job.first_seen_at, now, tz);
  const rows = useMemo(() => {
    const min = num(minScore);
    const needle = q.trim().toLowerCase();
    const out = all.filter((m) => {
      if (elig !== 'all' && m.job.eligibility !== elig) return false;
      if (family !== 'all' && m.job.family !== family) return false;
      if (min !== null && (num(m.match.score) ?? 0) < min) return false;
      if (fresh !== 'any') {
        const age = ageOf(m);
        if (age === null || age > Number(fresh)) return false;
      }
      if (decision === 'undecided' && m.match.decided) return false;
      if ((decision === 'pursue' || decision === 'skip') && m.match.decided !== decision) return false;
      if (needle && !`${m.job.title} ${m.company?.name ?? m.job.company_name} ${asStringArray(m.match.reasons).join(' ')}`.toLowerCase().includes(needle)) return false;
      return true;
    });
    const val = (m: MatchItem): string | number => {
      switch (sort.key) {
        case 'score': return num(m.match.score) ?? -1;
        case 'title': return m.job.title.toLowerCase();
        case 'company': return (m.company?.name ?? m.job.company_name).toLowerCase();
        case 'family': return m.job.family ?? '';
        case 'eligibility': return ELIGIBILITY.indexOf(m.job.eligibility);
        case 'fresh': return ageOf(m) ?? 9999;
      }
    };
    return out.sort((a, b) => {
      const va = val(a), vb = val(b);
      const c = typeof va === 'number' && typeof vb === 'number' ? va - vb : String(va).localeCompare(String(vb));
      return (sort.desc ? -c : c) || (num(b.match.score) ?? 0) - (num(a.match.score) ?? 0);
    });
  }, [all, elig, family, minScore, fresh, decision, q, sort, now, tz]);

  const header = (key: SortKey, text: string, numeric = false) => {
    const on = sort.key === key;
    return (
      <th scope="col" aria-sort={on ? (sort.desc ? 'descending' : 'ascending') : 'none'} className={numeric ? 'num' : undefined}>
        <button type="button" className="th-button" onClick={() => setSort({ key, desc: on ? !sort.desc : key === 'score' })}>
          {text}<span className="sort-mark" aria-hidden="true">{on ? (sort.desc ? '▼' : '▲') : ''}</span>
        </button>
      </th>
    );
  };
  const reset = () => { setElig('all'); setFamily('all'); setMinScore(''); setFresh('any'); setDecision('all'); setQ(''); };

  return (
    <section className="section" aria-labelledby="matches-h">
      <div className="section-head">
        <h1 id="matches-h">Matches <span className="count">{all.length}</span></h1>
      </div>
      <div className="filters" role="search" aria-label="Filter matches">
        <label className="field-inline"><span className="sr-only">Search</span>
          <input type="search" placeholder="Search role, company, reason" value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
        <select aria-label="Eligibility" value={elig} onChange={(e) => setElig(e.target.value)}>
          <option value="all">All eligibility</option>
          {ELIGIBILITY.map((v) => <option key={v} value={v}>{label(v)}</option>)}
        </select>
        <select aria-label="Job family" value={family} onChange={(e) => setFamily(e.target.value)}>
          <option value="all">All families</option>
          {FAMILY.map((v) => <option key={v} value={v}>{label(v)}</option>)}
        </select>
        <label className="field-inline">
          <span>Min score</span>
          <input type="number" min={0} max={100} step={1} inputMode="numeric" className="input-narrow" placeholder={String(eff.prefs.min_score)} value={minScore} onChange={(e) => setMinScore(e.target.value)} />
        </label>
        <select aria-label="Freshness" value={fresh} onChange={(e) => setFresh(e.target.value)}>
          {FRESH.map((f) => <option key={f.v} value={f.v}>{f.l}</option>)}
        </select>
        <select aria-label="Decision" value={decision} onChange={(e) => setDecision(e.target.value)}>
          {DECISION.map((d) => <option key={d.v} value={d.v}>{d.l}</option>)}
        </select>
        <button type="button" className="btn btn-ghost btn-sm" onClick={reset}>Clear</button>
        <span className="meta filters-count">Showing {rows.length} of {all.length}</span>
      </div>
      {rows.length === 0 ? <Empty>No matches for these filters.</Empty> : (
        <div className="table-wrap card">
          <table className="table matches-table">
            <thead>
              <tr>
                {header('score', 'Score', true)}
                {header('title', 'Role')}
                {header('company', 'Company')}
                {header('family', 'Family')}
                {header('eligibility', 'Eligibility')}
                {header('fresh', 'Posted', true)}
                <th scope="col">Decision</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((m) => <MatchRow key={m.match.job_id} m={m} age={ageOf(m)} freshDays={eff.prefs.fresh_days} />)}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function MatchRow({ m, age, freshDays }: { m: MatchItem; age: number | null; freshDays: number }) {
  const { actions, busy, nav, now, tz } = useApp();
  const isBusy = busy.has(`match:${m.match.job_id}`);
  const score = num(m.match.score);
  const reasons = asStringArray(m.match.reasons);
  const comps = isRecord(m.match.components) ? Object.entries(m.match.components).filter(([k, v]) => k !== 'eligibility' && num(v) !== null) : [];
  return (
    <tr data-job-id={m.job.id}>
      <td className="num">
        <div className="score-cell">
          <span className="score-num">{fmtScore(score)}</span>
          <span className="meter" aria-hidden="true"><span className="meter-fill" style={{ width: `${Math.max(0, Math.min(100, score ?? 0))}%` }} /></span>
        </div>
      </td>
      <td>
        <p className="cell-title">{m.job.title}</p>
        <p className="meta"><ExtLink href={m.job.url}>Open posting</ExtLink>{m.job.location_text ? ` · ${m.job.location_text}` : ''}</p>
        {reasons.length > 0 && <ul className="reasons">{reasons.slice(0, 4).map((r, i) => <li key={i}>{r}</li>)}</ul>}
        {comps.length > 0 && (
          <p className="meta comps" title="Score components (0 to 1)">{comps.map(([k, v]) => `${label(k)} ${(num(v) ?? 0).toFixed(1)}`).join(' · ')}</p>
        )}
      </td>
      <td>
        {m.company ? <button type="button" className="link-button" onClick={() => nav('company', m.company!.id)}>{m.company.name}</button> : m.job.company_name}
        {m.company?.stage && <p className="meta">{label(m.company.stage)}</p>}
      </td>
      <td>{label(m.job.family) || '—'}</td>
      <td>
        <Badge tone={ELIG_TONE[m.job.eligibility] ?? 'neutral'}>{label(m.job.eligibility)}</Badge>
        {m.job.eligibility_reason && <p className="meta">{m.job.eligibility_reason}</p>}
      </td>
      <td className="num">
        <span title={m.job.posted_at ? `Posted ${fmtDay(m.job.posted_at, tz, now)}` : `First seen ${fmtDay(m.job.first_seen_at, tz, now)}`}>{age === null ? '—' : `${age} d`}</span>
        {age !== null && age > freshDays && <p className="meta">older than {freshDays} d</p>}
      </td>
      <td>
        {m.match.decided ? (
          <div className="decided">
            <Badge tone={m.match.decided === 'pursue' ? 'good' : 'neutral'}>{m.match.decided === 'pursue' ? 'Pursuing' : 'Skipped'}</Badge>
            <button type="button" className="btn btn-ghost btn-sm" disabled={isBusy} onClick={() => actions.decideMatch(m.match, m.job, m.match.decided === 'pursue' ? 'skip' : 'pursue')}>
              {m.match.decided === 'pursue' ? 'Skip' : 'Pursue'}
            </button>
          </div>
        ) : (
          <div className="row nowrap">
            <button type="button" className="btn btn-primary btn-sm" data-action="pursue" disabled={isBusy} onClick={() => actions.decideMatch(m.match, m.job, 'pursue')}>Pursue</button>
            <button type="button" className="btn btn-ghost btn-sm" data-action="skip-match" disabled={isBusy} onClick={() => actions.decideMatch(m.match, m.job, 'skip')}>Skip</button>
          </div>
        )}
      </td>
    </tr>
  );
}
