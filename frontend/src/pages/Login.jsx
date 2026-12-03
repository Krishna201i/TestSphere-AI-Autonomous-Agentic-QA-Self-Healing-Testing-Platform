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

function MicrosoftMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 23 23" aria-hidden="true">
      <path fill="#F25022" d="M1 1h10v10H1z" />
      <path fill="#7FBA00" d="M12 1h10v10H12z" />
      <path fill="#00A4EF" d="M1 12h10v10H1z" />
      <path fill="#FFB900" d="M12 12h10v10H12z" />
    </svg>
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
            : 'The server requires sign-in but is missing its Firebase settings. Whoever runs it needs to add them.'}</p>
        </div>
        <div className="subbox small cell-wrap">{auth.error}</div>
        {auth.status === 'offline' && <p className="hint m-0">Server address: <span className="mono">{API_BASE_LABEL}</span></p>}
        <button type="button" className="btn" onClick={auth.retry}><RefreshCw size={16} /> Try again</button>
      </AuthShell>
    );
  }
  return <Login />;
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
  phone: 'Sign in with your phone',
};

function Login() {
  const {
    signIn, signUp, signInWithGoogle, signInWithGitHub, signInWithMicrosoft, resetPassword, signInAsGuest, sendPhoneCode,
    confirmPhoneCode,
    linkNeeded, notice: sessionNotice, clearNotice,
  } = useAuth();
  const [mode, setMode] = useState('signin'); // signin | signup | reset | phone
  const [form, setForm] = useState({ name: '', email: '', password: '', phone: '', code: '' });
  const [codeSent, setCodeSent] = useState(false);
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

  function onPhoneSubmit(e) {
    e.preventDefault();
    if (codeSent) {
      attempt(() => confirmPhoneCode(form.code));
    } else {
      attempt(async () => {
        await sendPhoneCode(form.phone, 'phone-send');
        setCodeSent(true);
        setNotice(`Code sent to ${form.phone}.`);
      });
    }
  }

  function onSubmit(e) {
    e.preventDefault();
    if (mode === 'signin') attempt(() => signIn(form.email, form.password, remember));
    else if (mode === 'signup') attempt(() => signUp(form.name, form.email, form.password));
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
    setCodeSent(false);
  }

  const subtitle = {
    signin: <>New here? <button type="button" className="link-btn" onClick={() => switchTo('signup')}>Create an account</button></>,
    signup: <>Have an account? <button type="button" className="link-btn" onClick={() => switchTo('signin')}>Sign in</button></>,
    reset: 'Enter your account’s email. We’ll send you a link to choose a new password.',
    phone: 'We’ll text you a 6-digit code.',
  }[mode];
  return (
    <AuthShell>
      <div className="auth-heading">
        <h1>{HEADINGS[mode]}</h1>
        <p>{subtitle}</p>
      </div>
      {sessionNotice && <div className="subbox small cell-wrap bad-text" role="alert">{sessionNotice}</div>}

      {linkNeeded && (
        <div className="subbox small cell-wrap" role="status">
          <b>This email already has a TestSphere account.</b> Sign in the way you first did (usually Google) and GitHub
          is added to it, so either works from then on.
          <button type="button" className="btn btn-primary btn-block mt-2" disabled={busy} onClick={() => attempt(signInWithGoogle)}>
            <GoogleMark /> Continue with Google to add GitHub
          </button>
        </div>
      )}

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
            <button type="button" className="btn auth-provider" aria-label="Continue with Microsoft" disabled={busy}
              onClick={() => attempt(signInWithMicrosoft)}>
              <MicrosoftMark /> Microsoft
            </button>
          </div>
          <div className="auth-or"><span>or use your email</span></div>
        </>
      )}

      {mode === 'phone' && (
        <form className="auth-form" onSubmit={onPhoneSubmit}>
          <label className="field">
            Phone number
            <input className="input auth-field" type="tel" value={form.phone} onChange={set('phone')} autoComplete="tel" required
              placeholder="+91 98765 43210" disabled={codeSent} />
            <span className="hint">With the country code.</span>
          </label>
          {codeSent && (
            <label className="field">
              6-digit code
              <input className="input auth-field" inputMode="numeric" value={form.code} onChange={set('code')} required
                autoComplete="one-time-code" maxLength={6} />
            </label>
          )}
          {error && <div className="error-text" role="alert">{error}</div>}
          {notice && <div className="ok-text small" role="status">{notice}</div>}
          <button type="submit" id="phone-send" className="btn btn-primary btn-block auth-submit" disabled={busy}>
            {codeSent ? (busy ? 'Checking…' : 'Sign in') : (busy ? 'Sending…' : 'Send code')}
          </button>
          {codeSent && <button type="button" className="link-btn small" onClick={() => switchTo('phone')}>Use another number</button>}
        </form>
      )}

      {mode !== 'phone' && (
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
      )}

      {(mode === 'reset' || mode === 'phone') && (
        <button type="button" className="link-btn small self-center" onClick={() => switchTo('signin')}>Back to sign in</button>
      )}
      {(mode === 'signin' || mode === 'signup') && (
        <ul className="auth-alt">
          <li><button type="button" className="link-btn" disabled={busy} onClick={() => switchTo('phone')}>Use a phone number instead</button></li>
          {mode === 'signin' && (
            <li>
              <button type="button" className="link-btn" disabled={busy} onClick={() => attempt(signInAsGuest)}>Try it as a guest</button>
              <span className="hint">No account needed. Your work is deleted when you sign out.</span>
            </li>
          )}
        </ul>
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
