// Client-side write rules, shared by both adapters. They mirror CONTRACTS §7 + §11 ("actions the dashboard may
// perform") and the database's own guard triggers (outreach_guard, applications_guard, opportunities_guard), so a
// mistake in a view fails here, before any request is made. The database (RLS + triggers) enforces the same rules in
// live mode. Keys are tightened where the state machine needs it, so a stale screen can never approve, edit or skip a
// row that has already moved on.
import type { Where } from './adapter';
import { isRecord, safeUrl } from './safe';
import { AUTONOMY, NOTIFY_RESPONSE, type TableName } from './types';

export class GuardError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'GuardError';
  }
}

const UPDATABLE: Partial<Record<TableName, readonly string[]>> = {
  matches: ['decided', 'decided_at'],
  jobs: ['status'],
  artifacts: ['status', 'repo_url'],
  outreach: ['subject', 'body', 'status'],
  settings: ['daily_send_cap', 'quiet_hours', 'scoring_weights', 'preferences', 'autonomy', 'agent_enabled', 'caps'],
  // v2
  opportunities: ['stage', 'stage_updated_at', 'closed_reason', 'blocked_reason', 'approved_at'],
  applications: ['status', 'fields', 'cover_letter'],
  resume_versions: ['status'],
  notifications: ['status', 'response', 'responded_at'],
};

/** v1 owner events (§7) plus the v2 records of owner acts (§11, §19). */
export const DASHBOARD_EVENT_TYPES = ['note', 'interview', 'offer', 'rejected', 'closed'] as const;
export type DashboardEventType = (typeof DASHBOARD_EVENT_TYPES)[number];
export const OWNER_EVENT_TYPES = [...DASHBOARD_EVENT_TYPES, 'package_approved', 'package_skipped', 'stage_changed', 'owner_answered',
  'agent_started', 'agent_stopped'] as const;

const JOB_TARGETS = ['pursuing', 'skipped', 'applied', 'closed'];
const ARTIFACT_TARGETS = ['chosen', 'built', 'dropped'];
const OUTREACH_TARGETS = ['approved', 'skipped'];
/** opportunities_guard: the owner may move an opportunity only to these stages; the agent moves everything else. */
export const OWNER_STAGES = ['interviewing', 'offer', 'rejected', 'closed', 'blocked'];
/** applications_guard: only the agent sets these. */
const AGENT_APPLICATION_STATUSES = ['submitting', 'submitted', 'failed', 'needs_human', 'prepared'];
/** Owner tasks (§11): things the owner asks the agent to do. Safety lives in row statuses, never in tasks. */
export const OWNER_TASK_TYPES = ['verify', 'qualify', 'research', 'find_people', 'prepare', 'apply', 'send', 'inbox', 'followups', 'reflect'];
const SWITCHES = ['send_enabled', 'send_to_self', 'submit_enabled'];

function isIso(v: unknown): boolean {
  return typeof v === 'string' && Number.isFinite(Date.parse(v));
}

function text(v: unknown, max: number, what: string): void {
  if (v !== null && (typeof v !== 'string' || v.length > max)) throw new GuardError(`${what} must be text under ${max} characters.`);
}

/**
 * Validates an update and returns the key to use, tightened where the state machine needs it:
 * editing or approving outreach only matches rows still in `draft`; skipping only matches `draft`/`approved`;
 * approving a package only matches an opportunity still awaiting approval and not yet approved; and so on.
 */
