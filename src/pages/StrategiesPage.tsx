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
  Download,
} from 'lucide-react';
import { apiDownload, apiRequest } from '../api/client';
import { StrategyRecord } from '../types/trading';
import { formatINR, formatSignedINR } from '../utils/formatting';
import {
  formatStrikeLabel,
  formatTrailShort,
  getItmDepth,
  getPlaybookRLabel,
  getPlaybookTrailBadge,
  getStrategyDisplayMeta,
  isPlaybook5mSlug,
  ItmDepth,
  patchStrategyList,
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

const normalizeTimeInput = (raw: string | undefined, fallback = ''): string => {
  if (raw === undefined || raw === null) return fallback;
  const txt = raw.trim().toLowerCase();
  if (!txt) return '';
  const isPm = txt.includes('pm');
  const isAm = txt.includes('am');
  const cleaned = txt.replace(/ist|am|pm/g, '').trim().replace(/[.-]/g, ':');
  const parts = cleaned.split(':').filter((p) => p.trim() !== '');
  if (parts.length === 0 || !/^\d+$/.test(parts[0])) return raw.trim();
  let hh = Number(parts[0]);
  const mm = parts.length >= 2 && /^\d+$/.test(parts[1].slice(0, 2)) ? Number(parts[1].slice(0, 2)) : 0;
  if (isPm && hh < 12) hh += 12;
  if (isAm && hh === 12) hh = 0;
  if (hh < 0 || hh > 23 || mm < 0 || mm > 59) return raw.trim();
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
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
  const [deployingLivePaper, setDeployingLivePaper] = useState(false);
  const [modeFilter, setModeFilter] = useState<'ALL' | 'LIVE' | 'LIVE_PAPER' | 'PAPER'>('ALL');
  const [stateFilter, setStateFilter] = useState<'ANY' | 'ACTIVE' | 'PAUSED'>('ANY');
  const [indexFilter, setIndexFilter] = useState<'ANY' | 'NIFTY' | 'SENSEX'>('ANY');
  const [tfFilter, setTfFilter] = useState<'ANY' | '3m' | '5m' | '15m' | '1h'>('ANY');
  const [applyFilter, setApplyFilter] = useState<'ANY' | 'BOTH' | 'CE' | 'PE'>('ANY');
  const [setupFilter, setSetupFilter] = useState<'ANY' | 'PLAYBOOK' | 'ORB' | 'CUSTOM'>('ANY');

  const [editing, setEditing] = useState<StrategyRecord | null>(null);
  const [editNums, setEditNums] = useState<{
    lots: string;
    target_pts: string;
    sl_pts: string;
    trail_trigger_pts: string;
    trail_dist_pts: string;
    max_trades_per_day: string;
    max_daily_loss: string;
  }>({
    lots: '1',
    target_pts: '20',
    sl_pts: '10',
    trail_trigger_pts: '0',
    trail_dist_pts: '0',
    max_trades_per_day: '2',
    max_daily_loss: '1000',
  });
  const [savingEdit, setSavingEdit] = useState(false);
  const [deletingTarget, setDeletingTarget] = useState<StrategyRecord | null>(null);
  const [deletingBusy, setDeletingBusy] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [exportingAll, setExportingAll] = useState(false);
  const [exportingSlug, setExportingSlug] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const openEditModal = (st: StrategyRecord) => {
    setEditing({ ...st });
    setEditNums({
      lots: String(st.lots ?? 1),
      target_pts: String(st.target_pts ?? 20),
      sl_pts: String(st.sl_pts ?? 10),
      trail_trigger_pts: String(st.trail_trigger_pts ?? 0),
      trail_dist_pts: String(st.trail_dist_pts ?? 0),
      max_trades_per_day: String(Math.min(2, Math.max(1, st.max_trades_per_day ?? 2))),
      max_daily_loss: String(st.max_daily_loss ?? 1000),
    });
  };

  const [impFilename, setImpFilename] = useState('');
  const [impName, setImpName] = useState('');
  const [impIndex, setImpIndex] = useState<'NIFTY' | 'SENSEX'>('NIFTY');
  const [impStrikeDepth, setImpStrikeDepth] = useState<ItmDepth>(1);
  const [impTimeframe, setImpTimeframe] = useState<'3m' | '5m' | '15m' | '1h'>('5m');
  const [impApplyOn, setImpApplyOn] = useState<'BOTH' | 'CE' | 'PE'>('BOTH');
  const [impLots, setImpLots] = useState(1);
  const [impTargetPts, setImpTargetPts] = useState(20);
  const [impSlPts, setImpSlPts] = useState(10);
  const [impTrailTrigger, setImpTrailTrigger] = useState(0);
  const [impTrailDist, setImpTrailDist] = useState(0);
  const [impExitTime, setImpExitTime] = useState('15:10');
  const [impMaxTrades, setImpMaxTrades] = useState(2);
  const [impNtzStart, setImpNtzStart] = useState('11:00');
  const [impNtzEnd, setImpNtzEnd] = useState('12:30');
  const [impMaxLoss, setImpMaxLoss] = useState(1000);
  const [impCode, setImpCode] = useState(
    `def evaluate_signal(option_candles, indicators, params):\n    if len(option_candles) < 3:\n        return None\n    if option_candles[-1]["close"] > option_candles[-2]["high"]:\n        return {"side": "BUY", "reason": "Option 2-bar breakout"}\n    return None\n`
  );

  const loadStrategies = async (showSkeleton = false) => {
    if (showSkeleton) {
      setLoading(true);
    }
    try {
      const res = await apiRequest<{ strategies: StrategyRecord[] }>('/api/strategies');
      setStrategies(res.strategies);
    } finally {
      if (showSkeleton) {
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    void loadStrategies(true);
  }, []);

  useEffect(() => {
    if (!feedback) return;
    const timer = window.setTimeout(() => {
      setFeedback(null);
    }, 4000);
    return () => window.clearTimeout(timer);
  }, [feedback]);

  const handleDeployAllPaper = async () => {
    setDeployingPaper(true);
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
      await loadStrategies(false);
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not deploy paper strategies' });
    } finally {
      setDeployingPaper(false);
    }
  };

  const handleDeployAllLive = async () => {
    setDeployingLive(true);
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
      await loadStrategies(false);
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not activate live strategies' });
    } finally {
      setDeployingLive(false);
    }
  };

  const handleDeployAllLivePaper = async () => {
    setDeployingLivePaper(true);
    try {
      const res = await apiRequest<{
        ok: boolean;
        deployed_count: number;
        broker_name: string;
        auto_engine_enabled: boolean;
        market_open: boolean;
        market_status: string;
      }>('/api/strategies/deploy-live-paper', { method: 'POST', body: '{}' });
      setFeedback({
        type: 'ok',
        text: `Activated all ${res.deployed_count} strategies in LIVE + PAPER mode via ${res.broker_name} · Auto-Engine ON${
          res.market_open ? ' (live + paper routing active)' : ` (${res.market_status})`
        }.`,
      });
      await loadStrategies(false);
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not activate Live + Paper strategies' });
    } finally {
      setDeployingLivePaper(false);
    }
  };

  const handleModeChange = async (st: StrategyRecord, nextMode: 'LIVE' | 'PAPER' | 'LIVE_PAPER' | 'PAUSED') => {
    const prevMode = st.mode;
    setStrategies((prev) => patchStrategyList(prev, st.slug, { mode: nextMode }));
    try {
      await apiRequest(`/api/strategies/${st.slug}`, {
        method: 'PATCH',
        body: JSON.stringify({ mode: nextMode }),
      });
      setFeedback({
        type: 'ok',
        text:
          nextMode === 'LIVE_PAPER'
            ? `${st.name} activated in LIVE + PAPER mode (routes real broker orders + mirrored paper book).`
            : nextMode === 'LIVE'
            ? `${st.name} activated in LIVE mode (routes real broker orders).`
            : nextMode === 'PAPER'
            ? `${st.name} activated in PAPER mode.`
            : `${st.name} paused.`,
      });
      await loadStrategies(false);
      onRefreshParent();
    } catch (err) {
      setStrategies((prev) => patchStrategyList(prev, st.slug, { mode: prevMode }));
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not change mode' });
    }
  };

  const handleStrikeDepthChange = async (st: StrategyRecord, nextDepth: ItmDepth) => {
    const prevStrikeMode = st.strike_mode;
    const nextStrikeMode = withItmDepth(st.strike_mode, st.slug, nextDepth);
    setStrategies((prev) => patchStrategyList(prev, st.slug, { strike_mode: nextStrikeMode }));
    try {
      await apiRequest(`/api/strategies/${st.slug}`, {
        method: 'PATCH',
        body: JSON.stringify({ strike_mode: nextStrikeMode }),
      });
      setFeedback({
        type: 'ok',
        text: `${st.name} strike set to ${formatStrikeLabel(nextDepth)}.`,
      });
      await loadStrategies(false);
      onRefreshParent();
    } catch (err) {
      setStrategies((prev) => patchStrategyList(prev, st.slug, { strike_mode: prevStrikeMode }));
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not change strike depth' });
    }
  };

  const handleRunScan = async (st: StrategyRecord, forceExecute: boolean) => {
    setFeedback(null);
    try {
      const res = await apiRequest<{
        triggered: boolean;
        signal?: string;
        contract?: string;
        message?: string;
        modes_executed?: string[];
      }>(
        `/api/strategies/${st.slug}/scan`,
        { method: 'POST', body: JSON.stringify({ force_execute: forceExecute }) }
      );
      const legSummary = res.contract || (res.signal ? `BUY ${res.signal}` : 'order');
      const modeLabel =
        res.modes_executed && res.modes_executed.length > 0
          ? res.modes_executed.join(' + ')
          : st.mode === 'LIVE_PAPER'
          ? 'LIVE + PAPER'
          : st.mode.toLowerCase();
      setFeedback({
        type: 'ok',
        text: res.triggered
          ? `${st.name} placed a ${modeLabel} ${legSummary} on live ${st.index_symbol} prices.`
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
    if (!editing || savingEdit) return;
    const lotsVal = Math.max(1, Math.min(100, Math.round(Number(editNums.lots) || 1)));
    const targetVal = editNums.target_pts.trim() === '' ? 0 : Math.max(0, Number(editNums.target_pts) || 0);
    const slVal = editNums.sl_pts.trim() === '' ? 0 : Math.max(0, Number(editNums.sl_pts) || 0);
    const trailTrigVal =
      editNums.trail_trigger_pts.trim() === '' ? 0 : Math.max(0, Math.min(500, Number(editNums.trail_trigger_pts) || 0));
    const trailDistVal =
      editNums.trail_dist_pts.trim() === '' ? 0 : Math.max(0, Math.min(500, Number(editNums.trail_dist_pts) || 0));
    const maxTradesVal = Math.min(2, Math.max(1, Math.round(Number(editNums.max_trades_per_day) || 2)));
    const maxLossVal = Math.max(100, Number(editNums.max_daily_loss) || 1000);
    const cleanName = editing.name.trim() || editing.slug;
    const cleanExitTime = normalizeTimeInput(editing.force_exit_time, '15:10') || '15:10';
    const rawNtzStart = String(editing.no_trade_start ?? '').trim();
    const rawNtzEnd = String(editing.no_trade_end ?? '').trim();
    const cleanNtzStart = normalizeTimeInput(rawNtzStart, '');
    const cleanNtzEnd = normalizeTimeInput(rawNtzEnd, '');
    if ((rawNtzStart && !/^\d{2}:\d{2}$/.test(cleanNtzStart)) || (rawNtzEnd && !/^\d{2}:\d{2}$/.test(cleanNtzEnd))) {
      setFeedback({ type: 'err', text: 'Skip hours must be valid 24h HH:MM times (e.g. 11:00 and 12:30).' });
      return;
    }
    if (Boolean(cleanNtzStart) !== Boolean(cleanNtzEnd)) {
      setFeedback({ type: 'err', text: 'Enter both Skip From and Skip Until times, or leave both empty.' });
      return;
    }
    const slugEditing = editing.slug;

    setSavingEdit(true);
    try {
      const res = await apiRequest<{ strategy: StrategyRecord }>(`/api/strategies/${slugEditing}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: cleanName,
          description: editing.description,
          mode: editing.mode,
          lots: lotsVal,
          target_pts: targetVal,
          sl_pts: slVal,
          trail_trigger_pts: trailTrigVal,
          trail_dist_pts: trailDistVal,
          apply_on: editing.apply_on || 'BOTH',
          strike_mode: editing.strike_mode || withItmDepth(undefined, slugEditing, 1),
          timeframe: editing.timeframe || '5m',
          force_exit_time: cleanExitTime,
          max_trades_per_day: maxTradesVal,
          no_trade_start: cleanNtzStart,
          no_trade_end: cleanNtzEnd,
          max_daily_loss: maxLossVal,
          index_symbol: editing.index_symbol,
          code_text: editing.code_text,
        }),
      });
      if (res?.strategy) {
        setStrategies((prev) => patchStrategyList(prev, slugEditing, res.strategy));
      }
      setEditing(null);
      setFeedback({ type: 'ok', text: `Saved settings for ${cleanName}.` });
      await loadStrategies(false);
      onRefreshParent();
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not save settings' });
    } finally {
      setSavingEdit(false);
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
          trail_trigger_pts: impTrailTrigger,
          trail_dist_pts: impTrailDist,
          force_exit_time: normalizeTimeInput(impExitTime, '15:10') || '15:10',
          max_trades_per_day: impMaxTrades,
          no_trade_start: normalizeTimeInput(impNtzStart, ''),
          no_trade_end: normalizeTimeInput(impNtzEnd, ''),
          max_daily_loss: impMaxLoss,
          code_text: impCode,
        }),
      });
      setImportOpen(false);
      setImpFilename('');
      setImpName('');
      setImpTrailTrigger(0);
      setImpTrailDist(0);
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

  const handleExportAllPython = async () => {
    if (exportingAll) return;
    setExportingAll(true);
    try {
      const fname = await apiDownload('/api/strategies/export-all', 'algodesk_strategies.zip');
      setFeedback({
        type: 'ok',
        text: `Exported all ${strategies.length} Python strategies into ${fname}.`,
      });
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not export Python strategies' });
    } finally {
      setExportingAll(false);
    }
  };

  const handleExportSinglePython = async (st: StrategyRecord) => {
    if (exportingSlug) return;
    setExportingSlug(true);
    try {
      const fallback = st.filename || `${st.slug}.py`;
      const fname = await apiDownload(`/api/strategies/${st.slug}/export`, fallback);
      setFeedback({ type: 'ok', text: `Downloaded ${fname}.` });
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not export Python file' });
    } finally {
      setExportingSlug(false);
    }
  };

  const liveCount = strategies.filter((s) => s.mode === 'LIVE').length;
  const livePaperCount = strategies.filter((s) => s.mode === 'LIVE_PAPER').length;
  const paperCount = strategies.filter((s) => s.mode === 'PAPER').length;
  const activeCount = strategies.filter((s) => s.mode !== 'PAUSED').length;
  const pausedCount = strategies.filter((s) => s.mode === 'PAUSED').length;

  const filteredStrategies = strategies.filter((st) => {
    if (modeFilter === 'LIVE' && st.mode !== 'LIVE') return false;
    if (modeFilter === 'LIVE_PAPER' && st.mode !== 'LIVE_PAPER') return false;
    if (modeFilter === 'PAPER' && st.mode !== 'PAPER') return false;
    if (stateFilter === 'ACTIVE' && st.mode === 'PAUSED') return false;
    if (stateFilter === 'PAUSED' && st.mode !== 'PAUSED') return false;
    if (indexFilter !== 'ANY' && st.index_symbol !== indexFilter) return false;
    if (tfFilter !== 'ANY' && (st.timeframe || '5m') !== tfFilter) return false;
    if (applyFilter !== 'ANY' && (st.apply_on || 'BOTH') !== applyFilter) return false;
    if (setupFilter === 'PLAYBOOK' && !isPlaybook5mSlug(st.slug)) return false;
    if (setupFilter === 'ORB' && !st.slug.includes('orb') && !st.slug.includes('breakout')) return false;
    if (
      setupFilter === 'CUSTOM' &&
      (st.slug.includes('orb') ||
        st.slug.includes('breakout') ||
        isPlaybook5mSlug(st.slug))
    )
      return false;
    return true;
  });

  const hasRefineFilters =
    indexFilter !== 'ANY' || tfFilter !== 'ANY' || applyFilter !== 'ANY' || setupFilter !== 'ANY';

  return (
    <div className="space-y-5">
      {/* Top Command Toolbar (Segmented Mode + State + Action) */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="mr-1 text-xl font-bold tracking-tight text-slate-900 dark:text-white">Trading Strategies</h1>

          <div className="flex items-center gap-0.5 rounded-lg border border-violet-500/18 bg-violet-50/75 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-0.5 font-mono">
            {([
              { id: 'ALL', label: `ALL ${strategies.length}` },
              { id: 'LIVE', label: `LIVE ${liveCount}` },
              { id: 'LIVE_PAPER', label: `LIVE+PAPER ${livePaperCount}` },
              { id: 'PAPER', label: `PAPER ${paperCount}` },
            ] as const).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setModeFilter(tab.id)}
                className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors whitespace-nowrap shrink-0 ${
                  modeFilter === tab.id
                    ? 'mint-gloss-btn'
                    : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-0.5 rounded-lg border border-violet-500/18 bg-violet-50/75 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-0.5 font-mono">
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
                    ? 'bg-violet-600 text-white shadow-xs dark:bg-violet-500/25 dark:text-violet-200 dark:border dark:border-violet-400/35 dark:shadow-none'
                    : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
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
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/35 bg-amber-50/90 px-2.5 py-1 font-mono text-[11px] text-amber-800 dark:border-amber-400/25 dark:bg-amber-400/8 dark:text-amber-200 whitespace-nowrap"
            >
              <Clock className="h-3.5 w-3.5 text-amber-600 dark:text-amber-300" />
              <span>MARKET CLOSED</span>
            </div>
          )}

          <button
            type="button"
            onClick={handleDeployAllPaper}
            disabled={deployingPaper || deployingLive || deployingLivePaper || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-50/90 px-3 py-1.5 text-xs font-semibold text-violet-700 shadow-xs transition-colors hover:bg-violet-100 dark:border-violet-400/35 dark:bg-violet-500/15 dark:text-violet-200 dark:shadow-none dark:hover:bg-violet-500/25 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5" />
            <span>{deployingPaper ? 'Activating…' : 'Activate All Paper'}</span>
          </button>

          <button
            type="button"
            onClick={handleDeployAllLivePaper}
            disabled={deployingLivePaper || deployingPaper || deployingLive || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-teal-500/45 bg-teal-50/90 px-3 py-1.5 text-xs font-semibold text-teal-800 shadow-xs transition-colors hover:bg-teal-100 dark:border-teal-400/40 dark:bg-teal-500/15 dark:text-teal-200 dark:shadow-none dark:hover:bg-teal-500/25 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5" />
            <span>{deployingLivePaper ? 'Activating…' : 'Activate All Live+Paper'}</span>
          </button>

          <button
            type="button"
            onClick={handleDeployAllLive}
            disabled={deployingLive || deployingPaper || deployingLivePaper || loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/45 bg-emerald-50/90 px-3 py-1.5 text-xs font-semibold text-emerald-700 shadow-xs transition-colors hover:bg-emerald-100 dark:border-emerald-400/40 dark:bg-emerald-500/15 dark:text-emerald-200 dark:shadow-none dark:hover:bg-emerald-500/25 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <Play className="h-3.5 w-3.5" />
            <span>{deployingLive ? 'Activating…' : 'Activate All Live'}</span>
          </button>

          <button
            type="button"
            onClick={handleExportAllPython}
            disabled={exportingAll || loading || strategies.length === 0}
            title="Download all strategies as standalone .py files (.zip bundle)"
            className="inline-flex items-center gap-1.5 rounded-lg border border-violet-400/45 bg-white/85 px-3 py-1.5 text-xs font-semibold text-violet-700 shadow-xs transition-colors hover:bg-violet-50 dark:border-violet-400/35 dark:bg-[#141022]/80 dark:text-violet-200 dark:shadow-none dark:hover:bg-violet-500/20 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <Download className="h-3.5 w-3.5" />
            <span>{exportingAll ? 'Exporting…' : 'Export All .py'}</span>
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

          <label className="inline-flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
            <span>INDEX</span>
            <select
              aria-label="Filter by index"
              value={indexFilter}
              onChange={(e) => setIndexFilter(e.target.value as 'ANY' | 'NIFTY' | 'SENSEX')}
              className="bg-transparent font-mono font-medium text-slate-800 dark:text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Any</option>
              <option value="NIFTY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">NIFTY</option>
              <option value="SENSEX" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">SENSEX</option>
            </select>
          </label>

          <span className="hidden h-3 w-px bg-violet-500/20 dark:bg-violet-300/15 sm:inline-block" />

          <label className="inline-flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
            <span>TF</span>
            <select
              aria-label="Filter by timeframe"
              value={tfFilter}
              onChange={(e) => setTfFilter(e.target.value as 'ANY' | '3m' | '5m' | '15m' | '1h')}
              className="bg-transparent font-mono font-medium text-slate-800 dark:text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Any</option>
              <option value="3m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">3m</option>
              <option value="5m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">5m</option>
              <option value="15m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">15m</option>
              <option value="1h" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">1h</option>
            </select>
          </label>

          <span className="hidden h-3 w-px bg-violet-500/20 dark:bg-violet-300/15 sm:inline-block" />

          <label className="inline-flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
            <span>SIDE</span>
            <select
              aria-label="Filter by option side"
              value={applyFilter}
              onChange={(e) => setApplyFilter(e.target.value as 'ANY' | 'BOTH' | 'CE' | 'PE')}
              className="bg-transparent font-mono font-medium text-slate-800 dark:text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Any</option>
              <option value="BOTH" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">CE+PE</option>
              <option value="CE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">CE</option>
              <option value="PE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">PE</option>
            </select>
          </label>

          <span className="hidden h-3 w-px bg-violet-500/20 dark:bg-violet-300/15 sm:inline-block" />

          <label className="inline-flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
            <span>SETUP</span>
            <select
              aria-label="Filter by setup"
              value={setupFilter}
              onChange={(e) => setSetupFilter(e.target.value as 'ANY' | 'PLAYBOOK' | 'ORB' | 'CUSTOM')}
              className="bg-transparent font-mono font-medium text-slate-800 dark:text-slate-200 focus:outline-none cursor-pointer"
            >
              <option value="ANY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Any</option>
              <option value="PLAYBOOK" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Playbook 5M</option>
              <option value="ORB" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ORB</option>
              <option value="CUSTOM" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Custom</option>
            </select>
          </label>
        </div>

        <div className="flex items-center gap-2 font-mono text-slate-500 dark:text-slate-400">
          {hasRefineFilters && (
            <button
              type="button"
              onClick={() => {
                setIndexFilter('ANY');
                setTfFilter('ANY');
                setApplyFilter('ANY');
                setSetupFilter('ANY');
              }}
              className="font-semibold text-violet-600 hover:text-violet-700 dark:text-violet-300 dark:hover:text-violet-200"
            >
              Reset
            </button>
          )}
          <span>{filteredStrategies.length} shown</span>
        </div>
      </div>

      {feedback && (
        <div
          role="status"
          aria-live="polite"
          className={`fixed bottom-5 right-5 z-40 flex max-w-md items-center gap-3 rounded-lg border px-4 py-2.5 text-xs shadow-2xl backdrop-blur-md ${
            feedback.type === 'ok'
              ? 'border-emerald-500/40 bg-white/95 text-emerald-700 dark:border-emerald-400/40 dark:bg-[#141022]/95 dark:text-emerald-200'
              : 'border-rose-500/40 bg-white/95 text-rose-700 dark:border-rose-400/40 dark:bg-[#22101A]/95 dark:text-rose-200'
          }`}
        >
          <span className="flex-1">{feedback.text}</span>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            aria-label="Dismiss notification"
            className="text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"
          >
            <X className="h-3.5 w-3.5" />
          </button>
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
          <p className="text-sm text-slate-600 dark:text-slate-300">No strategies match these filters.</p>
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
            className="mt-3 text-xs font-medium text-emerald-600 hover:text-emerald-700 dark:text-emerald-300 dark:hover:text-emerald-200"
          >
            Reset all filters
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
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
            const peak = st.peak_pnl ?? Math.max(0, net);
            const low = st.low_pnl ?? Math.min(0, net);
            const expectancy = st.expectancy ?? 0;
            const maxDd = st.max_drawdown ?? 0;
            const todayWins = st.today_wins ?? 0;
            const todayLosses = st.today_losses ?? 0;
            const isPaused = st.mode === 'PAUSED';
            const meta = getStrategyDisplayMeta(st);
            const itmDepth = getItmDepth(st.strike_mode);
            const lotsCount = Math.max(1, st.lots || 1);
            const qty = lotsCount * (st.index_symbol === 'NIFTY' ? 65 : 20);
            const totalWL = wins + losses;
            const winBarPct = totalWL > 0 ? Math.round((wins / totalWL) * 100) : 0;
            const maxTrades = Math.min(2, Math.max(1, st.max_trades_per_day ?? 2));
            const exitTime = st.force_exit_time || '15:10';
            const skipWindow =
              st.no_trade_start && st.no_trade_end
                ? `Skip ${st.no_trade_start}–${st.no_trade_end}`
                : 'No Skip';
            const dailyCap = st.max_daily_loss ?? 1000;
            const trailBadge = formatTrailShort(st);
            const totalCharges = st.total_charges ?? 0;
            const grossPnl = st.gross_pnl ?? net;

            return (
              <div
                key={st.slug}
                className="glass-panel flex min-w-0 flex-col justify-between rounded-xl p-3.5 2xl:p-4 transition-colors hover:border-violet-500/45 dark:hover:border-violet-400/35"
              >
                <div>
                  {/* Row 1: Index + Status on top + Paper / Live+Paper / Live below cleanly */}
                  <div className="flex items-center gap-2 font-mono text-[11px]">
                    <span className="font-bold text-slate-800 dark:text-slate-200">{st.index_symbol}</span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wider ${
                        isPaused
                          ? 'bg-slate-200/85 text-slate-600 dark:bg-violet-950/60 dark:text-slate-300'
                          : st.mode === 'LIVE_PAPER'
                          ? 'bg-teal-500/15 text-teal-800 border border-teal-500/35 dark:bg-teal-500/20 dark:text-teal-200 dark:border-teal-400/35'
                          : st.mode === 'LIVE'
                          ? 'bg-emerald-500/15 text-emerald-700 border border-emerald-500/35 dark:bg-emerald-500/20 dark:text-emerald-300 dark:border-emerald-400/35'
                          : 'bg-violet-500/15 text-violet-700 border border-violet-500/35 dark:bg-violet-500/20 dark:text-violet-300 dark:border-violet-400/35'
                      }`}
                    >
                      {isPaused ? 'STOPPED' : st.mode === 'LIVE_PAPER' ? 'LIVE+PAPER' : 'RUNNING'}
                    </span>
                  </div>

                  <div className="mt-2 flex flex-wrap items-center gap-1.5 font-mono text-[10.5px]">
                    <button
                      type="button"
                      aria-label={`Activate Paper for ${st.name}`}
                      aria-pressed={st.mode === 'PAPER'}
                      onClick={() => handleModeChange(st, 'PAPER')}
                      title="Activate Paper trading for this strategy"
                      className={`inline-flex items-center gap-1 rounded px-2 py-1 font-semibold transition-colors whitespace-nowrap ${
                        st.mode === 'PAPER'
                          ? 'border border-violet-500/50 bg-violet-500/15 text-violet-700 dark:border-violet-400/50 dark:bg-violet-500/25 dark:text-violet-200'
                          : 'border border-violet-300/70 bg-white/85 text-slate-600 hover:border-violet-500/50 hover:text-violet-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-400 dark:hover:border-violet-400/40 dark:hover:text-violet-200'
                      }`}
                    >
                      <Play className="h-3 w-3" />
                      <span>Paper</span>
                    </button>

                    <button
                      type="button"
                      aria-label={`Activate Live + Paper for ${st.name}`}
                      aria-pressed={st.mode === 'LIVE_PAPER'}
                      onClick={() => handleModeChange(st, 'LIVE_PAPER')}
                      title="Run LIVE broker orders and mirrored PAPER book simultaneously"
                      className={`inline-flex items-center gap-1 rounded px-2 py-1 font-semibold transition-colors whitespace-nowrap ${
                        st.mode === 'LIVE_PAPER'
                          ? 'border border-teal-500/50 bg-teal-500/15 text-teal-800 dark:border-teal-400/50 dark:bg-teal-500/25 dark:text-teal-200'
                          : 'border border-violet-300/70 bg-white/85 text-slate-600 hover:border-teal-500/45 hover:text-teal-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-400 dark:hover:border-teal-400/40 dark:hover:text-teal-200'
                      }`}
                    >
                      <Play className="h-3 w-3" />
                      <span>Live+Paper</span>
                    </button>

                    <button
                      type="button"
                      aria-label={`Activate Live for ${st.name}`}
                      aria-pressed={st.mode === 'LIVE'}
                      onClick={() => handleModeChange(st, 'LIVE')}
                      title="Activate Live broker trading for this strategy"
                      className={`inline-flex items-center gap-1 rounded px-2 py-1 font-semibold transition-colors whitespace-nowrap ${
                        st.mode === 'LIVE'
                          ? 'border border-emerald-500/50 bg-emerald-500/15 text-emerald-700 dark:border-emerald-400/50 dark:bg-emerald-500/25 dark:text-emerald-200'
                          : 'border border-violet-300/70 bg-white/85 text-slate-600 hover:border-emerald-500/45 hover:text-emerald-700 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-400 dark:hover:border-emerald-400/35 dark:hover:text-emerald-200'
                      }`}
                    >
                      <Play className="h-3 w-3" />
                      <span>Live</span>
                    </button>
                  </div>

                  {/* Row 2: Title + Inline Strike Selector + Readable Live Specs */}
                  <div className="mt-2.5">
                    <h2 className="text-base font-bold tracking-tight text-slate-900 dark:text-white leading-snug" title={st.name}>
                      {st.name}
                    </h2>

                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5 font-mono text-xs text-slate-600 dark:text-slate-300 tabular-nums">
                      <select
                        aria-label={`Strike depth for ${st.name}`}
                        value={itmDepth}
                        onChange={(e) => handleStrikeDepthChange(st, Number(e.target.value) as ItmDepth)}
                        title="Select option strike depth (ATM, ITM1, ITM2, ITM3)"
                        className="cursor-pointer rounded border border-violet-500/30 bg-violet-50/90 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-violet-700 hover:border-violet-500/55 focus:border-violet-500/60 focus:outline-none dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-violet-300 dark:hover:border-violet-400/45 dark:focus:border-violet-400/50"
                      >
                        <option value={0} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ATM</option>
                        <option value={1} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM1</option>
                        <option value={2} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM2</option>
                        <option value={3} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM3</option>
                      </select>

                      <span>
                        {(st.timeframe || '5m').toUpperCase()} · {formatApplyShort(st.apply_on)} · {lotsCount}L ({qty}q) ·{' '}
                        {meta.isPlaybook5m ? (
                          <>
                            {(st.target_pts ?? 0) > 0 ? `+${st.target_pts}` : getPlaybookRLabel(st.slug)}/
                            {(st.sl_pts ?? 0) > 0 ? `-${st.sl_pts}` : 'Swing'}
                            {trailBadge && (
                              <>
                                {' '}· <span className="font-semibold text-violet-600 dark:text-violet-300">{trailBadge}</span>
                              </>
                            )}
                          </>
                        ) : meta.isOrb30m ? (
                          <>
                            +{st.target_pts ?? 30}/Low|-${(st.sl_pts ?? 10) > 0 ? st.sl_pts : 10}
                            {trailBadge ? (
                              <>
                                {' '}· <span className="font-semibold text-violet-600 dark:text-violet-300">{trailBadge}</span>
                              </>
                            ) : (
                              ' · Trail Off'
                            )}
                            {meta.isAdxFiltered ? ' · ADX(4,14)≥20 · Vol≥1.2x' : ''}
                          </>
                        ) : meta.isSpotOrb30m || meta.isOrb1hr ? (
                          <>
                            +{st.target_pts ?? 24}/-{st.sl_pts ?? 10}
                            {trailBadge ? (
                              <>
                                {' '}· <span className="font-semibold text-violet-600 dark:text-violet-300">{trailBadge}</span>
                              </>
                            ) : (
                              ' · Trail Off'
                            )}
                            {meta.isAdxFiltered ? ' · ADX(4,14)≥20 · Vol≥1.2x' : ''}
                          </>
                        ) : (
                          <>
                            +{st.target_pts ?? 20}/-{st.sl_pts ?? 10}
                            {trailBadge && (
                              <>
                                {' '}· <span className="font-semibold text-violet-600 dark:text-violet-300">{trailBadge}</span>
                              </>
                            )}
                            {meta.isAdxFiltered ? ' · ADX(4,14)≥20 · Vol≥1.2x' : ''}
                          </>
                        )}
                      </span>
                    </div>

                    <div className="mt-1 font-mono text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                      Exit {exitTime} · {maxTrades}/d · {skipWindow} · {formatINR(dailyCap)} cap
                    </div>
                  </div>

                  {/* Row 3: Prominent NET P&L + 2-Col Booked / Open */}
                  <div className="mt-3 tabular-nums">
                    <div className="flex items-baseline justify-between gap-2">
                      <div className="flex items-baseline gap-1.5">
                        <span
                          className={`font-mono text-2xl font-bold tracking-tight ${
                            net > 0
                              ? 'text-emerald-600 dark:text-emerald-300'
                              : net < 0
                              ? 'text-rose-600 dark:text-rose-400'
                              : 'text-slate-900 dark:text-white'
                          }`}
                        >
                          {formatSignedINR(net)}
                        </span>
                        <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                          NET{st.mode === 'LIVE_PAPER' && (st.paper_trades_count ?? 0) > 0 ? ' (P)' : ''}
                        </span>
                      </div>
                      <span
                        className="font-mono text-[10px] text-slate-500 dark:text-slate-400 whitespace-nowrap"
                        title={
                          totalCharges > 0
                            ? `Gross ${formatSignedINR(grossPnl)} minus ${formatINR(totalCharges, true)} statutory charges (Brokerage, STT, Exchange, SEBI, Stamp, 18% GST)`
                            : 'Net after all statutory charges (Brokerage, STT, Exchange, SEBI, Stamp, 18% GST)'
                        }
                      >
                        {totalCharges > 0 ? `after ${formatINR(totalCharges)} chg` : 'after all chg'}
                      </span>
                    </div>
                    {(st.mode === 'LIVE_PAPER' || ((st.live_trades_count ?? 0) > 0 && (st.paper_trades_count ?? 0) > 0)) && (
                      <div className="mt-0.5 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                        <span className="text-emerald-600 dark:text-emerald-300">Live {formatSignedINR(st.live_net_pnl ?? 0)}</span>
                        <span className="mx-1.5 text-slate-400 dark:text-slate-600">·</span>
                        <span className="text-violet-600 dark:text-violet-300">Paper {formatSignedINR(st.paper_net_pnl ?? 0)}</span>
                      </div>
                    )}

                    <div className="mt-2.5 grid grid-cols-2 gap-3 border-t border-violet-500/12 dark:border-violet-300/12 pt-2.5 font-mono">
                      <div>
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">BOOKED</div>
                        <div
                          className={`mt-0.5 text-xs font-semibold ${
                            booked > 0
                              ? 'text-emerald-600 dark:text-emerald-300'
                              : booked < 0
                              ? 'text-rose-600 dark:text-rose-400'
                              : 'text-slate-800 dark:text-slate-200'
                          }`}
                        >
                          {formatSignedINR(booked)}
                        </div>
                        <div className="text-[11px] text-slate-500 dark:text-slate-400">{closedCount} closed</div>
                      </div>
                      <div>
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">OPEN</div>
                        <div
                          className={`mt-0.5 text-xs font-semibold ${
                            openPnl > 0
                              ? 'text-emerald-600 dark:text-emerald-300'
                              : openPnl < 0
                              ? 'text-rose-600 dark:text-rose-400'
                              : 'text-slate-800 dark:text-slate-200'
                          }`}
                        >
                          {formatSignedINR(openPnl)}
                        </div>
                        <div className="text-[11px] text-slate-500 dark:text-slate-400">
                          {openLegs > 0 ? `${openLegs} open` : 'flat'}
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* Row 4: Peak / Low + Progress Bar + Win/Loss Summary */}
                  <div className="mt-2.5 space-y-1.5 border-t border-violet-500/12 dark:border-violet-300/12 pt-2.5 font-mono text-[11px] tabular-nums">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-emerald-600 dark:text-emerald-300">▲ peak {formatSignedINR(peak)}</span>
                      <span className="font-medium text-rose-600 dark:text-rose-400">▼ low {formatSignedINR(low)}</span>
                    </div>

                    <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-violet-100 dark:bg-violet-950/60">
                      {totalWL > 0 && (
                        <>
                          <div className="h-full bg-emerald-500 dark:bg-emerald-400" style={{ width: `${winBarPct}%` }} />
                          <div className="h-full bg-rose-500" style={{ width: `${100 - winBarPct}%` }} />
                        </>
                      )}
                    </div>

                    <div className="flex items-center justify-between gap-2 text-slate-500 dark:text-slate-400">
                      <span>
                        {wins}W / {losses}L · {winRate.toFixed(0)}% win
                      </span>
                      <span>{totalWL} trades</span>
                    </div>
                  </div>

                  {/* Row 5: 3-Col Today / Per Trade / Max DD */}
                  <div className="mt-2.5 grid grid-cols-3 gap-2 border-t border-violet-500/12 dark:border-violet-300/12 pt-2.5 font-mono tabular-nums">
                    <div>
                      <div className="text-[10px] uppercase tracking-wider text-slate-500">TODAY</div>
                      <div
                        className={`mt-0.5 text-xs font-semibold ${
                          today > 0
                            ? 'text-emerald-600 dark:text-emerald-300'
                            : today < 0
                            ? 'text-rose-600 dark:text-rose-400'
                            : 'text-slate-800 dark:text-slate-200'
                        }`}
                      >
                        {formatSignedINR(today)}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400">
                        {todayWins}W/{todayLosses}L
                      </div>
                    </div>
                    <div>
                      <div className="text-[10px] uppercase tracking-wider text-slate-500">PER TRADE</div>
                      <div
                        className={`mt-0.5 text-xs font-semibold ${
                          expectancy > 0
                            ? 'text-emerald-600 dark:text-emerald-300'
                            : expectancy < 0
                            ? 'text-rose-600 dark:text-rose-400'
                            : 'text-slate-800 dark:text-slate-200'
                        }`}
                      >
                        {formatSignedINR(expectancy)}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400">booked avg</div>
                    </div>
                    <div>
                      <div className="text-[10px] uppercase tracking-wider text-slate-500">MAX DD</div>
                      <div className="mt-0.5 text-xs font-semibold text-rose-600 dark:text-rose-400">
                        {maxDd < 0 ? formatSignedINR(maxDd) : formatINR(0)}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400">{formatINR(dailyCap)} cap</div>
                    </div>
                  </div>
                </div>

                {/* Row 6: Single-Line Action Footer */}
                <div className="mt-3 flex items-center justify-between gap-1 border-t border-violet-500/12 dark:border-violet-300/12 pt-3">
                  <div className="flex items-center gap-1 shrink-0">
                    {!isPaused ? (
                      <button
                        type="button"
                        onClick={() => handleModeChange(st, 'PAUSED')}
                        title="Pause strategy"
                        aria-label={`Pause ${st.name}`}
                        className="inline-flex h-7 items-center gap-1 rounded-lg border border-violet-300/70 bg-white/85 px-2 text-[11px] font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/15 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white whitespace-nowrap"
                      >
                        <Pause className="h-3 w-3 text-violet-600 dark:text-violet-300" />
                        <span>Pause</span>
                      </button>
                    ) : (
                      <span className="inline-flex h-7 items-center rounded-lg border border-violet-200/80 bg-violet-50/90 px-2 font-mono text-[10.5px] text-slate-500 dark:border-violet-300/12 dark:bg-[#100D1B]/60 dark:text-slate-400 whitespace-nowrap">
                        Paused
                      </span>
                    )}

                    <button
                      type="button"
                      onClick={() => handleRunScan(st, false)}
                      disabled={!marketOpen}
                      title={!marketOpen ? marketStatus || 'Market is closed' : 'Check signal now'}
                      aria-label={`Check signal for ${st.name}`}
                      className="inline-flex h-7 w-6 2xl:w-7 items-center justify-center rounded-lg border border-violet-300/70 bg-white/85 text-slate-600 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/15 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white disabled:cursor-not-allowed disabled:opacity-40 shrink-0"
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
                      className="inline-flex h-7 items-center gap-1 rounded-lg border border-violet-300/70 bg-white/85 px-1.5 2xl:px-2 text-[11px] font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/15 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white whitespace-nowrap shrink-0"
                    >
                      <History className="h-3 w-3 text-slate-500 dark:text-slate-400" />
                      <span>Test</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => onOpenReport(st.slug)}
                      title="Performance Report"
                      aria-label={`Report for ${st.name}`}
                      className="inline-flex h-7 items-center gap-1 rounded-lg border border-violet-500/35 bg-violet-500/12 px-1.5 2xl:px-2 text-[11px] font-semibold text-violet-700 hover:bg-violet-500/20 dark:border-violet-400/30 dark:bg-violet-400/14 dark:text-violet-200 whitespace-nowrap shrink-0"
                    >
                      <BarChart3 className="h-3 w-3 text-violet-600 dark:text-violet-300" />
                      <span>Report</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => openEditModal(st)}
                      title="Edit strategy settings & Trailing SL"
                      aria-label={`Settings for ${st.name}`}
                      className="inline-flex h-7 w-6 2xl:w-7 items-center justify-center rounded-lg border border-violet-300/70 bg-white/85 text-slate-700 shadow-xs hover:border-violet-500/55 hover:text-violet-700 dark:border-violet-300/15 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/45 dark:hover:text-violet-200 shrink-0"
                    >
                      <SlidersHorizontal className="h-3 w-3" />
                    </button>

                    <button
                      type="button"
                      onClick={() => setDeletingTarget(st)}
                      title="Delete Strategy"
                      aria-label={`Delete ${st.name}`}
                      className="inline-flex h-7 w-6 2xl:w-7 items-center justify-center rounded-lg border border-violet-300/70 bg-white/85 text-slate-500 shadow-xs hover:border-rose-500/45 hover:bg-rose-50 hover:text-rose-600 dark:border-violet-300/15 dark:bg-[#141022]/75 dark:text-slate-400 dark:shadow-none dark:hover:border-rose-400/45 dark:hover:bg-rose-500/10 dark:hover:text-rose-300 shrink-0"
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
            className="glass-panel-subtle flex min-h-[260px] flex-col items-center justify-center rounded-xl border border-dashed border-violet-500/30 dark:border-violet-300/25 p-6 text-center transition-colors hover:border-violet-500/60 hover:bg-violet-500/5 dark:hover:border-violet-400/50"
          >
            <Upload className="h-6 w-6 text-violet-600 dark:text-violet-300" />
            <div className="mt-2.5 text-sm font-semibold text-slate-900 dark:text-white">Add Python Strategy</div>
            <div className="mt-1 font-mono text-xs text-slate-500 dark:text-slate-400">Upload .py script</div>
          </button>
        </div>
      )}

      {/* Edit Strategy Modal */}
      {editing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 dark:bg-[#05040A]/80 backdrop-blur-sm p-4">
          <div className="glass-panel max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-xl p-6 text-slate-900 dark:text-white">
            <div className="flex items-center justify-between border-b border-violet-500/18 dark:border-violet-300/15 pb-4">
              <div>
                <h3 className="text-lg font-semibold text-slate-900 dark:text-white">{editing.name}</h3>
                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                  Adjust trade rules, safety limits, or Python logic ({editing.filename})
                </p>
              </div>
              <button
                type="button"
                onClick={() => setEditing(null)}
                aria-label="Close strategy editor"
                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-900/5 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSaveEdit} className="mt-5 space-y-5">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="sm:col-span-2">
                  <label htmlFor="edit-name" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Strategy Name</label>
                  <input
                    id="edit-name"
                    type="text"
                    maxLength={80}
                    value={editing.name}
                    onChange={(e) => setEditing({ ...editing, name: e.target.value })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 text-xs font-medium text-slate-900 dark:text-white"
                  />
                </div>
                <div className="sm:col-span-2">
                  <label htmlFor="edit-mode" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Execution Mode</label>
                  <select
                    id="edit-mode"
                    value={editing.mode}
                    onChange={(e) =>
                      setEditing({
                        ...editing,
                        mode: e.target.value as 'LIVE' | 'PAPER' | 'LIVE_PAPER' | 'PAUSED',
                      })
                    }
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  >
                    <option value="PAPER" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">PAPER — Simulated Paper Book Only</option>
                    <option value="LIVE_PAPER" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">LIVE + PAPER — Real Broker + Mirrored Paper Book</option>
                    <option value="LIVE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">LIVE — Real Broker Orders Only</option>
                    <option value="PAUSED" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">PAUSED — Stopped</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-index" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Market</label>
                  <select
                    id="edit-index"
                    value={editing.index_symbol}
                    onChange={(e) => setEditing({ ...editing, index_symbol: e.target.value as 'NIFTY' | 'SENSEX' })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 text-xs text-slate-900 dark:text-white"
                  >
                    <option value="NIFTY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">NIFTY</option>
                    <option value="SENSEX" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">SENSEX</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-apply-on" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Options to Trade</label>
                  <select
                    id="edit-apply-on"
                    value={editing.apply_on || 'BOTH'}
                    onChange={(e) => setEditing({ ...editing, apply_on: e.target.value as 'BOTH' | 'CE' | 'PE' })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 text-xs text-slate-900 dark:text-white"
                  >
                    <option value="BOTH" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Call &amp; Put</option>
                    <option value="CE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Call Only (CE)</option>
                    <option value="PE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Put Only (PE)</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-timeframe" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Candle Time</label>
                  <select
                    id="edit-timeframe"
                    value={editing.timeframe || '5m'}
                    onChange={(e) => setEditing({ ...editing, timeframe: e.target.value })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  >
                    <option value="3m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">3 min</option>
                    <option value="5m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">5 min</option>
                    <option value="15m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">15 min</option>
                    <option value="1h" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">1 hour</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-lots" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Lots</label>
                  <input
                    id="edit-lots"
                    type="number"
                    min={1}
                    max={100}
                    value={editNums.lots}
                    onChange={(e) => setEditNums((p) => ({ ...p, lots: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-target-pts" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">
                    {`Profit Target (Pts${isPlaybook5mSlug(editing.slug) ? `, 0 = ${getPlaybookRLabel(editing.slug)}` : ''})`}
                  </label>
                  <input
                    id="edit-target-pts"
                    type="number"
                    min={0}
                    step="0.5"
                    value={editNums.target_pts}
                    onChange={(e) => setEditNums((p) => ({ ...p, target_pts: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-emerald-600 dark:text-emerald-300"
                  />
                </div>
                <div>
                  <label htmlFor="edit-sl-pts" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">
                    {`Stop Loss (Pts${editing.slug === 'orb_30m' || editing.slug === 'orb_30m_adx' ? ', Low or -N pts cap' : isPlaybook5mSlug(editing.slug) ? ', 0 = Swing Low' : ''})`}
                  </label>
                  <input
                    id="edit-sl-pts"
                    type="number"
                    min={0}
                    step="0.5"
                    value={editNums.sl_pts}
                    onChange={(e) => setEditNums((p) => ({ ...p, sl_pts: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-rose-600 dark:text-rose-400"
                  />
                </div>
                <div>
                  <label htmlFor="edit-trail-trigger" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">
                    {`Trail Trigger (+Pts${isPlaybook5mSlug(editing.slug) ? ', 0 = Auto R' : ', 0 = Off'})`}
                  </label>
                  <input
                    id="edit-trail-trigger"
                    type="number"
                    min={0}
                    max={500}
                    step="0.5"
                    value={editNums.trail_trigger_pts}
                    onChange={(e) => setEditNums((p) => ({ ...p, trail_trigger_pts: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-violet-600 dark:text-violet-300"
                  />
                </div>
                <div>
                  <label htmlFor="edit-trail-dist" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">
                    Trail Gap (Peak-N, 0 = BE+2)
                  </label>
                  <input
                    id="edit-trail-dist"
                    type="number"
                    min={0}
                    max={500}
                    step="0.5"
                    value={editNums.trail_dist_pts}
                    onChange={(e) => setEditNums((p) => ({ ...p, trail_dist_pts: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-violet-600 dark:text-violet-300"
                  />
                </div>
                <div>
                  <label htmlFor="edit-force-exit" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Auto-Exit Time</label>
                  <input
                    id="edit-force-exit"
                    type="text"
                    value={editing.force_exit_time || '15:10'}
                    onChange={(e) => setEditing({ ...editing, force_exit_time: e.target.value })}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-max-trades" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Max Trades / Day (1–2)</label>
                  <input
                    id="edit-max-trades"
                    type="number"
                    min={1}
                    max={2}
                    value={editNums.max_trades_per_day}
                    onChange={(e) => setEditNums((p) => ({ ...p, max_trades_per_day: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-ntz-start" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Skip From (IST)</label>
                  <input
                    id="edit-ntz-start"
                    type="text"
                    value={editing.no_trade_start ?? ''}
                    onChange={(e) => setEditing({ ...editing, no_trade_start: e.target.value })}
                    placeholder="None"
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-ntz-end" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Skip Until (IST)</label>
                  <input
                    id="edit-ntz-end"
                    type="text"
                    value={editing.no_trade_end ?? ''}
                    onChange={(e) => setEditing({ ...editing, no_trade_end: e.target.value })}
                    placeholder="None"
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label htmlFor="edit-strike-mode" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Strike Depth</label>
                  <select
                    id="edit-strike-mode"
                    value={getItmDepth(editing.strike_mode)}
                    onChange={(e) =>
                      setEditing({
                        ...editing,
                        strike_mode: withItmDepth(editing.strike_mode, editing.slug, Number(e.target.value) as ItmDepth),
                      })
                    }
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-violet-600 dark:text-violet-300"
                  >
                    <option value={0} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ATM (Spot Strike)</option>
                    <option value={1} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM1 (1st ITM)</option>
                    <option value={2} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM2 (2nd ITM)</option>
                    <option value={3} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM3 (3rd ITM)</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="edit-max-loss" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Daily Loss Limit (₹)</label>
                  <input
                    id="edit-max-loss"
                    type="number"
                    min={100}
                    step={100}
                    value={editNums.max_daily_loss}
                    onChange={(e) => setEditNums((p) => ({ ...p, max_daily_loss: e.target.value }))}
                    className="glass-input w-full rounded-lg px-2.5 py-2 font-mono text-xs text-emerald-600 dark:text-emerald-300"
                  />
                </div>
                <div className="sm:col-span-4 rounded-lg border border-violet-500/18 bg-violet-50/75 dark:border-violet-300/12 dark:bg-[#100D1B]/72 px-3 py-2 text-[11px] text-slate-600 dark:text-slate-400">
                  Daily Rule: Max 2 trades/day. Stops after the 1st Target hit; allows a 2nd trade on a valid setup only if the 1st hits Stop-Loss, then stops for the day.
                </div>
              </div>

              <div>
                <label htmlFor="edit-code" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Python Strategy Script</label>
                <textarea
                  id="edit-code"
                  rows={8}
                  value={editing.code_text}
                  onChange={(e) => setEditing({ ...editing, code_text: e.target.value })}
                  className="glass-input w-full rounded-lg p-3 font-mono text-xs text-slate-800 dark:text-slate-200"
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-violet-500/18 dark:border-violet-300/15 pt-4">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      const target = editing;
                      setEditing(null);
                      setDeletingTarget(target);
                    }}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/35 bg-rose-50 px-3.5 py-2 text-xs font-medium text-rose-700 hover:border-rose-500/55 hover:bg-rose-100 dark:border-rose-400/30 dark:bg-rose-500/10 dark:text-rose-300 dark:hover:border-rose-400/50 dark:hover:bg-rose-500/20"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    <span>Delete Strategy</span>
                  </button>

                  <button
                    type="button"
                    disabled={exportingSlug}
                    onClick={() => handleExportSinglePython(editing)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-violet-400/40 bg-violet-50/80 px-3.5 py-2 text-xs font-medium text-violet-700 hover:bg-violet-100 dark:border-violet-400/30 dark:bg-violet-500/10 dark:text-violet-200 dark:hover:bg-violet-500/20 disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    <span>{exportingSlug ? 'Exporting…' : 'Export .py'}</span>
                  </button>
                </div>
                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    disabled={savingEdit}
                    onClick={() => setEditing(null)}
                    className="rounded-lg border border-violet-300/70 bg-white/85 px-4 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:text-white disabled:opacity-50"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={savingEdit}
                    className="mint-gloss-btn rounded-lg px-5 py-2 text-xs font-semibold disabled:opacity-50"
                  >
                    {savingEdit ? 'Saving…' : 'Save Settings'}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Add Python Strategy Modal */}
      {importOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 dark:bg-[#05040A]/80 backdrop-blur-sm p-4">
          <div className="glass-panel max-h-[92vh] w-full max-w-xl overflow-y-auto rounded-xl p-6 text-slate-900 dark:text-white">
            <div className="flex items-center justify-between border-b border-violet-500/18 dark:border-violet-300/15 pb-4">
              <div>
                <h3 className="text-lg font-semibold text-slate-900 dark:text-white">Add Python Strategy</h3>
                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                  Upload a .py script or paste your rules below. Starts safely in Paper mode.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setImportOpen(false)}
                aria-label="Close import modal"
                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-900/5 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <form onSubmit={handleImportSubmit} className="mt-5 space-y-4">
              <div>
                <label className="mb-1.5 block text-xs text-slate-600 dark:text-slate-300">Choose a .py file from your computer (optional)</label>
                <input
                  type="file"
                  accept=".py"
                  onChange={handleFileUpload}
                  className="block w-full text-xs text-slate-500 dark:text-slate-400 file:mr-3 file:rounded-md file:border-0 file:bg-violet-500/15 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-violet-700 dark:file:bg-violet-400/15 dark:file:text-violet-200"
                />
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">File Name (.py)</label>
                  <input
                    type="text"
                    value={impFilename}
                    onChange={(e) => setImpFilename(e.target.value)}
                    placeholder="my_strategy.py"
                    required
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Strategy Name</label>
                  <input
                    type="text"
                    value={impName}
                    onChange={(e) => setImpName(e.target.value)}
                    placeholder="My Nifty Breakout"
                    className="glass-input w-full rounded-lg px-3 py-2 text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Market</label>
                  <select
                    value={impIndex}
                    onChange={(e) => setImpIndex(e.target.value as 'NIFTY' | 'SENSEX')}
                    className="glass-input w-full rounded-lg px-3 py-2 text-xs text-slate-900 dark:text-white"
                  >
                    <option value="NIFTY" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">NIFTY</option>
                    <option value="SENSEX" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">SENSEX</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="imp-strike-depth" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Strike Depth</label>
                  <select
                    id="imp-strike-depth"
                    value={impStrikeDepth}
                    onChange={(e) => setImpStrikeDepth(Number(e.target.value) as ItmDepth)}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-violet-600 dark:text-violet-300"
                  >
                    <option value={0} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ATM</option>
                    <option value={1} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM1</option>
                    <option value={2} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM2</option>
                    <option value={3} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">ITM3</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Candle Time</label>
                  <select
                    value={impTimeframe}
                    onChange={(e) => setImpTimeframe(e.target.value as '3m' | '5m' | '15m' | '1h')}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 text-xs text-slate-900 dark:text-white"
                  >
                    <option value="3m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">3 min</option>
                    <option value="5m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">5 min</option>
                    <option value="15m" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">15 min</option>
                    <option value="1h" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">1 hour</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Options</label>
                  <select
                    value={impApplyOn}
                    onChange={(e) => setImpApplyOn(e.target.value as 'BOTH' | 'CE' | 'PE')}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 text-xs text-slate-900 dark:text-white"
                  >
                    <option value="BOTH" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Call &amp; Put</option>
                    <option value="CE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Call Only</option>
                    <option value="PE" className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">Put Only</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Lots</label>
                  <input
                    type="number"
                    min={1}
                    value={impLots}
                    onChange={(e) => setImpLots(Math.max(1, Number(e.target.value) || 1))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Target (Pts)</label>
                  <input
                    type="number"
                    min={0}
                    value={impTargetPts}
                    onChange={(e) => setImpTargetPts(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-emerald-600 dark:text-emerald-300"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Stop Loss (Pts)</label>
                  <input
                    type="number"
                    min={0}
                    value={impSlPts}
                    onChange={(e) => setImpSlPts(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-rose-600 dark:text-rose-400"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Exit Time</label>
                  <input
                    type="text"
                    value={impExitTime}
                    onChange={(e) => setImpExitTime(e.target.value)}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Max Trades (1–2)</label>
                  <input
                    type="number"
                    min={1}
                    max={2}
                    value={Math.min(2, impMaxTrades)}
                    onChange={(e) => setImpMaxTrades(Math.min(2, Math.max(1, Number(e.target.value) || 2)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Skip Hours</label>
                  <div className="flex items-center gap-1">
                    <input
                      type="text"
                      value={impNtzStart}
                      onChange={(e) => setImpNtzStart(e.target.value)}
                      className="glass-input w-1/2 rounded-lg px-2 py-1.5 font-mono text-[11px] text-slate-900 dark:text-white"
                    />
                    <input
                      type="text"
                      value={impNtzEnd}
                      onChange={(e) => setImpNtzEnd(e.target.value)}
                      className="glass-input w-1/2 rounded-lg px-2 py-1.5 font-mono text-[11px] text-slate-900 dark:text-white"
                    />
                  </div>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Loss Limit (₹)</label>
                  <input
                    type="number"
                    min={100}
                    step={100}
                    value={impMaxLoss}
                    onChange={(e) => setImpMaxLoss(Number(e.target.value) || 1000)}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-emerald-600 dark:text-emerald-300"
                  />
                </div>
                <div className="col-span-1 sm:col-span-2">
                  <label htmlFor="imp-trail-trigger" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Trail Trigger (+Pts, 0 = Off)</label>
                  <input
                    id="imp-trail-trigger"
                    type="number"
                    min={0}
                    max={500}
                    step="0.5"
                    value={impTrailTrigger}
                    onChange={(e) => setImpTrailTrigger(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-violet-600 dark:text-violet-300"
                  />
                </div>
                <div className="col-span-1 sm:col-span-2">
                  <label htmlFor="imp-trail-dist" className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Trail Gap (Peak-N, 0 = BE+2)</label>
                  <input
                    id="imp-trail-dist"
                    type="number"
                    min={0}
                    max={500}
                    step="0.5"
                    value={impTrailDist}
                    onChange={(e) => setImpTrailDist(e.target.value === '' ? 0 : Math.max(0, Number(e.target.value)))}
                    className="glass-input w-full rounded-lg px-2.5 py-1.5 font-mono text-xs text-violet-600 dark:text-violet-300"
                  />
                </div>
                <div className="col-span-2 sm:col-span-4 rounded-lg border border-violet-500/18 bg-violet-50/75 dark:border-violet-300/12 dark:bg-[#100D1B]/72 px-3 py-2 text-[11px] text-slate-600 dark:text-slate-400">
                  Daily Rule: Automatically applies max 2 trades/day (stops on 1st Target; takes 2nd on valid setup only after 1st SL, then stops).
                </div>
              </div>

              <div>
                <label className="mb-1 block text-xs text-slate-500 dark:text-slate-400">Python Script</label>
                <textarea
                  rows={7}
                  value={impCode}
                  onChange={(e) => setImpCode(e.target.value)}
                  className="glass-input w-full rounded-lg p-3 font-mono text-xs text-slate-800 dark:text-slate-200"
                />
              </div>

              <div className="flex justify-end gap-3 border-t border-violet-500/18 dark:border-violet-300/15 pt-4">
                <button
                  type="button"
                  onClick={() => setImportOpen(false)}
                  className="rounded-lg border border-violet-300/70 bg-white/85 px-4 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:text-white"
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
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 dark:bg-[#05040A]/80 backdrop-blur-sm p-4"
        >
          <div className="glass-panel w-full max-w-md rounded-xl p-6 text-slate-900 dark:text-white">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-rose-500/35 bg-rose-50 text-rose-600 dark:border-rose-400/30 dark:bg-rose-500/15 dark:text-rose-300">
                  <Trash2 className="h-4 w-4" />
                </div>
                <div>
                  <h3 id="delete-strategy-title" className="text-base font-semibold text-slate-900 dark:text-white">
                    Delete {deletingTarget.name}?
                  </h3>
                  <p className="mt-0.5 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                    {deletingTarget.filename} · {deletingTarget.mode}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => !deletingBusy && setDeletingTarget(null)}
                aria-label="Close delete confirmation"
                className="rounded-md p-1 text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <p className="mt-4 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              This removes <span className="font-semibold text-slate-900 dark:text-white">{deletingTarget.name}</span> from your Strategies desk and stops it from running. Closed trade history and P&amp;L logs remain preserved.
            </p>

            <div className="mt-5 flex justify-end gap-2.5 border-t border-violet-500/18 dark:border-violet-300/15 pt-4">
              <button
                type="button"
                disabled={deletingBusy}
                onClick={() => setDeletingTarget(null)}
                className="rounded-lg border border-violet-300/70 bg-white/85 px-4 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:text-white disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deletingBusy}
                onClick={handleDeleteStrategy}
                className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-500 disabled:opacity-50"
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
