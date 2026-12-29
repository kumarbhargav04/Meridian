import type { HealthResponse, SettingsResponse } from '../api/client';

export const healthyResponse: HealthResponse = {
  status: 'ok',
  service: 'Meridian',
  version: '0.1.0',
  environment: 'development',
  checked_at: '2026-12-29T10:00:00+00:00',
  services: {
    python: { status: 'ok', version: '3.11.9', platform: 'Windows-11' },
    database: { status: 'ok', dialect: 'sqlite' },
    engine: {
      status: 'ok',
      service: 'meridian-engine',
      version: '0.1.0',
      uptime_seconds: 12,
      url: 'http://127.0.0.1:54321',
      pid: 4242,
    },
    nvidia_nim: {
      status: 'not_configured',
      model: 'nvidia/nemotron-3.5-lightning-30b-a3b',
      base_url: 'https://integrate.api.nvidia.com/v1',
      fallback_models: [],
    },
    browsers: {
      status: 'detected',
      installed: {
        chrome: { found: true, path: 'C:/Program Files/Google/Chrome/Application/chrome.exe' },
        edge: { found: false, path: null },
      },
    },
  },
};

export const degradedResponse: HealthResponse = {
  ...healthyResponse,
  status: 'degraded',
  services: {
    ...healthyResponse.services,
    engine: { status: 'unavailable', detail: 'engine binary not found' },
  },
};

export const defaultSettings: SettingsResponse = {
  browser: { default_engine: 'chromium', stealth_compatibility_mode: false },
  ai: {
    provider: 'nvidia_nim',
    configured: false,
    model: 'nvidia/nemotron-3.5-lightning-30b-a3b',
    base_url: 'https://integrate.api.nvidia.com/v1',
    fallback_models: [],
    timeout_seconds: 60,
  },
  server: { environment: 'development', version: '0.1.0' },
};

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
