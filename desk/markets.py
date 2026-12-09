"""Sectors, industries, themes and top movers from NSE's own end-of-day files. Plain arithmetic, no Claude usage.

Index returns come from the index closing files (`index_daily`). Stock returns come from the NSE price file already in
`daily`. NSE does NOT adjust PREV_CLOSE for splits and bonuses (checked on real files: JSWDULUX 22 Oct 2026 closed 302.2
against a PREV_CLOSE of 2994.8), so a daily change is only trusted when it looks like a price move; a one-day factor
that matches a standard split or bonus ratio is divided by that ratio, and an unexplained collapse excludes the stock
from the periods that contain the day.
"""
import math

import numpy as np
import pandas as pd

from . import core

PERIODS = {"1d": 1, "1w": 5, "2w": 10, "1m": 21}  # sessions
BENCH = "Nifty 50"
TOP = 20
DOWN_RATIOS = [1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6, 1 / 8, 1 / 10, 1 / 20, 1 / 25, 1 / 50, 1 / 100, 2 / 3, 2 / 5, 3 / 5]
UP_RATIOS = [2, 3, 4, 5, 10]
SNAP_TOLERANCE = 0.12
_CACHE: dict = {"key": None, "value": None}


def _r(x, digits: int = 2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, digits) if math.isfinite(x) else None


# ---------------------------------------------------------------------------
# splits and bonuses
# ---------------------------------------------------------------------------
def snap(factor: float) -> tuple[str, float]:
    """Classify a one-day price factor (close / prev_close): ('ok', 1) a normal move, ('split', ratio) a standard
    split or bonus ratio that explains it, ('unclear', 0) a collapse nothing explains."""
    if 0.7 <= factor <= 1.9:
        return "ok", 1.0
    ratios = DOWN_RATIOS if factor < 0.7 else UP_RATIOS
    best = min(ratios, key=lambda r: abs(math.log(factor / r)))
    if abs(factor / best - 1) <= SNAP_TOLERANCE:
        return "split", best
    return ("unclear", 0.0) if factor < 0.7 else ("ok", 1.0)  # a jump of 90% or more is taken as a real move


def _adjusted_factors(factor: pd.DataFrame):
    arr = factor.to_numpy(dtype=float, copy=True)
    split, unclear = np.zeros(arr.shape, bool), np.zeros(arr.shape, bool)
    with np.errstate(invalid="ignore"):
        hits = np.argwhere((arr < 0.7) | (arr > 1.9))
    for i, j in hits:
        kind, ratio = snap(arr[i, j])
        if kind == "split":
            arr[i, j] /= ratio
            split[i, j] = True
        elif kind == "unclear":
            unclear[i, j] = True
    return arr, split, unclear


