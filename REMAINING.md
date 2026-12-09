# What is left after PR #1 (merged 9 Dec 2026, 03:45 UTC)

PR #1 put the scanner, volume page, sectors and movers, the XTS client, the capture-script tests and the step 12 results
into `main`. This file lists what is still open and what was done in the same session but never reached `main`.

## Still open

### Needs the Windows PC
1. **Restart the service** so it loads the new code (it reads code only at start), then run `desk.py backfill`,
   `desk.py scan`, `desk.py backtest all`, `desk.py backtest prune`, and open `#scanner`.
2. **Watch the scan loop through one market day.** The five schedules (every minute 09:16 to 15:30, daily categories every
   5 minutes, BTST and STBT every minute 15:00 to 15:25, a snapshot at 15:36, a final scan after 18:00 once the NSE price
   file is in) are covered by unit tests only; none has run inside the real service.
3. **Delivery %** is empty in the scratch run because the NSE price-file collector was not run there; check it fills on the
   PC.

### Needs you
4. **A screener.in fundamentals CSV** (Data page, "Fundamentals import"). Without it the 11 strategies that need
   fundamentals, T18 and F01 to F10, can never fire.
5. **Affle in the AI theme.** Its own company summary does not mention AI. Keep or drop it in `config.json` "themes".
6. **The fork `Dv04/market-desk` is no longer needed.** PRs #1 and #2 came from it because Dv04 then had no push access.
   Dv04 now has write access to `rajvasa83/market-desk`, and from 9 Dec 2026 changes go straight to `main` with no PR. The
   fork is kept for now; delete it whenever you like.

### Waiting on Marwadi
7. **XTS keys.** When Marwadi enables the market-data API: save the keys with `Add Marwadi API keys.cmd`, run
   `desk.py xts-check`, restart. Still unchecked against Marwadi's own server: the address, the speed, and the futures rows
   of the master file (Symphony's header and example for those rows disagree, so they are matched by content). This also
   fills the Volume page's order-book buy and sell column and the optional `xts_mcx` futures.
8. **The tab script on the real portfolio page.** It needs your login. Open the portfolio once; if the Data page shows
   nothing, the page markup differs and `tables()` in `browser/marwadi-capture.template.js` is the place to change.

### Known soft spots
9. **Backtests are in-sample** (20 stocks, 2 years of daily bars; intraday rules have about 5 sessions of 1-minute bars).
   The 149 strategies still on are not proven profitable. B08 needs 60-minute bars that are not stored.
10. **IRBINVIT and INDIGRID show no volume ratio** because their 20-day average volume came out as zero in the scratch
    data. The cause was not investigated (Yahoo may report zero volume for them).

## Done in the session but not in `main` before this PR
- **`tools/live_sector_check.py`** (new here): the live check of the 11 Yahoo sector indices. Run on 9 Dec 2026 at 09:35
  India time with the market open: 11 of 11 sector indices had a live quote, all 0.0 minutes old, and Yahoo's day change
  differed from the change against NSE's last official close by 0.32 points at most (Realty 0.32, Energy 0.23, Auto 0.21,
  the rest below 0.2). Nothing flagged. Yahoo and NSE close differ a little, as the Sectors page says.
- **`COMPARE-ambinatics.md`** (new here): 25 features ambinatics.com has that Market Desk does not.
- **Theme check:** every symbol in `config.json` "themes" exists in the NSE list and each company's own business summary
  mentions its theme, except Affle (item 5).
- **Outside the repo:** one line appended to `~/dhi-fleet/workstreams/INBOX.md` on 8 Dec 2026 about this work; scratch
  scripts and scratch data folders under the job's tmp folder (not kept).
