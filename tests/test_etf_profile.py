"""Tests for ETF official profile parsing, Migration 086, and CoreQueryService wiring."""
from __future__ import annotations

from pathlib import Path

from packages.etf_profile import parse_twse_etf_profiles
from packages.web_api.core import CoreQueryService


def test_parse_twse_etf_profiles_extracts_strategy_honestly() -> None:
    payload = [
        {
            "基金代號": "0050",
            "基金簡稱": "元大台灣50",
            "發行人": "元大投信",
            "標的指數": "臺灣50指數",
            "基金類型": "指數股票型",
            "上市日期": "20030630",
            "收益分配": "半年配",
        },
        {
            "基金代號": "2330",  # ordinary equity should be excluded
            "基金簡稱": "台積電",
        },
    ]
    parsed = parse_twse_etf_profiles(payload, as_of_date="2026-12-25")
    assert list(parsed.keys()) == ["0050"]
    item = parsed["0050"]
    assert item["schema_version"] == "etf-profile.v1"
    assert item["strategy"]["tracking_index"] == "臺灣50指數"
    assert item["strategy"]["issuer"] == "元大投信"
    assert item["strategy"]["listing_date"] == "2003-06-30"
    assert item["strategy"]["dividend_frequency"] == "半年配"
    assert item["strategy"]["status"] == "available"
    assert item["holdings"]["status"] == "pending_ingestion"
    assert item["announcements"]["status"] == "pending_ingestion"


def test_migration_086_files_and_allowlists() -> None:
    root = Path(__file__).parents[1]
    up_sql = (root / "infra/postgres/migrations/086_etf_profile_publication.sql").read_text(encoding="utf-8")
    down_sql = (root / "infra/postgres/migrations/rollback/086_etf_profile_publication_down.sql").read_text(encoding="utf-8")
    assert "-- PHASE: control-prepare" in up_sql
    assert "-- PHASE: acceptance" in up_sql
    assert "etf_profile_v1" in up_sql
    assert "086_etf_profile_publication" in up_sql
    assert "DELETE FROM control.stock_detail_publications WHERE pub_kind = 'etf_profile_v1'" in down_sql
    assert "086_etf_profile_publication" in (root / "scripts/gcp/analysis_schema_bootstrap.py").read_text(encoding="utf-8")
    assert "086_etf_profile_publication" in (root / ".github/workflows/serving-schema-migration-dev.yml").read_text(encoding="utf-8")


def test_core_query_service_exposes_etf_profile_v1() -> None:
    def fake_detail(symbol: str):
        return {
            "company_profile": None,
            "publications": {
                "etf_profile_v1": {
                    "schema_version": "etf-profile.v1",
                    "symbol": symbol,
                    "strategy": {"tracking_index": "臺灣50指數", "issuer": "元大投信", "status": "available"},
                }
            },
        }

    svc = CoreQueryService(lambda *_: [], serving_stock_detail_v2=fake_detail)
    res = svc.stock_detail_v2("0050")
    assert res["etf_profile_v1"]["strategy"]["tracking_index"] == "臺灣50指數"
    assert res["data_status"] == "partial"
