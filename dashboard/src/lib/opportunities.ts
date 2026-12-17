// v2 view models: one opportunity per job the agent works on (CONTRACTS §11). Pure functions of the tables, so they
// are testable and work with a v1 export too (no v2 tables: everything is empty).
import type { Index } from './derive';
import { asArray, isRecord, label, num, toText } from './safe';
import { agentSettings, stricterAutonomy } from './settings';
import { relDay } from './time';
import type {
  Application, Artifact, Autonomy, Company, Db, Job, Match, Notification, Opportunity, OppStage, Outreach, PackageRef,
  ResumeVersion, Task, Verdict, Verification,
} from './types';

export type Tone = 'good' | 'bad' | 'warn' | 'neutral' | 'info';

// ------------------------------------------------------------------ index

export interface V2Index {
  oppById: Map<number, Opportunity>;
  oppsByCompany: Map<number, Opportunity[]>;
  oppByJob: Map<number, Opportunity>;
  verificationByJob: Map<number, Verification>;
  resumeById: Map<number, ResumeVersion>;
  appById: Map<number, Application>;
  appByOpp: Map<number, Application>;
  appByJob: Map<number, Application>;
  tasksByOpp: Map<number, Task[]>;
  notificationsByOpp: Map<number, Notification[]>;
  artifactById: Map<number, Artifact>;
}

function push<K, V>(m: Map<K, V[]>, k: K, v: V) {
  const l = m.get(k);
  if (l) l.push(v);
  else m.set(k, [v]);
}

export function buildV2Index(db: Db): V2Index {
  const oppsByCompany = new Map<number, Opportunity[]>();
  const oppByJob = new Map<number, Opportunity>();
  const jobCompany = new Map(db.jobs.map((j) => [j.id, j.company_id]));
  for (const o of db.opportunities) {
    const cid = o.company_id ?? jobCompany.get(o.job_id) ?? null;
    if (cid !== null) push(oppsByCompany, cid, o);
    oppByJob.set(o.job_id, o);
  }
  const verificationByJob = new Map<number, Verification>();
  for (const v of [...db.verifications].sort((a, b) => (a.checked_at ?? '').localeCompare(b.checked_at ?? ''))) verificationByJob.set(v.job_id, v);
  const appByOpp = new Map<number, Application>();
  const appByJob = new Map<number, Application>();
  for (const a of db.applications) {
    if (a.opportunity_id !== null && a.opportunity_id !== undefined) appByOpp.set(a.opportunity_id, a);
    appByJob.set(a.job_id, a);
  }
  const tasksByOpp = new Map<number, Task[]>();
  for (const t of db.tasks) if (t.opportunity_id !== null && t.opportunity_id !== undefined) push(tasksByOpp, t.opportunity_id, t);
  const notificationsByOpp = new Map<number, Notification[]>();
  for (const n of db.notifications) if (n.opportunity_id !== null && n.opportunity_id !== undefined) push(notificationsByOpp, n.opportunity_id, n);
  return {
    oppById: new Map(db.opportunities.map((o) => [o.id, o])),
    oppsByCompany, oppByJob, verificationByJob,
    resumeById: new Map(db.resume_versions.map((r) => [r.id, r])),
    appById: new Map(db.applications.map((a) => [a.id, a])),
    appByOpp, appByJob, tasksByOpp, notificationsByOpp,
    artifactById: new Map(db.artifacts.map((a) => [a.id, a])),
  };
}

// ------------------------------------------------------------------ stages

export const STAGE_LABEL: Record<OppStage, string> = {
  discovered: 'Found', verified: 'Checked', qualified: 'Worth pursuing', researched: 'Researched', people_found: 'People found',
  prepared: 'Package being checked', awaiting_approval: 'Waiting for you', applied: 'Applied', outreach_sent: 'Contacted',
  following_up: 'Following up', interviewing: 'Interviewing', offer: 'Offer', rejected: 'Rejected', closed: 'Closed', blocked: 'Needs you',
};

export const STAGE_TONE: Record<OppStage, Tone> = {
  discovered: 'neutral', verified: 'neutral', qualified: 'neutral', researched: 'neutral', people_found: 'neutral', prepared: 'neutral',
  awaiting_approval: 'info', applied: 'info', outreach_sent: 'info', following_up: 'info', interviewing: 'good', offer: 'good',
  rejected: 'neutral', closed: 'neutral', blocked: 'warn',
};

