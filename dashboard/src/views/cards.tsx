// Action cards: one per thing that waits for the owner (Next up, and the top of an opportunity page). Each card has
// one primary action; secondary actions are quieter. Every action maps to the owner writes in CONTRACTS §7 + §11.
import { useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { KIND_INFO, type NextItem } from '../lib/nextup';
import { pct, worstSignals, type OppView } from '../lib/opportunities';
import { asStringArray, isRecord, label, toText } from '../lib/safe';
import { agentSettings } from '../lib/settings';
import type { Task } from '../lib/types';
import { useApp } from '../store';
import { Badge, ConfirmDialog, ExtLink, LongText, PathText, TrustBadge, cx } from '../ui/common';
import { AppLink, DraftMessage, PackagePreview, useOppView, useReview, whenText } from './parts';

/** The short version of an email for a card: the snippet, with an ellipsis when the body goes on. */
function gist(m: { snippet: string | null; body: string | null }): string {
  const snip = (m.snippet ?? '').trim();
  const body = (m.body ?? '').trim();
  if (!snip) return body;
  return body.replace(/\s+/g, ' ').length > snip.replace(/\s+/g, ' ').length + 3 ? `${snip.replace(/[\s.,;:]+$/, '')}…` : snip;
}

export function ActionCard({ item, showCompany = true }: { item: NextItem; showCompany?: boolean }) {
  const view = useOppView(item.oppId);
  switch (item.kind) {
    case 'interview': return <InterviewCard item={item} view={view} showCompany={showCompany} />;
    case 'reply': return <ReplyCard item={item} view={view} showCompany={showCompany} />;
    case 'needs_human': return <NeedsHumanCard item={item} view={view} showCompany={showCompany} />;
    case 'stuck': return <StuckCard item={item} view={view} showCompany={showCompany} />;
    case 'approve': return view ? <ApproveCard item={item} view={view} showCompany={showCompany} /> : null;
    case 'dry_run': return <DryRunCard item={item} view={view} showCompany={showCompany} />;
    case 'followup': return <FollowupCard item={item} view={view} showCompany={showCompany} />;
    case 'suspicious': return view ? <SuspiciousCard item={item} view={view} showCompany={showCompany} /> : null;
    case 'question': return <QuestionCard item={item} view={view} showCompany={showCompany} />;
    default: return null;
  }
}

function Frame({ item, view, showCompany, summary, children, actions, companyName }: {
  item: NextItem; view: OppView | null; showCompany: boolean; summary: ReactNode; children?: ReactNode; actions: ReactNode; companyName?: string;
}) {
  const { now, tz } = useApp();
  const info = KIND_INFO[item.kind];
  const name = view?.companyName ?? companyName ?? 'Unknown company';
  return (
    <article className={cx('action-card', `kind-${item.kind}`)} data-kind={item.kind} data-key={item.key} data-opp-id={item.oppId ?? undefined}>
      <header className="ac-head">
        <span className="ac-kind"><span className="ac-icon" aria-hidden="true">{info.icon}</span>{info.title}</span>
        <span className="meta">{whenText(item.at, now, tz)}</span>
      </header>
      {showCompany && (
        <h3 className="ac-title">
          {view ? <AppLink tab="opp" id={view.opp.id}>{name}</AppLink> : item.companyId !== null ? <AppLink tab="company" id={item.companyId}>{name}</AppLink> : name}
          {view && <span className="ac-role"> · {view.title}</span>}
          {view && <TrustBadge trust={view.trust} />}
        </h3>
      )}
      <div className="ac-summary">{summary}</div>
      {children}
      <footer className="ac-actions">{actions}</footer>
    </article>
  );
}

// ------------------------------------------------------------------ interview to schedule

function InterviewCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { ix, actions, busy, nav } = useApp();
  const m = item.message!;
  const ex = isRecord(m.extracted) ? m.extracted : {};
  const links = asStringArray(ex.links);
  const next = toText(ex.next_step);
  const [when, setWhen] = useState('');
  const [note, setNote] = useState('');
  const [open, setOpen] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const cid = item.companyId;
  const company = cid !== null ? ix.companies.get(cid) : undefined;
  const who = (m.contact_id !== null ? ix.contactById.get(m.contact_id)?.name : null) ?? m.from_addr ?? 'Someone';
  const isBusy = busy.has(`event:${cid}`) || (view ? busy.has(`opp:${view.opp.id}`) : false);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    const d = new Date(when);
    if (!when || !Number.isFinite(d.getTime())) { setErr('Pick the date and time of the interview.'); return; }
    setErr(null);
    if (cid === null) return;
    const ok = await actions.logEvent(cid, 'interview', note.trim() || `Interview with ${m.from_addr ?? 'them'}`, { jobId: view?.opp.job_id ?? m.job_id ?? null, at: d.toISOString() });
    if (ok && view && !['interviewing', 'offer'].includes(view.opp.stage)) await actions.setStage(view.opp, 'interviewing');
    if (ok) setOpen(false);
  };
  return (
    <Frame item={item} view={view} showCompany={showCompany} companyName={company?.name}
      summary={<p><strong>{who}</strong> invited you to an interview{next ? `: ${next}` : '.'}</p>}
      actions={open ? null : (
        <>
          <button type="button" className="btn btn-primary" data-action="log-interview" onClick={() => setOpen(true)}>Add the interview time</button>
          {view && <button type="button" className="btn btn-ghost" onClick={() => nav('opp', view.opp.id, 'messages')}>Open the conversation</button>}
        </>
      )}>
      <blockquote className="quote"><LongText text={gist(m)} lines={3} /></blockquote>
      {links.length > 0 && <p className="ac-links">Booking link: {links.map((u, i) => <ExtLink key={i} href={u}>{u.replace(/^https?:\/\//, '')}</ExtLink>)}</p>}
      {item.draft && <p className="note">A reply is drafted. <button type="button" className="btn btn-link btn-sm" onClick={() => view && nav('opp', view.opp.id, 'messages')}>Review it</button></p>}
      {open && (
        <form className="inline-form" onSubmit={save} aria-label="Add the interview time">
          <label className="field">
            <span className="field-label">When is it? (your time)</span>
            <input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} data-field="interview-at" />
          </label>
          <label className="field">
            <span className="field-label">Note (optional)</span>
            <input type="text" value={note} maxLength={300} placeholder="Who, which round, what to prepare" onChange={(e) => setNote(e.target.value)} />
          </label>
          {err && <p className="field-error" role="alert">{err}</p>}
          <div className="row">
            <button type="submit" className="btn btn-primary" disabled={isBusy} data-action="save-interview">{isBusy ? 'Saving…' : 'Save'}</button>
            <button type="button" className="btn" onClick={() => setOpen(false)}>Cancel</button>
            <span className="meta">Book the slot with their link first; this only records it.</span>
          </div>
        </form>
      )}
    </Frame>
  );
}

// ------------------------------------------------------------------ reply to answer

function ReplyCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { ix, nav } = useApp();
  const m = item.message!;
  const company = item.companyId !== null ? ix.companies.get(item.companyId) : undefined;
  const contact = m.contact_id !== null ? ix.contactById.get(m.contact_id) : undefined;
  const ex = isRecord(m.extracted) ? m.extracted : {};
  const next = toText(ex.next_step);
  const open = () => (view ? nav('opp', view.opp.id, 'messages') : item.companyId !== null ? nav('company', item.companyId, 'messages') : undefined);
  return (
    <Frame item={item} view={view} showCompany={showCompany} companyName={company?.name}
      summary={<p><strong>{contact?.name ?? m.from_addr ?? 'Someone'}</strong> replied{m.classification ? <> <Badge tone="info" icon="">{label(m.classification)}</Badge></> : null}{next ? ` · ${next}` : ''}</p>}
      actions={item.draft ? null : (
        <>
          <button type="button" className="btn btn-primary" data-action="open-conversation" onClick={open}>Open the conversation</button>
          <span className="meta">No reply drafted yet. The agent drafts one on its next cycle, or answer it yourself.</span>
        </>
      )}>
      <blockquote className="quote"><LongText text={gist(m)} lines={3} /></blockquote>
      {item.draft && (
        <div className="ac-draft">
          <p className="ac-sub">Your reply, drafted by the agent:</p>
          <DraftMessage o={item.draft} compact />
        </div>
      )}
    </Frame>
  );
}

// ------------------------------------------------------------------ the agent needs your help (CAPTCHA, login, unknown field)

function NeedsHumanCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { actions, busy, nav, db } = useApp();
  const a = item.application ?? view?.application ?? null;
  const reason = a?.error ?? view?.opp.blocked_reason ?? 'The agent stopped and needs you.';
  const lastTask = useMemo(() => lastTaskFor(db.tasks, item.oppId), [db.tasks, item.oppId]);
  const [mine, setMine] = useState(false);
  const submittedMyself = async () => {
    if (a && item.oppId) await actions.ownerTask(item.oppId, 'apply', { manual: true, application_id: a.id }, 'Recorded: you submitted it yourself.');
    setMine(false);
  };
  return (
    <Frame item={item} view={view} showCompany={showCompany}
      summary={<p>{reason}</p>}
      actions={mine && a ? (
        <div className="inline-confirm" role="group" aria-label="Confirm you submitted the application yourself">
          <span>You submitted this application yourself?</span>
          <button type="button" className="btn btn-primary btn-sm" data-action="submitted-myself" disabled={!item.oppId || busy.has(`task:${item.oppId}:apply`)} onClick={submittedMyself}>Yes, I submitted it</button>
          <button type="button" className="btn btn-sm" onClick={() => setMine(false)}>Cancel</button>
        </div>
      ) : (
        <>
          {a ? (
            <button type="button" className="btn btn-primary" data-action="retry-application" disabled={busy.has(`app:${a.id}`)} onClick={() => actions.retryApplication(a, item.oppId)}>I fixed it, try again</button>
          ) : (
            <button type="button" className="btn btn-primary" data-action="retry-task" disabled={!item.oppId} onClick={() => item.oppId && actions.ownerTask(item.oppId, (lastTask?.type ?? 'apply') as Task['type'], { retry: true }, 'Asked the agent to try again.')}>I fixed it, try again</button>
          )}
          {a && <button type="button" className="btn btn-ghost" data-action="submitted-myself-ask" onClick={() => setMine(true)}>I submitted it myself</button>}
          {view && <button type="button" className="btn btn-ghost" onClick={() => nav('opp', view.opp.id, 'application')}>See the application</button>}
        </>
      )}>
      <ol className="steps">
        <li>Open the form{a ? <>: <ExtLink href={a.form_url}>{a.form_url.replace(/^https?:\/\//, '').slice(0, 60)}</ExtLink></> : '.'}</li>
        <li>Solve the check or finish the missing part yourself. The agent never solves CAPTCHAs or reads sign-in codes.</li>
        <li>Press <strong>I fixed it, try again</strong> and the agent fills the form again on its next cycle, or submit the form yourself and press <strong>I submitted it myself</strong>.</li>
      </ol>
      {a?.screenshot_path && <p className="meta">Screenshot: <PathText path={a.screenshot_path} what="Screenshot" /></p>}
    </Frame>
  );
}

function lastTaskFor(tasks: Task[], oppId: number | null): Task | null {
  if (oppId === null) return null;
  return tasks.filter((t) => t.opportunity_id === oppId && (t.status === 'failed' || t.status === 'blocked'))
    .sort((a, b) => (b.updated_at ?? '').localeCompare(a.updated_at ?? ''))[0] ?? null;
}

function StuckCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { actions, db, busy } = useApp();
  const t = lastTaskFor(db.tasks, item.oppId);
  const [confirm, setConfirm] = useState(false);
  return (
    <Frame item={item} view={view} showCompany={showCompany}
      summary={<p>{view?.opp.blocked_reason ?? 'The agent stopped working on this.'}{t?.error ? ` Last error: ${t.error}` : ''}</p>}
      actions={(
        <>
          <button type="button" className="btn btn-primary" data-action="retry-task" disabled={!item.oppId} onClick={() => item.oppId && actions.ownerTask(item.oppId, (t?.type ?? 'qualify') as Task['type'], { retry: true }, 'Asked the agent to try again.')}>Try again</button>
          {view && (confirm
            ? <><button type="button" className="btn btn-danger btn-sm" disabled={busy.has(`opp:${view.opp.id}`)} onClick={() => actions.setStage(view.opp, 'closed', { reason: 'closed by owner (agent stuck)' })}>Close it</button><button type="button" className="btn btn-sm" onClick={() => setConfirm(false)}>Keep</button></>
            : <button type="button" className="btn btn-ghost" onClick={() => setConfirm(true)}>Close it</button>)}
        </>
      )} />
  );
}

// ------------------------------------------------------------------ approve a package

function ApproveCard({ item, view, showCompany }: { item: NextItem; view: OppView; showCompany: boolean }) {
  const { actions, busy, nav, db } = useApp();
  const review = useReview(view.opp);
  const [confirm, setConfirm] = useState(false);
  const [skipping, setSkipping] = useState(false);
  const isBusy = busy.has(`opp:${view.opp.id}`);
  const each = view.autonomy === 'approve_each';
  const autoOn = agentSettings(db.settings[0]).autonomy === 'auto';
  if (!review) return null;
  const approve = () => (review.issues.length ? setConfirm(true) : void actions.approvePackage(view.opp.id));
  return (
    <Frame item={item} view={view} showCompany={showCompany}
      summary={<p>The agent prepared everything for this job. {each ? 'You approve each item on its own (Settings: ask about every item).' : 'One approval covers it all.'}{autoOn ? ' Auto mode left it for you because not every safety gate passed.' : ''}</p>}
      actions={skipping ? (
        <div className="inline-confirm" role="group" aria-label="Skip this company">
          <span>Skip it? Nothing is sent and the opportunity is closed.</span>
          <button type="button" className="btn btn-danger btn-sm" data-action="skip-package-confirm" disabled={isBusy} onClick={async () => { if (await actions.skipPackage(view.opp.id)) setSkipping(false); }}>Skip it</button>
          <button type="button" className="btn btn-sm" onClick={() => setSkipping(false)}>Keep</button>
        </div>
      ) : (
        <>
          {each
            ? <button type="button" className="btn btn-primary" data-action="review-items" onClick={() => nav('opp', view.opp.id)}>Review items one by one</button>
            : <button type="button" className="btn btn-primary" data-action="approve-package" disabled={isBusy} onClick={approve}>{isBusy ? 'Approving…' : 'Approve package'}</button>}
          <button type="button" className="btn btn-ghost" data-action="skip-package" disabled={isBusy} onClick={() => setSkipping(true)}>Skip</button>
          <AppLink tab="opp" id={view.opp.id} className="ac-more">See everything</AppLink>
        </>
      )}>
      <PackagePreview review={review} compact />
      <ConfirmDialog open={confirm} title="Approve with failed checks?" confirmLabel="Approve anyway" tone="danger" busy={isBusy} actionId="approve-anyway"
        onCancel={() => setConfirm(false)} onConfirm={async () => { if (await actions.approvePackage(view.opp.id)) setConfirm(false); }}>
        <p>Some checks did not pass:</p>
        <ul>{review.issues.map((t, i) => <li key={i}>{t}</li>)}</ul>
        <p className="meta">You can edit the drafts on the opportunity page first. Emails to unverified addresses are never sent, even if approved.</p>
      </ConfirmDialog>
    </Frame>
  );
}

// ------------------------------------------------------------------ dry run: the form was filled, not submitted

function DryRunCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { actions, busy, nav, db } = useApp();
  const a = item.application!;
  const sw = agentSettings(db.settings[0]).switches;
  const [withdraw, setWithdraw] = useState(false);
  return (
    <Frame item={item} view={view} showCompany={showCompany}
      summary={<p>The agent filled in the application and took a screenshot, but did not submit it, because real submissions are off. Check the answers.</p>}
      actions={withdraw ? (
        <div className="inline-confirm" role="group" aria-label="Withdraw the application">
          <span>Withdraw this application? It will not be submitted.</span>
          <button type="button" className="btn btn-danger btn-sm" disabled={busy.has(`app:${a.id}`)} onClick={async () => { await actions.withdrawApplication(a); setWithdraw(false); }}>Withdraw</button>
          <button type="button" className="btn btn-sm" onClick={() => setWithdraw(false)}>Keep</button>
        </div>
      ) : (
        <>
          {sw.submit_enabled
            ? <button type="button" className="btn btn-primary" data-action="submit-for-real" disabled={busy.has(`app:${a.id}`)} onClick={() => actions.retryApplication(a, item.oppId)}>Submit it for real</button>
            : <button type="button" className="btn btn-primary" data-action="review-application" onClick={() => view && nav('opp', view.opp.id, 'application')}>Review the answers</button>}
          <button type="button" className="btn btn-ghost" onClick={() => setWithdraw(true)}>Withdraw</button>
        </>
      )}>
      {a.screenshot_path && <p className="meta">Screenshot: <PathText path={a.screenshot_path} what="Screenshot" /></p>}
      {!sw.submit_enabled && <p className="meta">To submit for real, turn on real submissions in <a href="#settings">Settings</a>; then this card offers “Submit it for real”.</p>}
    </Frame>
  );
}

// ------------------------------------------------------------------ follow-up to approve

function FollowupCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { ix } = useApp();
  const o = item.outreach!;
  const contact = o.contact_id !== null ? ix.contactById.get(o.contact_id) : undefined;
  const company = o.company_id !== null ? ix.companies.get(o.company_id) : undefined;
  return (
    <Frame item={item} view={view} showCompany={showCompany} companyName={company?.name}
      summary={<p>{label(o.kind)} to <strong>{contact?.name ?? o.to_email ?? 'them'}</strong>{item.overdue ? <> <Badge tone="warn">overdue</Badge></> : ''}. Follow-ups always ask you first.</p>}
      actions={null}>
      <DraftMessage o={o} compact />
    </Frame>
  );
}

// ------------------------------------------------------------------ suspicious job: is it real?

function SuspiciousCard({ item, view, showCompany }: { item: NextItem; view: OppView; showCompany: boolean }) {
  const { actions, busy, nav } = useApp();
  const worst = worstSignals(view.verification);
  const [closing, setClosing] = useState(false);
  const isBusy = busy.has(`opp:${view.opp.id}`) || busy.has(`task:${view.opp.id}:qualify`);
  return (
    <Frame item={item} view={view} showCompany={showCompany}
      summary={<p>Some checks failed (trust {pct(view.trust.score)}). The agent will not go further unless you say it is real.</p>}
      actions={closing ? (
        <div className="inline-confirm" role="group" aria-label="Close this job">
          <span>Close it as not real?</span>
          <button type="button" className="btn btn-danger btn-sm" data-action="close-suspicious-confirm" disabled={isBusy} onClick={() => actions.setStage(view.opp, 'closed', { reason: 'suspicious: closed by owner' })}>Close it</button>
          <button type="button" className="btn btn-sm" onClick={() => setClosing(false)}>Keep</button>
        </div>
      ) : (
        <>
          <button type="button" className="btn btn-primary" data-action="override-verification" disabled={isBusy} onClick={() => actions.ownerTask(view.opp.id, 'qualify', { override: 'verification' }, 'Thanks. The agent continues with this job on its next cycle.')}>It's real, continue</button>
          <button type="button" className="btn btn-ghost" data-action="close-suspicious" onClick={() => setClosing(true)}>Close it</button>
          <button type="button" className="btn btn-link" onClick={() => nav('opp', view.opp.id, 'verify')}>See every check</button>
        </>
      )}>
      {worst.length > 0 && (
        <ul className="why">
          {worst.map((s) => <li key={s.signal}><span className="badge-icon why-icon" aria-hidden="true">!</span>{s.label}: {s.value}</li>)}
        </ul>
      )}
      {view.opp.blocked_reason && <p className="meta">{view.opp.blocked_reason}</p>}
    </Frame>
  );
}

// ------------------------------------------------------------------ gray zone: worth pursuing?

function QuestionCard({ item, view, showCompany }: { item: NextItem; view: OppView | null; showCompany: boolean }) {
  const { actions, busy } = useApp();
  const n = item.notification;
  const p = n && isRecord(n.payload) ? n.payload : {};
  const question = toText(p.question) || 'The score is in the gray zone. Pursue it?';
  const detail = toText(p.text);
  const oppId = item.oppId;
  const isBusy = (n ? busy.has(`ntf:${n.id}`) : false) || (oppId !== null && (busy.has(`opp:${oppId}`) || busy.has(`task:${oppId}:qualify`)));
  const yes = async () => {
    if (n) await actions.answerNotification(n, 'approve');
    if (oppId !== null) await actions.ownerTask(oppId, 'qualify', { answer: 'yes', notification_id: n?.id ?? null }, 'Thanks. The agent researches it next.');
  };
  const no = async () => {
    if (n) await actions.answerNotification(n, 'skip');
    if (view) await actions.setStage(view.opp, 'closed', { reason: 'not a fit (owner)' });
  };
  return (
    <Frame item={item} view={view} showCompany={showCompany}
      summary={<p className="question">{question}</p>}
      actions={(
        <>
          <button type="button" className="btn btn-primary" data-action="answer-yes" disabled={isBusy} onClick={yes}>Yes, pursue it</button>
          <button type="button" className="btn btn-ghost" data-action="answer-no" disabled={isBusy} onClick={no}>No, skip it</button>
        </>
      )}>
      {detail && <p className="meta">{detail}</p>}
      {view?.match && <p className="meta">Match score {Math.round(Number(view.match.score))} · overall score {Math.round(view.opp.priority)}</p>}
    </Frame>
  );
}
