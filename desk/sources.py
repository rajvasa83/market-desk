"""Free data collectors. Each returns the number of new or updated rows; collect() records feed health."""
import csv
import functools
import hashlib
import http.client
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

from . import core

AGENT = "Mozilla/5.0 (compatible; market-desk/1.0)"
NSE_FEEDS = {
    "announcement": "Online_announcements", "results": "Financial_Results", "board meeting": "Board_Meetings",
    "corporate action": "Corporate_action", "insider trade": "InsiderTrading",
}
NEWS_FEEDS = {
    "CNBC-TV18": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml",
    "Bloomberg Markets": "https://feeds.bloomberg.com/markets/news.rss",
    "Bloomberg Politics": "https://feeds.bloomberg.com/politics/news.rss",
    "Reuters (via Google News)": "https://news.google.com/rss/search?q=site:reuters.com+India+OR+markets+OR+oil+OR+gold+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    "Zerodha Pulse": "https://pulse.zerodha.com/feed.xml",
    "Livemint": "https://www.livemint.com/rss/markets",
    "ET Markets": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "ET Top Stories": "https://economictimes.indiatimes.com/rssfeedstopstories.cms",
    "Hindu BusinessLine": "https://www.thehindubusinessline.com/markets/feeder/default.rss",
    "NDTV Profit": "https://feeds.feedburner.com/ndtvprofit-latest",
    "Investing.com": "https://www.investing.com/rss/news.rss",
    "FXStreet": "https://www.fxstreet.com/rss/news",
    "BBC Business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "RBI press releases": "https://www.rbi.org.in/pressreleases_rss.xml",
    "SEBI": "https://www.sebi.gov.in/sebirss.xml",
    "OilPrice": "https://oilprice.com/rss/main",
}
GOLD_WORDS = re.compile(r"\b(gold|silver|bullion|comex|mcx)\b", re.I)


def fetch(url: str, timeout: int = 30) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(30_000_000)


def _id(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()


def _clean(text: str | None, limit: int = 500) -> str:
    return " ".join((text or "").split())[:limit]


def _web(url: str | None) -> str:
    url = (url or "").strip()
    return url if url.startswith(("https://", "http://")) else ""


def rss_items(raw: bytes) -> list[dict]:
    root = ET.fromstring(raw.lstrip())
    return [{child.tag: (child.text or "").strip() for child in item} for item in root.iter("item")]


def when(text: str) -> float:
    """RSS dates (RFC 822) and NSE's own '08-Dec-2026 12:03:03' (India time)."""
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(text.strip(), fmt).replace(tzinfo=core.IST).timestamp()
        except ValueError:
            pass
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=core.IST)
        return parsed.timestamp()
    except (TypeError, ValueError):
        return time.time()


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def match_company(company: str, stocks: list[dict]) -> str:
    """The watchlist symbol a company name belongs to, else ''. Whole words only."""
    padded = f" {_norm(company)} "
    for stock in stocks:
        if any(m and f" {_norm(m)} " in padded for m in stock.get("match", [])):
            return stock["symbol"]
    return ""


def match_text(text: str, stocks: list[dict]) -> list[str]:
    padded = f" {_norm(text)} "
    found = []
    for stock in stocks:
        words = list(stock.get("match", [])) + [stock["name"]]
        if any(w and f" {_norm(w)} " in padded for w in words):
            found.append(stock["symbol"])
    return found


def parse_filings(raw: bytes, category: str, stocks: list[dict]) -> list[dict]:
    out = []
    items = rss_items(raw)
    # NSE stamps some feeds (corporate actions) with its own refresh time on every item: that is not a publishing time,
    # and it must not make the same announcement look new each refresh.
    restamped = len(items) > 3 and len({i.get("pubDate", "") for i in items}) <= 2
    for item in items:
        company = _clean(item.get("title"), 200)
        company = re.sub(r"\s*-\s*Ex-Date.*$", "", company)
        title = _clean(item.get("description"), 700)
        published = item.get("pubDate", "")
        out.append({"id": _id(category, company, title, "" if restamped else published),
                    "symbol": match_company(company, stocks),
                    "company": company, "category": category, "title": title, "url": _web(item.get("link")),
                    "published": when(published)})
    return out


