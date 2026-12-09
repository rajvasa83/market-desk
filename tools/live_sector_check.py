"""Live check of the Yahoo sector indices in config.json "sector_live", run during market hours.

  MARKET_DESK_DATA=<empty scratch folder> python tools/live_sector_check.py

It fetches the NSE index files and Yahoo prices into that scratch folder (never the running service's data), then compares
each Yahoo index price with the last NSE official close for the same index. A row is flagged when Yahoo's change differs
from that comparison by 0.5 points or more, or the quote is more than 10 minutes old. Exit status 1 if anything is flagged
or missing. Run it between 09:20 and 15:30 India time on a trading day."""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("MARKET_DESK_DATA", tempfile.mkdtemp(prefix="desk-live-check-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from desk import core, markets, sources  # noqa: E402


def main() -> int:
    print("now_ist", core.now_ist().strftime("%Y-%m-%d %H:%M:%S"), "market_open", core.market_open())
    for feed in ("universe", "index_files", "history", "prices"):
        print(feed, sources.collect(feed))
    sec = markets.sectors()
    live = [r for r in sec["rows"] if r["live"]]
    wanted = core.config()["sector_live"]
    print("sector rows", len(sec["rows"]), "with live", len(live), "of", len(wanted))
    flagged = 0
    for name, yahoo in wanted.items():
        quote = core.one("SELECT * FROM quotes WHERE symbol=?", name)
        nse = core.one("SELECT date, close FROM index_daily WHERE name=? ORDER BY date DESC LIMIT 1", name)
        if not quote or not nse:
            print("MISSING", name, yahoo, "quote" if quote else "no quote", "nse" if nse else "no nse close")
            flagged += 1
            continue
        vs_nse = (quote["price"] / nse["close"] - 1) * 100
        age = (time.time() - quote["asof"]) / 60
        diff = None if quote["change_pct"] is None else round(quote["change_pct"] - vs_nse, 2)
        bad = diff is None or abs(diff) >= 0.5 or age > 10
        print(f"{name:22} {yahoo:12} price {quote['price']:>10.2f} change {quote['change_pct']} "
              f"vs NSE close {nse['date']} {nse['close']} = {vs_nse:+.2f}%  diff {diff}  age {age:.1f} min{'  FLAG' if bad else ''}")
        flagged += bad
    print("flagged", flagged)
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
