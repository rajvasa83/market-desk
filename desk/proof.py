"""Proof: how much of a strategy's or forecaster's record can be believed.

Nobody can predict markets perfectly. What can be done is to show, for every rule and every forecast, how many trades or
calls it is based on, how uncertain the result is, whether it beats random entry on the same stocks, whether it still works
on the most recent data it was not tuned on, and how many rules were tried in total (the more tried, the more look
lucky). Everything here is computed from stored trades and forecasts; nothing is estimated by a model."""
import json
import math
import time

import numpy as np

from . import core, scanner

SCHEMA_SQL = "CREATE TABLE IF NOT EXISTS proof (strategy TEXT PRIMARY KEY, ran REAL, data TEXT)"
MIN_TRADES = 30
HOLDOUT = 0.3  # the most recent 30% of each rule's trades are judged separately


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """95% interval for a hit rate, in percent. A 70% win rate from 10 trades is nearly meaningless; this shows that."""
    if n <= 0:
        return None, None
    p = wins / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round(100 * (centre - spread), 1), round(100 * (centre + spread), 1)


def t_stat(returns: list[float]) -> float | None:
    n = len(returns)
    if n < 2:
        return None
    sd = float(np.std(returns, ddof=1))
    return float(np.mean(returns)) / (sd / math.sqrt(n)) if sd else None


def p_value(t: float | None) -> float | None:
    """One-sided: chance of an average this good if the rule had no edge (normal approximation, fine for n over 30)."""
    return None if t is None else 1 - _phi(t)


def bootstrap_mean_ci(returns: list[float], draws: int = 1000, block: int = 5, seed: int = 11) -> tuple[float, float] | None:
    """Stationary bootstrap (random-length blocks keep streaks together) 90% interval for the average trade."""
    n = len(returns)
    if n < 10:
        return None
    rng = np.random.default_rng(seed)
    data = np.asarray(returns)
    means = np.empty(draws)
    for d in range(draws):
        picked, i = [], int(rng.integers(n))
        while len(picked) < n:
            picked.append(data[i % n])
            i = int(rng.integers(n)) if rng.random() < 1 / block else i + 1
        means[d] = np.mean(picked)
    return round(float(np.percentile(means, 5)), 3), round(float(np.percentile(means, 95)), 3)


def benjamini_hochberg(p_values: dict[str, float], q: float = 0.05) -> set[str]:
    """Rules still significant after allowing for how many were tested (false discovery rate q)."""
    ranked = sorted(p_values.items(), key=lambda kv: kv[1])
    cutoff = 0
    for i, (_, p) in enumerate(ranked, 1):
        if p <= q * i / len(ranked):
            cutoff = i
    return {name for name, _ in ranked[:cutoff]}


def stats(trades: list[tuple[str, str, float]], extra_cost: float = 0.0) -> dict:
    """Numbers for one rule from its trades [(symbol, entry day, net percent)]."""
    trades = sorted(trades, key=lambda t: t[1])
    r = [t[2] for t in trades]
    n = len(r)
    if not n:
        return {"n": 0}
    wins = sum(x > 0 for x in r)
    gains, losses = sum(x for x in r if x > 0), -sum(x for x in r if x < 0)
    t = t_stat(r)
    low, high = wilson(wins, n)
    cut = int(n * (1 - HOLDOUT))
    recent = r[cut:] if n >= 20 else []
    return {"n": n, "stocks": len({t[0] for t in trades}), "win_pct": round(100 * wins / n, 1), "win_low": low,
            "win_high": high, "avg_pct": round(float(np.mean(r)), 3), "t": None if t is None else round(t, 2),
            "p": p_value(t), "boot": bootstrap_mean_ci(r) if n >= MIN_TRADES else None,
            "pf": round(min(gains / losses, 99), 2) if losses else None,
            "stress_avg_pct": round(float(np.mean(r)) - extra_cost, 3),  # the same trades with costs doubled
            "recent_n": len(recent), "recent_avg_pct": round(float(np.mean(recent)), 3) if recent else None,
            "first_day": trades[0][1], "last_day": trades[-1][1]}


