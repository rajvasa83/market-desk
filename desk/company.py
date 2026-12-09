"""Everything the free sources give for one company, fetched when it is added or first opened."""
import math
import os
import re
import threading
import time

from . import core, sources

STALE = 24 * 3600
RETRY = 600
_busy: set[str] = set()
_lock = threading.Lock()


def resolve(symbol: str, name: str = "") -> tuple[str | None, str]:
    """(NSE symbol, '') for what was typed (a symbol or part of a company name), or (None, why not)."""
    typed = [t.strip()[:100] for t in (symbol, name) if t and t.strip()]
    if not typed:
        return None, "Type an NSE symbol or a company name."
    for text in typed:
        code = text.upper()
        if core.one("SELECT 1 FROM universe WHERE symbol=?", code) or \
                core.one("SELECT 1 FROM daily WHERE symbol=? LIMIT 1", code):
            return code, ""
    for text in typed:
        found = core.rows("SELECT symbol, name FROM universe WHERE instr(lower(name), lower(?)) > 0 "
                          "ORDER BY tm DESC, length(name) LIMIT 8", text)
        if len(found) == 1:
            return found[0]["symbol"], ""
        if found:
            return None, "Several companies match. Type the symbol of the one you want:\n" + "\n".join(
                f"{f['symbol']}  {f['name']}" for f in found)
    code = typed[0].upper()
    if not core.one("SELECT 1 FROM universe LIMIT 1") and re.fullmatch(r"[A-Z0-9&-]{2,20}", code):
        return code, ""  # the company list has not been downloaded yet
    return None, f"NSE has no share matching '{typed[0]}'."


def info(symbol: str) -> dict:
    """The watchlist entry for a symbol, or one built from the NSE company list."""
    for stock in core.watch_symbols():
        if stock["symbol"] == symbol:
            return {**stock, "watched": True}
    for item in core.commodities():
        if item["symbol"] == symbol:
            return {**item, "yahoo": "", "watched": False}
    row = core.one("SELECT name, industry FROM universe WHERE symbol=?", symbol)
    name = row["name"] if row else symbol
    return {"symbol": symbol, "nse": symbol, "name": name, "yahoo": symbol + ".NS" if row else "",
            "match": core.match_terms(name), "watched": False}


def details(symbol: str) -> dict | None:
    return core.kv_get("company:" + symbol)


def _num(value, scale: float = 1.0) -> float | None:
    try:
        number = float(value) * scale
    except (TypeError, ValueError):
        return None
    return round(number, 2) if math.isfinite(number) else None


def profile(yahoo: str) -> dict:
    import yfinance as yf
    ticker = yf.Ticker(yahoo)
    got = ticker.info or {}
    if not got.get("longName") and not got.get("marketCap"):
        raise OSError("Yahoo has no company data for this symbol")
    out = {"name": got.get("longName"), "sector": got.get("sector"), "industry": got.get("industry"),
           "summary": str(got.get("longBusinessSummary") or "")[:1800]}
    out["figures"] = [[label, _num(got.get(key), scale)] for label, key, scale in (
        ("Market value, Rs crore", "marketCap", 1e-7), ("P/E", "trailingPE", 1), ("Forward P/E", "forwardPE", 1),
        ("Price to book", "priceToBook", 1), ("Return on equity %", "returnOnEquity", 100),
        ("Debt to equity", "debtToEquity", 0.01), ("Dividend yield %", "dividendYield", 1),
        ("Operating margin %", "operatingMargins", 100), ("Net margin %", "profitMargins", 100),
        ("Sales growth %", "revenueGrowth", 100), ("Profit growth %", "earningsGrowth", 100),
        ("52-week high", "fiftyTwoWeekHigh", 1), ("52-week low", "fiftyTwoWeekLow", 1),
        ("Insiders hold %", "heldPercentInsiders", 100), ("Institutions hold %", "heldPercentInstitutions", 100),
        ("Analysts' average target", "targetMeanPrice", 1), ("Analysts covering", "numberOfAnalystOpinions", 1))]
    out["fund"] = {field: _num(got.get(key), scale) for field, key, scale in (
        ("roe", "returnOnEquity", 100), ("de", "debtToEquity", 0.01), ("pe", "trailingPE", 1),
        ("opm", "operatingMargins", 100), ("mcap_cr", "marketCap", 1e-7), ("peg", "trailingPegRatio", 1))}
    out["quarters"], out["dividends"] = [], []
    try:
        table = ticker.quarterly_income_stmt
        for column in list(table.columns)[:6]:
            def first(*names, scale=1e-7):
                return next((v for v in (_num(table.at[n, column], scale) for n in names if n in table.index)
                             if v is not None), None)
            row = {"quarter": str(column.date()), "sales": first("Total Revenue", "Operating Revenue"),
                   "ebitda": first("EBITDA", "Normalized EBITDA"), "profit": first("Net Income"),
                   "eps": first("Diluted EPS", "Basic EPS", scale=1)}
            if any(v is not None for k, v in row.items() if k != "quarter"):
                out["quarters"].append(row)
        out["dividends"] = [[str(day.date()), _num(amount)] for day, amount in ticker.dividends.tail(8).items()][::-1]
    except Exception as error:  # the profile is still worth having
        core.log(f"company {yahoo} statements: {type(error).__name__}: {error}")
    return out


def fetch(symbol: str) -> None:
    stock = info(symbol)
    record: dict = {"at": time.time(), "news": []}
    if stock["watched"]:  # filings and headlines already collected before the stock was added
        for row in core.rows("SELECT id, company FROM filings WHERE symbol=''"):
            if sources.match_text(row["company"], [stock]):
                core.run("UPDATE filings SET symbol=? WHERE id=?", symbol, row["id"])
    steps = [("news", lambda: sources.news_for(stock))]
    if stock["yahoo"]:
        steps += [("history", lambda: sources.history_backfill([stock])), ("profile", lambda: profile(stock["yahoo"]))]
    for what, step in steps:
        try:
            result = step()
            if what == "profile":
                record.update(result)
                if stock["watched"]:
                    from . import scanner
                    scanner.store_yahoo_fundamentals(symbol, result.get("fund") or {})
            elif what == "news" and stock["watched"]:
                sources.store_news(result, symbol)
            elif what == "news":
                record["news"] = result[:30]
        except Exception as error:
            core.log(f"company {symbol} {what}: {type(error).__name__}: {error}")
            if what == "profile":
                record["error"] = str(error)[:200]
    core.kv_set("company:" + symbol, record)


def refresh_all() -> int:
    """Once a day: bring every watched company's profile, figures and fundamentals up to date."""
    done = 0
    for stock in core.watch_symbols():
        have = details(stock["symbol"])
        if stock.get("yahoo") and not (have and time.time() - have["at"] < 20 * 3600):
            fetch(stock["symbol"])
            done += 1
            time.sleep(2)
    return done


def start(symbol: str, force: bool = False) -> bool:
    """Fetch in the background if the data is missing or old. True while a fetch is running."""
    if os.environ.get("MARKET_DESK_OFFLINE"):  # tests
        return False
    with _lock:
        if symbol in _busy:
            return True
        have = details(symbol)
        if not force and have and time.time() - have["at"] < (RETRY if have.get("error") else STALE):
            return False
        _busy.add(symbol)

    def run():
        try:
            fetch(symbol)
        finally:
            with _lock:
                _busy.discard(symbol)

    threading.Thread(target=run, daemon=True).start()
    return True
