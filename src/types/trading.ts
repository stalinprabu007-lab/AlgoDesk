export type NavRoute = 'dashboard' | 'brokers' | 'strategies' | 'schedules' | 'backtest' | 'pnl' | 'logs';

export interface UserProfile {
  id: number;
  email: string;
  full_name: string;
  paper_capital: number;
  auto_engine_enabled?: boolean;
  created_at: string;
}

export interface SecurityStatus {
  daily_login_verified: boolean;
  session_expires_at?: string;
  broker_2fa_verified: boolean;
  verified_broker: string;
  verified_broker_code: string;
  verified_at: string;
}

export interface TickerQuote {
  label: string;
  price: number;
  prev_close: number;
  change: number;
  change_pct: number;
}

export interface MarketSnapshot {
  market_open: boolean;
  market_status: string;
  ist_time: string;
  latency_ms: number;
  feed_mode?: string;
  ws_connected?: boolean;
  tickers: {
    NIFTY: TickerQuote;
    SENSEX: TickerQuote;
    INDIAVIX: TickerQuote;
  };
}

export interface FeedStatus {
  ws_connected: boolean;
  feed_mode: string;
  tick_seq: number;
  last_tick_ist: string;
  subscribed_options: number;
  ws_last_error: string;
  latency_ms: number;
}

export interface InstrumentStatus {
  contracts_count: number;
  updated_at: string;
  age_seconds: number;
  last_error: string;
}

export interface OhlcCandle {
  ts: number;
  time: string;
  hhmm?: string;
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  spot_close?: number;
  ema9?: number;
  ema20?: number;
  ema21?: number;
  vwap?: number;
  rsi14?: number;
  bb_upper?: number;
  bb_mid?: number;
  bb_lower?: number;
  supertrend?: number;
}

export interface OptionChartIndicators {
  pdh?: number | null;
  pdl?: number | null;
  orb_915_high?: number | null;
  orb_930_high?: number | null;
  orb_30m_high?: number | null;
  orb_1hr_high?: number | null;
  spot_orb_30m_high?: number | null;
  spot_orb_30m_low?: number | null;
  option_or_high?: number | null;
  option_or_low?: number | null;
  spot_pdh?: number | null;
  spot_pdl?: number | null;
  renko_blocks?: Array<{
    open: number;
    close: number;
    dir: number;
    bar_idx: number;
    hhmm: string;
  }>;
  renko_streak?: number;
}

export interface OptionGreeks {
  price: number;
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
}

export interface OptionChainRow {
  strike: number;
  is_atm: boolean;
  is_itm1_ce?: boolean;
  is_itm1_pe?: boolean;
  ce_symbol: string;
  pe_symbol: string;
  ce: OptionGreeks;
  pe: OptionGreeks;
}

export interface OptionChainResponse {
  index_symbol: string;
  spot: number;
  spot_915_close?: number;
  atm_strike: number;
  itm1_ce?: number;
  itm1_pe?: number;
  lot_size: number;
  step: number;
  vix: number;
  expiry: string;
  fetched_at?: string;
  rows: OptionChainRow[];
}

export interface PositionRecord {
  id: number;
  strategy_slug: string;
  broker_code: string;
  mode: 'LIVE' | 'PAPER';
  contract_symbol: string;
  index_symbol: string;
  strike: number;
  option_type: 'CE' | 'PE';
  side?: 'BUY' | 'SELL' | string;
  spread_group?: string;
  qty: number;
  entry_price: number;
  target_price: number;
  sl_price: number;
  ltp: number;
  entry_time: string;
  status: 'OPEN' | 'CLOSED';
  exit_price: number;
  exit_time: string;
  exit_reason: string;
  realized_pnl: number;
  charges: number;
  session_date: string;
  pnl: number;
}

