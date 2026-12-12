import React, { useEffect, useState } from 'react';
import {
  Download,
  FileText,
  Play,
  BarChart3,
  ArrowUpRight,
  History,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  X,
} from 'lucide-react';
import { apiRequest } from '../api/client';
import { PnlAnalyticsResponse, StrategyPerformanceReport } from '../types/trading';
import { formatCompactINR, formatINR, formatSignedINR } from '../utils/formatting';
import { buildStrategyDetailsSummary, exportStrategyReportPdf } from '../utils/pdfReport';
import { filterPnlPositions, PnlPositionScope } from '../utils/positionFilter';
import {
  buildCalendarStrategyOptions,
  buildPnlCalendarMonth,
  formatMonthLabel,
  listAvailablePnlMonths,
  paginateItems,
  shiftMonthKey,
} from '../utils/pnlCalendar';
import { EquityCurveChart } from '../components/EquityCurveChart';
import { PaginationControls } from '../components/PaginationControls';
import { useTheme } from '../utils/ThemeContext';

interface PnlPageProps {
  initialStrategySlug?: string;
  onOpenBacktest?: (slug: string) => void;
}

export const PnlPage: React.FC<PnlPageProps> = ({ initialStrategySlug, onOpenBacktest }) => {
  const { theme } = useTheme();
  const isLight = theme === 'light';
  const [data, setData] = useState<PnlAnalyticsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedSlug, setSelectedSlug] = useState<string>(initialStrategySlug || '');
  const [fallbackReport, setFallbackReport] = useState<StrategyPerformanceReport | null>(null);
  const [posScope, setPosScope] = useState<PnlPositionScope>('ALL');
  const [posStrategyFilter, setPosStrategyFilter] = useState<string>('ALL');
  const [modeFilter, setModeFilter] = useState<'ALL' | 'LIVE' | 'PAPER'>('ALL');
  const [calendarMonth, setCalendarMonth] = useState<string>('');
  const [calendarViewMode, setCalendarViewMode] = useState<'PNL' | 'WL' | 'LIST'>('PNL');
  const [selectedDateFilter, setSelectedDateFilter] = useState<string>('');
  const [posPage, setPosPage] = useState<number>(1);
  const [posPageSize, setPosPageSize] = useState<number>(10);
  const [repPage, setRepPage] = useState<number>(1);
  const [repPageSize, setRepPageSize] = useState<number>(10);

  useEffect(() => {
    setLoading(true);
    const query = modeFilter === 'ALL' ? '' : `?mode=${modeFilter}`;
    apiRequest<PnlAnalyticsResponse>(`/api/analytics/pnl${query}`)
      .then((res) => {
        setData(res);
        const reports = res.strategy_reports || [];
        if (initialStrategySlug && reports.some((r) => r.slug === initialStrategySlug)) {
          setSelectedSlug(initialStrategySlug);
        } else if (!selectedSlug || !reports.some((r) => r.slug === selectedSlug)) {
          setSelectedSlug(reports[0]?.slug || '');
        }
        const availMonths = listAvailablePnlMonths(res.all_positions || [], res.session_date);
        setCalendarMonth((prev) => (prev && /^\d{4}-\d{2}$/.test(prev) ? prev : availMonths[0]));
      })
      .finally(() => setLoading(false));
  }, [modeFilter]);

  useEffect(() => {
    if (initialStrategySlug) {
      setSelectedSlug(initialStrategySlug);
    }
  }, [initialStrategySlug]);

  useEffect(() => {
    setPosPage(1);
  }, [posScope, posStrategyFilter, modeFilter, selectedDateFilter, posPageSize]);

  useEffect(() => {
    setRepPage(1);
  }, [selectedSlug, modeFilter, repPageSize]);

  const reports = data?.strategy_reports || [];
  const selectedReport = reports.find((r) => r.slug === selectedSlug) || reports[0] || fallbackReport;

  useEffect(() => {
    if (!selectedSlug) return;
    if (reports.some((r) => r.slug === selectedSlug)) {
      setFallbackReport(null);
      return;
    }
    apiRequest<{ report: StrategyPerformanceReport }>(`/api/strategies/${selectedSlug}/report`)
      .then((res) => setFallbackReport(res.report))
      .catch(() => {
        // silent fallback
      });
  }, [selectedSlug, reports.length]);

  const handleExportStrategyCsv = (report: StrategyPerformanceReport) => {
    const header =
      'ID,Date,Contract,Type,Mode,Qty,EntryPrice,EntryTime,ExitPrice,ExitTime,Status,Reason,Charges,NetPnL\n';
    const rows = report.trades
      .map(
        (t) =>
          `${t.id},${t.session_date},${t.contract_symbol},${t.option_type},${t.mode},${t.qty},${t.entry_price},${t.entry_time},${t.status === 'OPEN' ? t.ltp : t.exit_price},${t.exit_time || ''},${t.status},${t.exit_reason || ''},${t.charges},${t.pnl}`
      )
      .join('\n');
    const blob = new Blob([header + rows], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `algodesk_${report.slug}_performance_report.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <div className="h-8 w-56 animate-pulse rounded bg-violet-200/70 dark:bg-[#231C38]" />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {[1, 2, 3, 4, 5].map((i) => (
            <div key={i} className="glass-panel h-24 animate-pulse rounded-xl" />
          ))}
        </div>
        <div className="glass-panel h-72 animate-pulse rounded-xl" />
      </div>
    );
  }

  const s = data?.summary;
  const maxStratAbs = Math.max(1, ...(data?.by_strategy.map((x) => Math.abs(x.pnl)) || [1]));
  const daily = data?.daily || [];
  const maxDailyAbs = Math.max(100, ...daily.map((d) => Math.abs(d.pnl)));
  const allPositions = data?.all_positions || [];
  const scopeCounts = {
    ALL: allPositions.length,
    PAST: filterPnlPositions(allPositions, 'PAST', data?.session_date).length,
    TODAY: filterPnlPositions(allPositions, 'TODAY', data?.session_date).length,
  };
  const strategyFilteredPositions = allPositions.filter((p) =>
    posStrategyFilter === 'ALL' ? true : p.strategy_slug === posStrategyFilter
  );
  const scopedPositions = filterPnlPositions(strategyFilteredPositions, posScope, data?.session_date).filter((p) =>
    selectedDateFilter ? p.session_date === selectedDateFilter : true
  );
  const paginatedPositions = paginateItems(scopedPositions, posPage, posPageSize);

  const availableMonths = listAvailablePnlMonths(strategyFilteredPositions, data?.session_date);
  const activeMonthKey =
    calendarMonth && /^\d{4}-\d{2}$/.test(calendarMonth) ? calendarMonth : availableMonths[0];
  const monthOptions = Array.from(new Set([activeMonthKey, ...availableMonths])).sort((a, b) =>
    b.localeCompare(a)
  );
  const calendarData = buildPnlCalendarMonth(activeMonthKey, strategyFilteredPositions);

  const calendarStrategyOptions = buildCalendarStrategyOptions(reports, allPositions);
  const activeCalendarStrategy =
    posStrategyFilter === 'ALL'
      ? null
      : calendarStrategyOptions.find((opt) => opt.slug === posStrategyFilter) || null;

  const handleStrategyFilterChange = (nextSlug: string) => {
    setPosStrategyFilter(nextSlug);
    if (nextSlug !== 'ALL' && reports.some((r) => r.slug === nextSlug)) {
      setSelectedSlug(nextSlug);
    }
    if (selectedDateFilter) {
      const hasMatchOnDate = allPositions.some(
        (p) =>
          p.session_date === selectedDateFilter &&
          (nextSlug === 'ALL' || p.strategy_slug === nextSlug)
      );
      if (!hasMatchOnDate) {
        setSelectedDateFilter('');
      }
    }
  };

  const selectedDayTrades = selectedDateFilter
    ? strategyFilteredPositions.filter((p) => p.session_date === selectedDateFilter)
    : [];
  const selectedDayNetPnl = Math.round(
    selectedDayTrades.reduce((acc, p) => acc + Number(p.pnl || 0), 0) * 100
  ) / 100;
  const selectedDayWins = selectedDayTrades.filter((p) => p.status !== 'OPEN' && p.pnl > 0).length;
  const selectedDayLosses = selectedDayTrades.filter((p) => p.status !== 'OPEN' && p.pnl < 0).length;
  const activeCalendarDays = calendarData.days.filter((d) => d.trades > 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">Profit &amp; Loss · Strategy Reports</h1>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Consolidated portfolio book, past &amp; current session positions, and per-strategy quantitative performance report.
          </p>
        </div>

        <div
          role="group"
          aria-label="Filter analytics by execution mode"
          className="flex items-center gap-0.5 rounded-lg border border-violet-500/18 bg-violet-50/75 p-0.5 font-mono dark:border-violet-300/15 dark:bg-[#100D1B]/75"
        >
          {([
            { id: 'ALL', label: 'All Modes' },
            { id: 'LIVE', label: 'Live Only' },
            { id: 'PAPER', label: 'Paper Only' },
          ] as const).map((tab) => (
            <button
              key={tab.id}
              type="button"
              aria-pressed={modeFilter === tab.id}
              onClick={() => setModeFilter(tab.id)}
              className={`rounded-md px-3 py-1.5 text-[11px] font-semibold transition-colors whitespace-nowrap shrink-0 ${
                modeFilter === tab.id
                  ? 'mint-gloss-btn'
                  : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      {/* 5 Portfolio Summary Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Today (Live)</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              (s?.today_live || 0) > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : (s?.today_live || 0) < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(s?.today_live || 0)}
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Today (Paper)</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              (s?.today_paper || 0) > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : (s?.today_paper || 0) < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(s?.today_paper || 0)}
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">This Week</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              (s?.this_week || 0) > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : (s?.this_week || 0) < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(s?.this_week || 0)}
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Gross P&amp;L</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              (s?.gross_pnl || 0) > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : (s?.gross_pnl || 0) < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(s?.gross_pnl || 0)}
          </div>
          <div className="mt-1 font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">
            {s?.total_trades || 0} trades
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Net After Charges</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              (s?.net_after_charges || 0) > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : (s?.net_after_charges || 0) < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(s?.net_after_charges || 0)}
          </div>
          <div className="mt-1 font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">
            Charges {formatINR(s?.total_charges || 0, true)}
          </div>
        </div>
      </div>

      {/* Monthly P&L Calendar View */}
      <div className="glass-panel rounded-xl p-5" data-testid="pnl-calendar-view">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-violet-500/18 pb-3 dark:border-violet-300/15">
          <div className="flex items-center gap-2">
            <CalendarDays className="h-4 w-4 text-violet-600 dark:text-violet-300" />
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                P&amp;L Calendar View · {calendarData.label}
                {activeCalendarStrategy ? ` · ${activeCalendarStrategy.name}` : ''}
              </h2>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Select any strategy and switch views to inspect daily P&amp;L, win/loss stats, and session trades.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <select
              aria-label="Select strategy for P&L calendar"
              value={posStrategyFilter}
              onChange={(e) => handleStrategyFilterChange(e.target.value)}
              className="glass-input rounded-md px-2.5 py-1.5 text-xs font-medium text-slate-900 dark:text-white"
            >
              <option value="ALL" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                All Strategies ({calendarStrategyOptions.length})
              </option>
              {calendarStrategyOptions.map((opt) => (
                <option key={opt.slug} value={opt.slug} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                  {opt.name}
                  {opt.indexSymbol ? ` · ${opt.indexSymbol}` : ''} ({opt.tradeCount}T)
                </option>
              ))}
            </select>

            <div
              role="group"
              aria-label="Calendar cell view option"
              className="flex items-center gap-0.5 rounded-lg border border-violet-500/18 bg-violet-50/75 p-0.5 font-mono dark:border-violet-300/15 dark:bg-[#100D1B]/75"
            >
              {([
                { id: 'PNL', label: 'Net P&L' },
                { id: 'WL', label: 'Win / Loss' },
                { id: 'LIST', label: 'Daily List' },
              ] as const).map((viewOpt) => (
                <button
                  key={viewOpt.id}
                  type="button"
                  aria-pressed={calendarViewMode === viewOpt.id}
                  onClick={() => setCalendarViewMode(viewOpt.id)}
                  className={`rounded-md px-2.5 py-1 text-[11px] font-semibold transition-colors whitespace-nowrap shrink-0 ${
                    calendarViewMode === viewOpt.id
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                  }`}
                >
                  {viewOpt.label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2.5 rounded-lg border border-violet-500/18 bg-violet-50/75 px-3 py-1.5 font-mono text-[11px] tabular-nums dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div>
                <span className="text-slate-500 dark:text-slate-400">Month Net: </span>
                <span
                  className={`font-bold ${
                    calendarData.monthPnl > 0
                      ? 'text-emerald-600 dark:text-emerald-300'
                      : calendarData.monthPnl < 0
                      ? 'text-rose-600 dark:text-rose-400'
                      : 'text-slate-900 dark:text-white'
                  }`}
                >
                  {formatSignedINR(calendarData.monthPnl)}
                </span>
              </div>
              <span className="text-slate-400 dark:text-slate-600">·</span>
              <div>
                <span className="font-semibold text-emerald-600 dark:text-emerald-300">{calendarData.greenDays}G</span>
                <span className="mx-1 text-slate-400">/</span>
                <span className="font-semibold text-rose-600 dark:text-rose-400">{calendarData.redDays}R</span>
                <span className="ml-1 text-slate-500 dark:text-slate-400">({calendarData.totalTrades} trades)</span>
              </div>
            </div>

            <div className="flex items-center gap-1">
              <button
                type="button"
                aria-label="Previous month"
                onClick={() => setCalendarMonth(shiftMonthKey(activeMonthKey, -1))}
                className="rounded-md border border-violet-300/70 bg-white/85 p-1.5 text-slate-700 hover:border-violet-500/50 hover:text-violet-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:hover:border-violet-400/45 dark:hover:text-violet-200"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>

              <select
                aria-label="Select calendar month"
                value={activeMonthKey}
                onChange={(e) => setCalendarMonth(e.target.value)}
                className="glass-input rounded-md px-2.5 py-1.5 font-mono text-xs font-medium text-slate-900 dark:text-white"
              >
                {monthOptions.map((mk) => (
                  <option key={mk} value={mk} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                    {formatMonthLabel(mk)}
                  </option>
                ))}
              </select>

              <button
                type="button"
                aria-label="Next month"
                onClick={() => setCalendarMonth(shiftMonthKey(activeMonthKey, 1))}
                className="rounded-md border border-violet-300/70 bg-white/85 p-1.5 text-slate-700 hover:border-violet-500/50 hover:text-violet-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:hover:border-violet-400/45 dark:hover:text-violet-200"
              >
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>

        {calendarViewMode === 'LIST' ? (
          activeCalendarDays.length === 0 ? (
            <div className="rounded-lg border border-violet-500/15 bg-violet-50/50 py-8 text-center text-xs text-slate-500 dark:border-violet-300/10 dark:bg-[#100D1B]/50 dark:text-slate-400">
              No trading sessions recorded for {activeCalendarStrategy ? activeCalendarStrategy.name : 'any strategy'} in {calendarData.label}.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs font-mono tabular-nums">
                <thead>
                  <tr className="border-b border-violet-500/18 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                    <th className="py-2 pr-3 font-medium">Session Date</th>
                    <th className="py-2 pr-3 text-right font-medium">Trades</th>
                    <th className="py-2 pr-3 text-right font-medium">Wins / Losses</th>
                    <th className="py-2 pr-3 text-right font-medium">Win Rate</th>
                    <th className="py-2 text-right font-medium">Net P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                  {activeCalendarDays.map((d) => {
                    const closedCount = d.wins + d.losses;
                    const wr = closedCount > 0 ? Math.round((d.wins / closedCount) * 100) : 0;
                    const isSelected = selectedDateFilter === d.date;
                    return (
                      <tr
                        key={d.date}
                        onClick={() => setSelectedDateFilter((prev) => (prev === d.date ? '' : d.date))}
                        className={`cursor-pointer transition-colors ${
                          isSelected
                            ? 'bg-violet-500/12 dark:bg-violet-500/15'
                            : 'hover:bg-violet-500/5 dark:hover:bg-violet-400/[0.06]'
                        }`}
                      >
                        <td className="py-2.5 pr-3 font-semibold text-slate-900 dark:text-white">
                          {d.date}
                          {d.date === data?.session_date && (
                            <span className="ml-2 rounded bg-violet-500/15 px-1.5 py-0.5 text-[9px] font-bold uppercase text-violet-700 dark:bg-violet-400/20 dark:text-violet-200">
                              Today
                            </span>
                          )}
                        </td>
                        <td className="py-2.5 pr-3 text-right text-slate-700 dark:text-slate-300">
                          {d.trades}
                          {d.openCount > 0 ? ` (${d.openCount} open)` : ''}
                        </td>
                        <td className="py-2.5 pr-3 text-right">
                          <span className="text-emerald-600 dark:text-emerald-300">{d.wins}W</span>
                          <span className="mx-1 text-slate-400">/</span>
                          <span className="text-rose-600 dark:text-rose-400">{d.losses}L</span>
                        </td>
                        <td className="py-2.5 pr-3 text-right text-slate-700 dark:text-slate-300">
                          {closedCount > 0 ? `${wr}%` : '—'}
                        </td>
                        <td
                          className={`py-2.5 text-right font-semibold ${
                            d.pnl > 0
                              ? 'text-emerald-600 dark:text-emerald-300'
                              : d.pnl < 0
                              ? 'text-rose-600 dark:text-rose-400'
                              : 'text-slate-700 dark:text-slate-300'
                          }`}
                        >
                          {formatSignedINR(d.pnl)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )
        ) : (
          <div className="grid grid-cols-7 gap-1.5 font-mono text-[11px]">
            {['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'].map((dow) => (
              <div
                key={dow}
                className="py-1 text-center text-[10px] font-semibold tracking-wider text-slate-500 dark:text-slate-400"
              >
                {dow}
              </div>
            ))}

            {Array.from({ length: calendarData.leadingEmpty }).map((_, idx) => (
              <div
                key={`lead-${idx}`}
                className="min-h-[72px] rounded-lg border border-transparent bg-slate-100/40 dark:bg-[#100D1B]/30"
              />
            ))}

            {calendarData.days.map((d) => {
              const hasTrades = d.trades > 0;
              const isSelected = selectedDateFilter === d.date;
              const isToday = d.date === data?.session_date;
              const closedCount = d.wins + d.losses;
              const winRatePct = closedCount > 0 ? Math.round((d.wins / closedCount) * 100) : 0;
              const toneClass = !hasTrades
                ? 'border-violet-500/10 bg-white/45 text-slate-400 dark:border-violet-300/8 dark:bg-[#100D1B]/55 dark:text-slate-500'
                : d.pnl > 0
                ? 'border-emerald-500/35 bg-emerald-500/12 text-emerald-800 hover:border-emerald-500/60 dark:border-emerald-400/30 dark:bg-emerald-400/12 dark:text-emerald-200'
                : d.pnl < 0
                ? 'border-rose-500/35 bg-rose-500/12 text-rose-800 hover:border-rose-500/60 dark:border-rose-400/30 dark:bg-rose-400/12 dark:text-rose-200'
                : 'border-violet-500/25 bg-violet-500/10 text-slate-800 dark:border-violet-300/20 dark:bg-violet-500/10 dark:text-slate-200';

              return (
                <button
                  key={d.date}
                  type="button"
                  disabled={!hasTrades}
                  onClick={() => setSelectedDateFilter((prev) => (prev === d.date ? '' : d.date))}
                  className={`flex min-h-[72px] flex-col justify-between rounded-lg border p-2 text-left transition-all tabular-nums ${toneClass} ${
                    hasTrades ? 'cursor-pointer' : 'cursor-default'
                  } ${isSelected ? 'ring-2 ring-violet-500 dark:ring-violet-400' : ''}`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span
                      className={`text-[11px] font-semibold ${
                        isToday
                          ? 'text-violet-700 dark:text-violet-300'
                          : hasTrades
                          ? 'text-slate-800 dark:text-slate-100'
                          : 'text-slate-400 dark:text-slate-500'
                      }`}
                    >
                      {d.day}
                    </span>
                    {isToday && (
                      <span className="rounded bg-violet-500/15 px-1 py-0.5 text-[8px] font-bold uppercase text-violet-700 dark:bg-violet-400/20 dark:text-violet-200">
                        Today
                      </span>
                    )}
                  </div>

                  {hasTrades ? (
                    calendarViewMode === 'WL' ? (
                      <div className="mt-1">
                        <div className="truncate text-[11px] font-bold text-slate-900 dark:text-white">
                          {closedCount > 0 ? `${winRatePct}% WR` : `${d.openCount} OPEN`}
                        </div>
                        <div className="mt-0.5 flex items-center justify-between gap-1 text-[9px]">
                          <span>
                            <span className="font-semibold text-emerald-700 dark:text-emerald-300">{d.wins}W</span>
                            {' / '}
                            <span className="font-semibold text-rose-700 dark:text-rose-300">{d.losses}L</span>
                          </span>
                          <span className="truncate opacity-80">{formatCompactINR(d.pnl)}</span>
                        </div>
                      </div>
                    ) : (
                      <div className="mt-1">
                        <div
                          className={`truncate text-[11px] font-bold ${
                            d.pnl > 0
                              ? 'text-emerald-700 dark:text-emerald-300'
                              : d.pnl < 0
                              ? 'text-rose-700 dark:text-rose-300'
                              : 'text-slate-700 dark:text-slate-300'
                          }`}
                        >
                          {formatCompactINR(d.pnl)}
                        </div>
                        <div className="mt-0.5 text-[9px] text-slate-600 dark:text-slate-400">
                          {d.trades}T · {d.wins}W
                        </div>
                      </div>
                    )
                  ) : (
                    <div className="text-[10px] opacity-50">—</div>
                  )}
                </button>
              );
            })}

            {Array.from({ length: calendarData.trailingEmpty }).map((_, idx) => (
              <div
                key={`trail-${idx}`}
                className="min-h-[72px] rounded-lg border border-transparent bg-slate-100/40 dark:bg-[#100D1B]/30"
              />
            ))}
          </div>
        )}

        {selectedDateFilter && (
          <div
            data-testid="pnl-calendar-day-detail"
            className="mt-4 rounded-lg border border-violet-500/20 bg-violet-50/75 p-4 dark:border-violet-300/15 dark:bg-[#100D1B]/72"
          >
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-violet-500/15 pb-2.5 dark:border-violet-300/12">
              <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
                <span className="font-semibold text-slate-900 dark:text-white">
                  {selectedDateFilter}
                </span>
                <span className="text-slate-400">·</span>
                <span className="text-violet-700 dark:text-violet-300">
                  {activeCalendarStrategy ? activeCalendarStrategy.name : 'All Strategies'}
                </span>
                <span className="text-slate-400">·</span>
                <span
                  className={`font-bold ${
                    selectedDayNetPnl > 0
                      ? 'text-emerald-600 dark:text-emerald-300'
                      : selectedDayNetPnl < 0
                      ? 'text-rose-600 dark:text-rose-400'
                      : 'text-slate-700 dark:text-slate-300'
                  }`}
                >
                  {formatSignedINR(selectedDayNetPnl)}
                </span>
                <span className="text-slate-500 dark:text-slate-400">
                  ({selectedDayTrades.length} trades · {selectedDayWins}W/{selectedDayLosses}L)
                </span>
              </div>

              <button
                type="button"
                onClick={() => setSelectedDateFilter('')}
                className="inline-flex items-center gap-1 rounded-md border border-violet-300/70 bg-white/85 px-2.5 py-1 font-mono text-[11px] font-medium text-slate-700 hover:border-violet-500/50 hover:text-violet-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200"
              >
                <span>Clear Day</span>
                <X className="h-3 w-3" />
              </button>
            </div>

            {selectedDayTrades.length === 0 ? (
              <div className="py-3 text-center text-xs text-slate-500 dark:text-slate-400">
                No trades recorded on {selectedDateFilter} for this strategy.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-violet-500/15 text-[10px] uppercase tracking-wider text-slate-500 dark:border-violet-300/12 dark:text-slate-400">
                      <th className="py-1.5 pr-3 font-medium">Route</th>
                      <th className="py-1.5 pr-3 font-medium">Strategy</th>
                      <th className="py-1.5 pr-3 font-medium">Contract</th>
                      <th className="py-1.5 pr-3 font-medium">Entry</th>
                      <th className="py-1.5 pr-3 font-medium">Exit / LTP</th>
                      <th className="py-1.5 pr-3 text-right font-medium">Qty</th>
                      <th className="py-1.5 pr-3 font-medium">State</th>
                      <th className="py-1.5 text-right font-medium">Net P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                    {selectedDayTrades.map((pos) => (
                      <tr
                        key={pos.id}
                        onClick={() => {
                          if (reports.some((r) => r.slug === pos.strategy_slug)) {
                            setSelectedSlug(pos.strategy_slug);
                          }
                        }}
                        className="cursor-pointer transition-colors hover:bg-violet-500/5 dark:hover:bg-violet-400/[0.06]"
                      >
                        <td className="py-2 pr-3 whitespace-nowrap">
                          <span
                            className={
                              pos.mode === 'LIVE'
                                ? 'font-semibold text-emerald-600 dark:text-emerald-300'
                                : 'text-violet-600 dark:text-violet-300'
                            }
                          >
                            {pos.mode}
                          </span>
                        </td>
                        <td className="py-2 pr-3 font-sans font-medium text-slate-800 dark:text-slate-200 whitespace-nowrap">
                          {pos.strategy_name || pos.strategy_slug}
                        </td>
                        <td className="py-2 pr-3 font-semibold text-emerald-600 dark:text-emerald-300 whitespace-nowrap">
                          {pos.contract_symbol}
                        </td>
                        <td className="py-2 pr-3 text-violet-600 dark:text-violet-300 whitespace-nowrap">
                          {pos.entry_price.toFixed(2)} <span className="text-slate-500">{pos.entry_time}</span>
                        </td>
                        <td className="py-2 pr-3 text-slate-800 dark:text-slate-200 whitespace-nowrap">
                          {(pos.status === 'OPEN' ? pos.ltp : pos.exit_price).toFixed(2)}{' '}
                          <span className="text-slate-500">{pos.status === 'OPEN' ? 'LTP' : pos.exit_time}</span>
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-800 dark:text-slate-200">{pos.qty}</td>
                        <td className="py-2 pr-3 text-slate-700 dark:text-slate-300 whitespace-nowrap">
                          {pos.status === 'OPEN' ? 'OPEN' : pos.exit_reason || 'CLOSED'}
                        </td>
                        <td
                          className={`py-2 text-right font-semibold whitespace-nowrap ${
                            pos.pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                          }`}
                        >
                          {formatSignedINR(pos.pnl)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Past & Current Positions Ledger */}
      <div className="glass-panel rounded-xl p-5" data-testid="pnl-positions-ledger">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-violet-500/18 pb-3 dark:border-violet-300/15">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-violet-600 dark:text-violet-300" />
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Past &amp; Current Positions</h2>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Complete position history across past sessions and today.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {selectedDateFilter && (
              <button
                type="button"
                onClick={() => setSelectedDateFilter('')}
                className="inline-flex items-center gap-1 rounded-md border border-violet-500/40 bg-violet-500/12 px-2.5 py-1 font-mono text-[11px] font-semibold text-violet-700 hover:bg-violet-500/20 dark:border-violet-400/35 dark:bg-violet-400/15 dark:text-violet-200"
              >
                <span>Date: {selectedDateFilter}</span>
                <X className="h-3 w-3" />
              </button>
            )}

            <div className="flex items-center gap-0.5 rounded-lg border border-violet-500/18 bg-violet-50/75 p-0.5 font-mono dark:border-violet-300/15 dark:bg-[#100D1B]/75">
              {([
                { id: 'ALL', label: `All (${scopeCounts.ALL})` },
                { id: 'PAST', label: `Past Sessions (${scopeCounts.PAST})` },
                { id: 'TODAY', label: `Today (${scopeCounts.TODAY})` },
              ] as const).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setPosScope(tab.id)}
                  className={`rounded-md px-2.5 py-1 text-[11px] font-semibold transition-colors whitespace-nowrap shrink-0 ${
                    posScope === tab.id
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <select
              aria-label="Filter positions by strategy"
              value={posStrategyFilter}
              onChange={(e) => handleStrategyFilterChange(e.target.value)}
              className="glass-input rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-900 dark:text-white"
            >
              <option value="ALL" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                All Strategies ({calendarStrategyOptions.length})
              </option>
              {calendarStrategyOptions.map((ps) => (
                <option key={ps.slug} value={ps.slug} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                  {ps.name}
                  {ps.indexSymbol ? ` · ${ps.indexSymbol}` : ''}
                </option>
              ))}
            </select>

            <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
              {scopedPositions.length} total
            </span>
          </div>
        </div>

        {scopedPositions.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
            No positions match this filter yet.
          </div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs font-mono tabular-nums">
                <thead>
                  <tr className="border-b border-violet-500/18 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                    <th className="py-2 pr-3 font-medium">Date</th>
                    <th className="py-2 pr-3 font-medium">Route</th>
                    <th className="py-2 pr-3 font-medium">Strategy</th>
                    <th className="py-2 pr-3 font-medium">Contract</th>
                    <th className="py-2 pr-3 font-medium">Entry</th>
                    <th className="py-2 pr-3 font-medium">Exit / LTP</th>
                    <th className="py-2 pr-3 text-right font-medium">Qty</th>
                    <th className="py-2 pr-3 font-medium">State</th>
                    <th className="py-2 pr-3 text-right font-medium">Charges</th>
                    <th className="py-2 text-right font-medium">Net P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                  {paginatedPositions.items.map((pos) => (
                    <tr
                      key={pos.id}
                      onClick={() => setSelectedSlug(pos.strategy_slug)}
                      className="cursor-pointer transition-colors hover:bg-violet-500/5 dark:hover:bg-violet-400/[0.06]"
                    >
                      <td className="py-2.5 pr-3 text-slate-500 dark:text-slate-400 whitespace-nowrap">{pos.session_date}</td>
                      <td className="py-2.5 pr-3 whitespace-nowrap">
                        <span
                          className={
                            pos.mode === 'LIVE'
                              ? 'font-semibold text-emerald-600 dark:text-emerald-300'
                              : 'text-violet-600 dark:text-violet-300'
                          }
                        >
                          {pos.mode}
                        </span>{' '}
                        <span className="text-slate-500 dark:text-slate-400">· {pos.broker_code.toUpperCase()}</span>
                      </td>
                      <td className="py-2.5 pr-3 font-sans text-slate-800 dark:text-slate-200 whitespace-nowrap">
                        <span className="font-medium">{pos.strategy_name || pos.strategy_slug}</span>
                      </td>
                      <td className="py-2.5 pr-3 font-semibold text-emerald-600 dark:text-emerald-300 whitespace-nowrap">
                        <span className="inline-flex items-center gap-1.5">
                          {pos.side === 'SELL' && (
                            <span className="rounded border border-amber-500/35 bg-amber-500/12 px-1 py-0.5 text-[9px] font-bold text-amber-700 dark:border-amber-400/35 dark:bg-amber-400/12 dark:text-amber-300">
                              SELL
                            </span>
                          )}
                          <span>{pos.contract_symbol}</span>
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-violet-600 dark:text-violet-300 whitespace-nowrap">
                        {pos.entry_price.toFixed(2)} <span className="text-slate-500">{pos.entry_time}</span>
                      </td>
                      <td className="py-2.5 pr-3 text-slate-800 dark:text-slate-200 whitespace-nowrap">
                        {(pos.status === 'OPEN' ? pos.ltp : pos.exit_price).toFixed(2)}{' '}
                        <span className="text-slate-500">{pos.status === 'OPEN' ? 'LTP' : pos.exit_time}</span>
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{pos.qty}</td>
                      <td className="py-2.5 pr-3 text-slate-700 dark:text-slate-300 whitespace-nowrap">
                        {pos.status === 'OPEN' ? 'OPEN' : pos.exit_reason || 'CLOSED'}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-500 dark:text-slate-400">{formatINR(pos.charges, true)}</td>
                      <td
                        className={`py-2.5 text-right font-semibold whitespace-nowrap ${
                          pos.pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                        }`}
                      >
                        {formatSignedINR(pos.pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <PaginationControls
              page={paginatedPositions.page}
              totalPages={paginatedPositions.totalPages}
              pageSize={paginatedPositions.pageSize}
              totalItems={paginatedPositions.totalItems}
              startDisplay={paginatedPositions.startDisplay}
              endDisplay={paginatedPositions.endDisplay}
              onPageChange={setPosPage}
              onPageSizeChange={setPosPageSize}
              itemLabel="trades"
            />
          </>
        )}
      </div>

      {/* Strategy Performance Comparison Matrix */}
      <div className="glass-panel rounded-xl p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-violet-500/18 pb-3 dark:border-violet-300/15">
          <div className="flex items-center gap-2">
            <BarChart3 className="h-4 w-4 text-violet-600 dark:text-violet-300" />
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Strategy Performance Matrix</h2>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Click any strategy row to inspect its dedicated equity curve, exit profile, and full trade ledger.
              </p>
            </div>
          </div>
          <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
            {reports.length} strategies tracked
          </span>
        </div>

        {reports.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
            No strategy performance records available yet.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-violet-500/18 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                  <th className="py-2.5 pr-3 font-medium">Strategy</th>
                  <th className="py-2.5 pr-3 font-medium">Mode</th>
                  <th className="py-2.5 pr-3 font-medium">TF</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Trades (W/L)</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Win Rate</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Profit Factor</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Expectancy</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Max DD</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Charges</th>
                  <th className="py-2.5 pr-3 text-right font-medium">Net P&amp;L</th>
                  <th className="py-2.5 text-right font-medium">Report</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                {reports.map((rep) => {
                  const isSelected = selectedReport?.slug === rep.slug;
                  return (
                    <tr
                      key={rep.slug}
                      onClick={() => setSelectedSlug(rep.slug)}
                      className={`cursor-pointer transition-colors ${
                        isSelected ? 'bg-violet-500/12 dark:bg-violet-500/15' : 'hover:bg-violet-500/5 dark:hover:bg-violet-400/[0.06]'
                      }`}
                    >
                      <td className="py-2.5 pr-3 font-sans">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-slate-900 dark:text-white whitespace-nowrap">{rep.name}</span>
                          <span className="font-mono text-[10px] text-violet-600 dark:text-violet-300">{rep.index_symbol}</span>
                        </div>
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={
                            rep.mode === 'LIVE_PAPER'
                              ? 'font-semibold text-teal-700 dark:text-teal-300'
                              : rep.mode === 'LIVE'
                              ? 'font-semibold text-emerald-600 dark:text-emerald-300'
                              : rep.mode === 'PAPER'
                              ? 'text-violet-600 dark:text-violet-300'
                              : 'text-slate-500'
                          }
                        >
                          {rep.mode === 'LIVE_PAPER' ? 'LIVE + PAPER' : rep.mode}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-slate-700 dark:text-slate-300">{rep.timeframe || '5m'}</td>
                      <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200 whitespace-nowrap">
                        {rep.total_trades}{' '}
                        <span className="text-slate-500 dark:text-slate-400">
                          ({rep.wins}W/{rep.losses}L)
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-900 dark:text-white">{rep.win_rate.toFixed(1)}%</td>
                      <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{rep.profit_factor.toFixed(2)}</td>
                      <td
                        className={`py-2.5 pr-3 text-right ${
                          rep.expectancy > 0
                            ? 'text-emerald-600 dark:text-emerald-300'
                            : rep.expectancy < 0
                            ? 'text-rose-600 dark:text-rose-400'
                            : 'text-slate-500 dark:text-slate-400'
                        }`}
                      >
                        {formatSignedINR(rep.expectancy)}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-rose-600 dark:text-rose-400">
                        {rep.max_drawdown < 0 ? formatSignedINR(rep.max_drawdown) : formatINR(0)}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-500 dark:text-slate-400">{formatINR(rep.total_charges, true)}</td>
                      <td
                        className={`py-2.5 pr-3 text-right font-semibold ${
                          rep.net_pnl > 0
                            ? 'text-emerald-600 dark:text-emerald-300'
                            : rep.net_pnl < 0
                            ? 'text-rose-600 dark:text-rose-400'
                            : 'text-slate-700 dark:text-slate-300'
                        }`}
                      >
                        {formatSignedINR(rep.net_pnl)}
                      </td>
                      <td className="py-2.5 text-right">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedSlug(rep.slug);
                          }}
                          className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors whitespace-nowrap shrink-0 ${
                            isSelected
                              ? 'mint-gloss-btn font-semibold'
                              : 'border border-violet-300/70 bg-white/85 text-slate-700 hover:border-violet-500/55 hover:text-violet-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:hover:border-violet-400/45 dark:hover:text-violet-200'
                          }`}
                        >
                          <span>{isSelected ? 'Viewing' : 'Inspect'}</span>
                          <ArrowUpRight className="h-3 w-3" />
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Selected Strategy Deep-Dive Report */}
      {selectedReport && (
        <div className="glass-panel rounded-xl p-5 space-y-5" data-testid="strategy-deep-dive-report">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-violet-500/18 pb-4 dark:border-violet-300/15">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-bold text-slate-900 dark:text-white">{selectedReport.name} · Performance Report</h2>
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                <span className="font-semibold text-violet-600 dark:text-violet-300">{selectedReport.index_symbol}</span>
                <span>·</span>
                <span>{selectedReport.timeframe || '5m'} timeframe</span>
                <span>·</span>
                <span>{selectedReport.apply_on === 'BOTH' ? 'CE & PE' : selectedReport.apply_on}</span>
                <span>·</span>
                <span>{selectedReport.lots} {selectedReport.lots === 1 ? 'lot' : 'lots'}</span>
                <span>·</span>
                <span>Mode: {selectedReport.mode === 'LIVE_PAPER' ? 'LIVE + PAPER' : selectedReport.mode}</span>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="Select strategy performance report"
                value={selectedReport.slug}
                onChange={(e) => setSelectedSlug(e.target.value)}
                className="glass-input rounded-lg px-3 py-1.5 text-xs font-medium text-slate-900 dark:text-white"
              >
                {reports.map((r) => (
                  <option key={r.slug} value={r.slug} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                    {r.name} ({r.index_symbol})
                  </option>
                ))}
              </select>

              <button
                type="button"
                onClick={() => exportStrategyReportPdf(selectedReport)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-500/12 px-3 py-1.5 text-xs font-semibold text-violet-700 hover:bg-violet-500/20 whitespace-nowrap shrink-0 dark:border-violet-400/35 dark:bg-violet-400/14 dark:text-violet-200 dark:hover:bg-violet-400/22"
              >
                <FileText className="h-3.5 w-3.5 text-violet-600 dark:text-violet-300" />
                <span>Export PDF</span>
              </button>

              <button
                type="button"
                onClick={() => handleExportStrategyCsv(selectedReport)}
                disabled={selectedReport.trades.length === 0}
                className="inline-flex items-center gap-1.5 rounded-lg border border-violet-300/70 bg-white/85 px-3 py-1.5 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/50 hover:text-violet-700 disabled:opacity-40 whitespace-nowrap shrink-0 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/45 dark:hover:text-violet-200"
              >
                <Download className="h-3.5 w-3.5" />
                <span>Export CSV</span>
              </button>

              {onOpenBacktest && (
                <button
                  type="button"
                  onClick={() => onOpenBacktest(selectedReport.slug)}
                  className="mint-gloss-btn inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold whitespace-nowrap shrink-0"
                >
                  <Play className="h-3.5 w-3.5 fill-current" />
                  <span>Backtest</span>
                </button>
              )}
            </div>
          </div>

          {/* 6 Strategy KPI Strips */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-3.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Net P&amp;L</div>
              <div
                className={`mt-1.5 font-mono text-lg font-bold tabular-nums ${
                  selectedReport.net_pnl > 0
                    ? 'text-emerald-600 dark:text-emerald-300'
                    : selectedReport.net_pnl < 0
                    ? 'text-rose-600 dark:text-rose-400'
                    : 'text-slate-900 dark:text-white'
                }`}
              >
                {formatSignedINR(selectedReport.net_pnl)}
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                Today {formatSignedINR(selectedReport.today_pnl)}
              </div>
              {modeFilter === 'ALL' &&
                (selectedReport.live_trades_count ?? 0) > 0 &&
                (selectedReport.paper_trades_count ?? 0) > 0 && (
                  <div className="mt-1 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                    <span className="text-emerald-600 dark:text-emerald-300">
                      Live {formatSignedINR(selectedReport.live_net_pnl ?? 0)}
                    </span>
                    {' · '}
                    <span className="text-violet-600 dark:text-violet-300">
                      Paper {formatSignedINR(selectedReport.paper_net_pnl ?? 0)}
                    </span>
                  </div>
                )}
            </div>

            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-3.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Win Rate</div>
              <div className="mt-1.5 font-mono text-lg font-bold text-slate-900 dark:text-white tabular-nums">
                {selectedReport.win_rate.toFixed(1)}%
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                {selectedReport.wins}W / {selectedReport.losses}L · {selectedReport.open_trades} open
              </div>
            </div>

            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-3.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Profit Factor</div>
              <div className="mt-1.5 font-mono text-lg font-bold text-emerald-600 dark:text-emerald-300 tabular-nums">
                {selectedReport.profit_factor.toFixed(2)}
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                Gross {formatSignedINR(selectedReport.gross_pnl)}
              </div>
            </div>

            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-3.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Expectancy</div>
              <div
                className={`mt-1.5 font-mono text-lg font-bold tabular-nums ${
                  selectedReport.expectancy >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                }`}
              >
                {formatSignedINR(selectedReport.expectancy)}
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                Avg W {formatINR(selectedReport.avg_win)} / L {formatINR(selectedReport.avg_loss)}
              </div>
            </div>

            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-3.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Max Drawdown</div>
              <div className="mt-1.5 font-mono text-lg font-bold text-rose-600 dark:text-rose-400 tabular-nums">
                {selectedReport.max_drawdown < 0 ? formatSignedINR(selectedReport.max_drawdown) : formatINR(0)}
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                Charges {formatINR(selectedReport.total_charges, true)}
              </div>
            </div>

            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-3.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Best / Worst</div>
              <div className="mt-1.5 font-mono text-sm font-bold text-emerald-600 dark:text-emerald-300 tabular-nums">
                {formatSignedINR(selectedReport.best_trade)}
              </div>
              <div className="mt-0.5 font-mono text-xs text-rose-600 dark:text-rose-400 tabular-nums">
                Worst {formatSignedINR(selectedReport.worst_trade)}
              </div>
            </div>
          </div>

          {/* Strategy Details & Rules (mirrors downloaded PDF details section) */}
          {(() => {
            const details = buildStrategyDetailsSummary({
              slug: selectedReport.slug,
              name: selectedReport.name,
              filename: selectedReport.filename,
              description: selectedReport.description,
              index_symbol: selectedReport.index_symbol,
              timeframe: selectedReport.timeframe,
              mode: selectedReport.mode,
              apply_on: selectedReport.apply_on,
              strike_mode: selectedReport.strike_mode,
              lots: selectedReport.lots,
              target_pts: selectedReport.target_pts,
              sl_pts: selectedReport.sl_pts,
              force_exit_time: selectedReport.force_exit_time,
              max_trades_per_day: selectedReport.max_trades_per_day,
              no_trade_start: selectedReport.no_trade_start,
              no_trade_end: selectedReport.no_trade_end,
              max_daily_loss: selectedReport.max_daily_loss,
            });
            return (
              <div
                data-testid="strategy-report-details"
                className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-4 space-y-2.5 dark:border-violet-300/12 dark:bg-[#100D1B]/72"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-violet-600 dark:text-violet-300">
                    Strategy Details &amp; Rules
                  </div>
                  <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400">
                    {selectedReport.filename || `${selectedReport.slug}.py`}
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4 font-mono text-[11px]">
                  {details.rows.map((row) => (
                    <div key={row.label} className="rounded-md border border-violet-500/12 bg-white/85 px-2.5 py-2 dark:border-violet-300/10 dark:bg-[#141022]/75">
                      <div className="text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">{row.label}</div>
                      <div className="mt-0.5 text-slate-900 dark:text-slate-200">{row.value}</div>
                    </div>
                  ))}
                </div>
                <p className="text-xs leading-relaxed text-slate-700 dark:text-slate-300">{details.descriptionText}</p>
              </div>
            );
          })()}

          {/* Equity Curve + Breakdowns */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.4fr_1fr]">
            <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-4 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
              <div className="mb-2 flex items-center justify-between text-[11px] font-mono uppercase tracking-wider text-slate-500 dark:text-slate-400">
                <span>Cumulative Equity Curve · {selectedReport.name}</span>
                <span>{selectedReport.closed_trades} closed trades</span>
              </div>
              <EquityCurveChart
                points={selectedReport.equity_curve.map((pt) => ({
                  idx: pt.idx,
                  date: pt.date,
                  equity: pt.equity,
                  drawdown: pt.drawdown,
                }))}
                height={185}
                showDrawdown={true}
              />
            </div>

            <div className="space-y-3">
              {/* CE vs PE Split */}
              <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-4 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
                <div className="mb-2.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Option Side Attribution
                </div>
                <div className="grid grid-cols-2 gap-3 font-mono tabular-nums">
                  <div>
                    <div className="text-[11px] text-slate-500 dark:text-slate-400">Calls (CE) · {selectedReport.ce_trades}</div>
                    <div
                      className={`mt-1 text-base font-bold ${
                        selectedReport.ce_pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                      }`}
                    >
                      {formatSignedINR(selectedReport.ce_pnl)}
                    </div>
                  </div>
                  <div>
                    <div className="text-[11px] text-slate-500 dark:text-slate-400">Puts (PE) · {selectedReport.pe_trades}</div>
                    <div
                      className={`mt-1 text-base font-bold ${
                        selectedReport.pe_pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                      }`}
                    >
                      {formatSignedINR(selectedReport.pe_pnl)}
                    </div>
                  </div>
                </div>
              </div>

              {/* Exit Reason Breakdown */}
              <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 p-4 dark:border-violet-300/12 dark:bg-[#100D1B]/72">
                <div className="mb-2.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Exit Reason Distribution
                </div>
                <div className="grid grid-cols-4 gap-2 font-mono text-xs tabular-nums">
                  <div>
                    <div className="text-[10px] text-slate-500 dark:text-slate-400">Target / Green</div>
                    <div className="mt-1 text-base font-bold text-emerald-600 dark:text-emerald-300">
                      {selectedReport.exit_breakdown.target}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500 dark:text-slate-400">Stop-Loss / Red</div>
                    <div className="mt-1 text-base font-bold text-rose-600 dark:text-rose-400">
                      {selectedReport.exit_breakdown.sl}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500 dark:text-slate-400">Time / EOD</div>
                    <div className="mt-1 text-base font-bold text-violet-600 dark:text-violet-300">
                      {selectedReport.exit_breakdown.time}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500 dark:text-slate-400">Manual / Other</div>
                    <div className="mt-1 text-base font-bold text-slate-700 dark:text-slate-300">
                      {selectedReport.exit_breakdown.other}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Daily Session Strip for Selected Strategy */}
          {selectedReport.daily.length > 0 && (
            <div>
              <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Session Breakdown ({selectedReport.daily.length} sessions)
              </div>
              <div className="flex flex-wrap gap-2 font-mono text-xs tabular-nums">
                {selectedReport.daily.map((d) => (
                  <div
                    key={d.date}
                    className={`rounded-lg border px-3 py-1.5 ${
                      d.pnl >= 0
                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:border-emerald-400/25 dark:bg-emerald-400/10 dark:text-emerald-300'
                        : 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:border-rose-400/25 dark:bg-rose-400/10 dark:text-rose-300'
                    }`}
                  >
                    <div className="text-[10px] text-slate-500 dark:text-slate-400">
                      {d.date} · {d.wins}/{d.trades}W
                    </div>
                    <div className="font-semibold">{formatSignedINR(d.pnl)}</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Strategy Trade Ledger */}
          {(() => {
            const paginatedRepTrades = paginateItems(selectedReport.trades, repPage, repPageSize);
            return (
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <div className="text-xs font-semibold text-slate-900 dark:text-white">
                    Executed Trades · {selectedReport.name}
                  </div>
                  <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                    {selectedReport.trades.length} records
                  </span>
                </div>
                {selectedReport.trades.length === 0 ? (
                  <div className="rounded-lg border border-violet-500/18 bg-violet-50/75 py-6 text-center text-xs text-slate-500 dark:border-violet-300/12 dark:bg-[#100D1B]/60 dark:text-slate-400">
                    No executed trades logged for {selectedReport.name} yet. Run a scan or backtest to inspect trade attribution.
                  </div>
                ) : (
                  <>
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs font-mono tabular-nums">
                        <thead>
                          <tr className="border-b border-violet-500/18 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                            <th className="py-2 pr-3 font-medium">Date</th>
                            <th className="py-2 pr-3 font-medium">Mode</th>
                            <th className="py-2 pr-3 font-medium">Contract</th>
                            <th className="py-2 pr-3 font-medium">Entry</th>
                            <th className="py-2 pr-3 font-medium">Exit / LTP</th>
                            <th className="py-2 pr-3 text-right font-medium">Qty</th>
                            <th className="py-2 pr-3 font-medium">Status / Reason</th>
                            <th className="py-2 pr-3 text-right font-medium">Charges</th>
                            <th className="py-2 text-right font-medium">Net P&amp;L</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                          {paginatedRepTrades.items.map((t) => (
                            <tr key={t.id} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/[0.06]">
                              <td className="py-2 pr-3 text-slate-500 dark:text-slate-400">{t.session_date}</td>
                              <td className="py-2 pr-3 text-slate-700 dark:text-slate-300">{t.mode}</td>
                              <td className="py-2 pr-3 font-semibold text-emerald-600 dark:text-emerald-300">
                                <span className="inline-flex items-center gap-1.5">
                                  {t.side === 'SELL' && (
                                    <span className="rounded border border-amber-500/35 bg-amber-500/12 px-1 py-0.5 text-[9px] font-bold text-amber-700 dark:border-amber-400/35 dark:bg-amber-400/12 dark:text-amber-300">
                                      SELL
                                    </span>
                                  )}
                                  <span>{t.contract_symbol}</span>
                                </span>
                              </td>
                              <td className="py-2 pr-3 text-violet-600 dark:text-violet-300">
                                {t.entry_price.toFixed(2)} <span className="text-slate-500">{t.entry_time}</span>
                              </td>
                              <td className="py-2 pr-3 text-slate-800 dark:text-slate-200">
                                {(t.status === 'OPEN' ? t.ltp : t.exit_price).toFixed(2)}{' '}
                                <span className="text-slate-500">{t.status === 'OPEN' ? 'LTP' : t.exit_time}</span>
                              </td>
                              <td className="py-2 pr-3 text-right text-slate-800 dark:text-slate-200">{t.qty}</td>
                              <td className="py-2 pr-3 text-slate-700 dark:text-slate-300">{t.status === 'OPEN' ? 'OPEN' : t.exit_reason}</td>
                              <td className="py-2 pr-3 text-right text-slate-500 dark:text-slate-400">{formatINR(t.charges, true)}</td>
                              <td
                                className={`py-2 text-right font-semibold ${
                                  t.pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                                }`}
                              >
                                {formatSignedINR(t.pnl)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <PaginationControls
                      page={paginatedRepTrades.page}
                      totalPages={paginatedRepTrades.totalPages}
                      pageSize={paginatedRepTrades.pageSize}
                      totalItems={paginatedRepTrades.totalItems}
                      startDisplay={paginatedRepTrades.startDisplay}
                      endDisplay={paginatedRepTrades.endDisplay}
                      pageSizeOptions={[10, 20, 50]}
                      onPageChange={setRepPage}
                      onPageSizeChange={setRepPageSize}
                      itemLabel="records"
                    />
                  </>
                )}
              </div>
            );
          })()}
        </div>
      )}

      {/* Consolidated Daily Bar & Breakdown Analytics */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1.2fr_1fr]">
        <div className="glass-panel rounded-xl p-5">
          <div className="mb-4 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
            Consolidated Daily P&amp;L Performance
          </div>

          {daily.length === 0 ? (
            <div className="flex h-60 items-center justify-center text-xs text-slate-500 dark:text-slate-400">
              No daily P&amp;L records yet. Execute trades in Paper or Live mode to track session-by-session returns.
            </div>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2">
                {daily.map((d) => (
                  <div
                    key={d.date}
                    className={`rounded-md border px-2.5 py-1.5 font-mono text-xs tabular-nums ${
                      d.pnl >= 0
                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:border-emerald-400/25 dark:bg-emerald-400/10 dark:text-emerald-300'
                        : 'border-rose-500/30 bg-rose-500/10 text-rose-700 dark:border-rose-400/25 dark:bg-rose-400/10 dark:text-rose-300'
                    }`}
                  >
                    <div className="text-[10px] text-slate-500 dark:text-slate-400">{d.date}</div>
                    <div className="font-semibold">{formatSignedINR(d.pnl)}</div>
                  </div>
                ))}
              </div>

              <svg viewBox="0 0 640 220" className="w-full">
                <line
                  x1={40}
                  x2={620}
                  y1={110}
                  y2={110}
                  stroke={isLight ? 'rgba(100, 116, 139, 0.22)' : 'rgba(148, 163, 184, 0.2)'}
                  strokeWidth={1}
                />
                {daily.map((d, i) => {
                  const slot = 560 / Math.max(1, daily.length);
                  const barW = Math.min(34, Math.max(8, slot * 0.65));
                  const barH = (Math.abs(d.pnl) / maxDailyAbs) * 90;
                  const x = 50 + i * slot;
                  const y = d.pnl >= 0 ? 110 - barH : 110;
                  return (
                    <g key={d.date}>
                      <rect
                        x={x}
                        y={y}
                        width={barW}
                        height={Math.max(3, barH)}
                        fill={d.pnl >= 0 ? (isLight ? '#16A34A' : '#22C55E') : (isLight ? '#DC2626' : '#EF4444')}
                        rx={3}
                      />
                      <text
                        x={x + barW / 2}
                        y={210}
                        textAnchor="middle"
                        fill={isLight ? '#475569' : '#A7A3B8'}
                        fontSize="9"
                        fontFamily="JetBrains Mono, monospace"
                      >
                        {d.date.slice(5)}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>
          )}
        </div>

        {/* Right Breakdown Column */}
        <div className="space-y-4">
          <div className="glass-panel rounded-xl p-5">
            <div className="mb-3 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Net Contribution by Strategy
            </div>
            <div className="space-y-3">
              {data?.by_strategy.map((st) => {
                const widthPct = Math.max(4, Math.round((Math.abs(st.pnl) / maxStratAbs) * 100));
                return (
                  <button
                    key={st.slug}
                    type="button"
                    onClick={() => setSelectedSlug(st.slug)}
                    className="block w-full text-left group"
                  >
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium text-slate-800 group-hover:text-violet-600 transition-colors dark:text-slate-200 dark:group-hover:text-violet-300">
                        {st.name}{' '}
                        <span className="font-mono text-[11px] text-violet-600 dark:text-violet-300/90">· {st.index_symbol}</span>
                      </span>
                      <span
                        className={`font-mono font-semibold tabular-nums ${
                          st.pnl > 0 ? 'text-emerald-600 dark:text-emerald-300' : st.pnl < 0 ? 'text-rose-600 dark:text-rose-400' : 'text-slate-500 dark:text-slate-400'
                        }`}
                      >
                        {formatSignedINR(st.pnl)}
                      </span>
                    </div>
                    <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-violet-100 dark:bg-[#141022]">
                      <div
                        className={`h-full rounded-full ${st.pnl >= 0 ? 'bg-emerald-500 dark:bg-emerald-400' : 'bg-rose-500 dark:bg-rose-400'}`}
                        style={{ width: `${st.pnl === 0 ? 0 : widthPct}%` }}
                      />
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">NIFTY</div>
              <div
                className={`mt-1.5 font-mono text-lg font-bold tabular-nums ${
                  (data?.by_index.NIFTY || 0) > 0
                    ? 'text-emerald-600 dark:text-emerald-300'
                    : (data?.by_index.NIFTY || 0) < 0
                    ? 'text-rose-600 dark:text-rose-400'
                    : 'text-slate-900 dark:text-white'
                }`}
              >
                {formatSignedINR(data?.by_index.NIFTY || 0)}
              </div>
            </div>
            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">SENSEX</div>
              <div
                className={`mt-1.5 font-mono text-lg font-bold tabular-nums ${
                  (data?.by_index.SENSEX || 0) > 0
                    ? 'text-emerald-600 dark:text-emerald-300'
                    : (data?.by_index.SENSEX || 0) < 0
                    ? 'text-rose-600 dark:text-rose-400'
                    : 'text-slate-900 dark:text-white'
                }`}
              >
                {formatSignedINR(data?.by_index.SENSEX || 0)}
              </div>
            </div>
            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Calls (CE)</div>
              <div
                className={`mt-1.5 font-mono text-lg font-bold tabular-nums ${
                  (data?.by_type.CE || 0) > 0
                    ? 'text-emerald-600 dark:text-emerald-300'
                    : (data?.by_type.CE || 0) < 0
                    ? 'text-rose-600 dark:text-rose-400'
                    : 'text-slate-900 dark:text-white'
                }`}
              >
                {formatSignedINR(data?.by_type.CE || 0)}
              </div>
            </div>
            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Puts (PE)</div>
              <div
                className={`mt-1.5 font-mono text-lg font-bold tabular-nums ${
                  (data?.by_type.PE || 0) > 0
                    ? 'text-emerald-600 dark:text-emerald-300'
                    : (data?.by_type.PE || 0) < 0
                    ? 'text-rose-600 dark:text-rose-400'
                    : 'text-slate-900 dark:text-white'
                }`}
              >
                {formatSignedINR(data?.by_type.PE || 0)}
              </div>
            </div>
          </div>

          <div className="glass-panel rounded-xl p-5">
            <div className="mb-3 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Charges · Statutory Ledger
            </div>
            <div className="space-y-2 font-mono text-xs tabular-nums">
              <div className="flex justify-between text-slate-800 dark:text-slate-200">
                <span className="font-sans text-slate-500 dark:text-slate-400">Brokerage</span>
                <span>{formatINR(data?.charges_breakdown.brokerage || 0, true)}</span>
              </div>
              <div className="flex justify-between text-slate-800 dark:text-slate-200">
                <span className="font-sans text-slate-500 dark:text-slate-400">STT (sell side)</span>
                <span>{formatINR(data?.charges_breakdown.stt || 0, true)}</span>
              </div>
              <div className="flex justify-between text-slate-800 dark:text-slate-200">
                <span className="font-sans text-slate-500 dark:text-slate-400">Exchange txn</span>
                <span>{formatINR(data?.charges_breakdown.exchange_txn || 0, true)}</span>
              </div>
              <div className="flex justify-between text-slate-800 dark:text-slate-200">
                <span className="font-sans text-slate-500 dark:text-slate-400">GST 18%</span>
                <span>{formatINR(data?.charges_breakdown.gst || 0, true)}</span>
              </div>
              <div className="flex justify-between text-slate-800 dark:text-slate-200">
                <span className="font-sans text-slate-500 dark:text-slate-400">SEBI + stamp</span>
                <span>{formatINR(data?.charges_breakdown.sebi_stamp || 0, true)}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
