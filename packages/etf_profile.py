"""Official TWSE ETF profile parser & bounded batch fetcher (t187ap47_L).

Batch-only module: never called during page load.
Reuses packages.etf_catalog proxy allowlist and URL constants.
Preserves honest empty/pending_ingestion status when holdings or announcements
are not provided by the TWSE fund basic-info feed.
"""
from __future__ import annotations

from datetime import date
import json
from typing import Any
from urllib.request import Request, urlopen

from packages.etf_catalog import (
    TWSE_OPENAPI_URL,
    _fetch_text_via_proxy,
    _parse_official_date,
    _should_use_proxy,
    looks_like_etf_code,
)


def _pick_str(row: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = row.get(key)
        if val is None:
            continue
        text = str(val).strip()
        if text and text not in {"-", "--", "N/A", "無"}:
            return text
    return None


def parse_twse_etf_profiles(
    payload: object,
    *,
    as_of_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Parse TWSE OpenAPI t187ap47_L JSON into normalized etf-profile.v1 records."""
    if not isinstance(payload, list):
        raise ValueError("invalid TWSE ETF OpenAPI JSON payload")
    today = date.fromisoformat(as_of_date[:10]) if as_of_date else date.today()
    out: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("基金代號") or item.get("證券代號") or "").strip().upper()
        if not looks_like_etf_code(symbol) or symbol.endswith(("C", "K")):
            continue
        name = _pick_str(item, "基金簡稱", "基金中文名稱") or symbol
        issuer = _pick_str(item, "發行人", "經理公司名稱", "投信公司", "總代理")
        tracking_index = _pick_str(item, "標的指數", "追蹤指數", "標的指數名稱", "投資標的")
        fund_type = _pick_str(item, "基金類型", "證券種類")
        listed_raw = _pick_str(item, "上市日期", "成立日期")
        listed_date = _parse_official_date(listed_raw, today=today) if listed_raw else None
        div_freq = _pick_str(item, "收益分配", "配息頻率")

        summary_parts = []
        if fund_type:
            summary_parts.append(f"基金類型：{fund_type}")
        if tracking_index:
            summary_parts.append(f"追蹤標的：{tracking_index}")
        if issuer:
            summary_parts.append(f"發行機構：{issuer}")
        strategy_summary = "｜".join(summary_parts) if summary_parts else None

        out[symbol] = {
            "schema_version": "etf-profile.v1",
            "symbol": symbol,
            "name": name,
            "as_of_date": today.isoformat(),
            "data_status": "partial",
            "strategy": {
                "tracking_index": tracking_index,
                "issuer": issuer,
                "fund_type": fund_type,
                "strategy_summary": strategy_summary,
                "dividend_frequency": div_freq,
                "listing_date": listed_date.isoformat() if listed_date else None,
                "expense_ratio_pct": None,
                "status": "available" if (tracking_index or issuer or fund_type) else "pending_ingestion",
            },
            "holdings": {
                "as_of_date": None,
                "total_count": None,
                "top_holdings": [],
                "status": "pending_ingestion",
            },
            "announcements": {
                "items": [],
                "status": "pending_ingestion",
            },
        }
    return out


def fetch_twse_etf_profiles(
    *,
    as_of_date: str | None = None,
    timeout_seconds: float = 10.0,
    opener=None,
    use_proxy: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch TWSE t187ap47_L ETF basic profiles via approved proxy or direct HTTPS."""
    actual_opener = urlopen if opener is None else opener
    if _should_use_proxy(opener, use_proxy):
        body_text = _fetch_text_via_proxy(
            TWSE_OPENAPI_URL,
            timeout_seconds=timeout_seconds,
            opener=actual_opener,
        )
        return parse_twse_etf_profiles(json.loads(body_text.lstrip("\ufeff")), as_of_date=as_of_date)
    request = Request(TWSE_OPENAPI_URL, headers={"User-Agent": "Janus/1.0", "Accept": "application/json"})
    with actual_opener(request, timeout=timeout_seconds) as response:
        body = response.read(4_000_001)
    if len(body) > 4_000_000:
        raise RuntimeError("oversized TWSE ETF OpenAPI response")
    return parse_twse_etf_profiles(json.loads(body.decode("utf-8-sig")), as_of_date=as_of_date)
