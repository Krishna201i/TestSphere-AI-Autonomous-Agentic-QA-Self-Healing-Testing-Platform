/**
 * Sign-in state for the dashboard (Supabase Auth).
 *
 * The backend says whether sign-in is required and hands over the public
 * Supabase config (project URL and publishable key) via /api/system, so the
 * same build works against a local backend (sign-in off, single local user)
 * and production.
 *
 * Google and GitHub sign-in are full-page redirects (PKCE): the page leaves
 * for the provider and comes back with a code the client exchanges for a
 * session.  What the dashboard was doing before it left (the page it was on,
 * a GitHub connection in progress) is kept in sessionStorage meanwhile.
 *
 * status: loading | offline | misconfigured | signedOut | recovery | signedIn
 *   recovery: back from a password-reset email, choosing a new password
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { createClient } from '@supabase/supabase-js';
import { API_BASE_LABEL, configureAuth, getMe, getSystem, probeHealth, recordLogin } from '../services/api';
import { clearSavedWorkspaces } from './Workspace';

const AuthContext = createContext(null);

const LOCAL_USER = { uid: 'local-dev', email: null, name: 'Local developer', photo: null, provider: 'local' };

// sessionStorage keys that survive the round trip to Google / GitHub
const RETURN_HASH = 'testsphere.auth.returnHash';
const LOGIN_PENDING = 'testsphere.auth.loginPending';
const GITHUB_CONNECT = 'testsphere.auth.githubConnect';
// localStorage: "Keep me signed in" (absent = yes)
const REMEMBER = 'testsphere.auth.remember';

const AUTH_ERRORS = {
  invalid_credentials: 'Wrong email or password.',
  email_not_confirmed: 'Confirm your email first: open the link we sent you, then sign in.',
  user_already_exists: 'An account with this email already exists. Sign in instead.',
  email_exists: 'An account with this email already exists. Sign in instead.',
  same_password: 'Choose a password different from your current one.',
  email_address_invalid: 'That email address is not valid.',
  validation_failed: 'Check the email and password and try again.',
  over_email_send_rate_limit: 'Too many emails sent. Wait a few minutes and try again.',
  over_request_rate_limit: 'Too many attempts. Wait a minute and try again.',
  provider_disabled: 'This sign-in method is turned off. Enable it in Supabase → Authentication → Sign In / Providers.',
  signup_disabled: 'New accounts are not accepted on this server.',
  manual_linking_disabled:
    'Connecting GitHub to an account needs "Allow manual linking" (Supabase → Authentication → Sign In / Providers). '
    + 'Until then, paste a GitHub token below.',
  identity_already_exists:
    'This GitHub login already belongs to another TestSphere account. Sign in with GitHub to use that account, '
    + 'or paste a GitHub token below instead.',
  session_expired: 'Your session expired. Sign in again.',
  refresh_token_not_found: 'Your session expired. Sign in again.',
  bad_oauth_state: 'The sign-in window was opened twice or took too long. Try again.',
  flow_state_expired: 'The sign-in took too long. Try again.',
  flow_state_not_found: 'The sign-in was started in another browser or tab. Try again here.',
};

export function authMessage(err) {
  const known = AUTH_ERRORS[err?.code];
  if (known) return known;
  if (err?.name === 'AuthRetryableFetchError' || /failed to fetch|network/i.test(err?.message || '')) {
    return 'Cannot reach the sign-in service. Check your internet connection.';
  }
  return err?.message || 'Sign-in failed.';
}

function toUser(u) {
  const meta = u.user_metadata || {};
  return {
    uid: u.id,
    email: u.email || null,
    name: meta.full_name || meta.name || meta.user_name || null,
    photo: meta.avatar_url || meta.picture || null,
    provider: u.app_metadata?.provider || 'email',
    providers: u.app_metadata?.providers || [],
  };
}

/** Sessions in localStorage ("Keep me signed in") or only for this browser session. */
const sessionStore = {
  remember: () => window.localStorage.getItem(REMEMBER) !== '0',
  getItem(key) {
    return window.localStorage.getItem(key) ?? window.sessionStorage.getItem(key);
  },
  setItem(key, value) {
    const [keep, drop] = sessionStore.remember()
      ? [window.localStorage, window.sessionStorage] : [window.sessionStorage, window.localStorage];
    keep.setItem(key, value);
    drop.removeItem(key);
  },
  removeItem(key) {
    window.localStorage.removeItem(key);
    window.sessionStorage.removeItem(key);
  },
};

/** Where Supabase sends the browser back to: this page, without query or hash. */
function returnUrl() {
  return `${window.location.origin}${window.location.pathname}`;
}

/** Drop what the sign-in redirect left in the address bar (code, error). */
function cleanUrl() {
  const url = new URL(window.location.href);
  const keys = ['code', 'error', 'error_code', 'error_description', 'state'];
  if (!keys.some((k) => url.searchParams.has(k))) return null;
  const error = url.searchParams.get('error_description') || url.searchParams.get('error');
  const code = url.searchParams.get('error_code');
  keys.forEach((k) => url.searchParams.delete(k));
  window.history.replaceState(window.history.state, '', url.toString());
  return error ? { code, message: error.replace(/\+/g, ' ') } : null;
}

// The project's address as the backend reports it, reduced to its origin: only
// https (or http on this machine, for a local Supabase) is accepted
export function supabaseOrigin(value) {
  let parsed;
  try {
    parsed = new URL(String(value));
  } catch {
    throw new Error('The sign-in configuration has an invalid Supabase URL.');
  }
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(parsed.hostname);
  if (parsed.username || parsed.password || !(parsed.protocol === 'https:' || (parsed.protocol === 'http:' && local))) {
    throw new Error('The sign-in configuration has an invalid Supabase URL.');
  }
  return parsed.origin;
}

const clients = new Map();
export function supabaseClient(url, key) {
  const origin = supabaseOrigin(url);
  const id = `${origin}|${key}`;
  if (!clients.has(id)) {
    clients.set(id, createClient(origin, key, {
      auth: {
        flowType: 'pkce',
        detectSessionInUrl: true,
        persistSession: true,
        autoRefreshToken: true,
        storage: sessionStore,
        storageKey: 'testsphere-auth',
      },
    }));
  }
  return clients.get(id);
}

