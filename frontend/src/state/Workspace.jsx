/**
 * Workspace state shared by every page: backend records, health pulse,
 * tracked security findings (with approvals and retests), pipeline runs and
 * the audit trail.
 *
 * Findings, approvals, retests and audit events live on the server, so every
 * viewer sees the same trail.  Only view conveniences (which scan is shown,
 * the selected finding, the last run's details) are kept in localStorage,
 * under a key per signed-in account: the next account on this browser never
 * sees them, and signing out or deleting the account removes them.
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import {
  approveFinding,
  createApplication,
  createProject,
  getApplications,
  getAudit,
  getBlueprint,
  getDeployments,
  getExecutionStats,
  getHeals,
  getFindings,
  getPipelineRuns,
  getSystem,
  ingestCodebase,
  listBlueprints,
  getProjects,
  getTestCases,
  getTestExecutions,
  planAndExecute,
  probeHealth,
  retestFinding,
  securityScan,
} from '../services/api';
import { byTier, toDate } from '../lib/derive';

const STORAGE_PREFIX = 'testsphere.workspace';
const STORAGE_VERSION = 'v2';
export const HEALTH_INTERVAL_MS = 5000;
const HEALTH_SAMPLES = 40;
// Every list the dashboard reloads costs one database read per record (Firestore
// bills them), so records refresh once a minute and only while the tab is visible
const DATA_INTERVAL_MS = 60000;
const RUNS_ACTIVE_MS = 2000;
// While followed closely only the newest few are fetched (each record is a database read)
const ACTIVE_FETCH = 5;
const RUNS_LIMIT = 40;
const ACTIVE_RUN = ['queued', 'running'];
const ACTIVE_DEPLOY = ['queued', 'deploying', 'verifying', 'rolling_back'];
const OPERATOR_KEY = 'testsphere.operator';
export const DEFAULT_OPERATOR = 'dev_active';

/**
 * Run *fn* every *ms* while the page is visible. Polling stops while it is hidden; on return
 * *fn* runs at once only if a full *ms* has passed since the last run (switching tabs back
 * and forth must not reload everything each time), otherwise when the interval is up.
 */
function useVisibleInterval(fn, ms) {
  useEffect(() => {
    let last = 0;
    let timer;
    const tick = () => {
      if (document.hidden) return;
      last = Date.now();
      fn();
      timer = setTimeout(tick, ms);
    };
    const onShow = () => {
      if (document.hidden) return;
      clearTimeout(timer);
      timer = setTimeout(tick, Math.max(0, last + ms - Date.now()));
    };
    tick();
    document.addEventListener('visibilitychange', onShow);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onShow);
    };
  }, [fn, ms]);
}

/** *fresh* rows replace same-id rows in *prev*; newest (highest id) first, at most *limit*. */
function mergeById(prev, fresh, limit) {
  const byId = new Map((prev || []).map((r) => [r.id, r]));
  fresh.forEach((r) => byId.set(r.id, r));
  return [...byId.values()].sort((a, b) => b.id - a.id).slice(0, limit);
}

function loadOperator() {
  try {
    return localStorage.getItem(OPERATOR_KEY) || DEFAULT_OPERATOR;
  } catch {
    return DEFAULT_OPERATOR;
  }
}

const WorkspaceContext = createContext(null);

const storageKey = (uid) => `${STORAGE_PREFIX}.${STORAGE_VERSION}.${uid || 'local'}`;

function loadPersisted(key) {
  try {
    return JSON.parse(localStorage.getItem(key)) || {};
  } catch {
    return {};
  }
}

function savePersisted(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // storage full or blocked — the view just won't be restored on reload
  }
}

/** Remove every account's saved view (on sign-out and account deletion). */
export function clearSavedWorkspaces() {
  try {
    Object.keys(localStorage).filter((k) => k.startsWith(STORAGE_PREFIX)).forEach((k) => localStorage.removeItem(k));
  } catch {
    // storage blocked: nothing was saved either
  }
}

