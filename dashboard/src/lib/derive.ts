// Derived state for the views: pipeline stage per company, the approval queue, replies that need action,
// follow-ups that are due, strong matches and the daily digest. Pure functions of (db, now) so they are testable.
import type { Artifact, Brief, Company, Contact, Db, EventRow, Job, Match, Message, Outreach } from './types';
import { effectiveSettings, type Effective } from './settings';
import { isSendable, planSend } from './sender';
import { dayKey, parseTime } from './time';
import { fmtDay } from './time';
import { label, num } from './safe';

export const STAGES = ['found', 'shortlisted', 'pursuing', 'contacted', 'replied', 'interview', 'offer', 'closed'] as const;
export type Stage = (typeof STAGES)[number];
export const STAGE_LABEL: Record<Stage, string> = {
  found: 'Found', shortlisted: 'Shortlisted', pursuing: 'Pursuing', contacted: 'Contacted', replied: 'Replied',
  interview: 'Interview', offer: 'Offer', closed: 'Closed',
};
/** Funnel order (closed is an exit, not a stage you reach). */
export const FUNNEL_STAGES: Stage[] = ['found', 'shortlisted', 'pursuing', 'contacted', 'replied', 'interview', 'offer'];
export const BOARD_COLUMNS: { id: string; label: string; stages: Stage[] }[] = [
  { id: 'found', label: 'Found', stages: ['found'] },
  { id: 'shortlisted', label: 'Shortlisted', stages: ['shortlisted'] },
  { id: 'pursuing', label: 'Pursuing', stages: ['pursuing'] },
  { id: 'contacted', label: 'Contacted', stages: ['contacted'] },
  { id: 'replied', label: 'Replied', stages: ['replied'] },
  { id: 'interview', label: 'Interview', stages: ['interview'] },
  { id: 'end', label: 'Offer / Closed', stages: ['offer', 'closed'] },
];

export interface Index {
  companies: Map<number, Company>;
  jobById: Map<number, Job>;
  jobsByCompany: Map<number, Job[]>;
  matchByJob: Map<number, Match>;
  outreachById: Map<number, Outreach>;
  outreachByCompany: Map<number, Outreach[]>;
  messagesByCompany: Map<number, Message[]>;
  eventsByCompany: Map<number, EventRow[]>;
  artifactsByCompany: Map<number, Artifact[]>;
  contactsByCompany: Map<number, Contact[]>;
  contactById: Map<number, Contact>;
  briefsByCompany: Map<number, Brief[]>;
}

function group<T>(rows: T[], key: (r: T) => number | null | undefined): Map<number, T[]> {
  const m = new Map<number, T[]>();
  for (const r of rows) {
    const k = key(r);
    if (k === null || k === undefined) continue;
    const list = m.get(k);
    if (list) list.push(r);
    else m.set(k, [r]);
  }
  return m;
}

function byTime<T>(get: (r: T) => string | null | undefined): (a: T, b: T) => number {
  return (a, b) => (get(a) ?? '').localeCompare(get(b) ?? '');
}

export function buildIndex(db: Db): Index {
  const jobById = new Map(db.jobs.map((j) => [j.id, j]));
  const messagesByCompany = group(db.messages, (m) => m.company_id ?? (m.outreach_id ? db.outreach.find((o) => o.id === m.outreach_id)?.company_id : null));
  for (const list of messagesByCompany.values()) list.sort(byTime((m: Message) => m.received_at ?? m.created_at));
  const eventsByCompany = group(db.events, (e) => e.company_id);
  for (const list of eventsByCompany.values()) list.sort(byTime((e: EventRow) => e.created_at));
  const outreachByCompany = group(db.outreach, (o) => o.company_id);
  for (const list of outreachByCompany.values()) list.sort(byTime((o: Outreach) => o.created_at));
  const briefsByCompany = group(db.briefs, (b) => b.company_id);
  for (const list of briefsByCompany.values()) list.sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? ''));
  return {
    companies: new Map(db.companies.map((c) => [c.id, c])),
    jobById,
    jobsByCompany: group(db.jobs, (j) => j.company_id),
    matchByJob: new Map(db.matches.map((m) => [m.job_id, m])),
    outreachById: new Map(db.outreach.map((o) => [o.id, o])),
    outreachByCompany,
    messagesByCompany,
    eventsByCompany,
    artifactsByCompany: group(db.artifacts, (a) => a.company_id),
    contactsByCompany: group(db.contacts, (c) => c.company_id),
    contactById: new Map(db.contacts.map((c) => [c.id, c])),
    briefsByCompany,
  };
}

