// Brain: what the agent learned (lessons: proposed → in use → retired, with support and contradictions), how it
// works (playbooks: versions, eval scores, changelog) and how it tests changes (eval runs). Read-only: the brain
// changes through reflection, sprints and evals, and can never change the rules, limits, switches or approvals.
import { useMemo } from 'react';
import { changelogText, evalRows, evidenceCount, lessonGroups, playbookGroups, playbookLabel, promotionText, safetyText, scopeLabel } from '../lib/brain';
import { label, num } from '../lib/safe';
import { fmtDay } from '../lib/time';
import type { BrainLesson } from '../lib/types';
import { useApp } from '../store';
import { ChartCard, EvalStrip } from '../ui/charts';
import { Badge, Empty, Section, StatusBadge, cx, fmtPct } from '../ui/common';

const SOURCE: Record<string, string> = { reflection: 'daily review', sprint: 'weekly improvement', owner: 'you' };

function Lesson({ l }: { l: BrainLesson }) {
  const s = num(l.support) ?? 0;
  const c = num(l.contradict) ?? 0;
  const total = s + c;
  return (
    <li className={cx('lesson', `lesson-${l.status}`)} data-lesson-id={l.id} data-status={l.status}>
      <p className="lesson-text">{l.text}</p>
      <div className="lesson-meta">
        <span className="split" aria-hidden="true">
          {total > 0 && <><span className="split-a" style={{ width: `${(s / total) * 100}%` }} /><span className="split-b" style={{ width: `${(c / total) * 100}%` }} /></>}
        </span>
        <span className="meta">{s} result{s === 1 ? '' : 's'} for · {c} against · {promotionText(l)}</span>
      </div>
      <p className="meta">Applies to: {scopeLabel(l.scope)} · from {SOURCE[l.source] ?? label(l.source)}{evidenceCount(l) ? ` · ${evidenceCount(l)} piece${evidenceCount(l) === 1 ? '' : 's'} of evidence` : ''}</p>
    </li>
  );
}

