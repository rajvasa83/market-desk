"""The strategy scanner: loads the 191 rules, runs them on the watchlist, stores signals, backtests, volume and charts.

Nothing here places, changes or cancels an order. Signals are screens: a person turns one into a trade-plan idea.
"""
import json
import math
import re
import threading
import time
from datetime import datetime

import numpy as np
import pandas as pd

from . import core, engine, strategies
from . import indicators as ta

TOON = core.ROOT / "strategies" / "strategies.toon"
HEADER = re.compile(r"^(\w+)\[(\d+)\|\]\{(.*)\}:$")
INTRA_CATS = {"SCALP", "INTRA"}
DAILY_CATS = {"BTST", "STBT", "PA", "TI", "MA", "BOBD", "SWING", "POS"}
ALL_CATS = DAILY_CATS | INTRA_CATS
INTRADAY_TFS = {"3m", "5m", "15m"}
SESSION_END = 15 * 60 + 15  # intraday positions are squared off at 15:15
MIN_TURNOVER_CR = 5.0
ZONE_KIND = {"P14": "RBR", "P15": "DBR", "P16": "DBD", "P17": "RBD"}
_SPEC: dict | None = None
_LOCKS = {"watch": threading.Lock(), "market": threading.Lock()}


# ---------------------------------------------------------------------------
# 1. the TOON spec
# ---------------------------------------------------------------------------
def split_cells(line: str) -> list[str]:
    """Split a table row on `|` outside double quotes; unquote and unescape quoted cells."""
    cells, buf, quoted, i = [], [], False, 0
    was_quoted = False
    while i < len(line):
        ch = line[i]
        if quoted:
            if ch == "\\" and i + 1 < len(line):
                nxt = line[i + 1]
                buf.append({"n": "\n", "t": "\t"}.get(nxt, nxt))
                i += 2
                continue
            if ch == '"':
                quoted = False
            else:
                buf.append(ch)
        elif ch == '"' and not buf:
            quoted = was_quoted = True
        elif ch == "|":
            cells.append("".join(buf) if was_quoted else "".join(buf).strip())
            buf, was_quoted = [], False
        else:
            buf.append(ch)
        i += 1
    if quoted:
        raise ValueError(f"unterminated quote: {line[:60]}")
    cells.append("".join(buf) if was_quoted else "".join(buf).strip())
    return cells


def parse_toon(text: str) -> dict[str, list[dict]]:
    """Tabular blocks only: `name[N|]{a|b}:` followed by N rows indented by two spaces."""
    tables: dict[str, list[dict]] = {}
    current = None
    for number, raw in enumerate(text.splitlines(), 1):
        found = HEADER.match(raw.rstrip())
        if found:
            name, count, fields = found.group(1), int(found.group(2)), found.group(3).split("|")
            current = (name, count, fields)
            tables[name] = []
            continue
        if current and raw.startswith("  ") and raw.strip():
            name, count, fields = current
            cells = split_cells(raw[2:])
            if len(cells) != len(fields):
                raise ValueError(f"line {number}: {len(cells)} cells, {name} has {len(fields)} fields")
            tables[name].append(dict(zip(fields, cells)))
        else:
            current = None
    for name, count in re.findall(r"^(\w+)\[(\d+)\|\]", text, re.M):
        if len(tables[name]) != int(count):
            raise ValueError(f"{name}: header says {count} rows, found {len(tables[name])}")
    return tables


def spec(reload: bool = False) -> dict:
    """strategies (in file order, keyed by id), exits and categories from strategies/strategies.toon."""
    global _SPEC
    if _SPEC is None or reload:
        tables = parse_toon(TOON.read_text(encoding="utf-8"))
        found = {"strategies": {r["id"]: r for r in tables["strategies"]},
                 "exits": {r["id"]: r for r in tables["exits"]},
                 "categories": {r["id"]: r for r in tables["categories"]}}
        if len(found["strategies"]) != 191:
            raise ValueError(f"expected 191 strategies, found {len(found['strategies'])}")
        _SPEC = found
    return _SPEC


def state() -> dict[str, dict]:
    """On/off and star per strategy. Default: enabled, not starred."""
    saved = {r["id"]: r for r in core.rows("SELECT * FROM strategy_state")}
    return {sid: {"enabled": int(saved[sid]["enabled"]) if sid in saved else 1,
                  "starred": int(saved[sid]["starred"]) if sid in saved else 0} for sid in spec()["strategies"]}


def fundamentals() -> dict[str, dict]:
    return {r["symbol"]: json.loads(r["data"]) for r in core.rows("SELECT symbol, data FROM fundamentals")}


# ---------------------------------------------------------------------------
# 2. bars
# ---------------------------------------------------------------------------
def epoch(stamp) -> float:
    """Epoch seconds of a naive India-time timestamp."""
    return pd.Timestamp(stamp).to_pydatetime().replace(tzinfo=core.IST).timestamp()


