import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const api = vi.hoisted(() => ({
  draftStudioTest: vi.fn(),
  verifyStudioSteps: vi.fn(),
  getStudioTests: vi.fn(async () => []),
  saveStudioTest: vi.fn(async () => ({ id: 9 })),
  updateStudioTest: vi.fn(async () => ({ id: 9 })),
  runStudioTest: vi.fn(),
  deleteStudioTest: vi.fn(async () => null),
  exportPlaywright: vi.fn(),
  suggestStudioFlows: vi.fn(),
  importPlaywright: vi.fn(),
  importPlaywrightRepo: vi.fn(),
}));
vi.mock('../services/api', async (importOriginal) => ({ ...(await importOriginal()), ...api }));

const ws = vi.hoisted(() => ({ current: {} }));
vi.mock('../state/Workspace', () => ({ useWorkspace: () => ws.current }));

const { default: TestStudio } = await import('../pages/TestStudio');

const SHOP = { id: 1, name: 'Shop', app_url: 'https://shop.example/login', repo_url: 'https://github.com/acme/shop' };
const step = (action, target, value, status) => ({ action, target, value, description: `${action} ${target || ''}`, status, note: null });
const DRAFT = {
  name: 'Sign in', instruction: 'log in as demo', start_url: SHOP.app_url, source: 'ai', note: null,
  not_covered: ['see the invoices'], problems: [], quarantine: false,
  steps: [
    step('FILL', '#user', 'demo', 'found'),
    step('CLICK', '#login', null, 'found'),
    step('ASSERT_CONTAINS_TEXT', 'body', 'Products', 'found'),
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  window.scrollTo = vi.fn(); // jsdom has no scrolling
  ws.current = { projects: [SHOP, { id: 2, name: 'No site' }], refresh: vi.fn() };
  api.draftStudioTest.mockResolvedValue(DRAFT);
});
afterEach(cleanup);

async function draftIt() {
  render(<TestStudio onNavigate={vi.fn()} />);
  fireEvent.change(screen.getByLabelText('What should the test do?'), { target: { value: 'log in as demo' } });
  fireEvent.click(screen.getByRole('button', { name: /write the steps/i }));
  await screen.findByText('Review the steps');
}

