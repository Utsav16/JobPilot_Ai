// v2 derive logic on the synthetic agent world: Next up ranking, the board, agent status, package review, links,
// recipients, and tolerance of a v1 export without v2 tables.
import { describe, expect, it } from 'vitest';
import { agentStatus, sendingMode, submitMode, usageTone } from '../src/lib/agent';
import { reviewPackage } from '../src/lib/approvals';
import { feed, eventSentence } from '../src/lib/activity';
import { evalRows, lessonGroups, playbookGroups, promotionText } from '../src/lib/brain';
import { buildIndex } from '../src/lib/derive';
import { isFictionalHost, linkInfo, looksSynthetic } from '../src/lib/links';
import { needsByOpp, nextUp } from '../src/lib/nextup';
import { NO_FILTERS, board, buildV2Index, oppView, packageRef, signals, trustOf, worstSignals } from '../src/lib/opportunities';
import { emailOk, normalizeAddress } from '../src/lib/recipients';
import { agentSettings, effectiveSettings, stricterAutonomy, validateCaps } from '../src/lib/settings';
import type { Contact, Db } from '../src/lib/types';
import { SAMPLE_V2, TZ, V2_NOW, sampleDb, sampleV2Db } from './helpers';

const ctx = (db: Db) => ({ db, ix: buildIndex(db), vx: buildV2Index(db) });

describe('the v2 fixture', () => {
  it('keeps the demo.json shape and is clearly synthetic', () => {
    expect(Object.keys(SAMPLE_V2).sort()).toEqual(['generated_at', 'note', 'owner_id', 'tables']);
    expect(looksSynthetic(SAMPLE_V2 as never)).toBe(true);
    const db = sampleV2Db();
    expect(new Set(db.opportunities.map((o) => o.stage)).size).toBe(15);
  });
});

describe('Next up', () => {
  it('ranks everything that needs the owner: interview, reply, help, approvals, dry run, follow-ups, suspicious, question', () => {
    const { db, ix, vx } = ctx(sampleV2Db());
    const items = nextUp(db, ix, vx, V2_NOW, TZ);
    expect(items.map((i) => i.kind)).toEqual(['interview', 'reply', 'needs_human', 'approve', 'approve', 'dry_run', 'followup', 'followup', 'suspicious', 'question']);
    expect(items.map((i) => i.oppId)).toEqual([6, 5, 11, 10, 9, 7, 8, 7, 12, 13]);
    expect(items[1].draft?.id).toBe(12); // Lena's reply already has a draft answer
    expect(items[6]).toMatchObject({ overdue: true, outreach: { id: 20 } });
    expect(items[9].notification?.id).toBe(4);
  });
  it('drops a blocked job or a question once the owner acted (an owner task is waiting for the agent)', () => {
    const db = sampleV2Db();
    const task = (id: number, type: string, opp: number) => ({ id, owner_id: 'o', type, opportunity_id: opp, payload: { by: 'owner' }, status: 'queued', priority: 80, run_after: '', attempts: 0, max_attempts: 3, locked_by: null, locked_at: null, result: null, error: null, created_at: '', updated_at: '' });
    db.tasks.push(task(901, 'qualify', 12) as never, task(902, 'qualify', 13) as never);
    db.applications.find((a) => a.id === 7)!.status = 'approved'; // "I fixed it": approved again ...
    db.tasks.push(task(903, 'apply', 11) as never); // ... and apply queued
    const { ix, vx } = ctx(db);
    const keys = nextUp(db, ix, vx, V2_NOW, TZ).map((i) => i.key);
    expect(keys.filter((k) => /^opp:1[123]:|^ntf:4$|^app:7$/.test(k))).toEqual([]);
    const answered = sampleV2Db((ds) => { const n = ds.tables.notifications!.find((x) => x.id === 4)!; n.status = 'answered'; n.response = 'approve'; });
    const c2 = ctx(answered);
    expect(nextUp(answered, c2.ix, c2.vx, V2_NOW, TZ).some((i) => i.kind === 'question')).toBe(false);
  });
  it('drops an interview invite once the interview time is logged, and a reply once an answer is approved', () => {
    const db = sampleV2Db();
    const invite = db.messages.find((m) => m.classification === 'interview_invite')!;
    db.events.push({ id: 9001, owner_id: 'x', company_id: 4, job_id: 13, type: 'interview', payload: { at: '2026-12-18T09:00:00Z' }, created_at: '2026-12-16T05:20:00Z' });
    db.outreach.find((o) => o.id === 12)!.status = 'approved';
    db.outreach.find((o) => o.id === 12)!.updated_at = '2026-12-16T05:25:00Z';
    const { ix, vx } = ctx(db);
    const kinds = nextUp(db, ix, vx, V2_NOW, TZ).map((i) => i.key);
    expect(kinds).not.toContain(`msg:${invite.id}`);
    expect(kinds.some((k) => k.startsWith('msg:'))).toBe(false);
  });
  it("turns the runtime's gray-zone block (blocked_reason 'question: …') into a question, not 'stuck'", () => {
    const db = sampleV2Db();
    const opp = db.opportunities.find((o) => o.stage === 'blocked' && o.id !== 11 && o.id !== 12) ?? db.opportunities.find((o) => o.id === 12)!;
    opp.stage = 'blocked';
    opp.blocked_reason = 'question: pursue this job? priority 63 is between 55 and 75 (match 70, trust 80%); answer by queueing qualify (yes) or closing it (no)';
    db.verifications = db.verifications.filter((v) => v.job_id !== opp.job_id);
    const { ix, vx } = ctx(db);
    const mine = nextUp(db, ix, vx, V2_NOW, TZ).filter((i) => i.oppId === opp.id);
    expect(mine.map((i) => i.kind)).toEqual(['question']);
  });
  it('a v1 export (no v2 tables) still lists human replies, and nothing else breaks', () => {
    const { db, ix, vx } = ctx(sampleDb());
    expect(vx.oppById.size).toBe(0);
    const items = nextUp(db, ix, vx, new Date('2026-12-16T05:30:00Z'), TZ);
    expect(items.every((i) => i.kind === 'reply' || i.kind === 'followup')).toBe(true);
    expect(items.filter((i) => i.kind === 'reply')).toHaveLength(2);
    expect(board(db, ix, vx, V2_NOW, TZ).total).toBe(0);
    expect(agentStatus(db, V2_NOW, effectiveSettings(db.settings[0])).state).toBe('never');
  });
});

