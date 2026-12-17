// SupabaseAdapter against a recording fake client: checks the exact query-builder calls, that guard refusals never
// reach the network, the keyword search filter, the Edge Function call and result parsing, and Realtime wiring.
import type { SupabaseClient } from '@supabase/supabase-js';
import { describe, expect, it } from 'vitest';
import type { Change } from '../src/lib/adapter';
import { GuardError } from '../src/lib/guards';
import { SupabaseAdapter, normaliseSendResult } from '../src/lib/supabaseAdapter';
import { REALTIME_TABLES } from '../src/lib/types';

type Op = [string, ...unknown[]];
interface Call { table: string; ops: Op[] }
type Responder = (call: Call) => { data: unknown; error: { message: string } | null };

function fake(responder: Responder = () => ({ data: [], error: null })) {
  const calls: Call[] = [];
  const invokes: { name: string; opts: unknown }[] = [];
  const channels: { name: string; on: unknown[][]; subscribed: boolean; removed: boolean; handlers: ((p: unknown) => void)[] }[] = [];
  let invokeResult: { data: unknown; error: unknown } = { data: { sent: [], skipped: [], failed: [], cap: 12, sent_today: 0, quiet_hours: false }, error: null };
  const builder = (table: string) => {
    const call: Call = { table, ops: [] };
    const proxy: unknown = new Proxy({}, {
      get(_t, prop) {
        if (prop === 'then') {
          calls.push(call);
          const r = responder(call);
          return (resolve: (v: unknown) => void) => resolve(r);
        }
        return (...args: unknown[]) => { call.ops.push([String(prop), ...args]); return proxy; };
      },
    });
    return proxy;
  };
  const client = {
    from: builder,
    rpc: (name: string, params: unknown) => builder(`rpc:${name}:${JSON.stringify(params)}`),
    functions: { invoke: async (name: string, opts: unknown) => { invokes.push({ name, opts }); return invokeResult; } },
    channel: (name: string) => {
      const ch = { name, on: [] as unknown[][], subscribed: false, removed: false, handlers: [] as ((p: unknown) => void)[] };
      channels.push(ch);
      const api = {
        on: (type: string, filter: unknown, cb: (p: unknown) => void) => { ch.on.push([type, filter]); ch.handlers.push(cb); return api; },
        subscribe: (cb: (s: string) => void) => { ch.subscribed = true; cb('SUBSCRIBED'); return api; },
        _ch: ch,
      };
      return api;
    },
    removeChannel: async (api: { _ch: { removed: boolean } }) => { api._ch.removed = true; return 'ok'; },
    auth: {
      getSession: async () => ({ data: { session: { user: { id: 'u1', email: 'asha@example.com' } } } }),
      signInWithPassword: async ({ password }: { password: string }) => ({ error: password === 'right' ? null : { message: 'Invalid login credentials' } }),
      signOut: async () => ({ error: null }),
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
    },
  };
  return {
    adapter: new SupabaseAdapter(client as unknown as SupabaseClient),
    calls, invokes, channels,
    setInvoke: (r: { data: unknown; error: unknown }) => { invokeResult = r; },
  };
}

const opsOf = (c: Call) => c.ops.map((o) => o[0]);

describe('SupabaseAdapter: reads', () => {
  it('maps where/order to PostgREST filters and pages past 1000 rows', async () => {
    const f = fake((call) => {
      const range = call.ops.find((o) => o[0] === 'range')!;
      const from = range[1] as number;
      return { data: Array.from({ length: from === 0 ? 1000 : 5 }, (_, i) => ({ id: from + i })), error: null };
    });
    const rows = await f.adapter.list('jobs', { where: { status: ['in', ['new', 'shortlisted']], company_id: 3, posted_at: ['not_null', true], yoe_min: ['lte', 4], family: null }, order: 'first_seen_at', desc: true });
    expect(rows).toHaveLength(1005);
    expect(f.calls).toHaveLength(2);
    const ops = f.calls[0].ops;
    expect(ops).toContainEqual(['select', '*']);
    expect(ops).toContainEqual(['in', 'status', ['new', 'shortlisted']]);
    expect(ops).toContainEqual(['eq', 'company_id', 3]);
    expect(ops).toContainEqual(['not', 'posted_at', 'is', null]);
    expect(ops).toContainEqual(['lte', 'yoe_min', 4]);
    expect(ops).toContainEqual(['is', 'family', null]);
    expect(ops).toContainEqual(['order', 'first_seen_at', { ascending: false, nullsFirst: false }]);
    expect(ops).toContainEqual(['range', 0, 999]);
    expect(f.calls[1].ops).toContainEqual(['range', 1000, 1999]);
  });
  it('selects only the requested columns and honours limit', async () => {
    const f = fake();
    await f.adapter.list('documents', { columns: ['id', 'title'], limit: 10 });
    expect(f.calls[0].ops).toContainEqual(['select', 'id,title']);
    expect(f.calls[0].ops).toContainEqual(['range', 0, 9]);
    expect(f.calls[0].ops).toContainEqual(['order', 'id', { ascending: true }]);
  });
  it('turns errors into readable exceptions', async () => {
    const f = fake(() => ({ data: null, error: { message: 'permission denied for table jobs' } }));
    await expect(f.adapter.list('jobs')).rejects.toThrow('Could not load jobs: permission denied for table jobs');
  });
});

