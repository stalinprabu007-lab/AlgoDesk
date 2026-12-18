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
_LAST_GOOD_AO_SNAP: dict[str, tuple[float, dict]] = {}
_LAST_GOOD_AO_CANDLES: dict[str, dict] = {}
_LAST_GOOD_YAHOO: dict[str, dict] = {}
_LAST_GOOD_OPT_SESSIONS: dict[tuple[str, int, str, str, str], tuple[dict[str, list[dict]], list[str]]] = {}
_FETCH_LOCKS_GUARD = threading.Lock()
_FETCH_LOCKS: dict[str, threading.Lock] = {}
_AO_HIST_LOCK = threading.Lock()
_AO_LAST_HIST_CALL_TS: float = 0.0
_AO_HIST_MIN_GAP_SEC: float = 0.45
_AO_GLOBAL_RL_UNTIL: float = 0.0


def _get_fetch_lock(cache_key: str) -> threading.Lock:
    with _FETCH_LOCKS_GUARD:
        lock = _FETCH_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _FETCH_LOCKS[cache_key] = lock
        return lock


def _interval_to_minutes(interval: str) -> int:
    norm = str(interval or "5m").strip().lower()
    if norm == "1m":
        return 1
    if norm == "2m":
        return 2
    if norm == "3m":
        return 3
    if norm == "15m":
        return 15
    if norm == "1h":
        return 60
    return 5


def _intraday_bar_bucket(dt_ist: datetime, interval: str) -> int:
    bar_mins = _interval_to_minutes(interval)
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
    if interval in ("1m", "2m", "3m", "5m", "15m", "1h") and range_str in ("1d", "5d"):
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


def _get_live_stream_spot_vix(index_symbol: str) -> tuple[float, float] | None:
    import sys

    lf = sys.modules.get("live_feed") or sys.modules.get("backend.live_feed")
    if lf is None:
        return None
    stream = getattr(lf, "live_stream", None)
    if stream is None:
        return None
    try:
        snap = getattr(stream, "_snapshot", None)
        snap_ts = float(getattr(stream, "_snapshot_ts", 0.0) or 0.0)
        ws_conn = bool(getattr(stream, "_ws_connected", False))
        if not snap or (not ws_conn and (time.time() - snap_ts) > 20.0):
            return None
        ds = str(snap.get("data_source") or "")
        fm = str(snap.get("feed_mode") or "")
        if "AngelOne" not in ds and fm != "SmartWebSocketV2":
            return None
        tickers = snap.get("tickers") or {}
        px = float((tickers.get(index_symbol.upper()) or {}).get("price") or 0.0)
        vix = float((tickers.get("INDIAVIX") or {}).get("price") or 14.5)
        if px > 0:
            return round(px, 2), round(vix, 2)
    except Exception:
        return None
    return None


def _get_connected_angelone_client(
    *,
    respect_snap_cooldown: bool = False,
    user_id: int | None = None,
) -> _brokers.AngelOneClient | None:
    try:
        conn = _db.get_conn()
        try:
            row = None
            if user_id is not None:
                row = conn.execute(
                    "SELECT api_key, access_token, last_verified_at FROM broker_connections WHERE user_id = ? AND broker_code = 'angelone' AND status = 'CONNECTED' AND access_token != '' LIMIT 1",
                    (int(user_id),),
                ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT api_key, access_token, last_verified_at FROM broker_connections WHERE broker_code = 'angelone' AND status = 'CONNECTED' AND access_token != '' ORDER BY (last_verified_at != '') DESC, last_verified_at DESC, is_primary DESC, id DESC LIMIT 1"
                ).fetchone()
        finally:
            conn.close()
        dec = _db.decrypt_broker_row(row)
        if not dec:
            return None
        api_key = str(dec.get("api_key") or "").strip()
        access_token = str(dec.get("access_token") or "").strip()
        if not api_key or not access_token or api_key.startswith("enc:") or access_token.startswith("enc:"):
            return None
        if respect_snap_cooldown:
            tok_key = f"{api_key}:{access_token[:16]}"
            if (time.time() - _AO_FAIL_COOLDOWN.get(tok_key, 0.0)) < 5.0:
                return None
        return _brokers.AngelOneClient(api_key, access_token)
    except Exception:
        return None


def _mark_angelone_cooldown(client: _brokers.AngelOneClient) -> None:
    tok_key = f"{client.api_key}:{client.jwt_token[:16]}"
    _AO_FAIL_COOLDOWN[tok_key] = time.time()


def parse_angelone_candles(raw_candles: list, interval: str = "5m", range_str: str = "1d") -> list[dict]:
    is_intraday_bar = interval in ("3m", "5m", "15m", "1h") and range_str in ("1d", "5d", "1mo", "60d", "90d", "6mo", "1y")
    bar_mins = _interval_to_minutes(interval)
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


def _merge_ao_candles_with_ws(
    base_candles: list[dict],
    ws_candles: list[dict],
    ws_since_ts: float,
) -> list[dict]:
    by_ts: dict[int, dict] = {}
    for c in base_candles or []:
        c_copy = dict(c)
        by_ts[int(c_copy["ts"])] = c_copy
    for wc in ws_candles or []:
        ts_k = int(wc["ts"])
        existing = by_ts.get(ts_k)
        if existing is None:
            by_ts[ts_k] = dict(wc)
        elif float(ts_k) >= float(ws_since_ts) - 60.0:
            existing["high"] = round(max(float(existing["high"]), float(wc["high"])), 2)
            existing["low"] = round(min(float(existing["low"]), float(wc["low"])), 2)
            existing["close"] = float(wc["close"])
            existing["volume"] = max(int(existing.get("volume") or 0), int(wc.get("volume") or 0))
    return [by_ts[k] for k in sorted(by_ts.keys())]


def _get_live_ws_bars(
    exchange: str,
    symbol_token: str,
    interval: str,
    range_str: str,
    today_str: str,
) -> tuple[list[dict], float, bool]:
    import sys

    lf = sys.modules.get("live_feed") or sys.modules.get("backend.live_feed")
    if lf is None:
        return [], 0.0, False
    stream = getattr(lf, "live_stream", None)
    fn = getattr(stream, "get_ws_resampled_candles", None) if stream is not None else None
    if fn is None:
        return [], 0.0, False
    try:
        return fn(exchange, symbol_token, interval=interval, range_str=range_str, session_date=today_str)
    except Exception:
        return [], 0.0, False


