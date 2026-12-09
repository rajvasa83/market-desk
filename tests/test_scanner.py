import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

os.environ.setdefault("MARKET_DESK_DATA", tempfile.mkdtemp(prefix="desk-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

os.environ["MARKET_DESK_OFFLINE"] = "1"
from desk import analyst, core, engine, scanner, server, service, sources  # noqa: E402
from desk import indicators as ta  # noqa: E402
from desk import strategies as S  # noqa: E402

engine.notify = lambda *a: None  # no pop-ups from tests

TABLES = ("quotes", "daily", "filings", "predictions", "plans", "alerts", "runs", "kv", "stocks", "findings",
          "reports", "gems", "changes", "news", "events", "bars", "signals", "strategy_state", "fundamentals",
          "backtests", "index_daily", "universe", "touchline")
FLAT = (100, 101, 99, 100, 1000)


def ist(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=core.IST).timestamp()


def daily(rows, start="2026-01-05", end=None) -> pd.DataFrame:
    idx = pd.bdate_range(start=None if end else start, end=end, periods=len(rows))
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx).astype(float)


def minutes_day(day: str, fn, n: int = 375) -> pd.DataFrame:
    idx = pd.date_range(f"{day} 09:15", periods=n, freq="min")
    return pd.DataFrame([fn(i) for i in range(n)], columns=["open", "high", "low", "close", "volume"],
                        index=idx).astype(float)


def calm(i: int, base: float = 100.0, volume: float = 1000):
    c = base + 0.05 * (i % 2)
    return (c, c + 0.05, c - 0.05, c, volume)


def store_daily(symbol: str, frame: pd.DataFrame, prev_close: bool = False) -> None:
    for stamp, r in frame.iterrows():
        core.run("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close, volume, prev_close, delivery_pct)"
                 " VALUES (?,?,?,?,?,?,?,?,?)", symbol, stamp.strftime("%Y-%m-%d"), r.open, r.high, r.low, r.close,
                 r.volume, r.close if prev_close else None, 50.0 if prev_close else None)


def store_minutes(symbol: str, frame: pd.DataFrame) -> None:
    for stamp, r in frame.iterrows():
        core.run("INSERT OR REPLACE INTO bars (symbol, tf, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)",
                 symbol, "1m", stamp.to_pydatetime().replace(tzinfo=core.IST).timestamp(), r.open, r.high, r.low,
                 r.close, r.volume)


class Base(unittest.TestCase):
    def setUp(self):
        for table in TABLES:
            core.run(f"DELETE FROM {table}")


def synthetic():
    """520 daily bars and 5 sessions of 1m bars (no drift), reproducible."""
    rng = np.random.default_rng(7)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, 520)))
    open_ = np.r_[100, close[:-1]] * (1 + rng.normal(0, 0.003, 520))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.005, 520)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.005, 520)))
    vol = rng.integers(800_000, 1_200_000, 520)
    d = daily(list(zip(open_, high, low, close, vol)), start="2024-12-02")
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]
    parts = []
    for day in days:
        price = 100 + np.cumsum(rng.normal(0, 0.05, 375))
        spread = np.abs(rng.normal(0, 0.04, 375))
        o = np.r_[price[0], price[:-1]]
        parts.append(pd.DataFrame({"open": o, "high": np.maximum(o, price) + spread, "low": np.minimum(o, price) - spread,
                                   "close": price, "volume": rng.integers(500, 1500, 375)},
                                  index=pd.date_range(f"{day} 09:15", periods=375, freq="min")))
    return d, pd.concat(parts)


class Toon(Base):
    def test_loader_counts(self):
        found = scanner.spec(reload=True)
        self.assertEqual((len(found["strategies"]), len(found["exits"]), len(found["categories"])), (191, 17, 10))
        self.assertEqual(found["strategies"]["B01"]["cat"], "BTST")
        self.assertEqual(found["exits"]["EX_BTST_L"]["id"], "EX_BTST_L")

    def test_cells_split_outside_quotes_and_unescape(self):
        self.assertEqual(scanner.split_cells('a|"b|c"|"d\\"e"|"x\\ny"|"p\\\\q"|'),
                         ["a", "b|c", 'd"e', "x\ny", "p\\q", ""])

    def test_row_and_count_mismatches_are_errors(self):
        with self.assertRaises(ValueError):
            scanner.parse_toon("t[1|]{a|b}:\n  x\n")
        with self.assertRaises(ValueError):
            scanner.parse_toon("t[2|]{a|b}:\n  x|y\n")
        self.assertEqual(scanner.parse_toon("meta:\n  title: x\n\nt[1|]{a|b}:\n  x|\"y|z\"\n"),
                         {"t": [{"a": "x", "b": "y|z"}]})


class Indicators(Base):
    def test_sma_and_ema_on_one_to_ten(self):
        s = pd.Series(np.arange(1.0, 11.0))
        self.assertTrue(ta.sma(s, 3).iloc[:2].isna().all())
        self.assertEqual(ta.sma(s, 3).iloc[-1], 9.0)
        ref = [1.0]
        for x in range(2, 11):
            ref.append(0.5 * x + 0.5 * ref[-1])  # span 3 -> alpha 0.5
        out = ta.ema(s, 3)
        self.assertTrue(out.iloc[:2].isna().all())
        self.assertAlmostEqual(out.iloc[-1], ref[-1], places=9)
        self.assertAlmostEqual(out.iloc[2], ref[2], places=9)

    def test_rsi_follows_wilders_recurrence(self):
        close = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28,
                 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
        gain = loss = None
        for prev, now in zip(close, close[1:]):
            up, down = max(now - prev, 0), max(prev - now, 0)
            gain = up if gain is None else gain + (up - gain) / 14
            loss = down if loss is None else loss + (down - loss) / 14
        expected = 100 - 100 / (1 + gain / loss)
        self.assertAlmostEqual(ta.rsi(pd.Series(close), 14).iloc[-1], expected, places=9)
        self.assertTrue(0 < expected < 100)
        self.assertEqual(ta.rsi(pd.Series(np.arange(1.0, 30.0)), 14).iloc[-1], 100.0)

    def test_atr_of_constant_range_bars(self):
        h, l, c = (pd.Series([v] * 30) for v in (101.0, 99.0, 100.0))
        out = ta.atr(h, l, c, 14)
        self.assertTrue(out.iloc[:13].isna().all())
        self.assertAlmostEqual(out.iloc[-1], 2.0, places=9)

    def test_hhv_excludes_the_current_bar_and_cross_needs_a_change_of_side(self):
        s = pd.Series([1.0, 5.0, 3.0, 9.0, 2.0])
        self.assertEqual(ta.hhv(s, 3).iloc[3], 5.0)
        self.assertEqual(ta.hhv(s, 3).iloc[4], 9.0)
        self.assertTrue(ta.hhv(s, 3).iloc[:3].isna().all())
        a, b = pd.Series([1.0, 2.0, 3.0, 2.0]), pd.Series([2.0] * 4)
        self.assertEqual(ta.xab(a, b).tolist(), [False, False, True, False])
        self.assertEqual(ta.xbl(a, b).tolist(), [False, False, False, False])
        self.assertEqual(ta.xbl(pd.Series([3.0, 1.0]), pd.Series([2.0, 2.0])).tolist(), [False, True])


class EveryRule(Base):
    def test_all_184_distinct_rules_evaluate_on_every_timeframe(self):
        d, m = synthetic()
        store = {}
        base = S.K(m, "1m", store)
        kd = S.K(d, "D", store, {}, {})
        rows = scanner.spec()["strategies"].values()
        seen = set()
        for tf in ("D", "3m", "5m", "15m"):
            k = kd if tf == "D" else base.other(tf)
            group = [r for r in rows if r["tf"] == tf]
            wanted = {r["dup_of"] if r["dup_of"] != "none" else r["id"] for r in group}
            found = S.evaluate(k, wanted)
            self.assertEqual(set(found), wanted, tf)
            for series in found.values():
                self.assertEqual((series.dtype, len(series)), (bool, len(k.idx)))
            seen |= set(found)
        distinct = {r["id"] for r in rows if r["dup_of"] == "none"}
        self.assertEqual(len(distinct), 184)
        self.assertEqual(seen, distinct)

    def test_no_rule_uses_a_bar_that_has_not_closed_yet(self):
        """Dropping the newest bar must not change any rule's value on the bars before it."""
        d, m = synthetic()
        rows = scanner.spec()["strategies"].values()
        for tf, cut in (("D", 1), ("5m", 5), ("15m", 15)):
            results = []
            for keep in (len(m), len(m) - cut):
                store = {}
                base = S.K(m.iloc[:keep], "1m", store)
                shorter = keep != len(m)
                k = S.K(d.iloc[:len(d) - int(shorter)], "D", store, {}, {}) if tf == "D" else base.other(tf)
                wanted = {r["dup_of"] if r["dup_of"] != "none" else r["id"] for r in rows if r["tf"] == tf}
                results.append(S.evaluate(k, wanted))
            full, short = results
            self.assertGreaterEqual(len(full), 8, tf)
            for sid in full:
                tail = 8
                self.assertEqual(full[sid].iloc[-tail - 1:-1].tolist(), short[sid].iloc[-tail:].tolist(), (tf, sid))

    def test_duplicates_point_at_a_distinct_rule(self):
        rows = scanner.spec()["strategies"]
        dups = {r["id"]: r["dup_of"] for r in rows.values() if r["dup_of"] != "none"}
        self.assertEqual(len(dups), 7)
        for target in dups.values():
            self.assertEqual(rows[target]["dup_of"], "none")


