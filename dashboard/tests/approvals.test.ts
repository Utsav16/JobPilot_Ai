// Owner actions per CONTRACTS §11: exactly which rows a package approval / skip / item decision writes, in which
// order, and that they run through the guards on the DemoAdapter (the same guards the SupabaseAdapter uses).
import { describe, expect, it } from 'vitest';
import { planApprovePackage, planDecideItem, planSkipPackage, runPlan, type Write } from '../src/lib/approvals';
import { buildV2Index } from '../src/lib/opportunities';
import { GuardError, guardInsert, guardUpdate } from '../src/lib/guards';
import type { Application, EventRow, Notification, Opportunity, Outreach, ResumeVersion } from '../src/lib/types';
import { V2_NOW, demoV2, sampleV2Db } from './helpers';

const NOW = V2_NOW.toISOString();
const brief = (w: Write) => [w.table, w.kind, w.key ?? null, w.values ?? (w.rows ?? []).map((r) => r.type)];

async function rows(a: ReturnType<typeof demoV2>) {
  return {
    opp: async (id: number) => (await a.list('opportunities', { where: { id } }))[0] as Opportunity,
    out: async (id: number) => (await a.list('outreach', { where: { id } }))[0] as Outreach,
    app: async (id: number) => (await a.list('applications', { where: { id } }))[0] as Application,
    rv: async (id: number) => (await a.list('resume_versions', { where: { id } }))[0] as ResumeVersion,
    ntf: async (id: number) => (await a.list('notifications', { where: { id } }))[0] as Notification,
    events: async (type: string) => (await a.list('events', { where: { type } })) as EventRow[],
  };
}

describe('approving a package', () => {
  it('plans items first, approved_at last, then the event and the open approval requests', () => {
    const db = sampleV2Db();
    const plan = planApprovePackage(db, buildV2Index(db), 9, NOW);
    expect(plan.ok).toBe(true);
    expect(plan.writes.map(brief)).toEqual([
      ['resume_versions', 'update', { id: 5 }, { status: 'approved' }],
      ['applications', 'update', { id: 5 }, { status: 'approved' }],
      ['outreach', 'update', { id: 24 }, { status: 'approved' }],
      ['outreach', 'update', { id: 32 }, { status: 'approved' }],
      ['opportunities', 'update', { id: 9 }, { approved_at: NOW }],
      ['events', 'insert', null, ['package_approved']],
      ['notifications', 'update', { id: 1 }, { status: 'answered', response: 'approve', responded_at: NOW }], // the dashboard's own request
    ]); // notification 2 is the Telegram request: the runtime's row, never touched
    expect(plan.writes[5].rows![0]).toMatchObject({ company_id: 8, job_id: 26, payload: { by: 'owner:dashboard', opportunity_id: 9, items: { resume_version_id: 5, application_id: 5, outreach_ids: [24], linkedin_ids: [32] } } });
  });
  it('runs on the demo adapter: every item approved, approved_at set, stage left to the agent', async () => {
    const a = demoV2();
    const r = await rows(a);
    const db = a.snapshot();
    const res = await runPlan(a, planApprovePackage(db, buildV2Index(db), 9, NOW));
    expect(res.ok).toBe(true);
    expect((await r.rv(5)).status).toBe('approved');
    expect((await r.app(5)).status).toBe('approved');
    expect((await r.out(24)).status).toBe('approved');
    expect((await r.out(32)).status).toBe('approved');
    const opp = await r.opp(9);
    expect(opp.approved_at).toBe(NOW);
    expect(opp.stage).toBe('awaiting_approval'); // the agent moves it after applying and sending
    expect((await r.events('package_approved')).some((e) => (e.payload as { opportunity_id?: number }).opportunity_id === 9 && (e.payload as { by?: string }).by === 'owner:dashboard')).toBe(true);
    expect(await r.ntf(1)).toMatchObject({ status: 'answered', response: 'approve' });
    expect(await r.ntf(2)).toMatchObject({ channel: 'telegram', status: 'sent', response: null });
    // A second approval is refused by the plan and, if forced, matches nothing (guard: approved_at IS NULL).
    const db2 = a.snapshot();
    expect(planApprovePackage(db2, buildV2Index(db2), 9, NOW)).toMatchObject({ ok: false, problems: ['This package is already approved.'] });
    expect(await a.update('opportunities', { id: 9 }, { approved_at: NOW })).toEqual([]);
  });
  it('refuses packages that are not waiting for the owner', () => {
    const db = sampleV2Db();
    const vx = buildV2Index(db);
    expect(planApprovePackage(db, vx, 17, NOW).problems[0]).toMatch(/not waiting for approval/); // still being checked
    expect(planApprovePackage(db, vx, 999, NOW).ok).toBe(false);
  });
  it('stops at a stale item and can be retried to finish', async () => {
    const a = demoV2();
    const db = a.snapshot();
    const plan = planApprovePackage(db, buildV2Index(db), 9, NOW);
    // Someone (Telegram) approved the application meanwhile: the guarded key matches nothing, so the run stops
    // before approved_at, and nothing is half-sent.
    (a as unknown as { db: { applications: Application[] } }).db.applications.find((x) => x.id === 5)!.status = 'approved';
    const res = await runPlan(a, plan);
    expect(res.ok).toBe(false);
    expect(res.failed?.error).toMatch(/changed since this page loaded/);
    expect((await (await rows(a)).opp(9)).approved_at).toBeNull();
    const db2 = a.snapshot();
    const retry = await runPlan(a, planApprovePackage(db2, buildV2Index(db2), 9, NOW));
    expect(retry.ok).toBe(true);
    expect((await (await rows(a)).opp(9)).approved_at).toBe(NOW);
  });
});

