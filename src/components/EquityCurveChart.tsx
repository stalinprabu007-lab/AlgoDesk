import React, { useId } from 'react';
import { formatCompactINR } from '../utils/formatting';
import { useTheme } from '../utils/ThemeContext';

interface EquityPoint {
  date?: string;
  label?: string;
  equity: number;
  drawdown?: number;
}

interface EquityCurveChartProps {
  points: EquityPoint[];
  height?: number;
  showDrawdown?: boolean;
  accentColor?: string;
}

export const EquityCurveChart: React.FC<EquityCurveChartProps> = ({
  points,
  height = 220,
  showDrawdown = false,
  accentColor,
}) => {
  const gradId = useId();
  const { theme } = useTheme();
  const isDark = theme === 'dark';
  const strokeAccent = accentColor || (isDark ? '#A855F7' : '#7C3AED');
  const gridStroke = isDark ? 'rgba(196, 181, 253, 0.14)' : 'rgba(124, 58, 237, 0.14)';
  const ddRuleStroke = isDark ? 'rgba(196, 181, 253, 0.22)' : 'rgba(124, 58, 237, 0.25)';
  const labelFill = isDark ? '#A7A3B8' : '#475569';

  if (points.length === 0) {
    return (
      <div className="flex h-[140px] items-center justify-center text-xs text-slate-500 dark:text-slate-400">
        No closed trades recorded yet — execute a paper or live trade to build your equity curve.
      </div>
    );
  }

  const normalized = points.length === 1 ? [{ ...points[0], equity: 0, drawdown: 0 }, points[0]] : points;
  const width = 840;
  const padLeft = 58;
  const padRight = 14;
  const padTop = 14;
  const padBottom = showDrawdown ? 70 : 24;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const eqVals = normalized.map((p) => p.equity);
  const minEq = Math.min(0, ...eqVals);
  const maxEq = Math.max(100, ...eqVals);
  const eqSpan = Math.max(1, maxEq - minEq);

  const xOf = (i: number) => padLeft + (i / Math.max(1, normalized.length - 1)) * plotW;
  const yOfEq = (v: number) => padTop + plotH * (1 - (v - minEq) / eqSpan);

  const linePath = normalized
    .map((p, i) => `${i === 0 ? 'M' : 'L'} ${xOf(i).toFixed(1)} ${yOfEq(p.equity).toFixed(1)}`)
    .join(' ');
  const areaPath = `${linePath} L ${xOf(normalized.length - 1).toFixed(1)} ${yOfEq(minEq).toFixed(1)} L ${xOf(0).toFixed(1)} ${yOfEq(minEq).toFixed(1)} Z`;

  const ddBaseTop = padTop + plotH + 14;
  const ddPlotH = 44;
  const minDd = Math.min(-100, ...normalized.map((p) => p.drawdown ?? 0));

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="w-full overflow-visible">
      <defs>
        <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={strokeAccent} stopOpacity={isDark ? '0.32' : '0.24'} />
          <stop offset="100%" stopColor={strokeAccent} stopOpacity="0.02" />
        </linearGradient>
      </defs>

      {[0, 0.5, 1].map((frac, idx) => {
        const val = minEq + eqSpan * frac;
        const y = yOfEq(val);
        return (
          <g key={idx}>
            <line x1={padLeft} x2={width - padRight} y1={y} y2={y} stroke={gridStroke} strokeDasharray="2 3" />
            <text
              x={padLeft - 8}
              y={y + 3}
              textAnchor="end"
              fill={labelFill}
              fontSize="10"
              fontFamily="JetBrains Mono, monospace"
            >
              {formatCompactINR(val)}
            </text>
          </g>
        );
      })}

      <path d={areaPath} fill={`url(#${gradId})`} />
      <path d={linePath} fill="none" stroke={strokeAccent} strokeWidth={2.2} strokeLinejoin="round" />

      {showDrawdown && (
        <g>
          <line x1={padLeft} x2={width - padRight} y1={ddBaseTop} y2={ddBaseTop} stroke={ddRuleStroke} strokeWidth={1} />
          <text
            x={padLeft - 8}
            y={ddBaseTop + 10}
            textAnchor="end"
            fill={labelFill}
            fontSize="9.5"
            fontFamily="JetBrains Mono, monospace"
          >
            DD
          </text>
          {normalized.map((p, i) => {
            const dd = p.drawdown ?? 0;
            const barH = Math.max(0, (Math.abs(dd) / Math.max(1, Math.abs(minDd))) * ddPlotH);
            const barW = Math.max(2, plotW / normalized.length - 1);
            return (
              <rect
                key={i}
                x={xOf(i) - barW / 2}
                y={ddBaseTop}
                width={barW}
                height={barH}
                fill={isDark ? 'rgba(239, 68, 68, 0.35)' : 'rgba(225, 29, 72, 0.25)'}
                stroke={isDark ? 'rgba(239, 68, 68, 0.65)' : 'rgba(225, 29, 72, 0.6)'}
                strokeWidth={0.5}
              />
            );
          })}
        </g>
      )}
    </svg>
  );
};
