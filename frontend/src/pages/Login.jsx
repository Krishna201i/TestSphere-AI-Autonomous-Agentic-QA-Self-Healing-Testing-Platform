import React, { useState } from 'react';
import { Eye, EyeOff, Github, RefreshCw } from 'lucide-react';
import { authMessage, useAuth } from '../state/Auth';
import { Logo } from '../components/TopNav';
import { API_BASE_LABEL } from '../services/api';

function Brand() {
  return (
    <div className="auth-brand">
      <Logo size={28} />
      <span className="brand-name">TestSphere</span>
    </div>
  );
}

/** One example of what a run reports: the same words and marks the run page uses. */
function SampleRun() {
  return (
    <figure className="auth-sample">
      <figcaption>An example run</figcaption>
      <p className="auth-sample-head"><span className="ok-text">48 of 49 tests passed</span>, <span className="healed-text">1 healed</span></p>
      <ul>
        <li>
          <span className="verdict-word healed">Healed</span>
          <span>Add the backpack to the cart
            <span className="heal-diff"><code className="heal-old">#buy-backpack</code><span aria-hidden="true">→</span>
              <span className="visually-hidden">replaced by</span><code className="heal-new">button.buy</code></span>
          </span>
        </li>
        <li>
          <span className="verdict-word failed">Failed</span>
          <span>The Add to cart button shows its label<span className="auth-sample-why">Expected “Add to cart”, the page said “Log in”.</span></span>
        </li>
        <li><span className="verdict-word passed">Passed</span><span>The cart keeps its items after a reload</span></li>
      </ul>
    </figure>
  );
}

function AuthShell({ children }) {
  return (
    <div className="auth-screen">
      <aside className="auth-aside" aria-label="About TestSphere">
        <Brand />
        <div className="auth-hero">
          <h2>See what your tests saw.</h2>
          <p>TestSphere tests your web app in a real browser, repairs a test when the page changes under it, and keeps a screenshot of every step.</p>
        </div>
        <SampleRun />
      </aside>
      <main className="auth-main">
        <div className="auth-mobile-brand"><Brand /></div>
        <div className="auth-card">
          {children}
        </div>
      </main>
    </div>
  );
}

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}

/** Shown instead of the dashboard while sign-in is loading, broken, or needed. */
export function AuthGate() {
  const auth = useAuth();
  if (auth.status === 'loading') {
    return (
      <div className="auth-center">
        <div className="auth-card">
          <Brand />
          <div className="empty" role="status">Connecting to TestSphere…</div>
        </div>
      </div>
    );
  }
  if (auth.status === 'offline' || auth.status === 'misconfigured') {
    return (
      <AuthShell>
        <div className="auth-heading">
          <h1>{auth.status === 'offline' ? 'Can’t reach TestSphere' : 'Sign-in isn’t set up on this server'}</h1>
          <p>{auth.status === 'offline'
            ? 'The server isn’t answering. Check your connection, then try again.'
            : 'The server requires sign-in but is missing its Supabase settings. Whoever runs it needs to add them.'}</p>
        </div>
        <div className="subbox small cell-wrap">{auth.error}</div>
        {auth.status === 'offline' && <p className="hint m-0">Server address: <span className="mono">{API_BASE_LABEL}</span></p>}
        <button type="button" className="btn" onClick={auth.retry}><RefreshCw size={16} /> Try again</button>
      </AuthShell>
    );
  }
  if (auth.status === 'recovery') return <NewPassword />;
  return <Login />;
}

/** Back from a password-reset email: choose the new password. */
function NewPassword() {
  const { updatePassword, signOut } = useAuth();
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function onSubmit(e) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await updatePassword(password);
    } catch (err) {
      setError(authMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell>
      <div className="auth-heading">
        <h1>Choose a new password</h1>
        <p>You’re signed in from the reset link. Pick the password you’ll use from now on.</p>
      </div>
      <form className="auth-form" onSubmit={onSubmit}>
        <label className="field">
          New password
          <input className="input auth-field" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            required minLength={6} autoComplete="new-password" aria-describedby="new-password-hint" />
          <span className="hint" id="new-password-hint">At least 6 characters.</span>
        </label>
        {error && <div className="error-text" role="alert">{error}</div>}
        <button type="submit" className="btn btn-primary btn-block auth-submit" disabled={busy}>
          {busy ? 'Saving…' : 'Save password'}
        </button>
      </form>
      <button type="button" className="link-btn small self-center" onClick={signOut}>Cancel and sign out</button>
    </AuthShell>
  );
}

/** "Trouble signing in?": shows exactly which piece of sign-in is broken. */
function Diagnostics() {
  const { diagnose } = useAuth();
  const [rows, setRows] = useState(null);
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      setRows(await diagnose());
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <span>Trouble signing in?{' '}
        <button type="button" className="link-btn" onClick={run} disabled={busy}>{busy ? 'Checking…' : 'Check the connection'}</button>
      </span>
      {rows && (
        <dl className="kv small auth-diag">
          {rows.map(([k, v]) => <React.Fragment key={k}><dt>{k}</dt><dd className="cell-wrap">{v}</dd></React.Fragment>)}
        </dl>
      )}
    </>
  );
}

