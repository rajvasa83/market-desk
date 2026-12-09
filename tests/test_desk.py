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
from datetime import datetime, timedelta
from pathlib import Path

os.environ["MARKET_DESK_DATA"] = tempfile.mkdtemp(prefix="desk-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["MARKET_DESK_OFFLINE"] = "1"
from desk import company, analyst, core, engine, server, service, sources  # noqa: E402

engine.notify = lambda *a: None  # no pop-ups from tests


def day(offset: int) -> str:
    return (core.now_ist() + timedelta(days=offset)).strftime("%Y-%m-%d")


class Base(unittest.TestCase):
    def setUp(self):
        if core.DATA.resolve() == (core.ROOT / "data").resolve():  # a test must never run on the real database
            raise RuntimeError("Refusing to wipe the real database: set MARKET_DESK_DATA before importing desk.core")
        for table in ("quotes", "daily", "filings", "predictions", "plans", "alerts", "runs", "kv", "stocks",
                      "findings", "reports", "gems", "changes", "news", "events", "bars", "signals", "strategy_state",
                      "fundamentals", "backtests", "index_daily", "universe", "touchline"):
            core.run(f"DELETE FROM {table}")


class Sources(Base):
    def test_company_match_needs_whole_words(self):
        stocks = core.watch_symbols()
        self.assertEqual(sources.match_company("Azad Engineering Limited", stocks), "AZAD")
        self.assertEqual(sources.match_company("Supreme Petrochem Limited", stocks), "SUPPETRO")
        self.assertEqual(sources.match_company("PTC India Limited", stocks), "")
        self.assertEqual(sources.match_company("Jashn Engineering Works", stocks), "")

    def test_filing_feed(self):
        raw = (b"<rss><channel><item><title>Capri Global Capital Limited</title><link>javascript:alert(1)</link>"
               b"<description>Outcome |SUBJECT: Results</description><pubDate>08-Dec-2026 12:03:03</pubDate></item>"
               b"</channel></rss>")
        found = sources.parse_filings(raw, "announcement", core.watch_symbols())[0]
        self.assertEqual((found["symbol"], found["url"]), ("CGCL", ""))
        self.assertEqual(core.now_ist(found["published"]).strftime("%H:%M"), "12:03")

    def test_bhavcopy(self):
        raw = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
               "AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
               "AAA, EQ, 07-Dec-2026, 100, 101, 110, 99, 108, 109, 105, 5000, 5, 10, 100, -\n"
               "BBB, GB, 07-Dec-2026, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1\n")
        rows = sources.parse_bhavcopy(raw)
        self.assertEqual(rows, [("AAA", "2026-12-07", 101.0, 110.0, 99.0, 109.0, 5000.0, 100.0, None)])

    def test_nse_funds_cannot_overwrite_spot_metals(self):
        header = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
                  "AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER" + chr(10))
        yesterday = (core.now_ist() - timedelta(days=1)).strftime("%d-%b-%Y")
        line = ", EQ, " + yesterday + ", 1, 1, 1, 1, 1, 157, 1, 1, 1, 1, 1, 1" + chr(10)
        original, sources.fetch = sources.fetch, lambda url: (header + "SILVER" + line + "AAA" + line).encode()
        try:
            sources.bhavcopy(days=4)
        finally:
            sources.fetch = original
        self.assertEqual({r["symbol"] for r in core.rows("SELECT symbol FROM daily")}, {"AAA"})

    def test_older_quote_never_overwrites_newer(self):
        sources.save_quote("AZAD", 100, 1.0, 2000, "a")
        sources.save_quote("AZAD", 90, None, 1000, "b")
        sources.save_quote("AZAD", 101, None, 3000, "c")
        self.assertEqual(core.one("SELECT price, change_pct FROM quotes"), {"price": 101, "change_pct": 1.0})


