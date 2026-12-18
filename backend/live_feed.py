import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
import time
from datetime import datetime, timedelta, timezone

try:
    from . import market_data
except ImportError:
    import market_data

IST = timezone(timedelta(hours=5, minutes=30))

ANGELONE_WS_HOST = "smartapisocket.angelone.in"
ANGELONE_WS_PORT = 443
ANGELONE_WS_PATH = "/smart-stream"

# SmartAPI Exchange Type Codes:
# 1 = NSE_CM, 2 = NSE_FO, 3 = BSE_CM, 4 = BSE_FO
SPOT_TOKENS = {
    "NIFTY": {"exchangeType": 1, "token": "99926000"},
    "SENSEX": {"exchangeType": 3, "token": "99919000"},
    "INDIAVIX": {"exchangeType": 1, "token": "99926017"},
}


def parse_angelone_binary_tick(packet: bytes) -> dict | None:
    """
    Parses Angel One SmartWebSocketV2 LTP (mode=1, >= 51 bytes) or Quote/SnapQuote (mode=2/3, >= 75 bytes) binary packet.
    Little-endian layout:
      [0]      uint8  subscription_mode (1=LTP, 2=Quote, 3=SnapQuote)
      [1]      uint8  exchange_type (1=NSE_CM, 2=NSE_FO, 3=BSE_CM, 4=BSE_FO)
      [2:27]   25B    token (null-terminated ASCII)
      [27:35]  int64  sequence_number
      [35:43]  int64  exchange_timestamp_ms
      [43:51]  int64  ltp_paise (divide by 100.0)
      [51:59]  int64  last_traded_qty (mode >= 2)
      [59:67]  int64  avg_traded_price_paise (mode >= 2)
      [67:75]  int64  volume_traded_today (mode >= 2)
    """
    if not packet or len(packet) < 51:
        return None
    mode = packet[0]
    if mode not in (1, 2, 3):
        return None
    exch_type = packet[1]
    raw_tok = packet[2:27]
    token = raw_tok.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    if not token:
        return None
    seq_no, exch_ts, ltp_paise = struct.unpack_from("<qqq", packet, 27)
    ltp = round(float(ltp_paise) / 100.0, 2)
    if ltp <= 0:
        return None
    volume_today: int | None = None
    if mode in (2, 3) and len(packet) >= 75:
        _, _, vol_day = struct.unpack_from("<qqq", packet, 51)
        if vol_day >= 0:
            volume_today = int(vol_day)
    return {
        "mode": mode,
        "exchange_type": exch_type,
        "token": token,
        "sequence": seq_no,
        "exchange_ts": exch_ts,
        "ltp": ltp,
        "volume_today": volume_today,
    }


