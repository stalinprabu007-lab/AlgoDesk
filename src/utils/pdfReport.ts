import { jsPDF } from 'jspdf';
import { BacktestResult, StrategyPerformanceReport } from '../types/trading';
import {
  formatStrikeLabel,
  getItmDepth,
  getPlaybookRLabel,
  getPlaybookTrailBadge,
  getStrikeAnchor,
  getStrategyDisplayMeta,
} from './strategyMeta';

export interface EquityPointInput {
  label: string;
  equity: number;
  drawdown: number;
}

export interface EquityDiagramGeometry {
  minVal: number;
  maxVal: number;
  zeroY: number;
  equityCoords: Array<{ x: number; y: number; label: string; equity: number }>;
  drawdownBars: Array<{ x: number; y: number; w: number; h: number; drawdown: number }>;
  xTicks: Array<{ x: number; label: string }>;
}

export function formatPdfINR(value: number, signed = false, withDecimals = false): string {
  const safe = Number.isFinite(value) ? value : 0;
  const abs = Math.abs(safe);
  const formatted = new Intl.NumberFormat('en-IN', {
    minimumFractionDigits: withDecimals ? 2 : 0,
    maximumFractionDigits: withDecimals ? 2 : 0,
  }).format(abs);
  if (signed) {
    if (safe > 0) return `+Rs. ${formatted}`;
    if (safe < 0) return `-Rs. ${formatted}`;
    return `Rs. ${formatted}`;
  }
  return `${safe < 0 ? '-' : ''}Rs. ${formatted}`;
}

export function sanitizePdfText(text: string): string {
  return String(text || '')
    .replace(/₹/g, 'Rs. ')
    .replace(/Δ/g, 'D')
    .replace(/≥/g, '>=')
    .replace(/≤/g, '<=')
    .replace(/[–—]/g, '-')
    .replace(/→/g, '->')
    .replace(/·/g, ' | ')
    .replace(/\s+/g, ' ')
    .trim();
}

export interface StrategyDetailsInput {
  slug: string;
  name: string;
  filename?: string;
  description?: string;
  index_symbol?: string;
  timeframe?: string;
  mode?: string;
  apply_on?: string;
  strike_mode?: string;
  lots?: number;
  target_pts?: number;
  sl_pts?: number;
  trail_trigger_pts?: number;
  trail_dist_pts?: number;
  force_exit_time?: string;
  max_trades_per_day?: number;
  no_trade_start?: string;
  no_trade_end?: string;
  max_daily_loss?: number;
}

export interface StrategyDetailsSummary {
  rows: Array<{ label: string; value: string }>;
  descriptionText: string;
}

export function buildStrategyDetailsSummary(input: StrategyDetailsInput): StrategyDetailsSummary {
  const idx: 'NIFTY' | 'SENSEX' =
    String(input.index_symbol || 'NIFTY').toUpperCase() === 'SENSEX' ? 'SENSEX' : 'NIFTY';
  const tf = String(input.timeframe || '5m').toUpperCase();
  const lots = Math.max(1, Number(input.lots || 1));
  const lotUnits = idx === 'SENSEX' ? lots * 20 : lots * 65;
  const applyRaw = String(input.apply_on || 'BOTH').toUpperCase();
  const applyLabel = applyRaw === 'BOTH' ? 'Both CE & PE' : applyRaw;
  const depth = getItmDepth(input.strike_mode);
  const anchor = getStrikeAnchor(input.strike_mode, input.slug);
  const strikeLabel = `${formatStrikeLabel(depth)} (${anchor} IST)`;

  const meta = getStrategyDisplayMeta(
    {
      slug: input.slug,
      target_pts: input.target_pts,
      sl_pts: input.sl_pts,
      trail_trigger_pts: input.trail_trigger_pts,
      trail_dist_pts: input.trail_dist_pts,
      index_symbol: idx,
      strike_mode: input.strike_mode,
    },
    input.slug
  );

  const tgt = Number(input.target_pts ?? 0);
  const sl = Number(input.sl_pts ?? 0);
  const hasCustomTrail = input.trail_trigger_pts !== undefined && Number(input.trail_trigger_pts) > 0;
  let bracketRule = '';
  if (meta.isRenko) {
    bracketRule = `${meta.renkoRuleLabel} | Exit on 1st Red block close`;
  } else if (meta.isPlaybook5m) {
    const tStr = tgt > 0 ? `+${tgt} pts` : getPlaybookRLabel(input.slug);
    const sStr = sl > 0 ? `-${sl} pts` : 'Swing Low';
    const trailStr = hasCustomTrail ? meta.trailingSlLabel : `${getPlaybookTrailBadge(input.slug)} Breakeven & Trail`;
    bracketRule = `Target ${tStr} | SL ${sStr} | ${trailStr}`;
  } else if (meta.isOrb30m) {
    const tVal = tgt > 0 ? tgt : 30;
    const sStr = sl > 0 ? `Low or -${sl} pts` : 'Low or -10 pts';
    bracketRule = `Target +${tVal} pts | SL ${sStr}${meta.trailingSlLabel ? ` | ${meta.trailingSlLabel}` : ' | Trail Off'}`;
  } else if (meta.isSpotOrb30m || meta.isOrb1hr) {
    const tVal = tgt > 0 ? tgt : 24;
    const sVal = sl > 0 ? sl : 10;
    bracketRule = `Target +${tVal} pts | SL -${sVal} pts${meta.trailingSlLabel ? ` | ${meta.trailingSlLabel}` : ' | Trail Off'}`;
  } else {
    bracketRule = `Target +${tgt > 0 ? tgt : 20} pts | SL -${sl > 0 ? sl : 10} pts${meta.trailingSlLabel ? ` | ${meta.trailingSlLabel}` : ''}`;
  }

  const maxTrades = Math.min(2, Math.max(1, Number(input.max_trades_per_day ?? 2)));
  const maxLoss = Number(input.max_daily_loss ?? 1000);
  const ntzStart = input.no_trade_start ?? '11:00';
  const ntzEnd = input.no_trade_end ?? '12:30';
  const exitTime = input.force_exit_time || '15:10';
  const scriptName = input.filename || `${input.slug}.py`;

  const rawDesc =
    (input.description && input.description.trim()) ||
    (meta.isPlaybook5m ? meta.playbookBacktestDesc : '') ||
    (meta.isRenko ? `${meta.renkoBacktestDesc}. Exits on 1st Red block close or daily risk/time cutoff.` : '') ||
    `${input.name} automated ${tf} option buying strategy on ${idx} (${applyLabel}) with disciplined stop-loss, daily loss cap, and scheduled square-off.`;

  return {
    rows: [
      {
        label: 'Setup',
        value: sanitizePdfText(`${idx} | ${tf} | ${applyLabel} | ${strikeLabel} | ${lots} lot(s) (${lotUnits} qty)`),
      },
      {
        label: 'Script / Mode',
        value: sanitizePdfText(`${scriptName}${input.mode ? ` | Mode: ${input.mode}` : ''}`),
      },
      {
        label: 'Target & SL',
        value: sanitizePdfText(bracketRule),
      },
      {
        label: 'Risk & Session',
        value: sanitizePdfText(
          `Max ${maxTrades}/day | Daily Cap ${formatPdfINR(maxLoss)} | NTZ ${ntzStart && ntzEnd ? `${ntzStart}-${ntzEnd}` : 'Off'} | Force Exit ${exitTime} IST`
        ),
      },
    ],
    descriptionText: sanitizePdfText(rawDesc),
  };
}

