// App state: the in-memory copy of the owner's tables, kept fresh by Realtime (live) or adapter events (demo),
// plus the actions the dashboard may perform (CONTRACTS §7). Views read everything through useApp().
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { Change, DataAdapter, Query, SendResult } from './lib/adapter';
import { OWNER_BY, planApprovePackage, planDecideItem, planSkipPackage, runPlan, type Plan } from './lib/approvals';
import type { DashboardEventType } from './lib/guards';
import { buildIndex, type Index } from './lib/derive';
import { buildV2Index, type ItemKind, type V2Index } from './lib/opportunities';
import { capsWithSwitch, effectiveSettings, type Effective, type SettingsValues, type SwitchKey } from './lib/settings';
import {
  KEY_COLUMNS, REALTIME_TABLES, emptyDb, type Application, type Artifact, type Autonomy, type Db, type Job, type Match, type Notification,
  type NotifyResponse, type Opportunity, type OppStage, type Outreach, type Row, type SettingsRow, type TableName, type TaskType,
} from './lib/types';

// ------------------------------------------------------------------ routing (hash, works from file://)

export type Tab = 'next' | 'board' | 'opp' | 'company' | 'activity' | 'brain' | 'settings' | 'matches' | 'documents' | 'stats';
/** Main navigation. The opportunity page is reached from cards; the older views sit under "More". */
export const TABS: { id: Tab; label: string }[] = [
  { id: 'next', label: 'Next up' }, { id: 'board', label: 'Board' }, { id: 'activity', label: 'Activity' },
  { id: 'brain', label: 'Brain' }, { id: 'settings', label: 'Settings' },
];
export const MORE_TABS: { id: Tab; label: string; hint: string }[] = [
  { id: 'matches', label: 'All scored jobs', hint: 'Every job the agent scored, with Pursue and Skip' },
  { id: 'documents', label: 'Documents', hint: 'Search what the agent knows: your facts, briefs, job posts' },
  { id: 'stats', label: 'Results', hint: 'Reply rates, the funnel, emails sent and AI spend' },
];
const ALL_TABS: Tab[] = ['next', 'board', 'opp', 'company', 'activity', 'brain', 'settings', 'matches', 'documents', 'stats'];
const ALIASES: Record<string, Tab> = { today: 'next', pipeline: 'board', opportunity: 'opp' };
export interface Route { tab: Tab; id: number | null; sub: string | null }

