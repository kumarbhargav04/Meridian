import { useCallback, useEffect, useState } from 'react';
import { api, type HealthResponse } from '../api/client';
import { StatusPill, humanizeStatus, toneForStatus } from '../components/StatusPill';

function DetailRows({ rows }: { rows: Array<[string, React.ReactNode]> }) {
  return (
    <dl className="detail-list">
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function HealthPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getHealth();
      setHealth(data);
      setError(null);
    } catch (err) {
      setHealth(null);
      setError(err instanceof Error ? err.message : 'Unable to load health status');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="page" aria-labelledby="health-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Diagnostics</p>
          <h1 id="health-title">System Health</h1>
          <p className="page-subtitle">
            Live checks of the Python backend, database, Rust engine and configured AI services.
          </p>
        </div>
        <div className="header-actions">
          {health && (
            <StatusPill tone={health.status === 'ok' ? 'ok' : 'warn'}>
              {health.status === 'ok' ? 'All systems ok' : 'Degraded'}
            </StatusPill>
          )}
          <button type="button" className="btn btn-secondary" onClick={() => void load()} disabled={loading}>
            {loading ? 'Checking…' : 'Refresh'}
          </button>
        </div>
      </header>

      {error && (
        <div className="alert alert-error" role="alert">
          <strong>Health check failed.</strong> {error}
        </div>
      )}

      {loading && !health && !error && <div className="card">Running live health checks…</div>}

      {health && (
        <>
          <p className="meta-line">
            Checked {new Date(health.checked_at).toLocaleString()} · {health.service} v{health.version} ·{' '}
            {health.environment} environment
          </p>
          <div className="card-grid health-grid">
            <article className="card service-card" aria-label="Python backend">
              <div className="service-head">
                <h2>Python backend</h2>
                <StatusPill tone={toneForStatus(health.services.python.status)}>
                  {humanizeStatus(health.services.python.status)}
                </StatusPill>
              </div>
              <DetailRows
                rows={[
                  ['Python', health.services.python.version ?? 'unknown'],
                  ['Platform', health.services.python.platform ?? 'unknown'],
                ]}
              />
            </article>

            <article className="card service-card" aria-label="Database">
              <div className="service-head">
                <h2>Database</h2>
                <StatusPill tone={toneForStatus(health.services.database.status)}>
                  {humanizeStatus(health.services.database.status)}
                </StatusPill>
              </div>
              <DetailRows
                rows={[
                  ['Engine', health.services.database.dialect ?? 'unknown'],
                  ['Query', health.services.database.status === 'ok' ? 'SELECT 1 succeeded' : 'failed'],
                  ...(health.services.database.detail
                    ? [['Detail', health.services.database.detail] as [string, string]]
                    : []),
                ]}
              />
            </article>

            <article className="card service-card" aria-label="Rust browser engine">
              <div className="service-head">
                <h2>Rust engine</h2>
                <StatusPill tone={toneForStatus(health.services.engine.status)}>
                  {humanizeStatus(health.services.engine.status)}
                </StatusPill>
              </div>
              <DetailRows
                rows={
                  health.services.engine.status === 'ok'
                    ? [
                        ['Service', health.services.engine.service ?? 'meridian-engine'],
                        ['Version', health.services.engine.version ?? 'unknown'],
                        ['Address', health.services.engine.url ?? 'unknown'],
                        ['Uptime', `${health.services.engine.uptime_seconds ?? 0}s`],
                        ['PID', String(health.services.engine.pid ?? '—')],
                      ]
                    : [['Detail', health.services.engine.detail ?? 'engine is not reachable']]
                }
              />
            </article>

            <article className="card service-card" aria-label="NVIDIA NIM">
              <div className="service-head">
                <h2>NVIDIA NIM</h2>
                <StatusPill tone={toneForStatus(health.services.nvidia_nim.status)}>
                  {humanizeStatus(health.services.nvidia_nim.status)}
                </StatusPill>
              </div>
              <DetailRows
                rows={[
                  ['Model', health.services.nvidia_nim.model],
                  ['Base URL', health.services.nvidia_nim.base_url],
                  [
                    'Fallbacks',
                    health.services.nvidia_nim.fallback_models.length > 0
                      ? health.services.nvidia_nim.fallback_models.join(', ')
                      : 'none configured',
                  ],
                  [
                    'Note',
                    health.services.nvidia_nim.status === 'configured'
                      ? 'API key is present in the server environment (not displayed).'
                      : 'Set NVIDIA_API_KEY in .env to enable live model calls.',
                  ],
                ]}
              />
            </article>

            <article className="card service-card" aria-label="Installed browsers">
              <div className="service-head">
                <h2>Installed browsers</h2>
                <StatusPill tone="info">detected on disk</StatusPill>
              </div>
              <DetailRows
                rows={Object.entries(health.services.browsers.installed).map(([name, info]) => [
                  name === 'chrome' ? 'Google Chrome' : 'Microsoft Edge',
                  info.found ? (
                    <span key={name}>
                      found <span className="mono path-text">{info.path}</span>
                    </span>
                  ) : (
                    'not found'
                  ),
                ])}
              />
            </article>
          </div>
        </>
      )}
    </section>
  );
}
