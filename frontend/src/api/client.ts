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

export interface ResearchAdapterInfo {
  name: string;
  source: string;
  method: string;
  access_constraints: string;
  requires_token: boolean;
}

export interface VerificationSettings {
  max_age_days: number;
  min_confidence: number;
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
  research?: {
    adapters: ResearchAdapterInfo[];
    github_configured: boolean;
    x_configured: boolean;
    http_timeout_seconds: number;
  };
  verification?: VerificationSettings;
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

// Phase 6: extraction schemas, verification results and evidence

export interface SchemaField {
  name: string;
  description: string;
  type: string;
  required: boolean;
}

export interface TaskSchema {
  name: string;
  description: string;
  identifier_field: string;
  fields: SchemaField[];
}

export interface GeneratedSchema {
  task_schema: TaskSchema;
  json_schema: Record<string, unknown>;
  generator: string;
  generated_at: string;
}

export interface EvidenceCheck {
  passed: boolean;
  detail: string;
}

export interface EvidenceClaim {
  id: string;
  field: string | null;
  value: unknown;
  entity: string;
  claim: string;
  quote: string;
  evidence_text: string;
  source_url: string;
  source_title: string;
  source_adapter: string | null;
  retrieved_at: string | null;
  method: string;
  extraction_method: string;
  verification_method: string;
  confidence: number | null;
  uncertainty: string;
  status: string;
  display_status: string;
  reason: string;
  checks: Record<string, EvidenceCheck>;
  duplicate: boolean;
  duplicate_of: string | null;
  conflicts_with: string[];
  corroboration_count: number;
  corroborated: boolean;
  record_id?: string | null;
}

export interface ResultRecord {
  id: string;
  source_url: string;
  source_title: string;
  source_adapter: string | null;
  record_index: number;
  entity: string;
  values: Record<string, unknown>;
  field_statuses: Record<string, string>;
  field_claims: Record<string, string[]>;
  missing_fields: string[];
  claims: string[];
  status: string;
  display_status: string;
  reason: string;
  extraction_status: string;
  extraction_error: string | null;
  retrieved_at: string | null;
}

export interface VerificationSummary {
  claims?: Record<string, number>;
  records?: Record<string, number>;
  total_claims?: number;
  total_records?: number;
  duplicates?: number;
  conflicts?: number;
  unavailable_sources?: number;
  extraction_failures?: number;
  [key: string]: unknown;
}

export interface ResultSource {
  url?: string;
  source_url?: string;
  title?: string | null;
  status?: string;
  error?: string | null;
  adapter?: string | null;
  retrieved_at?: string | null;
  [key: string]: unknown;
}

export interface VisitedPage {
  id?: string;
  url?: string;
  final_url?: string | null;
  title?: string | null;
  status?: string;
  adapter?: string | null;
  source_platform?: string | null;
  retrieved_at?: string | null;
  text_length?: number | null;
  error?: string | null;
  [key: string]: unknown;
}

export interface ConflictEntry {
  entity?: string;
  field?: string;
  values?: string[];
  claim_ids?: string[];
  detail?: string;
  [key: string]: unknown;
}

export interface DuplicateEntry {
  id?: string;
  duplicate_of?: string;
  field?: string | null;
  entity?: string;
  source_url?: string;
  [key: string]: unknown;
}

export interface TaskResultsResponse {
  task_id: string;
  status: string;
  question: string | null;
  generated_at: string | null;
  schema: GeneratedSchema | null;
  records: ResultRecord[];
  verification_summary: VerificationSummary;
  report_markdown: string | null;
  verified_count: number;
  unverified_count: number;
  error: string | null;
}

export interface TaskEvidenceResponse {
  task_id: string;
  status: string;
  claims: EvidenceClaim[];
  records: ResultRecord[];
  sources: ResultSource[];
  pages: VisitedPage[];
  unavailable_sources: ResultSource[];
  duplicates: DuplicateEntry[];
  conflicts: ConflictEntry[];
  research_results: Array<Record<string, unknown>>;
  verification_summary: VerificationSummary;
  report_markdown: string | null;
}

// Phase 7: voice status, synthesis and WebSocket session protocol

export type VoiceLanguage = 'en' | 'te' | 'tenglish';
export type VoiceMode = 'ptt' | 'live';

export interface VoiceProviderInfo {
  id: string;
  name: string;
  kind: string;
  languages: string[];
  licence: string;
  processing_location: string;
  description: string;
  available: boolean;
  detail: string;
  route?: string[];
}

export interface VoiceStatusResponse {
  enabled: boolean;
  available: boolean;
  processing_location: string;
  remote_processing: boolean;
  remote_processing_possible: boolean;
  raw_audio_stored: boolean;
  disclosure: string;
  disclosure_by_language: Record<VoiceLanguage, string>;
  modes: VoiceMode[];
  languages: VoiceLanguage[];
  stt: {
    routes: Record<VoiceLanguage, string[]>;
    providers: VoiceProviderInfo[];
  };
  tts: {
    routes: Record<string, string[]>;
    providers: VoiceProviderInfo[];
  };
  vad: {
    id: string;
    name: string;
    licence: string;
    available: boolean;
    detail: string;
    frame_ms: number;
    threshold: number;
    min_silence_ms: number;
  };
  limits: {
    max_tts_chars: number;
    max_utterance_seconds: number;
    interim_interval_ms: number;
    min_confidence: number;
  };
  evaluation?: {
    report?: string;
    results_file?: string;
    note?: string;
  };
}

export interface VoiceSegmentInfo {
  language: string;
  text: string;
  provider: string;
  latency_ms: number;
  sample_rate: number;
  duration_ms: number;
}

export interface VoiceSynthesizeResponse {
  text: string;
  language: string;
  provider: string;
  sample_rate: number;
  audio_format: string;
  pcm_base64: string;
  duration_ms: number;
  latency_ms: number;
  processing_location: string;
  fallback_used: boolean;
  segments: VoiceSegmentInfo[];
  elapsed_ms?: number;
  session_id?: string;
}

export type ExportFormat = 'xlsx' | 'csv' | 'json' | 'docx';

export interface ExportRecord {
  id: string;
  task_id: string;
  format: ExportFormat;
  filename: string;
  label: string;
  download_url: string;
  created_at: string | null;
  size_bytes?: number | null;
}

export interface ExportListResponse {
  task_id: string;
  exports: ExportRecord[];
}

export interface DesktopRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface DesktopWindow {
  handle: number;
  title: string;
  control_type: string;
  class_name: string;
  process_id: number;
  rect: DesktopRect | null;
  visible: boolean;
}

export interface DesktopFingerprint {
  path: string;
  control_type: string;
  name: string;
  automation_id: string;
  class_name: string;
}

export interface DesktopElement {
  path: string;
  depth: number;
  control_type: string;
  name: string;
  automation_id: string;
  class_name: string;
  enabled: boolean;
  visible: boolean;
  rect: DesktopRect | null;
  is_password: boolean;
  supports: { invoke: boolean; set_text: boolean };
  fingerprint: DesktopFingerprint;
  match_count?: number;
}

export interface DesktopInspectResponse {
  window: DesktopWindow;
  elements: DesktopElement[];
  element_count: number;
  truncated: boolean;
  max_depth: number;
  max_elements: number;
}

export interface DesktopTechnology {
  name: string;
  kind: string;
  licence: string;
  decision: string;
  rationale: string;
  version?: string | null;
  available?: boolean;
}

export interface DesktopCapabilities {
  product: string;
  platform: string;
  supported_platform: boolean;
  provider: string;
  provider_id: string;
  backend: string;
  available: boolean;
  enabled: boolean;
  usable: boolean;
  detail: string;
  probe_window_count: number;
  probe_ms: number;
  versions: Record<string, string | null>;
  available_modules: Record<string, boolean>;
  technologies: DesktopTechnology[];
  limitations: string[];
  capabilities: {
    inspection: boolean;
    dry_run: boolean;
    approval_gated_execution: boolean;
    actions: string[];
    coordinate_input: boolean;
    screen_capture: boolean;
    keyboard_hooks: boolean;
  };
  max_windows: number;
  max_elements: number;
  max_depth: number;
}

export interface DesktopSelector {
  control_type?: string;
  name?: string;
  automation_id?: string;
  class_name?: string;
  index?: number;
}

export type DesktopActionKind = 'focus_window' | 'invoke' | 'set_text' | 'close_window';

export interface DesktopActionRequest {
  action: DesktopActionKind;
  window_handle: number;
  target?: DesktopSelector;
  text?: string;
}

export interface DesktopPreview {
  dry_run: boolean;
  action: DesktopActionKind;
  risk_level: string;
  approval_required: boolean;
  executable: boolean;
  reason: string;
  safety_reason: string;
  predicted_effect: string;
  window: DesktopWindow;
  target: DesktopElement | null;
  match_count: number;
  checks: string[];
  checked_at: string;
  text_chars?: number;
}

export interface DesktopActionRecord {
  id: string;
  action: DesktopActionKind;
  risk_level: string;
  status: string;
  request: Record<string, unknown>;
  preview: Partial<DesktopPreview> & Record<string, unknown>;
  result: Record<string, unknown> | null;
  error: string | null;
  decision_reason: string | null;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string | null;
  finished_at: string | null;
  approval_required: boolean;
}

export function voiceWebSocketUrl(): string {
  const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
  // The dev server proxies /api (including WebSockets) to the FastAPI backend.
  return `${scheme}://${window.location.host}/api/voice/ws`;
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
  } catch (err) {
    if (
      init?.signal?.aborted ||
      (err instanceof DOMException && err.name === 'AbortError')
    ) {
      throw new DOMException('The request was aborted.', 'AbortError');
    }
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

function post<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    ...(signal ? { signal } : {}),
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
  updateVerificationSettings: (payload: VerificationSettings) =>
    request<{ verification: VerificationSettings }>('/api/settings/verification', {
      method: 'PATCH',
      body: JSON.stringify(payload),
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

  // Results + evidence (Phase 6)
  getTaskResults: (taskId: string) =>
    request<TaskResultsResponse>(`/api/tasks/${encodeURIComponent(taskId)}/results`),
  getTaskEvidence: (taskId: string) =>
    request<TaskEvidenceResponse>(`/api/tasks/${encodeURIComponent(taskId)}/evidence`),

  // Voice (Phase 7)
  getVoiceStatus: () => request<VoiceStatusResponse>('/api/voice/status'),
  synthesizeSpeech: (text: string, language: VoiceLanguage = 'en', signal?: AbortSignal) =>
    post<VoiceSynthesizeResponse>('/api/voice/synthesize', { text, language }, signal),

  // Exports (Phase 8)
  createTaskExport: (taskId: string, format: ExportFormat) =>
    post<ExportRecord>(`/api/tasks/${encodeURIComponent(taskId)}/exports`, { format }),
  listTaskExports: (taskId: string) =>
    request<ExportListResponse>(`/api/tasks/${encodeURIComponent(taskId)}/exports`),
  deleteExport: (exportId: string) =>
    request<{ deleted: boolean; export_id: string }>(
      `/api/exports/${encodeURIComponent(exportId)}`,
      { method: 'DELETE' },
    ),

  // Desktop automation (Phase 8) - separate from browser automation
  getDesktopCapabilities: () => request<DesktopCapabilities>('/api/desktop/capabilities'),
  listDesktopWindows: () =>
    request<{ windows: DesktopWindow[]; window_count: number }>('/api/desktop/windows'),
  inspectDesktopWindow: (handle: number) =>
    request<DesktopInspectResponse>(`/api/desktop/windows/${handle}`),
  dryRunDesktopAction: (payload: DesktopActionRequest) =>
    post<DesktopPreview>('/api/desktop/dry-run', payload),
  requestDesktopAction: (payload: DesktopActionRequest) =>
    post<{ action: DesktopActionRecord; approval_required: boolean; message: string }>(
      '/api/desktop/actions',
      payload,
    ),
  listDesktopActions: () =>
    request<{ actions: DesktopActionRecord[] }>('/api/desktop/actions?limit=100'),
  decideDesktopAction: (actionId: string, decision: 'approve' | 'reject', reason?: string) =>
    post<{ action: DesktopActionRecord }>(
      `/api/desktop/actions/${encodeURIComponent(actionId)}/decision`,
      { decision, ...(reason ? { reason } : {}) },
    ),
};