function drawStrategyDetailsBox(doc: jsPDF, startY: number, details: StrategyDetailsSummary): number {
  const boxX = 12;
  const boxW = 186;
  const innerX = boxX + 4;
  const valueOffset = 25;
  const maxTextW = boxW - 8;
  const maxValW = maxTextW - valueOffset;
  const rowLineH = 4.0;
  const descLineH = 3.8;

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(7.5);
  const splitRows = details.rows.map((row) => ({
    label: row.label,
    lines: doc.splitTextToSize(row.value, maxValW) as string[],
  }));
  const kvRowsH = splitRows.reduce((acc, r) => acc + Math.max(1, r.lines.length) * rowLineH + 0.5, 0);

  doc.setFontSize(7.6);
  const descLines: string[] = doc.splitTextToSize(`Rules: ${details.descriptionText}`, maxTextW);
  const boxH = 10 + kvRowsH + descLines.length * descLineH + 3.5;

  let y = startY;
  if (y + boxH > 278) {
    doc.addPage();
    y = 14;
  }

  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(boxX, y, boxW, boxH, 2.5, 2.5, 'FD');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(9.2);
  doc.setTextColor(15, 23, 42);
  doc.text('Strategy Details & Rules', innerX, y + 6);

  let curY = y + 11.2;
  splitRows.forEach((row) => {
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(7.5);
    doc.setTextColor(71, 85, 105);
    doc.text(`${row.label}:`, innerX, curY);
    doc.setFont('helvetica', 'normal');
    doc.setTextColor(15, 23, 42);
    doc.text(row.lines, innerX + valueOffset, curY);
    curY += Math.max(1, row.lines.length) * rowLineH + 0.5;
  });

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(7.5);
  doc.setTextColor(51, 65, 85);
  doc.text(descLines, innerX, curY + 0.6);

  return y + boxH + 4;
}

export function buildEquityDiagramGeometry(
  points: EquityPointInput[],
  plotX: number,
  plotY: number,
  plotW: number,
  plotH: number
): EquityDiagramGeometry {
  if (points.length === 0) {
    return {
      minVal: -1000,
      maxVal: 1000,
      zeroY: plotY + plotH / 2,
      equityCoords: [],
      drawdownBars: [],
      xTicks: [],
    };
  }

  const allVals = [0, ...points.map((p) => p.equity), ...points.map((p) => p.drawdown)];
  let minVal = Math.min(...allVals);
  let maxVal = Math.max(...allVals);
  if (maxVal === minVal) {
    maxVal += 100;
    minVal -= 100;
  }
  const pad = Math.max(50, (maxVal - minVal) * 0.1);
  minVal -= pad;
  maxVal += pad;
  const span = Math.max(1, maxVal - minVal);

  const toY = (val: number) => plotY + ((maxVal - val) / span) * plotH;
  const zeroY = toY(0);
  const count = points.length;

  const equityCoords = points.map((p, idx) => {
    const x = count === 1 ? plotX + plotW / 2 : plotX + (idx / (count - 1)) * plotW;
    return { x, y: toY(p.equity), label: p.label, equity: p.equity };
  });

  const barW = Math.min(8, Math.max(2, (plotW / Math.max(1, count)) * 0.45));
  const drawdownBars = points
    .map((p, idx) => {
      if (p.drawdown >= 0) return null;
      const xCenter = count === 1 ? plotX + plotW / 2 : plotX + (idx / (count - 1)) * plotW;
      const ddY = toY(p.drawdown);
      return {
        x: xCenter - barW / 2,
        y: Math.min(zeroY, ddY),
        w: barW,
        h: Math.max(1.5, Math.abs(ddY - zeroY)),
        drawdown: p.drawdown,
      };
    })
    .filter((b): b is { x: number; y: number; w: number; h: number; drawdown: number } => b !== null);

  const step = Math.max(1, Math.ceil(count / 5));
  const xTicks: Array<{ x: number; label: string }> = [];
  for (let i = 0; i < count; i += step) {
    xTicks.push({ x: equityCoords[i].x, label: points[i].label });
  }
  if (count > 1 && xTicks[xTicks.length - 1]?.label !== points[count - 1].label) {
    xTicks.push({ x: equityCoords[count - 1].x, label: points[count - 1].label });
  }

  return { minVal, maxVal, zeroY, equityCoords, drawdownBars, xTicks };
}

