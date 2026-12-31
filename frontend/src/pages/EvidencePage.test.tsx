import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { jsonResponse, sampleEvidence, sampleTask } from '../test/fixtures';
import { EvidencePage } from './EvidencePage';

function mockEvidenceApi(overrides: Record<string, () => Response> = {}) {
  const calls: Array<{ url: string; method: string }> = [];
  let evidenceCalls = 0;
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
    if (method === 'GET' && url === '/api/tasks/task-1/evidence') {
      evidenceCalls += 1;
      return Promise.resolve(jsonResponse(sampleEvidence));
    }
    return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return { calls, getEvidenceCalls: () => evidenceCalls };
}

describe('EvidencePage', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows claim provenance, verification checks, sources and filtering', async () => {
    const handle = mockEvidenceApi();
    const onNavigate = vi.fn();
    render(<EvidencePage onNavigate={onNavigate} />);

    expect(
      await screen.findByText(/Select a task to inspect its claims/i),
    ).toBeInTheDocument();
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');

    expect(await screen.findByText(/Verification overview/)).toBeInTheDocument();
    expect(screen.getByText(/Verified: 1/)).toBeInTheDocument();
    expect(screen.getByText(/Source Unavailable: 1/)).toBeInTheDocument();

    // Claim cards include value, quote, source URL, timestamp, method, confidence and uncertainty.
    expect(screen.getByLabelText('Claim claim-1')).toBeInTheDocument();
    expect(screen.getByLabelText('Claim claim-2')).toBeInTheDocument();
    expect(screen.getByText('title: Fixture Guide')).toBeInTheDocument();
    expect(screen.getAllByText("The book 'Fixture Guide' costs 19.99 USD.").length).toBeGreaterThan(0);
    const links = screen.getAllByRole('link', { name: 'https://fixture.example/page-1' });
    expect(links.length).toBeGreaterThan(0);
    expect(links[0]).toHaveAttribute('href', 'https://fixture.example/page-1');
    expect(links[0]).toHaveAttribute('target', '_blank');
    expect(screen.getAllByText('deterministic_evidence_checks').length).toBeGreaterThan(0);
    expect(screen.getAllByText('llm_extraction').length).toBeGreaterThan(0);
    expect(screen.getByText(/93% · uncertainty: low/)).toBeInTheDocument();
    expect(screen.getByText(/verbatim evidence found on fetched page/)).toBeInTheDocument();
    expect(screen.getByText('source_available')).toBeInTheDocument();
    expect(screen.getAllByText(/HTTP 403 blocked/).length).toBeGreaterThan(0);

    // Status filter narrows the real claim list.
    await userEvent.selectOptions(screen.getByLabelText('Verification status'), 'verified');
    expect(screen.queryByLabelText('Claim claim-2')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Claim claim-1')).toBeInTheDocument();
    expect(screen.getByText('Showing 1 of 2')).toBeInTheDocument();

    // Search works together with the filter.
    await userEvent.selectOptions(screen.getByLabelText('Verification status'), '');
    await userEvent.type(screen.getByLabelText('Search evidence'), 'stock');
    expect(screen.getByLabelText('Claim claim-2')).toBeInTheDocument();
    expect(screen.queryByLabelText('Claim claim-1')).not.toBeInTheDocument();

    // Unavailable sources and visited pages are listed honestly.
    expect(screen.getByText('Unavailable / blocked sources')).toBeInTheDocument();
    expect(screen.getAllByText('https://fixture.example/page-2').length).toBeGreaterThan(0);

    // Refresh re-fetches evidence.
    const before = handle.getEvidenceCalls();
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(handle.getEvidenceCalls()).toBeGreaterThan(before));

    await userEvent.click(screen.getByRole('button', { name: 'Open Research Results' }));
    expect(onNavigate).toHaveBeenCalledWith('results');
  });

  it('shows conflicts and duplicates when sources disagree', async () => {
    mockEvidenceApi({
      'GET /api/tasks/task-1/evidence': () =>
        jsonResponse({
          ...sampleEvidence,
          conflicts: [
            {
              entity: 'widget pro',
              field: 'price',
              values: ['10', '12'],
              claim_ids: ['claim-a', 'claim-b'],
              detail: 'sources disagree on price',
            },
          ],
          duplicates: [
            {
              id: 'claim-c',
              duplicate_of: 'claim-a',
              field: 'title',
              entity: 'widget pro',
              source_url: 'https://fixture.example/page-1',
            },
          ],
        }),
    });
    render(<EvidencePage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    expect(await screen.findByText('Cross-source conflicts')).toBeInTheDocument();
    expect(screen.getByText('10 vs 12')).toBeInTheDocument();
    expect(screen.getByText('sources disagree on price')).toBeInTheDocument();
    expect(screen.getByText('Duplicate claims')).toBeInTheDocument();
    expect(screen.getByText('claim-c')).toBeInTheDocument();
  });

  it('reports backend errors when evidence cannot be loaded', async () => {
    mockEvidenceApi({
      'GET /api/tasks/task-1/evidence': () =>
        jsonResponse({ error: { code: 'task_not_found', message: 'task was not found' } }, 404),
    });
    render(<EvidencePage onNavigate={() => undefined} />);
    await screen.findByRole('option', { name: /Fixture research task/ });
    await userEvent.selectOptions(screen.getByLabelText('Task'), 'task-1');
    expect(await screen.findByRole('alert')).toHaveTextContent('task was not found');
  });
});