export interface BoardGroup { id: string; label: string; stages: OppStage[]; hint: string }
export const BOARD_GROUPS: BoardGroup[] = [
  { id: 'found', label: 'Found', stages: ['discovered'], hint: 'New jobs. The agent checks each one is real.' },
  { id: 'checked', label: 'Checked', stages: ['verified', 'qualified'], hint: 'Looks real. The agent decides if it is worth your time.' },
  { id: 'researched', label: 'Researched', stages: ['researched', 'people_found', 'prepared'], hint: 'Company researched, people found, package being built.' },
  { id: 'ready', label: 'Ready for you', stages: ['awaiting_approval', 'blocked'], hint: 'Waiting for your approval or your help.' },
  { id: 'applied', label: 'Applied / contacted', stages: ['applied', 'outreach_sent', 'following_up'], hint: 'Sent. The agent watches for replies and drafts follow-ups.' },
  { id: 'interviewing', label: 'Interviewing', stages: ['interviewing'], hint: 'In conversation.' },
  { id: 'offer', label: 'Offer', stages: ['offer'], hint: 'An offer arrived.' },
];
export const CLOSED_STAGES: OppStage[] = ['rejected', 'closed'];
export const ACTIVE_STAGES: OppStage[] = BOARD_GROUPS.flatMap((g) => g.stages);

export function groupOf(stage: OppStage): BoardGroup | null {
  return BOARD_GROUPS.find((g) => g.stages.includes(stage)) ?? null;
}

// ------------------------------------------------------------------ trust

export interface Trust { verdict: Verdict | null; score: number | null; label: string; tone: Tone; icon: string; text: string }

const VERDICT_INFO: Record<Verdict, { label: string; tone: Tone; icon: string; text: string }> = {
  verified: { label: 'Looks real', tone: 'good', icon: '✓', text: 'The checks say this is a real, open job.' },
  suspicious: { label: 'Suspicious', tone: 'warn', icon: '!', text: 'Some checks failed. The agent waits for you to decide.' },
  scam: { label: 'Scam', tone: 'bad', icon: '✗', text: 'Hard scam signals. The agent closed it.' },
  unknown: { label: 'Unclear', tone: 'neutral', icon: '?', text: 'Not enough information. Allowed, but never approved automatically.' },
};

export function trustOf(v: Verification | null | undefined): Trust {
  if (!v) return { verdict: null, score: null, label: 'Not checked yet', tone: 'neutral', icon: '·', text: 'The agent has not checked this job yet.' };
  const info = VERDICT_INFO[v.verdict] ?? VERDICT_INFO.unknown;
  const s = num(v.score);
  return { verdict: v.verdict in VERDICT_INFO ? v.verdict : 'unknown', score: s, ...info };
}

export function pct(v: number | null | undefined): string {
  return v === null || v === undefined || !Number.isFinite(v) ? '—' : `${Math.round(v * 100)}%`;
}

// ------------------------------------------------------------------ package

const ids = (v: unknown): number[] => asArray(v).map((x) => num(x)).filter((x): x is number => x !== null);

/** opportunities.package, read defensively (ids may arrive as strings; missing keys are empty). */
export function packageRef(raw: unknown): Required<PackageRef> {
  const p = isRecord(raw) ? raw : {};
  return {
    resume_version_id: num(p.resume_version_id), application_id: num(p.application_id),
    outreach_ids: ids(p.outreach_ids), linkedin_ids: ids(p.linkedin_ids), artifact_id: num(p.artifact_id),
  };
}

export interface ResolvedPackage {
  ref: Required<PackageRef>;
  resume: ResumeVersion | null;
  application: Application | null;
  /** outreach_ids: email (and referral) messages the agent will send. */
  emails: Outreach[];
  /** linkedin_ids: messages the owner pastes by hand. */
  linkedin: Outreach[];
  artifact: Artifact | null;
  missing: string[];
  empty: boolean;
}