function drawEquityAndDrawdownChart(
  doc: jsPDF,
  x: number,
  y: number,
  w: number,
  h: number,
  title: string,
  points: EquityPointInput[]
): void {
  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(x, y, w, h, 2.5, 2.5, 'FD');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(9.5);
  doc.setTextColor(15, 23, 42);
  doc.text(title, x + 4, y + 6.5);

  // Legend
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(7.5);
  doc.setFillColor(16, 185, 129);
  doc.rect(x + w - 58, y + 4.2, 3, 2.2, 'F');
  doc.setTextColor(51, 65, 85);
  doc.text('Equity', x + w - 53.5, y + 6.2);
  doc.setFillColor(244, 63, 94);
  doc.rect(x + w - 33, y + 4.2, 3, 2.2, 'F');
  doc.text('Drawdown', x + w - 28.5, y + 6.2);

  const plotX = x + 24;
  const plotY = y + 11;
  const plotW = w - 30;
  const plotH = h - 20;

  if (points.length === 0) {
    doc.setDrawColor(226, 232, 240);
    doc.line(plotX, plotY + plotH / 2, plotX + plotW, plotY + plotH / 2);
    doc.setFontSize(8.5);
    doc.setTextColor(100, 116, 139);
    doc.text('No closed trades recorded yet to plot equity & drawdown curve.', plotX + plotW / 2, plotY + plotH / 2 - 3, {
      align: 'center',
    });
    return;
  }

  const geom = buildEquityDiagramGeometry(points, plotX, plotY, plotW, plotH);

  // Grid & Y-axis labels
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(7);
  doc.setTextColor(100, 116, 139);
  const ySteps = [0, 0.25, 0.5, 0.75, 1];
  for (const frac of ySteps) {
    const gy = plotY + frac * plotH;
    const val = geom.maxVal - frac * (geom.maxVal - geom.minVal);
    doc.setDrawColor(226, 232, 240);
    doc.setLineWidth(0.2);
    doc.line(plotX, gy, plotX + plotW, gy);
    doc.text(formatPdfINR(val, false, false), plotX - 2, gy + 1.2, { align: 'right' });
  }

  // Zero line
  doc.setDrawColor(148, 163, 184);
  doc.setLineWidth(0.35);
  doc.line(plotX, geom.zeroY, plotX + plotW, geom.zeroY);

  // Drawdown bars
  doc.setFillColor(251, 113, 133);
  for (const b of geom.drawdownBars) {
    doc.rect(b.x, b.y, b.w, b.h, 'F');
  }

  // Equity polyline
  doc.setDrawColor(5, 150, 105);
  doc.setLineWidth(0.8);
  for (let i = 1; i < geom.equityCoords.length; i++) {
    const p1 = geom.equityCoords[i - 1];
    const p2 = geom.equityCoords[i];
    doc.line(p1.x, p1.y, p2.x, p2.y);
  }
  doc.setFillColor(5, 150, 105);
  for (const pt of geom.equityCoords) {
    doc.circle(pt.x, pt.y, 0.9, 'F');
  }

  // X-axis tick labels
  doc.setFontSize(6.8);
  doc.setTextColor(100, 116, 139);
  for (const tk of geom.xTicks) {
    doc.text(tk.label, tk.x, plotY + plotH + 4.5, { align: 'center' });
  }
}

function drawAttributionDiagram(
  doc: jsPDF,
  x: number,
  y: number,
  w: number,
  h: number,
  opts: {
    wins: number;
    losses: number;
    winRate: number;
    targetCount: number;
    slCount: number;
    timeCount: number;
    otherCount: number;
    cePnl?: number;
    pePnl?: number;
    ceTrades?: number;
    peTrades?: number;
  }
): void {
  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(203, 213, 225);
  doc.roundedRect(x, y, w, h, 2.5, 2.5, 'FD');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(9.5);
  doc.setTextColor(15, 23, 42);
  doc.text('Win Rate, Exit Attribution & Option Split Diagram', x + 4, y + 6.5);

  const innerX = x + 5;
  const innerW = w - 10;

  // 1. Win Rate bar
  const totalWL = Math.max(1, opts.wins + opts.losses);
  const winRatio = opts.wins + opts.losses > 0 ? opts.wins / totalWL : 0;
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(7.8);
  doc.setTextColor(51, 65, 85);
  doc.text(`Win Rate: ${opts.winRate.toFixed(1)}% (${opts.wins}W / ${opts.losses}L)`, innerX, y + 13);

  const barY = y + 15.2;
  const barH = 4.2;
  doc.setFillColor(226, 232, 240);
  doc.roundedRect(innerX, barY, innerW, barH, 1, 1, 'F');
  if (opts.wins + opts.losses > 0) {
    const winW = Math.max(0, innerW * winRatio);
    const lossW = Math.max(0, innerW - winW);
    if (winW > 0) {
      doc.setFillColor(16, 185, 129);
      doc.rect(innerX, barY, winW, barH, 'F');
    }
    if (lossW > 0) {
      doc.setFillColor(244, 63, 94);
      doc.rect(innerX + winW, barY, lossW, barH, 'F');
    }
  }

  // 2. Exit Reason horizontal bars
  const exitY = y + 25.5;
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(7.8);
  doc.setTextColor(51, 65, 85);
  doc.text('Exit Reason Distribution', innerX, exitY);

  const exitItems: Array<{ label: string; count: number; color: [number, number, number] }> = [
    { label: 'Target / Green', count: opts.targetCount, color: [16, 185, 129] },
    { label: 'Stop-Loss / Red', count: opts.slCount, color: [244, 63, 94] },
    { label: 'Time / EOD', count: opts.timeCount, color: [14, 165, 233] },
    { label: 'Manual / Other', count: opts.otherCount, color: [100, 116, 139] },
  ];
  const maxExit = Math.max(1, ...exitItems.map((e) => e.count));
  const halfW = innerW / 2 - 4;
  exitItems.forEach((item, idx) => {
    const col = idx < 2 ? 0 : 1;
    const row = idx % 2;
    const bx = innerX + col * (halfW + 8);
    const by = exitY + 4 + row * 8.2;
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7.2);
    doc.setTextColor(71, 85, 105);
    doc.text(`${item.label}: ${item.count}`, bx, by);
    doc.setFillColor(226, 232, 240);
    doc.rect(bx, by + 1.4, halfW, 2.5, 'F');
    if (item.count > 0) {
      doc.setFillColor(item.color[0], item.color[1], item.color[2]);
      doc.rect(bx, by + 1.4, (item.count / maxExit) * halfW, 2.5, 'F');
    }
  });

  // 3. Optional CE vs PE attribution bar
  if (opts.cePnl !== undefined && opts.pePnl !== undefined) {
    const sideY = y + 46.5;
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(7.5);
    doc.setTextColor(51, 65, 85);
    doc.text(
      `Calls (CE): ${formatPdfINR(opts.cePnl, true)} (${opts.ceTrades ?? 0})   |   Puts (PE): ${formatPdfINR(
        opts.pePnl,
        true
      )} (${opts.peTrades ?? 0})`,
      innerX,
      sideY
    );
  }
}