class Fires(Base):
    """Hand-built series that each rule must fire on, and must not fire on the bar before."""

    def test_p06_breaks_the_63_day_high_on_double_volume(self):
        rows = [FLAT] * 70 + [(100, 106, 100, 105, 2000)]
        fired = S.r_price_action(S.K(daily(rows), "D"))["P06"]
        self.assertEqual(fired.iloc[-2:].tolist(), [False, True])

    def test_m06_uptrend_touching_ema20(self):
        rows = [(100 + i - 0.5, 100 + i + 0.5, 100 + i - 1, 100 + i, 1000) for i in range(60)]
        e = S.K(daily(rows), "D").ema(20).iloc[-1]
        rows.append((e + 1, e + 3.5, e - 0.2, e + 3, 1000))
        fired = S.r_moving_average(S.K(daily(rows), "D"))["M06"]
        self.assertEqual(fired.iloc[-2:].tolist(), [False, True])

    def test_d14_breakout_retest_and_hold(self):
        rows = [FLAT] * 30 + [(100, 106, 100, 105, 1000)] + [(104, 105, 103, 104, 1000)] * 3 + [(102, 105, 101, 104, 1000)]
        fired = S.r_breakout(S.K(daily(rows), "D"))["D14"]
        self.assertEqual(fired.iloc[-2:].tolist(), [False, True])

    def test_p14_rally_base_rally_then_return_to_the_zone(self):
        rows = [FLAT] * 30 + [(100, 106.2, 99.8, 106, 2000)] + [(106, 106.8, 105.6, 106.2, 1000)] * 2 \
            + [(106.3, 112.2, 106.2, 112, 2500)] + [(112, 113, 111.5, 112.5, 1000)] * 2 + [(108, 108.5, 106, 107, 1000)]
        k = S.K(daily(rows), "D")
        fired = S.r_price_action(k)["P14"]
        self.assertEqual(fired.iloc[-2:].tolist(), [False, True])
        zone = k.zone("RBR")
        self.assertEqual((zone["top"].iloc[-1], zone["bottom"].iloc[-1]), (106.2, 105.6))
        stop, target, bars = scanner.levels("EX_ZONE_L", "L", k, len(rows) - 1, "P14")
        a = k.atr().iloc[-1]
        self.assertEqual((stop, bars), (round(105.6 - 0.25 * a, 2), 20))
        self.assertAlmostEqual(target, round(107 + 3 * (107 - stop), 2), places=2)

    def test_w22_rsi_double_top(self):
        rows, c = [], 100.0
        for i in range(40):
            c += 1 if i % 2 else -1
            rows.append((c, c + 0.3, c - 0.3, c, 1000))
        for step in [1, 1, 1, 1, -1.5, -1.5, 1, 1, 1, 0.8, -2]:
            c += step
            rows.append((c - step / 2, c + 0.3, c - 0.3, c, 1000))
        fired = S.r_swing(S.K(daily(rows), "D"))["W22"]
        self.assertEqual(fired.iloc[-2:].tolist(), [False, True])

    def test_c02_five_minute_cross_of_the_previous_days_high(self):
        days = ["2026-12-02", "2026-12-03", "2026-12-04"]
        frames = [minutes_day(days[0], calm), minutes_day(days[1], calm),
                  minutes_day(days[2], lambda i: (100, 110, 99.9, 100.1, 1000) if i == 100 else calm(i)),
                  minutes_day("2026-12-07", lambda i: (112, 112, 112, 112, 3000) if 200 <= i < 205 else calm(i))]
        store = {}
        S.K(pd.concat(frames), "1m", store)
        fired = S.r_scalp(store["1m"].other("5m"))["C02"]
        self.assertEqual([str(t) for t in fired[fired].index], ["2026-12-07 12:35:00"])

    def test_i19_gap_up_green_first_bar_then_break_of_its_high(self):
        def gapday(i):
            if i < 5:
                return (103, 104.5, 103, 104 if i == 4 else 103.8, 3000)
            return (105, 105, 105, 105, 1000) if 20 <= i < 25 else (103.5, 103.6, 103.4, 103.5, 1000)
        frames = [minutes_day(d, calm) for d in ("2026-12-02", "2026-12-03", "2026-12-04")] + \
                 [minutes_day("2026-12-07", gapday)]
        store = {}
        S.K(pd.concat(frames), "1m", store)
        k5 = store["1m"].other("5m")
        fired = S.r_intraday(k5)["I19"]
        self.assertEqual([str(t) for t in fired[fired].index], ["2026-12-07 09:35:00"])
        self.assertAlmostEqual(k5.gap().iloc[-1], 0.03, places=6)


class Levels(Base):
    """Constant bars: high 101, low 99, close 100, so ATR14 is 2 and every figure is checkable by hand."""

    def setUp(self):
        super().setUp()
        self.k = S.K(daily([FLAT] * 40), "D")

    def levels(self, exit_id, side="L", sid=None):
        return scanner.levels(exit_id, side, self.k, 39, sid)

    def test_long_exits(self):
        self.assertEqual(self.levels("EX_BTST_L"), (99.0, 102.0, 1))
        self.assertEqual(self.levels("EX_INTRA_L")[:2], (99.0, 102.0))
        self.assertEqual(self.levels("EX_SCALP_L"), (99.0, 101.5, 10))
        self.assertEqual(self.levels("EX_BO_L"), (98.0, 104.0, 10))
        self.assertEqual(self.levels("EX_MA_L"), (98.5, 103.0, 15))
        self.assertEqual(self.levels("EX_SWING_L"), (96.0, 108.0, 20))
        self.assertEqual(self.levels("EX_POS_L"), (85.0, None, 60))
        self.assertEqual(self.levels("WATCH"), (None, None, None))

    def test_short_exits_mirror(self):
        self.assertEqual(self.levels("EX_BTST_S", "S"), (101.0, 98.0, 1))
        self.assertEqual(self.levels("EX_SCALP_S", "S"), (101.0, 98.5, 10))
        self.assertEqual(self.levels("EX_BO_S", "S"), (102.0, 96.0, 10))
        self.assertEqual(self.levels("EX_SWING_S", "S"), (104.0, 92.0, 20))
        self.assertEqual(self.levels("EX_POS_S", "S"), (115.0, None, 60))

    def test_stop_on_the_wrong_side_falls_back_to_one_atr(self):
        rows = [FLAT] * 39 + [(99, 100, 100, 100, 1000)]  # closes at its low: low == close, so the stop would equal entry
        k = S.K(daily(rows), "D")
        stop, target, _ = scanner.levels("EX_BTST_L", "L", k, 39)
        self.assertLess(stop, 100)


