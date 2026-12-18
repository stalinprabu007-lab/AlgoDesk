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
import strategy_export


_DAILY_REFRESH_ATTEMPTS: dict[tuple[int, str], float] = {}
_LIVE_FAST_RECONCILE_UNTIL: dict[int, float] = {}
_AUTO_CHASED_ORDERS: dict[str, float] = {}
_LIVE_EXIT_FAIL_LOG: dict[int, float] = {}
_BLOCKED_FEED_LOG_TS: dict[tuple[int, str], float] = {}


def _mode_execution_list(strategy_mode: str, *, force_paper: bool = False) -> list[str]:
    if force_paper:
        return ["PAPER"]
    m = str(strategy_mode or "PAUSED").upper()
    if m == "LIVE_PAPER":
        return ["LIVE", "PAPER"]
    if m == "LIVE":
        return ["LIVE"]
    if m == "PAPER":
        return ["PAPER"]
    return []


def _mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 6:
        return "*" * len(val)
    return val[:3] + "•" * (len(val) - 6) + val[-3:]


def _get_token_candidates(headers, qs: dict | None = None) -> list[str]:
    candidates: list[str] = []
    auth = headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        tok = auth[7:].strip()
        if tok:
            candidates.append(tok)
    if qs and qs.get("token"):
        tok = str(qs["token"][0]).strip()
        if tok and tok not in candidates:
            candidates.append(tok)
    cookie_hdr = headers.get("Cookie", "")
    if cookie_hdr:
        for part in cookie_hdr.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "gammadesk_session" and v:
                tok = v.strip()
                if tok and tok not in candidates:
                    candidates.append(tok)
    return candidates


def _get_bearer_token(headers, qs: dict | None = None) -> str:
    cands = _get_token_candidates(headers, qs=qs)
    return cands[0] if cands else ""


def _resolve_user_from_headers(headers, qs: dict | None = None) -> dict | None:
    for tok in _get_token_candidates(headers, qs=qs):
        user = db.get_user_by_token(tok)
        if user:
            return user
    return None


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
    b_row = db.decrypt_broker_row(b_row)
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
                    db.encrypt_secret(jwt_tok),
                    db.encrypt_secret(feed_tok),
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


def _get_verified_today_brokers(conn, user_id: int, now_dt: datetime | None = None) -> list:
    rows = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? ORDER BY is_primary DESC, id ASC",
        (user_id,),
    ).fetchall()
    return [
        r
        for r in rows
        if r["status"] == "CONNECTED"
        and bool(r["access_token"])
        and not is_broker_session_stale(str(r["last_verified_at"] or ""), now_dt=now_dt)
    ]


def _get_user_security_status(conn, user_id: int, now_dt: datetime | None = None, session_expires_at: str = "") -> dict:
    verified = _get_verified_today_brokers(conn, user_id, now_dt=now_dt)
    primary = verified[0] if verified else None
    return {
        "daily_login_verified": True,
        "session_expires_at": session_expires_at,
        "broker_2fa_verified": bool(primary),
        "verified_broker": str(primary["display_name"]) if primary else "",
        "verified_broker_code": str(primary["broker_code"]) if primary else "",
        "verified_at": str(primary["last_verified_at"]) if primary else "",
    }


def _ensure_daily_broker_sessions(
    conn,
    user_id: int,
    *,
    force_refresh: bool = False,
    now_dt: datetime | None = None,
) -> dict:
    """
    Validates that CONNECTED broker sessions belong to today's trading day (after 06:00 IST reset).
    For step-up security, all brokers reset to EXPIRED after 06:00 IST and require fresh manual
    2-step verification on Brokers & Live API each trading day (no unattended background auto-login).
    """
    rows = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? ORDER BY is_primary DESC, id ASC",
        (user_id,),
    ).fetchall()
    refreshed: list[str] = []
    expired: list[str] = []
    valid: list[str] = []
    changed = False

    for raw_r in rows:
        r = db.decrypt_broker_row(raw_r) or dict(raw_r)
        code = r["broker_code"]
        status = str(r["status"] or "DISCONNECTED")
        stale = is_broker_session_stale(str(r["last_verified_at"] or ""), now_dt=now_dt)

        if status == "CONNECTED" and stale:
            ts = db.now_ist_iso()
            msg = "Daily Authenticator OTP required (06:00 IST reset) · Saved credentials ready; enter today's OTP in Brokers & Live API"
            conn.execute(
                """
                UPDATE broker_connections
                SET status = 'EXPIRED', access_token = '', feed_token = '', totp_secret = '',
                    last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (msg, ts, r["id"]),
            )
            if code == "angelone":
                live_feed.live_stream.clear_angelone_ws()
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
                            """
                            UPDATE broker_connections
                            SET status = 'EXPIRED', access_token = '', feed_token = '', password_pin = '', totp_secret = '',
                                last_error = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (f"Daily 2-step verification required: {err_s}", ts, r["id"]),
                        )
                        if code == "angelone":
                            live_feed.live_stream.clear_angelone_ws()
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


def _pos_side(row) -> str:
    try:
        val = row["side"] if (isinstance(row, dict) or "side" in row.keys()) else "BUY"
    except Exception:
        val = "BUY"
    return "SELL" if str(val or "BUY").upper() == "SELL" else "BUY"


def signed_leg_pnl(side: str, entry_price: float, current_price: float, qty: int) -> float:
    if str(side or "BUY").upper() == "SELL":
        return round((float(entry_price) - float(current_price)) * int(qty), 2)
    return round((float(current_price) - float(entry_price)) * int(qty), 2)


def signed_leg_charges(side: str, entry_price: float, exit_price: float, qty: int) -> float:
    if str(side or "BUY").upper() == "SELL":
        return market_data.calculate_charges(float(exit_price), float(entry_price), int(qty))["total"]
    return market_data.calculate_charges(float(entry_price), float(exit_price), int(qty))["total"]


def signed_leg_charges_breakdown(side: str, entry_price: float, exit_price: float, qty: int) -> dict:
    if str(side or "BUY").upper() == "SELL":
        return market_data.calculate_charges(float(exit_price), float(entry_price), int(qty))
    return market_data.calculate_charges(float(entry_price), float(exit_price), int(qty))


def signed_open_net_pnl(side: str, entry_price: float, ltp: float, qty: int) -> tuple[float, float, dict]:
    """
    Computes unrealized MTM for an OPEN position AFTER deducting estimated round-trip
    statutory charges (Brokerage, STT, Exchange Txn, SEBI, Stamp Duty, 18% GST).
    Returns (net_pnl, gross_pnl, charges_breakdown).
    """
    gross = signed_leg_pnl(side, entry_price, ltp, qty)
    if int(qty) <= 0 or float(entry_price) <= 0 or float(ltp) <= 0:
        empty_bd = {"brokerage": 0.0, "stt": 0.0, "exchange_txn": 0.0, "sebi": 0.0, "stamp": 0.0, "gst": 0.0, "total": 0.0}
        return gross, gross, empty_bd
    bd = signed_leg_charges_breakdown(side, entry_price, ltp, qty)
    return round(gross - bd["total"], 2), gross, bd


def _group_positions_for_stats(pos_list: list[dict]) -> list[dict]:
    """
    Collapses multi-leg hedged spread_group positions (e.g., 4-leg Iron Condor) into
    logical trade entries for accurate win/loss, trade count, and equity curve stats.
    """
    singles: list[dict] = []
    groups: dict[str, list[dict]] = {}
    for p in pos_list:
        sg = str(p.get("spread_group") or "").strip()
        if sg:
            sg_mode = str(p.get("mode") or "PAPER").upper()
            groups.setdefault(f"{sg}::{sg_mode}", []).append(p)
        else:
            singles.append(p)

    out: list[dict] = []
    for p in singles:
        side = _pos_side(p)
        qty = int(p.get("qty") or 0)
        entry_p = float(p.get("entry_price") or 0.0)
        ltp_p = float(p.get("ltp") or 0.0)
        exit_p = float(p.get("exit_price") or 0.0)
        status = str(p.get("status") or "CLOSED").upper()
        if status == "OPEN":
            mtm, gross, open_bd = signed_open_net_pnl(side, entry_p, ltp_p, qty)
            chg = open_bd["total"]
        else:
            mtm = float(p.get("realized_pnl") or 0.0)
            gross = signed_leg_pnl(side, entry_p, exit_p, qty)
            chg = float(p.get("charges") or 0.0)
            if chg <= 0 and exit_p > 0 and qty > 0:
                chg = signed_leg_charges(side, entry_p, exit_p, qty)
        out.append({**p, "side": side, "mtm": mtm, "gross": gross, "charges": round(chg, 2), "leg_count": 1})

    for sg, legs in groups.items():
        legs_sorted = sorted(legs, key=lambda r: int(r.get("id") or 0))
        first = legs_sorted[0]
        any_open = any(str(l.get("status") or "").upper() == "OPEN" for l in legs_sorted)
        status = "OPEN" if any_open else "CLOSED"
        total_mtm = 0.0
        total_gross = 0.0
        total_chg = 0.0
        for l in legs_sorted:
            l_side = _pos_side(l)
            l_qty = int(l.get("qty") or 0)
            l_entry = float(l.get("entry_price") or 0.0)
            l_ltp = float(l.get("ltp") or 0.0)
            l_exit = float(l.get("exit_price") or 0.0)
            l_st = str(l.get("status") or "CLOSED").upper()
            if l_st == "OPEN":
                l_mtm, l_gross, l_bd = signed_open_net_pnl(l_side, l_entry, l_ltp, l_qty)
                l_chg = l_bd["total"]
            else:
                l_mtm = float(l.get("realized_pnl") or 0.0)
                l_gross = signed_leg_pnl(l_side, l_entry, l_exit, l_qty)
                l_chg = float(l.get("charges") or 0.0)
                if l_chg <= 0 and l_exit > 0 and l_qty > 0:
                    l_chg = signed_leg_charges(l_side, l_entry, l_exit, l_qty)
            total_mtm += l_mtm
            total_gross += l_gross
            total_chg += l_chg
        reasons = [str(l.get("exit_reason") or "").upper() for l in legs_sorted if l.get("exit_reason")]
        out.append(
            {
                **first,
                "id": int(first.get("id") or 0),
                "status": status,
                "realized_pnl": round(total_mtm, 2) if status == "CLOSED" else 0.0,
                "mtm": round(total_mtm, 2),
                "gross": round(total_gross, 2),
                "charges": round(total_chg, 2),
                "exit_reason": reasons[0] if reasons else ("OPEN" if status == "OPEN" else "CLOSED"),
                "leg_count": len(legs_sorted),
            }
        )
    out.sort(key=lambda r: int(r.get("id") or 0))
    return out


def _log_live_exit_failure(conn, user_id: int, pos, message: str) -> None:
    pos_id = int(pos["id"]) if pos and "id" in pos.keys() else 0
    now_ts = time.time()
    if (now_ts - _LIVE_EXIT_FAIL_LOG.get(pos_id, 0.0)) >= 15.0:
        _LIVE_EXIT_FAIL_LOG[pos_id] = now_ts
        db.add_log(conn, user_id, "ERROR", pos["strategy_slug"], message)


def _close_live_broker_position(conn, user_id: int, pos, exit_p: float, reason: str) -> str:
    """
    Sends a real closing aggressive limit order to the connected broker for a LIVE position
    (SELL to close a BUY leg; BUY to close a SELL leg).
    """
    broker_code = str(pos["broker_code"] or "angelone").lower()
    if broker_code == "paper":
        return ""
    b_row = db.decrypt_broker_row(
        conn.execute(
            "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
            (user_id, broker_code),
        ).fetchone()
    )
    if not b_row or b_row["status"] != "CONNECTED" or not b_row["access_token"]:
        _log_live_exit_failure(
            conn,
            user_id,
            pos,
            f"Live exit skipped ({pos['contract_symbol']}): broker '{broker_code}' is not connected. Re-login to square off!",
        )
        return ""

    idx = str(pos["index_symbol"] or "NIFTY").upper()
    exchange = market_data.INDEX_CONFIG.get(idx, market_data.INDEX_CONFIG["NIFTY"])["exchange"]
    resolved = brokers.instrument_master.resolve_option_contract(idx, int(pos["strike"]), str(pos["option_type"]))
    tradingsymbol = resolved["tradingsymbol"]
    symbol_token = resolved["symbol_token"]
    qty = int(pos["qty"])
    pos_side = _pos_side(pos)
    exit_side = "BUY" if pos_side == "SELL" else "SELL"
    buf = _live_aggressive_buffer(float(exit_p))
    limit_exit = _round_tick_05(float(exit_p) + buf if exit_side == "BUY" else max(0.05, float(exit_p) - buf))

    try:
        if broker_code == "zerodha":
            client = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"])
            res = client.place_order(exchange, tradingsymbol, exit_side, qty, "LIMIT", limit_exit)
        elif broker_code == "dhan":
            if not symbol_token:
                _log_live_exit_failure(conn, user_id, pos, f"Live exit failed ({tradingsymbol}): missing Dhan securityId")
                return ""
            client = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"])
            res = client.place_order("NSE_FNO" if exchange == "NFO" else "BSE_FNO", symbol_token, exit_side, qty, "LIMIT", limit_exit)
        else:
            if not symbol_token:
                _log_live_exit_failure(conn, user_id, pos, f"Live exit failed ({tradingsymbol}): missing Angel One symboltoken")
                return ""
            try:
                client = brokers.AngelOneClient(b_row["api_key"], b_row["access_token"])
                res = client.place_order(exchange, tradingsymbol, symbol_token, exit_side, qty, "LIMIT", limit_exit)
            except Exception as first_exc:
                new_jwt = _refresh_angelone_session_if_possible(conn, user_id, b_row)
                if not new_jwt:
                    raise first_exc
                client = brokers.AngelOneClient(b_row["api_key"], new_jwt)
                res = client.place_order(exchange, tradingsymbol, symbol_token, exit_side, qty, "LIMIT", limit_exit)

        exit_oid = str(res.get("order_id") or "").strip()
        if not exit_oid:
            _log_live_exit_failure(conn, user_id, pos, f"Live exit failed ({tradingsymbol}): broker returned empty order_id")
            return ""
        _LIVE_FAST_RECONCILE_UNTIL[user_id] = time.time() + 15.0
        conn.execute(
            """
            INSERT INTO orders (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, trigger_price, target_price, sl_price, status, broker_order_id, created_at)
            VALUES (?, ?, ?, 'LIVE', ?, ?, ?, ?, ?, 'LIMIT', ?, ?, 0.0, 0.0, 0.0, 'COMPLETE', ?, ?)
            """,
            (user_id, pos["strategy_slug"], broker_code, pos["contract_symbol"], idx, int(pos["strike"]), pos["option_type"], exit_side, qty, limit_exit, exit_oid, db.now_ist_iso()),
        )
        db.add_log(
            conn,
            user_id,
            "ORDER",
            pos["strategy_slug"],
            f"[{broker_code.upper()}] LIVE EXIT ({reason}) {exit_side} {qty} {tradingsymbol} @ {limit_exit:.2f} · #{exit_oid}",
        )
        return exit_oid
    except Exception as exc:
        _log_live_exit_failure(conn, user_id, pos, f"Live exit order warning ({tradingsymbol}): {exc}")
        return ""


