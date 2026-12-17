// SupabaseAdapter: supabase-js v2 with the anon key only. Every query runs as the signed-in owner, so row-level
// security limits it to the owner's rows; the outreach_guard trigger blocks `sent`/`failed` from this client.
// Sending goes through the `send-approved` Edge Function. Search is keyword-only (see search.ts).
import { createClient, type SupabaseClient } from '@supabase/supabase-js';
import type { AuthApi, Change, Cond, DataAdapter, Query, SearchHit, SearchQuery, SearchResult, SendOutcome, SendRequest, SendResult, Where } from './adapter';
import { guardInsert, guardUpdate } from './guards';
import { keywordScore, likePattern, rankHits, searchTerms } from './search';
import { describeSend } from './sender';
import { isRecord, num, safeUrl, toText } from './safe';
import { KEY_COLUMNS, type Row, type TableName } from './types';

const PAGE = 1000; // PostgREST's default max-rows on Supabase

// Minimal structural type for the parts of the query builder we use (keeps the fake client in tests small).
interface Filterable {
  eq(col: string, v: unknown): this;
  neq(col: string, v: unknown): this;
  gt(col: string, v: unknown): this;
  gte(col: string, v: unknown): this;
  lt(col: string, v: unknown): this;
  lte(col: string, v: unknown): this;
  in(col: string, v: unknown[]): this;
  is(col: string, v: null): this;
  not(col: string, op: string, v: unknown): this;
  ilike(col: string, pattern: string): this;
}

export function applyWhere<Q extends Filterable>(q: Q, where: Where | undefined): Q {
  if (!where) return q;
  for (const [col, cond] of Object.entries(where) as [string, Cond][]) {
    if (!Array.isArray(cond)) {
      q = cond === null ? q.is(col, null) : q.eq(col, cond);
      continue;
    }
    const [op, arg] = cond;
    switch (op) {
      case 'in': q = q.in(col, arg as unknown[]); break;
      case 'gte': q = q.gte(col, arg); break;
      case 'gt': q = q.gt(col, arg); break;
      case 'lte': q = q.lte(col, arg); break;
      case 'lt': q = q.lt(col, arg); break;
      case 'neq': q = q.neq(col, arg); break;
      case 'is': q = q.is(col, null); break;
      case 'not_null': q = q.not(col, 'is', null); break;
      case 'ilike': q = q.ilike(col, String(arg)); break;
    }
  }
  return q;
}

/**
 * Reads the send-approved answer: {"sent": [{"id", "gmail_message_id", "gmail_thread_id"}], "skipped": [{"id",
 * "reason"}], "failed": [{"id", "error"}], "cap", "sent_today", "quiet_hours"} plus "error" when it stopped early.
 */
export function normaliseSendResult(data: unknown, stoppedEarly = false): SendResult {
  const d = isRecord(data) ? data : {};
  const outcomes = (v: unknown, field: 'reason' | 'error'): SendOutcome[] =>
    Array.isArray(v)
      ? v.map((x) => (isRecord(x) ? { id: num(x.id) ?? -1, reason: toText(x[field] ?? x.reason ?? x.error) || 'not sent' } : { id: num(x) ?? -1, reason: 'not sent' }))
      : [];
  const sentIds = Array.isArray(d.sent) ? d.sent.map((x) => num(isRecord(x) ? x.id : x)).filter((x): x is number => x !== null) : [];
  const sent = Array.isArray(d.sent) ? d.sent.length : num(d.sent) ?? 0;
  const result = {
    sent, sent_ids: sentIds, skipped: outcomes(d.skipped, 'reason'), failed: outcomes(d.failed, 'error'),
    cap: num(d.cap), sent_today: num(d.sent_today), quiet_hours: typeof d.quiet_hours === 'boolean' ? d.quiet_hours : null,
  };
  const error = toText(d.error);
  const message = (error ? `The sender stopped early: ${error}. ` : '') + describeSend(result);
  return { ok: !stoppedEarly && !error, ...result, message, fake: false, raw: data };
}