export function isHumanReply(m: Message): boolean {
  return m.direction === 'in' && m.classification !== 'auto_reply';
}

export interface CompanyStage {
  stage: Stage | null; // null = hidden from the board (only filtered-out postings, or nothing at all)
  reason: string;
  at: string | null; // latest relevant activity, for sorting
  reached: number; // index into FUNNEL_STAGES of the furthest stage ever reached, -1 = none
}

const SHORTLISTED_PLUS = ['shortlisted', 'pursuing', 'skipped', 'applied'];
const ARTIFACT_ACTIVE = ['chosen', 'scaffolded', 'built', 'shared'];

function latest<T>(rows: T[], get: (r: T) => string | null | undefined): T | null {
  let best: T | null = null;
  let bestT = '';
  for (const r of rows) {
    const t = get(r) ?? '';
    if (best === null || t > bestT) { best = r; bestT = t; }
  }
  return best;
}

export function companyStage(companyId: number, ix: Index, tz?: string): CompanyStage {
  const jobs = ix.jobsByCompany.get(companyId) ?? [];
  const events = ix.eventsByCompany.get(companyId) ?? [];
  const outreach = ix.outreachByCompany.get(companyId) ?? [];
  const msgs = ix.messagesByCompany.get(companyId) ?? [];
  const arts = ix.artifactsByCompany.get(companyId) ?? [];
  const matches = jobs.map((j) => ix.matchByJob.get(j.id)).filter((m): m is Match => !!m);
  const replies = msgs.filter(isHumanReply);
  const sent = outreach.filter((o) => o.status === 'sent');
  const ev = (t: string) => events.filter((e) => e.type === t);

  let reached = -1;
  if (jobs.length) reached = 0;
  if (jobs.some((j) => SHORTLISTED_PLUS.includes(j.status)) || matches.length) reached = Math.max(reached, 1);
  if (jobs.some((j) => j.status === 'pursuing' || j.status === 'applied') || matches.some((m) => m.decided === 'pursue')
    || arts.some((a) => ARTIFACT_ACTIVE.includes(a.status)) || outreach.some((o) => o.status !== 'cancelled') || ev('pursued').length) reached = Math.max(reached, 2);
  if (sent.length || jobs.some((j) => j.status === 'applied') || ev('sent').length) reached = Math.max(reached, 3);
  if (replies.length || ev('replied').length) reached = Math.max(reached, 4);
  if (ev('interview').length) reached = Math.max(reached, 5);
  if (ev('offer').length) reached = Math.max(reached, 6);

  // The latest terminal signal decides between Offer and Closed. A reply classified as a rejection counts.
  const terminal: { kind: 'offer' | 'rejected' | 'closed'; at: string }[] = [
    ...events.filter((e) => e.type === 'offer' || e.type === 'rejected' || e.type === 'closed').map((e) => ({ kind: e.type as 'offer' | 'rejected' | 'closed', at: e.created_at })),
    ...replies.filter((m) => m.classification === 'rejection').map((m) => ({ kind: 'rejected' as const, at: m.received_at ?? m.created_at })),
  ];
  const last = latest(terminal, (t) => t.at);
  const lastActivity = latest(
    [...events.map((e) => e.created_at), ...outreach.map((o) => o.sent_at ?? o.updated_at ?? o.created_at), ...msgs.map((m) => m.received_at ?? m.created_at), ...jobs.map((j) => j.first_seen_at)],
    (s) => s,
  );
  const on = (iso: string | null | undefined) => (iso ? fmtDay(iso, tz) : '');

  if (last) {
    if (last.kind === 'offer') return { stage: 'offer', reason: `Offer ${on(last.at)}`, at: last.at, reached };
    return { stage: 'closed', reason: `${last.kind === 'rejected' ? 'Rejected' : 'Closed'} ${on(last.at)}`, at: last.at, reached };
  }
  if (reached >= 5) {
    const iv = latest(ev('interview'), (e) => e.created_at)!;
    return { stage: 'interview', reason: `Interview logged ${on(iv.created_at)}`, at: iv.created_at, reached };
  }
  if (reached === 4) {
    const r = latest(replies, (m) => m.received_at ?? m.created_at);
    return { stage: 'replied', reason: r ? `Reply: ${label(r.classification) || 'unclassified'} (${on(r.received_at ?? r.created_at)})` : 'Replied', at: r?.received_at ?? lastActivity, reached };
  }
  if (reached === 3) {
    const s = latest(sent, (o) => o.sent_at);
    return { stage: 'contacted', reason: s ? `Sent ${on(s.sent_at)}, no reply yet` : 'Applied', at: s?.sent_at ?? lastActivity, reached };
  }
  if (reached === 2) {
    const drafts = outreach.filter((o) => o.status === 'draft').length;
    const approved = outreach.filter((o) => o.status === 'approved').length;
    const art = latest(arts.filter((a) => ARTIFACT_ACTIVE.includes(a.status)), (a) => a.updated_at);
    const reason = approved ? `${approved} approved, waiting to send` : drafts ? `${drafts} draft${drafts > 1 ? 's' : ''} to review` : art ? `Artifact ${label(art.status).toLowerCase()}: ${art.title}` : 'Researching';
    return { stage: 'pursuing', reason, at: lastActivity, reached };
  }
  if (reached === 1) {
    if (jobs.some((j) => j.status === 'shortlisted')) {
      const open = jobs.filter((j) => j.status === 'shortlisted' && !ix.matchByJob.get(j.id)?.decided).length;
      return { stage: 'shortlisted', reason: open ? `${open} to decide` : 'Shortlisted', at: lastActivity, reached };
    }
    return { stage: 'closed', reason: 'Skipped', at: lastActivity, reached };
  }
  if (reached === 0 && jobs.some((j) => j.status === 'new')) {
    const n = jobs.filter((j) => j.status === 'new').length;
    return { stage: 'found', reason: `${n} new posting${n > 1 ? 's' : ''}, not screened yet`, at: lastActivity, reached };
  }
  return { stage: null, reason: jobs.length ? 'Filtered out' : 'No postings', at: lastActivity, reached };
}