describe('the board', () => {
  it('groups opportunities by stage, needs-you first, closed ones apart', () => {
    const { db, ix, vx } = ctx(sampleV2Db());
    const b = board(db, ix, vx, V2_NOW, TZ);
    expect(b.columns.map((c) => [c.group.id, c.cards.length])).toEqual([['found', 1], ['checked', 3], ['researched', 3], ['ready', 4], ['applied', 3], ['interviewing', 2], ['offer', 1]]);
    expect(b.closed.map((v) => v.opp.id).sort((x, y) => x - y)).toEqual([3, 4, 20]);
    expect(b.columns[3].cards.every((c) => c.needsYou)).toBe(true);
    const f = board(db, ix, vx, V2_NOW, TZ, { text: 'bright', trust: 'all', minScore: null, needsMe: false });
    expect(f.shown).toBe(1);
    expect(board(db, ix, vx, V2_NOW, TZ, { text: '', trust: 'suspicious', minScore: null, needsMe: false }).shown).toBe(1);
    expect(board(db, ix, vx, V2_NOW, TZ, { text: '', trust: 'all', minScore: 80, needsMe: true }).shown).toBe(3);
    // with the Next up items, replies and interviews count as "needs me" too
    const needs = needsByOpp(nextUp(db, ix, vx, V2_NOW, TZ));
    const nb = board(db, ix, vx, V2_NOW, TZ, { text: '', trust: 'all', minScore: 80, needsMe: true }, needs);
    expect(nb.columns.flatMap((c) => c.cards.map((v) => [v.opp.id, v.needsYou])).sort()).toEqual([
      [10, 'Approve the package'], [11, 'Needs you: the form has a CAPTCHA'], [5, 'Reply to answer'], [6, 'Interview to schedule'], [9, 'Approve the package'],
    ].sort());
    expect(board(db, ix, vx, V2_NOW, TZ, NO_FILTERS, needs).columns[1].cards.find((v) => v.opp.id === 13)?.needsYou).toBe('Worth pursuing?');
  });
  it('builds a readable view of one opportunity', () => {
    const { db, ix, vx } = ctx(sampleV2Db());
    const v = oppView(db, ix, vx, vx.oppById.get(9)!, V2_NOW, TZ);
    expect(v).toMatchObject({ companyName: 'Brightdock', needsYou: 'Approve the package', autonomy: 'approve_package', closed: false });
    expect(v.trust).toMatchObject({ verdict: 'verified', label: 'Looks real', tone: 'good' });
    expect(v.pkg.emails.map((o) => o.id)).toEqual([24]);
    expect(v.pkg.linkedin.map((o) => o.id)).toEqual([32]);
    expect(oppView(db, ix, vx, vx.oppById.get(18)!, V2_NOW, TZ).next).toBe('Next: check that the job is real.');
    expect(packageRef({ outreach_ids: ['3', 'x', 4], application_id: '7' })).toMatchObject({ outreach_ids: [3, 4], application_id: 7, linkedin_ids: [], resume_version_id: null });
  });
});

