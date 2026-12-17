// Shared test helpers: the synthetic sample as a Db, and a DemoAdapter on in-memory storage.
import sample from '../fixtures/demo.sample.json';
import sampleV2 from '../fixtures/demo.v2.sample.json';
import { normalizeDataset } from '../src/lib/dataset';
import { DemoAdapter, memoryStorage, type StorageLike } from '../src/lib/demoAdapter';
import { TABLES, type Db, type DemoDataset } from '../src/lib/types';

export const SAMPLE = sample as unknown as DemoDataset;
export const SAMPLE_NOW = new Date(SAMPLE.generated_at); // 2026-12-16 11:00 IST
export const TZ = 'Asia/Kolkata';

export function sampleDb(mutate?: (ds: DemoDataset) => void): Db {
  const ds = normalizeDataset(JSON.parse(JSON.stringify(sample)));
  mutate?.(ds);
  const db = {} as Record<string, unknown[]>;
  for (const t of TABLES) db[t] = (ds.tables[t] ?? []) as unknown[];
  return db as unknown as Db;
}

/** A DemoAdapter on the sample; `at` moves the demo clock (generated_at) and `mutate` edits the data first. */
export function demo(opts: { at?: string; mutate?: (ds: DemoDataset) => void; storage?: StorageLike } = {}): DemoAdapter {
  const ds = JSON.parse(JSON.stringify(sample)) as DemoDataset;
  if (opts.at) ds.generated_at = opts.at;
  opts.mutate?.(ds);
  return new DemoAdapter(ds, { storage: opts.storage ?? memoryStorage(), clock: () => 0 }); // frozen demo clock
}

// ---- v2: the synthetic agent world (fixtures/demo.v2.sample.json, from scripts/make-sample-v2.mjs)
export const SAMPLE_V2 = sampleV2 as unknown as DemoDataset;
export const V2_NOW = new Date(SAMPLE_V2.generated_at);

export function sampleV2Db(mutate?: (ds: DemoDataset) => void): Db {
  const ds = normalizeDataset(JSON.parse(JSON.stringify(sampleV2)));
  mutate?.(ds);
  const db = {} as Record<string, unknown[]>;
  for (const t of TABLES) db[t] = (ds.tables[t] ?? []) as unknown[];
  return db as unknown as Db;
}

export function demoV2(opts: { at?: string; mutate?: (ds: DemoDataset) => void; storage?: StorageLike } = {}): DemoAdapter {
  const ds = JSON.parse(JSON.stringify(sampleV2)) as DemoDataset;
  if (opts.at) ds.generated_at = opts.at;
  opts.mutate?.(ds);
  return new DemoAdapter(ds, { storage: opts.storage ?? memoryStorage(), clock: () => 0 });
}
