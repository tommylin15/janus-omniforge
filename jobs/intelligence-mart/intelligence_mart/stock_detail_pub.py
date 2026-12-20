"""Batch publication builder for Stock Detail v2 (L338, L339, L341).

Reads bounded Serving windows via janus_mart_publication and upserts:
- peer_pe_v1 (per-industry PE median / quartiles)
- attributes_v1 (short-term / swing-value / dividend percentile scores + features)
- bull_bear_v1 (versioned 6 bull + 6 bear deterministic rules)
Never reads private holdings/cash/watchlist tables.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import os
from statistics import pstdev
from typing import Any

from packages.stock_detail_v2 import (
    compute_attributes_v1,
    compute_bull_bear_v1,
    compute_peer_pe_v1,
)

TAIPEI = timezone(timedelta(hours=8))


def _flt(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _build_symbol_inputs(
    *,
    symbols: list[str],
    profiles: dict[str, dict[str, Any]],
    ohlcv_by_sym: dict[str, list[dict[str, Any]]],
    val_by_sym: dict[str, dict[str, Any]],
    inst_by_sym: dict[str, list[dict[str, Any]]],
    act_by_sym: dict[str, list[dict[str, Any]]],
    rev_by_sym: dict[str, dict[str, float]],
    eps_by_sym: dict[str, dict[str, float]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    market_inputs: dict[str, dict[str, Any]] = {}
    bull_bear_facts: dict[str, dict[str, Any]] = {}

    for sym in symbols:
        bars = sorted(ohlcv_by_sym.get(sym, ()), key=lambda r: str(r.get("trade_date") or ""))
        dedup_bars: dict[str, dict[str, Any]] = {}
        for b in bars:
            d = str(b.get("trade_date") or "")[:10]
            if d:
                dedup_bars[d] = b
        ordered = [dedup_bars[k] for k in sorted(dedup_bars.keys())]
        closes = [_flt(b.get("close")) for b in ordered]
        valid_closes = [c for c in closes if c is not None and c > 0]
        latest_close = valid_closes[-1] if valid_closes else None
        ma20 = (sum(valid_closes[-20:]) / 20.0) if len(valid_closes) >= 20 else None
        ret_5d = ((valid_closes[-1] / valid_closes[-6] - 1.0) * 100.0) if len(valid_closes) >= 6 else None
        ret_60d = ((valid_closes[-1] / valid_closes[-61] - 1.0) * 100.0) if len(valid_closes) >= 61 else None

        vol_20 = [
            v for v in (_flt(b.get("volume_shares") if b.get("volume_shares") is not None else b.get("volume")) for b in ordered[-20:])
            if v is not None and v >= 0
        ]
        avg_vol_20 = (sum(vol_20) / len(vol_20)) if len(vol_20) >= 5 else None
        vol_change_5d = None
        if len(vol_20) >= 6:
            prev5 = sum(vol_20[-6:-1]) / 5.0
            if prev5 > 0:
                vol_change_5d = (vol_20[-1] / prev5 - 1.0) * 100.0

        amps = []
        for b in ordered[-20:]:
            h, l, c = _flt(b.get("high")), _flt(b.get("low")), _flt(b.get("close"))
            if h is not None and l is not None and c is not None and c > 0 and h >= l:
                amps.append((h - l) / c * 100.0)
        daily_amp = (sum(amps) / len(amps)) if len(amps) >= 5 else None

        vol_20_std = None
        if len(valid_closes) >= 21:
            log_rets = [
                math.log(valid_closes[i] / valid_closes[i - 1])
                for i in range(len(valid_closes) - 20, len(valid_closes))
                if valid_closes[i - 1] > 0 and valid_closes[i] > 0
            ]
            if len(log_rets) >= 15:
                vol_20_std = pstdev(log_rets) * math.sqrt(252.0) * 100.0

        # Market activity (day trade, margin balance, SBL short balance)
        by_metric: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for row in act_by_sym.get(sym, ()):
            metric = str(row.get("metric") or "")
            d = str(row.get("trade_date") or "")[:10]
            v = _flt(row.get("value"))
            if metric and d and v is not None:
                by_metric[metric].append((d, v))

        dt_series = sorted(dict(by_metric.get("day_trade_shares", ())).items())
        avg_dt_20 = (sum(v for _, v in dt_series[-20:]) / len(dt_series[-20:])) if len(dt_series[-20:]) >= 5 else None
        dt_ratio = None
        if dt_series and ordered:
            last_dt_day, last_dt_val = dt_series[-1]
            bar_on_day = dedup_bars.get(last_dt_day)
            bar_vol = _flt(bar_on_day.get("volume_shares") if bar_on_day and bar_on_day.get("volume_shares") is not None else (bar_on_day or {}).get("volume"))
            if bar_vol is not None and bar_vol > 0:
                dt_ratio = (last_dt_val / bar_vol) * 100.0

        margin_series = sorted(dict(by_metric.get("margin_balance", ())).items())
        margin_chg_5d = (margin_series[-1][1] - margin_series[-6][1]) if len(margin_series) >= 6 else None
        sbl_series = sorted(dict(by_metric.get("sbl_short_balance", ())).items())
        sbl_chg_5d = (sbl_series[-1][1] - sbl_series[-6][1]) if len(sbl_series) >= 6 else None

        # Institutional 5-day net sums
        inst_by_type: dict[str, dict[str, float]] = defaultdict(dict)
        for row in inst_by_sym.get(sym, ()):
            inv = str(row.get("investor_type") or "")
            d = str(row.get("trade_date") or "")[:10]
            v = _flt(row.get("net_shares"))
            if inv and d and v is not None:
                inst_by_type[inv][d] = v
        f_days = sorted(inst_by_type.get("foreign", {}).items())[-5:]
        t_days = sorted(inst_by_type.get("investment_trust", {}).items())[-5:]
        foreign_net_5d = sum(v for _, v in f_days) if len(f_days) >= 3 else None
        trust_net_5d = sum(v for _, v in t_days) if len(t_days) >= 3 else None

        # Revenue YoY (latest month vs same month prior year)
        rev_map = rev_by_sym.get(sym, {})
        rev_yoy = None
        if rev_map:
            latest_ym = max(rev_map.keys())
            yr, mo = int(latest_ym[:4]), int(latest_ym[5:7])
            prev_ym = f"{yr - 1:04d}-{mo:02d}"
            if prev_ym in rev_map and rev_map[prev_ym] != 0:
                rev_yoy = (rev_map[latest_ym] - rev_map[prev_ym]) / abs(rev_map[prev_ym]) * 100.0

        # EPS YoY & 12Q std
        eps_map = eps_by_sym.get(sym, {})
        eps_yoy = None
        eps_std = None
        if eps_map:
            eps_vals = [eps_map[k] for k in sorted(eps_map.keys())[-12:]]
            if len(eps_vals) >= 4:
                eps_std = pstdev(eps_vals)
            latest_q = max(eps_map.keys())
            yr, q_num = int(latest_q[:4]), int(latest_q[5])
            prev_q = f"{yr - 1:04d}Q{q_num}"
            if prev_q in eps_map and eps_map[prev_q] != 0:
                eps_yoy = (eps_map[latest_q] - eps_map[prev_q]) / abs(eps_map[prev_q]) * 100.0

        val = val_by_sym.get(sym, {})
        dy = _flt(val.get("dividend_yield_percent"))
        pb = _flt(val.get("pb_ratio"))

        market_inputs[sym] = {
            "avg_day_trade_shares_20d": round(avg_dt_20, 0) if avg_dt_20 is not None else None,
            "avg_volume_shares_20d": round(avg_vol_20, 0) if avg_vol_20 is not None else None,
            "return_5d_pct": round(ret_5d, 2) if ret_5d is not None else None,
            "return_60d_pct": round(ret_60d, 2) if ret_60d is not None else None,
            "daily_amplitude_pct": round(daily_amp, 2) if daily_amp is not None else None,
            "volume_change_5d_pct": round(vol_change_5d, 2) if vol_change_5d is not None else None,
            "revenue_yoy_pct": round(rev_yoy, 2) if rev_yoy is not None else None,
            "eps_yoy_pct": round(eps_yoy, 2) if eps_yoy is not None else None,
            "dividend_yield_percent": dy,
            "eps_std_12q": round(eps_std, 4) if eps_std is not None else None,
            "volatility_20d_pct": round(vol_20_std, 2) if vol_20_std is not None else None,
            "pb_ratio": pb,
        }
        bull_bear_facts[sym] = {
            "foreign_net_5d_shares": foreign_net_5d,
            "trust_net_5d_shares": trust_net_5d,
            "revenue_yoy_pct": round(rev_yoy, 2) if rev_yoy is not None else None,
            "latest_close": latest_close,
            "ma20": ma20,
            "dividend_yield_percent": dy,
            "margin_balance_change_5d": margin_chg_5d,
            "return_5d_pct": round(ret_5d, 2) if ret_5d is not None else None,
            "sbl_short_change_5d": sbl_chg_5d,
            "day_trade_ratio_pct": round(dt_ratio, 2) if dt_ratio is not None else None,
        }
    return market_inputs, bull_bear_facts


def run_stock_detail_publications(*, connection: Any | None = None) -> dict[str, Any]:
    """Compute and upsert peer_pe_v1, attributes_v1, and bull_bear_v1 for enabled stocks."""
    owns_conn = connection is None
    if owns_conn:
        import psycopg
        from packages.postgres_bundle import load_postgres_bundle
        from .runtime import _settings

        load_postgres_bundle(
            "JANUS_MART_POSTGRES_BUNDLE",
            {"PUBLICATION_DB_PASSWORD": ("mart_publication_password", "publication_password")},
        )
        settings = _settings("PUBLICATION_DB")
        connection = psycopg.connect(
            host=settings["host"],
            dbname=settings["name"],
            user=settings["user"],
            password=settings["password"],
            sslmode=os.environ.get("PUBLICATION_DB_SSLMODE", "require"),
            connect_timeout=5,
            options="-c statement_timeout=90000 -c idle_in_transaction_session_timeout=60000",
        )

    as_of = datetime.now(TAIPEI).date().isoformat()
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT to_regclass('control.stock_detail_publications')")
            exists = cur.fetchone()
            if not exists or exists[0] is None:
                return {"component": "intelligence-mart", "operation": "stock-detail-pub", "status": "skipped", "reason": "migration_084_not_applied"}

            cur.execute(
                """SELECT symbol, market, industry_code, industry_name
                   FROM control.stock_company_profiles"""
            )
            profiles = {
                str(r[0]): {"symbol": str(r[0]), "market": r[1], "industry_code": r[2], "industry_name": r[3]}
                for r in cur.fetchall()
            }
            cur.execute(
                """SELECT symbol FROM control.stock_master
                   WHERE enabled AND market IN ('TWSE', 'TPEX') AND symbol ~ '^[1-9][0-9]{3}([0-9]{2})?$'
                   ORDER BY symbol"""
            )
            symbols = [str(r[0]) for r in cur.fetchall()]
            sym_set = set(symbols)
            for s in symbols:
                profiles.setdefault(s, {"symbol": s, "industry_code": None, "industry_name": None})

            ohlcv_by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
            cur.execute(
                """SELECT symbol, payload_json FROM control.stock_serving_recent
                   WHERE dataset_id = 'ohlcv' AND sort_at >= now() - interval '110 days'"""
            )
            for sym, payload in cur.fetchall():
                s = str(sym)
                if s in sym_set:
                    ohlcv_by_sym[s].append(payload if isinstance(payload, dict) else json.loads(payload))

            val_by_sym: dict[str, dict[str, Any]] = {}
            cur.execute(
                """SELECT DISTINCT ON (symbol) symbol, payload_json
                   FROM control.stock_serving_recent
                   WHERE dataset_id = 'valuation' AND sort_at >= now() - interval '14 days'
                   ORDER BY symbol, sort_at DESC"""
            )
            for sym, payload in cur.fetchall():
                s = str(sym)
                if s in sym_set:
                    val_by_sym[s] = payload if isinstance(payload, dict) else json.loads(payload)

            inst_by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
            cur.execute(
                """SELECT symbol, payload_json FROM control.market_serving_recent
                   WHERE dataset_id = 'institutional' AND sort_at >= now() - interval '14 days'"""
            )
            for sym, payload in cur.fetchall():
                s = str(sym)
                if s in sym_set:
                    inst_by_sym[s].append(payload if isinstance(payload, dict) else json.loads(payload))

            act_by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
            cur.execute(
                """SELECT symbol, payload_json FROM control.market_serving_recent
                   WHERE dataset_id = 'market-activity' AND sort_at >= now() - interval '40 days'"""
            )
            for sym, payload in cur.fetchall():
                s = str(sym)
                if s in sym_set:
                    act_by_sym[s].append(payload if isinstance(payload, dict) else json.loads(payload))

            rev_by_sym: dict[str, dict[str, float]] = defaultdict(dict)
            eps_by_sym: dict[str, dict[str, float]] = defaultdict(dict)
            cur.execute(
                """SELECT symbol, payload_json FROM control.market_serving_recent
                   WHERE dataset_id = 'financials' AND sort_at >= now() - interval '40 months'
                     AND payload_json->>'metric' IN ('monthly_revenue', 'eps_single_quarter')"""
            )
            for sym, payload in cur.fetchall():
                s = str(sym)
                if s not in sym_set:
                    continue
                row = payload if isinstance(payload, dict) else json.loads(payload)
                val = _flt(row.get("value"))
                end = str(row.get("fiscal_period_end") or row.get("period_end") or "")[:10]
                if val is None or len(end) < 7:
                    continue
                if row.get("metric") == "monthly_revenue":
                    rev_by_sym[s][end[:7]] = val
                elif row.get("metric") == "eps_single_quarter" and row.get("period_basis") == "single_quarter":
                    yr = int(end[:4])
                    q = (int(end[5:7]) - 1) // 3 + 1
                    eps_by_sym[s][f"{yr:04d}Q{q}"] = val

        market_inputs, bull_bear_facts = _build_symbol_inputs(
            symbols=symbols,
            profiles=profiles,
            ohlcv_by_sym=ohlcv_by_sym,
            val_by_sym=val_by_sym,
            inst_by_sym=inst_by_sym,
            act_by_sym=act_by_sym,
            rev_by_sym=rev_by_sym,
            eps_by_sym=eps_by_sym,
        )
        peer_pe = compute_peer_pe_v1(val_by_sym, profiles, as_of_date=as_of)
        attributes = compute_attributes_v1(market_inputs, peer_pe, as_of_date=as_of)

        records = []
        for sym in symbols:
            if sym in peer_pe:
                records.append((sym, "peer_pe_v1", as_of, json.dumps(["twse", "tpex"]), "peer-pe-v1", json.dumps(peer_pe[sym], ensure_ascii=False)))
            if sym in attributes:
                records.append((sym, "attributes_v1", as_of, json.dumps(["twse", "tpex", "mops"]), "attributes-percentile-v1", json.dumps(attributes[sym], ensure_ascii=False)))
            bb = compute_bull_bear_v1(bull_bear_facts.get(sym, {}), peer_pe.get(sym), as_of_date=as_of)
            records.append((sym, "bull_bear_v1", as_of, json.dumps(["twse", "tpex", "mops"]), "bull-bear-rules-v1", json.dumps(bb, ensure_ascii=False)))

        with connection.transaction(), connection.cursor() as cur:
            for offset in range(0, len(records), 500):
                cur.executemany(
                    """INSERT INTO control.stock_detail_publications(
                           symbol, pub_kind, as_of_date, source_ids, calculation_version, payload_json, updated_at
                       )
                       VALUES (%s,%s,%s,%s::jsonb,%s,%s::jsonb,now())
                       ON CONFLICT (symbol, pub_kind) DO UPDATE SET
                           as_of_date=EXCLUDED.as_of_date,
                           source_ids=EXCLUDED.source_ids,
                           calculation_version=EXCLUDED.calculation_version,
                           payload_json=EXCLUDED.payload_json,
                           updated_at=now()""",
                    records[offset:offset + 500],
                )

        return {
            "component": "intelligence-mart",
            "operation": "stock-detail-pub",
            "status": "succeeded",
            "as_of_date": as_of,
            "symbols": len(symbols),
            "profiles_loaded": len(profiles),
            "rows_upserted": len(records),
        }
    finally:
        if owns_conn:
            connection.close()
