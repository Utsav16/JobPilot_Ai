// Package approval (CONTRACTS §11). Approving is one owner act that sets, together:
//   resume_versions.status='approved', applications.status='approved', every outreach row in the package 'approved',
//   opportunities.approved_at=now(), and logs package_approved {by}.
// Skipping sets outreach 'skipped', stage 'closed' (closed_reason 'skipped by owner') and logs package_skipped.
// In autonomy approve_each the owner decides item by item; the package counts as approved once every item is decided.
//
// The writes are planned here as data (testable without React) and run in a safe order: items first, approved_at
// last, because the agent acts on `awaiting_approval + approved_at`. Each write's key is tightened by guards.ts, so a
// retry after a partial failure only touches what is still pending.
import type { DataAdapter, Where } from './adapter';
import { sendingMode, submitMode } from './agent';
import { readOutreachChecks } from './checks';
import { packageItems, resolvePackage, type ItemKind, type ResolvedPackage, type V2Index } from './opportunities';
import { inboundAddresses, recipientCheck, type RecipientCheck } from './recipients';
import { asArray, asStringArray, isRecord, label, num, toText } from './safe';
import { agentSettings } from './settings';
import type { Application, Contact, Db, Opportunity, Outreach, ResumeVersion, TableName } from './types';

export const OWNER_BY = 'owner:dashboard';

export interface Write {
  table: TableName;
  kind: 'update' | 'insert';
  key?: Where;
  values?: Record<string, unknown>;
  rows?: Record<string, unknown>[];
  /** Plain words, for errors and tests. */
  what: string;
  /** A failure here does not undo or stop the approval (e.g. closing the Telegram request). */
  optional?: boolean;
  /** The update must change a row, else the plan stops (the item moved on since the screen loaded). */
  mustMatch?: boolean;
}
export interface Plan { ok: boolean; problems: string[]; writes: Write[] }

function fail(problem: string): Plan {
  return { ok: false, problems: [problem], writes: [] };
}

/**
 * The dashboard's own open approval requests for this opportunity (channel 'dashboard', status 'sent'; 'pending'
 * tolerated), answered together with the package writes. Telegram rows belong to the runtime and are never touched.
 */
function answerRequests(db: Db, opp: Opportunity, response: 'approve' | 'skip', nowIso: string): Write[] {
  return db.notifications
    .filter((n) => n.opportunity_id === opp.id && n.channel === 'dashboard' && n.type === 'approval_request' && ['sent', 'pending'].includes(n.status))
    .map((n) => ({ table: 'notifications' as const, kind: 'update' as const, key: { id: n.id }, values: { status: 'answered', response, responded_at: nowIso }, what: `answer approval request #${n.id}`, optional: true }));
}

function ev(opp: Opportunity, type: string, payload: Record<string, unknown>): Write {
  return { table: 'events', kind: 'insert', rows: [{ company_id: opp.company_id, job_id: opp.job_id, type, payload: { opportunity_id: opp.id, ...payload } }], what: `log ${type}` };
}

function approvedAtWrite(opp: Opportunity, nowIso: string): Write {
  return { table: 'opportunities', kind: 'update', key: { id: opp.id }, values: { approved_at: nowIso }, what: 'mark the package approved', mustMatch: true };
}

function itemsSummary(pkg: ResolvedPackage) {
  return {
    resume_version_id: pkg.resume?.id ?? null, application_id: pkg.application?.id ?? null,
    outreach_ids: pkg.emails.map((o) => o.id), linkedin_ids: pkg.linkedin.map((o) => o.id),
  };
}

/** The writes that approve one item (shared by the package approval and approve_each). */
function approveItemWrites(kind: ItemKind, id: number, pkg: ResolvedPackage): Write[] {
  if (kind === 'resume' && pkg.resume?.id === id && pkg.resume.status === 'draft') {
    return [{ table: 'resume_versions', kind: 'update', key: { id }, values: { status: 'approved' }, what: `approve resume ${pkg.resume.version}`, mustMatch: true }];
  }
  if (kind === 'application' && pkg.application?.id === id && pkg.application.status === 'prepared') {
    return [{ table: 'applications', kind: 'update', key: { id }, values: { status: 'approved' }, what: 'approve the application', mustMatch: true }];
  }
  if (kind === 'outreach') {
    const o = [...pkg.emails, ...pkg.linkedin].find((x) => x.id === id);
    if (o && o.status === 'draft') return [{ table: 'outreach', kind: 'update', key: { id }, values: { status: 'approved' }, what: `approve message #${id}`, mustMatch: true }];
  }
  return [];
}