def filings() -> int:
    stocks = core.watch_symbols()
    added, errors = 0, []
    for category, name in NSE_FEEDS.items():
        try:
            parsed = parse_filings(fetch(f"https://nsearchives.nseindia.com/content/RSS/{name}.xml"), category, stocks)
        except (OSError, http.client.HTTPException, ET.ParseError) as error:
            errors.append(f"{name}: {error}")
            continue
        for f in parsed:
            added += core.run(
                "INSERT OR IGNORE INTO filings (id, symbol, company, category, title, url, published, fetched) "
                "VALUES (?,?,?,?,?,?,?,?)", f["id"], f["symbol"], f["company"], f["category"], f["title"], f["url"],
                f["published"], time.time()).rowcount
    if errors and len(errors) == len(NSE_FEEDS):
        raise OSError("; ".join(errors)[:300])
    return added


MAX_AGE = 7 * 86400


def _recent(published: float) -> bool:
    return published > time.time() - MAX_AGE


def news() -> int:
    stocks = core.watch_symbols()
    added, errors = 0, []
    for source, url in NEWS_FEEDS.items():
        try:
            items = rss_items(fetch(url))
        except (OSError, http.client.HTTPException, ET.ParseError) as error:
            errors.append(f"{source}: {error}")
            continue
        for item in items:
            title = _clean(item.get("title"), 300)
            if not title:
                continue
            text = title + " " + re.sub(r"<[^>]+>", " ", item.get("description", ""))[:600]
            if not _recent(when(item.get("pubDate", ""))):
                continue
            added += core.run(
                "INSERT OR IGNORE INTO news (id, title, url, source, symbols, gold, published, fetched) "
                "VALUES (?,?,?,?,?,?,?,?)", _id(_norm(title)), title, _web(item.get("link")), source,
                ",".join(match_text(text, stocks)), int(bool(GOLD_WORDS.search(title))),
                min(when(item.get("pubDate", "")), time.time()), time.time()).rowcount
    if errors and len(errors) == len(NEWS_FEEDS):
        raise OSError("; ".join(errors)[:300])
    return added


def calendar() -> int:
    data = json.loads(fetch("https://nfs.faireconomy.media/ff_calendar_thisweek.json"))
    added = 0
    for event in data:
        if event.get("impact") not in ("High", "Medium"):
            continue
        try:
            at = datetime.fromisoformat(event["date"]).timestamp()
        except (KeyError, ValueError):
            continue
        core.run("INSERT OR REPLACE INTO events (id, at, country, title, impact, forecast, previous) "
                 "VALUES (?,?,?,?,?,?,?)", _id(event["date"], event.get("country"), event.get("title")), at,
                 event.get("country", ""), _clean(event.get("title"), 200), event["impact"],
                 _clean(event.get("forecast"), 40), _clean(event.get("previous"), 40))
        added += 1
    return added


@functools.lru_cache(maxsize=1)
def _aliases() -> dict[str, list[str]]:
    """A market that is also a sector index (BANKNIFTY and Nifty Bank share ^NSEBANK) is saved under both names."""
    config = core.config()
    markets = {m["yahoo"]: m["symbol"] for m in config["markets"] if m.get("yahoo")}
    out: dict[str, list[str]] = {}
    for name, yahoo in config.get("sector_live", {}).items():
        if yahoo in markets:
            out.setdefault(markets[yahoo], []).append(name)
    return out


def save_quote(symbol: str, price: float, change_pct: float | None, asof: float, source: str) -> None:
    for name in [symbol, *_aliases().get(symbol, [])]:
        _save_one(name, price, change_pct, asof, source)


