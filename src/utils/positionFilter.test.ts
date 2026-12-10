import test from 'node:test';
import assert from 'node:assert/strict';
import { filterCurrentDayPositions, filterPnlPositions } from './positionFilter';

const SAMPLE_POSITIONS = [
  { id: 1, session_date: '2026-12-10', strategy_slug: 'orb_30m', status: 'OPEN' },
  { id: 2, session_date: '2026-12-10', strategy_slug: 'nifty_breakout_bot', status: 'CLOSED' },
  { id: 3, session_date: '2026-12-09', strategy_slug: 'renko_3_10_block_size', status: 'CLOSED' },
  { id: 4, session_date: '2026-12-08', strategy_slug: 'renko_atr_5m', status: 'CLOSED' },
];

test('filterCurrentDayPositions keeps only positions for the current session_date', () => {
  const todayOnly = filterCurrentDayPositions(SAMPLE_POSITIONS, '2026-12-10');
  assert.deepEqual(
    todayOnly.map((p) => p.id),
    [1, 2]
  );
  assert.deepEqual(filterCurrentDayPositions(SAMPLE_POSITIONS, '2026-12-11'), []);
});

test('filterPnlPositions scopes ALL, PAST, and TODAY positions accurately', () => {
  assert.deepEqual(
    filterPnlPositions(SAMPLE_POSITIONS, 'ALL', '2026-12-10').map((p) => p.id),
    [1, 2, 3, 4]
  );
  assert.deepEqual(
    filterPnlPositions(SAMPLE_POSITIONS, 'PAST', '2026-12-10').map((p) => p.id),
    [3, 4]
  );
  assert.deepEqual(
    filterPnlPositions(SAMPLE_POSITIONS, 'TODAY', '2026-12-10').map((p) => p.id),
    [1, 2]
  );
});