class Applicable(Base):
    def stock(self, symbol):
        return next(s for s in core.watch_symbols() if s["symbol"] == symbol)

    def row(self, sid):
        return scanner.spec()["strategies"][sid]

    def test_unlisted_entry_is_skipped(self):
        self.assertFalse(scanner.applicable(self.stock("NSE"), self.row("P06")))

    def test_bse_symbol_gets_no_intraday_rules(self):
        asm = self.stock("ASMTEC")
        for sid in ("C01", "I01", "D04", "D19"):
            self.assertFalse(scanner.applicable(asm, self.row(sid), 50.0), sid)
        self.assertTrue(scanner.applicable(asm, self.row("P06")))

    def test_invits_only_get_ma_pos_and_t16(self):
        invit = self.stock("INDIGRID")
        self.assertTrue(scanner.applicable(invit, self.row("M06")))
        self.assertTrue(scanner.applicable(invit, self.row("T16")))
        self.assertFalse(scanner.applicable(invit, self.row("P06")))
        self.assertFalse(scanner.applicable(invit, self.row("B01")))

    def test_intraday_needs_five_crore_turnover(self):
        azad = self.stock("AZAD")
        self.assertFalse(scanner.applicable(azad, self.row("C01"), 4.9))
        self.assertFalse(scanner.applicable(azad, self.row("C01"), None))
        self.assertTrue(scanner.applicable(azad, self.row("C01"), 5.0))
        self.assertTrue(scanner.applicable(azad, self.row("P06"), None))

    def test_fundamental_rules_wait_for_fundamentals(self):
        azad = self.stock("AZAD")
        self.assertFalse(scanner.applicable(azad, self.row("F05"), None, False))
        self.assertTrue(scanner.applicable(azad, self.row("F05"), None, True))
        self.assertFalse(scanner.applicable(azad, self.row("T18"), None, False))


NOW = ist("2026-12-08 11:00")  # Tuesday, mid-session
EVENING = ist("2026-12-08 18:30")


def breakout_day(symbol="AZAD"):
    """80 flat sessions to Monday 7 Dec, then Tuesday's 1m bars (09:15 to 11:00) that break the 63-day high on 3x volume."""
    store_daily(symbol, daily([FLAT] * 80, end="2026-12-07"))
    bars = minutes_day("2026-12-08", lambda i: (100 if i == 0 else 105, 106, 100, 105, 30), n=106)
    store_minutes(symbol, bars)


class Scan(Base):
    def test_a_signal_is_written_once_and_is_provisional_on_the_forming_bar(self):
        breakout_day()
        first = scanner.scan(ids={"P06"}, now=NOW)
        self.assertEqual([(s["symbol"], s["strategy"], s["provisional"]) for s in first], [("AZAD", "P06", True)])
        self.assertEqual(scanner.scan(ids={"P06"}, now=NOW), [])
        saved = core.rows("SELECT * FROM signals")
        self.assertEqual(len(saved), 1)
        self.assertEqual((saved[0]["key"], saved[0]["day"], saved[0]["provisional"], saved[0]["tf"], saved[0]["price"],
                          saved[0]["side"], saved[0]["cat"]), ("P06:AZAD:2026-12-08", "2026-12-08", 1, "D", 105.0,
                                                               "long", "PA"))
        self.assertLess(saved[0]["stop"], saved[0]["price"])
        self.assertGreater(saved[0]["target"], saved[0]["price"])
        self.assertEqual(core.kv_get("scan_last")["new"], 0)  # the second run found nothing new

    def test_the_closed_bar_turns_it_final_with_the_closed_bars_price(self):
        breakout_day()
        scanner.scan(ids={"P06"}, now=NOW)
        store_daily("AZAD", daily([(100, 106, 100, 105.5, 3180)], start="2026-12-08"), prev_close=True)
        self.assertEqual(scanner.scan(ids={"P06"}, final=True, now=EVENING), [])
        saved = core.one("SELECT provisional, price FROM signals")
        self.assertEqual((saved["provisional"], saved["price"]), (0, 105.5))

    def test_a_provisional_signal_that_does_not_survive_the_close_is_removed(self):
        breakout_day()
        scanner.scan(ids={"P06"}, now=NOW)
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM signals")["n"], 1)
        store_daily("AZAD", daily([(100, 101, 99, 100.5, 1000)], start="2026-12-08"), prev_close=True)
        scanner.scan(ids={"P06"}, final=True, now=EVENING)
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM signals")["n"], 0)

    def test_final_leaves_earlier_final_signals_alone(self):
        breakout_day()
        store_daily("AZAD", daily([(100, 106, 100, 105.5, 3180)], start="2026-12-08"), prev_close=True)
        scanner.scan(ids={"P06"}, now=EVENING)
        scanner.scan(ids={"P06"}, final=True, now=EVENING)
        self.assertEqual(core.one("SELECT provisional FROM signals")["provisional"], 0)

    def test_disabled_strategies_do_not_run(self):
        breakout_day()
        core.run("INSERT INTO strategy_state (id, enabled, starred, updated) VALUES ('P06', 0, 0, 0)")
        self.assertEqual(scanner.scan(ids={"P06"}, now=NOW), [])

    def test_a_starred_strategy_raises_one_alert(self):
        breakout_day()
        core.run("INSERT INTO strategy_state (id, enabled, starred, updated) VALUES ('P06', 1, 1, 0)")
        scanner.scan(ids={"P06"}, now=NOW)
        scanner.scan(ids={"P06"}, now=NOW)
        found = core.rows("SELECT symbol, kind, message FROM alerts")
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["symbol"], found[0]["kind"]), ("AZAD", "signal"))
        self.assertIn("AZAD", found[0]["message"])

    def test_signals_never_wake_the_hourly_claude_run(self):
        self.assertTrue(service.worth_running("hourly"))
        engine.alert("sig:x", "AZAD", "signal", "m")
        self.assertTrue(service.worth_running("hourly"))
        engine.alert("k", "AZAD", "big move", "m")
        self.assertEqual(service.worth_running("hourly"), "")

    def test_a_broken_stock_does_not_stop_the_scan(self):
        breakout_day()
        core.run("INSERT INTO daily (symbol, date, open, high, low, close, volume) VALUES ('JASH','2026-12-07',?,?,?,?,?)",
                 None, None, None, None, None)
        self.assertEqual(len(scanner.scan(ids={"P06"}, now=NOW)), 1)

    def test_duplicates_fire_with_their_source_rule(self):
        breakout_day()
        got = {s["strategy"] for s in scanner.scan(ids={"P06", "D13"}, now=NOW)}  # D13 duplicates P06
        self.assertEqual(got, {"P06", "D13"})

    def test_fundamentals_switch_on_the_f_rules(self):
        rows = [(100 + 0.5 * i - 0.2, 100 + 0.5 * i + 0.3, 100 + 0.5 * i - 0.4, 100 + 0.5 * i, 1000) for i in range(300)]
        store_daily("AZAD", daily(rows, end="2026-12-08"))
        later = ist("2026-12-09 10:00")
        self.assertEqual(scanner.scan(ids={"F05"}, now=later), [])
        header = ["Name", "NSE Code", "ROE", "ROCE", "Debt / Eq", "P/E", "PEG", "OPM", "Mar Cap Rs.Cr.", "ROCE Prev",
                  "Industry PE", "EPS growth 3Years"]
        line = ["Azad Engineering Ltd", "AZAD", "21.5", "25", "0.1", "30", "0.8", "22", "5,000", "18", "35", "25"]
        self.assertEqual(scanner.import_fundamentals([header, line, ["Unknown Co", "ZZZZ", "1"] + [""] * 9]), 1)
        self.assertEqual(scanner.fundamentals()["AZAD"], {
            "roe": 21.5, "roce": 25.0, "de": 0.1, "pe": 30.0, "peg": 0.8, "opm": 22.0, "mcap_cr": 5000.0,
            "roce_prev": 18.0, "industry_pe": 35.0, "eps_g3": 25.0})
        self.assertEqual([s["strategy"] for s in scanner.scan(ids={"F05"}, now=later)], ["F05"])

    def test_fundamentals_match_by_company_name_when_there_is_no_code(self):
        self.assertEqual(scanner.import_fundamentals([["Name", "ROE", "Debt to equity"],
                                                      ["Capri Global Capital Ltd", "18", "3.1"]]), 1)
        self.assertEqual(scanner.fundamentals()["CGCL"], {"roe": 18.0, "de": 3.1})
        self.assertEqual(scanner.import_fundamentals([["Foo", "Bar"], ["a", "b"]]), 0)

    def test_market_wide_scan_covers_stocks_outside_the_watchlist(self):
        rows = [(100 + 0.5 * i - 0.2, 100 + 0.5 * i + 0.3, 100 + 0.5 * i - 0.4, 100 + 0.5 * i, 500_000) for i in range(300)]
        store_daily("ZZZ", daily(rows, end="2026-12-08"))
        store_daily("TINY", daily([(10, 10.5, 9.5, 10, 100)] * 300, end="2026-12-08"))  # price under 50
        found = scanner.scan_market(now=ist("2026-12-09 19:00"))
        self.assertTrue(found)
        self.assertEqual({s["symbol"] for s in found}, {"ZZZ"})