function drawPdfHeader(
  doc: jsPDF,
  title: string,
  subtitle: string,
  metaLine: string
): number {
  doc.setFillColor(7, 14, 32);
  doc.rect(0, 0, 210, 28, 'F');
  doc.setFillColor(16, 185, 129);
  doc.rect(0, 27, 210, 1.3, 'F');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(14);
  doc.setTextColor(255, 255, 255);
  doc.text(`AlgoDesk · ${title}`, 12, 11.5);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(9);
  doc.setTextColor(167, 243, 208);
  doc.text(subtitle, 12, 17.5);

  doc.setFontSize(7.8);
  doc.setTextColor(148, 163, 184);
  doc.text(metaLine, 12, 23);

  doc.setFontSize(7.5);
  doc.text(`Generated ${new Date().toLocaleString('en-IN')}`, 198, 11.5, { align: 'right' });

  return 34;
}

function drawMetricGrid(
  doc: jsPDF,
  startY: number,
  cards: Array<{ label: string; value: string; sub?: string; tone?: 'pos' | 'neg' | 'neutral' }>
): number {
  const cols = 4;
  const gap = 3;
  const cardW = (186 - gap * (cols - 1)) / cols;
  const cardH = 16.5;

  cards.forEach((c, idx) => {
    const col = idx % cols;
    const row = Math.floor(idx / cols);
    const cx = 12 + col * (cardW + gap);
    const cy = startY + row * (cardH + gap);

    doc.setFillColor(248, 250, 252);
    doc.setDrawColor(203, 213, 225);
    doc.roundedRect(cx, cy, cardW, cardH, 2, 2, 'FD');

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(6.8);
    doc.setTextColor(100, 116, 139);
    doc.text(c.label.toUpperCase(), cx + 3, cy + 4.8);

    doc.setFont('helvetica', 'bold');
    doc.setFontSize(10.5);
    if (c.tone === 'pos') doc.setTextColor(5, 150, 105);
    else if (c.tone === 'neg') doc.setTextColor(225, 29, 72);
    else doc.setTextColor(15, 23, 42);
    doc.text(c.value, cx + 3, cy + 10.6);

    if (c.sub) {
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(6.8);
      doc.setTextColor(100, 116, 139);
      doc.text(c.sub, cx + 3, cy + 14.5);
    }
  });

  const rows = Math.ceil(cards.length / cols);
  return startY + rows * (cardH + gap) + 2;
}

function drawTradesTable(
  doc: jsPDF,
  startY: number,
  sectionTitle: string,
  rows: Array<{
    date: string;
    contract: string;
    mode: string;
    qty: number;
    entry: string;
    exit: string;
    reason: string;
    charges: string;
    pnl: string;
    pnlVal: number;
  }>
): void {
  let y = startY;
  if (y > 255) {
    doc.addPage();
    y = 16;
  }

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(10);
  doc.setTextColor(15, 23, 42);
  doc.text(sectionTitle, 12, y);
  y += 4;

  const drawTableHeader = (hy: number) => {
    doc.setFillColor(15, 23, 42);
    doc.rect(12, hy, 186, 6.5, 'F');
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(7.2);
    doc.setTextColor(255, 255, 255);
    doc.text('Date', 14, hy + 4.4);
    doc.text('Contract', 33, hy + 4.4);
    doc.text('Mode', 66, hy + 4.4);
    doc.text('Qty', 91, hy + 4.4, { align: 'right' });
    doc.text('Entry', 114, hy + 4.4, { align: 'right' });
    doc.text('Exit', 137, hy + 4.4, { align: 'right' });
    doc.text('Reason', 140, hy + 4.4);
    doc.text('Charges', 175, hy + 4.4, { align: 'right' });
    doc.text('Net P&L', 196, hy + 4.4, { align: 'right' });
    return hy + 6.5;
  };

  if (rows.length === 0) {
    doc.setFillColor(248, 250, 252);
    doc.setDrawColor(203, 213, 225);
    doc.roundedRect(12, y, 186, 12, 2, 2, 'FD');
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(8.5);
    doc.setTextColor(100, 116, 139);
    doc.text('No executed trades recorded yet for this strategy.', 105, y + 7.5, { align: 'center' });
    return;
  }

  y = drawTableHeader(y);

  rows.forEach((r, idx) => {
    if (y > 280) {
      doc.addPage();
      y = drawTableHeader(14);
    }
    if (idx % 2 === 1) {
      doc.setFillColor(248, 250, 252);
      doc.rect(12, y, 186, 5.6, 'F');
    }
    doc.setDrawColor(226, 232, 240);
    doc.line(12, y + 5.6, 198, y + 5.6);

    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7.1);
    doc.setTextColor(51, 65, 85);
    doc.text(r.date, 14, y + 4);
    doc.setFont('helvetica', 'bold');
    doc.text(r.contract.slice(0, 18), 33, y + 4);
    doc.setFont('helvetica', 'normal');
    doc.text(r.mode, 66, y + 4);
    doc.text(String(r.qty), 91, y + 4, { align: 'right' });
    doc.text(r.entry, 114, y + 4, { align: 'right' });
    doc.text(r.exit, 137, y + 4, { align: 'right' });
    doc.text(r.reason.slice(0, 13), 140, y + 4);
    doc.text(r.charges, 175, y + 4, { align: 'right' });
    doc.setFont('helvetica', 'bold');
    if (r.pnlVal > 0) doc.setTextColor(5, 150, 105);
    else if (r.pnlVal < 0) doc.setTextColor(225, 29, 72);
    else doc.setTextColor(51, 65, 85);
    doc.text(r.pnl, 196, y + 4, { align: 'right' });

    y += 5.6;
  });
}

