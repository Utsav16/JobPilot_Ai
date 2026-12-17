import { describe, expect, it } from 'vitest';
import type { Change } from '../src/lib/adapter';
import { DatasetError } from '../src/lib/dataset';
import { DemoAdapter, memoryStorage } from '../src/lib/demoAdapter';
import { GuardError } from '../src/lib/guards';
import type { Outreach } from '../src/lib/types';
import { SAMPLE, demo } from './helpers';

const outreach = async (a: ReturnType<typeof demo>, id: number) => (await a.list('outreach', { where: { id } }))[0] as Outreach;

describe('DemoAdapter: reading', () => {
  it('lists with where / order / limit / columns like store/base.py', async () => {
    const a = demo();
    const drafts = await a.list('outreach', { where: { status: 'draft' } });
    expect(drafts.map((o) => o.id).sort((x, y) => x - y)).toEqual([12, 17, 20, 22, 23, 25]);
    const top = await a.list('matches', { where: { decided: ['is', null], score: ['gte', 80] }, order: 'score', desc: true, limit: 2 });
    expect(top.map((m) => m.job_id)).toEqual([23, 7]);
    const some = await a.list('jobs', { where: { status: ['in', ['new']] }, columns: ['id', 'title'] });
    expect(some).toHaveLength(5);
    expect(Object.keys(some[0]).sort()).toEqual(['id', 'title']);
    const like = await a.list('companies', { where: { name: ['ilike', '%line%'] } });
    expect(like.map((c) => c.name)).toEqual(['Queryline']);
  });
  it('starts its clock at the dataset generated_at', () => {
    expect(demo().now().toISOString()).toBe(SAMPLE.generated_at);
  });
  it('returns copies, never its own rows', async () => {
    const a = demo();
    const [o] = await a.list('outreach', { where: { id: 12 } });
    o.status = 'sent';
    expect((await outreach(a, 12)).status).toBe('draft');
  });
});

describe('DemoAdapter: the dashboard write rules (CONTRACTS §7)', () => {
  it('approves and skips drafts, and edits text only while draft', async () => {
    const a = demo();
    expect(await a.update('outreach', { id: 12 }, { subject: 'New subject', body: 'New body' })).toHaveLength(1);
    expect(await a.update('outreach', { id: 12 }, { status: 'approved' })).toHaveLength(1);
    expect(await a.update('outreach', { id: 12 }, { body: 'too late' })).toEqual([]); // no longer a draft
    expect((await outreach(a, 12)).body).toBe('New body');
    expect(await a.update('outreach', { id: 12 }, { status: 'skipped' })).toHaveLength(1); // approved → skipped
    expect(await a.update('outreach', { id: 12 }, { status: 'approved' })).toEqual([]); // skipped stays skipped
  });
  it('never lets the client set sent or failed', async () => {
    const a = demo();
    await expect(a.update('outreach', { id: 12 }, { status: 'sent' })).rejects.toThrow(GuardError);
    await expect(a.update('outreach', { id: 12 }, { status: 'failed' })).rejects.toThrow(/only be set by the sender/);
    expect((await outreach(a, 12)).status).toBe('draft');
  });
  it('sent emails are read-only', async () => {
    const a = demo();
    expect(await a.update('outreach', { id: 1 }, { body: 'rewrite history' })).toEqual([]);
    expect((await outreach(a, 1)).body).not.toBe('rewrite history');
  });
  it('rejects columns and values outside the allowed actions', async () => {
    const a = demo();
    await expect(a.update('outreach', { id: 12 }, { to_email: 'x@y.example' } as never)).rejects.toThrow(GuardError);
    await expect(a.update('jobs', { id: 10 }, { status: 'shortlisted' })).rejects.toThrow(/jobs.status/);
    await expect(a.update('matches', { job_id: 10 }, { decided: 'maybe' as never })).rejects.toThrow(GuardError);
    await expect(a.update('artifacts', { id: 9 }, { status: 'shared' })).rejects.toThrow(GuardError);
    await expect(a.update('artifacts', { id: 9 }, { repo_url: 'javascript:alert(1)' })).rejects.toThrow(/http/);
    await expect(a.update('companies', { id: 1 }, { name: 'x' })).rejects.toThrow(GuardError);
    await expect(a.update('outreach', {}, { status: 'skipped' })).rejects.toThrow(/without a key/);
  });
  it('logs only note / interview / offer / rejected / closed events', async () => {
    const a = demo();
    const [e] = await a.insert('events', [{ company_id: 3, job_id: 9, type: 'note', payload: { text: 'hello' } }]);
    expect(e.id).toBeGreaterThan(200);
    expect(e.owner_id).toBe(SAMPLE.owner_id);
    expect(e.created_at).toBe(SAMPLE.generated_at);
    await expect(a.insert('events', [{ company_id: 3, type: 'sent', payload: {} }])).rejects.toThrow(GuardError);
    await expect(a.insert('outreach', [{ body: 'x' }])).rejects.toThrow(GuardError);
    await expect(a.insert('settings', [{ daily_send_cap: 3 }])).rejects.toThrow(/already exists/);
  });
  it('emits realtime-style changes to subscribers', async () => {
    const a = demo();
    const seen: Change[] = [];
    const off = a.subscribe(['outreach'], (c) => seen.push(c));
    await a.update('outreach', { id: 12 }, { status: 'approved' });
    await a.insert('events', [{ company_id: 3, type: 'note', payload: {} }]); // not subscribed
    off();
    await a.update('outreach', { id: 17 }, { status: 'approved' });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ table: 'outreach', type: 'UPDATE', row: { id: 12, status: 'approved' }, old: { status: 'draft' } });
  });
});

