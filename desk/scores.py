"""Free-data stock scores for the whole NSE universe, built only from the `daily` table.

Think MarketSmith RS Rating, StockCharts SCTR and the TradingView technical rating, but computed here and honest about
what the data can support: a symbol with too little history gets NO score (never a made-up one), and every row carries a
`confidence` and a plain-words `why`.

Everything is vectorised over a date x symbol pivot loaded with one SQL query (about 3,600 symbols, a few seconds).
Indicators come from desk.indicators (they accept DataFrames as well as Series); only true range / ADX and the CCI mean
deviation are re-done here because the originals are Series-only or use a slow per-window lambda.

Scores (table `scores`, created lazily; core.SCHEMA is not touched):
  rs          1-99 percentile of the return over rs_days (longest of 252/126/63/59 trading days the symbol has). The
              percentile is taken among all eligible symbols that have at least that much history, so horizons match.
  momentum    0-100, SCTR-like. Each component is percentile-ranked across the universe (0-100), then weighted:
              long 60%  = 30% close vs EMA200 (EMA100 / EMA50 when history is shorter; named in `why`) + 30% 125-day ROC
                          (59-day ROC when history is shorter)
              medium 30% = 15% close vs EMA50 + 15% 20-day ROC
              short 10% = 5% RSI14 + 5% 3-day change of the PPO(12,26,9) histogram
  gauge       -1..+1, TradingView style. MA vote: close above (+1) / below (-1) SMA and EMA 10/20/30/50/100/200 that
              exist, averaged. Oscillator votes (+1/0/-1, averaged): RSI14 (<30 and rising / >70 and falling), Stoch
              14,3,3 (K and D <20 with K>D / >80 with K<D), CCI20 (<-100 rising / >100 falling), ADX14 (ADX>20 with +DI>-DI
              or -DI>+DI; simplified: no DI cross needed), Awesome Oscillator (>0 rising / <0 falling), Momentum10 (rising
              / falling), MACD 12,26,9 (line above / below signal), Williams %R14 (<-80 rising / >-20 falling).
              gauge = mean(MA average, oscillator average). Label: Strong Sell < -0.5 <= Sell < -0.1 <= Neutral
              <= 0.1 < Buy <= 0.5 < Strong Buy.
  accdist     A-E from the last 20 sessions: up-volume share r = up/(up+down) (volume on up-close vs down-close days):
              r>=.65 +2, >=.55 +1, >=.45 0, >=.35 -1, else -2; plus delivery_pct (mean of last 10 sessions minus the 10
              before, needs >=5 readings in each): >=+5 points +1, <=-5 points -1. Total >=2 A, 1 B, 0 C, -1 D, <=-2 E.
              Without delivery data only the volume part counts.
  durability / valuation / dvm_label  only if the fundamentals row has >=3 of roe, de, opm, pe. Simple absolute bands
              (np.interp breakpoints below), a STARTING POINT, NOT CALIBRATED. dvm_label = Durability / Valuation /
              Momentum bands (momentum from the score above).
  confidence  high: >=253 bars and >=97% of expected sessions present; medium: >=126 bars and >=90%; else low.

Eligibility: >= 60 daily bars, last bar within 5 sessions of the latest date, last close >= 20, and median daily turnover
(close*volume, last 20 sessions) >= 10 lakh. Anything else is simply not scored (see unavailable()).
"""
import json
import math
from datetime import timedelta

import numpy as np
import pandas as pd

from . import core
from . import indicators as ind

MIN_BARS = 60
MIN_PRICE = 20.0
MIN_TURNOVER = 1_000_000.0      # rupees/day, median over the last 20 sessions
STALE_ROWS = 5
MIN_POOL = 20                   # smallest peer group a percentile is computed in
RS_LADDER = (252, 126, 63, 59)
EMA_LADDER = (200, 100, 50)
ROC_LADDER = (125, 59)
COMPUTE_DAYS = 450              # calendar days of history loaded for compute()
BUCKET_DAYS = 800

