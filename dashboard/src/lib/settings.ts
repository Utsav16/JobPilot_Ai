// The `settings` row: defaults (mirroring worker/jobpilot/config.py), the effective values the views use,
// and validation for the Settings form. Unknown keys inside the JSON columns are preserved on save.
import { AUTONOMY, COMPANY_STAGE, ELIGIBILITY, FAMILY, type Autonomy, type QuietHours, type SettingsRow } from './types';
import { isRecord, num } from './safe';
import { DEFAULT_TZ, HM_RE, validTz } from './time';

export const DEFAULT_SEND_CAP = 12; // Caps.send_per_day
export const MAX_SEND_CAP = 50; // SQL: check (daily_send_cap between 0 and 50)
export const DEFAULT_LLM_CAP_USD = 1.0; // Caps.max_llm_cost_usd_per_day
export const DEFAULT_QUIET: QuietHours = { start: '21:00', end: '08:00', tz: DEFAULT_TZ };

export const DEFAULT_WEIGHTS = {
  yoe: 0.2, skills: 0.25, family: 0.1, domain: 0.15, stage: 0.1, freshness: 0.1, warm_path: 0.05, artifact_feasible: 0.05,
} as const;
export type WeightKey = keyof typeof DEFAULT_WEIGHTS;
export const WEIGHT_KEYS = Object.keys(DEFAULT_WEIGHTS) as WeightKey[];
export const WEIGHT_LABELS: Record<WeightKey, string> = {
  yoe: 'Years of experience', skills: 'Skills', family: 'Job family', domain: 'Domain edge', stage: 'Company stage',
  freshness: 'Freshness', warm_path: 'Warm path', artifact_feasible: 'Artifact feasible',
};

export interface Preferences {
  families: string[];
  eligible: string[];
  max_yoe_required: number;
  your_yoe: number;
  min_score: number;
  preferred_stages: string[];
  domain_edge: string[];
  must_be_remote_or_india: boolean;
  fresh_days: number;
  salary_floor_inr_lpa: number | null;
  notice_period_days: number | null;
}

export const DEFAULT_PREFERENCES: Preferences = {
  families: ['fde', 'aie', 'sol'],
  eligible: ['india_ok', 'global', 'apac'],
  max_yoe_required: 4,
  your_yoe: 2.3,
  min_score: 55,
  preferred_stages: ['seed', 'series_a', 'series_b'],
  domain_edge: ['logistics', 'supply chain', 'e-commerce', 'fintech', 'operations', 'ride-hailing'],
  must_be_remote_or_india: true,
  fresh_days: 14,
  salary_floor_inr_lpa: null,
  notice_period_days: null,
};

export interface Effective {
  cap: number;
  quiet: QuietHours;
  tz: string;
  weights: Record<WeightKey, number>;
  prefs: Preferences;
  llmCap: number;
  llmCapFromRow: boolean;
  row: SettingsRow | null;
}

function strList(v: unknown, fallback: string[]): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : fallback;
}

