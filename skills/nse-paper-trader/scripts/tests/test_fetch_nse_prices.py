"""Tests for fetch_nse_prices.py (offline; the network call is injected)."""

import json
from pathlib import Path

import fetch_nse_prices as fnp
import pytest

FIXTURE = Path(__file__).resolve().parents[2] / "assets" / "yahoo_chart_fixture.json"


def _fixture_payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_yahoo_symbol_adds_exchange_suffix():
    assert fnp.yahoo_symbol("reliance", "NSE") == "RELIANCE.NS"
    assert fnp.yahoo_symbol("500325", "BSE") == "500325.BO"
    assert fnp.yahoo_symbol("M&M", "NSE") == "M%26M.NS"


def test_normalize_symbol_accepts_indian_tickers():
    assert fnp.normalize_symbol(" bajaj-auto ") == "BAJAJ-AUTO"
    assert fnp.normalize_symbol("M&M") == "M&M"
    with pytest.raises(ValueError):
        fnp.normalize_symbol("RELIANCE.NS")
    with pytest.raises(ValueError):
        fnp.normalize_symbol("")


def test_parse_chart_skips_null_rows_and_uses_exchange_dates():
    parsed = fnp.parse_chart(_fixture_payload())
    assert parsed["currency"] == "INR"
    bars = parsed["bars"]
    assert [b["date"] for b in bars] == ["2025-12-15", "2025-12-16", "2025-12-17"]
    assert bars[-1] == {
        "date": "2025-12-17",
        "open": 1244.0,
        "high": 1255.0,
        "low": 1240.2,
        "close": 1251.4,
        "volume": 9234500,
    }
    assert parsed["last_price"] == 1251.4
    assert parsed["last_price_time"].startswith("2025-12-17T15:30:00+05:30")


def test_parse_chart_reports_provider_error():
    payload = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data"}}}
    with pytest.raises(fnp.FetchError, match="No data"):
        fnp.parse_chart(payload)


def test_parse_chart_rejects_missing_quote_block():
    payload = {"chart": {"result": [{"meta": {}, "timestamp": [1], "indicators": {}}]}}
    with pytest.raises(fnp.FetchError):
        fnp.parse_chart(payload)


def test_fetch_all_collects_failures_without_aborting():
    def fake_get(url, timeout):
        if "BADSYM" in url:
            raise fnp.FetchError("HTTP 404")
        return _fixture_payload()

    result = fnp.fetch_all(["RELIANCE", "BADSYM"], "NSE", "1y", timeout=5, http_get=fake_get)
    assert list(result["symbols"]) == ["RELIANCE"]
    assert result["failures"] == {"BADSYM": "HTTP 404"}
    assert result["exchange"] == "NSE"
    assert result["source"] == "yahoo_chart_v8"
    assert result["last_prices"]["RELIANCE"]["price"] == 1251.4


def test_main_writes_json_and_exits_nonzero_when_nothing_fetched(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fnp, "http_get_json", lambda url, timeout: _fixture_payload())
    out = tmp_path / "prices.json"
    code = fnp.main(["--symbols", "RELIANCE,TCS", "--output", str(out)])
    assert code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert set(data["symbols"]) == {"RELIANCE", "TCS"}
    assert data["symbols"]["TCS"][0]["date"] == "2025-12-15"

    def always_fail(url, timeout):
        raise fnp.FetchError("blocked")

    monkeypatch.setattr(fnp, "http_get_json", always_fail)
    code = fnp.main(["--symbols", "RELIANCE", "--output", str(tmp_path / "x.json")])
    assert code == 1
    assert "blocked" in capsys.readouterr().err


def test_main_reads_symbols_file(tmp_path, monkeypatch):
    monkeypatch.setattr(fnp, "http_get_json", lambda url, timeout: _fixture_payload())
    symbols_file = tmp_path / "watchlist.txt"
    symbols_file.write_text("# my list\nINFY\n\nhdfcbank\n", encoding="utf-8")
    out = tmp_path / "prices.json"
    assert fnp.main(["--symbols-file", str(symbols_file), "--output", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert set(data["symbols"]) == {"INFY", "HDFCBANK"}


def test_main_rejects_bad_range(capsys):
    with pytest.raises(SystemExit) as exc:
        fnp.main(["--symbols", "INFY", "--range", "7y"])
    assert exc.value.code == 2
