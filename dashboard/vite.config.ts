/// <reference types="vitest/config" />
// Builds dist/index.html that opens from file:// with no server (the owner double-clicks it):
// one classic IIFE script (browsers refuse ES modules on file:// pages), one stylesheet, and a strict CSP.
//
//   npm run build:demo   VITE_MODE=demo  DemoAdapter, CSP connect-src 'none'. Data: public/demo.json when it holds v2
//                        data (an `opportunities` table with rows; from `python -I -m jobpilot export --out
//                        dashboard/public/demo.json`), else the bundled synthetic v2 sample (fixtures/demo.v2.sample.json).
//                        JOBPILOT_DEMO_DATA=export|sample forces one. The data is inlined at build time: file:// pages
//                        cannot fetch files.
//   npm run build:live   VITE_MODE=live  SupabaseAdapter with VITE_SUPABASE_URL + VITE_SUPABASE_ANON_KEY only;
//                        CSP connect-src = that project's https and wss origins.
import { defineConfig, loadEnv, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

type AppMode = 'demo' | 'live';
const root = fileURLToPath(new URL('.', import.meta.url));
const at = (p: string) => fileURLToPath(new URL(p, import.meta.url)).replace(/\\/g, '/');

function appModeOf(mode: string): AppMode {
  const m = process.env.VITE_MODE || mode;
  return m === 'live' ? 'live' : 'demo'; // plain `vite build`, tests and anything unknown get the safe demo build
}

/** https://<host> only (no path, query or credentials), or throws. */
function supabaseOrigin(raw: string | undefined): string {
  if (!raw) throw new Error('build:live needs VITE_SUPABASE_URL (e.g. https://abcdefghijklmnopqrst.supabase.co) in dashboard/.env.live or the environment.');
  let u: URL;
  try { u = new URL(raw); } catch { throw new Error(`VITE_SUPABASE_URL is not a URL: ${raw}`); }
  if (u.protocol !== 'https:' || u.username || u.password || (u.pathname !== '/' && u.pathname !== '') || u.search || u.hash) {
    throw new Error('VITE_SUPABASE_URL must be a bare https origin such as https://<project>.supabase.co');
  }
  return u.origin;
}

/** Refuses anything but an anon/publishable key, so a service-role key can never end up in the bundle. */
function assertAnonKey(key: string | undefined): void {
  if (!key) throw new Error('build:live needs VITE_SUPABASE_ANON_KEY (the anon / publishable key, never the service-role key).');
  if (key.startsWith('sb_secret_')) throw new Error('VITE_SUPABASE_ANON_KEY is a secret key. Use the publishable (anon) key.');
  if (key.startsWith('sb_publishable_')) return;
  const parts = key.split('.');
  if (parts.length !== 3) throw new Error('VITE_SUPABASE_ANON_KEY does not look like a Supabase anon key.');
  let payload: { role?: string };
  try { payload = JSON.parse(Buffer.from(parts[1], 'base64url').toString('utf8')); } catch { throw new Error('VITE_SUPABASE_ANON_KEY is not a valid JWT.'); }
  if (payload.role !== 'anon') throw new Error(`VITE_SUPABASE_ANON_KEY has role "${payload.role}"; only the anon key may be bundled.`);
}

function csp(mode: AppMode, origin: string | null): string {
  const connect = mode === 'live' && origin ? `${origin} ${origin.replace(/^https:/, 'wss:')}` : "'none'";
  return [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "font-src 'self'",
    `connect-src ${connect}`,
    "worker-src 'none'",
    "frame-src 'none'",
    "manifest-src 'none'",
    "media-src 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
  ].join('; ');
}

// Browsers refuse ES-module scripts on pages opened from disk. One classic deferred script (and no crossorigin
// attributes) makes dist/index.html work by double-click. The CSP is added at build time only.
function classicScriptAndCsp(policy: string): Plugin {
  return {
    name: 'jobpilot-classic-script-csp',
    apply: 'build',
    enforce: 'post',
    transformIndexHtml(html) {
      const out = html
        .replace('<meta charset="utf-8">', `<meta charset="utf-8">\n  <meta http-equiv="Content-Security-Policy" content="${policy}">`)
        .replace(/<script type="module" crossorigin src="([^"]+)"><\/script>/g, '<script defer src="$1"></script>')
        .replace(/<link rel="stylesheet" crossorigin href=/g, '<link rel="stylesheet" href=');
      if (!out.includes('Content-Security-Policy') || out.includes('type="module"')) throw new Error('index.html transform failed (CSP or classic script).');
      return out;
    },
  };
}

