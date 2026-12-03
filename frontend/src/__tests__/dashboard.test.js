import { describe, expect, it } from 'vitest';
import { runPassRate, searchWorkspace } from '../lib/dashboard';

const run = (id, passed, total, extra = {}) => ({
  id, status: 'passed', project_id: 1, project_name: 'Shop', created_at: `2026-11-${String(id).padStart(2, '0')}T10:00:00Z`,
  finished_at: `2026-11-${String(id).padStart(2, '0')}T10:05:00Z`, summary: { total, passed, failed: total - passed, healed: 0 },
  tests: [], ...extra,
});

describe('workspace helpers', () => {
  it('a run without tests has no pass rate', () => {
    expect(runPassRate(run(1, 0, 0))).toBeNull();
    expect(runPassRate(run(2, 3, 4))).toBe(0.75);
  });

  it('search finds projects, runs, tests and findings', () => {
    const ws = {
      projects: [{ id: 1, name: 'RealWorld FastAPI', app_url: 'https://realworld.example' }],
      pipelineRuns: [{ id: 7842, project_name: 'RealWorld FastAPI', status: 'running' }],
      testCases: [{ name: 'Sign in works', category: 'studio' }, { name: 'Old', retired: true }],
      findings: [{ title: 'Missing CSP header', severity: 'medium' }],
    };
    expect(searchWorkspace(ws, 'realworld').map((h) => h.kind)).toEqual(['Project', 'Run']);
    expect(searchWorkspace(ws, '#7842')[0]).toMatchObject({ page: 'runs', tab: '7842' });
    expect(searchWorkspace(ws, 'sign in')[0].kind).toBe('Test');
    expect(searchWorkspace(ws, 'csp')[0].kind).toBe('Finding');
    expect(searchWorkspace(ws, 'old')).toEqual([]);
    expect(searchWorkspace(ws, '  ')).toEqual([]);
  });
});
