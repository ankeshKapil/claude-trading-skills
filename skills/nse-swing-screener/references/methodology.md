# NSE Swing Screener Methodology

All values come from daily bars in the prices file. Metric and plan fields ending in `_pct` are fractions (0.02 means 2%); the command-line options `--risk-pct` and `--max-position-pct`, and their echo under `parameters`, are percents.

## As-of session

- `--as-of` fixes the session. Bars after it are ignored.
- An explicit `--as-of` is refused (exit 1) when no symbol has a bar on that date, or when the file was fetched on that date before 16:00 India time, since that bar is still an intraday snapshot.
- Without it, the as-of date is the most common last-bar date in the file. If the file's `generated_at`, converted to India time, falls on that date before 16:00, the session was still trading, so the previous session is used and the dropped date is reported.

## Data checks

| Check | Rule | Effect |
| --- | --- | --- |
| Stale | No bar on the as-of date | Listed with its last date; not ranked |
| Short history | Fewer than 221 bars (SMA200 plus 21 sessions of slope) | Listed; not ranked |
| Possible corporate action | Any one-day close-to-close move above 20% in the last year | Listed; excluded from the RS percentile and from leaders |
| Fetch failure | Carried over from the prices file's `failures` | Listed |

Yahoo's chart data is unofficial. It sometimes skips a session for some symbols and may not adjust for demergers. Fetch again later when many symbols are stale.

## Metrics

- Moving averages: SMA50, SMA150, SMA200, EMA20 (seeded with the first 20-bar SMA).
- RSI14 and ATR14 use Wilder smoothing. `atr_pct` is ATR divided by the close.
- `rs_score` = 0.4 × 3-month + 0.2 × 6-month + 0.2 × 9-month + 0.2 × 12-month return (63, 126, 189 and up to 250 sessions). With less than a year of history, the 12-month leg uses what is available.
- `rs_percentile`: the share of ranked stocks whose `rs_score` is at or below this one, 0 to 100. Only fresh, unflagged stocks are ranked, so the percentile depends on the watchlist.
- `turnover_cr`: average daily close × volume over 50 sessions, in ₹ crore.
- `range10_pct`: (10-day high − 10-day low) ÷ close.
- `pivot`: highest high of the 29 sessions before the as-of session. `to_pivot_pct` = pivot ÷ close − 1.
- `pullback_depth_pct`: 1 − close ÷ 20-day high.
- `volume_ratio_5_50`: average volume of 5 sessions ÷ 50 sessions (below 1 means volume is drying up).

## Trend template

All of: close above SMA150 and SMA200; SMA150 above SMA200; SMA200 higher than 21 sessions ago; SMA50 above SMA150; close above SMA50; close at least 25% above the 52-week low; close within 25% of the 52-week high. This follows Mark Minervini's published Stage 2 criteria, with relative strength handled separately.

## Leaders

Trend template, `rs_percentile` ≥ `--min-rs` (70), turnover ≥ `--min-turnover-cr` (₹50 crore), no data flag. Sorted by `rs_score`.

## Setups

A leader is tested for a tight base first, then for a pullback.

- `TIGHT_NEAR_PIVOT`: `range10_pct` ≤ 2.5 × `atr_pct`, and the close is 0% to 4% below the pivot. A quiet range just under resistance; the trade idea is a breakout.
- `PULLBACK`: the close is within 2% of EMA20 or 0% to 3% above SMA50; it is 3% to 12% below the 20-day high; RSI14 is 40 to 58. A rest inside an uptrend, not a breakdown.

## Paper trade plan

- Entry: the as-of close.
- Stop: the 10-day low less 0.3%, rounded down to ₹0.05. NSE tick sizes vary by price band, so check the exchange tick before using a level elsewhere.
- Target: entry + reward multiple × (entry − stop), rounded up to ₹0.05.
- Shares: the smaller of equity × risk % ÷ risk per share and equity × max position % ÷ entry. `size_limited_by` says which one bound.
- Flags: `tight_stop` (risk below one ATR, likely to be hit by ordinary noise), `wide_stop` (risk above three ATR), `stop_beyond_max_pct` (risk above 8% of entry), `zero_shares`.
- Every plan is sized against the whole equity. `shortlist_totals` adds up the shortlist and sets `exceeds_equity` when the positions together cost more than the equity.
- The shortlist skips flagged plans and takes the highest `rs_percentile` first, at most `--max-per-sector` per sector (default 1). Stocks without a sector label are not capped.

## Limits

- Long, delivery-style cash equity only. No F&O, no short selling, no intraday.
- No results calendar: check the company's results date before entering.
- No sector or index relative strength; RS is cross-sectional within the watchlist.
- The bundled watchlist and sector map are approximate, hand-made samples dated 2026-12-18.
- Screens describe the past; a candidate is a hypothesis to practise, not a forecast.
