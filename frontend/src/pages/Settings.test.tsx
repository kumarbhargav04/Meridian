import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { defaultSettings, jsonResponse } from '../test/fixtures';
import { SettingsPage } from './SettingsPage';

describe('SettingsPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('loads settings and keeps stealth mode off by default', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(defaultSettings)));
    render(<SettingsPage />);

    const toggle = await screen.findByRole('switch', { name: /stealth compatibility mode/i });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByText('Disabled (default)')).toBeInTheDocument();
    expect(screen.getByText('API key not configured')).toBeInTheDocument();
  });

  it('persists the stealth toggle through the API and updates the UI', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(defaultSettings))
      .mockResolvedValueOnce(
        jsonResponse({ browser: { default_engine: 'chromium', stealth_compatibility_mode: true } }),
      );
    vi.stubGlobal('fetch', fetchMock);
    render(<SettingsPage />);

    const toggle = await screen.findByRole('switch', { name: /stealth compatibility mode/i });
    await userEvent.click(toggle);

    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'));
    expect(screen.getByText('Enabled')).toBeInTheDocument();
    const patchCall = fetchMock.mock.calls[1];
    expect(patchCall[0]).toBe('/api/settings/browser');
    expect(patchCall[1]).toMatchObject({ method: 'PATCH' });
    expect(JSON.parse(patchCall[1].body as string)).toEqual({ stealth_compatibility_mode: true });
  });

  it('shows an error and keeps the previous value when saving fails', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(defaultSettings))
      .mockResolvedValueOnce(jsonResponse({ detail: 'database is locked' }, 500));
    vi.stubGlobal('fetch', fetchMock);
    render(<SettingsPage />);

    const toggle = await screen.findByRole('switch', { name: /stealth compatibility mode/i });
    await userEvent.click(toggle);

    expect(await screen.findByText('database is locked')).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
  });
});
