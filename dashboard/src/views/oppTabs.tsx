// The opportunity page's tabs. Each reads the shared tables through the view models in lib/, renders untrusted text
// as text and links through ExtLink, and offers only the owner writes of CONTRACTS §7 + §11.
import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { feed, taskSentence, upcoming } from '../lib/activity';
import { applicationChecks, formFields, isAgentWritten, resumeChecks, type FormField } from '../lib/approvals';
import { pct, signals, taskPhrase } from '../lib/opportunities';
import { inboundAddresses, recipientCheck } from '../lib/recipients';
import { asArray, asStringArray, isRecord, label, num, rawUrlOf, safeUrl, toText, urlOf } from '../lib/safe';
import { fmtDateTime, fmtDay, parseTime } from '../lib/time';
import type { Artifact, Contact, Outreach, ResumeVersion } from '../lib/types';
import { useApp } from '../store';
import { Badge, EmailStatusBadge, Empty, ExtLink, LongText, PathText, Section, StatusBadge, TrustBadge, cx } from '../ui/common';
import type { OppCtx } from './Opportunity';
import { AppLink, CheckMark, DraftMessage, whenText } from './parts';

function AskButton({ oppId, type, label: text, done }: { oppId: number | undefined; type: 'verify' | 'research' | 'find_people' | 'prepare' | 'qualify'; label: string; done: string }) {
  const { actions, busy, db } = useApp();
  if (oppId === undefined) return null;
  const queued = db.tasks.some((t) => t.opportunity_id === oppId && t.type === type && (t.status === 'queued' || t.status === 'running'));
  return (
    <button type="button" className="btn btn-sm" data-action={`ask-${type}`} disabled={queued || busy.has(`task:${oppId}:${type}`)} onClick={() => actions.ownerTask(oppId, type, { reason: 'asked from the dashboard' }, done)}>
      {queued ? `${text} (queued)` : text}
    </button>
  );
}

// ------------------------------------------------------------------ Verify

