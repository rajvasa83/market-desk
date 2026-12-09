"""The Claude runs: build a compact data pack, run Claude Code locked down to web search, check and store the answer."""
import json
import os
import subprocess
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import core, engine, scanner
from . import markets as market_files  # context() has a local called markets

ROOT = core.ROOT
LOW_PRIORITY = {"hourly", "gold"}
NO_WINDOW = 0x08000000
ONE_AT_A_TIME = threading.Lock()


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def _arr(props: dict, required: list[str]) -> dict:
    return {"type": "array", "items": _obj(props, required)}


S = {"type": "string"}
N = {"type": "number"}

MARKET_SCHEMA = _obj({
    "headline": S, "market_closed": {"type": "boolean"}, "alert": S, "alert_url": S,
    "summary": _arr({"h": S, "t": S, "source": S, "url": S}, ["h", "t"]),
    "findings": _arr({"symbol": S, "kind": {"type": "string", "enum": ["finding", "result", "company_note"]},
                      "headline": S, "detail": S, "source": S, "url": S, "published": S},
                     ["symbol", "kind", "headline", "source", "url", "published"]),
    "predictions": _arr({"symbol": S, "op": {"type": "string", "enum": ["above", "below"]}, "level": N, "due": S,
                         "confidence": N, "reason": S}, ["symbol", "op", "level", "due", "confidence", "reason"]),
    "plans": _arr({"symbol": S, "direction": {"type": "string", "enum": ["long", "short"]}, "entry": N, "stop": N,
                   "target": N, "reason": S}, ["symbol", "direction", "entry", "stop", "target", "reason"]),
    "gems": _arr({"symbol": S, "name": S, "thesis": S}, ["symbol", "name", "thesis"]),
}, ["headline", "summary", "findings"])

REVIEW_SCHEMA = _obj({
    "headline": S,
    "lessons": _arr({"area": S, "text": S}, ["area", "text"]),
    "playbook": _arr({"text": S, "why": S}, ["text", "why"]),
    "retire_playbook_ids": {"type": "array", "items": {"type": "integer"}},
    "changes": _arr({"job": {"type": "string", "enum": ["morning", "hourly", "close", "gold"]}, "instruction": S,
                     "why": S}, ["job", "instruction", "why"]),
}, ["headline", "lessons", "playbook", "changes"])


# ---------------------------------------------------------------- data packs

def _stamp(ts: float) -> str:
    return core.now_ist(ts).strftime("%d %b %H:%M")


def _published(text) -> float | None:
    """The source's own date (ISO 8601) as a time, or None when Claude gave none or nonsense."""
    try:
        stamp = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=core.IST)
    return min(stamp.timestamp(), time.time())


def _last_ok(job: str) -> float:
    found = core.one("SELECT MAX(started) AS t FROM runs WHERE job = ? AND status = 'ok'", job)
    return found["t"] or time.time() - 24 * 3600


def _prices(symbols: list[str]) -> list[str]:
    quotes = {q["symbol"]: q for q in core.rows("SELECT * FROM quotes")}
    out = []
    for symbol in symbols:
        q = quotes.get(symbol)
        if q:
            change = f" {q['change_pct']:+.2f}%" if q["change_pct"] is not None else ""
            out.append(f"{symbol} {q['price']:.6g}{change} (as of {_stamp(q['asof'])})")
    return out


def _filings(since: float, limit: int = 40) -> list[str]:
    found = core.rows("SELECT * FROM filings WHERE symbol != '' AND published > ? ORDER BY published DESC LIMIT ?",
                      since, limit)
    return [f"{_stamp(f['published'])} {f['symbol']} [{f['category']}] {f['title'][:200]}" for f in found]


def _news(since: float, gold: bool = False, limit: int = 30) -> list[str]:
    where = "gold = 1" if gold else "1 = 1"
    found = core.rows(f"SELECT * FROM news WHERE {where} AND published > ? ORDER BY (symbols != '') DESC, "
                      "published DESC LIMIT ?", since, limit)
    return [f"{_stamp(n['published'])} {'[' + n['symbols'] + '] ' if n['symbols'] else ''}{n['title']} "
            f"({n['source']})" for n in found]


def _events(hours: float) -> list[str]:
    found = core.rows("SELECT * FROM events WHERE at BETWEEN ? AND ? ORDER BY at LIMIT 40",
                      time.time() - 6 * 3600, time.time() + hours * 3600)
    return [f"{_stamp(e['at'])} {e['country']} {e['title']} ({e['impact']}) forecast {e['forecast'] or '-'} "
            f"previous {e['previous'] or '-'}" for e in found]


