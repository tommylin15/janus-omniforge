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


def _iter_rows(cur: Any, batch_size: int = 5000):
    """Yield rows from cursor in bounded chunks to stay well under 1 GiB RAM."""
    while True:
        chunk = cur.fetchmany(batch_size)
        if not chunk:
            break
        yield from chunk


def _compute_ohlcv_metrics(rows: list[tuple[str, float | None, float | None, float | None, float | None]]):
    dedup: dict[str, tuple[float | None, float | None, float | None, float | None]] = {}
    for d, c, h, l, v in rows:
        if d:
            dedup[d] = (c, h, l, v)
    dates = sorted(dedup.keys())
    ordered = [(d, *dedup[d]) for d in dates]
    valid_closes = [c for _, c, _, _, _ in ordered if c is not None and c > 0]
    latest_close = valid_closes[-1] if valid_closes else None
    ma20 = (sum(valid_closes[-20:]) / 20.0) if len(valid_closes) >= 20 else None
    ret_5d = ((valid_closes[-1] / valid_closes[-6] - 1.0) * 100.0) if len(valid_closes) >= 6 else None
    ret_60d = ((valid_closes[-1] / valid_closes[-61] - 1.0) * 100.0) if len(valid_closes) >= 61 else None

    tail20 = ordered[-20:]
    vol_20 = [v for _, _, _, _, v in tail20 if v is not None and v >= 0]
    avg_vol_20 = (sum(vol_20) / len(vol_20)) if len(vol_20) >= 5 else None
    vol_change_5d = None
    if len(vol_20) >= 6:
        prev5 = sum(vol_20[-6:-1]) / 5.0
        if prev5 > 0:
            vol_change_5d = (vol_20[-1] / prev5 - 1.0) * 100.0

    amps = [
        (h - l) / c * 100.0
        for _, c, h, l, _ in tail20
        if h is not None and l is not None and c is not None and c > 0 and h >= l
    ]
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

    recent_vols = {d: v for d, _, _, _, v in ordered[-5:] if v is not None and v > 0}
    return {
        "latest_close": latest_close,
        "ma20": ma20,
        "ret_5d": ret_5d,
        "ret_60d": ret_60d,
        "avg_vol_20": avg_vol_20,
        "vol_change_5d": vol_change_5d,
        "daily_amp": daily_amp,
        "vol_20_std": vol_20_std,
        "recent_vols": recent_vols,
    }