/** Settings with defaults filled in. Tolerates a missing row and malformed JSON. */
export function effectiveSettings(row: SettingsRow | null | undefined): Effective {
  const r = row ?? null;
  const capN = num(r?.daily_send_cap);
  const cap = capN !== null && capN >= 0 && capN <= MAX_SEND_CAP ? Math.floor(capN) : DEFAULT_SEND_CAP;
  const q = isRecord(r?.quiet_hours) ? (r!.quiet_hours as unknown as Record<string, unknown>) : {};
  const quiet: QuietHours = {
    start: typeof q.start === 'string' && HM_RE.test(q.start) ? q.start : DEFAULT_QUIET.start,
    end: typeof q.end === 'string' && HM_RE.test(q.end) ? q.end : DEFAULT_QUIET.end,
    tz: validTz(q.tz) ? (q.tz as string) : DEFAULT_QUIET.tz,
  };
  const w = isRecord(r?.scoring_weights) ? r!.scoring_weights : {};
  const weights = {} as Record<WeightKey, number>;
  for (const k of WEIGHT_KEYS) {
    const n = num(w[k]);
    weights[k] = n !== null && n >= 0 && n <= 1 ? n : DEFAULT_WEIGHTS[k];
  }
  const p = isRecord(r?.preferences) ? r!.preferences : {};
  const pn = (k: keyof Preferences, d: number) => {
    const n = num(p[k]);
    return n !== null ? n : d;
  };
  const nullable = (k: keyof Preferences) => {
    const n = num(p[k]);
    return n !== null ? n : null;
  };
  const prefs: Preferences = {
    families: strList(p.families, DEFAULT_PREFERENCES.families),
    eligible: strList(p.eligible, DEFAULT_PREFERENCES.eligible),
    max_yoe_required: pn('max_yoe_required', DEFAULT_PREFERENCES.max_yoe_required),
    your_yoe: pn('your_yoe', DEFAULT_PREFERENCES.your_yoe),
    min_score: pn('min_score', DEFAULT_PREFERENCES.min_score),
    preferred_stages: strList(p.preferred_stages, DEFAULT_PREFERENCES.preferred_stages),
    domain_edge: strList(p.domain_edge, DEFAULT_PREFERENCES.domain_edge),
    must_be_remote_or_india: typeof p.must_be_remote_or_india === 'boolean' ? p.must_be_remote_or_india : DEFAULT_PREFERENCES.must_be_remote_or_india,
    fresh_days: pn('fresh_days', DEFAULT_PREFERENCES.fresh_days),
    salary_floor_inr_lpa: nullable('salary_floor_inr_lpa'),
    notice_period_days: nullable('notice_period_days'),
  };
  // The LLM cost cap: v2 keeps it in settings.caps (jobpilot.live.caps); a v1 row may have stored it in preferences;
  // otherwise the worker uses config/settings.yaml (default $1.00).
  const caps = isRecord(r?.caps) ? r!.caps : {};
  const capLlm = num(caps.max_llm_cost_usd_per_day);
  const llm = capLlm !== null && capLlm > 0 ? capLlm : num(p.max_llm_cost_usd_per_day);
  const llmCapFromRow = llm !== null && llm > 0;
  return { cap, quiet, tz: quiet.tz, weights, prefs, llmCap: llmCapFromRow ? llm! : DEFAULT_LLM_CAP_USD, llmCapFromRow, row: r };
}

// ------------------------------------------------------------------ form

export interface SettingsForm {
  daily_send_cap: string;
  qh_start: string;
  qh_end: string;
  qh_tz: string;
  weights: Record<WeightKey, string>;
  min_score: string;
  families: string[];
  eligible: string[];
  max_yoe_required: string;
  your_yoe: string;
  preferred_stages: string[];
  domain_edge: string;
  must_be_remote_or_india: boolean;
  fresh_days: string;
  salary_floor_inr_lpa: string;
  notice_period_days: string;
}

export function toForm(e: Effective): SettingsForm {
  const weights = {} as Record<WeightKey, string>;
  for (const k of WEIGHT_KEYS) weights[k] = String(e.weights[k]);
  return {
    daily_send_cap: String(e.cap),
    qh_start: e.quiet.start,
    qh_end: e.quiet.end,
    qh_tz: e.quiet.tz,
    weights,
    min_score: String(e.prefs.min_score),
    families: [...e.prefs.families],
    eligible: [...e.prefs.eligible],
    max_yoe_required: String(e.prefs.max_yoe_required),
    your_yoe: String(e.prefs.your_yoe),
    preferred_stages: [...e.prefs.preferred_stages],
    domain_edge: e.prefs.domain_edge.join(', '),
    must_be_remote_or_india: e.prefs.must_be_remote_or_india,
    fresh_days: String(e.prefs.fresh_days),
    salary_floor_inr_lpa: e.prefs.salary_floor_inr_lpa === null ? '' : String(e.prefs.salary_floor_inr_lpa),
    notice_period_days: e.prefs.notice_period_days === null ? '' : String(e.prefs.notice_period_days),
  };
}

export type SettingsValues = Pick<SettingsRow, 'daily_send_cap' | 'quiet_hours' | 'scoring_weights' | 'preferences'>;

export interface Validation {
  ok: boolean;
  errors: Partial<Record<string, string>>;
  values: SettingsValues | null;
  weightSum: number;
}

