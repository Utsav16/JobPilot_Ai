// Live mode sign-in: email + password (Supabase Auth). The session is stored by supabase-js in localStorage.
import { useState, type FormEvent } from 'react';
import type { AuthApi } from '../lib/adapter';

export function LoginView({ auth }: { auth: AuthApi }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password) { setErr('Enter your email and password.'); return; }
    setBusy(true);
    setErr(null);
    try {
      await auth.signIn(email.trim(), password);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
      setPassword('');
    }
  };
  return (
    <main className="login">
      <form className="card login-card" onSubmit={submit} aria-labelledby="login-h">
        <h1 id="login-h">JobPilot</h1>
        <p className="meta">Sign in with your Supabase account. Row-level security shows you only your own data.</p>
        <label className="field">
          <span className="field-label">Email</span>
          <input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label className="field">
          <span className="field-label">Password</span>
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {err && <p className="field-error" role="alert">{err}</p>}
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
    </main>
  );
}
