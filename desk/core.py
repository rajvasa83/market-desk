"""Paths, settings, India time and the SQLite database."""
import json
import re
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("MARKET_DESK_DATA") or ROOT / "data")
IST = timezone(timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (symbol TEXT PRIMARY KEY, price REAL, change_pct REAL, asof REAL, source TEXT);
CREATE TABLE IF NOT EXISTS daily (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL,
  prev_close REAL, delivery_pct REAL, PRIMARY KEY (symbol, date));
CREATE INDEX IF NOT EXISTS daily_date ON daily(date);
CREATE TABLE IF NOT EXISTS filings (id TEXT PRIMARY KEY, symbol TEXT, company TEXT, category TEXT, title TEXT,
  url TEXT, published REAL, fetched REAL);
CREATE INDEX IF NOT EXISTS filings_sym ON filings(symbol, published);
CREATE TABLE IF NOT EXISTS news (id TEXT PRIMARY KEY, title TEXT, url TEXT, source TEXT, symbols TEXT, gold INTEGER,
  published REAL, fetched REAL);
CREATE INDEX IF NOT EXISTS news_time ON news(published);
CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, at REAL, country TEXT, title TEXT, impact TEXT, forecast TEXT,
  previous TEXT);
CREATE TABLE IF NOT EXISTS findings (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, symbol TEXT, kind TEXT,
  headline TEXT, detail TEXT, source TEXT, url TEXT);
CREATE TABLE IF NOT EXISTS reports (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, job TEXT, headline TEXT,
  items TEXT, alert TEXT, alert_url TEXT);
CREATE TABLE IF NOT EXISTS plans (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, symbol TEXT, direction TEXT,
  entry REAL, stop REAL, target REAL, base REAL, reason TEXT, status TEXT, closed_price REAL, closed_ts REAL,
  result_pct REAL);
CREATE TABLE IF NOT EXISTS predictions (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, symbol TEXT, op TEXT,
  level REAL, due TEXT, confidence REAL, reason TEXT, base REAL, status TEXT, actual REAL, scored REAL);
CREATE TABLE IF NOT EXISTS gems (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, symbol TEXT UNIQUE, name TEXT,
  thesis TEXT, stage TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS lessons (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, area TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS playbook (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, text TEXT, why TEXT,
  active INTEGER);
CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY, ts REAL, run_id INTEGER, job TEXT, instruction TEXT,
  why TEXT, status TEXT, decided REAL);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, job TEXT, slot TEXT, started REAL, finished REAL,
  status TEXT, note TEXT, model TEXT, cost REAL, tokens INTEGER);
CREATE INDEX IF NOT EXISTS runs_slot ON runs(slot);
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY, ts REAL, symbol TEXT, kind TEXT, message TEXT,
  key TEXT UNIQUE, seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS stocks (symbol TEXT PRIMARY KEY, name TEXT, qty REAL, avg_price REAL, note TEXT);
CREATE TABLE IF NOT EXISTS feeds (name TEXT PRIMARY KEY, last_ok REAL, last_try REAL, error TEXT, count INTEGER);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS index_daily (name TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
  change_pct REAL, volume REAL, turnover_cr REAL, pe REAL, PRIMARY KEY (name, date));
CREATE TABLE IF NOT EXISTS universe (symbol TEXT PRIMARY KEY, name TEXT, industry TEXT, series TEXT, tm INTEGER,
  updated REAL);
CREATE TABLE IF NOT EXISTS bars (symbol TEXT, tf TEXT, ts REAL, open REAL, high REAL, low REAL, close REAL,
  volume REAL, PRIMARY KEY (symbol, tf, ts));
CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY, ts REAL, day TEXT, symbol TEXT, strategy TEXT, cat TEXT,
  side TEXT, tf TEXT, bar_ts REAL, price REAL, stop REAL, target REAL, provisional INTEGER, note TEXT, key TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS signals_day ON signals(day);
