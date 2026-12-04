/**
 * TestSphere-AI — API client for the FastAPI backend.
 *
 * Base URL: VITE_API_URL when set (a dashboard hosted apart from the API,
 * on another host); otherwise the page's own origin: the backend serves the
 * built dashboard itself, and the Vite dev server proxies /api.  (Guessing
 * from the port broke hosted pages: on Render the port is the default 443,
 * so the dashboard called http://127.0.0.1:8000 on the visitor's machine.)
 */

function getApiBase() {
  if (import.meta.env.VITE_API_URL) return import.meta.env.VITE_API_URL.replace(/\/$/, '');
  return '';
}

const BASE_URL = getApiBase();

/** Where the dashboard sends API calls, for display ("same origin" when proxied). */
export const API_BASE_LABEL = BASE_URL || (typeof window !== 'undefined' ? `${window.location.origin} (same origin)` : 'same origin');

// Set by the auth provider: returns a fresh Supabase access token (or null when
// sign-in is off), and is told when the backend rejects the session.
let tokenProvider = async () => null;
let onUnauthorized = () => {};

export function configureAuth({ getToken, unauthorized }) {
  tokenProvider = getToken || (async () => null);
  onUnauthorized = unauthorized || (() => {});
}

/**
 * Fetch JSON from the backend.  Errors carry a `kind` the UI can explain:
 *   network  — backend unreachable
 *   auth     — 401, the session expired (the user is sent back to sign-in)
 *   outdated — endpoint missing (backend runs older code than the dashboard)
 *   refused  — 403 (e.g. target outside the authorized scope)
 *   misconfigured — a web page came back instead of the API (VITE_API_URL not set)
 *   http     — anything else; `message` is the server's detail
 */
async function request(path, { method = 'GET', body, raw = false } = {}) {
  let res;
  const headers = {};
  if (body) headers['Content-Type'] = 'application/json';
  const token = await tokenProvider();
  if (token) headers.Authorization = `Bearer ${token}`;
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    const err = new Error(`Cannot reach the backend at ${API_BASE_LABEL}. Is it running?`);
    err.kind = 'network';
    throw err;
  }
  // An HTML page instead of JSON: the dashboard's host answered (e.g. a static
  // host's single-page rewrite), not the backend, so VITE_API_URL is missing or wrong
  if ((res.headers.get('content-type') || '').includes('text/html') && path.startsWith('/api/')) {
    const err = new Error(`${API_BASE_LABEL} answered ${path.split('?')[0]} with a web page, not the TestSphere API. `
      + 'If the dashboard is hosted apart from the backend, set VITE_API_URL to the backend URL '
      + '(e.g. https://api.example.com) and build again.');
    err.kind = 'misconfigured';
    err.status = res.status;
    throw err;
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    let detail = typeof data.detail === 'string' ? data.detail : `Request failed (${res.status})`;
    let kind = res.status === 403 ? 'refused' : res.status === 401 ? 'auth' : 'http';
    if (res.status === 401 && token) onUnauthorized(detail);
    if (res.status === 404 && (data.detail === 'Not Found' || !data.detail)) {
      kind = 'outdated';
      detail = `The backend at ${API_BASE_LABEL} has no ${path.split('?')[0]} endpoint — it is running an older version. Deploy or restart it with the latest code.`;
    }
    const err = new Error(detail);
    err.status = res.status;
    err.kind = kind;
    throw err;
  }
  if (raw) return res.blob();
  return res.status === 204 ? null : res.json();
}

/** Health probe that also measures round-trip latency. */
export async function probeHealth() {
  const started = performance.now();
  try {
    const data = await request('/api/health');
    // "degraded" = API up but its database is down
    return {
      ok: data?.status === 'ok' || data?.status === 'degraded',
      db: data?.database || 'ok',
      dbError: data?.database_error || null,
      ms: Math.round(performance.now() - started),
    };
  } catch {
    return { ok: false, db: 'unknown', dbError: null, ms: Math.round(performance.now() - started) };
  }
}

export const getProjects = () => request('/api/projects');
export const createProject = (payload) => request('/api/projects', { method: 'POST', body: payload });
export const getApplications = () => request('/api/applications');
export const createApplication = (payload) => request('/api/applications', { method: 'POST', body: payload });
export const getTestCases = () => request('/api/test-cases');
export const updateTestCase = (id, payload) => request(`/api/test-cases/${id}`, { method: 'PUT', body: payload });
// Only the newest `limit` executions (oldest first); totals come from getExecutionStats
export const getTestExecutions = (limit = RECENT_EXECUTIONS) => request(`/api/test-executions?limit=${limit}`);
export const getExecutionStats = () => request('/api/test-executions/stats');
/** One execution with its step results and artifact keys. */
export const getTestExecution = (id) => request(`/api/test-executions/${id}`);
/** A screenshot, DOM snapshot or trace as a Blob (sent with the sign-in token). */
export const getArtifact = (executionId, key) =>
  request(`/api/test-executions/${executionId}/artifact?key=${encodeURIComponent(key)}`, { raw: true });
