"""Everything that needs no AI: alerts, notifications, prediction scoring, gem screening, health."""
import os
from collections import deque
import re
import subprocess
import time
import urllib.request
from datetime import date

from . import core

NO_WINDOW = 0x08000000


def notify(title: str, message: str) -> None:
    cfg = core.config()
    if cfg.get("notify_windows") and os.name == "nt":
        script = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $n = New-Object Windows.Forms.NotifyIcon; "
                  "$n.Icon = [Drawing.SystemIcons]::Information; $n.Visible = $true; "
                  "$n.ShowBalloonTip(8000, $env:DESK_TITLE, $env:DESK_TEXT, 'Info'); Start-Sleep 9; $n.Dispose()")
        try:  # text goes through the environment so it is never read as PowerShell code
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
                             env=dict(os.environ, DESK_TITLE=title[:60], DESK_TEXT=message[:220]),
                             creationflags=NO_WINDOW)
        except OSError as error:
            core.log(f"notification failed: {error}")
    saved = core.DATA / "ntfy_topic.txt"  # kept out of git: whoever knows the topic can read the alerts
    topic = saved.read_text(encoding="utf-8").strip() if saved.exists() else cfg.get("ntfy_topic")
    if topic:
        try:
            request = urllib.request.Request(f"https://ntfy.sh/{topic}", data=f"{title}: {message}"[:500].encode())
            urllib.request.urlopen(request, timeout=10).close()
        except OSError as error:
            core.log(f"ntfy failed: {error}")


def alert(key: str, symbol: str, kind: str, message: str, push: bool = True, published: float | None = None) -> bool:
    """`published` is when the news or filing behind the alert came out; lists show it instead of the time we saw it."""
    added = core.run("INSERT OR IGNORE INTO alerts (ts, symbol, kind, message, key, published) VALUES (?,?,?,?,?,?)",
                     time.time(), symbol, kind, message, key, published).rowcount
    recent = core.one("SELECT COUNT(*) AS n FROM alerts WHERE ts > ?", time.time() - 600)["n"]
    if added and push and recent <= 8:  # never bury the screen; the rest are still listed on the dashboard
        notify(f"Market Desk: {kind}", message)
    return bool(added)


def crossed(base: float, price: float, level: float) -> bool:
    """True once the price has reached `level` coming from the side it was on when the plan was made."""
    if base == level:
        return price == level
    return price <= level if base > level else price >= level


def check_prices() -> int:
    """Trade-plan levels for active plans, and big moves on watched stocks."""
    quotes = {q["symbol"]: q for q in core.rows("SELECT * FROM quotes WHERE asof > ?", time.time() - 3600)}
    fired = 0
    for plan in core.rows("SELECT * FROM plans WHERE status = 'active'"):
        quote = quotes.get(plan["symbol"])
        if not quote or not plan["base"]:
            continue
        for name in ("entry", "stop", "target"):
            level = plan[name]
            if level and crossed(plan["base"], quote["price"], level):
                fired += alert(f"plan:{plan['id']}:{name}", plan["symbol"], f"{name} reached",
                               f"{plan['symbol']} {name} {level:g} reached (now {quote['price']:g})")
    limit = core.config().get("big_move_percent", 5)
    for stock in core.watch_symbols():
        quote = quotes.get(stock["symbol"])
        if quote and quote["change_pct"] is not None and abs(quote["change_pct"]) >= limit \
                and core.now_ist(quote["asof"]).strftime("%Y-%m-%d") == core.today():
            fired += alert(f"move:{stock['symbol']}:{core.today()}", stock["symbol"], "big move",
                           f"{stock['name']} {quote['change_pct']:+.1f}% at {quote['price']:g}")
    return fired


def check_filings() -> int:
    fired = 0
    fresh = core.rows("SELECT * FROM filings WHERE symbol != '' AND published > ?", time.time() - 6 * 3600)
    for filing in fresh:
        fired += alert(f"filing:{filing['id']}", filing["symbol"], "new filing",
                       f"{filing['company']}: {filing['title'][:160]}", published=filing["published"])
    return fired


