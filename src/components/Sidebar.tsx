import React, { useState } from 'react';
import {
  LayoutGrid,
  Cpu,
  FlaskConical,
  TrendingUp,
  ScrollText,
  PlugZap,
  Zap,
  LogOut,
  X,
  PanelLeftClose,
  PanelLeftOpen,
  CalendarClock,
} from 'lucide-react';
import { NavRoute, UserProfile } from '../types/trading';
import { formatCompactINR } from '../utils/formatting';

interface SidebarProps {
  activeRoute: NavRoute;
  onNavigate: (route: NavRoute) => void;
  user: UserProfile;
  onLogout: () => void;
  primaryBroker: {
    broker_code: string;
    display_name: string;
    status: string;
    client_id: string;
    feed_latency_ms: number;
    margin_available: number;
    margin_used: number;
  } | null;
  feedLatencyMs: number;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

const NAV_ITEMS: Array<{
  id: NavRoute;
  label: string;
  compactLabel?: string;
  icon: React.FC<{ className?: string }>;
}> = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutGrid },
  { id: 'strategies', label: 'Strategies', icon: Cpu },
  { id: 'schedules', label: 'Schedules', icon: CalendarClock },
  { id: 'backtest', label: 'Backtest', icon: FlaskConical },
  { id: 'brokers', label: 'Brokers & API', compactLabel: 'Brokers', icon: PlugZap },
  { id: 'pnl', label: 'P&L', icon: TrendingUp },
  { id: 'logs', label: 'Logs', icon: ScrollText },
];

