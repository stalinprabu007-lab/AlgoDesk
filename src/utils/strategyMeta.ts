import { StrategyRecord } from '../types/trading';

export type ItmDepth = 0 | 1 | 2 | 3;

export const PLAYBOOK_5M_SLUGS = [
  'ema9_ema20_vwap_rsi_5m',
  'option_orb_retest_5m',
  'supertrend_ema_rsi_5m',
  'pdh_pdl_retest_5m',
  'option_pdh_pdl_pullback',
] as const;

export function isPlaybook5mSlug(slug?: string): boolean {
  return Boolean(slug && (PLAYBOOK_5M_SLUGS as readonly string[]).includes(slug));
}

export function getPlaybookRLabel(slug?: string): string {
  return slug === 'option_pdh_pdl_pullback' ? '1:2R' : '1.5R';
}

export function getPlaybookTrailBadge(slug?: string): string {
  return slug === 'option_pdh_pdl_pullback' ? 'Trail +0.80R' : 'Trail +1R';
}

export function formatStrikeLabel(depth: ItmDepth): string {
  return depth === 0 ? 'ATM' : `ITM${depth}`;
}

export function getItmDepth(strikeMode?: string): ItmDepth {
  const s = String(strikeMode || '').trim().toUpperCase();
  if (s.includes('ATM') || s.includes('ITM0') || s === '0') return 0;
  if (s.includes('ITM3') || s === '3') return 3;
  if (s.includes('ITM2') || s === '2') return 2;
  return 1;
}

export function getStrikeAnchor(strikeMode?: string, slug?: string): '09:15' | '09:30' {
  const s = String(strikeMode || '').trim().toUpperCase();
  if (s.includes('915')) return '09:15';
  if (s.includes('930') || slug === 'nifty_breakout_bot' || slug === 'nifty_breakout_bot_adx') return '09:30';
  return '09:15';
}

export function withItmDepth(
  strikeMode: string | undefined,
  slug: string | undefined,
  depth: ItmDepth
): string {
  const anchorSuffix = getStrikeAnchor(strikeMode, slug) === '09:30' ? '930' : '915';
  return depth === 0 ? `ATM_${anchorSuffix}` : `ITM${depth}_${anchorSuffix}`;
}

export interface StrategyDisplayMeta {
  isRenko: boolean;
  isAtrRenko: boolean;
  isPdcRenkoAtr: boolean;
  isSensex5Block: boolean;
  isOrb30m: boolean;
  isOrb1hr: boolean;
  isSpotOrb30m: boolean;
  isAdxFiltered: boolean;
  isPlaybook5m: boolean;
  trailingSlLabel: string;
  renkoShortLabel: string;
  renkoRuleLabel: string;
  renkoBacktestDesc: string;
  playbookRuleLabel: string;
  playbookBacktestDesc: string;
}

export function formatTrailShort(
  st?: Pick<StrategyRecord, 'slug' | 'target_pts' | 'trail_trigger_pts' | 'trail_dist_pts'> | null
): string {
  const slug = st?.slug || '';
  if (st && st.trail_trigger_pts !== undefined && st.trail_trigger_pts !== null) {
    const trig = Math.max(0, Number(st.trail_trigger_pts));
    const dist = Math.max(0, Number(st.trail_dist_pts ?? 0));
    if (trig > 0) {
      return dist > 0 ? `Trail +${trig} (Peak-${dist})` : `Trail +${trig} (BE+2)`;
    }
    return isPlaybook5mSlug(slug) ? getPlaybookTrailBadge(slug) : '';
  }
  if (slug === 'orb_30m' || slug === 'orb_30m_adx') {
    const tgt = (st?.target_pts ?? 0) > 0 ? Number(st?.target_pts) : 30;
    const trig = Math.max(14, Number((tgt * (26 / 30)).toFixed(1)));
    const dist = Math.max(8, Number((tgt * 0.4).toFixed(1)));
    return `Trail +${trig} (Peak-${dist})`;
  }
  if (slug === 'spot_orb_30m' || slug === 'spot_orb_30m_adx' || slug === 'orb_1hr') {
    const tgt = (st?.target_pts ?? 0) > 0 ? Number(st?.target_pts) : 24;
    const trig = Math.max(8, Number((tgt * (15 / 24)).toFixed(1)));
    const dist = Math.max(4, Number((tgt * (10 / 24)).toFixed(1)));
    return `Trail +${trig} (Peak-${dist})`;
  }
  return isPlaybook5mSlug(slug) ? getPlaybookTrailBadge(slug) : '';
}