class Engine(Base):
    def test_plan_alerts_fire_once_from_the_correct_side(self):
        core.insert("plans", ts=1, symbol="AZAD", direction="long", entry=105, stop=95, target=120, base=100,
                    status="active")
        sources.save_quote("AZAD", 100, 0, time.time(), "t")
        self.assertEqual(engine.check_prices(), 0)
        sources.save_quote("AZAD", 106, 0, time.time(), "t")
        self.assertEqual(engine.check_prices(), 1)
        self.assertEqual(engine.check_prices(), 0)
        sources.save_quote("AZAD", 94, 0, time.time(), "t")
        self.assertEqual(engine.check_prices(), 1)

    def test_scoring_uses_the_real_close(self):
        def predict(op, level):
            return core.insert("predictions", ts=1, symbol="AZAD", op=op, level=level, due=day(-1), confidence=0.6,
                               reason="r", status="open")
        up, down = predict("above", 100), predict("below", 100)
        core.insert("daily", symbol="AZAD", date=day(-1), close=104)
        self.assertEqual(engine.score_predictions(), 2)
        self.assertEqual(core.one("SELECT status FROM predictions WHERE id=?", up)["status"], "right")
        self.assertEqual(core.one("SELECT status FROM predictions WHERE id=?", down)["status"], "wrong")

    def test_scoring_waits_when_the_close_is_not_published(self):
        core.insert("predictions", ts=1, symbol="AZAD", op="above", level=1, due=day(-1), confidence=0.6, reason="r",
                    status="open")
        core.insert("daily", symbol="AZAD", date=day(-2), close=104)
        self.assertEqual(engine.score_predictions(), 0)


class News(Base):
    def add(self, title, url, symbols=""):
        core.insert("news", id=title + url, title=title, url=url, source="s", symbols=symbols, gold=0,
                    published=time.time(), fetched=time.time())

    def test_stock_alert_only_for_important_headlines(self):
        self.add("Jash Engineering wins large water order", "https://a.example/1", "JASH")
        self.add("Jash Engineering wins big water order from city", "https://b.example/2", "JASH")
        self.add("Jash Engineering celebrates founders day", "https://a.example/3", "JASH")
        self.assertEqual(engine.check_news(), 1)
        self.assertEqual(engine.check_news(), 0)

    def test_long_company_name_does_not_hide_a_second_story(self):
        self.add("Capri Global Capital raises funds through bonds", "https://a.example/1", "CGCL")
        self.add("Capri Global Capital quarterly profit doubles", "https://a.example/2", "CGCL")
        self.assertEqual(engine.check_news(), 2)

    def test_routine_price_articles_are_not_major(self):
        self.add("Gold prices today: rates shine on Fed rate hike buzz", "https://a.example/1")
        self.add("Gold rates today shine amid Fed rate hike buzz", "https://b.example/2")
        self.assertEqual(engine.check_news(), 0)

    def test_major_story_needs_two_publishers(self):
        self.add("RBI surprises with repo rate cut of 50 points", "https://a.example/1")
        self.assertEqual(engine.check_news(), 0)
        self.add("Surprise repo rate cut: RBI lowers by 50 points", "https://b.example/2")
        self.assertEqual(engine.check_news(), 1)

    def test_market_move(self):
        sources.save_quote("NIFTY", 25000, -2.1, time.time(), "t")
        self.assertEqual(engine.check_market(), 1)
        self.assertEqual(engine.check_market(), 0)

    def test_deals_keep_only_watched_stocks(self):
        raw = ("Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price" + chr(10)
               + "07-Dec-2026,SPLPETRO,Supreme Petrochem,SOME FUND,BUY,1000,680" + chr(10)
               + "07-Dec-2026,OTHER,Other,X,SELL,1,1" + chr(10))
        found = sources.parse_deals(raw, "bulk deal", core.watch_symbols())
        self.assertEqual([(f["symbol"], f["title"]) for f in found],
                         [("SUPPETRO", "BUY 1000 shares at 680 by SOME FUND")])


