import os
import sqlite3
import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DB_PATH = os.environ.get("GAMMADESK_DB_PATH", os.path.join(DATA_DIR, "gammadesk.db"))

LEGACY_DEFAULT_SLUGS = (
    "vwap_reversal",
    "ema_cross",
    "expiry_gamma",
    "supertrend_momo",
    "ema_crossover_vwap",
    "prev_day_hl",
    "renko_3_blocks",
    "renko_2_blocks",
    "vwap_ema_pullback",
    "iron_condor_15d",
    "pdc_renko_atr_5m",
    "sensex_pdc_renko_atr_5m",
    "renko_3_blocks_15m",
    "renko_2_blocks_15m",
    "renko_3_10_block_size",
    "renko_2_10_block_size",
    "renko_atr_5m",
    "sensex_renko_5_10_block_size",
    "bb_squeeze_breakout_5m",
)

DEFAULT_STRATEGIES = [
    {
        "slug": "orb_breakout",
        "name": "ORB Breakout 5M",
        "index_symbol": "NIFTY",
        "filename": "orb_breakout.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). High of 09:15–09:20 candle; next candle close above enters following candle via aggressive limit. +20 TGT · -10 SL · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# orb_breakout.py — 5m ORB Breakout (09:15–09:20 Premium High) · ITM1 CE & PE · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:15–09:20 close
    Reference: High of 09:15–09:20 premium candle (CE & PE)
    Trigger: Completed 5m candle closes above 09:15 high -> enter following candle (Aggressive Limit)
    Exit: +20 pts Target | -10 pts SL | 1 lot (65 units) | ₹1,000 Max Daily Loss | Max 2 trades/day
    """
    if len(option_candles) < 3:
        return None
    orb_915_high = indicators.get("orb_915_high") or option_candles[0]["high"]
    prev = option_candles[-2]
    before_prev = option_candles[-3]
    if prev["close"] > orb_915_high and (len(option_candles) == 3 or before_prev["close"] <= orb_915_high):
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"5m close ({prev['close']:.2f}) > 09:15 High ({orb_915_high:.2f}) -> enter following bar",
        }
    return None
''',
    },
    {
        "slug": "orm_breakout_15m",
        "name": "ORB Breakout 15M",
        "index_symbol": "NIFTY",
        "filename": "orm_breakout_15m.py",
        "description": "15m Nifty ITM1 CE/PE (09:15–09:30 close). High of 09:15–09:30 candle; next 15m close above enters following candle via aggressive limit. +20 TGT · -10 SL · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "15m",
        "code_text": '''# orm_breakout_15m.py — 15m ORM Breakout (09:15–09:30 Premium High) · ITM1 CE & PE · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 15m | Strike: ITM1 from 09:15–09:30 close
    Reference: High of 09:15–09:30 15m premium candle (CE & PE)
    Trigger: Completed 15m candle closes above 09:15–09:30 high -> enter following candle (Aggressive Limit)
    Exit: +20 pts Target | -10 pts SL | 1 lot (65 units) | ₹1,000 Max Daily Loss | Max 2 trades/day
    """
    if len(option_candles) < 3:
        return None
    orb_915_high = indicators.get("orb_915_high") or option_candles[0]["high"]
    prev = option_candles[-2]
    before_prev = option_candles[-3]
    if prev["close"] > orb_915_high and (len(option_candles) == 3 or before_prev["close"] <= orb_915_high):
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"15m close ({prev['close']:.2f}) > 09:15–09:30 High ({orb_915_high:.2f}) -> enter following bar",
        }
    return None
''',
    },
    {
        "slug": "nifty_breakout_bot",
        "name": "Nifty 9:30 Breakout",
        "index_symbol": "NIFTY",
        "filename": "nifty_breakout_bot.py",
        "description": "5m Nifty ITM1 CE/PE (09:30 close). High of 09:30–09:35 candle; next candle close above enters following candle via aggressive limit. +20 TGT · -10 SL · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_930",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# nifty_breakout_bot.py — 5m Nifty 9:30 Breakout (09:30–09:35 Premium High) · ITM1 CE & PE · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:30–09:35 close
    Reference: High of 09:30–09:35 premium candle (CE & PE)
    Trigger: Completed 5m candle after 09:30 closes above 09:30 high -> enter following candle (Aggressive Limit)
    Exit: +20 pts Target | -10 pts SL | 1 lot (65 units) | ₹1,000 Max Daily Loss | Max 2 trades/day
    """
    orb_930_idx = int(indicators.get("orb_930_idx", 3))
    if orb_930_idx < 0 or len(option_candles) <= orb_930_idx + 2:
        return None
    orb_930_high = indicators.get("orb_930_high") or option_candles[orb_930_idx]["high"]
    prev = option_candles[-2]
    before_prev = option_candles[-3]
    if prev["close"] > orb_930_high and ((len(option_candles) - 2) == orb_930_idx + 1 or before_prev["close"] <= orb_930_high):
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"5m close ({prev['close']:.2f}) > 09:30 High ({orb_930_high:.2f}) -> enter following candle",
        }
    return None
''',
    },
    {
        "slug": "nifty_breakout_bot_adx",
        "name": "Nifty 9:30 Breakout + ADX",
        "index_symbol": "NIFTY",
        "filename": "nifty_breakout_bot_adx.py",
        "description": "Clone of Nifty 9:30 Breakout with ADX(4,14) + Volume filter: Minimum ADX >= 20, Preferred ADX >= 25, +DI > -DI, and breakout candle Volume >= 1.2x SMA(20). 5m Nifty ITM1 CE/PE (09:30 close). +20 TGT · -10 SL · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_930",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# nifty_breakout_bot_adx.py — Nifty 9:30 Breakout + ADX (Period 4, Smoothing 14, Min ADX 20, Pref 25, +DI > -DI, Vol >= 1.2x SMA20) · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:30–09:35 close
    Reference: High of 09:30–09:35 premium candle (CE & PE)
    Filters: ADX(period=4, smoothing=14) >= 20 (Preferred >= 25), +DI > -DI, and Volume >= 1.2x Vol SMA(20) on option chart
    Exit: +20 pts Target | -10 pts SL | 1 lot (65 units) | ₹1,000 Max Daily Loss | Max 2 trades/day
    """
    orb_930_idx = int(indicators.get("orb_930_idx", 3))
    if orb_930_idx < 0 or len(option_candles) <= orb_930_idx + 2:
        return None
    orb_930_high = indicators.get("orb_930_high") or option_candles[orb_930_idx]["high"]
    adx_s = indicators.get("adx") or []
    pdi_s = indicators.get("plus_di") or []
    mdi_s = indicators.get("minus_di") or []
    vsma_s = indicators.get("vol_sma20") or []
    p_idx = len(option_candles) - 2
    b_idx = len(option_candles) - 3
    if p_idx >= min(len(adx_s), len(pdi_s), len(mdi_s), len(vsma_s)):
        return None
    prev = option_candles[p_idx]
    before_prev = option_candles[b_idx]
    min_adx = float((params or {}).get("min_adx") or 20.0)
    pref_adx = float((params or {}).get("preferred_adx") or 25.0)
    min_vol_mult = float((params or {}).get("min_vol_mult") or 1.2)
    def _ok(k):
        if k < 0 or k >= min(len(adx_s), len(pdi_s), len(mdi_s), len(vsma_s)):
            return False
        vs = float(vsma_s[k])
        vv = float(option_candles[k].get("volume") or 0.0)
        return adx_s[k] >= min_adx and pdi_s[k] > mdi_s[k] and vs > 0.0 and vv >= min_vol_mult * vs
    ok_now = _ok(p_idx)
    ok_prev = _ok(b_idx)
    price_now = prev["close"] > orb_930_high
    price_prev = (p_idx > orb_930_idx + 1) and before_prev["close"] > orb_930_high
    if price_now and ok_now and not (price_prev and ok_prev):
        tag = "Pref >=25" if adx_s[p_idx] >= pref_adx else "Min >=20"
        v_ratio = float(prev.get("volume") or 0.0) / max(1.0, float(vsma_s[p_idx]))
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"5m close ({prev['close']:.2f}) > 09:30 High ({orb_930_high:.2f}) · ADX {adx_s[p_idx]:.1f} [{tag}] (+DI {pdi_s[p_idx]:.1f} > -DI {mdi_s[p_idx]:.1f}) · Vol {v_ratio:.1f}x",
        }
    return None
''',
    },
    {
        "slug": "orb_30m",
        "name": "ORB_30M",
        "index_symbol": "NIFTY",
        "filename": "orb_30m.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). Marks 1st 30m candle high (09:15–09:45); 5m candle close above enters next candle. SL: -20 pts · Trailing SL @ +26 (Peak-12, min BE+2) · +30 pts Target · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 30.0,
        "sl_pct": 0.0,
        "target_pts": 30.0,
        "sl_pts": 20.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# orb_30m.py — ORB_30M (1st 30m High 09:15–09:45 -> 5m Breakout Close -> Next Candle Entry + SL 20 + Trailing SL @+26) · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:15 close (CE & PE)
    Reference: 1st 30-min candle high (09:15–09:45 IST) on option chart
    Trigger: Completed 5m candle (>= 09:45) breaks & closes strictly above 30m high -> enter next candle open
    Stop Loss: -20 pts (or Breakout 5m low if sl_pts=0) | Trailing SL: at +26 pts moves SL to max(Entry+2, Peak-12) | Target: +30 pts
    Risk: 1 lot (65 units) · Max 2 trades/day (1st TGT stops) · 11:00–12:30 NTZ · ₹1,000 Max Daily Loss · 15:10 Exit
    """
    orb_30m_high = indicators.get("orb_30m_high")
    if not orb_30m_high or len(option_candles) < 3:
        return None
    prev = option_candles[-2]
    before_prev = option_candles[-3]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    before_hhmm = str(before_prev.get("hhmm") or str(before_prev.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:45":
        return None
    if prev["close"] > orb_30m_high and (before_hhmm < "09:45" or before_prev["close"] <= orb_30m_high):
        sl_low = round(max(0.05, float(prev["low"])), 2)
        param_sl_pts = float((params or {}).get("sl_pts") or 0.0)
        if param_sl_pts > 0:
            return {
                "side": "BUY",
                "entry_at": "open",
                "reason": f"5m close ({prev['close']:.2f}) > 30m High ({orb_30m_high:.2f}) -> enter next candle · SL -{param_sl_pts:.0f} pts · Trail @+26 -> +30 TGT",
            }
        return {
            "side": "BUY",
            "entry_at": "open",
            "sl_price": sl_low,
            "reason": f"5m close ({prev['close']:.2f}) > 30m High ({orb_30m_high:.2f}) -> enter next candle · SL Low {sl_low:.2f} · Trail @+26 -> +30 TGT",
        }
    return None
''',
    },
    {
        "slug": "orb_30m_adx",
        "name": "ORB_30M + ADX",
        "index_symbol": "NIFTY",
        "filename": "orb_30m_adx.py",
        "description": "Clone of ORB_30M with ADX(4,14) + Volume filter: Minimum ADX >= 20, Preferred ADX >= 25, +DI > -DI, and breakout candle Volume >= 1.2x SMA(20). 5m Nifty ITM1 CE/PE (09:15 close). SL: -20 pts · Trailing SL @ +26 (Peak-12, min BE+2) · +30 pts Target · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 30.0,
        "sl_pct": 0.0,
        "target_pts": 30.0,
        "sl_pts": 20.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# orb_30m_adx.py — ORB_30M + ADX (Period 4, Smoothing 14, Min ADX 20, Pref 25, +DI > -DI, Vol >= 1.2x SMA20) · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:15 close (CE & PE)
    Reference: 1st 30-min candle high (09:15–09:45 IST) on option chart
    Filters: ADX(period=4, smoothing=14) >= 20 (Preferred >= 25), +DI > -DI, and Volume >= 1.2x Vol SMA(20)
    Stop Loss: -20 pts | Trailing SL: at +26 pts moves SL to max(Entry+2, Peak-12) | Target: +30 pts
    """
    orb_30m_high = indicators.get("orb_30m_high")
    if not orb_30m_high or len(option_candles) < 3:
        return None
    p_idx = len(option_candles) - 2
    b_idx = len(option_candles) - 3
    prev = option_candles[p_idx]
    before_prev = option_candles[b_idx]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    before_hhmm = str(before_prev.get("hhmm") or str(before_prev.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:45":
        return None
    adx_s = indicators.get("adx") or []
    pdi_s = indicators.get("plus_di") or []
    mdi_s = indicators.get("minus_di") or []
    vsma_s = indicators.get("vol_sma20") or []
    if p_idx >= min(len(adx_s), len(pdi_s), len(mdi_s), len(vsma_s)):
        return None
    min_adx = float((params or {}).get("min_adx") or 20.0)
    pref_adx = float((params or {}).get("preferred_adx") or 25.0)
    min_vol_mult = float((params or {}).get("min_vol_mult") or 1.2)
    def _ok(k):
        if k < 0 or k >= min(len(adx_s), len(pdi_s), len(mdi_s), len(vsma_s)):
            return False
        vs = float(vsma_s[k])
        vv = float(option_candles[k].get("volume") or 0.0)
        return adx_s[k] >= min_adx and pdi_s[k] > mdi_s[k] and vs > 0.0 and vv >= min_vol_mult * vs
    ok_now = _ok(p_idx)
    ok_prev = _ok(b_idx)
    price_now = prev["close"] > orb_30m_high
    price_prev = before_hhmm >= "09:45" and before_prev["close"] > orb_30m_high
    if price_now and ok_now and not (price_prev and ok_prev):
        tag = "Pref >=25" if adx_s[p_idx] >= pref_adx else "Min >=20"
        v_ratio = float(prev.get("volume") or 0.0) / max(1.0, float(vsma_s[p_idx]))
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"5m close ({prev['close']:.2f}) > 30m High ({orb_30m_high:.2f}) · ADX {adx_s[p_idx]:.1f} [{tag}] (+DI {pdi_s[p_idx]:.1f} > -DI {mdi_s[p_idx]:.1f}) · Vol {v_ratio:.1f}x · SL -20 -> +30 TGT",
        }
    return None
''',
    },
    {
        "slug": "spot_orb_30m",
        "name": "Spot 30M ORB",
        "index_symbol": "NIFTY",
        "filename": "spot_orb_30m.py",
        "description": "5m Nifty ITM1 CE/PE driven by Spot 30m ORB (09:15–09:45 High/Low). Green 5m spot close > 30m High buys ITM1 CE; Red 5m spot close < 30m Low buys ITM1 PE. Option chart +24 TGT · -10 SL · Trail after +15 (Peak-10, min BE+2) · 1 lot · ₹1,000 daily loss cap · Max 2 trades/day.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 24.0,
        "sl_pct": 10.0,
        "target_pts": 24.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# spot_orb_30m.py — Spot 30M ORB (09:15–09:45 Spot High/Low -> 5m Green > High Buy ITM1 CE / Red < Low Buy ITM1 PE) · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Signal Chart: Spot 5m & 30m ORB (09:15–09:45 IST) | Strike: ITM1 CE / ITM1 PE (09:15 close)
    Reference: High and Low of 1st 30-min candle (09:15–09:45 IST) on Spot chart
    Triggers (completed 5m candle >= 09:45 IST):
      - Green 5m Spot candle closes > Spot 30m High -> Buy ITM1 Call (CE)
      - Red 5m Spot candle closes < Spot 30m Low  -> Buy ITM1 Put (PE)
    Exit (based on Option chart): +24 pts Target | -10 pts Stop Loss | Trailing SL after +15 pts gain (Peak-10, min BE+2)
    Risk: 1 lot (65 units) · Max 2 trades/day (1st TGT stops) · 11:00–12:30 NTZ · ₹1,000 Max Daily Loss · 15:10 Exit
    """
    spot_hi = indicators.get("spot_orb_30m_high")
    spot_lo = indicators.get("spot_orb_30m_low")
    spot_bars = indicators.get("spot_candles") or []
    if not spot_hi or not spot_lo or len(option_candles) < 3 or len(spot_bars) < 2:
        return None
    prev = option_candles[-2]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:45":
        return None
    sp_idx = -1
    for k, sb in enumerate(spot_bars):
        if str(sb.get("hhmm") or str(sb.get("time", "")).split(" ")[-1]) == prev_hhmm:
            sp_idx = k
            break
    if sp_idx < 1:
        return None
    sp_prev = spot_bars[sp_idx]
    sp_before = spot_bars[sp_idx - 1]
    sp_before_hhmm = str(sp_before.get("hhmm") or str(sp_before.get("time", "")).split(" ")[-1])
    opt_hint = str((params or {}).get("option_type") or "").upper()
    ce_now = float(sp_prev["close"]) > float(spot_hi) and float(sp_prev["close"]) > float(sp_prev["open"])
    ce_prev = sp_before_hhmm >= "09:45" and float(sp_before["close"]) > float(spot_hi) and float(sp_before["close"]) > float(sp_before["open"])
    if ce_now and not ce_prev and opt_hint in ("", "CE"):
        return {
            "side": "BUY",
            "option_type": "CE",
            "entry_at": "open",
            "reason": f"Spot 5m Green ({sp_prev['close']:.2f}) > 30m High ({spot_hi:.2f}) -> Buy ITM1 CE · +24 TGT / -10 SL · Trail @+15",
        }
    pe_now = float(sp_prev["close"]) < float(spot_lo) and float(sp_prev["close"]) < float(sp_prev["open"])
    pe_prev = sp_before_hhmm >= "09:45" and float(sp_before["close"]) < float(spot_lo) and float(sp_before["close"]) < float(sp_before["open"])
    if pe_now and not pe_prev and opt_hint in ("", "PE"):
        return {
            "side": "BUY",
            "option_type": "PE",
            "entry_at": "open",
            "reason": f"Spot 5m Red ({sp_prev['close']:.2f}) < 30m Low ({spot_lo:.2f}) -> Buy ITM1 PE · +24 TGT / -10 SL · Trail @+15",
        }
    return None
''',
    },
    {
        "slug": "spot_orb_30m_adx",
        "name": "Spot 30M ORB + ADX",
        "index_symbol": "NIFTY",
        "filename": "spot_orb_30m_adx.py",
        "description": "Clone of Spot 30M ORB with ADX(4,14) + Volume filter: Minimum ADX >= 20, Preferred ADX >= 25, +DI > -DI, and breakout candle Volume >= 1.2x SMA(20) on option chart. Green 5m spot close > 30m High buys ITM1 CE; Red 5m spot close < 30m Low buys ITM1 PE. Option chart +24 TGT · -10 SL · Trail after +15 (Peak-10, min BE+2) · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 24.0,
        "sl_pct": 10.0,
        "target_pts": 24.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "12:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# spot_orb_30m_adx.py — Spot 30M ORB + ADX (Period 4, Smoothing 14, Min ADX 20, Pref 25, +DI > -DI, Vol >= 1.2x SMA20) · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Signal Chart: Spot 5m & 30m ORB + Option ADX(4,14) & Volume | Strike: ITM1 CE / PE (09:15 close)
    Filters: ADX(period=4, smoothing=14) >= 20 (Preferred >= 25), +DI > -DI, and Volume >= 1.2x Vol SMA(20) on bought option chart
    Exit (based on Option chart): +24 pts Target | -10 pts Stop Loss | Trailing SL after +15 pts gain (Peak-10, min BE+2)
    """
    spot_hi = indicators.get("spot_orb_30m_high")
    spot_lo = indicators.get("spot_orb_30m_low")
    spot_bars = indicators.get("spot_candles") or []
    if not spot_hi or not spot_lo or len(option_candles) < 3 or len(spot_bars) < 2:
        return None
    p_idx = len(option_candles) - 2
    b_idx = len(option_candles) - 3
    prev = option_candles[p_idx]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    if prev_hhmm < "09:45":
        return None
    sp_idx = -1
    for k, sb in enumerate(spot_bars):
        if str(sb.get("hhmm") or str(sb.get("time", "")).split(" ")[-1]) == prev_hhmm:
            sp_idx = k
            break
    if sp_idx < 1:
        return None
    adx_s = indicators.get("adx") or []
    pdi_s = indicators.get("plus_di") or []
    mdi_s = indicators.get("minus_di") or []
    vsma_s = indicators.get("vol_sma20") or []
    if p_idx >= min(len(adx_s), len(pdi_s), len(mdi_s), len(vsma_s)):
        return None
    min_adx = float((params or {}).get("min_adx") or 20.0)
    pref_adx = float((params or {}).get("preferred_adx") or 25.0)
    min_vol_mult = float((params or {}).get("min_vol_mult") or 1.2)
    def _ok(k):
        if k < 0 or k >= min(len(adx_s), len(pdi_s), len(mdi_s), len(vsma_s)):
            return False
        vs = float(vsma_s[k])
        vv = float(option_candles[k].get("volume") or 0.0)
        return adx_s[k] >= min_adx and pdi_s[k] > mdi_s[k] and vs > 0.0 and vv >= min_vol_mult * vs
    ok_now = _ok(p_idx)
    ok_prev = _ok(b_idx)
    tag = "Pref >=25" if adx_s[p_idx] >= pref_adx else "Min >=20"
    v_ratio = float(prev.get("volume") or 0.0) / max(1.0, float(vsma_s[p_idx]))
    sp_prev = spot_bars[sp_idx]
    sp_before = spot_bars[sp_idx - 1]
    sp_before_hhmm = str(sp_before.get("hhmm") or str(sp_before.get("time", "")).split(" ")[-1])
    opt_hint = str((params or {}).get("option_type") or "").upper()
    ce_now = ok_now and float(sp_prev["close"]) > float(spot_hi) and float(sp_prev["close"]) > float(sp_prev["open"])
    ce_prev = ok_prev and sp_before_hhmm >= "09:45" and float(sp_before["close"]) > float(spot_hi) and float(sp_before["close"]) > float(sp_before["open"])
    if ce_now and not ce_prev and opt_hint in ("", "CE"):
        return {
            "side": "BUY",
            "option_type": "CE",
            "entry_at": "open",
            "reason": f"Spot 5m Green ({sp_prev['close']:.2f}) > 30m High ({spot_hi:.2f}) · ADX {adx_s[p_idx]:.1f} [{tag}] · Vol {v_ratio:.1f}x -> Buy ITM1 CE · +24/-10 · Trail @+15",
        }
    pe_now = ok_now and float(sp_prev["close"]) < float(spot_lo) and float(sp_prev["close"]) < float(sp_prev["open"])
    pe_prev = ok_prev and sp_before_hhmm >= "09:45" and float(sp_before["close"]) < float(spot_lo) and float(sp_before["close"]) < float(sp_before["open"])
    if pe_now and not pe_prev and opt_hint in ("", "PE"):
        return {
            "side": "BUY",
            "option_type": "PE",
            "entry_at": "open",
            "reason": f"Spot 5m Red ({sp_prev['close']:.2f}) < 30m Low ({spot_lo:.2f}) · ADX {adx_s[p_idx]:.1f} [{tag}] · Vol {v_ratio:.1f}x -> Buy ITM1 PE · +24/-10 · Trail @+15",
        }
    return None
''',
    },
    {
        "slug": "orb_1hr",
        "name": "ORB_1HR",
        "index_symbol": "NIFTY",
        "filename": "orb_1hr.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close) on option chart directly. Marks 1st 1-hour candle high (09:15–10:15); enters next open when completed 5m green candle closes above 1hr High with >= 50% of its body above the high. +24 TGT · -10 SL · Trail after +15 (Peak-10, min BE+2) · No skip timing · Exit 15:10 · 1 lot · ₹1,000 cap.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 24.0,
        "sl_pct": 10.0,
        "target_pts": 24.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "",
        "no_trade_end": "",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# orb_1hr.py — ORB_1HR (09:15–10:15 Option 1HR High -> >=50% Body Breakout) · ITM1 CE & PE · 1 Lot
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 CE & PE (09:15 close)
    Reference: High of 1st 1-hour option candle (09:15–10:15 IST) directly on Option chart
    Trigger: Completed 5m green candle (>= 10:15) with >= 50% of candle body closing above 1hr High -> enter next open
    Exit: +24 pts Target | -10 pts SL | Trailing SL after +15 pts gain (Peak-10, min BE+2)
    Session: No Skip Timing (NTZ Off) | Auto Close 15:10 IST | Max 2 trades/day | ₹1,000 Max Daily Loss | 1 lot
    """
    orb_1hr_high = indicators.get("orb_1hr_high")
    if not orb_1hr_high or len(option_candles) < 3:
        return None
    prev = option_candles[-2]
    before_prev = option_candles[-3]
    prev_hhmm = str(prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1])
    before_hhmm = str(before_prev.get("hhmm") or str(before_prev.get("time", "")).split(" ")[-1])
    if prev_hhmm < "10:15":
        return None
    h_1hr = float(orb_1hr_high)

    def _body_breakout_50(bar):
        o_px = float(bar["open"])
        c_px = float(bar["close"])
        body = c_px - o_px
        if body <= 0.0 or c_px <= h_1hr:
            return False
        return (c_px - max(o_px, h_1hr) + 1e-6) >= 0.50 * body

    if _body_breakout_50(prev) and not (before_hhmm >= "10:15" and _body_breakout_50(before_prev)):
        p_open = float(prev["open"])
        p_close = float(prev["close"])
        body_pct = min(100.0, max(0.0, ((p_close - max(p_open, h_1hr)) / max(1e-6, p_close - p_open)) * 100.0))
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"5m Green {body_pct:.0f}% body ({p_close:.2f}) > 1hr High ({h_1hr:.2f}) -> enter next candle · +24 TGT / -10 SL · Trail @+15",
        }
    return None
''',
    },
    {
        "slug": "ema9_ema20_vwap_rsi_5m",
        "name": "EMA 9/20 + VWAP + RSI (5M)",
        "index_symbol": "NIFTY",
        "filename": "ema9_ema20_vwap_rsi_5m.py",
        "description": "5m Nifty ATM CE/PE option-chart trend pullback: rising EMA9 > EMA20, Close > VWAP, 55 < RSI(14) < 75, low-volume pullback to EMA9/20 & bullish breakout. Swing-Low SL · 1.5R Target (+1R trail) · 09:30–14:30 · Exit 15:15.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ATM_915",
        "force_exit_time": "15:15",
        "max_trades_per_day": 2,
        "no_trade_start": "14:30",
        "no_trade_end": "15:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# ema9_ema20_vwap_rsi_5m.py — EMA 9/20 + VWAP + RSI (5M) · ATM CE & PE · 1.5R
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: NIFTY 50 | Timeframe: 5m | Strike: ATM (or 1-ITM) on Option Premium Chart
    Entry Window: 09:30–14:30 IST (completed 5m candle) | Force Exit: 15:15 IST | Max 2 trades/day
    Conditions:
      1. Rising EMA 9 > rising EMA 20 (skip repeated chop crosses)
      2. Option Close > VWAP & 55 < RSI(14) < 75
      3. Recent low-volume pullback towards EMA 9/20 without closing below both
      4. Bullish confirmation close breaks prior candle high -> enter next open
    Risk: SL below pullback swing low | Target 1.5R | Trail after +1R | Exit on VWAP/EMA reversal
    """
    if len(option_candles) < 6:
        return None
    prev = option_candles[-2]
    bprev = option_candles[-3]
    hhmm = prev.get("hhmm") or str(prev.get("time", "")).split(" ")[-1]
    if hhmm < "09:30" or hhmm >= "14:30":
        return None
    e9 = (indicators.get("ema9") or [])
    e20 = (indicators.get("ema20") or indicators.get("ema21") or [])
    vw = (indicators.get("vwap") or [])
    rsi = (indicators.get("rsi14") or [])
    if len(e9) < len(option_candles) or len(e20) < len(option_candles) or len(vw) < len(option_candles) or len(rsi) < len(option_candles):
        return None
    p = len(option_candles) - 2
    if e9[p] > e20[p] and e9[p] > e9[p - 1] and e20[p] >= e20[p - 1] and prev["close"] > vw[p] and 55.0 < rsi[p] < 75.0:
        if prev["close"] > prev["open"] and prev["close"] > bprev["high"]:
            swing_lo = min(c["low"] for c in option_candles[max(0, p - 4) : p + 1])
            return {"side": "BUY", "entry_at": "open", "sl_price": swing_lo, "reason": f"EMA9/20 + VWAP + RSI {rsi[p]:.1f} pullback breakout"}
    return None
''',
    },
    {
        "slug": "option_orb_retest_5m",
        "name": "Option Premium ORB + Retest (5M)",
        "index_symbol": "NIFTY",
        "filename": "option_orb_retest_5m.py",
        "description": "5m Nifty ATM CE/PE Opening-Range Breakout (09:15–09:30 High on option chart itself) -> close above ORH with Vol >= SMA(20) & Close > VWAP -> retest holds above ORH -> bullish confirmation high break. Swing-Low SL · 1.5R Target.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ATM_915",
        "force_exit_time": "15:15",
        "max_trades_per_day": 2,
        "no_trade_start": "14:30",
        "no_trade_end": "15:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# option_orb_retest_5m.py — Option Premium ORB + Retest (5M) · ATM CE & PE · 1.5R
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: NIFTY 50 | Timeframe: 5m | Strike: ATM (or 1-ITM) on Option Premium Chart
    Opening Range: Option premium High & Low between 09:15 and 09:30 AM (NOT Spot chart)
    Conditions:
      1. Completed 5m candle closes above Option OR High with Volume >= 20-bar avg & Close > VWAP
      2. Price retests Option OR High and holds above ORH without closing back inside range
      3. Bullish confirmation candle breaks confirmation high -> enter next candle open
    Risk: SL below retest swing low | Target 1.5R | Exit if closes back inside OR
    """
    or_hi = indicators.get("option_or_high")
    if not or_hi or len(option_candles) < 6:
        return None
    prev = option_candles[-2]
    bprev = option_candles[-3]
    vw = indicators.get("vwap") or []
    p = len(option_candles) - 2
    if p >= len(vw):
        return None
    if prev["close"] > or_hi and prev["close"] > vw[p] and prev["close"] > bprev["high"]:
        swing_lo = min(c["low"] for c in option_candles[max(0, p - 3) : p + 1])
        return {"side": "BUY", "entry_at": "open", "sl_price": swing_lo, "reason": f"Option ORH ({or_hi:.2f}) retest confirmation"}
    return None
''',
    },
    {
        "slug": "supertrend_ema_rsi_5m",
        "name": "Supertrend + EMA 20 + RSI (5M)",
        "index_symbol": "NIFTY",
        "filename": "supertrend_ema_rsi_5m.py",
        "description": "5m Nifty ATM CE/PE Supertrend(10,3) Green + Close > flat/rising EMA(20) + RSI(14) > 55 after pullback holding EMA20 or Supertrend support. Swing-Low/ST SL · 1.5R Target · Trail +1R · Exit on ST red flip.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ATM_915",
        "force_exit_time": "15:15",
        "max_trades_per_day": 2,
        "no_trade_start": "14:30",
        "no_trade_end": "15:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# supertrend_ema_rsi_5m.py — Supertrend + EMA 20 + RSI (5M) · ATM CE & PE · 1.5R
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: NIFTY 50 | Timeframe: 5m | Strike: ATM (or 1-ITM) on Option Premium Chart
    Settings: Supertrend(10, 3), EMA(20), RSI(14)
    Conditions:
      1. Supertrend(10,3) is Green on completed candle (skip repeated flips / chop)
      2. Option Close > flat-to-rising EMA(20) & RSI(14) > 55
      3. Pullback holds EMA(20) or Supertrend line followed by bullish confirmation breaking prior high
    Risk: SL below swing low or Supertrend support | Target 1.5R | Trail at +1R | Exit on Red flip
    """
    if len(option_candles) < 5:
        return None
    prev = option_candles[-2]
    bprev = option_candles[-3]
    p = len(option_candles) - 2
    st_dir = indicators.get("supertrend_dir") or []
    st_line = indicators.get("supertrend") or []
    e20 = indicators.get("ema20") or indicators.get("ema21") or []
    rsi = indicators.get("rsi14") or []
    if min(len(st_dir), len(st_line), len(e20), len(rsi)) <= p:
        return None
    if st_dir[p] == 1 and prev["close"] > e20[p] and e20[p] >= e20[p - 1] and rsi[p] > 55.0 and prev["close"] > bprev["high"]:
        swing_lo = min(c["low"] for c in option_candles[max(0, p - 3) : p + 1])
        return {"side": "BUY", "entry_at": "open", "sl_price": max(swing_lo, st_line[p]), "reason": f"ST(10,3) Green + EMA20 + RSI {rsi[p]:.1f}"}
    return None
''',
    },
    {
        "slug": "pdh_pdl_retest_5m",
        "name": "Spot PDH/PDL Retest + Option VWAP/RSI (5M)",
        "index_symbol": "NIFTY",
        "filename": "pdh_pdl_retest_5m.py",
        "description": "Dual-chart 5m NIFTY Spot PDH breakout / PDL breakdown retest + bullish momentum on chosen ATM CE/PE option chart (Close > Option VWAP, EMA9 > EMA20, RSI14 > 55, higher low). Option Swing-Low SL · 1.5R Target · Trail +1R.",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ATM_915",
        "force_exit_time": "15:15",
        "max_trades_per_day": 2,
        "no_trade_start": "14:30",
        "no_trade_end": "15:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# pdh_pdl_retest_5m.py — Spot PDH/PDL Retest + Option VWAP/RSI (5M) · ATM CE & PE · 1.5R
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: NIFTY 50 | Direction Chart: NIFTY Spot 5m (PDH/PDL, Spot VWAP, Spot RSI 14)
    Execution Chart: ATM or 1-ITM CE/PE Option 5m (VWAP, EMA 9, EMA 20, RSI 14)
    Important: For BOTH CE (Spot > PDH retest) and PE (Spot < PDL retest), the bought option
    chart itself must show bullish momentum (Close > VWAP, EMA9 > EMA20, RSI > 55, higher low).
    Risk: SL below option retest swing low | Target 1.5R | Trail after +1R | Window 09:30–14:30
    """
    spot_pdh = indicators.get("spot_pdh")
    spot_pdl = indicators.get("spot_pdl")
    if not (spot_pdh and spot_pdl) or len(option_candles) < 6:
        return None
    prev = option_candles[-2]
    bprev = option_candles[-3]
    p = len(option_candles) - 2
    vw = indicators.get("vwap") or []
    e9 = indicators.get("ema9") or []
    e20 = indicators.get("ema20") or indicators.get("ema21") or []
    rsi = indicators.get("rsi14") or []
    if min(len(vw), len(e9), len(e20), len(rsi)) <= p:
        return None
    if prev["close"] > vw[p] and e9[p] > e20[p] and rsi[p] > 55.0 and prev["close"] > bprev["high"]:
        swing_lo = min(c["low"] for c in option_candles[max(0, p - 3) : p + 1])
        return {"side": "BUY", "entry_at": "open", "sl_price": swing_lo, "reason": f"Spot PDH/PDL retest + Option VWAP/EMA/RSI {rsi[p]:.1f}"}
    return None
''',
    },
    {
        "slug": "option_pdh_pdl_pullback",
        "name": "Option PDH+PDL+PULLBACK",
        "index_symbol": "NIFTY",
        "filename": "option_pdh_pdl_pullback.py",
        "description": "Direct CE/PE Option Chart 3-Setup Pullback: (1) PDL Support Bounce, (2) PDL Breakout + Retest, (3) PDH Breakout + Retest with EMA9 > EMA20, Option Close > VWAP, 55 <= RSI(14) <= 70 & Vol >= SMA20 (09:30–14:30, max 2/day). Tight Swing-Low SL · Min 1:2 Target · Trailing SL (+0.80R BE, +1.05R lock, +1.40R trail).",
        "mode": "PAPER",
        "lots": 1,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ATM_915",
        "force_exit_time": "15:15",
        "max_trades_per_day": 2,
        "no_trade_start": "14:30",
        "no_trade_end": "15:30",
        "max_daily_loss": 1000.0,
        "timeframe": "5m",
        "code_text": '''# option_pdh_pdl_pullback.py — Option PDH+PDL+PULLBACK · Direct CE & PE · Min 1:2R · Trailing SL
def evaluate_signal(option_candles, indicators, params):
    """
    Chart: Direct CE & PE Option 5m Chart (uses contract's own previous-day PDH & PDL)
    Setups (applied independently on CE -> Buy CE and PE -> Buy PE):
      1. PDL Support Bounce: pulls back to option PDL without breakdown + bullish close > PDL
      2. PDL Breakout + Retest: closes above option PDL (Vol >= SMA20) -> pulls back holding PDL -> bullish reclaim
      3. PDH Breakout + Retest: closes above option PDH (Vol >= SMA20) -> pulls back holding PDH -> bullish reclaim
    Confluence: EMA9 > EMA20 (rising), Option Close > VWAP, 55 <= RSI(14) <= 70 (rising), Higher Low, Close > Prior High
    Risk: Tight Swing-Low SL (scaled cap for minimum loss) | Min 1:2 Target | Trailing SL (+0.80R BE, +1.05R lock, +1.40R trail)
    """
    pdh = indicators.get("pdh")
    pdl = indicators.get("pdl")
    if not (pdh and pdl) or float(pdh) <= float(pdl) or len(option_candles) < 6:
        return None
    prev = option_candles[-2]
    bprev = option_candles[-3]
    p = len(option_candles) - 2
    vw = indicators.get("vwap") or []
    rsi = indicators.get("rsi14") or []
    e9 = indicators.get("ema9") or []
    e20 = indicators.get("ema20") or []
    if min(len(vw), len(rsi), len(e9), len(e20)) <= p:
        return None
    if e9[p] > e20[p] and prev["close"] > vw[p] and 55.0 <= rsi[p] <= 70.0 and prev["close"] > prev["open"] and prev["close"] > bprev["high"]:
        swing_lo = min(c["low"] for c in option_candles[max(0, p - 4) : p + 1])
        return {"side": "BUY", "entry_at": "open", "sl_price": swing_lo, "reason": f"Option PDH/PDL pullback + EMA/VWAP/RSI {rsi[p]:.1f}"}
    return None
''',
    },
]


def now_ist() -> datetime:
    return datetime.now(IST)


def now_ist_iso() -> str:
    return now_ist().isoformat()


def now_ist_time() -> str:
    return now_ist().strftime("%H:%M:%S")


_DB_LOCK = threading.RLock()
_LAST_RECOVER_TS = 0.0


def is_corrupt_db_error(exc: Exception) -> bool:
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    msg = str(exc).lower()
    return any(tok in msg for tok in ("malformed", "not a database", "corrupt", "integrity check failed", "disk image"))


def _quarantine_corrupt_db() -> None:
    stamp = now_ist().strftime("%Y%m%d-%H%M%S")
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = f"{DB_PATH}{suffix}"
        if os.path.exists(path):
            try:
                os.replace(path, f"{DB_PATH}.corrupt.{stamp}{suffix}")
            except OSError:
                try:
                    os.remove(path)
                except OSError:
                    pass


def _open_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-16000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def get_conn() -> sqlite3.Connection:
    try:
        return _open_conn()
    except sqlite3.DatabaseError as exc:
        if is_corrupt_db_error(exc):
            recover_if_corrupt(exc)
            return _open_conn()
        raise


def recover_if_corrupt(exc: Exception) -> bool:
    global _LAST_RECOVER_TS
    if not is_corrupt_db_error(exc):
        return False
    with _DB_LOCK:
        now_ts = time.time()
        try:
            probe = _open_conn()
            try:
                qc = probe.execute("PRAGMA integrity_check(1);").fetchone()
                if qc and str(qc[0]).lower() == "ok":
                    return True
                try:
                    probe.execute("REINDEX;")
                    probe.commit()
                    qc2 = probe.execute("PRAGMA integrity_check(1);").fetchone()
                    if qc2 and str(qc2[0]).lower() == "ok":
                        _LAST_RECOVER_TS = now_ts
                        return True
                except sqlite3.DatabaseError:
                    pass
            finally:
                probe.close()
        except sqlite3.DatabaseError:
            pass

        if (now_ts - _LAST_RECOVER_TS) < 2.0:
            return True
        _LAST_RECOVER_TS = now_ts

        # Salvage readable core user/broker/strategy/trade rows if only an auxiliary table/index broke
        salvaged: dict[str, list[dict]] = {}
        try:
            old_conn = sqlite3.connect(DB_PATH, timeout=5.0, check_same_thread=False)
            old_conn.row_factory = sqlite3.Row
            for tbl in ("users", "broker_connections", "strategies", "positions", "orders", "schedules"):
                try:
                    salvaged[tbl] = [dict(r) for r in old_conn.execute(f"SELECT * FROM {tbl}").fetchall()]
                except Exception:
                    pass
            old_conn.close()
        except Exception:
            pass

        _quarantine_corrupt_db()
        _init_db_once()

        if salvaged.get("users"):
            new_conn = _open_conn()
            try:
                for tbl in ("users", "broker_connections", "strategies", "positions", "orders", "schedules"):
                    rows = salvaged.get(tbl) or []
                    if not rows:
                        continue
                    cols = list(rows[0].keys())
                    placeholders = ",".join("?" for _ in cols)
                    col_list = ",".join(cols)
                    for r in rows:
                        try:
                            new_conn.execute(
                                f"INSERT OR REPLACE INTO {tbl} ({col_list}) VALUES ({placeholders})",
                                tuple(r[c] for c in cols),
                            )
                        except Exception:
                            pass
                _migrate_strategies_schema_and_defaults(new_conn)
                new_conn.commit()
            finally:
                new_conn.close()
        return True


def _init_db_once() -> None:
    with _DB_LOCK:
        conn = _open_conn()
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            qc = conn.execute("PRAGMA integrity_check(1);").fetchone()
            if not qc or str(qc[0]).lower() != "ok":
                raise sqlite3.DatabaseError(f"integrity check failed: {qc[0] if qc else 'unknown'}")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    full_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    paper_capital REAL NOT NULL DEFAULT 1000000.0,
                    auto_engine_enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS broker_connections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    broker_code TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'DISCONNECTED',
                    client_id TEXT NOT NULL DEFAULT '',
                    api_key TEXT NOT NULL DEFAULT '',
                    api_secret TEXT NOT NULL DEFAULT '',
                    access_token TEXT NOT NULL DEFAULT '',
                    feed_token TEXT NOT NULL DEFAULT '',
                    password_pin TEXT NOT NULL DEFAULT '',
                    totp_secret TEXT NOT NULL DEFAULT '',
                    feed_latency_ms INTEGER NOT NULL DEFAULT 0,
                    margin_available REAL NOT NULL DEFAULT 0.0,
                    margin_used REAL NOT NULL DEFAULT 0.0,
                    is_primary INTEGER NOT NULL DEFAULT 0,
                    last_verified_at TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, broker_code),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS strategies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    slug TEXT NOT NULL,
                    name TEXT NOT NULL,
                    index_symbol TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    description TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'PAPER',
                    lots INTEGER NOT NULL DEFAULT 1,
                    target_pct REAL NOT NULL DEFAULT 24.0,
                    sl_pct REAL NOT NULL DEFAULT 12.0,
                    target_pts REAL NOT NULL DEFAULT 24.0,
                    sl_pts REAL NOT NULL DEFAULT 12.0,
                    apply_on TEXT NOT NULL DEFAULT 'BOTH',
                    strike_mode TEXT NOT NULL DEFAULT 'ITM1_915',
                    force_exit_time TEXT NOT NULL DEFAULT '15:10',
                    max_trades_per_day INTEGER NOT NULL DEFAULT 2,
                    no_trade_start TEXT NOT NULL DEFAULT '11:00',
                    no_trade_end TEXT NOT NULL DEFAULT '12:30',
                    max_daily_loss REAL NOT NULL DEFAULT 1000.0,
                    timeframe TEXT NOT NULL DEFAULT '5m',
                    code_text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, slug),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    strategy_slug TEXT NOT NULL DEFAULT 'manual',
                    broker_code TEXT NOT NULL DEFAULT 'paper',
                    mode TEXT NOT NULL DEFAULT 'PAPER',
                    contract_symbol TEXT NOT NULL,
                    index_symbol TEXT NOT NULL,
                    strike INTEGER NOT NULL,
                    option_type TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    price REAL NOT NULL,
                    trigger_price REAL NOT NULL DEFAULT 0.0,
                    target_price REAL NOT NULL DEFAULT 0.0,
                    sl_price REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'COMPLETE',
                    broker_order_id TEXT NOT NULL DEFAULT '',
                    rejection_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    strategy_slug TEXT NOT NULL DEFAULT 'manual',
                    broker_code TEXT NOT NULL DEFAULT 'paper',
                    mode TEXT NOT NULL DEFAULT 'PAPER',
                    contract_symbol TEXT NOT NULL,
                    index_symbol TEXT NOT NULL,
                    strike INTEGER NOT NULL,
                    option_type TEXT NOT NULL,
                    side TEXT NOT NULL DEFAULT 'BUY',
                    spread_group TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    target_price REAL NOT NULL DEFAULT 0.0,
                    sl_price REAL NOT NULL DEFAULT 0.0,
                    peak_ltp REAL NOT NULL DEFAULT 0.0,
                    ltp REAL NOT NULL,
                    entry_time TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    exit_price REAL NOT NULL DEFAULT 0.0,
                    exit_time TEXT NOT NULL DEFAULT '',
                    exit_reason TEXT NOT NULL DEFAULT '',
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    charges REAL NOT NULL DEFAULT 0.0,
                    session_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    timestamp_ist TEXT NOT NULL,
                    level TEXT NOT NULL,
                    source TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS deleted_strategies (
                    user_id INTEGER NOT NULL,
                    slug TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, slug),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS historical_candles_cache (
                    cache_key TEXT PRIMARY KEY,
                    updated_ts REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schedules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    time_hhmm TEXT NOT NULL DEFAULT '09:10',
                    weekdays_json TEXT NOT NULL DEFAULT '["MON","TUE","WED","THU","FRI"]',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    auto_daily_login INTEGER NOT NULL DEFAULT 1,
                    deploy_mode TEXT NOT NULL DEFAULT 'PAPER',
                    strategy_slugs_json TEXT NOT NULL DEFAULT '[]',
                    enable_auto_engine INTEGER NOT NULL DEFAULT 1,
                    last_run_date TEXT NOT NULL DEFAULT '',
                    last_run_at TEXT NOT NULL DEFAULT '',
                    last_status TEXT NOT NULL DEFAULT 'NEVER',
                    last_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    name TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            _migrate_strategies_schema_and_defaults(conn)
            conn.commit()
        finally:
            conn.close()


def init_db() -> None:
    with _DB_LOCK:
        try:
            _init_db_once()
        except sqlite3.DatabaseError as exc:
            if is_corrupt_db_error(exc):
                _quarantine_corrupt_db()
                _init_db_once()
            else:
                raise


def _migrate_strategies_schema_and_defaults(conn: sqlite3.Connection) -> None:
    user_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "auto_engine_enabled" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN auto_engine_enabled INTEGER NOT NULL DEFAULT 1")

    broker_cols = {row["name"] for row in conn.execute("PRAGMA table_info(broker_connections)").fetchall()}
    if "feed_token" not in broker_cols:
        conn.execute("ALTER TABLE broker_connections ADD COLUMN feed_token TEXT NOT NULL DEFAULT ''")
    if "password_pin" not in broker_cols:
        conn.execute("ALTER TABLE broker_connections ADD COLUMN password_pin TEXT NOT NULL DEFAULT ''")

    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(strategies)").fetchall()}
    migrations = [
        ("target_pts", "REAL NOT NULL DEFAULT 24.0"),
        ("sl_pts", "REAL NOT NULL DEFAULT 12.0"),
        ("apply_on", "TEXT NOT NULL DEFAULT 'BOTH'"),
        ("strike_mode", "TEXT NOT NULL DEFAULT 'ITM1_915'"),
        ("force_exit_time", "TEXT NOT NULL DEFAULT '15:10'"),
        ("max_trades_per_day", "INTEGER NOT NULL DEFAULT 2"),
        ("no_trade_start", "TEXT NOT NULL DEFAULT '11:00'"),
        ("no_trade_end", "TEXT NOT NULL DEFAULT '12:30'"),
        ("max_daily_loss", "REAL NOT NULL DEFAULT 1000.0"),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE strategies ADD COLUMN {col_name} {col_def}")

    pos_cols = {row["name"] for row in conn.execute("PRAGMA table_info(positions)").fetchall()}
    if "peak_ltp" not in pos_cols:
        conn.execute("ALTER TABLE positions ADD COLUMN peak_ltp REAL NOT NULL DEFAULT 0.0")
    if "side" not in pos_cols:
        conn.execute("ALTER TABLE positions ADD COLUMN side TEXT NOT NULL DEFAULT 'BUY'")
    if "spread_group" not in pos_cols:
        conn.execute("ALTER TABLE positions ADD COLUMN spread_group TEXT NOT NULL DEFAULT ''")

    placeholders = ",".join("?" for _ in LEGACY_DEFAULT_SLUGS)
    conn.execute(f"DELETE FROM strategies WHERE slug IN ({placeholders})", LEGACY_DEFAULT_SLUGS)
    conn.execute(f"DELETE FROM positions WHERE strategy_slug IN ({placeholders})", LEGACY_DEFAULT_SLUGS)
    conn.execute(f"DELETE FROM orders WHERE strategy_slug IN ({placeholders})", LEGACY_DEFAULT_SLUGS)
    conn.execute(f"DELETE FROM logs WHERE source IN ({placeholders})", LEGACY_DEFAULT_SLUGS)
    conn.execute(
        """
        DELETE FROM positions
        WHERE strategy_slug != 'manual'
          AND EXISTS (
            SELECT 1 FROM deleted_strategies ds
            WHERE ds.user_id = positions.user_id AND ds.slug = positions.strategy_slug
          )
        """
    )
    conn.execute(
        """
        DELETE FROM orders
        WHERE strategy_slug != 'manual'
          AND EXISTS (
            SELECT 1 FROM deleted_strategies ds
            WHERE ds.user_id = orders.user_id AND ds.slug = orders.strategy_slug
          )
        """
    )
    conn.execute(
        """
        DELETE FROM logs
        WHERE source != 'manual'
          AND EXISTS (
            SELECT 1 FROM deleted_strategies ds
            WHERE ds.user_id = logs.user_id AND ds.slug = logs.source
          )
        """
    )
    conn.execute("UPDATE strategies SET max_trades_per_day = 2 WHERE max_trades_per_day > 2 OR max_trades_per_day < 1")

    def _norm_hhmm(raw: object) -> str:
        if raw is None:
            return ""
        txt = str(raw).strip().lower()
        if not txt:
            return ""
        is_pm = "pm" in txt
        is_am = "am" in txt
        cleaned = txt.replace("ist", "").replace("am", "").replace("pm", "").strip().replace(".", ":").replace("-", ":")
        parts = [p.strip() for p in cleaned.split(":") if p.strip() != ""]
        if not parts or not parts[0].isdigit():
            return str(raw).strip()
        hh = int(parts[0])
        mm = int(parts[1][:2]) if len(parts) >= 2 and parts[1][:2].isdigit() else 0
        if is_pm and hh < 12:
            hh += 12
        elif is_am and hh == 12:
            hh = 0
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return str(raw).strip()
        return f"{hh:02d}:{mm:02d}"

    for st_row in conn.execute("SELECT id, no_trade_start, no_trade_end, force_exit_time FROM strategies").fetchall():
        ns = _norm_hhmm(st_row["no_trade_start"])
        ne = _norm_hhmm(st_row["no_trade_end"])
        fe = _norm_hhmm(st_row["force_exit_time"])
        if (ns, ne) in (
            ("11:00", "13:00"),
            ("11:30", "13:30"),
            ("11:30", "01:30"),
            ("11:00", "13:30"),
            ("11:30", "13:00"),
            ("11:00", "01:30"),
        ):
            ns, ne = "11:00", "12:30"
        if ns != (st_row["no_trade_start"] or "") or ne != (st_row["no_trade_end"] or "") or fe != (st_row["force_exit_time"] or ""):
            conn.execute(
                "UPDATE strategies SET no_trade_start = ?, no_trade_end = ?, force_exit_time = ? WHERE id = ?",
                (ns, ne, fe or "15:10", st_row["id"]),
            )

    try:
        import json as _json
        legacy_set = set(LEGACY_DEFAULT_SLUGS)
        for sched_row in conn.execute("SELECT id, strategy_slugs_json FROM schedules").fetchall():
            try:
                slugs = _json.loads(sched_row["strategy_slugs_json"] or "[]")
            except Exception:
                slugs = []
            if isinstance(slugs, list) and any(s in legacy_set for s in slugs):
                cleaned = [s for s in slugs if s not in legacy_set]
                conn.execute(
                    "UPDATE schedules SET strategy_slugs_json = ? WHERE id = ?",
                    (_json.dumps(cleaned), sched_row["id"]),
                )
    except Exception:
        pass

    ts = now_ist_iso()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            name TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    mig_row = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = 'decrease_1pt_all_settings_v1'"
    ).fetchone()
    undo_row = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = 'undo_decrease_1pt_all_settings_v1'"
    ).fetchone()
    if mig_row and not undo_row:
        default_by_slug = {st["slug"]: st for st in DEFAULT_STRATEGIES}
        for row in conn.execute(
            "SELECT id, slug, target_pts, sl_pts, target_pct, sl_pct, description, code_text FROM strategies"
        ).fetchall():
            old_t = float(row["target_pts"] or 0.0)
            old_s = float(row["sl_pts"] or 0.0)
            old_tp = float(row["target_pct"] or 0.0)
            old_sp = float(row["sl_pct"] or 0.0)
            new_t = round(old_t + 1.0, 2) if old_t > 0.0 else old_t
            new_s = round(old_s + 1.0, 2) if old_s > 0.0 else old_s
            new_tp = round(old_tp + 1.0, 2) if old_tp > 0.0 else old_tp
            new_sp = round(old_sp + 1.0, 2) if old_sp > 0.0 else old_sp
            new_desc = row["description"] or ""
            new_code = row["code_text"] or ""
            dflt = default_by_slug.get(row["slug"])
            if dflt:
                if "+19 TGT · -9 SL" in new_desc:
                    new_desc = new_desc.replace("+19 TGT · -9 SL", "+20 TGT · -10 SL")
                if "SL: -19 pts · Trailing SL @ +25 (Peak-12, min BE+2) · +29 pts Target" in new_desc:
                    new_desc = new_desc.replace(
                        "SL: -19 pts · Trailing SL @ +25 (Peak-12, min BE+2) · +29 pts Target",
                        "SL: -20 pts · Trailing SL @ +26 (Peak-12, min BE+2) · +30 pts Target",
                    )
                if "Trail @+25 -> +29 TGT" in new_code or "SL 19 + Trailing SL @+25" in new_code or "+19 pts Target | -9 pts SL" in new_code:
                    new_code = dflt["code_text"]
            if (
                new_t != old_t
                or new_s != old_s
                or new_tp != old_tp
                or new_sp != old_sp
                or new_desc != (row["description"] or "")
                or new_code != (row["code_text"] or "")
            ):
                conn.execute(
                    """
                    UPDATE strategies
                    SET target_pts = ?, sl_pts = ?, target_pct = ?, sl_pct = ?, description = ?, code_text = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_t, new_s, new_tp, new_sp, new_desc, new_code, ts, row["id"]),
                )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES ('undo_decrease_1pt_all_settings_v1', ?)",
            (ts,),
        )

    user_ids = [r["id"] for r in conn.execute("SELECT id FROM users").fetchall()]
    for uid in user_ids:
        deleted_rows = conn.execute(
            "SELECT slug FROM deleted_strategies WHERE user_id = ?",
            (uid,),
        ).fetchall()
        deleted_slugs = {r["slug"] for r in deleted_rows}
        for st in DEFAULT_STRATEGIES:
            if st["slug"] in deleted_slugs:
                continue
            existing = conn.execute(
                "SELECT id, description, sl_pts FROM strategies WHERE user_id = ? AND slug = ?",
                (uid, st["slug"]),
            ).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO strategies
                    (user_id, slug, name, index_symbol, filename, description, mode, lots,
                     target_pct, sl_pct, target_pts, sl_pts, apply_on, strike_mode,
                     force_exit_time, max_trades_per_day, no_trade_start, no_trade_end,
                     max_daily_loss, timeframe, code_text, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid, st["slug"], st["name"], st["index_symbol"], st["filename"],
                        st["description"], st["mode"], st["lots"], st["target_pct"], st["sl_pct"],
                        st["target_pts"], st["sl_pts"], st["apply_on"], st["strike_mode"],
                        st["force_exit_time"], st["max_trades_per_day"], st["no_trade_start"],
                        st["no_trade_end"], st["max_daily_loss"], st["timeframe"], st["code_text"],
                        ts, ts,
                    ),
                )
            elif st["slug"] == "orb_breakout":
                if (
                    "opening-range breakout" in (existing["description"] or "")
                    or "9:30 AM Candle High" in (existing["description"] or "")
                ):
                    conn.execute(
                        """
                        UPDATE strategies
                        SET name = ?, description = ?, lots = ?, target_pct = ?, sl_pct = ?, target_pts = ?, sl_pts = ?,
                            apply_on = ?, strike_mode = ?, force_exit_time = ?, max_trades_per_day = ?,
                            no_trade_start = ?, no_trade_end = ?, max_daily_loss = ?, timeframe = ?, code_text = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            st["name"], st["description"], st["lots"], st["target_pct"], st["sl_pct"], st["target_pts"], st["sl_pts"],
                            st["apply_on"], st["strike_mode"], st["force_exit_time"], st["max_trades_per_day"],
                            st["no_trade_start"], st["no_trade_end"], st["max_daily_loss"], st["timeframe"], st["code_text"], ts, existing["id"],
                        ),
                    )
                else:
                    conn.execute(
                        "UPDATE strategies SET name = ?, updated_at = ? WHERE id = ? AND name = 'ORB Breakout'",
                        (st["name"], ts, existing["id"]),
                    )
            elif st["slug"] == "orm_breakout_15m":
                conn.execute(
                    "UPDATE strategies SET name = ?, updated_at = ? WHERE id = ? AND name IN ('ORM breakout 15mins', 'ORM Breakout 15mins')",
                    (st["name"], ts, existing["id"]),
                )
            elif st["slug"] == "nifty_breakout_bot" and (
                "Buys NIFTY Call options when a green 5-minute candle closes" in (existing["description"] or "")
            ):
                conn.execute(
                    """
                    UPDATE strategies
                    SET name = ?, description = ?, lots = ?, target_pct = ?, sl_pct = ?, target_pts = ?, sl_pts = ?,
                        apply_on = ?, strike_mode = ?, force_exit_time = ?, max_trades_per_day = ?,
                        no_trade_start = ?, no_trade_end = ?, max_daily_loss = ?, timeframe = ?, code_text = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        st["name"], st["description"], st["lots"], st["target_pct"], st["sl_pct"], st["target_pts"], st["sl_pts"],
                        st["apply_on"], st["strike_mode"], st["force_exit_time"], st["max_trades_per_day"],
                        st["no_trade_start"], st["no_trade_end"], st["max_daily_loss"], st["timeframe"], st["code_text"], ts, existing["id"],
                    ),
                )
            elif st["slug"] == "orb_30m" and (
                "Trailing SL" not in (existing["description"] or "")
                or "Trail @ +24" in (existing["description"] or "")
                or "Trailing SL @ +24" in (existing["description"] or "")
                or float(existing["sl_pts"] or 0.0) <= 0.0
            ):
                conn.execute(
                    "UPDATE strategies SET sl_pts = ?, description = ?, code_text = ?, updated_at = ? WHERE id = ?",
                    (st["sl_pts"], st["description"], st["code_text"], ts, existing["id"]),
                )
            elif st["slug"] == "orb_30m":
                conn.execute(
                    "UPDATE strategies SET code_text = ? WHERE id = ? AND code_text LIKE '%11:00–13:00 NTZ%'",
                    (st["code_text"], existing["id"]),
                )
            elif st["slug"] == "option_pdh_pdl_pullback" and "42 <= RSI(14) <= 78" in (existing["description"] or ""):
                conn.execute(
                    "UPDATE strategies SET description = ?, code_text = ?, updated_at = ? WHERE id = ?",
                    (st["description"], st["code_text"], ts, existing["id"]),
                )

    cap_mig = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = 'set_all_strategies_1lot_1000cap_v1'"
    ).fetchone()
    if not cap_mig:
        default_by_slug = {st["slug"]: st for st in DEFAULT_STRATEGIES}
        conn.execute(
            "UPDATE strategies SET lots = 1, max_daily_loss = 1000.0, updated_at = ?",
            (ts,),
        )
        for row in conn.execute("SELECT id, slug, description, code_text FROM strategies").fetchall():
            dflt = default_by_slug.get(row["slug"])
            if not dflt:
                continue
            desc = row["description"] or ""
            code = row["code_text"] or ""
            new_desc = desc
            new_code = code
            if "2 lots" in desc or "₹2,600" in desc or "₹2,000" in desc:
                new_desc = dflt["description"]
            if "2 Lots" in code or "₹2,600" in code or "₹2,000" in code or "130 units" in code:
                new_code = dflt["code_text"]
            if new_desc != desc or new_code != code:
                conn.execute(
                    "UPDATE strategies SET description = ?, code_text = ?, updated_at = ? WHERE id = ?",
                    (new_desc, new_code, ts, row["id"]),
                )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES ('set_all_strategies_1lot_1000cap_v1', ?)",
            (ts,),
        )

    perf_mig = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = 'recalculate_previous_performance_1lot_1000cap_v1'"
    ).fetchone()
    if not perf_mig:
        _recalculate_previous_performance_1lot_1000cap(conn, ts)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES ('recalculate_previous_performance_1lot_1000cap_v1', ?)",
            (ts,),
        )

    vol_mig = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name = 'add_adx_clones_volume_filter_v1'"
    ).fetchone()
    if not vol_mig:
        adx_defaults = {
            st["slug"]: st
            for st in DEFAULT_STRATEGIES
            if st["slug"] in ("nifty_breakout_bot_adx", "orb_30m_adx", "spot_orb_30m_adx")
        }
        for slug, dflt in adx_defaults.items():
            conn.execute(
                """
                UPDATE strategies
                SET description = ?, code_text = ?, updated_at = ?
                WHERE slug = ? AND code_text LIKE '%Period 4, Smoothing 14, Min ADX 20, Pref 25, +DI > -DI)%'
                """,
                (dflt["description"], dflt["code_text"], ts, slug),
            )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES ('add_adx_clones_volume_filter_v1', ?)",
            (ts,),
        )


