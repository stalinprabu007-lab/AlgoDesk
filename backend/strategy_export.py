import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone

try:
    from . import market_data
except ImportError:
    import market_data

IST = timezone(timedelta(hours=5, minutes=30))

_STANDALONE_INDICATORS_SRC = '''import math


def compute_ema(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append((float(v) * k) + (out[-1] * (1.0 - k)))
    return [round(x, 2) for x in out]


def compute_rsi(closes, period=14):
    n = len(closes)
    if n == 0:
        return []
    if n == 1:
        return [50.0]
    rsis = [50.0] * n
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        diff = float(closes[i]) - float(closes[i - 1])
        gains[i] = max(0.0, diff)
        losses[i] = max(0.0, -diff)
    win = min(period, n - 1)
    avg_g = sum(gains[1 : win + 1]) / max(1, win)
    avg_l = sum(losses[1 : win + 1]) / max(1, win)
    for i in range(1, n):
        if i <= win:
            g_cur = sum(gains[1 : i + 1]) / i
            l_cur = sum(losses[1 : i + 1]) / i
        else:
            avg_g = ((avg_g * (period - 1)) + gains[i]) / period
            avg_l = ((avg_l * (period - 1)) + losses[i]) / period
            g_cur, l_cur = avg_g, avg_l
        if l_cur <= 1e-9:
            rsis[i] = 100.0 if g_cur > 0 else 50.0
        else:
            rs = g_cur / l_cur
            rsis[i] = round(100.0 - (100.0 / (1.0 + rs)), 2)
    return rsis


def compute_atr(candles, period=14):
    n = len(candles)
    if n == 0:
        return []
    trs = []
    for i, c in enumerate(candles):
        hi = float(c["high"])
        lo = float(c["low"])
        if i == 0:
            trs.append(max(0.01, hi - lo))
        else:
            pc = float(candles[i - 1]["close"])
            trs.append(max(0.01, hi - lo, abs(hi - pc), abs(lo - pc)))
    atrs = [0.0] * n
    win = min(period, n)
    cur = sum(trs[:win]) / max(1, win)
    for i in range(n):
        if i < win:
            cur = sum(trs[: i + 1]) / (i + 1)
        else:
            cur = ((cur * (period - 1)) + trs[i]) / period
        atrs[i] = round(cur, 2)
    return atrs


def compute_adx_di(candles, di_period=4, adx_smooth=14):
    n = len(candles)
    if n == 0:
        return [], [], []
    if n == 1:
        return [0.0], [0.0], [0.0]
    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        hi = float(candles[i]["high"])
        lo = float(candles[i]["low"])
        prev_hi = float(candles[i - 1]["high"])
        prev_lo = float(candles[i - 1]["low"])
        prev_cl = float(candles[i - 1]["close"])
        tr[i] = max(hi - lo, abs(hi - prev_cl), abs(lo - prev_cl))
        up = hi - prev_hi
        dn = prev_lo - lo
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    pdi = [0.0] * n
    mdi = [0.0] * n
    dx = [0.0] * n
    adx = [0.0] * n
    sm_tr = sm_p = sm_m = 0.0
    for i in range(1, n):
        if i <= di_period:
            sm_tr += tr[i]
            sm_p += pdm[i]
            sm_m += mdm[i]
        else:
            sm_tr = sm_tr - (sm_tr / di_period) + tr[i]
            sm_p = sm_p - (sm_p / di_period) + pdm[i]
            sm_m = sm_m - (sm_m / di_period) + mdm[i]
        if i >= di_period and sm_tr > 1e-9:
            pdi[i] = round(100.0 * (sm_p / sm_tr), 2)
            mdi[i] = round(100.0 * (sm_m / sm_tr), 2)
            denom = pdi[i] + mdi[i]
            if denom > 1e-9:
                dx[i] = 100.0 * abs(pdi[i] - mdi[i]) / denom
    start_dx = min(di_period, n - 1)
    adx_end = min(n - 1, start_dx + adx_smooth - 1)
    if adx_end >= start_dx:
        seed = sum(dx[start_dx : adx_end + 1]) / max(1, (adx_end - start_dx + 1))
        adx[adx_end] = round(seed, 2)
        prev_adx = seed
        for i in range(adx_end + 1, n):
            prev_adx = ((prev_adx * (adx_smooth - 1)) + dx[i]) / adx_smooth
            adx[i] = round(prev_adx, 2)
    return adx, pdi, mdi


def compute_supertrend(candles, atr_period=10, multiplier=3.0):
    n = len(candles)
    if n == 0:
        return [], []
    atr_s = compute_atr(candles, atr_period)
    f_upper = [0.0] * n
    f_lower = [0.0] * n
    st = [0.0] * n
    st_dir = [1] * n
    for i in range(n):
        hl2 = (float(candles[i]["high"]) + float(candles[i]["low"])) / 2.0
        b_upper = hl2 + multiplier * max(0.5, float(atr_s[i]))
        b_lower = hl2 - multiplier * max(0.5, float(atr_s[i]))
        if i == 0:
            f_upper[i], f_lower[i], st_dir[i] = b_upper, b_lower, 1
            st[i] = round(f_lower[i], 2)
            continue
        prev_close = float(candles[i - 1]["close"])
        f_upper[i] = b_upper if (b_upper < f_upper[i - 1] or prev_close > f_upper[i - 1]) else f_upper[i - 1]
        f_lower[i] = b_lower if (b_lower > f_lower[i - 1] or prev_close < f_lower[i - 1]) else f_lower[i - 1]
        cur_close = float(candles[i]["close"])
        if st_dir[i - 1] == 1:
            st_dir[i] = -1 if cur_close < f_lower[i] else 1
        else:
            st_dir[i] = 1 if cur_close > f_upper[i] else -1
        st[i] = round(f_lower[i] if st_dir[i] == 1 else f_upper[i], 2)
    return st, st_dir


def compute_session_vwap(candles):
    out = []
    cum_pv = 0.0
    cum_v = 0.0
    for c in candles:
        tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        vol = max(1.0, float(c.get("volume") or 1.0))
        cum_pv += tp * vol
        cum_v += vol
        out.append(round(cum_pv / cum_v, 2))
    return out


def compute_indicators(option_candles, prev_candles=None, spot_candles=None, prev_spot_candles=None):
    prev_candles = prev_candles or []
    spot_candles = spot_candles or []
    prev_spot_candles = prev_spot_candles or []
    if not option_candles:
        return {}
    closes = [float(c["close"]) for c in option_candles]
    vols = [float(c.get("volume") or 0.0) for c in option_candles]
    vol_sma20 = [round(sum(vols[max(0, i - 19) : i + 1]) / (i - max(0, i - 19) + 1), 2) for i in range(len(vols))]
    adx, pdi, mdi = compute_adx_di(option_candles, 4, 14)
    st, st_dir = compute_supertrend(option_candles, 10, 3.0)
    atr_s = compute_atr(option_candles, 14)

    def _bar_hhmm(c):
        return str(c.get("hhmm") or str(c.get("time", "")).split(" ")[-1])

    bar_915 = next((c for c in option_candles if _bar_hhmm(c) == "09:15"), None)
    bar_930 = next((c for c in option_candles if _bar_hhmm(c) == "09:30"), None)
    orb_930_idx = next((i for i, c in enumerate(option_candles) if _bar_hhmm(c) == "09:30"), -1)
    or_15_bars = [c for c in option_candles if "09:15" <= _bar_hhmm(c) < "09:30"]
    or_30_bars = [c for c in option_candles if "09:15" <= _bar_hhmm(c) < "09:45"]
    or_1h_bars = [c for c in option_candles if "09:15" <= _bar_hhmm(c) < "10:15"]
    sp_30_bars = [c for c in spot_candles if "09:15" <= _bar_hhmm(c) < "09:45"]

    pdh = round(max(float(c["high"]) for c in prev_candles), 2) if prev_candles else None
    pdl = round(min(float(c["low"]) for c in prev_candles), 2) if prev_candles else None
    sp_pdh = round(max(float(c["high"]) for c in prev_spot_candles), 2) if prev_spot_candles else None
    sp_pdl = round(min(float(c["low"]) for c in prev_spot_candles), 2) if prev_spot_candles else None

    return {
        "ema9": compute_ema(closes, 9),
        "ema20": compute_ema(closes, 20),
        "ema21": compute_ema(closes, 21),
        "vwap": compute_session_vwap(option_candles),
        "rsi14": compute_rsi(closes, 14),
        "vol_sma20": vol_sma20,
        "atr14_series": atr_s,
        "atr14": atr_s[-1] if atr_s else 10.0,
        "adx": adx,
        "plus_di": pdi,
        "minus_di": mdi,
        "supertrend": st,
        "supertrend_dir": st_dir,
        "pdh": pdh,
        "pdl": pdl,
        "orb_915_high": round(float(bar_915["high"]), 2) if bar_915 else None,
        "orb_930_high": round(float(bar_930["high"]), 2) if bar_930 else None,
        "orb_930_idx": orb_930_idx,
        "option_or_high": round(max(float(c["high"]) for c in or_15_bars), 2) if or_15_bars else None,
        "option_or_low": round(min(float(c["low"]) for c in or_15_bars), 2) if or_15_bars else None,
        "orb_30m_high": round(max(float(c["high"]) for c in or_30_bars), 2) if or_30_bars else None,
        "orb_1hr_high": round(max(float(c["high"]) for c in or_1h_bars), 2) if or_1h_bars else None,
        "spot_orb_30m_high": round(max(float(c["high"]) for c in sp_30_bars), 2) if sp_30_bars else None,
        "spot_orb_30m_low": round(min(float(c["low"]) for c in sp_30_bars), 2) if sp_30_bars else None,
        "spot_pdh": sp_pdh,
        "spot_pdl": sp_pdl,
        "spot_vwap": compute_session_vwap(spot_candles) if spot_candles else [],
        "spot_rsi14": compute_rsi([float(c["close"]) for c in spot_candles], 14) if spot_candles else [],
        "spot_candles": spot_candles,
    }
'''

