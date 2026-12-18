#!/usr/bin/env python3
"""Screen NSE stocks for swing-trade setups from a saved daily prices file.

Offline and read-only: the input is the JSON written by nse-paper-trader's
``fetch_nse_prices.py`` (``{"symbols": {SYMBOL: [{date, open, high, low,
close, volume}, ...]}, "failures": {...}}``). Nothing here fetches data,
logs in to a broker or places an order.

Steps:
  1. Pick the as-of session (``--as-of``, or the latest complete session in
     the file; a session still open when the file was fetched is dropped).
  2. Flag data problems: symbols with no bar on the as-of date (stale),
     too little history, or a one-day move large enough to be an unadjusted
     corporate action.
  3. Score each remaining stock: Minervini-style trend template, a weighted
     3/6/9/12-month relative-strength percentile across the universe,
     liquidity in rupee turnover.
  4. Classify leaders into TIGHT_NEAR_PIVOT or PULLBACK setups and attach a
     paper trade plan: stop under the 10-day low, target at a reward multiple
     of risk, share count from a fixed equity risk with a position cap.

Examples:
  python3 screen_nse_swing.py --prices-json reports/nse_prices_2026-12-18.json
  python3 screen_nse_swing.py --prices-json reports/nse_prices_2026-12-18.json \
      --as-of 2026-12-17 --equity 1000000 --risk-pct 1 --output-dir reports/
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INDIA_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))
# Yahoo's daily bar can still move until the closing session settles.
SESSION_SETTLED = dt.time(16, 0)
# SMA200 plus 21 sessions to judge whether SMA200 is rising.
MIN_BARS = 221
YEAR_BARS = 250
DEFAULT_SECTORS = Path(__file__).resolve().parents[1] / "assets" / "nse_sectors.csv"


class ScreenError(Exception):
    """The screen cannot run on the given input."""


@dataclass
class ScreenConfig:
    as_of: str | None = None
    benchmark: str = "NIFTYBEES"
    exclude: tuple = ()
    min_rs: float = 70.0
    min_turnover_cr: float = 50.0
    gap_threshold: float = 0.20
    tight_range_atr_mult: float = 2.5
    max_to_pivot: float = 0.04
    pullback_min_depth: float = 0.03
    pullback_max_depth: float = 0.12
    pullback_ema_band: float = 0.02
    pullback_sma50_band: float = 0.03
    pullback_rsi_min: float = 40.0
    pullback_rsi_max: float = 58.0
    equity: float = 1_000_000.0
    risk_pct: float = 1.0
    max_position_pct: float = 30.0
    reward_multiple: float = 2.0
    stop_buffer_pct: float = 0.3
    max_stop_pct: float = 8.0
    tick: float = 0.05
    top: int = 5
    max_per_sector: int = 1
    sectors: dict = field(default_factory=dict)


# --- indicators -------------------------------------------------------------


def sma(values: list[float], n: int) -> float | None:
    return sum(values[-n:]) / n if len(values) >= n else None


def ema(values: list[float], n: int) -> float | None:
    if len(values) < n:
        return None
    k = 2.0 / (n + 1)
    current = sum(values[:n]) / n
    for value in values[n:]:
        current = value * k + current * (1 - k)
    return current


def rsi(closes: list[float], n: int = 14) -> float | None:
    """Wilder's RSI."""
    if len(closes) <= n:
        return None
    diffs = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(d, 0.0) for d in diffs[:n]) / n
    loss = sum(max(-d, 0.0) for d in diffs[:n]) / n
    for d in diffs[n:]:
        gain = (gain * (n - 1) + max(d, 0.0)) / n
        loss = (loss * (n - 1) + max(-d, 0.0)) / n
    if loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + gain / loss)


def atr(bars: list[dict[str, Any]], n: int = 14) -> float | None:
    """Wilder's average true range."""
    if len(bars) <= n:
        return None
    ranges = [
        max(
            cur["high"] - cur["low"],
            abs(cur["high"] - prev["close"]),
            abs(cur["low"] - prev["close"]),
        )
        for prev, cur in zip(bars, bars[1:])
    ]
    value = sum(ranges[:n]) / n
    for tr in ranges[n:]:
        value = (value * (n - 1) + tr) / n
    return value


def _ret(closes: list[float], n: int) -> float:
    return closes[-1] / closes[-1 - n] - 1.0


