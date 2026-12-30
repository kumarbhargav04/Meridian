import { useEffect, useState } from 'react';
import { api, type HealthResponse } from '../api/client';
import { StatusPill, toneForStatus } from '../components/StatusPill';

const phaseRoadmap = [
  { phase: 'Phase 1', name: 'Application foundation', state: 'Complete' },
  { phase: 'Phase 2', name: 'Rust browser engine', state: 'Complete' },
  { phase: 'Phase 3', name: 'Python intelligence layer', state: 'Complete' },
  { phase: 'Phase 4', name: 'Browser interaction', state: 'Complete' },
  { phase: 'Phase 5', name: 'Multi-website research', state: 'Planned' },
  { phase: 'Phase 6', name: 'Extraction & verification', state: 'Planned' },
  { phase: 'Phase 7', name: 'Voice assistant', state: 'Planned' },
  { phase: 'Phase 8', name: 'Desktop automation & exports', state: 'Planned' },
  { phase: 'Phase 9', name: 'End-to-end testing & hardening', state: 'Planned' },
  { phase: 'Phase 10', name: 'Final release', state: 'Planned' },
];

interface DashboardPageProps {
  onNavigate: (section: string) => void;
}

export function DashboardPage({ onNavigate }: DashboardPageProps) {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    api
      .getHealth()
      .then((data) => {
        if (active) setHealth(data);
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : 'Backend unreachable');
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <section className="page" aria-labelledby="dashboard-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Overview</p>
          <h1 id="dashboard-title">Command overview</h1>
          <p className="page-subtitle">
            Meridian plans research tasks, drives a real browser, and attaches evidence to every
            important claim. Nothing on this screen is simulated.
          </p>
        </div>
      </header>

      <div className="card-grid dashboard-grid">
        <article className="card">
          <div className="card-title-row">
            <h2>System snapshot</h2>
            {health && (
              <StatusPill tone={health.status === 'ok' ? 'ok' : 'warn'}>
                {health.status === 'ok' ? 'Operational' : 'Degraded'}
              </StatusPill>
            )}
          </div>
          {error && (
            <div className="alert alert-error" role="alert">
              {error}
            </div>
          )}
          {!health && !error && <p className="muted">Checking services…</p>}
          {health && (
            <ul className="snapshot-list">
              <li>
                <span>Python backend</span>
                <StatusPill tone={toneForStatus(health.services.python.status)}>
                  {health.services.python.version}
                </StatusPill>
              </li>
              <li>
                <span>Database</span>
                <StatusPill tone={toneForStatus(health.services.database.status)}>
                  {health.services.database.dialect}
                </StatusPill>
              </li>
              <li>
                <span>Rust engine</span>
                <StatusPill tone={toneForStatus(health.services.engine.status)}>
                  {health.services.engine.status === 'ok'
                    ? `v${health.services.engine.version}`
                    : health.services.engine.status}
                </StatusPill>
              </li>
              <li>
                <span>NVIDIA NIM</span>
                <StatusPill tone={toneForStatus(health.services.nvidia_nim.status)}>
                  {health.services.nvidia_nim.status === 'configured' ? 'configured' : 'not configured'}
                </StatusPill>
              </li>
            </ul>
          )}
          <button type="button" className="btn btn-secondary" onClick={() => onNavigate('health')}>
            Open System Health
          </button>
        </article>

        <article className="card">
          <h2>Start a task</h2>
          <p className="muted">
            Create a task, control its lifecycle, review persisted execution events and approve or reject
            consequential browser actions. The Live Browser page shows real screenshots and lets you
            navigate and interact with the Chromium session.
          </p>
          <div className="button-row">
            <button type="button" className="btn btn-primary" onClick={() => onNavigate('new-task')}>
              Create a new task
            </button>
            <button type="button" className="btn btn-secondary" onClick={() => onNavigate('live-browser')}>
              Open Live Browser
            </button>
            <button type="button" className="btn btn-secondary" onClick={() => onNavigate('settings')}>
              Browser settings
            </button>
          </div>
        </article>

        <article className="card roadmap-card">
          <h2>Delivery roadmap</h2>
          <p className="muted">One phase per day; each phase starts only after the previous gate passes.</p>
          <ol className="roadmap-list">
            {phaseRoadmap.map((item) => (
              <li key={item.phase} className={item.state === 'Complete' ? 'roadmap-done' : ''}>
                <span className="roadmap-phase">{item.phase}</span>
                <span className="roadmap-name">{item.name}</span>
                <span className={`roadmap-state ${item.state === 'Complete' ? 'is-done' : ''}`}>
                  {item.state}
                </span>
              </li>
            ))}
          </ol>
        </article>
      </div>
    </section>
  );
}