# durability / valuation bands: (breakpoints, scores). Starting point, not calibrated.
BANDS = {
    "roe": ([0, 8, 15, 25], [0, 40, 75, 100]),        # percent
    "opm": ([0, 5, 12, 25], [0, 35, 70, 100]),        # percent
    "de": ([0, 0.3, 1.0, 2.0], [100, 85, 50, 10]),    # ratio, lower is better
    "pe": ([5, 15, 25, 40, 60], [90, 80, 55, 25, 5]),  # lower is cheaper; pe <= 0 (loss-making) scores 0
}

DDL = ("CREATE TABLE IF NOT EXISTS scores (symbol TEXT PRIMARY KEY, day TEXT, rs INTEGER, rs_days INTEGER, "
       "momentum REAL, gauge REAL, gauge_label TEXT, accdist TEXT, durability INTEGER, valuation INTEGER, "
       "dvm_label TEXT, confidence TEXT, why TEXT)")
COLS = ("symbol", "day", "rs", "rs_days", "momentum", "gauge", "gauge_label", "accdist", "durability", "valuation",
        "dvm_label", "confidence", "why")


def _ensure() -> None:
    core.run(DDL)


# ---------------------------------------------------------------------------
# data
# ---------------------------------------------------------------------------
def _panel(now: float | None, calendar_days: int) -> dict[str, pd.DataFrame]:
    """date x symbol pivots of high/low/close/volume/delivery_pct from ONE query, up to the day of `now`."""
    clock = core.now_ist(now)
    end = clock.strftime("%Y-%m-%d")
    start = (clock - timedelta(days=calendar_days)).strftime("%Y-%m-%d")
    cols = ["symbol", "date", "high", "low", "close", "volume", "delivery_pct"]
    found = core.run("SELECT symbol, date, high, low, close, volume, delivery_pct FROM daily "
                     "WHERE date >= ? AND date <= ? AND close > 0", start, end).fetchall()
    frame = pd.DataFrame([tuple(r) for r in found], columns=cols)
    if frame.empty:
        return {k: pd.DataFrame() for k in ("close", "high", "low", "volume", "delivery")}
    wide = {"close": "close", "high": "high", "low": "low", "volume": "volume", "delivery": "delivery_pct"}
    return {name: frame.pivot(index="date", columns="symbol", values=col).sort_index() for name, col in wide.items()}


def _ladder_rank(values: dict, ladder: tuple, min_pool: int = MIN_POOL):
    """Percentile (0-100) of each symbol among every symbol that has a value at the same ladder step.

    `values[step]` is a Series over symbols, NaN where history is too short for that step. Each symbol uses the first
    (longest) step that exists for it AND whose peer pool has >= min_pool members. Returns (pct, step_used)."""
    index = values[ladder[0]].index
    pct = pd.Series(np.nan, index=index)
    used = pd.Series(np.nan, index=index)
    for step in ladder:
        v = values[step].replace([np.inf, -np.inf], np.nan)
        pool = v.notna()
        if pool.sum() < min_pool:
            continue
        todo = pool & used.isna()
        if not todo.any():
            continue
        ranks = v[pool].rank(method="average")
        pct[todo] = (100.0 * (ranks - 0.5) / len(ranks))[todo[todo].index]
        used[todo] = step
    return pct, used


def _rank1(series: pd.Series) -> pd.Series:
    return _ladder_rank({0: series}, (0,))[0]


def _adx(h, l, c, n: int = 14):
    """ind.adx for a date x symbol frame (the original builds true range with a Series-only concat)."""
    up, down = h.diff(), -l.diff()
    seen = up.notna()
    plus = up.where((up > down) & (up > 0), 0.0).where(seen)
    minus = down.where((down > up) & (down > 0), 0.0).where(seen)
    prev = c.shift(1)
    tr = pd.DataFrame(np.maximum(np.maximum((h - l).to_numpy(), (h - prev).abs().to_numpy()),
                                 (l - prev).abs().to_numpy()), index=c.index, columns=c.columns)
    tr = ind.rma(tr, n)
    pdi, mdi = 100 * ind.rma(plus, n) / tr, 100 * ind.rma(minus, n) / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return ind.rma(dx, n), pdi, mdi


