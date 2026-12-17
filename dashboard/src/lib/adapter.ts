// The one interface the views talk to. DemoAdapter (in-memory + localStorage) and SupabaseAdapter (supabase-js,
// RLS, Realtime) both implement it, so every view and test runs the same way in both modes.
import type { Db, Row, TableName } from './types';

/**
 * Filters, ANDed — the same shapes as worker/jobpilot/store/base.py:
 *   {status: 'draft'}                      equality
 *   {status: ['in', ['draft','approved']]}
 *   {score: ['gte', 60]}  ('gt' | 'lte' | 'lt' | 'neq')
 *   {decided: ['is', null]}                IS NULL       ['not_null', true] → IS NOT NULL
 *   {title: ['ilike', '%engineer%']}       case-insensitive LIKE
 */
export type Scalar = string | number | boolean | null;
export type Cond =
  | Scalar
  | ['in', Scalar[]]
  | ['gte' | 'gt' | 'lte' | 'lt' | 'neq', Scalar]
  | ['is', null]
  | ['not_null', true]
  | ['ilike', string];
export type Where = Record<string, Cond>;

export interface Query {
  where?: Where;
  order?: string;
  desc?: boolean;
  limit?: number;
  /** Columns to fetch (default: all). */
  columns?: string[];
}

export type ChangeType = 'INSERT' | 'UPDATE' | 'DELETE';
export interface Change {
  table: TableName;
  type: ChangeType;
  row: Record<string, unknown> | null;
  old: Record<string, unknown> | null;
}

export interface SendRequest {
  /** Rows the owner expects to go out. The sender re-checks every one: only `approved` rows are ever sent. */
  outreach_ids?: number[];
}
export interface SendOutcome { id: number; reason: string }
/**
 * Mirrors the send-approved Edge Function's answer ({sent, skipped, failed, cap, sent_today, quiet_hours}),
 * with `sent` as a count, the sent ids separately, and a one-line message for the UI.
 */
export interface SendResult {
  ok: boolean; // false when the sender stopped early (e.g. Gmail authorisation failed); earlier results still count
  sent: number;
  sent_ids: number[];
  skipped: SendOutcome[]; // not sent and left as they were: not approved, quiet hours, scheduled later, cap reached
  failed: SendOutcome[]; // the sender tried and the row is now `failed`
  cap: number | null;
  sent_today: number | null;
  quiet_hours: boolean | null;
  message: string;
  fake: boolean;
  raw?: unknown;
}

export interface SearchQuery {
  text: string;
  kinds?: string[];
  company_id?: number | null;
  k?: number;
  /** A 768-float query embedding. The browser cannot make one, so the views never pass it. */
  embedding?: number[];
}
export interface SearchHit { chunk_id: number; document_id: number; kind: string; title: string; content: string; score: number }
export interface SearchResult { method: 'keyword' | 'hybrid'; label: string; terms: string[]; hits: SearchHit[] }

export interface AuthApi {
  /** Current user's email, or null when signed out. */
  currentUser(): Promise<{ email: string | null; id: string } | null>;
  signIn(email: string, password: string): Promise<void>;
  signOut(): Promise<void>;
  onChange(cb: (user: { email: string | null; id: string } | null) => void): () => void;
}

export interface DemoControls {
  /** Where the data came from, for the banner. `synthetic`: made-up data, so no link in it leads anywhere real. */
  source(): { label: string; generatedAt: string; fromFile: boolean; synthetic: boolean };
  reset(): void;
  /** Replace the dataset with a demo.json picked by the owner (parsed JSON). Throws on a bad shape. */
  load(dataset: unknown, label: string): { persisted: boolean };
}

