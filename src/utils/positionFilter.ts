export type PnlPositionScope = 'ALL' | 'PAST' | 'TODAY';

export function getIstDateString(now: Date = new Date()): string {
  return now.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
}

export function filterCurrentDayPositions<T extends { session_date?: string }>(
  positions: T[],
  sessionDate?: string
): T[] {
  const today = (sessionDate || '').trim() || getIstDateString();
  return positions.filter((p) => (p.session_date || '').trim() === today);
}

export function filterPnlPositions<T extends { session_date?: string }>(
  positions: T[],
  scope: PnlPositionScope,
  sessionDate?: string
): T[] {
  if (scope === 'ALL') return positions;
  const today = (sessionDate || '').trim() || getIstDateString();
  if (scope === 'TODAY') {
    return positions.filter((p) => (p.session_date || '').trim() === today);
  }
  return positions.filter((p) => (p.session_date || '').trim() !== today);
}
