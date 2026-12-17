import { describe, expect, it } from 'vitest';
import { approvalQueue, buildIndex, companyStage, digest, followupsDue, pipelineBoard, repliesNeedingAction, strongMatches } from '../src/lib/derive';
import { emptyDb, type Db, type EventRow, type Job, type Message } from '../src/lib/types';
import { SAMPLE_NOW, TZ, sampleDb } from './helpers';

describe('pipeline stage per company (sample)', () => {
  const db = sampleDb();
  const ix = buildIndex(db);
  const stageOf = (name: string) => companyStage(db.companies.find((c) => c.name === name)!.id, ix, TZ);

  it('places every company by its furthest signal', () => {
    expect(stageOf('Kirana OS').stage).toBe('found');
    expect(stageOf('Evalcraft').stage).toBe('shortlisted');
    expect(stageOf('Paysa Labs').stage).toBe('pursuing');
    expect(stageOf('Brightdock').stage).toBe('pursuing'); // a failed send is not contact
    expect(stageOf('Tarmac AI').stage).toBe('contacted');
    expect(stageOf('Routekit').stage).toBe('contacted'); // an out-of-office reply is not a reply
    expect(stageOf('Queryline').stage).toBe('replied');
    expect(stageOf('Cartwheel Commerce').stage).toBe('replied');
    expect(stageOf('Freightly').stage).toBe('interview');
    expect(stageOf('LedgerLoop').stage).toBe('offer');
    expect(stageOf('Stackpilot').stage).toBe('closed');
    expect(stageOf('Northwind Health AI').stage).toBeNull(); // only filtered-out postings
  });

  it('builds the board with 7 columns and hides filtered-out companies', () => {
    const b = pipelineBoard(db, ix, TZ);
    expect(b.columns.map((c) => [c.id, c.cards.length])).toEqual([
      ['found', 1], ['shortlisted', 1], ['pursuing', 2], ['contacted', 2], ['replied', 2], ['interview', 1], ['end', 2],
    ]);
    expect(b.hidden).toBe(1);
    expect(b.columns[6].cards[0].stage).toBe('offer'); // offers before closed
  });
});

