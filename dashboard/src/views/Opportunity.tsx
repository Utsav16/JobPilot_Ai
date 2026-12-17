// The opportunity page: everything the agent did for one job. Header (company, role, trust, score, stage, next
// action, job link), the owner's pending actions, the package with its approval, and seven tabs:
// Verify · Research · People · Resume · Application · Messages · Timeline.
// #opp/<id>[/<tab>] shows an opportunity; #company/<id>[/<tab>] shows a company's best opportunity, or the company
// alone (a v1 export has no opportunities).
import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { CLOSED_STAGES, STAGE_LABEL, bestOppForCompany, groupOf, packageItems, signals, type OppView } from '../lib/opportunities';
import { num } from '../lib/safe';
import type { Company, Job, OppStage, TaskType } from '../lib/types';
import { useApp } from '../store';
import { Badge, ConfirmDialog, Empty, ExtLink, StageBadge, StatusBadge, Tabs, TrustBadge, cx } from '../ui/common';
import { ActionCard } from './cards';
import { useNextUp } from './NextUp';
import { ApplicationTab, MessagesTab, PeopleTab, ResearchTab, ResumeTab, TimelineTab, VerifyTab } from './oppTabs';
import { PackagePreview, useOppView, useReview, whenText } from './parts';

export const OPP_TABS = ['verify', 'research', 'people', 'resume', 'application', 'messages', 'timeline'] as const;
export type OppTab = (typeof OPP_TABS)[number];
const TAB_LABEL: Record<OppTab, string> = { verify: 'Verify', research: 'Research', people: 'People', resume: 'Resume', application: 'Application', messages: 'Messages', timeline: 'Timeline' };

export interface OppCtx { view: OppView | null; company: Company | null; job: Job | null; companyId: number | null }

export function OpportunityView({ kind, id, sub }: { kind: 'opp' | 'company'; id: number | null; sub: string | null }) {
  const { ix, vx } = useApp();
  const oppId = useMemo(() => {
    if (id === null) return null;
    if (kind === 'opp') return vx.oppById.has(id) ? id : null;
    return bestOppForCompany(vx, id)?.id ?? null;
  }, [kind, id, vx]);
  const view = useOppView(oppId);
  const company = view?.company ?? (kind === 'company' && id !== null ? ix.companies.get(id) ?? null : null);
  const job = view?.job ?? (company ? (ix.jobsByCompany.get(company.id) ?? [])[0] ?? null : null);
  const ctx: OppCtx = { view, company, job, companyId: company?.id ?? view?.opp.company_id ?? null };
  const tab: OppTab = (OPP_TABS as readonly string[]).includes(sub ?? '') ? (sub as OppTab) : 'verify';

  if (!view && !company) {
    return (
      <section className="section">
        <h1>{kind === 'opp' ? 'Opportunity not found' : 'Company not found'}</h1>
        <Empty>It may have been removed, or the link is old. Go back to the <a href="#board">Board</a> or <a href="#next">Next up</a>.</Empty>
      </section>
    );
  }
  const others = company ? (vx.oppsByCompany.get(company.id) ?? []).filter((o) => o.id !== view?.opp.id) : [];
  const counts: Partial<Record<OppTab, number | null>> = {
    verify: view?.verification ? signals(view.verification).length : null,
    people: company ? (ix.contactsByCompany.get(company.id) ?? []).length : null,
    messages: company ? (ix.outreachByCompany.get(company.id) ?? []).filter((o) => o.status === 'draft').length : null,
  };
  return (
    <article className="opp-page" aria-labelledby="opp-h" data-opp-id={view?.opp.id ?? undefined} data-company-id={company?.id ?? undefined}>
      <OppHeader ctx={ctx} />
      {others.length > 0 && (
        <p className="meta other-opps">Also at {company!.name}: {others.map((o, i) => (
          <span key={o.id}>{i > 0 ? ', ' : ''}<a href={`#opp/${o.id}`}>{ix.jobById.get(o.job_id)?.title ?? `opportunity ${o.id}`}</a> ({STAGE_LABEL[o.stage]})</span>
        ))}</p>
      )}
      {view && <PendingForOpp view={view} />}
      {view && <PackagePanel key={view.opp.id} view={view} startCompact={sub !== null} />}
      <Tabs idBase="opp" label="Details" active={tab} onChange={(t) => { location.hash = `#${kind}/${id}/${t}`; }}
        tabs={OPP_TABS.map((t) => ({ id: t, label: TAB_LABEL[t], count: counts[t] ?? null }))} />
      <div className="tab-panel" role="tabpanel" id="opp-panel" aria-labelledby={`opp-tab-${tab}`} tabIndex={0} data-tab-panel={tab}>
        {tab === 'verify' && <VerifyTab ctx={ctx} />}
        {tab === 'research' && <ResearchTab ctx={ctx} />}
        {tab === 'people' && <PeopleTab ctx={ctx} />}
        {tab === 'resume' && <ResumeTab ctx={ctx} />}
        {tab === 'application' && <ApplicationTab ctx={ctx} />}
        {tab === 'messages' && <MessagesTab ctx={ctx} />}
        {tab === 'timeline' && <TimelineTab ctx={ctx} />}
      </div>
    </article>
  );
}