def _section(title: str, lines: list[str]) -> str:
    return f"## {title}\n" + ("\n".join(lines) if lines else "none")


def context(job: str) -> str:
    now = core.now_ist()
    stocks = core.watch_symbols()
    held = {r["symbol"] for r in core.rows("SELECT symbol FROM stocks WHERE qty > 0")}  # never quantities or prices
    head = f"Now: {now.strftime('%A %d %B %Y %H:%M')} IST.\nWatchlist: " + "; ".join(
        f"{s['symbol']} = {s['name']}{' (held)' if s['symbol'] in held else ''}" for s in stocks)
    markets = [m["symbol"] for m in core.config()["markets"]]
    since = _last_ok(job)
    parts = [head]
    if job == "gold":
        parts += [_section("Prices", _prices(["GOLD", "SILVER", "DXY", "US10Y", "USDINR", "BRENT"])),
                  _section("Gold and silver headlines", _news(time.time() - 7 * 3600, gold=True)),
                  _section("Economic calendar, next 24 hours", _events(24))]
    else:
        parts += [_section("Prices", _prices(markets + [s["symbol"] for s in stocks]))]
        parts += [_section("Watchlist filings since the last run of this job", _filings(since))]
        parts += [_section("Headlines since the last run of this job",
                           _news(max(since, time.time() - 20 * 3600), limit=15 if job == "hourly" else 35))]
    if job == "morning":
        if now.weekday() == 0:
            parts.append("It is Monday: include the week ahead.")
        parts.append(_section("Economic calendar", _events(24 * 6 if now.weekday() == 0 else 36)))
    if job == "hourly":
        found = core.rows("SELECT * FROM alerts WHERE ts > ? ORDER BY ts DESC LIMIT 30", since)
        parts.append(_section("Alerts since the last run", [f"{_stamp(a['ts'])} {a['kind']}: {a['message']}"
                                                            for a in found]))
    if job == "close":
        parts.append(_section("Unusual strength in the latest NSE price file (symbol, close, change, volume multiple, "
                              "delivery %)", [f"{g['symbol']} {g['close']} {g['change_pct']}% {g['volume_x']}x "
                                              f"{g['delivery_pct']}%" for g in engine.gem_candidates()]))
    if job == "close":
        parts.append(_section("Sectors and biggest movers, NSE end-of-day files (a screen, not advice)",
                              market_files.close_summary()))
        found = core.rows("SELECT s.* FROM signals s WHERE s.day = ? ORDER BY s.provisional, s.ts DESC LIMIT 15",
                          core.today())
        names = scanner.spec()["strategies"]
        parts.append(_section("Strategy scanner signals today (screens, not advice)", [
            f"{s['symbol']} {s['strategy']} {names[s['strategy']]['name'] if s['strategy'] in names else ''} "
            f"{s['side']} at {s['price']:g}" for s in found]))
    lessons = core.rows("SELECT text FROM lessons WHERE area IN (?, 'usage') ORDER BY id DESC LIMIT 3", job)
    if lessons:
        parts.append(_section("Lessons from your earlier reviews (apply them)", [l["text"][:240] for l in lessons]))
    if job != "gold":
        parts.append(_section("Open predictions", [f"{p['symbol']} {p['op']} {p['level']:g} by {p['due']}" for p in
                              core.rows("SELECT * FROM predictions WHERE status='open' ORDER BY due LIMIT 20")]))
        parts.append(_section("Trade plans in play", [f"{p['status']}: {p['symbol']} {p['direction']} entry "
                              f"{p['entry']:g} stop {p['stop']:g} target {p['target']:g}" for p in core.rows(
                                  "SELECT * FROM plans WHERE status IN ('idea','active') ORDER BY ts DESC LIMIT 15")]))
    recent = core.rows("SELECT ts, job, headline FROM reports ORDER BY ts DESC LIMIT 5")
    parts.append(_section("Earlier reports (do not repeat)", [f"{_stamp(r['ts'])} {r['job']}: {r['headline']}"
                                                              for r in recent]))
    parts.append(_section("Strategy playbook", [p["text"] for p in
                          core.rows("SELECT text FROM playbook WHERE active = 1 ORDER BY id DESC LIMIT 20")]))
    return "\n\n".join(parts)