# --- input --------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def clean_bars(rows: Any) -> list[dict[str, Any]]:
    """Valid daily bars sorted by date; rows with a missing or non-positive price are dropped."""
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not DATE_RE.match(str(row.get("date", ""))):
            continue
        prices = {key: _finite(row.get(key)) for key in ("open", "high", "low", "close")}
        if any(v is None or v <= 0 for v in prices.values()):
            continue
        volume = _finite(row.get("volume"))
        prices["volume"] = volume if volume is not None and volume >= 0 else None
        prices["date"] = row["date"]
        by_date[row["date"]] = prices
    return [by_date[d] for d in sorted(by_date)]


def _last_dates(symbols: dict[str, Any]) -> list[str]:
    return [bars[-1]["date"] for bars in (clean_bars(r) for r in symbols.values()) if bars]


def infer_as_of(symbols: dict[str, Any], generated_at: str | None) -> tuple[str, str | None]:
    """Latest complete session: the most common last date, unless it was still trading."""
    last_dates = _last_dates(symbols)
    if not last_dates:
        raise ScreenError("the prices file holds no usable daily bars")
    counts = Counter(last_dates)
    top = max(counts.values())
    latest = max(d for d, c in counts.items() if c == top)
    if not session_open_at_fetch(latest, generated_at):
        return latest, None
    earlier = [
        bar["date"] for rows in symbols.values() for bar in clean_bars(rows) if bar["date"] < latest
    ]
    if not earlier:
        raise ScreenError(f"only the unfinished session {latest} is in the prices file")
    return max(earlier), latest


def session_open_at_fetch(session: str, generated_at: str | None) -> bool:
    """True when the file was fetched on `session`'s day before its bar had settled."""
    fetched = _parse_timestamp(generated_at)
    if fetched is None:
        return False
    local = fetched.astimezone(INDIA_TZ)
    return local.date().isoformat() == session and local.time() < SESSION_SETTLED


def _check_explicit_as_of(symbols: dict[str, Any], as_of: str, generated_at: str | None) -> None:
    if session_open_at_fetch(as_of, generated_at):
        raise ScreenError(
            f"the {as_of} session was still open when the prices were fetched; "
            "use an earlier --as-of or fetch again after 16:00 India time"
        )
    if not any(bar["date"] == as_of for rows in symbols.values() for bar in clean_bars(rows)):
        last = max(_last_dates(symbols), default="none")
        raise ScreenError(f"no bar on {as_of} for any symbol; the file's latest session is {last}")


def _parse_timestamp(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=dt.timezone.utc)