export interface BoardCard {
  company: Company;
  stage: Stage;
  reason: string;
  at: string | null;
  topJob: Job | null;
  topScore: number | null;
  drafts: number;
}

export function bestJob(companyId: number, ix: Index): { job: Job | null; score: number | null } {
  const jobs = (ix.jobsByCompany.get(companyId) ?? []).filter((j) => j.status !== 'filtered_out');
  let best: Job | null = null;
  let bestScore: number | null = null;
  for (const j of jobs) {
    const s = num(ix.matchByJob.get(j.id)?.score);
    const rank = (j.status === 'pursuing' || j.status === 'applied' ? 1000 : 0) + (s ?? -1);
    const bestRank = best ? (best.status === 'pursuing' || best.status === 'applied' ? 1000 : 0) + (bestScore ?? -1) : -Infinity;
    if (rank > bestRank) { best = j; bestScore = s; }
  }
  if (!best && (ix.jobsByCompany.get(companyId) ?? []).length) best = ix.jobsByCompany.get(companyId)![0];
  return { job: best, score: bestScore };
}

export function pipelineBoard(db: Db, ix: Index, tz?: string): { columns: { id: string; label: string; cards: BoardCard[] }[]; hidden: number } {
  const cards: BoardCard[] = [];
  let hidden = 0;
  for (const c of db.companies) {
    const s = companyStage(c.id, ix, tz);
    if (!s.stage) { hidden++; continue; }
    const { job, score } = bestJob(c.id, ix);
    const drafts = (ix.outreachByCompany.get(c.id) ?? []).filter((o) => o.status === 'draft').length;
    cards.push({ company: c, stage: s.stage, reason: s.reason, at: s.at, topJob: job, topScore: score, drafts });
  }
  const columns = BOARD_COLUMNS.map((col) => ({
    id: col.id,
    label: col.label,
    cards: cards
      .filter((c) => col.stages.includes(c.stage))
      .sort((a, b) => col.stages.indexOf(a.stage) - col.stages.indexOf(b.stage) || (b.at ?? '').localeCompare(a.at ?? '')),
  }));
  return { columns, hidden };
}