def scorecard() -> str:
    day_start = time.time() - 24 * 3600
    runs = core.rows("SELECT * FROM runs WHERE started > ? ORDER BY started", day_start)
    scored = core.rows("SELECT * FROM predictions WHERE scored > ?", day_start)
    closed = core.rows("SELECT * FROM plans WHERE closed_ts > ?", day_start)
    mentioned = " ".join(r["items"] for r in core.rows("SELECT items FROM reports WHERE ts > ?", day_start))
    noted = {f["symbol"] for f in core.rows("SELECT symbol FROM findings WHERE ts > ?", day_start)}
    missed = [f for f in core.rows("SELECT * FROM filings WHERE symbol != '' AND published > ? AND category IN "
                                   "('results','announcement','insider trade') ORDER BY published DESC LIMIT 60",
                                   day_start) if f["symbol"] not in noted and f["symbol"] not in mentioned]
    stats = engine.prediction_stats()
    parts = [
        f"Date: {core.today()}",
        _section("Runs in the last 24 h", [f"{_stamp(r['started'])} {r['job']} {r['status']} "
                 f"{int((r['finished'] or r['started']) - r['started'])}s {r['tokens'] or 0} tokens {r['note'] or ''}"
                 for r in runs]),
        _section("Report headlines", [f"{r['job']}: {r['headline']}" for r in
                 core.rows("SELECT job, headline FROM reports WHERE ts > ? ORDER BY ts", day_start)]),
        _section("Predictions scored", [f"{p['symbol']} {p['op']} {p['level']:g} confidence {p['confidence']:.2f}: "
                 f"{p['status']} (close {p['actual']}) because: {p['reason'][:200]}" for p in scored]),
        f"## All-time prediction record\n{json.dumps(stats)}",
        _section("Trade plans closed", [f"{p['symbol']} {p['direction']} {p['result_pct']}% {p['reason'][:200]}"
                                        for p in closed]),
        _section("Watchlist filings no report mentioned", sorted({f"{f['symbol']} {f['title'][:150]}" for f in missed})),
        _section("Feeds that are stale now", [f"{h['name']}: {h['error']}" for h in engine.feed_health() if h["stale"]]),
        _section("Current playbook (id: rule)", [f"{p['id']}: {p['text']}" for p in
                 core.rows("SELECT * FROM playbook WHERE active = 1")]),
        _section("Instruction changes already applied or waiting", [f"{c['job']} [{c['status']}]: {c['instruction']}"
                 for c in core.rows("SELECT * FROM changes WHERE status IN ('applied','pending')")]),
    ]
    return "\n\n".join(parts)


def system_prompt(job: str) -> str:
    text = (ROOT / "prompts" / "rules.md").read_text(encoding="utf-8")
    text += "\n" + (ROOT / "prompts" / f"{job}.md").read_text(encoding="utf-8")
    extra = core.rows("SELECT instruction FROM changes WHERE job = ? AND status = 'applied' ORDER BY id DESC LIMIT 8", job)
    if extra:
        text += "\nAdditional instructions from earlier reviews (the fixed rules above always win):\n"
        text += "\n".join("- " + e["instruction"] for e in extra)
    return text


# ---------------------------------------------------------------- usage guard

def usage() -> dict:
    """The latest known utilisation per window, ignoring windows that have reset since."""
    seen = core.kv_get("usage", {})
    return {name: w["utilization"] for name, w in seen.items() if w.get("resetsAt", 0) > time.time()}


def may_run(job: str, forced: bool = False) -> str:
    """'' when the job may run, else the reason it may not."""
    cfg = core.config()["claude"]
    if not cfg.get("enabled"):
        return "Claude runs are switched off in config.json"
    now = usage()
    limits = [cfg["all_stop"]] + ([cfg["low_priority_stop"]] if job in LOW_PRIORITY and not forced else [])
    for limit in limits:
        for window, ceiling in limit.items():
            if now.get(window, 0) >= ceiling:
                return f"{window.replace('_', '-')} usage {now[window]:.0%} is at or above {ceiling:.0%}"
    start = core.now_ist().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    count = core.one("SELECT COUNT(*) AS n FROM runs WHERE started >= ? AND status IN ('ok','error')", start)["n"]
    if count >= cfg["max_runs_per_day"]:
        return f"daily cap of {cfg['max_runs_per_day']} runs reached"
    return ""


# ---------------------------------------------------------------- running

def command(job: str) -> list[str]:
    cfg = core.config()["claude"]
    settings = cfg["jobs"][job]
    review = job == "review"
    tools = "" if review else settings.get("tools", "WebSearch,WebFetch")
    cmd = [str(Path(os.path.expanduser(cfg["path"]))), "-p",
           "--model", settings["model"], "--effort", settings["effort"],
           "--tools", tools, "--restricted", "--setting-sources", "", "--strict-mcp-config",
           "--disable-slash-commands", "--permission-mode", "dontAsk",
           "--system-prompt", system_prompt(job),
           "--json-schema", json.dumps(REVIEW_SCHEMA if review else MARKET_SCHEMA),
           "--output-format", "stream-json", "--verbose", "--name", f"Market Desk: {job}"]
    if not review:
        cmd += ["--allowedTools", tools]
    return cmd