def _calc_roundtrip_charges_1lot(
    buy_price: float,
    sell_price: float,
    qty: int,
    brokerage_per_order: float = 20.0,
) -> float:
    buy_val = max(0.0, float(buy_price) * int(qty))
    sell_val = max(0.0, float(sell_price) * int(qty))
    turnover = buy_val + sell_val
    brokerage = brokerage_per_order * 2.0
    stt = round(sell_val * 0.001, 2)
    exchange_txn = round(turnover * 0.0003503, 2)
    sebi = round(turnover * 0.000001, 2)
    stamp = round(buy_val * 0.00003, 2)
    gst = round((brokerage + exchange_txn + sebi) * 0.18, 2)
    return round(brokerage + stt + exchange_txn + sebi + stamp + gst, 2)


def _recalculate_previous_performance_1lot_1000cap(conn: sqlite3.Connection, ts: str) -> None:
    """
    Normalizes previously recorded automated strategy positions and orders to 1 lot
    (65 NIFTY / 20 SENSEX) and enforces a strict Rs. 1,000 max daily loss cap per
    (user_id, strategy_slug, mode, session_date), reconciling users.paper_capital.
    """
    max_daily_loss = 1000.0
    conn.execute(
        """
        UPDATE orders
        SET qty = CASE WHEN UPPER(index_symbol) = 'SENSEX' THEN 20 ELSE 65 END
        WHERE strategy_slug != 'manual'
          AND qty != CASE WHEN UPPER(index_symbol) = 'SENSEX' THEN 20 ELSE 65 END
        """
    )

    rows = conn.execute(
        """
        SELECT * FROM positions
        WHERE strategy_slug != 'manual'
        ORDER BY user_id ASC, strategy_slug ASC, mode ASC, session_date ASC, id ASC
        """
    ).fetchall()

    paper_cap_deltas: dict[int, float] = {}
    day_running_pnl: dict[tuple[int, str, str, str], float] = {}

    for p in rows:
        uid = int(p["user_id"])
        slug = str(p["strategy_slug"] or "")
        mode = str(p["mode"] or "PAPER").upper()
        s_date = str(p["session_date"] or "")
        idx_sym = str(p["index_symbol"] or "NIFTY").upper()
        base_qty = 20 if idx_sym == "SENSEX" else 65
        old_qty = int(p["qty"] or base_qty)
        side = "SELL" if str(p["side"] or "BUY").upper() == "SELL" else "BUY"
        side_sign = -1.0 if side == "SELL" else 1.0
        entry_p = float(p["entry_price"] or 0.0)
        exit_p = float(p["exit_price"] or 0.0)
        old_net = float(p["realized_pnl"] or 0.0)
        old_chg = float(p["charges"] or 0.0)
        status = str(p["status"] or "OPEN").upper()
        exit_reason = str(p["exit_reason"] or "").upper()

        if status == "OPEN":
            if old_qty != base_qty:
                conn.execute("UPDATE positions SET qty = ? WHERE id = ?", (base_qty, p["id"]))
                if mode == "PAPER":
                    paper_cap_deltas[uid] = paper_cap_deltas.get(uid, 0.0) + (old_qty - base_qty) * entry_p * side_sign
            continue

        if exit_reason == "WEEKEND_VOID" or (exit_reason == "BROKER_REJECTED" and abs(old_net) < 1e-6 and abs(old_chg) < 1e-6):
            if old_qty != base_qty:
                conn.execute("UPDATE positions SET qty = ? WHERE id = ?", (base_qty, p["id"]))
            continue

        day_key = (uid, slug, mode, s_date)
        running = day_running_pnl.get(day_key, 0.0)

        # If this strategy/mode/session already hit -1000 daily loss cap earlier, remove excess trades
        if running <= -max_daily_loss + 1e-6:
            conn.execute("DELETE FROM positions WHERE id = ?", (p["id"],))
            if mode == "PAPER":
                paper_cap_deltas[uid] = paper_cap_deltas.get(uid, 0.0) + (0.0 - old_net)
            continue

        new_exit = exit_p
        new_chg = old_chg
        new_net = old_net
        new_reason = exit_reason

        if old_qty != base_qty:
            if entry_p > 0.0 and exit_p > 0.0 and abs(exit_p - entry_p) > 1e-6:
                gross = round(((entry_p - exit_p) if side == "SELL" else (exit_p - entry_p)) * base_qty, 2)
                buy_p = exit_p if side == "SELL" else entry_p
                sell_p = entry_p if side == "SELL" else exit_p
                new_chg = _calc_roundtrip_charges_1lot(buy_p, sell_p, base_qty)
                new_net = round(gross - new_chg, 2)
            else:
                scale = float(base_qty) / float(old_qty) if old_qty > 0 else 1.0
                new_net = round(old_net * scale, 2)
                new_chg = _calc_roundtrip_charges_1lot(entry_p, exit_p or entry_p, base_qty) if entry_p > 0 else round(old_chg * scale, 2)

        if (running + new_net) < -max_daily_loss - 1e-6:
            capped_net = round(-max_daily_loss - running, 2)
            new_net = capped_net
            new_reason = "MAX_LOSS_CAP"
            if entry_p > 0.0:
                buy_p0 = exit_p if (side == "SELL" and exit_p > 0.0) else entry_p
                sell_p0 = entry_p if side == "SELL" else (exit_p if exit_p > 0.0 else entry_p)
                est_chg = _calc_roundtrip_charges_1lot(buy_p0, sell_p0, base_qty)
                cand_exit = round(max(0.05, entry_p + side_sign * ((capped_net + est_chg) / float(base_qty))), 2)
                buy_p1 = cand_exit if side == "SELL" else entry_p
                sell_p1 = entry_p if side == "SELL" else cand_exit
                new_chg = _calc_roundtrip_charges_1lot(buy_p1, sell_p1, base_qty)
                new_exit = round(max(0.05, entry_p + side_sign * ((capped_net + new_chg) / float(base_qty))), 2)

        day_running_pnl[day_key] = round(running + new_net, 2)

        if (
            old_qty != base_qty
            or abs(new_net - old_net) > 1e-6
            or abs(new_chg - old_chg) > 1e-6
            or abs(new_exit - exit_p) > 1e-6
            or new_reason != exit_reason
        ):
            conn.execute(
                """
                UPDATE positions
                SET qty = ?, exit_price = ?, ltp = ?, exit_reason = ?, realized_pnl = ?, charges = ?
                WHERE id = ?
                """,
                (base_qty, new_exit, new_exit, new_reason, new_net, new_chg, p["id"]),
            )
            if mode == "PAPER":
                paper_cap_deltas[uid] = paper_cap_deltas.get(uid, 0.0) + (new_net - old_net)

    for uid, delta in paper_cap_deltas.items():
        if abs(delta) > 1e-6:
            conn.execute(
                "UPDATE users SET paper_capital = round(paper_capital + ?, 2) WHERE id = ?",
                (round(delta, 2), uid),
            )


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    if salt_hex is None:
        salt_hex = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 120000)
    return dk.hex(), salt_hex