export const Sidebar: React.FC<SidebarProps> = ({
  activeRoute,
  onNavigate,
  user,
  onLogout,
  primaryBroker,
  feedLatencyMs,
  mobileOpen,
  onCloseMobile,
}) => {
  const [collapsed, setCollapsed] = useState(true);
  const isConnected = primaryBroker?.status === 'CONNECTED';
  const isExpired = primaryBroker?.status === 'EXPIRED';
  const totalMargin = (primaryBroker?.margin_available || 0) + (primaryBroker?.margin_used || 0);
  const marginPct =
    isConnected && totalMargin > 0
      ? Math.min(100, Math.round(((primaryBroker?.margin_used || 0) / totalMargin) * 100))
      : 0;

  const renderAside = (isCompact: boolean) => (
    <aside
      className={`glass-bar flex h-full flex-col border-r border-slate-400/15 transition-[width] duration-200 ${
        isCompact ? 'w-[82px]' : 'w-56'
      }`}
    >
      {/* Brand */}
      <div
        className={`flex items-center ${
          isCompact ? 'flex-col justify-center gap-1 px-1.5 py-3' : 'justify-between px-3.5 py-3.5'
        }`}
      >
        <div className={`flex items-center min-w-0 ${isCompact ? 'flex-col gap-1' : 'gap-2.5'}`}>
          <button
            type="button"
            onClick={() => isCompact && setCollapsed(false)}
            title={isCompact ? 'Expand AlgoDesk menu' : 'AlgoDesk'}
            aria-label="AlgoDesk"
            className="mint-gloss-btn flex h-8.5 w-8.5 shrink-0 items-center justify-center rounded-xl"
          >
            <Zap className="h-4 w-4 fill-current" />
          </button>
          {isCompact ? (
            <span className="font-display text-[11px] font-bold tracking-tight text-white whitespace-nowrap">
              AlgoDesk
            </span>
          ) : (
            <div className="min-w-0">
              <div className="font-display text-sm font-bold tracking-tight text-white whitespace-nowrap">
                AlgoDesk
              </div>
              <div className="text-[11px] text-slate-400 whitespace-nowrap">NIFTY · SENSEX options</div>
            </div>
          )}
        </div>

        {!isCompact && (
          <>
            <button
              type="button"
              onClick={() => setCollapsed(true)}
              aria-label="Collapse sidebar"
              title="Collapse sidebar"
              className="hidden rounded-md p-1 text-slate-400 hover:bg-white/5 hover:text-white lg:inline-flex"
            >
              <PanelLeftClose className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={onCloseMobile}
              aria-label="Close navigation"
              className="rounded-md p-1 text-slate-400 hover:bg-white/5 hover:text-white lg:hidden"
            >
              <X className="h-4 w-4" />
            </button>
          </>
        )}
      </div>

      {/* Navigation */}
      <nav aria-label="Main navigation" className={`flex-1 space-y-1 ${isCompact ? 'px-1.5 py-1.5' : 'px-2.5 py-2'}`}>
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const isActive = activeRoute === item.id;
          return (
            <button
              key={item.id}
              type="button"
              aria-label={item.label}
              title={item.label}
              onClick={() => {
                onNavigate(item.id);
                onCloseMobile();
              }}
              className={`flex w-full items-center ${
                isCompact
                  ? 'flex-col justify-center gap-0.5 px-1 py-2 text-center'
                  : 'gap-2.5 px-3 py-2 text-left'
              } rounded-xl font-medium transition-colors whitespace-nowrap shrink-0 ${
                isActive
                  ? 'border border-emerald-400/35 bg-emerald-400/14 text-emerald-200 shadow-[inset_0_1px_0_rgba(255,255,255,0.1)]'
                  : 'border border-transparent text-slate-400 hover:bg-white/[0.05] hover:text-slate-100'
              }`}
            >
              <Icon className={`h-4 w-4 shrink-0 ${isActive ? 'text-emerald-300' : 'text-slate-400'}`} />
              <span className={isCompact ? 'text-[10.5px] leading-tight' : 'text-[13px]'}>
                {isCompact ? item.compactLabel || item.label : item.label}
              </span>
            </button>
          );
        })}
      </nav>

      {/* Bottom Broker + Expand + Profile */}
      <div className={`space-y-2 border-t border-slate-400/15 ${isCompact ? 'p-1.5' : 'p-2.5'}`}>
        {isCompact ? (
          <>
            <button
              type="button"
              onClick={() => setCollapsed(false)}
              aria-label="Expand sidebar"
              title="Expand sidebar"
              className="flex w-full flex-col items-center justify-center gap-0.5 rounded-xl px-1 py-1.5 text-slate-400 hover:bg-white/5 hover:text-white"
            >
              <PanelLeftOpen className="h-3.5 w-3.5" />
              <span className="text-[10.5px] leading-tight">Expand</span>
            </button>
            <button
              type="button"
              onClick={() => {
                onNavigate('brokers');
                onCloseMobile();
              }}
              title={
                isConnected
                  ? `${primaryBroker?.display_name} (${primaryBroker?.client_id})`
                  : isExpired
                  ? `${primaryBroker?.display_name} · Daily login required`
                  : `Paper ${formatCompactINR(user.paper_capital)}`
              }
              aria-label="Broker connection"
              className="glass-panel-subtle flex w-full flex-col items-center justify-center gap-0.5 rounded-xl px-1 py-1.5 hover:border-emerald-400/30"
            >
              <PlugZap
                className={`h-3.5 w-3.5 ${
                  isConnected ? 'text-emerald-300' : isExpired ? 'text-amber-300' : 'text-sky-300'
                }`}
              />
              <span
                className={`text-[10.5px] font-medium leading-tight ${
                  isExpired ? 'text-amber-300' : 'text-slate-300'
                }`}
              >
                {isConnected ? 'Live API' : isExpired ? 'Expired' : 'Paper'}
              </span>
            </button>
            <button
              type="button"
              onClick={onLogout}
              title={`Sign out (${user.email})`}
              aria-label="Sign out"
              className="flex w-full flex-col items-center justify-center gap-0.5 rounded-xl px-1 py-1.5 text-slate-400 transition-colors hover:bg-white/5 hover:text-rose-300"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span className="text-[10.5px] leading-tight">Sign out</span>
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              onClick={() => {
                onNavigate('brokers');
                onCloseMobile();
              }}
              className="glass-panel-subtle w-full rounded-xl p-2.5 text-left transition-colors hover:border-emerald-400/30"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-xs font-semibold text-slate-100">
                  {isConnected || isExpired ? primaryBroker?.display_name : 'Paper + Live Feed'}
                </span>
                <span className={`font-mono text-[10px] ${isExpired ? 'text-amber-300' : 'text-emerald-300'}`}>
                  {isExpired ? 'EXPIRED' : `${feedLatencyMs}ms`}
                </span>
              </div>
              <div className={`mt-1 font-mono text-[11px] tabular-nums ${isExpired ? 'text-amber-200' : 'text-slate-400'}`}>
                {isConnected
                  ? `${primaryBroker?.client_id || 'LIVE'} · rtt ${primaryBroker?.feed_latency_ms || feedLatencyMs}ms`
                  : isExpired
                  ? 'Daily login required (06:00 IST)'
                  : `Paper ${formatCompactINR(user.paper_capital)}`}
              </div>
              <div className="mt-2">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="text-slate-400">{isConnected ? 'Margin used' : 'Paper balance'}</span>
                  <span className="font-mono text-emerald-200 tabular-nums">
                    {isConnected ? `${marginPct}%` : formatCompactINR(user.paper_capital)}
                  </span>
                </div>
                <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-[#091326]">
                  <div
                    className={`h-full rounded-full transition-all ${
                      isExpired
                        ? 'bg-gradient-to-r from-amber-400 to-amber-300'
                        : 'bg-gradient-to-r from-emerald-400 to-teal-300'
                    }`}
                    style={{ width: `${isConnected ? Math.max(4, marginPct) : 100}%` }}
                  />
                </div>
              </div>
            </button>

            <div className="glass-panel-subtle flex items-center justify-between gap-2 rounded-xl px-2.5 py-2">
              <div className="min-w-0">
                <div className="truncate text-xs font-medium text-slate-100">{user.full_name}</div>
                <div className="truncate text-[11px] text-slate-400">{user.email}</div>
              </div>
              <button
                type="button"
                onClick={onLogout}
                title="Sign out"
                aria-label="Sign out"
                className="rounded-md p-1 text-slate-400 transition-colors hover:bg-white/5 hover:text-rose-300"
              >
                <LogOut className="h-3.5 w-3.5" />
              </button>
            </div>
          </>
        )}
      </div>
    </aside>
  );

  return (
    <>
      <div className="hidden h-screen shrink-0 lg:block">{renderAside(collapsed)}</div>
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="fixed inset-0 bg-[#020612]/80 backdrop-blur-sm" onClick={onCloseMobile} />
          <div className="relative z-10 h-full">{renderAside(false)}</div>
        </div>
      )}
    </>
  );
};

