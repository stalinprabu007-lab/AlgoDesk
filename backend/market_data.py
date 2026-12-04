import json
import math
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from . import db as _db
    from . import brokers as _brokers
except ImportError:
    import db as _db
    import brokers as _brokers

IST = timezone(timedelta(hours=5, minutes=30))

INDEX_CONFIG = {
    "NIFTY": {"yahoo": "^NSEI", "label": "NIFTY 50", "step": 50, "lot_size": 65, "exchange": "NFO"},
    "SENSEX": {"yahoo": "^BSESN", "label": "SENSEX", "step": 100, "lot_size": 20, "exchange": "BFO"},
    "INDIAVIX": {"yahoo": "^INDIAVIX", "label": "INDIA VIX", "step": 1, "lot_size": 1, "exchange": "NSE"},
}

ANGELONE_INDEX_TOKENS = {
    "NIFTY": ("NSE", "99926000"),
    "SENSEX": ("BSE", "99919000"),
    "INDIAVIX": ("NSE", "99926017"),
}

_CACHE: dict[str, tuple[float, object]] = {}
_CACHE_BUCKETS: dict[str, tuple[str, int]] = {}
_AO_FAIL_COOLDOWN: dict[str, float] = {}
_LAST_GOOD_AO_CANDLES: dict[str, dict] = {}
_LAST_GOOD_YAHOO: dict[str, dict] = {}
_LAST_GOOD_OPT_SESSIONS: dict[tuple[str, int, str, str, str], tuple[dict[str, list[dict]], list[str]]] = {}
_FETCH_LOCKS_GUARD = threading.Lock()
_FETCH_LOCKS: dict[str, threading.Lock] = {}
_AO_HIST_LOCK = threading.Lock()
_AO_LAST_HIST_CALL_TS: float = 0.0
_AO_HIST_MIN_GAP_SEC: float = 0.36


def _get_fetch_lock(cache_key: str) -> threading.Lock:
    with _FETCH_LOCKS_GUARD:
        lock = _FETCH_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _FETCH_LOCKS[cache_key] = lock
        return lock