describe('DemoAdapter: fake sending', () => {
  it('sends approved, due email rows with fake ids and records what a sender records', async () => {
    const a = demo();
    await a.update('outreach', { id: 20 }, { status: 'approved' }); // follow-up with artifact 8 (built)
    const r = await a.invoke('send-approved', { outreach_ids: [20, 24] });
    expect(r).toMatchObject({ ok: true, sent: 2, fake: true, failed: [], quiet_hours: false, cap: 12, sent_today: 3 });
    expect(r.sent_ids.sort()).toEqual([20, 24]);
    const o = await outreach(a, 20);
    expect(o.status).toBe('sent');
    expect(o.gmail_message_id).toMatch(/^demo-msg-/);
    expect(o.gmail_thread_id).toBe('thr-tm-1'); // threaded onto the first email
    expect((await a.list('artifacts', { where: { id: 8 } }))[0].status).toBe('shared');
    const events = await a.list('events', { where: { type: 'sent' } });
    expect(events.filter((e) => [20, 24].includes((e.payload as { outreach_id: number }).outreach_id))).toHaveLength(2);
    expect((await a.list('messages', { where: { outreach_id: 20, direction: 'out' } }))).toHaveLength(1);
  });
  it('refuses anything that is not approved, and changes nothing', async () => {
    const a = demo();
    const before = await a.list('outreach');
    const r = await a.invoke('send-approved', { outreach_ids: [12, 2, 1, 26, 9999] }); // draft, skipped, sent, failed, missing
    expect(r.sent).toBe(0);
    expect(r.skipped.map((s) => s.id).sort((x, y) => x - y)).toEqual([1, 2, 12, 26, 9999]);
    expect(r.skipped.every((s) => s.reason === 'not an approved email outreach row')).toBe(true);
    expect(await a.list('outreach')).toEqual(before);
  });
  it('does not send approved manual channels (LinkedIn, referral asks)', async () => {
    const a = demo();
    await a.update('outreach', { id: 23 }, { status: 'approved' }); // linkedin_manual
    await a.update('outreach', { id: 25 }, { status: 'approved' }); // referral
    const r = await a.invoke('send-approved', { outreach_ids: [23, 25] });
    expect(r.sent).toBe(0);
    expect((await outreach(a, 23)).status).toBe('approved');
  });
  it('with no ids, sends every approved due email row', async () => {
    const a = demo();
    const r = await a.invoke('send-approved', {});
    expect(r.sent_ids).toEqual([24]);
  });
  it('respects the daily cap and leaves the rest approved', async () => {
    const a = demo();
    await a.update('settings', { owner_id: SAMPLE.owner_id }, { daily_send_cap: 2 }); // 1 already sent today
    await a.update('outreach', { id: 12 }, { status: 'approved' });
    const r = await a.invoke('send-approved', { outreach_ids: [12, 24] });
    expect(r.sent).toBe(1);
    expect(r.skipped).toHaveLength(1);
    expect(r.skipped[0].reason).toMatch(/daily cap reached \(2\/2 sent today\)/);
    expect((await outreach(a, r.skipped[0].id)).status).toBe('approved');
    const again = await a.invoke('send-approved', {});
    expect(again.sent).toBe(0);
  });
  it('sends nothing during quiet hours', async () => {
    const a = demo({ at: '2026-12-16T17:00:00.000Z' }); // 22:30 IST
    const r = await a.invoke('send-approved', { outreach_ids: [24] });
    expect(r).toMatchObject({ sent: 0, quiet_hours: true });
    expect(r.skipped[0].reason).toMatch(/quiet hours/);
    expect((await outreach(a, 24)).status).toBe('approved');
  });
  it('waits for scheduled_for', async () => {
    const a = demo({ mutate: (ds) => { ds.tables.outreach!.find((o) => o.id === 24)!.scheduled_for = '2026-12-17T04:00:00.000Z'; } });
    const r = await a.invoke('send-approved', { outreach_ids: [24] });
    expect(r.sent).toBe(0);
    expect(r.skipped[0].reason).toMatch(/scheduled for/);
  });
  it('fails a follow-up with nothing to thread onto, like the real sender', async () => {
    // A new address with no earlier thread (the contact's address changed too, so the recipient rule allows it).
    const a = demo({ mutate: (ds) => {
      const o = ds.tables.outreach!.find((x) => x.id === 17)!; o.gmail_thread_id = null; o.to_email = 'new@routekit.example';
      ds.tables.contacts!.find((c) => c.id === o.contact_id)!.email = 'new@routekit.example';
    } });
    await a.update('outreach', { id: 17 }, { status: 'approved' });
    const r = await a.invoke('send-approved', { outreach_ids: [17] });
    expect(r.sent).toBe(0);
    expect(r.failed.map((f) => f.id)).toEqual([17]);
    expect((await outreach(a, 17)).status).toBe('failed');
  });
});