export function WorkspaceProvider({ uid, children }) {
  const key = storageKey(uid);
  const persisted = useRef(loadPersisted(key)).current;

  const [operator, setOperatorState] = useState(loadOperator);
  const [system, setSystem] = useState(null);
  const [blueprints, setBlueprints] = useState([]); // summaries
  const [blueprint, setBlueprint] = useState(null); // latest full blueprint
  const [ingesting, setIngesting] = useState(false);
  const [health, setHealth] = useState([]);
  const [projects, setProjects] = useState([]);
  const [applications, setApplications] = useState([]);
  const [testCases, setTestCases] = useState([]);
  const [executions, setExecutions] = useState([]);
  const [healsToReview, setHealsToReview] = useState(0); // the Self-Healing count in the top bar
  const [executionTotals, setExecutionTotals] = useState(null); // over all executions; `executions` is the recent ones
  const [findings, setFindings] = useState([]); // every tracked finding (server)
  const [serverAudit, setServerAudit] = useState([]);
  const [clientErrors, setClientErrors] = useState([]); // failures that never reached the server

  // Scan metadata only; the findings themselves come from `findings`
  const [scanMeta, setScanMeta] = useState(persisted.scanMeta || null);
  const [scanHistory, setScanHistory] = useState(persisted.scanHistory || []);
  const [scanning, setScanning] = useState(false);
  const [retesting, setRetesting] = useState(null);
  const [selectedKey, setSelectedKey] = useState(persisted.selectedKey || null);
  const [lastRun, setLastRun] = useState(persisted.lastRun || null);
  const [running, setRunning] = useState(null);
  const [pipelineRuns, setPipelineRuns] = useState(null); // null until the first load
  const [deployments, setDeployments] = useState([]);

  useEffect(() => {
    savePersisted(key, { scanMeta, scanHistory, selectedKey, lastRun });
  }, [key, scanMeta, scanHistory, selectedKey, lastRun]);

  const setOperator = useCallback((name) => {
    const clean = (name || '').trim().slice(0, 64) || DEFAULT_OPERATOR;
    setOperatorState(clean);
    try {
      localStorage.setItem(OPERATOR_KEY, clean);
    } catch {
      // not persisted; still used for this session
    }
  }, []);

  const noteError = useCallback((kind, message) => {
    setClientErrors((prev) => [{ id: `c-${Date.now()}`, at: new Date().toISOString(), actor: 'dashboard', kind, level: 'error', message }, ...prev].slice(0, 50));
  }, []);

  // ── Health pulse ────────────────────────────────────────────
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true; // StrictMode mounts twice: the first cleanup must not stick
    return () => { alive.current = false; };
  }, []);
  const healthTick = useCallback(async () => {
    const sample = await probeHealth();
    if (alive.current) setHealth((prev) => [...prev, { ...sample, t: Date.now() }].slice(-HEALTH_SAMPLES));
  }, []);
  useVisibleInterval(healthTick, HEALTH_INTERVAL_MS);

  // ── Backend records ─────────────────────────────────────────
  const refresh = useCallback(async () => {
    const results = await Promise.allSettled([
      getProjects(), getApplications(), getTestCases(), getTestExecutions(), getFindings(), getAudit(), listBlueprints(),
    ]);
    const [p, a, t, e, f, au, bps] = results.map((r) => (r.status === 'fulfilled' && Array.isArray(r.value) ? r.value : null));
    if (bps) setBlueprints(bps);
    // A failed refresh keeps what is known; `false` only when the backend has no /api/system
    getSystem().then(setSystem).catch((err) => setSystem((prev) => (err.kind === 'outdated' ? false : prev)));
    getExecutionStats().then(setExecutionTotals).catch(() => setExecutionTotals(null)); // older backend: count the list
    getHeals(1).then((d) => setHealsToReview(d?.pending || 0)).catch(() => {}); // with the data, not on every click
    if (p) setProjects(p);
    if (a) setApplications(a);
    if (t) setTestCases(t);
    if (e) setExecutions(e);
    if (f) setFindings(f);
    if (au) setServerAudit(au);
  }, []);

  useVisibleInterval(refresh, DATA_INTERVAL_MS);

  // ── Pipeline runs (Autopilot, the loop) ─────────────────────
  // Followed closely while one is queued or running, otherwise at the data pace
  const runActive = Boolean(pipelineRuns?.some((r) => ACTIVE_RUN.includes(r.status)));
  const runsRef = useRef(pipelineRuns);
  runsRef.current = pipelineRuns;
  const refreshRuns = useCallback(async () => {
    try {
      if (runActive) {
        const runs = await getPipelineRuns(ACTIVE_FETCH);
        if (!Array.isArray(runs)) return;
        // An active run older than the newest few would never be seen to finish: reload the list
        const fetched = new Set(runs.map((r) => r.id));
        const missed = (runsRef.current || []).some((r) => ACTIVE_RUN.includes(r.status) && !fetched.has(r.id));
        if (!missed) {
          setPipelineRuns((prev) => mergeById(prev, runs, RUNS_LIMIT));
          return;
        }
      }
      const runs = await getPipelineRuns(RUNS_LIMIT);
      if (Array.isArray(runs)) setPipelineRuns(runs);
    } catch {
      setPipelineRuns((prev) => prev || []);
    }
  }, [runActive]);
  useVisibleInterval(refreshRuns, runActive ? RUNS_ACTIVE_MS : DATA_INTERVAL_MS);
  // Deployments: followed every 2 seconds while one is in progress
  const deployActive = deployments.some((d) => ACTIVE_DEPLOY.includes(d.status));
  const refreshDeployments = useCallback(async () => {
    try {
      const rows = await getDeployments(10);
      if (Array.isArray(rows)) setDeployments(rows);
    } catch {
      // older backend or outage: the loop shows deploy as not configured
    }
  }, []);
  useVisibleInterval(refreshDeployments, deployActive ? RUNS_ACTIVE_MS : DATA_INTERVAL_MS);

  // A run finishing changes executions, findings and projects too
  const wasActive = useRef(runActive);
  useEffect(() => {
    if (wasActive.current && !runActive) refresh();
    wasActive.current = runActive;
  }, [runActive, refresh]);

  const upsertFinding = useCallback((updated) => {
    setFindings((prev) => {
      const rest = prev.filter((f) => f.key !== updated.key);
      return [updated, ...rest];
    });
  }, []);

  // ── Security: scan / approve / retest ───────────────────────
  const runScan = useCallback(async (url, active = false) => {
    setScanning(true);
    try {
      const result = await securityScan(url, operator, active);
      const at = new Date().toISOString();
      setScanMeta({
        url: result.url, final_url: result.final_url, status_code: result.status_code, at,
        summary: result.summary, response_headers: result.response_headers,
        keys: result.findings.map((f) => f.key), resolvedCount: result.resolved.length,
      });
      setScanHistory((prev) => [...prev, { at, url, count: result.findings.length }].slice(-12));
      setFindings((prev) => {
        const fresh = new Map([...result.findings, ...result.resolved].map((f) => [f.key, f]));
        return [...fresh.values(), ...prev.filter((f) => !fresh.has(f.key))];
      });
      // Open on the most serious proven issue (the Remediation page falls back to a fixable one itself)
      setSelectedKey(byTier(result.findings)[0]?.key || null);
      return result;
    } catch (err) {
      if (!err.status) noteError('scan', `Scan of ${url} failed: ${err.message}`);
      throw err;
    } finally {
      setScanning(false);
      getAudit().then(setServerAudit).catch(() => {});
    }
  }, [noteError, operator]);

  const approve = useCallback(async (finding) => {
    try {
      upsertFinding(await approveFinding(finding.key, operator));
    } catch (err) {
      noteError('approval', `Approval of ${finding.check_id} failed: ${err.message}`);
      throw err;
    } finally {
      getAudit().then(setServerAudit).catch(() => {});
    }
  }, [upsertFinding, noteError, operator]);

  const retest = useCallback(async (finding) => {
    setRetesting(finding.key);
    try {
      const updated = await retestFinding(finding.key, operator);
      upsertFinding(updated);
      return updated;
    } catch (err) {
      noteError('retest', `Retest of ${finding.check_id} failed: ${err.message}`);
      throw err;
    } finally {
      setRetesting(null);
      getAudit().then(setServerAudit).catch(() => {});
    }
  }, [upsertFinding, noteError, operator]);

  // ── Codebase ingestion ──────────────────────────────────────
  const ingest = useCallback(async (source) => {
    setIngesting(true);
    try {
      const bp = await ingestCodebase(source, operator);
      setBlueprint(bp);
      return bp;
    } catch (err) {
      if (!err.status) noteError('ingest', `Ingestion of ${source} failed: ${err.message}`);
      throw err;
    } finally {
      setIngesting(false);
      refresh();
    }
  }, [operator, noteError, refresh]);

  const openBlueprint = useCallback(async (id) => {
    setBlueprint(await getBlueprint(id));
  }, []);

  // Show the newest blueprint by default once the list arrives
  useEffect(() => {
    if (!blueprint && blueprints.length) getBlueprint(blueprints[0].id).then(setBlueprint).catch(() => {});
  }, [blueprints, blueprint]);

  // ── QA pipeline runs ────────────────────────────────────────
  const runPipeline = useCallback(async (payload, label) => {
    setRunning(label);
    try {
      const result = await planAndExecute({ headless: true, ...payload });
      setLastRun({ ...result, label, at: new Date().toISOString(), analysis: undefined });
      return result;
    } catch (err) {
      noteError('qa', `QA run for ${label} failed: ${err.message}`);
      throw err;
    } finally {
      setRunning(null);
      refresh();
    }
  }, [refresh, noteError]);

  const addTarget = useCallback(async ({ projectName, appName, baseUrl }) => {
    let project = projects.find((p) => p.name === projectName);
    if (!project) project = await createProject({ name: projectName });
    const app = await createApplication({ project_id: project.id, name: appName, base_url: baseUrl });
    refresh();
    return app;
  }, [projects, refresh]);

  // ── Derived views (what the cards consume) ──────────────────
  // Findings of the scan on screen: the last scan's keys, or else the most
  // recently scanned target's open findings (e.g. on a fresh browser).
  const lastScan = useMemo(() => {
    if (scanMeta) {
      const byKey = new Map(findings.map((f) => [f.key, f]));
      return { ...scanMeta, findings: scanMeta.keys.map((k) => byKey.get(k)).filter(Boolean) };
    }
    const open = findings.filter((f) => f.status === 'open');
    if (!open.length) return null;
    const target = open[0].target_url;
    const list = open.filter((f) => f.target_url === target);
    return { url: target, final_url: target, at: list[0].last_seen, findings: list, response_headers: [], summary: null };
  }, [scanMeta, findings]);

  const approvals = useMemo(() => Object.fromEntries(
    findings.filter((f) => f.approved_by).map((f) => [f.key, { by: f.approved_by, at: f.approved_at }]),
  ), [findings]);

  const retests = useMemo(() => Object.fromEntries(
    findings.filter((f) => f.retest_result).map((f) => [f.key, { result: f.retest_result, status: f.status, at: f.retested_at }]),
  ), [findings]);

  const audit = useMemo(
    () => [...serverAudit, ...clientErrors].sort((a, b) => toDate(b.at) - toDate(a.at)),
    [serverAudit, clientErrors],
  );

  const value = useMemo(() => ({
    operator, setOperator, system, blueprints, blueprint, ingest, ingesting, openBlueprint,
    health, projects, applications, testCases, executions, executionTotals, findings, refresh, healsToReview, setHealsToReview,
    lastScan, scanHistory, scanning, runScan,
    approvals, approve, retests, retest, retesting, selectedKey, setSelectedKey,
    lastRun, running, runPipeline, addTarget, audit, pipelineRuns, refreshRuns, deployments, refreshDeployments,
  }), [pipelineRuns, refreshRuns, deployments, refreshDeployments, health, projects, applications, testCases, executions, executionTotals, findings, refresh, healsToReview, lastScan, scanHistory, scanning, runScan,
    approvals, approve, retests, retest, retesting, selectedKey, lastRun, running, runPipeline, addTarget, audit, operator, setOperator, system, blueprints, blueprint, ingest, ingesting, openBlueprint]);

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace() {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) throw new Error('useWorkspace must be used inside <WorkspaceProvider>');
  return ctx;
}