def _intraday_bar_bucket(dt_ist: datetime, interval: str) -> int:
    bar_mins = 15 if interval == "15m" else (60 if interval == "1h" else 5)
    session_start = dt_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    return int((dt_ist - session_start).total_seconds() // (bar_mins * 60))


def _is_intraday_cache_valid(
    cache_key: str,
    cached_ts: float,
    now_ts: float,
    ttl_seconds: int,
    interval: str,
    range_str: str,
    cur_now: datetime,
) -> bool:
    if (now_ts - cached_ts) >= ttl_seconds:
        return False
    if interval in ("5m", "15m", "1h") and range_str in ("1d", "5d"):
        cur_bucket = (cur_now.strftime("%Y-%m-%d"), _intraday_bar_bucket(cur_now, interval))
        cached_bucket = _CACHE_BUCKETS.get(cache_key)
        if cached_bucket != cur_bucket:
            return False
    return True


def _get_live_ws_option_ltp(index_symbol: str, strike: int, option_type: str, exchange: str, symbol_token: str) -> float | None:
    import sys

    lf = sys.modules.get("live_feed") or sys.modules.get("backend.live_feed")
    if lf is None:
        return None
    stream = getattr(lf, "live_stream", None)
    if stream is None or not getattr(stream, "_ws_connected", False):
        return None
    try:
        ltp, src = stream.get_option_ltp(
            index_symbol,
            float(strike),
            option_type,
            symbol_token=symbol_token,
            exchange=exchange,
        )
        if src == "angelone_ws" and ltp > 0:
            return round(float(ltp), 2)
    except Exception:
        return None
    return None


def _subscribe_live_ws_option(exchange: str, symbol_token: str) -> None:
    import sys

    if not symbol_token:
        return
    lf = sys.modules.get("live_feed") or sys.modules.get("backend.live_feed")
    if lf is None:
        return
    stream = getattr(lf, "live_stream", None)
    if stream is None or not getattr(stream, "_ws_connected", False):
        return
    try:
        stream.subscribe_option(exchange, symbol_token)
    except Exception:
        pass


def _get_connected_angelone_client() -> _brokers.AngelOneClient | None:
    try:
        conn = _db.get_conn()
        try:
            row = conn.execute(
                "SELECT api_key, access_token FROM broker_connections WHERE broker_code = 'angelone' AND status = 'CONNECTED' AND access_token != '' ORDER BY is_primary DESC, id DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        if not row or not row["api_key"] or not row["access_token"]:
            return None
        tok_key = f"{row['api_key']}:{row['access_token'][:16]}"
        if (time.time() - _AO_FAIL_COOLDOWN.get(tok_key, 0.0)) < 15.0:
            return None
        return _brokers.AngelOneClient(str(row["api_key"]), str(row["access_token"]))
    except Exception:
        return None


def _mark_angelone_cooldown(client: _brokers.AngelOneClient) -> None:
    tok_key = f"{client.api_key}:{client.jwt_token[:16]}"
    _AO_FAIL_COOLDOWN[tok_key] = time.time()


def parse_angelone_candles(raw_candles: list, interval: str = "5m", range_str: str = "1d") -> list[dict]:
    is_intraday_bar = interval in ("5m", "15m", "1h") and range_str in ("1d", "5d")
    bar_mins = 15 if interval == "15m" else (60 if interval == "1h" else 5)
    candles: list[dict] = []
    for row in raw_candles or []:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        ts_raw, o, h, l, c = row[0], row[1], row[2], row[3], row[4]
        v = row[5] if len(row) > 5 else 0
        if o is None or h is None or l is None or c is None:
            continue
        try:
            dt_parsed = datetime.fromisoformat(str(ts_raw))
            if dt_parsed.tzinfo is None:
                dt_ist = dt_parsed.replace(tzinfo=IST)
            else:
                dt_ist = dt_parsed.astimezone(IST)
        except Exception:
            continue
        if is_intraday_bar:
            session_start = dt_ist.replace(hour=9, minute=15, second=0, microsecond=0)
            offset_sec = (dt_ist - session_start).total_seconds()
            if 0 <= offset_sec <= 375 * 60:
                bucket = int(offset_sec // (bar_mins * 60))
                dt_bar = session_start + timedelta(minutes=bucket * bar_mins)
            else:
                dt_bar = dt_ist.replace(second=0, microsecond=0)
        else:
            dt_bar = dt_ist.replace(second=0, microsecond=0)
        bar_ts = int(dt_bar.timestamp())
        o_val = round(float(o), 2)
        h_val = round(float(h), 2)
        l_val = round(float(l), 2)
        c_val = round(float(c), 2)
        v_val = int(v or 0)
        hhmm = dt_bar.strftime("%H:%M")
        if is_intraday_bar and candles and candles[-1]["ts"] == bar_ts:
            candles[-1]["high"] = max(candles[-1]["high"], h_val)
            candles[-1]["low"] = min(candles[-1]["low"], l_val)
            candles[-1]["close"] = c_val
            candles[-1]["volume"] += v_val
        else:
            candles.append(
                {
                    "ts": bar_ts,
                    "time": hhmm if range_str == "1d" else dt_bar.strftime("%Y-%m-%d %H:%M"),
                    "hhmm": hhmm,
                    "date": dt_bar.strftime("%Y-%m-%d"),
                    "open": o_val,
                    "high": h_val,
                    "low": l_val,
                    "close": c_val,
                    "volume": v_val,
                }
            )
    candles.sort(key=lambda x: x["ts"])
    return candles


def fetch_angelone_candles(
    client: _brokers.AngelOneClient,
    exchange: str,
    symbol_token: str,
    interval: str = "5m",
    range_str: str = "5d",
    ttl_seconds: int = 12,
    now_dt: datetime | None = None,
) -> dict:
    global _AO_LAST_HIST_CALL_TS
    cache_key = f"ao:{exchange}:{symbol_token}:{interval}:{range_str}"
    cur_now = now_dt or datetime.now(IST)
    now_ts = time.time()
    cached = _CACHE.get(cache_key)
    if cached and _is_intraday_cache_valid(cache_key, cached[0], now_ts, ttl_seconds, interval, range_str, cur_now):
        return cached[1]  # type: ignore

    fetch_lock = _get_fetch_lock(cache_key)
    with fetch_lock:
        now_ts = time.time()
        cached = _CACHE.get(cache_key)
        if cached and _is_intraday_cache_valid(cache_key, cached[0], now_ts, ttl_seconds, interval, range_str, cur_now):
            return cached[1]  # type: ignore

        is_hist = range_str in ("1mo", "60d", "6mo", "1y")
        if is_hist:
            disk_ttl = 21600 if range_str in ("6mo", "1y") else 900
            disk_cached = _db.get_cached_candles(cache_key, disk_ttl)
            if disk_cached:
                _CACHE[cache_key] = (now_ts, disk_cached)
                return disk_cached

        lookback_days = {
            "1d": 1,
            "5d": 5,
            "1mo": 30,
            "60d": 60,
            "6mo": 180,
            "1y": 365,
        }.get(range_str, 5)
        from_dt = (cur_now - timedelta(days=lookback_days)).replace(hour=9, minute=15, second=0, microsecond=0)
        try:
            with _AO_HIST_LOCK:
                elapsed = time.time() - _AO_LAST_HIST_CALL_TS
                if elapsed < _AO_HIST_MIN_GAP_SEC:
                    time.sleep(_AO_HIST_MIN_GAP_SEC - elapsed)
                res = client.get_candle_data(
                    exchange,
                    symbol_token,
                    interval,
                    from_dt.strftime("%Y-%m-%d %H:%M"),
                    cur_now.strftime("%Y-%m-%d %H:%M"),
                )
                _AO_LAST_HIST_CALL_TS = time.time()
        except Exception:
            _AO_LAST_HIST_CALL_TS = time.time()
            stale = _LAST_GOOD_AO_CANDLES.get(cache_key)
            today_str = cur_now.strftime("%Y-%m-%d")
            if stale and stale.get("candles") and (is_hist or stale["candles"][-1].get("date") == today_str):
                stale_copy = dict(stale)
                stale_copy["candles"] = [dict(c) for c in stale["candles"]]
                stale_copy["stale_fallback"] = True
                backoff_ts = now_ts - max(0, ttl_seconds - 3)
                _CACHE[cache_key] = (backoff_ts, stale_copy)
                _CACHE_BUCKETS[cache_key] = (today_str, _intraday_bar_bucket(cur_now, interval))
                return stale_copy
            raise

        candles = parse_angelone_candles(res.get("candles") or [], interval=interval, range_str=range_str)
        if not candles:
            stale = _LAST_GOOD_AO_CANDLES.get(cache_key)
            today_str = cur_now.strftime("%Y-%m-%d")
            if stale and stale.get("candles") and (is_hist or stale["candles"][-1].get("date") == today_str):
                stale_copy = dict(stale)
                stale_copy["candles"] = [dict(c) for c in stale["candles"]]
                stale_copy["stale_fallback"] = True
                backoff_ts = now_ts - max(0, ttl_seconds - 3)
                _CACHE[cache_key] = (backoff_ts, stale_copy)
                _CACHE_BUCKETS[cache_key] = (today_str, _intraday_bar_bucket(cur_now, interval))
                return stale_copy

        price = round(float(candles[-1]["close"]), 2) if candles else 0.0
        prev_close = price
        if candles:
            dates = sorted({c["date"] for c in candles})
            if len(dates) >= 2:
                prev_bars = [c for c in candles if c["date"] == dates[-2]]
                if prev_bars:
                    prev_close = float(prev_bars[-1]["close"])
            else:
                prev_close = float(candles[0]["open"])
        change_abs = round(price - prev_close, 2)
        change_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0
        payload = {
            "symbol": f"{exchange}:{symbol_token}",
            "price": price,
            "prev_close": round(prev_close, 2),
            "change": change_abs,
            "change_pct": change_pct,
            "candles": candles,
            "latency_ms": int(res.get("latency_ms", 0)),
            "fetched_at": cur_now.isoformat(),
            "stale_fallback": False,
        }
        _CACHE[cache_key] = (now_ts, payload)
        _CACHE_BUCKETS[cache_key] = (cur_now.strftime("%Y-%m-%d"), _intraday_bar_bucket(cur_now, interval))
        if candles:
            saved_copy = dict(payload)
            saved_copy["candles"] = [dict(c) for c in candles]
            _LAST_GOOD_AO_CANDLES[cache_key] = saved_copy
        if is_hist and candles:
            _db.set_cached_candles(cache_key, payload)
        return payload


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def black_scholes(
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    iv: float,
    option_type: str,
) -> dict:
    """
    Computes European option price and Greeks using Black-Scholes.
    """
    if spot <= 0 or strike <= 0:
        return {"price": 0.05, "delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    t = max(t_years, 1.0 / (365.0 * 24.0))
    sigma = max(iv, 0.05)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    disc = math.exp(-rate * t)
    pdf_d1 = _norm_pdf(d1)

    opt = option_type.upper()
    if opt == "CE":
        price = spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
        delta = _norm_cdf(d1)
        theta_annual = -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) - rate * strike * disc * _norm_cdf(d2)
    else:
        price = strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
        theta_annual = -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) + rate * strike * disc * _norm_cdf(-d2)

    gamma = pdf_d1 / (spot * sigma * sqrt_t)
    vega = (spot * pdf_d1 * sqrt_t) / 100.0
    theta_daily = theta_annual / 365.0
    return {
        "price": round(max(0.05, price), 2),
        "delta": round(delta, 4),
        "gamma": round(gamma, 6),
        "theta": round(theta_daily, 2),
        "vega": round(vega, 2),
    }


def next_weekly_expiry(index_symbol: str, ref_dt: datetime | None = None) -> tuple[datetime, str]:
    now = ref_dt or datetime.now(IST)
    # Per NSE/BSE 2026 schedule: NIFTY weekly expiry = Tuesday (weekday=1), SENSEX = Thursday (weekday=3)
    target_weekday = 1 if index_symbol.upper() == "NIFTY" else 3
    days_ahead = (target_weekday - now.weekday()) % 7
    if days_ahead == 0 and (now.hour > 15 or (now.hour == 15 and now.minute >= 30)):
        days_ahead = 7
    exp_date = (now + timedelta(days=days_ahead)).replace(hour=15, minute=30, second=0, microsecond=0)
    return exp_date, exp_date.strftime("%d %b %Y")


def time_to_expiry_years(index_symbol: str, ref_dt: datetime | None = None) -> float:
    now = ref_dt or datetime.now(IST)
    exp_dt, _ = next_weekly_expiry(index_symbol, now)
    seconds = max(3600.0, (exp_dt - now).total_seconds())
    return seconds / (365.0 * 24.0 * 3600.0)


def fetch_yahoo_chart(
    symbol: str,
    interval: str = "5m",
    range_str: str = "1d",
    ttl_seconds: int = 12,
    now_dt: datetime | None = None,
) -> dict:
    cache_key = f"{symbol}:{interval}:{range_str}"
    cur_now = now_dt or datetime.now(IST)
    now_ts = time.time()
    cached = _CACHE.get(cache_key)
    if cached and _is_intraday_cache_valid(cache_key, cached[0], now_ts, ttl_seconds, interval, range_str, cur_now):
        return cached[1]  # type: ignore

    fetch_lock = _get_fetch_lock(cache_key)
    with fetch_lock:
        now_ts = time.time()
        cached = _CACHE.get(cache_key)
        if cached and _is_intraday_cache_valid(cache_key, cached[0], now_ts, ttl_seconds, interval, range_str, cur_now):
            return cached[1]  # type: ignore

        is_hist = range_str in ("1mo", "60d", "6mo", "1y")
        if is_hist:
            disk_ttl = 21600 if range_str in ("6mo", "1y") else 900
            disk_cached = _db.get_cached_candles(cache_key, disk_ttl)
            if disk_cached:
                _CACHE[cache_key] = (now_ts, disk_cached)
                return disk_cached

        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval={interval}&range={range_str}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Accept": "application/json",
            },
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except Exception:
            stale = _LAST_GOOD_YAHOO.get(cache_key)
            if stale and stale.get("candles"):
                return stale
            raise
        latency_ms = int((time.perf_counter() - t0) * 1000)

        result = raw["chart"]["result"][0]
        meta = result["meta"]
        timestamps = result.get("timestamp") or []
        quote = result["indicators"]["quote"][0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []

        is_intraday_bar = interval in ("5m", "15m", "1h") and range_str in ("1d", "5d")
        bar_mins = 15 if interval == "15m" else (60 if interval == "1h" else 5)
        candles = []
        for i, ts in enumerate(timestamps):
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
            if o is None or h is None or l is None or c is None:
                continue
            dt_ist = datetime.fromtimestamp(ts, tz=IST)
            if is_intraday_bar:
                session_start = dt_ist.replace(hour=9, minute=15, second=0, microsecond=0)
                offset_sec = (dt_ist - session_start).total_seconds()
                if 0 <= offset_sec <= 375 * 60:
                    bucket = int(offset_sec // (bar_mins * 60))
                    dt_bar = session_start + timedelta(minutes=bucket * bar_mins)
                else:
                    dt_bar = dt_ist.replace(second=0, microsecond=0)
            else:
                dt_bar = dt_ist.replace(second=0, microsecond=0)
            bar_ts = int(dt_bar.timestamp())
            o_val = round(float(o), 2)
            h_val = round(float(h), 2)
            l_val = round(float(l), 2)
            c_val = round(float(c), 2)
            v_val = int(volumes[i] or 0)
            if is_intraday_bar and candles and candles[-1]["ts"] == bar_ts:
                candles[-1]["high"] = max(candles[-1]["high"], h_val)
                candles[-1]["low"] = min(candles[-1]["low"], l_val)
                candles[-1]["close"] = c_val
                candles[-1]["volume"] += v_val
            else:
                candles.append(
                    {
                        "ts": bar_ts,
                        "time": dt_bar.strftime("%H:%M") if range_str == "1d" else dt_bar.strftime("%Y-%m-%d %H:%M"),
                        "date": dt_bar.strftime("%Y-%m-%d"),
                        "open": o_val,
                        "high": h_val,
                        "low": l_val,
                        "close": c_val,
                        "volume": v_val,
                    }
                )

        price = float(meta.get("regularMarketPrice") or (candles[-1]["close"] if candles else 0.0))
        prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
        change_abs = round(price - prev_close, 2)
        change_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0

        payload = {
            "symbol": symbol,
            "price": round(price, 2),
            "prev_close": round(prev_close, 2),
            "change": change_abs,
            "change_pct": change_pct,
            "candles": candles,
            "latency_ms": latency_ms,
            "fetched_at": datetime.now(IST).isoformat(),
        }
        _CACHE[cache_key] = (now_ts, payload)
        _CACHE_BUCKETS[cache_key] = (cur_now.strftime("%Y-%m-%d"), _intraday_bar_bucket(cur_now, interval))
        if candles:
            _LAST_GOOD_YAHOO[cache_key] = payload
        if is_hist and candles:
            _db.set_cached_candles(cache_key, payload)
        return payload


def is_indian_market_open(now_dt: datetime | None = None) -> tuple[bool, str]:
    now = now_dt or datetime.now(IST)
    if now.weekday() >= 5:
        return False, "Weekend · Next session Mon 09:15 IST"
    minutes = now.hour * 60 + now.minute
    if 9 * 60 + 15 <= minutes <= 15 * 60 + 30:
        expiry_note = "NIFTY expiry today" if now.weekday() == 1 else ("SENSEX expiry today" if now.weekday() == 3 else "NSE/BSE F&O live")
        return True, f"Market open · {expiry_note}"
    if minutes < 9 * 60 + 15:
        return False, "Pre-open · Market opens 09:15 IST"
    return False, "Post-close · Last session data live"


def _fetch_angelone_market_snapshot(client: _brokers.AngelOneClient, market_open: bool, market_label: str) -> dict | None:
    cache_key = "ao:snapshot"
    now_ts = time.time()
    ttl = 2 if market_open else 10
    cached = _CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) < ttl:
        snap_copy = dict(cached[1])  # type: ignore
        snap_copy["market_open"] = market_open
        snap_copy["market_status"] = market_label
        snap_copy["ist_time"] = datetime.now(IST).strftime("%A, %d %b %Y · %H:%M:%S IST")
        return snap_copy

    res = client.get_market_quote(
        {"NSE": ["99926000", "99926017"], "BSE": ["99919000"]},
        mode="OHLC",
    )
    quotes = res.get("quotes") or {}
    nifty_q = quotes.get("NSE:99926000")
    sensex_q = quotes.get("BSE:99919000")
    vix_q = quotes.get("NSE:99926017")
    if not (nifty_q and sensex_q):
        return None

    def _fmt_ticker(label: str, q: dict | None, fallback_price: float = 14.5) -> dict:
        if not q:
            return {"label": label, "price": fallback_price, "prev_close": fallback_price, "change": 0.0, "change_pct": 0.0}
        ltp = round(float(q.get("ltp") or 0.0), 2)
        prev_c = round(float(q.get("close") or q.get("open") or ltp), 2)
        chg = round(ltp - prev_c, 2)
        pct = round(((ltp - prev_c) / prev_c) * 100.0, 2) if prev_c else 0.0
        return {"label": label, "price": ltp, "prev_close": prev_c, "change": chg, "change_pct": pct}

    payload = {
        "market_open": market_open,
        "market_status": market_label,
        "ist_time": datetime.now(IST).strftime("%A, %d %b %Y · %H:%M:%S IST"),
        "latency_ms": int(res.get("latency_ms", 20)),
        "data_source": "AngelOne SmartAPI",
        "tickers": {
            "NIFTY": _fmt_ticker("NIFTY 50", nifty_q, 25000.0),
            "SENSEX": _fmt_ticker("SENSEX", sensex_q, 80000.0),
            "INDIAVIX": _fmt_ticker("INDIA VIX", vix_q, 14.5),
        },
    }
    _CACHE[cache_key] = (now_ts, payload)
    return payload


def get_live_market_snapshot() -> dict:
    market_open, market_label = is_indian_market_open()
    ao_client = _get_connected_angelone_client()
    if ao_client is not None:
        try:
            ao_snap = _fetch_angelone_market_snapshot(ao_client, market_open, market_label)
            if ao_snap is not None:
                return ao_snap
        except Exception:
            _mark_angelone_cooldown(ao_client)

    spot_ttl = 2 if market_open else 12
    nifty = fetch_yahoo_chart("^NSEI", interval="5m", range_str="1d", ttl_seconds=spot_ttl)
    sensex = fetch_yahoo_chart("^BSESN", interval="5m", range_str="1d", ttl_seconds=spot_ttl)
    vix = fetch_yahoo_chart("^INDIAVIX", interval="5m", range_str="1d", ttl_seconds=10 if market_open else 15)
    return {
        "market_open": market_open,
        "market_status": market_label,
        "ist_time": datetime.now(IST).strftime("%A, %d %b %Y · %H:%M:%S IST"),
        "latency_ms": max(nifty["latency_ms"], sensex["latency_ms"]),
        "data_source": "Yahoo Fallback",
        "tickers": {
            "NIFTY": {
                "label": "NIFTY 50",
                "price": nifty["price"],
                "prev_close": nifty["prev_close"],
                "change": nifty["change"],
                "change_pct": nifty["change_pct"],
            },
            "SENSEX": {
                "label": "SENSEX",
                "price": sensex["price"],
                "prev_close": sensex["prev_close"],
                "change": sensex["change"],
                "change_pct": sensex["change_pct"],
            },
            "INDIAVIX": {
                "label": "INDIA VIX",
                "price": vix["price"],
                "prev_close": vix["prev_close"],
                "change": vix["change"],
                "change_pct": vix["change_pct"],
            },
        },
    }



def get_atm_strike(spot: float, index_symbol: str) -> int:
    step = INDEX_CONFIG[index_symbol.upper()]["step"]
    return int(round(spot / step) * step)


def parse_strike_mode(strike_mode: str | None = None, slug: str = "") -> tuple[int, str]:
    """
    Parses a strike_mode like 'ITM1_915', 'ITM2_915', 'ITM3_930', or 'ITM2' into (depth, anchor_hhmm).
    """
    s = str(strike_mode or "").strip().upper()
    depth = 1
    if "ITM3" in s or s == "3":
        depth = 3
    elif "ITM2" in s or s == "2":
        depth = 2
    if "915" in s:
        anchor = "09:15"
    elif "930" in s or slug == "nifty_breakout_bot":
        anchor = "09:30"
    else:
        anchor = "09:15"
    return depth, anchor


def format_strike_mode(depth: int = 1, anchor_hhmm: str = "09:15") -> str:
    safe_depth = min(3, max(1, int(depth or 1)))
    suffix = "930" if anchor_hhmm == "09:30" else "915"
    return f"ITM{safe_depth}_{suffix}"


def select_itm_strikes(spot_anchor: float, index_symbol: str, depth: int = 1) -> dict[str, int]:
    """
    Selects Nth In-The-Money (ITM1, ITM2, ITM3) Call and Put strikes based on anchor spot close.
    Example (NIFTY step 50, spot 24356.15):
      ITM1: CE = 24350, PE = 24400
      ITM2: CE = 24300, PE = 24450
      ITM3: CE = 24250, PE = 24500
    """
    step = INDEX_CONFIG[index_symbol.upper()]["step"]
    if spot_anchor <= 0:
        return {"CE": 0, "PE": 0}
    safe_depth = min(3, max(1, int(depth or 1)))
    shift = (safe_depth - 1) * step

    ce_floor = int(math.floor(spot_anchor / step) * step)
    if abs(spot_anchor - ce_floor) < 1e-6:
        ce_itm1 = ce_floor - step
    else:
        ce_itm1 = ce_floor

    pe_ceil = int(math.ceil(spot_anchor / step) * step)
    if abs(pe_ceil - spot_anchor) < 1e-6:
        pe_itm1 = pe_ceil + step
    else:
        pe_itm1 = pe_ceil
    return {"CE": ce_itm1 - shift, "PE": pe_itm1 + shift}


def select_itm1_strikes(spot_915: float, index_symbol: str) -> dict[str, int]:
    """
    Selects 1st In-The-Money (ITM1) Call and Put strikes based on the 09:15 AM 5-min spot close.
    """
    return select_itm_strikes(spot_915, index_symbol, depth=1)


def extract_anchor_spot(spot_candles: list[dict], fallback_spot: float, anchor_hhmm: str = "09:15") -> float:
    """
    Returns the close price of the anchor candle ('09:15' or '09:30') from intraday spot candles.
    """
    if not spot_candles:
        return fallback_spot
    if anchor_hhmm == "09:30":
        for c in spot_candles:
            hhmm = c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]
            if hhmm == "09:30":
                return float(c["close"])
        if len(spot_candles) >= 4:
            return float(spot_candles[3]["close"])
    return float(spot_candles[0]["close"])


def format_contract_symbol(index_symbol: str, strike: int, option_type: str) -> str:
    return f"{index_symbol.upper()} {strike} {option_type.upper()}"


def compute_ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out: list[float] = []
    ema_val = values[0]
    for i, val in enumerate(values):
        if i == 0:
            ema_val = val
        elif i < period:
            ema_val = sum(values[: i + 1]) / float(i + 1)
        else:
            ema_val = val * alpha + ema_val * (1.0 - alpha)
        out.append(round(ema_val, 2))
    return out


def compute_session_vwap(candles: list[dict]) -> list[float]:
    cum_pv = 0.0
    cum_vol = 0.0
    out: list[float] = []
    for c in candles:
        hlc3 = (c["high"] + c["low"] + c["close"]) / 3.0
        vol = float(max(1, c.get("volume", 1)))
        cum_pv += hlc3 * vol
        cum_vol += vol
        out.append(round(cum_pv / cum_vol, 2))
    return out


def _spot_to_option_candles(
    spot_candles: list[dict],
    strike: int,
    option_type: str,
    iv: float,
    t_base: float,
    bar_minutes: int = 5,
) -> list[dict]:
    opt_up = option_type.upper()
    out: list[dict] = []
    total = max(1, len(spot_candles))
    for i, c in enumerate(spot_candles):
        t_step = t_base + ((total - 1 - i) * (float(bar_minutes) / (365.0 * 24.0 * 60.0)))
        o_p = black_scholes(c["open"], strike, t_step, 0.065, iv, opt_up)["price"]
        c_p = black_scholes(c["close"], strike, t_step, 0.065, iv, opt_up)["price"]
        h_s = c["high"] if opt_up == "CE" else c["low"]
        l_s = c["low"] if opt_up == "CE" else c["high"]
        h_p = max(o_p, c_p, black_scholes(h_s, strike, t_step, 0.065, iv, opt_up)["price"])
        l_p = min(o_p, c_p, black_scholes(l_s, strike, t_step, 0.065, iv, opt_up)["price"])
        vol = c["volume"] if c["volume"] > 0 else int(abs(c["high"] - c["low"]) * 180 + 400)
        hhmm = c["time"].split(" ")[-1]
        out.append(
            {
                "ts": c["ts"],
                "time": c["time"],
                "hhmm": hhmm,
                "date": c["date"],
                "open": round(o_p, 2),
                "high": round(h_p, 2),
                "low": round(l_p, 2),
                "close": round(c_p, 2),
                "volume": vol,
                "spot_close": c["close"],
            }
        )
    return out


def compute_atr_series(candles: list[dict], period: int = 14) -> list[float]:
    """
    Computes Wilder's Average True Range (ATR) series over OHLC candles.
    """
    if not candles:
        return []
    trs: list[float] = []
    for i, c in enumerate(candles):
        hi = float(c["high"])
        lo = float(c["low"])
        if i == 0:
            tr = max(0.0, hi - lo)
        else:
            prev_c = float(candles[i - 1]["close"])
            tr = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        trs.append(tr)

    atrs: list[float] = []
    p = max(1, int(period))
    rma = 0.0
    for i, tr in enumerate(trs):
        if i < p - 1:
            rma = sum(trs[: i + 1]) / float(i + 1)
        elif i == p - 1:
            rma = sum(trs[:p]) / float(p)
        else:
            rma = ((rma * (p - 1)) + tr) / float(p)
        atrs.append(round(rma, 2))
    return atrs


def compute_option_indicators(
    session_opt_candles: list[dict],
    prev_session_opt_candles: list[dict] | None = None,
) -> dict:
    closes = [c["close"] for c in session_opt_candles]
    ema9 = compute_ema_series(closes, 9)
    ema21 = compute_ema_series(closes, 21)
    vwap = compute_session_vwap(session_opt_candles)

    prev_list = list(prev_session_opt_candles or [])
    combined_for_atr = prev_list + list(session_opt_candles)
    combined_atr = compute_atr_series(combined_for_atr, 14)
    prev_len = len(prev_list)
    atr14_series = combined_atr[prev_len:] if session_opt_candles else []

    for i, c in enumerate(session_opt_candles):
        c["ema9"] = ema9[i]
        c["ema21"] = ema21[i]
        c["vwap"] = vwap[i]
        c["atr14"] = atr14_series[i]

    pdh: float | None = None
    pdl: float | None = None
    prev_day_open: float | None = None
    prev_day_close: float | None = None
    prev_day_red: bool = False
    if prev_list:
        pdh = round(max(c["high"] for c in prev_list), 2)
        pdl = round(min(c["low"] for c in prev_list), 2)
        prev_day_open = round(float(prev_list[0]["open"]), 2)
        prev_day_close = round(float(prev_list[-1]["close"]), 2)
        prev_day_red = prev_day_close < prev_day_open

    if prev_len >= 14:
        atr_brick_raw = combined_atr[prev_len - 1]
    elif atr14_series:
        atr_brick_raw = atr14_series[-1]
    elif prev_len > 0:
        atr_brick_raw = combined_atr[prev_len - 1]
    else:
        atr_brick_raw = 10.0
    renko_atr_brick_size = round(max(1.0, float(atr_brick_raw or 10.0)), 2)
    latest_atr14 = round(float(atr14_series[-1]), 2) if atr14_series else renko_atr_brick_size

    orb_915_high: float | None = None
    for c in session_opt_candles:
        if c.get("hhmm") == "09:15":
            orb_915_high = round(c["high"], 2)
            break
    if orb_915_high is None and session_opt_candles:
        first_hhmm = str(session_opt_candles[0].get("hhmm") or "")
        if first_hhmm in ("", "09:15"):
            orb_915_high = round(session_opt_candles[0]["high"], 2)

    orb_930_high: float | None = None
    orb_930_idx: int = -1
    for idx_i, c in enumerate(session_opt_candles):
        if c.get("hhmm") == "09:30":
            orb_930_high = round(c["high"], 2)
            orb_930_idx = idx_i
            break
    if orb_930_high is None and len(session_opt_candles) >= 4:
        first_hhmm = str(session_opt_candles[0].get("hhmm") or "")
        if first_hhmm in ("", "09:15"):
            orb_930_high = round(session_opt_candles[3]["high"], 2)
            orb_930_idx = 3

    orb_30m_bars = [
        c
        for c in session_opt_candles
        if "09:15" <= str(c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]) < "09:45"
    ]
    orb_30m_high: float | None = round(max(float(c["high"]) for c in orb_30m_bars), 2) if orb_30m_bars else None

    return {
        "ema9": ema9,
        "ema21": ema21,
        "vwap": vwap,
        "atr14_series": atr14_series,
        "atr14": latest_atr14,
        "renko_atr_brick_size": renko_atr_brick_size,
        "pdh": pdh,
        "pdl": pdl,
        "prev_day_open": prev_day_open,
        "prev_day_close": prev_day_close,
        "prev_day_red": prev_day_red,
        "orb_915_high": orb_915_high,
        "orb_930_high": orb_930_high,
        "orb_930_idx": orb_930_idx,
        "orb_30m_high": orb_30m_high,
        "renko_bricks": compute_renko_bricks(session_opt_candles, 10.0, prev_candles=prev_list),
        "renko_atr_bricks": compute_renko_bricks(session_opt_candles, renko_atr_brick_size, prev_candles=prev_list),
    }