describe('SupabaseAdapter: writes go through the same guards', () => {
  it('approving adds status=draft to the filter, so a sent row can never be re-approved', async () => {
    const f = fake(() => ({ data: [{ id: 3, status: 'approved' }], error: null }));
    await f.adapter.update('outreach', { id: 3 }, { status: 'approved' });
    expect(f.calls[0].table).toBe('outreach');
    expect(f.calls[0].ops).toEqual([['update', { status: 'approved' }], ['eq', 'id', 3], ['eq', 'status', 'draft'], ['select']]);
  });
  it('skipping matches draft or approved rows only', async () => {
    const f = fake();
    await f.adapter.update('outreach', { id: 3 }, { status: 'skipped' });
    expect(f.calls[0].ops).toContainEqual(['in', 'status', ['draft', 'approved']]);
  });
  it('refuses sent/failed and other columns before any request', async () => {
    const f = fake();
    await expect(f.adapter.update('outreach', { id: 3 }, { status: 'sent' })).rejects.toThrow(GuardError);
    await expect(f.adapter.update('outreach', { id: 3 }, { status: 'failed' })).rejects.toThrow(GuardError);
    await expect(f.adapter.update('outreach', { id: 3 }, { gmail_message_id: 'x' } as never)).rejects.toThrow(GuardError);
    await expect(f.adapter.update('messages', { id: 3 }, { handled: true })).rejects.toThrow(GuardError);
    await expect(f.adapter.insert('events', [{ type: 'sent', company_id: 1, payload: {} }])).rejects.toThrow(GuardError);
    await expect(f.adapter.insert('outreach', [{ body: 'x' }])).rejects.toThrow(GuardError);
    expect(f.calls).toHaveLength(0);
  });
  it('pursue: matches.decided and jobs.status updates are plain filtered updates', async () => {
    const f = fake(() => ({ data: [{}], error: null }));
    await f.adapter.update('matches', { job_id: 10 }, { decided: 'pursue', decided_at: '2026-12-16T05:30:00Z' });
    await f.adapter.update('jobs', { id: 10 }, { status: 'pursuing' });
    expect(f.calls.map((c) => [c.table, opsOf(c)])).toEqual([['matches', ['update', 'eq', 'select']], ['jobs', ['update', 'eq', 'select']]]);
  });
  it('logs dashboard events with insert + select; settings insert only when no row exists', async () => {
    const f = fake((call) => ({ data: call.table === 'settings' && opsOf(call).includes('limit') ? [{ owner_id: 'u1' }] : [{ id: 1 }], error: null }));
    await f.adapter.insert('events', [{ company_id: 1, type: 'note', payload: { text: 'hi' } }]);
    expect(f.calls[0].ops).toEqual([['insert', [{ company_id: 1, type: 'note', payload: { text: 'hi' } }]], ['select']]);
    await expect(f.adapter.insert('settings', [{ daily_send_cap: 5 }])).rejects.toThrow(/already exists/);
  });
});

