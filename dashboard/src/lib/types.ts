// Row types for every table. Column names mirror worker/jobpilot/schema.py and the SQL migration exactly.
// JSON columns are typed loosely (`unknown` inside) because their contents come from the worker or an LLM:
// always read them through the helpers in safe.ts.

export type TableName =
  | 'settings' | 'sources' | 'companies' | 'jobs' | 'matches' | 'contacts' | 'briefs' | 'artifacts'
  | 'outreach' | 'messages' | 'events' | 'documents' | 'chunks' | 'ai_runs' | 'bandit_arms'
  // v2 (supabase/migrations/20261217000000_v2_agent.sql)
  | 'opportunities' | 'verifications' | 'resume_versions' | 'applications' | 'tasks' | 'agent_runs'
  | 'brain_lessons' | 'playbooks' | 'eval_runs' | 'notifications';

export const TABLES: readonly TableName[] = [
  'settings', 'sources', 'companies', 'jobs', 'matches', 'contacts', 'briefs', 'artifacts',
  'outreach', 'messages', 'events', 'documents', 'chunks', 'ai_runs', 'bandit_arms',
  'opportunities', 'verifications', 'resume_versions', 'applications', 'tasks', 'agent_runs',
  'brain_lessons', 'playbooks', 'eval_runs', 'notifications',
];

/** Tables published to Supabase Realtime (both migrations). */
export const REALTIME_TABLES: readonly TableName[] = [
  'outreach', 'messages', 'matches', 'events', 'jobs', 'artifacts',
  'opportunities', 'applications', 'tasks', 'agent_runs', 'notifications', 'brain_lessons', 'verifications',
];

export const JOB_STATUS = ['new', 'filtered_out', 'shortlisted', 'pursuing', 'skipped', 'applied', 'closed'] as const;
export const ELIGIBILITY = ['india_ok', 'global', 'apac', 'us_only', 'eu_only', 'onsite_other', 'unclear'] as const;
export const FAMILY = ['fde', 'aie', 'sol', 'mle', 'ds', 'other'] as const;
export const COMPANY_STAGE = ['pre_seed', 'seed', 'series_a', 'series_b', 'series_c', 'growth', 'public', 'unknown'] as const;
export const ARTIFACT_STATUS = ['proposed', 'chosen', 'scaffolded', 'built', 'shared', 'dropped'] as const;
export const OUTREACH_STATUS = ['draft', 'approved', 'sent', 'skipped', 'failed', 'cancelled'] as const;
export const OUTREACH_KIND = ['initial', 'followup1', 'followup2', 'reply', 'thankyou', 'closeout'] as const;
export const CHANNEL = ['email', 'referral', 'application', 'linkedin_manual'] as const;
export const CLASSIFICATION = ['interested', 'not_now', 'referral', 'rejection', 'auto_reply', 'other', 'interview_invite', 'assessment',
  'offer', 'recruiter', 'application_ack', 'job_alert', 'scheduling', 'verification_code', 'newsletter'] as const;
export const DOCUMENT_KIND = ['fact_sheet', 'resume', 'project', 'story', 'job_description', 'brief', 'company_page', 'note', 'email', 'study'] as const;
export const EVENT_TYPES = ['found', 'filtered_out', 'scored', 'pursued', 'skipped', 'researched', 'ideas_proposed', 'artifact_chosen',
  'artifact_built', 'drafted', 'approved', 'sent', 'followup_scheduled', 'replied', 'interview', 'offer', 'rejected', 'closed', 'note', 'error'] as const;

export type JobStatus = (typeof JOB_STATUS)[number];
export type Eligibility = (typeof ELIGIBILITY)[number];
export type Family = (typeof FAMILY)[number];
export type CompanyStage = (typeof COMPANY_STAGE)[number];
export type ArtifactStatus = (typeof ARTIFACT_STATUS)[number];
export type OutreachStatus = (typeof OUTREACH_STATUS)[number];
export type OutreachKind = (typeof OUTREACH_KIND)[number];
export type Channel = (typeof CHANNEL)[number];
export type Classification = (typeof CLASSIFICATION)[number];
export type DocumentKind = (typeof DOCUMENT_KIND)[number];
export type EventType = (typeof EVENT_TYPES)[number];

// ---- v2 enums (schema.py ENUMS)
export const AUTONOMY = ['approve_each', 'approve_package', 'auto'] as const;
export const EMAIL_STATUS = ['verified', 'risky', 'invalid', 'unknown'] as const;
export const OPP_STAGES = ['discovered', 'verified', 'qualified', 'researched', 'people_found', 'prepared', 'awaiting_approval',
  'applied', 'outreach_sent', 'following_up', 'interviewing', 'offer', 'rejected', 'closed', 'blocked'] as const;
