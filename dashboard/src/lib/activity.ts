// Activity: what the agent did and is doing, from agent_runs, events (v1 §3 + v2 §19 vocabulary) and tasks, as
// plain sentences. Payloads are untrusted JSON written by the worker or an LLM: read through safe helpers only.
import type { Index } from './derive';
import { STAGE_LABEL, taskPhrase, type Tone, type V2Index } from './opportunities';
import { isRecord, label, num, toText } from './safe';
import { parseTime } from './time';
import type { AgentRun, Db, EventRow, OppStage, Task } from './types';

export type FeedGroup = 'agent' | 'progress' | 'email' | 'apply' | 'brain' | 'owner' | 'problem';
export const FEED_GROUPS: { id: FeedGroup | 'all'; label: string }[] = [
  { id: 'all', label: 'Everything' }, { id: 'progress', label: 'Jobs moving' }, { id: 'email', label: 'Email' },
  { id: 'apply', label: 'Applications' }, { id: 'owner', label: 'Your actions' }, { id: 'brain', label: 'Learning' },
  { id: 'agent', label: 'Agent runs' }, { id: 'problem', label: 'Problems' },
];

export interface FeedItem {
  key: string;
  at: string;
  group: FeedGroup;
  tone: Tone;
  icon: string;
  title: string;
  text: string;
  companyId: number | null;
  oppId: number | null;
  source: 'run' | 'event' | 'task';
}

const stageName = (s: unknown) => (typeof s === 'string' && s in STAGE_LABEL ? STAGE_LABEL[s as OppStage] : label(s));
/** What the agent did when it moved an opportunity into a stage. */
const STAGE_SENTENCE: Record<OppStage, string> = {
  discovered: 'Picked up the job', verified: 'Checked the job', qualified: 'Decided it is worth pursuing', researched: 'Researched the company',
  people_found: 'Found the people', prepared: 'Built the package', awaiting_approval: 'Asked you to approve', applied: 'Applied',
  outreach_sent: 'Reached out', following_up: 'Following up', interviewing: 'Interviewing', offer: 'Offer received', rejected: 'Rejected',
  closed: 'Closed', blocked: 'Stopped to wait for you',
};
/** Events that already say what a stage change says (so the feed shows one line, with the detail). */
const COMPANION: Record<string, OppStage[]> = {
  verified: ['verified'], flagged: ['blocked', 'closed'], qualified: ['qualified'], people_found: ['people_found'], prepared: ['prepared'],
  approval_requested: ['awaiting_approval'], approval_request: ['awaiting_approval'], applied: ['applied'], package_skipped: ['closed'],
  researched: ['researched'], sent: ['outreach_sent'], interview: ['interviewing'], offer: ['offer'], rejected: ['rejected'], closed: ['closed'],
};
const byWho = (by: unknown) => {
  const b = toText(by);
  if (!b) return '';
  if (b.startsWith('owner')) return b === 'owner:telegram' ? 'you (Telegram)' : b === 'owner:cli' ? 'you (terminal)' : 'you';
  if (b === 'policy:auto') return 'auto mode';
  return label(b);
};

interface Sentence { title: string; text?: string; tone?: Tone; icon?: string; group: FeedGroup }

