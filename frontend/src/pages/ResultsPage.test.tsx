import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { jsonResponse, sampleResults, sampleTask } from '../test/fixtures';
import { ResultsPage } from './ResultsPage';

function mockResultsApi(overrides: Record<string, () => Response> = {}) {
  const calls: Array<{ url: string; method: string }> = [];
  let resultsCalls = 0;
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method });
    const key = `${method} ${url.split('?')[0]}`;
    if (overrides[key]) return Promise.resolve(overrides[key]());
    if (method === 'GET' && url.startsWith('/api/tasks?')) {
      return Promise.resolve(
        jsonResponse({ tasks: [sampleTask], counts: { total: 1, running: 1 } }),
      );
    }
    if (method === 'GET' && url === '/api/tasks/task-1/results') {
      resultsCalls += 1;
      return Promise.resolve(jsonResponse(sampleResults));
    }
    return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return { calls, fetchMock, getResultsCalls: () => resultsCalls };
}

describe('ResultsPage', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('loads a selected task, shows dynamic schema columns, statuses and report', async () => {
    const handle = mockResultsApi();
    const onNavigate = vi.fn();
    render(<ResultsPage onNavigate={onNavigate} />);

    expect(await screen.findByText(/Select a task to see its structured results/i)).toBeInTheDocument();
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');

    expect(await screen.findByText('Task-specific schema')).toBeInTheDocument();
    expect(screen.getAllByText('book_offer').length).toBeGreaterThan(0);
    expect(screen.getAllByText('title').length).toBeGreaterThan(0);
    expect(screen.getByText('number')).toBeInTheDocument();
    expect(screen.getAllByText('Fixture Guide').length).toBeGreaterThan(0);
    expect(screen.getAllByText('19.99').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Partially Verified').length).toBeGreaterThan(0);
    expect(screen.getByText(/Verified: 2/)).toBeInTheDocument();
    expect(screen.getByText(/Source Unavailable: 1/)).toBeInTheDocument();
    expect(screen.getByText(/- title: Fixture Guide/)).toBeInTheDocument();
    expect(screen.getByText('Fixture Guide Page')).toBeInTheDocument();

    // JSON Schema toggle works with real generated schema data.
    expect(screen.queryByLabelText('Generated JSON Schema')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'View JSON Schema' }));
    const json = screen.getByLabelText('Generated JSON Schema');
    expect(json.textContent).toContain('BookOfferRecord');
    expect(json.textContent).toContain('additionalProperties');
    await userEvent.click(screen.getByRole('button', { name: 'Hide JSON Schema' }));
    expect(screen.queryByLabelText('Generated JSON Schema')).not.toBeInTheDocument();

    // Refresh re-fetches real data.
    const before = handle.getResultsCalls();
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(handle.getResultsCalls()).toBeGreaterThan(before));

    await userEvent.click(screen.getByRole('button', { name: 'Open Evidence Viewer' }));
    expect(onNavigate).toHaveBeenCalledWith('evidence');
    await userEvent.click(screen.getByRole('button', { name: 'Evidence Viewer' }));
    expect(onNavigate).toHaveBeenCalledWith('evidence');
  });

  it('downloads the report as markdown when supported', async () => {
    mockResultsApi();
    const createObjectURL = vi.fn(() => 'blob:fixture');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeObjectURL, configurable: true });
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined);
    render(<ResultsPage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    await screen.findByText('Task-specific schema');
    await userEvent.click(screen.getByRole('button', { name: 'Download report (.md)' }));
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:fixture');
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Report downloaded as Markdown.')).toBeInTheDocument();
    clickSpy.mockRestore();
  });

  it('shows honest empty state when schema generation failed', async () => {
    mockResultsApi({
      'GET /api/tasks/task-1/results': () =>
        jsonResponse({
          ...sampleResults,
          schema: null,
          records: [],
          report_markdown: null,
          verified_count: 0,
          unverified_count: 1,
          error: 'no claim could be verified',
        }),
    });
    render(<ResultsPage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    expect(
      await screen.findByText(/No extraction schema was generated for this task/i),
    ).toBeInTheDocument();
    expect(screen.getByText('No structured records were extracted for this task.')).toBeInTheDocument();
    expect(screen.getByText('No report was generated for this task.')).toBeInTheDocument();
    expect(screen.getByText('no claim could be verified')).toBeInTheDocument();
  });

  it('reports backend errors when results cannot be loaded', async () => {
    mockResultsApi({
      'GET /api/tasks/task-1/results': () =>
        jsonResponse({ error: { code: 'task_not_found', message: 'task was not found' } }, 404),
    });
    render(<ResultsPage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    expect(await screen.findByRole('alert')).toHaveTextContent('task was not found');
  });
});