# ---------------------------------------------------------------------------
# stock returns
# ---------------------------------------------------------------------------
def returns(now: float | None = None) -> dict | None:
    """Per stock over the last 22 sessions: return for each period, price, turnover, delivery %, volume against the
    previous 20 sessions, and a corporate-action flag. None when fewer than two sessions are stored."""
    since = (core.now_ist(now) - pd.Timedelta(days=70)).strftime("%Y-%m-%d")
    today = core.now_ist(now).strftime("%Y-%m-%d")
    counts = core.rows("SELECT date, COUNT(*) AS n FROM daily WHERE date >= ? AND date <= ? GROUP BY date ORDER BY date",
                       since, today)
    if not counts:
        return None
    top = max(c["n"] for c in counts)
    sessions = [c["date"] for c in counts if c["n"] >= 0.5 * top][-(max(PERIODS.values()) + 1):]
    if len(sessions) < 2:
        return None
    sig = core.one("SELECT COUNT(*) AS n, SUM(close) AS c, SUM(COALESCE(prev_close, 0)) AS p, SUM(COALESCE(volume, 0)) "
                   "AS v FROM daily WHERE date >= ? AND date <= ?", sessions[0], sessions[-1])
    key = (tuple(sessions), tuple(sig.values()))
    if _CACHE["key"] == key:
        return _CACHE["value"]
    found = pd.DataFrame(core.rows("SELECT symbol, date, close, prev_close, volume, delivery_pct FROM daily WHERE "
                                   "date >= ? AND date <= ? AND close IS NOT NULL", sessions[0], sessions[-1]))
    found = found[found["date"].isin(sessions)]

    def grid(col):
        return found.pivot(index="date", columns="symbol", values=col).reindex(sessions)

    close, prev, volume, delivery = grid("close"), grid("prev_close"), grid("volume"), grid("delivery_pct")
    present = close.notna()
    factor = close / prev.where(prev.notna(), close.shift(1))
    adjusted, split, unclear = _adjusted_factors(factor)
    bad = pd.DataFrame(unclear, factor.index, factor.columns) | (present & factor.isna())
    chain = pd.DataFrame(np.nan_to_num(adjusted, nan=1.0), factor.index, factor.columns)
    split = pd.DataFrame(split, factor.index, factor.columns)
    unclear = pd.DataFrame(unclear, factor.index, factor.columns)
    size = len(sessions)
    frame = pd.DataFrame(index=close.columns)
    for name, n in PERIODS.items():
        if size < n + 1:
            frame["ret_" + name] = np.nan
            continue
        ok = present.iloc[-1] & ~bad.iloc[-n:].any() & present.iloc[:size - n].any()
        frame["ret_" + name] = ((chain.iloc[-n:].prod() - 1) * 100).where(ok)
    latest = volume.iloc[-1]
    prior = volume.iloc[max(0, size - 21):size - 1]
    usual = prior.mean().where(prior.count() >= 5)
    recent = slice(max(0, size - 21), size)
    flagged = split.iloc[recent].any() | unclear.iloc[recent].any()
    frame["price"] = close.iloc[-1]
    frame["turnover_cr"] = close.iloc[-1] * latest / 1e7  # close x volume: close to the exchange's traded value
    frame["delivery_pct"] = delivery.iloc[-1]
    frame["vol_x"] = (latest / usual.replace(0, np.nan)).where(~flagged)
    frame["ca"] = np.where(unclear.iloc[recent].any(), "unclear", np.where(split.iloc[recent].any(), "split", ""))
    frame = frame[present.iloc[-1]]
    value = {"asof": sessions[-1], "sessions": sessions, "frame": frame,
             "adjusted": int((frame["ca"] == "split").sum()), "unclear": int((frame["ca"] == "unclear").sum())}
    _CACHE["key"], _CACHE["value"] = key, value
    return value


# ---------------------------------------------------------------------------
# who is in which list
# ---------------------------------------------------------------------------
def aliases() -> dict[str, str]:
    return {s["nse"]: s["symbol"] for s in core.watch_symbols() if s["nse"]}


def members(kind: str = "tm") -> pd.DataFrame:
    """Desk symbol -> name, industry. 'tm' is the 751 Nifty Total Market companies, 'all' every NSE equity share."""
    found = core.rows("SELECT symbol, name, industry, tm FROM universe" + (" WHERE tm = 1" if kind == "tm" else ""))
    if not found:
        return pd.DataFrame(columns=["name", "industry", "tm"])
    out = pd.DataFrame(found)
    known = aliases()
    out["desk"] = out["symbol"].map(lambda s: known.get(s, s))
    return out.drop_duplicates("desk").set_index("desk")[["name", "industry", "tm"]]


def mine() -> set[str]:
    return {s["symbol"] for s in core.watch_symbols()} | {r["symbol"] for r in core.rows("SELECT symbol FROM stocks")}


# ---------------------------------------------------------------------------
# sector indices
# ---------------------------------------------------------------------------
def index_closes(now: float | None = None) -> pd.DataFrame:
    since = (core.now_ist(now) - pd.Timedelta(days=150)).strftime("%Y-%m-%d")
    found = core.rows("SELECT name, date, close FROM index_daily WHERE date >= ?", since)
    if not found:
        return pd.DataFrame()
    return pd.DataFrame(found).pivot(index="date", columns="name", values="close").sort_index()


def _index_return(closes: pd.DataFrame, n: int, back: int = 0) -> pd.Series:
    """Percent change over n sessions, ending `back` sessions before the latest."""
    end = len(closes) - 1 - back
    if end - n < 0:
        return pd.Series(np.nan, closes.columns)
    return (closes.iloc[end] / closes.iloc[end - n] - 1) * 100