/** One event as a sentence. Unknown types and payloads fall back to readable key: value text. */
export function eventSentence(e: EventRow): Sentence {
  const p = isRecord(e.payload) ? e.payload : {};
  const t = (k: string) => toText(p[k]);
  const n = (k: string) => num(p[k]);
  const who = byWho(p.by);
  const free = t('text') || t('message') || t('summary') || t('reason');
  switch (e.type) {
    // ---- v2
    case 'stage_changed': {
      if (who.startsWith('you')) return { title: `You moved it to ${stageName(p.to)}`, text: [p.from ? `from ${stageName(p.from)}` : '', t('reason')].filter(Boolean).join(' · '), group: 'owner', icon: '→' };
      const to = typeof p.to === 'string' && p.to in STAGE_SENTENCE ? STAGE_SENTENCE[p.to as OppStage] : `Moved to ${stageName(p.to)}`;
      return { title: to, text: t('reason'), group: 'progress', icon: '→', tone: p.to === 'blocked' ? 'warn' : undefined };
    }
    case 'verified': return { title: `Checked the job: ${label(p.verdict) || 'done'}`, text: n('score') !== null ? `trust ${Math.round(n('score')! * 100)}%` : free, tone: p.verdict === 'verified' ? 'good' : p.verdict === 'scam' ? 'bad' : p.verdict === 'suspicious' ? 'warn' : 'neutral', icon: '✓', group: 'progress' };
    case 'flagged': return { title: `Flagged the job as ${label(p.verdict) || 'suspicious'}`, text: free || toText(p.signals), tone: p.verdict === 'scam' ? 'bad' : 'warn', icon: '!', group: 'progress' };
    case 'qualified': return { title: 'Worth pursuing', text: [n('priority') !== null ? `score ${Math.round(n('priority')!)}` : '', who ? `decided by ${who}` : '', free].filter(Boolean).join(' · '), tone: 'good', group: 'progress', icon: '✓' };
    case 'people_found': return { title: `Found ${n('count') ?? 'some'} ${n('count') === 1 ? 'person' : 'people'}`, text: n('verified') !== null ? `${n('verified')} with a verified email` : free, group: 'progress', icon: '◎' };
    case 'prepared': return { title: 'Prepared the package', text: free || 'resume, application and messages', group: 'progress', icon: '▣' };
    case 'approval_request':
    case 'approval_requested': return { title: 'Asked you to approve the package', text: t('channel') ? `via ${label(p.channel)}` : free, tone: 'info', group: 'progress', icon: '?' };
    case 'package_approved': return { title: 'Package approved', text: who ? `by ${who}${p.mode === 'approve_each' ? ', item by item' : ''}` : free, tone: 'good', group: who === 'you' ? 'owner' : 'progress', icon: '✓' };
    case 'package_skipped': return { title: 'Package skipped', text: [who ? `by ${who}` : '', t('reason')].filter(Boolean).join(' · '), group: 'owner', icon: '×' };
    case 'applied': return { title: 'Application submitted', text: [label(p.ats), t('confirmation')].filter(Boolean).join(' · ') || free, tone: 'good', group: 'apply', icon: '✓' };
    case 'application_failed': return { title: 'Application failed', text: t('error') || free, tone: 'bad', group: 'problem', icon: '✗' };
    case 'needs_human': return { title: 'Needs your help', text: t('reason') || free, tone: 'warn', group: 'apply', icon: '!' };
    case 'task_failed': return { title: `Could not ${taskPhrase(t('type') || t('task')) || 'finish a task'}`, text: [t('error'), n('attempts') !== null ? `attempt ${n('attempts')}` : ''].filter(Boolean).join(' · '), tone: 'bad', group: 'problem', icon: '✗' };
    case 'notified': return { title: 'Sent you a notification', text: [label(p.channel), free].filter(Boolean).join(' · '), group: 'agent', icon: '✉' };
    case 'owner_answered': return { title: `You answered: ${label(p.response) || 'done'}`, text: [p.channel ? `via ${label(p.channel)}` : '', free].filter(Boolean).join(' · '), group: 'owner', icon: '↩' };
    case 'inbox_classified': return { title: `Read an email: ${label(p.classification) || 'classified'}`, text: t('subject') || free, group: 'email', icon: '✉' };
    case 'job_alert': return { title: `Job alert: ${n('count') ?? 'new'} job${n('count') === 1 ? '' : 's'}`, text: t('from') || free, group: 'progress', icon: '+' };
    case 'lesson_added': return { title: 'Learned a possible lesson', text: t('text') || free, group: 'brain', icon: '✎' };
    case 'lesson_promoted': return { title: 'A lesson is now in use', text: t('text') || free, tone: 'good', group: 'brain', icon: '★' };
    case 'lesson_retired': return { title: 'Dropped a lesson', text: t('text') || free, group: 'brain', icon: '−' };
    case 'playbook_proposed': return { title: `Proposed ${label(p.playbook ?? p.name)} v${toText(p.version)}`, text: t('changelog') || free, group: 'brain', icon: '✎' };
    case 'playbook_promoted': return { title: `Now using ${label(p.playbook ?? p.name)} v${toText(p.version)}`, text: n('score') !== null ? `eval score ${Math.round(n('score')! * 100)}%` : free, tone: 'good', group: 'brain', icon: '★' };
    case 'playbook_rejected': return { title: `Kept the old ${label(p.playbook ?? p.name)} playbook`, text: t('reason') || free, group: 'brain', icon: '×' };
    case 'eval_run': return { title: `Tested ${label(p.playbook)} v${toText(p.version)}`, text: n('score') !== null ? `score ${Math.round(n('score')! * 100)}% on ${n('n') ?? '?'} cases` : free, group: 'brain', icon: '◇' };
    case 'agent_started': return { title: 'Agent started', text: who ? `by ${who}` : free, tone: 'good', group: who === 'you' ? 'owner' : 'agent', icon: '▶' };
    case 'agent_stopped': return { title: 'Agent stopped', text: [who ? `by ${who}` : '', t('reason')].filter(Boolean).join(' · '), tone: 'warn', group: who === 'you' ? 'owner' : 'agent', icon: '■' };
    case 'kill_switch': return { title: 'Kill switch', text: [who ? `by ${who}` : '', t('reason')].filter(Boolean).join(' · '), tone: 'warn', group: 'agent', icon: '■' };
    case 'searched': return { title: 'Searched the web', text: [t('query'), n('count') !== null ? `${n('count')} results` : ''].filter(Boolean).join(' · '), group: 'agent', icon: '⌕' };
    // ---- v1
    case 'found': return { title: 'Found a job', text: t('source') ? `from ${label(p.source)}` : free, group: 'progress', icon: '+' };
    case 'filtered_out': return { title: 'Filtered out', text: free, group: 'progress', icon: '−' };
    case 'scored': return { title: 'Scored', text: n('score') !== null ? `score ${Math.round(n('score')!)}` : free, group: 'progress', icon: '#' };
    case 'pursued': return { title: 'You chose to pursue it', group: 'owner', icon: '✓' };
    case 'skipped': return { title: 'Skipped', text: free, group: 'owner', icon: '×' };
    case 'researched': return { title: 'Researched the company', text: n('pages') !== null ? `${n('pages')} pages read` : free, group: 'progress', icon: '◎' };
    case 'ideas_proposed': return { title: 'Proposed proof-of-work ideas', text: n('count') !== null ? `${n('count')} ideas` : free, group: 'progress', icon: '✎' };
    case 'artifact_chosen': return { title: 'You chose a proof-of-work idea', group: 'owner', icon: '✓' };
    case 'artifact_built': return { title: 'Proof of work built', group: 'owner', icon: '✓' };
    case 'drafted': return { title: `Drafted ${label(p.kind).toLowerCase() || 'a message'}`, group: 'email', icon: '✎' };
    case 'approved': return { title: 'Message approved', group: 'owner', tone: 'good', icon: '✓' };
    case 'sent': return { title: `Sent ${label(p.kind).toLowerCase() || 'an email'}`, text: p.fake === true ? 'demo send' : p.redirect ? 'test mode: to your own inbox' : '', tone: 'good', group: 'email', icon: '✉' };
    case 'followup_scheduled': return { title: 'Follow-up scheduled', text: n('after_days') !== null ? `after ${n('after_days')} days` : '', group: 'email', icon: '→' };
    case 'replied': return { title: `Reply received: ${label(p.classification) || 'unclassified'}`, tone: 'good', group: 'email', icon: '↩' };
    case 'interview': return { title: 'Interview', text: [free, parseTime(p.at) !== null ? 'time set' : ''].filter(Boolean).join(' · '), tone: 'good', group: 'owner', icon: '◆' };
    case 'offer': return { title: 'Offer', text: free, tone: 'good', group: 'owner', icon: '★' };
    case 'rejected': return { title: 'Rejected', text: free, group: 'owner', icon: '×' };
    case 'closed': return { title: 'Closed', text: free, group: 'owner', icon: '×' };
    case 'note': return { title: p.kind === 'settings' ? 'Setting changed' : 'Note', text: free, group: 'owner', icon: '✎' };
    case 'error': return { title: 'Problem', text: free, tone: 'bad', group: 'problem', icon: '✗' };
    default: return { title: label(e.type) || 'Event', text: free || toText(p), group: 'agent', icon: '·' };
  }
}