export function exportStrategyReportPdf(report: StrategyPerformanceReport): void {
  const doc = new jsPDF({ orientation: 'portrait', unit: 'mm', format: 'a4' });

  let y = drawPdfHeader(
    doc,
    'Strategy Performance Report',
    `${report.name} (${report.index_symbol} · ${report.timeframe || '5m'} · ${report.apply_on})`,
    `Mode: ${report.mode}  |  Lots: ${report.lots}  |  Total Trades: ${report.total_trades} (${report.closed_trades} closed, ${report.open_trades} open)`
  );

  y = drawMetricGrid(doc, y, [
    {
      label: 'Net P&L',
      value: formatPdfINR(report.net_pnl, true),
      sub: `Today ${formatPdfINR(report.today_pnl, true)}`,
      tone: report.net_pnl > 0 ? 'pos' : report.net_pnl < 0 ? 'neg' : 'neutral',
    },
    {
      label: 'Win Rate',
      value: `${report.win_rate.toFixed(1)}%`,
      sub: `${report.wins}W / ${report.losses}L`,
      tone: report.win_rate >= 50 ? 'pos' : 'neutral',
    },
    {
      label: 'Max Drawdown',
      value: report.max_drawdown < 0 ? formatPdfINR(report.max_drawdown, true) : formatPdfINR(0),
      sub: `Charges ${formatPdfINR(report.total_charges, false, true)}`,
      tone: report.max_drawdown < 0 ? 'neg' : 'neutral',
    },
    {
      label: 'Profit Factor',
      value: report.profit_factor.toFixed(2),
      sub: `Gross ${formatPdfINR(report.gross_pnl, true)}`,
      tone: report.profit_factor >= 1 ? 'pos' : 'neutral',
    },
    {
      label: 'Expectancy / Trade',
      value: formatPdfINR(report.expectancy, true),
      sub: `Avg W ${formatPdfINR(report.avg_win)}`,
      tone: report.expectancy >= 0 ? 'pos' : 'neg',
    },
    {
      label: 'Best Trade',
      value: formatPdfINR(report.best_trade, true),
      sub: `Avg Loss ${formatPdfINR(report.avg_loss)}`,
      tone: report.best_trade > 0 ? 'pos' : 'neutral',
    },
    {
      label: 'Worst Trade',
      value: formatPdfINR(report.worst_trade, true),
      sub: `Calls ${report.ce_trades} · Puts ${report.pe_trades}`,
      tone: report.worst_trade < 0 ? 'neg' : 'neutral',
    },
    {
      label: 'Trading Details',
      value: `${report.index_symbol} ${report.timeframe || '5m'}`,
      sub: `${report.apply_on === 'BOTH' ? 'CE & PE' : report.apply_on} · ${report.lots} lot(s)`,
    },
  ]);

  const detailsSummary = buildStrategyDetailsSummary({
    slug: report.slug,
    name: report.name,
    filename: report.filename,
    description: report.description,
    index_symbol: report.index_symbol,
    timeframe: report.timeframe,
    mode: report.mode,
    apply_on: report.apply_on,
    strike_mode: report.strike_mode,
    lots: report.lots,
    target_pts: report.target_pts,
    sl_pts: report.sl_pts,
    trail_trigger_pts: report.trail_trigger_pts,
    trail_dist_pts: report.trail_dist_pts,
    force_exit_time: report.force_exit_time,
    max_trades_per_day: report.max_trades_per_day,
    no_trade_start: report.no_trade_start,
    no_trade_end: report.no_trade_end,
    max_daily_loss: report.max_daily_loss,
  });
  y = drawStrategyDetailsBox(doc, y, detailsSummary);

  // Diagram 1: Equity & Drawdown
  if (y + 62 > 282) {
    doc.addPage();
    y = 14;
  }
  drawEquityAndDrawdownChart(
    doc,
    12,
    y,
    186,
    56,
    `Performance Diagram · Equity Curve & Drawdown (${report.name})`,
    report.equity_curve.map((pt) => ({
      label: pt.date,
      equity: pt.equity,
      drawdown: pt.drawdown,
    }))
  );
  y += 60;

  // Diagram 2: Win Rate & Attribution
  if (y + 52 > 282) {
    doc.addPage();
    y = 14;
  }
  drawAttributionDiagram(doc, 12, y, 186, 50, {
    wins: report.wins,
    losses: report.losses,
    winRate: report.win_rate,
    targetCount: report.exit_breakdown.target,
    slCount: report.exit_breakdown.sl,
    timeCount: report.exit_breakdown.time,
    otherCount: report.exit_breakdown.other,
    cePnl: report.ce_pnl,
    pePnl: report.pe_pnl,
    ceTrades: report.ce_trades,
    peTrades: report.pe_trades,
  });
  y += 55;

  drawTradesTable(
    doc,
    y,
    `Trading Details & Executed Ledger (${report.trades.length} records)`,
    report.trades.map((t) => ({
      date: t.session_date,
      contract: t.contract_symbol,
      mode: t.mode,
      qty: t.qty,
      entry: `${t.entry_price.toFixed(2)} ${t.entry_time}`,
      exit: `${(t.status === 'OPEN' ? t.ltp : t.exit_price).toFixed(2)} ${t.status === 'OPEN' ? 'LTP' : t.exit_time}`,
      reason: t.status === 'OPEN' ? 'OPEN' : t.exit_reason,
      charges: formatPdfINR(t.charges, false, true),
      pnl: formatPdfINR(t.pnl, true),
      pnlVal: t.pnl,
    }))
  );

  doc.save(`algodesk_${report.slug}_performance_report.pdf`);
}

