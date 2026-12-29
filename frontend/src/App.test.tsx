import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App, sections } from './App';
import { defaultSettings, healthyResponse, jsonResponse } from './test/fixtures';

function mockApi() {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url === '/api/health') return Promise.resolve(jsonResponse(healthyResponse));
    if (url === '/api/settings') return Promise.resolve(jsonResponse(defaultSettings));
    return Promise.resolve(jsonResponse({ detail: 'not found' }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('App shell', () => {
  beforeEach(() => {
    window.location.hash = '';
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders all nine primary sections in the sidebar', () => {
    mockApi();
    render(<App />);
    const nav = screen.getByRole('complementary', { name: /primary navigation/i });
    for (const section of sections) {
      expect(nav.textContent).toContain(section.label);
    }
    expect(sections).toHaveLength(9);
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

  it('shows honest roadmap placeholders for unbuilt sections without fake controls', async () => {
    mockApi();
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: 'New Task' }));
    expect(await screen.findByRole('heading', { name: 'New Task' })).toBeInTheDocument();
    expect(screen.getByText(/not implemented yet/i)).toBeInTheDocument();
    expect(screen.getByText(/Planned · Phase 3–4/)).toBeInTheDocument();
    expect(screen.queryAllByRole('textbox')).toHaveLength(0);
  });

  it('dashboard renders the real system snapshot from the API', async () => {
    mockApi();
    render(<App />);
    expect(await screen.findByText('Operational')).toBeInTheDocument();
    expect(screen.getByText('v0.1.0')).toBeInTheDocument();
  });
});
