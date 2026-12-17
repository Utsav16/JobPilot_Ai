// Loads a demo.json (CONTRACTS §7) defensively: unknown tables are ignored, JSON columns that arrive as strings are
// parsed, 0/1 booleans become booleans, and chunk embeddings are dropped (the dashboard never needs them).
import { BOOL_COLUMNS, JSON_COLUMNS, TABLES, type DemoDataset, type TableName } from './types';
import { isRecord } from './safe';

export class DatasetError extends Error {}

function parseJsonish(v: unknown): unknown {
  if (typeof v !== 'string') return v;
  const s = v.trim();
  if (!(s.startsWith('{') || s.startsWith('['))) return v;
  try {
    return JSON.parse(s);
  } catch {
    return v;
  }
}

function toBool(v: unknown): unknown {
  if (v === 0 || v === '0' || v === 'false') return false;
  if (v === 1 || v === '1' || v === 'true') return true;
  return v;
}

export function normalizeDataset(raw: unknown): DemoDataset {
  if (!isRecord(raw)) throw new DatasetError('demo.json must be a JSON object.');
  if (!isRecord(raw.tables)) throw new DatasetError('demo.json has no "tables" object (expected {"generated_at", "owner_id", "tables": {…}}).');
  const tables: Record<string, Record<string, unknown>[]> = {};
  for (const t of TABLES) {
    const rows = raw.tables[t];
    if (rows === undefined) { tables[t] = []; continue; }
    if (!Array.isArray(rows)) throw new DatasetError(`tables.${t} must be a list of rows.`);
    const jsonCols = JSON_COLUMNS[t as TableName] ?? [];
    const boolCols = BOOL_COLUMNS[t as TableName] ?? [];
    tables[t] = rows.filter(isRecord).map((r) => {
      const row: Record<string, unknown> = { ...r };
      for (const c of jsonCols) if (c in row) row[c] = parseJsonish(row[c]);
      for (const c of boolCols) if (c in row) row[c] = toBool(row[c]);
      if (t === 'chunks') delete row.embedding;
      return row;
    });
  }
  const generatedAt = typeof raw.generated_at === 'string' && Number.isFinite(Date.parse(raw.generated_at)) ? raw.generated_at : new Date().toISOString();
  const owner = typeof raw.owner_id === 'string' && raw.owner_id ? raw.owner_id : 'demo-owner';
  return { generated_at: generatedAt, owner_id: owner, tables: tables as DemoDataset['tables'], note: typeof raw.note === 'string' ? raw.note : undefined };
}
