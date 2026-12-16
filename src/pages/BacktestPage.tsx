import React, { useEffect, useRef, useState } from 'react';
import { Play, Download, FileText, ChevronDown, ChevronUp, BarChart3, X } from 'lucide-react';
import { apiRequest } from '../api/client';
import { BacktestResult, StrategyRecord } from '../types/trading';
import { formatINR, formatSignedINR } from '../utils/formatting';
import {
  exportBacktestReportPdf,
  exportOrb30mComparisonPdf,
  ORB30M_COMPARISON_DATA,
} from '../utils/pdfReport';
import {
  formatStrikeLabel,
  formatTrailShort,
  getItmDepth,
  getPlaybookRLabel,
  getPlaybookTrailBadge,
  getStrikeAnchor,
  getStrategyDisplayMeta,
  isPlaybook5mSlug,
  ItmDepth,
  withItmDepth,
} from '../utils/strategyMeta';
import { paginateItems } from '../utils/pnlCalendar';
import { EquityCurveChart } from '../components/EquityCurveChart';
import { CandlestickChart } from '../components/CandlestickChart';
import { PaginationControls } from '../components/PaginationControls';

interface BacktestPageProps {
  strategies: StrategyRecord[];
  initialSlug?: string;
}

export const BacktestPage: React.FC<BacktestPageProps> = ({ strategies, initialSlug }) => {
  const [selectedSlug, setSelectedSlug] = useState(initialSlug || strategies[0]?.slug || 'orb_breakout');
  const [period, setPeriod] = useState<'1M' | '3M' | '6M' | '1Y'>('1M');
  const [itmDepth, setItmDepth] = useState<ItmDepth>(1);
  const [timeframe, setTimeframe] = useState<string>('5m');
  const [targetPts, setTargetPts] = useState(20);
  const [slPts, setSlPts] = useState(10);
  const [trailTriggerPts, setTrailTriggerPts] = useState(0);
  const [trailDistPts, setTrailDistPts] = useState(0);
  const [lots, setLots] = useState(1);
  const [slipPts, setSlipPts] = useState(0.5);
  const [brokerage, setBrokerage] = useState(20);

  const [result, setResult] = useState<BacktestResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState('');
  const [showRules, setShowRules] = useState(false);
  const [showOrbComparison, setShowOrbComparison] = useState(false);
  const [btPage, setBtPage] = useState(1);
  const [btPageSize, setBtPageSize] = useState(10);
  const requestSeqRef = useRef(0);

  const activeStrategy = strategies.find((s) => s.slug === selectedSlug) || strategies[0];
  const meta = getStrategyDisplayMeta(
    activeStrategy
      ? {
          ...activeStrategy,
          target_pts: targetPts,
          sl_pts: slPts,
          trail_trigger_pts: trailTriggerPts,
          trail_dist_pts: trailDistPts,
        }
      : null,
    selectedSlug
  );
  const {
    isOrb30m,
    isOrb1hr,
    isSpotOrb30m,
    isAdxFiltered,
    isPlaybook5m,
    trailingSlLabel,
    playbookRuleLabel,
    playbookBacktestDesc,
  } = meta;

  useEffect(() => {
    if (initialSlug) {
      setSelectedSlug(initialSlug);
    }
  }, [initialSlug]);

  useEffect(() => {
    if (activeStrategy) {
      const pbMode = isPlaybook5mSlug(activeStrategy.slug);
      setTargetPts(activeStrategy.target_pts ?? (pbMode ? 0 : 20));
      setSlPts(activeStrategy.sl_pts ?? (pbMode ? 0 : 10));
      setTrailTriggerPts(activeStrategy.trail_trigger_pts ?? 0);
      setTrailDistPts(activeStrategy.trail_dist_pts ?? 0);
      setLots(activeStrategy.lots || 1);
      setItmDepth(getItmDepth(activeStrategy.strike_mode));
      setTimeframe(activeStrategy.timeframe || '5m');
    }
  }, [selectedSlug, activeStrategy?.updated_at]);

  const executeBacktest = async (
    overrideTarget?: number,
    overrideSl?: number,
    overrideLots?: number,
    overrideItm?: ItmDepth,
    overridePeriod?: '1M' | '3M' | '6M' | '1Y',
    overrideTimeframe?: string,
    overrideTrailTrigger?: number,
    overrideTrailDist?: number
  ) => {
    const reqSeq = ++requestSeqRef.current;
    setRunning(true);
    setError('');
    const tPts = overrideTarget ?? targetPts;
    const sPts = overrideSl ?? slPts;
    const trTrig = overrideTrailTrigger ?? trailTriggerPts;
    const trDist = overrideTrailDist ?? trailDistPts;
    const lts = overrideLots ?? lots;
    const depth = overrideItm ?? itmDepth;
    const activePeriod = overridePeriod ?? period;
    const activeTf = overrideTimeframe ?? timeframe;
    try {
      const res = await apiRequest<BacktestResult>('/api/backtest', {
        method: 'POST',
        body: JSON.stringify({
          strategy_slug: selectedSlug,
          index_symbol: activeStrategy?.index_symbol || 'NIFTY',
          timeframe: activeTf || '5m',
          strike_mode: withItmDepth(activeStrategy?.strike_mode, selectedSlug, depth),
          period: activePeriod,
          target_pts: tPts,
          sl_pts: sPts,
          trail_trigger_pts: trTrig,
          trail_dist_pts: trDist,
          lots: lts,
          slippage_pts: slipPts,
          brokerage_per_order: brokerage,
          max_trades_per_day: Math.min(2, activeStrategy?.max_trades_per_day ?? 2),
          no_trade_start: activeStrategy?.no_trade_start ?? '11:00',
          no_trade_end: activeStrategy?.no_trade_end ?? '12:30',
          force_exit_time: activeStrategy?.force_exit_time || '15:10',
          max_daily_loss: activeStrategy?.max_daily_loss ?? 1000,
          apply_on: activeStrategy?.apply_on || 'BOTH',
        }),
      });
      if (reqSeq === requestSeqRef.current) {
        setResult(res);
        setBtPage(1);
      }
    } catch (err) {
      if (reqSeq === requestSeqRef.current) {
        setError(err instanceof Error ? err.message : 'Backtest execution failed');
      }
    } finally {
      if (reqSeq === requestSeqRef.current) {
        setRunning(false);
      }
    }
  };

  useEffect(() => {
    setResult(null);
    const pbMode = isPlaybook5mSlug(selectedSlug);
    const initialItm = getItmDepth(activeStrategy?.strike_mode);
    const initialTf = activeStrategy?.timeframe || '5m';
    const initialTrig = activeStrategy?.trail_trigger_pts ?? 0;
    const initialDist = activeStrategy?.trail_dist_pts ?? 0;
    executeBacktest(
      activeStrategy?.target_pts ?? (pbMode ? 0 : 20),
      activeStrategy?.sl_pts ?? (pbMode ? 0 : 10),
      activeStrategy?.lots || 1,
      initialItm,
      period,
      initialTf,
      initialTrig,
      initialDist
    );
  }, [selectedSlug]);

  const handleExportCsv = () => {
    if (!result) return;
    const header = 'ID,Date,Contract,Entry,EntryTime,Target,SL,Exit,ExitTime,Qty,Reason,GrossPnL,Charges,NetPnL\n';
    const rows = result.trades
      .map(
        (t) =>
          `${t.id},${t.date},${t.contract},${t.entry},${t.entry_time},${t.target},${t.sl},${t.exit},${t.exit_time},${t.qty},${t.reason},${t.gross_pnl},${t.charges},${t.pnl}`
      )
      .join('\n');
    const blob = new Blob([header + rows], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `algodesk_${selectedSlug}_${period}_backtest.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">Backtest</h1>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Active contracts replay real broker option OHLC when Angel One is connected; expired past-week contracts estimate option bars from real historical Spot + India VIX.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isOrb30m && (
            <>
              <button
                type="button"
                onClick={() => setShowOrbComparison(true)}
                className="flex items-center gap-2 rounded-lg border border-violet-500/40 bg-violet-50 px-3.5 py-2 text-xs font-semibold text-violet-700 hover:bg-violet-100 dark:border-violet-400/35 dark:bg-violet-400/12 dark:text-violet-200 dark:hover:bg-violet-400/20 whitespace-nowrap shrink-0"
              >
                <BarChart3 className="h-3.5 w-3.5 text-violet-600 dark:text-violet-300" />
                <span>View SL Comparison</span>
              </button>
              <button
                type="button"
                onClick={() => exportOrb30mComparisonPdf()}
                className="flex items-center gap-2 rounded-lg border border-fuchsia-500/40 bg-fuchsia-50 px-3.5 py-2 text-xs font-semibold text-fuchsia-700 hover:bg-fuchsia-100 dark:border-fuchsia-400/35 dark:bg-fuchsia-400/12 dark:text-fuchsia-200 dark:hover:bg-fuchsia-400/20 whitespace-nowrap shrink-0"
              >
                <Download className="h-3.5 w-3.5 text-fuchsia-600 dark:text-fuchsia-300" />
                <span>SL Comparison PDF</span>
              </button>
            </>
          )}
          <button
            type="button"
            onClick={() =>
              result &&
              exportBacktestReportPdf(result, activeStrategy?.name || selectedSlug, {
                period,
                lots,
                targetPts,
                slPts,
                trailTriggerPts,
                trailDistPts,
                isRenko: false,
                isOrb30m,
                isPlaybook5m,
                filename: activeStrategy?.filename,
                description: activeStrategy?.description,
                applyOn: activeStrategy?.apply_on,
                strikeMode: withItmDepth(activeStrategy?.strike_mode, selectedSlug, itmDepth),
                forceExitTime: activeStrategy?.force_exit_time,
                maxTradesPerDay: activeStrategy?.max_trades_per_day,
                noTradeStart: activeStrategy?.no_trade_start,
                noTradeEnd: activeStrategy?.no_trade_end,
                maxDailyLoss: activeStrategy?.max_daily_loss,
              })
            }
            disabled={!result}
            className="flex items-center gap-2 rounded-lg border border-violet-500/40 bg-violet-50 px-3.5 py-2 text-xs font-semibold text-violet-700 hover:bg-violet-100 dark:border-violet-400/35 dark:bg-violet-400/12 dark:text-violet-200 dark:hover:bg-violet-400/20 disabled:opacity-40 whitespace-nowrap shrink-0"
          >
            <FileText className="h-3.5 w-3.5 text-violet-600 dark:text-violet-300" />
            <span>Export PDF</span>
          </button>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={!result || result.trades.length === 0}
            className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white/85 px-3.5 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white disabled:opacity-40 whitespace-nowrap shrink-0"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Export CSV</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/35 bg-rose-50 px-4 py-2.5 text-xs text-rose-700 dark:border-rose-400/30 dark:bg-rose-400/10 dark:text-rose-300">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[290px_1fr]">
        {/* Left Control Panel */}
        <div className="glass-panel h-fit space-y-4 rounded-xl p-4">
          <div>
            <label htmlFor="bt-strategy" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Strategy
            </label>
            <select
              id="bt-strategy"
              value={selectedSlug}
              onChange={(e) => setSelectedSlug(e.target.value)}
              className="glass-input w-full rounded-lg px-3 py-2 text-xs font-medium text-slate-900 dark:text-white"
            >
              {strategies.map((s) => (
                <option key={s.slug} value={s.slug} className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">
                  {s.name}
                </option>
              ))}
            </select>
            {activeStrategy && (
              <div className="mt-2 flex items-center gap-2 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                <span className="font-semibold text-violet-600 dark:text-violet-300">{activeStrategy.index_symbol}</span>
                <span>·</span>
                <span>{activeStrategy.filename}</span>
              </div>
            )}
          </div>

          <div>
            <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Period</div>
            <div className="grid grid-cols-4 gap-1 rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-1">
              {(['1M', '3M', '6M', '1Y'] as const).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => {
                    setPeriod(p);
                    void executeBacktest(targetPts, slPts, lots, itmDepth, p, timeframe);
                  }}
                  className={`rounded-md py-1.5 font-mono text-xs font-semibold transition-colors ${
                    period === p
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          <div>
            <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Strike Depth</div>
            <div className="grid grid-cols-4 gap-1 rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-1">
              {([0, 1, 2, 3] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => {
                    setItmDepth(d);
                    void executeBacktest(targetPts, slPts, lots, d, period, timeframe);
                  }}
                  className={`rounded-md py-1.5 font-mono text-xs font-semibold transition-colors ${
                    itmDepth === d
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  {formatStrikeLabel(d)}
                </button>
              ))}
            </div>
          </div>

          <div>
            <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Candle Time</div>
            <div className="grid grid-cols-3 gap-1 rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-1">
              {(['3m', '5m', '15m'] as const).map((tfOpt) => (
                <button
                  key={tfOpt}
                  type="button"
                  onClick={() => {
                    setTimeframe(tfOpt);
                    void executeBacktest(targetPts, slPts, lots, itmDepth, period, tfOpt);
                  }}
                  className={`rounded-md py-1.5 font-mono text-xs font-semibold transition-colors ${
                    timeframe === tfOpt
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  {tfOpt}
                </button>
              ))}
            </div>
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between font-mono text-[11px]">
              <span className="font-sans uppercase tracking-wider text-slate-500 dark:text-slate-400">Target</span>
              <span className="font-semibold text-emerald-600 dark:text-emerald-300">
                {isPlaybook5m && targetPts <= 0 ? `Auto ${getPlaybookRLabel(selectedSlug)}` : `+${targetPts} pts`}
              </span>
            </div>
            <input
              type="range"
              min={isPlaybook5m ? 0 : 6}
              max={60}
              step={1}
              value={targetPts}
              onChange={(e) => setTargetPts(Number(e.target.value))}
              className="w-full accent-violet-500 dark:accent-violet-400"
            />
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between font-mono text-[11px]">
              <span className="font-sans uppercase tracking-wider text-slate-500 dark:text-slate-400">
                {isOrb30m ? 'Max Stop-Loss Cap' : 'Stop-Loss'}
              </span>
              <span className="font-semibold text-rose-600 dark:text-rose-400">
                {isPlaybook5m && slPts <= 0
                  ? `Swing Low + ${getPlaybookTrailBadge(selectedSlug)}`
                  : isOrb30m
                  ? `Low or -${slPts > 0 ? slPts : 10} pts`
                  : `-${slPts} pts`}
              </span>
            </div>
            <input
              type="range"
              min={isPlaybook5m ? 0 : 4}
              max={40}
              step={1}
              value={isOrb30m && slPts <= 0 ? 10 : slPts}
              onChange={(e) => setSlPts(Number(e.target.value))}
              className="w-full accent-violet-500 dark:accent-violet-400"
            />
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor="bt-trail-trig" className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
                {isPlaybook5m ? 'Trail +Pts (0=R)' : 'Trail +Pts (0=Off)'}
              </label>
              <input
                id="bt-trail-trig"
                type="number"
                min={0}
                max={500}
                step="0.5"
                value={trailTriggerPts}
                onChange={(e) => setTrailTriggerPts(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-violet-600 dark:text-violet-300"
              />
            </div>
            <div>
              <label htmlFor="bt-trail-dist" className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Trail Peak-N (0=BE+2)
              </label>
              <input
                id="bt-trail-dist"
                type="number"
                min={0}
                max={500}
                step="0.5"
                value={trailDistPts}
                onChange={(e) => setTrailDistPts(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-violet-600 dark:text-violet-300"
              />
            </div>
          </div>

          {activeStrategy && (
            <div className="rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/70 p-2.5">
              <button
                type="button"
                onClick={() => setShowRules((v) => !v)}
                aria-expanded={showRules}
                className="flex w-full items-center justify-between text-[11px] font-medium text-slate-700 hover:text-violet-600 dark:text-slate-300 dark:hover:text-violet-300 transition-colors"
              >
                <span>
                  {isPlaybook5m
                    ? `${targetPts > 0 ? `TGT +${targetPts}` : getPlaybookRLabel(selectedSlug)} / ${slPts > 0 ? `SL -${slPts}` : 'Swing'} · ${
                        formatTrailShort({
                          slug: selectedSlug,
                          target_pts: targetPts,
                          trail_trigger_pts: trailTriggerPts,
                          trail_dist_pts: trailDistPts,
                        }) || getPlaybookTrailBadge(selectedSlug)
                      }`
                    : isOrb30m
                    ? `TGT +${targetPts} / Low|-${slPts > 0 ? slPts : 10}${trailTriggerPts > 0 ? ` · Trail +${trailTriggerPts}` : ' · Trail Off'}`
                    : trailingSlLabel
                    ? `TGT +${targetPts} / SL -${slPts} · ${
                        formatTrailShort({
                          slug: selectedSlug,
                          target_pts: targetPts,
                          trail_trigger_pts: trailTriggerPts,
                          trail_dist_pts: trailDistPts,
                        }) || 'Trail'
                      }`
                    : `TGT +${targetPts} / SL -${slPts} pts`}{' '}
                  · {timeframe || '5m'}
                </span>
                <span className="inline-flex items-center gap-1 text-slate-500 dark:text-slate-400">
                  {showRules ? 'Hide Rules' : 'Rules'}
                  {showRules ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                </span>
              </button>

              {showRules && (
                <div className="mt-2.5 space-y-2 border-t border-violet-500/15 dark:border-violet-300/15 pt-2.5 text-[11px]">
                  {isPlaybook5m && (
                    <div className="rounded border border-violet-500/25 bg-violet-500/10 p-2 text-slate-700 dark:border-violet-400/20 dark:text-slate-300 leading-relaxed">
                      <span className="font-semibold text-violet-700 dark:text-violet-300">{playbookRuleLabel}:</span>{' '}
                      {playbookBacktestDesc}
                    </div>
                  )}
                  {isOrb30m && (
                    <div className="rounded border border-violet-500/25 bg-violet-500/10 p-2 text-slate-700 dark:border-violet-400/20 dark:text-slate-300 leading-relaxed">
                      <span className="font-semibold text-violet-700 dark:text-violet-300">
                        ORB_30M{isAdxFiltered ? ' + ADX' : ''} + Clean-Body + Trailing SL:
                      </span>{' '}
                      Marks 1st 30m high (09:15–09:45). On green {timeframe || '5m'} close above (&gt;= 09:45) with small wick (total wick &le; body)
                      {isAdxFiltered ? ', ADX(4,14) ≥ 20 (Preferred ≥ 25), +DI > -DI & Vol ≥ 1.2x SMA(20)' : ''}, enters next open with initial SL at{' '}
                      breakout candle low or -{slPts > 0 ? slPts : 10} pts (whichever is lower), +{targetPts} pts Target, and{' '}
                      {trailTriggerPts > 0
                        ? `Trailing SL (+${trailTriggerPts} pts gain locks ${trailDistPts > 0 ? `max(Entry+2, Peak-${trailDistPts})` : 'Entry+2 BE'})`
                        : 'Trailing SL Disabled'}.
                    </div>
                  )}
                  {isSpotOrb30m && (
                    <div className="rounded border border-violet-500/25 bg-violet-500/10 p-2 text-slate-700 dark:border-violet-400/20 dark:text-slate-300 leading-relaxed">
                      <span className="font-semibold text-violet-700 dark:text-violet-300">
                        Spot 30M ORB{isAdxFiltered ? ' + ADX' : ''} + Trailing SL:
                      </span>{' '}
                      Marks Spot 1st 30m High &amp; Low (09:15–09:45). Green {timeframe || '5m'} Spot close &gt; High buys ITM1 CE; Red {timeframe || '5m'} Spot close &lt; Low buys ITM1 PE
                      {isAdxFiltered ? ' when option ADX(4,14) ≥ 20 (Preferred ≥ 25), +DI > -DI & Vol ≥ 1.2x SMA(20)' : ''}.
                      Option chart uses -{slPts > 0 ? slPts : 10} pts SL, +{targetPts > 0 ? targetPts : 24} pts Target, and{' '}
                      {trailTriggerPts > 0
                        ? `Trailing SL (+${trailTriggerPts} pts gain locks ${trailDistPts > 0 ? `max(Entry+2, Peak-${trailDistPts})` : 'Entry+2 BE'})`
                        : 'Trailing SL Disabled'}.
                    </div>
                  )}
                  {isOrb1hr && (
                    <div className="rounded border border-violet-500/25 bg-violet-500/10 p-2 text-slate-700 dark:border-violet-400/20 dark:text-slate-300 leading-relaxed">
                      <span className="font-semibold text-violet-700 dark:text-violet-300">
                        ORB_1HR (Option 1HR High + ≥50% Body Breakout):
                      </span>{' '}
                      Marks 1st 1-hour High (09:15–10:15) directly on ITM1 CE &amp; PE option charts. On completed {timeframe || '5m'} green candle (≥ 10:15) with ≥ 50% of body breaking &amp; closing above 1hr High, enters next open with -{slPts > 0 ? slPts : 10} pts SL, +{targetPts > 0 ? targetPts : 24} pts Target, and{' '}
                      {trailTriggerPts > 0
                        ? `Trailing SL (+${trailTriggerPts} pts gain locks ${trailDistPts > 0 ? `max(Entry+2, Peak-${trailDistPts})` : 'Entry+2 BE'})`
                        : 'Trailing SL Disabled'}.
                    </div>
                  )}
                  {activeStrategy.description && !isPlaybook5m && !isOrb30m && !isSpotOrb30m && !isOrb1hr && (
                    <div className="rounded border border-violet-500/25 bg-violet-500/10 p-2 text-slate-700 dark:border-violet-400/20 dark:text-slate-300 leading-relaxed">
                      {activeStrategy.description}
                    </div>
                  )}
                  <div className="font-mono text-slate-500 dark:text-slate-400 space-y-1">
                    <div>
                      Chart:{' '}
                      <span className="text-slate-800 dark:text-slate-200">
                        {activeStrategy.apply_on === 'BOTH' ? 'Both CE & PE' : activeStrategy.apply_on || 'Both CE & PE'} ·{' '}
                        {timeframe || '5m'} {formatStrikeLabel(itmDepth)} (
                        {getStrikeAnchor(activeStrategy.strike_mode, selectedSlug)})
                      </span>
                    </div>
                    <div>
                      Risk:{' '}
                      <span className="text-slate-800 dark:text-slate-200">
                        Max {Math.min(2, activeStrategy.max_trades_per_day ?? 2)}/day · ₹{activeStrategy.max_daily_loss ?? 1000} cap
                      </span>
                    </div>
                    <div>
                      Window:{' '}
                      <span className="text-slate-800 dark:text-slate-200">
                        {activeStrategy.no_trade_start && activeStrategy.no_trade_end
                          ? `NTZ ${activeStrategy.no_trade_start}–${activeStrategy.no_trade_end}`
                          : 'NTZ Off'}{' '}
                        · Exit {activeStrategy.force_exit_time || '15:10'}
                      </span>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="grid grid-cols-3 gap-2">
            <div>
              <label className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Lots</label>
              <input
                type="number"
                min={1}
                max={50}
                value={lots}
                onChange={(e) => setLots(Math.max(1, Number(e.target.value) || 1))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Slip Pts</label>
              <input
                type="number"
                step="0.1"
                min={0}
                value={slipPts}
                onChange={(e) => setSlipPts(Math.max(0, Number(e.target.value) || 0))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400">₹/Order</label>
              <input
                type="number"
                min={0}
                value={brokerage}
                onChange={(e) => setBrokerage(Math.max(0, Number(e.target.value) || 0))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
              />
            </div>
          </div>

          <button
            type="button"
            onClick={() => executeBacktest(targetPts, slPts, lots, itmDepth, period, timeframe)}
            disabled={running}
            className="mint-gloss-btn flex w-full items-center justify-center gap-2 rounded-lg py-2.5 text-xs font-semibold disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5 fill-current" />
            <span>{running ? 'Running Backtest…' : 'Run backtest'}</span>
          </button>
        </div>

        {/* Right Analytics Panel */}
        <div className="min-w-0 space-y-5">
          {/* 4 KPI Cards */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Net P&amp;L</div>
              <div
                className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
                  (result?.net_pnl || 0) >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                }`}
              >
                {result ? formatSignedINR(result.net_pnl) : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                {result ? `Gross ${formatSignedINR(result.gross_pnl)} · Chg ${formatINR(result.total_charges)}` : 'Calculating…'}
              </div>
            </div>

            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Win Rate</div>
              <div className="mt-2 font-mono text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
                {result ? `${result.win_rate.toFixed(1)}%` : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                {result ? `${result.total_trades} trades · ${result.sessions_count} sessions` : '—'}
              </div>
            </div>

            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Profit Factor</div>
              <div className="mt-2 font-mono text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
                {result ? result.profit_factor.toFixed(2) : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                {result ? `Sharpe ${result.sharpe.toFixed(2)} · ${result.wins}W/${result.losses}L` : '—'}
              </div>
            </div>

            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">Max Drawdown</div>
              <div className="mt-2 font-mono text-2xl font-bold text-rose-600 dark:text-rose-400 tabular-nums">
                {result ? formatSignedINR(result.max_drawdown) : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                {result ? (
                  <>
                    <span className="whitespace-nowrap">Best {formatSignedINR(result.best_trade)}</span>
                    {' · '}
                    <span className="whitespace-nowrap">Worst {formatSignedINR(result.worst_trade)}</span>
                  </>
                ) : (
                  '—'
                )}
              </div>
            </div>
          </div>

          {/* Equity Curve & Drawdown */}
          <div className="glass-panel rounded-xl p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 font-mono text-xs uppercase tracking-wider text-slate-500 dark:text-slate-400">
              <span>
                Equity Curve &amp; Drawdown · {activeStrategy?.name} · {result?.period || period} ·{' '}
                <span className="font-semibold text-violet-600 dark:text-violet-300">{result?.timeframe || timeframe || '5m'}</span>
              </span>
              <span>
                {result?.coverage_start && result?.coverage_end
                  ? `${result.coverage_start} → ${result.coverage_end} · Real Historical NSE/BSE Feed`
                  : 'Real Historical NSE/BSE Feed'}
              </span>
            </div>
            {result?.coverage_note && (
              <div className="mb-3 rounded-lg border border-amber-500/35 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200">
                {result.coverage_note}
              </div>
            )}
            {result && (result.bs_estimated_sessions || 0) > 0 && (
              <div className="mb-3 rounded-lg border border-slate-300/70 bg-slate-50 px-3 py-2 text-[11px] text-slate-600 dark:border-violet-300/15 dark:bg-violet-400/5 dark:text-slate-300">
                Option candle coverage: <span className="font-mono font-semibold text-emerald-600 dark:text-emerald-300">{result.real_option_sessions ?? 0} real broker option</span> ·{' '}
                <span className="font-mono font-semibold text-amber-600 dark:text-amber-300">{result.bs_estimated_sessions ?? 0} BS spot-estimated</span> sessions.
                {' '}Expired weekly contracts are unavailable via broker APIs and are approximated via Black-Scholes (without intraday IV crush); live &amp; paper auto-trading always reads real Angel One option candles.
              </div>
            )}
            <EquityCurveChart
              points={result?.equity_curve || []}
              height={240}
              showDrawdown={true}
            />
          </div>

          {/* Monthly Returns */}
          {result && result.monthly_returns.length > 0 && (
            <div className="glass-panel rounded-xl p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Monthly Returns ({result.timeframe || timeframe || '5m'} bars)
                </span>
                {result.coverage_start && result.coverage_end && (
                  <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400">
                    Window {result.coverage_start} to {result.coverage_end}
                  </span>
                )}
              </div>
              <div className="flex flex-wrap gap-2.5 font-mono tabular-nums">
                {result.monthly_returns.map((m) => (
                  <div
                    key={m.month}
                    className={`rounded-lg border px-3.5 py-2.5 ${
                      m.pnl >= 0
                        ? 'border-emerald-500/30 bg-emerald-500/10 dark:border-emerald-400/25'
                        : 'border-rose-500/30 bg-rose-500/10 dark:border-rose-400/25 dark:bg-rose-400/10'
                    }`}
                  >
                    <div className="flex items-center gap-1.5 text-[10px] text-slate-500 dark:text-slate-400">
                      <span>{m.month}</span>
                      {m.is_partial && (
                        <span className="text-amber-600 dark:text-amber-300">(partial)</span>
                      )}
                    </div>
                    <div
                      className={`mt-0.5 text-sm font-semibold ${
                        m.pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                      }`}
                    >
                      {formatSignedINR(m.pnl)}
                    </div>
                    {(m.sessions !== undefined || m.trades !== undefined) && (
                      <div className="mt-0.5 text-[10px] text-slate-500 dark:text-slate-400">
                        {m.sessions ?? 0}d · {m.trades ?? 0}T
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Trade Replay Chart */}
          {result && result.replay_candles.length > 0 && (
            <div className="glass-panel rounded-xl p-4">
              <div className="mb-3 flex items-center justify-between">
                <span className="text-sm font-semibold text-slate-900 dark:text-white">Latest Session Option Replay</span>
                <span className="font-mono text-xs text-slate-500 dark:text-slate-400">{result.replay_date}</span>
              </div>
              <CandlestickChart
                contractSymbol={result.replay_contract}
                candles={result.replay_candles}
                positions={result.trades
                  .filter((t) => t.date === result.replay_date && t.contract === result.replay_contract)
                  .map((t) => ({
                    id: t.id,
                    strategy_slug: result.strategy_slug,
                    broker_code: 'paper',
                    mode: 'PAPER' as const,
                    contract_symbol: t.contract,
                    index_symbol: result.index_symbol,
                    strike: 0,
                    option_type: t.contract.endsWith('PE') ? ('PE' as const) : ('CE' as const),
                    side: 'BUY' as const,
                    qty: t.qty,
                    entry_price: t.entry,
                    target_price: t.target,
                    sl_price: t.sl,
                    ltp: t.exit,
                    entry_time: t.entry_time,
                    status: 'CLOSED' as const,
                    exit_price: t.exit,
                    exit_time: t.exit_time,
                    exit_reason: t.reason,
                    realized_pnl: t.pnl,
                    charges: t.charges,
                    session_date: t.date,
                    pnl: t.pnl,
                  }))}
                plannedBracket={
                  targetPts > 0 && slPts > 0
                    ? { targetPts, slPts, label: 'Replay' }
                    : undefined
                }
                indicators={result.replay_indicators}
                strategySlug={selectedSlug}
                height={300}
                defaultVisible={48}
              />
            </div>
          )}

          {/* Simulated Trades Table */}
          {result && result.trades.length > 0 && (() => {
            const pagedBt = paginateItems(result.trades, btPage, btPageSize);
            return (
              <div className="glass-panel rounded-xl p-4">
                <div className="mb-3 flex items-center justify-between">
                  <div className="text-sm font-semibold text-slate-900 dark:text-white">
                    Simulated Trades ({result.trades.length})
                  </div>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs font-mono tabular-nums">
                    <thead>
                      <tr className="border-b border-violet-500/15 dark:border-violet-300/15 text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
                        <th className="py-2 pr-3">Date</th>
                        <th className="py-2 pr-3">Contract</th>
                        <th className="py-2 pr-3">Entry</th>
                        <th className="py-2 pr-3">Exit</th>
                        <th className="py-2 pr-3">Reason</th>
                        <th className="py-2 pr-3 text-right">Charges</th>
                        <th className="py-2 text-right">Net P&amp;L</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                      {pagedBt.items.map((t) => (
                        <tr key={t.id} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/5">
                          <td className="py-2 pr-3 text-slate-500 dark:text-slate-400">{t.date}</td>
                          <td className="py-2 pr-3 font-semibold text-emerald-600 dark:text-emerald-300">
                            <div>{t.contract}</div>
                            {t.price_source && (
                              <div className={`text-[10px] font-medium ${t.price_source === 'REAL_OPTION' ? 'text-emerald-600/80 dark:text-emerald-300/80' : 'text-amber-600/90 dark:text-amber-300/80'}`}>
                                {t.price_source === 'REAL_OPTION' ? 'REAL OPT' : 'BS EST'}
                              </div>
                            )}
                          </td>
                          <td className="py-2 pr-3 text-violet-600 dark:text-violet-300">
                            {t.entry.toFixed(2)} <span className="text-slate-500">{t.entry_time}</span>
                          </td>
                          <td className="py-2 pr-3 text-slate-700 dark:text-slate-200">
                            {t.exit.toFixed(2)} <span className="text-slate-500">{t.exit_time}</span>
                          </td>
                          <td className={`py-2 pr-3 ${t.reason === 'TRAIL_SL' || t.reason === 'TARGET' ? 'font-semibold text-emerald-600 dark:text-emerald-300' : 'text-slate-600 dark:text-slate-300'}`}>
                            {t.reason}
                          </td>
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
                  page={pagedBt.page}
                  totalPages={pagedBt.totalPages}
                  pageSize={pagedBt.pageSize}
                  totalItems={pagedBt.totalItems}
                  startDisplay={pagedBt.startDisplay}
                  endDisplay={pagedBt.endDisplay}
                  pageSizeOptions={[10, 20, 50]}
                  onPageChange={setBtPage}
                  onPageSizeChange={(nextSize) => {
                    setBtPageSize(nextSize);
                    setBtPage(1);
                  }}
                  itemLabel="simulated trades"
                />
              </div>
            );
          })()}
        </div>
      </div>

      {showOrbComparison && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-xs"
          role="dialog"
          aria-modal="true"
          aria-label="ORB_30M SL and Trailing SL Comparison"
        >
          <div className="glass-panel max-h-[90vh] w-full max-w-5xl overflow-y-auto rounded-2xl p-5 shadow-2xl">
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-violet-500/15 pb-3 dark:border-violet-300/15">
              <div>
                <h2 className="text-lg font-bold text-slate-900 dark:text-white">
                  ORB_30M: Stop-Loss &amp; Trailing SL Comparison
                </h2>
                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                  NIFTY 50 · 5m Timeframe · 2 Lots (130 Qty) · +30 Pts Target · Max Daily Loss ₹2,600
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => exportOrb30mComparisonPdf()}
                  className="flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-50 px-3 py-1.5 text-xs font-semibold text-violet-700 hover:bg-violet-100 dark:border-violet-400/35 dark:bg-violet-400/12 dark:text-violet-200 dark:hover:bg-violet-400/20"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span>Download PDF</span>
                </button>
                <button
                  type="button"
                  onClick={() => setShowOrbComparison(false)}
                  aria-label="Close comparison dialog"
                  className="rounded-lg border border-slate-300 bg-white/80 p-1.5 text-slate-600 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/70 dark:text-slate-300 dark:hover:text-white"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            <div className="mt-4 rounded-xl border border-emerald-500/35 bg-emerald-500/10 p-3.5 text-xs text-slate-700 dark:text-slate-200">
              <div className="font-bold text-emerald-700 dark:text-emerald-300">
                Recommended Winner: SL 20 pts + Trailing SL @ +26 pts (Peak - 12, min BE+2)
              </div>
              <div className="mt-1 leading-relaxed">
                3M Net P&amp;L: <span className="font-semibold text-emerald-700 dark:text-emerald-300">+₹41,080</span> (58.9% win rate, PF 1.66) · 1M Net P&amp;L:{' '}
                <span className="font-semibold text-emerald-700 dark:text-emerald-300">+₹18,023</span> (63.2% win rate, PF 1.96) · 0 MAX_LOSS_CAP exits.
              </div>
            </div>

            {(['3M', '1M'] as const).map((winKey) => (
              <div key={winKey} className="mt-5">
                <div className="mb-2 text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">
                  {winKey === '3M' ? 'Three-Month Comparison (2026-09-11 to 2026-12-10)' : 'One-Month Comparison (2026-11-11 to 2026-12-10)'}
                </div>
                <div className="overflow-x-auto rounded-xl border border-violet-500/15 dark:border-violet-300/15">
                  <table className="w-full text-left text-xs font-mono tabular-nums">
                    <thead>
                      <tr className="bg-slate-100 text-[11px] uppercase tracking-wider text-slate-600 dark:bg-[#141022]/80 dark:text-slate-300">
                        <th className="px-3 py-2">Setup Variant</th>
                        <th className="px-2 py-2 text-right">Trades</th>
                        <th className="px-2 py-2 text-right">Win %</th>
                        <th className="px-3 py-2 text-right">Net P&amp;L</th>
                        <th className="px-2 py-2 text-right">PF</th>
                        <th className="px-3 py-2 text-right">Max DD</th>
                        <th className="px-2 py-2 text-right">TGT</th>
                        <th className="px-2 py-2 text-right">TRL</th>
                        <th className="px-2 py-2 text-right">SL</th>
                        <th className="px-2 py-2 text-right">CAP</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                      {ORB30M_COMPARISON_DATA[winKey].map((r) => (
                        <tr
                          key={r.label}
                          className={
                            r.winner
                              ? 'bg-emerald-500/12 font-semibold text-emerald-900 dark:bg-emerald-400/15 dark:text-emerald-100'
                              : 'hover:bg-violet-500/5 dark:hover:bg-violet-400/5'
                          }
                        >
                          <td className="px-3 py-2 font-sans">{r.label}</td>
                          <td className="px-2 py-2 text-right">{r.trades}</td>
                          <td className="px-2 py-2 text-right">{r.winRate.toFixed(1)}%</td>
                          <td
                            className={`px-3 py-2 text-right font-semibold ${
                              r.netPnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                            }`}
                          >
                            {formatSignedINR(r.netPnl)}
                          </td>
                          <td className="px-2 py-2 text-right">{r.pf.toFixed(2)}</td>
                          <td className="px-3 py-2 text-right text-rose-600 dark:text-rose-400">{formatINR(r.dd)}</td>
                          <td className="px-2 py-2 text-right">{r.target}</td>
                          <td className="px-2 py-2 text-right">{r.trail}</td>
                          <td className="px-2 py-2 text-right">{r.sl}</td>
                          <td className="px-2 py-2 text-right">{r.cap}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