function skipItemWrites(kind: ItemKind, id: number, pkg: ResolvedPackage): Write[] {
  if (kind === 'resume' && pkg.resume?.id === id && ['draft', 'approved'].includes(pkg.resume.status)) {
    return [{ table: 'resume_versions', kind: 'update', key: { id }, values: { status: 'rejected' }, what: `reject resume ${pkg.resume.version}`, mustMatch: true }];
  }
  if (kind === 'application' && pkg.application?.id === id && ['prepared', 'approved'].includes(pkg.application.status)) {
    return [{ table: 'applications', kind: 'update', key: { id }, values: { status: 'withdrawn' }, what: 'withdraw the application', mustMatch: true }];
  }
  if (kind === 'outreach') {
    const o = [...pkg.emails, ...pkg.linkedin].find((x) => x.id === id);
    if (o && (o.status === 'draft' || o.status === 'approved')) return [{ table: 'outreach', kind: 'update', key: { id }, values: { status: 'skipped' }, what: `skip message #${id}`, mustMatch: true }];
  }
  return [];
}

export function planApprovePackage(db: Db, vx: V2Index, oppId: number, nowIso: string, by = OWNER_BY): Plan {
  const opp = vx.oppById.get(oppId);
  if (!opp) return fail('This opportunity no longer exists.');
  if (opp.stage !== 'awaiting_approval') return fail('This package is not waiting for approval any more.');
  if (opp.approved_at) return fail('This package is already approved.');
  const pkg = resolvePackage(db, vx, opp);
  if (pkg.empty) return fail('The package has nothing in it to approve.');
  const writes: Write[] = [];
  for (const it of packageItems(pkg)) if (it.pending) writes.push(...approveItemWrites(it.kind, it.id, pkg));
  writes.push(approvedAtWrite(opp, nowIso));
  writes.push(ev(opp, 'package_approved', { by, items: itemsSummary(pkg) }));
  writes.push(...answerRequests(db, opp, 'approve', nowIso));
  return { ok: true, problems: pkg.missing.length ? [`Not found: ${pkg.missing.join(', ')}.`] : [], writes };
}

export function planSkipPackage(db: Db, vx: V2Index, oppId: number, nowIso: string, reason = 'skipped by owner', by = OWNER_BY): Plan {
  const opp = vx.oppById.get(oppId);
  if (!opp) return fail('This opportunity no longer exists.');
  if (opp.stage === 'closed' || opp.stage === 'rejected') return fail('This opportunity is already closed.');
  const pkg = resolvePackage(db, vx, opp);
  const writes: Write[] = [];
  for (const o of [...pkg.emails, ...pkg.linkedin]) {
    if (o.status === 'draft' || o.status === 'approved') writes.push({ table: 'outreach', kind: 'update', key: { id: o.id }, values: { status: 'skipped' }, what: `skip message #${o.id}` });
  }
  // Not in the contract's list, but the safe reading of "skip": an application approved item by item must not be
  // submitted after its company was skipped. Withdrawn is a status the owner may set.
  if (pkg.application && ['prepared', 'approved'].includes(pkg.application.status)) {
    writes.push({ table: 'applications', kind: 'update', key: { id: pkg.application.id }, values: { status: 'withdrawn' }, what: 'withdraw the application' });
  }
  writes.push({ table: 'opportunities', kind: 'update', key: { id: opp.id }, values: { stage: 'closed', closed_reason: reason, stage_updated_at: nowIso }, what: 'close the opportunity', mustMatch: true });
  writes.push(ev(opp, 'package_skipped', { by, reason }));
  writes.push(ev(opp, 'stage_changed', { from: opp.stage, to: 'closed', by, reason, via: 'package_skipped' }));
  writes.push(...answerRequests(db, opp, 'skip', nowIso));
  return { ok: true, problems: [], writes };
}

/**
 * approve_each: one item. When this decision is the last one pending, the plan also finishes the package: approved_at
 * + package_approved when anything was approved, or the skip writes when every item was skipped.
 */
