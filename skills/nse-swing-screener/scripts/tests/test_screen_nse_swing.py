"""Tests for screen_nse_swing.py: trend, relative strength and swing setups on NSE prices."""

import datetime as dt
import json
import math

import pytest
import screen_nse_swing as sc

END = "2026-12-17"


def _dates(n, end=END):
    """n weekday dates ending on `end`, oldest first."""
    day = dt.date.fromisoformat(end)
    out = []
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day -= dt.timedelta(days=1)
    return out[::-1]


def _bars_from_closes(closes, end=END, spread=0.01, volume=1_000_000):
    dates = _dates(len(closes), end)
    bars = []
    for i, (day, close) in enumerate(zip(dates, closes)):
        prev = closes[i - 1] if i else close
        bars.append(
            {
                "date": day,
                "open": round(prev, 4),
                "high": round(max(prev, close) * (1 + spread), 4),
                "low": round(min(prev, close) * (1 - spread), 4),
                "close": round(close, 4),
                "volume": volume,
            }
        )
    return bars


def _trend(n=260, start=100.0, drift=0.003, end=END):
    closes = [start * (1 + drift) ** i * (1 + 0.004 * math.sin(i)) for i in range(n)]
    return _bars_from_closes(closes, end)


def _tight_base(n=260, start=100.0, drift=0.004):
    """Uptrend, then ten quiet bars just under the high (a tight base near the pivot)."""
    run = [start * (1 + drift) ** i for i in range(n - 10)]
    peak = run[-1]
    tail = [peak * (0.975 + 0.004 * (i % 2)) for i in range(10)]
    bars = _bars_from_closes(run + tail)
    for bar in bars[-10:]:
        bar["high"] = round(bar["close"] * 1.004, 4)
        bar["low"] = round(bar["close"] * 0.996, 4)
    return bars


def _prices(symbols, generated_at="2026-12-17T12:00:00+00:00", failures=None):
    return {
        "source": "yahoo_chart_v8",
        "exchange": "NSE",
        "generated_at": generated_at,
        "symbols": symbols,
        "failures": failures or {},
    }


def _universe(extra=None):
    symbols = {
        "NIFTYBEES": _trend(drift=0.001),
        "STRONG": _tight_base(),
        "MID": _trend(drift=0.002),
        "WEAK": _trend(drift=-0.001),
        "FLAT": _trend(drift=0.0),
    }
    symbols.update(extra or {})
    return symbols


def _cfg(**overrides):
    cfg = sc.ScreenConfig(min_turnover_cr=0.0)
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


# --- indicators ------------------------------------------------------------


def test_sma_and_ema_of_constant_series_equal_the_constant():
    values = [10.0] * 30
    assert sc.sma(values, 20) == pytest.approx(10.0)
    assert sc.ema(values, 20) == pytest.approx(10.0)


def test_sma_returns_none_when_history_is_too_short():
    assert sc.sma([1.0, 2.0], 5) is None


def test_rsi_is_100_when_every_day_rises_and_mid_for_alternating_moves():
    assert sc.rsi([float(i) for i in range(1, 40)]) == pytest.approx(100.0)
    alternating = [100.0 + (1 if i % 2 else -1) for i in range(60)]
    assert 45 <= sc.rsi(alternating) <= 55