def _save_one(symbol: str, price: float, change_pct: float | None, asof: float, source: str) -> None:
    core.run(
        "INSERT INTO quotes (symbol, price, change_pct, asof, source) VALUES (?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE "
        "SET price=excluded.price, change_pct=COALESCE(excluded.change_pct, quotes.change_pct), asof=excluded.asof, "
        "source=excluded.source WHERE excluded.asof >= quotes.asof", symbol, price, change_pct, asof, source)


def yahoo_map() -> dict[str, str]:
    entries = core.watch_symbols() + core.config()["markets"]
    found = {e["yahoo"]: e["symbol"] for e in entries if e.get("yahoo")}
    for name, yahoo in core.config().get("sector_live", {}).items():  # live sector indices
        found.setdefault(yahoo, name)
    return found


def prices() -> int:
    """Request-based prices for every symbol: the backup for the live stream and the source of the day change."""
    import yfinance as yf
    mapping = yahoo_map()
    data = yf.download(list(mapping), period="5d", interval="1m", group_by="ticker", progress=False, threads=True,
                       auto_adjust=False)
    count = 0
    for yahoo, symbol in mapping.items():
        try:
            closes = data[yahoo]["Close"].dropna()
            last_time = closes.index[-1]
        except (KeyError, IndexError):
            continue
        price = float(closes.iloc[-1])
        earlier = closes[closes.index.tz_convert(core.IST).date < last_time.tz_convert(core.IST).date()]
        previous = core.one("SELECT date, close FROM daily WHERE symbol = ? AND date < ? ORDER BY date DESC LIMIT 1",
                            symbol, core.now_ist(last_time.timestamp()).strftime("%Y-%m-%d"))
        base = previous["close"] if previous else None
        if len(earlier) and (not previous or earlier.index[-1].tz_convert(core.IST).strftime("%Y-%m-%d")
                             > previous["date"]):
            base = float(earlier.iloc[-1])  # the stored history has a gap, so use the later session
        change = round((price / base - 1) * 100, 2) if base else None
        save_quote(symbol, price, change, min(last_time.timestamp() + 60, time.time()), "Yahoo")
        count += 1
    if not count:
        raise OSError("Yahoo returned no prices")
    try:
        store_bars(data, mapping)
    except Exception as error:  # the scanner's bars must never break the price feed
        core.log(f"store_bars failed: {type(error).__name__}: {error}")
    return count


def store_bars(data, mapping: dict[str, str]) -> int:
    """Every 1m bar of the watchlist (not the markets) into `bars`. INSERT OR REPLACE so the forming bar updates."""
    watch = {s["symbol"] for s in core.watch_symbols()}
    rows = []
    for yahoo, symbol in mapping.items():
        if symbol not in watch:
            continue
        try:
            frame = data[yahoo].dropna(subset=["Close"])
        except KeyError:
            continue
        for stamp, row in frame.iterrows():
            volume = float(row["Volume"]) if row["Volume"] == row["Volume"] else 0.0
            rows.append((symbol, "1m", stamp.timestamp(), float(row["Open"]), float(row["High"]), float(row["Low"]),
                         float(row["Close"]), volume))
    if rows:
        db = core.db()
        db.execute("BEGIN")
        try:
            db.executemany("INSERT OR REPLACE INTO bars (symbol, tf, ts, open, high, low, close, volume) "
                           "VALUES (?,?,?,?,?,?,?,?)", rows)
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    return len(rows)


def metals() -> int:
    count = 0
    for symbol, code in (("GOLD", "XAU"), ("SILVER", "XAG")):
        data = json.loads(fetch(f"https://api.gold-api.com/price/{code}"))
        price = float(data["price"])
        day = core.today()
        previous = core.one("SELECT close FROM daily WHERE symbol = ? AND date < ? ORDER BY date DESC LIMIT 1",
                            symbol, day)
        change = round((price / previous["close"] - 1) * 100, 2) if previous else None
        save_quote(symbol, price, change, time.time(), "gold-api.com")
        core.run("INSERT INTO daily (symbol, date, open, high, low, close) VALUES (?,?,?,?,?,?) "
                 "ON CONFLICT(symbol, date) DO UPDATE SET close=excluded.close, high=MAX(high, excluded.high), "
                 "low=MIN(low, excluded.low)", symbol, day, price, price, price, price)
        count += 1
    return count


