import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildEquityDiagramGeometry,
  buildOrb30mComparisonPdfDoc,
  buildStrategyDetailsSummary,
  formatPdfINR,
  ORB30M_COMPARISON_DATA,
  sanitizePdfText,
} from './pdfReport';

test('formatPdfINR formats ASCII Rupee amounts cleanly without Unicode font issues', () => {
  assert.equal(formatPdfINR(2500, true), '+Rs. 2,500');
  assert.equal(formatPdfINR(-1395, true), '-Rs. 1,395');
  assert.equal(formatPdfINR(0, true), 'Rs. 0');
  assert.equal(formatPdfINR(105.5, false, true), 'Rs. 105.50');
});

test('sanitizePdfText replaces Rupee, arrows, dots, and comparison symbols with Helvetica-safe ASCII', () => {
  assert.equal(
    sanitizePdfText('5m · ₹2,600 cap · ≥ 09:45 – 15:10 → Exit · Δ15'),
    '5m | Rs. 2,600 cap | >= 09:45 - 15:10 -> Exit | D15'
  );
});

test('buildStrategyDetailsSummary produces complete ASCII strategy details for Playbook 5M, ORB_30M, and Breakout Bot', () => {
  const pb = buildStrategyDetailsSummary({
    slug: 'ema9_ema20_vwap_rsi_5m',
    name: 'EMA 9/20 + VWAP + RSI (5M)',
    filename: 'ema9_ema20_vwap_rsi_5m.py',
    description: 'EMA 9/20 + VWAP + RSI(14) > 55 pullback with ₹1,500 cap & 1.5R trail.',
    index_symbol: 'NIFTY',
    timeframe: '5m',
    mode: 'PAPER',
    apply_on: 'BOTH',
    strike_mode: 'ATM_915',
    lots: 1,
    target_pts: 0,
    sl_pts: 0,
    force_exit_time: '15:15',
    max_trades_per_day: 2,
    no_trade_start: '14:30',
    no_trade_end: '15:30',
    max_daily_loss: 1500,
  });
  assert.equal(pb.rows.length, 4);
  assert.match(pb.rows[0].value, /NIFTY \| 5M \| Both CE & PE \| ATM \(09:15 IST\) \| 1 lot\(s\) \(65 qty\)/);
  assert.match(pb.rows[1].value, /ema9_ema20_vwap_rsi_5m\.py \| Mode: PAPER/);
  assert.match(pb.rows[2].value, /Target 1\.5R \| SL Swing Low \| Trail \+1R/);
  assert.match(pb.rows[3].value, /Max 2\/day \| Daily Cap Rs\. 1,500 \| NTZ 14:30-15:30 \| Force Exit 15:15 IST/);
  assert.ok(!pb.descriptionText.includes('₹'));
  assert.match(pb.descriptionText, /Rs\. 1,500/);

  const orb30 = buildStrategyDetailsSummary({
    slug: 'orb_30m',
    name: 'ORB_30M',
    index_symbol: 'NIFTY',
    timeframe: '5m',
    lots: 2,
    target_pts: 30,
    sl_pts: 20,
    strike_mode: 'ITM1_915',
  });
  assert.match(orb30.rows[2].value, /Target \+30 pts \| SL Low or -20 pts \| Trail @\+26->Peak-12/);

  const spotOrb30 = buildStrategyDetailsSummary({
    slug: 'spot_orb_30m',
    name: 'Spot 30M ORB',
    index_symbol: 'NIFTY',
    timeframe: '5m',
    lots: 2,
    target_pts: 24,
    sl_pts: 10,
    strike_mode: 'ITM1_915',
    max_daily_loss: 2000,
  });
  assert.match(spotOrb30.rows[2].value, /Target \+24 pts \| SL -10 pts \| Trail @\+15->Peak-10/);
  assert.match(spotOrb30.rows[3].value, /Daily Cap Rs\. 2,000/);

  const breakout = buildStrategyDetailsSummary({
    slug: 'nifty_breakout_bot',
    name: 'NIFTY Breakout Bot',
    index_symbol: 'NIFTY',
    timeframe: '5m',
    lots: 2,
    target_pts: 20,
    sl_pts: 10,
    strike_mode: 'ITM1_930',
  });
  assert.match(breakout.rows[0].value, /NIFTY \| 5M \| Both CE & PE \| ITM1 \(09:30 IST\) \| 2 lot\(s\) \(130 qty\)/);
  assert.match(breakout.rows[2].value, /Target \+20 pts \| SL -10 pts/);

  const optPdh = buildStrategyDetailsSummary({
    slug: 'option_pdh_pdl_pullback',
    name: 'Option PDH+PDL+PULLBACK',
    filename: 'option_pdh_pdl_pullback.py',
    index_symbol: 'NIFTY',
    timeframe: '5m',
    mode: 'PAPER',
    apply_on: 'BOTH',
    strike_mode: 'ATM_915',
    lots: 1,
    target_pts: 0,
    sl_pts: 0,
    force_exit_time: '15:15',
    max_trades_per_day: 2,
    no_trade_start: '14:30',
    no_trade_end: '15:30',
    max_daily_loss: 1200,
  });
  assert.match(optPdh.rows[2].value, /Target 1:2R \| SL Swing Low \| Trail \+0\.80R Breakeven & Trail/);
  assert.match(optPdh.descriptionText, /PDL Support Bounce/);
});

test('buildEquityDiagramGeometry scales equity line and drawdown bars within plot bounds', () => {
  const geom = buildEquityDiagramGeometry(
    [
      { label: '2026-11-25', equity: 1500, drawdown: 0 },
      { label: '2026-11-26', equity: 200, drawdown: -1300 },
      { label: '2026-11-27', equity: 2600, drawdown: 0 },
    ],
    24,
    10,
    150,
    50
  );

  assert.equal(geom.equityCoords.length, 3);
  assert.equal(geom.drawdownBars.length, 1);
  assert.ok(geom.equityCoords[2].y < geom.equityCoords[1].y);
  assert.ok(geom.drawdownBars[0].h > 0);
  assert.ok(geom.zeroY >= 10 && geom.zeroY <= 60);
});

test('buildOrb30mComparisonPdfDoc creates a valid PDF with 3M and 1M SL comparison tables', () => {
  assert.equal(ORB30M_COMPARISON_DATA['3M'].length, 8);
  assert.equal(ORB30M_COMPARISON_DATA['1M'].length, 8);
  const winner3m = ORB30M_COMPARISON_DATA['3M'].find((r) => r.winner);
  assert.ok(winner3m && winner3m.netPnl === 41080);

  const doc = buildOrb30mComparisonPdfDoc();
  assert.equal(doc.getNumberOfPages(), 1);
  const buf = doc.output('arraybuffer');
  assert.ok(buf.byteLength > 10000);
});