function parseNum(raw: string): number | null {
  const s = raw.trim();
  if (s === '' || !/^-?\d+(\.\d+)?$/.test(s)) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

/** Validates the form. `base` is the stored row (its unknown JSON keys are kept). */
export function validateSettings(form: SettingsForm, base: SettingsRow | null): Validation {
  const errors: Partial<Record<string, string>> = {};
  const need = (key: string, raw: string, min: number, max: number, integer = false): number | null => {
    const n = parseNum(raw);
    if (n === null) { errors[key] = 'Enter a number.'; return null; }
    if (integer && !Number.isInteger(n)) { errors[key] = 'Enter a whole number.'; return null; }
    if (n < min || n > max) { errors[key] = `Must be between ${min} and ${max}.`; return null; }
    return n;
  };
  const optional = (key: string, raw: string, min: number, max: number, integer = false): number | null => {
    if (raw.trim() === '') return null;
    return need(key, raw, min, max, integer);
  };

  const cap = need('daily_send_cap', form.daily_send_cap, 0, MAX_SEND_CAP, true);
  if (!HM_RE.test(form.qh_start)) errors.qh_start = 'Use 24-hour HH:MM, e.g. 21:00.';
  if (!HM_RE.test(form.qh_end)) errors.qh_end = 'Use 24-hour HH:MM, e.g. 08:00.';
  if (!errors.qh_start && !errors.qh_end && form.qh_start === form.qh_end) errors.qh_end = 'Start and end must differ.';
  if (!validTz(form.qh_tz.trim())) errors.qh_tz = 'Unknown time zone. Use an IANA name such as Asia/Kolkata.';

  const weights: Record<string, number> = {};
  let sum = 0;
  for (const k of WEIGHT_KEYS) {
    const n = need(`w_${k}`, form.weights[k], 0, 1);
    if (n !== null) { weights[k] = n; sum += n; }
  }
  sum = Math.round(sum * 1000) / 1000;
  if (WEIGHT_KEYS.every((k) => weights[k] !== undefined) && Math.abs(sum - 1) > 0.005) {
    errors.weights = `Weights add up to ${sum.toFixed(2)}; they must add up to 1.00 (score = 100 × weighted sum).`;
  }

  const minScore = need('min_score', form.min_score, 0, 100);
  const maxYoe = need('max_yoe_required', form.max_yoe_required, 0, 30);
  const yourYoe = need('your_yoe', form.your_yoe, 0, 50);
  const freshDays = need('fresh_days', form.fresh_days, 1, 365, true);
  const salary = optional('salary_floor_inr_lpa', form.salary_floor_inr_lpa, 0, 1000);
  const notice = optional('notice_period_days', form.notice_period_days, 0, 365, true);

  const families = form.families.filter((f) => (FAMILY as readonly string[]).includes(f));
  if (families.length === 0) errors.families = 'Pick at least one job family.';
  const eligible = form.eligible.filter((f) => (ELIGIBILITY as readonly string[]).includes(f));
  if (eligible.length === 0) errors.eligible = 'Pick at least one eligibility value.';
  const stages = form.preferred_stages.filter((f) => (COMPANY_STAGE as readonly string[]).includes(f));
  const domainEdge = form.domain_edge.split(',').map((s) => s.trim()).filter(Boolean);
  if (domainEdge.some((d) => d.length > 60)) errors.domain_edge = 'Keep each domain under 60 characters.';
  if (domainEdge.length > 30) errors.domain_edge = 'At most 30 domains.';

  const ok = Object.keys(errors).length === 0;
  if (!ok || cap === null || minScore === null || maxYoe === null || yourYoe === null || freshDays === null) {
    return { ok: false, errors, values: null, weightSum: sum };
  }
  const baseWeights = isRecord(base?.scoring_weights) ? base!.scoring_weights : {};
  const basePrefs = isRecord(base?.preferences) ? base!.preferences : {};
  const baseQuiet = isRecord(base?.quiet_hours) ? (base!.quiet_hours as unknown as Record<string, unknown>) : {};
  return {
    ok: true,
    errors,
    weightSum: sum,
    values: {
      daily_send_cap: cap,
      quiet_hours: { ...baseQuiet, start: form.qh_start, end: form.qh_end, tz: form.qh_tz.trim() } as QuietHours,
      scoring_weights: { ...baseWeights, ...weights },
      preferences: {
        ...basePrefs,
        families, eligible, max_yoe_required: maxYoe, your_yoe: yourYoe, min_score: minScore, preferred_stages: stages,
        domain_edge: domainEdge, must_be_remote_or_india: form.must_be_remote_or_india, fresh_days: freshDays,
        salary_floor_inr_lpa: salary, notice_period_days: notice,
      },
    },
  };
}

/** Rescales weights so they add up to exactly 1 (rounded to 3 decimals; the remainder goes to the largest). */
export function normaliseWeights(raw: Record<WeightKey, string>): Record<WeightKey, string> {
  const vals = WEIGHT_KEYS.map((k) => Math.max(0, parseNum(raw[k]) ?? 0));
  const total = vals.reduce((a, b) => a + b, 0);
  if (total <= 0) {
    const out = {} as Record<WeightKey, string>;
    for (const k of WEIGHT_KEYS) out[k] = String(DEFAULT_WEIGHTS[k]);
    return out;
  }
  const scaled = vals.map((v) => Math.round((v / total) * 1000) / 1000);
  const diff = Math.round((1 - scaled.reduce((a, b) => a + b, 0)) * 1000) / 1000;
  const iMax = scaled.indexOf(Math.max(...scaled));
  scaled[iMax] = Math.round((scaled[iMax] + diff) * 1000) / 1000;
  const out = {} as Record<WeightKey, string>;
  WEIGHT_KEYS.forEach((k, i) => { out[k] = String(scaled[i]); });
  return out;
}

// ------------------------------------------------------------------ v2: the agent's switches (CONTRACTS §11-§12)

export type SwitchKey = 'send_enabled' | 'send_to_self' | 'submit_enabled';
export const SWITCH_KEYS: SwitchKey[] = ['send_enabled', 'send_to_self', 'submit_enabled'];
/** worker/jobpilot/config.py LiveConfig: the safest defaults, used by the worker when settings.caps has no value. */
export const SWITCH_DEFAULTS: Record<SwitchKey, boolean> = { send_enabled: false, send_to_self: true, submit_enabled: false };

/** Numeric caps the dashboard edits in settings.caps (names and defaults from config.py Caps). Sending uses daily_send_cap. */
export const CAP_FIELDS = [
  { key: 'applications_per_day', label: 'Applications per day', hint: 'Forms the agent may submit in a day.', min: 0, max: 50, step: 1, def: 8 },
  { key: 'max_llm_cost_usd_per_day', label: 'AI spend per day (USD)', hint: 'The agent stops calling the AI when today’s spend would pass this.', min: 0, max: 50, step: 0.05, def: 1.0 },
  { key: 'verifications_per_day', label: 'Job checks per day', hint: 'How many postings the agent checks for being real.', min: 0, max: 500, step: 1, def: 60 },
  { key: 'research_per_day', label: 'Company research per day', hint: 'Research briefs written per day.', min: 0, max: 100, step: 1, def: 5 },
  { key: 'people_lookups_per_day', label: 'People searches per day', hint: 'Companies whose team the agent looks up per day.', min: 0, max: 200, step: 1, def: 20 },
  { key: 'email_finder_per_day', label: 'Email look-ups per day', hint: 'Calls to the email-finder service (its free tier is small).', min: 0, max: 200, step: 1, def: 10 },
  { key: 'search_queries_per_day', label: 'Web searches per day', hint: 'Search API calls per day.', min: 0, max: 1000, step: 1, def: 100 },
  { key: 'drafts_per_day', label: 'Drafts per day', hint: 'Emails and messages the agent writes per day.', min: 0, max: 100, step: 1, def: 10 },
  { key: 'artifacts_per_week', label: 'Proof-of-work ideas per week', hint: 'Small company-specific projects proposed per week.', min: 0, max: 50, step: 1, def: 5 },
] as const;
export type CapKey = (typeof CAP_FIELDS)[number]['key'];

export const AUTONOMY_INFO: Record<Autonomy, { title: string; short: string; text: string }> = {
  approve_each: {
    title: 'Ask me about every item',
    short: 'Asks about every item',
    text: 'You approve the resume, the application and each message one at a time. Nothing goes out until you have decided on every item. Best for the first week of real use.',
  },
  approve_package: {
    title: 'Ask me once per company',
    short: 'Asks once per company',
    text: 'The agent prepares everything for a company (resume, application, emails) and you approve it with one tap. Follow-ups and replies still ask you each time.',
  },
  auto: {
    title: 'Approve safe packages for me',
    short: 'Approves safe packages itself',
    text: 'The agent approves a package itself only when the job is verified as real with high trust, every check passed, every email address is verified, and the daily limits and quiet hours allow it. Everything else still waits for you. Follow-ups and replies always ask you.',
  },
};

export interface AgentSettings {
  enabled: boolean;
  autonomy: Autonomy;
  autonomyFromRow: boolean;
  switches: Record<SwitchKey, boolean>;
  switchFromRow: Record<SwitchKey, boolean>;
  caps: Record<CapKey, number>;
  capFromRow: Record<CapKey, boolean>;
  rawCaps: Record<string, unknown>;
}

/** Effective v2 settings: the DB row wins; missing values fall back to config.py defaults (the worker may use settings.yaml). */
export function agentSettings(row: SettingsRow | null | undefined): AgentSettings {
  const r = row ?? null;
  const rawCaps = isRecord(r?.caps) ? { ...(r!.caps as Record<string, unknown>) } : {};
  const fromRow = (AUTONOMY as readonly string[]).includes(r?.autonomy as string);
  const switches = {} as Record<SwitchKey, boolean>;
  const switchFromRow = {} as Record<SwitchKey, boolean>;
  for (const k of SWITCH_KEYS) {
    const v = rawCaps[k];
    switchFromRow[k] = typeof v === 'boolean';
    switches[k] = typeof v === 'boolean' ? v : SWITCH_DEFAULTS[k];
  }
  const caps = {} as Record<CapKey, number>;
  const capFromRow = {} as Record<CapKey, boolean>;
  for (const f of CAP_FIELDS) {
    const n = typeof rawCaps[f.key] === 'boolean' ? null : num(rawCaps[f.key]);
    capFromRow[f.key] = n !== null && n >= 0;
    caps[f.key] = n !== null && n >= 0 ? n : f.def;
  }
  if (!capFromRow.max_llm_cost_usd_per_day) {
    const legacy = num(isRecord(r?.preferences) ? (r!.preferences as Record<string, unknown>).max_llm_cost_usd_per_day : null);
    if (legacy !== null && legacy > 0) { caps.max_llm_cost_usd_per_day = legacy; capFromRow.max_llm_cost_usd_per_day = true; }
  }
  return {
    enabled: r?.agent_enabled !== false, // a v1 row has no column: the agent runs unless the owner stopped it
    autonomy: fromRow ? (r!.autonomy as Autonomy) : 'approve_package',
    autonomyFromRow: fromRow,
    switches, switchFromRow, caps, capFromRow, rawCaps,
  };
}

/** The stricter of two autonomy levels (approve_each < approve_package < auto). */
export function stricterAutonomy(a: Autonomy, b: Autonomy | null | undefined): Autonomy {
  if (!b || !(AUTONOMY as readonly string[]).includes(b)) return a;
  return AUTONOMY.indexOf(a) <= AUTONOMY.indexOf(b) ? a : b;
}

/** settings.caps with one switch changed; every other key (numbers, unknown keys) is kept. */
export function capsWithSwitch(row: SettingsRow | null | undefined, key: SwitchKey, value: boolean): Record<string, unknown> {
  const raw = isRecord(row?.caps) ? (row!.caps as Record<string, unknown>) : {};
  return { ...raw, [key]: value };
}

export interface CapsValidation { ok: boolean; errors: Partial<Record<CapKey, string>>; caps: Record<string, unknown> | null }

/** Validates the caps form; keeps switches and unknown keys already in settings.caps. Empty = use the default. */
export function validateCaps(form: Record<CapKey, string>, row: SettingsRow | null | undefined): CapsValidation {
  const errors: Partial<Record<CapKey, string>> = {};
  const raw = isRecord(row?.caps) ? { ...(row!.caps as Record<string, unknown>) } : {};
  for (const f of CAP_FIELDS) {
    const s = (form[f.key] ?? '').trim();
    if (s === '') { delete raw[f.key]; continue; }
    if (!/^\d+(\.\d+)?$/.test(s)) { errors[f.key] = 'Enter a number (0 or more).'; continue; }
    const n = Number(s);
    if (!Number.isFinite(n) || n < f.min || n > f.max) { errors[f.key] = `Must be between ${f.min} and ${f.max}.`; continue; }
    if (f.step === 1 && !Number.isInteger(n)) { errors[f.key] = 'Enter a whole number.'; continue; }
    raw[f.key] = n;
  }
  const ok = Object.keys(errors).length === 0;
  return { ok, errors, caps: ok ? raw : null };
}
