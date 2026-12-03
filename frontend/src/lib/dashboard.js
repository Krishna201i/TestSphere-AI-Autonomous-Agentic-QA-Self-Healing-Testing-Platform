/**
 * Small helpers over workspace data: a run's pass rate, and search across
 * projects, runs, tests and findings.  Tested in __tests__/dashboard.test.js.
 */

/** Share of a run's tests that passed (healed counts as passed), or null without tests. */
export function runPassRate(run) {
  const s = run?.summary;
  return s && s.total ? s.passed / s.total : null;
}

/** Search the workspace: projects, runs, tests and findings matching *query*. */
export function searchWorkspace(ws, query, limit = 8) {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const hit = (...fields) => fields.some((f) => String(f || '').toLowerCase().includes(q));
  const out = [];
  for (const p of ws.projects || []) {
    if (hit(p.name, p.app_url, p.repo_url)) out.push({ kind: 'Project', label: p.name, detail: p.app_url, page: 'autopilot' });
  }
  for (const r of ws.pipelineRuns || []) {
    if (hit(`#${r.id}`, `run ${r.id}`, r.project_name, r.status)) {
      out.push({ kind: 'Run', label: `Run #${r.id} · ${r.project_name}`, detail: r.status, page: 'runs', tab: String(r.id) });
    }
  }
  for (const t of ws.testCases || []) {
    if (!t.retired && hit(t.name, t.category)) out.push({ kind: 'Test', label: t.name, detail: t.category, page: 'studio' });
  }
  for (const f of ws.findings || []) {
    if (hit(f.title, f.check_id, f.target_url)) out.push({ kind: 'Finding', label: f.title, detail: f.severity, page: 'security' });
  }
  return out.slice(0, limit);
}
