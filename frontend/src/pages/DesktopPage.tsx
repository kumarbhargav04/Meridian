import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  type DesktopActionKind,
  type DesktopActionRecord,
  type DesktopActionRequest,
  type DesktopCapabilities,
  type DesktopInspectResponse,
  type DesktopPreview,
  type DesktopSelector,
  type DesktopWindow,
} from '../api/client';
import { StatusPill, type Tone } from '../components/StatusPill';
import { formatTime } from '../components/TaskBits';

const ACTIONS: Array<{ value: DesktopActionKind; label: string }> = [
  { value: 'focus_window', label: 'Focus window' },
  { value: 'invoke', label: 'Invoke control' },
  { value: 'set_text', label: 'Set text in control' },
  { value: 'close_window', label: 'Close window' },
];

interface SelectorFields {
  control_type: string;
  name: string;
  automation_id: string;
  class_name: string;
  index: string;
}

const EMPTY_SELECTOR: SelectorFields = {
  control_type: '',
  name: '',
  automation_id: '',
  class_name: '',
  index: '0',
};

function requiresTarget(action: DesktopActionKind): boolean {
  return action === 'invoke' || action === 'set_text';
}

function actionTone(status: string): Tone {
  switch (status) {
    case 'completed':
      return 'ok';
    case 'pending_approval':
    case 'approved':
      return 'warn';
    case 'executing':
      return 'info';
    case 'failed':
    case 'rejected':
      return 'bad';
    default:
      return 'neutral';
  }
}

function humanize(status: string): string {
  return status.replace(/_/g, ' ');
}

function rectLabel(rect: { left: number; top: number; right: number; bottom: number } | null): string {
  if (!rect) return '-';
  return `${rect.left},${rect.top} ${rect.right - rect.left}x${rect.bottom - rect.top}`;
}

function selectorFromFields(fields: SelectorFields): DesktopSelector | null {
  const selector: DesktopSelector = {};
  if (fields.control_type.trim()) selector.control_type = fields.control_type.trim();
  if (fields.name.trim()) selector.name = fields.name.trim();
  if (fields.automation_id.trim()) selector.automation_id = fields.automation_id.trim();
  if (fields.class_name.trim()) selector.class_name = fields.class_name.trim();
  if (!selector.control_type && !selector.name && !selector.automation_id && !selector.class_name) {
    return null;
  }
  const index = Number.parseInt(fields.index, 10);
  selector.index = Number.isFinite(index) && index >= 0 ? index : 0;
  return selector;
}

// Mirror the backend's effective selector semantics: empty/trimmed-out fields are
// omitted from the selector, type/class compare case-insensitively, name/automation_id
// compare exactly. The index is the control's position among controls matching the
// selector the UI actually submits.
function selectorFromElement(element: DesktopInspectResponse['elements'][number]): DesktopSelector {
  const selector: DesktopSelector = {};
  const controlType = (element.control_type || '').trim();
  const name = (element.name || '').trim();
  const automationId = (element.automation_id || '').trim();
  const className = (element.class_name || '').trim();
  if (controlType) selector.control_type = controlType;
  if (name) selector.name = name;
  if (automationId) selector.automation_id = automationId;
  if (className) selector.class_name = className;
  return selector;
}

function matchesElementSelector(
  element: DesktopInspectResponse['elements'][number],
  selector: DesktopSelector,
): boolean {
  if (
    selector.control_type &&
    (element.control_type || '').toLowerCase() !== selector.control_type.toLowerCase()
  ) {
    return false;
  }
  if (
    selector.class_name &&
    (element.class_name || '').toLowerCase() !== selector.class_name.toLowerCase()
  ) {
    return false;
  }
  if (selector.name && (element.name || '') !== selector.name) return false;
  if (selector.automation_id && (element.automation_id || '') !== selector.automation_id) {
    return false;
  }
  return true;
}

function targetMatchIndex(
  elements: DesktopInspectResponse['elements'],
  target: DesktopInspectResponse['elements'][number],
): number {
  const selector = selectorFromElement(target);
  if (!selector.control_type && !selector.name && !selector.automation_id && !selector.class_name) {
    return 0;
  }
  let index = 0;
  for (const element of elements) {
    if (element === target) return index;
    if (matchesElementSelector(element, selector)) index += 1;
  }
  return 0;
}

