import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("MARKET_DESK_DATA", tempfile.mkdtemp(prefix="desk-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd  # noqa: E402

os.environ["MARKET_DESK_OFFLINE"] = "1"
from desk import analyst, core, engine, markets, server, sources  # noqa: E402

engine.notify = lambda *a: None
FIXTURES = Path(__file__).resolve().parent / "fixtures"
TABLES = ("quotes", "daily", "kv", "stocks", "alerts", "plans", "signals", "index_daily", "universe", "reports",
          "findings", "predictions", "gems", "changes", "runs", "news", "filings", "events")


def ist(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=core.IST).timestamp()


NOW = ist("2026-12-08 20:00")
SESSIONS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-08", periods=25)]


class Base(unittest.TestCase):
    def setUp(self):
        for table in TABLES:
            core.run(f"DELETE FROM {table}")
        markets._CACHE.update(key=None, value=None)

    def add(self, symbol, day, close, prev=None, volume=1000.0, delivery=None):
        core.run("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close, volume, prev_close, delivery_pct) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", symbol, day, close, close, close, close, volume, prev, delivery)

    def series(self, symbol, closes, volumes=None, skip=(), first=0, delivery=None):
        """Rows on SESSIONS[first:], each with the previous close as PREV_CLOSE (as NSE sends it)."""
        for i, close in enumerate(closes[first:], first):
            if i in skip:
                continue
            before = next((closes[j] for j in range(i - 1, -1, -1) if j not in skip), None)
            self.add(symbol, SESSIONS[i], close, before, (volumes or [1000.0] * 25)[i], delivery)


def growth(rate, start=100.0, n=25):
    return [start * (1 + rate) ** i for i in range(n)]


class RealFiles(Base):
    """The two NSE files and the price-file rows are real downloads (8 Dec 2026), kept as fixtures."""

    def test_index_file_parses(self):
        rows = sources.parse_index_file((FIXTURES / "ind_close_all_08122026.csv").read_text(encoding="utf-8"))
        self.assertGreater(len(rows), 160)
        nifty = next(r for r in rows if r[0] == "Nifty 50")
        self.assertEqual(nifty[1:], ("2026-12-08", 25885.15, 26142.05, 25873.95, 25935.35, 0.05, 358568264.0,
                                     35722.1, 21.13))
        self.assertEqual(len({r[0] for r in rows}), len(rows))

    def test_every_configured_sector_index_exists_in_the_real_file(self):
        names = {r[0] for r in sources.parse_index_file((FIXTURES / "ind_close_all_08122026.csv").read_text(
            encoding="utf-8"))}
        configured = core.config()["sector_indices"]
        self.assertGreaterEqual(len(configured), 30)
        self.assertEqual([n for n in configured if n not in names], [])
        self.assertIn(markets.BENCH, names)

    def test_company_list_parses_to_751_with_industries(self):
        text = (FIXTURES / "ind_niftytotalmarket_list.csv").read_text(encoding="utf-8")
        rows = sources.parse_universe(text)
        self.assertEqual((len(rows), sum(r[4] for r in rows)), (751, 751))
        self.assertIn(("ABB", "ABB India Ltd.", "Capital Goods", "EQ", 1), rows)
        self.assertEqual(len({r[2] for r in rows}), 22)

    def test_starter_themes_use_symbols_that_exist(self):
        rows = {r[0]: r for r in sources.parse_universe((FIXTURES / "ind_niftytotalmarket_list.csv").read_text(
            encoding="utf-8"))}
        for name, codes in core.config()["themes"].items():
            self.assertEqual([c for c in codes if c not in rows], [], name)

    def test_equity_list_adds_the_rest_and_leaves_out_etfs_and_sme(self):
        total = "Company Name,Industry,Symbol,Series,ISIN Code\nABB India Ltd.,Capital Goods,ABB,EQ,X\n"
        equity = ("SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING\nABB,ABB India Limited,EQ,1\nXYZ,Xyz Limited,EQ,1\n"
                  "BZZ,Bz Limited, BZ,1\nSMEX,Sme Limited, SM,1\nNIFTYBEES,Nippon ETF,EQ,1\n")
        etfs = "Symbol,Underlying Asset\nNIFTYBEES,Nifty 50\n"
        self.assertEqual(sorted(sources.parse_universe(total, equity, etfs)),
                         [("ABB", "ABB India Ltd.", "Capital Goods", "EQ", 1), ("BZZ", "Bz Limited", "", "BZ", 0),
                          ("XYZ", "Xyz Limited", "", "EQ", 0)])

    def test_universe_collector_replaces_the_table_and_survives_a_missing_equity_list(self):
        total = (FIXTURES / "ind_niftytotalmarket_list.csv").read_bytes()

        def fake(url, timeout=30):
            if url.endswith("ind_niftytotalmarket_list.csv"):
                return total
            raise OSError("down")
        core.run("INSERT INTO universe VALUES ('OLD','Old','x','EQ',0,1)")
        with mock.patch.object(sources, "fetch", fake):
            self.assertEqual(sources.universe(), 751)
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM universe")["n"], 751)
        with mock.patch.object(sources, "fetch", lambda url, timeout=30: b"Company Name,Industry,Symbol\nA,B,C\n"):
            with self.assertRaises(OSError):
                sources.universe()
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM universe")["n"], 751)  # a bad download changes nothing

    def test_index_collector_stores_history_once_and_skips_known_holes(self):
        raw = (FIXTURES / "ind_close_all_08122026.csv").read_bytes()
        calls = []

        def fake(url, timeout=30):
            calls.append(url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(url, 404, "no file", {}, io.BytesIO())
            return raw
        with mock.patch.object(sources, "fetch", fake), mock.patch.object(sources.time, "sleep"):
            sources.index_files(days=9)
            first = len(calls)
            self.assertGreaterEqual(first, 4)
            self.assertEqual(core.one("SELECT COUNT(*) AS n FROM index_daily WHERE name='Nifty 50'")["n"], 1)
            sources.index_files(days=9)
        self.assertEqual(len(calls), first)  # nothing downloaded twice
        self.assertIn("index_files", sources.COLLECTORS)
        self.assertIn("universe", sources.COLLECTORS)


class Snap(Base):
    def test_ratios_seen_in_real_files(self):
        # (prev_close, close) pairs taken from the NSE price files, 12 Oct to 8 Dec 2026
        for prev, close, ratio in ((2994.8, 302.2, 0.1), (1813.9, 950.5, 0.5), (3143.3, 652.8, 0.2),
                                   (1526.5, 305.6, 0.2), (315.6, 61.65, 0.2), (1227.9, 655.5, 0.5)):
            self.assertEqual(markets.snap(close / prev), ("split", ratio), (prev, close))

    def test_normal_moves_and_real_jumps_are_left_alone(self):
        for factor in (0.8, 0.9, 1.0, 1.2, 1.62, 1.79, 34.65):
            self.assertEqual(markets.snap(factor), ("ok", 1.0), factor)

    def test_a_collapse_nothing_explains_is_unclear(self):
        self.assertEqual(markets.snap(0.145), ("unclear", 0.0))
        self.assertEqual(markets.snap(0.07), ("unclear", 0.0))
        self.assertEqual(markets.snap(2.04), ("split", 2))


class RealSplits(Base):
    """A split must not show as a collapse: tested on rows copied from the real NSE files."""

    def setUp(self):
        super().setUp()
        for symbol, day, o, h, l, c, v, prev, deliv in json.loads((FIXTURES / "nse_real_sessions.json").read_text())["rows"]:
            core.run("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close, volume, prev_close, "
                     "delivery_pct) VALUES (?,?,?,?,?,?,?,?,?)", symbol, day, o, h, l, c, v, prev, deliv)
        self.close = {(r["symbol"], r["date"]): r["close"] for r in core.rows("SELECT symbol, date, close FROM daily")}

    def test_the_raw_data_really_has_the_unadjusted_prev_close(self):
        row = core.one("SELECT prev_close, close FROM daily WHERE symbol='JSWDULUX' AND date='2026-10-22'")
        self.assertEqual((row["prev_close"], row["close"]), (2994.8, 302.2))
        self.assertEqual(core.one("SELECT close FROM daily WHERE symbol='JSWDULUX' AND date='2026-10-21'")["close"], 2994.8)

    def test_one_to_ten_split_inside_the_window(self):
        data = markets.returns(ist("2026-11-04 20:00"))
        self.assertEqual(len(data["sessions"]), 17)
        row = data["frame"].loc["JSWDULUX"]
        expected = (self.close["JSWDULUX", "2026-11-04"] / (self.close["JSWDULUX", "2026-10-21"] / 10) - 1) * 100
        self.assertAlmostEqual(row["ret_2w"], expected, places=6)
        self.assertGreater(row["ret_2w"], -20)  # unadjusted it would read about -90%
        self.assertEqual(row["ca"], "split")
        self.assertTrue(pd.isna(row["vol_x"]))  # the share count changed, so volume against normal means nothing
        plain = self.close["JSWDULUX", "2026-11-04"] / self.close["JSWDULUX", "2026-10-28"] - 1
        self.assertAlmostEqual(row["ret_1w"], plain * 100, places=6)  # a week that does not contain it is untouched
        self.assertTrue(pd.isna(row["ret_1m"]))  # only 17 sessions are stored

    def test_bonus_and_splits_late_in_the_data(self):
        frame = markets.returns(NOW)["frame"]
        for symbol, ratio, day in (("TECHM", 0.5, "2026-11-30"), ("INTERARCH", 0.2, "2026-11-30")):
            row = frame.loc[symbol]
            expected = (self.close[symbol, "2026-12-08"] / (ratio * self.close[symbol, "2026-11-23"]) - 1) * 100
            self.assertAlmostEqual(row["ret_2w"], expected, places=6)
            self.assertLess(abs(row["ret_2w"]), 30, symbol)
            self.assertEqual(row["ca"], "split")
        self.assertEqual(frame.loc["INFY", "ca"], "")
        self.assertFalse(pd.isna(frame.loc["INFY", "vol_x"]))

    def test_a_week_of_a_normal_stock_is_close_over_close(self):
        frame = markets.returns(NOW)["frame"]
        expected = (self.close["TCS", "2026-12-08"] / self.close["TCS", "2026-12-01"] - 1) * 100
        self.assertAlmostEqual(frame.loc["TCS", "ret_1w"], expected, places=6)
        expected = (self.close["TCS", "2026-12-08"] / self.close["TCS", "2026-12-07"] - 1) * 100
        self.assertAlmostEqual(frame.loc["TCS", "ret_1d"], expected, places=6)

    def test_holiday_files_do_not_make_extra_sessions(self):
        sessions = markets.returns(NOW)["sessions"]
        self.assertEqual(len(sessions), len(set(sessions)))
        self.assertNotIn("2026-11-10", sessions)  # a holiday: NSE served 9 Nov again


class Returns(Base):
    def setUp(self):
        super().setUp()
        self.series("UP", growth(0.01), volumes=[1000.0] * 24 + [3000.0], delivery=55.5)
        self.series("DOWN", growth(-0.01))
        self.series("FLAT", [100.0] * 25)
        split = [500.0] * 21 + [100.0] * 4  # 1 for 5 on SESSIONS[-4], no price move
        self.series("SPLIT", split)
        self.series("GAP", growth(0.01), skip={22})  # no trade on SESSIONS[-3]
        self.series("NEWBIE", growth(0.01), first=22)
        self.series("NOLATEST", growth(0.01), skip={24})
        self.frame = markets.returns(NOW)["frame"]

    def test_plain_periods_are_compounded_daily_changes(self):
        row = self.frame.loc["UP"]
        for name, n in markets.PERIODS.items():
            self.assertAlmostEqual(row["ret_" + name], (1.01 ** n - 1) * 100, places=6, msg=name)
        self.assertAlmostEqual(self.frame.loc["DOWN", "ret_2w"], (0.99 ** 10 - 1) * 100, places=6)
        self.assertEqual(self.frame.loc["FLAT", "ret_1m"], 0.0)

    def test_split_without_a_price_move_is_flat(self):
        row = self.frame.loc["SPLIT"]
        self.assertAlmostEqual(row["ret_1w"], 0.0, places=9)
        self.assertAlmostEqual(row["ret_1m"], 0.0, places=9)
        self.assertEqual(row["ca"], "split")

    def test_a_missing_session_is_covered_by_the_next_prev_close(self):
        self.assertAlmostEqual(self.frame.loc["GAP", "ret_1w"], (1.01 ** 5 - 1) * 100, places=6)

    def test_new_listings_and_stocks_that_did_not_trade_are_left_out(self):
        self.assertNotIn("NOLATEST", self.frame.index)
        row = self.frame.loc["NEWBIE"]
        self.assertFalse(pd.isna(row["ret_1d"]))
        self.assertTrue(pd.isna(row["ret_1w"]) and pd.isna(row["ret_1m"]))

    def test_price_turnover_delivery_and_volume_against_normal(self):
        row = self.frame.loc["UP"]
        self.assertAlmostEqual(row["price"], growth(0.01)[-1], places=6)
        self.assertAlmostEqual(row["turnover_cr"], growth(0.01)[-1] * 3000 / 1e7, places=9)
        self.assertEqual((row["delivery_pct"], row["vol_x"]), (55.5, 3.0))

    def test_not_enough_history_gives_blanks_not_errors(self):
        for table in ("daily",):
            core.run(f"DELETE FROM {table}")
        markets._CACHE.update(key=None, value=None)
        self.assertIsNone(markets.returns(NOW))
        self.add("UP", SESSIONS[-1], 100.0, 99.0)
        self.assertIsNone(markets.returns(NOW))
        self.add("UP", SESSIONS[-2], 99.0, 98.0)
        data = markets.returns(NOW)
        self.assertAlmostEqual(data["frame"].loc["UP", "ret_1d"], (100 / 99 - 1) * 100, places=9)
        self.assertTrue(pd.isna(data["frame"].loc["UP", "ret_1w"]))

    def test_the_cache_follows_the_data(self):
        first = markets.returns(NOW)
        self.assertIs(markets.returns(NOW), first)
        self.add("UP", SESSIONS[-1], 150.0, 100.0)
        self.assertIsNot(markets.returns(NOW), first)


class Groups(Base):
    def setUp(self):
        super().setUp()
        for symbol, rate in (("UP", 0.01), ("DOWN", -0.01), ("FLAT", 0.0), ("SUPPETRO", 0.01)):
            self.series(symbol, growth(rate), volumes=[1000.0] * 24 + [2500.0])
        self.series("GAP", growth(0.02), volumes=[200000.0] * 25)
        self.series("PENNY", growth(0.03, 5.0))
        self.series("THIN", growth(0.03), volumes=[10.0] * 25)
        for row in (("UP", "Up Ltd", "Alpha", "EQ", 1), ("DOWN", "Down Ltd", "Alpha", "EQ", 1),
                    ("FLAT", "Flat Ltd", "Alpha", "EQ", 1), ("SPLPETRO", "Supreme Petrochem", "Alpha", "EQ", 1),
                    ("GAP", "Gap Ltd", "", "EQ", 0), ("PENNY", "Penny Ltd", "", "BE", 0),
                    ("THIN", "Thin Ltd", "", "EQ", 0)):
            core.run("INSERT INTO universe VALUES (?,?,?,?,?,0)", *row)

    def test_industry_median_share_rising_best_and_worst(self):
        (alpha,) = markets.industries(markets.returns(NOW))
        self.assertEqual((alpha["industry"], alpha["count"]), ("Alpha", 4))
        day = alpha["stats"]["1d"]
        self.assertEqual((day["n"], day["median"], day["up"]), (4, 0.5, 50.0))
        self.assertEqual((day["best"]["ret"], day["worst"]["symbol"], day["worst"]["ret"]), (1.0, "DOWN", -1.0))
        self.assertEqual(alpha["stats"]["1m"]["n"], 4)

    def test_the_watchlist_code_maps_to_the_desk_symbol(self):
        self.assertEqual(markets.members("tm").loc["SUPPETRO", "industry"], "Alpha")
        self.assertNotIn("SPLPETRO", markets.members("tm").index)

    def test_movers_rank_both_ways_and_mark_my_stocks(self):
        out = markets.movers("tm", markets.returns(NOW))
        self.assertEqual((out["universe"], out["count"], out["asof"]), ("tm", 4, "2026-12-08"))
        day = out["periods"]["1d"]
        self.assertEqual([r["symbol"] for r in day["gainers"]].count("FLAT"), 0)
        self.assertEqual({r["symbol"] for r in day["gainers"]}, {"UP", "SUPPETRO"})
        self.assertEqual([r["symbol"] for r in day["losers"]], ["DOWN"])
        by = {r["symbol"]: r for r in day["gainers"]}
        self.assertEqual((by["SUPPETRO"]["mine"], by["UP"]["mine"]), (True, False))
        self.assertEqual((by["UP"]["industry"], by["UP"]["vol_x"], by["UP"]["name"]), ("Alpha", 2.5, "Up Ltd"))
        self.assertEqual(set(by["UP"]), {"symbol", "name", "industry", "price", "ret", "turnover_cr", "delivery_pct",
                                         "vol_x", "mine", "ca"})
        month = out["periods"]["1m"]["gainers"]
        self.assertEqual([r["ret"] for r in month], sorted((r["ret"] for r in month), reverse=True))

    def test_top_twenty_only(self):
        for n in range(30):
            symbol = f"G{n:02d}"
            self.series(symbol, growth(0.001 * (n + 1)))
            core.run("INSERT INTO universe VALUES (?,?,?,?,1,0)", symbol, symbol, "Beta", "EQ")
        day = markets.movers("tm")["periods"]["1d"]
        self.assertEqual(len(day["gainers"]), 20)
        returns = [r["ret"] for r in day["gainers"]]
        self.assertEqual(returns, sorted(returns, reverse=True))

    def test_whole_market_switch_applies_the_price_and_turnover_floor_and_drops_nothing_else(self):
        out = markets.movers("all", markets.returns(NOW))
        symbols = {r["symbol"] for r in out["periods"]["1d"]["gainers"]}
        # only GAP clears both floors (price 20, 1 crore a day); the 751-company list has no floor
        self.assertEqual((symbols, out["count"]), ({"GAP"}, 1))
        self.assertEqual(out["periods"]["1d"]["gainers"][0]["industry"], None)
        self.assertEqual(markets.movers("tm", markets.returns(NOW))["count"], 4)

    def test_themes_are_your_own_lists(self):
        real = core.config()
        with mock.patch.object(core, "config", lambda: {**real, "themes": {"Mine": ["UP", "SPLPETRO", "NETWEB"]}}):
            (theme,) = markets.themes(markets.returns(NOW))
        self.assertEqual(theme["theme"], "Mine")
        self.assertEqual([m["symbol"] for m in theme["members"]], ["UP", "SUPPETRO"])
        self.assertEqual(theme["missing"], ["NETWEB"])
        self.assertEqual(theme["stats"]["1w"]["median"], round((1.01 ** 5 - 1) * 100, 2))

    def test_a_theme_with_no_data_is_blank_not_an_error(self):
        core.run("DELETE FROM daily")
        markets._CACHE.update(key=None, value=None)
        out = markets.themes(None)
        self.assertEqual(out[0]["members"], [])
        self.assertIsNone(out[0]["stats"]["1d"]["median"])
        self.assertEqual(markets.movers("tm")["periods"], {})
        self.assertEqual(markets.industries(None), [])


class SectorIndices(Base):
    def setUp(self):
        super().setUp()
        self.days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-08", periods=40)]

    def put(self, name, closes):
        for day, close in zip(self.days, closes):
            core.run("INSERT INTO index_daily (name, date, close) VALUES (?,?,?)", name, day, close)

    def path(self, early, late, start=1000.0):
        """Daily growth of `early` for the first 35 sessions' last week, `late` for the latest week."""
        out = [start]
        for i in range(1, 40):
            out.append(out[-1] * (1 + (late if i >= 35 else early if i >= 30 else 0.0)))
        return out

    def test_returns_against_nifty_and_rank_change_since_last_week(self):
        self.put("Nifty 50", self.path(0.001, 0.001))
        self.put("Nifty IT", self.path(-0.01, 0.01))     # fell last week, rose this week
        self.put("Nifty Bank", self.path(0.02, -0.005))  # rose last week, fell this week
        self.put("Nifty Auto", self.path(0.0, 0.0))
        self.put("Nifty Some Other Index", self.path(0.5, 0.5))  # not a configured sector index: not listed
        out = markets.sectors(NOW)
        self.assertEqual((out["asof"], out["sessions"]), ("2026-12-08", 40))
        rows = {r["name"]: r for r in out["rows"]}
        self.assertEqual(set(rows), {"Nifty IT", "Nifty Bank", "Nifty Auto"})
        self.assertAlmostEqual(out["benchmark"]["1w"], (1.001 ** 5 - 1) * 100, places=2)
        it = rows["Nifty IT"]
        self.assertAlmostEqual(it["ret"]["1w"], (1.01 ** 5 - 1) * 100, places=2)
        self.assertAlmostEqual(it["vs"]["1w"], (1.01 ** 5 - 1.001 ** 5) * 100, places=2)
        self.assertAlmostEqual(it["ret"]["1d"], 1.0, places=2)
        self.assertEqual((it["rank"]["1w"], rows["Nifty Auto"]["rank"]["1w"], rows["Nifty Bank"]["rank"]["1w"]), (1, 2, 3))
        # a week earlier the order was Bank, Auto, IT
        self.assertEqual((it["moved"]["1w"], rows["Nifty Auto"]["moved"]["1w"], rows["Nifty Bank"]["moved"]["1w"]), (2, 0, -2))
        self.assertEqual(set(it), {"name", "close", "ret", "vs", "rank", "moved", "live"})

    def test_live_figure_is_today_only_and_only_for_indices_with_a_yahoo_ticker(self):
        for name in ("Nifty 50", "Nifty IT", "Nifty Bank", "Nifty Auto"):
            self.put(name, self.path(0.001, 0.001))
        sources.save_quote("Nifty IT", 34680.35, 0.62, NOW - 600, "Yahoo")
        sources.save_quote("Nifty Bank", 64000.0, -0.3, NOW - 3 * 86400, "Yahoo")  # an old quote is not live
        rows = {r["name"]: r for r in markets.sectors(NOW)["rows"]}
        self.assertEqual(rows["Nifty IT"]["live"], {"price": 34680.35, "change_pct": 0.62, "asof": NOW - 600})
        self.assertIsNone(rows["Nifty Bank"]["live"])
        self.assertIsNone(rows["Nifty Auto"]["live"])

    def test_the_live_tickers_join_the_price_request(self):
        mapping = sources.yahoo_map()
        self.assertEqual(mapping["^CNXIT"], "Nifty IT")
        self.assertEqual(mapping["^NSEI"], "NIFTY")  # the markets already there are untouched
        config = core.config()
        self.assertEqual(len(config["sector_live"]), 11)
        self.assertTrue(set(config["sector_live"]) <= set(config["sector_indices"]))

    def test_a_short_history_gives_blank_periods(self):
        for name in ("Nifty 50", "Nifty IT"):
            for day, close in zip(self.days[-8:], range(100, 108)):
                core.run("INSERT INTO index_daily (name, date, close) VALUES (?,?,?)", name, day, float(close))
        row = markets.sectors(NOW)["rows"][0]
        self.assertIsNotNone(row["ret"]["1w"])
        self.assertIsNone(row["ret"]["2w"])
        self.assertIsNone(row["moved"]["1w"])  # 5 sessions back plus 5 more would be 10 sessions
        self.assertEqual(markets.sectors(NOW)["sessions"], 8)

    def test_no_data_is_an_empty_table(self):
        self.assertEqual(markets.sectors(NOW)["rows"], [])


class ClosePack(Base):
    def test_summary_lists_strongest_weakest_and_movers(self):
        days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-08", periods=40)]
        for name, rate in (("Nifty 50", 0.001), ("Nifty IT", 0.01), ("Nifty Bank", -0.01), ("Nifty Auto", 0.0),
                           ("Nifty Pharma", 0.004), ("Nifty Metal", -0.004)):
            for i, day in enumerate(days):
                core.run("INSERT INTO index_daily (name, date, close) VALUES (?,?,?)", name, day, 1000 * (1 + rate) ** i)
        self.series("UP", growth(0.05))
        self.series("DOWN", growth(-0.05))
        core.run("INSERT INTO universe VALUES ('UP','Up','Alpha','EQ',1,0)")
        core.run("INSERT INTO universe VALUES ('DOWN','Down','Alpha','EQ',1,0)")
        lines = markets.close_summary(NOW)
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[0].startswith("Sector indices on 2026-12-08 (Nifty 50 +0.10%)"))
        self.assertTrue(lines[1].startswith("Strongest: IT +1.00%"))
        self.assertIn("Pharma +0.40%", lines[1])
        self.assertTrue(lines[2].startswith("Weakest: Bank -1.00%"))
        self.assertIn("UP +5.0%", lines[3])
        self.assertIn("DOWN -5.0%", lines[4])

    def test_pack_has_the_section_even_with_no_data(self):
        pack = analyst.context("close")
        self.assertIn("## Sectors and biggest movers, NSE end-of-day files", pack)
        self.assertNotIn("Sectors and biggest movers", analyst.context("morning"))


class Pages(Base):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def api(self, path):
        with urllib.request.urlopen(self.base + "/api/" + path, timeout=15) as res:
            return json.loads(res.read())

    def test_pages_answer_on_an_empty_desk(self):
        sec = self.api("sectors")
        self.assertEqual((sec["sectors"]["rows"], sec["industries"], sec["asof"]), ([], [], None))
        self.assertEqual({t["theme"] for t in sec["themes"]}, set(core.config()["themes"]))
        mov = self.api("movers")
        self.assertEqual((mov["universe"], mov["periods"]), ("tm", {}))
        self.assertEqual(self.api("movers?universe=all")["universe"], "all")

    def test_pages_carry_the_tables(self):
        self.series("UP", growth(0.01))
        core.run("INSERT INTO universe VALUES ('UP','Up','Alpha','EQ',1,0)")
        with mock.patch.object(markets.core, "now_ist", lambda at=None: datetime.fromtimestamp(
                NOW if at is None else at, core.IST)):
            sec, mov = self.api("sectors"), self.api("movers")
        self.assertEqual(sec["industries"][0]["industry"], "Alpha")
        self.assertEqual(mov["periods"]["1w"]["gainers"][0]["symbol"], "UP")
        self.assertEqual(list(mov["periods"]), ["1d", "1w", "2w", "1m"])


if __name__ == "__main__":
    unittest.main()