class Company(Base):
    def setUp(self):
        super().setUp()
        core.insert("universe", symbol="KEI", name="KEI Industries Ltd.", industry="Capital Goods", series="EQ", tm=1,
                    updated=time.time())

    def test_a_short_name_does_not_match_unrelated_headlines(self):
        stock = {"symbol": "BSE", "name": "BSE Ltd.", "match": core.match_terms("BSE Ltd.")}
        self.assertEqual(sources.match_text("BSE Sensex ends 600 points higher", [stock]), [])
        self.assertEqual(sources.match_text("BSE share price jumps after results", [stock]), ["BSE"])
        self.assertEqual(sources.match_text("BSE Ltd. gets approval", [stock]), ["BSE"])

    def test_symbol_or_name_resolves_and_the_name_is_filled_in(self):
        for typed in (("kei", ""), ("", "KEI Industries"), ("kei ind", "")):
            self.assertEqual(company.resolve(*typed), ("KEI", ""), typed)
        self.assertIsNone(company.resolve("NOSUCHCO")[0])
        original, company.start = company.start, lambda *a, **k: True
        try:
            self.assertTrue(server.action({"type": "stock_add", "symbol": "KEI"})["ok"])
        finally:
            company.start = original
        added = next(s for s in core.watch_symbols() if s["symbol"] == "KEI")
        self.assertEqual((added["name"], added["match"]), ("KEI Industries Ltd.", ["KEI Industries", "KEI Industries Ltd."]))
        self.assertEqual(sources.match_text("KEI Industries wins cable order", [added]), ["KEI"])


class SharedIndex(Base):
    def test_banknifty_and_nifty_bank_share_one_yahoo_symbol_and_both_update(self):
        self.assertEqual(sources.yahoo_map()["^NSEBANK"], "BANKNIFTY")
        sources.save_quote("BANKNIFTY", 64000, 0.5, time.time(), "t")
        self.assertEqual({q["symbol"] for q in core.rows("SELECT symbol FROM quotes")}, {"BANKNIFTY", "Nifty Bank"})


class Sudden(Base):
    def setUp(self):
        super().setUp()
        engine.TICKS.clear()
        engine.LAST.clear()

    def test_watched_stock_alerts_at_two_percent_in_five_minutes(self):
        now = time.time()
        engine.record_tick("JASH", 100, 1.0, now - 200)
        engine.record_tick("JASH", 102.5, 3.5, now)
        self.assertEqual(engine.check_sudden(now), 1)
        self.assertEqual(engine.check_sudden(now), 0)
        self.assertEqual(core.one("SELECT symbol, kind FROM alerts")["symbol"], "JASH")

    def test_other_stocks_need_a_bigger_move_and_never_wake_the_hourly_run(self):
        now = time.time()
        engine.record_tick("ZZZ", 100, 1.0, now - 200)
        engine.record_tick("ZZZ", 103, 4.0, now)           # 3%: not enough for a stock that is not yours
        self.assertEqual(engine.check_sudden(now), 0)
        engine.record_tick("ZZZ", 105, 6.0, now + 1)       # 5%
        self.assertEqual(engine.check_sudden(now + 1), 1)
        self.assertEqual(core.one("SELECT symbol FROM alerts")["symbol"], "")

    def test_penny_stocks_and_stale_ticks_are_ignored(self):
        now = time.time()
        engine.record_tick("PENNY", 10, 1, now - 200)
        engine.record_tick("PENNY", 12, 20, now)
        engine.record_tick("OLD", 100, 1, now - 900)
        engine.record_tick("OLD", 120, 20, now - 600)
        self.assertEqual(engine.check_sudden(now), 0)

    def test_live_movers_lists_recent_ticks_only(self):
        now = time.time()
        engine.record_tick("UP", 100, 5.0, now - 10)
        engine.record_tick("DOWN", 100, -6.0, now - 10)
        engine.record_tick("GONE", 100, 9.0, now - 3000)
        live = engine.live_movers(now=now)
        self.assertEqual(([m["symbol"] for m in live["gainers"]], [m["symbol"] for m in live["losers"]]), (["UP"], ["DOWN"]))


