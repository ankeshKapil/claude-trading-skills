# Paper-Trading Rules for NSE Cash Equities

## Fills

- A paper buy or sell fills at one price: the price the user names, or the latest daily close in the prices file. There is no slippage model.
- Daily closes are end-of-day values. A suggestion made during market hours uses the previous close unless the user names a live price from their own screen.
- Quantities are whole shares. Fractional shares do not exist on NSE or BSE cash markets.
- The ledger is long only. Intraday short selling and F&O are out of scope.

## Costs

- Zerodha charges no brokerage on equity delivery trades, but statutory charges apply on both sides: STT, exchange transaction charges, SEBI fees, stamp duty on buys and GST on the charges. A depository (DP) charge applies per stock on each day it is sold.
- The default `--fee-pct 0.1` per side is a rough allowance for these charges, not an exact contract note. Set `--fee-pct 0` to compare gross results.
- Buy fees are folded into the average cost. Sell fees reduce proceeds. Realized P&L therefore includes both sides.

## Alerts

- `STOP_HIT` fires when the latest bar's low is at or below the stop. When both the stop and the target sit inside one bar, the stop wins, since the order of the day's moves is unknown.
- `TARGET_HIT` fires when the latest bar's high is at or above the target.
- Alerts never record a trade by themselves. A paper exit is recorded only after the user approves it.

## Data caveats

- Yahoo Finance's chart endpoint is public but unofficial. It can rate-limit, lag, revise history or change shape without notice.
- Prices are dated in the exchange's timezone (India time, UTC+05:30) from the response's `gmtoffset`.
- Rows with any missing open, high, low or close are skipped, which drops the half-formed bar Yahoo sometimes appends.
- For a source of record, Zerodha's Kite Connect historical API (paid) is the official alternative.

## From paper to a real account

1. Paper trade for at least 4 to 8 weeks and review the weekly reports.
2. To compare with a real Zerodha account later, use Zerodha's hosted Kite MCP connector, which reads holdings and orders and cannot place regular orders. It can create GTT orders, so never ask it to.
3. Keep a human in the loop for real trades: Claude drafts the order, and the user places it in the Kite app.
4. Sending orders from code is subject to SEBI's retail algo rules (since 1 April 2026): a registered app, a whitelisted static IP, a daily 2FA login and at most 10 orders a second.