export function parseHash(hash: string): Route {
  const [rawTab, id, sub] = hash.replace(/^#\/?/, '').split('/');
  const tab = ALIASES[rawTab] ?? rawTab;
  const t = (ALL_TABS as string[]).includes(tab) ? (tab as Tab) : 'next';
  const n = id && /^\d+$/.test(id) ? Number(id) : null;
  return { tab: t, id: n, sub: sub && /^[a-z_]+$/.test(sub) ? sub : null };
}

export function hashOf(tab: Tab, id?: number | null, sub?: string | null): string {
  return '#' + tab + (id != null ? '/' + id + (sub ? '/' + sub : '') : '');
}

export function useRoute(): [Route, (tab: Tab, id?: number | null, sub?: string | null) => void] {
  const [route, setRoute] = useState<Route>(() => parseHash(globalThis.location?.hash ?? ''));
  useEffect(() => {
    const on = () => setRoute(parseHash(location.hash));
    addEventListener('hashchange', on);
    return () => removeEventListener('hashchange', on);
  }, []);
  const nav = useCallback((tab: Tab, id?: number | null, sub?: string | null) => {
    const h = hashOf(tab, id, sub);
    const sameView = parseHash(location.hash).tab === tab && parseHash(location.hash).id === (id ?? null);
    if (location.hash !== h) location.hash = h;
    else setRoute(parseHash(h));
    if (!sameView) globalThis.scrollTo?.({ top: 0 });
  }, []);
  return [route, nav];
}

// ------------------------------------------------------------------ data

function keyOf(table: TableName, row: Record<string, unknown>): string {
  return (KEY_COLUMNS[table] as string[]).map((k) => String(row[k])).join('|');
}

export function upsertRows(db: Db, table: TableName, rows: Record<string, unknown>[]): Db {
  if (!rows.length) return db;
  const list = [...(db[table] as unknown as Record<string, unknown>[])];
  const pos = new Map(list.map((r, i) => [keyOf(table, r), i]));
  for (const r of rows) {
    const k = keyOf(table, r);
    const i = pos.get(k);
    if (i === undefined) { pos.set(k, list.length); list.push(r); } else list[i] = { ...list[i], ...r };
  }
  return { ...db, [table]: list } as Db;
}

export function applyChange(db: Db, c: Change): Db {
  if (c.type === 'DELETE') {
    if (!c.old) return db;
    const k = keyOf(c.table, c.old);
    return { ...db, [c.table]: (db[c.table] as unknown as Record<string, unknown>[]).filter((r) => keyOf(c.table, r) !== k) } as Db;
  }
  return c.row ? upsertRows(db, c.table, [c.row]) : db;
}

const JOB_COLUMNS = ['id', 'owner_id', 'source_kind', 'source_token', 'external_id', 'company_id', 'company_name', 'title', 'url', 'location_text',
  'remote_flag', 'posted_at', 'first_seen_at', 'last_seen_at', 'yoe_min', 'family', 'comp', 'eligibility', 'eligibility_reason', 'status'];
const DOC_COLUMNS = ['id', 'owner_id', 'kind', 'title', 'source_url', 'company_id', 'meta', 'created_at', 'updated_at'];
const LIVE_TABLES: TableName[] = ['settings', 'companies', 'jobs', 'matches', 'contacts', 'briefs', 'artifacts', 'outreach', 'messages', 'events', 'documents', 'ai_runs', 'bandit_arms',
  'opportunities', 'verifications', 'resume_versions', 'applications', 'tasks', 'agent_runs', 'brain_lessons', 'playbooks', 'eval_runs', 'notifications'];

const daysAgo = (now: Date, d: number) => new Date(now.getTime() - d * 86400000).toISOString();

function liveQuery(table: TableName, now: Date): Query | undefined {
  if (table === 'jobs') return { columns: JOB_COLUMNS };
  if (table === 'documents') return { columns: DOC_COLUMNS }; // content is fetched when a document is opened
  if (table === 'ai_runs') return { where: { created_at: ['gte', daysAgo(now, 180)] } };
  // The agent writes a heartbeat every cycle: keep the recent ones only.
  if (table === 'agent_runs') return { order: 'started_at', desc: true, limit: 600 };
  if (table === 'tasks') return { where: { updated_at: ['gte', daysAgo(now, 30)] } };
  if (table === 'notifications') return { where: { created_at: ['gte', daysAgo(now, 90)] } };
  return undefined;
}

export type LoadState = 'loading' | 'ready' | 'error';

export function useDb(adapter: DataAdapter, enabled: boolean) {
  const [db, setDb] = useState<Db>(() => (adapter.snapshot ? adapter.snapshot() : emptyDb()));
  const [state, setState] = useState<LoadState>(adapter.snapshot ? 'ready' : 'loading');
  const [error, setError] = useState<string | null>(null);
  const [realtime, setRealtime] = useState<string>(adapter.kind === 'demo' ? 'demo' : 'connecting');
  const lastStatus = useRef<string>('');

  const load = useCallback(async () => {
    if (adapter.snapshot) { setDb(adapter.snapshot()); setState('ready'); return; }
    setState((s) => (s === 'ready' ? 'ready' : 'loading'));
    try {
      const now = adapter.now();
      const entries = await Promise.all(LIVE_TABLES.map(async (t) => [t, await adapter.list(t, liveQuery(t, now))] as const));
      const next = emptyDb() as unknown as Record<TableName, unknown[]>;
      for (const [t, rows] of entries) next[t] = rows;
      setDb(next as unknown as Db);
      setError(null);
      setState('ready');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setState('error');
    }
  }, [adapter]);

  useEffect(() => {
    if (!enabled) return;
    if (!adapter.snapshot) void load();
    const unsubscribe = adapter.subscribe(REALTIME_TABLES, (c) => setDb((d) => applyChange(d, c)), (status) => {
      // After a dropped connection, reload once so changes missed while offline show up.
      if (status === 'SUBSCRIBED' && ['CHANNEL_ERROR', 'TIMED_OUT', 'CLOSED'].includes(lastStatus.current)) void load();
      lastStatus.current = status;
      setRealtime(status);
    });
    return unsubscribe;
  }, [adapter, enabled, load]);

  const applyRows = useCallback(<T extends TableName>(table: T, rows: Row<T>[]) => {
    setDb((d) => upsertRows(d, table, rows as unknown as Record<string, unknown>[]));
  }, []);
  const refreshTable = useCallback(async (table: TableName) => {
    const rows = await adapter.list(table, liveQuery(table, adapter.now()));
    setDb((d) => ({ ...d, [table]: rows }) as Db);
  }, [adapter]);
  const replace = useCallback((next: Db) => setDb(next), []);
  return { db, state, error, realtime, reload: load, applyRows, refreshTable, replace };
}

// ------------------------------------------------------------------ toasts

export interface Toast { id: number; kind: 'ok' | 'error'; text: string }

export function useToasts() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seq = useRef(0);
  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const push = useCallback((kind: Toast['kind'], text: string) => {
    const id = ++seq.current;
    setToasts((t) => [...t.slice(-3), { id, kind, text }]);
    setTimeout(() => dismiss(id), kind === 'error' ? 12000 : 5000);
  }, [dismiss]);
  return { toasts, push, dismiss };
}

