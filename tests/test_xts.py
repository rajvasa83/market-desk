"""The Marwadi XTS client against a local stand-in server that follows Symphony's published contract (login body, token in
the Authorization header, "Invalid Token" on 400, pipe-separated master, listQuotes as JSON strings). The stand-in is
written from the spec, so these tests prove the client follows the spec; they cannot prove Marwadi's server does."""
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ.setdefault("MARKET_DESK_DATA", tempfile.mkdtemp(prefix="desk-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["MARKET_DESK_OFFLINE"] = "1"
from desk import core, engine, scanner, sources, xts  # noqa: E402

engine.notify = lambda *a: None

OPEN = datetime.fromisoformat("2026-12-08 11:00").replace(tzinfo=core.IST).timestamp()     # Tuesday, session open
SUNDAY = datetime.fromisoformat("2026-12-06 11:00").replace(tzinfo=core.IST).timestamp()

MASTER = "\n".join([
    "NSECM|5001|8|AZAD|AZAD-EQ|EQ|AZAD-EQ|1100100005001|2157.3|1765.1|50890|0.05|1|1|AZAD|INE012A01025|1|1",
    "NSECM|5002|8|CGCL|CGCL-BE|BE|CGCL-BE|1100100005002|2157.3|1765.1|50890|0.05|1|1|CGCL|INE012A01026|1|1",
    "NSECM|5003|8|CGCL|CGCL-EQ|EQ|CGCL-EQ|1100100005003|2157.3|1765.1|50890|0.05|1|1|CGCL|INE012A01026|1|1",
    "NSECM|5004|8|IRBINVIT|IRBINVIT-IV|IV|IRBINVIT-IV|1100100005004|2157.3|1765.1|50890|0.05|1|1|IRBINVIT|INE012A01027|1|1",
    "NSECM|5005|8|UNWATCHED|UNWATCHED-EQ|EQ|UNWATCHED-EQ|1100100005005|10|5|5|0.05|1|1|UNWATCHED|INE012A01028|1|1",
    # futures rows in the order the header lists, then in the order the example shows (the spec disagrees with itself)
    "MCXFO|9001|1|GOLD|GOLD26DEC|FUTCOM|GOLD-FUTCOM|2114700061211|1|1|1|1|1|1|0|GOLD|2026-12-04T23:30:00|0|0|GOLD 04DEC2026|1|1",
    "MCXFO|9002|GOLD|GOLD27JAN|FUTCOM|GOLD-FUTCOM|2114700061212|1|1|1|1|1|1|0|GOLD|2027-01-05T23:30:00|0|0|GOLD 05JAN2027|1|1",
    "MCXFO|9003|GOLD|GOLD27FEB|FUTCOM|GOLD-FUTCOM|2114700061213|1|1|1|1|1|1|0|GOLD|2027-02-05T23:30:00|0|0|GOLD 05FEB2027|1|1",
])


def line(segment, ident, ltp, change, close, buy, sell):
    """A listQuotes entry shaped like the spec's example (a JSON string)."""
    return json.dumps({"MessageCode": 1501, "ExchangeSegment": segment, "ExchangeInstrumentID": ident,
                       "Touchline": {"BidInfo": {"Size": 12, "Price": ltp - 0.05, "TotalOrders": 1},
                                     "AskInfo": {"Size": 44, "Price": ltp + 0.05, "TotalOrders": 4},
                                     "LastTradedPrice": ltp, "TotalBuyQuantity": buy, "TotalSellQuantity": sell,
                                     "TotalTradedQuantity": 142999, "PercentChange": change, "Open": ltp - 1,
                                     "High": ltp + 2, "Low": ltp - 2, "Close": close, "TotalValueTraded": None}})


class Fake(BaseHTTPRequestHandler):
    log: list = []
    token = "tok-1"
    logins = 0
    valid = True
    keys = ("APP", "SECRET")
    quotes: dict = {}

    def log_message(self, *args):
        pass

    def reply(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        cls = type(self)
        cls.log.append((self.path, body, self.headers.get("Authorization")))
        if self.path == "/apimarketdata/auth/login":
            if (body.get("appKey"), body.get("secretKey")) != cls.keys or body.get("source") != "WEBAPI":
                return self.reply(400, {"type": "error", "code": "e-user-0001", "description": "Invalid Credentials"})
            cls.logins += 1
            cls.token = f"tok-{cls.logins}"
            cls.valid = True
            return self.reply(200, {"type": "success", "code": "s-user-0001", "description": "Provided Valid Credentials",
                                    "result": {"token": cls.token, "userID": "SYMP1"}})
        if self.headers.get("Authorization") != cls.token or not cls.valid:
            return self.reply(400, {"type": "error", "code": "e-token-0005", "description": "Invalid Token"})
        if self.path == "/apimarketdata/instruments/master":
            return self.reply(200, {"type": "success", "code": "s-master-0001", "result": MASTER})
        if self.path == "/apimarketdata/instruments/quotes":
            assert body["xtsMessageCode"] == 1501 and body["publishFormat"] == "JSON"
            asked = {(i["exchangeSegment"], i["exchangeInstrumentID"]) for i in body["instruments"]}
            return self.reply(200, {"type": "success", "code": "s-quotes-0001", "description": "Get quotes successfully!",
                                    "result": {"mdp": 1501, "listQuotes": [q for k, q in cls.quotes.items() if k in asked]}})
        self.reply(404, {"type": "error", "description": "no such path"})


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        for table in ("quotes", "kv", "stocks", "touchline", "bars", "daily", "feeds"):
            core.run(f"DELETE FROM {table}")
        Fake.log, Fake.logins, Fake.valid, Fake.keys = [], 0, True, ("APP", "SECRET")
        Fake.quotes = {(1, 5001): line(1, 5001, 1700.1, 0.11149580423683858, 1698.2, 150573, 356995),
                       (1, 5003): line(1, 5003, 210.25, -1.2, 212.8, 9000, 4500),
                       (1, 5004): line(1, 5004, 108.4, 0.5, 107.86, 700, 800),
                       (1, 5005): line(1, 5005, 10, 0, 10, 1, 1),
                       (51, 9002): line(51, 9002, 128000, 0.3, 127600, 50, 60)}
        xts._token.update(value=None, at=0.0)
        patcher = mock.patch.dict(os.environ, {"MARKET_DESK_XTS_APP_KEY": "APP", "MARKET_DESK_XTS_SECRET_KEY": "SECRET",
                                               "MARKET_DESK_XTS_BASE_URL": self.base})
        patcher.start()
        self.addCleanup(patcher.stop)

    def calls(self, path):
        return [c for c in Fake.log if c[0].endswith(path)]


class Credentials(Base):
    def test_all_three_values_are_needed_and_the_address_must_be_https(self):
        for name in ("MARKET_DESK_XTS_APP_KEY", "MARKET_DESK_XTS_SECRET_KEY", "MARKET_DESK_XTS_BASE_URL"):
            with mock.patch.dict(os.environ, {name: ""}), mock.patch.dict(sys.modules, {"secrets_store": None}):
                self.assertIsNone(xts.credentials(), name)
        with mock.patch.dict(os.environ, {"MARKET_DESK_XTS_BASE_URL": "http://203.0.113.9:10332"}):
            self.assertIsNone(xts.credentials())
        with mock.patch.dict(os.environ, {"MARKET_DESK_XTS_BASE_URL": "https://xts.example.in/apimarketdata/"}):
            self.assertEqual(xts.credentials()["base_url"], "https://xts.example.in")
        self.assertEqual(xts.credentials()["base_url"], self.base)   # a local test server is allowed

    def test_without_keys_nothing_runs_and_the_feed_is_not_listed(self):
        with mock.patch.dict(os.environ, {"MARKET_DESK_XTS_APP_KEY": ""}), mock.patch.dict(sys.modules, {"secrets_store": None}):
            self.assertEqual(xts.prices(now=OPEN), 0)
            self.assertEqual(Fake.log, [])
            self.assertNotIn("xts_prices", [f["name"] for f in engine.feed_health()])
            self.assertIn("No keys saved", xts.check()[0])
        self.assertIn("xts_prices", [f["name"] for f in engine.feed_health()])


class Master(Base):
    def test_equity_ids_prefer_the_eq_series_and_futures_the_nearest_unexpired(self):
        self.assertEqual(xts.parse_master(MASTER, "NSECM"), {"AZAD": 5001, "CGCL": 5003, "IRBINVIT": 5004, "UNWATCHED": 5005})
        futures = xts.parse_futures(MASTER, "MCXFO", "2026-12-08")
        self.assertEqual(futures["GOLD"], 9002)   # 9001 expired on 4 Dec, 9003 is later than 9002
        self.assertEqual(xts.parse_futures(MASTER, "MCXFO", "2026-12-01")["GOLD"], 9001)

    def test_the_master_is_fetched_once_a_day(self):
        creds = xts.credentials()
        xts.master(creds, OPEN)
        xts.master(creds, OPEN + 600)
        self.assertEqual(len(self.calls("/instruments/master")), 1)
        xts.master(creds, OPEN + 86400)
        self.assertEqual(len(self.calls("/instruments/master")), 2)


class Prices(Base):
    def test_quotes_are_saved_with_change_source_and_touchline(self):
        saved = xts.prices(now=OPEN)
        self.assertEqual(saved, 3)   # AZAD, CGCL (EQ series, not BE) and IRBINVIT; UNWATCHED and MCX are not on the list
        quotes = {q["symbol"]: q for q in core.rows("SELECT * FROM quotes")}
        self.assertEqual(sorted(quotes), ["AZAD", "CGCL", "IRBINVIT"])
        self.assertEqual((quotes["AZAD"]["price"], quotes["AZAD"]["change_pct"], quotes["AZAD"]["source"]),
                         (1700.1, 0.11, "Marwadi XTS"))
        self.assertEqual(quotes["CGCL"]["price"], 210.25)
        row = core.one("SELECT * FROM touchline WHERE symbol='AZAD'")
        self.assertEqual((row["buy_qty"], row["sell_qty"], row["close"], row["ts"]), (150573, 356995, 1698.2, OPEN))
        ask = self.calls("/instruments/quotes")[0]
        self.assertEqual(ask[2], "tok-1")
        self.assertEqual(sorted(i["exchangeInstrumentID"] for i in ask[1]["instruments"]), [5001, 5003, 5004])
        self.assertEqual({i["exchangeSegment"] for i in ask[1]["instruments"]}, {1})

    def test_the_spec_example_change_matches_the_arithmetic(self):
        # Symphony's own sample: last 2559, previous close 2556.15, PercentChange 0.1114958...
        self.assertAlmostEqual((2559 / 2556.15 - 1) * 100, 0.11149580423683858, places=9)

    def test_configured_mcx_futures_are_fetched_from_the_mcx_segment(self):
        config = {**core.config(), "xts_mcx": {"GOLD-MCX": "GOLD"}}
        with mock.patch.object(core, "config", lambda: config):
            self.assertEqual(xts.prices(now=OPEN), 4)
        self.assertEqual(core.one("SELECT price FROM quotes WHERE symbol='GOLD-MCX'")["price"], 128000)
        self.assertIn((51, 9002), {(i["exchangeSegment"], i["exchangeInstrumentID"])
                                   for i in self.calls("/instruments/quotes")[0][1]["instruments"]})

    def test_an_expired_token_logs_in_again_and_the_call_goes_through(self):
        xts.prices(now=OPEN)
        self.assertEqual(Fake.logins, 1)
        Fake.valid = False            # the server forgets the token
        self.assertEqual(xts.prices(now=OPEN + 60), 3)
        self.assertEqual(Fake.logins, 2)
        self.assertEqual(self.calls("/instruments/quotes")[-1][2], "tok-2")

    def test_a_refused_login_is_an_error_the_feed_records(self):
        Fake.keys = ("OTHER", "KEYS")
        with mock.patch.object(xts, "active", lambda now=None: True):
            self.assertIsNone(sources.collect("xts_prices"))
        feed = core.one("SELECT * FROM feeds WHERE name='xts_prices'")
        self.assertIn("login refused", feed["error"])
        self.assertIn("Invalid Credentials", feed["error"])
        self.assertEqual(core.rows("SELECT * FROM quotes"), [])

    def test_outside_the_session_nothing_is_requested(self):
        self.assertEqual(xts.prices(now=SUNDAY), 0)
        self.assertEqual(xts.prices(now=OPEN + 6 * 3600), 0)   # 17:00
        self.assertEqual(Fake.log, [])
        self.assertTrue(xts.active(OPEN))

    def test_a_newer_quote_wins_and_an_older_one_does_not_overwrite_it(self):
        sources.save_quote("AZAD", 1650.0, 1.0, OPEN - 300, "Yahoo")
        xts.prices(now=OPEN)
        self.assertEqual(core.one("SELECT price, source FROM quotes WHERE symbol='AZAD'")["source"], "Marwadi XTS")
        sources.save_quote("AZAD", 1600.0, 0.0, OPEN - 60, "Yahoo")   # Yahoo's minute bar arrives late
        self.assertEqual(core.one("SELECT price FROM quotes WHERE symbol='AZAD'")["price"], 1700.1)

    def test_a_reply_with_no_usable_quote_is_an_error_not_a_silent_zero(self):
        Fake.quotes = {(1, 5001): json.dumps({"ExchangeSegment": 1, "ExchangeInstrumentID": 5001, "Touchline": {}})}
        with self.assertRaises(xts.XtsError):
            xts.prices(now=OPEN)

    def test_check_walks_every_step(self):
        out = xts.check()
        self.assertEqual(out[0], "login ok")
        self.assertTrue(any(line.startswith("quotes ok: 3 saved") for line in out), out)
        Fake.keys = ("x", "y")
        xts._token.update(value=None)
        self.assertTrue(xts.check()[-1].startswith("FAILED"))


class VolumePage(Base):
    def test_buy_sell_comes_from_a_fresh_touchline_only(self):
        xts.prices(now=OPEN)
        row = next(r for r in scanner.volume_table(now=OPEN + 120) if r["symbol"] == "AZAD")
        self.assertEqual(row["buy_sell"]["buy"], 150573)
        self.assertEqual(row["buy_sell"]["sell"], 356995)
        self.assertAlmostEqual(row["buy_sell"]["ratio"], 0.42, places=2)
        stale = next(r for r in scanner.volume_table(now=OPEN + 20 * 60) if r["symbol"] == "AZAD")
        self.assertIsNone(stale["buy_sell"])
        other = next(r for r in scanner.volume_table(now=OPEN + 120) if r["symbol"] == "CGCL")
        self.assertEqual(other["buy_sell"]["buy"], 9000)


if __name__ == "__main__":
    unittest.main()