def _cci_last2(h, l, c, n: int = 20):
    """(previous, latest) CCI per symbol with a vectorised mean deviation."""
    tp = ((h + l + c) / 3).iloc[-(n + 1):]
    nan = pd.Series(np.nan, index=c.columns)
    if len(tp) < n + 1:
        return nan, nan
    a = tp.to_numpy()
    win = np.lib.stride_tricks.sliding_window_view(a, n, axis=0)        # (2, symbols, n)
    mean = win.mean(axis=2)
    dev = np.abs(win - mean[..., None]).mean(axis=2)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = (a[n - 1:] - mean) / np.where(dev == 0, np.nan, 0.015 * dev)
    return pd.Series(out[0], c.columns), pd.Series(out[1], c.columns)


def _vote(buy, sell, valid) -> pd.Series:
    out = pd.Series(np.where(buy, 1.0, np.where(sell, -1.0, 0.0)), index=valid.index)
    return out.where(valid)


def _gauge(h, l, c) -> tuple[pd.Series, pd.Series, pd.Series]:
    """(gauge, ma_avg, osc_avg) at the last row of the frames."""
    last = c.iloc[-1]
    ma = []
    for n in (10, 20, 30, 50, 100, 200):
        for fn in (ind.sma, ind.ema):
            ma.append(np.sign(last - fn(c, n).iloc[-1]))
    ma_avg = pd.concat(ma, axis=1).mean(axis=1)

    def two(frame):
        return frame.iloc[-2], frame.iloc[-1]

    votes = []
    p, r = two(ind.rsi(c, 14))
    votes.append(_vote((r < 30) & (r > p), (r > 70) & (r < p), r.notna() & p.notna()))
    k, d = ind.stoch(h, l, c, 14, 3, 3)
    k, d = k.iloc[-1], d.iloc[-1]
    votes.append(_vote((k < 20) & (d < 20) & (k > d), (k > 80) & (d > 80) & (k < d), k.notna() & d.notna()))
    p, r = _cci_last2(h, l, c, 20)
    votes.append(_vote((r < -100) & (r > p), (r > 100) & (r < p), r.notna() & p.notna()))
    a, pdi, mdi = (x.iloc[-1] for x in _adx(h, l, c, 14))
    votes.append(_vote((a > 20) & (pdi > mdi), (a > 20) & (mdi > pdi), a.notna() & pdi.notna() & mdi.notna()))
    p, r = two(ind.ao(h, l))
    votes.append(_vote((r > 0) & (r > p), (r < 0) & (r < p), r.notna() & p.notna()))
    p, r = two(c - c.shift(10))
    votes.append(_vote(r > p, r < p, r.notna() & p.notna()))
    line, sig, _ = ind.macd(c)
    line, sig = line.iloc[-1], sig.iloc[-1]
    votes.append(_vote(line > sig, line < sig, line.notna() & sig.notna()))
    p, r = two(ind.willr(h, l, c, 14))
    votes.append(_vote((r < -80) & (r > p), (r > -20) & (r < p), r.notna() & p.notna()))
    osc_avg = pd.concat(votes, axis=1).mean(axis=1)
    both = pd.concat([ma_avg, osc_avg], axis=1)
    gauge = both.mean(axis=1).where(both.notna().all(axis=1))
    return gauge, ma_avg, osc_avg


def _label(g: float | None) -> str | None:
    if g is None:
        return None
    if g < -0.5:
        return "Strong Sell"
    if g < -0.1:
        return "Sell"
    if g <= 0.1:
        return "Neutral"
    return "Buy" if g <= 0.5 else "Strong Buy"