export function resolvePackage(db: Db, vx: V2Index, opp: Opportunity): ResolvedPackage {
  const ref = packageRef(opp.package);
  const missing: string[] = [];
  const outreachById = new Map(db.outreach.map((o) => [o.id, o]));
  const resume = ref.resume_version_id !== null ? vx.resumeById.get(ref.resume_version_id) ?? null : null;
  if (ref.resume_version_id !== null && !resume) missing.push(`resume version #${ref.resume_version_id}`);
  const application = ref.application_id !== null ? vx.appById.get(ref.application_id) ?? null : null;
  if (ref.application_id !== null && !application) missing.push(`application #${ref.application_id}`);
  const pick = (list: number[]) => list.map((id) => {
    const o = outreachById.get(id);
    if (!o) missing.push(`message #${id}`);
    return o;
  }).filter((o): o is Outreach => !!o);
  const emails = pick(ref.outreach_ids);
  const linkedin = pick(ref.linkedin_ids);
  const artifact = ref.artifact_id !== null ? vx.artifactById.get(ref.artifact_id) ?? null : null;
  const empty = !resume && !application && emails.length === 0 && linkedin.length === 0;
  return { ref, resume, application, emails, linkedin, artifact, missing, empty };
}

export type ItemKind = 'resume' | 'application' | 'outreach';
export interface PackageItem { kind: ItemKind; id: number; title: string; status: string; pending: boolean; approved: boolean }

/** Every approvable item in a package; pending = still waiting for the owner. */
export function packageItems(pkg: ResolvedPackage): PackageItem[] {
  const out: PackageItem[] = [];
  if (pkg.resume) out.push({ kind: 'resume', id: pkg.resume.id, title: `Resume ${pkg.resume.version}`, status: pkg.resume.status, pending: pkg.resume.status === 'draft', approved: pkg.resume.status === 'approved' });
  if (pkg.application) {
    const a = pkg.application;
    out.push({ kind: 'application', id: a.id, title: `Application (${label(a.ats)})`, status: a.status, pending: a.status === 'prepared', approved: ['approved', 'submitting', 'submitted'].includes(a.status) });
  }
  for (const o of [...pkg.emails, ...pkg.linkedin]) {
    out.push({ kind: 'outreach', id: o.id, title: `${o.channel === 'linkedin_manual' ? 'LinkedIn message' : label(o.channel)}${o.subject ? `: ${o.subject}` : ''}`, status: o.status, pending: o.status === 'draft', approved: ['approved', 'sent'].includes(o.status) });
  }
  return out;
}

// ------------------------------------------------------------------ one opportunity, ready to show

export interface OppView {
  opp: Opportunity;
  job: Job | null;
  company: Company | null;
  match: Match | null;
  verification: Verification | null;
  trust: Trust;
  pkg: ResolvedPackage;
  application: Application | null;
  companyName: string;
  title: string;
  autonomy: Autonomy;
  /** What happens next, in plain words. */
  next: string;
  /** Why the owner is needed, or null. */
  needsYou: string | null;
  closed: boolean;
}

const TASK_PHRASE: Record<string, string> = {
  verify: 'check that the job is real', qualify: 'decide if it is worth pursuing', research: 'research the company',
  find_people: 'find the right people and their emails', prepare: 'prepare the resume, application and emails',
  apply: 'submit the application', send: 'send the approved messages', followups: 'draft a follow-up', notify: 'ask you to approve',
  inbox: 'read new emails', collect: 'look for new jobs', screen: 'score new jobs', reflect: 'learn from results', sprint: 'improve its playbooks',
  report: 'write the weekly report', ask_owner: 'wait for your answer',
};
const STAGE_NEXT: Partial<Record<OppStage, string>> = {
  discovered: 'check that the job is real', verified: 'decide if it is worth pursuing', qualified: 'research the company',
  researched: 'find the right people and their emails', people_found: 'prepare the resume, application and emails',
  prepared: 'check the package and ask you to approve', applied: 'watch for a reply and draft a follow-up',
  outreach_sent: 'watch for a reply and draft a follow-up', following_up: 'watch for a reply',
};

export function taskPhrase(type: string | null | undefined): string {
  if (!type) return '';
  return TASK_PHRASE[type] ?? label(type).toLowerCase();
}