def compute_renko_bricks(
    candles: list[dict],
    brick_size: float = 10.0,
    prev_candles: list[dict] | None = None,
) -> list[dict]:
    """
    Converts intraday option OHLC candles into fixed-size Traditional Renko blocks (default 10 points).
    When prev_candles is supplied, carries yesterday's final Renko box & trend into today so reversal
    requires a true 2x brick move (matching Dhan/TradingView Traditional Renko).
    Bricks from prev_candles carry bar_idx < 0; bricks from candles carry bar_idx >= 0.
    """
    prev_list = list(prev_candles or [])
    all_bars = prev_list + list(candles or [])
    if not all_bars or brick_size <= 0:
        return []
    anchor = round(float(all_bars[0]["open"]) / brick_size) * brick_size
    if anchor <= 0:
        anchor = float(all_bars[0]["open"])
    brick_low = anchor
    brick_high = anchor
    trend = 0
    bricks: list[dict] = []
    prev_len = len(prev_list)

    for raw_idx, c in enumerate(all_bars):
        bar_idx = raw_idx - prev_len
        px = float(c["close"])
        hhmm = c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]

        if trend == 0:
            while px >= brick_high + brick_size - 1e-9:
                nxt = round(brick_high + brick_size, 2)
                bricks.append({"idx": len(bricks), "bar_idx": bar_idx, "hhmm": hhmm, "open": round(brick_high, 2), "close": nxt, "dir": 1})
                brick_low = brick_high
                brick_high = nxt
                trend = 1
            if trend == 0:
                while px <= brick_low - brick_size + 1e-9:
                    nxt = round(max(0.05, brick_low - brick_size), 2)
                    bricks.append({"idx": len(bricks), "bar_idx": bar_idx, "hhmm": hhmm, "open": round(brick_low, 2), "close": nxt, "dir": -1})
                    brick_high = brick_low
                    brick_low = nxt
                    trend = -1
        elif trend == 1:
            while px >= brick_high + brick_size - 1e-9:
                nxt = round(brick_high + brick_size, 2)
                bricks.append({"idx": len(bricks), "bar_idx": bar_idx, "hhmm": hhmm, "open": round(brick_high, 2), "close": nxt, "dir": 1})
                brick_low = brick_high
                brick_high = nxt
            if px <= brick_low - brick_size + 1e-9:
                while px <= brick_low - brick_size + 1e-9:
                    nxt = round(max(0.05, brick_low - brick_size), 2)
                    bricks.append({"idx": len(bricks), "bar_idx": bar_idx, "hhmm": hhmm, "open": round(brick_low, 2), "close": nxt, "dir": -1})
                    brick_high = brick_low
                    brick_low = nxt
                    trend = -1
                    if nxt <= 0.05:
                        break
        else:
            while px <= brick_low - brick_size + 1e-9:
                nxt = round(max(0.05, brick_low - brick_size), 2)
                bricks.append({"idx": len(bricks), "bar_idx": bar_idx, "hhmm": hhmm, "open": round(brick_low, 2), "close": nxt, "dir": -1})
                brick_high = brick_low
                brick_low = nxt
                if nxt <= 0.05:
                    break
            if px >= brick_high + brick_size - 1e-9:
                while px >= brick_high + brick_size - 1e-9:
                    nxt = round(brick_high + brick_size, 2)
                    bricks.append({"idx": len(bricks), "bar_idx": bar_idx, "hhmm": hhmm, "open": round(brick_high, 2), "close": nxt, "dir": 1})
                    brick_low = brick_high
                    brick_high = nxt
                    trend = 1
    return bricks


def is_in_no_trade_zone(hhmm: str, ntz_start: str = "11:00", ntz_end: str = "13:00") -> bool:
    return bool(hhmm and ntz_start <= hhmm < ntz_end)