export const VERDICTS = ['verified', 'suspicious', 'scam', 'unknown'] as const;
export const RESUME_STATUS = ['draft', 'approved', 'rejected'] as const;
export const ATS = ['greenhouse', 'lever', 'ashby', 'workable', 'smartrecruiters', 'other'] as const;
export const APPLICATION_STATUS = ['prepared', 'approved', 'submitting', 'submitted', 'needs_human', 'failed', 'withdrawn'] as const;
export const TASK_TYPES = ['collect', 'screen', 'verify', 'qualify', 'research', 'find_people', 'prepare', 'apply', 'send',
  'inbox', 'followups', 'reflect', 'sprint', 'notify', 'report'] as const;
export const TASK_STATUS = ['queued', 'running', 'done', 'failed', 'blocked', 'cancelled'] as const;
export const RUN_KINDS = ['cycle', 'reflection', 'sprint', 'heartbeat'] as const;
export const LESSON_STATUS = ['proposed', 'active', 'retired'] as const;
export const LESSON_SOURCE = ['reflection', 'sprint', 'owner'] as const;
export const PLAYBOOK_STATUS = ['candidate', 'active', 'retired'] as const;
export const NOTIFY_CHANNEL = ['telegram', 'email', 'dashboard'] as const;
export const NOTIFY_TYPE = ['approval_request', 'alert', 'digest'] as const;
export const NOTIFY_STATUS = ['pending', 'sent', 'answered', 'expired', 'failed'] as const;
export const NOTIFY_RESPONSE = ['approve', 'skip', 'edit', 'stop'] as const;
/** CONTRACTS §3 + §19. */
export const EVENT_TYPES_V2 = ['stage_changed', 'verified', 'flagged', 'qualified', 'people_found', 'prepared', 'approval_requested',
  'package_approved', 'package_skipped', 'applied', 'application_failed', 'needs_human', 'task_failed', 'notified', 'owner_answered',
  'inbox_classified', 'job_alert', 'lesson_added', 'lesson_promoted', 'lesson_retired', 'playbook_proposed', 'playbook_promoted',
  'playbook_rejected', 'eval_run', 'agent_started', 'agent_stopped', 'kill_switch', 'searched'] as const;

export type Autonomy = (typeof AUTONOMY)[number];
export type EmailStatus = (typeof EMAIL_STATUS)[number];
export type OppStage = (typeof OPP_STAGES)[number];
export type Verdict = (typeof VERDICTS)[number];
export type ResumeStatus = (typeof RESUME_STATUS)[number];
export type ApplicationStatus = (typeof APPLICATION_STATUS)[number];
export type TaskType = (typeof TASK_TYPES)[number];
export type TaskStatus = (typeof TASK_STATUS)[number];
export type RunKind = (typeof RUN_KINDS)[number];
export type LessonStatus = (typeof LESSON_STATUS)[number];
export type PlaybookStatus = (typeof PLAYBOOK_STATUS)[number];
export type NotifyResponse = (typeof NOTIFY_RESPONSE)[number];

export interface QuietHours { start: string; end: string; tz: string }

export interface SettingsRow {
  owner_id: string;
  daily_send_cap: number;
  quiet_hours: QuietHours;
  scoring_weights: Record<string, unknown>;
  preferences: Record<string, unknown>;
  updated_at: string;
  // v2: missing in a v1 export, so optional here and read through settings.ts
  autonomy?: Autonomy;
  agent_enabled?: boolean;
  /** {"send_enabled","send_to_self","submit_enabled", plus numeric caps such as "applications_per_day"} */
  caps?: Record<string, unknown>;
}

export interface SourceRow {
  id: number; owner_id: string; kind: string; token: string; company_name: string | null;
  enabled: boolean; last_run_at: string | null; last_status: string | null;
}

export interface Company {
  id: number; owner_id: string; name: string; domain: string | null; website: string | null;
  stage: CompanyStage | null; funding: unknown; size_hint: string | null; hq: string | null;
  remote_policy: string | null; domain_tags: unknown; notes: string | null; created_at: string; updated_at: string;
}

export interface Job {
  id: number; owner_id: string; source_kind: string; source_token: string; external_id: string;
  company_id: number | null; company_name: string; title: string; url: string; location_text: string | null;
  remote_flag: boolean | null; posted_at: string | null; first_seen_at: string; last_seen_at: string;
  description?: string | null; yoe_min: number | null; family: Family | null; comp: unknown;
  eligibility: Eligibility; eligibility_reason: string | null; status: JobStatus; content_hash?: string | null;
}

export interface Match {
  job_id: number; owner_id: string; score: number; components: unknown; reasons: unknown;
  model_score: number | null; decided: 'pursue' | 'skip' | null; decided_at: string | null; created_at: string;
}