describe('verification', () => {
  it('turns signals into plain words and finds what pulled trust down', () => {
    const { vx } = ctx(sampleV2Db());
    const v = vx.verificationByJob.get(42)!;
    expect(trustOf(v)).toMatchObject({ label: 'Suspicious', tone: 'warn' });
    const s = signals(v);
    expect(s.find((x) => x.signal === 'posting_age_days')?.value).toBe('61 days (over 45: ghost-job risk)');
    expect(worstSignals(v).map((x) => x.signal)).toEqual(['domain_age_days', 'recruiter_domain_match', 'posting_age_days']);
    expect(trustOf(null).label).toBe('Not checked yet');
  });
});

describe('package review (what happens if you approve)', () => {
  it('reads the live switches: test mode emails, dry-run application, LinkedIn by hand', () => {
    const { db, vx } = ctx(sampleV2Db());
    const r = reviewPackage(db, vx, vx.oppById.get(9)!);
    expect(r.issues).toEqual([]);
    expect(r.emails[0]).toMatchObject({ recipient: { ok: true, status: 'verified' } });
    expect(r.outcome.join(' ')).toMatch(/fills in the application .* does not submit/);
    expect(r.outcome.join(' ')).toMatch(/1 email goes to your own inbox first, marked \[TEST\]/);
    expect(r.application).toMatchObject({ total: 11, answered: 11, written: 2 });
    expect(r.outcome.join(' ')).toMatch(/1 LinkedIn message for you to paste/);
    expect(r.resume?.missing).toEqual(['computer vision', 'Kubernetes']);
  });
  it('lists failed checks in plain words', () => {
    const { db, vx } = ctx(sampleV2Db());
    const r = reviewPackage(db, vx, vx.oppById.get(10)!);
    expect(r.issues.join(' ')).toMatch(/claims about you with no fact \(led a team of 10 engineers\)/);
  });
  it('says when an email will not be sent because the address is a guess', () => {
    const db = sampleV2Db((ds) => {
      const o = ds.tables.outreach!.find((x) => x.id === 24)!;
      o.contact_id = 22; o.to_email = 'ankit@paysa.example';
    });
    const { vx } = ctx(db);
    const r = reviewPackage(db, vx, vx.oppById.get(9)!);
    expect(r.issues.join(' ')).toMatch(/will not be sent: email is risky/);
    expect(r.outcome.join(' ')).toMatch(/1 email will not be sent/);
  });
});

describe('agent status', () => {
  it('is running with a recent heartbeat, and reports today against the caps', () => {
    const db = sampleV2Db();
    const s = agentStatus(db, V2_NOW, effectiveSettings(db.settings[0]));
    expect(s.state).toBe('running');
    expect(Math.round(s.minutesSince!)).toBe(4);
    expect(s.running.map((t) => t.type)).toEqual(['find_people']);
    expect(s.today.emails).toEqual({ used: 2, cap: 12 });
    expect(s.today.applications).toEqual({ used: 0, cap: 8 });
    expect(s.lastProblem).toBeNull(); // the failed cycle was 2 days ago
    expect(s.constitution).toMatch(/^[0-9a-f]{64}$/);
  });
  it('says stopped, late or not running', () => {
    const stopped = sampleV2Db((ds) => { ds.tables.settings![0].agent_enabled = false; });
    expect(agentStatus(stopped, V2_NOW, effectiveSettings(stopped.settings[0])).state).toBe('stopped');
    const db = sampleV2Db();
    expect(agentStatus(db, new Date(V2_NOW.getTime() + 90 * 60000), effectiveSettings(db.settings[0])).state).toBe('late');
    expect(agentStatus(db, new Date(V2_NOW.getTime() + 5 * 3600000), effectiveSettings(db.settings[0])).state).toBe('down');
  });
  it('explains the live switches in plain words', () => {
    expect(sendingMode({ send_enabled: false, send_to_self: true, submit_enabled: false }).label).toBe('Off');
    expect(sendingMode({ send_enabled: true, send_to_self: true, submit_enabled: false }).label).toBe('Test: to you only');
    expect(sendingMode({ send_enabled: true, send_to_self: false, submit_enabled: false }).label).toBe('Real');
    expect(submitMode({ send_enabled: true, send_to_self: true, submit_enabled: false }).label).toBe('Dry run');
    expect(usageTone({ used: 10, cap: 12 })).toBe('warn');
    expect(usageTone({ used: 12, cap: 12 })).toBe('bad');
    expect(usageTone({ used: 1, cap: 12 })).toBe('good');
  });
});

