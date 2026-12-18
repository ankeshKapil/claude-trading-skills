#!/usr/bin/env python3
"""Paper-trading ledger for Indian cash equities (long only, INR).

A local JSON file stands in for a brokerage account: virtual cash, positions
at average cost, and an append-only trade log. Nothing here connects to
Zerodha or any broker, and there is no order path; every "fill" is a price
the operator supplies or the latest close in a saved prices file.

Commands:
  init    create a ledger with virtual starting capital
  buy     record a paper buy (whole shares, optional stop/target/note)
  sell    record a paper sell and realize P&L at average cost
  status  print cash, positions, alerts and performance
  report  write markdown + JSON reports to --output-dir

Examples:
  python3 paper_ledger.py init --capital 1000000
  python3 paper_ledger.py buy INFY --qty 10 --prices-json reports/nse_prices.json \
      --stop 1440 --target 1650 --note "RS leader, base breakout"
  python3 paper_ledger.py report --prices-json reports/nse_prices.json --output-dir reports/
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_LEDGER = Path("state/paper/ledger.json")
DEFAULT_CAPITAL = 1_000_000.0
# Rough per-side estimate of STT, exchange, stamp, SEBI and GST charges on
# delivery trades; brokerage is zero at Zerodha for delivery. Not exact.
DEFAULT_FEE_PCT = 0.1
SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class LedgerError(Exception):
    """A paper trade or ledger operation was rejected."""


def _money(value: float) -> float:
    return round(float(value) + 0.0, 2)


def _symbol(raw: str) -> str:
    symbol = (raw or "").strip().upper()
    if not SYMBOL_RE.match(symbol):
        raise LedgerError(f"invalid symbol {raw!r}: use the bare NSE ticker, e.g. INFY or M&M")
    return symbol


def _date(raw: str | None) -> str:
    if raw is None:
        return dt.date.today().isoformat()
    if not DATE_RE.match(raw):
        raise LedgerError(f"invalid date {raw!r}: use YYYY-MM-DD")
    dt.date.fromisoformat(raw)
    return raw


def _qty(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != int(raw) or raw <= 0:
        raise LedgerError("quantity must be a whole number of shares greater than zero")
    return int(raw)


def _price(raw: Any, name: str = "price") -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"{name} must be a number") from exc
    if not value > 0 or value == float("inf"):
        raise LedgerError(f"{name} must be greater than zero")
    return value


def new_ledger(
    capital: float, fee_pct: float = DEFAULT_FEE_PCT, created: str | None = None
) -> dict[str, Any]:
    capital = _price(capital, "capital")
    if fee_pct < 0 or fee_pct > 5:
        raise LedgerError("fee-pct must be between 0 and 5")
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "paper",
        "currency": "INR",
        "created": _date(created),
        "starting_capital": _money(capital),
        "fee_pct": float(fee_pct),
        "cash": _money(capital),
        "positions": {},
        "trades": [],
    }


def _fee(ledger: dict[str, Any], gross: float, fee_pct: float | None) -> float:
    pct = ledger.get("fee_pct", 0.0) if fee_pct is None else fee_pct
    return _money(gross * pct / 100.0)


def buy(
    ledger: dict[str, Any],
    symbol: str,
    qty: Any,
    price: Any,
    date: str | None,
    stop: float | None = None,
    target: float | None = None,
    note: str = "",
    fee_pct: float | None = None,
    price_source: str = "manual",
) -> dict[str, Any]:
    symbol, qty, price, date = _symbol(symbol), _qty(qty), _price(price), _date(date)
    if stop is not None and _price(stop, "stop") >= price:
        raise LedgerError("stop must be below the entry price for a long paper trade")
    if target is not None and _price(target, "target") <= price:
        raise LedgerError("target must be above the entry price for a long paper trade")
    gross = _money(qty * price)
    fees = _fee(ledger, gross, fee_pct)
    total = _money(gross + fees)
    if total > ledger["cash"] + 1e-9:
        raise LedgerError(f"not enough paper cash: need ₹{total:,.2f}, have ₹{ledger['cash']:,.2f}")

    pos = ledger["positions"].get(symbol)
    if pos:
        new_qty = pos["qty"] + qty
        pos["avg_cost"] = round((pos["avg_cost"] * pos["qty"] + total) / new_qty, 4)
        pos["qty"] = new_qty
        if stop is not None:
            pos["stop"] = float(stop)
        if target is not None:
            pos["target"] = float(target)
    else:
        ledger["positions"][symbol] = {
            "qty": qty,
            "avg_cost": round(total / qty, 4),
            "stop": float(stop) if stop is not None else None,
            "target": float(target) if target is not None else None,
            "opened": date,
        }
    ledger["cash"] = _money(ledger["cash"] - total)
    trade = {
        "id": len(ledger["trades"]) + 1,
        "date": date,
        "side": "BUY",
        "symbol": symbol,
        "qty": qty,
        "price": price,
        "fees": fees,
        "stop": stop,
        "target": target,
        "note": note,
        "price_source": price_source,
    }
    ledger["trades"].append(trade)
    return trade


def sell(
    ledger: dict[str, Any],
    symbol: str,
    qty: Any,
    price: Any,
    date: str | None = None,
    reason: str = "manual",
    note: str = "",
    fee_pct: float | None = None,
    price_source: str = "manual",
) -> dict[str, Any]:
    symbol, qty, price, date = _symbol(symbol), _qty(qty), _price(price), _date(date)
    pos = ledger["positions"].get(symbol)
    if not pos or pos["qty"] < qty:
        held = pos["qty"] if pos else 0
        raise LedgerError(f"cannot sell {qty} {symbol}: paper ledger holds {held}")
    gross = _money(qty * price)
    fees = _fee(ledger, gross, fee_pct)
    proceeds = _money(gross - fees)
    realized = _money(proceeds - qty * pos["avg_cost"])
    pos["qty"] -= qty
    if pos["qty"] == 0:
        del ledger["positions"][symbol]
    ledger["cash"] = _money(ledger["cash"] + proceeds)
    trade = {
        "id": len(ledger["trades"]) + 1,
        "date": date,
        "side": "SELL",
        "symbol": symbol,
        "qty": qty,
        "price": price,
        "fees": fees,
        "realized_pnl": realized,
        "reason": reason,
        "note": note,
        "price_source": price_source,
    }
    ledger["trades"].append(trade)
    return trade


def last_bars_from_file(path: Path) -> dict[str, dict[str, Any]]:
    """Latest bar per symbol from a fetch_nse_prices.py style JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    table = data.get("symbols", data) if isinstance(data, dict) else {}
    bars: dict[str, dict[str, Any]] = {}
    for symbol, rows in (table or {}).items():
        if not isinstance(rows, list):
            continue
        usable = [r for r in rows if isinstance(r, dict) and r.get("date") and r.get("close")]
        if usable:
            last = max(usable, key=lambda r: r["date"])
            bars[str(symbol).upper()] = last
    return bars


