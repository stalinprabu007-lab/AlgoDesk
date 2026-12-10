import React, { useCallback, useEffect, useState } from 'react';
import { X, ArrowUpRight, RefreshCw, Clock } from 'lucide-react';
import { apiRequest } from '../api/client';
import { BrokerConnection, OptionChainResponse } from '../types/trading';
import { formatINR } from '../utils/formatting';

interface OrderTicketModalProps {
  open: boolean;
  onClose: () => void;
  brokers: BrokerConnection[];
  paperCapital: number;
  marketOpen?: boolean;
  marketStatus?: string;
  onOrderSuccess: () => void;
}

export const OrderTicketModal: React.FC<OrderTicketModalProps> = ({
  open,
  onClose,
  brokers,
  paperCapital,
  marketOpen = true,
  marketStatus = '',
  onOrderSuccess,
}) => {
  const [mode, setMode] = useState<'PAPER' | 'LIVE'>('PAPER');
  const [brokerCode, setBrokerCode] = useState<'zerodha' | 'dhan' | 'angelone'>('angelone');
  const [indexSymbol, setIndexSymbol] = useState<'NIFTY' | 'SENSEX'>('NIFTY');
  const [optionType, setOptionType] = useState<'CE' | 'PE'>('CE');
  const [side] = useState<'BUY'>('BUY');
  const [orderType, setOrderType] = useState<'MARKET' | 'LIMIT' | 'SL-M'>('MARKET');
  const [lots, setLots] = useState(2);
  const [limitPrice, setLimitPrice] = useState('');
  const [triggerPrice, setTriggerPrice] = useState('');
  const [bracketUnit, setBracketUnit] = useState<'PTS' | 'PCT'>('PTS');
  const [targetVal, setTargetVal] = useState(20);
  const [slVal, setSlVal] = useState(10);
  const [securityId, setSecurityId] = useState('');
  const [symbolToken, setSymbolToken] = useState('');

  const [chain, setChain] = useState<OptionChainResponse | null>(null);
  const [selectedStrike, setSelectedStrike] = useState<number>(0);
  const [loadingChain, setLoadingChain] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  const connectedBrokers = brokers.filter((b) => b.status === 'CONNECTED');

  useEffect(() => {
    if (!open) return;
    const primaryConnected = connectedBrokers.find((b) => b.is_primary) || connectedBrokers[0];
    const primaryConfigured = brokers.find((b) => b.is_primary);
    setBrokerCode((primaryConnected || primaryConfigured)?.broker_code || 'angelone');
  }, [open, brokers]);

  const fetchChain = useCallback(
    (preserveStrike: boolean) => {
      setLoadingChain(true);
      apiRequest<OptionChainResponse>(`/api/market/option-chain?index=${indexSymbol}`)
        .then((res) => {
          setChain(res);
          setSelectedStrike((prev) => {
            if (preserveStrike && prev && res.rows.some((r) => r.strike === prev)) {
              return prev;
            }
            return (optionType === 'CE' ? res.itm1_ce : res.itm1_pe) || res.atm_strike;
          });
        })
        .catch((err) => setError(err instanceof Error ? err.message : 'Failed to load option chain'))
        .finally(() => setLoadingChain(false));
    },
    [indexSymbol, optionType]
  );

  useEffect(() => {
    if (!open) return;
    setError('');
    fetchChain(false);
    const timer = setInterval(() => fetchChain(true), 8000);
    return () => clearInterval(timer);
  }, [open, indexSymbol]);

  if (!open) return null;

  const selectedRow =
    chain?.rows.find((r) => r.strike === selectedStrike) ||
    chain?.rows[Math.floor((chain?.rows.length || 0) / 2)];
  const activeOption = selectedRow ? (optionType === 'CE' ? selectedRow.ce : selectedRow.pe) : null;
  const lotSize = chain?.lot_size || (indexSymbol === 'NIFTY' ? 65 : 20);
  const qty = Math.max(1, lots) * lotSize;
  const effectivePrice =
    orderType === 'LIMIT' && Number(limitPrice) > 0
      ? Number(limitPrice)
      : orderType === 'SL-M' && Number(triggerPrice) > 0
      ? Number(triggerPrice)
      : activeOption?.price || 0;
  const estValue = effectivePrice * qty;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    if (!marketOpen) {
      setError(`Market is closed (${marketStatus || 'Outside Mon–Fri 09:15–15:30 IST'}). Orders are paused until market open.`);
      return;
    }
    if (!selectedStrike) {
      setError('Wait for live option chain strike to load.');
      return;
    }
    if (orderType === 'LIMIT' && !(Number(limitPrice) > 0)) {
      setError('Enter a valid Limit Price.');
      return;
    }
    if (orderType === 'SL-M' && !(Number(triggerPrice) > 0)) {
      setError('Enter a valid Stop-Loss Trigger Price.');
      return;
    }
    setSubmitting(true);
    try {
      await apiRequest('/api/orders', {
        method: 'POST',
        body: JSON.stringify({
          mode,
          broker_code: mode === 'PAPER' ? 'paper' : brokerCode,
          index_symbol: indexSymbol,
          strike: selectedStrike,
          option_type: optionType,
          side,
          order_type: orderType,
          lots,
          price: orderType === 'LIMIT' ? Number(limitPrice) : effectivePrice,
          trigger_price: orderType === 'SL-M' ? Number(triggerPrice) : 0,
          ...(bracketUnit === 'PTS'
            ? { target_pts: targetVal, sl_pts: slVal }
            : { target_pct: targetVal, sl_pct: slVal }),
          security_id: securityId.trim(),
          symbol_token: symbolToken.trim(),
        }),
      });
      onOrderSuccess();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Order execution failed');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 dark:bg-[#05040A]/80 backdrop-blur-sm p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="order-ticket-title"
        className="glass-panel w-full max-w-xl rounded-xl text-[#18132B] dark:text-white"
      >
        <div className="flex items-center justify-between border-b border-violet-500/15 dark:border-violet-300/15 px-5 py-4">
          <div>
            <h2 id="order-ticket-title" className="text-base font-semibold text-slate-900 dark:text-white">
              Order Execution Ticket
            </h2>
            <p className="font-mono text-xs text-slate-500 dark:text-slate-400 tabular-nums">
              {chain
                ? `${chain.index_symbol} Spot ${chain.spot.toFixed(2)} · 09:15 ${chain.spot_915_close?.toFixed(2) || '—'} · VIX ${chain.vix.toFixed(2)}`
                : 'Syncing live spot…'}
            </p>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => fetchChain(true)}
              aria-label="Refresh live option chain"
              title="Refresh live option chain"
              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-900/5 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-400/10 dark:hover:text-white"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingChain ? 'animate-spin text-emerald-600 dark:text-emerald-300' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close order ticket"
              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-900/5 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-400/10 dark:hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 p-5">
          {/* Execution Route */}
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Execution Mode
              </label>
              <div className="grid grid-cols-2 gap-1 rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-1">
                <button
                  type="button"
                  onClick={() => setMode('PAPER')}
                  className={`rounded-md py-1.5 text-xs font-semibold transition-colors ${
                    mode === 'PAPER'
                      ? 'vibrant-violet-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  Paper Engine
                </button>
                <button
                  type="button"
                  onClick={() => setMode('LIVE')}
                  className={`rounded-md py-1.5 text-xs font-semibold transition-colors ${
                    mode === 'LIVE'
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  Live Broker
                </button>
              </div>
            </div>

            {mode === 'LIVE' ? (
              <div>
                <label htmlFor="order-broker" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Broker Route
                </label>
                <select
                  id="order-broker"
                  value={brokerCode}
                  onChange={(e) => setBrokerCode(e.target.value as 'zerodha' | 'dhan' | 'angelone')}
                  className="glass-input w-full rounded-lg px-3 py-2 text-xs font-medium text-slate-900 dark:text-white"
                >
                  <option value="angelone" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">
                    Angel One SmartAPI {connectedBrokers.some((b) => b.broker_code === 'angelone') ? '(Connected)' : '(Disconnected)'}
                  </option>
                  <option value="zerodha" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">
                    Zerodha Kite {connectedBrokers.some((b) => b.broker_code === 'zerodha') ? '(Connected)' : '(Disconnected)'}
                  </option>
                  <option value="dhan" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">
                    Dhan HQ v2 {connectedBrokers.some((b) => b.broker_code === 'dhan') ? '(Connected)' : '(Disconnected)'}
                  </option>
                </select>
              </div>
            ) : (
              <div>
                <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Paper Wallet Available
                </div>
                <div className="glass-input rounded-lg px-3 py-2 font-mono text-xs font-semibold text-emerald-600 dark:text-emerald-300 tabular-nums">
                  {formatINR(paperCapital, true)}
                </div>
              </div>
            )}
          </div>

          {/* Index, Strike, CE/PE */}
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label htmlFor="order-index" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Index
              </label>
              <select
                id="order-index"
                value={indexSymbol}
                onChange={(e) => setIndexSymbol(e.target.value as 'NIFTY' | 'SENSEX')}
                className="glass-input w-full rounded-lg px-3 py-2 text-xs font-medium text-slate-900 dark:text-white"
              >
                <option value="NIFTY" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">NIFTY (Lot 65)</option>
                <option value="SENSEX" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">SENSEX (Lot 20)</option>
              </select>
            </div>

            <div>
              <label htmlFor="order-strike" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Strike ({chain?.expiry || 'Weekly'})
              </label>
              <select
                id="order-strike"
                value={selectedStrike}
                onChange={(e) => setSelectedStrike(Number(e.target.value))}
                disabled={loadingChain && !chain}
                className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs font-medium text-slate-900 dark:text-white"
              >
                {!chain?.rows.length && <option value={0}>Loading live strikes…</option>}
                {chain?.rows.map((r) => {
                  const tags: string[] = [];
                  if (r.is_atm) tags.push('ATM');
                  if (r.is_itm1_ce) tags.push('ITM1 CE');
                  if (r.is_itm1_pe) tags.push('ITM1 PE');
                  return (
                    <option key={r.strike} value={r.strike} className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">
                      {r.strike} {tags.length ? `(${tags.join(' · ')})` : ''}
                    </option>
                  );
                })}
              </select>
            </div>

            <div>
              <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Option Type
              </label>
              <div className="grid grid-cols-2 gap-1 rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-1">
                <button
                  type="button"
                  onClick={() => setOptionType('CE')}
                  className={`rounded-md py-1.5 text-xs font-semibold transition-colors ${
                    optionType === 'CE'
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  CE
                </button>
                <button
                  type="button"
                  onClick={() => setOptionType('PE')}
                  className={`rounded-md py-1.5 text-xs font-semibold transition-colors ${
                    optionType === 'PE'
                      ? 'bg-gradient-to-b from-rose-500 to-rose-600 text-white shadow-sm'
                      : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                  }`}
                >
                  PE
                </button>
              </div>
            </div>
          </div>

          {/* Live Option Quote & Greeks Strip */}
          {activeOption && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 px-3.5 py-2.5 font-mono text-xs tabular-nums">
              <div>
                <span className="text-slate-500 dark:text-slate-400">Live LTP </span>
                <span className="font-semibold text-emerald-600 dark:text-emerald-300">₹{activeOption.price.toFixed(2)}</span>
                {chain?.fetched_at && (
                  <span className="ml-2 text-[10px] text-slate-500">{chain.fetched_at.slice(11, 19)} IST</span>
                )}
              </div>
              <div className="flex items-center gap-3 text-[11px] text-slate-500 dark:text-slate-400">
                <span>Δ {activeOption.delta.toFixed(2)}</span>
                <span>Γ {activeOption.gamma.toFixed(4)}</span>
                <span>Θ {activeOption.theta.toFixed(1)}</span>
                <span>ν {activeOption.vega.toFixed(1)}</span>
              </div>
            </div>
          )}

          {/* Side, Order Type, Lots */}
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Side (Option Long)
              </label>
              <div className="flex items-center justify-center gap-1 rounded-lg border border-emerald-500/35 bg-emerald-500/12 text-emerald-700 dark:border-emerald-400/30 dark:bg-emerald-400/15 dark:text-emerald-200 py-2 text-xs font-semibold">
                <ArrowUpRight className="h-3.5 w-3.5" /> BUY
              </div>
            </div>

            <div>
              <label htmlFor="order-type" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Order Type
              </label>
              <select
                id="order-type"
                value={orderType}
                onChange={(e) => setOrderType(e.target.value as 'MARKET' | 'LIMIT' | 'SL-M')}
                className="glass-input w-full rounded-lg px-3 py-2 text-xs font-medium text-slate-900 dark:text-white"
              >
                <option value="MARKET" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">MARKET</option>
                <option value="LIMIT" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">LIMIT</option>
                <option value="SL-M" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">SL-M</option>
              </select>
            </div>

            <div>
              <label htmlFor="order-lots" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Lots ({qty} qty)
              </label>
              <input
                id="order-lots"
                type="number"
                min={1}
                max={100}
                value={lots}
                onChange={(e) => setLots(Math.max(1, Number(e.target.value) || 1))}
                className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 dark:text-white"
              />
            </div>
          </div>

          {/* Bracket Unit + Price / Trigger Price / Target / SL */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Bracket &amp; Price Settings
              </span>
              <div className="flex items-center rounded border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-0.5 font-mono text-[10px]">
                <button
                  type="button"
                  onClick={() => {
                    setBracketUnit('PTS');
                    setTargetVal(20);
                    setSlVal(10);
                  }}
                  className={`rounded px-2 py-0.5 ${
                    bracketUnit === 'PTS' ? 'mint-gloss-btn font-semibold' : 'text-slate-500 dark:text-slate-400'
                  }`}
                >
                  Points
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setBracketUnit('PCT');
                    setTargetVal(30);
                    setSlVal(15);
                  }}
                  className={`rounded px-2 py-0.5 ${
                    bracketUnit === 'PCT' ? 'mint-gloss-btn font-semibold' : 'text-slate-500 dark:text-slate-400'
                  }`}
                >
                  %
                </button>
              </div>
            </div>

            <div className="grid grid-cols-3 gap-3">
              {orderType === 'LIMIT' ? (
                <div>
                  <label htmlFor="order-limit-price" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                    Limit Price
                  </label>
                  <input
                    id="order-limit-price"
                    type="number"
                    step="0.05"
                    value={limitPrice}
                    onChange={(e) => setLimitPrice(e.target.value)}
                    placeholder={activeOption ? String(activeOption.price) : '0.00'}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 dark:text-white"
                  />
                </div>
              ) : orderType === 'SL-M' ? (
                <div>
                  <label htmlFor="order-trigger-price" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                    Trigger Price
                  </label>
                  <input
                    id="order-trigger-price"
                    type="number"
                    step="0.05"
                    value={triggerPrice}
                    onChange={(e) => setTriggerPrice(e.target.value)}
                    placeholder={activeOption ? String(activeOption.price) : '0.00'}
                    className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-emerald-600 dark:text-emerald-300"
                  />
                </div>
              ) : (
                <div>
                  <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                    Estimated Value
                  </div>
                  <div className="glass-input rounded-lg px-3 py-2 font-mono text-xs text-slate-800 dark:text-slate-200 tabular-nums">
                    {formatINR(estValue, true)}
                  </div>
                </div>
              )}

              <div>
                <label htmlFor="order-target-val" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Target ({bracketUnit === 'PTS' ? 'Pts' : '%'})
                </label>
                <input
                  id="order-target-val"
                  type="number"
                  min={1}
                  max={500}
                  value={targetVal}
                  onChange={(e) => setTargetVal(Number(e.target.value) || 20)}
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-emerald-600 dark:text-emerald-300"
                />
              </div>

              <div>
                <label htmlFor="order-sl-val" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Stop-Loss ({bracketUnit === 'PTS' ? 'Pts' : '%'})
                </label>
                <input
                  id="order-sl-val"
                  type="number"
                  min={1}
                  max={500}
                  value={slVal}
                  onChange={(e) => setSlVal(Number(e.target.value) || 10)}
                  className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-rose-600 dark:text-rose-400"
                />
              </div>
            </div>
          </div>

          {mode === 'LIVE' && brokerCode === 'dhan' && (
            <div>
              <label htmlFor="dhan-sec-id" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Dhan Exchange Security ID (Required for Dhan v2 Order API)
              </label>
              <input
                id="dhan-sec-id"
                type="text"
                value={securityId}
                onChange={(e) => setSecurityId(e.target.value)}
                placeholder="e.g. 52175"
                className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 dark:text-white"
              />
            </div>
          )}

          {mode === 'LIVE' && brokerCode === 'angelone' && (
            <div>
              <label htmlFor="angel-sym-token" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Angel One Symbol Token (Optional — auto-resolved from Scrip Master if blank)
              </label>
              <input
                id="angel-sym-token"
                type="text"
                value={symbolToken}
                onChange={(e) => setSymbolToken(e.target.value)}
                placeholder="Auto-resolved from Scrip Master (or override token)"
                className="glass-input w-full rounded-lg px-3 py-2 font-mono text-xs text-slate-900 dark:text-white"
              />
            </div>
          )}

          {!marketOpen && (
            <div role="status" className="flex items-center gap-2 rounded-lg border border-amber-500/35 bg-amber-50 text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200 px-3 py-2 text-xs">
              <Clock className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
              <span>
                Market closed ({marketStatus || 'Outside Mon–Fri 09:15–15:30 IST'}). New Paper &amp; Live orders are paused until market opens.
              </span>
            </div>
          )}

          {error && (
            <div role="alert" className="rounded-lg border border-rose-500/35 bg-rose-50 text-rose-700 dark:border-rose-400/30 dark:bg-rose-400/10 dark:text-rose-300 px-3 py-2 text-xs">
              {error}
            </div>
          )}

          <div className="flex items-center justify-end gap-3 border-t border-violet-500/15 dark:border-violet-300/15 pt-4">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-300 bg-white/85 px-4 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:text-white"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || !marketOpen}
              className="mint-gloss-btn rounded-lg px-5 py-2 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-45"
            >
              {!marketOpen
                ? 'Market Closed · Orders Paused'
                : submitting
                ? 'Routing Order…'
                : `${side} ${qty} ${indexSymbol} ${selectedStrike || ''} ${optionType} (${mode})`}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
