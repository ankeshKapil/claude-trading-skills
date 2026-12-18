---
name: nse-swing-screener
description: Screen Indian (NSE) stocks for long swing-trade setups from a saved daily prices file, offline and with no API key. Ranks a watchlist by trend template and relative strength, reads the market regime from NIFTYBEES, finds tight bases near a pivot and pullbacks to the 20-day or 50-day average, and attaches a paper trade plan (entry, stop, target, share count). Use when the user asks for NSE or Nifty swing ideas, Indian stock screening, breakout or pullback candidates in India, or trades to practise in the nse-paper-trader ledger.
---

# NSE Swing Screener

## Overview

Rank a watchlist of NSE stocks and surface long swing setups for paper practice. The screener reads the prices JSON that `nse-paper-trader/scripts/fetch_nse_prices.py` writes, so it runs offline, needs no key and never touches a broker. Every candidate comes with a plan sized from a fixed share of equity at risk; the user approves trades before anything is recorded in the paper ledger.

The output is a list of candidates, not advice. It lists what the data shows and the data problems it found.

## When to Use

- The user asks for Indian, NSE or Nifty swing-trade ideas, breakouts or pullbacks.
- The user wants trades to practise in the `nse-paper-trader` ledger.
- The user asks which NSE stocks are leading, or how the Indian market's trend looks.

Do not use it for F&O, intraday trades, short selling or US stocks (use `vcp-screener` or `canslim-screener` for US stocks).

## Prerequisites

- Python 3.9 or later, standard library only.
- A prices file from `fetch_nse_prices.py` that includes the benchmark (`NIFTYBEES` by default) and at least 221 daily bars per stock. Fetch two years (`--range 2y`) so the 12-month relative-strength leg uses a full year.

## Workflow

### 1. Fetch prices

Run from the repository root. Fetch after 16:00 India time for a complete session; a file fetched while the market is open still works, because the screener drops the unfinished session.

```bash
python3 skills/nse-paper-trader/scripts/fetch_nse_prices.py \
  --symbols-file skills/nse-swing-screener/assets/nse_watchlist.txt \
  --range 2y --output reports/nse_prices_2026-12-18.json
```

`assets/nse_watchlist.txt` is a hand-picked sample of liquid NSE stocks, not an index's membership. Use the user's own list when they give one, and keep `NIFTYBEES` in it.

### 2. Run the screen

```bash
python3 skills/nse-swing-screener/scripts/screen_nse_swing.py \
  --prices-json reports/nse_prices_2026-12-18.json \
  --equity 1000000 --risk-pct 1 --output-dir reports/
```

Set `--equity` to the paper account's current equity (from `paper_ledger.py report`). Pass `--as-of YYYY-MM-DD` to screen a specific session. Other options: `--min-rs` (default 70), `--min-turnover-cr` (default ₹50 crore a day), `--max-position-pct` (default 30), `--reward-multiple` (default 2), `--top` and `--max-per-sector` for the shortlist, `--sectors` for a different symbol-to-sector CSV.

The script writes `reports/nse_swing_screener_<as-of>.md` and `.json`.

### 3. Read the report before suggesting anything

1. State the as-of date, the coverage line (how many stocks were ranked and why the rest were not) and the market label. In a `DOWNTREND`, say that most breakouts fail and suggest smaller size or no new trades.
2. Report the data warnings: fetch failures, stale symbols (no bar on the as-of date, so not ranked), short history, and one-day moves flagged as possible corporate actions. A large stale list means Yahoo skipped a day for those symbols; fetch again later rather than ignoring them.
3. Start from the shortlist. It takes the strongest candidates whose plans carry no warning flag, at most one per sector by default. Each plan is sized against the whole equity, so check the "Shortlist together" line: when it exceeds the equity, propose fewer names or smaller sizes.
4. Check each pick further where it helps: Technical Analyst on a chart, Market News Analyst or web search for news, and the company's results date (Indian results season runs mid-January to mid-February, mid-April to mid-May, mid-July to mid-August and mid-October to mid-November).

### 4. Present and record

Present each idea as a paper suggestion with symbol, setup, entry (the as-of close and its date), stop, target, shares, rupee risk and a one-line reason. Say that it is not investment advice. Wait for the user to approve each trade, then record it with an explicit fill price so a later intraday bar is not used:

```bash
python3 skills/nse-paper-trader/scripts/paper_ledger.py buy ICICIBANK --qty 180 \
  --price 1659.50 --stop 1625.20 --target 1728.10 --note "TIGHT_NEAR_PIVOT, RS 85"
```

## Output Format

Markdown sections: Market, Candidates (with the shortlist), Leaders, Data warnings.

JSON (`schema_version` 1): `as_of`, `parameters`, `coverage` (watchlist size, ranked count and each unranked reason), `market` (`label`, `stale`, `close`, `sma50`, `sma200`), `breadth`, `analyzed`, `leaders`, `candidates` (each with `setup` and a `plan` holding `entry`, `stop`, `target`, `qty`, `position_value`, `risk_inr`, `risk_pct_of_equity`, `size_limited_by`, `flags`), `shortlist`, `shortlist_totals` (`position_value`, `risk_inr`, `risk_pct_of_equity`, `exceeds_equity`) and `data_warnings`. Fields ending in `_pct` under `market`, `analyzed`, `leaders`, `candidates`, `plan` and `shortlist_totals` are fractions (0.02 means 2%); the `parameters` block echoes the command-line options, whose `_pct` values are percents.

Exit codes: 0 success; 1 for an unreadable prices file, a missing benchmark, or an `--as-of` date that has no bar in the file or was still trading when the file was fetched; 2 usage error. Errors go to stderr.

## Resources

- `references/methodology.md`: every metric, threshold, setup rule and plan rule, and the known limits.
- `assets/nse_watchlist.txt`: sample watchlist for the fetcher (approximate, dated).
- `assets/nse_sectors.csv`: approximate sector labels used to spread the shortlist.