def _accdist(c, v, dl) -> pd.Series:
    """Grade A-E per symbol (None where there is no volume to judge)."""
    move = c.diff().iloc[-20:]
    vol = v.iloc[-20:]
    up = vol.where(move > 0, 0.0).sum()
    down = vol.where(move < 0, 0.0).sum()
    share = up / (up + down).replace(0, np.nan)
    score = pd.Series(np.select([share >= .65, share >= .55, share >= .45, share >= .35], [2, 1, 0, -1], -2),
                      index=share.index, dtype=float).where(share.notna())
    recent, prior = dl.iloc[-10:], dl.iloc[-20:-10]
    change = recent.mean() - prior.mean()
    usable = (recent.count() >= 5) & (prior.count() >= 5)
    bonus = pd.Series(np.select([change >= 5, change <= -5], [1, -1], 0), index=share.index, dtype=float)
    score = score + bonus.where(usable, 0.0)
    grades = np.select([score >= 2, score >= 1, score >= 0, score >= -1], ["A", "B", "C", "D"], "E")
    return pd.Series(grades, index=share.index, dtype=object).where(score.notna(), None)


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _fundamental_scores(data: dict | None):
    """(durability, valuation) 0-100 or (None, None) when fewer than 3 of roe/de/opm/pe are present."""
    if not data:
        return None, None
    have = {k: _num(data.get(k)) for k in ("roe", "de", "opm", "pe")}
    if sum(v is not None for v in have.values()) < 3:
        return None, None
    parts = []
    for key in ("roe", "opm", "de"):
        x = have[key]
        if x is None:
            continue
        if key == "de" and x < 0:
            parts.append(0.0)       # negative equity
        else:
            parts.append(float(np.interp(x, *BANDS[key])))
    durability = int(round(sum(parts) / len(parts))) if parts else None
    pe = have["pe"]
    valuation = None if pe is None else (0 if pe <= 0 else int(round(float(np.interp(pe, *BANDS["pe"])))))
    return durability, valuation


def _band(x, hi, lo, names):
    if x is None:
        return "n/a"
    return names[0] if x >= hi else names[1] if x >= lo else names[2]


