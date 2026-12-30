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
  sessions_open?: number;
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

export interface Approval {
  id: string;
  task_id: string;
  action_type: string;
  description: string;
  risk_level: string;
  payload: Record<string, unknown>;
  status: string;
  reason: string | null;
  requested_at: string | null;
  decided_at: string | null;
  decided_by: string | null;
}

export interface BrowserChallenge {
  id: string;
  task_id: string;
  session_id: string | null;
  page_id: string | null;
  url: string;
  kind: string;
  signals: string[];
  status: string;
  created_at: string | null;
  resolved_at: string | null;
}

export interface Task {
  id: string;
  title: string;
  prompt: string;
  status: string;
  current_phase: string | null;
  risk_level: string | null;
  output_schema: unknown;
  config: Record<string, unknown> | null;
  result: unknown;
  error: string | null;
  idempotency_key: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
  pending_approval?: Approval | null;
  open_challenge?: BrowserChallenge | null;
  running?: boolean;
}

export interface TaskListResponse {
  tasks: Task[];
  counts: Record<string, number>;
}

export interface TaskEvent {
  id: string;
  task_id: string;
  seq: number;
  type: string;
  phase: string | null;
  payload: Record<string, unknown>;
  created_at: string | null;
}

export interface BrowserActionRecord {
  id: string;
  task_id: string;
  page_id: string | null;
  action: string;
  risk_class: string;
  status: string;
  request: Record<string, unknown>;
  detail: Record<string, unknown>;
  error: string | null;
  approval_id: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface LiveBrowser {
  active: boolean;
  task_id: string;
  session_id: string | null;
  page_id: string | null;
  url: string | null;
  title: string | null;
  headless: boolean | null;
  visible: boolean;
  screenshot: { format: string; bytes: number; base64: string } | null;
  screenshot_error?: string | null;
  challenge: BrowserChallenge | null;
}

export interface NavigateResult {
  task_id: string;
  session_id: string;
  page_id: string;
  url: string;
  title: string;
  headless: boolean;
  visible: boolean;
  challenge: BrowserChallenge | null;
}

export interface ActionResponse {
  status: 'completed' | 'awaiting_approval';
  action: BrowserActionRecord;
  approval?: Approval;
  result?: {
    page_id: string;
    url: string;
    title: string;
    elapsed_ms: number | null;
    detail: Record<string, unknown>;
  };
  challenge?: BrowserChallenge | null;
  message?: string;
}

export interface ChallengeRecheckResponse {
  resolved: boolean;
  challenge: BrowserChallenge;
  url: string;
  title: string;
  signals: string[];
  message: string;
  task: Task | null;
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

function post<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
}

export const api = {
  getHealth: () => request<HealthResponse>('/api/health'),
  getSettings: () => request<SettingsResponse>('/api/settings'),
  updateBrowserSettings: (stealthCompatibilityMode: boolean) =>
    request<{ browser: BrowserSettings }>('/api/settings/browser', {
      method: 'PATCH',
      body: JSON.stringify({ stealth_compatibility_mode: stealthCompatibilityMode }),
    }),

  // Tasks
  listTasks: (status?: string, limit = 50) => {
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    params.set('limit', String(limit));
    return request<TaskListResponse>(`/api/tasks?${params.toString()}`);
  },
  createTask: (payload: {
    prompt: string;
    title?: string;
    auto_start?: boolean;
    idempotency_key?: string;
  }) => post<Task>('/api/tasks', payload),
  getTask: (taskId: string) => request<Task>(`/api/tasks/${encodeURIComponent(taskId)}`),
  startTask: (taskId: string) => post<Task>(`/api/tasks/${encodeURIComponent(taskId)}/start`),
  pauseTask: (taskId: string) => post<Task>(`/api/tasks/${encodeURIComponent(taskId)}/pause`),
  resumeTask: (taskId: string) => post<Task>(`/api/tasks/${encodeURIComponent(taskId)}/resume`),
  cancelTask: (taskId: string) => post<Task>(`/api/tasks/${encodeURIComponent(taskId)}/cancel`),
  retryTask: (taskId: string) => post<Task>(`/api/tasks/${encodeURIComponent(taskId)}/retry`),
  deleteTask: (taskId: string) =>
    request<{ deleted: boolean; task_id: string }>(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: 'DELETE',
    }),
  getEvents: (taskId: string, afterSeq = 0) =>
    request<{ events: TaskEvent[] }>(
      `/api/tasks/${encodeURIComponent(taskId)}/events?after_seq=${afterSeq}`,
    ),
  getApprovals: (taskId: string) =>
    request<{ approvals: Approval[] }>(`/api/tasks/${encodeURIComponent(taskId)}/approvals`),
  decideApproval: (approvalId: string, decision: 'approve' | 'reject', reason?: string) =>
    post<{ approval: Approval; task: Task }>(
      `/api/approvals/${encodeURIComponent(approvalId)}/decision`,
      { decision, ...(reason ? { reason } : {}) },
    ),

  // Interactive browser (Phase 4)
  getLiveBrowser: (taskId: string) =>
    request<LiveBrowser>(`/api/tasks/${encodeURIComponent(taskId)}/browser/live`),
  navigateBrowser: (taskId: string, url: string, visible = false) =>
    post<NavigateResult>(`/api/tasks/${encodeURIComponent(taskId)}/browser/navigate`, {
      url,
      visible,
    }),
  runBrowserAction: (taskId: string, action: Record<string, unknown>) =>
    post<ActionResponse>(`/api/tasks/${encodeURIComponent(taskId)}/browser/actions`, action),
  listBrowserActions: (taskId: string) =>
    request<{ actions: BrowserActionRecord[] }>(
      `/api/tasks/${encodeURIComponent(taskId)}/browser/actions`,
    ),
  listChallenges: (taskId: string) =>
    request<{ challenges: BrowserChallenge[] }>(
      `/api/tasks/${encodeURIComponent(taskId)}/browser/challenges`,
    ),
  openChallengeVisible: (taskId: string) =>
    post<NavigateResult>(`/api/tasks/${encodeURIComponent(taskId)}/challenge/visible`),
  recheckChallenge: (taskId: string) =>
    post<ChallengeRecheckResponse>(`/api/tasks/${encodeURIComponent(taskId)}/challenge/recheck`),
  markChallengeUnavailable: (taskId: string, reason?: string) =>
    post<{ challenge: BrowserChallenge; task: Task }>(
      `/api/tasks/${encodeURIComponent(taskId)}/challenge/unavailable`,
      reason ? { reason } : {},
    ),
};
