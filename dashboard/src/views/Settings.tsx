// Settings: the agent's on/off switch, how much it may do on its own (autonomy), the live switches that guard real
// side effects (with plain warnings and a confirm step when loosening them), daily limits, quiet hours, and the
// scoring preferences. Only the owner changes these (CONTRACTS §11-§12); the agent never loosens them.
import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react';
import {
  AUTONOMY_INFO, CAP_FIELDS, DEFAULT_LLM_CAP_USD, MAX_SEND_CAP, WEIGHT_KEYS, WEIGHT_LABELS, agentSettings, normaliseWeights, toForm,
  validateCaps, validateSettings, type CapKey, type SettingsForm, type SwitchKey,
} from '../lib/settings';
import { label } from '../lib/safe';
import { AUTONOMY, COMPANY_STAGE, ELIGIBILITY, FAMILY, type Autonomy } from '../lib/types';
import { useApp } from '../store';
import { Badge, ConfirmDialog, cx, fmtUsd } from '../ui/common';
import { useAgentStatus } from './parts';

function Field({ id, label: name, error, hint, children }: { id: string; label: string; error?: string; hint?: string; children: ReactNode }) {
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>{name}</label>
      {children}
      {hint && <p className="field-hint" id={id + '-hint'}>{hint}</p>}
      {error && <p className="field-error" id={id + '-err'} role="alert">{error}</p>}
    </div>
  );
}

function Checks({ name, options, value, onChange, error }: { name: string; options: readonly string[]; value: string[]; onChange: (v: string[]) => void; error?: string }) {
  return (
    <fieldset className="fieldset">
      <legend className="field-label">{name}</legend>
      <div className="checks-grid">
        {options.map((o) => (
          <label key={o} className="check-label">
            <input type="checkbox" checked={value.includes(o)} onChange={(e) => onChange(e.target.checked ? [...value, o] : value.filter((x) => x !== o))} />
            {label(o)}
          </label>
        ))}
      </div>
      {error && <p className="field-error" role="alert">{error}</p>}
    </fieldset>
  );
}

// ------------------------------------------------------------------ live switches

interface SwitchInfo { key: SwitchKey; title: string; on: string; off: string; loosenWhen: boolean; warnTitle: string; warn: ReactNode }
const SWITCHES: SwitchInfo[] = [
  {
    key: 'send_enabled', title: 'Send emails', on: 'On: approved emails can leave your Gmail account.', off: 'Off: no email leaves, even if you approve it.',
    loosenWhen: true, warnTitle: 'Turn on sending?',
    warn: <><p>Approved emails can now leave your Gmail account on the agent's next cycle.</p><p>Only emails you approved, to verified addresses, within your daily limit and outside quiet hours. While test mode is on they go to your own inbox.</p></>,
  },
  {
    key: 'send_to_self', title: 'Test mode: send to me only', on: 'On: approved emails go to your own inbox, marked [TEST → recipient].', off: 'Off: approved emails go to the real recipients.',
    loosenWhen: false, warnTitle: 'Send to real people?',
    warn: <><p><strong>Approved emails will go to the real recipients</strong> (founders, hiring managers), not to you.</p><p>Do this only after you have checked a few test emails in your own inbox.</p></>,
  },
  {
    key: 'submit_enabled', title: 'Submit applications', on: 'On: approved applications are submitted on the company’s form.', off: 'Off (dry run): forms are filled and screenshotted, never submitted.',
    loosenWhen: true, warnTitle: 'Submit applications for real?',
    warn: <><p>The agent will press the final <strong>Submit</strong> on applications you approved.</p><p>It still stops for CAPTCHAs, logins and questions it cannot answer, and hands them to you.</p></>,
  },
];

