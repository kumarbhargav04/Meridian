import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  jsonResponse,
  sampleAction,
  sampleChallenge,
  sampleLive,
  sampleTask,
} from '../test/fixtures';
import { LiveBrowserPage } from './LiveBrowserPage';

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
      return Promise.resolve(jsonResponse({ tasks: [sampleTask], counts: { total: 1 } }));
    }
    if (method === 'GET' && url === '/api/tasks/task-1') {
      return Promise.resolve(jsonResponse(sampleTask));
    }
    if (method === 'GET' && url === '/api/tasks/task-1/browser/live') {
      return Promise.resolve(jsonResponse(sampleLive));
    }
    if (method === 'GET' && url === '/api/tasks/task-1/browser/actions') {
      return Promise.resolve(jsonResponse({ actions: [sampleAction] }));
    }
    if (method === 'GET' && url === '/api/tasks/task-1/browser/challenges') {
      return Promise.resolve(jsonResponse({ challenges: [] }));
    }
    return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return { fetchMock, calls };
}

describe('LiveBrowserPage', () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.localStorage.setItem('meridian.selectedTaskId', 'task-1');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the real screenshot, URL and action history from the API', async () => {
    routeFetch();
    render(<LiveBrowserPage onNavigate={() => undefined} />);

    const img = await screen.findByRole('img', { name: 'Live browser screenshot' });
    expect(img.getAttribute('src')).toMatch(/^data:image\/png;base64,/);
    expect(await screen.findByText('Fixture Home')).toBeInTheDocument();
    expect(screen.getAllByText('https://fixture.example/home').length).toBeGreaterThan(0);
    expect(screen.getByText('headless session')).toBeInTheDocument();
    expect(screen.getByText(/selector=#next/)).toBeInTheDocument();
  });

  it('navigates and runs a browser action through the API', async () => {
    const { calls } = routeFetch({
      'POST /api/tasks/task-1/browser/navigate': () =>
        jsonResponse({
          task_id: 'task-1',
          session_id: 'session-1',
          page_id: 'page-1',
          url: 'https://fixture.example/page-2',
          title: 'Page Two',
          headless: true,
          visible: false,
          challenge: null,
        }),
      'POST /api/tasks/task-1/browser/actions': () =>
        jsonResponse({
          status: 'completed',
          action: sampleAction,
          result: {
            page_id: 'page-1',
            url: 'https://fixture.example/home',
            title: 'Fixture Home',
            elapsed_ms: 12,
            detail: { tag: 'a' },
          },
        }),
    });
    render(<LiveBrowserPage onNavigate={() => undefined} />);
    await screen.findByRole('img', { name: 'Live browser screenshot' });

    await userEvent.type(screen.getByLabelText('URL'), 'https://fixture.example/page-2');
    await userEvent.click(screen.getByRole('button', { name: 'Navigate' }));
    await waitFor(() =>
      expect(
        calls.some((call) => call.method === 'POST' && call.url.endsWith('/browser/navigate')),
      ).toBe(true),
    );
    const navCall = calls.find((call) => call.url.endsWith('/browser/navigate'));
    expect(navCall?.body).toEqual({ url: 'https://fixture.example/page-2', visible: false });

    await userEvent.type(screen.getByLabelText('Selector'), '#click-btn');
    await userEvent.click(screen.getByRole('button', { name: 'Run action' }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'POST' && call.url.endsWith('/browser/actions'))).toBe(
        true,
      ),
    );
    const actionCall = calls.find((call) => call.method === 'POST' && call.url.endsWith('/browser/actions'));
    expect(actionCall?.body).toEqual({ action: 'click', selector: '#click-btn' });
    expect(await screen.findByText(/Action completed/i)).toBeInTheDocument();
  });

  it('shows a challenge and wires visible, re-check and unavailable controls', async () => {
    const challengedTask = { ...sampleTask, status: 'needs_intervention', open_challenge: sampleChallenge };
    const challengedLive = { ...sampleLive, challenge: sampleChallenge };
    const { calls } = routeFetch({
      'GET /api/tasks/task-1': () => jsonResponse(challengedTask),
      'GET /api/tasks/task-1/browser/live': () => jsonResponse(challengedLive),
      'GET /api/tasks/task-1/browser/challenges': () =>
        jsonResponse({ challenges: [sampleChallenge] }),
      'POST /api/tasks/task-1/challenge/visible': () =>
        jsonResponse({
          task_id: 'task-1',
          session_id: 'session-2',
          page_id: 'page-2',
          url: 'https://fixture.example/captcha',
          title: 'Just a moment...',
          headless: false,
          visible: true,
          challenge: sampleChallenge,
        }),
      'POST /api/tasks/task-1/challenge/recheck': () =>
        jsonResponse({
          resolved: false,
          challenge: sampleChallenge,
          url: 'https://fixture.example/captcha',
          title: 'Just a moment...',
          signals: ['title:just a moment'],
          message: 'The challenge is still present.',
          task: challengedTask,
        }),
      'POST /api/tasks/task-1/challenge/unavailable': () =>
        jsonResponse({ challenge: { ...sampleChallenge, status: 'unavailable' }, task: sampleTask }),
    });
    render(<LiveBrowserPage onNavigate={() => undefined} />);

    expect(await screen.findByRole('heading', { name: 'Manual verification required' })).toBeInTheDocument();
    expect(screen.getAllByText(/title:just a moment, dom:challenge_widget/).length).toBeGreaterThan(0);

    await userEvent.click(screen.getByRole('button', { name: 'Open visible browser' }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.endsWith('/challenge/visible'))).toBe(true),
    );

    await userEvent.click(screen.getByRole('button', { name: 'Re-check challenge' }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.endsWith('/challenge/recheck'))).toBe(true),
    );
    expect(await screen.findByText(/Still blocked/i)).toBeInTheDocument();

    await userEvent.type(
      screen.getByLabelText('Reason the source is unavailable (optional)'),
      'could not verify',
    );
    await userEvent.click(screen.getByRole('button', { name: 'Mark source unavailable' }));
    await waitFor(() =>
      expect(calls.some((call) => call.url.endsWith('/challenge/unavailable'))).toBe(true),
    );
    const unavailableCall = calls.find((call) => call.url.endsWith('/challenge/unavailable'));
    expect(unavailableCall?.body).toEqual({ reason: 'could not verify' });
  });

  it('ignores stale live-view responses after switching tasks', async () => {
    let resolveTask1Live!: (response: Response) => void;
    const task1Live = new Promise<Response>((resolve) => {
      resolveTask1Live = resolve;
    });
    const task2 = { ...sampleTask, id: 'task-2', title: 'Second task' };
    const live2 = {
      ...sampleLive,
      task_id: 'task-2',
      session_id: 'session-2',
      page_id: 'page-2',
      url: 'https://fixture.example/second',
      title: 'Second Live View',
    };
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/tasks?')) {
        return Promise.resolve(jsonResponse({ tasks: [sampleTask, task2], counts: { total: 2 } }));
      }
      if (url === '/api/tasks/task-1') return Promise.resolve(jsonResponse(sampleTask));
      if (url === '/api/tasks/task-1/browser/live') return task1Live;
      if (url === '/api/tasks/task-1/browser/actions') {
        return Promise.resolve(jsonResponse({ actions: [] }));
      }
      if (url === '/api/tasks/task-1/browser/challenges') {
        return Promise.resolve(jsonResponse({ challenges: [] }));
      }
      if (url === '/api/tasks/task-2') return Promise.resolve(jsonResponse(task2));
      if (url === '/api/tasks/task-2/browser/live') return Promise.resolve(jsonResponse(live2));
      if (url === '/api/tasks/task-2/browser/actions') {
        return Promise.resolve(jsonResponse({ actions: [] }));
      }
      if (url === '/api/tasks/task-2/browser/challenges') {
        return Promise.resolve(jsonResponse({ challenges: [] }));
      }
      return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<LiveBrowserPage onNavigate={() => undefined} />);
    const picker = await screen.findByLabelText('Task');
    await screen.findByRole('option', { name: /Second task/ });
    await userEvent.selectOptions(picker, 'task-2');
    expect(await screen.findByText('Second Live View')).toBeInTheDocument();

    resolveTask1Live(jsonResponse(sampleLive));
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(screen.getByText('Second Live View')).toBeInTheDocument();
    expect(screen.queryByText('Fixture Home')).not.toBeInTheDocument();
  });

  it('reports a backend policy denial without pretending it succeeded', async () => {
    routeFetch({
      'POST /api/tasks/task-1/browser/actions': () =>
        jsonResponse(
          { error: { code: 'action_not_allowed', message: 'action is not allowed by task policy' } },
          403,
        ),
    });
    render(<LiveBrowserPage onNavigate={() => undefined} />);
    await screen.findByRole('img', { name: 'Live browser screenshot' });
    await userEvent.type(screen.getByLabelText('Selector'), '#next');
    await userEvent.click(screen.getByRole('button', { name: 'Run action' }));
    expect(await screen.findByText('action is not allowed by task policy')).toBeInTheDocument();
  });
});
