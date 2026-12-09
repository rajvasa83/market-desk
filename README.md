# Market Desk

Dashboard: **http://127.0.0.1:8790/** (this PC only). The design is in `PLAN.md`.

## Everyday use
- It starts by itself. Use **Hibernate** at night so it can wake at 08:15; keep the charger in.
- **Trade plans** arrive as ideas. Press *Activate* to get alerts at their levels.
- **Changes** holds the nightly review's proposals. Approve or reject them.
- **News** shows headlines for your stocks and the market. Alerts pop up by themselves.
- Stocks page: add a stock, or paste a holdings CSV.

## Commands (PowerShell, in this folder)
    .venv\Scripts\python.exe desk.py status
    .venv\Scripts\python.exe desk.py run close
    .venv\Scripts\python.exe -m unittest discover -s tests
    .venv\Scripts\python.exe desk.py scan [cat]        # run the strategy scanner once
    .venv\Scripts\python.exe desk.py backtest [id|all] # replay the rules over stored history, with costs
    .venv\Scripts\python.exe desk.py backfill          # 2 years of Yahoo daily bars for the watchlist
    .venv\Scripts\python.exe desk.py backfill-market   # about 260 NSE price files, for the market-wide scan
    .\autostart.ps1            # set up automatic start
    .\autostart.ps1 -Remove    # undo it

## Settings (`config.json`)
- `claude.enabled`: false stops all Claude runs; data collection carries on.
- `holidays`: NSE holidays as "YYYY-MM-DD" (the runs also detect them).
- `ntfy_topic`: for phone alerts, install the ntfy app, pick a long random topic name, subscribe to it and put it here.
- `auto_apply_changes`: true lets the nightly review's changes apply without approval.
- `market_scan`: true also scans every NSE stock (close of 50 or more, 5 crore daily turnover) after the evening
  price file. Run `desk.py backfill-market` once first.

## Scanner, Volume and charts
- **Scanner** lists signals from the 191 rules in `strategies/strategies.toon` (screens, not advice). *Make plan* turns one
  into a trade-plan idea. Star a strategy to get alerts; switch off the ones whose backtest is negative.
- **Volume** shows volume against normal, turnover, VWAP and delivery for each stock.
- The stock page has a candle chart (D, 15m, 5m) with the signals marked.
- **Sectors** ranks the NSE sector indices against Nifty 50 for 1 day, 1 week, 2 weeks and 1 month, with the change in rank
  since last week, then industries across the Nifty Total Market list and your own themes (`themes` in `config.json`).
- **Movers** lists the top 20 gainers and losers for the same periods, for the 751 companies or every NSE share
  (`movers` in `config.json` sets the price and turnover floor). Splits and bonuses are adjusted and tagged.
- Both read NSE's evening files (index closes, price file, company list), so they update after about 18:00.
- **Fundamentals** (Data page): paste a screener.in CSV export to switch on the F rules and T18.
- Scanner results use no Claude usage. Signals never count as watchlist alerts for the hourly run.

## Optional: read holdings from your Marwadi tab
1. `.venv\Scripts\python.exe desk.py browser-script` writes `data\marwadi-capture.user.js`.
2. Install the Tampermonkey extension, create a new script and paste that file's contents.
3. Open your Marwadi portfolio. The Data page shows what was read.

It only reads. `tests/test_capture.py` runs it in headless Chrome against fixture holdings pages (an HTML table and an ARIA grid) and sends what it reads to the real server. It has not seen Marwadi's own pages, which need your login: if the Data page shows nothing after you open the portfolio, the page markup differs and the script's `tables()` selector is the place to change.

## Optional: Marwadi XTS prices (when Marwadi enables the market-data API)
1. Double-click `Add Marwadi API keys.cmd` and save the app key, secret key and the https address Marwadi gives you.
2. `.venv\Scripts\python.exe desk.py xts-check` logs in, loads the instrument master and fetches one round of quotes, and
   prints each step. Fix whatever it names before restarting the service.
3. Restart the service. From then on `xts_prices` fetches last price, day change and the touchline every 30 seconds from
   08:55 to 15:45 on trading days. A Marwadi quote replaces Yahoo's whenever it is newer; Yahoo keeps running as the
   fallback. The Volume page gains an "Order book buy / sell" column: the total quantity waiting to buy and to sell, which
   is not the traded volume split.
4. MCX: add `"xts_mcx": {"GOLD-MCX": "GOLD"}` to `config.json` (our symbol, then the MCX underlying) to quote the nearest
   unexpired future as its own symbol. It is kept apart from the existing GOLD and SILVER (spot, US dollars an ounce).

With no keys saved nothing here runs and the feed is not listed. Without Marwadi's server to hit, the client is tested
against a stand-in built from Symphony's published API file (`tests/test_xts.py`); the address, the speed and the futures
rows of the master file are unchecked until `xts-check` runs on the PC.

## If something looks wrong
The Runs page shows each run and feed. The log is `data\desk.log`. Backups are in `data\backups`.

## Commodities, news dates, briefing (Dec 2026)
- **Commodities**: GOLD/SILVER spot live every 15 s (gold-api.com). WTI, NATGAS, COPPER, PLATINUM, BRENT via Yahoo futures (~10 min late). Daily-bar scan of 7 commodities every 30 min round the clock (`config.json` -> `commodities`); sudden-move alerts per `commodity_sudden_percent`. Open `#/stock/WTI` etc. for chart, signals, news.
- **News**: every list sorts by publication time; articles older than 7 days are dropped; no per-feed caps. Per company: Google + Bing + Yahoo, every 3 min. Claude findings carry the source's own date (`findings.published`).
- **Filings page**: corporate actions show the record date (NSE stamps the feed refresh time, not the announcement time).
- **Briefing**: `prompts/morning.md` produces the Global cues / GIFT Nifty / Flows / Domestic / Data / Results / Drivers / Scale / Takeaway format.
- **Run cost**: gold/hourly runs use WebSearch only; close runs on Sonnet; the last 3 lessons for a job are fed into its next run.
- **Holdings**: on a watched stock's page, enter shares and average price (stays local).