# ---------------------------------------------------------------------------
# 1. compute
# ---------------------------------------------------------------------------
def compute(now: float | None = None) -> int:
    """Score every eligible symbol and replace the `scores` table. Returns the number of rows stored."""
    _ensure()
    panel = _panel(now, COMPUTE_DAYS)
    raw = panel["close"]
    if raw.empty or len(raw) < MIN_BARS:
        core.run("DELETE FROM scores")
        return 0
    rows_n, total = raw.shape
    valid = raw.notna().to_numpy()
    nbars = valid.sum(axis=0)
    last_pos = rows_n - 1 - np.argmax(valid[::-1], axis=0)
    first_pos = np.argmax(valid, axis=0)
    closes = raw.ffill()
    turnover = (closes * panel["volume"].reindex_like(raw).fillna(0)).iloc[-20:].median().to_numpy()
    price = closes.iloc[-1].to_numpy()
    keep = ((nbars >= MIN_BARS) & (last_pos >= rows_n - 1 - STALE_ROWS) & (price >= MIN_PRICE)
            & (turnover >= MIN_TURNOVER))
    day = raw.index[-1]
    core.run("DELETE FROM scores")
    if not keep.any():
        return 0
    syms = raw.columns[keep]
    nb = pd.Series(nbars[keep], index=syms)
    completeness = pd.Series(nbars[keep] / (rows_n - first_pos[keep]), index=syms)
    c = closes[syms]
    h = panel["high"].reindex_like(raw)[syms].fillna(c)
    l = panel["low"].reindex_like(raw)[syms].fillna(c)
    v = panel["volume"].reindex_like(raw)[syms].fillna(0)
    dl = panel["delivery"].reindex_like(raw)[syms]
    last = c.iloc[-1]

    # --- relative strength -------------------------------------------------
    ret = {L: last / c.iloc[-1 - L] - 1 if rows_n > L else pd.Series(np.nan, index=syms) for L in RS_LADDER}
    for L in RS_LADDER:     # a return needs L+1 real closes behind it, not forward-filled history
        ret[L] = ret[L].where(nb > L)
    rs_pct, rs_used = _ladder_rank(ret, RS_LADDER)

    # --- momentum ------------------------------------------------------------
    ema_dist = {n: last / ind.ema(c, n).iloc[-1] - 1 for n in EMA_LADDER}
    roc = {n: (last / c.iloc[-1 - n] - 1).where(nb > n) if rows_n > n else pd.Series(np.nan, index=syms)
           for n in ROC_LADDER + (20,)}
    p_long_ema, ema_used = _ladder_rank(ema_dist, EMA_LADDER)
    p_long_roc, roc_used = _ladder_rank(roc, ROC_LADDER)
    p_med_ema = _rank1(ema_dist[50])
    p_med_roc = _rank1(roc[20])
    p_rsi = _rank1(ind.rsi(c, 14).iloc[-1])
    ppo = (ind.ema(c, 12) - ind.ema(c, 26)) / ind.ema(c, 26) * 100
    hist = ppo - ppo.ewm(span=9, adjust=False, min_periods=9).mean()
    p_ppo = _rank1(hist.iloc[-1] - hist.iloc[-4])
    comps = {"EMA_LONG": (30, p_long_ema), "ROC_LONG": (30, p_long_roc), "close vs EMA50": (15, p_med_ema),
             "20d ROC": (15, p_med_roc), "RSI14": (5, p_rsi), "PPO slope": (5, p_ppo)}
    frame = pd.concat({k: x for k, (_, x) in comps.items()}, axis=1)
    weights = pd.Series({k: w for k, (w, _) in comps.items()})
    momentum = (frame * weights).sum(axis=1, min_count=len(weights)) / weights.sum()  # NaN if any component missing

    gauge, ma_avg, osc_avg = _gauge(h, l, c)
    grade = _accdist(c, v, dl)

    funds = {}
    for r in core.rows("SELECT symbol, data FROM fundamentals"):
        try:
            funds[r["symbol"]] = json.loads(r["data"])
        except (TypeError, ValueError):
            pass

    out = []
    for sym in syms:
        rs = None if pd.isna(rs_pct[sym]) else int(min(99, max(1, round(rs_pct[sym]))))
        mom = None if pd.isna(momentum[sym]) else round(float(momentum[sym]), 1)
        g = None if pd.isna(gauge[sym]) else round(float(gauge[sym]), 3)
        grd = grade[sym] if isinstance(grade[sym], str) else None
        dur, val = _fundamental_scores(funds.get(sym))
        dvm = None
        if dur is not None:
            dvm = (f"D:{_band(dur, 65, 40, ('High', 'Medium', 'Low'))} V:{_band(val, 65, 40, ('Cheap', 'Fair', 'Rich'))} "
                   f"M:{_band(mom, 65, 40, ('Strong', 'Neutral', 'Weak'))}")
        n = nb[sym]
        comp = completeness[sym]
        conf = "high" if n >= 253 and comp >= .97 else "medium" if n >= 126 and comp >= .90 else "low"
        why = _why(sym, rs, rs_used, ret, mom, comps, frame, ema_used, roc_used, g, ma_avg, osc_avg, grd, n, conf,
                   dur is not None)
        out.append((sym, day, rs, None if rs is None else int(rs_used[sym]), mom, g, _label(g), grd, dur, val, dvm,
                    conf, why))
    db = core.db()
    db.execute("BEGIN")
    try:
        db.executemany(f"INSERT OR REPLACE INTO scores ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})", out)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return len(out)


def _why(sym, rs, rs_used, ret, mom, comps, frame, ema_used, roc_used, g, ma_avg, osc_avg, grd, n, conf, fund):
    parts = []
    if rs is not None:
        parts.append(f"RS {rs} ({int(rs_used[sym])}d return {ret[int(rs_used[sym])][sym] * 100:+.0f}%)")
    else:
        parts.append("RS n/a (peer group too small)")
    if mom is not None:
        names = {"EMA_LONG": f"close vs EMA{int(ema_used[sym])}", "ROC_LONG": f"{int(roc_used[sym])}d ROC"}
        pull = sorted(((comps[k][0] * (frame.at[sym, k] - 50) / 100, names.get(k, k), frame.at[sym, k])
                       for k in comps), key=lambda t: -abs(t[0]))[:2]
        drivers = ", ".join(f"{nm} {'lifts' if x > 0 else 'drags'} (p{p:.0f})" for x, nm, p in pull)
        parts.append(f"momentum {mom:.0f}: {drivers}")
        if int(ema_used[sym]) != 200:
            parts.append(f"EMA{int(ema_used[sym])} used (short history)")
    if g is not None:
        parts.append(f"gauge {_label(g)} (MA {ma_avg[sym]:+.2f}, osc {osc_avg[sym]:+.2f})")
    if grd:
        parts.append(f"acc/dist {grd}")
    if fund:
        parts.append("D/V bands uncalibrated")
    if conf == "low":
        parts.append(f"low confidence: {n} bars")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# 2. reading