export function getStrategyDisplayMeta(
  st?: Pick<
    StrategyRecord,
    'slug' | 'target_pts' | 'sl_pts' | 'trail_trigger_pts' | 'trail_dist_pts' | 'index_symbol' | 'strike_mode'
  > | null,
  fallbackSlug?: string
): StrategyDisplayMeta {
  const slug = st?.slug || fallbackSlug || '';
  const isPlaybook5m = isPlaybook5mSlug(slug);
  const isPdcRenkoAtr = slug === 'pdc_renko_atr_5m' || slug === 'sensex_pdc_renko_atr_5m';
  const isAtrRenko = slug === 'renko_atr_5m' || isPdcRenkoAtr;
  const isSensex5Block = slug === 'sensex_renko_5_10_block_size';
  const isRenko3_10 = slug === 'renko_3_10_block_size';
  const isRenko2_10 = slug === 'renko_2_10_block_size';
  const isRenko2 = slug === 'renko_2_blocks' || slug === 'renko_2_blocks_15m';
  const isOrb30m = slug === 'orb_30m' || slug === 'orb_30m_adx';
  const isOrb1hr = slug === 'orb_1hr';
  const isSpotOrb30m = slug === 'spot_orb_30m' || slug === 'spot_orb_30m_adx';
  const isAdxFiltered =
    slug === 'spot_orb_30m_adx' || slug === 'orb_30m_adx' || slug === 'nifty_breakout_bot_adx';
  const isRenko =
    !isPlaybook5m &&
    (isAtrRenko ||
      isSensex5Block ||
      isRenko3_10 ||
      isRenko2_10 ||
      isRenko2 ||
      slug === 'renko_3_blocks' ||
      slug === 'renko_3_blocks_15m' ||
      (st ? (st.target_pts ?? 0) <= 0 && (st.sl_pts ?? 0) <= 0 : false));

  let trailingSlLabel = '';
  if (st && st.trail_trigger_pts !== undefined && st.trail_trigger_pts !== null) {
    const trig = Math.max(0, Number(st.trail_trigger_pts));
    const dist = Math.max(0, Number(st.trail_dist_pts ?? 0));
    if (trig > 0) {
      trailingSlLabel = dist > 0 ? `Trail @+${trig}->Peak-${dist} (min BE+2)` : `Trail @+${trig}->BE+2`;
    } else if (slug === 'option_pdh_pdl_pullback') {
      trailingSlLabel = '1:2R TGT · Tight Swing SL · Trail +0.80R BE';
    } else if (isPlaybook5m) {
      trailingSlLabel = '1.5R TGT · Swing SL · Trail +1R';
    }
  } else if (slug === 'option_pdh_pdl_pullback') {
    trailingSlLabel = '1:2R TGT · Tight Swing SL · Trail +0.80R BE';
  } else if (isPlaybook5m) {
    trailingSlLabel = '1.5R TGT · Swing SL · Trail +1R';
  } else if (isOrb30m) {
    const tgt = (st?.target_pts ?? 0) > 0 ? Number(st?.target_pts) : 30;
    const trig = Math.max(14, Number((tgt * (26 / 30)).toFixed(1)));
    const gap = Math.max(8, Number((tgt * 0.4).toFixed(1)));
    trailingSlLabel = `Trail @+${trig}->Peak-${gap} (min BE+2)`;
  } else if (isSpotOrb30m || isOrb1hr) {
    const tgt = (st?.target_pts ?? 0) > 0 ? Number(st?.target_pts) : 24;
    const trig = Math.max(8, Number((tgt * (15 / 24)).toFixed(1)));
    const gap = Math.max(4, Number((tgt * (10 / 24)).toFixed(1)));
    trailingSlLabel = `Trail @+${trig}->Peak-${gap} (min BE+2)`;
  }

  const renkoShortLabel = isAtrRenko ? 'Red Close ATR14' : 'Red Close 10pt';

  let renkoRuleLabel = '10pt · 3G Buy 4th';
  let renkoBacktestDesc = 'Buy 4th block after 3 continuous green blocks';
  if (slug === 'renko_atr_5m') {
    renkoRuleLabel = 'ATR(14) · 3G -> 4th Green Entry';
    renkoBacktestDesc = 'After 3 continuous green blocks, enter on 4th green block';
  } else if (isPdcRenkoAtr) {
    renkoRuleLabel = 'ATR(14) · PDC Red + 1st G -> 2nd Green';
    renkoBacktestDesc = 'If previous day candle closes red & current day 1st block is green, buy 2nd green block';
  } else if (isSensex5Block) {
    renkoRuleLabel = '10pt · 5G -> 6th Green Entry';
    renkoBacktestDesc = 'After 5 continuous green blocks, enter on 6th green block';
  } else if (isRenko3_10) {
    renkoRuleLabel = '10pt · 3G -> 4th Green Entry';
    renkoBacktestDesc = 'After 3 continuous green blocks, enter on 4th green block';
  } else if (isRenko2_10) {
    renkoRuleLabel = '10pt · 2G -> 3rd Green Entry';
    renkoBacktestDesc = 'After 2 continuous green blocks, enter on 3rd green block';
  } else if (isRenko2) {
    renkoRuleLabel = '10pt · 2nd Green Entry';
    renkoBacktestDesc = 'Once green block comes, enter 2nd green block';
  }

  let playbookRuleLabel = '';
  let playbookBacktestDesc = '';
  if (slug === 'ema9_ema20_vwap_rsi_5m') {
    playbookRuleLabel = 'EMA 9/20 + VWAP + RSI(14) > 55';
    playbookBacktestDesc =
      'Option 5m EMA9 crosses/holds above EMA20, Close > VWAP, RSI(14) > 55, pullback/reclaim above EMA9 & prior high (09:30–14:30). SL at swing low, 1.5R target, trails at +1R and exits on EMA9<EMA20 / Close<VWAP reversal.';
  } else if (slug === 'option_orb_retest_5m') {
    playbookRuleLabel = '09:15–09:30 Option ORB + Retest';
    playbookBacktestDesc =
      'Marks option 09:15–09:30 High/Low. Enters on 5m breakout close above OR High + pullback retest above VWAP/OR High + RSI(14) > 55 (09:30–14:30). SL at retest swing low, 1.5R target + +1R trail.';
  } else if (slug === 'supertrend_ema_rsi_5m') {
    playbookRuleLabel = 'Supertrend(10,3) + EMA20 + RSI > 55';
    playbookBacktestDesc =
      'Option 5m Supertrend(10,3) bullish flip/continuation above rising EMA(20) and VWAP with RSI(14) > 55 and 2 consecutive green closes (09:30–14:30). Structural SL at Supertrend/swing low, 1.5R target + +1R trail & Supertrend flip exit.';
  } else if (slug === 'pdh_pdl_retest_5m') {
    playbookRuleLabel = 'Spot PDH/PDL Retest + Option VWAP/RSI';
    playbookBacktestDesc =
      'NIFTY Spot 5m breaks & retests PDH above Spot VWAP & RSI > 55 (CE) or PDL breakdown below Spot VWAP & RSI < 45 (PE), confirmed by the chosen option premium chart above VWAP with EMA9 > EMA20 & RSI > 55 (09:30–14:30). Swing-low SL + 1.5R target + +1R trail.';
  } else if (slug === 'option_pdh_pdl_pullback') {
    playbookRuleLabel = 'Option PDH/PDL + Pullback + EMA/VWAP/RSI';
    playbookBacktestDesc =
      'Direct CE/PE Option chart 3-setup playbook using contract PDH/PDL: (1) PDL Support Bounce, (2) PDL Breakout + Retest, (3) PDH Breakout + Retest with EMA9 > EMA20, Option Close > VWAP, 55 <= RSI(14) <= 70, Vol >= SMA20 & higher-low confirmation (09:30–14:30, max 2/day). Tight Swing-Low SL, min 1:2 target & multi-step Trailing SL (+0.80R BE, +1.05R lock, +1.40R peak trail).';
  }

  return {
    isRenko,
    isAtrRenko,
    isPdcRenkoAtr,
    isSensex5Block,
    isOrb30m,
    isOrb1hr,
    isSpotOrb30m,
    isAdxFiltered,
    isPlaybook5m,
    trailingSlLabel,
    renkoShortLabel,
    renkoRuleLabel,
    renkoBacktestDesc,
    playbookRuleLabel,
    playbookBacktestDesc,
  };
}
export function patchStrategyList(
  strategies: StrategyRecord[],
  slug: string,
  patch: Partial<StrategyRecord>
): StrategyRecord[] {
  return strategies.map((item) => (item.slug === slug ? { ...item, ...patch } : item));
}