export function planDecideItem(db: Db, vx: V2Index, oppId: number, item: { kind: ItemKind; id: number }, decision: 'approve' | 'skip', nowIso: string, by = OWNER_BY): Plan {
  const opp = vx.oppById.get(oppId);
  if (!opp) return fail('This opportunity no longer exists.');
  if (opp.stage !== 'awaiting_approval' || opp.approved_at) return fail('This package is not waiting for approval any more.');
  const pkg = resolvePackage(db, vx, opp);
  const items = packageItems(pkg);
  const target = items.find((i) => i.kind === item.kind && i.id === item.id);
  if (!target) return fail('That item is not part of this package.');
  if (!target.pending) return fail('That item was already decided.');
  const writes = decision === 'approve' ? approveItemWrites(item.kind, item.id, pkg) : skipItemWrites(item.kind, item.id, pkg);
  if (!writes.length) return fail('That item cannot be changed now.');
  const rest = items.filter((i) => i !== target);
  if (rest.every((i) => !i.pending)) {
    const anyApproved = decision === 'approve' || rest.some((i) => i.approved);
    if (anyApproved) {
      writes.push(approvedAtWrite(opp, nowIso));
      writes.push(ev(opp, 'package_approved', { by, mode: 'approve_each', items: itemsSummary(pkg) }));
      writes.push(...answerRequests(db, opp, 'approve', nowIso));
    } else {
      const reason = 'skipped by owner (every item skipped)';
      writes.push({ table: 'opportunities', kind: 'update', key: { id: opp.id }, values: { stage: 'closed', closed_reason: reason, stage_updated_at: nowIso }, what: 'close the opportunity', mustMatch: true });
      writes.push(ev(opp, 'package_skipped', { by, reason, mode: 'approve_each' }));
      writes.push(ev(opp, 'stage_changed', { from: opp.stage, to: 'closed', by, reason, via: 'package_skipped' }));
      writes.push(...answerRequests(db, opp, 'skip', nowIso));
    }
  }
  return { ok: true, problems: [], writes };
}

export interface RunResult { ok: boolean; done: Write[]; failed: { write: Write; error: string } | null; changed: { table: TableName; rows: Record<string, unknown>[] }[] }

/** Runs a plan in order. A required write that fails (or matches nothing when it must) stops the run. */
export async function runPlan(adapter: DataAdapter, plan: Plan): Promise<RunResult> {
  const done: Write[] = [];
  const changed: RunResult['changed'] = [];
  for (const w of plan.writes) {
    try {
      const rows = w.kind === 'update'
        ? await adapter.update(w.table, w.key ?? {}, w.values as never)
        : await adapter.insert(w.table, (w.rows ?? []) as never);
      if (w.kind === 'update' && w.mustMatch && rows.length === 0) {
        const error = `Could not ${w.what}: it changed since this page loaded.`;
        if (!w.optional) return { ok: false, done, failed: { write: w, error }, changed };
      }
      changed.push({ table: w.table, rows: rows as unknown as Record<string, unknown>[] });
      done.push(w);
    } catch (e) {
      const error = e instanceof Error ? e.message : String(e);
      if (!w.optional) return { ok: false, done, failed: { write: w, error: `Could not ${w.what}: ${error}` }, changed };
    }
  }
  return { ok: true, done, failed: null, changed };
}

// ------------------------------------------------------------------ the preview: what happens if you approve

export interface ResumeReview { row: ResumeVersion; changes: string[]; present: string[]; missing: string[]; checksOk: boolean | null; issues: string[] }
export interface ApplicationReview { row: Application; total: number; answered: number; written: number; issues: string[]; checksOk: boolean | null }
export interface EmailReview { row: Outreach; contact: Contact | null; recipient: RecipientCheck; checksOk: boolean; issues: string[] }
export interface LinkedInReview { row: Outreach; contact: Contact | null; checksOk: boolean; issues: string[] }
export interface Review {
  pkg: ResolvedPackage;
  resume: ResumeReview | null;
  application: ApplicationReview | null;
  emails: EmailReview[];
  linkedin: LinkedInReview[];
  /** Every failed check, in plain words. Approving anyway needs a second click. */
  issues: string[];
  /** What happens after approval, in plain words (reads the live switches). */
  outcome: string[];
}

