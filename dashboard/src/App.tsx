// The shell: demo banner, header (brand, agent status, the main views, a small "More" menu), sign-in (live),
// realtime status, theme, toasts, and the views. Links inside the views follow the link policy: demo data never
// navigates anywhere; live links open in a new tab.
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react';
import type { DataAdapter } from './lib/adapter';
import { nextUp } from './lib/nextup';
import { fmtDateTime } from './lib/time';
import { emptyDb } from './lib/types';
import { AppProvider, MORE_TABS, TABS, useActions, useApp, useDb, useDerived, useRoute, useToasts, type AppState } from './store';
import { LinkPolicyContext, cx } from './ui/common';
import { ActivityView } from './views/Activity';
import { BoardView } from './views/Board';
import { BrainView } from './views/Brain';
import { DocumentsView } from './views/Documents';
import { LoginView } from './views/Login';
import { MatchesView } from './views/Matches';
import { NextUpView } from './views/NextUp';
import { OpportunityView } from './views/Opportunity';
import { AgentDot, useAgentStatus } from './views/parts';
import { SettingsView } from './views/Settings';
import { StatsView } from './views/Stats';

export type Theme = 'system' | 'light' | 'dark';
const THEME_KEY = 'jobpilot.theme';

export function applyTheme(t: Theme) {
  const el = document.documentElement;
  if (t === 'system') delete el.dataset.theme;
  else el.dataset.theme = t;
}

export function storedTheme(): Theme {
  try {
    const t = localStorage.getItem(THEME_KEY);
    return t === 'light' || t === 'dark' ? t : 'system';
  } catch {
    return 'system';
  }
}

function ThemeToggle({ initial }: { initial: Theme }) {
  const [theme, setTheme] = useState<Theme>(initial);
  useEffect(() => {
    applyTheme(theme);
    try { localStorage.setItem(THEME_KEY, theme); } catch { /* storage unavailable */ }
  }, [theme]);
  return (
    <label className="theme-toggle">
      <span className="sr-only">Theme</span>
      <select value={theme} onChange={(e) => setTheme(e.target.value as Theme)} aria-label="Theme">
        <option value="system">Auto theme</option>
        <option value="light">Light</option>
        <option value="dark">Dark</option>
      </select>
    </label>
  );
}

type User = { email: string | null; id: string } | null;