STOCK_NEWS = re.compile(
    r"result|profit|loss|order|contract|acqui|stake|merger|demerger|dividend|bonus|split|buyback|qip|fund ?rais|raises|"
    r"rating|upgrade|downgrade|resign|raid|probe|sebi|fraud|default|pledge|block deal|bulk deal|ipo|drhp|plunge|surge|"
    r"soar|crash|jump|fall|circuit|penalty|\bban|approval|capex|distribution", re.I)
MAJOR_NEWS = re.compile(
    r"\b(rbi|repo rate|monetary policy|fomc|fed (raises|cuts|hikes|holds)|rate (hike|cut)|war|missile|air ?strikes?|"
    r"ceasefire|sanctions|tariffs?|(sensex|nifty) (crash|plunge|tank)\w*|circuit breaker|"
    r"trading halt|sebi bans?|gdp|cpi|inflation|union budget|bank (collapse|failure)|default)\b", re.I)
ROUTINE_NEWS = re.compile(r"(prices?|rates?) today|today.{0,3}s (price|rate)|live updates|what to expect|"
                          r"stocks? to (buy|watch)|preview", re.I)
MARKET_MOVES = {"NIFTY": 1.5, "BANKNIFTY": 2, "GOLD": 2, "SILVER": 3, "USDINR": 0.8, "BRENT": 4}
COMMON = {"with", "from", "that", "this", "after", "over", "says", "will", "amid", "into", "more", "than", "india",
          "indian", "market", "markets", "stock", "stocks", "share", "shares", "news", "today"}


def words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{4,}", title.lower()) if w not in COMMON}


def similar(a: str, b: str, ignore: set[str] = frozenset()) -> bool:
    return len((words(a) & words(b)) - ignore) >= 3


def publisher(item: dict) -> str:
    host = re.sub(r"^https?://(www\.)?([^/]+).*$", r"\2", item["url"] or "")
    return item["source"] if not host or host.endswith("news.google.com") else host


def check_news() -> int:
    """Alerts for important headlines on watched stocks, and for big stories that two publishers both carry."""
    fired = 0
    fresh = core.rows("SELECT * FROM news WHERE published > ? ORDER BY published DESC LIMIT 600",
                      time.time() - 6 * 3600)
    sent = [a["message"] for a in core.rows("SELECT message FROM alerts WHERE kind IN ('stock news','major news') "
                                            "AND ts > ?", time.time() - 24 * 3600)]
    majors = core.one("SELECT COUNT(*) AS n FROM alerts WHERE kind = 'major news' AND key LIKE ?",
                      f"major:{core.today()}:%")["n"]
    names = {s["symbol"]: words(" ".join([s["symbol"], s["name"], *s.get("match", [])])) for s in core.watch_symbols()}
    for item in fresh:
        title = item["title"]
        # a company's own name must not make two different stories about it look alike
        own = names.get(item["symbols"].split(",")[0], set())
        if any(similar(title, old, own) for old in sent):
            continue
        if item["symbols"] and STOCK_NEWS.search(title):
            symbol = item["symbols"].split(",")[0]
            ok = alert(f"news:{item['id']}", symbol, "stock news", f"{symbol}: {title}"[:250],
                       published=item["published"])
        elif majors < 6 and MAJOR_NEWS.search(title) and not ROUTINE_NEWS.search(title) and any(
                publisher(other) != publisher(item) and similar(title, other["title"]) for other in fresh):
            ok = alert(f"major:{core.today()}:{item['id']}", "", "major news", title[:250], published=item["published"])
            majors += ok
        else:
            continue
        if ok:
            fired += 1
            sent.append(title)
    return fired


TICKS: dict[str, deque] = {}   # symbol -> recent (time, price), from the live feed
LAST: dict[str, tuple] = {}    # symbol -> (price, change % on the day, time)


def record_tick(symbol: str, price: float, change_pct: float | None, at: float) -> None:
    TICKS.setdefault(symbol, deque(maxlen=400)).append((at, price))
    LAST[symbol] = (price, change_pct, at)


SPOT = {"GOLD", "SILVER"}  # live to the second (gold-api.com); the other commodities are Yahoo futures, ~10 min late