export function exportBacktestReportPdf(
  result: BacktestResult,
  strategyName: string,
  params: {
    period: string;
    lots: number;
    targetPts: number;
    slPts: number;
    trailTriggerPts?: number;
    trailDistPts?: number;
    isRenko?: boolean;
    isOrb30m?: boolean;
    isPlaybook5m?: boolean;
    filename?: string;
    description?: string;
    applyOn?: string;
    strikeMode?: string;
    forceExitTime?: string;
    maxTradesPerDay?: number;
    noTradeStart?: string;
    noTradeEnd?: string;
    maxDailyLoss?: number;
  }
): void {
  const doc = new jsPDF({ orientation: 'portrait', unit: 'mm', format: 'a4' });

  const bracketLabel = params.isRenko
    ? 'Renko Red Block Close'
    : params.isPlaybook5m
    ? `${params.targetPts > 0 ? `TGT +${params.targetPts} pts` : `TGT ${getPlaybookRLabel(result.strategy_slug)}`} / ${
        params.slPts > 0 ? `SL -${params.slPts} pts` : `SL Swing Low (${getPlaybookTrailBadge(result.strategy_slug)})`
      }`
    : params.isOrb30m && params.slPts <= 0
    ? `TGT +${params.targetPts} pts / SL Breakout Low`
    : `TGT +${params.targetPts} pts / SL -${params.slPts} pts`;

  let y = drawPdfHeader(
    doc,
    'Historical Backtest Report',
    `${strategyName} (${result.index_symbol} · ${result.period} · ${result.timeframe || '5m'})`,
    `Lots: ${params.lots}  |  Rules: ${bracketLabel}  |  Sessions: ${result.sessions_count}${
      result.coverage_start && result.coverage_end ? ` (${result.coverage_start} to ${result.coverage_end})` : ''
    }  |  Trades: ${result.total_trades}`
  );

  y = drawMetricGrid(doc, y, [
    {
      label: 'Net P&L',
      value: formatPdfINR(result.net_pnl, true),
      sub: `Gross ${formatPdfINR(result.gross_pnl, true)}`,
      tone: result.net_pnl > 0 ? 'pos' : result.net_pnl < 0 ? 'neg' : 'neutral',
    },
    {
      label: 'Win Rate',
      value: `${result.win_rate.toFixed(1)}%`,
      sub: `${result.wins}W / ${result.losses}L (${result.total_trades})`,
      tone: result.win_rate >= 50 ? 'pos' : 'neutral',
    },
    {
      label: 'Max Drawdown',
      value: result.max_drawdown < 0 ? formatPdfINR(result.max_drawdown, true) : formatPdfINR(0),
      sub: `Charges ${formatPdfINR(result.total_charges)}`,
      tone: result.max_drawdown < 0 ? 'neg' : 'neutral',
    },
    {
      label: 'Profit Factor & Sharpe',
      value: `${result.profit_factor.toFixed(2)} PF`,
      sub: `Sharpe ${result.sharpe.toFixed(2)}`,
      tone: result.profit_factor >= 1 ? 'pos' : 'neutral',
    },
    {
      label: 'Best Trade',
      value: formatPdfINR(result.best_trade, true),
      tone: result.best_trade > 0 ? 'pos' : 'neutral',
    },
    {
      label: 'Worst Trade',
      value: formatPdfINR(result.worst_trade, true),
      tone: result.worst_trade < 0 ? 'neg' : 'neutral',
    },
    {
      label: 'Test Period',
      value: result.period,
      sub: `${result.sessions_count} NSE/BSE sessions`,
    },
    {
      label: 'Trading Details',
      value: `${result.index_symbol} · ${params.lots} lots`,
      sub: bracketLabel,
    },
  ]);

  const detailsSummary = buildStrategyDetailsSummary({
    slug: result.strategy_slug,
    name: strategyName,
    filename: params.filename,
    description: params.description,
    index_symbol: result.index_symbol,
    timeframe: result.timeframe || '5m',
    apply_on: params.applyOn || 'BOTH',
    strike_mode: params.strikeMode || 'ITM1_915',
    lots: params.lots,
    target_pts: params.targetPts,
    sl_pts: params.slPts,
    trail_trigger_pts: params.trailTriggerPts,
    trail_dist_pts: params.trailDistPts,
    force_exit_time: params.forceExitTime,
    max_trades_per_day: params.maxTradesPerDay,
    no_trade_start: params.noTradeStart,
    no_trade_end: params.noTradeEnd,
    max_daily_loss: params.maxDailyLoss,
  });
  y = drawStrategyDetailsBox(doc, y, detailsSummary);

  if (y + 62 > 282) {
    doc.addPage();
    y = 14;
  }
  drawEquityAndDrawdownChart(
    doc,
    12,
    y,
    186,
    56,
    `Backtest Diagram · Equity Curve & Drawdown (${strategyName} · ${result.period})`,
    result.equity_curve.map((pt) => ({
      label: pt.date,
      equity: pt.equity,
      drawdown: pt.drawdown,
    }))
  );
  y += 60;

  const targetCount = result.trades.filter((t) => t.reason === 'TARGET' || (t.reason === 'TRAIL_SL' && t.pnl > 0)).length;
  const slCount = result.trades.filter((t) => t.reason === 'SL' || t.reason === 'MAX_LOSS_CAP' || (t.reason === 'TRAIL_SL' && t.pnl <= 0)).length;
  const timeCount = result.trades.filter((t) => t.reason === 'TIME_1510' || t.reason === 'EOD').length;
  const otherCount = Math.max(0, result.trades.length - targetCount - slCount - timeCount);

  if (y + 46 > 282) {
    doc.addPage();
    y = 14;
  }
  drawAttributionDiagram(doc, 12, y, 186, 44, {
    wins: result.wins,
    losses: result.losses,
    winRate: result.win_rate,
    targetCount,
    slCount,
    timeCount,
    otherCount,
  });
  y += 49;

  drawTradesTable(
    doc,
    y,
    `Simulated Trading Details (${result.trades.length} trades)`,
    result.trades.map((t) => ({
      date: t.date,
      contract: t.contract,
      mode: 'BACKTEST',
      qty: t.qty,
      entry: `${t.entry.toFixed(2)} ${t.entry_time}`,
      exit: `${t.exit.toFixed(2)} ${t.exit_time}`,
      reason: t.reason,
      charges: formatPdfINR(t.charges, false, true),
      pnl: formatPdfINR(t.pnl, true),
      pnlVal: t.pnl,
    }))
  );

  doc.save(`algodesk_${result.strategy_slug}_${result.period}_backtest_report.pdf`);
}

