// Pieces shared by Next up, the opportunity page and the board: the agent status strip, the package preview ("what
// happens if you approve"), a draft editor, and small helpers. Text from the worker or an LLM is rendered as text.
import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { agentStatus, minutesAgoText, sendingMode, submitMode, usageTone, type AgentStatus } from '../lib/agent';
import { reviewPackage, type Review } from '../lib/approvals';
import { oppView, taskPhrase, type OppView } from '../lib/opportunities';
import { countWords, label } from '../lib/safe';
import { AUTONOMY_INFO } from '../lib/settings';
import { dayKey, fmtDateTime, fmtDay, localHM, relDay } from '../lib/time';
import type { Opportunity, Outreach } from '../lib/types';
import { hashOf, useApp, type Tab } from '../store';
import { Badge, CheckBadges, CopyButton, EmailStatusBadge, LongText, Meter, cx, fmtUsd, readChecks } from '../ui/common';

/** "today 09:40", "yesterday 21:00", "3 Dec". */
export function whenText(iso: string | null | undefined, now: Date, tz: string): string {
  if (!iso) return '—';
  const k = dayKey(iso, tz);
  const today = dayKey(now, tz);
  if (!k) return '—';
  const r = relDay(iso, now, tz);
  if (k === today || r === 'yesterday' || r === 'tomorrow') return `${r} ${localHM(iso, tz)}`;
  return fmtDay(iso, tz, now);
}

/** An in-app link (a hash link, so it also works from file:// and opens in a new tab if the owner wants). */
export function AppLink({ tab, id, sub, children, className }: { tab: Tab; id?: number | null; sub?: string | null; children: ReactNode; className?: string }) {
  return <a href={hashOf(tab, id ?? null, sub ?? null)} className={cx('app-link', className)}>{children}</a>;
}

export function useOppView(oppId: number | null): OppView | null {
  const { db, ix, vx, now, tz } = useApp();
  return useMemo(() => {
    const o = oppId !== null ? vx.oppById.get(oppId) : undefined;
    return o ? oppView(db, ix, vx, o, now, tz) : null;
  }, [db, ix, vx, oppId, now, tz]);
}

export function useReview(opp: Opportunity | null): Review | null {
  const { db, vx } = useApp();
  return useMemo(() => (opp ? reviewPackage(db, vx, opp) : null), [db, vx, opp]);
}

// ------------------------------------------------------------------ agent status strip

export function useAgentStatus(): AgentStatus {
  const { db, now, eff } = useApp();
  return useMemo(() => agentStatus(db, now, eff), [db, now, eff]);
}

export function AgentDot({ s }: { s: AgentStatus }) {
  return (
    <a href="#activity" className={cx('agent-dot', `agent-${s.state}`)} title={s.detail} data-agent-state={s.state}>
      <span className="dot" aria-hidden="true" />
      <span>Agent: {s.label.toLowerCase()}</span>
    </a>
  );
}