export interface DataAdapter {
  readonly kind: 'demo' | 'live';
  list<T extends TableName>(table: T, query?: Query): Promise<Row<T>[]>;
  /** Update rows matching `key` (a Where: equality and optional guards such as status). Returns the updated rows. */
  update<T extends TableName>(table: T, key: Where, values: Partial<Row<T>>): Promise<Row<T>[]>;
  insert<T extends TableName>(table: T, rows: Partial<Row<T>>[]): Promise<Row<T>[]>;
  subscribe(tables: readonly TableName[], onChange: (change: Change) => void, onStatus?: (status: string) => void): () => void;
  invoke(fn: 'send-approved', body: SendRequest): Promise<SendResult>;
  search(query: SearchQuery): Promise<SearchResult>;
  /** The clock the dashboard uses ("today", due follow-ups, quiet hours). Demo: frozen at demo.json's generated_at. */
  now(): Date;
  /** Synchronous initial data (demo only), so the first paint already has content. */
  snapshot?(): Db;
  /**
   * A short-lived https link to a file in the private `files` bucket (a resume PDF), or null when there is none.
   * Live only: the demo has no files. The link is opened in a new tab; the dashboard never fetches the file itself.
   */
  fileLink?(storagePath: string): Promise<string | null>;
  auth?: AuthApi;
  demo?: DemoControls;
}

// ------------------------------------------------------------------ in-memory query semantics (demo + tests)

function likeToRegExp(pattern: string): RegExp {
  let re = '';
  for (let i = 0; i < pattern.length; i++) {
    const ch = pattern[i];
    if (ch === '\\' && i + 1 < pattern.length) {
      re += pattern[++i].replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    } else if (ch === '%') re += '[\\s\\S]*';
    else if (ch === '_') re += '[\\s\\S]';
    else re += ch.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }
  return new RegExp('^' + re + '$', 'i');
}

function cmp(a: unknown, b: unknown): number {
  if (a === b) return 0;
  if (a === null || a === undefined) return 1; // nulls last
  if (b === null || b === undefined) return -1;
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b));
}

function eq(a: unknown, b: Scalar): boolean {
  if (a === b) return true;
  if (a === null || a === undefined || b === null) return false;
  // ids may arrive as strings from some exports; compare numbers and numeric strings by value
  if ((typeof a === 'number' && typeof b === 'string') || (typeof a === 'string' && typeof b === 'number')) return String(a) === String(b);
  return false;
}

export function matchesCond(value: unknown, cond: Cond): boolean {
  if (!Array.isArray(cond)) return eq(value, cond);
  const [op, arg] = cond;
  switch (op) {
    case 'in': return (arg as Scalar[]).some((a) => eq(value, a));
    case 'is': return value === null || value === undefined;
    case 'not_null': return value !== null && value !== undefined;
    case 'neq': return !eq(value, arg as Scalar);
    case 'gte': return value !== null && value !== undefined && cmp(value, arg) >= 0;
    case 'gt': return value !== null && value !== undefined && cmp(value, arg) > 0;
    case 'lte': return value !== null && value !== undefined && cmp(value, arg) <= 0;
    case 'lt': return value !== null && value !== undefined && cmp(value, arg) < 0;
    case 'ilike': return typeof value === 'string' && likeToRegExp(String(arg)).test(value);
    default: return false;
  }
}

export function matchesWhere(row: Record<string, unknown>, where: Where | undefined): boolean {
  if (!where) return true;
  return Object.entries(where).every(([col, cond]) => matchesCond(row[col], cond));
}

export function applyQuery<R extends Record<string, unknown>>(rows: R[], q: Query | undefined): R[] {
  let out = rows.filter((r) => matchesWhere(r, q?.where));
  if (q?.order) {
    const col = q.order;
    const sign = q.desc ? -1 : 1;
    out = [...out].sort((a, b) => {
      const av = a[col], bv = b[col];
      if (av === null || av === undefined) return bv === null || bv === undefined ? 0 : 1;
      if (bv === null || bv === undefined) return -1;
      return sign * cmp(av, bv);
    });
  }
  if (q?.limit !== undefined) out = out.slice(0, Math.max(0, q.limit));
  if (q?.columns) {
    const cols = q.columns;
    out = out.map((r) => Object.fromEntries(cols.filter((c) => c in r).map((c) => [c, r[c]])) as R);
  }
  return out;
}

/** Equality-only part of a key, e.g. {id: 3, status: ['in', …]} → {id: 3}. */
export function keyColumns(where: Where): Record<string, Scalar> {
  const out: Record<string, Scalar> = {};
  for (const [k, v] of Object.entries(where)) if (!Array.isArray(v)) out[k] = v;
  return out;
}
