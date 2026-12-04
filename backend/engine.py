import json
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db
import market_data
import brokers
import live_feed


_DAILY_REFRESH_ATTEMPTS: dict[tuple[int, str], float] = {}
_LIVE_FAST_RECONCILE_UNTIL: dict[int, float] = {}
_AUTO_CHASED_ORDERS: dict[str, float] = {}


def _mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 6:
        return "*" * len(val)
    return val[:3] + "•" * (len(val) - 6) + val[-3:]


def _get_bearer_token(headers, qs: dict | None = None) -> str:
    auth = headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    if qs and qs.get("token"):
        return str(qs["token"][0]).strip()
    cookie_hdr = headers.get("Cookie", "")
    if cookie_hdr:
        for part in cookie_hdr.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "gammadesk_session" and v:
                return v.strip()
    return ""


def _broker_session_cutoff(now_dt: datetime | None = None) -> datetime:
    now = now_dt or db.now_ist()
    cutoff = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if now < cutoff:
        cutoff = cutoff - timedelta(days=1)
    return cutoff


def is_broker_session_stale(last_verified_at: str, now_dt: datetime | None = None) -> bool:
    if not last_verified_at:
        return True
    try:
        dt = datetime.fromisoformat(str(last_verified_at))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=db.IST)
        return dt < _broker_session_cutoff(now_dt)
    except Exception:
        return True


def _is_auth_error_msg(err_text: str) -> bool:
    low = str(err_text or "").lower()
    return any(
        kw in low
        for kw in (
            "401",
            "403",
            "token",
            "session",
            "expired",
            "invalid",
            "unauth",
            "jwt",
            "login",
            "ag8001",
            "ab1010",
            "dh-901",
        )
    )


def _refresh_angelone_session_if_possible(conn, user_id: int, b_row) -> str | None:
    if not b_row or b_row["broker_code"] != "angelone":
        return None
    if not (b_row["api_key"] and b_row["client_id"] and b_row["password_pin"] and b_row["totp_secret"]):
        return None
    try:
        res = brokers.AngelOneClient.login(
            b_row["api_key"],
            b_row["client_id"],
            b_row["password_pin"],
            b_row["totp_secret"],
        )
        jwt_tok = res.get("jwt_token", "")
        feed_tok = res.get("feed_token", "")
        if jwt_tok:
            client = brokers.AngelOneClient(b_row["api_key"], jwt_tok)
            margins = client.verify_and_margins()
            ts = db.now_ist_iso()
            conn.execute(
                """
                UPDATE broker_connections
                SET access_token = ?, feed_token = ?, status = 'CONNECTED',
                    feed_latency_ms = ?, margin_available = ?, margin_used = ?,
                    last_verified_at = ?, last_error = '', updated_at = ?
                WHERE id = ?
                """,
                (
                    jwt_tok,
                    feed_tok,
                    margins["latency_ms"],
                    margins["margin_available"],
                    margins["margin_used"],
                    ts,
                    ts,
                    b_row["id"],
                ),
            )
            live_feed.live_stream.configure_angelone_ws(b_row["api_key"], b_row["client_id"], jwt_tok, feed_tok)
            _warm_option_subscriptions()
            db.add_log(
                conn,
                user_id,
                "INFO",
                "angelone",
                f"Daily Angel One login completed via TOTP · Margin ₹{margins['margin_available']:,.2f} · RTT {margins['latency_ms']}ms",
            )
            return jwt_tok
    except Exception as exc:
        ts = db.now_ist_iso()
        conn.execute(
            "UPDATE broker_connections SET status = 'EXPIRED', last_error = ?, updated_at = ? WHERE id = ?",
            (f"Daily Angel One login failed: {exc}", ts, b_row["id"]),
        )
        db.add_log(conn, user_id, "WARN", "angelone", f"Daily Angel One login failed: {exc}")
    return None


def _ensure_daily_broker_sessions(
    conn,
    user_id: int,
    *,
    force_refresh: bool = False,
    now_dt: datetime | None = None,
) -> dict:
    """
    Validates that CONNECTED broker sessions belong to today's trading day (after 06:00 IST reset).
    - Angel One with saved API Key + Client Code + PIN + TOTP automatically re-authenticates daily.
    - Zerodha / Dhan (or JWT-only Angel One) whose session predates today's 06:00 IST cutoff are marked EXPIRED
      instead of misleadingly remaining CONNECTED with dead tokens.
    """
    rows = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? ORDER BY is_primary DESC, id ASC",
        (user_id,),
    ).fetchall()
    now_ts = time.time()
    refreshed: list[str] = []
    expired: list[str] = []
    valid: list[str] = []
    changed = False

    for r in rows:
        code = r["broker_code"]
        status = str(r["status"] or "DISCONNECTED")
        stale = is_broker_session_stale(str(r["last_verified_at"] or ""), now_dt=now_dt)

        if code == "angelone" and (status in ("CONNECTED", "EXPIRED") or (force_refresh and r["api_key"] and r["client_id"])):
            has_totp_creds = bool(r["api_key"] and r["client_id"] and r["password_pin"] and r["totp_secret"])
            if stale or force_refresh:
                last_try = _DAILY_REFRESH_ATTEMPTS.get((user_id, code), 0.0)
                if has_totp_creds and (force_refresh or (now_ts - last_try) >= 180.0):
                    _DAILY_REFRESH_ATTEMPTS[(user_id, code)] = now_ts
                    new_jwt = _refresh_angelone_session_if_possible(conn, user_id, r)
                    changed = True
                    if new_jwt:
                        refreshed.append(code)
                    else:
                        expired.append(code)
                elif not has_totp_creds and status == "CONNECTED" and stale:
                    ts = db.now_ist_iso()
                    msg = "Daily broker session expired (resets 06:00 IST) · Re-login required for today"
                    conn.execute(
                        "UPDATE broker_connections SET status = 'EXPIRED', access_token = '', feed_token = '', last_error = ?, updated_at = ? WHERE id = ?",
                        (msg, ts, r["id"]),
                    )
                    live_feed.live_stream.clear_angelone_ws()
                    db.add_log(conn, user_id, "WARN", code, msg)
                    changed = True
                    expired.append(code)
                elif status == "EXPIRED":
                    expired.append(code)
            else:
                valid.append(code)
        elif status == "CONNECTED" and stale:
            ts = db.now_ist_iso()
            msg = "Daily broker token expired (resets 06:00 IST) · Complete today's daily login"
            conn.execute(
                "UPDATE broker_connections SET status = 'EXPIRED', access_token = '', last_error = ?, updated_at = ? WHERE id = ?",
                (msg, ts, r["id"]),
            )
            db.add_log(conn, user_id, "WARN", code, f"{code.upper()}: {msg}")
            changed = True
            expired.append(code)
        elif status == "CONNECTED":
            if force_refresh and r["access_token"]:
                try:
                    if code == "zerodha":
                        margins = brokers.ZerodhaKiteClient(r["api_key"], r["access_token"]).verify_and_margins()
                    elif code == "dhan":
                        margins = brokers.DhanHQClient(r["client_id"], r["access_token"]).verify_and_margins()
                    else:
                        margins = brokers.AngelOneClient(r["api_key"], r["access_token"]).verify_and_margins()
                    ts = db.now_ist_iso()
                    conn.execute(
                        "UPDATE broker_connections SET feed_latency_ms = ?, margin_available = ?, margin_used = ?, last_verified_at = ?, last_error = '', updated_at = ? WHERE id = ?",
                        (margins["latency_ms"], margins["margin_available"], margins["margin_used"], ts, ts, r["id"]),
                    )
                    changed = True
                    valid.append(code)
                except Exception as exc:
                    ts = db.now_ist_iso()
                    err_s = str(exc)
                    if _is_auth_error_msg(err_s):
                        conn.execute(
                            "UPDATE broker_connections SET status = 'EXPIRED', access_token = '', last_error = ?, updated_at = ? WHERE id = ?",
                            (f"Daily login required: {err_s}", ts, r["id"]),
                        )
                        changed = True
                        expired.append(code)
            else:
                valid.append(code)
        elif status == "EXPIRED":
            expired.append(code)

    if changed:
        conn.commit()
    return {"refreshed": refreshed, "expired": expired, "valid": valid}


def _round_tick_05(val: float) -> float:
    return max(0.05, round(round(float(val) / 0.05) * 0.05, 2))


def _live_aggressive_buffer(price: float) -> float:
    p = max(0.0, float(price or 0.0))
    return round(min(12.0, max(2.0, p * 0.015)), 2)


def _close_live_broker_position(conn, user_id: int, pos, exit_p: float, reason: str) -> str:
    """
    Sends a real SELL aggressive limit exit order to the connected broker for a LIVE position.
    Returns the broker exit order ID or empty string if broker unavailable.
    """
    broker_code = str(pos["broker_code"] or "angelone").lower()
    if broker_code == "paper":
        return ""
    b_row = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
        (user_id, broker_code),
    ).fetchone()
    if not b_row or b_row["status"] != "CONNECTED" or not b_row["access_token"]:
        return ""

    idx = str(pos["index_symbol"] or "NIFTY").upper()
    exchange = market_data.INDEX_CONFIG.get(idx, market_data.INDEX_CONFIG["NIFTY"])["exchange"]
    resolved = brokers.instrument_master.resolve_option_contract(idx, int(pos["strike"]), str(pos["option_type"]))
    tradingsymbol = resolved["tradingsymbol"]
    symbol_token = resolved["symbol_token"]
    qty = int(pos["qty"])
    limit_exit = _round_tick_05(max(0.05, float(exit_p) - _live_aggressive_buffer(float(exit_p))))

    try:
        if broker_code == "zerodha":
            client = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"])
            res = client.place_order(exchange, tradingsymbol, "SELL", qty, "LIMIT", limit_exit)
        elif broker_code == "dhan":
            if not symbol_token:
                return ""
            client = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"])
            res = client.place_order("NSE_FNO" if exchange == "NFO" else "BSE_FNO", symbol_token, "SELL", qty, "LIMIT", limit_exit)
        else:
            if not symbol_token:
                return ""
            try:
                client = brokers.AngelOneClient(b_row["api_key"], b_row["access_token"])
                res = client.place_order(exchange, tradingsymbol, symbol_token, "SELL", qty, "LIMIT", limit_exit)
            except Exception as first_exc:
                new_jwt = _refresh_angelone_session_if_possible(conn, user_id, b_row)
                if not new_jwt:
                    raise first_exc
                client = brokers.AngelOneClient(b_row["api_key"], new_jwt)
                res = client.place_order(exchange, tradingsymbol, symbol_token, "SELL", qty, "LIMIT", limit_exit)

        exit_oid = str(res.get("order_id", ""))
        conn.execute(
            """
            INSERT INTO orders (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, trigger_price, target_price, sl_price, status, broker_order_id, created_at)
            VALUES (?, ?, ?, 'LIVE', ?, ?, ?, ?, 'SELL', 'LIMIT', ?, ?, 0.0, 0.0, 0.0, 'COMPLETE', ?, ?)
            """,
            (user_id, pos["strategy_slug"], broker_code, pos["contract_symbol"], idx, int(pos["strike"]), pos["option_type"], qty, limit_exit, exit_oid, db.now_ist_iso()),
        )
        db.add_log(
            conn,
            user_id,
            "ORDER",
            pos["strategy_slug"],
            f"[{broker_code.upper()}] LIVE EXIT ({reason}) SELL {qty} {tradingsymbol} @ {limit_exit:.2f} · #{exit_oid}",
        )
        return exit_oid
    except Exception as exc:
        db.add_log(conn, user_id, "ERROR", pos["strategy_slug"], f"Live exit order warning ({tradingsymbol}): {exc}")
        return ""