describe('SupabaseAdapter: search', () => {
  it('runs a keyword ILIKE search over chunks joined to documents, then ranks', async () => {
    const f = fake(() => ({
      data: [
        { id: 1, document_id: 7, content: 'schema drift breaks golden questions; drift again', documents: { id: 7, kind: 'study', title: 'Drift notes', company_id: null } },
        { id: 2, document_id: 8, content: 'nothing relevant', documents: { id: 8, kind: 'note', title: 'Other', company_id: null } },
        { id: 3, document_id: 9, content: 'schema only', documents: [{ id: 9, kind: 'study', title: 'S', company_id: null }] },
      ],
      error: null,
    }));
    const r = await f.adapter.search({ text: 'Schema drift!', kinds: ['study'], company_id: 3, k: 5 });
    const ops = f.calls[0].ops;
    expect(f.calls[0].table).toBe('chunks');
    expect(ops).toContainEqual(['select', 'id, document_id, content, documents!inner(id, kind, title, company_id)']);
    expect(ops).toContainEqual(['or', 'content.ilike."%schema%",content.ilike."%drift%"']);
    expect(ops).toContainEqual(['in', 'documents.kind', ['study']]);
    expect(ops).toContainEqual(['eq', 'documents.company_id', 3]);
    expect(ops).toContainEqual(['limit', 200]);
    expect(r.method).toBe('keyword');
    expect(r.label).toMatch(/^Keyword search/);
    expect(r.hits.map((h) => h.chunk_id)).toEqual([1, 3]);
  });
  it('never sends LIKE wildcards from the query and skips the request for empty terms', async () => {
    const f = fake();
    await f.adapter.search({ text: '%_ ,()' });
    expect(f.calls).toHaveLength(0);
  });
  it('uses match_chunks only when given a real 768-float embedding', async () => {
    const f = fake(() => ({ data: [{ chunk_id: 1, document_id: 1, kind: 'note', title: 't', content: 'c', score: 0.03 }], error: null }));
    const r = await f.adapter.search({ text: 'x', embedding: new Array(768).fill(0.01), k: 3 });
    expect(r.method).toBe('hybrid');
    expect(f.calls[0].table).toMatch(/^rpc:match_chunks:/);
    expect(JSON.parse(f.calls[0].table.slice('rpc:match_chunks:'.length))).toMatchObject({ query_text: 'x', match_count: 3, filter_kinds: null, filter_company: null });
  });
});

describe('SupabaseAdapter: sending and realtime', () => {
  it('invokes send-approved with the ids and reads its answer', async () => {
    const f = fake();
    f.setInvoke({
      data: { sent: [{ id: 12, gmail_message_id: 'm', gmail_thread_id: 't' }], skipped: [{ id: 13, reason: 'daily cap reached (12/12 sent today)' }], failed: [{ id: 14, error: 'to_email is empty' }], cap: 12, sent_today: 12, quiet_hours: false },
      error: null,
    });
    const r = await f.adapter.invoke('send-approved', { outreach_ids: [12, 13, 14] });
    expect(f.invokes).toEqual([{ name: 'send-approved', opts: { body: { outreach_ids: [12, 13, 14] } } }]);
    expect(r).toMatchObject({ ok: true, sent: 1, sent_ids: [12], cap: 12, sent_today: 12, quiet_hours: false, fake: false });
    expect(r.skipped).toEqual([{ id: 13, reason: 'daily cap reached (12/12 sent today)' }]);
    expect(r.failed).toEqual([{ id: 14, reason: 'to_email is empty' }]);
    expect(r.message).toMatch(/Sent 1\./);
  });
  it('keeps partial results when the sender stops early (502), and throws for other errors', async () => {
    const f = fake();
    const body = { sent: [{ id: 1 }], skipped: [], failed: [], cap: 12, sent_today: 3, quiet_hours: false, error: 'invalid_grant' };
    f.setInvoke({ data: null, error: { message: 'Edge Function returned a non-2xx status code', context: new Response(JSON.stringify(body), { status: 502 }) } });
    const r = await f.adapter.invoke('send-approved', {});
    expect(r.ok).toBe(false);
    expect(r.sent).toBe(1);
    expect(r.message).toMatch(/stopped early: invalid_grant/);
    f.setInvoke({ data: null, error: { message: 'non-2xx', context: new Response(JSON.stringify({ error: 'origin not allowed' }), { status: 403 }) } });
    await expect(f.adapter.invoke('send-approved', {})).rejects.toThrow('send-approved: origin not allowed');
  });
  it('subscribes to postgres_changes on every realtime table (v1 + v2 migrations) and unsubscribes', () => {
    const f = fake();
    const seen: Change[] = [];
    const statuses: string[] = [];
    const off = f.adapter.subscribe(REALTIME_TABLES, (c) => seen.push(c), (s) => statuses.push(s));
    const ch = f.channels[0];
    expect(ch.on.map((o) => (o[1] as { table: string }).table)).toEqual(['outreach', 'messages', 'matches', 'events', 'jobs', 'artifacts',
      'opportunities', 'applications', 'tasks', 'agent_runs', 'notifications', 'brain_lessons', 'verifications']);
    expect(ch.on.every((o) => o[0] === 'postgres_changes' && (o[1] as { schema: string; event: string }).schema === 'public' && (o[1] as { event: string }).event === '*')).toBe(true);
    expect(statuses).toEqual(['SUBSCRIBED']);
    ch.handlers[0]({ eventType: 'UPDATE', new: { id: 1, status: 'sent' }, old: { id: 1 } });
    ch.handlers[1]({ eventType: 'DELETE', new: {}, old: { id: 9 } });
    expect(seen).toEqual([
      { table: 'outreach', type: 'UPDATE', row: { id: 1, status: 'sent' }, old: { id: 1 } },
      { table: 'messages', type: 'DELETE', row: null, old: { id: 9 } },
    ]);
    off();
    expect(ch.removed).toBe(true);
  });
  it('signs in with email + password and reports failures', async () => {
    const f = fake();
    await expect(f.adapter.auth.signIn('asha@example.com', 'wrong')).rejects.toThrow('Invalid login credentials');
    await expect(f.adapter.auth.signIn('asha@example.com', 'right')).resolves.toBeUndefined();
    expect(await f.adapter.auth.currentUser()).toEqual({ id: 'u1', email: 'asha@example.com' });
  });
});