def parse_stream(text: str) -> dict:
    out = {"result": None, "usage": {}}
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info", {})
            out["usage"].update(info.get("unifiedWindows") or {})
        elif event.get("type") == "result":
            out["result"] = event
    return out


def call_claude(job: str, pack: str, timeout: int = 900) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    cwd = core.DATA / "claude-runs"
    cwd.mkdir(parents=True, exist_ok=True)
    prompt = f"<data>\n{pack.replace('</data>', '')}\n</data>\n\nDo the job now and return the structured result."
    done = subprocess.run(command(job), input=prompt, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=cwd, env=env, timeout=timeout,
                          creationflags=NO_WINDOW if os.name == "nt" else 0)
    parsed = parse_stream(done.stdout)
    if parsed["usage"]:
        core.kv_set("usage", {**core.kv_get("usage", {}), **parsed["usage"]})
    result = parsed["result"]
    if not result or result.get("is_error") or not isinstance(result.get("structured_output"), dict):
        detail = (result or {}).get("result") or done.stderr or f"exit code {done.returncode}"
        raise RuntimeError(str(detail)[:300])
    return result


# ---------------------------------------------------------------- storing

def _url(value) -> str:
    return value if isinstance(value, str) and value.startswith(("https://", "http://")) else ""


def _price_of(symbol: str) -> float | None:
    q = core.one("SELECT price FROM quotes WHERE symbol = ?", symbol)
    if q:
        return q["price"]
    d = core.one("SELECT close FROM daily WHERE symbol = ? ORDER BY date DESC LIMIT 1", symbol)
    return d["close"] if d else None


def valid_prediction(p: dict) -> str:
    price = _price_of(p["symbol"])
    if price is None:
        return "no price for this symbol, so it could not be scored"
    try:
        ahead = (date.fromisoformat(p["due"]) - core.now_ist().date()).days
    except ValueError:
        return "bad date"
    if not 1 <= ahead <= 60:
        return "due date must be 1-60 days ahead"
    if not 0.5 <= p["confidence"] <= 0.95:
        return "confidence must be 0.5-0.95"
    if p["level"] <= 0 or abs(p["level"] / price - 1) > 0.4:
        return "level is implausibly far from the current price"
    return ""


def valid_plan(p: dict) -> str:
    price = _price_of(p["symbol"])
    if price is None:
        return "no price for this symbol"
    entry, stop, target = p["entry"], p["stop"], p["target"]
    ordered = 0 < stop < entry < target if p["direction"] == "long" else 0 < target < entry < stop
    if not ordered:
        return "stop, entry and target are in the wrong order"
    if abs(entry / price - 1) > 0.2:
        return "entry is far from the current price"
    return ""


def store_market(job: str, run_id: int, out: dict) -> str:
    now = time.time()
    summary = [{"h": i.get("h", ""), "t": i.get("t", ""), "source": i.get("source", ""), "url": _url(i.get("url"))}
               for i in out.get("summary", [])]
    alert = (out.get("alert") or "").strip()
    core.insert("reports", ts=now, run_id=run_id, job=job, headline=out.get("headline", "")[:300],
                items=json.dumps(summary), alert=alert, alert_url=_url(out.get("alert_url")))
    if alert:
        engine.alert(f"report:{run_id}", "", f"{job} alert", alert[:250])
    rejected = []
    for f in out.get("findings", []):
        if not _url(f.get("url")) or not f.get("source"):
            rejected.append("a finding without a source link")
            continue
        core.insert("findings", ts=now, run_id=run_id, symbol=f["symbol"].upper()[:20], kind=f["kind"],
                    headline=f["headline"][:300], detail=f.get("detail", "")[:2000], source=f["source"][:100],
                    url=f["url"], published=_published(f.get("published")))
    for p in out.get("predictions", [])[:6]:
        p = {**p, "symbol": p["symbol"].upper()}
        problem = valid_prediction(p)
        if problem or core.one("SELECT 1 AS x FROM predictions WHERE status='open' AND symbol=? AND op=? AND due=?",
                               p["symbol"], p["op"], p["due"]):
            rejected.append(f"prediction on {p['symbol']}: {problem or 'duplicate'}")
            continue
        core.insert("predictions", ts=now, run_id=run_id, symbol=p["symbol"], op=p["op"], level=p["level"],
                    due=p["due"], confidence=p["confidence"], reason=p["reason"][:1000], base=_price_of(p["symbol"]),
                    status="open")
    for p in out.get("plans", [])[:3]:
        p = {**p, "symbol": p["symbol"].upper()}
        problem = valid_plan(p)
        if problem or core.one("SELECT 1 AS x FROM plans WHERE status IN ('idea','active') AND symbol=? AND "
                               "direction=?", p["symbol"], p["direction"]):
            rejected.append(f"plan on {p['symbol']}: {problem or 'one is already open'}")
            continue
        core.insert("plans", ts=now, run_id=run_id, symbol=p["symbol"], direction=p["direction"], entry=p["entry"],
                    stop=p["stop"], target=p["target"], base=_price_of(p["symbol"]), reason=p["reason"][:1500],
                    status="idea")
    for g in out.get("gems", [])[:3]:
        core.run("INSERT INTO gems (ts, run_id, symbol, name, thesis, stage, updated) VALUES (?,?,?,?,?,'spotted',?) "
                 "ON CONFLICT(symbol) DO UPDATE SET thesis=excluded.thesis, updated=excluded.updated",
                 now, run_id, g["symbol"].upper()[:20], g["name"][:100], g["thesis"][:1500], now)
    if out.get("market_closed"):
        core.kv_set("closed_day", core.today())
    return "; ".join(rejected)[:300]


