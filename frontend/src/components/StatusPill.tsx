export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'neutral';

interface StatusPillProps {
  tone: Tone;
  children: React.ReactNode;
}

export function StatusPill({ tone, children }: StatusPillProps) {
  return <span className={`pill pill-${tone}`}>{children}</span>;
}

export function toneForStatus(status: string | undefined): Tone {
  switch ((status ?? '').toLowerCase()) {
    case 'ok':
    case 'configured':
    case 'detected':
      return 'ok';
    case 'disabled':
    case 'not_configured':
    case 'not_started':
      return 'warn';
    case 'unavailable':
    case 'error':
    case 'not_found':
      return 'bad';
    default:
      return 'neutral';
  }
}

export function humanizeStatus(status: string | undefined): string {
  if (!status) return 'unknown';
  return status.replace(/_/g, ' ');
}
