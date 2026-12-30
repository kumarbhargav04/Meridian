import { useCallback, useEffect, useState } from 'react';
import { api, type Task } from '../api/client';
import { StatusPill } from '../components/StatusPill';
import { formatTime, isTerminalStatus, taskStatusLabel, toneForTaskStatus } from '../components/TaskBits';
import { setSelectedTaskId } from '../state/selectedTask';

const STATUS_FILTERS = [
  'created',
  'queued',
  'running',
  'paused',
  'awaiting_approval',
  'needs_intervention',
  'completed',
  'failed',
  'cancelled',
];

interface HistoryPageProps {
  onNavigate: (section: string) => void;
}

export function HistoryPage({ onNavigate }: HistoryPageProps) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [statusFilter, setStatusFilter] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const data = await api.listTasks(statusFilter || undefined);
      setTasks(data.tasks);
      setCounts(data.counts);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load tasks');
    } finally {
      if (!quiet) setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void load(true);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [load]);

  const run = async (taskId: string, command: () => Promise<unknown>) => {
    if (busyId) return;
    setBusyId(taskId);
    setError(null);
    try {
      await command();
      await load(true);
    } catch (err) {
      await load(true);
      setError(err instanceof Error ? err.message : 'Task command failed');
    } finally {
      setBusyId(null);
    }
  };

  const openTask = (taskId: string, section: 'new-task' | 'live-browser') => {
    setSelectedTaskId(taskId);
    onNavigate(section);
  };

  return (
    <section className="page" aria-labelledby="history-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Workspace</p>
          <h1 id="history-title">Task History</h1>
          <p className="page-subtitle">
            Every task persisted in the local database with its real status, lifecycle controls and
            links to its execution timeline and browser session.
          </p>
        </div>
        <div className="header-actions">
          <label className="inline-field" htmlFor="status-filter">
            <span className="field-label">Status</span>
            <select
              id="status-filter"
              className="select-input"
              value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value)}
            >
              <option value="">All statuses</option>
              {STATUS_FILTERS.map((status) => (
                <option key={status} value={status}>
                  {status.replace(/_/g, ' ')}
                  {counts[status] ? ` (${counts[status]})` : ''}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="btn btn-secondary" onClick={() => void load()} disabled={loading}>
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
          <button type="button" className="btn btn-primary" onClick={() => onNavigate('new-task')}>
            New Task
          </button>
        </div>
      </header>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      <article className="card">
        <div className="card-title-row">
          <h2>Tasks</h2>
          <span className="muted small-note">
            {counts.total ?? tasks.length} total · {tasks.length} shown
          </span>
        </div>
        {loading && tasks.length === 0 && <p className="muted">Loading tasks…</p>}
        {!loading && tasks.length === 0 && !error && (
          <p className="muted">No tasks match this filter. Create one on the New Task page.</p>
        )}
        {tasks.length > 0 && (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Task</th>
                  <th>Status</th>
                  <th>Phase</th>
                  <th>Risk</th>
                  <th>Created</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((task) => {
                  const busy = busyId === task.id;
                  const canPause = task.status === 'queued' || task.status === 'running';
                  const canResume = task.status === 'paused';
                  const canCancel = !isTerminalStatus(task.status);
                  const canRetry =
                    task.status === 'failed' || task.status === 'cancelled' || task.status === 'completed';
                  const canDelete = !['queued', 'running', 'awaiting_approval', 'needs_intervention'].includes(
                    task.status,
                  );
                  return (
                    <tr key={task.id}>
                      <td>
                        <strong>{task.title}</strong>
                        <span className="path-text small-note task-prompt-cell">{task.prompt}</span>
                      </td>
                      <td>
                        <StatusPill tone={toneForTaskStatus(task.status)}>
                          {taskStatusLabel(task.status)}
                        </StatusPill>
                        {task.error && <span className="path-text small-note error-text">{task.error}</span>}
                      </td>
                      <td>{task.current_phase ?? '—'}</td>
                      <td>{task.risk_level ?? '—'}</td>
                      <td className="small-cell">{formatTime(task.created_at)}</td>
                      <td>
                        <div className="row-actions">
                          <button
                            type="button"
                            className="btn btn-secondary btn-small"
                            onClick={() => openTask(task.id, 'new-task')}
                            disabled={busy}
                          >
                            Open
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-small"
                            onClick={() => openTask(task.id, 'live-browser')}
                            disabled={busy}
                          >
                            Browser
                          </button>
                          {task.status === 'created' && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void run(task.id, () => api.startTask(task.id))}
                              disabled={busy}
                            >
                              Start
                            </button>
                          )}
                          {canPause && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void run(task.id, () => api.pauseTask(task.id))}
                              disabled={busy}
                            >
                              Pause
                            </button>
                          )}
                          {canResume && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void run(task.id, () => api.resumeTask(task.id))}
                              disabled={busy}
                            >
                              Resume
                            </button>
                          )}
                          {canCancel && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void run(task.id, () => api.cancelTask(task.id))}
                              disabled={busy}
                            >
                              Cancel
                            </button>
                          )}
                          {canRetry && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void run(task.id, () => api.retryTask(task.id))}
                              disabled={busy}
                            >
                              Retry
                            </button>
                          )}
                          {canDelete && (
                            <button
                              type="button"
                              className="btn btn-danger btn-small"
                              onClick={() => void run(task.id, () => api.deleteTask(task.id))}
                              disabled={busy}
                            >
                              Delete
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </article>
    </section>
  );
}
