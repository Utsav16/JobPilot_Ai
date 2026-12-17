// Keyword search shared by both adapters. The `match_chunks` RPC needs a query embedding, which the browser cannot
// make (and the Edge Function cannot either), so the dashboard matches words with ILIKE and says so in the UI.
import type { SearchHit } from './adapter';

const STOP = new Set(['a', 'an', 'and', 'are', 'as', 'at', 'be', 'by', 'for', 'from', 'how', 'i', 'in', 'is', 'it', 'me', 'my', 'of', 'on', 'or', 'the', 'to', 'was', 'what', 'with', 'you']);

/** Lower-case search terms: letters/digits plus . + # - inside a word; no LIKE wildcards; at most 6. */
export function searchTerms(text: string): string[] {
  const raw = text.toLowerCase().match(/[\p{L}\p{N}][\p{L}\p{N}.+#-]*/gu) ?? [];
  const out: string[] = [];
  for (const t of raw) {
    const w = t.replace(/[.-]+$/, '');
    if (w.length < 2 || STOP.has(w) || out.includes(w)) continue;
    out.push(w);
    if (out.length === 6) break;
  }
  return out;
}

/** ILIKE pattern for one term, escaping LIKE metacharacters (terms never contain them, but be strict). */
export function likePattern(term: string): string {
  return '%' + term.replace(/[\\%_]/g, (c) => '\\' + c) + '%';
}

function occurrences(haystack: string, needle: string): number {
  let n = 0;
  let i = haystack.indexOf(needle);
  while (i !== -1) {
    n++;
    i = haystack.indexOf(needle, i + needle.length);
  }
  return n;
}

/** Score = distinct terms matched × 10 + total occurrences (capped). 0 = no term matched. */
export function keywordScore(content: string, title: string, terms: string[]): number {
  const c = content.toLowerCase();
  const t = title.toLowerCase();
  let distinct = 0;
  let total = 0;
  for (const term of terms) {
    const n = occurrences(c, term) + occurrences(t, term) * 2;
    if (n > 0) distinct++;
    total += Math.min(n, 5);
  }
  return distinct === 0 ? 0 : distinct * 10 + total;
}

export function rankHits(hits: SearchHit[], k: number): SearchHit[] {
  return hits.filter((h) => h.score > 0).sort((a, b) => b.score - a.score || a.chunk_id - b.chunk_id).slice(0, k);
}

/** Splits text into plain and highlighted runs for rendering as React text (no HTML). */
export function highlightRuns(text: string, terms: string[]): { text: string; hit: boolean }[] {
  if (!terms.length || !text) return [{ text, hit: false }];
  const lower = text.toLowerCase();
  const marks: [number, number][] = [];
  for (const term of terms) {
    let i = lower.indexOf(term);
    while (i !== -1) {
      marks.push([i, i + term.length]);
      i = lower.indexOf(term, i + term.length);
    }
  }
  if (!marks.length) return [{ text, hit: false }];
  marks.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const m of marks) {
    const last = merged[merged.length - 1];
    if (last && m[0] <= last[1]) last[1] = Math.max(last[1], m[1]);
    else merged.push([...m]);
  }
  const runs: { text: string; hit: boolean }[] = [];
  let pos = 0;
  for (const [s, e] of merged) {
    if (s > pos) runs.push({ text: text.slice(pos, s), hit: false });
    runs.push({ text: text.slice(s, e), hit: true });
    pos = e;
  }
  if (pos < text.length) runs.push({ text: text.slice(pos), hit: false });
  return runs;
}