export function VerifyTab({ ctx }: { ctx: OppCtx }) {
  const { actions, busy, tz, now } = useApp();
  const v = ctx.view?.verification ?? null;
  const view = ctx.view;
  if (!v) {
    return (
      <Section title="Is this job real?" className="card" actions={<AskButton oppId={view?.opp.id} type="verify" label="Check now" done="Asked the agent to check the job." />}>
        <Empty>Not checked yet. The agent checks every job (company domain, job board, posting age, pay, scam phrases, news) before spending time on it.</Empty>
      </Section>
    );
  }
  const list = signals(v);
  const canOverride = !!view && (v.verdict === 'suspicious' || v.verdict === 'unknown') && ['blocked', 'verified'].includes(view.opp.stage);
  return (
    <Section title="Is this job real?" className="card verify" actions={<AskButton oppId={view?.opp.id} type="verify" label="Check again" done="Asked the agent to check the job again." />}>
      <div className="verdict">
        <TrustBadge trust={view!.trust} />
        <span className="trust-meter" aria-hidden="true"><span className={cx('trust-fill', `tone-${view!.trust.tone}`)} style={{ width: `${Math.round((num(v.score) ?? 0) * 100)}%` }} /></span>
        <span className="meta">Trust {pct(num(v.score))} · checked {whenText(v.checked_at, now, tz)}</span>
      </div>
      <p>{view!.trust.text}</p>
      <p className="meta">How it decides: 75% or more looks real; 45% to 75% is suspicious and waits for you; hard scam signals (fees, payment, Telegram-only contact) close it; too little information is “unclear” and is never approved automatically.</p>
      {canOverride && (
        <div className="row">
          <button type="button" className="btn btn-primary btn-sm" data-action="override-verification" disabled={busy.has(`task:${view!.opp.id}:qualify`)}
            onClick={() => actions.ownerTask(view!.opp.id, 'qualify', { override: 'verification' }, 'Thanks. The agent continues with this job.')}>It's real, continue</button>
          <span className="meta">Tells the agent to go on despite the checks.</span>
        </div>
      )}
      <div className="table-wrap">
        <table className="table signals" data-role="signals">
          <thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col" className="num">Effect</th><th scope="col">Evidence</th></tr></thead>
          <tbody>
            {list.map((s, i) => (
              <tr key={i} data-signal={s.signal}>
                <th scope="row">{s.label}</th>
                <td>{s.value}</td>
                <td className="num">
                  {s.weight === null ? '—' : s.weight > 0
                    ? <span className="weight weight-up"><span aria-hidden="true">▲</span> +{s.weight.toFixed(2)}</span>
                    : s.weight < 0 ? <span className="weight weight-down"><span aria-hidden="true">▼</span> {s.weight.toFixed(2)}</span>
                      : <span className="weight">0</span>}
                </td>
                <td>{s.evidence ? <ExtLink href={s.evidence}>evidence</ExtLink> : <span className="meta">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

// ------------------------------------------------------------------ Research

function BriefItem({ item }: { item: unknown }) {
  const { tz, now } = useApp();
  const text = toText(item);
  const url = urlOf(item);
  const raw = rawUrlOf(item);
  const rawDate = isRecord(item) ? toText(item.date) : '';
  const date = rawDate && parseTime(rawDate) !== null ? fmtDay(rawDate.length === 10 ? rawDate + 'T12:00:00Z' : rawDate, tz, now) : rawDate;
  const fact = isRecord(item) ? toText(item.fact_id) : '';
  const role = isRecord(item) && item.name ? toText(item.role) : '';
  return (
    <li>
      {url ? <ExtLink href={url}>{text || url}</ExtLink> : raw && /^[a-z]+:/i.test(raw) ? <ExtLink href={raw}>{text || 'link'}</ExtLink> : <span>{text || '—'}</span>}
      {role && <span className="meta">, {role}</span>}
      {date && <span className="meta"> · {date}</span>}
      {fact && <Badge tone="good" title="Backed by this fact in your facts file">fact {fact}</Badge>}
    </li>
  );
}

export function ResearchTab({ ctx }: { ctx: OppCtx }) {
  const { ix, tz, now } = useApp();
  const cid = ctx.companyId;
  const brief = cid !== null ? (ix.briefsByCompany.get(cid) ?? [])[0] : undefined;
  const c = ctx.company;
  const funding = c && isRecord(c.funding) ? c.funding : null;
  const amount = num(funding?.amount_usd);
  return (
    <div className="tab-stack">
      <Section title="What the agent learned" className="card brief" actions={<AskButton oppId={ctx.view?.opp.id} type="research" label="Research again" done="Asked the agent to research the company again." />}>
        {c && (
          <dl className="facts-grid">
            <div><dt>Stage</dt><dd>{label(c.stage) || '—'}{amount !== null ? ` · $${(amount / 1e6).toFixed(1)}M` : ''}</dd></div>
            <div><dt>Based in</dt><dd>{c.hq ?? '—'}</dd></div>
            <div><dt>Remote</dt><dd>{c.remote_policy ?? '—'}</dd></div>
            <div><dt>Size</dt><dd>{c.size_hint ?? '—'}</dd></div>
          </dl>
        )}
        {!brief ? <Empty>No research brief yet. The agent writes one (with every source) after the job is checked and worth pursuing.</Empty> : (
          <>
            <p className="meta">Written {whenText(brief.created_at, now, tz)}{brief.model ? ` by ${brief.model}` : ''}</p>
            <p className="brief-summary">{brief.summary}</p>
            {brief.product && <p><strong>Product:</strong> {brief.product}</p>}
            <div className="brief-grid">
              {([['Recent', brief.recent], ['Problems this role would solve', brief.problems], ['Team', brief.team], ['Why you fit', brief.fit]] as const).map(([title, items]) => asArray(items).length > 0 && (
                <div className="brief-block" key={title}><h3>{title}</h3><ul className="brief-list">{asArray(items).map((it, i) => <BriefItem key={i} item={it} />)}</ul></div>
              ))}
            </div>
            <div className="brief-block">
              <h3>Sources <span className="count">{asArray(brief.sources).length}</span></h3>
              <ol className="sources">
                {asArray(brief.sources).map((s, i) => {
                  const raw = rawUrlOf(s) ?? toText(s);
                  return <li key={i}><ExtLink href={raw}>{(safeUrl(raw) ?? raw).replace(/^https?:\/\//, '').slice(0, 90) || 'source'}</ExtLink></li>;
                })}
              </ol>
            </div>
          </>
        )}
      </Section>
      {cid !== null && <ArtifactsSection companyId={cid} packageArtifact={ctx.view?.pkg.artifact?.id ?? null} />}
    </div>
  );
}

function RepoForm({ a }: { a: Artifact }) {
  const { actions, busy } = useApp();
  const [url, setUrl] = useState(a.repo_url ?? '');
  const [err, setErr] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const v = url.trim();
    if (v && !safeUrl(v)) { setErr('Use a full web link, e.g. https://github.com/you/repo'); return; }
    setErr(null);
    await actions.setRepoUrl(a, v || null);
  };
  return (
    <form className="repo-form" onSubmit={submit}>
      <label className="field-inline grow">
        <span>Repo link</span>
        <input type="url" value={url} placeholder="https://github.com/…" onChange={(e) => setUrl(e.target.value)} />
      </label>
      <button type="submit" className="btn btn-sm" disabled={busy.has(`artifact:${a.id}`) || url.trim() === (a.repo_url ?? '')}>Save link</button>
      {err && <p className="field-error" role="alert">{err}</p>}
    </form>
  );
}

function ArtifactsSection({ companyId, packageArtifact }: { companyId: number; packageArtifact: number | null }) {
  const { ix, actions, busy } = useApp();
  const arts = [...(ix.artifactsByCompany.get(companyId) ?? [])].sort((a, b) => Number(b.id === packageArtifact) - Number(a.id === packageArtifact) || a.id - b.id);
  return (
    <Section title="Proof-of-work ideas" count={arts.length} className="card" sub="Small, company-specific projects that show what you would do there.">
      {arts.length === 0 ? <Empty>No ideas yet.</Empty> : (
        <ul className="artifacts">
          {arts.map((a) => {
            const isBusy = busy.has(`artifact:${a.id}`);
            return (
              <li key={a.id} className="artifact" data-artifact-id={a.id}>
                <div className="card-head">
                  <h3>{a.title}</h3>
                  <span className="row">{a.id === packageArtifact && <Badge tone="info" icon="">In the package</Badge>}<StatusBadge status={a.status} /></span>
                </div>
                <p>{a.idea}</p>
                {a.why && <p className="meta">Why: {a.why}</p>}
                <p className="meta">
                  {num(a.effort_hours) !== null ? `About ${num(a.effort_hours)} hours` : 'Effort not estimated'}
                  {a.repo_url && <> · <ExtLink href={a.repo_url}>Repo</ExtLink></>}
                  {a.demo_url && <> · <ExtLink href={a.demo_url}>Demo</ExtLink></>}
                </p>
                <div className="row">
                  {(a.status === 'proposed' || a.status === 'dropped') && <button type="button" className="btn btn-sm" disabled={isBusy} onClick={() => actions.setArtifactStatus(a, 'chosen')}>Choose</button>}
                  {(a.status === 'chosen' || a.status === 'scaffolded') && <button type="button" className="btn btn-sm" disabled={isBusy} onClick={() => actions.setArtifactStatus(a, 'built')}>Mark built</button>}
                  {['proposed', 'chosen', 'scaffolded', 'built'].includes(a.status) && <button type="button" className="btn btn-ghost btn-sm" disabled={isBusy} onClick={() => actions.setArtifactStatus(a, 'dropped')}>Drop</button>}
                </div>
                {a.status !== 'dropped' && a.status !== 'proposed' && <RepoForm a={a} />}
              </li>
            );
          })}
        </ul>
      )}
    </Section>
  );
}

// ------------------------------------------------------------------ People

function profileLinks(c: Contact): { url: string; title: string; note: string }[] {
  const out = asArray(c.profile_urls).map((p) => {
    if (typeof p === 'string') return { url: p, title: p.replace(/^https?:\/\//, ''), note: '' };
    if (isRecord(p)) return { url: toText(p.url), title: toText(p.title) || toText(p.url).replace(/^https?:\/\//, ''), note: toText(p.source ?? p.snippet) };
    return { url: '', title: '', note: '' };
  }).filter((p) => p.url);
  if (c.linkedin_url && !out.some((p) => p.url === c.linkedin_url)) out.push({ url: c.linkedin_url, title: 'LinkedIn profile', note: '' });
  return out;
}

export function PeopleTab({ ctx }: { ctx: OppCtx }) {
  const { db, ix } = useApp();
  const cid = ctx.companyId;
  const pkg = ctx.view?.pkg;
  const inPkg = useMemo(() => {
    const m = new Map<number, string[]>();
    for (const o of [...(pkg?.emails ?? []), ...(pkg?.linkedin ?? [])]) {
      if (o.contact_id === null) continue;
      m.set(o.contact_id, [...(m.get(o.contact_id) ?? []), o.channel === 'linkedin_manual' ? 'LinkedIn message' : label(o.channel).toLowerCase()]);
    }
    return m;
  }, [pkg]);
  const inbound = useMemo(() => inboundAddresses(db), [db]);
  const people = useMemo(() => [...(cid !== null ? ix.contactsByCompany.get(cid) ?? [] : [])].sort((a, b) =>
    Number(inPkg.has(b.id)) - Number(inPkg.has(a.id)) || Number(!!b.is_founder) - Number(!!a.is_founder)
    || Number(b.email_status === 'verified') - Number(a.email_status === 'verified') || (a.name ?? '').localeCompare(b.name ?? '')), [cid, ix, inPkg]);
  const linkedin = cid !== null ? (ix.outreachByCompany.get(cid) ?? []).filter((o) => o.channel === 'linkedin_manual' && o.status !== 'cancelled') : [];
  return (
    <div className="tab-stack">
      <Section title="People" count={people.length} className="card" sub="Founders, hiring managers and recruiters the agent found, with where each fact came from."
        actions={<AskButton oppId={ctx.view?.opp.id} type="find_people" label="Look again" done="Asked the agent to look for people again." />}>
        {people.length === 0 ? <Empty>Nobody found yet. That is fine: the package then has no cold email.</Empty> : (
          <ul className="people">
            {people.map((c) => {
              const check = c.email ? recipientCheck(db, { contact_id: c.id, to_email: c.email }, inbound) : null;
              const links = profileLinks(c);
              const conf = num(c.email_confidence);
              return (
                <li key={c.id} className="person" data-contact-id={c.id} data-email-status={c.email_status ?? 'unknown'}>
                  <div className="person-head">
                    <h3>{c.name ?? 'Unnamed'}</h3>
                    <span className="meta">{c.title ?? c.role ?? ''}</span>
                    {c.is_founder && <Badge tone="info" icon="★">Founder</Badge>}
                    {inPkg.has(c.id) && <Badge tone="good" icon="✉">In the package: {inPkg.get(c.id)!.join(', ')}</Badge>}
                    {c.warm_path && <Badge tone="good" icon="↔">Warm path: {c.warm_path}</Badge>}
                  </div>
                  <p className="person-email">
                    {c.email ? <code>{c.email}</code> : <span className="meta">No email address</span>}
                    {' '}<EmailStatusBadge status={c.email_status ?? 'unknown'} />
                    {conf !== null && <span className="meta"> · confidence {pct(conf)}</span>}
                    {(c.email_source || c.source) && <span className="meta"> · from {sourceName(c.email_source || c.source)}</span>}
                  </p>
                  {check && !check.ok && c.email && <p className="meta">Not emailed: {check.reason}.</p>}
                  {asArray(c.evidence).length > 0 && (
                    <ul className="evidence">
                      {asArray(c.evidence).filter(isRecord).map((e, i) => (
                        <li key={i}>{toText(e.note) || 'Evidence'}{e.url ? <> · <ExtLink href={e.url}>source</ExtLink></> : null}</li>
                      ))}
                    </ul>
                  )}
                  {links.length > 0 && (
                    <p className="profile-links">
                      Public pages: {links.map((p, i) => <span key={i}>{i > 0 ? ' · ' : ''}<ExtLink href={p.url}>{p.title}</ExtLink></span>)}
                      <span className="meta"> (open them yourself; the agent never visits LinkedIn)</span>
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Section>
      {linkedin.length > 0 && (
        <Section title="LinkedIn messages to paste" count={linkedin.length} className="card" sub="Nothing is ever sent to LinkedIn. Copy a message and paste it yourself.">
          {linkedin.map((o) => <DraftMessage key={o.id} o={o} canDecide={!isPackageItem(ctx, o)} decideNote="Approve it with the package above." />)}
        </Section>
      )}
    </div>
  );
}

const SOURCE_NAME: Record<string, string> = {
  team_page: "the company's team page", connections_csv: 'your LinkedIn export', hunter: 'an email verifier', 'pattern+mx': 'a pattern guess',
  pattern: 'a pattern guess', reply: 'their email to you', search: 'web search', owner: 'you', manual: 'you', job_post: 'the job post',
};
function sourceName(s: string | null | undefined): string {
  return s ? SOURCE_NAME[s] ?? label(s).toLowerCase() : '';
}

function isPackageItem(ctx: OppCtx, o: Outreach): boolean {
  const p = ctx.view?.pkg;
  if (!p) return false;
  return [...p.emails, ...p.linkedin].some((x) => x.id === o.id) && ctx.view!.opp.stage === 'awaiting_approval' && !ctx.view!.opp.approved_at;
}

// ------------------------------------------------------------------ Resume

export function ResumeTab({ ctx }: { ctx: OppCtx }) {
  const { db, adapter, tz, now } = useApp();
  const jobId = ctx.view?.opp.job_id ?? ctx.job?.id ?? null;
  const versions = useMemo(() => db.resume_versions.filter((r) => r.job_id === jobId).sort((a, b) => b.created_at.localeCompare(a.created_at)), [db.resume_versions, jobId]);
  const r: ResumeVersion | null = ctx.view?.pkg.resume ?? versions[0] ?? null;
  const [linkErr, setLinkErr] = useState<string | null>(null);
  if (!r) {
    return (
      <Section title="Resume" className="card" actions={<AskButton oppId={ctx.view?.opp.id} type="prepare" label="Prepare it" done="Asked the agent to prepare the package." />}>
        <Empty>No tailored resume yet. The agent makes one per job, only from your facts: it reorders and rewrites, never adds new numbers or skills.</Empty>
      </Section>
    );
  }
  const ch = resumeChecks(r);
  const total = ch.present.length + ch.missing.length;
  const openPdf = async () => {
    setLinkErr(null);
    try {
      const url = await adapter.fileLink?.(r.storage_path ?? '');
      if (url) window.open(url, '_blank', 'noopener,noreferrer');
      else setLinkErr('No file link is available.');
    } catch (e) {
      setLinkErr(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <div className="tab-stack">
      <Section title={`Resume ${r.version}`} className="card resume" sub={`Tailored for this job ${whenText(r.created_at, now, tz)} · ${label(r.family) || 'any'} family`}
        actions={<StatusBadge status={r.status} />}>
        <div className="brief-grid">
          <div className="brief-block">
            <h3>What changed, in plain words</h3>
            {asStringArray(r.changes).length === 0 ? <Empty>No changes listed.</Empty> : <ul className="change-list">{asStringArray(r.changes).map((c, i) => <li key={i}>{c}</li>)}</ul>}
          </div>
          <div className="brief-block">
            <h3>Keywords from the job post</h3>
            <p className="meta">{ch.present.length} of {total} covered by your facts.</p>
            <ul className="chips">
              {ch.present.map((k) => <li key={k} className="chip chip-good"><span aria-hidden="true">✓</span> {k}</li>)}
              {ch.missing.map((k) => <li key={k} className="chip chip-missing" title="Not in your facts. Add it to facts.yaml only if it is true."><span aria-hidden="true">○</span> {k}</li>)}
            </ul>
            {ch.missing.length > 0 && <p className="meta">Missing keywords are suggestions: add them to facts.yaml only if they are true. The agent never adds them on its own.</p>}
          </div>
          <div className="brief-block">
            <h3>Checks</h3>
            <ul className="check-list">
              <li><CheckMark ok={ch.factsOk} /><span>Every line comes from your facts{ch.unsupported.length ? `: ${ch.unsupported.join('; ')}` : ''}</span></li>
              <li><CheckMark ok={ch.numbersOk} /><span>Every number matches your facts</span></li>
              <li><CheckMark ok={ch.pages === null ? null : ch.pages <= 1} /><span>One page{ch.pages !== null && ch.pages > 1 ? ` (it has ${ch.pages})` : ''}</span></li>
            </ul>
            <p className="meta">Facts used: {asStringArray(r.fact_ids).map((f) => <code key={f} className="fact-id">{f}</code>)}</p>
          </div>
          <div className="brief-block">
            <h3>Files</h3>
            <p>PDF: <PathText path={r.pdf_path} what="PDF" /></p>
            <p>Preview (HTML): <PathText path={r.html_path} what="HTML preview" /></p>
            {r.storage_path && adapter.kind === 'live' && adapter.fileLink && <p><button type="button" className="btn btn-sm" onClick={openPdf}>Open the PDF</button> {linkErr && <span className="field-error">{linkErr}</span>}</p>}
            {adapter.kind === 'demo' && <p className="meta">Files are on the computer that runs the agent. In the live dashboard, uploaded resumes open from here.</p>}
          </div>
        </div>
      </Section>
      {versions.length > 1 && (
        <Section title="Other versions for this job" count={versions.length - 1} className="card">
          <ul className="list">{versions.filter((v) => v.id !== r.id).map((v) => <li key={v.id} className="list-row"><span className="grow">{v.version}</span><StatusBadge status={v.status} /><span className="meta">{fmtDay(v.created_at, tz, now)}</span></li>)}</ul>
        </Section>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Application

export function ApplicationTab({ ctx }: { ctx: OppCtx }) {
  const { actions, busy, tz, now } = useApp();
  const a = ctx.view?.application ?? null;
  const [editing, setEditing] = useState(false);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [cover, setCover] = useState('');
  const fields = useMemo(() => (a ? formFields(a.fields) : []), [a]);
  useEffect(() => {
    if (!editing && a) { setAnswers(Object.fromEntries(fields.map((f) => [f.name, f.answer]))); setCover(a.cover_letter ?? ''); }
  }, [a, fields, editing]);
  if (!a) {
    return (
      <Section title="Application" className="card">
        <Empty>No application form for this job yet. The agent fills the company's own form (Greenhouse, Lever, Ashby, …) when it prepares the package.</Empty>
      </Section>
    );
  }
  const ch = applicationChecks(a);
  const canEdit = a.status === 'prepared';
  const isBusy = busy.has(`app:${a.id}`);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    const raw = asArray(a.fields).filter(isRecord);
    const next = raw.map((f, i) => {
      const ff: FormField = fields[i];
      const v = answers[ff.name] ?? ff.answer;
      return v === ff.answer ? f : { ...f, answer: v, source: 'owner', fact_ids: [] };
    });
    if (await actions.saveApplication(a, next, cover.trim() ? cover : null)) setEditing(false);
  };
  return (
    <div className="tab-stack">
      <Section title={`${label(a.ats)} application`} className="card application" actions={<StatusBadge status={a.status} />}
        sub={<>Form: <ExtLink href={a.form_url}>{a.form_url.replace(/^https?:\/\//, '').slice(0, 70)}</ExtLink>{a.submitted_at ? ` · submitted ${fmtDateTime(a.submitted_at, tz, now)}` : ''}{a.confirmation ? ` · ${a.confirmation}` : ''}</>}>
        {a.error && <p className={cx(/^dry run/i.test(a.error) ? 'note' : 'issues')}>{/^dry run/i.test(a.error) ? 'Dry run: the form was filled and screenshotted, not submitted (real submissions are off).' : a.error}</p>}
        {a.screenshot_path && <p>Screenshot: <PathText path={a.screenshot_path} what="Screenshot" /></p>}
        <ul className="check-list">
          <li><CheckMark ok={ch.any ? ch.unsupported.length === 0 : null} /><span>Every written answer is backed by your facts{ch.unsupported.length ? `: ${ch.unsupported.join('; ')}` : ''}</span></li>
          <li><CheckMark ok={ch.any ? ch.unknownRequired.length === 0 : null} /><span>{ch.unknownRequired.length ? `The agent could not answer: ${ch.unknownRequired.join(', ')}` : 'Every required question has an answer'}</span></li>
          {ch.notes.map((n, i) => <li key={i} className="meta"><CheckMark ok={null} /><span>{n}</span></li>)}
        </ul>
        <form onSubmit={save} className="answers-form">
          <div className="table-wrap">
            <table className="table answers" data-role="answers">
              <thead><tr><th scope="col">Question</th><th scope="col">Answer</th><th scope="col">Where it came from</th></tr></thead>
              <tbody>
                {fields.map((f) => (
                  <tr key={f.name} data-field-name={f.name}>
                    <th scope="row">{f.label}{f.required && <span className="req" title="Required"> *</span>}</th>
                    <td>
                      {editing && f.type !== 'file' ? (
                        f.options.length ? (
                          <select value={answers[f.name] ?? ''} onChange={(e) => setAnswers({ ...answers, [f.name]: e.target.value })} aria-label={f.label}>
                            {!f.options.includes(answers[f.name] ?? '') && <option value={answers[f.name] ?? ''}>{answers[f.name] || '(empty)'}</option>}
                            {f.options.map((o) => <option key={o} value={o}>{o}</option>)}
                          </select>
                        ) : f.type === 'textarea' ? (
                          <textarea rows={4} value={answers[f.name] ?? ''} onChange={(e) => setAnswers({ ...answers, [f.name]: e.target.value })} aria-label={f.label} />
                        ) : (
                          <input type="text" value={answers[f.name] ?? ''} onChange={(e) => setAnswers({ ...answers, [f.name]: e.target.value })} aria-label={f.label} />
                        )
                      ) : f.answer ? (
                        f.type === 'url' && safeUrl(f.answer) ? <ExtLink href={f.answer}>{f.answer.replace(/^https?:\/\//, '')}</ExtLink> : <span className="pre">{f.answer}</span>
                      ) : <span className="meta">{f.required ? 'Empty (required)' : 'Empty'}</span>}
                    </td>
                    <td className="meta">
                      {sourceText(f.source)}
                      {f.fact_ids.length > 0 && <> · {f.fact_ids.map((x) => <code key={x} className="fact-id">{x}</code>)}</>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="field">
            <span className="field-label">Cover letter</span>
            {editing ? <textarea rows={8} value={cover} onChange={(e) => setCover(e.target.value)} aria-label="Cover letter" /> : a.cover_letter ? <LongText text={a.cover_letter} lines={6} /> : <span className="meta">None</span>}
          </div>
          <div className="row">
            {canEdit && !editing && <button type="button" className="btn btn-sm" data-action="edit-answers" onClick={() => setEditing(true)}>Edit answers</button>}
            {editing && <>
              <button type="submit" className="btn btn-primary btn-sm" data-action="save-answers" disabled={isBusy}>{isBusy ? 'Saving…' : 'Save answers'}</button>
              <button type="button" className="btn btn-sm" onClick={() => setEditing(false)}>Cancel</button>
              <span className="meta">Your edits are marked as your own words.</span>
            </>}
            {!canEdit && <span className="meta">{a.status === 'submitted' ? 'Submitted: read-only.' : 'Answers can be edited while the application is waiting for review.'}</span>}
          </div>
        </form>
      </Section>
    </div>
  );
}

function sourceText(s: string): string {
  if (!s) return '—';
  if (isAgentWritten(s)) return 'written by the agent from your facts';
  if (s === 'owner') return 'you';
  if (/answers\.yaml/.test(s)) return s.includes('EEO') ? 'your answers file (default: decline)' : 'your answers file';
  if (/facts/.test(s)) return 'your facts';
  return s;
}

// ------------------------------------------------------------------ Messages

export function MessagesTab({ ctx }: { ctx: OppCtx }) {
  const { ix, tz, now } = useApp();
  const cid = ctx.companyId;
  const outreach = cid !== null ? ix.outreachByCompany.get(cid) ?? [] : [];
  const drafts = outreach.filter((o) => o.status === 'draft');
  const history = [...outreach.filter((o) => o.status !== 'draft')].sort((a, b) => (b.sent_at ?? b.updated_at ?? '').localeCompare(a.sent_at ?? a.updated_at ?? ''));
  const msgs = cid !== null ? ix.messagesByCompany.get(cid) ?? [] : [];
  const each = ctx.view?.autonomy === 'approve_each';
  return (
    <div className="tab-stack">
      <Section title="Drafts" count={drafts.length} className="card" sub="Edit a draft while it is a draft. Package messages are approved with the package; replies and follow-ups one by one.">
        {drafts.length === 0 ? <Empty>No drafts.</Empty> : drafts.map((o) => (
          <DraftMessage key={o.id} o={o} canDecide={!isPackageItem(ctx, o)} decideNote={each ? 'Decide it in the package above.' : 'Approve it with the package above.'} />
        ))}
      </Section>
      <Section title="Conversation" count={msgs.length} className="card" sub="Every job-related email, read and sorted by the agent.">
        {msgs.length === 0 ? <Empty>No emails yet.</Empty> : (
          <ol className="thread">
            {msgs.map((m) => {
              const ex = isRecord(m.extracted) ? m.extracted : {};
              const links = asStringArray(ex.links);
              const at = toText(ex.interview_at);
              const code = m.classification === 'verification_code';
              return (
                <li key={m.id} className={m.direction === 'in' ? 'msg msg-in' : 'msg msg-out'} data-message-id={m.id}>
                  <div className="msg-head">
                    <span className="msg-dir">{m.direction === 'in' ? 'Received' : 'Sent'}</span>
                    <span className="meta">{m.direction === 'in' ? `from ${m.from_addr ?? 'unknown'}` : `to ${m.to_addr ?? 'unknown'}`} · {fmtDateTime(m.received_at ?? m.created_at, tz, now)}</span>
                    {m.classification && <Badge tone={m.classification === 'rejection' ? 'neutral' : ['interested', 'interview_invite', 'offer', 'referral'].includes(m.classification) ? 'good' : 'neutral'} icon="">{label(m.classification)}</Badge>}
                    {m.direction === 'in' && !m.handled && !code && <Badge tone="warn">needs you</Badge>}
                  </div>
                  {m.subject && <p className="email-subject">{m.subject}</p>}
                  {code ? <p className="meta">A sign-in or verification code. The agent stores these and never uses them.</p> : <LongText text={m.body || m.snippet || ''} lines={5} />}
                  {(toText(ex.next_step) || links.length > 0 || at) && (
                    <p className="extracted">
                      {toText(ex.next_step) && <span>Next step: {toText(ex.next_step)}</span>}
                      {at && parseTime(at) !== null && <span> · Interview: {fmtDateTime(at, tz, now)}</span>}
                      {links.map((u, i) => <span key={i}> · <ExtLink href={u}>{u.replace(/^https?:\/\//, '').slice(0, 50)}</ExtLink></span>)}
                    </p>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </Section>
      {history.length > 0 && (
        <details className="card history">
          <summary><h2 className="inline-h">Earlier messages</h2> <span className="count">{history.length}</span></summary>
          <ul className="list">
            {history.map((o) => (
              <li key={o.id} className="list-row" data-outreach-id={o.id}>
                <StatusBadge status={o.status} />
                <span className="grow">{label(o.kind)} · {o.subject ?? (o.channel === 'linkedin_manual' ? 'LinkedIn message' : '(no subject)')}{o.to_email ? <span className="meta"> · {o.to_email}</span> : null}</span>
                <span className="meta">{fmtDay(o.sent_at ?? o.updated_at ?? o.created_at, tz, now)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Timeline

export function TimelineTab({ ctx }: { ctx: OppCtx }) {
  const { db, ix, vx, tz, now, actions, busy } = useApp();
  const oppId = ctx.view?.opp.id ?? null;
  const items = useMemo(() => feed(db, ix, vx, oppId !== null ? { oppId, includeTasks: true } : { companyId: ctx.companyId, includeTasks: true }), [db, ix, vx, oppId, ctx.companyId]);
  const next = useMemo(() => upcoming(db).filter((t) => oppId !== null && t.opportunity_id === oppId), [db, oppId]);
  const [all, setAll] = useState(false);
  const [note, setNote] = useState('');
  const shown = all ? items : items.slice(0, 25);
  const cid = ctx.companyId;
  const addNote = async (e: FormEvent) => {
    e.preventDefault();
    if (!note.trim() || cid === null) return;
    if (await actions.logEvent(cid, 'note', note.trim(), { jobId: ctx.view?.opp.job_id ?? null })) setNote('');
  };
  return (
    <div className="tab-stack">
      {next.length > 0 && (
        <Section title="Up next" count={next.length} className="card">
          <ul className="list">
            {next.map((t) => {
              const s = taskSentence(t);
              return <li key={t.id} className="list-row" data-task-id={t.id}><Badge tone={s.tone} icon={s.icon}>{label(t.status)}</Badge><span className="grow">{taskPhrase(t.type)}{s.text ? <span className="meta"> · {s.text}</span> : null}</span><span className="meta">{whenText(t.run_after, now, tz)}</span></li>;
            })}
          </ul>
        </Section>
      )}
      <Section title="Timeline" count={items.length} className="card" sub="Everything the agent and you did, newest first.">
        {cid !== null && (
          <form className="note-form" onSubmit={addNote}>
            <label className="field grow">
              <span className="sr-only">Add a note</span>
              <input type="text" value={note} maxLength={2000} placeholder="Add a note (for you; the agent reads notes as context)" onChange={(e) => setNote(e.target.value)} data-field="note" />
            </label>
            <button type="submit" className="btn btn-sm" disabled={!note.trim() || busy.has(`event:${cid}`)}>Add note</button>
          </form>
        )}
        {items.length === 0 ? <Empty>Nothing yet.</Empty> : (
          <ol className="timeline">
            {shown.map((x) => (
              <li key={x.key} className={cx('tl-item', `tone-${x.tone}`)} data-source={x.source}>
                <span className="tl-icon" aria-hidden="true">{x.icon}</span>
                <span className="tl-body">
                  <span className="tl-title">{x.title}</span>
                  {x.text && <span className="tl-text">{x.text}</span>}
                </span>
                <span className="meta tl-when">{fmtDateTime(x.at, tz, now)}</span>
              </li>
            ))}
          </ol>
        )}
        {items.length > 25 && <button type="button" className="btn btn-link btn-sm" onClick={() => setAll((v) => !v)}>{all ? 'Show recent only' : `Show all ${items.length}`}</button>}
      </Section>
      {oppId !== null && <p className="meta"><AppLink tab="activity">Everything the agent did today</AppLink></p>}
    </div>
  );
}
