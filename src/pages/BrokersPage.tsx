import React, { useEffect, useState } from 'react';
import { RefreshCw, ExternalLink, CheckCircle2, AlertTriangle, Unplug, KeyRound, ShieldCheck } from 'lucide-react';
import { apiRequest } from '../api/client';
import { BrokerConnection, FeedStatus, InstrumentStatus, SecurityStatus } from '../types/trading';
import { formatINR } from '../utils/formatting';

interface BrokersPageProps {
  paperCapital: number;
  onRefreshParent: () => void;
}

interface BrokerSyncResponse {
  brokers: BrokerConnection[];
  feed_status?: FeedStatus;
  instrument_status?: InstrumentStatus;
  security_status?: SecurityStatus;
  daily_login?: {
    refreshed: string[];
    expired: string[];
    valid: string[];
  };
  live_positions: Array<{
    broker: string;
    symbol: string;
    exchange: string;
    qty: number;
    avg_price: number;
    ltp: number;
    pnl: number;
    product: string;
  }>;
  live_holdings: Array<Record<string, unknown>>;
  live_orders: Array<Record<string, unknown>>;
}

export const BrokersPage: React.FC<BrokersPageProps> = ({ paperCapital, onRefreshParent }) => {
  const [data, setData] = useState<BrokerSyncResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [dailyLoggingIn, setDailyLoggingIn] = useState(false);
  const [activeTab, setActiveTab] = useState<'positions' | 'holdings' | 'orders' | 'paper'>('positions');
  const [statusMsg, setStatusMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const [zApiKey, setZApiKey] = useState('');
  const [zApiSecret, setZApiSecret] = useState('');
  const [zRequestToken, setZRequestToken] = useState('');
  const [zAccessToken, setZAccessToken] = useState('');

  const [dClientId, setDClientId] = useState('');
  const [dAccessToken, setDAccessToken] = useState('');

  const [aApiKey, setAApiKey] = useState('');
  const [aClientCode, setAClientCode] = useState('');
  const [aPin, setAPin] = useState('');
  const [aTotpSecret, setATotpSecret] = useState('');
  const [aJwtToken, setAJwtToken] = useState('');

  const [paperAmount, setPaperAmount] = useState(String(paperCapital || 1000000));
  const [busyBroker, setBusyBroker] = useState<string | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [refreshingMaster, setRefreshingMaster] = useState(false);

  useEffect(() => {
    if (paperCapital > 0) {
      setPaperAmount(String(paperCapital));
    }
  }, [paperCapital]);

  const loadBrokers = async () => {
    setLoading(true);
    try {
      const res = await apiRequest<BrokerSyncResponse>('/api/brokers');
      setData(res);
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Failed to load brokers' });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadBrokers();
  }, []);

  const handleCancelBrokerOrder = async (broker: string, orderId: string) => {
    if (!broker || !orderId) return;
    setCancellingId(orderId);
    setStatusMsg(null);
    try {
      await apiRequest(`/api/brokers/${broker.toLowerCase()}/orders/cancel`, {
        method: 'POST',
        body: JSON.stringify({ order_id: orderId }),
      });
      setStatusMsg({ type: 'ok', text: `Cancelled ${broker.toUpperCase()} order #${orderId}` });
      await handleSync();
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Cancel order failed' });
    } finally {
      setCancellingId(null);
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    setStatusMsg(null);
    try {
      const res = await apiRequest<BrokerSyncResponse>('/api/brokers/sync', { method: 'POST', body: '{}' });
      setData(res);
      setStatusMsg({ type: 'ok', text: 'Synchronized live margins, positions, holdings, and orders from connected brokers.' });
      onRefreshParent();
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Sync failed' });
    } finally {
      setSyncing(false);
    }
  };

  const handleDailyLogin = async () => {
    setDailyLoggingIn(true);
    setStatusMsg(null);
    try {
      const res = await apiRequest<BrokerSyncResponse>('/api/brokers/daily-login', { method: 'POST', body: '{}' });
      setData(res);
      const dl = res.daily_login || { refreshed: [], expired: [], valid: [] };
      const parts: string[] = [];
      if (dl.refreshed.length) parts.push(`Refreshed: ${dl.refreshed.map((b) => b.toUpperCase()).join(', ')}`);
      if (dl.valid.length) parts.push(`Verified today: ${dl.valid.map((b) => b.toUpperCase()).join(', ')}`);
      if (dl.expired.length) parts.push(`Re-login required: ${dl.expired.map((b) => b.toUpperCase()).join(', ')}`);
      setStatusMsg({
        type: dl.expired.length && !dl.refreshed.length && !dl.valid.length ? 'err' : 'ok',
        text: parts.length
          ? parts.join(' · ')
          : 'No saved broker sessions found. Enter your broker credentials below to complete daily login.',
      });
      onRefreshParent();
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Daily broker login check failed' });
    } finally {
      setDailyLoggingIn(false);
    }
  };

  const handleRefreshScripMaster = async () => {
    setRefreshingMaster(true);
    setStatusMsg(null);
    try {
      const res = await apiRequest<{ ok: boolean; count: number; latency_ms?: number; status?: InstrumentStatus }>(
        '/api/instruments/refresh',
        { method: 'POST', body: '{}' }
      );
      setData((prev) => (prev && res.status ? { ...prev, instrument_status: res.status } : prev));
      setStatusMsg({
        type: 'ok',
        text: `Scrip Master synced: ${res.count.toLocaleString('en-IN')} NIFTY/SENSEX option contracts loaded${res.latency_ms ? ` (${res.latency_ms}ms)` : ''}.`,
      });
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Scrip Master refresh failed' });
    } finally {
      setRefreshingMaster(false);
    }
  };

  const handleConnect = async (code: 'zerodha' | 'dhan' | 'angelone', payload: Record<string, string>) => {
    setBusyBroker(code);
    setStatusMsg(null);
    try {
      const res = await apiRequest<{
        margin_available: number;
        latency_ms: number;
        deployed_schedules?: Array<string | { id?: number; name: string; status?: string; reason?: string }>;
        security_status?: SecurityStatus;
      }>(`/api/brokers/${code}/connect`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      // Never retain daily OTP or session tokens in React state after verification;
      // saved static credentials (API Key, Secret, Client ID, PIN) remain safely stored server-side.
      setZApiSecret('');
      setZRequestToken('');
      setZAccessToken('');
      setDAccessToken('');
      setAPin('');
      setATotpSecret('');
      setAJwtToken('');

      const ranNames = (res.deployed_schedules || [])
        .map((s) => (typeof s === 'string' ? s : s.status === 'RAN' ? s.name : ''))
        .filter(Boolean);
      const scheduleText =
        ranNames.length > 0 ? ` · Schedules deployed: ${ranNames.join(', ')}` : '';
      setStatusMsg({
        type: 'ok',
        text: `${code.toUpperCase()} Authenticator OTP verified · Margin ${formatINR(res.margin_available, true)} · RTT ${res.latency_ms}ms${scheduleText}`,
      });
      await loadBrokers();
      onRefreshParent();
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : `${code} connection failed` });
      await loadBrokers();
    } finally {
      setBusyBroker(null);
    }
  };

  const handleDisconnect = async (code: 'zerodha' | 'dhan' | 'angelone') => {
    setBusyBroker(code);
    try {
      await apiRequest(`/api/brokers/${code}/disconnect`, { method: 'POST', body: '{}' });
      await loadBrokers();
      onRefreshParent();
    } finally {
      setBusyBroker(null);
    }
  };

  const handleSetPrimary = async (code: 'zerodha' | 'dhan' | 'angelone') => {
    await apiRequest(`/api/brokers/${code}/primary`, { method: 'POST', body: '{}' });
    await loadBrokers();
    onRefreshParent();
  };

  const handleOpenZerodhaOAuth = async () => {
    if (!zApiKey.trim()) {
      setStatusMsg({ type: 'err', text: 'Enter your Zerodha API Key first to generate the Kite Connect login URL.' });
      return;
    }
    try {
      const res = await apiRequest<{ url: string }>(`/api/brokers/zerodha/login-url?api_key=${encodeURIComponent(zApiKey.trim())}`);
      await navigator.clipboard?.writeText(res.url).catch(() => {});
      setStatusMsg({ type: 'ok', text: `Kite Login URL copied & ready: ${res.url}` });
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Failed to generate URL' });
    }
  };

  const handleSavePaperCapital = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    try {
      await apiRequest('/api/paper/reset', {
        method: 'POST',
        body: JSON.stringify({ capital: Number(paperAmount) }),
      });
      setStatusMsg({ type: 'ok', text: `Paper trading wallet updated to ${formatINR(Number(paperAmount), true)}` });
      onRefreshParent();
    } catch (err) {
      setStatusMsg({ type: 'err', text: err instanceof Error ? err.message : 'Failed to update paper wallet' });
    }
  };

  const brokerByCode = (code: 'zerodha' | 'dhan' | 'angelone') =>
    data?.brokers.find((b) => b.broker_code === code);

  const formatVerifiedIst = (iso?: string) => {
    if (!iso) return '';
    return `${iso.slice(0, 16).replace('T', ' ')} IST`;
  };

  const renderStatusHeader = (b: BrokerConnection | undefined, fallbackTitle: string, subtitle: string) => {
    const isConnected = b?.status === 'CONNECTED';
    const isExpired = b?.status === 'EXPIRED';
    const isError = b?.status === 'ERROR';
    return (
      <div className="mb-4 flex items-start justify-between gap-2 border-b border-violet-500/15 pb-3 dark:border-violet-300/15">
        <div>
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">{b?.display_name || fallbackTitle}</h2>
          <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">{subtitle}</p>
        </div>
        <div className="flex items-center gap-1.5 font-mono text-[11px]">
          {isConnected ? (
            <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-300">
              <CheckCircle2 className="h-3.5 w-3.5" /> CONNECTED
            </span>
          ) : isExpired ? (
            <span className="inline-flex items-center gap-1 text-amber-600 dark:text-amber-300">
              <AlertTriangle className="h-3.5 w-3.5" /> EXPIRED · LOGIN REQ
            </span>
          ) : isError ? (
            <span className="inline-flex items-center gap-1 text-rose-600 dark:text-rose-400">
              <AlertTriangle className="h-3.5 w-3.5" /> ERROR
            </span>
          ) : (
            <span className="text-slate-500">DISCONNECTED</span>
          )}
        </div>
      </div>
    );
  };

  const zBroker = brokerByCode('zerodha');
  const dBroker = brokerByCode('dhan');
  const aBroker = brokerByCode('angelone');
  const sec = data?.security_status;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">Brokers &amp; Daily 2-Step Verification</h1>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Step 2 of 2: Manually complete daily broker verification after each 06:00 IST reset. Scheduled strategies deploy automatically once today&apos;s verification passes.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleDailyLogin}
            disabled={dailyLoggingIn || loading}
            className="vibrant-violet-btn flex items-center gap-2 rounded-lg px-3.5 py-2 text-xs font-semibold disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            <KeyRound className={`h-3.5 w-3.5 ${dailyLoggingIn ? 'animate-pulse' : ''}`} />
            <span>{dailyLoggingIn ? 'Checking 2FA Status…' : 'Check 2FA Status'}</span>
          </button>
          <button
            type="button"
            onClick={handleSync}
            disabled={syncing || loading}
            className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white/85 px-3.5 py-2 text-xs font-medium text-slate-700 shadow-xs transition-colors hover:border-violet-500/45 hover:text-slate-900 disabled:opacity-50 whitespace-nowrap shrink-0 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? 'animate-spin text-violet-500 dark:text-violet-300' : ''}`} />
            <span>Sync Live Portfolio</span>
          </button>
        </div>
      </div>

      {sec && (
        <div
          role="status"
          className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-xs ${
            sec.broker_2fa_verified
              ? 'border-emerald-500/35 bg-emerald-50/90 text-emerald-800 dark:border-emerald-400/30 dark:bg-emerald-400/10 dark:text-emerald-200'
              : 'border-amber-500/35 bg-amber-50/90 text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200'
          }`}
        >
          <div className="flex items-center gap-2.5">
            {sec.broker_2fa_verified ? (
              <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-300" />
            ) : (
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
            )}
            <span>
              <span className="font-semibold">
                {sec.broker_2fa_verified
                  ? `Step 2 Verified Today (${sec.verified_broker})`
                  : 'Step 2 Pending: Daily Authenticator OTP Required'}
              </span>{' '}
              {sec.broker_2fa_verified
                ? `· Authenticator OTP verified at ${sec.verified_at ? sec.verified_at.slice(11, 16) : 'today'} IST · Scheduled strategies are unlocked for today.`
                : '· Your broker credentials stay saved — enter today’s Authenticator OTP manually below. Due schedules deploy automatically once verified.'}
            </span>
          </div>
          <span className="font-mono text-[11px] font-semibold">
            {sec.broker_2fa_verified ? 'OTP VERIFIED' : 'ENTER DAILY OTP'}
          </span>
        </div>
      )}

      {statusMsg && (
        <div
          role="status"
          className={`rounded-lg border px-4 py-2.5 text-xs ${
            statusMsg.type === 'ok'
              ? 'border-emerald-500/35 bg-emerald-500/12 text-emerald-800 dark:border-emerald-400/30 dark:bg-emerald-400/10 dark:text-emerald-200'
              : 'border-rose-500/35 bg-rose-500/12 text-rose-700 dark:border-rose-400/30 dark:bg-rose-400/10 dark:text-rose-300'
          }`}
        >
          {statusMsg.text}
        </div>
      )}

      {/* Live Stream & Scrip Master Status Bar */}
      <div className="glass-panel flex flex-wrap items-center justify-between gap-3 rounded-xl px-4 py-3 font-mono text-xs">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span className="text-slate-500 dark:text-slate-400">
            Stream:{' '}
            <span className={data?.feed_status?.ws_connected ? 'font-semibold text-emerald-600 dark:text-emerald-300' : 'font-semibold text-violet-600 dark:text-violet-300'}>
              {data?.feed_status?.feed_mode || 'Async Live Feed'}
            </span>
          </span>
          <span className="text-slate-400 dark:text-slate-600">·</span>
          <span className="text-slate-500 dark:text-slate-400">
            Option Tokens: <span className="font-semibold text-slate-900 dark:text-slate-200">{data?.feed_status?.subscribed_options ?? 0}</span>
          </span>
          <span className="text-slate-400 dark:text-slate-600">·</span>
          <span className="text-slate-500 dark:text-slate-400">
            Scrip Master:{' '}
            <span className="font-semibold text-slate-900 dark:text-slate-200">
              {(data?.instrument_status?.contracts_count ?? 0).toLocaleString('en-IN')} contracts
            </span>
          </span>
          {data?.instrument_status?.updated_at && (
            <>
              <span className="text-slate-400 dark:text-slate-600">·</span>
              <span className="text-slate-500">Updated {data.instrument_status.updated_at.slice(11, 19)} IST</span>
            </>
          )}
        </div>
        <button
          type="button"
          onClick={handleRefreshScripMaster}
          disabled={refreshingMaster}
          className="rounded-lg border border-slate-300 bg-white/85 px-3 py-1.5 text-[11px] font-medium text-slate-700 shadow-xs transition-colors hover:border-violet-500/45 hover:text-violet-700 disabled:opacity-50 whitespace-nowrap shrink-0 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/40 dark:hover:text-violet-300"
        >
          {refreshingMaster ? 'Syncing Contracts…' : 'Refresh Scrip Master'}
        </button>
      </div>

      {/* 3 Broker Integration Cards */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        {/* ZERODHA KITE */}
        <div className="glass-panel flex flex-col justify-between rounded-xl p-4">
          <div>
            {renderStatusHeader(zBroker, 'Zerodha Kite', 'api.kite.trade · Kite Connect v3')}
            {zBroker?.status === 'CONNECTED' && (
              <div className="mb-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 font-mono text-xs tabular-nums dark:border-emerald-400/25 dark:bg-emerald-400/10">
                <div className="flex justify-between text-slate-700 dark:text-slate-200">
                  <span>Available Margin</span>
                  <span className="font-semibold text-emerald-700 dark:text-emerald-300">{formatINR(zBroker.margin_available, true)}</span>
                </div>
                <div className="mt-1 flex justify-between text-[11px] text-slate-500 dark:text-slate-400">
                  <span>User {zBroker.client_id || 'Verified'}</span>
                  <span>RTT {zBroker.feed_latency_ms}ms</span>
                </div>
                {zBroker.last_verified_at && (
                  <div className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
                    Last login: {formatVerifiedIst(zBroker.last_verified_at)}
                  </div>
                )}
              </div>
            )}
            {zBroker?.status === 'EXPIRED' && (
              <div className="mb-3 rounded border border-amber-500/35 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200">
                Today&apos;s Kite session expired (06:00 IST reset). Paste a new Request Token or Access Token to complete daily login.
              </div>
            )}
            {zBroker?.last_error && zBroker?.status !== 'EXPIRED' && (
              <div className="mb-3 rounded border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-700 dark:border-rose-400/25 dark:bg-rose-400/10 dark:text-rose-300">
                {zBroker.last_error}
              </div>
            )}

            <div className="space-y-2.5">
              <div>
                <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">API Key</label>
                <input
                  type="text"
                  value={zApiKey}
                  onChange={(e) => setZApiKey(e.target.value)}
                  placeholder={zBroker?.has_api_key ? `${zBroker.api_key_masked} (Saved)` : 'Kite API Key'}
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">API Secret</label>
                  <input
                    type="password"
                    autoComplete="off"
                    value={zApiSecret}
                    onChange={(e) => setZApiSecret(e.target.value)}
                    placeholder={zBroker?.has_api_secret ? '•••• (Saved)' : 'For token exchange'}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">Request Token (2FA)</label>
                  <input
                    type="text"
                    autoComplete="off"
                    value={zRequestToken}
                    onChange={(e) => setZRequestToken(e.target.value)}
                    placeholder="Optional if Access Token set"
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">Access Token (Direct)</label>
                <input
                  type="password"
                  autoComplete="off"
                  value={zAccessToken}
                  onChange={(e) => setZAccessToken(e.target.value)}
                  placeholder="Active Kite access_token"
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                />
              </div>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-violet-500/15 pt-3 dark:border-violet-300/15">
            <button
              type="button"
              onClick={() =>
                handleConnect('zerodha', {
                  api_key: zApiKey,
                  api_secret: zApiSecret,
                  request_token: zRequestToken,
                  access_token: zAccessToken,
                })
              }
              disabled={busyBroker === 'zerodha'}
              className="mint-gloss-btn flex-1 rounded-lg px-3 py-2 text-xs font-semibold disabled:opacity-50"
            >
              {busyBroker === 'zerodha' ? 'Verifying…' : 'Connect Zerodha'}
            </button>
            <button
              type="button"
              onClick={handleOpenZerodhaOAuth}
              title="Generate Kite Login URL"
              className="rounded-lg border border-slate-300 bg-white/85 p-2 text-slate-600 shadow-xs hover:text-slate-900 dark:border-slate-400/20 dark:bg-slate-900/50 dark:text-slate-300 dark:shadow-none dark:hover:text-white"
            >
              <ExternalLink className="h-3.5 w-3.5" />
            </button>
            {(zBroker?.status === 'CONNECTED' || zBroker?.status === 'EXPIRED') && (
              <>
                {zBroker?.status === 'CONNECTED' && !zBroker.is_primary && (
                  <button
                    type="button"
                    onClick={() => handleSetPrimary('zerodha')}
                    className="rounded-lg border border-slate-300 bg-white/85 px-2.5 py-2 text-[11px] text-slate-700 hover:text-slate-900 dark:border-slate-400/20 dark:bg-transparent dark:text-slate-300 dark:hover:text-white"
                  >
                    Primary
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => handleDisconnect('zerodha')}
                  title="Disconnect"
                  className="rounded-lg border border-rose-500/35 p-2 text-rose-600 hover:bg-rose-500/10 dark:border-rose-400/30 dark:text-rose-400 dark:hover:bg-rose-400/10"
                >
                  <Unplug className="h-3.5 w-3.5" />
                </button>
              </>
            )}
          </div>
        </div>

        {/* DHAN HQ v2 */}
        <div className="glass-panel flex flex-col justify-between rounded-xl p-4">
          <div>
            {renderStatusHeader(dBroker, 'Dhan HQ v2', 'api.dhan.co/v2 · Options & Equity')}
            {dBroker?.status === 'CONNECTED' && (
              <div className="mb-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 font-mono text-xs tabular-nums dark:border-emerald-400/25 dark:bg-emerald-400/10">
                <div className="flex justify-between text-slate-700 dark:text-slate-200">
                  <span>Available Balance</span>
                  <span className="font-semibold text-emerald-700 dark:text-emerald-300">{formatINR(dBroker.margin_available, true)}</span>
                </div>
                <div className="mt-1 flex justify-between text-[11px] text-slate-500 dark:text-slate-400">
                  <span>Client {dBroker.client_id}</span>
                  <span>RTT {dBroker.feed_latency_ms}ms</span>
                </div>
                {dBroker.last_verified_at && (
                  <div className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
                    Last login: {formatVerifiedIst(dBroker.last_verified_at)}
                  </div>
                )}
              </div>
            )}
            {dBroker?.status === 'EXPIRED' && (
              <div className="mb-3 rounded border border-amber-500/35 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200">
                Today&apos;s Dhan token expired (06:00 IST reset). Paste a fresh JWT token to complete daily login.
              </div>
            )}
            {dBroker?.last_error && dBroker?.status !== 'EXPIRED' && (
              <div className="mb-3 rounded border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-700 dark:border-rose-400/25 dark:bg-rose-400/10 dark:text-rose-300">
                {dBroker.last_error}
              </div>
            )}

            <div className="space-y-2.5">
              <div>
                <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">
                  Dhan Client ID {dBroker?.client_id && <span className="text-emerald-600 dark:text-emerald-300">· Saved</span>}
                </label>
                <input
                  type="text"
                  value={dClientId}
                  onChange={(e) => setDClientId(e.target.value)}
                  placeholder={dBroker?.client_id ? `${dBroker.client_id} (Saved)` : 'e.g. 1100458921'}
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">Dhan Access Token (JWT)</label>
                <textarea
                  rows={4}
                  value={dAccessToken}
                  onChange={(e) => setDAccessToken(e.target.value)}
                  placeholder="Paste JWT token from web.dhan.co -> My Profile -> DhanHQ Trading APIs"
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                />
              </div>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-violet-500/15 pt-3 dark:border-violet-300/15">
            <button
              type="button"
              onClick={() => handleConnect('dhan', { client_id: dClientId, access_token: dAccessToken })}
              disabled={busyBroker === 'dhan'}
              className="mint-gloss-btn flex-1 rounded-lg px-3 py-2 text-xs font-semibold disabled:opacity-50"
            >
              {busyBroker === 'dhan' ? 'Verifying…' : 'Connect Dhan HQ'}
            </button>
            {(dBroker?.status === 'CONNECTED' || dBroker?.status === 'EXPIRED') && (
              <>
                {dBroker?.status === 'CONNECTED' && !dBroker.is_primary && (
                  <button
                    type="button"
                    onClick={() => handleSetPrimary('dhan')}
                    className="rounded-lg border border-slate-300 bg-white/85 px-2.5 py-2 text-[11px] text-slate-700 hover:text-slate-900 dark:border-slate-400/20 dark:bg-transparent dark:text-slate-300 dark:hover:text-white"
                  >
                    Primary
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => handleDisconnect('dhan')}
                  title="Disconnect"
                  className="rounded-lg border border-rose-500/35 p-2 text-rose-600 hover:bg-rose-500/10 dark:border-rose-400/30 dark:text-rose-400 dark:hover:bg-rose-400/10"
                >
                  <Unplug className="h-3.5 w-3.5" />
                </button>
              </>
            )}
          </div>
        </div>

        {/* ANGEL ONE SMARTAPI */}
        <div className="glass-panel flex flex-col justify-between rounded-xl p-4">
          <div>
            {renderStatusHeader(aBroker, 'Angel One SmartAPI', 'apiconnect.angelone.in · Daily 2-Step Auth')}
            {aBroker?.status === 'CONNECTED' && (
              <div className="mb-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 font-mono text-xs tabular-nums dark:border-emerald-400/25 dark:bg-emerald-400/10">
                <div className="flex justify-between text-slate-700 dark:text-slate-200">
                  <span>Available Cash</span>
                  <span className="font-semibold text-emerald-700 dark:text-emerald-300">{formatINR(aBroker.margin_available, true)}</span>
                </div>
                <div className="mt-1 flex justify-between text-[11px] text-slate-500 dark:text-slate-400">
                  <span>Client {aBroker.client_id}</span>
                  <span>RTT {aBroker.feed_latency_ms}ms</span>
                </div>
                {aBroker.last_verified_at && (
                  <div className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
                    2-Step verified: {formatVerifiedIst(aBroker.last_verified_at)}
                  </div>
                )}
              </div>
            )}
            {aBroker?.status === 'EXPIRED' && (
              <div className="mb-3 rounded border border-amber-500/35 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200">
                {aBroker.has_api_key && aBroker.client_id && aBroker.has_pin
                  ? 'Daily session reset (06:00 IST). Saved API Key, Client Code & PIN are ready — enter today’s 6-digit Authenticator OTP below.'
                  : 'Daily session expired (06:00 IST reset). Saved credentials reuse automatically once filled; enter your Authenticator OTP below.'}
              </div>
            )}
            {aBroker?.last_error && aBroker?.status !== 'EXPIRED' && (
              <div className="mb-3 rounded border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-700 dark:border-rose-400/25 dark:bg-rose-400/10 dark:text-rose-300">
                {aBroker.last_error}
              </div>
            )}

            <div className="space-y-2.5">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">
                    SmartAPI Key {aBroker?.has_api_key && <span className="text-emerald-600 dark:text-emerald-300">· Saved</span>}
                  </label>
                  <input
                    type="text"
                    autoComplete="off"
                    value={aApiKey}
                    onChange={(e) => setAApiKey(e.target.value)}
                    placeholder={aBroker?.has_api_key ? `${aBroker.api_key_masked} (Saved)` : 'X-PrivateKey'}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">
                    Client Code {aBroker?.client_id && <span className="text-emerald-600 dark:text-emerald-300">· Saved</span>}
                  </label>
                  <input
                    type="text"
                    autoComplete="off"
                    value={aClientCode}
                    onChange={(e) => setAClientCode(e.target.value)}
                    placeholder={aBroker?.client_id ? `${aBroker.client_id} (Saved)` : 'e.g. S61805135'}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">
                    Trading PIN {aBroker?.has_pin && <span className="text-emerald-600 dark:text-emerald-300">· Saved</span>}
                  </label>
                  <input
                    type="password"
                    autoComplete="off"
                    value={aPin}
                    onChange={(e) => setAPin(e.target.value)}
                    placeholder={aBroker?.has_pin ? '•••• (Saved)' : '4-digit PIN (saves)'}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-semibold text-amber-700 dark:text-amber-300">
                    Authenticator OTP (Daily)
                  </label>
                  <input
                    type="text"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    value={aTotpSecret}
                    onChange={(e) => setATotpSecret(e.target.value)}
                    placeholder="6-digit OTP from app"
                    className="glass-input w-full rounded-lg border-amber-500/40 px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-600 dark:text-slate-400">Or Direct JWT Token</label>
                <input
                  type="password"
                  autoComplete="off"
                  value={aJwtToken}
                  onChange={(e) => setAJwtToken(e.target.value)}
                  placeholder="Optional if PIN + Authenticator OTP provided"
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
                />
              </div>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-violet-500/15 pt-3 dark:border-violet-300/15">
            <button
              type="button"
              onClick={() =>
                handleConnect('angelone', {
                  api_key: aApiKey,
                  client_id: aClientCode,
                  password_pin: aPin,
                  totp_secret: aTotpSecret,
                  access_token: aJwtToken,
                })
              }
              disabled={busyBroker === 'angelone'}
              className="mint-gloss-btn flex-1 rounded-lg px-3 py-2 text-xs font-semibold disabled:opacity-50"
            >
              {busyBroker === 'angelone' ? 'Verifying OTP…' : 'Verify OTP & Connect'}
            </button>
            {(aBroker?.status === 'CONNECTED' || aBroker?.status === 'EXPIRED') && (
              <>
                {aBroker?.status === 'CONNECTED' && !aBroker.is_primary && (
                  <button
                    type="button"
                    onClick={() => handleSetPrimary('angelone')}
                    className="rounded-lg border border-slate-300 bg-white/85 px-2.5 py-2 text-[11px] text-slate-700 hover:text-slate-900 dark:border-slate-400/20 dark:bg-transparent dark:text-slate-300 dark:hover:text-white"
                  >
                    Primary
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => handleDisconnect('angelone')}
                  title="Disconnect"
                  className="rounded-lg border border-rose-500/35 p-2 text-rose-600 hover:bg-rose-500/10 dark:border-rose-400/30 dark:text-rose-400 dark:hover:bg-rose-400/10"
                >
                  <Unplug className="h-3.5 w-3.5" />
                </button>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Cross-Broker Portfolio & Paper Wallet */}
      <div className="glass-panel rounded-xl p-4">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-violet-500/15 pb-3 dark:border-violet-300/15">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: 'positions', label: `Live Broker Positions (${data?.live_positions.length || 0})` },
                { id: 'holdings', label: `Live Holdings (${data?.live_holdings.length || 0})` },
                { id: 'orders', label: `Live Order Book (${data?.live_orders.length || 0})` },
                { id: 'paper', label: 'Paper Trading Wallet' },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                  activeTab === tab.id
                    ? 'border border-violet-500/40 bg-violet-500/12 text-violet-700 dark:border-violet-400/35 dark:bg-violet-400/15 dark:text-violet-200'
                    : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {activeTab === 'positions' && (
          <div>
            {!data || data.live_positions.length === 0 ? (
              <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
                No open live broker positions fetched. Connect Zerodha, Dhan, or Angel One above and click{' '}
                <span className="font-medium text-slate-800 dark:text-slate-200">Sync Live Portfolio</span>.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-violet-500/15 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                      <th className="py-2 pr-3">Broker</th>
                      <th className="py-2 pr-3">Symbol</th>
                      <th className="py-2 pr-3">Exchange</th>
                      <th className="py-2 pr-3">Product</th>
                      <th className="py-2 pr-3 text-right">Net Qty</th>
                      <th className="py-2 pr-3 text-right">Avg Price</th>
                      <th className="py-2 pr-3 text-right">LTP</th>
                      <th className="py-2 text-right">P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                    {data.live_positions.map((p, i) => (
                      <tr key={i} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/5">
                        <td className="py-2.5 pr-3 uppercase text-violet-600 dark:text-violet-300">{p.broker}</td>
                        <td className="py-2.5 pr-3 font-semibold text-slate-900 dark:text-white">{p.symbol}</td>
                        <td className="py-2.5 pr-3 text-slate-500 dark:text-slate-400">{p.exchange}</td>
                        <td className="py-2.5 pr-3 text-slate-500 dark:text-slate-400">{p.product}</td>
                        <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{p.qty}</td>
                        <td className="py-2.5 pr-3 text-right text-slate-700 dark:text-slate-300">{p.avg_price.toFixed(2)}</td>
                        <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{p.ltp.toFixed(2)}</td>
                        <td className={`py-2.5 text-right font-semibold ${p.pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'}`}>
                          {formatINR(p.pnl, true)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {activeTab === 'holdings' && (
          <div>
            {data?.live_holdings.length ? (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-violet-500/15 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                      <th className="py-2 pr-3">Symbol</th>
                      <th className="py-2 pr-3">Exchange</th>
                      <th className="py-2 pr-3 text-right">Qty</th>
                      <th className="py-2 pr-3 text-right">Avg Price</th>
                      <th className="py-2 pr-3 text-right">LTP</th>
                      <th className="py-2 text-right">P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                    {data.live_holdings.map((h, i) => {
                      const sym = String(h.tradingsymbol ?? h.tradingSymbol ?? h.symbol ?? '—');
                      const exch = String(h.exchange ?? 'NSE');
                      const qty = Number(h.quantity ?? h.totalQty ?? h.holdingquantity ?? 0);
                      const avg = Number(h.average_price ?? h.avgCostPrice ?? h.averageprice ?? 0);
                      const ltp = Number(h.last_price ?? h.ltp ?? 0);
                      const pnl = Number(h.pnl ?? h.profitandloss ?? (ltp - avg) * qty);
                      return (
                        <tr key={i} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/5">
                          <td className="py-2.5 pr-3 font-semibold text-slate-900 dark:text-white">{sym}</td>
                          <td className="py-2.5 pr-3 text-slate-500 dark:text-slate-400">{exch}</td>
                          <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{qty}</td>
                          <td className="py-2.5 pr-3 text-right text-slate-700 dark:text-slate-300">{avg.toFixed(2)}</td>
                          <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{ltp.toFixed(2)}</td>
                          <td className={`py-2.5 text-right font-semibold ${pnl >= 0 ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'}`}>
                            {formatINR(pnl, true)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
                No live demat holdings fetched. Connect a broker API above to stream live holdings.
              </div>
            )}
          </div>
        )}

        {activeTab === 'orders' && (
          <div>
            {data?.live_orders.length ? (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs font-mono tabular-nums">
                  <thead>
                    <tr className="border-b border-violet-500/15 text-[11px] uppercase tracking-wider text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
                      <th className="py-2 pr-3">Order ID</th>
                      <th className="py-2 pr-3">Symbol</th>
                      <th className="py-2 pr-3">Side</th>
                      <th className="py-2 pr-3">Type</th>
                      <th className="py-2 pr-3 text-right">Qty</th>
                      <th className="py-2 pr-3 text-right">Price</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-violet-500/10 dark:divide-violet-300/10">
                    {data.live_orders.map((o, i) => {
                      const orderId = String(o.order_id ?? o.orderId ?? o.orderid ?? '');
                      const sym = String(o.tradingsymbol ?? o.tradingSymbol ?? '—');
                      const side = String(o.transaction_type ?? o.transactionType ?? o.transactiontype ?? '—');
                      const oType = String(o.order_type ?? o.orderType ?? o.ordertype ?? '—');
                      const qty = Number(o.quantity ?? 0);
                      const price = Number(o.average_price ?? o.price ?? 0);
                      const status = String(o.status ?? o.orderStatus ?? o.orderstatus ?? '—');
                      const brokerGuess = o.orderId ? 'dhan' : o.orderid ? 'angelone' : 'zerodha';
                      const canCancel = /open|pending|trigger/i.test(status) && Boolean(orderId);
                      return (
                        <tr key={orderId || i} className="hover:bg-violet-500/5 dark:hover:bg-violet-400/5">
                          <td className="py-2.5 pr-3 text-slate-500 dark:text-slate-400">#{orderId || i + 1}</td>
                          <td className="py-2.5 pr-3 font-semibold text-slate-900 dark:text-white">{sym}</td>
                          <td className={`py-2.5 pr-3 font-semibold ${side === 'BUY' ? 'text-emerald-600 dark:text-emerald-300' : 'text-rose-600 dark:text-rose-400'}`}>
                            {side}
                          </td>
                          <td className="py-2.5 pr-3 text-slate-700 dark:text-slate-300">{oType}</td>
                          <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{qty}</td>
                          <td className="py-2.5 pr-3 text-right text-slate-800 dark:text-slate-200">{price.toFixed(2)}</td>
                          <td className="py-2.5 pr-3 text-slate-700 dark:text-slate-300">{status}</td>
                          <td className="py-2.5 text-right">
                            {canCancel ? (
                              <button
                                type="button"
                                onClick={() => handleCancelBrokerOrder(brokerGuess, orderId)}
                                disabled={cancellingId === orderId}
                                className="rounded border border-rose-500/40 bg-rose-500/10 px-2 py-0.5 text-[10px] font-semibold text-rose-700 hover:bg-rose-500/20 dark:border-rose-400/40 dark:bg-rose-400/10 dark:text-rose-300 dark:hover:bg-rose-400/20"
                              >
                                {cancellingId === orderId ? 'Cancelling…' : 'Cancel'}
                              </button>
                            ) : (
                              <span className="text-slate-400 dark:text-slate-500">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
                No live broker orders found for the current session.
              </div>
            )}
          </div>
        )}

        {activeTab === 'paper' && (
          <form onSubmit={handleSavePaperCapital} className="flex flex-wrap items-end gap-4 py-2">
            <div>
              <label htmlFor="paper-cap-input" className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-700 dark:text-slate-300">
                <KeyRound className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-300" />
                Paper Trading Capital (INR)
              </label>
              <input
                id="paper-cap-input"
                type="number"
                min={10000}
                step={10000}
                value={paperAmount}
                onChange={(e) => setPaperAmount(e.target.value)}
                className="glass-input w-60 rounded-lg px-3 py-2 font-mono text-sm text-slate-900 dark:text-white"
              />
            </div>
            <button
              type="submit"
              className="mint-gloss-btn rounded-lg px-4 py-2 text-xs font-semibold"
            >
              Update Paper Capital
            </button>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Paper orders fill against live NIFTY / SENSEX &amp; INDIA VIX option pricing with full NSE/BSE statutory charges.
            </p>
          </form>
        )}
      </div>
    </div>
  );
};