const HEADINGS = {
  signin: 'Sign in to TestSphere',
  signup: 'Create your account',
  reset: 'Reset your password',
};

function Login() {
  const {
    signIn, signUp, signInWithGoogle, signInWithGitHub, resetPassword, notice: sessionNotice, clearNotice,
  } = useAuth();
  const [mode, setMode] = useState('signin'); // signin | signup | reset
  const [form, setForm] = useState({ name: '', email: '', password: '' });
  const [remember, setRemember] = useState(true);
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });

  async function attempt(fn) {
    setError(null);
    setNotice(null);
    clearNotice();
    setBusy(true);
    try {
      await fn();
    } catch (err) {
      setError(authMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e) {
    e.preventDefault();
    if (mode === 'signin') attempt(() => signIn(form.email, form.password, remember));
    else if (mode === 'signup') {
      attempt(async () => {
        const { confirmEmail } = await signUp(form.name, form.email, form.password);
        if (confirmEmail) setNotice(`Almost done: open the link we sent to ${form.email} to confirm your account, then sign in.`);
      });
    }
    else {
      attempt(async () => {
        await resetPassword(form.email);
        setNotice(`If an account exists for ${form.email}, a reset link is on its way.`);
      });
    }
  }

  function switchTo(next) {
    setMode(next);
    setError(null);
    setNotice(null);
  }

  const subtitle = {
    signin: <>New here? <button type="button" className="link-btn" onClick={() => switchTo('signup')}>Create an account</button></>,
    signup: <>Have an account? <button type="button" className="link-btn" onClick={() => switchTo('signin')}>Sign in</button></>,
    reset: 'Enter your account’s email. We’ll send you a link to choose a new password.',
  }[mode];
  return (
    <AuthShell>
      <div className="auth-heading">
        <h1>{HEADINGS[mode]}</h1>
        <p>{subtitle}</p>
      </div>
      {sessionNotice && <div className="subbox small cell-wrap bad-text" role="alert">{sessionNotice}</div>}

      {(mode === 'signin' || mode === 'signup') && (
        <>
          <div className="auth-providers">
            <button type="button" className="btn auth-provider" aria-label="Continue with Google" disabled={busy}
              onClick={() => attempt(signInWithGoogle)}>
              <GoogleMark /> Google
            </button>
            <button type="button" className="btn auth-provider" aria-label="Continue with GitHub" disabled={busy}
              onClick={() => attempt(signInWithGitHub)}>
              <Github size={18} aria-hidden="true" /> GitHub
            </button>
          </div>
          <div className="auth-or"><span>or use your email</span></div>
        </>
      )}

      <form className="auth-form" onSubmit={onSubmit}>
        {mode === 'signup' && (
          <label className="field">
            <span>Name <span className="muted">(optional)</span></span>
            <input className="input auth-field" value={form.name} onChange={set('name')} autoComplete="name" maxLength={80} />
          </label>
        )}
        <label className="field">
          Email
          <input className="input auth-field" type="email" value={form.email} onChange={set('email')} autoComplete="email" required
            placeholder="you@company.com" />
        </label>
        {mode !== 'reset' && (
          <div className="field">
            <span className="row-between">
              <label htmlFor="auth-password">Password</label>
              {mode === 'signin' && (
                <button type="button" className="link-btn small" onClick={() => switchTo('reset')}>Forgot password?</button>
              )}
            </span>
            <span className="auth-input">
              <input id="auth-password" className="input auth-field" type={showPassword ? 'text' : 'password'} value={form.password}
                onChange={set('password')} required minLength={mode === 'signup' ? 6 : undefined}
                autoComplete={mode === 'signup' ? 'new-password' : 'current-password'}
                aria-describedby={mode === 'signup' ? 'auth-password-hint' : undefined} />
              <button type="button" className="auth-reveal" onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? 'Hide password' : 'Show password'} aria-pressed={showPassword}>
                {showPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
              </button>
            </span>
            {mode === 'signup' && <span className="hint" id="auth-password-hint">At least 6 characters.</span>}
          </div>
        )}
        {mode === 'signin' && (
          <label className="auth-check">
            <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} /> Keep me signed in
          </label>
        )}
        {error && <div className="error-text" role="alert">{error}</div>}
        {notice && <div className="ok-text small" role="status">{notice}</div>}
        <button type="submit" className="btn btn-primary btn-block auth-submit" disabled={busy}>
          {mode === 'signin' && (busy ? 'Signing in…' : 'Sign in')}
          {mode === 'signup' && (busy ? 'Creating account…' : 'Create account')}
          {mode === 'reset' && (busy ? 'Sending…' : 'Send reset link')}
        </button>
      </form>

      {mode === 'reset' && (
        <button type="button" className="link-btn small self-center" onClick={() => switchTo('signin')}>Back to sign in</button>
      )}
      <footer className="auth-foot">
        <p>By {mode === 'signup' ? 'creating an account' : 'signing in'}, you agree to{' '}
          <button type="button" className="link-btn" onClick={() => { window.location.hash = '/privacy'; }}>how we handle your data</button>.
        </p>
        <Diagnostics />
      </footer>
    </AuthShell>
  );
}