def _mark_to_market_paper_positions(conn, user_id: int, *, only_mode: str | None = None) -> None:
    """
    Updates LTP of all OPEN positions (PAPER & LIVE) using zero-lag live WebSocket quotes
    or instant Black-Scholes from live spot + India VIX. Auto-triggers TARGET, SL,
    Renko Red Close, 15:10 Force Exit, or ₹1,000 Daily Loss Cap.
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
    today_str = db.now_ist().strftime("%Y-%m-%d")
    market_open, _ = market_data.is_indian_market_open()
    snap = live_feed.live_stream.get_snapshot()

    spread_groups: dict[str, list] = {}
    single_rows: list = []
    for row in open_rows:
        sg = str(row["spread_group"] or "").strip() if "spread_group" in row.keys() else ""
        if sg:
            spread_groups.setdefault(f"{sg}::{row['mode']}", []).append(row)
        else:
            single_rows.append(row)

    # 1. Process multi-leg Iron Condor spread groups atomically per mode (LIVE vs PAPER)
    for sg_key, legs in spread_groups.items():
        first = legs[0]
        idx = first["index_symbol"]
        slug = first["strategy_slug"]
        strat_row = conn.execute(
            "SELECT force_exit_time, max_daily_loss, target_pts FROM strategies WHERE user_id = ? AND slug = ?",
            (user_id, slug),
        ).fetchone()
        force_exit_time = strat_row["force_exit_time"] if strat_row and strat_row["force_exit_time"] else "15:10"
        max_daily_loss = float(strat_row["max_daily_loss"]) if strat_row and strat_row["max_daily_loss"] else 5000.0

        leg_ltps: dict[int, float] = {}
        group_unrealized = 0.0
        cur_debit = 0.0
        short_ce = 0
        short_pe = 0
        target_debit = float(first["target_price"] or 0.0)

        for r in legs:
            resolved = brokers.instrument_master.resolve_option_contract(idx, int(r["strike"]), r["option_type"])
            if resolved.get("symbol_token"):
                live_feed.live_stream.subscribe_option(resolved["exchange"], resolved["symbol_token"])
            ltp_v, _ = live_feed.live_stream.get_option_ltp(
                idx,
                float(r["strike"]),
                r["option_type"],
                symbol_token=resolved.get("symbol_token", ""),
                exchange=resolved.get("exchange", "NFO"),
            )
            leg_ltps[r["id"]] = ltp_v
            side_v = _pos_side(r)
            group_unrealized += signed_leg_pnl(side_v, float(r["entry_price"]), ltp_v, int(r["qty"]))
            if side_v == "SELL":
                cur_debit += ltp_v
                if r["option_type"] == "CE":
                    short_ce = int(r["strike"])
                elif r["option_type"] == "PE":
                    short_pe = int(r["strike"])
            else:
                cur_debit -= ltp_v
        cur_debit = round(max(0.05, cur_debit), 2)

        realized_row = conn.execute(
            "SELECT COALESCE(SUM(realized_pnl), 0.0) AS r_pnl FROM positions WHERE user_id = ? AND strategy_slug = ? AND mode = ? AND session_date = ? AND status = 'CLOSED'",
            (user_id, slug, first["mode"], today_str),
        ).fetchone()
        realized_today = float(realized_row["r_pnl"]) if realized_row else 0.0
        spot_now = float(snap["tickers"].get(idx, {}).get("price") or 0.0)
        exp_dt, _ = market_data.next_weekly_expiry(idx)
        is_expiry_day = today_str >= exp_dt.strftime("%Y-%m-%d")

        hit_reason = ""
        if (realized_today + group_unrealized) <= -abs(max_daily_loss):
            hit_reason = "MAX_LOSS_CAP"
        elif spot_now > 0 and ((short_ce > 0 and spot_now >= short_ce) or (short_pe > 0 and spot_now <= short_pe)):
            hit_reason = "SL"
        elif target_debit > 0 and cur_debit <= target_debit:
            hit_reason = "TARGET"
        elif market_open and is_expiry_day and now_time_str >= force_exit_time:
            hit_reason = "TIME_1510"

        if hit_reason:
            total_net = 0.0
            closed_legs = 0
            # Close SELL legs before BUY protective wings in LIVE mode so broker margin does not spike
            for r in sorted(legs, key=lambda x: 0 if _pos_side(x) == "SELL" else 1):
                ex_p = leg_ltps[r["id"]]
                r_side = _pos_side(r)
                r_entry = float(r["entry_price"])
                r_qty = int(r["qty"])
                if r["mode"] == "LIVE":
                    exit_oid = _close_live_broker_position(conn, user_id, r, ex_p, hit_reason)
                    if not exit_oid:
                        conn.execute("UPDATE positions SET ltp = ? WHERE id = ?", (ex_p, r["id"]))
                        continue
                chg = signed_leg_charges(r_side, r_entry, ex_p, r_qty)
                gross = signed_leg_pnl(r_side, r_entry, ex_p, r_qty)
                net = round(gross - chg, 2)
                total_net = round(total_net + net, 2)
                closed_legs += 1
                conn.execute(
                    """
                    UPDATE positions
                    SET ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = ?, realized_pnl = ?, charges = ?
                    WHERE id = ?
                    """,
                    (ex_p, ex_p, now_time_str, hit_reason, net, chg, r["id"]),
                )
                if r["mode"] == "PAPER":
                    cap_delta = round((ex_p * r_qty if r_side == "BUY" else -ex_p * r_qty) - chg, 2)
                    conn.execute(
                        "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                        (cap_delta, user_id),
                    )
            if closed_legs > 0:
                db.add_log(
                    conn,
                    user_id,
                    "WARN" if hit_reason in ("MAX_LOSS_CAP", "SL") else "EXIT",
                    slug,
                    f"Iron Condor [{first['mode']}] {hit_reason} exit @ spread ₹{cur_debit:.2f} (PE {short_pe} / CE {short_ce}) · Net {'+' if total_net >= 0 else ''}₹{total_net:,.2f}",
                )
        else:
            for r in legs:
                conn.execute("UPDATE positions SET ltp = ? WHERE id = ?", (leg_ltps[r["id"]], r["id"]))

    for row in single_rows:
        idx = row["index_symbol"]
        resolved = brokers.instrument_master.resolve_option_contract(idx, int(row["strike"]), row["option_type"])
        if resolved.get("symbol_token"):
            live_feed.live_stream.subscribe_option(resolved["exchange"], resolved["symbol_token"])
        live_ltp, ltp_src = live_feed.live_stream.get_option_ltp(
            idx,
            float(row["strike"]),
            row["option_type"],
            symbol_token=resolved.get("symbol_token", ""),
            exchange=resolved.get("exchange", "NFO"),
        )

        strat_row = conn.execute(
            "SELECT force_exit_time, max_daily_loss, timeframe, target_pts, trail_trigger_pts, trail_dist_pts, code_text FROM strategies WHERE user_id = ? AND slug = ?",
            (user_id, row["strategy_slug"]),
        ).fetchone()
        force_exit_time = strat_row["force_exit_time"] if strat_row and strat_row["force_exit_time"] else "15:10"
        max_daily_loss = float(strat_row["max_daily_loss"]) if strat_row and strat_row["max_daily_loss"] else 1000.0
        st_target_pts = float(strat_row["target_pts"]) if strat_row and strat_row["target_pts"] is not None else 0.0
        st_trail_trigger = float(strat_row["trail_trigger_pts"]) if strat_row and "trail_trigger_pts" in strat_row.keys() and strat_row["trail_trigger_pts"] is not None else None
        st_trail_dist = float(strat_row["trail_dist_pts"]) if strat_row and "trail_dist_pts" in strat_row.keys() and strat_row["trail_dist_pts"] is not None else None
        st_code_text = str(strat_row["code_text"] or "") if strat_row and "code_text" in strat_row.keys() else ""

        realized_row = conn.execute(
            "SELECT COALESCE(SUM(realized_pnl), 0.0) AS r_pnl FROM positions WHERE user_id = ? AND strategy_slug = ? AND mode = ? AND session_date = ? AND status = 'CLOSED'",
            (user_id, row["strategy_slug"], row["mode"], today_str),
        ).fetchone()
        realized_today = float(realized_row["r_pnl"]) if realized_row else 0.0
        entry_p = float(row["entry_price"])
        row_side = _pos_side(row)
        unrealized_now = signed_leg_pnl(row_side, entry_p, live_ltp, int(row["qty"]))

        target_p = float(row["target_price"])
        sl_p = float(row["sl_price"])
        prev_peak = float(row["peak_ltp"]) if "peak_ltp" in row.keys() and row["peak_ltp"] else 0.0
        new_peak = round(max(prev_peak, entry_p, live_ltp), 2)
        hit_reason = ""
        exit_p = live_ltp

        if row["strategy_slug"] != "manual" and (realized_today + unrealized_now) <= -abs(max_daily_loss):
            hit_reason = "MAX_LOSS_CAP"
            exit_p = live_ltp
        elif row["strategy_slug"] in market_data.RENKO_BUILTIN_SLUGS:
            try:
                mtm_tf = str((strat_row["timeframe"] if strat_row and strat_row["timeframe"] else None) or ("15m" if row["strategy_slug"].endswith("_15m") else "5m"))
                mtm_bar_mins = 15 if mtm_tf == "15m" else (60 if mtm_tf == "1h" else (3 if mtm_tf == "3m" else 5))
                opt_ch = market_data.get_option_ohlc_candles(idx, int(row["strike"]), row["option_type"], interval=mtm_tf, range_str="1d", user_id=user_id)
                is_bs_while_live = bool(
                    market_open
                    and (bool(opt_ch.get("synthetic_bs")) or opt_ch.get("data_source") in ("angelone_spot_bs", "yahoo_bs"))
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
                        hit_reason = "TARGET" if live_ltp > entry_p else "SL"
                        exit_p = live_ltp
            except Exception:
                pass
            if not hit_reason and market_open and now_time_str >= force_exit_time:
                hit_reason = "TIME_1510"
                exit_p = live_ltp
        elif row["mode"] == "LIVE" and ltp_src == "live_bs_tick":
            # Never trigger LIVE broker exits from a synthetic BS tick
            pass
        elif row_side == "BUY" and target_p > 0 and live_ltp >= target_p:
            hit_reason = "TARGET"
            exit_p = target_p
        elif row_side == "BUY" and sl_p > 0 and live_ltp <= sl_p:
            hit_reason = "TRAIL_SL" if sl_p >= entry_p else "SL"
            exit_p = sl_p
        elif market_open and now_time_str >= force_exit_time and row["strategy_slug"] != "manual":
            hit_reason = "TIME_1510"
            exit_p = live_ltp

        if hit_reason:
            if row["mode"] == "LIVE":
                exit_oid = _close_live_broker_position(conn, user_id, row, exit_p, hit_reason)
                if not exit_oid:
                    conn.execute("UPDATE positions SET ltp = ?, peak_ltp = ? WHERE id = ?", (live_ltp, new_peak, row["id"]))
                    continue
            chg = signed_leg_charges(row_side, entry_p, exit_p, int(row["qty"]))
            gross = signed_leg_pnl(row_side, entry_p, exit_p, int(row["qty"]))
            net = round(gross - chg, 2)
            conn.execute(
                """
                UPDATE positions
                SET ltp = ?, peak_ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = ?, realized_pnl = ?, charges = ?
                WHERE id = ?
                """,
                (exit_p, new_peak, exit_p, now_time_str, hit_reason, net, chg, row["id"]),
            )
            if row["mode"] == "PAPER":
                cap_delta = round((exit_p * int(row["qty"]) if row_side == "BUY" else -exit_p * int(row["qty"])) - chg, 2)
                conn.execute(
                    "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                    (cap_delta, user_id),
                )
            label_map = {
                "TARGET": "Target",
                "SL": "Stop-loss",
                "TRAIL_SL": "Trailing stop-loss",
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
            eff_tgt_pts = (target_p - entry_p) if target_p > entry_p else st_target_pts
            custom_trail_mode = "option_pdh_pdl_pullback" if "option_pdh_pdl_pullback" in st_code_text else None
            pb_r_mult = market_data.playbook_r_multiple(custom_trail_mode or row["strategy_slug"])
            is_pb_or_custom_trail = row["strategy_slug"] in market_data.PLAYBOOK_5M_SLUGS or custom_trail_mode is not None
            eff_risk_pts = round((target_p - entry_p) / pb_r_mult, 2) if (is_pb_or_custom_trail and target_p > entry_p) else 0.0
            trailed_sl = market_data.compute_trailing_sl(
                row["strategy_slug"],
                entry_p,
                sl_p,
                new_peak,
                target_pts=eff_tgt_pts,
                index_symbol=idx,
                risk_pts=eff_risk_pts,
                trail_mode=custom_trail_mode,
                trail_trigger_pts=st_trail_trigger,
                trail_dist_pts=st_trail_dist,
            )
            if trailed_sl > sl_p:
                conn.execute(
                    "UPDATE positions SET ltp = ?, peak_ltp = ?, sl_price = ? WHERE id = ?",
                    (live_ltp, new_peak, trailed_sl, row["id"]),
                )
                if sl_p < entry_p <= trailed_sl or (trailed_sl - sl_p) >= 1.0:
                    db.add_log(
                        conn,
                        user_id,
                        "INFO",
                        row["strategy_slug"],
                        f"[TRAIL-SL] Raised SL for {row['contract_symbol']} from {sl_p:.2f} -> {trailed_sl:.2f} (Peak {new_peak:.2f})",
                    )
            else:
                conn.execute("UPDATE positions SET ltp = ?, peak_ltp = ? WHERE id = ?", (live_ltp, new_peak, row["id"]))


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

    for raw_r in rows:
        r = db.decrypt_broker_row(raw_r) or dict(raw_r)
        item = {
            "broker_code": r["broker_code"],
            "display_name": r["display_name"],
            "status": r["status"],
            "client_id": r["client_id"],
            "api_key_masked": _mask_secret(r["api_key"]),
            "has_api_key": bool(r["api_key"]),
            "has_api_secret": bool(r["api_secret"]),
            "has_pin": bool(r["password_pin"]),
            "has_access_token": bool(r["access_token"]),
            "can_auto_daily_login": False,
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
                    ts = db.now_ist_iso()
                    exp_msg = f"Daily 2-step verification required ({err_str})"
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'EXPIRED', access_token = '', feed_token = '', password_pin = '', totp_secret = '',
                            last_error = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (exp_msg, ts, r["id"]),
                    )
                    if r["broker_code"] == "angelone":
                        live_feed.live_stream.clear_angelone_ws()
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
        "security_status": _get_user_security_status(conn, user_id),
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
    strategy_slug = str(body.get("strategy_slug", "manual"))
    allow_hedged_sell = bool(body.get("allow_hedged_sell")) or (strategy_slug in market_data.IRON_CONDOR_SLUGS)
    if side == "SELL" and not allow_hedged_sell:
        raise ValueError("Short option selling is disabled on this option-buying desk. Use BUY to open, or click Close on an active position.")

    order_type = str(body.get("order_type", "MARKET")).upper()
    if order_type not in ("MARKET", "LIMIT", "SL-M"):
        raise ValueError("Order type must be MARKET, LIMIT, or SL-M")

    lots = int(body.get("lots", 1))
    if lots <= 0 or lots > 100:
        raise ValueError("Lots must be between 1 and 100")

    lot_size = market_data.INDEX_CONFIG[index_symbol]["lot_size"]
    qty = lots * lot_size
    broker_code = str(body.get("broker_code", "paper" if mode == "PAPER" else "angelone")).lower()
    spread_group = str(body.get("spread_group") or "")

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

    b_row = None
    exchange = market_data.INDEX_CONFIG[index_symbol]["exchange"]
    tradingsymbol = str(body.get("broker_symbol") or resolved_contract["tradingsymbol"] or contract_symbol.replace(" ", ""))
    if mode == "LIVE":
        b_row = db.decrypt_broker_row(
            conn.execute(
                "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
                (user_id, broker_code),
            ).fetchone()
        )
        if not b_row or b_row["status"] != "CONNECTED" or not b_row["access_token"]:
            raise RuntimeError(f"Broker '{broker_code}' is not connected. Connect live API credentials in Brokers & API first.")

        if float(body.get("price") or 0.0) <= 0 and ltp_source not in ("angelone_ws", "angelone_rest"):
            try:
                if broker_code == "zerodha":
                    q_res = brokers.ZerodhaKiteClient(b_row["api_key"], b_row["access_token"]).get_ltp([f"{exchange}:{tradingsymbol}"])
                    q_ltp = float(((q_res.get("data") or {}).get(f"{exchange}:{tradingsymbol}") or {}).get("last_price") or 0.0)
                    if q_ltp > 0:
                        live_opt = q_ltp
                        ltp_source = "zerodha_rest"
                elif broker_code == "dhan":
                    sec_id_q = str(body.get("security_id") or resolved_contract.get("symbol_token") or "")
                    if sec_id_q.isdigit():
                        seg_q = "NSE_FNO" if exchange == "NFO" else "BSE_FNO"
                        q_res = brokers.DhanHQClient(b_row["client_id"], b_row["access_token"]).get_ltp(seg_q, [int(sec_id_q)])
                        q_ltp = float((((q_res.get("data") or {}).get(seg_q) or {}).get(sec_id_q) or {}).get("last_price") or 0.0)
                        if q_ltp > 0:
                            live_opt = q_ltp
                            ltp_source = "dhan_rest"
                elif broker_code == "angelone" and resolved_contract.get("symbol_token"):
                    ao_q = brokers.AngelOneClient(b_row["api_key"], b_row["access_token"]).get_market_quote(
                        {exchange: [str(resolved_contract["symbol_token"])]},
                        mode="LTP",
                    )
                    ao_hit = (ao_q.get("quotes") or {}).get(f"{exchange}:{resolved_contract['symbol_token']}")
                    ao_ltp = float((ao_hit or {}).get("ltp") or 0.0)
                    if ao_ltp > 0:
                        live_opt = ao_ltp
                        ltp_source = "angelone_rest"
            except Exception:
                pass
        if float(body.get("price") or 0.0) <= 0 and ltp_source == "live_bs_tick":
            raise RuntimeError(
                f"Live option LTP unavailable for {contract_symbol} from {broker_code} — aborted synthetic Black-Scholes pricing."
            )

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

    if order_type == "LIMIT" and side == "BUY" and exec_price >= live_opt and live_opt > 0:
        fill_price = round(min(exec_price, live_opt), 2)
    elif order_type == "LIMIT" and side == "SELL" and exec_price <= live_opt and live_opt > 0:
        fill_price = round(max(exec_price, live_opt), 2)
    else:
        fill_price = round(exec_price, 2)
    target_pts = body.get("target_pts")
    sl_pts = body.get("sl_pts")
    is_playbook_5m = strategy_slug in market_data.PLAYBOOK_5M_SLUGS
    has_sig_targets = float(body.get("target_price") or 0.0) > 0 and float(body.get("sl_price") or 0.0) > 0
    is_renko_dynamic = strategy_slug in market_data.RENKO_BUILTIN_SLUGS or (
        (not is_playbook_5m)
        and (not has_sig_targets)
        and target_pts is not None
        and float(target_pts) <= 0
        and sl_pts is not None
        and float(sl_pts) <= 0
    )
    if is_renko_dynamic:
        default_tgt = 0.0
        default_sl = 0.0
    elif is_playbook_5m:
        raw_pb_sl = float(body.get("sl_price") or 0.0)
        pb_tgt, pb_sl, _ = market_data.resolve_playbook_risk_targets(
            fill_price,
            raw_pb_sl if raw_pb_sl > 0 else round(max(0.05, fill_price * 0.90), 2),
            atr14=10.0,
            target_pts=float(target_pts or 0.0),
            sl_pts=float(sl_pts or 0.0),
            r_multiple=market_data.playbook_r_multiple(strategy_slug),
            max_risk_cap=market_data.playbook_risk_cap(strategy_slug, fill_price, 10.0),
        )
        default_tgt = pb_tgt
        default_sl = pb_sl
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
    if str(body.get("sl_mode") or "") == "CANDLE_LOW_OR_PTS" and body.get("sl_candle_low") is not None:
        sl_cap = float(sl_pts) if (sl_pts is not None and float(sl_pts) > 0) else 10.0
        sl_price, _ = market_data.resolve_orb30_sl_price(fill_price, float(body["sl_candle_low"]), sl_cap)
    else:
        sl_price = float(body.get("sl_price") or default_sl)

    ts_iso = db.now_ist_iso()
    today_date = db.now_ist().strftime("%Y-%m-%d")
    time_hm = db.now_ist().strftime("%H:%M")

    if mode == "LIVE":
        assert b_row is not None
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

        broker_order_id = str(res.get("order_id") or "").strip()
        if not broker_order_id:
            raise RuntimeError(f"Broker '{broker_code}' returned an empty order ID.")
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
            INSERT INTO positions (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, spread_group, qty, entry_price, target_price, sl_price, peak_ltp, ltp, entry_time, status, session_date, created_at)
            VALUES (?, ?, ?, 'LIVE', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
            """,
            (user_id, strategy_slug, broker_code, contract_symbol, index_symbol, strike, option_type, side, spread_group, qty, fill_price, target_price, sl_price, fill_price, live_opt, time_hm, today_date, ts_iso),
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
    cap_delta = -required_margin if side == "BUY" else required_margin
    conn.execute("UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?", (cap_delta, user_id))

    conn.execute(
        """
        INSERT INTO orders (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, trigger_price, target_price, sl_price, status, broker_order_id, created_at)
        VALUES (?, ?, 'paper', 'PAPER', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETE', ?, ?)
        """,
        (user_id, strategy_slug, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, exec_price, trigger_price, target_price, sl_price, paper_order_id, ts_iso),
    )
    conn.execute(
        """
        INSERT INTO positions (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, spread_group, qty, entry_price, target_price, sl_price, peak_ltp, ltp, entry_time, status, session_date, created_at)
        VALUES (?, ?, 'paper', 'PAPER', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
        """,
        (user_id, strategy_slug, contract_symbol, index_symbol, strike, option_type, side, spread_group, qty, fill_price, target_price, sl_price, fill_price, live_opt, time_hm, today_date, ts_iso),
    )
    db.add_log(
        conn,
        user_id,
        "ORDER",
        strategy_slug,
        f"[PAPER] {side} {qty} {contract_symbol} @ {fill_price:.2f} · {order_type} (Limit {exec_price:.2f}) · #{paper_order_id} · SL {sl_price:.2f} · TGT {target_price:.2f}",
    )
    return {"status": "COMPLETE", "broker_order_id": paper_order_id, "price": fill_price, "limit_price": exec_price, "order_type": order_type, "trigger_price": trigger_price, "qty": qty, "contract_symbol": contract_symbol}


