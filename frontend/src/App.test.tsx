import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App, sections } from './App';
import {
  defaultSettings,
  desktopCapabilities,
  healthyResponse,
  jsonResponse,
  voiceStatus,
} from './test/fixtures';

function mockApi() {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url === '/api/health') return Promise.resolve(jsonResponse(healthyResponse));
    if (url === '/api/settings') return Promise.resolve(jsonResponse(defaultSettings));
    if (url === '/api/voice/status') return Promise.resolve(jsonResponse(voiceStatus));
    if (url === '/api/desktop/capabilities') return Promise.resolve(jsonResponse(desktopCapabilities));
    if (url === '/api/desktop/windows') return Promise.resolve(jsonResponse({ windows: [], window_count: 0 }));
    if (url.startsWith('/api/desktop/actions')) return Promise.resolve(jsonResponse({ actions: [] }));
    if (url.startsWith('/api/tasks')) return Promise.resolve(jsonResponse({ tasks: [], counts: { total: 0 } }));
    return Promise.resolve(jsonResponse({ detail: 'not found' }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('App shell', () => {
  beforeEach(() => {
    window.location.hash = '';
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders all ten primary sections in the sidebar', () => {
    mockApi();
    render(<App />);
    const nav = screen.getByRole('complementary', { name: /primary navigation/i });
    for (const section of sections) {
      expect(nav.textContent).toContain(section.label);
    }
    expect(sections).toHaveLength(10);
  });

  it('navigates to System Health and shows live service data', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'System Health' }));
    expect(await screen.findByRole('heading', { name: 'System Health' })).toBeInTheDocument();
    expect(await screen.findByText('All systems ok')).toBeInTheDocument();
    expect(window.location.hash).toBe('#health');
  });

  it('navigates to Settings and shows the stealth toggle', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Settings' }));
    expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument();
    expect(await screen.findByRole('switch', { name: /stealth compatibility mode/i })).toBeInTheDocument();
  });

  it('navigates to the real New Task form', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'New Task' }));
    expect(await screen.findByRole('heading', { name: 'New Task' })).toBeInTheDocument();
    expect(screen.getByLabelText('Task prompt')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create task' })).toBeInTheDocument();
    expect(screen.queryByText(/not implemented yet/i)).not.toBeInTheDocument();
  });

  it('navigates to the real Live Browser page', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Live Browser' }));
    expect(await screen.findByRole('heading', { name: 'Live Browser' })).toBeInTheDocument();
    expect(screen.queryByText(/not implemented yet/i)).not.toBeInTheDocument();
  });

  it('navigates to the real Research Results and Evidence Viewer pages', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Research Results' }));
    expect(await screen.findByRole('heading', { name: 'Research Results' })).toBeInTheDocument();
    expect(screen.queryByText(/not implemented yet/i)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Evidence Viewer' }));
    expect(await screen.findByRole('heading', { name: 'Evidence Viewer' })).toBeInTheDocument();
    expect(screen.queryByText(/not implemented yet/i)).not.toBeInTheDocument();
  });

  it('navigates to the real Voice Assistant page', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Voice Assistant' }));
    expect(await screen.findByRole('heading', { name: 'Voice Assistant' })).toBeInTheDocument();
    expect(screen.queryByText(/not implemented yet/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Planned · Phase 7/)).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Connect voice session' })).toBeInTheDocument();
    expect(screen.getAllByText(/Voice is processed locally/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/Phase 8 · Desktop & Exports/)).toBeInTheDocument();
  });

  it('navigates to the real Desktop Automation page', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'Desktop Automation' }));
    expect(await screen.findByRole('heading', { name: 'Desktop Automation' })).toBeInTheDocument();
    expect(screen.getByText(/separate from browser automation/i)).toBeInTheDocument();
    expect(await screen.findByText(/Desktop UI Automation test provider ready/i)).toBeInTheDocument();
    expect(screen.queryByText(/not implemented yet/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Phase 8 · Desktop & Exports/)).toBeInTheDocument();
  });

  it('dashboard renders the real system snapshot from the API', async () => {
    mockApi();
    render(<App />);
    expect(await screen.findByText('Operational')).toBeInTheDocument();
    expect(screen.getByText('v0.1.0')).toBeInTheDocument();
  });
});
