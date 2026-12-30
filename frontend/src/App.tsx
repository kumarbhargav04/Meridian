import { useCallback, useEffect, useState } from 'react';
import { Icon } from './components/Icons';
import { PlannedPage } from './components/PlannedPage';
import { DashboardPage } from './pages/DashboardPage';
import { HealthPage } from './pages/HealthPage';
import { HistoryPage } from './pages/HistoryPage';
import { LiveBrowserPage } from './pages/LiveBrowserPage';
import { NewTaskPage } from './pages/NewTaskPage';
import { SettingsPage } from './pages/SettingsPage';

export interface Section {
  id: string;
  label: string;
  icon: string;
  group: 'workspace' | 'extend' | 'system';
}

export const sections: Section[] = [
  { id: 'dashboard', label: 'Dashboard', icon: 'dashboard', group: 'workspace' },
  { id: 'new-task', label: 'New Task', icon: 'task', group: 'workspace' },
  { id: 'live-browser', label: 'Live Browser', icon: 'browser', group: 'workspace' },
  { id: 'results', label: 'Research Results', icon: 'results', group: 'workspace' },
  { id: 'evidence', label: 'Evidence Viewer', icon: 'evidence', group: 'workspace' },
  { id: 'history', label: 'Task History', icon: 'history', group: 'workspace' },
  { id: 'voice', label: 'Voice Assistant', icon: 'voice', group: 'extend' },
  { id: 'settings', label: 'Settings', icon: 'settings', group: 'system' },
  { id: 'health', label: 'System Health', icon: 'health', group: 'system' },
];

const groupLabels: Record<Section['group'], string> = {
  workspace: 'Workspace',
  extend: 'Assist',
  system: 'System',
};

const plannedContent: Record<
  string,
  { title: string; phase: string; summary: string; deliverables: string[] }
> = {
  results: {
    title: 'Research Results',
    phase: 'Phase 6',
    summary:
      'Structured, task-specific results with verification badges will appear once extraction and the evidence engine are implemented in Phase 6.',
    deliverables: [
      'Dynamic columns generated for the requested task',
      'Verification status per claim: Verified, Partially Verified, Conflicting Evidence, Unverified, Source Unavailable, Extraction Failed',
      'Export actions (Excel, CSV, JSON, document) from Phase 8',
    ],
  },
  evidence: {
    title: 'Evidence Viewer',
    phase: 'Phase 6',
    summary:
      'Every important claim will link to its source URL, supporting text, retrieval timestamp, extraction method and verification checks.',
    deliverables: [
      'Claim-to-evidence association view',
      'Cross-source comparison and contradiction details',
      'Freshness, availability and extraction quality checks',
    ],
  },
  voice: {
    title: 'Voice Assistant',
    phase: 'Phase 7',
    summary:
      'English, Telugu and Tenglish voice input with push-to-talk and live streaming will be added in Phase 7, using the same task and approval system as typed commands.',
    deliverables: [
      'Push-to-Talk and Live Streaming modes',
      'Live transcript, listening status and interruption controls',
      'Speech-to-text and text-to-speech with local processing by default',
    ],
  },
};

function initialSection(): string {
  const hash = window.location.hash.replace('#', '');
  return sections.some((s) => s.id === hash) ? hash : 'dashboard';
}

export function App() {
  const [active, setActive] = useState<string>(initialSection);

  useEffect(() => {
    const onHashChange = () => setActive(initialSection());
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const navigate = useCallback((id: string) => {
    window.location.hash = id;
    setActive(id);
  }, []);

  const renderPage = () => {
    if (active === 'dashboard') return <DashboardPage onNavigate={navigate} />;
    if (active === 'new-task') return <NewTaskPage onNavigate={navigate} />;
    if (active === 'live-browser') return <LiveBrowserPage onNavigate={navigate} />;
    if (active === 'history') return <HistoryPage onNavigate={navigate} />;
    if (active === 'health') return <HealthPage />;
    if (active === 'settings') return <SettingsPage />;
    const planned = plannedContent[active];
    if (planned) {
      return (
        <PlannedPage
          title={planned.title}
          phase={planned.phase}
          summary={planned.summary}
          deliverables={planned.deliverables}
        />
      );
    }
    return <DashboardPage onNavigate={navigate} />;
  };

  const groups: Section['group'][] = ['workspace', 'extend', 'system'];

  return (
    <div className="app-shell">
      <aside className="sidebar" aria-label="Primary navigation">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true">
            M
          </div>
          <div>
            <div className="brand-name">Meridian</div>
            <div className="brand-sub">Research Workbench</div>
          </div>
        </div>

        <nav className="nav">
          {groups.map((group) => (
            <div key={group} className="nav-group">
              <div className="nav-group-label">{groupLabels[group]}</div>
              {sections
                .filter((section) => section.group === group)
                .map((section) => (
                  <button
                    key={section.id}
                    type="button"
                    className={`nav-item ${active === section.id ? 'nav-item-active' : ''}`}
                    aria-current={active === section.id ? 'page' : undefined}
                    onClick={() => navigate(section.id)}
                  >
                    <Icon name={section.icon} />
                    <span>{section.label}</span>
                  </button>
                ))}
            </div>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="footer-badge">Phase 4 · Browser Interaction</div>
          <div className="footer-note">Local-only · v0.1.0</div>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="topbar-title">{sections.find((s) => s.id === active)?.label ?? 'Meridian'}</div>
          <div className="topbar-meta">
            <span className="dot" aria-hidden="true" />
            Local workspace
          </div>
        </header>
        <main className="content">{renderPage()}</main>
      </div>
    </div>
  );
}