CREATE TABLE IF NOT EXISTS strategy_state (id TEXT PRIMARY KEY, enabled INTEGER, starred INTEGER, updated REAL);
CREATE TABLE IF NOT EXISTS fundamentals (symbol TEXT PRIMARY KEY, data TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS backtests (strategy TEXT PRIMARY KEY, ran REAL, trades INTEGER, win_pct REAL,
  avg_pct REAL, pf REAL, max_dd_pct REAL, note TEXT);
CREATE TABLE IF NOT EXISTS touchline (symbol TEXT PRIMARY KEY, ts REAL, ltp REAL, bid REAL, bid_qty REAL, ask REAL,
  ask_qty REAL, buy_qty REAL, sell_qty REAL, volume REAL, open REAL, high REAL, low REAL, close REAL);
"""

_local = threading.local()


def config() -> dict:
    with open(ROOT / "config.json", encoding="utf-8") as fh:
        return json.load(fh)


def db() -> sqlite3.Connection:
    """One connection per thread. WAL lets the dashboard read while collectors write."""
    path = str(DATA / "desk.db")
    conn = getattr(_local, "conn", None)
    if conn is None or _local.path != path:
        DATA.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        for statement in ("ALTER TABLE findings ADD COLUMN published REAL", "ALTER TABLE alerts ADD COLUMN published REAL"):
            try:
                conn.execute(statement)
            except sqlite3.OperationalError:
                pass  # already there
        _local.conn, _local.path = conn, path
    return conn


def rows(sql: str, *args) -> list[dict]:
    return [dict(r) for r in db().execute(sql, args)]


def one(sql: str, *args) -> dict | None:
    found = db().execute(sql, args).fetchone()
    return dict(found) if found else None


def run(sql: str, *args):
    return db().execute(sql, args)


def insert(table: str, **values) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" * len(values))
    return db().execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values())).lastrowid


def kv_get(key: str, default=None):
    found = one("SELECT value FROM kv WHERE key = ?", key)
    return json.loads(found["value"]) if found else default


def kv_set(key: str, value) -> None:
    run("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", key, json.dumps(value))


def now_ist(at: float | None = None) -> datetime:
    return datetime.fromtimestamp(time.time() if at is None else at, IST)


def today() -> str:
    return now_ist().strftime("%Y-%m-%d")


def trading_day(day: datetime | None = None) -> bool:
    day = day or now_ist()
    return day.weekday() < 5 and day.strftime("%Y-%m-%d") not in config().get("holidays", [])


def market_open(day: datetime | None = None) -> bool:
    day = day or now_ist()
    return trading_day(day) and (9, 15) <= (day.hour, day.minute) <= (15, 30)


def short_name(name: str) -> str:
    """'KEI Industries Ltd.' -> 'KEI Industries', which is how headlines write it."""
    return re.sub(r"\s+(ltd\.?|limited)\s*$", "", name, flags=re.I)


def match_terms(name: str) -> list[str]:
    """How headlines name a company. A short abbreviation on its own ('BSE', 'ITC') also appears in unrelated headlines
    ('BSE Sensex'), so then only the full name or 'X share(s)' counts."""
    short = short_name(name)
    if len(short.split()) >= 2 or len(short) >= 7:
        return [short, name] if short != name else [name]
    return list(dict.fromkeys([name, f"{short} share", f"{short} shares", f"{short} stock", f"{short} share price"]))


def commodities() -> list[dict]:
    """Commodities the scanner and charts cover, shaped like watchlist entries (daily bars from Yahoo futures)."""
    return [{"symbol": c["symbol"], "name": c["name"], "nse": "", "yahoo": c["yahoo"], "match": [], "commodity": True}
            for c in config().get("commodities", [])]


def watch_symbols() -> list[dict]:
    """The configured watchlist plus stocks added from the dashboard (holdings imports included)."""
    listed = list(config()["stocks"])
    known = {s["symbol"] for s in listed} | {s["nse"] for s in listed}
    for row in rows("SELECT s.symbol, COALESCE(NULLIF(s.name, ''), u.name) AS name FROM stocks s "
                    "LEFT JOIN universe u ON u.symbol = s.symbol"):
        if row["symbol"] not in known:
            listed.append({"symbol": row["symbol"], "name": row["name"] or row["symbol"], "nse": row["symbol"],
                           "yahoo": row["symbol"] + ".NS", "match": match_terms(row["name"]) if row["name"] else []})
    return listed


def log(message: str) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "desk.log"
    try:
        if path.exists() and path.stat().st_size > 2_000_000:
            path.replace(DATA / "desk.log.1")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(now_ist().strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass
