"""The Marwadi tab script, run in a real headless browser against fixture pages, then its payload sent to the real server.

Marwadi's own pages need a login, so these fixtures are hand-made holdings and order tables in the two common shapes
(<table> and ARIA grid). They prove the script reads tables, collapses whitespace, never writes to the page, and that
what it reads imports; they do not prove Marwadi's markup matches."""
import functools
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ["MARKET_DESK_DATA"] = tempfile.mkdtemp(prefix="desk-capture-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["MARKET_DESK_OFFLINE"] = "1"
from desk import core, server  # noqa: E402

TEMPLATE = (Path(__file__).resolve().parent.parent / "browser" / "marwadi-capture.template.js").read_text(encoding="utf-8")
CHROME = next((p for p in (
    os.environ.get("CHROME_PATH"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    shutil.which("google-chrome"), shutil.which("chromium")) if p and Path(p).exists()), None)

# GM_xmlhttpRequest does not exist outside a userscript manager: the stand-in writes the request into the page.
SHIM = """<script>
window.sent = [];
window.GM_xmlhttpRequest = (req) => { window.sent.push(req); const out = document.createElement('pre'); out.id = 'sent' + window.sent.length;
  out.textContent = JSON.stringify({ url: req.url, headers: req.headers, data: req.data }); document.documentElement.appendChild(out);
  req.onload({ status: 200 }); };
window.setInterval = (fn) => { fn(); return 1; };
</script>"""

HOLDINGS_TABLE = """<table><thead><tr><th>Symbol</th><th>Qty.</th><th>Avg. price</th><th>LTP</th><th>P&amp;L</th></tr></thead><tbody>
<tr><td>ASHAPURMIN-EQ</td><td> 120 </td><td>₹ 1,234.50</td><td>1,300.00</td><td>7,860.00</td></tr>
<tr><td>AZAD</td><td>15</td><td>1,650.00</td><td>1,700.10</td><td>751.50</td></tr>
<tr><td>Total</td><td></td><td></td><td></td><td>8,611.50</td></tr></tbody></table>"""

HOLDINGS_GRID = """<div role="grid"><div role="row"><span role="columnheader">Scrip</span><span role="columnheader">Quantity</span>
<span role="columnheader">Average Price</span></div>
<div role="row"><span role="gridcell">CGCL</span><span role="gridcell">40</span><span role="gridcell">  210.25 </span></div>
<div role="row"><span role="gridcell">PTCIL</span><span role="gridcell">2</span><span role="gridcell">12,500</span></div></div>"""

ORDERS_TABLE = """<table><tr><th>Time</th><th>Symbol</th><th>Qty</th><th>Price</th></tr>
<tr><td>10:01</td><td>AZAD</td><td>5</td><td>1,600</td></tr></table>"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def run_page(path: str, body: str) -> list[dict]:
    """Load the script on a page with that body in headless Chrome; return the requests it tried to send."""
    page = f"<!doctype html><html><head><meta charset='utf-8'>{SHIM}</head><body>{body}<script>{TEMPLATE.replace('__TOKEN__', 'tok123').replace('__PORT__', '8790')}</script></body></html>"
    folder = Path(tempfile.mkdtemp(prefix="capture-page-"))
    (folder / "page.html").write_text(page, encoding="utf-8")
    # the script only reads location.pathname, so serve the fixture on a path that matches the case
    server_dir = folder / "site"
    target = server_dir / path.strip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page, encoding="utf-8")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(server_dir)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        dom = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={folder / 'profile'}",
                              "--virtual-time-budget=3000", "--dump-dom", f"http://127.0.0.1:{httpd.server_address[1]}{path}"],
                             capture_output=True, text=True, timeout=60).stdout
    finally:
        httpd.shutdown()
        httpd.server_close()
    return [json.loads(html.unescape(m)) for m in re.findall(r'<pre id="sent\d+">(.*?)</pre>', dom, re.S)]


@unittest.skipUnless(CHROME, "no Chrome, Brave or Edge found (set CHROME_PATH)")
class Capture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        core.run("DELETE FROM stocks")
        core.run("DELETE FROM kv")

    def post(self, request: dict) -> dict:
        req = urllib.request.Request(self.base + "/capture", data=request["data"].encode(),
                                     headers={**request["headers"], "X-Desk-Token": server.capture_token()})
        with urllib.request.urlopen(req, timeout=15) as res:
            return json.loads(res.read())

    def test_holdings_table_is_read_sent_with_the_token_header_and_imports(self):
        sent = run_page("/portfolio/holdings.html", HOLDINGS_TABLE)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["headers"]["X-Desk-Token"], "tok123")
        self.assertTrue(sent[0]["url"].endswith("/capture"))
        payload = json.loads(sent[0]["data"])
        self.assertTrue(payload["holdings"])
        self.assertEqual(payload["tables"][0][0], ["Symbol", "Qty.", "Avg. price", "LTP", "P&L"])
        self.assertEqual(payload["tables"][0][1][:3], ["ASHAPURMIN-EQ", "120", "₹ 1,234.50"])   # whitespace collapsed
        out = self.post(sent[0])
        self.assertEqual(out, {"ok": True, "imported": 2})   # the Total row has no quantity and is skipped
        rows = {r["symbol"]: (r["qty"], r["avg_price"]) for r in core.rows("SELECT * FROM stocks")}
        self.assertEqual(rows["ASHAPURMIN"], (120.0, 1234.5))
        self.assertEqual(rows["AZAD"], (15.0, 1650.0))

    def test_aria_grid_is_read_too(self):
        sent = run_page("/portfolio.html", HOLDINGS_GRID)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.post(sent[0])["imported"], 2)
        rows = {r["symbol"]: (r["qty"], r["avg_price"]) for r in core.rows("SELECT * FROM stocks")}
        self.assertEqual(rows["CGCL"], (40.0, 210.25))
        self.assertEqual(rows["PTCIL"], (2.0, 12500.0))

    def test_orders_page_is_captured_for_display_but_never_imported(self):
        sent = run_page("/orders.html", ORDERS_TABLE)
        self.assertFalse(json.loads(sent[0]["data"])["holdings"])
        self.assertEqual(self.post(sent[0]), {"ok": True, "imported": 0})
        self.assertEqual(core.one("SELECT COUNT(*) AS n FROM stocks")["n"], 0)
        self.assertEqual(core.kv_get("capture")["title"], "/orders.html")

    def test_page_without_tables_sends_nothing(self):
        self.assertEqual(run_page("/portfolio.html", "<p>Loading...</p><table><tr><td>only one row</td></tr></table>"), [])

    def test_script_is_read_only(self):
        for forbidden in (".click(", ".submit(", ".value =", ".value=", "dispatchEvent", "createElement", "innerHTML", "localStorage",
                          "document.cookie", "XMLHttpRequest", "fetch("):
            self.assertNotIn(forbidden, TEMPLATE)

    def test_a_wrong_token_is_refused(self):
        req = urllib.request.Request(self.base + "/capture", data=b'{"tables": []}', headers={"X-Desk-Token": "tok123"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=15)
        self.assertEqual(caught.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