class Backtest(Base):
    @mock.patch.object(scanner, "trade_cost", return_value=0.1)
    def test_target_stop_and_tie_rules_in_the_walk(self, _cost):
        row = scanner.spec()["strategies"]["D12"]  # a breakout rule: stop low - 0.5 ATR, target 2R, 10 bars
        self.assertEqual(row["exit"], "EX_BO_L")

        def walk(bar):
            rows = [FLAT] * 40 + [FLAT, bar] + [FLAT] * 3
            k = S.K(daily(rows), "D")
            signal = pd.Series(False, k.idx)
            signal.iloc[39] = True
            return scanner._walk(row, k, signal)

        # stop 98, target 104 (ATR 2, signal bar low 99): entry at the next open, 100
        self.assertAlmostEqual(walk((100, 105, 99.5, 104, 1000))[0], 3.9, places=6)   # target hit: +4% less 0.1% cost
        self.assertAlmostEqual(walk((100, 101, 97, 99, 1000))[0], -2.1, places=6)     # stop hit
        self.assertAlmostEqual(walk((100, 105, 97, 99, 1000))[0], -2.1, places=6)     # both in one bar: the stop wins
        self.assertAlmostEqual(walk((97, 98, 96, 97, 1000))[0], -3.1, places=6)       # gaps through the stop: exits at the open

    def test_default_costs_are_realistic_for_nse(self):
        self.assertEqual((scanner.trade_cost(False), scanner.trade_cost(True)), (0.3, 0.12))
        with mock.patch.object(core, "config", return_value={"costs": {"daily_pct": 0.6}}):
            self.assertEqual(scanner.trade_cost(False), 0.6)

    def test_trade_log_and_random_entry_placebo(self):
        rows = [FLAT] * 70 + [(100, 106, 100, 105, 2500)] + [(105, 106, 104.5, 105.5, 1000)] * 12
        store_daily("AZAD", daily(rows, end="2026-12-07"))
        sink = {}
        scanner.backtest(["P06"], now=NOW, trade_sink=sink, placebo=5)
        self.assertEqual(len(sink["P06"]), 1)
        symbol, day, result = sink["P06"][0]
        self.assertEqual(symbol, "AZAD")
        self.assertRegex(day, r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("_placebo", sink)
        self.assertLessEqual(len(sink["_placebo"]["P06"]), 5)

    @mock.patch.object(scanner, "trade_cost", return_value=0.1)
    def test_backtest_saves_one_row_per_strategy_with_costs(self, _cost):
        rows = [FLAT] * 70 + [(100, 106, 100, 105, 2500)] + [(105, 106, 104.5, 105.5, 1000)] * 12
        store_daily("AZAD", daily(rows, end="2026-12-07"))
        out = scanner.backtest(["P06"], now=NOW)
        self.assertEqual(len(out), 1)
        saved = core.one("SELECT * FROM backtests WHERE strategy='P06'")
        self.assertEqual(saved["trades"], 1)
        # entry at the next open (105), no stop or target hit, exit at the close of the 10th bar (105.5), 0.1% cost
        self.assertAlmostEqual(saved["avg_pct"], round((105.5 / 105 - 1) * 100 - 0.1, 3), places=3)
        self.assertEqual((saved["win_pct"], saved["max_dd_pct"]), (100.0, 0.0))
        self.assertIn("small sample", saved["note"])

    def test_every_strategy_can_be_backtested_without_errors(self):
        d, m = synthetic()
        d.index = pd.bdate_range(end="2026-12-04", periods=len(d))
        store_daily("AZAD", d)
        store_minutes("AZAD", m)
        out = scanner.backtest("all", now=ist("2026-12-07 16:00"))
        self.assertEqual(len(out), 191)
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM backtests")["n"], 191)
        self.assertGreater(sum(r["trades"] for r in out), 0)

    def seed_backtests(self):
        for sid, trades, avg, pf in (("P06", 61, -0.03, 0.9), ("P12", 46, -1.5, 0.4), ("P19", 45, -2.8, None),
                                     ("B01", 45, 0.34, 1.4), ("S04", 12, -1.1, 0.5), ("W15", 82, -2.6, 0.3),
                                     ("C01", 80, -0.9, 0.5)):
            core.run("INSERT OR REPLACE INTO backtests (strategy, ran, trades, win_pct, avg_pct, pf, max_dd_pct, note) "
                     "VALUES (?,?,?,?,?,?,?,?)", sid, NOW, trades, 40.0, avg, pf, 5.0, "")
        core.run("INSERT OR REPLACE INTO strategy_state (id, enabled, starred, updated) VALUES ('W15', 1, 1, 0)")

    def test_prune_switches_off_only_proven_losers(self):
        self.seed_backtests()
        off = scanner.prune(now=NOW)
        self.assertEqual(sorted(o["strategy"] for o in off), ["P06", "P12", "P19"])
        st = scanner.state()
        self.assertEqual([st[i]["enabled"] for i in ("P06", "P12", "P19")], [0, 0, 0])
        self.assertEqual(st["B01"]["enabled"], 1)   # positive expectancy
        self.assertEqual(st["S04"]["enabled"], 1)   # too few trades to judge
        self.assertEqual(st["C01"]["enabled"], 1)   # intraday: a few days of 1m bars prove nothing
        self.assertEqual((st["W15"]["enabled"], st["W15"]["starred"]), (1, 1))   # starred: left alone
        self.assertEqual(scanner.prune(now=NOW), [])   # nothing new the second time
        core.run("INSERT OR REPLACE INTO strategy_state (id, enabled, starred, updated) VALUES ('P12', 1, 0, 0)")
        self.assertEqual([o["strategy"] for o in scanner.prune(now=NOW)], ["P12"])   # a switch-back lasts until the next prune


class Views(Base):
    def test_volume_table_has_the_expected_figures(self):
        breakout_day()
        sources.save_quote("AZAD", 105, 5.0, NOW, "t")
        row = next(r for r in scanner.volume_table(now=NOW) if r["symbol"] == "AZAD")
        for key in ("price", "change_pct", "day", "v_today", "va20", "vr", "vr_adj", "turnover_cr", "vwap",
                    "delivery_pct", "deliv_qty", "deliv_vr", "obv_up", "spike", "buy_sell"):
            self.assertIn(key, row)
        self.assertEqual((row["day"], row["v_today"], row["va20"], row["vr"]), ("2026-12-08", 3180, 1000, 3.18))
        self.assertAlmostEqual(row["vr_adj"], 3180 / (1000 * 105 / 375), places=2)
        self.assertAlmostEqual(row["turnover_cr"], 106 * 30 * 105 / 1e7, places=2)
        self.assertTrue(row["spike"])
        self.assertIsNone(row["buy_sell"])
        self.assertNotIn("NSE", [r["symbol"] for r in scanner.volume_table(now=NOW)])

    def test_volume_table_survives_a_stock_with_no_data(self):
        row = next(r for r in scanner.volume_table(now=NOW) if r["symbol"] == "JASH")
        self.assertIsNone(row["v_today"])
        self.assertFalse(row["spike"])

    def test_chart_has_bars_levels_and_the_signal_marks(self):
        breakout_day()
        scanner.scan(ids={"P06"}, now=NOW)
        ch = scanner.chart("AZAD", "D", now=NOW)
        for key in ("tf", "bars", "ema20", "ema50", "hhv20", "llv20", "hhv63", "sh1", "sl1", "signals", "status"):
            self.assertIn(key, ch)
        self.assertEqual((len(ch["bars"]), len(ch["ema20"]), ch["hhv20"], ch["hhv63"]), (81, 81, 101.0, 101.0))
        self.assertEqual(set(ch["bars"][-1]), {"t", "o", "h", "l", "c", "v"})
        self.assertEqual([(m["id"], m["side"]) for m in ch["signals"]], [("P06", "long")])
        self.assertEqual(ch["signals"][0]["t"], ch["bars"][-1]["t"])
        self.assertIn("Close 105 is 4.0% above the 20-bar high 101", ch["status"])
        short = scanner.chart("AZAD", "15m", now=NOW)
        self.assertEqual((short["tf"], len(short["bars"]) >= 2, short["hhv63"]), ("15m", True, None))

    def test_chart_with_no_data_returns_the_same_keys(self):
        ch = scanner.chart("JASH", "5m", now=NOW)
        self.assertEqual((ch["bars"], ch["signals"]), ([], []))
        self.assertEqual(scanner.chart("JASH", "bogus", now=NOW)["tf"], "D")

    def test_close_run_pack_lists_todays_signals_finals_first(self):
        for sid, provisional in (("P06", 1), ("P07", 0)):
            core.insert("signals", ts=1, day=core.today(), symbol="AZAD", strategy=sid, cat="PA", side="long", tf="D",
                        bar_ts=1, price=100.0, provisional=provisional, key=sid)
        pack = analyst.context("close")
        self.assertIn("Strategy scanner signals today (screens, not advice)", pack)
        self.assertLess(pack.index("AZAD P07"), pack.index("AZAD P06"))


class Schedule(Base):
    def at(self, text):
        return datetime.fromisoformat(text).replace(tzinfo=core.IST)

    def test_due_scans_through_a_trading_day(self):
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 09:10"), {}), [])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 09:16"), {}), ["intraday", "daily"])
        recent = {"intraday": self.at("2026-12-08 10:00").timestamp() - 30, "daily": self.at("2026-12-08 10:00").timestamp() - 30}
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 10:00"), recent), [])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 10:01"), recent), ["intraday"])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 10:05"), recent), ["intraday", "daily"])
        self.assertIn("btst", scanner.due_scans(self.at("2026-12-08 15:10"), {}))
        self.assertNotIn("btst", scanner.due_scans(self.at("2026-12-08 11:10"), {}))
        self.assertNotIn("btst", scanner.due_scans(self.at("2026-12-08 15:26"), {}))
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 15:36"), {}), ["snapshot"])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 15:36"), {"snapshot": "2026-12-08"}), [])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 18:05"), {}, bhav_today=False), [])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 18:05"), {}, bhav_today=True), ["final"])
        self.assertEqual(scanner.due_scans(self.at("2026-12-08 18:05"), {"final": "2026-12-08"}, bhav_today=True), [])

    def test_commodities_are_scanned_every_half_hour_even_on_weekends(self):
        saturday = self.at("2026-12-12 03:00")
        self.assertTrue(scanner.commodity_due(saturday, {}))
        self.assertFalse(scanner.commodity_due(saturday, {"commodity": saturday.timestamp() - 600}))
        self.assertTrue(scanner.commodity_due(saturday, {"commodity": saturday.timestamp() - 1800}))

    def test_weekends_are_quiet(self):
        self.assertEqual(scanner.due_scans(self.at("2026-12-12 10:00"), {}, bhav_today=True), [])