export interface StrategyRecord {
  id: number;
  slug: string;
  name: string;
  index_symbol: 'NIFTY' | 'SENSEX';
  filename: string;
  description: string;
  mode: 'LIVE' | 'PAPER' | 'LIVE_PAPER' | 'PAUSED';
  lots: number;
  target_pct: number;
  sl_pct: number;
  target_pts?: number;
  sl_pts?: number;
  trail_trigger_pts?: number;
  trail_dist_pts?: number;
  apply_on?: 'BOTH' | 'CE' | 'PE';
  strike_mode?: string;
  force_exit_time?: string;
  max_trades_per_day?: number;
  no_trade_start?: string;
  no_trade_end?: string;
  max_daily_loss?: number;
  timeframe: string;
  code_text: string;
  today_pnl?: number;
  live_today_pnl?: number;
  paper_today_pnl?: number;
  live_net_pnl?: number;
  paper_net_pnl?: number;
  live_trades_count?: number;
  paper_trades_count?: number;
  gross_pnl?: number;
  total_charges?: number;
  net_pnl?: number;
  booked_pnl?: number;
  open_pnl?: number;
  open_legs?: number;
  closed_count?: number;
  wins?: number;
  losses?: number;
  today_wins?: number;
  today_losses?: number;
  peak_pnl?: number;
  low_pnl?: number;
  expectancy?: number;
  max_drawdown?: number;
  win_rate?: number;
  profit_factor?: number;
  trades_count?: number;
  created_at?: string;
  updated_at?: string;
}

export interface BrokerConnection {
  broker_code: 'zerodha' | 'dhan' | 'angelone';
  display_name: string;
  status: 'CONNECTED' | 'DISCONNECTED' | 'EXPIRED' | 'ERROR';
  client_id: string;
  api_key_masked: string;
  has_api_key: boolean;
  has_api_secret?: boolean;
  has_pin?: boolean;
  has_access_token: boolean;
  can_auto_daily_login?: boolean;
  session_stale?: boolean;
  feed_latency_ms: number;
  margin_available: number;
  margin_used: number;
  is_primary: boolean;
  last_verified_at: string;
  last_error: string;
  sync_warning?: string;
}

export interface LogEntry {
  id: number;
  timestamp_ist: string;
  level: 'INFO' | 'SIGNAL' | 'ORDER' | 'EXIT' | 'WARN' | 'ERROR';
  source: string;
  message: string;
}

export interface DashboardResponse {
  user: UserProfile;
  market: MarketSnapshot;
  kpis: {
    live_pnl: number;
    live_realized: number;
    paper_pnl: number;
    trades_total: number;
    wins: number;
    losses: number;
    open_count: number;
    open_contracts: string[];
    capital_deployed: number;
    running_strategies: number;
    total_strategies: number;
  };
  positions: PositionRecord[];
  session_date?: string;
  strategies: StrategyRecord[];
  logs: LogEntry[];
  equity_curve: Array<{ label: string; idx: number; equity: number }>;
  equity_total: number;
  primary_broker: {
    broker_code: string;
    display_name: string;
    status: string;
    client_id: string;
    feed_latency_ms: number;
    margin_available: number;
    margin_used: number;
  } | null;
  feed_status?: FeedStatus;
  instrument_status?: InstrumentStatus;
  security_status?: SecurityStatus;
}

export interface BacktestResult {
  strategy_slug: string;
  index_symbol: string;
  period: string;
  timeframe?: string;
  data_source?: string;
  real_option_sessions?: number;
  bs_estimated_sessions?: number;
  coverage_start?: string;
  coverage_end?: string;
  coverage_note?: string;
  net_pnl: number;
  gross_pnl: number;
  total_charges: number;
  win_rate: number;
  total_trades: number;
  wins: number;
  losses: number;
  sessions_count: number;
  profit_factor: number;
  sharpe: number;
  max_drawdown: number;
  best_trade: number;
  worst_trade: number;
  equity_curve: Array<{ date: string; equity: number; drawdown: number }>;
  monthly_returns: Array<{
    month: string;
    pnl: number;
    trades?: number;
    sessions?: number;
    is_partial?: boolean;
  }>;
  trades: Array<{
    id: number;
    date: string;
    contract: string;
    entry: number;
    entry_time: string;
    target: number;
    sl: number;
    exit: number;
    exit_time: string;
    qty: number;
    reason: string;
    gross_pnl: number;
    charges: number;
    pnl: number;
    price_source?: 'REAL_OPTION' | 'BS_ESTIMATED' | string;
  }>;
  replay_date: string;
  replay_candles: OhlcCandle[];
  replay_contract: string;
  replay_indicators?: OptionChartIndicators;
  target_pts?: number;
  sl_pts?: number;
  trail_trigger_pts?: number | null;
  trail_dist_pts?: number | null;
}

