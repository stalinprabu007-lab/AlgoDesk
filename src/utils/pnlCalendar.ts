export interface PaginatedResult<T> {
  items: T[];
  page: number;
  pageSize: number;
  totalPages: number;
  totalItems: number;
  startDisplay: number;
  endDisplay: number;
}

export function paginateItems<T>(items: T[], page: number, pageSize: number): PaginatedResult<T> {
  const safePageSize = Math.max(1, Math.floor(Number.isFinite(pageSize) ? pageSize : 10));
  const totalItems = items.length;
  const totalPages = Math.max(1, Math.ceil(totalItems / safePageSize));
  const safePage = Math.min(Math.max(1, Math.floor(Number.isFinite(page) ? page : 1)), totalPages);
  const startIndex = (safePage - 1) * safePageSize;
  const endIndex = Math.min(totalItems, startIndex + safePageSize);
  return {
    items: items.slice(startIndex, endIndex),
    page: safePage,
    pageSize: safePageSize,
    totalPages,
    totalItems,
    startDisplay: totalItems === 0 ? 0 : startIndex + 1,
    endDisplay: endIndex,
  };
}

export interface PnlCalendarDayCell {
  date: string;
  day: number;
  pnl: number;
  trades: number;
  wins: number;
  losses: number;
  openCount: number;
}

export interface PnlCalendarMonthData {
  monthKey: string;
  label: string;
  leadingEmpty: number;
  trailingEmpty: number;
  days: PnlCalendarDayCell[];
  monthPnl: number;
  tradingDays: number;
  greenDays: number;
  redDays: number;
  totalTrades: number;
}

const MONTH_NAMES = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
];

export function parseMonthKey(monthKey: string): { year: number; month: number } {
  const m = /^(\d{4})-(\d{2})$/.exec((monthKey || '').trim());
  if (!m) {
    const now = new Date();
    return { year: now.getFullYear(), month: now.getMonth() + 1 };
  }
  const year = Number(m[1]);
  const month = Math.min(12, Math.max(1, Number(m[2])));
  return { year, month };
}

export function formatMonthLabel(monthKey: string): string {
  const { year, month } = parseMonthKey(monthKey);
  return `${MONTH_NAMES[month - 1]} ${year}`;
}

export function shiftMonthKey(monthKey: string, deltaMonths: number): string {
  const { year, month } = parseMonthKey(monthKey);
  const dt = new Date(Date.UTC(year, month - 1 + deltaMonths, 1));
  const y = dt.getUTCFullYear();
  const m = String(dt.getUTCMonth() + 1).padStart(2, '0');
  return `${y}-${m}`;
}

export function listAvailablePnlMonths(
  positions: Array<{ session_date?: string }>,
  fallbackDate?: string
): string[] {
  const set = new Set<string>();
  const fb = (fallbackDate || '').slice(0, 7);
  if (/^\d{4}-\d{2}$/.test(fb)) {
    set.add(fb);
  }
  for (const p of positions) {
    const mk = (p.session_date || '').slice(0, 7);
    if (/^\d{4}-\d{2}$/.test(mk)) {
      set.add(mk);
    }
  }
  if (set.size === 0) {
    const now = new Date();
    set.add(`${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`);
  }
  return Array.from(set).sort((a, b) => b.localeCompare(a));
}

