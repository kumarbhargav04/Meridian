import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  api,
  type EvidenceClaim,
  type Task,
  type TaskEvidenceResponse,
} from '../api/client';
import { StatusPill, toneForStatus } from '../components/StatusPill';
import { TaskPicker, formatTime, taskStatusLabel, toneForTaskStatus } from '../components/TaskBits';
import {
  VerificationPill,
  VERIFICATION_LABELS,
  VERIFICATION_STATUSES,
  formatValue,
} from '../components/VerificationBits';
import { useSelectedTaskId } from '../state/selectedTask';

interface EvidencePageProps {
  onNavigate: (section: string) => void;
}

function formatConfidence(confidence: number | null): string {
  if (confidence === null || confidence === undefined) return '—';
  return `${Math.round(confidence * 100)}%`;
}

function matchesSearch(claim: EvidenceClaim, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  const haystack = [
    claim.field,
    claim.entity,
    claim.claim,
    claim.quote,
    claim.evidence_text,
    claim.source_url,
    claim.source_title,
    claim.reason,
    formatValue(claim.value),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
  return haystack.includes(needle);
}

function ClaimCard({ claim }: { claim: EvidenceClaim }) {
  const checkEntries = Object.entries(claim.checks ?? {});
  const conflictsWith = claim.conflicts_with ?? [];
  const corroborationCount = claim.corroboration_count ?? 0;
  return (
    <article className="card claim-card" aria-label={`Claim ${claim.id}`}>
      <div className="card-title-row">
        <div>
          <div className="claim-headline">
            <strong>{claim.field ? `${claim.field}: ` : ''}</strong>
            {formatValue(claim.value)}
          </div>
          <div className="small-note">
            Entity: <span className="mono">{claim.entity || '—'}</span>
            {claim.record_id && (
              <>
                {' '}
                · Record: <span className="mono">{claim.record_id}</span>
              </>
            )}
          </div>
        </div>
        <VerificationPill status={claim.status} />
      </div>

      {claim.claim && <p className="claim-text">{claim.claim}</p>}

      {(claim.quote || claim.evidence_text) && (
        <blockquote className="evidence-quote">
          {claim.quote || claim.evidence_text}
        </blockquote>
      )}

      <dl className="detail-list compact">
        <div>
          <dt>Source URL</dt>
          <dd>
            {claim.source_url ? (
              <a href={claim.source_url} target="_blank" rel="noreferrer noopener">
                {claim.source_url}
              </a>
            ) : (
              '—'
            )}
          </dd>
        </div>
        <div>
          <dt>Source title</dt>
          <dd>{claim.source_title || '—'}</dd>
        </div>
        <div>
          <dt>Adapter</dt>
          <dd>{claim.source_adapter || '—'}</dd>
        </div>
        <div>
          <dt>Retrieved</dt>
          <dd>{formatTime(claim.retrieved_at)}</dd>
        </div>
        <div>
          <dt>Extraction method</dt>
          <dd className="mono">{claim.extraction_method || claim.method || '—'}</dd>
        </div>
        <div>
          <dt>Verification method</dt>
          <dd className="mono">{claim.verification_method || '—'}</dd>
        </div>
        <div>
          <dt>Model confidence (not proof)</dt>
          <dd>
            {formatConfidence(claim.confidence ?? null)} · uncertainty:{' '}
            {claim.uncertainty || 'unknown'}
          </dd>
        </div>
        <div>
          <dt>Cross-source corroboration</dt>
          <dd>
            {claim.corroborated
              ? `corroborated by ${corroborationCount} sources`
              : `${corroborationCount} source(s)`}
          </dd>
        </div>
        {claim.duplicate && (
          <div>
            <dt>Duplicate</dt>
            <dd>duplicate of {claim.duplicate_of || 'another claim'}</dd>
          </div>
        )}
        {conflictsWith.length > 0 && (
          <div>
            <dt>Conflicts with</dt>
            <dd className="mono">{conflictsWith.join(', ')}</dd>
          </div>
        )}
      </dl>

      {claim.reason && (
        <p className="small-note">
          <strong>Reason:</strong> {claim.reason}
        </p>
      )}

      {checkEntries.length > 0 && (
        <details className="check-details">
          <summary>Verification checks ({checkEntries.length})</summary>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Result</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {checkEntries.map(([name, check]) => (
                  <tr key={name}>
                    <td className="mono">{name}</td>
                    <td>
                      <StatusPill tone={check.passed ? 'ok' : 'bad'}>
                        {check.passed ? 'passed' : 'failed'}
                      </StatusPill>
                    </td>
                    <td className="small-cell">{check.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </article>
  );
}

export function EvidencePage({ onNavigate }: EvidencePageProps) {
  const [selectedTaskId, setSelectedTaskId] = useSelectedTaskId();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [evidence, setEvidence] = useState<TaskEvidenceResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState('');
  const [search, setSearch] = useState('');

  const loadTasks = useCallback(async () => {
    try {
      const data = await api.listTasks();
      setTasks(data.tasks);
    } catch {
      // Keep the currently selected task usable.
    }
  }, []);

  const loadEvidence = useCallback(async (taskId: string) => {
    if (!taskId) {
      setEvidence(null);
      setError(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      setEvidence(await api.getTaskEvidence(taskId));
    } catch (err) {
      setEvidence(null);
      setError(err instanceof Error ? err.message : 'Unable to load evidence');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  useEffect(() => {
    void loadEvidence(selectedTaskId);
  }, [selectedTaskId, loadEvidence]);

  const claims = evidence?.claims ?? [];
  const counts = useMemo(() => {
    const result: Record<string, number> = {};
    for (const status of VERIFICATION_STATUSES) {
      result[status] = claims.filter((claim) => claim.status === status).length;
    }
    return result;
  }, [claims]);

  const filtered = useMemo(
    () =>
      claims.filter(
        (claim) =>
          (!statusFilter || claim.status === statusFilter) && matchesSearch(claim, search),
      ),
    [claims, statusFilter, search],
  );

  return (
    <section className="page" aria-labelledby="evidence-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Workspace</p>
          <h1 id="evidence-title">Evidence Viewer</h1>
          <p className="page-subtitle">
            Every claim shows its extracted value, supporting quote, source URL, retrieval time,
            extraction method, model confidence and deterministic verification checks.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => {
              void loadTasks();
              void loadEvidence(selectedTaskId);
            }}
            disabled={loading}
          >
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => onNavigate('results')}
          >
            Open Research Results
          </button>
        </div>
      </header>

      <div className="card">
        <div className="card-title-row">
          <TaskPicker
            tasks={tasks}
            value={selectedTaskId}
            onChange={setSelectedTaskId}
            id="evidence-task-picker"
          />
          {evidence && (
            <StatusPill tone={toneForTaskStatus(evidence.status)}>
              {taskStatusLabel(evidence.status)}
            </StatusPill>
          )}
        </div>
        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}
        {!selectedTaskId && (
          <p className="muted">Select a task to inspect its claims, sources and verification checks.</p>
        )}
        {loading && !evidence && <p className="muted">Loading evidence…</p>}
        {selectedTaskId && !loading && !evidence && !error && (
          <p className="muted">No evidence available for this task yet.</p>
        )}
      </div>

      {evidence && (
        <>
          <div className="card">
            <div className="card-title-row">
              <h2>Verification overview</h2>
              <span className="small-note">{claims.length} claim(s)</span>
            </div>
            <div className="badge-row" aria-label="Verification counts">
              {VERIFICATION_STATUSES.map((status) => (
                <span
                  key={status}
                  className={`pill pill-${status === 'verified' ? 'ok' : status === 'partially_verified' || status === 'unverified' ? 'warn' : 'bad'}`}
                >
                  {VERIFICATION_LABELS[status]}: {counts[status]}
                </span>
              ))}
            </div>
            <p className="small-note">
              Duplicates: {evidence.duplicates.length} · Conflicts: {evidence.conflicts.length} ·
              Unavailable sources: {evidence.unavailable_sources.length}
            </p>
            <div className="field-grid">
              <label className="inline-field" htmlFor="evidence-status-filter">
                <span className="field-label">Verification status</span>
                <select
                  id="evidence-status-filter"
                  className="select-input"
                  value={statusFilter}
                  onChange={(event) => setStatusFilter(event.target.value)}
                >
                  <option value="">All statuses</option>
                  {VERIFICATION_STATUSES.map((status) => (
                    <option key={status} value={status}>
                      {VERIFICATION_LABELS[status]} ({counts[status]})
                    </option>
                  ))}
                </select>
              </label>
              <label className="inline-field" htmlFor="evidence-search">
                <span className="field-label">Search evidence</span>
                <input
                  id="evidence-search"
                  className="text-input"
                  type="text"
                  value={search}
                  placeholder="field, value, quote, URL or source"
                  onChange={(event) => setSearch(event.target.value)}
                />
              </label>
            </div>
          </div>

          {evidence.conflicts.length > 0 && (
            <div className="card">
              <h2>Cross-source conflicts</h2>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Entity</th>
                      <th>Field</th>
                      <th>Values</th>
                      <th>Claims</th>
                      <th>Detail</th>
                    </tr>
                  </thead>
                  <tbody>
                    {evidence.conflicts.map((conflict, index) => (
                      <tr key={`${conflict.entity ?? 'conflict'}-${conflict.field ?? index}`}>
                        <td className="mono">{conflict.entity || '—'}</td>
                        <td className="mono">{conflict.field || '—'}</td>
                        <td>{(conflict.values ?? []).join(' vs ') || '—'}</td>
                        <td className="mono small-cell">
                          {(conflict.claim_ids ?? []).join(', ') || '—'}
                        </td>
                        <td className="small-cell">{conflict.detail || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <div className="card">
            <div className="card-title-row">
              <h2>Claims and evidence</h2>
              <span className="small-note">
                Showing {filtered.length} of {claims.length}
              </span>
            </div>
            {claims.length === 0 ? (
              <p className="muted">No claims were extracted for this task.</p>
            ) : filtered.length === 0 ? (
              <p className="muted">No claims match the current status filter or search.</p>
            ) : (
              <div className="evidence-stack">
                {filtered.map((claim) => (
                  <ClaimCard key={claim.id} claim={claim} />
                ))}
              </div>
            )}
          </div>

          {evidence.duplicates.length > 0 && (
            <div className="card">
              <h2>Duplicate claims</h2>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Claim</th>
                      <th>Duplicate of</th>
                      <th>Field</th>
                      <th>Entity</th>
                      <th>Source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {evidence.duplicates.map((dup, index) => (
                      <tr key={`${dup.id ?? index}`}>
                        <td className="mono small-cell">{dup.id || '—'}</td>
                        <td className="mono small-cell">{dup.duplicate_of || '—'}</td>
                        <td className="mono">{dup.field || '—'}</td>
                        <td>{dup.entity || '—'}</td>
                        <td className="small-cell">{dup.source_url || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <div className="card">
            <h2>Sources and availability</h2>
            {evidence.sources.length === 0 && evidence.unavailable_sources.length === 0 ? (
              <p className="muted">No sources were recorded for this task.</p>
            ) : (
              <>
                {evidence.sources.length > 0 && (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Source</th>
                          <th>Status</th>
                          <th>Adapter</th>
                          <th>Retrieved</th>
                          <th>Error</th>
                        </tr>
                      </thead>
                      <tbody>
                        {evidence.sources.map((source, index) => {
                          const url = String(source.url ?? source.source_url ?? '');
                          return (
                            <tr key={`${url}-${index}`}>
                              <td className="small-cell">
                                {url ? (
                                  <a href={url} target="_blank" rel="noreferrer noopener">
                                    {String(source.title || url)}
                                  </a>
                                ) : (
                                  String(source.title || '—')
                                )}
                              </td>
                              <td>
                                <StatusPill tone={toneForStatus(String(source.status ?? ''))}>
                                  {String(source.status ?? 'unknown')}
                                </StatusPill>
                              </td>
                              <td>{String(source.adapter ?? '—')}</td>
                              <td className="small-cell">{formatTime(source.retrieved_at)}</td>
                              <td className="small-cell">{String(source.error ?? '—')}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
                {evidence.unavailable_sources.length > 0 && (
                  <>
                    <h3>Unavailable / blocked sources</h3>
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Source</th>
                            <th>Status</th>
                            <th>Adapter</th>
                            <th>Error</th>
                          </tr>
                        </thead>
                        <tbody>
                          {evidence.unavailable_sources.map((source, index) => {
                            const url = String(source.url ?? source.source_url ?? '');
                            return (
                              <tr key={`${url}-unavailable-${index}`}>
                                <td className="small-cell">{url || String(source.title || '—')}</td>
                                <td>
                                  <StatusPill tone="bad">
                                    {String(source.status ?? 'unavailable')}
                                  </StatusPill>
                                </td>
                                <td>{String(source.adapter ?? '—')}</td>
                                <td className="small-cell">{String(source.error ?? '—')}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </>
            )}
            {evidence.pages.length > 0 && (
              <>
                <h3>Visited pages</h3>
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>URL</th>
                        <th>Title</th>
                        <th>Status</th>
                        <th>Adapter</th>
                        <th>Retrieved</th>
                      </tr>
                    </thead>
                    <tbody>
                      {evidence.pages.map((page, index) => {
                        const url = String(page.url ?? page.final_url ?? '');
                        return (
                          <tr key={`${url}-${index}`}>
                            <td className="small-cell">
                              {url ? (
                                <a href={url} target="_blank" rel="noreferrer noopener">
                                  {url}
                                </a>
                              ) : (
                                '—'
                              )}
                            </td>
                            <td className="small-cell">{String(page.title ?? '—')}</td>
                            <td>
                              <StatusPill tone={toneForStatus(String(page.status ?? ''))}>
                                {String(page.status ?? 'unknown')}
                              </StatusPill>
                            </td>
                            <td>{String(page.adapter ?? '—')}</td>
                            <td className="small-cell">{formatTime(page.retrieved_at)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        </>
      )}
    </section>
  );
}
