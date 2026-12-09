"""Forward-score every final signal against what the market did next: an honest live track record per strategy.

Entry is the open of the next bar after the signal bar. A stop wins a tie when one bar touches both levels; a gap
through a level fills at that bar's open. Net return deducts the round-trip cost from config "costs"."""
import math
import time
from datetime import datetime

from . import core

SCHEMA_SQL = ("CREATE TABLE IF NOT EXISTS signal_outcomes (signal_id INTEGER PRIMARY KEY, outcome TEXT, "
              "exit_price REAL, ret_pct REAL, bars INTEGER, closed REAL, scored REAL)")

SWING_BARS = 10          # daily signals run at most this many trading days
VOID_AFTER = 20 * 86400  # a signal this old with no data after it is written off
SESSION_CLOSE = 15.5 * 3600  # seconds after India midnight
COUNTED = ("target", "stop", "timeout")
OVERNIGHT_CATS = ("BTST", "STBT")


def _ensure() -> None:
    """Create the outcomes table on first use (kept out of core.SCHEMA)."""
    core.db().execute(SCHEMA_SQL)


def _midnight(day: str) -> float:
    """Epoch seconds of 00:00 India time on a YYYY-MM-DD date."""
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=core.IST).timestamp()


def _tf_minutes(tf: str) -> int:
    """'5m' -> 5, '1h' -> 60; unknown labels count as one minute."""
    try:
        text = str(tf).strip().lower()
        return int(text[:-1]) * (60 if text.endswith("h") else 1)
    except (ValueError, TypeError):
        return 1


def _cost(intraday: bool) -> float:
    """Round-trip cost in percent, slippage included."""
    costs = core.config().get("costs", {})
    return float(costs.get("intraday_pct", 0.12) if intraday else costs.get("daily_pct", 0.3))


def _walk(side: str, stop: float, target: float, bars: list[tuple]) -> tuple[int, str, float] | None:
    """First stop/target hit in (open, high, low, close) bars: (index, 'stop'|'target', fill price) or None.
    Stop is checked first, so it wins when one bar touches both; a gap past a level fills at the open."""
    for i, (o, h, lo, _c) in enumerate(bars):
        if side == "long":
            if o <= stop:
                return i, "stop", o
            if lo <= stop:
                return i, "stop", stop
            if o >= target:
                return i, "target", o
            if h >= target:
                return i, "target", target
        else:
            if o >= stop:
                return i, "stop", o
            if h >= stop:
                return i, "stop", stop
            if o <= target:
                return i, "target", o
            if lo <= target:
                return i, "target", target
    return None


def _resolve(sig: dict, now: float) -> dict | None:
    """Outcome fields for one signal, or None when it cannot be decided yet."""
    daily = sig["tf"] == "D"
    side = sig["side"]
    if daily:
        found = core.rows("SELECT date, open, high, low, close FROM daily WHERE symbol=? AND date>? AND open IS NOT NULL "
                          "AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL ORDER BY date LIMIT ?",
                          sig["symbol"], sig["day"], 1 if sig["cat"] in OVERNIGHT_CATS else SWING_BARS)
        horizon = 1 if sig["cat"] in OVERNIGHT_CATS else SWING_BARS
        bars = [(r["open"], r["high"], r["low"], r["close"]) for r in found]
        stamps = [_midnight(r["date"]) + SESSION_CLOSE for r in found]
        final = len(bars) >= horizon
    else:
        start = sig["bar_ts"] + _tf_minutes(sig["tf"]) * 60  # first minute after the signal bar closed
        end = _midnight(sig["day"]) + SESSION_CLOSE
        found = core.rows("SELECT ts, open, high, low, close FROM bars WHERE symbol=? AND tf='1m' AND ts>=? AND ts<? "
                          "AND open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL "
                          "ORDER BY ts", sig["symbol"], start, end)
        bars = [(r["open"], r["high"], r["low"], r["close"]) for r in found]
        stamps = [r["ts"] + 60 for r in found]
        final = now >= end
    if not bars:
        return {"outcome": "void"} if now - sig["ts"] > VOID_AFTER else None
    entry = bars[0][0]
    if not entry or entry <= 0:
        return None
    hit = _walk(side, sig["stop"], sig["target"], bars)
    if hit:
        i, outcome, price = hit
    elif final:
        i, outcome, price = len(bars) - 1, "timeout", bars[-1][3]
    else:
        return None
    sign = 1 if side == "long" else -1
    net = sign * (price / entry - 1) * 100 - _cost(not daily)
    return {"outcome": outcome, "exit_price": price, "ret_pct": round(net, 4), "bars": i + 1, "closed": stamps[i]}


def score(now: float | None = None) -> int:
    """Score every final signal that has no outcome yet and enough later bars. Returns how many were newly scored."""
    _ensure()
    now = time.time() if now is None else float(now)
    pending = core.rows("SELECT s.* FROM signals s LEFT JOIN signal_outcomes o ON o.signal_id = s.id "
                        "WHERE s.provisional = 0 AND o.signal_id IS NULL AND s.ts <= ? AND s.side IN ('long','short') "
                        "AND s.stop IS NOT NULL AND s.target IS NOT NULL ORDER BY s.id", now)
    done = 0
    for sig in pending:
        try:
            result = _resolve(sig, now)
        except Exception as error:  # one odd row must not stop the rest
            core.log(f"outcomes {sig['id']}: {type(error).__name__}: {error}")
            continue
        if result is None:
            continue
        core.run("INSERT OR IGNORE INTO signal_outcomes (signal_id, outcome, exit_price, ret_pct, bars, closed, scored) "
                 "VALUES (?,?,?,?,?,?,?)", sig["id"], result["outcome"], result.get("exit_price"),
                 result.get("ret_pct"), result.get("bars"), result.get("closed"), now)
        done += 1
    return done


def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval of a win rate, in percent (0, 0 when there are no trades)."""
    if n <= 0:
        return 0.0, 0.0
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half) * 100, min(1.0, centre + half) * 100


def live_record(strategy: str | None = None, now: float | None = None) -> dict[str, dict]:
    """Live track record per strategy id from scored outcomes (void ones excluded). A win is a positive net return.
    With `now`, only trades that closed by then count."""
    _ensure()
    sql = ("SELECT s.strategy, s.day, o.ret_pct FROM signal_outcomes o JOIN signals s ON s.id = o.signal_id "
           "WHERE o.outcome IN ('target','stop','timeout') AND o.ret_pct IS NOT NULL")
    args: list = []
    if strategy is not None:
        sql += " AND s.strategy = ?"
        args.append(strategy)
    if now is not None:
        sql += " AND o.closed <= ?"
        args.append(float(now))
    grouped: dict[str, list[dict]] = {}
    for r in core.rows(sql + " ORDER BY s.day", *args):
        grouped.setdefault(r["strategy"], []).append(r)
    out = {}
    for sid, trades in grouped.items():
        n = len(trades)
        wins = sum(1 for t in trades if t["ret_pct"] > 0)
        total = sum(t["ret_pct"] for t in trades)
        low, high = wilson(wins, n)
        out[sid] = {"n": n, "wins": wins, "win_pct": round(wins / n * 100, 2), "avg_pct": round(total / n, 4),
                    "sum_pct": round(total, 4), "first_day": trades[0]["day"], "last_day": trades[-1]["day"],
                    "wilson_low": round(low, 2), "wilson_high": round(high, 2)}
    return out