describe('skipping a package', () => {
  it('skips the messages, withdraws the application, closes the opportunity and logs it', async () => {
    const db = sampleV2Db();
    const plan = planSkipPackage(db, buildV2Index(db), 10, NOW);
    expect(plan.writes.map((w) => [w.table, w.key, w.values ?? (w.rows ?? []).map((r) => r.type)])).toEqual([
      ['outreach', { id: 22 }, { status: 'skipped' }],
      ['outreach', { id: 23 }, { status: 'skipped' }],
      ['applications', { id: 6 }, { status: 'withdrawn' }],
      ['opportunities', { id: 10 }, { stage: 'closed', closed_reason: 'skipped by owner', stage_updated_at: NOW }],
      ['events', undefined, ['package_skipped']],
      ['events', undefined, ['stage_changed']],
      ['notifications', { id: 3 }, { status: 'answered', response: 'skip', responded_at: NOW }],
    ]);
    const a = demoV2();
    const res = await runPlan(a, planSkipPackage(a.snapshot(), buildV2Index(a.snapshot()), 10, NOW));
    expect(res.ok).toBe(true);
    const r = await rows(a);
    expect([(await r.out(22)).status, (await r.out(23)).status, (await r.app(6)).status]).toEqual(['skipped', 'skipped', 'withdrawn']);
    expect(await r.opp(10)).toMatchObject({ stage: 'closed', closed_reason: 'skipped by owner' });
  });
});

describe('approve_each: one item at a time', () => {
  it('finishes the package only when the last item is decided', async () => {
    const a = demoV2();
    const step = async (kind: 'resume' | 'application' | 'outreach', id: number, d: 'approve' | 'skip') => {
      const db = a.snapshot();
      const plan = planDecideItem(db, buildV2Index(db), 9, { kind, id }, d, NOW);
      expect(plan.ok).toBe(true);
      expect((await runPlan(a, plan)).ok).toBe(true);
      return plan;
    };
    const r = await rows(a);
    expect((await step('resume', 5, 'approve')).writes).toHaveLength(1);
    expect((await r.opp(9)).approved_at).toBeNull();
    await step('application', 5, 'approve');
    await step('outreach', 24, 'approve');
    const last = await step('outreach', 32, 'skip');
    expect(last.writes.map((w) => w.table)).toEqual(['outreach', 'opportunities', 'events', 'notifications']);
    expect((await r.out(32)).status).toBe('skipped');
    expect((await r.opp(9)).approved_at).toBe(NOW);
    expect((await r.events('package_approved')).at(-1)?.payload).toMatchObject({ mode: 'approve_each', by: 'owner:dashboard' });
    const db = a.snapshot();
    expect(planDecideItem(db, buildV2Index(db), 9, { kind: 'resume', id: 5 }, 'approve', NOW).ok).toBe(false);
  });
  it('closes the opportunity when every item is skipped', async () => {
    const a = demoV2();
    for (const [kind, id] of [['resume', 6], ['application', 6], ['outreach', 22], ['outreach', 23]] as const) {
      const db = a.snapshot();
      expect((await runPlan(a, planDecideItem(db, buildV2Index(db), 10, { kind, id }, 'skip', NOW))).ok).toBe(true);
    }
    expect((await (await rows(a)).opp(10))).toMatchObject({ stage: 'closed', closed_reason: 'skipped by owner (every item skipped)', approved_at: null });
    expect((await (await rows(a)).rv(6)).status).toBe('rejected');
  });
});