function OppHeader({ ctx }: { ctx: OppCtx }) {
  const { view, company, job } = ctx;
  const g = view ? groupOf(view.opp.stage) : null;
  return (
    <header className="opp-head">
      <nav className="crumbs" aria-label="Breadcrumb"><a href="#board">Board</a>{g ? <> <span aria-hidden="true">/</span> {g.label}</> : view && CLOSED_STAGES.includes(view.opp.stage) ? <> <span aria-hidden="true">/</span> Closed</> : null}</nav>
      <div className="opp-title-row">
        <div className="opp-title">
          <h1 id="opp-h">{view?.companyName ?? company?.name}</h1>
          <p className="opp-role">
            {view?.title ?? job?.title ?? 'No job yet'}
            {job?.location_text && <span className="meta"> · {job.location_text}</span>}
            {job && <> · <ExtLink href={job.url}>Job post</ExtLink></>}
            {company?.website && <> · <ExtLink href={company.website}>Website</ExtLink></>}
          </p>
        </div>
        {view && (
          <div className="opp-score" title="0.6 × match score + 40 × trust, 0 to 100">
            <span className="opp-score-value">{Math.round(num(view.opp.priority) ?? 0)}</span>
            <span className="meta">score</span>
          </div>
        )}
      </div>
      {view ? (
        <>
          <div className="opp-badges">
            <StageBadge stage={view.opp.stage} />
            <TrustBadge trust={view.trust} />
            {view.match && <Badge tone="neutral" icon="" title="Match score from screening">Match {Math.round(num(view.match.score) ?? 0)}</Badge>}
            {view.autonomy === 'approve_each' && <Badge tone="info" icon="">Approve item by item</Badge>}
          </div>
          <p className={cx('opp-next', view.needsYou && 'opp-next-needs')}>{view.needsYou ?? view.next}</p>
          <OppMenu view={view} />
        </>
      ) : (
        <p className="meta">The agent has not opened an opportunity for this company yet. What it knows is below.</p>
      )}
    </header>
  );
}

const ASK: { type: TaskType; label: string; done: string }[] = [
  { type: 'verify', label: 'Check the job again', done: 'Asked the agent to check the job again.' },
  { type: 'research', label: 'Research the company again', done: 'Asked the agent to research the company again.' },
  { type: 'find_people', label: 'Look for people again', done: 'Asked the agent to look for people again.' },
  { type: 'prepare', label: 'Prepare the package again', done: 'Asked the agent to prepare the package again.' },
];
const MOVES: { stage: OppStage; label: string; hint: string }[] = [
  { stage: 'interviewing', label: 'Interviewing', hint: 'You have an interview. The agent stops sending follow-ups.' },
  { stage: 'offer', label: 'Offer', hint: 'They made you an offer.' },
  { stage: 'rejected', label: 'Rejected', hint: 'They said no.' },
  { stage: 'closed', label: 'Closed', hint: 'You are not pursuing it any more. Nothing more is sent.' },
  { stage: 'blocked', label: 'Paused', hint: 'Pause the agent on this job. It waits for you.' },
];