describe('normaliseSendResult', () => {
  it('tolerates odd shapes without producing NaN or undefined text', () => {
    const r = normaliseSendResult({ sent: 'x', skipped: [{}], failed: 'nope' });
    expect(r.sent).toBe(0);
    expect(r.skipped).toEqual([{ id: -1, reason: 'not sent' }]);
    expect(r.message).not.toMatch(/undefined|NaN|\[object/);
    expect(normaliseSendResult(null).message).toBe('Nothing sent.');
  });
});

describe('SupabaseAdapter: v2 owner writes and files', () => {
  it('approving a package sends the guarded key: only an opportunity still awaiting approval, not yet approved', async () => {
    const f = fake(() => ({ data: [{ id: 9 }], error: null }));
    await f.adapter.update('opportunities', { id: 9 }, { approved_at: '2026-12-16T05:30:00Z' });
    expect(f.calls[0].ops).toEqual([['update', { approved_at: '2026-12-16T05:30:00Z' }], ['eq', 'id', 9], ['eq', 'stage', 'awaiting_approval'], ['is', 'approved_at', null], ['select']]);
  });
  it('answers only the dashboard\'s own open notifications', async () => {
    const f = fake(() => ({ data: [{ id: 1 }], error: null }));
    await f.adapter.update('notifications', { id: 1 }, { status: 'answered', response: 'approve', responded_at: '2026-12-16T05:30:00Z' });
    expect(f.calls[0].ops).toContainEqual(['in', 'status', ['pending', 'sent']]);
    expect(f.calls[0].ops).toContainEqual(['eq', 'channel', 'dashboard']);
  });
  it('refuses agent statuses and agent stages before any request', async () => {
    const f = fake();
    await expect(f.adapter.update('applications', { id: 1 }, { status: 'submitted' })).rejects.toThrow(GuardError);
    await expect(f.adapter.update('opportunities', { id: 1 }, { stage: 'applied' })).rejects.toThrow(GuardError);
    await expect(f.adapter.insert('tasks', [{ type: 'apply', payload: {} }])).rejects.toThrow(/payload.by/);
    await expect(f.adapter.update('tasks', { id: 1 }, { status: 'done' })).rejects.toThrow(GuardError);
    expect(f.calls).toHaveLength(0);
  });
  it('queues owner tasks as plain inserts', async () => {
    const f = fake(() => ({ data: [{ id: 77, status: 'queued' }], error: null }));
    const rows = await f.adapter.insert('tasks', [{ type: 'qualify', opportunity_id: 12, payload: { by: 'owner', override: 'verification' }, priority: 80 }]);
    expect(rows[0]).toMatchObject({ id: 77 });
    expect(f.calls[0]).toMatchObject({ table: 'tasks' });
    expect(f.calls[0].ops[0]).toEqual(['insert', [{ type: 'qualify', opportunity_id: 12, payload: { by: 'owner', override: 'verification' }, priority: 80 }]]);
  });
  it('opens resumes through a short-lived signed link from the private files bucket', async () => {
    const asked: unknown[][] = [];
    const client = {
      storage: { from: (bucket: string) => ({ createSignedUrl: async (path: string, secs: number) => { asked.push([bucket, path, secs]); return { data: { signedUrl: 'https://abc.supabase.co/storage/v1/object/sign/files/u1/r.pdf?token=t' }, error: null }; } }) },
      auth: { onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }) },
    };
    const a = new SupabaseAdapter(client as unknown as SupabaseClient);
    expect(await a.fileLink('u1/resumes/r.pdf')).toMatch(/^https:\/\/abc\.supabase\.co\/storage\//);
    expect(asked).toEqual([['files', 'u1/resumes/r.pdf', 300]]);
    expect(await a.fileLink('javascript:alert(1)')).toBeNull();
    expect(await a.fileLink('../etc/passwd')).toBeNull();
    expect(await a.fileLink('')).toBeNull();
    expect(asked).toHaveLength(1);
  });
});