describe('Test Studio', () => {
  it('asks for a project with a site first', () => {
    const onNavigate = vi.fn();
    ws.current = { projects: [{ id: 2, name: 'No site' }], refresh: vi.fn() };
    render(<TestStudio onNavigate={onNavigate} />);
    expect(screen.getByText('No project with a site yet')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Open Projects' }));
    expect(onNavigate).toHaveBeenCalledWith('autopilot');
  });

  it('writes steps from the description and shows how each finds its element', async () => {
    await draftIt();
    expect(api.draftStudioTest).toHaveBeenCalledWith(1, { instruction: 'log in as demo', start_path: null });
    expect(screen.getByText('Written by AI')).toBeTruthy();
    expect(screen.getAllByText('On the page')).toHaveLength(3);
    expect(screen.getByText('see the invoices')).toBeTruthy();
    expect(screen.getByLabelText('Step 1 element').value).toBe('#user');
  });

  it('saves the reviewed steps without the check results', async () => {
    await draftIt();
    fireEvent.click(screen.getByRole('button', { name: 'Save test' }));
    await waitFor(() => expect(api.saveStudioTest).toHaveBeenCalled());
    const [projectId, body] = api.saveStudioTest.mock.calls[0];
    expect(projectId).toBe(1);
    expect(body.name).toBe('Sign in');
    expect(body.steps[0]).toEqual({ action: 'FILL', target: '#user', value: 'demo', description: 'FILL #user' });
    expect(body.steps[1].value).toBeNull();
    expect(Object.keys(body.steps[2])).not.toContain('status');
    await waitFor(() => expect(api.getStudioTests).toHaveBeenCalledTimes(2)); // the list reloads
  });

  it('an edited step must be checked against the page again before saving', async () => {
    api.verifyStudioSteps.mockResolvedValue({ ...DRAFT, steps: [...DRAFT.steps.slice(0, 2), step('ASSERT_CONTAINS_TEXT', 'body', 'Cart', 'found')] });
    await draftIt();
    fireEvent.change(screen.getByLabelText('Step 3 value'), { target: { value: 'Cart' } });
    expect(screen.getByText('Edited: check again')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save test' }).disabled).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'Check against the page' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save test' }).disabled).toBe(false));
    expect(api.verifyStudioSteps.mock.calls[0][1].steps[2].value).toBe('Cart');
  });

  it('a test without a check cannot be saved', async () => {
    api.draftStudioTest.mockResolvedValue({ ...DRAFT, steps: DRAFT.steps.slice(0, 2) });
    await draftIt();
    expect(screen.getByText('Add at least one check, or the test cannot fail.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save test' }).disabled).toBe(true);
  });

  const SAVED = { id: 7, name: 'Sign in', version: 2, quarantined: true, instruction: 'log in',
    steps: [step('NAVIGATE', null, SHOP.app_url, 'page'), ...DRAFT.steps], last_result: null, last_run_id: null };

  it('runs a saved test as a new run and links to it', async () => {
    api.getStudioTests.mockResolvedValue([SAVED]);
    api.runStudioTest.mockResolvedValue({ id: 31, status: 'queued' });
    const onNavigate = vi.fn();
    render(<TestStudio onNavigate={onNavigate} />);
    const row = (await screen.findByText('Sign in')).closest('tr');
    expect(within(row).getByText('Quarantined')).toBeTruthy();
    expect(within(row).getByText('Not run')).toBeTruthy();

    fireEvent.click(within(row).getByRole('button', { name: /^run$/i }));
    expect(await within(row).findByText('queued')).toBeTruthy();
    expect(api.runStudioTest).toHaveBeenCalledWith(SHOP.id, 7);
    fireEvent.click(within(row).getByRole('button', { name: /run #31/i }));
    expect(onNavigate).toHaveBeenCalledWith('runs', { tab: '31' });
  });

  it('links a saved test to its last run', async () => {
    api.getStudioTests.mockResolvedValue([{ ...SAVED, last_run_id: 12,
      last_result: { execution_id: 4, status: 'FAILED', finished_at: null } }]);
    const onNavigate = vi.fn();
    render(<TestStudio onNavigate={onNavigate} />);
    const row = (await screen.findByText('Sign in')).closest('tr');
    expect(within(row).getByText('FAILED')).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: /run #12/i }));
    expect(onNavigate).toHaveBeenCalledWith('runs', { tab: '12' });
  });

  it('deletes a saved test only after asking', async () => {
    api.getStudioTests.mockResolvedValueOnce([SAVED]).mockResolvedValue([]);
    const ask = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    render(<TestStudio onNavigate={vi.fn()} />);
    const row = (await screen.findByText('Sign in')).closest('tr');
    const del = within(row).getByRole('button', { name: 'Delete Sign in' });

    fireEvent.click(del);
    expect(ask).toHaveBeenLastCalledWith('Delete Sign in? Its past results stay in Runs.');
    expect(api.deleteStudioTest).not.toHaveBeenCalled();

    fireEvent.click(del);
    await waitFor(() => expect(api.deleteStudioTest).toHaveBeenCalledWith(SHOP.id, 7));
    expect(await screen.findByText('No Test Studio tests in this project yet.')).toBeTruthy();
    ask.mockRestore();
  });

  it('opens a saved test for editing without its first "open the page" step', async () => {
    api.getStudioTests.mockResolvedValue([{ id: 7, name: 'Sign in', version: 1, quarantined: false, instruction: 'log in',
      steps: [step('NAVIGATE', null, SHOP.app_url, 'page'), ...DRAFT.steps], last_result: null }]);
    render(<TestStudio onNavigate={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    expect(screen.getByText('Edit test')).toBeTruthy();
    expect(screen.getByLabelText('Step 1 element').value).toBe('#user');
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeTruthy();
  });

  it('shows why a draft failed', async () => {
    api.draftStudioTest.mockRejectedValue(new Error('Could not load https://shop.example/login (HTTP 503)'));
    render(<TestStudio onNavigate={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('What should the test do?'), { target: { value: 'log in' } });
    fireEvent.click(screen.getByRole('button', { name: /write the steps/i }));
    expect((await screen.findByRole('alert')).textContent).toContain('HTTP 503');
  });

  it('suggests flows from the code and writes the steps for one', async () => {
    api.suggestStudioFlows.mockResolvedValue({ source: 'ai', note: null, blueprint: { routes: 12 }, flows: [
      { name: 'Checkout', risk: 'high', why: 'It is where revenue happens.', instruction: 'Add the first product to the cart and check it shows 1 item' },
    ] });
    render(<TestStudio onNavigate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Suggest from my code' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Write the steps for Checkout' }));
    await screen.findByText('Review the steps');
    expect(api.draftStudioTest).toHaveBeenCalledWith(1, { instruction: 'Add the first product to the cart and check it shows 1 item', start_path: null });
    expect(screen.getByLabelText('What should the test do?').value).toContain('Add the first product');
  });

  it('imports a Playwright file and opens a test for review, listing what was not imported', async () => {
    api.importPlaywright.mockResolvedValue({ files: [{ file: 'auth.spec.ts', skipped_tests: 1, tests: [
      { name: 'signs in', steps: DRAFT.steps, not_imported: ['await helpers.logout(page)'], problems: [], quarantine: false },
    ] }] });
    render(<TestStudio onNavigate={vi.fn()} />);
    const file = new File(["test('signs in', async ({ page }) => {})"], 'auth.spec.ts', { type: 'text/plain' });
    file.text ??= async () => "test('signs in', async ({ page }) => {})";
    fireEvent.change(screen.getByLabelText(/Upload a .spec file/), { target: { files: [file] } });
    expect(await screen.findByText(/1 skipped test/)).toBeTruthy();
    expect(api.importPlaywright).toHaveBeenCalledWith(1, expect.stringContaining('signs in'), 'auth.spec.ts');
    fireEvent.click(screen.getByRole('button', { name: 'Review signs in' }));
    expect(await screen.findByText('Imported from Playwright')).toBeTruthy();
    expect(screen.getByText('await helpers.logout(page)')).toBeTruthy();
    expect(screen.getByLabelText('Step 1 element').value).toBe('#user');
  });

  it('imports every Playwright test of the linked repository', async () => {
    api.importPlaywrightRepo.mockResolvedValue({ files: [{ file: 'e2e/cart.spec.ts', skipped_tests: 0, tests: [
      { name: 'adds to cart', steps: DRAFT.steps, not_imported: [], problems: [], quarantine: true },
    ] }] });
    render(<TestStudio onNavigate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Import from repository/ }));
    expect(await screen.findByText('adds to cart')).toBeTruthy();
    expect(screen.getByText(/will be quarantined/)).toBeTruthy();
    expect(api.importPlaywrightRepo).toHaveBeenCalledWith(1);
  });
});
