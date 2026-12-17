// Small shared components. All text is rendered as React text; links go through linkInfo() (http/https only, demo
// links never navigate, live links open in a new tab with noopener noreferrer).
import { createContext, useContext, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { readOutreachChecks } from '../lib/checks';
import { linkInfo, type LinkPolicy } from '../lib/links';
import { STAGE_LABEL, STAGE_TONE, type Trust } from '../lib/opportunities';
import { label, num } from '../lib/safe';
import type { OppStage, Outreach } from '../lib/types';

export function cx(...names: (string | false | null | undefined)[]): string {
  return names.filter(Boolean).join(' ');
}

/** Safe default: until the app says otherwise, treat data as synthetic (links do not navigate). */
export const LinkPolicyContext = createContext<LinkPolicy>({ syntheticData: true });

/**
 * An external link. Not http(s): shown as text with "(link blocked)". Made-up host or synthetic demo data: shown as
 * text with a "demo link" marker and an explanation on hover and keyboard focus. Otherwise: a new tab, noopener noreferrer.
 */
export function ExtLink({ href, children, className, title }: { href: unknown; children: ReactNode; className?: string; title?: string }) {
  const policy = useContext(LinkPolicyContext);
  const tipId = useId();
  const info = linkInfo(href, policy);
  if (info.kind === 'blocked') {
    return (
      <span className={cx('link-blocked', className)} title={info.reason}>
        {children}
        <span className="blocked-note"> (link blocked)</span>
      </span>
    );
  }
  if (info.kind === 'demo') {
    return (
      <span className={cx('demo-link', className)} tabIndex={0} title={info.reason} aria-describedby={tipId} data-demo-link={info.host}>
        <span className="demo-link-text">{children}</span>
        <span className="demo-link-mark" aria-hidden="true">demo link</span>
        <span className="demo-tip" role="tooltip" id={tipId}>{info.reason}</span>
      </span>
    );
  }
  return (
    <a className={className} href={info.url!} target="_blank" rel="noopener noreferrer" title={title}>
      {children}
      <span aria-hidden="true" className="ext-mark">↗</span>
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

export type Tone = 'good' | 'bad' | 'warn' | 'neutral' | 'info';
const ICON: Record<Tone, string> = { good: '✓', bad: '✗', warn: '!', neutral: '', info: 'i' };

/** Status badge: icon + label, never colour alone. */
export function Badge({ tone = 'neutral', children, title, icon, className }: { tone?: Tone; children: ReactNode; title?: string; icon?: string; className?: string }) {
  const glyph = icon ?? ICON[tone];
  return (
    <span className={cx('badge', `badge-${tone}`, className)} title={title}>
      {glyph && <span className="badge-icon" aria-hidden="true">{glyph}</span>}
      <span>{children}</span>
    </span>
  );
}

export function Pill({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cx('pill', className)}>{children}</span>;
}

const STATUS_TONE: Record<string, Tone> = {
  draft: 'info', approved: 'good', sent: 'good', skipped: 'neutral', failed: 'bad', cancelled: 'neutral',
  proposed: 'info', chosen: 'good', scaffolded: 'info', built: 'good', shared: 'good', dropped: 'neutral',
  new: 'info', filtered_out: 'neutral', shortlisted: 'info', pursuing: 'good', applied: 'good', closed: 'neutral',
  prepared: 'info', submitting: 'info', submitted: 'good', needs_human: 'warn', withdrawn: 'neutral', rejected: 'neutral',
  queued: 'neutral', running: 'info', done: 'good', blocked: 'warn', active: 'good', candidate: 'info', retired: 'neutral',
  pending: 'info', answered: 'good', expired: 'neutral',
};
const STATUS_LABEL: Record<string, string> = {
  draft: 'Draft', prepared: 'Ready for review', needs_human: 'Needs you', submitted: 'Submitted', withdrawn: 'Withdrawn',
  approved: 'Approved', rejected: 'Rejected', submitting: 'Submitting',
};
export function StatusBadge({ status }: { status: string }) {
  return <Badge tone={STATUS_TONE[status] ?? 'neutral'}>{STATUS_LABEL[status] ?? label(status)}</Badge>;
}

export function TrustBadge({ trust, withScore = true }: { trust: Trust; withScore?: boolean }) {
  const score = withScore && trust.score !== null ? ` · ${Math.round(trust.score * 100)}%` : '';
  return <Badge tone={trust.tone} icon={trust.icon} title={trust.text} className="trust-badge">{trust.label}{score}</Badge>;
}

export function StageBadge({ stage }: { stage: OppStage }) {
  return <Badge tone={STAGE_TONE[stage] ?? 'neutral'} icon="" className="stage-badge">{STAGE_LABEL[stage] ?? label(stage)}</Badge>;
}

const EMAIL_STATUS: Record<string, [Tone, string, string, string]> = {
  verified: ['good', '✓', 'Verified', 'Checked by an email verifier, published on their site, or they emailed you.'],
  risky: ['warn', '!', 'Risky', 'A guess from the usual pattern. The agent never emails a risky address.'],
  invalid: ['bad', '✗', 'Invalid', 'This address does not work. Never emailed.'],
  unknown: ['neutral', '?', 'Not checked', 'Not verified. Emailed only when it came from a source that proves it (their site, your LinkedIn export, a reply).'],
  owner: ['good', '✓', 'Your address', 'Your own address.'],
  replied: ['good', '✓', 'Wrote to you', 'This person emailed you, so the address is proven.'],
  none: ['neutral', '·', 'No email', 'No email address.'],
};
export function EmailStatusBadge({ status }: { status: string | null | undefined }) {
  const [tone, icon, text, title] = EMAIL_STATUS[status ?? 'unknown'] ?? EMAIL_STATUS.unknown;
  return <Badge tone={tone} icon={icon} title={title} className="email-badge">{text}</Badge>;
}

/** The writer/checker results stored in outreach.checks (CONTRACTS §6). */
export const readChecks = readOutreachChecks;

export function CheckBadges({ o }: { o: Pick<Outreach, 'checks' | 'body'> }) {
  const c = readOutreachChecks(o);
  if (!c.present) return <div className="checks"><Badge tone="warn">Not checked</Badge><Badge tone="neutral">{c.words} words</Badge></div>;
  return (
    <div className="checks" aria-label="Checks">
      {c.factsOk === null ? <Badge tone="warn">Facts not checked</Badge>
        : c.factsOk ? <Badge tone="good" title="Every claim about you cites a fact id">Facts</Badge>
          : <Badge tone="bad" title="Claims about you with no fact id">Facts: {c.unsupported.length || 1} unsupported</Badge>}
      {c.themOk === null ? <Badge tone="warn">Sources not checked</Badge>
        : c.themOk ? <Badge tone="good" title="Every claim about them has a source">Sources</Badge>
          : <Badge tone="bad" title="Claims about them with no source">Sources: {c.unsourced.length || 1} unsourced</Badge>}
      {c.rubric !== null
        ? <Badge tone={c.rubric < 3.5 ? 'warn' : 'neutral'} title="Critic rubric score, 0 to 5">Rubric {c.rubric.toFixed(1)}/5</Badge>
        : <Badge tone="warn">No rubric</Badge>}
      <Badge tone={c.words > 180 ? 'warn' : 'neutral'} title={c.editedSinceCheck ? `Checks ran on a ${c.checkedWords}-word version` : 'Words in the body'}>
        {c.words} words{c.editedSinceCheck ? ' (edited)' : ''}
      </Badge>
    </div>
  );
}

export function StatTile({ label: name, value, sub, hint }: { label: string; value: ReactNode; sub?: ReactNode; hint?: string }) {
  return (
    <div className="tile" title={hint}>
      <div className="tile-label">{name}</div>
      <div className="tile-value">{value}</div>
      {sub !== undefined && <div className="tile-sub">{sub}</div>}
    </div>
  );
}

/**
 * A ratio against a limit: the fill carries severity (accent → warning → critical, with an icon and text), the
 * track is a lighter step of the same ramp. Used in a meter list: name, bar and figure per row.
 */
export function Meter({ name, used, cap, format = (v) => String(v), tone }: { name: string; used: number; cap: number; format?: (v: number) => string; tone: Tone }) {
  const ratio = cap > 0 ? Math.min(1, used / cap) : used > 0 ? 1 : 0;
  const state = tone === 'bad' ? 'at the limit' : tone === 'warn' ? 'close to the limit' : '';
  return (
    <div className={cx('meter-row', `meter-${tone}`)} role="group" aria-label={`${name}: ${format(used)} of ${format(cap)}${state ? `, ${state}` : ''}`}>
      <span className="meter-name">{name}</span>
      <span className="meter-track" aria-hidden="true"><span className="meter-fill" style={{ width: `${Math.round(ratio * 100)}%` }} /></span>
      <span className="meter-figure">
        {tone === 'bad' && <span className="badge-icon meter-icon" aria-hidden="true">✗</span>}
        {tone === 'warn' && <span className="badge-icon meter-icon" aria-hidden="true">!</span>}
        {format(used)}<span className="meter-of"> / {format(cap)}</span>
      </span>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Section({ title, count, actions, children, id, className, sub }: { title: string; count?: number; actions?: ReactNode; children: ReactNode; id?: string; className?: string; sub?: ReactNode }) {
  return (
    <section className={cx('section', className)} aria-labelledby={id ? id + '-h' : undefined} id={id}>
      <div className="section-head">
        <h2 id={id ? id + '-h' : undefined}>
          {title}
          {count !== undefined && <span className="count">{count}</span>}
        </h2>
        {actions && <div className="section-actions">{actions}</div>}
      </div>
      {sub && <p className="section-sub">{sub}</p>}
      {children}
    </section>
  );
}

/** Text that may be long: shows the first lines and a toggle. */
export function LongText({ text, lines = 6 }: { text: string; lines?: number }) {
  const [open, setOpen] = useState(false);
  const long = text.split('\n').length > lines || text.length > lines * 110;
  return (
    <div className="longtext">
      <p className={cx('pre', !open && long && 'clamped')} data-lines={lines}>{text}</p>
      {long && (
        <button type="button" className="btn btn-link btn-sm" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? 'Show less' : 'Show all'}
        </button>
      )}
    </div>
  );
}

/** Copies text to the clipboard (with a fallback for pages opened from disk). */
export function CopyButton({ text, label: name = 'Copy', className }: { text: string; label?: string; className?: string }) {
  const [state, setState] = useState<'idle' | 'done' | 'failed'>('idle');
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const copy = async () => {
    let ok = false;
    try {
      if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); ok = true; }
    } catch { /* fall back below */ }
    if (!ok) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand('copy');
        ta.remove();
      } catch { ok = false; }
    }
    setState(ok ? 'done' : 'failed');
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setState('idle'), 2500);
  };
  return (
    <button type="button" className={cx('btn btn-sm', className)} onClick={copy} data-action="copy">
      <span aria-live="polite">{state === 'done' ? 'Copied ✓' : state === 'failed' ? 'Select and copy by hand' : name}</span>
    </button>
  );
}

