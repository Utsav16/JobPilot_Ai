// Logs one of the events the dashboard may insert (CONTRACTS §7): note, interview, offer, rejected, closed.
import { useState, type FormEvent } from 'react';
import { DASHBOARD_EVENT_TYPES, type DashboardEventType } from '../lib/guards';
import { useApp } from '../store';
import { cx } from '../ui/common';

const LABEL: Record<DashboardEventType, string> = { note: 'Add note', interview: 'Log interview', offer: 'Log offer', rejected: 'Rejected', closed: 'Close' };
const PLACEHOLDER: Record<DashboardEventType, string> = {
  note: 'What happened or what to do next', interview: 'Who, which round, what to prepare', offer: 'Role, terms, deadline',
  rejected: 'Reason, if they gave one', closed: 'Why you are closing this company',
};

export function EventForm({ companyId, jobId, compact }: { companyId: number; jobId?: number | null; compact?: boolean }) {
  const { actions, busy } = useApp();
  const [type, setType] = useState<DashboardEventType | null>(compact ? null : 'note');
  const [text, setText] = useState('');
  const [when, setWhen] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const isBusy = busy.has(`event:${companyId}`);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!type) return;
    const t = text.trim();
    if (type === 'note' && !t) { setErr('Write the note first.'); return; }
    if (t.length > 4000) { setErr('Keep it under 4,000 characters.'); return; }
    let at: string | null = null;
    if (type === 'interview' && when) {
      const d = new Date(when);
      if (!Number.isFinite(d.getTime())) { setErr('Pick a valid date and time.'); return; }
      at = d.toISOString();
    }
    setErr(null);
    const ok = await actions.logEvent(companyId, type, t, { jobId, at });
    if (ok) { setText(''); setWhen(''); if (compact) setType(null); }
  };

  return (
    <div className={cx('event-form', compact && 'event-form-compact')}>
      <div className="seg" role="group" aria-label="Log an event">
        {DASHBOARD_EVENT_TYPES.map((t) => (
          <button key={t} type="button" className={cx('btn btn-sm', type === t && 'btn-selected')} aria-pressed={type === t} data-event-type={t}
            onClick={() => { setType(type === t && compact ? null : t); setErr(null); }}>
            {LABEL[t]}
          </button>
        ))}
      </div>
      {type && (
        <form onSubmit={submit} className="event-fields">
          <label className="field">
            <span className="field-label">{type === 'note' ? 'Note' : 'Details (optional)'}</span>
            <textarea rows={compact ? 2 : 3} value={text} maxLength={4000} placeholder={PLACEHOLDER[type]} onChange={(e) => setText(e.target.value)} />
          </label>
          {type === 'interview' && (
            <label className="field field-inline">
              <span className="field-label">When</span>
              <input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} />
            </label>
          )}
          {err && <p className="field-error" role="alert">{err}</p>}
          <div className="row">
            <button type="submit" className="btn btn-primary btn-sm" disabled={isBusy} data-action="save-event">{isBusy ? 'Saving…' : 'Save'}</button>
            {compact && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setType(null)}>Cancel</button>}
          </div>
        </form>
      )}
    </div>
  );
}
