import { useState } from 'react';
import { api, type Approval, type Task, type TaskEvent } from '../api/client';
import { StatusPill, type Tone } from './StatusPill';

export function toneForTaskStatus(status: string): Tone {
  switch (status) {
    case 'completed':
      return 'ok';
    case 'running':
    case 'queued':
      return 'info';
    case 'awaiting_approval':
    case 'needs_intervention':
    case 'paused':
      return 'warn';
    case 'failed':
    case 'cancelled':
      return 'bad';
    default:
      return 'neutral';
  }
}

export function taskStatusLabel(status: string): string {
  return status.replace(/_/g, ' ');
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString();
}

const TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled']);

export function isTerminalStatus(status: string): boolean {
  return TERMINAL_STATUSES.has(status);
}

interface ApprovalPanelProps {
  approval: Approval;
  onDecided: () => void;
}

export function ApprovalPanel({ approval, onDecided }: ApprovalPanelProps) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const decide = async (decision: 'approve' | 'reject') => {
    setBusy(true);
    setError(null);
    try {
      await api.decideApproval(approval.id, decision, reason.trim() || undefined);
      setReason('');
      onDecided();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not record decision');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="approval-box" role="region" aria-label="Pending approval">
      <div className="approval-head">
        <strong>Human approval required</strong>
        <StatusPill tone="warn">{approval.action_type.replace(/_/g, ' ')}</StatusPill>
      </div>
      <p className="approval-desc">{approval.description}</p>
      <p className="muted small-note">
        Risk level: <strong>{approval.risk_level}</strong>. Nothing runs until you approve it; rejecting
        permanently prevents this action from executing.
      </p>
      <label className="field-label" htmlFor={`approval-reason-${approval.id}`}>
        Decision note (optional)
      </label>
      <input
        id={`approval-reason-${approval.id}`}
        type="text"
        className="text-input"
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        placeholder="Why are you approving or rejecting?"
        maxLength={1000}
        disabled={busy}
      />
      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}
      <div className="button-row">
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => void decide('approve')}
          disabled={busy}
        >
          {busy ? 'Recording…' : 'Approve action'}
        </button>
        <button
          type="button"
          className="btn btn-danger"
          onClick={() => void decide('reject')}
          disabled={busy}
        >
          Reject action
        </button>
      </div>
    </div>
  );
}

export function TaskPicker({
  tasks,
  value,
  onChange,
  id = 'task-picker',
  disabled = false,
}: {
  tasks: Task[];
  value: string;
  onChange: (taskId: string) => void;
  id?: string;
  disabled?: boolean;
}) {
  return (
    <label className="inline-field" htmlFor={id}>
      <span className="field-label">Task</span>
      <select
        id={id}
        className="select-input"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
      >
        <option value="">Select a task…</option>
        {tasks.map((task) => (
          <option key={task.id} value={task.id}>
            {task.title} · {taskStatusLabel(task.status)}
          </option>
        ))}
      </select>
    </label>
  );
}

function summarizePayload(payload: Record<string, unknown>): string {
  const keys = Object.keys(payload).filter((key) => key !== 'request');
  if (keys.length === 0) return '';
  const parts = keys.slice(0, 4).map((key) => {
    const value = payload[key];
    if (value === null || value === undefined) return `${key}=—`;
    if (typeof value === 'object') return `${key}=${JSON.stringify(value).slice(0, 80)}`;
    return `${key}=${String(value).slice(0, 80)}`;
  });
  return parts.join(' · ');
}

export function EventList({ events }: { events: TaskEvent[] }) {
  if (events.length === 0) {
    return <p className="muted">No execution events yet.</p>;
  }
  return (
    <ol className="event-list" aria-label="Execution events">
      {[...events].reverse().map((event) => {
        const summary = summarizePayload(event.payload);
        return (
          <li key={event.id} className="event-row">
            <span className="event-seq">#{event.seq}</span>
            <span className="event-type">{event.type}</span>
            {event.phase && <span className="event-phase">{event.phase}</span>}
            <span className="event-time">{formatTime(event.created_at)}</span>
            {summary && <span className="event-summary mono">{summary}</span>}
          </li>
        );
      })}
    </ol>
  );
}
