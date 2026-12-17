// The agent status strip: is it running (last heartbeat in agent_runs), was it stopped, what is it doing now, how
// much of today's limits it has used, and what the live switches mean in plain words (CONTRACTS §12-§13).
import type { Tone } from './opportunities';
import { isRecord, num } from './safe';
import { sentToday } from './sender';
import { agentSettings, type AgentSettings, type Effective } from './settings';
import { dayKey, parseTime } from './time';
import type { AgentRun, Db, Task } from './types';

export type AgentState = 'running' | 'late' | 'down' | 'stopped' | 'never';

/** The runner wakes every 30 minutes (agent.cycle_minutes) and writes a heartbeat every cycle, even when idle. */
export const LATE_AFTER_MIN = 45;
export const DOWN_AFTER_MIN = 180;

export interface Usage { used: number; cap: number }

export interface AgentStatus {
  state: AgentState;
  label: string;
  detail: string;
  tone: Tone;
  lastBeat: string | null;
  minutesSince: number | null;
  lastProblem: AgentRun | null;
  running: Task[];
  queued: number;
  blockedTasks: number;
  settings: AgentSettings;
  today: { emails: Usage; applications: Usage; ai: Usage };
  /** sha256 of brain/constitution.md the last run worked under (agent_runs.stats.constitution_sha256). */
  constitution: string | null;
}

function runTime(r: AgentRun): string {
  return r.finished_at && r.finished_at > r.started_at ? r.finished_at : r.started_at;
}

export function minutesAgoText(min: number): string {
  if (min < 1) return 'just now';
  if (min < 60) return `${Math.round(min)} min ago`;
  const h = min / 60;
  if (h < 24) return `${Math.round(h)} h ago`;
  const d = Math.round(h / 24);
  return `${d} day${d === 1 ? '' : 's'} ago`;
}

export function agentStatus(db: Db, now: Date, eff: Effective): AgentStatus {
  const settings = agentSettings(db.settings[0]);
  const runs = [...db.agent_runs].filter((r) => parseTime(r.started_at) !== null && (parseTime(r.started_at) ?? 0) <= now.getTime() + 60000);
  const last = runs.reduce<AgentRun | null>((best, r) => (!best || runTime(r) > runTime(best) ? r : best), null);
  const lastBeat = last ? runTime(last) : null;
  const t = parseTime(lastBeat);
  const minutesSince = t !== null ? Math.max(0, (now.getTime() - t) / 60000) : null;
  const dayAgo = now.getTime() - 86400000;
  const lastProblem = runs.filter((r) => r.ok === false && (parseTime(r.started_at) ?? 0) >= dayAgo)
    .sort((a, b) => runTime(b).localeCompare(runTime(a)))[0] ?? null;

  let state: AgentState;
  let label: string;
  let detail: string;
  let tone: Tone;
  if (!settings.enabled) {
    state = 'stopped'; label = 'Stopped'; tone = 'warn';
    detail = 'You stopped the agent. Nothing runs until you start it again.';
  } else if (minutesSince === null) {
    state = 'never'; label = 'Not started'; tone = 'neutral';
    detail = 'No check-in from the agent yet. Start it on your computer with "jobpilot agent run".';
  } else if (minutesSince <= LATE_AFTER_MIN) {
    state = 'running'; label = 'Running'; tone = 'good';
    detail = `Last check-in ${minutesAgoText(minutesSince)}.`;
  } else if (minutesSince <= DOWN_AFTER_MIN) {
    state = 'late'; label = 'Late'; tone = 'warn';
    detail = `Last check-in ${minutesAgoText(minutesSince)}. It normally checks in every 30 minutes.`;
  } else {
    state = 'down'; label = 'Not running'; tone = 'bad';
    detail = `Last check-in ${minutesAgoText(minutesSince)}. Is the computer running the agent asleep or off?`;
  }

  const today = dayKey(now, eff.tz);
  const appsToday = db.applications.filter((a) => a.status === 'submitted' && dayKey(a.submitted_at, eff.tz) === today).length;
  const aiToday = db.ai_runs.filter((r) => dayKey(r.created_at, eff.tz) === today).reduce((s, r) => s + (num(r.cost_usd) ?? 0), 0);
  const sha = last && isRecord(last.stats) && typeof last.stats.constitution_sha256 === 'string' && /^[0-9a-f]{16,64}$/i.test(last.stats.constitution_sha256)
    ? last.stats.constitution_sha256 : null;
  return {
    state, label, detail, tone, lastBeat, minutesSince, lastProblem, constitution: sha,
    running: db.tasks.filter((x) => x.status === 'running'),
    queued: db.tasks.filter((x) => x.status === 'queued').length,
    blockedTasks: db.tasks.filter((x) => x.status === 'blocked').length,
    settings,
    today: {
      emails: { used: sentToday(db, now, eff.tz), cap: eff.cap },
      applications: { used: appsToday, cap: settings.caps.applications_per_day },
      ai: { used: Math.round(aiToday * 100) / 100, cap: settings.caps.max_llm_cost_usd_per_day },
    },
  };
}

export interface Mode { label: string; tone: Tone; icon: string; text: string }

/** What happens to approved emails right now (send_enabled / send_to_self). */
export function sendingMode(sw: AgentSettings['switches']): Mode {
  if (!sw.send_enabled) return { label: 'Off', tone: 'neutral', icon: '○', text: 'No email leaves, even if you approve it.' };
  if (sw.send_to_self) return { label: 'Test: to you only', tone: 'info', icon: '◐', text: 'Approved emails go to your own inbox, marked [TEST], not to the recipient.' };
  return { label: 'Real', tone: 'warn', icon: '●', text: 'Approved emails go to the real recipients.' };
}

/** What happens to approved applications right now (submit_enabled). */
export function submitMode(sw: AgentSettings['switches']): Mode {
  if (!sw.submit_enabled) return { label: 'Dry run', tone: 'neutral', icon: '○', text: 'Forms are filled and screenshotted, never submitted.' };
  return { label: 'Real', tone: 'warn', icon: '●', text: 'Approved applications are submitted.' };
}

/** Severity of a usage meter: ok below 80%, warning from 80%, critical at the cap. */
export function usageTone(u: Usage): Tone {
  if (u.cap <= 0) return u.used > 0 ? 'bad' : 'neutral';
  const r = u.used / u.cap;
  return r >= 1 ? 'bad' : r >= 0.8 ? 'warn' : 'good';
}
