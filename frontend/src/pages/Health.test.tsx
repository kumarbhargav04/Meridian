import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { degradedResponse, healthyResponse, jsonResponse } from '../test/fixtures';
import { HealthPage } from './HealthPage';

describe('HealthPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders real service statuses returned by the API', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(healthyResponse)));
    render(<HealthPage />);

    expect(await screen.findByText('All systems ok')).toBeInTheDocument();
    expect(screen.getByText('3.11.9')).toBeInTheDocument();
    expect(screen.getByText('meridian-engine')).toBeInTheDocument();
    expect(screen.getByText('http://127.0.0.1:54321')).toBeInTheDocument();
    expect(screen.getByText('not configured')).toBeInTheDocument();
    expect(screen.getByText('Google Chrome')).toBeInTheDocument();
    expect(screen.getByText('Microsoft Edge')).toBeInTheDocument();
    expect(screen.getByText('not found')).toBeInTheDocument();
  });

  it('shows a degraded state with the real engine detail', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(degradedResponse)));
    render(<HealthPage />);

    expect(await screen.findByText('Degraded')).toBeInTheDocument();
    expect(screen.getByText('engine binary not found')).toBeInTheDocument();
    expect(screen.getByText('unavailable')).toBeInTheDocument();
  });

  it('shows an error alert and can retry when the backend is unreachable', async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('network down'))
      .mockResolvedValueOnce(jsonResponse(healthyResponse));
    vi.stubGlobal('fetch', fetchMock);
    render(<HealthPage />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Health check failed');
    await userEvent.click(screen.getByRole('button', { name: /refresh/i }));
    await waitFor(() => expect(screen.getByText('All systems ok')).toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
