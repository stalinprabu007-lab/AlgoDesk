import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatStrikeLabel,
  formatTrailShort,
  getItmDepth,
  getPlaybookRLabel,
  getPlaybookTrailBadge,
  getStrategyDisplayMeta,
  patchStrategyList,
  PLAYBOOK_5M_SLUGS,
  withItmDepth,
} from './strategyMeta';
import type { StrategyRecord } from '../types/trading';

test('getStrategyDisplayMeta identifies orb_30m trailing SL proportional to target', () => {
  const meta = getStrategyDisplayMeta({
    slug: 'orb_30m',
    target_pts: 30,
    sl_pts: 20,
    index_symbol: 'NIFTY',
  });
  assert.equal(meta.isOrb30m, true);
  assert.equal(meta.isSpotOrb30m, false);
  assert.equal(meta.isRenko, false);
  assert.equal(meta.trailingSlLabel, 'Trail @+26->Peak-12 (min BE+2)');
});

test('getStrategyDisplayMeta identifies spot_orb_30m trailing SL proportional to 24pt target', () => {
  const meta = getStrategyDisplayMeta({
    slug: 'spot_orb_30m',
    target_pts: 24,
    sl_pts: 10,
    index_symbol: 'NIFTY',
    strike_mode: 'ITM1_915',
  });
  assert.equal(meta.isSpotOrb30m, true);
  assert.equal(meta.isOrb30m, false);
  assert.equal(meta.isRenko, false);
  assert.equal(meta.trailingSlLabel, 'Trail @+15->Peak-10 (min BE+2)');
});

test('getStrategyDisplayMeta identifies all 5 Playbook 5M strategies including Option PDH+PDL+PULLBACK without misclassifying as Renko', () => {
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
    if (slug === 'option_pdh_pdl_pullback') {
      assert.equal(getPlaybookRLabel(slug), '1:2R');
      assert.equal(getPlaybookTrailBadge(slug), 'Trail +0.80R');
      assert.equal(meta.trailingSlLabel, '1:2R TGT · Tight Swing SL · Trail +0.80R BE');
    } else {
      assert.equal(getPlaybookRLabel(slug), '1.5R');
      assert.equal(getPlaybookTrailBadge(slug), 'Trail +1R');
      assert.equal(meta.trailingSlLabel, '1.5R TGT · Swing SL · Trail +1R');
    }
    assert.ok(meta.playbookRuleLabel.length > 0);
    assert.ok(meta.playbookBacktestDesc.length > 0);
  }
});

test('strike depth (ATM=0, ITM1..3) helpers map values correctly', () => {
  assert.equal(getItmDepth('ATM_915'), 0);
  assert.equal(getItmDepth('ATM'), 0);
  assert.equal(getItmDepth('ITM0_915'), 0);
  assert.equal(formatStrikeLabel(0), 'ATM');
  assert.equal(formatStrikeLabel(1), 'ITM1');
  assert.equal(withItmDepth('ATM_915', 'option_orb_retest_5m', 0), 'ATM_915');
  assert.equal(withItmDepth('ITM1_930', 'nifty_breakout_bot', 0), 'ATM_930');

  assert.equal(getItmDepth('ITM2_915'), 2);
  assert.equal(withItmDepth('ITM2_915', 'orb_30m', 2), 'ITM2_915');
  assert.equal(withItmDepth(undefined, 'nifty_breakout_bot', 3), 'ITM3_930');
});

test('patchStrategyList updates targeted strategy fields immutably without reordering', () => {
  const sample = [
    { slug: 'orb_30m', name: 'ORB 30M', mode: 'PAPER', strike_mode: 'ATM_915', lots: 1, target_pts: 30, sl_pts: 20 },
    { slug: 'pdh_pdl_retest_5m', name: 'PDH/PDL Retest', mode: 'PAUSED', strike_mode: 'ATM_915', lots: 1 },
  ] as StrategyRecord[];

  const updated = patchStrategyList(sample, 'pdh_pdl_retest_5m', {
    strike_mode: 'ITM2_915',
    lots: 3,
    target_pts: 40,
    sl_pts: 12,
    force_exit_time: '15:05',
    no_trade_start: '',
    no_trade_end: '',
    max_daily_loss: 2000,
  });
  assert.equal(updated.length, 2);
  assert.equal(updated[0].strike_mode, 'ATM_915');
  assert.equal(updated[1].strike_mode, 'ITM2_915');
  assert.equal(updated[1].lots, 3);
  assert.equal(updated[1].target_pts, 40);
  assert.equal(updated[1].force_exit_time, '15:05');
  assert.equal(updated[1].max_daily_loss, 2000);
  assert.equal(sample[1].strike_mode, 'ATM_915');
});

