import { describe, expect, it } from 'vitest';
import {
  confidenceLabel, deployState, pct, testDetail,
} from '../lib/derive';

describe('pct', () => {
  it('shows a dash when there is no rate', () => {
    expect(pct(null)).toBe('—');
    expect(pct(0.875)).toBe('87.5%');
  });
});

describe('usePersistentState', () => {
  it('remembers a value across mounts and survives bad stored data', async () => {
    const { renderHook, act } = await import('@testing-library/react');
    const { default: usePersistentState } = await import('../lib/usePersistentState');
    localStorage.setItem('testsphere.t.bad', '{not json');
    const bad = renderHook(() => usePersistentState('t.bad', 'all'));
    expect(bad.result.current[0]).toBe('all');

    const first = renderHook(() => usePersistentState('t.filter', 'all'));
    act(() => first.result.current[1]('FAILED'));
    first.unmount();
    const second = renderHook(() => usePersistentState('t.filter', 'all'));
    expect(second.result.current[0]).toBe('FAILED');
  });
});

describe('deployState', () => {
  it('follows the newest deployment', () => {
    expect(deployState([], [{ deploy_hook_url: 'https://api.render.com/deploy/x' }])).toEqual({ state: 'idle', note: 'Ready to deploy' });
    expect(deployState([{ status: 'verifying', commit: 'abcdef123' }])).toEqual({ state: 'running', note: 'Verifying · abcdef1' });
    expect(deployState([{ status: 'verified', commit: null }]).state).toBe('done');
    expect(deployState([{ status: 'rolled_back' }])).toEqual({ state: 'waiting', note: 'Rolled back' });
    expect(deployState([{ status: 'rollback_failed' }])).toEqual({ state: 'failed', note: 'Rollback failed' });
  });
});

describe('test results in reports', () => {
  it('a passed test says what it checked and how long it took', () => {
    const d = testDetail({ status: 'PASSED', category: 'smoke', checks: ["Page title contains 'CareLink'"], duration_ms: 1234 });
    expect(d).toEqual({ kind: 'ok', text: "Page title contains 'CareLink'", time: '1.2 s' });
  });
  it('an older run without recorded checks describes the test type', () => {
    expect(testDetail({ status: 'PASSED', category: 'link' }).text).toBe('Linked page loads with its title and heading');
    expect(testDetail({ status: 'PASSED', category: 'whatever' }).text).toBe('Saved test');
  });
  it('a failure shows its error, with older escaped line breaks as spaces', () => {
    // Older runs stored the page text escaped: a backslash and an n, not a line break
    expect(testDetail({ status: 'FAILED', error: String.raw`expected x in "a\nb"` }))
      .toMatchObject({ kind: 'error', text: 'expected x in "a b"' });
  });
  it('a healed pass says so', () => {
    expect(testDetail({ status: 'PASSED', healed: true, category: 'smoke' }).text).toMatch(/healed$/);
  });
});

describe('security checks on the dashboard', () => {
  it('says when an XSS was proven in a browser and when a finding needs a manual look', () => {
    expect(confidenceLabel({ check_id: 'SEC-XSS-REFLECTED', confidence: 1 }).text).toMatch(/Confirmed/);
    expect(confidenceLabel({ check_id: 'SEC-XSS-REFLECTED', confidence: 0.5 }).text).toMatch(/Not confirmed/);
    expect(confidenceLabel({ check_id: 'SEC-HDR-CSP', confidence: 0.9 })).toBeNull();
  });
});
