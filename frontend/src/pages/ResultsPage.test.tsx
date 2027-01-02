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
    if (method === 'GET' && url === '/api/tasks/task-1/exports') {
      return Promise.resolve(jsonResponse({ task_id: 'task-1', exports: [] }));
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

  it('creates, downloads and deletes server-side exports', async () => {
    const exportRecord = {
      id: 'export-1',
      task_id: 'task-1',
      format: 'docx',
      filename: 'meridian-task-1-report.docx',
      label: 'Readable document (.docx)',
      download_url: '/api/exports/export-1/download',
      created_at: '2026-12-30T10:05:00+00:00',
      size_bytes: 2048,
    };
    const handle = mockResultsApi({
      'POST /api/tasks/task-1/exports': () => jsonResponse(exportRecord, 201),
      'DELETE /api/exports/export-1': () =>
        jsonResponse({ deleted: true, export_id: 'export-1' }),
    });
    render(<ResultsPage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    expect(await screen.findByRole('heading', { name: 'Exports' })).toBeInTheDocument();
    expect(screen.getByText(/No exports generated for this task yet/i)).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText('Export format'), 'docx');
    await userEvent.click(screen.getByRole('button', { name: 'Create export' }));

    const created = await screen.findByText('meridian-task-1-report.docx');
    expect(created).toBeInTheDocument();
    expect(screen.getByText(/Export generated: meridian-task-1-report.docx/)).toBeInTheDocument();
    expect(screen.getAllByText('Readable document (.docx)').length).toBeGreaterThan(0);
    const postCall = handle.calls.find(
      (call) => call.method === 'POST' && call.url === '/api/tasks/task-1/exports',
    );
    expect(postCall).toBeTruthy();
    const createCall = handle.fetchMock.mock.calls.find(
      (call) => String(call[0]) === '/api/tasks/task-1/exports' && call[1]?.method === 'POST',
    );
    expect(JSON.parse(String(createCall?.[1]?.body))).toEqual({ format: 'docx' });

    const download = screen.getByRole('link', { name: 'Download' });
    expect(download).toHaveAttribute('href', '/api/exports/export-1/download');
    expect(download).toHaveAttribute('download', 'meridian-task-1-report.docx');

    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(screen.queryByText('meridian-task-1-report.docx')).not.toBeInTheDocument(),
    );
    expect(screen.getByText('Export deleted.')).toBeInTheDocument();
    expect(
      handle.calls.some(
        (call) => call.method === 'DELETE' && call.url === '/api/exports/export-1',
      ),
    ).toBe(true);
  });

  it('shows an error when export creation fails', async () => {
    mockResultsApi({
      'POST /api/tasks/task-1/exports': () =>
        jsonResponse({ error: { code: 'export_failed', message: 'Could not write export' } }, 500),
    });
    render(<ResultsPage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    await screen.findByRole('heading', { name: 'Exports' });
    await userEvent.click(screen.getByRole('button', { name: 'Create export' }));
    expect(await screen.findByText(/Export error: Could not write export/)).toBeInTheDocument();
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