# ---------------------------------------------------------------------------
def get(symbol: str) -> dict | None:
    _ensure()
    found = core.one("SELECT * FROM scores WHERE symbol = ?", symbol)
    return found or core.one("SELECT * FROM scores WHERE symbol = ?", str(symbol).upper())


def unavailable(symbol: str) -> str:
    """Why `symbol` has no score (history too short, price too low, illiquid, stale) or '' when it has one."""
    if get(symbol):
        return ""
    bars = core.one("SELECT COUNT(*) AS n, MAX(date) AS last FROM daily WHERE symbol = ?", symbol)
    if not bars or not bars["n"]:
        return "no daily bars stored"
    if bars["n"] < MIN_BARS:
        return f"only {bars['n']} daily bars; need {MIN_BARS}"
    latest = core.one("SELECT close, volume, date FROM daily WHERE symbol = ? ORDER BY date DESC LIMIT 1", symbol)
    if (latest["close"] or 0) < MIN_PRICE:
        return f"last close {latest['close']} is below {MIN_PRICE:g}"
    return "illiquid, stale (no recent bar), or compute() has not run since the bars arrived"


def top(kind: str, n: int = 25, weakest: bool = False) -> list[dict]:
    """Strongest (or weakest) n symbols by 'rs', 'momentum' or 'gauge'. 'weak_rs' etc. also work as the kind."""
    _ensure()
    if kind.startswith("weak_"):
        kind, weakest = kind[5:], True
    if kind not in ("rs", "momentum", "gauge"):
        raise ValueError("kind must be rs, momentum or gauge")
    order = "ASC" if weakest else "DESC"
    return core.rows(f"SELECT s.*, u.name AS name FROM scores s LEFT JOIN universe u ON u.symbol = s.symbol "
                     f"WHERE s.{kind} IS NOT NULL ORDER BY s.{kind} {order}, s.symbol LIMIT ?", int(n))


# ---------------------------------------------------------------------------
# 3. calibration
# ---------------------------------------------------------------------------
def _wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = hits / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _bucket_rows(close: pd.DataFrame, volume: pd.DataFrame, horizon: int, step: int = 5) -> pd.DataFrame:
    """One row per (date, symbol): RS percentile using ONLY data up to that date, and the forward return.

    Dates start at the 60th row and advance by `step`; the RS is the same ladder as compute(). Eligibility mirrors
    compute() (>= 60 real bars, price >= 20, 20-day median turnover >= 10 lakh) evaluated as of that date."""
    filled = close.ffill()
    real = close.to_numpy()
    f = filled.to_numpy()
    counts = close.notna().cumsum().to_numpy()
    turn = (filled * volume.reindex_like(close).fillna(0)).rolling(20, min_periods=20).median().to_numpy()
    T = len(close)
    syms = close.columns
    records = []
    for i in range(MIN_BARS - 1, T - horizon, step):
        ok = (counts[i] >= MIN_BARS) & ~np.isnan(real[i]) & (f[i] >= MIN_PRICE) & (turn[i] >= MIN_TURNOVER)
        if ok.sum() < MIN_POOL:
            continue
        values = {}
        for L in RS_LADDER:
            with np.errstate(divide="ignore", invalid="ignore"):
                r = f[i] / f[i - L] - 1 if i - L >= 0 else np.full(len(syms), np.nan)
            values[L] = pd.Series(np.where(ok & (counts[i] > L), r, np.nan), index=syms)
        pct, _ = _ladder_rank(values, RS_LADDER)
        fwd = pd.Series(real[i + horizon] / real[i] - 1, index=syms)
        use = pct.notna() & fwd.notna()
        if use.sum() < MIN_POOL:
            continue
        pct, fwd = pct[use], fwd[use]
        order = pct.rank(method="first")
        q = np.minimum(4, ((order - 1) * 5 / len(pct)).astype(int)) + 1
        records.append(pd.DataFrame({"date": close.index[i], "symbol": pct.index, "rs_pct": pct.to_numpy(),
                                     "q": q.to_numpy(), "fwd": fwd.to_numpy(),
                                     "hit": (fwd > fwd.median()).to_numpy()}))
    if not records:
        return pd.DataFrame(columns=["date", "symbol", "rs_pct", "q", "fwd", "hit"])
    return pd.concat(records, ignore_index=True)