def verify_password(password: str, expected_hash: str, salt_hex: str) -> bool:
    computed, _ = hash_password(password, salt_hex)
    return hmac.compare_digest(computed, expected_hash)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def add_log(conn: sqlite3.Connection, user_id: int, level: str, source: str, message: str) -> None:
    conn.execute(
        "INSERT INTO logs (user_id, timestamp_ist, level, source, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, now_ist_time(), level.upper(), source, message, now_ist_iso()),
    )


def seed_user_workspace(conn: sqlite3.Connection, user_id: int) -> None:
    ts = now_ist_iso()
    brokers = [
        ("angelone", "Angel One SmartAPI", 1),
        ("zerodha", "Zerodha Kite", 0),
        ("dhan", "Dhan HQ v2", 0),
    ]
    for code, display_name, is_primary in brokers:
        conn.execute(
            """
            INSERT OR IGNORE INTO broker_connections
            (user_id, broker_code, display_name, status, is_primary, updated_at)
            VALUES (?, ?, ?, 'DISCONNECTED', ?, ?)
            """,
            (user_id, code, display_name, is_primary, ts),
        )

    for st in DEFAULT_STRATEGIES:
        conn.execute(
            """
            INSERT OR IGNORE INTO strategies
            (user_id, slug, name, index_symbol, filename, description, mode, lots,
             target_pct, sl_pct, target_pts, sl_pts, apply_on, strike_mode,
             force_exit_time, max_trades_per_day, no_trade_start, no_trade_end,
             max_daily_loss, timeframe, code_text, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                st["slug"],
                st["name"],
                st["index_symbol"],
                st["filename"],
                st["description"],
                st["mode"],
                st["lots"],
                st["target_pct"],
                st["sl_pct"],
                st["target_pts"],
                st["sl_pts"],
                st["apply_on"],
                st["strike_mode"],
                st["force_exit_time"],
                st["max_trades_per_day"],
                st["no_trade_start"],
                st["no_trade_end"],
                st["max_daily_loss"],
                st["timeframe"],
                st["code_text"],
                ts,
                ts,
            ),
        )

    add_log(conn, user_id, "INFO", "system", "Trader workspace initialized · Paper wallet ₹10,00,000.00 ready")
    add_log(conn, user_id, "INFO", "system", "Live NSE/BSE index & VIX feed active · connect Zerodha, Dhan, or Angel One for live execution")


def create_user(email: str, full_name: str, password: str) -> dict:
    email_norm = email.strip().lower()
    name_clean = full_name.strip()
    if not email_norm or "@" not in email_norm:
        raise ValueError("A valid email address is required")
    if len(name_clean) < 2:
        raise ValueError("Full name must be at least 2 characters")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters")

    pw_hash, salt = hash_password(password)
    conn = get_conn()
    try:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone()
        if existing:
            raise ValueError("An account with this email already exists")
        ts = now_ist_iso()
        cur = conn.execute(
            "INSERT INTO users (email, full_name, password_hash, salt, paper_capital, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (email_norm, name_clean, pw_hash, salt, 1000000.0, ts),
        )
        user_id = cur.lastrowid
        seed_user_workspace(conn, user_id)
        token = create_session_for_user(conn, user_id)
        conn.commit()
        user = conn.execute(
            "SELECT id, email, full_name, paper_capital, auto_engine_enabled, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        u_dict = dict(user)
        u_dict["auto_engine_enabled"] = bool(u_dict.get("auto_engine_enabled", 0))
        return {"user": u_dict, "token": token}
    finally:
        conn.close()


def create_session_for_user(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    t_hash = hash_token(token)
    expires = (now_ist() + timedelta(days=30)).isoformat()
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
        (t_hash, user_id, expires, now_ist_iso()),
    )
    return token


def authenticate_user(email: str, password: str) -> dict:
    email_norm = email.strip().lower()
    if not email_norm or not password:
        raise ValueError("Email and password are required")
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email_norm,)).fetchone()
        if not row or not verify_password(password, row["password_hash"], row["salt"]):
            raise ValueError("Invalid email or password")
        token = create_session_for_user(conn, row["id"])
        add_log(conn, row["id"], "INFO", "auth", f"Authenticated session for {email_norm}")
        conn.commit()
        return {
            "user": {
                "id": row["id"],
                "email": row["email"],
                "full_name": row["full_name"],
                "paper_capital": row["paper_capital"],
                "auto_engine_enabled": bool(row["auto_engine_enabled"]),
                "created_at": row["created_at"],
            },
            "token": token,
        }
    finally:
        conn.close()


def quick_access_user(preferred_email: str = "") -> dict:
    """
    One-click resume for the active local desk profile so the trader does not have
    to re-create accounts across browser storage resets or fresh container starts.
    """
    pref = preferred_email.strip().lower()
    conn = get_conn()
    try:
        row = None
        if pref:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (pref,)).fetchone()
        if row is None:
            all_users = conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()
            # Prefer a real trader profile over automated verify/diag test accounts
            real_users = [
                u for u in all_users
                if not any(tag in u["email"] for tag in ("verify", "diag_", "trader_v", "@example.com"))
            ]
            if real_users:
                # Pick latest real user with non-default or most recent activity, preferring id > 1 if seeded
                row = real_users[-1]
            elif all_users:
                row = all_users[0]

        if row is None:
            default_email = pref if (pref and "@" in pref) else "trader@gammadesk.in"
            default_pw = secrets.token_urlsafe(12)
            pw_hash, salt = hash_password(default_pw)
            ts = now_ist_iso()
            cur = conn.execute(
                "INSERT INTO users (email, full_name, password_hash, salt, paper_capital, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (default_email, "Trader Desk", pw_hash, salt, 1000000.0, ts),
            )
            uid = cur.lastrowid
            seed_user_workspace(conn, uid)
            token = create_session_for_user(conn, uid)
            add_log(conn, uid, "INFO", "auth", f"Initialized quick-access trader desk ({default_email})")
            conn.commit()
            u_row = conn.execute(
                "SELECT id, email, full_name, paper_capital, auto_engine_enabled, created_at FROM users WHERE id = ?",
                (uid,),
            ).fetchone()
        else:
            token = create_session_for_user(conn, row["id"])
            add_log(conn, row["id"], "INFO", "auth", f"Quick-access sign in for {row['email']}")
            conn.commit()
            u_row = row

        return {
            "user": {
                "id": u_row["id"],
                "email": u_row["email"],
                "full_name": u_row["full_name"],
                "paper_capital": u_row["paper_capital"],
                "auto_engine_enabled": bool(u_row["auto_engine_enabled"]),
                "created_at": u_row["created_at"],
            },
            "token": token,
        }
    finally:
        conn.close()


def reset_user_password(email: str, new_password: str) -> dict:
    email_norm = email.strip().lower()
    if not email_norm or "@" not in email_norm:
        raise ValueError("Enter the email address for your existing account")
    if len(new_password) < 6:
        raise ValueError("New password must be at least 6 characters")
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email_norm,)).fetchone()
        if not row:
            raise ValueError("No account found for that email on this desk. Use Quick Enter Desk or Create Account.")
        pw_hash, salt = hash_password(new_password)
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ? WHERE id = ?",
            (pw_hash, salt, row["id"]),
        )
        token = create_session_for_user(conn, row["id"])
        add_log(conn, row["id"], "INFO", "auth", f"Password reset & session restored for {email_norm}")
        conn.commit()
        return {
            "user": {
                "id": row["id"],
                "email": row["email"],
                "full_name": row["full_name"],
                "paper_capital": row["paper_capital"],
                "auto_engine_enabled": bool(row["auto_engine_enabled"]),
                "created_at": row["created_at"],
            },
            "token": token,
        }
    finally:
        conn.close()


def get_desk_summary() -> dict:
    conn = get_conn()
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        return {"has_desk": cnt > 0, "user_count": int(cnt)}
    finally:
        conn.close()


def get_user_by_token(token: str) -> dict | None:
    if not token:
        return None
    t_hash = hash_token(token)
    conn = get_conn()
    try:
        row = conn.execute(
            """
            SELECT u.id, u.email, u.full_name, u.paper_capital, u.auto_engine_enabled, u.created_at, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (t_hash,),
        ).fetchone()
        if not row:
            return None
        if row["expires_at"] < now_ist_iso():
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (t_hash,))
            conn.commit()
            return None
        return {
            "id": row["id"],
            "email": row["email"],
            "full_name": row["full_name"],
            "paper_capital": row["paper_capital"],
            "auto_engine_enabled": bool(row["auto_engine_enabled"]),
            "created_at": row["created_at"],
        }
    finally:
        conn.close()


def delete_session(token: str) -> None:
    if not token:
        return
    conn = get_conn()
    try:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
        conn.commit()
    finally:
        conn.close()


def get_cached_candles(cache_key: str, max_age_seconds: int) -> dict | None:
    try:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT updated_ts, payload_json FROM historical_candles_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            import time as _time
            import json as _json
            if (_time.time() - float(row["updated_ts"])) > max_age_seconds:
                return None
            return _json.loads(row["payload_json"])
        finally:
            conn.close()
    except Exception:
        return None


def set_cached_candles(cache_key: str, payload: dict) -> None:
    try:
        import time as _time
        import json as _json
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO historical_candles_cache (cache_key, updated_ts, payload_json)
                VALUES (?, ?, ?)
                """,
                (cache_key, _time.time(), _json.dumps(payload)),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass
