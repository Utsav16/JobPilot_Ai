// The writer/checker results stored in outreach.checks (CONTRACTS §6), read defensively. Every field is optional
// because a row may predate the checker.
import { asStringArray, countWords, num } from './safe';
import type { Checks, Outreach } from './types';

export function readOutreachChecks(o: Pick<Outreach, 'checks' | 'body'>) {
  const c = (o.checks && typeof o.checks === 'object' ? o.checks : {}) as Checks;
  const present = Object.keys(c).length > 0;
  const unsupported = asStringArray(c.facts?.unsupported);
  const unsourced = asStringArray(c.them?.unsourced);
  const rubric = num(c.rubric?.score);
  const notes = asStringArray(c.rubric?.notes);
  const checkedWords = num(c.length_words);
  const words = countWords(o.body);
  const factsOk = c.facts?.ok === undefined ? null : c.facts.ok === true && unsupported.length === 0;
  const themOk = c.them?.ok === undefined ? null : c.them.ok === true && unsourced.length === 0;
  const allOk = present && c.ok !== false && factsOk !== false && themOk !== false;
  return { present, unsupported, unsourced, rubric, notes, checkedWords, words, factsOk, themOk, allOk, editedSinceCheck: checkedWords !== null && checkedWords !== words };
}