// ------------------------------------------------------------------ Today

const FOLLOWUP = ['followup1', 'followup2'];

export interface Queue {
  drafts: Outreach[]; // to review now
  approved: Outreach[]; // approved, waiting for the sender
  later: Outreach[]; // follow-up drafts scheduled after today
}

export function approvalQueue(db: Db, now: Date, tz: string): Queue {
  const today = dayKey(now, tz);
  const isLater = (o: Outreach) => FOLLOWUP.includes(o.kind) && !!o.scheduled_for && dayKey(o.scheduled_for, tz) > today;
  const rank = (o: Outreach) => (o.kind === 'reply' ? 0 : FOLLOWUP.includes(o.kind) ? 1 : 2);
  const drafts = db.outreach.filter((o) => o.status === 'draft' && !isLater(o))
    .sort((a, b) => rank(a) - rank(b) || (a.scheduled_for ?? a.created_at).localeCompare(b.scheduled_for ?? b.created_at) || a.id - b.id);
  const approved = db.outreach.filter((o) => o.status === 'approved')
    .sort((a, b) => (a.scheduled_for ?? a.updated_at).localeCompare(b.scheduled_for ?? b.updated_at) || a.id - b.id);
  const later = db.outreach.filter((o) => o.status === 'draft' && isLater(o)).sort((a, b) => (a.scheduled_for ?? '').localeCompare(b.scheduled_for ?? ''));
  return { drafts, approved, later };
}

export interface ReplyItem { message: Message; company: Company | null; draftReply: Outreach | null }

/** Inbound human replies not yet dealt with: no later approved/sent outreach and no later interview/offer/rejected/closed. */
export function repliesNeedingAction(db: Db, ix: Index): ReplyItem[] {
  const out: ReplyItem[] = [];
  for (const m of db.messages) {
    if (!isHumanReply(m) || m.handled) continue;
    const t = m.received_at ?? m.created_at;
    const cid = m.company_id ?? (m.outreach_id ? ix.outreachById.get(m.outreach_id)?.company_id ?? null : null);
    const outreach = cid !== null ? ix.outreachByCompany.get(cid) ?? [] : [];
    const events = cid !== null ? ix.eventsByCompany.get(cid) ?? [] : [];
    const answered = outreach.some((o) => (o.status === 'sent' || o.status === 'approved') && (o.sent_at ?? o.updated_at ?? o.created_at) > t)
      || events.some((e) => ['interview', 'offer', 'rejected', 'closed'].includes(e.type) && e.created_at > t);
    if (answered) continue;
    const draftReply = outreach.find((o) => o.status === 'draft' && ['reply', 'thankyou', 'closeout'].includes(o.kind) && o.created_at >= t) ?? null;
    out.push({ message: m, company: cid !== null ? ix.companies.get(cid) ?? null : null, draftReply });
  }
  return out.sort((a, b) => (b.message.received_at ?? '').localeCompare(a.message.received_at ?? ''));
}

export interface FollowupItem { outreach: Outreach; company: Company | null; initial: Outreach | null; overdue: boolean }