/** A file path on the computer running the agent (the browser cannot open it): shown as text you can copy. */
export function PathText({ path, what }: { path: string | null | undefined; what: string }) {
  if (!path) return <span className="meta">No {what}</span>;
  return (
    <span className="path">
      <code className="path-text" title={`${what}: a file on the computer that runs the agent`}>{path}</code>
      <CopyButton text={path} label="Copy path" />
    </span>
  );
}

/** Keyboard-accessible tabs (arrow keys, Home, End). The parent renders the panel for the active tab. */
export function Tabs({ tabs, active, onChange, idBase, label: name }: { tabs: { id: string; label: string; count?: number | null }[]; active: string; onChange: (id: string) => void; idBase: string; label: string }) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKey = (e: KeyboardEvent, i: number) => {
    let j = i;
    if (e.key === 'ArrowRight') j = (i + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') j = (i - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') j = 0;
    else if (e.key === 'End') j = tabs.length - 1;
    else return;
    e.preventDefault();
    onChange(tabs[j].id);
    refs.current[j]?.focus();
  };
  return (
    <div className="tabs-bar" role="tablist" aria-label={name}>
      {tabs.map((t, i) => (
        <button key={t.id} ref={(el) => { refs.current[i] = el; }} type="button" role="tab" id={`${idBase}-tab-${t.id}`} aria-controls={`${idBase}-panel`}
          aria-selected={active === t.id} tabIndex={active === t.id ? 0 : -1} className="tab-btn" data-tab={t.id} onClick={() => onChange(t.id)} onKeyDown={(e) => onKey(e, i)}>
          {t.label}
          {t.count != null && t.count > 0 && <span className="tab-btn-count">{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

/** A modal confirm built on <dialog> (focus stays inside; Esc cancels; focus returns to the opener). */
export function ConfirmDialog({ open, title, children, confirmLabel, tone = 'primary', onConfirm, onCancel, busy, actionId }: {
  open: boolean; title: string; children: ReactNode; confirmLabel: string; tone?: 'primary' | 'danger';
  onConfirm: () => void; onCancel: () => void; busy?: boolean; actionId: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const opener = useRef<Element | null>(null);
  const headId = useId();
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      opener.current = document.activeElement;
      try { d.showModal(); } catch { d.setAttribute('open', ''); }
    } else if (!open && d.open) {
      d.close();
      if (opener.current instanceof HTMLElement) opener.current.focus();
    }
  }, [open]);
  return (
    <dialog ref={ref} className="dialog" aria-labelledby={headId} onCancel={(e) => { e.preventDefault(); onCancel(); }} data-dialog={actionId}>
      {open && (
        <div className="dialog-body">
          <h2 id={headId} className="dialog-title">{title}</h2>
          <div className="dialog-text">{children}</div>
          <div className="row dialog-actions">
            <button type="button" className={cx('btn', tone === 'danger' ? 'btn-danger' : 'btn-primary')} data-action={`${actionId}-confirm`} disabled={busy} onClick={onConfirm}>{busy ? 'Working…' : confirmLabel}</button>
            <button type="button" className="btn" data-action={`${actionId}-cancel`} onClick={onCancel}>Cancel</button>
          </div>
        </div>
      )}
    </dialog>
  );
}

export function fmtUsd(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return '$' + v.toFixed(digits);
}

export function fmtPct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return (v * 100).toFixed(digits) + '%';
}

export function fmtScore(v: unknown): string {
  const n = num(v);
  return n === null ? '—' : (Math.round(n * 10) / 10).toString();
}
