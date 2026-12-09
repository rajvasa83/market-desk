import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["MARKET_DESK_DATA"] = tempfile.mkdtemp(prefix="desk-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["MARKET_DESK_OFFLINE"] = "1"
from desk import core, outcomes  # noqa: E402

COSTS = {"costs": {"intraday_pct": 0.12, "daily_pct": 0.3}}
DAY = "2026-12-01"  # a Tuesday
NOW = outcomes._midnight("2026-12-09") + 12 * 3600
DAYS = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
        "2026-12-11", "2026-12-14", "2026-12-15"]


class Base(unittest.TestCase):
    def setUp(self):
        outcomes._ensure()
        for table in ("daily", "bars", "signals", "signal_outcomes"):
            core.run(f"DELETE FROM {table}")
        patch = mock.patch.object(core, "config", return_value=COSTS)
        patch.start()
        self.addCleanup(patch.stop)

    def daily(self, date, o, h, lo, c, symbol="AAA"):
        core.run("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close) VALUES (?,?,?,?,?,?)",
                 symbol, date, o, h, lo, c)

    def flat_days(self, n=10, price=100.0, skip=0):
        for date in DAYS[skip:n]:
            self.daily(date, price, price, price, price)

    def signal(self, side="long", stop=95.0, target=110.0, cat="SWING", tf="D", provisional=0, bar_ts=None, day=DAY,
               strategy="S01", price=100.0, key=None):
        bar_ts = outcomes._midnight(day) if bar_ts is None else bar_ts
        return core.insert("signals", ts=bar_ts + 900, day=day, symbol="AAA", strategy=strategy, cat=cat, side=side,
                           tf=tf, bar_ts=bar_ts, price=price, stop=stop, target=target, provisional=provisional,
                           note="", key=key or f"{strategy}:{cat}:{side}:{tf}:{provisional}:{stop}:{bar_ts}:{day}")

    def minute(self, hh, mm, o, h, lo, c, day=DAY):
        ts = outcomes._midnight(day) + hh * 3600 + mm * 60
        core.run("INSERT OR REPLACE INTO bars (symbol, tf, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,0)",
                 "AAA", "1m", ts, o, h, lo, c)

    def outcome(self, sid):
        return core.one("SELECT * FROM signal_outcomes WHERE signal_id=?", sid)


class Daily(Base):
    def test_long_hits_target(self):
        sid = self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 104, 99, 103)
        self.daily(DAYS[1], 104, 111, 103, 109)
        self.assertEqual(outcomes.score(NOW), 1)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"], got["bars"]), ("target", 110, 2))
        self.assertAlmostEqual(got["ret_pct"], 10.0 - 0.3, places=3)

    def test_short_hits_stop(self):
        sid = self.signal("short", stop=105, target=90)
        self.daily(DAYS[0], 100, 103, 99, 102)
        self.daily(DAYS[1], 102, 106, 101, 105)
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"]), ("stop", 105))
        self.assertAlmostEqual(got["ret_pct"], -5.0 - 0.3, places=3)

    def test_gap_through_stop_fills_at_open(self):
        sid = self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 101, 99, 100)
        self.daily(DAYS[1], 90, 92, 88, 91)  # gaps below the stop
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"]), ("stop", 90))
        self.assertAlmostEqual(got["ret_pct"], -10.0 - 0.3, places=3)

    def test_gap_through_target_fills_at_open(self):
        sid = self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 101, 99, 100)
        self.daily(DAYS[1], 115, 118, 114, 116)
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"]), ("target", 115))

    def test_bar_touching_both_is_a_stop(self):
        sid = self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 112, 94, 100)
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"], got["bars"]), ("stop", 95, 1))

    def test_timeout_after_ten_days(self):
        sid = self.signal("long", stop=90, target=120)
        self.daily(DAYS[0], 100, 101, 99, 100)
        for date in DAYS[1:9]:
            self.daily(date, 100, 102, 98, 100)
        self.assertEqual(outcomes.score(NOW), 0)  # only 9 bars, nothing hit: not decided yet
        self.assertIsNone(self.outcome(sid))
        self.daily(DAYS[9], 100, 104, 99, 103)
        self.assertEqual(outcomes.score(NOW), 1)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"], got["bars"]), ("timeout", 103, 10))
        self.assertAlmostEqual(got["ret_pct"], 3.0 - 0.3, places=3)

    def test_btst_exits_next_day_close(self):
        sid = self.signal("long", stop=90, target=120, cat="BTST")
        self.daily(DAYS[0], 100, 105, 99, 104)
        self.daily(DAYS[1], 50, 50, 50, 50)  # later days must not matter
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"], got["bars"]), ("timeout", 104, 1))
        self.assertAlmostEqual(got["ret_pct"], 4.0 - 0.3, places=3)

    def test_not_scored_without_future_bars_or_levels(self):
        waiting = self.signal("long", stop=95, target=110)
        no_stop = core.insert("signals", ts=1.0, day=DAY, symbol="AAA", strategy="S02", cat="SWING", side="long",
                              tf="D", bar_ts=0.0, price=100.0, stop=None, target=110.0, provisional=0, note="", key="k0")
        self.daily(DAYS[0], 100, 101, 99, 100)
        self.assertEqual(outcomes.score(NOW), 0)
        self.assertIsNone(self.outcome(waiting))
        self.assertIsNone(self.outcome(no_stop))

    def test_void_only_when_old_and_empty(self):
        sid = self.signal("long")
        self.assertEqual(outcomes.score(NOW), 0)
        self.assertEqual(outcomes.score(NOW + 25 * 86400), 1)
        got = self.outcome(sid)
        self.assertEqual(got["outcome"], "void")
        self.assertIsNone(got["ret_pct"])

    def test_provisional_ignored(self):
        sid = self.signal("long", provisional=1)
        self.flat_days()
        self.assertEqual(outcomes.score(NOW), 0)
        self.assertIsNone(self.outcome(sid))

    def test_idempotent(self):
        self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 111, 99, 105)
        self.assertEqual(outcomes.score(NOW), 1)
        before = core.rows("SELECT * FROM signal_outcomes")
        self.assertEqual(outcomes.score(NOW + 3600), 0)
        self.assertEqual(core.rows("SELECT * FROM signal_outcomes"), before)

    def test_cost_is_deducted_from_config(self):
        sid = self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 111, 99, 105)
        with mock.patch.object(core, "config", return_value={"costs": {"daily_pct": 1.0}}):
            outcomes.score(NOW)
        self.assertAlmostEqual(self.outcome(sid)["ret_pct"], 9.0, places=3)