export function followupsDue(db: Db, ix: Index, now: Date, tz: string): FollowupItem[] {
  const today = dayKey(now, tz);
  const out: FollowupItem[] = [];
  for (const o of db.outreach) {
    if (!FOLLOWUP.includes(o.kind) || (o.status !== 'draft' && o.status !== 'approved')) continue;
    const due = o.scheduled_for ? dayKey(o.scheduled_for, tz) : today;
    if (due > today) continue;
    const siblings = o.company_id !== null ? ix.outreachByCompany.get(o.company_id) ?? [] : [];
    const initial = latest(
      siblings.filter((s) => s.status === 'sent' && s.kind === 'initial' && ((o.gmail_thread_id && s.gmail_thread_id === o.gmail_thread_id) || s.to_email === o.to_email)),
      (s) => s.sent_at,
    );
    out.push({ outreach: o, company: o.company_id !== null ? ix.companies.get(o.company_id) ?? null : null, initial, overdue: due < today });
  }
  return out.sort((a, b) => (a.outreach.scheduled_for ?? '').localeCompare(b.outreach.scheduled_for ?? ''));
}

export interface MatchItem { match: Match; job: Job; company: Company | null }

export function matchItems(db: Db, ix: Index): MatchItem[] {
  const out: MatchItem[] = [];
  for (const m of db.matches) {
    const job = ix.jobById.get(m.job_id);
    if (!job) continue;
    out.push({ match: m, job, company: job.company_id !== null ? ix.companies.get(job.company_id) ?? null : null });
  }
  return out;
}

/** Undecided matches at or above the owner's minimum score, best first. */
export function strongMatches(db: Db, ix: Index, minScore: number): MatchItem[] {
  return matchItems(db, ix)
    .filter((x) => !x.match.decided && (num(x.match.score) ?? 0) >= minScore && !['filtered_out', 'closed', 'skipped'].includes(x.job.status))
    .sort((a, b) => (num(b.match.score) ?? 0) - (num(a.match.score) ?? 0));
}

export interface Digest {
  drafts: number;
  approvedReady: number;
  approvedManual: number;
  approvedScheduled: number;
  replies: number;
  followups: number;
  strong: number;
  sentToday: number;
  cap: number;
  remaining: number;
  quiet: boolean;
  llmToday: number;
  llmCap: number;
  since: { found: number; researched: number; drafted: number; replied: number; sent: number };
}

export function digest(db: Db, ix: Index, now: Date, eff?: Effective): Digest {
  const e = eff ?? effectiveSettings(db.settings[0]);
  const plan = planSend(db, now);
  const queue = approvalQueue(db, now, e.tz);
  const approved = db.outreach.filter((o) => o.status === 'approved');
  const today = dayKey(now, e.tz);
  const llmToday = db.ai_runs.filter((r) => dayKey(r.created_at, e.tz) === today).reduce((s, r) => s + (num(r.cost_usd) ?? 0), 0);
  const cutoff = now.getTime() - 86400000;
  const recent = db.events.filter((ev) => {
    const t = parseTime(ev.created_at);
    return t !== null && t > cutoff && t <= now.getTime();
  });
  const count = (type: string) => recent.filter((ev) => ev.type === type).length;
  const isDue = (o: Outreach) => {
    const t = parseTime(o.scheduled_for);
    return t === null || t <= now.getTime();
  };
  return {
    drafts: queue.drafts.length,
    approvedReady: approved.filter((o) => isSendable(o) && isDue(o)).length,
    approvedManual: approved.filter((o) => !isSendable(o)).length,
    approvedScheduled: approved.filter((o) => isSendable(o) && !isDue(o)).length,
    replies: repliesNeedingAction(db, ix).length,
    followups: followupsDue(db, ix, now, e.tz).length,
    strong: strongMatches(db, ix, e.prefs.min_score).length,
    sentToday: plan.sentToday,
    cap: plan.cap,
    remaining: plan.remaining,
    quiet: plan.quiet,
    llmToday,
    llmCap: e.llmCap,
    since: { found: count('found'), researched: count('researched'), drafted: count('drafted'), replied: count('replied'), sent: count('sent') },
  };
}
