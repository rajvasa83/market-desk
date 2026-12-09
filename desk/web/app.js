'use strict';
// All outside text is placed with textContent (never as HTML), and only http(s) links become links.
const PAGES = [['home', 'Home'], ['news', 'News'], ['strategy', 'Strategy'], ['stocks', 'Stocks'], ['scanner', 'Scanner'], ['proof', 'Proof'], ['scores', 'Scores'], ['volume', 'Volume'], ['sectors', 'Sectors'], ['movers', 'Movers'], ['files', 'Company files'],
  ['findings', 'Findings'], ['plans', 'Trade plans'], ['live', 'Live watch'], ['predictions', 'Predictions'],
  ['lessons', 'Lessons'], ['gems', 'Gems'], ['filings', 'Results & filings'], ['data', 'Data'], ['runs', 'Runs'],
  ['changes', 'Changes']];

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) node.append(kid);
  return node;
}
const link = (url, text) => /^https?:\/\//.test(url || '') ? el('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, text || 'source') : el('span', {}, text || '');
const when = (t) => t ? new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }).format(t * 1000) : '—';
const num = (v, d = 2) => v === null || v === undefined ? '—' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: d });
const pct = (v) => v === null || v === undefined ? el('span', { class: 'muted' }, '—') : el('span', { class: v >= 0 ? 'up' : 'down' }, (v >= 0 ? '+' : '') + Number(v).toFixed(2) + '%');
const muted = (...t) => el('div', { class: 'muted' }, ...t);
const empty = (t) => el('div', { class: 'card muted' }, t);
const h2 = (t) => el('h2', {}, t);
const card = (...kids) => el('div', { class: 'card' }, ...kids);
const stockLink = (s) => el('a', { href: '#stock/' + encodeURIComponent(s) }, s);

function table(heads, rows, none = 'Nothing yet.') {
  if (!rows.length) return empty(none);
  return el('div', { class: 'scroll' }, el('table', {},
    el('tr', {}, heads.map((h) => el('th', { class: h.startsWith('>') ? 'r' : null }, h.replace(/^>/, '')))),
    rows.map((r) => el('tr', {}, r.map((c, i) => el('td', { class: heads[i].startsWith('>') ? 'r' : null }, c ?? '—'))))));
}

async function post(body) {
  const res = await fetch('/api/action', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Desk': '1' }, body: JSON.stringify(body) });
  if (res.status === 401) { location.reload(); return; }
  const out = await res.json();
  if (!out.ok) alert(out.error || 'That did not work.');
  else if (out.message) alert(out.message);
  else if (out.count) alert(out.count + ' holdings imported.');
  draw(true);
}
const button = (text, body) => el('button', { onclick: () => post(body) }, text);

function reportCard(r) {
  let group = null;
  const items = [];
  for (const i of r.items) {
    if (i.h !== group) { group = i.h; items.push(el('h2', {}, group)); }
    items.push(el('div', { class: 'item' }, i.t, ' ', i.url ? link(i.url, i.source || 'source') : muted(i.source || '')));
  }
  return card(el('b', {}, r.headline), muted(r.job + ' · ' + when(r.ts)), r.alert ? el('div', { class: 'warn' }, '⚠ ' + r.alert) : null, items);
}
const findingItem = (f) => el('div', { class: 'item' }, el('b', {}, f.symbol ? stockLink(f.symbol) : '', ' ', f.headline),
  f.detail ? el('div', {}, f.detail) : null, muted(f.kind.replace('_', ' ') + ' · ' + when(f.published || f.ts) + ' · '), f.url ? link(f.url, f.source) : muted(f.source));
const verdictTag = (v) => !v ? el('span', { class: 'muted' }, 'not tested') : el('span', { class: 'tag ' + (v === 'Proven edge' ? 'up' : v === 'Promising' ? '' : v === 'Loses money' || v === 'Looks like luck' ? 'down' : 'muted') }, v.replace(/ /g, '\u00a0'));
const range = (a, b) => a === null || a === undefined ? '—' : num(a, 1) + '–' + num(b, 1);
const recordDate = (f) => { const m = /RECORD DATE:\s*(\d{2}-[A-Za-z]{3}-\d{4})/.exec(f.title || ''); return m ? m[1] : null; };
const filingRow = (f) => [el('span', {}, when(f.published), recordDate(f) ? el('div', { class: 'muted' }, 'Record date ' + recordDate(f)) : null), f.symbol ? stockLink(f.symbol) : f.company, f.category, f.url ? link(f.url, f.title || 'open') : f.title];
const alertRows = (alerts) => table(['When', 'Stock', 'Alert'], alerts.map((a) => [when(a.published || a.ts), a.symbol ? stockLink(a.symbol) : '', a.message]), 'No alerts yet.');
const usageText = (u) => 'Claude usage: 5-hour ' + (u.five_hour === undefined ? '—' : Math.round(u.five_hour * 100) + '%') + ' · 7-day ' + (u.seven_day === undefined ? '—' : Math.round(u.seven_day * 100) + '%');
const priceCards = (quotes) => el('div', { class: 'grid' }, quotes.filter((q) => q.price !== undefined).map((q) =>
  card(muted(q.name), el('div', { class: 'num' }, num(q.price)), pct(q.change_pct), muted(when(q.asof)))));

const SVG = 'http://www.w3.org/2000/svg';
function svg(tag, attrs, ...kids) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) node.setAttribute(k, v);
  for (const kid of kids) node.append(kid);
  return node;
}
const barTime = (t, tf) => tf === 'D' ? new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short' }).format(t * 1000) : when(t);