export function guardUpdate(table: TableName, key: Where, values: Record<string, unknown>): Where {
  const allowed = UPDATABLE[table];
  if (!allowed) throw new GuardError(`The dashboard cannot change ${table}.`);
  const cols = Object.keys(values);
  if (cols.length === 0) throw new GuardError('Nothing to update.');
  const extra = cols.filter((c) => !allowed.includes(c));
  if (extra.length) throw new GuardError(`The dashboard cannot change ${table}.${extra.join(', ')}.`);
  if (Object.keys(key).length === 0) throw new GuardError('Refusing an update without a key.');
  const k: Where = { ...key };

  if (table === 'matches') {
    if ('decided' in values && !['pursue', 'skip'].includes(values.decided as string)) throw new GuardError('matches.decided must be pursue or skip.');
  }
  if (table === 'jobs') {
    if (!JOB_TARGETS.includes(values.status as string)) throw new GuardError(`jobs.status can only be set to ${JOB_TARGETS.join(', ')}.`);
  }
  if (table === 'artifacts') {
    if ('status' in values && !ARTIFACT_TARGETS.includes(values.status as string)) throw new GuardError(`artifacts.status can only be set to ${ARTIFACT_TARGETS.join(', ')}.`);
    if ('repo_url' in values && values.repo_url !== null && !safeUrl(values.repo_url)) throw new GuardError('The repo URL must start with http:// or https://.');
  }
  if (table === 'outreach') {
    const status = values.status as string | undefined;
    if (status === 'sent' || status === 'failed') throw new GuardError(`status ${status} can only be set by the sender.`);
    if (status !== undefined && !OUTREACH_TARGETS.includes(status)) throw new GuardError(`outreach.status can only be set to ${OUTREACH_TARGETS.join(' or ')}.`);
    const editsText = 'subject' in values || 'body' in values;
    if ('body' in values && (typeof values.body !== 'string' || !values.body.trim())) throw new GuardError('The email body cannot be empty.');
    if ('subject' in values && values.subject !== null && typeof values.subject !== 'string') throw new GuardError('The subject must be text.');
    if (editsText && status !== undefined) throw new GuardError('Save the text first, then approve.');
    if (editsText || status === 'approved') k.status = 'draft';
    else if (status === 'skipped') k.status = ['in', ['draft', 'approved']];
  }
  if (table === 'settings') {
    if ('autonomy' in values && !(AUTONOMY as readonly string[]).includes(values.autonomy as string)) throw new GuardError(`autonomy must be one of ${AUTONOMY.join(', ')}.`);
    if ('agent_enabled' in values && typeof values.agent_enabled !== 'boolean') throw new GuardError('agent_enabled must be true or false.');
    if ('daily_send_cap' in values) {
      const n = values.daily_send_cap;
      if (typeof n !== 'number' || !Number.isInteger(n) || n < 0 || n > 50) throw new GuardError('daily_send_cap must be a whole number from 0 to 50.');
    }
    if ('caps' in values) {
      const caps = values.caps;
      if (!isRecord(caps)) throw new GuardError('caps must be an object.');
      for (const [ck, cv] of Object.entries(caps)) {
        if (SWITCHES.includes(ck)) {
          if (typeof cv !== 'boolean') throw new GuardError(`caps.${ck} must be true or false.`);
        } else if (typeof cv === 'number') {
          if (!Number.isFinite(cv) || cv < 0 || cv > 1000) throw new GuardError(`caps.${ck} must be a number from 0 to 1000.`);
        }
      }
    }
  }
  if (table === 'opportunities') {
    if ('stage' in values) {
      if (!OWNER_STAGES.includes(values.stage as string)) {
        throw new GuardError(`stage ${String(values.stage)} is set by the agent; approve the package instead. You can move an opportunity to ${OWNER_STAGES.join(', ')}.`);
      }
      if ('approved_at' in values) throw new GuardError('Approve the package and change the stage separately.');
    }
    if ('stage_updated_at' in values && !isIso(values.stage_updated_at)) throw new GuardError('stage_updated_at must be a timestamp.');
    if ('closed_reason' in values) text(values.closed_reason, 500, 'The reason');
    if ('blocked_reason' in values) text(values.blocked_reason, 500, 'The reason');
    if ('approved_at' in values) {
      if (!isIso(values.approved_at)) throw new GuardError('approved_at must be a timestamp.');
      // One approval per package, and only for a package that is waiting for the owner.
      k.stage = 'awaiting_approval';
      k.approved_at = ['is', null];
    }
  }
  if (table === 'applications') {
    const status = values.status as string | undefined;
    const edits = 'fields' in values || 'cover_letter' in values;
    if (status !== undefined && AGENT_APPLICATION_STATUSES.includes(status)) throw new GuardError(`status ${status} can only be set by the agent.`);
    if (status !== undefined && status !== 'approved' && status !== 'withdrawn') throw new GuardError('applications.status can only be set to approved or withdrawn.');
    if (edits && status !== undefined) throw new GuardError('Save the answers first, then approve.');
    if ('fields' in values) {
      const f = values.fields;
      if (!Array.isArray(f) || !f.every(isRecord)) throw new GuardError('fields must be a list of form fields.');
      for (const x of f) text(x.answer ?? null, 10000, 'An answer');
    }
    if ('cover_letter' in values) text(values.cover_letter, 20000, 'The cover letter');
    if (edits) k.status = 'prepared';
    else if (status === 'approved') k.status = ['in', ['prepared', 'needs_human']]; // needs_human: approve again to retry after a CAPTCHA
    else if (status === 'withdrawn') k.status = ['in', ['prepared', 'approved', 'needs_human', 'failed']];
  }
  if (table === 'resume_versions') {
    const status = values.status as string;
    if (status !== 'approved' && status !== 'rejected') throw new GuardError('resume_versions.status can only be set to approved or rejected.');
    k.status = status === 'approved' ? 'draft' : ['in', ['draft', 'approved']];
  }
  if (table === 'notifications') {
    if ('status' in values && values.status !== 'answered') throw new GuardError('The dashboard can only mark a notification answered.');
    if ('response' in values && values.response !== null && !(NOTIFY_RESPONSE as readonly string[]).includes(values.response as string)) {
      throw new GuardError(`response must be one of ${NOTIFY_RESPONSE.join(', ')}.`);
    }
    if ('responded_at' in values && !isIso(values.responded_at)) throw new GuardError('responded_at must be a timestamp.');
    // Open dashboard notifications are 'sent' (or 'pending'); Telegram and email rows belong to the runtime.
    k.status = ['in', ['pending', 'sent']];
    k.channel = 'dashboard';
  }
  return k;
}

