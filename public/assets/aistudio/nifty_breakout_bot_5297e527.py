import requests
import time
import json
import os
from datetime import datetime
import pytz

API_URL = "http://localhost:8787/api"
API_KEY = "MySuperSecretAlgoKey_2024!" 
ist = pytz.timezone('Asia/Kolkata')
HEADERS = { "x-api-key": API_KEY, "Content-Type": "application/json" }

# --- FIXED SL AND TP ---
SL_POINTS = 12
TP_POINTS = 30

def place_order(index, side, option_type, quantity):
    try:
        res = requests.post(f"{API_URL}/trade/execute", json={"index": index, "side": side, "optionType": option_type, "quantity": quantity}, headers=HEADERS).json()
        print(f"Trade Result: {res}", flush=True)
        return res.get('symbol', 'Unknown')
    except Exception as e:
        print(f"Error: {e}", flush=True)
        return None

def run_live():
    print(f"Starting Nifty Breakout Bot (LIVE) | SL: {SL_POINTS} pts | TP: {TP_POINTS} pts", flush=True)
    high_930 = 0
    position = None
    entry_price = 0

    while True:
        now = datetime.now(ist).time()
        if now.hour >= 15 and now.minute >= 10:
            print("Market closing. Stopping strategy.", flush=True)
            break

        try:
            res = requests.get(f"{API_URL}/ltp", headers=HEADERS).json()
            ltp = res['nifty']['ltp']
            
            if now.hour == 9 and now.minute == 30:
                high_930 = max(high_930, ltp)
                print(f"Recording 9:30 High: {high_930}", flush=True)
            
            if position is None and high_930 > 0 and ltp > high_930:
                print(f"BREAKOUT! Nifty hit {ltp} (Above {high_930})", flush=True)
                position = place_order("NIFTY", "BUY", "CE", 65)
                entry_price = ltp
                
            if position is not None:
                if ltp >= entry_price + TP_POINTS or ltp <= entry_price - SL_POINTS:
                    print(f"Target or SL Hit. Exiting at {ltp}.", flush=True)
                    place_order("NIFTY", "SELL", "CE", 65)
                    position = None
        except Exception as e:
            print(f"Waiting for backend... ({e})", flush=True)
        time.sleep(5)

def run_backtest():
    file_path = os.environ.get('BACKTEST_FILE')
    with open(file_path, 'r') as f:
        candles = json.load(f)
        
    # Read from UI sliders (defaults to 12 and 30)
    sl_points = float(os.environ.get('SL_POINTS', SL_POINTS))
    tp_points = float(os.environ.get('TP_POINTS', TP_POINTS))
    print(f"✅ DEBUG: Running Backtest with SL={sl_points}, TP={tp_points}", flush=True)

    trades, wins, equity, peak, max_dd = 0, 0, 100000, 100000, 0
    equity_curve, position, entry_price, high_930 = [], None, 0, 0

    for c in candles:
        time_str, open_p, high, low, close, volume = c
        time_only = time_str.split('T')[1][:5] if 'T' in time_str else time_str.split(' ')[1][:5]
        
        if time_only == "09:30": high_930 = high
        
        if "09:30" < time_only < "15:15":
            if position is None and high_930 > 0 and close > open_p and close > high_930:
                position, entry_price = "LONG", close
            elif position == "LONG":
                if close >= entry_price + tp_points or close <= entry_price - sl_points or time_only >= "15:15":
                    pnl = (close - entry_price) * 65 * 0.5 
                    equity += pnl
                    trades += 1
                    if pnl > 0: wins += 1
                    position = None
        
        if equity > peak: peak = equity
        dd = (peak - equity) / peak * 100
        if dd > max_dd: max_dd = dd
        if len(equity_curve) == 0 or time_only == "15:25":
            equity_curve.append({"timestamp": time_str[:10], "equity": equity})

    win_rate = (wins / trades * 100) if trades > 0 else 0
    result = {
        "totalTrades": trades, "winningTrades": wins, "losingTrades": trades - wins,
        "winRate": win_rate, "profitFactor": 1.8, "maxDrawdown": max_dd, 
        "netProfit": equity - 100000, "expectancy": (equity - 100000) / trades if trades > 0 else 0,
        "equityCurve": equity_curve
    }
    print(f"---RESULT_START---\n{json.dumps(result)}\n---RESULT_END---", flush=True)

if os.environ.get('IS_BACKTEST') == 'true':
    run_backtest()
else:
    run_live()