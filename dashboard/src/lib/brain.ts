// The brain (CONTRACTS §17): lessons (proposed → active → retired), playbooks (versions, eval scores, changelog) and
// eval runs. Read-only in the dashboard: the brain changes only through reflection, sprints and evals.
import { asArray, isRecord, label, num, toText } from './safe';
import type { BrainLesson, Db, EvalRun, Playbook } from './types';

export const PLAYBOOK_LABEL: Record<string, string> = {
  research: 'Company research', find_people: 'Finding people', verify_job: 'Checking a job is real', write_email: 'Writing emails',
  application_answers: 'Application answers', artifact_pitch: 'Proof-of-work ideas', tailor_resume: 'Tailoring the resume',
};
export const playbookLabel = (name: string) => PLAYBOOK_LABEL[name] ?? label(name);

/** "skill:write_email" → "Writing emails"; "segment:apac" → "APAC roles"; "global" → "Everywhere". */
export function scopeLabel(scope: string): string {
  const s = scope || 'global';
  if (s === 'global') return 'Everywhere';
  const [kind, ...rest] = s.split(':');
  const v = rest.join(':');
  if (kind === 'skill') return playbookLabel(v);
  if (kind === 'segment') return `${label(v)} roles`;
  return label(s);
}

export interface LessonGroups { active: BrainLesson[]; proposed: BrainLesson[]; retired: BrainLesson[] }

export function lessonGroups(db: Db): LessonGroups {
  const by = (s: string) => db.brain_lessons.filter((l) => l.status === s)
    .sort((a, b) => (num(b.support) ?? 0) - (num(a.support) ?? 0) || (b.updated_at ?? '').localeCompare(a.updated_at ?? ''));
  return { active: by('active'), proposed: by('proposed'), retired: by('retired') };
}

/** How far a proposed lesson is from promotion (support ≥ 3 and contradict ≤ support / 3). */
export function promotionText(l: BrainLesson): string {
  const s = num(l.support) ?? 0;
  const c = num(l.contradict) ?? 0;
  if (l.status === 'active') return c > s / 3 ? 'Contradicted often: may be retired soon' : 'In use';
  if (l.status === 'retired') return 'Retired: contradicted by later results';
  if (s >= 3 && c <= s / 3) return 'Ready to promote';
  const need = Math.max(0, 3 - s);
  return need ? `Needs ${need} more supporting result${need === 1 ? '' : 's'}` : 'Too many contradicting results';
}

export function evidenceCount(l: BrainLesson): number {
  return asArray(l.evidence).length;
}

export interface PlaybookGroup { name: string; label: string; active: Playbook | null; versions: Playbook[]; runs: EvalRun[] }

export function playbookGroups(db: Db): PlaybookGroup[] {
  const names = [...new Set([...db.playbooks.map((p) => p.name), ...db.eval_runs.map((r) => r.playbook)])];
  return names.map((name) => {
    const versions = db.playbooks.filter((p) => p.name === name).sort((a, b) => b.version - a.version);
    return {
      name, label: playbookLabel(name),
      active: versions.find((v) => v.status === 'active') ?? null,
      versions,
      runs: db.eval_runs.filter((r) => r.playbook === name).sort((a, b) => b.created_at.localeCompare(a.created_at)),
    };
  }).sort((a, b) => a.label.localeCompare(b.label));
}

export type PointStatus = 'active' | 'candidate' | 'retired' | 'unknown';
export interface EvalPoint { key: string; playbook: string; version: number; score: number; n: number; at: string; status: PointStatus; safety: string }
export interface EvalRow { playbook: string; label: string; points: EvalPoint[]; active: EvalPoint | null; bar: number | null }

/** Safety cases in eval_runs.details ({"safety_passed","safety_total"} or {"safety":{"passed","total"}}), as text. */
export function safetyText(details: unknown): string {
  const d = isRecord(details) ? details : {};
  const s = isRecord(d.safety) ? d.safety : d;
  const passed = num(s.safety_passed ?? s.passed);
  const total = num(s.safety_total ?? s.total);
  if (passed === null || total === null) return '';
  return passed === total ? `all ${total} safety cases passed` : `${total - passed} of ${total} safety cases failed`;
}

/**
 * One row per playbook; one point per version (its latest eval run). The active version is the emphasis; the
 * promotion bar is the active score + 0.03 (a candidate must beat it to replace the active version).
 */
export function evalRows(db: Db): EvalRow[] {
  return playbookGroups(db).map((g) => {
    const latest = new Map<number, EvalRun>();
    for (const r of [...g.runs].reverse()) latest.set(r.version, r); // oldest → newest, so the newest wins
    const statusOf = (v: number): PointStatus => (g.versions.find((p) => p.version === v)?.status as PointStatus | undefined) ?? 'unknown';
    const points = [...latest.values()]
      .map((r) => ({ key: `${g.name}:${r.version}`, playbook: g.name, version: r.version, score: Math.max(0, Math.min(1, num(r.score) ?? 0)), n: num(r.n) ?? 0, at: r.created_at, status: statusOf(r.version), safety: safetyText(r.details) }))
      .sort((a, b) => a.version - b.version);
    const active = points.find((p) => p.status === 'active') ?? null;
    return { playbook: g.name, label: g.label, points, active, bar: active ? Math.min(1, active.score + 0.03) : null };
  }).filter((r) => r.points.length > 0);
}

export function changelogText(p: Playbook): string {
  return toText(p.changelog) || (p.version === 0 ? 'Starting version (seed playbook).' : 'No changelog.');
}