def _mark_to_market_paper_positions(conn, user_id: int, *, only_mode: str | None = None) -> None:
    """
    Updates LTP of all OPEN positions (PAPER & LIVE) using zero-lag live WebSocket quotes
    or instant Black-Scholes from live spot + India VIX. Auto-triggers TARGET, SL,
    Renko Red Close, 15:10 Force Exit, or ₹2,600 Daily Loss Cap.
    LIVE positions are always processed first.
    """
    if only_mode:
        open_rows = conn.execute(
            "SELECT * FROM positions WHERE user_id = ? AND status = 'OPEN' AND mode = ? ORDER BY id ASC",
            (user_id, str(only_mode).upper()),
        ).fetchall()
    else:
        open_rows = conn.execute(
            "SELECT * FROM positions WHERE user_id = ? AND status = 'OPEN' ORDER BY CASE WHEN mode = 'LIVE' THEN 0 ELSE 1 END, id ASC",
            (user_id,),
        ).fetchall()
    if not open_rows:
        return

    now_time_str = db.now_ist().strftime("%H:%M")

    for row in open_rows:
        idx = row["index_symbol"]
        resolved = brokers.instrument_master.resolve_option_contract(idx, int(row["strike"]), row["option_type"])
        if resolved.get("symbol_token"):
            live_feed.live_stream.subscribe_option(resolved["exchange"], resolved["symbol_token"])
        live_ltp, _ = live_feed.live_stream.get_option_ltp(
            idx,
            float(row["strike"]),
            row["option_type"],
            symbol_token=resolved.get("symbol_token", ""),
            exchange=resolved.get("exchange", "NFO"),
        )

        strat_row = conn.execute(
            "SELECT force_exit_time, max_daily_loss, timeframe FROM strategies WHERE user_id = ? AND slug = ?",
            (user_id, row["strategy_slug"]),
        ).fetchone()
        force_exit_time = strat_row["force_exit_time"] if strat_row and strat_row["force_exit_time"] else "15:10"
        max_daily_loss = float(strat_row["max_daily_loss"]) if strat_row and strat_row["max_daily_loss"] else 2600.0
        market_open, _ = market_data.is_indian_market_open()

        today_str = db.now_ist().strftime("%Y-%m-%d")
        realized_row = conn.execute(
            "SELECT COALESCE(SUM(realized_pnl), 0.0) AS r_pnl FROM positions WHERE user_id = ? AND strategy_slug = ? AND session_date = ? AND status = 'CLOSED'",
            (user_id, row["strategy_slug"], today_str),
        ).fetchone()
        realized_today = float(realized_row["r_pnl"]) if realized_row else 0.0
        unrealized_now = (live_ltp - float(row["entry_price"])) * int(row["qty"])

        target_p = float(row["target_price"])
        sl_p = float(row["sl_price"])
        hit_reason = ""
        exit_p = live_ltp

        if row["strategy_slug"] != "manual" and (realized_today + unrealized_now) <= -abs(max_daily_loss):
            hit_reason = "MAX_LOSS_CAP"
            exit_p = live_ltp
        elif row["strategy_slug"] in market_data.RENKO_BUILTIN_SLUGS:
            try:
                mtm_tf = str((strat_row["timeframe"] if strat_row and strat_row["timeframe"] else None) or ("15m" if row["strategy_slug"].endswith("_15m") else "5m"))
                mtm_bar_mins = 15 if mtm_tf == "15m" else (60 if mtm_tf == "1h" else 5)
                opt_ch = market_data.get_option_ohlc_candles(idx, int(row["strike"]), row["option_type"], interval=mtm_tf, range_str="1d")
                is_bs_while_live = bool(
                    market_open
                    and opt_ch.get("data_source") in ("angelone_spot_bs", "yahoo_bs")
                    and getattr(live_feed.live_stream, "_ws_connected", False)
                )
                if (not opt_ch.get("broker_opt_unavailable")) and (not is_bs_while_live) and ((not market_open) or (opt_ch.get("session_date") == today_str)):
                    now_ist_dt = db.now_ist()
                    eval_candles = [
                        c
                        for c in (opt_ch.get("candles") or [])
                        if (not market_open) or market_data._is_candle_closed(c, mtm_bar_mins, now_ist_dt)
                    ]
                    if row["strategy_slug"] in market_data.RENKO_ATR_SLUGS:
                        ch_ind = opt_ch.get("indicators") or {}
                        brick_sz = float(ch_ind.get("renko_atr_brick_size") or ch_ind.get("atr14") or 10.0)
                    else:
                        brick_sz = 10.0
                    prev_eval_candles = opt_ch.get("prev_candles") or []
                    bricks = market_data.compute_renko_bricks(eval_candles, brick_sz, prev_candles=prev_eval_candles)
                    red_after_entry = [b for b in bricks if b["bar_idx"] >= 0 and b["dir"] == -1 and b["hhmm"] > row["entry_time"]]
                    if red_after_entry:
                        hit_reason = "TARGET" if live_ltp > float(row["entry_price"]) else "SL"
                        exit_p = live_ltp
            except Exception:
                pass
            if not hit_reason and market_open and now_time_str >= force_exit_time:
                hit_reason = "TIME_1510"
                exit_p = live_ltp
        elif target_p > 0 and live_ltp >= target_p:
            hit_reason = "TARGET"
            exit_p = target_p
        elif sl_p > 0 and live_ltp <= sl_p:
            hit_reason = "SL"
            exit_p = sl_p
        elif market_open and now_time_str >= force_exit_time and row["strategy_slug"] != "manual":
            hit_reason = "TIME_1510"
            exit_p = live_ltp

        if hit_reason:
            if row["mode"] == "LIVE":
                _close_live_broker_position(conn, user_id, row, exit_p, hit_reason)
            chg = market_data.calculate_charges(float(row["entry_price"]), exit_p, int(row["qty"]))["total"]
            gross = (exit_p - float(row["entry_price"])) * int(row["qty"])
            net = round(gross - chg, 2)
            conn.execute(
                """
                UPDATE positions
                SET ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = ?, realized_pnl = ?, charges = ?
                WHERE id = ?
                """,
                (exit_p, exit_p, now_time_str, hit_reason, net, chg, row["id"]),
            )
            if row["mode"] == "PAPER":
                conn.execute(
                    "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                    (round((exit_p * int(row["qty"])) - chg, 2), user_id),
                )
            label_map = {
                "TARGET": "Target",
                "SL": "Stop-loss",
                "TIME_1510": f"Time exit ({force_exit_time})",
                "MAX_LOSS_CAP": f"Daily max loss cap (₹{max_daily_loss:,.0f}) forced exit",
            }
            db.add_log(
                conn,
                user_id,
                "WARN" if hit_reason == "MAX_LOSS_CAP" else "EXIT",
                row["strategy_slug"],
                f"{label_map.get(hit_reason, hit_reason)} @ {exit_p:.2f} · {row['contract_symbol']} · Net P&L {'+' if net >= 0 else ''}₹{net:,.2f}",
            )
        else:
            conn.execute("UPDATE positions SET ltp = ? WHERE id = ?", (live_ltp, row["id"]))


def _fetch_live_broker_data(conn, user_id: int) -> dict:
    _ensure_daily_broker_sessions(conn, user_id)
    rows = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? ORDER BY is_primary DESC, id ASC",
        (user_id,),
    ).fetchall()
    broker_list = []
    live_positions = []
    live_holdings = []
    live_orders = []
    expired_changed = False

    for r in rows:
        item = {
            "broker_code": r["broker_code"],
            "display_name": r["display_name"],
            "status": r["status"],
            "client_id": r["client_id"],
            "api_key_masked": _mask_secret(r["api_key"]),
            "has_api_key": bool(r["api_key"]),
            "has_access_token": bool(r["access_token"]),
            "can_auto_daily_login": bool(
                r["broker_code"] == "angelone"
                and r["api_key"]
                and r["client_id"]
                and r["password_pin"]
                and r["totp_secret"]
            ),
            "session_stale": is_broker_session_stale(str(r["last_verified_at"] or "")),
            "feed_latency_ms": r["feed_latency_ms"],
            "margin_available": r["margin_available"],
            "margin_used": r["margin_used"],
            "is_primary": bool(r["is_primary"]),
            "last_verified_at": r["last_verified_at"],
            "last_error": r["last_error"],
        }
        broker_list.append(item)
        if r["status"] == "CONNECTED" and r["access_token"]:
            try:
                if r["broker_code"] == "zerodha":
                    client = brokers.ZerodhaKiteClient(r["api_key"], r["access_token"])
                elif r["broker_code"] == "dhan":
                    client = brokers.DhanHQClient(r["client_id"], r["access_token"])
                else:
                    client = brokers.AngelOneClient(r["api_key"], r["access_token"])
                live_positions.extend(client.get_positions())
                live_holdings.extend(client.get_holdings())
                live_orders.extend(client.get_orders())
            except Exception as exc:
                err_str = str(exc)
                item["sync_warning"] = err_str
                if _is_auth_error_msg(err_str):
                    if r["broker_code"] == "angelone":
                        new_jwt = _refresh_angelone_session_if_possible(conn, user_id, r)
                        if new_jwt:
                            item["status"] = "CONNECTED"
                            item["last_error"] = ""
                            item.pop("sync_warning", None)
                            expired_changed = True
                            continue
                    ts = db.now_ist_iso()
                    exp_msg = f"Daily login required ({err_str})"
                    conn.execute(
                        "UPDATE broker_connections SET status = 'EXPIRED', access_token = '', last_error = ?, updated_at = ? WHERE id = ?",
                        (exp_msg, ts, r["id"]),
                    )
                    item["status"] = "EXPIRED"
                    item["has_access_token"] = False
                    item["last_error"] = exp_msg
                    expired_changed = True

    if expired_changed:
        conn.commit()

    return {
        "brokers": broker_list,
        "live_positions": live_positions,
        "live_holdings": live_holdings,
        "live_orders": live_orders,
    }


def _place_order_core(conn, user_id: int, body: dict, *, enforce_market_hours: bool = False) -> dict:
    if enforce_market_hours:
        market_open, market_label = market_data.is_indian_market_open()
        if not market_open:
            raise RuntimeError(
                f"Market is closed ({market_label}). New Paper & Live orders are allowed only during Mon–Fri 09:15–15:30 IST."
            )

    mode = str(body.get("mode", "PAPER")).upper()
    if mode not in ("PAPER", "LIVE"):
        raise ValueError("Mode must be PAPER or LIVE")

    index_symbol = str(body.get("index_symbol", "NIFTY")).upper()
    if index_symbol not in ("NIFTY", "SENSEX"):
        raise ValueError("Index must be NIFTY or SENSEX")

    option_type = str(body.get("option_type", "CE")).upper()
    if option_type not in ("CE", "PE"):
        raise ValueError("Option type must be CE or PE")

    side = str(body.get("side", "BUY")).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("Side must be BUY or SELL")
    if side == "SELL":
        raise ValueError("Short option selling is disabled on this option-buying desk. Use BUY to open, or click Close on an active position.")

    order_type = str(body.get("order_type", "MARKET")).upper()
    if order_type not in ("MARKET", "LIMIT", "SL-M"):
        raise ValueError("Order type must be MARKET, LIMIT, or SL-M")

    lots = int(body.get("lots", 1))
    if lots <= 0 or lots > 100:
        raise ValueError("Lots must be between 1 and 100")

    lot_size = market_data.INDEX_CONFIG[index_symbol]["lot_size"]
    qty = lots * lot_size
    strategy_slug = str(body.get("strategy_slug", "manual"))
    broker_code = str(body.get("broker_code", "paper" if mode == "PAPER" else "angelone")).lower()

    snap = live_feed.live_stream.get_snapshot()
    spot = float(snap["tickers"][index_symbol]["price"])
    strike = int(body.get("strike") or market_data.get_atm_strike(spot, index_symbol))
    contract_symbol = market_data.format_contract_symbol(index_symbol, strike, option_type)
    resolved_contract = brokers.instrument_master.resolve_option_contract(index_symbol, strike, option_type)
    if resolved_contract.get("symbol_token"):
        live_feed.live_stream.subscribe_option(resolved_contract["exchange"], resolved_contract["symbol_token"])

    live_opt, ltp_source = live_feed.live_stream.get_option_ltp(
        index_symbol,
        strike,
        option_type,
        symbol_token=resolved_contract.get("symbol_token", ""),
        exchange=resolved_contract.get("exchange", "NFO"),
    )
    trigger_price = float(body.get("trigger_price") or 0.0)
    limit_buffer = float(body.get("limit_buffer") or 0.0)
    if order_type == "LIMIT":
        raw_limit = float(body.get("price") or 0.0)
        if raw_limit <= 0:
            raw_limit = round(live_opt + (limit_buffer if side == "BUY" else -limit_buffer), 2)
        exec_price = max(0.05, raw_limit)
    elif order_type == "SL-M" and trigger_price > 0:
        exec_price = trigger_price
    else:
        exec_price = live_opt
    if exec_price <= 0:
        exec_price = live_opt

    # Marketable BUY LIMIT orders fill near current live_opt (exchange gives price improvement to ask);
    # keep target/sl centered on live_opt rather than buffer ceiling, then reconcile exact broker averageprice.
    fill_price = round(
        min(exec_price, live_opt)
        if (order_type == "LIMIT" and side == "BUY" and exec_price >= live_opt and live_opt > 0)
        else exec_price,
        2,
    )
    target_pts = body.get("target_pts")
    sl_pts = body.get("sl_pts")
    is_renko_dynamic = strategy_slug in market_data.RENKO_BUILTIN_SLUGS or (
        target_pts is not None and float(target_pts) <= 0 and sl_pts is not None and float(sl_pts) <= 0
    )
    if is_renko_dynamic:
        default_tgt = 0.0
        default_sl = 0.0
    else:
        if target_pts is not None and float(target_pts) > 0:
            default_tgt = round(fill_price + float(target_pts), 2)
        else:
            target_pct = float(body.get("target_pct", 30.0))
            default_tgt = round(fill_price * (1.0 + target_pct / 100.0), 2)

        if sl_pts is not None and float(sl_pts) > 0:
            default_sl = round(max(0.05, fill_price - float(sl_pts)), 2)
        else:
            sl_pct = float(body.get("sl_pct", 15.0))
            default_sl = round(max(0.05, fill_price * (1.0 - sl_pct / 100.0)), 2)

    target_price = float(body.get("target_price") or default_tgt)
    sl_price = float(body.get("sl_price") or default_sl)

    ts_iso = db.now_ist_iso()
    today_date = db.now_ist().strftime("%Y-%m-%d")
    time_hm = db.now_ist().strftime("%H:%M")

    if mode == "LIVE":
        b_row = conn.execute(
            "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
            (user_id, broker_code),
        ).fetchone()
        if not b_row or b_row["status"] != "CONNECTED" or not b_row["access_token"]:
            raise RuntimeError(f"Broker '{broker_code}' is not connected. Connect live API credentials in Brokers & API first.")

        exchange = market_data.INDEX_CONFIG[index_symbol]["exchange"]
        tradingsymbol = str(body.get("broker_symbol") or resolved_contract["tradingsymbol"] or contract_symbol.replace(" ", ""))
        if order_type == "LIMIT" and float(body.get("price") or 0.0) <= 0 and ltp_source != "angelone_ws":
            try:
                if broker_code == "zerodha":
                    q_res = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"]).get_ltp([f"{exchange}:{tradingsymbol}"])
                    q_ltp = float(((q_res.get("data") or {}).get(f"{exchange}:{tradingsymbol}") or {}).get("last_price") or 0.0)
                    if q_ltp > 0:
                        live_opt = q_ltp
                        exec_price = round(live_opt + (limit_buffer if side == "BUY" else -limit_buffer), 2)
                        fill_price = round(min(exec_price, live_opt) if side == "BUY" else exec_price, 2)
                elif broker_code == "dhan":
                    sec_id_q = str(body.get("security_id") or resolved_contract.get("symbol_token") or "")
                    if sec_id_q.isdigit():
                        seg_q = "NSE_FNO" if exchange == "NFO" else "BSE_FNO"
                        q_res = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"]).get_ltp(seg_q, [int(sec_id_q)])
                        q_ltp = float((((q_res.get("data") or {}).get(seg_q) or {}).get(sec_id_q) or {}).get("last_price") or 0.0)
                        if q_ltp > 0:
                            live_opt = q_ltp
                            exec_price = round(live_opt + (limit_buffer if side == "BUY" else -limit_buffer), 2)
                            fill_price = round(min(exec_price, live_opt) if side == "BUY" else exec_price, 2)
            except Exception:
                pass
        if order_type in ("LIMIT", "SL"):
            exec_price = _round_tick_05(exec_price)
        if trigger_price > 0:
            trigger_price = _round_tick_05(trigger_price)
        broker_order_price = _round_tick_05(trigger_price if order_type == "SL-M" and trigger_price > 0 else exec_price)
        if broker_code == "zerodha":
            client = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"])
            res = client.place_order(exchange, tradingsymbol, side, qty, order_type, broker_order_price)
        elif broker_code == "dhan":
            security_id = str(body.get("security_id") or resolved_contract.get("symbol_token") or "")
            if not security_id:
                raise RuntimeError("Dhan HQ requires a valid exchange securityId for live option execution.")
            client = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"])
            res = client.place_order("NSE_FNO" if exchange == "NFO" else "BSE_FNO", security_id, side, qty, order_type, broker_order_price)
        else:
            symbol_token = str(body.get("symbol_token") or resolved_contract.get("symbol_token") or "")
            if not symbol_token:
                raise RuntimeError("Angel One SmartAPI requires a valid symboltoken. Refresh Scrip Master in Brokers & API first.")
            try:
                client = brokers.AngelOneClient(b_row["api_key"], b_row["access_token"])
                res = client.place_order(exchange, tradingsymbol, symbol_token, side, qty, order_type, broker_order_price)
            except Exception as first_exc:
                new_jwt = _refresh_angelone_session_if_possible(conn, user_id, b_row)
                if not new_jwt:
                    raise first_exc
                client = brokers.AngelOneClient(b_row["api_key"], new_jwt)
                res = client.place_order(exchange, tradingsymbol, symbol_token, side, qty, order_type, broker_order_price)

        broker_order_id = res["order_id"]
        _LIVE_FAST_RECONCILE_UNTIL[user_id] = time.time() + 15.0
        conn.execute(
            """
            INSERT INTO orders (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, trigger_price, target_price, sl_price, status, broker_order_id, created_at)
            VALUES (?, ?, ?, 'LIVE', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETE', ?, ?)
            """,
            (user_id, strategy_slug, broker_code, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, fill_price, trigger_price, target_price, sl_price, broker_order_id, ts_iso),
        )
        conn.execute(
            """
            INSERT INTO positions (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
            VALUES (?, ?, ?, 'LIVE', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
            """,
            (user_id, strategy_slug, broker_code, contract_symbol, index_symbol, strike, option_type, qty, fill_price, target_price, sl_price, live_opt, time_hm, today_date, ts_iso),
        )
        db.add_log(
            conn,
            user_id,
            "ORDER",
            strategy_slug,
            f"[{broker_code.upper()}] {side} {qty} {contract_symbol} @ {fill_price:.2f} · {order_type} (Limit {broker_order_price:.2f}) · #{broker_order_id}",
        )
        return {"status": "COMPLETE", "broker_order_id": broker_order_id, "price": fill_price, "limit_price": broker_order_price, "trigger_price": trigger_price, "qty": qty}

    # PAPER execution against live market price
    user_row = conn.execute("SELECT paper_capital FROM users WHERE id = ?", (user_id,)).fetchone()
    required_margin = round(fill_price * qty, 2)
    if side == "BUY" and float(user_row["paper_capital"]) < required_margin:
        raise RuntimeError(f"Insufficient paper margin: required ₹{required_margin:,.2f}, available ₹{float(user_row['paper_capital']):,.2f}")

    paper_order_id = f"PPR{int(db.now_ist().timestamp()) % 10000000}"
    if side == "BUY":
        conn.execute("UPDATE users SET paper_capital = paper_capital - ? WHERE id = ?", (required_margin, user_id))

    conn.execute(
        """
        INSERT INTO orders (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, trigger_price, target_price, sl_price, status, broker_order_id, created_at)
        VALUES (?, ?, 'paper', 'PAPER', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETE', ?, ?)
        """,
        (user_id, strategy_slug, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, exec_price, trigger_price, target_price, sl_price, paper_order_id, ts_iso),
    )
    conn.execute(
        """
        INSERT INTO positions (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
        VALUES (?, ?, 'paper', 'PAPER', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
        """,
        (user_id, strategy_slug, contract_symbol, index_symbol, strike, option_type, qty, fill_price, target_price, sl_price, live_opt, time_hm, today_date, ts_iso),
    )
    db.add_log(
        conn,
        user_id,
        "ORDER",
        strategy_slug,
        f"[PAPER] {side} {qty} {contract_symbol} @ {fill_price:.2f} · {order_type} (Limit {exec_price:.2f}) · #{paper_order_id} · SL {sl_price:.2f} · TGT {target_price:.2f}",
    )
    return {"status": "COMPLETE", "broker_order_id": paper_order_id, "price": fill_price, "limit_price": exec_price, "order_type": order_type, "trigger_price": trigger_price, "qty": qty, "contract_symbol": contract_symbol}


