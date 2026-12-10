import base64
import hashlib
import hmac
import http.client
import json
import os
import select
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


def generate_totp(secret_base32: str, interval: int = 30, digits: int = 6) -> str:
    """
    Pure Python RFC 6238 TOTP generator for Angel One SmartAPI 2FA.
    """
    cleaned = secret_base32.strip().replace(" ", "").upper()
    if not cleaned:
        raise ValueError("TOTP secret is empty")
    pad = (-len(cleaned)) % 8
    key = base64.b32decode(cleaned + ("=" * pad), casefold=True)
    counter = int(time.time() // interval)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10**digits)).zfill(digits)


_TLS_POOL = threading.local()
_KEEPALIVE_MAX_IDLE_SEC = 28.0


def _get_pool_map() -> dict[tuple[str, int], tuple[http.client.HTTPSConnection, float]]:
    conns = getattr(_TLS_POOL, "conns", None)
    if conns is None:
        conns = {}
        _TLS_POOL.conns = conns
    return conns


def _close_pool_conn(key: tuple[str, int]) -> None:
    conns = _get_pool_map()
    entry = conns.pop(key, None)
    if entry:
        try:
            entry[0].close()
        except Exception:
            pass


def _is_socket_healthy(conn: http.client.HTTPSConnection, last_used: float, now_ts: float) -> bool:
    if (now_ts - last_used) >= _KEEPALIVE_MAX_IDLE_SEC:
        return False
    sock = getattr(conn, "sock", None)
    if sock is None:
        return False
    try:
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        if errored or readable:
            # Idle keep-alive socket has EOF/FIN or unexpected data -> discard cleanly before writing
            return False
    except Exception:
        return False
    return True


def _acquire_https_conn(host: str, port: int, timeout: float = 10.0) -> tuple[http.client.HTTPSConnection, bool]:
    key = (host, port)
    conns = _get_pool_map()
    now_ts = time.time()
    entry = conns.get(key)
    if entry is not None:
        conn, last_used = entry
        if _is_socket_healthy(conn, last_used, now_ts):
            return conn, True
        _close_pool_conn(key)

    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    conn.connect()
    try:
        if conn.sock is not None:
            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass
    conns[key] = (conn, time.time())
    return conn, False


def prewarm_host(base_url: str, timeout: float = 4.0) -> bool:
    """
    Pre-warms a thread-local TCP+TLS keep-alive socket to the broker API host
    without consuming any API rate-limit quota.
    """
    try:
        parsed = urllib.parse.urlsplit(base_url)
        host = parsed.hostname or ""
        if not host:
            return False
        port = parsed.port or 443
        _acquire_https_conn(host, port, timeout=timeout)
        return True
    except Exception:
        return False


def _http_json(url: str, method: str = "GET", headers: dict | None = None, body: dict | str | None = None) -> tuple[int, dict, int]:
    t0 = time.perf_counter()
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path_q = parsed.path or "/"
    if parsed.query:
        path_q = f"{path_q}?{parsed.query}"

    hdrs = {"Accept": "application/json", "User-Agent": "GammaDesk/1.0", "Connection": "keep-alive"}
    if headers:
        hdrs.update(headers)
    data_bytes = None
    if body is not None:
        if isinstance(body, dict):
            if hdrs.get("Content-Type") == "application/x-www-form-urlencoded":
                data_bytes = urllib.parse.urlencode(body).encode("utf-8")
            else:
                hdrs.setdefault("Content-Type", "application/json")
                data_bytes = json.dumps(body).encode("utf-8")
        else:
            data_bytes = body.encode("utf-8")

    if parsed.scheme != "https" or not host:
        req = urllib.request.Request(url, data=data_bytes, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                latency_ms = int((time.perf_counter() - t0) * 1000)
                raw_text = resp.read().decode("utf-8") or "{}"
                return resp.status, json.loads(raw_text), latency_ms
        except urllib.error.HTTPError as e:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            raw_err = e.read().decode("utf-8") or "{}"
            try:
                err_json = json.loads(raw_err)
            except Exception:
                err_json = {"message": raw_err}
            return e.code, err_json, latency_ms
        except urllib.error.URLError as e:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return 503, {"message": str(e.reason)}, latency_ms

    key = (host, port)
    is_idempotent = method.upper() in ("GET", "HEAD", "DELETE")
    max_attempts = 2 if is_idempotent else 1

    for attempt in range(max_attempts):
        try:
            conn, reused = _acquire_https_conn(host, port, timeout=10.0)
            try:
                conn.request(method.upper(), path_q, body=data_bytes, headers=hdrs)
                resp = conn.getresponse()
                raw_bytes = resp.read()
                conn_hdr = str(resp.getheader("Connection") or "").lower()
                latency_ms = int((time.perf_counter() - t0) * 1000)
                if conn_hdr == "close":
                    _close_pool_conn(key)
                else:
                    _get_pool_map()[key] = (conn, time.time())
                raw_text = raw_bytes.decode("utf-8", errors="replace") or "{}"
                try:
                    parsed_json = json.loads(raw_text)
                except Exception:
                    parsed_json = {"message": raw_text}
                return resp.status, parsed_json, latency_ms
            except (http.client.RemoteDisconnected, http.client.CannotSendRequest, ConnectionResetError, BrokenPipeError, TimeoutError, OSError) as net_exc:
                _close_pool_conn(key)
                if reused and is_idempotent and attempt + 1 < max_attempts:
                    continue
                latency_ms = int((time.perf_counter() - t0) * 1000)
                return 503, {"message": str(net_exc)}, latency_ms
        except Exception as outer_exc:
            _close_pool_conn(key)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return 503, {"message": str(outer_exc)}, latency_ms

    latency_ms = int((time.perf_counter() - t0) * 1000)
    return 503, {"message": "Connection failed"}, latency_ms


class ZerodhaKiteClient:
    BASE = "https://api.kite.trade"

    @staticmethod
    def login_url(api_key: str) -> str:
        return f"https://kite.trade/connect/login?v=3&api_key={urllib.parse.quote(api_key)}"

    @classmethod
    def exchange_session(cls, api_key: str, api_secret: str, request_token: str) -> dict:
        checksum = hashlib.sha256(f"{api_key}{request_token}{api_secret}".encode("utf-8")).hexdigest()
        status, data, latency = _http_json(
            f"{cls.BASE}/session/token",
            method="POST",
            headers={"X-Kite-Version": "3", "Content-Type": "application/x-www-form-urlencoded"},
            body={"api_key": api_key, "request_token": request_token, "checksum": checksum},
        )
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha HTTP {status}")
        return {"data": data.get("data", {}), "latency_ms": latency}

    def __init__(self, api_key: str, access_token: str):
        self.api_key = api_key
        self.access_token = access_token
        self.headers = {
            "X-Kite-Version": "3",
            "Authorization": f"token {api_key}:{access_token}",
        }

    def verify_and_margins(self) -> dict:
        status, data, latency = _http_json(f"{self.BASE}/user/margins", headers=self.headers)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha authentication error (HTTP {status})")
        d_obj = data.get("data") or {}
        eq = d_obj.get("equity") or {}
        avail_obj = eq.get("available") or {}
        used_obj = eq.get("utilised") or {}
        avail = float(avail_obj.get("live_balance") or eq.get("net") or 0.0)
        used = float(used_obj.get("debits") or 0.0)
        return {"margin_available": avail, "margin_used": used, "latency_ms": latency, "raw": d_obj}

    def get_positions(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/portfolio/positions", headers=self.headers)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha positions HTTP {status}")
        net = (data.get("data") or {}).get("net") or []
        return [
            {
                "broker": "zerodha",
                "symbol": p.get("tradingsymbol", ""),
                "exchange": p.get("exchange", ""),
                "qty": int(float(p.get("quantity") or 0)),
                "avg_price": float(p.get("average_price") or 0.0),
                "ltp": float(p.get("last_price") or 0.0),
                "pnl": float(p.get("pnl") or 0.0),
                "product": p.get("product", "NRML"),
            }
            for p in net
        ]

    def get_holdings(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/portfolio/holdings", headers=self.headers)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha holdings HTTP {status}")
        return data.get("data") or []

    def get_orders(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/orders", headers=self.headers)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha orders HTTP {status}")
        return data.get("data") or []

    def place_order(self, exchange: str, tradingsymbol: str, side: str, qty: int, order_type: str, price: float = 0.0, product: str = "NRML") -> dict:
        payload = {
            "tradingsymbol": tradingsymbol,
            "exchange": exchange,
            "transaction_type": side.upper(),
            "order_type": order_type.upper(),
            "quantity": str(qty),
            "product": product,
            "validity": "DAY",
        }
        if order_type.upper() in ("LIMIT", "SL"):
            payload["price"] = str(price)
        if order_type.upper() in ("SL", "SL-M"):
            payload["trigger_price"] = str(price)
        hdrs = {**self.headers, "Content-Type": "application/x-www-form-urlencoded"}
        status, data, latency = _http_json(f"{self.BASE}/orders/regular", method="POST", headers=hdrs, body=payload)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha order rejected (HTTP {status})")
        order_id = str((data.get("data") or {}).get("order_id") or "").strip()
        if not order_id:
            raise RuntimeError(data.get("message") or "Zerodha returned an empty order_id")
        return {"order_id": order_id, "latency_ms": latency}

    def cancel_order(self, order_id: str, variety: str = "regular") -> dict:
        status, data, _ = _http_json(f"{self.BASE}/orders/{variety}/{order_id}", method="DELETE", headers=self.headers)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha cancel rejected (HTTP {status})")
        return data

    def modify_order(self, order_id: str, qty: int, order_type: str, price: float = 0.0, variety: str = "regular") -> dict:
        payload = {
            "order_type": order_type.upper(),
            "quantity": str(qty),
            "validity": "DAY",
        }
        if order_type.upper() in ("LIMIT", "SL"):
            payload["price"] = str(price)
        if order_type.upper() in ("SL", "SL-M"):
            payload["trigger_price"] = str(price)
        hdrs = {**self.headers, "Content-Type": "application/x-www-form-urlencoded"}
        status, data, latency = _http_json(f"{self.BASE}/orders/{variety}/{order_id}", method="PUT", headers=hdrs, body=payload)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha modify rejected (HTTP {status})")
        return {"order_id": str((data.get("data") or {}).get("order_id") or order_id), "latency_ms": latency}

    def get_ltp(self, instruments: list[str]) -> dict:
        qs = "&".join(f"i={urllib.parse.quote(inst)}" for inst in instruments)
        status, data, latency = _http_json(f"{self.BASE}/quote/ltp?{qs}", headers=self.headers)
        if status >= 400 or data.get("status") == "error":
            raise RuntimeError(data.get("message") or f"Zerodha LTP HTTP {status}")
        return {"data": data.get("data") or {}, "latency_ms": latency}


class DhanHQClient:
    BASE = "https://api.dhan.co/v2"

    def __init__(self, client_id: str, access_token: str):
        self.client_id = client_id
        self.access_token = access_token
        self.headers = {
            "access-token": access_token,
            "client-id": client_id,
            "Content-Type": "application/json",
        }

    def verify_and_margins(self) -> dict:
        status, data, latency = _http_json(f"{self.BASE}/fundlimit", headers=self.headers)
        if status >= 400 or data.get("errorCode") or data.get("status") == "error":
            raise RuntimeError(data.get("errorMessage") or data.get("message") or f"Dhan authentication error (HTTP {status})")
        avail = float(data.get("availabelBalance") or data.get("availableBalance") or 0.0)
        used = float(data.get("utilizedAmount") or 0.0)
        return {"margin_available": avail, "margin_used": used, "latency_ms": latency, "raw": data}

    def get_positions(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/positions", headers=self.headers)
        if status >= 400:
            raise RuntimeError(data.get("errorMessage") or f"Dhan positions HTTP {status}")
        items = data if isinstance(data, list) else (data.get("data") or [])
        return [
            {
                "broker": "dhan",
                "symbol": p.get("tradingSymbol", ""),
                "exchange": p.get("exchangeSegment", ""),
                "qty": int(float(p.get("netQty") or 0)),
                "avg_price": float(p.get("costPrice") or 0.0),
                "ltp": float(p.get("drvOptionPrice") or p.get("buyAvg") or 0.0),
                "pnl": float(p.get("unrealizedProfit") or 0.0) + float(p.get("realizedProfit") or 0.0),
                "product": p.get("productType", "MARGIN"),
            }
            for p in items
        ]

    def get_holdings(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/holdings", headers=self.headers)
        if status >= 400:
            raise RuntimeError(data.get("errorMessage") or f"Dhan holdings HTTP {status}")
        return data if isinstance(data, list) else (data.get("data") or [])

    def get_orders(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/orders", headers=self.headers)
        if status >= 400:
            raise RuntimeError(data.get("errorMessage") or f"Dhan orders HTTP {status}")
        return data if isinstance(data, list) else (data.get("data") or [])

    def place_order(self, exchange_segment: str, security_id: str, side: str, qty: int, order_type: str, price: float = 0.0, product_type: str = "INTRADAY") -> dict:
        payload = {
            "dhanClientId": self.client_id,
            "transactionType": side.upper(),
            "exchangeSegment": exchange_segment,
            "productType": product_type,
            "orderType": "STOP_LOSS_MARKET" if order_type.upper() == "SL-M" else order_type.upper(),
            "validity": "DAY",
            "securityId": security_id,
            "quantity": int(qty),
            "price": price if order_type.upper() == "LIMIT" else 0,
            "triggerPrice": price if order_type.upper() in ("SL", "SL-M") else 0,
        }
        status, data, latency = _http_json(f"{self.BASE}/orders", method="POST", headers=self.headers, body=payload)
        if status >= 400 or data.get("errorCode"):
            raise RuntimeError(data.get("errorMessage") or f"Dhan order rejected (HTTP {status})")
        order_id = str(data.get("orderId") or "").strip()
        if not order_id:
            raise RuntimeError(data.get("errorMessage") or "Dhan returned an empty orderId")
        return {"order_id": order_id, "latency_ms": latency}

    def cancel_order(self, order_id: str) -> dict:
        status, data, _ = _http_json(f"{self.BASE}/orders/{order_id}", method="DELETE", headers=self.headers)
        if status >= 400:
            raise RuntimeError(data.get("errorMessage") or f"Dhan cancel rejected (HTTP {status})")
        return data

    def modify_order(self, order_id: str, qty: int, order_type: str, price: float = 0.0) -> dict:
        payload = {
            "dhanClientId": self.client_id,
            "orderId": order_id,
            "orderType": "STOP_LOSS_MARKET" if order_type.upper() == "SL-M" else order_type.upper(),
            "legName": "ENTRY_LEG",
            "quantity": int(qty),
            "price": price if order_type.upper() == "LIMIT" else 0,
            "triggerPrice": price if order_type.upper() in ("SL", "SL-M") else 0,
            "validity": "DAY",
        }
        status, data, latency = _http_json(f"{self.BASE}/orders/{order_id}", method="PUT", headers=self.headers, body=payload)
        if status >= 400 or data.get("errorCode"):
            raise RuntimeError(data.get("errorMessage") or f"Dhan modify rejected (HTTP {status})")
        return {"order_id": str(data.get("orderId") or order_id), "latency_ms": latency}

    def get_ltp(self, exchange_segment: str, security_ids: list[int]) -> dict:
        status, data, latency = _http_json(
            f"{self.BASE}/marketfeed/ltp",
            method="POST",
            headers=self.headers,
            body={exchange_segment: security_ids},
        )
        if status >= 400 or data.get("errorCode"):
            raise RuntimeError(data.get("errorMessage") or f"Dhan LTP HTTP {status}")
        return {"data": data.get("data") or {}, "latency_ms": latency}


class AngelOneClient:
    BASE = "https://apiconnect.angelone.in"

    @classmethod
    def login(cls, api_key: str, client_code: str, password_pin: str, totp_secret: str) -> dict:
        totp = generate_totp(totp_secret) if len(totp_secret.strip()) > 6 else totp_secret.strip()
        headers = {
            "X-PrivateKey": api_key,
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1",
            "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress": "00:00:00:00:00:00",
            "Content-Type": "application/json",
        }
        status, data, latency = _http_json(
            f"{cls.BASE}/rest/auth/angelbroking/user/v1/loginByPassword",
            method="POST",
            headers=headers,
            body={"clientcode": client_code, "password": password_pin, "totp": totp},
        )
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One login failed (HTTP {status})")
        d_obj = data.get("data") or {}
        return {
            "jwt_token": d_obj.get("jwtToken", ""),
            "refresh_token": d_obj.get("refreshToken", ""),
            "feed_token": d_obj.get("feedToken", ""),
            "latency_ms": latency,
        }

    def __init__(self, api_key: str, jwt_token: str):
        self.api_key = api_key
        self.jwt_token = jwt_token
        self.headers = {
            "Authorization": f"Bearer {jwt_token}",
            "X-PrivateKey": api_key,
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1",
            "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress": "00:00:00:00:00:00",
            "Content-Type": "application/json",
        }

    def verify_and_margins(self) -> dict:
        status, data, latency = _http_json(f"{self.BASE}/rest/secure/angelbroking/user/v1/getRMS", headers=self.headers)
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One RMS error (HTTP {status})")
        rms = data.get("data") or {}
        avail = float(rms.get("availablecash", 0.0) or 0.0)
        used = float(rms.get("utiliseddebits", 0.0) or 0.0)
        return {"margin_available": avail, "margin_used": used, "latency_ms": latency, "raw": rms}

    def get_positions(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/rest/secure/angelbroking/order/v1/getPosition", headers=self.headers)
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One positions HTTP {status}")
        items = data.get("data") or []
        return [
            {
                "broker": "angelone",
                "symbol": p.get("tradingsymbol", ""),
                "exchange": p.get("exchange", ""),
                "qty": int(float(p.get("netqty") or 0)),
                "avg_price": float(p.get("netprice") or 0.0),
                "ltp": float(p.get("ltp") or 0.0),
                "pnl": float(p.get("pnl") or 0.0),
                "product": p.get("producttype", "INTRADAY"),
            }
            for p in items
        ]

    def get_holdings(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/rest/secure/angelbroking/portfolio/v1/getAllHolding", headers=self.headers)
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One holdings HTTP {status}")
        return (data.get("data") or {}).get("holdings") or []

    def get_orders(self) -> list[dict]:
        status, data, _ = _http_json(f"{self.BASE}/rest/secure/angelbroking/order/v1/getOrderBook", headers=self.headers)
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One orders HTTP {status}")
        return data.get("data") or []

    def place_order(self, exchange: str, tradingsymbol: str, symboltoken: str, side: str, qty: int, order_type: str, price: float = 0.0, product_type: str = "INTRADAY") -> dict:
        payload = {
            "variety": "NORMAL",
            "tradingsymbol": tradingsymbol,
            "symboltoken": symboltoken,
            "transactiontype": side.upper(),
            "exchange": exchange,
            "ordertype": "STOPLOSS_MARKET" if order_type.upper() == "SL-M" else order_type.upper(),
            "producttype": product_type,
            "duration": "DAY",
            "price": str(price if order_type.upper() == "LIMIT" else 0),
            "triggerprice": str(price if order_type.upper() in ("SL", "SL-M") else 0),
            "quantity": str(qty),
        }
        status, data, latency = _http_json(f"{self.BASE}/rest/secure/angelbroking/order/v1/placeOrder", method="POST", headers=self.headers, body=payload)
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One order rejected (HTTP {status})")
        order_id = str((data.get("data") or {}).get("orderid") or "").strip()
        if not order_id:
            raise RuntimeError(data.get("message") or "Angel One returned an empty orderid")
        return {"order_id": order_id, "latency_ms": latency}

    def cancel_order(self, order_id: str, variety: str = "NORMAL") -> dict:
        status, data, _ = _http_json(
            f"{self.BASE}/rest/secure/angelbroking/order/v1/cancelOrder",
            method="POST",
            headers=self.headers,
            body={"variety": variety, "orderid": order_id},
        )
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One cancel rejected (HTTP {status})")
        return data

    def modify_order(
        self,
        order_id: str,
        exchange: str,
        tradingsymbol: str,
        symboltoken: str,
        qty: int,
        order_type: str,
        price: float = 0.0,
        product_type: str = "INTRADAY",
        variety: str = "NORMAL",
    ) -> dict:
        payload = {
            "variety": variety,
            "orderid": order_id,
            "ordertype": "STOPLOSS_MARKET" if order_type.upper() == "SL-M" else order_type.upper(),
            "producttype": product_type,
            "duration": "DAY",
            "price": str(price if order_type.upper() == "LIMIT" else 0),
            "triggerprice": str(price if order_type.upper() in ("SL", "SL-M") else 0),
            "quantity": str(qty),
            "tradingsymbol": tradingsymbol,
            "symboltoken": symboltoken,
            "exchange": exchange,
        }
        status, data, latency = _http_json(
            f"{self.BASE}/rest/secure/angelbroking/order/v1/modifyOrder",
            method="POST",
            headers=self.headers,
            body=payload,
        )
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One modify rejected (HTTP {status})")
        return {"order_id": str((data.get("data") or {}).get("orderid") or order_id), "latency_ms": latency}

    def get_ltp(self, exchange: str, tradingsymbol: str, symboltoken: str) -> dict:
        status, data, latency = _http_json(
            f"{self.BASE}/rest/secure/angelbroking/order/v1/getLtpData",
            method="POST",
            headers=self.headers,
            body={"exchange": exchange, "tradingsymbol": tradingsymbol, "symboltoken": symboltoken},
        )
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One LTP HTTP {status}")
        return {"data": data.get("data") or {}, "latency_ms": latency}

    def get_candle_data(self, exchange: str, symboltoken: str, interval: str, fromdate: str, todate: str) -> dict:
        tf_map = {
            "1m": "ONE_MINUTE",
            "3m": "THREE_MINUTE",
            "5m": "FIVE_MINUTE",
            "15m": "FIFTEEN_MINUTE",
            "1h": "ONE_HOUR",
            "1d": "ONE_DAY",
        }
        status, data, latency = _http_json(
            f"{self.BASE}/rest/secure/angelbroking/historical/v1/getCandleData",
            method="POST",
            headers=self.headers,
            body={
                "exchange": exchange,
                "symboltoken": symboltoken,
                "interval": tf_map.get(interval, interval),
                "fromdate": fromdate,
                "todate": todate,
            },
        )
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One historical candle HTTP {status}")
        return {"candles": data.get("data") or [], "latency_ms": latency}

    def get_market_quote(self, exchange_tokens: dict[str, list[str]], mode: str = "OHLC") -> dict:
        status, data, latency = _http_json(
            f"{self.BASE}/rest/secure/angelbroking/market/v1/quote/",
            method="POST",
            headers=self.headers,
            body={"mode": mode.upper(), "exchangeTokens": exchange_tokens},
        )
        if status >= 400 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Angel One quote HTTP {status}")
        fetched = (data.get("data") or {}).get("fetched") or []
        quotes: dict[str, dict] = {}
        for item in fetched:
            ex = str(item.get("exchange") or "").upper()
            tok = str(item.get("symbolToken") or "").strip()
            if ex and tok:
                quotes[f"{ex}:{tok}"] = item
        return {"quotes": quotes, "fetched": fetched, "latency_ms": latency}


IST = timezone(timedelta(hours=5, minutes=30))
ANGELONE_SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
INSTRUMENT_CACHE_PATH = os.path.join(os.path.dirname(__file__), "data", "instrument_master.json")


def _parse_angelone_expiry(exp_str: str) -> datetime | None:
    s = str(exp_str or "").strip().upper()
    if not s:
        return None
    for fmt in ("%d%b%Y", "%d%b%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def parse_scrip_master_rows(rows: list[dict]) -> dict[str, dict]:
    """
    Filters Angel One OpenAPIScripMaster rows down to NFO/BFO NIFTY & SENSEX OPTIDX contracts
    indexed by "<INDEX>|<YYYY-MM-DD>|<STRIKE_INT>|<CE|PE>".
    """
    indexed: dict[str, dict] = {}
    for row in rows:
        exch = str(row.get("exch_seg", "")).upper()
        inst = str(row.get("instrumenttype", "")).upper()
        name = str(row.get("name", "")).upper()
        if exch not in ("NFO", "BFO") or inst != "OPTIDX" or name not in ("NIFTY", "SENSEX"):
            continue
        sym = str(row.get("symbol", "")).upper()
        opt_type = "CE" if sym.endswith("CE") else ("PE" if sym.endswith("PE") else "")
        if not opt_type:
            continue
        exp_dt = _parse_angelone_expiry(row.get("expiry", ""))
        if exp_dt is None:
            continue
        try:
            raw_strike = float(row.get("strike", 0) or 0)
            # Angel One stores option strikes multiplied by 100 (e.g., 2580000.0 -> 25800)
            strike_int = int(round(raw_strike / 100.0)) if raw_strike > 100000 else int(round(raw_strike))
        except Exception:
            continue
        if strike_int <= 0:
            continue
        key = f"{name}|{exp_dt.strftime('%Y-%m-%d')}|{strike_int}|{opt_type}"
        indexed[key] = {
            "index_symbol": name,
            "exchange": exch,
            "tradingsymbol": sym,
            "symbol_token": str(row.get("token", "")),
            "expiry_date": exp_dt.strftime("%Y-%m-%d"),
            "expiry_label": exp_dt.strftime("%d %b %Y"),
            "strike": strike_int,
            "option_type": opt_type,
            "lot_size": int(float(row.get("lotsize", 65 if name == "NIFTY" else 20) or (65 if name == "NIFTY" else 20))),
        }
    return indexed


class InstrumentMasterCache:
    def __init__(self, cache_path: str = INSTRUMENT_CACHE_PATH):
        self.cache_path = cache_path
        self._lock = threading.Lock()
        self._contracts: dict[str, dict] = {}
        self._updated_at: float = 0.0
        self._last_error: str = ""
        self._load_disk()

    def _load_disk(self) -> None:
        try:
            if os.path.exists(self.cache_path):
                with open(self.cache_path, "r", encoding="utf-8") as f:
                    obj = json.load(f)
                self._contracts = obj.get("contracts") or {}
                self._updated_at = float(obj.get("updated_at") or 0.0)
        except Exception:
            self._contracts = {}

    def _save_disk(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump({"updated_at": self._updated_at, "contracts": self._contracts}, f)
        except Exception:
            pass

    def load_from_rows(self, rows: list[dict]) -> int:
        parsed = parse_scrip_master_rows(rows)
        with self._lock:
            self._contracts = parsed
            self._updated_at = time.time()
            self._last_error = ""
            self._save_disk()
        return len(parsed)

    def refresh(self, timeout_sec: int = 12) -> dict:
        try:
            req = urllib.request.Request(
                ANGELONE_SCRIP_MASTER_URL,
                headers={"User-Agent": "GammaDesk/1.0", "Accept": "application/json"},
            )
            t0 = time.perf_counter()
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
            count = self.load_from_rows(rows)
            return {
                "ok": True,
                "count": count,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "updated_at": datetime.now(IST).isoformat(),
            }
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
            return {"ok": False, "count": len(self._contracts), "error": str(exc)}

    def status(self) -> dict:
        with self._lock:
            age_sec = int(time.time() - self._updated_at) if self._updated_at > 0 else -1
            return {
                "contracts_count": len(self._contracts),
                "updated_at": datetime.fromtimestamp(self._updated_at, tz=IST).isoformat() if self._updated_at > 0 else "",
                "age_seconds": age_sec,
                "last_error": self._last_error,
            }

    def resolve_option_contract(
        self,
        index_symbol: str,
        strike: int,
        option_type: str,
        expiry_dt: datetime | None = None,
    ) -> dict:
        idx = index_symbol.upper()
        opt = option_type.upper()
        if expiry_dt is None:
            now = datetime.now(IST)
            target_weekday = 1 if idx == "NIFTY" else 3
            days_ahead = (target_weekday - now.weekday()) % 7
            if days_ahead == 0 and (now.hour > 15 or (now.hour == 15 and now.minute >= 30)):
                days_ahead = 7
            expiry_dt = (now + timedelta(days=days_ahead)).replace(hour=15, minute=30, second=0, microsecond=0)

        exp_ymd = expiry_dt.strftime("%Y-%m-%d")
        key = f"{idx}|{exp_ymd}|{int(strike)}|{opt}"
        with self._lock:
            hit = self._contracts.get(key)
            if hit:
                return {**hit, "source": "angelone_scrip_master"}
            # Fallback: nearest expiry matching same index/strike/option_type >= today
            candidates = [
                v for k, v in self._contracts.items()
                if v["index_symbol"] == idx and v["strike"] == int(strike) and v["option_type"] == opt and v["expiry_date"] >= datetime.now(IST).strftime("%Y-%m-%d")
            ]
            if candidates:
                candidates.sort(key=lambda c: c["expiry_date"])
                return {**candidates[0], "source": "angelone_scrip_master_nearest"}
            all_matching = [
                v for k, v in self._contracts.items()
                if v["index_symbol"] == idx and v["strike"] == int(strike) and v["option_type"] == opt
            ]
            if all_matching:
                all_matching.sort(key=lambda c: c["expiry_date"], reverse=True)
                return {**all_matching[0], "source": "angelone_scrip_master_fallback"}

        exchange = "NFO" if idx == "NIFTY" else "BFO"
        tradingsymbol = f"{idx}{expiry_dt.strftime('%d%b%y').upper()}{int(strike)}{opt}"
        return {
            "index_symbol": idx,
            "exchange": exchange,
            "tradingsymbol": tradingsymbol,
            "symbol_token": "",
            "expiry_date": exp_ymd,
            "expiry_label": expiry_dt.strftime("%d %b %Y"),
            "strike": int(strike),
            "option_type": opt,
            "lot_size": 65 if idx == "NIFTY" else 20,
            "source": "weekly_formula",
        }


instrument_master = InstrumentMasterCache()