export interface Contact {
  id: number; owner_id: string; company_id: number | null; name: string | null; role: string | null;
  email: string | null; linkedin_url: string | null; source: string | null; warm_path: string | null;
  notes: string | null; created_at: string;
  // v2 (optional: a v1 export has none of these)
  title?: string | null; is_founder?: boolean; email_status?: EmailStatus; email_confidence?: number | null;
  email_source?: string | null; profile_urls?: unknown; evidence?: unknown;
}

export interface Brief {
  id: number; owner_id: string; company_id: number; job_id: number | null; summary: string; product: string | null;
  recent: unknown; problems: unknown; team: unknown; fit: unknown; sources: unknown; model: string | null; created_at: string;
}

export interface Artifact {
  id: number; owner_id: string; company_id: number; job_id: number | null; title: string; idea: string;
  why: string | null; effort_hours: number | null; status: ArtifactStatus; repo_url: string | null;
  demo_url: string | null; notes: string | null; created_at: string; updated_at: string;
}

/** outreach.checks, CONTRACTS §6. Every field is optional because the row may predate the checker. */
export interface Checks {
  facts?: { ok?: boolean; unsupported?: unknown };
  them?: { ok?: boolean; unsourced?: unknown };
  rubric?: { score?: unknown; notes?: unknown };
  length_words?: unknown;
  ok?: boolean;
}

export interface Outreach {
  id: number; owner_id: string; company_id: number | null; job_id: number | null; contact_id: number | null;
  artifact_id: number | null; channel: Channel; kind: OutreachKind; to_email: string | null; subject: string | null;
  body: string; resume_version: string | null; template_id: string | null; hook: string | null; checks: Checks;
  status: OutreachStatus; scheduled_for: string | null; sent_at: string | null; gmail_message_id: string | null;
  gmail_thread_id: string | null; error: string | null; created_at: string; updated_at: string;
}

export interface Message {
  id: number; owner_id: string; outreach_id: number | null; company_id: number | null; contact_id: number | null;
  direction: 'in' | 'out'; gmail_message_id: string | null; gmail_thread_id: string | null; from_addr: string | null;
  to_addr: string | null; subject: string | null; snippet: string | null; body: string | null; received_at: string | null;
  classification: Classification | null; handled: boolean; created_at: string;
  // v2: {"interview_at","links":[],"jobs":[{"title","company","url"}],"next_step"}
  job_id?: number | null; extracted?: unknown;
}

export interface EventRow {
  id: number; owner_id: string; company_id: number | null; job_id: number | null; type: string;
  payload: unknown; created_at: string;
}

export interface DocumentRow {
  id: number; owner_id: string; kind: DocumentKind; title: string; source_url: string | null; company_id: number | null;
  content?: string; meta: unknown; content_hash?: string | null; created_at: string; updated_at: string;
}

export interface Chunk {
  id: number; owner_id: string; document_id: number; ordinal: number; content: string;
  embedding?: number[] | null; embed_model: string | null; created_at: string;
}

export interface AiRun {
  id: number; owner_id: string; task: string; model: string; prompt_version: string | null; input_tokens: number | null;
  output_tokens: number | null; cost_usd: number | null; latency_ms: number | null; ok: boolean; error: string | null;
  score: number | null; meta: unknown; created_at: string;
}

export interface BanditArm { owner_id: string; arm: string; alpha: number; beta: number; updated_at: string }

// ------------------------------------------------------------------ v2 tables

/** opportunities.package, CONTRACTS §11. */
export interface PackageRef {
  resume_version_id?: number | null; application_id?: number | null; outreach_ids?: number[]; linkedin_ids?: number[]; artifact_id?: number | null;
}

export interface Opportunity {
  id: number; owner_id: string; job_id: number; company_id: number | null; stage: OppStage; stage_updated_at: string;
  priority: number; next_action: string | null; next_action_at: string | null; blocked_reason: string | null;
  autonomy: Autonomy; package: unknown; approved_at: string | null; closed_reason: string | null; created_at: string; updated_at: string;
}

/** verifications.signals: [{"signal","value","weight","evidence_url"}] */
export interface Verification {
  id: number; owner_id: string; job_id: number; company_id: number | null; verdict: Verdict; score: number; signals: unknown; checked_at: string;
}

export interface ResumeVersion {
  id: number; owner_id: string; job_id: number | null; family: string | null; version: string; html_path: string | null;
  pdf_path: string | null; storage_path: string | null; fact_ids: unknown; changes: unknown; checks: unknown;
  status: ResumeStatus; created_at: string;
}

/** applications.fields: [{"label","name","type","required","answer","fact_ids","source"}] */
export interface Application {
  id: number; owner_id: string; job_id: number; opportunity_id: number | null; ats: string; form_url: string; fields: unknown;
  resume_version_id: number | null; cover_letter: string | null; checks: unknown; status: ApplicationStatus;
  screenshot_path: string | null; submitted_at: string | null; confirmation: string | null; error: string | null;
  created_at: string; updated_at: string;
}