export function AgentStrip() {
  const { actions, busy, vx, ix } = useApp();
  const s = useAgentStatus();
  const sw = s.settings.switches;
  const send = sendingMode(sw);
  const submit = submitMode(sw);
  const [confirmStart, setConfirmStart] = useState(false);
  const now = s.running[0];
  const nowOpp = now?.opportunity_id != null ? vx.oppById.get(now.opportunity_id) : undefined;
  const nowCompany = nowOpp ? ix.companies.get(nowOpp.company_id ?? -1)?.name : undefined;
  return (
    <section className={cx('strip', `strip-${s.state}`)} aria-labelledby="strip-h" data-role="agent-strip">
      <h2 id="strip-h" className="sr-only">Agent status</h2>
      <div className="strip-cell strip-status">
        <p className="strip-state">
          <span className={cx('state-dot', `agent-${s.state}`)} aria-hidden="true" />
          <strong>{s.label}</strong>
        </p>
        <p className="meta">{s.detail}</p>
        {now && <p className="meta strip-now">Now: {taskPhrase(now.type)}{nowCompany ? ` (${nowCompany})` : ''}</p>}
        {!now && s.queued > 0 && s.state === 'running' && <p className="meta strip-now">{s.queued} task{s.queued === 1 ? '' : 's'} waiting</p>}
        {s.lastProblem && <p className="meta strip-problem"><span className="badge-icon" aria-hidden="true">!</span> {s.lastProblem.error ?? 'A cycle had a problem.'}</p>}
      </div>
      <dl className="strip-cell strip-modes">
        <div><dt>Approvals</dt><dd>{AUTONOMY_INFO[s.settings.autonomy].short}</dd></div>
        <div><dt>Emails</dt><dd title={send.text}><Badge tone={send.tone} icon={send.icon}>{send.label}</Badge></dd></div>
        <div><dt>Applications</dt><dd title={submit.text}><Badge tone={submit.tone} icon={submit.icon}>{submit.label}</Badge></dd></div>
        <div className="strip-settings-link"><dd><a href="#settings">Change</a></dd></div>
      </dl>
      <div className="strip-cell strip-usage" aria-label="Today against your daily limits">
        <Meter name="Emails today" used={s.today.emails.used} cap={s.today.emails.cap} tone={usageTone(s.today.emails)} />
        <Meter name="Applications" used={s.today.applications.used} cap={s.today.applications.cap} tone={usageTone(s.today.applications)} />
        <Meter name="AI spend" used={s.today.ai.used} cap={s.today.ai.cap} tone={usageTone(s.today.ai)} format={(v) => fmtUsd(v)} />
      </div>
      <div className="strip-cell strip-switch">
        {s.settings.enabled ? (
          <button type="button" className="btn btn-danger btn-stop" data-action="stop-agent" disabled={busy.has('agent')} onClick={() => void actions.setAgentEnabled(false)}>
            <span aria-hidden="true">■</span> Stop agent
          </button>
        ) : confirmStart ? (
          <div className="strip-confirm" role="group" aria-label="Start the agent">
            <p className="meta">Start again? It continues where it stopped, within your limits and switches.</p>
            <div className="row">
              <button type="button" className="btn btn-primary btn-sm" data-action="start-agent-confirm" disabled={busy.has('agent')} onClick={async () => { if (await actions.setAgentEnabled(true)) setConfirmStart(false); }}>Start</button>
              <button type="button" className="btn btn-sm" onClick={() => setConfirmStart(false)}>Cancel</button>
            </div>
          </div>
        ) : (
          <button type="button" className="btn btn-primary" data-action="start-agent" onClick={() => setConfirmStart(true)}><span aria-hidden="true">▶</span> Start agent</button>
        )}
        <p className="meta strip-hint">{s.settings.enabled ? 'Stops every runner at once. Nothing is sent or submitted while stopped.' : 'Stopped. The agent does nothing until you start it.'}</p>
      </div>
    </section>
  );
}

export function lastSeenText(s: AgentStatus): string {
  return s.minutesSince === null ? 'never' : minutesAgoText(s.minutesSince);
}

// ------------------------------------------------------------------ package preview