describe('settings v2', () => {
  it('reads autonomy, the kill switch, switches and caps with safe defaults for a v1 row', () => {
    const v1 = agentSettings(sampleDb().settings[0]);
    expect(v1).toMatchObject({ enabled: true, autonomy: 'approve_package', autonomyFromRow: false, switches: { send_enabled: false, send_to_self: true, submit_enabled: false } });
    expect(v1.switchFromRow.send_enabled).toBe(false);
    const v2 = agentSettings(sampleV2Db().settings[0]);
    expect(v2.switches).toEqual({ send_enabled: true, send_to_self: true, submit_enabled: false });
    expect(v2.caps.applications_per_day).toBe(8);
    expect(stricterAutonomy('approve_package', 'approve_each')).toBe('approve_each');
    expect(stricterAutonomy('auto', 'approve_package')).toBe('approve_package');
  });
  it('validates the caps form and keeps the switches', () => {
    const row = sampleV2Db().settings[0];
    const form = { applications_per_day: '5', max_llm_cost_usd_per_day: '2.5', verifications_per_day: '', research_per_day: '', people_lookups_per_day: '', email_finder_per_day: '', search_queries_per_day: '', drafts_per_day: '', artifacts_per_week: '' };
    const ok = validateCaps(form, row);
    expect(ok.ok).toBe(true);
    expect(ok.caps).toMatchObject({ applications_per_day: 5, max_llm_cost_usd_per_day: 2.5, send_enabled: true, send_to_self: true });
    expect(validateCaps({ ...form, applications_per_day: '1.5' }, row).errors.applications_per_day).toMatch(/whole number/);
    expect(validateCaps({ ...form, max_llm_cost_usd_per_day: '-1' }, row).ok).toBe(false);
  });
});

describe('links', () => {
  it('never navigates to made-up hosts, blocks non-web links, and opens real links only for real data', () => {
    expect(linkInfo('https://brightdock.example/careers', { syntheticData: false }).kind).toBe('demo');
    expect(linkInfo('https://job-boards.greenhouse.io/acme/jobs/1', { syntheticData: true }).kind).toBe('demo');
    expect(linkInfo('https://job-boards.greenhouse.io/acme/jobs/1', { syntheticData: false })).toMatchObject({ kind: 'open', host: 'job-boards.greenhouse.io' });
    expect(linkInfo("javascript:alert('x')", { syntheticData: false }).kind).toBe('blocked');
    expect(linkInfo('data:text/html,<b>x</b>', { syntheticData: false }).kind).toBe('blocked');
    expect(linkInfo('/relative', { syntheticData: false }).kind).toBe('blocked');
    for (const h of ['a.example', 'example.com', 'www.example.org', 'x.test', 'local.localhost', 'nope.invalid']) expect(isFictionalHost(h)).toBe(true);
    for (const h of ['notexample.com', 'example.co', 'github.com']) expect(isFictionalHost(h)).toBe(false);
    expect(linkInfo('https://a.example/x', { syntheticData: true }).reason).toMatch(/made-up address/);
  });
  it('tells synthetic exports from real ones', () => {
    expect(looksSynthetic({ tables: { companies: [{ website: 'https://acme.com', domain: 'acme.com' }], jobs: [{ url: 'https://jobs.lever.co/acme/1' }] } })).toBe(false);
    expect(looksSynthetic({ tables: { companies: [{ website: 'https://acme.example' }], jobs: [{ url: 'https://jobs.lever.co/acme/1' }] } })).toBe(true);
    expect(looksSynthetic({ tables: {} })).toBe(true);
  });
});

