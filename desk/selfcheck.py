"""Daily self-check: finds what is broken or out of date and lists it on the Home page. No Claude usage, no changes made.

It only looks. New commits on GitHub are reported, never pulled; a newer library is reported, never installed."""
import json
import os
import subprocess
import sys
import time
import urllib.request

from . import core, engine

PAGES = ["home", "news", "stocks", "scanner", "volume", "sectors", "movers", "findings", "predictions", "runs", "data",
         "filings", "changes", "live"]
LIBRARIES = ["yfinance", "pandas", "numpy"]


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=core.ROOT, capture_output=True, text=True, timeout=60)
    return done.stdout.strip() if done.returncode == 0 else ""


def pages_slow_or_failing() -> list[str]:
    port, bad = core.config()["port"], []
    for page in PAGES:
        start = time.time()
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/{page}", timeout=15).read()
        except Exception as error:
            bad.append(f"page {page} fails: {type(error).__name__}")
            continue
        if time.time() - start > 5:
            bad.append(f"page {page} is slow ({time.time() - start:.0f} s)")
    return bad


def new_commits() -> list[str]:
    if not _git("fetch", "--quiet", "origin"):
        pass  # fetch prints nothing on success
    behind = _git("log", "--format=%an: %s", "HEAD..origin/main")
    return [f"new on GitHub, not pulled: {line}" for line in behind.splitlines()[:5]]


def newer_libraries() -> list[str]:
    done = subprocess.run([sys.executable, "-m", "pip", "list", "--outdated", "--format=json"], capture_output=True,
                          text=True, timeout=120)
    try:
        found = json.loads(done.stdout)
    except ValueError:
        return []
    return [f"newer {p['name']}: {p['version']} -> {p['latest_version']} (not installed)"
            for p in found if p["name"].lower() in LIBRARIES]


def run() -> int:
    """Returns how many problems it found. Library checks run weekly, GitHub daily, the rest every time."""
    issues = [f"feed {f['name']} is stale: {f['error'] or 'no data'}" for f in engine.feed_health() if f["stale"] and f["name"] != "selfcheck"]
    issues += pages_slow_or_failing()
    if not os.environ.get("MARKET_DESK_OFFLINE"):
        last = core.kv_get("selfcheck_slow", {})
        if time.time() - last.get("git", 0) > 86400:
            issues_git = new_commits()
            core.kv_set("selfcheck_slow", {**last, "git": time.time(), "git_issues": issues_git})
            last = core.kv_get("selfcheck_slow", {})
        if time.time() - last.get("libs", 0) > 7 * 86400:
            core.kv_set("selfcheck_slow", {**last, "libs": time.time(), "lib_issues": newer_libraries()})
            last = core.kv_get("selfcheck_slow", {})
        issues += last.get("git_issues", []) + last.get("lib_issues", [])
    core.kv_set("selfcheck", {"at": time.time(), "issues": issues})
    for issue in issues:
        if issue.startswith(("page", "feed")):
            engine.alert(f"selfcheck:{core.today()}:{issue[:60]}", "", "desk health", issue, push=False)
    return len(issues)
