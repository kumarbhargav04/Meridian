export interface ServiceStatus {
  status: string;
  detail?: string;
  [key: string]: unknown;
}

export interface EngineService extends ServiceStatus {
  version?: string;
  service?: string;
  uptime_seconds?: number;
  url?: string;
  pid?: number;
}

export interface NvidiaService extends ServiceStatus {
  model: string;
  base_url: string;
  fallback_models: string[];
}

export interface BrowsersService {
  status: string;
  installed: Record<string, { found: boolean; path: string | null }>;
}

export interface HealthResponse {
  status: 'ok' | 'degraded';
  service: string;
  version: string;
  environment: string;
  checked_at: string;
  services: {
    python: ServiceStatus & { version?: string; platform?: string };
    database: ServiceStatus & { dialect?: string };
    engine: EngineService;
    nvidia_nim: NvidiaService;
    browsers: BrowsersService;
  };
}

export interface BrowserSettings {
  default_engine: string;
  stealth_compatibility_mode: boolean;
}

export interface SettingsResponse {
  browser: BrowserSettings;
  ai: {
    provider: string;
    configured: boolean;
    model: string;
    base_url: string;
    fallback_models: string[];
    timeout_seconds: number;
  };
  server: {
    environment: string;
    version: string;
  };
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: {
        Accept: 'application/json',
        ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
        ...(init?.headers ?? {}),
      },
    });
  } catch {
    throw new ApiError('Cannot reach the Meridian backend. Is it running on port 8000?', 0);
  }

  if (!response.ok) {
    let message = `Request failed with status ${response.status}`;
    try {
      const data = (await response.json()) as { error?: { message?: string }; detail?: unknown };
      if (data?.error?.message) {
        message = data.error.message;
      } else if (typeof data?.detail === 'string') {
        message = data.detail;
      }
    } catch {
      // keep generic message
    }
    throw new ApiError(message, response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  getHealth: () => request<HealthResponse>('/api/health'),
  getSettings: () => request<SettingsResponse>('/api/settings'),
  updateBrowserSettings: (stealthCompatibilityMode: boolean) =>
    request<{ browser: BrowserSettings }>('/api/settings/browser', {
      method: 'PATCH',
      body: JSON.stringify({ stealth_compatibility_mode: stealthCompatibilityMode }),
    }),
};