// Candles, volume, EMA20/50, level lines and signal markers. Attributes only: the CSP forbids inline style.
function svgChart(ch) {
  if (!ch.bars.length) return empty(ch.status);
  const W = 900, H = 360, PW = 840, TOP = 10, PH = 260, VT = 284, VH = 76;
  const css = getComputedStyle(document.body);
  const colour = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
  const up = colour('--up', '#12703c'), down = colour('--down', '#b3261e'), accent = colour('--accent', '#2b5fd9');
  const muted = colour('--muted', '#6c6c66'), warn = colour('--warn', '#8a5a00'), line = colour('--line', '#e2e2dd');
  const n = ch.bars.length, step = PW / n, bw = Math.max(1, step * 0.6);
  let lo = Math.min(...ch.bars.map((b) => b.l)), hi = Math.max(...ch.bars.map((b) => b.h));
  const span = hi - lo || 1;
  const levels = [[ch.hhv20, '20-bar high', up, '6 4'], [ch.llv20, '20-bar low', down, '6 4'], [ch.hhv63, '63-bar high', up, '2 3'],
    [ch.sh1, 'swing high', warn, '1 3'], [ch.sl1, 'swing low', warn, '1 3']].filter(([v]) => v !== null && v >= lo - 0.15 * span && v <= hi + 0.15 * span);
  for (const [v] of levels) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  const y = (p) => TOP + (hi - p) / (hi - lo || 1) * (PH - TOP);
  const x = (i) => (i + 0.5) * step;
  const vmax = Math.max(...ch.bars.map((b) => b.v || 0)) || 1;
  const root = svg('svg', { class: 'chart', viewBox: `0 0 ${W} ${H}`, width: '100%', role: 'img' });
  for (let g = 0; g <= 4; g++) {
    const p = lo + (hi - lo) * g / 4;
    root.append(svg('line', { x1: 0, x2: PW, y1: y(p), y2: y(p), stroke: line, 'stroke-width': 1 }),
      svg('text', { x: PW + 4, y: y(p) + 4, 'font-size': 11, fill: muted }, num(p)));
  }
  ch.bars.forEach((b, i) => {
    const colourOf = b.c >= b.o ? up : down;
    root.append(svg('line', { x1: x(i), x2: x(i), y1: y(b.h), y2: y(b.l), stroke: colourOf, 'stroke-width': 1 }),
      svg('rect', { x: x(i) - bw / 2, y: Math.min(y(b.o), y(b.c)), width: bw, height: Math.max(1, Math.abs(y(b.o) - y(b.c))), fill: colourOf }),
      svg('rect', { x: x(i) - bw / 2, y: VT + VH - (b.v || 0) / vmax * VH, width: bw, height: (b.v || 0) / vmax * VH, fill: colourOf, 'fill-opacity': 0.45 }));
  });
  for (const [vals, stroke] of [[ch.ema20, accent], [ch.ema50, muted]]) {
    const pts = vals.map((v, i) => v === null ? null : x(i) + ',' + y(v)).filter(Boolean).join(' ');
    if (pts) root.append(svg('polyline', { points: pts, fill: 'none', stroke, 'stroke-width': 1.5 }));
  }
  for (const [v, label, stroke, dash] of levels) {
    root.append(svg('line', { x1: 0, x2: PW, y1: y(v), y2: y(v), stroke, 'stroke-width': 1, 'stroke-dasharray': dash }),
      svg('text', { x: 3, y: y(v) - 3, 'font-size': 10, fill: stroke }, label + ' ' + num(v)));
  }
  for (const m of ch.signals) {
    let i = -1;
    ch.bars.forEach((b, j) => { if (b.t <= m.t) i = j; });
    if (i < 0) continue;
    const long = m.side === 'long', b = ch.bars[i];
    const py = long ? y(b.l) + 3 : y(b.h) - 3, dy = long ? 9 : -9;
    root.append(svg('polygon', { points: `${x(i)},${py} ${x(i) - 5},${py + dy} ${x(i) + 5},${py + dy}`, fill: long ? up : down },
      svg('title', {}, m.id + ' ' + m.name + ' (' + m.side + ')')));
  }
  root.append(svg('text', { x: 0, y: VT - 4, 'font-size': 11, fill: muted }, barTime(ch.bars[0].t, ch.tf)),
    svg('text', { x: PW, y: VT - 4, 'font-size': 11, fill: muted, 'text-anchor': 'end' }, barTime(ch.bars[n - 1].t, ch.tf)));
  return root;
}

let scanCat = '', scanSide = '', scanState = '', stratOpen = false, volSort = 'symbol';
let period = '1w', moversAll = false, newsStock = '';
const PERIOD_NAMES = [['1d', '1 day'], ['1w', '1 week'], ['2w', '2 weeks'], ['1m', '1 month']];
const signed = (v, d = 2) => v === null || v === undefined ? el('span', { class: 'muted' }, '—') : el('span', { class: v >= 0 ? 'up' : 'down' }, (v >= 0 ? '+' : '') + Number(v).toFixed(d));
const moved = (n) => n === null || n === undefined ? '—' : n === 0 ? '·' : el('span', { class: n > 0 ? 'up' : 'down' }, (n > 0 ? '▲ ' : '▼ ') + Math.abs(n));
const periodPicker = () => choose(PERIOD_NAMES, period, (v) => { period = v; });
const nameRet = (x) => x ? el('span', {}, stockLink(x.symbol), ' ', signed(x.ret, 1)) : '—';
const choose = (options, value, set) => el('select', { onchange: (e) => { set(e.target.value); draw(true); } },
  options.map(([v, t]) => el('option', { value: v, selected: v === value }, t)));
const sideTag = (s) => el('span', { class: s === 'long' ? 'up' : 'down' }, s);
const stateTag = (s) => el('span', { class: s.provisional ? 'tag warn' : 'tag' }, s.provisional ? 'provisional' : 'final');
const signalRows = (list, plan) => list.map((s) => [when(s.ts), stockLink(s.symbol), s.strategy + ' ' + s.name, s.cat, sideTag(s.side), num(s.price), num(s.stop), num(s.target), stateTag(s),
  plan && s.stop !== null && s.target !== null ? button('Make plan', { type: 'signal_to_plan', id: s.id }) : null]);