// ------------------------------------------------------------------ actions

export interface Actions {
  // v2: packages and the agent (CONTRACTS §11-§12)
  approvePackage(oppId: number): Promise<boolean>;
  skipPackage(oppId: number, reason?: string): Promise<boolean>;
  decideItem(oppId: number, item: { kind: ItemKind; id: number }, decision: 'approve' | 'skip'): Promise<boolean>;
  saveApplication(a: Application, fields: unknown[], coverLetter: string | null): Promise<boolean>;
  setStage(opp: Opportunity, stage: OppStage, opts?: { reason?: string | null; text?: string; at?: string | null }): Promise<boolean>;
  ownerTask(oppId: number | null, type: TaskType, payload: Record<string, unknown>, done: string): Promise<boolean>;
  answerNotification(n: Notification, response: NotifyResponse | null): Promise<boolean>;
  retryApplication(a: Application, oppId: number | null): Promise<boolean>;
  withdrawApplication(a: Application): Promise<boolean>;
  setAgentEnabled(enabled: boolean): Promise<boolean>;
  setAutonomy(mode: Autonomy): Promise<boolean>;
  setSwitch(key: SwitchKey, value: boolean): Promise<boolean>;
  saveCaps(caps: Record<string, unknown>): Promise<boolean>;
  // v1
  approve(o: Outreach): Promise<boolean>;
  skipOutreach(o: Outreach): Promise<boolean>;
  saveDraft(o: Outreach, subject: string | null, body: string): Promise<boolean>;
  decideMatch(m: Match, job: Job | undefined, decision: 'pursue' | 'skip'): Promise<boolean>;
  setJobStatus(j: Job, status: 'pursuing' | 'skipped' | 'applied' | 'closed'): Promise<boolean>;
  setArtifactStatus(a: Artifact, status: 'chosen' | 'built' | 'dropped'): Promise<boolean>;
  setRepoUrl(a: Artifact, url: string | null): Promise<boolean>;
  logEvent(companyId: number, type: DashboardEventType, text: string, opts?: { jobId?: number | null; at?: string | null }): Promise<boolean>;
  saveSettings(values: SettingsValues, row: SettingsRow | null): Promise<boolean>;
  sendApproved(ids: number[]): Promise<SendResult | null>;
}

const STALE = 'This item changed since it was loaded (it may have been sent or skipped already). The list has been refreshed.';

const SWITCH_TEXT: Record<SwitchKey, [string, string]> = {
  send_enabled: ['Sending turned on', 'Sending turned off'],
  send_to_self: ['Test mode on: emails go to your own inbox', 'Test mode off: emails go to the real recipients'],
  submit_enabled: ['Real submissions turned on', 'Real submissions turned off (dry run)'],
};

