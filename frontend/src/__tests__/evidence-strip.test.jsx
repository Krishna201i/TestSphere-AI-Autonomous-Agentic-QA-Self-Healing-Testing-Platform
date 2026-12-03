import React from 'react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

const api = vi.hoisted(() => ({
  getTestExecution: vi.fn(),
  getArtifact: vi.fn(async () => new Blob(['png'])),
}));
vi.mock('../services/api', () => api);

const { orderTests } = await import('../lib/useRunShots');
const { default: EvidenceStrip } = await import('../components/EvidenceStrip');

beforeAll(() => {
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:shot-${(n += 1)}`);
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

const t = (id, status, page, extra = {}) => ({ execution_id: id, name: `Test ${id}`, status, page, ...extra });

describe('orderTests', () => {
  it('puts failures first, then heals, then passes, one per result and page, at most the limit', () => {
    const tests = [
      t(1, 'PASSED', '/'), t(2, 'FAILED', '/login'), t(3, 'HEALED', '/', { healed: true }), t(4, 'FAILED', '/login'),
      t(5, 'ERROR', '/cart'), t(6, 'PASSED', '/about'), t(7, 'PASSED', '/'), { name: 'never ran', status: 'FAILED' },
    ];
    const picked = orderTests(tests, 4);
    expect(picked.map((p) => p.test.execution_id)).toEqual([2, 5, 3, 1]);
    // Test 4 failed on the same page as test 2: counted, not shown twice
    expect(picked[0].more).toBe(1);
    expect(picked[3].more).toBe(1);
    expect(orderTests([], 6)).toEqual([]);
  });
});

describe('EvidenceStrip', () => {
  it('captions a heal with the selector that broke and the one that replaced it', async () => {
    api.getTestExecution.mockImplementation(async (id) => ({
      steps: id === 3
        ? [{ screenshot: 'a.png', healing: { original_locator: '#buy-backpack', selected_locator: 'button.buy' } }]
        : [{ screenshot: 'b.png' }],
    }));
    const run = { id: 7, summary: { total: 2 }, tests: [
      t(3, 'HEALED', '/', { healed: true, name: 'Add the backpack · /' }),
      t(2, 'FAILED', '/login', { diagnosis: { label: 'Check did not hold' } }),
    ] };
    render(<EvidenceStrip run={run} />);
    expect(await screen.findByText('#buy-backpack')).toBeTruthy();
    expect(screen.getByText('button.buy')).toBeTruthy();
    expect(screen.getByText('Check did not hold')).toBeTruthy();
    // The page is its own line, so the name loses its " · /" suffix
    expect(screen.getByRole('img', { name: 'Screenshot: Add the backpack' })).toBeTruthy();
    // Failure first, and each shot opens its test in the run
    const links = screen.getAllByRole('link').map((a) => a.getAttribute('href'));
    expect(links).toEqual(['#/runs/7', '#/runs/7/2', '#/runs/7/3']);
  });

  it('shows nothing for a run without screenshots, or no run', async () => {
    api.getTestExecution.mockResolvedValue({ steps: [{ screenshot: null }] });
    const { container, rerender } = render(<EvidenceStrip run={{ id: 1, tests: [t(1, 'PASSED', '/')] }} />);
    await vi.waitFor(() => expect(api.getTestExecution).toHaveBeenCalled());
    expect(container.textContent).toBe('');
    rerender(<EvidenceStrip run={null} />);
    expect(container.textContent).toBe('');
  });
});

describe('RunHeadline', () => {
  it('says "All" only when every test passed: a passed run can hold a quarantined failure', async () => {
    const { RunHeadline } = await import('../components/Verdict');
    const { container, rerender } = render(<p><RunHeadline run={{ status: 'passed', summary: { total: 2, passed: 2, healed: 0 } }} /></p>);
    expect(container.textContent).toBe('All 2 tests passed');
    rerender(<p><RunHeadline run={{ status: 'passed', summary: { total: 2, passed: 1, healed: 0, quarantined_failed: 1 } }} /></p>);
    expect(container.textContent).toBe('1 of 2 tests passed');
    rerender(<p><RunHeadline run={{ status: 'failed', summary: { total: 49, failed: 5, healed: 1 } }} /></p>);
    expect(container.textContent).toBe('5 of 49 tests failed, 1 healed');
    rerender(<p><RunHeadline run={{ status: 'running' }} /></p>);
    expect(container.textContent).toBe('');
  });
});
