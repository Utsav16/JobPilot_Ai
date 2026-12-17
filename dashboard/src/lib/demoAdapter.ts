// DemoAdapter: the whole database in memory, seeded from demo.json (or the bundled synthetic sample).
// Edits are kept as a small operation log in localStorage and replayed on load; "Reset demo" drops the log.
// Sending is faked with the real sender's rules: approved email rows that are due become `sent` with fake Gmail
// ids, within the cap, never in quiet hours, never for a row that is not `approved`. Nothing leaves the browser
// (the demo CSP is connect-src 'none').
import {
  applyQuery, matchesWhere, type Change, type DataAdapter, type DemoControls, type Query, type SearchQuery,
  type SearchResult, type SendOutcome, type SendRequest, type SendResult, type Where,
} from './adapter';
import { normalizeDataset } from './dataset';
import { GuardError, guardInsert, guardUpdate } from './guards';
import { keywordScore, rankHits, searchTerms } from './search';
import { looksSynthetic } from './links';
import { describeSend, planSend } from './sender';
import { DEFAULT_PREFERENCES, DEFAULT_QUIET, DEFAULT_SEND_CAP, DEFAULT_WEIGHTS } from './settings';
import { TABLES, type Db, type DemoDataset, type Outreach, type Row, type TableName } from './types';

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export function memoryStorage(): StorageLike {
  const m = new Map<string, string>();
  return {
    getItem: (k) => (m.has(k) ? m.get(k)! : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: (k) => { m.delete(k); },
  };
}

/** window.localStorage when it works (it can throw for file:// pages with strict privacy settings). */
export function browserStorage(): StorageLike | null {
  try {
    const s = globalThis.localStorage;
    const probe = '__jobpilot_probe__';
    s.setItem(probe, '1');
    s.removeItem(probe);
    return s;
  } catch {
    return null;
  }
}

type Actor = 'owner' | 'sender';
interface Op {
  actor: Actor;
  op: 'update' | 'insert';
  table: TableName;
  key?: Where;
  values?: Record<string, unknown>;
  rows?: Record<string, unknown>[];
  at?: string; // when it happened, so a replay keeps created_at / updated_at
}
interface Overlay { v: 1; base: string; ops: Op[]; lastNow: number }

export interface DemoOptions {
  storage?: StorageLike | null;
  storageKey?: string;
  /** Banner label for the bundled dataset, e.g. "synthetic sample" or "demo.json exported 15 Dec". */
  label?: string;
  /** Real clock in ms (tests pass a fake). The demo clock starts at generated_at and moves with it. */
  clock?: () => number;
}

// Tables whose database trigger sets updated_at on every update (both migrations).
const TOUCH_UPDATED_AT: TableName[] = ['companies', 'artifacts', 'outreach', 'documents', 'settings', 'opportunities', 'applications', 'tasks', 'brain_lessons'];

function clone<T>(v: T): T {
  return v === undefined ? v : (JSON.parse(JSON.stringify(v)) as T);
}

function baseId(ds: DemoDataset): string {
  const counts = TABLES.map((t) => (ds.tables[t]?.length ?? 0)).join('.');
  return `${ds.generated_at}|${ds.owner_id}|${counts}`;
}

function randomId(prefix: string): string {
  let s = '';
  for (let i = 0; i < 12; i++) s += 'abcdefghijklmnopqrstuvwxyz0123456789'[Math.floor(Math.random() * 36)];
  return `${prefix}-${s}`;
}

export class DemoAdapter implements DataAdapter {
  readonly kind = 'demo' as const;
  readonly demo: DemoControls;
  private bundled: DemoDataset;
  private bundledLabel: string;
  private bundledSynthetic: boolean;
  private base: DemoDataset;
  private label: string;
  private fromFile = false;
  private synthetic: boolean;
  private db: Db = {} as Db;
  private ops: Op[] = [];
  private nextId: Partial<Record<TableName, number>> = {};
  private listeners = new Set<{ tables: Set<TableName>; cb: (c: Change) => void }>();
  private storage: StorageLike | null;
  private key: string;
  private clock: () => number;
  private t0Real = 0;
  private t0Demo = 0;

  constructor(dataset: unknown, opts: DemoOptions = {}) {
    this.bundled = normalizeDataset(dataset);
    this.bundledLabel = opts.label ?? 'synthetic sample';
    this.bundledSynthetic = looksSynthetic(this.bundled as unknown as { note?: unknown; tables?: Record<string, unknown> });
    this.synthetic = this.bundledSynthetic;
    this.storage = opts.storage === undefined ? browserStorage() : opts.storage;
    this.key = opts.storageKey ?? 'jobpilot.demo.v1';
    this.clock = opts.clock ?? (() => Date.now());
    this.base = this.bundled;
    this.label = this.bundledLabel;

    // A demo.json the owner picked earlier, if it was small enough to keep.
    const saved = this.read<{ label: string; dataset: unknown }>(this.key + '.dataset');
    if (saved) {
      try {
        this.base = normalizeDataset(saved.dataset);
        this.label = saved.label;
        this.fromFile = true;
        this.synthetic = looksSynthetic(this.base as unknown as { note?: unknown; tables?: Record<string, unknown> });
      } catch {
        this.remove(this.key + '.dataset');
      }
    }
    const overlay = this.read<Overlay>(this.key);
    this.rebuild(overlay && overlay.v === 1 && overlay.base === baseId(this.base) ? overlay : null);

    this.demo = {
      source: () => ({ label: this.label, generatedAt: this.base.generated_at, fromFile: this.fromFile, synthetic: this.synthetic }),
      reset: () => this.reset(),
      load: (raw, label) => this.loadDataset(raw, label),
    };
  }

  // ------------------------------------------------------------------ state

  private read<T>(key: string): T | null {
    if (!this.storage) return null;
    try {
      const s = this.storage.getItem(key);
      return s ? (JSON.parse(s) as T) : null;
    } catch {
      return null;
    }
  }

  private remove(key: string): void {
    try { this.storage?.removeItem(key); } catch { /* storage unavailable */ }
  }

  private persist(): void {
    if (!this.storage) return;
    const overlay: Overlay = { v: 1, base: baseId(this.base), ops: this.ops, lastNow: this.now().getTime() };
    try {
      this.storage.setItem(this.key, JSON.stringify(overlay));
    } catch {
      /* quota: edits stay in memory for this session */
    }
  }

  private rebuild(overlay: Overlay | null): void {
    const db = {} as Record<TableName, Record<string, unknown>[]>;
    for (const t of TABLES) db[t] = clone((this.base.tables[t] ?? []) as unknown as Record<string, unknown>[]);
    this.db = db as unknown as Db;
    for (const t of TABLES) {
      const ids = (db[t] as { id?: unknown }[]).map((r) => (typeof r.id === 'number' ? r.id : 0));
      this.nextId[t] = (ids.length ? Math.max(...ids) : 0) + 1;
    }
    this.ops = [];
    const start = Date.parse(this.base.generated_at);
    this.t0Demo = Math.max(Number.isFinite(start) ? start : Date.now(), overlay?.lastNow ?? 0);
    this.t0Real = this.clock();
    for (const op of overlay?.ops ?? []) {
      try {
        if (op.op === 'update' && op.key && op.values) this.applyUpdate(op.table, op.key, op.values, op.actor, op.at);
        if (op.op === 'insert' && op.rows) this.applyInsert(op.table, op.rows, op.actor, op.at);
        this.ops.push(op);
      } catch {
        /* an op that no longer applies is dropped */
      }
    }
  }

  private reset(): void {
    this.remove(this.key);
    this.remove(this.key + '.dataset');
    this.base = this.bundled;
    this.label = this.bundledLabel;
    this.fromFile = false;
    this.synthetic = this.bundledSynthetic;
    this.rebuild(null);
  }

  private loadDataset(raw: unknown, label: string): { persisted: boolean } {
    const ds = normalizeDataset(raw);
    this.base = ds;
    this.label = label;
    this.fromFile = true;
    this.synthetic = looksSynthetic(ds as unknown as { note?: unknown; tables?: Record<string, unknown> });
    this.remove(this.key);
    let persisted = false;
    if (this.storage) {
      try {
        this.storage.setItem(this.key + '.dataset', JSON.stringify({ label, dataset: ds }));
        persisted = true;
      } catch {
        this.remove(this.key + '.dataset');
      }
    }
    this.rebuild(null);
    return { persisted };
  }

  private emit(table: TableName, type: Change['type'], row: Record<string, unknown> | null, old: Record<string, unknown> | null): void {
    for (const l of this.listeners) if (l.tables.has(table)) l.cb({ table, type, row: clone(row), old: clone(old) });
  }

  private rows(table: TableName): Record<string, unknown>[] {
    return this.db[table] as unknown as Record<string, unknown>[];
  }

  private applyUpdate(table: TableName, key: Where, values: Record<string, unknown>, actor: Actor, at?: string): Record<string, unknown>[] {
    const k = actor === 'owner' ? guardUpdate(table, key, values) : key;
    const targets = this.rows(table).filter((r) => matchesWhere(r, k));
    if (actor === 'owner' && table === 'outreach') {
      // Same rules as the database trigger outreach_guard.
      for (const r of targets) {
        if (r.status === 'sent' && ('body' in values || 'subject' in values)) throw new GuardError('sent messages are read-only');
      }
    }
    const stamp = at ?? this.now().toISOString();
    const changed: Record<string, unknown>[] = [];
    for (const r of targets) {
      const old = { ...r };
      Object.assign(r, values);
      if (TOUCH_UPDATED_AT.includes(table)) r.updated_at = stamp;
      changed.push(r);
      this.emit(table, 'UPDATE', r, old);
    }
    return changed;
  }

  private applyInsert(table: TableName, rows: Record<string, unknown>[], actor: Actor, at?: string): Record<string, unknown>[] {
    if (actor === 'owner') guardInsert(table, rows, this.rows(table).length);
    const stamp = at ?? this.now().toISOString();
    const out: Record<string, unknown>[] = [];
    for (const r of rows) {
      const row: Record<string, unknown> = { ...this.defaults(table, stamp), ...r, owner_id: this.base.owner_id };
      if (!['settings', 'bandit_arms', 'matches'].includes(table)) {
        const id = this.nextId[table] ?? 1;
        this.nextId[table] = id + 1;
        row.id = id;
      }
      this.rows(table).push(row);
      out.push(row);
      this.emit(table, 'INSERT', row, null);
    }
    return out;
  }

  private defaults(table: TableName, stamp: string): Record<string, unknown> {
    switch (table) {
      case 'events': return { company_id: null, job_id: null, payload: {}, created_at: stamp };
      case 'messages': return { outreach_id: null, company_id: null, contact_id: null, classification: null, handled: false, job_id: null, extracted: {}, created_at: stamp };
      case 'tasks': return {
        opportunity_id: null, payload: {}, status: 'queued', priority: 50, run_after: stamp, attempts: 0, max_attempts: 3,
        locked_by: null, locked_at: null, result: null, error: null, created_at: stamp, updated_at: stamp,
      };
      case 'settings': return { daily_send_cap: DEFAULT_SEND_CAP, quiet_hours: { ...DEFAULT_QUIET }, scoring_weights: { ...DEFAULT_WEIGHTS }, preferences: { ...DEFAULT_PREFERENCES }, updated_at: stamp };
      default: return { created_at: stamp };
    }
  }

  // ------------------------------------------------------------------ DataAdapter

  now(): Date {
    return new Date(this.t0Demo + Math.max(0, this.clock() - this.t0Real));
  }

  snapshot(): Db {
    return clone(this.db);
  }

  async list<T extends TableName>(table: T, query?: Query): Promise<Row<T>[]> {
    return clone(applyQuery(this.rows(table), query)) as unknown as Row<T>[];
  }

  async update<T extends TableName>(table: T, key: Where, values: Partial<Row<T>>): Promise<Row<T>[]> {
    const vals = values as Record<string, unknown>;
    const at = this.now().toISOString();
    const changed = this.applyUpdate(table, key, vals, 'owner', at);
    if (changed.length) {
      this.ops.push({ actor: 'owner', op: 'update', table, key, values: clone(vals), at });
      this.persist();
    }
    return clone(changed) as unknown as Row<T>[];
  }

  async insert<T extends TableName>(table: T, rows: Partial<Row<T>>[]): Promise<Row<T>[]> {
    const rs = rows as Record<string, unknown>[];
    const at = this.now().toISOString();
    const out = this.applyInsert(table, rs, 'owner', at);
    this.ops.push({ actor: 'owner', op: 'insert', table, rows: clone(rs), at });
    this.persist();
    return clone(out) as unknown as Row<T>[];
  }

  subscribe(tables: readonly TableName[], onChange: (c: Change) => void, onStatus?: (s: string) => void): () => void {
    const l = { tables: new Set(tables), cb: onChange };
    this.listeners.add(l);
    onStatus?.('demo');
    return () => { this.listeners.delete(l); };
  }

  async invoke(fn: 'send-approved', body: SendRequest): Promise<SendResult> {
    if (fn !== 'send-approved') throw new Error(`Unknown function ${String(fn)}`);
    const now = this.now();
    const plan = planSend(this.db, now, body?.outreach_ids);
    const sentIds: number[] = [];
    const failed: SendOutcome[] = [];
    plan.send.forEach((o, i) => {
      const error = this.fakeSend(o, new Date(now.getTime() + i * 1000));
      if (error) failed.push({ id: o.id, reason: error });
      else sentIds.push(o.id);
    });
    if (plan.send.length) this.persist();
    const result = {
      ok: true, sent: sentIds.length, sent_ids: sentIds, skipped: plan.skipped, failed,
      cap: plan.cap, sent_today: plan.sentToday + sentIds.length, quiet_hours: plan.quiet, fake: true,
    };
    const message = describeSend(result) + (sentIds.length ? ' Demo: fake Gmail ids, nothing left the browser.' : '');
    return { ...result, message };
  }

  /**
   * The sender's own writes (it may set `sent`/`failed`; the owner may not). Like the real sender, a follow-up or
   * reply with no earlier message to thread onto fails instead of starting a new thread. Returns an error or null.
   */
  private fakeSend(o: Outreach, at: Date): string | null {
    const iso = at.toISOString();
    const previous = (this.db.outreach as Outreach[])
      .filter((r) => r.id !== o.id && r.status === 'sent' && r.company_id === o.company_id && r.to_email === o.to_email && r.gmail_thread_id)
      .sort((a, b) => (b.sent_at ?? '').localeCompare(a.sent_at ?? ''))[0];
    const threaded = ['followup1', 'followup2', 'reply'].includes(o.kind);
    const thread = o.gmail_thread_id ?? previous?.gmail_thread_id ?? (threaded ? null : randomId('demo-thread'));
    const key: Where = { id: o.id, status: 'approved' };
    if (!thread) {
      const error = 'nothing to thread onto: no earlier message in this conversation';
      const values = { status: 'failed', error };
      this.applyUpdate('outreach', key, values, 'sender', iso);
      this.ops.push({ actor: 'sender', op: 'update', table: 'outreach', key, values, at: iso });
      const ev = { company_id: o.company_id, job_id: o.job_id, type: 'error', payload: { message: `send failed: ${error}`, outreach_id: o.id, fake: true } };
      this.applyInsert('events', [ev], 'sender', iso);
      this.ops.push({ actor: 'sender', op: 'insert', table: 'events', rows: [ev], at: iso });
      return error;
    }
    const values = { status: 'sent', sent_at: iso, gmail_message_id: randomId('demo-msg'), gmail_thread_id: thread, error: null };
    this.applyUpdate('outreach', key, values, 'sender', iso);
    this.ops.push({ actor: 'sender', op: 'update', table: 'outreach', key, values, at: iso });
    const event = { company_id: o.company_id, job_id: o.job_id, type: 'sent', payload: { outreach_id: o.id, kind: o.kind, fake: true } };
    const subject = o.subject ?? (previous?.subject ? `Re: ${previous.subject.replace(/^re:\s*/i, '')}` : null);
    const message = {
      outreach_id: o.id, company_id: o.company_id, contact_id: o.contact_id, direction: 'out', gmail_message_id: values.gmail_message_id,
      gmail_thread_id: thread, from_addr: 'you (demo)', to_addr: o.to_email, subject, snippet: o.body.replace(/\s+/g, ' ').slice(0, 120),
      body: o.body, received_at: iso, classification: null, handled: true,
    };
    this.applyInsert('events', [event], 'sender', iso);
    this.applyInsert('messages', [message], 'sender', iso);
    this.ops.push({ actor: 'sender', op: 'insert', table: 'events', rows: [event], at: iso });
    this.ops.push({ actor: 'sender', op: 'insert', table: 'messages', rows: [message], at: iso });
    if (o.artifact_id) {
      const art = this.rows('artifacts').find((a) => a.id === o.artifact_id);
      if (art && art.status === 'built') {
        const ak: Where = { id: o.artifact_id, status: 'built' };
        this.applyUpdate('artifacts', ak, { status: 'shared' }, 'sender', iso);
        this.ops.push({ actor: 'sender', op: 'update', table: 'artifacts', key: ak, values: { status: 'shared' }, at: iso });
      }
    }
    return null;
  }

  async search(q: SearchQuery): Promise<SearchResult> {
    const terms = searchTerms(q.text ?? '');
    const label = 'Keyword search (demo data): matches words, not meaning';
    if (!terms.length) return { method: 'keyword', label, terms, hits: [] };
    const docs = new Map(this.db.documents.map((d) => [d.id, d]));
    const kinds = q.kinds && q.kinds.length ? new Set(q.kinds) : null;
    const pool = this.db.chunks.length
      ? this.db.chunks.map((c) => ({ chunk_id: c.id, document_id: c.document_id, content: c.content }))
      : this.db.documents.map((d) => ({ chunk_id: -d.id, document_id: d.id, content: d.content ?? '' }));
    const hits = [];
    for (const c of pool) {
      const d = docs.get(c.document_id);
      if (!d) continue;
      if (kinds && !kinds.has(d.kind)) continue;
      if (q.company_id != null && d.company_id !== q.company_id) continue;
      const score = keywordScore(c.content, d.title, terms);
      if (score > 0) hits.push({ chunk_id: c.chunk_id, document_id: d.id, kind: d.kind, title: d.title, content: c.content, score });
    }
    return { method: 'keyword', label, terms, hits: rankHits(hits, q.k ?? 10) };
  }
}
