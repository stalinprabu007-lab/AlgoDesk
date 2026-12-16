import React, { useEffect, useState } from 'react';
import { Play, XCircle, ArrowRight, Radio, BarChart3, Clock, ShieldAlert } from 'lucide-react';
import { apiRequest } from '../api/client';
import { DashboardResponse, NavRoute } from '../types/trading';
import { formatCompactINR, formatSignedINR } from '../utils/formatting';
import { formatStrikeLabel, getItmDepth, getStrikeAnchor, getStrategyDisplayMeta } from '../utils/strategyMeta';
import { filterCurrentDayPositions } from '../utils/positionFilter';
import { EquityCurveChart } from '../components/EquityCurveChart';

interface DashboardPageProps {
  data: DashboardResponse;
  refreshTick?: number;
  onRefresh: () => void;
  onNavigate: (route: NavRoute) => void;
  onOpenOrderTicket: () => void;
  onOpenStrategyReport?: (slug: string) => void;
}

export const DashboardPage: React.FC<DashboardPageProps> = ({
  data,
  refreshTick = 0,
  onRefresh,
  onNavigate,
  onOpenOrderTicket,
  onOpenStrategyReport,
}) => {
  const [selectedSlug, setSelectedSlug] = useState<string>(data.strategies[0]?.slug || 'orb_breakout');
  const [itm1Meta, setItm1Meta] = useState<{ spot915: number; itm1Ce: number; itm1Pe: number } | null>(null);
  const [lastSyncedTime, setLastSyncedTime] = useState<string>('');
  const [closingId, setClosingId] = useState<number | null>(null);
  const [scanning, setScanning] = useState(false);
  const [togglingAuto, setTogglingAuto] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const marketOpen = Boolean(data.market.market_open);
  const autoEngineEnabled = Boolean(data.user.auto_engine_enabled);
  const selectedStrategy = data.strategies.find((s) => s.slug === selectedSlug) || data.strategies[0];
  const itmDepth = getItmDepth(selectedStrategy?.strike_mode);
  const anchorTime = getStrikeAnchor(selectedStrategy?.strike_mode, selectedSlug);

  useEffect(() => {
    if (data.strategies.length > 0 && !data.strategies.some((s) => s.slug === selectedSlug)) {
      setSelectedSlug(data.strategies[0].slug);
    }
  }, [data.strategies, selectedSlug]);

  useEffect(() => {
    const idx = selectedStrategy?.index_symbol || 'NIFTY';
    const tf = selectedStrategy?.timeframe || '5m';
    apiRequest<{
      spot_915_close?: number;
      spot_anchor_close?: number;
      itm1_ce?: number;
      itm1_pe?: number;
      selected_ce?: number;
      selected_pe?: number;
      fetched_at?: string;
    }>(
      `/api/market/candles?index=${idx}&option_type=CE&interval=${tf}&range=1d&anchor=${anchorTime}&itm=${itmDepth}`
    )
      .then((res) => {
        if (res.fetched_at) {
          setLastSyncedTime(res.fetched_at.slice(11, 19));
        }
        const anchorSpot = res.spot_anchor_close ?? res.spot_915_close;
        const strikeCe = res.selected_ce ?? res.itm1_ce;
        const strikePe = res.selected_pe ?? res.itm1_pe;
        if (anchorSpot && strikeCe && strikePe) {
          setItm1Meta({
            spot915: anchorSpot,
            itm1Ce: strikeCe,
            itm1Pe: strikePe,
          });
        }
      })
      .catch(() => {
        // silent fallback if transient
      });
  }, [
    selectedSlug,
    selectedStrategy?.index_symbol,
    selectedStrategy?.timeframe,
    anchorTime,
    itmDepth,
    refreshTick,
  ]);

  const handleToggleAutoEngine = async () => {
    setTogglingAuto(true);
    setFeedback(null);
    try {
      const next = !autoEngineEnabled;
      await apiRequest('/api/engine/auto', {
        method: 'POST',
        body: JSON.stringify({ enabled: next }),
      });
      setFeedback({
        type: 'ok',
        text: next
          ? marketOpen
            ? 'Server Auto-Engine enabled — scanning all active PAPER, LIVE, and LIVE + PAPER strategies every 5s in the background.'
            : `Server Auto-Engine armed — market is closed (${data.market.market_status}), so entries remain paused until Mon–Fri 09:15–15:30 IST.`
          : 'Server Auto-Engine paused. Open positions still auto-exit on Target, SL, Trailing SL, or 15:10.',
      });
      onRefresh();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Failed to toggle Auto-Engine' });
    } finally {
      setTogglingAuto(false);
    }
  };

  const handleClosePosition = async (posId: number) => {
    setClosingId(posId);
    setFeedback(null);
    try {
      await apiRequest(`/api/positions/${posId}/close`, { method: 'POST', body: '{}' });
      onRefresh();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Failed to close position' });
    } finally {
      setClosingId(null);
    }
  };

  const handleRunScan = async (forceExecute: boolean) => {
    if (!selectedStrategy) return;
    setScanning(true);
    setFeedback(null);
    try {
      const res = await apiRequest<{
        triggered: boolean;
        signal?: string;
        contract?: string;
        reason?: string;
        message?: string;
        modes_executed?: string[];
      }>(
        `/api/strategies/${selectedStrategy.slug}/scan`,
        { method: 'POST', body: JSON.stringify({ force_execute: forceExecute }) }
      );
      if (res.triggered) {
        const modeTag = res.modes_executed && res.modes_executed.length > 0 ? ` [${res.modes_executed.join('+')}]` : '';
        setFeedback({
          type: 'ok',
          text: `${selectedStrategy.name}${modeTag} -> ${res.contract || `BUY ${res.signal}`} · ${res.reason || 'Live signal'}`,
        });
      } else {
        setFeedback({
          type: 'ok',
          text: res.message || `No trigger on current ${selectedStrategy.timeframe || '5m'} bar.`,
        });
      }
      onRefresh();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Scan failed' });
    } finally {
      setScanning(false);
    }
  };

  const todayPositions = filterCurrentDayPositions(data.positions, data.session_date);
  const strategyTrades = todayPositions.filter((p) => p.strategy_slug === selectedSlug);

  const handleSelectStrategy = (slug: string) => {
    setSelectedSlug(slug);
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">Today’s session</h1>
          <p className="mt-1 font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">{data.market.ist_time}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            aria-pressed={autoEngineEnabled}
            onClick={handleToggleAutoEngine}
            disabled={togglingAuto}
            className={`flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors disabled:opacity-60 whitespace-nowrap shrink-0 ${
              autoEngineEnabled
                ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-700 dark:border-emerald-400/45 dark:bg-emerald-400/15 dark:text-emerald-200'
                : 'border-slate-300 bg-white/85 text-slate-700 shadow-xs hover:border-emerald-500/45 hover:text-slate-900 dark:border-slate-400/20 dark:bg-slate-900/50 dark:text-slate-300 dark:shadow-none dark:hover:border-slate-300/35 dark:hover:text-white'
            }`}
          >
            <Radio className={`h-3.5 w-3.5 ${autoEngineEnabled ? 'text-emerald-600 dark:text-emerald-300' : 'text-slate-500 dark:text-slate-400'}`} />
            <span>{autoEngineEnabled ? 'Auto-Engine: Running' : 'Auto-Engine: Off'}</span>
          </button>
          <button
            type="button"
            onClick={() => handleRunScan(false)}
            disabled={scanning || !marketOpen}
            title={!marketOpen ? data.market.market_status : undefined}
            className="flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white/85 px-3 py-1.5 text-xs font-medium text-slate-700 shadow-xs transition-colors hover:border-emerald-500/45 hover:text-slate-900 dark:border-slate-400/20 dark:bg-slate-900/50 dark:text-slate-200 dark:shadow-none dark:hover:border-emerald-400/35 dark:hover:text-white disabled:cursor-not-allowed disabled:opacity-45 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-300" />
            <span>{scanning ? 'Scanning…' : 'Scan Live Signal'}</span>
          </button>
          <button
            type="button"
            onClick={() => handleRunScan(true)}
            disabled={scanning || !marketOpen}
            title={!marketOpen ? data.market.market_status : undefined}
            className="mint-gloss-btn rounded-lg px-3.5 py-1.5 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-45 whitespace-nowrap shrink-0"
          >
            Test Paper Entry Now
          </button>
        </div>
      </div>

      {data.security_status && !data.security_status.broker_2fa_verified && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/35 bg-amber-50/90 px-4 py-2.5 text-xs text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200"
        >
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
            <span>
              <span className="font-semibold">Step 2 Required: Daily Broker 2-Step Verification Pending.</span>{' '}
              Scheduled strategy deployment stays locked until you verify your broker manually for today.
            </span>
          </div>
          <button
            type="button"
            onClick={() => onNavigate('brokers')}
            className="font-semibold text-amber-900 hover:underline dark:text-amber-100 whitespace-nowrap"
          >
            Complete 2-Step Verification →
          </button>
        </div>
      )}

      {!marketOpen && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/35 bg-amber-50/90 px-4 py-2.5 text-xs text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200"
        >
          <div className="flex items-center gap-2">
            <Clock className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
            <span>
              <span className="font-semibold">Market Closed ({data.market.market_status}).</span>{' '}
              Paper &amp; Live trade activation is paused until Mon–Fri 09:15–15:30 IST.
            </span>
          </div>
          <button
            type="button"
            onClick={() => onNavigate('backtest')}
            className="font-semibold text-emerald-600 hover:text-emerald-700 dark:text-emerald-300 dark:hover:text-emerald-200 whitespace-nowrap"
          >
            Run Historical Backtest →
          </button>
        </div>
      )}

      {feedback && (
        <div
          className={`rounded-lg border px-4 py-2.5 text-xs ${
            feedback.type === 'ok'
              ? 'border-emerald-500/35 bg-emerald-50 text-emerald-700 dark:border-emerald-400/30 dark:bg-emerald-400/10 dark:text-emerald-200'
              : 'border-rose-500/35 bg-rose-50 text-rose-700 dark:border-rose-400/30 dark:bg-rose-400/10 dark:text-rose-300'
          }`}
        >
          {feedback.text}
        </div>
      )}

      {/* 5 KPI Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Live P&amp;L</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              data.kpis.live_pnl > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : data.kpis.live_pnl < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(data.kpis.live_pnl)}
          </div>
          <div className="mt-1.5 font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">
            Realized {formatSignedINR(data.kpis.live_realized)}
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Paper P&amp;L</div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              data.kpis.paper_pnl > 0
                ? 'text-emerald-600 dark:text-emerald-300'
                : data.kpis.paper_pnl < 0
                ? 'text-rose-600 dark:text-rose-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {formatSignedINR(data.kpis.paper_pnl)}
          </div>
          <div className="mt-1.5 font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">
            Wallet {formatCompactINR(data.user.paper_capital)}
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Trades</div>
          <div className="mt-2 font-mono text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
            {data.kpis.trades_total}
          </div>
          <div className="mt-1.5 font-mono text-xs tabular-nums">
            <span className="text-emerald-600 dark:text-emerald-300">{data.kpis.wins}W</span>
            <span className="mx-1.5 text-slate-400 dark:text-slate-600">·</span>
            <span className="text-rose-600 dark:text-rose-400">{data.kpis.losses}L</span>
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Open Positions</div>
          <div className="mt-2 font-mono text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
            {data.kpis.open_count}
          </div>
          <div className="mt-1.5 truncate font-mono text-xs text-slate-500 dark:text-slate-400">
            {data.kpis.open_contracts.length > 0 ? data.kpis.open_contracts.join(', ') : 'Flat book · 0 open'}
          </div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">Capital Deployed</div>
          <div className="mt-2 font-mono text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
            {formatCompactINR(data.kpis.capital_deployed)}
          </div>
          <div className="mt-1.5 font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">
            {data.kpis.running_strategies} of {data.kpis.total_strategies} strategies active
          </div>
        </div>
      </div>

      {/* Main 2-Column Workspace */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1fr_340px]">
        <div className="min-w-0 space-y-5">
          {/* Strategy Trades Panel */}
          <div className="glass-panel rounded-xl p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-violet-500/15 dark:border-violet-300/15 pb-3">
              <div className="flex flex-wrap items-center gap-1">
                {data.strategies.map((st) => (
                  <button
                    key={st.slug}
                    type="button"
                    onClick={() => handleSelectStrategy(st.slug)}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                      selectedSlug === st.slug
                        ? 'border border-violet-500/45 bg-violet-500/15 text-violet-700 dark:border-violet-400/45 dark:bg-violet-500/20 dark:text-violet-200'
                        : 'text-slate-600 hover:bg-violet-500/10 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-violet-400/10 dark:hover:text-slate-100'
                    }`}
                  >
                    {st.name}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-3 shrink-0">
                {itm1Meta && (
                  <div className="flex items-center gap-1.5 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                    <span>{formatStrikeLabel(itmDepth)}</span>
                    <span className="font-semibold text-emerald-600 dark:text-emerald-300">CE {itm1Meta.itm1Ce}</span>
                    <span className="text-slate-400 dark:text-slate-600">/</span>
                    <span className="font-semibold text-rose-600 dark:text-rose-300">PE {itm1Meta.itm1Pe}</span>
                  </div>
                )}
                {onOpenStrategyReport && selectedStrategy && (
                  <button
                    type="button"
                    onClick={() => onOpenStrategyReport(selectedStrategy.slug)}
                    className="inline-flex items-center gap-1 text-xs font-medium text-emerald-600 hover:text-emerald-700 dark:text-emerald-300 dark:hover:text-emerald-200 whitespace-nowrap"
                  >
                    <BarChart3 className="h-3.5 w-3.5" />
                    <span>Report</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={onOpenOrderTicket}
                  className="text-xs font-medium text-violet-600 hover:text-violet-700 dark:text-violet-300 dark:hover:text-violet-200 whitespace-nowrap"
                >
                  + Place Order
                </button>
              </div>
            </div>

            {selectedStrategy && (() => {
              const meta = getStrategyDisplayMeta(selectedStrategy);
              return (
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span>
                      {anchorTime} {selectedStrategy.timeframe || '5m'} Spot:{' '}
                      <span className="font-medium text-slate-800 dark:text-slate-200">{itm1Meta ? itm1Meta.spot915.toFixed(2) : '—'}</span>
                    </span>
                    <span>·</span>
                    <span>
                      Strike: <span className="font-medium text-violet-600 dark:text-violet-300">{formatStrikeLabel(itmDepth)}</span>
                    </span>
                    <span>·</span>
                    <span>
                      Apply: <span className="font-medium text-slate-800 dark:text-slate-200">{selectedStrategy.apply_on || 'BOTH'}</span>
                    </span>
                    <span>·</span>
                    <span>
                      {selectedStrategy.lots} {selectedStrategy.lots === 1 ? 'lot' : 'lots'} (
                      {selectedStrategy.lots * (selectedStrategy.index_symbol === 'NIFTY' ? 65 : 20)} qty)
                    </span>
                    <span>·</span>
                    {meta.isPlaybook5m ? (
                      <>
                        <span>
                          TGT{' '}
                          <span className="font-semibold text-emerald-600 dark:text-emerald-300">
                            {(selectedStrategy.target_pts ?? 0) > 0 ? `+${selectedStrategy.target_pts} pts` : '1.5R'}
                          </span>
                        </span>
                        <span>·</span>
                        <span>
                          SL{' '}
                          <span className="font-semibold text-rose-600 dark:text-rose-400">
                            {(selectedStrategy.sl_pts ?? 0) > 0 ? `-${selectedStrategy.sl_pts} pts` : 'Swing Low'}
                          </span>
                        </span>
                        <span>·</span>
                        <span className="font-semibold text-emerald-600 dark:text-emerald-300">Trail +1R</span>
                      </>
                    ) : (
                      <>
                        <span>
                          TGT <span className="font-semibold text-emerald-600 dark:text-emerald-300">+{selectedStrategy.target_pts ?? 20} pts</span>
                        </span>
                        <span>·</span>
                        <span>
                          SL{' '}
                          <span className="font-semibold text-rose-600 dark:text-rose-400">
                            {selectedStrategy.slug === 'orb_30m' || selectedStrategy.slug === 'orb_30m_adx'
                              ? `Low or -${(selectedStrategy.sl_pts ?? 10) > 0 ? selectedStrategy.sl_pts : 10} pts`
                              : `-${selectedStrategy.sl_pts ?? 10} pts`}
                          </span>
                        </span>
                        {(selectedStrategy.slug === 'orb_30m' || selectedStrategy.slug === 'orb_30m_adx') && (
                          <>
                            <span>·</span>
                            <span className="font-semibold text-emerald-600 dark:text-emerald-300">
                              Trail +{Math.max(14, Number((((selectedStrategy.target_pts ?? 30) || 30) * (26 / 30)).toFixed(1)))}
                            </span>
                          </>
                        )}
                        {(selectedStrategy.slug === 'spot_orb_30m' ||
                          selectedStrategy.slug === 'spot_orb_30m_adx' ||
                          selectedStrategy.slug === 'orb_1hr') && (
                          <>
                            <span>·</span>
                            <span className="font-semibold text-emerald-600 dark:text-emerald-300">
                              Trail +{Math.max(8, Number((((selectedStrategy.target_pts ?? 24) || 24) * (15 / 24)).toFixed(1)))}
                            </span>
                          </>
                        )}
                        {(selectedStrategy.slug === 'orb_30m_adx' ||
                          selectedStrategy.slug === 'spot_orb_30m_adx' ||
                          selectedStrategy.slug === 'nifty_breakout_bot_adx') && (
                          <>
                            <span>·</span>
                            <span className="font-semibold text-violet-600 dark:text-violet-300">ADX(4,14)≥20 · Vol≥1.2x</span>
                          </>
                        )}
                      </>
                    )}
                    <span>·</span>
                    <span>Exit {selectedStrategy.force_exit_time || '15:10'}</span>
                    <span>·</span>
                    <span>
                      Max {selectedStrategy.max_trades_per_day ?? 2}/day · ₹
                      {selectedStrategy.max_daily_loss ?? 1000} cap
                    </span>
                  </div>
                  <span className="text-[10px] font-medium text-emerald-600 dark:text-emerald-300/85">
                    {data.feed_status?.feed_mode || 'Async Live Feed'} ·{' '}
                    {data.feed_status?.last_tick_ist || lastSyncedTime || 'Syncing'} IST
                  </span>
                </div>
              );
            })()}

            <div className="mt-2 overflow-x-auto border-t border-violet-500/15 dark:border-violet-300/15 pt-3">
              {strategyTrades.length === 0 ? (
                <div className="flex flex-wrap items-center justify-between gap-2 py-3 text-xs text-slate-500 dark:text-slate-400">
                  <span>No trades executed today for {selectedStrategy?.name}.</span>
                  {marketOpen ? (
                    <button
                      type="button"
                      onClick={() => handleRunScan(true)}
                      className="font-medium text-emerald-600 hover:text-emerald-700 dark:text-emerald-300 dark:hover:text-emerald-200"
                    >
                      Run paper execution on live spot →
                    </button>
                  ) : (
                    <span className="text-amber-700 dark:text-amber-300/90">
                      Paper entries paused while market is closed ({data.market.market_status})
                    </span>
                  )}
                </div>
              ) : (
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-violet-500/15 dark:border-violet-300/15 text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
                      <th className="py-2 pr-3 font-medium">#</th>
                      <th className="py-2 pr-3 font-medium">Contract</th>
                      <th className="py-2 pr-3 font-medium">Entry</th>
                      <th className="py-2 pr-3 font-medium">Target</th>
                      <th className="py-2 pr-3 font-medium">SL</th>
                      <th className="py-2 pr-3 font-medium">Exit / LTP</th>
                      <th className="py-2 pr-3 text-right font-medium">Qty</th>
                      <th className="py-2 pr-3 font-medium">Status</th>
                      <th className="py-2 text-right font-medium">P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                    {strategyTrades.slice(0, 6).map((t, idx) => (
                      <tr key={t.id} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/5">
                        <td className="py-2.5 pr-3 text-slate-500">{String(idx + 1).padStart(2, '0')}</td>
                        <td className="py-2.5 pr-3 font-semibold text-emerald-600 dark:text-emerald-300">
                          <span className="inline-flex items-center gap-1.5">
                            {t.side === 'SELL' ? (
                              <span className="rounded border border-amber-500/40 bg-amber-500/12 px-1 py-0.5 text-[9px] font-bold text-amber-700 dark:border-amber-400/35 dark:text-amber-300">
                                SELL
                              </span>
                            ) : t.spread_group ? (
                              <span className="rounded border border-violet-500/40 bg-violet-500/12 px-1 py-0.5 text-[9px] font-bold text-violet-700 dark:border-violet-400/35 dark:text-violet-300">
                                BUY
                              </span>
                            ) : null}
                            <span>{t.contract_symbol}</span>
                          </span>
                        </td>
                        <td className="py-2.5 pr-3 text-violet-600 dark:text-violet-300">
                          {t.entry_price.toFixed(2)} <span className="text-slate-500">{t.entry_time}</span>
                        </td>
                        <td className="py-2.5 pr-3 text-emerald-600 dark:text-emerald-300">
                          {t.target_price > 0
                            ? t.spread_group
                              ? `Deb ≤${t.target_price.toFixed(1)}`
                              : t.target_price.toFixed(2)
                            : '—'}
                        </td>
                        <td className="py-2.5 pr-3 text-rose-600 dark:text-rose-400">
                          {t.sl_price > 0
                            ? t.spread_group
                              ? `Spot ${t.sl_price.toFixed(0)}`
                              : t.sl_price.toFixed(2)
                            : t.spread_group
                            ? 'Wing Hedge'
                            : '—'}
                        </td>
                        <td className="py-2.5 pr-3 text-slate-700 dark:text-slate-200">
                          {(t.status === 'OPEN' ? t.ltp : t.exit_price).toFixed(2)}{' '}
                          <span className="text-slate-500">{t.status === 'OPEN' ? 'LTP' : t.exit_time}</span>
                        </td>
                        <td className="py-2.5 pr-3 text-right text-slate-700 dark:text-slate-200">{t.qty}</td>
                        <td className="py-2.5 pr-3 text-slate-600 dark:text-slate-300">
                          {t.status === 'OPEN' ? (
                            <button
                              type="button"
                              onClick={() => handleClosePosition(t.id)}
                              disabled={closingId === t.id}
                              className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/12 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 hover:bg-emerald-500/20 dark:border-emerald-400/35 dark:text-emerald-200"
                            >
                              <XCircle className="h-3 w-3" />
                              {closingId === t.id ? 'Exiting…' : 'Square Off'}
                            </button>
                          ) : (
                            <span>{t.exit_reason || 'CLOSED'}</span>
                          )}
                        </td>
                        <td
                          className={`py-2.5 text-right font-semibold ${
                            t.pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'
                          }`}
                        >
                          {formatSignedINR(t.pnl)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          {/* Portfolio Equity Summary */}
          <div className="glass-panel rounded-xl p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-baseline gap-3">
                <span className="text-xs font-medium text-slate-500 dark:text-slate-400">Portfolio realized equity</span>
                <span
                  className={`font-mono text-sm font-semibold tabular-nums ${
                    data.equity_total > 0
                      ? 'text-emerald-600 dark:text-emerald-300'
                      : data.equity_total < 0
                      ? 'text-rose-600 dark:text-rose-400'
                      : 'text-slate-900 dark:text-white'
                  }`}
                >
                  {formatSignedINR(data.equity_total)}
                </span>
              </div>
              <button
                type="button"
                onClick={() => onNavigate('pnl')}
                className="flex items-center gap-1 text-xs font-medium text-slate-600 hover:text-emerald-600 dark:text-slate-300 dark:hover:text-emerald-300"
              >
                <span>Strategy Reports &amp; P&amp;L</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>
            <EquityCurveChart points={data.equity_curve} height={150} />
          </div>

          {/* Today's Trades & Open Positions Ledger */}
          <div className="glass-panel rounded-xl p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Today’s trades &amp; open positions</h2>
                <button
                  type="button"
                  onClick={() => onNavigate('pnl')}
                  className="text-[11px] font-medium text-violet-600 hover:text-violet-700 dark:text-violet-300 dark:hover:text-violet-200"
                >
                  Past positions in P&amp;L →
                </button>
              </div>
              <span className="font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">{todayPositions.length} today</span>
            </div>

            {todayPositions.length === 0 ? (
              <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
                No positions executed in today’s session yet. Past trades remain available in the{' '}
                <button
                  type="button"
                  onClick={() => onNavigate('pnl')}
                  className="font-medium text-violet-600 hover:underline dark:text-violet-300"
                >
                  P&amp;L tab
                </button>
                , or click{' '}
                <span className="font-medium text-emerald-600 dark:text-emerald-300">New Order</span> to trade today.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-violet-500/15 dark:border-violet-300/15 text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
                      <th className="py-2 pr-3 font-medium">Route</th>
                      <th className="py-2 pr-3 font-medium">Strategy</th>
                      <th className="py-2 pr-3 font-medium">Contract</th>
                      <th className="py-2 pr-3 font-medium">Entry</th>
                      <th className="py-2 pr-3 font-medium">Exit / LTP</th>
                      <th className="py-2 pr-3 text-right font-medium">Qty</th>
                      <th className="py-2 pr-3 font-medium">State</th>
                      <th className="py-2 text-right font-medium">P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                    {todayPositions.map((pos) => (
                      <tr key={pos.id} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/5">
                        <td className="py-2.5 pr-3 text-slate-600 dark:text-slate-300">
                          {pos.mode} · {pos.broker_code.toUpperCase()}
                        </td>
                        <td className="py-2.5 pr-3 font-sans text-slate-700 dark:text-slate-300">{pos.strategy_slug}</td>
                        <td className="py-2.5 pr-3 font-semibold text-emerald-600 dark:text-emerald-300">
                          <span className="inline-flex items-center gap-1.5">
                            {pos.side === 'SELL' ? (
                              <span className="rounded border border-amber-500/40 bg-amber-500/12 px-1 py-0.5 text-[9px] font-bold text-amber-700 dark:border-amber-400/35 dark:text-amber-300">
                                SELL
                              </span>
                            ) : pos.spread_group ? (
                              <span className="rounded border border-violet-500/40 bg-violet-500/12 px-1 py-0.5 text-[9px] font-bold text-violet-700 dark:border-violet-400/35 dark:text-violet-300">
                                BUY
                              </span>
                            ) : null}
                            <span>{pos.contract_symbol}</span>
                          </span>
                        </td>
                        <td className="py-2.5 pr-3 text-violet-600 dark:text-violet-300">
                          {pos.entry_price.toFixed(2)} <span className="text-slate-500">{pos.entry_time}</span>
                        </td>
                        <td className="py-2.5 pr-3 text-slate-700 dark:text-slate-200">
                          {(pos.status === 'OPEN' ? pos.ltp : pos.exit_price).toFixed(2)}{' '}
                          <span className="text-slate-500">{pos.status === 'OPEN' ? 'LTP' : pos.exit_time}</span>
                        </td>
                        <td className="py-2.5 pr-3 text-right text-slate-700 dark:text-slate-200">{pos.qty}</td>
                        <td className="py-2.5 pr-3">
                          {pos.status === 'OPEN' ? (
                            <button
                              type="button"
                              onClick={() => handleClosePosition(pos.id)}
                              disabled={closingId === pos.id}
                              className="rounded border border-emerald-500/40 bg-emerald-500/12 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 hover:bg-emerald-500/20 dark:border-emerald-400/35 dark:text-emerald-200"
                            >
                              {closingId === pos.id ? 'Closing…' : 'Square Off'}
                            </button>
                          ) : (
                            <span className="text-slate-500 dark:text-slate-400">{pos.exit_reason}</span>
                          )}
                        </td>
                        <td
                          className={`py-2.5 text-right font-semibold ${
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
        </div>

        {/* Right Sidebar Column */}
        <div className="space-y-5">
          {/* Strategies Today */}
          <div className="glass-panel rounded-xl p-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Strategies today</h2>
              <button
                type="button"
                onClick={() => onNavigate('strategies')}
                className="text-xs font-medium text-slate-500 hover:text-emerald-600 dark:text-slate-400 dark:hover:text-emerald-300"
              >
                Manage
              </button>
            </div>
            <div className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
              {data.strategies.map((st) => {
                const pnl = st.today_pnl || 0;
                return (
                  <div
                    key={st.slug}
                    className={`rounded px-1.5 py-2.5 transition-colors ${
                      selectedSlug === st.slug ? 'bg-violet-500/10 dark:bg-violet-500/15' : 'hover:bg-violet-500/5 dark:hover:bg-violet-400/5'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <button
                        type="button"
                        onClick={() => handleSelectStrategy(st.slug)}
                        className="text-left text-xs font-semibold text-slate-800 hover:text-violet-600 dark:text-slate-100 dark:hover:text-violet-200"
                      >
                        {st.name}
                      </button>
                      <span
                        className={`font-mono text-xs font-semibold tabular-nums ${
                          pnl > 0 ? 'text-emerald-600 dark:text-emerald-300' : pnl < 0 ? 'text-rose-600 dark:text-rose-400' : 'text-slate-500 dark:text-slate-400'
                        }`}
                      >
                        {formatSignedINR(pnl)}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between gap-2 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-emerald-600 dark:text-emerald-300">{st.index_symbol}</span>
                        <span>·</span>
                        <span
                          className={
                            st.mode === 'LIVE_PAPER'
                              ? 'font-semibold text-teal-700 dark:text-teal-300'
                              : st.mode === 'LIVE'
                              ? 'font-semibold text-emerald-600 dark:text-emerald-300'
                              : st.mode === 'PAPER'
                              ? 'font-semibold text-violet-600 dark:text-violet-300'
                              : 'text-slate-500'
                          }
                        >
                          {st.mode === 'LIVE_PAPER' ? 'live + paper' : st.mode.toLowerCase()}
                        </span>
                        <span>·</span>
                        <span>{st.timeframe || '5m'}</span>
                        <span>·</span>
                        <span>{st.lots} {st.lots === 1 ? 'lot' : 'lots'}</span>
                      </div>
                      {onOpenStrategyReport && (
                        <button
                          type="button"
                          onClick={() => onOpenStrategyReport(st.slug)}
                          className="font-sans text-[11px] text-slate-500 hover:text-emerald-600 dark:text-slate-400 dark:hover:text-emerald-300"
                        >
                          Report
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Live Log Feed */}
          <div className="glass-panel rounded-xl p-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Live log</h2>
              <button
                type="button"
                onClick={() => onNavigate('logs')}
                className="text-xs font-medium text-slate-500 hover:text-emerald-600 dark:text-slate-400 dark:hover:text-emerald-300"
              >
                Open console
              </button>
            </div>
            <div className="max-h-[420px] space-y-2.5 overflow-y-auto pr-1 font-mono text-[11px]">
              {data.logs.map((log) => (
                <div key={log.id} className="flex items-start gap-2.5 leading-relaxed">
                  <span className="shrink-0 text-slate-500 tabular-nums">{log.timestamp_ist}</span>
                  <span
                    className={`w-11 shrink-0 font-semibold ${
                      log.level === 'EXIT'
                        ? 'text-emerald-600 dark:text-emerald-300'
                        : log.level === 'ORDER'
                        ? 'text-fuchsia-600 dark:text-pink-300'
                        : log.level === 'SIGNAL'
                        ? 'text-violet-600 dark:text-violet-300'
                        : log.level === 'ERROR'
                        ? 'text-rose-600 dark:text-rose-400'
                        : log.level === 'WARN'
                        ? 'text-amber-600 dark:text-amber-300'
                        : 'text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    {log.level}
                  </span>
                  <span className="break-words text-slate-700 dark:text-slate-300">
                    <span className="text-slate-500">[{log.source}]</span> {log.message}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