function selectorSummary(selector: DesktopSelector): string {
  const parts: string[] = [];
  if (selector.control_type) parts.push(`type=${selector.control_type}`);
  if (selector.name) parts.push(`name=${selector.name}`);
  if (selector.automation_id) parts.push(`automation_id=${selector.automation_id}`);
  if (selector.class_name) parts.push(`class=${selector.class_name}`);
  if (selector.index !== undefined) parts.push(`index=${selector.index}`);
  return parts.join(' · ');
}

export function DesktopPage() {
  const [capabilities, setCapabilities] = useState<DesktopCapabilities | null>(null);
  const [windows, setWindows] = useState<DesktopWindow[]>([]);
  const [actions, setActions] = useState<DesktopActionRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [selectedHandle, setSelectedHandle] = useState<number | null>(null);
  const [inspection, setInspection] = useState<DesktopInspectResponse | null>(null);
  const [inspecting, setInspecting] = useState(false);
  const [inspectError, setInspectError] = useState<string | null>(null);

  const [action, setAction] = useState<DesktopActionKind>('focus_window');
  const [selectorFields, setSelectorFields] = useState<SelectorFields>(EMPTY_SELECTOR);
  const [text, setText] = useState('');
  const [dryPreview, setDryPreview] = useState<DesktopPreview | null>(null);
  const [dryBusy, setDryBusy] = useState(false);
  const [requestBusy, setRequestBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [decisionBusyId, setDecisionBusyId] = useState<string | null>(null);
  const [decisionReasons, setDecisionReasons] = useState<Record<string, string>>({});
  const dryRunSeqRef = useRef(0);
  const dryRunRequestRef = useRef(0);

  const loadAll = useCallback(async (quiet = false) => {
    if (quiet) setRefreshing(true);
    else setLoading(true);
    setError(null);
    try {
      const caps = await api.getDesktopCapabilities();
      setCapabilities(caps);
      const [windowData, actionData] = await Promise.all([
        caps.usable
          ? api.listDesktopWindows()
          : Promise.resolve({ windows: [] as DesktopWindow[], window_count: 0 }),
        api.listDesktopActions(),
      ]);
      setWindows(windowData.windows);
      setActions(actionData.actions);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load desktop automation state');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  const refreshActions = useCallback(async () => {
    try {
      const data = await api.listDesktopActions();
      setActions(data.actions);
    } catch {
      // The action error is already shown by the caller; keep the existing list.
    }
  }, []);

  const refreshWindows = useCallback(async () => {
    setError(null);
    try {
      const data = await api.listDesktopWindows();
      setWindows(data.windows);
      setNotice(`Found ${data.window_count} top-level window(s).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to list desktop windows');
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const inspectWindow = async (handle: number) => {
    setSelectedHandle(handle);
    setInspection(null);
    setInspectError(null);
    setDryPreview(null);
    setActionError(null);
    setInspecting(true);
    try {
      const data = await api.inspectDesktopWindow(handle);
      setInspection(data);
    } catch (err) {
      setInspectError(err instanceof Error ? err.message : 'Unable to inspect window');
    } finally {
      setInspecting(false);
    }
  };

  const useElementAsTarget = (element: DesktopInspectResponse['elements'][number]) => {
    const selector = selectorFromElement(element);
    const matchIndex = targetMatchIndex(inspection?.elements ?? [], element);
    setAction(element.supports.set_text && !element.supports.invoke ? 'set_text' : 'invoke');
    setSelectorFields({
      control_type: selector.control_type || '',
      name: selector.name || '',
      automation_id: selector.automation_id || '',
      class_name: selector.class_name || '',
      index: String(matchIndex),
    });
    setDryPreview(null);
    setActionError(null);
    setNotice(
      `Target selector populated from ${element.control_type || 'control'} '${
        element.name || element.automation_id || element.path
      }'. Choose an action and run a dry-run.`,
    );
  };

  const selector = useMemo(() => selectorFromFields(selectorFields), [selectorFields]);

  const buildPayload = useCallback((): DesktopActionRequest | null => {
    if (selectedHandle === null) return null;
    const payload: DesktopActionRequest = { action, window_handle: selectedHandle };
    if (requiresTarget(action)) {
      if (!selector) return null;
      payload.target = selector;
    }
    if (action === 'set_text') payload.text = text;
    return payload;
  }, [action, selectedHandle, selector, text]);

  // Any change invalidates the previous dry-run preview; approval requires a fresh dry-run.
  useEffect(() => {
    dryRunSeqRef.current += 1;
    setDryPreview(null);
    setActionError(null);
  }, [action, selectedHandle, selectorFields, text]);

  const runDryRun = async () => {
    const payload = buildPayload();
    if (!payload) {
      setActionError('Select a window and provide a target selector for this action.');
      return;
    }
    const seq = (dryRunSeqRef.current += 1);
    const requestId = (dryRunRequestRef.current += 1);
    setDryBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      const preview = await api.dryRunDesktopAction(payload);
      if (dryRunSeqRef.current !== seq) return;
      setDryPreview(preview);
    } catch (err) {
      if (dryRunSeqRef.current !== seq) return;
      setDryPreview(null);
      setActionError(err instanceof Error ? err.message : 'Dry-run failed');
    } finally {
      // Input changes invalidate the preview via dryRunSeqRef, but the busy state belongs
      // to the in-flight request and must always clear when that request settles.
      if (dryRunRequestRef.current === requestId) setDryBusy(false);
    }
  };

  const requestApproval = async () => {
    const payload = buildPayload();
    if (!payload) {
      setActionError('Select a window and provide a target selector for this action.');
      return;
    }
    setRequestBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      const response = await api.requestDesktopAction(payload);
      setNotice(response.message);
      setDryPreview(null);
      await refreshActions();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Unable to request desktop action');
    } finally {
      setRequestBusy(false);
    }
  };

  const decideAction = async (actionId: string, decision: 'approve' | 'reject') => {
    setDecisionBusyId(actionId);
    setError(null);
    setNotice(null);
    try {
      const reason = (decisionReasons[actionId] || '').trim();
      const response = await api.decideDesktopAction(
        actionId,
        decision,
        reason || undefined,
      );
      setActions((current) =>
        current.map((item) => (item.id === actionId ? response.action : item)),
      );
      if (decision === 'reject') {
        setNotice(`Desktop action rejected. Nothing was executed.`);
      } else if (response.action.status === 'completed') {
        setNotice(`Desktop action approved and completed: ${response.action.result?.detail ?? 'done'}.`);
      } else {
        setNotice(`Desktop action is now ${humanize(response.action.status)}.`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Desktop action decision failed');
      await refreshActions();
    } finally {
      setDecisionBusyId(null);
    }
  };

  const selectedWindow = windows.find((item) => item.handle === selectedHandle) || null;
  const canDryRun =
    !dryBusy && selectedHandle !== null && (!requiresTarget(action) || selector !== null);
  const canRequest =
    !requestBusy && !dryBusy && dryPreview !== null && dryPreview.executable === true;
  const pendingCount = actions.filter((item) => item.status === 'pending_approval').length;

  return (
    <section className="page" aria-labelledby="desktop-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Assist</p>
          <h1 id="desktop-title">Desktop Automation</h1>
          <p className="page-subtitle">
            Inspect and control Windows desktop applications through UI Automation, separate from
            browser automation. Inspection and dry-run are read-only; every executing desktop action
            is persisted as pending approval and runs only after an explicit human decision.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void loadAll(true)}
            disabled={refreshing || loading}
          >
            {refreshing ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>
      </header>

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
      {loading && !capabilities && <p className="muted">Checking desktop automation capabilities...</p>}

      <div className="desktop-layout">
        <div className="desktop-main">
          <div className="card" aria-labelledby="desktop-capabilities-title">
            <div className="card-title-row">
              <h2 id="desktop-capabilities-title">Platform &amp; capabilities</h2>
              {capabilities && (
                <StatusPill
                  tone={
                    capabilities.usable
                      ? 'ok'
                      : capabilities.available
                        ? 'warn'
                        : 'bad'
                  }
                >
                  {capabilities.usable
                    ? 'Available'
                    : capabilities.available
                      ? 'Disabled'
                      : 'Unavailable'}
                </StatusPill>
              )}
            </div>
            {capabilities ? (
              <>
                <p className="small-note">{capabilities.detail}</p>
                <dl className="detail-list compact">
                  <div>
                    <dt>Platform</dt>
                    <dd>{capabilities.platform}</dd>
                  </div>
                  <div>
                    <dt>Provider</dt>
                    <dd>
                      {capabilities.provider} ({capabilities.backend}) &middot; probe{' '}
                      {capabilities.probe_ms} ms
                    </dd>
                  </div>
                  <div>
                    <dt>Window probe</dt>
                    <dd>{capabilities.probe_window_count} top-level window(s) seen</dd>
                  </div>
                  <div>
                    <dt>Limits</dt>
                    <dd>
                      depth {capabilities.max_depth} &middot; {capabilities.max_elements} elements
                      &middot; {capabilities.max_windows} windows
                    </dd>
                  </div>
                  <div>
                    <dt>Guardrails</dt>
                    <dd>
                      coordinate input:{' '}
                      {capabilities.capabilities.coordinate_input ? 'enabled' : 'disabled'} &middot;
                      screen capture:{' '}
                      {capabilities.capabilities.screen_capture ? 'enabled' : 'disabled'} &middot;
                      keyboard hooks:{' '}
                      {capabilities.capabilities.keyboard_hooks ? 'enabled' : 'disabled'}
                    </dd>
                  </div>
                </dl>
                <p className="small-note">
                  Supported actions: {capabilities.capabilities.actions.join(', ')}. Every action
                  requires approval; there is no direct execute endpoint.
                </p>
                {capabilities.limitations.length > 0 && (
                  <details className="desktop-details">
                    <summary>Known limitations</summary>
                    <ul className="desktop-limitations">
                      {capabilities.limitations.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  </details>
                )}
                {capabilities.technologies.length > 0 && (
                  <details className="desktop-details">
                    <summary>Technology evaluation</summary>
                    <div className="table-wrap">
                      <table className="data-table" aria-label="Desktop technology evaluation">
                        <thead>
                          <tr>
                            <th>Technology</th>
                            <th>Kind</th>
                            <th>Licence</th>
                            <th>Decision</th>
                            <th>Available</th>
                            <th>Rationale</th>
                          </tr>
                        </thead>
                        <tbody>
                          {capabilities.technologies.map((item) => (
                            <tr key={item.name}>
                              <td>{item.name}</td>
                              <td>{item.kind}</td>
                              <td>{item.licence}</td>
                              <td>{item.decision}</td>
                              <td>{item.available ? 'yes' : 'no'}</td>
                              <td className="small-cell">{item.rationale}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                )}
              </>
            ) : (
              !loading && <p className="muted">Desktop capabilities are unavailable.</p>
            )}
          </div>

          {capabilities && !capabilities.usable && (
            <div className="card">
              <div className="alert alert-error">
                Desktop automation cannot run here: {capabilities.detail}
              </div>
              <p className="small-note">
                Enable <span className="mono">desktop_enabled</span> and run on an interactive
                Windows desktop with pywinauto installed. Inspection is not simulated.
              </p>
            </div>
          )}

          {capabilities?.usable && (
            <div className="card" aria-labelledby="desktop-windows-title">
              <div className="card-title-row">
                <h2 id="desktop-windows-title">Top-level windows</h2>
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={() => void refreshWindows()}
                >
                  Refresh windows
                </button>
              </div>
              {windows.length === 0 ? (
                <p className="muted">No visible top-level windows were found.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data-table" aria-label="Desktop windows">
                    <thead>
                      <tr>
                        <th>Title</th>
                        <th>Handle</th>
                        <th>Class</th>
                        <th>Process</th>
                        <th>Bounds</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {windows.map((item) => (
                        <tr
                          key={item.handle}
                          className={item.handle === selectedHandle ? 'desktop-window-selected' : ''}
                        >
                          <td>{item.title || '(untitled)'}</td>
                          <td className="mono">{item.handle}</td>
                          <td className="mono small-cell">{item.class_name || '-'}</td>
                          <td>{item.process_id}</td>
                          <td className="mono small-cell">{rectLabel(item.rect)}</td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-secondary btn-small"
                              onClick={() => void inspectWindow(item.handle)}
                              disabled={inspecting}
                            >
                              {item.handle === selectedHandle && inspecting
                                ? 'Inspecting...'
                                : 'Inspect'}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {inspectError && (
                <div className="alert alert-error" role="alert">
                  {inspectError}
                </div>
              )}
              {inspection && (
                <>
                  <div className="card-title-row desktop-tight">
                    <h3>
                      Controls in {inspection.window.title || '(untitled)'}
                    </h3>
                    <span className="pill pill-neutral">
                      {inspection.element_count} element(s)
                      {inspection.truncated ? ' · truncated' : ''}
                    </span>
                  </div>
                  <p className="small-note">
                    Read-only UI Automation view. Control values (including typed text and password
                    fields) are never returned by inspection. Handles change when an application
                    restarts.
                  </p>
                  {inspection.elements.length === 0 ? (
                    <p className="muted">
                      This window exposed no child controls through UI Automation. Some custom-drawn
                      apps publish few accessible elements.
                    </p>
                  ) : (
                    <div className="table-wrap">
                      <table className="data-table" aria-label="Desktop controls">
                        <thead>
                          <tr>
                            <th>Type</th>
                            <th>Name</th>
                            <th>Automation ID</th>
                            <th>Class</th>
                            <th>State</th>
                            <th>Supports</th>
                            <th>Target</th>
                          </tr>
                        </thead>
                        <tbody>
                          {inspection.elements.map((element) => (
                            <tr key={element.path}>
                              <td>
                                {element.control_type}
                                {element.is_password && (
                                  <span className="pill pill-warn">password</span>
                                )}
                              </td>
                              <td>{element.name || '-'}</td>
                              <td className="mono small-cell">{element.automation_id || '-'}</td>
                              <td className="mono small-cell">{element.class_name || '-'}</td>
                              <td className="small-cell">
                                {element.enabled ? 'enabled' : 'disabled'} &middot;{' '}
                                {element.visible ? 'visible' : 'hidden'}
                              </td>
                              <td className="small-cell">
                                {[
                                  element.supports.invoke ? 'invoke' : null,
                                  element.supports.set_text ? 'set_text' : null,
                                ]
                                  .filter(Boolean)
                                  .join(', ') || 'none'}
                              </td>
                              <td>
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-small"
                                  onClick={() => useElementAsTarget(element)}
                                  aria-label={`Select ${
                                    element.name || element.automation_id || element.control_type || element.path
                                  } as target`}
                                >
                                  Select target
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {capabilities?.usable && (
            <div className="card" aria-labelledby="desktop-request-title">
              <div className="card-title-row">
                <h2 id="desktop-request-title">Request a desktop action</h2>
                <span className="pill pill-neutral">Dry-run first</span>
              </div>
              <p className="small-note">
                Workflow: inspect a window, pick a target control, run a dry-run to preview the
                effect and checks, then request approval. Nothing changes on the desktop until the
                request is approved in the action list.
              </p>
              {selectedHandle === null ? (
                <p className="muted">Select a window above to inspect it and build an action.</p>
              ) : (
                <p className="small-note">
                  Selected window:{' '}
                  <strong>{selectedWindow?.title || inspection?.window.title || '(untitled)'}</strong>{' '}
                  <span className="mono">(handle {selectedHandle})</span>
                </p>
              )}
              <div className="form-stack">
                <label className="field-label" htmlFor="desktop-action-kind">
                  Action
                  <select
                    id="desktop-action-kind"
                    className="select-input"
                    value={action}
                    onChange={(event) => setAction(event.target.value as DesktopActionKind)}
                  >
                    {ACTIONS.map((item) => (
                      <option key={item.value} value={item.value}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>
                {requiresTarget(action) && (
                  <>
                    <p className="small-note">
                      Target selector: use &ldquo;Select target&rdquo; in the inspected tree or type
                      accessible properties. At least one property is required; values match
                      accessible name/automation ID/class/type.
                    </p>
                    <div className="desktop-selector-grid">
                      <label className="field-label" htmlFor="target-control-type">
                        Control type
                        <input
                          id="target-control-type"
                          className="text-input"
                          value={selectorFields.control_type}
                          onChange={(event) =>
                            setSelectorFields((current) => ({
                              ...current,
                              control_type: event.target.value,
                            }))
                          }
                          placeholder="Button, Edit..."
                        />
                      </label>
                      <label className="field-label" htmlFor="target-name">
                        Name
                        <input
                          id="target-name"
                          className="text-input"
                          value={selectorFields.name}
                          onChange={(event) =>
                            setSelectorFields((current) => ({
                              ...current,
                              name: event.target.value,
                            }))
                          }
                        />
                      </label>
                      <label className="field-label" htmlFor="target-automation-id">
                        Automation ID
                        <input
                          id="target-automation-id"
                          className="text-input"
                          value={selectorFields.automation_id}
                          onChange={(event) =>
                            setSelectorFields((current) => ({
                              ...current,
                              automation_id: event.target.value,
                            }))
                          }
                        />
                      </label>
                      <label className="field-label" htmlFor="target-class-name">
                        Class name
                        <input
                          id="target-class-name"
                          className="text-input"
                          value={selectorFields.class_name}
                          onChange={(event) =>
                            setSelectorFields((current) => ({
                              ...current,
                              class_name: event.target.value,
                            }))
                          }
                        />
                      </label>
                      <label className="field-label" htmlFor="target-index">
                        Match index
                        <input
                          id="target-index"
                          type="number"
                          min={0}
                          className="text-input"
                          value={selectorFields.index}
                          onChange={(event) =>
                            setSelectorFields((current) => ({
                              ...current,
                              index: event.target.value,
                            }))
                          }
                        />
                      </label>
                    </div>
                    {selector && (
                      <p className="small-note mono">Selector: {selectorSummary(selector)}</p>
                    )}
                  </>
                )}
                {action === 'set_text' && (
                  <label className="field-label" htmlFor="desktop-action-text">
                    Text to type
                    <textarea
                      id="desktop-action-text"
                      className="text-area"
                      value={text}
                      onChange={(event) => setText(event.target.value)}
                      placeholder="Text is shown masked in history and scrubbed after execution."
                    />
                  </label>
                )}
                {action === 'set_text' && (
                  <p className="small-note">
                    {text.length} character(s). Typed text is never echoed by dry-run, stored as
                    masked in API responses/audit logs, and scrubbed from the action record once it
                    settles. Password controls are flagged and never read.
                  </p>
                )}
                {actionError && (
                  <div className="alert alert-error" role="alert">
                    {actionError}
                  </div>
                )}
                <div className="badge-row">
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => void runDryRun()}
                    disabled={!canDryRun}
                  >
                    {dryBusy ? 'Running dry-run...' : 'Dry run'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void requestApproval()}
                    disabled={!canRequest}
                    title={
                      canRequest
                        ? undefined
                        : 'Run a dry-run that reports executable before requesting approval'
                    }
                  >
                    {requestBusy ? 'Recording request...' : 'Request approval'}
                  </button>
                </div>
                {dryPreview && (
                  <div className="desktop-preview" aria-label="Dry-run preview">
                    <div className="desktop-action-head">
                      <strong>Dry-run preview</strong>
                      <div className="badge-row">
                        <StatusPill tone={dryPreview.executable ? 'ok' : 'bad'}>
                          {dryPreview.executable ? 'Executable' : 'Not executable'}
                        </StatusPill>
                        <StatusPill tone={dryPreview.risk_level === 'low' ? 'neutral' : 'warn'}>
                          {dryPreview.risk_level} risk
                        </StatusPill>
                      </div>
                    </div>
                    <p>
                      <strong>Predicted effect:</strong> {dryPreview.predicted_effect}
                    </p>
                    <p className="small-note">
                      <strong>Why approval:</strong> {dryPreview.safety_reason}
                    </p>
                    <p className="small-note">{dryPreview.reason}</p>
                    <ul className="desktop-checks">
                      {dryPreview.checks.map((check) => (
                        <li key={check}>{check}</li>
                      ))}
                    </ul>
                    {dryPreview.text_chars !== undefined && (
                      <p className="small-note">Text length: {dryPreview.text_chars} character(s).</p>
                    )}
                    {dryPreview.target && (
                      <p className="small-note mono desktop-code">
                        target path={dryPreview.target.path} type={dryPreview.target.control_type}{' '}
                        name={dryPreview.target.name || '-'} automation_id=
                        {dryPreview.target.automation_id || '-'} matches={dryPreview.match_count}
                      </p>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>

        <div className="desktop-side">
          <div className="card" aria-labelledby="desktop-actions-title">
            <div className="card-title-row">
              <h2 id="desktop-actions-title">Desktop actions &amp; approvals</h2>
              <div className="badge-row">
                {pendingCount > 0 && (
                  <span className="pill pill-warn">{pendingCount} pending approval</span>
                )}
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={() => void refreshActions()}
                >
                  Refresh actions
                </button>
              </div>
            </div>
            <p className="small-note">
              Every request starts as pending approval. Approving re-verifies the stored window and
              target bindings and fails closed if the desktop changed. Rejecting never executes.
            </p>
            {actions.length === 0 ? (
              <p className="muted">
                No desktop action requests yet. Nothing is executed without approval.
              </p>
            ) : (
              <div className="desktop-action-list">
                {actions.map((item) => {
                  const busy = decisionBusyId === item.id;
                  const isPending = item.status === 'pending_approval';
                  const predicted = typeof item.preview?.predicted_effect === 'string'
                    ? item.preview.predicted_effect
                    : '';
                  return (
                    <article
                      key={item.id}
                      className={`desktop-action-card ${isPending ? 'desktop-action-pending' : ''}`}
                      aria-label={`Desktop action ${item.action} ${item.id}`}
                    >
                      <div className="desktop-action-head">
                        <div>
                          <strong>{item.action}</strong>{' '}
                          <span className="pill pill-neutral">{item.risk_level} risk</span>
                        </div>
                        <StatusPill tone={actionTone(item.status)}>
                          {humanize(item.status)}
                        </StatusPill>
                      </div>
                      <p className="small-note">
                        Requested {formatTime(item.created_at)} &middot; ID{' '}
                        <span className="mono">{item.id.slice(0, 8)}</span>
                      </p>
                      {predicted && <p className="small-note">{predicted}</p>}
                      {typeof item.request.text_chars === 'number' && (
                        <p className="small-note">
                          Masked typed text: {item.request.text_chars} character(s) (not shown)
                        </p>
                      )}
                      {item.decision_reason && (
                        <p className="small-note">Decision reason: {item.decision_reason}</p>
                      )}
                      {item.error && (
                        <p className="small-note error-text">Error: {item.error}</p>
                      )}
                      {item.result && (
                        <p className="small-note mono desktop-code">
                          Result: {JSON.stringify(item.result)}
                        </p>
                      )}
                      {isPending && (
                        <div className="desktop-decision-row">
                          <label className="sr-only" htmlFor={`decision-reason-${item.id}`}>
                            Decision reason for {item.action}
                          </label>
                          <input
                            id={`decision-reason-${item.id}`}
                            className="text-input"
                            value={decisionReasons[item.id] || ''}
                            onChange={(event) =>
                              setDecisionReasons((current) => ({
                                ...current,
                                [item.id]: event.target.value,
                              }))
                            }
                            placeholder="Optional reason"
                            disabled={busy}
                          />
                          <button
                            type="button"
                            className="btn btn-primary btn-small"
                            onClick={() => void decideAction(item.id, 'approve')}
                            disabled={busy}
                          >
                            {busy ? 'Working...' : 'Approve'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-small"
                            onClick={() => void decideAction(item.id, 'reject')}
                            disabled={busy}
                          >
                            Reject
                          </button>
                        </div>
                      )}
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
