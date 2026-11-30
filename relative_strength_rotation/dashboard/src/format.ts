const TZ = 'America/Chicago';

export const fmtUsd = (v: number | null | undefined, decimals = 2): string =>
  v == null ? '—' : (v < 0 ? '-$' : '$') +
    Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals });

/** Signed dollars for P&L-style figures: +$1.23 / -$1.23 */
export const fmtSignedUsd = (v: number): string => (v >= 0 ? '+' : '-') + '$' + Math.abs(v).toFixed(2);

/** Takes a fraction (0.0123 -> +1.23%). */
export const fmtPct = (v: number | null | undefined, decimals = 2): string =>
  v == null || Number.isNaN(v) ? '—' : (v >= 0 ? '+' : '') + (v * 100).toFixed(decimals) + '%';

export const fmtDateTime = (iso: string): string =>
  new Date(iso).toLocaleString('en-US', { timeZone: TZ, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

export const fmtDate = (iso: string): string =>
  new Date(iso).toLocaleDateString('en-US', { timeZone: TZ, month: 'long', day: 'numeric', year: 'numeric' });

export const fmtSnapshotTime = (iso: string): string =>
  new Date(iso).toLocaleString('en-US', { timeZone: TZ, dateStyle: 'medium', timeStyle: 'short' });