export class SupabaseAdapter implements DataAdapter {
  readonly kind = 'live' as const;
  readonly auth: AuthApi;

  constructor(private readonly client: SupabaseClient) {
    this.auth = {
      currentUser: async () => {
        const { data } = await client.auth.getSession();
        const u = data.session?.user;
        return u ? { id: u.id, email: u.email ?? null } : null;
      },
      signIn: async (email, password) => {
        const { error } = await client.auth.signInWithPassword({ email, password });
        if (error) throw new Error(error.message);
      },
      signOut: async () => {
        const { error } = await client.auth.signOut();
        if (error) throw new Error(error.message);
      },
      onChange: (cb) => {
        const { data } = client.auth.onAuthStateChange((_event, session) => {
          const u = session?.user;
          cb(u ? { id: u.id, email: u.email ?? null } : null);
        });
        return () => data.subscription.unsubscribe();
      },
    };
  }

  now(): Date {
    return new Date();
  }

  async list<T extends TableName>(table: T, query?: Query): Promise<Row<T>[]> {
    const cols = query?.columns?.length ? query.columns.join(',') : '*';
    const out: Row<T>[] = [];
    const limit = query?.limit;
    for (let from = 0; ; from += PAGE) {
      const to = (limit !== undefined ? Math.min(from + PAGE, limit) : from + PAGE) - 1;
      if (to < from) break;
      let q = this.client.from(table).select(cols);
      q = applyWhere(q, query?.where);
      // Always order, so paging is stable.
      q = query?.order ? q.order(query.order, { ascending: !query.desc, nullsFirst: false }) : q.order(KEY_COLUMNS[table][0], { ascending: true });
      const { data, error } = await q.range(from, to);
      if (error) throw new Error(`Could not load ${table}: ${error.message}`);
      const rows = (data ?? []) as unknown as Row<T>[];
      out.push(...rows);
      if (rows.length < to - from + 1) break;
    }
    return out;
  }

  async update<T extends TableName>(table: T, key: Where, values: Partial<Row<T>>): Promise<Row<T>[]> {
    const k = guardUpdate(table, key, values as Record<string, unknown>);
    let q = this.client.from(table).update(values as never);
    q = applyWhere(q, k);
    const { data, error } = await q.select();
    if (error) throw new Error(error.message);
    return (data ?? []) as unknown as Row<T>[];
  }

  async insert<T extends TableName>(table: T, rows: Partial<Row<T>>[]): Promise<Row<T>[]> {
    let existing = 0;
    if (table === 'settings') {
      const { data, error } = await this.client.from('settings').select('owner_id').limit(1);
      if (error) throw new Error(error.message);
      existing = (data ?? []).length;
    }
    guardInsert(table, rows as Record<string, unknown>[], existing);
    const { data, error } = await this.client.from(table).insert(rows as never).select();
    if (error) throw new Error(error.message);
    return (data ?? []) as unknown as Row<T>[];
  }

  subscribe(tables: readonly TableName[], onChange: (c: Change) => void, onStatus?: (s: string) => void): () => void {
    const channel = this.client.channel('jobpilot-dashboard');
    for (const table of tables) {
      channel.on('postgres_changes', { event: '*', schema: 'public', table }, (p) => {
        const row = isRecord(p.new) && Object.keys(p.new).length ? (p.new as Record<string, unknown>) : null;
        const old = isRecord(p.old) && Object.keys(p.old).length ? (p.old as Record<string, unknown>) : null;
        onChange({ table, type: p.eventType as Change['type'], row, old });
      });
    }
    channel.subscribe((status) => onStatus?.(String(status)));
    return () => { void this.client.removeChannel(channel); };
  }