_PLAYBOOK_RISK_HELPER_SRC = '''def _resolve_playbook_risk(entry_px, swing_lo, atr_px, target_pts=0.0, sl_pts=0.0, r_mult=1.5, max_cap=None):
    atr_v = max(3.0, float(atr_px or 10.0))
    if float(sl_pts or 0.0) > 0:
        risk = float(sl_pts)
    else:
        raw_risk = max(3.0, float(entry_px) - float(swing_lo))
        cap = float(max_cap) if max_cap is not None else max(15.0, min(float(entry_px) * 0.25, 2.5 * atr_v))
        risk = min(raw_risk, cap)
    sl_px = round(max(0.05, float(entry_px) - risk), 2)
    tgt_px = round(float(entry_px) + float(target_pts), 2) if float(target_pts or 0.0) > 0 else round(float(entry_px) + risk * float(r_mult), 2)
    return tgt_px, sl_px, round(risk, 2)
'''

_BUILTIN_STANDALONE_FNS = {
    "ema9_ema20_vwap_rsi_5m": _PLAYBOOK_RISK_HELPER_SRC + '''

def evaluate_signal(option_candles, indicators, params=None):
    params = params or STRATEGY_CONFIG
    if len(option_candles) < 6:
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    bprev = option_candles[p_idx - 1]
    cur = option_candles[-1]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    cur_hhmm = str(cur.get("hhmm") or str(cur.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:30" or prev_hhmm >= "14:30" or cur_hhmm >= "14:30":
        return None
    ema9 = indicators.get("ema9") or []
    ema20 = indicators.get("ema20") or indicators.get("ema21") or []
    vwap = indicators.get("vwap") or []
    rsi14 = indicators.get("rsi14") or []
    atr_s = indicators.get("atr14_series") or []
    if min(len(ema9), len(ema20), len(vwap), len(rsi14)) <= p_idx or p_idx < 3:
        return None
    atr_p = max(3.0, float(atr_s[p_idx]) if p_idx < len(atr_s) and atr_s[p_idx] else float(indicators.get("atr14") or 10.0))
    crosses = sum(1 for k in range(max(1, p_idx - 7), p_idx + 1) if (ema9[k] > ema20[k]) != (ema9[k - 1] > ema20[k - 1]))
    if crosses >= 3 or (float(prev["high"]) - float(prev["low"])) > 2.4 * atr_p:
        return None
    e9, e20, vw, r_val = float(ema9[p_idx]), float(ema20[p_idx]), float(vwap[p_idx]), float(rsi14[p_idx])
    if not (e9 > e20 and e9 > float(ema9[p_idx - 1]) and e20 >= float(ema20[p_idx - 1]) and float(prev["close"]) > vw and 55.0 < r_val < 75.0 and float(prev["close"]) > float(prev["open"]) and float(prev["close"]) > float(bprev["high"])):
        return None
    lb = max(0, p_idx - 4)
    touched = any(float(option_candles[k]["low"]) <= max(float(ema9[k]), float(ema20[k])) * 1.004 and float(option_candles[k]["close"]) >= float(ema20[k]) * 0.99 for k in range(lb, p_idx))
    if not touched:
        return None
    entry_ref = float(cur.get("open") or prev["close"])
    swing_lo = min(float(c["low"]) for c in option_candles[lb : p_idx + 1]) - 0.1 * atr_p
    if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
        return None
    tgt_p, sl_p, r_pts = _resolve_playbook_risk(entry_ref, swing_lo, atr_p, params.get("target_pts", 0.0), params.get("sl_pts", 0.0), r_mult=1.5)
    return {"side": "BUY", "entry_at": "open", "sl_price": sl_p, "target_price": tgt_p, "risk_pts": r_pts, "reason": f"EMA9 ({e9:.2f}) > EMA20 ({e20:.2f}) & VWAP ({vw:.2f}) pullback · RSI {r_val:.1f}"}
''',
    "option_orb_retest_5m": _PLAYBOOK_RISK_HELPER_SRC + '''

def evaluate_signal(option_candles, indicators, params=None):
    params = params or STRATEGY_CONFIG
    if len(option_candles) < 6:
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    bprev = option_candles[p_idx - 1]
    cur = option_candles[-1]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    cur_hhmm = str(cur.get("hhmm") or str(cur.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:40" or prev_hhmm >= "14:30" or cur_hhmm >= "14:30":
        return None
    or_hi = indicators.get("option_or_high")
    or_lo = indicators.get("option_or_low")
    vwap = indicators.get("vwap") or []
    vsma = indicators.get("vol_sma20") or []
    atr_s = indicators.get("atr14_series") or []
    if not or_hi or or_lo is None or min(len(vwap), len(vsma)) <= p_idx or p_idx < 5:
        return None
    atr_p = max(3.0, float(atr_s[p_idx]) if p_idx < len(atr_s) and atr_s[p_idx] else float(indicators.get("atr14") or 10.0))
    if (float(or_hi) - float(or_lo)) > 3.0 * atr_p:
        return None
    bo_idx = -1
    for k in range(max(0, p_idx - 8), p_idx):
        k_hhmm = str(option_candles[k].get("hhmm") or str(option_candles[k].get("time", "")).split(" ")[-1])
        if k_hhmm >= "09:30" and float(option_candles[k]["close"]) > float(or_hi) and float(option_candles[k]["close"]) > float(vwap[k]) and float(option_candles[k].get("volume") or 0.0) >= float(vsma[k]) * 0.95:
            bo_idx = k
    if bo_idx < 0:
        return None
    retest_bars = option_candles[bo_idx + 1 : p_idx + 1]
    if not retest_bars:
        return None
    retest_held = any(float(b["low"]) <= float(or_hi) * 1.018 and float(b["close"]) >= float(or_hi) * 0.992 for b in retest_bars)
    vw = float(vwap[p_idx])
    if not (retest_held and float(prev["close"]) > float(prev["open"]) and float(prev["close"]) > float(or_hi) and float(prev["close"]) > vw and float(prev["close"]) > float(bprev["high"])):
        return None
    entry_ref = float(cur.get("open") or prev["close"])
    swing_lo = min(float(b["low"]) for b in retest_bars)
    if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
        return None
    tgt_p, sl_p, r_pts = _resolve_playbook_risk(entry_ref, swing_lo, atr_p, params.get("target_pts", 0.0), params.get("sl_pts", 0.0), r_mult=1.5)
    return {"side": "BUY", "entry_at": "open", "sl_price": sl_p, "target_price": tgt_p, "risk_pts": r_pts, "reason": f"Option ORH ({float(or_hi):.2f}) breakout + retest hold > VWAP ({vw:.2f})"}
''',
    "supertrend_ema_rsi_5m": _PLAYBOOK_RISK_HELPER_SRC + '''

def evaluate_signal(option_candles, indicators, params=None):
    params = params or STRATEGY_CONFIG
    if len(option_candles) < 6:
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    bprev = option_candles[p_idx - 1]
    cur = option_candles[-1]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    cur_hhmm = str(cur.get("hhmm") or str(cur.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:30" or prev_hhmm >= "14:30" or cur_hhmm >= "14:30":
        return None
    st_dir = indicators.get("supertrend_dir") or []
    st_line = indicators.get("supertrend") or []
    ema20 = indicators.get("ema20") or indicators.get("ema21") or []
    rsi14 = indicators.get("rsi14") or []
    atr_s = indicators.get("atr14_series") or []
    if min(len(st_dir), len(st_line), len(ema20), len(rsi14)) <= p_idx or p_idx < 4:
        return None
    flips = sum(1 for k in range(max(1, p_idx - 7), p_idx + 1) if st_dir[k] != st_dir[k - 1])
    if flips >= 3:
        return None
    e20, r_val, st_val = float(ema20[p_idx]), float(rsi14[p_idx]), float(st_line[p_idx])
    if not (int(st_dir[p_idx]) == 1 and float(prev["close"]) > e20 and e20 >= float(ema20[p_idx - 1]) * 0.999 and r_val > 55.0 and float(prev["close"]) > float(prev["open"]) and float(prev["close"]) > float(bprev["high"])):
        return None
    lb = max(0, p_idx - 4)
    pb_held = any(float(option_candles[k]["low"]) <= max(float(ema20[k]), float(st_line[k])) * 1.008 for k in range(lb, p_idx + 1))
    if not pb_held and int(st_dir[p_idx - 1]) == 1:
        return None
    atr_p = max(3.0, float(atr_s[p_idx]) if p_idx < len(atr_s) and atr_s[p_idx] else float(indicators.get("atr14") or 10.0))
    entry_ref = float(cur.get("open") or prev["close"])
    swing_lo = min(float(c["low"]) for c in option_candles[lb : p_idx + 1])
    raw_sl = max(swing_lo, st_val) if st_val < entry_ref - 2.0 else swing_lo
    if (entry_ref - raw_sl) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
        return None
    tgt_p, sl_p, r_pts = _resolve_playbook_risk(entry_ref, raw_sl, atr_p, params.get("target_pts", 0.0), params.get("sl_pts", 0.0), r_mult=1.5)
    return {"side": "BUY", "entry_at": "open", "sl_price": sl_p, "target_price": tgt_p, "risk_pts": r_pts, "reason": f"Supertrend(10,3) Green ({st_val:.2f}) + EMA20 ({e20:.2f}) + RSI {r_val:.1f}"}
''',
    "pdh_pdl_retest_5m": _PLAYBOOK_RISK_HELPER_SRC + '''

def evaluate_signal(option_candles, indicators, params=None):
    params = params or STRATEGY_CONFIG
    if len(option_candles) < 6:
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    bprev = option_candles[p_idx - 1]
    cur = option_candles[-1]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    cur_hhmm = str(cur.get("hhmm") or str(cur.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:30" or prev_hhmm >= "14:30" or cur_hhmm >= "14:30":
        return None
    spot_pdh = indicators.get("spot_pdh")
    spot_pdl = indicators.get("spot_pdl")
    spot_bars = indicators.get("spot_candles") or []
    spot_vwap = indicators.get("spot_vwap") or []
    spot_rsi = indicators.get("spot_rsi14") or []
    ema9 = indicators.get("ema9") or []
    ema20 = indicators.get("ema20") or indicators.get("ema21") or []
    vwap = indicators.get("vwap") or []
    rsi14 = indicators.get("rsi14") or []
    atr_s = indicators.get("atr14_series") or []
    if not (spot_pdh and spot_pdl and spot_bars and spot_vwap and spot_rsi):
        return None
    if min(len(ema9), len(ema20), len(vwap), len(rsi14)) <= p_idx or p_idx < 5:
        return None
    sp_idx = next((k for k, sb in enumerate(spot_bars) if (sb.get("hhmm") or str(sb.get("time", "")).split(" ")[-1]) == prev_hhmm), -1)
    if sp_idx < 0 and p_idx < len(spot_bars):
        sp_idx = p_idx
    if sp_idx < 3 or sp_idx >= len(spot_vwap) or sp_idx >= len(spot_rsi):
        return None
    opt_hint = str((params or {}).get("option_type") or "").upper()
    sp_start = max(0, sp_idx - 8)
    ce_ok = pe_ok = False
    if opt_hint in ("", "CE"):
        ce_bo = [k for k in range(sp_start, sp_idx) if float(spot_bars[k]["close"]) > float(spot_pdh) and float(spot_bars[k]["close"]) > float(spot_bars[k]["open"])]
        if ce_bo:
            rt = spot_bars[ce_bo[-1] + 1 : sp_idx + 1]
            ce_ok = any(float(b["low"]) <= float(spot_pdh) * 1.0015 and float(b["close"]) >= float(spot_pdh) * 0.999 for b in rt) and float(spot_bars[sp_idx]["close"]) > float(spot_vwap[sp_idx]) and float(spot_rsi[sp_idx]) > 55.0
    if opt_hint in ("", "PE"):
        pe_bo = [k for k in range(sp_start, sp_idx) if float(spot_bars[k]["close"]) < float(spot_pdl) and float(spot_bars[k]["close"]) < float(spot_bars[k]["open"])]
        if pe_bo:
            rt = spot_bars[pe_bo[-1] + 1 : sp_idx + 1]
            pe_ok = any(float(b["high"]) >= float(spot_pdl) * 0.9985 and float(b["close"]) <= float(spot_pdl) * 1.001 for b in rt) and float(spot_bars[sp_idx]["close"]) < float(spot_vwap[sp_idx]) and float(spot_rsi[sp_idx]) < 45.0
    chosen_dir = "CE" if (opt_hint in ("", "CE") and ce_ok) else ("PE" if (opt_hint in ("", "PE") and pe_ok) else "")
    if not chosen_dir:
        return None
    e9, e20, vw, r_val = float(ema9[p_idx]), float(ema20[p_idx]), float(vwap[p_idx]), float(rsi14[p_idx])
    win_rec = min(float(c["low"]) for c in option_candles[max(0, p_idx - 2) : p_idx + 1])
    win_ear = min(float(c["low"]) for c in option_candles[max(0, p_idx - 6) : max(1, p_idx - 2)])
    if not (float(prev["close"]) > vw and e9 > e20 and r_val > 55.0 and win_rec >= win_ear * 0.998 and float(prev["close"]) > float(prev["open"]) and float(prev["close"]) > float(bprev["high"])):
        return None
    atr_p = max(3.0, float(atr_s[p_idx]) if p_idx < len(atr_s) and atr_s[p_idx] else float(indicators.get("atr14") or 10.0))
    entry_ref = float(cur.get("open") or prev["close"])
    if (entry_ref - win_rec) > max(15.0, min(entry_ref * 0.25, 2.5 * atr_p)):
        return None
    tgt_p, sl_p, r_pts = _resolve_playbook_risk(entry_ref, win_rec, atr_p, params.get("target_pts", 0.0), params.get("sl_pts", 0.0), r_mult=1.5)
    return {"side": "BUY", "option_type": chosen_dir, "entry_at": "open", "sl_price": sl_p, "target_price": tgt_p, "risk_pts": r_pts, "reason": f"Spot PDH/PDL retest + {chosen_dir} Opt VWAP/EMA9>20/RSI {r_val:.1f}"}
''',
    "option_pdh_pdl_pullback": _PLAYBOOK_RISK_HELPER_SRC + '''

def evaluate_signal(option_candles, indicators, params=None):
    params = params or STRATEGY_CONFIG
    if len(option_candles) < 6:
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    bprev = option_candles[p_idx - 1]
    cur = option_candles[-1]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    cur_hhmm = str(cur.get("hhmm") or str(cur.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:30" or prev_hhmm >= "14:30" or cur_hhmm >= "14:30":
        return None
    pdh = indicators.get("pdh")
    pdl = indicators.get("pdl")
    if not (pdh and pdl) or float(pdh) <= float(pdl):
        return None
    vwap = indicators.get("vwap") or []
    rsi14 = indicators.get("rsi14") or []
    ema9 = indicators.get("ema9") or []
    ema20 = indicators.get("ema20") or indicators.get("ema21") or []
    vsma = indicators.get("vol_sma20") or []
    atr_s = indicators.get("atr14_series") or []
    if min(len(vwap), len(rsi14), len(ema9), len(ema20), len(vsma)) <= p_idx or p_idx < 4:
        return None
    pdh_v, pdl_v = float(pdh), float(pdl)
    atr_p = max(3.0, float(atr_s[p_idx]) if p_idx < len(atr_s) and atr_s[p_idx] else float(indicators.get("atr14") or 10.0))
    if (float(prev["high"]) - float(prev["low"])) > 2.2 * atr_p:
        return None
    crosses = sum(1 for k in range(max(1, p_idx - 7), p_idx + 1) if (ema9[k] > ema20[k]) != (ema9[k - 1] > ema20[k - 1]))
    if crosses >= 3:
        return None
    vw, r_val, r_prev = float(vwap[p_idx]), float(rsi14[p_idx]), float(rsi14[p_idx - 1])
    e9, e20 = float(ema9[p_idx]), float(ema20[p_idx])
    if not (float(prev["close"]) > vw and e9 > e20 and e9 > float(ema9[p_idx - 1]) and 55.0 <= r_val <= 70.0 and r_val > r_prev and float(prev["close"]) > float(prev["open"]) and float(prev["close"]) > float(bprev["high"])):
        return None
    win_rec = min(float(c["low"]) for c in option_candles[max(0, p_idx - 2) : p_idx + 1])
    win_ear = min(float(c["low"]) for c in option_candles[max(0, p_idx - 6) : max(1, p_idx - 2)])
    if win_rec < win_ear * 0.996:
        return None
    lb = max(0, p_idx - 8)
    setup_label, swing_lo = "", None
    pdh_bo = [k for k in range(lb, p_idx) if float(option_candles[k]["close"]) > pdh_v and float(option_candles[k]["close"]) > float(option_candles[k]["open"]) and (k == 0 or float(option_candles[k - 1]["close"]) <= pdh_v * 1.004) and float(option_candles[k].get("volume") or 0.0) >= float(vsma[k])]
    if pdh_bo:
        rt = option_candles[pdh_bo[-1] + 1 : p_idx + 1]
        if rt and any(float(b["low"]) <= pdh_v * 1.018 for b in rt) and all(float(b["close"]) >= pdh_v * 0.994 for b in rt) and float(prev["close"]) > pdh_v:
            setup_label = f"PDH ({pdh_v:.2f}) Breakout + Retest"
            swing_lo = min(float(b["low"]) for b in rt) - 0.05 * atr_p
    if not setup_label:
        pdl_bo = [k for k in range(lb, p_idx) if float(option_candles[k]["close"]) > pdl_v and float(option_candles[k]["close"]) > float(option_candles[k]["open"]) and (k == 0 or float(option_candles[k - 1]["close"]) <= pdl_v * 1.004) and float(option_candles[k].get("volume") or 0.0) >= float(vsma[k])]
        if pdl_bo:
            rt = option_candles[pdl_bo[-1] + 1 : p_idx + 1]
            if rt and any(float(b["low"]) <= pdl_v * 1.018 for b in rt) and all(float(b["close"]) >= pdl_v * 0.994 for b in rt) and pdl_v < float(prev["close"]) < pdh_v * 1.01:
                setup_label = f"PDL ({pdl_v:.2f}) Breakout + Retest"
                swing_lo = min(float(b["low"]) for b in rt) - 0.05 * atr_p
    if not setup_label:
        sb = option_candles[max(0, p_idx - 5) : p_idx + 1]
        if sb and not any(float(b["close"]) < pdl_v * 0.99 for b in sb) and any(float(b["low"]) <= pdl_v * 1.015 for b in sb) and float(prev["close"]) > pdl_v:
            setup_label = f"PDL ({pdl_v:.2f}) Support Bounce"
            swing_lo = min(float(b["low"]) for b in sb) - 0.05 * atr_p
    if not setup_label or swing_lo is None:
        return None
    entry_ref = float(cur.get("open") or prev["close"])
    if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.22, 2.4 * atr_p)):
        return None
    risk_cap = min(max(14.0, 1.3 * atr_p), max(12.0, entry_ref * 0.10))
    tgt_p, sl_p, r_pts = _resolve_playbook_risk(entry_ref, swing_lo, atr_p, params.get("target_pts", 0.0), params.get("sl_pts", 0.0), r_mult=2.0, max_cap=risk_cap)
    return {"side": "BUY", "entry_at": "open", "sl_price": sl_p, "target_price": tgt_p, "risk_pts": r_pts, "reason": f"{setup_label} · EMA9>20 · Opt > VWAP ({vw:.2f}) · RSI {r_val:.1f}"}
''',
}


