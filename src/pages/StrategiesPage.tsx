import React, { useEffect, useState } from 'react';
import {
  Upload,
  Play,
  Pause,
  RefreshCw,
  History,
  SlidersHorizontal,
  BarChart3,
  Clock,
  X,
  Trash2,
} from 'lucide-react';
import { apiRequest } from '../api/client';
import { StrategyRecord } from '../types/trading';
import { formatINR, formatSignedINR } from '../utils/formatting';
import {
  CondorDelta,
  formatStrikeLabel,
  getCondorDelta,
  getItmDepth,
  getStrategyDisplayMeta,
  isPlaybook5mSlug,
  ItmDepth,
  withCondorDelta,
  withItmDepth,
} from '../utils/strategyMeta';

interface StrategiesPageProps {
  marketOpen?: boolean;
  marketStatus?: string;
  onOpenBacktest: (strategySlug: string) => void;
  onOpenReport: (strategySlug: string) => void;
  onRefreshParent: () => void;
}

const formatApplyShort = (applyOn?: string) => {
  if (applyOn === 'CE') return 'CE';
  if (applyOn === 'PE') return 'PE';
  return 'CE+PE';
};

export const StrategiesPage: React.FC<StrategiesPageProps> = ({
  marketOpen = true,
  marketStatus = '',
  onOpenBacktest,
  onOpenReport,
  onRefreshParent,
}) => {
  const [strategies, setStrategies] = useState<StrategyRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [deployingPaper, setDeployingPaper] = useState(false);
  const [deployingLive, setDeployingLive] = useState(false);
  const [modeFilter, setModeFilter] = useState<'ALL' | 'LIVE' | 'PAPER'>('ALL');
  const [stateFilter, setStateFilter] = useState<'ANY' | 'ACTIVE' | 'PAUSED'>('ANY');
  const [indexFilter, setIndexFilter] = useState<'ANY' | 'NIFTY' | 'SENSEX'>('ANY');
  const [tfFilter, setTfFilter] = useState<'ANY' | '3m' | '5m' | '15m' | '1h'>('ANY');
  const [applyFilter, setApplyFilter] = useState<'ANY' | 'BOTH' | 'CE' | 'PE'>('ANY');
  const [setupFilter, setSetupFilter] = useState<'ANY' | 'PLAYBOOK' | 'ORB' | 'VWAP' | 'RENKO' | 'CONDOR' | 'CUSTOM'>('ANY');

  const [editing, setEditing] = useState<StrategyRecord | null>(null);
  const [deletingTarget, setDeletingTarget] = useState<StrategyRecord | null>(null);
  const [deletingBusy, setDeletingBusy] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const [impFilename, setImpFilename] = useState('');
  const [impName, setImpName] = useState('');
  const [impIndex, setImpIndex] = useState<'NIFTY' | 'SENSEX'>('NIFTY');
  const [impStrikeDepth, setImpStrikeDepth] = useState<ItmDepth>(1);
  const [impTimeframe, setImpTimeframe] = useState<'3m' | '5m' | '15m' | '1h'>('5m');
  const [impApplyOn, setImpApplyOn] = useState<'BOTH' | 'CE' | 'PE'>('BOTH');
  const [impLots, setImpLots] = useState(2);
  const [impTargetPts, setImpTargetPts] = useState(20);
  const [impSlPts, setImpSlPts] = useState(10);
  const [impExitTime, setImpExitTime] = useState('15:10');
  const [impMaxTrades, setImpMaxTrades] = useState(2);
  const [impNtzStart, setImpNtzStart] = useState('11:00');
  const [impNtzEnd, setImpNtzEnd] = useState('13:00');
  const [impMaxLoss, setImpMaxLoss] = useState(2600);
  const [impCode, setImpCode] = useState(
    `def evaluate_signal(option_candles, indicators, params):\n    if len(option_candles) < 3:\n        return None\n    if option_candles[-1]["close"] > option_candles[-2]["high"]:\n        return {"side": "BUY", "reason": "Option 2-bar breakout"}\n    return None\n`
  );

  const loadStrategies = async () => {
    setLoading(true);
    try {
      const res = await apiRequest<{ strategies: StrategyRecord[] }>('/api/strategies');
      setStrategies(res.strategies);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadStrategies();
  }, []);

  const handleDeployAllPaper = async () => {
    setDeployingPaper(true);
    setFeedback(null);
    try {
      const res = await apiRequest<{
        ok: boolean;
        deployed_count: number;
        auto_engine_enabled: boolean;
        market_open: boolean;
        market_status: string;
      }>('/api/strategies/deploy-paper', { method: 'POST', body: '{}' });
      setFeedback({
        type: 'ok',
        text: `Activated all ${res.deployed_count} strategies in Paper mode · Auto-Engine ON${
          res.market_open ? ' (scanning live)' : ` (${res.market_status})`
        }.`,
      });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not deploy paper strategies' });
    } finally {
      setDeployingPaper(false);
    }
  };

  const handleDeployAllLive = async () => {
    setDeployingLive(true);
    setFeedback(null);
    try {
      const res = await apiRequest<{
        ok: boolean;
        deployed_count: number;
        broker_name: string;
        auto_engine_enabled: boolean;
        market_open: boolean;
        market_status: string;
      }>('/api/strategies/deploy-live', { method: 'POST', body: '{}' });
      setFeedback({
        type: 'ok',
        text: `Activated all ${res.deployed_count} strategies in LIVE mode via ${res.broker_name} · Auto-Engine ON${
          res.market_open ? ' (live routing active)' : ` (${res.market_status})`
        }.`,
      });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not activate live strategies' });
    } finally {
      setDeployingLive(false);
    }
  };

  const handleModeChange = async (st: StrategyRecord, nextMode: 'LIVE' | 'PAPER' | 'PAUSED') => {
    setFeedback(null);
    try {
      await apiRequest(`/api/strategies/${st.slug}`, {
        method: 'PATCH',
        body: JSON.stringify({ mode: nextMode }),
      });
      setFeedback({
        type: 'ok',
        text:
          nextMode === 'LIVE'
            ? `${st.name} activated in LIVE mode (routes real broker orders).`
            : nextMode === 'PAPER'
            ? `${st.name} activated in PAPER mode.`
            : `${st.name} paused.`,
      });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not change mode' });
    }
  };

  const handleStrikeDepthChange = async (st: StrategyRecord, nextDepth: ItmDepth) => {
    setFeedback(null);
    const nextStrikeMode = withItmDepth(st.strike_mode, st.slug, nextDepth);
    try {
      await apiRequest(`/api/strategies/${st.slug}`, {
        method: 'PATCH',
        body: JSON.stringify({ strike_mode: nextStrikeMode }),
      });
      setFeedback({
        type: 'ok',
        text: `${st.name} strike set to ${formatStrikeLabel(nextDepth)}.`,
      });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not change strike depth' });
    }
  };

  const handleCondorDeltaChange = async (st: StrategyRecord, nextDelta: CondorDelta) => {
    setFeedback(null);
    const nextStrikeMode = withCondorDelta(nextDelta);
    try {
      await apiRequest(`/api/strategies/${st.slug}`, {
        method: 'PATCH',
        body: JSON.stringify({ strike_mode: nextStrikeMode }),
      });
      setFeedback({
        type: 'ok',
        text: `${st.name} short delta set to ${nextDelta}Δ (${nextDelta === 10 ? '3Δ' : '5Δ'} protective wings).`,
      });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not change short delta' });
    }
  };

  const handleRunScan = async (st: StrategyRecord, forceExecute: boolean) => {
    setFeedback(null);
    try {
      const res = await apiRequest<{ triggered: boolean; signal?: string; contract?: string; message?: string }>(
        `/api/strategies/${st.slug}/scan`,
        { method: 'POST', body: JSON.stringify({ force_execute: forceExecute }) }
      );
      const isCondor = st.slug === 'iron_condor_15d';
      const legSummary = res.contract || (res.signal ? `BUY ${res.signal}` : isCondor ? '4-leg Iron Condor' : 'order');
      setFeedback({
        type: 'ok',
        text: res.triggered
          ? `${st.name} placed a ${st.mode.toLowerCase()} ${legSummary} on live ${st.index_symbol} prices.`
          : res.message || `${st.name}: No entry signal on the latest candle.`,
      });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not check live signal' });
    }
  };

  const handleSaveEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    try {
      await apiRequest(`/api/strategies/${editing.slug}`, {
        method: 'PATCH',
        body: JSON.stringify({
          mode: editing.mode,
          lots: editing.lots,
          target_pts: editing.target_pts ?? 20,
          sl_pts: editing.sl_pts ?? 10,
          apply_on: editing.apply_on || 'BOTH',
          strike_mode: editing.strike_mode || withItmDepth(undefined, editing.slug, 1),
          timeframe: editing.timeframe || '5m',
          force_exit_time: editing.force_exit_time || '15:10',
          max_trades_per_day: editing.max_trades_per_day || 2,
          no_trade_start: editing.no_trade_start || '11:00',
          no_trade_end: editing.no_trade_end || '13:00',
          max_daily_loss: editing.max_daily_loss ?? 2600,
          index_symbol: editing.index_symbol,
          code_text: editing.code_text,
        }),
      });
      setEditing(null);
      setFeedback({ type: 'ok', text: `Saved settings for ${editing.name}.` });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not save settings' });
    }
  };

  const handleDeleteStrategy = async () => {
    if (!deletingTarget || deletingBusy) return;
    setDeletingBusy(true);
    setFeedback(null);
    try {
      await apiRequest(`/api/strategies/${deletingTarget.slug}`, {
        method: 'DELETE',
      });
      const deletedName = deletingTarget.name;
      setDeletingTarget(null);
      if (editing?.slug === deletingTarget.slug) {
        setEditing(null);
      }
      setFeedback({ type: 'ok', text: `Deleted strategy ${deletedName}.` });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not delete strategy' });
    } finally {
      setDeletingBusy(false);
    }
  };

  const handleImportSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFeedback(null);
    try {
      await apiRequest('/api/strategies/import', {
        method: 'POST',
        body: JSON.stringify({
          filename: impFilename.trim(),
          name: impName.trim(),
          index_symbol: impIndex,
          timeframe: impTimeframe,
          apply_on: impApplyOn,
          strike_mode: withItmDepth(undefined, undefined, impStrikeDepth),
          lots: impLots,
          target_pts: impTargetPts,
          sl_pts: impSlPts,
          force_exit_time: impExitTime,
          max_trades_per_day: impMaxTrades,
          no_trade_start: impNtzStart,
          no_trade_end: impNtzEnd,
          max_daily_loss: impMaxLoss,
          code_text: impCode,
        }),
      });
      setImportOpen(false);
      setImpFilename('');
      setImpName('');
      setFeedback({ type: 'ok', text: `Added strategy ${impFilename} in Paper mode.` });
      await loadStrategies();
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not add strategy' });
    }
  };

  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setImpFilename(file.name);
    if (!impName) {
      setImpName(file.name.replace(/\.py$/i, '').replace(/_/g, ' '));
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === 'string') {
        setImpCode(reader.result);
      }
    };
    reader.readAsText(file);
  };

  const liveCount = strategies.filter((s) => s.mode === 'LIVE').length;
  const paperCount = strategies.filter((s) => s.mode === 'PAPER').length;
  const activeCount = strategies.filter((s) => s.mode !== 'PAUSED').length;
  const pausedCount = strategies.filter((s) => s.mode === 'PAUSED').length;

  const filteredStrategies = strategies.filter((st) => {
    if (modeFilter === 'LIVE' && st.mode !== 'LIVE') return false;
    if (modeFilter === 'PAPER' && st.mode !== 'PAPER') return false;
    if (stateFilter === 'ACTIVE' && st.mode === 'PAUSED') return false;
    if (stateFilter === 'PAUSED' && st.mode !== 'PAUSED') return false;
    if (indexFilter !== 'ANY' && st.index_symbol !== indexFilter) return false;
    if (tfFilter !== 'ANY' && (st.timeframe || '5m') !== tfFilter) return false;
    if (applyFilter !== 'ANY' && (st.apply_on || 'BOTH') !== applyFilter) return false;
    if (setupFilter === 'PLAYBOOK' && !isPlaybook5mSlug(st.slug)) return false;
    if (setupFilter === 'RENKO' && !st.slug.includes('renko')) return false;
    if (setupFilter === 'ORB' && !st.slug.includes('orb') && !st.slug.includes('breakout')) return false;
    if (setupFilter === 'VWAP' && !st.slug.includes('vwap') && !st.slug.includes('ema')) return false;
    if (setupFilter === 'CONDOR' && st.slug !== 'iron_condor_15d') return false;
    if (
      setupFilter === 'CUSTOM' &&
      (st.slug.includes('renko') ||
        st.slug.includes('orb') ||
        st.slug.includes('breakout') ||
        st.slug.includes('vwap') ||
        st.slug === 'iron_condor_15d' ||
        isPlaybook5mSlug(st.slug))
    )
      return false;
    return true;
  });

  const hasRefineFilters =
    indexFilter !== 'ANY' || tfFilter !== 'ANY' || applyFilter !== 'ANY' || setupFilter !== 'ANY';

  return (
    <div className="space-y-3.5">
      {/* Top Command Toolbar (Segmented Mode + State + Action) */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="mr-1 text-lg font-bold tracking-tight text-white">Trading Strategies</h1>

          <div className="flex items-center gap-0.5 rounded-lg border border-slate-400/15 bg-[#050C1B]/80 p-0.5 font-mono">
            {([
              { id: 'ALL', label: `ALL ${strategies.length}` },
              { id: 'LIVE', label: `LIVE ${liveCount}` },
              { id: 'PAPER', label: `PAPER ${paperCount}` },
            ] as const).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setModeFilter(tab.id)}
                className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors whitespace-nowrap shrink-0 ${
                  modeFilter === tab.id
                    ? 'bg-emerald-400/18 text-emerald-200 border border-emerald-400/35'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-0.5 rounded-lg border border-slate-400/15 bg-[#050C1B]/80 p-0.5 font-mono">
            {([
              { id: 'ANY', label: 'ANY STATE' },
              { id: 'ACTIVE', label: `ACTIVE ${activeCount}` },
              { id: 'PAUSED', label: `STOPPED ${pausedCount}` },
            ] as const).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setStateFilter(tab.id)}
                className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors whitespace-nowrap shrink-0 ${
                  stateFilter === tab.id
                    ? 'bg-sky-400/15 text-sky-200 border border-sky-400/30'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!marketOpen && (
            <div
              role="status"
              title={marketStatus || 'Outside Mon–Fri 09:15–15:30 IST'}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/25 bg-amber-400/8 px-2.5 py-1 font-mono text-[11px] text-amber-200 whitespace-nowrap"
            >
              <Clock className="h-3.5 w-3.5 text-amber-300" />
              <span>MARKET CLOSED</span>
            </div>
          )}

          <button
            type="button"
            onClick={handleDeployAllPaper}
            disabled={deployingPaper || deployingLive || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-400/35 bg-sky-400/12 px-3 py-1.5 text-xs font-semibold text-sky-200 transition-colors hover:bg-sky-400/20 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5" />
            <span>{deployingPaper ? 'Activating…' : 'Activate All Paper'}</span>
          </button>

          <button
            type="button"
            onClick={handleDeployAllLive}
            disabled={deployingLive || deployingPaper || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-200 transition-colors hover:bg-emerald-500/25 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5" />
            <span>{deployingLive ? 'Activating…' : 'Activate All Live'}</span>
          </button>

          <button
            type="button"
            onClick={() => setImportOpen(true)}
            className="mint-gloss-btn inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold whitespace-nowrap shrink-0"
          >
            <Upload className="h-3.5 w-3.5" />
            <span>Add Python Strategy</span>
          </button>
        </div>
      </div>

      {/* Refine Filter Strip */}
      <div className="glass-panel-subtle flex flex-wrap items-center justify-between gap-2 rounded-lg px-3 py-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <span className="font-mono font-semibold uppercase tracking-wider text-slate-500">REFINE</span>

          <label className="inline-flex items-center gap-1.5 text-slate-400">
            <span>INDEX</span>
            <select
              aria-label="Filter by index"
              value={indexFilter}
              onChange={(e) => setIndexFilter(e.target.value as 'ANY' | 'NIFTY' | 'SENSEX')}
              className="bg-transparent font-mono font-medium text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-[#070E20]">Any</option>
              <option value="NIFTY" className="bg-[#070E20]">NIFTY</option>
              <option value="SENSEX" className="bg-[#070E20]">SENSEX</option>
            </select>
          </label>

          <span className="hidden h-3 w-px bg-slate-400/15 sm:inline-block" />

          <label className="inline-flex items-center gap-1.5 text-slate-400">
            <span>TF</span>
            <select
              aria-label="Filter by timeframe"
              value={tfFilter}
              onChange={(e) => setTfFilter(e.target.value as 'ANY' | '3m' | '5m' | '15m' | '1h')}
              className="bg-transparent font-mono font-medium text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-[#070E20]">Any</option>
              <option value="3m" className="bg-[#070E20]">3m</option>
              <option value="5m" className="bg-[#070E20]">5m</option>
              <option value="15m" className="bg-[#070E20]">15m</option>
              <option value="1h" className="bg-[#070E20]">1h</option>
            </select>
          </label>

          <span className="hidden h-3 w-px bg-slate-400/15 sm:inline-block" />

          <label className="inline-flex items-center gap-1.5 text-slate-400">
            <span>SIDE</span>
            <select
              aria-label="Filter by option side"
              value={applyFilter}
              onChange={(e) => setApplyFilter(e.target.value as 'ANY' | 'BOTH' | 'CE' | 'PE')}
              className="bg-transparent font-mono font-medium text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-[#070E20]">Any</option>
              <option value="BOTH" className="bg-[#070E20]">CE+PE</option>
              <option value="CE" className="bg-[#070E20]">CE</option>
              <option value="PE" className="bg-[#070E20]">PE</option>
            </select>
          </label>

          <span className="hidden h-3 w-px bg-slate-400/15 sm:inline-block" />

          <label className="inline-flex items-center gap-1.5 text-slate-400">
            <span>SETUP</span>
            <select
              aria-label="Filter by setup"
              value={setupFilter}
              onChange={(e) => setSetupFilter(e.target.value as 'ANY' | 'PLAYBOOK' | 'ORB' | 'VWAP' | 'RENKO' | 'CONDOR' | 'CUSTOM')}
              className="bg-transparent font-mono font-medium text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-[#070E20]">Any</option>
              <option value="PLAYBOOK" className="bg-[#070E20]">Playbook 5M</option>
              <option value="ORB" className="bg-[#070E20]">ORB</option>
              <option value="VWAP" className="bg-[#070E20]">VWAP+EMA</option>
              <option value="RENKO" className="bg-[#070E20]">Renko</option>
              <option value="CONDOR" className="bg-[#070E20]">Iron Condor</option>
              <option value="CUSTOM" className="bg-[#070E20]">Custom</option>
            </select>
          </label>
        </div>

        <div className="flex items-center gap-3 font-mono text-slate-400">
          {hasRefineFilters && (
            <button
              type="button"
              onClick={() => {
                setIndexFilter('ANY');
                setTfFilter('ANY');
                setApplyFilter('ANY');
                setSetupFilter('ANY');
              }}
              className="text-emerald-300 hover:text-emerald-200"
            >
              Reset
            </button>
          )}
          <span>{filteredStrategies.length} shown</span>
        </div>
      </div>

      {feedback && (
        <div
          className={`rounded-lg border px-4 py-2.5 text-xs ${
            feedback.type === 'ok'
              ? 'border-emerald-400/30 bg-emerald-400/10 text-emerald-200'
              : 'border-rose-400/30 bg-rose-400/10 text-rose-300'
          }`}
        >
          {feedback.text}
        </div>
      )}

      {loading ? (
        <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-4">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="glass-panel h-72 animate-pulse rounded-xl" />
          ))}
        </div>
      ) : filteredStrategies.length === 0 ? (
        <div className="glass-panel rounded-xl p-10 text-center">
          <p className="text-sm text-slate-300">No strategies match these filters.</p>
          <button
            type="button"
            onClick={() => {
              setModeFilter('ALL');
              setStateFilter('ANY');
              setIndexFilter('ANY');
              setTfFilter('ANY');
              setApplyFilter('ANY');
              setSetupFilter('ANY');
            }}
            className="mt-3 text-xs font-medium text-emerald-300 hover:text-emerald-200"
          >
            Reset all filters
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
          {filteredStrategies.map((st) => {
            const net = st.net_pnl || 0;
            const booked = st.booked_pnl ?? net;
            const openPnl = st.open_pnl ?? 0;
            const openLegs = st.open_legs ?? 0;
            const closedCount = st.closed_count ?? 0;
            const today = st.today_pnl || 0;
            const wins = st.wins ?? 0;
            const losses = st.losses ?? 0;
            const winRate = st.win_rate || 0;
            const totalTrades = st.trades_count || 0;
            const peak = st.peak_pnl ?? Math.max(0, net);
            const low = st.low_pnl ?? Math.min(0, net);
            const expectancy = st.expectancy ?? 0;
            const maxDd = st.max_drawdown ?? 0;
            const todayWins = st.today_wins ?? 0;
            const todayLosses = st.today_losses ?? 0;
            const isPaused = st.mode === 'PAUSED';
            const meta = getStrategyDisplayMeta(st);
            const itmDepth = getItmDepth(st.strike_mode);
            const qty = st.lots * (st.index_symbol === 'NIFTY' ? 65 : 20);
            const totalWL = wins + losses;
            const winBarPct = totalWL > 0 ? Math.round((wins / totalWL) * 100) : 0;

            return (
              <div
                key={st.slug}
                className="glass-panel flex min-w-0 flex-col justify-between rounded-xl p-3 transition-colors hover:border-emerald-400/30"
              >
                <div>
                  {/* Row 1: Index + Status + Separate Paper & Live Activation Buttons */}
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 font-mono text-[10px]">
                      <span className="text-[11px] font-bold text-slate-200">{st.index_symbol}</span>
                      <span
                        className={`rounded px-1.5 py-0.5 font-bold tracking-wider ${
                          isPaused
                            ? 'bg-slate-700/60 text-slate-300'
                            : st.mode === 'LIVE'
                            ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-400/35'
                            : 'bg-sky-500/20 text-sky-300 border border-sky-400/35'
                        }`}
                      >
                        {isPaused ? 'STOPPED' : 'RUNNING'}
                      </span>
                    </div>

                    <div className="flex items-center gap-1 shrink-0 font-mono text-[10px]">
                      <button
                        type="button"
                        aria-label={`Activate Paper for ${st.name}`}
                        aria-pressed={st.mode === 'PAPER'}
                        onClick={() => handleModeChange(st, 'PAPER')}
                        title="Activate Paper trading for this strategy"
                        className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-semibold transition-colors whitespace-nowrap ${
                          st.mode === 'PAPER'
                            ? 'border border-sky-400/50 bg-sky-500/25 text-sky-200'
                            : 'border border-slate-400/20 bg-slate-900/50 text-slate-400 hover:border-sky-400/35 hover:text-sky-200'
                        }`}
                      >
                        <Play className="h-2.5 w-2.5" />
                        <span>Paper</span>
                      </button>

                      <button
                        type="button"
                        aria-label={`Activate Live for ${st.name}`}
                        aria-pressed={st.mode === 'LIVE'}
                        onClick={() => handleModeChange(st, 'LIVE')}
                        title="Activate Live broker trading for this strategy"
                        className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-semibold transition-colors whitespace-nowrap ${
                          st.mode === 'LIVE'
                            ? 'border border-emerald-400/50 bg-emerald-500/25 text-emerald-200'
                            : 'border border-slate-400/20 bg-slate-900/50 text-slate-400 hover:border-emerald-400/35 hover:text-emerald-200'
                        }`}
                      >
                        <Play className="h-2.5 w-2.5" />
                        <span>Live</span>
                      </button>
                    </div>
                  </div>

                  {/* Row 2: Strategy Title + Quiet Unboxed Config Strip with ITM1/2/3 or Delta Selector */}
                  <div className="mt-2">
                    <h2 className="truncate text-sm font-bold tracking-tight text-white">{st.name}</h2>
                    <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-[10.5px] text-slate-400 tabular-nums">
                      {meta.isIronCondor ? (
                        <>
                          <select
                            aria-label={`Short delta for ${st.name}`}
                            value={getCondorDelta(st.strike_mode)}
                            onChange={(e) => handleCondorDeltaChange(st, Number(e.target.value) as CondorDelta)}
                            title="Select short strangle delta tier (with outer protective wings)"
                            className="shrink-0 cursor-pointer rounded border border-slate-400/20 bg-slate-900/60 px-1 py-0.5 font-mono text-[10px] font-semibold text-sky-300 hover:border-sky-400/45 focus:border-emerald-400/50 focus:outline-none"
                          >
                            <option value={10} className="bg-[#070E20]">10Δ</option>
                            <option value={15} className="bg-[#070E20]">15Δ</option>
                            <option value={20} className="bg-[#070E20]">20Δ</option>
                          </select>
                          <span>
                            {(st.timeframe || '15m').toUpperCase()} · {qty}q ·{' '}
                            <span className="text-emerald-300 whitespace-nowrap">+{st.target_pts ?? 45}% TGT</span> ·{' '}
                            <span className="text-slate-300 whitespace-nowrap">
                              {getCondorDelta(st.strike_mode) === 10 ? '3Δ' : '5Δ'} Wings
                            </span>
                          </span>
                        </>
                      ) : (
                        <>
                          <select
                            aria-label={`Strike depth for ${st.name}`}
                            value={itmDepth}
                            onChange={(e) => handleStrikeDepthChange(st, Number(e.target.value) as ItmDepth)}
                            title="Select option strike depth (ATM, ITM1, ITM2, ITM3)"
                            className="shrink-0 cursor-pointer rounded border border-slate-400/20 bg-slate-900/60 px-1 py-0.5 font-mono text-[10px] font-semibold text-sky-300 hover:border-sky-400/45 focus:border-emerald-400/50 focus:outline-none"
                          >
                            <option value={0} className="bg-[#070E20]">ATM</option>
                            <option value={1} className="bg-[#070E20]">ITM1</option>
                            <option value={2} className="bg-[#070E20]">ITM2</option>
                            <option value={3} className="bg-[#070E20]">ITM3</option>
                          </select>
                          <span>
                            {(st.timeframe || '5m').toUpperCase()} · {formatApplyShort(st.apply_on)} · {qty}q ·{' '}
                            {meta.isRenko ? (
                              <span className="text-emerald-300 whitespace-nowrap">{meta.renkoShortLabel}</span>
                            ) : meta.isPlaybook5m ? (
                              <span className="whitespace-nowrap">
                                {(st.target_pts ?? 0) > 0 ? `+${st.target_pts}` : '1.5R'}/
                                {(st.sl_pts ?? 0) > 0 ? `-${st.sl_pts}` : 'Swing'} ·{' '}
                                <span className="text-emerald-300">Trail +1R</span>
                              </span>
                            ) : st.slug === 'orb_30m' && (st.sl_pts ?? 0) <= 0 ? (
                              <span className="whitespace-nowrap">
                                +{st.target_pts ?? 30}/B/O Low · <span className="text-emerald-300">Trail +24</span>
                              </span>
                            ) : meta.isVwapEma ? (
                              <span className="whitespace-nowrap">
                                +{st.target_pts ?? 11}/-{st.sl_pts ?? 12} · <span className="text-emerald-300">Trail BE</span>
                              </span>
                            ) : (
                              <span className="whitespace-nowrap">
                                +{st.target_pts ?? 20}/-{st.sl_pts ?? 10}
                              </span>
                            )}
                          </span>
                        </>
                      )}
                    </div>
                  </div>

                  {/* Row 3: Hero NET P&L */}
                  <div className="mt-2.5 flex items-baseline gap-1.5 tabular-nums">
                    <span
                      className={`font-mono text-2xl leading-tight font-bold tracking-tight ${
                        net > 0 ? 'text-emerald-300' : net < 0 ? 'text-rose-400' : 'text-white'
                      }`}
                    >
                      {formatSignedINR(net)}
                    </span>
                    <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                      NET
                    </span>
                  </div>

                  {/* Row 4: Booked vs Open Split */}
                  <div className="mt-2.5 grid grid-cols-2 gap-2 border-t border-slate-400/12 pt-2 font-mono tabular-nums">
                    <div>
                      <div className="text-[10px] uppercase tracking-wider text-slate-500">BOOKED</div>
                      <div
                        className={`mt-0.5 text-xs font-semibold ${
                          booked > 0 ? 'text-emerald-300' : booked < 0 ? 'text-rose-400' : 'text-slate-200'
                        }`}
                      >
                        {formatSignedINR(booked)}
                      </div>
                      <div className="text-[10px] text-slate-400">{closedCount} closed</div>
                    </div>
                    <div>
                      <div className="text-[10px] uppercase tracking-wider text-slate-500">OPEN</div>
                      <div
                        className={`mt-0.5 text-xs font-semibold ${
                          openPnl > 0 ? 'text-emerald-300' : openPnl < 0 ? 'text-rose-400' : 'text-slate-200'
                        }`}
                      >
                        {formatSignedINR(openPnl)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {openLegs > 0 ? `${openLegs} leg${openLegs > 1 ? 's' : ''}` : 'flat'}
                      </div>
                    </div>
                  </div>

                  {/* Row 5: Peak / Low + Win-Loss Ratio Bar */}
                  <div className="mt-2.5 space-y-1 border-t border-slate-400/12 pt-2 font-mono text-[10px] tabular-nums">
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-emerald-300">▲ peak {formatSignedINR(peak)}</span>
                      <span className="text-rose-400">▼ low {formatSignedINR(low)}</span>
                    </div>

                    <div className="flex h-1 w-full overflow-hidden rounded-full bg-slate-700/50">
                      {totalWL > 0 && (
                        <>
                          <div className="h-full bg-emerald-400" style={{ width: `${winBarPct}%` }} />
                          <div className="h-full bg-rose-500" style={{ width: `${100 - winBarPct}%` }} />
                        </>
                      )}
                    </div>

                    <div className="flex items-center justify-between text-slate-400">
                      <span>
                        {wins}W / {losses}L · {winRate.toFixed(0)}% win
                      </span>
                      <span>{totalTrades} trades</span>
                    </div>
                  </div>

                  {/* Row 6: Today / Per Trade / Max DD */}
                  <div className="mt-2.5 grid grid-cols-3 gap-1.5 border-t border-slate-400/12 pt-2 font-mono tabular-nums">
                    <div>
                      <div className="text-[9px] uppercase tracking-wider text-slate-500">TODAY</div>
                      <div
                        className={`mt-0.5 text-[11px] font-semibold ${
                          today > 0 ? 'text-emerald-300' : today < 0 ? 'text-rose-400' : 'text-slate-200'
                        }`}
                      >
                        {formatSignedINR(today)}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {todayWins}W/{todayLosses}L
                      </div>
                    </div>
                    <div>
                      <div className="text-[9px] uppercase tracking-wider text-slate-500">PER TRADE</div>
                      <div
                        className={`mt-0.5 text-[11px] font-semibold ${
                          expectancy > 0 ? 'text-emerald-300' : expectancy < 0 ? 'text-rose-400' : 'text-slate-200'
                        }`}
                      >
                        {formatSignedINR(expectancy)}
                      </div>
                      <div className="text-[10px] text-slate-400">booked avg</div>
                    </div>
                    <div>
                      <div className="text-[9px] uppercase tracking-wider text-slate-500">MAX DD</div>
                      <div className="mt-0.5 text-[11px] font-semibold text-rose-400">
                        {maxDd < 0 ? formatSignedINR(maxDd) : formatINR(0)}
                      </div>
                      <div className="text-[10px] text-slate-400">{formatINR(st.max_daily_loss ?? 2600)} cap</div>
                    </div>
                  </div>
                </div>

                {/* Row 7: Quiet Footer + Compact Single-Line Actions */}
                <div className="mt-2.5 flex items-center justify-between gap-1 border-t border-slate-400/12 pt-2">
                  <div className="flex items-center gap-1 shrink-0">
                    {!isPaused ? (
                      <button
                        type="button"
                        onClick={() => handleModeChange(st, 'PAUSED')}
                        title="Pause strategy"
                        aria-label={`Pause ${st.name}`}
                        className="inline-flex h-7 items-center gap-1 rounded-md border border-slate-400/15 bg-slate-900/50 px-1.5 text-[11px] font-medium text-slate-200 hover:border-slate-300/35 hover:text-white whitespace-nowrap"
                      >
                        <Pause className="h-3 w-3 text-emerald-300" />
                        <span>Pause</span>
                      </button>
                    ) : (
                      <span className="inline-flex h-7 items-center rounded-md border border-slate-400/12 bg-slate-900/40 px-2 font-mono text-[10px] text-slate-400 whitespace-nowrap">
                        Paused
                      </span>
                    )}

                    <button
                      type="button"
                      onClick={() => handleRunScan(st, false)}
                      disabled={!marketOpen}
                      title={!marketOpen ? marketStatus || 'Market is closed' : 'Check signal now'}
                      aria-label={`Check signal for ${st.name}`}
                      className="inline-flex h-7 w-6.5 items-center justify-center rounded-md border border-slate-400/15 bg-slate-900/50 text-slate-300 hover:border-slate-300/35 hover:text-white disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      <RefreshCw className="h-3 w-3" />
                    </button>
                  </div>

                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() => onOpenBacktest(st.slug)}
                      title="Backtest"
                      aria-label={`Backtest ${st.name}`}
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-slate-400/15 bg-slate-900/50 px-1.5 text-[11px] font-medium text-slate-200 hover:border-slate-300/35 hover:text-white whitespace-nowrap"
                    >
                      <History className="h-3 w-3 text-slate-400" />
                      <span>Test</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => onOpenReport(st.slug)}
                      title="Performance Report"
                      aria-label={`Report for ${st.name}`}
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-emerald-400/30 bg-emerald-400/12 px-1.5 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-400/20 whitespace-nowrap"
                    >
                      <BarChart3 className="h-3 w-3 text-emerald-300" />
                      <span>Report</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => setEditing({ ...st })}
                      title="Strategy Settings"
                      aria-label={`Settings for ${st.name}`}
                      className="inline-flex h-7 w-6.5 items-center justify-center rounded-md border border-slate-400/15 bg-slate-900/50 text-slate-300 hover:border-emerald-400/40 hover:text-white"
                    >
                      <SlidersHorizontal className="h-3 w-3" />
                    </button>

                    <button
                      type="button"
                      onClick={() => setDeletingTarget(st)}
                      title="Delete Strategy"
                      aria-label={`Delete ${st.name}`}
                      className="inline-flex h-7 w-6.5 items-center justify-center rounded-md border border-slate-400/15 bg-slate-900/50 text-slate-400 hover:border-rose-400/45 hover:bg-rose-500/10 hover:text-rose-300"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                </div>
              </div>
            );
          })}

          {/* Add Python File Card */}
          <button
            type="button"
            onClick={() => setImportOpen(true)}
            className="glass-panel-subtle flex min-h-[268px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-400/25 p-5 text-center transition-colors hover:border-emerald-400/50 hover:bg-emerald-400/5"
          >
            <Upload className="h-6 w-6 text-emerald-300" />
            <div className="mt-3 text-xs font-semibold text-white">Add Python Strategy</div>
            <div className="mt-1 font-mono text-[11px] text-slate-400">Upload .py script</div>
          </button>
        </div>
      )}

      {/* Edit Strategy Modal */}
      {editing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#020612]/80 backdrop-blur-sm p-4">
          <div className="glass-panel max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-xl p-6 text-[#EBF2FF]">
            <div className="flex items-center justify-between border-b border-slate-400/15 pb-4">
              <div>
                <h3 className="text-lg font-semibold text-white">{editing.name}</h3>
                <p className="mt-0.5 text-xs text-slate-400">
                  Adjust trade rules, safety limits, or Python logic ({editing.filename})
                </p>
              </div>
              <button
                type="button"
                onClick={() => setEditing(null)}
                aria-label="Close strategy editor"
                className="rounded-md p-1.5 text-slate-400 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSaveEdit} className="mt-5 space-y-5">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label htmlFor="edit-index" className="mb-1 block text-xs text-slate-400">Market</label>
                  <select
                    id="edit-index"
                    value={editing.index_symbol}
                    onChange={(e) => setEditing({ ...editing, index_symbol: e.target.value as 'NIFTY' | 'SENSEX' })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 text-xs text-white"
                  >
                    <option value="NIFTY" className="bg-[#070E20]">NIFTY</option>
                    <option value="SENSEX" className="bg-[#070E20]">SENSEX</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-apply-on" className="mb-1 block text-xs text-slate-400">Options to Trade</label>
                  <select
                    id="edit-apply-on"
                    value={editing.apply_on || 'BOTH'}
                    onChange={(e) => setEditing({ ...editing, apply_on: e.target.value as 'BOTH' | 'CE' | 'PE' })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 text-xs text-white"
                  >
                    <option value="BOTH" className="bg-[#070E20]">Call &amp; Put</option>
                    <option value="CE" className="bg-[#070E20]">Call Only (CE)</option>
                    <option value="PE" className="bg-[#070E20]">Put Only (PE)</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-timeframe" className="mb-1 block text-xs text-slate-400">Candle Time</label>
                  <select
                    id="edit-timeframe"
                    value={editing.timeframe || '5m'}
                    onChange={(e) => setEditing({ ...editing, timeframe: e.target.value })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
                  >
                    <option value="3m" className="bg-[#070E20]">3 min</option>
                    <option value="5m" className="bg-[#070E20]">5 min</option>
                    <option value="15m" className="bg-[#070E20]">15 min</option>
                    <option value="1h" className="bg-[#070E20]">1 hour</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-lots" className="mb-1 block text-xs text-slate-400">Lots</label>
                  <input
                    id="edit-lots"
                    type="number"
                    min={1}
                    max={100}
                    value={editing.lots}
                    onChange={(e) => setEditing({ ...editing, lots: Math.max(1, Number(e.target.value) || 1) })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-target-pts" className="mb-1 block text-xs text-slate-400">
                    {editing.slug === 'iron_condor_15d'
                      ? 'Profit Target (% Credit)'
                      : `Profit Target (Pts${editing.slug.includes('renko') ? ', 0 = Red Close' : isPlaybook5mSlug(editing.slug) ? ', 0 = 1.5R' : ''})`}
                  </label>
                  <input
                    id="edit-target-pts"
                    type="number"
                    min={editing.slug === 'iron_condor_15d' ? 15 : 0}
                    max={editing.slug === 'iron_condor_15d' ? 90 : undefined}
                    value={editing.target_pts ?? (editing.slug === 'iron_condor_15d' ? 45 : 20)}
                    onChange={(e) =>
                      setEditing({
                        ...editing,
                        target_pts: e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)),
                      })
                    }
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-emerald-300"
                  />
                </div>
                <div>
                  <label htmlFor="edit-sl-pts" className="mb-1 block text-xs text-slate-400">
                    {editing.slug === 'iron_condor_15d'
                      ? 'Stop Loss Rule'
                      : `Stop Loss (Pts${editing.slug.includes('renko') ? ', 0 = Red Close' : editing.slug === 'orb_30m' ? ', 0 = Breakout Low' : isPlaybook5mSlug(editing.slug) ? ', 0 = Swing Low' : ''})`}
                  </label>
                  {editing.slug === 'iron_condor_15d' ? (
                    <div
                      id="edit-sl-pts"
                      className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-rose-400"
                    >
                      Short Breach + Wings
                    </div>
                  ) : (
                    <input
                      id="edit-sl-pts"
                      type="number"
                      min={0}
                      value={editing.sl_pts ?? 10}
                      onChange={(e) =>
                        setEditing({
                          ...editing,
                          sl_pts: e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)),
                        })
                      }
                      className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-rose-400"
                    />
                  )}
                </div>
                <div>
                  <label htmlFor="edit-force-exit" className="mb-1 block text-xs text-slate-400">Auto-Exit Time</label>
                  <input
                    id="edit-force-exit"
                    type="text"
                    value={editing.force_exit_time || '15:10'}
                    onChange={(e) => setEditing({ ...editing, force_exit_time: e.target.value })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-max-trades" className="mb-1 block text-xs text-slate-400">Max Trades / Day (1–2)</label>
                  <input
                    id="edit-max-trades"
                    type="number"
                    min={1}
                    max={2}
                    value={Math.min(2, editing.max_trades_per_day ?? 2)}
                    onChange={(e) =>
                      setEditing({
                        ...editing,
                        max_trades_per_day: Math.min(2, Math.max(1, Number(e.target.value) || 2)),
                      })
                    }
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-ntz-start" className="mb-1 block text-xs text-slate-400">Skip From (IST)</label>
                  <input
                    id="edit-ntz-start"
                    type="text"
                    value={editing.no_trade_start || '11:00'}
                    onChange={(e) => setEditing({ ...editing, no_trade_start: e.target.value })}
                    placeholder="11:00"
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-ntz-end" className="mb-1 block text-xs text-slate-400">Skip Until (IST)</label>
                  <input
                    id="edit-ntz-end"
                    type="text"
                    value={editing.no_trade_end || '13:00'}
                    onChange={(e) => setEditing({ ...editing, no_trade_end: e.target.value })}
                    placeholder="13:00"
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-strike-mode" className="mb-1 block text-xs text-slate-400">
                    {editing.slug === 'iron_condor_15d' ? 'Short Strike Delta' : 'Strike Depth'}
                  </label>
                  {editing.slug === 'iron_condor_15d' ? (
                    <select
                      id="edit-strike-mode"
                      value={getCondorDelta(editing.strike_mode)}
                      onChange={(e) =>
                        setEditing({
                          ...editing,
                          strike_mode: withCondorDelta(Number(e.target.value) as CondorDelta),
                        })
                      }
                      className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-sky-300"
                    >
                      <option value={10} className="bg-[#070E20]">10Δ Short / 3Δ Wings</option>
                      <option value={15} className="bg-[#070E20]">15Δ Short / 5Δ Wings</option>
                      <option value={20} className="bg-[#070E20]">20Δ Short / 5Δ Wings</option>
                    </select>
                  ) : (
                    <select
                      id="edit-strike-mode"
                      value={getItmDepth(editing.strike_mode)}
                      onChange={(e) =>
                        setEditing({
                          ...editing,
                          strike_mode: withItmDepth(editing.strike_mode, editing.slug, Number(e.target.value) as ItmDepth),
                        })
                      }
                      className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-sky-300"
                    >
                      <option value={0} className="bg-[#070E20]">ATM (Spot Strike)</option>
                      <option value={1} className="bg-[#070E20]">ITM1 (1st ITM)</option>
                      <option value={2} className="bg-[#070E20]">ITM2 (2nd ITM)</option>
                      <option value={3} className="bg-[#070E20]">ITM3 (3rd ITM)</option>
                    </select>
                  )}
                </div>
                <div>
                  <label htmlFor="edit-max-loss" className="mb-1 block text-xs text-slate-400">Daily Loss Limit (₹)</label>
                  <input
                    id="edit-max-loss"
                    type="number"
                    min={100}
                    step={100}
                    value={editing.max_daily_loss ?? 2600}
                    onChange={(e) => setEditing({ ...editing, max_daily_loss: Number(e.target.value) || 2600 })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-emerald-300"
                  />
                </div>
                <div className="sm:col-span-4 rounded-lg border border-slate-400/12 bg-[#050C1B]/65 px-3 py-2 text-[11px] text-slate-400">
                  {editing.slug === 'iron_condor_15d'
                    ? 'Iron Condor Rule: Buys 5Δ outer protective wings BEFORE selling 15Δ short CE & PE when >= 1.5 DTE remain. Exits on +% credit target, spot short-strike breach, max loss cap, or expiry 15:10 IST.'
                    : 'Daily Rule: Max 2 trades/day. Stops after the 1st Target hit; allows a 2nd trade on a valid setup only if the 1st hits Stop-Loss, then stops for the day.'}
                </div>
              </div>

              <div>
                <label htmlFor="edit-code" className="mb-1 block text-xs text-slate-400">Python Strategy Script</label>
                <textarea
                  id="edit-code"
                  rows={9}
                  value={editing.code_text}
                  onChange={(e) => setEditing({ ...editing, code_text: e.target.value })}
                  className="glass-input w-full rounded-lg p-3 font-mono text-xs text-slate-200"
                />
              </div>

              <div className="flex items-center justify-between gap-3 border-t border-slate-400/15 pt-4">
                <button
                  type="button"
                  onClick={() => {
                    const target = editing;
                    setEditing(null);
                    setDeletingTarget(target);
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/30 bg-rose-500/10 px-3.5 py-2 text-xs font-medium text-rose-300 hover:border-rose-400/50 hover:bg-rose-500/20"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>Delete Strategy</span>
                </button>
                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => setEditing(null)}
                    className="rounded-lg border border-slate-400/20 bg-slate-900/50 px-4 py-2 text-xs font-medium text-slate-300 hover:text-white"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    className="mint-gloss-btn rounded-lg px-5 py-2 text-xs font-semibold"
                  >
                    Save Settings
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Add Python Strategy Modal */}
      {importOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#020612]/80 backdrop-blur-sm p-4">
          <div className="glass-panel max-h-[92vh] w-full max-w-xl overflow-y-auto rounded-xl p-6 text-[#EBF2FF]">
            <div className="flex items-center justify-between border-b border-slate-400/15 pb-4">
              <div>
                <h3 className="text-lg font-semibold text-white">Add Python Strategy</h3>
                <p className="mt-0.5 text-xs text-slate-400">
                  Upload a .py script or paste your rules below. Starts safely in Paper mode.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setImportOpen(false)}
                aria-label="Close import modal"
                className="rounded-md p-1.5 text-slate-400 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <form onSubmit={handleImportSubmit} className="mt-5 space-y-4">
              <div>
                <label className="mb-1.5 block text-xs text-slate-300">Choose a .py file from your computer (optional)</label>
                <input
                  type="file"
                  accept=".py"
                  onChange={handleFileUpload}
                  className="block w-full text-xs text-slate-400 file:mr-3 file:rounded-md file:border-0 file:bg-emerald-400/15 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-emerald-200"
                />
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">File Name (.py)</label>
                  <input
                    type="text"
                    value={impFilename}
                    onChange={(e) => setImpFilename(e.target.value)}
                    placeholder="my_strategy.py"
                    required
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Strategy Name</label>
                  <input
                    type="text"
                    value={impName}
                    onChange={(e) => setImpName(e.target.value)}
                    placeholder="My Nifty Breakout"
                    className="glass-input w-full rounded-lg px-3 py-2 text-xs text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Market</label>
                  <select
                    value={impIndex}
                    onChange={(e) => setImpIndex(e.target.value as 'NIFTY' | 'SENSEX')}
                    className="glass-input w-full rounded-lg px-3 py-2 text-xs text-white"
                  >
                    <option value="NIFTY" className="bg-[#070E20]">NIFTY</option>
                    <option value="SENSEX" className="bg-[#070E20]">SENSEX</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="imp-strike-depth" className="mb-1 block text-xs text-slate-400">Strike Depth</label>
                  <select
                    id="imp-strike-depth"
                    value={impStrikeDepth}
                    onChange={(e) => setImpStrikeDepth(Number(e.target.value) as ItmDepth)}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-sky-300"
                  >
                    <option value={0} className="bg-[#070E20]">ATM</option>
                    <option value={1} className="bg-[#070E20]">ITM1</option>
                    <option value={2} className="bg-[#070E20]">ITM2</option>
                    <option value={3} className="bg-[#070E20]">ITM3</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Candle Time</label>
                  <select
                    value={impTimeframe}
                    onChange={(e) => setImpTimeframe(e.target.value as '3m' | '5m' | '15m' | '1h')}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 text-xs text-white"
                  >
                    <option value="3m" className="bg-[#070E20]">3 min</option>
                    <option value="5m" className="bg-[#070E20]">5 min</option>
                    <option value="15m" className="bg-[#070E20]">15 min</option>
                    <option value="1h" className="bg-[#070E20]">1 hour</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Options</label>
                  <select
                    value={impApplyOn}
                    onChange={(e) => setImpApplyOn(e.target.value as 'BOTH' | 'CE' | 'PE')}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 text-xs text-white"
                  >
                    <option value="BOTH" className="bg-[#070E20]">Call &amp; Put</option>
                    <option value="CE" className="bg-[#070E20]">Call Only</option>
                    <option value="PE" className="bg-[#070E20]">Put Only</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Lots</label>
                  <input
                    type="number"
                    min={1}
                    value={impLots}
                    onChange={(e) => setImpLots(Math.max(1, Number(e.target.value) || 1))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Target (Pts)</label>
                  <input
                    type="number"
                    min={0}
                    value={impTargetPts}
                    onChange={(e) => setImpTargetPts(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-emerald-300"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Stop Loss (Pts)</label>
                  <input
                    type="number"
                    min={0}
                    value={impSlPts}
                    onChange={(e) => setImpSlPts(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-rose-400"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Exit Time</label>
                  <input
                    type="text"
                    value={impExitTime}
                    onChange={(e) => setImpExitTime(e.target.value)}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Max Trades (1–2)</label>
                  <input
                    type="number"
                    min={1}
                    max={2}
                    value={Math.min(2, impMaxTrades)}
                    onChange={(e) => setImpMaxTrades(Math.min(2, Math.max(1, Number(e.target.value) || 2)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Skip Hours</label>
                  <div className="flex items-center gap-1">
                    <input
                      type="text"
                      value={impNtzStart}
                      onChange={(e) => setImpNtzStart(e.target.value)}
                      className="glass-input w-1/2 rounded-lg px-2 py-1.5 font-mono text-[11px] text-white"
                    />
                    <input
                      type="text"
                      value={impNtzEnd}
                      onChange={(e) => setImpNtzEnd(e.target.value)}
                      className="glass-input w-1/2 rounded-lg px-2 py-1.5 font-mono text-[11px] text-white"
                    />
                  </div>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Loss Limit (₹)</label>
                  <input
                    type="number"
                    min={100}
                    step={100}
                    value={impMaxLoss}
                    onChange={(e) => setImpMaxLoss(Number(e.target.value) || 2600)}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-emerald-300"
                  />
                </div>
                <div className="col-span-2 sm:col-span-4 rounded-lg border border-slate-400/12 bg-[#050C1B]/65 px-3 py-2 text-[11px] text-slate-400">
                  Daily Rule: Automatically applies max 2 trades/day (stops on 1st Target; takes 2nd on valid setup only after 1st SL, then stops).
                </div>
              </div>

              <div>
                <label className="mb-1 block text-xs text-slate-400">Python Script</label>
                <textarea
                  rows={7}
                  value={impCode}
                  onChange={(e) => setImpCode(e.target.value)}
                  className="glass-input w-full rounded-lg p-3 font-mono text-xs text-slate-200"
                />
              </div>

              <div className="flex justify-end gap-3 border-t border-slate-400/15 pt-4">
                <button
                  type="button"
                  onClick={() => setImportOpen(false)}
                  className="rounded-lg border border-slate-400/20 bg-slate-900/50 px-4 py-2 text-xs font-medium text-slate-300"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="mint-gloss-btn rounded-lg px-5 py-2 text-xs font-semibold"
                >
                  Add in Paper Mode
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Delete Strategy Confirmation Modal */}
      {deletingTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="delete-strategy-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-[#020612]/80 backdrop-blur-sm p-4"
        >
          <div className="glass-panel w-full max-w-md rounded-xl p-6 text-[#EBF2FF]">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-rose-400/30 bg-rose-500/15 text-rose-300">
                  <Trash2 className="h-4 w-4" />
                </div>
                <div>
                  <h3 id="delete-strategy-title" className="text-base font-semibold text-white">
                    Delete {deletingTarget.name}?
                  </h3>
                  <p className="mt-0.5 font-mono text-[11px] text-slate-400">
                    {deletingTarget.filename} · {deletingTarget.mode}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => !deletingBusy && setDeletingTarget(null)}
                aria-label="Close delete confirmation"
                className="rounded-md p-1 text-slate-400 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <p className="mt-4 text-xs leading-relaxed text-slate-300">
              This removes <span className="font-semibold text-white">{deletingTarget.name}</span> from your Strategies desk and stops it from running. Closed trade history and P&amp;L logs remain preserved.
            </p>

            <div className="mt-5 flex justify-end gap-2.5 border-t border-slate-400/15 pt-4">
              <button
                type="button"
                disabled={deletingBusy}
                onClick={() => setDeletingTarget(null)}
                className="rounded-lg border border-slate-400/20 bg-slate-900/50 px-4 py-2 text-xs font-medium text-slate-300 hover:text-white disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deletingBusy}
                onClick={handleDeleteStrategy}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/40 bg-rose-500/20 px-4 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-500/30 disabled:opacity-50"
              >
                <Trash2 className="h-3.5 w-3.5" />
                <span>{deletingBusy ? 'Deleting...' : 'Delete Strategy'}</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