def check_commodities(now: float | None = None) -> int:
    """A commodity that moved more than its limit (config commodity_sudden_percent) in 5 minutes (spot) or 15 (futures)."""
    now = now or time.time()
    fired = 0
    for symbol, limit in core.config().get("commodity_sudden_percent", {}).items():
        quote = core.one("SELECT price, asof FROM quotes WHERE symbol=?", symbol)
        if not quote or now - quote["asof"] > 3600:
            continue
        ticks = TICKS.setdefault(symbol, deque(maxlen=400))
        if not ticks or quote["asof"] > ticks[-1][0]:
            ticks.append((quote["asof"], quote["price"]))
        window = 300 if symbol in SPOT else 900
        old = next(((t, p) for t, p in list(ticks) if quote["asof"] - t <= window), None)
        if not old or not old[1] or quote["asof"] - old[0] < 60:
            continue
        move = (quote["price"] / old[1] - 1) * 100
        if abs(move) >= limit:
            late = "" if symbol in SPOT else " (Yahoo futures, about 10 minutes late)"
            fired += alert(f"commodity:{symbol}:{'up' if move > 0 else 'down'}:{int(now // 1800)}", symbol, "sudden move",
                           f"{symbol} {move:+.2f}% in {max(1, round((quote['asof'] - old[0]) / 60))} min, now "
                           f"{quote['price']:g}{late}")
    return fired


def check_sudden(now: float | None = None) -> int:
    """A watched stock that moved 2% (config) in five minutes, or any other stock 4%, or 10% on the day."""
    now = now or time.time()
    config = core.config()
    mine = {s["symbol"] for s in core.watch_symbols()}
    names = {}
    fired = 0
    flood = core.one("SELECT COUNT(*) AS n FROM alerts WHERE symbol = '' AND kind = 'sudden move' AND ts > ?",
                     now - 3600)["n"]
    commodity = set(config.get("commodity_sudden_percent", {}))
    for symbol, ticks in list(TICKS.items()):
        if not ticks or now - ticks[-1][0] > 120 or symbol in commodity:
            continue
        at, price = ticks[-1]
        mine_now = symbol in mine
        if not mine_now and (price < 20 or flood >= 8):
            continue
        old = next(((t, p) for t, p in list(ticks) if now - t <= 300), None)
        reasons = []
        if old and old[1] and at - old[0] >= 60:
            move = (price / old[1] - 1) * 100
            if abs(move) >= (config.get("sudden_move_percent", 2) if mine_now else config.get("market_sudden_percent", 4)):
                reasons.append((f"sudden:{symbol}:{'up' if move > 0 else 'down'}:{int(now // 1800)}",
                                f"{move:+.1f}% in {max(1, round((at - old[0]) / 60))} min"))
        day = LAST.get(symbol, (0, None, 0))[1]
        if not mine_now and day is not None and abs(day) >= config.get("market_day_percent", 10):
            reasons.append((f"liveday:{symbol}:{core.today()}", f"{day:+.1f}% on the day"))
        for key, text in reasons:
            if not names:
                names = {r["symbol"]: r["name"] for r in core.rows("SELECT symbol, name FROM universe")}
            label = symbol if mine_now else f"{symbol} ({names.get(symbol, '')})"
            if alert(key, symbol if mine_now else "", "sudden move", f"{label} {text}, now {price:g}"):
                fired += 1
                flood += 0 if mine_now else 1
    return fired


def live_movers(limit: int = 15, now: float | None = None) -> dict:
    now = now or time.time()
    names = {r["symbol"]: r["name"] for r in core.rows("SELECT symbol, name FROM universe")}
    seen = [(s, p, c, t) for s, (p, c, t) in list(LAST.items()) if c is not None and now - t < 900 and p >= 20]
    seen.sort(key=lambda r: r[2])

    def show(r):
        return {"symbol": r[0], "name": names.get(r[0], ""), "price": round(r[1], 2), "change_pct": round(r[2], 2),
                "asof": r[3]}
    return {"tracked": len(seen), "gainers": [show(r) for r in seen[::-1][:limit] if r[2] > 0],
            "losers": [show(r) for r in seen[:limit] if r[2] < 0]}