export interface FormField { label: string; name: string; type: string; required: boolean; answer: string; fact_ids: string[]; source: string; options: string[] }

/** Free-text answers the agent wrote (task "answer", fact ids cited), as opposed to answers.yaml or the owner. */
export function isAgentWritten(source: string): boolean {
  return /^(llm|ai)\b/i.test(source.trim());
}

export function formFields(raw: unknown): FormField[] {
  return asArray(raw).filter(isRecord).map((f, i) => ({
    label: toText(f.label) || toText(f.name) || `Field ${i + 1}`,
    name: toText(f.name) || `field_${i}`,
    type: toText(f.type) || 'text',
    required: f.required === true,
    answer: typeof f.answer === 'string' ? f.answer : toText(f.answer),
    fact_ids: asStringArray(f.fact_ids),
    source: toText(f.source),
    options: asStringArray(f.options),
  }));
}

/** resume_versions.checks: {"facts":{"ok","unsupported"},"numbers_ok","keywords":{"present","missing"},"pages","ok"} */
export function resumeChecks(r: ResumeVersion) {
  const c = isRecord(r.checks) ? r.checks : {};
  const facts = isRecord(c.facts) ? c.facts : {};
  const kw = isRecord(c.keywords) ? c.keywords : {};
  const unsupported = asStringArray(facts.unsupported);
  const pages = num(c.pages);
  const factsOk = facts.ok === undefined ? null : facts.ok === true && unsupported.length === 0;
  const numbersOk = typeof c.numbers_ok === 'boolean' ? c.numbers_ok : null;
  const present = asStringArray(kw.present);
  const missing = asStringArray(kw.missing);
  const any = Object.keys(c).length > 0;
  const ok = !any ? null : c.ok !== false && factsOk !== false && numbersOk !== false && (pages === null || pages <= 1);
  return { any, ok, factsOk, unsupported, numbersOk, pages, present, missing };
}

/** applications.checks, read defensively: {"ok", "facts":{"ok","unsupported"}, "unknown_required":[…], "notes":[…]} */
export function applicationChecks(a: Application) {
  const c = isRecord(a.checks) ? a.checks : {};
  const facts = isRecord(c.facts) ? c.facts : {};
  const unsupported = asStringArray(facts.unsupported);
  const unknownRequired = asStringArray(c.unknown_required ?? c.missing_required ?? c.required_missing);
  const notes = asStringArray(c.notes);
  const any = Object.keys(c).length > 0;
  const ok = !any ? null : c.ok !== false && facts.ok !== false && unsupported.length === 0 && unknownRequired.length === 0;
  return { any, ok, unsupported, unknownRequired, notes };
}

