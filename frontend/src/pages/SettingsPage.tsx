import { useCallback, useEffect, useState } from 'react';
import { api, type SettingsResponse } from '../api/client';
import { StatusPill } from '../components/StatusPill';

export function SettingsPage() {
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [maxAgeDays, setMaxAgeDays] = useState('30');
  const [minConfidence, setMinConfidence] = useState('0.5');
  const [savingVerify, setSavingVerify] = useState(false);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [verifySaved, setVerifySaved] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getSettings();
      setSettings(data);
      if (data.verification) {
        setMaxAgeDays(String(data.verification.max_age_days));
        setMinConfidence(String(data.verification.min_confidence));
      }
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

  const saveVerification = async () => {
    if (!settings || savingVerify) return;
    const age = Number.parseInt(maxAgeDays, 10);
    const conf = Number.parseFloat(minConfidence);
    if (!Number.isFinite(age) || age < 1 || age > 3650) {
      setVerifyError('Freshness window must be an integer between 1 and 3650 days.');
      setVerifySaved(null);
      return;
    }
    if (!Number.isFinite(conf) || conf < 0 || conf > 1) {
      setVerifyError('Minimum confidence must be a number between 0.0 and 1.0.');
      setVerifySaved(null);
      return;
    }
    setSavingVerify(true);
    setVerifyError(null);
    setVerifySaved(null);
    try {
      const updated = await api.updateVerificationSettings({
        max_age_days: age,
        min_confidence: conf,
      });
      setSettings({ ...settings, verification: updated.verification });
      setMaxAgeDays(String(updated.verification.max_age_days));
      setMinConfidence(String(updated.verification.min_confidence));
      setVerifySaved('Saved.');
    } catch (err) {
      setVerifyError(err instanceof Error ? err.message : 'Could not save verification settings');
    } finally {
      setSavingVerify(false);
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

          {settings.verification && (
            <article className="card">
              <h2>Verification Thresholds</h2>
              <p className="muted">
                Deterministic verification gates applied when evaluating extracted claims. Lowering
                these never promotes a claim without verbatim evidence on a fetched page.
              </p>
              <div className="detail-list">
                <div>
                  <dt>
                    <label htmlFor="verify-max-age">Freshness window (days)</label>
                  </dt>
                  <dd>
                    <input
                      id="verify-max-age"
                      type="number"
                      min={1}
                      max={3650}
                      step={1}
                      value={maxAgeDays}
                      onChange={(e) => setMaxAgeDays(e.target.value)}
                      disabled={savingVerify}
                    />
                  </dd>
                </div>
                <div>
                  <dt>
                    <label htmlFor="verify-min-confidence">Minimum confidence (0–1)</label>
                  </dt>
                  <dd>
                    <input
                      id="verify-min-confidence"
                      type="number"
                      min={0}
                      max={1}
                      step={0.05}
                      value={minConfidence}
                      onChange={(e) => setMinConfidence(e.target.value)}
                      disabled={savingVerify}
                    />
                  </dd>
                </div>
              </div>
              <div className="setting-row setting-row-static">
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => void saveVerification()}
                  disabled={savingVerify}
                >
                  {savingVerify ? 'Saving…' : 'Save thresholds'}
                </button>
                {verifySaved && <span className="muted">{verifySaved}</span>}
              </div>
              {verifyError && (
                <div className="alert alert-error" role="alert">
                  {verifyError}
                </div>
              )}
            </article>
          )}

          {settings.research && (
            <article className="card">
              <h2>Research Adapters</h2>
              <p className="muted">
                Read-only adapter status (timeout {settings.research.http_timeout_seconds}s). Tokens
                live only in the backend environment (.env) and are never exposed here.
              </p>
              <div className="detail-list">
                {settings.research.adapters.map((adapter) => {
                  const tokenConfigured =
                    adapter.name === 'github'
                      ? settings.research?.github_configured
                      : adapter.name === 'x'
                        ? settings.research?.x_configured
                        : false;
                  const statusTone =
                    adapter.requires_token && !tokenConfigured ? 'warn' : 'ok';
                  const statusLabel = adapter.requires_token
                    ? tokenConfigured
                      ? 'Token configured'
                      : 'Token required'
                    : tokenConfigured
                      ? 'Ready (token set)'
                      : 'Public / ready';
                  return (
                    <div key={adapter.name}>
                      <dt>
                        <span className="mono">{adapter.name}</span>
                        <div className="muted small-note">{adapter.method}</div>
                      </dt>
                      <dd>
                        <StatusPill tone={statusTone}>{statusLabel}</StatusPill>
                        <div className="muted small-note">{adapter.access_constraints}</div>
                      </dd>
                    </div>
                  );
                })}
              </div>
            </article>
          )}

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