describe('pipeline stage rules (hand-made rows)', () => {
  const base = (): Db => {
    const db = emptyDb();
    db.companies.push({ id: 1, owner_id: 'o', name: 'Acme', domain: null, website: null, stage: null, funding: {}, size_hint: null, hq: null, remote_policy: null, domain_tags: [], notes: null, created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z' });
    return db;
  };
  const job = (id: number, status: Job['status']): Job => ({
    id, owner_id: 'o', source_kind: 'manual', source_token: '', external_id: String(id), company_id: 1, company_name: 'Acme', title: 'FDE', url: 'https://acme.example/j',
    location_text: null, remote_flag: null, posted_at: null, first_seen_at: '2026-12-01T00:00:00Z', last_seen_at: '2026-12-01T00:00:00Z', yoe_min: null, family: 'fde',
    comp: null, eligibility: 'global', eligibility_reason: null, status,
  });
  const ev = (id: number, type: string, at: string): EventRow => ({ id, owner_id: 'o', company_id: 1, job_id: null, type, payload: {}, created_at: at });
  const reply = (cls: Message['classification'], at: string): Message => ({
    id: 1, owner_id: 'o', outreach_id: null, company_id: 1, contact_id: null, direction: 'in', gmail_message_id: 'x', gmail_thread_id: null,
    from_addr: 'a@acme.example', to_addr: null, subject: null, snippet: null, body: 'hi', received_at: at, classification: cls, handled: false, created_at: at,
  });

  it('a rejection reply closes the company', () => {
    const db = base();
    db.jobs.push(job(1, 'applied'));
    db.messages.push(reply('rejection', '2026-12-05T00:00:00Z'));
    expect(companyStage(1, buildIndex(db)).stage).toBe('closed');
  });
  it('the latest terminal event wins: offer, then closed → closed; closed, then offer → offer', () => {
    const db = base();
    db.jobs.push(job(1, 'applied'));
    db.events.push(ev(1, 'offer', '2026-12-05T00:00:00Z'), ev(2, 'closed', '2026-12-06T00:00:00Z'));
    expect(companyStage(1, buildIndex(db)).stage).toBe('closed');
    db.events.push(ev(3, 'offer', '2026-12-07T00:00:00Z'));
    const s = companyStage(1, buildIndex(db));
    expect(s.stage).toBe('offer');
    expect(s.reached).toBe(6);
  });
  it('an interview outranks a reply; a reply outranks contact', () => {
    const db = base();
    db.jobs.push(job(1, 'applied'));
    expect(companyStage(1, buildIndex(db)).stage).toBe('contacted');
    db.messages.push(reply('interested', '2026-12-03T00:00:00Z'));
    expect(companyStage(1, buildIndex(db)).stage).toBe('replied');
    db.events.push(ev(1, 'interview', '2026-12-04T00:00:00Z'));
    expect(companyStage(1, buildIndex(db)).stage).toBe('interview');
  });
  it('all jobs skipped → closed (skipped); only new jobs → found; no jobs → hidden', () => {
    const db = base();
    db.jobs.push(job(1, 'skipped'));
    expect(companyStage(1, buildIndex(db))).toMatchObject({ stage: 'closed', reason: 'Skipped' });
    const db2 = base();
    db2.jobs.push(job(1, 'new'));
    expect(companyStage(1, buildIndex(db2)).stage).toBe('found');
    expect(companyStage(1, buildIndex(base())).stage).toBeNull();
  });
});

describe('Today', () => {
  const db = sampleDb();
  const ix = buildIndex(db);
  it('queues drafts (replies first) and lists approved rows waiting to send', () => {
    const q = approvalQueue(db, SAMPLE_NOW, TZ);
    expect(q.drafts.map((o) => o.id)).toEqual([12, 20, 17, 22, 23, 25]);
    expect(q.approved.map((o) => o.id)).toEqual([24]);
    expect(q.later).toEqual([]);
  });
  it('keeps follow-ups scheduled after today out of the queue', () => {
    const db2 = sampleDb((ds) => { ds.tables.outreach!.find((o) => o.id === 17)!.scheduled_for = '2026-12-18T03:30:00.000Z'; });
    const q = approvalQueue(db2, SAMPLE_NOW, TZ);
    expect(q.drafts.map((o) => o.id)).not.toContain(17);
    expect(q.later.map((o) => o.id)).toEqual([17]);
  });
  it('finds replies needing action and links the waiting reply draft', () => {
    const r = repliesNeedingAction(db, ix);
    expect(r.map((x) => x.company?.name)).toEqual(['Cartwheel Commerce', 'Queryline']);
    expect(r.find((x) => x.company?.name === 'Queryline')!.draftReply?.id).toBe(12);
  });
  it('a later interview event or an approved reply counts as handled', () => {
    const db2 = sampleDb((ds) => {
      ds.tables.events!.push({ id: 9999, owner_id: 'x', company_id: 4, job_id: null, type: 'interview', payload: {}, created_at: '2026-12-16T05:00:00.000Z' });
      ds.tables.outreach!.find((o) => o.id === 12)!.status = 'approved';
      ds.tables.outreach!.find((o) => o.id === 12)!.updated_at = '2026-12-16T05:00:00.000Z';
    });
    expect(repliesNeedingAction(db2, buildIndex(db2))).toEqual([]);
  });
  it('lists due follow-ups with the first email they follow', () => {
    const f = followupsDue(db, ix, SAMPLE_NOW, TZ);
    expect(f.map((x) => [x.outreach.id, x.overdue])).toEqual([[20, true], [17, false]]);
    expect(f[0].initial?.id).toBe(19);
  });
  it('shows undecided strong matches, best first', () => {
    const s = strongMatches(db, ix, 55);
    expect(s.map((x) => x.job.id)).toEqual([23, 7, 10, 29, 14, 30, 20]);
    expect(s.every((x) => x.match.decided === null && x.match.score >= 55)).toBe(true);
    expect(strongMatches(db, ix, 85).map((x) => x.job.id)).toEqual([23, 7]);
  });
  it('digest: counts, cap, quiet hours and AI spend today', () => {
    const d = digest(db, ix, SAMPLE_NOW);
    expect(d).toMatchObject({ drafts: 6, approvedReady: 1, approvedManual: 0, replies: 2, followups: 2, strong: 7, sentToday: 1, cap: 12, remaining: 11, quiet: false, llmCap: 1 });
    expect(d.llmToday).toBeGreaterThan(0);
    expect(d.since.sent).toBe(1);
  });
});