export function useActions(adapter: DataAdapter, data: ReturnType<typeof useDb>, toast: (k: Toast['kind'], t: string) => void): { actions: Actions; busy: ReadonlySet<string> } {
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const { applyRows, refreshTable } = data;
  // Plans are computed from the latest data, not the data the actions were created with.
  const dbRef = useRef(data.db);
  dbRef.current = data.db;

  const actions = useMemo<Actions>(() => {
    const run = async <R,>(key: string, fn: () => Promise<R>, ok?: string): Promise<R | null> => {
      setBusy((b) => new Set(b).add(key));
      try {
        const r = await fn();
        if (ok) toast('ok', ok);
        return r;
      } catch (e) {
        toast('error', e instanceof Error ? e.message : String(e));
        return null;
      } finally {
        setBusy((b) => { const n = new Set(b); n.delete(key); return n; });
      }
    };
    const update = async <T extends TableName>(table: T, key: Record<string, unknown>, values: Partial<Row<T>>) => {
      const rows = await adapter.update(table, key as never, values);
      if (!rows.length) {
        await refreshTable(table).catch(() => undefined);
        throw new Error(STALE);
      }
      applyRows(table, rows);
      return rows;
    };
    const nowIso = () => adapter.now().toISOString();
    const event = async (companyId: number | null, jobId: number | null, type: string, payload: Record<string, unknown>) => {
      const rows = await adapter.insert('events', [{ company_id: companyId, job_id: jobId, type, payload }]);
      applyRows('events', rows);
    };
    const execute = async (plan: Plan) => {
      if (!plan.ok) throw new Error(plan.problems.join(' '));
      const r = await runPlan(adapter, plan);
      for (const c of r.changed) if (c.rows.length) applyRows(c.table, c.rows as never);
      if (!r.ok) {
        await Promise.all(['opportunities', 'outreach', 'applications', 'resume_versions'].map((t) => refreshTable(t as TableName))).catch(() => undefined);
        throw new Error(`${r.failed?.error ?? 'Something failed.'}${r.done.length ? ` ${r.done.length} step${r.done.length === 1 ? '' : 's'} before it went through; press the button again to finish.` : ''}`);
      }
      return r;
    };
    const settingsRow = () => dbRef.current.settings[0] ?? null;
    const saveSettingsValues = async (values: Partial<SettingsRow>) => {
      const row = settingsRow();
      if (row) return update('settings', { owner_id: row.owner_id }, values);
      const rows = await adapter.insert('settings', [values]);
      applyRows('settings', rows);
      return rows;
    };
    const vxNow = () => buildV2Index(dbRef.current);
    return {
      approvePackage: async (oppId) => (await run(`opp:${oppId}`, () => execute(planApprovePackage(dbRef.current, vxNow(), oppId, nowIso())),
        'Package approved. The agent applies and sends on its next cycle.')) !== null,
      skipPackage: async (oppId, reason) => (await run(`opp:${oppId}`, () => execute(planSkipPackage(dbRef.current, vxNow(), oppId, nowIso(), reason || 'skipped by owner')),
        'Skipped. The opportunity is closed and nothing will be sent.')) !== null,
      decideItem: async (oppId, item, decision) => (await run(`opp:${oppId}`, async () => {
        const plan = planDecideItem(dbRef.current, vxNow(), oppId, item, decision, nowIso());
        const r = await execute(plan);
        return r;
      }, decision === 'approve' ? 'Approved.' : 'Skipped.')) !== null,
      saveApplication: async (a, fields, coverLetter) => (await run(`app:${a.id}`, () => update('applications', { id: a.id }, { fields, cover_letter: coverLetter }), 'Answers saved.')) !== null,
      setStage: async (opp, stage, opts) => (await run(`opp:${opp.id}`, async () => {
        const values: Record<string, unknown> = { stage, stage_updated_at: nowIso() };
        if (stage === 'closed' || stage === 'rejected') values.closed_reason = opts?.reason ?? (stage === 'rejected' ? 'rejected' : 'closed by owner');
        if (stage === 'blocked') values.blocked_reason = opts?.reason ?? 'paused by owner';
        await update('opportunities', { id: opp.id }, values as Partial<Opportunity>);
        await event(opp.company_id, opp.job_id, 'stage_changed', { opportunity_id: opp.id, from: opp.stage, to: stage, by: OWNER_BY, reason: opts?.reason ?? null });
        // The v1 event types keep the reply logic and the Results page in step.
        const v1: Partial<Record<OppStage, DashboardEventType>> = { interviewing: 'interview', offer: 'offer', rejected: 'rejected', closed: 'closed' };
        const t = v1[stage];
        if (t && (opts?.text || opts?.at || stage === 'rejected')) {
          const payload: Record<string, unknown> = { text: opts?.text ?? '', source: 'dashboard', opportunity_id: opp.id };
          if (opts?.at) payload.at = opts.at;
          await event(opp.company_id, opp.job_id, t, payload);
        }
        return true;
      }, `Moved to ${stage.replace('_', ' ')}.`)) !== null,
      ownerTask: async (oppId, type, payload, done) => (await run(`task:${oppId ?? 'none'}:${type}`, async () => {
        const rows = await adapter.insert('tasks', [{ type, opportunity_id: oppId, payload: { ...payload, by: 'owner' }, priority: 80, run_after: nowIso() }]);
        applyRows('tasks', rows);
        return rows;
      }, done)) !== null,
      answerNotification: async (n, response) => (await run(`ntf:${n.id}`, async () => {
        await update('notifications', { id: n.id }, { status: 'answered', response, responded_at: nowIso() });
        const opp = n.opportunity_id !== null ? dbRef.current.opportunities.find((o) => o.id === n.opportunity_id) : undefined;
        await event(opp?.company_id ?? null, opp?.job_id ?? null, 'owner_answered', { notification_id: n.id, opportunity_id: n.opportunity_id, response, channel: 'dashboard', by: OWNER_BY });
        return true;
      })) !== null,
      retryApplication: async (a, oppId) => (await run(`app:${a.id}`, async () => {
        // apply only submits approved applications: approving again is the owner's act; the task asks the agent to try.
        await update('applications', { id: a.id }, { status: 'approved' });
        const rows = await adapter.insert('tasks', [{ type: 'apply', opportunity_id: oppId, payload: { by: 'owner', retry: true, application_id: a.id }, priority: 90, run_after: nowIso() }]);
        applyRows('tasks', rows);
        return true;
      }, 'Thanks. The agent tries the form again on its next cycle.')) !== null,
      withdrawApplication: async (a) => (await run(`app:${a.id}`, () => update('applications', { id: a.id }, { status: 'withdrawn' }), 'Application withdrawn. It will not be submitted.')) !== null,
      setAgentEnabled: async (enabled) => (await run('agent', async () => {
        try {
          await saveSettingsValues({ agent_enabled: enabled });
        } catch (e) {
          const msg = e instanceof Error ? e.message : String(e);
          // Stopping must always be possible: say how to do it without the dashboard.
          throw new Error(enabled ? msg : `Could not stop the agent from here (${msg}). Stop it on the computer that runs it: run "jobpilot agent stop", or create the file data/STOP.`);
        }
        await event(null, null, enabled ? 'agent_started' : 'agent_stopped', { by: OWNER_BY, reason: enabled ? 'started from the dashboard' : 'stopped from the dashboard' });
        return true;
      }, enabled ? 'Agent started. It picks up work on its next cycle.' : 'Agent stopped. Nothing runs until you start it again.')) !== null,
      setAutonomy: async (mode) => (await run('autonomy', async () => {
        await saveSettingsValues({ autonomy: mode });
        await event(null, null, 'note', { text: `Approval mode set to ${mode.replace('_', ' ')}`, kind: 'settings', setting: 'autonomy', value: mode, by: OWNER_BY });
        return true;
      }, 'Approval mode saved.')) !== null,
      setSwitch: async (key, value) => (await run(`switch:${key}`, async () => {
        await saveSettingsValues({ caps: capsWithSwitch(settingsRow(), key, value) });
        await event(null, null, 'note', { text: SWITCH_TEXT[key][value ? 0 : 1], kind: 'settings', setting: key, value, by: OWNER_BY });
        return true;
      }, `${SWITCH_TEXT[key][value ? 0 : 1]}.`)) !== null,
      saveCaps: async (caps) => (await run('caps', async () => {
        await saveSettingsValues({ caps });
        await event(null, null, 'note', { text: 'Daily limits changed', kind: 'settings', setting: 'caps', by: OWNER_BY });
        return true;
      }, 'Limits saved.')) !== null,
      approve: async (o) => (await run(`outreach:${o.id}`, () => update('outreach', { id: o.id }, { status: 'approved' }), 'Approved. It goes out on the next send.')) !== null,
      skipOutreach: async (o) => (await run(`outreach:${o.id}`, () => update('outreach', { id: o.id }, { status: 'skipped' }), 'Skipped.')) !== null,
      saveDraft: async (o, subject, body) => (await run(`outreach:${o.id}`, () => update('outreach', { id: o.id }, { subject, body }), 'Draft saved.')) !== null,
      decideMatch: async (m, job, decision) => (await run(`match:${m.job_id}`, async () => {
        await update('matches', { job_id: m.job_id }, { decided: decision, decided_at: nowIso() });
        // CONTRACTS §3: pursue also sets jobs.status = 'pursuing'. Never move a job backwards.
        if (job && decision === 'pursue' && ['new', 'shortlisted', 'skipped'].includes(job.status)) await update('jobs', { id: job.id }, { status: 'pursuing' });
        if (job && decision === 'skip' && ['new', 'shortlisted', 'pursuing'].includes(job.status)) await update('jobs', { id: job.id }, { status: 'skipped' });
        return true;
      }, decision === 'pursue' ? 'Pursuing. Research and drafts follow on the next daily run.' : 'Skipped.')) !== null,
      setJobStatus: async (j, status) => (await run(`job:${j.id}`, () => update('jobs', { id: j.id }, { status }), `Job marked ${status}.`)) !== null,
      setArtifactStatus: async (a, status) => (await run(`artifact:${a.id}`, () => update('artifacts', { id: a.id }, { status }), `Artifact ${status}.`)) !== null,
      setRepoUrl: async (a, url) => (await run(`artifact:${a.id}`, () => update('artifacts', { id: a.id }, { repo_url: url }), 'Repo link saved.')) !== null,
      logEvent: async (companyId, type, text, opts) => (await run(`event:${companyId}`, async () => {
        const payload: Record<string, unknown> = { text, source: 'dashboard' };
        if (opts?.at) payload.at = opts.at;
        const rows = await adapter.insert('events', [{ company_id: companyId, job_id: opts?.jobId ?? null, type, payload }]);
        applyRows('events', rows);
        return rows;
      }, `${type === 'note' ? 'Note' : type.charAt(0).toUpperCase() + type.slice(1)} logged.`)) !== null,
      saveSettings: async (values, row) => (await run('settings', async () => {
        if (row) return update('settings', { owner_id: row.owner_id }, values);
        const rows = await adapter.insert('settings', [values]); // first save: the row does not exist yet
        applyRows('settings', rows);
        return rows;
      }, 'Settings saved.')) !== null,
      sendApproved: (ids) => run('send', async () => {
        // An empty list means "every approved row" to both senders; the button only ever sends what it showed.
        if (!ids.length) throw new Error('Nothing approved is due, so nothing was sent.');
        try {
          return await adapter.invoke('send-approved', { outreach_ids: ids });
        } finally {
          // The sender changed rows server-side (even when it stopped early). Realtime also delivers them; a refresh
          // makes sure the screen matches the database. The demo emits its changes directly.
          if (adapter.kind === 'live') {
            await Promise.all(['outreach', 'events', 'messages', 'artifacts'].map((t) => refreshTable(t as TableName))).catch(() => undefined);
          }
        }
      }),
    };
  }, [adapter, applyRows, refreshTable, toast]);
  return { actions, busy };
}

// ------------------------------------------------------------------ context

export interface AppState {
  adapter: DataAdapter;
  db: Db;
  ix: Index;
  vx: V2Index;
  eff: Effective;
  /** Demo data is synthetic: no link in it leads anywhere real. */
  syntheticData: boolean;
  now: Date;
  tz: string;
  route: Route;
  nav: (tab: Tab, id?: number | null, sub?: string | null) => void;
  actions: Actions;
  busy: ReadonlySet<string>;
  reload: () => Promise<void>;
  replaceDb: (db: Db) => void;
}

const Ctx = createContext<AppState | null>(null);

export function AppProvider({ value, children }: { value: AppState; children: ReactNode }) {
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useApp(): AppState {
  const v = useContext(Ctx);
  if (!v) throw new Error('useApp outside AppProvider');
  return v;
}

export function useDerived(db: Db) {
  const ix = useMemo(() => buildIndex(db), [db]);
  const vx = useMemo(() => buildV2Index(db), [db]);
  const eff = useMemo(() => effectiveSettings(db.settings[0]), [db.settings]);
  return { ix, vx, eff };
}
