import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  type BrowserActionRecord,
  type BrowserChallenge,
  type LiveBrowser,
  type Task,
} from '../api/client';
import { StatusPill, toneForStatus } from '../components/StatusPill';
import {
  ApprovalPanel,
  TaskPicker,
  formatTime,
  taskStatusLabel,
  toneForTaskStatus,
} from '../components/TaskBits';
import { useSelectedTaskId } from '../state/selectedTask';

const ACTION_KINDS = [
  'click',
  'type',
  'scroll',
  'wait_for',
  'select',
  'press_key',
  'fill_form',
  'submit_form',
  'paginate',
] as const;

type ActionKind = (typeof ACTION_KINDS)[number];

const NAMED_KEYS = [
  'Enter',
  'Tab',
  'Escape',
  'Backspace',
  'Delete',
  'Space',
  'ArrowUp',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'Home',
  'End',
  'PageUp',
  'PageDown',
];

interface FormFieldRow {
  selector: string;
  text: string;
}

function actionTone(status: string): 'ok' | 'warn' | 'bad' | 'info' | 'neutral' {
  switch (status) {
    case 'executed':
      return 'ok';
    case 'awaiting_approval':
    case 'approved':
      return 'warn';
    case 'failed':
    case 'rejected':
      return 'bad';
    case 'executing':
      return 'info';
    default:
      return 'neutral';
  }
}

function summarizeRequest(request: Record<string, unknown>): string {
  const { action: _action, ...rest } = request;
  return Object.entries(rest)
    .map(([key, value]) => {
      if (typeof value === 'object') return `${key}=${JSON.stringify(value).slice(0, 60)}`;
      return `${key}=${String(value).slice(0, 60)}`;
    })
    .join(' · ');
}

interface LiveBrowserPageProps {
  onNavigate: (section: string) => void;
}