def buckets(horizon: int = 21, now: float | None = None) -> dict:
    """Calibration of the RS score itself: forward `horizon`-day return by RS quintile (5 = strongest), no look-ahead."""
    panel = _panel(now, BUCKET_DAYS)
    close = panel["close"]
    if close.empty or len(close) < horizon + 126:
        have = 0 if close.empty else len(close)
        return {"ok": False, "why": f"only {have} trading days of history; need at least horizon+126 = "
                                    f"{horizon + 126} days to calibrate a {horizon}-day forward return"}
    rows = _bucket_rows(close, panel["volume"], horizon)
    if rows.empty:
        return {"ok": False, "why": "no date had a big enough eligible universe with a known forward return"}
    median_all = float(rows["fwd"].median())
    result = []
    for q in range(1, 6):
        part = rows[rows["q"] == q]
        n, hits = len(part), int(part["hit"].sum())
        low, high = _wilson(hits, n)
        result.append({"quintile": q, "label": {1: "weakest", 5: "strongest"}.get(q, ""), "n": n,
                       "mean_fwd_pct": round(float(part["fwd"].mean()) * 100, 2) if n else None,
                       "hit_rate": round(hits / n, 4) if n else None, "hit_low": round(low, 4),
                       "hit_high": round(high, 4)})
    spread = None
    if result[0]["n"] and result[4]["n"]:
        spread = round(result[4]["mean_fwd_pct"] - result[0]["mean_fwd_pct"], 2)
    return {"ok": True, "horizon": horizon, "days": int(len(close)), "dates": int(rows["date"].nunique()),
            "first": str(rows["date"].min()), "last": str(rows["date"].max()), "quintiles": result,
            "spread_pct": spread, "median_fwd_pct": round(median_all * 100, 2),
            "caveats": ["observations overlap (dates every 5 sessions, horizon 21), so the Wilson bands are "
                        "narrower than the truth", "only symbols still trading at date+horizon are counted "
                        "(survivorship bias)", "hit = beat the same-date universe median forward return"]}


# ---------------------------------------------------------------------------
# 4. confluence
# ---------------------------------------------------------------------------
def confluence(day: str | None = None) -> dict[str, dict]:
    """Per symbol: distinct strategies that fired long / short on `day` (final signals only), and whether the gauge
    agrees with the net direction (True agrees, False neutral or opposite, None when tied or no gauge)."""
    _ensure()
    day = day or core.today()
    found = core.rows("SELECT DISTINCT symbol, strategy, side FROM signals WHERE day = ? AND provisional = 0", day)
    per: dict[str, dict] = {}
    for r in found:
        item = per.setdefault(r["symbol"], {"long": set(), "short": set()})
        if r["side"] in item:
            item[r["side"]].add(r["strategy"])
    gauges = {r["symbol"]: r["gauge"] for r in core.rows("SELECT symbol, gauge FROM scores")}
    out = {}
    for sym, sides in per.items():
        lo, sh = len(sides["long"]), len(sides["short"])
        g = gauges.get(sym)
        agrees = None
        if g is not None and lo != sh:
            agrees = g > 0.1 if lo > sh else g < -0.1
        out[sym] = {"long": lo, "short": sh, "strategies": sorted(sides["long"] | sides["short"]),
                    "gauge_agrees": agrees}
    return out
