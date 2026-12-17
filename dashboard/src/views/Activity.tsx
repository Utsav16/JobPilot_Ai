// Activity: what the agent is doing now (running and waiting tasks, last check-in) and a live feed of its runs and
// events, newest first, with a filter row above it. Realtime keeps it fresh in the live dashboard.
import { useMemo, useState } from 'react';
import { FEED_GROUPS, feed, taskSentence, upcoming, type FeedGroup } from '../lib/activity';
import { taskPhrase } from '../lib/opportunities';
import { dayKey, fmtDateTime, fmtWeekday } from '../lib/time';
import { useApp } from '../store';
import { Badge, Empty, cx } from '../ui/common';
import { AppLink, useAgentStatus, whenText } from './parts';

export function ActivityView() {
  const { db, ix, vx, now, tz, adapter } = useApp();
  const [group, setGroup] = useState<FeedGroup | 'all'>('all');
  const [limit, setLimit] = useState(60);
  const s = useAgentStatus();
  const items = useMemo(() => feed(db, ix, vx, { group, includeTasks: true }), [db, ix, vx, group]);
  const next = useMemo(() => upcoming(db), [db]);
  const beats = db.agent_runs.filter((r) => r.kind === 'heartbeat').length;
  const byDay = useMemo(() => {
    const out: { day: string; items: typeof items }[] = [];
    for (const x of items.slice(0, limit)) {
      const d = dayKey(x.at, tz);
      if (!out.length || out[out.length - 1].day !== d) out.push({ day: d, items: [] });
      out[out.length - 1].items.push(x);
    }
    return out;
  }, [items, limit, tz]);
  const oppName = (id: number | null) => {
    if (id === null) return null;
    const o = vx.oppById.get(id);
    return o ? ix.companies.get(o.company_id ?? -1)?.name ?? null : null;
  };

  return (
    <section className="section activity" aria-labelledby="activity-h">
      <div className="page-head">
        <h1 id="activity-h">Activity</h1>
        <p className="meta">What the agent is doing and has done. {adapter.kind === 'live' ? 'Updates live.' : 'Demo data.'}</p>
      </div>
      <div className="activity-grid">
        <aside className="activity-side">
          <section className="card side-card" aria-labelledby="now-h" data-role="agent-now">
            <h2 id="now-h" className="card-title">Right now</h2>
            <p className="strip-state"><span className={cx('state-dot', `agent-${s.state}`)} aria-hidden="true" /><strong>{s.label}</strong></p>
            <p className="meta">{s.detail}</p>
            {s.constitution && <p className="meta" title={`constitution sha256 ${s.constitution}`}>Rules in force: constitution <code>{s.constitution.slice(0, 12)}</code></p>}
            {s.running.length > 0 && (
              <ul className="list">
                {s.running.map((t) => (
                  <li key={t.id} className="list-row"><Badge tone="info" icon="↻">Running</Badge><span className="grow">{taskPhrase(t.type)}{oppName(t.opportunity_id) ? <> · <AppLink tab="opp" id={t.opportunity_id}>{oppName(t.opportunity_id)}</AppLink></> : null}</span></li>
                ))}
              </ul>
            )}
          </section>
          <section className="card side-card" aria-labelledby="queue-h" data-role="queue">
            <h2 id="queue-h" className="card-title">Up next <span className="count">{next.filter((t) => t.status !== 'running').length}</span></h2>
            {next.filter((t) => t.status !== 'running').length === 0 ? <Empty>Nothing waiting.</Empty> : (
              <ol className="mini-feed">
                {next.filter((t) => t.status !== 'running').slice(0, 12).map((t) => {
                  const sen = taskSentence(t);
                  return (
                    <li key={t.id} className={cx('mini-item', `tone-${sen.tone}`)} data-task-id={t.id}>
                      <span className="mini-icon" aria-hidden="true">{t.status === 'blocked' ? '!' : '·'}</span>
                      <span className="mini-text">
                        {taskPhrase(t.type)}{oppName(t.opportunity_id) ? <> · <AppLink tab="opp" id={t.opportunity_id}>{oppName(t.opportunity_id)}</AppLink></> : null}
                        <span className="meta"> · {t.status === 'blocked' ? `on hold${t.error ? `: ${t.error}` : ''}` : whenText(t.run_after, now, tz)}</span>
                      </span>
                    </li>
                  );
                })}
              </ol>
            )}
          </section>
        </aside>
        <div className="activity-main">
          <div className="filters" role="group" aria-label="Show">
            {FEED_GROUPS.map((g) => (
              <button key={g.id} type="button" className={cx('btn btn-sm', group === g.id && 'btn-selected')} aria-pressed={group === g.id} data-group={g.id} onClick={() => { setGroup(g.id); setLimit(60); }}>{g.label}</button>
            ))}
          </div>
          {items.length === 0 ? <Empty>Nothing here yet.</Empty> : (
            <div className="feed" data-role="feed">
              {byDay.map((d) => (
                <section key={d.day} className="feed-day" aria-label={fmtWeekday(d.day + 'T12:00:00Z', 'UTC')}>
                  <h2 className="feed-day-h">{fmtWeekday(d.day + 'T12:00:00Z', 'UTC')}</h2>
                  <ol className="timeline">
                    {d.items.map((x) => (
                      <li key={x.key} className={cx('tl-item', `tone-${x.tone}`)} data-source={x.source} data-group={x.group}>
                        <span className="tl-icon" aria-hidden="true">{x.icon}</span>
                        <span className="tl-body">
                          <span className="tl-title">
                            {x.title}
                            {x.oppId !== null && oppName(x.oppId) && <> · <AppLink tab="opp" id={x.oppId}>{oppName(x.oppId)}</AppLink></>}
                            {x.oppId === null && x.companyId !== null && ix.companies.get(x.companyId) && <> · <AppLink tab="company" id={x.companyId}>{ix.companies.get(x.companyId)!.name}</AppLink></>}
                          </span>
                          {x.text && <span className="tl-text">{x.text}</span>}
                        </span>
                        <span className="meta tl-when" title={fmtDateTime(x.at, tz, now)}>{fmtDateTime(x.at, tz, now).split(', ').pop()}</span>
                      </li>
                    ))}
                  </ol>
                </section>
              ))}
              {items.length > limit && <button type="button" className="btn btn-sm" onClick={() => setLimit((l) => l + 100)}>Show older ({items.length - limit} more)</button>}
            </div>
          )}
          <p className="meta">Check-ins and idle cycles are not listed (the agent writes one every 30 minutes; {beats} check-ins loaded). Finished routine tasks show up as the events they caused.</p>
        </div>
      </div>
    </section>
  );
}