test('getStrategyDisplayMeta and withItmDepth recognize ADX-cloned ORB strategies', () => {
  const spotAdx = getStrategyDisplayMeta({
    slug: 'spot_orb_30m_adx',
    target_pts: 24,
    sl_pts: 10,
    index_symbol: 'NIFTY',
    strike_mode: 'ITM1_915',
  });
  assert.equal(spotAdx.isSpotOrb30m, true);
  assert.equal(spotAdx.isAdxFiltered, true);
  assert.equal(spotAdx.trailingSlLabel, 'Trail @+15->Peak-10 (min BE+2)');

  const orb30Adx = getStrategyDisplayMeta({
    slug: 'orb_30m_adx',
    target_pts: 30,
    sl_pts: 20,
    index_symbol: 'NIFTY',
  });
  assert.equal(orb30Adx.isOrb30m, true);
  assert.equal(orb30Adx.isAdxFiltered, true);
  assert.equal(orb30Adx.trailingSlLabel, 'Trail @+26->Peak-12 (min BE+2)');

  const orb930Adx = getStrategyDisplayMeta({
    slug: 'nifty_breakout_bot_adx',
    target_pts: 20,
    sl_pts: 10,
    index_symbol: 'NIFTY',
  });
  assert.equal(orb930Adx.isAdxFiltered, true);
  assert.equal(withItmDepth(undefined, 'nifty_breakout_bot_adx', 1), 'ITM1_930');
});

test('getStrategyDisplayMeta identifies ORB_1HR trailing SL proportional to 24pt target', () => {
  const meta = getStrategyDisplayMeta({
    slug: 'orb_1hr',
    target_pts: 24,
    sl_pts: 10,
    index_symbol: 'NIFTY',
    strike_mode: 'ITM1_915',
  });
  assert.equal(meta.isOrb1hr, true);
  assert.equal(meta.isOrb30m, false);
  assert.equal(meta.isSpotOrb30m, false);
  assert.equal(meta.isRenko, false);
  assert.equal(meta.trailingSlLabel, 'Trail @+15->Peak-10 (min BE+2)');
});

test('getStrategyDisplayMeta and formatTrailShort reflect manual trailing SL settings across all strategies', () => {
  const orbCustom = getStrategyDisplayMeta({
    slug: 'orb_breakout',
    target_pts: 20,
    sl_pts: 10,
    trail_trigger_pts: 14,
    trail_dist_pts: 6,
    index_symbol: 'NIFTY',
  });
  assert.equal(orbCustom.trailingSlLabel, 'Trail @+14->Peak-6 (min BE+2)');
  assert.equal(formatTrailShort({ slug: 'orb_breakout', target_pts: 20, trail_trigger_pts: 14, trail_dist_pts: 6 }), 'Trail +14 (Peak-6)');

  const orb30Disabled = getStrategyDisplayMeta({
    slug: 'orb_30m',
    target_pts: 30,
    sl_pts: 10,
    trail_trigger_pts: 0,
    trail_dist_pts: 0,
    index_symbol: 'NIFTY',
  });
  assert.equal(orb30Disabled.trailingSlLabel, '');
  assert.equal(formatTrailShort({ slug: 'orb_30m', target_pts: 30, trail_trigger_pts: 0, trail_dist_pts: 0 }), '');

  const spotBe = getStrategyDisplayMeta({
    slug: 'spot_orb_30m',
    target_pts: 24,
    sl_pts: 10,
    trail_trigger_pts: 12,
    trail_dist_pts: 0,
    index_symbol: 'NIFTY',
  });
  assert.equal(spotBe.trailingSlLabel, 'Trail @+12->BE+2');
  assert.equal(formatTrailShort({ slug: 'spot_orb_30m', target_pts: 24, trail_trigger_pts: 12, trail_dist_pts: 0 }), 'Trail +12 (BE+2)');

  assert.equal(
    formatTrailShort({ slug: 'pdh_pdl_retest_5m', target_pts: 0, trail_trigger_pts: 0, trail_dist_pts: 0 }),
    'Trail +1R'
  );
});


