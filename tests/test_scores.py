import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

os.environ["MARKET_DESK_DATA"] = tempfile.mkdtemp(prefix="desk-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from desk import core, scores  # noqa: E402

END = "2026-11-30"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=core.IST).timestamp()


def setUpModule():
    assert "desk-test-" in str(core.DATA), "tests must never touch the real database"


def make_panel(days=300, n_random=30, seed=7):
    """symbol -> DataFrame(date, high, low, close, volume, delivery_pct). R00.. random walks, UP steady up, DOWN down."""
    rng = np.random.default_rng(seed)
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=END, periods=days)]
    t = np.arange(days)
    closes = {}
    for k in range(n_random):
        closes[f"R{k:02d}"] = 200 * np.exp(np.cumsum(rng.normal(0.0, 0.015, days)))
    closes["UP"] = 100 * np.exp(0.004 * t + rng.normal(0, 0.004, days).cumsum() * 0.3 + rng.normal(0, 0.003, days))
    closes["DOWN"] = 400 * np.exp(-0.004 * t + rng.normal(0, 0.004, days).cumsum() * 0.3 + rng.normal(0, 0.003, days))
    out = {}
    for sym, c in closes.items():
        spread = np.abs(rng.normal(0, 0.006, days))
        out[sym] = pd.DataFrame({"date": dates, "high": c * (1 + spread), "low": c * (1 - spread), "close": c,
                                 "volume": rng.uniform(1e5, 3e5, days), "delivery_pct": rng.uniform(40, 60, days)})
    return out


def load(panel):
    rows = [(sym, r.date, r.high, r.low, r.high, r.close, r.volume, r.close, r.delivery_pct)
            for sym, frame in panel.items() for r in frame.itertuples()]
    db = core.db()
    db.execute("BEGIN")     # the connection autocommits, one fsync per row otherwise
    db.executemany("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close, volume, prev_close, "
                   "delivery_pct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    db.execute("COMMIT")


class Base(unittest.TestCase):
    def setUp(self):
        scores._ensure()
        for table in ("daily", "signals", "fundamentals", "universe", "scores"):
            core.run(f"DELETE FROM {table}")


class Scores(Base):
    def setUp(self):
        super().setUp()
        self.panel = make_panel()
        load(self.panel)

    def test_trends_rank_at_the_extremes(self):
        stored = scores.compute(NOW)
        self.assertEqual(stored, 32)
        up, down = scores.get("UP"), scores.get("DOWN")
        self.assertGreaterEqual(up["rs"], 95)
        self.assertLessEqual(down["rs"], 5)
        self.assertEqual(up["rs_days"], 252)
        self.assertGreater(up["momentum"], 85)
        self.assertLess(down["momentum"], 15)
        self.assertIn(up["gauge_label"], ("Buy", "Strong Buy"))
        self.assertIn(down["gauge_label"], ("Sell", "Strong Sell"))
        self.assertEqual(up["accdist"] in "ABCDE", True)
        self.assertEqual(up["confidence"], "high")
        self.assertEqual(up["day"], END)
        self.assertIn("RS", up["why"])
        self.assertIn("EMA200", up["why"])

    def test_bounds(self):
        scores.compute(NOW)
        for r in core.rows("SELECT * FROM scores"):
            self.assertTrue(1 <= r["rs"] <= 99)
            self.assertTrue(0 <= r["momentum"] <= 100)
            self.assertTrue(-1 <= r["gauge"] <= 1)
            self.assertIn(r["accdist"], list("ABCDE"))
            self.assertIn(r["gauge_label"], ("Strong Sell", "Sell", "Neutral", "Buy", "Strong Buy"))
            self.assertIn(r["confidence"], ("high", "medium", "low"))

    def test_too_short_cheap_or_illiquid_get_no_score(self):
        rng = np.random.default_rng(1)
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=END, periods=40)]
        base = {"high": 101.0, "low": 99.0, "volume": 2e5, "delivery_pct": 50.0}
        load({"SHORT": pd.DataFrame({"date": dates, "close": 100 + rng.normal(0, 1, 40).cumsum(), **base})})
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=END, periods=100)]
        load({"CHEAP": pd.DataFrame({"date": dates, "close": 10 + rng.normal(0, .1, 100).cumsum() * 0, **base}),
              "THIN": pd.DataFrame({"date": dates, "close": 100 + rng.normal(0, 1, 100).cumsum(), **{**base, "volume": 10.0}})})
        self.assertEqual(scores.compute(NOW), 32)
        for sym in ("SHORT", "CHEAP", "THIN"):
            self.assertIsNone(scores.get(sym))
        self.assertIn("40 daily bars", scores.unavailable("SHORT"))
        self.assertIn("below", scores.unavailable("CHEAP"))
        self.assertEqual(scores.unavailable("UP"), "")

    def test_medium_history_uses_shorter_lookbacks_and_says_so(self):
        core.run("DELETE FROM daily")
        load({s: f.tail(130) for s, f in self.panel.items()})
        scores.compute(NOW)
        up = scores.get("UP")
        self.assertEqual(up["rs_days"], 126)
        self.assertEqual(up["confidence"], "medium")
        self.assertIn("EMA100 used", up["why"])
        self.assertGreaterEqual(up["rs"], 95)

    def test_small_universe_has_no_percentiles_but_still_a_gauge(self):
        core.run("DELETE FROM daily")
        load({s: f for s, f in self.panel.items() if s in ("UP", "DOWN", "R00")})
        scores.compute(NOW)
        up = scores.get("UP")
        self.assertIsNone(up["rs"])
        self.assertIsNone(up["momentum"])
        self.assertIn("Buy", up["gauge_label"])
        self.assertIn("RS n/a", up["why"])

    def test_idempotent(self):
        first = scores.compute(NOW)
        a = core.rows("SELECT * FROM scores ORDER BY symbol")
        second = scores.compute(NOW)
        b = core.rows("SELECT * FROM scores ORDER BY symbol")
        self.assertEqual((first, a), (second, b))

    def test_fundamentals_need_three_of_four(self):
        core.run("INSERT INTO fundamentals (symbol, data, updated) VALUES (?, ?, 0)", "UP",
                 json.dumps({"roe": 22, "de": 0.1, "opm": 20, "pe": 18}))
        core.run("INSERT INTO fundamentals (symbol, data, updated) VALUES (?, ?, 0)", "DOWN",
                 json.dumps({"roe": 22, "pe": 18}))
        core.run("INSERT INTO fundamentals (symbol, data, updated) VALUES (?, ?, 0)", "R00",
                 json.dumps({"roe": 5, "de": 1.5, "opm": None, "pe": None}))
        scores.compute(NOW)
        up, down, r00 = scores.get("UP"), scores.get("DOWN"), scores.get("R00")
        self.assertGreater(up["durability"], 70)
        self.assertGreater(up["valuation"], 55)
        self.assertTrue(up["dvm_label"].startswith("D:High"))
        self.assertIsNone(down["durability"])
        self.assertIsNone(down["dvm_label"])
        self.assertIsNone(r00["durability"])  # only 2 usable fields

    def test_top_and_weakest(self):
        scores.compute(NOW)
        self.assertEqual(scores.top("rs", 3)[0]["symbol"], "UP")
        self.assertEqual(scores.top("rs", 3, weakest=True)[0]["symbol"], "DOWN")
        self.assertEqual(scores.top("weak_momentum", 1)[0]["symbol"], "DOWN")
        self.assertEqual(len(scores.top("gauge", 5)), 5)
        self.assertEqual(scores.top("gauge", 5)[0]["symbol"], "UP")
        with self.assertRaises(ValueError):
            scores.top("nonsense")