def _upsert_publications(cur: Any, records: list[tuple[str, str, str, str, str, str]], *, chunk_size: int = 200) -> None:
    if not records:
        return
    row_sql = "(%s,%s,%s,%s::jsonb,%s,%s::jsonb,now())"
    for offset in range(0, len(records), chunk_size):
        batch = records[offset:offset + chunk_size]
        placeholders = ",".join([row_sql] * len(batch))
        flat_params: list[Any] = []
        for row in batch:
            flat_params.extend(row)
        cur.execute(
            f"""INSERT INTO control.stock_detail_publications(
                    symbol, pub_kind, as_of_date, source_ids, calculation_version, payload_json, updated_at
                )
                VALUES {placeholders}
                ON CONFLICT (symbol, pub_kind) DO UPDATE SET
                    as_of_date=EXCLUDED.as_of_date,
                    source_ids=EXCLUDED.source_ids,
                    calculation_version=EXCLUDED.calculation_version,
                    payload_json=EXCLUDED.payload_json,
                    updated_at=now()""",
            flat_params,
        )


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
        )

    as_of = datetime.now(TAIPEI).date().isoformat()
    try:
        with connection.cursor() as cur:
            if owns_conn:
                cur.execute("SET statement_timeout = '120000'")
                cur.execute("SET idle_in_transaction_session_timeout = '90000'")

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

            # 1) OHLCV scalar stream -> compact per-symbol summary
            ohlcv_raw: dict[str, list[tuple[str, float | None, float | None, float | None, float | None]]] = defaultdict(list)
            cur.execute(
                """SELECT symbol,
                          payload_json->>'trade_date',
                          payload_json->>'close',
                          payload_json->>'high',
                          payload_json->>'low',
                          COALESCE(payload_json->>'volume_shares', payload_json->>'volume')
                   FROM control.stock_serving_recent
                   WHERE dataset_id = 'ohlcv' AND sort_at >= now() - interval '110 days'"""
            )
            for sym, tdate, close_s, high_s, low_s, vol_s in _iter_rows(cur):
                s = str(sym)
                if s in sym_set and tdate:
                    ohlcv_raw[s].append((str(tdate)[:10], _flt(close_s), _flt(high_s), _flt(low_s), _flt(vol_s)))
            ohlcv_stats = {s: _compute_ohlcv_metrics(ohlcv_raw[s]) for s in symbols if s in ohlcv_raw}
            del ohlcv_raw

            # 2) Valuation latest scalar row per symbol
            val_by_sym: dict[str, dict[str, Any]] = {}
            cur.execute(
                """SELECT DISTINCT ON (symbol)
                          symbol,
                          payload_json->>'pe_ratio',
                          payload_json->>'pb_ratio',
                          payload_json->>'dividend_yield_percent'
                   FROM control.stock_serving_recent
                   WHERE dataset_id = 'valuation' AND sort_at >= now() - interval '14 days'
                   ORDER BY symbol, sort_at DESC"""
            )
            for sym, pe_s, pb_s, dy_s in _iter_rows(cur):
                s = str(sym)
                if s in sym_set:
                    val_by_sym[s] = {
                        "pe_ratio": _flt(pe_s),
                        "pb_ratio": _flt(pb_s),
                        "dividend_yield_percent": _flt(dy_s),
                    }

            # 3) Institutional scalar stream (foreign & investment_trust only) -> 5-day net sums
            inst_raw: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
            cur.execute(
                """SELECT symbol,
                          payload_json->>'investor_type',
                          payload_json->>'trade_date',
                          payload_json->>'net_shares'
                   FROM control.market_serving_recent
                   WHERE dataset_id = 'institutional'
                     AND sort_at >= now() - interval '14 days'
                     AND payload_json->>'investor_type' IN ('foreign', 'investment_trust')"""
            )
            for sym, inv_type, tdate, net_s in _iter_rows(cur):
                s = str(sym)
                if s not in sym_set or not inv_type or not tdate:
                    continue
                v = _flt(net_s)
                if v is not None:
                    inst_raw[s][str(inv_type)][str(tdate)[:10]] = v
            foreign_net_5d: dict[str, float | None] = {}
            trust_net_5d: dict[str, float | None] = {}
            for s, by_inv in inst_raw.items():
                f_days = sorted(by_inv.get("foreign", {}).items())[-5:]
                t_days = sorted(by_inv.get("investment_trust", {}).items())[-5:]
                foreign_net_5d[s] = sum(v for _, v in f_days) if len(f_days) >= 3 else None
                trust_net_5d[s] = sum(v for _, v in t_days) if len(t_days) >= 3 else None
            del inst_raw

            # 4) Market-activity scalar stream -> day trade, margin & SBL 5-day deltas
            act_raw: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
            cur.execute(
                """SELECT symbol,
                          payload_json->>'metric',
                          payload_json->>'trade_date',
                          payload_json->>'value'
                   FROM control.market_serving_recent
                   WHERE dataset_id = 'market-activity'
                     AND sort_at >= now() - interval '40 days'
                     AND payload_json->>'metric' IN ('day_trade_shares', 'margin_balance', 'sbl_short_balance')"""
            )
            for sym, metric, tdate, val_s in _iter_rows(cur):
                s = str(sym)
                if s not in sym_set or not metric or not tdate:
                    continue
                v = _flt(val_s)
                if v is not None:
                    act_raw[s][str(metric)][str(tdate)[:10]] = v
            avg_dt_20_map: dict[str, float | None] = {}
            dt_ratio_map: dict[str, float | None] = {}
            margin_chg_5d_map: dict[str, float | None] = {}
            sbl_chg_5d_map: dict[str, float | None] = {}
            for s, by_metric in act_raw.items():
                dt_series = sorted(by_metric.get("day_trade_shares", {}).items())
                dt_tail = dt_series[-20:]
                if len(dt_tail) >= 5:
                    avg_dt_20_map[s] = sum(v for _, v in dt_tail) / len(dt_tail)
                if dt_series:
                    last_dt_day, last_dt_val = dt_series[-1]
                    bar_vol = (ohlcv_stats.get(s) or {}).get("recent_vols", {}).get(last_dt_day)
                    if bar_vol is not None and bar_vol > 0:
                        dt_ratio_map[s] = (last_dt_val / bar_vol) * 100.0
                margin_series = sorted(by_metric.get("margin_balance", {}).items())
                if len(margin_series) >= 6:
                    margin_chg_5d_map[s] = margin_series[-1][1] - margin_series[-6][1]
                sbl_series = sorted(by_metric.get("sbl_short_balance", {}).items())
                if len(sbl_series) >= 6:
                    sbl_chg_5d_map[s] = sbl_series[-1][1] - sbl_series[-6][1]
            del act_raw

            # 5) Financials scalar stream -> YoY & EPS 12Q std
            rev_by_sym: dict[str, dict[str, float]] = defaultdict(dict)
            eps_by_sym: dict[str, dict[str, float]] = defaultdict(dict)
            cur.execute(
                """SELECT symbol,
                          payload_json->>'metric',
                          payload_json->>'period_basis',
                          COALESCE(payload_json->>'fiscal_period_end', payload_json->>'period_end'),
                          payload_json->>'value'
                   FROM control.market_serving_recent
                   WHERE dataset_id = 'financials'
                     AND sort_at >= now() - interval '40 months'
                     AND payload_json->>'metric' IN ('monthly_revenue', 'eps_single_quarter')"""
            )
            for sym, metric, basis, period_end, val_s in _iter_rows(cur):
                s = str(sym)
                if s not in sym_set or not period_end:
                    continue
                val = _flt(val_s)
                end = str(period_end)[:10]
                if val is None or len(end) < 7:
                    continue
                if metric == "monthly_revenue":
                    rev_by_sym[s][end[:7]] = val
                elif metric == "eps_single_quarter" and basis == "single_quarter":
                    try:
                        yr = int(end[:4])
                        q = (int(end[5:7]) - 1) // 3 + 1
                    except ValueError:
                        continue
                    eps_by_sym[s][f"{yr:04d}Q{q}"] = val

            rev_yoy_map: dict[str, float | None] = {}
            eps_yoy_map: dict[str, float | None] = {}
            eps_std_map: dict[str, float | None] = {}
            for s, rev_map in rev_by_sym.items():
                if not rev_map:
                    continue
                latest_ym = max(rev_map.keys())
                try:
                    yr, mo = int(latest_ym[:4]), int(latest_ym[5:7])
                except ValueError:
                    continue
                prev_ym = f"{yr - 1:04d}-{mo:02d}"
                if prev_ym in rev_map and rev_map[prev_ym] != 0:
                    rev_yoy_map[s] = (rev_map[latest_ym] - rev_map[prev_ym]) / abs(rev_map[prev_ym]) * 100.0
            for s, eps_map in eps_by_sym.items():
                if not eps_map:
                    continue
                eps_vals = [eps_map[k] for k in sorted(eps_map.keys())[-12:]]
                if len(eps_vals) >= 4:
                    eps_std_map[s] = pstdev(eps_vals)
                latest_q = max(eps_map.keys())
                try:
                    yr, q_num = int(latest_q[:4]), int(latest_q[5])
                except ValueError:
                    continue
                prev_q = f"{yr - 1:04d}Q{q_num}"
                if prev_q in eps_map and eps_map[prev_q] != 0:
                    eps_yoy_map[s] = (eps_map[latest_q] - eps_map[prev_q]) / abs(eps_map[prev_q]) * 100.0
            del rev_by_sym, eps_by_sym

        if owns_conn:
            connection.rollback()

        market_inputs: dict[str, dict[str, Any]] = {}
        bull_bear_facts: dict[str, dict[str, Any]] = {}
        for sym in symbols:
            st = ohlcv_stats.get(sym) or {}
            val = val_by_sym.get(sym, {})
            dy = _flt(val.get("dividend_yield_percent"))
            pb = _flt(val.get("pb_ratio"))
            avg_dt_20 = avg_dt_20_map.get(sym)
            avg_vol_20 = st.get("avg_vol_20")
            ret_5d = st.get("ret_5d")
            ret_60d = st.get("ret_60d")
            daily_amp = st.get("daily_amp")
            vol_change_5d = st.get("vol_change_5d")
            vol_20_std = st.get("vol_20_std")
            rev_yoy = rev_yoy_map.get(sym)
            eps_yoy = eps_yoy_map.get(sym)
            eps_std = eps_std_map.get(sym)
            dt_ratio = dt_ratio_map.get(sym)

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
                "foreign_net_5d_shares": foreign_net_5d.get(sym),
                "trust_net_5d_shares": trust_net_5d.get(sym),
                "revenue_yoy_pct": round(rev_yoy, 2) if rev_yoy is not None else None,
                "latest_close": st.get("latest_close"),
                "ma20": st.get("ma20"),
                "dividend_yield_percent": dy,
                "margin_balance_change_5d": margin_chg_5d_map.get(sym),
                "return_5d_pct": round(ret_5d, 2) if ret_5d is not None else None,
                "sbl_short_change_5d": sbl_chg_5d_map.get(sym),
                "day_trade_ratio_pct": round(dt_ratio, 2) if dt_ratio is not None else None,
            }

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

        etf_profiles_count = 0
        etf_holdings_refreshed = 0
        etf_profile_error: str | None = None
        try:
            import time
            from packages.etf_profile import (
                build_fallback_etf_profile,
                fetch_moneydj_etf_holdings,
                fetch_twse_etf_profiles,
                merge_etf_profile_with_holdings,
            )

            prev_etf_profiles: dict[str, dict[str, Any]] = {}
            etf_master_names: dict[str, str] = {}
            with connection.cursor() as cur:
                cur.execute(
                    """SELECT symbol, COALESCE(name, symbol)
                       FROM control.stock_master
                       WHERE enabled
                         AND market IN ('TWSE', 'TPEX')
                         AND symbol ~ '^00[0-9]{2,4}[A-Z]?$'
                       ORDER BY symbol"""
                )
                for sym_row, name_row in cur.fetchall():
                    s_up = str(sym_row).strip().upper()
                    if s_up and not s_up.endswith(("C", "K")):
                        etf_master_names[s_up] = str(name_row or s_up).strip()

                cur.execute(
                    """SELECT symbol, payload_json
                       FROM control.stock_detail_publications
                       WHERE pub_kind = 'etf_profile_v1'"""
                )
                for sym_row, payload_row in cur.fetchall():
                    if isinstance(payload_row, dict):
                        prev_etf_profiles[str(sym_row).strip().upper()] = payload_row
                    elif isinstance(payload_row, str):
                        try:
                            parsed = json.loads(payload_row)
                            if isinstance(parsed, dict):
                                prev_etf_profiles[str(sym_row).strip().upper()] = parsed
                        except json.JSONDecodeError:
                            pass
            # End read transaction before HTTP fetches so idle_in_transaction_session_timeout is never hit.
            connection.commit()

            try:
                etf_map = fetch_twse_etf_profiles(as_of_date=as_of)
            except Exception:
                etf_map = {}

            etf_symbols = sorted(set(etf_master_names.keys()))

            holdings_enabled = os.getenv("JANUS_ETF_HOLDINGS_ENABLED", "true").lower() == "true"
            delay_sec = max(0.0, float(os.getenv("JANUS_ETF_HOLDINGS_DELAY_SEC", "0.25")))
            max_budget_sec = max(10.0, float(os.getenv("JANUS_ETF_HOLDINGS_MAX_SECONDS", "180.0")))

            # Prioritize ETFs missing holdings or with oldest holdings.as_of_date first.
            def _staleness_key(sym: str) -> tuple[int, str, str]:
                prev = prev_etf_profiles.get(sym) or {}
                h = prev.get("holdings") if isinstance(prev.get("holdings"), dict) else {}
                h_date = str(h.get("as_of_date") or "")[:10]
                if h.get("status") != "available" or not h_date:
                    return (0, "", sym)
                return (1, h_date, sym)

            ordered_etfs = sorted(etf_symbols, key=_staleness_key)
            started_mono = time.monotonic()
            fetched_holdings_map: dict[str, dict[str, Any]] = {}

            if holdings_enabled:
                for idx, sym in enumerate(ordered_etfs):
                    prev = prev_etf_profiles.get(sym) or {}
                    prev_h = prev.get("holdings") if isinstance(prev.get("holdings"), dict) else {}
                    if prev_h.get("status") == "available" and str(prev_h.get("as_of_date") or "")[:10] == as_of:
                        continue
                    if (time.monotonic() - started_mono) >= max_budget_sec:
                        break
                    if idx > 0 and delay_sec > 0:
                        time.sleep(delay_sec)
                    try:
                        fetched = fetch_moneydj_etf_holdings(sym, as_of_date=as_of, timeout_seconds=10.0)
                        if fetched.get("status") == "available":
                            fetched_holdings_map[sym] = fetched
                            etf_holdings_refreshed += 1
                    except Exception:
                        # Non-blocking per-ETF: preserve last-success snapshot.
                        continue

            for sym in etf_symbols:
                base_prof = etf_map.get(sym)
                has_twse = base_prof is not None
                if base_prof is None:
                    prev_p = prev_etf_profiles.get(sym)
                    if isinstance(prev_p, dict) and isinstance(prev_p.get("strategy"), dict) and prev_p["strategy"].get("status") == "available":
                        base_prof = dict(prev_p)
                        base_prof["as_of_date"] = as_of
                        has_twse = True
                    else:
                        base_prof = build_fallback_etf_profile(
                            sym,
                            name=etf_master_names.get(sym, sym),
                            as_of_date=as_of,
                        )
                merged_prof = merge_etf_profile_with_holdings(
                    base_prof,
                    prev_profile=prev_etf_profiles.get(sym),
                    fetched_holdings=fetched_holdings_map.get(sym),
                )
                sources = []
                if has_twse:
                    sources.append("twse_openapi_etf")
                if isinstance(merged_prof.get("holdings"), dict) and merged_prof["holdings"].get("status") == "available":
                    sources.append("moneydj")
                if not sources:
                    sources.append("twse_openapi_etf")
                records.append((
                    sym,
                    "etf_profile_v1",
                    as_of,
                    json.dumps(sources),
                    "etf-profile-v1",
                    json.dumps(merged_prof, ensure_ascii=False),
                ))
                etf_profiles_count += 1
        except Exception as exc:
            # Non-blocking: keep last-success ETF publication when upstream feed is unavailable.
            etf_profiles_count = 0
            etf_profile_error = f"{type(exc).__name__}: {exc}"

        with connection.transaction(), connection.cursor() as cur:
            _upsert_publications(cur, records, chunk_size=200)

        out = {
            "component": "intelligence-mart",
            "operation": "stock-detail-pub",
            "status": "succeeded",
            "as_of_date": as_of,
            "symbols": len(symbols),
            "profiles_loaded": len(profiles),
            "etf_profiles_loaded": etf_profiles_count,
            "etf_holdings_refreshed": etf_holdings_refreshed,
            "rows_upserted": len(records),
        }
        if etf_profile_error:
            out["etf_profile_error"] = etf_profile_error
        return out
    finally:
        if owns_conn:
            connection.close()