function LiveSwitches() {
  const { db, actions, busy } = useApp();
  const as = agentSettings(db.settings[0]);
  const [pending, setPending] = useState<{ info: SwitchInfo; value: boolean } | null>(null);
  const flip = (info: SwitchInfo, value: boolean) => {
    if (value === info.loosenWhen) setPending({ info, value });
    else void actions.setSwitch(info.key, value);
  };
  return (
    <section className="card settings-card" aria-labelledby="set-live">
      <h2 id="set-live" className="card-title">Live switches</h2>
      <p className="field-hint">They guard real side effects only: your Gmail and real application forms. Turning one to the safe side happens at once; loosening one asks first.</p>
      <ul className="switches">
        {SWITCHES.map((info) => {
          const v = as.switches[info.key];
          const safe = v !== info.loosenWhen;
          return (
            <li key={info.key} className="switch-row" data-switch={info.key} data-on={v ? '1' : '0'}>
              <div className="switch-text">
                <p className="switch-title">{info.title}</p>
                <p className="meta">{v ? info.on : info.off}</p>
                {!as.switchFromRow[info.key] && <p className="meta">Not set here yet, so the agent uses config/settings.yaml (default: {v ? 'on' : 'off'}).</p>}
              </div>
              <Badge tone={safe ? 'neutral' : 'warn'} icon={safe ? '○' : '●'}>{v ? 'On' : 'Off'}</Badge>
              <button type="button" className="btn btn-sm" role="switch" aria-checked={v} aria-label={info.title} data-action={`switch-${info.key}`}
                disabled={busy.has(`switch:${info.key}`)} onClick={() => flip(info, !v)}>
                {v ? 'Turn off' : 'Turn on'}
              </button>
            </li>
          );
        })}
      </ul>
      <ConfirmDialog open={pending !== null} title={pending?.info.warnTitle ?? ''} confirmLabel={pending ? (pending.value ? 'Turn on' : 'Turn off') : 'OK'} tone="danger"
        busy={pending ? busy.has(`switch:${pending.info.key}`) : false} actionId="switch" onCancel={() => setPending(null)}
        onConfirm={async () => { if (pending && await actions.setSwitch(pending.info.key, pending.value)) setPending(null); }}>
        {pending?.info.warn}
      </ConfirmDialog>
    </section>
  );
}

// ------------------------------------------------------------------ autonomy

function AutonomyCard() {
  const { db, actions, busy } = useApp();
  const as = agentSettings(db.settings[0]);
  const [confirmAuto, setConfirmAuto] = useState(false);
  const choose = (m: Autonomy) => {
    if (m === as.autonomy) return;
    if (m === 'auto') setConfirmAuto(true);
    else void actions.setAutonomy(m);
  };
  return (
    <section className="card settings-card" aria-labelledby="set-autonomy">
      <h2 id="set-autonomy" className="card-title">How much the agent may do on its own</h2>
      <div className="radio-cards" role="radiogroup" aria-labelledby="set-autonomy">
        {AUTONOMY.map((m) => (
          <label key={m} className={cx('radio-card', as.autonomy === m && 'radio-card-on')} data-autonomy={m}>
            <input type="radio" name="autonomy" value={m} checked={as.autonomy === m} disabled={busy.has('autonomy')} onChange={() => choose(m)} />
            <span className="radio-title">{AUTONOMY_INFO[m].title}{m === 'approve_package' ? ' (default)' : ''}</span>
            <span className="radio-text">{AUTONOMY_INFO[m].text}</span>
          </label>
        ))}
      </div>
      {!as.autonomyFromRow && <p className="meta">Not set here yet, so the agent uses config/settings.yaml.</p>}
      <ConfirmDialog open={confirmAuto} title="Let the agent approve safe packages?" confirmLabel="Use auto mode" tone="danger" busy={busy.has('autonomy')} actionId="autonomy-auto"
        onCancel={() => setConfirmAuto(false)} onConfirm={async () => { if (await actions.setAutonomy('auto')) setConfirmAuto(false); }}>
        <p>The agent will approve a package itself only when all of these hold:</p>
        <ul>
          <li>the job is verified as real with high trust,</li>
          <li>every check passed (facts, sources, quality, application answers),</li>
          <li>every email address is verified,</li>
          <li>your daily limits and quiet hours allow it.</li>
        </ul>
        <p>Follow-ups and replies to people who answered still always ask you. Use this only after you have watched the agent work for a while.</p>
      </ConfirmDialog>
    </section>
  );
}

// ------------------------------------------------------------------ kill switch