def _clean(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.dropna(subset=["close"]).copy()
    for col in ("open", "high", "low"):
        frame[col] = frame[col].fillna(frame["close"])
    frame["volume"] = frame["volume"].fillna(0)
    return frame


def minute_frame(symbol: str, now: float | None = None, forming: bool = False) -> pd.DataFrame:
    """1m bars of the last 7 days, indexed by naive India time. The forming bar is dropped unless asked for."""
    now = time.time() if now is None else now
    found = core.rows("SELECT ts, open, high, low, close, volume FROM bars WHERE symbol=? AND tf='1m' AND ts>=? "
                      "AND ts<=? ORDER BY ts", symbol, now - 7 * 86400, now)
    frame = pd.DataFrame(found, columns=["ts", "open", "high", "low", "close", "volume"])
    if not forming:
        frame = frame[frame["ts"] + 60 <= now]
    frame.index = pd.to_datetime(frame["ts"] + 5.5 * 3600, unit="s")
    return _clean(frame.drop(columns="ts"))


def tf_frame(minute: pd.DataFrame, tf: str, forming: bool = False) -> pd.DataFrame:
    """Closed bars of a timeframe: a tf bar still short of its last minute is dropped."""
    frame = strategies.resample(minute, tf)
    if forming or frame.empty:
        return frame
    closed_end = minute.index[-1] + pd.Timedelta(minutes=1)
    if frame.index[-1] + pd.Timedelta(minutes=strategies.minutes(tf)) > closed_end:
        frame = frame.iloc[:-1]
    return frame


def daily_frame(symbol: str, now: float | None = None, forming: bool = True) -> tuple[pd.DataFrame, bool]:
    """Stored daily bars; during the session (or before 18:00) today's forming bar from the 1m bars is appended.
    Returns (frame, provisional)."""
    now = time.time() if now is None else now
    found = core.rows("SELECT date, open, high, low, close, volume, delivery_pct FROM daily WHERE symbol=? "
                      "ORDER BY date", symbol)
    frame = pd.DataFrame(found, columns=["date", "open", "high", "low", "close", "volume", "delivery_pct"])
    frame.index = pd.to_datetime(frame["date"])
    frame = _clean(frame.drop(columns="date"))
    clock = core.now_ist(now)
    today = clock.strftime("%Y-%m-%d")
    if not forming or not core.trading_day(clock) or clock.hour >= 18 or (len(frame) and
                                                                          frame.index[-1] >= pd.Timestamp(today)):
        return frame, False
    start = clock.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    today_bars = core.rows("SELECT open, high, low, close, volume FROM bars WHERE symbol=? AND tf='1m' AND ts>=? "
                           "AND ts<=? ORDER BY ts", symbol, start, now)
    if not today_bars:
        return frame, False
    part = pd.DataFrame(today_bars).dropna(subset=["close"])
    if part.empty:
        return frame, False
    row = pd.DataFrame([{"open": part["open"].iloc[0], "high": part["high"].max(), "low": part["low"].min(),
                         "close": part["close"].iloc[-1], "volume": part["volume"].fillna(0).sum(),
                         "delivery_pct": np.nan}], index=[pd.Timestamp(today)])
    return pd.concat([frame, row]), True


def turnover_cr(symbol: str, now: float | None = None) -> float | None:
    """Average daily turnover in rupees crore over the last 20 stored sessions (before today)."""
    today = core.now_ist(now).strftime("%Y-%m-%d")
    found = core.rows("SELECT close, volume FROM daily WHERE symbol=? AND date<? AND close IS NOT NULL AND volume "
                      "IS NOT NULL ORDER BY date DESC LIMIT 20", symbol, today)
    if len(found) < 5:
        return None
    return sum(r["close"] * r["volume"] for r in found) / len(found) / 1e7


# ---------------------------------------------------------------------------
# 3. which rules apply to which stock
# ---------------------------------------------------------------------------
def applicable(stock: dict, row: dict, turnover: float | None = None, has_fund: bool = False) -> bool:
    yahoo = stock.get("yahoo") or ""
    if not yahoo and not stock.get("nse"):
        return False  # the unlisted entry has no price feed
    cat, sid = row["cat"], row["id"]
    intraday = cat in INTRA_CATS or sid in ("D04", "D19")
    if yahoo.endswith(".BO") and intraday:
        return False  # BSE prices are about 15 minutes late
    if yahoo.endswith("-IV.NS") and not (cat in ("MA", "POS") or sid == "T16"):
        return False
    if intraday and (turnover is None or turnover < MIN_TURNOVER_CR):
        return False
    if "fund" in row["needs"] and not has_fund:
        return False
    return True


def ranks(symbols: list[str] | None = None, now: float | None = None) -> dict[str, dict]:
    """Per symbol: percentile ranks across the universe of 63- and 126-day return and 60-day volatility."""
    cutoff = (core.now_ist(now) - pd.Timedelta(days=420)).strftime("%Y-%m-%d")
    if symbols and len(symbols) <= 500:
        marks = ",".join("?" * len(symbols))
        found = core.rows(f"SELECT symbol, date, close FROM daily WHERE date>=? AND close IS NOT NULL AND symbol IN "
                          f"({marks})", cutoff, *symbols)
    else:
        found = core.rows("SELECT symbol, date, close FROM daily WHERE date>=? AND close IS NOT NULL", cutoff)
    if not found:
        return {}
    wide = pd.DataFrame(found).pivot(index="date", columns="symbol", values="close").sort_index()
    wide.index = pd.to_datetime(wide.index)
    if symbols:
        wide = wide[[s for s in symbols if s in wide.columns]]
    measures = {"ret63": wide / wide.shift(63) - 1, "ret126": wide / wide.shift(126) - 1,
                "vol60": (wide / wide.shift(1) - 1).rolling(60).std()}
    ranked = {name: frame.rank(axis=1, pct=True) for name, frame in measures.items()}
    return {s: {name: frame[s] for name, frame in ranked.items()} for s in wide.columns}


# ---------------------------------------------------------------------------
# 4. stop, target and holding time
# ---------------------------------------------------------------------------
def exit_kind(exit_id: str) -> str:
    return "WATCH" if exit_id == "WATCH" else exit_id.split("_")[1]


def _num(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def levels(exit_id: str, side: str, k: strategies.K, i: int, sid: str | None = None):
    """(stop, target, max_bars) for a signal on bar i. Entry is the close of that bar, R the entry-to-stop distance."""
    kind = exit_kind(exit_id)
    if kind == "WATCH":
        return None, None, None
    long = side in ("L", "long")
    c, lo, hi = float(k.c.iloc[i]), float(k.l.iloc[i]), float(k.h.iloc[i])
    a = _num(k.atr().iloc[i])
    if a is not None and a <= 0:
        a = None

    def pick(low_side, high_side):
        return low_side if long else high_side

    def span(mult):  # c -/+ mult * ATR
        return None if a is None else pick(c - mult * a, c + mult * a)

    stop, mult, maxb = None, None, None
    if kind in ("BTST", "INTRA", "SCALP"):
        m = 0.5 if kind == "SCALP" else 1.0
        near = span(m)
        stop = None if near is None else pick(max(lo, near), min(hi, near))
        mult, maxb = {"BTST": (None, 1), "INTRA": (2, 100000), "SCALP": (1.5, 10)}[kind]
    elif kind == "BO":
        stop, mult, maxb = None if a is None else pick(lo - 0.5 * a, hi + 0.5 * a), 2, 10
    elif kind == "MA":
        stop, mult, maxb = None if a is None else pick(lo - 0.25 * a, hi + 0.25 * a), 2, 15
    elif kind == "ZONE":
        zone = k.zone(ZONE_KIND[sid]) if sid in ZONE_KIND else None
        edge = None if zone is None else _num(zone["bottom" if long else "top"].iloc[i])
        if a is not None:
            stop = pick((edge if edge is not None else lo) - 0.25 * a, (edge if edge is not None else hi) + 0.25 * a)
        mult, maxb = 3, 20
    elif kind == "SWING":
        swing = _num(k.piv()["sl1" if long else "sh1"].iloc[i])
        far = span(2)
        if far is not None:
            stop = pick(max(swing, far) if swing is not None else far, min(swing, far) if swing is not None else far)
        mult, maxb = 2, 20
    elif kind == "POS":
        stop, mult, maxb = pick(c * 0.85, c * 1.15), None, 60
    if stop is not None and (stop >= c if long else stop <= c):
        stop = span(1)  # the signal bar's own extreme sits on the wrong side of the close
    if stop is None:
        return None, None, maxb
    if kind == "BTST":
        target = c * 1.02 if long else c * 0.98
    elif mult is None:
        target = None
    else:
        risk = abs(c - stop)
        target = c + mult * risk if long else c - mult * risk
    return round(stop, 2), None if target is None else round(target, 2), maxb


# ---------------------------------------------------------------------------
# 5. evaluating rules
# ---------------------------------------------------------------------------
def select(cats=None, tfs=None, ids=None, enabled_only: bool = True) -> list[dict]:
    st = state()
    return [r for r in spec()["strategies"].values()
            if (cats is None or r["cat"] in cats) and (tfs is None or r["tf"] in tfs)
            and (ids is None or r["id"] in ids) and (not enabled_only or st[r["id"]]["enabled"])]


def _evaluate(stock: dict, rows: list[dict], now: float, fund: dict | None, rank: dict | None,
              forming: bool = True) -> tuple[list[dict], bool]:
    """Run the rows that apply to this stock. Returns ([{row, k, series}], provisional)."""
    symbol = stock["symbol"]
    turnover = turnover_cr(symbol, now) if any(r["cat"] in INTRA_CATS or r["id"] in ("D04", "D19") for r in rows) \
        else None
    rows = [r for r in rows if applicable(stock, r, turnover, bool(fund))]
    if not rows:
        return [], False
    by_tf: dict[str, list[dict]] = {}
    for r in rows:
        by_tf.setdefault(r["tf"], []).append(r)
    store: dict = {}
    minute = None
    if any(t != "D" for t in by_tf) or any("ohlcv_i" in r["needs"] for r in by_tf.get("D", [])):
        minute = minute_frame(symbol, now)
        if len(minute) >= 20:
            strategies.K(minute, "1m", store, fund, rank)
    out, provisional = [], False
    for tf, group in by_tf.items():
        try:
            if tf == "D":
                frame, provisional = daily_frame(symbol, now, forming)
                if len(frame) < 30:
                    continue
                series_rank = {n: s.reindex(frame.index, method="ffill") for n, s in (rank or {}).items()}
                k = strategies.K(frame, "D", store, fund, series_rank)
            else:
                if minute is None or "1m" not in store:
                    continue
                frame = tf_frame(minute, tf)
                if len(frame) < 20:
                    continue
                k = strategies.K(frame, tf, store, fund, rank)
                store[tf] = k
            wanted = {r["dup_of"] if r["dup_of"] != "none" else r["id"] for r in group}
            found = strategies.evaluate(k, wanted)
        except Exception as error:  # one broken stock or rule must not stop the scan
            core.log(f"scan {symbol} {tf}: {type(error).__name__}: {error}")
            continue
        for r in group:
            series = found.get(r["dup_of"] if r["dup_of"] != "none" else r["id"])
            if series is not None:
                out.append({"row": r, "k": k, "series": series})
    return out, provisional


def _record(stock: dict, hit: dict, i: int, day: str, provisional: bool, now: float) -> dict | None:
    """Store one signal (once). Returns the signal when it is new."""
    row, k = hit["row"], hit["k"]
    side = "long" if row["side"] == "L" else "short"
    stop, target, _ = levels(row["exit"], row["side"], k, i, row["id"])
    bar = epoch(k.idx[i])
    key = f"{row['id']}:{stock['symbol']}:{day if k.tf == 'D' else int(bar)}"
    price = round(float(k.c.iloc[i]), 2)
    added = core.run(
        "INSERT OR IGNORE INTO signals (ts, day, symbol, strategy, cat, side, tf, bar_ts, price, stop, target, "
        "provisional, note, key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", now, day, stock["symbol"], row["id"],
        row["cat"], side, k.tf, bar, price, stop, target, int(provisional),
        "watch: no entry yet" if row["signal"] == "watch" else "", key).rowcount
    if not added:
        return None
    return {"key": key, "symbol": stock["symbol"], "strategy": row["id"], "name": row["name"], "cat": row["cat"],
            "side": side, "tf": k.tf, "price": price, "stop": stop, "target": target, "provisional": provisional}


def scan(cats=None, final: bool = False, now: float | None = None, tfs=None, ids=None, stocks=None,
         label: str | None = None) -> list[dict]:
    """Run the enabled rules on the last bar of every stock. Returns the new signals.
    final=True (after today's NSE price file) turns today's provisional daily signals final and drops the ones
    that no longer fire."""
    now = time.time() if now is None else now
    rows = select(cats, tfs, ids)
    if not rows:
        return []
    lock = _LOCKS["market" if stocks is not None else "watch"]
    with lock:
        starred = {sid for sid, s in state().items() if s["starred"]}
        fund = fundamentals()
        universe = stocks if stocks is not None else core.watch_symbols()
        rank = ranks([s["symbol"] for s in universe], now) if any(r["id"] in ("T17", "T19") for r in rows) else {}
        today = core.now_ist(now).strftime("%Y-%m-%d")
        new = []
        for stock in universe:
            try:
                hits, provisional = _evaluate(stock, rows, now, fund.get(stock["symbol"]), rank.get(stock["symbol"]))
                for hit in hits:
                    k, row = hit["k"], hit["row"]
                    i = len(k.idx) - 1
                    day = k.idx[i].strftime("%Y-%m-%d")
                    if k.tf != "D" and epoch(k.idx[i]) + (strategies.minutes(k.tf) * 2 + 2) * 60 < now:
                        continue  # a stale bar (market closed or feed down), not a live signal
                    key = f"{row['id']}:{stock['symbol']}:{day}"
                    if bool(hit["series"].iloc[i]):
                        found = _record(stock, hit, i, day, provisional, now)
                        if found:
                            new.append(found)
                            if row["id"] in starred:
                                engine.alert("sig:" + found["key"], stock["symbol"], "signal",
                                             f"{stock['symbol']} {row['name']} ({found['side']}) at {found['price']:g}")
                        elif final and k.tf == "D" and not provisional and day == today:
                            stop, target, _ = levels(row["exit"], row["side"], k, i, row["id"])
                            core.run("UPDATE signals SET provisional=0, price=?, stop=?, target=? WHERE key=? AND "
                                     "provisional=1", round(float(k.c.iloc[i]), 2), stop, target, key)
                    elif final and k.tf == "D" and not provisional and day == today:
                        core.run("DELETE FROM signals WHERE key=? AND provisional=1", key)
            except Exception as error:
                core.log(f"scan {stock['symbol']}: {type(error).__name__}: {error}")
        core.kv_set("scan_last" + (f"_{label}" if label else ""), {
            "at": now, "new": len(new), "final": final, "universe": label or ("market" if stocks is not None else "watchlist")})
        return new


def scan_market(now: float | None = None) -> list[dict]:
    """Daily rules on every NSE stock with a close of at least 50 and 20-day turnover of 5 crore. Needs bhav_deep."""
    day = core.one("SELECT MAX(date) AS d FROM daily")
    if not day or not day["d"]:
        return []
    found = core.rows(
        "SELECT symbol FROM daily WHERE symbol IN (SELECT symbol FROM daily WHERE date=? AND close>=50) "
        "GROUP BY symbol HAVING COUNT(*)>=200 AND AVG(CASE WHEN date>=? THEN close*volume END)>=?", day["d"],
        (core.now_ist(now) - pd.Timedelta(days=30)).strftime("%Y-%m-%d"), MIN_TURNOVER_CR * 1e7)
    reserved = {m["symbol"] for m in core.config()["markets"]}
    stocks = [{"symbol": r["symbol"], "name": r["symbol"], "nse": r["symbol"], "yahoo": r["symbol"] + ".NS",
               "match": []} for r in found if r["symbol"] not in reserved]
    return scan(DAILY_CATS, final=True, now=now, tfs={"D"}, stocks=stocks)


# ---------------------------------------------------------------------------
# 6. the schedule
# ---------------------------------------------------------------------------
def commodity_due(now: datetime, last: dict) -> bool:
    """Commodities trade around the clock, so their daily scan ignores NSE hours; every 30 minutes."""
    return bool(core.config().get("commodities")) and now.timestamp() - last.get("commodity", 0) >= 1795


def due_scans(now: datetime, last: dict, bhav_today: bool = False) -> list[str]:
    """Which scan jobs are due. `last` holds the last run time (or day) per job and is updated by the caller."""
    out = []
    if not core.trading_day(now):
        return out
    clock, t, today = (now.hour, now.minute), now.timestamp(), now.strftime("%Y-%m-%d")
    if (9, 16) <= clock <= (15, 30) and t - last.get("intraday", 0) >= 55:
        out.append("intraday")
    if (9, 16) <= clock <= (15, 30) and t - last.get("daily", 0) >= 295:
        out.append("daily")
    if (15, 0) <= clock <= (15, 25) and t - last.get("btst", 0) >= 55:
        out.append("btst")
    if (15, 36) <= clock < (18, 0) and last.get("snapshot") != today:
        out.append("snapshot")
    if clock >= (18, 0) and bhav_today and last.get("final") != today:
        out.append("final")
    return out


def run_job(job: str, now: float | None = None) -> list[dict]:
    daily_rest = DAILY_CATS - {"BTST", "STBT"}
    if job == "commodity":
        return scan(DAILY_CATS - {"BTST", "STBT", "POS"}, tfs={"D"}, stocks=core.commodities(), now=now,
                    label="commodities")
    if job == "intraday":
        return scan(INTRA_CATS | {"BOBD"}, tfs=INTRADAY_TFS, now=now)
    if job == "daily":
        return scan(daily_rest, tfs={"D"}, now=now)
    if job == "btst":
        return scan({"BTST", "STBT"}, tfs={"D"}, now=now)
    if job == "snapshot":
        return scan(DAILY_CATS, tfs={"D"}, now=now)
    if job == "final":
        found = scan(DAILY_CATS, tfs={"D"}, final=True, now=now)
        if core.config().get("market_scan") and core.kv_get("bhav_deep"):
            found += scan_market(now)
        return found
    raise KeyError(job)


def scan_loop(stop: threading.Event) -> None:
    last: dict = {}
    while not stop.is_set():
        try:
            now = core.now_ist()
            today = now.strftime("%Y-%m-%d")
            bhav = bool(core.one("SELECT 1 AS x FROM daily WHERE date=? AND prev_close IS NOT NULL LIMIT 1", today))
            for job in (["commodity"] if commodity_due(now, last) else []) + due_scans(now, last, bhav):
                last[job] = today if job in ("snapshot", "final") else time.time()
                run_job(job)
        except Exception as error:
            core.log(f"scan loop: {type(error).__name__}: {error}")
        stop.wait(30)


# ---------------------------------------------------------------------------
# 7. volume page
# ---------------------------------------------------------------------------
def volume_table(now: float | None = None) -> list[dict]:
    """One row per watchlist stock. The day shown is today, or the latest session with 1m bars.
    vr_adj compares today's volume so far with the usual volume for this time of day; the spike flag uses it
    while the session runs, and the plain ratio once it has ended."""
    now = time.time() if now is None else now
    clock = core.now_ist(now)
    quotes = {q["symbol"]: q for q in core.rows("SELECT * FROM quotes")}
    out = []
    for stock in core.watch_symbols():
        symbol = stock["symbol"]
        if not stock.get("yahoo") and not stock.get("nse"):
            continue
        quote = quotes.get(symbol, {})
        latest = core.one("SELECT MAX(ts) AS t FROM bars WHERE symbol=? AND tf='1m' AND ts>=?", symbol,
                          now - 7 * 86400)
        day = core.now_ist(latest["t"]).strftime("%Y-%m-%d") if latest and latest["t"] else None
        v_today = turnover = vwap = None
        if day:
            start = core.now_ist(latest["t"]).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            bars = core.rows("SELECT high, low, close, volume FROM bars WHERE symbol=? AND tf='1m' AND ts>=? AND "
                             "ts<? ORDER BY ts", symbol, start, start + 86400)
            v_today = sum(b["volume"] or 0 for b in bars)
            value = sum((b["close"] or 0) * (b["volume"] or 0) for b in bars)
            turnover = value / 1e7
            typical = sum(((b["high"] + b["low"] + b["close"]) / 3) * (b["volume"] or 0) for b in bars)
            vwap = typical / v_today if v_today else None
        else:
            last = core.one("SELECT date, close, volume FROM daily WHERE symbol=? AND volume IS NOT NULL ORDER BY "
                            "date DESC LIMIT 1", symbol)
            if last:
                day, v_today = last["date"], last["volume"]
                turnover = (last["close"] or 0) * v_today / 1e7
        prior = core.rows("SELECT volume FROM daily WHERE symbol=? AND date<? AND volume IS NOT NULL ORDER BY date "
                          "DESC LIMIT 20", symbol, day or clock.strftime("%Y-%m-%d"))
        va20 = sum(r["volume"] for r in prior) / len(prior) if len(prior) >= 5 else None
        live = day == clock.strftime("%Y-%m-%d") and core.market_open(clock)
        minutes = min(375, max(1, (clock.hour * 60 + clock.minute) - (9 * 60 + 15))) if live else 375
        vr = v_today / va20 if v_today is not None and va20 else None
        vr_adj = v_today / (va20 * minutes / 375) if v_today is not None and va20 else None
        deliv = core.rows("SELECT volume, delivery_pct FROM daily WHERE symbol=? AND delivery_pct IS NOT NULL AND "
                          "volume IS NOT NULL ORDER BY date DESC LIMIT 21", symbol)
        deliv_pct = deliv_qty = deliv_vr = None
        if deliv:
            deliv_pct = deliv[0]["delivery_pct"]
            deliv_qty = deliv[0]["volume"] * deliv_pct / 100
            older = [r["volume"] * r["delivery_pct"] / 100 for r in deliv[1:]]
            deliv_vr = deliv_qty / (sum(older) / len(older)) if len(older) >= 5 and sum(older) else None
        obv_up = None
        frame, _ = daily_frame(symbol, now, forming=False)
        if len(frame) >= 25:
            obv = ta.obv(frame["close"], frame["volume"])
            obv_up = bool(obv.iloc[-1] > ta.ema(obv, 20).iloc[-1])
        change = quote.get("change_pct")
        line = core.one("SELECT * FROM touchline WHERE symbol=? AND ts>=?", symbol, now - 15 * 60)
        buy_sell = None if not line or line["buy_qty"] is None or line["sell_qty"] is None else {
            "buy": line["buy_qty"], "sell": line["sell_qty"], "asof": line["ts"],
            "ratio": _r(line["buy_qty"] / line["sell_qty"]) if line["sell_qty"] else None}
        ratio = vr_adj if live else vr
        out.append({"symbol": symbol, "name": stock["name"], "price": quote.get("price"), "change_pct": change,
                    "day": day, "v_today": v_today, "va20": None if va20 is None else round(va20),
                    "vr": _r(vr), "vr_adj": _r(vr_adj), "turnover_cr": _r(turnover), "vwap": _r(vwap),
                    "delivery_pct": _r(deliv_pct, 1), "deliv_qty": None if deliv_qty is None else round(deliv_qty),
                    "deliv_vr": _r(deliv_vr), "obv_up": obv_up,
                    "spike": bool(ratio is not None and ratio >= 2 and change is not None and abs(change) >= 2),
                    "buy_sell": buy_sell})
    return out


def _r(x, digits: int = 2):
    x = _num(x)
    return None if x is None else round(x, digits)


# ---------------------------------------------------------------------------
# 8. chart data
# ---------------------------------------------------------------------------
def chart(symbol: str, tf: str = "D", now: float | None = None) -> dict:
    """Everything the stock page's SVG chart draws."""
    now = time.time() if now is None else now
    tf = tf if tf in ("D", "15m", "5m") else "D"
    empty = {"tf": tf, "bars": [], "ema20": [], "ema50": [], "hhv20": None, "llv20": None, "hhv63": None,
             "sh1": None, "sl1": None, "signals": [], "status": "No bars stored for this stock yet."}
    if tf == "D":
        frame, _ = daily_frame(symbol, now)
        keep = 120
    else:
        minute = minute_frame(symbol, now, forming=True)
        frame = tf_frame(minute, tf, forming=True) if len(minute) else minute
        keep = 150
    if len(frame) < 2:
        return empty
    k = strategies.K(frame, tf)
    tail = frame.index[-keep:]
    first = len(frame) - len(tail)
    piv = k.piv()

    def series(s):
        return [_r(v) for v in s.iloc[first:]]

    last_close = float(k.c.iloc[-1])
    h20, l20 = _r(ta.hhv(k.h, 20).iloc[-1]), _r(ta.llv(k.l, 20).iloc[-1])
    h63 = _r(ta.hhv(k.h, 63).iloc[-1]) if tf == "D" else None
    marks = core.rows("SELECT * FROM signals WHERE symbol=? AND tf=? AND bar_ts>=? ORDER BY bar_ts", symbol, tf,
                      epoch(tail[0]))
    names = {r["id"]: r["name"] for r in spec()["strategies"].values()}
    parts = [f"Close {last_close:g}"]
    if h20:
        gap = (last_close / h20 - 1) * 100
        parts[0] += f" is {abs(gap):.1f}% {'above' if gap > 0 else 'below'} the 20-bar high {h20:g}"
    if l20:
        parts.append(f"{(last_close / l20 - 1) * 100:.1f}% above the 20-bar low {l20:g}")
    return {"tf": tf,
            "bars": [{"t": epoch(t), "o": _r(r.open), "h": _r(r.high), "l": _r(r.low), "c": _r(r.close),
                      "v": _r(r.volume, 0)} for t, r in frame.iloc[first:].iterrows()],
            "ema20": series(k.ema(20)), "ema50": series(k.ema(50)), "hhv20": h20, "llv20": l20, "hhv63": h63,
            "sh1": _r(piv["sh1"].iloc[-1]), "sl1": _r(piv["sl1"].iloc[-1]),
            "signals": [{"t": m["bar_ts"], "id": m["strategy"], "side": m["side"], "name": names.get(m["strategy"], "")}
                        for m in marks],
            "status": ", ".join(parts) + "."}


# ---------------------------------------------------------------------------
# 9. backtest
# ---------------------------------------------------------------------------
def trade_cost(intraday: bool) -> float:
    """Round-trip cost in percent, slippage included. Delivery: STT 0.1% each way, stamp duty, exchange and GST fees, DP
    charge and about 0.05% slippage per side make roughly 0.3%. Intraday: STT 0.025% on the sell side plus fees and
    slippage make roughly 0.12%. Set `costs` in config.json to change them; double them to stress a result."""
    costs = core.config().get("costs", {})
    return float(costs.get("intraday_pct", 0.12) if intraday else costs.get("daily_pct", 0.3))


def _walk(row: dict, k: strategies.K, series: pd.Series, meta: list | None = None) -> list[float]:
    """Net percent result of every trade the rule would have taken (one position at a time).
    If `meta` is a list, the entry day of each trade is appended to it, in step with the results."""
    kind = exit_kind(row["exit"])
    if kind == "WATCH":
        return []
    long = row["side"] == "L"
    o, h, l, c = (x.to_numpy() for x in (k.o, k.h, k.l, k.c))
    n = len(c)
    intraday = k.intraday
    day = k.idx.normalize().to_numpy()
    clock = (k.idx.hour * 60 + k.idx.minute).to_numpy()
    width = strategies.minutes(k.tf) if intraday else 0
    cost = trade_cost(intraday)
    results, busy = [], -1
    for i in np.flatnonzero(series.to_numpy()):
        if i <= busy or i + 1 >= n or (intraday and day[i + 1] != day[i]):
            continue
        stop, target, max_bars = levels(row["exit"], row["side"], k, int(i), row["id"])
        if stop is None:
            continue
        entry = c[i] if kind == "BTST" else o[i + 1]
        last = min(n - 1, i + max_bars)
        price, end = None, None
        for j in range(i + 1, last + 1):
            if intraday and day[j] != day[i]:
                price, end = c[j - 1], j - 1
                break
            if long:
                gap_stop, gap_target = o[j] <= stop, target is not None and o[j] >= target
                hit_stop, hit_target = l[j] <= stop, target is not None and h[j] >= target
            else:
                gap_stop, gap_target = o[j] >= stop, target is not None and o[j] <= target
                hit_stop, hit_target = h[j] >= stop, target is not None and l[j] <= target
            if gap_stop or gap_target:
                price, end = o[j], j
            elif hit_stop:  # the stop wins a tie
                price, end = stop, j
            elif hit_target:
                price, end = target, j
            elif j == i + max_bars or (intraday and clock[j] + width >= SESSION_END):
                price, end = c[j], j
            if price is not None:
                end = j
                break
        if price is None:
            continue  # still open when the data ends
        sign = 1 if long else -1
        results.append(sign * (price / entry - 1) * 100 - cost)
        if meta is not None:
            meta.append(str(k.idx[i + 1].date()))
        busy = end
    return results


def _stats(trades: list[float]) -> dict:
    if not trades:
        return {"trades": 0, "win_pct": None, "avg_pct": None, "pf": None, "max_dd_pct": None}
    gains = sum(t for t in trades if t > 0)
    losses = -sum(t for t in trades if t < 0)
    curve = np.cumsum(trades)
    drawdown = float(np.max(np.maximum.accumulate(np.concatenate([[0], curve])) - np.concatenate([[0], curve])))
    return {"trades": len(trades), "win_pct": round(100 * sum(t > 0 for t in trades) / len(trades), 1),
            "avg_pct": round(float(np.mean(trades)), 3), "pf": round(gains / losses, 2) if losses else None,
            "max_dd_pct": round(drawdown, 2)}


def backtest(ids="all", now: float | None = None, stocks: list[dict] | None = None, trade_sink: dict | None = None,
             placebo: int = 0, seed: int = 7) -> list[dict]:
    """Replay every rule over the stored history, with costs, and save the result per strategy.
    Entry is the next bar's open (BTST and STBT enter at the signal close, as the exits spec says); the stop wins
    a tie; trades still open when the data ends are dropped. Daily rules use the stored daily bars. Intraday
    rules only have 7 days of 1m bars, so their results are a small sample."""
    now = time.time() if now is None else now
    rows = select(ids=None if ids == "all" else set(ids if isinstance(ids, (list, set, tuple)) else [ids]),
                  enabled_only=False)
    fund = fundamentals()
    universe = stocks if stocks is not None else core.watch_symbols()
    rank = ranks([s["symbol"] for s in universe], now) if any(r["id"] in ("T17", "T19") for r in rows) else {}
    trades: dict[str, list[float]] = {r["id"]: [] for r in rows}
    rng = np.random.default_rng(seed)
    null: dict[str, list[list[float]]] = {r["id"]: [[0.0, 0] for _ in range(placebo)] for r in rows}
    for stock in universe:
        hits, _ = _evaluate(stock, rows, now, fund.get(stock["symbol"]), rank.get(stock["symbol"]), forming=False)
        for hit in hits:
            meta: list[str] = []
            result = _walk(hit["row"], hit["k"], hit["series"], meta)
            trades[hit["row"]["id"]] += result
            if trade_sink is not None:
                trade_sink.setdefault(hit["row"]["id"], []).extend(
                    (stock["symbol"], day, r) for day, r in zip(meta, result))
            signals = int(hit["series"].sum())
            if placebo and signals:  # the same number of entries on random days of the same stock, same exit rule
                size = len(hit["series"])
                for b in range(placebo):
                    fake = np.zeros(size, dtype=bool)
                    fake[rng.choice(np.arange(min(30, size - 2), size - 1), size=min(signals, size - 31), replace=False)] = True
                    drawn = _walk(hit["row"], hit["k"], pd.Series(fake, index=hit["series"].index))
                    null[hit["row"]["id"]][b][0] += sum(drawn)
                    null[hit["row"]["id"]][b][1] += len(drawn)
    if trade_sink is not None and placebo:
        trade_sink["_placebo"] = {sid: [s / n for s, n in draws if n] for sid, draws in null.items()}
    out = []
    for r in rows:
        stats = _stats(trades[r["id"]])
        notes = []
        if r["tf"] != "D":
            notes.append("small sample: 7 days of 1m bars")
        elif stats["trades"] < 30:
            notes.append("small sample")
        if "fund" in r["needs"]:
            notes.append("uses today's fundamentals for the whole history")
        if not stats["trades"]:
            notes.append("no trades in the stored history")
        out.append({"strategy": r["id"], "ran": now, **stats, "note": "; ".join(notes)})
        core.run("INSERT OR REPLACE INTO backtests (strategy, ran, trades, win_pct, avg_pct, pf, max_dd_pct, note) "
                 "VALUES (?,?,?,?,?,?,?,?)", r["id"], now, stats["trades"], stats["win_pct"], stats["avg_pct"],
                 stats["pf"], stats["max_dd_pct"], out[-1]["note"])
    return out


def prune(min_trades: int = 30, now: float | None = None) -> list[dict]:
    """Switch off every enabled strategy whose saved backtest has at least min_trades trades, a negative average
    return after costs and a profit factor below 1. Only daily-bar strategies are judged: an intraday backtest has
    a few days of 1m bars, so its trades are too clustered to prove anything. Starred strategies and ones with a
    smaller sample are left alone, and a strategy you switch back on stays on until the next prune. Returns what was
    switched off."""
    now = time.time() if now is None else now
    st = state()
    off = []
    for r in core.rows("SELECT * FROM backtests WHERE trades >= ? AND avg_pct < 0 AND (pf IS NULL OR pf < 1)",
                       min_trades):
        cur = st.get(r["strategy"])
        if cur and cur["enabled"] and not cur["starred"] and spec()["strategies"][r["strategy"]]["tf"] == "D":
            core.run("INSERT OR REPLACE INTO strategy_state (id, enabled, starred, updated) VALUES (?,?,?,?)",
                     r["strategy"], 0, 0, now)
            off.append({"strategy": r["strategy"], "trades": r["trades"], "avg_pct": r["avg_pct"], "pf": r["pf"]})
    return off


# ---------------------------------------------------------------------------
# 10. fundamentals CSV import (screener.in export)
# ---------------------------------------------------------------------------
# Most specific first: a column is given to the first field whose keyword it contains.
FUND_COLUMNS = [
    ("roce_prev", ("roce prev", "roce 1yr", "roce 1 yr", "roce preceding")),
    ("roce_avg3", ("average roce 3", "avg roce 3", "roce 3yr", "roce 3 yr", "roce 3y")),
    ("industry_pe", ("industry pe",)),
    ("eps_g5", ("eps growth 5", "eps cagr 5")),
    ("eps_g3", ("eps growth 3", "eps cagr 3")),
    ("eps_g1", ("eps growth 1", "eps var", "eps growth")),
    ("sales_g3", ("sales growth 3", "sales cagr 3")),
    ("eps_up3", ("eps up 3", "eps_up3")),
    ("eps_down2", ("eps down 2", "eps_down2")),
    ("peg", ("peg",)),
    ("de", ("debt to equity", "debt / eq", "debt/eq", "debt eq", "debt to eq")),
    ("roe", ("return on equity", "roe")),
    ("roce", ("roce", "return on capital")),
    ("opm", ("opm",)),
    ("mcap_cr", ("mar cap", "market cap", "mcap")),
    ("pe", ("p/e", "price to earning")),
]
SYMBOL_COLUMNS = ("nse code", "nse symbol", "symbol", "ticker", "name", "company")


def _plain(value) -> float | None:
    return _num(re.sub(r"[,\s₹%]", "", str(value)))


def store_yahoo_fundamentals(symbol: str, values: dict) -> bool:
    """The few fundamentals Yahoo gives (ROE, debt to equity, P/E, OPM, market value, PEG). A screener.in import is
    better, so a stock that has one is left alone."""
    clean = {k: v for k, v in values.items() if v is not None}
    row = core.one("SELECT data FROM fundamentals WHERE symbol=?", symbol)
    if not clean or (row and json.loads(row["data"]).get("_src") != "yahoo"):
        return False
    core.run("INSERT OR REPLACE INTO fundamentals (symbol, data, updated) VALUES (?,?,?)", symbol,
             json.dumps({**clean, "_src": "yahoo"}), time.time())
    return True


def import_fundamentals(table: list[list[str]]) -> int:
    """Rows of a screener.in export: a header naming a stock (NSE code, symbol or name) and any of the metrics.
    Only stocks on the watchlist are kept. Returns the number of stocks stored."""
    from . import sources
    stocks = core.watch_symbols()
    codes = {s["nse"]: s["symbol"] for s in stocks if s["nse"]} | {s["symbol"]: s["symbol"] for s in stocks}
    for position, header in enumerate(table):
        heads = [str(c).strip().lower() for c in header]
        symbol_col = next((heads.index(w) for w in SYMBOL_COLUMNS if w in heads), None)
        if symbol_col is None:
            symbol_col = next((n for n, c in enumerate(heads) if any(w in c for w in SYMBOL_COLUMNS[:3])), None)
        if symbol_col is None:
            continue
        taken, columns = {symbol_col}, {}
        for field, words in FUND_COLUMNS:
            for n, cell in enumerate(heads):
                if n not in taken and any(w in cell for w in words) and (field != "pe" or "peg" not in cell):
                    columns[field] = n
                    taken.add(n)
                    break
        if columns:
            break
    else:
        return 0
    count = 0
    for row in table[position + 1:]:
        if len(row) <= symbol_col:
            continue
        cell = str(row[symbol_col]).strip()
        symbol = codes.get(cell.upper()) or sources.match_company(cell, stocks)
        if not symbol:
            continue
        data = {}
        for field, n in columns.items():
            if n < len(row) and (value := _plain(row[n])) is not None:
                data[field] = value
        if data:
            core.run("INSERT OR REPLACE INTO fundamentals (symbol, data, updated) VALUES (?,?,?)", symbol,
                     json.dumps(data), time.time())
            count += 1
    return count