class Buckets(Base):
    def test_short_history_is_refused(self):
        load({s: f.tail(120) for s, f in make_panel(days=300).items()})
        found = scores.buckets(21, NOW)
        self.assertFalse(found["ok"])
        self.assertIn("147", found["why"])

    def test_table_shape(self):
        load(make_panel(days=300))
        found = scores.buckets(21, NOW)
        self.assertTrue(found["ok"], found)
        self.assertEqual([q["quintile"] for q in found["quintiles"]], [1, 2, 3, 4, 5])
        for q in found["quintiles"]:
            self.assertGreater(q["n"], 0)
            self.assertLessEqual(q["hit_low"], q["hit_rate"])
            self.assertLessEqual(q["hit_rate"], q["hit_high"])
        self.assertAlmostEqual(found["spread_pct"], found["quintiles"][4]["mean_fwd_pct"]
                               - found["quintiles"][0]["mean_fwd_pct"], places=2)
        self.assertIn("caveats", found)

    def test_no_look_ahead(self):
        panel = make_panel(days=300)
        close = pd.DataFrame({s: f.set_index("date")["close"] for s, f in panel.items()})
        volume = pd.DataFrame({s: f.set_index("date")["volume"] for s, f in panel.items()})
        full = scores._bucket_rows(close, volume, 21)
        cut = 200   # rows 0..cut are the only data that "exists" for the early dates
        # 1. scrambling everything after the cut leaves every earlier RS percentile untouched
        scrambled = close.copy()
        rng = np.random.default_rng(99)
        scrambled.iloc[cut + 1:] = scrambled.iloc[cut + 1:] * rng.uniform(0.3, 3.0, scrambled.iloc[cut + 1:].shape)
        other = scores._bucket_rows(scrambled, volume, 21)
        stop = close.index[cut]
        a = full[full["date"] <= stop].sort_values(["date", "symbol"]).reset_index(drop=True)
        b = other[other["date"] <= stop].sort_values(["date", "symbol"]).reset_index(drop=True)
        self.assertGreater(len(a), 100)
        pd.testing.assert_series_equal(a["rs_pct"], b["rs_pct"])
        # 2. dropping the future entirely gives the same rows for every date whose forward window fits
        short = scores._bucket_rows(close.iloc[:cut + 1], volume.iloc[:cut + 1], 21)
        fit = full[full["date"] < close.index[cut - 21]].sort_values(["date", "symbol"]).reset_index(drop=True)
        got = short[short["date"] < close.index[cut - 21]].sort_values(["date", "symbol"]).reset_index(drop=True)
        pd.testing.assert_frame_equal(fit, got)


class Confluence(Base):
    def add(self, symbol, strategy, side, day="2026-11-30", tf="1d", provisional=0):
        core.run("INSERT INTO signals (ts, day, symbol, strategy, cat, side, tf, bar_ts, price, provisional, key) "
                 "VALUES (0, ?, ?, ?, 'x', ?, ?, 0, 100, ?, ?)", day, symbol, strategy, side, tf, provisional,
                 f"{symbol}|{strategy}|{side}|{tf}|{day}|{provisional}")

    def test_counts_distinct_strategies_only(self):
        load(make_panel())
        scores.compute(NOW)
        self.add("UP", "T01", "long")
        self.add("UP", "T01", "long", tf="15m")           # same strategy on another timeframe: still one
        self.add("UP", "T02", "long")
        self.add("UP", "T03", "long", provisional=1)      # provisional is ignored
        self.add("UP", "T04", "long", day="2026-11-27")   # other day is ignored
        self.add("DOWN", "T05", "long")                   # long call against a Sell gauge
        self.add("DOWN", "T06", "short")
        self.add("DOWN", "T07", "short")
        self.add("NOSCORE", "T08", "long")
        found = scores.confluence("2026-11-30")
        self.assertEqual(found["UP"], {"long": 2, "short": 0, "strategies": ["T01", "T02"], "gauge_agrees": True})
        self.assertEqual((found["DOWN"]["long"], found["DOWN"]["short"]), (1, 2))
        self.assertEqual(found["DOWN"]["strategies"], ["T05", "T06", "T07"])
        self.assertTrue(found["DOWN"]["gauge_agrees"])    # net short with a Sell gauge
        self.assertIsNone(found["NOSCORE"]["gauge_agrees"])
        self.assertEqual(set(found), {"UP", "DOWN", "NOSCORE"})

    def test_opposed_gauge(self):
        load(make_panel())
        scores.compute(NOW)
        self.add("DOWN", "T05", "long")
        self.assertFalse(scores.confluence("2026-11-30")["DOWN"]["gauge_agrees"])


if __name__ == "__main__":
    unittest.main()