function AgentCard() {
  const { actions, busy } = useApp();
  const s = useAgentStatus();
  const [confirm, setConfirm] = useState(false);
  const on = s.settings.enabled;
  return (
    <section className={cx('card settings-card agent-card', !on && 'agent-card-off')} aria-labelledby="set-agent">
      <h2 id="set-agent" className="card-title">The agent</h2>
      <p className="strip-state"><span className={cx('state-dot', `agent-${s.state}`)} aria-hidden="true" /><strong>{s.label}</strong> <span className="meta">{s.detail}</span></p>
      {on ? (
        <>
          <button type="button" className="btn btn-danger btn-lg btn-stop" data-action="stop-agent" disabled={busy.has('agent')} onClick={() => void actions.setAgentEnabled(false)}>
            <span aria-hidden="true">■</span> Stop agent
          </button>
          <p className="field-hint">Stops every runner at once (your computer, scheduled runs, Claude Code). Nothing is sent or submitted while it is stopped. You can also stop it from Telegram, or by creating the file <code>data/STOP</code> on the computer that runs it.</p>
        </>
      ) : (
        <>
          <button type="button" className="btn btn-primary btn-lg" data-action="start-agent" onClick={() => setConfirm(true)}><span aria-hidden="true">▶</span> Start agent</button>
          <p className="field-hint">Stopped. If you also created <code>data/STOP</code> on your computer, delete it there too.</p>
        </>
      )}
      <ConfirmDialog open={confirm} title="Start the agent again?" confirmLabel="Start" busy={busy.has('agent')} actionId="start"
        onCancel={() => setConfirm(false)} onConfirm={async () => { if (await actions.setAgentEnabled(true)) setConfirm(false); }}>
        <p>It continues where it stopped: checking jobs, researching, preparing packages. It sends and submits only what you approve, within your limits and the live switches below.</p>
      </ConfirmDialog>
    </section>
  );
}

// ------------------------------------------------------------------ caps

function CapsCard() {
  const { db, actions, busy } = useApp();
  const row = db.settings[0] ?? null;
  const as = agentSettings(row);
  const initial = useMemo(() => {
    const f = {} as Record<CapKey, string>;
    for (const c of CAP_FIELDS) f[c.key] = as.capFromRow[c.key] ? String(as.caps[c.key]) : '';
    return f;
  }, [as.caps, as.capFromRow]);
  const [form, setForm] = useState(initial);
  const [touched, setTouched] = useState(false);
  useEffect(() => { if (!touched) setForm(initial); }, [initial, touched]);
  const v = validateCaps(form, row);
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!v.ok || !v.caps) return;
    if (await actions.saveCaps(v.caps)) setTouched(false);
  };
  return (
    <form className="card settings-card" aria-labelledby="set-caps" onSubmit={submit} noValidate>
      <h2 id="set-caps" className="card-title">Daily limits</h2>
      <p className="field-hint">Empty means the default shown. The email limit is under Sending below. The agent never raises a limit.</p>
      <div className="caps-grid">
        {CAP_FIELDS.map((c) => (
          <Field key={c.key} id={`cap-${c.key}`} label={c.label} error={v.errors[c.key]} hint={c.hint}>
            <input id={`cap-${c.key}`} type="number" inputMode="decimal" min={c.min} max={c.max} step={c.step} className="input-narrow" placeholder={String(c.def)}
              value={form[c.key]} onChange={(e) => { setTouched(true); setForm({ ...form, [c.key]: e.target.value }); }} aria-invalid={!!v.errors[c.key]} data-field={`cap-${c.key}`} />
          </Field>
        ))}
      </div>
      <div className="row">
        <span className="meta">{!v.ok ? 'Fix the highlighted fields.' : dirty ? 'Unsaved changes.' : ''}</span>
        <span className="spacer" />
        <button type="submit" className="btn btn-primary btn-sm" data-action="save-caps" disabled={!v.ok || !dirty || busy.has('caps')}>{busy.has('caps') ? 'Saving…' : 'Save limits'}</button>
      </div>
    </form>
  );
}

// ------------------------------------------------------------------ the page

