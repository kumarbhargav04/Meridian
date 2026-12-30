import type {
  Approval,
  BrowserActionRecord,
  BrowserChallenge,
  HealthResponse,
  LiveBrowser,
  SettingsResponse,
  Task,
  TaskEvent,
} from '../api/client';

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

export const sampleTask: Task = {
  id: 'task-1',
  title: 'Fixture research task',
  prompt: 'Research the fixture site and cite every claim.',
  status: 'running',
  current_phase: 'browser_interaction',
  risk_level: 'low',
  output_schema: null,
  config: null,
  result: null,
  error: null,
  idempotency_key: null,
  created_at: '2026-12-30T10:00:00+00:00',
  started_at: '2026-12-30T10:00:01+00:00',
  finished_at: null,
  updated_at: '2026-12-30T10:00:05+00:00',
  pending_approval: null,
  open_challenge: null,
  running: false,
};

export const sampleApproval: Approval = {
  id: 'approval-1',
  task_id: 'task-1',
  action_type: 'browser_action',
  description: "Approve browser action 'click' on https://fixture.example/home: consequential click",
  risk_level: 'high',
  payload: { browser_action_id: 'action-1', action: 'click' },
  status: 'pending',
  reason: null,
  requested_at: '2026-12-30T10:00:04+00:00',
  decided_at: null,
  decided_by: null,
};

export const sampleEvents: TaskEvent[] = [
  {
    id: 'evt-1',
    task_id: 'task-1',
    seq: 1,
    type: 'task.created',
    phase: null,
    payload: { title: 'Fixture research task' },
    created_at: '2026-12-30T10:00:00+00:00',
  },
  {
    id: 'evt-2',
    task_id: 'task-1',
    seq: 2,
    type: 'browser.navigated',
    phase: 'browser_interaction',
    payload: { url: 'https://fixture.example/home', title: 'Fixture Home' },
    created_at: '2026-12-30T10:00:02+00:00',
  },
];

export const sampleChallenge: BrowserChallenge = {
  id: 'challenge-1',
  task_id: 'task-1',
  session_id: 'session-1',
  page_id: 'page-1',
  url: 'https://fixture.example/captcha',
  kind: 'cloudflare_challenge',
  signals: ['title:just a moment', 'dom:challenge_widget'],
  status: 'awaiting_user',
  created_at: '2026-12-30T10:00:03+00:00',
  resolved_at: null,
};

export const sampleLive: LiveBrowser = {
  active: true,
  task_id: 'task-1',
  session_id: 'session-1',
  page_id: 'page-1',
  url: 'https://fixture.example/home',
  title: 'Fixture Home',
  headless: true,
  visible: false,
  screenshot: { format: 'png', bytes: 4, base64: 'iVBORw0KGgo=' },
  screenshot_error: null,
  challenge: null,
};

export const sampleAction: BrowserActionRecord = {
  id: 'action-1',
  task_id: 'task-1',
  page_id: 'page-1',
  action: 'click',
  risk_class: 'low',
  status: 'executed',
  request: { action: 'click', selector: '#next' },
  detail: { tag: 'a' },
  error: null,
  approval_id: null,
  created_at: '2026-12-30T10:00:04+00:00',
  finished_at: '2026-12-30T10:00:04+00:00',
};