def get_live_option_chain(index_symbol: str = "NIFTY", strikes_around: int = 5) -> dict:
    idx = index_symbol.upper()
    if idx not in ("NIFTY", "SENSEX"):
        idx = "NIFTY"
    cfg = INDEX_CONFIG[idx]
    ao_client = _get_connected_angelone_client()
    spot_data = None
    vix_price = 14.5
    data_source = "Yahoo Fallback"

    if ao_client is not None:
        try:
            spot_exch, spot_tok = ANGELONE_INDEX_TOKENS[idx]
            spot_data = fetch_angelone_candles(ao_client, spot_exch, spot_tok, interval="5m", range_str="1d", ttl_seconds=5)
            snap_live = get_live_market_snapshot()
            spot_live = float(snap_live["tickers"][idx]["price"])
            if spot_live > 0:
                spot_data["price"] = spot_live
            vix_price = float(snap_live["tickers"]["INDIAVIX"]["price"] or 14.5)
            data_source = "AngelOne SmartAPI"
        except Exception:
            spot_data = None

    if spot_data is None or not spot_data.get("candles"):
        spot_data = fetch_yahoo_chart(cfg["yahoo"], interval="5m", range_str="1d", ttl_seconds=12)
        vix_data = fetch_yahoo_chart("^INDIAVIX", interval="5m", range_str="1d", ttl_seconds=15)
        vix_price = float(vix_data["price"] or 14.5)

    spot = spot_data["price"]
    iv = max(0.09, vix_price / 100.0)
    atm = get_atm_strike(spot, idx)
    spot_915 = spot_data["candles"][0]["close"] if spot_data["candles"] else spot
    itm1 = select_itm1_strikes(spot_915, idx)
    t_years = time_to_expiry_years(idx)
    _, expiry_label = next_weekly_expiry(idx)

    # Batch-fetch real option LTPs from Angel One when connected
    real_quotes: dict[str, dict] = {}
    strike_tokens: list[tuple[int, str, str, str]] = []
    for offset in range(-strikes_around, strikes_around + 1):
        strike = atm + offset * cfg["step"]
        for opt_t in ("CE", "PE"):
            resolved = _brokers.instrument_master.resolve_option_contract(idx, strike, opt_t)
            if resolved.get("symbol_token"):
                strike_tokens.append((strike, opt_t, resolved["exchange"], resolved["symbol_token"]))

    if ao_client is not None and strike_tokens:
        try:
            exch_map: dict[str, list[str]] = {}
            for _, _, exch_n, tok_n in strike_tokens:
                exch_map.setdefault(exch_n, []).append(tok_n)
            q_res = ao_client.get_market_quote(exch_map, mode="LTP")
            real_quotes = q_res.get("quotes") or {}
        except Exception:
            real_quotes = {}

    tok_lookup = {(st_k, opt_k): (ex_k, tok_k) for st_k, opt_k, ex_k, tok_k in strike_tokens}
    rows = []
    for offset in range(-strikes_around, strikes_around + 1):
        strike = atm + offset * cfg["step"]
        ce = black_scholes(spot, strike, t_years, 0.065, iv, "CE")
        pe = black_scholes(spot, strike, t_years, 0.065, iv, "PE")
        for opt_k, opt_obj in (("CE", ce), ("PE", pe)):
            ex_tok = tok_lookup.get((strike, opt_k))
            if ex_tok:
                q_hit = real_quotes.get(f"{ex_tok[0]}:{ex_tok[1]}")
                if q_hit and float(q_hit.get("ltp") or 0.0) > 0:
                    opt_obj["price"] = round(float(q_hit["ltp"]), 2)
        rows.append(
            {
                "strike": strike,
                "is_atm": strike == atm,
                "is_itm1_ce": strike == itm1["CE"],
                "is_itm1_pe": strike == itm1["PE"],
                "ce_symbol": format_contract_symbol(idx, strike, "CE"),
                "pe_symbol": format_contract_symbol(idx, strike, "PE"),
                "ce": ce,
                "pe": pe,
            }
        )
    return {
        "index_symbol": idx,
        "spot": spot,
        "spot_915_close": spot_915,
        "atm_strike": atm,
        "itm1_ce": itm1["CE"],
        "itm1_pe": itm1["PE"],
        "lot_size": cfg["lot_size"],
        "step": cfg["step"],
        "vix": vix_price,
        "expiry": expiry_label,
        "data_source": data_source,
        "fetched_at": spot_data.get("fetched_at", ""),
        "rows": rows,
    }


def get_option_ohlc_candles(
    index_symbol: str,
    strike: int | None = None,
    option_type: str = "CE",
    interval: str = "5m",
    range_str: str = "1d",
    anchor_hhmm: str = "09:15",
    itm_depth: int = 1,
) -> dict:
    idx = index_symbol.upper()
    if idx not in ("NIFTY", "SENSEX"):
        idx = "NIFTY"
    cfg = INDEX_CONFIG[idx]
    safe_interval = interval if interval in ("5m", "15m", "1h", "1d") else "5m"
    safe_range = range_str if range_str in ("1d", "5d", "1mo") else "1d"
    safe_anchor = "09:30" if anchor_hhmm == "09:30" else "09:15"
    safe_depth = min(3, max(1, int(itm_depth or 1)))
    fetch_range = "5d" if safe_range == "1d" and safe_interval in ("5m", "15m") else safe_range
    if safe_interval == "1h" and safe_range == "1d":
        fetch_range = "5d"

    market_open_now, _ = is_indian_market_open()
    candle_ttl = 12 if market_open_now else 15
    ao_client = _get_connected_angelone_client()

    spot_data = None
    vix_price = 14.5
    used_angelone_spot = False

    if ao_client is not None:
        try:
            spot_exch, spot_tok = ANGELONE_INDEX_TOKENS[idx]
            spot_data = fetch_angelone_candles(ao_client, spot_exch, spot_tok, interval=safe_interval, range_str=fetch_range, ttl_seconds=candle_ttl)
            if spot_data.get("candles"):
                used_angelone_spot = True
                try:
                    ao_snap = _fetch_angelone_market_snapshot(ao_client, market_open_now, "")
                    if ao_snap:
                        live_s = float(ao_snap["tickers"][idx]["price"] or 0.0)
                        if live_s > 0:
                            spot_data["price"] = live_s
                        vix_price = float(ao_snap["tickers"]["INDIAVIX"]["price"] or 14.5)
                except Exception:
                    pass
        except Exception:
            spot_data = None

    if spot_data is None or not spot_data.get("candles"):
        spot_data = fetch_yahoo_chart(cfg["yahoo"], interval=safe_interval, range_str=fetch_range, ttl_seconds=candle_ttl)
        vix_data = fetch_yahoo_chart("^INDIAVIX", interval="5m", range_str="1d", ttl_seconds=10 if market_open_now else 15)
        vix_price = float(vix_data["price"] or 14.5)

    spot = spot_data["price"]
    iv = max(0.09, vix_price / 100.0)
    all_spot_candles = spot_data["candles"]

    sessions: dict[str, list[dict]] = {}
    for c in all_spot_candles:
        sessions.setdefault(c["date"], []).append(c)
    session_dates = sorted(sessions.keys())

    cur_spot_candles = sessions[session_dates[-1]] if session_dates else []
    prev_spot_candles = sessions[session_dates[-2]] if len(session_dates) >= 2 else []

    spot_915 = extract_anchor_spot(cur_spot_candles, spot, "09:15")
    spot_anchor = extract_anchor_spot(cur_spot_candles, spot, safe_anchor)
    itm1 = select_itm_strikes(spot_anchor, idx, depth=1)
    itm_selected = select_itm_strikes(spot_anchor, idx, depth=safe_depth)
    opt_up = option_type.upper() if option_type.upper() in ("CE", "PE") else "CE"
    resolved_strike = strike if strike else itm_selected[opt_up]
    t_base = time_to_expiry_years(idx)
    bar_mins = 15 if safe_interval == "15m" else (60 if safe_interval == "1h" else 5)

    data_source = "angelone_spot_bs" if used_angelone_spot else "yahoo_bs"
    real_opt_sessions: dict[str, list[dict]] = {}
    real_opt_dates: list[str] = []
    opt_stale_fallback = False

    opt_tok = ""
    opt_exch = cfg["exchange"]
    if ao_client is not None:
        resolved_contract = _brokers.instrument_master.resolve_option_contract(idx, resolved_strike, opt_up)
        opt_tok = str(resolved_contract.get("symbol_token") or "").strip()
        opt_exch = str(resolved_contract.get("exchange") or cfg["exchange"])
        if opt_tok:
            _subscribe_live_ws_option(opt_exch, opt_tok)
            opt_sess_key = (idx, int(resolved_strike), opt_up, safe_interval, fetch_range)
            try:
                opt_raw = fetch_angelone_candles(ao_client, opt_exch, opt_tok, interval=safe_interval, range_str=fetch_range, ttl_seconds=candle_ttl)
                opt_stale_fallback = bool(opt_raw.get("stale_fallback"))
                for c in opt_raw.get("candles") or []:
                    real_opt_sessions.setdefault(c["date"], []).append(c)
                real_opt_dates = sorted(real_opt_sessions.keys())
                if real_opt_dates and (not session_dates or real_opt_dates[-1] >= session_dates[-1]):
                    _LAST_GOOD_OPT_SESSIONS[opt_sess_key] = (
                        {d: [dict(x) for x in bars_d] for d, bars_d in real_opt_sessions.items()},
                        list(real_opt_dates),
                    )
            except Exception:
                cached_sess = _LAST_GOOD_OPT_SESSIONS.get(opt_sess_key)
                if cached_sess and cached_sess[1] and (not session_dates or cached_sess[1][-1] >= session_dates[-1]):
                    real_opt_sessions = {d: [dict(x) for x in bars_d] for d, bars_d in cached_sess[0].items()}
                    real_opt_dates = list(cached_sess[1])
                    opt_stale_fallback = True
                else:
                    real_opt_sessions = {}
                    real_opt_dates = []

    use_real_opt = bool(real_opt_dates and (not session_dates or real_opt_dates[-1] >= session_dates[-1]))
    broker_opt_unavailable = bool(ao_client is not None and opt_tok and not use_real_opt)
    if use_real_opt:
        data_source = "angelone_option_candles"
        cur_opt = [dict(c) for c in real_opt_sessions[real_opt_dates[-1]]]
        prev_opt = [dict(c) for c in real_opt_sessions[real_opt_dates[-2]]] if len(real_opt_dates) >= 2 else []
        out_session_date = real_opt_dates[-1]
        out_sessions_count = len(real_opt_dates)
    else:
        cur_opt = _spot_to_option_candles(cur_spot_candles, resolved_strike, opt_up, iv, t_base, bar_minutes=bar_mins)
        prev_opt = (
            _spot_to_option_candles(prev_spot_candles, resolved_strike, opt_up, iv, t_base + (1.0 / 365.0), bar_minutes=bar_mins)
            if prev_spot_candles
            else []
        )
        out_session_date = session_dates[-1] if session_dates else ""
        out_sessions_count = len(session_dates)

    # Merge ultra-fresh Angel One SmartWebSocketV2 option LTP into the forming candle only
    now_ist = datetime.now(IST)
    if market_open_now and out_session_date == now_ist.strftime("%Y-%m-%d") and cur_opt and opt_tok:
        ws_opt_ltp = _get_live_ws_option_ltp(idx, resolved_strike, opt_up, opt_exch, opt_tok)
        if ws_opt_ltp is not None and ws_opt_ltp > 0:
            last_bar = cur_opt[-1]
            if not _is_candle_closed(last_bar, bar_mins, now_ist):
                last_bar["close"] = ws_opt_ltp
                last_bar["high"] = round(max(float(last_bar["high"]), ws_opt_ltp), 2)
                last_bar["low"] = round(min(float(last_bar["low"]), ws_opt_ltp), 2)
            else:
                sess_start = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
                cur_bucket = max(0, _intraday_bar_bucket(now_ist, safe_interval))
                cur_open_dt = sess_start + timedelta(minutes=cur_bucket * bar_mins)
                if cur_open_dt.timestamp() > float(last_bar.get("ts") or 0):
                    cur_hhmm = cur_open_dt.strftime("%H:%M")
                    cur_opt.append(
                        {
                            "ts": int(cur_open_dt.timestamp()),
                            "time": cur_hhmm if safe_range == "1d" else cur_open_dt.strftime("%Y-%m-%d %H:%M"),
                            "hhmm": cur_hhmm,
                            "date": out_session_date,
                            "open": ws_opt_ltp,
                            "high": ws_opt_ltp,
                            "low": ws_opt_ltp,
                            "close": ws_opt_ltp,
                            "volume": 0,
                        }
                    )

    cur_indicators = compute_option_indicators(cur_opt, prev_opt)

    if safe_range in ("5d", "1mo"):
        if use_real_opt:
            multi_opt: list[dict] = []
            for s_date in real_opt_dates:
                s_opt = [dict(c) for c in real_opt_sessions[s_date]]
                s_vwap = compute_session_vwap(s_opt)
                for k_i, item in enumerate(s_opt):
                    item["vwap"] = s_vwap[k_i]
                multi_opt.extend(s_opt)
            all_closes = [c["close"] for c in multi_opt]
            all_ema9 = compute_ema_series(all_closes, 9)
            all_ema21 = compute_ema_series(all_closes, 21)
            for k_i, item in enumerate(multi_opt):
                item["ema9"] = all_ema9[k_i]
                item["ema21"] = all_ema21[k_i]
            out_candles = multi_opt
        elif session_dates:
            multi_opt = []
            total_days = len(session_dates)
            for s_i, s_date in enumerate(session_dates):
                days_ago = total_days - 1 - s_i
                s_t = t_base + (days_ago / 365.0)
                s_opt = _spot_to_option_candles(sessions[s_date], resolved_strike, opt_up, iv, s_t, bar_minutes=bar_mins)
                s_vwap = compute_session_vwap(s_opt)
                for k_i, item in enumerate(s_opt):
                    item["vwap"] = s_vwap[k_i]
                multi_opt.extend(s_opt)
            all_closes = [c["close"] for c in multi_opt]
            all_ema9 = compute_ema_series(all_closes, 9)
            all_ema21 = compute_ema_series(all_closes, 21)
            for k_i, item in enumerate(multi_opt):
                item["ema9"] = all_ema9[k_i]
                item["ema21"] = all_ema21[k_i]
            out_candles = multi_opt
        else:
            out_candles = cur_opt
    else:
        out_candles = cur_opt

    return {
        "index_symbol": idx,
        "contract_symbol": format_contract_symbol(idx, resolved_strike, opt_up),
        "strike": resolved_strike,
        "option_type": opt_up,
        "interval": safe_interval,
        "range": safe_range,
        "anchor_hhmm": safe_anchor,
        "session_date": out_session_date,
        "sessions_count": out_sessions_count,
        "data_source": data_source,
        "broker_opt_unavailable": broker_opt_unavailable,
        "stale_fallback": opt_stale_fallback,
        "spot": spot,
        "spot_915_close": round(spot_915, 2),
        "spot_anchor_close": round(spot_anchor, 2),
        "itm_depth": safe_depth,
        "itm1_ce": itm1["CE"],
        "itm1_pe": itm1["PE"],
        "selected_ce": itm_selected["CE"],
        "selected_pe": itm_selected["PE"],
        "vix": vix_price,
        "fetched_at": spot_data.get("fetched_at", ""),
        "indicators": {
            "pdh": cur_indicators["pdh"],
            "pdl": cur_indicators["pdl"],
            "orb_915_high": cur_indicators["orb_915_high"],
            "orb_930_high": cur_indicators["orb_930_high"],
            "orb_30m_high": cur_indicators["orb_30m_high"],
            "atr14": cur_indicators["atr14"],
            "renko_atr_brick_size": cur_indicators["renko_atr_brick_size"],
            "prev_day_open": cur_indicators["prev_day_open"],
            "prev_day_close": cur_indicators["prev_day_close"],
            "prev_day_red": cur_indicators["prev_day_red"],
        },
        "candles": out_candles,
        "prev_candles": prev_opt,
    }