def check_market() -> int:
    """Large moves in indices, metals, rupee and crude, and a reminder before major US or Indian data."""
    fired = 0
    for quote in core.rows("SELECT * FROM quotes WHERE asof > ?", time.time() - 3600):
        limit = MARKET_MOVES.get(quote["symbol"])
        change = quote["change_pct"]
        if limit and change is not None and abs(change) >= limit:
            way = "up" if change > 0 else "down"
            fired += alert(f"market:{quote['symbol']}:{way}:{core.today()}", "", "market move",
                           f"{quote['symbol']} {change:+.1f}% at {quote['price']:g}")
    for event in core.rows("SELECT * FROM events WHERE impact = 'High' AND country IN ('USD','INR') "
                           "AND at BETWEEN ? AND ?", time.time(), time.time() + 15 * 60):
        fired += alert(f"event:{event['id']}", "", "data due soon",
                       f"{core.now_ist(event['at']):%H:%M} {event['country']} {event['title']} "
                       f"(forecast {event['forecast'] or '-'})")
    return fired


def score_predictions() -> int:
    """Mark due predictions against the real close on the due date (or the last close just before a holiday)."""
    now = core.now_ist()
    scored = 0
    for p in core.rows("SELECT * FROM predictions WHERE status = 'open' AND due <= ?", core.today()):
        if p["due"] == core.today() and now.hour < 19:
            continue
        days_past = (now.date() - date.fromisoformat(p["due"])).days
        row = core.one("SELECT date, close FROM daily WHERE symbol = ? AND date <= ? AND date >= date(?, '-4 day') "
                       "ORDER BY date DESC LIMIT 1", p["symbol"], p["due"], p["due"])
        if row:
            later = core.one("SELECT 1 AS x FROM daily WHERE symbol = ? AND date > ?", p["symbol"], p["due"])
            if row["date"] != p["due"] and not later and days_past < 3:
                continue  # the close for the due date may not be published yet
            right = row["close"] >= p["level"] if p["op"] == "above" else row["close"] <= p["level"]
            core.run("UPDATE predictions SET status = ?, actual = ?, scored = ? WHERE id = ?",
                     "right" if right else "wrong", row["close"], time.time(), p["id"])
            scored += 1
        elif days_past > 7:
            core.run("UPDATE predictions SET status = 'void', scored = ? WHERE id = ?", time.time(), p["id"])
    return scored


def prediction_stats() -> dict:
    done = core.rows("SELECT confidence, status FROM predictions WHERE status IN ('right','wrong')")
    stats = {"scored": len(done), "right": sum(d["status"] == "right" for d in done), "bands": []}
    for low, high in ((0.5, 0.65), (0.65, 0.8), (0.8, 1.01)):
        band = [d for d in done if low <= d["confidence"] < high]
        if band:
            stats["bands"].append({"claimed": f"{int(low * 100)}-{min(int(high * 100), 95)}%", "count": len(band),
                                   "actual_pct": round(100 * sum(d["status"] == "right" for d in band) / len(band))})
    return stats


def gem_candidates(limit: int = 12) -> list[dict]:
    """Unusual strength in the whole NSE market on the latest day: price up on far heavier volume and real delivery."""
    latest = core.one("SELECT date FROM daily WHERE prev_close IS NOT NULL ORDER BY date DESC LIMIT 1")
    if not latest:
        return []
    return core.rows(
        """
        WITH past AS (SELECT symbol, AVG(volume) AS usual, COUNT(*) AS n FROM daily
                      WHERE date < ?1 AND date >= date(?1, '-35 day') GROUP BY symbol)
        SELECT d.symbol, d.close, ROUND((d.close / d.prev_close - 1) * 100, 1) AS change_pct,
               ROUND(d.volume / past.usual, 1) AS volume_x, d.delivery_pct
        FROM daily d JOIN past USING (symbol)
        WHERE d.date = ?1 AND past.n >= 10 AND d.prev_close > 0 AND d.close >= 50
          AND d.close / d.prev_close >= 1.04 AND d.volume >= 4 * past.usual AND d.delivery_pct >= 40
          AND d.close * d.volume >= 50000000
        ORDER BY volume_x DESC LIMIT ?2
        """, latest["date"], limit)


def feed_health() -> list[dict]:
    from .sources import COLLECTORS
    seen = {f["name"]: f for f in core.rows("SELECT * FROM feeds")}
    out = []
    for name, (_function, every) in COLLECTORS.items():
        feed = seen.get(name, {})
        last = feed.get("last_ok")
        stale = not last or time.time() - last > max(every * 4, 600)
        out.append({"name": name, "last_ok": last, "stale": stale, "error": feed.get("error")})
    return out