def verdict(s: dict, passed: bool, placebo_p: float | None) -> tuple[str, str]:
    """A plain label and the reason for it. 'Proven' is a high bar on purpose."""
    if s["n"] < MIN_TRADES:
        return "Too few trades", f"only {s['n']} trades; at least {MIN_TRADES} are needed before any result means anything"
    if s["avg_pct"] <= 0:
        return "Loses money", "negative average after costs"
    lucky = []
    if not passed:
        lucky.append("does not survive allowing for how many rules were tested")
    if placebo_p is None or placebo_p >= 0.05:
        lucky.append("not clearly better than random entry on the same stocks")
    if s["recent_avg_pct"] is None or s["recent_avg_pct"] <= 0:
        lucky.append("not profitable on the most recent trades")
    if s["boot"] and s["boot"][0] <= 0:
        lucky.append("the average could easily be zero")
    if s["stress_avg_pct"] <= 0:
        lucky.append("turns negative if costs double")
    if not lucky:
        return "Proven edge", "passes every luck check so far (still a record on past data, not a promise)"
    if s["t"] is not None and s["t"] >= 2 and s["recent_avg_pct"] and s["recent_avg_pct"] > 0:
        return "Promising", "; ".join(lucky)
    return "Looks like luck", "; ".join(lucky)


def liquid_stocks(top_n: int = 300) -> list[dict]:
    """The most traded NSE stocks with a year or more of daily bars: where the rules can be tested on many names."""
    day = core.one("SELECT MAX(date) AS d FROM daily")
    if not day or not day["d"]:
        return []
    found = core.rows(
        "SELECT symbol FROM daily WHERE symbol IN (SELECT symbol FROM daily WHERE date=? AND close>=50) "
        "GROUP BY symbol HAVING COUNT(*)>=60 ORDER BY AVG(close*volume) DESC LIMIT ?", day["d"], top_n)
    reserved = {m["symbol"] for m in core.config()["markets"]}
    return [{"symbol": r["symbol"], "name": r["symbol"], "nse": r["symbol"], "yahoo": r["symbol"] + ".NS", "match": []}
            for r in found if r["symbol"] not in reserved]


def ensure_history(stocks: list[dict], days: int = 200) -> int:
    """NSE's archive only reaches back about four months, so stocks with less than `days` bars get two years from Yahoo
    (it never overwrites NSE rows). In batches of 100 tickers."""
    from . import sources
    short = [s for s in stocks if (core.one("SELECT COUNT(*) AS n FROM daily WHERE symbol=?", s["symbol"]) or {"n": 0})["n"] < days]
    added = 0
    for i in range(0, len(short), 100):
        try:
            added += sources.history_backfill(short[i:i + 100])
        except Exception as error:  # a Yahoo hiccup must not stop the whole test
            core.log(f"proof history batch {i}: {type(error).__name__}: {error}")
    return added


