// Helpers for untrusted data. Emails, briefs, postings and LLM output are rendered as React text only;
// links pass safeUrl() first. Nothing here builds HTML.

/** Returns a normalised http(s) URL, or null for anything else (javascript:, data:, file:, relative, garbage). */
export function safeUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const s = value.trim();
  if (!/^https?:\/\//i.test(s)) return null;
  try {
    const u = new URL(s);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    if (!u.hostname) return null;
    return u.href;
  } catch {
    return null;
  }
}

/** A finite number, or null. Accepts numeric strings (SQLite / PostgREST numeric). */
export function num(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

export function str(value: unknown): string | null {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return null;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function asArray(value: unknown): unknown[] {
  if (Array.isArray(value)) return value;
  if (value === null || value === undefined || value === '') return [];
  return [value];
}

export function asStringArray(value: unknown): string[] {
  return asArray(value).map((v) => toText(v)).filter((s) => s !== '');
}

const TEXT_KEYS = ['text', 'title', 'name', 'summary', 'claim', 'note', 'message', 'label', 'value', 'description', 'reason'];

/**
 * Turns any JSON value into display text without ever producing "[object Object]", "undefined" or "NaN".
 * Objects show their most text-like field; otherwise "key: value" pairs of primitives.
 */
export function toText(value: unknown, depth = 0): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (depth > 3) return '';
  if (Array.isArray(value)) return value.map((v) => toText(v, depth + 1)).filter(Boolean).join('; ');
  if (isRecord(value)) {
    for (const k of TEXT_KEYS) {
      const t = toText(value[k], depth + 1);
      if (t) return t;
    }
    return Object.entries(value)
      .filter(([, v]) => v === null || ['string', 'number', 'boolean'].includes(typeof v))
      .map(([k, v]) => {
        const t = toText(v, depth + 1);
        return t ? `${k}: ${t}` : '';
      })
      .filter(Boolean)
      .slice(0, 6)
      .join(' · ');
  }
  return '';
}

/** First http(s) URL found in a value (a string, or an object with url / source_url / href / link). */
export function urlOf(value: unknown): string | null {
  if (typeof value === 'string') return safeUrl(value);
  if (isRecord(value)) {
    for (const k of ['url', 'source_url', 'href', 'link', 'source']) {
      const u = safeUrl(value[k]);
      if (u) return u;
    }
  }
  return null;
}

/** Raw (possibly unsafe) URL-ish string of a value, for showing what was blocked. */
export function rawUrlOf(value: unknown): string | null {
  if (typeof value === 'string') return value;
  if (isRecord(value)) {
    for (const k of ['url', 'source_url', 'href', 'link', 'source']) {
      if (typeof value[k] === 'string') return value[k] as string;
    }
  }
  return null;
}

export function countWords(text: string | null | undefined): number {
  if (!text) return 0;
  return (text.trim().match(/\S+/g) || []).length;
}

/** Turns snake_case enum values into readable labels: "india_ok" → "India OK". */
const LABELS: Record<string, string> = {
  india_ok: 'India OK', global: 'Global', apac: 'APAC', us_only: 'US only', eu_only: 'EU only', onsite_other: 'On-site elsewhere',
  unclear: 'Unclear', fde: 'FDE', aie: 'AI engineer', sol: 'Solutions', mle: 'ML engineer', ds: 'Data science', other: 'Other',
  pre_seed: 'Pre-seed', seed: 'Seed', series_a: 'Series A', series_b: 'Series B', series_c: 'Series C', growth: 'Growth',
  public: 'Public', unknown: 'Unknown', followup1: 'Follow-up 1', followup2: 'Follow-up 2', initial: 'First email',
  reply: 'Reply', thankyou: 'Thank-you', closeout: 'Close-out', linkedin_manual: 'LinkedIn (manual)', email: 'Email',
  referral: 'Referral', application: 'Application', not_now: 'Not now', auto_reply: 'Auto-reply', interested: 'Interested',
  rejection: 'Rejection', filtered_out: 'Filtered out', fact_sheet: 'Fact sheet', job_description: 'Job description',
  company_page: 'Company page', classify_reply: 'Classify reply', ideas_proposed: 'Ideas proposed', artifact_chosen: 'Artifact chosen',
  artifact_built: 'Artifact built', followup_scheduled: 'Follow-up scheduled',
};
export function label(value: unknown): string {
  const s = toText(value);
  if (!s) return '';
  if (LABELS[s]) return LABELS[s];
  const t = s.replace(/[_-]+/g, ' ').trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}
