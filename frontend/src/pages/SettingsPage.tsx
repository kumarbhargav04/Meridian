import { useCallback, useEffect, useState } from 'react';
import { api, type SettingsResponse } from '../api/client';
import { StatusPill } from '../components/StatusPill';

export function SettingsPage() {
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setSettings(await api.getSettings());
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load settings');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleStealth = async () => {
    if (!settings || saving) return;
    const next = !settings.browser.stealth_compatibility_mode;
    setSaving(true);
    setSaveError(null);
    try {
      const updated = await api.updateBrowserSettings(next);
      setSettings({ ...settings, browser: updated.browser });
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : 'Could not save setting');
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="page" aria-labelledby="settings-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Configuration</p>
          <h1 id="settings-title">Settings</h1>
          <p className="page-subtitle">
            Preferences are stored in the local database. Secrets are read from the server environment
            and are never shown in the interface.
          </p>
        </div>
      </header>

      {error && (
        <div className="alert alert-error" role="alert">
          <strong>Could not load settings.</strong> {error}
        </div>
      )}
      {loading && !settings && !error && <div className="card">Loading settings…</div>}

      {settings && (
        <div className="settings-stack">
          <article className="card">
            <div className="card-title-row">
              <div>
                <h2>Browser Settings</h2>
                <p className="muted">Controls how browser sessions are launched (Rust engine).</p>
              </div>
            </div>

            <div className="setting-row">
              <div>
                <label htmlFor="stealth-toggle" className="setting-label">
                  Stealth Compatibility Mode
                </label>
                <p className="muted setting-help">
                  Off by default. When enabled, browser sessions use the approved Obscura stealth-build
                  compatibility configuration and the selected mode is logged for every session. It is
                  never used to bypass Cloudflare, CAPTCHA, bot detection, rate limits or website access
                  controls — challenges always pause for manual user intervention.
                </p>
              </div>
              <button
                id="stealth-toggle"
                type="button"
                role="switch"
                aria-checked={settings.browser.stealth_compatibility_mode}
                aria-label="Stealth Compatibility Mode"
                className={`switch ${settings.browser.stealth_compatibility_mode ? 'switch-on' : ''}`}
                onClick={() => void toggleStealth()}
                disabled={saving}
              >
                <span className="switch-knob" />
              </button>
            </div>
            <p className="setting-state">
              Current status:{' '}
              <strong>{settings.browser.stealth_compatibility_mode ? 'Enabled' : 'Disabled (default)'}</strong>
              {saving ? ' · saving…' : ''}
            </p>
            {saveError && (
              <div className="alert alert-error" role="alert">
                {saveError}
              </div>
            )}

            <div className="setting-row setting-row-static">
              <div>
                <span className="setting-label">Default browser engine</span>
                <p className="muted setting-help">
                  Standard Chromium controlled through CDP. Obscura is evaluated in Phase 2.
                </p>
              </div>
              <span className="pill pill-info">{settings.browser.default_engine}</span>
            </div>
          </article>

          <article className="card">
            <h2>AI Model</h2>
            <div className="detail-list">
              <div>
                <dt>Status</dt>
                <dd>
                  <StatusPill tone={settings.ai.configured ? 'ok' : 'warn'}>
                    {settings.ai.configured ? 'API key configured' : 'API key not configured'}
                  </StatusPill>
                </dd>
              </div>
              <div>
                <dt>Provider</dt>
                <dd>NVIDIA NIM (OpenAI-compatible)</dd>
              </div>
              <div>
                <dt>Model</dt>
                <dd className="mono">{settings.ai.model}</dd>
              </div>
              <div>
                <dt>Base URL</dt>
                <dd className="mono">{settings.ai.base_url}</dd>
              </div>
              <div>
                <dt>Fallback models</dt>
                <dd>
                  {settings.ai.fallback_models.length > 0
                    ? settings.ai.fallback_models.join(', ')
                    : 'none configured (no silent switching)'}
                </dd>
              </div>
              <div>
                <dt>Timeout</dt>
                <dd>{settings.ai.timeout_seconds}s</dd>
              </div>
            </div>
            <p className="muted small-note">
              The API key lives only in the backend environment (NVIDIA_API_KEY in .env). It is never
              sent to this interface or written to logs. Live model calls are enabled in Phase 3.
            </p>
          </article>

          <article className="card">
            <h2>Server</h2>
            <div className="detail-list">
              <div>
                <dt>Version</dt>
                <dd>{settings.server.version}</dd>
              </div>
              <div>
                <dt>Environment</dt>
                <dd>{settings.server.environment}</dd>
              </div>
            </div>
          </article>
        </div>
      )}
    </section>
  );
}