export interface Task {
  id: number; owner_id: string; type: TaskType; opportunity_id: number | null; payload: unknown; status: TaskStatus; priority: number;
  run_after: string; attempts: number; max_attempts: number; locked_by: string | null; locked_at: string | null; result: unknown;
  error: string | null; created_at: string; updated_at: string;
}

export interface AgentRun {
  id: number; owner_id: string; kind: RunKind; runner: string | null; started_at: string; finished_at: string | null;
  ok: boolean | null; summary: string | null; stats: unknown; error: string | null;
}

export interface BrainLesson {
  id: number; owner_id: string; text: string; scope: string; evidence: unknown; support: number; contradict: number;
  status: LessonStatus; source: string; created_at: string; updated_at: string;
}

export interface Playbook {
  id: number; owner_id: string; name: string; version: number; content: string; status: PlaybookStatus; eval_score: number | null;
  eval_n: number | null; parent_version: number | null; changelog: string | null; created_at: string;
}

export interface EvalRun {
  id: number; owner_id: string; playbook: string; version: number; eval_set: string; score: number; n: number; details: unknown; created_at: string;
}

export interface Notification {
  id: number; owner_id: string; channel: string; type: string; opportunity_id: number | null; payload: unknown; status: string;
  external_id: string | null; response: NotifyResponse | null; responded_at: string | null; created_at: string;
}

export interface RowMap {
  settings: SettingsRow; sources: SourceRow; companies: Company; jobs: Job; matches: Match; contacts: Contact;
  briefs: Brief; artifacts: Artifact; outreach: Outreach; messages: Message; events: EventRow; documents: DocumentRow;
  chunks: Chunk; ai_runs: AiRun; bandit_arms: BanditArm;
  opportunities: Opportunity; verifications: Verification; resume_versions: ResumeVersion; applications: Application; tasks: Task;
  agent_runs: AgentRun; brain_lessons: BrainLesson; playbooks: Playbook; eval_runs: EvalRun; notifications: Notification;
}
export type Row<T extends TableName> = RowMap[T];
export type Db = { [T in TableName]: Row<T>[] };

/** CONTRACTS §7: demo.json = {"generated_at", "owner_id", "tables": {table: [rows…]}} */
export interface DemoDataset {
  generated_at: string;
  owner_id: string;
  tables: Partial<{ [T in TableName]: Row<T>[] }>;
  note?: string;
}

/** Primary-key columns per table (used to merge realtime changes and to address rows). */
export const KEY_COLUMNS: { [T in TableName]: (keyof Row<T> & string)[] } = {
  settings: ['owner_id'], sources: ['id'], companies: ['id'], jobs: ['id'], matches: ['job_id'], contacts: ['id'],
  briefs: ['id'], artifacts: ['id'], outreach: ['id'], messages: ['id'], events: ['id'], documents: ['id'],
  chunks: ['id'], ai_runs: ['id'], bandit_arms: ['owner_id', 'arm'],
  opportunities: ['id'], verifications: ['id'], resume_versions: ['id'], applications: ['id'], tasks: ['id'], agent_runs: ['id'],
  brain_lessons: ['id'], playbooks: ['id'], eval_runs: ['id'], notifications: ['id'],
};

/** Column types, mirroring schema.py, used to normalise rows that come from SQLite exports. */
export const JSON_COLUMNS: Partial<Record<TableName, string[]>> = {
  settings: ['quiet_hours', 'scoring_weights', 'preferences', 'caps'],
  companies: ['funding', 'domain_tags'],
  jobs: ['comp'],
  matches: ['components', 'reasons'],
  contacts: ['profile_urls', 'evidence'],
  briefs: ['recent', 'problems', 'team', 'fit', 'sources'],
  outreach: ['checks'],
  messages: ['extracted'],
  events: ['payload'],
  documents: ['meta'],
  ai_runs: ['meta'],
  opportunities: ['package'],
  verifications: ['signals'],
  resume_versions: ['fact_ids', 'changes', 'checks'],
  applications: ['fields', 'checks'],
  tasks: ['payload', 'result'],
  agent_runs: ['stats'],
  brain_lessons: ['evidence'],
  eval_runs: ['details'],
  notifications: ['payload'],
};
export const BOOL_COLUMNS: Partial<Record<TableName, string[]>> = {
  settings: ['agent_enabled'], sources: ['enabled'], jobs: ['remote_flag'], contacts: ['is_founder'], messages: ['handled'], ai_runs: ['ok'],
  agent_runs: ['ok'],
};

export function emptyDb(): Db {
  const db = {} as Record<TableName, unknown[]>;
  for (const t of TABLES) db[t] = [];
  return db as Db;
}
