import { useCallback, useEffect, useRef, useState } from 'react';
import { apiRequest, getStoredToken, onUnauthorized, setStoredToken } from './api/client';
import { BrokerConnection, DashboardResponse, FeedStatus, MarketSnapshot, NavRoute, UserProfile } from './types/trading';
import { AuthScreen } from './components/AuthScreen';
import { Sidebar } from './components/Sidebar';
import { TopTickerBar } from './components/TopTickerBar';
import { OrderTicketModal } from './components/OrderTicketModal';
import { DashboardPage } from './pages/DashboardPage';
import { BrokersPage } from './pages/BrokersPage';
import { StrategiesPage } from './pages/StrategiesPage';
import { SchedulesPage } from './pages/SchedulesPage';
import { BacktestPage } from './pages/BacktestPage';
import { PnlPage } from './pages/PnlPage';
import { LogsPage } from './pages/LogsPage';
import { filterCurrentDayPositions } from './utils/positionFilter';

interface StreamTickPayload {
  tick_seq: number;
  market?: MarketSnapshot;
  feed_status?: FeedStatus;
  open_positions?: Array<{
    id: number;
    strategy_slug: string;
    mode: 'LIVE' | 'PAPER';
    ltp: number;
    pnl: number;
  }>;
}

export default function App() {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [route, setRoute] = useState<NavRoute>('dashboard');
  const [backtestInitialSlug, setBacktestInitialSlug] = useState<string | undefined>(undefined);
  const [pnlInitialSlug, setPnlInitialSlug] = useState<string | undefined>(undefined);

  const [dashboard, setDashboard] = useState<DashboardResponse | null>(null);
  const [brokers, setBrokers] = useState<BrokerConnection[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [orderModalOpen, setOrderModalOpen] = useState(false);
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [killing, setKilling] = useState(false);
  const [killWarning, setKillWarning] = useState('');
  const [sessionNotice, setSessionNotice] = useState('');
  const openPosSigRef = useRef<string | null>(null);

  const loadWorkspace = useCallback(async () => {
    setRefreshing(true);
    try {
      const [dash, brk] = await Promise.all([
        apiRequest<DashboardResponse>('/api/dashboard'),
        apiRequest<{ brokers: BrokerConnection[] }>('/api/brokers'),
      ]);
      const currentDayPositions = filterCurrentDayPositions(dash.positions, dash.session_date);
      openPosSigRef.current = currentDayPositions
        .filter((p) => p.status === 'OPEN')
        .map((p) => p.id)
        .sort((a, b) => a - b)
        .join(',');
      setDashboard({ ...dash, positions: currentDayPositions });
      setUser(dash.user);
      setBrokers(brk.brokers);
      setRefreshTick((t) => t + 1);
    } catch {
      // keep existing state on transient error
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    apiRequest<{ user: UserProfile | null }>('/api/auth/me')
      .then((res) => {
        if (res.user) {
          setUser(res.user);
        } else {
          if (getStoredToken()) {
            setStoredToken('');
          }
          setUser(null);
        }
      })
      .catch(() => {
        if (getStoredToken()) {
          setStoredToken('');
        }
        setUser(null);
      })
      .finally(() => setAuthChecking(false));
  }, []);

  useEffect(() => {
    return onUnauthorized(() => {
      setUser(null);
      setDashboard(null);
      setBrokers([]);
      setSessionNotice('Your daily session expired or was signed out. Enter your Email ID and Password manually to continue.');
    });
  }, []);

  useEffect(() => {
    if (!user) return;
    loadWorkspace();
    const timer = setInterval(loadWorkspace, 30000);
    return () => clearInterval(timer);
  }, [user?.id, loadWorkspace]);

  useEffect(() => {
    if (!user) return;
    const token = getStoredToken();
    const streamUrl = token ? `/api/stream?token=${encodeURIComponent(token)}` : '/api/stream';
    const es = new EventSource(streamUrl);
    const handleTick = (ev: MessageEvent) => {
      try {
        const payload = JSON.parse(ev.data) as StreamTickPayload;
        const incomingOpen = payload.open_positions || [];
        const incomingSig = incomingOpen
          .map((p) => p.id)
          .sort((a, b) => a - b)
          .join(',');

        if (openPosSigRef.current !== null && incomingSig !== openPosSigRef.current) {
          openPosSigRef.current = incomingSig;
          void loadWorkspace();
          return;
        }

        setDashboard((prev) => {
          if (!prev) return prev;
          const openMap = new Map(incomingOpen.map((op) => [op.id, op]));
          const updatedPositions = prev.positions.map((pos) => {
            const liveOp = openMap.get(pos.id);
            if (!liveOp || pos.status !== 'OPEN') return pos;
            return { ...pos, ltp: liveOp.ltp, pnl: liveOp.pnl };
          });

          const todayPrefix = prev.session_date || prev.positions.find((p) => p.status === 'OPEN')?.session_date;
          const scopedPositions = filterCurrentDayPositions(updatedPositions, todayPrefix);
          let nextLivePnl = prev.kpis.live_pnl;
          let nextPaperPnl = prev.kpis.paper_pnl;
          if (incomingOpen.length > 0 && todayPrefix) {
            nextLivePnl = scopedPositions
              .filter((p) => p.session_date === todayPrefix && p.mode === 'LIVE')
              .reduce((acc, p) => acc + p.pnl, 0);
            nextPaperPnl = scopedPositions
              .filter((p) => p.session_date === todayPrefix && p.mode === 'PAPER')
              .reduce((acc, p) => acc + p.pnl, 0);
          }

          return {
            ...prev,
            market: payload.market && payload.market.tickers ? payload.market : prev.market,
            feed_status: payload.feed_status || prev.feed_status,
            positions: scopedPositions,
            kpis: {
              ...prev.kpis,
              live_pnl: Number(nextLivePnl.toFixed(2)),
              paper_pnl: Number(nextPaperPnl.toFixed(2)),
            },
          };
        });
      } catch {
        // ignore malformed tick frame
      }
    };

    es.addEventListener('tick', handleTick as EventListener);
    return () => {
      es.removeEventListener('tick', handleTick as EventListener);
      es.close();
    };
  }, [user?.id, loadWorkspace]);

  const handleLogout = async () => {
    try {
      await apiRequest('/api/auth/logout', { method: 'POST', body: '{}' });
    } catch {
      // ignore
    }
    setStoredToken('');
    setUser(null);
    setDashboard(null);
  };

  const handleKillSwitch = async () => {
    setKilling(true);
    setKillWarning('');
    try {
      const res = await apiRequest<{ ok: boolean; closed_positions?: number; failed_live?: number; warning?: string }>(
        '/api/kill-switch',
        { method: 'POST', body: '{}' }
      );
      setKillModalOpen(false);
      if (res.failed_live && res.failed_live > 0) {
        setKillWarning(
          res.warning ||
            `${res.failed_live} LIVE broker position(s) could not be closed automatically and remain OPEN for retry or manual exit.`
        );
      }
      await loadWorkspace();
    } catch (err) {
      setKillModalOpen(false);
      setKillWarning(err instanceof Error ? err.message : 'Kill switch request failed.');
    } finally {
      setKilling(false);
    }
  };

  if (authChecking) {
    return (
      <div className="smartalgo-canvas flex min-h-screen items-center justify-center text-sm text-slate-600 dark:text-slate-300">
        Verifying session…
      </div>
    );
  }

  if (!user) {
    return (
      <AuthScreen
        notice={sessionNotice}
        onAuthenticated={(u) => {
          setSessionNotice('');
          setUser(u);
        }}
      />
    );
  }

  return (
    <div className="smartalgo-canvas flex h-screen overflow-hidden text-slate-900 dark:text-white">
      <Sidebar
        activeRoute={route}
        onNavigate={(r) => setRoute(r)}
        user={user}
        onLogout={handleLogout}
        primaryBroker={dashboard?.primary_broker || null}
        feedLatencyMs={dashboard?.market.latency_ms || 0}
        mobileOpen={mobileNavOpen}
        onCloseMobile={() => setMobileNavOpen(false)}
      />

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <TopTickerBar
          market={dashboard?.market || null}
          onRefresh={loadWorkspace}
          refreshing={refreshing}
          onOpenOrderTicket={() => setOrderModalOpen(true)}
          onOpenKillSwitch={() => setKillModalOpen(true)}
          onOpenMobileNav={() => setMobileNavOpen(true)}
        />

        <main className="flex-1 overflow-y-auto p-4 lg:p-6">
          {killWarning && (
            <div
              role="alert"
              className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-rose-500/45 bg-rose-50 px-4 py-2.5 text-xs text-rose-800 dark:border-rose-400/40 dark:bg-rose-500/15 dark:text-rose-200"
            >
              <span>{killWarning}</span>
              <button
                type="button"
                onClick={() => setKillWarning('')}
                className="shrink-0 font-semibold text-rose-700 hover:underline dark:text-rose-200"
              >
                Dismiss
              </button>
            </div>
          )}
          {!dashboard ? (
            <div className="space-y-4">
              <div className="h-8 w-56 animate-pulse rounded bg-violet-100 dark:bg-[#231C38]" />
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
                {[1, 2, 3, 4, 5].map((i) => (
                  <div key={i} className="glass-panel h-28 animate-pulse rounded-xl" />
                ))}
              </div>
              <div className="glass-panel h-96 animate-pulse rounded-xl" />
            </div>
          ) : (
            <>
              {route === 'dashboard' && (
                <DashboardPage
                  data={dashboard}
                  refreshTick={refreshTick}
                  onRefresh={loadWorkspace}
                  onNavigate={(r) => setRoute(r)}
                  onOpenOrderTicket={() => setOrderModalOpen(true)}
                  onOpenStrategyReport={(slug) => {
                    setPnlInitialSlug(slug);
                    setRoute('pnl');
                  }}
                />
              )}
              {route === 'brokers' && (
                <BrokersPage
                  paperCapital={dashboard.user.paper_capital}
                  onRefreshParent={loadWorkspace}
                />
              )}
              {route === 'strategies' && (
                <StrategiesPage
                  marketOpen={dashboard.market.market_open}
                  marketStatus={dashboard.market.market_status}
                  onOpenBacktest={(slug) => {
                    setBacktestInitialSlug(slug);
                    setRoute('backtest');
                  }}
                  onOpenReport={(slug) => {
                    setPnlInitialSlug(slug);
                    setRoute('pnl');
                  }}
                  onRefreshParent={loadWorkspace}
                />
              )}
              {route === 'schedules' && (
                <SchedulesPage
                  strategies={dashboard.strategies}
                  onNavigateStrategies={() => setRoute('strategies')}
                  onNavigateBrokers={() => setRoute('brokers')}
                  onRefreshParent={loadWorkspace}
                />
              )}
              {route === 'backtest' && (
                <BacktestPage
                  strategies={dashboard.strategies}
                  initialSlug={backtestInitialSlug}
                />
              )}
              {route === 'pnl' && (
                <PnlPage
                  initialStrategySlug={pnlInitialSlug}
                  onOpenBacktest={(slug) => {
                    setBacktestInitialSlug(slug);
                    setRoute('backtest');
                  }}
                />
              )}
              {route === 'logs' && <LogsPage />}
            </>
          )}
        </main>
      </div>

      <OrderTicketModal
        open={orderModalOpen}
        onClose={() => setOrderModalOpen(false)}
        brokers={brokers}
        paperCapital={dashboard?.user.paper_capital || user.paper_capital}
        marketOpen={dashboard?.market.market_open ?? false}
        marketStatus={dashboard?.market.market_status ?? ''}
        onOrderSuccess={loadWorkspace}
      />

      {killModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 dark:bg-[#05040A]/82 backdrop-blur-sm p-4">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="kill-switch-title"
            className="glass-panel w-full max-w-md rounded-xl border border-rose-500/35 dark:border-rose-400/35 p-6"
          >
            <h2 id="kill-switch-title" className="text-base font-bold text-rose-600 dark:text-rose-300">
              Activate Emergency Kill Switch?
            </h2>
            <p className="mt-2 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              This immediately pauses all running LIVE, PAPER, and LIVE + PAPER Python strategies and squares off all open positions at current market prices.
            </p>
            <div className="mt-5 flex justify-end gap-3">
              <button
                type="button"
                onClick={() => setKillModalOpen(false)}
                className="rounded-lg border border-slate-300 dark:border-slate-400/20 bg-white dark:bg-slate-900/50 px-4 py-2 text-xs font-medium text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleKillSwitch}
                disabled={killing}
                className="rounded-lg bg-gradient-to-b from-rose-500 to-rose-600 px-4 py-2 text-xs font-semibold text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.4)] hover:brightness-110 disabled:opacity-50"
              >
                {killing ? 'Halting…' : 'Confirm Kill Switch'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
