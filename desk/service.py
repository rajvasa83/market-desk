"""The long-running service: collectors, live stream, scheduled Claude runs, alerts, backups, dashboard."""
import ctypes
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta

from . import analyst, core, engine, scanner, server, sources

# job: (times, weekdays only, minutes after its time during which it is still worth running)
SCHEDULE = {
    "morning": (["08:45"], True, 135),
    "hourly": (["10:15", "11:15", "12:15", "13:15", "14:15"], True, 30),
    "close": (["16:00"], True, 7 * 60),
    "gold": (["00:04", "06:04", "12:04", "18:04"], False, 180),
    "review": (["21:30"], False, 11 * 60),
}


def latest_slot(job: str, now: datetime) -> tuple[str, datetime] | None:
    """The most recent time `job` was due that is still inside its useful window."""
    times, weekdays, window = SCHEDULE[job]
    best = None
    for back in (0, 1):
        day = now - timedelta(days=back)
        if weekdays and not core.trading_day(day):
            continue
        for clock in times:
            hour, minute = map(int, clock.split(":"))
            at = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if at <= now <= at + timedelta(minutes=window) and (best is None or at > best):
                best = at
    return (f"{job}:{best.strftime('%Y-%m-%d %H:%M')}", best) if best else None


def worth_running(job: str) -> str:
    """'' when the job has something to do, else why it is skipped. Keeps quiet hours free."""
    if job in ("hourly", "close") and core.kv_get("closed_day") == core.today():
        return "market holiday"
    if job == "hourly":
        since = analyst._last_ok("hourly")
        since = max(since, analyst._last_ok("morning"), time.time() - 3600)
        alerts = core.one("SELECT COUNT(*) AS n FROM alerts WHERE ts > ? AND ((symbol != '' AND kind != 'signal') "
                          "OR kind IN ('major news', 'market move'))", since)["n"]
        if not alerts:
            return "nothing changed on the watchlist"
    if job == "gold" and core.config()["claude"].get("skip_quiet_gold", True):
        last = core.kv_get("gold_seen")
        quote = core.one("SELECT price FROM quotes WHERE symbol = 'GOLD'")
        news = core.one("SELECT COUNT(*) AS n FROM news WHERE gold = 1 AND fetched > ?",
                        analyst._last_ok("gold"))["n"]
        if last and quote and abs(quote["price"] / last - 1) < 0.004 and news < 3:
            return "gold barely moved and there is little news"
    return ""


def due_jobs(now: datetime) -> list[tuple[str, str]]:
    out = []
    for job in SCHEDULE:
        found = latest_slot(job, now)
        if found and not core.one("SELECT 1 AS x FROM runs WHERE slot = ?", found[0]):
            out.append((job, found[0]))
    return out


def keep_awake(on: bool) -> None:
    """Stop Windows sleeping while this is true (market hours and during a Claude run)."""
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))


def backup() -> None:
    if core.kv_get("backup_day") == core.today():
        return
    folder = core.DATA / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(folder / f"desk-{core.today()}.db")
    with target:
        core.db().backup(target)
    target.close()
    for old in sorted(folder.glob("desk-*.db"))[:-7]:
        old.unlink()
    core.run("DELETE FROM bars WHERE ts < ?", time.time() - 8 * 86400)
    core.run("DELETE FROM index_daily WHERE date < ?", (core.now_ist() - timedelta(days=400)).strftime("%Y-%m-%d"))
    core.run("DELETE FROM news WHERE published < ?", time.time() - 14 * 86400)
    core.run("DELETE FROM filings WHERE symbol = '' AND published < ?", time.time() - 14 * 86400)
    core.kv_set("backup_day", core.today())


def collector_loop(names: list[str], stop: threading.Event) -> None:
    next_at = {name: 0.0 for name in names}
    while not stop.is_set():
        for name in names:
            if time.time() >= next_at[name]:
                sources.collect(name)
                next_at[name] = time.time() + sources.COLLECTORS[name][1]
        stop.wait(5)


BLOCK = 130  # Yahoo silently stops sending most symbols when too many share one connection


