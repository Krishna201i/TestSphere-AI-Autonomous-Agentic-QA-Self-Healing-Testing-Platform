import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import { WorkspaceProvider, useWorkspace } from './state/Workspace';
import { AuthProvider, useAuth } from './state/Auth';
import { healthStats } from './lib/derive';
import TopNav, { PAGES } from './components/TopNav';
import Sidebar from './components/Sidebar';
import Home from './pages/Home';
import Privacy, { PrivacyStandalone } from './pages/Privacy';
import { AuthGate } from './pages/Login';

// The home page and Privacy (also shown signed out) come with the app; the
// other pages load when first opened, so the first visit downloads less
const Autopilot = lazy(() => import('./pages/Autopilot'));
const TestStudio = lazy(() => import('./pages/TestStudio'));
const Security = lazy(() => import('./pages/Security'));
const Profile = lazy(() => import('./pages/Profile'));
const AuditLogs = lazy(() => import('./pages/AuditLogs'));
const RunDetail = lazy(() => import('./pages/RunDetail'));
const TestRuns = lazy(() => import('./pages/TestRuns'));
const SelfHealing = lazy(() => import('./pages/SelfHealing'));

/** #/runs lists the runs; #/runs/<run>[/<execution>] opens one. */
function Runs(props) {
  return props.params?.tab ? <RunDetail {...props} /> : <TestRuns {...props} />;
}

/** Shown while the API is up but its database is not — explains why actions fail. */
function DatabaseBanner() {
  const { health } = useWorkspace();
  const h = healthStats(health);
  if (!h.dbDown) return null;
  return (
    <div className="alert-banner" role="alert">
      <b>The backend cannot reach its database</b>, so saving and running tests will fail. {h.dbError}
    </div>
  );
}

/** The backend's AI is the offline mock: AI planning and AI fixes are off, and
 *  agent answers are scripted.  Said once, on every page, not buried in a menu. */
export function MockModelBanner() {
  const { system } = useWorkspace();
  if (system?.llm?.provider !== 'mock') return null;
  return (
    <div className="alert-banner" role="status">
      <b>AI is in offline demo mode</b> (<span className="mono">LLM_PROVIDER=mock</span>): AI planning and fixes are off; tests,
      self-healing and scans run for real. Set <span className="mono">LLM_PROVIDER=chain</span> and a provider key to turn it on.
    </div>
  );
}

/** What happened to a GitHub sign-in that had to be linked to an existing account. */
function AccountBanner() {
  const { accountNotice, clearAccountNotice } = useAuth();
  if (!accountNotice) return null;
  return (
    <div className={`alert-banner row-between${accountNotice.ok ? ' ok' : ''}`} role={accountNotice.ok ? 'status' : 'alert'}>
      <span>{accountNotice.text}</span>
      <button type="button" className="btn btn-sm" onClick={clearAccountNotice}>Dismiss</button>
    </div>
  );
}

/** A page that fails to render shows what happened instead of blanking the whole app. */
class PageErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error('Page failed to render', error, info?.componentStack); // eslint-disable-line no-console
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <section className="card" role="alert">
        <div className="card-head"><h3>This page could not be shown</h3></div>
        <p className="small">{String(this.state.error?.message || this.state.error)}</p>
        <p className="small muted">The rest of the dashboard still works. Try again, or reload the page.</p>
        <button type="button" className="btn btn-sm" onClick={() => this.setState({ error: null })}>Try again</button>
      </section>
    );
  }
}

const VIEWS = {
  home: Home,
  autopilot: Autopilot,
  studio: TestStudio,
  security: Security,
  audit: AuditLogs,
  profile: Profile,
  privacy: Privacy,
  runs: Runs,
  healing: SelfHealing,
};

// Older page ids (links inside cards, bookmarks) → where they live now
const ALIASES = {
  command: { page: 'home' },
  automation: { page: 'autopilot' },
  pipeline: { page: 'home' },
  // Pages folded into others when the screens were cut from 15 to 9
  overview: { page: 'home' },
  visualizer: { page: 'home' },
  agents: { page: 'profile' },
  integrations: { page: 'profile' },
  schedules: { page: 'autopilot' },
  reports: { page: 'runs' },
  attacker: { page: 'security', tab: 'attacker' },
  remediation: { page: 'security', tab: 'remediation' },
  validation: { page: 'security', tab: 'validation' },
};

// Pages whose address carries a sub-path: #/security/<tab>, #/runs/<run>[/<execution>]
const SUB_PATH = ['security', 'runs'];

/** "security/remediation" or an old id like "attacker" → { page, tab }. */
function resolve(raw) {
  const [id, ...rest] = (raw || '').split('/');
  const tab = rest.join('/');
  if (ALIASES[id]) return { ...ALIASES[id] };
  if (VIEWS[id]) return { page: id, tab: tab || null };
  return { page: 'home', tab: null };
}

const fromHash = () => resolve(window.location.hash.replace(/^#\/?/, ''));
const hashFor = (page, tab) => `/${page}${tab && SUB_PATH.includes(page) ? `/${tab}` : ''}`;

export default function App() {
  return (
    <AuthProvider>
      <SignedIn />
    </AuthProvider>
  );
}

/** The dashboard only mounts once signed in; it remounts per user so no data leaks across accounts. */
function SignedIn() {
  const auth = useAuth();
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  if (auth.status !== 'signedIn') {
    // The privacy notice must be readable before creating an account
    return hash.replace(/^#\/?/, '') === 'privacy' ? <PrivacyStandalone /> : <AuthGate />;
  }
  return <Dashboard key={auth.user.uid} uid={auth.user.uid} />;
}

function Dashboard({ uid }) {
  const initial = fromHash();
  const [page, setPage] = useState(initial.page);
  const [params, setParams] = useState(initial.tab ? { tab: initial.tab } : null);

  useEffect(() => {
    const onHash = () => {
      const r = fromHash();
      setPage(r.page);
      setParams((prev) => (r.tab ? { ...prev, tab: r.tab } : SUB_PATH.includes(r.page) ? null : prev));
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    const label = PAGES.find((p) => p.id === page)?.label;
    document.title = `${label} · TestSphere AI`;
  }, [page]);

  const pageRef = useRef(page);
  pageRef.current = page;
  const navigate = useCallback((id, nextParams = null) => {
    const r = resolve(id);
    const tab = nextParams?.tab || r.tab || null;
    setParams(tab ? { ...nextParams, tab } : nextParams);
    const samePage = pageRef.current === r.page;
    setPage(r.page);
    const hash = hashFor(r.page, tab);
    if (window.location.hash.replace(/^#/, '') !== hash) window.location.hash = hash;
    if (!samePage) window.scrollTo({ top: 0 }); // e.g. opening a test inside a run keeps your place
  }, []);

  const [menuOpen, setMenuOpen] = useState(false);
  const closeMenu = useCallback(() => setMenuOpen(false), []);
  const View = VIEWS[page];
  return (
    <WorkspaceProvider uid={uid}>
      <div className="shell">
        {/* A plain #main would change the hash route, so the link moves focus itself */}
        <a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus(); }}>
          Skip to content
        </a>
        <div className="shell-bar">
          <Sidebar page={page} onNavigate={navigate} open={menuOpen} onClose={closeMenu} />
          <TopNav page={page} onNavigate={navigate} onMenu={() => setMenuOpen(true)} />
        </div>
        <div className="shell-main">
          <DatabaseBanner />
          <MockModelBanner />
          <AccountBanner />
          <main id="main" tabIndex={-1}>
            <PageErrorBoundary key={page}>
              <Suspense fallback={<div className="empty" role="status">Loading…</div>}>
                <View onNavigate={navigate} params={params} />
              </Suspense>
            </PageErrorBoundary>
          </main>
        </div>
      </div>
    </WorkspaceProvider>
  );
}