def sectors(now: float | None = None) -> dict:
    """Official NSE sector indices, ranked per period against Nifty 50, with the rank change since last week."""
    closes = index_closes(now)
    empty = {"asof": None, "benchmark": {}, "rows": [], "sessions": len(closes)}
    if len(closes) < 2 or BENCH not in closes.columns:
        return empty
    names = [n for n in core.config().get("sector_indices", []) if n in closes.columns]
    now_ret = {p: _index_return(closes, n) for p, n in PERIODS.items()}
    week_ago = {p: _index_return(closes, n, back=5) for p, n in PERIODS.items()}
    rank = {p: s[names].rank(ascending=False, method="min") for p, s in now_ret.items()}
    rank_before = {p: s[names].rank(ascending=False, method="min") for p, s in week_ago.items()}
    today = core.now_ist(now).strftime("%Y-%m-%d")
    quotes = {q["symbol"]: q for q in core.rows("SELECT symbol, price, change_pct, asof FROM quotes")}
    rows = []
    for name in names:
        row = {"name": name, "close": _r(closes[name].iloc[-1]), "ret": {}, "vs": {}, "rank": {}, "moved": {},
               "live": None}
        quote = quotes.get(name)  # Yahoo's live index, only for the indices in config.json "sector_live"
        if quote and core.now_ist(quote["asof"]).strftime("%Y-%m-%d") == today:
            row["live"] = {"price": _r(quote["price"]), "change_pct": _r(quote["change_pct"]), "asof": quote["asof"]}
        for p in PERIODS:
            ret, bench = now_ret[p][name], now_ret[p][BENCH]
            row["ret"][p] = _r(ret)
            row["vs"][p] = _r(ret - bench)
            row["rank"][p] = None if math.isnan(rank[p][name]) else int(rank[p][name])
            before = rank_before[p][name]
            row["moved"][p] = None if math.isnan(before) or row["rank"][p] is None else int(before) - row["rank"][p]
        rows.append(row)
    return {"asof": closes.index[-1], "sessions": len(closes), "benchmark": {p: _r(now_ret[p][BENCH]) for p in PERIODS},
            "rows": rows}


# ---------------------------------------------------------------------------
# industries, themes, movers
# ---------------------------------------------------------------------------
def _group_stats(frame: pd.DataFrame) -> dict:
    out = {}
    for p in PERIODS:
        values = frame["ret_" + p].dropna()
        if values.empty:
            out[p] = {"n": 0, "median": None, "up": None, "best": None, "worst": None}
            continue
        out[p] = {"n": int(len(values)), "median": _r(values.median()), "up": _r((values > 0).mean() * 100, 0),
                  "best": {"symbol": values.idxmax(), "ret": _r(values.max())},
                  "worst": {"symbol": values.idxmin(), "ret": _r(values.min())}}
    return out


def industries(data: dict | None = None) -> list[dict]:
    """Middle (median) return, share of stocks rising, best and worst name, for each industry of the 751 companies."""
    data = data or returns()
    people = members("tm")
    if data is None or people.empty:
        return []
    frame = data["frame"].join(people[["industry"]], how="inner")
    return [{"industry": name, "count": int(len(group)), "stats": _group_stats(group)}
            for name, group in sorted(frame.groupby("industry")) if name]


def themes(data: dict | None = None) -> list[dict]:
    """Your own lists (config.json "themes", NSE codes) treated like an industry."""
    data = data or returns()
    nothing = pd.DataFrame({"ret_" + p: [] for p in PERIODS})
    out = []
    for name, codes in core.config().get("themes", {}).items():
        wanted = [aliases().get(c, c) for c in codes]
        have = data["frame"].loc[[w for w in wanted if w in data["frame"].index]] if data is not None else nothing
        out.append({"theme": name, "codes": codes, "missing": [c for c, w in zip(codes, wanted) if w not in have.index],
                    "stats": _group_stats(have if len(have) else nothing),
                    "members": [{"symbol": s, **{p: _r(have.loc[s, "ret_" + p]) for p in PERIODS}} for s in have.index]})
    return out