export function SettingsView() {
  const { db, eff, actions, busy } = useApp();
  const row = db.settings[0] ?? null;
  const initial = useMemo(() => toForm(eff), [eff]);
  const [form, setForm] = useState<SettingsForm>(initial);
  const [touched, setTouched] = useState(false);
  useEffect(() => { if (!touched) setForm(initial); }, [initial, touched]);
  const v = useMemo(() => validateSettings(form, row), [form, row]);
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const set = <K extends keyof SettingsForm>(k: K, val: SettingsForm[K]) => { setTouched(true); setForm((f) => ({ ...f, [k]: val })); };
  const saving = busy.has('settings');

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!v.ok || !v.values) return;
    if (await actions.saveSettings(v.values, row)) setTouched(false);
  };

  return (
    <div className="section settings" aria-labelledby="settings-h">
      <div className="page-head">
        <h1 id="settings-h">Settings</h1>
        <p className="meta">{row ? 'Saved to your settings in the database; the agent and the sender read them on every cycle.' : 'No settings saved yet: the first change creates them.'}</p>
      </div>
      <div className="settings-grid">
        <AgentCard />
        <AutonomyCard />
        <LiveSwitches />
        <CapsCard />
      </div>

      <form className="settings-form" onSubmit={submit} noValidate aria-label="Sending, quiet hours and scoring">
        <div className="settings-grid">
          <section className="card settings-card" aria-labelledby="set-send">
            <h2 id="set-send" className="card-title">Sending and quiet hours</h2>
            <Field id="cap" label="Emails per day" error={v.errors.daily_send_cap} hint={`0 to ${MAX_SEND_CAP}. Every sender stops at this number.`}>
              <input id="cap" type="number" inputMode="numeric" min={0} max={MAX_SEND_CAP} className="input-narrow" value={form.daily_send_cap} onChange={(e) => set('daily_send_cap', e.target.value)} aria-invalid={!!v.errors.daily_send_cap} />
            </Field>
            <div className="field-row">
              <Field id="qh-start" label="Quiet from" error={v.errors.qh_start}>
                <input id="qh-start" type="time" value={form.qh_start} onChange={(e) => set('qh_start', e.target.value)} aria-invalid={!!v.errors.qh_start} />
              </Field>
              <Field id="qh-end" label="Quiet until" error={v.errors.qh_end}>
                <input id="qh-end" type="time" value={form.qh_end} onChange={(e) => set('qh_end', e.target.value)} aria-invalid={!!v.errors.qh_end} />
              </Field>
            </div>
            <Field id="qh-tz" label="Time zone" error={v.errors.qh_tz} hint="For quiet hours, “today” and the daily limits. A name like Asia/Kolkata.">
              <input id="qh-tz" type="text" value={form.qh_tz} spellCheck={false} onChange={(e) => set('qh_tz', e.target.value)} aria-invalid={!!v.errors.qh_tz} />
            </Field>
            <p className="field-hint">Nothing is sent during quiet hours. AI spend limit today: {fmtUsd(eff.llmCap)} (set under Daily limits; default {fmtUsd(DEFAULT_LLM_CAP_USD)}).</p>
          </section>

          <details className="card settings-card settings-more">
            <summary><h2 className="card-title inline-h">Scoring and preferences</h2> <span className="meta">which jobs count as strong matches</span></summary>
            <div className="settings-more-body">
              <h3 className="subhead">Scoring weights</h3>
              <p className="field-hint">Score = 100 × the weighted sum of parts (each 0 to 1). Eligibility is a hard gate, not a weight.</p>
              <div className="weights">
                {WEIGHT_KEYS.map((k) => (
                  <Field key={k} id={`w-${k}`} label={WEIGHT_LABELS[k]} error={v.errors[`w_${k}`]}>
                    <input id={`w-${k}`} type="number" step={0.01} min={0} max={1} inputMode="decimal" className="input-narrow" value={form.weights[k]}
                      onChange={(e) => set('weights', { ...form.weights, [k]: e.target.value })} aria-invalid={!!v.errors[`w_${k}`]} />
                  </Field>
                ))}
              </div>
              <div className="row">
                <p className={v.errors.weights ? 'field-error' : 'meta'} role={v.errors.weights ? 'alert' : undefined}>{v.errors.weights ?? `Total ${v.weightSum.toFixed(2)}`}</p>
                <span className="spacer" />
                <button type="button" className="btn btn-sm" onClick={() => set('weights', normaliseWeights(form.weights))}>Rescale to 1.00</button>
              </div>
              <h3 className="subhead">Preferences</h3>
              <div className="field-row">
                <Field id="min-score" label="Minimum score for a strong match" error={v.errors.min_score} hint="0 to 100">
                  <input id="min-score" type="number" min={0} max={100} className="input-narrow" value={form.min_score} onChange={(e) => set('min_score', e.target.value)} aria-invalid={!!v.errors.min_score} />
                </Field>
                <Field id="fresh-days" label="Fresh for (days)" error={v.errors.fresh_days}>
                  <input id="fresh-days" type="number" min={1} max={365} className="input-narrow" value={form.fresh_days} onChange={(e) => set('fresh_days', e.target.value)} aria-invalid={!!v.errors.fresh_days} />
                </Field>
                <Field id="your-yoe" label="Your years of experience" error={v.errors.your_yoe}>
                  <input id="your-yoe" type="number" min={0} max={50} step={0.1} className="input-narrow" value={form.your_yoe} onChange={(e) => set('your_yoe', e.target.value)} aria-invalid={!!v.errors.your_yoe} />
                </Field>
                <Field id="max-yoe" label="Skip roles asking for more than (years)" error={v.errors.max_yoe_required}>
                  <input id="max-yoe" type="number" min={0} max={30} step={0.5} className="input-narrow" value={form.max_yoe_required} onChange={(e) => set('max_yoe_required', e.target.value)} aria-invalid={!!v.errors.max_yoe_required} />
                </Field>
              </div>
              <Checks name="Job families to keep" options={FAMILY} value={form.families} onChange={(x) => set('families', x)} error={v.errors.families} />
              <Checks name="Where you can work (hard filter)" options={ELIGIBILITY} value={form.eligible} onChange={(x) => set('eligible', x)} error={v.errors.eligible} />
              <Checks name="Preferred company stages" options={COMPANY_STAGE} value={form.preferred_stages} onChange={(x) => set('preferred_stages', x)} />
              <Field id="domain-edge" label="Domains where your experience counts extra (comma-separated)" error={v.errors.domain_edge}>
                <input id="domain-edge" type="text" value={form.domain_edge} onChange={(e) => set('domain_edge', e.target.value)} aria-invalid={!!v.errors.domain_edge} />
              </Field>
              <label className="check-label">
                <input type="checkbox" checked={form.must_be_remote_or_india} onChange={(e) => set('must_be_remote_or_india', e.target.checked)} />
                Only roles that are remote or in India
              </label>
              <div className="field-row">
                <Field id="salary" label="Salary floor (INR lakh a year, optional)" error={v.errors.salary_floor_inr_lpa}>
                  <input id="salary" type="number" min={0} className="input-narrow" value={form.salary_floor_inr_lpa} onChange={(e) => set('salary_floor_inr_lpa', e.target.value)} aria-invalid={!!v.errors.salary_floor_inr_lpa} />
                </Field>
                <Field id="notice" label="Notice period (days, optional)" error={v.errors.notice_period_days}>
                  <input id="notice" type="number" min={0} max={365} className="input-narrow" value={form.notice_period_days} onChange={(e) => set('notice_period_days', e.target.value)} aria-invalid={!!v.errors.notice_period_days} />
                </Field>
              </div>
            </div>
          </details>
        </div>
        <div className="savebar card">
          <p className="meta">{!v.ok ? 'Fix the highlighted fields to save.' : dirty ? 'Unsaved changes.' : 'No changes.'}</p>
          <span className="spacer" />
          <button type="button" className="btn btn-ghost" disabled={!dirty || saving} onClick={() => { setForm(initial); setTouched(false); }}>Discard</button>
          <button type="submit" className="btn btn-primary" disabled={!v.ok || !dirty || saving} data-action="save-settings">{saving ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
    </div>
  );
}
