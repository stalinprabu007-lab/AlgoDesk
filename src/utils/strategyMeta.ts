import { StrategyRecord } from '../types/trading';

export type ItmDepth = 0 | 1 | 2 | 3;

export const PLAYBOOK_5M_SLUGS = [
  'ema9_ema20_vwap_rsi_5m',
  'bb_squeeze_breakout_5m',
  'option_orb_retest_5m',
  'supertrend_ema_rsi_5m',
  'pdh_pdl_retest_5m',
] as const;

export function isPlaybook5mSlug(slug?: string): boolean {
  return Boolean(slug && (PLAYBOOK_5M_SLUGS as readonly string[]).includes(slug));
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
  if (s.includes('930') || slug === 'nifty_breakout_bot') return '09:30';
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

export type CondorDelta = 10 | 15 | 20;

export function getCondorDelta(strikeMode?: string): CondorDelta {
  const s = String(strikeMode || '').trim().toUpperCase();
  if (s.includes('DELTA_10') || s === '10') return 10;
  if (s.includes('DELTA_20') || s === '20') return 20;
  return 15;
}

export function withCondorDelta(delta: CondorDelta): string {
  return `DELTA_${delta}`;
}

export interface StrategyDisplayMeta {
  isRenko: boolean;
  isAtrRenko: boolean;
  isPdcRenkoAtr: boolean;
  isSensex5Block: boolean;
  isOrb30m: boolean;
  isVwapEma: boolean;
  isIronCondor: boolean;
  isPlaybook5m: boolean;
  condorShortLabel: string;
  trailingSlLabel: string;
  renkoShortLabel: string;
  renkoRuleLabel: string;
  renkoBacktestDesc: string;
  playbookRuleLabel: string;
  playbookBacktestDesc: string;
}

export function getStrategyDisplayMeta(
  st?: Pick<StrategyRecord, 'slug' | 'target_pts' | 'sl_pts' | 'index_symbol' | 'strike_mode'> | null,
  fallbackSlug?: string
): StrategyDisplayMeta {
  const slug = st?.slug || fallbackSlug || '';
  const idxSym = String(st?.index_symbol || 'NIFTY').toUpperCase();
  const isIronCondor = slug === 'iron_condor_15d';
  const isPlaybook5m = isPlaybook5mSlug(slug);
  const isPdcRenkoAtr = slug === 'pdc_renko_atr_5m' || slug === 'sensex_pdc_renko_atr_5m';
  const isAtrRenko = slug === 'renko_atr_5m' || isPdcRenkoAtr;
  const isSensex5Block = slug === 'sensex_renko_5_10_block_size';
  const isRenko3_10 = slug === 'renko_3_10_block_size';
  const isRenko2_10 = slug === 'renko_2_10_block_size';
  const isRenko2 = slug === 'renko_2_blocks' || slug === 'renko_2_blocks_15m';
  const isOrb30m = slug === 'orb_30m';
  const isVwapEma = slug === 'vwap_ema_pullback';
  const isRenko =
    !isIronCondor &&
    !isPlaybook5m &&
    (isAtrRenko ||
      isSensex5Block ||
      isRenko3_10 ||
      isRenko2_10 ||
      isRenko2 ||
      slug === 'renko_3_blocks' ||
      slug === 'renko_3_blocks_15m' ||
      (st ? (st.target_pts ?? 0) <= 0 && (st.sl_pts ?? 0) <= 0 : false));

  const deltaTier = getCondorDelta(st?.strike_mode);
  const wingDelta = deltaTier === 10 ? 3 : 5;
  const condorShortLabel = `${deltaTier}Δ / ${wingDelta}Δ Wings`;

  let trailingSlLabel = '';
  if (isPlaybook5m) {
    trailingSlLabel = '1.5R TGT · Swing SL · Trail +1R';
  } else if (isOrb30m) {
    const tgt = (st?.target_pts ?? 0) > 0 ? Number(st?.target_pts) : 30;
    const trig = Math.max(14, Number((tgt * 0.8).toFixed(1)));
    const gap = Math.max(8, Number((tgt * 0.4).toFixed(1)));
    trailingSlLabel = `Trail @+${trig}->Peak-${gap} (min BE+2)`;
  } else if (isVwapEma) {
    const defaultTgt = idxSym === 'SENSEX' ? 25 : 11;
    const tgt = (st?.target_pts ?? 0) > 0 ? Number(st?.target_pts) : defaultTgt;
    const trig = Math.max(3.5, Number((tgt * 0.59).toFixed(1)));
    const lock = idxSym === 'SENSEX' ? 3 : 1.5;
    trailingSlLabel = `Trail BE+${lock} @+${trig}`;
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
  } else if (slug === 'bb_squeeze_breakout_5m') {
    playbookRuleLabel = 'BB(20,2) Squeeze + VWAP + 1.5x Vol';
    playbookBacktestDesc =
      'Option 5m Bollinger Band width in lowest 20% volatility squeeze followed by Close > Upper BB, Close > VWAP, Volume > 1.5x 20-bar avg, and RSI(14) > 60 (09:30–14:30). SL below middle BB or swing low, 1.5R target + +1R trail.';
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
  }

  return {
    isRenko,
    isAtrRenko,
    isPdcRenkoAtr,
    isSensex5Block,
    isOrb30m,
    isVwapEma,
    isIronCondor,
    isPlaybook5m,
    condorShortLabel,
    trailingSlLabel,
    renkoShortLabel,
    renkoRuleLabel,
    renkoBacktestDesc,
    playbookRuleLabel,
    playbookBacktestDesc,
  };
}