class Collectors(Base):
    def frame(self, closes, start="2026-12-08 09:15"):
        idx = pd.date_range(start, periods=len(closes), freq="min", tz="Asia/Kolkata")
        cols = pd.MultiIndex.from_product([["AZAD.NS", "^NSEI"], ["Open", "High", "Low", "Close", "Volume"]])
        data = np.array([[c, c + 1, c - 1, c, 10 * (n + 1), c, c + 1, c - 1, c, 0] for n, c in enumerate(closes)], float)
        return pd.DataFrame(data, index=idx, columns=cols)

    def test_one_minute_bars_are_stored_for_the_watchlist_only_and_the_forming_bar_updates(self):
        mapping = {"AZAD.NS": "AZAD", "^NSEI": "NIFTY"}
        self.assertEqual(sources.store_bars(self.frame([100, 101, 102]), mapping), 3)
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM bars")["n"], 3)
        self.assertEqual(core.one("SELECT COUNT(DISTINCT symbol) AS n FROM bars")["n"], 1)
        self.assertEqual(sources.store_bars(self.frame([100, 101, 105, 106]), mapping), 4)
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM bars")["n"], 4)
        last = core.one("SELECT close, tf, ts FROM bars WHERE ts = ?", ist("2026-12-08 09:17"))
        self.assertEqual((last["close"], last["tf"]), (105.0, "1m"))

    def test_history_never_overwrites_the_nse_price_file_and_skips_today(self):
        today = core.today()
        core.run("INSERT INTO daily (symbol, date, open, high, low, close, volume, prev_close, delivery_pct) "
                 "VALUES ('AZAD','2026-12-01',1,1,1,1,1,1,55)")
        idx = pd.DatetimeIndex(["2026-12-01", "2026-12-02", today])
        cols = pd.MultiIndex.from_product([["AZAD.NS"], ["Open", "High", "Low", "Close", "Volume"]])
        data = pd.DataFrame([[9, 9, 9, 9, 9]] * 3, index=idx, columns=cols, dtype=float)
        self.assertEqual(sources.store_history(data, {"AZAD.NS": "AZAD"}, today), 1)
        got = {r["date"]: r for r in core.rows("SELECT * FROM daily")}
        self.assertEqual((got["2026-12-01"]["close"], got["2026-12-01"]["delivery_pct"]), (1.0, 55.0))
        self.assertEqual(got["2026-12-02"]["close"], 9.0)
        self.assertNotIn(today, got)
        self.assertIn("history_backfill", sources.COLLECTORS)

    def test_backup_trims_bars_older_than_eight_days(self):
        for age in (10, 1):
            core.run("INSERT INTO bars (symbol, tf, ts, open, high, low, close, volume) VALUES ('AZAD','1m',?,1,1,1,1,1)",
                     time.time() - age * 86400)
        service.backup()
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM bars")["n"], 1)

    def test_deep_backfill_marks_itself_done(self):
        original, sources.bhavcopy = sources.bhavcopy, lambda days=40: days
        try:
            self.assertEqual(sources.bhav_deep(), 260)
        finally:
            sources.bhavcopy = original
        self.assertTrue(core.kv_get("bhav_deep"))


