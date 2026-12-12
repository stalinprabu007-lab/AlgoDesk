import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildCalendarStrategyOptions,
  buildPnlCalendarMonth,
  formatMonthLabel,
  listAvailablePnlMonths,
  paginateItems,
  shiftMonthKey,
} from './pnlCalendar';

test('paginateItems slices cleanly, clamps page bounds, and computes display offsets', () => {
  const rows = Array.from({ length: 23 }, (_, i) => i + 1);
  const p1 = paginateItems(rows, 1, 10);
  assert.equal(p1.page, 1);
  assert.equal(p1.totalPages, 3);
  assert.equal(p1.startDisplay, 1);
  assert.equal(p1.endDisplay, 10);
  assert.deepEqual(p1.items, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);

  const p3 = paginateItems(rows, 99, 10);
  assert.equal(p3.page, 3);
  assert.equal(p3.startDisplay, 21);
  assert.equal(p3.endDisplay, 23);
  assert.deepEqual(p3.items, [21, 22, 23]);

  const empty = paginateItems([], 2, 10);
  assert.equal(empty.page, 1);
  assert.equal(empty.totalPages, 1);
  assert.equal(empty.startDisplay, 0);
  assert.equal(empty.endDisplay, 0);
});

test('buildPnlCalendarMonth aggregates daily P&L, green/red days, and Mon-Sun grid padding', () => {
  const cal = buildPnlCalendarMonth('2026-12', [
    { session_date: '2026-12-08', status: 'CLOSED', pnl: 2150 },
    { session_date: '2026-12-08', status: 'CLOSED', pnl: -450 },
    { session_date: '2026-12-10', status: 'CLOSED', pnl: -1200 },
    { session_date: '2026-11-30', status: 'CLOSED', pnl: 5000 },
  ]);

  // Dec 1, 2026 is Tuesday -> Monday is 1 leading empty cell
  assert.equal(cal.leadingEmpty, 1);
  assert.equal(cal.days.length, 31);
  assert.equal((cal.leadingEmpty + cal.days.length + cal.trailingEmpty) % 7, 0);
  assert.equal(cal.monthPnl, 500);
  assert.equal(cal.tradingDays, 2);
  assert.equal(cal.greenDays, 1);
  assert.equal(cal.redDays, 1);
  assert.equal(cal.totalTrades, 3);

  const dec08 = cal.days.find((d) => d.date === '2026-12-08')!;
  assert.equal(dec08.pnl, 1700);
  assert.equal(dec08.trades, 2);
  assert.equal(dec08.wins, 1);
  assert.equal(dec08.losses, 1);
});

test('month navigation and available month listing work across year boundaries', () => {
  assert.equal(shiftMonthKey('2026-01', -1), '2025-12');
  assert.equal(shiftMonthKey('2026-12', 1), '2027-01');
  assert.equal(formatMonthLabel('2026-12'), 'December 2026');

  const months = listAvailablePnlMonths(
    [{ session_date: '2026-11-15' }, { session_date: '2026-12-08' }],
    '2026-12-11'
  );
  assert.deepEqual(months, ['2026-12', '2026-11']);
});

test('buildCalendarStrategyOptions includes all active strategies plus manual positions without duplicates', () => {
  const options = buildCalendarStrategyOptions(
    [
      { slug: 'orb_30m', name: 'ORB_30M', index_symbol: 'NIFTY', total_trades: 3, net_pnl: 1850 },
      { slug: 'pdl', name: 'PDL', index_symbol: 'NIFTY', total_trades: 0, net_pnl: 0 },
    ],
    [
      { strategy_slug: 'orb_30m', strategy_name: 'ORB_30M', index_symbol: 'NIFTY', pnl: 1850 },
      { strategy_slug: 'manual', strategy_name: 'Manual Order', index_symbol: 'SENSEX', pnl: -420 },
    ]
  );

  assert.equal(options.length, 3);
  assert.deepEqual(
    options.map((o) => ({ slug: o.slug, tradeCount: o.tradeCount, netPnl: o.netPnl })),
    [
      { slug: 'orb_30m', tradeCount: 3, netPnl: 1850 },
      { slug: 'pdl', tradeCount: 0, netPnl: 0 },
      { slug: 'manual', tradeCount: 1, netPnl: -420 },
    ]
  );
});

