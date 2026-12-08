import React from 'react';
import { Menu, Power, Plus, RefreshCw, Activity } from 'lucide-react';
import { MarketSnapshot } from '../types/trading';
import { formatNumber } from '../utils/formatting';
import { ThemeToggle } from './ThemeToggle';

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
        <span className="text-[11px] font-medium tracking-wider text-slate-500 dark:text-slate-400">{label}</span>
        <span className="font-mono text-sm font-semibold text-slate-900 dark:text-white tabular-nums">
          {price !== undefined ? formatNumber(price, 2) : '—'}
        </span>
        {hasDelta && (
          <span
            className={`font-mono text-[11px] font-medium tabular-nums ${
              isUp ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'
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
      <div className="flex min-w-0 flex-1 items-center gap-2 sm:gap-3 overflow-x-auto">
        <button
          type="button"
          onClick={onOpenMobileNav}
          aria-label="Open navigation menu"
          className="shrink-0 rounded-md p-1.5 text-slate-600 dark:text-slate-300 hover:bg-slate-900/5 dark:hover:bg-white/5 hover:text-slate-900 dark:hover:text-white lg:hidden"
        >
          <Menu className="h-5 w-5" />
        </button>

        {renderTicker('NIFTY 50', nifty?.price, nifty?.change, nifty?.change_pct)}
        <span className="hidden h-3.5 w-px bg-slate-300 dark:bg-slate-400/20 sm:inline-block" />
        <div className="hidden sm:block">
          {renderTicker('SENSEX', sensex?.price, sensex?.change, sensex?.change_pct)}
        </div>
        <span className="hidden h-3.5 w-px bg-slate-300 dark:bg-slate-400/20 md:inline-block" />
        <div className="hidden md:block">
          {renderTicker('INDIA VIX', vix?.price, vix?.change, vix?.change_pct)}
        </div>

        <div
          title={market?.market_status || 'Syncing live market feed'}
          className="hidden items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300 xl:flex whitespace-nowrap shrink-0"
        >
          <Activity className={`h-3.5 w-3.5 ${market?.market_open ? 'text-emerald-600 dark:text-emerald-300' : 'text-amber-600 dark:text-amber-300'}`} />
          <span className="2xl:hidden">{market?.market_open ? 'Live' : 'Closed'}</span>
          <span className="hidden 2xl:inline">{market?.market_status || 'Syncing live market feed…'}</span>
        </div>
      </div>

      <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
        <ThemeToggle compact={false} />

        <button
          type="button"
          onClick={onRefresh}
          aria-label="Refresh live quotes"
          title="Refresh live market quotes"
          className="flex h-8 w-8 items-center justify-center rounded-lg border border-blue-500/20 dark:border-slate-400/20 bg-white/85 dark:bg-[#0A162D]/80 text-slate-600 dark:text-slate-200 shadow-xs dark:shadow-none transition-colors hover:border-emerald-500/50 dark:hover:border-emerald-400/40 hover:text-slate-900 dark:hover:text-white"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin text-emerald-600 dark:text-emerald-300' : ''}`} />
        </button>

        <button
          type="button"
          onClick={onOpenOrderTicket}
          className="mint-gloss-btn flex items-center gap-1 rounded-lg px-2.5 sm:px-3 py-1.5 text-xs font-semibold whitespace-nowrap shrink-0"
        >
          <Plus className="h-3.5 w-3.5" />
          <span><span className="hidden sm:inline">New </span>Order</span>
        </button>

        <button
          type="button"
          onClick={onOpenKillSwitch}
          aria-label="Kill switch"
          className="flex items-center gap-1.5 rounded-lg border border-rose-500/35 dark:border-rose-400/35 bg-gradient-to-b from-rose-500/14 to-rose-600/10 dark:bg-rose-500/12 px-2 sm:px-3 py-1.5 text-xs font-medium text-rose-700 dark:text-rose-200 transition-colors hover:from-rose-500/24 hover:to-rose-600/18 whitespace-nowrap shrink-0"
        >
          <Power className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Kill switch</span>
        </button>
      </div>
    </header>
  );
};