def load_sector_map(path: Path) -> dict[str, str]:
    lines = [
        line
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return {
        row["symbol"].strip().upper(): row["sector"].strip()
        for row in csv.DictReader(lines)
        if row.get("symbol") and row.get("sector")
    }


# --- per-symbol analysis --------------------------------------------------------


def _has_large_gap(closes: list[float], threshold: float) -> bool:
    window = closes[-(YEAR_BARS + 1) :]
    return any(abs(b / a - 1.0) > threshold for a, b in zip(window, window[1:]))


def _turnover_cr(bars: list[dict[str, Any]]) -> float | None:
    traded = [b["close"] * b["volume"] for b in bars[-50:] if b["volume"] is not None]
    return sum(traded) / len(traded) / 1e7 if traded else None


def _volume_ratio(bars: list[dict[str, Any]]) -> float | None:
    recent = [b["volume"] for b in bars[-5:] if b["volume"] is not None]
    base = [b["volume"] for b in bars[-50:] if b["volume"] is not None]
    if not recent or not base or sum(base) == 0:
        return None
    return (sum(recent) / len(recent)) / (sum(base) / len(base))


def rs_score(closes: list[float]) -> float:
    """Weighted 3/6/9/12-month return; the 12-month leg uses the history available."""
    year = min(YEAR_BARS, len(closes) - 1)
    return (
        0.4 * _ret(closes, 63)
        + 0.2 * _ret(closes, 126)
        + 0.2 * _ret(closes, 189)
        + 0.2 * _ret(closes, year)
    )


def trend_template(m: dict[str, Any]) -> bool:
    close = m["close"]
    return all(
        [
            close > m["sma150"],
            close > m["sma200"],
            m["sma150"] > m["sma200"],
            m["sma200"] > m["sma200_prev"],
            m["sma50"] > m["sma150"],
            close > m["sma50"],
            close >= 1.25 * m["low52"],
            close >= 0.75 * m["high52"],
        ]
    )


def analyze_symbol(symbol: str, bars: list[dict[str, Any]], cfg: ScreenConfig) -> dict[str, Any]:
    closes = [b["close"] for b in bars]
    year = bars[-YEAR_BARS:]
    close = closes[-1]
    atr_value = atr(bars)
    m: dict[str, Any] = {
        "symbol": symbol,
        "date": bars[-1]["date"],
        "close": close,
        "sector": cfg.sectors.get(symbol),
        "sma50": sma(closes, 50),
        "sma150": sma(closes, 150),
        "sma200": sma(closes, 200),
        "sma200_prev": sma(closes[:-21], 200),
        "ema20": ema(closes, 20),
        "high52": max(b["high"] for b in year),
        "low52": min(b["low"] for b in year),
        "rs_score": rs_score(closes),
        "return_3m_pct": _ret(closes, 63),
        "return_6m_pct": _ret(closes, 126),
        "rsi14": rsi(closes),
        "atr": atr_value,
        "atr_pct": atr_value / close,
        "low10": min(b["low"] for b in bars[-10:]),
        "pivot": max(b["high"] for b in bars[-30:-1]),
        "turnover_cr": _turnover_cr(bars),
        "volume_ratio_5_50": _volume_ratio(bars),
        "flags": [],
    }
    m["off_high_pct"] = close / m["high52"] - 1.0
    m["vs_ema20_pct"] = close / m["ema20"] - 1.0
    m["vs_sma50_pct"] = close / m["sma50"] - 1.0
    m["range10_pct"] = (max(b["high"] for b in bars[-10:]) - m["low10"]) / close
    m["to_pivot_pct"] = m["pivot"] / close - 1.0
    m["pullback_depth_pct"] = 1.0 - close / max(b["high"] for b in bars[-20:])
    m["trend_template"] = trend_template(m)
    if _has_large_gap(closes, cfg.gap_threshold):
        m["flags"].append("possible_corporate_action")
    return m


# --- setups and trade plan ---------------------------------------------------------


def _is_tight(m: dict[str, Any], cfg: ScreenConfig) -> bool:
    return (
        m["range10_pct"] <= cfg.tight_range_atr_mult * m["atr_pct"]
        and 0.0 <= m["to_pivot_pct"] <= cfg.max_to_pivot
    )


def _is_pullback(m: dict[str, Any], cfg: ScreenConfig) -> bool:
    near_average = (
        abs(m["vs_ema20_pct"]) <= cfg.pullback_ema_band
        or 0.0 <= m["vs_sma50_pct"] <= cfg.pullback_sma50_band
    )
    return (
        near_average
        and cfg.pullback_min_depth <= m["pullback_depth_pct"] <= cfg.pullback_max_depth
        and cfg.pullback_rsi_min <= m["rsi14"] <= cfg.pullback_rsi_max
    )


def classify_setup(m: dict[str, Any], cfg: ScreenConfig) -> str | None:
    if _is_tight(m, cfg):
        return "TIGHT_NEAR_PIVOT"
    if _is_pullback(m, cfg):
        return "PULLBACK"
    return None


def _floor_tick(value: float, tick: float) -> float:
    return round(math.floor(value / tick + 1e-9) * tick, 2)


def _ceil_tick(value: float, tick: float) -> float:
    return round(math.ceil(value / tick - 1e-9) * tick, 2)


def plan_trade(
    close: float, low10: float, atr_value: float, cfg: ScreenConfig
) -> dict[str, Any] | None:
    """Paper plan: stop under the 10-day low, target at a reward multiple, risk-based size."""
    if low10 >= close:
        return None
    stop = _floor_tick(low10 * (1 - cfg.stop_buffer_pct / 100.0), cfg.tick)
    risk = round(close - stop, 2)
    if risk <= 0:
        return None
    target = _ceil_tick(close + cfg.reward_multiple * risk, cfg.tick)
    qty_risk = math.floor(cfg.equity * cfg.risk_pct / 100.0 / risk)
    qty_cap = math.floor(cfg.equity * cfg.max_position_pct / 100.0 / close)
    qty = min(qty_risk, qty_cap)
    flags = []
    if risk < atr_value:
        flags.append("tight_stop")
    if risk > 3 * atr_value:
        flags.append("wide_stop")
    if risk / close * 100.0 > cfg.max_stop_pct:
        flags.append("stop_beyond_max_pct")
    if qty < 1:
        flags.append("zero_shares")
    return {
        "entry": round(close, 2),
        "stop": stop,
        "target": target,
        "risk_per_share": risk,
        "qty": qty,
        "position_value": round(qty * close, 2),
        "risk_inr": round(qty * risk, 2),
        "risk_pct_of_equity": qty * risk / cfg.equity,
        "size_limited_by": "risk" if qty_risk <= qty_cap else "position_cap",
        "flags": flags,
    }


def shortlist(candidates: list[dict[str, Any]], top: int, max_per_sector: int) -> list[str]:
    """Highest relative strength first, at most `max_per_sector` per known sector.

    Plans carrying a warning flag (tight or wide stop, zero shares) are left out.
    """
    picked: list[str] = []
    per_sector: Counter = Counter()
    for c in sorted(candidates, key=lambda c: -c["rs_percentile"]):
        if (c.get("plan") or {}).get("flags"):
            continue
        sector = c.get("sector")
        if sector and per_sector[sector] >= max_per_sector:
            continue
        picked.append(c["symbol"])
        if sector:
            per_sector[sector] += 1
        if len(picked) >= top:
            break
    return picked


def shortlist_totals(
    candidates: list[dict[str, Any]], picks: list[str], cfg: ScreenConfig
) -> dict[str, Any]:
    """Combined size of the shortlist; each plan alone is sized against full equity."""
    plans = [c["plan"] for c in candidates if c["symbol"] in picks]
    value = round(sum(p["position_value"] for p in plans), 2)
    risk = round(sum(p["risk_inr"] for p in plans), 2)
    return {
        "position_value": value,
        "risk_inr": risk,
        "risk_pct_of_equity": risk / cfg.equity,
        "exceeds_equity": value > cfg.equity,
    }


# --- the screen ---------------------------------------------------------------------


def _market(bench: str, bars: list[dict[str, Any]], as_of: str) -> dict[str, Any]:
    closes = [b["close"] for b in bars]
    close, s50, s200 = closes[-1], sma(closes, 50), sma(closes, 200)
    if close > s50 > s200:
        label = "UPTREND"
    elif close < s200 and s50 < s200:
        label = "DOWNTREND"
    else:
        label = "MIXED"
    return {
        "benchmark": bench,
        "date": bars[-1]["date"],
        "stale": bars[-1]["date"] != as_of,
        "close": close,
        "sma50": s50,
        "sma200": s200,
        "off_high_pct": close / max(b["high"] for b in bars[-YEAR_BARS:]) - 1.0,
        "return_3m_pct": _ret(closes, 63),
        "label": label,
    }


def _is_excluded(symbol: str, cfg: ScreenConfig) -> bool:
    return symbol == cfg.benchmark or symbol.endswith("BEES") or symbol in cfg.exclude


def _assign_rs_percentiles(rows: list[dict[str, Any]]) -> None:
    ranked = [r for r in rows if not r["flags"]]
    scores = sorted(r["rs_score"] for r in ranked)
    for r in rows:
        r["rs_percentile"] = None
    for r in ranked:
        r["rs_percentile"] = round(100 * sum(1 for s in scores if s <= r["rs_score"]) / len(scores))


def _is_leader(r: dict[str, Any], cfg: ScreenConfig) -> bool:
    turnover_ok = cfg.min_turnover_cr <= 0 or (r["turnover_cr"] or 0.0) >= cfg.min_turnover_cr
    return (
        r["trend_template"]
        and not r["flags"]
        and r["rs_percentile"] is not None
        and r["rs_percentile"] >= cfg.min_rs
        and turnover_ok
    )


def _candidate(r: dict[str, Any], cfg: ScreenConfig) -> dict[str, Any] | None:
    setup = classify_setup(r, cfg)
    if setup is None:
        return None
    plan = plan_trade(r["close"], r["low10"], r["atr"], cfg)
    if plan is None:
        return None
    keys = (
        "symbol",
        "sector",
        "date",
        "close",
        "rs_percentile",
        "return_3m_pct",
        "off_high_pct",
        "range10_pct",
        "atr_pct",
        "to_pivot_pct",
        "pivot",
        "vs_ema20_pct",
        "vs_sma50_pct",
        "pullback_depth_pct",
        "rsi14",
        "turnover_cr",
        "volume_ratio_5_50",
    )
    out = {key: r[key] for key in keys}
    out["setup"] = setup
    out["plan"] = plan
    return out


def _split_symbols(
    symbols: dict[str, Any], as_of: str, cfg: ScreenConfig
) -> tuple[dict[str, list], dict[str, Any]]:
    usable: dict[str, list] = {}
    warnings: dict[str, Any] = {"stale": {}, "short_history": [], "no_data": []}
    for symbol in sorted(symbols):
        bars = [b for b in clean_bars(symbols[symbol]) if b["date"] <= as_of]
        if _is_excluded(symbol, cfg):
            continue
        if not bars:
            warnings["no_data"].append(symbol)
        elif bars[-1]["date"] != as_of:
            warnings["stale"][symbol] = bars[-1]["date"]
        elif len(bars) < MIN_BARS:
            warnings["short_history"].append(symbol)
        else:
            usable[symbol] = bars
    return usable, warnings


def _benchmark_bars(symbols: dict[str, Any], as_of: str, cfg: ScreenConfig) -> list[dict]:
    if cfg.benchmark not in symbols:
        raise ScreenError(
            f"benchmark {cfg.benchmark} is not in the prices file; fetch it with the watchlist"
        )
    bars = [b for b in clean_bars(symbols[cfg.benchmark]) if b["date"] <= as_of]
    if len(bars) < 200:
        raise ScreenError(
            f"benchmark {cfg.benchmark} has {len(bars)} bars; at least 200 are needed"
        )
    return bars


def screen(prices: dict[str, Any], cfg: ScreenConfig) -> dict[str, Any]:
    symbols = prices.get("symbols", prices) if isinstance(prices, dict) else {}
    if not isinstance(symbols, dict) or not symbols:
        raise ScreenError("the prices file has no symbols")
    if cfg.as_of:
        _check_explicit_as_of(symbols, cfg.as_of, prices.get("generated_at"))
        as_of, dropped = cfg.as_of, None
    else:
        as_of, dropped = infer_as_of(symbols, prices.get("generated_at"))
    market = _market(cfg.benchmark, _benchmark_bars(symbols, as_of, cfg), as_of)
    usable, warnings = _split_symbols(symbols, as_of, cfg)
    rows = [analyze_symbol(s, bars, cfg) for s, bars in usable.items()]
    _assign_rs_percentiles(rows)
    warnings["possible_corporate_action"] = [r["symbol"] for r in rows if r["flags"]]
    warnings["fetch_failures"] = dict(prices.get("failures") or {})
    warnings["dropped_partial_session"] = dropped
    leaders = sorted((r for r in rows if _is_leader(r, cfg)), key=lambda r: -r["rs_score"])
    candidates = [c for c in (_candidate(r, cfg) for r in leaders) if c]
    picks = shortlist(candidates, cfg.top, cfg.max_per_sector)
    return {
        "schema_version": SCHEMA_VERSION,
        "skill": "nse-swing-screener",
        "mode": "paper_practice",
        "as_of": as_of,
        "parameters": {k: v for k, v in asdict(cfg).items() if k != "sectors"},
        "coverage": {
            "watchlist": sum(1 for s in symbols if not _is_excluded(s, cfg)),
            "ranked": sum(1 for r in rows if r["rs_percentile"] is not None),
            "stale": len(warnings["stale"]),
            "short_history": len(warnings["short_history"]),
            "no_data": len(warnings["no_data"]),
            "possible_corporate_action": len(warnings["possible_corporate_action"]),
        },
        "market": market,
        "breadth": {
            "analyzed": len(rows),
            "above_sma50": sum(1 for r in rows if r["close"] > r["sma50"]),
            "above_sma200": sum(1 for r in rows if r["close"] > r["sma200"]),
            "trend_template": sum(1 for r in rows if r["trend_template"]),
        },
        "analyzed": rows,
        "leaders": leaders,
        "candidates": candidates,
        "shortlist": picks,
        "shortlist_totals": shortlist_totals(candidates, picks, cfg),
        "data_warnings": warnings,
    }


# --- report ----------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.1f}%"


def _inr(value: float | None) -> str:
    return "—" if value is None else f"₹{value:,.2f}"


def _market_lines(report: dict[str, Any]) -> list[str]:
    m, b = report["market"], report["breadth"]
    stale = f" (benchmark last bar {m['date']}, not {report['as_of']})" if m["stale"] else ""
    return [
        "## Market",
        "",
        f"- {m['benchmark']} {m['close']:,.2f}: **{m['label']}**{stale}. SMA50 {m['sma50']:,.2f}, "
        f"SMA200 {m['sma200']:,.2f}, {_pct(m['off_high_pct'])} from 52-week high, "
        f"{_pct(m['return_3m_pct'])} over 3 months.",
        f"- Breadth: {b['above_sma50']}/{b['analyzed']} above SMA50, {b['above_sma200']}/{b['analyzed']} "
        f"above SMA200, {b['trend_template']} pass the trend template.",
        "",
    ]


def _coverage_line(report: dict[str, Any]) -> str:
    c = report["coverage"]
    unranked = [
        f"{c[key]} {label}"
        for key, label in (
            ("stale", f"with no bar on {report['as_of']}"),
            ("short_history", "with too little history"),
            ("possible_corporate_action", "with a split-like jump"),
            ("no_data", "with no usable data"),
        )
        if c[key]
    ]
    detail = f"; not ranked: {', '.join(unranked)} (see Data warnings)" if unranked else ""
    return f"> Coverage: {c['ranked']} of {c['watchlist']} stocks ranked{detail}."


def _totals_lines(report: dict[str, Any]) -> list[str]:
    t = report["shortlist_totals"]
    if not report["shortlist"]:
        return []
    line = (
        f"Shortlist together: {_inr(t['position_value'])} in positions, {_inr(t['risk_inr'])} at risk "
        f"({t['risk_pct_of_equity'] * 100:.2f}% of equity)."
    )
    if t["exceeds_equity"]:
        line += (
            " **This is more than the paper equity: each plan is sized alone, so take fewer "
            "names or scale them down.**"
        )
    return [line, ""]


def _candidate_lines(report: dict[str, Any]) -> list[str]:
    lines = ["## Candidates", ""]
    if report["market"]["label"] == "DOWNTREND":
        lines += ["> The benchmark is in a downtrend: most breakouts fail in this regime.", ""]
    if not report["candidates"]:
        return lines + ["No leader shows a tight or pullback setup today.", ""]
    lines += [
        f"Shortlist (top {report['parameters']['top']}, at most "
        f"{report['parameters']['max_per_sector']} per sector): "
        + ", ".join(report["shortlist"] or ["none"]),
        "",
    ]
    lines += _totals_lines(report)
    lines += [
        "| Symbol | Sector | Setup | RS | Entry | Stop | Target | Qty | Position | Risk | Limited by | Flags |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for c in report["candidates"]:
        p = c["plan"]
        lines.append(
            f"| {c['symbol']} | {c['sector'] or '—'} | {c['setup']} | {c['rs_percentile']} | "
            f"{_inr(p['entry'])} | {_inr(p['stop'])} | {_inr(p['target'])} | {p['qty']} | "
            f"{_inr(p['position_value'])} | {_inr(p['risk_inr'])} ({p['risk_pct_of_equity'] * 100:.2f}%) | "
            f"{p['size_limited_by']} | {', '.join(p['flags']) or ''} |"
        )
    return lines + [""]


def _leader_lines(report: dict[str, Any]) -> list[str]:
    lines = [
        "## Leaders (trend template + relative strength)",
        "",
        "| Symbol | Close | RS | 3m | From high | vs EMA20 | RSI | ATR | 10d range | To pivot | Turnover ₹cr |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in report["leaders"]:
        turnover = "—" if r["turnover_cr"] is None else f"{r['turnover_cr']:,.0f}"
        lines.append(
            f"| {r['symbol']} | {r['close']:,.2f} | {r['rs_percentile']} | {_pct(r['return_3m_pct'])} | "
            f"{_pct(r['off_high_pct'])} | {_pct(r['vs_ema20_pct'])} | {r['rsi14']:.0f} | "
            f"{r['atr_pct'] * 100:.1f}% | {r['range10_pct'] * 100:.1f}% | {_pct(r['to_pivot_pct'])} | {turnover} |"
        )
    return lines + [""]


def _warning_lines(report: dict[str, Any]) -> list[str]:
    w = report["data_warnings"]
    lines = ["## Data warnings", ""]
    if w["dropped_partial_session"]:
        lines.append(
            f"- Dropped {w['dropped_partial_session']}: the session was still open when prices were fetched."
        )
    for symbol, reason in sorted(w["fetch_failures"].items()):
        lines.append(f"- Fetch failed: {symbol} ({reason}).")
    if w["stale"]:
        stale = ", ".join(f"{s} ({d})" for s, d in sorted(w["stale"].items()))
        lines.append(f"- No bar on {report['as_of']}, so not ranked: {stale}.")
    if w["short_history"]:
        lines.append(f"- Under {MIN_BARS} bars of history: {', '.join(w['short_history'])}.")
    if w["possible_corporate_action"]:
        lines.append(
            "- One-day move above the gap threshold (split, bonus, demerger or bad data?): "
            + ", ".join(w["possible_corporate_action"])
            + "."
        )
    if w["no_data"]:
        lines.append(f"- No usable bars: {', '.join(w['no_data'])}.")
    if len(lines) == 2:
        lines.append("- None.")
    return lines + [""]


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# NSE Swing Screener — {report['as_of']}",
        "",
        "> Candidates for paper practice only; not investment advice. No broker is connected.",
        "> Prices are unofficial Yahoo Finance daily bars; verify before acting on any level.",
        _coverage_line(report),
        "",
    ]
    lines += _market_lines(report)
    lines += _candidate_lines(report)
    lines += _leader_lines(report)
    lines += _warning_lines(report)
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- command line ------------------------------------------------------------------------


def _date_arg(value: str) -> str:
    if not DATE_RE.match(value):
        raise argparse.ArgumentTypeError(f"invalid date {value!r}: use YYYY-MM-DD")
    try:
        dt.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}: {exc}") from exc
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Screen NSE stocks for swing setups from a saved prices file (offline)."
    )
    p.add_argument("--prices-json", type=Path, required=True, help="fetch_nse_prices.py output")
    p.add_argument("--as-of", type=_date_arg, help="Session to screen (default: latest complete)")
    p.add_argument("--benchmark", default="NIFTYBEES", help="Benchmark symbol in the prices file")
    p.add_argument("--min-rs", type=float, default=70.0, help="Minimum RS percentile for leaders")
    p.add_argument(
        "--min-turnover-cr", type=float, default=50.0, help="Minimum 50-day turnover, ₹ crore"
    )
    p.add_argument("--equity", type=float, default=1_000_000.0, help="Paper equity in INR")
    p.add_argument("--risk-pct", type=float, default=1.0, help="Equity risked per trade, percent")
    p.add_argument(
        "--max-position-pct", type=float, default=30.0, help="Largest position, percent of equity"
    )
    p.add_argument("--reward-multiple", type=float, default=2.0, help="Target distance in R")
    p.add_argument("--top", type=int, default=5, help="Shortlist length")
    p.add_argument("--max-per-sector", type=int, default=1, help="Shortlist names per sector")
    p.add_argument("--sectors", type=Path, help="symbol,sector CSV (default: bundled map)")
    p.add_argument("--output-dir", type=Path, default=Path("reports"))
    return p


