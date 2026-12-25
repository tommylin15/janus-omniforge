"""Tests for deterministic safety assessment, 5-year dividend fill summary, and /overview API."""
from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from packages.stock_safety_and_dividends import (
    compute_dividend_fill_summary,
    compute_safety_assessment,
)
from packages.web_api.core import CoreQueryService
from services.api.app import create_app


def _bar(day: str, close: float, high: float | None = None) -> dict:
    return {"date": day, "open": close, "high": high if high is not None else close, "low": close, "close": close}


def test_dividend_fill_summary_five_years_all_filled() -> None:
    history = []
    bars = []
    for yr in (2022, 2023, 2024, 2025, 2026):
        history.append({
            "ex_date": f"{yr}-07-10",
            "payment_date": f"{yr}-08-05",
            "cash_dividend_per_share": "2.00",
            "stock_dividend_ratio": "0",
            "source_name": "TWSE_TWT48U",
        })
        bars.append(_bar(f"{yr}-07-09", 100.0, 100.0))
        bars.append(_bar(f"{yr}-07-10", 98.5, 99.0))
        bars.append(_bar(f"{yr}-07-11", 100.2, 100.5))

    result = compute_dividend_fill_summary(history, bars, as_of_date=date(2026, 12, 25))
    assert result["schema_version"] == "dividends-summary.v1"
    assert result["evaluated_5y_count"] == 5
    assert result["fill_rate_5y_pct"] == 100.0
    assert result["avg_fill_days_5y"] == 2.0
    assert result["filled_all_5y"] is True
    assert result["consecutive_dividend_years"] == 5
    assert result["latest_annual_cash_dividend"] == 2.0
    assert result["history"][0]["ex_reference_price"] == 98.0
    assert result["history"][0]["fill_days"] == 2
    assert result["history"][0]["fill_status"] == "filled"


def test_dividend_fill_summary_handles_unfilled_and_missing_bars() -> None:
    history = [
        {"ex_date": "2026-07-10", "cash_dividend_per_share": "5.0", "stock_dividend_ratio": "0"},
        {"ex_date": "2025-07-10", "cash_dividend_per_share": "4.0", "stock_dividend_ratio": "0"},
        {"ex_date": "2024-07-10", "cash_dividend_per_share": "3.0", "stock_dividend_ratio": "0"},
    ]
    bars = [
        _bar("2026-07-09", 100.0),
        _bar("2026-07-10", 95.0, 96.0),
        _bar("2026-07-11", 95.5, 97.0),  # still below pre_close 100
        _bar("2025-07-09", 80.0),
        _bar("2025-07-10", 80.5, 81.0),  # filled day 1
    ]
    result = compute_dividend_fill_summary(history, bars, as_of_date=date(2026, 12, 25))
    assert result["evaluated_5y_count"] == 2
    assert result["fill_rate_5y_pct"] == 50.0
    assert result["avg_fill_days_5y"] == 1.0
    assert result["filled_all_5y"] is False
    statuses = {row["ex_date"]: row["fill_status"] for row in result["history"]}
    assert statuses["2026-07-10"] == "unfilled"
    assert statuses["2025-07-10"] == "filled"
    assert statuses["2024-07-10"] == "insufficient_bars"


def test_safety_assessment_grades_and_honest_insufficient_data() -> None:
    div_pass = {
        "latest_annual_cash_dividend": 5.0,
        "filled_all_5y": True,
        "fill_rate_5y_pct": 100.0,
        "evaluated_5y_count": 5,
        "consecutive_dividend_years": 12,
    }
    res_good = compute_safety_assessment(
        company_profile={"listing_date": "2000-01-01"},
        financial_ratios={
            "latest": {"roa_annualized_pct": 8.5, "core_business_ratio_pct": 92.0},
            "consecutive_profit_years": 12,
        },
        dividend_summary=div_pass,
        latest_close=100.0,
        as_of_date=date(2026, 12, 25),
    )
    assert res_good["passed_count"] == 7
    assert res_good["grade"] == "優良"

    res_mid = compute_safety_assessment(
        company_profile={"listing_date": "2010-01-01"},
        financial_ratios={
            "latest": {"roa_annualized_pct": 4.45, "core_business_ratio_pct": 53.42},
            "quarters": [{"period": "2026Q3"}],
        },
        dividend_summary={
            "latest_annual_cash_dividend": 2.0,
            "filled_all_5y": True,
            "consecutive_dividend_years": 26,
        },
        latest_close=100.0,
        as_of_date=date(2026, 12, 25),
    )
    by_id = {item["rule_id"]: item for item in res_mid["checks"]}
    assert by_id["cash_yield_gt_4"]["status"] == "fail"
    assert by_id["consecutive_profit_10y"]["status"] == "insufficient_data"
    assert by_id["roa_gt_5"]["status"] == "fail"
    assert by_id["core_income_ratio_gt_80"]["status"] == "fail"
    assert res_mid["passed_count"] == 3
    assert res_mid["grade"] == "留意"