export function reviewPackage(db: Db, vx: V2Index, opp: Opportunity): Review {
  const pkg = resolvePackage(db, vx, opp);
  const sw = agentSettings(db.settings[0]).switches;
  const inbound = inboundAddresses(db);
  const contactOf = (id: number | null) => (id !== null ? db.contacts.find((c) => c.id === id) ?? null : null);
  const issues: string[] = [];

  let resume: ResumeReview | null = null;
  if (pkg.resume) {
    const rc = resumeChecks(pkg.resume);
    const ri: string[] = [];
    if (rc.factsOk === false) ri.push(`Resume: ${rc.unsupported.length || 'some'} line${rc.unsupported.length === 1 ? '' : 's'} not backed by your facts`);
    if (rc.numbersOk === false) ri.push('Resume: a number does not match your facts');
    if (rc.pages !== null && rc.pages > 1) ri.push(`Resume: ${rc.pages} pages (one is the goal)`);
    if (!rc.any) ri.push('Resume: not checked yet');
    resume = { row: pkg.resume, changes: asStringArray(pkg.resume.changes), present: rc.present, missing: rc.missing, checksOk: rc.ok, issues: ri };
    issues.push(...ri);
  }

  let application: ApplicationReview | null = null;
  if (pkg.application) {
    const a = pkg.application;
    const fields = formFields(a.fields);
    const ac = applicationChecks(a);
    const ai: string[] = [];
    const empty = fields.filter((f) => f.required && !f.answer.trim());
    if (empty.length) ai.push(`Application: ${empty.length} required field${empty.length === 1 ? '' : 's'} empty (${empty.map((f) => f.label).join(', ')})`);
    if (ac.unknownRequired.length) ai.push(`Application: the agent could not answer ${ac.unknownRequired.join(', ')}`);
    if (ac.unsupported.length) ai.push(`Application: ${ac.unsupported.length} answer${ac.unsupported.length === 1 ? '' : 's'} not backed by your facts`);
    if (ac.ok === false && ai.length === 0) ai.push('Application: the checks did not pass');
    application = {
      row: a, total: fields.length, answered: fields.filter((f) => f.answer.trim()).length,
      written: fields.filter((f) => isAgentWritten(f.source)).length, issues: ai, checksOk: ac.ok,
    };
    issues.push(...ai);
  }

  const emails: EmailReview[] = pkg.emails.map((o) => {
    const contact = contactOf(o.contact_id);
    const ch = readOutreachChecks(o);
    const recipient = o.channel === 'email' ? recipientCheck(db, o, inbound) : { ok: false, reason: `${label(o.channel)}: you send this yourself`, status: 'none' as const };
    const ei: string[] = [];
    const who = contact?.name ?? o.to_email ?? `message #${o.id}`;
    if (ch.unsupported.length) ei.push(`Email to ${who}: claims about you with no fact (${ch.unsupported.join('; ')})`);
    if (ch.unsourced.length) ei.push(`Email to ${who}: claims about them with no source (${ch.unsourced.join('; ')})`);
    if (!ch.present) ei.push(`Email to ${who}: not checked yet`);
    else if (!ch.allOk && !ch.unsupported.length && !ch.unsourced.length) ei.push(`Email to ${who}: the checks did not pass`);
    if (o.channel === 'email' && !recipient.ok) ei.push(`Email to ${who} will not be sent: ${recipient.reason}`);
    issues.push(...ei);
    return { row: o, contact, recipient, checksOk: ch.allOk, issues: ei };
  });
  const linkedin: LinkedInReview[] = pkg.linkedin.map((o) => {
    const ch = readOutreachChecks(o);
    const contact = contactOf(o.contact_id);
    const li: string[] = [];
    if (ch.present && !ch.allOk) li.push(`LinkedIn message to ${contact?.name ?? `#${o.id}`}: the checks did not pass`);
    issues.push(...li);
    return { row: o, contact, checksOk: ch.allOk, issues: li };
  });

  const outcome: string[] = [];
  if (pkg.application) {
    const m = submitMode(sw);
    outcome.push(sw.submit_enabled
      ? 'The agent submits the application on its next cycle.'
      : `The agent fills in the application and takes a screenshot, but does not submit it (${m.label.toLowerCase()}: real submissions are off in Settings).`);
  }
  const sendable = emails.filter((e) => e.row.channel === 'email' && e.recipient.ok);
  const refused = emails.filter((e) => e.row.channel === 'email' && !e.recipient.ok);
  const manual = emails.filter((e) => e.row.channel !== 'email');
  if (sendable.length) {
    const one = sendable.length === 1;
    const n = `${sendable.length} email${one ? '' : 's'}`;
    const mode = sendingMode(sw);
    outcome.push(!sw.send_enabled ? `${n} will wait: sending is off in Settings, so nothing leaves.`
      : sw.send_to_self ? `${n} ${one ? 'goes' : 'go'} to your own inbox first, marked [TEST] (${mode.label.toLowerCase()}).`
        : `${n} ${one ? 'goes' : 'go'} to the recipient${one ? '' : 's'}, within your daily limit and outside quiet hours.`);
  }
  if (refused.length) outcome.push(`${refused.length} email${refused.length === 1 ? '' : 's'} will not be sent: the address is not verified.`);
  if (manual.length) outcome.push(`${manual.length} message${manual.length === 1 ? '' : 's'} (${[...new Set(manual.map((e) => label(e.row.channel)))].join(', ')}) you send yourself.`);
  if (pkg.linkedin.length) outcome.push(`${pkg.linkedin.length} LinkedIn message${pkg.linkedin.length === 1 ? '' : 's'} for you to paste. Nothing is ever sent to LinkedIn.`);
  outcome.push('Follow-ups always ask you first.');
  return { pkg, resume, application, emails, linkedin, issues, outcome };
}