describe('DemoAdapter: persistence', () => {
  it('keeps edits in storage, replays them, and resets', async () => {
    const storage = memoryStorage();
    const a = demo({ storage });
    await a.update('outreach', { id: 12 }, { status: 'approved' });
    await a.invoke('send-approved', { outreach_ids: [12] });
    await a.insert('events', [{ company_id: 3, type: 'note', payload: { text: 'kept' } }]);
    const b = demo({ storage });
    expect((await outreach(b, 12)).status).toBe('sent');
    expect((await b.list('events', { where: { type: 'note' } })).some((e) => (e.payload as { text?: string }).text === 'kept')).toBe(true);
    expect(b.now().getTime()).toBeGreaterThanOrEqual(a.now().getTime() - 5000); // the clock continues
    b.demo.reset();
    expect((await outreach(b, 12)).status).toBe('draft');
    expect(storage.getItem('jobpilot.demo.v1')).toBeNull();
    expect((await outreach(demo({ storage }), 12)).status).toBe('draft');
  });
  it('replaying edits keeps their original timestamps', async () => {
    const storage = memoryStorage();
    let t = 0;
    const a = new DemoAdapter(JSON.parse(JSON.stringify(SAMPLE)), { storage, clock: () => (t += 1000) });
    const [note] = await a.insert('events', [{ company_id: 3, type: 'note', payload: { text: 'when?' } }]);
    await a.update('outreach', { id: 12 }, { status: 'approved' });
    const approvedAt = (await outreach(a, 12)).updated_at;
    let u = 0;
    const b = new DemoAdapter(JSON.parse(JSON.stringify(SAMPLE)), { storage, clock: () => (u += 60000) }); // a much faster clock
    const replayed = (await b.list('events', { where: { id: note.id } }))[0];
    expect(replayed.created_at).toBe(note.created_at);
    expect((await outreach(b, 12)).updated_at).toBe(approvedAt);
  });
  it('loads a picked demo.json and rejects a bad one', async () => {
    const storage = memoryStorage();
    const a = demo({ storage });
    const small = { generated_at: '2026-12-01T05:30:00Z', owner_id: 'u1', tables: { companies: [{ id: 1, name: 'Solo', owner_id: 'u1' }], messages: [{ id: 1, handled: 0, direction: 'in' }] } };
    expect(a.demo.load(small, 'mine.json').persisted).toBe(true);
    expect((await a.list('companies')).map((c) => c.name)).toEqual(['Solo']);
    expect((await a.list('messages'))[0].handled).toBe(false); // SQLite 0/1 → boolean
    expect(a.demo.source()).toMatchObject({ label: 'mine.json', fromFile: true });
    expect((await demo({ storage }).list('companies')).map((c) => c.name)).toEqual(['Solo']); // survives a reload
    expect(() => a.demo.load({ nope: true }, 'bad.json')).toThrow(DatasetError);
  });
});

describe('DemoAdapter: search', () => {
  it('finds chunks by keyword, filtered by kind', async () => {
    const a = demo();
    const r = await a.search({ text: 'schema drift', k: 5 });
    expect(r.method).toBe('keyword');
    expect(r.label).toMatch(/Keyword search/);
    expect(r.terms).toEqual(['schema', 'drift']);
    expect(r.hits.length).toBeGreaterThan(0);
    expect(r.hits[0].content.toLowerCase()).toContain('drift');
    const notes = await a.search({ text: 'schema drift', kinds: ['study'] });
    expect(notes.hits.every((h) => h.kind === 'study')).toBe(true);
    expect((await a.search({ text: '  %% __ ' })).hits).toEqual([]);
  });
});
