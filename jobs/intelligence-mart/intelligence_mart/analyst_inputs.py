"""Target-only deterministic Mart inputs: valuation reference + financial hashes (4 ML models retired)."""
from __future__ import annotations

from datetime import date, timedelta

from .specialists import digest, number, validated_inputs

VERSION = "analyst-inputs-v4-deterministic-only"
ROLES = ("quant", "risk", "fundamental", "valuation")


def bounded_inputs(core, as_of):
    end = date.fromisoformat(as_of)
    windows = {
        "ohlcv": ("trade_date", 400),
        "benchmark": ("trade_date", 400),
        "valuation": ("observed_date", 1850),
        "events": ("effective_date", 365),
    }
    tables = core.get("iceberg_tables", {})
    return {
        f"core.{name}_v1": (field, (end - timedelta(days=days)).isoformat(), as_of)
        for name, (field, days) in windows.items()
        if f"core.{name}_v1" in tables
    }


def revenue_rows(rows, symbol, market):
    """Collapse identical amounts across units; conflicting monthly facts stay missing."""
    grouped = {}
    for row in rows:
        if (
            str(row.get("symbol")) != symbol
            or row.get("period_basis") != "monthly"
            or not str(row.get("metric", "")).startswith("monthly_revenue")
        ):
            continue
        value = number(row.get("value"))
        scale = {"TWD": 1, "TWD_thousands": 1000}.get(row.get("unit"))
        try:
            period = date(int(row["fiscal_year"]), int(row["fiscal_month"]), 1).strftime("%Y-%m")
        except (ValueError, TypeError, KeyError):
            continue
        if value is None or value < 0 or scale is None:
            continue
        grouped.setdefault(period, []).append((value * scale, row.get("published_at")))
    output = []
    for period, records in sorted(grouped.items()):
        values = {v for v, _ in records}
        output.append({
            "symbol": symbol,
            "market": market,
            "fiscal_month": period,
            "revenue_twd": next(iter(values)) if len(values) == 1 else float("nan"),
            "published_at": max((str(t) for _, t in records if t), default=None),
        })
    return output


def _features(order, values, *, input_as_of, version, reasons=()):
    clean = {key: number(values.get(key)) for key in order}
    missing = [key for key, value in clean.items() if value is None]
    return {
        "feature_order": list(order),
        "values": clean,
        "missing_features": missing,
        "input_as_of": input_as_of,
        "feature_version": version,
        "feature_ready": not missing,
        "model_compatible": "NOT_VERIFIED",
        "reasons": list(reasons),
        "publication_authority": False,
    }


def _latest_ohlcv(rows, as_of):
    """Extract canonical market, latest trade date, and close in pure Python (no pandas)."""
    markets = set()
    latest_day = None
    latest_close = None
    excluded = 0
    for row in rows:
        day_raw = row.get("trade_date")
        if not day_raw:
            excluded += 1
            continue
        day = str(day_raw)[:10]
        if day > as_of:
            excluded += 1
            continue
        close = number(row.get("close"))
        if close is None or close <= 0:
            excluded += 1
            continue
        source = str(row.get("source_id") or row.get("market") or "").strip().lower()
        if source in {"twse", "tpex"}:
            markets.add(source)
        if latest_day is None or day > latest_day:
            latest_day = day
            latest_close = close
    market = next(iter(markets)) if len(markets) == 1 else None
    return market, latest_day, latest_close, excluded


def build(datasets, symbols, as_of, snapshot, *, market_rank=None):
    """Materialize lightweight deterministic inputs & PE/PB valuation reference (4 ML models retired)."""
    del market_rank
    date.fromisoformat(as_of)
    result = []
    selected = tuple(sorted(set(symbols)))
    if sum(map(len, datasets.values())) > 250000:
        raise ValueError("analyst input row budget exceeded")
    from .valuation_reference import reference_from_core

    for symbol in selected:
        own = {
            name: [r for r in rows if name == "benchmark" or not r.get("symbol") or str(r["symbol"]) == symbol]
            for name, rows in datasets.items()
        }
        valid, _, rejected = validated_inputs(own, symbol, as_of, snapshot, preserve_financial_basis=True)
        market, latest_day, latest_close, excluded = _latest_ohlcv(valid.get("ohlcv", []), as_of)
        revenues = revenue_rows(valid.get("financials", []), symbol, market) if market else []
        roles = {
            role: {
                "status": "retired",
                "input_as_of": latest_day,
                "missing_features": [],
                "feature_version": "retired-2026-12-26",
                "feature_ready": False,
                "model_compatible": "RETIRED",
                "publication_authority": False,
            }
            for role in ROLES
        }
        financial_identity = [
            {
                "fiscal_year": r.get("fiscal_year"),
                "fiscal_quarter": r.get("fiscal_quarter"),
                "fiscal_month": r.get("fiscal_month"),
                "metric": r.get("metric"),
                "value": r.get("value"),
                "unit": r.get("unit"),
                "period_basis": r.get("period_basis"),
                "report_scope": r.get("report_scope"),
            }
            for r in valid.get("financials", [])
        ]
        financial_identity.sort(key=lambda x: str(sorted(x.items())))
        item = {
            "symbol": symbol,
            "market": market,
            "analysis_as_of": as_of,
            "latest_trade_date": latest_day,
            "latest_close": latest_close,
            "roles": roles,
            "financial_input_hash": digest(financial_identity),
            "revenue_month_count": len(revenues),
            "rejected_input_count": len(rejected) + excluded,
        }
        reference = reference_from_core(
            valid,
            symbol=symbol,
            as_of=as_of,
            core_snapshot_id=str(snapshot),
            market=market,
            latest_close=latest_close,
            latest_trade_date=latest_day,
        )
        if reference is not None:
            item["valuation_reference"] = reference
        result.append(item)
    artifact = {
        "artifact_kind": "mart_analyst_inputs_v1",
        "schema_version": VERSION,
        "analysis_as_of": as_of,
        "core_snapshot_id": snapshot,
        "rows": result,
        "calendar_basis": "DETERMINISTIC_CORE_SNAPSHOT_ONLY",
        "owner_fields_exposed": False,
        "publication_authority": False,
    }
    artifact["output_hash"] = digest(artifact)
    return artifact