def _config(args: argparse.Namespace) -> ScreenConfig:
    sectors_path = args.sectors or DEFAULT_SECTORS
    sectors = load_sector_map(sectors_path) if sectors_path.exists() else {}
    return ScreenConfig(
        as_of=args.as_of,
        benchmark=args.benchmark.strip().upper(),
        min_rs=args.min_rs,
        min_turnover_cr=args.min_turnover_cr,
        equity=args.equity,
        risk_pct=args.risk_pct,
        max_position_pct=args.max_position_pct,
        reward_multiple=args.reward_multiple,
        top=args.top,
        max_per_sector=args.max_per_sector,
        sectors=sectors,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        prices = json.loads(args.prices_json.read_text(encoding="utf-8"))
        report = screen(prices, _config(args))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: cannot read {args.prices_json}: {exc}", file=sys.stderr)
        return 1
    except ScreenError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    stem = args.output_dir / f"nse_swing_screener_{report['as_of']}"
    _write_atomic(stem.with_suffix(".md"), render_markdown(report))
    _write_atomic(
        stem.with_suffix(".json"), json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    )
    print(
        f"As of {report['as_of']}: {report['market']['label']}; ranked {report['coverage']['ranked']} "
        f"of {report['coverage']['watchlist']} ({report['coverage']['stale']} stale); "
        f"{len(report['leaders'])} leaders, {len(report['candidates'])} candidates; "
        f"shortlist {', '.join(report['shortlist']) or 'none'}"
    )
    if report["shortlist_totals"]["exceeds_equity"]:
        print("Warning: the shortlist together exceeds the paper equity", file=sys.stderr)
    print(f"Wrote {stem}.md and {stem}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