def stream_loop(stop: threading.Event, group: int | None = None) -> None:
    """One Yahoo live connection. group None: your watchlist, the markets and sector indices, a small set so every tick
    arrives, and stocks you add are subscribed within seconds. group n: the n-th block of 130 Nifty Total Market stocks,
    used for the live movers and sudden-move alerts. The once-a-minute collector covers any gap."""
    last_saved: dict[str, float] = {}

    def wanted() -> tuple[dict, set]:
        base = sources.yahoo_map()
        if group is None:
            return dict(base), set(base.values())
        names = [r["symbol"] for r in core.rows("SELECT symbol FROM universe WHERE tm = 1 ORDER BY symbol")]
        return {s + ".NS": s for s in names[group * BLOCK:(group + 1) * BLOCK] if s + ".NS" not in base}, set()

    while not stop.is_set():
        alive = threading.Event()
        alive.set()
        try:
            import yfinance as yf
            mapping, mine = wanted()

            def on_tick(message: dict) -> None:
                key = message.get("id") or ""
                symbol = mapping.get(key)
                if not symbol or message.get("price") is None or not message.get("time"):
                    return
                if time.time() - last_saved.get(symbol, 0) < 1:
                    return
                last_saved[symbol] = time.time()
                change = message.get("change_percent")
                change = None if change is None else round(float(change), 2)
                at = min(float(message["time"]) / 1000, time.time())
                if symbol in mine:
                    sources.save_quote(symbol, float(message["price"]), change, at, "Yahoo live")
                if not key.startswith("^") and "=" not in key:
                    engine.record_tick(symbol, float(message["price"]), change, at)

            socket = yf.WebSocket(verbose=False)
            socket.subscribe(list(mapping))

            def keep_current() -> None:
                while alive.is_set() and not stop.wait(10):
                    try:
                        fresh, now_mine = wanted()
                        new = [k for k in fresh if k not in mapping]
                        mapping.update(fresh)
                        mine.update(now_mine)
                        mine.intersection_update(now_mine)
                        if new:
                            socket.subscribe(new)
                    except Exception as error:
                        core.log(f"live stream update: {type(error).__name__}: {error}")

            threading.Thread(target=keep_current, daemon=True).start()
            socket.listen(on_tick)
        except Exception as error:  # reconnect after any failure
            core.log(f"live stream: {type(error).__name__}: {error}")
        finally:
            alive.clear()
        stop.wait(30)


def market_streams(stop: threading.Event) -> None:
    """Start the market blocks once the company list exists."""
    while not stop.is_set() and core.config().get("live_market", True):
        count = core.one("SELECT COUNT(*) AS n FROM universe WHERE tm = 1")["n"]
        if count:
            for group in range(-(-count // BLOCK)):
                threading.Thread(target=stream_loop, args=(stop, group), daemon=True).start()
                stop.wait(1)
            return
        stop.wait(30)


def watch_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            engine.check_prices()
            engine.check_filings()
            engine.check_news()
            engine.check_market()
            engine.check_sudden()
            engine.check_commodities()
        except Exception as error:
            core.log(f"alert check failed: {type(error).__name__}: {error}")
        stop.wait(3)


def scheduler_step() -> None:
    now = core.now_ist()
    engine.score_predictions()
    backup()
    for job, slot in due_jobs(now):
        reason = worth_running(job)
        if reason:
            core.insert("runs", job=job, slot=slot, started=time.time(), finished=time.time(), status="skipped",
                        note=reason)
            continue
        keep_awake(True)
        status = analyst.run_job(job, slot)
        if status == "ok" and job == "gold":
            quote = core.one("SELECT price FROM quotes WHERE symbol = 'GOLD'")
            if quote:
                core.kv_set("gold_seen", quote["price"])
        if status == "error":
            engine.notify("Market Desk", f"The {job} run failed. See the Runs page.")


def serve() -> None:
    try:
        httpd = server.make_server(core.config()["port"])
    except OSError:
        return  # another copy is already running
    core.log("service started")
    core.run("UPDATE runs SET status='error', note='interrupted: the service stopped', finished=? "
             "WHERE status='running'", time.time())
    stop = threading.Event()
    threads = [
        threading.Thread(target=httpd.serve_forever, daemon=True),
        threading.Thread(target=collector_loop, args=(["prices"], stop), daemon=True),
        threading.Thread(target=collector_loop, args=(["metals"], stop), daemon=True),
        threading.Thread(target=collector_loop, args=(["selfcheck"], stop), daemon=True),
        threading.Thread(target=collector_loop, args=(["outcomes", "scores", "proof"], stop), daemon=True),  # waits out the warm-up alone
        threading.Thread(target=collector_loop, args=(["filings", "news", "calendar", "deals"], stop), daemon=True),
        threading.Thread(target=collector_loop, args=(["history", "history_backfill", "bhavcopy"], stop), daemon=True),
        threading.Thread(target=collector_loop, args=(["stock_news", "market_headlines"], stop), daemon=True),
        threading.Thread(target=collector_loop, args=(["universe", "index_files", "company_refresh"], stop), daemon=True),
        threading.Thread(target=stream_loop, args=(stop,), daemon=True),
        threading.Thread(target=market_streams, args=(stop,), daemon=True),
        threading.Thread(target=watch_loop, args=(stop,), daemon=True),
        threading.Thread(target=scanner.scan_loop, args=(stop,), daemon=True),
    ]
    for thread in threads:
        thread.start()
    stop.wait(45)  # let the first prices and filings arrive before any run
    while True:
        try:
            scheduler_step()
        except Exception as error:
            core.log(f"scheduler: {type(error).__name__}: {error}")
        now = core.now_ist()
        keep_awake(core.trading_day(now) and (8, 30) <= (now.hour, now.minute) <= (16, 15))
        stop.wait(30)
