import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render } from '@testing-library/react';

const sb = vi.hoisted(() => ({
  listener: null,
  session: null,
  system: { auth: { required: true, supabase: { url: 'https://ref.supabase.co', publishableKey: 'sb_publishable_x' } } },
  createOptions: null,
  auth: {},
}));

vi.mock('@supabase/supabase-js', () => ({
  createClient: (url, key, options) => {
    sb.createOptions = options;
    return { auth: sb.auth };
  },
}));
vi.mock('../services/api', () => ({
  API_BASE_LABEL: 'test',
  configureAuth: () => {},
  getMe: async () => ({}),
  getSystem: async () => sb.system,
  probeHealth: async () => ({ ok: true }),
  recordLogin: vi.fn(async () => {}),
}));
vi.mock('../state/Workspace', () => ({ clearSavedWorkspaces: () => {} }));

const { AuthProvider, authMessage, supabaseOrigin, useAuth } = await import('../state/Auth');
const api = await import('../services/api');

const ok = (data = {}) => ({ data, error: null });
const fail = (code) => ({ data: {}, error: Object.assign(new Error(code), { code }) });

function sessionFor(user = {}, extra = {}) {
  return {
    access_token: 'jwt',
    user: { id: 'u1', email: 'a@example.com', user_metadata: { full_name: 'Ann' }, app_metadata: { provider: 'email' },
      identities: [{ provider: 'email' }], ...user },
    ...extra,
  };
}

async function renderAuth() {
  let auth;
  function Probe() {
    auth = useAuth();
    return null;
  }
  await act(async () => { render(<AuthProvider><Probe /></AuthProvider>); });
  return () => auth;
}

async function emit(event, session) {
  sb.session = session;
  await act(async () => { sb.listener(event, session); });
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, '', '/');
  sb.session = null;
  Object.assign(sb.auth, {
    onAuthStateChange: vi.fn((cb) => { sb.listener = cb; return { data: { subscription: { unsubscribe() {} } } }; }),
    getSession: vi.fn(async () => ok({ session: sb.session })),
    signInWithPassword: vi.fn(async () => ok({ session: sessionFor() })),
    signUp: vi.fn(async () => ok({ user: {}, session: null })),
    signInWithOAuth: vi.fn(async () => ok({ url: 'https://ref.supabase.co/auth/v1/authorize' })),
    linkIdentity: vi.fn(async () => ok({ url: 'https://ref.supabase.co/auth/v1/authorize' })),
    resetPasswordForEmail: vi.fn(async () => ok()),
    updateUser: vi.fn(async () => ok({ user: sessionFor().user })),
    signOut: vi.fn(async () => ok()),
  });
});
afterEach(cleanup);

