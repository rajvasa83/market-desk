"""The local dashboard server. 127.0.0.1 only."""
import csv
import io
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import analyst, auth, company, core, engine, markets, outcomes, proof, scanner, scores, sources

WEB = core.ROOT / "desk" / "web"
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "X-Real-Ip", "Via",
                 "CF-Connecting-IP", "CF-Ray", "Tailscale-User-Login", "Tailscale-Funnel-Request")
COOKIE = "desk_session={value}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={age}"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css"}


def _reports(job: str | None = None, limit: int = 20) -> list[dict]:
    where, args = ("WHERE job = ?", [job]) if job else ("", [])
    found = core.rows(f"SELECT * FROM reports {where} ORDER BY ts DESC LIMIT ?", *args, limit)
    for report in found:
        report["items"] = json.loads(report["items"] or "[]")
    return found


def _quotes() -> list[dict]:
    names = {e["symbol"]: e["name"] for e in core.config()["markets"] + core.watch_symbols()}
    found = {q["symbol"]: q for q in core.rows("SELECT * FROM quotes")}
    return [{**found.get(s, {}), "symbol": s, "name": n} for s, n in names.items()]


def _stocks() -> list[dict]:
    quotes = {q["symbol"]: q for q in core.rows("SELECT * FROM quotes")}
    mine = {s["symbol"]: s for s in core.rows("SELECT * FROM stocks")}
    out = []
    for stock in core.watch_symbols():
        symbol = stock["symbol"]
        quote, own = quotes.get(symbol, {}), mine.get(symbol, {})
        counts = core.one(
            "SELECT (SELECT COUNT(*) FROM filings WHERE symbol=?1) AS filings, "
            "(SELECT COUNT(*) FROM findings WHERE symbol=?1) AS findings, "
            "(SELECT COUNT(*) FROM findings WHERE symbol=?1 AND kind='company_note') AS notes", symbol)
        pnl = None
        if own.get("qty") and own.get("avg_price") and quote.get("price"):
            pnl = round((quote["price"] - own["avg_price"]) * own["qty"], 2)
        out.append({"symbol": symbol, "name": stock["name"], "price": quote.get("price"),
                    "change_pct": quote.get("change_pct"), "asof": quote.get("asof"), "qty": own.get("qty"),
                    "avg_price": own.get("avg_price"), "pnl": pnl, **counts})
    return out


def _signals(where: str = "", *args, limit: int = 500) -> list[dict]:
    names = scanner.spec()["strategies"]
    found = core.rows(f"SELECT * FROM signals {where} ORDER BY ts DESC LIMIT ?", *args, limit)
    return [{**s, "name": names[s["strategy"]]["name"] if s["strategy"] in names else s["strategy"]} for s in found]


ORDER = ["Proven edge", "Promising", "Looks like luck", "Too few trades", "Loses money", "No trades"]


def _proof_page() -> dict:
    sp = scanner.spec()["strategies"]
    saved, live = proof.saved(), outcomes.live_record()
    rows = []
    for sid, r in sp.items():
        p = saved.get(sid, {})
        rows.append({"id": sid, "name": r["name"], "cat": r["cat"], "side": r["side"], "tf": r["tf"],
                     "enabled": scanner.state()[sid]["enabled"], **{k: p.get(k) for k in (
                         "n", "win_pct", "win_low", "win_high", "avg_pct", "t", "p", "boot", "pf", "stress_avg_pct", "recent_n",
                         "recent_avg_pct", "placebo_p", "verdict", "why")}, "live": live.get(sid)})
    rows.sort(key=lambda x: (ORDER.index(x["verdict"]) if x["verdict"] in ORDER else 9, -(x["n"] or 0)))
    return {"rows": rows, "summary": core.kv_get("proof_summary", {}), "running": core.kv_get("proof_running", False),
            "live_total": sum(v["n"] for v in live.values()), "forecasts": proof.forecast_report()}