def valuation(ledger: dict[str, Any], bars: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = []
    market_value = 0.0
    for symbol in sorted(ledger["positions"]):
        pos = ledger["positions"][symbol]
        bar = bars.get(symbol)
        if bar:
            price, source, as_of = float(bar["close"]), "close", bar.get("date")
        else:
            price, source, as_of = pos["avg_cost"], "cost", None
        value = pos["qty"] * price
        market_value += value
        alert = None
        if not bar:
            alert = "NO_PRICE"
        else:
            low = float(bar.get("low", price))
            high = float(bar.get("high", price))
            if pos.get("stop") is not None and low <= pos["stop"]:
                alert = "STOP_HIT"
            elif pos.get("target") is not None and high >= pos["target"]:
                alert = "TARGET_HIT"
        rows.append(
            {
                "symbol": symbol,
                "qty": pos["qty"],
                "avg_cost": pos["avg_cost"],
                "price": price,
                "price_source": source,
                "price_date": as_of,
                "market_value": _money(value),
                "unrealized_pnl": _money(value - pos["qty"] * pos["avg_cost"]),
                "unrealized_pct": round((price / pos["avg_cost"] - 1) * 100, 2),
                "stop": pos.get("stop"),
                "target": pos.get("target"),
                "opened": pos.get("opened"),
                "alert": alert,
            }
        )
    equity = ledger["cash"] + market_value
    start = ledger["starting_capital"]
    return {
        "cash": ledger["cash"],
        "market_value": _money(market_value),
        "equity": _money(equity),
        "starting_capital": start,
        "return_pct": round((equity / start - 1) * 100, 2),
        "positions": rows,
    }


def performance(ledger: dict[str, Any]) -> dict[str, Any]:
    sells = [t for t in ledger["trades"] if t["side"] == "SELL"]
    wins = [t for t in sells if t["realized_pnl"] > 0]
    losses = [t for t in sells if t["realized_pnl"] <= 0]
    return {
        "closed_trades": len(sells),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(sells) * 100, 2) if sells else None,
        "realized_pnl": _money(sum(t["realized_pnl"] for t in sells)),
        "avg_win": _money(sum(t["realized_pnl"] for t in wins) / len(wins)) if wins else None,
        "avg_loss": _money(sum(t["realized_pnl"] for t in losses) / len(losses))
        if losses
        else None,
        "fees_paid": _money(sum(t["fees"] for t in ledger["trades"])),
    }


