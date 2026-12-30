import { useCallback, useEffect, useRef, useState } from 'react';
import { api, type Task, type TaskEvent } from '../api/client';
import { StatusPill } from '../components/StatusPill';
import {
  ApprovalPanel,
  EventList,
  TaskPicker,
  formatTime,
  isTerminalStatus,
  taskStatusLabel,
  toneForTaskStatus,
} from '../components/TaskBits';
import { useSelectedTaskId } from '../state/selectedTask';

interface NewTaskPageProps {
  onNavigate: (section: string) => void;
}

export function NewTaskPage({ onNavigate }: NewTaskPageProps) {
  const [selectedTaskId, setSelectedTaskId] = useSelectedTaskId();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [task, setTask] = useState<Task | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [loadingTask, setLoadingTask] = useState(false);
  const [busy, setBusy] = useState(false);

  const [prompt, setPrompt] = useState('');
  const [title, setTitle] = useState('');
  const [autoStart, setAutoStart] = useState(true);
  const loadSeq = useRef(0);

  const refreshList = useCallback(async () => {
    try {
      const data = await api.listTasks();
      setTasks(data.tasks);
    } catch {
      // The task list is a convenience selector; task loading reports real errors.
    }
  }, []);

  const loadTask = useCallback(
    async (taskId: string, quiet = false) => {
      const seq = ++loadSeq.current;
      if (!taskId) {
        setTask(null);
        setEvents([]);
        setLoadError(null);
        setLoadingTask(false);
        return;
      }
      if (!quiet) setLoadingTask(true);
      try {
        const [detail, eventData] = await Promise.all([
          api.getTask(taskId),
          api.getEvents(taskId),
        ]);
        if (seq !== loadSeq.current) return;
        setTask(detail);
        setEvents(eventData.events);
        setLoadError(null);
      } catch (err) {
        if (seq !== loadSeq.current) return;
        if (!quiet) {
          setTask(null);
          setEvents([]);
          setLoadError(err instanceof Error ? err.message : 'Unable to load task');
        }
      } finally {
        if (seq === loadSeq.current && !quiet) setLoadingTask(false);
      }
    },
    [],
  );

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  useEffect(() => {
    void loadTask(selectedTaskId);
  }, [selectedTaskId, loadTask]);

  useEffect(() => {
    if (!selectedTaskId) return;
    const timer = window.setInterval(() => {
      void loadTask(selectedTaskId, true);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [selectedTaskId, loadTask]);

  const createTask = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const cleaned = prompt.trim();
    if (cleaned.length < 3) {
      setActionError('Enter a task prompt with at least 3 characters.');
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      const created = await api.createTask({
        prompt: cleaned,
        ...(title.trim() ? { title: title.trim() } : {}),
        auto_start: autoStart,
      });
      setSelectedTaskId(created.id);
      setPrompt('');
      setTitle('');
      await Promise.all([refreshList(), loadTask(created.id)]);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Could not create task');
    } finally {
      setBusy(false);
    }
  };

  const runCommand = async (command: () => Promise<unknown>) => {
    if (!selectedTaskId || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await command();
      await Promise.all([refreshList(), loadTask(selectedTaskId, true)]);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Command failed');
      await loadTask(selectedTaskId, true);
    } finally {
      setBusy(false);
    }
  };

  const deleteTask = async () => {
    if (!selectedTaskId || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await api.deleteTask(selectedTaskId);
      loadSeq.current += 1;
      setSelectedTaskId('');
      setTask(null);
      setEvents([]);
      await refreshList();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Could not delete task');
    } finally {
      setBusy(false);
    }
  };

  const status = task?.status ?? '';
  const canStart = status === 'created';
  const canPause = status === 'queued' || status === 'running';
  const canResume = status === 'paused';
  const canCancel = Boolean(task) && !isTerminalStatus(status);
  const canRetry = status === 'failed' || status === 'cancelled' || status === 'completed';
  const canDelete =
    Boolean(task) && !['queued', 'running', 'awaiting_approval', 'needs_intervention'].includes(status);

  return (
    <section className="page" aria-labelledby="new-task-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Workspace</p>
          <h1 id="new-task-title">New Task</h1>
          <p className="page-subtitle">
            Create a research task, control its real execution lifecycle, and watch persisted events
            stream in. Every control calls the backend task API.
          </p>
        </div>
        <div className="header-actions">
          <button type="button" className="btn btn-secondary" onClick={() => onNavigate('history')}>
            Task History
          </button>
          <button type="button" className="btn btn-secondary" onClick={() => onNavigate('live-browser')}>
            Live Browser
          </button>
        </div>
      </header>

      <div className="task-layout">
        <article className="card">
          <h2>Create a task</h2>
          <form className="form-stack" onSubmit={(event) => void createTask(event)}>
            <div>
              <label className="field-label" htmlFor="task-prompt">
                Task prompt
              </label>
              <textarea
                id="task-prompt"
                className="text-area"
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                placeholder="e.g. Research public pricing for three project management tools and cite every claim"
                rows={5}
                maxLength={8000}
                disabled={busy}
                required
              />
              <p className="muted small-note">{prompt.trim().length} / 8000 characters</p>
            </div>
            <div>
              <label className="field-label" htmlFor="task-title">
                Title (optional)
              </label>
              <input
                id="task-title"
                type="text"
                className="text-input"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                placeholder="Short label shown in task history"
                maxLength={200}
                disabled={busy}
              />
            </div>
            <label className="checkbox-row" htmlFor="task-autostart">
              <input
                id="task-autostart"
                type="checkbox"
                checked={autoStart}
                onChange={(event) => setAutoStart(event.target.checked)}
                disabled={busy}
              />
              <span>Start immediately after creation</span>
            </label>
            {actionError && !task && (
              <div className="alert alert-error" role="alert">
                {actionError}
              </div>
            )}
            <div className="button-row">
              <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? 'Working…' : 'Create task'}
              </button>
            </div>
          </form>
        </article>

        <article className="card">
          <div className="card-title-row">
            <h2>Task control</h2>
            <TaskPicker
              tasks={tasks}
              value={selectedTaskId}
              onChange={setSelectedTaskId}
              disabled={busy}
            />
          </div>

          {!selectedTaskId && (
            <p className="muted">
              Create a task or pick an existing one to view its status, approvals and execution events.
            </p>
          )}
          {loadError && (
            <div className="alert alert-error" role="alert">
              {loadError}
            </div>
          )}
          {loadingTask && !task && <p className="muted">Loading task…</p>}

          {task && (
            <>
              <div className="task-head">
                <div>
                  <h3 className="task-name">{task.title}</h3>
                  <p className="muted small-note task-prompt">{task.prompt}</p>
                </div>
                <StatusPill tone={toneForTaskStatus(task.status)}>
                  {taskStatusLabel(task.status)}
                </StatusPill>
              </div>

              <dl className="detail-list compact">
                <div>
                  <dt>Phase</dt>
                  <dd>{task.current_phase ?? '—'}</dd>
                </div>
                <div>
                  <dt>Risk</dt>
                  <dd>{task.risk_level ?? '—'}</dd>
                </div>
                <div>
                  <dt>Created</dt>
                  <dd>{formatTime(task.created_at)}</dd>
                </div>
                <div>
                  <dt>Updated</dt>
                  <dd>{formatTime(task.updated_at)}</dd>
                </div>
                {task.error && (
                  <div>
                    <dt>Error</dt>
                    <dd className="error-text">{task.error}</dd>
                  </div>
                )}
              </dl>

              {actionError && (
                <div className="alert alert-error" role="alert">
                  {actionError}
                </div>
              )}

              <div className="button-row">
                {canStart && (
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busy}
                    onClick={() => void runCommand(() => api.startTask(task.id))}
                  >
                    Start task
                  </button>
                )}
                {canPause && (
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled={busy}
                    onClick={() => void runCommand(() => api.pauseTask(task.id))}
                  >
                    Pause
                  </button>
                )}
                {canResume && (
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busy}
                    onClick={() => void runCommand(() => api.resumeTask(task.id))}
                  >
                    Resume
                  </button>
                )}
                {canCancel && (
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled={busy}
                    onClick={() => void runCommand(() => api.cancelTask(task.id))}
                  >
                    Cancel task
                  </button>
                )}
                {canRetry && (
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled={busy}
                    onClick={() => void runCommand(() => api.retryTask(task.id))}
                  >
                    Retry task
                  </button>
                )}
                {canDelete && (
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busy}
                    onClick={() => void deleteTask()}
                  >
                    Delete task
                  </button>
                )}
              </div>

              {task.pending_approval && (
                <ApprovalPanel
                  approval={task.pending_approval}
                  onDecided={() => {
                    void refreshList();
                    void loadTask(task.id, true);
                  }}
                />
              )}

              {task.open_challenge && (
                <div className="alert alert-warn" role="alert">
                  <strong>Manual verification required.</strong> {task.open_challenge.kind.replace(/_/g, ' ')}{' '}
                  detected at {task.open_challenge.url}. Automation is paused until you complete the check
                  in the visible browser and re-check it.
                  <div className="button-row">
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => onNavigate('live-browser')}
                    >
                      Open Live Browser
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </article>
      </div>

      <article className="card events-card">
        <div className="card-title-row">
          <h2>Execution events</h2>
          {task && <span className="muted small-note">{events.length} persisted events</span>}
        </div>
        {selectedTaskId ? (
          <EventList events={events} />
        ) : (
          <p className="muted">Select a task to see its execution timeline.</p>
        )}
      </article>
    </section>
  );
}