  async invoke(fn: 'send-approved', body: SendRequest): Promise<SendResult> {
    if (fn !== 'send-approved') throw new Error(`Unknown function ${String(fn)}`);
    const { data, error } = await this.client.functions.invoke('send-approved', { body });
    if (!error) return normaliseSendResult(data);
    // Non-2xx: the body says why ({"error"}); a 502 also carries the results from before Gmail failed.
    let detail = error.message;
    try {
      const ctx = (error as { context?: unknown }).context;
      if (ctx && typeof (ctx as Response).json === 'function') {
        const j: unknown = await (ctx as Response).clone().json();
        if (isRecord(j) && (Array.isArray(j.sent) || Array.isArray(j.skipped) || Array.isArray(j.failed))) return normaliseSendResult(j, true);
        detail = toText(isRecord(j) ? j.error ?? j.message ?? j : j) || detail;
      }
    } catch {
      /* keep the generic message */
    }
    throw new Error(`send-approved: ${detail}`);
  }

  /** A 5-minute signed link to a file in the private `files` bucket (storage policy: the owner's own folder only). */
  async fileLink(storagePath: string): Promise<string | null> {
    const path = (storagePath ?? '').trim().replace(/^\/+/, '');
    if (!path || /^[a-z][a-z0-9+.-]*:/i.test(path) || path.split('/').includes('..')) return null;
    const { data, error } = await this.client.storage.from('files').createSignedUrl(path, 300);
    if (error) throw new Error(`Could not open the file: ${error.message}`);
    return safeUrl(data?.signedUrl);
  }

  async search(q: SearchQuery): Promise<SearchResult> {
    const k = q.k ?? 10;
    const terms = searchTerms(q.text ?? '');
    if (q.embedding && q.embedding.length === 768) {
      const { data, error } = await this.client.rpc('match_chunks', {
        query_embedding: q.embedding, query_text: q.text, match_count: k,
        filter_kinds: q.kinds?.length ? q.kinds : null, filter_company: q.company_id ?? null,
      });
      if (error) throw new Error(error.message);
      return { method: 'hybrid', label: 'Hybrid search (vector + full text)', terms, hits: (data ?? []) as SearchHit[] };
    }
    const label = 'Keyword search: matches words, not meaning (semantic search needs an embedding the browser cannot make)';
    if (!terms.length) return { method: 'keyword', label, terms, hits: [] };
    let query = this.client
      .from('chunks')
      .select('id, document_id, content, documents!inner(id, kind, title, company_id)')
      .or(terms.map((t) => `content.ilike."${likePattern(t)}"`).join(','));
    if (q.kinds?.length) query = query.in('documents.kind', q.kinds);
    if (q.company_id != null) query = query.eq('documents.company_id', q.company_id);
    const { data, error } = await query.limit(200);
    if (error) throw new Error(error.message);
    const hits: SearchHit[] = [];
    for (const r of (data ?? []) as unknown as Record<string, unknown>[]) {
      const doc = (Array.isArray(r.documents) ? r.documents[0] : r.documents) as Record<string, unknown> | undefined;
      if (!doc) continue;
      const content = typeof r.content === 'string' ? r.content : '';
      const title = typeof doc.title === 'string' ? doc.title : '';
      hits.push({ chunk_id: num(r.id) ?? 0, document_id: num(r.document_id) ?? 0, kind: String(doc.kind ?? ''), title, content, score: keywordScore(content, title, terms) });
    }
    return { method: 'keyword', label, terms, hits: rankHits(hits, k) };
  }
}

/** The live build's adapter. Only the URL and the anon (publishable) key are bundled; RLS protects the data. */
export function createLiveAdapter(): DataAdapter {
  const url = import.meta.env.VITE_SUPABASE_URL as string | undefined;
  const key = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined;
  if (!url || !key) throw new Error('This live build has no VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY.');
  const client = createClient(url, key, {
    auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: false, storageKey: 'jobpilot.auth' },
  });
  return new SupabaseAdapter(client);
}
