import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  type ExportFormat,
  type ExportRecord,
  type ResultRecord,
  type Task,
  type TaskResultsResponse,
} from '../api/client';
import { StatusPill } from '../components/StatusPill';
import { TaskPicker, formatTime, taskStatusLabel, toneForTaskStatus } from '../components/TaskBits';
import {
  VerificationPill,
  countByStatus,
  formatValue,
  verificationLabel,
  VERIFICATION_STATUSES,
} from '../components/VerificationBits';
import { useSelectedTaskId } from '../state/selectedTask';

interface ResultsPageProps {
  onNavigate: (section: string) => void;
}

const EXPORT_FORMATS: Array<{ value: ExportFormat; label: string }> = [
  { value: 'xlsx', label: 'Excel workbook (.xlsx)' },
  { value: 'csv', label: 'CSV records (.csv)' },
  { value: 'json', label: 'JSON dataset (.json)' },
  { value: 'docx', label: 'Readable document (.docx)' },
];

function formatBytes(value: number | null | undefined): string {
  if (value === undefined || value === null) return '-';
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function recordColumns(results: TaskResultsResponse, records: ResultRecord[]): string[] {
  const schemaFields = results.schema?.task_schema?.fields;
  if (schemaFields && schemaFields.length > 0) return schemaFields.map((field) => field.name);
  const keys: string[] = [];
  for (const record of records) {
    for (const key of Object.keys(record.values ?? {})) {
      if (!keys.includes(key)) keys.push(key);
    }
  }
  return keys;
}

export function ResultsPage({ onNavigate }: ResultsPageProps) {
  const [selectedTaskId, setSelectedTaskId] = useSelectedTaskId();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [results, setResults] = useState<TaskResultsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [showJsonSchema, setShowJsonSchema] = useState(false);
  const [exportFormat, setExportFormat] = useState<ExportFormat>('xlsx');
  const [exports, setExports] = useState<ExportRecord[]>([]);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const selectedTaskRef = useRef(selectedTaskId);
  selectedTaskRef.current = selectedTaskId;

  const loadTasks = useCallback(async () => {
    try {
      const data = await api.listTasks();
      setTasks(data.tasks);
    } catch {
      // The task picker stays usable with the currently selected id.
    }
  }, []);

  const loadResults = useCallback(async (taskId: string) => {
    if (!taskId) {
      setResults(null);
      setError(null);
      return;
    }
    setLoading(true);
    setError(null);
    setNotice(null);
    try {
      setResults(await api.getTaskResults(taskId));
    } catch (err) {
      setResults(null);
      setError(err instanceof Error ? err.message : 'Unable to load results');
    } finally {
      setLoading(false);
    }
  }, []);

  const loadExports = useCallback(async (taskId: string) => {
    if (!taskId) {
      setExports([]);
      setExportError(null);
      return;
    }
    try {
      const data = await api.listTaskExports(taskId);
      if (selectedTaskRef.current !== taskId) return;
      setExports(data.exports);
      setExportError(null);
    } catch (err) {
      if (selectedTaskRef.current !== taskId) return;
      setExports([]);
      setExportError(err instanceof Error ? err.message : 'Unable to load exports');
    }
  }, []);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  useEffect(() => {
    setShowJsonSchema(false);
    setExports([]);
    setExportError(null);
    void loadResults(selectedTaskId);
    void loadExports(selectedTaskId);
  }, [selectedTaskId, loadResults, loadExports]);

  const createExport = async () => {
    const taskId = selectedTaskId;
    if (!taskId) return;
    setExporting(true);
    setExportError(null);
    setNotice(null);
    try {
      const created = await api.createTaskExport(taskId, exportFormat);
      if (selectedTaskRef.current !== taskId) return;
      setExports((current) => [created, ...current.filter((item) => item.id !== created.id)]);
      setNotice(`Export generated: ${created.filename}`);
    } catch (err) {
      if (selectedTaskRef.current !== taskId) return;
      setExportError(err instanceof Error ? err.message : 'Unable to generate export');
    } finally {
      setExporting(false);
    }
  };

  const deleteExport = async (exportId: string) => {
    const taskId = selectedTaskId;
    setExportError(null);
    setNotice(null);
    try {
      await api.deleteExport(exportId);
      if (selectedTaskRef.current !== taskId) return;
      setExports((current) => current.filter((item) => item.id !== exportId));
      setNotice('Export deleted.');
    } catch (err) {
      if (selectedTaskRef.current !== taskId) return;
      setExportError(err instanceof Error ? err.message : 'Unable to delete export');
    }
  };

  const columns = useMemo(
    () => (results ? recordColumns(results, results.records) : []),
    [results],
  );
  const claimCounts = countByStatus(results?.verification_summary?.claims);
  const recordCounts = countByStatus(results?.verification_summary?.records);
  const summary = results?.verification_summary ?? {};
  const schema = results?.schema?.task_schema ?? null;

  const downloadReport = () => {
    const markdown = results?.report_markdown;
    if (!markdown) return;
    if (typeof URL.createObjectURL !== 'function') {
      setNotice('Report download is not supported in this browser context.');
      return;
    }
    const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `meridian-report-${(selectedTaskId || 'task').slice(0, 8)}.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    setNotice('Report downloaded as Markdown.');
  };

  return (
    <section className="page" aria-labelledby="results-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Workspace</p>
          <h1 id="results-title">Research Results</h1>
          <p className="page-subtitle">
            Task-specific structured records with deterministic verification states, generated from
            real fetched pages. Verification never relies on the model&rsquo;s own confidence.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => {
              void loadTasks();
              void loadResults(selectedTaskId);
            }}
            disabled={loading}
          >
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => onNavigate('evidence')}
          >
            Open Evidence Viewer
          </button>
        </div>
      </header>

      <div className="card">
        <div className="card-title-row">
          <TaskPicker
            tasks={tasks}
            value={selectedTaskId}
            onChange={setSelectedTaskId}
            id="results-task-picker"
          />
          {results && (
            <StatusPill tone={toneForTaskStatus(results.status)}>
              {taskStatusLabel(results.status)}
            </StatusPill>
          )}
        </div>
        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}
        {notice && <div className="alert alert-info">{notice}</div>}
        {!selectedTaskId && (
          <p className="muted">
            Select a task to see its structured results. Tasks appear here as soon as they are
            created.
          </p>
        )}
        {loading && !results && <p className="muted">Loading results…</p>}
        {selectedTaskId && !loading && !results && !error && (
          <p className="muted">No results available for this task yet.</p>
        )}
      </div>

      {results && (
        <>
          <div className="card">
            <div className="card-title-row">
              <h2>Task summary</h2>
              <span className="pill pill-neutral">
                {results.verified_count} verified · {results.unverified_count} unverified
              </span>
            </div>
            <dl className="detail-list compact">
              <div>
                <dt>Question</dt>
                <dd>{results.question || '—'}</dd>
              </div>
              <div>
                <dt>Generated</dt>
                <dd>{formatTime(results.generated_at)}</dd>
              </div>
              <div>
                <dt>Task ID</dt>
                <dd className="mono">{results.task_id}</dd>
              </div>
              {results.error && (
                <div>
                  <dt>Task error</dt>
                  <dd className="error-text">{results.error}</dd>
                </div>
              )}
            </dl>
            <div className="badge-row" aria-label="Verification summary">
              {VERIFICATION_STATUSES.map((status) => (
                <span
                  key={status}
                  className={`pill pill-${status === 'verified' ? 'ok' : status === 'partially_verified' ? 'warn' : status === 'unverified' ? 'warn' : 'bad'}`}
                  title={`${verificationLabel(status)} claims`}
                >
                  {verificationLabel(status)}: {claimCounts[status]}
                </span>
              ))}
            </div>
            <p className="small-note">
              Records: {summary.total_records ?? results.records.length} total ·{' '}
              {VERIFICATION_STATUSES.map(
                (status) => `${verificationLabel(status)} ${recordCounts[status]}`,
              ).join(' · ')}
            </p>
            <p className="small-note">
              Duplicate claims: {summary.duplicates ?? 0} · Cross-source conflicts:{' '}
              {summary.conflicts ?? 0} · Unavailable sources:{' '}
              {summary.unavailable_sources ?? 0} · Extraction failures:{' '}
              {summary.extraction_failures ?? 0}
            </p>
          </div>

          <div className="card">
            <div className="card-title-row">
              <h2>Task-specific schema</h2>
              {results.schema && (
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={() => setShowJsonSchema((value) => !value)}
                >
                  {showJsonSchema ? 'Hide JSON Schema' : 'View JSON Schema'}
                </button>
              )}
            </div>
            {schema ? (
              <>
                <dl className="detail-list compact">
                  <div>
                    <dt>Schema name</dt>
                    <dd className="mono">{schema.name}</dd>
                  </div>
                  <div>
                    <dt>Identifier field</dt>
                    <dd className="mono">{schema.identifier_field}</dd>
                  </div>
                  <div>
                    <dt>Generated by</dt>
                    <dd>
                      {results.schema?.generator ?? 'llm'} ·{' '}
                      {formatTime(results.schema?.generated_at)}
                    </dd>
                  </div>
                  <div>
                    <dt>Description</dt>
                    <dd>{schema.description || '—'}</dd>
                  </div>
                </dl>
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Field</th>
                        <th>Type</th>
                        <th>Required</th>
                        <th>Description</th>
                      </tr>
                    </thead>
                    <tbody>
                      {schema.fields.map((field) => (
                        <tr key={field.name}>
                          <td className="mono">{field.name}</td>
                          <td>{field.type}</td>
                          <td>{field.required ? 'required' : 'optional'}</td>
                          <td>{field.description || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {showJsonSchema && (
                  <pre className="json-block" aria-label="Generated JSON Schema">
                    {JSON.stringify(results.schema?.json_schema ?? {}, null, 2)}
                  </pre>
                )}
              </>
            ) : (
              <p className="muted">
                No extraction schema was generated for this task (schema generation failed or the
                task has not been extracted yet).
              </p>
            )}
          </div>

          <div className="card">
            <div className="card-title-row">
              <h2>Extracted records</h2>
              <span className="small-note">{results.records.length} record(s)</span>
            </div>
            {results.records.length === 0 ? (
              <p className="muted">No structured records were extracted for this task.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Status</th>
                      {columns.map((column) => (
                        <th key={column}>{column}</th>
                      ))}
                      <th>Source</th>
                      <th>Retrieved</th>
                    </tr>
                  </thead>
                  <tbody>
                    {results.records.map((record) => (
                      <tr key={record.id}>
                        <td>
                          <VerificationPill status={record.status} />
                          {record.missing_fields.length > 0 && (
                            <div className="small-note">
                              Missing: {record.missing_fields.join(', ')}
                            </div>
                          )}
                          {record.extraction_error && (
                            <div className="small-note error-text">{record.extraction_error}</div>
                          )}
                        </td>
                        {columns.map((column) => {
                          const fieldStatus = record.field_statuses?.[column];
                          return (
                            <td key={column}>
                              <div>{formatValue(record.values?.[column])}</div>
                              {fieldStatus && (
                                <span className={`pill pill-${fieldStatus === 'verified' ? 'ok' : fieldStatus === 'unverified' || fieldStatus === 'partially_verified' ? 'warn' : 'bad'}`}>
                                  {verificationLabel(fieldStatus)}
                                </span>
                              )}
                            </td>
                          );
                        })}
                        <td className="small-cell">
                          {record.source_url ? (
                            <a href={record.source_url} target="_blank" rel="noreferrer noopener">
                              {record.source_title || record.source_url}
                            </a>
                          ) : (
                            '—'
                          )}
                          {record.source_adapter && (
                            <div className="small-note">adapter: {record.source_adapter}</div>
                          )}
                        </td>
                        <td className="small-cell">{formatTime(record.retrieved_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="small-note">
              Field-level checks, evidence quotes and contradictions are available in the{' '}
              <button
                type="button"
                className="link-button"
                onClick={() => onNavigate('evidence')}
              >
                Evidence Viewer
              </button>
              .
            </p>
          </div>

          <div className="card">
            <div className="card-title-row">
              <h2>Report</h2>
              {results.report_markdown && (
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={downloadReport}
                >
                  Download report (.md)
                </button>
              )}
            </div>
            {results.report_markdown ? (
              <pre className="report-markdown">{results.report_markdown}</pre>
            ) : (
              <p className="muted">No report was generated for this task.</p>
            )}
          </div>

          <div className="card" aria-labelledby="exports-title">
            <div className="card-title-row">
              <h2 id="exports-title">Exports</h2>
              <span className="pill pill-neutral">Redacted &middot; no cookies or tokens</span>
            </div>
            <p className="small-note">
              Generate server-side files from this task&rsquo;s results and evidence: Excel workbook
              (.xlsx), CSV records (.csv), JSON dataset (.json) or a readable Word document (.docx).
              Exports omit task configuration, cookies, headers and API keys.
            </p>
            <form
              className="voice-speak-form"
              onSubmit={(event) => {
                event.preventDefault();
                void createExport();
              }}
            >
              <label className="field-label" htmlFor="export-format">
                Export format
                <select
                  id="export-format"
                  className="select-input"
                  value={exportFormat}
                  onChange={(event) => setExportFormat(event.target.value as ExportFormat)}
                  disabled={exporting}
                >
                  {EXPORT_FORMATS.map((format) => (
                    <option key={format.value} value={format.value}>
                      {format.label}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={exporting || !selectedTaskId}
              >
                {exporting ? 'Generating export...' : 'Create export'}
              </button>
            </form>
            {exportError && <p className="small-note error-text">Export error: {exportError}</p>}
            {exports.length === 0 ? (
              <p className="muted">No exports generated for this task yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table" aria-label="Generated exports">
                  <thead>
                    <tr>
                      <th>File</th>
                      <th>Format</th>
                      <th>Size</th>
                      <th>Created</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {exports.map((item) => (
                      <tr key={item.id}>
                        <td className="mono small-cell">{item.filename}</td>
                        <td>{item.label || item.format}</td>
                        <td>{formatBytes(item.size_bytes)}</td>
                        <td>{formatTime(item.created_at)}</td>
                        <td>
                          <div className="export-actions">
                            <a
                              className="btn btn-secondary btn-small"
                              href={item.download_url}
                              download={item.filename}
                            >
                              Download
                            </a>
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void deleteExport(item.id)}
                            >
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