def _inr(value: float | None) -> str:
    return "—" if value is None else f"₹{value:,.2f}"


def render_markdown(
    ledger: dict[str, Any], val: dict[str, Any], perf: dict[str, Any], as_of: str
) -> str:
    lines = [
        f"# NSE Paper Trading Report — {as_of}",
        "",
        "> Paper trading only. No broker is connected and no real order was placed.",
        "> Prices are closes from the supplied prices file (unofficial Yahoo Finance data).",
        "",
        "## Account",
        "",
        "| Item | Value |",
        "| --- | --- |",
        f"| Starting capital | {_inr(val['starting_capital'])} |",
        f"| Cash | {_inr(val['cash'])} |",
        f"| Positions value | {_inr(val['market_value'])} |",
        f"| Equity | {_inr(val['equity'])} |",
        f"| Return | {val['return_pct']:+.2f}% |",
        f"| Realized P&L | {_inr(perf['realized_pnl'])} |",
        f"| Fees paid (estimate) | {_inr(perf['fees_paid'])} |",
        "",
        "## Open positions",
        "",
    ]
    if val["positions"]:
        lines += [
            "| Symbol | Qty | Avg cost | Last | Unrealized | % | Stop | Target | Alert |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
        for r in val["positions"]:
            lines.append(
                f"| {r['symbol']} | {r['qty']} | {_inr(r['avg_cost'])} | {_inr(r['price'])}"
                f"{' (cost)' if r['price_source'] == 'cost' else ''} | {_inr(r['unrealized_pnl'])} | "
                f"{r['unrealized_pct']:+.2f}% | {_inr(r['stop'])} | {_inr(r['target'])} | {r['alert'] or ''} |"
            )
    else:
        lines.append("No open positions.")
    win_rate = "—" if perf["win_rate_pct"] is None else f"{perf['win_rate_pct']:.1f}%"
    lines += [
        "",
        "## Closed-trade performance",
        "",
        f"- Closed trades: {perf['closed_trades']} ({perf['wins']} wins, {perf['losses']} losses)",
        f"- Win rate: {win_rate}",
        f"- Average win: {_inr(perf['avg_win'])}; average loss: {_inr(perf['avg_loss'])}",
        "",
        "## Recent trades",
        "",
    ]
    recent = ledger["trades"][-15:][::-1]
    if recent:
        lines += [
            "| # | Date | Side | Symbol | Qty | Price | P&L | Note |",
            "| ---: | --- | --- | --- | ---: | ---: | ---: | --- |",
        ]
        for t in recent:
            note = (t.get("note") or t.get("reason") or "").replace("|", "/")
            lines.append(
                f"| {t['id']} | {t['date']} | {t['side']} | {t['symbol']} | {t['qty']} | {_inr(t['price'])} | "
                f"{_inr(t.get('realized_pnl'))} | {note} |"
            )
    else:
        lines.append("No trades yet.")
    return "\n".join(lines) + "\n"


# --- persistence and CLI ---------------------------------------------------


def load_ledger(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise LedgerError(f"no ledger at {path}; run the init command first")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != SCHEMA_VERSION or data.get("mode") != "paper":
        raise LedgerError(f"{path} is not a paper ledger (schema_version {SCHEMA_VERSION})")
    return data


def save_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _resolve_price(args: argparse.Namespace) -> tuple[float, str]:
    if args.price is not None:
        return args.price, "manual"
    if args.prices_json:
        bars = last_bars_from_file(args.prices_json)
        bar = bars.get(_symbol(args.symbol))
        if not bar:
            raise LedgerError(f"{args.symbol.upper()} is not in {args.prices_json}")
        return float(bar["close"]), f"prices-json close {bar['date']}"
    raise LedgerError("give --price or --prices-json for the paper fill price")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Paper-trading ledger for NSE/BSE cash equities (INR, long only)."
    )
    parser.add_argument(
        "--ledger",
        type=Path,
        default=DEFAULT_LEDGER,
        help=f"Ledger JSON (default {DEFAULT_LEDGER})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="Create a new paper ledger")
    p.add_argument(
        "--capital", type=float, default=DEFAULT_CAPITAL, help="Virtual starting cash in INR"
    )
    p.add_argument(
        "--fee-pct", type=float, default=DEFAULT_FEE_PCT, help="Estimated charges per side, percent"
    )
    p.add_argument("--date")

    for name in ("buy", "sell"):
        p = sub.add_parser(name, help=f"Record a paper {name}")
        p.add_argument("symbol")
        p.add_argument("--qty", type=float, required=True)
        p.add_argument(
            "--price", type=float, help="Fill price; default is the latest close in --prices-json"
        )
        p.add_argument("--prices-json", type=Path)
        p.add_argument("--date")
        p.add_argument("--note", default="")
        if name == "buy":
            p.add_argument("--stop", type=float)
            p.add_argument("--target", type=float)
        else:
            p.add_argument(
                "--reason", default="manual", help="e.g. stop, target, time, thesis-broken"
            )

    for name in ("status", "report"):
        p = sub.add_parser(
            name, help="Show the account" if name == "status" else "Write md + json reports"
        )
        p.add_argument("--prices-json", type=Path, help="Prices file for marking positions")
        if name == "report":
            p.add_argument("--output-dir", type=Path, default=Path("reports"))
            p.add_argument("--as-of", help="Report date (default today)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            if args.ledger.exists():
                raise LedgerError(f"{args.ledger} already exists; refusing to overwrite it")
            save_json_atomic(args.ledger, new_ledger(args.capital, args.fee_pct, args.date))
            print(f"Created paper ledger {args.ledger} with ₹{args.capital:,.2f} virtual cash")
            return 0

        ledger = load_ledger(args.ledger)
        if args.command in ("buy", "sell"):
            price, source = _resolve_price(args)
            if args.command == "buy":
                trade = buy(
                    ledger,
                    args.symbol,
                    args.qty,
                    price,
                    args.date,
                    args.stop,
                    args.target,
                    args.note,
                    price_source=source,
                )
            else:
                trade = sell(
                    ledger,
                    args.symbol,
                    args.qty,
                    price,
                    args.date,
                    args.reason,
                    args.note,
                    price_source=source,
                )
            save_json_atomic(args.ledger, ledger)
            print(
                f"PAPER {trade['side']} {trade['qty']} {trade['symbol']} @ ₹{trade['price']:,.2f}; cash now ₹{ledger['cash']:,.2f}"
            )
            return 0

        bars = last_bars_from_file(args.prices_json) if args.prices_json else {}
        val, perf = valuation(ledger, bars), performance(ledger)
        if args.command == "status":
            print(json.dumps({"valuation": val, "performance": perf}, indent=2, ensure_ascii=False))
            return 0

        as_of = _date(args.as_of)
        stem = args.output_dir / f"nse_paper_trader_report_{as_of}"
        report = {
            "schema_version": SCHEMA_VERSION,
            "as_of": as_of,
            "mode": "paper",
            "currency": "INR",
            "valuation": val,
            "performance": perf,
        }
        args.output_dir.mkdir(parents=True, exist_ok=True)
        stem.with_suffix(".md").write_text(
            render_markdown(ledger, val, perf, as_of), encoding="utf-8"
        )
        save_json_atomic(stem.with_suffix(".json"), report)
        print(f"Wrote {stem}.md and {stem}.json")
        return 0
    except LedgerError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