def sanitize_filename(raw: str, fallback: str = "strategy.py") -> str:
    base = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._")
    if not base:
        base = fallback
    if not base.lower().endswith(".py"):
        base += ".py"
    return base


def build_strategy_config(st: dict) -> dict:
    slug = str(st.get("slug") or "")
    strike_mode = str(st.get("strike_mode") or "ITM1_915")
    itm_depth, anchor_hhmm = market_data.parse_strike_mode(strike_mode, slug)
    return {
        "slug": slug,
        "name": str(st.get("name") or slug),
        "index_symbol": str(st.get("index_symbol") or "NIFTY").upper(),
        "timeframe": str(st.get("timeframe") or "5m"),
        "apply_on": str(st.get("apply_on") or "BOTH").upper(),
        "strike_mode": strike_mode,
        "itm_depth": itm_depth,
        "anchor_hhmm": anchor_hhmm,
        "lots": int(st.get("lots") or 1),
        "target_pts": float(st.get("target_pts") if st.get("target_pts") is not None else 20.0),
        "sl_pts": float(st.get("sl_pts") if st.get("sl_pts") is not None else 10.0),
        "trail_trigger_pts": float(st.get("trail_trigger_pts") or 0.0),
        "trail_dist_pts": float(st.get("trail_dist_pts") or 0.0),
        "force_exit_time": str(st.get("force_exit_time") or "15:10"),
        "max_trades_per_day": int(st.get("max_trades_per_day") or 2),
        "no_trade_start": str(st.get("no_trade_start") or ""),
        "no_trade_end": str(st.get("no_trade_end") or ""),
        "max_daily_loss": float(st.get("max_daily_loss") or 1000.0),
    }


