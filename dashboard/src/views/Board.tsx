// Board: every opportunity by stage group (Found → Checked → Researched → Ready for you → Applied/contacted →
// Interviewing → Offer), with filters, the trust badge and the score on each card. Closed ones are folded away.
import { useMemo, useState } from 'react';
import { needsByOpp } from '../lib/nextup';
import { NO_FILTERS, board, type BoardFilters, type OppView } from '../lib/opportunities';
import { num } from '../lib/safe';
import { useApp } from '../store';
import { Badge, TrustBadge, cx } from '../ui/common';
import { useNextUp } from './NextUp';

const TRUST_OPTIONS: { v: BoardFilters['trust']; l: string }[] = [
  { v: 'all', l: 'Any trust' }, { v: 'verified', l: 'Looks real' }, { v: 'suspicious', l: 'Suspicious' }, { v: 'unknown', l: 'Unclear' },
  { v: 'scam', l: 'Scam' }, { v: 'none', l: 'Not checked yet' },
];

export function BoardView() {
  const { db, ix, vx, now, tz } = useApp();
  const [f, setF] = useState<BoardFilters>(NO_FILTERS);
  const [minScore, setMinScore] = useState('');
  const filters = useMemo(() => ({ ...f, minScore: num(minScore) }), [f, minScore]);
  const items = useNextUp();
  const needs = useMemo(() => needsByOpp(items), [items]);
  const b = useMemo(() => board(db, ix, vx, now, tz, filters, needs), [db, ix, vx, now, tz, filters, needs]);
  const filtered = b.shown !== b.total;

  return (
    <section className="section board-page" aria-labelledby="board-h">
      <div className="page-head">
        <h1 id="board-h">Board</h1>
        <p className="meta">Every job the agent is working on, by stage. {b.total} in total. <a href="#matches">All scored jobs</a> shows the ones not picked up yet.</p>
      </div>
      <div className="filters" role="search" aria-label="Filter the board">
        <label className="field-inline">
          <span className="sr-only">Search</span>
          <input type="search" placeholder="Company or role" value={f.text} onChange={(e) => setF({ ...f, text: e.target.value })} data-field="board-search" />
        </label>
        <label className="field-inline">
          <span className="sr-only">Trust</span>
          <select value={f.trust} onChange={(e) => setF({ ...f, trust: e.target.value as BoardFilters['trust'] })} data-field="board-trust">
            {TRUST_OPTIONS.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
          </select>
        </label>
        <label className="field-inline">
          <span>Score at least</span>
          <input type="number" min={0} max={100} className="input-narrow" value={minScore} onChange={(e) => setMinScore(e.target.value)} data-field="board-min-score" />
        </label>
        <label className="check-label">
          <input type="checkbox" checked={f.needsMe} onChange={(e) => setF({ ...f, needsMe: e.target.checked })} data-field="board-needs-me" />
          Needs me
        </label>
        {filtered && <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setF(NO_FILTERS); setMinScore(''); }}>Clear filters</button>}
        <span className="meta filters-count" aria-live="polite">{filtered ? `${b.shown} of ${b.total} shown` : ''}</span>
      </div>
      {b.total === 0 ? (
        <div className="card calm-empty">
          <p><strong>No opportunities yet.</strong> The agent creates one for each strong, eligible job it finds.</p>
          <p className="meta">Until then, the scored jobs are under <a href="#matches">All scored jobs</a>.</p>
        </div>
      ) : (
        <div className="board" data-role="board">
          {b.columns.map((col) => (
            <section key={col.group.id} className={cx('board-col', col.group.id === 'ready' && 'board-col-ready', col.cards.length === 0 && 'board-col-empty')} aria-labelledby={`col-${col.group.id}`} data-group={col.group.id}>
              <header className="board-col-head">
                <h2 id={`col-${col.group.id}`}>{col.group.label}</h2>
                <span className="count">{col.cards.length}</span>
              </header>
              <p className="board-col-hint">{col.group.hint}</p>
              {col.cards.length === 0 ? <p className="board-none">None</p> : (
                <ul className="board-cards">{col.cards.map((v) => <li key={v.opp.id}><OppCard v={v} /></li>)}</ul>
              )}
            </section>
          ))}
        </div>
      )}
      {b.closed.length > 0 && (
        <details className="card closed-list" data-role="closed">
          <summary><h2 className="inline-h">Closed and rejected</h2> <span className="count">{b.closed.length}</span></summary>
          <ul className="board-cards board-cards-row">{b.closed.map((v) => <li key={v.opp.id}><OppCard v={v} /></li>)}</ul>
        </details>
      )}
      <p className="meta board-legend">The number on each card is its score, 0 to 100: 0.6 × the match score + 40 × the trust that the job is real.</p>
    </section>
  );
}

export function OppCard({ v }: { v: OppView }) {
  return (
    <a className={cx('opp-card', v.needsYou && 'opp-card-needs')} href={`#opp/${v.opp.id}`} data-opp-id={v.opp.id} data-stage={v.opp.stage}>
      <span className="oc-top">
        <span className="oc-company">{v.companyName}</span>
        <span className="score-chip" title="Score, 0 to 100">{Math.round(num(v.opp.priority) ?? 0)}</span>
      </span>
      <span className="oc-role">{v.title}</span>
      <span className="oc-badges">
        <TrustBadge trust={v.trust} withScore={false} />
        {v.needsYou && <Badge tone="warn">Needs you</Badge>}
      </span>
      <span className="oc-next">{v.needsYou ?? v.next}</span>
    </a>
  );
}