function OppMenu({ view }: { view: OppView }) {
  const { db, actions, busy } = useApp();
  const [target, setTarget] = useState<OppStage | null>(null);
  const [reason, setReason] = useState('');
  const [when, setWhen] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const isBusy = busy.has(`opp:${view.opp.id}`);
  const queued = new Set(db.tasks.filter((t) => t.opportunity_id === view.opp.id && (t.status === 'queued' || t.status === 'running')).map((t) => t.type));
  const move = MOVES.find((m) => m.stage === target);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!target) return;
    let at: string | null = null;
    if (target === 'interviewing' && when) {
      const d = new Date(when);
      if (!Number.isFinite(d.getTime())) { setErr('Pick a valid date and time.'); return; }
      at = d.toISOString();
    }
    setErr(null);
    if (await actions.setStage(view.opp, target, { reason: reason.trim() || null, text: reason.trim(), at })) { setTarget(null); setReason(''); setWhen(''); }
  };
  return (
    <div className="opp-menu">
      <details className="menu" data-role="opp-menu">
        <summary className="btn btn-sm">More actions</summary>
        <div className="menu-panel">
          <p className="menu-h">Update the stage</p>
          <div className="menu-row">
            {MOVES.filter((m) => m.stage !== view.opp.stage).map((m) => (
              <button key={m.stage} type="button" className="btn btn-sm" data-action={`stage-${m.stage}`} onClick={(e) => { setTarget(m.stage); (e.currentTarget.closest('details') as HTMLDetailsElement | null)?.removeAttribute('open'); }}>{m.label}</button>
            ))}
          </div>
          <p className="menu-h">Ask the agent</p>
          <div className="menu-row">
            {ASK.map((a) => (
              <button key={a.type} type="button" className="btn btn-sm" data-action={`task-${a.type}`} disabled={queued.has(a.type) || busy.has(`task:${view.opp.id}:${a.type}`)}
                onClick={() => actions.ownerTask(view.opp.id, a.type, { reason: 'asked from the dashboard' }, a.done)}>
                {a.label}{queued.has(a.type) ? ' (queued)' : ''}
              </button>
            ))}
          </div>
          <p className="meta">The agent picks these up on its next cycle. It never sends or submits anything that is not approved.</p>
        </div>
      </details>
      <ConfirmDialog open={target !== null} title={`Move to ${move?.label ?? ''}?`} confirmLabel="Save" busy={isBusy} actionId="stage" onCancel={() => setTarget(null)} onConfirm={() => void save({ preventDefault() {} } as FormEvent)}>
        <p>{move?.hint}</p>
        <form onSubmit={save} className="dialog-form">
          {target === 'interviewing' && (
            <label className="field">
              <span className="field-label">When is the interview? (optional)</span>
              <input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} data-field="stage-when" />
            </label>
          )}
          <label className="field">
            <span className="field-label">{target === 'closed' || target === 'rejected' || target === 'blocked' ? 'Reason (optional)' : 'Note (optional)'}</span>
            <input type="text" value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} data-field="stage-reason" />
          </label>
          {err && <p className="field-error" role="alert">{err}</p>}
        </form>
      </ConfirmDialog>
    </div>
  );
}

function PendingForOpp({ view }: { view: OppView }) {
  const items = useNextUp().filter((i) => i.oppId === view.opp.id && i.kind !== 'approve');
  if (!items.length) return null;
  return (
    <section className="opp-pending" aria-label="Waiting for you">
      {items.map((it) => <ActionCard key={it.key} item={it} showCompany={false} />)}
    </section>
  );
}