def _place_iron_condor_order_group(
    conn,
    user_id: int,
    st,
    scan_res: dict,
    live_broker: str,
    *,
    exec_mode: str | None = None,
    enforce_market_hours: bool = False,
) -> dict:
    """
    Executes a 4-leg defined-risk Iron Condor (BUY 5Δ protective wings FIRST for margin hedge,
    then SELL 15Δ short CE & PE), linked cleanly by spread_group.
    """
    condor = scan_res.get("condor") or {}
    legs = list(condor.get("legs") or [])
    if len(legs) != 4:
        raise ValueError("Invalid 4-leg Iron Condor strike setup")

    idx = st["index_symbol"]
    mode = str(exec_mode or st["mode"]).upper()
    if mode not in ("LIVE", "PAPER"):
        mode = "PAPER"
    broker_code = "paper" if mode == "PAPER" else live_broker
    lots = int(st["lots"] or 2)
    qty = lots * market_data.INDEX_CONFIG[idx]["lot_size"]
    tp_pct = min(90.0, max(15.0, float(st["target_pts"] or 45.0)))
    spread_group = f"ic_{int(db.now_ist().timestamp() * 1000)}_{mode.lower()}"

    # Resolve live LTPs for each leg before computing target debit
    live_legs = []
    sell_sum = 0.0
    buy_sum = 0.0
    for leg in legs:
        resolved = brokers.instrument_master.resolve_option_contract(idx, int(leg["strike"]), leg["option_type"])
        ltp_v, _ = live_feed.live_stream.get_option_ltp(
            idx,
            float(leg["strike"]),
            leg["option_type"],
            symbol_token=resolved.get("symbol_token", ""),
            exchange=resolved.get("exchange", "NFO"),
        )
        px = ltp_v if ltp_v > 0 else float(leg["ltp"])
        live_legs.append({**leg, "live_ltp": px})
        if leg["side"] == "SELL":
            sell_sum += px
        else:
            buy_sum += px

    net_credit = round(max(0.5, sell_sum - buy_sum), 2)
    target_debit = round(max(0.25, net_credit * (1.0 - tp_pct / 100.0)), 2)

    if mode == "PAPER":
        user_row = conn.execute("SELECT paper_capital FROM users WHERE id = ?", (user_id,)).fetchone()
        max_wing = max(
            int(condor.get("wing_width_ce") or 200),
            int(condor.get("wing_width_pe") or 200),
        )
        required_spread_margin = round(max(0.0, (max_wing - net_credit)) * qty * 0.35, 2)
        if float(user_row["paper_capital"]) < required_spread_margin:
            raise RuntimeError(
                f"Insufficient paper margin for Iron Condor: required ₹{required_spread_margin:,.2f}, available ₹{float(user_row['paper_capital']):,.2f}"
            )

    # Sort hedges (BUY) strictly before short legs (SELL)
    ordered_legs = sorted(live_legs, key=lambda l: 0 if l["side"] == "BUY" else 1)
    placed_orders = []
    for leg in ordered_legs:
        buf = _live_aggressive_buffer(float(leg["live_ltp"])) if mode == "LIVE" else 0.50
        res = _place_order_core(
            conn,
            user_id,
            {
                "mode": mode,
                "broker_code": broker_code,
                "strategy_slug": st["slug"],
                "index_symbol": idx,
                "strike": leg["strike"],
                "option_type": leg["option_type"],
                "side": leg["side"],
                "allow_hedged_sell": True,
                "spread_group": spread_group,
                "order_type": "LIMIT",
                "price": 0.0,
                "limit_buffer": buf,
                "lots": lots,
                "target_price": target_debit,
                "sl_price": float(leg["strike"]) if leg["side"] == "SELL" else 0.0,
            },
            enforce_market_hours=enforce_market_hours,
        )
        placed_orders.append(res)

    return {
        "status": "COMPLETE",
        "spread_group": spread_group,
        "net_credit": net_credit,
        "target_debit": target_debit,
        "qty": qty,
        "contract_symbol": f"{idx} {condor.get('short_pe')}P/{condor.get('short_ce')}C (15Δ IC)",
        "legs": placed_orders,
    }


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
    grouped_trades = _group_positions_for_stats(s_pos)
    closed = [p for p in grouped_trades if str(p.get("status") or "").upper() == "CLOSED"]
    opened = [p for p in grouped_trades if str(p.get("status") or "").upper() == "OPEN"]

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
        p_side = _pos_side(p)
        status = str(p.get("status") or "CLOSED").upper()
        opt_type = str(p.get("option_type") or "CE").upper()
        sess = str(p.get("session_date") or today_str)
        chg = float(p.get("charges") or 0.0)

        if status == "OPEN":
            mtm, open_gross, open_bd = signed_open_net_pnl(p_side, entry_p, ltp_p, qty)
            gross_pnl += open_gross
            chg = open_bd["total"]
            total_charges += chg
            unrealized_pnl += mtm
        else:
            mtm = float(p.get("realized_pnl") or 0.0)
            gross_pnl += signed_leg_pnl(p_side, entry_p, exit_p, qty)
            if chg <= 0 and exit_p > 0 and qty > 0:
                chg = signed_leg_charges(p_side, entry_p, exit_p, qty)
            total_charges += chg
            realized_net += mtm

        if sess == today_str:
            today_pnl += mtm
        if opt_type == "PE":
            pe_pnl += mtm
            pe_trades += 1
        else:
            ce_pnl += mtm
            ce_trades += 1

        formatted_trades.append(
            {
                "id": int(p.get("id") or (idx_c + 1)),
                "mode": str(p.get("mode") or "PAPER"),
                "contract_symbol": str(p.get("contract_symbol") or ""),
                "option_type": opt_type,
                "side": p_side,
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

    for g in grouped_trades:
        g_status = str(g.get("status") or "CLOSED").upper()
        g_sess = str(g.get("session_date") or today_str)
        g_mtm = float(g.get("mtm") or 0.0)
        if g_status == "CLOSED":
            if g_mtm > 0:
                wins_list.append(g_mtm)
            else:
                losses_list.append(g_mtm)

            reason = str(g.get("exit_reason") or "").upper()
            if reason == "TARGET" or (reason == "TRAIL_SL" and g_mtm > 0):
                exit_breakdown["target"] += 1
            elif reason in ("SL", "MAX_LOSS_CAP", "TRAIL_SL"):
                exit_breakdown["sl"] += 1
            elif reason in ("TIME_1510", "EOD"):
                exit_breakdown["time"] += 1
            else:
                exit_breakdown["other"] += 1

            running_eq = round(running_eq + g_mtm, 2)
            peak_eq = max(peak_eq, running_eq)
            dd_val = round(running_eq - peak_eq, 2)
            max_dd = min(max_dd, dd_val)
            equity_curve.append({"idx": len(equity_curve) + 1, "date": g_sess, "equity": running_eq, "drawdown": dd_val})

        d_bucket = daily_map.setdefault(g_sess, {"date": g_sess, "trades": 0, "wins": 0, "pnl": 0.0})
        d_bucket["trades"] += 1
        if g_status == "CLOSED" and g_mtm > 0:
            d_bucket["wins"] += 1
        d_bucket["pnl"] = round(d_bucket["pnl"] + g_mtm, 2)

    closed_count = len(closed)
    win_rate = round((len(wins_list) / closed_count) * 100.0, 1) if closed_count else 0.0
    avg_win = round(sum(wins_list) / len(wins_list), 2) if wins_list else 0.0
    avg_loss = round(sum(losses_list) / len(losses_list), 2) if losses_list else 0.0
    expectancy = round(realized_net / closed_count, 2) if closed_count else 0.0
    gross_wins = sum(wins_list)
    gross_losses = abs(sum(losses_list))
    profit_factor = round(gross_wins / gross_losses, 2) if gross_losses > 0 else (round(gross_wins, 2) if gross_wins > 0 else 0.0)
    closed_pnls = wins_list + losses_list

    live_net_pnl = 0.0
    paper_net_pnl = 0.0
    live_today_pnl = 0.0
    paper_today_pnl = 0.0
    live_pos_list = [p for p in s_pos if str(p.get("mode") or "PAPER").upper() == "LIVE"]
    paper_pos_list = [p for p in s_pos if str(p.get("mode") or "PAPER").upper() != "LIVE"]
    live_trades_count = len(_group_positions_for_stats(live_pos_list))
    paper_trades_count = len(_group_positions_for_stats(paper_pos_list))

    for p in s_pos:
        p_qty = int(p.get("qty") or 0)
        p_entry = float(p.get("entry_price") or 0.0)
        p_ltp = float(p.get("ltp") or 0.0)
        p_side = _pos_side(p)
        p_status = str(p.get("status") or "CLOSED").upper()
        p_mtm = (
            signed_open_net_pnl(p_side, p_entry, p_ltp, p_qty)[0]
            if p_status == "OPEN"
            else float(p.get("realized_pnl") or 0.0)
        )
        p_sess = str(p.get("session_date") or today_str)
        if str(p.get("mode") or "PAPER").upper() == "LIVE":
            live_net_pnl += p_mtm
            if p_sess == today_str:
                live_today_pnl += p_mtm
        else:
            paper_net_pnl += p_mtm
            if p_sess == today_str:
                paper_today_pnl += p_mtm

    return {
        "slug": slug,
        "name": str(strat.get("name") or slug),
        "filename": str(strat.get("filename") or f"{slug}.py"),
        "description": str(strat.get("description") or ""),
        "index_symbol": str(strat.get("index_symbol") or "NIFTY"),
        "timeframe": str(strat.get("timeframe") or "5m"),
        "mode": str(strat.get("mode") or "PAPER"),
        "apply_on": str(strat.get("apply_on") or "BOTH"),
        "strike_mode": str(strat.get("strike_mode") or "ITM1_915"),
        "lots": int(strat.get("lots") or 1),
        "target_pts": float(strat.get("target_pts") if strat.get("target_pts") is not None else 20.0),
        "sl_pts": float(strat.get("sl_pts") if strat.get("sl_pts") is not None else 10.0),
        "trail_trigger_pts": float(strat.get("trail_trigger_pts") if strat.get("trail_trigger_pts") is not None else 0.0),
        "trail_dist_pts": float(strat.get("trail_dist_pts") if strat.get("trail_dist_pts") is not None else 0.0),
        "force_exit_time": market_data.normalize_hhmm(strat.get("force_exit_time"), "15:10") or "15:10",
        "max_trades_per_day": int(strat.get("max_trades_per_day") or 2),
        "no_trade_start": market_data.normalize_hhmm(strat.get("no_trade_start"), "") if strat.get("no_trade_start") is not None else "11:00",
        "no_trade_end": market_data.normalize_hhmm(strat.get("no_trade_end"), "") if strat.get("no_trade_end") is not None else "12:30",
        "max_daily_loss": float(strat.get("max_daily_loss") if strat.get("max_daily_loss") is not None else 1000.0),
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
        "live_net_pnl": round(live_net_pnl, 2),
        "paper_net_pnl": round(paper_net_pnl, 2),
        "live_today_pnl": round(live_today_pnl, 2),
        "paper_today_pnl": round(paper_today_pnl, 2),
        "live_trades_count": live_trades_count,
        "paper_trades_count": paper_trades_count,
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


def _deploy_all_live_paper(conn, user_id: int) -> dict:
    _ensure_daily_broker_sessions(conn, user_id)
    connected = conn.execute(
        "SELECT broker_code, display_name FROM broker_connections WHERE user_id = ? AND status = 'CONNECTED' AND access_token != '' ORDER BY is_primary DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if not connected:
        raise ValueError(
            "No broker API is connected for today. Complete Daily Broker Login in Brokers & API before activating Live + Paper."
        )
    ts = db.now_ist_iso()
    cur = conn.execute(
        "UPDATE strategies SET mode = 'LIVE_PAPER', updated_at = ? WHERE user_id = ?",
        (ts, user_id),
    )
    conn.execute("UPDATE users SET auto_engine_enabled = 1 WHERE id = ?", (user_id,))
    market_open, market_label = market_data.is_indian_market_open()
    db.add_log(
        conn,
        user_id,
        "INFO",
        "engine",
        f"Deployed all {cur.rowcount} strategies in LIVE + PAPER mode via {connected['display_name']} · Auto-Engine ON ({market_label})",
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


SCHEDULE_WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


def _serialize_schedule(row) -> dict:
    try:
        weekdays = json.loads(row["weekdays_json"] or "[]")
    except Exception:
        weekdays = ["MON", "TUE", "WED", "THU", "FRI"]
    try:
        slugs = json.loads(row["strategy_slugs_json"] or "[]")
    except Exception:
        slugs = []
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "time_hhmm": str(row["time_hhmm"]),
        "weekdays": [w for w in SCHEDULE_WEEKDAYS if w in weekdays],
        "enabled": bool(row["enabled"]),
        "auto_daily_login": bool(row["auto_daily_login"]),
        "deploy_mode": str(row["deploy_mode"] or "PAPER"),
        "strategy_slugs": [str(s) for s in slugs if s],
        "enable_auto_engine": bool(row["enable_auto_engine"]),
        "last_run_date": str(row["last_run_date"] or ""),
        "last_run_at": str(row["last_run_at"] or ""),
        "last_status": str(row["last_status"] or "NEVER"),
        "last_reason": str(row["last_reason"] or ""),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def _list_schedules_with_summary(conn, user_id: int, now_dt: datetime | None = None) -> dict:
    cur_now = now_dt or db.now_ist()
    today_ymd = cur_now.strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT * FROM schedules WHERE user_id = ? ORDER BY time_hhmm ASC, id ASC",
        (user_id,),
    ).fetchall()
    items = [_serialize_schedule(r) for r in rows]
    switched_on = sum(1 for it in items if it["enabled"])
    ran_today = sum(1 for it in items if it["last_run_date"] == today_ymd and it["last_status"] == "RAN")
    refused_last_time = sum(1 for it in items if it["last_status"] == "REFUSED")
    return {
        "schedules": items,
        "summary": {
            "total": len(items),
            "switched_on": switched_on,
            "ran_today": ran_today,
            "refused_last_time": refused_last_time,
        },
        "security_status": _get_user_security_status(conn, user_id, now_dt=cur_now),
    }


def _validate_schedule_payload(body: dict, existing=None) -> dict:
    name_raw = body.get("name") if "name" in body else (existing["name"] if existing else "")
    name = str(name_raw or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Schedule name must be between 1 and 80 characters")

    time_raw = body.get("time_hhmm") if "time_hhmm" in body else (existing["time_hhmm"] if existing else "09:10")
    time_hhmm = str(time_raw or "").strip()
    if not re.match(r"^([01]\d|2[0-3]):([0-5]\d)$", time_hhmm):
        raise ValueError("Schedule time must be valid 24h IST format (HH:MM)")

    if "weekdays" in body:
        raw_days = body.get("weekdays") or []
    elif existing is not None:
        raw_days = json.loads(existing["weekdays_json"] or "[]")
    else:
        raw_days = ["MON", "TUE", "WED", "THU", "FRI"]
    if not isinstance(raw_days, list):
        raise ValueError("Weekdays must be a list of day codes")
    day_set = {str(d).strip().upper() for d in raw_days}
    weekdays = [d for d in SCHEDULE_WEEKDAYS if d in day_set]
    if not weekdays:
        raise ValueError("Select at least one weekday (Mon–Sun)")

    enabled = bool(body["enabled"]) if "enabled" in body else (bool(existing["enabled"]) if existing is not None else True)
    auto_daily_login = (
        bool(body["auto_daily_login"])
        if "auto_daily_login" in body
        else (bool(existing["auto_daily_login"]) if existing is not None else True)
    )
    deploy_mode_raw = body.get("deploy_mode") if "deploy_mode" in body else (existing["deploy_mode"] if existing else "PAPER")
    deploy_mode = str(deploy_mode_raw or "PAPER").strip().upper()
    if deploy_mode not in ("PAPER", "LIVE", "LIVE_PAPER", "LOGIN_ONLY"):
        raise ValueError("Deploy mode must be PAPER, LIVE, LIVE_PAPER, or LOGIN_ONLY")

    if "strategy_slugs" in body:
        raw_slugs = body.get("strategy_slugs") or []
    elif existing is not None:
        raw_slugs = json.loads(existing["strategy_slugs_json"] or "[]")
    else:
        raw_slugs = []
    if not isinstance(raw_slugs, list):
        raise ValueError("strategy_slugs must be a list")
    strategy_slugs = list(dict.fromkeys(str(s).strip() for s in raw_slugs if str(s).strip()))

    enable_auto_engine = (
        bool(body["enable_auto_engine"])
        if "enable_auto_engine" in body
        else (bool(existing["enable_auto_engine"]) if existing is not None else True)
    )
    return {
        "name": name,
        "time_hhmm": time_hhmm,
        "weekdays": weekdays,
        "enabled": enabled,
        "auto_daily_login": auto_daily_login,
        "deploy_mode": deploy_mode,
        "strategy_slugs": strategy_slugs,
        "enable_auto_engine": enable_auto_engine,
    }


def _execute_schedule(conn, user_id: int, sched_row, *, now_dt: datetime | None = None, manual: bool = False) -> dict:
    cur_now = now_dt or db.now_ist()
    today_ymd = cur_now.strftime("%Y-%m-%d")
    run_stamp = cur_now.strftime("%d %b %Y, %H:%M")
    iso_now = db.now_ist_iso()
    sched_id = int(sched_row["id"])
    sched_name = str(sched_row["name"])
    deploy_mode = str(sched_row["deploy_mode"] or "PAPER").upper()
    auto_login = bool(sched_row["auto_daily_login"])
    enable_auto_engine = bool(sched_row["enable_auto_engine"])

    try:
        target_slugs = [str(s) for s in json.loads(sched_row["strategy_slugs_json"] or "[]") if str(s).strip()]
    except Exception:
        target_slugs = []

    _ensure_daily_broker_sessions(conn, user_id, now_dt=cur_now)

    b_rows = conn.execute(
        "SELECT * FROM broker_connections WHERE user_id = ? ORDER BY is_primary DESC, id ASC",
        (user_id,),
    ).fetchall()
    connected_brokers = [
        b
        for b in b_rows
        if b["status"] == "CONNECTED"
        and b["access_token"]
        and not is_broker_session_stale(str(b["last_verified_at"] or ""), now_dt=cur_now)
    ]
    failed_brokers = [
        b
        for b in b_rows
        if (b["status"] in ("ERROR", "EXPIRED"))
        and (b["last_error"] or (b["broker_code"] == "angelone" and b["api_key"] and b["client_id"]))
    ]

    refusal_reason = ""
    if not connected_brokers:
        if failed_brokers and failed_brokers[0]["last_error"]:
            refusal_reason = str(failed_brokers[0]["last_error"])
        else:
            refusal_reason = (
                "Daily broker 2-step verification required. Manually verify Angel One, Zerodha, or Dhan in "
                "Brokers & Live API to unlock scheduled strategy deployment."
            )

    if refusal_reason:
        conn.execute(
            """
            UPDATE schedules
            SET last_run_date = ?, last_run_at = ?, last_status = 'REFUSED', last_reason = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (today_ymd, run_stamp, refusal_reason, iso_now, sched_id, user_id),
        )
        db.add_log(conn, user_id, "WARN", "schedule", f"Schedule '{sched_name}' refused: {refusal_reason}")
        conn.commit()
        updated = conn.execute("SELECT * FROM schedules WHERE id = ?", (sched_id,)).fetchone()
        return {"executed": False, "refused": True, "run_status": "REFUSED", "run_reason": refusal_reason, "schedule": _serialize_schedule(updated)}

    if deploy_mode in ("PAPER", "LIVE", "LIVE_PAPER"):
        if target_slugs:
            ph = ",".join("?" for _ in target_slugs)
            matched_rows = conn.execute(
                f"SELECT slug, name FROM strategies WHERE user_id = ? AND slug IN ({ph})",
                (user_id, *target_slugs),
            ).fetchall()
            if not matched_rows:
                refusal_reason = "Selected strategies no longer exist. Edit this schedule and choose active strategies."
                conn.execute(
                    """
                    UPDATE schedules
                    SET last_run_date = ?, last_run_at = ?, last_status = 'REFUSED', last_reason = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (today_ymd, run_stamp, refusal_reason, iso_now, sched_id, user_id),
                )
                db.add_log(conn, user_id, "WARN", "schedule", f"Schedule '{sched_name}' refused: {refusal_reason}")
                conn.commit()
                updated = conn.execute("SELECT * FROM schedules WHERE id = ?", (sched_id,)).fetchone()
                return {"executed": False, "refused": True, "run_status": "REFUSED", "run_reason": refusal_reason, "schedule": _serialize_schedule(updated)}
            conn.execute(
                f"UPDATE strategies SET mode = ?, updated_at = ? WHERE user_id = ? AND slug IN ({ph})",
                (deploy_mode, iso_now, user_id, *target_slugs),
            )
            deployed_cnt = len(matched_rows)
            scope_txt = f"{deployed_cnt} selected strateg{'y' if deployed_cnt == 1 else 'ies'}"
        else:
            cur = conn.execute(
                "UPDATE strategies SET mode = ?, updated_at = ? WHERE user_id = ?",
                (deploy_mode, iso_now, user_id),
            )
            deployed_cnt = int(cur.rowcount or 0)
            if deployed_cnt <= 0:
                refusal_reason = "No strategies found in workspace to deploy."
                conn.execute(
                    """
                    UPDATE schedules
                    SET last_run_date = ?, last_run_at = ?, last_status = 'REFUSED', last_reason = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (today_ymd, run_stamp, refusal_reason, iso_now, sched_id, user_id),
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM schedules WHERE id = ?", (sched_id,)).fetchone()
                return {"executed": False, "refused": True, "run_status": "REFUSED", "run_reason": refusal_reason, "schedule": _serialize_schedule(updated)}
            scope_txt = f"all {deployed_cnt} strategies"

        if enable_auto_engine:
            conn.execute("UPDATE users SET auto_engine_enabled = 1 WHERE id = ?", (user_id,))
    else:
        scope_txt = "daily broker login"

    parts: list[str] = []
    if auto_login:
        if connected_brokers:
            names = ", ".join(b["display_name"] for b in connected_brokers)
            parts.append(f"Daily login verified ({names})")
        else:
            parts.append("No broker configured (Paper only)")
    if deploy_mode in ("PAPER", "LIVE", "LIVE_PAPER"):
        mode_disp = "LIVE + PAPER" if deploy_mode == "LIVE_PAPER" else deploy_mode
        parts.append(f"Deployed {scope_txt} in {mode_disp} mode")
        if enable_auto_engine:
            parts.append("Auto-Engine ON")
    else:
        parts.append("Session refreshed")
    if manual:
        parts.append("Manual launch")

    success_summary = " · ".join(parts)
    conn.execute(
        """
        UPDATE schedules
        SET last_run_date = ?, last_run_at = ?, last_status = 'RAN', last_reason = ?, updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (today_ymd, run_stamp, success_summary, iso_now, sched_id, user_id),
    )
    db.add_log(conn, user_id, "INFO", "schedule", f"Schedule '{sched_name}': {success_summary}")
    conn.commit()

    if connected_brokers:
        try:
            _warm_option_subscriptions()
            _prewarm_live_broker_sockets()
        except Exception:
            pass

    updated = conn.execute("SELECT * FROM schedules WHERE id = ?", (sched_id,)).fetchone()
    return {"executed": True, "refused": False, "run_status": "RAN", "run_reason": success_summary, "schedule": _serialize_schedule(updated)}


def _process_due_schedules(conn, user_id: int, now_dt: datetime | None = None) -> int:
    cur_now = now_dt or db.now_ist()
    today_ymd = cur_now.strftime("%Y-%m-%d")
    day_code = SCHEDULE_WEEKDAYS[cur_now.weekday()]
    cur_mins = cur_now.hour * 60 + cur_now.minute

    rows = conn.execute(
        "SELECT * FROM schedules WHERE user_id = ? AND enabled = 1 ORDER BY time_hhmm ASC, id ASC",
        (user_id,),
    ).fetchall()
    processed = 0
    for r in rows:
        if str(r["last_run_date"] or "") == today_ymd:
            continue
        try:
            weekdays = json.loads(r["weekdays_json"] or "[]")
        except Exception:
            weekdays = []
        if day_code not in weekdays:
            continue
        t_str = str(r["time_hhmm"] or "")
        if not re.match(r"^([01]\d|2[0-3]):([0-5]\d)$", t_str):
            continue
        hh, mm = int(t_str[:2]), int(t_str[3:5])
        sched_mins = hh * 60 + mm
        diff = cur_mins - sched_mins
        if 0 <= diff <= 15:
            _execute_schedule(conn, user_id, r, now_dt=cur_now, manual=False)
            processed += 1
    return processed


def _process_schedules_after_broker_2fa(conn, user_id: int, now_dt: datetime | None = None) -> list[str]:
    """
    Once manual daily broker 2-step verification completes, immediately deploy any enabled
    schedules for today whose scheduled IST time has arrived and that have not already RAN today.
    """
    cur_now = now_dt or db.now_ist()
    today_ymd = cur_now.strftime("%Y-%m-%d")
    day_code = SCHEDULE_WEEKDAYS[cur_now.weekday()]
    cur_mins = cur_now.hour * 60 + cur_now.minute

    rows = conn.execute(
        "SELECT * FROM schedules WHERE user_id = ? AND enabled = 1 ORDER BY time_hhmm ASC, id ASC",
        (user_id,),
    ).fetchall()
    deployed: list[str] = []
    for r in rows:
        if str(r["last_run_date"] or "") == today_ymd and str(r["last_status"] or "").upper() == "RAN":
            continue
        try:
            weekdays = json.loads(r["weekdays_json"] or "[]")
        except Exception:
            weekdays = []
        if day_code not in weekdays:
            continue
        t_str = str(r["time_hhmm"] or "")
        if not re.match(r"^([01]\d|2[0-3]):([0-5]\d)$", t_str):
            continue
        hh, mm = int(t_str[:2]), int(t_str[3:5])
        if cur_mins >= (hh * 60 + mm):
            res = _execute_schedule(conn, user_id, r, now_dt=cur_now, manual=False)
            if res.get("executed"):
                deployed.append(str(r["name"]))
    return deployed


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _build_session_cookie(self, token: str, clear: bool = False) -> str:
        proto = str(self.headers.get("X-Forwarded-Proto", "")).lower()
        origin = str(self.headers.get("Origin", "")).lower()
        is_https = proto == "https" or origin.startswith("https://")
        samesite = "SameSite=None; Secure; Partitioned" if is_https else "SameSite=Lax"
        if clear:
            return f"gammadesk_session=; Path=/; Max-Age=0; HttpOnly; {samesite}"
        ttl = max(60, int((db.next_daily_reset_ist() - db.now_ist()).total_seconds()))
        return f"gammadesk_session={token}; Path=/; Max-Age={ttl}; HttpOnly; {samesite}"

    def _is_cookie_csrf_safe(self) -> bool:
        auth_hdr = str(self.headers.get("Authorization", "")).strip()
        if auth_hdr.lower().startswith("bearer "):
            return True
        if str(self.headers.get("X-Requested-With", "")).strip():
            return True
        raw_host = str(self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").strip()
        host = raw_host.split(",")[0].strip().lower()
        origin = str(self.headers.get("Origin", "")).strip()
        if origin and host:
            parsed_origin = urlparse(origin)
            return str(parsed_origin.netloc or "").lower() == host
        referer = str(self.headers.get("Referer", "")).strip()
        if referer and host:
            parsed_ref = urlparse(referer)
            return str(parsed_ref.netloc or "").lower() == host
        return False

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

    def _send_bytes(self, status: int, raw: bytes, content_type: str, filename: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            safe_disp = re.sub(r'[^a-zA-Z0-9._-]+', '_', filename)
            self.send_header("Content-Disposition", f'attachment; filename="{safe_disp}"')
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def _drain_request_body(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if 0 < length <= 1048576:
                self.rfile.read(length)
        except Exception:
            pass

    def _require_user(self, qs: dict | None = None, *, require_csrf: bool = False) -> dict | None:
        user = _resolve_user_from_headers(self.headers, qs=qs)
        if not user:
            self._drain_request_body()
            self._send_json(401, {"error": "Authentication required"})
            return None
        if require_csrf and not self._is_cookie_csrf_safe():
            self._drain_request_body()
            self._send_json(403, {"error": "Cross-site state-changing request rejected"})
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
                    itm_depth = min(3, max(0, int(itm_raw)))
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
                maybe_user = _resolve_user_from_headers(self.headers, qs=qs)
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
                                    "SELECT id, strategy_slug, contract_symbol, index_symbol, strike, option_type, side, spread_group, qty, entry_price, ltp, mode FROM positions WHERE user_id = ? AND status = 'OPEN'",
                                    (user_id,),
                                ).fetchall()
                            ]
                            for p in open_pos:
                                p["pnl"] = signed_leg_pnl(_pos_side(p), float(p["entry_price"]), float(p["ltp"]), int(p["qty"]))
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
                    active_slugs_dash = {s["slug"] for s in strategies} | {"manual"}
                    logs = [dict(r) for r in conn.execute("SELECT * FROM logs WHERE user_id = ? ORDER BY id DESC LIMIT 30", (user_id,)).fetchall()]
                    primary_broker = conn.execute(
                        "SELECT broker_code, display_name, status, client_id, feed_latency_ms, margin_available, margin_used FROM broker_connections WHERE user_id = ? ORDER BY status = 'CONNECTED' DESC, is_primary DESC LIMIT 1",
                        (user_id,),
                    ).fetchone()

                    today = db.now_ist().strftime("%Y-%m-%d")
                    valid_positions = [
                        p
                        for p in positions
                        if str(p.get("exit_reason") or "").upper() != "WEEKEND_VOID"
                        and str(p.get("strategy_slug") or "manual") in active_slugs_dash
                    ]
                    live_pnl = 0.0
                    live_realized = 0.0
                    paper_pnl = 0.0
                    today_trades = [p for p in valid_positions if p["session_date"] == today]

                    for p in valid_positions:
                        p_side = _pos_side(p)
                        p["side"] = p_side
                        if p["status"] == "OPEN":
                            mtm, _, open_bd = signed_open_net_pnl(p_side, float(p["entry_price"]), float(p["ltp"]), int(p["qty"]))
                            p["charges"] = round(open_bd["total"], 2)
                        else:
                            mtm = float(p["realized_pnl"])
                        p["pnl"] = round(mtm, 2)
                        if p["session_date"] == today:
                            if p["mode"] == "LIVE":
                                live_pnl += mtm
                                if p["status"] == "CLOSED":
                                    live_realized += float(p["realized_pnl"])
                            else:
                                paper_pnl += mtm

                    open_positions = [p for p in today_trades if p["status"] == "OPEN"]
                    grouped_all = _group_positions_for_stats(valid_positions)
                    grouped_today = [g for g in grouped_all if g["session_date"] == today]
                    grouped_closed_today = [g for g in grouped_today if g["status"] == "CLOSED"]
                    wins = sum(1 for g in grouped_closed_today if float(g["realized_pnl"]) > 0)
                    losses = sum(1 for g in grouped_closed_today if float(g["realized_pnl"]) <= 0)
                    capital_deployed = sum(float(p["entry_price"]) * int(p["qty"]) for p in open_positions)
                    running_strats = sum(1 for s in strategies if s["mode"] in ("LIVE", "PAPER", "LIVE_PAPER"))

                    # Strategy P&L aggregation (current session only, keeping LIVE and PAPER separated for LIVE_PAPER)
                    strat_pnl: dict[str, float] = {}
                    strat_live_pnl: dict[str, float] = {}
                    strat_paper_pnl: dict[str, float] = {}
                    strat_paper_cnt: dict[str, int] = {}
                    for p in today_trades:
                        pslug = p["strategy_slug"]
                        pval = float(p["pnl"])
                        strat_pnl[pslug] = round(strat_pnl.get(pslug, 0.0) + pval, 2)
                        if str(p.get("mode") or "PAPER").upper() == "LIVE":
                            strat_live_pnl[pslug] = round(strat_live_pnl.get(pslug, 0.0) + pval, 2)
                        else:
                            strat_paper_pnl[pslug] = round(strat_paper_pnl.get(pslug, 0.0) + pval, 2)
                            strat_paper_cnt[pslug] = strat_paper_cnt.get(pslug, 0) + 1
                    for s in strategies:
                        pslug = s["slug"]
                        s["live_today_pnl"] = strat_live_pnl.get(pslug, 0.0)
                        s["paper_today_pnl"] = strat_paper_pnl.get(pslug, 0.0)
                        if str(s["mode"]).upper() == "LIVE_PAPER":
                            s["today_pnl"] = s["paper_today_pnl"] if strat_paper_cnt.get(pslug, 0) > 0 else s["live_today_pnl"]
                        else:
                            s["today_pnl"] = strat_pnl.get(pslug, 0.0)

                    # Equity curve from closed positions chronologically (grouped spreads count as 1 logical trade)
                    closed_all = sorted([g for g in grouped_all if g["status"] == "CLOSED"], key=lambda x: x["id"])
                    eq_points = []
                    running_eq = 0.0
                    for idx_p, cp in enumerate(closed_all):
                        running_eq = round(running_eq + float(cp["realized_pnl"]), 2)
                        eq_points.append({"label": cp["session_date"], "idx": idx_p + 1, "equity": running_eq})

                    self._send_json(
                        200,
                        {
                            "session_date": today,
                            "user": user_fresh,
                            "market": snap,
                            "kpis": {
                                "live_pnl": round(live_pnl, 2),
                                "live_realized": round(live_realized, 2),
                                "paper_pnl": round(paper_pnl, 2),
                                "trades_total": len(grouped_today),
                                "wins": wins,
                                "losses": losses,
                                "open_count": len(open_positions),
                                "open_contracts": [p["contract_symbol"] for p in open_positions[:3]],
                                "capital_deployed": round(capital_deployed, 2),
                                "running_strategies": running_strats,
                                "total_strategies": len(strategies),
                            },
                            "positions": today_trades,
                            "strategies": strategies,
                            "logs": logs,
                            "equity_curve": eq_points,
                            "equity_total": round(running_eq, 2),
                            "primary_broker": dict(primary_broker) if primary_broker else None,
                            "feed_status": live_feed.live_stream.status(),
                            "instrument_status": brokers.instrument_master.status(),
                            "security_status": _get_user_security_status(
                                conn,
                                user_id,
                                session_expires_at=str(user.get("session_expires_at") or ""),
                            ),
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

                    def _summarize_pos_subset(sub_pos: list[dict]) -> dict:
                        g_all = _group_positions_for_stats(sub_pos)
                        g_today = [g for g in g_all if g["session_date"] == today]
                        g_closed = [g for g in g_all if g["status"] == "CLOSED"]
                        o_legs = [p for p in sub_pos if p["status"] == "OPEN"]
                        booked = sum(float(g["realized_pnl"]) for g in g_closed)
                        open_v = sum(
                            signed_open_net_pnl(_pos_side(p), float(p["entry_price"]), float(p["ltp"]), int(p["qty"]))[0]
                            for p in o_legs
                        )
                        total_gross = sum(float(g.get("gross") or 0.0) for g in g_all)
                        total_chg = sum(float(g.get("charges") or 0.0) for g in g_all)
                        w_list = [g for g in g_closed if float(g["realized_pnl"]) > 0]
                        l_list = [g for g in g_closed if float(g["realized_pnl"]) <= 0]
                        t_closed = [g for g in g_today if g["status"] == "CLOSED"]
                        gw = sum(float(g["realized_pnl"]) for g in w_list)
                        gl = abs(sum(float(g["realized_pnl"]) for g in l_list))
                        cum = 0.0
                        peak = 0.0
                        trough = 0.0
                        max_dd = 0.0
                        for cp in g_closed:
                            cum += float(cp["realized_pnl"])
                            if cum > peak:
                                peak = cum
                            if cum < trough:
                                trough = cum
                            dd = cum - peak
                            if dd < max_dd:
                                max_dd = dd
                        if open_v != 0.0:
                            cur_total = cum + open_v
                            if cur_total > peak:
                                peak = cur_total
                            if cur_total < trough:
                                trough = cur_total
                        return {
                            "booked_pnl": round(booked, 2),
                            "open_pnl": round(open_v, 2),
                            "open_legs": len(o_legs),
                            "closed_count": len(g_closed),
                            "gross_pnl": round(total_gross, 2),
                            "total_charges": round(total_chg, 2),
                            "net_pnl": round(booked + open_v, 2),
                            "today_pnl": round(sum(float(g["mtm"]) for g in g_today), 2),
                            "wins": len(w_list),
                            "losses": len(l_list),
                            "win_rate": round((len(w_list) / len(g_closed)) * 100.0, 1) if g_closed else 0.0,
                            "today_wins": sum(1 for g in t_closed if float(g["realized_pnl"]) > 0),
                            "today_losses": sum(1 for g in t_closed if float(g["realized_pnl"]) <= 0),
                            "profit_factor": round(gw / gl, 2) if gl > 0 else (round(gw, 2) if gw > 0 else 0.0),
                            "expectancy": round(booked / len(g_closed), 2) if g_closed else 0.0,
                            "trades_count": len(g_all),
                            "peak_pnl": round(peak, 2),
                            "low_pnl": round(trough, 2),
                            "max_drawdown": round(max_dd, 2),
                        }

                    for s in strategies:
                        s_pos = [p for p in positions if p["strategy_slug"] == s["slug"]]
                        live_pos = [p for p in s_pos if str(p.get("mode") or "PAPER").upper() == "LIVE"]
                        paper_pos = [p for p in s_pos if str(p.get("mode") or "PAPER").upper() != "LIVE"]
                        live_stats = _summarize_pos_subset(live_pos)
                        paper_stats = _summarize_pos_subset(paper_pos)
                        if str(s["mode"]).upper() == "LIVE_PAPER" and paper_pos:
                            primary_stats = paper_stats
                        else:
                            primary_stats = _summarize_pos_subset(s_pos)

                        s.update(primary_stats)
                        s["live_net_pnl"] = live_stats["net_pnl"]
                        s["live_today_pnl"] = live_stats["today_pnl"]
                        s["live_trades_count"] = live_stats["trades_count"]
                        s["paper_net_pnl"] = paper_stats["net_pnl"]
                        s["paper_today_pnl"] = paper_stats["today_pnl"]
                        s["paper_trades_count"] = paper_stats["trades_count"]
                    self._send_json(200, {"strategies": strategies})
                finally:
                    conn.close()
                return

            if path == "/api/analytics/pnl":
                mode_filter = str(qs.get("mode", ["ALL"])[0] or "ALL").strip().upper()
                if mode_filter not in ("ALL", "LIVE", "PAPER"):
                    mode_filter = "ALL"
                conn = db.get_conn()
                try:
                    _mark_to_market_paper_positions(conn, user_id)
                    conn.commit()
                    strategies = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()]
                    strat_names = {s["slug"]: s for s in strategies}
                    allowed_slugs = set(strat_names.keys()) | {"manual"}
                    all_raw_positions = [
                        dict(r)
                        for r in conn.execute("SELECT * FROM positions WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()
                        if str(r["exit_reason"] or "").upper() != "WEEKEND_VOID"
                        and str(r["strategy_slug"] or "manual") in allowed_slugs
                    ]

                    today = db.now_ist().strftime("%Y-%m-%d")
                    week_start = (db.now_ist() - market_data.timedelta(days=db.now_ist().weekday())).strftime("%Y-%m-%d")
                    month_prefix = today[:7]

                    today_live = 0.0
                    today_paper = 0.0
                    for p_all in all_raw_positions:
                        if p_all["session_date"] == today:
                            p_side_all = _pos_side(p_all)
                            mtm_all = (
                                signed_open_net_pnl(p_side_all, float(p_all["entry_price"]), float(p_all["ltp"]), int(p_all["qty"]))[0]
                                if p_all["status"] == "OPEN"
                                else float(p_all["realized_pnl"])
                            )
                            if str(p_all.get("mode") or "PAPER").upper() == "LIVE":
                                today_live += mtm_all
                            else:
                                today_paper += mtm_all

                    positions = (
                        [p for p in all_raw_positions if str(p.get("mode") or "PAPER").upper() == mode_filter]
                        if mode_filter in ("LIVE", "PAPER")
                        else all_raw_positions
                    )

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

                    manual_strat_meta: dict | None = None
                    if any(str(p.get("strategy_slug") or "") == "manual" for p in positions):
                        manual_strat_meta = {
                            "slug": "manual",
                            "name": "Manual Orders",
                            "index_symbol": "NIFTY",
                            "timeframe": "5m",
                            "mode": "PAPER",
                            "apply_on": "BOTH",
                            "lots": 1,
                        }
                        strat_names["manual"] = manual_strat_meta

                    for p in positions:
                        p_side = _pos_side(p)
                        p["side"] = p_side
                        if p["status"] == "OPEN":
                            mtm, gross, bd = signed_open_net_pnl(p_side, float(p["entry_price"]), float(p["ltp"]), int(p["qty"]))
                            p["charges"] = round(bd["total"], 2)
                        else:
                            mtm = float(p["realized_pnl"])
                            gross = signed_leg_pnl(p_side, float(p["entry_price"]), float(p["exit_price"]), int(p["qty"]))
                            bd = signed_leg_charges_breakdown(p_side, float(p["entry_price"]), float(p["exit_price"]), int(p["qty"]))
                        p["pnl"] = round(mtm, 2)
                        p["strategy_name"] = strat_names.get(p["strategy_slug"], {}).get("name", p["strategy_slug"])
                        if p["session_date"] >= week_start:
                            week_pnl += mtm
                        if p["session_date"].startswith(month_prefix):
                            month_pnl += mtm

                        if p["status"] == "CLOSED" or (int(p.get("qty") or 0) > 0 and float(p.get("ltp") or 0) > 0):
                            total_gross += gross
                            total_charges += bd["total"]
                            total_net += mtm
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
                    if manual_strat_meta is not None:
                        strategy_reports.append(_compute_strategy_report(manual_strat_meta, positions, today))

                    all_positions = list(reversed(positions))

                    self._send_json(
                        200,
                        {
                            "session_date": today,
                            "mode_filter": mode_filter,
                            "summary": {
                                "today_live": round(today_live, 2),
                                "today_paper": round(today_paper, 2),
                                "this_week": round(week_pnl, 2),
                                "this_month": round(month_pnl, 2),
                                "gross_pnl": round(total_gross, 2),
                                "net_after_charges": round(total_net, 2),
                                "total_charges": round(total_charges, 2),
                                "total_trades": len(_group_positions_for_stats(positions)),
                            },
                            "daily": [{"date": k, "pnl": v} for k, v in sorted(daily_map.items())],
                            "by_strategy": strat_breakdown,
                            "strategy_reports": strategy_reports,
                            "all_positions": all_positions,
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

            if path == "/api/strategies/export-all":
                conn = db.get_conn()
                try:
                    strategies = [
                        dict(r)
                        for r in conn.execute("SELECT * FROM strategies WHERE user_id = ? ORDER BY id ASC", (user_id,)).fetchall()
                    ]
                    zip_bytes, zip_name = strategy_export.build_strategies_zip(strategies)
                    self._send_bytes(200, zip_bytes, "application/zip", zip_name)
                finally:
                    conn.close()
                return

            m_export = re.match(r"^/api/strategies/([a-zA-Z0-9_-]+)/export$", path)
            if m_export:
                slug = m_export.group(1)
                conn = db.get_conn()
                try:
                    strat = conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone()
                    if not strat:
                        self._send_json(404, {"error": "Strategy not found"})
                        return
                    st_dict = dict(strat)
                    py_src = strategy_export.render_standalone_strategy_py(st_dict)
                    fname = strategy_export.sanitize_filename(st_dict.get("filename") or f"{slug}.py", fallback=f"{slug}.py")
                    self._send_bytes(200, py_src.encode("utf-8"), "text/x-python; charset=utf-8", fname)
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
                    positions = [dict(r) for r in conn.execute("SELECT * FROM positions WHERE user_id = ? AND strategy_slug = ? ORDER BY id ASC", (user_id, slug)).fetchall()]
                    if strat:
                        strat_dict = dict(strat)
                    else:
                        strat_dict = {"slug": "manual", "name": "Manual Orders", "index_symbol": "NIFTY", "timeframe": "5m", "mode": "PAPER", "apply_on": "BOTH", "lots": 1}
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

            if path == "/api/schedules":
                conn = db.get_conn()
                try:
                    self._send_json(200, _list_schedules_with_summary(conn, user_id))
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
                self._send_json(
                    403,
                    {"error": "Daily manual email and password login is required for security."},
                )
                return

            if path == "/api/auth/reset-password":
                res = db.reset_user_password(
                    str(body.get("email", "")),
                    str(body.get("password", "")),
                )
                self._send_json(200, res, set_cookie=self._build_session_cookie(res["token"]))
                return

            if path == "/api/auth/logout":
                for tok in _get_token_candidates(self.headers):
                    db.delete_session(tok)
                self._send_json(200, {"ok": True}, set_cookie=self._build_session_cookie("", clear=True))
                return

            user = self._require_user(require_csrf=True)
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

                    sg = str(pos["spread_group"] or "").strip() if "spread_group" in pos.keys() else ""
                    if sg:
                        target_legs = conn.execute(
                            "SELECT * FROM positions WHERE user_id = ? AND spread_group = ? AND status = 'OPEN'",
                            (user_id, sg),
                        ).fetchall()
                        # Close SELL legs before BUY protective wings
                        target_legs = sorted(target_legs, key=lambda r: 0 if _pos_side(r) == "SELL" else 1)
                    else:
                        target_legs = [pos]

                    exit_hm = db.now_ist().strftime("%H:%M")
                    total_net = 0.0
                    last_exit_p = 0.0
                    closed_legs_cnt = 0
                    for leg in target_legs:
                        resolved = brokers.instrument_master.resolve_option_contract(leg["index_symbol"], int(leg["strike"]), leg["option_type"])
                        exit_p, _ = live_feed.live_stream.get_option_ltp(
                            leg["index_symbol"],
                            float(leg["strike"]),
                            leg["option_type"],
                            symbol_token=resolved.get("symbol_token", ""),
                            exchange=resolved.get("exchange", "NFO"),
                        )
                        if leg["mode"] == "LIVE":
                            exit_oid = _close_live_broker_position(conn, user_id, leg, exit_p, "MANUAL")
                            if not exit_oid:
                                conn.execute("UPDATE positions SET ltp = ? WHERE id = ?", (exit_p, leg["id"]))
                                conn.commit()
                                raise ValueError(
                                    f"Live broker square-off failed for {leg['contract_symbol']} — position kept OPEN. Verify broker connection or retry."
                                )
                        leg_side = _pos_side(leg)
                        leg_entry = float(leg["entry_price"])
                        leg_qty = int(leg["qty"])
                        chg = signed_leg_charges(leg_side, leg_entry, exit_p, leg_qty)
                        gross = signed_leg_pnl(leg_side, leg_entry, exit_p, leg_qty)
                        net = round(gross - chg, 2)
                        total_net = round(total_net + net, 2)
                        last_exit_p = exit_p
                        closed_legs_cnt += 1
                        conn.execute(
                            """
                            UPDATE positions
                            SET ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = 'MANUAL', realized_pnl = ?, charges = ?
                            WHERE id = ?
                            """,
                            (exit_p, exit_p, exit_hm, net, chg, leg["id"]),
                        )
                        if leg["mode"] == "PAPER":
                            cap_delta = round((exit_p * leg_qty if leg_side == "BUY" else -exit_p * leg_qty) - chg, 2)
                            conn.execute(
                                "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                                (cap_delta, user_id),
                            )
                        conn.commit()
                    db.add_log(
                        conn,
                        user_id,
                        "EXIT",
                        pos["strategy_slug"],
                        (
                            f"Manual Iron Condor close ({closed_legs_cnt} legs) · Net P&L {'+' if total_net >= 0 else ''}₹{total_net:,.2f}"
                            if closed_legs_cnt > 1
                            else f"Manual exit @ {last_exit_p:.2f} · {pos['contract_symbol']} · Net P&L {'+' if total_net >= 0 else ''}₹{total_net:,.2f}"
                        ),
                    )
                    conn.commit()
                    self._send_json(200, {"ok": True, "exit_price": last_exit_p, "realized_pnl": total_net, "closed_legs": closed_legs_cnt})
                finally:
                    conn.close()
                return

            if path == "/api/kill-switch":
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE strategies SET mode = 'PAUSED', updated_at = ? WHERE user_id = ?", (db.now_ist_iso(), user_id))
                    conn.execute("UPDATE users SET auto_engine_enabled = 0 WHERE id = ?", (user_id,))
                    open_rows = conn.execute("SELECT * FROM positions WHERE user_id = ? AND status = 'OPEN'", (user_id,)).fetchall()
                    # Close SELL legs before BUY wings so broker margin does not spike on spread exits
                    open_rows = sorted(open_rows, key=lambda r: 0 if _pos_side(r) == "SELL" else 1)
                    exit_hm = db.now_ist().strftime("%H:%M")
                    closed_count = 0
                    failed_live = 0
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
                            exit_oid = _close_live_broker_position(conn, user_id, pos, exit_p, "KILL")
                            if not exit_oid:
                                failed_live += 1
                                conn.execute("UPDATE positions SET ltp = ? WHERE id = ?", (exit_p, pos["id"]))
                                continue
                        p_side = _pos_side(pos)
                        p_entry = float(pos["entry_price"])
                        p_qty = int(pos["qty"])
                        chg = signed_leg_charges(p_side, p_entry, exit_p, p_qty)
                        net = round(signed_leg_pnl(p_side, p_entry, exit_p, p_qty) - chg, 2)
                        conn.execute(
                            """
                            UPDATE positions
                            SET ltp = ?, status = 'CLOSED', exit_price = ?, exit_time = ?, exit_reason = 'KILL', realized_pnl = ?, charges = ?
                            WHERE id = ?
                            """,
                            (exit_p, exit_p, exit_hm, net, chg, pos["id"]),
                        )
                        if pos["mode"] == "PAPER":
                            cap_delta = round((exit_p * p_qty if p_side == "BUY" else -exit_p * p_qty) - chg, 2)
                            conn.execute(
                                "UPDATE users SET paper_capital = paper_capital + ? WHERE id = ?",
                                (cap_delta, user_id),
                            )
                        closed_count += 1

                    kill_msg = (
                        f"KILL SWITCH TRIGGERED · {closed_count} squared off · {failed_live} LIVE position(s) kept OPEN (broker exit failed — square off at broker!)"
                        if failed_live > 0
                        else f"KILL SWITCH TRIGGERED · All strategies paused · {closed_count} open position(s) squared off"
                    )
                    db.add_log(
                        conn,
                        user_id,
                        "ERROR" if failed_live > 0 else "WARN",
                        "kill_switch",
                        kill_msg,
                    )
                    conn.commit()
                    self._send_json(
                        200,
                        {
                            "ok": failed_live == 0,
                            "closed_positions": closed_count,
                            "failed_live": failed_live,
                            "warning": kill_msg if failed_live > 0 else "",
                        },
                    )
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
                    existing_b = db.decrypt_broker_row(
                        conn.execute(
                            "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
                            (user_id, code),
                        ).fetchone()
                    )
                    client_id = str(body.get("client_id", "")).strip() or (existing_b["client_id"] if existing_b else "")
                    api_key = str(body.get("api_key", "")).strip() or (existing_b["api_key"] if existing_b else "")
                    api_secret = str(body.get("api_secret", "")).strip() or (existing_b["api_secret"] if existing_b else "")
                    password_pin = str(body.get("password_pin", "")).strip() or (existing_b["password_pin"] if existing_b else "")
                    access_token = str(body.get("access_token", "")).strip()
                    request_token = str(body.get("request_token", "")).strip()
                    # Daily Authenticator OTP is NEVER stored or reused across days — always enter manually
                    totp_secret = str(body.get("otp") or body.get("totp_secret") or "").strip()

                    feed_token = str(body.get("feed_token", "")).strip()
                    if code == "zerodha":
                        if not api_key:
                            raise ValueError("Zerodha API Key is required")
                        if request_token and api_secret and not access_token:
                            ex = brokers.ZerodhaKiteClient.exchange_session(api_key, api_secret, request_token)
                            access_token = ex["data"].get("access_token", "")
                            client_id = ex["data"].get("user_id", client_id)
                        if not access_token:
                            raise ValueError("Manually enter today's Zerodha Request Token or Access Token")
                        client = brokers.ZerodhaKiteClient(api_key, access_token)
                        margins = client.verify_and_margins()

                    elif code == "dhan":
                        if not client_id or not access_token:
                            raise ValueError("Manually enter today's Dhan 2FA Access Token (Client ID saves automatically)")
                        client = brokers.DhanHQClient(client_id, access_token)
                        margins = client.verify_and_margins()

                    else:
                        if not api_key:
                            raise ValueError("Angel One SmartAPI Key is required")
                        if not access_token:
                            if not client_id or not password_pin:
                                raise ValueError("Enter your Client Code and Trading PIN (saved automatically after first verification)")
                            if not totp_secret:
                                raise ValueError(
                                    "Enter today's 6-digit Authenticator OTP manually (your saved Client Code, API Key & PIN are reused)"
                                )
                            login_res = brokers.AngelOneClient.login(api_key, client_id, password_pin, totp_secret)
                            access_token = login_res["jwt_token"]
                            feed_token = login_res.get("feed_token", "") or feed_token
                        client = brokers.AngelOneClient(api_key, access_token)
                        margins = client.verify_and_margins()
                        if feed_token and client_id:
                            live_feed.live_stream.configure_angelone_ws(api_key, client_id, access_token, feed_token)
                            _warm_option_subscriptions()

                    ts = db.now_ist_iso()
                    # Encrypt saved broker secrets at rest; NEVER store Authenticator OTP (totp_secret) on disk.
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', client_id = ?, api_key = ?, api_secret = ?, access_token = ?, feed_token = ?,
                            password_pin = ?, totp_secret = '',
                            feed_latency_ms = ?, margin_available = ?, margin_used = ?, last_verified_at = ?, last_error = '', updated_at = ?
                        WHERE user_id = ? AND broker_code = ?
                        """,
                        (
                            client_id,
                            db.encrypt_secret(api_key),
                            db.encrypt_secret(api_secret),
                            db.encrypt_secret(access_token),
                            db.encrypt_secret(feed_token),
                            db.encrypt_secret(password_pin),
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
                        f"Daily Authenticator OTP verified · {code.upper()} · Margin ₹{margins['margin_available']:,.2f} · RTT {margins['latency_ms']}ms",
                    )
                    conn.commit()
                    deployed_schedules = _process_schedules_after_broker_2fa(conn, user_id)
                    if code == "angelone":
                        market_data._AO_FAIL_COOLDOWN.clear()
                        market_data._CACHE.pop("ao:snapshot", None)
                        market_data._LAST_GOOD_AO_CANDLES.clear()
                        market_data._LAST_GOOD_OPT_SESSIONS.clear()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "broker_code": code,
                            "deployed_schedules": deployed_schedules,
                            "security_status": _get_user_security_status(conn, user_id),
                            **margins,
                        },
                    )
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
                    b_row = db.decrypt_broker_row(
                        conn.execute(
                            "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = ?",
                            (user_id, code),
                        ).fetchone()
                    )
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
                try:
                    compile(code_text, filename or "strategy.py", "exec")
                except SyntaxError as syn_exc:
                    raise ValueError(f"Python syntax error on line {syn_exc.lineno or '?'}: {syn_exc.msg}")
                tf_raw = str(body.get("timeframe", "5m")).lower()
                timeframe = tf_raw if tf_raw in ("3m", "5m", "15m", "1h") else "5m"
                imp_apply_on = str(body.get("apply_on", "BOTH")).upper()
                if imp_apply_on not in ("BOTH", "CE", "PE"):
                    imp_apply_on = "BOTH"
                imp_lots = max(1, min(100, int(body.get("lots", 1) or 1)))
                imp_tgt = max(0.0, float(body.get("target_pts", body.get("target_pct", 20.0)) or 0.0))
                imp_sl = max(0.0, float(body.get("sl_pts", body.get("sl_pct", 10.0)) or 0.0))
                imp_trail_trig = max(0.0, min(500.0, float(body.get("trail_trigger_pts", 0.0) or 0.0)))
                imp_trail_dist = max(0.0, min(500.0, float(body.get("trail_dist_pts", 0.0) or 0.0)))
                imp_max_loss = max(100.0, float(body.get("max_daily_loss", 1000.0) or 1000.0))
                imp_exit = market_data.normalize_hhmm(body.get("force_exit_time", "15:10"), "15:10") or "15:10"
                raw_imp_ntz_s = str(body.get("no_trade_start", "11:00") or "").strip()
                raw_imp_ntz_e = str(body.get("no_trade_end", "12:30") or "").strip()
                imp_ntz_s = market_data.normalize_hhmm(raw_imp_ntz_s, "")
                imp_ntz_e = market_data.normalize_hhmm(raw_imp_ntz_e, "")
                if raw_imp_ntz_s and not imp_ntz_s:
                    raise ValueError("Invalid Skip From time format; use HH:MM (e.g. 11:00)")
                if raw_imp_ntz_e and not imp_ntz_e:
                    raise ValueError("Invalid Skip Until time format; use HH:MM (e.g. 12:30)")
                conn = db.get_conn()
                try:
                    ts = db.now_ist_iso()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO strategies
                        (user_id, slug, name, index_symbol, filename, description, mode, lots,
                         target_pct, sl_pct, target_pts, sl_pts, trail_trigger_pts, trail_dist_pts, apply_on, strike_mode,
                         force_exit_time, max_trades_per_day, no_trade_start, no_trade_end,
                         max_daily_loss, timeframe, code_text, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'PAPER', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            user_id,
                            slug,
                            name,
                            index_symbol if index_symbol in ("NIFTY", "SENSEX") else "NIFTY",
                            filename,
                            str(body.get("description") or "Custom imported Python strategy"),
                            imp_lots,
                            imp_tgt,
                            imp_sl,
                            imp_tgt,
                            imp_sl,
                            imp_trail_trig,
                            imp_trail_dist,
                            imp_apply_on,
                            market_data.format_strike_mode(
                                *market_data.parse_strike_mode(str(body.get("strike_mode", "ITM1_915")), slug)
                            ),
                            imp_exit,
                            min(2, max(1, int(body.get("max_trades_per_day", 2) or 2))),
                            imp_ntz_s,
                            imp_ntz_e,
                            imp_max_loss,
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

            if path == "/api/strategies/deploy-live-paper":
                conn = db.get_conn()
                try:
                    self._send_json(200, _deploy_all_live_paper(conn, user_id))
                finally:
                    conn.close()
                return

            if path == "/api/schedules":
                v = _validate_schedule_payload(body)
                ts = db.now_ist_iso()
                conn = db.get_conn()
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO schedules
                        (user_id, name, time_hhmm, weekdays_json, enabled, auto_daily_login, deploy_mode, strategy_slugs_json, enable_auto_engine, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            user_id,
                            v["name"],
                            v["time_hhmm"],
                            json.dumps(v["weekdays"]),
                            1 if v["enabled"] else 0,
                            1 if v["auto_daily_login"] else 0,
                            v["deploy_mode"],
                            json.dumps(v["strategy_slugs"]),
                            1 if v["enable_auto_engine"] else 0,
                            ts,
                            ts,
                        ),
                    )
                    new_id = cur.lastrowid
                    db.add_log(
                        conn,
                        user_id,
                        "INFO",
                        "schedule",
                        f"Created schedule '{v['name']}' at {v['time_hhmm']} IST ({','.join(v['weekdays'])}) · {v['deploy_mode']}",
                    )
                    conn.commit()
                    created_row = conn.execute("SELECT * FROM schedules WHERE id = ?", (new_id,)).fetchone()
                    listing = _list_schedules_with_summary(conn, user_id)
                    self._send_json(201, {"schedule": _serialize_schedule(created_row), **listing})
                finally:
                    conn.close()
                return

            m_sched_run = re.match(r"^/api/schedules/(\d+)/run$", path)
            if m_sched_run:
                sched_id = int(m_sched_run.group(1))
                conn = db.get_conn()
                try:
                    row = conn.execute(
                        "SELECT * FROM schedules WHERE id = ? AND user_id = ?",
                        (sched_id, user_id),
                    ).fetchone()
                    if not row:
                        self._send_json(404, {"error": "Schedule not found"})
                        return
                    outcome = _execute_schedule(conn, user_id, row, manual=True)
                    listing = _list_schedules_with_summary(conn, user_id)
                    self._send_json(200, {**outcome, **listing})
                finally:
                    conn.close()
                return

            m_scan = re.match(r"^/api/strategies/([a-z0-9_-]+)/scan$", path)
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
                raw_bt_trig = body.get("trail_trigger_pts", st["trail_trigger_pts"] if (st and "trail_trigger_pts" in st.keys() and st["trail_trigger_pts"] is not None) else None)
                raw_bt_dist = body.get("trail_dist_pts", st["trail_dist_pts"] if (st and "trail_dist_pts" in st.keys() and st["trail_dist_pts"] is not None) else None)
                result = market_data.run_backtest(
                    strategy_slug=slug,
                    index_symbol=str(body.get("index_symbol", st["index_symbol"] if st else "NIFTY")),
                    period=str(body.get("period", "1M")),
                    target_pts=float(body.get("target_pts", st["target_pts"] if st else 20.0)),
                    sl_pts=float(body.get("sl_pts", st["sl_pts"] if st else 10.0)),
                    lots=int(body.get("lots", st["lots"] if st else 1)),
                    slippage_pts=float(body.get("slippage_pts", 0.5)),
                    brokerage_per_order=float(body.get("brokerage_per_order", 20.0)),
                    max_trades_per_day=int(body.get("max_trades_per_day", st["max_trades_per_day"] if st else 2)),
                    no_trade_start=market_data.normalize_hhmm(body.get("no_trade_start", st["no_trade_start"] if (st and st["no_trade_start"] is not None) else "11:00"), ""),
                    no_trade_end=market_data.normalize_hhmm(body.get("no_trade_end", st["no_trade_end"] if (st and st["no_trade_end"] is not None) else "12:30"), ""),
                    force_exit_time=market_data.normalize_hhmm(body.get("force_exit_time", st["force_exit_time"] if st else "15:10"), "15:10") or "15:10",
                    max_daily_loss=float(body.get("max_daily_loss", st["max_daily_loss"] if st else 1000.0)),
                    apply_on=str(body.get("apply_on", st["apply_on"] if st else "BOTH")),
                    code_text=st["code_text"] if st else None,
                    timeframe=str(body.get("timeframe", st["timeframe"] if st else "5m")),
                    strike_mode=str(body.get("strike_mode", st["strike_mode"] if st else "ITM1_915")),
                    trail_trigger_pts=max(0.0, min(500.0, float(raw_bt_trig or 0.0))) if raw_bt_trig is not None else None,
                    trail_dist_pts=max(0.0, min(500.0, float(raw_bt_dist or 0.0))) if raw_bt_dist is not None else None,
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
            user = self._require_user(require_csrf=True)
            if not user:
                return
            user_id = user["id"]
            body = self._read_json()

            m_st = re.match(r"^/api/strategies/([a-z0-9_-]+)$", path)
            if m_st:
                slug = m_st.group(1)
                conn = db.get_conn()
                try:
                    st = conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone()
                    if not st:
                        self._send_json(404, {"error": "Strategy not found"})
                        return
                    mode = str(body.get("mode", st["mode"])).upper()
                    if mode not in ("LIVE", "PAPER", "LIVE_PAPER", "PAUSED"):
                        raise ValueError("Strategy mode must be LIVE, LIVE_PAPER, PAPER, or PAUSED")
                    if mode in ("LIVE", "LIVE_PAPER") and st["mode"] not in ("LIVE", "LIVE_PAPER"):
                        _ensure_daily_broker_sessions(conn, user_id)
                        conn_broker = conn.execute(
                            "SELECT broker_code FROM broker_connections WHERE user_id = ? AND status = 'CONNECTED' AND access_token != '' LIMIT 1",
                            (user_id,),
                        ).fetchone()
                        if not conn_broker:
                            raise ValueError("No broker API is connected for today. Connect Angel One, Zerodha, or Dhan in Brokers before switching to LIVE or LIVE + PAPER.")
                    lots = max(1, min(100, int(body.get("lots", st["lots"]))))
                    target_pts = max(0.0, float(body.get("target_pts", st["target_pts"] if st["target_pts"] is not None else 20.0)))
                    sl_pts = max(0.0, float(body.get("sl_pts", st["sl_pts"] if st["sl_pts"] is not None else 10.0)))
                    existing_trail_trig = float(st["trail_trigger_pts"]) if ("trail_trigger_pts" in st.keys() and st["trail_trigger_pts"] is not None) else 0.0
                    existing_trail_dist = float(st["trail_dist_pts"]) if ("trail_dist_pts" in st.keys() and st["trail_dist_pts"] is not None) else 0.0
                    trail_trigger_pts = max(0.0, min(500.0, float(body.get("trail_trigger_pts", existing_trail_trig) or 0.0)))
                    trail_dist_pts = max(0.0, min(500.0, float(body.get("trail_dist_pts", existing_trail_dist) or 0.0)))
                    target_pct = max(0.0, float(body.get("target_pct", target_pts)))
                    sl_pct = max(0.0, float(body.get("sl_pct", sl_pts)))
                    apply_on = str(body.get("apply_on", st["apply_on"] or "BOTH")).upper()
                    if apply_on not in ("BOTH", "CE", "PE"):
                        apply_on = "BOTH"
                    raw_strike_mode = str(body.get("strike_mode", st["strike_mode"] or ("DELTA_15" if slug in market_data.IRON_CONDOR_SLUGS else "ITM1_915")))
                    if slug in market_data.IRON_CONDOR_SLUGS:
                        delta_v = int(round(market_data.parse_iron_condor_delta(raw_strike_mode) * 100))
                        strike_mode = f"DELTA_{delta_v}"
                        itm_d = 1
                    else:
                        itm_d, sm_anchor = market_data.parse_strike_mode(raw_strike_mode, slug)
                        strike_mode = market_data.format_strike_mode(itm_d, sm_anchor)
                    raw_exit = body.get("force_exit_time", st["force_exit_time"] or "15:10")
                    force_exit_time = market_data.normalize_hhmm(raw_exit, "")
                    if not force_exit_time:
                        if str(raw_exit or "").strip():
                            raise ValueError("Invalid Auto-Exit time format; use HH:MM (e.g. 15:10)")
                        force_exit_time = "15:10"
                    max_trades_per_day = min(2, max(1, int(body.get("max_trades_per_day", st["max_trades_per_day"] or 2) or 2)))
                    raw_ntz_s = body.get("no_trade_start", st["no_trade_start"] if st["no_trade_start"] is not None else "11:00")
                    raw_ntz_e = body.get("no_trade_end", st["no_trade_end"] if st["no_trade_end"] is not None else "12:30")
                    no_trade_start = market_data.normalize_hhmm(raw_ntz_s, "")
                    no_trade_end = market_data.normalize_hhmm(raw_ntz_e, "")
                    if str(raw_ntz_s or "").strip() and not no_trade_start:
                        raise ValueError("Invalid Skip From time format; use HH:MM (e.g. 11:00)")
                    if str(raw_ntz_e or "").strip() and not no_trade_end:
                        raise ValueError("Invalid Skip Until time format; use HH:MM (e.g. 12:30)")
                    if bool(no_trade_start) != bool(no_trade_end):
                        raise ValueError("Enter both Skip From and Skip Until times, or leave both empty to disable skip hours.")
                    max_daily_loss = max(100.0, float(body.get("max_daily_loss", st["max_daily_loss"] or 1000.0)))
                    index_symbol = str(body.get("index_symbol", st["index_symbol"])).upper()
                    if index_symbol not in ("NIFTY", "SENSEX"):
                        index_symbol = st["index_symbol"]
                    tf_raw = str(body.get("timeframe", st["timeframe"] or "5m")).lower()
                    timeframe = tf_raw if tf_raw in ("3m", "5m", "15m", "1h") else (st["timeframe"] or "5m")
                    name_clean = str(body.get("name", st["name"]) or st["name"]).strip()[:80] or st["name"]
                    desc_clean = str(body.get("description", st["description"]) or st["description"]).strip()[:400]
                    code_text = str(body.get("code_text", st["code_text"]))
                    if "code_text" in body:
                        try:
                            compile(code_text, st["filename"] or f"{slug}.py", "exec")
                        except SyntaxError as syn_exc:
                            raise ValueError(f"Python syntax error on line {syn_exc.lineno or '?'}: {syn_exc.msg}")

                    conn.execute(
                        """
                        UPDATE strategies
                        SET name = ?, description = ?, mode = ?, lots = ?, target_pct = ?, sl_pct = ?, target_pts = ?, sl_pts = ?,
                            trail_trigger_pts = ?, trail_dist_pts = ?, apply_on = ?, strike_mode = ?, force_exit_time = ?,
                            max_trades_per_day = ?, no_trade_start = ?, no_trade_end = ?, max_daily_loss = ?,
                            index_symbol = ?, timeframe = ?, code_text = ?, updated_at = ?
                        WHERE user_id = ? AND slug = ?
                        """,
                        (
                            name_clean, desc_clean, mode, lots, target_pct, sl_pct, target_pts, sl_pts,
                            trail_trigger_pts, trail_dist_pts, apply_on, strike_mode, force_exit_time,
                            max_trades_per_day, no_trade_start, no_trade_end, max_daily_loss,
                            index_symbol, timeframe, code_text, db.now_ist_iso(), user_id, slug,
                        ),
                    )
                    itm_lbl = "ATM" if itm_d == 0 else f"ITM{itm_d}"
                    trail_lbl = (
                        f" · Trail +{trail_trigger_pts:g}" + (f" (Peak-{trail_dist_pts:g})" if trail_dist_pts > 0 else " (BE+2)")
                        if trail_trigger_pts > 0
                        else (" · Trail Auto R" if slug in market_data.PLAYBOOK_5M_SLUGS else " · Trail Off")
                    )
                    log_summary = (
                        f"Strategy updated · mode {mode} · {strike_mode} · {lots} lot(s) · TGT {target_pts:.0f}% Credit · Cap ₹{max_daily_loss:,.0f} · Exit {force_exit_time}"
                        if slug in market_data.IRON_CONDOR_SLUGS
                        else (
                            f"Strategy updated · mode {mode} · {itm_lbl} · {lots} lot(s) · TGT {('1:2R' if market_data.playbook_r_multiple(slug) >= 2.0 else '1.5R') if target_pts <= 0 else f'+{target_pts:.0f} pts'} · SL {'Swing Low' if sl_pts <= 0 else f'-{sl_pts:.0f} pts'}{trail_lbl} · Exit {force_exit_time}"
                            if slug in market_data.PLAYBOOK_5M_SLUGS
                            else f"Strategy updated · mode {mode} · {itm_lbl} · {lots} lot(s) · TGT +{target_pts:.0f} pts · SL -{sl_pts:.0f} pts{trail_lbl} · Exit {force_exit_time}"
                        )
                    )
                    db.add_log(
                        conn,
                        user_id,
                        "INFO",
                        slug,
                        log_summary,
                    )
                    conn.commit()
                    updated = dict(conn.execute("SELECT * FROM strategies WHERE user_id = ? AND slug = ?", (user_id, slug)).fetchone())
                    self._send_json(200, {"strategy": updated})
                finally:
                    conn.close()
                return

            m_sched = re.match(r"^/api/schedules/(\d+)$", path)
            if m_sched:
                sched_id = int(m_sched.group(1))
                conn = db.get_conn()
                try:
                    existing = conn.execute(
                        "SELECT * FROM schedules WHERE id = ? AND user_id = ?",
                        (sched_id, user_id),
                    ).fetchone()
                    if not existing:
                        self._send_json(404, {"error": "Schedule not found"})
                        return
                    v = _validate_schedule_payload(body, existing=existing)
                    ts = db.now_ist_iso()
                    conn.execute(
                        """
                        UPDATE schedules
                        SET name = ?, time_hhmm = ?, weekdays_json = ?, enabled = ?, auto_daily_login = ?,
                            deploy_mode = ?, strategy_slugs_json = ?, enable_auto_engine = ?, updated_at = ?
                        WHERE id = ? AND user_id = ?
                        """,
                        (
                            v["name"],
                            v["time_hhmm"],
                            json.dumps(v["weekdays"]),
                            1 if v["enabled"] else 0,
                            1 if v["auto_daily_login"] else 0,
                            v["deploy_mode"],
                            json.dumps(v["strategy_slugs"]),
                            1 if v["enable_auto_engine"] else 0,
                            ts,
                            sched_id,
                            user_id,
                        ),
                    )
                    db.add_log(
                        conn,
                        user_id,
                        "INFO",
                        "schedule",
                        f"Updated schedule '{v['name']}' · {'ON' if v['enabled'] else 'OFF'} · {v['time_hhmm']} IST",
                    )
                    conn.commit()
                    updated_row = conn.execute("SELECT * FROM schedules WHERE id = ?", (sched_id,)).fetchone()
                    listing = _list_schedules_with_summary(conn, user_id)
                    self._send_json(200, {"schedule": _serialize_schedule(updated_row), **listing})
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
            user = self._require_user(require_csrf=True)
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
                    conn.execute("DELETE FROM positions WHERE user_id = ? AND strategy_slug = ?", (user_id, slug))
                    conn.execute("DELETE FROM orders WHERE user_id = ? AND strategy_slug = ?", (user_id, slug))
                    conn.execute("DELETE FROM logs WHERE user_id = ? AND source = ?", (user_id, slug))
                    conn.execute(
                        "INSERT OR IGNORE INTO deleted_strategies (user_id, slug, deleted_at) VALUES (?, ?, ?)",
                        (user_id, slug, db.now_ist_iso()),
                    )
                    conn.commit()
                    self._send_json(200, {"ok": True, "slug": slug, "name": st["name"]})
                finally:
                    conn.close()
                return

            m_sched_del = re.match(r"^/api/schedules/(\d+)$", path)
            if m_sched_del:
                sched_id = int(m_sched_del.group(1))
                conn = db.get_conn()
                try:
                    existing = conn.execute(
                        "SELECT id, name FROM schedules WHERE id = ? AND user_id = ?",
                        (sched_id, user_id),
                    ).fetchone()
                    if not existing:
                        self._send_json(404, {"error": "Schedule not found"})
                        return
                    conn.execute("DELETE FROM schedules WHERE id = ? AND user_id = ?", (sched_id, user_id))
                    db.add_log(conn, user_id, "INFO", "schedule", f"Deleted schedule '{existing['name']}'")
                    conn.commit()
                    listing = _list_schedules_with_summary(conn, user_id)
                    self._send_json(200, {"ok": True, "id": sched_id, **listing})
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
    so real average fill prices and rejections stay synchronized (both entry BUY
    and exit SELL orders), and auto-chases pending LIMIT orders.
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
    now_ts = time.time()
    fast_until = _LIVE_FAST_RECONCILE_UNTIL.get(user_id, 0.0)
    if (not open_live) and (now_ts >= fast_until):
        has_pending_orders = conn.execute(
            """
            SELECT 1 FROM orders
            WHERE user_id = ? AND mode = 'LIVE'
              AND UPPER(status) IN ('OPEN', 'PENDING', 'SUBMITTED', 'VALIDATION PENDING', 'PUT ORDER REQ RECEIVED', 'MODIFY VALIDATION PENDING')
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if not has_pending_orders:
            return

    today = db.now_ist().strftime("%Y-%m-%d")
    for raw_b in b_rows:
        b_row = db.decrypt_broker_row(raw_b) or dict(raw_b)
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
                "SELECT * FROM orders WHERE user_id = ? AND broker_code = ? AND mode = 'LIVE' ORDER BY id DESC LIMIT 25",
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
                            rebased_sl = round(max(0.05, avg_px - max(0.0, old_px - s_p)), 2) if s_p > 0 else 0.0
                            new_s = (
                                s_p
                                if (lo["strategy_slug"] in ("orb_30m", "orb_30m_adx") or (s_p > 0 and s_p >= old_px))
                                else rebased_sl
                            )
                            conn.execute(
                                "UPDATE positions SET entry_price = ?, target_price = ?, sl_price = ? WHERE id = ?",
                                (avg_px, new_t, new_s, open_match["id"]),
                            )
                    elif lo["side"] == "SELL" and str(lo["created_at"] or "")[:10] == today:
                        closed_match = conn.execute(
                            """
                            SELECT * FROM positions
                            WHERE user_id = ? AND strategy_slug = ? AND broker_code = ? AND mode = 'LIVE'
                              AND status = 'CLOSED' AND session_date = ? AND contract_symbol = ? AND side = 'BUY'
                              AND exit_reason NOT LIKE 'BROKER_%'
                            ORDER BY id DESC LIMIT 1
                            """,
                            (user_id, lo["strategy_slug"], code, today, lo["contract_symbol"]),
                        ).fetchone()
                        if closed_match:
                            c_entry = float(closed_match["entry_price"])
                            c_qty = int(closed_match["qty"])
                            c_chg = signed_leg_charges("BUY", c_entry, avg_px, c_qty)
                            c_net = round(signed_leg_pnl("BUY", c_entry, avg_px, c_qty) - c_chg, 2)
                            conn.execute(
                                "UPDATE positions SET ltp = ?, exit_price = ?, realized_pnl = ?, charges = ? WHERE id = ?",
                                (avg_px, avg_px, c_net, c_chg, closed_match["id"]),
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
                    elif lo["side"] == "SELL" and str(lo["created_at"] or "")[:10] == today:
                        prem_closed = conn.execute(
                            """
                            SELECT id, exit_time FROM positions
                            WHERE user_id = ? AND strategy_slug = ? AND broker_code = ? AND mode = 'LIVE'
                              AND status = 'CLOSED' AND session_date = ? AND contract_symbol = ?
                              AND side = 'BUY' AND qty = ? AND exit_reason NOT LIKE 'BROKER_%'
                            ORDER BY id DESC LIMIT 1
                            """,
                            (user_id, lo["strategy_slug"], code, today, lo["contract_symbol"], int(lo["qty"])),
                        ).fetchone()
                        if prem_closed:
                            conn.execute(
                                """
                                UPDATE positions
                                SET status = 'OPEN', exit_price = 0.0, exit_time = '', exit_reason = '', realized_pnl = 0.0, charges = 0.0
                                WHERE id = ?
                                """,
                                (prem_closed["id"],),
                            )
                            _LIVE_FAST_RECONCILE_UNTIL[user_id] = now_ts + 15.0
                    db.add_log(
                        conn,
                        user_id,
                        "ERROR" if lo["side"] == "SELL" else "WARN",
                        lo["strategy_slug"],
                        f"[{code.upper()}] {lo['side']} Order #{oid} {b_status}: {rej_text}",
                    )
                elif (
                    lo["side"] in ("BUY", "SELL")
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
                            buf_c = _live_aggressive_buffer(cur_ltp)
                            chase_px = (
                                _round_tick_05(cur_ltp + buf_c)
                                if lo["side"] == "BUY"
                                else _round_tick_05(max(0.05, cur_ltp - buf_c))
                            )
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
                                f"[{code.upper()}] Auto-chased pending {lo['side']} #{oid} -> Limit ₹{chase_px:.2f}",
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
    Evaluates ALL active (PAPER/LIVE/LIVE_PAPER) strategies for a user with auto_engine_enabled=1.
    Returns count of new orders placed.
    """
    if not market_open:
        return 0
    strategies = conn.execute(
        "SELECT * FROM strategies WHERE user_id = ? AND mode IN ('PAPER', 'LIVE', 'LIVE_PAPER') ORDER BY CASE WHEN mode IN ('LIVE', 'LIVE_PAPER') THEN 0 ELSE 1 END, id ASC",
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
        ntz_start = st["no_trade_start"] if st["no_trade_start"] is not None else "11:00"
        ntz_end = st["no_trade_end"] if st["no_trade_end"] is not None else "12:30"
        force_exit_time = market_data.normalize_hhmm(st["force_exit_time"], "15:10") or "15:10"
        if market_data.is_in_no_trade_zone(now_hm, ntz_start, ntz_end):
            continue
        if now_hm >= force_exit_time:
            continue

        today_pos = conn.execute(
            "SELECT * FROM positions WHERE user_id = ? AND strategy_slug = ? AND session_date = ? ORDER BY id ASC",
            (user_id, slug, today),
        ).fetchall()
        max_trades = min(2, max(1, int(st["max_trades_per_day"] or 2)))
        is_condor = slug in market_data.IRON_CONDOR_SLUGS
        st_tf = st["timeframe"] or "5m"
        max_loss = float(st["max_daily_loss"] or (5000.0 if is_condor else 1000.0))

        exec_modes = _mode_execution_list(st["mode"])
        eligible_modes: list[str] = []
        for em in exec_modes:
            mode_pos = [p for p in today_pos if str(p["mode"] or "PAPER").upper() == em]
            if is_condor:
                any_open_condor = conn.execute(
                    "SELECT 1 FROM positions WHERE user_id = ? AND strategy_slug = ? AND mode = ? AND status = 'OPEN' LIMIT 1",
                    (user_id, slug, em),
                ).fetchone()
                if any_open_condor:
                    continue
            allowed_today, _ = market_data.can_open_strategy_trade_today([dict(p) for p in mode_pos], max_trades)
            if not allowed_today:
                continue
            if _in_same_candle_as_closed_trade(mode_pos, st_tf, now_hm, today):
                continue
            daily_realized = sum(float(p["realized_pnl"]) for p in mode_pos if p["status"] == "CLOSED")
            if daily_realized <= -abs(max_loss):
                continue
            eligible_modes.append(em)

        if not eligible_modes:
            continue

        is_renko = slug in market_data.RENKO_BUILTIN_SLUGS
        is_playbook = slug in market_data.PLAYBOOK_5M_SLUGS
        st_target_pts = (
            0.0
            if is_renko
            else (
                (float(st["target_pts"]) if (st["target_pts"] is not None and float(st["target_pts"]) > 0) else 0.0)
                if is_playbook
                else (
                    float(st["target_pts"])
                    if st["target_pts"] is not None and float(st["target_pts"]) > 0
                    else (45.0 if is_condor else (30.0 if slug in ("orb_30m", "orb_30m_adx") else (24.0 if slug in ("spot_orb_30m", "spot_orb_30m_adx", "orb_1hr") else 20.0)))
                )
            )
        )
        st_sl_pts = (
            0.0
            if (is_renko or is_condor)
            else (
                (float(st["sl_pts"]) if (st["sl_pts"] is not None and float(st["sl_pts"]) > 0) else 0.0)
                if is_playbook
                else (float(st["sl_pts"]) if st["sl_pts"] is not None else 10.0)
            )
        )
        default_sm = "DELTA_15" if is_condor else ("ATM_915" if is_playbook else "ITM1_915")
        any_mode_pos = [p for p in today_pos if str(p["mode"] or "PAPER").upper() in eligible_modes]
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
                    "lots": st["lots"] or 1,
                    "allow_active_streak": is_renko and len(any_mode_pos) == 0,
                },
                timeframe=st["timeframe"] or "5m",
                strike_mode=st["strike_mode"] or default_sm,
                user_id=user_id,
            )
        except Exception as scan_exc:
            db.add_log(conn, user_id, "ERROR", slug, f"[AUTO-ENGINE] Scan error: {scan_exc}")
            continue
        if not scan_res.get("triggered") or not scan_res.get("chosen"):
            blocked_msg = str(scan_res.get("blocked_reason") or "").strip()
            if blocked_msg and "Waiting 2s" not in blocked_msg and "Waiting for first Angel One" not in blocked_msg:
                now_log_ts = time.time()
                log_key = (user_id, slug)
                if (now_log_ts - _BLOCKED_FEED_LOG_TS.get(log_key, 0.0)) >= 300.0:
                    _BLOCKED_FEED_LOG_TS[log_key] = now_log_ts
                    db.add_log(conn, user_id, "WARN", slug, f"[AUTO-ENGINE] Signal skipped: {blocked_msg}")
            continue

        chosen = scan_res["chosen"]
        src_lbl = str(chosen.get("data_source") or scan_res.get("data_source") or "live")
        trig_hm = str(chosen.get("trigger_bar_hhmm") or "")
        trig_cl = chosen.get("trigger_bar_close")
        trig_audit = f" · src={src_lbl}" + (f" · bar {trig_hm} close={trig_cl}" if trig_hm else "")
        db.add_log(
            conn,
            user_id,
            "SIGNAL",
            slug,
            f"[AUTO-ENGINE] [{'+'.join(eligible_modes)}] {chosen['contract_symbol']} · {chosen['reason']}{trig_audit}",
        )
        for em in eligible_modes:
            is_live_mode = em == "LIVE"
            buf_pts = _live_aggressive_buffer(float(chosen["ltp"])) if is_live_mode else 0.50
            try:
                if is_condor:
                    _place_iron_condor_order_group(
                        conn,
                        user_id,
                        st,
                        scan_res,
                        live_broker,
                        exec_mode=em,
                        enforce_market_hours=False,
                    )
                else:
                    order_payload = {
                        "mode": em,
                        "broker_code": "paper" if em == "PAPER" else live_broker,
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
                    if chosen.get("sl_mode") is not None:
                        order_payload["sl_mode"] = chosen.get("sl_mode")
                    if chosen.get("sl_candle_low") is not None:
                        order_payload["sl_candle_low"] = float(chosen["sl_candle_low"])
                    if chosen.get("target_price") is not None and float(chosen.get("target_price") or 0.0) > 0:
                        order_payload["target_price"] = round(max(0.05, float(chosen["target_price"])), 2)
                    _place_order_core(
                        conn,
                        user_id,
                        order_payload,
                    )
                conn.commit()
                placed += 1
            except Exception as exc:
                db.add_log(conn, user_id, "ERROR", slug, f"[AUTO-ENGINE] [{em}] Entry skipped: {exc}")
                conn.commit()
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
        for offset in range(-6, 7):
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
            row = db.decrypt_broker_row(
                conn.execute(
                    "SELECT api_key, client_id, access_token, feed_token FROM broker_connections WHERE broker_code = 'angelone' AND status = 'CONNECTED' AND access_token != '' LIMIT 1"
                ).fetchone()
            )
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
    last_schedule_ts = 0.0
    last_prune_date = ""
    while True:
        market_open = False
        try:
            now_ts = time.time()
            now_dt_ist = db.now_ist()
            now_hm = now_dt_ist.strftime("%H:%M")
            today = now_dt_ist.strftime("%Y-%m-%d")
            market_open, _ = market_data.is_indian_market_open()
            scan_interval = 0.25 if market_open else 5.0
            run_scan = (now_ts - last_scan_ts) >= scan_interval
            run_daily_broker = (now_ts - last_daily_broker_ts) >= 60.0
            run_warm = market_open and (now_ts - last_warm_ts) >= 24.0
            run_schedules = (now_ts - last_schedule_ts) >= 5.0
            run_prune = (not market_open) and (last_prune_date != today)
            if run_scan:
                last_scan_ts = now_ts
            if run_daily_broker:
                last_daily_broker_ts = now_ts
            if run_warm:
                last_warm_ts = now_ts
                _warm_option_subscriptions()
                _prewarm_live_broker_sockets()
            if run_schedules:
                last_schedule_ts = now_ts

            conn = db.get_conn()
            try:
                users = conn.execute("SELECT id, auto_engine_enabled FROM users").fetchall()
                any_reconciled = False
                for u in users:
                    uid = u["id"]
                    if run_schedules:
                        _process_due_schedules(conn, uid, now_dt=now_dt_ist)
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
                if run_prune:
                    db.prune_storage(conn)
                    last_prune_date = today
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
        raise ValueError("Strategy is PAUSED. Switch to PAPER, LIVE, or LIVE + PAPER before running a signal scan.")

    _mark_to_market_paper_positions(conn, user_id)
    today = db.now_ist().strftime("%Y-%m-%d")
    today_pos = conn.execute(
        "SELECT * FROM positions WHERE user_id = ? AND strategy_slug = ? AND session_date = ? ORDER BY id ASC",
        (user_id, slug, today),
    ).fetchall()
    max_trades = min(2, max(1, int(st["max_trades_per_day"] or 2)))
    max_loss = float(st["max_daily_loss"] or 1000.0)
    ntz_start = st["no_trade_start"] if st["no_trade_start"] is not None else "11:00"
    ntz_end = st["no_trade_end"] if st["no_trade_end"] is not None else "12:30"
    force_exit_time = market_data.normalize_hhmm(st["force_exit_time"], "15:10") or "15:10"
    apply_on = st["apply_on"] or "BOTH"

    force_paper = bool(body.get("force_execute", False))
    exec_modes = _mode_execution_list(st["mode"], force_paper=force_paper)
    now_hm_scan = db.now_ist().strftime("%H:%M")
    is_condor_scan = slug in market_data.IRON_CONDOR_SLUGS

    if force_paper:
        eligible_modes = ["PAPER"]
    else:
        eligible_modes = []
        skip_reasons: list[tuple[str, str]] = []
        for em in exec_modes:
            mode_pos = [p for p in today_pos if str(p["mode"] or "PAPER").upper() == em]
            if is_condor_scan:
                any_open_condor = conn.execute(
                    "SELECT 1 FROM positions WHERE user_id = ? AND strategy_slug = ? AND mode = ? AND status = 'OPEN' LIMIT 1",
                    (user_id, slug, em),
                ).fetchone()
                if any_open_condor:
                    skip_reasons.append(("INFO", f"[{em}] Open Iron Condor position already active"))
                    continue
            allowed_today, rule_msg = market_data.can_open_strategy_trade_today(
                [dict(p) for p in mode_pos],
                max_trades,
            )
            if not allowed_today:
                skip_reasons.append(("INFO" if "Target" in rule_msg else "WARN", f"[{em}] {rule_msg}"))
                continue
            daily_realized = sum(float(p["realized_pnl"]) for p in mode_pos if p["status"] == "CLOSED")
            if daily_realized <= -abs(max_loss):
                skip_reasons.append(("WARN", f"[{em}] Max daily loss limit (₹{max_loss:,.0f}) reached ({daily_realized:,.2f})"))
                continue
            if _in_same_candle_as_closed_trade(mode_pos, st["timeframe"] or "5m", now_hm_scan, today):
                skip_reasons.append(("INFO", f"[{em}] Waiting for next {st['timeframe'] or '5m'} candle after previous SL exit before evaluating 2nd setup"))
                continue
            eligible_modes.append(em)

        if not eligible_modes:
            lvl, msg = skip_reasons[0] if skip_reasons else ("INFO", "No active mode eligible for entry")
            db.add_log(conn, user_id, lvl, slug, msg)
            conn.commit()
            return 200, {"triggered": False, "market_open": True, "message": msg}

    idx = st["index_symbol"]
    tf = st["timeframe"] or "5m"
    is_playbook_scan = slug in market_data.PLAYBOOK_5M_SLUGS
    strike_mode = st["strike_mode"] or ("DELTA_15" if is_condor_scan else ("ATM_915" if is_playbook_scan else "ITM1_915"))
    is_renko_scan = slug in market_data.RENKO_BUILTIN_SLUGS
    st_target_pts = (
        0.0
        if is_renko_scan
        else (
            (float(st["target_pts"]) if (st["target_pts"] is not None and float(st["target_pts"]) > 0) else 0.0)
            if is_playbook_scan
            else (
                float(st["target_pts"])
                if st["target_pts"] is not None and float(st["target_pts"]) > 0
                else (45.0 if is_condor_scan else (30.0 if slug in ("orb_30m", "orb_30m_adx") else (24.0 if slug in ("spot_orb_30m", "spot_orb_30m_adx", "orb_1hr") else 20.0)))
            )
        )
    )
    st_sl_pts = (
        0.0
        if (is_renko_scan or is_condor_scan)
        else (
            (float(st["sl_pts"]) if (st["sl_pts"] is not None and float(st["sl_pts"]) > 0) else 0.0)
            if is_playbook_scan
            else (float(st["sl_pts"]) if st["sl_pts"] is not None else 10.0)
        )
    )
    any_mode_pos = [p for p in today_pos if str(p["mode"] or "PAPER").upper() in eligible_modes]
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
            "lots": st["lots"] or 1,
            "allow_active_streak": is_renko_scan and len(any_mode_pos) == 0,
        },
        timeframe=tf,
        strike_mode=strike_mode,
        user_id=user_id,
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
        strike_lbl = "ATM" if itm_d == 0 else f"ITM{itm_d}"
        sel_ce = scan_res.get("selected_ce", scan_res["itm1_ce"])
        sel_pe = scan_res.get("selected_pe", scan_res["itm1_pe"])
        blocked_reason = str(scan_res.get("blocked_reason") or "").strip()
        msg = (
            blocked_reason
            if blocked_reason
            else (
                f"Live scan {idx} ({tf}) · 15Δ Short {sel_pe} PE / {sel_ce} CE (Spot {scan_res['spot']:.2f}) · Waiting for entry window / >= 1.5 DTE"
                if is_condor_scan
                else f"Live scan {idx} ({tf}) ({anchor_lbl} spot {anchor_px:.2f} · {strike_lbl} {sel_ce} CE / {sel_pe} PE) · No entry trigger"
            )
        )
        db.add_log(conn, user_id, "WARN" if blocked_reason else "INFO", slug, msg)
        conn.commit()
        return 200, {"triggered": False, "market_open": True, "spot": scan_res["spot"], "message": msg}

    chosen = scan_res["chosen"]
    primary_row = conn.execute(
        "SELECT broker_code FROM broker_connections WHERE user_id = ? ORDER BY status = 'CONNECTED' DESC, is_primary DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    live_broker = primary_row["broker_code"] if primary_row else "angelone"

    src_lbl = str(chosen.get("data_source") or scan_res.get("data_source") or "live")
    trig_hm = str(chosen.get("trigger_bar_hhmm") or "")
    trig_cl = chosen.get("trigger_bar_close")
    trig_audit = f" · src={src_lbl}" + (f" · bar {trig_hm} close={trig_cl}" if trig_hm else "")
    db.add_log(
        conn,
        user_id,
        "SIGNAL",
        slug,
        f"[{'+'.join(eligible_modes)}] {chosen['contract_symbol']} · {chosen['reason']}{trig_audit}",
    )
    placed_orders = []
    modes_executed: list[str] = []
    leg_errors: list[str] = []
    for em in eligible_modes:
        is_live_scan = em == "LIVE"
        scan_buf = _live_aggressive_buffer(float(chosen["ltp"])) if is_live_scan else 0.50
        aggressive_limit_price = _round_tick_05(float(chosen["ltp"]) + scan_buf)
        try:
            if is_condor_scan:
                order_res = _place_iron_condor_order_group(
                    conn,
                    user_id,
                    st,
                    scan_res,
                    live_broker,
                    exec_mode=em,
                    enforce_market_hours=True,
                )
            else:
                scan_order_payload = {
                    "mode": em,
                    "broker_code": "paper" if em == "PAPER" else live_broker,
                    "strategy_slug": slug,
                    "index_symbol": idx,
                    "strike": chosen["strike"],
                    "option_type": chosen["option_type"],
                    "side": "BUY",
                    "order_type": "LIMIT",
                    "price": aggressive_limit_price if force_paper else 0.0,
                    "limit_buffer": scan_buf,
                    "lots": st["lots"],
                    "target_pts": st_target_pts,
                    "sl_pts": st_sl_pts,
                }
                if chosen.get("sl_price") is not None and float(chosen.get("sl_price") or 0.0) > 0:
                    scan_order_payload["sl_price"] = round(max(0.05, float(chosen["sl_price"])), 2)
                if chosen.get("sl_mode") is not None:
                    scan_order_payload["sl_mode"] = chosen.get("sl_mode")
                if chosen.get("sl_candle_low") is not None:
                    scan_order_payload["sl_candle_low"] = float(chosen["sl_candle_low"])
                if chosen.get("target_price") is not None and float(chosen.get("target_price") or 0.0) > 0:
                    scan_order_payload["target_price"] = round(max(0.05, float(chosen["target_price"])), 2)
                order_res = _place_order_core(
                    conn,
                    user_id,
                    scan_order_payload,
                    enforce_market_hours=True,
                )
            conn.commit()
            placed_orders.append(order_res)
            modes_executed.append(em)
        except Exception as leg_exc:
            leg_errors.append(f"[{em}] {leg_exc}")
            db.add_log(conn, user_id, "ERROR", slug, f"[{em}] Scan entry failed: {leg_exc}")
            conn.commit()

    if not placed_orders and leg_errors:
        raise RuntimeError("; ".join(leg_errors))

    return 200, {
        "triggered": True,
        "market_open": True,
        "mode": st["mode"],
        "modes_executed": modes_executed,
        "signal": chosen["option_type"],
        "contract": chosen["contract_symbol"],
        "reason": chosen["reason"],
        "order": placed_orders[0] if placed_orders else None,
        "orders": placed_orders,
        "errors": leg_errors,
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
            r_side = _pos_side(row)
            val = round(float(row["entry_price"]) * int(row["qty"]), 2)
            refund = val if r_side == "BUY" else -val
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
                f"Cleared weekend paper position {row['contract_symbol']} (market closed on Sat/Sun) · ₹{abs(refund):,.2f} margin restored",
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