export function guardInsert(table: TableName, rows: Record<string, unknown>[], existingCount = 0): void {
  if (rows.length === 0) throw new GuardError('Nothing to insert.');
  if (table === 'events') {
    for (const r of rows) {
      if (!(OWNER_EVENT_TYPES as readonly string[]).includes(r.type as string)) {
        throw new GuardError(`The dashboard can only log ${OWNER_EVENT_TYPES.join(', ')} events.`);
      }
      const extra = Object.keys(r).filter((c) => !['company_id', 'job_id', 'type', 'payload'].includes(c));
      if (extra.length) throw new GuardError(`Unexpected event columns: ${extra.join(', ')}.`);
    }
    return;
  }
  if (table === 'tasks') {
    for (const r of rows) {
      if (!OWNER_TASK_TYPES.includes(r.type as string)) throw new GuardError(`The dashboard cannot queue a ${String(r.type)} task.`);
      const extra = Object.keys(r).filter((c) => !['type', 'opportunity_id', 'payload', 'priority', 'run_after'].includes(c));
      if (extra.length) throw new GuardError(`Unexpected task columns: ${extra.join(', ')}.`);
      if (!isRecord(r.payload) || r.payload.by !== 'owner') throw new GuardError('Owner tasks carry payload.by = "owner".');
      if ('priority' in r && (typeof r.priority !== 'number' || !Number.isInteger(r.priority) || r.priority < 0 || r.priority > 100)) {
        throw new GuardError('Task priority must be a whole number from 0 to 100.');
      }
      if ('run_after' in r && !isIso(r.run_after)) throw new GuardError('run_after must be a timestamp.');
    }
    return;
  }
  if (table === 'settings') {
    if (existingCount > 0 || rows.length !== 1) throw new GuardError('A settings row already exists; update it instead.');
    const extra = Object.keys(rows[0]).filter((c) => !UPDATABLE.settings!.includes(c));
    if (extra.length) throw new GuardError(`Unexpected settings columns: ${extra.join(', ')}.`);
    guardUpdate('settings', { owner_id: 'new' }, rows[0]); // same value checks as an update
    return;
  }
  throw new GuardError(`The dashboard cannot add rows to ${table}.`);
}
