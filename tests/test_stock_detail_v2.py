"""Offline unit and API contract tests for Stock Detail v2 (L337-L347)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from packages.stock_detail_v2 import (
    compute_attributes_v1,
    compute_bull_bear_v1,
    compute_financial_ratios_v1,
    compute_peer_pe_v1,
    compute_tdcc_chips_v1,
    merge_investor_conferences,
    parse_company_profile_row,
    parse_investor_conferences,
    parse_tdcc_csv,
)
from packages.web_api import CoreQueryService
from services.api.app import create_app


def test_parse_company_profile_twse_and_tpex():
    twse = parse_company_profile_row(
        {
            "公司代號": "2330",
            "公司簡稱": "台積電",
            "公司名稱": "台灣積體電路製造股份有限公司",
            "產業別": "24",
            "成立日期": "19870221",
            "上市日期": "19940905",
            "普通股每股面額": "新台幣   10.0000元",
            "實收資本額": "259323649700",
            "已發行普通股數或TDR原股發行股數": "25932364970",
            "外國企業註冊地國": "－ ",
            "網址": "https://www.tsmc.com",
        },
        market="TWSE",
        source_id="twse",
        as_of_date="2026-12-20",
    )
    assert twse is not None
    assert twse["industry_code"] == "24"
    assert twse["industry_name"] == "半導體業"
    assert twse["listing_date"] == "1994-09-05"
    assert twse["paid_in_capital_twd"] == "259323649700.00"
    assert twse["issued_shares"] == 25932364970
    assert twse["foreign_registration"] is None

    tpex = parse_company_profile_row(
        {
            "SecuritiesCompanyCode": "6488",
            "CompanyAbbreviation": "環球晶",
            "CompanyName": "環球晶圓股份有限公司",
            "SecuritiesIndustryCode": "24",
            "DateOfIncorporation": "20111018",
            "DateOfListing": "20150925",
            "Paidin.Capital.NTDollars": "5281137250",
            "IssueShares": "528113725",
            "Registration": "Cayman",
            "WebAddress": "https://www.sas-globalwafers.com",
        },
        market="TPEX",
        source_id="tpex",
        as_of_date="2026-12-20",
    )
    assert tpex is not None
    assert tpex["industry_name"] == "半導體業"
    assert tpex["foreign_registration"] == "Cayman"
    assert tpex["issued_shares"] == 528113725


def test_tdcc_csv_parsing_and_stealth_selling_rule():
    csv_text = (
        "\ufeff資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%\n"
        "20261218,2330,1,1000,50000,10.50\n"
        "20261218,2330,4,200,40000,5.00\n"
        "20261218,2330,12,10,100000,15.00\n"
        "20261218,2330,15,5,500000,55.00\n"
        "20261218,2330,17,1215,690000,100.00\n"
    ).encode("utf-8")
    data_date, by_sym = parse_tdcc_csv(csv_text)
    assert data_date == "2026-12-18"
    assert "2330" in by_sym

    first = compute_tdcc_chips_v1(by_sym["2330"], data_date=data_date)
    assert first["major_400_pct"] == 70.0
    assert first["major_1000_pct"] == 55.0
    assert first["retail_10_pct"] == 15.5
    assert first["stealth_selling"]["status"] == "insufficient_history"
    assert first["stealth_selling"]["detected"] is False

    prev_high = {
        "history": [
            {
                "date": "2026-12-11",
                "major_400_pct": 70.8,
                "major_1000_pct": 55.5,
                "retail_10_pct": 15.1,
                "total_holders": 1200,
            }
        ]
    }
    second = compute_tdcc_chips_v1(by_sym["2330"], data_date=data_date, previous_payload=prev_high)
    assert second["stealth_selling"]["status"] == "detected"
    assert second["stealth_selling"]["detected"] is True
    assert second["major_400_delta_pct"] == -0.8
    assert second["retail_10_delta_pct"] == 0.4


def test_investor_conferences_clause_12_twse_trailing_space_and_merge():
    twse_rows = [
        {
            "公司代號": "2330",
            "主旨 ": "公告本公司受邀參加法人說明會",
            "符合條款": "第12款",
            "發言日期": "1151218",
            "事實發生日": "1151225",
            "說明": (
                "1.召開法人說明會之日期：115/12/25\r\n"
                "2.召開法人說明會之時間：14 時 00 分\r\n"
                "3.召開法人說明會之地點：台北"
            ),
        }
    ]
    tpex_rows = [
        {
            "SecuritiesCompanyCode": "8096",
            "主旨": "公告本公司受邀參加統一證券舉辦之線上法人說明會",
            "符合條款": "第12款",
            "發言日期": "1151218",
            "事實發生日": "1151222",
            "說明": (
                "1.召開法人說明會之日期：115/12/22\r\n"
                "2.召開法人說明會之時間：14 時 00 分\r\n"
                "3.召開法人說明會之地點：Webex線上法說會"
            ),
        }
    ]
    grouped = parse_investor_conferences(twse_rows, tpex_rows, as_of_date="2026-12-20")
    assert set(grouped.keys()) == {"2330", "8096"}
    merged = merge_investor_conferences(None, grouped["2330"], as_of_date="2026-12-20")
    assert merged["next_conference"]["conference_date"] == "2026-12-25"
    assert merged["next_conference"]["days_until"] == 5
    # Deduplicating the exact same event does not double-count.
    merged2 = merge_investor_conferences(merged, grouped["2330"], as_of_date="2026-12-20")
    assert len(merged2["events"]) == 1


def test_financial_ratios_positive_and_zero_denominator_guard():
    inc = [
        {
            "公司代號": "2330",
            "年度": "115",
            "季別": "3",
            "營業收入": "3000",
            "營業利益（損失）": "1200",
            "稅前淨利（淨損）": "1500",
            "本期淨利（淨損）": "1200",
            "淨利（淨損）歸屬於母公司業主": "1200",
        },
        {
            "公司代號": "9999",
            "年度": "115",
            "季別": "3",
            "營業收入": "1000",
            "營業利益（損失）": "-100",
            "稅前淨利（淨損）": "-200",
            "本期淨利（淨損）": "-200",
            "淨利（淨損）歸屬於母公司業主": "-200",
        },
    ]
    bal = [
        {
            "公司代號": "2330",
            "年度": "115",
            "季別": "3",
            "資產總計": "10000",
            "負債總計": "3000",
            "歸屬於母公司業主之權益合計": "6000",
            "每股參考淨值": "50.5",
        },
        {
            "公司代號": "9999",
            "年度": "115",
            "季別": "3",
            "資產總計": "0",
            "負債總計": "500",
            "歸屬於母公司業主之權益合計": "-100",
        },
    ]
    ratios = compute_financial_ratios_v1(inc, bal, as_of_date="2026-12-20")
    r = ratios["2330"]["latest"]
    assert r["core_business_ratio_pct"] == 80.0
    assert r["profit_margin_pct"] == 40.0
    assert r["roe_ytd_pct"] == 20.0
    assert r["roe_annualized_pct"] == 26.67
    assert r["roa_ytd_pct"] == 12.0
    assert r["debt_ratio_pct"] == 30.0

    bad = ratios["9999"]["latest"]
    assert bad["core_business_ratio_pct"] is None
    assert bad["roe_ytd_pct"] is None
    assert bad["roa_ytd_pct"] is None
    assert bad["debt_ratio_pct"] is None


def test_peer_pe_attributes_and_bull_bear():
    profiles = {
        "2330": {"industry_code": "24", "industry_name": "半導體業"},
        "2454": {"industry_code": "24", "industry_name": "半導體業"},
        "6488": {"industry_code": "24", "industry_name": "半導體業"},
        "9991": {"industry_code": "99", "industry_name": "冷門業"},
    }
    vals = {
        "2330": {"pe_ratio": "20"},
        "2454": {"pe_ratio": "16"},
        "6488": {"pe_ratio": "24"},
        "9991": {"pe_ratio": "12"},
    }
    peers = compute_peer_pe_v1(vals, profiles, as_of_date="2026-12-20")
    assert peers["2330"]["status"] == "available"
    assert peers["2330"]["peer_pe_median"] == 20.0
    assert peers["2454"]["relative_to_peer_pct"] == -20.0
    assert peers["9991"]["status"] == "insufficient_peers"
    assert peers["9991"]["peer_pe_median"] is None

    market_inputs = {
        "2330": {
            "avg_day_trade_shares_20d": 100000,
            "avg_volume_shares_20d": 500000,
            "return_5d_pct": 2.0,
            "daily_amplitude_pct": 3.0,
            "revenue_yoy_pct": 30.0,
            "eps_yoy_pct": 25.0,
            "return_60d_pct": 10.0,
            "dividend_yield_percent": 2.0,
            "eps_std_12q": 1.0,
            "volatility_20d_pct": 20.0,
            "pb_ratio": 5.0,
        },
        "2454": {
            "avg_day_trade_shares_20d": 50000,
            "avg_volume_shares_20d": 250000,
            "return_5d_pct": -1.0,
            "daily_amplitude_pct": 2.0,
            "revenue_yoy_pct": 10.0,
            "eps_yoy_pct": 5.0,
            "return_60d_pct": -2.0,
            "dividend_yield_percent": 5.0,
            "eps_std_12q": 0.5,
            "volatility_20d_pct": 15.0,
            "pb_ratio": 2.5,
        },
        "6488": {
            "avg_day_trade_shares_20d": None,
            "avg_volume_shares_20d": None,
            "return_5d_pct": None,
            "daily_amplitude_pct": None,
        },
    }
    attrs = compute_attributes_v1(market_inputs, peers, as_of_date="2026-12-20")
    assert attrs["2330"]["scores"]["short_term_score"] == 100.0
    assert attrs["2454"]["scores"]["dividend_score"] == 100.0
    assert attrs["6488"]["scores"]["short_term_score"] is None

    bb = compute_bull_bear_v1(
        {
            "foreign_net_5d_shares": 10000,
            "trust_net_5d_shares": -5000,
            "revenue_yoy_pct": 15.0,
            "latest_close": 100.0,
            "ma20": 95.0,
            "dividend_yield_percent": 4.5,
            "margin_balance_change_5d": None,
            "return_5d_pct": 2.0,
            "sbl_short_change_5d": 3000,
            "day_trade_ratio_pct": 50.0,
        },
        peers["2454"],
        as_of_date="2026-12-20",
    )
    assert bb["bull_matched"] == 5
    assert bb["bear_matched"] == 2
    assert bb["bear_evaluated"] == 5


def test_core_visual_series_market_activity_and_detail_v2_api():
    def fake_series(dataset, symbol, limit):
        if dataset == "market-activity":
            return [
                {"symbol": symbol, "trade_date": "2026-12-17", "metric": "margin_balance", "value": "1000", "source_id": "twse"},
                {"symbol": symbol, "trade_date": "2026-12-18", "metric": "margin_balance", "value": "1050", "source_id": "twse"},
                {"symbol": symbol, "trade_date": "2026-12-18", "metric": "day_trade_shares", "value": "250000", "source_id": "twse"},
            ]
        return []

    def fake_detail_v2(symbol):
        return {
            "company_profile": {"symbol": symbol, "market": "TWSE", "industry_name": "半導體業"},
            "publications": {
                "peer_pe_v1": {"status": "available", "peer_pe_median": 20.0},
                "attributes_v1": {"scores": {"short_term_score": 80.0}},
            },
        }

    query_core = CoreQueryService(
        lambda *_: [],
        serving_series=fake_series,
        serving_stock_detail_v2=fake_detail_v2,
    )
    series = query_core.visual_series("2330", "margin_balance", limit=10)
    assert series["data_status"] == "available"
    assert series["unit"] == "trading_units"
    assert [p["value"] for p in series["points"]] == ["1000", "1050"]

    public = MagicMock()
    public.require_enabled_symbol.return_value = "2330"
    app = create_app(object(), object(), public=public, query_core=query_core)
    client = TestClient(app)

    r1 = client.get("/api/v1/public/stocks/2330/visual-series?metric=margin_balance&limit=10")
    assert r1.status_code == 200
    assert r1.json()["unit"] == "trading_units"

    r2 = client.get("/api/v1/public/stocks/2330/detail-v2")
    assert r2.status_code == 200
    body = r2.json()
    assert body["schema_version"] == "stock-detail-v2.v1"
    assert body["data_status"] == "partial"
    assert body["company_profile"]["industry_name"] == "半導體業"
    assert body["peer_pe"]["peer_pe_median"] == 20.0
    assert body["tdcc_chips_v1"] is None


def test_migration_084_files_and_allowlists():
    root = Path(__file__).parents[1]
    up_sql = (root / "infra/postgres/migrations/084_stock_detail_v2_publications.sql").read_text(encoding="utf-8")
    down_sql = (root / "infra/postgres/migrations/rollback/084_stock_detail_v2_publications_down.sql").read_text(encoding="utf-8")
    assert "-- PHASE: publication" in up_sql
    assert "-- PHASE: acceptance" in up_sql
    assert "084_stock_detail_v2_publications" in up_sql
    assert "DROP VIEW IF EXISTS publication.stock_detail_publications" in down_sql
    assert "084_stock_detail_v2_publications" in (root / "scripts/gcp/analysis_schema_bootstrap.py").read_text(encoding="utf-8")
    assert "084_stock_detail_v2_publications" in (root / ".github/workflows/serving-schema-migration-dev.yml").read_text(encoding="utf-8")


def test_market_serving_query_and_serving_series_market_activity():
    from services.api.public_runtime import market_serving_query

    q = market_serving_query("core.market_activity_v1", ("2330", 110, 0))
    assert q is not None
    sql, params, payload_only = q
    assert "publication.market_serving_recent" in sql
    assert payload_only is True
    assert params == ("market-activity", "2330", 110, 0)

    q_cap = market_serving_query("core.market_activity_v1", ("2330", 5000, 0))
    assert q_cap is not None and q_cap[1][2] == 1500

    src = (Path(__file__).parents[1] / "services/api/public_runtime.py").read_text(encoding="utf-8")
    assert 'identifier = f"core.{dataset.replace(\'-\', \'_\')}_v1"' in src


def test_run_stock_detail_publications_streaming_and_multirow_upsert():
    import sys
    root = Path(__file__).parents[1]
    mart_root = str(root / "jobs/intelligence-mart")
    if mart_root not in sys.path:
        sys.path.insert(0, mart_root)
    from intelligence_mart.stock_detail_pub import run_stock_detail_publications

    class FakeCursor:
        def __init__(self, conn):
            self.conn = conn
            self._rows = []
            self._idx = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params=None):
            self.conn.queries.append((sql, params))
            self._idx = 0
            if "to_regclass('control.stock_detail_publications')" in sql:
                self._rows = [("control.stock_detail_publications",)]
            elif "FROM control.stock_company_profiles" in sql:
                self._rows = [
                    ("2330", "TWSE", "24", "半導體業"),
                    ("2454", "TWSE", "24", "半導體業"),
                    ("6488", "TPEX", "24", "半導體業"),
                ]
            elif "FROM control.stock_master" in sql:
                self._rows = [("2330",), ("2454",), ("6488",)]
            elif "dataset_id = 'ohlcv'" in sql:
                self._rows = [
                    (sym, f"2026-12-{d:02d}", "100", "102", "99", "10000")
                    for sym in ("2330", "2454", "6488")
                    for d in range(1, 25)
                ]
            elif "dataset_id = 'valuation'" in sql:
                self._rows = [
                    ("2330", "20", "5", "2.0"),
                    ("2454", "16", "4", "4.0"),
                    ("6488", "24", "3", "3.0"),
                ]
            elif "dataset_id = 'institutional'" in sql:
                self._rows = [
                    (sym, "foreign", f"2026-12-{d:02d}", "500")
                    for sym in ("2330", "2454", "6488")
                    for d in range(14, 19)
                ]
            elif "dataset_id = 'market-activity'" in sql:
                self._rows = [
                    (sym, "day_trade_shares", f"2026-12-{d:02d}", "3000")
                    for sym in ("2330", "2454", "6488")
                    for d in range(10, 19)
                ] + [
                    (sym, "margin_balance", f"2026-12-{d:02d}", str(1000 + d))
                    for sym in ("2330", "2454", "6488")
                    for d in range(10, 19)
                ]
            elif "dataset_id = 'financials'" in sql:
                self._rows = [
                    ("2330", "monthly_revenue", "monthly", "2025-11-30", "1000"),
                    ("2330", "monthly_revenue", "monthly", "2026-11-30", "1300"),
                    ("2330", "eps_single_quarter", "single_quarter", "2025-09-30", "10"),
                    ("2330", "eps_single_quarter", "single_quarter", "2026-09-30", "12"),
                ]
            elif "INSERT INTO control.stock_detail_publications" in sql:
                self.conn.inserts.append((sql, params))
                self._rows = []
            else:
                self._rows = []

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

        def fetchmany(self, size):
            chunk = self._rows[self._idx:self._idx + size]
            self._idx += len(chunk)
            return chunk

    class FakeTx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeConn:
        def __init__(self):
            self.queries = []
            self.inserts = []

        def cursor(self):
            return FakeCursor(self)

        def transaction(self):
            return FakeTx()

    conn = FakeConn()
    res = run_stock_detail_publications(connection=conn)
    assert res["status"] == "succeeded"
    assert res["symbols"] == 3
    assert res["rows_upserted"] == 9
    assert len(conn.inserts) == 1
    insert_sql, insert_params = conn.inserts[0]
    assert insert_sql.count("(%s,%s,%s,%s::jsonb,%s,%s::jsonb,now())") == 9
    assert len(insert_params) == 9 * 6
    assert all("SELECT symbol, payload_json FROM" not in q for q, _ in conn.queries)