const liveBlock = (live) => {
  const rows = (list) => list.map((m) => [stockLink(m.symbol), m.name, num(m.price), signed(m.change_pct)]);
  const heads = ['Stock', 'Company', '>Price', '>Change today'];
  return [h2('Live now'), live && live.tracked ? muted('Moves so far today, from Yahoo\'s live feed, for shares that traded in the last 15 minutes (' + live.tracked + ' tracked).') : muted('Waiting for the live feed. It only runs while the market is open.'),
    el('div', { class: 'cols' }, card(el('b', {}, 'Rising'), table(heads, rows(live ? live.gainers : []), 'None yet.')), card(el('b', {}, 'Falling'), table(heads, rows(live ? live.losers : []), 'None yet.'))),
    h2('End of day, from NSE files')];
};
const signalHeads = ['When', 'Stock', 'Strategy', 'Category', 'Side', '>Price', '>Stop', '>Target', 'Status', ''];

const views = {
  home: (d) => [
    muted(usageText(d.usage)),
    d.pending ? card(el('a', { href: '#changes' }, d.pending + ' instruction change(s) waiting for your decision')) : null,
    d.health && d.health.issues && d.health.issues.length ? card(el('b', {}, 'Desk self-check found ' + d.health.issues.length + ' thing(s)'), d.health.issues.map((i) => el('div', { class: 'warn' }, i)), muted('Checked ' + when(d.health.at) + '. It only looks; nothing is changed or installed for you.')) : null,
    d.feeds.some((f) => f.stale) ? el('div', { class: 'warn' }, 'Stale feeds: ' + d.feeds.filter((f) => f.stale).map((f) => f.name).join(', ')) : muted('All feeds are fresh.'),
    h2('Prices'), priceCards(d.quotes.slice(0, 13)),
    h2('Run a job now'), el('div', { class: 'row' }, ['morning', 'hourly', 'close', 'gold', 'review'].map((j) => button(j, { type: 'run_job', job: j }))),
    h2('Latest reports'), d.reports.length ? el('div', { class: 'cols' }, d.reports.map(reportCard)) : empty('No Claude run has finished yet.'),
    h2('Alerts'), alertRows(d.alerts),
  ],
  news: (d) => {
    const rows = (list) => list.map((n) => [when(n.published), n.symbols ? stockLink(n.symbols.split(',')[0]) : '', link(n.url, n.title), n.source]);
    return [h2('Big market events'), alertRows(d.alerts),
      h2('Your stocks'), el('div', { class: 'row' }, choose([['', 'All my stocks'], ...[...new Set(d.mine.map((n) => n.symbols.split(',')[0]))].sort().map((s) => [s, s])], newsStock, (v) => { newsStock = v; })),
      muted('Newest first, by the time the article was published. ' + d.mine.length + ' articles from the last 7 days.'),
      table(['Published', 'Stock', 'Headline', 'Source'], rows(d.mine.filter((n) => !newsStock || n.symbols.split(',').includes(newsStock))), 'No company headlines yet.'),
      h2('Market'), table(['When', 'Stock', 'Headline', 'Source'], rows(d.market))];
  },
  strategy: (d) => {
    const input = el('input', { size: 70, placeholder: 'Add your own rule…' });
    return [muted('Rules the runs are told to follow. The nightly review adds and retires them; you have the last word.'),
      el('div', { class: 'row' }, input, el('button', { onclick: () => post({ type: 'playbook_add', text: input.value }) }, 'Add')),
      table(['Rule', 'Why', 'Added', ''], d.playbook.map((p) => [el('span', { class: p.active ? null : 'muted' }, p.text), p.why, when(p.ts),
        button(p.active ? 'Retire' : 'Restore', { type: 'playbook_toggle', id: p.id })]), 'No rules yet. The first nightly review will start the list.')];
  },
  scanner: (d) => {
    const shown = d.signals.filter((s) => (!scanCat || s.cat === scanCat) && (!scanSide || s.side === scanSide)
      && (!scanState || (scanState === 'provisional') === !!s.provisional));
    const found = Object.entries(d.counts).map(([c, n]) => c + ' ' + n).join(' · ');
    return [muted('Screens from standard technical rules, not advice. Last 3 days. ' + (d.scan_last.at ? 'Last scan ' + when(d.scan_last.at) + '.' : 'No scan has run yet.') + (found ? ' ' + found : '')),
      el('div', { class: 'row' },
        choose([['', 'All categories'], ...d.categories.map((c) => [c, c])], scanCat, (v) => { scanCat = v; }),
        choose([['', 'Both sides'], ['long', 'Long'], ['short', 'Short']], scanSide, (v) => { scanSide = v; }),
        choose([['', 'Final and provisional'], ['final', 'Final'], ['provisional', 'Provisional']], scanState, (v) => { scanState = v; }),
        button('Scan now', { type: 'scan_now' }), button('Switch off losers', { type: 'backtest_prune' })),
      table(signalHeads, signalRows(shown, true), 'No signals match.'),
      el('details', { open: stratOpen, ontoggle: (e) => { stratOpen = e.target.open; } }, el('summary', {}, 'All ' + d.strategies.length + ' strategies'),
        table(['Id', 'Strategy', 'Cat', 'Side', 'TF', 'Proof', 'On', 'Star', 'Last fired', '>Win %', '>Avg %', '>Trades'], d.strategies.map((s) => [s.id, s.name, s.cat, s.side, s.tf, verdictTag(s.verdict),
          button(s.enabled ? 'On' : 'Off', { type: 'strategy_toggle', id: s.id }), button(s.starred ? '★' : '☆', { type: 'strategy_star', id: s.id }),
          s.last_fired ? when(s.last_fired) : '—', num(s.win_pct, 1), num(s.avg_pct, 2), s.trades === null ? '—' : el('span', { title: s.bt_note || '' }, num(s.trades, 0))])))];
  },
  proof: (d) => {
    const s = d.summary || {}, v = s.verdicts || {};
    return [muted('Nobody can predict markets perfectly, and most rules that look good on past prices are luck. This page shows how much of each rule can be believed: how many trades it rests on, how uncertain the result is, whether it beats random entry on the same stocks, whether it still works on its most recent trades, and whether it survives allowing for how many rules were tried.'),
      card(el('b', {}, s.ran ? 'Last full test ' + when(s.ran) + ': ' + s.rules_tested + ' rules on ' + s.stocks + ' stocks' : 'The full test has not run yet'),
        s.ran ? muted('Proven edge ' + (v['Proven edge'] || 0) + ' · Promising ' + (v['Promising'] || 0) + ' · Looks like luck ' + (v['Looks like luck'] || 0) + ' · Loses money ' + (v['Loses money'] || 0) + ' · Too few trades ' + (v['Too few trades'] || 0) + '. With ' + s.rules_tested + ' rules tested about ' + s.expected_lucky_winners + ' would look like winners by luck alone. Costs assumed: ' + s.costs.daily_pct + '% a round trip for delivery, ' + s.costs.intraday_pct + '% intraday (stock charges and slippage). Tested on today’s listed stocks only, so results are a little flattered (delisted stocks are missing).') : null,
        muted(d.running ? 'A test is running now.' : ''), button('Run the full test now', { type: 'proof_run' })),
      card(el('b', {}, 'Live record since the desk started: ' + d.live_total + ' signals scored against what the market did next'), muted('This is the honest one: every final signal is checked afterwards against the next prices, with the same costs, and cannot be fitted to the past.')),
      table(['Id', 'Strategy', 'Verdict', '>Trades', '>Win % (range)', '>Avg %', '>Avg if costs double', '>Recent avg %', '>Beat random', 'Live (n, win %, avg %)', 'Why'], d.rows.map((r) => [r.id, r.name, verdictTag(r.verdict), r.n === null ? '—' : num(r.n, 0),
        r.n ? num(r.win_pct, 1) + ' (' + range(r.win_low, r.win_high) + ')' : '—', num(r.avg_pct, 2), num(r.stress_avg_pct, 2), num(r.recent_avg_pct, 2), r.placebo_p === null || r.placebo_p === undefined ? '—' : (r.placebo_p < 0.05 ? 'yes' : 'no') + ' (p ' + r.placebo_p + ')',
        r.live ? r.live.n + ', ' + num(r.live.win_pct, 0) + '%, ' + num(r.live.avg_pct, 2) : '—', r.why || '']), 'Press “Run the full test now”.')];
  },
  scores: (d) => {
    const q = (list, label) => [h2(label), table(['Stock', '>Relative strength', '>Momentum', 'Gauge', 'Why'], list.map((r) => [stockLink(r.symbol), r.rs, r.momentum === null ? '—' : Math.round(r.momentum), r.gauge_label, r.why]), 'None.')];
    const b = d.buckets || {};
    return [muted('Free versions of the scores other sites sell, computed from every NSE stock’s own closes' + (d.day ? ' as of ' + d.day : '') + '. Relative strength: 1–99, how the stock’s past return ranks against all NSE stocks. Momentum: 0–100, a blend of trend, rate of change and RSI ranks. Gauge: moving-average and oscillator votes from −1 to +1. They describe the past; the table below checks whether they have worked.'),
      b.ok ? card(el('b', {}, 'Did high relative strength lead to higher returns? ' + b.horizon + '-day forward return by group'), table(['Group (1 = weakest)', '>Stocks x dates', '>Avg forward %', '>Beat the median %', '>Range'], b.quintiles.map((x) => [x.quintile, num(x.n, 0), num(x.mean_fwd_pct, 2), num(x.hit_rate === null ? null : x.hit_rate * 100, 1), range(x.hit_low === null ? null : x.hit_low * 100, x.hit_high === null ? null : x.hit_high * 100)])),
        muted('Strongest minus weakest: ' + num(b.spread_pct, 2) + ' points. ' + (b.caveats || []).map((c) => c.charAt(0).toUpperCase() + c.slice(1) + '.').join(' '))) : card(el('b', {}, 'Calibration of the scores'), muted(b.why || 'Not computed yet.')),
      ...q(d.lists.rs, 'Strongest relative strength'), ...q(d.lists.weak_rs, 'Weakest relative strength'), ...q(d.lists.momentum, 'Highest momentum'), ...q(d.lists.gauge, 'Strongest technical gauge'), ...q(d.lists.weak_gauge, 'Weakest technical gauge')];
  },
  volume: (d) => {
    const key = { symbol: (r) => r.symbol, vr: (r) => -(r.vr_adj ?? r.vr ?? -1), turnover: (r) => -(r.turnover_cr ?? -1), change: (r) => -Math.abs(r.change_pct ?? 0) }[volSort];
    const rows = [...d.rows].sort((a, b) => key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0);
    const mark = (r, text) => el('span', { class: r.spike ? (r.change_pct >= 0 ? 'up' : 'down') : null }, text);
    return [muted('Volume ratio compares with the 20-day average; time-adjusted compares with the usual volume by this time of day. A spike is 2x volume with a 2% move.'),
      el('div', { class: 'row' }, choose([['symbol', 'Sort: stock'], ['vr', 'Sort: volume ratio'], ['turnover', 'Sort: turnover'], ['change', 'Sort: biggest move']], volSort, (v) => { volSort = v; })),
      table(['Stock', '>Price', '>Change', '>Volume', '>Avg 20d', '>VR', '>VR time-adj', '>Turnover cr', '>VWAP', '>Delivery %', '>Deliv qty', '>Deliv VR', 'OBV', 'Spike'],
        rows.map((r) => [stockLink(r.symbol), num(r.price), pct(r.change_pct), num(r.v_today, 0), num(r.va20, 0), mark(r, num(r.vr)), mark(r, num(r.vr_adj)), num(r.turnover_cr), num(r.vwap), num(r.delivery_pct, 1),
          num(r.deliv_qty, 0), num(r.deliv_vr), r.obv_up === null ? '—' : r.obv_up ? 'accumulating' : 'weak', r.spike ? el('span', { class: 'tag ' + (r.change_pct >= 0 ? 'up' : 'down') }, 'spike') : '']), 'No volume data yet.')];
  },
  sectors: (d) => {
    const s = d.sectors, label = PERIOD_NAMES.find((p) => p[0] === period)[1];
    if (!s.rows.length && !d.industries.length) return [empty('Nothing yet. The NSE index files and the Nifty Total Market list are fetched in the evening (about 18:00 India time) and on first start.')];
    const rows = [...s.rows].sort((a, b) => (a.rank[period] ?? 999) - (b.rank[period] ?? 999));
    const bench = s.benchmark;
    const industries = [...d.industries].sort((a, b) => (b.stats[period].median ?? -999) - (a.stats[period].median ?? -999));
    const note = (d.adjusted ? d.adjusted + ' stock(s) had a split or bonus in the last 21 sessions and are adjusted (the move on that day is approximate). ' : '') + (d.unclear ? d.unclear + ' more are left out of periods with an unexplained price collapse.' : '');
    return [muted('End-of-day figures from NSE files' + (d.asof ? ' for ' + d.asof : '') + '. Ranked by the period chosen below; a session is a trading day.'),
      el('div', { class: 'row' }, periodPicker()),
      h2('NSE sector indices against Nifty 50'),
      muted('Live: Yahoo index prices for the main indices, today only. They differ a little from NSE\'s official close, which is what the other columns use.'),
      table(['#', 'Index', '>Live %', '>1 day', '>1 week', '>2 weeks', '>1 month', '>vs Nifty 50 (' + label + ')', 'Rank vs last week'],
        [['', el('b', {}, 'Nifty 50'), '', ...PERIOD_NAMES.map(([p]) => signed(bench[p])), '', '']].concat(rows.map((r) => [r.rank[period] ?? '—', r.name, r.live ? el('span', { title: 'as of ' + when(r.live.asof) }, signed(r.live.change_pct)) : '—', ...PERIOD_NAMES.map(([p]) => signed(r.ret[p])), signed(r.vs[period]), moved(r.moved[period])])),
        'The index files have not been downloaded yet.'),
      h2('Industries (Nifty Total Market, ' + label + ')'), note ? muted(note) : null,
      muted('Click an industry to see every company in it.'),
      table(['Industry', '>Stocks', '>Median', '>Rising %', 'Best', 'Worst'], industries.map((i) => { const t = i.stats[period]; return [el('a', { href: '#industry/' + encodeURIComponent(i.industry) }, i.industry), i.count, signed(t.median), t.up === null ? '—' : Math.round(t.up) + '%', nameRet(t.best), nameRet(t.worst)]; }), 'No stock prices stored yet.'),
      h2('Your themes (edit config.json)'),
      d.themes.length ? el('div', { class: 'cols' }, d.themes.map((t) => { const x = t.stats[period]; return card(el('b', {}, t.theme), muted('Median ' + (x.median === null ? '—' : x.median + '%') + ' · rising ' + (x.up === null ? '—' : Math.round(x.up) + '%') + ' · ' + label),
        table(['Stock', '>' + label], t.members.map((m) => [stockLink(m.symbol), signed(m[period])]), 'No prices for these stocks yet.'), t.missing.length ? muted('Not found: ' + t.missing.join(', ')) : null); })) : empty('No themes in config.json.')];
  },
  industry: (d) => {
    const rows = [...d.stocks].sort((a, b) => (b[period] ?? -1e9) - (a[period] ?? -1e9));
    return [muted(d.stocks.length + ' companies from the Nifty Total Market list' + (d.asof ? ', end of day ' + d.asof : '') + '. Sorted by the period chosen. Click a symbol for its details.'),
      el('div', { class: 'row' }, el('a', { href: '#sectors' }, '← Back to Sectors'), periodPicker()),
      table(['Stock', 'Company', '>Price', ...PERIOD_NAMES.map((p) => '>' + p[1]), '>Turnover cr', '>Delivery %', ''],
        rows.map((r) => [stockLink(r.symbol), r.name, num(r.price), ...PERIOD_NAMES.map(([p]) => signed(r[p])), num(r.turnover_cr), num(r.delivery_pct, 1),
          r.mine ? el('span', { class: 'tag' }, 'mine') : button('Add', { type: 'stock_add', symbol: r.symbol })]), 'No companies found for this industry.')];
  },
  movers: (d) => [liveBlock(d.live), ...views.moversDaily(d)],
  moversDaily: (d) => {
    const label = PERIOD_NAMES.find((p) => p[0] === period)[1];
    const part = d.periods[period];
    if (!part) return [el('div', { class: 'row' }, el('button', { onclick: () => { moversAll = !moversAll; draw(true); } }, moversAll ? 'Only the 751 companies' : 'Show all NSE shares')), empty('Nothing yet. Needs the NSE price files and the company list.')];
    const heads = ['#', 'Stock', 'Industry', '>Price', '>Change', '>Turnover cr', '>Delivery %', '>Volume ×', ''];
    const rows = (list) => list.map((m, i) => [i + 1, el('span', {}, stockLink(m.symbol), m.mine ? ' ★' : '', ' ', muted(m.name)), m.industry, num(m.price), signed(m.ret), num(m.turnover_cr), num(m.delivery_pct, 1), m.vol_x === null ? '—' : num(m.vol_x),
      m.ca === 'split' ? el('span', { class: 'tag warn', title: 'Split or bonus in the last 21 sessions: the return is adjusted' }, 'adjusted') : m.ca === 'unclear' ? el('span', { class: 'tag warn' }, 'unclear') : '']);
    return [muted('End-of-day, ' + (d.asof || '—') + '. ★ marks your stocks. ' + (moversAll ? 'Every NSE share with a price of at least ' + d.floor.min_price + ' and ' + d.floor.min_turnover_cr + ' crore traded (turnover here is close x volume).' : 'The Nifty Total Market list, ' + d.count + ' companies.') + ' Volume × is against the previous 20 sessions.'),
      el('div', { class: 'row' }, periodPicker(), el('button', { onclick: () => { moversAll = !moversAll; draw(true); } }, moversAll ? 'Only the 751 companies' : 'Show all NSE shares')),
      h2('Top gainers, ' + label + ' (' + part.n + ' stocks ranked)'), table(heads, rows(part.gainers), 'No gainers.'),
      h2('Top losers, ' + label), table(heads, rows(part.losers), 'No losers.')];
  },
  stocks: (d) => {
    const symbol = el('input', { placeholder: 'NSE symbol' }), name = el('input', { placeholder: 'Company name' });
    const csv = el('textarea', { placeholder: 'Paste your holdings CSV here (needs symbol, quantity and average price columns)' });
    return [table(['Symbol', 'Company', '>Price', '>Change', '>Qty', '>Avg', '>Profit/loss', 'Updated'], d.stocks.map((s) => [stockLink(s.symbol), s.name, num(s.price), pct(s.change_pct),
      num(s.qty, 0), num(s.avg_price), s.pnl === null ? '—' : el('span', { class: s.pnl >= 0 ? 'up' : 'down' }, num(s.pnl)), when(s.asof)])),
      h2('Add a stock'), el('div', { class: 'row' }, symbol, name, el('button', { onclick: () => post({ type: 'stock_add', symbol: symbol.value, name: name.value }) }, 'Add')),
      h2('Import holdings'), csv, el('div', { class: 'row' }, el('button', { onclick: () => post({ type: 'holdings_import', csv: csv.value }) }, 'Import'))];
  },
  files: (d) => [muted('One running file per company: notes, results, filings, news, plans and predictions.'),
    el('div', { class: 'grid' }, d.stocks.map((s) => card(el('b', {}, stockLink(s.symbol)), muted(s.name), muted(s.notes + ' notes · ' + s.findings + ' findings · ' + s.filings + ' filings'))))],
  stock: (d) => {
    const c = d.company || {};
    const about = [
      el('div', { class: 'row' },
        d.industry ? el('a', { href: '#industry/' + encodeURIComponent(d.industry) }, 'Industry: ' + d.industry) : null,
        d.watched || d.commodity ? null : button('Add to my stocks', { type: 'stock_add', symbol: d.stock.symbol })),
      d.related ? muted(['GOLD', 'SILVER'].includes(d.stock.symbol) ? 'Live spot price. The chart and scanner signals use COMEX futures: ' : 'Live spot price: ') : null, d.related ? stockLink(d.related) : null,
      d.watched && !d.commodity ? (() => {
        const qty = el('input', { size: 8, placeholder: 'Shares you hold', value: d.stock.qty || '' }), avg = el('input', { size: 8, placeholder: 'Average buy price', value: d.stock.avg_price || '' });
        return el('div', { class: 'row' }, muted('My holding (stays on this laptop):'), qty, avg, el('button', { onclick: () => post({ type: 'holding_set', symbol: d.stock.symbol, qty: qty.value, avg_price: avg.value }) }, 'Save'));
      })() : null,
      d.fetching ? muted('Fetching company details… this page updates by itself.') : null,
      c.error ? muted('No company details: ' + c.error) : null,
      c.figures ? [h2('Company'), muted([c.sector, c.industry].filter(Boolean).join(' · ') + '. From Yahoo Finance: can be late or wrong, so check anything important against the filings.'),
        el('div', { class: 'grid' }, c.figures.filter((f) => f[1] !== null).map(([label, v]) => card(muted(label), el('div', { class: 'num' }, num(v))))),
        c.summary ? card(c.summary) : null] : null,
      c.quarters && c.quarters.length ? [h2('Quarterly results, Rs crore'), table(['Quarter ending', '>Sales', '>EBITDA', '>Net profit', '>Earnings per share'],
        c.quarters.map((q) => [q.quarter, num(q.sales), num(q.ebitda), num(q.profit), num(q.eps)]))] : null,
      c.dividends && c.dividends.length ? [h2('Dividends'), table(['Date', '>Rs per share'], c.dividends.map((x) => [x[0], num(x[1])]))] : null,
    ].flat();
    const note = el('input', { size: 70, placeholder: 'Add your own note…' });
    const s = d.stock;
    return [muted(s.name), el('div', { class: 'num' }, num(s.price), ' ', pct(s.change_pct)), ...about,
      el('div', { class: 'row' }, note, el('button', { onclick: () => post({ type: 'note_add', symbol: s.symbol, text: note.value }) }, 'Add note')),
      h2('Chart'), el('div', { class: 'row' }, ['D', '15m', '5m'].map((t) => el('a', { href: '#stock/' + encodeURIComponent(s.symbol) + '/' + t, class: t === d.chart.tf ? 'tag' : null }, t))),
      svgChart(d.chart), muted(d.chart.status),
      h2('Scores'), (() => { const sc = d.scores || {}, cf = d.confluence;
        if (!sc.day) return muted(sc.unavailable || 'No score yet.');
        return card(el('div', { class: 'row' }, el('span', {}, 'Relative strength ', el('b', {}, sc.rs === null ? '—' : sc.rs), ' of 99'), el('span', {}, ' · Momentum ', el('b', {}, sc.momentum === null ? '—' : Math.round(sc.momentum)), ' of 100'),
          el('span', {}, ' · Technical gauge ', el('b', {}, sc.gauge_label + ' (' + num(sc.gauge, 2) + ')')), el('span', {}, ' · Buying/selling grade ', el('b', {}, sc.accdist || '—')), sc.dvm_label ? el('span', {}, ' · Quality/value ', el('b', {}, sc.dvm_label)) : null),
          cf ? muted('Signals today: ' + cf.long + ' long and ' + cf.short + ' short rules agree' + (cf.gauge_agrees === null ? '' : cf.gauge_agrees ? ', and the technical gauge agrees.' : ', but the technical gauge does not agree.')) : null,
          muted('Confidence ' + sc.confidence + '. ' + (sc.why ? sc.why.replace(/[.\s]+$/, '') + '. ' : '') + 'These describe what has happened, not what will.')); })(),
      h2('Scanner signals'), table(signalHeads.slice(0, 9), signalRows(d.signals, false).map((r) => r.slice(0, 9)), 'No signals for this stock yet.'),
      h2('Notes and findings'), d.findings.length ? card(d.findings.map(findingItem)) : empty('Nothing yet.'),
      h2('Filings'), table(['When', 'Stock', 'Type', 'Filing'], d.filings.map(filingRow), 'No filings seen since the desk started.'),
      h2('News'), table(['When', 'Headline', 'Source'], d.news.map((n) => [when(n.published), link(n.url, n.title), n.source])),
      h2('Trade plans'), table(['Status', 'Side', '>Entry', '>Stop', '>Target', 'Reason'], d.plans.map((p) => [p.status, p.direction, num(p.entry), num(p.stop), num(p.target), p.reason])),
      h2('Predictions'), table(['Call', 'Due', '>Confidence', 'Status'], d.predictions.map((p) => [p.op + ' ' + num(p.level), p.due, Math.round(p.confidence * 100) + '%', p.status])),
      h2('Daily closes'), table(['Date', '>Close', '>Volume'], d.daily.slice(0, 30).map((r) => [r.date, num(r.close), num(r.volume, 0)]))];
  },
  findings: (d) => [h2('Findings'), d.findings.length ? card(d.findings.map(findingItem)) : empty('Findings appear after the first Claude run.'),
    h2('Reports'), d.reports.length ? el('div', { class: 'cols' }, d.reports.map(reportCard)) : empty('No reports yet.')],
  plans: (d) => {
    const f = { symbol: el('input', { placeholder: 'Symbol', size: 12 }), direction: el('select', {}, el('option', {}, 'long'), el('option', {}, 'short')),
      entry: el('input', { placeholder: 'Entry', size: 8 }), stop: el('input', { placeholder: 'Stop', size: 8 }), target: el('input', { placeholder: 'Target', size: 8 }), reason: el('input', { placeholder: 'Why', size: 36 }) };
    return [muted('Ideas only. Nothing here places an order. Activate a plan to get alerts at its levels.'),
      table(['Status', 'Stock', 'Side', '>Entry', '>Stop', '>Target', '>Now', 'Reason', ''], d.plans.map((p) => [p.status + (p.result_pct !== null ? ' ' + p.result_pct + '%' : ''), stockLink(p.symbol), p.direction,
        num(p.entry), num(p.stop), num(p.target), num(p.now), p.reason,
        el('div', { class: 'row' }, p.status === 'idea' ? button('Activate', { type: 'plan_status', id: p.id, status: 'active' }) : null,
          p.status === 'active' ? button('Close', { type: 'plan_status', id: p.id, status: 'closed' }) : null,
          p.status === 'idea' || p.status === 'active' ? button('Drop', { type: 'plan_status', id: p.id, status: 'dropped' }) : null)])),
      h2('Add your own'), el('div', { class: 'row' }, Object.values(f), el('button', { onclick: () => post({ type: 'plan_add', ...Object.fromEntries(Object.entries(f).map(([k, v]) => [k, v.value])) }) }, 'Add'))];
  },
  live: (d) => [muted('Refreshes every 2 seconds. NSE prices are a few seconds behind; BSE about 15 minutes.'), priceCards(d.quotes),
    h2('Active trade plans'), table(['Stock', 'Side', '>Entry', '>Stop', '>Target'], d.plans.map((p) => [stockLink(p.symbol), p.direction, num(p.entry), num(p.stop), num(p.target)]), 'No active plans.'),
    h2('Latest scanner signals'), table(signalHeads.slice(0, 9), signalRows(d.signals, false).map((r) => r.slice(0, 9)), 'No signals yet.'),
    h2('Alerts'), alertRows(d.alerts)],
  predictions: (d) => [d.report && d.report.n ? card(el('b', {}, 'Forecast quality: ' + d.report.right + ' of ' + d.report.n + ' right (' + d.report.hit_pct + '%, could really be ' + range(d.report.hit_low, d.report.hit_high) + '%)'),
      muted('Brier score ' + d.report.brier + ' (always guessing the base rate scores ' + d.report.brier_reference + '; lower is better). Skill ' + d.report.skill + '. Honest hit rate after pulling toward 50% until there is more evidence: ' + d.report.believable_hit_pct + '%.'),
      d.report.bands.map((b) => muted('Said ' + b.claimed + ' (n=' + b.n + '): came true ' + b.came_true_pct + '% (could be ' + range(b.low, b.high) + '%)')), muted(d.report.note)) : muted(d.report ? d.report.note : ''),
    card(el('b', {}, d.stats.scored ? d.stats.right + ' of ' + d.stats.scored + ' right' : 'Nothing has come due yet'),
    d.stats.bands.map((b) => muted('When it said ' + b.claimed + ' it was right ' + b.actual_pct + '% of the time (' + b.count + ')'))),
    table(['Made', 'Stock', 'Call', '>Price then', 'Due', '>Confidence', 'Status', '>Actual', 'Why'], d.predictions.map((p) => [when(p.ts), stockLink(p.symbol), p.op + ' ' + num(p.level), num(p.base), p.due,
      Math.round(p.confidence * 100) + '%', el('span', { class: p.status === 'right' ? 'up' : p.status === 'wrong' ? 'down' : 'muted' }, p.status), num(p.actual), p.reason]))],
  lessons: (d) => [table(['When', 'Area', 'Lesson'], d.lessons.map((l) => [when(l.ts), l.area, l.text]), 'Lessons appear after the first nightly review (21:30).')],
  gems: (d) => [h2('Ideas being followed'), table(['Company', 'Why', 'Stage'], d.gems.map((g) => {
    const stage = el('select', { onchange: (e) => post({ type: 'gem_stage', id: g.id, stage: e.target.value }) }, ['spotted', 'researching', 'watching', 'plan', 'dropped'].map((s) => el('option', { selected: s === g.stage }, s)));
    return [el('div', {}, el('b', {}, g.symbol), muted(g.name)), g.thesis, stage];
  }), 'No gems yet. The close run adds them.'),
    h2('Unusual strength in the latest NSE price file'), muted('Up 4% or more on 4 times the usual volume with 40% or more delivery. A screen, not a recommendation.'),
    table(['Symbol', '>Close', '>Change', '>Volume ×', '>Delivery %'], d.candidates.map((c) => [c.symbol, num(c.close), pct(c.change_pct), c.volume_x, c.delivery_pct]), 'Needs about two weeks of price files.')],
  filings: (d) => [h2('Results'), d.results.length ? card(d.results.map(findingItem)) : empty('Results summaries appear after a close run.'),
    h2(d.all ? 'All NSE filings' : 'Filings on your stocks'), el('div', { class: 'row' }, el('button', { onclick: () => { filingsAll = !filingsAll; draw(true); } }, d.all ? 'Only my stocks' : 'Show the whole market')),
    table(['When', 'Company', 'Type', 'Filing'], d.filings.map(filingRow), 'None since the desk started.')],
  data: (d) => [h2('Download'), el('div', { class: 'row' }, d.tables.map((t) => el('a', { href: '/export/' + t.name + '.csv' }, t.name + ' (' + t.rows + ')'))),
    h2('Economic calendar'), table(['When', 'Country', 'Event', 'Impact', 'Forecast', 'Previous'], d.events.map((e) => [when(e.at), e.country, e.title, e.impact, e.forecast, e.previous])),
    h2('News'), table(['When', 'Headline', 'Source', 'Stocks'], d.news.map((n) => [when(n.published), link(n.url, n.title), n.source, n.symbols])),
    h2('Devices signed in to the public address'), d.public_host ? muted('Address: https://' + d.public_host + '. A phone enters the password once and stays signed in for a year, until you sign it out here.') : muted('No public address is set.'),
    table(['Device', 'Network address', 'First signed in', 'Last seen', ''], d.devices.map((x) => [x.agent || 'unknown', x.address, when(x.first), when(x.last), button('Sign out', { type: 'device_signout', id: x.id })]), 'No phone has signed in yet.'),
    h2('Fundamentals (switches on the F rules and T18)'), muted('The desk fills in ROE, debt to equity, P/E, OPM, market value and PEG for your stocks from Yahoo by itself. A screener.in export is more complete and replaces those. Paste a screener.in export. It needs an NSE code or company name column; ROE, ROCE, debt to equity, P/E, PEG, OPM, market cap and growth columns are matched by name. Only watchlist stocks are kept.'),
    (() => { const box = el('textarea', { placeholder: 'Paste the CSV here' }); return [box, el('div', { class: 'row' }, el('button', { onclick: () => post({ type: 'fundamentals_import', csv: box.value }) }, 'Import fundamentals'))]; })()],
  runs: (d) => [muted(usageText(d.usage)), table(['When', 'Job', 'Status', '>Seconds', 'Model', '>Tokens', 'Note'], d.runs.map((r) => [when(r.started), r.job,
    el('span', { class: r.status === 'ok' ? 'up' : r.status === 'error' ? 'down' : 'muted' }, r.status), r.finished ? Math.round(r.finished - r.started) : '…', r.model, num(r.tokens, 0), r.note]), 'No runs yet.'),
    h2('Feeds'), table(['Feed', 'Last success', 'State'], d.feeds.map((f) => [f.name, when(f.last_ok), el('span', { class: f.stale ? 'down' : 'up' }, f.stale ? (f.error || 'stale') : 'ok')]))],
  changes: (d) => [muted('Changes the nightly review wants to make to how a job works. Nothing marked pending is in use.'),
    table(['When', 'Job', 'Change', 'Why', 'Status', ''], d.changes.map((c) => [when(c.ts), c.job, c.instruction, c.why, c.status,
      el('div', { class: 'row' }, c.status === 'pending' ? [button('Approve', { type: 'change_status', id: c.id, status: 'applied' }), button('Reject', { type: 'change_status', id: c.id, status: 'rejected' })] : null,
        c.status === 'applied' ? button('Undo', { type: 'change_status', id: c.id, status: 'reverted' }) : null)]), 'No proposals yet.')],
};