describe('guards: the statuses the triggers forbid are never set from the dashboard', () => {
  it('opportunity stages: only interviewing, offer, rejected, closed, blocked', () => {
    for (const s of ['interviewing', 'offer', 'rejected', 'closed', 'blocked']) expect(() => guardUpdate('opportunities', { id: 1 }, { stage: s })).not.toThrow();
    for (const s of ['discovered', 'verified', 'qualified', 'prepared', 'awaiting_approval', 'applied', 'outreach_sent', 'following_up']) {
      expect(() => guardUpdate('opportunities', { id: 1 }, { stage: s })).toThrow(GuardError);
    }
    expect(guardUpdate('opportunities', { id: 1 }, { approved_at: NOW })).toEqual({ id: 1, stage: 'awaiting_approval', approved_at: ['is', null] });
    expect(() => guardUpdate('opportunities', { id: 1 }, { priority: 99 })).toThrow(/cannot change opportunities.priority/);
    expect(() => guardUpdate('opportunities', { id: 1 }, { package: {} })).toThrow(GuardError);
  });
  it('applications: never submitting, submitted, failed or needs_human; edits only while prepared', () => {
    for (const s of ['submitting', 'submitted', 'failed', 'needs_human', 'prepared']) expect(() => guardUpdate('applications', { id: 1 }, { status: s })).toThrow(/agent/);
    expect(guardUpdate('applications', { id: 1 }, { status: 'approved' })).toEqual({ id: 1, status: ['in', ['prepared', 'needs_human']] });
    expect(guardUpdate('applications', { id: 1 }, { fields: [{ label: 'x', answer: 'y' }] })).toEqual({ id: 1, status: 'prepared' });
    expect(() => guardUpdate('applications', { id: 1 }, { fields: 'nope' })).toThrow(/list of form fields/);
    expect(() => guardUpdate('applications', { id: 1 }, { form_url: 'https://x.example' })).toThrow(GuardError);
  });
  it('outreach: never sent or failed (v1 rule kept)', () => {
    expect(() => guardUpdate('outreach', { id: 1 }, { status: 'sent' })).toThrow(/sender/);
    expect(() => guardUpdate('outreach', { id: 1 }, { status: 'failed' })).toThrow(/sender/);
  });
  it('resume versions, notifications and settings', () => {
    expect(guardUpdate('resume_versions', { id: 1 }, { status: 'approved' })).toEqual({ id: 1, status: 'draft' });
    expect(() => guardUpdate('resume_versions', { id: 1 }, { status: 'draft' })).toThrow(GuardError);
    expect(() => guardUpdate('resume_versions', { id: 1 }, { changes: [] })).toThrow(GuardError);
    expect(guardUpdate('notifications', { id: 1 }, { status: 'answered', response: 'skip', responded_at: NOW })).toEqual({ id: 1, status: ['in', ['pending', 'sent']], channel: 'dashboard' });
    expect(() => guardUpdate('notifications', { id: 1 }, { status: 'sent' })).toThrow(GuardError);
    expect(() => guardUpdate('settings', { owner_id: 'o' }, { autonomy: 'yolo' })).toThrow(/autonomy/);
    expect(() => guardUpdate('settings', { owner_id: 'o' }, { caps: { send_enabled: 'yes' } })).toThrow(/true or false/);
    expect(() => guardUpdate('settings', { owner_id: 'o' }, { daily_send_cap: 99 })).toThrow(/0 to 50/);
    expect(() => guardUpdate('settings', { owner_id: 'o' }, { agent_enabled: false, caps: { send_enabled: false, applications_per_day: 3, note: 'kept' } })).not.toThrow();
    expect(() => guardUpdate('tasks', { id: 1 }, { status: 'done' })).toThrow(/cannot change tasks/);
    expect(() => guardUpdate('agent_runs', { id: 1 }, { ok: true })).toThrow(GuardError);
  });
  it('owner tasks carry payload.by = "owner" and only agent-facing types', () => {
    expect(() => guardInsert('tasks', [{ type: 'qualify', opportunity_id: 12, payload: { by: 'owner', override: 'verification' } }])).not.toThrow();
    expect(() => guardInsert('tasks', [{ type: 'qualify', opportunity_id: 12, payload: {} }])).toThrow(/payload.by/);
    expect(() => guardInsert('tasks', [{ type: 'collect', payload: { by: 'owner' } }])).toThrow(/cannot queue/);
    expect(() => guardInsert('tasks', [{ type: 'apply', payload: { by: 'owner' }, status: 'done' }])).toThrow(/Unexpected task columns/);
    expect(() => guardInsert('tasks', [{ type: 'apply', payload: { by: 'owner' }, priority: 101 }])).toThrow(/priority/);
  });
  it('owner events include the v2 records of owner acts, never agent or sender events', () => {
    for (const t of ['package_approved', 'package_skipped', 'stage_changed', 'owner_answered', 'agent_started', 'agent_stopped', 'note']) {
      expect(() => guardInsert('events', [{ type: t, payload: {} }])).not.toThrow();
    }
    for (const t of ['sent', 'applied', 'verified', 'kill_switch', 'lesson_promoted']) expect(() => guardInsert('events', [{ type: t, payload: {} }])).toThrow(GuardError);
    expect(() => guardInsert('brain_lessons', [{ text: 'x' }])).toThrow(/cannot add rows/);
    expect(() => guardInsert('applications', [{ job_id: 1 }])).toThrow(/cannot add rows/);
  });
});