def calculate_charges(
    entry_price: float,
    exit_price: float,
    qty: int,
    brokerage_per_order: float = 20.0,
) -> dict:
    """
    Calculates realistic Indian F&O option trading statutory charges.
    """
    buy_val = max(0.0, entry_price * qty)
    sell_val = max(0.0, exit_price * qty)
    turnover = buy_val + sell_val
    brokerage = brokerage_per_order * 2.0
    stt = round(sell_val * 0.001, 2)
    exchange_txn = round(turnover * 0.0003503, 2)
    sebi = round(turnover * 0.000001, 2)
    stamp = round(buy_val * 0.00003, 2)
    gst = round((brokerage + exchange_txn + sebi) * 0.18, 2)
    total = round(brokerage + stt + exchange_txn + sebi + stamp + gst, 2)
    return {
        "brokerage": round(brokerage, 2),
        "stt": stt,
        "exchange_txn": exchange_txn,
        "sebi": sebi,
        "stamp": stamp,
        "gst": gst,
        "total": total,
    }


_SAFE_BUILTINS = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "range": range,
    "round": round,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "True": True,
    "False": False,
    "None": None,
}

RENKO_ATR_SLUGS = (
    "renko_atr_5m",
    "pdc_renko_atr_5m",
    "sensex_pdc_renko_atr_5m",
)

RENKO_BUILTIN_SLUGS = (
    "renko_2_blocks_15m",
    "renko_3_blocks_15m",
    "renko_3_10_block_size",
    "renko_2_10_block_size",
    "renko_atr_5m",
    "pdc_renko_atr_5m",
    "sensex_renko_5_10_block_size",
    "sensex_pdc_renko_atr_5m",
)


def renko_required_green_blocks(slug: str) -> int:
    if slug == "sensex_renko_5_10_block_size":
        return 6
    if slug in ("renko_3_10_block_size", "renko_atr_5m"):
        return 4
    if slug == "renko_2_10_block_size":
        return 3
    if slug in ("renko_2_blocks_15m", "pdc_renko_atr_5m", "sensex_pdc_renko_atr_5m"):
        return 2
    return 3


_BUILTIN_HEADERS = {
    "orb_breakout": "# orb_breakout.py — 5m ORB Breakout",
    "orm_breakout_15m": "# orm_breakout_15m.py — 15m ORM Breakout",
    "nifty_breakout_bot": "# nifty_breakout_bot.py — 5m Nifty 9:30 Breakout",
    "orb_30m": "# orb_30m.py — ORB_30M",
    "renko_3_blocks_15m": "# renko_3_blocks_15m.py — 15m Nifty ITM1 Renko 3 Green Blocks",
    "renko_2_blocks_15m": "# renko_2_blocks_15m.py — 15m Nifty ITM1 Renko 2 Green Blocks",
    "renko_3_10_block_size": "# renko_3_10_block_size.py — Renko_3_10-Block Size",
    "renko_2_10_block_size": "# renko_2_10_block_size.py — Renko_2_10-Block Size",
    "renko_atr_5m": "# renko_atr_5m.py — Renko_ATR_5M",
    "pdc_renko_atr_5m": "# pdc_renko_atr_5m.py — PDC_Renko_ATR_5M",
    "sensex_renko_5_10_block_size": "# sensex_renko_5_10_block_size.py — SENSEX_Renko_5_10-Block Size",
    "sensex_pdc_renko_atr_5m": "# sensex_pdc_renko_atr_5m.py — SENSEX_PDC_Renko_ATR_5M",
}


def run_custom_code_signal(
    code_text: str,
    option_candles: list[dict],
    idx_bar: int,
    indicators: dict,
    params: dict | None = None,
) -> dict | None:
    if not code_text or "def evaluate_signal" not in code_text:
        return None
    ns: dict = {"__builtins__": _SAFE_BUILTINS, "math": math}
    try:
        exec(code_text, ns, ns)
    except Exception:
        return None
    fn = ns.get("evaluate_signal")
    if not callable(fn):
        return None
    sliced_candles = option_candles[: idx_bar + 1]
    sliced_ind = {
        "ema9": indicators.get("ema9", [])[: idx_bar + 1],
        "ema21": indicators.get("ema21", [])[: idx_bar + 1],
        "vwap": indicators.get("vwap", [])[: idx_bar + 1],
        "atr14": indicators.get("atr14"),
        "renko_atr_brick_size": indicators.get("renko_atr_brick_size"),
        "pdh": indicators.get("pdh"),
        "pdl": indicators.get("pdl"),
        "prev_day_open": indicators.get("prev_day_open"),
        "prev_day_close": indicators.get("prev_day_close"),
        "prev_day_red": indicators.get("prev_day_red"),
        "orb_915_high": indicators.get("orb_915_high"),
        "orb_930_high": indicators.get("orb_930_high"),
        "orb_930_idx": indicators.get("orb_930_idx", 3),
        "orb_30m_high": indicators.get("orb_30m_high"),
        "renko_bricks": [b for b in (indicators.get("renko_bricks") or []) if b["bar_idx"] <= idx_bar],
        "renko_atr_bricks": [b for b in (indicators.get("renko_atr_bricks") or []) if b["bar_idx"] <= idx_bar],
    }
    p = params or {}
    try:
        arg_count = fn.__code__.co_argcount
        if arg_count >= 4:
            spot_val = sliced_candles[-1].get("spot_close", sliced_candles[-1]["close"])
            res = fn(sliced_candles, spot_val, float(p.get("vix", 14.0)), p)
        else:
            res = fn(sliced_candles, sliced_ind, p)
    except Exception:
        return None
    if isinstance(res, dict) and str(res.get("side", "")).upper() == "BUY":
        return {
            "side": "BUY",
            "reason": str(res.get("reason") or "Custom Python signal"),
            "strength": float(res.get("strength", 1.0)),
            "option_type": res.get("option_type"),
            "entry_at": res.get("entry_at"),
            "sl_price": res.get("sl_price"),
        }
    return None


