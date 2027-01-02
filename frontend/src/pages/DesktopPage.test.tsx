import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type {
  DesktopActionRecord,
  DesktopCapabilities,
  DesktopInspectResponse,
  DesktopPreview,
  DesktopWindow,
} from '../api/client';
import { desktopCapabilities, jsonResponse } from '../test/fixtures';
import { DesktopPage } from './DesktopPage';

const WINDOW: DesktopWindow = {
  handle: 501,
  title: 'Fixture Window',
  control_type: 'Window',
  class_name: 'FixtureClass',
  process_id: 4242,
  rect: { left: 20, top: 20, right: 620, bottom: 360 },
  visible: true,
};

const INSPECTION: DesktopInspectResponse = {
  window: WINDOW,
  max_depth: 6,
  max_elements: 250,
  truncated: false,
  element_count: 3,
  elements: [
    {
      path: '0',
      depth: 1,
      control_type: 'Edit',
      name: 'Field',
      automation_id: '101',
      class_name: 'Edit',
      enabled: true,
      visible: true,
      rect: { left: 1, top: 1, right: 100, bottom: 20 },
      is_password: false,
      supports: { invoke: false, set_text: true },
      fingerprint: {
        path: '0',
        control_type: 'Edit',
        name: 'Field',
        automation_id: '101',
        class_name: 'Edit',
      },
    },
    {
      path: '1',
      depth: 1,
      control_type: 'Button',
      name: 'Run Fixture',
      automation_id: '102',
      class_name: 'Button',
      enabled: true,
      visible: true,
      rect: { left: 1, top: 30, right: 100, bottom: 60 },
      is_password: false,
      supports: { invoke: true, set_text: false },
      fingerprint: {
        path: '1',
        control_type: 'Button',
        name: 'Run Fixture',
        automation_id: '102',
        class_name: 'Button',
      },
    },
    {
      path: '2',
      depth: 1,
      control_type: 'Edit',
      name: 'Password',
      automation_id: '103',
      class_name: 'Edit',
      enabled: true,
      visible: true,
      rect: { left: 1, top: 70, right: 100, bottom: 95 },
      is_password: true,
      supports: { invoke: false, set_text: true },
      fingerprint: {
        path: '2',
        control_type: 'Edit',
        name: 'Password',
        automation_id: '103',
        class_name: 'Edit',
      },
    },
  ],
};

const PREVIEW: DesktopPreview = {
  dry_run: true,
  action: 'invoke',
  risk_level: 'consequential',
  approval_required: true,
  executable: true,
  reason: 'Dry run passed. Explicit human approval is required before execution.',
  safety_reason: 'Invoking a control can change application state.',
  predicted_effect: "Invoke control 'Run Fixture' (Button) in window 'Fixture Window'.",
  window: WINDOW,
  target: INSPECTION.elements[1],
  match_count: 1,
  checks: ['target window exists', 'target control matched', 'control supports invoke'],
  checked_at: '2026-12-30T10:00:00+00:00',
};

interface MockDesktopOptions {
  capabilities?: DesktopCapabilities;
  inspection?: DesktopInspectResponse;
  failDecision?: boolean;
  deferDryRun?: boolean;
}