export function App({ adapter, initialTheme = 'system', selftest = false }: { adapter: DataAdapter; initialTheme?: Theme; selftest?: boolean }) {
  const [user, setUser] = useState<User | undefined>(adapter.auth ? undefined : null);
  useEffect(() => {
    if (!adapter.auth) return;
    let alive = true;
    adapter.auth.currentUser().then((u) => { if (alive) setUser(u); }, () => { if (alive) setUser(null); });
    const off = adapter.auth.onChange((u) => setUser(u));
    return () => { alive = false; off(); };
  }, [adapter]);

  const signedIn = !adapter.auth || !!user;
  const data = useDb(adapter, signedIn);
  const { toasts, push, dismiss } = useToasts();
  const { actions, busy } = useActions(adapter, data, push);
  const [route, nav] = useRoute();
  const { ix, vx, eff } = useDerived(data.db);
  const [now, setNow] = useState(() => adapter.now());
  useEffect(() => {
    const t = setInterval(() => setNow(adapter.now()), 30000);
    return () => clearInterval(t);
  }, [adapter]);
  // Re-read the clock whenever data changes, so "today" and due follow-ups include the latest writes.
  useEffect(() => { setNow(adapter.now()); }, [adapter, data.db]);

  const { replace } = data;
  useEffect(() => { if (adapter.auth && user === null) replace(emptyDb()); }, [adapter, user, replace]);

  const syntheticData = adapter.kind === 'demo' ? adapter.demo?.source().synthetic ?? true : false;
  const state: AppState = useMemo(() => ({
    adapter, db: data.db, ix, vx, eff, syntheticData, now, tz: eff.tz, route, nav, actions, busy, reload: data.reload, replaceDb: data.replace,
  }), [adapter, data.db, ix, vx, eff, syntheticData, now, route, nav, actions, busy, data.reload, data.replace]);
  const policy = useMemo(() => ({ syntheticData }), [syntheticData]);

  if (adapter.auth && user === undefined) return <main className="login"><p className="boot">Checking your session…</p></main>;
  if (adapter.auth && user === null) return <LoginView auth={adapter.auth} />;

  return (
    <AppProvider value={state}>
      <LinkPolicyContext.Provider value={policy}>
        <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus(); }}>Skip to content</a>
        {adapter.demo && <DemoBanner selftest={selftest} />}
        <Header user={user ?? null} realtime={data.realtime} initialTheme={initialTheme} onSignOut={() => adapter.auth!.signOut().catch((e) => push('error', String(e?.message ?? e)))} />
        {data.state === 'error' && (
          <div className="banner banner-error" role="alert">
            <span>Could not load your data: {data.error}</span>
            <button type="button" className="btn btn-sm" onClick={() => void data.reload()}>Try again</button>
          </div>
        )}
        <main id="main" className="main" data-view={route.tab} tabIndex={-1} aria-busy={data.state === 'loading'}>
          {data.state === 'loading' ? <p className="boot">Loading your data…</p> : (
            <>
              {route.tab === 'next' && <NextUpView />}
              {route.tab === 'board' && <BoardView />}
              {(route.tab === 'opp' || route.tab === 'company') && <OpportunityView key={`${route.tab}/${route.id}`} kind={route.tab} id={route.id} sub={route.sub} />}
              {route.tab === 'activity' && <ActivityView />}
              {route.tab === 'brain' && <BrainView />}
              {route.tab === 'settings' && <SettingsView />}
              {route.tab === 'matches' && <MatchesView />}
              {route.tab === 'documents' && <DocumentsView />}
              {route.tab === 'stats' && <StatsView />}
            </>
          )}
        </main>
        <div className="toasts" aria-live="polite">
          {toasts.map((t) => (
            <div key={t.id} className={'toast toast-' + t.kind} role={t.kind === 'error' ? 'alert' : 'status'}>
              <span className="badge-icon" aria-hidden="true">{t.kind === 'error' ? '✗' : '✓'}</span>
              <span className="grow">{t.text}</span>
              <button type="button" className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => dismiss(t.id)}>×</button>
            </div>
          ))}
        </div>
      </LinkPolicyContext.Provider>
    </AppProvider>
  );
}

function Header({ user, realtime, initialTheme, onSignOut }: { user: User; realtime: string; initialTheme: Theme; onSignOut: () => void }) {
  const { adapter, route, db, ix, vx, now, tz } = useApp();
  const s = useAgentStatus();
  const attention = useMemo(() => nextUp(db, ix, vx, now, tz).length, [db, ix, vx, now, tz]);
  const moreRef = useRef<HTMLDetailsElement>(null);
  useEffect(() => { moreRef.current?.removeAttribute('open'); }, [route]);
  const current = (id: string) => route.tab === id || (id === 'board' && (route.tab === 'opp' || route.tab === 'company'));
  const inMore = MORE_TABS.some((t) => t.id === route.tab);
  return (
    <header className="topbar">
      <div className="brand">
        <a href="#next" className="brand-name">JobPilot</a>
        <span className={adapter.kind === 'demo' ? 'mode-pill mode-demo' : 'mode-pill mode-live'}>{adapter.kind === 'demo' ? 'Demo' : 'Live'}</span>
        <AgentDot s={s} />
      </div>
      <nav className="tabs" aria-label="Views">
        {TABS.map((t) => (
          <a key={t.id} href={'#' + t.id} className="tab" aria-current={current(t.id) ? 'page' : undefined} data-tab={t.id}>
            {t.label}
            {t.id === 'next' && attention > 0 && <span className="tab-count" aria-label={`${attention} waiting for you`}>{attention}</span>}
          </a>
        ))}
        <details className={cx('more', inMore && 'more-current')} ref={moreRef}>
          <summary className="tab" aria-current={inMore ? 'page' : undefined}>More</summary>
          <ul className="more-panel">
            {MORE_TABS.map((t) => (
              <li key={t.id}><a href={'#' + t.id} aria-current={route.tab === t.id ? 'page' : undefined} data-tab={t.id}><span className="more-label">{t.label}</span><span className="meta">{t.hint}</span></a></li>
            ))}
          </ul>
        </details>
      </nav>
      <div className="top-actions">
        {adapter.kind === 'live' && <RealtimePill status={realtime} />}
        {adapter.kind === 'live' && user && (
          <>
            <span className="meta user-email">{user.email}</span>
            <button type="button" className="btn btn-sm" onClick={onSignOut}>Sign out</button>
          </>
        )}
        <ThemeToggle initial={initialTheme} />
      </div>
    </header>
  );
}