export function PackagePreview({ review, compact = false }: { review: Review; compact?: boolean }) {
  const { tz, now } = useApp();
  const r = review;
  return (
    <div className={cx('preview', compact && 'preview-compact')} data-role="package-preview">
      <h4 className="preview-h">If you approve</h4>
      <ul className="outcome">
        {r.outcome.map((t, i) => <li key={i}>{t}</li>)}
      </ul>
      <ul className="items">
        {r.resume && (
          <li className="item" data-item="resume">
            <span className="item-kind">Resume</span>
            <span className="item-main">
              <span className="item-title">{r.resume.row.version}</span>
              <span className="meta"> · {r.resume.changes.length} change{r.resume.changes.length === 1 ? '' : 's'} · {r.resume.present.length} of {r.resume.present.length + r.resume.missing.length} keywords</span>
            </span>
            <CheckState ok={r.resume.checksOk} />
          </li>
        )}
        {r.application && (
          <li className="item" data-item="application">
            <span className="item-kind">Application</span>
            <span className="item-main">
              <span className="item-title">{label(r.application.row.ats)} form</span>
              <span className="meta"> · {r.application.answered} of {r.application.total} fields filled{r.application.written ? `, ${r.application.written} written by the agent` : ''}</span>
            </span>
            <CheckState ok={r.application.checksOk} />
          </li>
        )}
        {r.emails.map((e) => (
          <li className="item" key={e.row.id} data-item="email" data-outreach-id={e.row.id}>
            <span className="item-kind">{e.row.channel === 'email' ? 'Email' : label(e.row.channel)}</span>
            <span className="item-main">
              <span className="item-title">To {e.contact?.name ?? e.row.to_email ?? 'unknown'}{e.contact?.title ? `, ${e.contact.title}` : ''}</span>
              {e.row.to_email && <span className="meta"> · {e.row.to_email}</span>}
              {!compact && e.row.subject && <span className="item-sub">“{e.row.subject}”</span>}
            </span>
            <span className="item-badges">
              {e.row.channel === 'email' && <EmailStatusBadge status={e.recipient.status} />}
              <CheckState ok={e.checksOk} />
            </span>
          </li>
        ))}
        {r.linkedin.map((l) => (
          <li className="item" key={l.row.id} data-item="linkedin" data-outreach-id={l.row.id}>
            <span className="item-kind">LinkedIn</span>
            <span className="item-main">
              <span className="item-title">To {l.contact?.name ?? 'someone'}{l.contact?.title ? `, ${l.contact.title}` : ''}</span>
              <span className="meta"> · you paste it yourself</span>
            </span>
            <span className="item-badges">
              <CopyButton text={l.row.body} label="Copy message" />
            </span>
          </li>
        ))}
        {r.pkg.artifact && (
          <li className="item" data-item="artifact">
            <span className="item-kind">Proof of work</span>
            <span className="item-main"><span className="item-title">{r.pkg.artifact.title}</span><span className="meta"> · {label(r.pkg.artifact.status).toLowerCase()}</span></span>
          </li>
        )}
      </ul>
      {r.issues.length > 0 && (
        <div className="issues" role="note">
          <p><strong>Check before approving:</strong></p>
          <ul>{r.issues.map((t, i) => <li key={i}>{t}</li>)}</ul>
        </div>
      )}
      {r.pkg.missing.length > 0 && <p className="meta">Missing from the data: {r.pkg.missing.join(', ')}.</p>}
      {!compact && r.application?.row.updated_at && <p className="meta">Prepared {whenText(r.application.row.updated_at, now, tz)}.</p>}
    </div>
  );
}

/** ✓ / ✗ / ? in front of one check in a list (the text says what was checked). */
export function CheckMark({ ok }: { ok: boolean | null }) {
  const [tone, glyph, word] = ok === null ? ['warn', '?', 'not checked'] : ok ? ['good', '✓', 'passed'] : ['bad', '✗', 'failed'];
  return <span className={cx('check-mark', `tone-${tone}`)}><span aria-hidden="true">{glyph}</span><span className="sr-only">{word}: </span></span>;
}

export function CheckState({ ok }: { ok: boolean | null }) {
  if (ok === null) return <Badge tone="warn" title="The checker has not run on this item">Not checked</Badge>;
  return ok ? <Badge tone="good" title="Every check passed">Checks passed</Badge> : <Badge tone="bad" title="At least one check failed">Check failed</Badge>;
}

// ------------------------------------------------------------------ a draft message: read, edit while draft, approve / skip

