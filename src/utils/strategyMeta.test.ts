import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  getItmDepth,
  getStrikeAnchor,
  withItmDepth,
  getStrategyDisplayMeta,
} from './strategyMeta.ts';

describe('strategyMeta ITM depth and SENSEX Renko helpers', () => {
  it('parses ITM depth 1, 2, 3 and defaults safely to 1', () => {
    assert.equal(getItmDepth(undefined), 1);
    assert.equal(getItmDepth(''), 1);
    assert.equal(getItmDepth('ITM1_915'), 1);
    assert.equal(getItmDepth('ITM2_915'), 2);
    assert.equal(getItmDepth('ITM3_930'), 3);
    assert.equal(getItmDepth('2'), 2);
    assert.equal(getItmDepth('3'), 3);
  });

  it('preserves 09:30 anchor for nifty_breakout_bot and 09:15 otherwise when updating ITM depth', () => {
    assert.equal(getStrikeAnchor('ITM1_915', 'orb_breakout'), '09:15');
    assert.equal(getStrikeAnchor(undefined, 'nifty_breakout_bot'), '09:30');
    assert.equal(withItmDepth('ITM1_915', 'orb_breakout', 2), 'ITM2_915');
    assert.equal(withItmDepth('ITM1_930', 'nifty_breakout_bot', 3), 'ITM3_930');
    assert.equal(withItmDepth(undefined, 'nifty_breakout_bot', 2), 'ITM2_930');
    assert.equal(withItmDepth('ITM2_915', 'sensex_renko_5_10_block_size', 3), 'ITM3_915');
  });

  it('returns SENSEX 5-block (6th entry) and SENSEX PDC ATR display metadata', () => {
    const s5 = getStrategyDisplayMeta({
      slug: 'sensex_renko_5_10_block_size',
      target_pts: 0,
      sl_pts: 0,
    });
    assert.equal(s5.isRenko, true);
    assert.equal(s5.isAtrRenko, false);
    assert.equal(s5.isSensex5Block, true);
    assert.equal(s5.renkoShortLabel, 'Red Close 10pt');
    assert.match(s5.renkoRuleLabel, /5G -> 6th Green Entry/);
    assert.match(s5.renkoBacktestDesc, /5 continuous green blocks, enter on 6th green block/);

    const spdc = getStrategyDisplayMeta({
      slug: 'sensex_pdc_renko_atr_5m',
      target_pts: 0,
      sl_pts: 0,
    });
    assert.equal(spdc.isRenko, true);
    assert.equal(spdc.isAtrRenko, true);
    assert.equal(spdc.isPdcRenkoAtr, true);
    assert.equal(spdc.renkoShortLabel, 'Red Close ATR14');
    assert.match(spdc.renkoRuleLabel, /PDC Red \+ 1st G -> 2nd Green/);
  });
});
