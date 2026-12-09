"""Market Desk command line.

  desk.py serve              start the service and dashboard (does nothing if already running)
  desk.py set-password [pw] [--allow-weak]  set the password phones use on the public address (made for you and shown once if none given)
  desk.py collect [name]     fetch data once (all feeds, or one)
  desk.py run <job>          run one Claude job now: morning, hourly, close, gold, review
  desk.py preview <job>      show what that job would be told, without running Claude
  desk.py status             feeds, usage and recent runs
  desk.py scan [cat]         run the strategy scanner once (all categories, or one: BTST STBT PA TI MA SCALP INTRA BOBD
                             SWING POS) and print the new signals
  desk.py backtest [id|all]  replay the rules over the stored history with costs, print and save the table
  desk.py backtest prune     switch off strategies whose saved backtest has 30+ trades and a negative average after costs
  desk.py proof [draws]      re-test every rule on 300 stocks with luck checks (minutes); draws = random-entry runs, default 100
  desk.py backfill           two years of Yahoo daily bars for the watchlist
  desk.py backfill-market    about 260 NSE price files (about 100 MB, 3 minutes) for the market-wide scan
"""
import json
import os
import sys
import time
from pathlib import Path

if sys.stdout is None:  # pythonw has no console
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
else:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import analyst, core, engine, scanner, server, service, sources  # noqa: E402


def main(argv: list[str]) -> int:
    what, arg = (argv[0], argv[1] if len(argv) > 1 else "") if argv else ("serve", "")
    if what == "serve":
        service.serve()
    elif what == "set-password":
        from desk import auth
        password = arg or auth.new_password()
        problem = auth.weak(password) if arg and "--allow-weak" not in sys.argv else ""
        if problem:
            print(problem)
        else:
            auth.set_password(password)
            print("Password changed. All phones are signed out." if arg else
                  "New password for the public address (shown once, all phones are signed out):\n\n    " + password + "\n")
    elif what == "collect":
        for name in [arg] if arg in sources.COLLECTORS else sources.COLLECTORS:
            count = sources.collect(name)
            print(f"{name:10} {'FAILED (see data/desk.log)' if count is None else count}")
    elif what == "run" and arg in core.config()["claude"]["jobs"]:
        print(analyst.run_job(arg, forced=True))
        last = core.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
        print(last["note"] or "", "| tokens", last["tokens"], "| usage", analyst.usage())
    elif what == "preview" and arg in core.config()["claude"]["jobs"]:
        print(analyst.scorecard() if arg == "review" else analyst.context(arg))
    elif what == "status":
        for feed in engine.feed_health():
            print(f"feed {feed['name']:10} {'STALE ' + str(feed['error'] or '') if feed['stale'] else 'ok'}")
        print("usage", analyst.usage())
        for r in core.rows("SELECT * FROM runs ORDER BY id DESC LIMIT 8"):
            print(core.now_ist(r["started"]).strftime("%d %b %H:%M"), r["job"], r["status"], r["note"] or "")
    elif what == "scan" and (not arg or arg.upper() in scanner.ALL_CATS):
        found = scanner.scan({arg.upper()} if arg else None)
        for s in found:
            print(f"{s['symbol']:12} {s['strategy']} {s['cat']:6} {s['side']:5} {s['tf']:3} at {s['price']:g} "
                  f"stop {s['stop']} target {s['target']}{' (provisional)' if s['provisional'] else ''}  {s['name']}")
        print(len(found), "new signals")
    elif what == "backtest" and arg == "prune":
        for r in scanner.prune():
            print(f"{r['strategy']} switched off: trades {r['trades']} avg% {r['avg_pct']} pf {r['pf']}")
    elif what == "backtest":
        done = scanner.backtest("all" if arg in ("", "all") else arg.upper().split(","))
        for r in done:
            print(f"{r['strategy']} trades {r['trades']:4} win% {r['win_pct']} avg% {r['avg_pct']} pf {r['pf']} "
                  f"maxdd% {r['max_dd_pct']}  {r['note']}")
        print(len(done), "strategies saved to the backtests table")
    elif what == "proof":
        from desk import proof
        started = time.time()
        print(json.dumps(proof.run(placebo=int(arg) if arg.isdigit() else 100), indent=1))
        print(f"took {time.time() - started:.0f} s")
    elif what == "backfill":
        print("history_backfill", sources.collect("history_backfill"))
    elif what == "backfill-market":
        print("bhav_deep", sources.bhav_deep())
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
