import React from 'react';
import { Menu, Power, Plus, RefreshCw, Activity } from 'lucide-react';
import { MarketSnapshot } from '../types/trading';
import { formatNumber } from '../utils/formatting';

interface TopTickerBarProps {
  market: MarketSnapshot | null;
  onRefresh: () => void;
  refreshing: boolean;
  onOpenOrderTicket: () => void;
  onOpenKillSwitch: () => void;
  onOpenMobileNav: () => void;
}

export const TopTickerBar: React.FC<TopTickerBarProps> = ({
  market,
  onRefresh,
  refreshing,
  onOpenOrderTicket,
  onOpenKillSwitch,
  onOpenMobileNav,
}) => {
  const nifty = market?.tickers.NIFTY;
  const sensex = market?.tickers.SENSEX;
  const vix = market?.tickers.INDIAVIX;

  const renderTicker = (label: string, price?: number, change?: number, pct?: number) => {
    const isUp = (change ?? pct ?? 0) >= 0;
    const hasDelta = change !== undefined || pct !== undefined;
    return (
      <div className="flex items-baseline gap-1.5 whitespace-nowrap shrink-0">
        <span className="text-xs sm:text-[13px] font-medium tracking-wider text-slate-400">{label}</span>
        <span className="font-mono text-sm sm:text-[15px] font-semibold text-white tabular-nums">
          {price !== undefined ? formatNumber(price, 2) : '—'}
        </span>
        {hasDelta && (
          <span
            className={`font-mono text-xs sm:text-[13px] font-medium tabular-nums ${
              isUp ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
            {isUp ? '▲' : '▼'}{' '}
            {change !== undefined ? `${isUp ? '+' : '-'}${formatNumber(Math.abs(change), 2)}` : ''}
            {pct !== undefined
              ? `${change !== undefined ? ' ' : ''}(${Math.abs(pct).toFixed(2)}%)`
              : ''}
          </span>
        )}
      </div>
    );
  };

  return (
    <header className="glass-bar flex h-14 shrink-0 items-center justify-between gap-2 sm:gap-3 border-b px-2.5 sm:px-4 lg:px-5">
      <div className="flex min-w-0 flex-1 items-center gap-2 sm:gap-3.5 overflow-x-auto">
        <button
          type="button"
          onClick={onOpenMobileNav}
          aria-label="Open navigation menu"
          className="shrink-0 rounded-md p-1.5 text-slate-300 hover:bg-white/5 hover:text-white lg:hidden"
        >
          <Menu className="h-5 w-5" />
        </button>

        {renderTicker('NIFTY 50', nifty?.price, nifty?.change, nifty?.change_pct)}
        <span className="hidden h-3.5 w-px bg-slate-400/20 sm:inline-block" />
        <div className="hidden sm:block">
          {renderTicker('SENSEX', sensex?.price, sensex?.change, sensex?.change_pct)}
        </div>
        <span className="hidden h-3.5 w-px bg-slate-400/20 md:inline-block" />
        <div className="hidden md:block">
          {renderTicker('INDIA VIX', vix?.price, vix?.change, vix?.change_pct)}
        </div>

        <div
          title={market?.market_status || 'Syncing live market feed'}
          className="hidden items-center gap-1.5 text-[13px] text-slate-300 xl:flex whitespace-nowrap shrink-0"
        >
          <Activity className={`h-4 w-4 ${market?.market_open ? 'text-emerald-300' : 'text-amber-300'}`} />
          <span className="2xl:hidden">{market?.market_open ? 'Live' : 'Closed'}</span>
          <span className="hidden 2xl:inline">{market?.market_status || 'Syncing live market feed…'}</span>
        </div>
      </div>

      <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
        <button
          type="button"
          onClick={onRefresh}
          aria-label="Refresh live quotes"
          title="Refresh live market quotes"
          className="flex h-8 w-8 sm:h-8.5 sm:w-8.5 items-center justify-center rounded-lg border border-slate-400/20 bg-[#0A162D]/80 text-slate-200 transition-colors hover:border-emerald-400/40 hover:text-white"
        >
          <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin text-emerald-300' : ''}`} />
        </button>

        <button
          type="button"
          onClick={onOpenOrderTicket}
          className="mint-gloss-btn flex items-center gap-1 rounded-lg px-2.5 sm:px-3 py-1.5 text-xs sm:text-[13px] font-semibold whitespace-nowrap shrink-0"
        >
          <Plus className="h-3.5 w-3.5 sm:h-4 sm:w-4" />
          <span><span className="hidden sm:inline">New </span>Order</span>
        </button>

        <button
          type="button"
          onClick={onOpenKillSwitch}
          aria-label="Kill switch"
          className="flex items-center gap-1.5 rounded-lg border border-rose-400/35 bg-rose-500/12 px-2 sm:px-3 py-1.5 text-xs sm:text-[13px] font-medium text-rose-200 transition-colors hover:bg-rose-500/22 whitespace-nowrap shrink-0"
        >
          <Power className="h-4 w-4" />
          <span className="hidden sm:inline">Kill switch</span>
        </button>
      </div>
    </header>
  );
};