def movers(kind: str = "tm", data: dict | None = None) -> dict:
    """Top gainers and losers for each period. kind 'tm': the 751 companies; 'all': every NSE equity share above the
    minimum price and traded value in config.json "movers" (ETFs are not in that list)."""
    data = data or returns()
    kind = "all" if kind == "all" else "tm"
    out = {"asof": data["asof"] if data else None, "universe": kind, "count": 0, "periods": {},
           "adjusted": data["adjusted"] if data else 0, "unclear": data["unclear"] if data else 0,
           "floor": {"min_price": core.config().get("movers", {}).get("min_price", 20),
                     "min_turnover_cr": core.config().get("movers", {}).get("min_turnover_cr", 1)}}
    people = members(kind)
    if data is None or people.empty:
        return out
    frame = data["frame"].join(people, how="inner")
    if kind == "all":
        frame = frame[(frame["price"] >= out["floor"]["min_price"]) & (frame["turnover_cr"] >= out["floor"]["min_turnover_cr"])]
    held = mine()
    out["count"] = int(len(frame))

    def rows(part, p):
        return [{"symbol": s, "name": r["name"], "industry": r["industry"] or None, "price": _r(r["price"]),
                 "ret": _r(r["ret_" + p]), "turnover_cr": _r(r["turnover_cr"]), "delivery_pct": _r(r["delivery_pct"], 1),
                 "vol_x": _r(r["vol_x"]), "mine": s in held, "ca": r["ca"]} for s, r in part.iterrows()]

    for p in PERIODS:
        valid = frame.dropna(subset=["ret_" + p])
        gain = valid[valid["ret_" + p] > 0].nlargest(TOP, "ret_" + p)
        lose = valid[valid["ret_" + p] < 0].nsmallest(TOP, "ret_" + p)
        out["periods"][p] = {"n": int(len(valid)), "gainers": rows(gain, p), "losers": rows(lose, p)}
    return out


def industry_members(name: str, data: dict | None = None) -> dict:
    """Every company of one industry (Nifty Total Market list) with its returns."""
    data = data or returns()
    people = members("tm")
    people = people[people["industry"] == name]
    held = mine()
    found = []
    for symbol, person in people.iterrows():
        row = data["frame"].loc[symbol] if data is not None and symbol in data["frame"].index else None
        found.append({"symbol": symbol, "name": person["name"], "mine": symbol in held,
                      "price": None if row is None else _r(row["price"]),
                      "turnover_cr": None if row is None else _r(row["turnover_cr"]),
                      "delivery_pct": None if row is None else _r(row["delivery_pct"], 1),
                      **{p: None if row is None else _r(row["ret_" + p]) for p in PERIODS}})
    return {"industry": name, "asof": data["asof"] if data else None, "stocks": found}


def sector_page() -> dict:
    data = returns()
    return {"sectors": sectors(), "industries": industries(data), "themes": themes(data),
            "asof": data["asof"] if data else None, "adjusted": data["adjusted"] if data else 0,
            "unclear": data["unclear"] if data else 0}


def close_summary(now: float | None = None) -> list[str]:
    """A few lines for the close run: strongest and weakest sectors, biggest movers of the day."""
    out = []
    sec = sectors(now)
    ranked = sorted((r for r in sec["rows"] if r["ret"]["1d"] is not None), key=lambda r: -r["ret"]["1d"])
    if ranked:
        def show(rows):
            return ", ".join(f"{r['name'].removeprefix('Nifty ')} {r['ret']['1d']:+.2f}% (1w {r['ret']['1w']:+.2f}%)"
                             if r["ret"]["1w"] is not None else f"{r['name']} {r['ret']['1d']:+.2f}%" for r in rows)
        out.append(f"Sector indices on {sec['asof']} (Nifty 50 {sec['benchmark']['1d']:+.2f}%)")
        out.append("Strongest: " + show(ranked[:3]))
        out.append("Weakest: " + show(ranked[-3:][::-1]))
    data = returns(now)
    if data is not None:
        top = movers("tm", data)["periods"]["1d"]
        for label, part in (("Top gainers", top["gainers"][:5]), ("Top losers", top["losers"][:5])):
            if part:
                out.append(label + " (Nifty Total Market, 1 day): " + ", ".join(
                    f"{m['symbol']} {m['ret']:+.1f}%" + (" (split/bonus adjusted)" if m["ca"] == "split" else "")
                    for m in part))
    return out