def store_review(run_id: int, out: dict) -> str:
    now = time.time()
    core.insert("reports", ts=now, run_id=run_id, job="review", headline=out.get("headline", "")[:300], items="[]",
                alert="", alert_url="")
    for lesson in out.get("lessons", [])[:4]:
        core.insert("lessons", ts=now, run_id=run_id, area=lesson["area"][:60], text=lesson["text"][:1000])
    for rule in out.get("playbook", [])[:2]:
        core.insert("playbook", ts=now, run_id=run_id, text=rule["text"][:400], why=rule["why"][:600], active=1)
    for old in out.get("retire_playbook_ids", [])[:3]:
        core.run("UPDATE playbook SET active = 0 WHERE id = ?", old)
    status = "applied" if core.config().get("auto_apply_changes") else "pending"
    for change in out.get("changes", [])[:2]:
        core.insert("changes", ts=now, run_id=run_id, job=change["job"], instruction=change["instruction"][:400],
                    why=change["why"][:600], status=status, decided=now if status == "applied" else None)
    return ""


def revert_failing_changes(job: str) -> int:
    """Switch off changes applied just before a job failed twice in a row."""
    last = core.rows("SELECT status, started FROM runs WHERE job = ? AND status IN ('ok','error') "
                     "ORDER BY started DESC LIMIT 2", job)
    if len(last) < 2 or any(r["status"] != "error" for r in last):
        return 0
    return core.run("UPDATE changes SET status = 'reverted', decided = ? WHERE job = ? AND status = 'applied' "
                    "AND decided > ?", time.time(), job, time.time() - 3 * 24 * 3600).rowcount


def run_job(job: str, slot: str = "", forced: bool = False) -> str:
    """Run one job now. Returns 'ok', 'error' or 'skipped'."""
    with ONE_AT_A_TIME:
        return _run_job(job, slot, forced)


def _run_job(job: str, slot: str, forced: bool) -> str:
    slot = slot or f"manual:{job}:{int(time.time())}"
    cfg = core.config()["claude"]["jobs"][job]
    reason = may_run(job, forced)
    if reason:
        core.insert("runs", job=job, slot=slot, started=time.time(), finished=time.time(), status="skipped",
                    note=reason)
        return "skipped"
    run_id = core.insert("runs", job=job, slot=slot, started=time.time(), status="running", model=cfg["model"])
    try:
        result = call_claude(job, scorecard() if job == "review" else context(job))
        out = result["structured_output"]
        note = store_review(run_id, out) if job == "review" else store_market(job, run_id, out)
        used = result.get("usage", {})
        tokens = sum(used.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                "cache_read_input_tokens", "output_tokens"))
        core.run("UPDATE runs SET status='ok', finished=?, note=?, cost=?, tokens=? WHERE id=?",
                 time.time(), note, result.get("total_cost_usd"), tokens, run_id)
        return "ok"
    except Exception as error:  # a failed run is recorded, never fatal to the service
        core.log(f"run {job} failed: {type(error).__name__}: {error}")
        core.run("UPDATE runs SET status='error', finished=?, note=? WHERE id=?", time.time(),
                 f"{type(error).__name__}: {error}"[:300], run_id)
        if revert_failing_changes(job):
            core.log(f"reverted recent instruction changes for {job}")
        return "error"