class Dashboard(Base):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def request(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=15) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def act(self, body):
        status, raw = self.request("/api/action", body, {"X-Desk": "1"})
        return status, json.loads(raw)

    def api(self, path):
        status, raw = self.request("/api/" + path)
        self.assertEqual(status, 200, path)
        return json.loads(raw)

    def signal(self, **over):
        values = dict(ts=time.time(), day=core.today(), symbol="AZAD", strategy="P06", cat="PA", side="long", tf="D",
                      bar_ts=1, price=100.0, stop=95.0, target=110.0, provisional=0, key=f"k{time.time_ns()}")
        return core.insert("signals", **{**values, **over})

    def test_new_pages_answer(self):
        breakout_day()
        scanner.scan(ids={"P06"}, now=NOW)
        page = self.api("scanner")
        self.assertEqual(len(page["strategies"]), 191)
        self.assertEqual(page["signals"][0]["name"], scanner.spec()["strategies"]["P06"]["name"])
        self.assertEqual(set(page["categories"]), set(scanner.spec()["categories"]))
        self.assertIn("rows", self.api("volume"))
        stock = self.api("stock?symbol=AZAD&tf=15m")
        self.assertEqual(stock["chart"]["tf"], "15m")
        self.assertIn("signals", stock)
        self.assertEqual(self.api("stock?symbol=AZAD")["chart"]["tf"], "D")
        self.assertIn("signals", self.api("live"))
        self.assertEqual(self.api("data")["tables"][-1]["name"], "backtests")
        for name in ("signals", "backtests"):
            self.assertEqual(self.request(f"/export/{name}.csv")[0], 200)

    def test_toggle_and_star_flip_and_unknown_ids_are_refused(self):
        self.assertEqual(self.act({"type": "strategy_toggle", "id": "P06"})[0], 200)
        self.assertEqual(scanner.state()["P06"], {"enabled": 0, "starred": 0})
        self.act({"type": "strategy_star", "id": "P06"})
        self.assertEqual(scanner.state()["P06"], {"enabled": 0, "starred": 1})
        self.act({"type": "strategy_toggle", "id": "P06"})
        self.assertEqual(scanner.state()["P06"], {"enabled": 1, "starred": 1})
        self.assertFalse(self.act({"type": "strategy_star", "id": "NOPE"})[1]["ok"])

    def test_prune_button_reports_what_it_switched_off(self):
        Backtest.seed_backtests(self)
        code, out = self.act({"type": "backtest_prune"})
        self.assertEqual(code, 200)
        self.assertIn("3 strategies", out["message"])
        self.assertIn("P12", out["message"])

    def test_signal_to_plan_makes_an_idea_with_ordered_levels(self):
        sources.save_quote("AZAD", 100, 0, time.time(), "t")
        sid = self.signal()
        status, out = self.act({"type": "signal_to_plan", "id": sid})
        self.assertEqual((status, out["ok"]), (200, True))
        plan = core.one("SELECT * FROM plans")
        self.assertEqual((plan["status"], plan["direction"], plan["symbol"]), ("idea", "long", "AZAD"))
        self.assertTrue(plan["stop"] < plan["entry"] < plan["target"])
        self.assertIn("P06", plan["reason"])
        self.assertIn("(scanner)", plan["reason"])
        self.assertEqual(plan["base"], 100.0)

    def test_short_signal_becomes_a_short_plan_and_bad_ones_are_refused(self):
        sources.save_quote("AZAD", 100, 0, time.time(), "t")
        status, out = self.act({"type": "signal_to_plan", "id": self.signal(side="short", stop=105.0, target=90.0)})
        self.assertTrue(out["ok"])
        self.assertEqual(core.one("SELECT direction FROM plans")["direction"], "short")
        self.assertFalse(self.act({"type": "signal_to_plan", "id": self.signal(stop=None, target=None)})[1]["ok"])
        self.assertFalse(self.act({"type": "signal_to_plan", "id": self.signal(stop=105.0)})[1]["ok"])  # wrong order
        self.assertFalse(self.act({"type": "signal_to_plan", "id": 99999})[1]["ok"])
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM plans")["n"], 1)

    def test_fundamentals_import_over_http(self):
        csv_text = "Name,NSE Code,ROE,Debt / Eq\nAzad Engineering Ltd,AZAD,21,0.2\n"
        status, out = self.act({"type": "fundamentals_import", "csv": csv_text})
        self.assertEqual((out["ok"], out["count"]), (True, 1))
        self.assertEqual(scanner.fundamentals()["AZAD"], {"roe": 21.0, "de": 0.2})
        self.assertFalse(self.act({"type": "fundamentals_import", "csv": "x,y\n1,2\n"})[1]["ok"])

    def test_scan_now_is_accepted(self):
        self.assertEqual(self.act({"type": "scan_now"}), (200, {"ok": True}))
        deadline = time.time() + 10
        while time.time() < deadline and not core.kv_get("scan_last"):
            time.sleep(0.1)
        self.assertIsNotNone(core.kv_get("scan_last"))


if __name__ == "__main__":
    unittest.main()
