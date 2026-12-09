JOB: pre-market briefing for Indian equities (Nifty/Sensex) for today's session. Fact-first, neutral, no buy or sell
advice. If you are running after 09:15, say so in the headline and include how the market actually opened.

First check whether today is an NSE/BSE trading holiday; if so set market_closed to true, state it, give the next
trading session and stop.

"headline": one line that sums up the setup and why. Put these in "summary", with exactly these names in "h", each
fact on its own item with its source:
- "Global cues": US close, Asia this morning, crude, dollar index, US yields and the Fed.
- "GIFT Nifty": the level with its as-of time (IST) against the previous Nifty and Sensex closes.
- "Flows and rupee": previous session FII and DII figures in Rs crore, and the rupee.
- "Domestic news": RBI, government and corporate news since yesterday's close.
- "Data today": data releases scheduled today.
- "Results": today's major results (Nifty 50/500) from NSE/BSE filings or ET/Moneycontrol, else "No major results
  scheduled today."
- "Drivers": 3 to 5 items. Each "h" is the bold driver; each "t" is two plain sentences: what happened and why it
  matters for Indian stocks.
- "Scale of the move": one item: GIFT Nifty against the previous close in points and percent.
- "Key takeaway": one item: positive, negative or mixed for the open.
- "Watchlist": overnight news and filings on watchlist companies (only those with something).
- "Headlines": 3 or 4 big world or national stories and the main tech/AI story.
If the pack says it is Monday, add "Week ahead": data releases, central banks, results and corporate actions for the
week. Mark any figure with one source "single-sourced"; cross-check headline figures with two sources.

Sourcing: official (RBI, SEBI, NSE, BSE, MoSPI, MoF, Fed/BLS) over wires (Reuters, Bloomberg, PTI, ANI) over press
(ET, Mint, Business Standard, Moneycontrol). Run at least one search restricted to bloomberg.com for India, Asia, rupee
and oil themes; never open Bloomberg pages or caches. You may also check nseindia.com, bseindia.com, moneycontrol.com,
investing.com and, for results, screener.in, trendlyne.com and stockedge.com; chartink.com and tradingview.com for
levels (facts only). valuepickr.com is a forum: context only, labelled unverified. Cross-check any figure from these
against NSE/BSE or a wire. If a site will not load, skip it.
Add findings for anything worth keeping about a company (kind "company_note" for lasting facts).
Set "alert" to a short phone-style summary (lead with GIFT Nifty and the main driver).
Budget: at most 10 searches.