def _try_build_ws_merged_candles(
    cache_key: str,
    exchange: str,
    symbol_token: str,
    interval: str,
    range_str: str,
    cur_now: datetime,
    now_ts: float,
    ttl_seconds: int,
) -> dict | None:
    m_open, _ = is_indian_market_open(cur_now)
    if not m_open or range_str not in ("1d", "5d") or interval not in ("3m", "5m", "15m", "1h"):
        return None
    today_str = cur_now.strftime("%Y-%m-%d")
    ws_bars, ws_since, ws_live = _get_live_ws_bars(exchange, symbol_token, interval, range_str, today_str)
    if not ws_live or ws_since <= 0:
        return None
    last_good = _LAST_GOOD_AO_CANDLES.get(cache_key)
    if not last_good or not last_good.get("candles"):
        return None

    bar_mins = _interval_to_minutes(interval)
    bar_secs = bar_mins * 60
    sess_start = cur_now.replace(hour=9, minute=15, second=0, microsecond=0)
    off_sec = (cur_now - sess_start).total_seconds()
    cur_b = int(off_sec // bar_secs) if off_sec >= 0 else -1
    expected_prev_ts = int((sess_start + timedelta(minutes=(cur_b - 1) * bar_mins)).timestamp()) if cur_b >= 1 else 0

    last_good_candles = last_good["candles"]
    last_good_ts = int(last_good_candles[-1].get("ts") or 0)
    covered_seamless = (last_good_ts >= int(ws_since) - bar_secs) or (
        ws_since <= sess_start.timestamp() + 10.0 and str(last_good_candles[-1].get("date") or "") < today_str
    )
    if not covered_seamless:
        return None

    merged = _merge_ao_candles_with_ws(last_good_candles, ws_bars, ws_since)
    if not merged:
        return None
    if cur_b >= 1 and expected_prev_ts > 0 and not any(int(c.get("ts") or 0) >= expected_prev_ts for c in merged):
        return None

    price = round(float(merged[-1]["close"]), 2)
    dates = sorted({c["date"] for c in merged})
    prev_close = price
    if len(dates) >= 2:
        prev_bars = [c for c in merged if c["date"] == dates[-2]]
        if prev_bars:
            prev_close = float(prev_bars[-1]["close"])
    else:
        prev_close = float(merged[0]["open"])
    chg = round(price - prev_close, 2)
    chg_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0
    payload = {
        "symbol": f"{exchange}:{symbol_token}",
        "price": price,
        "prev_close": round(prev_close, 2),
        "change": chg,
        "change_pct": chg_pct,
        "candles": merged,
        "latency_ms": 1,
        "fetched_at": cur_now.isoformat(),
        "stale_fallback": False,
        "ws_aggregated": True,
    }
    _CACHE[cache_key] = (now_ts, payload)
    _CACHE_BUCKETS[cache_key] = (today_str, _intraday_bar_bucket(cur_now, interval))
    saved_copy = dict(payload)
    saved_copy["candles"] = [dict(c) for c in merged]
    _LAST_GOOD_AO_CANDLES[cache_key] = saved_copy
    return payload


def fetch_angelone_candles(
    client: _brokers.AngelOneClient,
    exchange: str,
    symbol_token: str,
    interval: str = "5m",
    range_str: str = "5d",
    ttl_seconds: int = 12,
    now_dt: datetime | None = None,
) -> dict:
    global _AO_LAST_HIST_CALL_TS, _AO_GLOBAL_RL_UNTIL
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

        is_hist = range_str in ("1mo", "60d", "90d", "6mo", "1y")
        if is_hist:
            disk_ttl = 21600 if range_str in ("6mo", "1y") else 900
            disk_cached = _db.get_cached_candles(cache_key, disk_ttl)
            if disk_cached:
                _CACHE[cache_key] = (now_ts, disk_cached)
                return disk_cached
        elif now_dt is None:
            ws_merged = _try_build_ws_merged_candles(
                cache_key, exchange, symbol_token, interval, range_str, cur_now, now_ts, ttl_seconds
            )
            if ws_merged is not None:
                return ws_merged

        lookback_days = {
            "1d": 1,
            "5d": 5,
            "1mo": 30,
            "60d": 60,
            "90d": 90,
            "6mo": 180,
            "1y": 365,
        }.get(range_str, 5)
        start_anchor = (cur_now - timedelta(days=lookback_days)).replace(hour=9, minute=15, second=0, microsecond=0)
        chunk_days = 55 if interval in ("1m", "3m", "5m", "15m", "1h") else lookback_days
        windows: list[tuple[datetime, datetime]] = []
        w_end = cur_now
        while w_end >= start_anchor:
            w_start = max(
                start_anchor,
                (w_end - timedelta(days=chunk_days)).replace(hour=9, minute=15, second=0, microsecond=0),
            )
            windows.append((w_start, w_end))
            if w_start <= start_anchor:
                break
            w_end = (w_start - timedelta(days=1)).replace(hour=15, minute=30, second=0, microsecond=0)
        windows.reverse()

        combined_raw: list = []
        last_latency_ms = 0
        try:
            for w_start, w_end in windows:
                w_from = w_start.strftime("%Y-%m-%d %H:%M")
                w_to = w_end.strftime("%Y-%m-%d %H:%M")
                res_chunk = None
                for attempt in range(2):
                    with _AO_HIST_LOCK:
                        now_lock = time.time()
                        target_ts = max(_AO_LAST_HIST_CALL_TS + _AO_HIST_MIN_GAP_SEC, _AO_GLOBAL_RL_UNTIL)
                        if target_ts > now_lock:
                            time.sleep(min(3.0, target_ts - now_lock))
                        try:
                            res_chunk = client.get_candle_data(
                                exchange,
                                symbol_token,
                                interval,
                                w_from,
                                w_to,
                            )
                            _AO_LAST_HIST_CALL_TS = time.time()
                            break
                        except Exception as ao_exc:
                            _AO_LAST_HIST_CALL_TS = time.time()
                            err_low = str(ao_exc).lower()
                            is_rate = ("exceed" in err_low or "rate" in err_low or "429" in err_low or "too many" in err_low)
                            if is_rate:
                                if attempt == 0:
                                    time.sleep(0.65)
                                    continue
                                _AO_GLOBAL_RL_UNTIL = time.time() + 2.5
                            raise
                if res_chunk:
                    last_latency_ms = int(res_chunk.get("latency_ms", last_latency_ms))
                    chunk_rows = res_chunk.get("candles") or []
                    if chunk_rows:
                        combined_raw.extend(chunk_rows)
            res = {"candles": combined_raw, "latency_ms": last_latency_ms}
        except Exception:
            _AO_LAST_HIST_CALL_TS = time.time()
            stale = _LAST_GOOD_AO_CANDLES.get(cache_key)
            today_str = cur_now.strftime("%Y-%m-%d")
            min_5d_str = (cur_now - timedelta(days=5)).strftime("%Y-%m-%d")
            stale_ok = bool(
                stale
                and stale.get("candles")
                and (
                    is_hist
                    or stale["candles"][-1].get("date") == today_str
                    or (range_str == "5d" and str(stale["candles"][-1].get("date") or "") >= min_5d_str)
                )
            )
            if stale_ok and stale is not None:
                stale_candles = [dict(c) for c in stale["candles"]]
                if now_dt is None and not is_hist:
                    ws_bars, ws_since, ws_live = _get_live_ws_bars(exchange, symbol_token, interval, range_str, today_str)
                    if ws_live and ws_bars:
                        stale_candles = _merge_ao_candles_with_ws(stale_candles, ws_bars, ws_since)
                stale_copy = dict(stale)
                stale_copy["candles"] = stale_candles
                stale_copy["stale_fallback"] = True
                backoff_ts = now_ts - max(0, ttl_seconds - 5)
                _CACHE[cache_key] = (backoff_ts, stale_copy)
                _CACHE_BUCKETS[cache_key] = (today_str, _intraday_bar_bucket(cur_now, interval))
                return stale_copy
            raise

        candles = parse_angelone_candles(res.get("candles") or [], interval=interval, range_str=range_str)
        if now_dt is None and not is_hist and range_str in ("1d", "5d") and interval in ("3m", "5m", "15m", "1h"):
            m_open_ws, _ = is_indian_market_open(cur_now)
            if m_open_ws:
                ws_bars, ws_since, ws_live = _get_live_ws_bars(
                    exchange, symbol_token, interval, range_str, cur_now.strftime("%Y-%m-%d")
                )
                if ws_live and ws_bars and candles:
                    candles = _merge_ao_candles_with_ws(candles, ws_bars, ws_since)
        if not candles:
            stale = _LAST_GOOD_AO_CANDLES.get(cache_key)
            today_str = cur_now.strftime("%Y-%m-%d")
            min_5d_str = (cur_now - timedelta(days=5)).strftime("%Y-%m-%d")
            stale_ok = bool(
                stale
                and stale.get("candles")
                and (
                    is_hist
                    or stale["candles"][-1].get("date") == today_str
                    or (range_str == "5d" and str(stale["candles"][-1].get("date") or "") >= min_5d_str)
                )
            )
            if stale_ok and stale is not None:
                stale_copy = dict(stale)
                stale_copy["candles"] = [dict(c) for c in stale["candles"]]
                stale_copy["stale_fallback"] = True
                backoff_ts = now_ts - max(0, ttl_seconds - 5)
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
        cache_store_ts = now_ts
        if (
            now_dt is None
            and not is_hist
            and interval in ("1m", "2m", "3m", "5m", "15m", "1h")
            and range_str in ("1d", "5d")
            and ttl_seconds > 2
        ):
            m_open_cache, _ = is_indian_market_open(cur_now)
            if m_open_cache:
                bar_mins_cache = _interval_to_minutes(interval)
                sess_start_c = cur_now.replace(hour=9, minute=15, second=0, microsecond=0)
                off_sec_c = (cur_now - sess_start_c).total_seconds()
                if off_sec_c >= 0:
                    cur_b_c = int(off_sec_c // (bar_mins_cache * 60))
                    sec_into_bar = off_sec_c - (cur_b_c * bar_mins_cache * 60)
                    expected_prev_ts = int((sess_start_c + timedelta(minutes=(cur_b_c - 1) * bar_mins_cache)).timestamp())
                    last_bar_ts_c = int(candles[-1].get("ts") or 0) if candles else 0
                    # Within first 3s of a new bar OR if broker historical feed hasn't finalized prior closed bar yet, retry in 2s
                    if sec_into_bar < 3.0 or (cur_b_c >= 1 and last_bar_ts_c < expected_prev_ts):
                        cache_store_ts = now_ts - max(0, ttl_seconds - 2)
        _CACHE[cache_key] = (cache_store_ts, payload)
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


def resample_candles_interval(
    candles: list[dict],
    target_interval: str = "3m",
    range_str: str = "1d",
) -> list[dict]:
    """
    Aggregates finer intraday OHLCV bars (e.g. 1m or 2m) into IST market-aligned buckets
    anchored at 09:15 IST (09:15, 09:18, 09:21, ... for 3m).
    """
    bar_mins = _interval_to_minutes(target_interval)
    buckets: dict[int, dict] = {}
    for c in sorted(candles or [], key=lambda x: int(x.get("ts") or 0)):
        ts_val = int(c.get("ts") or 0)
        if ts_val <= 0:
            continue
        dt_ist = datetime.fromtimestamp(ts_val, tz=IST)
        session_start = dt_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        offset_sec = (dt_ist - session_start).total_seconds()
        if 0 <= offset_sec <= 375 * 60:
            bucket = int(offset_sec // (bar_mins * 60))
            dt_bar = session_start + timedelta(minutes=bucket * bar_mins)
        else:
            dt_bar = dt_ist.replace(second=0, microsecond=0)
        bar_ts = int(dt_bar.timestamp())
        hhmm = dt_bar.strftime("%H:%M")
        o_v = round(float(c["open"]), 2)
        h_v = round(float(c["high"]), 2)
        l_v = round(float(c["low"]), 2)
        c_v = round(float(c["close"]), 2)
        v_v = int(c.get("volume") or 0)
        existing = buckets.get(bar_ts)
        if existing is None:
            buckets[bar_ts] = {
                "ts": bar_ts,
                "time": hhmm if range_str == "1d" else dt_bar.strftime("%Y-%m-%d %H:%M"),
                "hhmm": hhmm,
                "date": dt_bar.strftime("%Y-%m-%d"),
                "open": o_v,
                "high": h_v,
                "low": l_v,
                "close": c_v,
                "volume": v_v,
            }
        else:
            existing["high"] = round(max(existing["high"], h_v), 2)
            existing["low"] = round(min(existing["low"], l_v), 2)
            existing["close"] = c_v
            existing["volume"] += v_v
    return [buckets[k] for k in sorted(buckets.keys())]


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

        is_hist = range_str in ("1mo", "60d", "90d", "6mo", "1y")
        if is_hist:
            disk_ttl = 21600 if range_str in ("6mo", "1y") else 900
            disk_cached = _db.get_cached_candles(cache_key, disk_ttl)
            if disk_cached:
                _CACHE[cache_key] = (now_ts, disk_cached)
                return disk_cached

        # Yahoo Finance does not serve native 3m bars; build authentic 3m IST buckets from 1m (latest 8d) and 2m (60d).
        if interval == "3m":
            if range_str in ("1d", "5d"):
                base_1m = fetch_yahoo_chart(symbol, interval="1m", range_str="5d", ttl_seconds=ttl_seconds, now_dt=cur_now)
                candles_all = resample_candles_interval(base_1m.get("candles") or [], target_interval="3m", range_str=range_str)
                if range_str == "1d" and candles_all:
                    latest_d = candles_all[-1]["date"]
                    candles = [dict(c, time=c["hhmm"]) for c in candles_all if c["date"] == latest_d]
                else:
                    candles = candles_all
                price = float(base_1m.get("price") or (candles[-1]["close"] if candles else 0.0))
                prev_close = float(base_1m.get("prev_close") or price)
                latency_ms = int(base_1m.get("latency_ms") or 0)
            else:
                base_2m = fetch_yahoo_chart(symbol, interval="2m", range_str="60d", ttl_seconds=ttl_seconds, now_dt=cur_now)
                merged_by_date: dict[str, list[dict]] = {}
                for bar in base_2m.get("candles") or []:
                    merged_by_date.setdefault(bar["date"], []).append(bar)
                try:
                    base_1m = fetch_yahoo_chart(symbol, interval="1m", range_str="8d", ttl_seconds=ttl_seconds, now_dt=cur_now)
                    bars_1m_by_date: dict[str, list[dict]] = {}
                    for bar in base_1m.get("candles") or []:
                        bars_1m_by_date.setdefault(bar["date"], []).append(bar)
                    for d_1m, b_list in bars_1m_by_date.items():
                        if b_list:
                            merged_by_date[d_1m] = b_list
                    price = float(base_1m.get("price") or base_2m.get("price") or 0.0)
                    prev_close = float(base_2m.get("prev_close") or base_1m.get("prev_close") or price)
                    latency_ms = int(base_2m.get("latency_ms") or 0) + int(base_1m.get("latency_ms") or 0)
                except Exception:
                    price = float(base_2m.get("price") or 0.0)
                    prev_close = float(base_2m.get("prev_close") or price)
                    latency_ms = int(base_2m.get("latency_ms") or 0)
                flat_src: list[dict] = []
                for d_k in sorted(merged_by_date.keys()):
                    flat_src.extend(merged_by_date[d_k])
                candles = resample_candles_interval(flat_src, target_interval="3m", range_str=range_str)
                if not price and candles:
                    price = float(candles[-1]["close"])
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

        is_intraday_bar = interval in ("1m", "2m", "5m", "15m", "1h") and range_str in ("1d", "5d", "8d", "1mo", "60d", "90d", "6mo", "1y")
        bar_mins = _interval_to_minutes(interval)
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
    ttl = 4 if market_open else 10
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
    tok_key = f"{client.api_key}:{client.jwt_token[:16]}"
    _LAST_GOOD_AO_SNAP[tok_key] = (now_ts, payload)
    return payload


def get_live_market_snapshot() -> dict:
    market_open, market_label = is_indian_market_open()
    ao_client = _get_connected_angelone_client(respect_snap_cooldown=False)
    if ao_client is not None:
        tok_key = f"{ao_client.api_key}:{ao_client.jwt_token[:16]}"
        in_cooldown = (time.time() - _AO_FAIL_COOLDOWN.get(tok_key, 0.0)) < 5.0
        if not in_cooldown:
            try:
                ao_snap = _fetch_angelone_market_snapshot(ao_client, market_open, market_label)
                if ao_snap is not None:
                    return ao_snap
            except Exception:
                _mark_angelone_cooldown(ao_client)
        last_ao = _LAST_GOOD_AO_SNAP.get(tok_key)
        if last_ao and (time.time() - last_ao[0]) < 60.0:
            snap_copy = dict(last_ao[1])
            snap_copy["market_open"] = market_open
            snap_copy["market_status"] = market_label
            snap_copy["ist_time"] = datetime.now(IST).strftime("%A, %d %b %Y · %H:%M:%S IST")
            return snap_copy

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
    Parses a strike_mode like 'ATM_915', 'ITM1_915', 'ITM2_915', 'ITM3_930', or 'ITM2' into (depth, anchor_hhmm).
    depth=0 selects ATM strike; depth=1..3 selects ITM1..ITM3.
    """
    s = str(strike_mode or "").strip().upper()
    depth = 1
    if "ATM" in s or "ITM0" in s or s == "0":
        depth = 0
    elif "ITM3" in s or s == "3":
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
    suffix = "930" if anchor_hhmm == "09:30" else "915"
    if depth is not None and int(depth) == 0:
        return f"ATM_{suffix}"
    safe_depth = min(3, max(1, int(depth if depth is not None else 1)))
    return f"ITM{safe_depth}_{suffix}"


def parse_iron_condor_delta(strike_mode: str = "DELTA_15") -> float:
    s = str(strike_mode or "").strip().upper()
    if "20" in s:
        return 0.20
    if "10" in s:
        return 0.10
    return 0.15


def select_iron_condor_strikes(
    spot: float,
    index_symbol: str,
    iv: float,
    t_years: float,
    short_delta: float = 0.15,
    wing_delta: float = 0.05,
    rate: float = 0.065,
) -> dict:
    """
    Selects balanced OTM Iron Condor strikes by Black-Scholes absolute delta:
      - Short Core: SELL ~15Δ CE & SELL ~15Δ PE
      - Protective Wings: BUY ~5Δ CE & BUY ~5Δ PE (guaranteed at least 2 strike steps beyond short core)
    """
    idx = index_symbol.upper() if index_symbol.upper() in INDEX_CONFIG else "NIFTY"
    cfg = INDEX_CONFIG[idx]
    step = int(cfg["step"])
    atm = get_atm_strike(spot, idx)
    safe_iv = max(0.09, float(iv or 0.145))
    safe_t = max(1.0 / (365.0 * 24.0), float(t_years or (3.0 / 365.0)))

    ce_candidates = [atm + i * step for i in range(1, 36)]
    pe_candidates = [atm - i * step for i in range(1, 36) if (atm - i * step) > step]

    def _ce_delta(k: int) -> float:
        return abs(float(black_scholes(spot, k, safe_t, rate, safe_iv, "CE")["delta"]))

    def _pe_delta(k: int) -> float:
        return abs(float(black_scholes(spot, k, safe_t, rate, safe_iv, "PE")["delta"]))

    short_ce = min(ce_candidates, key=lambda k: abs(_ce_delta(k) - short_delta))
    short_pe = min(pe_candidates, key=lambda k: abs(_pe_delta(k) - short_delta))

    wing_ce_pool = [k for k in ce_candidates if k >= short_ce + 2 * step] or [short_ce + 2 * step]
    wing_pe_pool = [k for k in pe_candidates if k <= short_pe - 2 * step] or [max(step, short_pe - 2 * step)]

    wing_ce = min(wing_ce_pool, key=lambda k: abs(_ce_delta(k) - wing_delta))
    wing_pe = min(wing_pe_pool, key=lambda k: abs(_pe_delta(k) - wing_delta))

    bs_sce = black_scholes(spot, short_ce, safe_t, rate, safe_iv, "CE")
    bs_wce = black_scholes(spot, wing_ce, safe_t, rate, safe_iv, "CE")
    bs_spe = black_scholes(spot, short_pe, safe_t, rate, safe_iv, "PE")
    bs_wpe = black_scholes(spot, wing_pe, safe_t, rate, safe_iv, "PE")

    net_credit = round(max(0.25, (bs_sce["price"] + bs_spe["price"]) - (bs_wce["price"] + bs_wpe["price"])), 2)
    return {
        "index_symbol": idx,
        "spot": round(spot, 2),
        "atm": atm,
        "step": step,
        "short_ce": short_ce,
        "wing_ce": wing_ce,
        "short_pe": short_pe,
        "wing_pe": wing_pe,
        "short_ce_delta": round(abs(bs_sce["delta"]), 3),
        "short_pe_delta": round(abs(bs_spe["delta"]), 3),
        "wing_ce_delta": round(abs(bs_wce["delta"]), 3),
        "wing_pe_delta": round(abs(bs_wpe["delta"]), 3),
        "short_ce_price": bs_sce["price"],
        "wing_ce_price": bs_wce["price"],
        "short_pe_price": bs_spe["price"],
        "wing_pe_price": bs_wpe["price"],
        "wing_width_ce": wing_ce - short_ce,
        "wing_width_pe": short_pe - wing_pe,
        "net_credit": net_credit,
    }


def select_itm_strikes(spot_anchor: float, index_symbol: str, depth: int = 1) -> dict[str, int]:
    """
    Selects ATM (depth=0) or Nth In-The-Money (ITM1..ITM3) Call and Put strikes based on anchor spot close.
    Example (NIFTY step 50, spot 24356.15):
      ATM (depth=0): CE = 24350, PE = 24350
      ITM1: CE = 24350, PE = 24400
      ITM2: CE = 24300, PE = 24450
      ITM3: CE = 24250, PE = 24500
    """
    step = INDEX_CONFIG[index_symbol.upper()]["step"]
    if spot_anchor <= 0:
        return {"CE": 0, "PE": 0}
    if depth is not None and int(depth) == 0:
        atm = get_atm_strike(spot_anchor, index_symbol)
        return {"CE": atm, "PE": atm}
    safe_depth = min(3, max(1, int(depth if depth is not None else 1)))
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
        for c in spot_candles:
            hhmm = c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]
            if hhmm >= "09:30":
                return float(c["close"])
        return float(spot_candles[-1]["close"])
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


def compute_adx_series(
    candles: list[dict],
    period: int = 4,
    smoothing: int = 14,
) -> dict[str, list[float]]:
    """
    Computes Wilder's Directional Movement Index (+DI, -DI) with DI length `period` (default 4)
    and Average Directional Index (ADX) smoothed with Wilder's RMA `smoothing` (default 14).
    """
    if not candles:
        return {"adx": [], "plus_di": [], "minus_di": []}
    di_p = max(1, int(period))
    sm_p = max(1, int(smoothing))
    n = len(candles)
    trs: list[float] = [0.0] * n
    plus_dms: list[float] = [0.0] * n
    minus_dms: list[float] = [0.0] * n

    for i, c in enumerate(candles):
        hi = float(c["high"])
        lo = float(c["low"])
        if i == 0:
            trs[i] = max(0.0, hi - lo)
            continue
        prev_h = float(candles[i - 1]["high"])
        prev_l = float(candles[i - 1]["low"])
        prev_c = float(candles[i - 1]["close"])
        trs[i] = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        up = hi - prev_h
        down = prev_l - lo
        plus_dms[i] = up if (up > down and up > 0.0) else 0.0
        minus_dms[i] = down if (down > up and down > 0.0) else 0.0

    plus_di: list[float] = [0.0] * n
    minus_di: list[float] = [0.0] * n
    dx_list: list[float] = [0.0] * n
    rma_tr = 0.0
    rma_pdm = 0.0
    rma_mdm = 0.0

    for i in range(n):
        if i < di_p - 1:
            denom = float(i + 1)
            rma_tr = sum(trs[: i + 1]) / denom
            rma_pdm = sum(plus_dms[: i + 1]) / denom
            rma_mdm = sum(minus_dms[: i + 1]) / denom
        elif i == di_p - 1:
            denom = float(di_p)
            rma_tr = sum(trs[:di_p]) / denom
            rma_pdm = sum(plus_dms[:di_p]) / denom
            rma_mdm = sum(minus_dms[:di_p]) / denom
        else:
            rma_tr = ((rma_tr * (di_p - 1)) + trs[i]) / float(di_p)
            rma_pdm = ((rma_pdm * (di_p - 1)) + plus_dms[i]) / float(di_p)
            rma_mdm = ((rma_mdm * (di_p - 1)) + minus_dms[i]) / float(di_p)

        if rma_tr > 1e-12:
            pdi = 100.0 * rma_pdm / rma_tr
            mdi = 100.0 * rma_mdm / rma_tr
        else:
            pdi = 0.0
            mdi = 0.0
        di_sum = pdi + mdi
        dx = (100.0 * abs(pdi - mdi) / di_sum) if di_sum > 1e-12 else 0.0
        plus_di[i] = round(pdi, 2)
        minus_di[i] = round(mdi, 2)
        dx_list[i] = dx

    adx_out: list[float] = [0.0] * n
    rma_adx = 0.0
    for i in range(n):
        if i < sm_p - 1:
            rma_adx = sum(dx_list[: i + 1]) / float(i + 1)
        elif i == sm_p - 1:
            rma_adx = sum(dx_list[:sm_p]) / float(sm_p)
        else:
            rma_adx = ((rma_adx * (sm_p - 1)) + dx_list[i]) / float(sm_p)
        adx_out[i] = round(rma_adx, 2)

    return {"adx": adx_out, "plus_di": plus_di, "minus_di": minus_di}


def compute_rsi_series(values: list[float], period: int = 14) -> list[float]:
    """
    Computes Wilder's Relative Strength Index (RSI) matching TradingView/Dhan.
    """
    if not values:
        return []
    p = max(1, int(period))
    out: list[float] = [50.0]
    avg_gain = 0.0
    avg_loss = 0.0
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(values)):
        diff = float(values[i]) - float(values[i - 1])
        gain = max(0.0, diff)
        loss = max(0.0, -diff)
        if i <= p:
            gains.append(gain)
            losses.append(loss)
            avg_gain = sum(gains) / float(len(gains))
            avg_loss = sum(losses) / float(len(losses))
        else:
            avg_gain = ((avg_gain * (p - 1)) + gain) / float(p)
            avg_loss = ((avg_loss * (p - 1)) + loss) / float(p)
        if avg_loss <= 1e-12:
            rsi = 100.0 if avg_gain > 1e-12 else 50.0
        else:
            rs = avg_gain / avg_loss
            rsi = 100.0 - (100.0 / (1.0 + rs))
        out.append(round(rsi, 2))
    return out


def compute_sma_series(values: list[float], period: int = 20) -> list[float]:
    if not values:
        return []
    p = max(1, int(period))
    out: list[float] = []
    running = 0.0
    for i, val in enumerate(values):
        v = float(val)
        running += v
        if i >= p:
            running -= float(values[i - p])
            out.append(round(running / float(p), 2))
        else:
            out.append(round(running / float(i + 1), 2))
    return out


def compute_bollinger_bands(
    values: list[float],
    period: int = 20,
    std_mult: float = 2.0,
) -> dict[str, list[float]]:
    if not values:
        return {"mid": [], "upper": [], "lower": [], "width": []}
    p = max(2, int(period))
    mid: list[float] = []
    upper: list[float] = []
    lower: list[float] = []
    width: list[float] = []
    for i in range(len(values)):
        win = [float(x) for x in values[max(0, i - p + 1) : i + 1]]
        m = sum(win) / float(len(win))
        var = sum((x - m) ** 2 for x in win) / float(len(win))
        sd = math.sqrt(max(0.0, var))
        u = m + std_mult * sd
        l = max(0.05, m - std_mult * sd)
        mid.append(round(m, 2))
        upper.append(round(u, 2))
        lower.append(round(l, 2))
        width.append(round((u - l) / max(0.05, m), 4))
    return {"mid": mid, "upper": upper, "lower": lower, "width": width}


def compute_supertrend_series(
    candles: list[dict],
    period: int = 10,
    multiplier: float = 3.0,
) -> dict[str, list]:
    """
    Computes Supertrend(period, multiplier) direction (1=green/bullish, -1=red/bearish) and stop line.
    """
    if not candles:
        return {"line": [], "dir": []}
    atrs = compute_atr_series(candles, period)
    n = len(candles)
    final_upper = [0.0] * n
    final_lower = [0.0] * n
    st_line: list[float] = [0.0] * n
    st_dir: list[int] = [1] * n

    for i, c in enumerate(candles):
        hl2 = (float(c["high"]) + float(c["low"])) / 2.0
        atr_i = float(atrs[i] or 0.0)
        b_upper = hl2 + multiplier * atr_i
        b_lower = hl2 - multiplier * atr_i
        if i == 0:
            final_upper[i] = b_upper
            final_lower[i] = b_lower
            st_dir[i] = 1 if float(c["close"]) >= hl2 else -1
            st_line[i] = round(final_lower[i] if st_dir[i] == 1 else final_upper[i], 2)
            continue

        prev_c = float(candles[i - 1]["close"])
        final_upper[i] = b_upper if (b_upper < final_upper[i - 1] or prev_c > final_upper[i - 1]) else final_upper[i - 1]
        final_lower[i] = b_lower if (b_lower > final_lower[i - 1] or prev_c < final_lower[i - 1]) else final_lower[i - 1]

        cur_c = float(c["close"])
        prev_dir = st_dir[i - 1]
        if prev_dir == -1 and cur_c > final_upper[i]:
            st_dir[i] = 1
        elif prev_dir == 1 and cur_c < final_lower[i]:
            st_dir[i] = -1
        else:
            st_dir[i] = prev_dir
        st_line[i] = round(final_lower[i] if st_dir[i] == 1 else final_upper[i], 2)

    return {"line": st_line, "dir": st_dir}


def compute_option_indicators(
    session_opt_candles: list[dict],
    prev_session_opt_candles: list[dict] | None = None,
    spot_candles: list[dict] | None = None,
    prev_spot_candles: list[dict] | None = None,
) -> dict:
    closes = [c["close"] for c in session_opt_candles]
    ema9 = compute_ema_series(closes, 9)
    ema21 = compute_ema_series(closes, 21)
    vwap = compute_session_vwap(session_opt_candles)

    prev_list = list(prev_session_opt_candles or [])
    combined_for_atr = prev_list + list(session_opt_candles)
    combined_closes = [c["close"] for c in combined_for_atr]
    combined_vols = [float(max(1, c.get("volume", 1))) for c in combined_for_atr]
    combined_atr = compute_atr_series(combined_for_atr, 14)
    combined_ema20 = compute_ema_series(combined_closes, 20)
    combined_rsi14 = compute_rsi_series(combined_closes, 14)
    combined_bb = compute_bollinger_bands(combined_closes, 20, 2.0)
    combined_vol_sma20 = compute_sma_series(combined_vols, 20)
    combined_st = compute_supertrend_series(combined_for_atr, 10, 3.0)
    combined_adx = compute_adx_series(combined_for_atr, period=4, smoothing=14)

    prev_len = len(prev_list)
    atr14_series = combined_atr[prev_len:] if session_opt_candles else []
    ema20_series = combined_ema20[prev_len:] if session_opt_candles else []
    rsi14_series = combined_rsi14[prev_len:] if session_opt_candles else []
    bb_upper_series = combined_bb["upper"][prev_len:] if session_opt_candles else []
    bb_mid_series = combined_bb["mid"][prev_len:] if session_opt_candles else []
    bb_lower_series = combined_bb["lower"][prev_len:] if session_opt_candles else []
    bb_width_series = combined_bb["width"][prev_len:] if session_opt_candles else []
    vol_sma20_series = combined_vol_sma20[prev_len:] if session_opt_candles else []
    supertrend_line_series = combined_st["line"][prev_len:] if session_opt_candles else []
    supertrend_dir_series = combined_st["dir"][prev_len:] if session_opt_candles else []
    adx_series = combined_adx["adx"][prev_len:] if session_opt_candles else []
    plus_di_series = combined_adx["plus_di"][prev_len:] if session_opt_candles else []
    minus_di_series = combined_adx["minus_di"][prev_len:] if session_opt_candles else []

    for i, c in enumerate(session_opt_candles):
        c["ema9"] = ema9[i]
        c["ema20"] = ema20_series[i]
        c["ema21"] = ema21[i]
        c["vwap"] = vwap[i]
        c["atr14"] = atr14_series[i]
        c["rsi14"] = rsi14_series[i]
        c["bb_upper"] = bb_upper_series[i]
        c["bb_mid"] = bb_mid_series[i]
        c["bb_lower"] = bb_lower_series[i]
        c["supertrend"] = supertrend_line_series[i]
        c["supertrend_dir"] = supertrend_dir_series[i]
        c["adx"] = adx_series[i]
        c["plus_di"] = plus_di_series[i]
        c["minus_di"] = minus_di_series[i]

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

    option_or_bars = [
        c
        for c in session_opt_candles
        if "09:15" <= str(c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]) < "09:30"
    ]
    option_or_high: float | None = round(max(float(c["high"]) for c in option_or_bars), 2) if option_or_bars else None
    option_or_low: float | None = round(min(float(c["low"]) for c in option_or_bars), 2) if option_or_bars else None

    orb_30m_bars = [
        c
        for c in session_opt_candles
        if "09:15" <= str(c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]) < "09:45"
    ]
    orb_30m_high: float | None = round(max(float(c["high"]) for c in orb_30m_bars), 2) if orb_30m_bars else None

    orb_1hr_bars = [
        c
        for c in session_opt_candles
        if "09:15" <= str(c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]) < "10:15"
    ]
    orb_1hr_high: float | None = round(max(float(c["high"]) for c in orb_1hr_bars), 2) if orb_1hr_bars else None

    spot_pdh: float | None = None
    spot_pdl: float | None = None
    spot_pdc: float | None = None
    spot_vwap: list[float] = []
    spot_rsi14: list[float] = []
    spot_vol_sma20: list[float] = []
    cur_spot_list = list(spot_candles or [])
    prev_spot_list = list(prev_spot_candles or [])
    if prev_spot_list:
        spot_pdh = round(max(float(c["high"]) for c in prev_spot_list), 2)
        spot_pdl = round(min(float(c["low"]) for c in prev_spot_list), 2)
        spot_pdc = round(float(prev_spot_list[-1]["close"]), 2)
    spot_orb_30m_high: float | None = None
    spot_orb_30m_low: float | None = None
    if cur_spot_list:
        spot_vwap = compute_session_vwap(cur_spot_list)
        comb_spot = prev_spot_list + cur_spot_list
        comb_spot_closes = [float(c["close"]) for c in comb_spot]
        comb_spot_vols = [float(max(1, c.get("volume", 1))) for c in comb_spot]
        p_sp_len = len(prev_spot_list)
        spot_rsi14 = compute_rsi_series(comb_spot_closes, 14)[p_sp_len:]
        spot_vol_sma20 = compute_sma_series(comb_spot_vols, 20)[p_sp_len:]
        spot_orb_30m_bars = [
            c
            for c in cur_spot_list
            if "09:15" <= str(c.get("hhmm") or str(c.get("time", "")).split(" ")[-1]) < "09:45"
        ]
        if spot_orb_30m_bars:
            spot_orb_30m_high = round(max(float(c["high"]) for c in spot_orb_30m_bars), 2)
            spot_orb_30m_low = round(min(float(c["low"]) for c in spot_orb_30m_bars), 2)

    return {
        "ema9": ema9,
        "ema20": ema20_series,
        "ema21": ema21,
        "vwap": vwap,
        "rsi14": rsi14_series,
        "vol_sma20": vol_sma20_series,
        "bb_upper": bb_upper_series,
        "bb_mid": bb_mid_series,
        "bb_lower": bb_lower_series,
        "bb_width": bb_width_series,
        "supertrend": supertrend_line_series,
        "supertrend_dir": supertrend_dir_series,
        "adx": adx_series,
        "plus_di": plus_di_series,
        "minus_di": minus_di_series,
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
        "option_or_high": option_or_high,
        "option_or_low": option_or_low,
        "orb_30m_high": orb_30m_high,
        "orb_1hr_high": orb_1hr_high,
        "spot_orb_30m_high": spot_orb_30m_high,
        "spot_orb_30m_low": spot_orb_30m_low,
        "spot_candles": cur_spot_list,
        "spot_pdh": spot_pdh,
        "spot_pdl": spot_pdl,
        "spot_pdc": spot_pdc,
        "spot_vwap": spot_vwap,
        "spot_rsi14": spot_rsi14,
        "spot_vol_sma20": spot_vol_sma20,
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


def normalize_hhmm(raw: object, fallback: str = "") -> str:
    """
    Normalizes flexible time strings ('11.00', '12.30', '1:30pm', '09:45 IST') into 24-hour 'HH:MM'.
    Returns fallback (or '' when fallback=='') for blank/invalid inputs.
    """
    if raw is None:
        return fallback
    txt = str(raw).strip().lower()
    if not txt:
        return "" if fallback == "" else fallback
    is_pm = "pm" in txt
    is_am = "am" in txt
    cleaned = txt.replace("ist", "").replace("am", "").replace("pm", "").strip()
    cleaned = cleaned.replace(".", ":").replace("-", ":")
    parts = [p.strip() for p in cleaned.split(":") if p.strip() != ""]
    if not parts or not parts[0].isdigit():
        return fallback
    hh = int(parts[0])
    mm = int(parts[1][:2]) if len(parts) >= 2 and parts[1][:2].isdigit() else 0
    if is_pm and hh < 12:
        hh += 12
    elif is_am and hh == 12:
        hh = 0
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return fallback
    return f"{hh:02d}:{mm:02d}"


def is_in_no_trade_zone(hhmm: str, ntz_start: str = "11:00", ntz_end: str = "12:30") -> bool:
    t_norm = normalize_hhmm(hhmm, "")
    s_norm = normalize_hhmm(ntz_start, "")
    e_norm = normalize_hhmm(ntz_end, "")
    if not t_norm or not s_norm or not e_norm or s_norm >= e_norm:
        return False
    return s_norm <= t_norm < e_norm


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
        spot_exch, spot_tok = ANGELONE_INDEX_TOKENS[idx]
        try:
            spot_data = fetch_angelone_candles(ao_client, spot_exch, spot_tok, interval="5m", range_str="1d", ttl_seconds=30)
        except Exception:
            spot_data = _LAST_GOOD_AO_CANDLES.get(f"ao:{spot_exch}:{spot_tok}:5m:1d")
        try:
            snap_live = get_live_market_snapshot()
            if "AngelOne" in str(snap_live.get("data_source") or ""):
                spot_live = float(snap_live["tickers"][idx]["price"])
                vix_price = float(snap_live["tickers"]["INDIAVIX"]["price"] or 14.5)
                if spot_data and spot_live > 0:
                    spot_data["price"] = spot_live
                elif spot_live > 0:
                    spot_data = {"price": spot_live, "candles": [], "fetched_at": datetime.now(IST).isoformat()}
                data_source = "AngelOne SmartAPI"
        except Exception:
            pass

    if (ao_client is None) and (spot_data is None or not spot_data.get("candles")):
        spot_data = fetch_yahoo_chart(cfg["yahoo"], interval="5m", range_str="1d", ttl_seconds=12)
        vix_data = fetch_yahoo_chart("^INDIAVIX", interval="5m", range_str="1d", ttl_seconds=15)
        vix_price = float(vix_data["price"] or 14.5)
    elif spot_data is None:
        spot_data = {"price": 0.0, "candles": [], "fetched_at": datetime.now(IST).isoformat()}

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
    user_id: int | None = None,
    now_dt: datetime | None = None,
) -> dict:
    idx = index_symbol.upper()
    if idx not in ("NIFTY", "SENSEX"):
        idx = "NIFTY"
    cfg = INDEX_CONFIG[idx]
    safe_interval = interval if interval in ("3m", "5m", "15m", "1h", "1d") else "5m"
    safe_range = range_str if range_str in ("1d", "5d", "1mo") else "1d"
    safe_anchor = "09:30" if anchor_hhmm == "09:30" else "09:15"
    safe_depth = 0 if (itm_depth is not None and int(itm_depth) == 0) else min(3, max(1, int(itm_depth if itm_depth is not None else 1)))
    fetch_range = "5d" if safe_range == "1d" and safe_interval in ("3m", "5m", "15m") else safe_range
    if safe_interval == "1h" and safe_range == "1d":
        fetch_range = "5d"

    market_open_now, _ = is_indian_market_open(now_dt)
    candle_ttl = 120 if market_open_now else 30
    ao_client = _get_connected_angelone_client(user_id=user_id)

    spot_data = None
    vix_price = 14.5
    used_angelone_spot = False

    if ao_client is not None:
        spot_exch, spot_tok = ANGELONE_INDEX_TOKENS[idx]
        try:
            spot_data = fetch_angelone_candles(ao_client, spot_exch, spot_tok, interval=safe_interval, range_str=fetch_range, ttl_seconds=candle_ttl, now_dt=now_dt)
        except Exception:
            spot_data = None
        if (spot_data is None or not spot_data.get("candles")) and fetch_range in ("1d", "5d"):
            cached_ao_spot = _LAST_GOOD_AO_CANDLES.get(f"ao:{spot_exch}:{spot_tok}:{safe_interval}:{fetch_range}")
            if cached_ao_spot and cached_ao_spot.get("candles"):
                spot_data = dict(cached_ao_spot)
                spot_data["candles"] = [dict(c) for c in cached_ao_spot["candles"]]

        live_spot_px = 0.0
        stream_sv = _get_live_stream_spot_vix(idx)
        if stream_sv is not None:
            live_spot_px, vix_price = stream_sv
        else:
            try:
                ao_snap = _fetch_angelone_market_snapshot(ao_client, market_open_now, "")
                if ao_snap:
                    live_spot_px = float(ao_snap["tickers"][idx]["price"] or 0.0)
                    vix_price = float(ao_snap["tickers"]["INDIAVIX"]["price"] or 14.5)
            except Exception:
                tok_key = f"{ao_client.api_key}:{ao_client.jwt_token[:16]}"
                last_ao = _LAST_GOOD_AO_SNAP.get(tok_key)
                if last_ao:
                    live_spot_px = float((last_ao[1].get("tickers") or {}).get(idx, {}).get("price") or 0.0)
                    vix_price = float((last_ao[1].get("tickers") or {}).get("INDIAVIX", {}).get("price") or 14.5)

        if spot_data and spot_data.get("candles"):
            used_angelone_spot = True
            if live_spot_px > 0:
                spot_data["price"] = live_spot_px
        elif live_spot_px > 0:
            used_angelone_spot = True
            spot_data = {
                "price": live_spot_px,
                "candles": [],
                "fetched_at": (now_dt or datetime.now(IST)).isoformat(),
            }
    else:
        spot_data = fetch_yahoo_chart(cfg["yahoo"], interval=safe_interval, range_str=fetch_range, ttl_seconds=12 if market_open_now else 15)
        vix_data = fetch_yahoo_chart("^INDIAVIX", interval="5m", range_str="1d", ttl_seconds=10 if market_open_now else 15)
        vix_price = float(vix_data["price"] or 14.5)

    if spot_data is None:
        spot_data = {"price": 0.0, "candles": [], "fetched_at": (now_dt or datetime.now(IST)).isoformat()}

    spot = float(spot_data.get("price") or 0.0)
    iv = max(0.09, vix_price / 100.0)
    all_spot_candles = spot_data.get("candles") or []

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
    resolved_strike = strike if strike else (itm_selected[opt_up] if spot_anchor > 0 else 0)
    t_base = time_to_expiry_years(idx)
    bar_mins = _interval_to_minutes(safe_interval)

    if ao_client is not None:
        data_source = "angelone_spot_bs" if (used_angelone_spot or spot > 0) else "angelone_unavailable"
    else:
        data_source = "yahoo_bs"
    real_opt_sessions: dict[str, list[dict]] = {}
    real_opt_dates: list[str] = []
    opt_stale_fallback = False

    opt_tok = ""
    opt_exch = cfg["exchange"]
    if ao_client is not None and resolved_strike > 0:
        resolved_contract = _brokers.instrument_master.resolve_option_contract(idx, resolved_strike, opt_up)
        opt_tok = str(resolved_contract.get("symbol_token") or "").strip()
        opt_exch = str(resolved_contract.get("exchange") or cfg["exchange"])
        if opt_tok:
            _subscribe_live_ws_option(opt_exch, opt_tok)
            opt_sess_key = (idx, int(resolved_strike), opt_up, safe_interval, fetch_range)
            try:
                opt_raw = fetch_angelone_candles(ao_client, opt_exch, opt_tok, interval=safe_interval, range_str=fetch_range, ttl_seconds=candle_ttl, now_dt=now_dt)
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
    broker_opt_unavailable = bool(ao_client is not None and not use_real_opt)
    if use_real_opt:
        data_source = "angelone_option_candles"
        cur_opt = [dict(c) for c in real_opt_sessions[real_opt_dates[-1]]]
        prev_opt = [dict(c) for c in real_opt_sessions[real_opt_dates[-2]]] if len(real_opt_dates) >= 2 else []
        out_session_date = real_opt_dates[-1]
        out_sessions_count = len(real_opt_dates)
    elif ao_client is not None:
        now_chk = now_dt or datetime.now(IST)
        today_chk = now_chk.strftime("%Y-%m-%d")
        sess_start_chk = now_chk.replace(hour=9, minute=15, second=0, microsecond=0)
        off_chk = (now_chk - sess_start_chk).total_seconds()
        cur_b_chk = int(off_chk // (bar_mins * 60)) if off_chk >= 0 else -1
        if market_open_now and cur_b_chk == 0 and real_opt_dates and real_opt_dates[-1] < today_chk:
            data_source = "angelone_waiting"
        cur_opt = _spot_to_option_candles(cur_spot_candles, resolved_strike, opt_up, iv, t_base, bar_minutes=bar_mins) if (cur_spot_candles and resolved_strike > 0) else []
        prev_opt = (
            _spot_to_option_candles(prev_spot_candles, resolved_strike, opt_up, iv, t_base + (1.0 / 365.0), bar_minutes=bar_mins)
            if (prev_spot_candles and resolved_strike > 0)
            else []
        )
        out_session_date = session_dates[-1] if session_dates else (real_opt_dates[-1] if real_opt_dates else "")
        out_sessions_count = len(session_dates) or len(real_opt_dates)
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
    now_ist = now_dt or datetime.now(IST)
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

    cur_indicators = compute_option_indicators(
        cur_opt,
        prev_opt,
        spot_candles=cur_spot_candles,
        prev_spot_candles=prev_spot_candles,
    )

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
        "synthetic_bs": not use_real_opt,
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
            "option_or_high": cur_indicators["option_or_high"],
            "option_or_low": cur_indicators["option_or_low"],
            "orb_30m_high": cur_indicators["orb_30m_high"],
            "orb_1hr_high": cur_indicators["orb_1hr_high"],
            "spot_orb_30m_high": cur_indicators["spot_orb_30m_high"],
            "spot_orb_30m_low": cur_indicators["spot_orb_30m_low"],
            "spot_pdh": cur_indicators["spot_pdh"],
            "spot_pdl": cur_indicators["spot_pdl"],
            "atr14": cur_indicators["atr14"],
            "renko_atr_brick_size": cur_indicators["renko_atr_brick_size"],
            "prev_day_open": cur_indicators["prev_day_open"],
            "prev_day_close": cur_indicators["prev_day_close"],
            "prev_day_red": cur_indicators["prev_day_red"],
        },
        "candles": out_candles,
        "prev_candles": prev_opt,
        "spot_candles": cur_spot_candles,
        "prev_spot_candles": prev_spot_candles,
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
    "nifty_breakout_bot_adx": "# nifty_breakout_bot_adx.py — Nifty 9:30 Breakout + ADX",
    "orb_30m": "# orb_30m.py — ORB_30M",
    "orb_30m_adx": "# orb_30m_adx.py — ORB_30M + ADX",
    "spot_orb_30m": "# spot_orb_30m.py — Spot 30M ORB",
    "spot_orb_30m_adx": "# spot_orb_30m_adx.py — Spot 30M ORB + ADX",
    "orb_1hr": "# orb_1hr.py — ORB_1HR",
    "vwap_ema_pullback": "# vwap_ema_pullback.py — VWAP + EMA Pullback",
    "renko_3_blocks_15m": "# renko_3_blocks_15m.py — 15m Nifty ITM1 Renko 3 Green Blocks",
    "renko_2_blocks_15m": "# renko_2_blocks_15m.py — 15m Nifty ITM1 Renko 2 Green Blocks",
    "renko_3_10_block_size": "# renko_3_10_block_size.py — Renko_3_10-Block Size",
    "renko_2_10_block_size": "# renko_2_10_block_size.py — Renko_2_10-Block Size",
    "renko_atr_5m": "# renko_atr_5m.py — Renko_ATR_5M",
    "pdc_renko_atr_5m": "# pdc_renko_atr_5m.py — PDC_Renko_ATR_5M",
    "sensex_renko_5_10_block_size": "# sensex_renko_5_10_block_size.py — SENSEX_Renko_5_10-Block Size",
    "sensex_pdc_renko_atr_5m": "# sensex_pdc_renko_atr_5m.py — SENSEX_PDC_Renko_ATR_5M",
    "iron_condor_15d": "# iron_condor_15d.py — Weekly 15-Delta Iron Condor with 5-Delta Protective Wings",
    "ema9_ema20_vwap_rsi_5m": "# ema9_ema20_vwap_rsi_5m.py — EMA 9/20 + VWAP + RSI (5M)",
    "option_orb_retest_5m": "# option_orb_retest_5m.py — Option Premium ORB + Retest (5M)",
    "supertrend_ema_rsi_5m": "# supertrend_ema_rsi_5m.py — Supertrend + EMA 20 + RSI (5M)",
    "pdh_pdl_retest_5m": "# pdh_pdl_retest_5m.py — Spot PDH/PDL Retest + Option VWAP/RSI (5M)",
    "option_pdh_pdl_pullback": "# option_pdh_pdl_pullback.py — Option PDH+PDL+PULLBACK",
}

IRON_CONDOR_SLUGS = ("iron_condor_15d",)

PLAYBOOK_5M_SLUGS = (
    "ema9_ema20_vwap_rsi_5m",
    "option_orb_retest_5m",
    "supertrend_ema_rsi_5m",
    "pdh_pdl_retest_5m",
    "option_pdh_pdl_pullback",
)

TRAILING_SL_SLUGS = ("orb_30m", "orb_30m_adx", "spot_orb_30m", "spot_orb_30m_adx", "orb_1hr", "vwap_ema_pullback") + PLAYBOOK_5M_SLUGS


def is_clean_orb30_breakout_candle(bar: dict) -> bool:
    """
    ORB_30 breakout candle filter: requires a green body (close > open) and
    rejects candles whose wicks are larger than the candle body (total_wick > body).
    """
    try:
        o_px = float(bar["open"])
        h_px = float(bar["high"])
        l_px = float(bar["low"])
        c_px = float(bar["close"])
    except (KeyError, TypeError, ValueError):
        return False
    body = c_px - o_px
    if body <= 0.0:
        return False
    upper_wick = max(0.0, h_px - max(o_px, c_px))
    lower_wick = max(0.0, min(o_px, c_px) - l_px)
    total_wick = upper_wick + lower_wick
    return total_wick <= (body + 1e-6)


def resolve_orb30_sl_price(
    entry_price: float,
    candle_low: float,
    max_sl_pts: float = 10.0,
) -> tuple[float, float]:
    """
    ORB_30 stop-loss rule: breakout candle low OR max_sl_pts (default 10 pts),
    whichever gives the smaller SL risk from entry_price.
    """
    cap = float(max_sl_pts) if (max_sl_pts is not None and float(max_sl_pts) > 0) else 10.0
    low_px = round(max(0.05, float(candle_low)), 2)
    cap_sl_px = round(max(0.05, float(entry_price) - cap), 2)
    if 0.0 < (float(entry_price) - low_px) <= cap:
        sl_px = low_px
    else:
        sl_px = cap_sl_px
    eff_pts = round(max(0.05, float(entry_price) - sl_px), 2)
    return sl_px, eff_pts


def playbook_r_multiple(slug: str) -> float:
    return 2.0 if str(slug or "").strip() == "option_pdh_pdl_pullback" else 1.5


def playbook_risk_cap(slug: str, entry_price: float, atr14: float = 10.0) -> float | None:
    """
    Returns an option-premium & ATR proportional risk cap for minimum-loss playbook entries.
    """
    if str(slug or "").strip() != "option_pdh_pdl_pullback":
        return None
    safe_atr = max(4.0, float(atr14 or 10.0))
    return round(max(8.0, min(float(entry_price) * 0.075, 1.4 * safe_atr)), 2)


def resolve_playbook_risk_targets(
    entry_price: float,
    raw_sl_price: float,
    atr14: float = 10.0,
    target_pts: float = 0.0,
    sl_pts: float = 0.0,
    r_multiple: float = 1.5,
    max_risk_cap: float | None = None,
) -> tuple[float, float, float]:
    """
    Computes structural Swing-Low Stop-Loss and R-multiple Target (1.5R or 1:2R) for playbook strategies.
    Returns (target_price, sl_price, risk_pts).
    """
    safe_atr = max(4.0, float(atr14 or 10.0))
    if sl_pts is not None and float(sl_pts) > 0:
        sl_price = round(max(0.05, entry_price - float(sl_pts)), 2)
    else:
        raw_risk = entry_price - float(raw_sl_price or (entry_price - safe_atr))
        min_risk = max(3.0, round(0.45 * safe_atr, 2))
        max_risk = max(12.0, round(min(entry_price * 0.25, 2.2 * safe_atr), 2))
        if max_risk_cap is not None and float(max_risk_cap) > 0:
            min_risk = max(3.0, round(0.40 * safe_atr, 2))
            max_risk = max(min_risk, min(float(max_risk_cap), round(min(entry_price * 0.18, 1.8 * safe_atr), 2)))
        clamped_risk = min(max_risk, max(min_risk, raw_risk))
        sl_price = round(max(0.05, entry_price - clamped_risk), 2)
    risk_pts = round(max(1.0, entry_price - sl_price), 2)
    if target_pts is not None and float(target_pts) > 0:
        target_price = round(entry_price + float(target_pts), 2)
    else:
        target_price = round(entry_price + float(r_multiple) * risk_pts, 2)
    return target_price, sl_price, risk_pts


def calculate_iron_condor_charges(
    entry_legs: dict[str, float],
    exit_legs: dict[str, float],
    qty: int,
    brokerage_per_order: float = 20.0,
) -> dict:
    """
    Sums statutory F&O charges across all 4 Iron Condor legs:
      - Short legs (short_ce, short_pe): entered via SELL, exited via BUY
      - Hedge wing legs (wing_ce, wing_pe): entered via BUY, exited via SELL
    """
    short_ce_c = calculate_charges(exit_legs["short_ce"], entry_legs["short_ce"], qty, brokerage_per_order)
    short_pe_c = calculate_charges(exit_legs["short_pe"], entry_legs["short_pe"], qty, brokerage_per_order)
    wing_ce_c = calculate_charges(entry_legs["wing_ce"], exit_legs["wing_ce"], qty, brokerage_per_order)
    wing_pe_c = calculate_charges(entry_legs["wing_pe"], exit_legs["wing_pe"], qty, brokerage_per_order)
    legs_c = (short_ce_c, short_pe_c, wing_ce_c, wing_pe_c)
    return {
        "brokerage": round(sum(c["brokerage"] for c in legs_c), 2),
        "stt": round(sum(c["stt"] for c in legs_c), 2),
        "exchange_txn": round(sum(c["exchange_txn"] for c in legs_c), 2),
        "sebi": round(sum(c["sebi"] for c in legs_c), 2),
        "stamp": round(sum(c["stamp"] for c in legs_c), 2),
        "gst": round(sum(c["gst"] for c in legs_c), 2),
        "total": round(sum(c["total"] for c in legs_c), 2),
    }


def compute_trailing_sl(
    strategy_slug: str,
    entry_price: float,
    current_sl: float,
    peak_price: float,
    target_pts: float = 0.0,
    index_symbol: str = "NIFTY",
    risk_pts: float = 0.0,
    trail_mode: str | None = None,
    trail_trigger_pts: float | None = None,
    trail_dist_pts: float | None = None,
) -> float:
    """
    Monotonically raises stop-loss to protect favorable moves without premature whipsaw:
    - When explicit trail_trigger_pts > 0 is configured (editable on every strategy):
      once peak gain >= trail_trigger_pts, trails SL to max(entry + 2.0, peak - trail_dist_pts)
      when trail_dist_pts > 0, or locks Entry + 2.0 when trail_dist_pts == 0.
    - When trail_trigger_pts == 0 is explicitly set: disables fixed-pts trailing (keeps Auto R-trail on Playbook 5M).
    - When trail_trigger_pts is None (legacy default): uses built-in strategy trailing rules.
    Always monotonic: never lowers an existing stop-loss.
    """
    if entry_price <= 0 or peak_price <= entry_price:
        return round(float(current_sl or 0.0), 2)
    slug = str(trail_mode or strategy_slug or "").strip()
    gain = float(peak_price) - float(entry_price)
    new_sl = float(current_sl or 0.0)
    idx_up = str(index_symbol or "NIFTY").upper()

    if trail_trigger_pts is not None:
        trig_val = float(trail_trigger_pts or 0.0)
        dist_val = max(0.0, float(trail_dist_pts or 0.0))
        if trig_val > 0.0:
            if gain >= trig_val:
                candidate = (
                    max(float(entry_price) + 2.0, float(peak_price) - dist_val)
                    if dist_val > 0.0
                    else float(entry_price) + 2.0
                )
                if float(target_pts or 0.0) > 0:
                    candidate = min(candidate, float(entry_price) + float(target_pts) - 0.5)
                new_sl = max(new_sl, round(candidate, 2))
            return round(new_sl, 2)
        if slug not in PLAYBOOK_5M_SLUGS and slug != "vwap_ema_pullback":
            return round(new_sl, 2)

    if slug in ("orb_30m", "orb_30m_adx"):
        eff_tgt = float(target_pts) if float(target_pts or 0.0) > 0 else 30.0
        trig = max(14.0, round(eff_tgt * (26.0 / 30.0), 1))
        trail_dist = max(8.0, round(eff_tgt * 0.40, 1))
        if gain >= trig:
            candidate = max(float(entry_price) + 2.0, float(peak_price) - trail_dist)
            if float(target_pts or 0.0) > 0:
                candidate = min(candidate, float(entry_price) + float(target_pts) - 0.5)
            new_sl = max(new_sl, round(candidate, 2))
    elif slug in ("spot_orb_30m", "spot_orb_30m_adx", "orb_1hr"):
        eff_tgt = float(target_pts) if float(target_pts or 0.0) > 0 else 24.0
        trig = max(8.0, round(eff_tgt * (15.0 / 24.0), 1))
        trail_dist = max(4.0, round(eff_tgt * (10.0 / 24.0), 1))
        if gain >= trig:
            candidate = max(float(entry_price) + 2.0, float(peak_price) - trail_dist)
            if float(target_pts or 0.0) > 0:
                candidate = min(candidate, float(entry_price) + float(target_pts) - 0.5)
            new_sl = max(new_sl, round(candidate, 2))
    elif slug == "vwap_ema_pullback":
        default_tgt = 25.0 if idx_up == "SENSEX" else 11.0
        eff_tgt = float(target_pts) if float(target_pts or 0.0) > 0 else default_tgt
        be_trig = max(3.5, round(eff_tgt * 0.59, 1))
        be_lock = 3.0 if idx_up == "SENSEX" else 1.5
        if gain >= be_trig:
            candidate = float(entry_price) + be_lock
            new_sl = max(new_sl, round(candidate, 2))
    elif slug == "option_pdh_pdl_pullback":
        eff_risk = float(risk_pts) if float(risk_pts or 0.0) > 0 else (
            round(float(target_pts) / 2.0, 2) if float(target_pts or 0.0) > 0 else 0.0
        )
        if eff_risk > 0 and gain >= 0.80 * eff_risk:
            be_lock = round(max(1.0, 0.12 * eff_risk), 2)
            candidate = float(entry_price) + be_lock
            if gain >= 1.05 * eff_risk:
                candidate = max(candidate, round(float(entry_price) + max(1.5, 0.35 * eff_risk), 2))
            if gain >= 1.40 * eff_risk:
                candidate = max(candidate, round(float(peak_price) - 0.50 * eff_risk, 2))
            if float(target_pts or 0.0) > 0:
                candidate = min(candidate, float(entry_price) + float(target_pts) - 0.5)
            new_sl = max(new_sl, round(candidate, 2))
    elif slug in PLAYBOOK_5M_SLUGS:
        eff_risk = float(risk_pts) if float(risk_pts or 0.0) > 0 else (
            round(float(target_pts) / 1.5, 2) if float(target_pts or 0.0) > 0 else 0.0
        )
        if eff_risk > 0 and gain >= eff_risk:
            be_lock = round(max(1.0, 0.15 * eff_risk), 2)
            candidate = float(entry_price) + be_lock
            if gain >= 1.25 * eff_risk:
                candidate = max(candidate, round(float(peak_price) - 0.5 * eff_risk, 2))
            if float(target_pts or 0.0) > 0:
                candidate = min(candidate, float(entry_price) + float(target_pts) - 0.5)
            new_sl = max(new_sl, round(candidate, 2))

    return round(new_sl, 2)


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
        "ema20": indicators.get("ema20", [])[: idx_bar + 1],
        "ema21": indicators.get("ema21", [])[: idx_bar + 1],
        "vwap": indicators.get("vwap", [])[: idx_bar + 1],
        "rsi14": indicators.get("rsi14", [])[: idx_bar + 1],
        "vol_sma20": indicators.get("vol_sma20", [])[: idx_bar + 1],
        "bb_upper": indicators.get("bb_upper", [])[: idx_bar + 1],
        "bb_mid": indicators.get("bb_mid", [])[: idx_bar + 1],
        "bb_lower": indicators.get("bb_lower", [])[: idx_bar + 1],
        "bb_width": indicators.get("bb_width", [])[: idx_bar + 1],
        "supertrend": indicators.get("supertrend", [])[: idx_bar + 1],
        "supertrend_dir": indicators.get("supertrend_dir", [])[: idx_bar + 1],
        "adx": indicators.get("adx", [])[: idx_bar + 1],
        "plus_di": indicators.get("plus_di", [])[: idx_bar + 1],
        "minus_di": indicators.get("minus_di", [])[: idx_bar + 1],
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
        "option_or_high": indicators.get("option_or_high"),
        "option_or_low": indicators.get("option_or_low"),
        "orb_30m_high": indicators.get("orb_30m_high"),
        "orb_1hr_high": indicators.get("orb_1hr_high"),
        "spot_orb_30m_high": indicators.get("spot_orb_30m_high"),
        "spot_orb_30m_low": indicators.get("spot_orb_30m_low"),
        "spot_candles": indicators.get("spot_candles", []),
        "spot_pdh": indicators.get("spot_pdh"),
        "spot_pdl": indicators.get("spot_pdl"),
        "spot_vwap": indicators.get("spot_vwap", [])[: idx_bar + 1],
        "spot_rsi14": indicators.get("spot_rsi14", [])[: idx_bar + 1],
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
            "target_price": res.get("target_price"),
            "risk_pts": res.get("risk_pts"),
            "trail_mode": res.get("trail_mode"),
        }
    return None


def _adx_vol_gate_at(
    indicators: dict,
    option_candles: list[dict],
    bar_idx: int,
    min_adx: float = 20.0,
    preferred_adx: float = 25.0,
    min_vol_mult: float = 1.2,
) -> tuple[bool, float, float, float, bool, str, float]:
    adx_s = indicators.get("adx") or []
    pdi_s = indicators.get("plus_di") or []
    mdi_s = indicators.get("minus_di") or []
    vol_sma_s = indicators.get("vol_sma20") or []
    if bar_idx < 0 or bar_idx >= min(len(adx_s), len(pdi_s), len(mdi_s), len(option_candles)):
        return False, 0.0, 0.0, 0.0, False, "", 0.0
    adx_v = float(adx_s[bar_idx])
    pdi_v = float(pdi_s[bar_idx])
    mdi_v = float(mdi_s[bar_idx])
    vol_v = float(option_candles[bar_idx].get("volume") or 0.0)
    vsma_v = float(vol_sma_s[bar_idx]) if bar_idx < len(vol_sma_s) else 0.0
    vol_ratio = (vol_v / vsma_v) if vsma_v > 0.0 else 0.0
    vol_ok = vsma_v > 0.0 and vol_v >= (min_vol_mult * vsma_v)
    ok = adx_v >= min_adx and pdi_v > mdi_v and vol_ok
    pref = ok and adx_v >= preferred_adx
    tag = (
        f"ADX(4,14) {adx_v:.1f} ({'Pref >=25' if pref else 'Min >=20'}) · +DI {pdi_v:.1f} > -DI {mdi_v:.1f} · Vol {vol_ratio:.1f}x"
        if ok
        else ""
    )
    bonus = (100.0 + adx_v) if pref else (adx_v if ok else 0.0)
    return ok, adx_v, pdi_v, mdi_v, pref, tag, bonus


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
            tf_label = str((params or {}).get("timeframe") or ("15m" if slug == "orm_breakout_15m" else "5m"))
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": f"{tf_label} close ({prev['close']:.2f}) > 09:15 High ({orb_915_high:.2f}) -> enter following candle",
                "strength": prev["close"] - orb_915_high,
            }
        return None

    if slug in ("nifty_breakout_bot", "nifty_breakout_bot_adx"):
        orb_high = indicators.get("orb_930_high")
        orb_idx = int(indicators.get("orb_930_idx", 3))
        if orb_idx < 0 or not orb_high or idx_bar < orb_idx + 2:
            return None
        before_prev = option_candles[idx_bar - 2]
        if slug == "nifty_breakout_bot_adx":
            min_adx = float((params or {}).get("min_adx") or 20.0)
            pref_adx = float((params or {}).get("preferred_adx") or 25.0)
            min_vol_mult = float((params or {}).get("min_vol_mult") or 1.2)
            ok_now, _, _, _, _, adx_tag, adx_bonus = _adx_vol_gate_at(
                indicators, option_candles, idx_bar - 1, min_adx, pref_adx, min_vol_mult
            )
            ok_prev, *_ = _adx_vol_gate_at(
                indicators, option_candles, idx_bar - 2, min_adx, pref_adx, min_vol_mult
            )
            price_now = prev["close"] > orb_high
            price_prev = ((idx_bar - 1) > (orb_idx + 1)) and before_prev["close"] > orb_high
            if price_now and ok_now and not (price_prev and ok_prev):
                tf_label = str((params or {}).get("timeframe") or "5m")
                return {
                    "side": "BUY",
                    "entry_at": "open",
                    "reason": f"{tf_label} close ({prev['close']:.2f}) > 09:30 High ({orb_high:.2f}) · {adx_tag} -> enter following candle",
                    "strength": (prev["close"] - orb_high) + adx_bonus,
                }
            return None
        if prev["close"] > orb_high and ((idx_bar - 1) == orb_idx + 1 or before_prev["close"] <= orb_high):
            tf_label = str((params or {}).get("timeframe") or "5m")
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": f"{tf_label} close ({prev['close']:.2f}) > 09:30 High ({orb_high:.2f}) -> enter following candle",
                "strength": prev["close"] - orb_high,
            }
        return None

    if slug in ("orb_30m", "orb_30m_adx"):
        orb_30m_high = indicators.get("orb_30m_high")
        if not orb_30m_high or idx_bar < 2:
            return None
        before_prev = option_candles[idx_bar - 2]
        prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
        before_hhmm = str(before_prev.get("hhmm") or str(before_prev.get("time", "")).split(" ")[-1])
        # Wait until the 1st 30m candle (09:15–09:45) has completely closed before checking breakout close
        if prev_hhmm < "09:45":
            return None
        cand_now = prev["close"] > orb_30m_high and is_clean_orb30_breakout_candle(prev)
        cand_prev = (
            before_hhmm >= "09:45"
            and before_prev["close"] > orb_30m_high
            and is_clean_orb30_breakout_candle(before_prev)
        )
        if slug == "orb_30m_adx":
            min_adx = float((params or {}).get("min_adx") or 20.0)
            pref_adx = float((params or {}).get("preferred_adx") or 25.0)
            min_vol_mult = float((params or {}).get("min_vol_mult") or 1.2)
            ok_now, _, _, _, _, adx_tag, adx_bonus = _adx_vol_gate_at(
                indicators, option_candles, idx_bar - 1, min_adx, pref_adx, min_vol_mult
            )
            ok_prev, *_ = _adx_vol_gate_at(
                indicators, option_candles, idx_bar - 2, min_adx, pref_adx, min_vol_mult
            )
            triggered = cand_now and ok_now and not (cand_prev and ok_prev)
            suffix = f" · {adx_tag}"
        else:
            triggered = cand_now and not cand_prev
            adx_bonus = 0.0
            suffix = ""
        if triggered:
            sl_low = round(max(0.05, float(prev["low"])), 2)
            tf_label = str((params or {}).get("timeframe") or "5m")
            raw_param_sl = float((params or {}).get("sl_pts") or 0.0)
            sl_cap_pts = raw_param_sl if raw_param_sl > 0 else 10.0
            param_tgt_pts = float((params or {}).get("target_pts") or 30.0)
            eff_trig = max(14.0, round(param_tgt_pts * (26.0 / 30.0), 1))
            ref_entry = float(cur.get("open") or prev["close"])
            eff_sl_px, eff_sl_pts = resolve_orb30_sl_price(ref_entry, sl_low, sl_cap_pts)
            sl_src = "Low" if abs(eff_sl_px - sl_low) < 0.01 else f"-{sl_cap_pts:.0f} cap"
            return {
                "side": "BUY",
                "entry_at": "open",
                "sl_price": eff_sl_px,
                "sl_candle_low": sl_low,
                "sl_mode": "CANDLE_LOW_OR_PTS",
                "reason": (
                    f"{tf_label} close ({prev['close']:.2f}) > 30m High ({orb_30m_high:.2f}) · clean body{suffix} -> "
                    f"enter next candle · SL {eff_sl_px:.2f} (-{eff_sl_pts:.1f} pts, {sl_src}) · Trail @+{eff_trig:.0f} -> +{param_tgt_pts:.0f} TGT"
                ),
                "strength": (prev["close"] - orb_30m_high) + adx_bonus,
            }
        return None

    if slug in ("spot_orb_30m", "spot_orb_30m_adx"):
        spot_hi = indicators.get("spot_orb_30m_high")
        spot_lo = indicators.get("spot_orb_30m_low")
        spot_bars = indicators.get("spot_candles") or []
        if not spot_hi or not spot_lo or idx_bar < 2 or len(spot_bars) < 2:
            return None
        prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
        if prev_hhmm < "09:45":
            return None
        sp_idx = -1
        for k, sb in enumerate(spot_bars):
            sb_hhmm = str(sb.get("hhmm") or str(sb.get("time", "")).split(" ")[-1])
            if sb_hhmm == prev_hhmm:
                sp_idx = k
                break
        if sp_idx < 0 and (idx_bar - 1) < len(spot_bars):
            sp_idx = idx_bar - 1
        if sp_idx < 1 or sp_idx >= len(spot_bars):
            return None
        sp_prev = spot_bars[sp_idx]
        sp_before = spot_bars[sp_idx - 1]
        sp_before_hhmm = str(sp_before.get("hhmm") or str(sp_before.get("time", "")).split(" ")[-1])
        opt_type_hint = str((params or {}).get("option_type") or "").upper()
        tf_label = str((params or {}).get("timeframe") or "5m")
        param_tgt_pts = float((params or {}).get("target_pts") or 24.0)
        param_sl_pts = float((params or {}).get("sl_pts") or 10.0)
        eff_trig = max(8.0, round(param_tgt_pts * (15.0 / 24.0), 1))

        sp_prev_close = float(sp_prev["close"])
        sp_prev_open = float(sp_prev["open"])
        sp_before_close = float(sp_before["close"])
        sp_before_open = float(sp_before["open"])
        spot_hi_v = float(spot_hi)
        spot_lo_v = float(spot_lo)

        if slug == "spot_orb_30m_adx":
            min_adx = float((params or {}).get("min_adx") or 20.0)
            pref_adx = float((params or {}).get("preferred_adx") or 25.0)
            min_vol_mult = float((params or {}).get("min_vol_mult") or 1.2)
            ok_now, _, _, _, _, adx_tag, adx_bonus = _adx_vol_gate_at(
                indicators, option_candles, idx_bar - 1, min_adx, pref_adx, min_vol_mult
            )
            ok_prev, *_ = _adx_vol_gate_at(
                indicators, option_candles, idx_bar - 2, min_adx, pref_adx, min_vol_mult
            )
            suffix = f" · {adx_tag}"
        else:
            ok_now = True
            ok_prev = True
            adx_bonus = 0.0
            suffix = ""

        ce_now = (sp_prev_close > spot_hi_v and sp_prev_close > sp_prev_open) and ok_now
        ce_prev_same = (
            sp_before_hhmm >= "09:45"
            and sp_before_close > spot_hi_v
            and sp_before_close > sp_before_open
            and ok_prev
        )
        if ce_now and not ce_prev_same and opt_type_hint in ("", "CE"):
            return {
                "side": "BUY",
                "option_type": "CE",
                "entry_at": "open",
                "reason": (
                    f"Spot {tf_label} Green ({sp_prev_close:.2f}) > 30m High ({spot_hi_v:.2f}){suffix} -> "
                    f"Buy ITM1 CE · +{param_tgt_pts:.0f} TGT / -{param_sl_pts:.0f} SL · Trail @+{eff_trig:.0f}"
                ),
                "strength": (sp_prev_close - spot_hi_v) + adx_bonus,
            }

        pe_now = (sp_prev_close < spot_lo_v and sp_prev_close < sp_prev_open) and ok_now
        pe_prev_same = (
            sp_before_hhmm >= "09:45"
            and sp_before_close < spot_lo_v
            and sp_before_close < sp_before_open
            and ok_prev
        )
        if pe_now and not pe_prev_same and opt_type_hint in ("", "PE"):
            return {
                "side": "BUY",
                "option_type": "PE",
                "entry_at": "open",
                "reason": (
                    f"Spot {tf_label} Red ({sp_prev_close:.2f}) < 30m Low ({spot_lo_v:.2f}){suffix} -> "
                    f"Buy ITM1 PE · +{param_tgt_pts:.0f} TGT / -{param_sl_pts:.0f} SL · Trail @+{eff_trig:.0f}"
                ),
                "strength": (spot_lo_v - sp_prev_close) + adx_bonus,
            }
        return None

    if slug == "orb_1hr":
        orb_1hr_high = indicators.get("orb_1hr_high")
        if not orb_1hr_high or idx_bar < 2:
            return None
        before_prev = option_candles[idx_bar - 2]
        prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
        before_hhmm = str(before_prev.get("hhmm") or str(before_prev.get("time", "")).split(" ")[-1])
        # Wait until the 1st 1-hour candle (09:15–10:15 IST) on the option chart has closed
        if prev_hhmm < "10:15":
            return None
        h_1hr = float(orb_1hr_high)

        def _body_breakout_50(bar: dict) -> bool:
            o_px = float(bar["open"])
            c_px = float(bar["close"])
            body = c_px - o_px
            if body <= 0.0 or c_px <= h_1hr:
                return False
            body_above = c_px - max(o_px, h_1hr)
            return (body_above + 1e-6) >= 0.50 * body

        cond_now = _body_breakout_50(prev)
        cond_prev = (before_hhmm >= "10:15") and _body_breakout_50(before_prev)
        if cond_now and not cond_prev:
            tf_label = str((params or {}).get("timeframe") or "5m")
            param_tgt_pts = float((params or {}).get("target_pts") or 24.0)
            param_sl_pts = float((params or {}).get("sl_pts") or 10.0)
            eff_trig = max(8.0, round(param_tgt_pts * (15.0 / 24.0), 1))
            p_open = float(prev["open"])
            p_close = float(prev["close"])
            body_pct = min(100.0, max(0.0, ((p_close - max(p_open, h_1hr)) / max(1e-6, p_close - p_open)) * 100.0))
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": (
                    f"{tf_label} Green {body_pct:.0f}% body ({p_close:.2f}) > 1hr High ({h_1hr:.2f}) -> "
                    f"enter next candle · +{param_tgt_pts:.0f} TGT / -{param_sl_pts:.0f} SL · Trail @+{eff_trig:.0f}"
                ),
                "strength": p_close - h_1hr,
            }
        return None

    if slug == "vwap_ema_pullback":
        if idx_bar < 4:
            return None
        ema9 = indicators.get("ema9") or []
        ema21 = indicators.get("ema21") or []
        vwap = indicators.get("vwap") or []
        p_idx = idx_bar - 1
        if p_idx < 1 or p_idx >= len(ema9) or p_idx >= len(ema21) or p_idx >= len(vwap):
            return None
        before_prev = option_candles[idx_bar - 2]
        prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
        if prev_hhmm < "09:45":
            return None
        e9 = float(ema9[p_idx])
        e21 = float(ema21[p_idx])
        vw = float(vwap[p_idx])
        e9_prev = float(ema9[p_idx - 1])
        if (
            e9 > e21
            and e9 > e9_prev
            and prev["close"] > vw
            and prev["close"] > e9
            and prev["close"] > prev["open"]
            and min(prev["low"], before_prev["low"]) <= vw
            and prev["close"] > before_prev["high"]
        ):
            tf_label = str((params or {}).get("timeframe") or "15m")
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": f"{tf_label} VWAP ({vw:.2f}) pullback reclaim · EMA9 ({e9:.2f}) > EMA21 ({e21:.2f}) · Trail BE+1.5 @+6.5 -> +11 TGT",
                "strength": (prev["close"] - vw) + (e9 - e21),
            }
        return None

    if slug in PLAYBOOK_5M_SLUGS:
        if idx_bar < 4:
            return None
        p_idx = idx_bar - 1
        before_prev = option_candles[idx_bar - 2]
        prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
        cur_hhmm = str(cur.get("hhmm") or str(cur.get("time", "")).split(" ")[-1])
        # Observe 09:15–09:30; take entries strictly 09:30–14:30 IST
        if prev_hhmm < "09:30" or prev_hhmm >= "14:30" or cur_hhmm >= "14:30":
            return None

        atr_series = indicators.get("atr14_series") or []
        atr_p = float(atr_series[p_idx]) if p_idx < len(atr_series) and atr_series[p_idx] else float(indicators.get("atr14") or 10.0)
        atr_p = max(3.0, atr_p)
        entry_ref = float(cur.get("open") or prev["close"])
        t_pts = float((params or {}).get("target_pts") or 0.0)
        s_pts = float((params or {}).get("sl_pts") or 0.0)
        p_range = float(prev["high"]) - float(prev["low"])

        if slug == "ema9_ema20_vwap_rsi_5m":
            ema9 = indicators.get("ema9") or []
            ema20 = indicators.get("ema20") or indicators.get("ema21") or []
            vwap = indicators.get("vwap") or []
            rsi14 = indicators.get("rsi14") or []
            if min(len(ema9), len(ema20), len(vwap), len(rsi14)) <= p_idx or p_idx < 3:
                return None
            # Reject sideways chop where EMA9 and EMA20 repeatedly cross (>= 3 crosses in last 8 bars)
            cross_w = max(1, p_idx - 7)
            crosses = sum(
                1
                for k in range(cross_w, p_idx + 1)
                if (ema9[k] > ema20[k]) != (ema9[k - 1] > ema20[k - 1])
            )
            if crosses >= 3:
                return None
            # Skip unusually large exhaustion breakout bars
            if p_range > 2.4 * atr_p:
                return None
            e9, e20, vw, r_val = float(ema9[p_idx]), float(ema20[p_idx]), float(vwap[p_idx]), float(rsi14[p_idx])
            if not (
                e9 > e20
                and e9 > float(ema9[p_idx - 1])
                and e20 >= float(ema20[p_idx - 1])
                and float(prev["close"]) > vw
                and 55.0 < r_val < 75.0
                and float(prev["close"]) > float(prev["open"])
                and float(prev["close"]) > float(before_prev["high"])
            ):
                return None
            lb_start = max(0, p_idx - 4)
            pb_bars = option_candles[lb_start:p_idx]
            touched_ema = any(
                float(option_candles[k]["low"]) <= max(float(ema9[k]), float(ema20[k])) * 1.004
                and float(option_candles[k]["close"]) >= float(ema20[k]) * 0.99
                for k in range(lb_start, p_idx)
            )
            if not touched_ema or not pb_bars:
                return None
            swing_lo = min(float(c["low"]) for c in option_candles[lb_start : p_idx + 1]) - 0.1 * atr_p
            if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
                return None
            tgt_p, sl_p, r_pts = resolve_playbook_risk_targets(entry_ref, swing_lo, atr_p, t_pts, s_pts)
            return {
                "side": "BUY",
                "entry_at": "open",
                "sl_price": sl_p,
                "target_price": tgt_p,
                "risk_pts": r_pts,
                "reason": f"EMA9 ({e9:.2f}) > EMA20 ({e20:.2f}) & VWAP ({vw:.2f}) pullback · RSI {r_val:.1f} · SL {sl_p:.2f} · 1.5R {tgt_p:.2f}",
                "strength": (float(prev["close"]) - vw) + (r_val - 55.0) * 0.4,
            }

        if slug == "option_orb_retest_5m":
            or_hi = indicators.get("option_or_high")
            or_lo = indicators.get("option_or_low")
            vwap = indicators.get("vwap") or []
            vol_sma20 = indicators.get("vol_sma20") or []
            if not or_hi or or_lo is None or min(len(vwap), len(vol_sma20)) <= p_idx or p_idx < 5:
                return None
            if prev_hhmm < "09:40":
                return None
            # Skip extremely wide 09:15–09:30 opening range
            if (float(or_hi) - float(or_lo)) > 3.0 * atr_p:
                return None
            # Verify prior breakout close above Option ORH with Volume >= SMA20 & Close > VWAP
            prior_bo_idx = -1
            for k in range(max(0, p_idx - 8), p_idx):
                k_hhmm = str(option_candles[k].get("hhmm") or str(option_candles[k].get("time", "")).split(" ")[-1])
                if k_hhmm < "09:30":
                    continue
                if (
                    float(option_candles[k]["close"]) > float(or_hi)
                    and float(option_candles[k]["close"]) > float(vwap[k])
                    and float(option_candles[k].get("volume") or 0.0) >= float(vol_sma20[k]) * 0.95
                ):
                    prior_bo_idx = k
            if prior_bo_idx < 0:
                return None
            # Verify retest after breakout held above ORH (wick dipped towards ORH without failing back below ORL/ORH)
            retest_bars = option_candles[prior_bo_idx + 1 : p_idx + 1]
            if not retest_bars:
                return None
            retest_held = any(
                float(b["low"]) <= float(or_hi) * 1.018 and float(b["close"]) >= float(or_hi) * 0.992
                for b in retest_bars
            )
            vw = float(vwap[p_idx])
            if not (
                retest_held
                and float(prev["close"]) > float(prev["open"])
                and float(prev["close"]) > float(or_hi)
                and float(prev["close"]) > vw
                and float(prev["close"]) > float(before_prev["high"])
            ):
                return None
            swing_lo = min(float(b["low"]) for b in retest_bars)
            if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
                return None
            tgt_p, sl_p, r_pts = resolve_playbook_risk_targets(entry_ref, swing_lo, atr_p, t_pts, s_pts)
            return {
                "side": "BUY",
                "entry_at": "open",
                "sl_price": sl_p,
                "target_price": tgt_p,
                "risk_pts": r_pts,
                "reason": f"Option ORH ({float(or_hi):.2f}) breakout + retest hold > VWAP ({vw:.2f}) · SL {sl_p:.2f} · 1.5R {tgt_p:.2f}",
                "strength": (float(prev["close"]) - float(or_hi)) + max(0.0, float(prev["close"]) - vw),
            }

        if slug == "supertrend_ema_rsi_5m":
            st_dir = indicators.get("supertrend_dir") or []
            st_line = indicators.get("supertrend") or []
            ema20 = indicators.get("ema20") or indicators.get("ema21") or []
            rsi14 = indicators.get("rsi14") or []
            if min(len(st_dir), len(st_line), len(ema20), len(rsi14)) <= p_idx or p_idx < 4:
                return None
            # Reject repeated Supertrend colour flips (>= 3 flips in last 8 bars)
            flip_start = max(1, p_idx - 7)
            flips = sum(1 for k in range(flip_start, p_idx + 1) if st_dir[k] != st_dir[k - 1])
            if flips >= 3:
                return None
            e20, r_val, st_val = float(ema20[p_idx]), float(rsi14[p_idx]), float(st_line[p_idx])
            if not (
                int(st_dir[p_idx]) == 1
                and float(prev["close"]) > e20
                and e20 >= float(ema20[p_idx - 1]) * 0.999
                and r_val > 55.0
                and float(prev["close"]) > float(prev["open"])
                and float(prev["close"]) > float(before_prev["high"])
            ):
                return None
            lb_start = max(0, p_idx - 4)
            pb_held = any(
                float(option_candles[k]["low"]) <= max(float(ema20[k]), float(st_line[k])) * 1.008
                for k in range(lb_start, p_idx + 1)
            )
            if not pb_held and int(st_dir[p_idx - 1]) == 1:
                return None
            swing_lo = min(float(c["low"]) for c in option_candles[lb_start : p_idx + 1])
            raw_sl = max(swing_lo, st_val) if st_val < entry_ref - 2.0 else swing_lo
            if (entry_ref - raw_sl) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
                return None
            tgt_p, sl_p, r_pts = resolve_playbook_risk_targets(entry_ref, raw_sl, atr_p, t_pts, s_pts)
            return {
                "side": "BUY",
                "entry_at": "open",
                "sl_price": sl_p,
                "target_price": tgt_p,
                "risk_pts": r_pts,
                "reason": f"Supertrend(10,3) Green ({st_val:.2f}) + EMA20 ({e20:.2f}) + RSI {r_val:.1f} · SL {sl_p:.2f} · 1.5R {tgt_p:.2f}",
                "strength": (float(prev["close"]) - e20) + (r_val - 55.0) * 0.4,
            }

        if slug == "pdh_pdl_retest_5m":
            spot_pdh = indicators.get("spot_pdh")
            spot_pdl = indicators.get("spot_pdl")
            spot_bars = indicators.get("spot_candles") or []
            spot_vwap = indicators.get("spot_vwap") or []
            spot_rsi = indicators.get("spot_rsi14") or []
            ema9 = indicators.get("ema9") or []
            ema20 = indicators.get("ema20") or indicators.get("ema21") or []
            vwap = indicators.get("vwap") or []
            rsi14 = indicators.get("rsi14") or []
            if not (spot_pdh and spot_pdl and spot_bars and spot_vwap and spot_rsi):
                return None
            if min(len(ema9), len(ema20), len(vwap), len(rsi14)) <= p_idx or p_idx < 5:
                return None

            # Align spot completed candle to option candle timestamp/hhmm
            sp_idx = -1
            for k, sb in enumerate(spot_bars):
                if (sb.get("hhmm") or str(sb.get("time", "")).split(" ")[-1]) == prev_hhmm:
                    sp_idx = k
                    break
            if sp_idx < 0 and p_idx < len(spot_bars):
                sp_idx = p_idx
            if sp_idx < 3 or sp_idx >= len(spot_vwap) or sp_idx >= len(spot_rsi):
                return None

            opt_type_hint = str((params or {}).get("option_type") or "").upper()
            sp_start = max(0, sp_idx - 8)
            spot_ce_ok = False
            spot_pe_ok = False
            if opt_type_hint in ("", "CE"):
                ce_bo_bars = [
                    k
                    for k in range(sp_start, sp_idx)
                    if float(spot_bars[k]["close"]) > float(spot_pdh)
                    and float(spot_bars[k]["close"]) > float(spot_bars[k]["open"])
                ]
                if ce_bo_bars:
                    bo_k = ce_bo_bars[-1]
                    retest_spot = spot_bars[bo_k + 1 : sp_idx + 1]
                    spot_ce_ok = (
                        any(float(b["low"]) <= float(spot_pdh) * 1.0015 and float(b["close"]) >= float(spot_pdh) * 0.999 for b in retest_spot)
                        and float(spot_bars[sp_idx]["close"]) > float(spot_vwap[sp_idx])
                        and float(spot_rsi[sp_idx]) > 55.0
                    )
            if opt_type_hint in ("", "PE"):
                pe_bo_bars = [
                    k
                    for k in range(sp_start, sp_idx)
                    if float(spot_bars[k]["close"]) < float(spot_pdl)
                    and float(spot_bars[k]["close"]) < float(spot_bars[k]["open"])
                ]
                if pe_bo_bars:
                    bo_k = pe_bo_bars[-1]
                    retest_spot = spot_bars[bo_k + 1 : sp_idx + 1]
                    spot_pe_ok = (
                        any(float(b["high"]) >= float(spot_pdl) * 0.9985 and float(b["close"]) <= float(spot_pdl) * 1.001 for b in retest_spot)
                        and float(spot_bars[sp_idx]["close"]) < float(spot_vwap[sp_idx])
                        and float(spot_rsi[sp_idx]) < 45.0
                    )

            chosen_dir = ""
            if opt_type_hint == "CE" and spot_ce_ok:
                chosen_dir = "CE"
            elif opt_type_hint == "PE" and spot_pe_ok:
                chosen_dir = "PE"
            elif opt_type_hint == "" and (spot_ce_ok or spot_pe_ok):
                chosen_dir = "CE" if spot_ce_ok else "PE"
            if not chosen_dir:
                return None

            # Option-chart confirmation (Page 12 correction: BOTH CE & PE buying require bullish premium momentum)
            e9, e20, vw, r_val = float(ema9[p_idx]), float(ema20[p_idx]), float(vwap[p_idx]), float(rsi14[p_idx])
            win_lo_recent = min(float(c["low"]) for c in option_candles[max(0, p_idx - 2) : p_idx + 1])
            win_lo_earlier = min(float(c["low"]) for c in option_candles[max(0, p_idx - 6) : max(1, p_idx - 2)])
            higher_low = win_lo_recent >= win_lo_earlier * 0.998
            if not (
                float(prev["close"]) > vw
                and e9 > e20
                and r_val > 55.0
                and higher_low
                and float(prev["close"]) > float(prev["open"])
                and float(prev["close"]) > float(before_prev["high"])
            ):
                return None

            swing_lo = win_lo_recent
            if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
                return None
            tgt_p, sl_p, r_pts = resolve_playbook_risk_targets(entry_ref, swing_lo, atr_p, t_pts, s_pts)
            lvl_lbl = f"PDH {float(spot_pdh):.1f}" if chosen_dir == "CE" else f"PDL {float(spot_pdl):.1f}"
            return {
                "side": "BUY",
                "option_type": chosen_dir,
                "entry_at": "open",
                "sl_price": sl_p,
                "target_price": tgt_p,
                "risk_pts": r_pts,
                "reason": f"Spot {lvl_lbl} retest + {chosen_dir} Opt VWAP/EMA9>20/RSI {r_val:.1f} · SL {sl_p:.2f} · 1.5R {tgt_p:.2f}",
                "strength": (float(prev["close"]) - vw) + (r_val - 55.0) * 0.4,
            }

        if slug == "option_pdh_pdl_pullback":
            pdh = indicators.get("pdh")
            pdl = indicators.get("pdl")
            vwap = indicators.get("vwap") or []
            rsi14 = indicators.get("rsi14") or []
            ema9 = indicators.get("ema9") or []
            ema20 = indicators.get("ema20") or indicators.get("ema21") or []
            vol_sma20 = indicators.get("vol_sma20") or []
            if not (pdh and pdl) or float(pdh) <= float(pdl):
                return None
            if min(len(vwap), len(rsi14), len(ema9), len(ema20), len(vol_sma20)) <= p_idx or p_idx < 4:
                return None
            pdh_v = float(pdh)
            pdl_v = float(pdl)
            # Reject oversized spike bars and sideways EMA chop
            if p_range > 2.2 * atr_p:
                return None
            cross_w = max(1, p_idx - 7)
            crosses = sum(
                1
                for k in range(cross_w, p_idx + 1)
                if (ema9[k] > ema20[k]) != (ema9[k - 1] > ema20[k - 1])
            )
            if crosses >= 3:
                return None
            vw = float(vwap[p_idx])
            r_val = float(rsi14[p_idx])
            r_prev = float(rsi14[p_idx - 1])
            e9 = float(ema9[p_idx])
            e20 = float(ema20[p_idx])
            # Precision confluence: Option Close > VWAP, EMA9 > EMA20 & rising, RSI 55..70 & rising, higher-low structure, bullish bar clearing prior high
            if not (
                float(prev["close"]) > vw
                and e9 > e20
                and e9 > float(ema9[p_idx - 1])
                and 55.0 <= r_val <= 70.0
                and r_val > r_prev
                and float(prev["close"]) > float(prev["open"])
                and float(prev["close"]) > float(before_prev["high"])
            ):
                return None
            win_lo_rec = min(float(c["low"]) for c in option_candles[max(0, p_idx - 2) : p_idx + 1])
            win_lo_ear = min(float(c["low"]) for c in option_candles[max(0, p_idx - 6) : max(1, p_idx - 2)])
            if win_lo_rec < win_lo_ear * 0.996:
                return None

            setup_label = ""
            swing_lo = None
            lb_start = max(0, p_idx - 8)

            # Setup 3: PDH Breakout + Retest (Direct Option Chart)
            pdh_bo_bars = [
                k
                for k in range(lb_start, p_idx)
                if float(option_candles[k]["close"]) > pdh_v
                and float(option_candles[k]["close"]) > float(option_candles[k]["open"])
                and (k == 0 or float(option_candles[k - 1]["close"]) <= pdh_v * 1.004)
                and float(option_candles[k].get("volume") or 0.0) >= float(vol_sma20[k])
            ]
            if pdh_bo_bars:
                bo_k = pdh_bo_bars[-1]
                retest_bars = option_candles[bo_k + 1 : p_idx + 1]
                if (
                    retest_bars
                    and any(float(b["low"]) <= pdh_v * 1.018 for b in retest_bars)
                    and all(float(b["close"]) >= pdh_v * 0.994 for b in retest_bars)
                    and float(prev["close"]) > pdh_v
                ):
                    setup_label = f"PDH ({pdh_v:.2f}) Breakout + Retest"
                    swing_lo = min(float(b["low"]) for b in retest_bars) - 0.05 * atr_p

            # Setup 2: PDL Breakout + Retest (Direct Option Chart)
            if not setup_label:
                pdl_bo_bars = [
                    k
                    for k in range(lb_start, p_idx)
                    if float(option_candles[k]["close"]) > pdl_v
                    and float(option_candles[k]["close"]) > float(option_candles[k]["open"])
                    and (k == 0 or float(option_candles[k - 1]["close"]) <= pdl_v * 1.004)
                    and float(option_candles[k].get("volume") or 0.0) >= float(vol_sma20[k])
                ]
                if pdl_bo_bars:
                    bo_k = pdl_bo_bars[-1]
                    retest_bars = option_candles[bo_k + 1 : p_idx + 1]
                    if (
                        retest_bars
                        and any(float(b["low"]) <= pdl_v * 1.018 for b in retest_bars)
                        and all(float(b["close"]) >= pdl_v * 0.994 for b in retest_bars)
                        and float(prev["close"]) > pdl_v
                        and float(prev["close"]) < pdh_v * 1.01
                    ):
                        setup_label = f"PDL ({pdl_v:.2f}) Breakout + Retest"
                        swing_lo = min(float(b["low"]) for b in retest_bars) - 0.05 * atr_p

            # Setup 1: PDL Support Bounce (Direct Option Chart)
            if not setup_label:
                sb_start = max(0, p_idx - 5)
                sb_bars = option_candles[sb_start : p_idx + 1]
                deep_break = any(float(b["close"]) < pdl_v * 0.99 for b in sb_bars)
                if (
                    sb_bars
                    and not deep_break
                    and any(float(b["low"]) <= pdl_v * 1.015 for b in sb_bars)
                    and float(prev["close"]) > pdl_v
                ):
                    setup_label = f"PDL ({pdl_v:.2f}) Support Bounce"
                    swing_lo = min(float(b["low"]) for b in sb_bars) - 0.05 * atr_p

            if not setup_label or swing_lo is None:
                return None

            # Tight SL bound for minimum single-trade loss
            if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.22, 2.4 * atr_p)):
                return None

            risk_cap = playbook_risk_cap(slug, entry_ref, atr_p)
            tgt_p, sl_p, r_pts = resolve_playbook_risk_targets(
                entry_ref,
                swing_lo,
                atr_p,
                t_pts,
                s_pts,
                r_multiple=2.0,
                max_risk_cap=risk_cap,
            )
            return {
                "side": "BUY",
                "entry_at": "open",
                "sl_price": sl_p,
                "target_price": tgt_p,
                "risk_pts": r_pts,
                "reason": f"{setup_label} · EMA9>20 · Opt > VWAP ({vw:.2f}) · RSI {r_val:.1f} · SL {sl_p:.2f} (-{r_pts:.1f}) · 1:2R {tgt_p:.2f}",
                "strength": (float(prev["close"]) - vw) + max(0.0, r_val - 55.0) * 0.4 + (3.0 if "PDH" in setup_label else 1.5),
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
    ntz_end: str = "12:30",
    force_execute: bool = False,
    code_text: str | None = None,
    params: dict | None = None,
    timeframe: str = "5m",
    strike_mode: str = "ITM1_915",
    now_dt: datetime | None = None,
    user_id: int | None = None,
) -> dict:
    """
    Evaluates Both ITM1/2/3 CE and PE (selected from 09:15 or 09:30 anchor close) on their 5m or 15m option charts.
    During live market hours, enforces today's session date and strictly completed candles before triggering.
    """
    cur_now = now_dt or datetime.now(IST)
    today_ist = cur_now.strftime("%Y-%m-%d")
    market_open_now, _ = is_indian_market_open(cur_now)

    idx = index_symbol.upper() if index_symbol.upper() in ("NIFTY", "SENSEX") else "NIFTY"
    safe_tf = timeframe if timeframe in ("3m", "5m", "15m", "1h") else "5m"
    bar_mins = _interval_to_minutes(safe_tf)

    if slug in IRON_CONDOR_SLUGS:
        chain = get_live_option_chain(idx)
        spot = float(chain.get("spot") or 0.0)
        vix_val = float(chain.get("vix") or 14.5)
        iv = max(0.09, vix_val / 100.0)
        exp_dt, exp_label = next_weekly_expiry(idx, cur_now)
        dte_days = max(0.0, (exp_dt - cur_now).total_seconds() / 86400.0)
        t_years = max(1.0 / (365.0 * 24.0), (exp_dt - cur_now).total_seconds() / (365.0 * 24.0 * 3600.0))
        short_delta = parse_iron_condor_delta(strike_mode)
        wing_delta = 0.03 if short_delta <= 0.11 else 0.05
        ic = select_iron_condor_strikes(spot, idx, iv, t_years, short_delta=short_delta, wing_delta=wing_delta)
        last_hhmm = cur_now.strftime("%H:%M")
        in_ntz = is_in_no_trade_zone(last_hhmm, ntz_start, ntz_end)

        legs = [
            {
                "role": "WING_PE",
                "side": "BUY",
                "option_type": "PE",
                "strike": ic["wing_pe"],
                "contract_symbol": format_contract_symbol(idx, ic["wing_pe"], "PE"),
                "delta": ic["wing_pe_delta"],
                "ltp": ic["wing_pe_price"],
            },
            {
                "role": "WING_CE",
                "side": "BUY",
                "option_type": "CE",
                "strike": ic["wing_ce"],
                "contract_symbol": format_contract_symbol(idx, ic["wing_ce"], "CE"),
                "delta": ic["wing_ce_delta"],
                "ltp": ic["wing_ce_price"],
            },
            {
                "role": "SHORT_PE",
                "side": "SELL",
                "option_type": "PE",
                "strike": ic["short_pe"],
                "contract_symbol": format_contract_symbol(idx, ic["short_pe"], "PE"),
                "delta": ic["short_pe_delta"],
                "ltp": ic["short_pe_price"],
            },
            {
                "role": "SHORT_CE",
                "side": "SELL",
                "option_type": "CE",
                "strike": ic["short_ce"],
                "contract_symbol": format_contract_symbol(idx, ic["short_ce"], "CE"),
                "delta": ic["short_ce_delta"],
                "ltp": ic["short_ce_price"],
            },
        ]

        custom_ok = True
        builtin_prefix = _BUILTIN_HEADERS.get(slug)
        if code_text and builtin_prefix and not code_text.lstrip().startswith(builtin_prefix) and "def evaluate_signal" in code_text:
            custom_res = run_custom_code_signal(
                code_text,
                [{"open": spot, "high": spot, "low": spot, "close": spot, "hhmm": last_hhmm, "date": today_ist}],
                0,
                {
                    "spot": spot,
                    "dte_days": round(dte_days, 2),
                    "short_ce": ic["short_ce"],
                    "short_pe": ic["short_pe"],
                    "wing_ce": ic["wing_ce"],
                    "wing_pe": ic["wing_pe"],
                    "net_credit": ic["net_credit"],
                },
                params={**(params or {}), "vix": vix_val, "timeframe": safe_tf},
            )
            custom_ok = bool(custom_res)

        should_enter = bool(
            force_execute
            or (market_open_now and last_hhmm >= "09:45" and dte_days >= 1.5 and not in_ntz and custom_ok)
        )
        condor_summary = (
            f"15Δ IC ({exp_label} · {dte_days:.1f}DTE): "
            f"SELL {ic['short_pe']}PE/{ic['short_ce']}CE · BUY {ic['wing_pe']}PE/{ic['wing_ce']}CE · "
            f"Net Credit ₹{ic['net_credit']:.2f}"
        )
        chosen_obj = {
            "option_type": "CE",
            "strike": ic["short_ce"],
            "contract_symbol": f"{idx} {ic['short_pe']}P/{ic['short_ce']}C (15Δ IC)",
            "reason": condor_summary,
            "strength": ic["net_credit"],
            "ltp": ic["net_credit"],
        }
        return {
            "triggered": should_enter,
            "chosen": chosen_obj if should_enter else None,
            "condor": {
                **ic,
                "expiry": exp_label,
                "dte_days": round(dte_days, 2),
                "legs": legs,
            },
            "spot": spot,
            "spot_915_close": float(chain.get("spot_915_close") or spot),
            "spot_anchor_close": spot,
            "anchor_hhmm": "09:45",
            "itm_depth": 1,
            "itm1_ce": ic["short_ce"],
            "itm1_pe": ic["short_pe"],
            "selected_ce": ic["short_ce"],
            "selected_pe": ic["short_pe"],
            "last_hhmm": last_hhmm,
            "in_ntz": in_ntz,
        }

    itm_depth, anchor = parse_strike_mode(strike_mode, slug)
    sides = ["CE", "PE"] if apply_on.upper() == "BOTH" else [apply_on.upper()]
    charts = {
        opt: get_option_ohlc_candles(
            idx,
            None,
            opt,
            interval=safe_tf,
            range_str="1d",
            anchor_hhmm=anchor,
            itm_depth=itm_depth,
            user_id=user_id,
            now_dt=now_dt,
        )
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

    is_next_candle_orb = (
        slug
        in (
            "orb_breakout",
            "orm_breakout_15m",
            "nifty_breakout_bot",
            "nifty_breakout_bot_adx",
            "orb_30m",
            "orb_30m_adx",
            "spot_orb_30m",
            "spot_orb_30m_adx",
            "orb_1hr",
            "vwap_ema_pullback",
        )
        or slug in PLAYBOOK_5M_SLUGS
        or bool(code_text and "entry_at" in code_text and "open" in code_text)
    )
    is_spot_only_strat = slug == "spot_orb_30m"
    is_renko = slug in RENKO_BUILTIN_SLUGS
    candidates = []
    blocked_reasons: list[str] = []
    sess_start_dt = cur_now.replace(hour=9, minute=15, second=0, microsecond=0)
    off_sec_now = (cur_now - sess_start_dt).total_seconds()
    cur_bar_bucket = int(off_sec_now // (bar_mins * 60)) if off_sec_now >= 0 else -1
    sec_into_bar = (off_sec_now - (cur_bar_bucket * bar_mins * 60)) if cur_bar_bucket >= 0 else 99.0
    expected_prev_closed_ts = (
        int((sess_start_dt + timedelta(minutes=(cur_bar_bucket - 1) * bar_mins)).timestamp())
        if cur_bar_bucket >= 1
        else 0
    )

    for opt, ch in charts.items():
        c_list = ch["candles"]
        ds = str(ch.get("data_source") or "")
        is_synthetic_bs = bool(ch.get("synthetic_bs")) or ds in ("yahoo_bs", "angelone_spot_bs", "angelone_unavailable", "angelone_waiting")
        if (not force_execute) and market_open_now:
            if ds == "angelone_waiting":
                blocked_reasons.append(f"Waiting for first Angel One {safe_tf} candle close ({ch.get('contract_symbol', opt)})")
                continue
            if ch.get("session_date") != today_ist:
                blocked_reasons.append(f"Session date mismatch ({ch.get('session_date') or 'none'} != {today_ist}) for {opt}")
                continue
            if ch.get("broker_opt_unavailable") or (is_synthetic_bs and not is_spot_only_strat):
                blocked_reasons.append(
                    f"Real option OHLC unavailable ({ds or 'no broker option feed'}) — blocked synthetic Black-Scholes signal for {ch.get('contract_symbol', opt)}"
                )
                continue
            closed_bars = [c for c in c_list if _is_candle_closed(c, bar_mins, cur_now)]
            if ch.get("stale_fallback"):
                last_closed_ts_sf = int(closed_bars[-1].get("ts") or 0) if closed_bars else 0
                has_fresh_closed_bar = bool(closed_bars) and (expected_prev_closed_ts <= 0 or last_closed_ts_sf >= expected_prev_closed_ts)
                if not ((is_next_candle_orb or is_renko) and has_fresh_closed_bar):
                    blocked_reasons.append(f"Option candle feed stale fallback active for {ch.get('contract_symbol', opt)}")
                    continue
            if is_renko:
                if not closed_bars:
                    continue
                base_bars = closed_bars
                eval_bars = closed_bars
            else:
                if len(closed_bars) < 2:
                    continue
                if is_next_candle_orb and cur_bar_bucket >= 1:
                    # Wait 2s past candle close for real broker OHLC finalization & never fire stale/delayed closed bars
                    if ds == "angelone_option_candles" and 0.0 <= sec_into_bar < 2.0:
                        blocked_reasons.append(f"Waiting 2s for broker closed-candle finalization ({opt})")
                        continue
                    last_closed_ts = int(closed_bars[-1].get("ts") or 0)
                    if last_closed_ts > 0 and expected_prev_closed_ts > 0 and last_closed_ts < expected_prev_closed_ts:
                        last_closed_hm = str(closed_bars[-1].get("hhmm") or "")
                        exp_hm = datetime.fromtimestamp(expected_prev_closed_ts, tz=IST).strftime("%H:%M")
                        blocked_reasons.append(
                            f"Closed bar stale ({last_closed_hm} < expected {exp_hm}) for {ch.get('contract_symbol', opt)}"
                        )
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
        spot_bars = ch.get("spot_candles") or []
        prev_spot_bars = ch.get("prev_spot_candles") or []
        inds = compute_option_indicators(
            base_bars,
            prev_bars,
            spot_candles=spot_bars,
            prev_spot_candles=prev_spot_bars,
        )
        ch_ind = ch.get("indicators") or {}
        if ch_ind.get("pdh") is not None:
            inds["pdh"] = ch_ind.get("pdh")
        if ch_ind.get("pdl") is not None:
            inds["pdl"] = ch_ind.get("pdl")
        if ch_ind.get("atr14") is not None:
            inds["atr14"] = ch_ind.get("atr14")
        if ch_ind.get("renko_atr_brick_size") is not None:
            atr_brick = float(ch_ind["renko_atr_brick_size"])
            inds["renko_atr_brick_size"] = atr_brick
            inds["renko_atr_bricks"] = compute_renko_bricks(eval_bars, atr_brick, prev_candles=prev_bars)
        if "prev_day_red" in ch_ind:
            inds["prev_day_open"] = ch_ind.get("prev_day_open")
            inds["prev_day_close"] = ch_ind.get("prev_day_close")
            inds["prev_day_red"] = bool(ch_ind.get("prev_day_red"))
        if slug in ("nifty_breakout_bot", "nifty_breakout_bot_adx"):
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
            params={**(params or {}), "vix": ref_chart["vix"], "timeframe": safe_tf, "option_type": opt},
        )
        if sig:
            sig_opt = sig.get("option_type")
            if sig_opt and str(sig_opt).upper() != opt:
                continue
            trig_bar = eval_bars[-2] if len(eval_bars) >= 2 else eval_bars[-1]
            candidates.append(
                {
                    "option_type": opt,
                    "strike": ch["strike"],
                    "contract_symbol": ch["contract_symbol"],
                    "reason": sig["reason"],
                    "strength": sig["strength"],
                    "ltp": eval_bars[-1]["close"],
                    "data_source": ds or "angelone_option_candles",
                    "trigger_bar_hhmm": str(trig_bar.get("hhmm") or ""),
                    "trigger_bar_close": round(float(trig_bar.get("close") or 0.0), 2),
                    "sl_price": sig.get("sl_price"),
                    "sl_candle_low": sig.get("sl_candle_low"),
                    "sl_mode": sig.get("sl_mode"),
                    "target_price": sig.get("target_price"),
                    "risk_pts": sig.get("risk_pts"),
                }
            )

    if candidates:
        candidates.sort(key=lambda x: x["strength"], reverse=True)
        chosen = candidates[0]
        return {
            "triggered": True,
            "chosen": chosen,
            "data_source": chosen.get("data_source", ref_chart.get("data_source", "")),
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
                strike_lbl = "ATM" if itm_depth == 0 else f"ITM{itm_depth}"
                best = {
                    "option_type": opt,
                    "strike": ch["strike"],
                    "contract_symbol": ch["contract_symbol"],
                    "reason": f"Paper validation entry on {strike_lbl} {opt} ({anchor} spot {ref_chart.get('spot_anchor_close', ref_chart['spot_915_close']):.2f})",
                    "strength": momentum,
                    "ltp": last_c["close"] if last_c else ref_chart["spot"],
                    "data_source": str(ch.get("data_source") or ""),
                }
        return {
            "triggered": True,
            "chosen": best,
            "data_source": str(ref_chart.get("data_source") or ""),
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
        "data_source": str(ref_chart.get("data_source") or ""),
        "blocked_reason": blocked_reasons[0] if blocked_reasons else "",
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
    grouped: list[dict] = []
    group_map: dict[str, list[dict]] = {}
    for row in today_trades:
        sg = str(row.get("spread_group") or "").strip()
        if sg:
            group_map.setdefault(sg, []).append(row)
        else:
            grouped.append(row)
    for sg, legs in group_map.items():
        any_open = any(str(l.get("status") or "").upper() == "OPEN" for l in legs)
        total_realized = sum(
            float(l.get("realized_pnl") if l.get("realized_pnl") is not None else l.get("pnl", 0.0))
            for l in legs
        )
        reasons = [str(l.get("exit_reason") or l.get("reason") or "").upper() for l in legs if l.get("exit_reason") or l.get("reason")]
        grouped.append(
            {
                "status": "OPEN" if any_open else "CLOSED",
                "realized_pnl": round(total_realized, 2),
                "exit_reason": reasons[0] if reasons else "",
            }
        )

    if any(str(t.get("status") or "").upper() == "OPEN" for t in grouped):
        return False, "Active trade already open for this strategy"
    if len(grouped) >= effective_max:
        return False, f"Daily rule complete ({len(grouped)}/{effective_max} trades today) · Stopped for the day"
    if len(grouped) == 1:
        first = grouped[0]
        reason = str(first.get("exit_reason") or first.get("reason") or "").upper()
        if reason == "TARGET":
            return False, "1st trade hit Target · Done for the day (no 2nd trade)"
        if reason in ("SL", "TRAIL_SL"):
            return True, f"1st trade hit {reason} · 2nd trade allowed on valid setup"
        if reason in ("KILL", "TIME_1510", "EOD"):
            return False, f"1st trade exited ({reason}) · Stopped for the day"
        pnl = float(first.get("realized_pnl") if first.get("realized_pnl") is not None else first.get("pnl", 0.0))
        if pnl > 0:
            return False, "1st trade closed in profit · Done for the day (no 2nd trade)"
        return True, "1st trade closed at loss · 2nd trade eligible on valid setup"
    return True, "Ready for 1st trade of the day"


def _run_iron_condor_backtest(
    strategy_slug: str,
    idx: str,
    norm_period: str,
    intraday_tf: str,
    strike_mode: str,
    data_source: str,
    coverage_note: str,
    all_sessions: dict[str, list[dict]],
    session_dates: list[str],
    vix_by_date: dict[str, float],
    default_vix: float,
    target_pts: float,
    slippage_pts: float,
    brokerage_per_order: float,
    force_exit_time: str,
    max_daily_loss: float,
    qty: int,
) -> dict:
    short_delta = parse_iron_condor_delta(strike_mode)
    wing_delta = 0.03 if short_delta <= 0.11 else 0.05
    tp_pct = min(90.0, max(15.0, float(target_pts if target_pts and target_pts > 0 else 45.0)))
    rate = 0.065

    trades: list[dict] = []
    equity_curve: list[dict] = []
    monthly_map: dict[str, dict] = {}
    cumulative_net = 0.0
    peak_equity = 0.0
    max_drawdown = 0.0
    total_gross = 0.0
    total_charges = 0.0

    open_condor: dict | None = None
    last_replay_meta: dict | None = None

    def _spread_quote(spot_val: float, t_yr: float, iv_val: float, legs: dict) -> dict[str, float]:
        sce = black_scholes(spot_val, legs["short_ce"], t_yr, rate, iv_val, "CE")["price"]
        spe = black_scholes(spot_val, legs["short_pe"], t_yr, rate, iv_val, "PE")["price"]
        wce = black_scholes(spot_val, legs["wing_ce"], t_yr, rate, iv_val, "CE")["price"]
        wpe = black_scholes(spot_val, legs["wing_pe"], t_yr, rate, iv_val, "PE")["price"]
        net_val = round(max(0.05, (sce + spe) - (wce + wpe)), 2)
        return {
            "short_ce": sce,
            "short_pe": spe,
            "wing_ce": wce,
            "wing_pe": wpe,
            "net": net_val,
        }

    for s_idx, sess_date in enumerate(session_dates):
        sess_candles = all_sessions.get(sess_date) or []
        if len(sess_candles) < 4:
            continue
        m_key = sess_date[:7]
        m_bucket = monthly_map.setdefault(
            m_key,
            {"pnl": 0.0, "trades": 0, "sessions": 0, "first_date": sess_date, "last_date": sess_date},
        )
        m_bucket["sessions"] += 1
        m_bucket["last_date"] = sess_date

        vix_val = float(vix_by_date.get(sess_date, default_vix) or default_vix)
        iv = max(0.09, vix_val / 100.0)
        closed_this_session = False

        for bar_idx, bar in enumerate(sess_candles):
            hhmm = str(bar.get("hhmm") or str(bar.get("time", "")).split(" ")[-1])
            try:
                bar_dt = datetime.strptime(f"{sess_date} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            except Exception:
                continue

            if open_condor is not None:
                t_yr = max(
                    1.0 / (365.0 * 24.0),
                    (open_condor["exp_dt"] - bar_dt).total_seconds() / (365.0 * 24.0 * 3600.0),
                )
                q_open = _spread_quote(float(bar["open"]), t_yr, iv, open_condor)
                q_high_spot = _spread_quote(float(bar["high"]), t_yr, iv, open_condor)
                q_low_spot = _spread_quote(float(bar["low"]), t_yr, iv, open_condor)
                q_close = _spread_quote(float(bar["close"]), t_yr, iv, open_condor)
                sp_hi = round(max(q_open["net"], q_high_spot["net"], q_low_spot["net"], q_close["net"]), 2)
                sp_lo = round(min(q_open["net"], q_high_spot["net"], q_low_spot["net"], q_close["net"]), 2)
                open_condor["candles"].append(
                    {
                        "ts": int(bar.get("ts") or bar_dt.timestamp()),
                        "time": f"{sess_date} {hhmm}",
                        "hhmm": hhmm,
                        "date": sess_date,
                        "open": q_open["net"],
                        "high": sp_hi,
                        "low": sp_lo,
                        "close": q_close["net"],
                        "volume": int(bar.get("volume") or 0),
                    }
                )

                is_expiry_day = sess_date >= open_condor["exp_date"]
                is_final_dataset_bar = (s_idx == len(session_dates) - 1) and (bar_idx == len(sess_candles) - 1)
                breached_ce = float(bar["high"]) >= float(open_condor["short_ce"])
                breached_pe = float(bar["low"]) <= float(open_condor["short_pe"])

                exit_reason = ""
                exit_spot = float(bar["close"])
                if breached_ce:
                    exit_reason = "SL"
                    exit_spot = max(float(bar["open"]), float(open_condor["short_ce"])) if float(bar["open"]) > float(open_condor["short_ce"]) else float(open_condor["short_ce"])
                elif breached_pe:
                    exit_reason = "SL"
                    exit_spot = min(float(bar["open"]), float(open_condor["short_pe"])) if float(bar["open"]) < float(open_condor["short_pe"]) else float(open_condor["short_pe"])
                elif q_close["net"] <= open_condor["target"]:
                    exit_reason = "TARGET"
                    exit_spot = float(bar["close"])
                elif (open_condor["entry"] - q_close["net"]) * qty <= -abs(max_daily_loss):
                    exit_reason = "MAX_LOSS_CAP"
                    exit_spot = float(bar["close"])
                elif (is_expiry_day and hhmm >= force_exit_time) or is_final_dataset_bar:
                    exit_reason = "TIME_1510" if is_expiry_day else "EOD"
                    exit_spot = float(bar["close"])

                if exit_reason:
                    q_out = _spread_quote(exit_spot, t_yr, iv, open_condor)
                    half_slip = max(0.0, float(slippage_pts) * 0.5)
                    legs_out = {
                        "short_ce": round(q_out["short_ce"] + half_slip, 2),
                        "short_pe": round(q_out["short_pe"] + half_slip, 2),
                        "wing_ce": round(max(0.05, q_out["wing_ce"] - half_slip), 2),
                        "wing_pe": round(max(0.05, q_out["wing_pe"] - half_slip), 2),
                    }
                    legs_in = open_condor["legs_in"]
                    exit_debit = round(
                        (legs_out["short_ce"] + legs_out["short_pe"]) - (legs_out["wing_ce"] + legs_out["wing_pe"]),
                        2,
                    )
                    gross_v = round(
                        (
                            (legs_in["short_ce"] - legs_out["short_ce"])
                            + (legs_in["short_pe"] - legs_out["short_pe"])
                            + (legs_out["wing_ce"] - legs_in["wing_ce"])
                            + (legs_out["wing_pe"] - legs_in["wing_pe"])
                        )
                        * qty,
                        2,
                    )
                    chg_v = calculate_iron_condor_charges(legs_in, legs_out, qty, brokerage_per_order)["total"]
                    net_v = round(gross_v - chg_v, 2)

                    cumulative_net = round(cumulative_net + net_v, 2)
                    total_gross = round(total_gross + gross_v, 2)
                    total_charges = round(total_charges + chg_v, 2)
                    peak_equity = max(peak_equity, cumulative_net)
                    dd_v = round(cumulative_net - peak_equity, 2)
                    max_drawdown = min(max_drawdown, dd_v)

                    mb = monthly_map[m_key]
                    mb["pnl"] = round(mb["pnl"] + net_v, 2)
                    mb["trades"] += 1
                    equity_curve.append({"date": sess_date, "equity": cumulative_net, "drawdown": dd_v})
                    trades.append(
                        {
                            "id": len(trades) + 1,
                            "date": sess_date,
                            "contract": open_condor["contract"],
                            "entry": open_condor["entry"],
                            "entry_time": f"{open_condor['entry_date'][5:]} {open_condor['entry_time']}",
                            "target": open_condor["target"],
                            "sl": open_condor["short_pe"],
                            "exit": exit_debit,
                            "exit_time": hhmm,
                            "qty": qty,
                            "reason": exit_reason,
                            "gross_pnl": gross_v,
                            "charges": chg_v,
                            "pnl": net_v,
                        }
                    )
                    last_replay_meta = {
                        "date": sess_date,
                        "candles": open_condor["candles"][-90:],
                        "contract": open_condor["contract"],
                        "indicators": {
                            "pdh": open_condor["entry"],
                            "pdl": open_condor["target"],
                        },
                    }
                    open_condor = None
                    closed_this_session = True
                continue

            # Flat: enter new 15-delta Iron Condor at >= 09:45 when >= 1.5 DTE remain (no same-day re-entry)
            if closed_this_session or hhmm < "09:45" or hhmm >= "14:45":
                continue
            exp_dt, _ = next_weekly_expiry(idx, bar_dt)
            dte_days = (exp_dt - bar_dt).total_seconds() / 86400.0
            if dte_days < 1.5:
                continue
            t_yr = max(1.0 / (365.0 * 24.0), (exp_dt - bar_dt).total_seconds() / (365.0 * 24.0 * 3600.0))
            ic = select_iron_condor_strikes(
                float(bar["close"]),
                idx,
                iv,
                t_yr,
                short_delta=short_delta,
                wing_delta=wing_delta,
                rate=rate,
            )
            half_slip = max(0.0, float(slippage_pts) * 0.5)
            legs_in = {
                "short_ce": round(max(0.10, ic["short_ce_price"] - half_slip), 2),
                "short_pe": round(max(0.10, ic["short_pe_price"] - half_slip), 2),
                "wing_ce": round(ic["wing_ce_price"] + half_slip, 2),
                "wing_pe": round(ic["wing_pe_price"] + half_slip, 2),
            }
            entry_credit = round(
                (legs_in["short_ce"] + legs_in["short_pe"]) - (legs_in["wing_ce"] + legs_in["wing_pe"]),
                2,
            )
            if entry_credit <= 2.0:
                continue
            tgt_debit = round(max(0.25, entry_credit * (1.0 - tp_pct / 100.0)), 2)
            contract_lbl = f"{idx} {ic['short_pe']}P/{ic['short_ce']}C (W {ic['wing_pe']}/{ic['wing_ce']})"
            open_condor = {
                "short_ce": ic["short_ce"],
                "short_pe": ic["short_pe"],
                "wing_ce": ic["wing_ce"],
                "wing_pe": ic["wing_pe"],
                "contract": contract_lbl,
                "legs_in": legs_in,
                "entry": entry_credit,
                "target": tgt_debit,
                "entry_date": sess_date,
                "entry_time": hhmm,
                "exp_dt": exp_dt,
                "exp_date": exp_dt.strftime("%Y-%m-%d"),
                "candles": [
                    {
                        "ts": int(bar.get("ts") or bar_dt.timestamp()),
                        "time": f"{sess_date} {hhmm}",
                        "hhmm": hhmm,
                        "date": sess_date,
                        "open": entry_credit,
                        "high": entry_credit,
                        "low": entry_credit,
                        "close": entry_credit,
                        "volume": int(bar.get("volume") or 0),
                    }
                ],
            }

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
        replay_opt = get_option_ohlc_candles(idx, None, "CE", interval=intraday_tf, range_str="1d")
        replay_date = replay_opt["candles"][-1]["date"] if replay_opt["candles"] else ""
        replay_candles = replay_opt["candles"]
        replay_contract = f"{idx} 15Δ Iron Condor"
        replay_indicators = replay_opt["indicators"]

    sorted_months = sorted(monthly_map.keys())
    monthly_returns_out = []
    for idx_m, m_k in enumerate(sorted_months):
        mb = monthly_map[m_k]
        first_day_num = int(mb["first_date"][-2:]) if mb["first_date"] else 1
        monthly_returns_out.append(
            {
                "month": m_k,
                "pnl": round(mb["pnl"], 2),
                "trades": mb["trades"],
                "sessions": mb["sessions"],
                "is_partial": (idx_m == 0 and first_day_num > 5),
            }
        )

    return {
        "strategy_slug": strategy_slug,
        "index_symbol": idx,
        "timeframe": intraday_tf,
        "strike_mode": f"DELTA_{int(round(short_delta * 100))}",
        "itm_depth": 1,
        "period": norm_period,
        "data_source": data_source,
        "coverage_start": session_dates[0] if session_dates else "",
        "coverage_end": session_dates[-1] if session_dates else "",
        "coverage_note": coverage_note,
        "target_pts": tp_pct,
        "sl_pts": 0.0,
        "net_pnl": round(cumulative_net, 2),
        "gross_pnl": round(total_gross, 2),
        "total_charges": round(total_charges, 2),
        "win_rate": win_rate,
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "sessions_count": len(session_dates),
        "profit_factor": profit_factor,
        "sharpe": sharpe,
        "max_drawdown": round(max_drawdown, 2),
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "equity_curve": equity_curve,
        "monthly_returns": monthly_returns_out,
        "trades": trades[-50:][::-1],
        "replay_date": replay_date,
        "replay_candles": replay_candles,
        "replay_contract": replay_contract,
        "replay_indicators": replay_indicators,
    }


def run_backtest(
    strategy_slug: str,
    index_symbol: str,
    period: str = "1M",
    target_pts: float = 20.0,
    sl_pts: float = 10.0,
    lots: int = 1,
    slippage_pts: float = 0.5,
    brokerage_per_order: float = 20.0,
    max_trades_per_day: int = 2,
    no_trade_start: str = "11:00",
    no_trade_end: str = "12:30",
    force_exit_time: str = "15:10",
    max_daily_loss: float = 1000.0,
    apply_on: str = "BOTH",
    code_text: str | None = None,
    timeframe: str = "5m",
    strike_mode: str = "ITM1_915",
    trail_trigger_pts: float | None = None,
    trail_dist_pts: float | None = None,
) -> dict:
    """
    Runs a deterministic 5m or 15m option-chart backtest over REAL historical NSE/BSE & India VIX candles.
    Always preserves the strategy's native intraday timeframe (5m or 15m) across 1M, 3M, 6M, and 1Y periods
    so overlapping months produce identical trades and monthly P&L regardless of selected period.
    """
    idx = index_symbol.upper()
    if idx not in ("NIFTY", "SENSEX"):
        idx = "NIFTY"
    cfg = INDEX_CONFIG[idx]
    qty = max(1, lots) * cfg["lot_size"]
    tf_norm = str(timeframe or "5m").strip().lower()
    intraday_tf = tf_norm if tf_norm in ("3m", "5m", "15m", "1h") else "5m"
    itm_depth, anchor = parse_strike_mode(strike_mode, strategy_slug)
    norm_period = period.upper() if period.upper() in ("1M", "3M", "6M", "1Y") else "1M"

    period_days_map = {
        "1M": 30,
        "3M": 90,
        "6M": 180,
        "1Y": 365,
    }
    requested_days = period_days_map[norm_period]

    # Fetch from a consistent unified dataset (365d on Angel One when connected, 60d max on Yahoo fallback)
    # so 1M / 3M / 6M / 1Y always evaluate the exact same underlying candles for every overlapping day.
    spot_hist = None
    vix_hist = None
    data_source = "yahoo_intraday"
    ao_client = _get_connected_angelone_client()
    if ao_client is not None:
        try:
            spot_exch, spot_tok = ANGELONE_INDEX_TOKENS[idx]
            ao_range = "1y" if norm_period in ("6M", "1Y") else ("6mo" if norm_period == "3M" else "60d")
            ao_spot = fetch_angelone_candles(
                ao_client,
                spot_exch,
                spot_tok,
                interval=intraday_tf,
                range_str=ao_range,
                ttl_seconds=300,
            )
            if len(ao_spot.get("candles") or []) >= 5:
                spot_hist = ao_spot
                data_source = "angelone_historical"
                try:
                    vix_hist = fetch_angelone_candles(ao_client, "NSE", "99926017", interval="1d", range_str="1y", ttl_seconds=600)
                except Exception:
                    vix_hist = {"price": 14.5, "candles": []}
        except Exception:
            spot_hist = None

    if spot_hist is None:
        spot_hist = fetch_yahoo_chart(cfg["yahoo"], interval=intraday_tf, range_str="60d", ttl_seconds=300)
        data_source = "yahoo_60d_intraday"
        vix_hist = fetch_yahoo_chart("^INDIAVIX", interval="1d", range_str="1y", ttl_seconds=600)

    vix_by_date = {c["date"]: c["close"] for c in (vix_hist or {}).get("candles", [])}
    default_vix = (vix_hist or {}).get("price") or 14.5

    all_candles = spot_hist.get("candles") or []
    all_sessions: dict[str, list[dict]] = {}
    for c in all_candles:
        all_sessions.setdefault(c["date"], []).append(c)
    all_session_dates = sorted(all_sessions.keys())

    # Deduplicate same timestamps within any session and sort chronologically
    for d_key in all_session_dates:
        by_ts: dict[int, dict] = {}
        for bar in all_sessions[d_key]:
            by_ts[int(bar["ts"])] = bar
        all_sessions[d_key] = [by_ts[k] for k in sorted(by_ts.keys())]

    if all_session_dates:
        last_dt = datetime.strptime(all_session_dates[-1], "%Y-%m-%d").date()
        cutoff_str = (last_dt - timedelta(days=requested_days)).strftime("%Y-%m-%d")
        session_dates = [d for d in all_session_dates if d >= cutoff_str]
        if not session_dates:
            session_dates = all_session_dates
    else:
        session_dates = []

    coverage_note = ""
    if session_dates:
        first_dt = datetime.strptime(session_dates[0], "%Y-%m-%d").date()
        last_dt = datetime.strptime(session_dates[-1], "%Y-%m-%d").date()
        actual_span_days = (last_dt - first_dt).days
        if data_source != "angelone_historical" and intraday_tf == "3m" and actual_span_days < requested_days - 10:
            coverage_note = (
                f"Yahoo Finance builds 3m history from 2m/1m intraday bars ({session_dates[0]} to {session_dates[-1]}). "
                f"Connect Angel One in Brokers & API for full {norm_period} native THREE_MINUTE backtests."
            )
        elif data_source != "angelone_historical" and requested_days > 60 and actual_span_days < requested_days - 10:
            coverage_note = (
                f"Yahoo Finance caps {intraday_tf} history at 60 days ({session_dates[0]} to {session_dates[-1]}). "
                f"Connect Angel One in Brokers & API for full {norm_period} {intraday_tf} backtests."
            )

    if strategy_slug in IRON_CONDOR_SLUGS:
        return _run_iron_condor_backtest(
            strategy_slug=strategy_slug,
            idx=idx,
            norm_period=norm_period,
            intraday_tf=intraday_tf,
            strike_mode=strike_mode,
            data_source=data_source,
            coverage_note=coverage_note,
            all_sessions=all_sessions,
            session_dates=session_dates,
            vix_by_date=vix_by_date,
            default_vix=default_vix,
            target_pts=target_pts,
            slippage_pts=slippage_pts,
            brokerage_per_order=brokerage_per_order,
            force_exit_time=force_exit_time,
            max_daily_loss=max_daily_loss,
            qty=qty,
        )

    trades = []
    equity_curve = []
    monthly_map: dict[str, dict] = {}
    cumulative_net = 0.0
    peak_equity = 0.0
    max_drawdown = 0.0
    total_gross = 0.0
    total_charges = 0.0

    sides = ["CE", "PE"] if apply_on.upper() == "BOTH" else [apply_on.upper()]
    last_replay_meta = None

    date_index_map = {d: i for i, d in enumerate(all_session_dates)}
    bar_mins = _interval_to_minutes(intraday_tf)
    ao_opt_cache: dict[tuple[str, str], dict[str, list[dict]]] = {}
    real_option_sessions = 0
    bs_estimated_sessions = 0

    def _align_real_opt_to_spot(real_bars: list[dict], spot_bars: list[dict]) -> list[dict]:
        by_hhmm = {str(b.get("hhmm") or str(b.get("time", "")).split(" ")[-1]): b for b in real_bars}
        aligned: list[dict] = []
        last_real: dict | None = None
        for sc in spot_bars:
            s_hhmm = str(sc.get("hhmm") or str(sc.get("time", "")).split(" ")[-1])
            hit = by_hhmm.get(s_hhmm)
            if hit is not None:
                bar_copy = dict(hit)
                bar_copy["hhmm"] = s_hhmm
                bar_copy["spot_close"] = sc["close"]
                last_real = bar_copy
                aligned.append(bar_copy)
            elif last_real is not None:
                px = float(last_real["close"])
                aligned.append(
                    {
                        "ts": sc["ts"],
                        "time": sc["time"],
                        "hhmm": s_hhmm,
                        "date": sc["date"],
                        "open": px,
                        "high": px,
                        "low": px,
                        "close": px,
                        "volume": 0,
                        "spot_close": sc["close"],
                    }
                )
        return aligned

    def _calc_cap_exit_price(entry_px: float, rem_budget: float) -> float:
        if rem_budget <= 0:
            return round(entry_px, 2)
        raw_cap = max(0.05, entry_px - (rem_budget / max(1, qty)))
        est_chg = calculate_charges(entry_px, raw_cap, qty, brokerage_per_order)["total"]
        net_budget = max(0.0, rem_budget - est_chg)
        return round(max(0.05, entry_px - (net_budget / max(1, qty))), 2)

    for sess_date in session_dates:
        sess_candles = all_sessions[sess_date]
        if len(sess_candles) < 4:
            continue
        m_key = sess_date[:7]
        m_bucket = monthly_map.setdefault(
            m_key,
            {"pnl": 0.0, "trades": 0, "sessions": 0, "first_date": sess_date, "last_date": sess_date},
        )
        m_bucket["sessions"] += 1
        m_bucket["last_date"] = sess_date

        global_idx = date_index_map.get(sess_date, 0)
        prev_sess_date = all_session_dates[global_idx - 1] if global_idx > 0 else ""
        prev_spot_candles = all_sessions[prev_sess_date] if prev_sess_date else []
        vix_val = vix_by_date.get(sess_date, default_vix)
        iv = max(0.09, vix_val / 100.0)
        spot_anchor = extract_anchor_spot(sess_candles, sess_candles[0]["close"], anchor)
        itm1 = select_itm_strikes(spot_anchor, idx, depth=itm_depth)

        sess_end_dt = datetime.strptime(f"{sess_date} 15:25", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        exp_dt_sess, _ = next_weekly_expiry(idx, sess_end_dt)
        exp_ymd_sess = exp_dt_sess.strftime("%Y-%m-%d")
        t_sess = time_to_expiry_years(idx, sess_end_dt)
        t_prev_sess = t_sess + (1.0 / 365.0)

        opt_series: dict[str, list[dict]] = {}
        opt_inds: dict[str, dict] = {}
        opt_sources: dict[str, str] = {}
        for opt_type in sides:
            strike = itm1[opt_type]
            cur_opt: list[dict] | None = None
            prev_opt: list[dict] = []
            used_real = False

            if ao_client is not None:
                resolved_c = _brokers.instrument_master.resolve_option_contract(idx, strike, opt_type, expiry_dt=exp_dt_sess)
                opt_tok = str(resolved_c.get("symbol_token") or "").strip()
                opt_exch = str(resolved_c.get("exchange") or cfg["exchange"])
                if (
                    opt_tok
                    and resolved_c.get("source") == "angelone_scrip_master"
                    and resolved_c.get("expiry_date") == exp_ymd_sess
                ):
                    cache_k = (opt_exch, opt_tok)
                    if cache_k not in ao_opt_cache:
                        by_date: dict[str, list[dict]] = {}
                        try:
                            opt_raw = fetch_angelone_candles(
                                ao_client,
                                opt_exch,
                                opt_tok,
                                interval=intraday_tf,
                                range_str="1mo",
                                ttl_seconds=600,
                            )
                            raw_opt_bars = opt_raw.get("candles") or []
                            if raw_opt_bars:
                                sample_c = float(raw_opt_bars[-1].get("close") or 0.0)
                                if 0.0 < sample_c < spot_anchor * 0.4:
                                    for rb in raw_opt_bars:
                                        by_date.setdefault(rb["date"], []).append(rb)
                        except Exception:
                            by_date = {}
                        ao_opt_cache[cache_k] = by_date

                    real_map = ao_opt_cache[cache_k]
                    real_day = real_map.get(sess_date) or []
                    if len(real_day) >= max(4, int(len(sess_candles) * 0.6)):
                        aligned_day = _align_real_opt_to_spot(real_day, sess_candles)
                        if len(aligned_day) == len(sess_candles):
                            cur_opt = aligned_day
                            used_real = True
                            if prev_sess_date and real_map.get(prev_sess_date):
                                prev_opt = [dict(b) for b in real_map[prev_sess_date]]
                            elif prev_spot_candles:
                                prev_opt = _spot_to_option_candles(prev_spot_candles, strike, opt_type, iv, t_prev_sess, bar_minutes=bar_mins)

            if cur_opt is None:
                cur_opt = _spot_to_option_candles(sess_candles, strike, opt_type, iv, t_sess, bar_minutes=bar_mins)
                prev_opt = (
                    _spot_to_option_candles(prev_spot_candles, strike, opt_type, iv, t_prev_sess, bar_minutes=bar_mins)
                    if prev_spot_candles
                    else []
                )
            opt_sources[opt_type] = "REAL_OPTION" if used_real else "BS_ESTIMATED"
            opt_series[opt_type] = cur_opt
            opt_inds[opt_type] = compute_option_indicators(
                cur_opt,
                prev_opt,
                spot_candles=sess_candles,
                prev_spot_candles=prev_spot_candles,
            )

        if any(v == "REAL_OPTION" for v in opt_sources.values()):
            real_option_sessions += 1
        else:
            bs_estimated_sessions += 1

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
            mb = monthly_map[month_k]
            mb["pnl"] = round(mb["pnl"] + net_v, 2)
            mb["trades"] += 1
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
                    "price_source": trade_obj.get("price_source", "BS_ESTIMATED"),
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
                    "option_or_high": opt_inds[o_t]["option_or_high"],
                    "option_or_low": opt_inds[o_t]["option_or_low"],
                    "orb_30m_high": opt_inds[o_t]["orb_30m_high"],
                    "orb_1hr_high": opt_inds[o_t]["orb_1hr_high"],
                    "spot_orb_30m_high": opt_inds[o_t]["spot_orb_30m_high"],
                    "spot_orb_30m_low": opt_inds[o_t]["spot_orb_30m_low"],
                },
            }

        is_renko_bt = strategy_slug in RENKO_BUILTIN_SLUGS
        is_playbook_bt = strategy_slug in PLAYBOOK_5M_SLUGS
        start_bar = 0 if is_renko_bt else 1
        for bar_idx in range(start_bar, len(sess_candles)):
            hhmm = sess_candles[bar_idx]["time"].split(" ")[-1]

            # Manage open trade first (with gap & max-daily-loss forced exit protection)
            if open_trade is not None:
                o_type = open_trade["option_type"]
                bar = opt_series[o_type][bar_idx]
                o_ind = opt_inds[o_type]
                exit_opt = None
                reason = ""
                remaining_budget = abs(max_daily_loss) + daily_pnl
                cap_price = _calc_cap_exit_price(open_trade["entry"], remaining_budget)

                if strategy_slug in RENKO_BUILTIN_SLUGS:
                    brick_key = "renko_atr_bricks" if strategy_slug in RENKO_ATR_SLUGS else "renko_bricks"
                    bar_bricks = [b for b in (o_ind.get(brick_key) or []) if b["bar_idx"] == bar_idx]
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
                    playbook_reversal = False
                    if is_playbook_bt:
                        if strategy_slug == "supertrend_ema_rsi_5m":
                            st_d = o_ind.get("supertrend_dir") or []
                            if bar_idx < len(st_d) and int(st_d[bar_idx]) == -1:
                                playbook_reversal = True
                        elif strategy_slug == "option_orb_retest_5m":
                            or_hi_v = o_ind.get("option_or_high")
                            vw_s = o_ind.get("vwap") or []
                            if or_hi_v and float(bar["close"]) < float(or_hi_v) * 0.992 and (bar_idx >= len(vw_s) or float(bar["close"]) < float(vw_s[bar_idx])):
                                playbook_reversal = True
                        elif strategy_slug in ("ema9_ema20_vwap_rsi_5m", "pdh_pdl_retest_5m", "option_pdh_pdl_pullback"):
                            vw_s = o_ind.get("vwap") or []
                            e9_s = o_ind.get("ema9") or []
                            e20_s = o_ind.get("ema20") or o_ind.get("ema21") or []
                            rsi_s = o_ind.get("rsi14") or []
                            if (
                                bar_idx < min(len(vw_s), len(e9_s), len(e20_s))
                                and float(bar["close"]) < float(vw_s[bar_idx])
                                and float(e9_s[bar_idx]) < float(e20_s[bar_idx])
                                and (strategy_slug != "option_pdh_pdl_pullback" or bar_idx >= len(rsi_s) or float(rsi_s[bar_idx]) < 48.0)
                            ):
                                playbook_reversal = True

                    if bar["open"] <= open_trade["sl"]:
                        exit_opt = max(0.05, round(bar["open"] - slippage_pts, 2))
                        est_sl_chg = calculate_charges(open_trade["entry"], exit_opt, qty, brokerage_per_order)["total"]
                        if (daily_pnl + (exit_opt - open_trade["entry"]) * qty - est_sl_chg) <= -abs(max_daily_loss):
                            reason = "MAX_LOSS_CAP"
                        elif open_trade["sl"] >= open_trade["entry"]:
                            reason = "TRAIL_SL"
                        else:
                            reason = "SL"
                    elif bar["low"] <= cap_price and cap_price > open_trade["sl"]:
                        exit_opt = cap_price
                        reason = "MAX_LOSS_CAP"
                    elif bar["low"] <= open_trade["sl"]:
                        exit_opt = open_trade["sl"]
                        reason = "TRAIL_SL" if open_trade["sl"] >= open_trade["entry"] else "SL"
                    elif open_trade["target"] > 0 and bar["high"] >= open_trade["target"]:
                        exit_opt = open_trade["target"]
                        reason = "TARGET"
                    elif playbook_reversal:
                        exit_opt = max(0.05, round(bar["close"] - slippage_pts, 2))
                        reason = "TARGET" if exit_opt > open_trade["entry"] else "SL"
                    elif hhmm >= force_exit_time or bar_idx == len(sess_candles) - 1:
                        exit_opt = max(0.05, round(bar["close"] - slippage_pts, 2))
                        reason = "TIME_1510" if hhmm >= force_exit_time else "EOD"
                    else:
                        open_trade["peak"] = max(float(open_trade.get("peak", open_trade["entry"])), float(bar["high"]))
                        eff_tgt_pts = (open_trade["target"] - open_trade["entry"]) if open_trade["target"] > open_trade["entry"] else float(target_pts or 0.0)
                        open_trade["sl"] = compute_trailing_sl(
                            strategy_slug,
                            open_trade["entry"],
                            open_trade["sl"],
                            open_trade["peak"],
                            target_pts=eff_tgt_pts,
                            index_symbol=idx,
                            risk_pts=float(open_trade.get("risk_pts") or 0.0),
                            trail_mode=open_trade.get("trail_mode"),
                            trail_trigger_pts=trail_trigger_pts,
                            trail_dist_pts=trail_dist_pts,
                        )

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
            if is_in_no_trade_zone(hhmm, no_trade_start, no_trade_end):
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
                    params={
                        "target_pts": target_pts,
                        "sl_pts": sl_pts,
                        "lots": lots,
                        "vix": vix_val,
                        "timeframe": intraday_tf,
                        "option_type": opt_type,
                    },
                )
                if sig:
                    sig_opt = sig.get("option_type")
                    if sig_opt and str(sig_opt).upper() != opt_type:
                        continue
                    triggered.append((opt_type, sig))

            if triggered:
                triggered.sort(key=lambda item: item[1]["strength"], reverse=True)
                chosen_type, chosen_sig = triggered[0]
                entry_bar = opt_series[chosen_type][bar_idx]
                base_px = entry_bar["open"] if chosen_sig.get("entry_at") == "open" else entry_bar["close"]
                entry_opt = round(base_px + slippage_pts, 2)
                sig_has_targets = bool(
                    chosen_sig.get("target_price") is not None
                    and float(chosen_sig.get("target_price") or 0.0) > 0
                    and chosen_sig.get("sl_price") is not None
                    and float(chosen_sig.get("sl_price") or 0.0) > 0
                )
                is_renko_dynamic = strategy_slug in RENKO_BUILTIN_SLUGS or (
                    not is_playbook_bt and not sig_has_targets and target_pts <= 0 and sl_pts <= 0
                )
                risk_pts_v = 0.0
                if is_renko_dynamic:
                    tgt_price = 0.0
                    sl_price = 0.0
                elif is_playbook_bt:
                    raw_sl = float(chosen_sig.get("sl_price") or (entry_opt - max(5.0, opt_inds[chosen_type]["atr14"])))
                    tgt_price, sl_price, risk_pts_v = resolve_playbook_risk_targets(
                        entry_opt,
                        raw_sl,
                        opt_inds[chosen_type].get("atr14") or 10.0,
                        target_pts,
                        sl_pts,
                        r_multiple=playbook_r_multiple(strategy_slug),
                        max_risk_cap=playbook_risk_cap(strategy_slug, entry_opt, opt_inds[chosen_type].get("atr14") or 10.0),
                    )
                else:
                    if target_pts > 0:
                        tgt_price = round(entry_opt + target_pts, 2)
                    elif chosen_sig.get("target_price") is not None and float(chosen_sig.get("target_price") or 0.0) > 0:
                        tgt_price = round(float(chosen_sig["target_price"]), 2)
                    else:
                        tgt_price = 0.0
                    if chosen_sig.get("sl_mode") == "CANDLE_LOW_OR_PTS" and chosen_sig.get("sl_candle_low") is not None:
                        sl_price, _ = resolve_orb30_sl_price(
                            entry_opt,
                            float(chosen_sig["sl_candle_low"]),
                            sl_pts if sl_pts > 0 else 10.0,
                        )
                    elif sl_pts > 0:
                        sl_price = round(max(0.05, entry_opt - sl_pts), 2)
                    elif chosen_sig.get("sl_price") is not None and float(chosen_sig.get("sl_price") or 0.0) > 0:
                        sl_price = round(max(0.05, float(chosen_sig["sl_price"])), 2)
                    else:
                        sl_price = round(max(0.05, entry_opt * 0.85), 2)
                    if chosen_sig.get("risk_pts") is not None and float(chosen_sig.get("risk_pts") or 0.0) > 0:
                        risk_pts_v = round(float(chosen_sig["risk_pts"]), 2)
                    elif entry_opt > sl_price > 0:
                        risk_pts_v = round(max(1.0, entry_opt - sl_price), 2)
                open_trade = {
                    "option_type": chosen_type,
                    "contract": format_contract_symbol(idx, itm1[chosen_type], chosen_type),
                    "entry": entry_opt,
                    "entry_time": hhmm,
                    "target": tgt_price,
                    "sl": sl_price,
                    "peak": entry_opt,
                    "risk_pts": risk_pts_v,
                    "trail_mode": chosen_sig.get("trail_mode"),
                    "price_source": opt_sources.get(chosen_type, "BS_ESTIMATED"),
                }
                # If entered at candle open, evaluate intra-bar SL / Max-Loss / Target on this bar
                if chosen_sig.get("entry_at") == "open" and not is_renko_dynamic:
                    rem_budget = abs(max_daily_loss) + daily_pnl
                    cap_px = _calc_cap_exit_price(entry_opt, rem_budget)
                    if entry_bar["low"] <= cap_px and cap_px > sl_price:
                        _record_exit(open_trade, cap_px, "MAX_LOSS_CAP", hhmm)
                        open_trade = None
                        break
                    if entry_bar["low"] <= sl_price:
                        _record_exit(open_trade, sl_price, "SL", hhmm)
                        open_trade = None
                    elif tgt_price > 0 and entry_bar["high"] >= tgt_price:
                        _record_exit(open_trade, tgt_price, "TARGET", hhmm)
                        open_trade = None
                    else:
                        open_trade["peak"] = max(open_trade["peak"], float(entry_bar["high"]))
                        eff_tgt_pts = (tgt_price - entry_opt) if tgt_price > entry_opt else float(target_pts or 0.0)
                        open_trade["sl"] = compute_trailing_sl(
                            strategy_slug,
                            open_trade["entry"],
                            open_trade["sl"],
                            open_trade["peak"],
                            target_pts=eff_tgt_pts,
                            index_symbol=idx,
                            risk_pts=risk_pts_v,
                            trail_mode=open_trade.get("trail_mode"),
                            trail_trigger_pts=trail_trigger_pts,
                            trail_dist_pts=trail_dist_pts,
                        )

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

    sorted_months = sorted(monthly_map.keys())
    monthly_returns_out = []
    for idx_m, m_k in enumerate(sorted_months):
        mb = monthly_map[m_k]
        first_day_num = int(mb["first_date"][-2:]) if mb["first_date"] else 1
        # Mark starting boundary month as partial when the lookback cut began after day 5
        is_partial = (idx_m == 0 and first_day_num > 5)
        monthly_returns_out.append(
            {
                "month": m_k,
                "pnl": round(mb["pnl"], 2),
                "trades": mb["trades"],
                "sessions": mb["sessions"],
                "is_partial": is_partial,
            }
        )

    return {
        "strategy_slug": strategy_slug,
        "index_symbol": idx,
        "timeframe": intraday_tf,
        "strike_mode": format_strike_mode(itm_depth, anchor),
        "itm_depth": itm_depth,
        "period": norm_period,
        "data_source": data_source,
        "real_option_sessions": real_option_sessions,
        "bs_estimated_sessions": bs_estimated_sessions,
        "coverage_start": session_dates[0] if session_dates else "",
        "coverage_end": session_dates[-1] if session_dates else "",
        "coverage_note": coverage_note,
        "target_pts": target_pts,
        "sl_pts": sl_pts,
        "trail_trigger_pts": float(trail_trigger_pts or 0.0) if trail_trigger_pts is not None else None,
        "trail_dist_pts": float(trail_dist_pts or 0.0) if trail_dist_pts is not None else None,
        "net_pnl": round(cumulative_net, 2),
        "gross_pnl": round(total_gross, 2),
        "total_charges": round(total_charges, 2),
        "win_rate": win_rate,
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "sessions_count": len(session_dates),
        "profit_factor": profit_factor,
        "sharpe": sharpe,
        "max_drawdown": round(max_drawdown, 2),
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "equity_curve": equity_curve,
        "monthly_returns": monthly_returns_out,
        "trades": trades[-50:][::-1],
        "replay_date": replay_date,
        "replay_candles": replay_candles,
        "replay_contract": replay_contract,
        "replay_indicators": replay_indicators,
    }