export function BrainView() {
  const { db, tz, now } = useApp();
  const lessons = useMemo(() => lessonGroups(db), [db]);
  const books = useMemo(() => playbookGroups(db), [db]);
  const rows = useMemo(() => evalRows(db), [db]);
  const runs = useMemo(() => [...db.eval_runs].sort((a, b) => b.created_at.localeCompare(a.created_at)), [db.eval_runs]);
  const empty = !db.brain_lessons.length && !db.playbooks.length && !db.eval_runs.length;
  return (
    <section className="section brain" aria-labelledby="brain-h">
      <div className="page-head">
        <h1 id="brain-h">Brain</h1>
        <p className="meta">What the agent has learned and how it improves. It may change only its playbooks, the wording of lessons and its ranking. It can never change the rules, your limits, the switches, approvals or sending.</p>
      </div>
      {empty && (
        <div className="card calm-empty">
          <p><strong>Nothing learned yet.</strong> After a few replies and outcomes, the daily review proposes lessons here, and the weekly improvement tests better playbooks.</p>
        </div>
      )}
      {!empty && (
        <div className="brain-grid">
          <Section title="Lessons" count={db.brain_lessons.length} className="card" id="lessons"
            sub="A lesson is used once at least 3 results support it and no more than a third contradict it. Contradicted lessons are retired.">
            <h3 className="subhead">In use <span className="count">{lessons.active.length}</span></h3>
            {lessons.active.length === 0 ? <Empty>None yet.</Empty> : <ul className="lessons">{lessons.active.map((l) => <Lesson key={l.id} l={l} />)}</ul>}
            <h3 className="subhead">Proposed <span className="count">{lessons.proposed.length}</span></h3>
            {lessons.proposed.length === 0 ? <Empty>None waiting.</Empty> : <ul className="lessons">{lessons.proposed.map((l) => <Lesson key={l.id} l={l} />)}</ul>}
            {lessons.retired.length > 0 && (
              <details className="subsection">
                <summary className="subhead">Retired ({lessons.retired.length})</summary>
                <ul className="lessons">{lessons.retired.map((l) => <Lesson key={l.id} l={l} />)}</ul>
              </details>
            )}
          </Section>
          <div className="brain-side">
            {rows.length > 0 && (
              <ChartCard id="evals" title="Playbook test scores" subtitle="Each dot is one version's score on its test set. The version in use is filled; candidates are hollow; a candidate replaces it only if it beats the dashed bar (in use + 3 points) and passes every safety case."
                table={(
                  <table className="table">
                    <thead><tr><th scope="col">Playbook</th><th scope="col">Version</th><th scope="col">Status</th><th scope="col" className="num">Score</th><th scope="col" className="num">Cases</th><th scope="col">Safety</th><th scope="col">Date</th></tr></thead>
                    <tbody>
                      {rows.flatMap((r) => r.points.map((p) => (
                        <tr key={p.key}><th scope="row">{r.label}</th><td>v{p.version}</td><td>{p.status === 'active' ? 'in use' : p.status}</td><td className="num">{fmtPct(p.score)}</td><td className="num">{p.n}</td><td>{p.safety || '—'}</td><td>{fmtDay(p.at, tz, now)}</td></tr>
                      )))}
                    </tbody>
                  </table>
                )}>
                <EvalStrip rows={rows.map((r) => ({ key: r.playbook, label: r.label, points: r.points, active: r.active, bar: r.bar }))} ariaLabel="Eval score per playbook version" fmtWhen={(iso) => fmtDay(iso, tz, now)} />
                <ul className="legend" aria-label="Legend">
                  <li><span className="key key-dot" aria-hidden="true" /> In use</li>
                  <li><span className="key key-hollow" aria-hidden="true" /> Candidate</li>
                  <li><span className="key key-muted" aria-hidden="true" /> Retired or rejected</li>
                  <li><span className="key key-bar" aria-hidden="true" /> Bar to beat</li>
                </ul>
              </ChartCard>
            )}
            <Section title="Playbooks" count={books.length} className="card" id="playbooks" sub="How the agent does each job, in plain markdown. Version 0 is the starting playbook.">
              {books.length === 0 ? <Empty>No playbooks recorded yet.</Empty> : (
                <ul className="playbooks">
                  {books.map((b) => (
                    <li key={b.name} className="playbook" data-playbook={b.name}>
                      <div className="card-head">
                        <h3>{b.label}</h3>
                        {b.active ? <Badge tone="good">v{b.active.version} in use{b.active.eval_score !== null ? ` · ${fmtPct(num(b.active.eval_score))}` : ''}</Badge> : <Badge tone="neutral">none in use</Badge>}
                      </div>
                      <details>
                        <summary className="meta">{b.versions.length} version{b.versions.length === 1 ? '' : 's'} · {b.runs.length} test run{b.runs.length === 1 ? '' : 's'}</summary>
                        <ol className="versions">
                          {b.versions.map((v) => (
                            <li key={v.id} className="version-row">
                              <span className="version-num">v{v.version}</span>
                              <StatusBadge status={v.status} />
                              <span className="grow">{changelogText(v)}</span>
                              <span className="meta">{v.eval_score !== null ? `${fmtPct(num(v.eval_score))} on ${v.eval_n ?? '?'}` : 'not tested yet'} · {fmtDay(v.created_at, tz, now)}</span>
                            </li>
                          ))}
                        </ol>
                        {b.active && (
                          <details className="playbook-content">
                            <summary className="meta">Read the version in use</summary>
                            <pre className="pre code-block">{b.active.content}</pre>
                          </details>
                        )}
                      </details>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
            <Section title="Test runs" count={runs.length} className="card">
              {runs.length === 0 ? <Empty>No test runs yet.</Empty> : (
                <ul className="list">
                  {runs.slice(0, 8).map((r) => (
                    <li key={r.id} className="list-row">
                      <span className="grow">{playbookLabel(r.playbook)} v{r.version}<span className="meta"> · {safetyText(r.details) || `${r.n} cases`}</span></span>
                      <span className="score-chip">{fmtPct(num(r.score))}</span>
                      <span className="meta">{fmtDay(r.created_at, tz, now)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
          </div>
        </div>
      )}
    </section>
  );
}
