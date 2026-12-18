---
layout: default
title: "Nse Paper Trader"
grand_parent: English
parent: Skill Guides
nav_order: 48
lang_peer: /ja/skills/nse-paper-trader/
permalink: /en/skills/nse-paper-trader/
generated: true
---

# Nse Paper Trader
{: .no_toc }

Paper-trade Indian (NSE/BSE) cash equities in rupees with a local virtual ledger and free daily prices, with no broker login and no order path. Use when the user wants Claude to suggest Indian stock trades to practise before using a Zerodha or other real account, wants to record, mark or review paper trades in INR, or asks for an NSE paper-trading report.
{: .fs-6 .fw-300 }

<span class="badge badge-free">No API</span>

[Download Skill Package (.skill)](https://github.com/tradermonty/claude-trading-skills/raw/main/skill-packages/nse-paper-trader.skill){: .btn .btn-primary .fs-5 .mb-4 .mb-md-0 .mr-2 }
[View Source on GitHub](https://github.com/tradermonty/claude-trading-skills/tree/main/skills/nse-paper-trader){: .btn .fs-5 .mb-4 .mb-md-0 }

<details open markdown="block">
  <summary>Table of Contents</summary>
  {: .text-delta }
- TOC
{:toc}
</details>

---

## 1. Overview

Keep a virtual rupee account for NSE and BSE stocks. Claude proposes trades, the user approves or rejects each one, and approved trades are recorded at a known price in a local JSON ledger. Nothing in this skill connects to Zerodha or any broker, and nothing can place a real order. Zerodha has no paper-trading mode, so this ledger fills that gap.

Two scripts do the work:

- `scripts/fetch_nse_prices.py` downloads daily OHLCV from Yahoo Finance's public chart endpoint (no key). The data is unofficial and can lag or break, so treat it as a convenience for practice.
- `scripts/paper_ledger.py` keeps cash, positions at average cost, an append-only trade log, stop and target alerts, and win-rate statistics.

---

## 2. When to Use

- The user asks for Indian stock ideas but wants to practise before trading real money.
- The user wants to record, update or review a paper trade in INR.
- The user asks how a paper portfolio is doing, or for a weekly paper-trading review.

Do not use it for F&O, intraday short selling or real orders. It models long, delivery-style cash equity only.

---

## 3. Prerequisites

- Free public Yahoo Finance chart endpoint, no key; unofficial, NSE/BSE daily OHLCV; Paper ledger is pure local calculation on a JSON file; works offline with --price
- Python 3.9+ recommended

---

## 4. Quick Start

```bash
python3 skills/nse-paper-trader/scripts/paper_ledger.py init --capital 1000000
```

---

## 5. Workflow

### 1. Set up once

Run from the repository root. The ledger lives under `state/`, which git ignores.

```bash
python3 skills/nse-paper-trader/scripts/paper_ledger.py init --capital 1000000
```

`--capital` is virtual cash in rupees (default ₹10,00,000). `--fee-pct` (default 0.1 per side) is a rough allowance for STT, exchange, stamp, SEBI and GST charges on delivery trades; set 0 to ignore costs. `init` refuses to overwrite an existing ledger.

### 2. Refresh prices

Fetch the watchlist and every symbol held in the ledger. Use bare NSE tickers such as `RELIANCE`, `M&M` or `BAJAJ-AUTO`, never a `.NS` suffix.

```bash
python3 skills/nse-paper-trader/scripts/fetch_nse_prices.py \
  --symbols RELIANCE,TCS,INFY,HDFCBANK --range 1y \
  --output reports/nse_prices_$(date +%F).json
```

Report any symbol listed under `failures` instead of silently dropping it. If every request fails, the network or Yahoo refused the call: say so and ask the user for a price or another data file rather than guessing.

### 3. Suggest trades

Build each suggestion from evidence, not from the ledger alone:

1. Read the prices file and state the latest close and its date for each candidate.
2. Use other skills where they fit: Technical Analyst on a chart, Market News Analyst or US Stock Analysis (web search works for Indian companies) for the story, Position Sizer for size.
3. Size from risk: risk at most 1% of current paper equity per trade by default, so shares = floor(1% of equity ÷ (entry − stop)), capped by available cash.
4. Present each idea with symbol, entry (latest close), stop, target, share count, rupee risk, and a one-line reason. Label it a paper suggestion.
5. Wait for the user to approve. Never record a suggestion the user has not approved.

### 4. Record approved trades

```bash
python3 skills/nse-paper-trader/scripts/paper_ledger.py buy INFY --qty 10 \
  --prices-json reports/nse_prices_2026-12-18.json \
  --stop 1440 --target 1650 --note "RS leader; breakout from 6-week base"

python3 skills/nse-paper-trader/scripts/paper_ledger.py sell INFY --qty 10 \
  --price 1648 --reason target
```

Without `--price`, the fill is the latest close in `--prices-json`, and the trade records that date. Use `--price` when the user names a fill. The ledger rejects whole-share violations, stops above entry, targets below entry, overselling and spending more than the paper cash.

### 5. Review

```bash
python3 skills/nse-paper-trader/scripts/paper_ledger.py report \
  --prices-json reports/nse_prices_2026-12-18.json --output-dir reports/
```

This writes `reports/nse_paper_trader_report_<date>.md` and `.json`. Check the `alert` column:

- `STOP_HIT`: the latest day's low reached the stop. Propose a paper sell at the stop and ask before recording it.
- `TARGET_HIT`: the latest day's high reached the target. Propose taking profit or raising the stop.
- `NO_PRICE`: the prices file lacks the symbol, so the position is valued at cost. Refresh prices.

For a weekly review, summarise equity versus starting capital, win rate, average win versus average loss, and which reasons worked. Suggest moving to real money only after several weeks of results the user is comfortable with.

---

## 6. Resources

**References:**

- `skills/nse-paper-trader/references/paper-trading-rules.md`

**Scripts:**

- `skills/nse-paper-trader/scripts/fetch_nse_prices.py`
- `skills/nse-paper-trader/scripts/paper_ledger.py`