def render_standalone_strategy_py(st: dict) -> str:
    slug = str(st.get("slug") or "")
    name = str(st.get("name") or slug)
    desc = str(st.get("description") or "").replace('"""', '\\"\\"\\"')
    cfg = build_strategy_config(st)
    exported_at = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    raw_code = str(st.get("code_text") or "").strip()
    builtin_prefix = market_data._BUILTIN_HEADERS.get(slug)
    is_edited = bool(raw_code) and (
        builtin_prefix is None or not raw_code.lstrip().startswith(builtin_prefix)
    )

    if (not is_edited) and slug in _BUILTIN_STANDALONE_FNS:
        signal_block = _BUILTIN_STANDALONE_FNS[slug].strip()
    elif raw_code:
        signal_block = raw_code
    else:
        signal_block = (
            "def evaluate_signal(option_candles, indicators, params=None):\n"
            "    return None\n"
        )

    parts = [
        f'# Exported from AlgoDesk on {exported_at}',
        f'"""',
        f'{name} ({slug})',
        f'{desc}',
        f'',
        f'Standalone runnable Python strategy module for external backtesting.',
        f'Call `run_signal(option_candles, prev_candles, spot_candles, prev_spot_candles)`',
        f'or `evaluate_signal(option_candles, indicators, STRATEGY_CONFIG)`.',
        f'"""',
        '',
        f'STRATEGY_CONFIG = {json.dumps(cfg, indent=4)}',
        '',
        _STANDALONE_INDICATORS_SRC.strip(),
        '',
        signal_block,
        '',
        'def run_signal(option_candles, prev_candles=None, spot_candles=None, prev_spot_candles=None, params=None):',
        '    """Convenience entry point: computes all indicators and evaluates STRATEGY_CONFIG."""',
        '    merged_params = dict(STRATEGY_CONFIG)',
        '    if params:',
        '        merged_params.update(params)',
        '    indicators = compute_indicators(',
        '        option_candles,',
        '        prev_candles=prev_candles,',
        '        spot_candles=spot_candles,',
        '        prev_spot_candles=prev_spot_candles,',
        '    )',
        '    return evaluate_signal(option_candles, indicators, merged_params)',
        '',
    ]
    return "\n".join(parts)