class YahooFundamentals(Base):
    def test_fills_gaps_but_never_replaces_a_screener_import(self):
        from desk import scanner
        self.assertTrue(scanner.store_yahoo_fundamentals("JASH", {"roe": 15.0, "de": 0.1, "peg": None}))
        self.assertEqual(scanner.fundamentals()["JASH"], {"roe": 15.0, "de": 0.1, "_src": "yahoo"})
        self.assertTrue(scanner.store_yahoo_fundamentals("JASH", {"roe": 16.0}))   # Yahoo's own row is refreshed
        core.run("INSERT OR REPLACE INTO fundamentals (symbol, data, updated) VALUES (?,?,?)", "AZAD", '{"roe": 20}', 1)
        self.assertFalse(scanner.store_yahoo_fundamentals("AZAD", {"roe": 5.0}))
        self.assertEqual(scanner.fundamentals()["AZAD"], {"roe": 20})


RSS = """<?xml version="1.0"?><rss><channel>{}</channel></rss>"""
ITEM = "<item><title>{c}</title><description>{d}</description><link>https://x.example/{c}</link><pubDate>{p}</pubDate></item>"


class SelfCheck(Base):
    def test_a_stale_feed_is_reported_and_stored_for_home(self):
        from desk import selfcheck
        with mock.patch.object(engine, "feed_health", return_value=[{"name": "prices", "stale": True, "error": "boom"}]), \
                mock.patch.object(selfcheck, "pages_slow_or_failing", return_value=["page news fails: URLError"]):
            self.assertEqual(selfcheck.run(), 2)
        saved = core.kv_get("selfcheck")
        self.assertIn("feed prices is stale: boom", saved["issues"])
        self.assertTrue(core.one("SELECT 1 AS x FROM alerts WHERE kind='desk health'"))

    def test_a_page_slow_once_is_not_reported_if_fine_on_the_second_look(self):
        from desk import selfcheck
        answers = iter([(9.0, ""), (0.3, "")] + [(0.1, "")] * 40)
        with mock.patch.object(selfcheck, "_try", side_effect=lambda page: next(answers)), mock.patch.object(selfcheck.time, "sleep"):
            self.assertEqual(selfcheck.pages_slow_or_failing(), [])

    def test_a_page_failing_twice_is_reported(self):
        from desk import selfcheck
        with mock.patch.object(selfcheck, "_try", return_value=(15.0, "TimeoutError")), mock.patch.object(selfcheck.time, "sleep"):
            self.assertEqual(len(selfcheck.pages_slow_or_failing()), len(selfcheck.PAGES))

    def test_nothing_wrong_stores_an_empty_list(self):
        from desk import selfcheck
        with mock.patch.object(engine, "feed_health", return_value=[]), mock.patch.object(selfcheck, "pages_slow_or_failing", return_value=[]):
            self.assertEqual(selfcheck.run(), 0)
        self.assertEqual(core.kv_get("selfcheck")["issues"], [])