def _compute_strategy_report(strat: dict, positions: list[dict], today_str: str) -> dict:
    slug = str(strat.get("slug") or "")
    s_pos = sorted(
        [
            p
            for p in positions
            if p.get("strategy_slug") == slug and str(p.get("exit_reason") or "").upper() != "WEEKEND_VOID"
        ],
        key=lambda x: int(x.get("id") or 0),
    )
    closed = [p for p in s_pos if str(p.get("status") or "").upper() == "CLOSED"]
    opened = [p for p in s_pos if str(p.get("status") or "").upper() == "OPEN"]

    gross_pnl = 0.0
    total_charges = 0.0
    realized_net = 0.0
    unrealized_pnl = 0.0
    today_pnl = 0.0

    wins_list: list[float] = []
    losses_list: list[float] = []
    exit_breakdown = {"target": 0, "sl": 0, "time": 0, "other": 0}
    ce_pnl = 0.0
    pe_pnl = 0.0
    ce_trades = 0
    pe_trades = 0

    running_eq = 0.0
    peak_eq = 0.0
    max_dd = 0.0
    equity_curve: list[dict] = []
    daily_map: dict[str, dict] = {}
    formatted_trades: list[dict] = []

    for idx_c, p in enumerate(s_pos):
        qty = int(p.get("qty") or 0)
        entry_p = float(p.get("entry_price") or 0.0)
        ltp_p = float(p.get("ltp") or 0.0)
        exit_p = float(p.get("exit_price") or 0.0)
        status = str(p.get("status") or "CLOSED").upper()
        opt_type = str(p.get("option_type") or "CE").upper()
        sess = str(p.get("session_date") or today_str)
        chg = float(p.get("charges") or 0.0)

        if status == "OPEN":
            mtm = round((ltp_p - entry_p) * qty, 2)
            unrealized_pnl += mtm
        else:
            mtm = float(p.get("realized_pnl") or 0.0)
            gross_pnl += (exit_p - entry_p) * qty
            if chg <= 0 and exit_p > 0 and qty > 0:
                chg = market_data.calculate_charges(entry_p, exit_p, qty)["total"]
            total_charges += chg
            realized_net += mtm

            if mtm > 0:
                wins_list.append(mtm)
            else:
                losses_list.append(mtm)

            reason = str(p.get("exit_reason") or "").upper()
            if reason == "TARGET":
                exit_breakdown["target"] += 1
            elif reason in ("SL", "MAX_LOSS_CAP"):
                exit_breakdown["sl"] += 1
            elif reason in ("TIME_1510", "EOD"):
                exit_breakdown["time"] += 1
            else:
                exit_breakdown["other"] += 1

            running_eq = round(running_eq + mtm, 2)
            peak_eq = max(peak_eq, running_eq)
            dd_val = round(running_eq - peak_eq, 2)
            max_dd = min(max_dd, dd_val)
            equity_curve.append({"idx": len(equity_curve) + 1, "date": sess, "equity": running_eq, "drawdown": dd_val})

        if sess == today_str:
            today_pnl += mtm
        if opt_type == "PE":
            pe_pnl += mtm
            pe_trades += 1
        else:
            ce_pnl += mtm
            ce_trades += 1

        d_bucket = daily_map.setdefault(sess, {"date": sess, "trades": 0, "wins": 0, "pnl": 0.0})
        d_bucket["trades"] += 1
        if status == "CLOSED" and mtm > 0:
            d_bucket["wins"] += 1
        d_bucket["pnl"] = round(d_bucket["pnl"] + mtm, 2)

        formatted_trades.append(
            {
                "id": int(p.get("id") or (idx_c + 1)),
                "mode": str(p.get("mode") or "PAPER"),
                "contract_symbol": str(p.get("contract_symbol") or ""),
                "option_type": opt_type,
                "qty": qty,
                "entry_price": round(entry_p, 2),
                "exit_price": round(exit_p, 2),
                "ltp": round(ltp_p, 2),
                "entry_time": str(p.get("entry_time") or ""),
                "exit_time": str(p.get("exit_time") or ""),
                "status": status,
                "exit_reason": str(p.get("exit_reason") or ("OPEN" if status == "OPEN" else "CLOSED")),
                "charges": round(chg, 2),
                "pnl": round(mtm, 2),
                "session_date": sess,
            }
        )

    closed_count = len(closed)
    win_rate = round((len(wins_list) / closed_count) * 100.0, 1) if closed_count else 0.0
    avg_win = round(sum(wins_list) / len(wins_list), 2) if wins_list else 0.0
    avg_loss = round(sum(losses_list) / len(losses_list), 2) if losses_list else 0.0
    expectancy = round(realized_net / closed_count, 2) if closed_count else 0.0
    gross_wins = sum(wins_list)
    gross_losses = abs(sum(losses_list))
    profit_factor = round(gross_wins / gross_losses, 2) if gross_losses > 0 else (round(gross_wins, 2) if gross_wins > 0 else 0.0)
    closed_pnls = wins_list + losses_list

    return {
        "slug": slug,
        "name": str(strat.get("name") or slug),
        "index_symbol": str(strat.get("index_symbol") or "NIFTY"),
        "timeframe": str(strat.get("timeframe") or "5m"),
        "mode": str(strat.get("mode") or "PAPER"),
        "apply_on": str(strat.get("apply_on") or "BOTH"),
        "lots": int(strat.get("lots") or 2),
        "total_trades": len(s_pos),
        "open_trades": len(opened),
        "closed_trades": closed_count,
        "wins": len(wins_list),
        "losses": len(losses_list),
        "win_rate": win_rate,
        "gross_pnl": round(gross_pnl, 2),
        "total_charges": round(total_charges, 2),
        "net_pnl": round(realized_net + unrealized_pnl, 2),
        "realized_pnl": round(realized_net, 2),
        "unrealized_pnl": round(unrealized_pnl, 2),
        "today_pnl": round(today_pnl, 2),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": expectancy,
        "profit_factor": profit_factor,
        "max_drawdown": round(max_dd, 2),
        "best_trade": round(max(closed_pnls), 2) if closed_pnls else 0.0,
        "worst_trade": round(min(closed_pnls), 2) if closed_pnls else 0.0,
        "exit_breakdown": exit_breakdown,
        "ce_pnl": round(ce_pnl, 2),
        "pe_pnl": round(pe_pnl, 2),
        "ce_trades": ce_trades,
        "pe_trades": pe_trades,
        "equity_curve": equity_curve,
        "daily": [daily_map[k] for k in sorted(daily_map.keys())],
        "trades": formatted_trades[-50:][::-1],
    }


def _deploy_all_paper(conn, user_id: int) -> dict:
    ts = db.now_ist_iso()
    cur = conn.execute(
        "UPDATE strategies SET mode = 'PAPER', updated_at = ? WHERE user_id = ?",
        (ts, user_id),
    )
    conn.execute("UPDATE users SET auto_engine_enabled = 1 WHERE id = ?", (user_id,))
    market_open, market_label = market_data.is_indian_market_open()
    db.add_log(
        conn,
        user_id,
        "INFO",
        "engine",
        f"Deployed all {cur.rowcount} strategies in PAPER mode · Auto-Engine ON ({market_label})",
    )
    conn.commit()
    return {
        "ok": True,
        "deployed_count": cur.rowcount,
        "auto_engine_enabled": True,
        "market_open": market_open,
        "market_status": market_label,
    }