function RealtimePill({ status }: { status: string }) {
  const map: Record<string, [string, string]> = {
    SUBSCRIBED: ['rt-on', 'Live updates on'], connecting: ['rt-wait', 'Connecting…'], CHANNEL_ERROR: ['rt-off', 'Live updates lost, retrying'],
    TIMED_OUT: ['rt-off', 'Live updates timed out, retrying'], CLOSED: ['rt-off', 'Live updates off'],
  };
  const [cls, text] = map[status] ?? ['rt-wait', status];
  return <span className={'rt-pill ' + cls} role="status"><span className="rt-dot" aria-hidden="true" />{text}</span>;
}

function DemoBanner({ selftest }: { selftest: boolean }) {
  const { adapter, replaceDb, nav } = useApp();
  const [confirmReset, setConfirmReset] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const src = adapter.demo!.source();

  const onFile = useCallback(async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (file.size > 60 * 1024 * 1024) { setMsg('That file is over 60 MB; export fewer rows.'); return; }
    try {
      const raw = JSON.parse(await file.text());
      const { persisted } = adapter.demo!.load(raw, file.name);
      replaceDb(adapter.snapshot!());
      setMsg(persisted ? `Loaded ${file.name}.` : `Loaded ${file.name}. It is too large to keep in this browser, so it resets on reload.`);
      nav('next');
    } catch (ex) {
      setMsg(`Could not load ${file.name}: ${ex instanceof Error ? ex.message : String(ex)}`);
    }
  }, [adapter, replaceDb, nav]);

  return (
    <div className="demo-banner" role="region" aria-label="Demo mode">
      <span className="demo-tag">Demo</span>
      <span className="demo-text">
        {selftest ? 'Self-test running on the synthetic sample. ' : ''}
        {src.label}, as of {fmtDateTime(src.generatedAt, 'Asia/Kolkata')} IST. Nothing is sent and no agent runs here: approvals are recorded in this browser only.
        {src.synthetic ? ' Links are made up, so they are shown but do not open.' : ''}
      </span>
      <span className="demo-actions">
        <button type="button" className="btn btn-sm" onClick={() => fileRef.current?.click()}>Load demo.json…</button>
        <input ref={fileRef} type="file" accept=".json,application/json" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={onFile} />
        {confirmReset ? (
          <>
            <button type="button" className="btn btn-sm btn-danger" data-action="reset-confirm" onClick={() => { adapter.demo!.reset(); replaceDb(adapter.snapshot!()); setConfirmReset(false); setMsg('Demo reset to the bundled data.'); }}>Discard my edits</button>
            <button type="button" className="btn btn-sm" onClick={() => setConfirmReset(false)}>Keep</button>
          </>
        ) : (
          <button type="button" className="btn btn-sm" data-action="reset-demo" onClick={() => setConfirmReset(true)}>Reset demo</button>
        )}
      </span>
      {msg && <span className="demo-msg" role="status">{msg}</span>}
    </div>
  );
}
