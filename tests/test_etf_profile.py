"""Tests for ETF official profile parsing, MoneyDJ holdings + snapshot diff, Migration 086, and CoreQueryService."""
from __future__ import annotations

import io
from pathlib import Path
import pytest

from packages.etf_profile import (
    build_fallback_etf_profile,
    compute_etf_holdings_diff,
    fetch_moneydj_etf_holdings,
    merge_etf_profile_with_holdings,
    parse_moneydj_etf_holdings,
    parse_twse_etf_profiles,
)
from packages.web_api.core import CoreQueryService


SAMPLE_MONEYDJ_0050_HTML = """
<html><body>
<div>資料日期：2026/12/24</div>
<table>
  <tr><th>個股名稱</th><th>投資比例(%)</th><th>持有股數 / 口數</th></tr>
  <tr><td>聯發科(2454.TW)</td><td>6.02</td><td>41,448,158</td></tr>
  <tr><td>台積電(2330.TW)</td><td>60.26</td><td>687,512,609</td></tr>
  <tr><td>鴻海(2317.TW)</td><td>3.20</td><td>343,777,314</td></tr>
  <tr><td>合計</td><td>69.48</td><td>-</td></tr>
</table>
</body></html>
"""

SAMPLE_MONEYDJ_00679B_HTML = """
<html><body>
<div>資料日期：2026/12/24</div>
<table>
  <tr><th>個股名稱</th><th>投資比例(%)</th><th>持有股數 / 口數</th></tr>
  <tr><td>US TREASURY N/B 4.75% 05/15/2055</td><td>5.80</td><td>N/A</td></tr>
  <tr><td>US TREASURY N/B 4.625% 02/15/2055</td><td>5.73</td><td>N/A</td></tr>
</table>
</body></html>
"""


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


def test_parse_moneydj_etf_holdings_equity_and_bond() -> None:
    eq = parse_moneydj_etf_holdings(SAMPLE_MONEYDJ_0050_HTML, as_of_date="2026-12-26")
    assert eq["status"] == "available"
    assert eq["source"] == "moneydj"
    assert eq["as_of_date"] == "2026-12-24"
    assert eq["total_count"] == 3
    assert [r["symbol"] for r in eq["top_holdings"]] == ["2330", "2454", "2317"]
    assert eq["top_holdings"][0]["name"] == "台積電"
    assert eq["top_holdings"][0]["weight_pct"] == 60.26
    assert eq["top_holdings"][0]["shares"] == 687512609

    bond = parse_moneydj_etf_holdings(SAMPLE_MONEYDJ_00679B_HTML, as_of_date="2026-12-26")
    assert bond["status"] == "available"
    assert bond["total_count"] == 2
    assert bond["top_holdings"][0]["symbol"] == ""
    assert bond["top_holdings"][0]["name"] == "US TREASURY N/B 4.75% 05/15/2055"
    assert "shares" not in bond["top_holdings"][0]

    empty = parse_moneydj_etf_holdings("<html><body>no table</body></html>", as_of_date="2026-12-26")
    assert empty["status"] == "pending_ingestion"
    assert empty["top_holdings"] == []


def test_compute_etf_holdings_diff_and_merge_preserves_last_success() -> None:
    prev_h = {
        "as_of_date": "2026-12-23",
        "total_count": 3,
        "source": "moneydj",
        "status": "available",
        "top_holdings": [
            {"symbol": "2330", "name": "台積電", "weight_pct": 59.50},
            {"symbol": "2454", "name": "聯發科", "weight_pct": 6.00},
            {"symbol": "2303", "name": "聯電", "weight_pct": 1.20},
        ],
    }
    curr_h = {
        "as_of_date": "2026-12-24",
        "total_count": 3,
        "source": "moneydj",
        "status": "available",
        "top_holdings": [
            {"symbol": "2330", "name": "台積電", "weight_pct": 60.26},  # +0.76% -> 權重調整
            {"symbol": "2454", "name": "聯發科", "weight_pct": 6.10},  # +0.10% -> ignored
            {"symbol": "2317", "name": "鴻海", "weight_pct": 3.20},     # added -> 新增成分股
        ],
    }

    # First ingestion: no diff spam
    first = compute_etf_holdings_diff(None, prev_h)
    assert first["items"] == []
    assert first["status"] == "available"

    # Same date: no duplicate diff
    same = compute_etf_holdings_diff(prev_h, prev_h)
    assert same["items"] == []

    # Subsequent date: detects added, removed, and >= 0.5% weight shift
    diff = compute_etf_holdings_diff(prev_h, curr_h)
    categories = [item["category"] for item in diff["items"]]
    assert "新增成分股" in categories
    assert "剔除成分股" in categories
    assert "權重調整" in categories
    assert len(diff["items"]) == 3
    assert all(item["date"] == "2026-12-24" for item in diff["items"])

    # Merge upgrades data_status and preserves last-success on failure
    base = parse_twse_etf_profiles(
        [{"基金代號": "0050", "基金簡稱": "元大台灣50", "發行人": "元大投信", "標的指數": "臺灣50指數"}],
        as_of_date="2026-12-24",
    )["0050"]
    prev_profile = merge_etf_profile_with_holdings(base, fetched_holdings=prev_h)
    assert prev_profile["data_status"] == "available"

    updated = merge_etf_profile_with_holdings(base, prev_profile=prev_profile, fetched_holdings=curr_h)
    assert updated["data_status"] == "available"
    assert len(updated["announcements"]["items"]) == 3

    # Upstream failure preserves last-success holdings & announcements
    fallback = merge_etf_profile_with_holdings(base, prev_profile=updated, fetched_holdings=None)
    assert fallback["data_status"] == "available"
    assert fallback["holdings"]["as_of_date"] == "2026-12-24"
    assert len(fallback["announcements"]["items"]) == 3

    # Fallback profile shell for TPEx ETF
    tpex_shell = build_fallback_etf_profile("00679B", name="元大美債20年", as_of_date="2026-12-24")
    assert tpex_shell["symbol"] == "00679B"
    assert tpex_shell["strategy"]["status"] == "pending_ingestion"


def test_fetch_moneydj_etf_holdings_direct_and_validation() -> None:
    class _Resp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    seen_urls: list[str] = []

    def fake_opener(req, timeout=10.0):
        seen_urls.append(req.full_url)
        return _Resp(SAMPLE_MONEYDJ_0050_HTML.encode("utf-8"))

    res = fetch_moneydj_etf_holdings("0050", as_of_date="2026-12-26", opener=fake_opener, use_proxy=False)
    assert seen_urls == ["https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm?etfid=0050.TW"]
    assert res["status"] == "available"
    assert res["top_holdings"][0]["symbol"] == "2330"

    with pytest.raises(ValueError):
        fetch_moneydj_etf_holdings("2330", opener=fake_opener, use_proxy=False)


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