def build_strategies_zip(strategies: list[dict]) -> tuple[bytes, str]:
    now_ist = datetime.now(IST)
    archive_name = f"algodesk_strategies_{now_ist.strftime('%Y-%m-%d')}.zip"
    manifest: list[dict] = []
    seen_names: set[str] = set()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for st in strategies:
            slug = str(st.get("slug") or "strategy")
            fname = sanitize_filename(st.get("filename") or f"{slug}.py", fallback=f"{slug}.py")
            if fname in seen_names:
                fname = sanitize_filename(f"{slug}.py", fallback="strategy.py")
            seen_names.add(fname)
            py_src = render_standalone_strategy_py(st)
            zf.writestr(fname, py_src.encode("utf-8"))
            cfg = build_strategy_config(st)
            cfg["file"] = fname
            manifest.append(cfg)

        zf.writestr(
            "strategies_manifest.json",
            json.dumps(
                {
                    "exported_at": now_ist.isoformat(),
                    "count": len(manifest),
                    "strategies": manifest,
                },
                indent=2,
            ).encode("utf-8"),
        )

        readme_lines = [
            "# AlgoDesk Exported Python Strategies",
            "",
            f"Exported: {now_ist.strftime('%Y-%m-%d %H:%M:%S IST')} ({len(manifest)} strategies)",
            "",
            "Each `.py` file in this archive is self-contained (Python standard library only — zero external dependencies) and includes:",
            "1. `STRATEGY_CONFIG`: exact Target, SL, Trail Trigger/Gap, Timeframe, Strike Depth, Skip Hours, Lots, Daily Loss Cap.",
            "2. `compute_indicators(option_candles, prev_candles, spot_candles, prev_spot_candles)`: EMA9/20/21, Session VWAP, RSI(14), ATR(14), ADX(4,14), Supertrend(10,3), Vol SMA(20), PDH/PDL, ORB 09:15/09:30/30m/1hr levels.",
            "3. `evaluate_signal(option_candles, indicators, params)`: pass `option_candles` ending at the currently opening/next bar (where `option_candles[-2]` is the just-closed trigger bar and `option_candles[-1]` is the next open bar).",
            "4. `run_signal(option_candles, ...)`: one-call helper computing indicators + evaluating `evaluate_signal`.",
            "",
            "## Candle Dict Format",
            "```python",
            '{"ts": 1765946400, "hhmm": "10:25", "date": "2026-12-17", "open": 222.0, "high": 240.0, "low": 222.0, "close": 235.5, "volume": 12500}',
            "```",
            "",
            "## Included Strategies",
        ]
        for m in manifest:
            readme_lines.append(
                f"- `{m['file']}` — **{m['name']}** ({m['index_symbol']} · {m['timeframe'].upper()} · {m['apply_on']} · {m['strike_mode']} · +{m['target_pts']}/-{m['sl_pts']} pts)"
            )
        zf.writestr("README.md", ("\n".join(readme_lines) + "\n").encode("utf-8"))

    return buf.getvalue(), archive_name
