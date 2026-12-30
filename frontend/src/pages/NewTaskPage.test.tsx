import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  jsonResponse,
  sampleApproval,
  sampleEvents,
  sampleTask,
} from '../test/fixtures';
import { NewTaskPage } from './NewTaskPage';

function routeFetch(overrides: Record<string, () => Response> = {}) {
  const calls: Array<{ url: string; method: string; body?: unknown }> = [];
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    const key = `${method} ${url.split('?')[0]}`;
    if (overrides[key]) return Promise.resolve(overrides[key]());
    if (method === 'GET' && url.startsWith('/api/tasks?')) {
      return Promise.resolve(jsonResponse({ tasks: [sampleTask], counts: { total: 1, running: 1 } }));
    }
    if (method === 'GET' && url === '/api/tasks/task-1') {
      return Promise.resolve(jsonResponse(sampleTask));
    }
    if (method === 'GET' && url.startsWith('/api/tasks/task-1/events')) {
      return Promise.resolve(jsonResponse({ events: sampleEvents }));
    }
    return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return { fetchMock, calls };
}

describe('NewTaskPage', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('creates a task through the API and shows persisted events', async () => {
    const createdTask = { ...sampleTask, status: 'queued', title: 'Pricing research' };
    const { calls } = routeFetch({
      'POST /api/tasks': () => jsonResponse(createdTask, 201),
      'GET /api/tasks/task-1': () => jsonResponse(createdTask),
    });
    render(<NewTaskPage onNavigate={() => undefined} />);

    await userEvent.type(screen.getByLabelText('Task prompt'), 'Research pricing pages');
    await userEvent.type(screen.getByLabelText('Title (optional)'), 'Pricing research');
    await userEvent.click(screen.getByRole('button', { name: 'Create task' }));

    expect(await screen.findByText('queued')).toBeInTheDocument();
    const postCall = calls.find((call) => call.method === 'POST' && call.url === '/api/tasks');
    expect(postCall?.body).toEqual({
      prompt: 'Research pricing pages',
      title: 'Pricing research',
      auto_start: true,
    });
    expect(await screen.findByText('browser.navigated')).toBeInTheDocument();
    expect(screen.getByText('task.created')).toBeInTheDocument();
  });

  it('shows a pending approval and records an approve decision', async () => {
    const withApproval = { ...sampleTask, pending_approval: sampleApproval };
    let decided = false;
    const { calls } = routeFetch({
      'GET /api/tasks/task-1': () =>
        jsonResponse(decided ? { ...sampleTask, pending_approval: null } : withApproval),
      'POST /api/approvals/approval-1/decision': () => {
        decided = true;
        return jsonResponse({ approval: { ...sampleApproval, status: 'approved' }, task: sampleTask }, 202);
      },
    });
    window.localStorage.setItem('meridian.selectedTaskId', 'task-1');
    render(<NewTaskPage onNavigate={() => undefined} />);

    expect(await screen.findByText('Human approval required')).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('Decision note (optional)'), 'looks fine');
    await userEvent.click(screen.getByRole('button', { name: 'Approve action' }));

    await waitFor(() => expect(decided).toBe(true));
    const decision = calls.find((call) => call.url === '/api/approvals/approval-1/decision');
    expect(decision?.body).toEqual({ decision: 'approve', reason: 'looks fine' });
    await waitFor(() => expect(screen.queryByText('Human approval required')).not.toBeInTheDocument());
  });

  it('cancels an active task via the lifecycle endpoint', async () => {
    let cancelled = false;
    const { calls } = routeFetch({
      'GET /api/tasks/task-1': () =>
        jsonResponse(cancelled ? { ...sampleTask, status: 'cancelled' } : sampleTask),
      'POST /api/tasks/task-1/cancel': () => {
        cancelled = true;
        return jsonResponse({ ...sampleTask, status: 'cancelled' }, 202);
      },
    });
    window.localStorage.setItem('meridian.selectedTaskId', 'task-1');
    render(<NewTaskPage onNavigate={() => undefined} />);

    const cancelButton = await screen.findByRole('button', { name: 'Cancel task' });
    await userEvent.click(cancelButton);

    await waitFor(() =>
      expect(calls.some((call) => call.method === 'POST' && call.url === '/api/tasks/task-1/cancel')).toBe(
        true,
      ),
    );
    expect(await screen.findByText('cancelled')).toBeInTheDocument();
  });

  it('ignores a stale task response after switching tasks', async () => {
    let resolveTask1!: (response: Response) => void;
    let resolveEvents1!: (response: Response) => void;
    const task1Detail = new Promise<Response>((resolve) => {
      resolveTask1 = resolve;
    });
    const task1Events = new Promise<Response>((resolve) => {
      resolveEvents1 = resolve;
    });
    const task2 = {
      ...sampleTask,
      id: 'task-2',
      title: 'Second task',
      status: 'completed' as const,
    };
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (method === 'GET' && url.startsWith('/api/tasks?')) {
        return Promise.resolve(jsonResponse({ tasks: [sampleTask, task2], counts: { total: 2 } }));
      }
      if (method === 'GET' && url === '/api/tasks/task-1') return task1Detail;
      if (method === 'GET' && url.startsWith('/api/tasks/task-1/events')) return task1Events;
      if (method === 'GET' && url === '/api/tasks/task-2') {
        return Promise.resolve(jsonResponse(task2));
      }
      if (method === 'GET' && url.startsWith('/api/tasks/task-2/events')) {
        return Promise.resolve(jsonResponse({ events: [] }));
      }
      return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
    });
    vi.stubGlobal('fetch', fetchMock);
    window.localStorage.setItem('meridian.selectedTaskId', 'task-1');
    render(<NewTaskPage onNavigate={() => undefined} />);
    const picker = await screen.findByLabelText('Task');
    await screen.findByRole('option', { name: /Second task/ });
    await userEvent.selectOptions(picker, 'task-2');
    expect(await screen.findByText('Second task')).toBeInTheDocument();

    resolveTask1(jsonResponse(sampleTask));
    resolveEvents1(jsonResponse({ events: sampleEvents }));
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(screen.getByText('Second task')).toBeInTheDocument();
    expect(screen.queryByText('Fixture research task')).not.toBeInTheDocument();
  });

  it('rejects too-short prompts without calling the API', async () => {
    const { calls } = routeFetch();
    render(<NewTaskPage onNavigate={() => undefined} />);
    const prompt = screen.getByLabelText('Task prompt');
    await userEvent.type(prompt, 'hi');
    // Bypass native constraint validation to exercise the component guard.
    prompt.removeAttribute('required');
    await userEvent.click(screen.getByRole('button', { name: 'Create task' }));
    expect(await screen.findByText(/at least 3 characters/i)).toBeInTheDocument();
    expect(calls.some((call) => call.method === 'POST')).toBe(false);
  });
});
