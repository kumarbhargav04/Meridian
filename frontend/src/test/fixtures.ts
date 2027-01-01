import type {
  Approval,
  BrowserActionRecord,
  BrowserChallenge,
  EvidenceClaim,
  HealthResponse,
  LiveBrowser,
  ResultRecord,
  SettingsResponse,
  Task,
  TaskEvidenceResponse,
  TaskEvent,
  TaskResultsResponse,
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
      model: 'nvidia/nemotron-3-ultra-550b-a55b',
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
    model: 'nvidia/nemotron-3-ultra-550b-a55b',
    base_url: 'https://integrate.api.nvidia.com/v1',
    fallback_models: [],
    timeout_seconds: 60,
  },
  research: {
    adapters: [
      {
        name: 'general_web',
        source: 'general',
        method: 'Browser-rendered page fetch through Chromium CDP.',
        access_constraints: 'Public pages only.',
        requires_token: false,
      },
      {
        name: 'github',
        source: 'github',
        method: 'GitHub REST API v3 public endpoints.',
        access_constraints: 'Public data only; optional GITHUB_TOKEN.',
        requires_token: false,
      },
      {
        name: 'x',
        source: 'x',
        method: 'X API v2 GET /2/tweets/{id}.',
        access_constraints: 'Requires X_BEARER_TOKEN.',
        requires_token: true,
      },
    ],
    github_configured: false,
    x_configured: false,
    http_timeout_seconds: 20,
  },
  verification: {
    max_age_days: 30,
    min_confidence: 0.5,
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

export const sampleGeneratedSchema: NonNullable<TaskResultsResponse['schema']> = {
  generator: 'llm',
  generated_at: '2026-12-30T10:00:10+00:00',
  task_schema: {
    name: 'book_offer',
    description: 'Book offers with price and stock',
    identifier_field: 'title',
    fields: [
      { name: 'title', description: 'Book title', type: 'string', required: true },
      { name: 'price', description: 'Price in USD', type: 'number', required: true },
      { name: 'in_stock', description: 'Availability', type: 'boolean', required: false },
    ],
  },
  json_schema: {
    title: 'BookOfferRecord',
    type: 'object',
    additionalProperties: false,
    required: ['title', 'price'],
  },
};

export const sampleClaim: EvidenceClaim = {
  id: 'claim-1',
  field: 'title',
  value: 'Fixture Guide',
  entity: 'fixture guide',
  claim: 'title: Fixture Guide',
  quote: "The book 'Fixture Guide' costs 19.99 USD.",
  evidence_text: "The book 'Fixture Guide' costs 19.99 USD.",
  source_url: 'https://fixture.example/page-1',
  source_title: 'Fixture Guide Page',
  source_adapter: 'general_web',
  retrieved_at: '2026-12-30T10:00:02+00:00',
  method: 'llm_extraction',
  extraction_method: 'llm_extraction',
  verification_method: 'deterministic_evidence_checks',
  confidence: 0.93,
  uncertainty: 'low',
  status: 'verified',
  display_status: 'Verified',
  reason: 'verbatim evidence found on fetched page',
  checks: {
    url_valid: { passed: true, detail: 'source URL is valid' },
    evidence_verbatim: { passed: true, detail: 'quote found verbatim in page text' },
  },
  duplicate: false,
  duplicate_of: null,
  conflicts_with: [],
  corroboration_count: 1,
  corroborated: false,
  record_id: 'record-1',
};

export const sampleUnverifiedClaim: EvidenceClaim = {
  ...sampleClaim,
  id: 'claim-2',
  field: 'in_stock',
  value: true,
  claim: 'in_stock: true',
  quote: 'It is in stock on another page.',
  evidence_text: 'It is in stock on another page.',
  source_url: 'https://fixture.example/page-2',
  source_title: 'Unavailable shop page',
  status: 'source_unavailable',
  display_status: 'Source Unavailable',
  reason: 'Source Unavailable: HTTP 403 blocked',
  checks: {
    url_valid: { passed: true, detail: 'source URL is valid' },
    source_available: { passed: false, detail: 'HTTP 403 blocked' },
  },
  confidence: null,
  uncertainty: 'unknown',
};

export const sampleRecord: ResultRecord = {
  id: 'record-1',
  source_url: 'https://fixture.example/page-1',
  source_title: 'Fixture Guide Page',
  source_adapter: 'general_web',
  record_index: 0,
  entity: 'fixture guide',
  values: { title: 'Fixture Guide', price: 19.99, in_stock: true },
  field_statuses: { title: 'verified', price: 'verified', in_stock: 'unverified' },
  field_claims: { title: ['claim-1'], price: ['claim-1'], in_stock: ['claim-2'] },
  missing_fields: [],
  claims: ['claim-1', 'claim-2'],
  status: 'partially_verified',
  display_status: 'Partially Verified',
  reason: 'some evidence verified',
  extraction_status: 'ok',
  extraction_error: null,
  retrieved_at: '2026-12-30T10:00:02+00:00',
};

export const sampleResults: TaskResultsResponse = {
  task_id: 'task-1',
  status: 'completed',
  question: 'Find book offers and prices',
  generated_at: '2026-12-30T10:00:15+00:00',
  schema: sampleGeneratedSchema,
  records: [sampleRecord],
  verification_summary: {
    claims: {
      verified: 2,
      partially_verified: 0,
      conflicting_evidence: 0,
      unverified: 0,
      source_unavailable: 1,
      extraction_failed: 0,
    },
    records: {
      verified: 0,
      partially_verified: 1,
      conflicting_evidence: 0,
      unverified: 0,
      source_unavailable: 0,
      extraction_failed: 0,
    },
    total_claims: 3,
    total_records: 1,
    duplicates: 0,
    conflicts: 0,
    unavailable_sources: 1,
    extraction_failures: 0,
  },
  report_markdown: '# Fixture report\n\n## Verified findings\n\n- title: Fixture Guide',
  verified_count: 2,
  unverified_count: 1,
  error: null,
};

export const sampleEvidence: TaskEvidenceResponse = {
  task_id: 'task-1',
  status: 'completed',
  claims: [sampleClaim, sampleUnverifiedClaim],
  records: [sampleRecord],
  sources: [
    {
      url: 'https://fixture.example/page-1',
      title: 'Fixture Guide Page',
      status: 'loaded',
      adapter: 'general_web',
      retrieved_at: '2026-12-30T10:00:02+00:00',
      error: null,
    },
    {
      url: 'https://fixture.example/page-2',
      title: 'Unavailable shop page',
      status: 'failed',
      adapter: 'general_web',
      retrieved_at: null,
      error: 'HTTP 403 blocked',
    },
  ],
  pages: [
    {
      id: 'page-1',
      url: 'https://fixture.example/page-1',
      final_url: 'https://fixture.example/page-1',
      title: 'Fixture Guide Page',
      status: 'loaded',
      adapter: 'general_web',
      retrieved_at: '2026-12-30T10:00:02+00:00',
    },
  ],
  unavailable_sources: [
    {
      url: 'https://fixture.example/page-2',
      title: 'Unavailable shop page',
      status: 'failed',
      adapter: 'general_web',
      error: 'HTTP 403 blocked',
    },
  ],
  duplicates: [],
  conflicts: [],
  research_results: [],
  verification_summary: sampleResults.verification_summary,
  report_markdown: sampleResults.report_markdown,
};