class PublishDates(Base):
    def feed(self, stamp):
        return RSS.format("".join(ITEM.format(c=f"Co {i} Limited", d=f"SERIES:EQ |PURPOSE:DIVIDEND {i}", p=stamp)
                                  for i in range(5))).encode()

    def test_a_restamped_feed_does_not_make_old_announcements_new(self):
        first = sources.parse_filings(self.feed("09-Dec-2026 10:12:00"), "corporate action", [])
        again = sources.parse_filings(self.feed("09-Dec-2026 10:30:00"), "corporate action", [])
        self.assertEqual([f["id"] for f in first], [f["id"] for f in again])

    def test_real_publish_times_still_make_distinct_filings(self):
        one = ITEM.format(c="A Limited", d="x", p="09-Dec-2026 10:00:00") + ITEM.format(c="A Limited", d="x", p="09-Dec-2026 11:00:00")
        found = sources.parse_filings(RSS.format(one).encode(), "results", [])
        self.assertEqual(len({f["id"] for f in found}), 2)

    def test_claude_dates_become_times_and_junk_is_ignored(self):
        self.assertIsNotNone(analyst._published("2026-12-09T10:15+05:30"))
        self.assertIsNotNone(analyst._published("2026-12-09"))
        self.assertIsNone(analyst._published("yesterday"))
        self.assertIsNone(analyst._published(""))

    def test_lessons_reach_the_next_run(self):
        core.insert("lessons", ts=time.time(), area="gold", text="Keep gold updates short when nothing moved.")
        self.assertIn("Keep gold updates short", analyst.context("gold"))
        self.assertNotIn("Keep gold updates short", analyst.context("hourly"))

    def test_news_page_is_sorted_by_publication_time(self):
        now = time.time()
        for n, age in enumerate((5000, 100, 3000)):
            core.insert("news", id=str(n), title=f"t{n}", url="https://a.example", source="s", symbols="JASH", gold=0,
                        published=now - age, fetched=now)   # found in the order 0, 1, 2
        self.assertEqual([r["title"] for r in server.page("news", {})["mine"]], ["t1", "t2", "t0"])