/** A cycle that ran no task and had no problem: a check-in, not news. */
export function isIdleRun(r: AgentRun): boolean {
  if (r.kind === 'heartbeat') return true;
  if (r.kind !== 'cycle' || r.ok === false) return false;
  const stats = isRecord(r.stats) ? r.stats : {};
  return num(stats.tasks_run ?? stats.tasks) === 0;
}

const GENERIC_SUMMARY = /^(nothing to do|worked through the queue|idle)$/i;

export function runSentence(r: AgentRun): Sentence {
  const stats = isRecord(r.stats) ? r.stats : {};
  const tasks = num(stats.tasks_run ?? stats.tasks);
  const moved = num(stats.opportunities_advanced);
  const failed = r.ok === false;
  const base = r.summary && !GENERIC_SUMMARY.test(r.summary.trim()) ? r.summary : moved ? `${moved} job${moved === 1 ? '' : 's'} moved on` : '';
  switch (r.kind) {
    case 'reflection': return { title: failed ? 'Daily review failed' : 'Daily review: what worked', text: r.error ?? base, tone: failed ? 'bad' : 'neutral', group: failed ? 'problem' : 'brain', icon: '◇' };
    case 'sprint': return { title: failed ? 'Weekly improvement failed' : 'Weekly improvement of playbooks', text: r.error ?? base, tone: failed ? 'bad' : 'neutral', group: failed ? 'problem' : 'brain', icon: '◇' };
    case 'heartbeat': return { title: 'Checked in', text: base || 'idle', group: 'agent', icon: '·' };
    default: return {
      title: failed ? 'A work cycle had a problem' : tasks === 0 ? 'Work cycle: nothing to do' : `Work cycle: ${tasks ?? 'some'} task${tasks === 1 ? '' : 's'} done`,
      text: failed ? r.error ?? base : base, tone: failed ? 'bad' : 'neutral', group: failed ? 'problem' : 'agent', icon: '↻',
    };
  }
}