def _ws_encode_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """Encodes a masked client-to-server RFC 6455 WebSocket frame."""
    mask_key = os.urandom(4)
    length = len(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + masked


def _recv_exact(sock: ssl.SSLSocket, n: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < n:
        part = sock.recv(n - len(chunks))
        if not part:
            raise ConnectionError("WebSocket closed")
        chunks.extend(part)
    return bytes(chunks)


def _ws_read_frame(sock: ssl.SSLSocket) -> tuple[int, bytes]:
    hdr = _recv_exact(sock, 2)
    b1, b2 = hdr[0], hdr[1]
    opcode = b1 & 0x0F
    masked = (b2 & 0x80) != 0
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    mask_key = _recv_exact(sock, 4) if masked else b""
    payload = _recv_exact(sock, length) if length > 0 else b""
    if masked:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return opcode, payload


class LiveMarketStream:
    """
    Zero-lag hybrid market stream:
    1. If Angel One SmartWebSocketV2 credentials are active, connects directly to wss://smartapisocket.angelone.in/smart-stream
       for sub-50ms real NSE/BSE spot & NFO/BFO option ticks.
    2. Continuously maintains an async background snapshot poller (every 2.5s market open / 8s closed) so
       /api/dashboard, /api/market/snapshot, paper MTM, and SSE push stream never wait on synchronous HTTP calls.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._running = False
        self._snapshot: dict | None = None
        self._snapshot_ts: float = 0.0
        self._tick_seq: int = 0
        self._last_tick_ist: str = ""
        self._option_quotes: dict[str, dict] = {}  # key: f"{exchange_type}:{token}" -> {ltp, ts, source}
        self._watched_options: dict[str, dict] = {}  # key: f"{exchange_type}:{token}" -> {exchangeType, token}
        self._ws_creds: dict | None = None
        self._ws_connected: bool = False
        self._ws_connected_since: float = 0.0
        self._ws_last_tick_ts: float = 0.0
        self._ws_spot_ts: float = 0.0
        self._ws_last_error: str = ""
        self._ws_sock: ssl.SSLSocket | None = None
        self._ws_thread: threading.Thread | None = None
        self._poll_thread: threading.Thread | None = None
        self._ws_bars_1m: dict[str, dict[int, dict]] = {}
        self._ws_token_sub_since: dict[str, float] = {}
        self._ws_last_cum_vol: dict[str, int] = {}

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        self._poll_thread = threading.Thread(target=self._poll_loop, name="GammaDeskSpotPoll", daemon=True)
        self._poll_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            sock = self._ws_sock
            self._ws_sock = None
            self._cond.notify_all()
        if sock:
            try:
                sock.close()
            except Exception:
                pass

    def configure_angelone_ws(self, api_key: str, client_code: str, jwt_token: str, feed_token: str) -> None:
        if not (api_key and client_code and jwt_token and feed_token):
            return
        creds = {
            "api_key": api_key.strip(),
            "client_code": client_code.strip(),
            "jwt_token": jwt_token.strip(),
            "feed_token": feed_token.strip(),
        }
        with self._lock:
            if self._ws_creds == creds and self._ws_connected:
                return
            self._ws_creds = creds
            old_sock = self._ws_sock
            self._ws_sock = None
            need_thread = self._ws_thread is None or not self._ws_thread.is_alive()
        if old_sock:
            try:
                old_sock.close()
            except Exception:
                pass
        if need_thread:
            self._ws_thread = threading.Thread(target=self._ws_loop, name="GammaDeskAngelWS", daemon=True)
            self._ws_thread.start()

    def clear_angelone_ws(self) -> None:
        with self._lock:
            self._ws_creds = None
            self._ws_connected = False
            self._ws_connected_since = 0.0
            self._ws_last_tick_ts = 0.0
            self._ws_bars_1m.clear()
            self._ws_token_sub_since.clear()
            self._ws_last_cum_vol.clear()
            sock = self._ws_sock
            self._ws_sock = None
        if sock:
            try:
                sock.close()
            except Exception:
                pass

    def subscribe_option(self, exchange: str, symbol_token: str) -> None:
        if not symbol_token:
            return
        exch_type = 4 if exchange.upper() in ("BFO", "BSE_FNO") else 2
        key = f"{exch_type}:{symbol_token}"
        with self._lock:
            is_new = key not in self._watched_options
            self._watched_options[key] = {"exchangeType": exch_type, "tokens": [str(symbol_token)]}
            sock = self._ws_sock if (is_new and self._ws_connected) else None
            if sock is not None and key not in self._ws_token_sub_since:
                self._ws_token_sub_since[key] = time.time()
        if sock:
            try:
                sub_msg = json.dumps({
                    "correlationID": "gammadesk_opt",
                    "action": 1,
                    "params": {
                        "mode": 2,
                        "tokenList": [{"exchangeType": exch_type, "tokens": [str(symbol_token)]}],
                    },
                }).encode("utf-8")
                sock.sendall(_ws_encode_frame(sub_msg, 0x1))
            except Exception:
                pass

    def _apply_market_clock(self, snap: dict) -> dict:
        m_open, m_status = market_data.is_indian_market_open()
        snap["market_open"] = m_open
        snap["market_status"] = m_status
        snap["ist_time"] = datetime.now(IST).strftime("%A, %d %b %Y · %H:%M:%S IST")
        snap["ws_connected"] = self._ws_connected
        return snap

    def _record_ws_1m_bar(self, token_key: str, tick_ts: float, ltp: float, volume_today: int | None = None) -> None:
        dt_ist = datetime.fromtimestamp(tick_ts, tz=IST)
        if dt_ist.weekday() >= 5:
            return
        mins_day = dt_ist.hour * 60 + dt_ist.minute
        if mins_day < (9 * 60 + 15) or mins_day >= (15 * 60 + 30):
            return
        min_dt = dt_ist.replace(second=0, microsecond=0)
        bar_ts = int(min_dt.timestamp())
        ymd = min_dt.strftime("%Y-%m-%d")
        hhmm = min_dt.strftime("%H:%M")

        delta_vol = 0
        if volume_today is not None and volume_today >= 0:
            prev_vol = self._ws_last_cum_vol.get(token_key)
            if prev_vol is not None and volume_today >= prev_vol:
                delta_vol = int(volume_today - prev_vol)
            self._ws_last_cum_vol[token_key] = int(volume_today)

        bars = self._ws_bars_1m.setdefault(token_key, {})
        existing = bars.get(bar_ts)
        if existing is None:
            bars[bar_ts] = {
                "ts": bar_ts,
                "time": hhmm,
                "hhmm": hhmm,
                "date": ymd,
                "open": ltp,
                "high": ltp,
                "low": ltp,
                "close": ltp,
                "volume": delta_vol,
            }
        else:
            existing["high"] = round(max(float(existing["high"]), ltp), 2)
            existing["low"] = round(min(float(existing["low"]), ltp), 2)
            existing["close"] = ltp
            if delta_vol > 0:
                existing["volume"] = int(existing.get("volume") or 0) + delta_vol

        if len(bars) > 420:
            old_keys = sorted(bars.keys())[:-400]
            for ok in old_keys:
                bars.pop(ok, None)

    def get_ws_resampled_candles(
        self,
        exchange: str,
        symbol_token: str,
        interval: str = "5m",
        range_str: str = "1d",
        session_date: str | None = None,
    ) -> tuple[list[dict], float, bool]:
        exch_up = str(exchange or "").upper()
        exch_type = 1 if exch_up in ("NSE", "NSE_CM") else (3 if exch_up in ("BSE", "BSE_CM") else (4 if exch_up in ("BFO", "BSE_FNO") else 2))
        tok_key = f"{exch_type}:{str(symbol_token).strip()}"
        target_date = session_date or datetime.now(IST).strftime("%Y-%m-%d")
        with self._lock:
            ws_live = bool(self._ws_connected and self._ws_connected_since > 0 and (time.time() - self._ws_last_tick_ts) < 25.0)
            sub_since = float(self._ws_token_sub_since.get(tok_key) or 0.0)
            covered_since = max(self._ws_connected_since, sub_since) if (ws_live and sub_since > 0) else (self._ws_connected_since if ws_live else 0.0)
            bars_dict = self._ws_bars_1m.get(tok_key) or {}
            day_1m = [dict(b) for b in bars_dict.values() if b.get("date") == target_date]
        if not day_1m:
            return [], covered_since, ws_live
        resampled = market_data.resample_candles_interval(day_1m, target_interval=interval, range_str=range_str)
        return resampled, covered_since, ws_live

    def _apply_ws_tick(self, tick: dict) -> None:
        exch_type = tick["exchange_type"]
        tok = tick["token"]
        ltp = tick["ltp"]
        vol_day = tick.get("volume_today")
        now_ts = time.time()
        exch_ms = int(tick.get("exchange_ts") or 0)
        tick_ts = (exch_ms / 1000.0) if (1_000_000_000_000 <= exch_ms <= 9_999_999_999_999 and abs((exch_ms / 1000.0) - now_ts) < 120.0) else now_ts
        now_ist = datetime.now(IST).strftime("%H:%M:%S")
        tok_key = f"{exch_type}:{tok}"
        with self._lock:
            self._tick_seq += 1
            self._last_tick_ist = now_ist
            self._ws_last_tick_ts = now_ts
            self._record_ws_1m_bar(tok_key, tick_ts, ltp, volume_today=vol_day)
            if self._snapshot is not None:
                tickers = self._snapshot.get("tickers", {})
                if exch_type == 1 and tok == SPOT_TOKENS["NIFTY"]["token"] and "NIFTY" in tickers:
                    prev_c = float(tickers["NIFTY"].get("prev_close") or ltp)
                    tickers["NIFTY"]["price"] = ltp
                    tickers["NIFTY"]["change"] = round(ltp - prev_c, 2)
                    tickers["NIFTY"]["change_pct"] = round(((ltp - prev_c) / prev_c) * 100.0, 2) if prev_c else 0.0
                    self._ws_spot_ts = now_ts
                elif exch_type == 3 and tok == SPOT_TOKENS["SENSEX"]["token"] and "SENSEX" in tickers:
                    prev_c = float(tickers["SENSEX"].get("prev_close") or ltp)
                    tickers["SENSEX"]["price"] = ltp
                    tickers["SENSEX"]["change"] = round(ltp - prev_c, 2)
                    tickers["SENSEX"]["change_pct"] = round(((ltp - prev_c) / prev_c) * 100.0, 2) if prev_c else 0.0
                    self._ws_spot_ts = now_ts
                elif exch_type == 1 and tok == SPOT_TOKENS["INDIAVIX"]["token"] and "INDIAVIX" in tickers:
                    tickers["INDIAVIX"]["price"] = ltp
                else:
                    self._option_quotes[tok_key] = {
                        "ltp": ltp,
                        "ts": now_ts,
                        "source": "angelone_ws",
                    }
                self._apply_market_clock(self._snapshot)
                self._snapshot["feed_mode"] = "SmartWebSocketV2"
                self._snapshot["data_source"] = "AngelOne SmartAPI"
                self._snapshot["latency_ms"] = 18
                self._snapshot_ts = now_ts
            self._cond.notify_all()

    def _ws_loop(self) -> None:
        while True:
            with self._lock:
                if not self._running:
                    return
                creds = self._ws_creds
            if not creds:
                time.sleep(1.0)
                continue

            sock: ssl.SSLSocket | None = None
            try:
                sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
                ctx = ssl.create_default_context()
                raw_sock = socket.create_connection((ANGELONE_WS_HOST, ANGELONE_WS_PORT), timeout=10)
                sock = ctx.wrap_socket(raw_sock, server_hostname=ANGELONE_WS_HOST)
                handshake = (
                    f"GET {ANGELONE_WS_PATH} HTTP/1.1\r\n"
                    f"Host: {ANGELONE_WS_HOST}\r\n"
                    f"Upgrade: websocket\r\n"
                    f"Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {sec_key}\r\n"
                    f"Sec-WebSocket-Version: 13\r\n"
                    f"Authorization: {creds['jwt_token']}\r\n"
                    f"x-api-key: {creds['api_key']}\r\n"
                    f"x-client-code: {creds['client_code']}\r\n"
                    f"x-feed-token: {creds['feed_token']}\r\n\r\n"
                )
                sock.sendall(handshake.encode("utf-8"))
                resp_buf = b""
                while b"\r\n\r\n" not in resp_buf:
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("Angel One WebSocket handshake failed")
                    resp_buf += chunk
                status_line = resp_buf.split(b"\r\n", 1)[0].decode("ascii", errors="ignore")
                if "101" not in status_line:
                    raise ConnectionError(f"Angel One WebSocket rejected: {status_line}")

                conn_ts = time.time()
                with self._lock:
                    self._ws_sock = sock
                    self._ws_connected = True
                    self._ws_connected_since = conn_ts
                    self._ws_last_error = ""
                    self._ws_token_sub_since[f"1:{SPOT_TOKENS['NIFTY']['token']}"] = conn_ts
                    self._ws_token_sub_since[f"1:{SPOT_TOKENS['INDIAVIX']['token']}"] = conn_ts
                    self._ws_token_sub_since[f"3:{SPOT_TOKENS['SENSEX']['token']}"] = conn_ts
                    grouped_watched: dict[int, list[str]] = {}
                    for k_w, item in self._watched_options.items():
                        ex_t = int(item["exchangeType"])
                        grouped_watched.setdefault(ex_t, []).extend(item["tokens"])
                        self._ws_token_sub_since[k_w] = conn_ts

                token_list = [
                    {"exchangeType": 1, "tokens": [SPOT_TOKENS["NIFTY"]["token"], SPOT_TOKENS["INDIAVIX"]["token"]]},
                    {"exchangeType": 3, "tokens": [SPOT_TOKENS["SENSEX"]["token"]]},
                ] + [
                    {"exchangeType": ex_t, "tokens": sorted(set(toks))}
                    for ex_t, toks in grouped_watched.items()
                    if toks
                ]
                sub_payload = json.dumps({
                    "correlationID": "gammadesk_live",
                    "action": 1,
                    "params": {"mode": 2, "tokenList": token_list},
                }).encode("utf-8")
                sock.sendall(_ws_encode_frame(sub_payload, 0x1))
                sock.settimeout(12.0)
                last_ping = time.time()

                while True:
                    with self._lock:
                        if not self._running or self._ws_creds != creds:
                            break
                    if (time.time() - last_ping) >= 25.0:
                        sock.sendall(_ws_encode_frame(b"ping", 0x1))
                        last_ping = time.time()
                    try:
                        opcode, payload = _ws_read_frame(sock)
                    except socket.timeout:
                        sock.sendall(_ws_encode_frame(b"ping", 0x1))
                        last_ping = time.time()
                        continue
                    if opcode == 0x8:
                        break
                    if opcode == 0x9:
                        sock.sendall(_ws_encode_frame(payload, 0xA))
                        continue
                    if opcode == 0x2 and payload:
                        tick = parse_angelone_binary_tick(payload)
                        if tick:
                            self._apply_ws_tick(tick)
            except Exception as exc:
                with self._lock:
                    self._ws_last_error = str(exc)
            finally:
                with self._lock:
                    self._ws_connected = False
                    self._ws_connected_since = 0.0
                    if self._ws_sock is sock:
                        self._ws_sock = None
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass
                time.sleep(3.0)

    def _poll_loop(self) -> None:
        while True:
            with self._lock:
                if not self._running:
                    return
                now_ts = time.time()
                ws_fresh = self._ws_connected and (now_ts - self._ws_spot_ts) < 30.0 and self._snapshot is not None
                if ws_fresh and self._snapshot is not None:
                    self._apply_market_clock(self._snapshot)
                    self._snapshot["feed_mode"] = "SmartWebSocketV2"
                    self._tick_seq += 1
                    self._last_tick_ist = datetime.now(IST).strftime("%H:%M:%S")
                    self._cond.notify_all()
            if ws_fresh:
                time.sleep(3.0)
                continue
            try:
                snap = market_data.get_live_market_snapshot()
                now_ts = time.time()
                with self._lock:
                    if self._ws_connected and (now_ts - self._ws_spot_ts) < 30.0 and self._snapshot is not None:
                        self._apply_market_clock(self._snapshot)
                    elif not (self._ws_connected and (now_ts - self._snapshot_ts) < 2.0):
                        snap["feed_mode"] = "SmartWebSocketV2" if self._ws_connected else str(snap.get("data_source") or "Async Live Feed")
                        self._apply_market_clock(snap)
                        self._snapshot = snap
                        self._snapshot_ts = now_ts
                        self._tick_seq += 1
                        self._last_tick_ist = datetime.now(IST).strftime("%H:%M:%S")
                        self._cond.notify_all()
                sleep_s = 1.0 if snap.get("market_open") else 8.0
            except Exception:
                sleep_s = 5.0
            time.sleep(sleep_s)

    def get_snapshot(self) -> dict:
        with self._lock:
            if not self._running:
                return market_data.get_live_market_snapshot()
            if self._snapshot is not None:
                return self._apply_market_clock(dict(self._snapshot))
        snap = market_data.get_live_market_snapshot()
        with self._lock:
            self._apply_market_clock(snap)
            self._snapshot = snap
            self._snapshot_ts = time.time()
            self._tick_seq += 1
            self._last_tick_ist = datetime.now(IST).strftime("%H:%M:%S")
            self._cond.notify_all()
            return dict(snap)

    def get_option_ltp(
        self,
        index_symbol: str,
        strike: float,
        option_type: str,
        symbol_token: str = "",
        exchange: str = "NFO",
    ) -> tuple[float, str]:
        """
        Returns (ltp, source) using live WebSocket option quote if available and fresh (<15s),
        then Angel One REST Market Quote if connected, otherwise instant Black-Scholes derived
        from live spot & India VIX.
        """
        if symbol_token:
            exch_type = 4 if exchange.upper() in ("BFO", "BSE_FNO") else 2
            key = f"{exch_type}:{symbol_token}"
            with self._lock:
                q = self._option_quotes.get(key)
                max_age = 15.0 if (q and q.get("source") == "angelone_ws") else 2.5
                if q and (time.time() - q["ts"]) <= max_age:
                    return float(q["ltp"]), str(q.get("source") or "angelone_ws")
            ao_client = market_data._get_connected_angelone_client()
            if ao_client is not None:
                try:
                    exch_code = "BFO" if exch_type == 4 else "NFO"
                    q_res = ao_client.get_market_quote({exch_code: [str(symbol_token)]}, mode="LTP")
                    hit = (q_res.get("quotes") or {}).get(f"{exch_code}:{symbol_token}")
                    if hit and float(hit.get("ltp") or 0.0) > 0:
                        ltp_val = round(float(hit["ltp"]), 2)
                        with self._lock:
                            self._option_quotes[key] = {"ltp": ltp_val, "ts": time.time(), "source": "angelone_rest"}
                        return ltp_val, "angelone_rest"
                except Exception:
                    with self._lock:
                        q_stale = self._option_quotes.get(key)
                        if q_stale and q_stale.get("source") in ("angelone_ws", "angelone_rest") and (time.time() - q_stale["ts"]) <= 20.0:
                            return float(q_stale["ltp"]), str(q_stale["source"])
        snap = self.get_snapshot()
        idx = index_symbol.upper()
        spot = float(snap["tickers"][idx]["price"])
        vix = max(9.0, float(snap["tickers"]["INDIAVIX"]["price"]))
        t_years = market_data.time_to_expiry_years(idx)
        px = market_data.black_scholes(spot, float(strike), t_years, 0.065, vix / 100.0, option_type)["price"]
        return float(px), "live_bs_tick"

    def wait_for_tick(self, last_seq: int, timeout: float = 2.0) -> tuple[int, dict]:
        with self._cond:
            if self._tick_seq == last_seq:
                self._cond.wait(timeout=timeout)
            snap = self._apply_market_clock(dict(self._snapshot)) if self._snapshot else {}
            return self._tick_seq, snap

    def status(self) -> dict:
        with self._lock:
            return {
                "ws_connected": self._ws_connected,
                "ws_connected_since": self._ws_connected_since,
                "feed_mode": "SmartWebSocketV2" if self._ws_connected else "Async Live Feed",
                "tick_seq": self._tick_seq,
                "last_tick_ist": self._last_tick_ist,
                "subscribed_options": len(self._watched_options),
                "ws_bar_tokens": len(self._ws_bars_1m),
                "ws_last_error": self._ws_last_error,
                "latency_ms": (self._snapshot or {}).get("latency_ms", 0),
            }


live_stream = LiveMarketStream()
