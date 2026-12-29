interface PlannedPageProps {
  title: string;
  phase: string;
  summary: string;
  deliverables: string[];
}

/**
 * Honest "not built yet" page: states what is planned and in which phase.
 * No sample data, no simulated activity, no fake controls.
 */
export function PlannedPage({ title, phase, summary, deliverables }: PlannedPageProps) {
  return (
    <section className="page" aria-labelledby="planned-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Roadmap</p>
          <h1 id="planned-title">{title}</h1>
        </div>
        <span className="pill pill-warn">Planned · {phase}</span>
      </header>

      <div className="card planned-card">
        <h2>Not implemented yet</h2>
        <p>{summary}</p>
        <p className="muted">
          This page shows no placeholder data and no simulated progress. It becomes functional when
          its phase passes its acceptance gate.
        </p>
        <h3>What will be delivered</h3>
        <ul className="check-list">
          {deliverables.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}