export function taskSentence(t: Task): Sentence {
  const p = isRecord(t.payload) ? t.payload : {};
  const owner = p.by === 'owner';
  const what = taskPhrase(t.type);
  const status: Record<string, [string, Tone]> = {
    queued: ['Waiting to', 'neutral'], running: ['Now:', 'info'], done: [owner ? 'You asked it to' : 'Done:', 'good'], failed: ['Could not', 'bad'],
    blocked: ['Stopped for you while trying to', 'warn'], cancelled: ['Cancelled:', 'neutral'],
  };
  const [verb, tone] = status[t.status] ?? ['', 'neutral'];
  return {
    title: `${verb} ${what}`.trim(),
    text: [owner && t.status !== 'done' ? 'you asked' : '', owner && isRecord(t.payload) ? toText(t.payload.reason) : '', t.attempts > 1 ? `attempt ${t.attempts} of ${t.max_attempts}` : '', t.error ?? ''].filter(Boolean).join(' · '),
    tone, group: t.status === 'failed' ? 'problem' : owner ? 'owner' : 'agent', icon: t.status === 'running' ? '↻' : t.status === 'failed' ? '✗' : '·',
  };
}

/** Events, runs and finished tasks merged, newest first. Heartbeats are summarised by the status strip instead. */
export function feed(db: Db, ix: Index, vx: V2Index, opts: { group?: FeedGroup | 'all'; limit?: number; companyId?: number | null; oppId?: number | null; includeTasks?: boolean; includeRuns?: boolean } = {}): FeedItem[] {
  const out: FeedItem[] = [];
  const oppOfEvent = (e: EventRow): number | null => {
    const p = isRecord(e.payload) ? e.payload : {};
    const id = num(p.opportunity_id);
    if (id !== null) return id;
    if (e.job_id !== null) return vx.oppByJob.get(e.job_id)?.id ?? null;
    return null;
  };
  const covered = new Set<string>();
  for (const e of db.events) {
    const stages = COMPANION[e.type];
    if (!stages) continue;
    const opp = oppOfEvent(e);
    for (const st of stages) covered.add(`${opp ?? `c${e.company_id}`}:${st}`);
  }
  for (const e of db.events) {
    if (e.type === 'stage_changed' && isRecord(e.payload)) {
      if (e.payload.via) continue; // shown by the event it came from
      const by = toText(e.payload.by);
      const opp = oppOfEvent(e);
      if (!by.startsWith('owner') && covered.has(`${opp ?? `c${e.company_id}`}:${toText(e.payload.to)}`)) continue;
    }
    const s = eventSentence(e);
    out.push({ key: `e${e.id}`, at: e.created_at, group: s.group, tone: s.tone ?? 'neutral', icon: s.icon ?? '·', title: s.title, text: s.text ?? '', companyId: e.company_id, oppId: oppOfEvent(e), source: 'event' });
  }
  if (opts.companyId === undefined && opts.oppId === undefined && opts.includeRuns !== false) {
    for (const r of db.agent_runs) {
      if (isIdleRun(r)) continue;
      const s = runSentence(r);
      out.push({ key: `r${r.id}`, at: r.finished_at ?? r.started_at, group: s.group, tone: s.tone ?? 'neutral', icon: s.icon ?? '·', title: s.title, text: s.text ?? '', companyId: null, oppId: null, source: 'run' });
    }
  }
  if (opts.includeTasks) {
    for (const t of db.tasks) {
      // Waiting and running tasks are shown as "now" / "up next"; finished ones only when they say something new:
      // a failure, a block, a cancellation, or a task the owner asked for.
      const owner = isRecord(t.payload) && t.payload.by === 'owner';
      if (t.status === 'queued' || t.status === 'running' || (t.status === 'done' && !owner)) continue;
      const s = taskSentence(t);
      const opp = t.opportunity_id !== null ? vx.oppById.get(t.opportunity_id) : undefined;
      out.push({ key: `t${t.id}`, at: t.updated_at ?? t.created_at, group: s.group, tone: s.tone ?? 'neutral', icon: s.icon ?? '·', title: s.title, text: s.text ?? '', companyId: opp?.company_id ?? null, oppId: t.opportunity_id, source: 'task' });
    }
  }
  let list = out;
  if (opts.oppId !== undefined && opts.oppId !== null) {
    const opp = vx.oppById.get(opts.oppId);
    list = list.filter((x) => x.oppId === opts.oppId || (x.oppId === null && opp && x.companyId === (opp.company_id ?? ix.jobById.get(opp.job_id)?.company_id ?? null)));
  } else if (opts.companyId !== undefined && opts.companyId !== null) {
    list = list.filter((x) => x.companyId === opts.companyId);
  }
  if (opts.group && opts.group !== 'all') list = list.filter((x) => x.group === opts.group);
  list.sort((a, b) => b.at.localeCompare(a.at) || b.key.localeCompare(a.key));
  return opts.limit ? list.slice(0, opts.limit) : list;
}

/** Tasks waiting or running, soonest first (the agent's to-do list). */
export function upcoming(db: Db): Task[] {
  return db.tasks.filter((t) => t.status === 'queued' || t.status === 'running' || t.status === 'blocked')
    .sort((a, b) => (a.status === 'running' ? -1 : 0) - (b.status === 'running' ? -1 : 0) || (a.run_after ?? '').localeCompare(b.run_after ?? '') || b.priority - a.priority);
}