function PackagePanel({ view, startCompact }: { view: OppView; startCompact: boolean }) {
  const { actions, busy, now, tz } = useApp();
  const review = useReview(view.opp);
  const [confirm, setConfirm] = useState(false);
  const [skipping, setSkipping] = useState(false);
  const [open, setOpen] = useState(!startCompact);
  // Fold the details away once the owner moves into a tab; the approve button stays.
  useEffect(() => { if (startCompact) setOpen(false); }, [startCompact]);
  if (!review || view.pkg.empty) return null;
  const o = view.opp;
  const waiting = o.stage === 'awaiting_approval' && !o.approved_at;
  const each = view.autonomy === 'approve_each';
  const isBusy = busy.has(`opp:${o.id}`);
  const items = packageItems(view.pkg);
  const status = waiting ? 'Waiting for your approval'
    : o.approved_at ? `Approved ${whenText(o.approved_at, now, tz)}`
      : o.stage === 'prepared' ? 'Being checked; the agent asks you when it is ready'
        : CLOSED_STAGES.includes(o.stage) ? 'Not used' : 'Not approved';
  return (
    <section className={cx('card package', waiting && 'package-waiting')} aria-labelledby="pkg-h" data-role="package" data-approved={o.approved_at ? '1' : '0'}>
      <div className="package-head">
        <h2 id="pkg-h">The package</h2>
        <Badge tone={waiting ? 'info' : o.approved_at ? 'good' : 'neutral'}>{status}</Badge>
        <span className="spacer" />
        <button type="button" className="btn btn-ghost btn-sm" aria-expanded={open} data-action="toggle-package" onClick={() => setOpen((v) => !v)}>{open ? 'Hide details' : 'Show what is in it'}</button>
      </div>
      {!open ? (
        <div className="row package-actions">
          <span className="meta">{items.length} item{items.length === 1 ? '' : 's'}{review.issues.length ? ` · ${review.issues.length} check${review.issues.length === 1 ? '' : 's'} to look at` : ' · every check passed'}</span>
          {waiting && !each && <button type="button" className="btn btn-primary btn-sm" data-action="approve-package" disabled={isBusy} onClick={() => (review.issues.length ? setConfirm(true) : void actions.approvePackage(o.id))}>Approve package</button>}
          {waiting && each && <button type="button" className="btn btn-primary btn-sm" onClick={() => setOpen(true)}>Decide each item</button>}
        </div>
      ) : waiting && each ? (
        <>
          <p className="meta">You chose to approve every item on its own. When every item is approved or skipped, the agent goes ahead with the approved ones.</p>
          <ul className="decide-list" data-role="decide-items">
            {items.map((it) => (
              <li key={`${it.kind}:${it.id}`} className="decide-row" data-item-kind={it.kind} data-item-id={it.id}>
                <span className="decide-title">{it.title}</span>
                <StatusBadge status={it.status} />
                {it.pending ? (
                  <span className="row">
                    <button type="button" className="btn btn-primary btn-sm" data-action="approve-item" disabled={isBusy} onClick={() => actions.decideItem(o.id, { kind: it.kind, id: it.id }, 'approve')}>Approve</button>
                    <button type="button" className="btn btn-ghost btn-sm" data-action="skip-item" disabled={isBusy} onClick={() => actions.decideItem(o.id, { kind: it.kind, id: it.id }, 'skip')}>Skip</button>
                  </span>
                ) : <span className="meta">decided</span>}
              </li>
            ))}
          </ul>
          <PackagePreview review={review} />
        </>
      ) : (
        <>
          <PackagePreview review={review} compact={!waiting} />
          {waiting && (
            skipping ? (
              <div className="inline-confirm" role="group" aria-label="Skip this company">
                <span>Skip it? Nothing is sent and the opportunity is closed.</span>
                <button type="button" className="btn btn-danger btn-sm" data-action="skip-package-confirm" disabled={isBusy} onClick={async () => { if (await actions.skipPackage(o.id)) setSkipping(false); }}>Skip it</button>
                <button type="button" className="btn btn-sm" onClick={() => setSkipping(false)}>Keep</button>
              </div>
            ) : (
              <div className="row package-actions">
                <button type="button" className="btn btn-primary" data-action="approve-package" disabled={isBusy} onClick={() => (review.issues.length ? setConfirm(true) : void actions.approvePackage(o.id))}>{isBusy ? 'Approving…' : 'Approve package'}</button>
                <button type="button" className="btn btn-ghost" data-action="skip-package" disabled={isBusy} onClick={() => setSkipping(true)}>Skip</button>
                <span className="meta">Edit a draft in the Messages or Application tab first if you want to change it.</span>
              </div>
            )
          )}
        </>
      )}
      <ConfirmDialog open={confirm} title="Approve with failed checks?" confirmLabel="Approve anyway" tone="danger" busy={isBusy} actionId="approve-anyway-page"
        onCancel={() => setConfirm(false)} onConfirm={async () => { if (await actions.approvePackage(o.id)) setConfirm(false); }}>
        <ul>{review.issues.map((t, i) => <li key={i}>{t}</li>)}</ul>
      </ConfirmDialog>
    </section>
  );
}