function mockDesktopApi(options: MockDesktopOptions = {}) {
  const actions: DesktopActionRecord[] = [];
  const requests: Array<{ url: string; method: string; body: unknown }> = [];
  let decisionAction: DesktopActionRecord | null = null;
  let releaseDryRun: (() => void) | null = null;
  const dryRunGate = options.deferDryRun
    ? new Promise<void>((resolve) => {
        releaseDryRun = resolve;
      })
    : null;
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    let body: unknown = null;
    if (init?.body) {
      try {
        body = JSON.parse(String(init.body));
      } catch {
        body = init.body;
      }
    }
    requests.push({ url, method, body });
    if (method === 'GET' && url === '/api/desktop/capabilities') {
      return Promise.resolve(jsonResponse(options.capabilities ?? desktopCapabilities));
    }
    if (method === 'GET' && url === '/api/desktop/windows') {
      return Promise.resolve(jsonResponse({ windows: [WINDOW], window_count: 1 }));
    }
    if (method === 'GET' && url === '/api/desktop/windows/501') {
      return Promise.resolve(jsonResponse(options.inspection ?? INSPECTION));
    }
    if (method === 'GET' && url.startsWith('/api/desktop/actions')) {
      return Promise.resolve(jsonResponse({ actions: [...actions] }));
    }
    if (method === 'POST' && url === '/api/desktop/dry-run') {
      const payload = body as {
        action?: string;
        text?: string;
      };
      const preview: DesktopPreview = {
        ...PREVIEW,
        action: (payload.action as DesktopPreview['action']) ?? 'invoke',
        text_chars: payload.text !== undefined ? payload.text.length : undefined,
        predicted_effect:
          payload.action === 'set_text'
            ? "Set text (18 character(s)) in control 'Field' (Edit) in window 'Fixture Window'."
            : PREVIEW.predicted_effect,
      };
      if (dryRunGate) {
        return dryRunGate.then(() => jsonResponse(preview));
      }
      return Promise.resolve(jsonResponse(preview));
    }
    if (method === 'POST' && url === '/api/desktop/actions') {
      const payload = body as Record<string, unknown>;
      const action: DesktopActionRecord = {
        id: 'action-1',
        action: (payload.action as DesktopActionRecord['action']) ?? 'invoke',
        risk_level: 'consequential',
        status: 'pending_approval',
        request: {
          ...payload,
          text: payload.text !== undefined ? '***' : undefined,
          text_chars: typeof payload.text === 'string' ? payload.text.length : undefined,
        },
        preview: { ...PREVIEW } as unknown as DesktopActionRecord['preview'],
        result: null,
        error: null,
        decision_reason: null,
        decided_by: null,
        decided_at: null,
        created_at: '2026-12-30T10:00:01+00:00',
        finished_at: null,
        approval_required: true,
      };
      actions.unshift(action);
      decisionAction = action;
      return Promise.resolve(
        jsonResponse(
          {
            action,
            approval_required: true,
            message:
              'Desktop action request recorded. Nothing was executed; explicit approval is required.',
          },
          202,
        ),
      );
    }
    if (method === 'POST' && url === '/api/desktop/actions/action-1/decision') {
      if (options.failDecision) {
        if (decisionAction) {
          decisionAction = {
            ...decisionAction,
            status: 'failed',
            error: 'The target window changed after approval; no action was executed.',
            result: { executed: false, error_code: 'window_changed' },
          };
          actions[0] = decisionAction;
        }
        return Promise.resolve(
          jsonResponse(
            {
              error: {
                code: 'window_changed',
                message: 'The target window changed after approval; no action was executed.',
              },
            },
            409,
          ),
        );
      }
      const payload = body as { decision: 'approve' | 'reject'; reason?: string };
      if (decisionAction && actions[0]) {
        const updated: DesktopActionRecord =
          payload.decision === 'approve'
            ? {
                ...decisionAction,
                status: 'completed',
                result: { executed: true, detail: 'control_invoked' },
                decision_reason: payload.reason ?? null,
                decided_by: 'user',
                decided_at: '2026-12-30T10:00:02+00:00',
                finished_at: '2026-12-30T10:00:02+00:00',
                approval_required: false,
              }
            : {
                ...decisionAction,
                status: 'rejected',
                decision_reason: payload.reason ?? null,
                decided_by: 'user',
                decided_at: '2026-12-30T10:00:02+00:00',
                finished_at: '2026-12-30T10:00:02+00:00',
                approval_required: false,
              };
        actions[0] = updated;
        decisionAction = updated;
        return Promise.resolve(jsonResponse({ action: updated }));
      }
      return Promise.resolve(
        jsonResponse({ error: { code: 'action_not_found', message: 'not found' } }, 404),
      );
    }
    return Promise.resolve(jsonResponse({ error: { code: 'not_found', message: 'not found' } }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return {
    requests,
    actions,
    releaseDryRun: () => releaseDryRun?.(),
  };
}

describe('DesktopPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('inspects a real window provider, dry-runs and approves an action', async () => {
    const api = mockDesktopApi();
    render(<DesktopPage />);

    expect(await screen.findByText(/Desktop UI Automation test provider ready/i)).toBeInTheDocument();
    expect(screen.getAllByText('Available').length).toBeGreaterThan(0);
    expect(screen.getByText(/coordinate input: disabled/i)).toBeInTheDocument();
    expect(await screen.findByText('Fixture Window')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    expect(await screen.findByText(/Controls in Fixture Window/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Select Run Fixture as target' })).toBeInTheDocument();
    expect(screen.getByText('password')).toBeInTheDocument();

    const requestButton = screen.getByRole('button', { name: 'Request approval' });
    expect(requestButton).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Dry run' })).toBeEnabled();

    await userEvent.click(screen.getByRole('button', { name: 'Select Run Fixture as target' }));
    expect(screen.getByLabelText('Action')).toHaveValue('invoke');
    expect(screen.getByLabelText('Control type')).toHaveValue('Button');
    expect(screen.getByLabelText('Automation ID')).toHaveValue('102');

    await userEvent.click(screen.getByRole('button', { name: 'Dry run' }));
    const preview = await screen.findByLabelText('Dry-run preview');
    expect(preview).toHaveTextContent("Invoke control 'Run Fixture' (Button)");
    expect(preview).toHaveTextContent('Executable');
    expect(screen.getAllByText('consequential risk').length).toBeGreaterThan(0);
    expect(requestButton).toBeEnabled();
    const dryCall = api.requests.find((r) => r.url === '/api/desktop/dry-run');
    expect(dryCall?.body).toEqual({
      action: 'invoke',
      window_handle: 501,
      target: {
        control_type: 'Button',
        name: 'Run Fixture',
        automation_id: '102',
        class_name: 'Button',
        index: 0,
      },
    });
    // Dry-run never calls an execution endpoint.
    expect(api.requests.some((r) => r.url.includes('/decision'))).toBe(false);
    expect(api.requests.some((r) => r.url === '/api/desktop/actions' && r.method === 'POST')).toBe(
      false,
    );

    await userEvent.click(requestButton);
    expect(await screen.findByText(/Nothing was executed; explicit approval is required/i)).toBeInTheDocument();
    const card = await screen.findByLabelText(/Desktop action invoke action-1/);
    expect(within(card).getByText('pending approval')).toBeInTheDocument();
    expect(within(card).getByRole('button', { name: 'Approve' })).toBeEnabled();
    expect(within(card).getByRole('button', { name: 'Reject' })).toBeEnabled();

    await userEvent.type(within(card).getByLabelText(/Decision reason for invoke/), 'looks safe');
    await userEvent.click(within(card).getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(within(card).getByText('completed')).toBeInTheDocument());
    expect(within(card).getByText(/control_invoked/)).toBeInTheDocument();
    expect(screen.getByText(/Desktop action approved and completed: control_invoked/)).toBeInTheDocument();
    const decisionCall = api.requests.find((r) => r.url === '/api/desktop/actions/action-1/decision');
    expect(decisionCall?.body).toEqual({ decision: 'approve', reason: 'looks safe' });
  });

  it('masks typed text, rejects an action and never exposes the value in history', async () => {
    const api = mockDesktopApi();
    render(<DesktopPage />);
    await screen.findByText('Fixture Window');
    await userEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    await screen.findByText(/Controls in Fixture Window/);
    await userEvent.click(screen.getByRole('button', { name: 'Select Field as target' }));
    expect(screen.getByLabelText('Action')).toHaveValue('set_text');
    await userEvent.selectOptions(screen.getByLabelText('Action'), 'set_text');
    const secret = 'private typed value';
    await userEvent.type(screen.getByLabelText('Text to type'), secret);
    await userEvent.click(screen.getByRole('button', { name: 'Dry run' }));
    const preview = await screen.findByLabelText('Dry-run preview');
    expect(preview).toHaveTextContent(`Text length: ${secret.length} character(s).`);
    expect(preview.textContent).not.toContain(secret);
    const dryCall = api.requests.find((r) => r.url === '/api/desktop/dry-run');
    expect((dryCall?.body as Record<string, unknown>).text).toBe(secret);

    await userEvent.click(screen.getByRole('button', { name: 'Request approval' }));
    const card = await screen.findByLabelText(/Desktop action set_text action-1/);
    expect(card).toHaveTextContent(`Masked typed text: ${secret.length} character(s) (not shown)`);
    expect(card.textContent).not.toContain(secret);

    await userEvent.click(within(card).getByRole('button', { name: 'Reject' }));
    await waitFor(() => expect(within(card).getByText('rejected')).toBeInTheDocument());
    expect(screen.getByText('Desktop action rejected. Nothing was executed.')).toBeInTheDocument();
    const decisionCall = api.requests.find((r) => r.url === '/api/desktop/actions/action-1/decision');
    expect(decisionCall?.body).toEqual({ decision: 'reject' });
  });

  it('shows the honest unavailable state when UI Automation is not usable', async () => {
    mockDesktopApi({
      capabilities: {
        ...desktopCapabilities,
        available: false,
        usable: false,
        detail: 'pywinauto is not installed; desktop automation is unavailable.',
        probe_window_count: 0,
      },
    });
    render(<DesktopPage />);
    expect(
      await screen.findByText(/Desktop automation cannot run here: pywinauto is not installed/i),
    ).toBeInTheDocument();
    expect(screen.getByText('Unavailable')).toBeInTheDocument();
    expect(screen.queryByRole('table', { name: 'Desktop windows' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Dry run' })).not.toBeInTheDocument();
  });

  it('reports a changed window on approval and refreshes the failed action', async () => {
    mockDesktopApi({ failDecision: true });
    render(<DesktopPage />);
    await screen.findByText('Fixture Window');
    await userEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    await screen.findByText(/Controls in Fixture Window/);
    await userEvent.click(screen.getByRole('button', { name: 'Select Run Fixture as target' }));
    await userEvent.click(screen.getByRole('button', { name: 'Dry run' }));
    await screen.findByLabelText('Dry-run preview');
    await userEvent.click(screen.getByRole('button', { name: 'Request approval' }));
    const card = await screen.findByLabelText(/Desktop action invoke action-1/);
    await userEvent.click(within(card).getByRole('button', { name: 'Approve' }));
    expect(
      await screen.findByRole('alert'),
    ).toHaveTextContent(/The target window changed after approval; no action was executed/i);
    await waitFor(() => expect(within(card).getByText('failed')).toBeInTheDocument());
    expect(within(card).getByText(/window_changed/)).toBeInTheDocument();
  });

  it('clears dry-run busy state when inputs change while a dry-run is in flight', async () => {
    const api = mockDesktopApi({ deferDryRun: true });
    render(<DesktopPage />);
    await screen.findByText('Fixture Window');
    await userEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    await screen.findByText(/Controls in Fixture Window/);
    await userEvent.click(screen.getByRole('button', { name: 'Select Run Fixture as target' }));

    await userEvent.click(screen.getByRole('button', { name: 'Dry run' }));
    expect(screen.getByRole('button', { name: 'Running dry-run...' })).toBeDisabled();

    // Changing an input invalidates the in-flight preview; its late response must be ignored
    // without leaving the page stuck in the busy state.
    const nameInput = screen.getByLabelText('Name');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, 'Changed');
    api.releaseDryRun();

    await waitFor(() => expect(screen.getByRole('button', { name: 'Dry run' })).toBeEnabled());
    expect(screen.queryByLabelText('Dry-run preview')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Request approval' })).toBeDisabled();
  });

  it('computes the selector index using the effective selector fields for duplicate controls', async () => {
    const duplicateInspection: DesktopInspectResponse = {
      ...INSPECTION,
      element_count: INSPECTION.elements.length + 1,
      elements: [
        ...INSPECTION.elements,
        {
          path: '3',
          depth: 1,
          control_type: 'Button',
          name: 'Run',
          automation_id: '',
          class_name: 'Button',
          enabled: true,
          visible: true,
          rect: { left: 1, top: 100, right: 100, bottom: 120 },
          is_password: false,
          supports: { invoke: true, set_text: false },
          fingerprint: {
            path: '3',
            control_type: 'Button',
            name: 'Run',
            automation_id: '',
            class_name: 'Button',
          },
        },
        {
          path: '4',
          depth: 1,
          control_type: 'Button',
          name: '',
          automation_id: '',
          class_name: 'Button',
          enabled: true,
          visible: true,
          rect: { left: 1, top: 130, right: 100, bottom: 150 },
          is_password: false,
          supports: { invoke: true, set_text: false },
          fingerprint: {
            path: '4',
            control_type: 'Button',
            name: '',
            automation_id: '',
            class_name: 'Button',
          },
        },
      ],
    };
    const api = mockDesktopApi({ inspection: duplicateInspection });
    render(<DesktopPage />);
    await screen.findByText('Fixture Window');
    await userEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    await screen.findByText(/Controls in Fixture Window/);

    // The selected later Button has no name, so the submitted selector omits name and all
    // three Buttons match (control_type=Button, class_name=Button) -> the selected one is index 2.
    await userEvent.click(screen.getByRole('button', { name: 'Select Button as target' }));
    await userEvent.click(screen.getByRole('button', { name: 'Dry run' }));
    await screen.findByLabelText('Dry-run preview');
    const dryCall = api.requests.find((r) => r.url === '/api/desktop/dry-run');
    expect(dryCall?.body).toEqual({
      action: 'invoke',
      window_handle: 501,
      target: {
        control_type: 'Button',
        class_name: 'Button',
        index: 2,
      },
    });
  });
});