def evaluate_option_strategy(
    slug: str,
    option_candles: list[dict],
    idx_bar: int,
    indicators: dict,
    code_text: str | None = None,
    params: dict | None = None,
) -> dict | None:
    """
    Evaluates a strategy directly on the Option's 5-minute OHLC chart up to idx_bar.
    Returns {"side": "BUY", "reason": str, "strength": float} or None.
    """
    is_renko_builtin = slug in RENKO_BUILTIN_SLUGS
    if idx_bar < 0 or idx_bar >= len(option_candles):
        return None
    if not is_renko_builtin and idx_bar < 1:
        return None

    # If user edited a built-in strategy's Python source or imported a custom strategy, execute it live
    builtin_prefix = _BUILTIN_HEADERS.get(slug)
    is_custom_or_edited = slug not in _BUILTIN_HEADERS or (
        code_text is not None and builtin_prefix is not None and not code_text.lstrip().startswith(builtin_prefix)
    )
    if is_custom_or_edited and code_text and "def evaluate_signal" in code_text:
        custom_res = run_custom_code_signal(code_text, option_candles, idx_bar, indicators, params)
        if custom_res is not None or slug not in _BUILTIN_HEADERS:
            return custom_res

    cur = option_candles[idx_bar]
    prev = option_candles[idx_bar - 1] if idx_bar >= 1 else cur

    if slug == "ema_crossover_vwap":
        if idx_bar < 2:
            return None
        ema9_cur = indicators["ema9"][idx_bar]
        ema21_cur = indicators["ema21"][idx_bar]
        vwap_cur = indicators["vwap"][idx_bar]
        ema9_prev = indicators["ema9"][idx_bar - 1]
        ema21_prev = indicators["ema21"][idx_bar - 1]
        vwap_prev = indicators["vwap"][idx_bar - 1]
        cur_ok = ema9_cur > ema21_cur and cur["close"] > vwap_cur
        prev_ok = ema9_prev > ema21_prev and prev["close"] > vwap_prev
        if cur_ok and not prev_ok:
            strength = (ema9_cur - ema21_cur) + max(0.0, cur["close"] - vwap_cur)
            return {
                "side": "BUY",
                "reason": f"EMA9 ({ema9_cur:.2f}) > EMA21 ({ema21_cur:.2f}) & Close ({cur['close']:.2f}) > VWAP ({vwap_cur:.2f})",
                "strength": strength,
            }
        return None

    if slug == "prev_day_hl":
        pdh = indicators.get("pdh")
        pdl = indicators.get("pdl")
        if not pdh or not pdl or pdh <= pdl:
            return None
        sess_open = option_candles[0]["open"]
        in_range_open = pdl <= sess_open <= pdh
        # Rule 1 (PDL Reversal): Open below PDL + Close above PDL -> Enter Immediately
        if cur["open"] < pdl and cur["close"] > pdl:
            return {
                "side": "BUY",
                "reason": f"Rule 1 PDL Reversal (Close {cur['close']:.2f} > PDL {pdl:.2f})",
                "strength": cur["close"] - pdl,
            }
        # Rule 2 (PDH Breakout): Open inside PDH/PDL range + Close above PDH -> Enter Next Candle
        if in_range_open and prev["close"] > pdh and prev["open"] <= pdh:
            return {
                "side": "BUY",
                "reason": f"Rule 2 PDH Breakout Next Candle (PDH {pdh:.2f})",
                "strength": prev["close"] - pdh,
            }
        # Rule 3 (In-Range Retest): Open inside PDH/PDL range -> Pullback/Support Confirmation -> Enter
        if in_range_open and min(cur["low"], prev["low"]) <= pdl * 1.04 and cur["close"] > cur["open"] and cur["close"] > pdl:
            return {
                "side": "BUY",
                "reason": f"Rule 3 In-Range PDL Retest Support ({pdl:.2f})",
                "strength": cur["close"] - cur["open"],
            }
        return None

    if slug in ("orb_breakout", "orm_breakout_15m"):
        if "orb_915_high" in indicators:
            orb_915_high = indicators.get("orb_915_high")
        else:
            first_hhmm = str(option_candles[0].get("hhmm") or "")
            orb_915_high = option_candles[0]["high"] if first_hhmm in ("", "09:15") else None
        if idx_bar < 2 or not orb_915_high:
            return None
        before_prev = option_candles[idx_bar - 2]
        if prev["close"] > orb_915_high and (idx_bar == 2 or before_prev["close"] <= orb_915_high):
            tf_label = "15m" if slug == "orm_breakout_15m" else "5m"
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": f"{tf_label} close ({prev['close']:.2f}) > 09:15 High ({orb_915_high:.2f}) -> enter following candle",
                "strength": prev["close"] - orb_915_high,
            }
        return None

    if slug == "nifty_breakout_bot":
        orb_high = indicators.get("orb_930_high")
        orb_idx = int(indicators.get("orb_930_idx", 3))
        if orb_idx < 0 or not orb_high or idx_bar < orb_idx + 2:
            return None
        before_prev = option_candles[idx_bar - 2]
        if prev["close"] > orb_high and ((idx_bar - 1) == orb_idx + 1 or before_prev["close"] <= orb_high):
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": f"5m close ({prev['close']:.2f}) > 09:30 High ({orb_high:.2f}) -> enter following candle",
                "strength": prev["close"] - orb_high,
            }
        return None

    if slug == "orb_30m":
        orb_30m_high = indicators.get("orb_30m_high")
        if not orb_30m_high or idx_bar < 2:
            return None
        before_prev = option_candles[idx_bar - 2]
        prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
        before_hhmm = str(before_prev.get("hhmm") or str(before_prev.get("time", "")).split(" ")[-1])
        # Wait until the 1st 30m candle (09:15–09:45) has completely closed before checking 5m breakout close
        if prev_hhmm < "09:45":
            return None
        if prev["close"] > orb_30m_high and (before_hhmm < "09:45" or before_prev["close"] <= orb_30m_high):
            sl_low = round(max(0.05, float(prev["low"])), 2)
            return {
                "side": "BUY",
                "entry_at": "open",
                "sl_price": sl_low,
                "reason": f"5m close ({prev['close']:.2f}) > 30m High ({orb_30m_high:.2f}) -> enter next candle · SL Low {sl_low:.2f} · +30 TGT",
                "strength": prev["close"] - orb_30m_high,
            }
        return None

    if is_renko_builtin:
        is_atr_renko = slug in RENKO_ATR_SLUGS
        brick_sz = float(indicators.get("renko_atr_brick_size") or indicators.get("atr14") or 10.0) if is_atr_renko else 10.0
        bricks = indicators.get("renko_atr_bricks" if is_atr_renko else "renko_bricks")
        if bricks is None:
            bricks = compute_renko_bricks(option_candles[: idx_bar + 1], brick_sz)
        up_to_cur = [b for b in bricks if b["bar_idx"] <= idx_bar]
        up_to_prev = [b for b in bricks if b["bar_idx"] < idx_bar]
        allow_active_streak = bool((params or {}).get("allow_active_streak"))

        if slug in ("pdc_renko_atr_5m", "sensex_pdc_renko_atr_5m"):
            if not indicators.get("prev_day_red"):
                return None
            today_up_to_cur = [b for b in up_to_cur if b["bar_idx"] >= 0]
            today_up_to_prev = [b for b in up_to_prev if b["bar_idx"] >= 0]
            if len(today_up_to_cur) < 2 or today_up_to_cur[0]["dir"] != 1 or today_up_to_cur[1]["dir"] != 1:
                return None
            crossed = (idx_bar == 0 and len(today_up_to_cur) >= 2) or (len(today_up_to_prev) < 2 <= len(today_up_to_cur))
            active_start_ok = allow_active_streak and all(b["dir"] == 1 for b in today_up_to_cur)
            if crossed or active_start_ok:
                return {
                    "side": "BUY",
                    "reason": f"PDC Red + 1st ATR14 ({brick_sz:.2f}pt) block Green -> Buy 2nd green block ({len(today_up_to_cur)} active) @ {cur['close']:.2f}",
                    "strength": float(len(today_up_to_cur) * brick_sz),
                }
            return None

        required_green = renko_required_green_blocks(slug)
        if len(up_to_cur) < required_green:
            return None
        prev_consec = 0
        for b in reversed(up_to_prev):
            if b["dir"] == 1:
                prev_consec += 1
            else:
                break
        cur_streak: list[dict] = []
        for b in reversed(up_to_cur):
            if b["dir"] == 1:
                cur_streak.append(b)
            else:
                break
        cur_consec = len(cur_streak)
        if not any(b["bar_idx"] >= 0 for b in cur_streak):
            return None
        crossed_threshold = prev_consec < required_green <= cur_consec
        active_streak_ok = allow_active_streak and cur_consec >= required_green
        if crossed_threshold or active_streak_ok:
            if slug == "renko_atr_5m":
                reason_str = f"3 continuous ATR14 ({brick_sz:.2f}pt) Green Renko blocks -> 4th green block entry ({cur_consec} active) @ {cur['close']:.2f}"
            elif slug == "sensex_renko_5_10_block_size":
                reason_str = f"5 continuous 10pt Green Renko blocks -> 6th green block entry ({cur_consec} active) @ {cur['close']:.2f}"
            elif slug == "renko_3_10_block_size":
                reason_str = f"3 continuous 10pt Green Renko blocks -> 4th green block entry ({cur_consec} active) @ {cur['close']:.2f}"
            elif slug == "renko_2_10_block_size":
                reason_str = f"2 continuous 10pt Green Renko blocks -> 3rd green block entry ({cur_consec} active) @ {cur['close']:.2f}"
            else:
                entry_lbl = "2nd" if required_green == 2 else "4th"
                reason_str = f"{required_green} continuous 10pt Green Renko blocks ({cur_consec} active) -> Buy {entry_lbl} block @ {cur['close']:.2f}"
            return {
                "side": "BUY",
                "reason": reason_str,
                "strength": float(cur_consec * brick_sz),
            }
        return None

    # Custom uploaded .py fallback when no evaluate_signal defined
    if idx_bar >= 4:
        recent_hi = max(c["high"] for c in option_candles[idx_bar - 3 : idx_bar])
        if cur["close"] > recent_hi and cur["close"] > cur["open"]:
            return {
                "side": "BUY",
                "reason": f"Option 3-bar breakout ({cur['close']:.2f} > {recent_hi:.2f})",
                "strength": cur["close"] - recent_hi,
            }
    return None


