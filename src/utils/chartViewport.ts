export interface ChartWindow {
  start: number;
  count: number;
  followLatest: boolean;
}

export function clampChartWindow(
  totalBars: number,
  start: number,
  count: number,
  minBars = 10
): ChartWindow {
  if (totalBars <= 0) {
    return { start: 0, count: 0, followLatest: true };
  }
  const effectiveMin = Math.min(minBars, totalBars);
  const clampedCount = Math.max(effectiveMin, Math.min(totalBars, Math.round(count)));
  const maxStart = Math.max(0, totalBars - clampedCount);
  const clampedStart = Math.max(0, Math.min(maxStart, Math.round(start)));
  return {
    start: clampedStart,
    count: clampedCount,
    followLatest: clampedStart >= maxStart,
  };
}

export function resetChartWindow(totalBars: number, defaultCount = 72): ChartWindow {
  if (totalBars <= 0) {
    return { start: 0, count: 0, followLatest: true };
  }
  const count = Math.min(totalBars, Math.max(1, defaultCount));
  const start = Math.max(0, totalBars - count);
  return { start, count, followLatest: true };
}

export function computeZoomWindow(
  totalBars: number,
  startIdx: number,
  visibleCount: number,
  zoomFactor: number,
  anchorRatio = 0.5,
  minBars = 10
): ChartWindow {
  if (totalBars <= 0) {
    return { start: 0, count: 0, followLatest: true };
  }
  const clampedRatio = Math.max(0, Math.min(1, anchorRatio));
  const safeCount = Math.max(1, visibleCount);
  const anchorBar = startIdx + clampedRatio * safeCount;

  let nextCount = Math.round(safeCount * zoomFactor);
  if (zoomFactor < 1 && nextCount >= safeCount) {
    nextCount = safeCount - Math.max(2, Math.round(safeCount * 0.12));
  } else if (zoomFactor > 1 && nextCount <= safeCount) {
    nextCount = safeCount + Math.max(2, Math.round(safeCount * 0.12));
  }

  const effectiveMin = Math.min(minBars, totalBars);
  nextCount = Math.max(effectiveMin, Math.min(totalBars, nextCount));
  const nextStart = anchorBar - clampedRatio * nextCount;
  return clampChartWindow(totalBars, nextStart, nextCount, minBars);
}

export function computePanWindow(
  totalBars: number,
  startIdx: number,
  visibleCount: number,
  deltaBars: number,
  minBars = 8
): ChartWindow {
  return clampChartWindow(totalBars, startIdx + deltaBars, visibleCount, minBars);
}

export interface PriceViewport {
  yZoom: number;
  yOffset: number;
  yAuto: boolean;
}

export const DEFAULT_PRICE_VIEWPORT: PriceViewport = {
  yZoom: 1,
  yOffset: 0,
  yAuto: true,
};

export function clampYZoom(yZoom: number): number {
  if (!Number.isFinite(yZoom)) return 1;
  return Math.max(0.25, Math.min(6, Number(yZoom.toFixed(3))));
}

export function computeZoomedPriceBounds(
  baseBounds: { min: number; max: number },
  yZoom: number,
  yOffset = 0
): { min: number; max: number } {
  const safeZoom = clampYZoom(yZoom);
  const rawSpan = Math.max(1, baseBounds.max - baseBounds.min);
  const mid = (baseBounds.min + baseBounds.max) / 2 + yOffset;
  const halfSpan = (rawSpan / 2) / safeZoom;
  const min = Math.max(0, Number((mid - halfSpan).toFixed(2)));
  const max = Math.max(min + 0.5, Number((mid + halfSpan).toFixed(2)));
  return { min, max };
}