describe('recipients (mirror of worker/jobpilot/recipients.py)', () => {
  const c = (over: Partial<Contact>): Contact => ({ id: 1, owner_id: 'o', company_id: 1, name: 'A', role: null, email: 'a@x.example', linkedin_url: null, source: null, warm_path: null, notes: null, created_at: '', ...over });
  it('allows verified, proven and replied addresses; never risky or invalid ones', () => {
    const none = new Set<string>();
    expect(emailOk(c({ email_status: 'verified' }), 'A <A@X.example>', none).ok).toBe(true);
    expect(emailOk(c({ email_status: 'risky' }), 'a@x.example', none)).toMatchObject({ ok: false, reason: 'email is risky (never emailed)' });
    expect(emailOk(c({ email_status: 'invalid' }), 'a@x.example', none).ok).toBe(false);
    expect(emailOk(c({ email_status: 'unknown', source: 'team_page' }), 'a@x.example', none).ok).toBe(true);
    expect(emailOk(c({ email_status: 'unknown', source: 'search' }), 'a@x.example', none).ok).toBe(false);
    expect(emailOk(c({ email_status: 'risky' }), 'a@x.example', new Set(['a@x.example'])).ok).toBe(true);
    expect(emailOk(c({ email_status: 'verified' }), 'other@x.example', none).ok).toBe(false);
    expect(emailOk(null, '', none).reason).toBe('no recipient address');
    expect(normalizeAddress('Priya <Priya@Northwind.example>')).toBe('priya@northwind.example');
  });
});

describe('activity and the brain', () => {
  it('turns events into plain sentences and hides implied stage changes', () => {
    const { db, ix, vx } = ctx(sampleV2Db());
    expect(eventSentence({ id: 1, owner_id: 'o', company_id: 1, job_id: 1, type: 'package_approved', payload: { by: 'owner:dashboard' }, created_at: '' }).title).toBe('Package approved');
    expect(eventSentence({ id: 1, owner_id: 'o', company_id: 1, job_id: 1, type: 'stage_changed', payload: { from: 'prepared', to: 'awaiting_approval', by: 'agent' }, created_at: '' }).title).toBe('Asked you to approve');
    expect(eventSentence({ id: 1, owner_id: 'o', company_id: 1, job_id: 1, type: 'stage_changed', payload: { from: 'applied', to: 'interviewing', by: 'owner:dashboard' }, created_at: '' }).title).toBe('You moved it to Interviewing');
    expect(eventSentence({ id: 1, owner_id: 'o', company_id: 1, job_id: 1, type: 'mystery', payload: { a: { b: 1 } }, created_at: '' }).title).toBe('Mystery');
    const items = feed(db, ix, vx, { limit: 50 });
    expect(items.length).toBe(50);
    expect(items[0].at >= items[49].at).toBe(true);
    expect(items.every((i) => !/\[object|undefined|NaN/.test(i.title + i.text))).toBe(true);
    const opp9 = feed(db, ix, vx, { oppId: 9, includeTasks: true });
    expect(opp9.some((i) => i.title === 'Asked you to approve the package')).toBe(true);
    // the agent's own stage change to "awaiting approval" is said once, by approval_requested
    expect(opp9.filter((i) => i.title === 'Asked you to approve')).toHaveLength(0);
    expect(feed(db, ix, vx, { limit: 20, includeRuns: false }).every((i) => i.source !== 'run')).toBe(true);
  });
  it('groups lessons and playbooks and builds one eval row per playbook', () => {
    const db = sampleV2Db();
    const g = lessonGroups(db);
    expect([g.active.length, g.proposed.length, g.retired.length]).toEqual([4, 3, 1]);
    expect(promotionText(g.proposed[0])).toMatch(/Needs 1 more supporting result/);
    expect(playbookGroups(db).find((p) => p.name === 'write_email')?.active?.version).toBe(2);
    const rows = evalRows(db);
    const we = rows.find((r) => r.playbook === 'write_email')!;
    expect(we.points.map((p) => [p.version, p.status])).toEqual([[0, 'retired'], [1, 'retired'], [2, 'active'], [3, 'retired']]);
    expect(we.bar).toBeCloseTo(0.88);
    expect(rows.find((r) => r.playbook === 'find_people')!.points[1].safety).toBe('1 of 5 safety cases failed');
  });
});

describe('blocked reasons on the board', () => {
  it('reads as plain words without URLs', async () => {
    const { blockedText } = await import('../src/lib/opportunities');
    expect(blockedText('question: pursue this job? priority 63 is between 55 and 75')).toBe('Worth pursuing? The agent asks you');
    expect(blockedText('application needs human: a person must take over: CAPTCHA (reCAPTCHA widget) (open https://apply.workable.example/x/j/1/apply/)')).toBe('Needs you: the form has a CAPTCHA');
    expect(blockedText('verification suspicious (trust 50%): you decide')).toBe('Needs you: is this job real?');
    expect(blockedText('nothing to prepare: no supported application form (see https://jobs.example/1)')).toBe('Blocked: nothing to prepare: no supported application form');
    expect(blockedText(null)).toBe('Blocked: the agent needs you');
  });
});