def run(ids="all", top_n: int = 300, placebo: int = 100, now: float | None = None) -> dict:
    """Back-test every rule on the watchlist plus the most traded stocks, then judge each result. Slow (minutes); a job, not a page."""
    now = time.time() if now is None else now
    core.db().execute(SCHEMA_SQL)
    seen, universe = set(), []
    for stock in core.watch_symbols() + liquid_stocks(top_n):
        if stock["symbol"] not in seen:
            seen.add(stock["symbol"])
            universe.append(stock)
    ensure_history(universe)
    sink: dict = {}
    scanner.backtest(ids, now, stocks=universe, trade_sink=sink, placebo=placebo)
    null = sink.pop("_placebo", {})
    extra = scanner.trade_cost(False)
    results = {sid: stats(trades, extra) for sid, trades in sink.items()}
    judged = {sid: s["p"] for sid, s in results.items() if s["n"] >= MIN_TRADES and s["p"] is not None}
    survivors = benjamini_hochberg(judged)
    tried = len(results)
    for sid, s in results.items():
        draws = null.get(sid, [])
        s["placebo_p"] = round((1 + sum(d >= s.get("avg_pct", 0) for d in draws)) / (1 + len(draws)), 3) if draws and s["n"] else None
        s["verdict"], s["why"] = verdict(s, sid in survivors, s["placebo_p"]) if s["n"] else ("No trades", "no trades in the stored history")
        s["p"] = None if s.get("p") is None else round(s["p"], 4)
        core.run("INSERT OR REPLACE INTO proof (strategy, ran, data) VALUES (?,?,?)", sid, now, json.dumps(s))
    summary = {"ran": now, "stocks": len(universe), "rules_tested": tried, "placebo_draws": placebo,
               "expected_lucky_winners": round(0.05 * tried, 1),
               "survived_multiple_testing": len(survivors),
               "verdicts": {v: sum(s.get("verdict") == v for s in results.values())
                            for v in ("Proven edge", "Promising", "Looks like luck", "Loses money", "Too few trades", "No trades")},
               "costs": {"daily_pct": scanner.trade_cost(False), "intraday_pct": scanner.trade_cost(True)}}
    core.kv_set("proof_summary", summary)
    return summary


def saved() -> dict[str, dict]:
    core.db().execute(SCHEMA_SQL)
    return {r["strategy"]: json.loads(r["data"]) for r in core.rows("SELECT strategy, data FROM proof")}


# ----------------------------------------------------------------- forecasts (Claude's predictions)
def forecast_report() -> dict:
    """How good Claude's scored predictions are, and whether the confidence it states can be trusted."""
    done = core.rows("SELECT confidence, status FROM predictions WHERE status IN ('right','wrong')")
    n = len(done)
    if not n:
        return {"n": 0, "note": "No prediction has come due yet. Scores appear after the first ones are checked against real closes."}
    p = np.array([d["confidence"] for d in done], dtype=float)
    o = np.array([1.0 if d["status"] == "right" else 0.0 for d in done])
    base = float(o.mean())
    brier = float(np.mean((p - o) ** 2))
    reference = base * (1 - base)  # always saying the base rate
    clipped = np.clip(p, 0.01, 0.99)
    log_loss = float(-np.mean(o * np.log(clipped) + (1 - o) * np.log(1 - clipped)))
    low, high = wilson(int(o.sum()), n)
    bands = []
    for lo, hi in ((0.5, 0.65), (0.65, 0.8), (0.8, 1.01)):
        pick = (p >= lo) & (p < hi)
        if pick.any():
            k = int(o[pick].sum())
            bl, bh = wilson(k, int(pick.sum()))
            bands.append({"claimed": f"{int(lo * 100)}-{min(int(hi * 100), 99)}%", "n": int(pick.sum()),
                          "said_pct": round(100 * float(p[pick].mean())), "came_true_pct": round(100 * k / int(pick.sum())),
                          "low": bl, "high": bh})
    prior = 20  # pull the shown confidence toward the base rate until there is enough evidence
    shrunk = (float(p.mean()) * prior * 0 + (o.sum() + 0.5 * prior)) / (n + prior)
    return {"n": n, "right": int(o.sum()), "hit_pct": round(100 * float(o.mean()), 1), "hit_low": low, "hit_high": high,
            "brier": round(brier, 3), "brier_reference": round(reference, 3),
            "skill": round(1 - brier / reference, 3) if reference else None, "log_loss": round(log_loss, 3),
            "bands": bands, "believable_hit_pct": round(100 * shrunk, 1),
            "note": (f"Only {n} predictions scored: too few to say anything yet. At least 30 are needed." if n < 30 else
                     "Skill above 0 means better than always guessing the base rate.")}