export function AuthProvider({ children }) {
  const [state, setState] = useState({ status: 'loading', mode: null, user: null, error: null });
  // Why the last session ended (shown on the login page instead of a silent bounce)
  const [notice, setNotice] = useState(null);
  // What happened to a GitHub connection, shown in the dashboard after signing in
  const [accountNotice, setAccountNotice] = useState(null);
  // A GitHub token with repository access, back from GitHub (Integrations connects it)
  const [githubGrant, setGithubGrant] = useState(null);
  const clientRef = useRef(null);
  const systemRef = useRef(null);
  const recoveringRef = useRef(false);
  const unsubscribeRef = useRef(null);

  const start = useCallback(async () => {
    setState({ status: 'loading', mode: null, user: null, error: null });
    let system;
    try {
      system = await getSystem();
    } catch (err) {
      setState({ status: 'offline', mode: null, user: null, error: err.message });
      return;
    }
    systemRef.current = system;
    const auth = system.auth;
    if (!auth?.required) {
      configureAuth({});
      setState({ status: 'signedIn', mode: 'local', user: LOCAL_USER, error: null });
      return;
    }
    if (!auth.supabase?.url || !auth.supabase?.publishableKey) {
      setState({
        status: 'misconfigured', mode: 'supabase', user: null,
        error: 'This server requires sign-in, but its Supabase settings are incomplete. Set SUPABASE_URL and '
          + 'SUPABASE_PUBLISHABLE_KEY (Supabase → Project settings → API keys) on the backend and restart it.',
      });
      return;
    }
    let client;
    try {
      client = supabaseClient(auth.supabase.url, auth.supabase.publishableKey);
    } catch (err) {
      setState({
        status: 'misconfigured', mode: 'supabase', user: null,
        error: `${err.message} Set SUPABASE_URL on the backend to https://<project-ref>.supabase.co and restart it.`,
      });
      return;
    }
    clientRef.current = client;
    configureAuth({
      getToken: async () => (await client.auth.getSession()).data.session?.access_token ?? null,
      unauthorized: (detail) => {
        setNotice(`You were signed in, but the backend rejected the session: ${detail}`);
        client.auth.signOut({ scope: 'local' });
      },
    });

    unsubscribeRef.current?.();
    // Never await other auth calls inside this callback: supabase-js holds a lock while it runs
    const { data } = client.auth.onAuthStateChange((event, session) => {
      if (event === 'PASSWORD_RECOVERY') recoveringRef.current = true;
      if (!session) recoveringRef.current = false;

      if (event === 'INITIAL_SESSION') {
        const returned = cleanUrl();
        const hash = window.sessionStorage.getItem(RETURN_HASH);
        window.sessionStorage.removeItem(RETURN_HASH);
        if (hash && session) window.location.hash = hash;
        if (returned) {
          const connecting = window.sessionStorage.getItem(GITHUB_CONNECT);
          window.sessionStorage.removeItem(GITHUB_CONNECT);
          window.sessionStorage.removeItem(LOGIN_PENDING);
          const text = authMessage(returned);
          if (connecting && session) setAccountNotice({ ok: false, text: `GitHub could not be connected. ${text}` });
          else setNotice(text);
        }
      }
      if (session?.provider_token && window.sessionStorage.getItem(GITHUB_CONNECT)) {
        window.sessionStorage.removeItem(GITHUB_CONNECT);
        setGithubGrant(session.provider_token);
      }
      if (session && window.sessionStorage.getItem(LOGIN_PENDING)) {
        window.sessionStorage.removeItem(LOGIN_PENDING);
        setTimeout(() => recordLogin().catch(() => {}), 0);
      }

      const status = !session ? 'signedOut' : recoveringRef.current ? 'recovery' : 'signedIn';
      setState({ status, mode: 'supabase', user: session ? toUser(session.user) : null, error: null });
    });
    unsubscribeRef.current = () => data.subscription.unsubscribe();
  }, []);

  useEffect(() => {
    start();
    return () => unsubscribeRef.current?.();
  }, [start]);

  const client = () => {
    if (!clientRef.current) throw new Error('Sign-in is not ready yet.');
    return clientRef.current;
  };
  const check = ({ error, data }) => {
    if (error) throw error;
    return data;
  };

  /** "Remember me": stay signed in across browser restarts, or only until the browser closes. */
  const signIn = useCallback(async (email, password, remember = true) => {
    window.localStorage.setItem(REMEMBER, remember ? '1' : '0');
    check(await client().auth.signInWithPassword({ email: email.trim(), password }));
    recordLogin().catch(() => {});
  }, []);

  /** Returns { confirmEmail: true } when the account still has to be confirmed from the email. */
  const signUp = useCallback(async (name, email, password) => {
    window.localStorage.setItem(REMEMBER, '1');
    const data = check(await client().auth.signUp({
      email: email.trim(),
      password,
      options: { data: name.trim() ? { full_name: name.trim() } : {}, emailRedirectTo: returnUrl() },
    }));
    if (!data.session) return { confirmEmail: true };
    recordLogin().catch(() => {});
    return { confirmEmail: false };
  }, []);

  const signInWithProvider = useCallback(async (provider) => {
    window.localStorage.setItem(REMEMBER, '1');
    window.sessionStorage.setItem(LOGIN_PENDING, '1');
    const result = await client().auth.signInWithOAuth({ provider, options: { redirectTo: returnUrl() } });
    if (result.error) {
      window.sessionStorage.removeItem(LOGIN_PENDING);
      throw result.error;
    }
    // The browser is on its way to the provider
  }, []);
  const signInWithGoogle = useCallback(() => signInWithProvider('google'), [signInWithProvider]);
  // Identity only: repository access is asked for separately (githubRepoToken)
  const signInWithGitHub = useCallback(() => signInWithProvider('github'), [signInWithProvider]);

  /**
   * Leave for GitHub to grant repository access: links GitHub to this account,
   * or re-confirms it when the account already signs in with GitHub.  The token
   * arrives after the redirect back, as `githubGrant`.  Null when sign-in is off
   * (local mode: paste a token instead).
   */
  const githubRepoToken = useCallback(async () => {
    const auth = clientRef.current?.auth;
    const session = auth && (await auth.getSession()).data.session;
    if (!session) return null;
    const linked = (session.user.identities || []).some((i) => i.provider === 'github');
    window.sessionStorage.setItem(GITHUB_CONNECT, '1');
    window.sessionStorage.setItem(RETURN_HASH, window.location.hash);
    const options = { provider: 'github', options: { scopes: 'repo', redirectTo: returnUrl() } };
    const result = linked ? await auth.signInWithOAuth(options) : await auth.linkIdentity(options);
    if (result.error) {
      window.sessionStorage.removeItem(GITHUB_CONNECT);
      window.sessionStorage.removeItem(RETURN_HASH);
      throw result.error;
    }
    return new Promise(() => {}); // the page is leaving for GitHub
  }, []);

  /** Everything needed to tell why sign-in fails, checked live. */
  const diagnose = useCallback(async () => {
    const health = await probeHealth();
    const auth = systemRef.current?.auth;
    let session = 'not signed in';
    if ((await clientRef.current?.auth.getSession())?.data.session) {
      try {
        await getMe();
        session = 'accepted by the backend';
      } catch (err) {
        session = `rejected: ${err.message}`;
      }
    }
    return [
      ['This site', window.location.origin],
      ['Backend', `${API_BASE_LABEL} — ${health.ok ? `reachable (${health.ms} ms)` : 'unreachable'}`],
      ['Database', health.ok ? (health.db === 'ok' ? 'connected' : health.dbError || health.db) : '—'],
      ['Sign-in required', auth ? String(auth.required) : 'unknown'],
      ['Supabase project', auth?.supabase?.url || '—'],
      ['Publishable key on server', auth?.supabase?.publishableKey ? 'set' : 'missing'],
      ['Current session', session],
    ];
  }, []);

  const resetPassword = useCallback(async (email) => {
    check(await client().auth.resetPasswordForEmail(email.trim(), { redirectTo: returnUrl() }));
  }, []);

  /** The new password chosen after a reset link (status "recovery"). */
  const updatePassword = useCallback(async (password) => {
    const data = check(await client().auth.updateUser({ password }));
    recoveringRef.current = false;
    setState({ status: 'signedIn', mode: 'supabase', user: toUser(data.user), error: null });
  }, []);

  const signOut = useCallback(async () => {
    clearSavedWorkspaces(); // the next person on this browser starts clean
    recoveringRef.current = false;
    if (clientRef.current) await clientRef.current.auth.signOut({ scope: 'local' });
  }, []);

  const value = useMemo(() => ({
    ...state, notice, clearNotice: () => setNotice(null), diagnose,
    accountNotice, clearAccountNotice: () => setAccountNotice(null),
    githubGrant, clearGithubGrant: () => setGithubGrant(null),
    retry: start, signIn, signUp, signInWithGoogle, signInWithGitHub, githubRepoToken, resetPassword,
    updatePassword, signOut,
  }), [state, notice, diagnose, accountNotice, githubGrant, start, signIn, signUp, signInWithGoogle, signInWithGitHub,
    githubRepoToken, resetPassword, updatePassword, signOut]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
  return ctx;
}