def _scanner_page() -> dict:
    sp = scanner.spec()["strategies"]
    verdicts = {sid: p.get("verdict") for sid, p in proof.saved().items()}
    state = scanner.state()
    fired = {r["strategy"]: r["t"] for r in core.rows("SELECT strategy, MAX(ts) AS t FROM signals GROUP BY strategy")}
    tests = {r["strategy"]: r for r in core.rows("SELECT * FROM backtests")}
    signals = _signals("WHERE ts > ?", time.time() - 3 * 86400)
    counts: dict[str, int] = {}
    for s in signals:
        counts[s["cat"]] = counts.get(s["cat"], 0) + 1
    listing = [{"id": r["id"], "cat": r["cat"], "name": r["name"], "side": r["side"], "tf": r["tf"],
                "enabled": state[r["id"]]["enabled"], "starred": state[r["id"]]["starred"],
                "verdict": verdicts.get(r["id"]), "last_fired": fired.get(r["id"]), "trades": tests.get(r["id"], {}).get("trades"),
                "win_pct": tests.get(r["id"], {}).get("win_pct"), "avg_pct": tests.get(r["id"], {}).get("avg_pct"),
                "bt_note": tests.get(r["id"], {}).get("note")} for r in sp.values()]
    return {"signals": signals, "strategies": listing, "counts": counts, "scan_last": core.kv_get("scan_last", {}),
            "categories": list(scanner.spec()["categories"])}


COMMODITY_WORDS = {"GOLD": ["gold"], "GOLDFUT": ["gold"], "SILVER": ["silver"], "SILVERFUT": ["silver"],
                   "BRENT": ["brent", "crude"], "WTI": ["wti", "crude"], "NATGAS": ["natural gas"],
                   "COPPER": ["copper"], "PLATINUM": ["platinum"]}


def _stock_page(symbol: str, tf: str) -> dict:
    stock = company.info(symbol)
    watched = stock["watched"]
    fetching = company.start(symbol) if stock["yahoo"] else False
    record = company.details(symbol) or {}
    daily = core.rows("SELECT date, close, volume, prev_close FROM daily WHERE symbol=? ORDER BY date DESC LIMIT 120",
                      symbol)
    shown = next((s for s in _stocks() if s["symbol"] == symbol), None) or {"symbol": symbol, "name": stock["name"]}
    market = next((m for m in core.config()["markets"] if m["symbol"] == symbol), None)
    if market:  # an index, currency or commodity from the price cards
        quote = core.one("SELECT price, change_pct, asof FROM quotes WHERE symbol=?", symbol) or {}
        shown = {**shown, "name": market["name"], **{k: quote.get(k) for k in ("price", "change_pct", "asof")}}
    if shown.get("price") is None and daily:  # not on the live feed: the last close
        last, before = daily[0], daily[0]["prev_close"] or (daily[1]["close"] if len(daily) > 1 else None)
        shown = {**shown, "price": last["close"],
                 "change_pct": round((last["close"] / before - 1) * 100, 2) if before else None}
    if watched:
        filings = core.rows("SELECT * FROM filings WHERE symbol=? ORDER BY published DESC LIMIT 60", symbol)
        news = core.rows("SELECT * FROM news WHERE ','||symbols||',' LIKE ? ORDER BY published DESC LIMIT 300",
                         f"%,{symbol},%")
    elif symbol in COMMODITY_WORDS:
        words = COMMODITY_WORDS[symbol]
        filings = []
        news = core.rows("SELECT * FROM news WHERE published > ? AND (" + " OR ".join("lower(title) LIKE ?" for _ in words) +
                         ") ORDER BY published DESC LIMIT 300", time.time() - 7 * 86400, *[f"%{w}%" for w in words])
    else:
        filings = [f for f in core.rows("SELECT * FROM filings WHERE symbol='' ORDER BY published DESC")
                   if sources.match_text(f["company"], [stock])][:40]
        news = record.get("news", [])
    listed = core.one("SELECT industry FROM universe WHERE symbol=?", stock["nse"])
    related = {"GOLD": "GOLDFUT", "SILVER": "SILVERFUT", "GOLDFUT": "GOLD", "SILVERFUT": "SILVER"}.get(symbol)
    mine = scores.get(symbol)
    return {"stock": shown, "watched": watched, "fetching": fetching, "company": record, "related": related,
            "scores": {**(mine or {}), "unavailable": "" if mine else scores.unavailable(symbol)},
            "confluence": scores.confluence().get(symbol),
            "commodity": symbol in COMMODITY_WORDS,
            "industry": listed["industry"] if listed else None,
            "findings": core.rows("SELECT * FROM findings WHERE symbol=? ORDER BY COALESCE(published, ts) DESC LIMIT 1000", symbol),
            "filings": filings, "news": news,
            "plans": core.rows("SELECT * FROM plans WHERE symbol=? ORDER BY ts DESC", symbol),
            "predictions": core.rows("SELECT * FROM predictions WHERE symbol=? ORDER BY ts DESC", symbol),
            "daily": daily, "chart": scanner.chart(symbol, tf),
            "signals": _signals("WHERE symbol=?", symbol, limit=50)}


