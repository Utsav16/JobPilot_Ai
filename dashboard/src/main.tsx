// Entry point. Picks the adapter for this build (demo or live), applies the theme and renders synchronously, so
// the first paint (and a headless screenshot) already shows data. ?selftest=1 runs the self-test on the synthetic
// v2 sample. URL options (also separable with ';' because Firefox --screenshot URLs cannot contain '&'):
//   ?selftest=1   ?theme=dark|light   ?tab=board   ?tab=opp/9/people   or a hash such as #opp/9
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import demoData from 'virtual:demo-data';
import { createLiveAdapter } from 'virtual:live-adapter';
import sample from '../fixtures/demo.v2.sample.json';
import { App, applyTheme, storedTheme, type Theme } from './App';
import type { DataAdapter } from './lib/adapter';
import { DemoAdapter, memoryStorage } from './lib/demoAdapter';
import { runSelftest } from './selftest';
import './styles.css';

function params(): Map<string, string> {
  const m = new Map<string, string>();
  for (const part of location.search.replace(/^\?/, '').split(/[&;]/)) {
    if (!part) continue;
    const [k, v = ''] = part.split('=');
    try { m.set(decodeURIComponent(k), decodeURIComponent(v)); } catch { /* ignore malformed */ }
  }
  return m;
}

function showFatal(root: HTMLElement, message: string) {
  root.textContent = '';
  const p = document.createElement('p');
  p.className = 'boot boot-error';
  p.textContent = message;
  root.appendChild(p);
}

const p = params();
const selftest = p.get('selftest') === '1';
const themeParam = p.get('theme');
const theme: Theme = themeParam === 'dark' || themeParam === 'light' ? themeParam : storedTheme();
applyTheme(theme);
const tabParam = p.get('tab');
if (tabParam && /^[a-z]+(\/\d+(\/[a-z_]+)?)?$/.test(tabParam) && !location.hash) location.hash = '#' + tabParam;

const rootEl = document.getElementById('root')!;
let adapter: DataAdapter | null = null;
try {
  if (selftest) {
    adapter = new DemoAdapter(sample, { storage: memoryStorage(), label: 'Synthetic sample (self-test, nothing saved)' });
  } else if (__APP_MODE__ === 'live') {
    adapter = createLiveAdapter();
  } else {
    try {
      adapter = demoData ? new DemoAdapter(demoData, { label: 'demo.json from your export' }) : new DemoAdapter(sample, { label: 'Synthetic sample' });
    } catch (e) {
      console.error('demo.json could not be loaded; using the synthetic sample', e);
      adapter = new DemoAdapter(sample, { label: 'Synthetic sample (demo.json was unreadable)' });
    }
  }
} catch (e) {
  showFatal(rootEl, `JobPilot could not start: ${e instanceof Error ? e.message : String(e)}`);
}

if (adapter) {
  const root = createRoot(rootEl);
  const a = adapter;
  flushSync(() => root.render(<App adapter={a} initialTheme={theme} selftest={selftest} />));
  if (selftest) void runSelftest(a as DemoAdapter);
}
