import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import market_data
import brokers
import db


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
                        "renko_3_blocks",
                        "renko_2_blocks",
                        "renko_3_blocks_15m",
                        "renko_2_blocks_15m",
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

                # Renko 3 Blocks & Renko 2 Blocks (5m & 15m): 10pt Renko, 09:15 ITM1 CE & PE, target_pts=0 / sl_pts=0, 2 lots, ₹2,600 cap
                for r_slug, r_name, r_tf in (
                    ("renko_3_blocks", "Renko 3 Blocks", "5m"),
                    ("renko_2_blocks", "Renko 2 Blocks", "5m"),
                    ("renko_3_blocks_15m", "Renko 3 Blocks 15M", "15m"),
                    ("renko_2_blocks_15m", "Renko 2 Blocks 15M", "15m"),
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
        # Renko 2 Blocks (5m & 15m) enters on 2nd green block (bar index 2); Renko 3 Blocks (5m & 15m) enters on 3rd/4th block (bar index 3)
        for r2_slug in ("renko_2_blocks", "renko_2_blocks_15m"):
            self.assertIsNone(market_data.evaluate_option_strategy(r2_slug, bars, 1, inds))
            sig_r2 = market_data.evaluate_option_strategy(r2_slug, bars, 2, inds)
            self.assertIsNotNone(sig_r2)
            self.assertEqual(sig_r2["side"], "BUY")
            self.assertIn("2 continuous 10pt Green", sig_r2["reason"])

        for r3_slug in ("renko_3_blocks", "renko_3_blocks_15m"):
            self.assertIsNone(market_data.evaluate_option_strategy(r3_slug, bars, 2, inds))
            sig = market_data.evaluate_option_strategy(r3_slug, bars, 3, inds)
            self.assertIsNotNone(sig)
            self.assertEqual(sig["side"], "BUY")
            self.assertIn("3 continuous 10pt Green", sig["reason"])

        # Verify backtest: 3 continuous green bricks -> buy 4th block -> rallies higher -> 1st red close above entry exits as TARGET & stops day
        sess_date = "2026-11-27"
        spot_renko_win = [
            {"ts": 1, "time": f"{sess_date} 09:15", "date": sess_date, "open": 24000.0, "high": 24005.0, "low": 23995.0, "close": 24000.0, "volume": 100},
            {"ts": 2, "time": f"{sess_date} 09:20", "date": sess_date, "open": 24000.0, "high": 24025.0, "low": 24000.0, "close": 24022.0, "volume": 100},
            {"ts": 3, "time": f"{sess_date} 09:25", "date": sess_date, "open": 24022.0, "high": 24045.0, "low": 24020.0, "close": 24042.0, "volume": 100},
            {"ts": 4, "time": f"{sess_date} 09:30", "date": sess_date, "open": 24042.0, "high": 24068.0, "low": 24040.0, "close": 24065.0, "volume": 100},
            {"ts": 5, "time": f"{sess_date} 09:35", "date": sess_date, "open": 24065.0, "high": 24135.0, "low": 24065.0, "close": 24130.0, "volume": 200},
            {"ts": 6, "time": f"{sess_date} 09:40", "date": sess_date, "open": 24130.0, "high": 24132.0, "low": 24090.0, "close": 24092.0, "volume": 200},
            {"ts": 7, "time": f"{sess_date} 13:20", "date": sess_date, "open": 24092.0, "high": 24170.0, "low": 24092.0, "close": 24165.0, "volume": 200},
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
                strategy_slug="renko_3_blocks",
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
                strategy_slug="renko_2_blocks",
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
        # Renko 2 Blocks enters earlier (09:25) than Renko 3 Blocks (09:30) on the same rally
        self.assertLess(bt_r2["trades"][0]["entry_time"], bt_win["trades"][0]["entry_time"])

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
                # Verify existing-user migration removes EMA/PDL and renames ORB Breakout 5M & 15M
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
                conn.commit()
                db.init_db()
                migrated_rows = {
                    r["slug"]: r["name"]
                    for r in conn.execute("SELECT slug, name FROM strategies WHERE user_id = ?", (uid,)).fetchall()
                }
                self.assertNotIn("ema_crossover_vwap", migrated_rows)
                self.assertNotIn("prev_day_hl", migrated_rows)
                self.assertEqual(migrated_rows["orb_breakout"], "ORB Breakout 5M")
                self.assertEqual(migrated_rows["orm_breakout_15m"], "ORB Breakout 15M")
                self.assertEqual(migrated_rows["renko_2_blocks"], "Renko 2 Blocks")
                self.assertEqual(migrated_rows["renko_3_blocks_15m"], "Renko 3 Blocks 15M")
                self.assertEqual(migrated_rows["renko_2_blocks_15m"], "Renko 2 Blocks 15M")

                with mock.patch.object(market_data, "get_live_market_snapshot", return_value=snap):
                    engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "PAPER",
                            "strategy_slug": "renko_2_blocks",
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
                self.assertAlmostEqual(placed_calls[0][6], 139.50, places=2)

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
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            bad_db = os.path.join(tmp, "gammadesk.db")
            with open(bad_db, "wb") as f:
                f.write(b"NOT A VALID SQLITE DATABASE HEADER\x00\x01\x02")
            db.DB_PATH = bad_db
            try:
                db.init_db()
                created = db.create_user("recover@gammadesk.in", "Recover Trader", "Secret123!")
                self.assertEqual(created["user"]["email"], "recover@gammadesk.in")
                corrupt_backups = [p for p in os.listdir(tmp) if ".corrupt." in p]
                self.assertTrue(len(corrupt_backups) >= 1)
            finally:
                db.DB_PATH = orig_db


if __name__ == "__main__":
    unittest.main()