describe('DemoAdapter: v2 owner writes', () => {
  it('queues owner tasks with defaults, and keeps the edits across a reload', async () => {
    const a = demoV2();
    const [t] = await a.insert('tasks', [{ type: 'qualify', opportunity_id: 12, payload: { by: 'owner', override: 'verification' }, priority: 80, run_after: NOW }]);
    expect(t).toMatchObject({ status: 'queued', attempts: 0, max_attempts: 3, locked_by: null, opportunity_id: 12, priority: 80 });
    expect(t.id).toBeGreaterThan(25);
  });
  it('edits application answers only while prepared, and retries a CAPTCHA by approving again', async () => {
    const a = demoV2();
    const app5 = (await a.list('applications', { where: { id: 5 } }))[0];
    const fields = (app5.fields as Record<string, unknown>[]).map((f) => (f.name === 'salary' ? { ...f, answer: '30', source: 'owner' } : f));
    expect(await a.update('applications', { id: 5 }, { fields })).toHaveLength(1);
    expect(await a.update('applications', { id: 3 }, { fields })).toEqual([]); // submitted: read-only
    expect(await a.update('applications', { id: 7 }, { status: 'approved' })).toHaveLength(1); // needs_human → approved
    expect(await a.update('applications', { id: 3 }, { status: 'approved' })).toEqual([]); // submitted stays submitted
    await expect(a.update('applications', { id: 7 }, { status: 'submitted' })).rejects.toThrow(GuardError);
  });
  it('answers only dashboard notifications: Telegram rows belong to the runtime', async () => {
    const a = demoV2();
    expect(await a.update('notifications', { id: 2 }, { status: 'answered', response: 'approve', responded_at: NOW })).toEqual([]);
    expect((await a.list('notifications', { where: { id: 2 } }))[0]).toMatchObject({ channel: 'telegram', status: 'sent', response: null });
    expect(await a.update('notifications', { id: 6 }, { status: 'answered', response: null, responded_at: NOW })).toHaveLength(1); // a dashboard alert
    expect(await a.update('notifications', { id: 8 }, { status: 'answered', response: 'approve', responded_at: NOW })).toEqual([]); // an expired dashboard request stays expired
    expect(await a.update('notifications', { id: 9 }, { status: 'answered', response: null, responded_at: NOW })).toEqual([]); // the Telegram digest
  });
  it('the fake sender refuses recipients that are not verified (mirror of the real senders)', async () => {
    const a = demoV2({ mutate: (ds) => { const o = ds.tables.outreach!.find((x) => x.id === 24)!; o.contact_id = 22; o.to_email = 'ankit@paysa.example'; } });
    await a.update('outreach', { id: 24 }, { status: 'approved' });
    const r = await a.invoke('send-approved', { outreach_ids: [24] });
    expect(r.sent).toBe(0);
    expect(r.skipped[0].reason).toMatch(/recipient not allowed \(email is risky/);
  });
});