// virtual:demo-data   → public/demo.json (demo builds, when present) or null
// virtual:live-adapter → the real SupabaseAdapter (live builds) or a stub (demo builds: no supabase-js in the bundle)
function virtualModules(mode: AppMode): Plugin {
  const ids = { data: 'virtual:demo-data', live: 'virtual:live-adapter' };
  return {
    name: 'jobpilot-virtual-modules',
    resolveId(id) {
      if (id === ids.data || id === ids.live) return '\0' + id;
      return null;
    },
    load(id) {
      if (id === '\0' + ids.data) {
        const file = at('./public/demo.json');
        if (mode !== 'demo' || !existsSync(file)) return 'export default null;';
        this.addWatchFile(file);
        const data = JSON.parse(readFileSync(file, 'utf8'));
        const choice = process.env.JOBPILOT_DEMO_DATA;
        const hasV2 = Array.isArray(data?.tables?.opportunities) && data.tables.opportunities.length > 0;
        if (choice === 'sample' || (choice !== 'export' && !hasV2)) {
          this.warn('public/demo.json has no v2 tables yet (no opportunities): using the synthetic v2 sample. Set JOBPILOT_DEMO_DATA=export to use it anyway.');
          return 'export default null;';
        }
        for (const c of data?.tables?.chunks ?? []) delete c.embedding; // 768 floats per chunk; never displayed
        return `export default JSON.parse(${JSON.stringify(JSON.stringify(data))});`;
      }
      if (id === '\0' + ids.live) {
        if (mode === 'live') return `export { createLiveAdapter } from ${JSON.stringify(at('./src/lib/supabaseAdapter.ts'))};`;
        return 'export function createLiveAdapter() { throw new Error("This is a demo build: no live adapter."); }';
      }
      return null;
    },
  };
}

// Last line of defence: fail the build if a service-role JWT or a secret key made it into the output.
function noSecretsInBundle(): Plugin {
  return {
    name: 'jobpilot-no-secrets',
    apply: 'build',
    generateBundle(_opts, bundle) {
      for (const [name, chunk] of Object.entries(bundle)) {
        const code = chunk.type === 'chunk' ? chunk.code : typeof chunk.source === 'string' ? chunk.source : '';
        const jwts = code.match(/eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g) ?? [];
        for (const t of jwts) {
          let role = '';
          try { role = JSON.parse(Buffer.from(t.split('.')[1], 'base64url').toString('utf8')).role ?? ''; } catch { /* not a JWT */ }
          if (role && role !== 'anon') this.error(`${name} contains a JWT with role "${role}". Refusing to build.`);
        }
        if (/sb_secret_[A-Za-z0-9_-]{8,}/.test(code)) this.error(`${name} contains a Supabase secret key. Refusing to build.`);
      }
    },
  };
}

export default defineConfig(({ mode, command }) => {
  const appMode = appModeOf(mode);
  const env = loadEnv(mode, root, ['VITE_SUPABASE_URL', 'VITE_SUPABASE_ANON_KEY']);
  let origin: string | null = null;
  if (appMode === 'live' && command === 'build') {
    origin = supabaseOrigin(env.VITE_SUPABASE_URL);
    assertAnonKey(env.VITE_SUPABASE_ANON_KEY);
  }
  return {
    base: './',
    publicDir: false, // public/demo.json is inlined above, never copied next to the page
    envPrefix: ['VITE_SUPABASE_URL', 'VITE_SUPABASE_ANON_KEY'],
    define: { __APP_MODE__: JSON.stringify(appMode) },
    plugins: [react(), virtualModules(appMode), classicScriptAndCsp(csp(appMode, origin)), noSecretsInBundle()],
    build: {
      outDir: 'dist',
      emptyOutDir: true,
      modulePreload: false,
      cssCodeSplit: false, // one stylesheet file: an injected <style> tag would break style-src 'self'
      assetsInlineLimit: 0, // no data: URLs (img-src/font-src are 'self' only)
      sourcemap: false,
      chunkSizeWarningLimit: 2500, // one file on purpose: React + the bundled synthetic v2 sample (~0.7 MB) + an export
      rolldownOptions: {
        output: {
          format: 'iife',
          entryFileNames: 'assets/app.js',
          assetFileNames: 'assets/[name][extname]',
        },
      },
    },
    test: {
      include: ['tests/**/*.test.ts'],
      environment: 'node',
    },
  };
});