def _deploy_all_live(conn, user_id: int) -> dict:
    _ensure_daily_broker_sessions(conn, user_id)
    connected = conn.execute(
        "SELECT broker_code, display_name FROM broker_connections WHERE user_id = ? AND status = 'CONNECTED' AND access_token != '' ORDER BY is_primary DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if not connected:
        raise ValueError(
            "No broker API is connected for today. Complete Daily Broker Login in Brokers & API before activating All Live."
        )
    ts = db.now_ist_iso()
    cur = conn.execute(
        "UPDATE strategies SET mode = 'LIVE', updated_at = ? WHERE user_id = ?",
        (ts, user_id),
    )
    conn.execute("UPDATE users SET auto_engine_enabled = 1 WHERE id = ?", (user_id,))
    market_open, market_label = market_data.is_indian_market_open()
    db.add_log(
        conn,
        user_id,
        "INFO",
        "engine",
        f"Deployed all {cur.rowcount} strategies in LIVE mode via {connected['display_name']} · Auto-Engine ON ({market_label})",
    )
    conn.commit()
    return {
        "ok": True,
        "deployed_count": cur.rowcount,
        "broker_code": connected["broker_code"],
        "broker_name": connected["display_name"],
        "auto_engine_enabled": True,
        "market_open": market_open,
        "market_status": market_label,
    }


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _build_session_cookie(self, token: str, clear: bool = False) -> str:
        proto = str(self.headers.get("X-Forwarded-Proto", "")).lower()
        origin = str(self.headers.get("Origin", "")).lower()
        is_https = proto == "https" or origin.startswith("https://")
        samesite = "SameSite=None; Secure" if is_https else "SameSite=Lax"
        if clear:
            return f"gammadesk_session=; Path=/; Max-Age=0; HttpOnly; {samesite}"
        return f"gammadesk_session={token}; Path=/; Max-Age=2592000; HttpOnly; {samesite}"

    def _send_json(self, status: int, payload: dict, set_cookie: str = "") -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def _require_user(self, qs: dict | None = None) -> dict | None:
        token = _get_bearer_token(self.headers, qs=qs)
        user = db.get_user_by_token(token)
        if not user:
            self._send_json(401, {"error": "Authentication required"})
            return None
        return user

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path == "/api/health":
                self._send_json(200, {"ok": True, "engine": "python-3.11", "feed": live_feed.live_stream.status()})
                return

            if path == "/api/market/snapshot":
                self._send_json(200, live_feed.live_stream.get_snapshot())
                return

            if path == "/api/market/option-chain":
                idx = qs.get("index", ["NIFTY"])[0]
                self._send_json(200, market_data.get_live_option_chain(idx))
                return

            if path == "/api/market/candles":
                idx = qs.get("index", ["NIFTY"])[0]
                strike_raw = qs.get("strike", [None])[0]
                strike = int(strike_raw) if strike_raw else None
                opt_type = qs.get("option_type", ["CE"])[0]
                interval = qs.get("interval", ["5m"])[0]
                rng = qs.get("range", ["1d"])[0]
                anchor = qs.get("anchor", ["09:15"])[0]
                itm_raw = qs.get("itm", ["1"])[0]
                try:
                    itm_depth = min(3, max(1, int(itm_raw)))
                except Exception:
                    itm_depth = 1
                self._send_json(
                    200,
                    market_data.get_option_ohlc_candles(
                        idx, strike, opt_type, interval, rng, anchor_hhmm=anchor, itm_depth=itm_depth
                    ),
                )
                return

            if path == "/api/brokers/zerodha/login-url":
                api_key = qs.get("api_key", [""])[0]
                if not api_key:
                    self._send_json(400, {"error": "api_key is required"})
                    return
                self._send_json(200, {"url": brokers.ZerodhaKiteClient.login_url(api_key)})
                return

            if path == "/api/auth/desk-info":
                self._send_json(200, db.get_desk_summary())
                return

            if path == "/api/auth/me":
                maybe_user = db.get_user_by_token(_get_bearer_token(self.headers, qs=qs))
                self._send_json(200, {"authenticated": bool(maybe_user), "user": maybe_user})
                return

            user = self._require_user(qs=qs)
            if not user:
                return
            user_id = user["id"]

            if path == "/api/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                last_seq = -1
                try:
                    while True:
                        seq, snap = live_feed.live_stream.wait_for_tick(last_seq, timeout=1.5)
                        last_seq = seq
                        conn_s = db.get_conn()
                        try:
                            open_pos = [
                                dict(r)
                                for r in conn_s.execute(
                                    "SELECT id, strategy_slug, contract_symbol, index_symbol, strike, option_type, qty, entry_price, ltp, mode FROM positions WHERE user_id = ? AND status = 'OPEN'",
                                    (user_id,),
                                ).fetchall()
                            ]
                            for p in open_pos:
                                p["pnl"] = round((float(p["ltp"]) - float(p["entry_price"])) * int(p["qty"]), 2)
                        finally:
                            conn_s.close()
                        evt = {
                            "tick_seq": seq,
                            "market": snap or live_feed.live_stream.get_snapshot(),
                            "feed_status": live_feed.live_stream.status(),
                            "open_positions": open_pos,
                        }
                        chunk = f"event: tick\ndata: {json.dumps(evt)}\n\n".encode("utf-8")
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except Exception:
                    return

            if path == "/api/instruments/status":
                self._send_json(200, {
                    "instrument_master": brokers.instrument_master.status(),
                    "feed_status": live_feed.live_stream.status(),
                })
                return

            if path == "/api/dashboard":
                conn = db.get_conn()
                try:
                    _mark_to_market_paper_positions(conn, user_id)
                    conn.commit()

                    snap = live_feed.live_stream.get_snapshot()
                    user_fresh = dict(conn.execute("SELECT id, email, full_name, paper_capital, auto_engine_enabled, created_at FROM users WHERE id = ?", (user_id,)).fetchone())
                    user_fresh["auto_engine_enabled"] = bool(user_fresh.get("auto_engine_enabled", 0))
                    positions = [dict(r) for r in conn.execute("SELECT * FROM positions WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()]
                    strategies = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()]
                    logs = [dict(r) for r in conn.execute("SELECT * FROM logs WHERE user_id = ? ORDER BY id DESC LIMIT 30", (user_id,)).fetchall()]
                    primary_broker = conn.execute(
                        "SELECT broker_code, display_name, status, client_id, feed_latency_ms, margin_available, margin_used FROM broker_connections WHERE user_id = ? ORDER BY status = 'CONNECTED' DESC, is_primary DESC LIMIT 1",
                        (user_id,),
                    ).fetchone()

                    today = db.now_ist().strftime("%Y-%m-%d")
                    valid_positions = [p for p in positions if str(p.get("exit_reason") or "").upper() != "WEEKEND_VOID"]
                    live_pnl = 0.0
                    live_realized = 0.0
                    paper_pnl = 0.0
                    today_trades = [p for p in valid_positions if p["session_date"] == today]
                    open_positions = [p for p in valid_positions if p["status"] == "OPEN"]
                    closed_today = [p for p in today_trades if p["status"] == "CLOSED"]

                    for p in valid_positions:
                        mtm = (float(p["ltp"]) - float(p["entry_price"])) * int(p["qty"]) if p["status"] == "OPEN" else float(p["realized_pnl"])
                        p["pnl"] = round(mtm, 2)
                        if p["session_date"] == today:
                            if p["mode"] == "LIVE":
                                live_pnl += mtm
                                if p["status"] == "CLOSED":
                                    live_realized += float(p["realized_pnl"])
                            else:
                                paper_pnl += mtm

                    wins = sum(1 for p in closed_today if float(p["realized_pnl"]) > 0)
                    losses = sum(1 for p in closed_today if float(p["realized_pnl"]) <= 0)
                    capital_deployed = sum(float(p["entry_price"]) * int(p["qty"]) for p in open_positions)
                    running_strats = sum(1 for s in strategies if s["mode"] in ("LIVE", "PAPER"))

                    # Strategy P&L aggregation
                    strat_pnl: dict[str, float] = {}
                    for p in today_trades:
                        strat_pnl[p["strategy_slug"]] = round(strat_pnl.get(p["strategy_slug"], 0.0) + float(p["pnl"]), 2)
                    for s in strategies:
                        s["today_pnl"] = strat_pnl.get(s["slug"], 0.0)

                    # Equity curve from closed positions chronologically
                    closed_all = sorted([p for p in valid_positions if p["status"] == "CLOSED"], key=lambda x: x["id"])
                    eq_points = []
                    running_eq = 0.0
                    for idx_p, cp in enumerate(closed_all):
                        running_eq = round(running_eq + float(cp["realized_pnl"]), 2)
                        eq_points.append({"label": cp["session_date"], "idx": idx_p + 1, "equity": running_eq})

                    self._send_json(
                        200,
                        {
                            "user": user_fresh,
                            "market": snap,
                            "kpis": {
                                "live_pnl": round(live_pnl, 2),
                                "live_realized": round(live_realized, 2),
                                "paper_pnl": round(paper_pnl, 2),
                                "trades_total": len(today_trades),
                                "wins": wins,
                                "losses": losses,
                                "open_count": len(open_positions),
                                "open_contracts": [p["contract_symbol"] for p in open_positions[:3]],
                                "capital_deployed": round(capital_deployed, 2),
                                "running_strategies": running_strats,
                                "total_strategies": len(strategies),
                            },
                            "positions": valid_positions,
                            "strategies": strategies,
                            "logs": logs,
                            "equity_curve": eq_points,
                            "equity_total": round(running_eq, 2),
                            "primary_broker": dict(primary_broker) if primary_broker else None,
                            "feed_status": live_feed.live_stream.status(),
                            "instrument_status": brokers.instrument_master.status(),
                        },
                    )
                finally:
                    conn.close()
                return

            if path == "/api/brokers":
                conn = db.get_conn()
                try:
                    data = _fetch_live_broker_data(conn, user_id)
                    data["feed_status"] = live_feed.live_stream.status()
                    data["instrument_status"] = brokers.instrument_master.status()
                    self._send_json(200, data)
                finally:
                    conn.close()
                return

            if path == "/api/strategies":
                conn = db.get_conn()
                try:
                    _mark_to_market_paper_positions(conn, user_id)
                    conn.commit()
                    strategies = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()]
                    positions = [
                        dict(r)
                        for r in conn.execute("SELECT * FROM positions WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()
                        if str(r["exit_reason"] or "").upper() != "WEEKEND_VOID"
                    ]
                    today = db.now_ist().strftime("%Y-%m-%d")
                    for s in strategies:
                        s_pos = [p for p in positions if p["strategy_slug"] == s["slug"]]
                        s_today = [p for p in s_pos if p["session_date"] == today]
                        s_closed = [p for p in s_pos if p["status"] == "CLOSED"]
                        s_open = [p for p in s_pos if p["status"] == "OPEN"]

                        booked_pnl = sum(float(p["realized_pnl"]) for p in s_closed)
                        open_pnl = sum((float(p["ltp"]) - float(p["entry_price"])) * int(p["qty"]) for p in s_open)

                        s["booked_pnl"] = round(booked_pnl, 2)
                        s["open_pnl"] = round(open_pnl, 2)
                        s["open_legs"] = len(s_open)
                        s["closed_count"] = len(s_closed)
                        s["net_pnl"] = round(booked_pnl + open_pnl, 2)
                        s["today_pnl"] = round(
                            sum(
                                ((float(p["ltp"]) - float(p["entry_price"])) * int(p["qty"]) if p["status"] == "OPEN" else float(p["realized_pnl"]))
                                for p in s_today
                            ),
                            2,
                        )
                        s_wins = [p for p in s_closed if float(p["realized_pnl"]) > 0]
                        s_losses = [p for p in s_closed if float(p["realized_pnl"]) <= 0]
                        s["wins"] = len(s_wins)
                        s["losses"] = len(s_losses)
                        s["win_rate"] = round((len(s_wins) / len(s_closed)) * 100.0, 1) if s_closed else 0.0

                        today_closed = [p for p in s_today if p["status"] == "CLOSED"]
                        s["today_wins"] = sum(1 for p in today_closed if float(p["realized_pnl"]) > 0)
                        s["today_losses"] = sum(1 for p in today_closed if float(p["realized_pnl"]) <= 0)

                        gw = sum(float(p["realized_pnl"]) for p in s_wins)
                        gl = abs(sum(float(p["realized_pnl"]) for p in s_losses))
                        s["profit_factor"] = round(gw / gl, 2) if gl > 0 else (round(gw, 2) if gw > 0 else 0.0)
                        s["expectancy"] = round(booked_pnl / len(s_closed), 2) if s_closed else 0.0
                        s["trades_count"] = len(s_pos)

                        cum = 0.0
                        peak = 0.0
                        trough = 0.0
                        max_dd = 0.0
                        for p in s_closed:
                            cum += float(p["realized_pnl"])
                            if cum > peak:
                                peak = cum
                            if cum < trough:
                                trough = cum
                            dd = cum - peak
                            if dd < max_dd:
                                max_dd = dd
                        if open_pnl != 0.0:
                            cur_total = cum + open_pnl
                            if cur_total > peak:
                                peak = cur_total
                            if cur_total < trough:
                                trough = cur_total
                        s["peak_pnl"] = round(peak, 2)
                        s["low_pnl"] = round(trough, 2)
                        s["max_drawdown"] = round(max_dd, 2)
                    self._send_json(200, {"strategies": strategies})
                finally:
                    conn.close()
                return

            if path == "/api/analytics/pnl":
                conn = db.get_conn()
                try:
                    _mark_to_market_paper_positions(conn, user_id)
                    conn.commit()
                    positions = [
                        dict(r)
                        for r in conn.execute("SELECT * FROM positions WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()
                        if str(r["exit_reason"] or "").upper() != "WEEKEND_VOID"
                    ]
                    strategies = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()]
                    strat_names = {s["slug"]: s for s in strategies}

                    today = db.now_ist().strftime("%Y-%m-%d")
                    week_start = (db.now_ist() - market_data.timedelta(days=db.now_ist().weekday())).strftime("%Y-%m-%d")
                    month_prefix = today[:7]

                    today_live = 0.0
                    today_paper = 0.0
                    week_pnl = 0.0
                    month_pnl = 0.0
                    total_gross = 0.0
                    total_charges = 0.0
                    total_net = 0.0

                    daily_map: dict[str, float] = {}
                    by_strategy: dict[str, float] = {s["slug"]: 0.0 for s in strategies}
                    by_index = {"NIFTY": 0.0, "SENSEX": 0.0}
                    by_type = {"CE": 0.0, "PE": 0.0}

                    chg_brokerage = 0.0
                    chg_stt = 0.0
                    chg_exchange = 0.0
                    chg_sebi = 0.0
                    chg_stamp = 0.0
                    chg_gst = 0.0

                    for p in positions:
                        mtm = (float(p["ltp"]) - float(p["entry_price"])) * int(p["qty"]) if p["status"] == "OPEN" else float(p["realized_pnl"])
                        if p["session_date"] == today:
                            if p["mode"] == "LIVE":
                                today_live += mtm
                            else:
                                today_paper += mtm
                        if p["session_date"] >= week_start:
                            week_pnl += mtm
                        if p["session_date"].startswith(month_prefix):
                            month_pnl += mtm

                        if p["status"] == "CLOSED":
                            gross = (float(p["exit_price"]) - float(p["entry_price"])) * int(p["qty"])
                            bd = market_data.calculate_charges(float(p["entry_price"]), float(p["exit_price"]), int(p["qty"]))
                            total_gross += gross
                            total_charges += bd["total"]
                            total_net += float(p["realized_pnl"])
                            chg_brokerage += bd["brokerage"]
                            chg_stt += bd["stt"]
                            chg_exchange += bd["exchange_txn"]
                            chg_sebi += bd["sebi"]
                            chg_stamp += bd["stamp"]
                            chg_gst += bd["gst"]

                        daily_map[p["session_date"]] = round(daily_map.get(p["session_date"], 0.0) + mtm, 2)
                        by_strategy[p["strategy_slug"]] = round(by_strategy.get(p["strategy_slug"], 0.0) + mtm, 2)
                        if p["index_symbol"] in by_index:
                            by_index[p["index_symbol"]] = round(by_index[p["index_symbol"]] + mtm, 2)
                        if p["option_type"] in by_type:
                            by_type[p["option_type"]] = round(by_type[p["option_type"]] + mtm, 2)

                    strat_breakdown = [
                        {
                            "slug": slug,
                            "name": strat_names.get(slug, {}).get("name", slug),
                            "index_symbol": strat_names.get(slug, {}).get("index_symbol", "NIFTY"),
                            "pnl": val,
                        }
                        for slug, val in by_strategy.items()
                    ]
                    strat_breakdown.sort(key=lambda x: x["pnl"], reverse=True)

                    strategy_reports = [_compute_strategy_report(s, positions, today) for s in strategies]
                    manual_pos = [p for p in positions if p["strategy_slug"] == "manual"]
                    if manual_pos:
                        strategy_reports.append(
                            _compute_strategy_report(
                                {"slug": "manual", "name": "Manual Orders", "index_symbol": "NIFTY", "timeframe": "5m", "mode": "PAPER", "apply_on": "BOTH", "lots": 2},
                                positions,
                                today,
                            )
                        )

                    self._send_json(
                        200,
                        {
                            "summary": {
                                "today_live": round(today_live, 2),
                                "today_paper": round(today_paper, 2),
                                "this_week": round(week_pnl, 2),
                                "this_month": round(month_pnl, 2),
                                "gross_pnl": round(total_gross, 2),
                                "net_after_charges": round(total_net, 2),
                                "total_charges": round(total_charges, 2),
                                "total_trades": len(positions),
                            },
                            "daily": [{"date": k, "pnl": v} for k, v in sorted(daily_map.items())],
                            "by_strategy": strat_breakdown,
                            "strategy_reports": strategy_reports,
                            "by_index": by_index,
                            "by_type": by_type,
                            "charges_breakdown": {
                                "brokerage": round(chg_brokerage, 2),
                                "stt": round(chg_stt, 2),
                                "exchange_txn": round(chg_exchange, 2),
                                "gst": round(chg_gst, 2),
                                "sebi_stamp": round(chg_sebi + chg_stamp, 2),
                            },
                        },
                    )
                finally:
                    conn.close()
                return

            m_report = re.match(r"^/api/strategies/([a-zA-Z0-9_-]+)/report$", path)
            if m_report:
                slug = m_report.group(1)
                conn = db.get_conn()
                try:
                    _mark_to_market_paper_positions(conn, user_id)
                    conn.commit()
                    strat = conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone()
                    if not strat and slug != "manual":
                        self._send_json(404, {"error": "Strategy not found"})
                        return
                    strat_dict = dict(strat) if strat else {"slug": "manual", "name": "Manual Orders", "index_symbol": "NIFTY", "timeframe": "5m", "mode": "PAPER", "apply_on": "BOTH", "lots": 2}
                    positions = [dict(r) for r in conn.execute("SELECT * FROM positions WHERE user_id = ? AND strategy_slug = ? ORDER BY id ASC", (user_id, slug)).fetchall()]
                    today = db.now_ist().strftime("%Y-%m-%d")
                    self._send_json(200, {"report": _compute_strategy_report(strat_dict, positions, today)})
                finally:
                    conn.close()
                return

            if path == "/api/logs":
                level = qs.get("level", ["ALL"])[0].upper()
                source = qs.get("source", ["ALL"])[0]
                q_str = qs.get("q", [""])[0].strip().lower()
                conn = db.get_conn()
                try:
                    rows = [dict(r) for r in conn.execute("SELECT * FROM logs WHERE user_id = ? ORDER BY id DESC LIMIT 300", (user_id,)).fetchall()]
                    counts = {"INFO": 0, "SIGNAL": 0, "ORDER": 0, "EXIT": 0, "WARN": 0, "ERROR": 0}
                    sources = set()
                    filtered = []
                    for r in rows:
                        lvl = r["level"].upper()
                        if lvl in counts:
                            counts[lvl] += 1
                        sources.add(r["source"])
                        if level != "ALL" and lvl != level:
                            continue
                        if source != "ALL" and r["source"] != source:
                            continue
                        if q_str and q_str not in r["message"].lower() and q_str not in r["source"].lower():
                            continue
                        filtered.append(r)
                    self._send_json(200, {"logs": filtered, "counts": counts, "sources": sorted(sources)})
                finally:
                    conn.close()
                return

            self._send_json(404, {"error": f"Unknown endpoint {path}"})
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
        except sqlite3.DatabaseError as db_exc:
            db.recover_if_corrupt(db_exc)
            self._send_json(503, {"error": "Database recovered from storage error; please retry."})
        except Exception as e:
            if db.recover_if_corrupt(e):
                self._send_json(503, {"error": "Database recovered from storage error; please retry."})
            else:
                self._send_json(500, {"error": str(e)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()

            if path == "/api/auth/register":
                res = db.create_user(
                    str(body.get("email", "")),
                    str(body.get("full_name", "")),
                    str(body.get("password", "")),
                )
                self._send_json(201, res, set_cookie=self._build_session_cookie(res["token"]))
                return

            if path == "/api/auth/login":
                res = db.authenticate_user(
                    str(body.get("email", "")),
                    str(body.get("password", "")),
                )
                self._send_json(200, res, set_cookie=self._build_session_cookie(res["token"]))
                return

            if path == "/api/auth/quick-access":
                res = db.quick_access_user(str(body.get("email", "")))
                self._send_json(200, res, set_cookie=self._build_session_cookie(res["token"]))
                return

            if path == "/api/auth/reset-password":
                res = db.reset_user_password(
                    str(body.get("email", "")),
                    str(body.get("password", "")),
                )
                self._send_json(200, res, set_cookie=self._build_session_cookie(res["token"]))
                return

            if path == "/api/auth/logout":
                db.delete_session(_get_bearer_token(self.headers))
                self._send_json(200, {"ok": True}, set_cookie=self._build_session_cookie("", clear=True))
                return

            user = self._require_user()
            if not user:
                return
            user_id = user["id"]

            if path == "/api/orders":
                conn = db.get_conn()
                try:
                    res = _place_order_core(conn, user_id, body, enforce_market_hours=True)
                    conn.commit()
                    self._send_json(201, res)
                except Exception as exc:
                    db.add_log(conn, user_id, "ERROR", str(body.get("strategy_slug", "manual")), f"Order failed: {exc}")
                    conn.commit()
                    self._send_json(400, {"error": str(exc)})
                finally:
                    conn.close()
                return

            m_close = re.match(r"^/api/positions/(\d+)/close$", path)
            if m_close:
                pos_id = int(m_close.group(1))
                conn = db.get_conn()
                try:
                    pos = conn.execute("SELECT * FROM positions WHERE id = ? AND user_id = ?", (pos_id, user_id)).fetchone()
                    if not pos:
                        self._send_json(404, {"error": "Position not found"})
                        return
                    if pos["status"] != "OPEN":
                        self._send_json(400, {"error": "Position is already closed"})
                        return
                    resolved = brokers.instrument_master.resolve_option_contract(pos["index_symbol"], int(pos["strike"]), pos["option_type"])
                    exit_p, _ = live_feed.live_stream.get_option_ltp(
                        pos["index_symbol"],
                        float(pos["strike"]),
                        pos["option_type"],
                        symbol_token=resolved.get("symbol_token", ""),
                        exchange=resolved.get("exchange", "NFO"),
                    )
                    if pos["mode"] == "LIVE":
                        _close_live_broker_position(conn, user_id, pos, exit_p, "MANUAL")
                    chg = market_data.calculate_charges(float(pos["entry_price"]), exit_p, int(pos["qty"]))["total"]
                    gross = (exit_p - float(pos["entry_price"])) * int(pos["qty"])
                    net = round(gross - chg, 2)
                    exit_hm = db.now_ist().strftime("%H:%M")

                    conn.execute(
                        """
                        UPDATE positions
                        SET ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = 'MANUAL', realized_pnl = ?, charges = ?
                        WHERE id = ?
                        """,
                        (exit_p, exit_p, exit_hm, net, chg, pos_id),
                    )
                    if pos["mode"] == "PAPER":
                        conn.execute(
                            "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                            (round(exit_p * int(pos["qty"]) - chg, 2), user_id),
                        )
                    db.add_log(
                        conn,
                        user_id,
                        "EXIT",
                        pos["strategy_slug"],
                        f"Manual exit @ {exit_p:.2f} · {pos['contract_symbol']} · Net P&L {'+' if net >= 0 else ''}₹{net:,.2f}",
                    )
                    conn.commit()
                    self._send_json(200, {"ok": True, "exit_price": exit_p, "realized_pnl": net})
                finally:
                    conn.close()
                return

            if path == "/api/kill-switch":
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE strategies SET mode = 'PAUSED', updated_at = ? WHERE user_id = ?", (db.now_ist_iso(), user_id))
                    conn.execute("UPDATE users SET auto_engine_enabled = 0 WHERE id = ?", (user_id,))
                    open_rows = conn.execute("SELECT * FROM positions WHERE user_id = ? AND status = 'OPEN'", (user_id,)).fetchall()
                    exit_hm = db.now_ist().strftime("%H:%M")
                    closed_count = 0
                    for pos in open_rows:
                        resolved = brokers.instrument_master.resolve_option_contract(pos["index_symbol"], int(pos["strike"]), pos["option_type"])
                        exit_p, _ = live_feed.live_stream.get_option_ltp(
                            pos["index_symbol"],
                            float(pos["strike"]),
                            pos["option_type"],
                            symbol_token=resolved.get("symbol_token", ""),
                            exchange=resolved.get("exchange", "NFO"),
                        )
                        if pos["mode"] == "LIVE":
                            _close_live_broker_position(conn, user_id, pos, exit_p, "KILL")
                        chg = market_data.calculate_charges(float(pos["entry_price"]), exit_p, int(pos["qty"]))["total"]
                        net = round((exit_p - float(pos["entry_price"])) * int(pos["qty"]) - chg, 2)
                        conn.execute(
                            """
                            UPDATE positions
                            SET ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = 'KILL', realized_pnl = ?, charges = ?
                            WHERE id = ?
                            """,
                            (exit_p, exit_p, exit_hm, net, chg, pos["id"]),
                        )
                        if pos["mode"] == "PAPER":
                            conn.execute(
                                "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                                (round(exit_p * int(pos["qty"]) - chg, 2), user_id),
                            )
                        closed_count += 1

                    db.add_log(
                        conn,
                        user_id,
                        "WARN",
                        "kill_switch",
                        f"KILL SWITCH TRIGGERED · All strategies paused · {closed_count} open position(s) squared off",
                    )
                    conn.commit()
                    self._send_json(200, {"ok": True, "closed_positions": closed_count})
                finally:
                    conn.close()
                return

            if path == "/api/paper/reset":
                capital = float(body.get("capital", 1000000.0))
                if capital < 10000 or capital > 100000000:
                    raise ValueError("Paper capital must be between ₹10,000 and ₹10,00,00,000")
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE users SET paper_capital = ? WHERE id = ?", (capital, user_id))
                    db.add_log(conn, user_id, "INFO", "paper", f"Paper trading capital set to ₹{capital:,.2f}")
                    conn.commit()
                    self._send_json(200, {"ok": True, "paper_capital": capital})
                finally:
                    conn.close()
                return

            m_connect = re.match(r"^/api/brokers/(zerodha|dhan|angelone)/connect$", path)
            if m_connect:
                code = m_connect.group(1)
                conn = db.get_conn()
                try:
                    existing_b = conn.execute(
                        "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
                        (user_id, code),
                    ).fetchone()
                    client_id = str(body.get("client_id", "")).strip() or (existing_b["client_id"] if existing_b else "")
                    api_key = str(body.get("api_key", "")).strip() or (existing_b["api_key"] if existing_b else "")
                    api_secret = str(body.get("api_secret", "")).strip() or (existing_b["api_secret"] if existing_b else "")
                    access_token = str(body.get("access_token", "")).strip()
                    request_token = str(body.get("request_token", "")).strip()
                    password_pin = str(body.get("password_pin", "")).strip() or (existing_b["password_pin"] if existing_b else "")
                    totp_secret = str(body.get("totp_secret", "")).strip() or (existing_b["totp_secret"] if existing_b else "")

                    feed_token = str(body.get("feed_token", "")).strip()
                    if code == "zerodha":
                        if not api_key:
                            raise ValueError("Zerodha API Key is required")
                        if request_token and api_secret and not access_token:
                            ex = brokers.ZerodhaKiteClient.exchange_session(api_key, api_secret, request_token)
                            access_token = ex["data"].get("access_token", "")
                            client_id = ex["data"].get("user_id", client_id)
                        if not access_token:
                            raise ValueError("Provide a valid Zerodha Access Token (or Request Token + API Secret)")
                        client = brokers.ZerodhaKiteClient(api_key, access_token)
                        margins = client.verify_and_margins()

                    elif code == "dhan":
                        if not client_id or not access_token:
                            raise ValueError("Dhan Client ID and Access Token are required")
                        client = brokers.DhanHQClient(client_id, access_token)
                        margins = client.verify_and_margins()

                    else:
                        if not api_key:
                            raise ValueError("Angel One SmartAPI Key is required")
                        if not access_token:
                            if not client_id or not password_pin or not totp_secret:
                                raise ValueError("Angel One requires Client Code, PIN, and TOTP Secret (or direct JWT Token)")
                            login_res = brokers.AngelOneClient.login(api_key, client_id, password_pin, totp_secret)
                            access_token = login_res["jwt_token"]
                            feed_token = login_res.get("feed_token", "") or feed_token
                        client = brokers.AngelOneClient(api_key, access_token)
                        margins = client.verify_and_margins()
                        if feed_token and client_id:
                            live_feed.live_stream.configure_angelone_ws(api_key, client_id, access_token, feed_token)
                            _warm_option_subscriptions()

                    ts = db.now_ist_iso()
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', client_id = ?, api_key = ?, api_secret = ?, access_token = ?, feed_token = ?, password_pin = ?, totp_secret = ?,
                            feed_latency_ms = ?, margin_available = ?, margin_used = ?, last_verified_at = ?, last_error = '', updated_at = ?
                        WHERE user_id = ? AND broker_code = ?
                        """,
                        (
                            client_id,
                            api_key,
                            api_secret,
                            access_token,
                            feed_token,
                            password_pin,
                            totp_secret,
                            margins["latency_ms"],
                            margins["margin_available"],
                            margins["margin_used"],
                            ts,
                            ts,
                            user_id,
                            code,
                        ),
                    )
                    db.add_log(
                        conn,
                        user_id,
                        "INFO",
                        code,
                        f"Broker authenticated · {code.upper()} · Margin ₹{margins['margin_available']:,.2f} · RTT {margins['latency_ms']}ms",
                    )
                    conn.commit()
                    if code == "angelone":
                        market_data._AO_FAIL_COOLDOWN.clear()
                        market_data._CACHE.pop("ao:snapshot", None)
                        market_data._LAST_GOOD_AO_CANDLES.clear()
                        market_data._LAST_GOOD_OPT_SESSIONS.clear()
                    self._send_json(200, {"ok": True, "broker_code": code, **margins})
                except Exception as exc:
                    ts = db.now_ist_iso()
                    conn.execute(
                        "UPDATE broker_connections SET status = 'ERROR', last_error = ?, updated_at = ? WHERE user_id = ? AND broker_code = ?",
                        (str(exc), ts, user_id, code),
                    )
                    db.add_log(conn, user_id, "ERROR", code, f"Broker authentication failed: {exc}")
                    conn.commit()
                    self._send_json(400, {"error": str(exc)})
                finally:
                    conn.close()
                return

            m_disc = re.match(r"^/api/brokers/(zerodha|dhan|angelone)/disconnect$", path)
            if m_disc:
                code = m_disc.group(1)
                if code == "angelone":
                    live_feed.live_stream.clear_angelone_ws()
                conn = db.get_conn()
                try:
                    conn.execute(
                        "UPDATE broker_connections SET status = 'DISCONNECTED', access_token = '', feed_token = '', last_error = '', updated_at = ? WHERE user_id = ? AND broker_code = ?",
                        (db.now_ist_iso(), user_id, code),
                    )
                    db.add_log(conn, user_id, "INFO", code, f"Disconnected {code.upper()} broker session")
                    conn.commit()
                    self._send_json(200, {"ok": True})
                finally:
                    conn.close()
                return

            m_prim = re.match(r"^/api/brokers/(zerodha|dhan|angelone)/primary$", path)
            if m_prim:
                code = m_prim.group(1)
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE broker_connections SET is_primary = 0 WHERE user_id = ?", (user_id,))
                    conn.execute("UPDATE broker_connections SET is_primary = 1 WHERE user_id = ? AND broker_code = ?", (user_id, code))
                    conn.commit()
                    self._send_json(200, {"ok": True})
                finally:
                    conn.close()
                return

            if path == "/api/brokers/sync":
                conn = db.get_conn()
                try:
                    data = _fetch_live_broker_data(conn, user_id)
                    data["feed_status"] = live_feed.live_stream.status()
                    data["instrument_status"] = brokers.instrument_master.status()
                    self._send_json(200, data)
                finally:
                    conn.close()
                return

            if path == "/api/brokers/daily-login":
                conn = db.get_conn()
                try:
                    summary = _ensure_daily_broker_sessions(conn, user_id, force_refresh=True)
                    data = _fetch_live_broker_data(conn, user_id)
                    data["feed_status"] = live_feed.live_stream.status()
                    data["instrument_status"] = brokers.instrument_master.status()
                    data["daily_login"] = summary
                    self._send_json(200, data)
                finally:
                    conn.close()
                return

            m_cancel = re.match(r"^/api/brokers/(zerodha|dhan|angelone)/orders/cancel$", path)
            if m_cancel:
                code = m_cancel.group(1)
                order_id = str(body.get("order_id", "")).strip()
                if not order_id:
                    raise ValueError("order_id is required")
                conn = db.get_conn()
                try:
                    b_row = conn.execute(
                        "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
                        (user_id, code),
                    ).fetchone()
                    if not b_row or b_row["status"] != "CONNECTED" or not b_row["access_token"]:
                        raise RuntimeError(f"Broker '{code}' is not connected")
                    if code == "zerodha":
                        client = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"])
                    elif code == "dhan":
                        client = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"])
                    else:
                        client = brokers.AngelOneClient(b_row["api_key"], b_row["access_token"])
                    res = client.cancel_order(order_id)
                    db.add_log(conn, user_id, "INFO", code, f"Cancelled {code.upper()} order #{order_id}")
                    conn.commit()
                    self._send_json(200, {"ok": True, "order_id": order_id, "result": res})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                finally:
                    conn.close()
                return

            if path == "/api/strategies/import":
                filename = str(body.get("filename", "")).strip()
                name = str(body.get("name", "")).strip()
                index_symbol = str(body.get("index_symbol", "NIFTY")).upper()
                code_text = str(body.get("code_text", ""))
                if not filename.endswith(".py"):
                    raise ValueError("Strategy file must have a .py extension")
                if not name:
                    name = filename[:-3].replace("_", " ").title()
                slug = re.sub(r"[^a-z0-9_]+", "_", filename[:-3].lower()).strip("_") or f"custom_{int(db.now_ist().timestamp())}"
                if "def " not in code_text:
                    raise ValueError("Python strategy must define at least one function (def ...)")
                tf_raw = str(body.get("timeframe", "5m")).lower()
                timeframe = tf_raw if tf_raw in ("5m", "15m", "1h") else "5m"
                conn = db.get_conn()
                try:
                    ts = db.now_ist_iso()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO strategies
                        (user_id, slug, name, index_symbol, filename, description, mode, lots,
                         target_pct, sl_pct, target_pts, sl_pts, apply_on, strike_mode,
                         force_exit_time, max_trades_per_day, no_trade_start, no_trade_end,
                         max_daily_loss, timeframe, code_text, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'PAPER', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            user_id,
                            slug,
                            name,
                            index_symbol if index_symbol in ("NIFTY", "SENSEX") else "NIFTY",
                            filename,
                            str(body.get("description") or "Custom imported Python strategy"),
                            int(body.get("lots", 2)),
                            float(body.get("target_pts", body.get("target_pct", 20.0))),
                            float(body.get("sl_pts", body.get("sl_pct", 10.0))),
                            float(body.get("target_pts", 20.0)),
                            float(body.get("sl_pts", 10.0)),
                            str(body.get("apply_on", "BOTH")).upper(),
                            market_data.format_strike_mode(
                                *market_data.parse_strike_mode(str(body.get("strike_mode", "ITM1_915")), slug)
                            ),
                            str(body.get("force_exit_time", "15:10")),
                            min(2, max(1, int(body.get("max_trades_per_day", 2) or 2))),
                            str(body.get("no_trade_start", "11:00")),
                            str(body.get("no_trade_end", "13:00")),
                            float(body.get("max_daily_loss", 2600.0)),
                            timeframe,
                            code_text,
                            ts,
                            ts,
                        ),
                    )
                    conn.execute(
                        "DELETE FROM deleted_strategies WHERE user_id = ? AND slug = ?",
                        (user_id, slug),
                    )
                    db.add_log(conn, user_id, "INFO", slug, f"Imported Python strategy {filename} in PAPER mode")
                    conn.commit()
                    self._send_json(201, {"ok": True, "slug": slug})
                finally:
                    conn.close()
                return

            if path == "/api/strategies/deploy-paper":
                conn = db.get_conn()
                try:
                    self._send_json(200, _deploy_all_paper(conn, user_id))
                finally:
                    conn.close()
                return

            if path == "/api/strategies/deploy-live":
                conn = db.get_conn()
                try:
                    self._send_json(200, _deploy_all_live(conn, user_id))
                finally:
                    conn.close()
                return

            m_scan = re.match(r"^/api/strategies/([a-z0-9_]+)/scan$", path)
            if m_scan:
                slug = m_scan.group(1)
                conn = db.get_conn()
                try:
                    status_code, payload = _execute_strategy_scan(conn, user_id, slug, body)
                    self._send_json(status_code, payload)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                finally:
                    conn.close()
                return

            if path == "/api/engine/auto":
                enabled = bool(body.get("enabled", False))
                market_open, market_label = market_data.is_indian_market_open()
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE users SET auto_engine_enabled = ? WHERE id = ?", (1 if enabled else 0, user_id))
                    if enabled:
                        log_msg = (
                            "Server background auto-engine ENABLED (scanning all active strategies)"
                            if market_open
                            else f"Server background auto-engine ARMED ({market_label} · entries paused until market opens)"
                        )
                    else:
                        log_msg = "Server background auto-engine PAUSED"
                    db.add_log(conn, user_id, "INFO", "engine", log_msg)
                    conn.commit()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "auto_engine_enabled": enabled,
                            "market_open": market_open,
                            "market_status": market_label,
                        },
                    )
                finally:
                    conn.close()
                return

            if path == "/api/instruments/refresh":
                res = brokers.instrument_master.refresh()
                if res.get("ok"):
                    _warm_option_subscriptions()
                self._send_json(200 if res.get("ok") else 502, {**res, "status": brokers.instrument_master.status()})
                return

            if path == "/api/backtest":
                slug = str(body.get("strategy_slug", "orb_breakout"))
                conn = db.get_conn()
                try:
                    st = conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone()
                finally:
                    conn.close()
                result = market_data.run_backtest(
                    strategy_slug=slug,
                    index_symbol=str(body.get("index_symbol", st["index_symbol"] if st else "NIFTY")),
                    period=str(body.get("period", "1M")),
                    target_pts=float(body.get("target_pts", st["target_pts"] if st else 20.0)),
                    sl_pts=float(body.get("sl_pts", st["sl_pts"] if st else 10.0)),
                    lots=int(body.get("lots", st["lots"] if st else 2)),
                    slippage_pts=float(body.get("slippage_pts", 0.5)),
                    brokerage_per_order=float(body.get("brokerage_per_order", 20.0)),
                    max_trades_per_day=int(body.get("max_trades_per_day", st["max_trades_per_day"] if st else 2)),
                    no_trade_start=str(body.get("no_trade_start", st["no_trade_start"] if st else "11:00")),
                    no_trade_end=str(body.get("no_trade_end", st["no_trade_end"] if st else "13:00")),
                    force_exit_time=str(body.get("force_exit_time", st["force_exit_time"] if st else "15:10")),
                    max_daily_loss=float(body.get("max_daily_loss", st["max_daily_loss"] if st else 2600.0)),
                    apply_on=str(body.get("apply_on", st["apply_on"] if st else "BOTH")),
                    code_text=st["code_text"] if st else None,
                    timeframe=str(body.get("timeframe", st["timeframe"] if st else "5m")),
                    strike_mode=str(body.get("strike_mode", st["strike_mode"] if st else "ITM1_915")),
                )
                self._send_json(200, result)
                return

            self._send_json(404, {"error": f"Unknown endpoint {path}"})
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
        except sqlite3.DatabaseError as db_exc:
            db.recover_if_corrupt(db_exc)
            self._send_json(503, {"error": "Database recovered from storage error; please retry."})
        except Exception as e:
            if db.recover_if_corrupt(e):
                self._send_json(503, {"error": "Database recovered from storage error; please retry."})
            else:
                self._send_json(500, {"error": str(e)})

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            user = self._require_user()
            if not user:
                return
            user_id = user["id"]
            body = self._read_json()

            m_st = re.match(r"^/api/strategies/([a-z0-9_]+)$", path)
            if m_st:
                slug = m_st.group(1)
                conn = db.get_conn()
                try:
                    st = conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone()
                    if not st:
                        self._send_json(404, {"error": "Strategy not found"})
                        return
                    mode = str(body.get("mode", st["mode"])).upper()
                    if mode not in ("LIVE", "PAPER", "PAUSED"):
                        raise ValueError("Strategy mode must be LIVE, PAPER, or PAUSED")
                    if mode == "LIVE" and st["mode"] != "LIVE":
                        _ensure_daily_broker_sessions(conn, user_id)
                        conn_broker = conn.execute(
                            "SELECT broker_code FROM broker_connections WHERE user_id = ? AND status = 'CONNECTED' AND access_token != '' LIMIT 1",
                            (user_id,),
                        ).fetchone()
                        if not conn_broker:
                            raise ValueError("No broker API is connected for today. Connect Angel One, Zerodha, or Dhan in Brokers before switching to LIVE.")
                    lots = int(body.get("lots", st["lots"]))
                    target_pts = float(body.get("target_pts", st["target_pts"] if st["target_pts"] is not None else 20.0))
                    sl_pts = float(body.get("sl_pts", st["sl_pts"] if st["sl_pts"] is not None else 10.0))
                    target_pct = float(body.get("target_pct", target_pts))
                    sl_pct = float(body.get("sl_pct", sl_pts))
                    apply_on = str(body.get("apply_on", st["apply_on"] or "BOTH")).upper()
                    raw_strike_mode = str(body.get("strike_mode", st["strike_mode"] or "ITM1_915"))
                    itm_d, sm_anchor = market_data.parse_strike_mode(raw_strike_mode, slug)
                    strike_mode = market_data.format_strike_mode(itm_d, sm_anchor)
                    force_exit_time = str(body.get("force_exit_time", st["force_exit_time"] or "15:10"))
                    max_trades_per_day = min(2, max(1, int(body.get("max_trades_per_day", st["max_trades_per_day"] or 2) or 2)))
                    no_trade_start = str(body.get("no_trade_start", st["no_trade_start"] or "11:00"))
                    no_trade_end = str(body.get("no_trade_end", st["no_trade_end"] or "13:00"))
                    max_daily_loss = float(body.get("max_daily_loss", st["max_daily_loss"] or 1300.0))
                    index_symbol = str(body.get("index_symbol", st["index_symbol"])).upper()
                    timeframe = str(body.get("timeframe", st["timeframe"] or "5m"))
                    code_text = str(body.get("code_text", st["code_text"]))

                    conn.execute(
                        """
                        UPDATE strategies
                        SET mode = ?, lots = ?, target_pct = ?, sl_pct = ?, target_pts = ?, sl_pts = ?,
                            apply_on = ?, strike_mode = ?, force_exit_time = ?, max_trades_per_day = ?, no_trade_start = ?,
                            no_trade_end = ?, max_daily_loss = ?, index_symbol = ?, timeframe = ?, code_text = ?, updated_at = ?
                        WHERE user_id = ? AND slug = ?
                        """,
                        (
                            mode, lots, target_pct, sl_pct, target_pts, sl_pts,
                            apply_on, strike_mode, force_exit_time, max_trades_per_day, no_trade_start,
                            no_trade_end, max_daily_loss, index_symbol, timeframe, code_text, db.now_ist_iso(), user_id, slug,
                        ),
                    )
                    db.add_log(
                        conn,
                        user_id,
                        "INFO",
                        slug,
                        f"Strategy updated · mode {mode} · ITM{itm_d} · {lots} lot(s) · TGT +{target_pts:.0f} pts · SL -{sl_pts:.0f} pts · Exit {force_exit_time}",
                    )
                    conn.commit()
                    updated = dict(conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone())
                    self._send_json(200, {"strategy": updated})
                finally:
                    conn.close()
                return

            self._send_json(404, {"error": f"Unknown endpoint {path}"})
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
        except sqlite3.DatabaseError as db_exc:
            db.recover_if_corrupt(db_exc)
            self._send_json(503, {"error": "Database recovered from storage error; please retry."})
        except Exception as e:
            if db.recover_if_corrupt(e):
                self._send_json(503, {"error": "Database recovered from storage error; please retry."})
            else:
                self._send_json(500, {"error": str(e)})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            user = self._require_user()
            if not user:
                return
            user_id = user["id"]

            m_st = re.match(r"^/api/strategies/([a-z0-9_-]+)$", path)
            if m_st:
                slug = m_st.group(1)
                conn = db.get_conn()
                try:
                    st = conn.execute(
                        "SELECT slug, name FROM strategies WHERE user_id = ? AND slug = ?",
                        (user_id, slug),
                    ).fetchone()
                    if not st:
                        self._send_json(404, {"error": "Strategy not found"})
                        return
                    open_cnt_row = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM positions WHERE user_id = ? AND strategy_slug = ? AND status = 'OPEN'",
                        (user_id, slug),
                    ).fetchone()
                    if open_cnt_row and int(open_cnt_row["cnt"]) > 0:
                        raise ValueError(f"Close open positions for {st['name']} before deleting.")
                    conn.execute("DELETE FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug))
                    conn.execute(
                        "INSERT OR IGNORE INTO deleted_strategies (user_id, slug, deleted_at) VALUES (?, ?, ?)",
                        (user_id, slug, db.now_ist_iso()),
                    )
                    db.add_log(conn, user_id, "INFO", slug, f"Deleted strategy {st['name']} ({slug})")
                    conn.commit()
                    self._send_json(200, {"ok": True, "slug": slug, "name": st["name"]})
                finally:
                    conn.close()
                return

            self._send_json(404, {"error": f"Unknown endpoint {path}"})
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
        except sqlite3.DatabaseError as db_exc:
            db.recover_if_corrupt(db_exc)
            self._send_json(503, {"error": "Database recovered from storage error; please retry."})
        except Exception as e:
            if db.recover_if_corrupt(e):
                self._send_json(503, {"error": "Database recovered from storage error; please retry."})
            else:
                self._send_json(500, {"error": str(e)})


def _reconcile_live_orders(conn, user_id: int) -> None:
    """
    Reconciles recent LIVE orders/positions against connected broker order book
    so real average fill prices and rejections stay synchronized, and auto-chases
    any pending BUY LIMIT order that has not filled within ~1s.
    """
    b_rows = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? AND status = 'CONNECTED' AND access_token != ''",
        (user_id,),
    ).fetchall()
    if not b_rows:
        return
    open_live = conn.execute(
        "SELECT * FROM positions WHERE user_id = ? AND status = 'OPEN' AND mode = 'LIVE'",
        (user_id,),
    ).fetchall()
    if not open_live:
        return

    now_ts = time.time()
    for b_row in b_rows:
        code = b_row["broker_code"]
        try:
            if code == "zerodha":
                client = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"])
            elif code == "dhan":
                client = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"])
            else:
                client = brokers.AngelOneClient(b_row["api_key"], b_row["access_token"])
            orders = client.get_orders()
            order_by_id = {
                str(o.get("orderid") or o.get("order_id") or o.get("orderId") or ""): o
                for o in orders
            }
            local_orders = conn.execute(
                "SELECT * FROM orders WHERE user_id = ? AND broker_code = ? AND mode = 'LIVE' ORDER BY id DESC LIMIT 10",
                (user_id, code),
            ).fetchall()
            for lo in local_orders:
                oid = str(lo["broker_order_id"])
                bo = order_by_id.get(oid)
                if not bo:
                    continue
                b_status = str(bo.get("status") or bo.get("orderStatus") or "").upper()
                avg_px = float(bo.get("averageprice") or bo.get("average_price") or bo.get("tradedPrice") or 0.0)
                if avg_px > 0 and abs(avg_px - float(lo["price"])) > 0.01:
                    old_px = float(lo["price"])
                    conn.execute("UPDATE orders SET price = ? WHERE id = ?", (avg_px, lo["id"]))
                    if lo["side"] == "BUY":
                        open_match = conn.execute(
                            """
                            SELECT id, entry_price, target_price, sl_price FROM positions
                            WHERE user_id = ? AND strategy_slug = ? AND broker_code = ? AND mode = 'LIVE' AND status = 'OPEN' AND contract_symbol = ?
                            ORDER BY id DESC LIMIT 1
                            """,
                            (user_id, lo["strategy_slug"], code, lo["contract_symbol"]),
                        ).fetchone()
                        if open_match:
                            t_p = float(open_match["target_price"] or 0.0)
                            s_p = float(open_match["sl_price"] or 0.0)
                            new_t = round(avg_px + max(0.0, t_p - old_px), 2) if t_p > 0 else 0.0
                            new_s = (
                                s_p
                                if lo["strategy_slug"] == "orb_30m"
                                else (round(max(0.05, avg_px - max(0.0, old_px - s_p)), 2) if s_p > 0 else 0.0)
                            )
                            conn.execute(
                                "UPDATE positions SET entry_price = ?, target_price = ?, sl_price = ? WHERE id = ?",
                                (avg_px, new_t, new_s, open_match["id"]),
                            )
                if b_status in ("REJECTED", "CANCELLED") and lo["status"] != b_status:
                    rej_text = str(bo.get("text") or bo.get("omsErrorDescription") or b_status)
                    conn.execute(
                        "UPDATE orders SET status = ?, rejection_reason = ? WHERE id = ?",
                        (b_status, rej_text, lo["id"]),
                    )
                    if lo["side"] == "BUY":
                        conn.execute(
                            """
                            UPDATE positions
                            SET status = 'CLOSED', exit_price = 0.0, exit_time = ?, exit_reason = ?, realized_pnl = 0.0, charges = 0.0
                            WHERE user_id = ? AND strategy_slug = ? AND broker_code = ? AND mode = 'LIVE' AND status = 'OPEN' AND contract_symbol = ?
                            """,
                            (db.now_ist().strftime("%H:%M"), f"BROKER_{b_status}", user_id, lo["strategy_slug"], code, lo["contract_symbol"]),
                        )
                    db.add_log(conn, user_id, "WARN", lo["strategy_slug"], f"[{code.upper()}] Order #{oid} {b_status}: {rej_text}")
                elif (
                    lo["side"] == "BUY"
                    and lo["order_type"] == "LIMIT"
                    and b_status in ("OPEN", "PENDING", "VALIDATION PENDING", "PUT ORDER REQ RECEIVED", "MODIFY VALIDATION PENDING")
                    and (now_ts - _AUTO_CHASED_ORDERS.get(oid, 0.0)) >= 1.5
                ):
                    try:
                        resolved_c = brokers.instrument_master.resolve_option_contract(lo["index_symbol"], int(lo["strike"]), lo["option_type"])
                        cur_ltp, _ = live_feed.live_stream.get_option_ltp(
                            lo["index_symbol"],
                            float(lo["strike"]),
                            lo["option_type"],
                            symbol_token=resolved_c.get("symbol_token", ""),
                            exchange=resolved_c.get("exchange", "NFO"),
                        )
                        if cur_ltp > 0:
                            chase_px = _round_tick_05(cur_ltp + _live_aggressive_buffer(cur_ltp))
                            qty_c = int(lo["qty"])
                            if code == "zerodha":
                                client.modify_order(oid, qty_c, "LIMIT", chase_px)
                            elif code == "dhan":
                                client.modify_order(oid, qty_c, "LIMIT", chase_px)
                            else:
                                exch_c = market_data.INDEX_CONFIG.get(str(lo["index_symbol"] or "NIFTY").upper(), market_data.INDEX_CONFIG["NIFTY"])["exchange"]
                                tok_c = str(resolved_c.get("symbol_token") or "")
                                if tok_c:
                                    client.modify_order(oid, exch_c, resolved_c["tradingsymbol"], tok_c, qty_c, "LIMIT", chase_px)
                            _AUTO_CHASED_ORDERS[oid] = now_ts
                            _LIVE_FAST_RECONCILE_UNTIL[user_id] = now_ts + 12.0
                            db.add_log(
                                conn,
                                user_id,
                                "ORDER",
                                lo["strategy_slug"],
                                f"[{code.upper()}] Auto-chased pending BUY #{oid} -> Limit ₹{chase_px:.2f}",
                            )
                    except Exception:
                        pass
        except Exception as exc:
            if _is_auth_error_msg(str(exc)):
                if code == "angelone" and _refresh_angelone_session_if_possible(conn, user_id, b_row):
                    continue
                ts = db.now_ist_iso()
                conn.execute(
                    "UPDATE broker_connections SET status = 'EXPIRED', access_token = '', last_error = ?, updated_at = ? WHERE id = ?",
                    (f"Daily login required ({exc})", ts, b_row["id"]),
                )
            continue


def _hhmm_to_candle_bucket(hhmm_str: str, timeframe: str, session_date: str) -> int | None:
    s = str(hhmm_str or "").strip()
    if not s or ":" not in s:
        return None
    try:
        dt = datetime.strptime(f"{session_date} {s[:5]}", "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST)
        return market_data._intraday_bar_bucket(dt, timeframe)
    except Exception:
        return None


def _in_same_candle_as_closed_trade(today_pos: list, timeframe: str, now_hm: str, today: str) -> bool:
    if not today_pos:
        return False
    last_pos = today_pos[-1]
    if str(last_pos["status"] or "").upper() != "CLOSED":
        return False
    exit_hm = str(last_pos["exit_time"] or "").strip()
    if not exit_hm:
        return False
    cur_bucket = _hhmm_to_candle_bucket(now_hm, timeframe, today)
    if cur_bucket is None:
        return False
    entry_bucket = _hhmm_to_candle_bucket(str(last_pos["entry_time"] or ""), timeframe, today)
    exit_bucket = _hhmm_to_candle_bucket(exit_hm, timeframe, today)
    return cur_bucket == entry_bucket or cur_bucket == exit_bucket


def _run_auto_engine_cycle(conn, user_id: int, now_hm: str, today: str, market_open: bool) -> int:
    """
    Evaluates ALL active (PAPER/LIVE) strategies for a user with auto_engine_enabled=1.
    Returns count of new orders placed.
    """
    if not market_open:
        return 0
    strategies = conn.execute(
        "SELECT * FROM strategies WHERE user_id = ? AND mode IN ('PAPER', 'LIVE') ORDER BY CASE WHEN mode = 'LIVE' THEN 0 ELSE 1 END, id ASC",
        (user_id,),
    ).fetchall()
    if not strategies:
        return 0

    primary_row = conn.execute(
        "SELECT broker_code FROM broker_connections WHERE user_id = ? ORDER BY status = 'CONNECTED' DESC, is_primary DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    live_broker = primary_row["broker_code"] if primary_row else "angelone"

    placed = 0
    for st in strategies:
        slug = st["slug"]
        ntz_start = st["no_trade_start"] or "11:00"
        ntz_end = st["no_trade_end"] or "13:00"
        force_exit_time = st["force_exit_time"] or "15:10"
        if market_data.is_in_no_trade_zone(now_hm, ntz_start, ntz_end):
            continue
        if now_hm >= force_exit_time:
            continue

        today_pos = conn.execute(
            "SELECT * FROM positions WHERE user_id = ? AND strategy_slug = ? AND session_date = ? ORDER BY id ASC",
            (user_id, slug, today),
        ).fetchall()
        max_trades = min(2, max(1, int(st["max_trades_per_day"] or 2)))
        allowed_today, _ = market_data.can_open_strategy_trade_today([dict(p) for p in today_pos], max_trades)
        if not allowed_today:
            continue

        st_tf = st["timeframe"] or "5m"
        if _in_same_candle_as_closed_trade(today_pos, st_tf, now_hm, today):
            continue

        daily_realized = sum(float(p["realized_pnl"]) for p in today_pos if p["status"] == "CLOSED")
        max_loss = float(st["max_daily_loss"] or 2600.0)
        if daily_realized <= -abs(max_loss):
            continue

        is_renko = slug in market_data.RENKO_BUILTIN_SLUGS
        st_target_pts = 0.0 if is_renko else (float(st["target_pts"]) if st["target_pts"] is not None and float(st["target_pts"]) > 0 else (30.0 if slug == "orb_30m" else 20.0))
        st_sl_pts = 0.0 if (is_renko or slug == "orb_30m") else (float(st["sl_pts"]) if st["sl_pts"] is not None else 10.0)
        try:
            scan_res = market_data.scan_live_option_signals(
                slug=slug,
                index_symbol=st["index_symbol"],
                apply_on=st["apply_on"] or "BOTH",
                ntz_start=ntz_start,
                ntz_end=ntz_end,
                force_execute=False,
                code_text=st["code_text"],
                params={
                    "target_pts": st_target_pts,
                    "sl_pts": st_sl_pts,
                    "lots": st["lots"] or 2,
                    "allow_active_streak": is_renko and len(today_pos) == 0,
                },
                timeframe=st["timeframe"] or "5m",
                strike_mode=st["strike_mode"] or "ITM1_915",
            )
        except Exception as scan_exc:
            db.add_log(conn, user_id, "ERROR", slug, f"[AUTO-ENGINE] Scan error: {scan_exc}")
            continue
        if not scan_res.get("triggered") or not scan_res.get("chosen"):
            continue

        chosen = scan_res["chosen"]
        is_live_mode = str(st["mode"]).upper() == "LIVE"
        buf_pts = _live_aggressive_buffer(float(chosen["ltp"])) if is_live_mode else 0.50
        db.add_log(conn, user_id, "SIGNAL", slug, f"[AUTO-ENGINE] {chosen['contract_symbol']} · {chosen['reason']}")
        try:
            order_payload = {
                "mode": st["mode"],
                "broker_code": "paper" if st["mode"] == "PAPER" else live_broker,
                "strategy_slug": slug,
                "index_symbol": st["index_symbol"],
                "strike": chosen["strike"],
                "option_type": chosen["option_type"],
                "side": "BUY",
                "order_type": "LIMIT",
                "price": 0.0,
                "limit_buffer": buf_pts,
                "lots": st["lots"],
                "target_pts": st_target_pts,
                "sl_pts": st_sl_pts,
            }
            if chosen.get("sl_price") is not None and float(chosen.get("sl_price") or 0.0) > 0:
                order_payload["sl_price"] = round(max(0.05, float(chosen["sl_price"])), 2)
            _place_order_core(
                conn,
                user_id,
                order_payload,
            )
            conn.commit()
            placed += 1
        except Exception as exc:
            db.add_log(conn, user_id, "ERROR", slug, f"[AUTO-ENGINE] Entry skipped: {exc}")
    return placed


def _warm_option_subscriptions() -> int:
    """
    Pre-subscribes ATM and +/-1 ITM/OTM NIFTY & SENSEX CE/PE contracts to SmartWebSocketV2
    so real-time option LTPs are already streaming before the first trade entry triggers.
    """
    st = brokers.instrument_master.status()
    if st.get("contracts_count", 0) == 0:
        return 0
    try:
        snap = live_feed.live_stream.get_snapshot()
    except Exception:
        return 0
    tickers = snap.get("tickers", {})
    count = 0
    for idx in ("NIFTY", "SENSEX"):
        cfg = market_data.INDEX_CONFIG[idx]
        spot = float(tickers.get(idx, {}).get("price") or 0.0)
        if spot <= 0:
            continue
        atm = market_data.get_atm_strike(spot, idx)
        step = int(cfg["step"])
        for offset in range(-3, 4):
            strike = atm + offset * step
            for opt_type in ("CE", "PE"):
                resolved = brokers.instrument_master.resolve_option_contract(idx, strike, opt_type)
                tok = str(resolved.get("symbol_token") or "").strip()
                if tok:
                    live_feed.live_stream.subscribe_option(resolved.get("exchange", cfg["exchange"]), tok)
                    count += 1
    return count


def _bootstrap_connected_streams_and_masters() -> None:
    has_angel_ws = False
    try:
        conn = db.get_conn()
        try:
            uid_rows = conn.execute(
                "SELECT DISTINCT user_id FROM broker_connections WHERE status IN ('CONNECTED', 'EXPIRED')"
            ).fetchall()
            for ur in uid_rows:
                _ensure_daily_broker_sessions(conn, ur["user_id"])
            row = conn.execute(
                "SELECT api_key, client_id, access_token, feed_token FROM broker_connections WHERE broker_code = 'angelone' AND status = 'CONNECTED' AND access_token != '' LIMIT 1"
            ).fetchone()
            if row and row["feed_token"] and row["client_id"]:
                has_angel_ws = True
                live_feed.live_stream.configure_angelone_ws(
                    row["api_key"], row["client_id"], row["access_token"], row["feed_token"]
                )
        finally:
            conn.close()
    except Exception:
        pass
    st = brokers.instrument_master.status()
    if st["contracts_count"] == 0 or st["age_seconds"] > 43200:
        brokers.instrument_master.refresh(timeout_sec=12)
    if has_angel_ws:
        _warm_option_subscriptions()


def _prewarm_live_broker_sockets() -> None:
    try:
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT DISTINCT broker_code FROM broker_connections WHERE status = 'CONNECTED' AND access_token != ''"
            ).fetchall()
        finally:
            conn.close()
        host_map = {
            "angelone": brokers.AngelOneClient.BASE,
            "zerodha": brokers.ZerodhaKiteClient.BASE,
            "dhan": brokers.DhanHQClient.BASE,
        }
        for r in rows:
            base = host_map.get(str(r["broker_code"] or "").lower())
            if base:
                brokers.prewarm_host(base)
    except Exception:
        pass


def _strategy_worker_loop() -> None:
    last_scan_ts = 0.0
    last_reconcile_ts = 0.0
    last_daily_broker_ts = 0.0
    last_warm_ts = 0.0
    while True:
        market_open = False
        try:
            now_ts = time.time()
            now_hm = db.now_ist().strftime("%H:%M")
            today = db.now_ist().strftime("%Y-%m-%d")
            market_open, _ = market_data.is_indian_market_open()
            scan_interval = 0.25 if market_open else 5.0
            run_scan = (now_ts - last_scan_ts) >= scan_interval
            run_daily_broker = (now_ts - last_daily_broker_ts) >= 60.0
            run_warm = market_open and (now_ts - last_warm_ts) >= 24.0
            if run_scan:
                last_scan_ts = now_ts
            if run_daily_broker:
                last_daily_broker_ts = now_ts
            if run_warm:
                last_warm_ts = now_ts
                _warm_option_subscriptions()
                _prewarm_live_broker_sockets()

            conn = db.get_conn()
            try:
                users = conn.execute("SELECT id, auto_engine_enabled FROM users").fetchall()
                any_reconciled = False
                for u in users:
                    uid = u["id"]
                    if run_daily_broker:
                        _ensure_daily_broker_sessions(conn, uid)
                    _mark_to_market_paper_positions(conn, uid)
                    fast_until = _LIVE_FAST_RECONCILE_UNTIL.get(uid, 0.0)
                    reconcile_gap = 1.2 if now_ts < fast_until else 20.0
                    if (now_ts - last_reconcile_ts) >= reconcile_gap:
                        _reconcile_live_orders(conn, uid)
                        any_reconciled = True
                    if run_scan and bool(u["auto_engine_enabled"]):
                        t_scan_start = time.time()
                        _run_auto_engine_cycle(conn, uid, now_hm, today, market_open)
                        if (time.time() - t_scan_start) > 0.35:
                            _mark_to_market_paper_positions(conn, uid, only_mode="LIVE")
                if any_reconciled:
                    last_reconcile_ts = time.time()
                conn.commit()
            finally:
                conn.close()
        except sqlite3.DatabaseError as db_exc:
            if db.recover_if_corrupt(db_exc):
                print(f"[GammaDeskWorker] Recovered SQLite database after error: {db_exc}", flush=True)
            else:
                print(f"[GammaDeskWorker] Loop DB error: {db_exc}", flush=True)
        except Exception as worker_exc:
            if db.recover_if_corrupt(worker_exc):
                print(f"[GammaDeskWorker] Recovered SQLite database after error: {worker_exc}", flush=True)
            else:
                print(f"[GammaDeskWorker] Loop error: {worker_exc}", flush=True)
        time.sleep(0.15 if market_open else 1.5)


def _execute_strategy_scan(conn, user_id: int, slug: str, body: dict) -> tuple[int, dict]:
    st = conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone()
    if not st:
        return 404, {"error": "Strategy not found"}

    market_open, market_label = market_data.is_indian_market_open()
    if not market_open:
        msg = f"Market is closed ({market_label}). Paper & Live trade activation is paused outside Mon–Fri 09:15–15:30 IST."
        db.add_log(conn, user_id, "INFO", slug, f"Scan/entry paused · {market_label}")
        conn.commit()
        return 200, {
            "triggered": False,
            "market_open": False,
            "market_status": market_label,
            "message": msg,
        }

    if st["mode"] == "PAUSED":
        raise ValueError("Strategy is PAUSED. Switch to PAPER or LIVE before running a signal scan.")

    _mark_to_market_paper_positions(conn, user_id)
    today = db.now_ist().strftime("%Y-%m-%d")
    today_pos = conn.execute(
        "SELECT * FROM positions WHERE user_id = ? AND strategy_slug = ? AND session_date = ? ORDER BY id ASC",
        (user_id, slug, today),
    ).fetchall()
    max_trades = min(2, max(1, int(st["max_trades_per_day"] or 2)))
    max_loss = float(st["max_daily_loss"] or 1300.0)
    ntz_start = st["no_trade_start"] or "11:00"
    ntz_end = st["no_trade_end"] or "13:00"
    force_exit_time = st["force_exit_time"] or "15:10"
    apply_on = st["apply_on"] or "BOTH"

    daily_realized = sum(
        float(p["realized_pnl"]) for p in today_pos if p["status"] == "CLOSED"
    )
    force_paper = bool(body.get("force_execute", False))

    allowed_today, rule_msg = market_data.can_open_strategy_trade_today(
        [dict(p) for p in today_pos],
        max_trades,
    )
    if not force_paper and not allowed_today:
        db.add_log(conn, user_id, "INFO" if "Target" in rule_msg else "WARN", slug, rule_msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "message": rule_msg}

    if not force_paper and daily_realized <= -abs(max_loss):
        msg = f"Max daily loss limit (₹{max_loss:,.0f}) reached ({daily_realized:,.2f})"
        db.add_log(conn, user_id, "WARN", slug, msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "message": msg}

    now_hm_scan = db.now_ist().strftime("%H:%M")
    if not force_paper and _in_same_candle_as_closed_trade(today_pos, st["timeframe"] or "5m", now_hm_scan, today):
        msg = f"Waiting for next {st['timeframe'] or '5m'} candle after previous SL exit before evaluating 2nd setup"
        db.add_log(conn, user_id, "INFO", slug, msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "message": msg}

    idx = st["index_symbol"]
    tf = st["timeframe"] or "5m"
    strike_mode = st["strike_mode"] or "ITM1_915"
    is_renko_scan = slug in market_data.RENKO_BUILTIN_SLUGS
    st_target_pts = 0.0 if is_renko_scan else (float(st["target_pts"]) if st["target_pts"] is not None and float(st["target_pts"]) > 0 else (30.0 if slug == "orb_30m" else 20.0))
    st_sl_pts = 0.0 if (is_renko_scan or slug == "orb_30m") else (float(st["sl_pts"]) if st["sl_pts"] is not None else 10.0)
    scan_res = market_data.scan_live_option_signals(
        slug=slug,
        index_symbol=idx,
        apply_on=apply_on,
        ntz_start=ntz_start,
        ntz_end=ntz_end,
        force_execute=force_paper,
        code_text=st["code_text"],
        params={
            "target_pts": st_target_pts,
            "sl_pts": st_sl_pts,
            "lots": st["lots"] or 2,
            "allow_active_streak": is_renko_scan and len(today_pos) == 0,
        },
        timeframe=tf,
        strike_mode=strike_mode,
    )

    now_hm = db.now_ist().strftime("%H:%M")
    if not force_paper and market_data.is_in_no_trade_zone(now_hm, ntz_start, ntz_end):
        msg = f"No-Trade Zone active ({ntz_start}–{ntz_end} IST) · No new entries"
        db.add_log(conn, user_id, "INFO", slug, msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "spot": scan_res["spot"], "message": msg}

    if not force_paper and now_hm >= force_exit_time:
        msg = f"Past force exit time ({force_exit_time} IST) · No new entries"
        db.add_log(conn, user_id, "INFO", slug, msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "spot": scan_res["spot"], "message": msg}

    if not scan_res["triggered"] or not scan_res["chosen"]:
        anchor_lbl = scan_res.get("anchor_hhmm", "09:15")
        anchor_px = scan_res.get("spot_anchor_close", scan_res["spot_915_close"])
        itm_d = scan_res.get("itm_depth", 1)
        sel_ce = scan_res.get("selected_ce", scan_res["itm1_ce"])
        sel_pe = scan_res.get("selected_pe", scan_res["itm1_pe"])
        msg = (
            f"Live scan {idx} ({tf}) ({anchor_lbl} spot {anchor_px:.2f} · "
            f"ITM{itm_d} {sel_ce} CE / {sel_pe} PE) · No entry trigger"
        )
        db.add_log(conn, user_id, "INFO", slug, msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "spot": scan_res["spot"], "message": msg}

    chosen = scan_res["chosen"]
    primary_row = conn.execute(
        "SELECT broker_code FROM broker_connections WHERE user_id = ? ORDER BY status = 'CONNECTED' DESC, is_primary DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    live_broker = primary_row["broker_code"] if primary_row else "angelone"
    is_live_scan = str(st["mode"]).upper() == "LIVE"
    scan_buf = _live_aggressive_buffer(float(chosen["ltp"])) if is_live_scan else 0.50
    aggressive_limit_price = _round_tick_05(float(chosen["ltp"]) + scan_buf)

    db.add_log(
        conn,
        user_id,
        "SIGNAL",
        slug,
        f"{chosen['contract_symbol']} · {chosen['reason']}",
    )
    scan_order_payload = {
        "mode": st["mode"],
        "broker_code": "paper" if st["mode"] == "PAPER" else live_broker,
        "strategy_slug": slug,
        "index_symbol": idx,
        "strike": chosen["strike"],
        "option_type": chosen["option_type"],
        "side": "BUY",
        "order_type": "LIMIT",
        "price": aggressive_limit_price,
        "limit_buffer": scan_buf,
        "lots": st["lots"],
        "target_pts": st_target_pts,
        "sl_pts": st_sl_pts,
    }
    if chosen.get("sl_price") is not None and float(chosen.get("sl_price") or 0.0) > 0:
        scan_order_payload["sl_price"] = round(max(0.05, float(chosen["sl_price"])), 2)
    order_res = _place_order_core(
        conn,
        user_id,
        scan_order_payload,
        enforce_market_hours=True,
    )
    conn.commit()
    return 200, {
        "triggered": True,
        "market_open": True,
        "signal": chosen["option_type"],
        "contract": chosen["contract_symbol"],
        "reason": chosen["reason"],
        "order": order_res,
    }


def _cleanup_weekend_open_paper_positions() -> None:
    """Closes accidental OPEN PAPER positions created on Sat/Sun before weekend guard and restores paper margin."""
    from datetime import datetime
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM positions WHERE status = 'OPEN' AND mode = 'PAPER'"
        ).fetchall()
        now_hm = db.now_ist().strftime("%H:%M")
        cleaned = 0
        for row in rows:
            try:
                s_dt = datetime.strptime(str(row["session_date"]), "%Y-%m-%d")
            except Exception:
                continue
            if s_dt.weekday() < 5:
                continue
            refund = round(float(row["entry_price"]) * int(row["qty"]), 2)
            conn.execute(
                """
                UPDATE positions
                SET ltp = entry_price, status = 'CLOSED', exit_price = entry_price,
                    exit_time = ?, exit_reason = 'WEEKEND_VOID', realized_pnl = 0.0, charges = 0.0
                WHERE id = ?
                """,
                (now_hm, row["id"]),
            )
            conn.execute(
                "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                (refund, row["user_id"]),
            )
            db.add_log(
                conn,
                row["user_id"],
                "INFO",
                row["strategy_slug"],
                f"Cleared weekend paper position {row['contract_symbol']} (market closed on Sat/Sun) · ₹{refund:,.2f} margin restored",
            )
            cleaned += 1
        if cleaned:
            conn.commit()
    finally:
        conn.close()


def main() -> None:
    db.init_db()
    _cleanup_weekend_open_paper_positions()
    live_feed.live_stream.start()
    threading.Thread(target=_bootstrap_connected_streams_and_masters, name="GammaDeskBootstrap", daemon=True).start()
    threading.Thread(target=_strategy_worker_loop, name="GammaDeskStrategyWorker", daemon=True).start()
    port = int(os.environ.get("PYTHON_ENGINE_PORT", "8001"))
    server = ThreadingHTTPServer(("127.0.0.1", port), RequestHandler)
    print(f"GammaDesk Python Engine listening on 127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