def page(name: str, query: dict) -> dict:
    if name == "scanner":
        return _scanner_page()
    if name == "proof":
        return _proof_page()
    if name == "scores":
        return {"day": core.kv_get("scores_day"), "buckets": core.kv_get("scores_buckets", {}),
                "lists": {k: scores.top(k, 15) for k in ("rs", "weak_rs", "momentum", "gauge", "weak_gauge")}}
    if name == "volume":
        return {"rows": scanner.volume_table()}
    if name == "sectors":
        return markets.sector_page()
    if name == "movers":
        return {**markets.movers(query.get("universe", ["tm"])[0]), "live": engine.live_movers()}
    if name == "home":
        return {"quotes": _quotes(), "feeds": engine.feed_health(), "usage": analyst.usage(),
                "alerts": core.rows("SELECT * FROM alerts ORDER BY COALESCE(published, ts) DESC LIMIT 100"),
                "reports": [r for job in ("morning", "hourly", "close", "gold", "review") for r in _reports(job, 1)],
                "pending": core.one("SELECT COUNT(*) AS n FROM changes WHERE status='pending'")["n"],
                "health": core.kv_get("selfcheck", {})}
    if name == "strategy":
        return {"playbook": core.rows("SELECT * FROM playbook ORDER BY active DESC, ts DESC LIMIT 200")}
    if name in ("stocks", "files"):
        return {"stocks": _stocks()}
    if name == "stock":
        return _stock_page(query.get("symbol", [""])[0], query.get("tf", ["D"])[0])
    if name == "industry":
        return markets.industry_members(query.get("name", [""])[0])
    if name == "findings":
        return {"findings": core.rows("SELECT * FROM findings ORDER BY COALESCE(published, ts) DESC LIMIT 2000"), "reports": _reports(limit=30)}
    if name == "plans":
        quotes = {q["symbol"]: q["price"] for q in core.rows("SELECT symbol, price FROM quotes")}
        plans = core.rows("SELECT * FROM plans ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'idea' THEN 1 ELSE 2 END, "
                          "ts DESC LIMIT 200")
        return {"plans": [{**p, "now": quotes.get(p["symbol"])} for p in plans]}
    if name == "live":
        return {"quotes": _quotes(), "plans": core.rows("SELECT * FROM plans WHERE status='active'"),
                "alerts": core.rows("SELECT * FROM alerts ORDER BY COALESCE(published, ts) DESC LIMIT 100"), "signals": _signals(limit=20)}
    if name == "predictions":
        return {"predictions": core.rows("SELECT * FROM predictions ORDER BY ts DESC LIMIT 500"),
                "stats": engine.prediction_stats(), "report": proof.forecast_report()}
    if name == "lessons":
        return {"lessons": core.rows("SELECT * FROM lessons ORDER BY ts DESC LIMIT 200")}
    if name == "gems":
        return {"gems": core.rows("SELECT * FROM gems ORDER BY updated DESC"), "candidates": engine.gem_candidates(25)}
    if name == "filings":
        everything = query.get("all", ["0"])[0] == "1"
        where = "" if everything else "WHERE symbol != ''"
        return {"results": core.rows("SELECT * FROM findings WHERE kind='result' ORDER BY COALESCE(published, ts) DESC LIMIT 500"),
                "filings": core.rows(f"SELECT * FROM filings {where} ORDER BY published DESC LIMIT 200"),
                "all": everything}
    if name == "news":
        return {"alerts": core.rows("SELECT * FROM alerts WHERE kind IN ('major news','market move','data due soon') "
                                    "ORDER BY COALESCE(published, ts) DESC LIMIT 100"),
                "mine": core.rows("SELECT * FROM news WHERE symbols != '' AND published > ? ORDER BY published DESC LIMIT 3000",
                          time.time() - 7 * 86400),
                "market": core.rows("SELECT * FROM news WHERE symbols = '' AND published > ? ORDER BY published DESC LIMIT 1000",
                            time.time() - 7 * 86400)}
    if name == "data":
        return {"tables": [{"name": t, "rows": core.one(f"SELECT COUNT(*) AS n FROM {t}")["n"]} for t in EXPORTS],
                "news": core.rows("SELECT * FROM news ORDER BY published DESC LIMIT 100"),
                "events": core.rows("SELECT * FROM events WHERE at > ? ORDER BY at LIMIT 60", time.time() - 86400),
                "devices": auth.devices(), "public_host": public_host()}
    if name == "runs":
        return {"runs": core.rows("SELECT * FROM runs ORDER BY started DESC LIMIT 200"), "usage": analyst.usage(),
                "feeds": engine.feed_health()}
    if name == "changes":
        return {"changes": core.rows("SELECT * FROM changes ORDER BY (status!='pending'), ts DESC LIMIT 100")}
    raise KeyError(name)