def parse_bhavcopy(raw: str) -> list[tuple]:
    def number(value):
        try:
            return float(value)
        except ValueError:
            return None
    out = []
    reader = csv.reader(io.StringIO(raw))
    header = [h.strip() for h in next(reader)]
    for line in reader:
        row = dict(zip(header, (c.strip() for c in line)))
        if row.get("SERIES") not in ("EQ", "BE", "IV", "SM", "ST"):
            continue
        day = datetime.strptime(row["DATE1"], "%d-%b-%Y").strftime("%Y-%m-%d")
        out.append((row["SYMBOL"], day, number(row["OPEN_PRICE"]), number(row["HIGH_PRICE"]), number(row["LOW_PRICE"]),
                    number(row["CLOSE_PRICE"]), number(row["TTL_TRD_QNTY"]), number(row["PREV_CLOSE"]),
                    number(row["DELIV_PER"])))
    return out


def bhavcopy(days: int = 40) -> int:
    """NSE's end-of-day file for every stock. Fills in any of the last `days` days not loaded yet."""
    done = set(core.kv_get("bhav_days", []))
    missing_ok = set(core.kv_get("bhav_missing", []))
    aliases = {s["nse"]: s["symbol"] for s in core.watch_symbols() if s["nse"]}
    added = 0
    now = core.now_ist()
    for back in range(days, -1, -1):
        day = now - timedelta(days=back)
        key = day.strftime("%Y-%m-%d")
        if day.weekday() >= 5 or key in done or key in missing_ok or (back == 0 and now.hour < 18):
            continue
        url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{day.strftime('%d%m%Y')}.csv"
        try:
            parsed = parse_bhavcopy(fetch(url).decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            if error.code == 404 and back > 3:
                missing_ok.add(key)
            continue
        reserved = {m["symbol"] for m in core.config()["markets"]}  # NSE lists funds called GOLD, SILVER, etc.
        parsed = [r for r in parsed if r[0] not in reserved]
        db = core.db()
        db.execute("BEGIN")
        db.executemany("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close, volume, prev_close, "
                       "delivery_pct) VALUES (?,?,?,?,?,?,?,?,?)",
                       [(aliases.get(r[0], r[0]), *r[1:]) for r in parsed])
        db.execute("COMMIT")
        added += len(parsed)
        done.add(key)
        time.sleep(0.5)
    core.kv_set("bhav_days", sorted(done)[-400:])
    core.kv_set("bhav_missing", sorted(missing_ok)[-100:])
    return added


def history() -> int:
    """Daily closes from Yahoo for symbols the NSE file does not cover (indices, FX, BSE-only prices)."""
    import yfinance as yf
    entries = [e for e in core.config()["markets"] if e.get("yahoo")]
    entries += [s for s in core.watch_symbols() if s.get("yahoo", "").endswith(".BO")]
    entries += core.commodities()
    mapping = {e["yahoo"]: e["symbol"] for e in entries}
    data = yf.download(list(mapping), period="6mo", interval="1d", group_by="ticker", progress=False,
                       auto_adjust=False)
    count = 0
    for yahoo, symbol in mapping.items():
        try:
            frame = data[yahoo].dropna(subset=["Close"])
        except KeyError:
            continue
        for stamp, row in frame.iterrows():
            day = stamp.strftime("%Y-%m-%d")
            if day >= core.today():
                continue
            core.run("INSERT OR REPLACE INTO daily (symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                     symbol, day, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                     float(row["Volume"]) if row["Volume"] == row["Volume"] else None)
            count += 1
    return count


def _flt(value) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def parse_index_file(raw: str) -> list[tuple]:
    """NSE's ind_close_all file: one row per index. The date is read from each row (a holiday serves the previous
    session's file again)."""
    out = []
    for row in csv.DictReader(io.StringIO(raw)):
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        try:
            day = datetime.strptime(row["Index Date"], "%d-%m-%Y").strftime("%Y-%m-%d")
        except (KeyError, ValueError):
            continue
        close = _flt(row.get("Closing Index Value", ""))
        if not row.get("Index Name") or close is None:
            continue
        out.append((row["Index Name"], day, _flt(row.get("Open Index Value", "")), _flt(row.get("High Index Value", "")),
                    _flt(row.get("Low Index Value", "")), close, _flt(row.get("Change(%)", "")),
                    _flt(row.get("Volume", "")), _flt(row.get("Turnover (Rs. Cr.)", "")), _flt(row.get("P/E", ""))))
    return out


def index_files(days: int = 100) -> int:
    """NSE index closing files for the last `days` days (about 70 sessions): the sector page reads their history."""
    done = set(core.kv_get("index_days", []))
    missing_ok = set(core.kv_get("index_missing", []))
    added, now = 0, core.now_ist()
    for back in range(days, -1, -1):
        day = now - timedelta(days=back)
        key = day.strftime("%Y-%m-%d")
        if day.weekday() >= 5 or key in done or key in missing_ok or (back == 0 and now.hour < 18):
            continue
        try:
            parsed = parse_index_file(fetch(f"https://nsearchives.nseindia.com/content/indices/ind_close_all_"
                                            f"{day.strftime('%d%m%Y')}.csv").decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            if error.code == 404 and back > 3:
                missing_ok.add(key)
            continue
        db = core.db()
        db.execute("BEGIN")
        db.executemany("INSERT OR REPLACE INTO index_daily (name, date, open, high, low, close, change_pct, volume, "
                       "turnover_cr, pe) VALUES (?,?,?,?,?,?,?,?,?,?)", parsed)
        db.execute("COMMIT")
        added += len(parsed)
        done.add(key)
        time.sleep(0.5)
    core.kv_set("index_days", sorted(done)[-400:])
    core.kv_set("index_missing", sorted(missing_ok)[-100:])
    return added


def parse_universe(total_market: str, equity: str = "", etfs: str = "") -> list[tuple]:
    """(symbol, name, industry, series, tm) for the 751 Nifty Total Market companies (tm=1, with an industry) plus every
    other NSE equity share (tm=0). ETFs are left out."""
    out: dict[str, tuple] = {}
    for row in csv.DictReader(io.StringIO(total_market)):
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        if row.get("Symbol"):
            out[row["Symbol"]] = (row["Symbol"], row.get("Company Name", ""), row.get("Industry", ""),
                                  row.get("Series", ""), 1)
    skip = {(r.get("Symbol") or "").strip() for r in csv.DictReader(io.StringIO(etfs))} if etfs else set()
    for row in csv.DictReader(io.StringIO(equity)) if equity else []:
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        symbol = row.get("SYMBOL", "")
        if symbol and symbol not in out and symbol not in skip and row.get("SERIES") in ("EQ", "BE", "BZ"):
            out[symbol] = (symbol, row.get("NAME OF COMPANY", ""), "", row["SERIES"], 0)
    return list(out.values())


def universe() -> int:
    """The Nifty Total Market list (companies and their industry) and the full NSE equity list. Weekly would do."""
    base = "https://nsearchives.nseindia.com/content/"
    total = fetch(base + "indices/ind_niftytotalmarket_list.csv").decode("utf-8", "replace")
    extra = {}
    for key, path in (("equity", "equities/EQUITY_L.csv"), ("etfs", "equities/eq_etfseclist.csv")):
        try:
            extra[key] = fetch(base + path).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException) as error:  # the 751 are enough on their own
            core.log(f"universe {key}: {error}")
    rows = parse_universe(total, extra.get("equity", ""), extra.get("etfs", ""))
    if sum(r[4] for r in rows) < 500:
        raise OSError("the Nifty Total Market list looks incomplete")
    db = core.db()
    db.execute("BEGIN")
    db.execute("DELETE FROM universe")
    db.executemany("INSERT INTO universe (symbol, name, industry, series, tm, updated) VALUES (?,?,?,?,?,?)",
                   [(*r, time.time()) for r in rows])
    db.execute("COMMIT")
    return len(rows)


def store_history(data, mapping: dict[str, str], today: str) -> int:
    """Yahoo daily bars into `daily` with INSERT OR IGNORE, so bhavcopy rows (which carry delivery %) always win."""
    count = 0
    for yahoo, symbol in mapping.items():
        try:
            frame = data[yahoo].dropna(subset=["Close"])
        except KeyError:
            continue
        for stamp, row in frame.iterrows():
            day = stamp.strftime("%Y-%m-%d")
            if day >= today:
                continue
            count += core.run(
                "INSERT OR IGNORE INTO daily (symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                symbol, day, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                float(row["Volume"]) if row["Volume"] == row["Volume"] else None).rowcount
    return count


def history_backfill(stocks: list[dict] | None = None) -> int:
    """Two years of Yahoo daily bars for the watchlist: the 200-day average and 52-week levels need them."""
    import yfinance as yf
    mapping = {s["yahoo"]: s["symbol"] for s in stocks or core.watch_symbols() + core.commodities() if s.get("yahoo")}
    if not mapping:
        return 0
    data = yf.download(list(mapping), period="2y", interval="1d", group_by="ticker", progress=False,
                       auto_adjust=False)
    return store_history(data, mapping, core.today())


def bhav_deep() -> int:
    """One-off: about 260 NSE price files (about 100 MB, 3 minutes) for the market-wide scan. CLI only."""
    added = bhavcopy(days=260)
    core.kv_set("bhav_deep", core.today())
    return added


JUNK = re.compile(r"share price (today|live)|stock price live|latest stock news|^what is ", re.I)


def _article(title: str, url: str, source: str, published: float) -> dict:
    return {"id": _id(_norm(title)), "title": title, "url": _web(url), "source": source,
            "published": min(published, time.time())}


def _names(stock: dict) -> list[str]:
    return [m for m in dict.fromkeys([stock["name"], *stock.get("match", [])]) if m and "(" not in m]


def _google_news(stock: dict) -> list[dict]:
    query = " OR ".join(f'"{n}"' for n in _names(stock)) + " when:3d"
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    out = []
    for item in rss_items(fetch(url)):
        publisher = _clean(item.get("source"), 60) or "Google News"
        title = _clean(item.get("title"), 300).removesuffix(f" - {publisher}")
        if title and not JUNK.search(title) and match_text(title, [stock]):
            out.append(_article(title, item.get("link"), publisher, when(item.get("pubDate", ""))))
    return out


def _bing_news(stock: dict) -> list[dict]:
    query = " OR ".join(f'"{n}"' for n in _names(stock))
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode(
        {"q": query, "format": "rss", "qft": 'sortbydate="1"', "setlang": "en-IN", "cc": "IN"})
    out = []
    for item in rss_items(fetch(url)):
        link = item.get("link") or ""
        real = urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("url", [link])[0]
        publisher = _clean(item.get("source"), 60) or re.sub(r"^https?://(www\.)?([^/]+).*$", r"\2", real)
        title = _clean(item.get("title"), 300)
        if title and not JUNK.search(title) and match_text(title, [stock]):
            out.append(_article(title, real, publisher, when(item.get("pubDate", ""))))
    return out


def _yahoo_news(stock: dict) -> list[dict]:
    import yfinance as yf
    if not stock.get("yahoo"):
        return []
    out = []
    for entry in yf.Ticker(stock["yahoo"]).news or []:
        content = entry.get("content") or entry
        title = _clean(content.get("title"), 300)
        link = ((content.get("canonicalUrl") or content.get("clickThroughUrl") or {}).get("url")
                or content.get("link"))
        stamp = content.get("pubDate") or content.get("providerPublishTime")
        try:
            published = float(stamp) if isinstance(stamp, (int, float)) else datetime.fromisoformat(
                str(stamp).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            continue
        publisher = _clean((content.get("provider") or {}).get("displayName") or content.get("publisher"), 60)
        if title and link:
            out.append(_article(title, link, publisher or "Yahoo Finance", published))
    return out


def news_for(stock: dict) -> list[dict]:
    """Every fresh headline about this company from three free sources, newest first. A source that fails is skipped;
    only when all three fail is it an error."""
    found, failed = {}, 0
    for name, source in (("google", _google_news), ("bing", _bing_news), ("yahoo", _yahoo_news)):
        time.sleep(0.5)  # three searches per company: be gentle, Google answers 429 to bursts
        try:
            for article in source(stock):
                if _recent(article["published"]):
                    found.setdefault(article["id"], article)
        except Exception as error:
            failed += 1
            core.log(f"news {stock['symbol']} {name}: {type(error).__name__}: {error}")
    if failed == 3:
        raise OSError("no news source answered")
    return sorted(found.values(), key=lambda n: -n["published"])


def store_news(items: list[dict], symbol: str) -> int:
    return sum(core.run(
        "INSERT OR IGNORE INTO news (id, title, url, source, symbols, gold, published, fetched) "
        "VALUES (?,?,?,?,?,0,?,?)", n["id"], n["title"], n["url"], n["source"], symbol, n["published"],
        time.time()).rowcount for n in items)


def stock_news() -> int:
    """A Google News search per company."""
    added, errors, stocks = 0, [], core.watch_symbols()
    for stock in stocks:
        try:
            added += store_news(news_for(stock), stock["symbol"])
        except (OSError, http.client.HTTPException, ET.ParseError) as error:
            errors.append(f"{stock['symbol']}: {error}")
        time.sleep(1.5)
    if errors and len(errors) >= len(stocks) // 2:
        raise OSError("; ".join(errors)[:300])
    return added


HEADLINE_SEARCHES = ["Sensex Nifty", "RBI", "Fed rate decision", "crude oil Brent", "gold price", "SEBI", "silver price",
                     "natural gas price", "copper price", "platinum price", "WTI crude",
                     "India stocks crash OR surge OR plunge OR rally"]


def market_headlines() -> int:
    """Google News gathers many publishers within minutes: the quickest free way to see big stories break."""
    added, errors, stocks = 0, 0, core.watch_symbols()
    for query in HEADLINE_SEARCHES:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query + " when:2h", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        try:
            items = rss_items(fetch(url))
        except (OSError, http.client.HTTPException, ET.ParseError):
            errors += 1
            continue
        for item in items:
            publisher = _clean(item.get("source"), 60) or "Google News"
            title = _clean(item.get("title"), 300).removesuffix(f" - {publisher}")
            if title and not JUNK.search(title) and _recent(when(item.get("pubDate", ""))):
                added += core.run(
                    "INSERT OR IGNORE INTO news (id, title, url, source, symbols, gold, published, fetched) "
                    "VALUES (?,?,?,?,?,0,?,?)", _id(_norm(title)), title, _web(item.get("link")), publisher,
                    ",".join(match_text(title, stocks)), min(when(item.get("pubDate", "")), time.time()),
                    time.time()).rowcount
        time.sleep(1)
    if errors == len(HEADLINE_SEARCHES):
        raise OSError("Google News unreachable")
    return added


def company_refresh() -> int:
    from . import company  # imported here: company imports this module
    return company.refresh_all()


def parse_deals(raw: str, category: str, stocks: list[dict]) -> list[dict]:
    wanted = {s["nse"]: s["symbol"] for s in stocks if s["nse"]}
    out = []
    for row in csv.DictReader(io.StringIO(raw)):
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        symbol = wanted.get(row.get("Symbol", ""))
        if not symbol:
            continue
        try:
            day = datetime.strptime(row["Date"], "%d-%b-%Y").replace(hour=18, tzinfo=core.IST)
        except (KeyError, ValueError):
            continue
        price = row.get("Trade Price / Wght. Avg. Price", "")
        title = f"{row.get('Buy/Sell')} {row.get('Quantity Traded')} shares at {price} by {row.get('Client Name')}"
        out.append({"id": _id(category, row["Date"], symbol, title), "symbol": symbol,
                    "company": row.get("Security Name", ""), "category": category, "title": title,
                    "url": "https://www.nseindia.com/report-detail/display-bulk-and-block-deals",
                    "published": min(day.timestamp(), time.time())})
    return out


def deals() -> int:
    stocks = core.watch_symbols()
    added = 0
    for name in ("bulk", "block"):
        raw = fetch(f"https://nsearchives.nseindia.com/content/equities/{name}.csv").decode("utf-8", "replace")
        for f in parse_deals(raw, f"{name} deal", stocks):
            added += core.run(
                "INSERT OR IGNORE INTO filings (id, symbol, company, category, title, url, published, fetched) "
                "VALUES (?,?,?,?,?,?,?,?)", f["id"], f["symbol"], f["company"], f["category"], f["title"], f["url"],
                f["published"], time.time()).rowcount
    return added


def outcomes_job() -> int:
    from . import outcomes  # imported here: these modules import the scanner, which imports this one
    return outcomes.score()


def proof_job() -> int:
    """Once a day, after the evening price files: re-test every rule and judge it. Takes minutes, so it runs in its own thread."""
    from . import proof
    now = core.now_ist()
    last = core.kv_get("proof_summary", {}).get("ran", 0)
    if now.hour < 19 or core.now_ist(last).strftime("%Y-%m-%d") == now.strftime("%Y-%m-%d"):
        return 0
    return proof.run()["rules_tested"]


def scores_job() -> int:
    """Stock scores for the whole market, once per new full price day (they use the whole market's closes)."""
    from . import scores
    latest = core.one("SELECT MAX(date) AS d FROM daily WHERE date IN (SELECT date FROM daily GROUP BY date HAVING COUNT(*) > 1000)")
    if not latest or not latest["d"] or core.kv_get("scores_day") == latest["d"]:
        return 0
    stored = scores.compute()
    core.kv_set("scores_buckets", scores.buckets(21))
    core.kv_set("scores_day", latest["d"])
    return stored


def selfcheck() -> int:
    from . import selfcheck as check  # imported here: it imports engine, which imports this module
    return check.run()


COLLECTORS = {"stock_news": (stock_news, 180), "company_refresh": (company_refresh, 6 * 3600), "market_headlines": (market_headlines, 300), "deals": (deals, 1800), "prices": (prices, 60), "metals": (metals, 15), "filings": (filings, 60), "news": (news, 60),
              "calendar": (calendar, 3 * 3600), "bhavcopy": (bhavcopy, 1800), "history": (history, 6 * 3600),
              "history_backfill": (history_backfill, 24 * 3600), "index_files": (index_files, 1800),
              "universe": (universe, 24 * 3600), "selfcheck": (selfcheck, 6 * 3600),
              "outcomes": (outcomes_job, 3600), "proof": (proof_job, 3600), "scores": (scores_job, 3600)}


def collect(name: str) -> int | None:
    function = COLLECTORS[name][0]
    started = time.time()
    try:
        count = function()
    except Exception as error:  # one broken source must never stop the others
        core.log(f"feed {name} failed: {type(error).__name__}: {error}")
        core.run("INSERT INTO feeds (name, last_try, error) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET "
                 "last_try=excluded.last_try, error=excluded.error", name, started, f"{type(error).__name__}: {error}"[:300])
        return None
    core.run("INSERT OR REPLACE INTO feeds (name, last_ok, last_try, error, count) VALUES (?,?,?,NULL,?)",
             name, time.time(), started, count)
    return count
