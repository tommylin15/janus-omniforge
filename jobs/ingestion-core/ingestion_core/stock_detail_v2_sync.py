"""Non-blocking official free data sync for Stock Detail v2 (L343-L347).

Syncs:
- TDCC weekly shareholding dispersion CSV (tdcc_chips_v1)
- TWSE/TPEx Clause 12 investor conferences from daily material info (investor_conferences_v1)
- TWSE/TPEx official income + balance-sheet financial ratios (financial_ratios_v1)
- Optional catch-up of rich company profiles (stock_company_profiles)
- Bounded 5-year monthly revenue backfill for focus/watchlist/held symbols
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from http.client import IncompleteRead
import json
from time import sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from packages.stock_detail_v2 import (
    compute_financial_ratios_v1,
    compute_tdcc_chips_v1,
    merge_investor_conferences,
    parse_investor_conferences,
    parse_tdcc_csv,
)
from packages.taiwan_proxy import ProxyFetchError, fetch_bytes_via_proxy, should_use_official_proxy

TAIPEI = timezone(timedelta(hours=8))
TDCC_CSV_URL = "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5"
TWSE_EVENTS_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
TPEX_EVENTS_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"
_SUFFIXES = ("ci", "basi", "bd", "fh", "ins", "mim")
TWSE_INCOME_URLS = tuple(f"https://openapi.twse.com.tw/v1/opendata/t187ap06_L_{s}" for s in _SUFFIXES)
TWSE_BALANCE_URLS = tuple(f"https://openapi.twse.com.tw/v1/opendata/t187ap07_L_{s}" for s in _SUFFIXES)
TPEX_INCOME_URLS = tuple(f"https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_{s}" for s in _SUFFIXES)
TPEX_BALANCE_URLS = tuple(f"https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap07_O_{s}" for s in _SUFFIXES)
FOCUS_12 = ("2330", "2317", "2454", "2382", "2308", "2882", "2881", "2603", "6488", "8069", "5347", "3293", "4958")


def _fetch_bytes(url: str, *, timeout_seconds: float = 25.0, use_proxy: bool = True, require_json: bool = False) -> bytes:
    if use_proxy and should_use_official_proxy(url):
        try:
            return fetch_bytes_via_proxy(url, timeout_seconds=min(timeout_seconds, 20.0), require_json=require_json)
        except (ProxyFetchError, HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass
    retryable_codes = {307, 308, 429, 500, 502, 503, 504}
    req = Request(
        url,
        headers={
            "Accept": "application/json, text/csv, text/plain, */*",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
            "User-Agent": "Mozilla/5.0 (compatible; JanusAI-Ingestion/1.0)",
        },
    )
    for attempt in range(3):
        try:
            with urlopen(req, timeout=timeout_seconds) as resp:
                return resp.read()
        except HTTPError as exc:
            if exc.code not in retryable_codes or attempt >= 2:
                raise
        except (IncompleteRead, URLError, TimeoutError):
            if attempt >= 2:
                raise
        sleep(min(4.0, 0.8 * (2 ** attempt)))
    raise RuntimeError(f"Unreachable retry loop for {url}")


def _fetch_json_list(url: str) -> list[dict[str, Any]]:
    raw = _fetch_bytes(url, timeout_seconds=20.0, use_proxy=True, require_json=True)
    doc = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(doc, list):
        return []
    return [item for item in doc if isinstance(item, dict)]


def run_daily_sync(
    *,
    include_tdcc: bool = True,
    include_conferences: bool = True,
    include_ratios: bool = True,
    include_profiles: bool = False,
) -> dict[str, Any]:
    """Run independent non-blocking sync tasks for Stock Detail v2 publications."""
    from .__main__ import _control_plane
    from .sources import CollectionRequest, twse_company_profile_adapter, tpex_company_profile_adapter

    today_taipei = datetime.now(TAIPEI).date()
    as_of = today_taipei.isoformat()
    summary: dict[str, Any] = {
        "component": "ingestion-core",
        "operation": "stock-detail-v2-sync",
        "as_of_date": as_of,
        "steps": {},
    }

    with _control_plane() as control:
        if include_profiles:
            try:
                all_profiles: list[dict[str, Any]] = []
                for adapter in (twse_company_profile_adapter(), tpex_company_profile_adapter()):
                    req = CollectionRequest(
                        execution_id="sdv2-profiles",
                        trace_id="sdv2-profiles",
                        source_id=adapter.source_id,
                        dataset_id=adapter.dataset_id,
                        market=adapter.market,
                        symbols=(),
                        window_start=today_taipei,
                        window_end=today_taipei,
                        timeout_seconds=25,
                    )
                    resp = adapter.fetch(req)
                    rows = [dict(r) for r in resp.rows]
                    control.refresh_official_stock_profiles(tuple(rows))
                    all_profiles.extend(rows)
                count = control.upsert_stock_company_profiles(all_profiles)
                summary["steps"]["profiles"] = {"status": "succeeded", "fetched": len(all_profiles), "upserted": count}
            except Exception as exc:
                summary["steps"]["profiles"] = {"status": "unavailable", "error_code": type(exc).__name__[:64]}

        if include_tdcc:
            try:
                raw_csv = _fetch_bytes(TDCC_CSV_URL, timeout_seconds=35.0, use_proxy=False, require_json=False)
                data_date, by_symbol = parse_tdcc_csv(raw_csv)
                if not data_date or not by_symbol:
                    summary["steps"]["tdcc"] = {"status": "empty", "data_date": data_date, "symbols": 0}
                else:
                    existing = control.read_stock_detail_publications("tdcc_chips_v1")
                    records = []
                    for sym, levels in by_symbol.items():
                        payload = compute_tdcc_chips_v1(levels, data_date=data_date, previous_payload=existing.get(sym))
                        records.append((sym, "tdcc_chips_v1", data_date, ["tdcc"], "tdcc-chips-v1", payload))
                    upserted = control.upsert_stock_detail_publications(records)
                    summary["steps"]["tdcc"] = {
                        "status": "succeeded",
                        "data_date": data_date,
                        "parsed_symbols": len(by_symbol),
                        "upserted": upserted,
                    }
            except Exception as exc:
                summary["steps"]["tdcc"] = {"status": "unavailable", "error_code": type(exc).__name__[:64]}

        if include_conferences:
            try:
                twse_rows: list[dict[str, Any]] = []
                tpex_rows: list[dict[str, Any]] = []
                fetch_errors: list[str] = []
                try:
                    twse_rows = _fetch_json_list(TWSE_EVENTS_URL)
                except Exception as exc:
                    fetch_errors.append(f"twse:{type(exc).__name__}")
                try:
                    tpex_rows = _fetch_json_list(TPEX_EVENTS_URL)
                except Exception as exc:
                    fetch_errors.append(f"tpex:{type(exc).__name__}")
                grouped = parse_investor_conferences(twse_rows, tpex_rows, as_of_date=as_of)
                existing = control.read_stock_detail_publications("investor_conferences_v1")
                target_syms = sorted(set(grouped.keys()) | set(existing.keys()))
                records = []
                for sym in target_syms:
                    payload = merge_investor_conferences(existing.get(sym), grouped.get(sym, ()), as_of_date=as_of)
                    srcs = sorted({str(e.get("source_id")) for e in payload.get("events", ()) if e.get("source_id")}) or ["mops"]
                    records.append((sym, "investor_conferences_v1", as_of, srcs, "investor-conferences-v1", payload))
                upserted = control.upsert_stock_detail_publications(records) if records else 0
                summary["steps"]["conferences"] = {
                    "status": "succeeded" if not fetch_errors or grouped else "unavailable",
                    "twse_raw": len(twse_rows),
                    "tpex_raw": len(tpex_rows),
                    "matched_symbols": len(grouped),
                    "upserted": upserted,
                    "errors": fetch_errors,
                }
            except Exception as exc:
                summary["steps"]["conferences"] = {"status": "unavailable", "error_code": type(exc).__name__[:64]}

        if include_ratios:
            try:
                income_rows: list[dict[str, Any]] = []
                balance_rows: list[dict[str, Any]] = []
                errors: list[str] = []
                for label, urls, dest in (
                    ("twse_is", TWSE_INCOME_URLS, income_rows),
                    ("twse_bs", TWSE_BALANCE_URLS, balance_rows),
                    ("tpex_is", TPEX_INCOME_URLS, income_rows),
                    ("tpex_bs", TPEX_BALANCE_URLS, balance_rows),
                ):
                    for url in urls:
                        try:
                            dest.extend(_fetch_json_list(url))
                        except Exception as exc:
                            errors.append(f"{label}:{url.rsplit('/', 1)[-1]}:{type(exc).__name__}")
                existing = control.read_stock_detail_publications("financial_ratios_v1")
                ratios = compute_financial_ratios_v1(
                    income_rows,
                    balance_rows,
                    as_of_date=as_of,
                    existing_by_symbol=existing,
                )
                records = [
                    (sym, "financial_ratios_v1", as_of, ["mops"], "financial-ratios-v1", payload)
                    for sym, payload in ratios.items()
                ]
                upserted = control.upsert_stock_detail_publications(records)
                summary["steps"]["ratios"] = {
                    "status": "succeeded" if upserted > 0 else "unavailable",
                    "income_rows": len(income_rows),
                    "balance_rows": len(balance_rows),
                    "computed_symbols": len(ratios),
                    "upserted": upserted,
                    "endpoint_warnings": len(errors),
                }
            except Exception as exc:
                summary["steps"]["ratios"] = {"status": "unavailable", "error_code": type(exc).__name__[:64]}

    ok_count = sum(1 for st in summary["steps"].values() if st.get("status") == "succeeded")
    summary["status"] = "succeeded" if ok_count == len(summary["steps"]) else ("partial" if ok_count > 0 else "unavailable")
    return summary


def run_revenue_5y_backfill(*, max_symbols: int = 60, start_year: int = 2021) -> dict[str, Any]:
    """Bounded free FinMind 5Y monthly revenue backfill for focus/watchlist/held symbols."""
    from .__main__ import _control_plane
    from .serving_projection import StockServingProjection
    from .supplement_sources import parse_revenue

    today = datetime.now(TAIPEI).date()
    start_date = date(int(start_year), 1, 1)
    received_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    projection = StockServingProjection.from_env()

    updated_symbols: list[str] = []
    skipped_symbols: list[str] = []
    rows_published = 0
    errors: list[dict[str, str]] = []
    rate_limited = False

    with _control_plane() as control:
        targets: list[str] = list(FOCUS_12)
        try:
            with control.connection.cursor() as cur:
                cur.execute(
                    """SELECT DISTINCT symbol FROM (
                           SELECT symbol FROM private.watchlist WHERE active
                           UNION
                           SELECT symbol FROM private.current_positions WHERE shares > 0
                       ) t ORDER BY symbol"""
                )
                for (sym,) in cur.fetchall():
                    s = str(sym).strip().upper()
                    if s and s not in targets:
                        targets.append(s)
        except Exception:
            pass
        targets = targets[:max(1, min(int(max_symbols), 120))]

        existing_counts: dict[str, int] = {}
        with control.connection.cursor() as cur:
            for sym in targets:
                cur.execute(
                    """SELECT count(*) FROM control.market_serving_recent
                       WHERE dataset_id = 'financials' AND symbol = %s
                         AND payload_json->>'metric' = 'monthly_revenue'""",
                    (sym,),
                )
                existing_counts[sym] = int(cur.fetchone()[0] or 0)

    for sym in targets:
        if existing_counts.get(sym, 0) >= 48:
            skipped_symbols.append(sym)
            continue
        url = "https://api.finmindtrade.com/api/v4/data?" + urlencode({
            "dataset": "TaiwanStockMonthRevenue",
            "data_id": sym,
            "start_date": start_date.isoformat(),
            "end_date": today.isoformat(),
        })
        try:
            req = Request(url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0 (compatible; JanusAI/1.0)"})
            with urlopen(req, timeout=20) as resp:
                raw = resp.read()
            parsed = parse_revenue(raw, sym, start=start_date, end=today, received_at=received_at)
            if parsed:
                published = projection.publish(
                    "financials",
                    parsed,
                    execution_id="00000000-0000-0000-0000-000000000084",
                    provenance_id=f"rev5y-finmind-{today.isoformat()}",
                    source_id="finmind",
                    core_snapshot_id=None,
                )
                rows_published += published
                updated_symbols.append(sym)
            else:
                skipped_symbols.append(sym)
        except HTTPError as exc:
            errors.append({"symbol": sym, "error": f"HTTPError:{exc.code}"})
            if exc.code == 429:
                rate_limited = True
                break
        except Exception as exc:
            errors.append({"symbol": sym, "error": type(exc).__name__})
        sleep(0.35)

    return {
        "component": "ingestion-core",
        "operation": "revenue-5y-backfill",
        "status": "succeeded" if updated_symbols or not errors else "partial",
        "targets_checked": len(targets),
        "updated_count": len(updated_symbols),
        "updated_symbols": updated_symbols[:20],
        "skipped_count": len(skipped_symbols),
        "rows_published": rows_published,
        "rate_limited": rate_limited,
        "errors": errors[:10],
    }
