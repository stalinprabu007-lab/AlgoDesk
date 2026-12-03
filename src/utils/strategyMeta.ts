import { StrategyRecord } from '../types/trading';

export type ItmDepth = 1 | 2 | 3;

export function getItmDepth(strikeMode?: string): ItmDepth {
  const s = String(strikeMode || '').trim().toUpperCase();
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
  return `ITM${depth}_${anchorSuffix}`;
}

export interface StrategyDisplayMeta {
  isRenko: boolean;
  isAtrRenko: boolean;
  isPdcRenkoAtr: boolean;
  isSensex5Block: boolean;
  isOrb30m: boolean;
  renkoShortLabel: string;
  renkoRuleLabel: string;
  renkoBacktestDesc: string;
}

export function getStrategyDisplayMeta(
  st?: Pick<StrategyRecord, 'slug' | 'target_pts' | 'sl_pts'> | null,
  fallbackSlug?: string
): StrategyDisplayMeta {
  const slug = st?.slug || fallbackSlug || '';
  const isPdcRenkoAtr = slug === 'pdc_renko_atr_5m' || slug === 'sensex_pdc_renko_atr_5m';
  const isAtrRenko = slug === 'renko_atr_5m' || isPdcRenkoAtr;
  const isSensex5Block = slug === 'sensex_renko_5_10_block_size';
  const isRenko3_10 = slug === 'renko_3_10_block_size';
  const isRenko2_10 = slug === 'renko_2_10_block_size';
  const isRenko2 = slug === 'renko_2_blocks' || slug === 'renko_2_blocks_15m';
  const isOrb30m = slug === 'orb_30m';
  const isRenko =
    isAtrRenko ||
    isSensex5Block ||
    isRenko3_10 ||
    isRenko2_10 ||
    isRenko2 ||
    slug === 'renko_3_blocks' ||
    slug === 'renko_3_blocks_15m' ||
    (st ? (st.target_pts ?? 0) <= 0 && (st.sl_pts ?? 0) <= 0 : false);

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

  return {
    isRenko,
    isAtrRenko,
    isPdcRenkoAtr,
    isSensex5Block,
    isOrb30m,
    renkoShortLabel,
    renkoRuleLabel,
    renkoBacktestDesc,
  };
}
