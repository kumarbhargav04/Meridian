import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { jsonResponse, sampleTask } from '../test/fixtures';
import { HistoryPage } from './HistoryPage';

describe('HistoryPage', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists persisted tasks and executes cancel, retry and delete commands', async () => {
    const failedTask = {
      ...sampleTask,
      id: 'task-2',
      title: 'Failed task',
      status: 'failed',
      error: 'navigation_failed',
    };
    const calls: Array<{ url: string; method: string }> = [];
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      calls.push({ url, method });
      if (method === 'GET' && url.startsWith('/api/tasks')) {
        return Promise.resolve(
          jsonResponse({ tasks: [sampleTask, failedTask], counts: { total: 2, running: 1, failed: 1 } }),
        );
      }
      if (method === 'POST' && url === '/api/tasks/task-1/cancel') {
        return Promise.resolve(jsonResponse({ ...sampleTask, status: 'cancelled' }, 202));
      }
      if (method === 'POST' && url === '/api/tasks/task-2/retry') {
        return Promise.resolve(jsonResponse({ ...failedTask, status: 'queued' }, 202));
      }
      if (method === 'DELETE' && url === '/api/tasks/task-2') {
        return Promise.resolve(jsonResponse({ deleted: true, task_id: 'task-2' }));
      }
      return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
    });
    vi.stubGlobal('fetch', fetchMock);
    const onNavigate = vi.fn();
    render(<HistoryPage onNavigate={onNavigate} />);

    expect(await screen.findByText('Fixture research task')).toBeInTheDocument();
    expect(screen.getByText('Failed task')).toBeInTheDocument();
    expect(screen.getByText('navigation_failed')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'POST' && call.url === '/api/tasks/task-1/cancel')).toBe(
        true,
      ),
    );

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'POST' && call.url === '/api/tasks/task-2/retry')).toBe(
        true,
      ),
    );

    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'DELETE' && call.url === '/api/tasks/task-2')).toBe(true),
    );

    await userEvent.click(screen.getAllByRole('button', { name: 'Open' })[0]);
    expect(onNavigate).toHaveBeenCalledWith('new-task');
    expect(window.localStorage.getItem('meridian.selectedTaskId')).toBe('task-1');
  });

  it('shows an empty state when there are no tasks', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse({ tasks: [], counts: { total: 0 } })),
    );
    render(<HistoryPage onNavigate={() => undefined} />);
    expect(await screen.findByText(/No tasks match this filter/i)).toBeInTheDocument();
  });

  it('reports backend errors from task commands', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if ((init?.method ?? 'GET') === 'GET') {
        return Promise.resolve(
          jsonResponse({ tasks: [sampleTask], counts: { total: 1, running: 1 } }),
        );
      }
      if (url.endsWith('/cancel')) {
        return Promise.resolve(
          jsonResponse({ error: { code: 'invalid_state', message: 'task is already cancelled' } }, 409),
        );
      }
      return Promise.resolve(jsonResponse({ detail: 'not found' }, 404));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<HistoryPage onNavigate={() => undefined} />);
    await screen.findByText('Fixture research task');
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByText('task is already cancelled')).toBeInTheDocument();
  });
});