def test_stock_overview_endpoint_aggregates_all_sections() -> None:
    def fake_series(dataset, symbol, limit):
        if dataset == "ohlcv":
            return [
                {"symbol": symbol, "trade_date": (date(2026, 7, 9) + timedelta(days=i)).isoformat(),
                 "open": "100", "high": "102", "low": "99", "close": "100", "volume_shares": "1000"}
                for i in range(5)
            ]
        return []

    def fake_detail_v2(symbol):
        return {
            "company_profile": {
                "symbol": symbol,
                "market": "TWSE",
                "industry_name": "電子上游-ABF",
                "listing_date": "1998-05-01",
            },
            "publications": {
                "financial_ratios_v1": {
                    "latest": {"roa_annualized_pct": 4.45, "core_business_ratio_pct": 85.0},
                    "quarters": [{"period": "2026Q3", "roa_annualized_pct": 4.45, "core_business_ratio_pct": 85.0}],
                },
            },
        }

    repo = MagicMock()
    repo.stock_identities.return_value = {
        "3037": {"symbol": "3037", "name": "欣興", "enabled": True, "instrument_kind": "COMMON_STOCK"}
    }
    repo.stock_dividends.return_value = {
        "next_dividend": None,
        "previous_dividend": {"ex_date": "2026-07-10", "cash_dividend_per_share": "6.0", "stock_dividend_ratio": "0"},
        "history": [
            {"ex_date": "2026-07-10", "payment_date": "2026-08-05", "cash_dividend_per_share": "6.0", "stock_dividend_ratio": "0", "source_name": "TWSE_TWT48U"}
        ],
    }

    query_core = CoreQueryService(
        lambda *_: [],
        serving_series=fake_series,
        serving_stock_detail_v2=fake_detail_v2,
    )
    public = MagicMock()
    public.require_enabled_symbol.return_value = "3037"

    app = create_app(repo, object(), public=public, query_core=query_core)
    client = TestClient(app)

    resp = client.get("/api/v1/public/stocks/3037/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["schema_version"] == "stock-overview.v1"
    assert body["symbol"] == "3037"
    assert body["header"]["stock_name"] == "欣興"
    assert body["detail_v2"]["company_profile"]["industry_name"] == "電子上游-ABF"
    assert body["dividends_v1"]["schema_version"] == "dividends-summary.v1"
    assert body["dividends_v1"]["history"][0]["fill_status"] == "filled"
    assert body["safety_v1"]["schema_version"] == "safety-assessment.v1"
    assert body["safety_v1"]["total_count"] == 7
    assert body["safety_v1"]["passed_count"] >= 3
    assert body["etf_profile_v1"] is None


def test_stock_overview_endpoint_returns_etf_profile_v1() -> None:
    repo = MagicMock()
    repo.stock_identities.return_value = {
        "0050": {"symbol": "0050", "name": "元大台灣50", "enabled": True, "instrument_kind": "ETF"}
    }
    repo.stock_dividends.return_value = {
        "next_dividend": None,
        "previous_dividend": {"ex_date": "2026-07-15", "cash_dividend_per_share": "1.0", "stock_dividend_ratio": "0"},
        "history": [
            {"ex_date": "2026-07-15", "cash_dividend_per_share": "1.0", "stock_dividend_ratio": "0"},
            {"ex_date": "2026-01-17", "cash_dividend_per_share": "2.7", "stock_dividend_ratio": "0"},
        ],
    }
    query_core = CoreQueryService(
        lambda *_: [],
        serving_series=lambda *_: [],
        serving_stock_detail_v2=lambda _: None,
    )
    public = MagicMock()
    public.require_enabled_symbol.return_value = "0050"

    app = create_app(repo, object(), public=public, query_core=query_core)
    client = TestClient(app)

    resp = client.get("/api/v1/public/stocks/0050/overview")
    assert resp.status_code == 200
    body = resp.json()
    etf = body["etf_profile_v1"]
    assert etf is not None
    assert etf["schema_version"] == "etf-profile.v1"
    assert etf["symbol"] == "0050"
    assert etf["strategy"]["dividend_frequency"] == "半年配"
    assert etf["strategy"]["status"] == "pending_ingestion"
    assert etf["holdings"]["status"] == "pending_ingestion"
    assert etf["holdings"]["top_holdings"] == []
    assert etf["announcements"]["status"] == "pending_ingestion"
    assert etf["announcements"]["items"] == []
