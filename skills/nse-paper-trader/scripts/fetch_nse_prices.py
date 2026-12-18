#!/usr/bin/env python3
"""Fetch daily OHLCV for NSE or BSE symbols from Yahoo Finance's public chart API.

Read-only and keyless: no broker login, no Zerodha account and no order path.
The output JSON is keyed by symbol under ``symbols`` with ``date/open/high/
low/close/volume`` rows, the shape ``paper_ledger.py`` and several offline
skill inputs read.

Yahoo's chart endpoint is unofficial and can change, lag or refuse requests;
treat the prices as a convenience for paper trading, not a source of record.

Examples:
  python3 fetch_nse_prices.py --symbols RELIANCE,TCS,INFY
  python3 fetch_nse_prices.py --symbols-file watchlist.txt --range 2y \
      --output reports/nse_prices_2026-12-18.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
SOURCE_ID = "yahoo_chart_v8"
EXCHANGE_SUFFIX = {"NSE": ".NS", "BSE": ".BO"}
VALID_RANGES = ("1mo", "3mo", "6mo", "1y", "2y", "5y")
# Indian tickers include '&' (M&M) and '-' (BAJAJ-AUTO); BSE codes are digits.
SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
USER_AGENT = "Mozilla/5.0 (compatible; claude-trading-skills nse-paper-trader)"
DEFAULT_TIMEOUT = 15.0


class FetchError(Exception):
    """A symbol could not be fetched or parsed."""


def normalize_symbol(raw: str) -> str:
    symbol = (raw or "").strip().upper()
    if not SYMBOL_RE.match(symbol):
        raise ValueError(
            f"invalid symbol {raw!r}: use the bare exchange ticker such as RELIANCE or M&M, "
            "without a .NS/.BO suffix"
        )
    return symbol


def yahoo_symbol(symbol: str, exchange: str) -> str:
    return urllib.parse.quote(normalize_symbol(symbol), safe="-") + EXCHANGE_SUFFIX[exchange]


def http_get_json(url: str, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise FetchError(f"HTTP {exc.code} from Yahoo chart API") from exc
    except urllib.error.URLError as exc:
        raise FetchError(f"network error: {exc.reason}") from exc
    except (TimeoutError, json.JSONDecodeError) as exc:
        raise FetchError(f"bad response: {exc}") from exc


def _num(values: list[Any], index: int) -> float | None:
    if index >= len(values):
        return None
    value = values[index]
    if value is None:
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def parse_chart(payload: dict[str, Any]) -> dict[str, Any]:
    """Turn a chart v8 payload into daily bars dated in the exchange's timezone."""
    chart = (payload or {}).get("chart") or {}
    error = chart.get("error")
    results = chart.get("result")
    if error or not results:
        detail = (error or {}).get("description") or (error or {}).get("code") or "empty result"
        raise FetchError(f"Yahoo chart API returned no data: {detail}")
    result = results[0]
    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quotes = (result.get("indicators") or {}).get("quote") or []
    if not quotes:
        raise FetchError("Yahoo chart API response has no quote block")
    quote = quotes[0]
    tz = dt.timezone(dt.timedelta(seconds=int(meta.get("gmtoffset") or 19800)))

    by_date: dict[str, dict[str, Any]] = {}
    for i, ts in enumerate(timestamps):
        o, h, low, c = (_num(quote.get(k) or [], i) for k in ("open", "high", "low", "close"))
        vol = _num(quote.get("volume") or [], i)
        if None in (o, h, low, c) or c <= 0:
            continue
        day = dt.datetime.fromtimestamp(int(ts), tz).date().isoformat()
        by_date[day] = {
            "date": day,
            "open": round(o, 4),
            "high": round(h, 4),
            "low": round(low, 4),
            "close": round(c, 4),
            "volume": int(vol or 0),
        }
    bars = [by_date[d] for d in sorted(by_date)]
    if not bars:
        raise FetchError("Yahoo chart API returned no complete daily bars")

    last_price = meta.get("regularMarketPrice")
    last_time = meta.get("regularMarketTime")
    return {
        "currency": meta.get("currency") or "INR",
        "bars": bars,
        "last_price": float(last_price) if last_price is not None else bars[-1]["close"],
        "last_price_time": (
            dt.datetime.fromtimestamp(int(last_time), tz).isoformat()
            if last_time is not None
            else bars[-1]["date"]
        ),
    }


def fetch_all(
    symbols: list[str],
    exchange: str,
    range_: str,
    timeout: float,
    http_get: Callable[[str, float], dict[str, Any]] | None = None,
    pause: float = 0.0,
) -> dict[str, Any]:
    getter = http_get or http_get_json
    out: dict[str, Any] = {
        "source": SOURCE_ID,
        "exchange": exchange,
        "range": range_,
        "interval": "1d",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "note": "Unofficial Yahoo Finance data for paper trading; verify before any real decision.",
        "symbols": {},
        "last_prices": {},
        "failures": {},
    }
    for n, symbol in enumerate(symbols):
        if n and pause:
            time.sleep(pause)
        query = urllib.parse.urlencode({"range": range_, "interval": "1d", "events": "div,split"})
        url = CHART_URL.format(symbol=yahoo_symbol(symbol, exchange)) + "?" + query
        try:
            parsed = parse_chart(getter(url, timeout))
        except FetchError as exc:
            out["failures"][symbol] = str(exc)
            continue
        out["symbols"][symbol] = parsed["bars"]
        out["last_prices"][symbol] = {
            "price": parsed["last_price"],
            "time": parsed["last_price_time"],
            "currency": parsed["currency"],
        }
    return out


def read_symbols_file(path: Path) -> list[str]:
    symbols = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            symbols.extend(part for part in re.split(r"[,\s]+", line) if part)
    return symbols


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch daily NSE/BSE OHLCV from Yahoo Finance (read-only, no login)."
    )
    parser.add_argument("--symbols", help="Comma-separated tickers, e.g. RELIANCE,TCS,M&M")
    parser.add_argument(
        "--symbols-file", type=Path, help="Text file of tickers; '#' starts a comment"
    )
    parser.add_argument("--exchange", choices=sorted(EXCHANGE_SUFFIX), default="NSE")
    parser.add_argument("--range", dest="range_", choices=VALID_RANGES, default="1y")
    parser.add_argument(
        "--output",
        type=Path,
        help="Output JSON path (default: reports/nse_prices_<UTC date>.json)",
    )
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT, help="Seconds per request"
    )
    parser.add_argument("--pause", type=float, default=0.3, help="Seconds between requests")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    raw: list[str] = []
    if args.symbols:
        raw.extend(s for s in args.symbols.split(",") if s.strip())
    if args.symbols_file:
        try:
            raw.extend(read_symbols_file(args.symbols_file))
        except OSError as exc:
            print(f"Error: cannot read {args.symbols_file}: {exc}", file=sys.stderr)
            return 1
    if not raw:
        parser.error("give --symbols or --symbols-file")
    try:
        symbols = list(dict.fromkeys(normalize_symbol(s) for s in raw))
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    result = fetch_all(symbols, args.exchange, args.range_, args.timeout, pause=args.pause)
    for symbol, reason in result["failures"].items():
        print(f"Warning: {symbol}: {reason}", file=sys.stderr)
    if not result["symbols"]:
        print("Error: no symbols were fetched; nothing written.", file=sys.stderr)
        return 1

    output = args.output or Path("reports") / f"nse_prices_{dt.date.today().isoformat()}.json"
    write_json_atomic(output, result)
    print(f"Wrote {len(result['symbols'])} of {len(symbols)} symbols to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
