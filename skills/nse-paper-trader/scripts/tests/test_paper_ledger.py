"""Tests for paper_ledger.py: a virtual INR cash-equity portfolio."""

import json

import paper_ledger as pl
import pytest


def _ledger(capital=100000.0, fee_pct=0.0):
    return pl.new_ledger(capital=capital, fee_pct=fee_pct, created="2026-12-18")


# --- ledger arithmetic ---------------------------------------------------


def test_new_ledger_starts_with_cash_only():
    ledger = _ledger()
    assert ledger["currency"] == "INR"
    assert ledger["cash"] == 100000.0
    assert ledger["positions"] == {}
    assert ledger["trades"] == []
    assert ledger["mode"] == "paper"


def test_new_ledger_rejects_non_positive_capital():
    with pytest.raises(pl.LedgerError):
        pl.new_ledger(capital=0, fee_pct=0.0, created="2026-12-18")


def test_buy_reduces_cash_and_opens_position_with_fees_in_cost():
    ledger = _ledger(fee_pct=0.1)
    trade = pl.buy(ledger, "infy", 10, 1500.0, "2026-12-18", stop=1440.0, target=1650.0)
    # 10 * 1500 = 15000, fee 0.1% = 15
    assert trade["side"] == "BUY"
    assert trade["fees"] == 15.0
    assert ledger["cash"] == 100000.0 - 15015.0
    pos = ledger["positions"]["INFY"]
    assert pos["qty"] == 10
    assert pos["avg_cost"] == 1501.5
    assert pos["stop"] == 1440.0
    assert pos["target"] == 1650.0
    assert pos["opened"] == "2026-12-18"


def test_buy_rejects_when_cash_is_short():
    ledger = _ledger(capital=10000.0)
    with pytest.raises(pl.LedgerError, match="cash"):
        pl.buy(ledger, "TCS", 5, 4000.0, "2026-12-18")
    assert ledger["cash"] == 10000.0
    assert ledger["trades"] == []


@pytest.mark.parametrize("qty", [0, -1, 1.5])
def test_buy_requires_whole_positive_shares(qty):
    with pytest.raises(pl.LedgerError):
        pl.buy(_ledger(), "TCS", qty, 100.0, "2026-12-18")


def test_buy_rejects_stop_above_entry():
    with pytest.raises(pl.LedgerError, match="stop"):
        pl.buy(_ledger(), "TCS", 1, 100.0, "2026-12-18", stop=101.0)


def test_second_buy_averages_cost():
    ledger = _ledger()
    pl.buy(ledger, "SBIN", 10, 800.0, "2026-12-18")
    pl.buy(ledger, "SBIN", 10, 900.0, "2026-12-19")
    pos = ledger["positions"]["SBIN"]
    assert pos["qty"] == 20
    assert pos["avg_cost"] == 850.0
    assert pos["opened"] == "2026-12-18"


def test_sell_realizes_pnl_and_closes_position():
    ledger = _ledger(fee_pct=0.1)
    pl.buy(ledger, "INFY", 10, 1500.0, "2026-12-18")
    trade = pl.sell(ledger, "INFY", 10, 1600.0, "2026-12-26", reason="target")
    # proceeds 16000 - fee 16 = 15984; cost basis 15015
    assert trade["realized_pnl"] == 969.0
    assert trade["reason"] == "target"
    assert "INFY" not in ledger["positions"]
    assert ledger["cash"] == pytest.approx(100000.0 - 15015.0 + 15984.0)


def test_partial_sell_keeps_remaining_shares_at_same_cost():
    ledger = _ledger()
    pl.buy(ledger, "ITC", 100, 400.0, "2026-12-18")
    trade = pl.sell(ledger, "ITC", 40, 380.0, "2026-12-20", reason="stop")
    assert trade["realized_pnl"] == -800.0
    assert ledger["positions"]["ITC"]["qty"] == 60
    assert ledger["positions"]["ITC"]["avg_cost"] == 400.0


def test_sell_more_than_held_is_rejected():
    ledger = _ledger()
    pl.buy(ledger, "ITC", 10, 400.0, "2026-12-18")
    with pytest.raises(pl.LedgerError, match="hold"):
        pl.sell(ledger, "ITC", 11, 410.0, "2026-12-19")
    with pytest.raises(pl.LedgerError, match="hold"):
        pl.sell(ledger, "TCS", 1, 4000.0, "2026-12-19")


# --- valuation -----------------------------------------------------------


def test_valuation_marks_positions_and_flags_stop_and_target():
    ledger = _ledger()
    pl.buy(ledger, "INFY", 10, 1500.0, "2026-12-18", stop=1440.0, target=1650.0)
    pl.buy(ledger, "TCS", 5, 4000.0, "2026-12-18", stop=3800.0, target=4400.0)
    pl.buy(ledger, "ITC", 10, 400.0, "2026-12-18")
    bars = {
        "INFY": {"date": "2026-12-19", "close": 1450.0, "low": 1435.0, "high": 1505.0},
        "TCS": {"date": "2026-12-19", "close": 4390.0, "low": 4300.0, "high": 4410.0},
    }
    val = pl.valuation(ledger, bars)
    rows = {r["symbol"]: r for r in val["positions"]}
    assert rows["INFY"]["unrealized_pnl"] == -500.0
    assert rows["INFY"]["alert"] == "STOP_HIT"
    assert rows["TCS"]["alert"] == "TARGET_HIT"
    # no price for ITC: valued at cost and marked stale
    assert rows["ITC"]["price_source"] == "cost"
    assert rows["ITC"]["alert"] == "NO_PRICE"
    expected_equity = ledger["cash"] + 10 * 1450.0 + 5 * 4390.0 + 10 * 400.0
    assert val["equity"] == pytest.approx(expected_equity)
    assert val["return_pct"] == pytest.approx((expected_equity / 100000.0 - 1) * 100, abs=0.01)


