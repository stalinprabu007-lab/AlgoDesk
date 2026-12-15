import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { OhlcCandle, OptionChartIndicators, PositionRecord } from '../types/trading';
import { computePriceBounds } from '../utils/formatting';
import { useTheme } from '../utils/ThemeContext';
import {
  ChartWindow,
  clampChartWindow,
  clampYZoom,
  computePanWindow,
  computeZoomedPriceBounds,
  computeZoomWindow,
  DEFAULT_PRICE_VIEWPORT,
  PriceViewport,
  resetChartWindow,
} from '../utils/chartViewport';

interface CandlestickChartProps {
  contractSymbol: string;
  candles: OhlcCandle[];
  positions?: PositionRecord[];
  plannedBracket?: {
    targetPts: number;
    slPts: number;
    label?: string;
  };
  indicators?: OptionChartIndicators;
  strategySlug?: string;
  height?: number;
  defaultVisible?: number;
  toolbarExtra?: React.ReactNode;
}

interface IndicatorState {
  ema9: boolean;
  ema21: boolean;
  vwap: boolean;
  pdhPdl: boolean;
  orb: boolean;
  volume: boolean;
  brackets: boolean;
}

export const CandlestickChart: React.FC<CandlestickChartProps> = ({
  contractSymbol,
  candles,
  positions = [],
  plannedBracket,
  indicators,
  strategySlug,
  height = 360,
  defaultVisible = 48,
  toolbarExtra,
}) => {
  const { theme } = useTheme();
  const isDark = theme === 'dark';
  const containerRef = useRef<HTMLDivElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);

  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [hoverPriceY, setHoverPriceY] = useState<number | null>(null);
  const [hoverAxis, setHoverAxis] = useState<'none' | 'yaxis' | 'xaxis'>('none');
  const [draggingMode, setDraggingMode] = useState<'none' | 'plot' | 'yaxis' | 'xaxis'>('none');

  const [overlays, setOverlays] = useState<IndicatorState>({
    ema9:
      strategySlug === 'ema_crossover_vwap' ||
      strategySlug === 'ema9_ema20_vwap_rsi_5m' ||
      strategySlug === 'supertrend_ema_rsi_5m' ||
      strategySlug === 'pdh_pdl_retest_5m' ||
      !strategySlug,
    ema21: strategySlug === 'ema_crossover_vwap' || !strategySlug,
    vwap:
      strategySlug === 'ema_crossover_vwap' ||
      strategySlug === 'ema9_ema20_vwap_rsi_5m' ||
      strategySlug === 'option_orb_retest_5m' ||
      strategySlug === 'supertrend_ema_rsi_5m' ||
      strategySlug === 'pdh_pdl_retest_5m' ||
      strategySlug === 'option_pdh_pdl_pullback' ||
      !strategySlug,
    pdhPdl: strategySlug === 'prev_day_hl' || strategySlug === 'option_pdh_pdl_pullback',
    orb:
      strategySlug === 'orb_breakout' ||
      strategySlug === 'orm_breakout_15m' ||
      strategySlug === 'nifty_breakout_bot' ||
      strategySlug === 'nifty_breakout_bot_adx' ||
      strategySlug === 'orb_30m' ||
      strategySlug === 'orb_30m_adx' ||
      strategySlug === 'orb_1hr' ||
      strategySlug === 'option_orb_retest_5m',
    volume: true,
    brackets: true,
  });

  useEffect(() => {
    setOverlays((prev) => ({
      ...prev,
      ema9:
        strategySlug === 'ema_crossover_vwap' ||
        strategySlug === 'ema9_ema20_vwap_rsi_5m' ||
        strategySlug === 'supertrend_ema_rsi_5m' ||
        strategySlug === 'pdh_pdl_retest_5m' ||
        !strategySlug,
      ema21: strategySlug === 'ema_crossover_vwap' || !strategySlug,
      vwap:
        strategySlug === 'ema_crossover_vwap' ||
        strategySlug === 'ema9_ema20_vwap_rsi_5m' ||
        strategySlug === 'option_orb_retest_5m' ||
        strategySlug === 'supertrend_ema_rsi_5m' ||
        strategySlug === 'pdh_pdl_retest_5m' ||
        strategySlug === 'option_pdh_pdl_pullback' ||
        !strategySlug,
      pdhPdl: strategySlug === 'prev_day_hl' || strategySlug === 'option_pdh_pdl_pullback',
      orb:
        strategySlug === 'orb_breakout' ||
        strategySlug === 'orm_breakout_15m' ||
        strategySlug === 'nifty_breakout_bot' ||
        strategySlug === 'nifty_breakout_bot_adx' ||
        strategySlug === 'orb_30m' ||
        strategySlug === 'orb_30m_adx' ||
        strategySlug === 'orb_1hr' ||
        strategySlug === 'option_orb_retest_5m',
    }));
  }, [strategySlug]);

  const [viewWindow, setViewWindow] = useState<ChartWindow>(() =>
    resetChartWindow(candles.length, defaultVisible)
  );
  const [priceView, setPriceView] = useState<PriceViewport>(DEFAULT_PRICE_VIEWPORT);

  const viewWindowRef = useRef(viewWindow);
  viewWindowRef.current = viewWindow;
  const priceViewRef = useRef(priceView);
  priceViewRef.current = priceView;

  const lastContractRef = useRef<string>(contractSymbol);

  useEffect(() => {
    const contractChanged = lastContractRef.current !== contractSymbol;
    if (contractChanged) {
      lastContractRef.current = contractSymbol;
      setViewWindow(resetChartWindow(candles.length, defaultVisible));
      setPriceView(DEFAULT_PRICE_VIEWPORT);
      return;
    }
    setViewWindow((prev) => {
      if (prev.count === 0 && candles.length > 0) {
        return resetChartWindow(candles.length, defaultVisible);
      }
      if (prev.followLatest) {
        const targetCount =
          prev.count > 0
            ? Math.min(candles.length, prev.count)
            : Math.min(candles.length, defaultVisible);
        return resetChartWindow(candles.length, targetCount);
      }
      return clampChartWindow(candles.length, prev.start, prev.count, 8);
    });
  }, [candles.length, contractSymbol, defaultVisible]);

  const dragRef = useRef<{
    pointerId: number;
    mode: 'plot' | 'yaxis' | 'xaxis';
    startClientX: number;
    startClientY: number;
    startWindowStart: number;
    windowCount: number;
    startFollowLatest: boolean;
    startYZoom: number;
    startYOffset: number;
    startYAuto: boolean;
    spanAtStart: number;
  } | null>(null);

  const visibleCandles = useMemo(() => {
    if (candles.length === 0) return [];
    const safe = clampChartWindow(candles.length, viewWindow.start, viewWindow.count, 8);
    return candles.slice(safe.start, safe.start + safe.count);
  }, [candles, viewWindow]);

  const activeBracket = useMemo(() => {
    const openPos = positions.find((p) => p.status === 'OPEN') || positions[0];
    if (openPos) {
      return {
        isPlanned: false,
        entry: openPos.entry_price,
        target: openPos.target_price,
        sl: openPos.sl_price,
        entryTime: openPos.entry_time,
        exitTime: openPos.exit_time,
        exitPrice: openPos.exit_price,
        status: openPos.status,
        reason: openPos.exit_reason,
        optionType: openPos.option_type,
        side: openPos.side || 'BUY',
      };
    }
    if (plannedBracket && candles.length > 0) {
      const lastBar = candles[candles.length - 1];
      const entry = Number(lastBar.close.toFixed(2));
      const target = Number((entry + Math.max(1, plannedBracket.targetPts)).toFixed(2));
      const sl = Number(Math.max(0.05, entry - Math.max(1, plannedBracket.slPts)).toFixed(2));
      return {
        isPlanned: true,
        entry,
        target,
        sl,
        entryTime: lastBar.hhmm || lastBar.time.slice(-5),
        exitTime: '',
        exitPrice: 0,
        status: 'PLANNED' as const,
        reason: plannedBracket.label || 'Strategy Plan',
        optionType: 'CE' as const,
        side: 'BUY' as const,
      };
    }
    return null;
  }, [positions, plannedBracket, candles]);

  const width = 920;
  const padLeft = 16;
  const padRight = 80;
  const padTop = 24;
  const padBottom = 26;
  const volHeight = overlays.volume ? 44 : 0;
  const plotWidth = width - padLeft - padRight;
  const plotHeight = height - padTop - padBottom - volHeight;
  const clipId = useMemo(
    () => `chart-clip-${(strategySlug || 'chart').replace(/[^a-z0-9]/gi, '')}`,
    [strategySlug]
  );

  const baseBounds = useMemo(() => {
    const extra: number[] = [];
    if (overlays.brackets && activeBracket) {
      if (activeBracket.entry > 0) extra.push(activeBracket.entry);
      if (activeBracket.target > 0) extra.push(activeBracket.target);
      if (activeBracket.sl > 0) extra.push(activeBracket.sl);
    }
    if (overlays.ema9 || overlays.ema21 || overlays.vwap) {
      visibleCandles.forEach((c) => {
        if (overlays.ema9 && typeof c.ema9 === 'number') extra.push(c.ema9);
        if (overlays.ema21 && typeof c.ema21 === 'number') extra.push(c.ema21);
        if (overlays.vwap && typeof c.vwap === 'number') extra.push(c.vwap);
      });
    }
    if (overlays.pdhPdl && indicators) {
      if (typeof indicators.pdh === 'number') extra.push(indicators.pdh);
      if (typeof indicators.pdl === 'number') extra.push(indicators.pdl);
    }
    if (overlays.orb && indicators) {
      if (typeof indicators.orb_915_high === 'number') extra.push(indicators.orb_915_high);
      if (typeof indicators.orb_930_high === 'number') extra.push(indicators.orb_930_high);
      if (typeof indicators.option_or_high === 'number') extra.push(indicators.option_or_high);
    }
    return computePriceBounds(visibleCandles, extra);
  }, [visibleCandles, activeBracket, indicators, overlays]);

  const bounds = useMemo(() => {
    if (priceView.yAuto) return baseBounds;
    return computeZoomedPriceBounds(baseBounds, priceView.yZoom, priceView.yOffset);
  }, [baseBounds, priceView]);

  const yOf = useCallback(
    (price: number) => {
      const ratio = (price - bounds.min) / Math.max(0.01, bounds.max - bounds.min);
      return padTop + plotHeight * (1 - ratio);
    },
    [bounds.min, bounds.max, padTop, plotHeight]
  );

  const clampAxisTagY = useCallback(
    (y: number) => Math.max(padTop + 10, Math.min(padTop + plotHeight - 10, y)),
    [padTop, plotHeight]
  );

  const priceOfY = useCallback(
    (svgY: number) => {
      const ratio = 1 - (svgY - padTop) / Math.max(1, plotHeight);
      return bounds.min + ratio * (bounds.max - bounds.min);
    },
    [bounds.min, bounds.max, padTop, plotHeight]
  );

  const maxVol = useMemo(
    () => Math.max(1, ...visibleCandles.map((c) => c.volume || 1)),
    [visibleCandles]
  );

  const activeCandle =
    hoverIdx !== null && visibleCandles[hoverIdx]
      ? visibleCandles[hoverIdx]
      : visibleCandles[visibleCandles.length - 1];

  const yTicks = useMemo(() => {
    const steps = 5;
    const out: number[] = [];
    for (let i = 0; i <= steps; i++) {
      out.push(bounds.min + ((bounds.max - bounds.min) * i) / steps);
    }
    return out;
  }, [bounds]);

  // Attach non-passive wheel listener on containerRef (always mounted)
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const onWheel = (e: WheelEvent) => {
      if (candles.length === 0) return;
      e.preventDefault();
      const svg = svgRef.current;
      let ratio = 0.5;
      let overYAxis = false;
      let overXAxis = false;
      if (svg) {
        const rect = svg.getBoundingClientRect();
        const svgX = ((e.clientX - rect.left) / Math.max(1, rect.width)) * width;
        const svgY = ((e.clientY - rect.top) / Math.max(1, rect.height)) * height;
        overYAxis = svgX >= width - padRight && svgY <= padTop + plotHeight + volHeight;
        overXAxis = svgY >= padTop + plotHeight + volHeight && svgX < width - padRight;
        const plotPxLeft = (padLeft / width) * rect.width;
        const plotPxWidth = (plotWidth / width) * rect.width;
        if (plotPxWidth > 0) {
          ratio = Math.max(0, Math.min(1, (e.clientX - rect.left - plotPxLeft) / plotPxWidth));
        }
      }

      // Vertical zoom when scrolling on price axis or holding Alt
      if (overYAxis || e.altKey) {
        const scaleMult = e.deltaY < 0 ? 1.16 : 0.86;
        setPriceView((prev) => ({
          ...prev,
          yAuto: false,
          yZoom: clampYZoom(prev.yZoom * scaleMult),
        }));
        return;
      }

      // Horizontal zoom on bottom time axis or Ctrl/pinch-to-zoom
      if (overXAxis || e.ctrlKey) {
        const factor = e.deltaY < 0 ? 0.85 : 1.18;
        setViewWindow((prev) =>
          computeZoomWindow(
            candles.length,
            prev.start,
            prev.count,
            factor,
            prev.followLatest ? 1 : ratio,
            8
          )
        );
        return;
      }

      // Horizontal pan with trackpad X or Shift+wheel
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY) * 1.2 || e.shiftKey) {
        const deltaRaw = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        setViewWindow((prev) => {
          const step = Math.max(1, Math.round(prev.count * 0.08)) * (deltaRaw > 0 ? 1 : -1);
          return computePanWindow(candles.length, prev.start, prev.count, step, 8);
        });
        return;
      }

      // Horizontal zoom on plot wheel
      const factor = e.deltaY < 0 ? 0.85 : 1.18;
      setViewWindow((prev) =>
        computeZoomWindow(
          candles.length,
          prev.start,
          prev.count,
          factor,
          prev.followLatest ? 1 : ratio,
          8
        )
      );
    };

    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [candles.length, height, padLeft, padRight, plotHeight, plotWidth, volHeight, width]);

  const handleReset = () => {
    setViewWindow(resetChartWindow(candles.length, defaultVisible));
    setPriceView(DEFAULT_PRICE_VIEWPORT);
  };

  const handlePointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    if (e.button !== 0 || candles.length === 0) return;
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const svgX = ((e.clientX - rect.left) / Math.max(1, rect.width)) * width;
    const svgY = ((e.clientY - rect.top) / Math.max(1, rect.height)) * height;
    const isYAxis = svgX >= width - padRight && svgY <= padTop + plotHeight + volHeight;
    const isXAxis = svgY >= padTop + plotHeight + volHeight && svgX < width - padRight;
    const mode: 'plot' | 'yaxis' | 'xaxis' = isYAxis ? 'yaxis' : isXAxis ? 'xaxis' : 'plot';

    e.currentTarget.setPointerCapture(e.pointerId);
    const curW = viewWindowRef.current;
    const curY = priceViewRef.current;
    dragRef.current = {
      pointerId: e.pointerId,
      mode,
      startClientX: e.clientX,
      startClientY: e.clientY,
      startWindowStart: curW.start,
      windowCount: curW.count,
      startFollowLatest: curW.followLatest,
      startYZoom: curY.yZoom,
      startYOffset: curY.yOffset,
      startYAuto: curY.yAuto,
      spanAtStart: Math.max(1, bounds.max - bounds.min),
    };
    setDraggingMode(mode);
  };

  const handlePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const svg = svgRef.current;
    if (!svg || visibleCandles.length === 0) return;
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const svgX = ((e.clientX - rect.left) / rect.width) * width;
    const svgY = ((e.clientY - rect.top) / rect.height) * height;
    const overYAxis = svgX >= width - padRight && svgY <= padTop + plotHeight + volHeight;
    const overXAxis = svgY >= padTop + plotHeight + volHeight && svgX < width - padRight;
    setHoverAxis(overYAxis ? 'yaxis' : overXAxis ? 'xaxis' : 'none');

    const drag = dragRef.current;
    if (drag && drag.pointerId === e.pointerId) {
      const dxPx = e.clientX - drag.startClientX;
      const dyPx = e.clientY - drag.startClientY;

      if (drag.mode === 'yaxis') {
        // Drag up on price axis zooms in vertically; drag down zooms out
        const zoomFactor = Math.exp(-dyPx * 0.012);
        const nextZoom = clampYZoom(drag.startYZoom * zoomFactor);
        setPriceView((prev) => ({
          ...prev,
          yAuto: false,
          yZoom: nextZoom,
        }));
        return;
      }

      if (drag.mode === 'xaxis') {
        // Drag right on bottom time axis zooms in horizontally; drag left zooms out
        const scaleFactor = Math.exp(-dxPx * 0.008);
        const minBars = Math.min(8, candles.length);
        const desiredCount = Math.max(
          minBars,
          Math.min(candles.length, Math.round(drag.windowCount * scaleFactor))
        );
        const nextStart = drag.startFollowLatest
          ? candles.length - desiredCount
          : drag.startWindowStart + (drag.windowCount - desiredCount) / 2;
        setViewWindow(clampChartWindow(candles.length, nextStart, desiredCount, 8));
        return;
      }

      // Plot drag: horizontal bar pan + vertical price pan
      const plotPxWidth = (plotWidth / width) * rect.width;
      const barsPerPx = drag.windowCount / Math.max(1, plotPxWidth);
      const deltaBars = Math.round(-dxPx * barsPerPx);
      setViewWindow(
        computePanWindow(
          candles.length,
          drag.startWindowStart,
          drag.windowCount,
          deltaBars,
          8
        )
      );

      // Unlock vertical pan smoothly if dragged vertically > 14px or already in manual Y mode
      if (!drag.startYAuto || Math.abs(dyPx) > 14) {
        const plotPxHeight = (plotHeight / height) * rect.height;
        const pricePerPx = drag.spanAtStart / Math.max(1, plotPxHeight);
        const deltaPrice = dyPx * pricePerPx;
        const nextOffset = Number((drag.startYOffset + deltaPrice).toFixed(2));
        setPriceView((prev) => ({
          ...prev,
          yAuto: false,
          yOffset: nextOffset,
        }));
      }
      return;
    }

    if (svgX >= padLeft && svgX <= width - padRight && svgY >= padTop && svgY <= padTop + plotHeight) {
      const slotWLocal = plotWidth / visibleCandles.length;
      const idx = Math.max(0, Math.min(visibleCandles.length - 1, Math.floor((svgX - padLeft) / slotWLocal)));
      setHoverIdx(idx);
      setHoverPriceY(svgY);
    } else {
      setHoverPriceY(null);
    }
  };

  const handlePointerUp = (e: React.PointerEvent<SVGSVGElement>) => {
    if (dragRef.current && dragRef.current.pointerId === e.pointerId) {
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        // ignore if already released
      }
      dragRef.current = null;
      setDraggingMode('none');
    }
  };

  const toggleOverlay = (key: keyof IndicatorState) => {
    setOverlays((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const slotW = visibleCandles.length > 0 ? plotWidth / visibleCandles.length : 10;
  const candleW = Math.max(2, Math.min(12, slotW * 0.64));
  const lastCandle = visibleCandles[visibleCandles.length - 1];
  const ltpY = lastCandle ? yOf(lastCandle.close) : padTop;
  const globalLastCandle = candles[candles.length - 1];

  const buildPolyline = (key: 'ema9' | 'ema21' | 'vwap') => {
    const pts: string[] = [];
    visibleCandles.forEach((c, i) => {
      const val = c[key];
      if (typeof val === 'number') {
        const cx = padLeft + i * slotW + slotW / 2;
        pts.push(`${cx.toFixed(1)},${yOf(val).toFixed(1)}`);
      }
    });
    return pts.join(' ');
  };

  const ema9Pts = overlays.ema9 ? buildPolyline('ema9') : '';
  const ema21Pts = overlays.ema21 ? buildPolyline('ema21') : '';
  const vwapPts = overlays.vwap ? buildPolyline('vwap') : '';

  const hasPdhPdl = Boolean(indicators && (typeof indicators.pdh === 'number' || typeof indicators.pdl === 'number'));
  const isOrbStrategy =
    strategySlug === 'orb_breakout' ||
    strategySlug === 'orm_breakout_15m' ||
    strategySlug === 'nifty_breakout_bot' ||
    strategySlug === 'nifty_breakout_bot_adx' ||
    strategySlug === 'orb_30m' ||
    strategySlug === 'orb_30m_adx' ||
    strategySlug === 'orb_1hr' ||
    strategySlug === 'option_orb_retest_5m';
  const is915Orb = strategySlug === 'orb_breakout' || strategySlug === 'orm_breakout_15m';
  const is30mOrb = strategySlug === 'orb_30m' || strategySlug === 'orb_30m_adx';
  const is1hrOrb = strategySlug === 'orb_1hr';
  const isOptOrbRetest = strategySlug === 'option_orb_retest_5m';
  const orbLevel = isOptOrbRetest
    ? indicators?.option_or_high
    : is1hrOrb
    ? indicators?.orb_1hr_high
    : is30mOrb
    ? indicators?.orb_30m_high
    : is915Orb
    ? (typeof indicators?.orb_915_high === 'number' ? indicators.orb_915_high : indicators?.orb_930_high)
    : (typeof indicators?.orb_930_high === 'number' ? indicators.orb_930_high : indicators?.orb_915_high);
  const orbLabel = isOptOrbRetest ? 'Opt ORH' : is1hrOrb ? '1hr High' : is30mOrb ? '30m High' : is915Orb ? '09:15 High' : '09:30 High';
  const orbBadgePrefix = isOptOrbRetest ? 'ORH' : is1hrOrb ? '1HR' : is30mOrb ? '30M' : is915Orb ? '915' : '930';
  const hasOrb = isOrbStrategy && typeof orbLevel === 'number';

  // Resolve horizontal span of Entry / Target / Stop-Loss bracket on visible candles
  const bracketGeom = useMemo(() => {
    if (!overlays.brackets || !activeBracket || visibleCandles.length === 0) return null;
    let startIdx = 0;
    if (activeBracket.isPlanned) {
      startIdx = Math.max(0, visibleCandles.length - Math.min(10, visibleCandles.length));
    } else if (activeBracket.entryTime) {
      const matchIdx = visibleCandles.findIndex(
        (c) => (c.hhmm || c.time.slice(-5)) === activeBracket.entryTime
      );
      if (matchIdx >= 0) startIdx = matchIdx;
    }
    let endIdx = visibleCandles.length - 1;
    if (!activeBracket.isPlanned && activeBracket.status === 'CLOSED' && activeBracket.exitTime) {
      const exitMatch = visibleCandles.findIndex(
        (c) => (c.hhmm || c.time.slice(-5)) === activeBracket.exitTime
      );
      if (exitMatch >= startIdx) endIdx = exitMatch;
    }
    const xStart = padLeft + startIdx * slotW;
    const xEnd = Math.min(width - padRight, padLeft + (endIdx + 1) * slotW);
    const entryCenterX = padLeft + startIdx * slotW + slotW / 2;
    return {
      xStart,
      xEnd: Math.max(xStart + slotW, xEnd),
      entryCenterX,
      hasMatchedEntryBar:
        !activeBracket.isPlanned &&
        visibleCandles.some((c) => (c.hhmm || c.time.slice(-5)) === activeBracket.entryTime),
    };
  }, [overlays.brackets, activeBracket, visibleCandles, slotW, width, padLeft, padRight]);

  return (
    <div
      ref={containerRef}
      data-testid="candlestick-chart"
      data-view-start={viewWindow.start}
      data-view-count={viewWindow.count}
      data-total-bars={candles.length}
      data-follow-latest={String(viewWindow.followLatest)}
      data-y-zoom={priceView.yZoom.toFixed(2)}
      data-y-auto={String(priceView.yAuto)}
      className="relative w-full select-none"
    >
      {visibleCandles.length === 0 ? (
        <div className="flex h-[320px] items-center justify-center text-sm text-slate-500 dark:text-slate-400">
          Waiting for live candle data…
        </div>
      ) : (
        <>
          {/* Interactive Toolbar: Timeframe, Indicators, Horizontal & Vertical Zoom/Pan */}
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 px-1">
            <div className="flex flex-wrap items-center gap-1.5">
              {toolbarExtra}
              <button
                type="button"
                aria-pressed={overlays.ema9}
                onClick={() => toggleOverlay('ema9')}
                className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                  overlays.ema9
                    ? 'border-emerald-500/45 bg-emerald-500/12 text-emerald-700 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-300'
                    : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                }`}
              >
                <span className="inline-block h-0.5 w-2.5 bg-emerald-500 dark:bg-emerald-400" />
                EMA 9
              </button>
              <button
                type="button"
                aria-pressed={overlays.ema21}
                onClick={() => toggleOverlay('ema21')}
                className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                  overlays.ema21
                    ? 'border-rose-500/45 bg-rose-500/12 text-rose-700 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-300'
                    : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                }`}
              >
                <span className="inline-block h-0.5 w-2.5 bg-rose-500 dark:bg-rose-400" />
                EMA 21
              </button>
              <button
                type="button"
                aria-pressed={overlays.vwap}
                onClick={() => toggleOverlay('vwap')}
                className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                  overlays.vwap
                    ? 'border-amber-500/45 bg-amber-500/12 text-amber-700 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300'
                    : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                }`}
              >
                <span className="inline-block h-0.5 w-2.5 bg-amber-500 dark:bg-amber-400" />
                VWAP
              </button>
              {hasPdhPdl && (
                <button
                  type="button"
                  aria-pressed={overlays.pdhPdl}
                  onClick={() => toggleOverlay('pdhPdl')}
                  className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                    overlays.pdhPdl
                      ? 'border-emerald-500/45 bg-emerald-500/12 text-emerald-700 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-300'
                      : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                  }`}
                >
                  PDH/PDL
                </button>
              )}
              {hasOrb && (
                <button
                  type="button"
                  aria-pressed={overlays.orb}
                  onClick={() => toggleOverlay('orb')}
                  className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                    overlays.orb
                      ? 'border-emerald-500/45 bg-emerald-500/12 text-emerald-700 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-300'
                      : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                  }`}
                >
                  {orbLabel}
                </button>
              )}
              <button
                type="button"
                aria-pressed={overlays.volume}
                onClick={() => toggleOverlay('volume')}
                className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                  overlays.volume
                    ? 'border-violet-500/45 bg-violet-500/12 text-violet-700 dark:border-violet-500/40 dark:bg-violet-500/12 dark:text-violet-300'
                    : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                }`}
              >
                Vol
              </button>
              {activeBracket && (
                <button
                  type="button"
                  aria-pressed={overlays.brackets}
                  onClick={() => toggleOverlay('brackets')}
                  className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-mono transition-colors ${
                    overlays.brackets
                      ? 'border-violet-500/45 bg-violet-500/12 text-violet-700 dark:border-violet-500/40 dark:bg-violet-500/12 dark:text-violet-300'
                      : 'border-slate-300 dark:border-violet-300/20 bg-white/80 dark:bg-[#100D1B]/75 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                  }`}
                >
                  Target & SL
                </button>
              )}
            </div>
          </div>

          {/* OHLC + Active Target / Entry / Stop-Loss Top Readout */}
          <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 px-1 text-xs">
            <div className="flex flex-wrap items-center gap-3 font-mono tabular-nums">
              <span className="font-semibold text-slate-900 dark:text-slate-100">{contractSymbol}</span>
              {activeCandle && (
                <>
                  <span className="text-slate-500 dark:text-slate-400">{activeCandle.time}</span>
                  <span className="text-slate-500 dark:text-slate-400">
                    O <span className="text-slate-800 dark:text-slate-200">{activeCandle.open.toFixed(2)}</span>
                  </span>
                  <span className="text-slate-500 dark:text-slate-400">
                    H <span className="text-slate-800 dark:text-slate-200">{activeCandle.high.toFixed(2)}</span>
                  </span>
                  <span className="text-slate-500 dark:text-slate-400">
                    L <span className="text-slate-800 dark:text-slate-200">{activeCandle.low.toFixed(2)}</span>
                  </span>
                  <span className="text-slate-500 dark:text-slate-400">
                    C{' '}
                    <span className={activeCandle.close >= activeCandle.open ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}>
                      {activeCandle.close.toFixed(2)}
                    </span>
                  </span>
                </>
              )}
              {overlays.brackets && activeBracket && (
                <span className="text-slate-500 dark:text-slate-400">
                  {activeBracket.isPlanned ? 'Plan' : 'Trade'}{' '}
                  <span className="text-violet-600 dark:text-violet-300">Entry {activeBracket.entry.toFixed(2)}</span>
                  {activeBracket.target > 0 && activeBracket.sl > 0 ? (
                    <>
                      {' · '}
                      <span className="text-emerald-600 dark:text-emerald-400">Target {activeBracket.target.toFixed(2)}</span>
                      {' · '}
                      <span className="text-rose-600 dark:text-rose-400">SL {activeBracket.sl.toFixed(2)}</span>
                    </>
                  ) : (
                    <>
                      {' · '}
                      <span className="text-emerald-600 dark:text-emerald-400">Trail / Dynamic Exit</span>
                    </>
                  )}
                </span>
              )}
            </div>
            <div className="text-[10px] font-mono text-slate-500">
              Drag plot to pan · Drag bottom axis for H-zoom · Drag price axis for V-zoom · Double-click to reset
            </div>
          </div>

          {/* Interactive Chart Canvas */}
          <div
            className={`relative w-full touch-none rounded-lg border border-violet-500/20 bg-white/85 dark:border-violet-300/15 dark:bg-[#0E0B18]/75 ${
              draggingMode === 'yaxis' || hoverAxis === 'yaxis'
                ? 'cursor-ns-resize'
                : draggingMode === 'xaxis' || hoverAxis === 'xaxis'
                ? 'cursor-ew-resize'
                : draggingMode === 'plot'
                ? 'cursor-grabbing'
                : 'cursor-grab'
            }`}
          >
            <svg
              ref={svgRef}
              data-testid="candlestick-chart-svg"
              viewBox={`0 0 ${width} ${height}`}
              className="w-full overflow-visible"
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              onPointerCancel={handlePointerUp}
              onDoubleClick={handleReset}
              onMouseLeave={() => {
                setHoverIdx(null);
                setHoverPriceY(null);
                setHoverAxis('none');
              }}
            >
              <defs>
                <clipPath id={clipId}>
                  <rect x={padLeft} y={padTop} width={plotWidth} height={plotHeight + volHeight} />
                </clipPath>
              </defs>

              {/* Right Price Axis Drag Strip */}
              <rect
                x={width - padRight}
                y={padTop}
                width={padRight}
                height={plotHeight + volHeight}
                fill={hoverAxis === 'yaxis' || draggingMode === 'yaxis' ? 'rgba(167, 139, 250, 0.08)' : 'transparent'}
              />

              {/* Bottom Time Axis Drag Strip */}
              <rect
                x={padLeft}
                y={padTop + plotHeight + volHeight}
                width={plotWidth}
                height={height - (padTop + plotHeight + volHeight)}
                fill={hoverAxis === 'xaxis' || draggingMode === 'xaxis' ? 'rgba(167, 139, 250, 0.08)' : 'transparent'}
              />

              {/* Horizontal gridlines + Y-axis labels */}
              {yTicks.map((tick, idx) => {
                const y = yOf(tick);
                return (
                  <g key={idx}>
                    <line
                      x1={padLeft}
                      x2={width - padRight}
                      y1={y}
                      y2={y}
                      stroke={isDark ? 'rgba(196, 181, 253, 0.14)' : 'rgba(124, 58, 237, 0.14)'}
                      strokeWidth={1}
                      strokeDasharray="2 3"
                    />
                    <text
                      x={width - padRight + 8}
                      y={y + 3.5}
                      fill={isDark ? '#A7A3B8' : '#475569'}
                      fontSize="10"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {tick.toFixed(1)}
                    </text>
                  </g>
                );
              })}

              {/* Clipped Plot Area */}
              <g clipPath={`url(#${clipId})`}>
                {/* Session boundary dividers */}
                {visibleCandles.map((c, i) => {
                  if (i === 0) return null;
                  if (c.date !== visibleCandles[i - 1].date) {
                    const bx = padLeft + i * slotW;
                    return (
                      <line
                        key={`sep-${c.date}-${i}`}
                        x1={bx}
                        x2={bx}
                        y1={padTop}
                        y2={height - padBottom}
                        stroke={isDark ? '#2B3340' : '#CBD5E1'}
                        strokeWidth={1}
                        strokeDasharray="4 4"
                      />
                    );
                  }
                  return null;
                })}

                {/* Active / Planned Target, Entry, Stop-Loss Zones */}
                {overlays.brackets && activeBracket && bracketGeom && (
                  <g>
                    {activeBracket.target > 0 && activeBracket.sl > 0 && (
                      <>
                        {/* Green Target Box */}
                        <rect
                          x={bracketGeom.xStart}
                          y={Math.min(yOf(activeBracket.target), yOf(activeBracket.entry))}
                          width={Math.max(8, bracketGeom.xEnd - bracketGeom.xStart)}
                          height={Math.max(2, Math.abs(yOf(activeBracket.entry) - yOf(activeBracket.target)))}
                          fill={activeBracket.isPlanned ? 'rgba(34, 197, 94, 0.09)' : 'rgba(34, 197, 94, 0.14)'}
                        />
                        <rect
                          x={bracketGeom.xStart}
                          y={Math.min(yOf(activeBracket.entry), yOf(activeBracket.sl))}
                          width={Math.max(8, bracketGeom.xEnd - bracketGeom.xStart)}
                          height={Math.max(2, Math.abs(yOf(activeBracket.sl) - yOf(activeBracket.entry)))}
                          fill={activeBracket.isPlanned ? 'rgba(239, 68, 68, 0.09)' : 'rgba(239, 68, 68, 0.14)'}
                        />

                        {/* Target line */}
                        <line
                          x1={padLeft}
                          x2={width - padRight}
                          y1={yOf(activeBracket.target)}
                          y2={yOf(activeBracket.target)}
                          stroke="#22C55E"
                          strokeWidth={1.3}
                          strokeDasharray={activeBracket.isPlanned ? '4 3' : undefined}
                        />
                        <line
                          x1={padLeft}
                          x2={width - padRight}
                          y1={yOf(activeBracket.sl)}
                          y2={yOf(activeBracket.sl)}
                          stroke="#EF4444"
                          strokeWidth={1.3}
                          strokeDasharray={activeBracket.isPlanned ? '4 3' : undefined}
                        />

                        {/* Inline Zone Labels */}
                        <text
                          x={bracketGeom.xStart + 6}
                          y={yOf(activeBracket.target) - 4}
                          fill={isDark ? '#4ADE80' : '#047857'}
                          fontSize="9.5"
                          fontFamily="JetBrains Mono, monospace"
                          fontWeight="600"
                        >
                          Target {activeBracket.target.toFixed(1)}
                        </text>
                        <text
                          x={bracketGeom.xStart + 6}
                          y={yOf(activeBracket.sl) + 11}
                          fill={isDark ? '#F87171' : '#DC2626'}
                          fontSize="9.5"
                          fontFamily="JetBrains Mono, monospace"
                          fontWeight="600"
                        >
                          Stop Loss {activeBracket.sl.toFixed(1)}
                        </text>
                      </>
                    )}

                    {/* Entry Line */}
                    {activeBracket.entry > 0 && (
                      <line
                        x1={padLeft}
                        x2={width - padRight}
                        y1={yOf(activeBracket.entry)}
                        y2={yOf(activeBracket.entry)}
                        stroke="#8B5CF6"
                        strokeWidth={1.3}
                        strokeDasharray={activeBracket.isPlanned ? '3 3' : undefined}
                      />
                    )}

                    {/* Entry Candle Arrow Marker */}
                    {bracketGeom.hasMatchedEntryBar && (
                      <g transform={`translate(${bracketGeom.entryCenterX}, ${yOf(activeBracket.entry)})`}>
                        <polygon points="0,-5 -5,5 5,5" fill="#8B5CF6" />
                        <text
                          x={8}
                          y={3}
                          fill={isDark ? '#DDD6FE' : '#6D28D9'}
                          fontSize="9.5"
                          fontFamily="JetBrains Mono, monospace"
                          fontWeight="700"
                        >
                          {activeBracket.side === 'SELL' ? 'SELL' : 'BUY'} {activeBracket.entry.toFixed(1)}
                        </text>
                      </g>
                    )}
                  </g>
                )}

                {/* Strategy Reference Horizontal Levels: PDH/PDL or ORB High */}
                {overlays.pdhPdl && indicators && typeof indicators.pdh === 'number' && (
                  <line
                    x1={padLeft}
                    x2={width - padRight}
                    y1={yOf(indicators.pdh)}
                    y2={yOf(indicators.pdh)}
                    stroke="#22C55E"
                    strokeWidth={1.4}
                    strokeDasharray="5 3"
                  />
                )}
                {overlays.pdhPdl && indicators && typeof indicators.pdl === 'number' && (
                  <line
                    x1={padLeft}
                    x2={width - padRight}
                    y1={yOf(indicators.pdl)}
                    y2={yOf(indicators.pdl)}
                    stroke="#EF4444"
                    strokeWidth={1.4}
                    strokeDasharray="5 3"
                  />
                )}
                {hasOrb && overlays.orb && typeof orbLevel === 'number' && (
                  <line
                    x1={padLeft}
                    x2={width - padRight}
                    y1={yOf(orbLevel)}
                    y2={yOf(orbLevel)}
                    stroke="#22C55E"
                    strokeWidth={1.4}
                  />
                )}

                {/* Candles + Volume */}
                {visibleCandles.map((c, i) => {
                  const cx = padLeft + i * slotW + slotW / 2;
                  const isUp = c.close >= c.open;
                  const color = isUp ? '#22C55E' : '#EF4444';
                  const yHigh = yOf(c.high);
                  const yLow = yOf(c.low);
                  const yOpen = yOf(c.open);
                  const yClose = yOf(c.close);
                  const bodyTop = Math.min(yOpen, yClose);
                  const bodyH = Math.max(2, Math.abs(yClose - yOpen));
                  const vH = overlays.volume ? ((c.volume || 1) / maxVol) * (volHeight - 8) : 0;
                  const vY = height - padBottom - vH;

                  return (
                    <g key={c.ts + '-' + i}>
                      <line x1={cx} x2={cx} y1={yHigh} y2={yLow} stroke={color} strokeWidth={1.2} />
                      <rect
                        x={cx - candleW / 2}
                        y={bodyTop}
                        width={candleW}
                        height={bodyH}
                        fill={color}
                        rx={1}
                      />
                      {overlays.volume && (
                        <rect
                          x={cx - candleW / 2}
                          y={vY}
                          width={candleW}
                          height={vH}
                          fill={isUp ? 'rgba(34, 197, 94, 0.25)' : 'rgba(239, 68, 68, 0.25)'}
                          rx={1}
                        />
                      )}
                    </g>
                  );
                })}

                {/* EMA9 / EMA21 / VWAP Curves */}
                {vwapPts && (
                  <polyline fill="none" stroke="#F59E0B" strokeWidth={1.6} points={vwapPts} />
                )}
                {ema21Pts && (
                  <polyline fill="none" stroke="#FB7185" strokeWidth={1.4} points={ema21Pts} />
                )}
                {ema9Pts && (
                  <polyline fill="none" stroke="#34D399" strokeWidth={1.4} points={ema9Pts} />
                )}

                {/* Current LTP dashed line */}
                <line
                  x1={padLeft}
                  x2={width - padRight}
                  y1={ltpY}
                  y2={ltpY}
                  stroke="#F59E0B"
                  strokeWidth={1}
                  strokeDasharray="2 2"
                />
              </g>

              {/* Non-overlapping X-axis Timestamp Labels */}
              {(() => {
                const selectedTicks: Array<{ idx: number; x: number; isSession: boolean }> = [];
                const sessionStarts: number[] = [];
                for (let i = 0; i < visibleCandles.length; i++) {
                  if (i > 0 && visibleCandles[i].date !== visibleCandles[i - 1].date) {
                    sessionStarts.push(i);
                  }
                }
                for (const i of sessionStarts) {
                  const x = padLeft + i * slotW + slotW / 2;
                  if (x < padLeft + 34 || x > width - padRight - 34) continue;
                  if (selectedTicks.every((t) => Math.abs(t.x - x) >= 84)) {
                    selectedTicks.push({ idx: i, x, isSession: true });
                  }
                }
                const stride = Math.max(1, Math.ceil(visibleCandles.length / 7));
                for (let i = 0; i < visibleCandles.length; i += stride) {
                  const x = padLeft + i * slotW + slotW / 2;
                  if (x < padLeft + 22 || x > width - padRight - 22) continue;
                  const ok = selectedTicks.every((t) => Math.abs(t.x - x) >= (t.isSession ? 84 : 68));
                  if (ok) {
                    selectedTicks.push({ idx: i, x, isSession: false });
                  }
                }
                return selectedTicks.map(({ idx, x, isSession }) => {
                  const c = visibleCandles[idx];
                  const label = isSession ? `${c.date.slice(5)} ${c.time.slice(-5)}` : c.time.slice(-5);
                  return (
                    <text
                      key={`xtick-${idx}`}
                      x={x}
                      y={height - 6}
                      textAnchor="middle"
                      fill={isSession ? (isDark ? '#94A3B8' : '#334155') : isDark ? '#6E7787' : '#64748B'}
                      fontSize="10"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {label}
                    </text>
                  );
                });
              })()}

              {/* De-overlapped Right-Axis Strategy, Bracket & LTP Badges */}
              {(() => {
                interface AxisBadge {
                  key: string;
                  rawY: number;
                  y: number;
                  fill: string;
                  textColor: string;
                  fontWeight: string;
                  label: string;
                }
                const minBadgeY = padTop + 10;
                const maxBadgeY = padTop + plotHeight - 10;
                const clampY = (val: number) => Math.max(minBadgeY, Math.min(maxBadgeY, val));
                const badges: AxisBadge[] = [];

                if (overlays.pdhPdl && indicators && typeof indicators.pdh === 'number') {
                  badges.push({
                    key: 'pdh',
                    rawY: clampY(yOf(indicators.pdh)),
                    y: clampY(yOf(indicators.pdh)),
                    fill: '#15803D',
                    textColor: '#ECFDF5',
                    fontWeight: '600',
                    label: `PDH ${indicators.pdh.toFixed(1)}`,
                  });
                }
                if (overlays.pdhPdl && indicators && typeof indicators.pdl === 'number') {
                  badges.push({
                    key: 'pdl',
                    rawY: clampY(yOf(indicators.pdl)),
                    y: clampY(yOf(indicators.pdl)),
                    fill: '#B91C1C',
                    textColor: '#FEF2F2',
                    fontWeight: '600',
                    label: `PDL ${indicators.pdl.toFixed(1)}`,
                  });
                }
                if (hasOrb && overlays.orb && typeof orbLevel === 'number') {
                  badges.push({
                    key: 'orb',
                    rawY: clampY(yOf(orbLevel)),
                    y: clampY(yOf(orbLevel)),
                    fill: '#15803D',
                    textColor: '#ECFDF5',
                    fontWeight: '600',
                    label: `${orbBadgePrefix} ${orbLevel.toFixed(1)}`,
                  });
                }
                if (overlays.brackets && activeBracket && activeBracket.target > 0) {
                  badges.push({
                    key: 'tgt',
                    rawY: clampY(yOf(activeBracket.target)),
                    y: clampY(yOf(activeBracket.target)),
                    fill: '#15803D',
                    textColor: '#ECFDF5',
                    fontWeight: '600',
                    label: `TGT ${activeBracket.target.toFixed(1)}`,
                  });
                }
                if (overlays.brackets && activeBracket && activeBracket.entry > 0) {
                  badges.push({
                    key: 'ent',
                    rawY: clampY(yOf(activeBracket.entry)),
                    y: clampY(yOf(activeBracket.entry)),
                    fill: '#7C3AED',
                    textColor: '#FFFFFF',
                    fontWeight: '600',
                    label: `ENT ${activeBracket.entry.toFixed(1)}`,
                  });
                }
                if (overlays.brackets && activeBracket && activeBracket.sl > 0) {
                  badges.push({
                    key: 'sl',
                    rawY: clampY(yOf(activeBracket.sl)),
                    y: clampY(yOf(activeBracket.sl)),
                    fill: '#B91C1C',
                    textColor: '#FEF2F2',
                    fontWeight: '600',
                    label: `SL ${activeBracket.sl.toFixed(1)}`,
                  });
                }
                badges.push({
                  key: 'ltp',
                  rawY: clampY(ltpY),
                  y: clampY(ltpY),
                  fill: '#F59E0B',
                  textColor: '#090B0E',
                  fontWeight: '700',
                  label: `LTP ${(viewWindow.followLatest ? globalLastCandle.close : lastCandle.close).toFixed(1)}`,
                });

                badges.sort((a, b) => a.rawY - b.rawY);
                const minGap = 19;
                for (let i = 1; i < badges.length; i++) {
                  if (badges[i].y - badges[i - 1].y < minGap) {
                    badges[i].y = badges[i - 1].y + minGap;
                  }
                }
                if (badges.length > 0 && badges[badges.length - 1].y > maxBadgeY) {
                  badges[badges.length - 1].y = maxBadgeY;
                  for (let i = badges.length - 2; i >= 0; i--) {
                    if (badges[i + 1].y - badges[i].y < minGap) {
                      badges[i].y = badges[i + 1].y - minGap;
                    }
                  }
                  if (badges[0].y < minBadgeY) {
                    badges[0].y = minBadgeY;
                    for (let i = 1; i < badges.length; i++) {
                      if (badges[i].y - badges[i - 1].y < minGap) {
                        badges[i].y = Math.min(maxBadgeY, badges[i - 1].y + minGap);
                      }
                    }
                  }
                }

                return badges.map((b) => (
                  <g
                    key={b.key}
                    data-axis-badge={b.key}
                    transform={`translate(${width - padRight + 2}, ${b.y - 9})`}
                  >
                    <rect width={74} height={18} rx={3} fill={b.fill} />
                    <text
                      x={37}
                      y={12}
                      textAnchor="middle"
                      fill={b.textColor}
                      fontSize="9.5"
                      fontFamily="JetBrains Mono, monospace"
                      fontWeight={b.fontWeight}
                    >
                      {b.label}
                    </text>
                  </g>
                ));
              })()}

              {/* Hover Crosshair */}
              {hoverIdx !== null && visibleCandles[hoverIdx] && draggingMode === 'none' && (
                <g pointerEvents="none">
                  <line
                    x1={padLeft + hoverIdx * slotW + slotW / 2}
                    x2={padLeft + hoverIdx * slotW + slotW / 2}
                    y1={padTop}
                    y2={height - padBottom}
                    stroke="#6D5E8C"
                    strokeWidth={1}
                    strokeDasharray="3 3"
                  />
                  {hoverPriceY !== null && (
                    <>
                      <line
                        x1={padLeft}
                        x2={width - padRight}
                        y1={hoverPriceY}
                        y2={hoverPriceY}
                        stroke="#6D5E8C"
                        strokeWidth={1}
                        strokeDasharray="3 3"
                      />
                      <g transform={`translate(${width - padRight + 2}, ${clampAxisTagY(hoverPriceY) - 9})`}>
                        <rect width={74} height={18} rx={3} fill={isDark ? '#1C172C' : '#18132B'} stroke="#8B5CF6" strokeWidth={0.7} />
                        <text x={37} y={12} textAnchor="middle" fill="#FFFFFF" fontSize="9.5" fontFamily="JetBrains Mono, monospace">
                          {priceOfY(hoverPriceY).toFixed(1)}
                        </text>
                      </g>
                    </>
                  )}
                </g>
              )}
            </svg>
          </div>
        </>
      )}
    </div>
  );
};