class Analyst(Base):
    def store(self, **out):
        return analyst.store_market("close", 1, {"headline": "h", "summary": [], "findings": [], **out})

    def test_bad_output_is_rejected(self):
        sources.save_quote("AZAD", 100, 0, time.time(), "t")
        note = self.store(
            findings=[{"symbol": "AZAD", "kind": "finding", "headline": "x", "source": "s", "url": "file:///c"}],
            predictions=[{"symbol": "AZAD", "op": "above", "level": 900, "due": day(5), "confidence": 0.7, "reason": "r"},
                         {"symbol": "AZAD", "op": "above", "level": 105, "due": day(-3), "confidence": 0.7, "reason": "r"},
                         {"symbol": "ZZZ", "op": "above", "level": 105, "due": day(5), "confidence": 0.7, "reason": "r"}],
            plans=[{"symbol": "AZAD", "direction": "long", "entry": 100, "stop": 110, "target": 120, "reason": "r"}])
        self.assertIn("without a source link", note)
        for table in ("findings", "predictions", "plans"):
            self.assertEqual(core.rows(f"SELECT * FROM {table}"), [])

    def test_good_output_is_stored_as_ideas(self):
        sources.save_quote("AZAD", 100, 0, time.time(), "t")
        self.store(predictions=[{"symbol": "azad", "op": "above", "level": 105, "due": day(5), "confidence": 0.7,
                                 "reason": "r"}],
                   plans=[{"symbol": "AZAD", "direction": "long", "entry": 101, "stop": 95, "target": 115,
                           "reason": "r"}])
        self.assertEqual(core.one("SELECT status, base FROM predictions"), {"status": "open", "base": 100})
        self.assertEqual(core.one("SELECT status FROM plans")["status"], "idea")

    def test_holdings_never_reach_claude(self):
        core.insert("stocks", symbol="AZAD", qty=4321, avg_price=987.65)
        pack = analyst.context("close")
        self.assertIn("AZAD = Azad Engineering (held)", pack)
        self.assertNotIn("4321", pack)
        self.assertNotIn("987.65", pack)

    def test_claude_gets_web_tools_only(self):
        cmd = analyst.command("close")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "WebSearch,WebFetch")
        self.assertEqual(analyst.command("review")[analyst.command("review").index("--tools") + 1], "")
        for flag in ("--restricted", "--strict-mcp-config"):
            self.assertIn(flag, cmd)

    def test_usage_guard(self):
        later = time.time() + 3600
        core.kv_set("usage", {"five_hour": {"utilization": 0.72, "resetsAt": later}})
        self.assertTrue(analyst.may_run("gold"))
        self.assertEqual(analyst.may_run("close"), "")
        core.kv_set("usage", {"five_hour": {"utilization": 0.99, "resetsAt": time.time() - 1}})
        self.assertEqual(analyst.may_run("gold"), "")

    def test_two_failures_revert_a_recent_change(self):
        core.insert("changes", ts=1, job="gold", instruction="i", why="w", status="applied", decided=time.time())
        for _ in range(2):
            core.insert("runs", job="gold", slot="s", started=time.time(), status="error")
        self.assertEqual(analyst.revert_failing_changes("gold"), 1)

    def test_stream_parsing(self):
        lines = [{"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.5}}}},
                 {"type": "result", "structured_output": {"a": 1}}]
        parsed = analyst.parse_stream("noise\n" + "\n".join(map(json.dumps, lines)))
        self.assertEqual(parsed["usage"]["five_hour"]["utilization"], 0.5)
        self.assertEqual(parsed["result"]["structured_output"], {"a": 1})


class Schedule(Base):
    def at(self, text):
        return datetime.fromisoformat(text).replace(tzinfo=core.IST)

    def test_catch_up_only_while_useful(self):
        self.assertEqual(service.latest_slot("morning", self.at("2026-12-08 09:30"))[0], "morning:2026-12-08 08:45")
        self.assertIsNone(service.latest_slot("morning", self.at("2026-12-08 12:00")))
        self.assertIsNone(service.latest_slot("close", self.at("2026-12-12 17:00")))  # Saturday
        self.assertEqual(service.latest_slot("review", self.at("2026-12-09 07:00"))[0], "review:2026-12-08 21:30")

    def test_quiet_hour_is_skipped(self):
        self.assertTrue(service.worth_running("hourly"))
        engine.alert("k", "AZAD", "big move", "m")
        self.assertEqual(service.worth_running("hourly"), "")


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
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_every_page_answers(self):
        for name in ("home", "news", "strategy", "stocks", "files", "stock?symbol=AZAD", "findings", "plans", "live",
                     "predictions", "lessons", "gems", "filings", "data", "runs", "changes", "proof", "scanner", "scores"):
            self.assertEqual(self.request("/api/" + name)[0], 200, name)
        for path in ("/", "/app.js", "/style.css", "/export/daily.csv"):
            self.assertEqual(self.request(path)[0], 200, path)

    PUBLIC = "desk.example.ts.net"
    FORWARD = {"Host": PUBLIC, "X-Forwarded-For": "203.0.113.9", "Origin": "https://" + PUBLIC, "X-Desk": "1"}

    def public(self):
        from desk import auth
        tmp = Path(tempfile.mkdtemp()) / "auth.json"
        stack = [mock.patch.object(server, "public_host", return_value=self.PUBLIC), mock.patch.object(auth, "FILE", tmp),
                 mock.patch.object(auth.time, "sleep")]
        for m in stack:
            m.start()
            self.addCleanup(m.stop)
        auth._failures.clear(); auth._everyone.clear()
        auth.set_password("abcd-efgh-jkmn-pqrs")
        return auth

    def login(self, password):
        return urllib.request.Request(self.base + "/login", data=json.dumps({"password": password}).encode(), headers=self.FORWARD)

    def post_login(self, password):
        try:
            with urllib.request.urlopen(self.login(password), timeout=10) as res:
                return res.status, res.headers.get("Set-Cookie", "")
        except urllib.error.HTTPError as error:
            return error.code, ""

    def test_public_address_needs_the_password(self):
        self.public()
        self.assertEqual(self.request("/api/home", headers=self.FORWARD)[0], 401)
        self.assertEqual(self.request("/api/action", {"type": "playbook_add", "text": "x"}, self.FORWARD)[0], 401)
        self.assertEqual(self.request("/export/daily.csv", headers=self.FORWARD)[0], 401)
        page = self.request("/", headers=self.FORWARD)
        self.assertIn(b"Log in", page[1])
        self.assertNotIn(b"Market Desk</h2>", page[1])
        status, cookie = self.post_login("wrong")
        self.assertEqual(status, 401)
        status, cookie = self.post_login("ABCD EFGH jkmn-pqrs")   # case, spaces and dashes do not matter
        self.assertEqual(status, 200)
        for flag in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(flag, cookie)
        session = {**self.FORWARD, "Cookie": cookie.split(";")[0]}
        self.assertEqual(self.request("/api/home", headers=session)[0], 200)
        self.assertEqual(self.request("/api/action", {"type": "playbook_add", "text": "from a phone"}, session)[0], 200)
        self.assertEqual(self.request("/api/action", {"type": "playbook_add", "text": "x"}, {**session, "Origin": "https://evil.example"})[0], 403)

    def test_devices_stay_signed_in_listed_and_can_be_signed_out(self):
        auth = self.public()
        status, cookie = self.post_login("abcd-efgh-jkmn-pqrs")
        token = cookie.split(";")[0].split("=", 1)[1]
        self.assertIn("Max-Age=31536000", cookie)   # a year
        self.assertTrue(auth.valid(token))
        listed = auth.devices(token)
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["this"])
        self.assertEqual(auth.revoke(listed[0]["id"]), 1)
        self.assertFalse(auth.valid(token))
        self.assertEqual(auth.devices(), [])

    def test_easy_passwords_are_refused(self):
        from desk import auth
        for bad in ("admin", "admin12345678", "short1", "aaaaaaaaaaaa", "Password2026"):
            self.assertTrue(auth.weak(bad), bad)
        self.assertEqual(auth.weak("tiger-lamp-river7"), "")

    def test_too_many_wrong_passwords_lock_the_address_out(self):
        self.public()
        for _ in range(5):
            self.assertEqual(self.post_login("nope")[0], 401)
        self.assertEqual(self.post_login("nope")[0], 429)
        self.assertEqual(self.post_login("abcd-efgh-jkmn-pqrs")[0], 429)   # even the right one, while locked

    def test_a_proxied_request_is_never_treated_as_this_laptop(self):
        self.public()
        sneaky = {"X-Forwarded-For": "203.0.113.9"}   # claims to be 127.0.0.1 but came through a tunnel
        self.assertEqual(self.request("/api/home", headers=sneaky)[0], 403)
        self.assertEqual(self.request("/api/home", headers={"Host": "other.example"})[0], 403)

    def test_public_address_is_off_until_a_host_and_password_exist(self):
        self.assertEqual(self.request("/api/home", headers={"Host": self.PUBLIC, "X-Forwarded-For": "1.2.3.4"})[0], 403)

    def test_outsiders_are_refused(self):
        self.assertEqual(self.request("/api/home", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("/api/action", {"type": "playbook_add", "text": "x"})[0], 403)
        self.assertEqual(self.request("/../config.json")[0], 404)
        self.assertEqual(self.request("/export/kv.csv")[0], 404)

    def test_holdings_import(self):
        csv_text = "Report\nScrip Name,Net Qty,Avg Price,LTP\nSPLPETRO-EQ,10,\"1,234.50\",700\nTotal,,,\n"
        status, body = self.request("/api/action", {"type": "holdings_import", "csv": csv_text}, {"X-Desk": "1"})
        self.assertEqual((status, json.loads(body)["count"]), (200, 1))
        self.assertEqual(core.one("SELECT symbol, qty, avg_price FROM stocks"),
                         {"symbol": "SUPPETRO", "qty": 10, "avg_price": 1234.5})


if __name__ == "__main__":
    unittest.main()