def test_atr_of_bars_with_a_fixed_range_equals_that_range():
    bars = [
        {"date": f"d{i}", "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0}
        for i in range(30)
    ]
    assert sc.atr(bars) == pytest.approx(4.0)


# --- input cleaning and the as-of date --------------------------------------


def test_clean_bars_sorts_by_date_and_drops_incomplete_rows():
    rows = [
        {"date": "2026-12-16", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 5},
        {"date": "2026-12-15", "open": 1, "high": 2, "low": 1, "close": None, "volume": 5},
        {"date": "2026-12-14", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 5},
        {"date": "2026-12-13", "open": 1, "high": 2, "low": 1, "close": float("nan")},
    ]
    cleaned = sc.clean_bars(rows)
    assert [b["date"] for b in cleaned] == ["2026-12-14", "2026-12-16"]


def test_infer_as_of_drops_a_session_still_open_when_prices_were_fetched():
    symbols = {
        "A": _trend(end="2026-12-18"),
        "B": _trend(end="2026-12-18"),
    }
    # 04:53 UTC is 10:23 India time, while the market is open.
    as_of, dropped = sc.infer_as_of(symbols, "2026-12-18T04:53:00+00:00")
    assert as_of == "2026-12-17"
    assert dropped == "2026-12-18"


def test_infer_as_of_keeps_the_last_session_when_fetched_after_the_close():
    symbols = {"A": _trend(end="2026-12-18"), "B": _trend(end="2026-12-18")}
    as_of, dropped = sc.infer_as_of(symbols, "2026-12-18T11:00:00+00:00")
    assert as_of == "2026-12-18"
    assert dropped is None


def test_explicit_as_of_ignores_later_bars():
    symbols = _universe()
    report = sc.screen(_prices(symbols), _cfg(as_of="2026-12-10"))
    assert report["as_of"] == "2026-12-10"
    strong = next(r for r in report["analyzed"] if r["symbol"] == "STRONG")
    assert strong["date"] == "2026-12-10"


def test_explicit_as_of_on_a_session_still_open_at_fetch_time_is_refused():
    symbols = _universe({"NIFTYBEES": _trend(drift=0.001, end="2026-12-18")})
    symbols["STRONG"] = _trend(end="2026-12-18")
    prices = _prices(symbols, generated_at="2026-12-18T04:53:00+00:00")
    with pytest.raises(sc.ScreenError, match="still open"):
        sc.screen(prices, _cfg(as_of="2026-12-18"))


def test_explicit_as_of_with_no_session_in_the_file_is_refused():
    with pytest.raises(sc.ScreenError, match="no bar on 2026-12-12"):
        sc.screen(_prices(_universe()), _cfg(as_of="2026-12-12"))  # a Saturday


# --- data warnings ------------------------------------------------------------


def test_symbol_without_a_bar_on_the_as_of_date_is_flagged_stale_and_not_ranked():
    stale = _tight_base()[:-1]  # ends one session early
    report = sc.screen(_prices(_universe({"LATE": stale})), _cfg(as_of=END))
    assert report["data_warnings"]["stale"] == {"LATE": stale[-1]["date"]}
    assert "LATE" not in [r["symbol"] for r in report["analyzed"]]
    assert "LATE" not in [c["symbol"] for c in report["candidates"]]


def test_coverage_counts_ranked_and_unranked_stocks():
    stale = _tight_base()[:-1]
    report = sc.screen(
        _prices(_universe({"LATE": stale, "NEWLIST": _trend(n=215)})), _cfg(as_of=END)
    )
    assert report["coverage"] == {
        "watchlist": 6,
        "ranked": 4,
        "stale": 1,
        "short_history": 1,
        "no_data": 0,
        "possible_corporate_action": 0,
    }
    assert "4 of 6 stocks ranked" in sc.render_markdown(report)


def test_short_history_is_reported_instead_of_crashing():
    short = _trend(n=215)
    report = sc.screen(_prices(_universe({"NEWLIST": short})), _cfg(as_of=END))
    assert "NEWLIST" in report["data_warnings"]["short_history"]
    assert "NEWLIST" not in [r["symbol"] for r in report["analyzed"]]


def test_one_day_jump_is_flagged_as_possible_corporate_action_and_not_a_leader():
    bars = _tight_base()
    for bar in bars[:120]:
        for key in ("open", "high", "low", "close"):
            bar[key] = round(bar[key] / 2.0, 4)  # unadjusted 1:2 split look-alike
    report = sc.screen(_prices(_universe({"SPLITCO": bars})), _cfg(as_of=END))
    assert "SPLITCO" in report["data_warnings"]["possible_corporate_action"]
    assert "SPLITCO" not in [r["symbol"] for r in report["leaders"]]


def test_fetch_failures_from_the_prices_file_are_carried_into_warnings():
    prices = _prices(_universe(), failures={"LTIM": "HTTP 404 from Yahoo chart API"})
    report = sc.screen(prices, _cfg(as_of=END))
    assert report["data_warnings"]["fetch_failures"] == {"LTIM": "HTTP 404 from Yahoo chart API"}


# --- trend, relative strength, regime -----------------------------------------


def test_trend_template_passes_a_steady_uptrend_and_fails_a_downtrend():
    report = sc.screen(_prices(_universe()), _cfg(as_of=END))
    by_symbol = {r["symbol"]: r for r in report["analyzed"]}
    assert by_symbol["STRONG"]["trend_template"] is True
    assert by_symbol["WEAK"]["trend_template"] is False


def test_rs_percentile_ranks_the_stronger_stock_higher():
    report = sc.screen(_prices(_universe()), _cfg(as_of=END))
    pct = {r["symbol"]: r["rs_percentile"] for r in report["analyzed"]}
    assert pct["STRONG"] > pct["MID"] > pct["FLAT"] > pct["WEAK"]
    assert "NIFTYBEES" not in pct


def test_market_regime_reads_the_benchmark():
    report = sc.screen(_prices(_universe()), _cfg(as_of=END))
    market = report["market"]
    assert market["benchmark"] == "NIFTYBEES"
    assert market["label"] == "UPTREND"
    down = _universe({"NIFTYBEES": _trend(drift=-0.002)})
    assert sc.screen(_prices(down), _cfg(as_of=END))["market"]["label"] == "DOWNTREND"


def test_stale_benchmark_still_reports_the_regime_with_its_date():
    symbols = _universe({"NIFTYBEES": _trend(drift=0.001)[:-1]})
    market = sc.screen(_prices(symbols), _cfg(as_of=END))["market"]
    assert market["stale"] is True
    assert market["date"] < END


# --- setups ---------------------------------------------------------------------


def _metrics(**overrides):
    base = {
        "close": 100.0,
        "atr_pct": 0.02,
        "range10_pct": 0.04,
        "to_pivot_pct": 0.02,
        "vs_ema20_pct": 0.01,
        "vs_sma50_pct": 0.06,
        "pullback_depth_pct": 0.02,
        "rsi14": 60.0,
    }
    base.update(overrides)
    return base


def test_tight_range_just_under_the_pivot_is_a_tight_setup():
    assert sc.classify_setup(_metrics(), sc.ScreenConfig()) == "TIGHT_NEAR_PIVOT"


def test_wide_range_or_far_pivot_is_not_tight():
    cfg = sc.ScreenConfig()
    assert sc.classify_setup(_metrics(range10_pct=0.09), cfg) is None
    assert sc.classify_setup(_metrics(to_pivot_pct=0.07), cfg) is None


def test_pullback_to_the_20_day_average_is_a_pullback_setup():
    m = _metrics(range10_pct=0.08, pullback_depth_pct=0.05, vs_ema20_pct=-0.01, rsi14=48.0)
    assert sc.classify_setup(m, sc.ScreenConfig()) == "PULLBACK"


def test_stock_hugging_its_high_is_not_a_pullback():
    m = _metrics(range10_pct=0.08, pullback_depth_pct=0.01, vs_ema20_pct=-0.01, rsi14=48.0)
    assert sc.classify_setup(m, sc.ScreenConfig()) is None


def test_oversold_pullback_is_rejected():
    m = _metrics(range10_pct=0.08, pullback_depth_pct=0.08, vs_ema20_pct=-0.015, rsi14=35.0)
    assert sc.classify_setup(m, sc.ScreenConfig()) is None


def test_screen_finds_the_tight_base_as_a_candidate():
    report = sc.screen(_prices(_universe()), _cfg(as_of=END))
    candidates = {c["symbol"]: c for c in report["candidates"]}
    assert candidates["STRONG"]["setup"] == "TIGHT_NEAR_PIVOT"
    assert "WEAK" not in candidates


# --- trade plan -----------------------------------------------------------------


def test_plan_puts_the_stop_under_the_10_day_low_and_the_target_at_2r():
    cfg = sc.ScreenConfig(equity=1_000_000, risk_pct=1.0, max_position_pct=30.0)
    plan = sc.plan_trade(close=957.35, low10=923.2, atr_value=18.0, cfg=cfg)
    # 923.2 less a 0.3% buffer is 920.43, rounded down to the 0.05 grid.
    assert plan["stop"] == pytest.approx(920.40)
    risk = 957.35 - 920.40
    assert plan["target"] == pytest.approx(1031.25)  # entry + 2 x 36.95, on the 0.05 grid
    assert plan["qty"] == math.floor(10_000 / risk)
    assert plan["size_limited_by"] == "risk"
    assert plan["risk_inr"] == pytest.approx(plan["qty"] * risk, abs=0.01)


def test_plan_caps_the_position_when_the_stop_is_tight():
    cfg = sc.ScreenConfig(equity=1_000_000, risk_pct=1.0, max_position_pct=30.0)
    plan = sc.plan_trade(close=1659.50, low10=1630.10, atr_value=33.0, cfg=cfg)
    assert plan["qty"] == math.floor(300_000 / 1659.50)
    assert plan["size_limited_by"] == "position_cap"
    assert plan["risk_pct_of_equity"] < 0.01  # a fraction of equity, like every *_pct field


def test_plan_flags_a_stop_wider_than_three_atr():
    plan = sc.plan_trade(close=100.0, low10=88.0, atr_value=2.0, cfg=sc.ScreenConfig())
    assert "wide_stop" in plan["flags"]


def test_plan_flags_a_stop_closer_than_one_atr():
    plan = sc.plan_trade(close=892.30, low10=885.55, atr_value=22.3, cfg=sc.ScreenConfig())
    assert "tight_stop" in plan["flags"]
    roomy = sc.plan_trade(close=957.35, low10=923.2, atr_value=18.0, cfg=sc.ScreenConfig())
    assert "tight_stop" not in roomy["flags"]


def test_plan_returns_none_when_the_low_is_not_below_the_close():
    assert sc.plan_trade(close=100.0, low10=100.0, atr_value=2.0, cfg=sc.ScreenConfig()) is None


# --- shortlist --------------------------------------------------------------------


def test_shortlist_takes_at_most_the_configured_number_per_sector():
    candidates = [
        {"symbol": "A", "sector": "Banks", "rs_percentile": 99},
        {"symbol": "B", "sector": "Banks", "rs_percentile": 98},
        {"symbol": "C", "sector": "Pharma", "rs_percentile": 97},
        {"symbol": "D", "sector": "Banks", "rs_percentile": 96},
    ]
    assert sc.shortlist(candidates, top=3, max_per_sector=1) == ["A", "C"]
    assert sc.shortlist(candidates, top=3, max_per_sector=2) == ["A", "B", "C"]


def test_shortlist_skips_plans_with_warning_flags():
    candidates = [
        {"symbol": "A", "sector": "Banks", "rs_percentile": 99, "plan": {"flags": ["tight_stop"]}},
        {"symbol": "B", "sector": "Banks", "rs_percentile": 98, "plan": {"flags": []}},
    ]
    assert sc.shortlist(candidates, top=3, max_per_sector=1) == ["B"]


def test_shortlist_totals_flag_a_set_larger_than_equity():
    cfg = sc.ScreenConfig(equity=1_000_000)
    plans = {
        "A": {"position_value": 600_000.0, "risk_inr": 9_000.0},
        "B": {"position_value": 500_000.0, "risk_inr": 8_000.0},
    }
    candidates = [{"symbol": s, "plan": p} for s, p in plans.items()]
    totals = sc.shortlist_totals(candidates, ["A", "B"], cfg)
    assert totals["position_value"] == 1_100_000.0
    assert totals["risk_inr"] == 17_000.0
    assert totals["risk_pct_of_equity"] == pytest.approx(0.017)
    assert totals["exceeds_equity"] is True
    assert sc.shortlist_totals(candidates, ["A"], cfg)["exceeds_equity"] is False


def test_load_sector_map_reads_symbol_sector_rows(tmp_path):
    path = tmp_path / "sectors.csv"
    path.write_text("symbol,sector\n# comment\nM&M,Auto\nINFY,IT\n", encoding="utf-8")
    assert sc.load_sector_map(path) == {"M&M": "Auto", "INFY": "IT"}


# --- command line -------------------------------------------------------------------


def test_cli_writes_markdown_and_json_reports(tmp_path, capsys):
    prices_path = tmp_path / "prices.json"
    prices = _prices(_universe(), failures={"LTIM": "HTTP 404 from Yahoo chart API"})
    prices_path.write_text(json.dumps(prices), encoding="utf-8")
    code = sc.main(
        [
            "--prices-json",
            str(prices_path),
            "--as-of",
            END,
            "--min-turnover-cr",
            "0",
            "--output-dir",
            str(tmp_path),
        ]
    )
    assert code == 0
    md = (tmp_path / f"nse_swing_screener_{END}.md").read_text(encoding="utf-8")
    data = json.loads((tmp_path / f"nse_swing_screener_{END}.json").read_text(encoding="utf-8"))
    assert "paper" in md.lower() and "not investment advice" in md.lower()
    assert "LTIM" in md
    assert data["as_of"] == END
    assert any(c["symbol"] == "STRONG" for c in data["candidates"])


def test_cli_exits_1_when_the_benchmark_is_missing(tmp_path, capsys):
    symbols = _universe()
    del symbols["NIFTYBEES"]
    prices_path = tmp_path / "prices.json"
    prices_path.write_text(json.dumps(_prices(symbols)), encoding="utf-8")
    code = sc.main(["--prices-json", str(prices_path), "--output-dir", str(tmp_path)])
    assert code == 1
    assert "NIFTYBEES" in capsys.readouterr().err


def test_cli_exits_1_when_the_prices_file_is_missing(tmp_path, capsys):
    code = sc.main(["--prices-json", str(tmp_path / "nope.json")])
    assert code == 1
    assert "Error" in capsys.readouterr().err


def test_cli_rejects_a_malformed_as_of_date_as_usage_error(tmp_path):
    with pytest.raises(SystemExit) as exc:
        sc.main(["--prices-json", str(tmp_path / "p.json"), "--as-of", "17-12-2026"])
    assert exc.value.code == 2
