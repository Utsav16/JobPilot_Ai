/// <reference types="vite/client" />

/** 'demo' or 'live', fixed at build time (see vite.config.ts). */
declare const __APP_MODE__: 'demo' | 'live';

interface ImportMetaEnv {
  readonly VITE_SUPABASE_URL?: string;
  readonly VITE_SUPABASE_ANON_KEY?: string;
}

declare module 'virtual:demo-data' {
  const data: unknown;
  export default data;
}

declare module 'virtual:live-adapter' {
  import type { DataAdapter } from './lib/adapter';
  export function createLiveAdapter(): DataAdapter;
}