export interface Orb30mComparisonRow {
  label: string;
  trades: number;
  winRate: number;
  netPnl: number;
  pf: number;
  dd: number;
  target: number;
  trail: number;
  sl: number;
  cap: number;
  winner?: boolean;
}

export const ORB30M_COMPARISON_DATA: {
  '3M': Orb30mComparisonRow[];
  '1M': Orb30mComparisonRow[];
} = {
  '3M': [
    { label: 'Tight SL (12 pts) + Current Trail', trades: 80, winRate: 40.0, netPnl: 24907, pf: 1.36, dd: -24387, target: 11, trail: 5, sl: 21, cap: 12 },
    { label: 'Tight SL (15 pts) + Current Trail', trades: 76, winRate: 42.1, netPnl: 27630, pf: 1.42, dd: -15807, target: 13, trail: 7, sl: 17, cap: 12 },
    { label: 'Early BE (+15 -> BE+1, +24 -> Peak-12 +Stop)', trades: 61, winRate: 54.1, netPnl: 8404, pf: 1.16, dd: -13566, target: 10, trail: 15, sl: 12, cap: 12 },
    { label: 'Early BE (+18 -> BE+2, +24 -> Peak-12)', trades: 69, winRate: 55.1, netPnl: 23950, pf: 1.42, dd: -11266, target: 12, trail: 15, sl: 10, cap: 12 },
    { label: 'Current (Candle Low SL, +24 -> Peak-12)', trades: 67, winRate: 49.3, netPnl: 36449, pf: 1.60, dd: -14587, target: 17, trail: 7, sl: 11, cap: 14 },
    { label: 'Late Trail (+26 -> Peak-12, Candle Low SL)', trades: 66, winRate: 48.5, netPnl: 37952, pf: 1.62, dd: -14587, target: 18, trail: 5, sl: 12, cap: 14 },
    { label: 'SL 20 pts + Current Trail (+24 -> Peak-12)', trades: 57, winRate: 59.6, netPnl: 39577, pf: 1.64, dd: -17690, target: 20, trail: 8, sl: 21, cap: 0 },
    { label: 'BEST: SL 20 pts + Trail @+26 (Peak-12)', trades: 56, winRate: 58.9, netPnl: 41080, pf: 1.66, dd: -17690, target: 21, trail: 7, sl: 21, cap: 0, winner: true },
  ],
  '1M': [
    { label: 'Tight SL (12 pts) + Current Trail', trades: 30, winRate: 40.0, netPnl: 6272, pf: 1.24, dd: -8716, target: 7, trail: 4, sl: 12, cap: 6 },
    { label: 'Tight SL (15 pts) + Current Trail', trades: 28, winRate: 42.9, netPnl: 9403, pf: 1.41, dd: -7470, target: 7, trail: 4, sl: 9, cap: 7 },
    { label: 'Early BE (+15 -> BE+1, +24 -> Peak-12 +Stop)', trades: 23, winRate: 47.8, netPnl: -2380, pf: 0.89, dd: -8595, target: 4, trail: 6, sl: 6, cap: 6 },
    { label: 'Early BE (+18 -> BE+2, +24 -> Peak-12)', trades: 26, winRate: 53.8, netPnl: 4183, pf: 1.19, dd: -7514, target: 5, trail: 8, sl: 6, cap: 6 },
    { label: 'Current (Candle Low SL, +24 -> Peak-12)', trades: 25, winRate: 52.0, netPnl: 14617, pf: 1.68, dd: -7514, target: 8, trail: 4, sl: 6, cap: 6 },
    { label: 'Late Trail (+26 -> Peak-12, Candle Low SL)', trades: 24, winRate: 50.0, netPnl: 15308, pf: 1.71, dd: -7514, target: 9, trail: 2, sl: 6, cap: 6 },
    { label: 'SL 20 pts + Current Trail (+24 -> Peak-12)', trades: 20, winRate: 65.0, netPnl: 17331, pf: 1.92, dd: -8079, target: 8, trail: 4, sl: 7, cap: 0 },
    { label: 'BEST: SL 20 pts + Trail @+26 (Peak-12)', trades: 19, winRate: 63.2, netPnl: 18023, pf: 1.96, dd: -8079, target: 9, trail: 2, sl: 7, cap: 0, winner: true },
  ],
};