def test_performance_counts_wins_and_losses_from_sells():
    ledger = _ledger()
    pl.buy(ledger, "A", 10, 100.0, "2026-12-01")
    pl.sell(ledger, "A", 10, 110.0, "2026-12-05")
    pl.buy(ledger, "B", 10, 100.0, "2026-12-01")
    pl.sell(ledger, "B", 10, 95.0, "2026-12-05")
    pl.buy(ledger, "C", 10, 100.0, "2026-12-01")
    pl.sell(ledger, "C", 10, 120.0, "2026-12-05")
    perf = pl.performance(ledger)
    assert perf["closed_trades"] == 3
    assert perf["wins"] == 2
    assert perf["losses"] == 1
    assert perf["win_rate_pct"] == pytest.approx(66.67, abs=0.01)
    assert perf["realized_pnl"] == 250.0


def test_last_bars_from_prices_file_uses_latest_row(tmp_path):
    prices = {
        "symbols": {
            "INFY": [
                {"date": "2026-12-17", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1},
                {"date": "2026-12-18", "open": 1, "high": 3, "low": 1, "close": 2.5, "volume": 1},
            ]
        }
    }
    path = tmp_path / "prices.json"
    path.write_text(json.dumps(prices), encoding="utf-8")
    bars = pl.last_bars_from_file(path)
    assert bars["INFY"]["close"] == 2.5
    assert bars["INFY"]["date"] == "2026-12-18"


# --- CLI -----------------------------------------------------------------


def _write_prices(tmp_path, close=1600.0):
    path = tmp_path / "prices.json"
    bar = {
        "date": "2026-12-18",
        "open": 1,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1,
    }
    path.write_text(json.dumps({"symbols": {"INFY": [bar]}}), encoding="utf-8")
    return path


def test_cli_round_trip(tmp_path, capsys):
    ledger_path = tmp_path / "paper" / "ledger.json"
    prices = _write_prices(tmp_path, close=1500.0)
    base = ["--ledger", str(ledger_path)]

    assert pl.main(base + ["init", "--capital", "500000", "--fee-pct", "0"]) == 0
    # init refuses to overwrite an existing ledger
    assert pl.main(base + ["init", "--capital", "1"]) == 1
    assert "exists" in capsys.readouterr().err

    # price taken from the prices file when --price is omitted
    assert (
        pl.main(
            base
            + [
                "buy",
                "INFY",
                "--qty",
                "10",
                "--prices-json",
                str(prices),
                "--stop",
                "1400",
                "--note",
                "RS leader",
            ]
        )
        == 0
    )
    data = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert data["positions"]["INFY"]["avg_cost"] == 1500.0
    assert data["trades"][0]["note"] == "RS leader"
    assert data["trades"][0]["price_source"].startswith("prices-json")

    prices = _write_prices(tmp_path, close=1600.0)
    out_dir = tmp_path / "reports"
    assert (
        pl.main(
            base
            + [
                "report",
                "--prices-json",
                str(prices),
                "--output-dir",
                str(out_dir),
                "--as-of",
                "2026-12-19",
            ]
        )
        == 0
    )
    md = (out_dir / "nse_paper_trader_report_2026-12-19.md").read_text(encoding="utf-8")
    js = json.loads(
        (out_dir / "nse_paper_trader_report_2026-12-19.json").read_text(encoding="utf-8")
    )
    assert "Paper trading only" in md
    assert "INFY" in md
    assert js["valuation"]["positions"][0]["unrealized_pnl"] == 1000.0

    assert (
        pl.main(base + ["sell", "INFY", "--qty", "10", "--price", "1600", "--reason", "target"])
        == 0
    )
    data = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert data["positions"] == {}
    assert data["cash"] == 501000.0


def test_cli_missing_ledger_is_an_error(tmp_path, capsys):
    code = pl.main(["--ledger", str(tmp_path / "none.json"), "status"])
    assert code == 1
    assert "init" in capsys.readouterr().err


def test_cli_buy_needs_a_price(tmp_path, capsys):
    ledger_path = tmp_path / "ledger.json"
    assert pl.main(["--ledger", str(ledger_path), "init"]) == 0
    assert pl.main(["--ledger", str(ledger_path), "buy", "INFY", "--qty", "1"]) == 1
    assert "--price" in capsys.readouterr().err


def test_cli_failed_trade_leaves_ledger_unchanged(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    assert pl.main(["--ledger", str(ledger_path), "init", "--capital", "1000"]) == 0
    before = ledger_path.read_text(encoding="utf-8")
    assert (
        pl.main(["--ledger", str(ledger_path), "buy", "INFY", "--qty", "10", "--price", "1500"])
        == 1
    )
    assert ledger_path.read_text(encoding="utf-8") == before