export const RECENT_EXECUTIONS = 200;
/** Make the execution's screenshot its test case's visual baseline (the change was intended). */
export const acceptVisual = (id) => request(`/api/test-executions/${id}/accept-visual`, { method: 'POST' });

export const planAndExecute = (payload) =>
  request('/api/workflow/plan-and-execute', { method: 'POST', body: payload });

/** Test Studio: a test described in plain English -> steps checked against the live page (nothing runs). */
export const draftStudioTest = (projectId, payload) =>
  request(`/api/projects/${projectId}/studio/draft`, { method: 'POST', body: payload });
/** Re-check edited steps against the page. */
export const verifyStudioSteps = (projectId, payload) =>
  request(`/api/projects/${projectId}/studio/verify`, { method: 'POST', body: payload });
export const getStudioTests = (projectId) => request(`/api/projects/${projectId}/studio/tests`);
export const saveStudioTest = (projectId, payload) =>
  request(`/api/projects/${projectId}/studio/tests`, { method: 'POST', body: payload });
export const updateStudioTest = (projectId, testId, payload) =>
  request(`/api/projects/${projectId}/studio/tests/${testId}`, { method: 'PUT', body: payload });
/** A new pipeline run of just this saved test (in Runs, with its report, steps and trace). */
export const runStudioTest = (projectId, testId) =>
  request(`/api/projects/${projectId}/studio/tests/${testId}/run`, { method: 'POST', body: {} });
/** Its past results stay in Runs. */
export const deleteStudioTest = (projectId, testId) =>
  request(`/api/projects/${projectId}/studio/tests/${testId}`, { method: 'DELETE' });
/** Test Studio, codebase-aware: flows worth testing, and Playwright tests imported as text (never run). */
export const suggestStudioFlows = (projectId) => request(`/api/projects/${projectId}/studio/suggest`, { method: 'POST', body: {} });
export const importPlaywright = (projectId, text, filename) =>
  request(`/api/projects/${projectId}/studio/import`, { method: 'POST', body: { text, filename } });
export const importPlaywrightRepo = (projectId) => request(`/api/projects/${projectId}/studio/import-repo`, { method: 'POST', body: {} });
/** Self-healing review: every heal with its evidence, and approve / reject one. */
export const getHeals = (limit = 200) => request(`/api/heals?limit=${limit}`);
export const reviewHeal = (executionId, originalLocator, decision) =>
  request(`/api/heals/${executionId}/review`, { method: 'POST', body: { original_locator: originalLocator, decision } });
/** Any saved test as a Playwright .spec.ts file, as a Blob. */
export const exportPlaywright = (testId) => request(`/api/studio/tests/${testId}/playwright`, { raw: true });

export const securityScan = (url, actor, active = false) => request('/api/security/scan', { method: 'POST', body: { url, actor, active } });
export const getFindings = () => request('/api/security/findings');
/** Sites this account may scan actively once it proves ownership (Attacker page). */
export const getScanTargets = () => request('/api/security/targets');
export const addScanTarget = (url) => request('/api/security/targets', { method: 'POST', body: { url } });
/** Fetch the site's /.well-known/testsphere-verify.txt now; verified sites join the active-scan scope for 30 days. */
export const verifyScanTarget = (id) => request(`/api/security/targets/${id}/verify`, { method: 'POST' });
export const removeScanTarget = (id) => request(`/api/security/targets/${id}`, { method: 'DELETE' });
export const approveFinding = (key, actor) =>
  request(`/api/security/findings/${encodeURIComponent(key)}/approve`, { method: 'POST', body: { actor } });
export const retestFinding = (key, actor) =>
  request(`/api/security/findings/${encodeURIComponent(key)}/retest`, { method: 'POST', body: { actor } });