export function buildOrb30mComparisonPdfDoc(): jsPDF {
  const doc = new jsPDF({ orientation: 'portrait', unit: 'pt', format: 'a4' });
  const W = doc.internal.pageSize.getWidth();
  const M = 32;
  const CW = W - M * 2;
  let y = 0;

  doc.setFillColor(12, 18, 34);
  doc.rect(0, 0, W, 82, 'F');
  doc.setFillColor(16, 185, 129);
  doc.rect(0, 80, W, 3, 'F');

  doc.setTextColor(16, 185, 129);
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(10);
  doc.text('ALGODESK STRATEGY OPTIMIZATION REPORT', M, 26);

  doc.setTextColor(255, 255, 255);
  doc.setFontSize(18);
  doc.text('ORB_30M: Stop-Loss & Trailing SL Comparison', M, 48);

  doc.setTextColor(148, 163, 184);
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(9.5);
  doc.text(
    'NIFTY 50  |  5m Timeframe  |  2 Lots (130 Qty)  |  +30 Pts Target  |  ITM1 (09:15 Close)  |  Max Daily Loss: Rs. 2,600',
    M,
    66
  );

  y = 98;

  doc.setFillColor(236, 253, 245);
  doc.setDrawColor(16, 185, 129);
  doc.setLineWidth(1.2);
  doc.roundedRect(M, y, CW, 76, 6, 6, 'FD');

  doc.setTextColor(6, 95, 70);
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(11.5);
  doc.text('RECOMMENDED WINNER:  SL 20 pts  +  Trailing SL @ +26 pts (Peak - 12, min BE+2)', M + 12, y + 20);

  doc.setTextColor(30, 41, 59);
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(9);
  doc.text('- 3-Month Net P&L: +Rs. 41,080 (vs +Rs. 36,449 current)   |   Win Rate: 58.9% (vs 49.3%)   |   Profit Factor: 1.66', M + 12, y + 38);
  doc.text('- 1-Month Net P&L: +Rs. 18,023 (vs +Rs. 14,617 current)   |   Win Rate: 63.2% (vs 52.0%)   |   Profit Factor: 1.96', M + 12, y + 53);
  doc.text('- 0 MAX_LOSS_CAP exits (down from 14)  |  1M TRAIL_SL hits halved (4 -> 2)  |  More +30 Targets (17 -> 21)', M + 12, y + 68);

  y += 94;

  const drawComparisonTable = (title: string, subtitle: string, rows: Orb30mComparisonRow[]) => {
    doc.setTextColor(15, 23, 42);
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(12);
    doc.text(title, M, y);
    doc.setTextColor(100, 116, 139);
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(8.5);
    doc.text(subtitle, M, y + 13);
    y += 22;

    const cols: Array<{ label: string; w: number; align: 'left' | 'right' }> = [
      { label: 'Setup Variant', w: 205, align: 'left' },
      { label: 'Trades', w: 36, align: 'right' },
      { label: 'Win %', w: 40, align: 'right' },
      { label: 'Net P&L', w: 66, align: 'right' },
      { label: 'PF', w: 32, align: 'right' },
      { label: 'Max DD', w: 58, align: 'right' },
      { label: 'TGT', w: 26, align: 'right' },
      { label: 'TRL', w: 24, align: 'right' },
      { label: 'SL', w: 22, align: 'right' },
      { label: 'CAP', w: 22, align: 'right' },
    ];

    doc.setFillColor(30, 41, 59);
    doc.rect(M, y, CW, 20, 'F');
    doc.setTextColor(255, 255, 255);
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(8);

    let cx = M;
    for (const c of cols) {
      if (c.align === 'left') doc.text(c.label, cx + 6, y + 13);
      else doc.text(c.label, cx + c.w - 4, y + 13, { align: 'right' });
      cx += c.w;
    }
    y += 20;

    rows.forEach((r, idx) => {
      const rowH = 19;
      if (r.winner) {
        doc.setFillColor(209, 250, 229);
      } else if (idx % 2 === 1) {
        doc.setFillColor(248, 250, 252);
      } else {
        doc.setFillColor(255, 255, 255);
      }
      doc.rect(M, y, CW, rowH, 'F');
      doc.setDrawColor(226, 232, 240);
      doc.setLineWidth(0.5);
      doc.line(M, y + rowH, M + CW, y + rowH);

      doc.setFont('helvetica', r.winner ? 'bold' : 'normal');
      doc.setFontSize(8);

      const vals = [
        r.label,
        String(r.trades),
        `${r.winRate.toFixed(1)}%`,
        formatPdfINR(r.netPnl, true),
        r.pf.toFixed(2),
        formatPdfINR(r.dd, false),
        String(r.target),
        String(r.trail),
        String(r.sl),
        String(r.cap),
      ];

      cx = M;
      cols.forEach((c, i) => {
        if (i === 3) {
          doc.setTextColor(r.netPnl >= 0 ? 5 : 185, r.netPnl >= 0 ? 150 : 28, r.netPnl >= 0 ? 105 : 28);
        } else if (i === 5) {
          doc.setTextColor(185, 28, 28);
        } else if (r.winner) {
          doc.setTextColor(6, 78, 59);
        } else {
          doc.setTextColor(30, 41, 59);
        }
        if (c.align === 'left') doc.text(vals[i], cx + 6, y + 13);
        else doc.text(vals[i], cx + c.w - 4, y + 13, { align: 'right' });
        cx += c.w;
      });
      y += rowH;
    });

    y += 18;
  };

  drawComparisonTable(
    '1. Three-Month Comparison (3M: 2026-09-11 to 2026-12-10)',
    'TGT = Full +30 Target exits | TRL = Trailing SL exits | SL = Initial Stop-Loss | CAP = Rs. 2,600 Daily Cap exits',
    ORB30M_COMPARISON_DATA['3M']
  );
  drawComparisonTable(
    '2. One-Month Comparison (1M: 2026-11-11 to 2026-12-10)',
    'Shows consistent outperformance of SL 20 pts + Trail @+26 on recent market structure',
    ORB30M_COMPARISON_DATA['1M']
  );

  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(203, 213, 225);
  doc.setLineWidth(0.8);
  doc.roundedRect(M, y, CW, 122, 6, 6, 'FD');

  doc.setTextColor(15, 23, 42);
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(10.5);
  doc.text('Key Findings & Why Tighter Trailing Hurts Profit', M + 12, y + 18);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(8.8);
  doc.setTextColor(51, 65, 85);
  const notes = [
    '1. Why Tight SL (12-15 pts) or Early Breakeven (+15/+18 -> BE) fails: Nifty 5m option breakouts routinely pull back 15-18 pts',
    '   before reaching +30. Moving SL early increases TRAIL_SL hits (from 7 up to 15) and cuts 3M net profit by 35% to 79%.',
    '2. Why SL 20 pts beats Breakout Candle Low: Wide 25-35 pt candles trigger MAX_LOSS_CAP (Rs. 2,600) in one trade and lock',
    '   out Trade #2 for the day. A 20 pt SL limits single-trade risk to Rs. 2,600 cleanly with 0 forced MAX_LOSS_CAP exits.',
    '3. Why Trail @ +26 (Peak - 12, min BE+2) is optimal: Waiting until +26 lets normal option wicks complete to +30 Target',
    '   while locking at least +14 pts (Peak 26 - 12 = +14) if momentum reverses right before +30.',
  ];
  notes.forEach((line, idx) => {
    doc.text(line, M + 12, y + 36 + idx * 14);
  });

  doc.setTextColor(148, 163, 184);
  doc.setFontSize(8);
  doc.text('Generated by AlgoDesk Backtest Engine  |  Columns: PF = Profit Factor, Max DD = Maximum Drawdown', M, 818);

  return doc;
}

export function exportOrb30mComparisonPdf(): void {
  const doc = buildOrb30mComparisonPdfDoc();
  doc.save('algodesk_orb30m_sl_comparison.pdf');
}

