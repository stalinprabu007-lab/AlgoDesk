import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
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
        self.assertFalse(market_data.is_in_no_trade_zone("10:55", "11:00", "12:30"))
        self.assertTrue(market_data.is_in_no_trade_zone("11:00", "11:00", "12:30"))
        self.assertTrue(market_data.is_in_no_trade_zone("12:25", "11:00", "12:30"))
        self.assertFalse(market_data.is_in_no_trade_zone("12:30", "11:00", "12:30"))

        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "mig.db")
            db.init_db()
            created = db.create_user("strat@gammadesk.in", "Strat User", "Secret123!")
            conn = db.get_conn()
            try:
                rows = conn.execute(
                    "SELECT slug, name, timeframe, lots, target_pts, sl_pts, apply_on, strike_mode, max_trades_per_day, max_daily_loss, force_exit_time, no_trade_start, no_trade_end FROM strategies WHERE user_id = ? ORDER BY id ASC",
                    (created["user"]["id"],),
                ).fetchall()
                slugs = [r["slug"] for r in rows]
                self.assertEqual(
                    slugs,
                    [
                        "orb_breakout",
                        "orm_breakout_15m",
                        "nifty_breakout_bot",
                        "nifty_breakout_bot_adx",
                        "orb_30m",
                        "orb_30m_adx",
                        "spot_orb_30m",
                        "spot_orb_30m_adx",
                        "orb_1hr",
                        "ema9_ema20_vwap_rsi_5m",
                        "option_orb_retest_5m",
                        "supertrend_ema_rsi_5m",
                        "pdh_pdl_retest_5m",
                        "option_pdh_pdl_pullback",
                    ],
                )
                by_slug = {r["slug"]: dict(r) for r in rows}
                for pb_slug in market_data.PLAYBOOK_5M_SLUGS:
                    self.assertIn(pb_slug, by_slug)
                    self.assertEqual(by_slug[pb_slug]["timeframe"], "5m")
                    self.assertEqual(by_slug[pb_slug]["strike_mode"], "ATM_915")
                    self.assertEqual(by_slug[pb_slug]["force_exit_time"], "15:15")
                    self.assertEqual(by_slug[pb_slug]["max_trades_per_day"], 2)
                    self.assertEqual(by_slug[pb_slug]["max_daily_loss"], 1000.0)
                    self.assertEqual(by_slug[pb_slug]["lots"], 1)
                    self.assertEqual(by_slug[pb_slug]["target_pts"], 0.0)
                    self.assertEqual(by_slug[pb_slug]["sl_pts"], 0.0)
                    self.assertEqual(by_slug[pb_slug]["no_trade_start"], "14:30")
                    self.assertEqual(by_slug[pb_slug]["no_trade_end"], "15:30")
                # Locked ORB Breakout 5M & ORB Breakout 15M parameters
                self.assertEqual(by_slug["orb_breakout"]["name"], "ORB Breakout 5M")
                self.assertEqual(by_slug["orb_breakout"]["timeframe"], "5m")
                self.assertEqual(by_slug["orb_breakout"]["lots"], 1)
                self.assertEqual(by_slug["orb_breakout"]["target_pts"], 20.0)
                self.assertEqual(by_slug["orb_breakout"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["orb_breakout"]["max_daily_loss"], 1000.0)
                self.assertEqual(by_slug["orb_breakout"]["max_trades_per_day"], 2)

                self.assertEqual(by_slug["orm_breakout_15m"]["name"], "ORB Breakout 15M")
                self.assertEqual(by_slug["orm_breakout_15m"]["timeframe"], "15m")
                self.assertEqual(by_slug["orm_breakout_15m"]["lots"], 1)
                self.assertEqual(by_slug["orm_breakout_15m"]["target_pts"], 20.0)
                self.assertEqual(by_slug["orm_breakout_15m"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["orm_breakout_15m"]["max_daily_loss"], 1000.0)

                # Nifty 9:30 Breakout: exact ORB conditions anchored on 09:30 candle instead of 09:15
                self.assertEqual(by_slug["nifty_breakout_bot"]["name"], "Nifty 9:30 Breakout")
                self.assertEqual(by_slug["nifty_breakout_bot"]["timeframe"], "5m")
                self.assertEqual(by_slug["nifty_breakout_bot"]["apply_on"], "BOTH")
                self.assertEqual(by_slug["nifty_breakout_bot"]["strike_mode"], "ITM1_930")
                self.assertEqual(by_slug["nifty_breakout_bot"]["lots"], 1)
                self.assertEqual(by_slug["nifty_breakout_bot"]["target_pts"], 20.0)
                self.assertEqual(by_slug["nifty_breakout_bot"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["nifty_breakout_bot"]["max_daily_loss"], 1000.0)
                self.assertEqual(by_slug["nifty_breakout_bot"]["force_exit_time"], "15:10")

                # ORB_30M: 1st 30m high (09:15-09:45), clean-body 5m breakout close -> next candle, SL=Low or -10 pts, Trail @+26, TGT=+30
                self.assertEqual(by_slug["orb_30m"]["name"], "ORB_30M")
                self.assertEqual(by_slug["orb_30m"]["timeframe"], "5m")
                self.assertEqual(by_slug["orb_30m"]["apply_on"], "BOTH")
                self.assertEqual(by_slug["orb_30m"]["strike_mode"], "ITM1_915")
                self.assertEqual(by_slug["orb_30m"]["lots"], 1)
                self.assertEqual(by_slug["orb_30m"]["target_pts"], 30.0)
                self.assertEqual(by_slug["orb_30m"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["orb_30m"]["max_daily_loss"], 1000.0)
                self.assertEqual(by_slug["orb_30m"]["max_trades_per_day"], 2)
                self.assertEqual(by_slug["orb_30m"]["force_exit_time"], "15:10")

                # Spot 30M ORB: Spot 1st 30m H/L -> Green > H buys ITM1 CE / Red < L buys ITM1 PE, +24/-10 option, Trail @+15, 1 lot, ₹1000 cap
                self.assertEqual(by_slug["spot_orb_30m"]["name"], "Spot 30M ORB")
                self.assertEqual(by_slug["spot_orb_30m"]["timeframe"], "5m")
                self.assertEqual(by_slug["spot_orb_30m"]["apply_on"], "BOTH")
                self.assertEqual(by_slug["spot_orb_30m"]["strike_mode"], "ITM1_915")
                self.assertEqual(by_slug["spot_orb_30m"]["lots"], 1)
                self.assertEqual(by_slug["spot_orb_30m"]["target_pts"], 24.0)
                self.assertEqual(by_slug["spot_orb_30m"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["spot_orb_30m"]["max_daily_loss"], 1000.0)
                self.assertEqual(by_slug["spot_orb_30m"]["max_trades_per_day"], 2)
                self.assertEqual(by_slug["spot_orb_30m"]["no_trade_start"], "11:00")
                self.assertEqual(by_slug["spot_orb_30m"]["no_trade_end"], "12:30")
                self.assertEqual(by_slug["spot_orb_30m"]["force_exit_time"], "15:10")

                # ORB_1HR: 1st 1hr option high (09:15-10:15), >=50% body breakout, +24 TGT, -10 SL, Trail @+15, NTZ Off, Exit 15:10, ₹1000 cap
                self.assertEqual(by_slug["orb_1hr"]["name"], "ORB_1HR")
                self.assertEqual(by_slug["orb_1hr"]["timeframe"], "5m")
                self.assertEqual(by_slug["orb_1hr"]["apply_on"], "BOTH")
                self.assertEqual(by_slug["orb_1hr"]["strike_mode"], "ITM1_915")
                self.assertEqual(by_slug["orb_1hr"]["lots"], 1)
                self.assertEqual(by_slug["orb_1hr"]["target_pts"], 24.0)
                self.assertEqual(by_slug["orb_1hr"]["sl_pts"], 10.0)
                self.assertEqual(by_slug["orb_1hr"]["max_daily_loss"], 1000.0)
                self.assertEqual(by_slug["orb_1hr"]["max_trades_per_day"], 2)
                self.assertEqual(by_slug["orb_1hr"]["no_trade_start"], "")
                self.assertEqual(by_slug["orb_1hr"]["no_trade_end"], "")
                self.assertEqual(by_slug["orb_1hr"]["force_exit_time"], "15:10")

                # Verify all Renko + deprecated slugs are in LEGACY_DEFAULT_SLUGS
                for removed_slug in (
                    "renko_3_blocks",
                    "renko_2_blocks",
                    "renko_3_blocks_15m",
                    "renko_2_blocks_15m",
                    "renko_3_10_block_size",
                    "renko_2_10_block_size",
                    "renko_atr_5m",
                    "sensex_renko_5_10_block_size",
                    "vwap_ema_pullback",
                    "iron_condor_15d",
                    "pdc_renko_atr_5m",
                    "sensex_pdc_renko_atr_5m",
                    "bb_squeeze_breakout_5m",
                ):
                    self.assertIn(removed_slug, db.LEGACY_DEFAULT_SLUGS)
                    self.assertNotIn(removed_slug, by_slug)

                # Verify legacy migration removes pre-existing Renko/legacy rows on init_db()
                ts_now = db.now_ist_iso()
                for legacy_slug in (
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
                ):
                    conn.execute(
                        """
                        INSERT INTO strategies
                        (user_id, slug, name, index_symbol, filename, description, mode, lots,
                         target_pct, sl_pct, target_pts, sl_pts, apply_on, strike_mode,
                         force_exit_time, max_trades_per_day, no_trade_start, no_trade_end,
                         max_daily_loss, timeframe, code_text, created_at, updated_at)
                        VALUES (?, ?, ?, 'NIFTY', ?, 'legacy', 'PAPER', 2, 0, 0, 11, 12, 'BOTH', 'ITM1_915', '15:10', 2, '11:00', '13:00', 2600, '15m', 'pass', ?, ?)
                        """,
                        (created["user"]["id"], legacy_slug, legacy_slug, f"{legacy_slug}.py", ts_now, ts_now),
                    )
                conn.commit()
                db.init_db()
                rem_legacy = conn.execute(
                    "SELECT slug FROM strategies WHERE user_id = ? AND slug IN ('vwap_ema_pullback', 'iron_condor_15d', 'pdc_renko_atr_5m', 'sensex_pdc_renko_atr_5m', 'renko_3_blocks_15m', 'renko_2_blocks_15m', 'renko_3_10_block_size', 'renko_2_10_block_size', 'renko_atr_5m', 'sensex_renko_5_10_block_size', 'bb_squeeze_breakout_5m')",
                    (created["user"]["id"],),
                ).fetchall()
                self.assertEqual(rem_legacy, [])

                prim = conn.execute(
                    "SELECT broker_code FROM broker_connections WHERE user_id = ? AND is_primary = 1",
                    (created["user"]["id"],),
                ).fetchone()
                self.assertIsNotNone(prim)
                self.assertEqual(prim["broker_code"], "angelone")

                # Verify undo_decrease_1pt_all_settings_v1 restores rows affected by decrease_1pt_all_settings_v1 and never repeats
                conn.execute("UPDATE strategies SET target_pts = 29.0, sl_pts = 19.0, target_pct = 29.0, sl_pct = 0.0 WHERE user_id = ? AND slug = 'orb_30m'", (created["user"]["id"],))
                conn.execute("UPDATE strategies SET target_pts = 19.0, sl_pts = 9.0, target_pct = 19.0, sl_pct = 9.0 WHERE user_id = ? AND slug = 'orb_breakout'", (created["user"]["id"],))
                conn.execute("INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES ('decrease_1pt_all_settings_v1', ?)", (ts_now,))
                conn.execute("DELETE FROM schema_migrations WHERE name = 'undo_decrease_1pt_all_settings_v1'")
                conn.commit()
                db.init_db()
                db.init_db()
                orb30 = conn.execute("SELECT target_pts, sl_pts FROM strategies WHERE user_id = ? AND slug = 'orb_30m'", (created["user"]["id"],)).fetchone()
                orb5 = conn.execute("SELECT target_pts, sl_pts FROM strategies WHERE user_id = ? AND slug = 'orb_breakout'", (created["user"]["id"],)).fetchone()
                pb = conn.execute("SELECT target_pts, sl_pts FROM strategies WHERE user_id = ? AND slug = 'option_pdh_pdl_pullback'", (created["user"]["id"],)).fetchone()
                self.assertEqual((orb30["target_pts"], orb30["sl_pts"]), (30.0, 20.0))
                self.assertEqual((orb5["target_pts"], orb5["sl_pts"]), (20.0, 10.0))
                self.assertEqual((pb["target_pts"], pb["sl_pts"]), (0.0, 0.0))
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

    def test_legacy_renko_and_deleted_strategies_purge_records_and_reports(self):
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "legacy_cleanup.db")
            db.init_db()
            created = db.create_user("renko_hist@gammadesk.in", "Legacy User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                ts_now = db.now_ist_iso()
                conn.execute("UPDATE strategies SET name = 'ORB Breakout' WHERE user_id = ? AND slug = 'orb_breakout'", (uid,))
                conn.execute("UPDATE strategies SET name = 'ORM breakout 15mins' WHERE user_id = ? AND slug = 'orm_breakout_15m'", (uid,))
                for legacy_slug in (
                    "ema_crossover_vwap",
                    "prev_day_hl",
                    "renko_3_blocks",
                    "renko_2_blocks",
                    "renko_3_blocks_15m",
                    "renko_2_blocks_15m",
                    "renko_3_10_block_size",
                    "renko_2_10_block_size",
                    "renko_atr_5m",
                    "sensex_renko_5_10_block_size",
                ):
                    conn.execute(
                        "INSERT INTO strategies (user_id, slug, name, index_symbol, filename, description, mode, lots, timeframe, created_at, updated_at) VALUES (?, ?, ?, 'NIFTY', ?, 'legacy', 'PAPER', 2, '5m', ?, ?)",
                        (uid, legacy_slug, legacy_slug, f"{legacy_slug}.py", ts_now, ts_now),
                    )
                # Seed legacy Renko trade, active ORB trade, and a deleted custom strategy trade
                conn.execute(
                    """
                    INSERT INTO positions
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, exit_price, exit_time, exit_reason, realized_pnl, status, session_date, created_at)
                    VALUES
                    (?, 'renko_3_10_block_size', 'paper', 'PAPER', 'NIFTY 25950 PE', 'NIFTY', 25950, 'PE', 130, 182.31, 0.0, 0.0, 204.33, '10:06', 204.33, '10:35', 'TARGET', 2863.0, 'CLOSED', '2026-12-08', ?),
                    (?, 'orb_30m', 'paper', 'PAPER', 'NIFTY 25900 CE', 'NIFTY', 25900, 'CE', 130, 180.0, 210.0, 160.0, 210.0, '09:50', 210.0, '10:30', 'TARGET', 3840.0, 'CLOSED', '2026-12-08', ?),
                    (?, 'removed_custom_bot', 'paper', 'PAPER', 'NIFTY 25800 CE', 'NIFTY', 25800, 'CE', 65, 150.0, 170.0, 140.0, 170.0, '10:00', 170.0, '10:15', 'TARGET', 1200.0, 'CLOSED', '2026-12-08', ?)
                    """,
                    (uid, ts_now, uid, ts_now, uid, ts_now),
                )
                conn.execute(
                    "INSERT INTO deleted_strategies (user_id, slug, deleted_at) VALUES (?, 'removed_custom_bot', ?)",
                    (uid, ts_now),
                )
                conn.execute(
                    """
                    INSERT INTO schedules
                    (user_id, name, time_hhmm, weekdays_json, enabled, auto_daily_login, deploy_mode, strategy_slugs_json, enable_auto_engine, created_at, updated_at)
                    VALUES (?, 'Morning', '09:10', '["MON"]', 1, 1, 'PAPER', '["orb_30m","renko_atr_5m","sensex_renko_5_10_block_size"]', 1, ?, ?)
                    """,
                    (uid, ts_now, ts_now),
                )
                conn.commit()

                db.init_db()
                migrated_rows = {
                    r["slug"]: r["name"]
                    for r in conn.execute("SELECT slug, name FROM strategies WHERE user_id = ?", (uid,)).fetchall()
                }
                self.assertEqual(migrated_rows["orb_breakout"], "ORB Breakout 5M")
                self.assertEqual(migrated_rows["orm_breakout_15m"], "ORB Breakout 15M")
                for removed in (
                    "ema_crossover_vwap",
                    "prev_day_hl",
                    "renko_3_blocks",
                    "renko_2_blocks",
                    "renko_3_blocks_15m",
                    "renko_2_blocks_15m",
                    "renko_3_10_block_size",
                    "renko_2_10_block_size",
                    "renko_atr_5m",
                    "sensex_renko_5_10_block_size",
                    "pdc_renko_atr_5m",
                    "sensex_pdc_renko_atr_5m",
                ):
                    self.assertNotIn(removed, migrated_rows)

                sched = conn.execute("SELECT strategy_slugs_json FROM schedules WHERE user_id = ?", (uid,)).fetchone()
                self.assertEqual(json.loads(sched["strategy_slugs_json"]), ["orb_30m"])

                hist = [r["strategy_slug"] for r in conn.execute("SELECT strategy_slug FROM positions WHERE user_id = ?", (uid,)).fetchall()]
                self.assertEqual(hist, ["orb_30m"])
            finally:
                conn.close()
                db.DB_PATH = orig_db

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
            user_sess = db.get_user_by_token(auth_ok["token"])
            self.assertIsNotNone(user_sess)
            self.assertIsNotNone(user_sess.get("session_expires_at"))

            # Past-due daily session (prior to latest 06:00 IST reset) is rejected
            past_exp = (db.now_ist() - db.timedelta(minutes=5)).isoformat()
            conn = db.get_conn()
            try:
                conn.execute(
                    "UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                    (past_exp, db.hash_token(auth_ok["token"])),
                )
                conn.commit()
            finally:
                conn.close()
            self.assertIsNone(db.get_user_by_token(auth_ok["token"]))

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
            "filename": "orb_breakout.py",
            "description": "5m Nifty ITM1 CE/PE opening range breakout above 09:15 high.",
            "index_symbol": "NIFTY",
            "timeframe": "5m",
            "mode": "PAPER",
            "apply_on": "BOTH",
            "strike_mode": "ITM1_915",
            "lots": 2,
            "target_pts": 20.0,
            "sl_pts": 10.0,
            "force_exit_time": "15:10",
            "max_trades_per_day": 2,
            "no_trade_start": "11:00",
            "no_trade_end": "12:30",
            "max_daily_loss": 2600.0,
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
        self.assertEqual(rep["filename"], "orb_breakout.py")
        self.assertIn("09:15", rep["description"])
        self.assertEqual(rep["strike_mode"], "ITM1_915")
        self.assertEqual(rep["target_pts"], 20.0)
        self.assertEqual(rep["sl_pts"], 10.0)
        self.assertEqual(rep["force_exit_time"], "15:10")
        self.assertEqual(rep["max_trades_per_day"], 2)
        self.assertEqual(rep["no_trade_start"], "11:00")
        self.assertEqual(rep["no_trade_end"], "12:30")
        self.assertEqual(rep["max_daily_loss"], 2600.0)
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

                summary = engine._ensure_daily_broker_sessions(conn, uid, now_dt=cutoff_ref)

                # Daily 06:00 IST reset expires BOTH brokers and wipes stored OTP (totp_secret) while preserving static PIN
                self.assertEqual(summary["refreshed"], [])
                self.assertIn("zerodha", summary["expired"])
                self.assertIn("angelone", summary["expired"])

                z_row = conn.execute(
                    "SELECT status, access_token FROM broker_connections WHERE user_id = ? AND broker_code = 'zerodha'",
                    (uid,),
                ).fetchone()
                a_row = conn.execute(
                    "SELECT status, access_token, password_pin, totp_secret FROM broker_connections WHERE user_id = ? AND broker_code = 'angelone'",
                    (uid,),
                ).fetchone()
                self.assertEqual(z_row["status"], "EXPIRED")
                self.assertEqual(z_row["access_token"], "")
                self.assertEqual(a_row["status"], "EXPIRED")
                self.assertEqual(a_row["access_token"], "")
                self.assertEqual(a_row["password_pin"], "1234")
                self.assertEqual(a_row["totp_secret"], "")

                # Reconnect Angel One manually and verify OTP is never stored on disk
                conn.execute(
                    """
                    UPDATE broker_connections
                    SET status = 'CONNECTED', access_token = 'manual_ang_jwt', totp_secret = '',
                        last_verified_at = ?
                    WHERE user_id = ? AND broker_code = 'angelone'
                    """,
                    (db.now_ist_iso(), uid),
                )
                conn.commit()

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
            # 13 strikes (ITM6..OTM6) x 2 option types x 2 indices (NIFTY + SENSEX) = 52 watched contracts
            self.assertEqual(count, 52)
            self.assertEqual(live_feed.live_stream.status()["subscribed_options"], 52)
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

    def test_strict_930_orb_and_boundary_cache(self) -> None:
        from datetime import datetime
        from unittest import mock

        today_str = "2026-12-02"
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

        chart_pe_930 = {
            "index_symbol": "NIFTY",
            "contract_symbol": "NIFTY 25700 PE",
            "strike": 25700,
            "option_type": "PE",
            "interval": "5m",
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
            "indicators": {"pdh": 140.0, "pdl": 100.0, "orb_915_high": 214.0, "orb_930_high": 234.45},
            "candles": bars_5m,
            "prev_candles": [],
        }
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=chart_pe_930):
            res_930_false = market_data.scan_live_option_signals(
                "nifty_breakout_bot",
                "NIFTY",
                apply_on="PE",
                timeframe="5m",
                now_dt=datetime(2026, 12, 2, 9, 43, 5, tzinfo=market_data.IST),
            )
            self.assertFalse(res_930_false["triggered"])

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
        self.assertEqual(calls["count"], 1)
        market_data.fetch_angelone_candles(
            fc, "NFO", "48211", interval="5m", range_str="1d", ttl_seconds=60,
            now_dt=datetime(2026, 12, 2, 9, 35, 0, tzinfo=market_data.IST),
        )
        self.assertEqual(calls["count"], 2)

    def test_live_trade_tick_rounding_reconcile_and_orb30_execution(self) -> None:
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
                conn.execute("UPDATE strategies SET mode = 'LIVE' WHERE user_id = ? AND slug = 'orb_30m'", (uid,))
                conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ? AND slug != 'orb_30m'", (uid,))
                conn.commit()

                # 1. Verify LIVE auto-engine entry on orb_30m rounds limit price to 0.05 tick
                scan_payload = {
                    "triggered": True,
                    "chosen": {
                        "option_type": "CE",
                        "strike": 25650,
                        "contract_symbol": "NIFTY 25650 CE",
                        "reason": "5m close > 30m High",
                        "strength": 20.0,
                        "ltp": 226.13,
                    },
                }
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_snapshot", return_value={"tickers": {"NIFTY": {"price": 25700.0}, "INDIAVIX": {"price": 14.0}}}
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(226.13, "angelone_ws")
                ), mock.patch.object(
                    market_data, "scan_live_option_signals", return_value=scan_payload
                ), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    placed = engine._run_auto_engine_cycle(conn, uid, "09:50", today_str, True)
                self.assertEqual(placed, 1)
                self.assertEqual(len(placed_orders), 1)
                self.assertEqual(placed_orders[0]["side"], "BUY")
                self.assertEqual(placed_orders[0]["symboltoken"], "51101")
                # 226.13 + _live_aggressive_buffer(226.13)=3.39 -> 229.52 -> rounded to 0.05 tick = 229.50
                self.assertEqual(placed_orders[0]["price"], 229.50)

                # 2. Verify MTM target exit triggers LIVE SELL with aggressive marketable limit & 0.05 tick rounding
                conn.execute("UPDATE positions SET entry_time = '09:50' WHERE user_id = ? AND mode = 'LIVE'", (uid,))
                conn.commit()
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(256.33, "angelone_ws")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    brokers.AngelOneClient, "place_order", fake_place
                ):
                    engine._mark_to_market_paper_positions(conn, uid)
                self.assertEqual(len(placed_orders), 2)
                self.assertEqual(placed_orders[1]["side"], "SELL")
                # Target hit at target_p=256.13 -> 256.13 - _live_aggressive_buffer(256.13)=3.84 -> 252.29 -> 252.30
                self.assertEqual(placed_orders[1]["price"], 252.30)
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

        # At 09:50 (idx 7), prev=09:45 closed 209.5 > 204.5 with low=198.25 (11.75 pts > 10) -> SL capped at 210 - 10 = 200.0
        sig = market_data.evaluate_option_strategy("orb_30m", bars, 7, inds)
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "BUY")
        self.assertEqual(sig["entry_at"], "open")
        self.assertEqual(sig["sl_price"], 200.0)
        self.assertEqual(sig["sl_candle_low"], 198.25)
        self.assertEqual(sig["sl_mode"], "CANDLE_LOW_OR_PTS")
        self.assertIn("30m High (204.50)", sig["reason"])

        # Backtest verifies entry=next bar open (+slippage), TGT=entry+30, SL=min(candle low risk, 10 pts) = 200.5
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
                sl_pts=10.0,
                lots=2,
                slippage_pts=0.5,
                apply_on="CE",
            )
        self.assertEqual(len(bt["trades"]), 1)
        tr = bt["trades"][0]
        self.assertEqual(tr["entry_time"], "09:50")
        self.assertEqual(tr["entry"], 210.5)
        self.assertEqual(tr["target"], 240.5)
        self.assertEqual(tr["sl"], 200.5)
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
                self.assertEqual(pos["sl_price"], 200.0)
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

                # Seed open ORB position @ 212.0 (target 232, SL 202) while live LTP is 208.0 and verify MTM leaves it OPEN
                ts_now = db.now_ist_iso()
                conn.execute(
                    """
                    INSERT INTO positions
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
                    VALUES (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 130, 212.0, 232.0, 202.0, 208.0, '09:35', 'OPEN', ?, ?)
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
                pos_still_open = conn.execute("SELECT status, ltp FROM positions WHERE user_id = ? AND strategy_slug = 'orb_breakout'", (uid,)).fetchone()
                self.assertEqual(pos_still_open["status"], "OPEN")
                self.assertEqual(pos_still_open["ltp"], 208.0)
            finally:
                conn.close()
                db.DB_PATH = orig_db
                market_data._CACHE.clear()
                market_data._LAST_GOOD_AO_CANDLES.clear()
                market_data._LAST_GOOD_OPT_SESSIONS.clear()

    def test_strict_orb_915_high_and_no_same_candle_reentry(self) -> None:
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
                    (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 65, 183.15, 203.15, 173.15, 173.15, '09:25', 173.15, '09:26', 'SL', -695.0, 'CLOSED', ?, ?),
                    (?, 'orm_breakout_15m', 'paper', 'PAPER', 'NIFTY 25800 PE', 'NIFTY', 25800, 'PE', 65, 213.55, 233.55, 203.55, 203.55, '09:45', 203.55, '09:46', 'SL', -698.0, 'CLOSED', ?, ?)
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
                    "UPDATE strategies SET mode = 'PAPER' WHERE user_id = ? AND slug IN ('orb_breakout', 'orm_breakout_15m', 'nifty_breakout_bot')",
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

        # 3. Verify run_backtest selects ITM2 / ITM3 contract symbols cleanly on SENSEX ORB Breakout
        sess_date = "2026-11-27"
        spot_sensex_rally = [
            {"ts": 100, "time": f"{sess_date} 09:15", "date": sess_date, "open": 80140.0, "high": 80150.0, "low": 80135.0, "close": 80140.0, "volume": 100},
            {"ts": 101, "time": f"{sess_date} 09:20", "date": sess_date, "open": 80140.0, "high": 80175.0, "low": 80138.0, "close": 80172.0, "volume": 150},
            {"ts": 102, "time": f"{sess_date} 09:25", "date": sess_date, "open": 80172.0, "high": 80260.0, "low": 80170.0, "close": 80250.0, "volume": 200},
            {"ts": 103, "time": f"{sess_date} 09:30", "date": sess_date, "open": 80250.0, "high": 80320.0, "low": 80240.0, "close": 80310.0, "volume": 200},
        ]
        vix_bars = [{"ts": 1, "time": sess_date, "date": sess_date, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]

        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_sensex_rally[-1]["close"], "candles": spot_sensex_rally}
            ),
        ):
            bt_s_itm2 = market_data.run_backtest(
                strategy_slug="orb_breakout",
                index_symbol="SENSEX",
                period="1M",
                target_pts=20.0,
                sl_pts=10.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
                strike_mode="ITM2_915",
            )
            bt_s_itm3 = market_data.run_backtest(
                strategy_slug="orb_breakout",
                index_symbol="SENSEX",
                period="1M",
                target_pts=20.0,
                sl_pts=10.0,
                lots=2,
                max_trades_per_day=2,
                max_daily_loss=2600.0,
                apply_on="CE",
                strike_mode="ITM3_915",
            )
        self.assertEqual(len(bt_s_itm2["trades"]), 1)
        self.assertEqual(bt_s_itm2["trades"][0]["contract"], "SENSEX 80000 CE")
        self.assertEqual(bt_s_itm2["trades"][0]["qty"], 40)
        self.assertEqual(bt_s_itm2["trades"][0]["reason"], "TARGET")
        self.assertEqual(len(bt_s_itm3["trades"]), 1)
        self.assertEqual(bt_s_itm3["trades"][0]["contract"], "SENSEX 79900 CE")
        self.assertEqual(bt_s_itm3["trades"][0]["qty"], 40)

    def test_backtest_timeframe_and_monthly_consistency_across_periods(self) -> None:
        from datetime import datetime, timedelta
        from unittest import mock

        # Build ~110 weekday sessions across Aug..Nov 2026 at 5m intervals
        candles_5m = []
        base_dt = datetime(2026, 8, 10, 9, 15, tzinfo=market_data.IST)
        price = 25000.0
        for d_off in range(116):
            cur_d = base_dt + timedelta(days=d_off)
            if cur_d.weekday() >= 5:
                continue
            d_str = cur_d.strftime("%Y-%m-%d")
            day_open = price
            # 09:15..09:40 mild consolidation (ORB 30m high around day_open + 12)
            # 09:45..09:55 crisp breakout so ORB_30M fires deterministically on every session
            bar_specs = [
                (9, 15, day_open, day_open + 8.0, day_open - 6.0, day_open + 3.0),
                (9, 20, day_open + 3.0, day_open + 10.0, day_open - 4.0, day_open + 5.0),
                (9, 25, day_open + 5.0, day_open + 11.0, day_open - 2.0, day_open + 6.0),
                (9, 30, day_open + 6.0, day_open + 12.0, day_open, day_open + 7.0),
                (9, 35, day_open + 7.0, day_open + 11.0, day_open + 2.0, day_open + 8.0),
                (9, 40, day_open + 8.0, day_open + 12.0, day_open + 4.0, day_open + 9.0),
                (9, 45, day_open + 9.0, day_open + 60.0, day_open + 7.0, day_open + 55.0),
                (9, 50, day_open + 55.0, day_open + 120.0, day_open + 50.0, day_open + 115.0),
                (9, 55, day_open + 115.0, day_open + 140.0, day_open + 95.0, day_open + 105.0),
            ]
            for hh, mm, o, h, l, c in bar_specs:
                b_dt = cur_d.replace(hour=hh, minute=mm, second=0, microsecond=0)
                candles_5m.append(
                    {
                        "ts": int(b_dt.timestamp()),
                        "time": f"{d_str} {hh:02d}:{mm:02d}",
                        "hhmm": f"{hh:02d}:{mm:02d}",
                        "date": d_str,
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "volume": 5000,
                    }
                )
            price += 10.0

        vix_bars = [{"ts": c["ts"], "time": c["date"], "date": c["date"], "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0} for c in candles_5m[::9]]

        # 1. Verify fetch_angelone_candles splits 6mo intraday request into <=55d chunks aligned to 09:15..15:30
        chunk_calls = []

        class MockAOClient:
            def get_candle_data(self, exchange, token, interval, from_s, to_s):
                chunk_calls.append((exchange, token, interval, from_s, to_s))
                f_dt = datetime.strptime(from_s, "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST)
                t_dt = datetime.strptime(to_s, "%Y-%m-%d %H:%M").replace(tzinfo=market_data.IST)
                self.assert_span = (t_dt - f_dt).days
                assert self.assert_span <= 56, f"Chunk too wide: {self.assert_span}d"
                return {
                    "candles": [
                        [
                            c["time"].replace(" ", "T") + ":00+05:30",
                            c["open"],
                            c["high"],
                            c["low"],
                            c["close"],
                            c["volume"],
                        ]
                        for c in candles_5m
                        if f_dt.timestamp() <= c["ts"] <= t_dt.timestamp()
                    ],
                    "latency_ms": 12,
                }

        market_data._CACHE.clear()
        with tempfile.TemporaryDirectory() as tmp:
            orig_db = db.DB_PATH
            db.DB_PATH = os.path.join(tmp, "bt_ao.db")
            try:
                db.init_db()
                ao_res = market_data.fetch_angelone_candles(
                    MockAOClient(),
                    "NSE",
                    "99926000",
                    interval="5m",
                    range_str="6mo",
                    ttl_seconds=0,
                    now_dt=datetime(2026, 12, 4, 15, 30, tzinfo=market_data.IST),
                )
            finally:
                db.DB_PATH = orig_db
        self.assertGreaterEqual(len(chunk_calls), 3)
        self.assertEqual(len(ao_res["candles"]), len(candles_5m))

        # 2. Compare run_backtest across 1M, 3M, 6M, 1Y with Angel One connected:
        # timeframe stays 5m and shared full months (2026-10, 2026-11) match identically!
        ao_spot_payload = {"price": candles_5m[-1]["close"], "candles": candles_5m}
        ao_vix_payload = {"price": 14.0, "candles": vix_bars}
        with mock.patch.object(market_data, "_get_connected_angelone_client", return_value=MockAOClient()), mock.patch.object(
            market_data,
            "fetch_angelone_candles",
            side_effect=lambda client, exch, tok, interval="5m", range_str="60d", ttl_seconds=300: (
                ao_vix_payload if tok == "99926017" else ao_spot_payload
            ),
        ):
            bt_1m = market_data.run_backtest("orb_30m", "NIFTY", period="1M", target_pts=30.0, sl_pts=0.0, lots=2, timeframe="5m")
            bt_3m = market_data.run_backtest("orb_30m", "NIFTY", period="3M", target_pts=30.0, sl_pts=0.0, lots=2, timeframe="5m")
            bt_6m = market_data.run_backtest("orb_30m", "NIFTY", period="6M", target_pts=30.0, sl_pts=0.0, lots=2, timeframe="5m")
            bt_1y = market_data.run_backtest("orb_30m", "NIFTY", period="1Y", target_pts=30.0, sl_pts=0.0, lots=2, timeframe="5m")

        for res in (bt_1m, bt_3m, bt_6m, bt_1y):
            self.assertEqual(res["timeframe"], "5m")
            self.assertEqual(res["data_source"], "angelone_historical")
            self.assertEqual(res["coverage_note"], "")

        m3 = {m["month"]: m for m in bt_3m["monthly_returns"]}
        m6 = {m["month"]: m for m in bt_6m["monthly_returns"]}
        m1y = {m["month"]: m for m in bt_1y["monthly_returns"]}
        self.assertIn("2026-10", m3)
        self.assertIn("2026-11", m3)
        self.assertAlmostEqual(m3["2026-10"]["pnl"], m6["2026-10"]["pnl"], places=2)
        self.assertAlmostEqual(m6["2026-10"]["pnl"], m1y["2026-10"]["pnl"], places=2)
        self.assertAlmostEqual(m3["2026-11"]["pnl"], m6["2026-11"]["pnl"], places=2)
        self.assertAlmostEqual(m6["2026-11"]["pnl"], m1y["2026-11"]["pnl"], places=2)

        # 3. Without Angel One, Yahoo 60d fallback on 6M surfaces a clear coverage_note
        short_60d = [c for c in candles_5m if c["date"] >= "2026-10-15"]
        with mock.patch.object(market_data, "_get_connected_angelone_client", return_value=None), mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="60d", ttl_seconds=300: (
                ao_vix_payload if sym == "^INDIAVIX" else {"price": short_60d[-1]["close"], "candles": short_60d}
            ),
        ):
            bt_yahoo_6m = market_data.run_backtest("orb_30m", "NIFTY", period="6M", target_pts=30.0, sl_pts=0.0, lots=2, timeframe="5m")
        self.assertEqual(bt_yahoo_6m["timeframe"], "5m")
        self.assertEqual(bt_yahoo_6m["data_source"], "yahoo_60d_intraday")
        self.assertIn("caps 5m history at 60 days", bt_yahoo_6m["coverage_note"])

    def test_schedules_crud_once_per_day_and_refusal_flow(self) -> None:
        from datetime import datetime
        from http.server import ThreadingHTTPServer
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            orig_db = db.DB_PATH
            db.DB_PATH = os.path.join(tmp, "schedules.db")
            try:
                db.init_db()
                created_user = db.create_user("sched@gammadesk.in", "Sched User", "Secret123!")
                uid = created_user["user"]["id"]
                token = created_user["token"]

                srv = ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    def api_call(method: str, path: str, body=None):
                        data = json.dumps(body).encode("utf-8") if body is not None else None
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=data,
                            method=method,
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "application/json",
                            },
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))

                    # 0. Quick-access bypass is disabled with 403 and sessions expire at daily 06:00 IST reset
                    with self.assertRaises(urllib.error.HTTPError) as qa_err:
                        api_call("POST", "/api/auth/quick-access", {})
                    self.assertEqual(qa_err.exception.code, 403)
                    me_st, me_res = api_call("GET", "/api/auth/me")
                    self.assertEqual(me_st, 200)
                    self.assertIsNotNone(me_res["user"].get("session_expires_at"))

                    # 1. Validation rejects bad time or empty weekdays
                    with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                        api_call("POST", "/api/schedules", {
                            "name": "Bad",
                            "time_hhmm": "25:99",
                            "weekdays": ["MON"],
                            "deploy_mode": "PAPER",
                        })
                    self.assertEqual(ctx_err.exception.code, 400)

                    # 2. Create PAPER morning schedule via POST /api/schedules (time <= now so 2FA unlocks it)
                    cur_ist = db.now_ist()
                    due_hhmm = "00:00"
                    sched_day = engine.SCHEDULE_WEEKDAYS[cur_ist.weekday()]
                    st_post, post_res = api_call("POST", "/api/schedules", {
                        "name": "Morning Paper",
                        "time_hhmm": due_hhmm,
                        "weekdays": [sched_day],
                        "enabled": True,
                        "auto_daily_login": True,
                        "deploy_mode": "PAPER",
                        "strategy_slugs": ["orb_30m", "nifty_breakout_bot"],
                        "enable_auto_engine": True,
                    })
                    self.assertEqual(st_post, 201)
                    paper_id = post_res["schedule"]["id"]
                    self.assertEqual(post_res["summary"]["switched_on"], 1)
                    self.assertFalse(post_res["security_status"]["broker_2fa_verified"])

                    # 3. Before manual broker 2-step verification, even PAPER schedules refuse to deploy
                    st_pre_run, pre_run_res = api_call("POST", f"/api/schedules/{paper_id}/run", {})
                    self.assertEqual(st_pre_run, 200)
                    self.assertEqual(pre_run_res["run_status"], "REFUSED")
                    self.assertIn("2-step", pre_run_res["run_reason"].lower())

                    # 4. LIVE schedule without verified broker also records REFUSED
                    _, live_created = api_call("POST", "/api/schedules", {
                        "name": "Morning Live",
                        "time_hhmm": "23:55",
                        "weekdays": [sched_day],
                        "enabled": True,
                        "auto_daily_login": True,
                        "deploy_mode": "LIVE",
                        "strategy_slugs": [],
                        "enable_auto_engine": True,
                    })
                    live_id = live_created["schedule"]["id"]
                    st_run, run_res = api_call("POST", f"/api/schedules/{live_id}/run", {})
                    self.assertEqual(st_run, 200)
                    self.assertEqual(run_res["run_status"], "REFUSED")
                    self.assertTrue(len(run_res["schedule"]["last_reason"]) > 10)
                    self.assertEqual(run_res["summary"]["refused_last_time"], 2)

                    # 5. Complete manual 2-step broker verification -> clears secrets and auto-deploys due schedule
                    with mock.patch.object(
                        brokers.AngelOneClient,
                        "login",
                        return_value={"jwt_token": "today_ang_jwt", "feed_token": "today_feed"},
                    ), mock.patch.object(
                        brokers.AngelOneClient,
                        "verify_and_margins",
                        return_value={"margin_available": 350000.0, "margin_used": 0.0, "latency_ms": 14},
                    ), mock.patch.object(engine, "_warm_option_subscriptions", return_value=None), mock.patch.object(
                        engine, "_prewarm_live_broker_sockets", return_value=None
                    ):
                        st_conn, conn_res = api_call("POST", "/api/brokers/angelone/connect", {
                            "api_key": "smart_k",
                            "client_id": "S61805135",
                            "password_pin": "1234",
                            "totp_secret": "123456",
                        })
                    self.assertEqual(st_conn, 200)
                    self.assertIn("Morning Paper", conn_res["deployed_schedules"])
                    self.assertTrue(conn_res["security_status"]["broker_2fa_verified"])

                    conn = db.get_conn()
                    try:
                        # Static credentials (PIN, Client Code, API Key) save for reuse; Authenticator OTP MUST remain blank on disk
                        b_row = conn.execute(
                            "SELECT client_id, api_key, password_pin, totp_secret FROM broker_connections WHERE user_id = ? AND broker_code = 'angelone'",
                            (uid,),
                        ).fetchone()
                        self.assertEqual(b_row["client_id"], "S61805135")
                        self.assertTrue(str(b_row["api_key"]).startswith("enc:v1:"))
                        self.assertTrue(str(b_row["password_pin"]).startswith("enc:v1:"))
                        self.assertEqual(db.decrypt_secret(b_row["api_key"]), "smart_k")
                        self.assertEqual(db.decrypt_secret(b_row["password_pin"]), "1234")
                        self.assertEqual(b_row["totp_secret"], "")

                        # Strategies updated to PAPER and Auto-Engine turned ON by post-2FA schedule deployment
                        s_rows = {
                            r["slug"]: r["mode"]
                            for r in conn.execute("SELECT slug, mode FROM strategies WHERE user_id = ?", (uid,)).fetchall()
                        }
                        self.assertEqual(s_rows["orb_30m"], "PAPER")
                        self.assertEqual(s_rows["nifty_breakout_bot"], "PAPER")
                        u_row = conn.execute("SELECT auto_engine_enabled FROM users WHERE id = ?", (uid,)).fetchone()
                        self.assertEqual(u_row["auto_engine_enabled"], 1)

                        # Same schedule will not fire a second time on the same day
                        ran_again = engine._process_due_schedules(conn, uid, now_dt=cur_ist)
                        self.assertEqual(ran_again, 0)
                    finally:
                        conn.close()

                    # 5b. Re-verify using ONLY daily Authenticator OTP (saved Client ID, API Key & PIN reused automatically)
                    with self.assertRaises(urllib.error.HTTPError) as missing_otp:
                        api_call("POST", "/api/brokers/angelone/connect", {})
                    self.assertEqual(missing_otp.exception.code, 400)

                    with mock.patch.object(
                        brokers.AngelOneClient,
                        "login",
                        return_value={"jwt_token": "otp_only_jwt", "feed_token": "otp_feed"},
                    ) as mock_login, mock.patch.object(
                        brokers.AngelOneClient,
                        "verify_and_margins",
                        return_value={"margin_available": 360000.0, "margin_used": 0.0, "latency_ms": 11},
                    ), mock.patch.object(engine, "_warm_option_subscriptions", return_value=None), mock.patch.object(
                        engine, "_prewarm_live_broker_sockets", return_value=None
                    ):
                        st_otp, _ = api_call("POST", "/api/brokers/angelone/connect", {"totp_secret": "654321"})
                    self.assertEqual(st_otp, 200)
                    mock_login.assert_called_once_with("smart_k", "S61805135", "1234", "654321")

                    # 6. Toggle OFF via PATCH and DELETE
                    _, patch_res = api_call("PATCH", f"/api/schedules/{paper_id}", {"enabled": False})
                    self.assertEqual(patch_res["schedule"]["enabled"], False)
                    self.assertEqual(patch_res["summary"]["switched_on"], 1)

                    _, del_res = api_call("DELETE", f"/api/schedules/{live_id}")
                    self.assertEqual(del_res["summary"]["total"], 1)
                    self.assertEqual(del_res["summary"]["refused_last_time"], 0)
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                db.DB_PATH = orig_db

    def test_orb_30m_trailing_sl_backtest_and_live_mtm_lock(self) -> None:
        from datetime import datetime
        from unittest import mock
        import engine

        # 1. Pure helper checks: does not move below current SL; triggers at +26 on +30 TGT (not +24); never lowers on dip
        self.assertEqual(market_data.compute_trailing_sl("orb_30m", 210.0, 190.0, 234.5, target_pts=30.0), 190.0)
        self.assertEqual(market_data.compute_trailing_sl("orb_30m", 210.0, 190.0, 236.0, target_pts=30.0), 224.0)
        trailed_1 = market_data.compute_trailing_sl("orb_30m", 210.0, 198.25, 237.5, target_pts=30.0)
        self.assertEqual(trailed_1, 225.5)  # max(212.0, 237.5 - 12.0) = 225.5
        self.assertEqual(market_data.compute_trailing_sl("orb_30m", 210.0, trailed_1, 229.0, target_pts=30.0), 225.5)

        # 2. Backtest checks: ORB_30M surges +27 (high 237.5) without hitting +30 (240.5), then retraces to 224 -> TRAIL_SL @ 225.5!
        today_str = "2026-12-03"
        bars = [
            {"ts": int(datetime(2026, 12, 3, 9, 15, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:15", "hhmm": "09:15", "date": today_str, "open": 185.0, "high": 195.0, "low": 182.0, "close": 190.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 3, 9, 25, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:25", "hhmm": "09:25", "date": today_str, "open": 190.0, "high": 204.5, "low": 188.0, "close": 198.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 3, 9, 45, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:45", "hhmm": "09:45", "date": today_str, "open": 198.0, "high": 211.0, "low": 198.25, "close": 209.5, "volume": 1500},
            # Entry 09:50 @ open 210 + 0.5 = 210.5 (SL=198.25, TGT=240.5). Peaks 237.5 -> SL trails to 225.5!
            {"ts": int(datetime(2026, 12, 3, 9, 50, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:50", "hhmm": "09:50", "date": today_str, "open": 210.0, "high": 237.5, "low": 206.0, "close": 234.0, "volume": 1800},
            # Next bar pulls back below 225.5 -> exits cleanly with TRAIL_SL at +15 pts profit!
            {"ts": int(datetime(2026, 12, 3, 9, 55, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:55", "hhmm": "09:55", "date": today_str, "open": 233.0, "high": 234.0, "low": 223.0, "close": 224.0, "volume": 1200},
        ]
        spot_bars = [
            {"ts": b["ts"], "time": b["time"], "hhmm": b["hhmm"], "date": today_str, "open": 25000.0 + i * 20.0, "high": 25030.0 + i * 20.0, "low": 24990.0 + i * 20.0, "close": 25020.0 + i * 20.0, "volume": 1000}
            for i, b in enumerate(bars)
        ]
        vix_bars = [{"ts": 1, "time": today_str, "date": today_str, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="60d", ttl_seconds=60: (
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
        self.assertEqual(tr["reason"], "TRAIL_SL")
        self.assertEqual(tr["exit"], 225.5)
        self.assertGreater(tr["pnl"], 1500.0)

        # 3. Live/Paper MTM Engine checks: SL updates monotonically in DB and closes with TRAIL_SL when pulled back
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "trail_mtm.db")
            db.init_db()
            created = db.create_user("trail@gammadesk.in", "Trail User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                fixed_now = datetime(2026, 12, 3, 11, 30, tzinfo=market_data.IST)
                with mock.patch.object(db, "now_ist", return_value=fixed_now):
                    engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "PAPER",
                            "broker_code": "paper",
                            "strategy_slug": "orb_30m",
                            "index_symbol": "NIFTY",
                            "strike": 25000,
                            "option_type": "CE",
                            "side": "BUY",
                            "order_type": "LIMIT",
                            "price": 210.0,
                            "lots": 2,
                            "target_pts": 30.0,
                            "sl_price": 198.25,
                        },
                    )
                    conn.commit()
                    with mock.patch.object(market_data, "is_indian_market_open", return_value=(True, "Open")), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(237.5, "angelone_ws")
                    ):
                        engine._mark_to_market_paper_positions(conn, uid)
                        conn.commit()
                    p1 = conn.execute("SELECT sl_price, peak_ltp, status FROM positions WHERE user_id = ?", (uid,)).fetchone()
                    self.assertEqual(p1["status"], "OPEN")
                    self.assertEqual(p1["peak_ltp"], 237.5)
                    self.assertEqual(p1["sl_price"], 225.5)

                    # Dip to 230.0 -> peak remains 237.5 and SL stays 225.5
                    with mock.patch.object(market_data, "is_indian_market_open", return_value=(True, "Open")), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(230.0, "angelone_ws")
                    ):
                        engine._mark_to_market_paper_positions(conn, uid)
                        conn.commit()
                    p2 = conn.execute("SELECT sl_price, peak_ltp, status FROM positions WHERE user_id = ?", (uid,)).fetchone()
                    self.assertEqual(p2["status"], "OPEN")
                    self.assertEqual(p2["peak_ltp"], 237.5)
                    self.assertEqual(p2["sl_price"], 225.5)

                    # Retrace to 224.0 -> closes cleanly with TRAIL_SL at 225.5
                    with mock.patch.object(market_data, "is_indian_market_open", return_value=(True, "Open")), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(224.0, "angelone_ws")
                    ):
                        engine._mark_to_market_paper_positions(conn, uid)
                        conn.commit()
                p3 = conn.execute(
                    "SELECT status, exit_reason, exit_price, realized_pnl FROM positions WHERE user_id = ?",
                    (uid,),
                ).fetchone()
                self.assertEqual(p3["status"], "CLOSED")
                self.assertEqual(p3["exit_reason"], "TRAIL_SL")
                self.assertEqual(p3["exit_price"], 225.5)
                self.assertGreater(p3["realized_pnl"], 1500.0)
                trail_logs = conn.execute(
                    "SELECT message FROM logs WHERE user_id = ? AND source = 'orb_30m' ORDER BY id ASC",
                    (uid,),
                ).fetchall()
                self.assertTrue(any("[TRAIL-SL]" in r["message"] for r in trail_logs))
            finally:
                conn.close()
                db.DB_PATH = orig_db

    def test_three_minute_option_resampling_backtest_and_angelone_mapping(self) -> None:
        from datetime import datetime
        from unittest import mock

        # 1. Angel One SmartAPI interval map supports THREE_MINUTE
        ao = brokers.AngelOneClient("k", "tok")
        with mock.patch.object(brokers, "_http_json", return_value=(200, {"status": True, "data": []}, 8)) as m_http:
            ao.get_candle_data("NFO", "12345", "3m", "2026-12-03 09:15", "2026-12-03 15:30")
            self.assertEqual(m_http.call_args.kwargs["body"]["interval"], "THREE_MINUTE")

        # 2. Pure 1m -> 3m IST bucketing aligns strictly on 09:15, 09:18, 09:21...
        today_str = "2026-12-03"
        bars_1m = [
            {"ts": int(datetime(2026, 12, 3, 9, 15, tzinfo=market_data.IST).timestamp()), "date": today_str, "open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0, "volume": 10},
            {"ts": int(datetime(2026, 12, 3, 9, 16, tzinfo=market_data.IST).timestamp()), "date": today_str, "open": 102.0, "high": 106.0, "low": 101.0, "close": 104.0, "volume": 15},
            {"ts": int(datetime(2026, 12, 3, 9, 17, tzinfo=market_data.IST).timestamp()), "date": today_str, "open": 104.0, "high": 105.0, "low": 98.5, "close": 103.5, "volume": 20},
            {"ts": int(datetime(2026, 12, 3, 9, 18, tzinfo=market_data.IST).timestamp()), "date": today_str, "open": 103.5, "high": 109.0, "low": 103.0, "close": 108.0, "volume": 25},
            {"ts": int(datetime(2026, 12, 3, 9, 19, tzinfo=market_data.IST).timestamp()), "date": today_str, "open": 108.0, "high": 112.0, "low": 107.0, "close": 111.0, "volume": 30},
        ]
        bars_3m = market_data.resample_candles_interval(bars_1m, target_interval="3m", range_str="1d")
        self.assertEqual(len(bars_3m), 2)
        self.assertEqual(bars_3m[0]["hhmm"], "09:15")
        self.assertEqual(bars_3m[0]["open"], 100.0)
        self.assertEqual(bars_3m[0]["high"], 106.0)
        self.assertEqual(bars_3m[0]["low"], 98.5)
        self.assertEqual(bars_3m[0]["close"], 103.5)
        self.assertEqual(bars_3m[0]["volume"], 45)
        self.assertEqual(bars_3m[1]["hhmm"], "09:18")
        self.assertEqual(bars_3m[1]["open"], 103.5)
        self.assertEqual(bars_3m[1]["high"], 112.0)
        self.assertEqual(bars_3m[1]["close"], 111.0)
        self.assertEqual(bars_3m[1]["volume"], 55)

        # 3. 3m candle closed guard advances strictly on 3-minute boundaries (09:18 IST closes 09:15 bar)
        self.assertFalse(market_data._is_candle_closed(bars_3m[0], 3, datetime(2026, 12, 3, 9, 17, 59, tzinfo=market_data.IST)))
        self.assertTrue(market_data._is_candle_closed(bars_3m[0], 3, datetime(2026, 12, 3, 9, 18, 0, tzinfo=market_data.IST)))

        # 4. 3m option chart + backtest execution preserves 3m timeframe and triggers clean breakout
        spot_3m = [
            {"ts": int(datetime(2026, 12, 3, 9, 15, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:15", "hhmm": "09:15", "date": today_str, "open": 25000.0, "high": 25020.0, "low": 24990.0, "close": 25010.0, "volume": 1000},
            {"ts": int(datetime(2026, 12, 3, 9, 18, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:18", "hhmm": "09:18", "date": today_str, "open": 25010.0, "high": 25060.0, "low": 25005.0, "close": 25055.0, "volume": 1400},
            {"ts": int(datetime(2026, 12, 3, 9, 21, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:21", "hhmm": "09:21", "date": today_str, "open": 25055.0, "high": 25120.0, "low": 25050.0, "close": 25115.0, "volume": 1800},
            {"ts": int(datetime(2026, 12, 3, 9, 24, tzinfo=market_data.IST).timestamp()), "time": f"{today_str} 09:24", "hhmm": "09:24", "date": today_str, "open": 25115.0, "high": 25125.0, "low": 25105.0, "close": 25110.0, "volume": 900},
        ]
        opt_3m = [
            {"ts": spot_3m[0]["ts"], "time": spot_3m[0]["time"], "hhmm": "09:15", "date": today_str, "open": 195.0, "high": 205.0, "low": 190.0, "close": 200.0, "volume": 1000},
            {"ts": spot_3m[1]["ts"], "time": spot_3m[1]["time"], "hhmm": "09:18", "date": today_str, "open": 200.0, "high": 212.0, "low": 198.0, "close": 210.0, "volume": 1400},
            {"ts": spot_3m[2]["ts"], "time": spot_3m[2]["time"], "hhmm": "09:21", "date": today_str, "open": 211.0, "high": 236.0, "low": 208.0, "close": 234.0, "volume": 1800},
            {"ts": spot_3m[3]["ts"], "time": spot_3m[3]["time"], "hhmm": "09:24", "date": today_str, "open": 234.0, "high": 237.0, "low": 231.0, "close": 235.0, "volume": 900},
        ]
        vix_bars = [{"ts": 1, "time": today_str, "date": today_str, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1d", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": 25110.0, "candles": spot_3m, "fetched_at": f"{today_str}T09:27:00+05:30"}
            ),
        ), mock.patch.object(
            market_data,
            "_spot_to_option_candles",
            return_value=opt_3m,
        ):
            ch_3m = market_data.get_option_ohlc_candles("NIFTY", None, "CE", interval="3m", range_str="1d")
            self.assertEqual(ch_3m["interval"], "3m")
            bt_3m = market_data.run_backtest(
                strategy_slug="orb_breakout",
                index_symbol="NIFTY",
                period="1M",
                target_pts=20.0,
                sl_pts=10.0,
                lots=2,
                slippage_pts=0.5,
                apply_on="CE",
                timeframe="3m",
            )
            self.assertEqual(bt_3m["timeframe"], "3m")
            self.assertEqual(len(bt_3m["trades"]), 1)
            self.assertEqual(bt_3m["trades"][0]["entry_time"], "09:21")
            self.assertEqual(bt_3m["trades"][0]["reason"], "TARGET")

        # 5. fetch_yahoo_chart(interval="3m", range_str="1d") builds 3m IST buckets from Yahoo 1m JSON
        import io
        import urllib.request

        t0 = int(datetime(2026, 12, 3, 9, 15, tzinfo=market_data.IST).timestamp())
        sample_1m_json = json.dumps(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {"regularMarketPrice": 25055.0, "chartPreviousClose": 24980.0},
                            "timestamp": [t0, t0 + 60, t0 + 120, t0 + 180],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [25000.0, 25010.0, 25020.0, 25030.0],
                                        "high": [25015.0, 25035.0, 25028.0, 25060.0],
                                        "low": [24995.0, 25005.0, 25012.0, 25025.0],
                                        "close": [25010.0, 25020.0, 25025.0, 25055.0],
                                        "volume": [100, 120, 140, 200],
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        ).encode("utf-8")

        class _DummyResp:
            def __init__(self, payload_bytes: bytes) -> None:
                self._buf = io.BytesIO(payload_bytes)

            def read(self) -> bytes:
                return self._buf.getvalue()

            def __enter__(self) -> "_DummyResp":
                return self

            def __exit__(self, *args) -> None:
                return None

        market_data._CACHE.clear()
        with mock.patch.object(urllib.request, "urlopen", return_value=_DummyResp(sample_1m_json)):
            y_3m = market_data.fetch_yahoo_chart("^NSEI", interval="3m", range_str="1d", ttl_seconds=60)
        self.assertEqual(len(y_3m["candles"]), 2)
        self.assertEqual(y_3m["candles"][0]["time"], "09:15")
        self.assertEqual(y_3m["candles"][0]["high"], 25035.0)
        self.assertEqual(y_3m["candles"][0]["close"], 25025.0)
        self.assertEqual(y_3m["candles"][1]["time"], "09:18")
        self.assertEqual(y_3m["candles"][1]["close"], 25055.0)
        market_data._CACHE.clear()

        # 6. Strategy settings update persists 3m timeframe in SQLite
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_db = db.DB_PATH
            db.DB_PATH = os.path.join(tmpdir, "test_3m.db")
            try:
                db.init_db()
                created = db.create_user("tf3m@gammadesk.in", "Three Min User", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    conn.execute(
                        "UPDATE strategies SET timeframe = ? WHERE user_id = ? AND slug = ?",
                        ("3m", uid, "orb_breakout"),
                    )
                    conn.commit()
                    row = conn.execute(
                        "SELECT timeframe FROM strategies WHERE user_id = ? AND slug = ?",
                        (uid, "orb_breakout"),
                    ).fetchone()
                    self.assertEqual(row["timeframe"], "3m")
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_manual_unhedged_sell_blocked_by_default(self) -> None:
        import engine

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_db = db.DB_PATH
            db.DB_PATH = os.path.join(tmpdir, "sell_guard.db")
            try:
                db.init_db()
                created = db.create_user("guard@gammadesk.in", "Guard User", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    with self.assertRaises(ValueError):
                        engine._place_order_core(
                            conn,
                            uid,
                            {
                                "mode": "PAPER",
                                "strategy_slug": "manual",
                                "index_symbol": "NIFTY",
                                "strike": 25000,
                                "option_type": "CE",
                                "side": "SELL",
                                "lots": 1,
                            },
                            enforce_market_hours=False,
                        )
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_playbook_5m_strategies_atm_indicators_signals_and_backtest(self):
        # 1. ATM strike mode & strike selection helpers
        self.assertEqual(market_data.parse_strike_mode("ATM_915", "ema9_ema20_vwap_rsi_5m"), (0, "09:15"))
        self.assertEqual(market_data.format_strike_mode(0, "09:15"), "ATM_915")
        self.assertEqual(market_data.format_strike_mode(0, "09:30"), "ATM_930")
        atm_sel = market_data.select_itm_strikes(25015.0, "NIFTY", depth=0)
        self.assertEqual(atm_sel["CE"], 25000)
        self.assertEqual(atm_sel["PE"], 25000)

        # 2. Pure indicator accuracy (RSI, SMA, Bollinger Bands, Supertrend)
        rising = [100.0 + i * 1.5 for i in range(30)]
        rsi_vals = market_data.compute_rsi_series(rising, 14)
        self.assertGreater(rsi_vals[-1], 70.0)
        sma_vals = market_data.compute_sma_series([float(x) for x in range(1, 25)], 20)
        self.assertAlmostEqual(sma_vals[-1], sum(range(5, 25)) / 20.0, places=3)

        bb_candles = [
            {
                "open": 100.0 + (0.2 if i % 2 == 0 else -0.2),
                "high": 101.0,
                "low": 99.0,
                "close": 100.0 + (0.15 if i % 2 == 0 else -0.15),
                "volume": 1000,
                "hhmm": f"10:{i % 60:02d}",
                "date": "2026-12-04",
            }
            for i in range(25)
        ]
        bb_res = market_data.compute_bollinger_bands([c["close"] for c in bb_candles], period=20, std_mult=2.0)
        self.assertGreater(bb_res["upper"][-1], bb_res["mid"][-1])
        self.assertGreater(bb_res["mid"][-1], bb_res["lower"][-1])
        self.assertGreater(bb_res["width"][-1], 0.0)

        st_candles = [
            {
                "open": 100.0 + i * 2.0,
                "high": 102.0 + i * 2.0,
                "low": 99.0 + i * 2.0,
                "close": 101.5 + i * 2.0,
                "volume": 1200,
                "hhmm": "10:00",
                "date": "2026-12-04",
            }
            for i in range(25)
        ]
        st_res = market_data.compute_supertrend_series(st_candles, period=10, multiplier=3.0)
        self.assertEqual(st_res["dir"][-1], 1)
        self.assertLess(st_res["line"][-1], st_candles[-1]["close"])

        # 3. Trailing SL progression for PLAYBOOK_5M_SLUGS
        for pb_slug in market_data.PLAYBOOK_5M_SLUGS:
            if pb_slug == "option_pdh_pdl_pullback":
                # +0.80R BE lock -> +1.05R lock -> +1.40R peak trail
                self.assertEqual(market_data.compute_trailing_sl(pb_slug, 100.0, 90.0, 107.0, risk_pts=10.0), 90.0)
                self.assertEqual(market_data.compute_trailing_sl(pb_slug, 100.0, 90.0, 108.0, risk_pts=10.0), 101.2)
                self.assertEqual(market_data.compute_trailing_sl(pb_slug, 100.0, 101.2, 110.5, risk_pts=10.0), 103.5)
                self.assertEqual(market_data.compute_trailing_sl(pb_slug, 100.0, 103.5, 115.0, risk_pts=10.0), 110.0)
            else:
                self.assertEqual(market_data.compute_trailing_sl(pb_slug, 100.0, 90.0, 105.0, risk_pts=10.0), 90.0)
                self.assertEqual(market_data.compute_trailing_sl(pb_slug, 100.0, 90.0, 111.0, risk_pts=10.0), 101.5)

        def _make_bars(specs, start_min=9 * 60 + 15, date_str="2026-12-04"):
            out = []
            for k, (o, h, l, c, v) in enumerate(specs):
                tot = start_min + k * 5
                out.append(
                    {
                        "ts": 1764820000 + k * 300,
                        "date": date_str,
                        "hhmm": f"{tot // 60:02d}:{tot % 60:02d}",
                        "time": f"{date_str} {tot // 60:02d}:{tot % 60:02d}",
                        "open": float(o),
                        "high": float(h),
                        "low": float(l),
                        "close": float(c),
                        "volume": int(v),
                    }
                )
            return out

        # Strategy 1: EMA 9/20 + VWAP + RSI > 55 (with prior pullback bar into EMA9)
        s1_prev = _make_bars([(104, 106, 102, 105, 900), (105, 106, 102, 103, 900)] * 9, start_min=14 * 60, date_str="2026-12-03")
        s1_specs = [
            (104, 107, 103, 106, 1000),  # 09:15
            (106, 108, 103, 104, 1000),  # 09:20
            (104, 109, 103, 108, 1100),  # 09:25
            (108, 110, 105, 106, 1050),  # 09:30
            (106, 112, 105, 111, 1300),  # 09:35
            (111, 113, 108, 109, 1200),  # 09:40
            (109, 115, 108, 114, 1500),  # 09:45
            (114, 116, 111, 112, 1300),  # 09:50
            (112, 115, 108, 111, 1400),  # 09:55 pullback low 108 touches EMA9
            (111, 118, 110, 117, 2200),  # 10:00 reclaim close > prior high 115 -> entry at 10:05 open
            (117, 119, 116, 118, 1100),  # 10:05 entry bar
        ]
        s1_bars = _make_bars(s1_specs)
        s1_inds = market_data.compute_option_indicators(s1_bars, s1_prev)
        sig1 = market_data.evaluate_option_strategy("ema9_ema20_vwap_rsi_5m", s1_bars, len(s1_bars) - 1, s1_inds)
        self.assertIsNotNone(sig1)
        self.assertEqual(sig1["entry_at"], "open")
        self.assertGreater(sig1["target_price"], s1_bars[-1]["open"])
        self.assertLess(sig1["sl_price"], s1_bars[-1]["open"])

        # Strategy 3: Option Premium ORB + Retest (09:15-09:30 OR high 120, breakout, retest & reclaim)
        s3_prev = _make_bars([(100, 104, 98, 102, 1000) for _ in range(20)], start_min=13 * 60, date_str="2026-12-03")
        s3_specs = [
            (110, 118, 109, 116, 1200),  # 09:15 OR1
            (116, 120, 114, 117, 1300),  # 09:20 OR2 (ORH = 120)
            (117, 119, 115, 118, 1100),  # 09:25 OR3
            (118, 125, 117, 124, 2100),  # 09:30 breakout close 124 > 120
            (124, 125, 119.5, 121.5, 1500),  # 09:35 retest touches near 120 (low 119.5), closes > ORH*0.995
            (121.5, 128, 121, 127, 2300),  # 09:40 reclaim close > prior high 125 -> entry 09:45
            (127, 129, 126, 128, 1200),  # 09:45 entry bar
        ]
        s3_bars = _make_bars(s3_specs)
        s3_inds = market_data.compute_option_indicators(s3_bars, s3_prev)
        self.assertAlmostEqual(s3_inds["option_or_high"], 120.0, places=2)
        sig3 = market_data.evaluate_option_strategy("option_orb_retest_5m", s3_bars, len(s3_bars) - 1, s3_inds)
        self.assertIsNotNone(sig3)
        self.assertEqual(sig3["entry_at"], "open")

        # Strategy 4: Supertrend + EMA20 + RSI > 55
        s4_prev = _make_bars([(125 - i * 0.8, 127 - i * 0.8, 122 - i * 0.8, 123 - i * 0.8, 1000) for i in range(25)], start_min=13 * 60, date_str="2026-12-03")
        s4_specs = [
            (108, 110, 106, 109, 900),   # 09:15
            (109, 111, 107, 110, 950),   # 09:20
            (110, 112, 108, 111, 1100),  # 09:25
            (111, 114, 109, 113, 1500),  # 09:30
            (113, 117, 111, 116, 1800),  # 09:35
            (116, 121, 114, 120, 2200),  # 09:40
            (117, 118, 111, 114, 1500),  # 09:45 pullback touches EMA20
            (114, 123, 113, 122, 2500),  # 09:50 green confirmation (> 118 high, flips Supertrend +1)
            (122, 125, 121, 124, 1400),  # 09:55 entry bar (122 - 109 = 13 <= 15)
        ]
        s4_bars = _make_bars(s4_specs)
        s4_inds = market_data.compute_option_indicators(s4_bars, s4_prev)
        sig4 = market_data.evaluate_option_strategy("supertrend_ema_rsi_5m", s4_bars, len(s4_bars) - 1, s4_inds)
        self.assertIsNotNone(sig4)
        self.assertEqual(sig4["entry_at"], "open")

        # Strategy 5: Spot PDH/PDL Retest + Option VWAP/RSI (test Page 12 correction: Spot PDL breakdown + PE chart bullish)
        spot_prev = _make_bars([(25050, 25100, 25000, 25040, 5000) for _ in range(15)], start_min=14 * 60, date_str="2026-12-03")
        # Spot PDL = 25000; spot breaks below 25000, retests 25000 from underside, stays < Spot VWAP & Spot RSI < 45
        spot_specs = [
            (25030, 25040, 25010, 25020, 4000),  # 09:15
            (25020, 25030, 25005, 25015, 4100),  # 09:20
            (25015, 25025, 25002, 25010, 4200),  # 09:25
            (25010, 25015, 24970, 24975, 5500),  # 09:30 breakdown close < 25000
            (24975, 25002, 24965, 24970, 5000),  # 09:35 retests PDL 25000 (high 25002), closes 24970 <= PDL
            (24970, 24980, 24940, 24945, 5200),  # 09:40 continues down (< Spot VWAP, Spot RSI < 45)
            (24945, 24950, 24930, 24935, 3000),  # 09:45 next bar open
        ]
        spot_bars = _make_bars(spot_specs)
        # Meanwhile PE option premium chart ITSELF is bullish (EMA9 > EMA20, Close > VWAP, RSI > 55, breakout)
        pe_prev = _make_bars([(100, 102, 98, 99, 1000) for _ in range(15)], start_min=14 * 60, date_str="2026-12-03")
        pe_specs = [
            (103, 105, 102, 104, 1100),  # 09:15
            (104, 108, 103, 107, 1200),  # 09:20
            (107, 111, 106, 110, 1300),  # 09:25
            (110, 116, 109, 115, 1600),  # 09:30
            (115, 118, 113, 116, 1700),  # 09:35
            (116, 123, 115, 122, 2300),  # 09:40 bullish close > prior high 118
            (122, 125, 121, 124, 1400),  # 09:45 entry bar
        ]
        pe_bars = _make_bars(pe_specs)
        s5_inds = market_data.compute_option_indicators(pe_bars, pe_prev, spot_candles=spot_bars, prev_spot_candles=spot_prev)
        sig5 = market_data.evaluate_option_strategy(
            "pdh_pdl_retest_5m",
            pe_bars,
            len(pe_bars) - 1,
            s5_inds,
            params={"option_type": "PE"},
        )
        self.assertIsNotNone(sig5)
        self.assertEqual(sig5["option_type"], "PE")
        self.assertGreater(sig5["target_price"], pe_bars[-1]["open"])

        # Cutoff enforcement (>= 14:30 IST blocked)
        late_bars = _make_bars(s1_specs, start_min=13 * 60 + 50)  # last bar is 14:40
        late_inds = market_data.compute_option_indicators(late_bars, s1_prev)
        self.assertIsNone(
            market_data.evaluate_option_strategy("ema9_ema20_vwap_rsi_5m", late_bars, len(late_bars) - 1, late_inds)
        )

        # 4. End-to-end synthetic run_backtest smoke check on option_orb_retest_5m with ATM_915
        sess1_spot = _make_bars(
            [(25000 + i * 3, 25015 + i * 3, 24995 + i * 3, 25010 + i * 3, 4000) for i in range(40)],
            start_min=9 * 60 + 15,
            date_str="2026-12-03",
        )
        for bar in sess1_spot:
            bar["ts"] -= 86400
        sess2_spot = _make_bars(
            [
                (25120, 25135, 25115, 25130, 4200),  # 09:15
                (25130, 25140, 25122, 25132, 4300),  # 09:20
                (25132, 25138, 25124, 25134, 4100),  # 09:25
                (25134, 25180, 25132, 25175, 5500),  # 09:30 spot rally
                (25175, 25178, 25136, 25150, 4800),  # 09:35 pullback
                (25150, 25210, 25148, 25205, 6200),  # 09:40 reclaim
                (25205, 25250, 25200, 25245, 5000),  # 09:45 follow-through
                (25245, 25285, 25240, 25280, 4800),  # 09:50
                (25280, 25310, 25275, 25305, 4600),  # 09:55
            ],
            start_min=9 * 60 + 15,
            date_str="2026-12-04",
        )
        vix_bars = [{"ts": 1764733600, "time": "2026-12-03", "date": "2026-12-03", "open": 14.5, "high": 14.5, "low": 14.5, "close": 14.5, "volume": 0}]
        spot_all = sess1_spot + sess2_spot
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="1mo", ttl_seconds=60: (
                {"price": 14.5, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_all[-1]["close"], "candles": spot_all}
            ),
        ):
            bt = market_data.run_backtest(
                strategy_slug="option_orb_retest_5m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=0.0,
                sl_pts=0.0,
                lots=1,
                timeframe="5m",
                strike_mode="ATM_915",
                no_trade_start="14:30",
                no_trade_end="15:30",
                force_exit_time="15:15",
            )
        self.assertEqual(bt["strategy_slug"], "option_orb_retest_5m")
        self.assertEqual(bt["itm_depth"], 0)
        self.assertEqual(bt["strike_mode"], "ATM_915")
        self.assertEqual(bt["timeframe"], "5m")
        self.assertIn("option_or_high", bt["replay_indicators"])

    def test_option_pdh_pdl_pullback_all_setups_filters_and_trailing_sl(self):
        def _make_bars(specs, start_min=9 * 60 + 15, date_str="2026-12-04"):
            out = []
            for k, (o, h, l, c, v) in enumerate(specs):
                tot = start_min + k * 5
                out.append(
                    {
                        "ts": 1764820000 + k * 300,
                        "date": date_str,
                        "hhmm": f"{tot // 60:02d}:{tot % 60:02d}",
                        "time": f"{date_str} {tot // 60:02d}:{tot % 60:02d}",
                        "open": float(o),
                        "high": float(h),
                        "low": float(l),
                        "close": float(c),
                        "volume": int(v),
                    }
                )
            return out

        # Previous day option bars: PDL = 100.0, PDH = 120.0
        prev_opt = _make_bars(
            [
                (112, 120.0, 108.0, 114, 1000),
                (114, 115.0, 105.0, 106, 1000),
            ]
            + [
                (102, 104.0, 100.0, 101.5, 1000),
                (101.5, 103.0, 100.0, 102.0, 1000),
            ]
            * 9,
            start_min=13 * 60 + 30,
            date_str="2026-12-03",
        )

        # Setup 1: PDL Support Bounce on CE chart (tests PDL=100 support without breakdown + bullish reclaim above EMA9>20, VWAP & RSI 55..70)
        s1_specs = [
            (102.0, 103.5, 100.2, 101.8, 1000),  # 09:15 touch PDL=100
            (101.8, 104.2, 101.0, 103.8, 1100),  # 09:20
            (103.8, 106.0, 103.0, 105.5, 1300),  # 09:25
            (105.5, 107.8, 104.8, 107.2, 1500),  # 09:30
            (107.2, 108.8, 106.2, 108.2, 1600),  # 09:35 hold above EMA/VWAP
            (108.2, 112.0, 107.8, 111.5, 2200),  # 09:40 bullish confirmation > prior high 108.8
            (111.5, 113.5, 111.0, 113.0, 1400),  # 09:45 next open entry
        ]
        s1_bars = _make_bars(s1_specs)
        s1_inds = market_data.compute_option_indicators(s1_bars, prev_opt)
        self.assertAlmostEqual(s1_inds["pdh"], 120.0, places=2)
        self.assertAlmostEqual(s1_inds["pdl"], 100.0, places=2)
        sig1 = market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s1_bars, len(s1_bars) - 1, s1_inds)
        self.assertIsNotNone(sig1)
        self.assertIn("PDL (100.00) Support Bounce", sig1["reason"])
        self.assertEqual(sig1["entry_at"], "open")
        entry1 = s1_bars[-1]["open"]
        risk1 = round(entry1 - sig1["sl_price"], 2)
        self.assertLessEqual(risk1, 12.0)
        self.assertAlmostEqual(sig1["target_price"], round(entry1 + 2.0 * risk1, 2), places=2)

        # Setup 2: PDL Breakout + Retest on PE chart (starts below PDL=100 -> breaks >100 with Vol>=SMA20 -> pulls back holding PDL -> bullish confirm)
        s2_specs = [
            (98.5, 99.6, 98.0, 99.2, 1000),     # 09:15 open below PDL 100
            (99.2, 100.2, 98.8, 99.8, 1050),    # 09:20
            (99.8, 100.4, 99.4, 99.9, 1100),    # 09:25 still <= PDL 100
            (99.9, 106.2, 99.7, 105.8, 2200),   # 09:30 bullish breakout close > PDL 100 with strong vol
            (105.8, 106.2, 100.8, 104.2, 1300), # 09:35 pullback/retest toward PDL without closing below
            (104.2, 111.0, 103.8, 110.5, 2400), # 09:40 bullish reclaim > prior high 106.2
            (110.5, 112.5, 110.0, 112.0, 1300), # 09:45 next open entry
        ]
        s2_bars = _make_bars(s2_specs)
        s2_inds = market_data.compute_option_indicators(s2_bars, prev_opt)
        sig2 = market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s2_bars, len(s2_bars) - 1, s2_inds)
        self.assertIsNotNone(sig2)
        self.assertIn("PDL (100.00) Breakout + Retest", sig2["reason"])
        self.assertAlmostEqual(sig2["target_price"] - s2_bars[-1]["open"], 2.0 * (s2_bars[-1]["open"] - sig2["sl_price"]), places=2)

        # Setup 3: PDH Breakout + Retest on CE chart (breaks > PDH=120 with Vol>=SMA20 -> pulls back holding >= PDH -> bullish confirm)
        prev_opt_pdh = _make_bars(
            [
                (105, 108.0, 100.0, 107, 1000),
                (107, 112.0, 106.0, 111, 1000),
                (111, 115.0, 110.0, 114, 1000),
                (114, 118.0, 113.0, 116, 1000),
                (116, 120.0, 115.0, 118, 1000),
            ]
            * 3
            + [(117, 119.5, 115.0, 117, 1000)] * 4,
            start_min=13 * 60 + 30,
            date_str="2026-12-03",
        )
        s3_specs = [
            (116.0, 118.0, 115.0, 117.5, 1000), # 09:15
            (117.5, 119.5, 117.0, 118.8, 1050), # 09:20
            (118.8, 120.2, 118.0, 119.6, 1100), # 09:25
            (119.6, 124.5, 119.2, 124.0, 2400), # 09:30 bullish close > PDH 120 with high vol
            (124.0, 124.5, 120.5, 122.0, 1400), # 09:35 pullback to PDH holding > 120
            (122.0, 127.5, 121.5, 127.0, 2500), # 09:40 bullish confirmation > 124.5
            (127.0, 129.0, 126.5, 128.5, 1400), # 09:45 next open entry
        ]
        s3_bars = _make_bars(s3_specs)
        s3_inds = market_data.compute_option_indicators(s3_bars, prev_opt_pdh)
        sig3 = market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s3_bars, len(s3_bars) - 1, s3_inds)
        self.assertIsNotNone(sig3)
        self.assertIn("PDH (120.00) Breakout + Retest", sig3["reason"])

        # Precision filter checks: Close <= VWAP, overbought RSI > 70, weak RSI < 55, and EMA9 < EMA20 all rejected
        bad_vwap_inds = {**s3_inds, "vwap": [200.0 for _ in s3_inds["vwap"]]}
        self.assertIsNone(market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s3_bars, len(s3_bars) - 1, bad_vwap_inds))
        bad_rsi_hi = {**s3_inds, "rsi14": [74.0 for _ in s3_inds["rsi14"]]}
        self.assertIsNone(market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s3_bars, len(s3_bars) - 1, bad_rsi_hi))
        bad_rsi_lo = {**s3_inds, "rsi14": [51.0 for _ in s3_inds["rsi14"]]}
        self.assertIsNone(market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s3_bars, len(s3_bars) - 1, bad_rsi_lo))
        bad_ema_inds = {**s3_inds, "ema9": [90.0 for _ in s3_inds["ema9"]]}
        self.assertIsNone(market_data.evaluate_option_strategy("option_pdh_pdl_pullback", s3_bars, len(s3_bars) - 1, bad_ema_inds))

        # Tight proportional SL cap & 1:2 R:R helper verification
        t_px, sl_px, r_pts = market_data.resolve_playbook_risk_targets(
            126.0, 100.0, atr14=10.0, r_multiple=2.0, max_risk_cap=12.0
        )
        self.assertEqual(r_pts, 12.0)
        self.assertEqual(sl_px, 114.0)
        self.assertEqual(t_px, 150.0)

    def test_custom_python_option_pdh_pdl_pullback_script(self):
        custom_py = '''# option_pdh_pdl_pullback.py — Direct CE & PE Option Chart Pullback + VWAP + RSI + Trailing SL
def evaluate_signal(option_candles, indicators, params):
    if not option_candles or len(option_candles) < 6:
        return None
    p_idx = len(option_candles) - 2
    prev = option_candles[p_idx]
    bprev = option_candles[p_idx - 1]
    cur = option_candles[-1]

    hhmm = str(cur.get("hhmm") or prev.get("hhmm") or "")
    if hhmm and (hhmm < "09:30" or hhmm >= "14:30"):
        return None

    pdh = indicators.get("pdh")
    pdl = indicators.get("pdl")
    if not pdh or not pdl or float(pdh) <= float(pdl):
        return None
    pdh_v = float(pdh)
    pdl_v = float(pdl)

    vwap = indicators.get("vwap") or []
    rsi14 = indicators.get("rsi14") or []
    ema9 = indicators.get("ema9") or []
    ema20 = indicators.get("ema20") or indicators.get("ema21") or []
    vol_sma20 = indicators.get("vol_sma20") or []
    if min(len(vwap), len(rsi14), len(ema9), len(ema20)) <= p_idx or p_idx < 4:
        return None

    # Local ATR14 fallback if not supplied
    atr_val = indicators.get("atr14")
    if atr_val and float(atr_val) > 0:
        atr_p = max(4.0, float(atr_val))
    else:
        trs = []
        s_i = max(1, p_idx - 13)
        for k in range(s_i, p_idx + 1):
            c_k = option_candles[k]
            c_prev = float(option_candles[k - 1]["close"])
            tr = max(
                float(c_k["high"]) - float(c_k["low"]),
                abs(float(c_k["high"]) - c_prev),
                abs(float(c_k["low"]) - c_prev),
            )
            trs.append(tr)
        atr_p = max(4.0, sum(trs) / len(trs)) if trs else 10.0

    # Local 20-bar Volume SMA helper when vol_sma20 is unavailable
    def _vol_avg(bar_k):
        if len(vol_sma20) > bar_k and float(vol_sma20[bar_k]) > 0:
            return float(vol_sma20[bar_k])
        v_start = max(0, bar_k - 19)
        vols = [float(option_candles[j].get("volume") or 0.0) for j in range(v_start, bar_k + 1)]
        return (sum(vols) / len(vols)) if vols else 0.0

    p_range = float(prev["high"]) - float(prev["low"])
    if p_range > 2.2 * atr_p:
        return None

    cross_w = max(1, p_idx - 7)
    crosses = sum(
        1
        for k in range(cross_w, p_idx + 1)
        if (float(ema9[k]) > float(ema20[k])) != (float(ema9[k - 1]) > float(ema20[k - 1]))
    )
    if crosses >= 3:
        return None

    vw = float(vwap[p_idx])
    r_val = float(rsi14[p_idx])
    r_prev = float(rsi14[p_idx - 1])
    e9 = float(ema9[p_idx])
    e20 = float(ema20[p_idx])
    e9_prev = float(ema9[p_idx - 1])
    p_close = float(prev["close"])
    p_open = float(prev["open"])

    if not (
        p_close > vw
        and e9 > e20
        and e9 > e9_prev
        and 55.0 <= r_val <= 70.0
        and r_val > r_prev
        and p_close > p_open
        and p_close > float(bprev["high"])
    ):
        return None

    win_lo_rec = min(float(c["low"]) for c in option_candles[max(0, p_idx - 2) : p_idx + 1])
    win_lo_ear = min(float(c["low"]) for c in option_candles[max(0, p_idx - 6) : max(1, p_idx - 2)])
    if win_lo_rec < win_lo_ear * 0.996:
        return None

    setup_label = ""
    swing_lo = None
    lb_start = max(0, p_idx - 8)

    # Setup 3: PDH Breakout + Retest
    pdh_bo = [
        k
        for k in range(lb_start, p_idx)
        if float(option_candles[k]["close"]) > pdh_v
        and float(option_candles[k]["close"]) > float(option_candles[k]["open"])
        and (k == 0 or float(option_candles[k - 1]["close"]) <= pdh_v * 1.004)
        and float(option_candles[k].get("volume") or 0.0) >= _vol_avg(k)
    ]
    if pdh_bo:
        bo_k = pdh_bo[-1]
        retest_bars = option_candles[bo_k + 1 : p_idx + 1]
        if (
            retest_bars
            and any(float(b["low"]) <= pdh_v * 1.018 for b in retest_bars)
            and all(float(b["close"]) >= pdh_v * 0.994 for b in retest_bars)
            and p_close > pdh_v
        ):
            setup_label = f"PDH ({pdh_v:.2f}) Breakout + Retest"
            swing_lo = min(float(b["low"]) for b in retest_bars) - 0.05 * atr_p

    # Setup 2: PDL Breakout + Retest
    if not setup_label:
        pdl_bo = [
            k
            for k in range(lb_start, p_idx)
            if float(option_candles[k]["close"]) > pdl_v
            and float(option_candles[k]["close"]) > float(option_candles[k]["open"])
            and (k == 0 or float(option_candles[k - 1]["close"]) <= pdl_v * 1.004)
            and float(option_candles[k].get("volume") or 0.0) >= _vol_avg(k)
        ]
        if pdl_bo:
            bo_k = pdl_bo[-1]
            retest_bars = option_candles[bo_k + 1 : p_idx + 1]
            if (
                retest_bars
                and any(float(b["low"]) <= pdl_v * 1.018 for b in retest_bars)
                and all(float(b["close"]) >= pdl_v * 0.994 for b in retest_bars)
                and p_close > pdl_v
                and p_close < pdh_v * 1.01
            ):
                setup_label = f"PDL ({pdl_v:.2f}) Breakout + Retest"
                swing_lo = min(float(b["low"]) for b in retest_bars) - 0.05 * atr_p

    # Setup 1: PDL Support Bounce
    if not setup_label:
        sb_bars = option_candles[max(0, p_idx - 5) : p_idx + 1]
        deep_break = any(float(b["close"]) < pdl_v * 0.99 for b in sb_bars)
        if (
            sb_bars
            and not deep_break
            and any(float(b["low"]) <= pdl_v * 1.015 for b in sb_bars)
            and p_close > pdl_v
        ):
            setup_label = f"PDL ({pdl_v:.2f}) Support Bounce"
            swing_lo = min(float(b["low"]) for b in sb_bars) - 0.05 * atr_p

    if not setup_label or swing_lo is None:
        return None

    entry_ref = float(cur.get("open") or p_close)
    if (entry_ref - swing_lo) > max(15.0, min(entry_ref * 0.22, 2.4 * atr_p)):
        return None

    # Tight proportional risk cap & 1:2 Risk:Reward target
    min_risk = max(3.0, round(0.40 * atr_p, 2))
    risk_cap = round(max(8.0, min(entry_ref * 0.075, 1.4 * atr_p)), 2)
    max_risk = max(min_risk, min(risk_cap, round(min(entry_ref * 0.18, 1.8 * atr_p), 2)))
    raw_risk = entry_ref - swing_lo
    clamped_risk = min(max_risk, max(min_risk, raw_risk))
    sl_p = round(max(0.05, entry_ref - clamped_risk), 2)
    r_pts = round(max(1.0, entry_ref - sl_p), 2)
    tgt_p = round(entry_ref + 2.0 * r_pts, 2)

    return {
        "side": "BUY",
        "entry_at": "open",
        "sl_price": sl_p,
        "target_price": tgt_p,
        "risk_pts": r_pts,
        "trail_mode": "option_pdh_pdl_pullback",
        "reason": f"{setup_label} · EMA9>20 · Opt > VWAP ({vw:.2f}) · RSI {r_val:.1f} · SL {sl_p:.2f} (-{r_pts:.1f}) · 1:2R {tgt_p:.2f}",
        "strength": (p_close - vw) + max(0.0, r_val - 55.0) * 0.4 + (3.0 if "PDH" in setup_label else 1.5),
    }
'''
        def _make_bars(specs, start_min=9 * 60 + 15, date_str="2026-12-04"):
            out = []
            for k, (o, h, l, c, v) in enumerate(specs):
                tot = start_min + k * 5
                out.append(
                    {
                        "ts": 1764820000 + k * 300,
                        "date": date_str,
                        "hhmm": f"{tot // 60:02d}:{tot % 60:02d}",
                        "time": f"{date_str} {tot // 60:02d}:{tot % 60:02d}",
                        "open": float(o),
                        "high": float(h),
                        "low": float(l),
                        "close": float(c),
                        "volume": int(v),
                    }
                )
            return out

        prev_opt = _make_bars(
            [(112, 120.0, 108.0, 114, 1000), (114, 115.0, 105.0, 106, 1000)]
            + [(102, 104.0, 100.0, 101.5, 1000), (101.5, 103.0, 100.0, 102.0, 1000)] * 9,
            start_min=13 * 60 + 30,
            date_str="2026-12-03",
        )
        s1_bars = _make_bars(
            [
                (102.0, 103.5, 100.2, 101.8, 1000),
                (101.8, 104.2, 101.0, 103.8, 1100),
                (103.8, 106.0, 103.0, 105.5, 1300),
                (105.5, 107.8, 104.8, 107.2, 1500),
                (107.2, 108.8, 106.2, 108.2, 1600),
                (108.2, 112.0, 107.8, 111.5, 2200),
                (111.5, 113.5, 111.0, 113.0, 1400),
            ]
        )
        s1_inds = market_data.compute_option_indicators(s1_bars, prev_opt)
        sig_custom = market_data.evaluate_option_strategy(
            "custom_uploaded_pdh_pdl_pullback",
            s1_bars,
            len(s1_bars) - 1,
            s1_inds,
            code_text=custom_py,
            params={"timeframe": "5m"},
        )
        self.assertIsNotNone(sig_custom)
        self.assertEqual(sig_custom["trail_mode"], "option_pdh_pdl_pullback")
        self.assertIn("PDL (100.00) Support Bounce", sig_custom["reason"])
        # Compare custom trailing SL progression against built-in option_pdh_pdl_pullback
        trailed = market_data.compute_trailing_sl(
            "custom_uploaded_pdh_pdl_pullback",
            entry_price=111.5,
            current_sl=sig_custom["sl_price"],
            peak_price=111.5 + 1.05 * sig_custom["risk_pts"],
            risk_pts=sig_custom["risk_pts"],
            trail_mode=sig_custom["trail_mode"],
        )
        self.assertGreater(trailed, 111.5)

    def test_dashboard_current_day_only_and_pnl_past_plus_current_history(self) -> None:
        from http.server import ThreadingHTTPServer

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "dash_pnl_scope.db")
            try:
                db.init_db()
                created = db.create_user("scope@gammadesk.in", "Scope User", "Secret123!")
                uid = created["user"]["id"]
                token = created["token"]
                today_str = db.now_ist().strftime("%Y-%m-%d")
                ts_now = db.now_ist_iso()

                conn = db.get_conn()
                try:
                    # Seed a past session CLOSED trade on active strategy, a past session archived Renko trade,
                    # a stale prior-day OPEN trade, and a today trade (OPEN + CLOSED).
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, exit_price, exit_time, exit_reason, realized_pnl, status, session_date, created_at)
                        VALUES
                        (?, 'orb_30m', 'paper', 'PAPER', 'NIFTY 25900 CE', 'NIFTY', 25900, 'CE', 130, 180.0, 210.0, 160.0, 210.0, '09:50', 210.0, '10:30', 'TARGET', 3840.0, 'CLOSED', '2026-12-08', ?),
                        (?, 'renko_3_10_block_size', 'paper', 'PAPER', 'NIFTY 25950 PE', 'NIFTY', 25950, 'PE', 130, 182.31, 0.0, 0.0, 204.33, '10:06', 204.33, '10:35', 'TARGET', 2863.0, 'CLOSED', '2026-12-08', ?),
                        (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25850 PE', 'NIFTY', 25850, 'PE', 130, 190.0, 210.0, 180.0, 195.0, '10:15', 0.0, '', '', 0.0, 'OPEN', '2026-12-08', ?),
                        (?, 'pdh_pdl_retest_5m', 'paper', 'PAPER', 'NIFTY 25950 PE', 'NIFTY', 25950, 'PE', 65, 205.9, 238.5, 185.0, 238.5, '13:10', 238.5, '13:53', 'TARGET', 2044.0, 'CLOSED', ?, ?)
                        """,
                        (uid, ts_now, uid, ts_now, uid, ts_now, uid, today_str, ts_now),
                    )
                    conn.commit()
                finally:
                    conn.close()

                srv = ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    def get_json(path: str):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            headers={"Authorization": f"Bearer {token}"},
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))

                    st_dash, dash = get_json("/api/dashboard")
                    self.assertEqual(st_dash, 200)
                    self.assertEqual(dash["session_date"], today_str)
                    self.assertEqual(len(dash["positions"]), 1)
                    self.assertEqual(dash["positions"][0]["session_date"], today_str)
                    self.assertEqual(dash["positions"][0]["strategy_slug"], "pdh_pdl_retest_5m")
                    # Stale prior-day OPEN row must NOT pollute Today's KPIs
                    self.assertEqual(dash["kpis"]["open_count"], 0)
                    self.assertEqual(dash["kpis"]["capital_deployed"], 0.0)
                    self.assertEqual(dash["kpis"]["trades_total"], 1)
                    # Active strategies must not include any Renko strategy
                    self.assertFalse(any("renko" in s["slug"] for s in dash["strategies"]))

                    st_pnl, pnl = get_json("/api/analytics/pnl")
                    self.assertEqual(st_pnl, 200)
                    self.assertEqual(pnl["session_date"], today_str)
                    # P&L tab keeps all past & current active-strategy positions, but NEVER shows removed Renko/archived reports or records
                    self.assertEqual(len(pnl["all_positions"]), 3)
                    self.assertFalse(any(p["strategy_slug"] == "renko_3_10_block_size" for p in pnl["all_positions"]))
                    self.assertTrue(any(p["session_date"] == "2026-12-08" for p in pnl["all_positions"]))
                    self.assertTrue(any(p["session_date"] == today_str for p in pnl["all_positions"]))
                    self.assertIsNone(next((r for r in pnl["strategy_reports"] if r["slug"] == "renko_3_10_block_size"), None))
                    self.assertFalse(any(r.get("mode") == "ARCHIVED" for r in pnl["strategy_reports"]))

                    with self.assertRaises(urllib.error.HTTPError) as rep_ctx:
                        get_json("/api/strategies/renko_3_10_block_size/report")
                    self.assertEqual(rep_ctx.exception.code, 404)
                    rep_ctx.exception.close()
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                db.DB_PATH = orig_db

    def test_live_paper_dual_execution_and_per_mode_isolation(self) -> None:
        from unittest import mock
        import engine

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "live_paper_dual.db")
            try:
                db.init_db()
                created = db.create_user("dual@gammadesk.in", "Dual Trader", "Secret123!")
                uid = created["user"]["id"]
                today_str = db.now_ist().strftime("%Y-%m-%d")
                ts_now = db.now_ist_iso()

                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = 'ang_k', client_id = 'A1', access_token = 'ang_tok', last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (ts_now, uid),
                    )
                    conn.execute("UPDATE strategies SET mode = 'PAUSED' WHERE user_id = ?", (uid,))
                    conn.execute(
                        "UPDATE strategies SET mode = 'LIVE_PAPER', max_trades_per_day = 2, max_daily_loss = 2600.0 WHERE user_id = ? AND slug = 'orb_breakout'",
                        (uid,),
                    )
                    conn.commit()

                    tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "lp_master.json"))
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
                    snap = {"tickers": {"NIFTY": {"price": 24350.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}
                    fake_scan = {
                        "triggered": True,
                        "chosen": {
                            "strike": 24350,
                            "option_type": "CE",
                            "contract_symbol": "NIFTY 24350 CE",
                            "ltp": 150.0,
                            "reason": "09:15 High Breakout",
                        },
                    }
                    broker_calls = []

                    def fake_place(self_client, exch, tsym, tok, side, qty, order_type, price=0.0, product_type="INTRADAY"):
                        broker_calls.append((side, qty, order_type, price))
                        return {"order_id": f"LIVE_OID_{len(broker_calls)}", "latency_ms": 15}

                    with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                        brokers.AngelOneClient, "place_order", fake_place
                    ), mock.patch.object(
                        market_data, "get_live_market_snapshot", return_value=snap
                    ), mock.patch.object(
                        market_data, "scan_live_option_signals", return_value=fake_scan
                    ), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(150.0, "angelone_rest")
                    ):
                        placed1 = engine._run_auto_engine_cycle(conn, uid, "09:30", today_str, True)

                    self.assertEqual(placed1, 2)
                    self.assertEqual(len(broker_calls), 1)
                    rows = conn.execute(
                        "SELECT id, mode, status FROM positions WHERE user_id = ? AND strategy_slug = 'orb_breakout' ORDER BY mode",
                        (uid,),
                    ).fetchall()
                    self.assertEqual([r["mode"] for r in rows], ["LIVE", "PAPER"])
                    self.assertTrue(all(r["status"] == "OPEN" for r in rows))

                    # Both hit SL (-1300 each, below 2600 max_daily_loss) -> both eligible for Trade #2
                    conn.execute(
                        "UPDATE positions SET status = 'CLOSED', exit_reason = 'SL', realized_pnl = -1300.0 WHERE user_id = ?",
                        (uid,),
                    )
                    conn.commit()
                    with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                        brokers.AngelOneClient, "place_order", fake_place
                    ), mock.patch.object(
                        market_data, "get_live_market_snapshot", return_value=snap
                    ), mock.patch.object(
                        market_data, "scan_live_option_signals", return_value=fake_scan
                    ), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(150.0, "angelone_rest")
                    ):
                        placed2 = engine._run_auto_engine_cycle(conn, uid, "09:40", today_str, True)
                    self.assertEqual(placed2, 2)

                    # Delete Trade #2 and test per-mode MAX_DAILY_LOSS isolation on the 2nd trade slot:
                    # LIVE hit -2800 (>= 2600 cap -> blocked), PAPER hit -600 (< 2600 cap -> allowed!)
                    conn.execute(
                        "DELETE FROM positions WHERE user_id = ? AND id NOT IN (SELECT MIN(id) FROM positions WHERE user_id = ? GROUP BY mode)",
                        (uid, uid),
                    )
                    conn.execute(
                        "UPDATE positions SET status = 'CLOSED', exit_reason = 'SL', realized_pnl = -2800.0 WHERE user_id = ? AND mode = 'LIVE'",
                        (uid,),
                    )
                    conn.execute(
                        "UPDATE positions SET status = 'CLOSED', exit_reason = 'SL', realized_pnl = -600.0 WHERE user_id = ? AND mode = 'PAPER'",
                        (uid,),
                    )
                    conn.commit()
                    broker_calls.clear()
                    with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                        brokers.AngelOneClient, "place_order", fake_place
                    ), mock.patch.object(
                        market_data, "get_live_market_snapshot", return_value=snap
                    ), mock.patch.object(
                        market_data, "scan_live_option_signals", return_value=fake_scan
                    ), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(150.0, "angelone_rest")
                    ):
                        placed3 = engine._run_auto_engine_cycle(conn, uid, "09:50", today_str, True)
                    self.assertEqual(placed3, 1)
                    self.assertEqual(len(broker_calls), 0)
                    open_modes = [
                        r["mode"]
                        for r in conn.execute("SELECT mode FROM positions WHERE user_id = ? AND status = 'OPEN'", (uid,)).fetchall()
                    ]
                    self.assertEqual(open_modes, ["PAPER"])
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_force_execute_on_live_paper_only_places_paper(self) -> None:
        from unittest import mock
        import engine

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "force_paper.db")
            try:
                db.init_db()
                created = db.create_user("force@gammadesk.in", "Force User", "Secret123!")
                uid = created["user"]["id"]
                ts_now = db.now_ist_iso()

                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = 'ang_k', client_id = 'A1', access_token = 'ang_tok', last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (ts_now, uid),
                    )
                    conn.execute(
                        "UPDATE strategies SET mode = 'LIVE_PAPER' WHERE user_id = ? AND slug = 'orb_breakout'",
                        (uid,),
                    )
                    conn.commit()
                    snap = {"tickers": {"NIFTY": {"price": 24350.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}
                    fake_scan = {
                        "triggered": True,
                        "chosen": {
                            "strike": 24350,
                            "option_type": "CE",
                            "contract_symbol": "NIFTY 24350 CE",
                            "ltp": 150.0,
                            "reason": "Paper validation entry on ITM1 CE",
                        },
                    }
                    with mock.patch.object(
                        market_data, "is_indian_market_open", return_value=(True, "Market open · NSE/BSE F&O live")
                    ), mock.patch.object(
                        market_data, "get_live_market_snapshot", return_value=snap
                    ), mock.patch.object(
                        market_data, "scan_live_option_signals", return_value=fake_scan
                    ), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(150.0, "angelone_rest")
                    ), mock.patch.object(
                        brokers.AngelOneClient,
                        "place_order",
                        side_effect=AssertionError("force_execute must NEVER call live broker place_order"),
                    ):
                        code, res = engine._execute_strategy_scan(conn, uid, "orb_breakout", {"force_execute": True})
                    self.assertEqual(code, 200)
                    self.assertTrue(res["triggered"])
                    self.assertEqual(res.get("modes_executed"), ["PAPER"])
                    modes = [r["mode"] for r in conn.execute("SELECT mode FROM positions WHERE user_id = ?", (uid,)).fetchall()]
                    self.assertEqual(modes, ["PAPER"])
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_live_exit_failure_keeps_position_open_for_retry(self) -> None:
        from datetime import datetime
        from unittest import mock
        import engine

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "exit_fail.db")
            try:
                db.init_db()
                created = db.create_user("exitfail@gammadesk.in", "ExitFail Trader", "Secret123!")
                uid = created["user"]["id"]
                today_dt = datetime(2026, 12, 1, 9, 45, tzinfo=db.IST)
                today_str = today_dt.strftime("%Y-%m-%d")
                ts_now = db.now_ist_iso()

                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = 'ang_k', client_id = 'A1', access_token = 'ang_tok', last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (ts_now, uid),
                    )
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, status, session_date, created_at)
                        VALUES (?, 'orb_breakout', 'angelone', 'LIVE', 'NIFTY 24350 CE', 'NIFTY', 24350, 'CE', 130, 120.0, 140.0, 110.0, 142.0, '09:30', 'OPEN', ?, ?)
                        """,
                        (uid, today_str, ts_now),
                    )
                    conn.commit()
                    tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "ef_master.json"))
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
                    snap = {"tickers": {"NIFTY": {"price": 24400.0}, "SENSEX": {"price": 80000.0}, "INDIAVIX": {"price": 14.0}}}
                    with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                        brokers.AngelOneClient, "place_order", side_effect=RuntimeError("Broker RMS timeout")
                    ), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(142.0, "angelone_rest")
                    ), mock.patch.object(
                        market_data, "get_live_market_snapshot", return_value=snap
                    ), mock.patch.object(
                        market_data, "is_indian_market_open", return_value=(True, "Market open")
                    ), mock.patch.object(
                        db, "now_ist", return_value=today_dt
                    ):
                        engine._mark_to_market_paper_positions(conn, uid)

                    row = conn.execute("SELECT status, exit_reason FROM positions WHERE user_id = ?", (uid,)).fetchone()
                    self.assertEqual(row["status"], "OPEN")
                    self.assertEqual(row["exit_reason"], "")
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_angelone_null_data_and_reconcile_sell_exit(self) -> None:
        from unittest import mock
        import engine

        client = brokers.AngelOneClient("k", "jwt")
        with mock.patch.object(brokers, "_http_json", return_value=(200, {"status": True, "data": None}, 12)):
            self.assertEqual(client.get_holdings(), [])

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "reconcile_sell.db")
            try:
                db.init_db()
                created = db.create_user("rec@gammadesk.in", "Rec Trader", "Secret123!")
                uid = created["user"]["id"]
                today_str = db.now_ist().strftime("%Y-%m-%d")
                ts_now = db.now_ist_iso()

                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = 'ang_k', client_id = 'A1', access_token = 'ang_tok', last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (ts_now, uid),
                    )
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, exit_price, exit_time, exit_reason, realized_pnl, status, session_date, created_at)
                        VALUES (?, 'orb_breakout', 'angelone', 'LIVE', 'NIFTY 24350 CE', 'NIFTY', 24350, 'CE', 130, 120.0, 140.0, 110.0, 138.0, '09:30', 138.0, '09:40', 'TARGET', 2200.0, 'CLOSED', ?, ?)
                        """,
                        (uid, today_str, ts_now),
                    )
                    pos_id = conn.execute("SELECT id FROM positions WHERE user_id = ?", (uid,)).fetchone()["id"]
                    conn.execute(
                        """
                        INSERT INTO orders
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, status, broker_order_id, created_at)
                        VALUES (?, 'orb_breakout', 'angelone', 'LIVE', 'NIFTY 24350 CE', 'NIFTY', 24350, 'CE', 'SELL', 'LIMIT', 130, 136.0, 'SUBMITTED', 'ANG_EXIT_99', ?)
                        """,
                        (uid, ts_now),
                    )
                    conn.commit()
                    with mock.patch.object(
                        brokers.AngelOneClient,
                        "get_orders",
                        return_value=[{"orderid": "ANG_EXIT_99", "status": "rejected", "text": "Price out of freeze limit"}],
                    ):
                        engine._reconcile_live_orders(conn, uid)

                    pos_after = conn.execute("SELECT status, exit_reason FROM positions WHERE id = ?", (pos_id,)).fetchone()
                    ord_after = conn.execute("SELECT status FROM orders WHERE broker_order_id = 'ANG_EXIT_99'").fetchone()
                    self.assertEqual(ord_after["status"], "REJECTED")
                    self.assertEqual(pos_after["status"], "OPEN")
                    self.assertEqual(pos_after["exit_reason"], "")
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_schedule_deploy_mode_live_paper(self) -> None:
        from unittest import mock
        import engine

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "sched_lp.db")
            try:
                db.init_db()
                created = db.create_user("schedlp@gammadesk.in", "Sched Trader", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    cleaned = engine._validate_schedule_payload({
                        "name": "Morning Live + Paper",
                        "time_hhmm": "09:10",
                        "weekdays": ["MON", "TUE", "WED", "THU", "FRI"],
                        "deploy_mode": "LIVE_PAPER",
                        "strategy_slugs": [],
                    })
                    self.assertEqual(cleaned["deploy_mode"], "LIVE_PAPER")
                    ts_now = db.now_ist_iso()
                    conn.execute(
                        """
                        INSERT INTO schedules
                        (user_id, name, time_hhmm, weekdays_json, enabled, auto_daily_login, deploy_mode, strategy_slugs_json, enable_auto_engine, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (uid, "Dual Sched", "09:10", '["MON","TUE","WED","THU","FRI"]', 1, 1, "LIVE_PAPER", "[]", 1, ts_now, ts_now),
                    )
                    conn.commit()
                    sched = conn.execute("SELECT * FROM schedules WHERE user_id = ?", (uid,)).fetchone()

                    # Without connected broker -> refused safely
                    res_fail = engine._execute_schedule(conn, uid, sched, now_dt=db.now_ist())
                    self.assertEqual(res_fail["run_status"], "REFUSED")

                    # With connected broker -> deploys all strategies to LIVE_PAPER
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = 'ang_k', client_id = 'A1', password_pin = '1234',
                            totp_secret = 'JBSWY3DPEHPK3PXP', access_token = 'ang_tok', last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (db.now_ist_iso(), uid),
                    )
                    conn.commit()
                    with mock.patch.object(
                        brokers.AngelOneClient,
                        "login",
                        return_value={"jwt_token": "fresh_ang_tok", "feed_token": "fresh_feed"},
                    ), mock.patch.object(
                        brokers.AngelOneClient,
                        "verify_and_margins",
                        return_value={"margin_available": 250000.0, "margin_used": 0.0, "latency_ms": 12},
                    ):
                        res_ok = engine._execute_schedule(conn, uid, sched, now_dt=db.now_ist())
                    self.assertEqual(res_ok["run_status"], "RAN")
                    modes = {r["mode"] for r in conn.execute("SELECT mode FROM strategies WHERE user_id = ?", (uid,)).fetchall()}
                    self.assertEqual(modes, {"LIVE_PAPER"})
                finally:
                    conn.close()
            finally:
                db.DB_PATH = orig_db

    def test_ntz_normalization_migration_and_manual_patch_settings(self) -> None:
        from http.server import ThreadingHTTPServer
        import engine

        self.assertEqual(market_data.normalize_hhmm("11.00"), "11:00")
        self.assertEqual(market_data.normalize_hhmm("12.30"), "12:30")
        self.assertEqual(market_data.normalize_hhmm("01.30pm"), "13:30")
        self.assertEqual(market_data.normalize_hhmm("1:30 PM"), "13:30")
        self.assertEqual(market_data.normalize_hhmm("09:45 IST"), "09:45")
        self.assertEqual(market_data.normalize_hhmm("", ""), "")

        self.assertTrue(market_data.is_in_no_trade_zone("11:15", "11.00", "12.30"))
        self.assertFalse(market_data.is_in_no_trade_zone("12:35", "11.00", "12.30"))
        self.assertFalse(market_data.is_in_no_trade_zone("11:15", "", ""))

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = os.path.join(tmp, "ntz_mig.db")
            try:
                db.init_db()
                created = db.create_user("ntz@gammadesk.in", "NTZ User", "Secret123!")
                uid = created["user"]["id"]
                token = created["token"]
                conn = db.get_conn()
                try:
                    for slug in ("orb_breakout", "orm_breakout_15m", "nifty_breakout_bot", "orb_30m"):
                        row = conn.execute(
                            "SELECT no_trade_start, no_trade_end FROM strategies WHERE user_id = ? AND slug = ?",
                            (uid, slug),
                        ).fetchone()
                        self.assertEqual((row["no_trade_start"], row["no_trade_end"]), ("11:00", "12:30"))

                    # Simulate existing DB rows having old 11:00–13:00 and 11.30–01.30pm values
                    conn.execute(
                        "UPDATE strategies SET no_trade_start = '11:00', no_trade_end = '13:00' WHERE user_id = ? AND slug = 'orb_30m'",
                        (uid,),
                    )
                    conn.execute(
                        "UPDATE strategies SET no_trade_start = '11.30', no_trade_end = '01.30pm' WHERE user_id = ? AND slug = 'orb_breakout'",
                        (uid,),
                    )
                    # Add a hyphenated custom strategy slug to verify PATCH handles hyphens too
                    ts_now = db.now_ist_iso()
                    conn.execute(
                        """
                        INSERT INTO strategies
                        (user_id, slug, name, index_symbol, filename, description, mode, lots, timeframe, no_trade_start, no_trade_end, created_at, updated_at)
                        VALUES (?, 'my-custom-ntz', 'My Custom NTZ', 'NIFTY', 'my-custom-ntz.py', 'Custom', 'PAPER', 1, '5m', '11:30', '13:30', ?, ?)
                        """,
                        (uid, ts_now, ts_now),
                    )
                    conn.commit()
                    db.init_db()

                    for slug in ("orb_30m", "orb_breakout", "my-custom-ntz"):
                        migrated = conn.execute(
                            "SELECT no_trade_start, no_trade_end FROM strategies WHERE user_id = ? AND slug = ?",
                            (uid, slug),
                        ).fetchone()
                        self.assertEqual((migrated["no_trade_start"], migrated["no_trade_end"]), ("11:00", "12:30"))
                finally:
                    conn.close()

                # Verify real HTTP PATCH saves dotted values, preserves cleared NTZ (""), and accepts hyphenated slugs
                srv = ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    def patch_strat(slug: str, payload: dict) -> dict:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}/api/strategies/{slug}",
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                            method="PATCH",
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    res_dotted = patch_strat("orb_30m", {"no_trade_start": "11.00", "no_trade_end": "12.30", "max_daily_loss": 2000})
                    self.assertEqual(res_dotted["strategy"]["no_trade_start"], "11:00")
                    self.assertEqual(res_dotted["strategy"]["no_trade_end"], "12:30")

                    res_cleared = patch_strat("my-custom-ntz", {"no_trade_start": "", "no_trade_end": ""})
                    self.assertEqual(res_cleared["strategy"]["no_trade_start"], "")
                    self.assertEqual(res_cleared["strategy"]["no_trade_end"], "")
                finally:
                    srv.shutdown()
                    srv.server_close()

                conn2 = db.get_conn()
                try:
                    r_orb = conn2.execute(
                        "SELECT no_trade_start, no_trade_end, max_daily_loss FROM strategies WHERE user_id = ? AND slug = 'orb_30m'",
                        (uid,),
                    ).fetchone()
                    self.assertEqual((r_orb["no_trade_start"], r_orb["no_trade_end"], r_orb["max_daily_loss"]), ("11:00", "12:30", 2000.0))

                    r_cust = conn2.execute(
                        "SELECT no_trade_start, no_trade_end FROM strategies WHERE user_id = ? AND slug = 'my-custom-ntz'",
                        (uid,),
                    ).fetchone()
                    self.assertEqual((r_cust["no_trade_start"], r_cust["no_trade_end"]), ("", ""))
                finally:
                    conn2.close()
            finally:
                db.DB_PATH = orig_db

    def test_spot_orb_30m_ce_pe_signals_trailing_and_backtest(self) -> None:
        from datetime import datetime
        from unittest import mock
        import engine

        # 1. Trailing SL check: holds SL below +15 pts gain; trails monotonically to max(entry+2, peak-10) at/above +15 pts
        self.assertEqual(market_data.compute_trailing_sl("spot_orb_30m", 200.0, 190.0, 214.9, target_pts=24.0), 190.0)
        self.assertEqual(market_data.compute_trailing_sl("spot_orb_30m", 200.0, 190.0, 215.0, target_pts=24.0), 205.0)
        trailed = market_data.compute_trailing_sl("spot_orb_30m", 200.0, 205.0, 221.0, target_pts=24.0)
        self.assertEqual(trailed, 211.0)
        self.assertEqual(market_data.compute_trailing_sl("spot_orb_30m", 200.0, trailed, 216.0, target_pts=24.0), 211.0)

        # 2. Spot signal evaluation checks (Green close > 30m Spot High -> CE; Red close < 30m Spot Low -> PE)
        today_str = "2026-12-03"
        def make_bar(hh: int, mm: int, o: float, h: float, l: float, c: float) -> dict:
            hhmm = f"{hh:02d}:{mm:02d}"
            return {
                "ts": int(datetime(2026, 12, 3, hh, mm, tzinfo=market_data.IST).timestamp()),
                "time": f"{today_str} {hhmm}",
                "hhmm": hhmm,
                "date": today_str,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000,
            }

        spot_bars_ce = [
            make_bar(9, 15, 25000.0, 25040.0, 24980.0, 25020.0),
            make_bar(9, 30, 25020.0, 25060.0, 24990.0, 25035.0),  # 30m Spot High=25060, Low=24980
            make_bar(9, 45, 25075.0, 25080.0, 25061.0, 25065.0),  # Red candle > 25060 -> MUST NOT trigger CE
            make_bar(9, 50, 25055.0, 25078.0, 25052.0, 25074.0),  # Green candle > 25060 -> MUST trigger CE
            make_bar(9, 55, 25074.0, 25095.0, 25070.0, 25090.0),  # Continuation Green -> fresh trigger already fired
            make_bar(10, 0, 25090.0, 25092.0, 25075.0, 25080.0),
        ]
        opt_bars_ce = [
            make_bar(9, 15, 190.0, 196.0, 188.0, 194.0),
            make_bar(9, 30, 194.0, 200.0, 192.0, 197.0),
            make_bar(9, 45, 198.0, 202.0, 196.0, 199.0),
            make_bar(9, 50, 199.0, 204.0, 198.0, 203.0),
            # Entry bar 09:55 open=204.0 (+0.5 slip = 204.5, SL=194.5, TGT=228.5). Peaks 222.5 (+18) -> trails to 212.5
            make_bar(9, 55, 204.0, 222.5, 202.0, 220.0),
            # Next bar dips to 210 -> exits via TRAIL_SL at 212.5!
            make_bar(10, 0, 219.0, 220.0, 210.0, 211.0),
        ]

        ind_ce = market_data.compute_option_indicators(opt_bars_ce, spot_candles=spot_bars_ce)
        self.assertEqual(ind_ce["spot_orb_30m_high"], 25060.0)
        self.assertEqual(ind_ce["spot_orb_30m_low"], 24980.0)
        ind_ce["spot_candles"] = spot_bars_ce

        # Before 09:45 -> None
        self.assertIsNone(market_data.evaluate_option_strategy("spot_orb_30m", opt_bars_ce, 2, ind_ce, params={"option_type": "CE"}))
        # After red close above high (idx 3 evaluates prev=09:45) -> None
        self.assertIsNone(market_data.evaluate_option_strategy("spot_orb_30m", opt_bars_ce, 3, ind_ce, params={"option_type": "CE"}))
        # After green close above high (idx 4 evaluates prev=09:50) -> BUY CE
        sig_ce = market_data.evaluate_option_strategy("spot_orb_30m", opt_bars_ce, 4, ind_ce, params={"option_type": "CE", "target_pts": 24, "sl_pts": 10})
        self.assertIsNotNone(sig_ce)
        self.assertEqual(sig_ce["option_type"], "CE")
        self.assertEqual(sig_ce["entry_at"], "open")

        # 3. Red candle below Spot 30m Low triggers PE (and Green candle below Low does not)
        spot_bars_pe = [
            make_bar(9, 15, 25020.0, 25040.0, 24980.0, 25010.0),
            make_bar(9, 30, 25010.0, 25060.0, 24990.0, 25005.0),  # 30m Spot High=25060, Low=24980
            make_bar(9, 45, 24965.0, 24978.0, 24960.0, 24975.0),  # Green candle < 24980 -> MUST NOT trigger PE
            make_bar(9, 50, 24978.0, 24982.0, 24955.0, 24960.0),  # Red candle < 24980 -> MUST trigger PE
            make_bar(9, 55, 24960.0, 24965.0, 24940.0, 24945.0),
        ]
        opt_bars_pe = [
            make_bar(9, 15, 180.0, 185.0, 175.0, 178.0),
            make_bar(9, 30, 178.0, 182.0, 174.0, 179.0),
            make_bar(9, 45, 179.0, 186.0, 178.0, 184.0),
            make_bar(9, 50, 184.0, 195.0, 183.0, 194.0),
            make_bar(9, 55, 195.0, 222.0, 194.0, 220.0),
        ]
        ind_pe = market_data.compute_option_indicators(opt_bars_pe, spot_candles=spot_bars_pe)
        ind_pe["spot_candles"] = spot_bars_pe
        self.assertIsNone(market_data.evaluate_option_strategy("spot_orb_30m", opt_bars_pe, 3, ind_pe, params={"option_type": "PE"}))
        sig_pe = market_data.evaluate_option_strategy("spot_orb_30m", opt_bars_pe, 4, ind_pe, params={"option_type": "PE", "target_pts": 24, "sl_pts": 10})
        self.assertIsNotNone(sig_pe)
        self.assertEqual(sig_pe["option_type"], "PE")
        self.assertEqual(sig_pe["entry_at"], "open")

        # 4. Backtest end-to-end with +24 TGT, -10 SL & Trailing SL @+15 -> TRAIL_SL @ 212.5
        vix_bars = [{"ts": 1, "time": today_str, "date": today_str, "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 0}]
        with mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="60d", ttl_seconds=60: (
                {"price": 14.0, "candles": vix_bars} if sym == "^INDIAVIX" else {"price": spot_bars_ce[-1]["close"], "candles": spot_bars_ce}
            ),
        ), mock.patch.object(
            market_data,
            "_spot_to_option_candles",
            return_value=opt_bars_ce,
        ):
            bt = market_data.run_backtest(
                strategy_slug="spot_orb_30m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=24.0,
                sl_pts=10.0,
                lots=1,
                slippage_pts=0.5,
                apply_on="CE",
            )
        self.assertEqual(len(bt["trades"]), 1)
        tr = bt["trades"][0]
        self.assertEqual(tr["reason"], "TRAIL_SL")
        self.assertEqual(tr["exit"], 212.5)
        self.assertEqual(bt["replay_indicators"]["spot_orb_30m_high"], 25060.0)
        self.assertEqual(bt["replay_indicators"]["spot_orb_30m_low"], 24980.0)

        # 5. Live daily loss limit (₹1000) & 2-trade cap enforcement + 1 lot / ₹1000 migration check
        self.assertTrue(market_data.can_open_strategy_trade_today([], 2)[0])
        self.assertTrue(market_data.can_open_strategy_trade_today([{"status": "CLOSED", "realized_pnl": -650.0, "exit_reason": "SL"}], 2)[0])
        self.assertFalse(market_data.can_open_strategy_trade_today([{"status": "CLOSED", "realized_pnl": 1560.0, "exit_reason": "TARGET"}], 2)[0])
        self.assertFalse(
            market_data.can_open_strategy_trade_today(
                [
                    {"status": "CLOSED", "realized_pnl": -650.0, "exit_reason": "SL"},
                    {"status": "CLOSED", "realized_pnl": 500.0, "exit_reason": "TARGET"},
                ],
                2,
            )[0]
        )

        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "spot_orb_30m_risk.db")
            db.init_db()
            created = db.create_user("spotorb@gammadesk.in", "Spot Orb User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                fixed_now = datetime(2026, 12, 3, 10, 5, tzinfo=market_data.IST)
                with mock.patch.object(db, "now_ist", return_value=fixed_now), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Open")
                ):
                    engine._place_order_core(
                        conn,
                        uid,
                        {
                            "mode": "PAPER",
                            "broker_code": "paper",
                            "strategy_slug": "spot_orb_30m",
                            "index_symbol": "NIFTY",
                            "strike": 25000,
                            "option_type": "CE",
                            "side": "BUY",
                            "order_type": "LIMIT",
                            "price": 200.0,
                            "lots": 1,
                            "target_pts": 24.0,
                            "sl_pts": 10.0,
                        },
                    )
                    conn.execute(
                        "UPDATE positions SET status='CLOSED', realized_pnl=-1000.0, exit_reason='SL', exit_time='2026-12-03 10:02:00' WHERE user_id=? AND strategy_slug='spot_orb_30m'",
                        (uid,),
                    )
                    conn.commit()
                    status_code, scan_res = engine._execute_strategy_scan(conn, uid, "spot_orb_30m", {})
                    self.assertEqual(status_code, 200)
                    self.assertFalse(scan_res.get("triggered"))
                    self.assertIn("1,000", str(scan_res.get("message", "")))

                # Verify one-time migration upgrades pre-existing strategies to 1 lot / ₹1000 cap, then honors manual edits
                conn.execute("DELETE FROM schema_migrations WHERE name = 'set_all_strategies_1lot_1000cap_v1'")
                conn.execute("UPDATE strategies SET lots = 2, max_daily_loss = 2600.0 WHERE user_id = ?", (uid,))
                conn.commit()
                db.init_db()
                rows_mig = conn.execute("SELECT lots, max_daily_loss FROM strategies WHERE user_id = ?", (uid,)).fetchall()
                self.assertTrue(all(r["lots"] == 1 and r["max_daily_loss"] == 1000.0 for r in rows_mig))

                # Subsequent manual edit to 3 lots / ₹1500 cap is preserved across init_db()
                conn.execute("UPDATE strategies SET lots = 3, max_daily_loss = 1500.0 WHERE user_id = ? AND slug = 'orb_30m'", (uid,))
                conn.commit()
                db.init_db()
                kept = conn.execute("SELECT lots, max_daily_loss FROM strategies WHERE user_id = ? AND slug = 'orb_30m'", (uid,)).fetchone()
                self.assertEqual((kept["lots"], kept["max_daily_loss"]), (3, 1500.0))
            finally:
                conn.close()
                db.DB_PATH = orig_db

    def test_recalculate_previous_performance_1lot_and_1000_cap_migration(self) -> None:
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "prev_perf_1lot.db")
            db.init_db()
            created = db.create_user("perf1lot@gammadesk.in", "Perf User", "Secret123!")
            uid = created["user"]["id"]
            conn = db.get_conn()
            try:
                # Reset the migration marker to simulate upgrading an existing production database with historical 2-lot / >1000 loss trades
                conn.execute("DELETE FROM schema_migrations WHERE name = 'recalculate_previous_performance_1lot_1000cap_v1'")

                # 1. Day 1: 2 lots (130 qty) NIFTY winning trade (+20 pts on 200 -> 220)
                chg_win_2lot = db._calc_roundtrip_charges_1lot(200.0, 220.0, 130)
                pnl_win_2lot = round((220.0 - 200.0) * 130 - chg_win_2lot, 2)
                # 2. Day 2: 2 lots (130 qty) NIFTY severe loss (-100 pts -> exceeds -1000 cap)
                chg_big_2lot = db._calc_roundtrip_charges_1lot(297.19, 79.35, 75)
                pnl_big_2lot = round((79.35 - 297.19) * 75 - chg_big_2lot, 2)
                # 3. Day 3: Two same-day SL trades at 1 lot (-695 each -> Day total -1390 -> Trade #2 capped to -305) + Trade #3 deleted
                # 4. Day 4: SENSEX 2 lots (40 qty) winning trade (+25 pts on 500 -> 525) -> should become 20 qty
                chg_sx_2lot = db._calc_roundtrip_charges_1lot(500.0, 525.0, 40)
                pnl_sx_2lot = round((525.0 - 500.0) * 40 - chg_sx_2lot, 2)
                # 5. Manual trade at 2 lots (130 qty) must stay untouched
                chg_man = db._calc_roundtrip_charges_1lot(150.0, 170.0, 130)
                pnl_man = round((170.0 - 150.0) * 130 - chg_man, 2)

                old_paper_total = round(pnl_win_2lot + pnl_big_2lot - 695.0 - 695.0 - 400.0 + pnl_sx_2lot + pnl_man, 2)
                conn.execute("UPDATE users SET paper_capital = ? WHERE id = ?", (round(1000000.0 + old_paper_total, 2), uid))

                ts_now = db.now_ist_iso()
                inserts = [
                    (uid, "orb_breakout", "paper", "PAPER", "NIFTY 25500 CE", "NIFTY", 25500, "CE", "BUY", 130, 200.0, 224.0, 188.0, 220.0, "09:35:00", "CLOSED", 220.0, "09:55:00", "TARGET", pnl_win_2lot, chg_win_2lot, "2026-11-20", ts_now),
                    (uid, "nifty_breakout_bot", "paper", "PAPER", "NIFTY 25700 PE", "NIFTY", 25700, "PE", "BUY", 75, 297.19, 321.19, 285.19, 79.35, "09:30:00", "CLOSED", 79.35, "10:15:00", "MAX_LOSS_CAP", pnl_big_2lot, chg_big_2lot, "2026-11-26", ts_now),
                    (uid, "orb_30m", "paper", "PAPER", "NIFTY 25600 CE", "NIFTY", 25600, "CE", "BUY", 65, 200.0, 230.0, 190.0, 190.0, "09:50:00", "CLOSED", 190.0, "10:05:00", "SL", -695.0, 62.0, "2026-11-27", ts_now),
                    (uid, "orb_30m", "paper", "PAPER", "NIFTY 25600 PE", "NIFTY", 25600, "PE", "BUY", 65, 200.0, 230.0, 190.0, 190.0, "10:20:00", "CLOSED", 190.0, "10:35:00", "SL", -695.0, 62.0, "2026-11-27", ts_now),
                    (uid, "orb_30m", "paper", "PAPER", "NIFTY 25650 CE", "NIFTY", 25650, "CE", "BUY", 65, 210.0, 240.0, 200.0, 204.0, "12:40:00", "CLOSED", 204.0, "12:55:00", "SL", -400.0, 62.0, "2026-11-27", ts_now),
                    (uid, "sensex_orb_15m", "paper", "PAPER", "SENSEX 84000 CE", "SENSEX", 84000, "CE", "BUY", 40, 500.0, 540.0, 480.0, 525.0, "09:45:00", "CLOSED", 525.0, "10:25:00", "TARGET", pnl_sx_2lot, chg_sx_2lot, "2026-11-28", ts_now),
                    (uid, "manual", "paper", "PAPER", "NIFTY 25800 CE", "NIFTY", 25800, "CE", "BUY", 130, 150.0, 180.0, 140.0, 170.0, "13:00:00", "CLOSED", 170.0, "13:20:00", "MANUAL", pnl_man, chg_man, "2026-11-28", ts_now),
                ]
                for row_vals in inserts:
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side,
                         qty, entry_price, target_price, sl_price, ltp, entry_time, status, exit_price, exit_time, exit_reason,
                         realized_pnl, charges, session_date, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        row_vals,
                    )
                conn.execute(
                    """
                    INSERT INTO orders
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side, order_type, qty, price, status, created_at)
                    VALUES (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25500 CE', 'NIFTY', 25500, 'CE', 'BUY', 'MARKET', 130, 200.0, 'COMPLETE', ?)
                    """,
                    (uid, ts_now),
                )
                conn.commit()
            finally:
                conn.close()

            db.init_db()

            conn2 = db.get_conn()
            try:
                win_pos = conn2.execute(
                    "SELECT qty, realized_pnl, charges FROM positions WHERE user_id = ? AND strategy_slug = 'orb_breakout'",
                    (uid,),
                ).fetchone()
                self.assertEqual(win_pos["qty"], 65)
                exp_chg_win = db._calc_roundtrip_charges_1lot(200.0, 220.0, 65)
                exp_pnl_win = round((220.0 - 200.0) * 65 - exp_chg_win, 2)
                self.assertAlmostEqual(win_pos["realized_pnl"], exp_pnl_win, places=2)

                cap_pos = conn2.execute(
                    "SELECT qty, realized_pnl, exit_reason, exit_price FROM positions WHERE user_id = ? AND strategy_slug = 'nifty_breakout_bot'",
                    (uid,),
                ).fetchone()
                self.assertEqual(cap_pos["qty"], 65)
                self.assertEqual(cap_pos["realized_pnl"], -1000.0)
                self.assertEqual(cap_pos["exit_reason"], "MAX_LOSS_CAP")
                self.assertGreater(cap_pos["exit_price"], 275.0)

                orb30_rows = conn2.execute(
                    "SELECT qty, realized_pnl, exit_reason FROM positions WHERE user_id = ? AND strategy_slug = 'orb_30m' ORDER BY id ASC",
                    (uid,),
                ).fetchall()
                self.assertEqual(len(orb30_rows), 2)
                self.assertEqual(orb30_rows[0]["realized_pnl"], -695.0)
                self.assertEqual(orb30_rows[1]["realized_pnl"], -305.0)
                self.assertEqual(orb30_rows[1]["exit_reason"], "MAX_LOSS_CAP")

                sx_pos = conn2.execute(
                    "SELECT qty, realized_pnl FROM positions WHERE user_id = ? AND strategy_slug = 'sensex_orb_15m'",
                    (uid,),
                ).fetchone()
                self.assertEqual(sx_pos["qty"], 20)
                exp_pnl_sx = round((525.0 - 500.0) * 20 - db._calc_roundtrip_charges_1lot(500.0, 525.0, 20), 2)
                self.assertAlmostEqual(sx_pos["realized_pnl"], exp_pnl_sx, places=2)

                man_pos = conn2.execute(
                    "SELECT qty, realized_pnl FROM positions WHERE user_id = ? AND strategy_slug = 'manual'",
                    (uid,),
                ).fetchone()
                self.assertEqual(man_pos["qty"], 130)
                self.assertAlmostEqual(man_pos["realized_pnl"], pnl_man, places=2)

                ord_row = conn2.execute("SELECT qty FROM orders WHERE user_id = ? AND strategy_slug = 'orb_breakout'", (uid,)).fetchone()
                self.assertEqual(ord_row["qty"], 65)

                user_row = conn2.execute("SELECT paper_capital FROM users WHERE id = ?", (uid,)).fetchone()
                expected_new_cap = round(1000000.0 + exp_pnl_win - 1000.0 - 1000.0 + exp_pnl_sx + pnl_man, 2)
                self.assertAlmostEqual(user_row["paper_capital"], expected_new_cap, places=2)

                # Idempotency: future trades inserted after migration are never modified by subsequent init_db() calls
                ts_later = db.now_ist_iso()
                conn2.execute(
                    """
                    INSERT INTO positions
                    (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, side,
                     qty, entry_price, target_price, sl_price, ltp, entry_time, status, exit_price, exit_time, exit_reason,
                     realized_pnl, charges, session_date, created_at)
                    VALUES (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25900 CE', 'NIFTY', 25900, 'CE', 'BUY',
                            130, 200.0, 230.0, 190.0, 220.0, '10:00:00', 'CLOSED', 220.0, '10:30:00', 'TARGET',
                            2400.0, 100.0, '2026-12-05', ?)
                    """,
                    (uid, ts_later),
                )
                conn2.commit()
                db.init_db()
                future_row = conn2.execute(
                    "SELECT qty, realized_pnl FROM positions WHERE user_id = ? AND session_date = '2026-12-05'",
                    (uid,),
                ).fetchone()
                self.assertEqual((future_row["qty"], future_row["realized_pnl"]), (130, 2400.0))
            finally:
                conn2.close()
                db.DB_PATH = orig_db

    def test_backtest_prefers_real_option_candles_and_caps_net_loss_with_charges(self) -> None:
        from datetime import datetime
        from unittest import mock

        sess_date = "2026-12-14"
        def sp_bar(hh: int, mm: int, o: float, h: float, l: float, c: float) -> dict:
            hhmm = f"{hh:02d}:{mm:02d}"
            return {
                "ts": int(datetime(2026, 12, 14, hh, mm, tzinfo=market_data.IST).timestamp()),
                "time": f"{sess_date} {hhmm}",
                "hhmm": hhmm,
                "date": sess_date,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000,
            }

        # Spot dips slightly at 10:50 below 09:40 low (25885.7 -> 25874.9), which triggers BS synthetic breakout,
        # while the REAL NFO 25950 PE candle stays <= 141.5 (below 09:40 high 144.0) until 12:30 (150.0 > 144.0)!
        spot_bars = [
            sp_bar(9, 15, 25989.0, 26045.0, 25919.0, 25927.0),  # ITM1 PE = 25950
            sp_bar(9, 40, 25895.0, 25946.0, 25885.7, 25926.8),
            sp_bar(10, 50, 25888.0, 25898.0, 25873.0, 25874.9),
            sp_bar(10, 55, 25875.0, 25895.0, 25870.0, 25892.0),
            sp_bar(12, 30, 25890.0, 25895.0, 25820.0, 25825.0),
            sp_bar(12, 35, 25825.0, 25830.0, 25760.0, 25770.0),
            sp_bar(12, 40, 25770.0, 25790.0, 25765.0, 25780.0),
        ]
        real_pe_bars = [
            sp_bar(9, 15, 118.0, 140.0, 90.0, 128.0),
            sp_bar(9, 40, 128.0, 144.0, 120.0, 134.0),   # 30m Option High = 144.0
            sp_bar(10, 50, 129.0, 142.0, 127.0, 139.0),  # Does NOT break 144.0 -> NO 10:55 trade!
            sp_bar(10, 55, 139.0, 141.0, 125.0, 126.0),
            sp_bar(12, 30, 136.0, 152.0, 135.0, 150.0),  # Breaks 144.0 -> enter 12:35!
            sp_bar(12, 35, 151.0, 185.0, 149.0, 182.0),  # Hits +30 target cleanly!
            sp_bar(12, 40, 182.0, 186.0, 178.0, 180.0),
        ]
        real_ce_bars = [{**b, "open": 120.0, "high": 140.0, "low": 110.0, "close": 125.0} for b in spot_bars]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(tmp, "bt_real_opt.json"))
            tmp_master.load_from_rows(
                [
                    {
                        "token": "71001",
                        "symbol": "NIFTY15DEC2625950PE",
                        "name": "NIFTY",
                        "expiry": "15DEC2026",
                        "strike": "2595000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    },
                    {
                        "token": "71002",
                        "symbol": "NIFTY15DEC2625900CE",
                        "name": "NIFTY",
                        "expiry": "15DEC2026",
                        "strike": "2590000.000000",
                        "lotsize": "65",
                        "instrumenttype": "OPTIDX",
                        "exch_seg": "NFO",
                    },
                ]
            )

            class FakeAOClient:
                api_key = "k"
                jwt_token = "t"

            def fake_ao_candles(client, exch, tok, interval="5m", range_str="60d", ttl_seconds=300):
                if tok == "99926017":
                    return {"price": 14.5, "candles": [{"date": sess_date, "close": 14.5}]}
                if tok == "71001":
                    return {"price": 182.0, "candles": real_pe_bars}
                if tok == "71002":
                    return {"price": 125.0, "candles": real_ce_bars}
                return {"price": spot_bars[-1]["close"], "candles": spot_bars}

            with mock.patch.object(market_data, "_get_connected_angelone_client", return_value=FakeAOClient()), mock.patch.object(
                brokers, "instrument_master", tmp_master
            ), mock.patch.object(market_data, "fetch_angelone_candles", side_effect=fake_ao_candles):
                bt_real = market_data.run_backtest(
                    strategy_slug="orb_30m",
                    index_symbol="NIFTY",
                    period="1M",
                    target_pts=30.0,
                    sl_pts=20.0,
                    lots=1,
                    max_daily_loss=1000.0,
                    apply_on="BOTH",
                    timeframe="5m",
                    strike_mode="ITM1_915",
                )

        self.assertEqual(bt_real["real_option_sessions"], 1)
        self.assertEqual(bt_real["bs_estimated_sessions"], 0)
        self.assertEqual(len(bt_real["trades"]), 1)
        tr = bt_real["trades"][0]
        self.assertEqual(tr["entry_time"], "12:35")
        self.assertEqual(tr["reason"], "TARGET")
        self.assertEqual(tr["price_source"], "REAL_OPTION")

        # 2. Verify MAX_LOSS_CAP in run_backtest accounts for charges so Net P&L caps near -1000 (not -1067)
        cap_pe_bars = [
            sp_bar(9, 15, 120.0, 140.0, 110.0, 128.0),
            sp_bar(9, 40, 128.0, 144.0, 120.0, 134.0),
            sp_bar(12, 30, 136.0, 152.0, 135.0, 150.0),
            sp_bar(12, 35, 176.66, 178.0, 170.0, 174.0),  # entry = 177.16
            sp_bar(12, 40, 174.0, 175.0, 158.0, 160.0),    # hits MAX_LOSS_CAP cleanly
        ]
        with mock.patch.object(market_data, "_get_connected_angelone_client", return_value=None), mock.patch.object(
            market_data,
            "fetch_yahoo_chart",
            side_effect=lambda sym, interval="5m", range_str="60d", ttl_seconds=300: (
                {"price": 14.5, "candles": [{"date": sess_date, "close": 14.5}]} if sym == "^INDIAVIX" else {"price": spot_bars[-1]["close"], "candles": spot_bars[:5]}
            ),
        ), mock.patch.object(
            market_data,
            "_spot_to_option_candles",
            side_effect=lambda sc, strike, opt_t, iv, t_b, bar_minutes=5: cap_pe_bars if opt_t == "PE" else real_ce_bars[:5],
        ):
            bt_cap = market_data.run_backtest(
                strategy_slug="orb_30m",
                index_symbol="NIFTY",
                period="1M",
                target_pts=30.0,
                sl_pts=20.0,
                lots=1,
                max_daily_loss=1000.0,
                apply_on="BOTH",
                timeframe="5m",
            )
        self.assertEqual(len(bt_cap["trades"]), 1)
        self.assertEqual(bt_cap["trades"][0]["reason"], "MAX_LOSS_CAP")
        self.assertGreaterEqual(bt_cap["trades"][0]["pnl"], -1005.0)
        self.assertLessEqual(bt_cap["trades"][0]["pnl"], -995.0)

    def test_adx_series_and_cloned_orb_adx_strategies(self) -> None:
        def make_bar(idx_i: int, hh: int, mm: int, o: float, h: float, l: float, c: float) -> dict:
            t_str = f"2026-12-14 {hh:02d}:{mm:02d}"
            return {
                "ts": 1700000000 + idx_i * 300,
                "time": t_str,
                "hhmm": f"{hh:02d}:{mm:02d}",
                "date": "2026-12-14",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1000,
            }

        # Strong uptrend produces ADX(4,14) >= 25 and +DI > -DI
        up_bars = [
            make_bar(i, 9 + ((15 + i * 5) // 60), (15 + i * 5) % 60, 100.0 + i * 3.0, 104.0 + i * 3.2, 99.5 + i * 2.8, 103.5 + i * 3.0)
            for i in range(20)
        ]
        adx_up = market_data.compute_adx_series(up_bars, period=4, smoothing=14)
        self.assertEqual(len(adx_up["adx"]), 20)
        self.assertGreater(adx_up["plus_di"][-1], adx_up["minus_di"][-1])
        self.assertGreaterEqual(adx_up["adx"][-1], 25.0)

        # Flat / oscillating market keeps ADX < 20
        chop_bars = [
            make_bar(i, 9 + ((15 + i * 5) // 60), (15 + i * 5) % 60, 100.0, 103.0 if i % 2 == 0 else 102.5, 97.0 if i % 2 == 1 else 97.5, 100.5 if i % 2 == 0 else 99.5)
            for i in range(25)
        ]
        adx_chop = market_data.compute_adx_series(chop_bars, period=4, smoothing=14)
        self.assertLess(adx_chop["adx"][-1], 20.0)

        # Prepare 9 bars for ORB_30M + ADX, Nifty 9:30 + ADX, Spot 30M ORB + ADX
        opt_bars = [
            make_bar(0, 9, 15, 110.0, 120.0, 105.0, 115.0),
            make_bar(1, 9, 20, 115.0, 122.0, 112.0, 118.0),
            make_bar(2, 9, 25, 118.0, 124.0, 114.0, 119.0),
            make_bar(3, 9, 30, 119.0, 125.0, 115.0, 121.0),  # 09:30 High = 125.0
            make_bar(4, 9, 35, 121.0, 123.0, 117.0, 120.0),
            make_bar(5, 9, 40, 120.0, 130.0, 118.0, 124.0),  # 30m High = 130.0
            make_bar(6, 9, 45, 124.0, 134.0, 123.0, 132.0),  # Breakout bar > 130 and > 125
            make_bar(7, 9, 50, 132.0, 138.0, 130.0, 136.0),  # Next candle (confirmation / entry)
            make_bar(8, 9, 55, 136.0, 140.0, 135.0, 139.0),
        ]
        spot_bars = [
            make_bar(0, 9, 15, 25000.0, 25040.0, 24980.0, 25020.0),
            make_bar(1, 9, 20, 25020.0, 25050.0, 24990.0, 25030.0),
            make_bar(2, 9, 25, 25030.0, 25055.0, 25010.0, 25040.0),
            make_bar(3, 9, 30, 25040.0, 25060.0, 25015.0, 25045.0),
            make_bar(4, 9, 35, 25045.0, 25055.0, 25020.0, 25035.0),
            make_bar(5, 9, 40, 25035.0, 25058.0, 25025.0, 25048.0),  # Spot 30m High = 25060, Low = 24980
            make_bar(6, 9, 45, 25048.0, 25085.0, 25045.0, 25078.0),  # Green close > 25060
            make_bar(7, 9, 50, 25078.0, 25105.0, 25070.0, 25095.0),
            make_bar(8, 9, 55, 25095.0, 25115.0, 25090.0, 25110.0),
        ]
        ind_base = market_data.compute_option_indicators(opt_bars, spot_candles=spot_bars)

        # Low-volume breakout bars (vol=900 vs vol_sma20=1000) must be blocked even when ADX >= 25 & +DI > -DI
        ind_pref = dict(ind_base)
        ind_pref["adx"] = [18.0, 18.0, 18.0, 18.0, 18.0, 18.0, 27.8, 30.0, 31.0]
        ind_pref["plus_di"] = [34.0] * len(opt_bars)
        ind_pref["minus_di"] = [12.0] * len(opt_bars)

        opt_bars_low_vol = [dict(b, volume=900 if idx_b == 6 else 1000) for idx_b, b in enumerate(opt_bars)]
        ind_low_vol = market_data.compute_option_indicators(opt_bars_low_vol, spot_candles=spot_bars)
        ind_low_vol["adx"] = list(ind_pref["adx"])
        ind_low_vol["plus_di"] = list(ind_pref["plus_di"])
        ind_low_vol["minus_di"] = list(ind_pref["minus_di"])
        for slug in ("orb_30m_adx", "spot_orb_30m_adx", "nifty_breakout_bot_adx"):
            self.assertIsNone(
                market_data.evaluate_option_strategy(slug, opt_bars_low_vol, 7, ind_low_vol, params={"option_type": "CE"}),
                msg=f"{slug} should block low-volume breakout bar (< 1.2x SMA20)",
            )

        # Breakout bar (idx 6) with 1800 volume (~1.6x Vol SMA20) passes volume filter
        opt_bars_hi_vol = [dict(b, volume=1800 if idx_b == 6 else 1000) for idx_b, b in enumerate(opt_bars)]
        ind_hi_base = market_data.compute_option_indicators(opt_bars_hi_vol, spot_candles=spot_bars)
        ind_pref["vol_sma20"] = list(ind_hi_base["vol_sma20"])

        # 1. Blocked when ADX < 20
        ind_low_adx = dict(ind_hi_base)
        ind_low_adx["adx"] = [15.0] * len(opt_bars_hi_vol)
        ind_low_adx["plus_di"] = [30.0] * len(opt_bars_hi_vol)
        ind_low_adx["minus_di"] = [10.0] * len(opt_bars_hi_vol)
        for slug in ("orb_30m_adx", "spot_orb_30m_adx", "nifty_breakout_bot_adx"):
            self.assertIsNone(market_data.evaluate_option_strategy(slug, opt_bars_hi_vol, 7, ind_low_adx, params={"option_type": "CE"}))

        # 2. Blocked when +DI <= -DI even if ADX >= 25
        ind_bad_di = dict(ind_hi_base)
        ind_bad_di["adx"] = [32.0] * len(opt_bars_hi_vol)
        ind_bad_di["plus_di"] = [18.0] * len(opt_bars_hi_vol)
        ind_bad_di["minus_di"] = [29.0] * len(opt_bars_hi_vol)
        for slug in ("orb_30m_adx", "spot_orb_30m_adx", "nifty_breakout_bot_adx"):
            self.assertIsNone(market_data.evaluate_option_strategy(slug, opt_bars_hi_vol, 7, ind_bad_di, params={"option_type": "CE"}))

        # 3. Minimum ADX >= 20 triggers cleanly & Preferred ADX >= 25 ranks higher
        ind_min = dict(ind_hi_base)
        ind_min["adx"] = [18.0, 18.0, 18.0, 18.0, 18.0, 18.0, 22.4, 24.0, 24.5]
        ind_min["plus_di"] = [28.0] * len(opt_bars_hi_vol)
        ind_min["minus_di"] = [14.0] * len(opt_bars_hi_vol)

        for slug in ("orb_30m_adx", "spot_orb_30m_adx", "nifty_breakout_bot_adx"):
            sig_min = market_data.evaluate_option_strategy(slug, opt_bars_hi_vol, 7, ind_min, params={"option_type": "CE"})
            sig_pref = market_data.evaluate_option_strategy(slug, opt_bars_hi_vol, 7, ind_pref, params={"option_type": "CE"})
            self.assertIsNotNone(sig_min, msg=f"{slug} should trigger at Min ADX 22.4 with Vol >= 1.2x")
            self.assertIn("Min >=20", sig_min["reason"])
            self.assertIn("Vol ", sig_min["reason"])
            self.assertIsNotNone(sig_pref, msg=f"{slug} should trigger at Preferred ADX 27.8 with Vol >= 1.2x")
            self.assertIn("Pref >=25", sig_pref["reason"])
            self.assertIn("Vol ", sig_pref["reason"])
            self.assertGreater(sig_pref["strength"], sig_min["strength"])
            # Duplicate next bar must not re-trigger while trend stays valid
            self.assertIsNone(market_data.evaluate_option_strategy(slug, opt_bars_hi_vol, 8, ind_pref, params={"option_type": "CE"}))

        # 4. Trailing SL matches parent strategies for orb_30m_adx and spot_orb_30m_adx
        self.assertEqual(market_data.compute_trailing_sl("orb_30m_adx", 210.0, 190.0, 236.0, target_pts=30.0), 224.0)
        self.assertEqual(market_data.compute_trailing_sl("spot_orb_30m_adx", 200.0, 190.0, 215.0, target_pts=24.0), 205.0)

        # 5. Embedded code_text from DEFAULT_STRATEGIES executes via run_custom_code_signal and db.init_db seeds all 3 clones
        dflt_map = {d["slug"]: d for d in db.DEFAULT_STRATEGIES}
        for slug in ("orb_30m_adx", "spot_orb_30m_adx", "nifty_breakout_bot_adx"):
            self.assertIn(slug, dflt_map)
            custom_sig = market_data.run_custom_code_signal(
                dflt_map[slug]["code_text"],
                opt_bars_hi_vol,
                7,
                ind_pref,
                {"option_type": "CE"},
            )
            self.assertIsNotNone(custom_sig, msg=f"Embedded code_text failed for {slug}")
            self.assertIn("Pref >=25", custom_sig["reason"])
            self.assertIn("Vol ", custom_sig["reason"])
            # Also confirm embedded script rejects low-volume breakout
            self.assertIsNone(
                market_data.run_custom_code_signal(
                    dflt_map[slug]["code_text"],
                    opt_bars_low_vol,
                    7,
                    ind_low_vol,
                    {"option_type": "CE"},
                )
            )

        with tempfile.TemporaryDirectory() as td:
            old_db = db.DB_PATH
            db.DB_PATH = os.path.join(td, "adx_clones.db")
            try:
                db.init_db()
                created = db.create_user("adx@gammadesk.in", "ADX User", "Secret123!")
                conn = db.get_conn()
                try:
                    rows = {
                        r["slug"]: dict(r)
                        for r in conn.execute(
                            "SELECT slug, name, target_pts, sl_pts, strike_mode, lots, max_daily_loss FROM strategies WHERE user_id = ?",
                            (created["user"]["id"],),
                        ).fetchall()
                    }
                    for slug in ("orb_30m_adx", "spot_orb_30m_adx", "nifty_breakout_bot_adx"):
                        self.assertIn(slug, rows)
                        self.assertEqual(rows[slug]["lots"], 1)
                        self.assertEqual(rows[slug]["max_daily_loss"], 1000.0)
                    self.assertEqual(rows["spot_orb_30m_adx"]["target_pts"], 24.0)
                    self.assertEqual(rows["spot_orb_30m_adx"]["sl_pts"], 10.0)
                    self.assertEqual(rows["orb_30m_adx"]["target_pts"], 30.0)
                    self.assertEqual(rows["orb_30m_adx"]["sl_pts"], 10.0)
                    self.assertEqual(rows["nifty_breakout_bot_adx"]["target_pts"], 20.0)
                    self.assertEqual(rows["nifty_breakout_bot_adx"]["strike_mode"], "ITM1_930")
                finally:
                    conn.close()
            finally:
                db.DB_PATH = old_db

    def test_orb_1hr_option_body_breakout_and_trailing_sl(self) -> None:
        # 1. Verify orb_1hr_high computes strictly from 09:15 <= hhmm < 10:15 option candles
        opt_bars = []
        base_min = 9 * 60 + 15
        for k in range(12):  # 09:15..10:10 (1st 1-hour option candle high = 150.0 at 09:50)
            tot = base_min + k * 5
            hhmm = f"{tot // 60:02d}:{tot % 60:02d}"
            hi = 150.0 if hhmm == "09:50" else 142.0
            opt_bars.append({
                "ts": 1765000000 + k * 300,
                "date": "2026-12-07",
                "hhmm": hhmm,
                "time": f"2026-12-07 {hhmm}",
                "open": 136.0,
                "high": hi,
                "low": 134.0,
                "close": 140.0,
                "volume": 2000,
            })
        # 10:15: <50% body above 150.0 -> open=142, close=156 (body=14, above=6 -> 42.9% < 50%) => MUST NOT trigger on 10:20
        opt_bars.append({"ts": 1765003600, "date": "2026-12-07", "hhmm": "10:15", "time": "2026-12-07 10:15", "open": 142.0, "high": 158.0, "low": 141.0, "close": 156.0, "volume": 2400})
        # 10:20: red candle closing above 150.0 -> MUST NOT trigger on 10:25
        opt_bars.append({"ts": 1765003900, "date": "2026-12-07", "hhmm": "10:20", "time": "2026-12-07 10:20", "open": 156.0, "high": 157.0, "low": 151.0, "close": 153.0, "volume": 2200})
        # 10:25: >=50% body above 150.0 -> open=142, close=158 (body=16, above=8 -> exact 50.0%) => MUST trigger on 10:30 open
        opt_bars.append({"ts": 1765004200, "date": "2026-12-07", "hhmm": "10:25", "time": "2026-12-07 10:25", "open": 142.0, "high": 160.0, "low": 141.0, "close": 158.0, "volume": 3000})
        # 10:30: follow-up green bar (80% body above 150) -> duplicate edge check => MUST NOT re-trigger at 10:35
        opt_bars.append({"ts": 1765004500, "date": "2026-12-07", "hhmm": "10:30", "time": "2026-12-07 10:30", "open": 148.0, "high": 162.0, "low": 147.0, "close": 160.0, "volume": 2600})
        # 10:35: entry placeholder bar
        opt_bars.append({"ts": 1765004800, "date": "2026-12-07", "hhmm": "10:35", "time": "2026-12-07 10:35", "open": 160.0, "high": 162.0, "low": 159.0, "close": 161.0, "volume": 2100})

        inds = market_data.compute_option_indicators(opt_bars, [])
        self.assertEqual(inds["orb_1hr_high"], 150.0)

        # Wait until 10:15 candle completes
        self.assertIsNone(market_data.evaluate_option_strategy("orb_1hr", opt_bars, 11, inds))
        # Reject 10:15 candle (42.9% body above 150) at 10:20 bar (idx 13)
        self.assertIsNone(market_data.evaluate_option_strategy("orb_1hr", opt_bars, 13, inds))
        # Reject 10:20 red candle at 10:25 bar (idx 14)
        self.assertIsNone(market_data.evaluate_option_strategy("orb_1hr", opt_bars, 14, inds))
        # Accept 10:25 candle (50% body above 150) at 10:30 bar (idx 15)
        sig = market_data.evaluate_option_strategy("orb_1hr", opt_bars, 15, inds, params={"target_pts": 24, "sl_pts": 10})
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "BUY")
        self.assertEqual(sig["entry_at"], "open")
        self.assertIn("50% body", sig["reason"])
        self.assertIn("+24 TGT / -10 SL", sig["reason"])
        # No duplicate re-trigger on consecutive bar 10:35 (idx 16)
        self.assertIsNone(market_data.evaluate_option_strategy("orb_1hr", opt_bars, 16, inds))

        # 2. Trailing SL @ +15 pts gain (Peak-10, min BE+2)
        self.assertEqual(market_data.compute_trailing_sl("orb_1hr", 160.0, 150.0, 174.9, target_pts=24.0), 150.0)
        self.assertEqual(market_data.compute_trailing_sl("orb_1hr", 160.0, 150.0, 175.0, target_pts=24.0), 165.0)
        self.assertEqual(market_data.compute_trailing_sl("orb_1hr", 160.0, 165.0, 181.0, target_pts=24.0), 171.0)

        # 3. Embedded DEFAULT_STRATEGIES code_text works via run_custom_code_signal & NTZ is off
        dflt = next(d for d in db.DEFAULT_STRATEGIES if d["slug"] == "orb_1hr")
        self.assertEqual(dflt["no_trade_start"], "")
        self.assertEqual(dflt["no_trade_end"], "")
        self.assertEqual(dflt["force_exit_time"], "15:10")
        self.assertFalse(market_data.is_in_no_trade_zone("11:30", dflt["no_trade_start"], dflt["no_trade_end"]))
        self.assertIsNone(market_data.run_custom_code_signal(dflt["code_text"], opt_bars, 13, inds, {}))
        custom_sig = market_data.run_custom_code_signal(dflt["code_text"], opt_bars, 15, inds, {})
        self.assertIsNotNone(custom_sig)
        self.assertEqual(custom_sig["entry_at"], "open")

    def test_auth_token_candidate_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old_db = db.DB_PATH
            db.DB_PATH = os.path.join(td, "auth_fallback.db")
            try:
                db.init_db()
                created = db.create_user("authfb@gammadesk.in", "Auth User", "Secret123!")
                valid_tok = created["token"]
                headers = {
                    "Authorization": "Bearer stale-invalid-token",
                    "Cookie": f"other=1; gammadesk_session={valid_tok}",
                }
                cands = engine._get_token_candidates(headers)
                self.assertEqual(cands, ["stale-invalid-token", valid_tok])
                resolved = engine._resolve_user_from_headers(headers)
                self.assertIsNotNone(resolved)
                self.assertEqual(resolved["email"], "authfb@gammadesk.in")
                self.assertIsNone(engine._resolve_user_from_headers({"Authorization": "Bearer dead", "Cookie": "gammadesk_session=dead2"}))
            finally:
                db.DB_PATH = old_db

    def test_quick_access_prefers_active_profile_with_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old_db = db.DB_PATH
            db.DB_PATH = os.path.join(td, "quick_rich.db")
            try:
                db.init_db()
                u_main = db.create_user("maintrader@gammadesk.in", "Main Trader", "Secret123!")
                uid_main = u_main["user"]["id"]
                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type,
                         side, qty, entry_price, target_price, sl_price, peak_ltp, ltp, entry_time, status,
                         exit_price, exit_time, exit_reason, realized_pnl, charges, session_date, created_at)
                        VALUES (?, 'orb_30m', 'paper', 'PAPER', 'NIFTY 25950 CE', 'NIFTY', 25950, 'CE',
                                'BUY', 65, 140.0, 170.0, 120.0, 170.0, 170.0, '09:50:00', 'CLOSED',
                                170.0, '10:25:00', 'TARGET_HIT', 1880.0, 70.0, '2026-12-15', '2026-12-15T10:25:00+05:30')
                        """,
                        (uid_main,),
                    )
                    conn.execute(
                        "UPDATE broker_connections SET client_id = 'S61805135', status = 'CONNECTED' WHERE user_id = ? AND broker_code = 'angelone'",
                        (uid_main,),
                    )
                    conn.commit()
                finally:
                    conn.close()

                # Even if a newer empty profile or default fallback exists, quick_access resumes the active profile
                db.create_user("trader@gammadesk.in", "Trader Desk", "Secret123!")
                db.create_user("empty_new@gammadesk.in", "Empty User", "Secret123!")
                res_empty = db.quick_access_user("")
                self.assertEqual(res_empty["user"]["email"], "maintrader@gammadesk.in")
                res_fallback = db.quick_access_user("trader@gammadesk.in")
                self.assertEqual(res_fallback["user"]["email"], "maintrader@gammadesk.in")
            finally:
                db.DB_PATH = old_db

    def test_adopt_legacy_trader_desk_history_migration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old_db = db.DB_PATH
            db.DB_PATH = os.path.join(td, "adopt_hist.db")
            try:
                db.init_db()
                legacy = db.quick_access_user("")
                old_uid = legacy["user"]["id"]
                personal = db.create_user("stalin@gammadesk.in", "Stalin", "Secret123!")
                new_uid = personal["user"]["id"]

                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type,
                         side, qty, entry_price, target_price, sl_price, peak_ltp, ltp, entry_time, status,
                         exit_price, exit_time, exit_reason, realized_pnl, charges, session_date, created_at)
                        VALUES (?, 'orb_30m', 'paper', 'PAPER', 'NIFTY 25950 CE', 'NIFTY', 25950, 'CE',
                                'BUY', 65, 140.0, 170.0, 120.0, 170.0, 170.0, '09:50:00', 'CLOSED',
                                170.0, '10:25:00', 'TARGET_HIT', 1880.0, 70.0, '2026-12-10', '2026-12-10T10:25:00+05:30')
                        """,
                        (old_uid,),
                    )
                    conn.execute("DELETE FROM schema_migrations WHERE name = 'adopt_legacy_trader_desk_history_v1'")
                    conn.commit()
                finally:
                    conn.close()

                db.init_db()
                conn = db.get_conn()
                try:
                    restored = conn.execute(
                        "SELECT COUNT(*) FROM positions WHERE user_id = ? AND session_date = '2026-12-10'",
                        (new_uid,),
                    ).fetchone()[0]
                    self.assertEqual(restored, 1)
                finally:
                    conn.close()
            finally:
                db.DB_PATH = old_db

    def test_cookie_csrf_strategy_manual_edit_and_proxy_headers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old_db = db.DB_PATH
            db.DB_PATH = os.path.join(td, "csrf_edit.db")
            srv = None
            try:
                db.init_db()
                created = db.create_user("edit_tester@gammadesk.in", "Edit Tester", "Secret123!")
                token = created["token"]

                srv = engine.ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = srv.server_address[1]
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()

                def _req(method: str, path: str, body: dict | None = None, hdrs: dict | None = None):
                    raw = json.dumps(body).encode("utf-8") if body is not None else None
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=raw, method=method)
                    r.add_header("Content-Type", "application/json")
                    for k, v in (hdrs or {}).items():
                        r.add_header(k, v)
                    try:
                        with urllib.request.urlopen(r, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as e:
                        return e.code, json.loads(e.read().decode("utf-8"))

                # Cookie-only PATCH with cross-site Origin and NO X-Requested-With -> 403
                st_reject, res_reject = _req(
                    "PATCH",
                    "/api/strategies/orb_30m",
                    {"lots": 2},
                    {"Cookie": f"gammadesk_session={token}", "Origin": "https://evil.example"},
                )
                self.assertEqual(st_reject, 403)
                self.assertIn("Cross-site", res_reject["error"])

                # Cookie PATCH with SPA header X-Requested-With + proxy Origin -> 200 & persists manual edits
                st_ok, res_ok = _req(
                    "PATCH",
                    "/api/strategies/orb_30m",
                    {
                        "name": "ORB_30M Custom",
                        "lots": 3,
                        "target_pts": 35,
                        "sl_pts": 15,
                        "apply_on": "CE",
                        "strike_mode": "ITM2_915",
                        "timeframe": "15m",
                        "force_exit_time": "15:05",
                        "max_trades_per_day": 1,
                        "no_trade_start": "",
                        "no_trade_end": "",
                        "max_daily_loss": 2500,
                    },
                    {
                        "Cookie": f"gammadesk_session={token}",
                        "Origin": "http://34.47.142.168",
                        "X-Forwarded-Host": "34.47.142.168",
                        "X-Requested-With": "AlgoDeskSPA",
                    },
                )
                self.assertEqual(st_ok, 200)
                updated = res_ok["strategy"]
                self.assertEqual(updated["name"], "ORB_30M Custom")
                self.assertEqual(updated["lots"], 3)
                self.assertEqual(updated["target_pts"], 35.0)
                self.assertEqual(updated["sl_pts"], 15.0)
                self.assertEqual(updated["apply_on"], "CE")
                self.assertEqual(updated["strike_mode"], "ITM2_915")
                self.assertEqual(updated["timeframe"], "15m")
                self.assertEqual(updated["force_exit_time"], "15:05")
                self.assertEqual(updated["max_trades_per_day"], 1)
                self.assertEqual(updated["no_trade_start"], "")
                self.assertEqual(updated["no_trade_end"], "")
                self.assertEqual(updated["max_daily_loss"], 2500.0)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                db.DB_PATH = old_db

    def test_broker_secrets_encrypted_at_rest_and_prune_storage(self) -> None:
        import time as _time
        from datetime import timedelta

        with tempfile.TemporaryDirectory() as td:
            old_db = db.DB_PATH
            db.DB_PATH = os.path.join(td, "sec_prune.db")
            try:
                db.init_db()
                user = db.create_user("vault@gammadesk.in", "Vault Trader", "Secret123!")
                uid = user["user"]["id"]

                # Encrypt secret helper round-trip & DB migration encryption
                cipher = db.encrypt_secret("MY_SECRET_PIN_4321")
                self.assertTrue(cipher.startswith("enc:v1:"))
                self.assertNotIn("4321", cipher)
                self.assertEqual(db.decrypt_secret(cipher), "MY_SECRET_PIN_4321")

                conn = db.get_conn()
                try:
                    # Simulate legacy plaintext row, then run migration again
                    conn.execute(
                        "UPDATE broker_connections SET api_key = 'PLAIN_KEY_99', password_pin = '9876' WHERE user_id = ? AND broker_code = 'angelone'",
                        (uid,),
                    )
                    conn.execute("DELETE FROM schema_migrations WHERE name = 'encrypt_broker_secrets_at_rest_v1'")
                    conn.commit()
                finally:
                    conn.close()

                db.init_db()
                conn = db.get_conn()
                try:
                    raw_row = conn.execute(
                        "SELECT * FROM broker_connections WHERE user_id = ? AND broker_code = 'angelone'",
                        (uid,),
                    ).fetchone()
                    self.assertTrue(str(raw_row["api_key"]).startswith("enc:v1:"))
                    self.assertTrue(str(raw_row["password_pin"]).startswith("enc:v1:"))
                    dec_row = db.decrypt_broker_row(raw_row)
                    self.assertEqual(dec_row["api_key"], "PLAIN_KEY_99")
                    self.assertEqual(dec_row["password_pin"], "9876")

                    # Seed expired session, stale candle cache (>3 days), old logs (>14 days), and a real closed position
                    old_ts = _time.time() - 5 * 86400
                    conn.execute(
                        "INSERT INTO historical_candles_cache (cache_key, updated_ts, payload_json) VALUES (?, ?, ?)",
                        ("stale_key", old_ts, '{"candles":[]}'),
                    )
                    conn.execute(
                        "INSERT INTO historical_candles_cache (cache_key, updated_ts, payload_json) VALUES (?, ?, ?)",
                        ("fresh_key", _time.time(), '{"candles":[]}'),
                    )
                    old_iso = (db.now_ist() - timedelta(days=20)).isoformat()
                    conn.execute(
                        "INSERT INTO logs (user_id, timestamp_ist, level, source, message, created_at) VALUES (?, '09:15:00', 'INFO', 'system', 'aged log', ?)",
                        (uid, old_iso),
                    )
                    conn.execute(
                        "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES ('expiredhash', ?, ?, ?)",
                        (uid, old_iso, old_iso),
                    )
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type,
                         side, qty, entry_price, target_price, sl_price, peak_ltp, ltp, entry_time, status,
                         exit_price, exit_time, exit_reason, realized_pnl, charges, session_date, created_at)
                        VALUES (?, 'orb_30m', 'paper', 'PAPER', 'NIFTY 25950 CE', 'NIFTY', 25950, 'CE',
                                'BUY', 65, 140.0, 170.0, 120.0, 170.0, 170.0, '09:50:00', 'CLOSED',
                                170.0, '10:25:00', 'TARGET_HIT', 1880.0, 70.0, '2026-12-01', '2026-12-01T10:25:00+05:30')
                        """,
                        (uid,),
                    )
                    conn.commit()

                    stats = db.prune_storage(conn)
                    self.assertGreaterEqual(stats["cache_pruned"], 1)
                    self.assertGreaterEqual(stats["sessions_pruned"], 1)
                    self.assertGreaterEqual(stats["logs_pruned"], 1)

                    # Fresh cache & historical positions remain untouched
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM historical_candles_cache WHERE cache_key = 'fresh_key'").fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM historical_candles_cache WHERE cache_key = 'stale_key'").fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM positions WHERE user_id = ? AND session_date = '2026-12-01'", (uid,)).fetchone()[0],
                        1,
                    )
                finally:
                    conn.close()
            finally:
                db.DB_PATH = old_db

    def test_orb30_wick_filter_low_or_10_sl_and_full_qa_settings(self) -> None:
        from datetime import datetime
        from http.server import ThreadingHTTPServer
        import threading
        import urllib.error
        import urllib.request
        from unittest import mock
        import engine

        today_str = "2026-12-08"

        def mk_bar(i: int, hh: int, mm: int, o: float, h: float, l: float, c: float, vol: int = 1200) -> dict:
            hm = f"{hh:02d}:{mm:02d}"
            return {
                "ts": int(datetime(2026, 12, 8, hh, mm, tzinfo=market_data.IST).timestamp()),
                "time": f"{today_str} {hm}",
                "hhmm": hm,
                "date": today_str,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
            }

        # 1. Breakout candle with BIG WICK vs body MUST be rejected for both orb_30m and orb_30m_adx
        base_prefix = [
            mk_bar(0, 9, 15, 180.0, 190.0, 175.0, 185.0, 1000),
            mk_bar(1, 9, 20, 185.0, 194.0, 182.0, 191.0, 1000),
            mk_bar(2, 9, 25, 191.0, 200.0, 189.0, 196.0, 1000),
            mk_bar(3, 9, 30, 196.0, 199.0, 192.0, 195.0, 1000),
            mk_bar(4, 9, 35, 195.0, 198.0, 192.0, 196.0, 1000),
            mk_bar(5, 9, 40, 196.0, 204.0, 194.0, 200.0, 1000),  # 30m High = 204.0
        ]
        # Bar 6 (09:45): close=206 > 204, open=203 (body=3), high=220, low=200 (wick=17 > 3) -> BIG WICK -> REJECTED!
        # Bar 7 (09:50): close=210 > 204, open=204 (body=6), high=211, low=203 (wick=2 <= 6) -> CLEAN BODY -> ACCEPTED!
        # Bar 8 (09:55): open=210.0 -> risk to candle low 203.0 is 7.0 pts (< 10 pts cap) -> SL MUST BE 203.0!
        bars_wick_then_clean = base_prefix + [
            mk_bar(6, 9, 45, 203.0, 220.0, 200.0, 206.0, 2000),
            mk_bar(7, 9, 50, 204.0, 211.0, 203.0, 210.0, 2000),
            mk_bar(8, 9, 55, 210.0, 218.0, 208.0, 215.0, 1500),
        ]
        ind_wick = market_data.compute_option_indicators(bars_wick_then_clean, None)
        ind_wick["adx"] = [28.0] * len(bars_wick_then_clean)
        ind_wick["plus_di"] = [35.0] * len(bars_wick_then_clean)
        ind_wick["minus_di"] = [12.0] * len(bars_wick_then_clean)

        dflt_map = {d["slug"]: d for d in db.DEFAULT_STRATEGIES}
        for slug in ("orb_30m", "orb_30m_adx"):
            # Rejected on bar 7 when evaluating big-wick bar 6
            self.assertIsNone(market_data.evaluate_option_strategy(slug, bars_wick_then_clean, 7, ind_wick, params={"sl_pts": 10.0}))
            self.assertIsNone(market_data.run_custom_code_signal(dflt_map[slug]["code_text"], bars_wick_then_clean, 7, ind_wick, {"sl_pts": 10.0}))

            # Accepted on bar 8 when evaluating clean-body bar 7; low=203.0 is 7 pts below open=210.0 (<10) -> SL = 203.0!
            sig_clean = market_data.evaluate_option_strategy(slug, bars_wick_then_clean, 8, ind_wick, params={"sl_pts": 10.0})
            self.assertIsNotNone(sig_clean)
            self.assertEqual(sig_clean["sl_price"], 203.0)
            self.assertEqual(sig_clean["sl_mode"], "CANDLE_LOW_OR_PTS")
            custom_clean = market_data.run_custom_code_signal(dflt_map[slug]["code_text"], bars_wick_then_clean, 8, ind_wick, {"sl_pts": 10.0})
            self.assertIsNotNone(custom_clean)
            self.assertEqual(custom_clean["sl_price"], 203.0)

        # Wide breakout candle low (>10 pts below entry) caps SL at entry - 10
        bars_wide_low = base_prefix + [
            mk_bar(6, 9, 45, 198.0, 212.0, 195.0, 210.0, 2000),  # body=12, wick=5 <= 12, low=195 (16 pts below 211)
            mk_bar(7, 9, 50, 211.0, 220.0, 209.0, 216.0, 1500),
        ]
        ind_wide = market_data.compute_option_indicators(bars_wide_low, None)
        sig_wide = market_data.evaluate_option_strategy("orb_30m", bars_wide_low, 7, ind_wide, params={"sl_pts": 10.0})
        self.assertIsNotNone(sig_wide)
        self.assertEqual(sig_wide["sl_price"], 201.0)  # 211.0 - 10.0 = 201.0 (not 195.0)

        # Red breakout candle is also rejected even if close > 30m high
        bars_red = base_prefix + [
            mk_bar(6, 9, 45, 212.0, 214.0, 205.0, 207.0, 2000),
            mk_bar(7, 9, 50, 207.0, 212.0, 205.0, 209.0, 1500),
        ]
        ind_red = market_data.compute_option_indicators(bars_red, None)
        self.assertIsNone(market_data.evaluate_option_strategy("orb_30m", bars_red, 7, ind_red, params={"sl_pts": 10.0}))

        # 2. Full backend QA sweep across settings endpoints (all editable fields, negative validation, custom hyphen scan)
        old_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "qa_full.db")
            try:
                db.init_db()
                server = engine.ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = server.server_address[1]
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                base = f"http://127.0.0.1:{port}"
                try:
                    def req(method: str, path: str, body: dict | None = None, cookie: str | None = None) -> tuple[int, dict]:
                        headers = {"X-Requested-With": "AlgoDeskSPA"}
                        data = None
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            data = json.dumps(body).encode("utf-8")
                        if cookie:
                            headers["Cookie"] = cookie
                        r = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
                        try:
                            with urllib.request.urlopen(r, timeout=5) as resp:
                                return resp.status, json.loads(resp.read().decode("utf-8"))
                        except urllib.error.HTTPError as he:
                            return he.code, json.loads(he.read().decode("utf-8"))

                    st, reg = req("POST", "/api/auth/register", {
                        "email": "qa@algodesk.in",
                        "full_name": "QA Engineer",
                        "password": "QaPassword1!",
                    })
                    self.assertEqual(st, 201)
                    cookie = f"gammadesk_session={reg['token']}"

                    # Verify dashboard, strategies, schedules, brokers, pnl, logs GET routes return 200
                    for g_path in ("/api/dashboard", "/api/strategies", "/api/schedules", "/api/brokers", "/api/analytics/pnl", "/api/logs"):
                        gst, gbody = req("GET", g_path, cookie=cookie)
                        self.assertEqual(gst, 200, msg=f"GET {g_path} failed: {gbody}")

                    # Negative validation: invalid skip hours, half skip window, bad Python syntax
                    st_bad_ntz, _ = req("PATCH", "/api/strategies/orb_30m", {"no_trade_start": "badtime"}, cookie=cookie)
                    self.assertEqual(st_bad_ntz, 400)
                    st_half_ntz, _ = req("PATCH", "/api/strategies/orb_30m", {"no_trade_start": "11:00", "no_trade_end": ""}, cookie=cookie)
                    self.assertEqual(st_half_ntz, 400)
                    st_bad_py, _ = req("PATCH", "/api/strategies/orb_30m", {"code_text": "def evaluate_signal(:\n  pass\n"}, cookie=cookie)
                    self.assertEqual(st_bad_py, 400)

                    # Positive full-settings PATCH on orb_30m + verify persisted everywhere
                    st_ok, patch_out = req("PATCH", "/api/strategies/orb_30m", {
                        "name": "ORB_30M QA Edited",
                        "mode": "PAPER",
                        "index_symbol": "SENSEX",
                        "apply_on": "CE",
                        "timeframe": "15m",
                        "strike_mode": "ATM_915",
                        "lots": 3,
                        "target_pts": 36,
                        "sl_pts": 12,
                        "max_trades_per_day": 1,
                        "no_trade_start": "11.15",
                        "no_trade_end": "12.45",
                        "force_exit_time": "15.05",
                        "max_daily_loss": 1800,
                    }, cookie=cookie)
                    self.assertEqual(st_ok, 200)
                    strat = patch_out["strategy"]
                    self.assertEqual(strat["name"], "ORB_30M QA Edited")
                    self.assertEqual(strat["index_symbol"], "SENSEX")
                    self.assertEqual(strat["apply_on"], "CE")
                    self.assertEqual(strat["timeframe"], "15m")
                    self.assertEqual(strat["strike_mode"], "ATM_915")
                    self.assertEqual(strat["lots"], 3)
                    self.assertEqual(strat["target_pts"], 36.0)
                    self.assertEqual(strat["sl_pts"], 12.0)
                    self.assertEqual(strat["max_trades_per_day"], 1)
                    self.assertEqual(strat["no_trade_start"], "11:15")
                    self.assertEqual(strat["no_trade_end"], "12:45")
                    self.assertEqual(strat["force_exit_time"], "15:05")
                    self.assertEqual(strat["max_daily_loss"], 1800.0)

                    # Import custom strategy with hyphen & syntax check, then scan & delete cleanly
                    st_imp_bad, _ = req("POST", "/api/strategies/import", {
                        "filename": "bad-qa.py",
                        "code_text": "def broken(:\n  pass\n",
                    }, cookie=cookie)
                    self.assertEqual(st_imp_bad, 400)

                    st_imp, imp_out = req("POST", "/api/strategies/import", {
                        "filename": "qa-custom.py",
                        "name": "QA Custom Hyphen",
                        "lots": 2,
                        "apply_on": "CE",
                        "code_text": "def evaluate_signal(c, i, p):\n    return None\n",
                    }, cookie=cookie)
                    self.assertEqual(st_imp, 201)
                    # Scan hyphenated slug (testing fixed regex even with DB inserted hyphen slug)
                    c2 = db.get_conn()
                    try:
                        c2.execute("UPDATE strategies SET slug = 'qa-custom' WHERE user_id = ? AND slug = ?", (reg["user"]["id"], imp_out["slug"]))
                        c2.commit()
                    finally:
                        c2.close()
                    with mock.patch.object(market_data, "is_indian_market_open", return_value=(False, "Closed")):
                        st_scan, _ = req("POST", "/api/strategies/qa-custom/scan", {}, cookie=cookie)
                    self.assertEqual(st_scan, 200)
                    st_del, _ = req("DELETE", "/api/strategies/qa-custom", cookie=cookie)
                    self.assertEqual(st_del, 200)
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                db.DB_PATH = old_db

    def test_manual_trailing_sl_all_strategies_and_live_mtm(self) -> None:
        from unittest import mock
        import threading
        import urllib.error
        import urllib.request

        # 1. Unit tests on market_data.compute_trailing_sl with explicit overrides
        # Fixed-SL strategy (orb_breakout) gets manual trail +14 / Peak-6
        sl_none = market_data.compute_trailing_sl("orb_breakout", 100.0, 90.0, 113.0, 20.0, 10.0, trail_trigger_pts=14.0, trail_dist_pts=6.0)
        self.assertEqual(sl_none, 90.0)
        sl_trig = market_data.compute_trailing_sl("orb_breakout", 100.0, 90.0, 116.0, 20.0, 10.0, trail_trigger_pts=14.0, trail_dist_pts=6.0)
        self.assertEqual(sl_trig, 110.0)  # max(102.0, 116 - 6) = 110.0

        # Zero trail gap locks strict BE+2 (entry + 2.0)
        sl_be = market_data.compute_trailing_sl("spot_orb_30m", 100.0, 90.0, 118.0, 24.0, 10.0, trail_trigger_pts=12.0, trail_dist_pts=0.0)
        self.assertEqual(sl_be, 102.0)

        # Explicit 0 trigger disables trailing on orb_30m
        sl_off = market_data.compute_trailing_sl("orb_30m", 100.0, 90.0, 128.0, 30.0, 10.0, trail_trigger_pts=0.0, trail_dist_pts=0.0)
        self.assertEqual(sl_off, 90.0)

        # Playbook 5M keeps auto-R trail when trail_trigger_pts == 0, and honors custom pts when > 0
        sl_pb_custom = market_data.compute_trailing_sl("pdh_pdl_retest_5m", 100.0, 90.0, 120.0, 25.0, 10.0, trail_trigger_pts=10.0, trail_dist_pts=4.0)
        self.assertEqual(sl_pb_custom, 116.0)

        # 2. HTTP API + DB persistence + Backtest forwarding + Live MTM position SL updates
        old_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "trail_all.db")
            try:
                db.init_db()
                server = engine.ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = server.server_address[1]
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                base = f"http://127.0.0.1:{port}"
                try:
                    def req(method: str, path: str, body: dict | None = None, cookie: str | None = None) -> tuple[int, dict]:
                        headers = {"X-Requested-With": "AlgoDeskSPA"}
                        data = None
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            data = json.dumps(body).encode("utf-8")
                        if cookie:
                            headers["Cookie"] = cookie
                        r = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
                        try:
                            with urllib.request.urlopen(r, timeout=5) as resp:
                                return resp.status, json.loads(resp.read().decode("utf-8"))
                        except urllib.error.HTTPError as he:
                            return he.code, json.loads(he.read().decode("utf-8"))

                    st, reg = req("POST", "/api/auth/register", {
                        "email": "trail@algodesk.in",
                        "full_name": "Trail Tester",
                        "password": "TrailPassword1!",
                    })
                    self.assertEqual(st, 201)
                    uid = reg["user"]["id"]
                    cookie = f"gammadesk_session={reg['token']}"

                    # Verify default seeded values on orb_30m, spot_orb_30m, orb_breakout
                    _, s_list = req("GET", "/api/strategies", cookie=cookie)
                    by_slug = {s["slug"]: s for s in s_list["strategies"]}
                    self.assertEqual((by_slug["orb_30m"]["trail_trigger_pts"], by_slug["orb_30m"]["trail_dist_pts"]), (26.0, 12.0))
                    self.assertEqual((by_slug["spot_orb_30m"]["trail_trigger_pts"], by_slug["spot_orb_30m"]["trail_dist_pts"]), (15.0, 10.0))
                    self.assertEqual((by_slug["orb_breakout"]["trail_trigger_pts"], by_slug["orb_breakout"]["trail_dist_pts"]), (0.0, 0.0))

                    # Edit orb_breakout manually to Trail @+14 / Peak-6
                    st_p, patch_res = req("PATCH", "/api/strategies/orb_breakout", {
                        "trail_trigger_pts": 14,
                        "trail_dist_pts": 6,
                    }, cookie=cookie)
                    self.assertEqual(st_p, 200)
                    self.assertEqual(patch_res["strategy"]["trail_trigger_pts"], 14.0)
                    self.assertEqual(patch_res["strategy"]["trail_dist_pts"], 6.0)

                    # Import custom python strategy with manual trail settings
                    st_i, imp_res = req("POST", "/api/strategies/import", {
                        "filename": "trail_custom.py",
                        "name": "Trail Custom",
                        "target_pts": 25,
                        "sl_pts": 10,
                        "trail_trigger_pts": 12,
                        "trail_dist_pts": 4,
                        "code_text": "def evaluate_signal(c, i, p):\n    return None\n",
                    }, cookie=cookie)
                    self.assertEqual(st_i, 201)
                    self.assertEqual(imp_res["slug"], "trail_custom")
                    _, s_after_imp = req("GET", "/api/strategies", cookie=cookie)
                    imp_row = {s["slug"]: s for s in s_after_imp["strategies"]}["trail_custom"]
                    self.assertEqual(imp_row["trail_trigger_pts"], 12.0)
                    self.assertEqual(imp_row["trail_dist_pts"], 4.0)

                    # Verify POST /api/backtest forwards trail_trigger_pts & trail_dist_pts
                    captured: dict = {}

                    def fake_bt(**kwargs):
                        captured.update(kwargs)
                        return {
                            "strategy_slug": kwargs["strategy_slug"],
                            "index_symbol": kwargs["index_symbol"],
                            "period": kwargs["period"],
                            "timeframe": kwargs["timeframe"],
                            "data_source": "test",
                            "lots": kwargs["lots"],
                            "qty": 65,
                            "target_pts": kwargs["target_pts"],
                            "sl_pts": kwargs["sl_pts"],
                            "trail_trigger_pts": kwargs.get("trail_trigger_pts"),
                            "trail_dist_pts": kwargs.get("trail_dist_pts"),
                            "win_rate": 0.0,
                            "net_pnl": 0.0,
                            "gross_pnl": 0.0,
                            "charges": 0.0,
                            "profit_factor": 0.0,
                            "max_drawdown": 0.0,
                            "total_trades": 0,
                            "equity_curve": [],
                            "trades": [],
                        }

                    with mock.patch.object(market_data, "run_backtest", side_effect=fake_bt):
                        st_bt, bt_res = req("POST", "/api/backtest", {
                            "strategy_slug": "orb_breakout",
                            "target_pts": 20,
                            "sl_pts": 10,
                            "trail_trigger_pts": 11,
                            "trail_dist_pts": 3,
                        }, cookie=cookie)
                    self.assertEqual(st_bt, 200)
                    self.assertEqual(captured.get("trail_trigger_pts"), 11.0)
                    self.assertEqual(captured.get("trail_dist_pts"), 3.0)
                    self.assertEqual(bt_res["trail_trigger_pts"], 11.0)
                    self.assertEqual(bt_res["trail_dist_pts"], 3.0)

                    # Verify Live MTM raises open orb_breakout SL using DB trail_trigger_pts=14, trail_dist_pts=6
                    conn = db.get_conn()
                    try:
                        ts_now = db.now_ist_iso()
                        conn.execute(
                            """
                            INSERT INTO positions (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, peak_ltp, ltp, entry_time, status, session_date, created_at)
                            VALUES (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25000 CE', 'NIFTY', 25000, 'CE', 65, 100.0, 120.0, 90.0, 100.0, 100.0, '09:30', 'OPEN', ?, ?)
                            """,
                            (uid, db.now_ist().strftime("%Y-%m-%d"), ts_now),
                        )
                        conn.commit()
                        with mock.patch.object(live_feed.live_stream, "get_option_ltp", return_value=(116.5, "mock_tick")):
                            engine._mark_to_market_paper_positions(conn, uid)
                        pos = conn.execute("SELECT sl_price, peak_ltp, status FROM positions WHERE user_id = ?", (uid,)).fetchone()
                        self.assertEqual(pos["status"], "OPEN")
                        self.assertEqual(pos["peak_ltp"], 116.5)
                        self.assertEqual(pos["sl_price"], 110.5)  # max(102.0, 116.5 - 6.0)
                    finally:
                        conn.close()
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                db.DB_PATH = old_db

    def test_net_pnl_deducts_all_charges_for_open_and_closed_positions(self) -> None:
        import threading
        import urllib.request

        old_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "net_chg.db")
            try:
                db.init_db()
                created = db.create_user("charges@algodesk.in", "Net Tester", "Secret123!")
                uid = created["user"]["id"]
                cookie = f"gammadesk_session={created['token']}"
                today_str = db.now_ist().strftime("%Y-%m-%d")
                ts_now = db.now_ist_iso()

                # Seed 1 OPEN trade @ entry=200, ltp=200 (gross=0 -> net MUST equal -charges!)
                # and 1 CLOSED trade @ entry=100, exit=110 with charges already deducted
                conn = db.get_conn()
                try:
                    chg_closed = engine.signed_leg_charges("BUY", 100.0, 110.0, 65)
                    net_closed = round(engine.signed_leg_pnl("BUY", 100.0, 110.0, 65) - chg_closed, 2)
                    conn.execute(
                        """
                        INSERT INTO positions
                        (user_id, strategy_slug, broker_code, mode, contract_symbol, index_symbol, strike, option_type, qty, entry_price, target_price, sl_price, ltp, entry_time, exit_price, exit_time, exit_reason, realized_pnl, charges, status, session_date, created_at)
                        VALUES
                        (?, 'orb_breakout', 'paper', 'PAPER', 'NIFTY 25000 CE', 'NIFTY', 25000, 'CE', 65, 100.0, 120.0, 90.0, 110.0, '09:30', 110.0, '09:45', 'SL', ?, ?, 'CLOSED', ?, ?),
                        (?, 'spot_orb_30m', 'paper', 'PAPER', 'NIFTY 25000 PE', 'NIFTY', 25000, 'PE', 65, 200.0, 224.0, 190.0, 200.0, '10:00', 0.0, '', '', 0.0, 0.0, 'OPEN', ?, ?)
                        """,
                        (uid, net_closed, chg_closed, today_str, ts_now, uid, today_str, ts_now),
                    )
                    conn.commit()
                finally:
                    conn.close()

                srv = engine.ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    def get_json(path: str) -> dict:
                        r = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            headers={"Cookie": cookie, "X-Requested-With": "AlgoDeskSPA"},
                        )
                        with urllib.request.urlopen(r, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    exp_open_chg = engine.signed_leg_charges("BUY", 200.0, 200.0, 65)
                    self.assertGreater(exp_open_chg, 60.0)

                    # Mock live_stream.get_option_ltp so MTM keeps OPEN ltp = 200.0
                    with mock.patch.object(live_feed.live_stream, "get_option_ltp", return_value=(200.0, "mock")):
                        st_data = get_json("/api/strategies")
                        by_slug = {s["slug"]: s for s in st_data["strategies"]}
                        # Closed strategy: net == gross - charges
                        self.assertAlmostEqual(by_slug["orb_breakout"]["net_pnl"], net_closed, places=2)
                        self.assertAlmostEqual(by_slug["orb_breakout"]["total_charges"], chg_closed, places=2)
                        # Open breakeven strategy: open_pnl & net_pnl MUST reflect -estimated_charges
                        self.assertAlmostEqual(by_slug["spot_orb_30m"]["open_pnl"], -exp_open_chg, places=2)
                        self.assertAlmostEqual(by_slug["spot_orb_30m"]["net_pnl"], -exp_open_chg, places=2)
                        self.assertAlmostEqual(by_slug["spot_orb_30m"]["total_charges"], exp_open_chg, places=2)

                        pnl_data = get_json("/api/analytics/pnl")
                        summary = pnl_data["summary"]
                        self.assertAlmostEqual(summary["total_charges"], round(chg_closed + exp_open_chg, 2), places=2)
                        self.assertAlmostEqual(
                            summary["net_after_charges"],
                            round(summary["gross_pnl"] - summary["total_charges"], 2),
                            places=2,
                        )
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                db.DB_PATH = old_db

    def test_block_synthetic_bs_and_stale_candles_for_930_breakout(self) -> None:
        from datetime import datetime
        from unittest import mock

        today_str = "2026-12-17"

        def _bar(hhmm: str, o: float, h: float, l: float, c: float, v: int = 12000) -> dict:
            hh, mm = map(int, hhmm.split(":"))
            return {
                "ts": int(datetime(2026, 12, 17, hh, mm, tzinfo=market_data.IST).timestamp()),
                "time": hhmm,
                "hhmm": hhmm,
                "date": today_str,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }

        # 1. Even if synthetic Yahoo/Spot BS shows a breakout (250.22 > 248.18), live scan MUST block it
        bs_bars = [
            _bar("09:15", 220.0, 232.0, 215.0, 225.0, 0),
            _bar("09:20", 225.0, 235.0, 220.0, 228.0, 0),
            _bar("09:25", 228.0, 238.0, 225.0, 234.0, 0),
            _bar("09:30", 234.0, 248.18, 229.0, 231.0, 0),
            _bar("10:20", 242.0, 245.0, 228.0, 233.03, 0),
            _bar("10:25", 233.0, 251.0, 232.0, 250.22, 0),
        ]
        bs_chart = {
            "index_symbol": "NIFTY",
            "contract_symbol": "NIFTY 25450 CE",
            "strike": 25450,
            "option_type": "CE",
            "interval": "5m",
            "range": "1d",
            "anchor_hhmm": "09:30",
            "session_date": today_str,
            "data_source": "yahoo_bs",
            "synthetic_bs": True,
            "broker_opt_unavailable": False,
            "spot": 25560.4,
            "spot_915_close": 25480.0,
            "spot_anchor_close": 25484.3,
            "itm1_ce": 25450,
            "itm1_pe": 25550,
            "vix": 14.5,
            "indicators": {"orb_930_high": 248.18},
            "candles": bs_bars,
        }
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=bs_chart), mock.patch.object(
            market_data, "is_indian_market_open", return_value=(True, "Market open")
        ):
            res_bs = market_data.scan_live_option_signals(
                "nifty_breakout_bot",
                "NIFTY",
                apply_on="CE",
                timeframe="5m",
                strike_mode="ITM1_930",
                now_dt=datetime(2026, 12, 17, 10, 30, 5, tzinfo=market_data.IST),
            )
            self.assertFalse(res_bs["triggered"])
            self.assertIn("Real option OHLC unavailable", res_bs["blocked_reason"])

        # 2. Real Angel One option candles on 2026-12-17: 09:30H = 237.15, 10:25 close = 235.50 (< 237.15) -> MUST NOT trigger at 10:30
        real_opt_bars = [
            _bar("09:15", 221.0, 246.0, 180.0, 232.0),
            _bar("09:20", 220.0, 241.0, 211.0, 240.0),
            _bar("09:25", 237.0, 247.0, 222.0, 237.0),
            _bar("09:30", 237.0, 237.15, 200.5, 201.0),
            _bar("10:15", 211.0, 246.0, 207.5, 242.0),
            _bar("10:20", 240.75, 245.35, 217.55, 220.95),
            _bar("10:25", 222.0, 240.0, 222.0, 235.50),
        ]
        real_chart = {
            **bs_chart,
            "data_source": "angelone_option_candles",
            "synthetic_bs": False,
            "indicators": {"orb_930_high": 237.15},
            "candles": real_opt_bars,
        }
        with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=real_chart), mock.patch.object(
            market_data, "is_indian_market_open", return_value=(True, "Market open")
        ):
            res_real_1030 = market_data.scan_live_option_signals(
                "nifty_breakout_bot",
                "NIFTY",
                apply_on="CE",
                timeframe="5m",
                strike_mode="ITM1_930",
                now_dt=datetime(2026, 12, 17, 10, 30, 5, tzinfo=market_data.IST),
            )
            self.assertFalse(res_real_1030["triggered"])

            # 3. Stale closed bars (stopped at 10:15 breakout) evaluated at 10:30:05 MUST NOT trigger late entry
            stale_chart = {**real_chart, "candles": real_opt_bars[:5]}
            with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=stale_chart):
                res_stale = market_data.scan_live_option_signals(
                    "nifty_breakout_bot",
                    "NIFTY",
                    apply_on="CE",
                    timeframe="5m",
                    strike_mode="ITM1_930",
                    now_dt=datetime(2026, 12, 17, 10, 30, 5, tzinfo=market_data.IST),
                )
                self.assertFalse(res_stale["triggered"])
                self.assertIn("Closed bar stale", res_stale["blocked_reason"])

            # 4. When 10:30 genuinely closes above 237.15 (252.00), at 10:35:05 it triggers cleanly with audit fields
            real_chart_1035 = {
                **real_chart,
                "candles": real_opt_bars + [_bar("10:30", 236.5, 253.0, 223.5, 252.0)],
            }
            with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=real_chart_1035):
                # Inside first 2s (10:35:01) waits for finalization
                res_wait = market_data.scan_live_option_signals(
                    "nifty_breakout_bot",
                    "NIFTY",
                    apply_on="CE",
                    timeframe="5m",
                    strike_mode="ITM1_930",
                    now_dt=datetime(2026, 12, 17, 10, 35, 1, tzinfo=market_data.IST),
                )
                self.assertFalse(res_wait["triggered"])
                res_ok = market_data.scan_live_option_signals(
                    "nifty_breakout_bot",
                    "NIFTY",
                    apply_on="CE",
                    timeframe="5m",
                    strike_mode="ITM1_930",
                    now_dt=datetime(2026, 12, 17, 10, 35, 5, tzinfo=market_data.IST),
                )
                self.assertTrue(res_ok["triggered"])
                self.assertEqual(res_ok["chosen"]["data_source"], "angelone_option_candles")
                self.assertEqual(res_ok["chosen"]["trigger_bar_hhmm"], "10:30")
                self.assertEqual(res_ok["chosen"]["trigger_bar_close"], 252.0)

    def test_live_order_rejects_synthetic_bs_tick_price(self) -> None:
        from unittest import mock

        old_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "live_bs_guard.db")
            try:
                db.init_db()
                created = db.create_user("liveguard@algodesk.in", "Live Guard", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = 'ao_k', client_id = 'C1', access_token = 'jwt_tok'
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (uid,),
                    )
                    conn.commit()
                    fake_snap = {"tickers": {"NIFTY": {"price": 25500.0}, "SENSEX": {"price": 84000.0}, "INDIAVIX": {"price": 14.5}}}
                    with mock.patch.object(live_feed.live_stream, "get_snapshot", return_value=fake_snap), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(226.0, "live_bs_tick")
                    ), mock.patch.object(
                        brokers.instrument_master,
                        "resolve_option_contract",
                        return_value={"exchange": "NFO", "symbol_token": "48211", "tradingsymbol": "NIFTY22DEC2625450CE"},
                    ), mock.patch.object(
                        brokers.AngelOneClient,
                        "get_market_quote",
                        side_effect=RuntimeError("quote offline"),
                    ):
                        with self.assertRaises(RuntimeError) as ctx:
                            engine._place_order_core(
                                conn,
                                uid,
                                {
                                    "mode": "LIVE",
                                    "broker_code": "angelone",
                                    "strategy_slug": "nifty_breakout_bot",
                                    "index_symbol": "NIFTY",
                                    "strike": 25450,
                                    "option_type": "CE",
                                    "side": "BUY",
                                    "order_type": "LIMIT",
                                    "lots": 1,
                                },
                                enforce_market_hours=False,
                            )
                        self.assertIn("aborted synthetic Black-Scholes pricing", str(ctx.exception))
                finally:
                    conn.close()
            finally:
                db.DB_PATH = old_db

    def test_export_all_and_single_strategy_python_files(self) -> None:
        import io
        import threading
        import urllib.request
        import zipfile

        old_db = db.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            db.DB_PATH = os.path.join(td, "export_strat.db")
            try:
                db.init_db()
                created = db.create_user("export@algodesk.in", "Export User", "Secret123!")
                uid = created["user"]["id"]
                cookie = f"gammadesk_session={created['token']}"

                conn = db.get_conn()
                try:
                    conn.execute(
                        "UPDATE strategies SET target_pts = 28.0, sl_pts = 11.0, trail_trigger_pts = 18.0, trail_dist_pts = 7.0 WHERE user_id = ? AND slug = 'orb_30m'",
                        (uid,),
                    )
                    conn.commit()
                finally:
                    conn.close()

                srv = engine.ThreadingHTTPServer(("127.0.0.1", 0), engine.RequestHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    # 1. Batch ZIP export
                    req_zip = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/strategies/export-all",
                        headers={"Cookie": cookie, "X-Requested-With": "AlgoDeskSPA"},
                    )
                    with urllib.request.urlopen(req_zip, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.headers.get("Content-Type"), "application/zip")
                        self.assertIn(".zip", resp.headers.get("Content-Disposition", ""))
                        zip_bytes = resp.read()

                    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                        names = zf.namelist()
                        self.assertIn("README.md", names)
                        self.assertIn("strategies_manifest.json", names)
                        py_files = [n for n in names if n.endswith(".py")]
                        self.assertGreaterEqual(len(py_files), 14)

                        manifest = json.loads(zf.read("strategies_manifest.json").decode("utf-8"))
                        by_slug = {m["slug"]: m for m in manifest["strategies"]}
                        self.assertEqual(by_slug["orb_30m"]["trail_trigger_pts"], 18.0)
                        self.assertEqual(by_slug["orb_30m"]["trail_dist_pts"], 7.0)

                        # Every exported .py must compile cleanly & expose run_signal + STRATEGY_CONFIG
                        for py_name in py_files:
                            src = zf.read(py_name).decode("utf-8")
                            compile(src, py_name, "exec")
                            self.assertIn("STRATEGY_CONFIG", src)
                            self.assertIn("def evaluate_signal", src)
                            self.assertIn("def run_signal", src)

                        # Execute exported nifty_breakout_bot.py standalone
                        ns: dict = {}
                        exec(zf.read("nifty_breakout_bot.py").decode("utf-8"), ns)
                        sample_bars = [
                            {"ts": 1, "hhmm": "09:15", "date": "2026-12-17", "open": 200, "high": 220, "low": 195, "close": 210, "volume": 1000},
                            {"ts": 2, "hhmm": "09:20", "date": "2026-12-17", "open": 210, "high": 225, "low": 205, "close": 215, "volume": 1000},
                            {"ts": 3, "hhmm": "09:25", "date": "2026-12-17", "open": 215, "high": 230, "low": 210, "close": 225, "volume": 1000},
                            {"ts": 4, "hhmm": "09:30", "date": "2026-12-17", "open": 225, "high": 237.15, "low": 200, "close": 205, "volume": 1000},
                            {"ts": 5, "hhmm": "10:20", "date": "2026-12-17", "open": 240, "high": 245, "low": 217, "close": 220.95, "volume": 1000},
                            {"ts": 6, "hhmm": "10:25", "date": "2026-12-17", "open": 222, "high": 240, "low": 222, "close": 235.50, "volume": 1000},
                            {"ts": 7, "hhmm": "10:30", "date": "2026-12-17", "open": 236, "high": 236, "low": 236, "close": 236, "volume": 0},
                        ]
                        self.assertIsNone(ns["run_signal"](sample_bars))

                    # 2. Single .py export
                    req_one = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/strategies/orb_30m/export",
                        headers={"Cookie": cookie, "X-Requested-With": "AlgoDeskSPA"},
                    )
                    with urllib.request.urlopen(req_one, timeout=5) as resp_one:
                        self.assertEqual(resp_one.status, 200)
                        self.assertIn("orb_30m.py", resp_one.headers.get("Content-Disposition", ""))
                        one_src = resp_one.read().decode("utf-8")
                        self.assertIn('"trail_trigger_pts": 18.0', one_src)
                        compile(one_src, "orb_30m.py", "exec")
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                db.DB_PATH = old_db

    def test_encrypted_angelone_client_decrypts_for_candles_and_live_scan(self) -> None:
        from datetime import datetime
        from unittest import mock

        old_db = db.DB_PATH
        market_data._CACHE.clear()
        market_data._CACHE_BUCKETS.clear()
        market_data._AO_FAIL_COOLDOWN.clear()
        market_data._LAST_GOOD_AO_CANDLES.clear()
        market_data._LAST_GOOD_OPT_SESSIONS.clear()
        try:
            with tempfile.TemporaryDirectory() as td:
                db.DB_PATH = os.path.join(td, "enc_ao_test.db")
                db.init_db()
                created = db.create_user("enc_ao@gammadesk.in", "Enc Trader", "Secret123!")
                uid = created["user"]["id"]

                conn = db.get_conn()
                try:
                    ts_now = db.now_ist_iso()
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = ?, client_id = 'C999', access_token = ?, feed_token = ?, last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (
                            db.encrypt_secret("PLAIN_API_KEY_123"),
                            db.encrypt_secret("PLAIN_JWT_TOK_456"),
                            db.encrypt_secret("PLAIN_FEED_789"),
                            ts_now,
                            uid,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()

                # 1. _get_connected_angelone_client MUST decrypt enc:v1:... before creating AngelOneClient
                ao = market_data._get_connected_angelone_client(user_id=uid)
                self.assertIsNotNone(ao)
                assert ao is not None
                self.assertEqual(ao.api_key, "PLAIN_API_KEY_123")
                self.assertEqual(ao.jwt_token, "PLAIN_JWT_TOK_456")

                # 2. End-to-end scan_live_option_signals & _execute_strategy_scan in LIVE mode
                #    verify decrypted credentials reach AngelOneClient and manual scan rejects live_bs_tick
                tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(td, "enc_master.json"))
                tmp_master.load_from_rows(
                    [
                        {
                            "token": "61101",
                            "symbol": "NIFTY22DEC2625450CE",
                            "name": "NIFTY",
                            "expiry": "22DEC2026",
                            "strike": "2545000.000000",
                            "lotsize": "65",
                            "instrumenttype": "OPTIDX",
                            "exch_seg": "NFO",
                        }
                    ]
                )
                seen_auths: list[tuple[str, str]] = []

                def fake_candles(self_c, exchange, symboltoken, interval, fromdate, todate):
                    seen_auths.append((self_c.api_key, self_c.jwt_token))
                    if exchange == "NSE":
                        return {
                            "candles": [
                                ["2026-12-17T09:15:00+05:30", 25480.0, 25510.0, 25470.0, 25490.0, 0],
                                ["2026-12-17T09:20:00+05:30", 25490.0, 25505.0, 25480.0, 25495.0, 0],
                                ["2026-12-17T09:25:00+05:30", 25495.0, 25515.0, 25485.0, 25500.0, 0],
                                ["2026-12-17T09:30:00+05:30", 25500.0, 25520.0, 25490.0, 25495.0, 0],
                                ["2026-12-17T09:35:00+05:30", 25495.0, 25540.0, 25490.0, 25535.0, 0],
                            ],
                            "latency_ms": 8,
                        }
                    return {
                        "candles": [
                            ["2026-12-17T09:15:00+05:30", 210.0, 220.0, 200.0, 215.0, 1000],
                            ["2026-12-17T09:20:00+05:30", 215.0, 225.0, 210.0, 220.0, 1000],
                            ["2026-12-17T09:25:00+05:30", 220.0, 228.0, 212.0, 222.0, 1000],
                            ["2026-12-17T09:30:00+05:30", 222.0, 237.15, 205.0, 218.0, 1000],
                            ["2026-12-17T09:35:00+05:30", 218.0, 245.0, 216.0, 242.50, 1200],
                        ],
                        "latency_ms": 9,
                    }

                now_test = datetime(2026, 12, 17, 9, 40, 5, tzinfo=market_data.IST)
                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    brokers.AngelOneClient, "get_candle_data", fake_candles
                ), mock.patch.object(
                    market_data, "_fetch_angelone_market_snapshot", return_value=None
                ):
                    res = market_data.scan_live_option_signals(
                        "nifty_breakout_bot",
                        "NIFTY",
                        apply_on="CE",
                        timeframe="5m",
                        strike_mode="ITM1_930",
                        now_dt=now_test,
                        user_id=uid,
                    )
                self.assertTrue(res["triggered"])
                self.assertEqual(res["data_source"], "angelone_option_candles")
                self.assertTrue(len(seen_auths) >= 2)
                for ak, jwt in seen_auths:
                    self.assertEqual((ak, jwt), ("PLAIN_API_KEY_123", "PLAIN_JWT_TOK_456"))

                # Verify manual _execute_strategy_scan in LIVE mode rejects live_bs_tick instead of passing cached price
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE strategies SET mode = 'LIVE' WHERE user_id = ? AND slug = 'nifty_breakout_bot'", (uid,))
                    conn.commit()
                    with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                        db, "now_ist", return_value=now_test
                    ), mock.patch.object(
                        market_data, "is_indian_market_open", return_value=(True, "Market open")
                    ), mock.patch.object(
                        market_data, "scan_live_option_signals", return_value=res
                    ), mock.patch.object(
                        live_feed.live_stream, "get_snapshot", return_value={"tickers": {"NIFTY": {"price": 25535.0}, "INDIAVIX": {"price": 14.0}}}
                    ), mock.patch.object(
                        live_feed.live_stream, "get_option_ltp", return_value=(243.0, "live_bs_tick")
                    ), mock.patch.object(
                        brokers.AngelOneClient, "get_market_quote", side_effect=RuntimeError("Quote unavailable")
                    ):
                        with self.assertRaises(RuntimeError) as ctx:
                            engine._execute_strategy_scan(conn, uid, "nifty_breakout_bot", {"force_execute": False})
                        self.assertIn("aborted synthetic Black-Scholes", str(ctx.exception))
                finally:
                    conn.close()
        finally:
            db.DB_PATH = old_db

    def test_angelone_no_yahoo_fallback_and_stale_completed_bar_handling(self) -> None:
        from datetime import datetime
        from unittest import mock

        old_db = db.DB_PATH
        market_data._CACHE.clear()
        market_data._CACHE_BUCKETS.clear()
        market_data._AO_FAIL_COOLDOWN.clear()
        market_data._LAST_GOOD_AO_SNAP.clear()
        market_data._LAST_GOOD_AO_CANDLES.clear()
        market_data._LAST_GOOD_OPT_SESSIONS.clear()
        try:
            with tempfile.TemporaryDirectory() as td:
                db.DB_PATH = os.path.join(td, "ao_strict.db")
                db.init_db()
                created = db.create_user("strict@gammadesk.in", "Strict User", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    ts_now = db.now_ist_iso()
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = ?, client_id = 'C777', access_token = ?, feed_token = ?, last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (
                            db.encrypt_secret("AK_STRICT"),
                            db.encrypt_secret("JWT_STRICT"),
                            db.encrypt_secret("FEED_STRICT"),
                            ts_now,
                            uid,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()

                tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(td, "strict_master.json"))
                tmp_master.load_from_rows(
                    [
                        {
                            "token": "61201",
                            "symbol": "NIFTY22DEC2625600PE",
                            "name": "NIFTY",
                            "expiry": "22DEC2026",
                            "strike": "2560000.000000",
                            "lotsize": "65",
                            "instrumenttype": "OPTIDX",
                            "exch_seg": "NFO",
                        }
                    ]
                )

                good_quote = {
                    "quotes": {
                        "NSE:99926000": {"exchange": "NSE", "symbolToken": "99926000", "ltp": 25550.0, "close": 25600.0, "open": 25580.0},
                        "BSE:99919000": {"exchange": "BSE", "symbolToken": "99919000", "ltp": 84100.0, "close": 84200.0, "open": 84150.0},
                        "NSE:99926017": {"exchange": "NSE", "symbolToken": "99926017", "ltp": 14.5, "close": 14.5, "open": 14.5},
                    },
                    "latency_ms": 12,
                }

                # 1. Transient snapshot quote error MUST reuse cached AngelOne SmartAPI snapshot (never drop to Yahoo Fallback)
                with mock.patch.object(
                    market_data, "fetch_yahoo_chart", side_effect=AssertionError("Yahoo must not be called when Angel One connected")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ):
                    with mock.patch.object(brokers.AngelOneClient, "get_market_quote", return_value=good_quote):
                        s1 = market_data.get_live_market_snapshot()
                        self.assertEqual(s1["data_source"], "AngelOne SmartAPI")
                    market_data._CACHE.pop("ao:snapshot", None)
                    with mock.patch.object(brokers.AngelOneClient, "get_market_quote", side_effect=RuntimeError("exceeding access rate")):
                        s2 = market_data.get_live_market_snapshot()
                        self.assertEqual(s2["data_source"], "AngelOne SmartAPI")
                        self.assertEqual(s2["tickers"]["NIFTY"]["price"], 25550.0)

                # 2. If Angel One spot get_candle_data fails transiently, MUST NOT call Yahoo and MUST still resolve Angel One option candles via live AO spot
                now_925 = datetime(2026, 12, 18, 9, 25, 10, tzinfo=market_data.IST)
                opt_calls = {"n": 0}

                def spot_fail_opt_ok(self_c, exchange, symboltoken, interval, fromdate, todate):
                    if exchange == "NSE":
                        raise RuntimeError("Transient spot historical error")
                    opt_calls["n"] += 1
                    return {
                        "candles": [
                            ["2026-12-18T09:15:00+05:30", 145.0, 151.85, 140.0, 148.0, 20000],
                            ["2026-12-18T09:20:00+05:30", 148.0, 155.0, 147.0, 153.9, 25000],
                        ],
                        "latency_ms": 11,
                    }

                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    market_data, "fetch_yahoo_chart", side_effect=AssertionError("Yahoo must never run with Angel One connected")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    brokers.AngelOneClient, "get_market_quote", return_value=good_quote
                ), mock.patch.object(
                    brokers.AngelOneClient, "get_candle_data", spot_fail_opt_ok
                ):
                    ch = market_data.get_option_ohlc_candles(
                        "NIFTY",
                        strike=None,
                        option_type="PE",
                        interval="5m",
                        range_str="1d",
                        user_id=uid,
                        now_dt=now_925,
                    )
                    self.assertEqual(ch["data_source"], "angelone_option_candles")
                    self.assertEqual(ch["strike"], 25600)
                    self.assertEqual(ch["candles"][-1]["close"], 153.9)

                # 3. scan_live_option_signals accepts stale_fallback=True ONLY when completed bar >= expected_prev_closed_ts is already present
                completed_bars = [
                    {"ts": int(datetime(2026, 12, 18, 9, 15, tzinfo=market_data.IST).timestamp()), "time": "09:15", "hhmm": "09:15", "date": "2026-12-18", "open": 145.0, "high": 151.85, "low": 140.0, "close": 148.0, "volume": 20000},
                    {"ts": int(datetime(2026, 12, 18, 9, 20, tzinfo=market_data.IST).timestamp()), "time": "09:20", "hhmm": "09:20", "date": "2026-12-18", "open": 148.0, "high": 155.0, "low": 147.0, "close": 153.9, "volume": 25000},
                ]
                stale_with_fresh_bar = {
                    "index_symbol": "NIFTY",
                    "contract_symbol": "NIFTY 25600 PE",
                    "strike": 25600,
                    "option_type": "PE",
                    "interval": "5m",
                    "range": "1d",
                    "anchor_hhmm": "09:15",
                    "session_date": "2026-12-18",
                    "data_source": "angelone_option_candles",
                    "synthetic_bs": False,
                    "broker_opt_unavailable": False,
                    "stale_fallback": True,
                    "spot": 25550.0,
                    "spot_915_close": 25560.0,
                    "spot_anchor_close": 25560.0,
                    "itm1_ce": 25550,
                    "itm1_pe": 25600,
                    "vix": 14.5,
                    "indicators": {"orb_915_high": 151.85},
                    "candles": completed_bars,
                }
                with mock.patch.object(market_data, "get_option_ohlc_candles", return_value=stale_with_fresh_bar), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ):
                    ok_scan = market_data.scan_live_option_signals(
                        "orb_breakout",
                        "NIFTY",
                        apply_on="PE",
                        timeframe="5m",
                        now_dt=now_925,
                        user_id=uid,
                    )
                    self.assertTrue(ok_scan["triggered"])
                    self.assertEqual(ok_scan["chosen"]["trigger_bar_hhmm"], "09:20")

                    # Missing the 09:25 closed bar when evaluated at 09:30:10 -> MUST still block stale_fallback
                    now_930 = datetime(2026, 12, 18, 9, 30, 10, tzinfo=market_data.IST)
                    blocked_scan = market_data.scan_live_option_signals(
                        "orb_breakout",
                        "NIFTY",
                        apply_on="PE",
                        timeframe="5m",
                        now_dt=now_930,
                        user_id=uid,
                    )
                    self.assertFalse(blocked_scan["triggered"])
                    self.assertIn("stale fallback active", blocked_scan["blocked_reason"])
        finally:
            db.DB_PATH = old_db
            market_data._CACHE.clear()
            market_data._CACHE_BUCKETS.clear()
            market_data._AO_FAIL_COOLDOWN.clear()
            market_data._LAST_GOOD_AO_SNAP.clear()
            market_data._LAST_GOOD_AO_CANDLES.clear()
            market_data._LAST_GOOD_OPT_SESSIONS.clear()

    def test_angelone_ws_bar_aggregation_and_dhan_live_coexistence(self) -> None:
        import struct
        import time
        from datetime import datetime, timedelta
        from unittest import mock

        old_db = db.DB_PATH
        market_data._CACHE.clear()
        market_data._CACHE_BUCKETS.clear()
        market_data._AO_FAIL_COOLDOWN.clear()
        market_data._LAST_GOOD_AO_SNAP.clear()
        market_data._LAST_GOOD_AO_CANDLES.clear()
        market_data._LAST_GOOD_OPT_SESSIONS.clear()
        market_data._AO_GLOBAL_RL_UNTIL = 0.0

        def _make_ao_packet(mode: int, exch_type: int, token: str, seq: int, exch_ms: int, ltp: float, vol_today: int = 0) -> bytes:
            tok_b = token.encode("ascii")[:25].ljust(25, b"\x00")
            head = struct.pack("<BB25sqqq", mode, exch_type, tok_b, seq, exch_ms, int(round(ltp * 100)))
            if mode == 1:
                return head
            tail = struct.pack("<qqq", 75, int(round(ltp * 100)), int(vol_today))
            return head + tail

        stream = live_feed.live_stream
        stream.clear_angelone_ws()
        try:
            # 1. Binary parser supports Mode 1 (51B) and Mode 2 Quote (75B with volume_today)
            t_0920_dt = datetime(2026, 12, 18, 9, 20, 10, tzinfo=market_data.IST)
            ms_0920 = int(t_0920_dt.timestamp() * 1000)
            p1 = _make_ao_packet(1, 2, "61201", 1, ms_0920, 148.5)
            self.assertEqual(len(p1), 51)
            d1 = live_feed.parse_angelone_binary_tick(p1)
            self.assertIsNotNone(d1)
            assert d1 is not None
            self.assertEqual(d1["ltp"], 148.5)
            self.assertIsNone(d1["volume_today"])

            p2 = _make_ao_packet(2, 2, "61201", 2, ms_0920, 152.25, vol_today=120000)
            self.assertEqual(len(p2), 75)
            d2 = live_feed.parse_angelone_binary_tick(p2)
            self.assertIsNotNone(d2)
            assert d2 is not None
            self.assertEqual(d2["ltp"], 152.25)
            self.assertEqual(d2["volume_today"], 120000)

            # 2. LiveMarketStream records 1m bars & computes exact delta_vol across minutes and resamples to 5m
            t_0920_ts = t_0920_dt.timestamp()
            with stream._lock:
                stream._ws_connected = True
                stream._ws_connected_since = t_0920_ts - 60.0
                stream._ws_token_sub_since["2:61201"] = t_0920_ts - 60.0
                stream._ws_last_tick_ts = time.time()
                # First tick baseline volume = 100000 (delta_vol=0), second tick = 104500 (+4500), next min = 112000 (+7500)
                stream._record_ws_1m_bar("2:61201", t_0920_ts, 149.0, volume_today=100000)
                stream._record_ws_1m_bar("2:61201", t_0920_ts + 25.0, 156.5, volume_today=104500)
                stream._record_ws_1m_bar("2:61201", t_0920_ts + 75.0, 154.0, volume_today=112000)
                # Weekend/post-close tick must be ignored
                sat_ts = datetime(2026, 12, 19, 10, 0, tzinfo=market_data.IST).timestamp()
                stream._record_ws_1m_bar("2:61201", sat_ts, 999.0, volume_today=500000)

            ws_5m, covered_since, ws_live = stream.get_ws_resampled_candles(
                "NFO", "61201", interval="5m", range_str="1d", session_date="2026-12-18"
            )
            self.assertTrue(ws_live)
            self.assertGreater(covered_since, 0.0)
            self.assertEqual(len(ws_5m), 1)
            self.assertEqual(ws_5m[0]["hhmm"], "09:20")
            self.assertEqual(ws_5m[0]["open"], 149.0)
            self.assertEqual(ws_5m[0]["high"], 156.5)
            self.assertEqual(ws_5m[0]["low"], 149.0)
            self.assertEqual(ws_5m[0]["close"], 154.0)
            self.assertEqual(ws_5m[0]["volume"], 12000)

            # 3. fetch_angelone_candles builds bar rollover (09:20 closed at 09:25:05) from WS + _LAST_GOOD_AO_CANDLES with ZERO REST calls
            with tempfile.TemporaryDirectory() as td:
                db.DB_PATH = os.path.join(td, "ws_dhan.db")
                db.init_db()
                created = db.create_user("hybrid@gammadesk.in", "Hybrid User", "Secret123!")
                uid = created["user"]["id"]
                conn = db.get_conn()
                try:
                    ts_now = db.now_ist_iso()
                    # Angel One CONNECTED (not primary) for Paper/Market Data
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', api_key = ?, client_id = 'C999', access_token = ?, feed_token = ?, is_primary = 0, last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'angelone'
                        """,
                        (
                            db.encrypt_secret("AK_HYBRID"),
                            db.encrypt_secret("JWT_HYBRID"),
                            db.encrypt_secret("FEED_HYBRID"),
                            ts_now,
                            uid,
                        ),
                    )
                    # Dhan CONNECTED & PRIMARY (is_primary=1) for LIVE execution
                    conn.execute(
                        """
                        UPDATE broker_connections
                        SET status = 'CONNECTED', client_id = 'DHAN123', access_token = ?, is_primary = 1, last_verified_at = ?
                        WHERE user_id = ? AND broker_code = 'dhan'
                        """,
                        (db.encrypt_secret("DHAN_JWT_XYZ"), ts_now, uid),
                    )
                    conn.commit()
                finally:
                    conn.close()

                ao_client = brokers.AngelOneClient("AK_HYBRID", "JWT_HYBRID")
                # Backfill REST only once at 09:20:05 returning 09:15 bar
                rest_calls = {"n": 0}

                def fake_get_candle_data(exch, tok, interval, w_from, w_to):
                    rest_calls["n"] += 1
                    return {
                        "candles": [
                            ["2026-12-18T09:15:00+05:30", 145.0, 151.85, 140.0, 148.0, 20000],
                        ],
                        "latency_ms": 14,
                    }

                class _FakeDT(datetime):
                    current = datetime(2026, 12, 18, 9, 20, 5, tzinfo=market_data.IST)

                    @classmethod
                    def now(cls, tz=None):
                        return cls.current if tz is None else cls.current.astimezone(tz)

                with mock.patch.object(ao_client, "get_candle_data", side_effect=fake_get_candle_data), mock.patch.object(
                    market_data, "datetime", _FakeDT
                ):
                    first_res = market_data.fetch_angelone_candles(ao_client, "NFO", "61201", interval="5m", range_str="1d", ttl_seconds=120)
                    self.assertEqual(rest_calls["n"], 1)
                    self.assertEqual([c["hhmm"] for c in first_res["candles"]], ["09:15", "09:20"])

                    # Advance clock past 09:25 bar rollover; cache bucket changes, MUST merge WS bar 09:20 with 0 REST calls!
                    _FakeDT.current = datetime(2026, 12, 18, 9, 25, 5, tzinfo=market_data.IST)
                    with stream._lock:
                        stream._ws_last_tick_ts = time.time()
                    rollover_res = market_data.fetch_angelone_candles(ao_client, "NFO", "61201", interval="5m", range_str="1d", ttl_seconds=120)
                    self.assertEqual(rest_calls["n"], 1)
                    self.assertTrue(rollover_res.get("ws_aggregated"))
                    self.assertEqual([c["hhmm"] for c in rollover_res["candles"]], ["09:15", "09:20"])
                    self.assertEqual(rollover_res["candles"][-1]["close"], 154.0)
                    self.assertEqual(rollover_res["candles"][-1]["volume"], 12000)

                # 4. Dual-broker coexistence: Paper scan uses Angel One data; LIVE scan places order via Dhan (primary)
                tmp_master = brokers.InstrumentMasterCache(cache_path=os.path.join(td, "hybrid_master.json"))
                tmp_master.load_from_rows(
                    [
                        {
                            "token": "61201",
                            "symbol": "NIFTY22DEC2625600PE",
                            "name": "NIFTY",
                            "expiry": "22DEC2026",
                            "strike": "2560000.000000",
                            "lotsize": "65",
                            "instrumenttype": "OPTIDX",
                            "exch_seg": "NFO",
                        }
                    ]
                )
                good_quote = {
                    "quotes": {
                        "NSE:99926000": {"exchange": "NSE", "symbolToken": "99926000", "ltp": 25550.0, "close": 25600.0, "open": 25580.0},
                        "BSE:99919000": {"exchange": "BSE", "symbolToken": "99919000", "ltp": 84100.0, "close": 84200.0, "open": 84150.0},
                        "NSE:99926017": {"exchange": "NSE", "symbolToken": "99926017", "ltp": 14.5, "close": 14.5, "open": 14.5},
                    },
                    "latency_ms": 9,
                }
                now_925 = datetime(2026, 12, 18, 9, 25, 10, tzinfo=market_data.IST)
                dhan_orders: list[tuple] = []

                class _FakeScanDT(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return now_925 if tz is None else now_925.astimezone(tz)

                def fake_dhan_place(self_d, exchange_segment, security_id, side, qty, order_type, price=0.0, product_type="INTRADAY"):
                    dhan_orders.append((exchange_segment, security_id, side, qty, order_type, price))
                    return {"order_id": "DHAN_ORD_9001", "latency_ms": 18}

                def fake_hybrid_candles(exch, tok, interval, w_from, w_to):
                    if exch == "NSE":
                        return {
                            "candles": [
                                ["2026-12-18T09:15:00+05:30", 25580.0, 25590.0, 25540.0, 25560.0, 0],
                                ["2026-12-18T09:20:00+05:30", 25560.0, 25570.0, 25530.0, 25545.0, 0],
                            ],
                            "latency_ms": 8,
                        }
                    return {
                        "candles": [
                            ["2026-12-18T09:15:00+05:30", 145.0, 151.85, 140.0, 148.0, 20000],
                            ["2026-12-18T09:20:00+05:30", 148.0, 156.50, 147.0, 154.0, 12000],
                        ],
                        "latency_ms": 10,
                    }

                market_data._CACHE.clear()
                market_data._CACHE_BUCKETS.clear()
                market_data._LAST_GOOD_AO_CANDLES.clear()

                with mock.patch.object(brokers, "instrument_master", tmp_master), mock.patch.object(
                    market_data, "fetch_yahoo_chart", side_effect=AssertionError("Yahoo must not be called")
                ), mock.patch.object(
                    market_data, "is_indian_market_open", return_value=(True, "Market open")
                ), mock.patch.object(
                    market_data, "datetime", _FakeScanDT
                ), mock.patch.object(
                    db, "now_ist", return_value=now_925
                ), mock.patch.object(
                    brokers.AngelOneClient, "get_market_quote", return_value=good_quote
                ), mock.patch.object(
                    brokers.AngelOneClient, "get_candle_data", side_effect=fake_hybrid_candles
                ), mock.patch.object(
                    live_feed.live_stream, "get_option_ltp", return_value=(154.5, "angelone_ws")
                ), mock.patch.object(
                    brokers.DhanHQClient, "place_order", fake_dhan_place
                ):
                    conn = db.get_conn()
                    try:
                        # Paper mode strategy scan -> uses Angel One candles, places PAPER trade
                        conn.execute(
                            "UPDATE strategies SET mode = 'PAPER', index_symbol = 'NIFTY', apply_on = 'PE', timeframe = '5m', no_trade_start = '', no_trade_end = '' WHERE user_id = ? AND slug = 'orb_breakout'",
                            (uid,),
                        )
                        conn.commit()
                        p_status, p_res = engine._execute_strategy_scan(conn, uid, "orb_breakout", {})
                        self.assertEqual(p_status, 200)
                        self.assertTrue(p_res["triggered"])
                        self.assertEqual(p_res["mode"], "PAPER")
                        self.assertTrue(str(p_res["order"]["broker_order_id"]).startswith("PPR"))
                        self.assertEqual(len(dhan_orders), 0)
                        p_ord = conn.execute(
                            "SELECT broker_code FROM orders WHERE user_id = ? AND broker_order_id = ?",
                            (uid, p_res["order"]["broker_order_id"]),
                        ).fetchone()
                        self.assertEqual(p_ord["broker_code"], "paper")
                        p_log = conn.execute(
                            "SELECT message FROM logs WHERE user_id = ? AND source = 'orb_breakout' AND level = 'SIGNAL' ORDER BY id DESC LIMIT 1",
                            (uid,),
                        ).fetchone()
                        self.assertIn("src=angelone_option_candles", p_log["message"])

                        # Switch to LIVE mode -> still scans Angel One option candles, routes live order to Dhan!
                        conn.execute("DELETE FROM positions WHERE user_id = ?", (uid,))
                        conn.execute("UPDATE strategies SET mode = 'LIVE' WHERE user_id = ? AND slug = 'orb_breakout'", (uid,))
                        conn.commit()
                        l_status, l_res = engine._execute_strategy_scan(conn, uid, "orb_breakout", {})
                        self.assertEqual(l_status, 200)
                        self.assertTrue(l_res["triggered"])
                        self.assertEqual(l_res["mode"], "LIVE")
                        self.assertEqual(l_res["order"]["broker_order_id"], "DHAN_ORD_9001")
                        l_ord = conn.execute(
                            "SELECT broker_code FROM orders WHERE user_id = ? AND broker_order_id = ?",
                            (uid, l_res["order"]["broker_order_id"]),
                        ).fetchone()
                        self.assertEqual(l_ord["broker_code"], "dhan")
                        self.assertEqual(len(dhan_orders), 1)
                        self.assertEqual(dhan_orders[0][0], "NSE_FNO")
                        self.assertEqual(dhan_orders[0][2], "BUY")
                    finally:
                        conn.close()
        finally:
            db.DB_PATH = old_db
            stream.clear_angelone_ws()
            market_data._CACHE.clear()
            market_data._CACHE_BUCKETS.clear()
            market_data._AO_FAIL_COOLDOWN.clear()
            market_data._LAST_GOOD_AO_SNAP.clear()
            market_data._LAST_GOOD_AO_CANDLES.clear()
            market_data._LAST_GOOD_OPT_SESSIONS.clear()
            market_data._AO_GLOBAL_RL_UNTIL = 0.0


if __name__ == "__main__":
    unittest.main()
