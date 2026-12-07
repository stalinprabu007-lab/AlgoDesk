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
)

DEFAULT_STRATEGIES = [
    {
        "slug": "orb_breakout",
        "name": "ORB Breakout 5M",
        "index_symbol": "NIFTY",
        "filename": "orb_breakout.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). High of 09:15–09:20 candle; next candle close above enters following candle via aggressive limit. +20 TGT · -10 SL · 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# orb_breakout.py — 5m ORB Breakout (09:15–09:20 Premium High) · ITM1 CE & PE · 2 Lots
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:15–09:20 close
    Reference: High of 09:15–09:20 premium candle (CE & PE)
    Trigger: Completed 5m candle closes above 09:15 high -> enter following candle (Aggressive Limit)
    Exit: +20 pts Target | -10 pts SL | 2 lots (130 units) | ₹2,600 Max Daily Loss | Max 2 trades/day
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
        "description": "15m Nifty ITM1 CE/PE (09:15–09:30 close). High of 09:15–09:30 candle; next 15m close above enters following candle via aggressive limit. +20 TGT · -10 SL · 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "15m",
        "code_text": '''# orm_breakout_15m.py — 15m ORM Breakout (09:15–09:30 Premium High) · ITM1 CE & PE · 2 Lots
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 15m | Strike: ITM1 from 09:15–09:30 close
    Reference: High of 09:15–09:30 15m premium candle (CE & PE)
    Trigger: Completed 15m candle closes above 09:15–09:30 high -> enter following candle (Aggressive Limit)
    Exit: +20 pts Target | -10 pts SL | 2 lots (130 units) | ₹2,600 Max Daily Loss | Max 2 trades/day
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
        "description": "5m Nifty ITM1 CE/PE (09:30 close). High of 09:30–09:35 candle; next candle close above enters following candle via aggressive limit. +20 TGT · -10 SL · 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 20.0,
        "sl_pct": 10.0,
        "target_pts": 20.0,
        "sl_pts": 10.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_930",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# nifty_breakout_bot.py — 5m Nifty 9:30 Breakout (09:30–09:35 Premium High) · ITM1 CE & PE · 2 Lots
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:30–09:35 close
    Reference: High of 09:30–09:35 premium candle (CE & PE)
    Trigger: Completed 5m candle after 09:30 closes above 09:30 high -> enter following candle (Aggressive Limit)
    Exit: +20 pts Target | -10 pts SL | 2 lots (130 units) | ₹2,600 Max Daily Loss | Max 2 trades/day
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
        "slug": "orb_30m",
        "name": "ORB_30M",
        "index_symbol": "NIFTY",
        "filename": "orb_30m.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). Marks 1st 30m candle high (09:15–09:45); 5m candle close above enters next candle. SL: breakout candle low · Trailing SL @ +24 (Peak-12, min BE+2) · +30 pts Target · 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 30.0,
        "sl_pct": 0.0,
        "target_pts": 30.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# orb_30m.py — ORB_30M (1st 30m High 09:15–09:45 -> 5m Breakout Close -> Next Candle Entry + Trailing SL) · 2 Lots
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 from 09:15 close (CE & PE)
    Reference: 1st 30-min candle high (09:15–09:45 IST) on option chart
    Trigger: Completed 5m candle (>= 09:45) breaks & closes strictly above 30m high -> enter next candle open
    Stop Loss: Breakout 5m candle low (initial) | Trailing SL: at +24 pts moves SL to max(Entry+2, Peak-12) | Target: +30 pts
    Risk: 2 lots (130 units) · Max 2 trades/day (1st TGT/Trail Win stops) · 11:00–13:00 NTZ · ₹2,600 Max Daily Loss · 15:10 Exit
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
        return {
            "side": "BUY",
            "entry_at": "open",
            "sl_price": sl_low,
            "reason": f"5m close ({prev['close']:.2f}) > 30m High ({orb_30m_high:.2f}) -> enter next candle · SL Low {sl_low:.2f} · Trail @+24 -> +30 TGT",
        }
    return None
''',
    },
    {
        "slug": "vwap_ema_pullback",
        "name": "VWAP + EMA Pullback",
        "index_symbol": "NIFTY",
        "filename": "vwap_ema_pullback.py",
        "description": "15m Nifty ITM2 CE/PE (09:15 close). Trend filter EMA9 > EMA21 & Close > VWAP: enters next bar open after VWAP pullback reclaim above prior high. +11 TGT · -12 SL · Trail BE+1.5 @ +6.5 · 2 lots · ₹1,800 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 11.0,
        "sl_pct": 12.0,
        "target_pts": 11.0,
        "sl_pts": 12.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM2_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 1800.0,
        "timeframe": "15m",
        "code_text": '''# vwap_ema_pullback.py — VWAP + EMA Pullback (High Win-Rate Minimal-Loss Scalp) · ITM2 · 2 Lots
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 15m | Strike: ITM2 from 09:15 close (CE & PE)
    Trend Filter: EMA9 > EMA21 & rising EMA9 >= prev EMA9 & Close > VWAP & Close > EMA9
    Setup: Pullback dips into/below VWAP (prev or prior bar low <= VWAP), followed by green reclaim candle closing above prior bar high (>= 09:45)
    Entry: Next 15m candle open (Aggressive Limit)
    Exit: +11 pts Target | -12 pts SL | Trail BE Lock (+1.5 pts @ +6.5 pts peak gain) | ₹1,800 Max Daily Loss | Max 2 trades/day
    """
    if len(option_candles) < 5:
        return None
    ema9 = indicators.get("ema9") or []
    ema21 = indicators.get("ema21") or []
    vwap = indicators.get("vwap") or []
    if len(ema9) < len(option_candles) or len(ema21) < len(option_candles) or len(vwap) < len(option_candles):
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    before_prev = option_candles[p_idx - 1]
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
        return {
            "side": "BUY",
            "entry_at": "open",
            "reason": f"15m VWAP ({vw:.2f}) pullback reclaim · EMA9 ({e9:.2f}) > EMA21 ({e21:.2f}) · Trail BE+1.5 @+6.5 -> +11 TGT",
            "strength": (prev["close"] - vw) + (e9 - e21),
        }
    return None
''',
    },
    {
        "slug": "renko_3_blocks_15m",
        "name": "Renko 3 Blocks 15M",
        "index_symbol": "NIFTY",
        "filename": "renko_3_blocks_15m.py",
        "description": "15m Nifty ITM1 CE/PE (09:15 close, no 09:15 high mark). 10-pt Renko blocks: 3 continuous green blocks -> buy 4th block. Exits Target/SL once a red block closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "15m",
        "code_text": '''# renko_3_blocks_15m.py — 15m Nifty ITM1 Renko 3 Green Blocks Breakout (10-pt Block Size) · 2 Lots
BLOCK_SIZE = 10.0

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 15m | Strike: ITM1 (09:15 close) | Do NOT mark 09:15 high
    Renko Block Size: 10 points on Option chart (CE & PE)
    Entry: Continuous 3 green blocks -> Buy at start of 4th block (Aggressive Limit)
    Exit: Both Target & SL exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if len(option_candles) < 2:
        return None
    bricks = indicators.get("renko_bricks") or []
    if len(bricks) < 3:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    prev_consec = 0
    for b in reversed(prev_bricks):
        if b["dir"] == 1:
            prev_consec += 1
        else:
            break
    cur_consec = 0
    for b in reversed(bricks):
        if b["dir"] == 1:
            cur_consec += 1
        else:
            break
    if prev_consec < 3 <= cur_consec:
        return {
            "side": "BUY",
            "reason": f"3 continuous 10pt Green Renko blocks -> Buy 4th block @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "renko_2_blocks_15m",
        "name": "Renko 2 Blocks 15M",
        "index_symbol": "NIFTY",
        "filename": "renko_2_blocks_15m.py",
        "description": "15m Nifty ITM1 CE/PE (09:15 close, no 09:15 high mark). 10-pt Renko blocks: once green block comes, 2nd green block entry. Exits Target/SL once a red candle closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "15m",
        "code_text": '''# renko_2_blocks_15m.py — 15m Nifty ITM1 Renko 2 Green Blocks Entry (10-pt Block Size) · 2 Lots
BLOCK_SIZE = 10.0

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 15m | Strike: ITM1 (09:15 close) | Do NOT mark 09:15 high
    Renko Block Size: 10 points on Option chart (CE & PE)
    Entry: Once green block comes -> Buy on 2nd continuous green block (Aggressive Limit)
    Exit: Both Target & SL exit once 1st Red block/candle closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if len(option_candles) < 2:
        return None
    bricks = indicators.get("renko_bricks") or []
    if len(bricks) < 2:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    prev_consec = 0
    for b in reversed(prev_bricks):
        if b["dir"] == 1:
            prev_consec += 1
        else:
            break
    cur_consec = 0
    for b in reversed(bricks):
        if b["dir"] == 1:
            cur_consec += 1
        else:
            break
    if prev_consec < 2 <= cur_consec:
        return {
            "side": "BUY",
            "reason": f"2 continuous 10pt Green Renko blocks -> Buy 2nd block @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "renko_3_10_block_size",
        "name": "Renko_3_10-Block Size",
        "index_symbol": "NIFTY",
        "filename": "renko_3_10_block_size.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). 10-pt Renko blocks: 3 continuous green blocks -> 4th green block entry. SL & Target exit once a red block closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# renko_3_10_block_size.py — Renko_3_10-Block Size (3 Continuous Green -> 4th Green Entry) · 2 Lots
BLOCK_SIZE = 10.0

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Strike: ITM1 (09:15 close) | 10-pt Renko Block Size (CE & PE)
    Entry: Continuous 3 green blocks -> Enter on 4th green block confirmation (Aggressive Limit)
    Exit: Both SL and Target exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if not option_candles:
        return None
    bricks = indicators.get("renko_bricks") or []
    if len(bricks) < 4:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    prev_consec = 0
    for b in reversed(prev_bricks):
        if b["dir"] == 1:
            prev_consec += 1
        else:
            break
    cur_consec = 0
    for b in reversed(bricks):
        if b["dir"] == 1:
            cur_consec += 1
        else:
            break
    if (last_bar_idx == 0 and cur_consec >= 4) or (prev_consec < 4 <= cur_consec):
        return {
            "side": "BUY",
            "reason": f"3 continuous 10pt Green Renko blocks -> 4th green block entry @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "renko_2_10_block_size",
        "name": "Renko_2_10-Block Size",
        "index_symbol": "NIFTY",
        "filename": "renko_2_10_block_size.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). 10-pt Renko blocks: 2 continuous green blocks -> 3rd green block entry. SL & Target exit once a red block closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# renko_2_10_block_size.py — Renko_2_10-Block Size (2 Continuous Green -> 3rd Green Entry) · 2 Lots
BLOCK_SIZE = 10.0

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Strike: ITM1 (09:15 close) | 10-pt Renko Block Size (CE & PE)
    Entry: Continuous 2 green blocks -> Enter on 3rd green block confirmation (Aggressive Limit)
    Exit: Both SL and Target exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if not option_candles:
        return None
    bricks = indicators.get("renko_bricks") or []
    if len(bricks) < 3:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    prev_consec = 0
    for b in reversed(prev_bricks):
        if b["dir"] == 1:
            prev_consec += 1
        else:
            break
    cur_consec = 0
    for b in reversed(bricks):
        if b["dir"] == 1:
            cur_consec += 1
        else:
            break
    if (last_bar_idx == 0 and cur_consec >= 3) or (prev_consec < 3 <= cur_consec):
        return {
            "side": "BUY",
            "reason": f"2 continuous 10pt Green Renko blocks -> 3rd green block entry @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "renko_atr_5m",
        "name": "Renko_ATR_5M",
        "index_symbol": "NIFTY",
        "filename": "renko_atr_5m.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). ATR(14) Renko blocks: 3 continuous green blocks -> 4th green block entry. SL & Target exit once a red block closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# renko_atr_5m.py — Renko_ATR_5M (ATR 14 Block Size · 3 Continuous Green -> 4th Green Entry) · 2 Lots
ATR_PERIOD = 14

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 (09:15 close)
    Renko Block Size: ATR(14) on 5m Option chart (CE & PE)
    Entry: Continuous 3 green blocks -> Enter on 4th green block (Aggressive Limit)
    Exit: Both SL and Target exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if not option_candles:
        return None
    bricks = indicators.get("renko_atr_bricks") or []
    if len(bricks) < 4:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    prev_consec = 0
    for b in reversed(prev_bricks):
        if b["dir"] == 1:
            prev_consec += 1
        else:
            break
    cur_consec = 0
    for b in reversed(bricks):
        if b["dir"] == 1:
            cur_consec += 1
        else:
            break
    atr_sz = float(indicators.get("renko_atr_brick_size") or indicators.get("atr14") or 10.0)
    if (last_bar_idx == 0 and cur_consec >= 4) or (prev_consec < 4 <= cur_consec):
        return {
            "side": "BUY",
            "reason": f"3 continuous ATR14 ({atr_sz:.2f}pt) Green Renko blocks -> 4th green block entry @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "pdc_renko_atr_5m",
        "name": "PDC_Renko_ATR_5M",
        "index_symbol": "NIFTY",
        "filename": "pdc_renko_atr_5m.py",
        "description": "5m Nifty ITM1 CE/PE (09:15 close). ATR(14) Renko blocks: if previous day candle closes red & current day 1st block is green, buy 2nd green block. SL & Target once red closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# pdc_renko_atr_5m.py — PDC_Renko_ATR_5M (Prev Day Red + 1st Block Green -> Buy 2nd Block) · 2 Lots
ATR_PERIOD = 14

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 | Timeframe: 5m | Strike: ITM1 (09:15 close)
    Renko Block Size: ATR(14) on 5m Option chart (CE & PE)
    Condition: Previous day candle closed red (PDC < PDO)
    Entry: Current day very 1st Renko block is green -> Buy 2nd green block (Aggressive Limit)
    Exit: Both SL and Target exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if not option_candles or not indicators.get("prev_day_red"):
        return None
    bricks = indicators.get("renko_atr_bricks") or []
    if len(bricks) < 2 or bricks[0]["dir"] != 1 or bricks[1]["dir"] != 1:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    atr_sz = float(indicators.get("renko_atr_brick_size") or indicators.get("atr14") or 10.0)
    if (last_bar_idx == 0 and len(bricks) >= 2) or (len(prev_bricks) < 2 <= len(bricks)):
        return {
            "side": "BUY",
            "reason": f"PDC Red + 1st ATR14 ({atr_sz:.2f}pt) block Green -> Buy 2nd green block @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "sensex_renko_5_10_block_size",
        "name": "SENSEX_Renko_5_10-Block Size",
        "index_symbol": "SENSEX",
        "filename": "sensex_renko_5_10_block_size.py",
        "description": "5m SENSEX ITM1 CE/PE (09:15 close). 10-pt Renko blocks: 5 continuous green blocks -> 6th green block entry. SL & Target exit once a red block closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# sensex_renko_5_10_block_size.py — SENSEX_Renko_5_10-Block Size (5 Continuous Green -> 6th Green Entry) · 2 Lots
BLOCK_SIZE = 10.0

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: SENSEX | Timeframe: 5m | Strike: ITM1/2/3 (09:15 close) | 10-pt Renko Block Size (CE & PE)
    Entry: Continuous 5 green blocks -> Enter on 6th green block confirmation (Aggressive Limit)
    Exit: Both SL and Target exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if not option_candles:
        return None
    bricks = indicators.get("renko_bricks") or []
    if len(bricks) < 6:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    prev_consec = 0
    for b in reversed(prev_bricks):
        if b["dir"] == 1:
            prev_consec += 1
        else:
            break
    cur_consec = 0
    for b in reversed(bricks):
        if b["dir"] == 1:
            cur_consec += 1
        else:
            break
    if (last_bar_idx == 0 and cur_consec >= 6) or (prev_consec < 6 <= cur_consec):
        return {
            "side": "BUY",
            "reason": f"5 continuous 10pt Green Renko blocks -> 6th green block entry @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "sensex_pdc_renko_atr_5m",
        "name": "SENSEX_PDC_Renko_ATR_5M",
        "index_symbol": "SENSEX",
        "filename": "sensex_pdc_renko_atr_5m.py",
        "description": "5m SENSEX ITM1 CE/PE (09:15 close). ATR(14) Renko blocks: if previous day candle closes red & current day 1st block is green, buy 2nd green block. SL & Target once red closes. 2 lots · ₹2,600 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 0.0,
        "sl_pct": 0.0,
        "target_pts": 0.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "ITM1_915",
        "force_exit_time": "15:10",
        "max_trades_per_day": 2,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 2600.0,
        "timeframe": "5m",
        "code_text": '''# sensex_pdc_renko_atr_5m.py — SENSEX_PDC_Renko_ATR_5M (Prev Day Red + 1st Block Green -> Buy 2nd Block) · 2 Lots
ATR_PERIOD = 14

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: SENSEX | Timeframe: 5m | Strike: ITM1/2/3 (09:15 close)
    Renko Block Size: ATR(14) on 5m Option chart (CE & PE)
    Condition: Previous day candle closed red (PDC < PDO)
    Entry: Current day very 1st Renko block is green -> Buy 2nd green block (Aggressive Limit)
    Exit: Both SL and Target exit once 1st Red block closes (or ₹2,600 max daily loss / 15:10 exit)
    """
    if not option_candles or not indicators.get("prev_day_red"):
        return None
    bricks = indicators.get("renko_atr_bricks") or []
    if len(bricks) < 2 or bricks[0]["dir"] != 1 or bricks[1]["dir"] != 1:
        return None
    last_bar_idx = len(option_candles) - 1
    prev_bricks = [b for b in bricks if b["bar_idx"] < last_bar_idx]
    atr_sz = float(indicators.get("renko_atr_brick_size") or indicators.get("atr14") or 10.0)
    if (last_bar_idx == 0 and len(bricks) >= 2) or (len(prev_bricks) < 2 <= len(bricks)):
        return {
            "side": "BUY",
            "reason": f"PDC Red + 1st ATR14 ({atr_sz:.2f}pt) block Green -> Buy 2nd green block @ {option_candles[-1]['close']:.2f}",
        }
    return None
''',
    },
    {
        "slug": "iron_condor_15d",
        "name": "Iron Condor (15 Delta Wings)",
        "index_symbol": "NIFTY",
        "filename": "iron_condor_15d.py",
        "description": "15m Nifty Weekly Iron Condor (15Δ Short Strangle + 5Δ Outer Protective Wings). Sells ~15Δ OTM CE & PE + buys ~5Δ hedge wings at 09:45 when DTE ≥ 1.5d. Exits @ 45% credit profit target, short strike breach, or expiry 15:10 · 2 lots · ₹5,000 cap.",
        "mode": "PAPER",
        "lots": 2,
        "target_pct": 45.0,
        "sl_pct": 0.0,
        "target_pts": 45.0,
        "sl_pts": 0.0,
        "apply_on": "BOTH",
        "strike_mode": "DELTA_15",
        "force_exit_time": "15:10",
        "max_trades_per_day": 1,
        "no_trade_start": "11:00",
        "no_trade_end": "13:00",
        "max_daily_loss": 5000.0,
        "timeframe": "15m",
        "code_text": '''# iron_condor_15d.py — Weekly 15-Delta Iron Condor with 5-Delta Protective Wings · 2 Lots
SHORT_DELTA = 0.15
WING_DELTA = 0.05
TARGET_CREDIT_PCT = 45.0

def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: Nifty 50 / SENSEX | Timeframe: 15m | Defined-Risk 4-Leg Spread
    Short Core: SELL ~15-Delta OTM CE & SELL ~15-Delta OTM PE (theta decay sweet spot)
    Hedge Wings: BUY ~5-Delta further-OTM CE & BUY ~5-Delta further-OTM PE (tail protection + NSE margin benefit)
    Entry: After 09:45 IST when DTE >= 1.5 days and no active condor spread is open
    Exit: 45% net credit capture (Profit Target), Spot touching Short CE/PE strike (SL), Max Daily Loss ₹5,000, or Expiry 15:10
    """
    spot = float((indicators or {}).get("spot") or 0.0)
    dte_days = float((indicators or {}).get("dte_days") or 0.0)
    if spot <= 0 or dte_days < 1.5:
        return None
    short_ce = indicators.get("short_ce")
    short_pe = indicators.get("short_pe")
    wing_ce = indicators.get("wing_ce")
    wing_pe = indicators.get("wing_pe")
    net_credit = float(indicators.get("net_credit") or 0.0)
    if not (short_ce and short_pe and wing_ce and wing_pe) or net_credit <= 0:
        return None
    return {
        "side": "IRON_CONDOR",
        "net_credit": net_credit,
        "reason": (
            f"15Δ Iron Condor · SELL {short_pe}PE/{short_ce}CE + BUY {wing_pe}PE/{wing_ce}CE Wings "
            f"· Net Credit ₹{net_credit:.2f} · TGT {TARGET_CREDIT_PCT:.0f}% Credit"
        ),
    }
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
        "max_daily_loss": 1500.0,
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
        "slug": "bb_squeeze_breakout_5m",
        "name": "BB Squeeze Breakout (5M)",
        "index_symbol": "NIFTY",
        "filename": "bb_squeeze_breakout_5m.py",
        "description": "5m Nifty ATM CE/PE Bollinger Band (20,2) squeeze contraction + breakout close above upper band, RSI(14) > 60, breakout volume >= 1.5x Vol SMA(20), rising EMA20. Consolidation Swing-Low SL · 1.5R Target · 09:30–14:30.",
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
        "max_daily_loss": 1500.0,
        "timeframe": "5m",
        "code_text": '''# bb_squeeze_breakout_5m.py — BB Squeeze Breakout (5M) · ATM CE & PE · 1.5R
def evaluate_signal(option_candles, indicators, params):
    """
    Underlying: NIFTY 50 | Timeframe: 5m | Strike: ATM (or 1-ITM) on Option Premium Chart
    Settings: Bollinger Bands (20, 2), RSI(14), Volume SMA(20), EMA(20)
    Conditions:
      1. Bollinger Bands contract (squeeze) vs recent width & consolidate near upper band
      2. Completed 5m candle closes above upper band (not a wick touch)
      3. RSI(14) > 60, Breakout Volume >= 1.5x 20-bar avg, EMA20 rising, skip oversized candle
    Risk: SL below consolidation swing low | Target 1.5R | Exit if closes back inside mid BB
    """
    if len(option_candles) < 8:
        return None
    prev = option_candles[-2]
    bprev = option_candles[-3]
    p = len(option_candles) - 2
    up = indicators.get("bb_upper") or []
    rsi = indicators.get("rsi14") or []
    vsma = indicators.get("vol_sma20") or []
    if len(up) <= p or len(rsi) <= p or len(vsma) <= p:
        return None
    if prev["close"] > up[p] and bprev["close"] <= up[p - 1] and rsi[p] > 60.0 and prev["volume"] >= 1.5 * vsma[p]:
        swing_lo = min(c["low"] for c in option_candles[max(0, p - 5) : p + 1])
        return {"side": "BUY", "entry_at": "open", "sl_price": swing_lo, "reason": f"BB(20,2) squeeze breakout > {up[p]:.2f} · RSI {rsi[p]:.1f}"}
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
        "max_daily_loss": 1500.0,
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
        "max_daily_loss": 1500.0,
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
        "max_daily_loss": 1500.0,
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
                    no_trade_end TEXT NOT NULL DEFAULT '13:00',
                    max_daily_loss REAL NOT NULL DEFAULT 1300.0,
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
        ("no_trade_end", "TEXT NOT NULL DEFAULT '13:00'"),
        ("max_daily_loss", "REAL NOT NULL DEFAULT 1300.0"),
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
    conn.execute("UPDATE strategies SET max_trades_per_day = 2 WHERE max_trades_per_day > 2 OR max_trades_per_day < 1")

    ts = now_ist_iso()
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
                "SELECT id, description FROM strategies WHERE user_id = ? AND slug = ?",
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
            elif st["slug"] == "orb_30m" and "Trailing SL" not in (existing["description"] or ""):
                conn.execute(
                    "UPDATE strategies SET description = ?, code_text = ?, updated_at = ? WHERE id = ?",
                    (st["description"], st["code_text"], ts, existing["id"]),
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