/** Fix patch: open findings of a site as a diff against its repository. */
export const createFixPatch = (payload) => request('/api/security/patches', { method: 'POST', body: payload });
export const getFixPatch = (id) => request(`/api/security/patches/${id}`);
export const getFixPatches = (targetUrl) => request(`/api/security/patches?target_url=${encodeURIComponent(targetUrl)}`);
export const downloadFixPatch = (id) => request(`/api/security/patches/${id}/download`, { raw: true });
/** Integrations: GitHub token (stored encrypted on the server, never returned). */
export const getIntegrations = () => request('/api/integrations');
export const connectGitHub = (token) => request('/api/integrations/github', { method: 'PUT', body: { token } });
export const disconnectGitHub = () => request('/api/integrations/github', { method: 'DELETE' });
/** Git credentials for private repositories on GitLab, Bitbucket and other allowed hosts (tokens never returned). */
export const getGitCredentials = () => request('/api/integrations/git-credentials');
export const saveGitCredential = (payload) => request('/api/integrations/git-credentials', { method: 'PUT', body: payload });
export const deleteGitCredential = (host) =>
  request(`/api/integrations/git-credentials/${encodeURIComponent(host)}`, { method: 'DELETE' });
export const openPullRequest = (patchId) => request(`/api/security/patches/${patchId}/pull-request`, { method: 'POST' });
export const getAudit = (limit = 300) => request(`/api/audit?limit=${limit}`);
export const getSystem = () => request('/api/system');
export const ingestCodebase = (source, actor) => request('/api/ingest', { method: 'POST', body: { source, actor } });
export const listBlueprints = () => request('/api/ingest');
export const getBlueprint = (id) => request(`/api/ingest/${id}`);

export const updateProject = (id, payload) => request(`/api/projects/${id}`, { method: 'PUT', body: payload });
/** The project's app database as a read-only input (the URL is stored encrypted, never returned). */
export const getProjectDatabase = (id) => request(`/api/projects/${id}/database`);
export const linkProjectDatabase = (id, url) => request(`/api/projects/${id}/database`, { method: 'PUT', body: { url } });
export const unlinkProjectDatabase = (id) => request(`/api/projects/${id}/database`, { method: 'DELETE' });
export const rotateWebhookSecret = (id) => request(`/api/projects/${id}/webhook-secret`, { method: 'POST' });
/** Proof the project owns its site, needed before active scans: the token to publish and the current state. */
export const getDomainVerification = (id) => request(`/api/projects/${id}/domain-verification`);
/** Fetch the site's /.well-known/testsphere-verify.txt now and record the host as verified if it holds the token. */
export const verifyDomain = (id) => request(`/api/projects/${id}/domain-verification`, { method: 'POST' });
export const runProjectPipeline = (projectId, ingest = false) =>
  request('/api/pipelines/run', { method: 'POST', body: { project_id: projectId, ingest } });
/** Verified deploy: hook -> health -> smoke tests -> rollback on failure. */
export const deployProject = (projectId) => request(`/api/pipelines/projects/${projectId}/deploy`, { method: 'POST' });
export const getDeployments = (limit = 20) => request(`/api/pipelines/deployments?limit=${limit}`);
export const quickPipeline = (payload) => request('/api/pipelines/quick', { method: 'POST', body: payload });
export const getPipelineRuns = (limit = 30) => request(`/api/pipelines/runs?limit=${limit}`);
export const getPipelineRun = (id) => request(`/api/pipelines/runs/${id}`);
export const cancelPipelineRun = (id) => request(`/api/pipelines/runs/${id}/cancel`, { method: 'POST' });
/** The run's tests as JUnit XML (for CI dashboards), as a Blob. */
export const getRunJunit = (id) => request(`/api/pipelines/runs/${id}/junit`, { raw: true });
export const getRunReportPdf = (id) => request(`/api/pipelines/runs/${id}/report.pdf`, { raw: true });
export const createRunShare = (id, days = 7) => request(`/api/pipelines/runs/${id}/shares`, { method: 'POST', body: { days } });
export const getRunShares = (id) => request(`/api/pipelines/runs/${id}/shares`);
export const revokeRunShare = (shareId) => request(`/api/pipelines/shares/${shareId}`, { method: 'DELETE' });

export const getMe = () => request('/api/me');
export const recordLogin = () => request('/api/me/login', { method: 'POST' });
export const updateMe = (payload) => request('/api/me', { method: 'PUT', body: payload });
// Erases the account and all its data; `confirm` must be exactly "DELETE MY ACCOUNT"
export const deleteMe = (confirm) => request('/api/me', { method: 'DELETE', body: { confirm } });
/** API tokens for agents (the MCP server); the token itself is only in createApiToken's answer. */
export const getApiTokens = () => request('/api/me/tokens');
export const createApiToken = (name) => request('/api/me/tokens', { method: 'POST', body: { name } });
export const revokeApiToken = (id) => request(`/api/me/tokens/${id}`, { method: 'DELETE' });

/** Webhook URL GitHub (or GitLab) should call for a project (absolute, using the API base). */
export const webhookUrl = (projectId, host = 'github') =>
  `${BASE_URL || (typeof window !== 'undefined' ? window.location.origin : '')}/api/webhooks/${host}/${projectId}`;