describe('Supabase sign-in', () => {
  it('uses PKCE with a session that follows "Keep me signed in"', async () => {
    const auth = await renderAuth();
    expect(sb.createOptions.auth).toMatchObject({ flowType: 'pkce', detectSessionInUrl: true });
    await act(() => auth().signIn(' a@example.com ', 'pw', false));
    expect(sb.auth.signInWithPassword).toHaveBeenCalledWith({ email: 'a@example.com', password: 'pw' });

    const store = sb.createOptions.auth.storage;
    store.setItem('k', 'v');
    expect(window.sessionStorage.getItem('k')).toBe('v');
    expect(window.localStorage.getItem('k')).toBeNull();
    await act(() => auth().signIn('a@example.com', 'pw', true));
    store.setItem('k', 'v2');
    expect(window.localStorage.getItem('k')).toBe('v2');
    expect(window.sessionStorage.getItem('k')).toBeNull();
  });

  it('becomes signed in from the auth events, with the Supabase user', async () => {
    const auth = await renderAuth();
    await emit('INITIAL_SESSION', null);
    expect(auth().status).toBe('signedOut');
    await emit('SIGNED_IN', sessionFor());
    expect(auth().status).toBe('signedIn');
    expect(auth().user).toMatchObject({ uid: 'u1', email: 'a@example.com', name: 'Ann', provider: 'email' });
  });

  it('says when a new account must be confirmed from the email first', async () => {
    const auth = await renderAuth();
    let result;
    await act(async () => { result = await auth().signUp('Ann', 'a@example.com', 'secret1'); });
    expect(result).toEqual({ confirmEmail: true });
    expect(sb.auth.signUp.mock.calls[0][0]).toMatchObject({ options: { data: { full_name: 'Ann' } } });
  });

  it('turns Supabase error codes into readable messages', async () => {
    sb.auth.signInWithPassword.mockResolvedValueOnce(fail('invalid_credentials'));
    const auth = await renderAuth();
    let error;
    await act(async () => { await auth().signIn('a@example.com', 'bad').catch((e) => { error = e; }); });
    expect(authMessage(error)).toBe('Wrong email or password.');
    expect(authMessage({ message: 'Something new' })).toBe('Something new');
  });

  it('sends Google sign-in to the provider and records the login when it comes back', async () => {
    const auth = await renderAuth();
    await act(() => auth().signInWithGoogle());
    expect(sb.auth.signInWithOAuth).toHaveBeenCalledWith({ provider: 'google', options: { redirectTo: `${window.location.origin}/` } });
    await emit('SIGNED_IN', sessionFor({ app_metadata: { provider: 'google' } }));
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(api.recordLogin).toHaveBeenCalledTimes(1);
  });

  it('shows why a sign-in redirect failed and cleans the address bar', async () => {
    window.history.replaceState(null, '', '/?error=access_denied&error_code=bad_oauth_state&error_description=x');
    const auth = await renderAuth();
    await emit('INITIAL_SESSION', null);
    expect(auth().notice).toMatch(/opened twice/);
    expect(window.location.search).toBe('');
  });

  it('asks for a new password after a reset link, then signs in', async () => {
    const auth = await renderAuth();
    await emit('PASSWORD_RECOVERY', sessionFor());
    expect(auth().status).toBe('recovery');
    await emit('TOKEN_REFRESHED', sessionFor());
    expect(auth().status).toBe('recovery'); // still choosing the password
    await act(() => auth().updatePassword('newsecret'));
    expect(sb.auth.updateUser).toHaveBeenCalledWith({ password: 'newsecret' });
    expect(auth().status).toBe('signedIn');
  });

  it('reports a server without its Supabase settings', async () => {
    sb.system = { auth: { required: true, supabase: { url: '', publishableKey: '' } } };
    const auth = await renderAuth();
    expect(auth().status).toBe('misconfigured');
    expect(auth().error).toMatch(/SUPABASE_URL/);
    sb.system = { auth: { required: true, supabase: { url: 'https://ref.supabase.co', publishableKey: 'sb_publishable_x' } } };
  });

  it('refuses a Supabase URL that is not https', async () => {
    sb.system = { auth: { required: true, supabase: { url: 'javascript:alert(1)', publishableKey: 'sb_publishable_x' } } };
    const auth = await renderAuth();
    expect(auth().status).toBe('misconfigured');
    expect(auth().error).toMatch(/invalid Supabase URL/);
    sb.system = { auth: { required: true, supabase: { url: 'https://ref.supabase.co', publishableKey: 'sb_publishable_x' } } };
  });

  it('keeps only the origin of the Supabase URL', () => {
    expect(supabaseOrigin('https://ref.supabase.co/')).toBe('https://ref.supabase.co');
    expect(supabaseOrigin('https://ref.supabase.co/auth/v1?x=1')).toBe('https://ref.supabase.co');
    expect(supabaseOrigin('http://127.0.0.1:54321')).toBe('http://127.0.0.1:54321');
    for (const bad of ['http://ref.supabase.co', 'ftp://ref.supabase.co', 'https://user:pw@ref.supabase.co', 'not a url', '']) {
      expect(() => supabaseOrigin(bad)).toThrow(/invalid Supabase URL/);
    }
  });
});

describe('Connecting GitHub for repository access', () => {
  it('links GitHub to an account that signs in another way, and returns to the same page', async () => {
    const auth = await renderAuth();
    await emit('SIGNED_IN', sessionFor());
    window.location.hash = '#/settings';
    auth().githubRepoToken(); // leaves for GitHub: never resolves
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(sb.auth.linkIdentity).toHaveBeenCalledWith({ provider: 'github', options: { scopes: 'repo', redirectTo: `${window.location.origin}/` } });
    expect(sb.auth.signInWithOAuth).not.toHaveBeenCalled();

    window.location.hash = '';
    await emit('INITIAL_SESSION', sessionFor({}, { provider_token: 'gho_repo' }));
    expect(auth().githubGrant).toBe('gho_repo');
    expect(window.location.hash).toBe('#/settings');
    act(() => auth().clearGithubGrant());
    expect(auth().githubGrant).toBeNull();
  });

  it('re-confirms GitHub for an account that already has it', async () => {
    const auth = await renderAuth();
    await emit('SIGNED_IN', sessionFor({ identities: [{ provider: 'github' }] }));
    auth().githubRepoToken();
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(sb.auth.signInWithOAuth).toHaveBeenCalledWith(expect.objectContaining({ provider: 'github' }));
    expect(sb.auth.linkIdentity).not.toHaveBeenCalled();
  });

  it('explains a GitHub login that belongs to another account', async () => {
    const auth = await renderAuth();
    await emit('SIGNED_IN', sessionFor());
    auth().githubRepoToken();
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    window.history.replaceState(null, '', '/?error=server_error&error_code=identity_already_exists&error_description=Identity+is+already+linked');
    await emit('INITIAL_SESSION', sessionFor());
    expect(auth().accountNotice).toMatchObject({ ok: false });
    expect(auth().accountNotice.text).toMatch(/another TestSphere account/);
    expect(auth().githubGrant).toBeNull();
  });

  it('says what to turn on when manual linking is off', async () => {
    sb.auth.linkIdentity.mockResolvedValueOnce(fail('manual_linking_disabled'));
    const auth = await renderAuth();
    await emit('SIGNED_IN', sessionFor());
    let error;
    await act(async () => { await auth().githubRepoToken().catch((e) => { error = e; }); });
    expect(authMessage(error)).toMatch(/Allow manual linking/);
  });

  it('is null without a session (local mode pastes a token instead)', async () => {
    const auth = await renderAuth();
    await expect(auth().githubRepoToken()).resolves.toBeNull();
  });
});
