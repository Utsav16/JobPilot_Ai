// Next up: everything that waits for the owner, ranked by urgency (CONTRACTS §18). The page shows the first five as
// cards and lists the rest. Pure function of (db, now), so the order is testable.
import type { Index } from './derive';
import { CLOSED_STAGES, type V2Index } from './opportunities';
import { isRecord, toText } from './safe';
import { dayKey, parseTime } from './time';
import type { Application, Db, Message, Notification, Opportunity, Outreach } from './types';

export type NextKind = 'interview' | 'reply' | 'needs_human' | 'stuck' | 'approve' | 'dry_run' | 'followup' | 'suspicious' | 'question';

export const KIND_INFO: Record<NextKind, { title: string; rank: number; icon: string }> = {
  interview: { title: 'Interview to schedule', rank: 900, icon: '◆' },
  reply: { title: 'Reply to answer', rank: 800, icon: '↩' },
  needs_human: { title: 'The agent needs your help', rank: 700, icon: '!' },
  stuck: { title: 'The agent is stuck', rank: 650, icon: '!' },
  approve: { title: 'Package to approve', rank: 600, icon: '✓' },
  dry_run: { title: 'Check a filled form (dry run)', rank: 500, icon: '◎' },
  followup: { title: 'Follow-up to approve', rank: 450, icon: '→' },
  suspicious: { title: 'Is this job real?', rank: 400, icon: '?' },
  question: { title: 'Worth pursuing?', rank: 300, icon: '?' },
};

export interface NextItem {
  key: string;
  kind: NextKind;
  rank: number;
  /** Waiting since (ISO). */
  at: string;
  oppId: number | null;
  companyId: number | null;
  message?: Message;
  draft?: Outreach | null;
  outreach?: Outreach;
  application?: Application;
  notification?: Notification;
  overdue?: boolean;
}

const REPLY_CLASSES = ['interested', 'referral', 'not_now', 'other', 'recruiter', 'assessment', 'offer'];
const INTERVIEW_CLASSES = ['interview_invite', 'scheduling'];
const QUESTION_KINDS = ['qualify', 'question', 'gray_zone'];

/** An open gray-zone question in the dashboard (channel 'dashboard', status 'sent'; Telegram rows are the runtime's). */
export function isQuestion(n: Notification): boolean {
  if (n.channel !== 'dashboard' || !['pending', 'sent'].includes(n.status)) return false;
  const p = isRecord(n.payload) ? n.payload : {};
  return QUESTION_KINDS.includes(String(p.kind ?? '')) || (typeof p.question === 'string' && p.question.trim() !== '');
}

/** The owner's alerts from the agent (not approvals or questions), still open. */
export function openAlerts(db: Db): Notification[] {
  return db.notifications
    .filter((n) => n.channel === 'dashboard' && n.type === 'alert' && ['pending', 'sent'].includes(n.status) && !isQuestion(n))
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
}

function companyOfMessage(m: Message, ix: Index): number | null {
  return m.company_id ?? (m.outreach_id ? ix.outreachById.get(m.outreach_id)?.company_id ?? null : null);
}

/** Has the owner dealt with this inbound email (a later message approved/sent, or a later interview/offer/close)? */
export function answered(m: Message, cid: number | null, ix: Index): boolean {
  const t = m.received_at ?? m.created_at;
  if (cid === null) return false;
  const outreach = ix.outreachByCompany.get(cid) ?? [];
  const events = ix.eventsByCompany.get(cid) ?? [];
  return outreach.some((o) => (o.status === 'sent' || o.status === 'approved') && (o.sent_at ?? o.updated_at ?? o.created_at) > t)
    || events.some((e) => ['interview', 'offer', 'rejected', 'closed'].includes(e.type) && e.created_at > t
      && (e.type !== 'interview' || parseTime(isRecord(e.payload) ? e.payload.at : null) !== null || !INTERVIEW_CLASSES.includes(m.classification ?? '')));
}

function draftReplyFor(m: Message, cid: number | null, ix: Index): Outreach | null {
  if (cid === null) return null;
  const t = m.received_at ?? m.created_at;
  return (ix.outreachByCompany.get(cid) ?? []).find((o) => o.status === 'draft' && ['reply', 'thankyou', 'closeout'].includes(o.kind) && o.created_at >= t) ?? null;
}

function oppFor(vx: V2Index, jobId: number | null | undefined, companyId: number | null): Opportunity | null {
  if (jobId !== null && jobId !== undefined) {
    const o = vx.oppByJob.get(jobId);
    if (o) return o;
  }
  if (companyId === null) return null;
  const list = (vx.oppsByCompany.get(companyId) ?? []).filter((o) => !CLOSED_STAGES.includes(o.stage));
  return list.sort((a, b) => b.priority - a.priority)[0] ?? null;
}

const CAPTCHA_RE = /captcha|log ?in|sign ?in|password|unknown (required )?field|required field|verification code|two-factor|2fa/i;

/** Opportunities where the owner already acted and the agent has not picked it up yet (an owner task is waiting). */
export function ownerActed(db: Db): Set<number> {
  const out = new Set<number>();
  for (const t of db.tasks) {
    if ((t.status === 'queued' || t.status === 'running') && t.opportunity_id !== null && isRecord(t.payload) && t.payload.by === 'owner') out.add(t.opportunity_id);
  }
  return out;
}