def _is_candle_closed(candle: dict, bar_mins: int, now_dt: datetime) -> bool:
    open_ts = candle.get("ts")
    if not open_ts:
        date_s = str(candle.get("date") or now_dt.strftime("%Y-%m-%d"))
        hhmm_s = str(candle.get("hhmm") or "09:15")
        try:
            open_dt = datetime.strptime(f"{date_s} {hhmm_s}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            open_ts = open_dt.timestamp()
        except Exception:
            return False
    return now_dt.timestamp() >= (float(open_ts) + (bar_mins * 60))


def scan_live_option_signals(
    slug: str,
    index_symbol: str,
    apply_on: str = "BOTH",
    ntz_start: str = "11:00",
    ntz_end: str = "13:00",
    force_execute: bool = False,
    code_text: str | None = None,
    params: dict | None = None,
    timeframe: str = "5m",
    strike_mode: str = "ITM1_915",
    now_dt: datetime | None = None,
) -> dict:
    """
    Evaluates Both ITM1/2/3 CE and PE (selected from 09:15 or 09:30 anchor close) on their 5m or 15m option charts.
    During live market hours, enforces today's session date and strictly completed candles before triggering.
    """
    cur_now = now_dt or datetime.now(IST)
    today_ist = cur_now.strftime("%Y-%m-%d")
    market_open_now, _ = is_indian_market_open(cur_now)

    idx = index_symbol.upper() if index_symbol.upper() in ("NIFTY", "SENSEX") else "NIFTY"
    safe_tf = timeframe if timeframe in ("5m", "15m", "1h") else "5m"
    bar_mins = 15 if safe_tf == "15m" else (60 if safe_tf == "1h" else 5)
    itm_depth, anchor = parse_strike_mode(strike_mode, slug)
    sides = ["CE", "PE"] if apply_on.upper() == "BOTH" else [apply_on.upper()]
    charts = {
        opt: get_option_ohlc_candles(idx, None, opt, interval=safe_tf, range_str="1d", anchor_hhmm=anchor, itm_depth=itm_depth)
        for opt in sides
    }
    ref_chart = charts[sides[0]]
    candles_ref = ref_chart["candles"]
    last_hhmm = cur_now.strftime("%H:%M") if market_open_now else (candles_ref[-1]["hhmm"] if candles_ref else cur_now.strftime("%H:%M"))

    if (not force_execute) and market_open_now and ref_chart.get("session_date") != today_ist:
        return {
            "triggered": False,
            "chosen": None,
            "spot": ref_chart["spot"],
            "spot_915_close": ref_chart["spot_915_close"],
            "spot_anchor_close": ref_chart.get("spot_anchor_close", ref_chart["spot_915_close"]),
            "anchor_hhmm": anchor,
            "itm_depth": itm_depth,
            "itm1_ce": ref_chart["itm1_ce"],
            "itm1_pe": ref_chart["itm1_pe"],
            "selected_ce": ref_chart.get("selected_ce", ref_chart["itm1_ce"]),
            "selected_pe": ref_chart.get("selected_pe", ref_chart["itm1_pe"]),
            "last_hhmm": last_hhmm,
            "in_ntz": is_in_no_trade_zone(last_hhmm, ntz_start, ntz_end),
        }

    is_next_candle_orb = slug in ("orb_breakout", "orm_breakout_15m", "nifty_breakout_bot", "orb_30m") or bool(
        code_text and "entry_at" in code_text and "open" in code_text
    )
    is_renko = slug in RENKO_BUILTIN_SLUGS
    candidates = []
    for opt, ch in charts.items():
        c_list = ch["candles"]
        if (not force_execute) and market_open_now:
            if ch.get("session_date") != today_ist:
                continue
            if ch.get("broker_opt_unavailable"):
                continue
            if ch.get("stale_fallback"):
                continue
            closed_bars = [c for c in c_list if _is_candle_closed(c, bar_mins, cur_now)]
            if is_renko:
                if not closed_bars:
                    continue
                base_bars = closed_bars
                eval_bars = closed_bars
            else:
                if len(closed_bars) < 2:
                    continue
                base_bars = closed_bars
                if is_next_candle_orb:
                    forming = [c for c in c_list if not _is_candle_closed(c, bar_mins, cur_now)]
                    if forming:
                        eval_bars = closed_bars + [forming[0]]
                    else:
                        last_closed = closed_bars[-1]
                        last_open_ts = float(last_closed.get("ts") or cur_now.timestamp())
                        next_open_dt = datetime.fromtimestamp(last_open_ts + (bar_mins * 60), tz=IST)
                        eval_bars = closed_bars + [
                            {
                                "ts": int(next_open_dt.timestamp()),
                                "hhmm": next_open_dt.strftime("%H:%M"),
                                "date": next_open_dt.strftime("%Y-%m-%d"),
                                "open": last_closed["close"],
                                "high": last_closed["close"],
                                "low": last_closed["close"],
                                "close": last_closed["close"],
                                "volume": 0,
                            }
                        ]
                else:
                    eval_bars = closed_bars
        else:
            min_bars = 1 if is_renko else 2
            if len(c_list) < min_bars:
                continue
            base_bars = c_list
            eval_bars = c_list

        prev_bars = ch.get("prev_candles") or []
        inds = compute_option_indicators(base_bars, prev_bars)
        ch_ind = ch.get("indicators") or {}
        if ch_ind.get("pdh") is not None:
            inds["pdh"] = ch_ind.get("pdh")
        if ch_ind.get("pdl") is not None:
            inds["pdl"] = ch_ind.get("pdl")
        if ch_ind.get("atr14") is not None:
            inds["atr14"] = ch_ind["atr14"]
        if ch_ind.get("renko_atr_brick_size") is not None:
            atr_brick = float(ch_ind["renko_atr_brick_size"])
            inds["renko_atr_brick_size"] = atr_brick
            inds["renko_atr_bricks"] = compute_renko_bricks(eval_bars, atr_brick, prev_candles=prev_bars)
        if "prev_day_red" in ch_ind:
            inds["prev_day_open"] = ch_ind.get("prev_day_open")
            inds["prev_day_close"] = ch_ind.get("prev_day_close")
            inds["prev_day_red"] = bool(ch_ind.get("prev_day_red"))
        if slug == "nifty_breakout_bot":
            inds["orb_930_idx"] = -1
            inds["orb_930_high"] = None
            for j, bar_j in enumerate(base_bars):
                if bar_j.get("hhmm") == "09:30":
                    inds["orb_930_idx"] = j
                    inds["orb_930_high"] = round(bar_j["high"], 2)
                    break
            if inds["orb_930_idx"] < 0 and (force_execute or not market_open_now) and len(base_bars) >= 4:
                inds["orb_930_idx"] = 3
                inds["orb_930_high"] = round(base_bars[3]["high"], 2)

        sig = evaluate_option_strategy(
            slug,
            eval_bars,
            len(eval_bars) - 1,
            inds,
            code_text=code_text,
            params={**(params or {}), "vix": ref_chart["vix"]},
        )
        if sig:
            sig_opt = sig.get("option_type")
            if sig_opt and str(sig_opt).upper() != opt:
                continue
            candidates.append(
                {
                    "option_type": opt,
                    "strike": ch["strike"],
                    "contract_symbol": ch["contract_symbol"],
                    "reason": sig["reason"],
                    "strength": sig["strength"],
                    "ltp": eval_bars[-1]["close"],
                    "sl_price": sig.get("sl_price"),
                }
            )

    if candidates:
        candidates.sort(key=lambda x: x["strength"], reverse=True)
        chosen = candidates[0]
        return {
            "triggered": True,
            "chosen": chosen,
            "spot": ref_chart["spot"],
            "spot_915_close": ref_chart["spot_915_close"],
            "spot_anchor_close": ref_chart.get("spot_anchor_close", ref_chart["spot_915_close"]),
            "anchor_hhmm": anchor,
            "itm_depth": itm_depth,
            "itm1_ce": ref_chart["itm1_ce"],
            "itm1_pe": ref_chart["itm1_pe"],
            "selected_ce": ref_chart.get("selected_ce", ref_chart["itm1_ce"]),
            "selected_pe": ref_chart.get("selected_pe", ref_chart["itm1_pe"]),
            "last_hhmm": last_hhmm,
            "in_ntz": is_in_no_trade_zone(last_hhmm, ntz_start, ntz_end),
        }

    if force_execute:
        best = None
        for opt, ch in charts.items():
            c_list = ch["candles"]
            last_c = c_list[-1] if c_list else None
            momentum = ((last_c["close"] - last_c["open"]) / max(1.0, last_c["open"])) if last_c else 0.0
            if best is None or momentum > best["strength"]:
                best = {
                    "option_type": opt,
                    "strike": ch["strike"],
                    "contract_symbol": ch["contract_symbol"],
                    "reason": f"Paper validation entry on ITM{itm_depth} {opt} ({anchor} spot {ref_chart.get('spot_anchor_close', ref_chart['spot_915_close']):.2f})",
                    "strength": momentum,
                    "ltp": last_c["close"] if last_c else ref_chart["spot"],
                }
        return {
            "triggered": True,
            "chosen": best,
            "spot": ref_chart["spot"],
            "spot_915_close": ref_chart["spot_915_close"],
            "spot_anchor_close": ref_chart.get("spot_anchor_close", ref_chart["spot_915_close"]),
            "anchor_hhmm": anchor,
            "itm_depth": itm_depth,
            "itm1_ce": ref_chart["itm1_ce"],
            "itm1_pe": ref_chart["itm1_pe"],
            "selected_ce": ref_chart.get("selected_ce", ref_chart["itm1_ce"]),
            "selected_pe": ref_chart.get("selected_pe", ref_chart["itm1_pe"]),
            "last_hhmm": last_hhmm,
            "in_ntz": is_in_no_trade_zone(last_hhmm, ntz_start, ntz_end),
        }

    return {
        "triggered": False,
        "chosen": None,
        "spot": ref_chart["spot"],
        "spot_915_close": ref_chart["spot_915_close"],
        "spot_anchor_close": ref_chart.get("spot_anchor_close", ref_chart["spot_915_close"]),
        "anchor_hhmm": anchor,
        "itm_depth": itm_depth,
        "itm1_ce": ref_chart["itm1_ce"],
        "itm1_pe": ref_chart["itm1_pe"],
        "selected_ce": ref_chart.get("selected_ce", ref_chart["itm1_ce"]),
        "selected_pe": ref_chart.get("selected_pe", ref_chart["itm1_pe"]),
        "last_hhmm": last_hhmm,
        "in_ntz": is_in_no_trade_zone(last_hhmm, ntz_start, ntz_end),
    }


def can_open_strategy_trade_today(
    today_trades: list[dict],
    max_trades_per_day: int = 2,
) -> tuple[bool, str]:
    """
    Universal Per-Day Trading Rule (all existing & future strategies):
    - Maximum of 2 trades per day.
    - Never open another trade while one is already OPEN.
    - If Trade #1 hits TARGET, stop trading for the day (no 2nd trade).
    - If Trade #1 hits SL, allow Trade #2 when a valid strategy setup occurs.
    - After Trade #2 closes (TARGET, SL, or TIME), stop trading for the day.
    """
    effective_max = min(2, max(1, int(max_trades_per_day or 2)))
    if any(str(t.get("status") or "").upper() == "OPEN" for t in today_trades):
        return False, "Active trade already open for this strategy"
    if len(today_trades) >= effective_max:
        return False, f"Daily rule complete ({len(today_trades)}/{effective_max} trades today) · Stopped for the day"
    if len(today_trades) == 1:
        first = today_trades[0]
        reason = str(first.get("exit_reason") or first.get("reason") or "").upper()
        if reason == "TARGET":
            return False, "1st trade hit Target · Done for the day (no 2nd trade)"
        if reason == "SL":
            return True, "1st trade hit Stop-Loss · 2nd trade allowed on valid setup"
        if reason in ("KILL", "TIME_1510", "EOD"):
            return False, f"1st trade exited ({reason}) · Stopped for the day"
        pnl = float(first.get("realized_pnl") if first.get("realized_pnl") is not None else first.get("pnl", 0.0))
        if pnl > 0:
            return False, "1st trade closed in profit · Done for the day (no 2nd trade)"
        return True, "1st trade closed at loss · 2nd trade eligible on valid setup"
    return True, "Ready for 1st trade of the day"


def run_backtest(
    strategy_slug: str,
    index_symbol: str,
    period: str = "1M",
    target_pts: float = 20.0,
    sl_pts: float = 10.0,
    lots: int = 2,
    slippage_pts: float = 0.5,
    brokerage_per_order: float = 20.0,
    max_trades_per_day: int = 2,
    no_trade_start: str = "11:00",
    no_trade_end: str = "13:00",
    force_exit_time: str = "15:10",
    max_daily_loss: float = 2600.0,
    apply_on: str = "BOTH",
    code_text: str | None = None,
    timeframe: str = "5m",
    strike_mode: str = "ITM1_915",
) -> dict:
    """
    Runs a deterministic 5m or 15m option-chart backtest over REAL historical NSE/BSE & India VIX candles.
    Evaluates BOTH ITM1 CE and ITM1 PE (selected from 09:15 or 09:30 anchor candle close) with points-based
    Target/SL, 15:10 force exit, No-Trade Zone, max 2 trades/day rule, and ₹2,600 hard daily loss cap.
    """
    idx = index_symbol.upper()
    if idx not in ("NIFTY", "SENSEX"):
        idx = "NIFTY"
    cfg = INDEX_CONFIG[idx]
    qty = max(1, lots) * cfg["lot_size"]
    intraday_tf = "15m" if timeframe == "15m" else "5m"
    itm_depth, anchor = parse_strike_mode(strike_mode, strategy_slug)

    period_map = {
        "1M": ("1mo", intraday_tf),
        "3M": ("60d", intraday_tf),
        "6M": ("6mo", "1h"),
        "1Y": ("1y", "1d"),
    }
    range_str, interval = period_map.get(period.upper(), ("1mo", intraday_tf))
    spot_hist = None
    vix_hist = None
    ao_client = _get_connected_angelone_client()
    if ao_client is not None:
        try:
            spot_exch, spot_tok = ANGELONE_INDEX_TOKENS[idx]
            ao_spot = fetch_angelone_candles(ao_client, spot_exch, spot_tok, interval=interval, range_str=range_str, ttl_seconds=60)
            if len(ao_spot.get("candles") or []) >= 5:
                spot_hist = ao_spot
                try:
                    vix_hist = fetch_angelone_candles(ao_client, "NSE", "99926017", interval="1d", range_str=range_str, ttl_seconds=60)
                except Exception:
                    vix_hist = {"price": 14.5, "candles": []}
        except Exception:
            spot_hist = None

    if spot_hist is None:
        spot_hist = fetch_yahoo_chart(cfg["yahoo"], interval=interval, range_str=range_str, ttl_seconds=60)
        vix_hist = fetch_yahoo_chart("^INDIAVIX", interval="1d", range_str=range_str, ttl_seconds=60)
    vix_by_date = {c["date"]: c["close"] for c in (vix_hist or {}).get("candles", [])}
    default_vix = (vix_hist or {}).get("price") or 14.5

    candles = spot_hist["candles"]
    sessions: dict[str, list[dict]] = {}
    for c in candles:
        sessions.setdefault(c["date"], []).append(c)
    session_dates = sorted(sessions.keys())

    trades = []
    equity_curve = []
    monthly_map: dict[str, float] = {}
    cumulative_net = 0.0
    peak_equity = 0.0
    max_drawdown = 0.0
    total_gross = 0.0
    total_charges = 0.0

    sides = ["CE", "PE"] if apply_on.upper() == "BOTH" else [apply_on.upper()]
    last_replay_meta = None

    if interval == "1d":
        for i in range(1, len(candles) - 1):
            c_cur = candles[i]
            c_next = candles[i + 1]
            vix_val = vix_by_date.get(c_cur["date"], default_vix)
            iv = max(0.09, vix_val / 100.0)
            itm1 = select_itm_strikes(c_cur["close"], idx, depth=itm_depth)
            opt_type = "CE" if c_cur["close"] >= c_cur["open"] else "PE"
            strike = itm1[opt_type]
            entry_opt = round(black_scholes(c_cur["close"], strike, 4.0 / 365.0, 0.065, iv, opt_type)["price"] + slippage_pts, 2)
            tgt_pts_1d = target_pts if target_pts > 0 else 20.0
            sl_pts_1d = sl_pts if sl_pts > 0 else 15.0
            tgt_price = round(entry_opt + tgt_pts_1d, 2)
            sl_price = round(max(0.05, entry_opt - sl_pts_1d), 2)

            high_spot = c_next["high"] if opt_type == "CE" else c_next["low"]
            low_spot = c_next["low"] if opt_type == "CE" else c_next["high"]
            hi_opt = black_scholes(high_spot, strike, 3.0 / 365.0, 0.065, iv, opt_type)["price"]
            lo_opt = black_scholes(low_spot, strike, 3.0 / 365.0, 0.065, iv, opt_type)["price"]
            cl_opt = black_scholes(c_next["close"], strike, 3.0 / 365.0, 0.065, iv, opt_type)["price"]

            if lo_opt <= sl_price:
                exit_opt = sl_price
                reason = "SL"
            elif hi_opt >= tgt_price:
                exit_opt = tgt_price
                reason = "TARGET"
            else:
                exit_opt = max(0.05, round(cl_opt - slippage_pts, 2))
                reason = "TIME"

            gross = round((exit_opt - entry_opt) * qty, 2)
            chg = calculate_charges(entry_opt, exit_opt, qty, brokerage_per_order)["total"]
            net = round(gross - chg, 2)
            cumulative_net = round(cumulative_net + net, 2)
            total_gross += gross
            total_charges += chg
            peak_equity = max(peak_equity, cumulative_net)
            dd = round(cumulative_net - peak_equity, 2)
            max_drawdown = min(max_drawdown, dd)

            month_key = c_cur["date"][:7]
            monthly_map[month_key] = round(monthly_map.get(month_key, 0.0) + net, 2)
            equity_curve.append({"date": c_cur["date"], "equity": cumulative_net, "drawdown": dd})
            trades.append(
                {
                    "id": len(trades) + 1,
                    "date": c_cur["date"],
                    "contract": format_contract_symbol(idx, strike, opt_type),
                    "entry": entry_opt,
                    "entry_time": "09:20",
                    "target": tgt_price,
                    "sl": sl_price,
                    "exit": round(exit_opt, 2),
                    "exit_time": force_exit_time,
                    "qty": qty,
                    "reason": reason,
                    "gross_pnl": gross,
                    "charges": chg,
                    "pnl": net,
                }
            )
    else:
        bar_mins = 15 if interval == "15m" else (60 if interval == "1h" else 5)
        for s_idx, sess_date in enumerate(session_dates):
            sess_candles = sessions[sess_date]
            if len(sess_candles) < 4:
                continue
            prev_spot_candles = sessions[session_dates[s_idx - 1]] if s_idx > 0 else []
            vix_val = vix_by_date.get(sess_date, default_vix)
            iv = max(0.09, vix_val / 100.0)
            spot_anchor = extract_anchor_spot(sess_candles, sess_candles[0]["close"], anchor)
            itm1 = select_itm_strikes(spot_anchor, idx, depth=itm_depth)

            opt_series: dict[str, list[dict]] = {}
            opt_inds: dict[str, dict] = {}
            for opt_type in sides:
                strike = itm1[opt_type]
                cur_opt = _spot_to_option_candles(sess_candles, strike, opt_type, iv, 3.0 / 365.0, bar_minutes=bar_mins)
                prev_opt = (
                    _spot_to_option_candles(prev_spot_candles, strike, opt_type, iv, 4.0 / 365.0, bar_minutes=bar_mins)
                    if prev_spot_candles
                    else []
                )
                opt_series[opt_type] = cur_opt
                opt_inds[opt_type] = compute_option_indicators(cur_opt, prev_opt)

            daily_pnl = 0.0
            day_trades: list[dict] = []
            open_trade: dict | None = None
            effective_max_trades = min(2, max(1, int(max_trades_per_day or 2)))

            def _record_exit(trade_obj: dict, exit_px: float, reason_code: str, hhmm_str: str) -> None:
                nonlocal daily_pnl, cumulative_net, total_gross, total_charges, peak_equity, max_drawdown, last_replay_meta
                o_t = trade_obj["option_type"]
                gross_v = round((exit_px - trade_obj["entry"]) * qty, 2)
                chg_v = calculate_charges(trade_obj["entry"], exit_px, qty, brokerage_per_order)["total"]
                net_v = round(gross_v - chg_v, 2)
                daily_pnl += net_v
                cumulative_net = round(cumulative_net + net_v, 2)
                total_gross += gross_v
                total_charges += chg_v
                peak_equity = max(peak_equity, cumulative_net)
                dd_v = round(cumulative_net - peak_equity, 2)
                max_drawdown = min(max_drawdown, dd_v)

                month_k = sess_date[:7]
                monthly_map[month_k] = round(monthly_map.get(month_k, 0.0) + net_v, 2)
                equity_curve.append({"date": sess_date, "equity": cumulative_net, "drawdown": dd_v})
                trades.append(
                    {
                        "id": len(trades) + 1,
                        "date": sess_date,
                        "contract": trade_obj["contract"],
                        "entry": trade_obj["entry"],
                        "entry_time": trade_obj["entry_time"],
                        "target": trade_obj["target"],
                        "sl": trade_obj["sl"],
                        "exit": round(exit_px, 2),
                        "exit_time": hhmm_str,
                        "qty": qty,
                        "reason": reason_code,
                        "gross_pnl": gross_v,
                        "charges": chg_v,
                        "pnl": net_v,
                    }
                )
                day_trades.append({"status": "CLOSED", "exit_reason": reason_code, "pnl": net_v})
                last_replay_meta = {
                    "date": sess_date,
                    "candles": opt_series[o_t],
                    "contract": trade_obj["contract"],
                    "indicators": {
                        "pdh": opt_inds[o_t]["pdh"],
                        "pdl": opt_inds[o_t]["pdl"],
                        "orb_915_high": opt_inds[o_t]["orb_915_high"],
                        "orb_930_high": opt_inds[o_t]["orb_930_high"],
                        "orb_30m_high": opt_inds[o_t]["orb_30m_high"],
                    },
                }

            is_renko_bt = strategy_slug in RENKO_BUILTIN_SLUGS
            start_bar = 0 if is_renko_bt else 1
            for bar_idx in range(start_bar, len(sess_candles)):
                hhmm = sess_candles[bar_idx]["time"].split(" ")[-1]

                # Manage open trade first (with gap & max-daily-loss forced exit protection)
                if open_trade is not None:
                    o_type = open_trade["option_type"]
                    bar = opt_series[o_type][bar_idx]
                    exit_opt = None
                    reason = ""
                    remaining_budget = abs(max_daily_loss) + daily_pnl
                    cap_price = round(max(0.05, open_trade["entry"] - (remaining_budget / max(1, qty))), 2)

                    if strategy_slug in RENKO_BUILTIN_SLUGS:
                        brick_key = "renko_atr_bricks" if strategy_slug in RENKO_ATR_SLUGS else "renko_bricks"
                        bar_bricks = [b for b in (opt_inds[o_type].get(brick_key) or []) if b["bar_idx"] == bar_idx]
                        red_closed = [b for b in bar_bricks if b["dir"] == -1]
                        if bar["open"] <= cap_price:
                            exit_opt = max(0.05, round(bar["open"] - slippage_pts, 2))
                            reason = "MAX_LOSS_CAP"
                        elif bar["low"] <= cap_price:
                            exit_opt = cap_price
                            reason = "MAX_LOSS_CAP"
                        elif red_closed:
                            exit_opt = max(0.05, round(bar["close"] - slippage_pts, 2))
                            reason = "TARGET" if exit_opt > open_trade["entry"] else "SL"
                        elif hhmm >= force_exit_time or bar_idx == len(sess_candles) - 1:
                            exit_opt = max(0.05, round(bar["close"] - slippage_pts, 2))
                            reason = "TIME_1510" if hhmm >= force_exit_time else "EOD"
                    else:
                        if bar["open"] <= open_trade["sl"]:
                            exit_opt = max(0.05, round(bar["open"] - slippage_pts, 2))
                            reason = "MAX_LOSS_CAP" if (daily_pnl + (exit_opt - open_trade["entry"]) * qty) <= -abs(max_daily_loss) else "SL"
                        elif bar["low"] <= cap_price and cap_price > open_trade["sl"]:
                            exit_opt = cap_price
                            reason = "MAX_LOSS_CAP"
                        elif bar["low"] <= open_trade["sl"]:
                            exit_opt = open_trade["sl"]
                            reason = "SL"
                        elif bar["high"] >= open_trade["target"]:
                            exit_opt = open_trade["target"]
                            reason = "TARGET"
                        elif hhmm >= force_exit_time or bar_idx == len(sess_candles) - 1:
                            exit_opt = max(0.05, round(bar["close"] - slippage_pts, 2))
                            reason = "TIME_1510" if hhmm >= force_exit_time else "EOD"

                    if exit_opt is not None:
                        _record_exit(open_trade, exit_opt, reason, hhmm)
                        open_trade = None
                        if reason == "MAX_LOSS_CAP" or daily_pnl <= -abs(max_daily_loss):
                            break
                    continue

                # Flat: check universal per-day rule (max 2 trades, stop after 1st Target or 2nd trade)
                allowed_today, _ = can_open_strategy_trade_today(day_trades, effective_max_trades)
                if not allowed_today:
                    break
                if daily_pnl <= -abs(max_daily_loss):
                    break
                if hhmm >= force_exit_time or bar_idx >= len(sess_candles) - 1:
                    continue
                if interval in ("5m", "15m") and is_in_no_trade_zone(hhmm, no_trade_start, no_trade_end):
                    continue

                # Evaluate Both CE & PE option charts
                triggered = []
                for opt_type in sides:
                    sig = evaluate_option_strategy(
                        strategy_slug,
                        opt_series[opt_type],
                        bar_idx,
                        opt_inds[opt_type],
                        code_text=code_text,
                        params={"target_pts": target_pts, "sl_pts": sl_pts, "lots": lots, "vix": vix_val},
                    )
                    if sig:
                        triggered.append((opt_type, sig))

                if triggered:
                    triggered.sort(key=lambda item: item[1]["strength"], reverse=True)
                    chosen_type, chosen_sig = triggered[0]
                    entry_bar = opt_series[chosen_type][bar_idx]
                    base_px = entry_bar["open"] if chosen_sig.get("entry_at") == "open" else entry_bar["close"]
                    entry_opt = round(base_px + slippage_pts, 2)
                    is_renko_dynamic = strategy_slug in RENKO_BUILTIN_SLUGS or (target_pts <= 0 and sl_pts <= 0)
                    tgt_price = 0.0 if is_renko_dynamic else round(entry_opt + target_pts, 2)
                    if is_renko_dynamic:
                        sl_price = 0.0
                    elif chosen_sig.get("sl_price") is not None and float(chosen_sig.get("sl_price") or 0.0) > 0:
                        sl_price = round(max(0.05, float(chosen_sig["sl_price"])), 2)
                    elif sl_pts > 0:
                        sl_price = round(max(0.05, entry_opt - sl_pts), 2)
                    else:
                        sl_price = round(max(0.05, entry_opt * 0.85), 2)
                    open_trade = {
                        "option_type": chosen_type,
                        "contract": format_contract_symbol(idx, itm1[chosen_type], chosen_type),
                        "entry": entry_opt,
                        "entry_time": hhmm,
                        "target": tgt_price,
                        "sl": sl_price,
                    }
                    # If entered at candle open, evaluate intra-bar SL / Max-Loss / Target on this bar
                    if chosen_sig.get("entry_at") == "open" and not is_renko_dynamic:
                        rem_budget = abs(max_daily_loss) + daily_pnl
                        cap_px = round(max(0.05, entry_opt - (rem_budget / max(1, qty))), 2)
                        if entry_bar["low"] <= cap_px and cap_px > sl_price:
                            _record_exit(open_trade, cap_px, "MAX_LOSS_CAP", hhmm)
                            open_trade = None
                            break
                        if entry_bar["low"] <= sl_price:
                            _record_exit(open_trade, sl_price, "SL", hhmm)
                            open_trade = None
                        elif entry_bar["high"] >= tgt_price:
                            _record_exit(open_trade, tgt_price, "TARGET", hhmm)
                            open_trade = None

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    win_rate = round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0
    gross_wins = sum(t["pnl"] for t in wins)
    gross_losses = abs(sum(t["pnl"] for t in losses))
    profit_factor = round(gross_wins / gross_losses, 2) if gross_losses > 0 else (round(gross_wins, 2) if gross_wins > 0 else 0.0)

    if len(trades) > 1:
        pnls = [t["pnl"] for t in trades]
        mean_p = sum(pnls) / len(pnls)
        var_p = sum((p - mean_p) ** 2 for p in pnls) / (len(pnls) - 1)
        std_p = math.sqrt(var_p)
        sharpe = round((mean_p / std_p) * math.sqrt(len(pnls)), 2) if std_p > 0 else 0.0
    else:
        sharpe = 0.0

    best_trade = round(max((t["pnl"] for t in trades), default=0.0), 2)
    worst_trade = round(min((t["pnl"] for t in trades), default=0.0), 2)

    if last_replay_meta:
        replay_date = last_replay_meta["date"]
        replay_candles = last_replay_meta["candles"]
        replay_contract = last_replay_meta["contract"]
        replay_indicators = last_replay_meta["indicators"]
    else:
        replay_opt = get_option_ohlc_candles(idx, None, "CE", interval=intraday_tf, range_str="1d", anchor_hhmm=anchor, itm_depth=itm_depth)
        replay_date = replay_opt["candles"][-1]["date"] if replay_opt["candles"] else ""
        replay_candles = replay_opt["candles"]
        replay_contract = replay_opt["contract_symbol"]
        replay_indicators = replay_opt["indicators"]

    return {
        "strategy_slug": strategy_slug,
        "index_symbol": idx,
        "timeframe": intraday_tf,
        "strike_mode": format_strike_mode(itm_depth, anchor),
        "itm_depth": itm_depth,
        "period": period.upper(),
        "target_pts": target_pts,
        "sl_pts": sl_pts,
        "net_pnl": round(cumulative_net, 2),
        "gross_pnl": round(total_gross, 2),
        "total_charges": round(total_charges, 2),
        "win_rate": win_rate,
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "sessions_count": len(sessions),
        "profit_factor": profit_factor,
        "sharpe": sharpe,
        "max_drawdown": round(max_drawdown, 2),
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "equity_curve": equity_curve,
        "monthly_returns": [{"month": k, "pnl": v} for k, v in sorted(monthly_map.items())],
        "trades": trades[-50:][::-1],
        "replay_date": replay_date,
        "replay_candles": replay_candles,
        "replay_contract": replay_contract,
        "replay_indicators": replay_indicators,
    }