export interface StrategyPerformanceReport {
  slug: string;
  name: string;
  filename?: string;
  description?: string;
  index_symbol: 'NIFTY' | 'SENSEX' | string;
  timeframe: string;
  mode: 'LIVE' | 'PAPER' | 'LIVE_PAPER' | 'PAUSED' | string;
  apply_on: string;
  strike_mode?: string;
  lots: number;
  target_pts?: number;
  sl_pts?: number;
  trail_trigger_pts?: number;
  trail_dist_pts?: number;
  force_exit_time?: string;
  max_trades_per_day?: number;
  no_trade_start?: string;
  no_trade_end?: string;
  max_daily_loss?: number;
  total_trades: number;
  open_trades: number;
  closed_trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  gross_pnl: number;
  total_charges: number;
  net_pnl: number;
  realized_pnl: number;
  unrealized_pnl: number;
  today_pnl: number;
  live_net_pnl?: number;
  paper_net_pnl?: number;
  live_today_pnl?: number;
  paper_today_pnl?: number;
  live_trades_count?: number;
  paper_trades_count?: number;
  avg_win: number;
  avg_loss: number;
  expectancy: number;
  profit_factor: number;
  max_drawdown: number;
  best_trade: number;
  worst_trade: number;
  exit_breakdown: {
    target: number;
    sl: number;
    time: number;
    other: number;
  };
  ce_pnl: number;
  pe_pnl: number;
  ce_trades: number;
  pe_trades: number;
  equity_curve: Array<{ idx: number; date: string; equity: number; drawdown: number }>;
  daily: Array<{ date: string; trades: number; wins: number; pnl: number }>;
  trades: Array<{
    id: number;
    mode: 'LIVE' | 'PAPER' | string;
    contract_symbol: string;
    option_type: 'CE' | 'PE' | string;
    side?: 'BUY' | 'SELL' | string;
    qty: number;
    entry_price: number;
    exit_price: number;
    ltp: number;
    entry_time: string;
    exit_time: string;
    status: 'OPEN' | 'CLOSED' | string;
    exit_reason: string;
    charges: number;
    pnl: number;
    session_date: string;
  }>;
}

export interface PnlAnalyticsResponse {
  summary: {
    today_live: number;
    today_paper: number;
    this_week: number;
    this_month: number;
    gross_pnl: number;
    net_after_charges: number;
    total_charges: number;
    total_trades: number;
  };
  session_date?: string;
  mode_filter?: 'ALL' | 'LIVE' | 'PAPER';
  daily: Array<{ date: string; pnl: number }>;
  by_strategy: Array<{ slug: string; name: string; index_symbol: string; pnl: number }>;
  strategy_reports?: StrategyPerformanceReport[];
  all_positions?: Array<PositionRecord & { strategy_name?: string }>;
  by_index: Record<string, number>;
  by_type: Record<string, number>;
  charges_breakdown: {
    brokerage: number;
    stt: number;
    exchange_txn: number;
    gst: number;
    sebi_stamp: number;
  };
}

export type ScheduleWeekday = 'MON' | 'TUE' | 'WED' | 'THU' | 'FRI' | 'SAT' | 'SUN';
export type ScheduleDeployMode = 'PAPER' | 'LIVE' | 'LIVE_PAPER' | 'LOGIN_ONLY';

export interface ScheduleRecord {
  id: number;
  name: string;
  time_hhmm: string;
  weekdays: ScheduleWeekday[];
  enabled: boolean;
  auto_daily_login: boolean;
  deploy_mode: ScheduleDeployMode;
  strategy_slugs: string[];
  enable_auto_engine: boolean;
  last_run_date: string;
  last_run_at: string;
  last_status: '' | 'RAN' | 'REFUSED';
  last_reason: string;
  ran_today: boolean;
  created_at: string;
  updated_at: string;
}

export interface SchedulesSummary {
  switched_on: number;
  total: number;
  ran_today: number;
  refused_last_time: number;
}

export interface SchedulesResponse {
  schedules: ScheduleRecord[];
  summary: SchedulesSummary;
  today_ist?: string;
  security_status?: SecurityStatus;
}
