import React, { useEffect, useState } from 'react';
import { Play, Download, FileText, ChevronDown, ChevronUp } from 'lucide-react';
import { apiRequest } from '../api/client';
import { BacktestResult, StrategyRecord } from '../types/trading';
import { formatINR, formatSignedINR } from '../utils/formatting';
import { exportBacktestReportPdf } from '../utils/pdfReport';
import { EquityCurveChart } from '../components/EquityCurveChart';
import { CandlestickChart } from '../components/CandlestickChart';

interface BacktestPageProps {
  strategies: StrategyRecord[];
  initialSlug?: string;
}

export const BacktestPage: React.FC<BacktestPageProps> = ({ strategies, initialSlug }) => {
  const [selectedSlug, setSelectedSlug] = useState(initialSlug || strategies[0]?.slug || 'orb_breakout');
  const [period, setPeriod] = useState<'1M' | '3M' | '6M' | '1Y'>('1M');
  const [targetPts, setTargetPts] = useState(20);
  const [slPts, setSlPts] = useState(10);
  const [lots, setLots] = useState(2);
  const [slipPts, setSlipPts] = useState(0.5);
  const [brokerage, setBrokerage] = useState(20);

  const [result, setResult] = useState<BacktestResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState('');
  const [showRules, setShowRules] = useState(false);

  const activeStrategy = strategies.find((s) => s.slug === selectedSlug) || strategies[0];
  const isRenko2 = selectedSlug === 'renko_2_blocks' || selectedSlug === 'renko_2_blocks_15m';
  const isRenko3_10 = selectedSlug === 'renko_3_10_block_size';
  const isRenko2_10 = selectedSlug === 'renko_2_10_block_size';
  const isRenkoAtr5m = selectedSlug === 'renko_atr_5m';
  const isPdcRenkoAtr5m = selectedSlug === 'pdc_renko_atr_5m';
  const isAtrRenko = isRenkoAtr5m || isPdcRenkoAtr5m;
  const isOrb30m = selectedSlug === 'orb_30m';
  const isRenko =
    isRenko2 ||
    isRenko3_10 ||
    isRenko2_10 ||
    isAtrRenko ||
    selectedSlug === 'renko_3_blocks' ||
    selectedSlug === 'renko_3_blocks_15m' ||
    (activeStrategy ? (activeStrategy.target_pts ?? 0) <= 0 && (activeStrategy.sl_pts ?? 0) <= 0 : false);

  useEffect(() => {
    if (initialSlug) {
      setSelectedSlug(initialSlug);
    }
  }, [initialSlug]);

  useEffect(() => {
    if (activeStrategy) {
      setTargetPts(activeStrategy.target_pts ?? 20);
      setSlPts(activeStrategy.sl_pts ?? 10);
      setLots(activeStrategy.lots || 2);
    }
  }, [selectedSlug]);

  const executeBacktest = async (overrideTarget?: number, overrideSl?: number, overrideLots?: number) => {
    setRunning(true);
    setError('');
    const tPts = overrideTarget ?? activeStrategy?.target_pts ?? targetPts;
    const sPts = overrideSl ?? activeStrategy?.sl_pts ?? slPts;
    const lts = overrideLots ?? activeStrategy?.lots ?? lots;
    try {
      const res = await apiRequest<BacktestResult>('/api/backtest', {
        method: 'POST',
        body: JSON.stringify({
          strategy_slug: selectedSlug,
          index_symbol: activeStrategy?.index_symbol || 'NIFTY',
          timeframe: activeStrategy?.timeframe || '5m',
          strike_mode: activeStrategy?.strike_mode || 'ITM1_915',
          period,
          target_pts: tPts,
          sl_pts: sPts,
          lots: lts,
          slippage_pts: slipPts,
          brokerage_per_order: brokerage,
          max_trades_per_day: Math.min(2, activeStrategy?.max_trades_per_day ?? 2),
          no_trade_start: activeStrategy?.no_trade_start || '11:00',
          no_trade_end: activeStrategy?.no_trade_end || '13:00',
          force_exit_time: activeStrategy?.force_exit_time || '15:10',
          max_daily_loss: activeStrategy?.max_daily_loss ?? 2600,
          apply_on: activeStrategy?.apply_on || 'BOTH',
        }),
      });
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Backtest execution failed');
    } finally {
      setRunning(false);
    }
  };

  useEffect(() => {
    executeBacktest(activeStrategy?.target_pts ?? 20, activeStrategy?.sl_pts ?? 10, activeStrategy?.lots || 2);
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
          <h1 className="text-2xl font-bold tracking-tight text-white">Backtest</h1>
          <p className="mt-1 text-xs text-slate-400">
            Replay strategies over real historical NSE/BSE market candles &amp; India VIX option pricing with statutory costs.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() =>
              result &&
              exportBacktestReportPdf(result, activeStrategy?.name || selectedSlug, {
                period,
                lots,
                targetPts,
                slPts,
                isRenko,
                isOrb30m,
              })
            }
            disabled={!result}
            className="flex items-center gap-2 rounded-lg border border-emerald-400/35 bg-emerald-400/12 px-3.5 py-2 text-xs font-semibold text-emerald-200 hover:bg-emerald-400/20 disabled:opacity-40 whitespace-nowrap shrink-0"
          >
            <FileText className="h-3.5 w-3.5 text-emerald-300" />
            <span>Export PDF</span>
          </button>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={!result || result.trades.length === 0}
            className="flex items-center gap-2 rounded-lg border border-slate-400/20 bg-slate-900/50 px-3.5 py-2 text-xs font-medium text-slate-200 hover:border-emerald-400/35 hover:text-white disabled:opacity-40 whitespace-nowrap shrink-0"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Export CSV</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-400/30 bg-rose-400/10 px-4 py-2.5 text-xs text-rose-300">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[290px_1fr]">
        {/* Left Control Panel */}
        <div className="glass-panel h-fit space-y-4 rounded-xl p-4">
          <div>
            <label htmlFor="bt-strategy" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-400">
              Strategy
            </label>
            <select
              id="bt-strategy"
              value={selectedSlug}
              onChange={(e) => setSelectedSlug(e.target.value)}
              className="glass-input w-full rounded-lg px-3 py-2 text-xs font-medium text-white"
            >
              {strategies.map((s) => (
                <option key={s.slug} value={s.slug} className="bg-[#070E20]">
                  {s.name}
                </option>
              ))}
            </select>
            {activeStrategy && (
              <div className="mt-2 flex items-center gap-2 font-mono text-[11px] text-slate-400">
                <span className="text-emerald-300">{activeStrategy.index_symbol}</span>
                <span>·</span>
                <span>{activeStrategy.filename}</span>
              </div>
            )}
          </div>

          <div>
            <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-400">Period</div>
            <div className="grid grid-cols-4 gap-1 rounded-lg border border-slate-400/15 bg-[#050C1B]/75 p-1">
              {(['1M', '3M', '6M', '1Y'] as const).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => setPeriod(p)}
                  className={`rounded-md py-1.5 font-mono text-xs font-semibold transition-colors ${
                    period === p ? 'mint-gloss-btn' : 'text-slate-400 hover:text-white'
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          {!isRenko && (
            <>
              <div>
                <div className="mb-1 flex items-center justify-between font-mono text-[11px]">
                  <span className="font-sans uppercase tracking-wider text-slate-400">Target</span>
                  <span className="font-semibold text-emerald-300">+{targetPts} pts</span>
                </div>
                <input
                  type="range"
                  min={6}
                  max={60}
                  step={1}
                  value={targetPts}
                  onChange={(e) => setTargetPts(Number(e.target.value))}
                  className="w-full accent-emerald-400"
                />
              </div>

              {!isOrb30m || slPts > 0 ? (
                <div>
                  <div className="mb-1 flex items-center justify-between font-mono text-[11px]">
                    <span className="font-sans uppercase tracking-wider text-slate-400">Stop-Loss</span>
                    <span className="font-semibold text-rose-400">-{slPts} pts</span>
                  </div>
                  <input
                    type="range"
                    min={4}
                    max={40}
                    step={1}
                    value={slPts}
                    onChange={(e) => setSlPts(Number(e.target.value))}
                    className="w-full accent-emerald-400"
                  />
                </div>
              ) : (
                <div className="flex items-center justify-between rounded-lg border border-slate-400/15 bg-[#050C1B]/65 px-2.5 py-2 font-mono text-[11px]">
                  <span className="font-sans uppercase tracking-wider text-slate-400">Stop-Loss</span>
                  <span className="font-semibold text-rose-400">Breakout Candle Low</span>
                </div>
              )}
            </>
          )}

          {activeStrategy && (
            <div className="rounded-lg border border-slate-400/12 bg-[#050C1B]/65 p-2.5">
              <button
                type="button"
                onClick={() => setShowRules((v) => !v)}
                aria-expanded={showRules}
                className="flex w-full items-center justify-between text-[11px] font-medium text-slate-300 hover:text-emerald-300 transition-colors"
              >
                <span>
                  {isRenko
                    ? isAtrRenko
                      ? 'Renko Red Close · ATR14'
                      : 'Renko Red Close · 10pt'
                    : isOrb30m && slPts <= 0
                    ? `TGT +${targetPts} / SL Breakout Low`
                    : `TGT +${targetPts} / SL -${slPts} pts`}{' '}
                  · {activeStrategy.timeframe || '5m'}
                </span>
                <span className="inline-flex items-center gap-1 text-slate-400">
                  {showRules ? 'Hide Rules' : 'Rules'}
                  {showRules ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                </span>
              </button>

              {showRules && (
                <div className="mt-2.5 space-y-2 border-t border-slate-400/12 pt-2.5 text-[11px]">
                  {isRenko && (
                    <div className="rounded border border-emerald-400/20 bg-emerald-400/10 p-2 text-slate-300 leading-relaxed">
                      <span className="font-semibold text-emerald-300">Dynamic Exit:</span>{' '}
                      {isAtrRenko ? 'ATR(14)' : '10-pt'} option blocks ·{' '}
                      {isRenkoAtr5m
                        ? 'After 3 continuous green blocks, enter on 4th green block'
                        : isPdcRenkoAtr5m
                        ? 'If previous day candle closes red & current day 1st block is green, buy 2nd green block'
                        : isRenko3_10
                        ? 'After 3 continuous green blocks, enter on 4th green block'
                        : isRenko2_10
                        ? 'After 2 continuous green blocks, enter on 3rd green block'
                        : isRenko2
                        ? 'Once green block comes, enter 2nd green block'
                        : 'Buy 4th block after 3 continuous green blocks'}{' '}
                      · Exit Target &amp; SL on 1st Red block close.
                    </div>
                  )}
                  {isOrb30m && (
                    <div className="rounded border border-emerald-400/20 bg-emerald-400/10 p-2 text-slate-300 leading-relaxed">
                      <span className="font-semibold text-emerald-300">ORB_30M Rules:</span>{' '}
                      Marks 1st 30-min candle high (09:15–09:45). When a 5m option candle (&gt;= 09:45) breaks and closes above the 30m high line, enters at next candle open with SL at breakout candle low and +{targetPts} pts Target.
                    </div>
                  )}
                  <div className="font-mono text-slate-400 space-y-1">
                    <div>
                      Chart:{' '}
                      <span className="text-slate-200">
                        {activeStrategy.apply_on === 'BOTH' ? 'Both CE & PE' : activeStrategy.apply_on || 'Both CE & PE'} ·{' '}
                        {activeStrategy.timeframe || '5m'} ITM1 (
                        {activeStrategy.strike_mode === 'ITM1_930' || selectedSlug === 'nifty_breakout_bot' ? '09:30' : '09:15'})
                      </span>
                    </div>
                    <div>
                      Risk:{' '}
                      <span className="text-slate-200">
                        Max {Math.min(2, activeStrategy.max_trades_per_day ?? 2)}/day (1st TGT stops) · ₹{activeStrategy.max_daily_loss ?? 2600} cap
                      </span>
                    </div>
                    <div>
                      Window:{' '}
                      <span className="text-slate-200">
                        NTZ {activeStrategy.no_trade_start || '11:00'}–{activeStrategy.no_trade_end || '13:00'} · Exit {activeStrategy.force_exit_time || '15:10'}
                      </span>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="grid grid-cols-3 gap-2">
            <div>
              <label className="mb-1 block text-[10px] uppercase tracking-wider text-slate-400">Lots</label>
              <input
                type="number"
                min={1}
                max={50}
                value={lots}
                onChange={(e) => setLots(Math.max(1, Number(e.target.value) || 1))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-[10px] uppercase tracking-wider text-slate-400">Slip Pts</label>
              <input
                type="number"
                step="0.1"
                min={0}
                value={slipPts}
                onChange={(e) => setSlipPts(Math.max(0, Number(e.target.value) || 0))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-[10px] uppercase tracking-wider text-slate-400">₹/Order</label>
              <input
                type="number"
                min={0}
                value={brokerage}
                onChange={(e) => setBrokerage(Math.max(0, Number(e.target.value) || 0))}
                className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
              />
            </div>
          </div>

          <button
            type="button"
            onClick={() => executeBacktest(targetPts, slPts, lots)}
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
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Net P&amp;L</div>
              <div
                className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
                  (result?.net_pnl || 0) >= 0 ? 'text-emerald-300' : 'text-rose-400'
                }`}
              >
                {result ? formatSignedINR(result.net_pnl) : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-400 tabular-nums">
                {result ? `Gross ${formatSignedINR(result.gross_pnl)} · Chg ${formatINR(result.total_charges)}` : 'Calculating…'}
              </div>
            </div>

            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Win Rate</div>
              <div className="mt-2 font-mono text-2xl font-bold text-white tabular-nums">
                {result ? `${result.win_rate.toFixed(1)}%` : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-400 tabular-nums">
                {result ? `${result.total_trades} trades · ${result.sessions_count} sessions` : '—'}
              </div>
            </div>

            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Profit Factor</div>
              <div className="mt-2 font-mono text-2xl font-bold text-white tabular-nums">
                {result ? result.profit_factor.toFixed(2) : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-400 tabular-nums">
                {result ? `Sharpe ${result.sharpe.toFixed(2)} · ${result.wins}W/${result.losses}L` : '—'}
              </div>
            </div>

            <div className="glass-panel rounded-xl p-4">
              <div className="text-[11px] uppercase tracking-wider text-slate-400">Max Drawdown</div>
              <div className="mt-2 font-mono text-2xl font-bold text-rose-400 tabular-nums">
                {result ? formatSignedINR(result.max_drawdown) : '—'}
              </div>
              <div className="mt-1.5 font-mono text-[11px] text-slate-400 tabular-nums">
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
            <div className="mb-3 flex items-center justify-between font-mono text-xs uppercase tracking-wider text-slate-400">
              <span>Equity Curve &amp; Drawdown · {activeStrategy?.name} · {period}</span>
              <span>Real Historical NSE/BSE Feed</span>
            </div>
            <EquityCurveChart
              points={result?.equity_curve || []}
              height={240}
              showDrawdown={true}
            />
          </div>

          {/* Monthly Returns */}
          {result && result.monthly_returns.length > 0 && (
            <div className="glass-panel rounded-xl p-4">
              <div className="mb-3 text-[11px] font-medium uppercase tracking-wider text-slate-400">
                Monthly Returns
              </div>
              <div className="flex flex-wrap gap-2.5 font-mono tabular-nums">
                {result.monthly_returns.map((m) => (
                  <div
                    key={m.month}
                    className={`rounded-lg border px-3.5 py-2.5 ${
                      m.pnl >= 0
                        ? 'border-emerald-400/25 bg-emerald-400/10'
                        : 'border-rose-400/25 bg-rose-400/10'
                    }`}
                  >
                    <div className="text-[10px] text-slate-400">{m.month}</div>
                    <div
                      className={`mt-0.5 text-sm font-semibold ${
                        m.pnl >= 0 ? 'text-emerald-300' : 'text-rose-400'
                      }`}
                    >
                      {formatSignedINR(m.pnl)}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Trade Replay Chart */}
          {result && result.replay_candles.length > 0 && (
            <div className="glass-panel rounded-xl p-4">
              <div className="mb-3 flex items-center justify-between">
                <span className="text-sm font-semibold text-white">Latest Session Option Replay</span>
                <span className="font-mono text-xs text-slate-400">{result.replay_date}</span>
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
                  !isRenko && targetPts > 0 && slPts > 0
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
          {result && result.trades.length > 0 && (
            <div className="glass-panel rounded-xl p-4">
              <div className="mb-3 text-sm font-semibold text-white">Simulated Trades (Most Recent 50)</div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-slate-400/15 text-[11px] uppercase tracking-wider text-slate-400">
                      <th className="py-2 pr-3">Date</th>
                      <th className="py-2 pr-3">Contract</th>
                      <th className="py-2 pr-3">Entry</th>
                      <th className="py-2 pr-3">Exit</th>
                      <th className="py-2 pr-3">Reason</th>
                      <th className="py-2 pr-3 text-right">Charges</th>
                      <th className="py-2 text-right">Net P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-400/10">
                    {result.trades.slice(0, 20).map((t) => (
                      <tr key={t.id} className="hover:bg-slate-400/5">
                        <td className="py-2 pr-3 text-slate-400">{t.date}</td>
                        <td className="py-2 pr-3 text-emerald-300">{t.contract}</td>
                        <td className="py-2 pr-3 text-sky-300">
                          {t.entry.toFixed(2)} <span className="text-slate-500">{t.entry_time}</span>
                        </td>
                        <td className="py-2 pr-3 text-slate-200">
                          {t.exit.toFixed(2)} <span className="text-slate-500">{t.exit_time}</span>
                        </td>
                        <td className="py-2 pr-3 text-slate-300">{t.reason}</td>
                        <td className="py-2 pr-3 text-right text-slate-400">{formatINR(t.charges, true)}</td>
                        <td
                          className={`py-2 text-right font-semibold ${
                            t.pnl >= 0 ? 'text-emerald-300' : 'text-rose-400'
                          }`}
                        >
                          {formatSignedINR(t.pnl)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
