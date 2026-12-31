import { StatusPill, type Tone } from './StatusPill';

export const VERIFICATION_STATUSES = [
  'verified',
  'partially_verified',
  'conflicting_evidence',
  'unverified',
  'source_unavailable',
  'extraction_failed',
] as const;

export const VERIFICATION_LABELS: Record<string, string> = {
  verified: 'Verified',
  partially_verified: 'Partially Verified',
  conflicting_evidence: 'Conflicting Evidence',
  unverified: 'Unverified',
  source_unavailable: 'Source Unavailable',
  extraction_failed: 'Extraction Failed',
};

export function verificationLabel(status: string | null | undefined): string {
  if (!status) return 'Unverified';
  return VERIFICATION_LABELS[status] ?? status.replace(/_/g, ' ');
}

export function verificationTone(status: string | null | undefined): Tone {
  switch (status) {
    case 'verified':
      return 'ok';
    case 'partially_verified':
      return 'warn';
    case 'conflicting_evidence':
    case 'source_unavailable':
    case 'extraction_failed':
      return 'bad';
    case 'unverified':
      return 'warn';
    default:
      return 'neutral';
  }
}

export function VerificationPill({ status }: { status: string | null | undefined }) {
  return <StatusPill tone={verificationTone(status)}>{verificationLabel(status)}</StatusPill>;
}

export function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (Array.isArray(value)) {
    return value.length === 0 ? '—' : value.map((item) => formatValue(item)).join(', ');
  }
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

export function countByStatus(counts: Record<string, number> | undefined): Record<string, number> {
  const out: Record<string, number> = {};
  for (const status of VERIFICATION_STATUSES) out[status] = Number(counts?.[status] ?? 0);
  return out;
}