export function DraftMessage({ o, canDecide = true, decideNote, compact = false }: { o: Outreach; canDecide?: boolean; decideNote?: string; compact?: boolean }) {
  const { ix, actions, busy, tz, now } = useApp();
  const [editing, setEditing] = useState(false);
  const [subject, setSubject] = useState(o.subject ?? '');
  const [body, setBody] = useState(o.body);
  const [confirm, setConfirm] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const c = readChecks(o);
  const isBusy = busy.has(`outreach:${o.id}`);
  const isDraft = o.status === 'draft';
  const contact = o.contact_id !== null ? ix.contactById.get(o.contact_id) : undefined;
  useEffect(() => { if (!editing) { setSubject(o.subject ?? ''); setBody(o.body); } }, [o.subject, o.body, editing]);

  const approve = async () => {
    if (!c.allOk && !confirm) { setConfirm(true); return; }
    if (await actions.approve(o)) setConfirm(false);
  };
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!body.trim()) { setErr('The message cannot be empty.'); return; }
    if (subject.length > 300) { setErr('Keep the subject under 300 characters.'); return; }
    if (o.channel === 'linkedin_manual' && subject.trim().length > 200) { setErr('LinkedIn connection notes are limited: keep it under 200 characters.'); return; }
    setErr(null);
    if (await actions.saveDraft(o, o.channel === 'linkedin_manual' && !subject.trim() ? null : subject.trim() || null, body)) setEditing(false);
  };
  return (
    <div className={cx('draft', compact && 'draft-compact')} data-outreach-id={o.id} data-checks-ok={c.allOk ? '1' : '0'}>
      <p className="meta draft-meta">
        {label(o.kind)} · {o.channel === 'linkedin_manual' ? 'LinkedIn, you paste it' : label(o.channel)}
        {' · to '}{contact?.name ?? o.to_email ?? 'someone'}{o.to_email && contact?.name ? ` <${o.to_email}>` : ''}
        {o.scheduled_for && <> · due {whenText(o.scheduled_for, now, tz)}</>}
        {' · '}drafted {whenText(o.created_at, now, tz)}
      </p>
      {!compact && <CheckBadges o={editing ? { ...o, body } : o} />}
      {c.present && !c.allOk && (
        <div className="issues" role="note">
          {c.unsupported.length > 0 && <p><strong>Claims about you with no fact:</strong> {c.unsupported.join('; ')}</p>}
          {c.unsourced.length > 0 && <p><strong>Claims about them with no source:</strong> {c.unsourced.join('; ')}</p>}
          {c.notes.length > 0 && <p className="meta">Reviewer notes: {c.notes.join('; ')}</p>}
        </div>
      )}
      {editing ? (
        <form className="edit-form" onSubmit={save}>
          {o.channel !== 'linkedin_manual' ? (
            <label className="field">
              <span className="field-label">Subject</span>
              <input value={subject} maxLength={300} onChange={(e) => setSubject(e.target.value)} data-field="subject" />
            </label>
          ) : (
            <label className="field">
              <span className="field-label">Connection note ({subject.trim().length}/200 characters)</span>
              <textarea rows={3} value={subject} maxLength={200} onChange={(e) => setSubject(e.target.value)} data-field="connection-note" />
            </label>
          )}
          <label className="field">
            <span className="field-label">Message</span>
            <textarea rows={10} value={body} onChange={(e) => setBody(e.target.value)} data-field="body" />
          </label>
          {err && <p className="field-error" role="alert">{err}</p>}
          <div className="row">
            <span className="meta">{countWords(body)} words. The checks ran on the agent's version.</span>
            <span className="spacer" />
            <button type="submit" className="btn btn-primary btn-sm" disabled={isBusy} data-action="save-draft">{isBusy ? 'Saving…' : 'Save'}</button>
            <button type="button" className="btn btn-sm" onClick={() => { setEditing(false); setErr(null); }}>Cancel</button>
          </div>
        </form>
      ) : (
        o.channel === 'linkedin_manual' ? (
          <div className="email">
            {o.subject && (
              <>
                <p className="field-label">Connection note</p>
                <p>{o.subject}</p>
                <div className="row"><CopyButton text={o.subject} label="Copy note" /><span className="meta">{o.subject.length}/200 characters</span></div>
              </>
            )}
            <p className="field-label">Message (after they accept)</p>
            <LongText text={o.body} lines={compact ? 4 : 8} />
            <div className="row"><CopyButton text={o.body} label="Copy message" /><span className="meta">Paste it on LinkedIn yourself. JobPilot never posts there.</span></div>
          </div>
        ) : (
          <div className="email">
            {o.subject && <p className="email-subject">{o.subject}</p>}
            <LongText text={o.body} lines={compact ? 4 : 8} />
          </div>
        )
      )}
      {confirm && (
        <div className="confirm" role="alert">
          <p>The checks did not pass for this message. Approve it anyway?</p>
          <div className="row">
            <button type="button" className="btn btn-danger btn-sm" data-action="approve-anyway" disabled={isBusy} onClick={approve}>Approve anyway</button>
            <button type="button" className="btn btn-sm" onClick={() => setConfirm(false)}>Cancel</button>
          </div>
        </div>
      )}
      {isDraft && !editing && (
        <div className="row draft-actions">
          {canDecide && <button type="button" className="btn btn-primary btn-sm" data-action="approve" disabled={isBusy} onClick={approve}>Approve</button>}
          <button type="button" className="btn btn-sm" data-action="edit" disabled={isBusy} onClick={() => setEditing(true)}>Edit</button>
          {canDecide && <button type="button" className="btn btn-ghost btn-sm" data-action="skip" disabled={isBusy} onClick={() => actions.skipOutreach(o)}>Skip</button>}
          {!canDecide && decideNote && <span className="meta">{decideNote}</span>}
        </div>
      )}
      {!isDraft && <p className="meta">Status: {label(o.status)}{o.sent_at ? ` ${fmtDateTime(o.sent_at, tz, now)}` : ''}{o.error ? ` · ${o.error}` : ''}</p>}
    </div>
  );
}