EXPORTS = ["daily", "quotes", "filings", "news", "findings", "predictions", "plans", "gems", "lessons", "runs",
           "signals", "backtests"]


def export_csv(table: str) -> str:
    if table not in EXPORTS:
        raise KeyError(table)
    found = core.rows(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT 50000")
    out = io.StringIO()
    if found:
        writer = csv.DictWriter(out, fieldnames=list(found[0]))
        writer.writeheader()
        for row in found:  # a leading =, +, - or @ in text would run as a formula in Excel
            writer.writerow({k: "'" + v if isinstance(v, str) and v[:1] in "=+-@" else v for k, v in row.items()})
    return out.getvalue()


def _number(value) -> float | None:
    try:
        return float(re.sub(r"[,\s₹]", "", str(value)))
    except ValueError:
        return None


def import_holdings(table: list[list[str]]) -> int:
    """Rows with a header naming symbol, quantity and average price (CSV export or captured page table)."""
    wanted = {"symbol": ("symbol", "scrip", "stock", "instrument", "security", "company"),
              "qty": ("qty", "quantity", "holding"), "avg": ("avg", "average", "buy price", "cost price", "rate")}
    for index, header in enumerate(table):
        columns = {}
        for key, words in wanted.items():
            for position, cell in enumerate(header):
                if position not in columns.values() and any(w in str(cell).lower() for w in words):
                    columns[key] = position
                    break
        if len(columns) == 3:
            break
    else:
        return 0
    aliases = {s["nse"]: s["symbol"] for s in core.watch_symbols() if s["nse"]}
    count = 0
    for row in table[index + 1:]:
        if len(row) <= max(columns.values()):
            continue
        words = str(row[columns["symbol"]]).upper().split()
        symbol = re.sub(r"-(EQ|BE|IV|SM)$", "", words[0]) if words else ""
        qty, average = _number(row[columns["qty"]]), _number(row[columns["avg"]])
        if not re.fullmatch(r"[A-Z0-9&-]{2,20}", symbol) or qty is None or average is None:
            continue
        symbol = aliases.get(symbol, symbol)
        core.run("INSERT INTO stocks (symbol, name, qty, avg_price) VALUES (?,?,?,?) ON CONFLICT(symbol) DO UPDATE "
                 "SET qty=excluded.qty, avg_price=excluded.avg_price", symbol, None, qty, average)
        count += 1
    return count


def action(body: dict) -> dict:
    kind, now = body.get("type"), time.time()
    if kind == "plan_status" and body["status"] in ("active", "closed", "dropped", "idea"):
        plan = core.one("SELECT * FROM plans WHERE id=?", body["id"])
        quote = core.one("SELECT price FROM quotes WHERE symbol=?", plan["symbol"]) if plan else None
        price = quote["price"] if quote else None
        if body["status"] == "closed" and price:
            sign = 1 if plan["direction"] == "long" else -1
            core.run("UPDATE plans SET status='closed', closed_price=?, closed_ts=?, result_pct=? WHERE id=?",
                     price, now, round(sign * (price / plan["entry"] - 1) * 100, 2), plan["id"])
        else:
            core.run("UPDATE plans SET status=?, base=COALESCE(?, base) WHERE id=?", body["status"],
                     price if body["status"] == "active" else None, body["id"])
    elif kind == "plan_add":
        symbol = body["symbol"].strip().upper()
        plan = {"symbol": symbol, "direction": body["direction"], "entry": float(body["entry"]),
                "stop": float(body["stop"]), "target": float(body["target"])}
        problem = analyst.valid_plan(plan)
        if problem:
            return {"ok": False, "error": problem}
        quote = core.one("SELECT price FROM quotes WHERE symbol=?", symbol)
        core.insert("plans", ts=now, reason=body.get("reason", "")[:1500], status="idea",
                    base=quote["price"] if quote else None, **plan)
    elif kind == "gem_stage" and body["stage"] in ("spotted", "researching", "watching", "plan", "dropped"):
        core.run("UPDATE gems SET stage=?, updated=? WHERE id=?", body["stage"], now, body["id"])
    elif kind == "change_status" and body["status"] in ("applied", "rejected", "reverted"):
        core.run("UPDATE changes SET status=?, decided=? WHERE id=?", body["status"], now, body["id"])
    elif kind == "playbook_add" and body["text"].strip():
        core.insert("playbook", ts=now, text=body["text"].strip()[:400], why="added by you", active=1)
    elif kind == "playbook_toggle":
        core.run("UPDATE playbook SET active = 1 - active WHERE id=?", body["id"])
    elif kind == "note_add" and body["text"].strip():
        core.insert("findings", ts=now, symbol=body["symbol"].upper()[:20], kind="company_note",
                    headline=body["text"].strip()[:300], detail="", source="your note", url="")
    elif kind == "stock_add":
        symbol, problem = company.resolve(body.get("symbol", ""), body.get("name", ""))
        if not symbol:
            return {"ok": False, "error": problem}
        if any(symbol in (s["symbol"], s["nse"]) for s in core.watch_symbols()):
            return {"ok": True, "message": f"{symbol} is already on your list."}
        row = core.one("SELECT name FROM universe WHERE symbol=?", symbol)
        name = row["name"] if row else body.get("name", "").strip()[:100] or None
        core.run("INSERT OR REPLACE INTO stocks (symbol, name) VALUES (?,?)", symbol, name)
        company.start(symbol, force=True)
        return {"ok": True, "message": f"Added {symbol}{' (' + name + ')' if name else ''}. Fetching its price history, "
                                       "news and company details now; open it in about half a minute."}
    elif kind == "proof_run":
        if core.kv_get("proof_running", False):
            return {"ok": True, "message": "The proof run is already going."}
        def go():
            core.kv_set("proof_running", True)
            try:
                proof.run()
            finally:
                core.kv_set("proof_running", False)
        threading.Thread(target=go, daemon=True).start()
        return {"ok": True, "message": "Started. It tests every rule on 300 stocks and takes several minutes. Reload the Proof page later."}
    elif kind == "device_signout":
        return {"ok": True, "message": f"Signed out {auth.revoke(str(body.get('id', '')))} device(s)."}
    elif kind == "holding_set":
        symbol = str(body.get("symbol", "")).strip().upper()
        try:
            qty, avg = float(body.get("qty")), float(body.get("avg_price"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Type a number for the quantity and for the average price."}
        if not symbol or qty < 0 or avg < 0:
            return {"ok": False, "error": "Quantity and average price cannot be negative."}
        core.run("INSERT OR IGNORE INTO stocks (symbol, name) VALUES (?,?)", symbol, company.info(symbol)["name"])
        core.run("UPDATE stocks SET qty=?, avg_price=? WHERE symbol=?", qty or None, avg or None, symbol)
        return {"ok": True, "message": f"Saved {symbol}: {qty:g} shares at {avg:g}. It stays on this laptop and is never sent to Claude."}
    elif kind == "holdings_import":
        count = import_holdings([row for row in csv.reader(io.StringIO(body["csv"]))])
        return {"ok": count > 0, "count": count, "error": None if count else
                "no rows found: the file needs symbol, quantity and average price columns"}
    elif kind in ("strategy_toggle", "strategy_star"):
        if body["id"] not in scanner.spec()["strategies"]:
            return {"ok": False, "error": "unknown strategy"}
        field = "enabled" if kind == "strategy_toggle" else "starred"
        current = scanner.state()[body["id"]]
        current[field] = 1 - current[field]
        core.run("INSERT OR REPLACE INTO strategy_state (id, enabled, starred, updated) VALUES (?,?,?,?)", body["id"],
                 current["enabled"], current["starred"], now)
    elif kind == "signal_to_plan":
        sig = core.one("SELECT * FROM signals WHERE id=?", body["id"])
        if not sig:
            return {"ok": False, "error": "that signal no longer exists"}
        if sig["stop"] is None or sig["target"] is None:
            return {"ok": False, "error": "this signal has no stop and target, so it cannot become a plan"}
        plan = {"symbol": sig["symbol"], "direction": sig["side"], "entry": sig["price"], "stop": sig["stop"],
                "target": sig["target"]}
        problem = analyst.valid_plan(plan)
        if problem:
            return {"ok": False, "error": problem}
        names = scanner.spec()["strategies"]
        quote = core.one("SELECT price FROM quotes WHERE symbol=?", sig["symbol"])
        core.insert("plans", ts=now, reason=f"{sig['strategy']} {names[sig['strategy']]['name']} (scanner)", status="idea",
                    base=quote["price"] if quote else None, **plan)
        return {"ok": True, "message": "Added to Trade plans as an idea. Activate it there to get alerts."}
    elif kind == "backtest_prune":
        off = scanner.prune()
        return {"ok": True, "message": f"Switched off {len(off)} strategies with a negative backtest" +
                (": " + ", ".join(o["strategy"] for o in off) if off else ".")}
    elif kind == "scan_now":
        threading.Thread(target=scanner.scan, daemon=True).start()
    elif kind == "fundamentals_import":
        count = scanner.import_fundamentals([row for row in csv.reader(io.StringIO(body["csv"]))])
        return {"ok": count > 0, "count": count, "message": f"Fundamentals stored for {count} stock(s).",
                "error": None if count else
                "no rows matched the watchlist: the file needs an NSE code (or name) column and metric columns"}
    elif kind == "run_job" and body["job"] in analyst.REVIEW_SCHEMA["properties"]["changes"]["items"][
            "properties"]["job"]["enum"] + ["review"]:
        threading.Thread(target=analyst.run_job, args=(body["job"], "", True), daemon=True).start()
    else:
        return {"ok": False, "error": "unknown action"}
    return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: bytes, content: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _where(self) -> str | None:
        """'local' for this laptop, 'public' for the configured public address (login needed), else None.
        A request that went through any proxy is never 'local', whatever Host it claims."""
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        proxied = any(self.headers.get(h) for h in PROXY_HEADERS)
        if host in (f"127.0.0.1:{port}", f"localhost:{port}") and not proxied:
            return "local"
        public = public_host()
        if public and host == public and auth.configured():
            return "public"
        return None

    def _address(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "")
        return forwarded.split(",")[0].strip() or self.client_address[0]

    def _session(self) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "desk_session":
                return value
        return ""

    def _allowed(self, where: str | None) -> bool:
        return where == "local" or (where == "public" and auth.valid(self._session()))

    def _login_page(self):
        return self._send(200, (WEB / "login.html").read_bytes(), TYPES[".html"])

    def do_GET(self):
        where = self._where()
        if where is None:
            return self._json({"error": "forbidden"}, 403)
        url = urlparse(self.path)
        if url.path == "/login.js" and where == "public":
            return self._send(200, (WEB / "login.js").read_bytes(), TYPES[".js"])
        if url.path == "/logout" and where == "public":
            auth.logout(self._session())
            return self._send(302, b"", "text/plain", {"Location": "/", "Set-Cookie": COOKIE.format(value="", age=0)})
        if not self._allowed(where):
            if url.path.startswith(("/api/", "/export/")):
                return self._json({"error": "login needed"}, 401)
            return self._login_page()
        try:
            if url.path.startswith("/api/"):
                return self._json(page(url.path[5:], parse_qs(url.query)))
            if url.path.startswith("/export/"):
                table = url.path[8:].removesuffix(".csv")
                return self._send(200, export_csv(table).encode("utf-8-sig"), "text/csv",
                                  {"Content-Disposition": f"attachment; filename={table}.csv"})
            name = "index.html" if url.path == "/" else url.path.lstrip("/")
            if name in ("index.html", "app.js", "style.css"):
                path = WEB / name
                return self._send(200, path.read_bytes(), TYPES[path.suffix])
            return self._json({"error": "not found"}, 404)
        except KeyError:
            return self._json({"error": "not found"}, 404)
        except Exception as error:
            core.log(f"GET {url.path}: {type(error).__name__}: {error}")
            return self._json({"error": "server error"}, 500)

    def do_POST(self):
        where = self._where()
        if where is None:
            return self._json({"error": "forbidden"}, 403)
        try:
            if where == "public" and self.path == "/login":
                if self.headers.get("X-Desk") != "1" or self.headers.get("Origin", f"https://{public_host()}") != f"https://{public_host()}":
                    return self._json({"error": "forbidden"}, 403)
                address = self._address()
                if auth.locked(address):
                    return self._json({"error": "locked"}, 429)
                token = auth.login(address, str(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 2000))).get("password", "")),
                                   agent=self.headers.get("User-Agent", ""))
                if not token:
                    return self._json({"error": "wrong password"}, 401)
                return self._send(200, b'{"ok": true}', "application/json",
                                  {"Set-Cookie": COOKIE.format(value=token, age=auth.SESSION_DAYS * 86400)})
            if not self._allowed(where):
                return self._json({"error": "login needed"}, 401)
            if where == "public" and self.headers.get("Origin", f"https://{public_host()}") != f"https://{public_host()}":
                return self._json({"error": "forbidden"}, 403)
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 2_000_000:
                return self._json({"error": "bad request"}, 400)
            body = json.loads(self.rfile.read(length))
            # a custom header cannot be sent cross-site without permission this server never gives
            if self.path != "/api/action" or self.headers.get("X-Desk") != "1":
                return self._json({"error": "forbidden"}, 403)
            return self._json(action(body))
        except (KeyError, ValueError, TypeError, AttributeError) as error:
            return self._json({"ok": False, "error": f"bad request: {error}"}, 400)


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows, reuse would let a second copy bind the same port
    daemon_threads = True


def public_host() -> str:
    """The public address, from data/public_host.txt (kept out of git) or config.json."""
    saved = core.DATA / "public_host.txt"
    text = saved.read_text(encoding="utf-8") if saved.exists() else core.config().get("public_host", "")
    return str(text).strip().lower()


def make_server(port: int) -> Server:
    return Server(("127.0.0.1", port), Handler)