export function LiveBrowserPage({ onNavigate }: LiveBrowserPageProps) {
  const [selectedTaskId, setSelectedTaskId] = useSelectedTaskId();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [task, setTask] = useState<Task | null>(null);
  const [live, setLive] = useState<LiveBrowser | null>(null);
  const [actions, setActions] = useState<BrowserActionRecord[]>([]);
  const [challenges, setChallenges] = useState<BrowserChallenge[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  const [url, setUrl] = useState('');
  const [visible, setVisible] = useState(false);

  const [actionKind, setActionKind] = useState<ActionKind>('click');
  const [selector, setSelector] = useState('');
  const [text, setText] = useState('');
  const [clearFirst, setClearFirst] = useState(true);
  const [scrollDirection, setScrollDirection] = useState('down');
  const [scrollAmount, setScrollAmount] = useState('600');
  const [waitState, setWaitState] = useState('visible');
  const [waitTimeout, setWaitTimeout] = useState('5000');
  const [selectMode, setSelectMode] = useState<'value' | 'label' | 'index'>('value');
  const [selectChoice, setSelectChoice] = useState('');
  const [keyName, setKeyName] = useState('Enter');
  const [fields, setFields] = useState<FormFieldRow[]>([{ selector: '', text: '' }]);

  const [unavailableReason, setUnavailableReason] = useState('');
  const [recheckMessage, setRecheckMessage] = useState<string | null>(null);
  const loadSeq = useRef(0);

  const refreshList = useCallback(async () => {
    try {
      const data = await api.listTasks();
      setTasks(data.tasks);
    } catch {
      // list is a selector convenience; per-task loading reports errors
    }
  }, []);

  const loadAll = useCallback(async (taskId: string, quiet = false) => {
    const seq = ++loadSeq.current;
    if (!taskId) {
      setTask(null);
      setLive(null);
      setActions([]);
      setChallenges([]);
      setLoadError(null);
      setLoading(false);
      return;
    }
    if (!quiet) setLoading(true);
    try {
      const [detail, liveData, actionData, challengeData] = await Promise.all([
        api.getTask(taskId),
        api.getLiveBrowser(taskId),
        api.listBrowserActions(taskId),
        api.listChallenges(taskId),
      ]);
      if (seq !== loadSeq.current) return;
      setTask(detail);
      setLive(liveData);
      setActions(actionData.actions);
      setChallenges(challengeData.challenges);
      setLoadError(null);
    } catch (err) {
      if (seq !== loadSeq.current) return;
      if (!quiet) {
        setTask(null);
        setLive(null);
        setActions([]);
        setChallenges([]);
        setLoadError(err instanceof Error ? err.message : 'Unable to load browser state');
      }
    } finally {
      if (seq === loadSeq.current && !quiet) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  useEffect(() => {
    setError(null);
    setNotice(null);
    setRecheckMessage(null);
    void loadAll(selectedTaskId);
  }, [selectedTaskId, loadAll]);

  useEffect(() => {
    if (!selectedTaskId) return;
    const timer = window.setInterval(() => {
      void loadAll(selectedTaskId, true);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [selectedTaskId, loadAll]);

  const openChallenge = task?.open_challenge ?? live?.challenge ?? null;

  const run = async (work: () => Promise<string | null>) => {
    if (!selectedTaskId || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const message = await work();
      if (message) setNotice(message);
      await Promise.all([refreshList(), loadAll(selectedTaskId, true)]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Browser operation failed');
      await loadAll(selectedTaskId, true);
    } finally {
      setBusy(false);
    }
  };

  const navigate = async (event: React.FormEvent) => {
    event.preventDefault();
    const target = url.trim();
    if (!target) {
      setError('Enter a URL to navigate to.');
      return;
    }
    await run(async () => {
      const result = await api.navigateBrowser(selectedTaskId, target, visible);
      return `Navigated to ${result.title || result.url}${result.visible ? ' (visible browser)' : ''}.`;
    });
  };

  const addField = () => setFields((current) => [...current, { selector: '', text: '' }]);
  const updateField = (index: number, patch: Partial<FormFieldRow>) =>
    setFields((current) => current.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  const removeField = (index: number) =>
    setFields((current) => current.filter((_, i) => i !== index));

  const builtAction = useMemo((): { payload: Record<string, unknown> | null; error: string | null } => {
    const sel = selector.trim();
    const cleanedFields = fields
      .filter((row) => row.selector.trim())
      .map((row) => ({ selector: row.selector.trim(), text: row.text }));
    switch (actionKind) {
      case 'click':
        return { payload: { action: 'click', selector: sel }, error: sel ? null : 'Selector is required.' };
      case 'type':
        return {
          payload: { action: 'type', selector: sel, text, clear: clearFirst },
          error: sel ? null : 'Selector is required.',
        };
      case 'scroll': {
        const amount = Number(scrollAmount);
        if (!Number.isInteger(amount) || amount < 1 || amount > 20000) {
          return { payload: null, error: 'Scroll amount must be an integer between 1 and 20000.' };
        }
        return { payload: { action: 'scroll', direction: scrollDirection, amount }, error: null };
      }
      case 'wait_for': {
        const timeout = Number(waitTimeout);
        if (!Number.isInteger(timeout) || timeout < 100 || timeout > 30000) {
          return { payload: null, error: 'Timeout must be an integer between 100 and 30000 ms.' };
        }
        return {
          payload: { action: 'wait_for', selector: sel, state: waitState, timeout_ms: timeout },
          error: sel ? null : 'Selector is required.',
        };
      }
      case 'select': {
        if (!sel) return { payload: null, error: 'Selector is required.' };
        if (!selectChoice.trim()) return { payload: null, error: 'Enter the value, label or index to select.' };
        const payload: Record<string, unknown> = { action: 'select', selector: sel };
        if (selectMode === 'index') {
          const index = Number(selectChoice);
          if (!Number.isInteger(index) || index < 0) {
            return { payload: null, error: 'Index must be a non-negative integer.' };
          }
          payload.index = index;
        } else if (selectMode === 'label') {
          payload.label = selectChoice;
        } else {
          payload.value = selectChoice;
        }
        return { payload, error: null };
      }
      case 'press_key': {
        const payload: Record<string, unknown> = { action: 'press_key', key: keyName };
        if (sel) payload.selector = sel;
        return { payload, error: null };
      }
      case 'fill_form':
        if (cleanedFields.length === 0) {
          return { payload: null, error: 'Add at least one field with a selector.' };
        }
        return { payload: { action: 'fill_form', fields: cleanedFields }, error: null };
      case 'submit_form':
        if (!sel) return { payload: null, error: 'Form selector is required.' };
        return {
          payload: {
            action: 'submit_form',
            selector: sel,
            ...(cleanedFields.length > 0 ? { fields: cleanedFields } : {}),
          },
          error: null,
        };
      case 'paginate': {
        const payload: Record<string, unknown> = { action: 'paginate' };
        if (sel) payload.selector = sel;
        return { payload, error: null };
      }
      default:
        return { payload: null, error: 'Unsupported action.' };
    }
  }, [
    actionKind,
    selector,
    text,
    clearFirst,
    scrollDirection,
    scrollAmount,
    waitState,
    waitTimeout,
    selectMode,
    selectChoice,
    keyName,
    fields,
  ]);

  const submitAction = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!builtAction.payload) {
      setError(builtAction.error ?? 'Invalid action.');
      return;
    }
    const payload = builtAction.payload;
    await run(async () => {
      const response = await api.runBrowserAction(selectedTaskId, payload);
      if (response.status === 'awaiting_approval') {
        return response.message ?? 'Consequential action is awaiting human approval.';
      }
      const detail = response.result;
      return `Action completed${detail?.url ? ` on ${detail.url}` : ''}.`;
    });
  };

  const challengeVisible = () =>
    run(async () => {
      const result = await api.openChallengeVisible(selectedTaskId);
      return `Visible browser opened at ${result.url}. Complete the verification manually, then re-check.`;
    });

  const challengeRecheck = () =>
    run(async () => {
      const result = await api.recheckChallenge(selectedTaskId);
      setRecheckMessage(result.message);
      return result.resolved
        ? 'Challenge resolved — automation resumed.'
        : 'Still blocked: complete verification in the visible browser, then re-check.';
    });

  const challengeUnavailable = () =>
    run(async () => {
      await api.markChallengeUnavailable(selectedTaskId, unavailableReason.trim() || undefined);
      setUnavailableReason('');
      return 'Source reported unavailable; the task was marked failed.';
    });

  const screenshotSrc =
    live?.screenshot && live.screenshot.base64
      ? `data:image/${live.screenshot.format === 'jpeg' ? 'jpeg' : 'png'};base64,${live.screenshot.base64}`
      : null;

  const showFields = actionKind === 'fill_form' || actionKind === 'submit_form';

  return (
    <section className="page" aria-labelledby="live-browser-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Workspace</p>
          <h1 id="live-browser-title">Live Browser</h1>
          <p className="page-subtitle">
            Real screenshots, URL and action results from the Rust engine&apos;s Chromium session. Actions
            are validated and policy-gated by the backend before they reach the browser.
          </p>
        </div>
        <div className="header-actions">
          <TaskPicker
            tasks={tasks}
            value={selectedTaskId}
            onChange={setSelectedTaskId}
            id="live-task-picker"
            disabled={busy}
          />
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void loadAll(selectedTaskId)}
            disabled={!selectedTaskId || loading}
          >
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>

      {loadError && (
        <div className="alert alert-error" role="alert">
          {loadError}
        </div>
      )}
      {!selectedTaskId && !loadError && (
        <div className="card">
          <p className="muted">
            Select a task to open its interactive browser session, or create one on the{' '}
            <button type="button" className="link-button" onClick={() => onNavigate('new-task')}>
              New Task
            </button>{' '}
            page.
          </p>
        </div>
      )}

      {selectedTaskId && (
        <div className="browser-layout">
          <div className="browser-main">
            <article className="card">
              <div className="card-title-row">
                <div>
                  <h2>Live view</h2>
                  {task && (
                    <p className="muted small-note">
                      Task: <strong>{task.title}</strong>{' '}
                      <StatusPill tone={toneForTaskStatus(task.status)}>
                        {taskStatusLabel(task.status)}
                      </StatusPill>
                    </p>
                  )}
                </div>
                {live?.active && (
                  <StatusPill tone={live.visible ? 'info' : 'ok'}>
                    {live.visible ? 'visible session' : 'headless session'}
                  </StatusPill>
                )}
              </div>

              {error && (
                <div className="alert alert-error" role="alert">
                  {error}
                </div>
              )}
              {notice && (
                <div className="alert alert-info" role="status">
                  {notice}
                </div>
              )}

              {!live?.active ? (
                <p className="muted">
                  No browser page is open for this task. Use the navigation form below to open one.
                </p>
              ) : (
                <>
                  <dl className="detail-list compact">
                    <div>
                      <dt>URL</dt>
                      <dd className="mono">{live.url ?? '—'}</dd>
                    </div>
                    <div>
                      <dt>Title</dt>
                      <dd>{live.title || '—'}</dd>
                    </div>
                    <div>
                      <dt>Session</dt>
                      <dd className="mono">{live.session_id ?? '—'}</dd>
                    </div>
                  </dl>
                  {live.screenshot_error && (
                    <div className="alert alert-error" role="alert">
                      Screenshot failed: {live.screenshot_error}
                    </div>
                  )}
                  {screenshotSrc ? (
                    <figure className="screenshot-frame">
                      <img src={screenshotSrc} alt="Live browser screenshot" />
                      <figcaption className="muted small-note">
                        Real screenshot from Chromium · {live.screenshot?.format ?? 'png'} ·{' '}
                        {live.screenshot?.bytes ?? 0} bytes
                      </figcaption>
                    </figure>
                  ) : (
                    <p className="muted">No screenshot available from the engine.</p>
                  )}
                </>
              )}
            </article>

            {openChallenge && (
              <article className="card challenge-card" aria-label="Verification challenge">
                <div className="card-title-row">
                  <div>
                    <h2>Manual verification required</h2>
                    <p className="muted small-note">
                      Meridian never solves or bypasses CAPTCHAs or access challenges. Automation is paused
                      until you complete the verification yourself.
                    </p>
                  </div>
                  <StatusPill tone="warn">{openChallenge.status.replace(/_/g, ' ')}</StatusPill>
                </div>
                <dl className="detail-list compact">
                  <div>
                    <dt>Kind</dt>
                    <dd>{openChallenge.kind.replace(/_/g, ' ')}</dd>
                  </div>
                  <div>
                    <dt>URL</dt>
                    <dd className="mono">{openChallenge.url}</dd>
                  </div>
                  <div>
                    <dt>Signals</dt>
                    <dd>{openChallenge.signals.join(', ') || '—'}</dd>
                  </div>
                  <div>
                    <dt>Detected</dt>
                    <dd>{formatTime(openChallenge.created_at)}</dd>
                  </div>
                </dl>
                {recheckMessage && <p className="muted small-note">{recheckMessage}</p>}
                <div className="button-row">
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busy}
                    onClick={() => void challengeVisible()}
                  >
                    Open visible browser
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled={busy}
                    onClick={() => void challengeRecheck()}
                  >
                    Re-check challenge
                  </button>
                </div>
                <label className="field-label" htmlFor="unavailable-reason">
                  Reason the source is unavailable (optional)
                </label>
                <input
                  id="unavailable-reason"
                  type="text"
                  className="text-input"
                  value={unavailableReason}
                  onChange={(event) => setUnavailableReason(event.target.value)}
                  maxLength={500}
                  disabled={busy}
                  placeholder="e.g. verification could not be completed"
                />
                <div className="button-row">
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busy}
                    onClick={() => void challengeUnavailable()}
                  >
                    Mark source unavailable
                  </button>
                </div>
              </article>
            )}

            {task?.pending_approval && (
              <article className="card">
                <ApprovalPanel
                  approval={task.pending_approval}
                  onDecided={() => {
                    void refreshList();
                    void loadAll(selectedTaskId, true);
                  }}
                />
              </article>
            )}

            <article className="card">
              <h2>Action history</h2>
              {actions.length === 0 ? (
                <p className="muted">No actions have been requested for this task yet.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Action</th>
                        <th>Risk</th>
                        <th>Status</th>
                        <th>Request</th>
                        <th>Detail / error</th>
                      </tr>
                    </thead>
                    <tbody>
                      {[...actions].reverse().map((record) => (
                        <tr key={record.id}>
                          <td>
                            <strong>{record.action}</strong>
                            <span className="path-text small-note">{formatTime(record.created_at)}</span>
                          </td>
                          <td>
                            <StatusPill tone={record.risk_class === 'consequential' ? 'warn' : 'neutral'}>
                              {record.risk_class}
                            </StatusPill>
                          </td>
                          <td>
                            <StatusPill tone={actionTone(record.status)}>
                              {record.status.replace(/_/g, ' ')}
                            </StatusPill>
                          </td>
                          <td className="mono small-cell">{summarizeRequest(record.request) || '—'}</td>
                          <td className="small-cell">
                            {record.error ? (
                              <span className="error-text">{record.error}</span>
                            ) : Object.keys(record.detail).length > 0 ? (
                              <span className="mono">{JSON.stringify(record.detail).slice(0, 120)}</span>
                            ) : (
                              '—'
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </article>

            {challenges.length > 0 && (
              <article className="card">
                <h2>Challenge history</h2>
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Kind</th>
                        <th>Status</th>
                        <th>URL</th>
                        <th>Signals</th>
                        <th>Detected</th>
                      </tr>
                    </thead>
                    <tbody>
                      {[...challenges].reverse().map((challenge) => (
                        <tr key={challenge.id}>
                          <td>{challenge.kind.replace(/_/g, ' ')}</td>
                          <td>
                            <StatusPill
                              tone={
                                challenge.status === 'resolved'
                                  ? 'ok'
                                  : challenge.status === 'unavailable'
                                    ? 'bad'
                                    : 'warn'
                              }
                            >
                              {challenge.status}
                            </StatusPill>
                          </td>
                          <td className="mono small-cell">{challenge.url}</td>
                          <td className="small-cell">{challenge.signals.join(', ')}</td>
                          <td className="small-cell">{formatTime(challenge.created_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </article>
            )}
          </div>

          <div className="browser-side">
            <article className="card">
              <h2>Navigate</h2>
              <form className="form-stack" onSubmit={(event) => void navigate(event)}>
                <div>
                  <label className="field-label" htmlFor="navigate-url">
                    URL
                  </label>
                  <input
                    id="navigate-url"
                    type="url"
                    className="text-input"
                    value={url}
                    onChange={(event) => setUrl(event.target.value)}
                    placeholder="https://example.com/page"
                    maxLength={2048}
                    disabled={busy}
                    required
                  />
                </div>
                <label className="checkbox-row" htmlFor="navigate-visible">
                  <input
                    id="navigate-visible"
                    type="checkbox"
                    checked={visible}
                    onChange={(event) => setVisible(event.target.checked)}
                    disabled={busy}
                  />
                  <span>Open a visible (headful) browser window</span>
                </label>
                <div className="button-row">
                  <button type="submit" className="btn btn-primary" disabled={busy}>
                    {busy ? 'Working…' : 'Navigate'}
                  </button>
                </div>
              </form>
            </article>

            <article className="card">
              <h2>Browser action</h2>
              <form className="form-stack" onSubmit={(event) => void submitAction(event)}>
                <div>
                  <label className="field-label" htmlFor="action-kind">
                    Action
                  </label>
                  <select
                    id="action-kind"
                    className="select-input"
                    value={actionKind}
                    onChange={(event) => setActionKind(event.target.value as ActionKind)}
                    disabled={busy}
                  >
                    {ACTION_KINDS.map((kind) => (
                      <option key={kind} value={kind}>
                        {kind}
                      </option>
                    ))}
                  </select>
                </div>

                {actionKind !== 'scroll' && actionKind !== 'press_key' && actionKind !== 'paginate' && (
                  <div>
                    <label className="field-label" htmlFor="action-selector">
                      {actionKind === 'submit_form' ? 'Form selector' : 'Selector'}
                    </label>
                    <input
                      id="action-selector"
                      type="text"
                      className="text-input mono"
                      value={selector}
                      onChange={(event) => setSelector(event.target.value)}
                      placeholder={actionKind === 'submit_form' ? '#search-form' : '#element'}
                      maxLength={400}
                      disabled={busy}
                    />
                  </div>
                )}

                {actionKind === 'type' && (
                  <>
                    <div>
                      <label className="field-label" htmlFor="action-text">
                        Text to type
                      </label>
                      <input
                        id="action-text"
                        type="text"
                        className="text-input"
                        value={text}
                        onChange={(event) => setText(event.target.value)}
                        maxLength={10000}
                        disabled={busy}
                      />
                    </div>
                    <label className="checkbox-row" htmlFor="action-clear">
                      <input
                        id="action-clear"
                        type="checkbox"
                        checked={clearFirst}
                        onChange={(event) => setClearFirst(event.target.checked)}
                        disabled={busy}
                      />
                      <span>Clear the field before typing</span>
                    </label>
                  </>
                )}

                {actionKind === 'scroll' && (
                  <div className="field-grid">
                    <div>
                      <label className="field-label" htmlFor="scroll-direction">
                        Direction
                      </label>
                      <select
                        id="scroll-direction"
                        className="select-input"
                        value={scrollDirection}
                        onChange={(event) => setScrollDirection(event.target.value)}
                        disabled={busy}
                      >
                        <option value="down">down</option>
                        <option value="up">up</option>
                        <option value="top">top</option>
                        <option value="bottom">bottom</option>
                      </select>
                    </div>
                    <div>
                      <label className="field-label" htmlFor="scroll-amount">
                        Amount (px)
                      </label>
                      <input
                        id="scroll-amount"
                        type="number"
                        className="text-input"
                        min={1}
                        max={20000}
                        value={scrollAmount}
                        onChange={(event) => setScrollAmount(event.target.value)}
                        disabled={busy}
                      />
                    </div>
                  </div>
                )}

                {actionKind === 'wait_for' && (
                  <div className="field-grid">
                    <div>
                      <label className="field-label" htmlFor="wait-state">
                        State
                      </label>
                      <select
                        id="wait-state"
                        className="select-input"
                        value={waitState}
                        onChange={(event) => setWaitState(event.target.value)}
                        disabled={busy}
                      >
                        <option value="visible">visible</option>
                        <option value="attached">attached</option>
                        <option value="hidden">hidden</option>
                        <option value="detached">detached</option>
                      </select>
                    </div>
                    <div>
                      <label className="field-label" htmlFor="wait-timeout">
                        Timeout (ms)
                      </label>
                      <input
                        id="wait-timeout"
                        type="number"
                        className="text-input"
                        min={100}
                        max={30000}
                        value={waitTimeout}
                        onChange={(event) => setWaitTimeout(event.target.value)}
                        disabled={busy}
                      />
                    </div>
                  </div>
                )}

                {actionKind === 'select' && (
                  <>
                    <div>
                      <label className="field-label" htmlFor="select-mode">
                        Match by
                      </label>
                      <select
                        id="select-mode"
                        className="select-input"
                        value={selectMode}
                        onChange={(event) =>
                          setSelectMode(event.target.value as 'value' | 'label' | 'index')
                        }
                        disabled={busy}
                      >
                        <option value="value">option value</option>
                        <option value="label">option label</option>
                        <option value="index">option index</option>
                      </select>
                    </div>
                    <div>
                      <label className="field-label" htmlFor="select-choice">
                        {selectMode === 'index' ? 'Index' : selectMode === 'label' ? 'Label' : 'Value'}
                      </label>
                      <input
                        id="select-choice"
                        type={selectMode === 'index' ? 'number' : 'text'}
                        className="text-input"
                        value={selectChoice}
                        onChange={(event) => setSelectChoice(event.target.value)}
                        disabled={busy}
                      />
                    </div>
                  </>
                )}

                {actionKind === 'press_key' && (
                  <>
                    <div>
                      <label className="field-label" htmlFor="press-key">
                        Key
                      </label>
                      <select
                        id="press-key"
                        className="select-input"
                        value={keyName}
                        onChange={(event) => setKeyName(event.target.value)}
                        disabled={busy}
                      >
                        {NAMED_KEYS.map((key) => (
                          <option key={key} value={key}>
                            {key}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="field-label" htmlFor="action-selector">
                        Selector (optional)
                      </label>
                      <input
                        id="action-selector"
                        type="text"
                        className="text-input mono"
                        value={selector}
                        onChange={(event) => setSelector(event.target.value)}
                        placeholder="#input"
                        maxLength={400}
                        disabled={busy}
                      />
                    </div>
                  </>
                )}

                {actionKind === 'paginate' && (
                  <div>
                    <label className="field-label" htmlFor="action-selector">
                      Next link selector (optional)
                    </label>
                    <input
                      id="action-selector"
                      type="text"
                      className="text-input mono"
                      value={selector}
                      onChange={(event) => setSelector(event.target.value)}
                      placeholder="auto-detect rel=next"
                      maxLength={400}
                      disabled={busy}
                    />
                  </div>
                )}

                {showFields && (
                  <div className="form-fields">
                    <span className="field-label">Form fields</span>
                    {fields.map((row, index) => (
                      <div className="form-field-row" key={index}>
                        <input
                          type="text"
                          className="text-input mono"
                          aria-label={`Field ${index + 1} selector`}
                          placeholder="#field"
                          value={row.selector}
                          onChange={(event) => updateField(index, { selector: event.target.value })}
                          maxLength={400}
                          disabled={busy}
                        />
                        <input
                          type="text"
                          className="text-input"
                          aria-label={`Field ${index + 1} text`}
                          placeholder="value"
                          value={row.text}
                          onChange={(event) => updateField(index, { text: event.target.value })}
                          maxLength={4000}
                          disabled={busy}
                        />
                        <button
                          type="button"
                          className="btn btn-secondary btn-small"
                          onClick={() => removeField(index)}
                          disabled={busy || fields.length === 1}
                          aria-label={`Remove field ${index + 1}`}
                        >
                          Remove
                        </button>
                      </div>
                    ))}
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={addField}
                      disabled={busy || fields.length >= 50}
                    >
                      Add field
                    </button>
                  </div>
                )}

                <p className="muted small-note">
                  Consequential actions (form submission, sending/deleting/purchasing clicks, Enter key)
                  pause for explicit human approval before they run.
                </p>
                <div className="button-row">
                  <button type="submit" className="btn btn-primary" disabled={busy}>
                    {busy ? 'Working…' : 'Run action'}
                  </button>
                </div>
              </form>
            </article>

            <article className="card">
              <h2>Session notes</h2>
              <p className="muted small-note">
                The live view polls the backend every 2 seconds and captures a real screenshot from the
                engine. Status of the browser session is{' '}
                <StatusPill tone={toneForStatus(live?.active ? 'ok' : 'not_started')}>
                  {live?.active ? 'active' : 'not started'}
                </StatusPill>
                .
              </p>
            </article>
          </div>
        </div>
      )}
    </section>
  );
}
