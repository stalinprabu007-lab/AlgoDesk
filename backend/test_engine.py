import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import market_data
import brokers
import db
import live_feed
import engine


class TestGammaDeskPythonEngine(unittest.TestCase):
    def test_black_scholes_call_put_parity_and_bounds(self):
        ce = market_data.black_scholes(25000.0, 25000.0, 7.0 / 365.0, 0.065, 0.14, "CE")
        pe = market_data.black_scholes(25000.0, 25000.0, 7.0 / 365.0, 0.065, 0.14, "PE")
        self.assertGreater(ce["price"], 50.0)
        self.assertGreater(pe["price"], 50.0)
        self.assertGreater(ce["delta"], 0.45)
        self.assertLess(pe["delta"], -0.40)

    def test_statutory_charges_calculation(self):
        self.assertEqual(market_data.INDEX_CONFIG["NIFTY"]["lot_size"], 65)
        self.assertEqual(market_data.INDEX_CONFIG["SENSEX"]["lot_size"], 20)
        chg = market_data.calculate_charges(200.0, 250.0, 65, brokerage_per_order=20.0)
        self.assertEqual(chg["brokerage"], 40.0)
        self.assertGreater(chg["stt"], 0.0)
        self.assertGreater(chg["gst"], 0.0)
        self.assertGreater(chg["total"], 40.0)

    def test_rfc6238_totp_length_and_digits(self):
        code = brokers.generate_totp("JBSWY3DPEHPK3PXP")
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

    def test_user_auth_and_password_hashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "test.db")
            db.init_db()
            created = db.create_user("trader@gammadesk.in", "Arjun Mehta", "Secret123!")
            self.assertEqual(created["user"]["email"], "trader@gammadesk.in")
            self.assertEqual(created["user"]["paper_capital"], 1000000.0)

            logged = db.authenticate_user("trader@gammadesk.in", "Secret123!")
            self.assertEqual(logged["user"]["id"], created["user"]["id"])
            fetched = db.get_user_by_token(logged["token"])
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched["full_name"], "Arjun Mehta")

            with self.assertRaises(ValueError):
                db.authenticate_user("trader@gammadesk.in", "WrongPassword")

    def test_itm1_strike_selection_from_915_close(self):
        res1 = market_data.select_itm1_strikes(24356.15, "NIFTY")
        self.assertEqual(res1["CE"], 24350)
        self.assertEqual(res1["PE"], 24400)

        res2 = market_data.select_itm1_strikes(23869.50, "NIFTY")
        self.assertEqual(res2["CE"], 23850)
        self.assertEqual(res2["PE"], 23900)

    def test_ema_crossover_vwap_and_prev_day_hl_signals(self):
        prev_day = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-03", "open": 120.0, "high": 145.0, "low": 100.0, "close": 135.0, "volume": 1000},
        ]
        # Rule 1 PDL Reversal: Open < PDL (100) and Close > PDL (100)
        cur_day = [
            {"ts": 10, "time": "09:15", "hhmm": "09:15", "date": "2026-11-04", "open": 95.0, "high": 108.0, "low": 94.0, "close": 106.0, "volume": 800},
            {"ts": 11, "time": "09:20", "hhmm": "09:20", "date": "2026-11-04", "open": 98.0, "high": 109.0, "low": 97.0, "close": 105.0, "volume": 900},
        ]
        inds = market_data.compute_option_indicators(cur_day, prev_day)
        self.assertEqual(inds["pdh"], 145.0)
        self.assertEqual(inds["pdl"], 100.0)
        sig = market_data.evaluate_option_strategy("prev_day_hl", cur_day, 1, inds)
        self.assertIsNotNone(sig)
        self.assertIn("PDL Reversal", sig["reason"])

        # EMA Crossover + VWAP on Option Chart
        opt_bars = []
        base_prices = [110.0, 108.0, 106.0, 105.0, 104.0, 103.0, 102.0, 102.0, 103.0, 104.0, 106.0, 112.0, 125.0]
        for idx_p, p in enumerate(base_prices):
            opt_bars.append(
                {
                    "ts": 100 + idx_p,
                    "time": f"09:{15 + idx_p * 5:02d}" if 15 + idx_p * 5 < 60 else f"10:{(15 + idx_p * 5) % 60:02d}",
                    "hhmm": f"09:{15 + idx_p * 5:02d}" if 15 + idx_p * 5 < 60 else f"10:{(15 + idx_p * 5) % 60:02d}",
                    "date": "2026-11-04",
                    "open": p - 1.5,
                    "high": p + 2.0,
                    "low": p - 2.0,
                    "close": p,
                    "volume": 1000,
                }
            )
        inds2 = market_data.compute_option_indicators(opt_bars, None)
        last_i = len(opt_bars) - 1
        self.assertGreater(inds2["ema9"][last_i], inds2["ema21"][last_i])
        self.assertGreater(opt_bars[last_i]["close"], inds2["vwap"][last_i])

    def test_no_trade_zone_and_default_strategies_migration(self):
        self.assertFalse(market_data.is_in_no_trade_zone("10:55", "11:00", "13:00"))
        self.assertTrue(market_data.is_in_no_trade_zone("11:00", "11:00", "13:00"))
        self.assertTrue(market_data.is_in_no_trade_zone("12:30", "11:00", "13:00"))
        self.assertFalse(market_data.is_in_no_trade_zone("13:00", "11:00", "13:00"))

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "mig.db")
            db.init_db()
            created = db.create_user("strat@gammadesk.in", "Strat User", "Secret123!")
            conn = db.get_conn()
            try:
                rows = conn.execute(
                    "SELECT slug, name, timeframe, lots, target_pts, sl_pts, apply_on, strike_mode, max_trades_per_day, max_daily_loss, force_exit_time FROM strategies WHERE user_id = ? ORDER BY id ASC",
                    (created["user"]["id"],),
                ).fetchall()
                slugs = [r["slug"] for r in rows]
                self.assertEqual(
                    slugs,
                    [
                        "orb_breakout",
                        "orm_breakout_15m",
                        "nifty_breakout_bot",
                        "orb_30m",
                        "renko_3_blocks_15m",
                        "renko_2_blocks_15m",
                        "renko_3_10_block_size",
                        "renko_2_10_block_size",
                        "renko_atr_5m",
                        "pdc_renko_atr_5m",
                        "sensex_renko_5_10_block_size",
                        "sensex_pdc_renko_atr_5m",
                    ],
                )
                by_slug = {r["slug"]: dict(r) for r in rows}
                # Locked ORB Breakout 5M & ORB Breakout 15M parameters
                self.assertEqual(by_slug["orb_breakout"]["name"], "ORB Breakout 5M")
                self.assertEqual(by_slug["orb_breakout"]["timeframe"], "5m")
                self.assertEqual(by_slug["orb_breakout"]["lots"], 2)
                self.assertEqual(by_slug["orb_breakout"]["target_pts"], 20.0)
                self.assertEqual(by_slug["orb_breakout"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["orb_breakout"]["max_daily_loss"], 2600.0)
                self.assertEqual(by_slug["orb_breakout"]["max_trades_per_day"], 2)

                self.assertEqual(by_slug["orm_breakout_15m"]["name"], "ORB Breakout 15M")
                self.assertEqual(by_slug["orm_breakout_15m"]["timeframe"], "15m")
                self.assertEqual(by_slug["orm_breakout_15m"]["lots"], 2)
                self.assertEqual(by_slug["orm_breakout_15m"]["target_pts"], 20.0)
                self.assertEqual(by_slug["orm_breakout_15m"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["orm_breakout_15m"]["max_daily_loss"], 2600.0)

                # Nifty 9:30 Breakout: exact ORB conditions anchored on 09:30 candle instead of 09:15
                self.assertEqual(by_slug["nifty_breakout_bot"]["name"], "Nifty 9:30 Breakout")
                self.assertEqual(by_slug["nifty_breakout_bot"]["timeframe"], "5m")
                self.assertEqual(by_slug["nifty_breakout_bot"]["apply_on"], "BOTH")
                self.assertEqual(by_slug["nifty_breakout_bot"]["strike_mode"], "ITM1_930")
                self.assertEqual(by_slug["nifty_breakout_bot"]["lots"], 2)
                self.assertEqual(by_slug["nifty_breakout_bot"]["target_pts"], 20.0)
                self.assertEqual(by_slug["nifty_breakout_bot"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["nifty_breakout_bot"]["max_daily_loss"], 2600.0)
                self.assertEqual(by_slug["nifty_breakout_bot"]["force_exit_time"], "15:10")

                # ORB_30M: 1st 30m high (09:15-09:45), 5m breakout close -> next candle, SL=breakout low, TGT=+30
                self.assertEqual(by_slug["orb_30m"]["name"], "ORB_30M")
                self.assertEqual(by_slug["orb_30m"]["timeframe"], "5m")
                self.assertEqual(by_slug["orb_30m"]["apply_on"], "BOTH")
                self.assertEqual(by_slug["orb_30m"]["strike_mode"], "ITM1_915")
                self.assertEqual(by_slug["orb_30m"]["lots"], 2)
                self.assertEqual(by_slug["orb_30m"]["target_pts"], 30.0)
                self.assertEqual(by_slug["orb_30m"]["sl_pts"], 0.0)
                self.assertEqual(by_slug["orb_30m"]["max_daily_loss"], 2600.0)
                self.assertEqual(by_slug["orb_30m"]["max_trades_per_day"], 2)
                self.assertEqual(by_slug["orb_30m"]["force_exit_time"], "15:10")

                # Renko strategies: 09:15 ITM1 CE & PE, target_pts=0 / sl_pts=0 (duplicates renko_3_blocks/renko_2_blocks removed)
                for r_slug, r_name, r_tf in (
                    ("renko_3_blocks_15m", "Renko 3 Blocks 15M", "15m"),
                    ("renko_2_blocks_15m", "Renko 2 Blocks 15M", "15m"),
                    ("renko_3_10_block_size", "Renko_3_10-Block Size", "5m"),
                    ("renko_2_10_block_size", "Renko_2_10-Block Size", "5m"),
                    ("renko_atr_5m", "Renko_ATR_5M", "5m"),
                    ("pdc_renko_atr_5m", "PDC_Renko_ATR_5M", "5m"),
                    ("sensex_renko_5_10_block_size", "SENSEX_Renko_5_10-Block Size", "5m"),
                    ("sensex_pdc_renko_atr_5m", "SENSEX_PDC_Renko_ATR_5M", "5m"),
                ):
                    self.assertEqual(by_slug[r_slug]["name"], r_name)
                    self.assertEqual(by_slug[r_slug]["timeframe"], r_tf)
                    self.assertEqual(by_slug[r_slug]["apply_on"], "BOTH")
                    self.assertEqual(by_slug[r_slug]["strike_mode"], "ITM1_915")
                    self.assertEqual(by_slug[r_slug]["lots"], 2)
                    self.assertEqual(by_slug[r_slug]["target_pts"], 0.0)
                    self.assertEqual(by_slug[r_slug]["sl_pts"], 0.0)
                    self.assertEqual(by_slug[r_slug]["max_daily_loss"], 2600.0)
                    self.assertEqual(by_slug[r_slug]["force_exit_time"], "15:10")
                self.assertIn("renko_3_blocks", db.LEGACY_DEFAULT_SLUGS)
                self.assertIn("renko_2_blocks", db.LEGACY_DEFAULT_SLUGS)

                prim = conn.execute(
                    "SELECT broker_code FROM broker_connections WHERE user_id = ? AND is_primary = 1",
                    (created["user"]["id"],),
                ).fetchone()
                self.assertIsNotNone(prim)
                self.assertEqual(prim["broker_code"], "angelone")
            finally:
                conn.close()

        # Verify 09:30 spot anchor extraction vs 09:15
        spot_bars = [
            {"ts": 1, "time": "2026-11-27 09:15", "close": 24356.15},
            {"ts": 2, "time": "2026-11-27 09:20", "close": 24370.00},
            {"ts": 3, "time": "2026-11-27 09:25", "close": 24395.00},
            {"ts": 4, "time": "2026-11-27 09:30", "close": 24412.50},
        ]
        self.assertEqual(market_data.extract_anchor_spot(spot_bars, 24000.0, "09:15"), 24356.15)
        self.assertEqual(market_data.extract_anchor_spot(spot_bars, 24000.0, "09:30"), 24412.50)

        # Verify Nifty 9:30 Breakout: 09:35 candle closes > 09:30 high (120.0) -> enters following 09:40 candle open
        bars_930 = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-27", "open": 110.0, "high": 115.0, "low": 108.0, "close": 112.0, "volume": 500},
            {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": "2026-11-27", "open": 112.0, "high": 116.0, "low": 110.0, "close": 114.0, "volume": 500},
            {"ts": 3, "time": "09:25", "hhmm": "09:25", "date": "2026-11-27", "open": 114.0, "high": 118.0, "low": 112.0, "close": 116.0, "volume": 500},
            {"ts": 4, "time": "09:30", "hhmm": "09:30", "date": "2026-11-27", "open": 116.0, "high": 120.0, "low": 115.0, "close": 118.0, "volume": 600},
            {"ts": 5, "time": "09:35", "hhmm": "09:35", "date": "2026-11-27", "open": 118.0, "high": 126.0, "low": 117.0, "close": 124.0, "volume": 900},
            {"ts": 6, "time": "09:40", "hhmm": "09:40", "date": "2026-11-27", "open": 124.5, "high": 135.0, "low": 123.0, "close": 132.0, "volume": 800},
        ]
        inds_930 = market_data.compute_option_indicators(bars_930, None)
        sig_930 = market_data.evaluate_option_strategy("nifty_breakout_bot", bars_930, 5, inds_930)
        self.assertIsNotNone(sig_930)
        self.assertEqual(sig_930["entry_at"], "open")
        self.assertIsNone(sig_930.get("option_type"))
        self.assertIn("09:30 High", sig_930["reason"])

    def test_custom_python_strategy_execution_and_slm_trigger_price(self):
        candles = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-04", "open": 100.0, "high": 105.0, "low": 98.0, "close": 104.0, "volume": 500},
            {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": "2026-11-04", "open": 104.0, "high": 112.0, "low": 103.0, "close": 110.0, "volume": 700},
        ]
        inds = market_data.compute_option_indicators(candles, None)
        custom_code = """
def evaluate_signal(option_candles, indicators, params):
    if option_candles[-1]["close"] > option_candles[-2]["high"]:
        return {"side": "BUY", "reason": "Custom close > prev high"}
    return None
"""
        sig = market_data.evaluate_option_strategy("my_custom_py", candles, 1, inds, code_text=custom_code, params={"lots": 1})
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "BUY")
        self.assertEqual(sig["reason"], "Custom close > prev high")

        # Verify SL-M trigger_price persistence in engine._place_order_core
        import engine
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "slm.db")
            db.init_db()
            created = db.create_user("slm@gammadesk.in", "SLM User", "Secret123!")
            conn = db.get_conn()
            fake_snap = {
                "tickers": {
                    "NIFTY": {"price": 24350.0},
                    "SENSEX": {"price": 80000.0},
                    "INDIAVIX": {"price": 14.0},
                }
            }
            try:
                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=fake_snap):
                    res = engine._place_order_core(
                        conn,
                        created["user"]["id"],
                        {
                            "mode": "PAPER",
                            "index_symbol": "NIFTY",
                            "strike": 24350,
                            "option_type": "CE",
                            "side": "BUY",
                            "order_type": "SL-M",
                            "trigger_price": 155.5,
                            "lots": 1,
                            "target_pts": 24,
                            "sl_pts": 12,
                        },
                    )
                self.assertEqual(res["trigger_price"], 155.5)
                row = conn.execute("SELECT order_type, price, trigger_price FROM orders WHERE user_id = ?", (created["user"]["id"],)).fetchone()
                self.assertEqual(row["order_type"], "SL-M")
                self.assertEqual(row["trigger_price"], 155.5)
                self.assertEqual(row["price"], 155.5)
            finally:
                conn.close()

    def test_per_day_two_trade_rule_all_outcomes(self):
        # 0 trades today -> allowed
        ok, _ = market_data.can_open_strategy_trade_today([], 2)
        self.assertTrue(ok)

        # Open 1st trade -> block concurrent 2nd trade
        ok, _ = market_data.can_open_strategy_trade_today([{"status": "OPEN", "exit_reason": ""}], 2)
        self.assertFalse(ok)

        # 1st trade hit TARGET -> stop trading for the day (no 2nd trade)
        ok, msg = market_data.can_open_strategy_trade_today(
            [{"status": "CLOSED", "exit_reason": "TARGET", "realized_pnl": 1480.0}],
            2,
        )
        self.assertFalse(ok)
        self.assertIn("Target", msg)

        # 1st trade hit SL -> allow 2nd trade when valid setup occurs
        ok, _ = market_data.can_open_strategy_trade_today(
            [{"status": "CLOSED", "exit_reason": "SL", "realized_pnl": -840.0}],
            2,
        )
        self.assertTrue(ok)

        # After 2nd trade closes by TARGET -> stop trading for the day
        ok, _ = market_data.can_open_strategy_trade_today(
            [
                {"status": "CLOSED", "exit_reason": "SL", "realized_pnl": -840.0},
                {"status": "CLOSED", "exit_reason": "TARGET", "realized_pnl": 1480.0},
            ],
            2,
        )
        self.assertFalse(ok)

        # After 2nd trade closes by SL -> stop trading for the day (even if max_trades > 2 passed)
        ok, _ = market_data.can_open_strategy_trade_today(
            [
                {"status": "CLOSED", "exit_reason": "SL", "realized_pnl": -840.0},
                {"status": "CLOSED", "exit_reason": "SL", "realized_pnl": -840.0},
            ],
            5,
        )
        self.assertFalse(ok)

    def test_backtest_enforces_stop_on_first_target_and_two_after_sl(self):
        from unittest import mock

        # Build a synthetic intraday session where option prices hit +24 target quickly after 1st trigger,
        # and verify only 1 trade is taken even if another signal fires later that day.
        def build_session(bars):
            return {"price": bars[-1]["close"], "candles": bars}

        sess_date = "2026-11-04"
        # Spot rises sharply early -> 1st trade wins target; rises again at 13:30 -> must NOT take 2nd trade
        spot_bars_win = [
            {"ts": 1, "time": f"{sess_date} 09:15", "date": sess_date, "open": 24000.0, "high": 24010.0, "low": 23990.0, "close": 24005.0, "volume": 100},
            {"ts": 2, "time": f"{sess_date} 09:20", "date": sess_date, "open": 24005.0, "high": 24015.0, "low": 24000.0, "close": 24010.0, "volume": 100},
            {"ts": 3, "time": f"{sess_date} 09:25", "date": sess_date, "open": 24010.0, "high": 24015.0, "low": 24005.0, "close": 24012.0, "volume": 100},
            {"ts": 4, "time": f"{sess_date} 09:30", "date": sess_date, "open": 24012.0, "high": 24020.0, "low": 24010.0, "close": 24015.0, "volume": 100},
            {"ts": 5, "time": f"{sess_date} 09:35", "date": sess_date, "open": 24015.0, "high": 24120.0, "low": 24015.0, "close": 24110.0, "volume": 200},
            {"ts": 6, "time": f"{sess_date} 09:40", "date": sess_date, "open": 24110.0, "high": 24250.0, "low": 24100.0, "close": 24240.0, "volume": 200},
            {"ts": 7, "time": f"{sess_date} 13:15", "date": sess_date, "open": 24240.0, "high": 24320.0, "low": 24235.0, "close": 24310.0, "volume": 200},
            {"ts": 8, "time": f"{sess_date} 13:20", "date": sess_date, "open": 24310.0, "high": 24390.0, "low": 24300.0, "close": 24380.0, "volume": 200},
        ]
        vix_bars = [{"ts": 1, "time": sess_date, "date": sess_date, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]

        always_buy_code = """
def evaluate_signal(option_candles, indicators, params):
    if len(option_candles) >= 5:
        return {"side": "BUY", "reason": "Test always valid setup"}
    return None
"""
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                build_session(vix_bars) if sym == "^INDIAVIX" else build_session(spot_bars_win)
            ),
        ):
            res_win = market_data.run_backtest(
                strategy_slug="custom_rule_test",
                index_symbol="NIFTY",
                period="1M",
                target_pts=20.0,
                sl_pts=10.0,
                max_trades_per_day=5,
                max_daily_loss=5000.0,
                apply_on="CE",
                code_text=always_buy_code,
            )
        self.assertEqual(len(res_win["trades"]), 1)
        self.assertEqual(res_win["trades"][0]["reason"], "TARGET")

        # Now spot drops after bar 5 -> SL hits on bar 6; recovers/signals again -> takes 2nd trade, then stops at 2
        spot_bars_sl = [
            {"ts": 1, "time": f"{sess_date} 09:15", "date": sess_date, "open": 24000.0, "high": 24010.0, "low": 23990.0, "close": 24005.0, "volume": 100},
            {"ts": 2, "time": f"{sess_date} 09:20", "date": sess_date, "open": 24005.0, "high": 24015.0, "low": 24000.0, "close": 24010.0, "volume": 100},
            {"ts": 3, "time": f"{sess_date} 09:25", "date": sess_date, "open": 24010.0, "high": 24015.0, "low": 24005.0, "close": 24012.0, "volume": 100},
            {"ts": 4, "time": f"{sess_date} 09:30", "date": sess_date, "open": 24012.0, "high": 24020.0, "low": 24010.0, "close": 24015.0, "volume": 100},
            {"ts": 5, "time": f"{sess_date} 09:35", "date": sess_date, "open": 24015.0, "high": 24020.0, "low": 24010.0, "close": 24018.0, "volume": 100},
            {"ts": 6, "time": f"{sess_date} 09:40", "date": sess_date, "open": 24018.0, "high": 24020.0, "low": 23900.0, "close": 23920.0, "volume": 100},
            {"ts": 7, "time": f"{sess_date} 13:15", "date": sess_date, "open": 23920.0, "high": 23930.0, "low": 23910.0, "close": 23925.0, "volume": 100},
            {"ts": 8, "time": f"{sess_date} 13:20", "date": sess_date, "open": 23925.0, "high": 23930.0, "low": 23800.0, "close": 23820.0, "volume": 100},
            {"ts": 9, "time": f"{sess_date} 13:25", "date": sess_date, "open": 23820.0, "high": 23830.0, "low": 23810.0, "close": 23825.0, "volume": 100},
            {"ts": 10, "time": f"{sess_date} 13:30", "date": sess_date, "open": 23825.0, "high": 23830.0, "low": 23815.0, "close": 23822.0, "volume": 100},
        ]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                build_session(vix_bars) if sym == "^INDIAVIX" else build_session(spot_bars_sl)
            ),
        ):
            res_sl = market_data.run_backtest(
                strategy_slug="custom_rule_test",
                index_symbol="NIFTY",
                period="1M",
                target_pts=20.0,
                sl_pts=10.0,
                max_trades_per_day=5,
                max_daily_loss=5000.0,
                apply_on="CE",
                code_text=always_buy_code,
            )
        self.assertEqual(len(res_sl["trades"]), 2)
        self.assertEqual(res_sl["trades"][0]["reason"], "SL")
        self.assertEqual(res_sl["trades"][1]["reason"], "SL")

    def test_nifty_tuesday_expiry_and_orb_5m_15m_signals_and_limit_cap(self):
        from datetime import datetime
        from unittest import mock
        import engine

        # Verify NSE 2026 Tuesday expiry for NIFTY and Thursday for SENSEX
        nifty_exp, _ = market_data.next_weekly_expiry("NIFTY", datetime(2026, 11, 27, 10, 0, tzinfo=market_data.IST))
        sensex_exp, _ = market_data.next_weekly_expiry("SENSEX", datetime(2026, 11, 27, 10, 0, tzinfo=market_data.IST))
        self.assertEqual(nifty_exp.weekday(), 1)
        self.assertEqual(sensex_exp.weekday(), 3)

        # Verify 5m ORB Breakout & 15m ORM breakout 15mins trigger on close > 09:15 candle high -> enter following candle open
        bars_5m = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-27", "open": 120.0, "high": 130.0, "low": 118.0, "close": 126.0, "volume": 500},
            {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": "2026-11-27", "open": 126.0, "high": 136.0, "low": 125.0, "close": 134.0, "volume": 650},
            {"ts": 3, "time": "09:25", "hhmm": "09:25", "date": "2026-11-27", "open": 134.5, "high": 145.0, "low": 133.0, "close": 142.0, "volume": 700},
        ]
        inds_5m = market_data.compute_option_indicators(bars_5m, None)
        self.assertEqual(inds_5m["orb_915_high"], 130.0)
        sig_5m = market_data.evaluate_option_strategy("orb_breakout", bars_5m, 2, inds_5m)
        self.assertIsNotNone(sig_5m)
        self.assertEqual(sig_5m["entry_at"], "open")
        self.assertIn("09:15 High", sig_5m["reason"])

        bars_15m = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-27", "open": 140.0, "high": 152.0, "low": 138.0, "close": 148.0, "volume": 1200},
            {"ts": 2, "time": "09:30", "hhmm": "09:30", "date": "2026-11-27", "open": 148.0, "high": 160.0, "low": 146.0, "close": 158.0, "volume": 1500},
            {"ts": 3, "time": "09:45", "hhmm": "09:45", "date": "2026-11-27", "open": 158.5, "high": 170.0, "low": 156.0, "close": 168.0, "volume": 1600},
        ]
        inds_15m = market_data.compute_option_indicators(bars_15m, None)
        self.assertEqual(inds_15m["orb_915_high"], 152.0)
        sig_15m = market_data.evaluate_option_strategy("orm_breakout_15m", bars_15m, 2, inds_15m)
        self.assertIsNotNone(sig_15m)
        self.assertEqual(sig_15m["entry_at"], "open")
        self.assertIn("15m close", sig_15m["reason"])

        # Aggressive LIMIT fill in PAPER mode + ₹2,600 MAX_LOSS_CAP forced exit on gap
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "cap.db")
            db.init_db()
            created = db.create_user("cap@gammadesk.in", "Cap User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            snap_entry = {
                "tickers": {
                    "NIFTY": {"price": 24350.0},
                    "SENSEX": {"price": 80000.0},
                    "INDIAVIX": {"price": 14.0},
                }
            }
            try:
                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap_entry):
                    ord_res = engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "PAPER",
                            "strategy_slug": "orb_breakout",
                            "index_symbol": "NIFTY",
                            "strike": 24350,
                            "option_type": "CE",
                            "side": "BUY",
                            "order_type": "LIMIT",
                            "limit_buffer": 0.50,
                            "lots": 2,
                            "target_pts": 20,
                            "sl_pts": 10,
                        },
                    )
                    self.assertEqual(ord_res["qty"], 130)
                    ord_row = conn.execute("SELECT order_type, price FROM orders WHERE user_id = ?", (uid,)).fetchone()
                    self.assertEqual(ord_row["order_type"], "LIMIT")
                    self.assertAlmostEqual(ord_row["price"], ord_res["price"] + 0.50, places=2)

                # Simulate severe gap-down breaching ₹2,600 daily cap -> MAX_LOSS_CAP forced exit
                snap_crash = {
                    "tickers": {
                        "NIFTY": {"price": 23800.0},
                        "SENSEX": {"price": 78000.0},
                        "INDIAVIX": {"price": 14.0},
                    }
                }
                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap_crash):
                    engine._mark_to_market_paper_positions(conn, uid)
                pos_row = conn.execute("SELECT status, exit_reason FROM positions WHERE user_id = ?", (uid,)).fetchone()
                self.assertEqual(pos_row["status"], "CLOSED")
                self.assertEqual(pos_row["exit_reason"], "MAX_LOSS_CAP")
            finally:
                conn.close()

    def test_renko_3_blocks_entry_and_red_close_target_sl_and_cap(self):
        from unittest import mock
        import engine

        # Verify 10-pt Renko brick generation and 3 continuous green -> 4th block BUY signal
        bars = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-27", "open": 100.0, "high": 104.0, "low": 99.0, "close": 102.0, "volume": 500},
            {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": "2026-11-27", "open": 102.0, "high": 112.0, "low": 101.0, "close": 111.0, "volume": 600},
            {"ts": 3, "time": "09:25", "hhmm": "09:25", "date": "2026-11-27", "open": 111.0, "high": 122.0, "low": 110.0, "close": 121.0, "volume": 700},
            {"ts": 4, "time": "09:30", "hhmm": "09:30", "date": "2026-11-27", "open": 121.0, "high": 133.0, "low": 120.0, "close": 131.0, "volume": 800},
            {"ts": 5, "time": "09:35", "hhmm": "09:35", "date": "2026-11-27", "open": 131.0, "high": 144.0, "low": 130.0, "close": 141.0, "volume": 800},
            {"ts": 6, "time": "09:40", "hhmm": "09:40", "date": "2026-11-27", "open": 141.0, "high": 141.0, "low": 118.0, "close": 119.0, "volume": 900},
        ]
        bricks = market_data.compute_renko_bricks(bars, 10.0)
        green_bricks = [b for b in bricks if b["dir"] == 1]
        red_bricks = [b for b in bricks if b["dir"] == -1]
        self.assertGreaterEqual(len(green_bricks), 3)
        self.assertGreaterEqual(len(red_bricks), 1)
        self.assertEqual(red_bricks[-1]["bar_idx"], 5)

        inds = market_data.compute_option_indicators(bars, None)
        # Renko 2 Blocks 15M enters on 2nd green block (bar 2); Renko_2_10 & Renko 3 Blocks 15M enter on 3rd (bar 3); Renko_3_10 enters on 4th (bar 4)
        self.assertIsNone(market_data.evaluate_option_strategy("renko_2_blocks_15m", bars, 1, inds))
        sig_r2_15m = market_data.evaluate_option_strategy("renko_2_blocks_15m", bars, 2, inds)
        self.assertIsNotNone(sig_r2_15m)
        self.assertEqual(sig_r2_15m["side"], "BUY")
        self.assertIn("2 continuous 10pt Green", sig_r2_15m["reason"])

        self.assertIsNone(market_data.evaluate_option_strategy("renko_2_10_block_size", bars, 2, inds))
        sig_r2_10 = market_data.evaluate_option_strategy("renko_2_10_block_size", bars, 3, inds)
        self.assertIsNotNone(sig_r2_10)
        self.assertEqual(sig_r2_10["side"], "BUY")
        self.assertIn("2 continuous 10pt Green", sig_r2_10["reason"])

        self.assertIsNone(market_data.evaluate_option_strategy("renko_3_blocks_15m", bars, 2, inds))
        sig_r3_15m = market_data.evaluate_option_strategy("renko_3_blocks_15m", bars, 3, inds)
        self.assertIsNotNone(sig_r3_15m)
        self.assertEqual(sig_r3_15m["side"], "BUY")
        self.assertIn("3 continuous 10pt Green", sig_r3_15m["reason"])

        self.assertIsNone(market_data.evaluate_option_strategy("renko_3_10_block_size", bars, 3, inds))
        sig_r3_10 = market_data.evaluate_option_strategy("renko_3_10_block_size", bars, 4, inds)
        self.assertIsNotNone(sig_r3_10)
        self.assertEqual(sig_r3_10["side"], "BUY")
        self.assertIn("3 continuous 10pt Green", sig_r3_10["reason"])

        # Verify backtest: continuous green bricks -> buy entry -> rallies higher -> 1st red close above entry exits as TARGET & stops day
        sess_date = "2026-11-27"
        spot_renko_win = [
            {"ts": 1, "time": f"{sess_date} 09:15", "date": sess_date, "open": 24000.0, "high": 24005.0, "low": 23995.0, "close": 24000.0, "volume": 100},
            {"ts": 2, "time": f"{sess_date} 09:20", "date": sess_date, "open": 24000.0, "high": 24025.0, "low": 24000.0, "close": 24022.0, "volume": 100},
            {"ts": 3, "time": f"{sess_date} 09:25", "date": sess_date, "open": 24022.0, "high": 24045.0, "low": 24020.0, "close": 24042.0, "volume": 100},
            {"ts": 4, "time": f"{sess_date} 09:30", "date": sess_date, "open": 24042.0, "high": 24068.0, "low": 24040.0, "close": 24065.0, "volume": 100},
            {"ts": 5, "time": f"{sess_date} 09:35", "date": sess_date, "open": 24065.0, "high": 24095.0, "low": 24065.0, "close": 24090.0, "volume": 200},
            {"ts": 6, "time": f"{sess_date} 09:40", "date": sess_date, "open": 24090.0, "high": 24170.0, "low": 24090.0, "close": 24165.0, "volume": 200},
            {"ts": 7, "time": f"{sess_date} 09:45", "date": sess_date, "open": 24165.0, "high": 24165.0, "low": 24114.0, "close": 24118.0, "volume": 200},
            {"ts": 8, "time": f"{sess_date} 13:20", "date": sess_date, "open": 24118.0, "high": 24190.0, "low": 24115.0, "close": 24185.0, "volume": 200},
        ]
        vix_bars = [{"ts": 1, "time": sess_date, "date": sess_date, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_renko_win[-1]["close"], "candles": spot_renko_win}
            ),
        ):
            bt_win = market_data.run_backtest(
                strategy_slug="renko_3_10_block_size",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
            )
            bt_r2 = market_data.run_backtest(
                strategy_slug="renko_2_10_block_size",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
            )
            bt_r3_15m = market_data.run_backtest(
                strategy_slug="renko_3_blocks_15m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
                timeframe="15m",
            )
            bt_r2_15m = market_data.run_backtest(
                strategy_slug="renko_2_blocks_15m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
                timeframe="15m",
            )
        self.assertEqual(len(bt_win["trades"]), 1)
        self.assertEqual(bt_win["trades"][0]["reason"], "TARGET")
        self.assertEqual(bt_win["trades"][0]["target"], 0.0)
        self.assertEqual(bt_win["trades"][0]["sl"], 0.0)
        self.assertGreater(bt_win["trades"][0]["pnl"], 0.0)

        self.assertEqual(len(bt_r2["trades"]), 1)
        self.assertEqual(bt_r2["trades"][0]["reason"], "TARGET")
        self.assertEqual(bt_r2["trades"][0]["target"], 0.0)
        self.assertEqual(bt_r2["trades"][0]["sl"], 0.0)
        self.assertGreater(bt_r2["trades"][0]["pnl"], 0.0)
        # Renko_2_10 enters earlier than Renko_3_10 on the same rally
        self.assertLessEqual(bt_r2["trades"][0]["entry_time"], bt_win["trades"][0]["entry_time"])

        self.assertEqual(len(bt_r3_15m["trades"]), 1)
        self.assertEqual(bt_r3_15m["trades"][0]["reason"], "TARGET")
        self.assertEqual(len(bt_r2_15m["trades"]), 1)
        self.assertEqual(bt_r2_15m["trades"][0]["reason"], "TARGET")
        self.assertLess(bt_r2_15m["trades"][0]["entry_time"], bt_r3_15m["trades"][0]["entry_time"])

        # Verify engine._mark_to_market_paper_positions preserves target=0/sl=0 and exits on red block close
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "renko.db")
            db.init_db()
            created = db.create_user("renko@gammadesk.in", "Renko User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            snap = {"tickers": {"NIFTY": {"price": 24350.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}
            try:
                # Verify existing-user migration removes EMA/PDL + duplicate renko_3_blocks/renko_2_blocks and provisions SENSEX strategies
                ts_now = db.now_ist_iso()
                conn.execute("UPDATE strategies SET name = 'ORB Breakout' WHERE user_id = ? AND slug = 'orb_breakout'", (uid,))
                conn.execute("UPDATE strategies SET name = 'ORM breakout 15mins' WHERE user_id = ? AND slug = 'orm_breakout_15m'", (uid,))
                conn.execute(
                    "INSERT INTO strategies (user_id, slug, name, index_symbol, filename, description, mode, lots, timeframe, created_at, updated_at) VALUES (?, 'ema_crossover_vwap', 'EMA Crossover+VWAP', 'NIFTY', 'ema_crossover_vwap.py', 'legacy', 'PAPER', 1, '5m', ?, ?)",
                    (uid, ts_now, ts_now),
                )
                conn.execute(
                    "INSERT INTO strategies (user_id, slug, name, index_symbol, filename, description, mode, lots, timeframe, created_at, updated_at) VALUES (?, 'prev_day_hl', 'Previous Day High & Low', 'NIFTY', 'prev_day_hl.py', 'legacy', 'PAPER', 1, '5m', ?, ?)",
                    (uid, ts_now, ts_now),
                )
                conn.execute(
                    "INSERT INTO strategies (user_id, slug, name, index_symbol, filename, description, mode, lots, timeframe, created_at, updated_at) VALUES (?, 'renko_3_blocks', 'Renko 3 Blocks', 'NIFTY', 'renko_3_blocks.py', 'legacy', 'PAPER', 2, '5m', ?, ?)",
                    (uid, ts_now, ts_now),
                )
                conn.execute(
                    "INSERT INTO strategies (user_id, slug, name, index_symbol, filename, description, mode, lots, timeframe, created_at, updated_at) VALUES (?, 'renko_2_blocks', 'Renko 2 Blocks', 'NIFTY', 'renko_2_blocks.py', 'legacy', 'PAPER', 2, '5m', ?, ?)",
                    (uid, ts_now, ts_now),
                )
                conn.commit()
                db.init_db()
                migrated_rows = {
                    r["slug"]: r["name"]
                    for r in conn.execute("SELECT slug, name FROM strategies WHERE user_id = ?", (uid,)).fetchall()
                }
                self.assertNotIn("ema_crossover_vwap", migrated_rows)
                self.assertNotIn("prev_day_hl", migrated_rows)
                self.assertNotIn("renko_3_blocks", migrated_rows)
                self.assertNotIn("renko_2_blocks", migrated_rows)
                self.assertEqual(migrated_rows["orb_breakout"], "ORB Breakout 5M")
                self.assertEqual(migrated_rows["orm_breakout_15m"], "ORB Breakout 15M")
                self.assertEqual(migrated_rows["renko_3_blocks_15m"], "Renko 3 Blocks 15M")
                self.assertEqual(migrated_rows["renko_2_blocks_15m"], "Renko 2 Blocks 15M")
                self.assertEqual(migrated_rows["sensex_renko_5_10_block_size"], "SENSEX_Renko_5_10-Block Size")
                self.assertEqual(migrated_rows["sensex_pdc_renko_atr_5m"], "SENSEX_PDC_Renko_ATR_5M")

                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap):
                    engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "PAPER",
                            "strategy_slug": "renko_2_10_block_size",
                            "index_symbol": "NIFTY",
                            "strike": 24350,
                            "option_type": "CE",
                            "side": "BUY",
                            "order_type": "LIMIT",
                            "limit_buffer": 0.50,
                            "lots": 2,
                            "target_pts": 0.0,
                            "sl_pts": 0.0,
                        },
                    )
                open_pos = conn.execute("SELECT target_price, sl_price, entry_price FROM positions WHERE user_id = ?", (uid,)).fetchone()
                self.assertEqual(open_pos["target_price"], 0.0)
                self.assertEqual(open_pos["sl_price"], 0.0)

                fake_opt_bars = {
                    "session_date": db.now_ist().strftime("%Y-%m-%d"),
                    "candles": [
                        {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-11-27", "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 100},
                        {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": "2026-11-27", "open": 101.0, "high": 112.0, "low": 101.0, "close": 111.0, "volume": 100},
                        {"ts": 3, "time": "09:25", "hhmm": "09:25", "date": "2026-11-27", "open": 111.0, "high": 122.0, "low": 111.0, "close": 121.0, "volume": 100},
                        {"ts": 4, "time": "09:30", "hhmm": "09:30", "date": "2026-11-27", "open": 121.0, "high": 133.0, "low": 120.0, "close": 131.0, "volume": 100},
                        {"ts": 5, "time": "23:50", "hhmm": "23:50", "date": "2026-11-27", "open": 131.0, "high": 145.0, "low": 131.0, "close": 142.0, "volume": 100},
                        {"ts": 6, "time": "23:55", "hhmm": "23:55", "date": "2026-11-27", "open": 142.0, "high": 142.0, "low": 115.0, "close": 118.0, "volume": 100},
                    ]
                }
                # Patch entry_time so fake 23:55 red brick occurs after entry_time, and spot slightly above entry -> TARGET (safe on expiry mornings)
                conn.execute("UPDATE positions SET entry_time = '09:30', entry_price = 20.0 WHERE user_id = ?", (uid,))
                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap), mock.patch.object(
                    market_data, "get_option_ohlc_candles", return_value=fake_opt_bars
                ):
                    engine._mark_to_market_paper_positions(conn, uid)
                closed_pos = conn.execute("SELECT status, exit_reason FROM positions WHERE user_id = ?", (uid,)).fetchone()
                self.assertEqual(closed_pos["status"], "CLOSED")
                self.assertEqual(closed_pos["exit_reason"], "TARGET")
            finally:
                conn.close()

    def test_scrip_master_resolution_binary_tick_and_candle_cache(self):
        import struct
        import time
        from datetime import datetime
        import live_feed

        sample_rows = [
            {
                "token": "48211",
                "symbol": "NIFTY01DEC2624350CE",
                "name": "NIFTY",
                "expiry": "01DEC2026",
                "strike": "2435000.000000",
                "lotsize": "65",
                "instrumenttype": "OPTIDX",
                "exch_seg": "NFO",
            },
            {
                "token": "48212",
                "symbol": "NIFTY01DEC2624400PE",
                "name": "NIFTY",
                "expiry": "01DEC2026",
                "strike": "2440000.000000",
                "lotsize": "65",
                "instrumenttype": "OPTIDX",
                "exch_seg": "NFO",
            },
            {
                "token": "99999",
                "symbol": "RELIANCE-EQ",
                "name": "RELIANCE",
                "expiry": "",
                "strike": "-1",
                "lotsize": "1",
                "instrumenttype": "",
                "exch_seg": "NSE",
            },
        ]
        parsed = brokers.parse_scrip_master_rows(sample_rows)
        self.assertEqual(len(parsed), 2)
        with tempfile.TemporaryDirectory() as tmp:
            cache = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "master.json"))
            loaded = cache.load_from_rows(sample_rows)
            self.assertEqual(loaded, 2)
            exact = cache.resolve_option_contract(
                "NIFTY",
                24350,
                "CE",
                expiry_dt=datetime(2026, 12, 1, 15, 30, tzinfo=brokers.IST),
            )
            self.assertEqual(exact["symbol_token"], "48211")
            self.assertEqual(exact["tradingsymbol"], "NIFTY01DEC2624350CE")
            self.assertEqual(exact["source"], "angelone_scrip_master")

            # Verify binary 51-byte SmartWebSocketV2 LTP packet parsing (214.75 INR = 21475 paise)
            pkt = bytearray(51)
            pkt[0] = 1
            pkt[1] = 2
            pkt[2:7] = b"48211"
            struct.pack_into("<qqq", pkt, 27, 42, 1790000000000, 21475)
            tick = live_feed.parse_angelone_binary_tick(bytes(pkt))
            self.assertIsNotNone(tick)
            self.assertEqual(tick["token"], "48211")
            self.assertEqual(tick["exchange_type"], 2)
            self.assertAlmostEqual(tick["ltp"], 214.75, places=2)

            stream = live_feed.LiveMarketStream()
            stream._snapshot = {
                "tickers": {
                    "NIFTY": {"price": 24350.0, "prev_close": 24300.0},
                    "SENSEX": {"price": 80000.0, "prev_close": 79900.0},
                    "INDIAVIX": {"price": 14.0},
                }
            }
            stream._apply_ws_tick(tick)
            ltp, src = stream.get_option_ltp("NIFTY", 24350, "CE", symbol_token="48211", exchange="NFO")
            self.assertAlmostEqual(ltp, 214.75, places=2)
            self.assertEqual(src, "angelone_ws")

            # Verify SQLite persistent historical candle cache
            db.DB_PATH = os.path.join(tmp, "cache.db")
            db.init_db()
            payload = {"price": 24350.0, "candles": [{"ts": 100, "close": 24350.0}]}
            db.set_cached_candles("^NSEI|5m|1mo", payload)
            hit = db.get_cached_candles("^NSEI|5m|1mo", max_age_seconds=600)
            self.assertEqual(hit, payload)
            self.assertIsNone(db.get_cached_candles("^NSEI|5m|1mo", max_age_seconds=-1))

    def test_auto_engine_cycle_and_live_exit_order(self):
        from datetime import datetime
        from unittest import mock
        import engine

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "auto_live.db")
            db.init_db()
            created = db.create_user("auto@gammadesk.in", "Auto Trader", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                # Set an Angel One broker connection + isolated temporary cached scrip master
                ts_now = db.now_ist_iso()
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', api_key = 'k123', client_id = 'C99', access_token = 'jwt99'
                    WHERE user_id = ? AND broker_code = 'angelone'
                    """,
                    (uid,),
                )
                tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "test_master.json"))
                tmp_master.load_from_rows([
                    {
                        "token": "48211",
                        "symbol": "NIFTY01DEC2624350CE",
                        "name": "NIFTY",
                        "expiry": "01DEC2026",
                        "strike": "2435000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    }
                ])

                # Seed a LIVE position and verify _close_live_broker_position places SELL LIMIT order
                conn.execute(
                    """
                    INSERT INTO positions (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
                    VALUES (?, 'orb_breakout', 'angelone', 'LIVE', 'NIFTY 24350 CE', 'NIFTY', 24350, 'CE', 130, 120.0, 140.0, 110.0, 141.0, '09:30', 'OPEN', ?, ?)
                    """,
                    (uid, db.now_ist().strftime("%Y-%m-%d"), ts_now),
                )
                live_pos = conn.execute("SELECT * FROM positions WHERE user_id = ? AND mode = 'LIVE'", (uid,)).fetchone()
                placed_calls = []

                def fake_place(self_client, exch, tsym, tok, side, qty, order_type, price=0.0, product_type="INTRADAY"):
                    placed_calls.append((exch, tsym, tok, side, qty, order_type, price))
                    return {"order_id": "ANG_EXIT_001", "latency_ms": 22}

                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    oid = engine._close_live_broker_position(conn, uid, live_pos, 140.0, "TARGET")
                self.assertEqual(oid, "ANG_EXIT_001")
                self.assertEqual(len(placed_calls), 1)
                self.assertEqual(placed_calls[0][3], "SELL")
                self.assertEqual(placed_calls[0][5], "LIMIT")
                # 140.0 - _live_aggressive_buffer(140.0)=2.10 -> 137.90
                self.assertAlmostEqual(placed_calls[0][6], 137.90, places=2)

                # Mark the seeded LIVE position CLOSED (SL) so orb_breakout is eligible for a next trade, then verify _run_auto_engine_cycle places PAPER order
                conn.execute("UPDATE positions SET status = 'CLOSED', exit_reason = 'SL', realized_pnl = -1300.0 WHERE id = ?", (live_pos["id"],))
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                conn.execute("UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug = 'orb_breakout'", (uid,))
                snap = {"tickers": {"NIFTY": {"price": 24350.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}
                fake_scan = {
                    "triggered": True,
                    "chosen": {
                        "strike": 24350,
                        "option_type": "CE",
                        "contract_symbol": "NIFTY 24350 CE",
                        "ltp": 135.0,
                        "reason": "09:15 High Breakout",
                    },
                }
                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap), mock.patch.object(
                    market_data, "scan_live_option_signals", return_value=fake_scan
                ):
                    # Outside NTZ -> enters 1 trade
                    placed = engine._run_auto_engine_cycle(conn, uid, "09:30", db.now_ist().strftime("%Y-%m-%d"), True)
                self.assertEqual(placed, 1)
                # Calling again while position is still open -> 0 (respects 1 open / 2 trades/day rule)
                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap), mock.patch.object(
                    market_data, "scan_live_option_signals", return_value=fake_scan
                ):
                    placed2 = engine._run_auto_engine_cycle(conn, uid, "09:35", db.now_ist().strftime("%Y-%m-%d"), True)
                self.assertEqual(placed2, 0)
            finally:
                conn.close()

    def test_quick_access_and_password_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "auth_quick.db")
            db.init_db()
            # Fresh DB -> quick_access creates default desk user
            q1 = db.quick_access_user("")
            self.assertEqual(q1["user"]["email"], "trader@gammadesk.in")
            self.assertIsNotNone(db.get_user_by_token(q1["token"]))

            # Create a real user and verify quick_access resumes it & reset_user_password works
            db.create_user("stalin@gammadesk.in", "Stalin", "OldPass123!")
            q2 = db.quick_access_user("")
            self.assertEqual(q2["user"]["email"], "stalin@gammadesk.in")

            r = db.reset_user_password("stalin@gammadesk.in", "NewPass456!")
            self.assertEqual(r["user"]["email"], "stalin@gammadesk.in")
            auth_ok = db.authenticate_user("stalin@gammadesk.in", "NewPass456!")
            self.assertEqual(auth_ok["user"]["email"], "stalin@gammadesk.in")

    def test_order_side_guard_and_scrip_fallback(self):
        import engine

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "order_guard.db")
            db.init_db()
            created = db.create_user("guard@gammadesk.in", "Guard Trader", "Test@1234")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                with self.assertRaises(ValueError):
                    engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "PAPER",
                            "index_symbol": "NIFTY",
                            "strike": 25850,
                            "option_type": "CE",
                            "side": "SELL",
                            "lots": 2,
                        },
                    )
            finally:
                conn.close()

            cache = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "master.json"))
            cache.load_from_rows(
                [
                    {
                        "token": "99881",
                        "symbol": "NIFTY01JAN2524500CE",
                        "name": "NIFTY",
                        "expiry": "01JAN2025",
                        "strike": "2450000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    }
                ]
            )
            res = cache.resolve_option_contract("NIFTY", 24500, "CE")
            self.assertEqual(res["symbol_token"], "99881")
            self.assertEqual(res["source"], "angelone_scrip_master_fallback")

    def test_strategy_performance_report_metrics(self):
        import engine

        strat = {
            "slug": "orb_breakout",
            "name": "ORB Breakout 5M",
            "index_symbol": "NIFTY",
            "timeframe": "5m",
            "mode": "PAPER",
            "apply_on": "BOTH",
            "lots": 2,
        }
        positions = [
            {
                "id": 1,
                "strategy_slug": "orb_breakout",
                "mode": "PAPER",
                "contract_symbol": "NIFTY 25850 CE",
                "option_type": "CE",
                "qty": 130,
                "entry_price": 100.0,
                "exit_price": 120.0,
                "ltp": 120.0,
                "entry_time": "09:25",
                "exit_time": "09:40",
                "status": "CLOSED",
                "exit_reason": "TARGET",
                "realized_pnl": 2500.0,
                "charges": 100.0,
                "session_date": "2026-11-26",
            },
            {
                "id": 2,
                "strategy_slug": "orb_breakout",
                "mode": "PAPER",
                "contract_symbol": "NIFTY 25900 PE",
                "option_type": "PE",
                "qty": 130,
                "entry_price": 110.0,
                "exit_price": 100.0,
                "ltp": 100.0,
                "entry_time": "10:05",
                "exit_time": "10:20",
                "status": "CLOSED",
                "exit_reason": "SL",
                "realized_pnl": -1400.0,
                "charges": 100.0,
                "session_date": "2026-11-27",
            },
        ]
        rep = engine._compute_strategy_report(strat, positions, "2026-11-28")
        self.assertEqual(rep["closed_trades"], 2)
        self.assertEqual(rep["wins"], 1)
        self.assertEqual(rep["losses"], 1)
        self.assertEqual(rep["win_rate"], 50.0)
        self.assertEqual(rep["net_pnl"], 1100.0)
        self.assertEqual(rep["expectancy"], 550.0)
        self.assertAlmostEqual(rep["profit_factor"], round(2500.0 / 1400.0, 2), places=2)
        self.assertEqual(rep["max_drawdown"], -1400.0)
        self.assertEqual(rep["exit_breakdown"]["target"], 1)
        self.assertEqual(rep["exit_breakdown"]["sl"], 1)
        self.assertEqual(rep["ce_pnl"], 2500.0)
        self.assertEqual(rep["pe_pnl"], -1400.0)
        self.assertEqual(len(rep["equity_curve"]), 2)

    def test_weekend_and_closed_market_trade_guards(self):
        from datetime import datetime
        from unittest import mock
        import engine

        sat_open, sat_label = market_data.is_indian_market_open(datetime(2026, 11, 28, 11, 0, tzinfo=market_data.IST))
        sun_open, _ = market_data.is_indian_market_open(datetime(2026, 11, 29, 10, 0, tzinfo=market_data.IST))
        after_open, _ = market_data.is_indian_market_open(datetime(2026, 11, 27, 17, 40, tzinfo=market_data.IST))
        fri_open, _ = market_data.is_indian_market_open(datetime(2026, 11, 27, 10, 30, tzinfo=market_data.IST))
        self.assertFalse(sat_open)
        self.assertIn("Weekend", sat_label)
        self.assertFalse(sun_open)
        self.assertFalse(after_open)
        self.assertTrue(fri_open)

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "weekend_guard.db")
            db.init_db()
            created = db.create_user("weekend@gammadesk.in", "Weekend Guard", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                # Auto-engine must place 0 orders when market_open is False
                placed = engine._run_auto_engine_cycle(conn, uid, "11:00", "2026-11-28", False)
                self.assertEqual(placed, 0)

                # Both normal scan and force_execute=True must be blocked on Saturday / closed market
                with mock.patch.object(
                    market_data,
                    "is_indian_market_open",
                    return_value=(False, "Weekend · Next session Mon 09:15 IST"),
                ):
                    code1, res1 = engine._execute_strategy_scan(conn, uid, "orb_breakout", {"force_execute": False})
                    code2, res2 = engine._execute_strategy_scan(conn, uid, "orb_breakout", {"force_execute": True})
                    self.assertEqual(code1, 200)
                    self.assertFalse(res1["triggered"])
                    self.assertFalse(res1["market_open"])
                    self.assertEqual(code2, 200)
                    self.assertFalse(res2["triggered"])
                    self.assertFalse(res2["market_open"])

                    with self.assertRaises(RuntimeError):
                        engine._place_order_core(
                            conn,
                            uid,
                            {
                                "mode": "PAPER",
                                "index_symbol": "NIFTY",
                                "strike": 25850,
                                "option_type": "CE",
                                "side": "BUY",
                                "lots": 2,
                            },
                            enforce_market_hours=True,
                        )

                pos_count = conn.execute("SELECT COUNT(*) AS c FROM positions WHERE user_id = ?", (uid,)).fetchone()["c"]
                ord_count = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE user_id = ?", (uid,)).fetchone()["c"]
                self.assertEqual(pos_count, 0)
                self.assertEqual(ord_count, 0)
            finally:
                conn.close()

    def test_daily_broker_session_expiry_auto_login_and_auto_engine_resilience(self):
        from datetime import datetime
        from unittest import mock
        import engine

        cutoff_ref = datetime(2026, 12, 1, 9, 20, tzinfo=db.IST)
        self.assertTrue(engine.is_broker_session_stale("2026-11-30T14:30:00+05:30", now_dt=cutoff_ref))
        self.assertTrue(engine.is_broker_session_stale("2026-12-01T05:55:00+05:30", now_dt=cutoff_ref))
        self.assertFalse(engine.is_broker_session_stale("2026-12-01T06:05:00+05:30", now_dt=cutoff_ref))

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "daily_login.db")
            db.init_db()
            created = db.create_user("daily@gammadesk.in", "Daily Trader", "Secret123!")
            uid = created["user"]["id"]
            # New accounts must default auto_engine_enabled=1 so active paper strategies actually execute
            self.assertTrue(created["user"]["auto_engine_enabled"])

            conn = db.get_conn()
            try:
                yesterday_iso = "2026-11-30T09:16:00+05:30"
                # Seed yesterday's CONNECTED Zerodha (manual token) and Angel One (with saved TOTP)
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', api_key = 'kite_key', access_token = 'old_kite_tok',
                        last_verified_at = ?
                    WHERE user_id = ? AND broker_code = 'zerodha'
                    """,
                    (yesterday_iso, uid),
                )
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', api_key = 'ang_key', client_id = 'A101',
                        password_pin = '1234', totp_secret = 'JBSWY3DPEHPK3PXP',
                        access_token = 'old_ang_jwt', last_verified_at = ?
                    WHERE user_id = ? AND broker_code = 'angelone'
                    """,
                    (yesterday_iso, uid),
                )
                conn.commit()
                engine._DAILY_REFRESH_ATTEMPTS.clear()

                with mock.patch.object(
                    brokers.AngelOneClient,
                    "login",
                    return_value={"jwt_token": "fresh_ang_jwt", "feed_token": "fresh_feed"},
                ), mock.patch.object(
                    brokers.AngelOneClient,
                    "verify_and_margins",
                    return_value={"margin_available": 250000.0, "margin_used": 0.0, "latency_ms": 18},
                ):
                    summary = engine._ensure_daily_broker_sessions(conn, uid, now_dt=cutoff_ref)

                self.assertIn("angelone", summary["refreshed"])
                self.assertIn("zerodha", summary["expired"])

                z_row = conn.execute(
                    "SELECT status, access_token FROM broker_connections WHERE user_id = ? AND broker_code = 'zerodha'",
                    (uid,),
                ).fetchone()
                a_row = conn.execute(
                    "SELECT status, access_token, last_verified_at FROM broker_connections WHERE user_id = ? AND broker_code = 'angelone'",
                    (uid,),
                ).fetchone()
                self.assertEqual(z_row["status"], "EXPIRED")
                self.assertEqual(z_row["access_token"], "")
                self.assertEqual(a_row["status"], "CONNECTED")
                self.assertEqual(a_row["access_token"], "fresh_ang_jwt")
                self.assertFalse(engine.is_broker_session_stale(a_row["last_verified_at"]))

                # Verify Dhan auth error during live sync immediately marks Dhan EXPIRED
                today_iso = db.now_ist_iso()
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', client_id = 'D99', access_token = 'bad_dhan_jwt', last_verified_at = ?
                    WHERE user_id = ? AND broker_code = 'dhan'
                    """,
                    (today_iso, uid),
                )
                conn.commit()
                with mock.patch.object(
                    brokers.DhanHQClient,
                    "get_positions",
                    side_effect=RuntimeError("401 Invalid or expired token"),
                ), mock.patch.object(
                    brokers.AngelOneClient,
                    "get_positions",
                    return_value=[],
                ), mock.patch.object(
                    brokers.AngelOneClient,
                    "get_holdings",
                    return_value=[],
                ), mock.patch.object(
                    brokers.AngelOneClient,
                    "get_orders",
                    return_value=[],
                ):
                    live_res = engine._fetch_live_broker_data(conn, uid)
                d_item = [b for b in live_res["brokers"] if b["broker_code"] == "dhan"][0]
                self.assertEqual(d_item["status"], "EXPIRED")

                # Verify exception in one strategy's scan does NOT halt remaining PAPER strategies in _run_auto_engine_cycle
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                conn.execute(
                    "UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug IN ('orb_breakout', 'orm_breakout_15m')",
                    (uid,),
                )
                snap = {"tickers": {"NIFTY": {"price": 24350.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}

                def fake_scan(slug, **kwargs):
                    if slug == "orb_breakout":
                        raise RuntimeError("Transient Yahoo candle failure")
                    return {
                        "triggered": True,
                        "chosen": {
                            "strike": 24350,
                            "option_type": "CE",
                            "contract_symbol": "NIFTY 24350 CE",
                            "ltp": 125.0,
                            "reason": "15m Breakout",
                        },
                    }

                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap), mock.patch.object(
                    market_data, "scan_live_option_signals", side_effect=fake_scan
                ):
                    placed = engine._run_auto_engine_cycle(conn, uid, "09:35", db.now_ist().strftime("%Y-%m-%d"), True)
                self.assertEqual(placed, 1)
                pos_rows = conn.execute("SELECT strategy_slug, mode FROM positions WHERE user_id = ?", (uid,)).fetchall()
                self.assertEqual(len(pos_rows), 1)
                self.assertEqual(pos_rows[0]["strategy_slug"], "orm_breakout_15m")
                self.assertEqual(pos_rows[0]["mode"], "PAPER")

                # Verify _deploy_all_paper activates all strategies in PAPER and turns Auto-Engine ON
                conn.execute("UPDATE users SET auto_engine_enabled = 0 WHERE id = ?", (uid,))
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                conn.commit()
                p_res = engine._deploy_all_paper(conn, uid)
                self.assertTrue(p_res["ok"])
                self.assertGreaterEqual(p_res["deployed_count"], 7)
                modes = {r["mode"] for r in conn.execute("SELECT mode FROM strategies WHERE user_id = ?", (uid,)).fetchall()}
                self.assertEqual(modes, {"PAPER"})
                self.assertEqual(
                    conn.execute("SELECT auto_engine_enabled FROM users WHERE id = ?", (uid,)).fetchone()["auto_engine_enabled"],
                    1,
                )

                # Verify _deploy_all_live requires a valid today-connected broker, then switches all strategies to LIVE
                conn.execute("UPDATE broker_connections SET status = 'DISCONNECTED', access_token = '' WHERE user_id = ?", (uid,))
                conn.commit()
                with self.assertRaises(ValueError):
                    engine._deploy_all_live(conn, uid)

                conn.execute(
                    "UPDATE broker_connections SET status = 'CONNECTED', api_key = 'ang_key', client_id = 'A101', access_token = 'live_tok', last_verified_at = ? WHERE user_id = ? AND broker_code = 'angelone'",
                    (db.now_ist_iso(), uid),
                )
                conn.commit()
                l_res = engine._deploy_all_live(conn, uid)
                self.assertTrue(l_res["ok"])
                self.assertEqual(l_res["broker_code"], "angelone")
                live_modes = {r["mode"] for r in conn.execute("SELECT mode FROM strategies WHERE user_id = ?", (uid,)).fetchall()}
                self.assertEqual(live_modes, {"LIVE"})
            finally:
                conn.close()

    def test_corrupt_db_auto_recovery(self) -> None:
        import sqlite3 as _sqlite3

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            bad_db = os.path.join(tmp, "gammadesk.db")
            with open(bad_db, "wb") as f:
                f.write(b"NOT A VALID SQLITE DATABASE HEADER\x00\x01\x02")
            db.DB_PATH = bad_db
            db._LAST_RECOVER_TS = 0.0
            try:
                db.init_db()
                created = db.create_user("recover@gammadesk.in", "Recover Trader", "Secret123!")
                self.assertEqual(created["user"]["email"], "recover@gammadesk.in")
                corrupt_backups = [p for p in os.listdir(tmp) if ".corrupt." in p]
                self.assertTrue(len(corrupt_backups) >= 1)

                # Simulate mid-flight malformed DB error during worker loop
                with open(bad_db, "wb") as f:
                    f.write(b"CORRUPTED MID-FLIGHT IMAGE\x00\x00")
                db._LAST_RECOVER_TS = 0.0
                recovered = db.recover_if_corrupt(_sqlite3.DatabaseError("database disk image is malformed"))
                self.assertTrue(recovered)
                conn = db.get_conn()
                try:
                    self.assertEqual(conn.execute("PRAGMA quick_check(1);").fetchone()[0], "ok")
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db
                db._LAST_RECOVER_TS = 0.0

    def test_warm_option_subscriptions_populates_watched_tokens(self) -> None:
        orig_watched = dict(live_feed.live_stream._watched_options)
        live_feed.live_stream._watched_options.clear()
        orig_status = brokers.instrument_master.status
        orig_resolve = brokers.instrument_master.resolve_option_contract
        orig_snap = live_feed.live_stream.get_snapshot
        try:
            brokers.instrument_master.status = lambda: {"contracts_count": 100, "age_seconds": 10}
            brokers.instrument_master.resolve_option_contract = lambda idx, strike, opt: {
                "exchange": "NFO" if idx == "NIFTY" else "BFO",
                "symbol_token": f"{idx}_{int(strike)}_{opt}",
            }
            live_feed.live_stream.get_snapshot = lambda: {
                "tickers": {
                    "NIFTY": {"price": 25900.0},
                    "SENSEX": {"price": 84500.0},
                }
            }
            count = engine._warm_option_subscriptions()
            # 7 strikes (ITM3..OTM3) x 2 option types x 2 indices (NIFTY + SENSEX) = 28 watched contracts
            self.assertEqual(count, 28)
            self.assertEqual(live_feed.live_stream.status()["subscribed_options"], 28)
        finally:
            brokers.instrument_master.status = orig_status
            brokers.instrument_master.resolve_option_contract = orig_resolve
            live_feed.live_stream.get_snapshot = orig_snap
            live_feed.live_stream._watched_options.clear()
            live_feed.live_stream._watched_options.update(orig_watched)

    def test_live_signal_waits_for_today_session_and_closed_candles(self) -> None:
        from datetime import datetime
        from unittest import mock

        today_str = "2026-12-01"
        yesterday_str = "2026-11-30"

        def make_opt_chart(session_date: str, candles: list[dict]) -> dict:
            orb_915_hi = candles[0]["high"] if candles else 0.0
            return {
                "index_symbol": "NIFTY",
                "contract_symbol": "NIFTY 26050 PE",
                "strike": 26050,
                "option_type": "PE",
                "interval": "15m",
                "range": "1d",
                "anchor_hhmm": "09:15",
                "session_date": session_date,
                "sessions_count": 2,
                "spot": 25950.0,
                "spot_915_close": 25980.0,
                "spot_anchor_close": 25980.0,
                "itm1_ce": 25950,
                "itm1_pe": 26050,
                "vix": 15.8,
                "fetched_at": f"{session_date}T09:15:05+05:30",
                "indicators": {"pdh": 270.0, "pdl": 200.0, "orb_915_high": orb_915_hi, "orb_930_high": None},
                "candles": candles,
            }

        # 1. At 09:15:05 IST when Yahoo still only returns yesterday's session -> MUST NOT trigger
        yest_candles = [
            {"ts": int(datetime(2026, 11, 30, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": yesterday_str, "open": 250.0, "high": 263.97, "low": 245.0, "close": 260.0, "volume": 1000},
            {"ts": int(datetime(2026, 11, 30, 15, 0, tzinfo=market_data.IST).timestamp()), "time": "15:00", "hhmm": "15:00", "date": yesterday_str, "open": 262.0, "high": 286.0, "low": 261.0, "close": 283.91, "volume": 1200},
            {"ts": int(datetime(2026, 11, 30, 15, 15, tzinfo=market_data.IST).timestamp()), "time": "15:15", "hhmm": "15:15", "date": yesterday_str, "open": 284.0, "high": 289.0, "low": 280.0, "close": 285.0, "volume": 900},
        ]
        with mock.patch.object(
            market_data,
            "get_option_ohlc_candles",
            return_value=make_opt_chart(yesterday_str, yest_candles),
        ):
            res_yest = market_data.scan_live_option_signals(
                "orm_breakout_15m",
                "NIFTY",
                timeframe="15m",
                now_dt=datetime(2026, 12, 1, 9, 15, 5, tzinfo=market_data.IST),
            )
            self.assertFalse(res_yest["triggered"])

        # 2. Today's 15m session: 09:15 closed (high 264), 09:30 forming (close 284 > 264)
        # At 09:32:00 and 09:44:59 IST -> MUST NOT trigger because 09:30 15m candle closes at 09:45:00!
        # At 09:45:05 IST -> triggers cleanly for 09:45 candle open!
        today_15m = [
            {"ts": int(datetime(2026, 12, 1, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 250.0, "high": 264.0, "low": 245.0, "close": 260.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 1, 9, 30, tzinfo=market_data.IST).timestamp()), "time": "09:30", "hhmm": "09:30", "date": today_str, "open": 261.0, "high": 288.0, "low": 260.0, "close": 284.0, "volume": 1500},
        ]
        with mock.patch.object(
            market_data,
            "get_option_ohlc_candles",
            return_value=make_opt_chart(today_str, today_15m),
        ):
            self.assertFalse(
                market_data.scan_live_option_signals(
                    "orm_breakout_15m",
                    "NIFTY",
                    timeframe="15m",
                    now_dt=datetime(2026, 12, 1, 9, 16, 0, tzinfo=market_data.IST),
                )["triggered"]
            )
            self.assertFalse(
                market_data.scan_live_option_signals(
                    "orm_breakout_15m",
                    "NIFTY",
                    timeframe="15m",
                    now_dt=datetime(2026, 12, 1, 9, 32, 0, tzinfo=market_data.IST),
                )["triggered"]
            )
            self.assertFalse(
                market_data.scan_live_option_signals(
                    "orm_breakout_15m",
                    "NIFTY",
                    timeframe="15m",
                    now_dt=datetime(2026, 12, 1, 9, 44, 59, tzinfo=market_data.IST),
                )["triggered"]
            )
            res_15m_ok = market_data.scan_live_option_signals(
                "orm_breakout_15m",
                "NIFTY",
                timeframe="15m",
                now_dt=datetime(2026, 12, 1, 9, 45, 5, tzinfo=market_data.IST),
            )
            self.assertTrue(res_15m_ok["triggered"])
            self.assertIn("15m close", res_15m_ok["chosen"]["reason"])

        # 3. Today's 5m session: 09:15 closed (high 264), 09:20 forming/closed (close 275 > 264)
        # Blocked at 09:21:00 and 09:24:59 -> Triggers at 09:25:05 IST
        today_5m = [
            {"ts": int(datetime(2026, 12, 1, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 250.0, "high": 264.0, "low": 245.0, "close": 260.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 1, 9, 20, tzinfo=market_data.IST).timestamp()), "time": "09:20", "hhmm": "09:20", "date": today_str, "open": 261.0, "high": 278.0, "low": 260.0, "close": 275.0, "volume": 1200},
        ]
        with mock.patch.object(
            market_data,
            "get_option_ohlc_candles",
            return_value=make_opt_chart(today_str, today_5m),
        ):
            self.assertFalse(
                market_data.scan_live_option_signals(
                    "orb_breakout",
                    "NIFTY",
                    timeframe="5m",
                    now_dt=datetime(2026, 12, 1, 9, 21, 0, tzinfo=market_data.IST),
                )["triggered"]
            )
            self.assertFalse(
                market_data.scan_live_option_signals(
                    "orb_breakout",
                    "NIFTY",
                    timeframe="5m",
                    now_dt=datetime(2026, 12, 1, 9, 24, 59, tzinfo=market_data.IST),
                )["triggered"]
            )
            res_5m_ok = market_data.scan_live_option_signals(
                "orb_breakout",
                "NIFTY",
                timeframe="5m",
                now_dt=datetime(2026, 12, 1, 9, 25, 5, tzinfo=market_data.IST),
            )
            self.assertTrue(res_5m_ok["triggered"])
            self.assertIn("5m close", res_5m_ok["chosen"]["reason"])

    def test_fetch_yahoo_chart_merges_intraday_live_ticks(self) -> None:
        import json as _json
        from datetime import datetime
        from unittest import mock

        ts_915 = int(datetime(2026, 12, 1, 9, 15, 0, tzinfo=market_data.IST).timestamp())
        ts_930 = int(datetime(2026, 12, 1, 9, 30, 0, tzinfo=market_data.IST).timestamp())
        ts_932_tick = int(datetime(2026, 12, 1, 9, 32, 14, tzinfo=market_data.IST).timestamp())
        fake_yahoo = {
            "chart": {
                "result": [
                    {
                        "meta": {"regularMarketPrice": 25890.0, "chartPreviousClose": 25950.0},
                        "timestamp": [ts_915, ts_930, ts_932_tick],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [25980.0, 25940.0, 25910.0],
                                    "high": [25995.0, 25945.0, 25955.0],
                                    "low": [25930.0, 25900.0, 25885.0],
                                    "close": [25940.0, 25910.0, 25890.0],
                                    "volume": [100, 120, 80],
                                }
                            ]
                        },
                    }
                ]
            }
        }

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return _json.dumps(fake_yahoo).encode("utf-8")

        market_data._CACHE.clear()
        with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
            res = market_data.fetch_yahoo_chart("^NSEI", interval="15m", range_str="1d", ttl_seconds=0)
        candles = res["candles"]
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[0]["time"], "09:15")
        self.assertEqual(candles[1]["time"], "09:30")
        self.assertEqual(candles[1]["open"], 25940.0)
        self.assertEqual(candles[1]["high"], 25955.0)
        self.assertEqual(candles[1]["low"], 25885.0)
        self.assertEqual(candles[1]["close"], 25890.0)
        self.assertEqual(candles[1]["volume"], 200)

    def test_ws_spot_preserved_during_poll(self) -> None:
        import time
        from unittest import mock

        stream = live_feed.LiveMarketStream()
        stream._snapshot = {
            "tickers": {
                "NIFTY": {"price": 25700.0, "prev_close": 25900.0, "change": -200.0, "change_pct": -0.77},
                "SENSEX": {"price": 83700.0, "prev_close": 84500.0, "change": -800.0, "change_pct": -0.95},
                "INDIAVIX": {"price": 15.8},
            }
        }
        stream._ws_connected = True
        stream._apply_ws_tick({"exchange_type": 1, "token": "99926000", "ltp": 25712.45})
        self.assertEqual(stream._snapshot["tickers"]["NIFTY"]["price"], 25712.45)
        self.assertGreater(stream._ws_spot_ts, 0.0)
        now_ts = time.time()
        self.assertTrue(stream._ws_connected and (now_ts - stream._ws_spot_ts) < 30.0)

    def test_market_clock_updates_live_when_ws_snapshot_was_preopen(self) -> None:
        import time
        from unittest import mock

        stream = live_feed.LiveMarketStream()
        stream._running = True
        stream._ws_connected = True
        stream._ws_spot_ts = time.time()
        stream._snapshot = {
            "market_open": False,
            "market_status": "Pre-open · Market opens 09:15 IST",
            "tickers": {
                "NIFTY": {"price": 25659.55, "prev_close": 26150.55, "change": -491.0, "change_pct": -1.88},
                "SENSEX": {"price": 83580.75, "prev_close": 85021.02, "change": -1440.27, "change_pct": -1.69},
                "INDIAVIX": {"price": 16.0, "prev_close": 16.38, "change": -0.38, "change_pct": -2.36},
            },
        }
        with mock.patch.object(market_data, "is_indian_market_open", return_value=(True, "Market open · NSE/BSE F&O live")):
            snap1 = stream.get_snapshot()
            self.assertTrue(snap1["market_open"])
            self.assertEqual(snap1["market_status"], "Market open · NSE/BSE F&O live")

            stream._apply_ws_tick({"exchange_type": 1, "token": "99926000", "ltp": 25680.0})
            _, snap2 = stream.wait_for_tick(0, timeout=0.05)
            self.assertTrue(snap2["market_open"])
            self.assertEqual(snap2["market_status"], "Market open · NSE/BSE F&O live")

    def test_angelone_direct_snapshot_option_candles_and_no_yahoo_calls(self) -> None:
        from unittest import mock

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "ao_direct.db")
            db.init_db()
            created = db.create_user("ao@gammadesk.in", "AO Direct", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', api_key = 'ao_key', client_id = 'C100', access_token = 'ao_live_jwt'
                    WHERE user_id = ? AND broker_code = 'angelone'
                    """,
                    (uid,),
                )
                conn.commit()
            finally:
                conn.close()

            tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "ao_master.json"))
            tmp_master.load_from_rows(
                [
                    {
                        "token": "48211",
                        "symbol": "NIFTY01DEC2625700PE",
                        "name": "NIFTY",
                        "expiry": "01DEC2026",
                        "strike": "2570000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    }
                ]
            )
            market_data._CACHE.clear()
            market_data._AO_FAIL_COOLDOWN.clear()

            def fake_quote(self_client, exchange_tokens, mode="OHLC"):
                return {
                    "quotes": {
                        "NSE:99926000": {"exchange": "NSE", "symbolToken": "99926000", "ltp": 25660.0, "close": 26150.0, "open": 25900.0},
                        "BSE:99919000": {"exchange": "BSE", "symbolToken": "99919000", "ltp": 83580.0, "close": 85020.0, "open": 84100.0},
                        "NSE:99926017": {"exchange": "NSE", "symbolToken": "99926017", "ltp": 16.0, "close": 16.38, "open": 16.1},
                        "NFO:48211": {"exchange": "NFO", "symbolToken": "48211", "ltp": 248.55},
                    },
                    "fetched": [],
                    "latency_ms": 14,
                }

            def fake_candles(self_client, exchange, symboltoken, interval, fromdate, todate):
                if exchange == "NFO" and symboltoken == "48211":
                    return {
                        "candles": [
                            ["2026-12-01T09:15:00+05:30", 190.0, 205.0, 185.0, 200.0, 12000],
                            ["2026-12-02T09:15:00+05:30", 210.0, 228.0, 208.0, 224.0, 25000],
                            ["2026-12-02T09:30:00+05:30", 224.0, 252.0, 222.0, 248.5, 31000],
                        ],
                        "latency_ms": 19,
                    }
                return {
                    "candles": [
                        ["2026-12-01T09:15:00+05:30", 25900.0, 25950.0, 25880.0, 25920.0, 1000],
                        ["2026-12-02T09:15:00+05:30", 25720.0, 25760.0, 25690.0, 25710.0, 1500],
                        ["2026-12-02T09:30:00+05:30", 25710.0, 25715.0, 25640.0, 25660.0, 1800],
                    ],
                    "latency_ms": 16,
                }

            try:
                with mock.patch.object(
                    market_data, "fetch_yahoo_chart", side_effect=AssertionError("Yahoo Finance should not be called")
                ), mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    brokers.AngelOneClient, "get_market_quote", fake_quote
                ), mock.patch.object(
                    brokers.AngelOneClient, "get_candle_data", fake_candles
                ):
                    snap = market_data.get_live_market_snapshot()
                    self.assertEqual(snap["data_source"], "AngelOne SmartAPI")
                    self.assertEqual(snap["tickers"]["NIFTY"]["price"], 25660.0)
                    self.assertEqual(snap["tickers"]["SENSEX"]["price"], 83580.0)

                    opt_chart = market_data.get_option_ohlc_candles("NIFTY", 25700, "PE", interval="15m", range_str="1d")
                    self.assertEqual(opt_chart["data_source"], "angelone_option_candles")
                    self.assertEqual(opt_chart["session_date"], "2026-12-02")
                    self.assertEqual(opt_chart["candles"][-1]["close"], 248.5)
                    self.assertEqual(opt_chart["indicators"]["pdh"], 205.0)

                    stream = live_feed.LiveMarketStream()
                    ltp_val, ltp_src = stream.get_option_ltp("NIFTY", 25700, "PE", symbol_token="48211", exchange="NFO")
                    self.assertEqual(ltp_val, 248.55)
                    self.assertEqual(ltp_src, "angelone_rest")
            finally:
                db.DB_PATH = orig_db
                market_data._CACHE.clear()
                market_data._AO_FAIL_COOLDOWN.clear()

    def test_renko_bar0_surge_and_strict_930_orb_and_boundary_cache(self) -> None:
        from datetime import datetime
        from unittest import mock

        today_str = "2026-12-02"
        # 1. Replicate NIFTY 08 DEC 25700 PUT chart: 09:15 bar surges +74 pts (132 -> 206, 7 green Renko bricks inside bar 0),
        # followed by consolidation (09:20..09:40) without closing above 09:30 high (234.45).
        bars_5m = [
            {"ts": int(datetime(2026, 12, 2, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 132.0, "high": 214.0, "low": 132.0, "close": 206.0, "volume": 15000},
            {"ts": int(datetime(2026, 12, 2, 9, 20, tzinfo=market_data.IST).timestamp()), "time": "09:20", "hhmm": "09:20", "date": today_str, "open": 205.0, "high": 223.0, "low": 198.0, "close": 208.0, "volume": 12000},
            {"ts": int(datetime(2026, 12, 2, 9, 25, tzinfo=market_data.IST).timestamp()), "time": "09:25", "hhmm": "09:25", "date": today_str, "open": 208.0, "high": 230.0, "low": 203.0, "close": 227.0, "volume": 14000},
            {"ts": int(datetime(2026, 12, 2, 9, 30, tzinfo=market_data.IST).timestamp()), "time": "09:30", "hhmm": "09:30", "date": today_str, "open": 230.1, "high": 234.45, "low": 213.0, "close": 219.6, "volume": 16000},
            {"ts": int(datetime(2026, 12, 2, 9, 35, tzinfo=market_data.IST).timestamp()), "time": "09:35", "hhmm": "09:35", "date": today_str, "open": 221.0, "high": 229.0, "low": 210.0, "close": 224.0, "volume": 11000},
            {"ts": int(datetime(2026, 12, 2, 9, 40, tzinfo=market_data.IST).timestamp()), "time": "09:40", "hhmm": "09:40", "date": today_str, "open": 224.0, "high": 230.0, "low": 217.0, "close": 226.0, "volume": 9000},
        ]
        inds_5m = market_data.compute_option_indicators(bars_5m, None)
        self.assertEqual(inds_5m["orb_930_high"], 234.45)

        # ALL 4 Renko strategies MUST trigger immediately on bar 0 AND when allow_active_streak=True at bar 5
        for slug in ("renko_2_10_block_size", "renko_3_10_block_size", "renko_2_blocks_15m", "renko_3_blocks_15m"):
            sig_bar0 = market_data.evaluate_option_strategy(slug, bars_5m, 0, inds_5m)
            self.assertIsNotNone(sig_bar0, f"{slug} should trigger on bar_idx == 0 surge")
            self.assertIsNone(market_data.evaluate_option_strategy(slug, bars_5m, 5, inds_5m, params={"allow_active_streak": False}))
            sig_active = market_data.evaluate_option_strategy(slug, bars_5m, 5, inds_5m, params={"allow_active_streak": True})
            self.assertIsNotNone(sig_active, f"{slug} should catch ongoing active green streak when allow_active_streak=True")

        # Live scan for 5m & 15m Renko must NOT fire at 09:16 / 09:19 while bar 0 is unclosed;
        # 5m strategies trigger cleanly after 09:20 close, while 15m strategies wait until 09:30 close.
        one_bar_15m = [bars_5m[0]]
        chart_pe_15m = {
            "index_symbol": "NIFTY",
            "contract_symbol": "NIFTY 25700 PE",
            "strike": 25700,
            "option_type": "PE",
            "interval": "15m",
            "range": "1d",
            "anchor_hhmm": "09:15",
            "session_date": today_str,
            "sessions_count": 1,
            "spot": 25660.0,
            "spot_915_close": 25690.0,
            "spot_anchor_close": 25690.0,
            "itm1_ce": 25650,
            "itm1_pe": 25700,
            "vix": 16.0,
            "indicators": {"pdh": 140.0, "pdl": 100.0, "orb_915_high": 214.0, "orb_930_high": None},
            "candles": one_bar_15m,
            "prev_candles": [],
        }
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=chart_pe_15m):
            for slug, tf in (
                ("renko_2_10_block_size", "5m"),
                ("renko_3_10_block_size", "5m"),
                ("renko_2_blocks_15m", "15m"),
                ("renko_3_blocks_15m", "15m"),
            ):
                res_unclosed = market_data.scan_live_option_signals(
                    slug,
                    "NIFTY",
                    apply_on="PE",
                    timeframe=tf,
                    params={"allow_active_streak": True},
                    now_dt=datetime(2026, 12, 2, 9, 19, 10, tzinfo=market_data.IST),
                )
                self.assertFalse(res_unclosed["triggered"], f"Live scan for {slug} must ignore unclosed bar at 09:19:10")

            for slug, tf, expected_920 in (
                ("renko_2_10_block_size", "5m", True),
                ("renko_3_10_block_size", "5m", True),
                ("renko_2_blocks_15m", "15m", False),
                ("renko_3_blocks_15m", "15m", False),
            ):
                res_920 = market_data.scan_live_option_signals(
                    slug,
                    "NIFTY",
                    apply_on="PE",
                    timeframe=tf,
                    params={"allow_active_streak": True},
                    now_dt=datetime(2026, 12, 2, 9, 20, 5, tzinfo=market_data.IST),
                )
                self.assertEqual(res_920["triggered"], expected_920, f"Unexpected 09:20:05 trigger for {slug}")

            for slug in ("renko_2_blocks_15m", "renko_3_blocks_15m"):
                res_930 = market_data.scan_live_option_signals(
                    slug,
                    "NIFTY",
                    apply_on="PE",
                    timeframe="15m",
                    params={"allow_active_streak": True},
                    now_dt=datetime(2026, 12, 2, 9, 30, 5, tzinfo=market_data.IST),
                )
                self.assertTrue(res_930["triggered"], f"Live scan for {slug} should trigger after 09:30 close")

        # 2. Verify nifty_breakout_bot does NOT falsely enter when 09:30 high (234.45) is never closed above
        chart_pe_930 = dict(chart_pe_15m)
        chart_pe_930["interval"] = "5m"
        chart_pe_930["candles"] = bars_5m
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=chart_pe_930):
            res_930_false = market_data.scan_live_option_signals(
                "nifty_breakout_bot",
                "NIFTY",
                apply_on="PE",
                timeframe="5m",
                now_dt=datetime(2026, 12, 2, 9, 43, 5, tzinfo=market_data.IST),
            )
            self.assertFalse(res_930_false["triggered"])

        # Missing 09:30 bar in live hours must NOT guess bar[3]
        bars_missing_930 = [b for b in bars_5m if b["hhmm"] != "09:30"] + [
            {"ts": int(datetime(2026, 12, 2, 9, 45, tzinfo=market_data.IST).timestamp()), "time": "09:45", "hhmm": "09:45", "date": today_str, "open": 225.0, "high": 240.0, "low": 224.0, "close": 238.0, "volume": 9000}
        ]
        chart_missing = dict(chart_pe_930)
        chart_missing["candles"] = bars_missing_930
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=chart_missing):
            res_missing = market_data.scan_live_option_signals(
                "nifty_breakout_bot",
                "NIFTY",
                apply_on="PE",
                timeframe="5m",
                now_dt=datetime(2026, 12, 2, 9, 50, 5, tzinfo=market_data.IST),
            )
            self.assertFalse(res_missing["triggered"])

        # 3. Verify intraday candle cache invalidates immediately across a 5m bar boundary
        market_data._CACHE.clear()
        market_data._CACHE_BUCKETS.clear()
        calls = {"count": 0}

        class FakeClient:
            api_key = "k"
            jwt_token = "t"

            def get_candle_data(self, exchange, symboltoken, interval, fromdate, todate):
                calls["count"] += 1
                return {
                    "candles": [["2026-12-02T09:30:00+05:30", 220.0, 234.45, 213.0, 219.6 + calls["count"], 1000]],
                    "latency_ms": 5,
                }

        fc = FakeClient()
        market_data.fetch_angelone_candles(
            fc, "NFO", "48211", interval="5m", range_str="1d", ttl_seconds=60,
            now_dt=datetime(2026, 12, 2, 9, 34, 40, tzinfo=market_data.IST),
        )
        market_data.fetch_angelone_candles(
            fc, "NFO", "48211", interval="5m", range_str="1d", ttl_seconds=60,
            now_dt=datetime(2026, 12, 2, 9, 34, 55, tzinfo=market_data.IST),
        )
        self.assertEqual(calls["count"], 1)  # same 5m bar bucket -> cache hit
        market_data.fetch_angelone_candles(
            fc, "NFO", "48211", interval="5m", range_str="1d", ttl_seconds=60,
            now_dt=datetime(2026, 12, 2, 9, 35, 0, tzinfo=market_data.IST),
        )
        self.assertEqual(calls["count"], 2)  # new 5m bar boundary -> cache bypassed immediately!

    def test_renko_3_10_and_2_10_block_size_strategies(self) -> None:
        from unittest import mock

        # Build step-by-step 10pt Renko green bricks: bar 0=0 bricks, bar 1=1G, bar 2=2G, bar 3=3G, bar 4=4G, bar 5=Red reversal
        bars = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": "2026-12-02", "open": 100.0, "high": 104.0, "low": 99.0, "close": 102.0, "volume": 500},
            {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": "2026-12-02", "open": 102.0, "high": 112.0, "low": 101.0, "close": 111.0, "volume": 600},
            {"ts": 3, "time": "09:25", "hhmm": "09:25", "date": "2026-12-02", "open": 111.0, "high": 122.0, "low": 110.0, "close": 121.0, "volume": 700},
            {"ts": 4, "time": "09:30", "hhmm": "09:30", "date": "2026-12-02", "open": 121.0, "high": 133.0, "low": 120.0, "close": 131.0, "volume": 800},
            {"ts": 5, "time": "09:35", "hhmm": "09:35", "date": "2026-12-02", "open": 131.0, "high": 144.0, "low": 130.0, "close": 141.0, "volume": 800},
            {"ts": 6, "time": "09:40", "hhmm": "09:40", "date": "2026-12-02", "open": 141.0, "high": 141.0, "low": 118.0, "close": 119.0, "volume": 900},
        ]
        inds = market_data.compute_option_indicators(bars, None)

        # Renko_2_10-Block Size: continuous 2 green blocks -> 3rd green block entry (bar 3)
        self.assertIsNone(market_data.evaluate_option_strategy("renko_2_10_block_size", bars, 1, inds))
        self.assertIsNone(market_data.evaluate_option_strategy("renko_2_10_block_size", bars, 2, inds))
        sig_2_10 = market_data.evaluate_option_strategy("renko_2_10_block_size", bars, 3, inds)
        self.assertIsNotNone(sig_2_10)
        self.assertEqual(sig_2_10["side"], "BUY")
        self.assertIn("3rd green block entry", sig_2_10["reason"])

        # Renko_3_10-Block Size: continuous 3 green blocks -> 4th green block entry (bar 4)
        self.assertIsNone(market_data.evaluate_option_strategy("renko_3_10_block_size", bars, 2, inds))
        self.assertIsNone(market_data.evaluate_option_strategy("renko_3_10_block_size", bars, 3, inds))
        sig_3_10 = market_data.evaluate_option_strategy("renko_3_10_block_size", bars, 4, inds)
        self.assertIsNotNone(sig_3_10)
        self.assertEqual(sig_3_10["side"], "BUY")
        self.assertIn("4th green block entry", sig_3_10["reason"])

        # Backtest verifies dynamic Red-block-close Target/SL exit on both new strategies
        sess_date = "2026-12-02"
        spot_renko = [
            {"ts": 1, "time": f"{sess_date} 09:15", "date": sess_date, "open": 24000.0, "high": 24005.0, "low": 23995.0, "close": 24000.0, "volume": 100},
            {"ts": 2, "time": f"{sess_date} 09:20", "date": sess_date, "open": 24000.0, "high": 24025.0, "low": 24000.0, "close": 24022.0, "volume": 100},
            {"ts": 3, "time": f"{sess_date} 09:25", "date": sess_date, "open": 24022.0, "high": 24045.0, "low": 24020.0, "close": 24042.0, "volume": 100},
            {"ts": 4, "time": f"{sess_date} 09:30", "date": sess_date, "open": 24042.0, "high": 24068.0, "low": 24040.0, "close": 24065.0, "volume": 100},
            {"ts": 5, "time": f"{sess_date} 09:35", "date": sess_date, "open": 24065.0, "high": 24135.0, "low": 24065.0, "close": 24130.0, "volume": 200},
            {"ts": 6, "time": f"{sess_date} 09:40", "date": sess_date, "open": 24130.0, "high": 24132.0, "low": 24050.0, "close": 24060.0, "volume": 200},
            {"ts": 7, "time": f"{sess_date} 13:20", "date": sess_date, "open": 24060.0, "high": 24100.0, "low": 24050.0, "close": 24080.0, "volume": 200},
        ]
        vix_bars = [{"ts": 1, "time": sess_date, "date": sess_date, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_renko[-1]["close"], "candles": spot_renko}
            ),
        ):
            bt_2_10 = market_data.run_backtest(
                strategy_slug="renko_2_10_block_size",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                apply_on="CE",
            )
            bt_3_10 = market_data.run_backtest(
                strategy_slug="renko_3_10_block_size",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                apply_on="CE",
            )
        self.assertEqual(len(bt_2_10["trades"]), 1)
        self.assertEqual(bt_2_10["trades"][0]["target"], 0.0)
        self.assertEqual(bt_2_10["trades"][0]["sl"], 0.0)
        self.assertEqual(len(bt_3_10["trades"]), 1)
        self.assertEqual(bt_3_10["trades"][0]["target"], 0.0)
        self.assertEqual(bt_3_10["trades"][0]["sl"], 0.0)
        self.assertLessEqual(bt_2_10["trades"][0]["entry_time"], bt_3_10["trades"][0]["entry_time"])

    def test_renko_atr_5m_and_pdc_renko_atr_5m_strategies(self) -> None:
        from unittest import mock

        # Build 15 previous-day 5m option bars closing RED (open 140.0 -> close 110.0) with ~5pt true range (ATR14 ~= 5.0)
        prev_red_bars = []
        for idx_i in range(15):
            o_px = 140.0 - (idx_i * 2.0)
            c_px = 140.0 - ((idx_i + 1) * 2.0)
            prev_red_bars.append(
                {
                    "ts": 100 + idx_i,
                    "time": f"09:{15 + idx_i:02d}",
                    "hhmm": f"09:{15 + idx_i:02d}",
                    "date": "2026-12-01",
                    "open": o_px,
                    "high": o_px + 2.0,
                    "low": c_px - 1.0,
                    "close": c_px,
                    "volume": 500,
                }
            )
        prev_green_bars = [dict(b, open=110.0 + i * 2.0, close=112.0 + i * 2.0, high=114.0 + i * 2.0, low=109.0 + i * 2.0) for i, b in enumerate(prev_red_bars)]

        # Current day bars carrying forward Traditional Renko RED close (brick_low=110, brick_high=115, trend=-1):
        # 2x reversal (+10pt to >=120) creates 1st Green brick (115->120) at bar 2, 2nd (120->125) at bar 3,
        # 3rd (125->130) at bar 4, 4th (130->135) at bar 5, and Red reversal at bar 6.
        cur_bars = [
            {"ts": 201, "time": "09:15", "hhmm": "09:15", "date": "2026-12-02", "open": 110.0, "high": 113.0, "low": 109.0, "close": 111.0, "volume": 500},
            {"ts": 202, "time": "09:20", "hhmm": "09:20", "date": "2026-12-02", "open": 111.0, "high": 117.0, "low": 110.0, "close": 116.0, "volume": 600},
            {"ts": 203, "time": "09:25", "hhmm": "09:25", "date": "2026-12-02", "open": 116.0, "high": 122.0, "low": 115.0, "close": 121.0, "volume": 700},
            {"ts": 204, "time": "09:30", "hhmm": "09:30", "date": "2026-12-02", "open": 121.0, "high": 127.0, "low": 120.0, "close": 126.0, "volume": 800},
            {"ts": 205, "time": "09:35", "hhmm": "09:35", "date": "2026-12-02", "open": 126.0, "high": 132.0, "low": 125.0, "close": 131.0, "volume": 800},
            {"ts": 206, "time": "09:40", "hhmm": "09:40", "date": "2026-12-02", "open": 131.0, "high": 137.0, "low": 130.0, "close": 136.0, "volume": 850},
            {"ts": 207, "time": "09:45", "hhmm": "09:45", "date": "2026-12-02", "open": 136.0, "high": 136.0, "low": 114.0, "close": 115.0, "volume": 900},
        ]

        inds_red_prev = market_data.compute_option_indicators(cur_bars, prev_red_bars)
        self.assertTrue(inds_red_prev["prev_day_red"])
        self.assertAlmostEqual(inds_red_prev["renko_atr_brick_size"], 5.0, delta=0.5)

        # Renko_ATR_5M: 3 continuous green ATR14 blocks -> 4th green block entry (bar 5, NOT bar 4)
        self.assertIsNone(market_data.evaluate_option_strategy("renko_atr_5m", cur_bars, 3, inds_red_prev))
        self.assertIsNone(market_data.evaluate_option_strategy("renko_atr_5m", cur_bars, 4, inds_red_prev))
        sig_atr = market_data.evaluate_option_strategy("renko_atr_5m", cur_bars, 5, inds_red_prev)
        self.assertIsNotNone(sig_atr)
        self.assertEqual(sig_atr["side"], "BUY")
        self.assertIn("4th green block entry", sig_atr["reason"])

        # PDC_Renko_ATR_5M: Prev day RED + Current day 1st block GREEN (bar 2) -> Buy 2nd block (bar 3)
        self.assertIsNone(market_data.evaluate_option_strategy("pdc_renko_atr_5m", cur_bars, 2, inds_red_prev))
        sig_pdc = market_data.evaluate_option_strategy("pdc_renko_atr_5m", cur_bars, 3, inds_red_prev)
        self.assertIsNotNone(sig_pdc)
        self.assertEqual(sig_pdc["side"], "BUY")
        self.assertIn("Buy 2nd green block", sig_pdc["reason"])

        # Must NOT trigger PDC_Renko_ATR_5M if previous day closed GREEN
        inds_green_prev = market_data.compute_option_indicators(cur_bars, prev_green_bars)
        self.assertFalse(inds_green_prev["prev_day_red"])
        self.assertIsNone(market_data.evaluate_option_strategy("pdc_renko_atr_5m", cur_bars, 3, inds_green_prev))

        # Must NOT trigger PDC_Renko_ATR_5M if current day's very 1st Renko block was RED (even if it turns green later)
        cur_first_red = [
            {"ts": 301, "time": "09:15", "hhmm": "09:15", "date": "2026-12-02", "open": 110.0, "high": 111.0, "low": 103.0, "close": 104.0, "volume": 500},
            {"ts": 302, "time": "09:20", "hhmm": "09:20", "date": "2026-12-02", "open": 104.0, "high": 116.0, "low": 104.0, "close": 115.0, "volume": 600},
            {"ts": 303, "time": "09:25", "hhmm": "09:25", "date": "2026-12-02", "open": 115.0, "high": 122.0, "low": 115.0, "close": 121.0, "volume": 700},
            {"ts": 304, "time": "09:30", "hhmm": "09:30", "date": "2026-12-02", "open": 121.0, "high": 128.0, "low": 120.0, "close": 127.0, "volume": 700},
        ]
        inds_first_red = market_data.compute_option_indicators(cur_first_red, prev_red_bars)
        today_first_red_bricks = [b for b in inds_first_red["renko_atr_bricks"] if b["bar_idx"] >= 0]
        self.assertEqual(today_first_red_bricks[0]["dir"], -1)
        self.assertIsNone(market_data.evaluate_option_strategy("pdc_renko_atr_5m", cur_first_red, 3, inds_first_red))

        # Verify 2-day backtest & MTM ATR14 red-block exit
        d1, d2 = "2026-12-01", "2026-12-02"
        spot_2d = []
        for idx_i in range(16):
            sp = 24250.0 - (idx_i * 15.0)
            spot_2d.append({"ts": 10 + idx_i, "time": f"{d1} 09:{15 + idx_i:02d}", "date": d1, "open": sp + 8.0, "high": sp + 12.0, "low": sp - 5.0, "close": sp, "volume": 100})
        spot_2d.extend([
            {"ts": 50, "time": f"{d2} 09:15", "date": d2, "open": 24095.0, "high": 24105.0, "low": 24090.0, "close": 24100.0, "volume": 100},
            {"ts": 51, "time": f"{d2} 09:20", "date": d2, "open": 24100.0, "high": 24135.0, "low": 24098.0, "close": 24130.0, "volume": 100},
            {"ts": 52, "time": f"{d2} 09:25", "date": d2, "open": 24130.0, "high": 24168.0, "low": 24128.0, "close": 24162.0, "volume": 100},
            {"ts": 53, "time": f"{d2} 09:30", "date": d2, "open": 24162.0, "high": 24198.0, "low": 24160.0, "close": 24195.0, "volume": 100},
            {"ts": 54, "time": f"{d2} 09:35", "date": d2, "open": 24195.0, "high": 24230.0, "low": 24192.0, "close": 24225.0, "volume": 100},
            {"ts": 55, "time": f"{d2} 09:40", "date": d2, "open": 24225.0, "high": 24225.0, "low": 24050.0, "close": 24060.0, "volume": 200},
        ])
        vix_2d = [{"ts": 1, "time": d1, "date": d1, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_2d} if sym == "^INDIAVIX" else {"price": spot_2d[-1]["close"], "candles": spot_2d}
            ),
        ):
            bt_atr = market_data.run_backtest(
                strategy_slug="renko_atr_5m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                apply_on="CE",
            )
            bt_pdc = market_data.run_backtest(
                strategy_slug="pdc_renko_atr_5m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                apply_on="CE",
            )
        self.assertGreaterEqual(len(bt_atr["trades"]), 1)
        self.assertEqual(bt_atr["trades"][0]["target"], 0.0)
        self.assertEqual(bt_atr["trades"][0]["sl"], 0.0)
        self.assertEqual(len(bt_pdc["trades"]), 1)
        self.assertEqual(bt_pdc["trades"][0]["date"], d2)
        self.assertEqual(bt_pdc["trades"][0]["target"], 0.0)
        self.assertEqual(bt_pdc["trades"][0]["sl"], 0.0)

    def test_live_trade_tick_rounding_reconcile_and_renko_atr_execution(self) -> None:
        from unittest import mock

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "live_exec.db")
            db.init_db()
            created = db.create_user("live@gammadesk.in", "Live Trader", "Secret123!")
            uid = created["user"]["id"]
            today_str = db.now_ist().strftime("%Y-%m-%d")

            tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "live_master.json"))
            tmp_master.load_from_rows(
                [
                    {
                        "token": "51101",
                        "symbol": "NIFTY08DEC2625650CE",
                        "name": "NIFTY",
                        "expiry": "08DEC2026",
                        "strike": "2565000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    }
                ]
            )

            placed_orders = []

            def fake_place(self_client, exchange, tradingsymbol, symboltoken, side, qty, order_type, price=0.0, product_type="INTRADAY"):
                placed_orders.append({
                    "exchange": exchange,
                    "tradingsymbol": tradingsymbol,
                    "symboltoken": symboltoken,
                    "side": side,
                    "qty": qty,
                    "order_type": order_type,
                    "price": price,
                })
                return {"order_id": f"AO{len(placed_orders)}", "latency_ms": 12}

            conn = db.get_conn()
            try:
                ts_now = db.now_ist_iso()
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', api_key = 'k1', client_id = 'C1', access_token = 'jwt1', last_verified_at = ?
                    WHERE user_id = ? AND broker_code = 'angelone'
                    """,
                    (ts_now, uid),
                )
                conn.execute(
                    "UPDATE strategies SET mode = 'LIVE' WHERE user_id = ? AND slug IN ('renko_atr_5m', 'pdc_renko_atr_5m')",
                    (uid,),
                )
                conn.execute(
                    "UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ? AND slug NOT IN ('renko_atr_5m')",
                    (uid,),
                )
                conn.commit()

                # 1. Verify LIVE auto-engine entry on renko_atr_5m rounds limit price to 0.05 tick
                scan_payload = {
                    "triggered": True,
                    "chosen": {
                        "option_type": "CE",
                        "strike": 25650,
                        "contract_symbol": "NIFTY 25650 CE",
                        "reason": "3 continuous ATR14 (5.00pt) Green Renko blocks -> 4th green block entry",
                        "strength": 20.0,
                        "ltp": 226.13,
                    },
                }
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_snapshot", return_value={"tickers": {"NIFTY": {"price": 25700.0}, "INDIAVIX": {"price": 14.0}}}
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(226.13, "live_bs_tick")
                ), mock.patch.object(
                    market_data, "scan_live_option_signals", return_value=scan_payload
                ), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    placed = engine._run_auto_engine_cycle(conn, uid, "09:40", today_str, True)
                self.assertEqual(placed, 1)
                self.assertEqual(len(placed_orders), 1)
                self.assertEqual(placed_orders[0]["side"], "BUY")
                self.assertEqual(placed_orders[0]["symboltoken"], "51101")
                # 226.13 + _live_aggressive_buffer(226.13)=3.39 -> 229.52 -> rounded to 0.05 tick = 229.50
                self.assertEqual(placed_orders[0]["price"], 229.50)

                # 2. Verify MTM red-block exit triggers LIVE SELL with aggressive marketable limit & 0.05 tick rounding
                conn.execute("UPDATE positions SET entry_time = '09:40' WHERE user_id = ? AND mode = 'LIVE'", (uid,))
                conn.commit()
                red_bars = [
                    {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 210.0, "high": 227.0, "low": 209.0, "close": 226.0, "volume": 100},
                    {"ts": 2, "time": "09:45", "hhmm": "09:45", "date": today_str, "open": 226.0, "high": 226.0, "low": 214.0, "close": 215.0, "volume": 100},
                ]
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(220.33, "angelone_ws")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    market_data,
                    "get_option_ohlc_candles",
                    return_value={"session_date": today_str, "candles": red_bars, "indicators": {"renko_atr_brick_size": 5.0}},
                ), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    engine._mark_to_market_paper_positions(conn, uid)
                self.assertEqual(len(placed_orders), 2)
                self.assertEqual(placed_orders[1]["side"], "SELL")
                # 220.33 - _live_aggressive_buffer(220.33)=3.30 -> 217.03 -> rounded to 0.05 tick = 217.05
                self.assertEqual(placed_orders[1]["price"], 217.05)
                pos_closed = conn.execute("SELECT status FROM positions WHERE user_id = ? AND mode = 'LIVE'", (uid,)).fetchone()
                self.assertEqual(pos_closed["status"], "CLOSED")

                # 3. Verify _reconcile_live_orders closes local OPEN LIVE position when broker rejects BUY
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_snapshot", return_value={"tickers": {"NIFTY": {"price": 25700.0}, "INDIAVIX": {"price": 14.0}}}
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(230.0, "angelone_ws")
                ), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    rej_res = engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "LIVE",
                            "broker_code": "angelone",
                            "strategy_slug": "orb_breakout",
                            "index_symbol": "NIFTY",
                            "strike": 25650,
                            "option_type": "CE",
                            "side": "BUY",
                            "order_type": "LIMIT",
                            "price": 230.50,
                            "lots": 2,
                        },
                    )
                with mock.patch.object(
                    brokers.AngelOneClient,
                    "get_orders",
                    return_value=[{"orderid": rej_res["broker_order_id"], "status": "rejected", "text": "Insufficient margin"}],
                ):
                    engine._reconcile_live_orders(conn, uid)
                rej_pos = conn.execute(
                    "SELECT status, exit_reason FROM positions WHERE user_id = ? AND strategy_slug = 'orb_breakout' ORDER BY id DESC LIMIT 1",
                    (uid,),
                ).fetchone()
                self.assertEqual(rej_pos["status"], "CLOSED")
                self.assertEqual(rej_pos["exit_reason"], "BROKER_REJECTED")
            finally:
                conn.close()
                db.DB_PATH = orig_db

    def test_orb_30m_strategy_and_backtest_breakout_low_sl(self) -> None:
        from datetime import datetime
        from unittest import mock
        import engine

        today_str = "2026-12-02"
        bars = [
            {"ts": int(datetime(2026, 12, 2, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 180.0, "high": 192.0, "low": 176.0, "close": 186.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 2, 9, 20, tzinfo=market_data.IST).timestamp()), "time": "09:20", "hhmm": "09:20", "date": today_str, "open": 186.0, "high": 195.0, "low": 184.0, "close": 194.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 2, 9, 25, tzinfo=market_data.IST).timestamp()), "time": "09:25", "hhmm": "09:25", "date": today_str, "open": 194.0, "high": 204.5, "low": 190.0, "close": 198.0, "volume": 1100},
            {"ts": int(datetime(2026, 12, 2, 9, 30, tzinfo=market_data.IST).timestamp()), "time": "09:30", "hhmm": "09:30", "date": today_str, "open": 198.0, "high": 201.0, "low": 189.0, "close": 193.0, "volume": 900},
            {"ts": int(datetime(2026, 12, 2, 9, 35, tzinfo=market_data.IST).timestamp()), "time": "09:35", "hhmm": "09:35", "date": today_str, "open": 193.0, "high": 199.0, "low": 191.0, "close": 197.0, "volume": 850},
            {"ts": int(datetime(2026, 12, 2, 9, 40, tzinfo=market_data.IST).timestamp()), "time": "09:40", "hhmm": "09:40", "date": today_str, "open": 197.0, "high": 203.0, "low": 195.0, "close": 201.0, "volume": 950},
            # 1st 30m high = 204.5 (from 09:25 bar). 09:45 bar breaks & closes strictly above 204.5 with low=198.25
            {"ts": int(datetime(2026, 12, 2, 9, 45, tzinfo=market_data.IST).timestamp()), "time": "09:45", "hhmm": "09:45", "date": today_str, "open": 201.0, "high": 211.0, "low": 198.25, "close": 209.5, "volume": 1500},
            # Entry next candle (09:50) -> hits +30 TGT at 240.50 (high=244.0)
            {"ts": int(datetime(2026, 12, 2, 9, 50, tzinfo=market_data.IST).timestamp()), "time": "09:50", "hhmm": "09:50", "date": today_str, "open": 210.0, "high": 244.0, "low": 206.0, "close": 241.0, "volume": 1800},
            {"ts": int(datetime(2026, 12, 2, 9, 55, tzinfo=market_data.IST).timestamp()), "time": "09:55", "hhmm": "09:55", "date": today_str, "open": 241.0, "high": 245.0, "low": 238.0, "close": 242.0, "volume": 1200},
        ]
        inds = market_data.compute_option_indicators(bars, None)
        self.assertEqual(inds["orb_30m_high"], 204.5)

        # Must NOT trigger inside 09:15–09:45 window even at 09:45 bar while it is forming (prev is 09:40)
        for idx_check in range(2, 7):
            self.assertIsNone(market_data.evaluate_option_strategy("orb_30m", bars, idx_check, inds))

        # At 09:50 (idx 7), prev=09:45 closed 209.5 > 204.5 -> triggers BUY next candle with SL = breakout low (198.25)
        sig = market_data.evaluate_option_strategy("orb_30m", bars, 7, inds)
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "BUY")
        self.assertEqual(sig["entry_at"], "open")
        self.assertEqual(sig["sl_price"], 198.25)
        self.assertIn("30m High (204.50)", sig["reason"])

        # Backtest verifies entry=next bar open (+slippage), TGT=entry+30, SL=breakout candle low
        spot_bars = [
            {"ts": b["ts"], "time": f"{today_str} {b['hhmm']}", "hhmm": b["hhmm"], "date": today_str, "open": 25000.0 + i * 20.0, "high": 25040.0 + i * 20.0, "low": 24990.0 + i * 20.0, "close": 25020.0 + i * 20.0, "volume": 1000}
            for i, b in enumerate(bars)
        ]
        vix_bars = [{"ts": 1, "time": today_str, "date": today_str, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_bars[-1]["close"], "candles": spot_bars}
            ),
        ), mock.patch.object(
            market_data,
            "_spot_to_option_candles",
            return_value=bars,
        ):
            bt = market_data.run_backtest(
                strategy_slug="orb_30m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=30.0,
                sl_pts=0.0,
                lots=2,
                slippage_pts=0.5,
                apply_on="CE",
            )
        self.assertEqual(len(bt["trades"]), 1)
        tr = bt["trades"][0]
        self.assertEqual(tr["entry_time"], "09:50")
        self.assertEqual(tr["entry"], 210.5)
        self.assertEqual(tr["target"], 240.5)
        self.assertEqual(tr["sl"], 198.25)
        self.assertEqual(tr["reason"], "TARGET")

        # Live auto-engine cycle passes sl_price=198.25 & target=+30 to _place_order_core and keeps SL pinned at 198.25
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "orb30.db")
            db.init_db()
            created = db.create_user("orb30@gammadesk.in", "ORB 30M User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                conn.execute("UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug = 'orb_30m'", (uid,))
                conn.commit()
                now_eval = datetime(2026, 12, 2, 9, 50, 5, tzinfo=market_data.IST)
                ce_chart = {
                    "index_symbol": "NIFTY",
                    "contract_symbol": "NIFTY 25000 CE",
                    "strike": 25000,
                    "option_type": "CE",
                    "interval": "5m",
                    "range": "1d",
                    "anchor_hhmm": "09:15",
                    "session_date": today_str,
                    "spot": 25160.0,
                    "spot_915_close": 25020.0,
                    "spot_anchor_close": 25020.0,
                    "itm1_ce": 25000,
                    "itm1_pe": 25050,
                    "vix": 14.0,
                    "indicators": inds,
                    "candles": bars,
                }
                pe_chart = {
                    **ce_chart,
                    "contract_symbol": "NIFTY 25050 PE",
                    "strike": 25050,
                    "option_type": "PE",
                    "candles": [dict(b, high=180.0, low=150.0, close=160.0, open=165.0) for b in bars],
                    "indicators": {"orb_30m_high": 180.0},
                }
                fake_snap = {"tickers": {"NIFTY": {"price": 25160.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}
                with mock.patch.object(
                    market_data,
                    "get_option_ohlc_candles",
                    side_effect=lambda idx, strike, opt, interval="5m", range_str="1d", anchor_hhmm="09:15", **kwargs: ce_chart if opt == "CE" else pe_chart,
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    live_feed.live_stream, "get_snapshot", return_value=fake_snap
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(210.0, "angelone_ws")
                ), mock.patch.object(
                    market_data, "datetime", wraps=datetime
                ) as dt_mock:
                    dt_mock.now.return_value = now_eval
                    placed = engine._run_auto_engine_cycle(conn, uid, "09:50", today_str, True)
                self.assertEqual(placed, 1)
                pos = conn.execute(
                    "SELECT entry_price, target_price, sl_price FROM positions WHERE user_id = ? AND strategy_slug = 'orb_30m'",
                    (uid,),
                ).fetchone()
                self.assertEqual(pos["entry_price"], 210.0)
                self.assertEqual(pos["target_price"], 240.0)
                self.assertEqual(pos["sl_price"], 198.25)
            finally:
                conn.close()
                db.DB_PATH = orig_db

    def test_delete_individual_strategy_and_prevent_reseed(self) -> None:
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "delete_strat_test.db")
            db.init_db()
            created = db.create_user("delstrat@gammadesk.in", "Delete User", "Secret123!")
            token = created["token"]
            uid = created["user"]["id"]

            server = engine.ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

                # 1. Import a custom strategy, then delete it via HTTP DELETE

                req_imp = urllib.request.Request(
                    f"{base}/api/strategies/import",
                    data=json.dumps(
                        {
                            "filename": "temp_del_strat.py",
                            "name": "Temp Del Strat",
                            "code_text": "def evaluate_signal(c, i, p):\n    return None\n",
                        }
                    ).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req_imp) as resp:
                    self.assertEqual(resp.status, 201)

                req_del_custom = urllib.request.Request(
                    f"{base}/api/strategies/temp_del_strat",
                    headers=headers,
                    method="DELETE",
                )
                with urllib.request.urlopen(req_del_custom) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body["ok"])

                # 2. Delete a built-in strategy and verify init_db() does NOT resurrect it
                req_del_builtin = urllib.request.Request(
                    f"{base}/api/strategies/orb_breakout",
                    headers=headers,
                    method="DELETE",
                )
                with urllib.request.urlopen(req_del_builtin) as resp:
                    self.assertEqual(resp.status, 200)

                db.init_db()
                conn = db.get_conn()
                try:
                    slugs = {
                        r["slug"]
                        for r in conn.execute("SELECT slug FROM strategies WHERE user_id = ?", (uid,)).fetchall()
                    }
                    self.assertNotIn("temp_del_strat", slugs)
                    self.assertNotIn("orb_breakout", slugs)

                    # 3. Block deleting a strategy with an OPEN position
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type,
                         qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
                        VALUES (?, 'orb_30m', 'paper', 'PAPER', 'NIFTY 25000 CE', 'NIFTY', 25000, 'CE',
                                130, 200.0, 230.0, 190.0, 205.0, '09:50:00', 'OPEN', '2026-12-02', '2026-12-02T09:50:00')
                        """,
                        (uid,),
                    )
                    conn.commit()
                finally:
                    conn.close()

                req_del_open = urllib.request.Request(
                    f"{base}/api/strategies/orb_30m",
                    headers=headers,
                    method="DELETE",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_del_open)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                db.DB_PATH = orig_db

    def test_angelone_rate_limit_preserves_real_candles_and_blocks_bs_fallback(self) -> None:
        from datetime import datetime
        from unittest import mock

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "ao_rl.db")
            db.init_db()
            created = db.create_user("rl@gammadesk.in", "RL User", "Secret123!")
            uid = created["user"]["id"]
            today_str = db.now_ist().strftime("%Y-%m-%d")

            tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "rl_master.json"))
            tmp_master.load_from_rows(
                [
                    {
                        "token": "61001",
                        "symbol": "NIFTY08DEC2625800PE",
                        "name": "NIFTY",
                        "expiry": "08DEC2026",
                        "strike": "2580000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    }
                ]
            )
            conn = db.get_conn()
            try:
                conn.execute(
                    "UPDATE broker_connections SET status = 'CONNECTED', api_key = 'k1', client_id = 'C1', access_token = 'jwt1' WHERE user_id = ? AND broker_code = 'angelone'",
                    (uid,),
                )
                conn.commit()
                market_data._CACHE.clear()
                market_data._CACHE_BUCKETS.clear()
                market_data._LAST_GOOD_AO_CANDLES.clear()
                market_data._LAST_GOOD_OPT_SESSIONS.clear()
                market_data._AO_FAIL_COOLDOWN.clear()

                calls = {"opt": 0}

                def fake_candle_data(self_client, exchange, symboltoken, interval, fromdate, todate):
                    if exchange == "NFO":
                        calls["opt"] += 1
                        if calls["opt"] >= 2:
                            raise RuntimeError("Access denied because of exceeding access rate")
                        return {
                            "candles": [
                                [f"{today_str}T09:15:00+05:30", 212.0, 212.75, 145.0, 161.0, 50000],
                                [f"{today_str}T09:20:00+05:30", 161.0, 185.0, 160.0, 183.0, 42000],
                                [f"{today_str}T09:25:00+05:30", 183.0, 184.0, 160.0, 162.0, 38000],
                                [f"{today_str}T09:30:00+05:30", 162.0, 172.0, 161.0, 170.0, 30000],
                                [f"{today_str}T09:35:00+05:30", 170.0, 193.0, 169.0, 191.6, 35000],
                            ],
                            "latency_ms": 15,
                        }
                    return {
                        "candles": [
                            [f"{today_str}T09:15:00+05:30", 25750.0, 25810.0, 25740.0, 25790.0, 1000],
                            [f"{today_str}T09:35:00+05:30", 25790.0, 25795.0, 25760.0, 25765.0, 1200],
                        ],
                        "latency_ms": 12,
                    }

                fake_snap = {
                    "market_open": True,
                    "tickers": {
                        "NIFTY": {"price": 25765.0, "prev_close": 25800.0, "change": -35.0, "change_pct": -0.1},
                        "SENSEX": {"price": 84000.0, "prev_close": 84100.0, "change": -100.0, "change_pct": -0.1},
                        "INDIAVIX": {"price": 14.0, "prev_close": 14.0, "change": 0.0, "change_pct": 0.0},
                    },
                }

                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    brokers.AngelOneClient, "get_candle_data", fake_candle_data
                ), mock.patch.object(
                    market_data, "_fetch_angelone_market_snapshot", return_value=fake_snap
                ), mock.patch.object(
                    market_data, "fetch_yahoo_chart", side_effect=AssertionError("Yahoo fallback should not run")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ):
                    ch1 = market_data.get_option_ohlc_candles("NIFTY", 25800, "PE", interval="5m", range_str="1d")
                    self.assertEqual(ch1["data_source"], "angelone_option_candles")
                    self.assertFalse(ch1["broker_opt_unavailable"])

                    # Force cache expiry -> 2nd Angel One call throws rate limit -> MUST keep last-good real option candles, NOT drop to BS!
                    market_data._CACHE.clear()
                    ch2 = market_data.get_option_ohlc_candles("NIFTY", 25800, "PE", interval="5m", range_str="1d")
                    self.assertEqual(ch2["data_source"], "angelone_option_candles")
                    self.assertTrue(ch2["stale_fallback"])
                    self.assertEqual(ch2["candles"][-1]["close"], 191.6)

                # When NO prior real option candles exist & broker option fetch fails, live scan MUST skip & Renko MTM MUST NOT exit on BS!
                market_data._CACHE.clear()
                market_data._LAST_GOOD_AO_CANDLES.clear()
                market_data._LAST_GOOD_OPT_SESSIONS.clear()
                bs_spot_only = {
                    "market_open": True,
                    "session_date": today_str,
                    "data_source": "angelone_spot_bs",
                    "broker_opt_unavailable": True,
                    "stale_fallback": False,
                    "spot": 25765.0,
                    "spot_915_close": 25790.0,
                    "spot_anchor_close": 25790.0,
                    "itm1_ce": 25750,
                    "itm1_pe": 25800,
                    "vix": 14.0,
                    "strike": 25800,
                    "contract_symbol": "NIFTY 25800 PE",
                    "indicators": {"pdh": 220.0, "pdl": 150.0, "orb_915_high": 175.0, "orb_930_high": None},
                    "candles": [
                        {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 170.0, "high": 175.0, "low": 165.0, "close": 168.0, "volume": 100},
                        {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": today_str, "open": 168.0, "high": 182.0, "low": 167.0, "close": 180.0, "volume": 100},
                        {"ts": 3, "time": "09:40", "hhmm": "09:40", "date": today_str, "open": 180.0, "high": 180.0, "low": 140.0, "close": 142.0, "volume": 100},
                    ],
                }
                with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=bs_spot_only), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ):
                    scan_blocked = market_data.scan_live_option_signals(
                        "orb_breakout",
                        "NIFTY",
                        apply_on="PE",
                        timeframe="5m",
                        now_dt=datetime.strptime(f"{today_str} 09:25:10", "%Y-%m-%d %H:%M:%S").replace(tzinfo=market_data.IST),
                    )
                    self.assertFalse(scan_blocked["triggered"])

                # Seed open Renko position @ 212.0 while live LTP is 208.0 and verify BS fallback does NOT close it as SL
                ts_now = db.now_ist_iso()
                conn.execute(
                    """
                    INSERT INTO positions
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
                    VALUES (?, 'renko_2_10_block_size', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 130, 212.0, 0.0, 0.0, 208.0, '09:35', 'OPEN', ?, ?)
                    """,
                    (uid, today_str, ts_now),
                )
                conn.commit()
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(208.0, "angelone_ws")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    market_data, "get_option_ohlc_candles", return_value=bs_spot_only
                ), mock.patch.object(
                    db, "now_ist", return_value=datetime.strptime(f"{today_str} 09:42:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=market_data.IST)
                ):
                    engine._mark_to_market_paper_positions(conn, uid)
                pos_still_open = conn.execute("SELECT status, ltp FROM positions WHERE user_id = ? AND strategy_slug = 'renko_2_10_block_size'", (uid,)).fetchone()
                self.assertEqual(pos_still_open["status"], "OPEN")
                self.assertEqual(pos_still_open["ltp"], 208.0)
            finally:
                conn.close()
                db.DB_PATH = orig_db
                market_data._CACHE.clear()
                market_data._LAST_GOOD_AO_CANDLES.clear()
                market_data._LAST_GOOD_OPT_SESSIONS.clear()

    def test_strict_orb_915_high_no_same_candle_reentry_and_closed_renko_mtm(self) -> None:
        from datetime import datetime
        from unittest import mock

        # 1. Missing 09:15 bar in timestamped bars must yield orb_915_high=None (no fallback to 09:20)
        bars_missing_915 = [
            {"ts": 1, "time": "09:20", "hhmm": "09:20", "date": "2026-12-03", "open": 161.0, "high": 185.0, "low": 160.0, "close": 183.0, "volume": 1000},
            {"ts": 2, "time": "09:25", "hhmm": "09:25", "date": "2026-12-03", "open": 183.0, "high": 195.0, "low": 180.0, "close": 190.0, "volume": 1000},
            {"ts": 3, "time": "09:30", "hhmm": "09:30", "date": "2026-12-03", "open": 190.0, "high": 198.0, "low": 188.0, "close": 194.0, "volume": 1000},
        ]
        inds_missing = market_data.compute_option_indicators(bars_missing_915, None)
        self.assertIsNone(inds_missing["orb_915_high"])
        self.assertIsNone(market_data.evaluate_option_strategy("orb_breakout", bars_missing_915, 2, inds_missing))

        # 2. Same-candle cooldown prevents instant re-entry at 09:26 (5m) and 09:46 (15m) after SL
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "cooldown.db")
            db.init_db()
            created = db.create_user("cd@gammadesk.in", "CD User", "Secret123!")
            uid = created["user"]["id"]
            today_str = db.now_ist().strftime("%Y-%m-%d")
            conn = db.get_conn()
            try:
                ts_now = db.now_ist_iso()
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                conn.execute("UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug IN ('orb_breakout', 'orm_breakout_15m')", (uid,))
                conn.execute(
                    """
                    INSERT INTO positions
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, exit_price, exit_time, exit_reason, realized_pnl, status, session_date, created_at)
                    VALUES
                    (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 130, 183.15, 203.15, 173.15, 173.15, '09:25', 173.15, '09:26', 'SL', -1390.0, 'CLOSED', ?, ?),
                    (?, 'orm_breakout_15m', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 130, 213.55, 233.55, 203.55, 203.55, '09:45', 203.55, '09:46', 'SL', -1397.0, 'CLOSED', ?, ?)
                    """,
                    (uid, today_str, ts_now, uid, today_str, ts_now),
                )
                conn.commit()

                fake_scan = {
                    "triggered": True,
                    "chosen": {"strike": 25800, "option_type": "PE", "contract_symbol": "NIFTY 25800 PE", "ltp": 205.0, "reason": "Breakout"},
                }
                fake_snap = {"tickers": {"NIFTY": {"price": 25760.0}, "SENSEX": {"price": 84000.0}, "INDIAVIX": {"price": 14.0}}}
                with mock.patch.object(market_data, "scan_live_option_signals", return_value=fake_scan), mock.patch.object(
                    live_feed.live_stream, "get_snapshot", return_value=fake_snap
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(205.0, "live_bs_tick")
                ):
                    conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ? AND slug = 'orm_breakout_15m'", (uid,))
                    self.assertEqual(engine._run_auto_engine_cycle(conn, uid, "09:26", today_str, True), 0)
                    self.assertEqual(engine._run_auto_engine_cycle(conn, uid, "09:29", today_str, True), 0)
                    self.assertEqual(engine._run_auto_engine_cycle(conn, uid, "09:30", today_str, True), 1)

                    conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ? AND slug = 'orb_breakout'", (uid,))
                    conn.execute("UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug = 'orm_breakout_15m'", (uid,))
                    self.assertEqual(engine._run_auto_engine_cycle(conn, uid, "09:46", today_str, True), 0)
                    self.assertEqual(engine._run_auto_engine_cycle(conn, uid, "09:59", today_str, True), 0)
                    self.assertEqual(engine._run_auto_engine_cycle(conn, uid, "10:00", today_str, True), 1)

                # 3. Forming unclosed candle dip must NOT trigger Renko exit during market hours until candle closes
                conn.execute(
                    """
                    INSERT INTO positions
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
                    VALUES (?, 'renko_2_10_block_size', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 130, 212.0, 0.0, 0.0, 208.0, '09:43', 'OPEN', ?, ?)
                    """,
                    (uid, today_str, ts_now),
                )
                conn.commit()
                bars_forming = [
                    {"ts": int(datetime.strptime(f"{today_str} 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 190.0, "high": 205.0, "low": 188.0, "close": 201.0, "volume": 100},
                    {"ts": int(datetime.strptime(f"{today_str} 09:35", "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST).timestamp()), "time": "09:35", "hhmm": "09:35", "date": today_str, "open": 201.0, "high": 212.0, "low": 200.0, "close": 211.0, "volume": 100},
                    {"ts": int(datetime.strptime(f"{today_str} 09:40", "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST).timestamp()), "time": "09:40", "hhmm": "09:40", "date": today_str, "open": 211.0, "high": 225.0, "low": 210.0, "close": 222.0, "volume": 100},
                    # Unclosed 09:45 forming bar dipping to 199 (brick reversal <=200, unrealized -₹1,690 inside -₹2,600 cap) -> MUST wait until 09:50 close!
                    {"ts": int(datetime.strptime(f"{today_str} 09:45", "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST).timestamp()), "time": "09:45", "hhmm": "09:45", "date": today_str, "open": 222.0, "high": 222.0, "low": 198.0, "close": 199.0, "volume": 100},
                ]
                with mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(199.0, "angelone_ws")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    market_data, "get_option_ohlc_candles", return_value={"session_date": today_str, "data_source": "angelone_option_candles", "candles": bars_forming}
                ), mock.patch.object(
                    db, "now_ist", return_value=datetime.strptime(f"{today_str} 09:46:30", "%Y-%m-%d %H:%M:%S").replace(tzinfo=market_data.IST)
                ):
                    engine._mark_to_market_paper_positions(conn, uid)
                r_open = conn.execute("SELECT status FROM positions WHERE user_id = ? AND strategy_slug = 'renko_2_10_block_size' ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
                self.assertEqual(r_open["status"], "OPEN")

                # Once 09:45 bar closes (09:50:05 IST) with red brick -> exits cleanly as SL
                with mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(199.0, "angelone_ws")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    market_data, "get_option_ohlc_candles", return_value={"session_date": today_str, "data_source": "angelone_option_candles", "candles": bars_forming}
                ), mock.patch.object(
                    db, "now_ist", return_value=datetime.strptime(f"{today_str} 09:50:05", "%Y-%m-%d %H:%M:%S").replace(tzinfo=market_data.IST)
                ):
                    engine._mark_to_market_paper_positions(conn, uid)
                r_closed = conn.execute("SELECT status, exit_reason FROM positions WHERE user_id = ? AND strategy_slug = 'renko_2_10_block_size' ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
                self.assertEqual(r_closed["status"], "CLOSED")
                self.assertEqual(r_closed["exit_reason"], "SL")
            finally:
                conn.close()
                db.DB_PATH = orig_db

    def test_live_priority_ahead_of_paper_and_auto_chase_pending_buy(self) -> None:
        from unittest import mock

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "live_prio.db")
            db.init_db()
            created = db.create_user("prio@gammadesk.in", "Fast Live User", "Secret123!")
            uid = created["user"]["id"]
            today_str = db.now_ist().strftime("%Y-%m-%d")

            tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "prio_master.json"))
            tmp_master.load_from_rows(
                [
                    {
                        "token": "52201",
                        "symbol": "NIFTY08DEC2625700CE",
                        "name": "NIFTY",
                        "expiry": "08DEC2026",
                        "strike": "2570000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    }
                ]
            )

            conn = db.get_conn()
            try:
                ts_now = db.now_ist_iso()
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', api_key = 'k1', client_id = 'C1', access_token = 'jwt1', last_verified_at = ?
                    WHERE user_id = ? AND broker_code = 'angelone'
                    """,
                    (ts_now, uid),
                )
                # Put ALL low-id strategies in PAPER and only a higher-id strategy (orb_30m) in LIVE
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                conn.execute(
                    "UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug IN ('orb_breakout', 'orm_breakout_15m', 'renko_2_10_block_size')",
                    (uid,),
                )
                conn.execute(
                    "UPDATE strategies SET mode = 'LIVE' WHERE user_id = ? AND slug = 'orb_30m'",
                    (uid,),
                )
                conn.commit()

                eval_order: list[str] = []
                placed_orders: list[dict] = []
                modified_orders: list[dict] = []

                def fake_scan(slug, **kwargs):
                    eval_order.append(slug)
                    return {
                        "triggered": True,
                        "chosen": {
                            "option_type": "CE",
                            "strike": 25700,
                            "contract_symbol": "NIFTY 25700 CE",
                            "reason": f"{slug} breakout",
                            "strength": 10.0,
                            "ltp": 200.0,
                            "sl_price": 185.0,
                        },
                    }

                def fake_place(self_c, exchange, tradingsymbol, symboltoken, side, qty, order_type, price=0.0, product_type="INTRADAY"):
                    placed_orders.append({"price": price, "order_type": order_type, "qty": qty})
                    return {"order_id": "AOLIVE1", "latency_ms": 9}

                def fake_modify(self_c, order_id, exchange, tradingsymbol, symboltoken, qty, order_type, price=0.0, product_type="INTRADAY", variety="NORMAL"):
                    modified_orders.append({"order_id": order_id, "price": price, "order_type": order_type})
                    return {"order_id": order_id, "latency_ms": 8}

                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_snapshot", return_value={"tickers": {"NIFTY": {"price": 25750.0}, "INDIAVIX": {"price": 14.0}}}
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(200.0, "angelone_ws")
                ), mock.patch.object(
                    market_data, "scan_live_option_signals", side_effect=fake_scan
                ), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    placed = engine._run_auto_engine_cycle(conn, uid, "09:50", today_str, True)

                self.assertEqual(placed, 4)
                # LIVE strategy MUST be evaluated FIRST ahead of all PAPER strategies regardless of DB id order
                self.assertEqual(eval_order[0], "orb_30m")
                # LIVE buffer for 200.0 is max(2.0, 200*0.015)=3.0 -> 203.00 broker limit
                self.assertEqual(placed_orders[0]["price"], 203.00)
                # Marketable fill_price starts centered at live_opt (200.0) so TGT=230.0 (not 233.0)
                live_pos = conn.execute(
                    "SELECT entry_price, target_price, sl_price FROM positions WHERE user_id = ? AND strategy_slug = 'orb_30m' AND mode = 'LIVE'",
                    (uid,),
                ).fetchone()
                self.assertEqual(live_pos["entry_price"], 200.0)
                self.assertEqual(live_pos["target_price"], 230.0)
                self.assertEqual(live_pos["sl_price"], 185.0)
                self.assertGreater(engine._LIVE_FAST_RECONCILE_UNTIL.get(uid, 0.0), 0.0)

                # Simulate broker returning OPEN/pending for AOLIVE1 -> _reconcile_live_orders auto-chases via modify_order
                engine._AUTO_CHASED_ORDERS.pop("AOLIVE1", None)
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(204.20, "angelone_ws")
                ), mock.patch.object(
                    brokers.AngelOneClient, "get_orders", return_value=[{"orderid": "AOLIVE1", "status": "open", "averageprice": "0"}]
                ), mock.patch.object(
                    brokers.AngelOneClient, "modify_order", fake_modify
                ):
                    engine._reconcile_live_orders(conn, uid)

                self.assertEqual(len(modified_orders), 1)
                self.assertEqual(modified_orders[0]["order_id"], "AOLIVE1")
                # 204.20 + _live_aggressive_buffer(204.20)=3.06 -> 207.26 -> 207.25
                self.assertEqual(modified_orders[0]["price"], 207.25)
            finally:
                conn.close()
                db.DB_PATH = orig_db

    def test_broker_keepalive_pool_reuses_socket(self) -> None:
        import http.client
        from unittest import mock

        brokers._TLS_POOL.conns = {}
        created_conns = []

        class FakeSock:
            def setsockopt(self, *args):
                pass

        class FakeResp:
            status = 200

            def read(self):
                return b'{"status": true, "ok": 1}'

            def getheader(self, name, default=None):
                return "keep-alive" if name.lower() == "connection" else default

        class FakeHTTPSConn:
            def __init__(self, host, port, timeout=10, context=None):
                self.host = host
                self.port = port
                self.sock = FakeSock()
                self.requests = 0
                created_conns.append(self)

            def connect(self):
                pass

            def request(self, method, path_q, body=None, headers=None):
                self.requests += 1

            def getresponse(self):
                return FakeResp()

            def close(self):
                self.sock = None

        with mock.patch.object(http.client, "HTTPSConnection", FakeHTTPSConn), mock.patch.object(
            brokers.select, "select", return_value=([], [], [])
        ):
            st1, d1, _ = brokers._http_json("https://apiconnect.angelone.in/rest/one", method="POST", body={"a": 1})
            st2, d2, _ = brokers._http_json("https://apiconnect.angelone.in/rest/two", method="POST", body={"b": 2})

        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        self.assertEqual(d1["ok"], 1)
        self.assertEqual(d2["ok"], 1)
        # Reused the exact same HTTPSConnection without a 2nd TLS handshake!
        self.assertEqual(len(created_conns), 1)
        self.assertEqual(created_conns[0].requests, 2)

    def test_itm1_2_3_strike_selection_and_backtest_and_sensex_strategies(self) -> None:
        from unittest import mock

        # 1. Verify strike_mode parsing & ITM1/2/3 strike calculations on NIFTY (50) and SENSEX (100), including exact step boundaries
        self.assertEqual(market_data.parse_strike_mode("ITM1_915", "orb_breakout"), (1, "09:15"))
        self.assertEqual(market_data.parse_strike_mode("ITM2_915", "orb_breakout"), (2, "09:15"))
        self.assertEqual(market_data.parse_strike_mode("ITM3", "nifty_breakout_bot"), (3, "09:30"))
        self.assertEqual(market_data.format_strike_mode(2, "09:30"), "ITM2_930")

        self.assertEqual(market_data.select_itm_strikes(24356.15, "NIFTY", 1), {"CE": 24350, "PE": 24400})
        self.assertEqual(market_data.select_itm_strikes(24356.15, "NIFTY", 2), {"CE": 24300, "PE": 24450})
        self.assertEqual(market_data.select_itm_strikes(24356.15, "NIFTY", 3), {"CE": 24250, "PE": 24500})
        self.assertEqual(market_data.select_itm_strikes(24350.0, "NIFTY", 2), {"CE": 24250, "PE": 24450})

        self.assertEqual(market_data.select_itm_strikes(80140.0, "SENSEX", 1), {"CE": 80100, "PE": 80200})
        self.assertEqual(market_data.select_itm_strikes(80140.0, "SENSEX", 2), {"CE": 80000, "PE": 80300})
        self.assertEqual(market_data.select_itm_strikes(80140.0, "SENSEX", 3), {"CE": 79900, "PE": 80400})

        # 2. Verify ITM2/ITM3 persistence via DB / scan_live_option_signals / run_backtest
        with tempfile.TemporaryDirectory() as tmp:
            orig_db = db.DB_PATH
            db.DB_PATH = os.path.join(tmp, "itm.db")
            try:
                db.init_db()
                created = db.create_user("itm@gammadesk.in", "ITM User", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    # Update strike_mode directly as PATCH /api/strategies/<slug> does
                    new_depth, new_anchor = market_data.parse_strike_mode("ITM3", "nifty_breakout_bot")
                    norm_mode = market_data.format_strike_mode(new_depth, new_anchor)
                    self.assertEqual(norm_mode, "ITM3_930")
                    conn.execute(
                        "UPDATE strategies SET strike_mode = ? WHERE user_id = ? AND slug = ?",
                        (norm_mode, uid, "nifty_breakout_bot"),
                    )
                    conn.commit()
                    st_row = conn.execute(
                        "SELECT strike_mode FROM strategies WHERE user_id = ? AND slug = ?",
                        (uid, "nifty_breakout_bot"),
                    ).fetchone()
                    self.assertEqual(st_row["strike_mode"], "ITM3_930")
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

        # 3. Verify run_backtest selects ITM2 / ITM3 contract symbols on SENSEX_Renko_5_10-Block Size (5 green -> 6th entry)
        sess_date = "2026-11-27"
        prev_date = "2026-11-26"
        spot_sensex_rally = [
            {"ts": 100, "time": f"{sess_date} 09:15", "date": sess_date, "open": 80140.0, "high": 80150.0, "low": 80135.0, "close": 80140.0, "volume": 100},
            {"ts": 101, "time": f"{sess_date} 09:20", "date": sess_date, "open": 80140.0, "high": 80165.0, "low": 80138.0, "close": 80162.0, "volume": 100},
            {"ts": 102, "time": f"{sess_date} 09:25", "date": sess_date, "open": 80162.0, "high": 80190.0, "low": 80160.0, "close": 80185.0, "volume": 100},
            {"ts": 103, "time": f"{sess_date} 09:30", "date": sess_date, "open": 80185.0, "high": 80212.0, "low": 80182.0, "close": 80208.0, "volume": 100},
            {"ts": 104, "time": f"{sess_date} 09:35", "date": sess_date, "open": 80208.0, "high": 80235.0, "low": 80205.0, "close": 80232.0, "volume": 100},
            {"ts": 105, "time": f"{sess_date} 09:40", "date": sess_date, "open": 80232.0, "high": 80260.0, "low": 80230.0, "close": 80258.0, "volume": 100},
            {"ts": 106, "time": f"{sess_date} 09:45", "date": sess_date, "open": 80258.0, "high": 80325.0, "low": 80255.0, "close": 80320.0, "volume": 200},
            {"ts": 107, "time": f"{sess_date} 09:50", "date": sess_date, "open": 80320.0, "high": 80400.0, "low": 80318.0, "close": 80395.0, "volume": 200},
            {"ts": 108, "time": f"{sess_date} 09:55", "date": sess_date, "open": 80395.0, "high": 80395.0, "low": 80350.0, "close": 80352.0, "volume": 200},
        ]
        vix_bars = [{"ts": 1, "time": sess_date, "date": sess_date, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]

        # Unit test: SENSEX_Renko_5_10-Block Size MUST wait until 6th continuous green 10-pt block (reject 3rd/4th/5th)
        opt_6_blocks = [
            {"ts": 1, "time": "09:15", "hhmm": "09:15", "date": sess_date, "open": 200.0, "high": 204.0, "low": 198.0, "close": 201.0, "volume": 100},
            {"ts": 2, "time": "09:20", "hhmm": "09:20", "date": sess_date, "open": 201.0, "high": 212.0, "low": 201.0, "close": 211.0, "volume": 100},
            {"ts": 3, "time": "09:25", "hhmm": "09:25", "date": sess_date, "open": 211.0, "high": 223.0, "low": 210.0, "close": 221.0, "volume": 100},
            {"ts": 4, "time": "09:30", "hhmm": "09:30", "date": sess_date, "open": 221.0, "high": 233.0, "low": 220.0, "close": 231.0, "volume": 100},
            {"ts": 5, "time": "09:35", "hhmm": "09:35", "date": sess_date, "open": 231.0, "high": 243.0, "low": 230.0, "close": 241.0, "volume": 100},
            {"ts": 6, "time": "09:40", "hhmm": "09:40", "date": sess_date, "open": 241.0, "high": 253.0, "low": 240.0, "close": 251.0, "volume": 100},
            {"ts": 7, "time": "09:45", "hhmm": "09:45", "date": sess_date, "open": 251.0, "high": 265.0, "low": 250.0, "close": 262.0, "volume": 100},
        ]
        inds_s5 = market_data.compute_option_indicators(opt_6_blocks, None)
        self.assertIsNone(market_data.evaluate_option_strategy("sensex_renko_5_10_block_size", opt_6_blocks, 3, inds_s5))
        self.assertIsNone(market_data.evaluate_option_strategy("sensex_renko_5_10_block_size", opt_6_blocks, 4, inds_s5))
        self.assertIsNone(market_data.evaluate_option_strategy("sensex_renko_5_10_block_size", opt_6_blocks, 5, inds_s5))
        sig_s5 = market_data.evaluate_option_strategy("sensex_renko_5_10_block_size", opt_6_blocks, 6, inds_s5)
        self.assertIsNotNone(sig_s5)
        self.assertEqual(sig_s5["side"], "BUY")
        self.assertIn("5 continuous 10pt Green Renko blocks -> 6th green block entry", sig_s5["reason"])

        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_sensex_rally[-1]["close"], "candles": spot_sensex_rally}
            ),
        ):
            bt_s5_itm2 = market_data.run_backtest(
                strategy_slug="sensex_renko_5_10_block_size",
                index_symbol="SENSEX",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
                strike_mode="ITM2_915",
            )
            bt_s5_itm3 = market_data.run_backtest(
                strategy_slug="sensex_renko_5_10_block_size",
                index_symbol="SENSEX",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
                strike_mode="ITM3_915",
            )
        self.assertEqual(len(bt_s5_itm2["trades"]), 1)
        self.assertEqual(bt_s5_itm2["trades"][0]["contract"], "SENSEX 80000 CE")
        self.assertEqual(bt_s5_itm2["trades"][0]["qty"], 40)
        self.assertEqual(bt_s5_itm2["trades"][0]["reason"], "TARGET")
        self.assertEqual(len(bt_s5_itm3["trades"]), 1)
        self.assertEqual(bt_s5_itm3["trades"][0]["contract"], "SENSEX 79900 CE")
        self.assertEqual(bt_s5_itm3["trades"][0]["qty"], 40)

        # 4. Unit test: SENSEX_PDC_Renko_ATR_5M requires Prev Day Red + 1st green ATR(14) brick -> buys 2nd green brick (with 2x Traditional reversal)
        prev_red_bars = [
            {"ts": 10, "time": f"{prev_date} 09:15", "hhmm": "09:15", "date": prev_date, "open": 250.0, "high": 255.0, "low": 220.0, "close": 222.0, "volume": 100},
            {"ts": 11, "time": f"{prev_date} 15:25", "hhmm": "15:25", "date": prev_date, "open": 222.0, "high": 225.0, "low": 188.0, "close": 190.0, "volume": 100},
        ]
        prev_green_bars = [
            {"ts": 10, "time": f"{prev_date} 09:15", "hhmm": "09:15", "date": prev_date, "open": 200.0, "high": 220.0, "low": 198.0, "close": 218.0, "volume": 100},
            {"ts": 11, "time": f"{prev_date} 15:25", "hhmm": "15:25", "date": prev_date, "open": 218.0, "high": 252.0, "low": 215.0, "close": 250.0, "volume": 100},
        ]
        today_atr_bars = [
            {"ts": 20, "time": "09:15", "hhmm": "09:15", "date": sess_date, "open": 200.0, "high": 215.0, "low": 198.0, "close": 212.0, "volume": 100},
            {"ts": 21, "time": "09:20", "hhmm": "09:20", "date": sess_date, "open": 212.0, "high": 295.0, "low": 210.0, "close": 290.0, "volume": 100},
            {"ts": 22, "time": "09:25", "hhmm": "09:25", "date": sess_date, "open": 290.0, "high": 335.0, "low": 288.0, "close": 330.0, "volume": 100},
        ]
        inds_spdc_red = market_data.compute_option_indicators(today_atr_bars, prev_red_bars)
        self.assertTrue(inds_spdc_red["prev_day_red"])
        self.assertIsNone(market_data.evaluate_option_strategy("sensex_pdc_renko_atr_5m", today_atr_bars, 1, inds_spdc_red))
        sig_spdc = market_data.evaluate_option_strategy("sensex_pdc_renko_atr_5m", today_atr_bars, 2, inds_spdc_red)
        self.assertIsNotNone(sig_spdc)
        self.assertEqual(sig_spdc["side"], "BUY")
        self.assertIn("PDC Red + 1st ATR14", sig_spdc["reason"])

        inds_spdc_green = market_data.compute_option_indicators(today_atr_bars, prev_green_bars)
        self.assertFalse(inds_spdc_green["prev_day_red"])
        self.assertIsNone(market_data.evaluate_option_strategy("sensex_pdc_renko_atr_5m", today_atr_bars, 2, inds_spdc_green))

    def test_renko_rejects_unclosed_0916_spike_and_enforces_prev_day_continuity(self) -> None:
        from datetime import datetime
        from unittest import mock

        today_str = "2026-12-04"
        prev_str = "2026-12-03"
        # Replicate Dhan 03 Dec -> 04 Dec NIFTY 25600 PE scenario:
        # Yesterday closed RED around 130 (bricks falling 190 -> 130, brick_low=130, brick_high=140, trend=-1).
        prev_red = [
            {"ts": int(datetime(2026, 12, 3, 14, 45, tzinfo=market_data.IST).timestamp()), "time": f"{prev_str} 14:45", "hhmm": "14:45", "date": prev_str, "open": 195.0, "high": 195.0, "low": 158.0, "close": 160.0, "volume": 500},
            {"ts": int(datetime(2026, 12, 3, 15, 20, tzinfo=market_data.IST).timestamp()), "time": f"{prev_str} 15:20", "hhmm": "15:20", "date": prev_str, "open": 160.0, "high": 160.0, "low": 128.0, "close": 130.0, "volume": 700},
        ]
        # 1) At 09:16 today, bar 0 (09:15) is UNCLOSED and spikes from 130 -> 165 -> ALL 6 Renko strategies MUST ignore it!
        unclosed_0915 = [
            {"ts": int(datetime(2026, 12, 4, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 130.0, "high": 166.0, "low": 129.0, "close": 162.0, "volume": 800},
        ]
        chart_0916 = {
            "index_symbol": "NIFTY",
            "contract_symbol": "NIFTY 25600 PE",
            "strike": 25600,
            "option_type": "PE",
            "interval": "5m",
            "range": "1d",
            "anchor_hhmm": "09:15",
            "session_date": today_str,
            "sessions_count": 2,
            "spot": 25630.0,
            "spot_915_close": 25630.0,
            "spot_anchor_close": 25630.0,
            "itm1_ce": 25550,
            "itm1_pe": 25600,
            "vix": 14.0,
            "indicators": {"pdh": 210.0, "pdl": 125.0, "atr14": 10.0, "renko_atr_brick_size": 10.0, "prev_day_red": True},
            "candles": unclosed_0915,
            "prev_candles": prev_red,
        }
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=chart_0916):
            for slug, tf in (
                ("renko_2_10_block_size", "5m"),
                ("renko_3_10_block_size", "5m"),
                ("renko_atr_5m", "5m"),
                ("renko_2_blocks_15m", "15m"),
                ("renko_3_blocks_15m", "15m"),
                ("sensex_renko_5_10_block_size", "5m"),
            ):
                res_0916 = market_data.scan_live_option_signals(
                    slug, "NIFTY", apply_on="PE", timeframe=tf,
                    params={"allow_active_streak": True},
                    now_dt=datetime(2026, 12, 4, 9, 16, 10, tzinfo=market_data.IST),
                )
                self.assertFalse(res_0916["triggered"], f"{slug} falsely fired at 09:16 before candle closed")

        # 2) At 09:20:05 after 09:15 closed at 158 (while 09:20 forming bar spiked to 172 at 09:21):
        # Carrying forward yesterday's RED trend (brick_low=130, brick_high=140), 158 forms only 1 green brick (140->150) —
        # NOT 2/3/4 green bricks! So at 09:21:10 neither 09:20 unclosed spike nor yesterday-reset false bricks can trigger!
        closed_0915_plus_unclosed_0920 = [
            {"ts": int(datetime(2026, 12, 4, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 130.0, "high": 160.0, "low": 129.0, "close": 158.0, "volume": 800},
            {"ts": int(datetime(2026, 12, 4, 9, 20, tzinfo=market_data.IST).timestamp()), "time": "09:20", "hhmm": "09:20", "date": today_str, "open": 158.0, "high": 175.0, "low": 157.0, "close": 172.0, "volume": 900},
        ]
        chart_0921 = dict(chart_0916, candles=closed_0915_plus_unclosed_0920)
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=chart_0921):
            for slug in ("renko_2_10_block_size", "renko_3_10_block_size", "renko_atr_5m", "sensex_renko_5_10_block_size"):
                res_0921 = market_data.scan_live_option_signals(
                    slug, "NIFTY", apply_on="PE", timeframe="5m",
                    params={"allow_active_streak": True},
                    now_dt=datetime(2026, 12, 4, 9, 21, 10, tzinfo=market_data.IST),
                )
                self.assertFalse(res_0921["triggered"], f"{slug} should have only 1 closed green brick after prev RED reversal")

        # 3) Stale prior-day green streak + today flat bar must NOT trigger without a new green brick today
        prev_green = [
            {"ts": int(datetime(2026, 12, 3, 15, 10, tzinfo=market_data.IST).timestamp()), "time": f"{prev_str} 15:10", "hhmm": "15:10", "date": prev_str, "open": 100.0, "high": 145.0, "low": 100.0, "close": 142.0, "volume": 500},
        ]
        flat_today = [
            {"ts": int(datetime(2026, 12, 4, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": today_str, "open": 142.0, "high": 145.0, "low": 139.0, "close": 143.0, "volume": 400},
        ]
        inds_stale = market_data.compute_option_indicators(flat_today, prev_green)
        self.assertIsNone(market_data.evaluate_option_strategy("renko_2_10_block_size", flat_today, 0, inds_stale, params={"allow_active_streak": True}))


if __name__ == "__main__":
    unittest.main()
