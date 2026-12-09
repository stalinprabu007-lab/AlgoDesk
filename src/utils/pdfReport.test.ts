import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildEquityDiagramGeometry,
  buildStrategyDetailsSummary,
  formatPdfINR,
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

test('buildStrategyDetailsSummary produces complete ASCII strategy details for Playbook 5M, ORB_30M, and Renko', () => {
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
    sl_pts: 0,
    strike_mode: 'ITM1_915',
  });
  assert.match(orb30.rows[2].value, /Target \+30 pts \| SL Breakout Candle Low \| Trail @\+24->Peak-12/);

  const renko = buildStrategyDetailsSummary({
    slug: 'renko_atr_5m',
    name: 'Renko_ATR_5M',
    index_symbol: 'NIFTY',
    timeframe: '5m',
    lots: 2,
    target_pts: 0,
    sl_pts: 0,
  });
  assert.match(renko.rows[2].value, /ATR\(14\) \| 3G -> 4th Green Entry \| Exit on 1st Red block close/);
  assert.match(renko.descriptionText, /continuous green blocks/);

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