/** A short "needs you" line for a blocked opportunity: plain words, no URLs (the tabs have the links). */
export function blockedText(reason: string | null | undefined): string {
  const r = (reason ?? '').trim();
  if (!r) return 'Blocked: the agent needs you';
  if (/^question:/i.test(r)) return 'Worth pursuing? The agent asks you';
  if (/captcha|recaptcha|hcaptcha|turnstile/i.test(r)) return 'Needs you: the form has a CAPTCHA';
  if (/^dry run/i.test(r) || /dry run: filled/i.test(r)) return 'Needs you: check the filled form (dry run)';
  if (/suspicious/i.test(r)) return 'Needs you: is this job real?';
  const plain = r.replace(/\s*\([^()]*https?:\/\/[^()]*\)/gi, '').replace(/https?:\/\/\S+/gi, '')
    .replace(/\s{2,}/g, ' ').replace(/[\s(:]+$/, '');
  return `Blocked: ${plain.length > 120 ? `${plain.slice(0, 119)}…` : plain}`;
}

export function oppView(db: Db, ix: Index, vx: V2Index, opp: Opportunity, now: Date, tz: string): OppView {
  const job = ix.jobById.get(opp.job_id) ?? null;
  const cid = opp.company_id ?? job?.company_id ?? null;
  const company = cid !== null ? ix.companies.get(cid) ?? null : null;
  const verification = vx.verificationByJob.get(opp.job_id) ?? null;
  const pkg = resolvePackage(db, vx, opp);
  const application = pkg.application ?? vx.appByOpp.get(opp.id) ?? vx.appByJob.get(opp.job_id) ?? null;
  const as = agentSettings(db.settings[0]);
  const closed = CLOSED_STAGES.includes(opp.stage);
  let needsYou: string | null = null;
  let next: string;
  if (opp.stage === 'awaiting_approval') {
    if (opp.approved_at) next = 'Approved. The agent applies and sends on its next cycle.';
    else { needsYou = 'Approve the package'; next = 'Waiting for you to approve the package.'; }
  } else if (opp.stage === 'blocked') {
    needsYou = blockedText(opp.blocked_reason);
    next = needsYou;
  } else if (closed) {
    next = opp.closed_reason ? `${STAGE_LABEL[opp.stage]}: ${opp.closed_reason}` : STAGE_LABEL[opp.stage];
  } else if (opp.stage === 'interviewing') {
    next = 'In interviews. Add notes after each round; the agent stops follow-ups.';
  } else if (opp.stage === 'offer') {
    next = 'An offer arrived. The decision is yours.';
  } else {
    const phrase = taskPhrase(opp.next_action) || STAGE_NEXT[opp.stage] || '';
    const when = opp.next_action_at ? relDay(opp.next_action_at, now, tz) : '';
    next = phrase ? `Next: ${phrase}${when && when !== 'today' && when !== '—' ? ` (${when})` : ''}.` : '';
  }
  if (!needsYou && application?.status === 'needs_human') {
    needsYou = /^dry run/i.test(application.error ?? '') ? 'Check the filled form (dry run)' : application.error ? `Application: ${application.error}` : 'The application needs you';
  }
  return {
    opp, job, company, match: ix.matchByJob.get(opp.job_id) ?? null, verification, trust: trustOf(verification), pkg, application,
    companyName: company?.name ?? job?.company_name ?? 'Unknown company',
    title: job?.title ?? 'Unknown role',
    autonomy: stricterAutonomy(as.autonomy, opp.autonomy),
    next, needsYou, closed,
  };
}

// ------------------------------------------------------------------ board

export interface BoardFilters { text: string; trust: 'all' | Verdict | 'none'; minScore: number | null; needsMe: boolean }
export const NO_FILTERS: BoardFilters = { text: '', trust: 'all', minScore: null, needsMe: false };

export interface BoardColumn { group: BoardGroup; cards: OppView[] }

/** `needs`: the Next up title per opportunity (nextup.needsByOpp), so replies, interviews and questions count too. */
export function board(db: Db, ix: Index, vx: V2Index, now: Date, tz: string, f: BoardFilters = NO_FILTERS, needs?: ReadonlyMap<number, string>): { columns: BoardColumn[]; closed: OppView[]; total: number; shown: number } {
  const needle = f.text.trim().toLowerCase();
  const views = db.opportunities.map((o) => {
    const v = oppView(db, ix, vx, o, now, tz);
    return !v.needsYou && !v.closed && needs?.has(o.id) ? { ...v, needsYou: needs.get(o.id)! } : v;
  });
  const keep = (v: OppView) => {
    if (needle && !`${v.companyName} ${v.title}`.toLowerCase().includes(needle)) return false;
    if (f.trust !== 'all' && (f.trust === 'none' ? v.trust.verdict !== null : v.trust.verdict !== f.trust)) return false;
    if (f.minScore !== null && (num(v.opp.priority) ?? 0) < f.minScore) return false;
    if (f.needsMe && !v.needsYou) return false;
    return true;
  };
  const shownViews = views.filter(keep);
  const order = (a: OppView, b: OppView) =>
    Number(!!b.needsYou) - Number(!!a.needsYou) || (num(b.opp.priority) ?? 0) - (num(a.opp.priority) ?? 0) || a.companyName.localeCompare(b.companyName);
  const columns = BOARD_GROUPS.map((group) => ({ group, cards: shownViews.filter((v) => group.stages.includes(v.opp.stage)).sort(order) }));
  const closed = shownViews.filter((v) => CLOSED_STAGES.includes(v.opp.stage))
    .sort((a, b) => (b.opp.stage_updated_at ?? '').localeCompare(a.opp.stage_updated_at ?? ''));
  return { columns, closed, total: views.length, shown: shownViews.length };
}

/** The opportunity to show for a company: an open one first (highest priority), else the latest. */
export function bestOppForCompany(vx: V2Index, companyId: number): Opportunity | null {
  const list = vx.oppsByCompany.get(companyId) ?? [];
  if (!list.length) return null;
  const open = list.filter((o) => !CLOSED_STAGES.includes(o.stage));
  const pool = open.length ? open : list;
  return [...pool].sort((a, b) => (num(b.priority) ?? 0) - (num(a.priority) ?? 0) || (b.updated_at ?? '').localeCompare(a.updated_at ?? ''))[0];
}

/** Short text for a value in signals, fields or payloads (never "[object Object]"). */
export function valueText(v: unknown): string {
  if (Array.isArray(v)) return v.length ? v.map((x) => toText(x)).filter(Boolean).join(', ') : 'none';
  if (typeof v === 'boolean') return v ? 'yes' : 'no';
  return toText(v);
}

// ------------------------------------------------------------------ verification signals in plain words

export const SIGNAL_LABEL: Record<string, string> = {
  ats_board: "Posted on the company's own job board",
  domain_mx: 'Company domain receives email',
  domain_age_days: 'Age of the company domain',
  site_reachable: 'Company website is up',
  posting_age_days: 'How long the job has been open',
  reposted: 'Reposted again and again (ghost-job risk)',
  salary_sanity: 'Pay looks realistic',
  scam_phrases: 'Scam phrases (fees, payment, Telegram-only contact)',
  recruiter_domain_match: "Recruiter writes from the company's domain",
  independent_presence: 'Mentioned elsewhere (news, search)',
  funding_known: 'Funding is public',
  llm_red_flags: 'Red flags found by an AI reader',
  // names the verify module (worker/jobpilot/verify) actually writes
  ats_official: "Posted on the company's own job board",
  domain_resolves: 'Company domain exists',
  reposts: 'Times the job was reposted (ghost-job risk)',
  salary: 'Pay looks realistic',
  fee_request: 'Asks you to pay a fee',
  messaging_app_only: 'Contact only by Telegram or WhatsApp',
  search_presence: 'Mentioned elsewhere (search, news)',
  description_detail: 'The post describes real work',
  prompt_injection: 'Text aimed at AI checkers (flagged)',
};

export interface Signal { signal: string; label: string; value: string; weight: number | null; evidence: string | null }

export function signals(v: Verification | null | undefined): Signal[] {
  if (!v) return [];
  return asArray(v.signals).filter(isRecord).map((s) => {
    const name = toText(s.signal) || 'signal';
    const raw = s.value;
    let value = valueText(raw);
    const n = num(raw);
    if (name === 'domain_age_days' && n !== null) value = n >= 730 ? `${(n / 365).toFixed(1)} years` : `${Math.round(n)} days`;
    if (name === 'posting_age_days' && n !== null) value = `${Math.round(n)} day${Math.round(n) === 1 ? '' : 's'}${n > 45 ? ' (over 45: ghost-job risk)' : ''}`;
    return { signal: name, label: SIGNAL_LABEL[name] ?? label(name), value: value || '—', weight: num(s.weight), evidence: typeof s.evidence_url === 'string' ? s.evidence_url : null };
  });
}

/** The signals that pulled trust down the most (for a short "why" on cards). */
export function worstSignals(v: Verification | null | undefined, n = 3): Signal[] {
  return signals(v).filter((s) => (s.weight ?? 0) < 0).sort((a, b) => (a.weight ?? 0) - (b.weight ?? 0)).slice(0, n);
}
