import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatStrikeLabel,
  getCondorDelta,
  getItmDepth,
  getStrategyDisplayMeta,
  PLAYBOOK_5M_SLUGS,
  withCondorDelta,
  withItmDepth,
} from './strategyMeta';

test('getStrategyDisplayMeta identifies vwap_ema_pullback and its trailing breakeven rule', () => {
  const meta = getStrategyDisplayMeta({
    slug: 'vwap_ema_pullback',
    target_pts: 11,
    sl_pts: 12,
    index_symbol: 'NIFTY',
  });
  assert.equal(meta.isVwapEma, true);
  assert.equal(meta.isOrb30m, false);
  assert.equal(meta.isRenko, false);
  assert.equal(meta.isIronCondor, false);
  assert.equal(meta.trailingSlLabel, 'Trail BE+1.5 @+6.5');

  const sensexMeta = getStrategyDisplayMeta({
    slug: 'vwap_ema_pullback',
    target_pts: 25,
    sl_pts: 25,
    index_symbol: 'SENSEX',
  });
  assert.equal(sensexMeta.trailingSlLabel, 'Trail BE+3 @+14.8');
});

test('getStrategyDisplayMeta identifies orb_30m trailing SL proportional to target', () => {
  const meta = getStrategyDisplayMeta({
    slug: 'orb_30m',
    target_pts: 30,
    sl_pts: 0,
    index_symbol: 'NIFTY',
  });
  assert.equal(meta.isOrb30m, true);
  assert.equal(meta.isVwapEma, false);
  assert.equal(meta.trailingSlLabel, 'Trail @+24->Peak-12 (min BE+2)');
});

test('getStrategyDisplayMeta identifies iron_condor_15d and does not misclassify as Renko when sl_pts=0', () => {
  const meta15 = getStrategyDisplayMeta({
    slug: 'iron_condor_15d',
    target_pts: 45,
    sl_pts: 0,
    index_symbol: 'NIFTY',
    strike_mode: 'DELTA_15',
  });
  assert.equal(meta15.isIronCondor, true);
  assert.equal(meta15.isRenko, false);
  assert.equal(meta15.condorShortLabel, '15Δ / 5Δ Wings');

  const meta10 = getStrategyDisplayMeta({
    slug: 'iron_condor_15d',
    target_pts: 0,
    sl_pts: 0,
    index_symbol: 'NIFTY',
    strike_mode: 'DELTA_10',
  });
  assert.equal(meta10.isIronCondor, true);
  assert.equal(meta10.isRenko, false);
  assert.equal(meta10.condorShortLabel, '10Δ / 3Δ Wings');
});

test('getStrategyDisplayMeta identifies all 5 Playbook 5M strategies and does not misclassify as Renko when target_pts=0 & sl_pts=0', () => {
  assert.equal(PLAYBOOK_5M_SLUGS.length, 5);
  for (const slug of PLAYBOOK_5M_SLUGS) {
    const meta = getStrategyDisplayMeta({
      slug,
      target_pts: 0,
      sl_pts: 0,
      index_symbol: 'NIFTY',
      strike_mode: 'ATM_915',
    });
    assert.equal(meta.isPlaybook5m, true);
    assert.equal(meta.isRenko, false);
    assert.equal(meta.isIronCondor, false);
    assert.equal(meta.trailingSlLabel, '1.5R TGT · Swing SL · Trail +1R');
    assert.ok(meta.playbookRuleLabel.length > 0);
    assert.ok(meta.playbookBacktestDesc.length > 0);
  }
});

test('strike depth (ATM=0, ITM1..3) and condor delta helpers map values correctly', () => {
  assert.equal(getItmDepth('ATM_915'), 0);
  assert.equal(getItmDepth('ATM'), 0);
  assert.equal(getItmDepth('ITM0_915'), 0);
  assert.equal(formatStrikeLabel(0), 'ATM');
  assert.equal(formatStrikeLabel(1), 'ITM1');
  assert.equal(withItmDepth('ATM_915', 'option_orb_retest_5m', 0), 'ATM_915');
  assert.equal(withItmDepth('ITM1_930', 'nifty_breakout_bot', 0), 'ATM_930');

  assert.equal(getItmDepth('ITM2_915'), 2);
  assert.equal(withItmDepth('ITM2_915', 'vwap_ema_pullback', 2), 'ITM2_915');
  assert.equal(withItmDepth(undefined, 'nifty_breakout_bot', 3), 'ITM3_930');

  assert.equal(getCondorDelta('DELTA_10'), 10);
  assert.equal(getCondorDelta('DELTA_15'), 15);
  assert.equal(getCondorDelta('DELTA_20'), 20);
  assert.equal(getCondorDelta(undefined), 15);
  assert.equal(withCondorDelta(10), 'DELTA_10');
  assert.equal(withCondorDelta(20), 'DELTA_20');
});


