# Features ambinatics.com has that Market Desk does not

Source: the public pages of https://ambinatics.com (22 pages and two stock pages), read on 9 Dec 2026 at about 09:30 India
time. Nothing behind a login was seen. Every figure below is the site's own claim. The site is an autonomous paper-trading
fund ("Jain PMS") where AI agents research, trade on paper and are scored; Market Desk is a local research dashboard that
never trades. The pages were not saved in the repo.

## Paper trading and capital
1. **Paper books that trade by themselves.** About 14 separate desks, each with its own capital, entries, exits, win rate
   and return since start. Ours tracks plans you activate and raises alerts; nothing trades.
2. **Plans enforced every minute.** Target 1, target 2, a stop, profit-lock steps (+4% moves the stop to break-even) and an
   exit-by time per trade; day-book targets scale to the stock's daily range. Ours only alerts when a level is crossed.
3. **A CIO agent that moves paper capital between books** weekly, within hard limits (plus or minus 25% per book, 0.25x to
   2x of base).
4. **A back-test gate that sizes trades by proven record.** An agent call type earns full size only after 30 scored calls
   averaging +0.5% or better versus Nifty over 5 days after cost; otherwise quarter size or none.
5. **Shadow mode and promotion.** Ideas are recorded and scored before they may feed any desk.
6. **A fund-style overview:** assets under management, total P&L, equity curve, open positions, market regime label,
   client portal.
7. **Mandate books:** intraday, tactical (7 days), swing (15 days), positional (30 days), a long-term compounders book
   (32 names) and a gold and silver ETF book.
8. **A gems book with explicit rules:** starter sizes, adds only into strength, trims at targets, sector and theme caps.

## Research agents
9. **A research page per stock, built on demand (about Rs 3 to 6, cached 24 hours).** Bull and bear analysts argue from the
   data and a referee scores them; each claim is marked SUPPORTED, PARTLY or not; management promises are read against
   delivery; 1-year and 5-year views with a chance of beating Nifty; catalysts; risks; "what would change this view".
   Ours has a chart, signals and notes.
10. **Company files with bear, base and bull fair values**, a one-line summary and a compliance flag: 400 files, refreshed
    weekly. Ours is a notes page per company.
11. **A filing reader.** Every NSE announcement is classified (routine, triaged out, material); material ones are read and
    judged with the order value as a share of market cap and revenue, a verdict and second-order effects on peers.
12. **Results intelligence:** a results calendar, an expectation range built before the result, a beat or miss verdict
    after, and read-across to peers.
13. **A multibagger agent:** 1,512 companies mapped to 46 themes, scored (theme 35, industry growth 10, reachability 15,
    numbers 15, AI review 25), structural and cyclical lanes. Our themes are a price-based group list.
14. **A trigger watchlist:** each name has a named trigger and a "breaks if" condition, checked weekly (MET, BUILDING, NOT
    YET, BROKEN), a staged buy plan in thirds and a "ready to buy now" list. Ours has manual stages on the Gems page.
15. **A market map:** a daily regime read (FII and DII flows, breadth, VIX, oil, gold, dollar, rupee, yields) and the
    sectors and stocks each driver helps or hurts, short and long term.
16. **A compliance screen:** an AI classifies about 750 liquid stocks as compliant, not compliant or uncertain by the share
    of excluded business activities; the uncertain ones queue for a human ruling.

## Live and discovery
17. **Per-shock analysis.** Each volume and price shock gets an AI explanation of why it moved, a verdict (swing candidate,
    day trade only, avoid, watch), an entry, target and stop, and the actual result 5 days later. Our spike flag has no
    analysis behind it.
18. **A discovery radar** that builds twice a day (maths first, then Haiku, then Sonnet with web search) and a live events
    tape.
19. **A ranked "what the desk would buy or short now" list** with a state per name (open, armed, watched).

## Scoring and learning
20. **An AI scorecard over every judgement:** 22,664 judgements scored against Nifty at 1 day, 5 days and the horizon, by
    module and verdict. We score only predictions and plans.
21. **Winners' exam and capture rate.** Weekly, each 15%+ mover is examined for what was knowable beforehand, which agent
    should have caught it, why it was missed, and a lesson; a separate page counts movers seen and traded; a per-agent skill
    report card.
22. **A full change log:** version, evidence that triggered the change, the measure it is judged by, live readings. Our
    Changes page lists proposals awaiting approval.

## Operations
23. **A broker data feed with its health shown** (Fyers primary, Yahoo fallback, last success and last error). Ours is Yahoo
    only until Marwadi enables XTS (built, off until keys are saved).
24. **AI spend caps per module, shown on the page.** Ours has a usage guard but does not show it per module.
25. **A JSON export for each page and a link-key Approve and Reject flow** (mentioned on the Finds page; not seen).

## Caution
The site's own gate page shows most agents at "WATCH 0.00x": for example its filing agent's BUY calls average -2.49% versus
Nifty over 5 days (114 scored calls). The features exist; the site does not yet show a trading edge from them.

## What Market Desk has that the pages did not show
The 191-rule scanner with backtests, the Volume page, sector, industry and mover rankings from NSE files, local-only
operation with no orders and no broker passwords.