export function buildPnlCalendarMonth(
  monthKey: string,
  positions: Array<{ session_date?: string; status?: string; pnl?: number }>
): PnlCalendarMonthData {
  const { year, month } = parseMonthKey(monthKey);
  const normKey = `${year}-${String(month).padStart(2, '0')}`;
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const firstDowMon0 = (new Date(Date.UTC(year, month - 1, 1)).getUTCDay() + 6) % 7;

  const byDate = new Map<
    string,
    { pnl: number; trades: number; wins: number; losses: number; openCount: number }
  >();

  for (const p of positions) {
    const d = p.session_date || '';
    if (!d.startsWith(normKey)) continue;
    const cur = byDate.get(d) || { pnl: 0, trades: 0, wins: 0, losses: 0, openCount: 0 };
    const pnl = Number(p.pnl || 0);
    cur.pnl = Math.round((cur.pnl + pnl) * 100) / 100;
    cur.trades += 1;
    if (p.status === 'OPEN') {
      cur.openCount += 1;
    } else if (pnl > 0) {
      cur.wins += 1;
    } else if (pnl < 0) {
      cur.losses += 1;
    }
    byDate.set(d, cur);
  }

  const days: PnlCalendarDayCell[] = [];
  let monthPnl = 0;
  let tradingDays = 0;
  let greenDays = 0;
  let redDays = 0;
  let totalTrades = 0;

  for (let day = 1; day <= daysInMonth; day += 1) {
    const date = `${normKey}-${String(day).padStart(2, '0')}`;
    const agg = byDate.get(date);
    const pnl = agg ? agg.pnl : 0;
    const trades = agg ? agg.trades : 0;
    if (trades > 0) {
      tradingDays += 1;
      totalTrades += trades;
      monthPnl = Math.round((monthPnl + pnl) * 100) / 100;
      if (pnl > 0) greenDays += 1;
      else if (pnl < 0) redDays += 1;
    }
    days.push({
      date,
      day,
      pnl,
      trades,
      wins: agg ? agg.wins : 0,
      losses: agg ? agg.losses : 0,
      openCount: agg ? agg.openCount : 0,
    });
  }

  const totalCells = firstDowMon0 + daysInMonth;
  const trailingEmpty = (7 - (totalCells % 7)) % 7;

  return {
    monthKey: normKey,
    label: formatMonthLabel(normKey),
    leadingEmpty: firstDowMon0,
    trailingEmpty,
    days,
    monthPnl,
    tradingDays,
    greenDays,
    redDays,
    totalTrades,
  };
}

export interface CalendarStrategyOption {
  slug: string;
  name: string;
  indexSymbol?: string;
  tradeCount: number;
  netPnl: number;
}

export function buildCalendarStrategyOptions(
  reports: Array<{
    slug: string;
    name: string;
    index_symbol?: string;
    total_trades?: number;
    net_pnl?: number;
  }>,
  positions: Array<{
    strategy_slug: string;
    strategy_name?: string;
    index_symbol?: string;
    pnl?: number;
  }>
): CalendarStrategyOption[] {
  const bySlug = new Map<string, CalendarStrategyOption>();

  for (const r of reports) {
    if (!r.slug) continue;
    bySlug.set(r.slug, {
      slug: r.slug,
      name: r.name || r.slug,
      indexSymbol: r.index_symbol || '',
      tradeCount: Number(r.total_trades || 0),
      netPnl: Number(r.net_pnl || 0),
    });
  }

  const posStats = new Map<string, { name: string; indexSymbol: string; count: number; pnl: number }>();
  for (const p of positions) {
    if (!p.strategy_slug) continue;
    const cur = posStats.get(p.strategy_slug) || {
      name: p.strategy_name || p.strategy_slug,
      indexSymbol: p.index_symbol || '',
      count: 0,
      pnl: 0,
    };
    cur.count += 1;
    cur.pnl = Math.round((cur.pnl + Number(p.pnl || 0)) * 100) / 100;
    posStats.set(p.strategy_slug, cur);
  }

  for (const [slug, st] of posStats.entries()) {
    const existing = bySlug.get(slug);
    if (existing) {
      if (existing.tradeCount === 0 && st.count > 0) {
        existing.tradeCount = st.count;
        existing.netPnl = st.pnl;
      }
      if (!existing.indexSymbol && st.indexSymbol) {
        existing.indexSymbol = st.indexSymbol;
      }
    } else {
      bySlug.set(slug, {
        slug,
        name: st.name,
        indexSymbol: st.indexSymbol,
        tradeCount: st.count,
        netPnl: st.pnl,
      });
    }
  }

  return Array.from(bySlug.values());
}