class Intraday(Base):
    def signal5(self, side="long", stop=99.0, target=102.0, cat="INTRA"):
        bar = outcomes._midnight(DAY) + 10 * 3600  # the 10:00-10:05 bar
        return self.signal(side, stop=stop, target=target, cat=cat, tf="5m", bar_ts=bar)

    def test_entry_is_first_minute_after_the_signal_bar(self):
        sid = self.signal5()
        self.minute(10, 2, 50, 50, 50, 50)  # inside the signal bar: ignored
        self.minute(10, 5, 100, 100.5, 99.5, 100)
        self.minute(10, 6, 100, 102.5, 100, 102)
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"], got["bars"]), ("target", 102, 2))
        self.assertAlmostEqual(got["ret_pct"], 2.0 - 0.12, places=3)

    def test_timeout_at_last_bar_of_the_day(self):
        sid = self.signal5(stop=90, target=120)
        self.minute(10, 5, 100, 101, 99.5, 100.5)
        self.minute(15, 29, 100.5, 101, 100, 101)
        self.minute(15, 30, 10, 10, 10, 10)  # after the close: ignored
        self.minute(10, 5, 10, 10, 10, 10, day="2026-12-02")  # next day: ignored
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"], got["bars"]), ("timeout", 101, 2))
        self.assertAlmostEqual(got["ret_pct"], 1.0 - 0.12, places=3)

    def test_short_stop_and_tie(self):
        sid = self.signal5("short", stop=101, target=98)
        self.minute(10, 5, 100, 100.5, 99.5, 100)
        self.minute(10, 6, 100, 102, 97, 100)  # touches both
        outcomes.score(NOW)
        got = self.outcome(sid)
        self.assertEqual((got["outcome"], got["exit_price"]), ("stop", 101))
        self.assertAlmostEqual(got["ret_pct"], -1.0 - 0.12, places=3)

    def test_same_day_not_final_until_close(self):
        sid = self.signal5(stop=90, target=120)
        self.minute(10, 5, 100, 101, 99.5, 100.5)
        during = outcomes._midnight(DAY) + 12 * 3600
        self.assertEqual(outcomes.score(during), 0)
        self.assertIsNone(self.outcome(sid))
        self.assertEqual(outcomes.score(NOW), 1)


class Record(Base):
    def add(self, strategy, day, ret):
        sid = self.signal(strategy=strategy, day=day, key=f"{strategy}{day}{ret}{core.one('SELECT COUNT(*) c FROM signals')['c']}")
        core.run("INSERT INTO signal_outcomes VALUES (?,?,?,?,?,?,?)", sid, "target" if ret > 0 else "stop", 1.0, ret, 1,
                 100.0, 100.0)

    def test_wilson_three_of_ten(self):
        for i in range(10):
            self.add("S01", f"2026-11-{i + 1:02d}", 2.0 if i < 3 else -1.0)
        core.run("INSERT INTO signal_outcomes VALUES (?,?,?,?,?,?,?)", self.signal(strategy="S01", key="v"), "void",
                 None, None, None, None, 1.0)
        rec = outcomes.live_record()["S01"]
        self.assertEqual((rec["n"], rec["wins"], rec["win_pct"]), (10, 3, 30.0))
        self.assertAlmostEqual(rec["sum_pct"], 6.0 - 7.0)
        self.assertAlmostEqual(rec["avg_pct"], -0.1)
        self.assertAlmostEqual(rec["wilson_low"], 10.8, delta=0.1)
        self.assertAlmostEqual(rec["wilson_high"], 60.3, delta=0.1)
        self.assertEqual((rec["first_day"], rec["last_day"]), ("2026-11-01", "2026-11-10"))

    def test_strategy_filter_and_empty(self):
        self.assertEqual(outcomes.live_record(), {})
        self.add("S01", "2026-11-01", 1.0)
        self.add("S02", "2026-11-02", -1.0)
        self.assertEqual(set(outcomes.live_record()), {"S01", "S02"})
        self.assertEqual(set(outcomes.live_record("S02")), {"S02"})

    def test_end_to_end(self):
        self.signal("long", stop=95, target=110)
        self.daily(DAYS[0], 100, 111, 99, 105)
        outcomes.score(NOW)
        rec = outcomes.live_record()["S01"]
        self.assertEqual((rec["n"], rec["wins"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