let filingsAll = false;
let shown = '';
let retry = 0;
async function draw(force) {
  const [name, arg, arg2] = (location.hash.slice(1) || 'home').split('/');
  const view = views[name] ? name : 'home';
  const nav = document.getElementById('nav');
  nav.replaceChildren(el('b', {}, 'Market Desk'), ...PAGES.map(([id, label]) => el('a', { href: '#' + id, class: id === view || (view === 'stock' && id === 'files') || (view === 'industry' && id === 'sectors') ? 'on' : null }, label)));
  // do not wipe a box the user is typing in
  const active = document.activeElement;
  if (!force && active && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName)) return;
  if (!force && [...document.querySelectorAll('main input, main textarea')].some((i) => i.value)) return;
  const query = view === 'stock' ? '?symbol=' + encodeURIComponent(decodeURIComponent(arg || '')) + '&tf=' + encodeURIComponent(arg2 || 'D') : view === 'industry' ? '?name=' + encodeURIComponent(decodeURIComponent(arg || '')) : view === 'filings' && filingsAll ? '?all=1' : view === 'movers' && moversAll ? '?universe=all' : '';
  const main = document.getElementById('main');
  try {
    const res = await fetch('/api/' + view + query);
    if (res.status === 401) { location.reload(); return; }
    if (!res.ok) throw new Error(res.status);
    const data = await res.json();
    clearTimeout(retry);
    if (data.fetching) retry = setTimeout(() => draw(), 4000);
    const title = view === 'stock' || view === 'industry' ? decodeURIComponent(arg || '') : PAGES.find((p) => p[0] === view)[1];
    const text = JSON.stringify(data) + view + (arg || '') + (arg2 || '');
    if (!force && text === shown) return;
    shown = text;
    main.replaceChildren(el('h1', {}, title), ...views[view](data).flat().filter(Boolean));
  } catch (error) {
    shown = '';
    main.replaceChildren(empty('Cannot reach the desk service. Is it running? (' + error.message + ')'));
  }
}
addEventListener('hashchange', () => { scrollTo(0, 0); draw(true); });
draw(true);
let tick = 0;
setInterval(() => { tick += 1; if (location.hash.startsWith('#live') || tick % 8 === 0) draw(false); }, 2000);