export function nextUp(db: Db, ix: Index, vx: V2Index, now: Date, tz: string): NextItem[] {
  const items: NextItem[] = [];
  const add = (kind: NextKind, it: Omit<NextItem, 'kind' | 'rank'>, bump = 0) => items.push({ ...it, kind, rank: KIND_INFO[kind].rank + bump });
  const acted = ownerActed(db);

  // Inbound email: interviews to schedule and replies to answer.
  for (const m of db.messages) {
    if (m.direction !== 'in' || m.handled) continue;
    const cls = m.classification ?? '';
    const isInterview = INTERVIEW_CLASSES.includes(cls);
    if (!isInterview && !(REPLY_CLASSES.includes(cls) || m.classification === null)) continue;
    const cid = companyOfMessage(m, ix);
    if (answered(m, cid, ix)) continue;
    const opp = oppFor(vx, m.job_id ?? (m.outreach_id ? ix.outreachById.get(m.outreach_id)?.job_id : null), cid);
    if (opp && CLOSED_STAGES.includes(opp.stage)) continue;
    add(isInterview ? 'interview' : 'reply', {
      key: `msg:${m.id}`, at: m.received_at ?? m.created_at, oppId: opp?.id ?? null, companyId: cid, message: m, draft: draftReplyFor(m, cid, ix),
    });
  }

  // Applications that stopped for the owner: a CAPTCHA, a login wall, an unknown field, or a dry run to look at.
  const appOpps = new Set<number>();
  for (const a of db.applications) {
    if (a.status !== 'needs_human') continue;
    const opp = (a.opportunity_id !== null ? vx.oppById.get(a.opportunity_id) : null) ?? vx.oppByJob.get(a.job_id) ?? null;
    if (opp && CLOSED_STAGES.includes(opp.stage)) continue;
    if (opp) appOpps.add(opp.id);
    const dry = /^dry run/i.test(a.error ?? '');
    add(dry ? 'dry_run' : 'needs_human', { key: `app:${a.id}`, at: a.updated_at ?? a.created_at, oppId: opp?.id ?? null, companyId: opp?.company_id ?? null, application: a });
  }

  for (const o of db.opportunities) {
    if (o.stage === 'awaiting_approval' && !o.approved_at) {
      add('approve', { key: `opp:${o.id}:approve`, at: o.stage_updated_at ?? o.updated_at, oppId: o.id, companyId: o.company_id });
    }
    if (o.stage === 'blocked' && !appOpps.has(o.id) && !acted.has(o.id)) {
      const v = vx.verificationByJob.get(o.job_id);
      const reason = o.blocked_reason ?? '';
      // The runtime parks gray-zone jobs as blocked with "question: pursue this job? …" (agent/handlers.py qualify).
      if (/^question:/i.test(reason)) {
        add('question', { key: `opp:${o.id}:question`, at: o.stage_updated_at ?? o.updated_at, oppId: o.id, companyId: o.company_id });
        continue;
      }
      const suspicious = v?.verdict === 'suspicious' || /^suspicious|scam|not sure it is real/i.test(reason);
      add(suspicious ? 'suspicious' : CAPTCHA_RE.test(reason) ? 'needs_human' : 'stuck', {
        key: `opp:${o.id}:blocked`, at: o.stage_updated_at ?? o.updated_at, oppId: o.id, companyId: o.company_id,
      });
    }
  }

  // Follow-ups always need the owner (CONTRACTS §11): drafts due today or overdue.
  const today = dayKey(now, tz);
  for (const o of db.outreach) {
    if (o.status !== 'draft' || (o.kind !== 'followup1' && o.kind !== 'followup2')) continue;
    const due = o.scheduled_for ? dayKey(o.scheduled_for, tz) : today;
    if (due > today) continue;
    const opp = oppFor(vx, o.job_id, o.company_id);
    if (opp && CLOSED_STAGES.includes(opp.stage)) continue;
    add('followup', { key: `out:${o.id}`, at: o.scheduled_for ?? o.created_at, oppId: opp?.id ?? null, companyId: o.company_id, outreach: o, overdue: due < today }, due < today ? 20 : 0);
  }

  // Gray-zone questions ("worth pursuing?") the agent asked.
  const asked = new Set<number>();
  for (const n of db.notifications) {
    if (!isQuestion(n)) continue;
    const opp = n.opportunity_id !== null ? vx.oppById.get(n.opportunity_id) ?? null : null;
    if (opp && (CLOSED_STAGES.includes(opp.stage) || !['discovered', 'verified', 'qualified', 'blocked'].includes(opp.stage))) continue;
    if (opp) {
      if (asked.has(opp.id) || acted.has(opp.id)) continue;
      asked.add(opp.id);
    }
    add('question', { key: `ntf:${n.id}`, at: n.created_at, oppId: opp?.id ?? null, companyId: opp?.company_id ?? null, notification: n });
  }
  const answeredOpps = new Set(db.notifications.filter((n) => n.status === 'answered' && n.opportunity_id !== null).map((n) => n.opportunity_id as number));
  for (const o of db.opportunities) {
    if (asked.has(o.id) || acted.has(o.id) || answeredOpps.has(o.id) || o.stage !== 'verified' || !/^(ask|owner|question)/i.test(toText(o.next_action))) continue;
    add('question', { key: `opp:${o.id}:question`, at: o.stage_updated_at ?? o.updated_at, oppId: o.id, companyId: o.company_id });
  }

  return items.sort((a, b) => b.rank - a.rank || a.at.localeCompare(b.at) || a.key.localeCompare(b.key));
}

/** The most urgent thing waiting for the owner, per opportunity (for "Needs you" on the board). */
export function needsByOpp(items: NextItem[]): Map<number, string> {
  const m = new Map<number, string>();
  for (const it of items) if (it.oppId !== null && !m.has(it.oppId)) m.set(it.oppId, KIND_INFO[it.kind].title);
  return m;
}

/** Approved emails that have not gone out yet (the agent sends them on its next cycle). */
export function approvedWaiting(db: Db): Outreach[] {
  return db.outreach.filter((o) => o.status === 'approved' && o.channel === 'email');
}
